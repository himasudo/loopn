"""Attempt-owned relay custody; no constructor grants native execution."""
from dataclasses import dataclass
import math
import os
from pathlib import Path
import select
import socket
import stat
import threading
import time

from loopn.store import encode, fingerprint
from .cgroups import CgroupRegistry, CleanupReceipt, KernelCgroups
from .codex import strict_json
from .contracts import BoundaryError, digest, opaque_id, require_native_execution
from .native_policy import WorkerIdentityPolicy
from .relay import RelayBudget, RelayPolicy, handle_connection
from .relay_io import NativeRelayIO
from .runtime import _directory
from .worker import peer_uid


SCHEMA = '''
CREATE TABLE IF NOT EXISTS worker_relays(
 job_id TEXT PRIMARY KEY, lease TEXT NOT NULL, lease_hash TEXT NOT NULL,
 state TEXT NOT NULL, cleanup_hash TEXT, endpoint_pin TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS worker_one_relay ON worker_relays((1)) WHERE state!='CLOSED';
'''


@dataclass(frozen=True)
class RelayLease:
    job_id: str
    plan_digest: str
    envelope_digest: str
    relay_policy_digest: str
    cgroup_policy_digest: str
    scope_digest: str
    deadline: float
    simulated: bool

    def __post_init__(self):
        opaque_id(self.job_id)
        for value in (self.plan_digest, self.envelope_digest, self.relay_policy_digest, self.cgroup_policy_digest, self.scope_digest): digest(value)
        if type(self.simulated) is not bool or type(self.deadline) not in (float, int) or not math.isfinite(self.deadline):
            raise BoundaryError('finite subject-bound relay lease required')

    @property
    def identity(self): return fingerprint(self.__dict__)

    def require(self, plan, policy):
        if (self.plan_digest != plan.identity or self.envelope_digest != plan.envelope.identity
                or self.relay_policy_digest != policy.identity or self.simulated != plan.simulated):
            raise BoundaryError('relay lease differs from the approved attempt')


class RelayRegistry:
    def __init__(self, scopes, policy, *, clock=time.time):
        if (not isinstance(scopes, CgroupRegistry) or not isinstance(policy, RelayPolicy)
                or scopes.policy.worker_binding != policy.worker_binding_digest):
            raise BoundaryError('relay and job need identical worker/cgroup custody')
        self.scopes, self.policy, self.clock = scopes, policy, clock
        self.ledger, self.simulated = scopes.ledger, scopes.simulated
        self.ledger.db.executescript(SCHEMA)
        self.ledger.db.execute("UPDATE worker_relays SET state='UNKNOWN' WHERE state IN ('DISPATCHING','ACTIVE')")

    def _lease(self, ident, plan):
        opaque_id(ident)
        row = self.ledger.db.execute('SELECT * FROM worker_relays WHERE job_id=?', (ident,)).fetchone()
        if row is None: raise BoundaryError('unknown owned relay')
        lease = RelayLease(**strict_json(row['lease']))
        lease.require(plan, self.policy)
        if lease.identity != row['lease_hash']: raise BoundaryError('stored relay lease differs')
        return row, lease

    def reserve(self, ident, plan):
        if not self.simulated: require_native_execution()
        self.scopes.launchable(ident, plan)
        _, pin = self.scopes._row(ident, plan)
        job = self.ledger.db.execute('SELECT * FROM worker_jobs WHERE id=?', (ident,)).fetchone()
        if job is None or job['plan'] != encode(plan.document): raise BoundaryError('relay lacks its exact durable worker job')
        now = self.clock()
        if (type(now) not in (float, int) or not math.isfinite(now)
                or not now < job['deadline'] <= now + plan.envelope.runtime_seconds):
            raise BoundaryError('relay start lacks a current bounded job lifetime')
        lease = RelayLease(ident, plan.identity, plan.envelope.identity, self.policy.identity,
            self.scopes.policy.identity, fingerprint({'policy': self.scopes.policy.identity, 'pin': pin}),
            job['deadline'], self.simulated)
        previous = self.ledger.db.execute('SELECT 1 FROM worker_relays WHERE job_id=?', (ident,)).fetchone()
        if previous:
            row, old = self._lease(ident, plan)
            if old != lease or row['state'] != 'RESERVED': raise BoundaryError('relay is dispatched, fenced or changed')
            return old
        self.ledger.db.execute("INSERT INTO worker_relays VALUES(?,?,?,'RESERVED',NULL,NULL)", (ident, encode(lease.__dict__), lease.identity))
        return lease

    def endpoint(self, ident, plan, pin):
        if not self.simulated: require_native_execution()
        row, _ = self._lease(ident, plan)
        if (row['state'] != 'DISPATCHING' or row['endpoint_pin'] is not None
                or not isinstance(pin, tuple) or len(pin) != 2 or any(type(x) is not int or x <= 0 for x in pin)):
            raise BoundaryError('relay endpoint cannot be replaced or adopted')
        self.ledger.db.execute('UPDATE worker_relays SET endpoint_pin=? WHERE job_id=?', (encode(pin), ident))

    def dispatch(self, ident, plan):
        if not self.simulated: require_native_execution()
        row, lease = self._lease(ident, plan)
        self.scopes.launchable(ident, plan)
        if row['state'] != 'RESERVED' or self.clock() >= lease.deadline:
            raise BoundaryError('relay dispatch cannot repeat or outlive its authority')
        self.ledger.db.execute("UPDATE worker_relays SET state='DISPATCHING' WHERE job_id=?", (ident,))
        return lease

    def observed(self, ident, plan):
        if not self.simulated: require_native_execution()
        row, _ = self._lease(ident, plan)
        if row['state'] != 'DISPATCHING': raise BoundaryError('relay has no unique pending dispatch')
        self.ledger.db.execute("UPDATE worker_relays SET state='ACTIVE' WHERE job_id=?", (ident,))

    def fence(self, ident, plan):
        if not self.simulated: require_native_execution()
        self._lease(ident, plan)
        self.ledger.db.execute("UPDATE worker_relays SET state='SEALED' WHERE job_id=? AND state!='CLOSED'", (ident,))

    def closed(self, ident, plan, receipt):
        if not self.simulated: require_native_execution()
        row, lease = self._lease(ident, plan)
        scope, _ = self.scopes._row(ident, plan)
        if not isinstance(receipt, CleanupReceipt): raise BoundaryError('relay needs the real owned-scope cleanup receipt')
        receipt.require(ident, plan, self.scopes.policy.identity)
        if receipt.scope_digest != lease.scope_digest or row['state'] not in ('SEALED', 'CLOSED') or scope['state'] != 'DRAINED':
            raise BoundaryError('relay scope is unsealed or cleanup belongs to another scope')
        self.ledger.db.execute("UPDATE worker_relays SET state='CLOSED',cleanup_hash=? WHERE job_id=?", (fingerprint(receipt.__dict__), ident))


