"""Detached, bounded source snapshots. No checkout, hooks, filters or builds.

Files are captured only after a trusted stop observation. Git tree identities
are computed from immutable bytes, not a live worktree/index. Real filesystem
isolation is the future enrolled backend's responsibility, not this exporter.
"""
from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path, PurePosixPath
import re
import stat

from loopn.store import fingerprint
from loopn.verify.scan import secret_candidate
from loopn.verify.scope import ScopeError, ScopeRules, canonical_scope_rules
from loopn.engineering.contracts import BoundaryError, Envelope, StopObservation


MAX_FILES = 1024
MAX_BYTES = 8 * 1024 * 1024
MAX_FILE_BYTES = 1024 * 1024
MAX_DEPTH = 24
# Hard ceilings no explicit policy may exceed; keeps every bound finite.
POLICY_CEILINGS = {"max_files": 65536, "max_file_bytes": 64 * 1024 * 1024,
                   "max_total_bytes": 512 * 1024 * 1024, "max_directory_entries": 65536,
                   "max_directories": 65536}


@dataclass(frozen=True)
class SourcePolicy:
    """Immutable trusted source-freezing bounds. Defaults are the restrictive legacy limits."""
    max_files: int = MAX_FILES
    max_file_bytes: int = MAX_FILE_BYTES
    max_total_bytes: int = MAX_BYTES
    max_directory_entries: int = MAX_FILES
    max_directories: int = MAX_FILES
    allow_binary: bool = False

    def __post_init__(self):
        for key, ceiling in POLICY_CEILINGS.items():
            value = getattr(self, key)
            if type(value) is not int or not 1 <= value <= ceiling:
                raise BoundaryError("invalid source policy bound")
        if type(self.allow_binary) is not bool or self.max_file_bytes > self.max_total_bytes:
            raise BoundaryError("invalid source policy bound")

    @property
    def is_default(self):
        return self == DEFAULT_SOURCE_POLICY

    @property
    def identity(self):
        return fingerprint({"schema": "loopn.source-policy.v1", **self.__dict__})


DEFAULT_SOURCE_POLICY = SourcePolicy()


def source_policy(value):
    if type(value) is not SourcePolicy:
        raise BoundaryError("trusted source policy required")
    return value


class ReviewRequired(BoundaryError):
    pass


class HardGateFailure(BoundaryError):
    """Explicit revised-flow gate failure; ``code`` is scope, protected-path or executable-mode."""
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def safe_path(value):
    if (not isinstance(value, str) or not value or len(value.encode()) > 240
            or value.startswith("/") or "\\" in value or ":" in value
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)):
        raise BoundaryError("unsafe source path")
    parts = value.split("/")
    if len(parts) > MAX_DEPTH or any(x in ("", ".", "..") or x.endswith((".", " ")) for x in parts):
        raise BoundaryError("unsafe source path component")
    if any(x.casefold() in (".git", ".loopn") for x in parts):
        raise BoundaryError("shared Git or controller metadata is forbidden")
    return value


def git_hash(kind, data):
    return hashlib.sha1(kind.encode() + b" " + str(len(data)).encode() + b"\0" + data).hexdigest()


@dataclass(frozen=True)
class SourceFile:
    path: str
    content: bytes
    mode: int = 0o100644
    policy: SourcePolicy = field(default=DEFAULT_SOURCE_POLICY, compare=False)

    def __post_init__(self):
        safe_path(self.path)
        source_policy(self.policy)
        if not isinstance(self.content, bytes) or len(self.content) > self.policy.max_file_bytes or self.mode not in (0o100644, 0o100755):
            raise BoundaryError("unsupported source bytes, size or file mode")
        if not self.policy.allow_binary:
            try:
                self.content.decode("utf-8", "strict")
            except UnicodeError:
                raise BoundaryError("binary or invalid UTF-8 source requires review") from None
            if b"\0" in self.content:
                raise BoundaryError("source secret/binary gate requires review")
        if secret_candidate(self.path, self.content):
            raise BoundaryError("source secret/binary gate requires review")

    @property
    def blob_sha(self):
        return git_hash("blob", self.content)


