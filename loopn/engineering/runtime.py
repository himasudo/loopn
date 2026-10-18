"""Controller-owned, hash-pinned runtime staging. No CLI or agent execution.

The manifest is supplied by reviewed controller policy, never candidate source.
An ELF header/hash is custody evidence, not signature, compatibility, sandbox
acceptance or permission to execute. NativeCodexAdapter remains unavailable.
"""
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path, PurePosixPath
import stat
import time

from loopn.store import fingerprint
from .contracts import BoundaryError, Envelope, digest


PINNED_CLI = "0.163.0"
MACHINE = {"x86_64": 62, "aarch64": 183}
LIMITS = {"codex": 320 * 1024 * 1024, "bwrap": 16 * 1024 * 1024,
          "code_mode_host": 320 * 1024 * 1024}
OUTPUTS = {"codex": "codex", "bwrap": "codex-resources/bwrap",
           "code_mode_host": "codex-code-mode-host"}
READ_SIZE = 1024 * 1024
STAGING_SECONDS = 30
MAX_PINS_BYTES = 4096


@dataclass(frozen=True)
class RuntimeArtifact:
    role: str
    source_path: str
    sha256: str
    size_bytes: int

    def __post_init__(self):
        if not isinstance(self.role, str) or self.role not in LIMITS:
            raise BoundaryError("unsupported runtime component")
        path = PurePosixPath(self.source_path) if isinstance(self.source_path, str) else None
        if (path is None or path.is_absolute() or str(path) != self.source_path
                or not 1 <= len(path.parts) <= 8 or len(self.source_path) > 240
                or any(not part or part.startswith(".") or any(
                    not (ch.isascii() and (ch.isalnum() or ch in "_-+@.")) for ch in part)
                       for part in path.parts)
                or path.name != PurePosixPath(OUTPUTS[self.role]).name):
            raise BoundaryError("reviewed relative runtime component path required")
        digest(self.sha256)
        if type(self.size_bytes) is not int or not 64 <= self.size_bytes <= LIMITS[self.role]:
            raise BoundaryError("runtime component exceeds reviewed size bounds")


@dataclass(frozen=True)
class RuntimeManifest:
    cli_version: str
    architecture: str
    artifacts: tuple[RuntimeArtifact, ...]

    def __post_init__(self):
        if (self.cli_version != PINNED_CLI or not isinstance(self.architecture, str)
                or self.architecture not in MACHINE or not isinstance(self.artifacts, tuple)
                or len(self.artifacts) != len(LIMITS)
                or any(not isinstance(item, RuntimeArtifact) for item in self.artifacts)
                or {item.role for item in self.artifacts} != set(LIMITS)
                or len({item.source_path for item in self.artifacts}) != len(LIMITS)):
            raise BoundaryError("complete pinned Codex, bwrap and Code Mode host manifest required")

    @property
    def document(self):
        return {"schema": "loopn.codex-runtime-bundle.v1", "cli_version": self.cli_version,
                "architecture": self.architecture,
                "artifacts": [{**item.__dict__, "output_path": OUTPUTS[item.role]}
                              for item in sorted(self.artifacts, key=lambda item: item.role)],
                "file_mode": 0o500}

    @property
    def identity(self):
        return fingerprint(self.document)


def parse_runtime_pins(raw, *, source_paths):
    """Bind trusted controller-supplied binary pins to reviewed source paths.

    Pins contain no private installation paths. The caller supplies explicit
    relative paths under its trusted installation root, outside agent control.
    No report/discovery field becomes policy, no file is opened here, and the
    resulting manifest still needs frozen policy binding before staging.
    """
    from .codex import strict_json
    if (not isinstance(raw, bytes) or not raw or len(raw) > MAX_PINS_BYTES
            or not isinstance(source_paths, dict) or set(source_paths) != set(LIMITS)):
        raise BoundaryError("bounded runtime pins and explicit component paths required")
    data = strict_json(raw)
    if (not isinstance(data, dict)
            or set(data) != {"schema", "cli_version", "architecture", "artifacts"}
            or data["schema"] != "loopn.codex-runtime-pins.v1"
            or not isinstance(data["artifacts"], list) or len(data["artifacts"]) != len(LIMITS)):
        raise BoundaryError("reviewed runtime pins schema required")
    artifacts = []
    for item in data["artifacts"]:
        if (not isinstance(item, dict) or set(item) != {"role", "sha256", "size_bytes"}
                or not isinstance(item["role"], str) or item["role"] not in source_paths):
            raise BoundaryError("exact runtime component pins required")
        artifacts.append(RuntimeArtifact(item["role"], source_paths[item["role"]],
                                         item["sha256"], item["size_bytes"]))
    return RuntimeManifest(data["cli_version"], data["architecture"], tuple(artifacts))


