"""Separate-worker protocol and durable dispatch. Native entry points stay shut.

Only an enrolled controller UID may connect to the native Unix socket. Worker
policy and profiles are local trusted inputs, never negotiated over the wire.
No arbitrary paths, Podman arguments, credentials, logs or shell RPC exist.
"""
from dataclasses import dataclass
import fcntl
import math
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import stat
import struct
import time

from loopn.store import encode, fingerprint
from .codex import strict_json
from .contracts import BoundaryError, opaque_id, require_native_execution
from .handoff import MAX_PACKET, SourceStore, decode_source, decode_receipt, source_packet
from .podman import (BackendError, ContainerObservation, JobPlan, OwnershipError, PodmanBackend,
                     container_id, decode_plan)
from .runtime import _directory


WIRE_SCHEMA = "loopn.worker.v1"
OPERATIONS = {"HANDOFF", "SOURCE", "CREATE", "INSPECT", "START", "STOP", "REMOVE", "DRAIN"}
MUTATIONS = {"HANDOFF", "CREATE", "START", "STOP", "REMOVE", "DRAIN"}
RPC_SECONDS = 30


@dataclass(frozen=True)
class WorkerBinding:
    socket_path: str
    controller_uid: int
    worker_uid: int

    def __post_init__(self):
        path = Path(self.socket_path) if isinstance(self.socket_path, str) else None
        if (path is None or not path.is_absolute() or str(path) != self.socket_path
                or ".." in path.parts or len(os.fsencode(path)) > 100
                or any(ord(c) < 32 or ord(c) == 127 for c in self.socket_path)
                or any(type(uid) is not int or not 1 <= uid < 2**31 for uid in (self.controller_uid, self.worker_uid))
                or self.controller_uid == self.worker_uid):
            raise BoundaryError("distinct non-root controller/worker identities and a local socket required")

    @property
    def identity(self):
        return fingerprint({"schema": WIRE_SCHEMA, **self.__dict__})


def peer_uid(connection):
    if connection.family != socket.AF_UNIX or connection.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_STREAM:
        raise BoundaryError("worker channel must be a local Unix stream")
    try:
        pid, uid, _ = struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))
    except (OSError, ValueError, struct.error):
        raise BoundaryError("worker peer credentials unavailable") from None
    if pid <= 0 or uid < 0:
        raise BoundaryError("worker peer credentials invalid")
    return uid


def _socket_parent(binding):
    """Pin socket ancestry including the separately owned worker directory.

    Unlike worker source custody, this channel is intentionally traversed by
    two identities. A reviewed group/ACL may grant traversal/connect, never
    directory write. SO_PEERCRED still authenticates the eventual connection.
    """
    fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for part in Path(binding.socket_path).parent.parts:
            if part != '/':
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
                os.close(fd); fd = child
            info = os.fstat(fd)
            if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, binding.controller_uid, binding.worker_uid)
                    or info.st_mode & 0o022):
                raise BoundaryError("worker socket directory custody mismatch")
        return fd
    except BaseException:
        os.close(fd)
        raise


class FramedChannel:
    """One bounded JSON frame each way; one total deadline, not per-byte renewal."""
    def __init__(self, connection, expected_uid, *, seconds=RPC_SECONDS, clock=time.monotonic):
        if (type(expected_uid) is not int or expected_uid < 0
                or type(seconds) not in (int, float) or not 0 < seconds <= RPC_SECONDS
                or peer_uid(connection) != expected_uid):
            raise BoundaryError("worker peer or channel deadline mismatch")
        self.connection, self.clock = connection, clock
        self.deadline = clock() + seconds

    def _budget(self):
        remaining = self.deadline - self.clock()
        if remaining <= 0:
            raise BackendError("worker channel deadline exceeded")
        self.connection.settimeout(remaining)

    def send(self, value):
        try:
            payload = encode(value).encode()
            if not payload or len(payload) > MAX_PACKET:
                raise BoundaryError("worker frame exceeds bounds")
            self._budget()
            self.connection.sendall(struct.pack("!I", len(payload)) + payload)
        except (OSError, ValueError, TypeError):
            raise BackendError("worker channel outcome unavailable") from None

    def receive(self):
        def read(size):
            chunks = []
            while size:
                self._budget()
                block = self.connection.recv(min(size, 65536))
                if not block:
                    raise BackendError("worker channel was interrupted")
                chunks.append(block); size -= len(block)
            return b"".join(chunks)
        try:
            size = struct.unpack("!I", read(4))[0]
            if not 0 < size <= MAX_PACKET:
                raise BoundaryError("worker frame exceeds bounds")
            return strict_json(read(size))
        except (OSError, ValueError, struct.error):
            raise BackendError("worker channel outcome unavailable") from None


