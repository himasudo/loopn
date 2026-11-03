"""Read-only merge observation. Real SQLite, recording in-process transport; no network, token or native work."""
import copy
from types import SimpleNamespace
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from loopn import BusyController, Controller
from loopn.engineering.ci import (Check, CIPolicy, CISnapshot, Job, PRRevision, RequiredJob, Run)
from loopn.engineering.collector import GitHubCICollector
from loopn.engineering.contracts import BoundaryError
from loopn.engineering.github import GitHubClient, RemoteError, Response
from loopn.engineering.journal import EngineeringJournal
from loopn.engineering.pipeline import EngineeringPipeline
from loopn.engineering.profile import CommitAuthor, RepositoryProfile
from loopn.engineering.publication import Publisher
from loopn.engineering.verification import VerificationProfile
from loopn.engineering.verifier import WorkerVerification
from loopn.engineering.workspace import PathPolicy
from loopn.publish.ci import CINotReady
from loopn.publish.merge import MergeObserver

BASE, HEAD, MERGE = "6" * 40, "7" * 40, "8" * 40
VERIFIED_TREE, OTHER_TREE = "a" * 40, "b" * 40
PR = 5


def make_profile():
    return RepositoryProfile(101, "fixture/project", "trunk", PathPolicy(("src/",)),
        VerificationProfile((("trusted-test-command",),), "sha256:" + "a" * 64),
        CIPolicy((RequiredJob(10, ".github/workflows/verify.yml", "a" * 40, 99, "pull_request", "tests"),)),
        CommitAuthor("Fixture author", "fixture@example.invalid"))


def snapshot(head, now):
    run = Run(20, 5, 1, 101, PR, 10, ".github/workflows/verify.yml", "a" * 40, "pull_request", head, BASE, head, (), 30,
              "completed", "success", True)
    return CISnapshot(PRRevision(101, PR, head, BASE), (run,), (Job(40, 20, 1, "tests", 50, "completed", "success"),),
                      (Check(50, 30, 99, head, "completed", "success"),), now, True, True)


class RecordingTransport:
    """Serves only GETs; records every request and refuses any write."""
    simulated = True

    def __init__(self, branch):
        self.branch, self.calls, self.error = branch, [], None
        self.pr = self.open_pr()
        self.commits = {MERGE: {"sha": MERGE, "tree": {"sha": VERIFIED_TREE}, "parents": [{"sha": BASE}]}}
        self.refs = {"trunk": BASE}

    def open_pr(self):
        return {"number": PR, "state": "open", "merged": False, "merged_at": None, "merge_commit_sha": None,
                "head": {"ref": self.branch, "sha": HEAD, "repo": {"id": 101}},
                "base": {"ref": "trunk", "sha": BASE, "repo": {"id": 101}}}

    def merge(self):
        self.pr.update(state="closed", merged=True, merged_at="2026-10-28T00:00:00Z", merge_commit_sha=MERGE)

    def request(self, method, path, body=None):
        self.calls.append((method, path, body))
        if method != "GET":
            raise AssertionError("merge observation must be read-only: %s %s" % (method, path))
        if self.error:
            raise self.error
        suffix = path.removeprefix("/repos/fixture/project")
        if suffix == "":
            return Response(200, {"id": 101, "full_name": "fixture/project"})
        if suffix == "/pulls/%d" % PR:
            return Response(200, copy.deepcopy(self.pr))
        if suffix.startswith("/git/commits/"):
            sha = suffix.rsplit("/", 1)[1]
            return Response(200, copy.deepcopy(self.commits[sha])) if sha in self.commits else Response(404, {})
        if suffix.startswith("/git/ref/heads/"):
            branch = suffix.removeprefix("/git/ref/heads/")
            return Response(200, {"ref": "refs/heads/" + branch, "object": {"sha": self.refs[branch]}})
        raise AssertionError(suffix)


class MergeFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-merge-observation-")
        self.root, self.now = Path(self.temp.name), [1000.]
        self.profile = make_profile()
        self.transport = None
        self.open_controller()
        self.project = self.c.project("Fixture", 101, self.profile.document)
        manifest = {"scope": {"paths": ["src/**"], "network": "none"},
                    "limits": {"max_attempts": 1, "runtime_seconds": 60},
                    "tasks": [{"id": "change", "kind": "code", "depends_on": [], "acceptance": "bounded"},
                              {"id": "dependent", "kind": "code", "depends_on": ["change"], "acceptance": "after merge"}]}
        phase = self.c.phase(self.project, 1, manifest)
        self.c.decide(self.c.request_approval(phase, "owner"), "owner", grant=True)
        ids = {x["local_id"]: x["id"] for x in self.c.read("tasks")}
        self.task, self.dependent = ids["change"], ids["dependent"]
        self.transport = RecordingTransport(self.profile.branch(self.task))
        self.client = GitHubClient(self.profile, self.transport)
        self.observer = MergeObserver(self.journal, self.profile, self.client)
        self.env = self.journal.reserve_simulated(self.task, self.profile, base_sha=BASE)
        # Durable publication lineage as the publisher records it, without a publisher run.
        self.journal.bind_publication(self.env, self.profile)
        candidate = SimpleNamespace(identity="c" * 64, frozen=SimpleNamespace(tree_sha=VERIFIED_TREE))
        self.journal.plan(self.env, self.profile, candidate, "summary", observed_head=None)
        self.journal.remember(self.env, head_sha=HEAD, pr_number=PR)
        self.journal.review_ready(self.env, self.profile, snapshot(HEAD, self.now[0]))
        self.assertEqual(self.task_state(), "AWAITING_MERGE")

    def open_controller(self):
        self.c = Controller(self.root / "controller.sqlite", clock=lambda: self.now[0])
        self.journal = EngineeringJournal(self.c)
        if self.transport is not None:
            self.observer = MergeObserver(self.journal, self.profile, self.client)

    def tearDown(self):
        self.c.close(); self.temp.cleanup()

    def scalar(self, sql, *args):
        return self.c.db.execute(sql, args).fetchone()[0]

    def task_state(self, task=None):
        return self.scalar("SELECT state FROM tasks WHERE id=?", task or self.task)

    def events(self, action):
        return self.scalar("SELECT COUNT(*) FROM events WHERE action=?", action)

    def assertNotCompleted(self):
        self.assertNotEqual(self.task_state(), "COMPLETED")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM m2_merges"), 0)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM m2_slot"), 1)
        self.assertEqual(self.events("m2_merge_completed"), 0)