def create_listener(directory, lease, identity, scopes):
    require_native_execution()
    if (not isinstance(lease, RelayLease) or not isinstance(identity, WorkerIdentityPolicy) or type(scopes.driver) is not KernelCgroups
            or lease.simulated or lease.cgroup_policy_digest != scopes.policy.identity):
        raise BoundaryError('native relay identity and kernel custody required')
    identity.require_current()
    root = _directory(directory, private=True)
    listener = None
    try:
        if not isinstance(lease, RelayLease) or len(os.fsencode(str(Path(directory) / (lease.job_id + '.sock')))) > 100:
            raise BoundaryError('short private relay endpoint required')
        name = lease.job_id + '.sock'
        try: os.stat(name, dir_fd=root, follow_symlinks=False)
        except FileNotFoundError: pass
        else: raise BoundaryError('uncertain relay endpoint cannot be adopted or replaced')
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(Path(directory) / name)); os.chmod(name, 0o600, dir_fd=root, follow_symlinks=False)
        info = os.stat(name, dir_fd=root, follow_symlinks=False)
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise BoundaryError('relay socket custody differs')
        listener.listen(1)
        return listener, (info.st_dev, info.st_ino)
    except BaseException:
        if listener is not None: listener.close()
        # A partial bind is retained. Never unlink an uncertain endpoint.
        raise
    finally: os.close(root)


def serve_owned(listener, control, lease, policy, identity, kernel, pin, *, ready=None,meter=None):
    """Called only in the trusted relay child after confirmed cgroup placement."""
    require_native_execution()
    if (type(kernel) is not KernelCgroups or not isinstance(identity, WorkerIdentityPolicy)
            or lease.simulated or lease.relay_policy_digest != policy.identity
            or lease.cgroup_policy_digest != kernel.policy.identity
            or lease.scope_digest != fingerprint({'policy': kernel.policy.identity, 'pin': pin})
            or policy.worker_binding_digest != identity.binding.identity):
        raise BoundaryError('native relay attempt ownership differs')
    identity.require_current(); kernel.require_member(lease.job_id, pin)
    remaining = lease.deadline - time.time()
    if not 0 < remaining <= 3600: raise BoundaryError('relay lease expired')
    if listener.family != socket.AF_UNIX or listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN) != 1:
        raise BoundaryError('relay needs the inherited owned Unix listener')
    budget = RelayBudget(policy, remaining)
    listener.setblocking(False)
    threads, clients, lock = [], set(), threading.Lock()
    wall, boot = time.time(), time.clock_gettime(time.CLOCK_BOOTTIME)
    def run(client):
        try: handle_connection(client, NativeRelayIO(meter), budget)
        except Exception: budget.stop.set()  # no traceback/raw context from a worker thread
        finally:
            with lock: clients.discard(client)
    try:
        if ready is not None: os.write(ready, b'R'); os.close(ready)
        while True:
            elapsed = time.clock_gettime(time.CLOCK_BOOTTIME) - boot
            if elapsed >= remaining or time.time() >= lease.deadline or abs((time.time() - wall) - elapsed) > 5: break
            budget.remaining()
            available, _, _ = select.select([listener, control], [], [], min(.25, budget.remaining()))
            if control in available: break  # EOF or any control byte closes the attempt relay
            threads = [thread for thread in threads if thread.is_alive()]
            if listener in available:
                client, _ = listener.accept()
                try:
                    if peer_uid(client) != identity.binding.worker_uid or len(threads) >= policy.connections:
                        raise BoundaryError('relay peer or concurrency differs')
                except BaseException:
                    client.close(); continue
                with lock: clients.add(client)
                thread = threading.Thread(target=run, args=(client,), daemon=True)
                threads.append(thread); thread.start()
    finally:
        budget.stop.set(); listener.close()
        with lock:
            for client in clients:
                try: client.shutdown(socket.SHUT_RDWR)
                except OSError: pass
        until = time.monotonic() + 1
        for thread in threads: thread.join(timeout=max(0, until - time.monotonic()))
        # Kernel aggregate-empty evidence, not a thread count, authorizes final cleanup.
