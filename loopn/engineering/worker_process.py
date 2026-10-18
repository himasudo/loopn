"""Dormant bounded Podman IO for the separate worker, never a host fallback.

No constructor or planner opens a file or runs a command. Both native entry
points require the still-unavailable enrollment gate before IO. CLI process
group cleanup is not container/cgroup descendant-stop evidence.
"""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import signal
import stat
import subprocess
import string
import time

from loopn.store import encode, fingerprint
from .contracts import BoundaryError, digest, opaque_id, require_native_execution
from .podman import BackendError, MAX_RESPONSE, Reply
from .runtime import _directory, _identity
from .worker import WorkerBinding


PROCESS_SECONDS = 10
REAP_SECONDS = 2
MAX_EXECUTABLE = 128 * 1024 * 1024
GLOBALS = ('--remote=false', '--log-level=error', '--events-backend=none')
BLOCKED_EXEC = (
    "import os,sys; gate=int(sys.argv[1]); binary=int(sys.argv[2]); interpreter=int(sys.argv[3]); "
    "membership=int(sys.argv[4]); ack=int(sys.argv[5]); "
    "os.close(interpreter); os.set_inheritable(binary,False); "
    "os.write(membership,b'0\\n'); os.close(membership); os.write(ack,b'A'); os.close(ack); "
    "ready=os.read(gate,1); os.close(gate); "
    "os._exit(125) if ready!=b'R' else None; "
    "os.execve('/proc/self/fd/'+str(binary),['podman',*sys.argv[6:]],dict(os.environ))"
)
DEADLINE_GUARD = '''import os,sys,time,select
events,kill,control,ready=map(int,sys.argv[1:5])
clean=False
try:
    deadline=float(sys.argv[5]); wall=time.time(); boot=time.clock_gettime(time.CLOCK_BOOTTIME)
    supervisor=int(sys.argv[6]) if len(sys.argv)>6 else None
    pulse=time.monotonic() if supervisor is not None else None
    os.write(ready,b'R'); os.close(ready)
    while True:
        now=time.time(); elapsed=time.clock_gettime(time.CLOCK_BOOTTIME)-boot
        if now>=deadline or elapsed>=deadline-wall or abs((now-wall)-elapsed)>5: break
        if supervisor is not None and time.monotonic()-pulse>1: break
        ready,_,_=select.select([control]+([] if supervisor is None else [supervisor]),[],[],min(.25,max(0,deadline-now)))
        if supervisor is not None and supervisor in ready:
            if not os.read(supervisor,4096): break
            pulse=time.monotonic()
        ready=[fd for fd in ready if fd==control]
        if ready:
            value=os.read(control,1)
            if value==b'D':
                os.lseek(events,0,0); data=os.read(events,4097)
                clean=b'populated 0' in data.splitlines()
            break
finally:
    if not clean:
        try: os.write(kill,b'1\\n')
        except OSError: pass
'''
CONTAINERS_CONFIG = b'[engine]\nremote=false\nevents_logger="none"\nhooks_dir=[]\ncgroup_manager="cgroupfs"\n[containers]\ndefault_capabilities=[]\nenv=[]\n'


