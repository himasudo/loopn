"""Exact-revision CI policy over normalized, trusted GitHub observations.

An agent report or an arbitrary webhook is not an observation authority. The
native collector must establish the reviewed workflow's checkout contract;
REST run.head_sha alone does not prove which source its commands tested.
"""
from dataclasses import dataclass
import math

from loopn.store import fingerprint
from loopn.engineering.contracts import BoundaryError, object_id


class CINotReady(BoundaryError):
    """Observation may be retried; it never authorizes another engineering job."""


@dataclass(frozen=True)
class RequiredJob:
    workflow_id: int
    workflow_path: str
    workflow_blob_sha: str
    app_id: int
    event: str
    name: str
    checkout: str = "head"

    def __post_init__(self):
        if (type(self.workflow_id) is not int or self.workflow_id <= 0
                or type(self.app_id) is not int or self.app_id <= 0
                or self.event not in ("push", "pull_request")
                or self.checkout not in ("head", "synthetic_merge")
                or not isinstance(self.name, str) or not self.name.strip() or len(self.name) > 120
                or not isinstance(self.workflow_path, str) or not self.workflow_path.startswith(".github/workflows/")
                or self.workflow_path.endswith("/") or ".." in self.workflow_path.split("/")):
            raise BoundaryError("invalid reviewed CI job policy")
        object_id(self.workflow_blob_sha)


@dataclass(frozen=True)
class RequiredCheck:
    """Simple mode gate: a check-run name on the exact head from one trusted app."""
    name: str
    app_id: int

    def __post_init__(self):
        if (type(self.app_id) is not int or self.app_id <= 0
                or not isinstance(self.name, str) or not self.name.strip() or len(self.name) > 120
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in self.name)):
            raise BoundaryError("invalid reviewed CI check policy")


MODES = ("simple", "strict")


@dataclass(frozen=True)
class CIPolicy:
    """`mode="simple"` (documented default for new policies, see `CIPolicy.simple`)
    requires `checks`; `mode="strict"` requires `required` workflow jobs. The
    positional legacy form `CIPolicy(required)` remains strict so existing
    strict policies and identities are unchanged."""
    required: tuple[RequiredJob, ...] = ()
    max_age_seconds: int = 120
    mode: str = "strict"
    checks: tuple[RequiredCheck, ...] = ()

    def __post_init__(self):
        if (self.mode not in MODES or not isinstance(self.required, tuple) or not isinstance(self.checks, tuple)
                or type(self.max_age_seconds) is not int or not 1 <= self.max_age_seconds <= 300):
            raise BoundaryError("complete nonempty bounded CI policy required")
        if self.mode == "strict":
            ok = (not self.checks and 1 <= len(self.required) <= 20
                  and all(isinstance(x, RequiredJob) for x in self.required)
                  and len({(x.workflow_id, x.event, x.name) for x in self.required}) == len(self.required))
        else:
            ok = (not self.required and 1 <= len(self.checks) <= 20
                  and all(isinstance(x, RequiredCheck) for x in self.checks)
                  and len({x.name for x in self.checks}) == len(self.checks))
        if not ok:
            raise BoundaryError("complete nonempty bounded CI policy required")

    @classmethod
    def simple(cls, checks, max_age_seconds=120):
        return cls(max_age_seconds=max_age_seconds, mode="simple", checks=tuple(checks))

    @property
    def document(self):
        if self.mode == "strict":  # byte-compatible with the pre-mode identity
            return {"required": [x.__dict__ for x in self.required], "max_age_seconds": self.max_age_seconds}
        return {"mode": "simple", "checks": [x.__dict__ for x in self.checks], "max_age_seconds": self.max_age_seconds}

    @property
    def identity(self):
        return fingerprint(self.document)


def _items(cls, raw, fields):
    if not isinstance(raw, list):
        raise BoundaryError("invalid CI policy document")
    out = []
    for item in raw:
        if not isinstance(item, dict) or not set(fields[0]) <= set(item) <= set(fields[1]):
            raise BoundaryError("invalid CI policy document")
        out.append(cls(**item))
    return tuple(out)


