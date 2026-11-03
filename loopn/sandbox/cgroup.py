"""Owned cgroup v2 custody, fencing and descendant-empty receipts.

Kernel operations remain behind the closed native gate. Names and a missing
container never prove ownership/emptiness. systemd must already delegate the
service subtree; this code only prepares children of that owned subtree.
"""
from dataclasses import dataclass
import ctypes
import hashlib
import os
from pathlib import Path
import re
import stat
import time

from loopn.store import encode, fingerprint
from loopn.engineering.codex import strict_json
from loopn.engineering.contracts import BoundaryError, digest, opaque_id, require_native_execution
from loopn.engineering.runtime import _directory


CGROUP2_MAGIC = 0x63677270
SCHEMA = """
CREATE TABLE IF NOT EXISTS worker_scopes(
 job_id TEXT PRIMARY KEY, plan_hash TEXT NOT NULL, pin TEXT,
 state TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS worker_one_scope ON worker_scopes((1)) WHERE state!='DRAINED';
"""


@dataclass(frozen=True)
class CgroupPolicy:
    root: str
    worker_binding: str

    def __post_init__(self):
        path = Path(self.root) if isinstance(self.root, str) else None
        if (path is None or not path.is_absolute() or str(path) != self.root
                or not self.root.startswith('/sys/fs/cgroup/') or len(path.parts) < 6 or path.name != 'jobs'
                or '..' in path.parts or any(not re.fullmatch(r'[A-Za-z0-9_.@-]+', p) for p in path.parts[1:])):
            raise BoundaryError('explicit private delegated job cgroup root required')
        digest(self.worker_binding)

    @property
    def identity(self):
        return fingerprint({'schema': 'loopn.cgroup-policy.v1', **self.__dict__,
            'manager': 'cgroupfs', 'controllers': ['cpu', 'memory', 'pids'],
            'max_depth': 8, 'max_descendants': 32, 'swap': 0,
            'launch': 'blocked-child-attach-before-exec', 'empty': 'cgroup.events:populated=0'})

    def path(self, ident):
        return self.root + '/loopn-' + opaque_id(ident)


def parse_events(raw):
    if not isinstance(raw, bytes) or not 1 <= len(raw) <= 4096:
        raise BoundaryError('bounded kernel cgroup events required')
    try:
        result = {}
        for line in raw.decode('ascii').splitlines():
            key, value = line.split()
            if key in result or not re.fullmatch(r'[a-z_]+', key) or value not in ('0', '1'):
                raise ValueError()
            result[key] = int(value)
        if 'populated' not in result: raise ValueError()
        return result['populated'] == 0
    except (ValueError, UnicodeError):
        raise BoundaryError('kernel cgroup empty state is unknown') from None


def _cgfs(fd):
    # Linux statfs begins with f_type (native long). Oversized aligned storage
    # avoids depending on the remaining architecture-specific struct layout.
    buffer = (ctypes.c_long * 32)()
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.fstatfs(fd, ctypes.byref(buffer)) != 0 or buffer[0] != CGROUP2_MAGIC:
        raise BoundaryError('cgroup evidence is not from the kernel cgroup v2 filesystem')


def _boot():
    with open('/proc/sys/kernel/random/boot_id', 'rb') as stream:
        value = stream.read(65)
    if not re.fullmatch(rb'[a-f0-9-]{36}\n?', value):
        raise BoundaryError('kernel boot identity unavailable')
    return hashlib.sha256(value.strip()).hexdigest()


def _read(fd, name):
    child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
    try:
        value = os.read(child, 4097)
        if len(value) > 4096: raise BoundaryError('cgroup control exceeds bounds')
        return value
    finally:
        os.close(child)


