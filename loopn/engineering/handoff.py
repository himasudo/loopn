"""Bounded source-only handoff into worker custody, without executing source.

Wire data is not an attestation. The worker reconstructs the Git tree, writes
only below its private root and rereads every byte before use. Partial imports
are held for reconciliation rather than overwritten or adopted after a crash.
"""
import base64
from dataclasses import dataclass
import os
import stat
import time

from loopn.store import encode, fingerprint
from .codex import strict_json
from .contracts import BoundaryError
from .podman import JobPlan
from .runtime import _directory, _identity
from .workspace import FrozenTree, SourceFile, MAX_DEPTH, DEFAULT_SOURCE_POLICY, safe_path, source_policy


MAX_PACKET = 12 * 1024 * 1024
HANDOFF_SECONDS = 30
RECEIPT = "handoff.json"


def source_packet(tree):
    if not isinstance(tree, FrozenTree):
        raise BoundaryError("typed frozen source required")
    return {"schema": "loopn.source.v1", "tree": tree.tree_sha,
            "files": [{"path": f.path, "mode": f.mode,
                       "content": base64.b64encode(f.content).decode("ascii")} for f in tree.files]}


def decode_source(packet, policy=DEFAULT_SOURCE_POLICY):
    """Decode under a trusted, caller-supplied policy; the packet never names its own bounds."""
    source_policy(policy)
    if (not isinstance(packet, dict) or set(packet) != {"schema", "tree", "files"}
            or packet["schema"] != "loopn.source.v1" or not isinstance(packet["files"], list)
            or len(packet["files"]) > policy.max_files):
        raise BoundaryError("bounded source-only packet required")
    files, total = [], 0
    for item in packet["files"]:
        if (not isinstance(item, dict) or set(item) != {"path", "mode", "content"}
                or not isinstance(item["content"], str) or len(item["content"]) > (policy.max_file_bytes + 2) // 3 * 4
                or type(item["mode"]) is not int):
            raise BoundaryError("invalid source file record")
        try:
            content = base64.b64decode(item["content"], validate=True)
        except (ValueError, UnicodeError):
            raise BoundaryError("invalid source encoding") from None
        total += len(content)
        if total > policy.max_total_bytes:
            raise BoundaryError("source packet exceeds byte bound")
        files.append(SourceFile(item["path"], content, item["mode"], policy))
    tree = FrozenTree(tuple(files), policy)
    if tree.tree_sha != packet["tree"]:
        raise BoundaryError("source packet differs from the expected Git tree")
    return tree


@dataclass(frozen=True)
class SourceReceipt:
    envelope_digest: str
    repository_policy: str
    worker_policy: str
    tree_sha: str
    manifest_digest: str
    simulated: bool

    @property
    def document(self):
        return {"schema": "loopn.source-custody.v1", **self.__dict__}

    @property
    def identity(self):
        return fingerprint(self.document)

    def require(self, plan, tree):
        expected = receipt_for(plan, tree)
        if self != expected:
            raise BoundaryError("source custody differs from the frozen job subject")


def receipt_for(plan, tree):
    if not isinstance(plan, JobPlan) or not isinstance(tree, FrozenTree) or plan.tree_sha != tree.tree_sha:
        raise BoundaryError("source tree is not bound to the job plan")
    return SourceReceipt(plan.envelope.identity, plan.repository_policy, plan.worker_policy.identity,
                         tree.tree_sha, tree.manifest_digest, plan.simulated)


def decode_receipt(value):
    if (not isinstance(value, dict) or set(value) != {"schema", "envelope_digest", "repository_policy",
            "worker_policy", "tree_sha", "manifest_digest", "simulated"}
            or value["schema"] != "loopn.source-custody.v1" or type(value["simulated"]) is not bool):
        raise BoundaryError("invalid source custody receipt")
    from .contracts import digest, object_id
    for key in ("envelope_digest", "repository_policy", "worker_policy", "manifest_digest"):
        digest(value[key])
    object_id(value["tree_sha"])
    return SourceReceipt(**{k: v for k, v in value.items() if k != "schema"})


def _check_time(deadline):
    if time.monotonic() >= deadline:
        raise BoundaryError("source custody deadline exceeded")


def _child(parent, name, *, frozen=False):
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
    try:
        info = os.fstat(fd)
        if (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != (0o500 if frozen else 0o700)):
            raise BoundaryError("source custody directory permissions differ")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _read(parent, name, maximum, deadline, *, mode=0o400):
    _check_time(deadline)
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=parent)
    try:
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid() or before.st_nlink != 1
                or stat.S_IMODE(before.st_mode) != mode or before.st_size > maximum):
            raise BoundaryError("unsafe source custody file")
        chunks, size = [], 0
        while True:
            _check_time(deadline)
            block = os.read(fd, min(65536, maximum + 1 - size))
            if not block:
                break
            size += len(block)
            if size > maximum:
                raise BoundaryError("source custody file exceeds bounds")
            chunks.append(block)
        if _identity(before) != _identity(os.fstat(fd)) or size != before.st_size:
            raise BoundaryError("source custody changed during read")
        return b"".join(chunks)
    finally:
        os.close(fd)


def _write(parent, name, data, mode, deadline):
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=parent)
    try:
        remaining = memoryview(data)
        while remaining:
            _check_time(deadline)
            count = os.write(fd, remaining[:65536])
            if count <= 0:
                raise BoundaryError("source custody write made no progress")
            remaining = remaining[count:]
        os.fchmod(fd, mode)
        os.fsync(fd)
    finally:
        os.close(fd)