class MergeObservationTests(MergeFixture):
    def test_open_pr_remains_awaiting_merge_and_pr_contract_is_unchanged(self):
        result = self.observer.observe(self.env)
        self.assertEqual((result.state, result.pr_number, result.head_sha), ("AWAITING_MERGE", PR, HEAD))
        self.assertNotCompleted()
        self.assertEqual(self.task_state(), "AWAITING_MERGE")
        self.transport.merge()
        with self.assertRaises(BoundaryError):  # GitHubClient.pr still accepts only open PRs
            self.client.pr(PR, self.profile.branch(self.task), expected_head=HEAD)

    def test_merge_with_matching_tree_completes_atomically_without_drift(self):
        self.transport.merge()
        result = self.observer.observe(self.env)
        self.assertEqual((result.state, result.merge_sha, result.merged_with_drift), ("COMPLETED", MERGE, False))
        row = self.journal.merge_record(self.task)
        self.assertEqual((row["merge_sha"], row["verified_tree"], row["merged_tree"], row["merged_with_drift"], row["head_sha"]),
                         (MERGE, VERIFIED_TREE, VERIFIED_TREE, 0, HEAD))
        self.assertEqual(self.task_state(), "COMPLETED")
        self.assertEqual(self.scalar("SELECT state FROM attempts WHERE id=?", self.env.attempt_id), "COMPLETED")
        self.assertEqual(self.scalar("SELECT stage FROM m2_runs WHERE attempt_id=?", self.env.attempt_id), "COMPLETED")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM m2_slot"), 0)
        self.assertEqual(self.events("m2_merge_completed"), 1)
        self.assertTrue(all(call[0] == "GET" for call in self.transport.calls))

    def test_tree_difference_is_recorded_as_drift_not_rejected(self):
        self.transport.merge(); self.transport.commits[MERGE]["tree"]["sha"] = OTHER_TREE
        result = self.observer.observe(self.env)
        self.assertEqual((result.state, result.merged_with_drift), ("COMPLETED", True))
        row = self.journal.merge_record(self.task)
        self.assertEqual((row["verified_tree"], row["merged_tree"], row["merged_with_drift"]), (VERIFIED_TREE, OTHER_TREE, 1))

    def test_repeated_observation_has_no_duplicate_event_or_remote_read(self):
        self.transport.merge()
        first = self.observer.observe(self.env)
        calls = len(self.transport.calls)
        again = self.observer.observe(self.env)
        self.assertEqual(first, again)
        self.assertEqual(len(self.transport.calls), calls)
        self.assertEqual(self.events("m2_merge_completed"), 1)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM m2_merges"), 1)

    def test_invalid_identities_and_changed_head_never_complete(self):
        mutations = {
            "number": lambda p: p.update(number=PR + 1),
            "string number": lambda p: p.update(number=str(PR)),
            "head repo": lambda p: p["head"]["repo"].update(id=202),
            "head repo type": lambda p: p["head"]["repo"].update(id="101"),
            "base repo": lambda p: p["base"]["repo"].update(id=202),
            "branch": lambda p: p["head"].update(ref="loopn/task-" + "0" * 32),
            "changed head": lambda p: p["head"].update(sha="9" * 40),
            "base ref": lambda p: p["base"].update(ref="other"),
            "missing head": lambda p: p.pop("head"),
            "not an object": lambda p: p.update(head=None),
        }
        for name, mutate in mutations.items():
            with self.subTest(name):
                self.transport.pr = self.transport.open_pr(); self.transport.merge()
                mutate(self.transport.pr)
                with self.assertRaises(BoundaryError):
                    self.observer.observe(self.env)
                self.assertNotCompleted()

    def test_malformed_or_contradictory_merge_data_never_completes(self):
        cases = {
            "no merge sha": lambda p, t: p.update(merge_commit_sha=None),
            "short sha": lambda p, t: p.update(merge_commit_sha="abc"),
            "uppercase sha": lambda p, t: p.update(merge_commit_sha="A" * 40),
            "merged flag string": lambda p, t: p.update(merged="true"),
            "missing merged_at": lambda p, t: p.update(merged_at=None),
            "open but merged": lambda p, t: p.update(state="open"),
            "closed with merged_at but unmerged": lambda p, t: p.update(merged=False),
            "unknown state": lambda p, t: p.update(state="draft"),
            "commit missing": lambda p, t: t.commits.clear(),
            "commit sha differs": lambda p, t: t.commits[MERGE].update(sha="9" * 40),
            "tree not an object": lambda p, t: t.commits[MERGE].update(tree=None),
            "bad tree sha": lambda p, t: t.commits[MERGE].update(tree={"sha": "xyz"}),
        }
        for name, mutate in cases.items():
            with self.subTest(name):
                self.transport.pr = self.transport.open_pr(); self.transport.merge()
                self.transport.commits = {MERGE: {"sha": MERGE, "tree": {"sha": VERIFIED_TREE}}}
                mutate(self.transport.pr, self.transport)
                try:
                    state = self.observer.observe(self.env).state
                except BoundaryError:
                    state = None  # rejected outright
                self.assertIn(state, (None, "UNAVAILABLE"))  # an absent commit is an unavailable read
                self.assertNotCompleted()

    def test_remote_failure_never_implies_success(self):
        self.transport.merge(); self.transport.error = RemoteError(503)
        self.assertEqual(self.observer.observe(self.env).state, "UNAVAILABLE")
        self.assertNotCompleted()
        self.transport.error = None
        self.assertEqual(self.observer.observe(self.env).state, "COMPLETED")

    def test_unresolved_operation_or_owned_job_blocks_completion(self):
        self.transport.merge()
        self.c.db.execute("INSERT INTO operations VALUES('op1',?,'k','CREATE_PR','h','UNKNOWN',NULL)", (self.env.attempt_id,))
        self.c.db.commit()
        self.assertEqual(self.observer.observe(self.env).state, "RECONCILIATION_REQUIRED")
        self.assertNotCompleted()
        self.c.db.execute("UPDATE operations SET state='CONFIRMED' WHERE id='op1'")
        self.c.db.execute("INSERT INTO m2_jobs VALUES('j1',?,0,'p','{}','RUNNING',NULL,NULL,1.,2.)", (self.env.attempt_id,))
        self.c.db.commit()
        self.assertEqual(self.observer.observe(self.env).state, "RECONCILIATION_REQUIRED")
        self.assertNotCompleted()
        self.c.db.execute("UPDATE m2_jobs SET state='CLOSED' WHERE id='j1'"); self.c.db.commit()
        self.assertEqual(self.observer.observe(self.env).state, "COMPLETED")

    def test_closed_unmerged_blocks_without_unlocking_dependents(self):
        self.transport.pr.update(state="closed")
        result = self.observer.observe(self.env)
        self.assertEqual(result.state, "BLOCKED")
        self.assertEqual(self.task_state(), "BLOCKED")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM m2_merges"), 0)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM m2_slot"), 1)
        self.assertEqual(self.events("m2_pr_closed_unmerged"), 1)
        self.assertEqual(self.task_state(self.dependent), "QUEUED")
        with self.assertRaises((BoundaryError, BusyController)):
            self.journal.reserve_simulated(self.dependent, self.profile, base_sha=BASE)

    def test_wrong_envelope_or_profile_cannot_observe(self):
        self.transport.merge()
        base = make_profile()
        other = RepositoryProfile(202, base.full_name, base.base_ref, base.paths, base.verification, base.ci, base.author)
        with self.assertRaises(BoundaryError):
            MergeObserver(self.journal, other, self.client)
        forged = type(self.env)(**{**self.env.__dict__, "base_sha": "5" * 40})
        with self.assertRaises(BoundaryError):
            self.observer.observe(forged)
        self.assertNotCompleted()

    def test_expired_or_policy_changed_attempt_cannot_complete(self):
        self.transport.merge()
        self.now[0] += 10 ** 6  # phase grant expired while waiting for the owner
        with self.assertRaises(BoundaryError):
            self.observer.observe(self.env)
        self.assertNotCompleted()
        self.now[0] = 1000.
        self.c.db.execute("UPDATE projects SET policy_hash='changed'"); self.c.db.commit()
        with self.assertRaises(BoundaryError):
            self.observer.observe(self.env)
        self.assertNotCompleted()

    def test_restart_stays_fail_closed(self):
        self.transport.merge()
        # A real reopen of a database holding M2 tables is rejected by the baseline migration check
        # (pre-existing, see AUTOPILOT_FINDINGS.md), so model the restart: the attempt belongs to an older generation.
        self.c.db.execute("UPDATE attempts SET generation=generation-1"); self.c.db.commit()
        self.journal = EngineeringJournal(self.c)
        self.observer = MergeObserver(self.journal, self.profile, self.client)
        self.assertEqual(self.scalar("SELECT stage FROM m2_runs WHERE attempt_id=?", self.env.attempt_id), "RECONCILING")
        with self.assertRaises(BoundaryError):
            self.observer.observe(self.env)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM m2_merges"), 0)
        self.assertNotEqual(self.task_state(), "COMPLETED")

    def test_no_merge_or_other_write_capability_exists(self):
        with self.assertRaises(BoundaryError):
            self.client.write("PUT", "/pulls/%d/merge" % PR, {})
        with self.assertRaises(BoundaryError):
            self.client.write("PATCH", "/git/refs/heads/trunk", {"sha": MERGE, "force": True})
        self.assertFalse(any(call[0] != "GET" for call in self.transport.calls))


