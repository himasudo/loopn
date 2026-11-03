"""Fail-closed composition of verification evidence into a decision (LLD section 6, step 8, decision part).

Pure and bounded: composes already-computed ``RunOutcome`` values (one per required command), an
``AdvisoryDecision`` and explicit hard-gate results into an immutable ``VerdictDecision``. No filesystem, database,
subprocess or network access; nothing is launched and no review is invented. A decision is not a
``VerificationReceipt`` and carries no publication authorization.
"""
import re
from dataclasses import dataclass

from loopn.verify import advisory_policy as pol
from loopn.verify import run_tests as rt

# Fixed hard-gate vocabulary (LLD section 6 step 5). Every gate is required.
GATE_SCOPE = "scope"
GATE_PROTECTED = "protected-paths"
GATE_SPECIAL_FILES = "special-files"
GATE_MODES = "mode-changes"
GATE_SECRETS = "secret-scan"
GATE_BINDING = "evidence-binding"
GATES = (GATE_BINDING, GATE_MODES, GATE_PROTECTED, GATE_SCOPE, GATE_SECRETS, GATE_SPECIAL_FILES)

GATE_PASSED = "passed"
GATE_FAILED = "failed"
GATE_INCOMPLETE = "incomplete"
GATE_STATUSES = (GATE_FAILED, GATE_INCOMPLETE, GATE_PASSED)

VERDICT_PASS = "pass"
VERDICT_BLOCKED = "blocked"
VERDICT_INCOMPLETE = "incomplete"
VERDICT_PENDING_REVIEW = "pending-review"
VERDICTS = (VERDICT_BLOCKED, VERDICT_INCOMPLETE, VERDICT_PASS, VERDICT_PENDING_REVIEW)

# Reason codes. Gate codes are suffixed with a name from the fixed GATES vocabulary only.
R_GATE_FAILED = "VER-GATE-FAILED:"
R_GATE_INCOMPLETE = "VER-GATE-INCOMPLETE:"
R_GATE_MISSING = "VER-GATE-MISSING:"
R_GATE_DUPLICATE = "VER-GATE-DUPLICATE:"
R_TESTS_FAILED = "VER-TESTS-FAILED"
R_NONDETERMINISTIC = "VER-TESTS-NONDETERMINISTIC"
R_TESTS_INCOMPLETE = "VER-TESTS-INCOMPLETE"
R_CMD_MISSING = "VER-CMD-MISSING"
R_CMD_DUPLICATE = "VER-CMD-DUPLICATE"
R_CMD_UNEXPECTED = "VER-CMD-UNEXPECTED"
R_CMD_MISMATCH = "VER-CMD-IDENTITY-MISMATCH"
R_ADV_BLOCKED = "VER-ADVISORY-BLOCKED"
R_ADV_INCOMPLETE = "VER-ADVISORY-INCOMPLETE"
R_ADV_REVIEW = "VER-ADVISORY-REVIEW-REQUIRED"
R_ADV_MISMATCH = "VER-ADVISORY-POLICY-MISMATCH"
R_IDENTITY = "VER-IDENTITY-MISMATCH"
_STATIC_REASONS = (R_TESTS_FAILED, R_NONDETERMINISTIC, R_TESTS_INCOMPLETE, R_CMD_MISSING, R_CMD_DUPLICATE,
                   R_CMD_UNEXPECTED, R_CMD_MISMATCH, R_ADV_BLOCKED, R_ADV_INCOMPLETE, R_ADV_REVIEW,
                   R_ADV_MISMATCH, R_IDENTITY)
REASONS = tuple(sorted(
    set(_STATIC_REASONS) | {p + g for p in (R_GATE_FAILED, R_GATE_INCOMPLETE, R_GATE_MISSING, R_GATE_DUPLICATE)
                            for g in GATES}))
_REASON_SET = frozenset(REASONS)

KIND = "verification-verdict-decision"
MIN_COMMANDS = 1
MAX_COMMANDS = 32
MAX_OUTCOMES = 64  # supplied outcomes, independent of the number of required commands
MAX_GATE_RESULTS = 64
_IDENT = re.compile(r"[A-Za-z0-9._:/@+=-]{1,256}\Z")
_COLLECTIONS = (list, tuple, set, frozenset)


class VerdictError(ValueError):
    """Malformed input. Messages never contain supplied values."""


