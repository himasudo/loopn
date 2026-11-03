"""Offline simple (required check names on the exact head) CI mode fixtures."""
import copy
from dataclasses import replace
import unittest
import urllib.parse

from loopn.engineering.ci import (
    Check, CIPolicy, CISnapshot, Job, PRRevision, RequiredCheck, RequiredJob, Run, evaluate_ci, receipt_satisfies,
)
from loopn.engineering.collector import GitHubCICollector
from loopn.engineering.contracts import BoundaryError
from loopn.engineering.github import GitHubClient, Response
from loopn.engineering.profile import CommitAuthor, RepositoryProfile
from loopn.engineering.verification import VerificationProfile
from loopn.engineering.workspace import PathPolicy
from loopn.store import fingerprint

HEAD, BASE, APP = "7" * 40, "6" * 40, 99


def make_profile(ci):
    return RepositoryProfile(101, "fixture/project", "trunk", PathPolicy(("src/",)),
        VerificationProfile((("trusted-test-command",),), "sha256:" + "a" * 64), ci,
        CommitAuthor("Fixture author", "fixture@example.invalid"))


def simple_policy(*names):
    return CIPolicy.simple(RequiredCheck(n, APP) for n in (names or ("tests",)))


STRICT = CIPolicy((RequiredJob(10, ".github/workflows/verify.yml", "a" * 40, APP, "pull_request", "tests"),))


def strict_snapshot():
    revision = PRRevision(101, 7, HEAD, BASE)
    run = Run(20, 5, 1, 101, 7, 10, ".github/workflows/verify.yml", "a" * 40, "pull_request",
              HEAD, BASE, HEAD, (), 30, "completed", "success", True)
    return CISnapshot(revision, (run,), (Job(40, 20, 1, "tests", 50, "completed", "success"),),
                      (Check(50, 30, APP, HEAD, "completed", "success"),), 1000., True, True)


def check_row(ident, name="tests", app=APP, head=HEAD, status="completed", conclusion="success"):
    return {"id": ident, "name": name, "head_sha": head, "app": {"id": app}, "check_suite": {"id": 30},
            "status": status, "conclusion": conclusion}


class Transport:
    simulated = True

    def __init__(self, ci):
        self.profile = make_profile(ci)
        self.revision = PRRevision(101, 7, HEAD, BASE)
        self.branch = self.profile.branch("a" * 32)
        self.checks = [check_row(50)]
        self.calls, self.mutate, self.total = [], None, None

    def request(self, method, path, body=None):
        assert method == "GET", "collector attempted a write"
        self.calls.append(path)
        parsed = urllib.parse.urlsplit(path)
        suffix = parsed.path.removeprefix("/repos/fixture/project")
        query = urllib.parse.parse_qs(parsed.query)
        if suffix == "":
            result = {"id": 101, "full_name": "fixture/project"}
        elif suffix.startswith("/git/ref/heads/"):
            branch = suffix.removeprefix("/git/ref/heads/")
            result = {"ref": "refs/heads/" + branch, "object": {"sha": BASE if branch == "trunk" else HEAD}}
        elif suffix == "/pulls/7":
            result = {"number": 7, "state": "open", "merged": False, "merged_at": None,
                      "head": {"ref": self.branch, "sha": HEAD, "repo": {"id": 101}},
                      "base": {"ref": "trunk", "sha": BASE, "repo": {"id": 101}}}
        elif suffix == "/commits/" + HEAD + "/check-runs":
            assert query["filter"] == ["all"]
            page = int(query["page"][0])
            total = len(self.checks) if self.total is None else self.total
            result = {"total_count": total, "check_runs": self.checks[(page - 1) * 100:page * 100]}
        else:
            raise AssertionError("simple mode read an unexpected resource: " + suffix)
        result = copy.deepcopy(result)
        if self.mutate:
            result = self.mutate(suffix, query, result)
        return Response(200, result)


