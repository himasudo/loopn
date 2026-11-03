"""Bounded Podman 4.9.3 protocol for offline jobs, not native enrollment.

No subprocess, socket, credential, image pull or agent is started here. The
built-in native transport is closed. A recorded transport exercises the same
command/inspection protocol; its observations remain explicitly simulated.
"""
from dataclasses import dataclass
from pathlib import PurePosixPath
import re

from loopn.store import fingerprint
from .codex import strict_json
from .contracts import BoundaryError, Envelope, digest, object_id, opaque_id, require_native_execution


MAX_RESPONSE = 64 * 1024
LABEL = "io.loopn."
CONTAINER_STATES = {"created", "configured", "running", "paused", "exited", "stopped", "dead", "removing"}
ARGUMENT_TEMPLATES = (
    "--pull=never", "--network=none", "--read-only", "--read-only-tmpfs=false", "--cap-drop=all",
    "--security-opt=no-new-privileges", "--cgroups=enabled", "--cgroupns=private", "--pid=private",
    "--ipc=none", "--uts=private", "--user=65532:65532", "--userns=keep-id:uid=65532,gid=65532",
    "--memory={memory_bytes}", "--memory-swap={memory_bytes}", "--pids-limit={pids}", "--cpus={cpus}",
    "--ulimit=nofile=1024:1024", "--ulimit=core=0:0", "--restart=no", "--log-driver=none",
    "--health-cmd=none", "--image-volume=ignore", "--http-proxy=false", "--unsetenv-all",
    "--env=PATH=/usr/bin:/bin", "--env=HOME=/work", "--env=TMPDIR=/tmp", "--env=LANG=C.UTF-8",
    "--workdir=/work", "--timeout={runtime_seconds}", "--stop-timeout=2",
    "--mount=type=bind,src={source},dst=/source,ro=true",
    "--tmpfs=/work:rw,exec,nosuid,nodev,size={scratch_bytes},uid=65532,gid=65532,mode=700",
    "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=16777216,uid=65532,gid=65532,mode=700",
    "--entrypoint={executable}",
)


def container_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise BoundaryError("full owned container identity required")
    return value


def job_name(ident):
    return "loopn-job-" + opaque_id(ident)


@dataclass(frozen=True)
class OfflineJobPolicy:
    jobs_root: str
    memory_bytes: int = 512 * 1024 * 1024
    scratch_bytes: int = 256 * 1024 * 1024
    pids: int = 128
    cpus: int = 1

    def __post_init__(self):
        root = PurePosixPath(self.jobs_root) if isinstance(self.jobs_root, str) else None
        if (root is None or not root.is_absolute() or str(root) != self.jobs_root
                or len(root.parts) < 3 or len(self.jobs_root) > 240
                or any(part in (".", "..") for part in root.parts)
                or any(ch in self.jobs_root for ch in ",:\\\n\r\0")
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in self.jobs_root)):
            raise BoundaryError("explicit canonical worker job root required")
        for value, minimum, maximum in ((self.memory_bytes, 64 * 1024 * 1024, 8 * 1024**3),
                (self.scratch_bytes, 16 * 1024 * 1024, 1024**3), (self.pids, 16, 512), (self.cpus, 1, 8)):
            if type(value) is not int or not minimum <= value <= maximum:
                raise BoundaryError("bounded offline job resources required")

    @property
    def document(self):
        return {"schema": "loopn.offline-job-policy.v1", **self.__dict__,
                "podman_version": "4.9.3", "network": "none", "image_pull": "never",
                "container_user": "65532:65532", "host_source_writable": False,
                "logs": "none", "restart": "no", "argument_templates": ARGUMENT_TEMPLATES}

    @property
    def identity(self):
        return fingerprint(self.document)