@dataclass(frozen=True)
class PodmanProcessPolicy:
    binding: WorkerBinding
    binary_sha256: str
    home: str
    runtime_directory: str
    cgroup_policy_digest: str | None = None
    python_sha256: str | None = None
    identity_policy_digest: str | None = None
    helper_pins: tuple[tuple[str, str], ...] = ()

    def __post_init__(self):
        if not isinstance(self.binding, WorkerBinding):
            raise BoundaryError('reviewed worker process identity required')
        digest(self.binary_sha256)
        for value in (self.cgroup_policy_digest, self.python_sha256, self.identity_policy_digest):
            if value is not None: digest(value)
        if (not isinstance(self.helper_pins, tuple) or any(not isinstance(pin, tuple) or len(pin) != 2 for pin in self.helper_pins)):
            raise BoundaryError('typed system helper pins required')
        paths = [pin[0] for pin in self.helper_pins]
        if self.helper_pins and (len(paths) != 4 or len(set(paths)) != 4
                or self.cgroup_policy_digest is None
                or not {'/usr/bin/conmon', '/usr/bin/newuidmap', '/usr/bin/newgidmap'} <= set(paths)
                or len(set(paths) & {'/usr/bin/crun', '/usr/bin/runc'}) != 1):
            raise BoundaryError('explicit conmon, OCI runtime and rootless mapping helper pins required')
        for _, sha in self.helper_pins: digest(sha)
        for value in (self.home, self.runtime_directory):
            path = Path(value) if isinstance(value, str) else None
            if (path is None or not path.is_absolute() or str(path) != value or len(path.parts) < 3
                    or '..' in path.parts or any(ord(c) < 33 or ord(c) == 127 for c in value)):
                raise BoundaryError('canonical private worker runtime directories required')

    @property
    def identity(self):
        value = {'schema': 'loopn.podman-process.v1', 'binding': self.binding.identity,
            'binary': '/usr/bin/podman', 'sha256': self.binary_sha256, 'version': '4.9.3',
            'home': self.home, 'runtime_directory': self.runtime_directory, 'globals': GLOBALS,
            'seconds': PROCESS_SECONDS, 'stdout_bytes': MAX_RESPONSE, 'stderr': 'discard',
            'ambient_environment': False, 'retries': 0}
        if self.cgroup_policy_digest is not None:
            value.update(cgroup_policy_digest=self.cgroup_policy_digest, python_sha256=self.python_sha256,
                         identity_policy_digest=self.identity_policy_digest,
                         launcher_digest=hashlib.sha256(BLOCKED_EXEC.encode()).hexdigest(),
                         watchdog_digest=hashlib.sha256(DEADLINE_GUARD.encode()).hexdigest())
            value['configuration'] = {name: hashlib.sha256(data).hexdigest() for name, data in self.configuration.items()}
            value['helper_pins'] = self.helper_pins
        return fingerprint(value)

    @property
    def environment(self):
        # Construct from scratch: no GH/API/SSH/Codex/proxy/CONTAINER_HOST or
        # desktop login environment is inherited. These directories must be
        # worker-only; neither is a container mount in the offline job recipe.
        result = {'PATH': '/usr/bin:/bin', 'HOME': self.home, 'XDG_RUNTIME_DIR': self.runtime_directory,
                  'XDG_CONFIG_HOME': self.home + '/.config', 'LANG': 'C.UTF-8'}
        if self.cgroup_policy_digest is not None:
            result.update(CONTAINERS_CONF=self.home + '/.loopn-policy/containers.conf',
                          CONTAINERS_STORAGE_CONF=self.home + '/.loopn-policy/storage.conf')
        return result

    @property
    def configuration(self):
        storage = ('[storage]\ndriver="vfs"\ngraphroot=' + json.dumps(self.home + '/.local/share/containers/storage')
                   + '\nrunroot=' + json.dumps(self.runtime_directory + '/containers') + '\n').encode()
        containers = CONTAINERS_CONFIG
        if self.helper_pins:
            runtime = next(path for path, sha in self.helper_pins if path in ('/usr/bin/crun', '/usr/bin/runc'))
            name = Path(runtime).name
            containers = (b'[engine]\nremote=false\nevents_logger="none"\nhooks_dir=[]\ncgroup_manager="cgroupfs"\n'
                + ('runtime=' + json.dumps(name) + '\nconmon_path=["/usr/bin/conmon"]\n[engine.runtimes]\n'
                   + name + '=[' + json.dumps(runtime) + ']\n').encode()
                + b'[containers]\ndefault_capabilities=[]\nenv=[]\n')
        return {'containers.conf': containers, 'storage.conf': storage}

    def require_helpers(self, deadline):
        if not self.helper_pins: raise BoundaryError('reviewed native system helper pins required')
        parent = _directory('/usr/bin')
        try:
            for path, expected in self.helper_pins:
                fd = os.open(Path(path).name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=parent)
                try:
                    before = os.fstat(fd)
                    mapping = path in ('/usr/bin/newuidmap', '/usr/bin/newgidmap')
                    if (not stat.S_ISREG(before.st_mode) or before.st_uid != 0 or before.st_nlink != 1
                            or before.st_mode & 0o022 or not before.st_mode & 0o111
                            or (before.st_mode & 0o6000) != (0o4000 if mapping else 0)
                            or not 0 < before.st_size <= MAX_EXECUTABLE or 'security.capability' in os.listxattr(fd)):
                        raise BoundaryError('system helper custody or privilege differs from reviewed policy')
                    observed, size = hashlib.sha256(), 0
                    while True:
                        if time.monotonic() >= deadline: raise BoundaryError('system helper verification deadline exceeded')
                        block = os.read(fd, min(1024 * 1024, MAX_EXECUTABLE + 1 - size))
                        if not block: break
                        size += len(block); observed.update(block)
                        if size > MAX_EXECUTABLE: raise BoundaryError('system helper exceeds bound')
                    if (size != before.st_size or observed.hexdigest() != expected
                            or _identity(before) != _identity(os.fstat(fd))):
                        raise BoundaryError('system helper differs from its reviewed pin')
                finally: os.close(fd)
        finally: os.close(parent)

    def require_configuration(self):
        # Native setup stages these two reviewed non-secret files once. No
        # default system/user hooks or storage program may override them.
        from .handoff import _read
        fd = _directory(self.home + '/.loopn-policy', private=True)
        try:
            if set(os.listdir(fd)) != set(self.configuration): raise BoundaryError('unexpected worker configuration')
            for name, expected in self.configuration.items():
                raw = _read(fd, name, 8192, time.monotonic() + PROCESS_SECONDS)
                if raw != expected: raise BoundaryError('worker configuration differs from its approved digest')
        finally: os.close(fd)


