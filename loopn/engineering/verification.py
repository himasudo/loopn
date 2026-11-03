"""Independent verification contracts; recorded results cannot authorize live publication."""
from dataclasses import dataclass
from pathlib import Path

from loopn.store import fingerprint
from .contracts import BoundaryError
from .workspace import Candidate, capture


@dataclass(frozen=True)
class VerificationProfile:
    commands: tuple[tuple[str, ...], ...]
    image_digest: str
    runtime_seconds: int = 120

    def __post_init__(self):
        from .contracts import digest
        if not isinstance(self.image_digest, str) or not self.image_digest.startswith("sha256:"):
            raise BoundaryError("immutable verification image required")
        digest(self.image_digest[7:])
        if (not isinstance(self.commands, tuple) or not 1 <= len(self.commands) <= 20
                or any(not isinstance(c, tuple) or not c or len(c) > 32
                       or any(not isinstance(a, str) or not a or len(a) > 512 or "\0" in a for a in c) for c in self.commands)
                or type(self.runtime_seconds) is not int or not 1 <= self.runtime_seconds <= 3600):
            raise BoundaryError("bounded controller-owned verification profile required")

    @property
    def identity(self):
        return fingerprint(self.__dict__)


@dataclass(frozen=True)
class VerificationReceipt:
    candidate_digest: str
    tree_sha: str
    profile_digest: str
    exit_codes: tuple[int, ...]
    simulated: bool

    @property
    def identity(self):
        return fingerprint(self.__dict__)

    def require(self, candidate, profile):
        if (self.candidate_digest != candidate.identity or self.tree_sha != candidate.frozen.tree_sha
                or self.profile_digest != profile.identity or not isinstance(self.exit_codes, tuple)
                or len(self.exit_codes) != len(profile.commands)
                or any(type(code) is not int or code != 0 for code in self.exit_codes)
                or type(self.simulated) is not bool or self.simulated != candidate.simulated):
            raise BoundaryError("verification is incomplete, failed or bound to a different source/profile")


class RecordedVerification:
    """Offline fixture backend. It never executes a command from the profile."""
    def __init__(self, exit_codes):
        self.exit_codes = tuple(exit_codes)

    def verify(self, candidate: Candidate, profile: VerificationProfile, destination: Path):
        if candidate.simulated is not True:
            raise BoundaryError("recorded verification cannot verify native work")
        candidate.frozen.export(destination)
        observed = capture(destination, candidate.frozen.policy)
        if observed.tree_sha != candidate.frozen.tree_sha:
            raise BoundaryError("verification export differs from the frozen Git tree")
        receipt = VerificationReceipt(candidate.identity, observed.tree_sha, profile.identity,
                                      self.exit_codes, True)
        receipt.require(candidate, profile)
        return receipt