class SimpleCITests(unittest.TestCase):
    def setUp(self):
        self.remote = Transport(simple_policy())
        self.client = GitHubClient(self.remote.profile, self.remote)

    def collect(self):
        return GitHubCICollector(self.client, clock=lambda: 1000.).collect(self.remote.revision, self.remote.branch)

    def evaluate(self, snapshot=None, policy=None):
        snapshot = snapshot or self.collect()
        return evaluate_ci(snapshot.revision, policy or self.client.profile.ci, snapshot, now=1000.)

    def test_collects_and_evaluates_without_observer_or_workflow(self):
        snapshot = self.collect()
        receipt = self.evaluate(snapshot)
        self.assertEqual((snapshot.runs, snapshot.jobs, snapshot.mode), ((), (), "simple"))
        self.assertEqual(receipt.selections, ((50,),))
        self.assertFalse(receipt.checkout_attested)
        self.assertTrue(receipt_satisfies(receipt, self.client.profile.ci))
        self.assertFalse(any("/contents/" in c or "/actions/" in c for c in self.remote.calls))

    def test_observer_is_never_invoked_in_simple_mode(self):
        def boom(*args):
            raise AssertionError("observer called")
        GitHubCICollector(self.client, clock=lambda: 1000., checkout_observer=boom).collect(
            self.remote.revision, self.remote.branch)

    def test_mode_changes_policy_profile_and_receipt_identity(self):
        simple, other = simple_policy(), simple_policy("lint")
        self.assertEqual(len({simple.identity, other.identity, STRICT.identity}), 3)
        self.assertNotEqual(make_profile(simple).identity, make_profile(STRICT).identity)
        self.assertNotEqual(make_profile(simple).identity, make_profile(other).identity)
        self.assertNotEqual(replace(simple, checks=(RequiredCheck("tests", 100),)).identity, simple.identity)
        receipt = self.evaluate()
        self.assertNotEqual(receipt.identity, replace(receipt, mode="strict").identity)

    def test_legacy_strict_identity_is_unchanged(self):
        self.assertEqual(STRICT.identity, fingerprint(
            {"required": [x.__dict__ for x in STRICT.required], "max_age_seconds": 120}))
        self.assertEqual(STRICT.mode, "strict")
        self.assertTrue(evaluate_ci(*self.strict_args(), now=1000.).checkout_attested)

    def strict_args(self):
        snapshot = strict_snapshot()
        return snapshot.revision, STRICT, snapshot

    def test_simple_receipt_cannot_satisfy_strict_policy_or_vice_versa(self):
        self.assertFalse(receipt_satisfies(self.evaluate(), STRICT))
        snapshot = self.collect()
        with self.assertRaises(BoundaryError):
            evaluate_ci(snapshot.revision, STRICT, snapshot, now=1000.)
        strict = strict_snapshot()
        with self.assertRaises(BoundaryError):
            evaluate_ci(strict.revision, simple_policy(), strict, now=1000.)
        self.assertFalse(receipt_satisfies(evaluate_ci(*self.strict_args(), now=1000.), simple_policy()))

    def test_policy_shape_is_validated(self):
        for build in (lambda: CIPolicy(mode="simple"), lambda: CIPolicy(STRICT.required, mode="other"),
                      lambda: CIPolicy(STRICT.required, mode="simple", checks=(RequiredCheck("t", 1),)),
                      lambda: CIPolicy.simple([RequiredCheck("t", 1)] * 2), lambda: CIPolicy(mode="strict"),
                      lambda: CIPolicy(STRICT.required, checks=(RequiredCheck("t", 1),)),
                      lambda: RequiredCheck("t", True), lambda: RequiredCheck(" ", 1)):
            with self.assertRaises(BoundaryError):
                build()

    def test_missing_untrusted_producer_wrong_name_and_stale_head_rejected(self):
        for rows in ([], [check_row(50, app=100)], [check_row(50, name="other")], [check_row(50, head="8" * 40)]):
            self.remote.checks = rows
            with self.subTest(rows=rows), self.assertRaises(BoundaryError):
                self.evaluate()

    def test_pending_and_unsuccessful_never_pass(self):
        for status, conclusion in (("queued", None), ("in_progress", None), ("completed", None),
                                   ("completed", "failure"), ("completed", "skipped"), ("completed", "neutral"),
                                   ("completed", "cancelled"), ("completed", "timed_out"), ("completed", "stale")):
            self.remote.checks = [check_row(50, status=status, conclusion=conclusion)]
            with self.subTest(status=status, conclusion=conclusion), self.assertRaises(BoundaryError):
                self.evaluate()

    def test_superseded_attempt_cannot_borrow_success(self):
        self.remote.checks = [check_row(50), check_row(51, status="in_progress", conclusion=None)]
        with self.assertRaises(BoundaryError):
            self.evaluate()
        self.remote.checks = [check_row(50, conclusion="failure"), check_row(51)]
        self.assertEqual(self.evaluate().selections, ((51,),))

    def test_same_name_checks_from_independent_suites_rejected(self):
        newer = check_row(51)
        newer["check_suite"] = {"id": 31}
        for rows in ([check_row(50, conclusion="failure"), newer], [check_row(50), newer]):
            self.remote.checks = rows
            with self.subTest(rows=rows), self.assertRaises(BoundaryError):
                self.evaluate()

    def test_untrusted_same_name_check_cannot_supersede_or_satisfy(self):
        self.remote.checks = [check_row(50), check_row(51, app=100, conclusion="failure")]
        self.assertEqual(self.evaluate().selections, ((50,),))

    def test_every_configured_gate_is_required(self):
        self.remote = Transport(simple_policy("tests", "lint"))
        self.client = GitHubClient(self.remote.profile, self.remote)
        with self.assertRaises(BoundaryError):
            self.evaluate()
        self.remote.checks.append(check_row(51, name="lint"))
        self.assertEqual(self.evaluate().selections, ((50,), (51,)))

    def test_runs_in_simple_snapshot_rejected(self):
        snapshot = self.collect()
        with self.assertRaises(BoundaryError):
            self.evaluate(replace(snapshot, runs=strict_snapshot().runs))

    def test_stale_incomplete_and_wrong_revision_snapshots_rejected(self):
        snapshot = self.collect()
        for bad in (replace(snapshot, complete=False), replace(snapshot, fetched_at=500.),
                    replace(snapshot, revision=replace(snapshot.revision, head_sha="8" * 40)),
                    replace(snapshot, mode="strict")):
            with self.assertRaises(BoundaryError):
                self.evaluate(bad)

    def test_incomplete_or_inconsistent_pagination_rejected(self):
        self.remote.total = 2  # claims one more row than served
        with self.assertRaises(BoundaryError):
            self.collect()
        self.remote.checks = [check_row(i) for i in range(50, 151)]
        self.remote.total = 101  # two complete pages
        self.assertEqual(self.collect().checks[-1].id, 150)
        for total in (1000, 150):
            self.remote.total = total
            with self.subTest(total=total), self.assertRaises(BoundaryError):
                self.collect()

    def test_duplicate_identity_rejected(self):
        self.remote.checks = [check_row(50)] * 2
        with self.assertRaises(BoundaryError):
            self.collect()

    def test_pr_head_or_base_change_rejected(self):
        def change(field):
            def mutate(suffix, query, result):
                if suffix == "/pulls/7":
                    result[field]["sha"] = "9" * 40
                return result
            return mutate
        for field in ("head", "base"):
            self.remote.mutate = change(field)
            with self.subTest(field=field), self.assertRaises(BoundaryError):
                self.collect()

    def test_pr_head_or_base_moving_during_second_check_listing_rejected(self):
        for field in ("head", "base"):
            moved = {"on": False}

            def mutate(suffix, query, result, field=field, moved=moved):
                if suffix.endswith("/check-runs") and moved.setdefault("n", 0) >= 1:
                    moved["on"] = True
                if suffix.endswith("/check-runs"):
                    moved["n"] += 1
                if suffix == "/pulls/7" and moved["on"]:
                    result[field]["sha"] = "9" * 40
                return result
            self.remote.mutate = mutate
            with self.subTest(field=field), self.assertRaises(BoundaryError):
                self.collect()

    def test_ref_moving_after_first_read_is_rejected(self):
        state = {"n": 0}

        def mutate(suffix, query, result):
            if suffix == "/git/ref/heads/trunk":
                state["n"] += 1
                if state["n"] > 1:
                    result["object"]["sha"] = "9" * 40
            return result
        self.remote.mutate = mutate
        with self.assertRaises(BoundaryError):
            self.collect()

    def test_check_change_between_rereads_rejected(self):
        state = {"n": 0}

        def mutate(suffix, query, result):
            if suffix.endswith("/check-runs"):
                state["n"] += 1
                if state["n"] > 1:
                    result["check_runs"][0]["conclusion"] = "failure"
            return result
        self.remote.mutate = mutate
        with self.assertRaises(BoundaryError):
            self.collect()

    def test_new_check_arriving_between_rereads_rejected(self):
        state = {"n": 0}

        def mutate(suffix, query, result):
            if suffix.endswith("/check-runs"):
                state["n"] += 1
                if state["n"] > 1:
                    result["total_count"] = 2
                    result["check_runs"].append(check_row(51, status="in_progress", conclusion=None))
            return result
        self.remote.mutate = mutate
        with self.assertRaises(BoundaryError):
            self.collect()

    def test_time_budget_holds(self):
        ticks = iter(range(0, 10000))
        collector = GitHubCICollector(self.client, clock=lambda: 1000., monotonic=lambda: next(ticks) * 10.)
        with self.assertRaises(BoundaryError):
            collector.collect(self.remote.revision, self.remote.branch)

    def test_request_volume_stays_within_budget(self):
        self.remote.checks = [check_row(i) for i in range(50, 1049)]  # 10 pages per observation
        self.assertEqual(len(self.collect().checks), 999)
        self.assertLessEqual(len(self.remote.calls), 100)

    def test_malformed_rows_rejected(self):
        for row in (check_row(50, head="not-a-sha"), {**check_row(50), "app": None}, {**check_row(50), "name": 5},
                    {**check_row(50), "id": True}):
            self.remote.checks = [row]
            with self.subTest(row=row), self.assertRaises(BoundaryError):
                self.collect()

    def test_missing_or_malformed_suite_identity_rejected(self):
        for suite in (None, "absent", 5, [], {}, {"id": 0}, {"id": "30"}, {"id": True}):
            older, newer = check_row(50, conclusion="failure"), check_row(51)
            for row in (older, newer):
                if suite == "absent":
                    del row["check_suite"]
                else:
                    row["check_suite"] = copy.deepcopy(suite)
            self.remote.checks = [older, newer]
            with self.subTest(suite=suite), self.assertRaises(BoundaryError):
                self.collect()

    def test_repository_outside_profile_rejected(self):
        revision = replace(self.remote.revision, repository_id=102)
        with self.assertRaises(BoundaryError):
            GitHubCICollector(self.client, clock=lambda: 1000.).collect(revision, self.remote.branch)


if __name__ == "__main__":
    unittest.main()