class CompletionUnlocksTests(MergeFixture):
    def test_completion_removes_blocker_and_slot_but_base_sha_is_still_checked(self):
        with self.assertRaises(BusyController):
            self.journal.reserve_simulated(self.dependent, self.profile, base_sha=BASE)
        self.transport.merge(); self.transport.refs["trunk"] = MERGE
        self.assertEqual(self.observer.observe(self.env).state, "COMPLETED")
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM m2_slot"), 0)
        # The stale pre-merge base can still be supplied; publication then rejects it against the current base ref.
        env2 = self.journal.reserve_simulated(self.dependent, self.profile, base_sha=BASE)
        self.assertEqual(env2.base_sha, BASE)
        publisher = Publisher(self.journal, self.profile, self.client)
        candidate = SimpleNamespace(envelope=env2, simulated=True, identity="d" * 64, changed_paths=(),
            frozen=SimpleNamespace(policy=self.profile.source, tree_sha=VERIFIED_TREE),
            baseline=SimpleNamespace(policy=self.profile.source, tree_sha=VERIFIED_TREE),
            policy=self.profile.task_paths(env2.allowed_paths))
        before = len(self.transport.calls)
        with mock.patch("loopn.publish.commit.gate_change", return_value=()), \
                self.assertRaisesRegex(BoundaryError, "base advanced"):
            publisher.publish(candidate, mock.Mock(simulated=True), public_summary="Next change.")
        self.assertTrue(all(call[0] == "GET" for call in self.transport.calls[before:]))

    def test_slot_of_another_task_is_never_released(self):
        self.transport.merge()
        self.c.db.execute("UPDATE m2_slot SET task_id=?", (self.dependent,)); self.c.db.commit()
        with self.assertRaises(BoundaryError):
            self.observer.observe(self.env)
        self.assertEqual(self.scalar("SELECT task_id FROM m2_slot"), self.dependent)
        self.assertEqual(self.task_state(), "AWAITING_MERGE")