def decode_ci_policy(document):
    """Inverse of `CIPolicy.document`; fails closed on anything else.

    No `mode` key is the legacy strict form; `"mode": "simple"` is the explicit
    simple form. Mixed, unknown or unsupported shapes never fall back."""
    if not isinstance(document, dict):
        raise BoundaryError("invalid CI policy document")
    try:
        if "mode" in document:
            if document["mode"] != "simple" or set(document) != {"mode", "checks", "max_age_seconds"}:
                raise BoundaryError("invalid CI policy document")
            policy = CIPolicy.simple(_items(RequiredCheck, document["checks"], (("name", "app_id"),) * 2),
                                     document["max_age_seconds"])
        else:
            if set(document) != {"required", "max_age_seconds"}:
                raise BoundaryError("invalid CI policy document")
            job_fields = (("workflow_id", "workflow_path", "workflow_blob_sha", "app_id", "event", "name"),
                          ("workflow_id", "workflow_path", "workflow_blob_sha", "app_id", "event", "name", "checkout"))
            policy = CIPolicy(_items(RequiredJob, document["required"], job_fields), document["max_age_seconds"])
    except (TypeError, ValueError):
        raise BoundaryError("invalid CI policy document") from None
    # Exact round trip: rejects coercions such as bools or non-canonical values.
    if policy.document != document:
        raise BoundaryError("CI policy document changed on decode")
    return policy


@dataclass(frozen=True)
class PRRevision:
    repository_id: int
    pr_number: int
    head_sha: str
    base_sha: str

    def __post_init__(self):
        object_id(self.head_sha); object_id(self.base_sha)
        if type(self.repository_id) is not int or self.repository_id <= 0 or type(self.pr_number) is not int or self.pr_number <= 0:
            raise BoundaryError("invalid PR revision identity")


@dataclass(frozen=True)
class Run:
    id: int
    number: int
    attempt: int
    repository_id: int
    pr_number: int
    workflow_id: int
    workflow_path: str
    workflow_blob_sha: str
    event: str
    head_sha: str
    base_sha: str
    tested_sha: str
    tested_parents: tuple[str, ...]
    check_suite_id: int
    status: str
    conclusion: str | None
    checkout_attested: bool


@dataclass(frozen=True)
class Job:
    id: int
    run_id: int
    run_attempt: int
    name: str
    check_run_id: int
    status: str
    conclusion: str | None


@dataclass(frozen=True)
class Check:
    id: int
    suite_id: int
    app_id: int
    head_sha: str
    status: str
    conclusion: str | None
    name: str = ""  # check-run name; used by simple mode


@dataclass(frozen=True)
class CISnapshot:
    revision: PRRevision
    runs: tuple[Run, ...]
    jobs: tuple[Job, ...]
    checks: tuple[Check, ...]
    fetched_at: float
    complete: bool
    simulated: bool
    mode: str = "strict"


@dataclass(frozen=True)
class CIReceipt:
    revision: PRRevision
    policy_digest: str
    selections: tuple[tuple[int, ...], ...]  # strict: run, attempt, job, check; simple: check
    fetched_at: float
    simulated: bool
    mode: str = "strict"

    @property
    def checkout_attested(self):
        return self.mode == "strict"

    @property
    def identity(self):
        document = {**self.__dict__, "revision": self.revision.__dict__}
        if self.mode == "strict":
            del document["mode"]  # legacy receipt identities are unchanged
        return fingerprint(document)


def receipt_satisfies(receipt, policy):
    """A receipt only satisfies the exact policy (and mode) it was evaluated under."""
    return (isinstance(receipt, CIReceipt) and isinstance(policy, CIPolicy)
            and receipt.mode == policy.mode and receipt.policy_digest == policy.identity)