@dataclass(frozen=True)
class RuntimeStagingReceipt:
    manifest_digest: str
    policy_digest: str
    envelope_digest: str
    # Only role, digest and size; no host path, account, environment or auth data.
    artifacts: tuple[tuple[str, str, int], ...]

    def require(self, manifest, profile, envelope):
        _binding(manifest, profile, envelope)
        expected = tuple(sorted((item.role, item.sha256, item.size_bytes) for item in manifest.artifacts))
        if (self.manifest_digest != manifest.identity or self.policy_digest != profile.identity
                or self.envelope_digest != envelope.identity or self.artifacts != expected):
            raise BoundaryError("runtime custody receipt does not match the frozen policy/attempt")


def _binding(manifest, profile, envelope):
    from .profile import RepositoryProfile
    if (not isinstance(manifest, RuntimeManifest) or not isinstance(profile, RepositoryProfile)
            or not isinstance(envelope, Envelope) or profile.runtime_bundle_digest != manifest.identity
            or envelope.policy_digest != profile.identity or envelope.repository_id != profile.repository_id):
        raise BoundaryError("runtime bundle is not bound to the frozen repository policy/attempt")


def _trusted(info, *, private=False):
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.getuid())
            or info.st_mode & 0o022
            or private and (info.st_uid != os.getuid() or info.st_mode & 0o077)):
        raise BoundaryError("runtime directory ownership or permissions are unsafe")


def _directory(path, *, private=False):
    """Pin every absolute component with no-follow directory descriptors."""
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise BoundaryError("canonical absolute runtime directory required")
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        _trusted(os.fstat(fd))
        for part in path.parts[1:]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            os.close(fd); fd = child
            _trusted(os.fstat(fd))
        if private:
            _trusted(os.fstat(fd), private=True)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _source(root, artifact):
    fd = os.dup(root)
    try:
        parts = artifact.source_path.split("/")
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
            os.close(fd); fd = child
            _trusted(os.fstat(fd))
        source = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=fd)
        try:
            info = os.fstat(source)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_uid not in (0, os.getuid()) or info.st_mode & 0o6022
                    or not info.st_mode & 0o111 or info.st_size != artifact.size_bytes):
                raise BoundaryError("runtime component metadata differs from reviewed bounds")
            return source, info
        except BaseException:
            os.close(source)
            raise
    finally:
        os.close(fd)


def _identity(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_uid, info.st_gid,
            info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _elf(header, architecture):
    # Format/architecture admission only. No loader, interpreter or linked-library
    # execution is performed and this is not a complete ELF/ABI verifier.
    return (len(header) >= 64 and header[:7] == b"\x7fELF\x02\x01\x01"
            and int.from_bytes(header[16:18], "little") in (2, 3)
            and int.from_bytes(header[18:20], "little") == MACHINE[architecture]
            and int.from_bytes(header[20:24], "little") == 1
            and int.from_bytes(header[52:54], "little") == 64)


def _copy(source, before, parent, name, artifact, architecture, deadline):
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                 0o600, dir_fd=parent)
    try:
        observed, total, header = hashlib.sha256(), 0, bytearray()
        while True:
            if time.monotonic() >= deadline:
                raise BoundaryError("runtime staging deadline exceeded")
            block = os.read(source, min(READ_SIZE, artifact.size_bytes - total + 1))
            if not block:
                break
            total += len(block)
            if total > artifact.size_bytes:
                raise BoundaryError("runtime component changed or exceeded its byte bound")
            if len(header) < 64:
                header.extend(block[:64-len(header)])
            observed.update(block)
            pending = memoryview(block)
            while pending:
                if time.monotonic() >= deadline:
                    raise BoundaryError("runtime staging deadline exceeded")
                count = os.write(fd, pending)
                if count <= 0:
                    raise BoundaryError("runtime staging write made no progress")
                pending = pending[count:]
        if (total != artifact.size_bytes or observed.hexdigest() != artifact.sha256
                or _identity(before) != _identity(os.fstat(source)) or not _elf(header, architecture)):
            raise BoundaryError("runtime component bytes, ELF header or metadata changed")
        os.fchmod(fd, 0o500); os.fsync(fd)
        written = os.fstat(fd)
        if (written.st_size != artifact.size_bytes or written.st_nlink != 1
                or written.st_uid != os.getuid() or stat.S_IMODE(written.st_mode) != 0o500):
            raise BoundaryError("runtime output metadata was not established")
    finally:
        os.close(fd)


