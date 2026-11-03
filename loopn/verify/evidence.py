"""Pure, bounded verdict evidence records (LLD section 6.5).

A ``VerdictRecord`` is the compact durable form of a ``VerdictDecision``: exact bindings (attempt, generation,
candidate, base SHA, tree, command-set hash, repetitions, profile, policy, simulated provenance), the verdict, bounded
reason codes and a digest of the validated evidence. The verdict is always recomputed by ``verdict.decide`` from
evidence (never taken from a supplied pass flag) and, on read, re-derived from the stored reason codes. No raw source,
paths, findings text, credentials or transcripts are carried. A record is data only and grants no authority.
"""
import re
from dataclasses import dataclass

from loopn.domain import fingerprint
from loopn.verify import verdict as vd

_IDENT = re.compile(r"[A-Za-z0-9._:/@+=-]{1,256}\Z")
_SHA1 = re.compile(r"[0-9a-f]{40}\Z")
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
MAX_REASONS = len(vd.REASONS)

_BLOCKING = frozenset({vd.R_TESTS_FAILED, vd.R_NONDETERMINISTIC, vd.R_ADV_BLOCKED}
                      | {vd.R_GATE_FAILED + g for g in vd.GATES})


class EvidenceError(ValueError):
    """Malformed record or evidence. Messages never contain supplied values."""


def _match(pattern, value, name):
    if type(value) is not str or not pattern.match(value):
        raise EvidenceError(f"invalid {name}")
    return value


def verdict_from_reasons(reasons):
    """Re-derive the verdict from reason codes (same precedence as ``verdict.decide``)."""
    if any(r in _BLOCKING for r in reasons):
        return vd.VERDICT_BLOCKED
    if any(r != vd.R_ADV_REVIEW for r in reasons):
        return vd.VERDICT_INCOMPLETE
    return vd.VERDICT_PENDING_REVIEW if reasons else vd.VERDICT_PASS


def command_hash(commands):
    """Digest of the exact, sorted required command-id set."""
    if type(commands) is not tuple or not vd.MIN_COMMANDS <= len(commands) <= vd.MAX_COMMANDS:
        raise EvidenceError("invalid commands")
    for c in commands:
        _match(_IDENT, c, "commands")
    return fingerprint(["commands", sorted(commands)])


def advisory_hash(policy):
    """Digest of the complete advisory policy that shaped the decision."""
    return fingerprint(["advisory", policy.action, policy.repair_threshold])


@dataclass(frozen=True)
class VerdictRecord:
    attempt_id: str
    generation: int
    candidate_id: str
    base_sha: str
    tree_hash: str
    command_hash: str
    repetitions: int
    profile_id: str
    policy_id: str
    advisory_hash: str
    simulated: bool
    verdict: str
    reasons: tuple
    evidence_hash: str

    def __post_init__(self):
        for n in ("attempt_id", "candidate_id", "tree_hash", "profile_id", "policy_id"):
            _match(_IDENT, getattr(self, n), n)
        _match(_SHA1, self.base_sha, "base_sha")
        _match(_SHA256, self.command_hash, "command_hash")
        _match(_SHA256, self.advisory_hash, "advisory_hash")
        _match(_SHA256, self.evidence_hash, "evidence_hash")
        if type(self.generation) is not int or not 0 <= self.generation < 2 ** 62:
            raise EvidenceError("invalid generation")
        if type(self.repetitions) is not int or not 1 <= self.repetitions <= 10:
            raise EvidenceError("invalid repetitions")
        if type(self.simulated) is not bool:
            raise EvidenceError("invalid simulated")
        r = self.reasons
        if (type(r) is not tuple or len(r) > MAX_REASONS or any(type(x) is not str or x not in vd.REASONS for x in r)
                or list(r) != sorted(set(r))):
            raise EvidenceError("invalid reasons")
        if type(self.verdict) is not str or self.verdict not in vd.VERDICTS \
                or self.verdict != verdict_from_reasons(r):
            raise EvidenceError("inconsistent verdict")

    @property
    def passed(self):
        return self.verdict == vd.VERDICT_PASS


def evidence_digest(spec, evidence):
    """Digest of validated decision inputs only (statuses and counts; no paths, findings or output)."""
    a = evidence.advisory
    return fingerprint({
        "claimed": [evidence.candidate_id, evidence.tree_hash, evidence.profile_id, evidence.policy_id],
        "outcomes": sorted([o.command_id, o.outcome, o.expected_repetitions, o.observed, list(o.exit_statuses),
                            list(o.reasons), o.candidate_id, o.tree_hash, o.profile_id] for o in evidence.outcomes),
        "gates": sorted([g.gate, g.status] for g in evidence.gates),
        "advisory": [a.outcome, a.action, a.repair_threshold, a.complete, len(a.findings), len(a.incomplete)],
        "commands": list(spec.required_commands), "repetitions": spec.expected_repetitions})


def build_record(spec, evidence, *, attempt_id, generation, base_sha, simulated):
    """Recompute the decision from evidence and bind it. Raises ``EvidenceError`` on any malformed input."""
    try:
        decision = vd.decide(spec, evidence)
        digest = evidence_digest(spec, vd.VerdictInput(**vd._fields(evidence)))
    except EvidenceError:
        raise
    except Exception:
        raise EvidenceError("invalid evidence") from None
    return VerdictRecord(attempt_id, generation, decision.candidate_id, base_sha, decision.tree_hash,
                         command_hash(spec.required_commands), spec.expected_repetitions, decision.profile_id,
                         decision.policy_id, advisory_hash(spec.advisory_policy), simulated, decision.verdict, decision.reasons, digest)


def binding(spec, *, attempt_id, generation, base_sha, simulated):
    """The exact binding tuple a lookup must match (everything except verdict, reasons and evidence digest)."""
    return (attempt_id, generation, spec.candidate_id, base_sha, spec.tree_hash, command_hash(spec.required_commands),
            spec.expected_repetitions, spec.profile_id, spec.policy_id,
            advisory_hash(spec.advisory_policy), simulated)


def record_binding(record):
    return (record.attempt_id, record.generation, record.candidate_id, record.base_sha, record.tree_hash,
            record.command_hash, record.repetitions, record.profile_id, record.policy_id,
            record.advisory_hash, record.simulated)