def _tree(files):
    root = {}
    for file in files:
        branch = root
        parts = file.path.split("/")
        for part in parts[:-1]:
            node = branch.setdefault(part, {})
            if not isinstance(node, dict):
                raise BoundaryError("file and directory path collision")
            branch = node
        if parts[-1] in branch:
            raise BoundaryError("duplicate or conflicting source path")
        branch[parts[-1]] = file

    def freeze(branch):
        entries = []
        for name, node in branch.items():
            if isinstance(node, dict):
                entries.append((name.encode() + b"/", b"40000 " + name.encode() + b"\0" + bytes.fromhex(freeze(node))))
            else:
                entries.append((name.encode(), format(node.mode, "o").encode() + b" " + name.encode() + b"\0" + bytes.fromhex(node.blob_sha)))
        return git_hash("tree", b"".join(raw for _, raw in sorted(entries)))
    return freeze(root)


def _check_layout(paths, policy):
    """Apply capture's directory bounds (root counted) to a path list."""
    children = {"": set()}
    for path in paths:
        parts = path.split("/")
        for index in range(len(parts)):
            parent = "/".join(parts[:index])
            children.setdefault(parent, set()).add(parts[index])
            if index + 1 < len(parts):
                children.setdefault("/".join(parts[:index + 1]), set())
    if (len(children) > policy.max_directories
            or any(len(names) > policy.max_directory_entries for names in children.values())):
        raise BoundaryError("directory enumeration exceeds bounds")


@dataclass(frozen=True)
class FrozenTree:
    files: tuple[SourceFile, ...]
    policy: SourcePolicy = field(default=DEFAULT_SOURCE_POLICY, compare=False)

    def __post_init__(self):
        source_policy(self.policy)
        if (not isinstance(self.files, tuple) or len(self.files) > self.policy.max_files
                or any(not isinstance(x, SourceFile) or x.policy != self.policy for x in self.files)
                or sum(len(x.content) for x in self.files) > self.policy.max_total_bytes):
            raise BoundaryError("source snapshot exceeds bounds")
        names = [file.path.casefold() for file in self.files]
        if len(set(names)) != len(names):
            raise BoundaryError("duplicate or case-colliding source paths")
        _check_layout([file.path for file in self.files], self.policy)
        _tree(self.files)

    @property
    def tree_sha(self):
        return _tree(self.files)

    @property
    def manifest_digest(self):
        return fingerprint([{"path": x.path, "mode": x.mode, "blob": x.blob_sha}
                            for x in sorted(self.files, key=lambda f: f.path)])

    def export(self, destination):
        """Create a new detached source directory; never overwrite a path.

        Destination must be under the trusted controller's private directory.
        Source has no Git common directory, config, hooks, credentials or refs.
        The directory is not itself an OS security boundary.
        """
        target = Path(destination)
        if not target.is_absolute() or target.parent.resolve() != target.parent:
            raise BoundaryError("export needs a canonical trusted parent")
        parent_info = target.parent.stat()
        if parent_info.st_uid != os.getuid() or parent_info.st_mode & 0o077:
            raise BoundaryError("export parent must be owner-only")
        target.mkdir(mode=0o700)
        try:
            for source in self.files:
                file = target.joinpath(*source.path.split("/"))
                file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                fd = os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o700 if source.mode == 0o100755 else 0o600)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(source.content)
                    stream.flush()
                    os.fsync(stream.fileno())
            return target
        except BaseException:
            # Preserve a failed export for explicit controller-owned cleanup;
            # do not recursively delete a path after an uncertain interruption.
            raise BoundaryError("detached export incomplete; owned cleanup required") from None