def _ident(value, name):
    if type(value) is not str or not _IDENT.match(value):
        raise VerdictError(f"invalid {name}")
    return value


def _fields(obj):
    try:
        return {k: getattr(obj, k) for k in obj.__dataclass_fields__}
    except AttributeError:  # structurally incomplete instance (e.g. a field deleted after construction)
        raise VerdictError("invalid evidence") from None


@dataclass(frozen=True)
class GateResult:
    """Explicit result of one hard gate. Carries no reasons, paths or source text."""
    gate: str
    status: str

    def __post_init__(self):
        if type(self.gate) is not str or self.gate not in GATES:
            raise VerdictError("invalid gate")
        if type(self.status) is not str or self.status not in GATE_STATUSES:
            raise VerdictError("invalid gate status")


@dataclass(frozen=True)
class VerdictSpec:
    """Expected identities, complete required command set, advisory policy and repetition count."""
    candidate_id: str
    tree_hash: str
    profile_id: str
    policy_id: str
    required_commands: tuple
    expected_repetitions: int
    advisory_policy: pol.AdvisoryPolicy

    def __post_init__(self):
        for n in ("candidate_id", "tree_hash", "profile_id", "policy_id"):
            _ident(getattr(self, n), n)
        c = self.required_commands
        if type(c) is not tuple or not MIN_COMMANDS <= len(c) <= MAX_COMMANDS:
            raise VerdictError("invalid required_commands")
        for x in c:
            _ident(x, "required_commands")
        if len(set(c)) != len(c) or list(c) != sorted(c):
            raise VerdictError("invalid required_commands")
        try:
            rt.RunSpec(self.candidate_id, self.tree_hash, self.profile_id, c[0], self.expected_repetitions)
        except rt.RunOutcomeError:
            raise VerdictError("invalid expected_repetitions") from None
        if type(self.advisory_policy) is not pol.AdvisoryPolicy:
            raise VerdictError("invalid advisory_policy")
        try:
            pol.AdvisoryPolicy(**_fields(self.advisory_policy))
        except pol.PolicyError:
            raise VerdictError("invalid advisory_policy") from None


@dataclass(frozen=True)
class VerdictInput:
    """Evidence bound to a claimed candidate/tree/profile/policy; checked against the ``VerdictSpec``."""
    candidate_id: str
    tree_hash: str
    profile_id: str
    policy_id: str
    outcomes: tuple
    advisory: pol.AdvisoryDecision
    gates: tuple

    def __post_init__(self):
        for n in ("candidate_id", "tree_hash", "profile_id", "policy_id"):
            _ident(getattr(self, n), n)
        for n, limit in (("outcomes", MAX_OUTCOMES), ("gates", MAX_GATE_RESULTS)):
            c = getattr(self, n)
            if type(c) not in _COLLECTIONS or len(c) > limit:
                raise VerdictError(f"invalid {n}")
        for n in ("outcomes", "gates"):  # snapshot so later mutation of the caller's collection has no effect
            object.__setattr__(self, n, tuple(getattr(self, n)))
        if any(type(o) is not rt.RunOutcome for o in self.outcomes):
            raise VerdictError("invalid outcomes")
        if any(type(g) is not GateResult for g in self.gates):
            raise VerdictError("invalid gates")
        if type(self.advisory) is not pol.AdvisoryDecision:
            raise VerdictError("invalid advisory")


@dataclass(frozen=True)
class VerdictDecision:
    """Composed decision. ``kind`` marks it as a decision, not a receipt; there is no authorization field."""
    verdict: str
    reasons: tuple
    candidate_id: str
    tree_hash: str
    profile_id: str
    policy_id: str
    kind: str = KIND

    def __post_init__(self):
        if self.kind != KIND or type(self.verdict) is not str or self.verdict not in VERDICTS:
            raise VerdictError("invalid verdict")
        for n in ("candidate_id", "tree_hash", "profile_id", "policy_id"):
            _ident(getattr(self, n), n)
        r = self.reasons
        if type(r) is not tuple or any(type(x) is not str or x not in _REASON_SET for x in r) \
                or list(r) != sorted(set(r)):
            raise VerdictError("invalid reasons")
        if (self.verdict == VERDICT_PASS) != (not r):
            raise VerdictError("inconsistent verdict")

    @property
    def passed(self):
        return self.verdict == VERDICT_PASS