@dataclass(frozen=True)
class JobPlan:
    envelope: Envelope
    repository_policy: str
    worker_policy: OfflineJobPolicy
    ordinal: int
    tree_sha: str
    image_id: str
    command: tuple[str, ...]
    runtime_seconds: int
    simulated: bool

    def __post_init__(self):
        if not isinstance(self.envelope, Envelope) or not isinstance(self.worker_policy, OfflineJobPolicy):
            raise BoundaryError("typed frozen job subject required")
        digest(self.repository_policy); object_id(self.tree_sha)
        if not isinstance(self.image_id, str) or not self.image_id.startswith("sha256:"):
            raise BoundaryError("explicit local immutable image identity required")
        container_id(self.image_id[7:])
        if (self.repository_policy != self.envelope.policy_digest
                or type(self.ordinal) is not int or not 0 <= self.ordinal < 20
                or not isinstance(self.command, tuple) or not 1 <= len(self.command) <= 32
                or any(not isinstance(arg, str) or not arg or len(arg) > 512
                       or any(ord(ch) < 32 or ord(ch) == 127 for ch in arg) for arg in self.command)
                or not re.fullmatch(r"/[A-Za-z0-9_./+-]+", self.command[0])
                or ".." in PurePosixPath(self.command[0]).parts
                or type(self.runtime_seconds) is not int
                or not 1 <= self.runtime_seconds <= self.envelope.runtime_seconds
                or type(self.simulated) is not bool):
            raise BoundaryError("bounded controller-owned offline command required")

    @property
    def source(self):
        return str(PurePosixPath(self.worker_policy.jobs_root) / self.envelope.attempt_id / "source")

    @property
    def document(self):
        return {"schema": "loopn.offline-job.v1", "envelope": self.envelope.__dict__,
                "repository_policy": self.repository_policy, "worker_policy": self.worker_policy.__dict__,
                "worker_policy_digest": self.worker_policy.identity,
                "ordinal": self.ordinal, "tree_sha": self.tree_sha, "image_id": self.image_id,
                "command": self.command, "runtime_seconds": self.runtime_seconds, "simulated": self.simulated}

    @property
    def identity(self):
        return fingerprint(self.document)

    def labels(self, ident):
        return {LABEL + "job": opaque_id(ident), LABEL + "plan": self.identity,
                LABEL + "envelope": self.envelope.identity}

    def create_arguments(self, ident):
        values = {**self.worker_policy.__dict__, "runtime_seconds": self.runtime_seconds,
                  "source": self.source, "executable": self.command[0]}
        args = ["container", "create", "--name=" + job_name(ident)]
        args.extend(template.format(**values) for template in ARGUMENT_TEMPLATES)
        args.extend("--label=" + key + "=" + value for key, value in sorted(self.labels(ident).items()))
        return tuple(args) + (self.image_id, *self.command[1:])


def decode_plan(document):
    if not isinstance(document, (str, bytes)) or len(document) > MAX_RESPONSE:
        raise BoundaryError("bounded stored job plan required")
    data = strict_json(document)
    if not isinstance(data, dict) or set(data) != {"schema", "envelope", "repository_policy", "worker_policy", "worker_policy_digest",
            "ordinal", "tree_sha", "image_id", "command", "runtime_seconds", "simulated"} or data.pop("schema") != "loopn.offline-job.v1":
        raise BoundaryError("invalid stored job plan")
    try:
        envelope = data.pop("envelope")
        if (not isinstance(envelope, dict) or not isinstance(envelope.get("allowed_paths"), list)
                or not isinstance(data["worker_policy"], dict) or not isinstance(data["command"], list)):
            raise BoundaryError("typed stored job fields required")
        envelope["allowed_paths"] = tuple(envelope["allowed_paths"])
        data["envelope"] = Envelope(**envelope)
        data["worker_policy"] = OfflineJobPolicy(**data["worker_policy"])
        if data.pop("worker_policy_digest") != data["worker_policy"].identity:
            raise BoundaryError("stored worker recipe differs from the reviewed policy")
        data["command"] = tuple(data["command"])
        return JobPlan(**data)
    except (TypeError, KeyError, AttributeError):
        raise BoundaryError("invalid stored job plan") from None


class BackendError(BoundaryError):
    """Unknown backend outcome; never includes raw commands or output."""


class OwnershipError(BoundaryError):
    """A returned container conflicts with the recorded immutable subject."""


@dataclass(frozen=True)
class Reply:
    code: int
    output: bytes = b""