def _capture(fd, deadline, policy=DEFAULT_SOURCE_POLICY):
    files, total, directories = [], 0, 0

    def walk(directory, prefix, depth):
        nonlocal total, directories
        _check_time(deadline)
        directories += 1
        if directories > policy.max_directories or depth > MAX_DEPTH:
            raise BoundaryError("source custody enumeration exceeds bounds")
        names = os.listdir(directory)
        if len(names) > policy.max_directory_entries:
            raise BoundaryError("source custody enumeration exceeds bounds")
        for name in sorted(names):
            _check_time(deadline)
            path = safe_path(prefix + name)
            info = os.stat(name, dir_fd=directory, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                child = _child(directory, name, frozen=True)
                try:
                    walk(child, path + "/", depth + 1)
                finally:
                    os.close(child)
            else:
                mode = stat.S_IMODE(info.st_mode)
                if mode not in (0o400, 0o500):
                    raise BoundaryError("source custody file mode differs")
                data = _read(directory, name, policy.max_file_bytes, deadline, mode=mode)
                total += len(data)
                if total > policy.max_total_bytes or len(files) >= policy.max_files:
                    raise BoundaryError("source custody exceeds bounds")
                files.append(SourceFile(path, data, 0o100755 if mode == 0o500 else 0o100644, policy))
    walk(fd, "", 0)
    return FrozenTree(tuple(files), policy)


class SourceStore:
    """Worker-local immutable import. Root must already exist and be private.

    No controller path is received or opened. Native requests only reach this
    through the closed worker gate. Same-UID compromise and later kernel mount
    behavior are not attested by a custody receipt.
    """
    def __init__(self, policy):
        from .podman import OfflineJobPolicy
        if not isinstance(policy, OfflineJobPolicy):
            raise BoundaryError("typed source custody policy required")
        self.policy = policy

    def _open(self, plan):
        if not isinstance(plan, JobPlan) or plan.worker_policy != self.policy:
            raise BoundaryError("source custody policy mismatch")
        return _directory(self.policy.jobs_root, private=True)

    def _observe(self, attempt, plan, deadline, policy=DEFAULT_SOURCE_POLICY):
        if set(os.listdir(attempt)) != {"source", RECEIPT}:
            raise BoundaryError("source import is partial or has untracked metadata")
        value = strict_json(_read(attempt, RECEIPT, 4096, deadline))
        receipt = decode_receipt(value)
        source = _child(attempt, "source", frozen=True)
        try:
            tree = _capture(source, deadline, policy)
        finally:
            os.close(source)
        receipt.require(plan, tree)
        return receipt

    def observe(self, plan, policy=DEFAULT_SOURCE_POLICY):
        source_policy(policy)
        root, attempt = None, None
        try:
            root = self._open(plan)
            attempt = _child(root, plan.envelope.attempt_id)
            return self._observe(attempt, plan, time.monotonic() + HANDOFF_SECONDS, policy)
        except (OSError, ValueError, TypeError):
            raise BoundaryError("source custody observation unavailable") from None
        finally:
            if attempt is not None: os.close(attempt)
            if root is not None: os.close(root)

    def stage(self, plan, tree, policy=DEFAULT_SOURCE_POLICY):
        source_policy(policy)
        if tree.policy != policy:
            raise BoundaryError("source tree policy differs from the authorized policy")
        receipt = receipt_for(plan, tree)
        root, attempt, source = None, None, None
        deadline = time.monotonic() + HANDOFF_SECONDS
        try:
            root = self._open(plan)
            try:
                os.mkdir(plan.envelope.attempt_id, 0o700, dir_fd=root)
            except FileExistsError:
                attempt = _child(root, plan.envelope.attempt_id)
                observed = self._observe(attempt, plan, deadline, policy)
                if observed != receipt:
                    raise BoundaryError("attempt already holds a different source")
                return observed
            attempt = _child(root, plan.envelope.attempt_id)
            os.fsync(root)
            os.mkdir("source", 0o700, dir_fd=attempt)
            source = _child(attempt, "source")
            for item in tree.files:
                _check_time(deadline)
                parent = os.dup(source)
                try:
                    for part in item.path.split("/")[:-1]:
                        try: os.mkdir(part, 0o700, dir_fd=parent)
                        except FileExistsError: pass
                        child = _child(parent, part)
                        os.close(parent); parent = child
                    _write(parent, item.path.split("/")[-1], item.content,
                           0o500 if item.mode == 0o100755 else 0o400, deadline)
                    os.fsync(parent)
                finally:
                    os.close(parent)
            def freeze(directory):
                _check_time(deadline)
                for name in os.listdir(directory):
                    if stat.S_ISDIR(os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode):
                        child = _child(directory, name)
                        try: freeze(child)
                        finally: os.close(child)
                os.fchmod(directory, 0o500); os.fsync(directory)
            freeze(source)
            observed = _capture(source, deadline, policy)
            if observed.tree_sha != tree.tree_sha or observed.manifest_digest != tree.manifest_digest:
                raise BoundaryError("source import read-back differs")
            _write(attempt, RECEIPT, encode(receipt.document).encode(), 0o400, deadline)
            os.fsync(attempt)
            return self._observe(attempt, plan, deadline, policy)
        except (OSError, ValueError, TypeError):
            raise BoundaryError("source import unavailable; partial custody requires reconciliation") from None
        finally:
            if source is not None: os.close(source)
            if attempt is not None: os.close(attempt)
            if root is not None: os.close(root)