def capture(directory, policy=DEFAULT_SOURCE_POLICY):
    """Read regular single-link source files through no-follow directory FDs."""
    source_policy(policy)
    root = Path(directory)
    if not root.is_absolute() or root.resolve() != root:
        raise BoundaryError("source root must be canonical and contain no symlink ancestors")
    files, total, directories = [], 0, 0
    def walk(fd, prefix, depth):
        nonlocal total, directories
        directories += 1
        if directories > policy.max_directories or depth > MAX_DEPTH:
            raise BoundaryError("directory enumeration exceeds bounds")
        names = os.listdir(fd)
        if len(names) > policy.max_directory_entries:
            raise BoundaryError("directory entry bound exceeded")
        for name in sorted(names):
            path = safe_path(prefix + name)
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                child = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                try:
                    walk(child, path + "/", depth + 1)
                finally:
                    os.close(child)
            elif stat.S_ISREG(info.st_mode):
                handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                with os.fdopen(handle, "rb") as stream:
                    before = os.fstat(stream.fileno())
                    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
                            or before.st_uid != os.getuid() or before.st_size > policy.max_file_bytes
                            or (info.st_dev, info.st_ino) != (before.st_dev, before.st_ino)):
                        raise BoundaryError("unsafe or replaced source file")
                    data = stream.read(policy.max_file_bytes + 1)
                    after = os.fstat(stream.fileno())
                    if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                        raise BoundaryError("source changed while freezing")
                total += len(data)
                if total > policy.max_total_bytes or len(files) >= policy.max_files:
                    raise BoundaryError("source enumeration exceeds bounds")
                files.append(SourceFile(path, data, 0o100755 if before.st_mode & 0o111 else 0o100644, policy))
            else:
                raise BoundaryError("symlinks, sockets and special source files are forbidden")
    try:
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise BoundaryError("source root must remain owner-only")
            walk(fd, "", 0)
        finally:
            os.close(fd)
    except (OSError, ValueError):
        raise BoundaryError("source could not be frozen safely") from None
    return FrozenTree(tuple(files), policy)


def protected_path(path):
    parts = PurePosixPath(path).parts
    names = {x.casefold() for x in parts}
    return (bool(names & {".github", ".codex", ".mcp.json", "tests", "test", "agents.md", ".gitmodules", ".gitattributes", "makefile", "cmakelists.txt", "pyproject.toml", "package.json", "package-lock.json", "conftest.py", "pytest.ini", "tox.ini", "setup.cfg", ".coveragerc", "cargo.toml", "cargo.lock"})
            or any(x.startswith("test_") or x.endswith(("_test.py", "_test.c", "_test.cc", "_test.cpp", "_test.cxx")) for x in names))


@dataclass(frozen=True)
class PathPolicy:
    allowed: tuple[str, ...]
    max_changed_files: int = 40
    max_changed_bytes: int = MAX_FILE_BYTES

    def __post_init__(self):
        if not isinstance(self.allowed, tuple) or not self.allowed:
            raise BoundaryError("explicit trusted task path policy required")
        for path in self.allowed:
            safe_path(path[:-1] if path.endswith("/") else path)
        if (type(self.max_changed_files) is not int or not 1 <= self.max_changed_files <= 100
                or type(self.max_changed_bytes) is not int or not 1 <= self.max_changed_bytes <= MAX_BYTES):
            raise BoundaryError("invalid candidate change bounds")

    @property
    def identity(self):
        return fingerprint(self.__dict__)


@dataclass(frozen=True)
class Candidate:
    envelope: Envelope
    baseline: FrozenTree
    frozen: FrozenTree
    policy: PathPolicy
    changed_paths: tuple[str, ...]
    simulated: bool
    rules: ScopeRules | None = None  # canonical rules; authority comes from the enrolled profile

    def __post_init__(self):
        if self.rules is not None:
            object.__setattr__(self, "rules", _canonical_rules(self.rules))

    @property
    def identity(self):
        document = {"envelope": self.envelope.identity, "base_tree": self.baseline.tree_sha,
                    "tree": self.frozen.tree_sha, "path_policy": self.policy.identity,
                    "simulated": self.simulated}
        # Default policy keeps legacy identities; any other policy changes them.
        if not self.frozen.policy.is_default or not self.baseline.policy.is_default:
            document["source_policy"] = [self.baseline.policy.identity, self.frozen.policy.identity]
        if self.rules is not None:
            document["scope_rules"] = fingerprint(_canonical_rules(self.rules).document)
        return fingerprint(document)


