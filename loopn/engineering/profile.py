"""Trusted reusable repository policy, outside candidate source."""
from dataclasses import dataclass
import re

from loopn.store import fingerprint
from .ci import CIPolicy
from .contracts import BoundaryError, opaque_id
from .verification import VerificationProfile
from .workspace import PathPolicy


def ref_name(value):
    if (not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,180}", value)
            or any(part in ("", ".", "..") or part.endswith((".lock", ".")) or part.startswith(".") for part in value.split("/"))
            or ".." in value):
        raise BoundaryError("unsafe or unsupported branch reference")
    return value


@dataclass(frozen=True)
class RepositoryProfile:
    repository_id: int
    full_name: str
    base_ref: str
    paths: PathPolicy
    verification: VerificationProfile
    ci: CIPolicy

    def __post_init__(self):
        if (type(self.repository_id) is not int or self.repository_id <= 0
                or not isinstance(self.full_name, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}/[A-Za-z0-9_.-]{1,100}", self.full_name)
                or self.full_name.split("/")[1] in (".", "..")
                or not isinstance(self.paths, PathPolicy) or not isinstance(self.verification, VerificationProfile)
                or not isinstance(self.ci, CIPolicy)):
            raise BoundaryError("invalid trusted repository profile")
        ref_name(self.base_ref)

    @property
    def document(self):
        return {"schema": "loopn.repository-policy.v1", "repository_id": self.repository_id,
                "full_name": self.full_name, "base_ref": self.base_ref,
                "paths": self.paths.__dict__, "verification": self.verification.__dict__,
                "ci": {"required": [x.__dict__ for x in self.ci.required], "max_age_seconds": self.ci.max_age_seconds},
                "additional_spend": 0, "agent_network": "isolated", "verification_network": "none",
                "automatic_merge": False}

    @property
    def identity(self):
        return fingerprint(self.document)

    def branch(self, task_id):
        # Task revision lineage survives code-repair attempts. Titles, attempt
        # IDs, display names and search indexes do not determine publication.
        return ref_name("loopn/task-" + opaque_id(task_id))
