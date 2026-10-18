"""Native client/relay custody and explicit recorded IO, never native admission.

The trusted relay and Podman driver self-place in the same pinned job cgroup
before exec. The independent existing watchdog owns the aggregate deadline.
Raw JSONL stays in bounded volatile memory; only drained source can return.
"""
from contextlib import contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import select
import selectors
import socket
import stat
import subprocess
import threading
import time

from loopn.store import encode
from .agent_store import runtime_receipt
from .codex import MAX_STREAM, strict_json
from .contracts import BoundaryError, require_native_execution
from .podman import PodmanBackend
from .relay_runtime import create_listener
from .runtime import _directory, _identity
from .worker_process import WorkerPodmanTransport, MAX_EXECUTABLE, REAP_SECONDS, _stop_cli


RELAY_EXEC = '''import os,sys
gate,binary,interpreter,membership,ack=map(int,sys.argv[1:6])
os.close(interpreter); os.set_inheritable(binary,False)
os.write(membership,b'0\\n'); os.close(membership)
os.write(ack,b'A'); os.close(ack)
ready=os.read(gate,1); os.close(gate)
if ready!=b'R': os._exit(125)
os.execve('/proc/self/fd/'+str(binary),['python3',*sys.argv[6:]],dict(os.environ))
'''


@contextmanager
def checked_python(expected):
    require_native_execution()
    path = Path('/usr/bin/python3').resolve()
    for item in (path, *path.parents):
        info = item.stat()
        if info.st_uid != 0 or info.st_mode & 0o022: raise BoundaryError('system interpreter custody differs')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or before.st_mode & 0o6022
                or not before.st_mode & 0o111 or not 0 < before.st_size <= MAX_EXECUTABLE
                or 'security.capability' in os.listxattr(fd)):
            raise BoundaryError('system interpreter custody differs')
        value, size, deadline = hashlib.sha256(), 0, time.monotonic() + 10
        while True:
            if time.monotonic() >= deadline: raise BoundaryError('system interpreter check expired')
            block = os.read(fd, min(1024 * 1024, MAX_EXECUTABLE + 1 - size))
            if not block: break
            size += len(block); value.update(block)
            if size > MAX_EXECUTABLE: raise BoundaryError('system interpreter exceeds bound')
        if (size != before.st_size or value.hexdigest() != expected
                or _identity(before) != _identity(os.fstat(fd))):
            raise BoundaryError('system interpreter pin differs')
        yield fd
    finally: os.close(fd)


def collect_attached(process, prompt, deadline, output, device_auth=False):
    """No journal access in this thread. All pipes, bytes and waits are bounded."""
    chunks, size, view = [], 0, memoryview(prompt)
    prompt = None
    try:
        for stream in (process.stdin, process.stdout): os.set_blocking(stream.fileno(), False)
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdin, selectors.EVENT_WRITE)
            selector.register(process.stdout, selectors.EVENT_READ)
            while selector.get_map():
                if time.time() >= deadline: raise BoundaryError('attached stream deadline expired')
                for key, events in selector.select(.1):
                    stream = key.fileobj
                    if events & selectors.EVENT_WRITE:
                        if view:
                            try: count = os.write(stream.fileno(), view[:16384])
                            except BlockingIOError: continue
                            if count <= 0: raise BoundaryError('attached prompt write failed')
                            view = view[count:]
                        if not view: selector.unregister(stream); stream.close(); view = None
                    if events & selectors.EVENT_READ:
                        try: data = os.read(stream.fileno(), min(65536, MAX_STREAM + 1 - size))
                        except BlockingIOError: continue
                        if not data: selector.unregister(stream)
                        else:
                            chunks.append(data); size += len(data)
                            if device_auth:
                                from .supervision import device_code
                                device_code(b''.join(chunks))
                            if size > MAX_STREAM: raise BoundaryError('attached stream exceeds bound')
            code = process.wait(timeout=min(REAP_SECONDS, max(.001, deadline - time.time())))
        output.append((b''.join(chunks), code))
    except Exception:
        _stop_cli(process); output.append((b'', 125))
    finally:
        for stream in (process.stdin, process.stdout):
            if not stream.closed: stream.close()