class UnixWorkerTransport:
    simulated = False

    def __init__(self, binding):
        if not isinstance(binding, WorkerBinding):
            raise BoundaryError("typed worker binding required")
        self.binding = binding

    def request(self, document):
        require_native_execution()  # before socket/path/UID access; no enable flag
        return self._request(document)

    def _request(self, document):
        require_native_execution()
        if os.geteuid() != self.binding.controller_uid:
            raise BoundaryError("controller process identity mismatch")
        # Socket parent ACL/group setup is separately reviewed during enrollment.
        # Pin the endpoint owner/type, then authenticate the connected peer too.
        path = Path(self.binding.socket_path)
        parent = _socket_parent(self.binding)
        try:
            info = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            if (not stat.S_ISSOCK(info.st_mode) or info.st_uid != self.binding.worker_uid
                    or info.st_mode & 0o007):
                raise BoundaryError("worker socket custody mismatch")
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
                connection.settimeout(RPC_SECONDS)
                connection.connect(self.binding.socket_path)
                channel = FramedChannel(connection, self.binding.worker_uid)
                channel.send(document)
                return channel.receive()
        except OSError:
            raise BackendError("worker channel outcome unavailable") from None
        finally:
            os.close(parent)


class WorkerLedger:
    """Exclusive worker journal. Unknown mutations are never dispatched again."""
    def __init__(self, path):
        path = Path(path)
        parent = _directory(path.parent, private=True)
        self.db, self.fd = None, None
        try:
            self.fd = os.open(path.name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=parent)
            info = os.fstat(self.fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
                raise BoundaryError("worker journal custody mismatch")
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.db = sqlite3.connect(path, isolation_level=None)
            self.db.row_factory = sqlite3.Row
            self.db.executescript("""
                PRAGMA journal_mode=DELETE;
                PRAGMA synchronous=FULL;
                CREATE TABLE IF NOT EXISTS worker_meta(key TEXT PRIMARY KEY,value INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS worker_jobs(id TEXT PRIMARY KEY,plan TEXT NOT NULL,
                    container_id TEXT,deadline REAL NOT NULL);
                CREATE UNIQUE INDEX IF NOT EXISTS worker_unique_plan ON worker_jobs(plan);
                CREATE TABLE IF NOT EXISTS worker_operations(id TEXT PRIMARY KEY,job_id TEXT NOT NULL,
                    kind TEXT NOT NULL,request_hash TEXT NOT NULL,state TEXT NOT NULL,response TEXT);
                CREATE UNIQUE INDEX IF NOT EXISTS worker_single_launch ON worker_operations(job_id,kind)
                    WHERE kind IN ('CREATE','START');
                UPDATE worker_operations SET state='UNKNOWN' WHERE state='DISPATCHING';
            """)
        except BaseException:
            self.close()
            raise
        finally:
            os.close(parent)

    def close(self):
        if self.db is not None: self.db.close(); self.db = None
        if self.fd is not None: os.close(self.fd); self.fd = None

    def fence(self, generation):
        if type(generation) is not int or generation < 1:
            raise BoundaryError("positive worker generation required")
        with self.db:
            prior = self.db.execute("SELECT value FROM worker_meta WHERE key='generation'").fetchone()
            if prior and prior[0] > generation:
                raise BoundaryError("worker generation cannot move backwards")
            self.db.execute("INSERT OR REPLACE INTO worker_meta VALUES('generation',?)", (generation,))


class WorkerService:
    def __init__(self, ledger, profiles, policy, backend, *, binding, generation, clock=time.time, scopes=None):
        if (not isinstance(ledger, WorkerLedger) or not isinstance(backend, PodmanBackend)
                or not isinstance(profiles, tuple) or not profiles):
            raise BoundaryError("trusted worker journal, profiles and backend required")
        from .profile import RepositoryProfile
        if (not isinstance(binding, WorkerBinding) or any(not isinstance(p, RepositoryProfile)
                or p.job_policy_digest != policy.identity or p.worker_binding_digest != binding.identity for p in profiles)):
            raise BoundaryError("worker repository policy enrollment mismatch")
        if not backend.simulated:
            from .worker_process import WorkerPodmanTransport
            process = backend.transport
            if (not isinstance(process, WorkerPodmanTransport) or process.policy.binding != binding
                    or any(p.worker_process_digest != process.policy.identity for p in profiles)):
                raise BoundaryError("native worker process policy differs from the enrolled profiles")
            if getattr(process, 'scopes', None) is not scopes:
                raise BoundaryError('native process and cleanup cgroup custody must be identical')
        if scopes is not None:
            from .cgroups import CgroupRegistry
            if (not isinstance(scopes, CgroupRegistry) or scopes.ledger is not ledger or scopes.simulated != backend.simulated
                    or scopes.policy.worker_binding != binding.identity
                    or any(p.cgroup_policy_digest != scopes.policy.identity for p in profiles)):
                raise BoundaryError('worker cgroup policy differs from the approved profiles')
        self.ledger, self.policy, self.backend, self.clock = ledger, policy, backend, clock
        self.binding = binding
        self.scopes = scopes
        self.profiles = {p.identity: p for p in profiles}
        self.generation, self.simulated, self.sources = generation, backend.simulated, SourceStore(policy)
        ledger.fence(generation)

    def serve_connected(self, connection, binding):
        # No listener/service is started here. A future reviewed launcher must
        # establish socket custody and separate identities, then pass one FD.
        require_native_execution()
        if (self.simulated or not isinstance(binding, WorkerBinding) or binding != self.binding
                or os.geteuid() != binding.worker_uid):
            raise BoundaryError("worker process identity mismatch")
        channel = FramedChannel(connection, binding.controller_uid)
        channel.send(self.dispatch(channel.receive()))

    def _validate(self, request):
        if (not isinstance(request, dict) or set(request) != {"schema", "id", "job", "operation", "plan", "container_id", "deadline", "source"}
                or request["schema"] != WIRE_SCHEMA or not isinstance(request["operation"], str)
                or request["operation"] not in OPERATIONS):
            raise BoundaryError("typed worker operation required")
        opaque_id(request["id"]); opaque_id(request["job"])
        plan = decode_plan(encode(request["plan"]))
        profile = self.profiles.get(plan.repository_policy)
        generation = self.ledger.db.execute("SELECT value FROM worker_meta WHERE key='generation'").fetchone()[0]
        if (profile is None or plan.simulated != self.simulated or plan.worker_policy != self.policy
                or plan.envelope.repository_id != profile.repository_id
                or plan.ordinal >= len(profile.verification.schedule)
                or plan.command != profile.verification.schedule[plan.ordinal]
                or plan.image_id != profile.verification.image_digest
                or plan.runtime_seconds != min(plan.envelope.runtime_seconds, profile.verification.runtime_seconds)
                or plan.envelope.generation > generation):
            raise BoundaryError("worker plan differs from enrolled policy")
        profile.task_paths(plan.envelope.allowed_paths)
        operation = request["operation"]
        if not self.simulated and operation in ('HANDOFF','CREATE','START'):
            require_native_execution('job_launch',plan=plan)
        if request["container_id"] is not None: container_id(request["container_id"])
        if operation in ("HANDOFF", "SOURCE", "CREATE") and request["container_id"] is not None:
            raise BoundaryError("unexpected container identity")
        if (operation == "HANDOFF") != (request["source"] is not None):
            raise BoundaryError("source bytes allowed only for handoff")
        deadline, now = request["deadline"], self.clock()
        if (type(deadline) not in (int, float) or not math.isfinite(deadline)
                or type(now) not in (int, float) or not math.isfinite(now)):
            raise BoundaryError("finite worker deadline required")
        if operation in ("HANDOFF", "CREATE", "START") and (plan.envelope.generation != generation
                or not now < deadline <= now + plan.envelope.runtime_seconds):
            raise BoundaryError("expired or stale worker launch")
        return plan

    def dispatch(self, request):
        if self.simulated is not True: require_native_execution()
        try:
            plan = self._validate(request)
            return {"schema": WIRE_SCHEMA, "id": request["id"], "plan": plan.identity,
                    "simulated": self.simulated, "result": self._dispatch(request, plan)}
        except (Exception, KeyboardInterrupt):
            # Never forward exception details, CLI output, environments or paths.
            raise BackendError("worker operation unavailable or requires reconciliation") from None

    def _dispatch(self, request, plan):
        db = self.ledger.db
        ident, kind, operation = request["job"], request["operation"], request["id"]
        row = db.execute("SELECT * FROM worker_jobs WHERE id=?", (ident,)).fetchone()
        if row and (row["plan"] != encode(plan.document) or row["deadline"] != request["deadline"]):
            raise BoundaryError("worker job subject changed")
        if not row:
            if kind not in ("HANDOFF", "SOURCE", "CREATE", "INSPECT"):
                raise BoundaryError("unknown worker job")
            db.execute("INSERT INTO worker_jobs VALUES(?,?,NULL,?)", (ident, encode(plan.document), request["deadline"]))
            row = db.execute("SELECT * FROM worker_jobs WHERE id=?", (ident,)).fetchone()
        known = row["container_id"]
        if request["container_id"] is not None and request["container_id"] != known:
            raise OwnershipError("worker container identity mismatch")
        if kind == "SOURCE":
            return self.sources.observe(plan, self.profiles[plan.repository_policy].source).document
        if kind == "INSPECT":
            observation = self.backend.inspect(ident, plan, known)
            if observation is not None:
                created = db.execute("SELECT 1 FROM worker_operations WHERE job_id=? AND kind='CREATE'", (ident,)).fetchone()
                if not created:
                    raise OwnershipError("worker container lacks create intent")
                db.execute("UPDATE worker_jobs SET container_id=? WHERE id=?", (observation.ident, ident))
            return observation.__dict__ if observation else None
        hashed = fingerprint(request)
        previous = db.execute("SELECT * FROM worker_operations WHERE id=?", (operation,)).fetchone()
        if previous:
            if previous["request_hash"] != hashed or previous["state"] != "DONE":
                raise BoundaryError("worker mutation is conflicting or unknown")
            return strict_json(previous["response"])
        if kind in ("CREATE", "START") and db.execute(
                "SELECT 1 FROM worker_operations WHERE job_id=? AND kind=?", (ident, kind)).fetchone():
            raise BoundaryError("worker launch was already dispatched")
        if kind in ("CREATE", "START"):
            self.sources.observe(plan, self.profiles[plan.repository_policy].source)  # launch rereads source; cleanup remains possible after tamper
            if kind == 'START' and self.scopes is not None: self.scopes.launchable(ident, plan)
        if kind == "CREATE":
            if self.backend.inspect(ident, plan, known) is not None:
                raise OwnershipError("worker refuses untracked container adoption")
        elif kind in ("START", "STOP", "REMOVE"):
            if known is None or request["container_id"] != known:
                raise BoundaryError("worker mutation needs a known full container identity")
            observed = self.backend.inspect(ident, plan, known)
            allowed = {"START": {"created", "configured"}, "STOP": {"running", "paused"},
                       "REMOVE": {"created", "configured", "exited", "stopped", "dead"}}[kind]
            if observed is None or observed.state not in allowed:
                raise BoundaryError("worker mutation requires fresh owned state")
        elif kind == 'DRAIN':
            if self.scopes is None or known is None or request['container_id'] != known:
                raise BoundaryError('owned kernel scope and recorded container required for drain')
            if self.backend.inspect(ident, plan, known) is not None:
                raise BoundaryError('container removal must be observed before cgroup closure')
        db.execute("INSERT INTO worker_operations VALUES(?,?,?,?,'DISPATCHING',NULL)", (operation, ident, kind, hashed))
        try:
            if kind == "HANDOFF":
                profile = self.profiles[plan.repository_policy]
                policy = profile.source
                tree = decode_source(request["source"], policy)
                from .profile import baseline_test_digest
                expected = profile.verification.test_config_digest
                if expected is not None and baseline_test_digest(tree) != expected:
                    raise BoundaryError("worker source differs from the enrolled immutable baseline checks")
                result = self.sources.stage(plan, tree, policy).document
            elif kind == "CREATE":
                if self.scopes is not None: self.scopes.reserve(ident, plan)
                result = self.backend.create(ident, plan)
                db.execute("UPDATE worker_jobs SET container_id=? WHERE id=?", (result, ident))
            elif kind == 'DRAIN':
                result = self.scopes.drain(ident, plan).__dict__
                transport = getattr(self.backend, 'transport', None)
                if hasattr(transport, 'finish_guard'): transport.finish_guard(ident)
            else:
                {"START": self.backend.start, "STOP": self.backend.stop, "REMOVE": self.backend.remove}[kind](
                    known, ident=ident, plan=plan, operation=operation, deadline=request['deadline'])
                result = None
            db.execute("UPDATE worker_operations SET state='DONE',response=? WHERE id=?", (encode(result), operation))
            return result
        except BaseException:
            db.execute("UPDATE worker_operations SET state='UNKNOWN' WHERE id=?", (operation,))
            raise


class WorkerBackend(PodmanBackend):
    """Typed controller adapter; raw Podman arguments never cross IPC."""
    def __init__(self, channel):
        if type(getattr(channel, "simulated", None)) is not bool:
            raise BoundaryError("explicit worker channel provenance required")
        if not isinstance(getattr(channel, "binding", None), WorkerBinding):
            raise BoundaryError("reviewed worker channel binding required")
        self.channel, self.simulated, self.binding = channel, channel.simulated, channel.binding

    def _rpc(self, ident, plan, kind, *, operation=None, known=None, deadline, source=None):
        if self.simulated is not True: require_native_execution()
        operation = opaque_id(operation) if operation is not None else secrets.token_hex(16)
        request = {"schema": WIRE_SCHEMA, "id": operation, "job": opaque_id(ident), "operation": kind,
                   "plan": plan.document, "container_id": known, "deadline": deadline, "source": source}
        try:
            value = self.channel.request(request)
            if (not isinstance(value, dict) or set(value) != {"schema", "id", "plan", "simulated", "result"}
                    or value["schema"] != WIRE_SCHEMA or value["id"] != operation or value["plan"] != plan.identity
                    or type(value["simulated"]) is not bool or value["simulated"] != self.simulated):
                raise BoundaryError("worker reply binding mismatch")
            return value["result"]
        except Exception:
            raise BackendError("worker operation outcome unavailable") from None

    def handoff(self, ident, plan, tree, *, deadline):
        operation = fingerprint({"operation": "HANDOFF", "job": ident, "plan": plan.identity})[:32]
        receipt = decode_receipt(self._rpc(ident, plan, "HANDOFF", operation=operation, deadline=deadline, source=source_packet(tree)))
        receipt.require(plan, tree)
        return receipt

    def source(self, ident, plan, *, deadline):
        return decode_receipt(self._rpc(ident, plan, "SOURCE", deadline=deadline))

    def create(self, ident, plan, *, operation=None, deadline=None):
        opaque_id(operation)  # only the controller's durable operation may launch
        return container_id(self._rpc(ident, plan, "CREATE", operation=operation, deadline=deadline))

    def inspect(self, ident, plan, known_id=None, *, deadline=None):
        result = self._rpc(ident, plan, "INSPECT", known=known_id, deadline=deadline)
        if result is None: return None
        if not isinstance(result, dict) or set(result) != {"ident", "state", "exit_code"}:
            raise BackendError("worker observation shape unavailable")
        from .podman import CONTAINER_STATES
        cid = container_id(result["ident"])
        code = result["exit_code"]
        if (known_id is not None and cid != known_id or not isinstance(result["state"], str)
                or result["state"] not in CONTAINER_STATES
                or code is not None and (type(code) is not int or not 0 <= code <= 255)):
            raise BackendError("worker observation contract unavailable")
        return ContainerObservation(cid, result["state"], code)

    def _mutation(self, cid, kind, *, ident=None, plan=None, operation=None, deadline=None):
        opaque_id(operation)
        result = self._rpc(ident, plan, kind, operation=operation, known=container_id(cid), deadline=deadline)
        if result is not None: raise BackendError("worker mutation result unavailable")

    def start(self, cid, **context): self._mutation(cid, "START", **context)
    def stop(self, cid, **context): self._mutation(cid, "STOP", **context)
    def remove(self, cid, **context): self._mutation(cid, "REMOVE", **context)

    def drain(self, ident, plan, known_id, *, deadline):
        from .cgroups import CleanupReceipt
        result = self._rpc(ident, plan, 'DRAIN', known=known_id, deadline=deadline)
        if not isinstance(result, dict) or set(result) != {'job_id', 'plan_digest', 'scope_digest', 'policy_digest', 'empty', 'simulated'}:
            raise BackendError('worker cgroup receipt unavailable')
        receipt = CleanupReceipt(**result)
        receipt.require(ident, plan)
        return receipt
