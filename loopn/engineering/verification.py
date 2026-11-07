"""Independent verification contracts; recorded results cannot authorize live publication."""
from dataclasses import dataclass
from pathlib import Path

from loopn.store import fingerprint
from .contracts import BoundaryError
from .workspace import Candidate, FrozenTree, capture, protected_path


@dataclass(frozen=True)
class VerificationProfile:
    commands: tuple[tuple[str, ...], ...]
    image_digest: str
    runtime_seconds: int = 120
    # Revised-flow bindings; the defaults keep the legacy profile identity byte-for-byte.
    repetitions: int = 1
    test_config_digest: str | None = None

    def __post_init__(self):
        from .contracts import digest
        if type(self.repetitions) is not int or not 1 <= self.repetitions <= 10:
            raise BoundaryError("bounded controller-owned verification profile required")
        if self.test_config_digest is not None:
            digest(self.test_config_digest)
        if not isinstance(self.image_digest, str) or not self.image_digest.startswith("sha256:"):
            raise BoundaryError("immutable verification image required")
        digest(self.image_digest[7:])
        if (not isinstance(self.commands, tuple) or not 1 <= len(self.commands) <= 20
                or len(self.commands) * self.repetitions > 20
                or any(not isinstance(c, tuple) or not c or len(c) > 32
                       or any(not isinstance(a, str) or not a or len(a) > 512 or "\0" in a for a in c) for c in self.commands)
                or type(self.runtime_seconds) is not int or not 1 <= self.runtime_seconds <= 3600):
            raise BoundaryError("bounded controller-owned verification profile required")

    @property
    def schedule(self):
        """The one trusted execution order: each command repeated ``repetitions`` times consecutively."""
        return tuple(c for c in self.commands for _ in range(self.repetitions))

    @property
    def document(self):
        document = dict(self.__dict__)
        if document["repetitions"] == 1:
            del document["repetitions"]
        if document["test_config_digest"] is None:
            del document["test_config_digest"]
        return document

    @property
    def identity(self):
        return fingerprint(self.document)


def verification_source(candidate, profile):
    """Run bound acceptance commands against candidate code and immutable baseline checks.

    Candidate test edits remain in the published tree and available to advisory review. They are
    excluded from this acceptance subject, including newly added tests; baseline test/build/security
    files are restored byte-for-byte. Unbound legacy verification keeps its original source.
    """
    if profile.test_config_digest is None:
        return candidate.frozen
    from .profile import baseline_test_digest
    if (candidate.baseline.policy != candidate.frozen.policy
            or baseline_test_digest(candidate.baseline) != profile.test_config_digest):
        raise BoundaryError("verification requires the bound immutable baseline checks")
    files = tuple(f for f in candidate.frozen.files if not protected_path(f.path))
    checks = tuple(f for f in candidate.baseline.files if protected_path(f.path))
    source = FrozenTree(tuple(sorted(files + checks, key=lambda f: f.path)), candidate.frozen.policy)
    if baseline_test_digest(source) != profile.test_config_digest:
        raise BoundaryError("verification source changed the immutable baseline checks")
    return source


@dataclass(frozen=True)
class VerificationReceipt:
    candidate_digest: str
    tree_sha: str
    profile_digest: str
    exit_codes: tuple[int, ...]
    simulated: bool
    verification_tree: str | None = None

    @property
    def document(self):
        document = dict(self.__dict__)
        if self.verification_tree is None:
            del document["verification_tree"]
        return document

    @property
    def identity(self):
        return fingerprint(self.document)

    def require(self, candidate, profile):
        source = verification_source(candidate, profile)
        expected = source.tree_sha if profile.test_config_digest is not None else None
        if (self.candidate_digest != candidate.identity or self.tree_sha != candidate.frozen.tree_sha
                or self.profile_digest != profile.identity or not isinstance(self.exit_codes, tuple)
                or self.verification_tree != expected
                or len(self.exit_codes) != len(profile.schedule)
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
        source = verification_source(candidate, profile)
        source.export(destination)
        observed = capture(destination, source.policy)
        if observed.tree_sha != source.tree_sha:
            raise BoundaryError("verification export differs from the immutable acceptance source")
        receipt = VerificationReceipt(candidate.identity, candidate.frozen.tree_sha, profile.identity,
                                      self.exit_codes, True,
                                      observed.tree_sha if profile.test_config_digest is not None else None)
        receipt.require(candidate, profile)
        return receipt