def freeze_candidate(directory, *, envelope, baseline, policy, stopped: StopObservation, rules=None):
    stopped.require(envelope)
    if policy.allowed != envelope.allowed_paths:
        raise BoundaryError("workspace policy differs from the exact approved task paths")
    frozen = capture(directory, baseline.policy)
    changed = gate_change(baseline, frozen, policy, rules)
    return Candidate(envelope, baseline, frozen, policy, changed, stopped.simulated, rules)


# Configuration, security and CI names stay review-gated even when nested under a test path.
_NOT_TEST_SOURCE = {".github", ".codex", ".mcp.json", "agents.md", ".gitmodules", ".gitattributes", "makefile", "cmakelists.txt",
                    "pyproject.toml", "package.json", "package-lock.json", "conftest.py", "pytest.ini", "tox.ini", "setup.cfg",
                    ".coveragerc", "cargo.toml", "cargo.lock", "scripts", "tools", "bin", "ci"}
_TEST_SOURCE_SUFFIXES = {".py", ".c", ".cc", ".cpp", ".cxx"}


def _test_edit(path):
    """Require a test-source filename and extension, never just membership in tests/."""
    parts = PurePosixPath(path).parts
    names = {x.casefold() for x in parts}
    if names & _NOT_TEST_SOURCE:
        return False
    leaf = PurePosixPath(parts[-1].casefold())
    return (leaf.suffix in _TEST_SOURCE_SUFFIXES
            and ((leaf.stem.startswith("test_") and len(leaf.stem) > 5)
                 or (leaf.stem.endswith("_test") and len(leaf.stem) > 5)))


def _canonical_rules(rules):
    try:
        return canonical_scope_rules(rules)
    except ScopeError as exc:
        raise BoundaryError("canonical scope rules required") from exc


def _hard_gates(before, after, changed, rules):
    for path in changed:
        if not rules.in_scope(path):
            raise HardGateFailure("scope", "candidate changed a path outside the approved scope")
        if rules.is_protected(path):
            raise HardGateFailure("protected-path", "candidate changed a project-protected path")
        old, new = before.get(path), after.get(path)
        if new is not None and (old.mode if old is not None else 0o100644) != new.mode and not rules.allow_mode_changes:
            raise HardGateFailure("executable-mode", "unauthorized executable-mode change")


def gate_change(baseline, frozen, policy, rules=None):
    """Reapply candidate gates at publication without reading mutable source.

    ``rules`` (a trusted ``loopn.verify.scope.ScopeRules``) selects the revised flow: scope, project-protected
    and executable-mode violations become ``HardGateFailure``; explicitly permitted test-source edits skip the
    review gate. Without it the legacy gates apply unchanged."""
    before = {x.path: x for x in baseline.files}
    after = {x.path: x for x in frozen.files}
    changed = tuple(sorted(path for path in before.keys() | after.keys() if before.get(path) != after.get(path)))
    if not changed:
        raise ReviewRequired("no-change result requires review, not an empty PR")
    if rules is not None:
        rules = _canonical_rules(rules)
        _hard_gates(before, after, changed, rules)
    if len(changed) > policy.max_changed_files or sum(len(after[p].content) for p in changed if p in after) > policy.max_changed_bytes:
        raise BoundaryError("candidate exceeds authorized diff bounds")
    for path in changed:
        if not any(path.startswith(rule) if rule.endswith("/") else path == rule for rule in policy.allowed):
            raise BoundaryError("candidate changed a path outside the task policy")
        if path not in after or (protected_path(path) and not (rules is not None and rules.allow_test_edits and _test_edit(path))):
            raise ReviewRequired("deletion or test/build/security policy change requires human review")
    return changed