def _revalidate(obj):
    """Rebuild a supplied object so post-init checks run again; any failure is a bounded VerdictError."""
    try:
        if type(obj) is rt.RunOutcome:
            rt.RunOutcome(**_fields(obj))
        elif type(obj) is pol.AdvisoryDecision:
            pol.AdvisoryDecision(**_fields(obj))
    except VerdictError:
        raise
    except Exception:  # upstream validators may raise built-in errors on malformed nested fields
        raise VerdictError("invalid evidence") from None


def decide(spec, evidence):
    """Compose ``evidence`` against ``spec``. Pure, deterministic and independent of collection ordering."""
    if type(spec) is not VerdictSpec:
        raise VerdictError("invalid spec")
    if type(evidence) is not VerdictInput:
        raise VerdictError("invalid evidence")
    spec = VerdictSpec(**_fields(spec))
    evidence = VerdictInput(**_fields(evidence))
    for o in evidence.outcomes:
        _revalidate(o)
    for g in evidence.gates:
        try:
            GateResult(**_fields(g))
        except VerdictError:
            raise
        except Exception:
            raise VerdictError("invalid evidence") from None
    _revalidate(evidence.advisory)

    blocking, incomplete, pending = set(), set(), set()

    if (evidence.candidate_id, evidence.tree_hash, evidence.profile_id, evidence.policy_id) != \
            (spec.candidate_id, spec.tree_hash, spec.profile_id, spec.policy_id):
        incomplete.add(R_IDENTITY)

    # Hard gates: exactly one result per required gate.
    by_gate = {}
    for g in evidence.gates:
        by_gate.setdefault(g.gate, []).append(g.status)
    for gate in GATES:
        st = by_gate.get(gate, [])
        if not st:
            incomplete.add(R_GATE_MISSING + gate)
        elif len(st) > 1:
            incomplete.add(R_GATE_DUPLICATE + gate)
            if GATE_FAILED in st:
                blocking.add(R_GATE_FAILED + gate)
        elif st[0] == GATE_FAILED:
            blocking.add(R_GATE_FAILED + gate)
        elif st[0] == GATE_INCOMPLETE:
            incomplete.add(R_GATE_INCOMPLETE + gate)

    # Tests: exactly one outcome per required command, bound to the expected identities.
    required = set(spec.required_commands)
    by_cmd = {}
    for o in evidence.outcomes:
        by_cmd.setdefault(o.command_id, []).append(o)
    if set(by_cmd) - required:
        incomplete.add(R_CMD_UNEXPECTED)
    for cmd in required:
        group = by_cmd.get(cmd, [])
        if not group:
            incomplete.add(R_CMD_MISSING)
            continue
        if len(group) > 1:
            incomplete.add(R_CMD_DUPLICATE)
        for o in group:
            if (o.candidate_id, o.tree_hash, o.profile_id) != (spec.candidate_id, spec.tree_hash, spec.profile_id) \
                    or o.expected_repetitions != spec.expected_repetitions:
                incomplete.add(R_CMD_MISMATCH)
            elif o.outcome == rt.TESTS_FAILED:
                blocking.add(R_TESTS_FAILED)
            elif o.outcome == rt.NONDETERMINISTIC:
                blocking.add(R_NONDETERMINISTIC)
            elif o.outcome == rt.INCOMPLETE:
                incomplete.add(R_TESTS_INCOMPLETE)

    # Advisory decision: must have been made under the expected policy.
    a = evidence.advisory
    if (a.action, a.repair_threshold) != (spec.advisory_policy.action, spec.advisory_policy.repair_threshold):
        incomplete.add(R_ADV_MISMATCH)
    elif a.outcome == pol.OUTCOME_BLOCKED:
        blocking.add(R_ADV_BLOCKED)
    elif a.outcome == pol.OUTCOME_INCOMPLETE:
        incomplete.add(R_ADV_INCOMPLETE)
    elif a.outcome == pol.OUTCOME_REVIEW_REQUIRED:
        pending.add(R_ADV_REVIEW)

    if blocking:
        verdict = VERDICT_BLOCKED
    elif incomplete:
        verdict = VERDICT_INCOMPLETE
    elif pending:
        verdict = VERDICT_PENDING_REVIEW
    else:
        verdict = VERDICT_PASS
    reasons = tuple(sorted(blocking | incomplete | pending))
    return VerdictDecision(verdict, reasons, spec.candidate_id, spec.tree_hash, spec.profile_id, spec.policy_id)
