"""Deterministic classification of repeated test executions (LLD section 6, step 6).

Pure and bounded: consumes controller-supplied observations and returns a frozen result. No filesystem, subprocess,
network or database access, and nothing is launched. Exit-status agreement alone cannot establish full test
determinism (the same status can hide different tests, output or timing); the result is classification data only,
not a VerificationReceipt, and carries no publication authorization.
"""
import re
from dataclasses import dataclass

PASSED = "passed"
TESTS_FAILED = "tests_failed"
NONDETERMINISTIC = "nondeterministic"
INCOMPLETE = "incomplete"
OUTCOMES = (INCOMPLETE, NONDETERMINISTIC, PASSED, TESTS_FAILED)

RSN_MISSING = "RUN-INC-MISSING"
RSN_DUPLICATE = "RUN-INC-DUPLICATE"
RSN_EXTRA = "RUN-INC-EXTRA"
RSN_MISMATCH = "RUN-INC-IDENTITY-MISMATCH"
RSN_UNFINISHED = "RUN-INC-UNFINISHED"
REASONS = (RSN_DUPLICATE, RSN_EXTRA, RSN_MISMATCH, RSN_MISSING, RSN_UNFINISHED)

KIND = "repeated-test-outcome"
MIN_REPETITIONS = 1
MAX_REPETITIONS = 10
MAX_OBSERVATIONS = 64  # bound on supplied observations, independent of the expected count
MIN_EXIT = -255
MAX_EXIT = 255
_IDENT = re.compile(r"[A-Za-z0-9._:/@+=-]{1,256}\Z")


class RunOutcomeError(ValueError):
    """Malformed input. Messages never contain supplied values."""


def _ident(value, name):
    if type(value) is not str or not _IDENT.match(value):
        raise RunOutcomeError(f"invalid {name}")
    return value


def _int(value, name, lo, hi):
    if type(value) is not int or not lo <= value <= hi:
        raise RunOutcomeError(f"invalid {name}")
    return value


@dataclass(frozen=True)
class RunSpec:
    """Explicit identities and repetition count the observations must be bound to."""
    candidate_id: str
    tree_hash: str
    profile_id: str
    command_id: str
    expected_repetitions: int

    def __post_init__(self):
        for n in ("candidate_id", "tree_hash", "profile_id", "command_id"):
            _ident(getattr(self, n), n)
        _int(self.expected_repetitions, "expected_repetitions", MIN_REPETITIONS, MAX_REPETITIONS)

    def identity(self):
        return (self.candidate_id, self.tree_hash, self.profile_id, self.command_id)


@dataclass(frozen=True)
class RunObservation:
    """One execution. ``exit_status`` is None exactly when the execution did not finish."""
    candidate_id: str
    tree_hash: str
    profile_id: str
    command_id: str
    index: int
    finished: bool
    exit_status: "int | None" = None

    def __post_init__(self):
        for n in ("candidate_id", "tree_hash", "profile_id", "command_id"):
            _ident(getattr(self, n), n)
        _int(self.index, "index", 0, MAX_OBSERVATIONS * 1000)
        if type(self.finished) is not bool:
            raise RunOutcomeError("invalid finished")
        if self.finished:
            _int(self.exit_status, "exit_status", MIN_EXIT, MAX_EXIT)
        elif self.exit_status is not None:
            raise RunOutcomeError("invalid exit_status")

    def identity(self):
        return (self.candidate_id, self.tree_hash, self.profile_id, self.command_id)


@dataclass(frozen=True)
class RunOutcome:
    """Classification result. ``exit_statuses`` is ordered by repetition index; no raw output is carried."""
    outcome: str
    expected_repetitions: int
    observed: int
    exit_statuses: tuple
    reasons: tuple
    candidate_id: str
    tree_hash: str
    profile_id: str
    command_id: str
    kind: str = KIND

    def __post_init__(self):
        if self.outcome not in OUTCOMES or self.kind != KIND:
            raise RunOutcomeError("invalid outcome")
        _int(self.expected_repetitions, "expected_repetitions", MIN_REPETITIONS, MAX_REPETITIONS)
        _int(self.observed, "observed", 0, MAX_OBSERVATIONS)
        if type(self.exit_statuses) is not tuple or len(self.exit_statuses) > MAX_REPETITIONS:
            raise RunOutcomeError("invalid exit_statuses")
        for s in self.exit_statuses:
            _int(s, "exit_status", MIN_EXIT, MAX_EXIT)
        if type(self.reasons) is not tuple or any(r not in REASONS for r in self.reasons) \
                or list(self.reasons) != sorted(set(self.reasons)):
            raise RunOutcomeError("invalid reasons")
        for n in ("candidate_id", "tree_hash", "profile_id", "command_id"):
            _ident(getattr(self, n), n)
        if (self.outcome == INCOMPLETE) != bool(self.reasons):
            raise RunOutcomeError("inconsistent outcome")
        if self.outcome != INCOMPLETE:
            statuses = set(self.exit_statuses)
            ok = len(self.exit_statuses) == self.expected_repetitions == self.observed and {
                PASSED: statuses == {0},
                TESTS_FAILED: len(statuses) == 1 and 0 not in statuses,
                NONDETERMINISTIC: len(statuses) > 1,
            }[self.outcome]
            if not ok:
                raise RunOutcomeError("inconsistent outcome")


def classify(spec, observations):
    """Classify repeated executions. Malformed types raise; unusable evidence yields ``incomplete``."""
    if type(spec) is not RunSpec:
        raise RunOutcomeError("invalid spec")
    if type(observations) not in (list, tuple, set, frozenset):
        raise RunOutcomeError("invalid observations")
    if len(observations) > MAX_OBSERVATIONS:
        raise RunOutcomeError("too many observations")
    for o in observations:
        if type(o) is not RunObservation:
            raise RunOutcomeError("invalid observation")
    # Re-validate: frozen dataclasses can still be built with object.__new__ or replaced fields.
    RunSpec(**{k: getattr(spec, k) for k in spec.__dataclass_fields__})
    for o in observations:
        RunObservation(**{k: getattr(o, k) for k in o.__dataclass_fields__})

    n = spec.expected_repetitions
    reasons = set()
    groups = {}
    for o in observations:
        if o.identity() != spec.identity():
            reasons.add(RSN_MISMATCH)
        elif o.index >= n:
            reasons.add(RSN_EXTRA)
        else:
            groups.setdefault(o.index, []).append(o)
    if any(i not in groups for i in range(n)):
        reasons.add(RSN_MISSING)
    if any(not o.finished for g in groups.values() for o in g):
        reasons.add(RSN_UNFINISHED)
    # Indices with several observations are ambiguous: reported as duplicates, never contribute a status,
    # so the result does not depend on the order observations were supplied in.
    if any(len(g) > 1 for g in groups.values()):
        reasons.add(RSN_DUPLICATE)
    statuses = tuple(groups[i][0].exit_status for i in range(n)
                     if i in groups and len(groups[i]) == 1 and groups[i][0].finished)
    if reasons:
        outcome = INCOMPLETE
    elif set(statuses) == {0}:
        outcome = PASSED
    elif len(set(statuses)) == 1:
        outcome = TESTS_FAILED
    else:
        outcome = NONDETERMINISTIC
    return RunOutcome(outcome, n, len(observations), statuses,
                      tuple(sorted(reasons)), *spec.identity())