def evaluate_ci(revision, policy: CIPolicy, snapshot: CISnapshot, *, now):
    if (snapshot.revision != revision or snapshot.complete is not True
            or snapshot.mode != policy.mode
            or type(snapshot.simulated) is not bool
            or type(snapshot.fetched_at) not in (int, float) or not math.isfinite(snapshot.fetched_at)
            or type(now) not in (int, float) or not math.isfinite(now)
            or not 0 <= now - snapshot.fetched_at <= policy.max_age_seconds):
        raise CINotReady("CI snapshot is incomplete, stale, unknown or for another PR revision")
    for values, cls in ((snapshot.runs, Run), (snapshot.jobs, Job), (snapshot.checks, Check)):
        if not isinstance(values, tuple) or len(values) > 5000 or any(not isinstance(v, cls) for v in values):
            raise CINotReady("invalid or unbounded CI observation collection")
        if any(type(v.id) is not int or v.id <= 0 for v in values) or len({v.id for v in values}) != len(values):
            raise CINotReady("duplicate or invalid CI resource identity")
    for values, fields in ((snapshot.runs, ("number", "attempt", "repository_id", "pr_number", "workflow_id", "check_suite_id")),
                           (snapshot.jobs, ("run_id", "run_attempt", "check_run_id")),
                           (snapshot.checks, ("suite_id", "app_id"))):
        if any(type(getattr(value, field)) is not int or getattr(value, field) <= 0 for value in values for field in fields):
            raise CINotReady("invalid CI producer or linkage identity types")
    if policy.mode == "simple":
        return _evaluate_simple(revision, policy, snapshot)
    selections = []
    selected = {}
    for required in policy.required:
        group = (required.workflow_id, required.event)
        if group not in selected:
            runs = [run for run in snapshot.runs
                    if (run.repository_id, run.pr_number, run.head_sha, run.workflow_id, run.event)
                    == (revision.repository_id, revision.pr_number, revision.head_sha, *group)]
            if not runs or any(type(r.number) is not int or r.number < 1 or type(r.attempt) is not int or r.attempt < 1 for r in runs):
                raise CINotReady("required current-revision workflow run is missing")
            latest = max((r.number, r.attempt) for r in runs)
            chosen = [r for r in runs if (r.number, r.attempt) == latest]
            if len(chosen) != 1:
                raise CINotReady("ambiguous latest workflow run or attempt")
            selected[group] = chosen[0]
        run = selected[group]
        if (run.base_sha != revision.base_sha or run.workflow_path != required.workflow_path
                or run.workflow_blob_sha != required.workflow_blob_sha
                or run.checkout_attested is not True or run.status != "completed" or run.conclusion != "success"
                or type(run.check_suite_id) is not int or run.check_suite_id <= 0):
            raise CINotReady("CI run revision, workflow provenance, checkout contract or conclusion failed")
        object_id(run.tested_sha)
        if required.checkout == "head":
            if run.tested_sha != revision.head_sha:
                raise CINotReady("CI did not test the expected head")
        elif (run.tested_sha in (revision.head_sha, revision.base_sha)
              or run.tested_parents != (revision.base_sha, revision.head_sha)):
            raise CINotReady("synthetic merge commit does not bind the expected base and head")
        jobs = [job for job in snapshot.jobs if (job.run_id, job.run_attempt, job.name) == (run.id, run.attempt, required.name)]
        if len(jobs) != 1:
            raise CINotReady("required job is missing or duplicated within the selected attempt")
        job = jobs[0]
        checks = [check for check in snapshot.checks if check.id == job.check_run_id]
        if len(checks) != 1:
            raise CINotReady("job check-run identity is missing or ambiguous")
        check = checks[0]
        if (job.status != "completed" or job.conclusion != "success"
                or check.status != "completed" or check.conclusion != "success"
                or check.app_id != required.app_id or check.suite_id != run.check_suite_id
                or check.head_sha != revision.head_sha):
            raise CINotReady("required job/check identity, producer or successful conclusion failed")
        selections.append((run.id, run.attempt, job.id, check.id))
    if len({x[2] for x in selections}) != len(selections) or len({x[3] for x in selections}) != len(selections):
        raise CINotReady("one job or check cannot satisfy multiple required gates")
    return CIReceipt(revision, policy.identity, tuple(selections), snapshot.fetched_at, snapshot.simulated)


def _evaluate_simple(revision, policy, snapshot):
    """Required check names from trusted apps on the exact head; no checkout proof."""
    if snapshot.runs or snapshot.jobs:
        raise CINotReady("simple CI snapshots carry check runs only")
    if any(not isinstance(c.name, str) or not c.name for c in snapshot.checks):
        raise CINotReady("check run name is missing")
    selections = []
    for required in policy.checks:
        same = [c for c in snapshot.checks if c.name == required.name and c.app_id == required.app_id]
        if not same:
            raise CINotReady("required check from the trusted producer is missing")
        if any(c.head_sha != revision.head_sha for c in same):
            raise CINotReady("check run belongs to another head")
        # Only reruns inside one check suite are provably superseded; same-name
        # checks from independent suites/workflows are ambiguous duplicate gates.
        if len({c.suite_id for c in same}) != 1:
            raise CINotReady("duplicate required check across independent suites")
        latest = max(same, key=lambda c: c.id)  # earlier attempts in the suite are superseded
        if latest.status != "completed" or latest.conclusion != "success":
            raise CINotReady("latest required check is pending or unsuccessful")
        selections.append((latest.id,))
    if len({x[0] for x in selections}) != len(selections):
        raise CINotReady("one check cannot satisfy multiple required gates")
    return CIReceipt(revision, policy.identity, tuple(selections), snapshot.fetched_at, snapshot.simulated, "simple")