class NativeAgentProcess:
    simulated = False

    def __init__(self, transport, boundary, manifest, *, source_root):
        if (type(transport) is not WorkerPodmanTransport or transport.scopes is None
                or transport.policy.identity != boundary.worker_process_digest
                or manifest.identity != boundary.client.runtime_digest
                or transport.scopes.policy.identity != boundary.cgroup_policy_digest):
            raise BoundaryError('native client process enrollment differs')
        self.transport, self.boundary, self.manifest = transport, boundary, manifest
        self.scopes, self.source_root = transport.scopes, str(source_root)
        self.backend, self.relays, self.active = PodmanBackend(transport), None, {}
        self.observations,self.auth_before={},{}

    def bind(self, relays):
        if self.relays is not None or relays.scopes is not self.scopes: raise BoundaryError('relay custody cannot change')
        self.relays = relays
        self.scopes.ledger.db.execute('''CREATE TABLE IF NOT EXISTS worker_agent_effects(
            job_id TEXT NOT NULL, kind TEXT NOT NULL, state TEXT NOT NULL, PRIMARY KEY(job_id,kind))''')

    def preflight(self, plan, profile):
        require_native_execution()
        from .model_artifacts import observe, read_artifact
        if Path(self.source_root) != Path(__file__).resolve().parent or observe(self.source_root) != self.boundary.helper_digest:
            raise BoundaryError('loaded client/relay implementation differs from approved artifact digest')
        self.transport.identity_policy.require_current()
        self.transport.policy.require_configuration()
        self.boundary.require(profile, plan.envelope)
        runtime_receipt(self.boundary.runtime_root, self.manifest, profile, plan.envelope)
        if plan.purpose=='device_auth':
            require_native_execution('authenticate',envelope=plan.envelope)
            fd=_directory(self.boundary.auth_root,private=True)
            try:
                if os.listdir(fd): raise BoundaryError('device enrollment requires an empty dedicated auth directory')
            finally: os.close(fd)
        else:
            self.boundary.client.require_auth_metadata(self.boundary.auth_root)
            info=os.stat(self.boundary.auth_root+'/auth.json',follow_symlinks=False)
            self.auth_before[plan.envelope.attempt_id]=(info.st_dev,info.st_ino,info.st_mtime_ns)
        fd = _directory(self.source_root)
        try:
            self.code_mode_init=read_artifact(fd,'code_mode_init.py',65536,time.monotonic()+10)
            return read_artifact(fd, 'client_init.py', 65536, time.monotonic() + 10)
        finally: os.close(fd)

    def _relay(self, plan, lease):
        require_native_execution()
        ident = plan.envelope.attempt_id
        if self.relays is None or self.relays._lease(ident, plan)[0]['state'] != 'DISPATCHING':
            raise BoundaryError('relay lacks single-dispatch authority')
        _, pin = self.scopes._row(ident, plan)
        listener, endpoint_pin = create_listener(self.boundary.relay_root, lease,
            self.transport.identity_policy, self.scopes)
        spec = {'binding': self.boundary.binding.__dict__,
            'identity': {'primary_gid': self.transport.identity_policy.primary_gid,
                         'supplementary_gids': self.transport.identity_policy.supplementary_gids},
            'policy': self.boundary.relay.__dict__, 'cgroups': self.scopes.policy.__dict__,
            'lease': lease.__dict__, 'pin': pin}
        opened, process = [], None
        try:
            self.relays.endpoint(ident, plan, endpoint_pin)
            config = os.memfd_create('loopn-relay', os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING); opened.append(config)
            raw = encode(spec).encode()
            if len(raw) > 32768 or os.write(config, raw) != len(raw): raise BoundaryError('relay config write failed')
            fcntl.fcntl(config, fcntl.F_ADD_SEALS, fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL)
            meter_read,meter_write=os.pipe2(os.O_CLOEXEC|os.O_NONBLOCK);opened.extend((meter_read,meter_write))
            control, controller = os.pipe2(os.O_CLOEXEC); opened.extend((control, controller))
            ready, notify = os.pipe2(os.O_CLOEXEC); opened.extend((ready, notify))
            gate, release = os.pipe2(os.O_CLOEXEC); opened.extend((gate, release))
            ack, answer = os.pipe2(os.O_CLOEXEC); opened.extend((ack, answer))
            membership = self.scopes.attachment_file(ident, plan); opened.append(membership)
            with checked_python(self.transport.policy.python_sha256) as interpreter:
                target = os.dup(interpreter); opened.append(target)
                self.transport._guard(ident, plan, interpreter)
                code = ("import sys;sys.dont_write_bytecode=True;sys.pycache_prefix='/dev/null';sys.path.insert(0," + repr(str(Path(self.source_root).parent.parent))
                        + ');from loopn.engineering.supervision import bind_supervised;bind_supervised(\"worker\");from loopn.engineering.relay_entry import main;main()')
                process = subprocess.Popen(('/proc/self/fd/' + str(interpreter), '-I', '-S', '-c', RELAY_EXEC,
                    str(gate), str(target), str(interpreter), str(membership), str(answer), '-I', '-S', '-c', code,
                    str(config), str(listener.fileno()), str(control), str(notify),str(meter_write)),
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}, cwd=self.source_root,
                    close_fds=True, pass_fds=(interpreter, target, gate, membership, answer, config, listener.fileno(), control, notify,meter_write),
                    start_new_session=True)
                for fd in (gate, membership, answer, control, notify,meter_write): os.close(fd); opened.remove(fd)
                if not select.select([ack], [], [], REAP_SECONDS)[0] or os.read(ack, 1) != b'A':
                    raise BoundaryError('relay self-placement was not acknowledged')
                self.scopes.attach(ident, plan, process)
                if os.write(release, b'R') != 1: raise BoundaryError('relay launch was not released')
                os.close(release); opened.remove(release)
                if not select.select([ready], [], [], REAP_SECONDS)[0] or os.read(ready, 1) != b'R' or process.poll() is not None:
                    raise BoundaryError('relay readiness was not observed')
                opened.remove(controller);opened.remove(meter_read)
                return process, controller,meter_read
        except BaseException:
            if process is not None: _stop_cli(process)
            raise
        finally:
            listener.close()
            for fd in opened: os.close(fd)

    def start(self, plan, lease):
        require_native_execution('agent',plan=plan)
        ident = plan.envelope.attempt_id
        if ident in self.active or plan.cleanup_only: raise BoundaryError('native agent cannot be replayed')
        relay, control,meter = self._relay(plan, lease)
        self.active[ident] = {'relay': relay, 'control': control, 'meter':meter,'process': None, 'thread': None, 'output': []}
        self.scopes.ledger.db.execute("INSERT INTO worker_agent_effects VALUES(?,'CREATE','DISPATCHING')", (ident,))
        cid = self.backend.create(ident, plan)
        self.scopes.ledger.db.execute('UPDATE worker_jobs SET container_id=? WHERE id=?', (cid, ident))
        self.scopes.ledger.db.execute("UPDATE worker_agent_effects SET state='OBSERVED' WHERE job_id=? AND kind='CREATE'", (ident,))
        observation = self.backend.inspect(ident, plan, cid)
        if observation is None or observation.state not in ('created', 'configured'):
            raise BoundaryError('new agent container identity/state unavailable')
        self.scopes.ledger.db.execute("INSERT INTO worker_agent_effects VALUES(?,'START','DISPATCHING')", (ident,))
        process = self.transport._execute(('container', 'start', '--attach', '--interactive', cid),
                                          ident=ident, plan=plan, attached=True)
        slot = self.active[ident]; slot['process'] = process
        thread = threading.Thread(target=collect_attached, args=(process, plan.invocation.stdin, plan.deadline, slot['output'],plan.purpose=='device_auth'), daemon=True)
        slot['thread'] = thread; thread.start()

    def _observe(self, plan):
        ident = plan.envelope.attempt_id
        row = self.scopes.ledger.db.execute('SELECT * FROM worker_jobs WHERE id=?', (ident,)).fetchone()
        if row is None or row['plan'] != encode(plan.document): raise BoundaryError('agent container subject changed')
        result = self.backend.inspect(ident, plan, row['container_id'])
        if result is not None and not self.scopes.ledger.db.execute(
                "SELECT 1 FROM worker_agent_effects WHERE job_id=? AND kind='CREATE'", (ident,)).fetchone():
            raise BoundaryError('agent container has no durable create dispatch intent')
        if result is not None and row['container_id'] is None:
            # This is reconciliation of an existing dispatched create only;
            # the caller has already fenced producers before final removal.
            self.scopes.ledger.db.execute('UPDATE worker_jobs SET container_id=? WHERE id=?', (result.ident, ident))
        return result

    def result(self, plan):
        require_native_execution()
        slot = self.active.get(plan.envelope.attempt_id)
        if slot is None: raise BoundaryError('agent stream lost; cleanup required, never restart')
        if not slot['output']: return None
        observed = self._observe(plan)
        if observed is None or observed.exit_code is None: raise BoundaryError('agent exit is not observed')
        stream, code = slot['output'][0]
        return stream, code if code == observed.exit_code else 125

    def stop(self, plan):
        require_native_execution()
        slot = self.active.get(plan.envelope.attempt_id)
        if slot is not None and slot['control'] is not None:
            os.close(slot['control']); slot['control'] = None
        # Actual recursive kill/empty evidence is issued by CgroupRegistry.
        # Do not rely on an early container absence or CLI process-group exit.

    def drained(self, plan):
        require_native_execution()
        ident = plan.envelope.attempt_id
        row, pin = self.scopes._row(ident, plan)
        if row['state'] != 'DRAINED' or not self.scopes.driver.empty(ident, pin):
            raise BoundaryError('agent descendants are not confirmed drained')
        observed = self._observe(plan)
        if observed is not None:
            if observed.state not in ('created', 'configured', 'exited', 'stopped', 'dead'):
                raise BoundaryError('container outlived its empty job scope')
            self.backend.remove(observed.ident, ident=ident, plan=plan)
            if self._observe(plan) is not None: raise BoundaryError('owned container removal unconfirmed')
        relay_row, _ = self.relays._lease(ident, plan)
        endpoint = relay_row['endpoint_pin']
        root = _directory(self.boundary.relay_root, private=True)
        try:
            try: info = os.stat(ident + '.sock', dir_fd=root, follow_symlinks=False)
            except FileNotFoundError: info = None
            if info is not None:
                if (endpoint is None or not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid()
                        or stat.S_IMODE(info.st_mode) != 0o600
                        or strict_json(endpoint) != [info.st_dev, info.st_ino]):
                    raise BoundaryError('uncertain relay endpoint retained for owner reconciliation')
                os.unlink(ident + '.sock', dir_fd=root)
        finally: os.close(root)
        slot = self.active.pop(ident, None)
        if slot:
            meter_bytes=b''
            try:
                while True:
                    block=os.read(slot['meter'],64)
                    if not block: break
                    meter_bytes+=block
                    if len(meter_bytes)>32 or set(meter_bytes)-set(b'AM'): raise BoundaryError('relay observation exceeds reviewed bounds')
            except BlockingIOError: pass
            finally: os.close(slot['meter'])
            replaced=False
            if ident in self.auth_before:
                self.boundary.client.require_auth_metadata(self.boundary.auth_root)
                info=os.stat(self.boundary.auth_root+'/auth.json',follow_symlinks=False)
                old=self.auth_before.pop(ident)
                replaced=(info.st_dev,info.st_ino)!=(old[0],old[1])
            self.observations[ident]={'model_connections':meter_bytes.count(b'M'),'auth_connections':meter_bytes.count(b'A'),'auth_replaced':replaced}
            for name in ('relay', 'process'):
                if slot[name] is not None: _stop_cli(slot[name])
            if slot['thread'] is not None:
                slot['thread'].join(timeout=REAP_SECONDS)
                if slot['thread'].is_alive(): raise BoundaryError('owned attached stream did not terminate')
        self.transport.finish_guard(ident)