def _arguments(arguments):
    if (not isinstance(arguments, tuple) or not 3 <= len(arguments) <= 160
            or arguments[0] != 'container' or arguments[1] not in ('create', 'exists', 'inspect', 'start', 'kill', 'rm')
            or any(not isinstance(arg, str) or not arg or len(arg) > 1024
                   or any(ord(c) < 32 or ord(c) == 127 for c in arg) for arg in arguments)):
        raise BoundaryError('bounded worker-generated Podman arguments required')
    # Creation arguments come only from the service-validated frozen JobPlan.
    # Audit the complete positional recipe again here: no extra hook, mount,
    # privilege, remote connection or environment flag can reach the binary.
    # Other operations never accept flags, names for writes, or ID prefixes.
    from .podman import container_id
    if arguments[1] == 'create':
        from .podman import ARGUMENT_TEMPLATES, OfflineJobPolicy
        if not re.fullmatch(r'--name=loopn-job-[0-9a-f]{32}', arguments[2]):
            raise BoundaryError('exact job creation name required')
        values = {}
        patterns = {'memory_bytes': r'[0-9]{1,12}', 'scratch_bytes': r'[0-9]{1,12}', 'pids': r'[0-9]{1,4}',
                    'cpus': r'[0-9]', 'runtime_seconds': r'[0-9]{1,4}', 'source': r'/[^,\r\n\x00]+',
                    'executable': r'/[A-Za-z0-9_./+-]+'}
        if len(arguments) < 3 + len(ARGUMENT_TEMPLATES) + 4:
            raise BoundaryError('complete fixed job creation recipe required')
        for template, argument in zip(ARGUMENT_TEMPLATES, arguments[3:]):
            expression = ''
            for literal, field, spec, conversion in string.Formatter().parse(template):
                expression += re.escape(literal)
                if field is not None:
                    if field not in patterns or spec or conversion:
                        raise BoundaryError('unreviewed worker recipe field')
                    expression += '(?P<' + field + '>' + patterns[field] + ')'
            match = re.fullmatch(expression, argument)
            if match is None: raise BoundaryError('worker creation recipe differs')
            for key, value in match.groupdict().items():
                if key in values and values[key] != value: raise BoundaryError('worker resource recipe conflicts')
                values[key] = value
        source = Path(values['source'])
        if (source.name != 'source' or len(source.parts) < 5 or str(source) != values['source']
                or '..' in source.parts or '..' in Path(values['executable']).parts
                or not re.fullmatch(r'[0-9a-f]{32}', source.parent.name)
                or not 1 <= int(values['runtime_seconds']) <= 3600):
            raise BoundaryError('worker source/executable recipe differs')
        OfflineJobPolicy(str(source.parent.parent), **{key: int(values[key]) for key in ('memory_bytes', 'scratch_bytes', 'pids', 'cpus')})
        tail = arguments[3 + len(ARGUMENT_TEMPLATES):]
        for arg, label, pattern in zip(tail, ('envelope', 'job', 'plan'), (r'[0-9a-f]{64}', r'[0-9a-f]{32}', r'[0-9a-f]{64}')):
            if not re.fullmatch(r'--label=io\.loopn\.' + label + '=' + pattern, arg):
                raise BoundaryError('worker ownership labels differ')
        if tail[1].split('=')[-1] != arguments[2].removeprefix('--name=loopn-job-'):
            raise BoundaryError('worker name and job label differ')
        if not re.fullmatch(r'sha256:[0-9a-f]{64}', tail[3]):
            raise BoundaryError('local immutable image required')
    elif arguments[1] == 'kill':
        if len(arguments) != 4 or arguments[2] != '--signal=KILL':
            raise BoundaryError('only owned container KILL supported')
        container_id(arguments[3])
    elif arguments[1] in ('start', 'rm'):
        if len(arguments) != 3: raise BoundaryError('only exact container mutation supported')
        container_id(arguments[2])
    elif arguments[1] in ('exists', 'inspect'):
        if len(arguments) != 3: raise BoundaryError('only one container observation supported')
        if not re.fullmatch(r'(?:[0-9a-f]{64}|loopn-job-[0-9a-f]{32})', arguments[2]):
            raise BoundaryError('exact owned container observation required')
    return GLOBALS + arguments