class PipelineDispatchTests(MergeFixture):
    def setUp(self):
        super().setUp()
        verifier = mock.create_autospec(WorkerVerification, instance=True)
        verifier.journal, verifier.backend = self.journal, SimpleNamespace(simulated=True)
        self.collector = mock.create_autospec(GitHubCICollector, instance=True)
        self.collector.client = self.client
        publisher = Publisher(self.journal, self.profile, self.client)
        self.pipeline = EngineeringPipeline(verifier, publisher, self.collector)
        self.candidate = SimpleNamespace(simulated=True, envelope=self.env, identity="c" * 64,
                                         frozen=SimpleNamespace(tree_sha=VERIFIED_TREE))

    def advance(self):
        return self.pipeline.advance(self.candidate, None, public_summary="Summary.")

    def test_merged_pr_completes_before_ci_collection(self):
        self.transport.merge()
        progress = self.advance()
        self.assertEqual((progress.state, progress.pr_number, progress.head_sha), ("COMPLETED", PR, HEAD))
        self.collector.collect.assert_not_called()
        self.assertEqual(self.task_state(), "COMPLETED")
        self.assertEqual(self.advance().state, "RECONCILIATION_REQUIRED")  # terminal run is never re-driven
        self.assertEqual(self.events("m2_merge_completed"), 1)

    def test_open_pr_continues_to_existing_ci_collection(self):
        self.collector.collect.side_effect = CINotReady("pending")
        self.assertEqual(self.advance().state, "WAITING_CI")
        self.collector.collect.assert_called_once()
        self.assertNotEqual(self.task_state(), "COMPLETED")

    def test_closed_unmerged_stops_pipeline_without_ci(self):
        self.transport.pr.update(state="closed")
        self.assertEqual(self.advance().state, "BLOCKED")
        self.collector.collect.assert_not_called()
        self.assertEqual(self.task_state(), "BLOCKED")

    def test_unresolved_work_reports_reconciliation(self):
        self.transport.merge()
        self.c.db.execute("INSERT INTO operations VALUES('op1',?,'k','CREATE_PR','h','UNKNOWN',NULL)", (self.env.attempt_id,))
        self.c.db.commit()
        self.assertEqual(self.advance().state, "RECONCILIATION_REQUIRED")
        self.collector.collect.assert_not_called()
        self.assertNotCompleted()

    def test_merge_after_failed_collection_is_still_observed(self):
        self.collector.collect.side_effect = RemoteError("transient")
        self.assertEqual(self.advance().state, "WAITING_CI")
        self.assertEqual(self.task_state(), "ACTIVE")
        self.transport.merge()
        self.collector.collect.reset_mock()
        self.assertEqual(self.advance().state, "COMPLETED")
        self.collector.collect.assert_not_called()
        self.assertEqual((self.task_state(), self.scalar("SELECT COUNT(*) FROM m2_slot")), ("COMPLETED", 0))
        self.assertEqual(self.events("m2_merge_completed"), 1)

    def test_merge_between_observation_and_collection_is_observed_next_tick(self):
        def merge_then_fail(*args):
            self.transport.merge()
            raise CINotReady("raced")
        self.collector.collect.side_effect = merge_then_fail
        self.assertEqual(self.advance().state, "WAITING_CI")
        self.assertEqual(self.advance().state, "COMPLETED")
        self.assertEqual(self.events("m2_merge_completed"), 1)

    def test_waiting_ci_without_prior_receipt_is_not_observed(self):
        self.c.db.execute("DELETE FROM m2_ci_receipts"); self.journal.wait_ci(self.env); self.c.db.commit()
        self.transport.merge()
        with self.assertRaises(BoundaryError):
            self.observer.observe(self.env)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM m2_merges"), 0)


class ProvenanceTests(MergeFixture):
    def test_simulated_client_cannot_complete_native_run(self):
        self.c.db.execute("UPDATE m2_runs SET simulated=0"); self.c.db.commit()
        self.transport.merge()
        with self.assertRaises(BoundaryError):
            self.observer.observe(self.env)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM m2_merges"), 0)
        self.assertEqual(self.task_state(), "AWAITING_MERGE")

    def test_native_client_is_stopped_by_closed_gate_before_any_read(self):
        self.transport.simulated = False
        self.transport.merge()
        with self.assertRaises(BoundaryError):
            self.observer.observe(self.env)
        self.assertEqual(self.transport.calls, [])
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM m2_merges"), 0)

    def test_journal_mutations_reject_wrong_provenance(self):
        obs = SimpleNamespace(number=PR, head_sha=HEAD, merge_sha=MERGE, merged_tree=VERIFIED_TREE)
        for call in (self.journal.complete_merge, self.journal.block_unmerged):
            with self.assertRaises(BoundaryError):
                call(self.env, self.profile, obs, simulated=False)
        self.assertEqual(self.task_state(), "AWAITING_MERGE")


if __name__ == "__main__":
    unittest.main()