@dataclass(frozen=True)
class ContainerObservation:
    ident: str
    state: str
    exit_code: int | None


class NativePodmanTransport:
    simulated = False

    def request(self, arguments):
        require_native_execution()
        # Lifting the Codex gate alone must never introduce an implicit local
        # host fallback. Separate worker-identity/IPC enrollment is still needed.
        raise BoundaryError("native worker transport is not enrolled")


class PodmanBackend:
    def __init__(self, transport=None):
        self.transport = transport if transport is not None else NativePodmanTransport()
        if type(getattr(self.transport, "simulated", None)) is not bool:
            raise BoundaryError("explicit backend provenance required")
        self.simulated = self.transport.simulated

    def _call(self, arguments, *, ident=None, plan=None):
        if self.simulated is not True:
            require_native_execution()
        try:
            if hasattr(self.transport, 'request_for_job'):
                reply = self.transport.request_for_job(ident, plan, tuple(arguments))
            else:
                reply = self.transport.request(tuple(arguments))
        except Exception:
            raise BackendError("worker operation outcome unavailable") from None
        if (not isinstance(reply, Reply) or type(reply.code) is not int
                or not isinstance(reply.output, bytes) or len(reply.output) > MAX_RESPONSE):
            raise BackendError("worker response contract unavailable")
        return reply

    def create(self, ident, plan, *, operation=None, deadline=None):
        reply = self._call(plan.create_arguments(ident), ident=ident, plan=plan)
        if reply.code != 0:
            raise BackendError("container creation outcome unavailable")
        try:
            return container_id(reply.output.decode("ascii").strip())
        except (UnicodeError, BoundaryError):
            raise BackendError("container creation identity unavailable") from None

    def inspect(self, ident, plan, known_id=None, *, deadline=None):
        target = container_id(known_id) if known_id is not None else job_name(ident)
        exists = self._call(("container", "exists", target), ident=ident, plan=plan)
        if exists.code == 1:
            return None
        if exists.code != 0:
            raise BackendError("container existence is unknown")
        result = self._call(("container", "inspect", target), ident=ident, plan=plan)
        if result.code != 0:
            raise BackendError("container inspection is unknown")
        try:
            rows = strict_json(result.output)
            if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
                raise ValueError()
            row = rows[0]; cid = container_id(row.get("Id"))
            labels = row["Config"]["Labels"]
            image = row["Image"]
            state = row["State"]; status = state["Status"]
            code = state.get("ExitCode")
            if (row["Name"] != job_name(ident) or not isinstance(labels, dict)
                    or any(labels.get(key) != value for key, value in plan.labels(ident).items())
                    or not isinstance(image, str) or image.removeprefix("sha256:") != plan.image_id[7:]
                    or known_id is not None and cid != known_id):
                raise OwnershipError("container identity conflicts with recorded ownership")
            if (not isinstance(status, str) or status not in CONTAINER_STATES
                    or type(state.get("Running")) is not bool
                    or state["Running"] != (status in ("running", "paused"))
                    or code is not None and (type(code) is not int or not 0 <= code <= 255)):
                raise ValueError()
            return ContainerObservation(cid, status, code if status in ("exited", "stopped", "dead") else None)
        except OwnershipError:
            raise
        except (BoundaryError, ValueError, TypeError, KeyError, IndexError, AttributeError):
            raise BackendError("container inspection contract unavailable") from None

    def start(self, cid, **context):
        if self._call(("container", "start", container_id(cid)), ident=context.get('ident'), plan=context.get('plan')).code != 0:
            raise BackendError("container start outcome unavailable")

    def stop(self, cid, **context):
        if self._call(("container", "kill", "--signal=KILL", container_id(cid)), ident=context.get('ident'), plan=context.get('plan')).code != 0:
            raise BackendError("container stop outcome unavailable")

    def remove(self, cid, **context):
        # No force/prune/all/name fallback; caller first observes this full ID.
        if self._call(("container", "rm", container_id(cid)), ident=context.get('ident'), plan=context.get('plan')).code != 0:
            raise BackendError("container removal outcome unavailable")