def _stop_cli(process):
    """Bounded best effort for our CLI process group; never a job stop proof."""
    try:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=REAP_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        pass  # original operation remains UNKNOWN in both durable journals


def require_job_arguments(ident, plan, arguments, row):
    """Bind the checked native recipe/target back to the durable worker job."""
    from .podman import job_name
    opaque_id(ident)
    if row is None or row['plan'] != encode(plan.document):
        raise BoundaryError('native IO differs from its durable job subject')
    from .agent import AgentPlan
    if isinstance(plan, AgentPlan):
        # A separate, locally recompiled client recipe. It never passes the
        # verifier recipe's parser or admits caller-supplied flags.
        if not isinstance(arguments, tuple) or len(arguments) < 3:
            raise BoundaryError('typed agent IO recipe required')
        if arguments[1] == 'create':
            if arguments != plan.create_arguments(ident): raise BoundaryError('agent creation recipe differs')
        elif arguments[1] == 'start':
            if row['container_id'] is None or arguments != ('container', 'start', '--attach', '--interactive', row['container_id']):
                raise BoundaryError('agent start requires exact attached IO')
        else: _arguments(arguments)
    else:
        _arguments(arguments)
    kind = arguments[1]
    known = row['container_id']
    if kind == 'create':
        valid = arguments == plan.create_arguments(ident)
    elif kind in ('exists', 'inspect'):
        valid = arguments[2] == (known or job_name(ident))
    else:
        valid = known is not None and arguments[-1] == known
    if not valid: raise BoundaryError('native IO recipe or target differs from its owned job')


def _collect(process, *, clock=time.monotonic):
    deadline, chunks, size = clock() + PROCESS_SECONDS, [], 0
    try:
        os.set_blocking(process.stdout.fileno(), False)
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while selector.get_map():
                remaining = deadline - clock()
                if remaining <= 0: raise BackendError('worker CLI deadline exceeded')
                if not selector.select(remaining): raise BackendError('worker CLI deadline exceeded')
                block = os.read(process.stdout.fileno(), min(65536, MAX_RESPONSE + 1 - size))
                if not block:
                    selector.unregister(process.stdout)
                else:
                    size += len(block)
                    if size > MAX_RESPONSE: raise BackendError('worker CLI output exceeds bounds')
                    chunks.append(block)
            remaining = deadline - clock()
            if remaining <= 0: raise BackendError('worker CLI deadline exceeded')
            code = process.wait(timeout=remaining)
        return Reply(code, b''.join(chunks))
    except BaseException:
        _stop_cli(process)
        raise
    finally:
        process.stdout.close()