class RecordedAgentProcess:
    """Offline fixture only: never invokes Codex, a container, auth or network."""
    simulated = True

    def __init__(self, scopes, boundary, *, stream=b'', exit_code=0, edit=None):
        if scopes.simulated is not True: raise BoundaryError('recorded agent needs recorded cgroups')
        self.scopes, self.boundary, self.stream, self.exit_code, self.edit = scopes, boundary, stream, exit_code, edit
        self.relays, self.started, self.stopped, self.completed = None, set(), set(), False

    def bind(self, relays):
        if self.relays is not None or relays.scopes is not self.scopes: raise BoundaryError('recorded relay custody differs')
        self.relays = relays

    def _require(self):
        if self.simulated is not True: raise BoundaryError('recorded IO cannot be relabelled native')

    def start(self, plan, lease):
        self._require(); lease.require(plan, self.boundary.relay)
        ident = plan.envelope.attempt_id
        if ident in self.started: raise BoundaryError('recorded agent already dispatched')
        self.started.add(ident)
        self.scopes.driver.live[ident] = True
        if self.edit is not None: self.edit(Path(self.boundary.paths(plan.envelope)['workspace']))

    def result(self, plan):
        self._require()
        return (self.stream, self.exit_code) if self.completed else None

    def stop(self, plan):
        self._require(); self.stopped.add(plan.envelope.attempt_id)

    def drained(self, plan):
        self._require()
        if self.scopes._row(plan.envelope.attempt_id, plan)[0]['state'] != 'DRAINED':
            raise BoundaryError('recorded export before drained scope')
