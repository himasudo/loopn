"""Exact-revision CI policy over normalized, trusted GitHub observations.

An agent report or an arbitrary webhook is not an observation authority. The
native collector must establish the reviewed workflow's checkout contract;
REST run.head_sha alone does not prove which source its commands tested.
"""
from dataclasses import dataclass
import math

from loopn.store import fingerprint
from .contracts import BoundaryError, object_id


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
class CIPolicy:
    required: tuple[RequiredJob, ...]
    max_age_seconds: int = 120

    def __post_init__(self):
        if (not isinstance(self.required, tuple) or not 1 <= len(self.required) <= 20
                or any(not isinstance(x, RequiredJob) for x in self.required)
                or len({(x.workflow_id, x.event, x.name) for x in self.required}) != len(self.required)
                or type(self.max_age_seconds) is not int or not 1 <= self.max_age_seconds <= 300):
            raise BoundaryError("complete nonempty bounded CI policy required")

    @property
    def identity(self):
        return fingerprint({"required": [x.__dict__ for x in self.required], "max_age_seconds": self.max_age_seconds})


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


@dataclass(frozen=True)
class CISnapshot:
    revision: PRRevision
    runs: tuple[Run, ...]
    jobs: tuple[Job, ...]
    checks: tuple[Check, ...]
    fetched_at: float
    complete: bool
    simulated: bool


@dataclass(frozen=True)
class CIReceipt:
    revision: PRRevision
    policy_digest: str
    selections: tuple[tuple[int, int, int, int], ...]  # run, attempt, job, check
    fetched_at: float
    simulated: bool

    @property
    def identity(self):
        return fingerprint({**self.__dict__, "revision": self.revision.__dict__})


def evaluate_ci(revision, policy: CIPolicy, snapshot: CISnapshot, *, now):
    if (snapshot.revision != revision or snapshot.complete is not True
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
