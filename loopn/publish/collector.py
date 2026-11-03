"""Bounded, read-only GitHub CI collection; checkout authority stays separate.

API run/head metadata cannot prove what the workflow actually checked out.
Without a trusted checkout observer the collected snapshot is deliberately
unattested. Native checkout enrollment is still unavailable.
"""
from dataclasses import dataclass
import base64
import math
import re
import time
import urllib.parse

from loopn.publish.ci import Check, CINotReady, CISnapshot, Job, Run
from loopn.engineering.contracts import object_id, require_native_execution
from loopn.engineering.workspace import git_hash, safe_path


@dataclass(frozen=True)
class CheckoutEvidence:
    policy_digest: str
    run_id: int
    attempt: int
    workflow_blob_sha: str
    tested_sha: str
    tested_parents: tuple[str, ...]
    simulated: bool


def positive(value):
    if type(value) is not int or value <= 0:
        raise CINotReady("invalid CI resource or linkage identity")
    return value


class GitHubCICollector:
    def __init__(self, client, *, clock=time.time, monotonic=time.monotonic, checkout_observer=None):
        self.client, self.clock, self.monotonic = client, clock, monotonic
        self.checkout_observer = checkout_observer

    def collect(self, revision, branch):
        start, deadline, requests = self.clock(), self.monotonic() + 45, 0
        if type(start) not in (int, float) or not math.isfinite(start):
            raise CINotReady("finite collection time required")
        profile = self.client.profile
        if revision.repository_id != profile.repository_id:
            raise CINotReady("CI repository is outside the trusted profile")

        def call(function, *args, **kwargs):
            nonlocal requests
            requests += 1
            if requests > 100 or self.monotonic() >= deadline:
                raise CINotReady("CI collection exceeded its request or time budget")
            result = function(*args, **kwargs)
            if self.monotonic() >= deadline:
                raise CINotReady("CI observation exceeded its collection deadline")
            return result

        def read(suffix):
            return call(self.client.read, suffix)

        def current():
            call(self.client.repository)
            row = call(self.client.pr, revision.pr_number, branch, expected_head=revision.head_sha)
            if (row["base"].get("sha") != revision.base_sha
                    or call(self.client.ref, branch) != revision.head_sha
                    or call(self.client.ref, profile.base_ref) != revision.base_sha):
                raise CINotReady("PR head or integration base changed during CI collection")
            if self.monotonic() >= deadline:
                raise CINotReady("CI revision observation exceeded the collection deadline")

        def pages(suffix, key, params, *, run_search=False):
            total, values, seen = None, [], set()
            for page in range(1, 11):
                query = urllib.parse.urlencode({**params, "per_page": 100, "page": page})
                data = read(suffix + "?" + query)
                if (not isinstance(data, dict) or type(data.get("total_count")) is not int
                        or not 0 <= data["total_count"] <= 1000
                        or not isinstance(data.get(key), list) or len(data[key]) > 100):
                    raise CINotReady("invalid CI pagination metadata")
                if run_search and data["total_count"] >= 1000:
                    raise CINotReady("GitHub run search cap prevents proof of completeness")
                if total is None:
                    total = data["total_count"]
                if data["total_count"] != total:
                    raise CINotReady("CI pagination changed while being observed")
                for row in data[key]:
                    if not isinstance(row, dict):
                        raise CINotReady("invalid CI page entry")
                    ident = positive(row.get("id"))
                    if ident in seen:
                        raise CINotReady("duplicate CI identity across pages")
                    seen.add(ident); values.append(row)
                if len(values) > total or (len(data[key]) < 100 and len(values) != total):
                    raise CINotReady("CI pagination is incomplete or inconsistent")
                if len(values) == total:
                    return values
            raise CINotReady("CI pagination budget cannot establish completeness")

        def run_key(row):
            return tuple(row.get(k) for k in ("id", "run_number", "run_attempt", "workflow_id", "path",
                "head_sha", "head_branch", "event", "check_suite_id", "status", "conclusion"))

        def runs_for(event):
            rows = pages("/actions/runs", "workflow_runs",
                         {"head_sha": revision.head_sha, "event": event, "branch": branch}, run_search=True)
            for row in rows:
                if (row.get("head_sha") != revision.head_sha or row.get("head_branch") != branch
                        or row.get("event") != event
                        or not isinstance(row.get("repository"), dict)
                        or type(row["repository"].get("id")) is not int
                        or row["repository"]["id"] != revision.repository_id
                        or not isinstance(row.get("head_repository"), dict)
                        or type(row["head_repository"].get("id")) is not int
                        or row["head_repository"]["id"] != revision.repository_id):
                    raise CINotReady("run query returned an unexpected revision or repository")
                for key in ("run_number", "run_attempt", "workflow_id", "check_suite_id"):
                    positive(row.get(key))
                if event == "pull_request":
                    links = row.get("pull_requests")
                    if (not isinstance(links, list) or len(links) != 1 or not isinstance(links[0], dict)
                            or type(links[0].get("number")) is not int or links[0]["number"] != revision.pr_number
                            or not isinstance(links[0].get("head"), dict) or not isinstance(links[0].get("base"), dict)
                            or links[0]["head"].get("sha") != revision.head_sha
                            or links[0]["base"].get("sha") != revision.base_sha):
                        raise CINotReady("run does not bind the exact current PR head and base")
            return rows

        current()
        if profile.ci.mode == "simple":
            return self._simple(revision, start, profile, pages, current)
        events = sorted({rule.event for rule in profile.ci.required})
        observed = {event: runs_for(event) for event in events}
        runs, jobs, checks = [], [], []
        for workflow_id, event in sorted({(rule.workflow_id, rule.event) for rule in profile.ci.required}):
            rules = [r for r in profile.ci.required if (r.workflow_id, r.event) == (workflow_id, event)]
            if len({(r.workflow_path, r.workflow_blob_sha, r.checkout) for r in rules}) != 1:
                raise CINotReady("one workflow attempt requires one reviewed checkout contract")
            rule = rules[0]
            choices = [row for row in observed[event] if row["workflow_id"] == workflow_id]
            if not choices:
                raise CINotReady("required workflow has no current-revision run")
            latest = max((x["run_number"], x["run_attempt"]) for x in choices)
            selected = [x for x in choices if (x["run_number"], x["run_attempt"]) == latest]
            if len(selected) != 1:
                raise CINotReady("latest workflow attempt is ambiguous")
            raw = selected[0]
            path = raw.get("path")
            if not isinstance(path, str) or path.split("@", 1)[0] != rule.workflow_path:
                raise CINotReady("workflow path differs from the reviewed policy")
            if "@" in path and path.split("@", 1)[1] not in (branch, revision.head_sha):
                raise CINotReady("workflow path refers to an unexpected revision")
            safe_path(rule.workflow_path)
            content = read("/contents/" + rule.workflow_path + "?ref=" + revision.head_sha)
            if (not isinstance(content, dict) or content.get("type") != "file"
                    or content.get("path") != rule.workflow_path or content.get("sha") != rule.workflow_blob_sha
                    or content.get("encoding") != "base64" or type(content.get("size")) is not int
                    or not 0 < content["size"] <= 65536 or not isinstance(content.get("content"), str)
                    or len(content["content"]) > 100000):
                raise CINotReady("workflow content is missing, oversized or not the pinned blob")
            try:
                workflow = base64.b64decode(content["content"].replace("\n", "").replace("\r", ""), validate=True)
            except (ValueError, UnicodeError):
                raise CINotReady("invalid workflow blob encoding") from None
            if len(workflow) != content["size"] or git_hash("blob", workflow) != rule.workflow_blob_sha:
                raise CINotReady("workflow bytes do not match the reviewed Git identity")
            rid, attempt = raw["id"], raw["run_attempt"]
            raw_jobs = pages(f"/actions/runs/{rid}/attempts/{attempt}/jobs", "jobs", {})
            for job in raw_jobs:
                name, url = job.get("name"), job.get("check_run_url")
                if (type(job.get("run_id")) is not int or job["run_id"] != rid
                        or job.get("head_sha") != revision.head_sha
                        or ("run_attempt" in job and (type(job["run_attempt"]) is not int or job["run_attempt"] != attempt))
                        or not isinstance(name, str) or not 1 <= len(name) <= 256
                        or any(ord(ch) < 32 or ord(ch) == 127 for ch in name)
                        or not isinstance(url, str)):
                    raise CINotReady("job identity or attempt linkage is invalid")
                prefix = "https://api.github.com/repos/" + profile.full_name + "/check-runs/"
                if not url.startswith(prefix) or not re.fullmatch(r"[1-9][0-9]{0,18}", url[len(prefix):]):
                    raise CINotReady("job check URL is not an exact enrolled-repository resource")
                check_id = int(url[len(prefix):])
                check = read("/check-runs/" + str(check_id))
                if (not isinstance(check, dict) or type(check.get("id")) is not int or check["id"] != check_id
                        or not isinstance(check.get("check_suite"), dict) or not isinstance(check.get("app"), dict)):
                    raise CINotReady("job check-run identity is missing")
                jobs.append(Job(job["id"], rid, attempt, name, check_id, job.get("status"), job.get("conclusion")))
                checks.append(Check(check_id, positive(check["check_suite"].get("id")), positive(check["app"].get("id")),
                                    object_id(check.get("head_sha")), check.get("status"), check.get("conclusion")))
            if self.checkout_observer is not None and not self.client.simulated:
                require_native_execution()  # before invoking a native checkout authority
                from loopn.engineering.checkout import ReviewedCheckoutObserver
                if (not isinstance(self.checkout_observer, ReviewedCheckoutObserver)
                        or self.checkout_observer.client is not self.client):
                    raise CINotReady('native checkout needs the reviewed workflow observer')
            evidence = self.checkout_observer(revision, raw, workflow, tuple(raw_jobs)) if self.checkout_observer else None
            attested, tested_sha, parents = False, revision.head_sha, ()
            if evidence is not None:
                if not self.client.simulated:
                    require_native_execution()
                if (not isinstance(evidence, CheckoutEvidence) or type(evidence.simulated) is not bool
                        or evidence.simulated != self.client.simulated
                        or (evidence.policy_digest, evidence.run_id, evidence.attempt, evidence.workflow_blob_sha)
                        != (profile.identity, rid, attempt, rule.workflow_blob_sha)):
                    raise CINotReady("checkout observation is not bound to this reviewed attempt")
                tested_sha, parents, attested = object_id(evidence.tested_sha), evidence.tested_parents, True
            runs.append(Run(rid, raw["run_number"], attempt, revision.repository_id, revision.pr_number,
                workflow_id, rule.workflow_path, rule.workflow_blob_sha, event, revision.head_sha, revision.base_sha,
                tested_sha, parents, raw["check_suite_id"], raw.get("status"), raw.get("conclusion"), attested))
            reread = read("/actions/runs/" + str(rid))
            if (not isinstance(reread, dict) or run_key(reread) != run_key(raw)
                    or reread.get('pull_requests') != raw.get('pull_requests')
                    or reread.get('repository') != raw.get('repository')
                    or reread.get('head_repository') != raw.get('head_repository')):
                raise CINotReady("workflow run changed while collecting its jobs")
        for event in events:
            if sorted(map(run_key, runs_for(event))) != sorted(map(run_key, observed[event])):
                raise CINotReady("a new run or attempt invalidated the collection")
        current()
        return CISnapshot(revision, tuple(runs), tuple(jobs), tuple(checks), start, True, self.client.simulated)

    def _simple(self, revision, start, profile, pages, current):
        """Check runs on the exact head only. No workflow bytes or checkout observer."""
        wanted = {x.name for x in profile.ci.checks}

        def observe():
            rows = pages(f"/commits/{revision.head_sha}/check-runs", "check_runs", {"filter": "all"}, run_search=True)
            checks = []
            for row in rows:
                name, app, status = row.get("name"), row.get("app"), row.get("status")
                if (not isinstance(name, str) or not isinstance(app, dict) or not isinstance(status, str)
                        or object_id(row.get("head_sha")) != revision.head_sha):
                    raise CINotReady("check run is malformed or belongs to another head")
                if name in wanted:
                    suite = row.get("check_suite")
                    if not isinstance(suite, dict):
                        raise CINotReady("check run lacks check suite identity")
                    checks.append(Check(row["id"], positive(suite.get("id")),
                                        positive(app.get("id")), revision.head_sha, status, row.get("conclusion"), name))
            return tuple(checks)

        first = observe()
        current()
        if observe() != first:
            raise CINotReady("check runs changed during CI collection")
        current()
        return CISnapshot(revision, (), (), first, start, True, self.client.simulated, "simple")
