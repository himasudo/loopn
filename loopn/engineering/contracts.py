"""Version-bound inputs and the still-closed native execution boundary."""
from dataclasses import dataclass
import re

from loopn import Conflict
from loopn.store import fingerprint


class BoundaryError(Conflict):
    """A required trust or evidence boundary was not established."""


def object_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}", value):
        raise BoundaryError("a full SHA-1 Git object identity is required")
    return value


def digest(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise BoundaryError("a full policy or evidence digest is required")
    return value


def opaque_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value):
        raise BoundaryError("a controller-generated opaque identity is required")
    return value


@dataclass(frozen=True)
class Envelope:
    project_id: str
    repository_id: int
    task_id: str
    attempt_id: str
    phase_digest: str
    policy_digest: str
    base_sha: str
    generation: int
    kind: str
    runtime_seconds: int
    allowed_paths: tuple[str, ...]

    def __post_init__(self):
        from .workspace import PathPolicy
        PathPolicy(self.allowed_paths)
        for value in (self.project_id, self.task_id, self.attempt_id):
            opaque_id(value)
        for value in (self.phase_digest, self.policy_digest):
            digest(value)
        object_id(self.base_sha)
        if (type(self.repository_id) is not int or self.repository_id <= 0
                or type(self.generation) is not int or self.generation < 1
                or self.kind not in ("code", "investigation")
                or type(self.runtime_seconds) is not int
                or not 1 <= self.runtime_seconds <= 3600):
            raise BoundaryError("invalid or unbounded execution envelope")

    @property
    def identity(self):
        return fingerprint(self.__dict__)


@dataclass(frozen=True)
class StopObservation:
    """Trusted backend observation, never an agent JSON claim.

    A simulated observation is sufficient for fixture tests only. It cannot
    authorize a real agent, verification job or GitHub publication.
    """
    attempt_id: str
    generation: int
    descendants_stopped: bool
    simulated: bool = True

    def require(self, envelope):
        if (self.attempt_id != envelope.attempt_id or self.generation != envelope.generation
                or self.descendants_stopped is not True):
            raise BoundaryError("owned descendants were not confirmed stopped")


NATIVE_GATES = (
    "separate_execution_identity", "codex_credential_read_denial",
    "command_host_lan_tailnet_egress_denial", "model_command_network_separation",
    "rootless_nested_sandbox_compatibility", "owned_descendant_stop_and_recovery",
    "existing_entitlement_and_zero_spend", "trusted_publisher_enrollment",
)


def require_native_execution(effect='control', *, plan=None, envelope=None):
    # No JSON report, constructor flag, agent message or M1 principal string is
    # an enrollment authority. Only an installed, live root/TTY acceptance
    # session can admit finite scenarios; the production adapter stays shut.
    from .supervision import require_current
    require_current(effect,plan=plan,envelope=envelope)


class NativeCodexAdapter:
    def execute(self, *args, **kwargs):
        # The finite acceptance harness has its own enrolled worker path.
        # No supervised capability grants this production/scheduler adapter.
        raise BoundaryError('unattended native execution remains unavailable')
