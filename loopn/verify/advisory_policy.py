"""Pure advisory policy decisions (LLD section 6.2).

Maps an ``AdvisoryResult`` and the project's ``advisory_action`` / ``repair_threshold`` to an immutable
``AdvisoryDecision``. A decision is a policy statement, not verification evidence: it launches no review, authorizes
no publication, starts no repair and has no way to relax a hard verification gate. No filesystem, database,
subprocess or network access.
"""
from dataclasses import dataclass

from loopn.config import ADVISORY_ACTIONS, ProjectConfig
from loopn.verify import advisory as adv

ACTION_ANNOTATE, ACTION_REVIEW, ACTION_BLOCK = ADVISORY_ACTIONS
THRESHOLD_MIN = 1  # same bounds as the validated project configuration
THRESHOLD_MAX = 100

OUTCOME_CLEAN = "clean"  # complete analysis, no findings
OUTCOME_ANNOTATE = "annotate"  # findings recorded only
OUTCOME_REVIEW_REQUIRED = "review-required"  # an independent review is required (not launched here)
OUTCOME_BLOCKED = "policy-blocked"  # advisory findings treated as hard by policy
OUTCOME_INCOMPLETE = "incomplete"  # analysis did not finish; never clean, under every action
OUTCOMES = (OUTCOME_CLEAN, OUTCOME_ANNOTATE, OUTCOME_REVIEW_REQUIRED, OUTCOME_BLOCKED, OUTCOME_INCOMPLETE)

KIND = "advisory-policy-decision"
_FINDING_CODES = frozenset(adv.FINDING_CODES)
_INCOMPLETE_CODES = frozenset(v for k, v in vars(adv).items() if k.startswith("INC_") and isinstance(v, str))
_OUTCOME_BY_ACTION = {ACTION_ANNOTATE: OUTCOME_ANNOTATE, ACTION_REVIEW: OUTCOME_REVIEW_REQUIRED,
                      ACTION_BLOCK: OUTCOME_BLOCKED}
MAX_ITEMS = 10_000  # hard bound on findings / incomplete entries accepted
_MAX_PATH = 512


class PolicyError(ValueError):
    """Malformed policy, result or decision."""


def _check_action(action):
    if type(action) is not str or action not in ADVISORY_ACTIONS:
        raise PolicyError("advisory_action must be one of %s" % (ADVISORY_ACTIONS,))


def _check_threshold(value):
    if type(value) is not int or not THRESHOLD_MIN <= value <= THRESHOLD_MAX:
        raise PolicyError("repair_threshold must be an int in %d..%d" % (THRESHOLD_MIN, THRESHOLD_MAX))


def _check_path(path, allow_empty):
    if type(path) is not str or len(path) > _MAX_PATH or "\0" in path or (not path and not allow_empty):
        raise PolicyError("invalid path")
    if path and (path.startswith("/") or "\\" in path
                 or any(part in ("", ".", "..") for part in path.split("/"))):
        raise PolicyError("invalid path")


def _check_findings(findings):
    if type(findings) is not tuple or len(findings) > MAX_ITEMS:
        raise PolicyError("findings must be a bounded tuple")
    for f in findings:
        if type(f) is not adv.Finding or type(f.line) is not int or f.line < 0 or f.code not in _FINDING_CODES:
            raise PolicyError("malformed finding")
        _check_path(f.path, False)


def _check_incomplete(incomplete):
    if type(incomplete) is not tuple or len(incomplete) > MAX_ITEMS:
        raise PolicyError("incomplete must be a bounded tuple")
    for i in incomplete:
        if type(i) is not adv.Incomplete or i.code not in _INCOMPLETE_CODES:
            raise PolicyError("malformed incomplete reason")
        _check_path(i.path, True)


def _check_consistent(complete, incomplete):
    if type(complete) is not bool or complete != (not incomplete):
        raise PolicyError("complete flag inconsistent with incomplete reasons")


def _validate_result(result):
    if type(result) is not adv.AdvisoryResult:
        raise PolicyError("result must be an AdvisoryResult")
    if result.advisory_only is not True:
        raise PolicyError("result must be advisory_only")
    _check_findings(result.findings)
    _check_incomplete(result.incomplete)
    _check_consistent(result.complete, result.incomplete)


@dataclass(frozen=True)
class AdvisoryPolicy:
    action: str = ACTION_ANNOTATE
    repair_threshold: int = 3

    def __post_init__(self):
        _check_action(self.action)
        _check_threshold(self.repair_threshold)


def policy_from_project(project):
    """Convert a validated ``ProjectConfig`` to an ``AdvisoryPolicy``."""
    if type(project) is not ProjectConfig:
        raise PolicyError("project must be a ProjectConfig")
    return AdvisoryPolicy(project.advisory_action, project.repair_threshold)


def _outcome(action, complete, findings):
    if not complete:
        return OUTCOME_INCOMPLETE
    return _OUTCOME_BY_ACTION[action] if findings else OUTCOME_CLEAN


@dataclass(frozen=True)
class AdvisoryDecision:
    """Policy decision. ``kind`` marks it as policy, not verification evidence; there is no publication field."""
    outcome: str
    action: str
    repair_threshold: int
    complete: bool
    findings: tuple
    incomplete: tuple
    repair_candidate: bool
    kind: str = KIND

    def __post_init__(self):
        _check_action(self.action)
        _check_threshold(self.repair_threshold)
        _check_findings(self.findings)
        _check_incomplete(self.incomplete)
        _check_consistent(self.complete, self.incomplete)
        if (self.kind != KIND or self.outcome != _outcome(self.action, self.complete, self.findings)
                or type(self.repair_candidate) is not bool
                or self.repair_candidate != (len(self.findings) > self.repair_threshold)):
            raise PolicyError("inconsistent decision")

    @property
    def clean(self):
        return self.outcome == OUTCOME_CLEAN

    @property
    def finding_count(self):
        return len(self.findings)


def decide(result, policy):
    """Return the ``AdvisoryDecision`` for ``result`` under ``policy``. Pure and deterministic."""
    if type(policy) is not AdvisoryPolicy:
        raise PolicyError("policy must be an AdvisoryPolicy")
    _check_action(policy.action)  # re-validate: a frozen instance can still be altered via object.__setattr__
    _check_threshold(policy.repair_threshold)
    _validate_result(result)
    return AdvisoryDecision(_outcome(policy.action, result.complete, result.findings), policy.action,
                            policy.repair_threshold, result.complete, result.findings, result.incomplete,
                            len(result.findings) > policy.repair_threshold)


def decide_for_project(result, project):
    return decide(result, policy_from_project(project))