def stage_runtime(manifest, installation_root, destination, *, profile, envelope):
    """Copy exactly three pinned binaries into a new controller-private bundle.

    No discovery, directory enumeration, config/auth copying, process launch or
    network access. The caller supplies a trusted installation root and private
    destination parent, outside repository/agent control. Blocking filesystem
    syscalls, compromised same-UID hosts and runtime containment are not proved.
    The returned receipt does not attest later file state or grant enrollment.
    """
    _binding(manifest, profile, envelope)
    installation, target = Path(installation_root), Path(destination)
    if (not installation.is_absolute() or not target.is_absolute() or target.name in ("", ".", "..")
            or ".." in installation.parts or ".." in target.parts
            or target.is_relative_to(installation) or installation.is_relative_to(target)):
        raise BoundaryError("separate absolute installation and bundle paths required")
    root = parent = output = resources = None
    sources, created = [], False
    deadline = time.monotonic() + STAGING_SECONDS
    try:
        root = _directory(installation)
        parent = _directory(target.parent, private=True)
        for artifact in sorted(manifest.artifacts, key=lambda item: item.role):
            fd, info = _source(root, artifact)
            sources.append((artifact, fd, info))
        os.mkdir(target.name, mode=0o700, dir_fd=parent); created = True
        output = os.open(target.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=parent)
        os.mkdir("codex-resources", mode=0o700, dir_fd=output)
        resources = os.open("codex-resources", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=output)
        for artifact, source, before in sources:
            name = PurePosixPath(OUTPUTS[artifact.role]).name
            _copy(source, before, resources if artifact.role == "bwrap" else output,
                  name, artifact, manifest.architecture, deadline)
        os.fchmod(resources, 0o500); os.fsync(resources)
        os.fchmod(output, 0o500); os.fsync(output); os.fsync(parent)
        receipt = RuntimeStagingReceipt(manifest.identity, profile.identity, envelope.identity,
            tuple(sorted((item.role, item.sha256, item.size_bytes) for item in manifest.artifacts)))
        receipt.require(manifest, profile, envelope)
        return receipt
    except BaseException as error:
        if created and output is not None:
            try:
                # Only fixed names through owned descriptors. Do not recursively
                # traverse a replaced path or remove unrelated destination data.
                os.fchmod(output, 0o700)
                if resources is not None:
                    os.fchmod(resources, 0o700)
                    for name in ("bwrap",):
                        try:
                            os.unlink(name, dir_fd=resources)
                        except FileNotFoundError:
                            pass
                    linked_resources = os.stat("codex-resources", dir_fd=output, follow_symlinks=False)
                    owned_resources = os.fstat(resources)
                    if (linked_resources.st_dev, linked_resources.st_ino) != (owned_resources.st_dev, owned_resources.st_ino):
                        raise OSError()
                    os.rmdir("codex-resources", dir_fd=output)
                for name in ("codex", "codex-code-mode-host"):
                    try:
                        os.unlink(name, dir_fd=output)
                    except FileNotFoundError:
                        pass
                linked = os.stat(target.name, dir_fd=parent, follow_symlinks=False)
                owned = os.fstat(output)
                if (linked.st_dev, linked.st_ino) != (owned.st_dev, owned.st_ino):
                    raise OSError()
                os.rmdir(target.name, dir_fd=parent)
            except OSError:
                raise BoundaryError("runtime staging incomplete; owned cleanup required") from None
        elif created:
            raise BoundaryError("runtime staging incomplete; owned cleanup required") from None
        if isinstance(error, (OSError, BoundaryError)):
            raise BoundaryError("runtime staging refused; no execution authorized") from None
        raise
    finally:
        for _, fd, _ in sources:
            os.close(fd)
        for fd in (resources, output, parent, root):
            if fd is not None:
                os.close(fd)