def _write(fd, name, value):
    child = os.open(name, os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
    try:
        if os.write(child, value) != len(value): raise BoundaryError('incomplete cgroup control write')
    finally:
        os.close(child)


def _self_group():
    with open('/proc/self/cgroup', 'rb') as stream:
        raw = stream.read(4097)
    if len(raw) > 4096: raise BoundaryError('process cgroup identity unavailable')
    rows = [line[3:] for line in raw.decode('ascii').splitlines() if line.startswith('0::')]
    if len(rows) != 1 or not rows[0].startswith('/') or '..' in Path(rows[0]).parts:
        raise BoundaryError('unified process cgroup identity required')
    return rows[0]


class KernelCgroups:
    simulated = False

    def __init__(self, policy):
        if not isinstance(policy, CgroupPolicy): raise BoundaryError('typed cgroup policy required')
        self.policy = policy

    def prepare(self):
        """Prepare only the already delegated service's jobs child, never ancestors."""
        require_native_execution()
        parent = str(Path(self.policy.root).parent)
        fd = _directory(parent)
        try:
            _cgfs(fd)
            if (os.fstat(fd).st_uid != os.getuid()
                    or _self_group() != parent.removeprefix('/sys/fs/cgroup') + '/broker'):
                raise BoundaryError('reviewed systemd service delegation/broker leaf required')
            controllers = {b'cpu', b'memory', b'pids'}
            if not controllers <= set(_read(fd, 'cgroup.controllers').split()):
                raise BoundaryError('reviewed service controllers were not delegated')
            _write(fd, 'cgroup.subtree_control', b'+cpu +memory +pids\n')
            if not controllers <= set(_read(fd, 'cgroup.subtree_control').split()):
                raise BoundaryError('service subtree controllers unavailable')
            try: os.mkdir('jobs', 0o700, dir_fd=fd)
            except FileExistsError: created = False
            else: created = True
            child = os.open('jobs', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            try:
                _cgfs(child)
                if os.fstat(child).st_uid != os.getuid(): raise BoundaryError('job subtree ownership differs')
                if created: os.fchmod(child, 0o700)
                if os.fstat(child).st_mode & 0o077: raise BoundaryError('job subtree is not private')
                _write(child, 'cgroup.subtree_control', b'+cpu +memory +pids\n')
                if not controllers <= set(_read(child, 'cgroup.subtree_control').split()):
                    raise BoundaryError('job subtree controllers unavailable')
            finally: os.close(child)
        finally: os.close(fd)

    def _open(self, ident, pin=None):
        require_native_execution()
        root = _directory(self.policy.root, private=True)
        try:
            _cgfs(root)
            own = _self_group()
            service = self.policy.root.removeprefix('/sys/fs/cgroup').rsplit('/', 1)[0]
            if own != service + '/broker':
                raise BoundaryError('worker must run in the reviewed delegated service broker leaf')
            child = os.open('loopn-' + opaque_id(ident), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=root)
            try:
                _cgfs(child)
                info = os.fstat(child)
                observed = {'boot': _boot(), 'device': info.st_dev, 'inode': info.st_ino}
                if (info.st_uid != os.getuid() or info.st_mode & 0o077
                        or pin is not None and observed != pin):
                    raise BoundaryError('owned cgroup identity changed or was replaced')
                return child, observed
            except BaseException:
                os.close(child); raise
        finally:
            os.close(root)

    def create(self, ident, plan):
        require_native_execution('job_launch',plan=plan)
        root = _directory(self.policy.root, private=True)
        try:
            _cgfs(root)
            os.mkdir('loopn-' + opaque_id(ident), 0o700, dir_fd=root)
            # kernfs may initially use its own directory mode. Tighten only
            # this newly created, caller-owned leaf; never the delegated root.
            child = os.open('loopn-' + ident, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=root)
            try:
                if os.fstat(child).st_uid != os.getuid(): raise BoundaryError('new cgroup ownership differs')
                os.fchmod(child, 0o700)
            finally: os.close(child)
        finally:
            os.close(root)
        fd, pin = self._open(ident)
        try:
            if not parse_events(_read(fd, 'cgroup.events')):
                raise BoundaryError('new owned cgroup was already populated')
            controls = {'memory.max': str(plan.worker_policy.memory_bytes), 'memory.swap.max': '0',
                'pids.max': str(plan.worker_policy.pids), 'cpu.max': str(plan.worker_policy.cpus * 100000) + ' 100000',
                'cgroup.max.depth': '8', 'cgroup.max.descendants': '32'}
            for name, value in controls.items():
                _write(fd, name, (value + '\n').encode())
                if _read(fd, name).strip() != value.encode():
                    raise BoundaryError('owned cgroup resource limit not established')
            _write(fd, 'cgroup.subtree_control', b'+cpu +memory +pids\n')
            if set(_read(fd, 'cgroup.subtree_control').split()) != {b'cpu', b'memory', b'pids'}:
                raise BoundaryError('owned cgroup subtree controllers not established')
            # Keep the aggregate job root empty of direct processes, so domain
            # controllers can govern both the CLI/conmon leaf and payloads.
            os.mkdir('driver', 0o700, dir_fd=fd)
            return pin
        finally:
            os.close(fd)

    def attachment_file(self, ident, pin):
        fd, _ = self._open(ident, pin)
        try:
            driver = os.open('driver', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            try: return os.open('cgroup.procs', os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=driver)
            finally: os.close(driver)
        finally: os.close(fd)

    def attach(self, ident, pin, process):
        require_native_execution()
        fd, _ = self._open(ident, pin)
        try:
            # The caller holds its newly spawned child behind a private pipe.
            # It has not executed Podman or forked any untrusted descendant.
            if process.poll() is not None or type(process.pid) is not int or process.pid <= 1:
                raise BoundaryError('owned blocked child exited before cgroup placement')
            with open('/proc/' + str(process.pid) + '/status', 'rb') as stream:
                status = stream.read(65537)
            if len(status) > 65536 or b'PPid:\t' + str(os.getpid()).encode() + b'\n' not in status:
                raise BoundaryError('cgroup placement requires our live direct child')
            # The trusted blocked child has written 0 to its inherited, pinned
            # cgroup.procs descriptor. Never migrate a numeric PID here: a
            # parent-side check/write race could act on a reused foreign PID.
            with open('/proc/' + str(process.pid) + '/cgroup', 'rb') as stream:
                actual = stream.read(4097)
            expected = ('0::' + self.policy.path(ident).removeprefix('/sys/fs/cgroup') + '/driver\n').encode()
            if actual != expected or process.poll() is not None:
                raise BoundaryError('blocked child placement was not confirmed')
        finally:
            os.close(fd)

    def empty(self, ident, pin):
        fd, _ = self._open(ident, pin)
        try: return parse_events(_read(fd, 'cgroup.events'))
        finally: os.close(fd)

    def kill(self, ident, pin):
        fd, _ = self._open(ident, pin)
        try: _write(fd, 'cgroup.kill', b'1\n')
        finally: os.close(fd)

    def guard_files(self, ident, pin):
        fd, _ = self._open(ident, pin)
        events = kill = None
        try:
            events = os.open('cgroup.events', os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            kill = os.open('cgroup.kill', os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            return events, kill
        except BaseException:
            for child in (events, kill):
                if child is not None: os.close(child)
            raise
        finally: os.close(fd)

    def require_member(self, ident, pin):
        """Verify a trusted relay child inherited its already-owned driver leaf."""
        require_native_execution()
        root = _directory(self.policy.root, private=True)
        try:
            _cgfs(root)
            fd = os.open('loopn-' + opaque_id(ident), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=root)
            try:
                _cgfs(fd); info = os.fstat(fd)
                if (info.st_uid != os.getuid() or info.st_mode & 0o077
                        or {'boot': _boot(), 'device': info.st_dev, 'inode': info.st_ino} != pin
                        or _self_group() != self.policy.path(ident).removeprefix('/sys/fs/cgroup') + '/driver'):
                    raise BoundaryError('relay is not inside the pinned owned job scope')
            finally: os.close(fd)
        finally: os.close(root)


@dataclass(frozen=True)
class CleanupReceipt:
    job_id: str
    plan_digest: str
    scope_digest: str
    policy_digest: str
    empty: bool
    simulated: bool

    def require(self, ident, plan, policy_digest=None):
        opaque_id(self.job_id); digest(self.plan_digest); digest(self.scope_digest); digest(self.policy_digest)
        if (self.job_id != ident or self.plan_digest != plan.identity or self.empty is not True
                or type(self.simulated) is not bool or self.simulated != plan.simulated
                or policy_digest is not None and self.policy_digest != policy_digest):
            raise BoundaryError('cgroup cleanup receipt does not match the owned job')


class CgroupRegistry:
    def __init__(self, ledger, driver):
        if type(getattr(driver, 'simulated', None)) is not bool or not isinstance(getattr(driver, 'policy', None), CgroupPolicy):
            raise BoundaryError('trusted cgroup driver provenance required')
        if not driver.simulated and type(driver) is not KernelCgroups:
            raise BoundaryError('native cleanup requires the kernel cgroup authority, not a relabelled fixture')
        self.ledger, self.driver, self.policy, self.simulated = ledger, driver, driver.policy, driver.simulated
        ledger.db.executescript(SCHEMA)
        ledger.db.execute("UPDATE worker_scopes SET state='UNKNOWN' WHERE state='PREPARING'")

    def _row(self, ident, plan):
        opaque_id(ident)
        row = self.ledger.db.execute('SELECT * FROM worker_scopes WHERE job_id=?', (ident,)).fetchone()
        if row is None or row['plan_hash'] != plan.identity or row['pin'] is None:
            raise BoundaryError('owned cgroup has no complete durable custody record')
        if plan.simulated != self.simulated: raise BoundaryError('cgroup provenance mismatch')
        return row, strict_json(row['pin'])

    def reserve(self, ident, plan):
        if not self.simulated: require_native_execution('job_launch',plan=plan)
        db = self.ledger.db
        prior = db.execute('SELECT * FROM worker_scopes WHERE job_id=?', (ident,)).fetchone()
        if prior is not None:
            row, pin = self._row(ident, plan)
            if row['state'] != 'ACTIVE': raise BoundaryError('owned cgroup is fenced or unknown')
            self.driver.empty(ident, pin)  # revalidate boot/inode even if populated
            return
        db.execute("INSERT INTO worker_scopes VALUES(?,?,NULL,'PREPARING')", (ident, plan.identity))
        try:
            pin = self.driver.create(ident, plan)
            db.execute("UPDATE worker_scopes SET pin=?,state='ACTIVE' WHERE job_id=?", (encode(pin), ident))
        except BaseException:
            db.execute("UPDATE worker_scopes SET state='UNKNOWN' WHERE job_id=?", (ident,)); raise

    def attach(self, ident, plan, process):
        if not self.simulated: require_native_execution()
        row, pin = self._row(ident, plan)
        if row['state'] != 'ACTIVE': raise BoundaryError('owned cgroup cannot launch after fencing')
        self.driver.attach(ident, pin, process)

    def attachment_file(self, ident, plan):
        if not self.simulated: require_native_execution()
        row, pin = self._row(ident, plan)
        if row['state'] != 'ACTIVE': raise BoundaryError('owned cgroup cannot launch after fencing')
        return self.driver.attachment_file(ident, pin)

    def launchable(self, ident, plan):
        row, pin = self._row(ident, plan)
        if row['state'] != 'ACTIVE': raise BoundaryError('owned cgroup cannot launch after fencing')
        self.driver.empty(ident, pin)

    def drain(self, ident, plan):
        if not self.simulated: require_native_execution()
        row, pin = self._row(ident, plan)
        if row['state'] == 'UNKNOWN': raise BoundaryError('unknown cgroup custody cannot be adopted')
        # Durable fencing precedes signals: later CREATE/START cannot repopulate.
        self.ledger.db.execute("UPDATE worker_scopes SET state='SEALED' WHERE job_id=?", (ident,))
        if not self.driver.empty(ident, pin): self.driver.kill(ident, pin)
        # A still-populated group is an explicit incomplete cleanup; the next
        # observation may retry, but this call never sleeps or claims success.
        if not self.driver.empty(ident, pin): raise BoundaryError('owned descendants have not stopped')
        self.ledger.db.execute("UPDATE worker_scopes SET state='DRAINED' WHERE job_id=?", (ident,))
        receipt = CleanupReceipt(ident, plan.identity, fingerprint({'policy': self.policy.identity, 'pin': pin}),
                                 self.policy.identity, True, self.simulated)
        receipt.require(ident, plan)
        return receipt