class WorkerPodmanTransport:
    simulated = False

    def __init__(self, policy, *, scopes=None, identity=None):
        if not isinstance(policy, PodmanProcessPolicy):
            raise BoundaryError('typed worker process policy required')
        self.policy = policy
        self.scopes, self.identity_policy = scopes, identity
        self.guards = {}
        if scopes is not None:
            from .cgroups import CgroupRegistry
            from .native_policy import WorkerIdentityPolicy
            if (not isinstance(scopes, CgroupRegistry) or scopes.simulated
                    or scopes.policy.identity != policy.cgroup_policy_digest
                    or scopes.policy.worker_binding != policy.binding.identity
                    or not isinstance(identity, WorkerIdentityPolicy) or identity.binding != policy.binding
                    or identity.identity != policy.identity_policy_digest or policy.python_sha256 is None):
                raise BoundaryError('native job containment/identity policy mismatch')

    def request(self, arguments):
        require_native_execution()
        raise BoundaryError('native IO requires a frozen job context')

    def request_for_job(self, ident, plan, arguments):
        require_native_execution()
        return self._execute(arguments, ident=ident, plan=plan)

    def finish_guard(self, ident):
        guard = self.guards.pop(ident, None)
        if guard is not None:
            process, control = guard
            try:
                os.write(control, b'D')
            except OSError: pass
            finally: os.close(control)
            try: process.wait(timeout=REAP_SECONDS)
            except subprocess.TimeoutExpired: pass  # still targets only its sealed old scope

    def _guard(self, ident, plan, interpreter):
        require_native_execution()
        if ident in self.guards:
            if self.guards[ident][0].poll() is not None: raise BoundaryError('owned job watchdog exited')
            return
        _, pin = self.scopes._row(ident, plan)
        deadline = self.scopes.ledger.db.execute('SELECT deadline FROM worker_jobs WHERE id=?', (ident,)).fetchone()[0]
        if time.time() >= deadline: raise BoundaryError('owned job budget expired before watchdog')
        events = kill = reader = writer = ready_read = ready_write = supervisor = None
        try:
            events, kill = self.scopes.driver.guard_files(ident, pin)
            reader, writer = os.pipe2(os.O_CLOEXEC)
            ready_read, ready_write = os.pipe2(os.O_CLOEXEC)
            from .supervision import supervisor_watch
            supervisor = supervisor_watch()
            process = subprocess.Popen(('/proc/self/fd/' + str(interpreter), '-I', '-S', '-c', DEADLINE_GUARD,
                str(events), str(kill), str(reader), str(ready_write), str(deadline), str(supervisor)), stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
                pass_fds=(interpreter, events, kill, reader, ready_write, supervisor), env=self.policy.environment, cwd=self.policy.home,
                start_new_session=True)
            os.close(ready_write); ready_write = None
            import select
            if not select.select([ready_read], [], [], REAP_SECONDS)[0] or os.read(ready_read, 1) != b'R' or process.poll() is not None:
                _stop_cli(process)
                raise BoundaryError('owned cgroup watchdog did not acknowledge readiness')
            self.guards[ident] = process, writer
            writer = None  # owned until drain or parent death
        finally:
            for fd in (events, kill, reader, writer, ready_read, ready_write, supervisor):
                if fd is not None: os.close(fd)

    def _execute(self, arguments, *, ident=None, plan=None, attached=False):
        require_native_execution()  # cannot bypass by changing a fixture marker
        if os.getuid() != self.policy.binding.worker_uid or os.geteuid() != os.getuid():
            raise BoundaryError('separate rootless worker identity required')
        if self.scopes is None or self.identity_policy is None:
            raise BoundaryError('native kernel cgroup and worker identity enrollment required')
        self.identity_policy.require_current()
        self.policy.require_configuration()
        opaque_id(ident)
        from .podman import JobPlan
        from .agent import AgentPlan
        if not isinstance(plan, (JobPlan, AgentPlan)) or plan.simulated:
            raise BoundaryError('native IO requires the exact native job plan')
        row = self.scopes.ledger.db.execute('SELECT * FROM worker_jobs WHERE id=?', (ident,)).fetchone()
        require_job_arguments(ident, plan, arguments, row)
        if isinstance(plan, AgentPlan) and arguments[1] in ('create', 'start'):
            if attached != (arguments[1] == 'start'):
                raise BoundaryError('agent start requires its bounded attached transport')
            argv = GLOBALS + arguments
        else:
            if attached: raise BoundaryError('only an agent may use attached IO')
            argv = _arguments(arguments)
        launching = arguments[1] in ('create', 'start')
        require_native_execution('job_launch' if launching else 'cleanup',plan=plan)
        if launching:
            self.scopes.launchable(ident, plan)
            # Force payload cgroups under the same aggregate job boundary as
            # the CLI/conmon, independently of user/system cgroup defaults.
            argv = ('--cgroup-manager=cgroupfs', *argv)
            if arguments[1] == 'create':
                index = len(GLOBALS) + 3 + 1
                argv = argv[:index] + ('--cgroup-parent=' + self.scopes.policy.path(ident).removeprefix('/sys/fs/cgroup'),) + argv[index:]
        directories, binary, interpreter, reader, writer = [], None, None, None, None
        membership = ack_read = ack_write = None
        try:
            for path in (self.policy.home, self.policy.runtime_directory):
                directories.append(_directory(path, private=True))
            parent = _directory('/usr/bin')
            try:
                binary = os.open('podman', os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
            finally:
                os.close(parent)
            before = os.fstat(binary)
            if (not stat.S_ISREG(before.st_mode) or before.st_uid != 0 or before.st_nlink != 1
                    or before.st_mode & 0o6022 or not before.st_mode & 0o111
                    or not 0 < before.st_size <= MAX_EXECUTABLE):
                raise BoundaryError('system Podman executable custody mismatch')
            if 'security.capability' in os.listxattr(binary):
                raise BoundaryError('Podman executable has unreviewed file capabilities')
            observed, count, deadline = hashlib.sha256(), 0, time.monotonic() + PROCESS_SECONDS
            self.policy.require_helpers(deadline)
            while True:
                if time.monotonic() >= deadline: raise BackendError('Podman executable check timed out')
                block = os.read(binary, min(1024 * 1024, MAX_EXECUTABLE + 1 - count))
                if not block: break
                count += len(block); observed.update(block)
                if count > MAX_EXECUTABLE: raise BoundaryError('Podman executable exceeds bounds')
            if (count != before.st_size or observed.hexdigest() != self.policy.binary_sha256
                    or _identity(before) != _identity(os.fstat(binary))):
                raise BoundaryError('system Podman executable differs from the reviewed pin')
            # Execute the checked descriptor, not a PATH lookup or a later
            # filename replacement. No credential, stdin payload or shell.
            if launching:
                # Python's -I -S disables environment/site/startup imports. The
                # child waits on a private pipe, so it cannot exec/fork source
                # before the parent confirms kernel cgroup placement.
                path = Path('/usr/bin/python3').resolve()
                for item in (path, *path.parents):
                    info = item.stat()
                    if info.st_uid != 0 or info.st_mode & 0o022: raise BoundaryError('unsafe system launcher interpreter')
                interpreter = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
                before_python = os.fstat(interpreter)
                if (not stat.S_ISREG(before_python.st_mode) or before_python.st_nlink != 1
                        or before_python.st_mode & 0o6022 or not before_python.st_mode & 0o111
                        or not 0 < before_python.st_size <= MAX_EXECUTABLE
                        or 'security.capability' in os.listxattr(interpreter)):
                    raise BoundaryError('unsafe system launcher interpreter')
                observed_python = hashlib.sha256()
                while True:
                    if time.monotonic() >= deadline: raise BackendError('launcher verification deadline exceeded')
                    block = os.read(interpreter, 1024 * 1024)
                    if not block: break
                    observed_python.update(block)
                if (observed_python.hexdigest() != self.policy.python_sha256
                        or _identity(before_python) != _identity(os.fstat(interpreter))):
                    raise BoundaryError('launcher interpreter differs from reviewed pin')
                self._guard(ident, plan, interpreter)
                membership = self.scopes.attachment_file(ident, plan)
                reader, writer = os.pipe2(os.O_CLOEXEC)
                ack_read, ack_write = os.pipe2(os.O_CLOEXEC)
                process = subprocess.Popen(('/proc/self/fd/' + str(interpreter), '-I', '-S', '-c', BLOCKED_EXEC,
                    str(reader), str(binary), str(interpreter), str(membership), str(ack_write), *argv), stdin=subprocess.PIPE if attached else subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, cwd=self.policy.home, env=self.policy.environment,
                    close_fds=True, pass_fds=(binary, interpreter, reader, membership, ack_write), start_new_session=True)
                os.close(reader); reader = None
                os.close(membership); membership = None
                os.close(ack_write); ack_write = None
                try:
                    import select
                    if not select.select([ack_read], [], [], REAP_SECONDS)[0] or os.read(ack_read, 1) != b'A':
                        raise BoundaryError('blocked child did not acknowledge self-placement')
                    self.scopes.attach(ident, plan, process)
                    if os.write(writer, b'R') != 1: raise BoundaryError('launcher release was not sent')
                except BaseException:
                    _stop_cli(process); process.stdout.close()
                    if process.stdin is not None: process.stdin.close()
                    raise
                finally:
                    os.close(writer); writer = None
            else:
                # Observation/cleanup CLI is trusted worker code outside the
                # payload cgroup. It cannot launch a job or attach to source.
                process = subprocess.Popen(('/proc/self/fd/' + str(binary), *argv),
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    cwd=self.policy.home, env=self.policy.environment, close_fds=True,
                    pass_fds=(binary,), start_new_session=True)
            return process if attached else _collect(process)
        except (Exception, KeyboardInterrupt):
            raise BackendError('worker CLI outcome unavailable; reconciliation required') from None
        finally:
            if binary is not None: os.close(binary)
            for fd in (interpreter, reader, writer, membership, ack_read, ack_write):
                if fd is not None: os.close(fd)
            for directory in directories: os.close(directory)
