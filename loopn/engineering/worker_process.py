"""Dormant bounded Podman IO for the separate worker, never a host fallback.

No constructor or planner opens a file or runs a command. Both native entry
points require the still-unavailable enrollment gate before IO. CLI process
group cleanup is not container/cgroup descendant-stop evidence.
"""
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import selectors
import signal
import stat
import subprocess
import string
import time

from loopn.store import fingerprint
from .contracts import BoundaryError, digest, require_native_execution
from .podman import BackendError, MAX_RESPONSE, Reply
from .runtime import _directory, _identity
from .worker import WorkerBinding


PROCESS_SECONDS = 10
REAP_SECONDS = 2
MAX_EXECUTABLE = 128 * 1024 * 1024
GLOBALS = ('--remote=false', '--log-level=error', '--events-backend=none')


@dataclass(frozen=True)
class PodmanProcessPolicy:
    binding: WorkerBinding
    binary_sha256: str
    home: str
    runtime_directory: str

    def __post_init__(self):
        if not isinstance(self.binding, WorkerBinding):
            raise BoundaryError('reviewed worker process identity required')
        digest(self.binary_sha256)
        for value in (self.home, self.runtime_directory):
            path = Path(value) if isinstance(value, str) else None
            if (path is None or not path.is_absolute() or str(path) != value or len(path.parts) < 3
                    or '..' in path.parts or any(ord(c) < 33 or ord(c) == 127 for c in value)):
                raise BoundaryError('canonical private worker runtime directories required')

    @property
    def identity(self):
        return fingerprint({'schema': 'loopn.podman-process.v1', 'binding': self.binding.identity,
            'binary': '/usr/bin/podman', 'sha256': self.binary_sha256, 'version': '4.9.3',
            'home': self.home, 'runtime_directory': self.runtime_directory, 'globals': GLOBALS,
            'seconds': PROCESS_SECONDS, 'stdout_bytes': MAX_RESPONSE, 'stderr': 'discard',
            'ambient_environment': False, 'retries': 0})

    @property
    def environment(self):
        # Construct from scratch: no GH/API/SSH/Codex/proxy/CONTAINER_HOST or
        # desktop login environment is inherited. These directories must be
        # worker-only; neither is a container mount in the offline job recipe.
        return {'PATH': '/usr/bin:/bin', 'HOME': self.home, 'XDG_RUNTIME_DIR': self.runtime_directory,
                'XDG_CONFIG_HOME': self.home + '/.config', 'LANG': 'C.UTF-8'}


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

    def __init__(self, policy):
        if not isinstance(policy, PodmanProcessPolicy):
            raise BoundaryError('typed worker process policy required')
        self.policy = policy

    def request(self, arguments):
        require_native_execution()
        return self._execute(arguments)

    def _execute(self, arguments):
        require_native_execution()  # cannot bypass by changing a fixture marker
        if os.getuid() != self.policy.binding.worker_uid or os.geteuid() != os.getuid():
            raise BoundaryError('separate rootless worker identity required')
        argv = _arguments(arguments)
        directories, binary = [], None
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
            observed, count, deadline = hashlib.sha256(), 0, time.monotonic() + PROCESS_SECONDS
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
            process = subprocess.Popen(('/proc/self/fd/' + str(binary), *argv),
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                cwd=self.policy.home, env=self.policy.environment, close_fds=True,
                pass_fds=(binary,), start_new_session=True)
            return _collect(process)
        except (Exception, KeyboardInterrupt):
            raise BackendError('worker CLI outcome unavailable; reconciliation required') from None
        finally:
            if binary is not None: os.close(binary)
            for directory in directories: os.close(directory)
