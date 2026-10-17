"""M2 journal/transport fault injection. No request leaves this process."""
from dataclasses import replace
import base64
import copy
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock
import urllib.parse

from loopn import BusyController, Controller
from loopn.engineering.ci import CIPolicy, RequiredJob
from loopn.engineering.contracts import BoundaryError, StopObservation
from loopn.engineering.github import GitHubClient, GitHubHTTP, RemoteError, Response
from loopn.engineering.journal import EngineeringJournal
from loopn.engineering.profile import CommitAuthor, RepositoryProfile
from loopn.engineering.publication import Publisher
from loopn.engineering.verification import RecordedVerification, VerificationProfile
from loopn.engineering.workspace import FrozenTree, PathPolicy, SourceFile, freeze_candidate, git_hash
from test_ci import ci_snapshot


BASE = "6" * 40


def profile(repository=101, full_name="fixture/project"):
    return RepositoryProfile(repository, full_name, "trunk", PathPolicy(("src/",)),
        VerificationProfile((("trusted-test-command",),), "sha256:" + "a" * 64),
        CIPolicy((RequiredJob(10, ".github/workflows/verify.yml", "a" * 40, 99, "pull_request", "tests"),)),
        CommitAuthor("Fixture author", "fixture@example.invalid"))


class FakeGitHub:
    """Protocol model with real accepted-effect/lost-response distinctions."""
    simulated = True

    def __init__(self, policy, baseline):
        self.profile = policy
        self.refs = {policy.base_ref: BASE}
        self.commits = {BASE: {"sha": BASE, "tree": {"sha": baseline.tree_sha}, "parents": []}}
        self.blobs, self.prs, self.calls, self.writes = {}, [], [], []
        self.lose_after = None
        self.after_write = None
        self.get_error = False
        self.page_override = None
        self.wrong_repository = False
        self.forge_tree = False

    def request(self, method, path, body=None):
        self.calls.append((method, path, copy.deepcopy(body)))
        parsed = urllib.parse.urlsplit(path)
        suffix = parsed.path.removeprefix("/repos/" + self.profile.full_name)
        if method == "GET":
            if self.get_error:
                raise RemoteError(503)
            if suffix == "":
                return Response(200, {"id": 999 if self.wrong_repository else self.profile.repository_id,
                                      "full_name": self.profile.full_name})
            if suffix.startswith("/git/ref/heads/"):
                branch = suffix.removeprefix("/git/ref/heads/")
                if branch not in self.refs:
                    return Response(404, {})
                return Response(200, {"ref": "refs/heads/" + branch, "object": {"sha": self.refs[branch]}})
            if suffix.startswith("/git/commits/"):
                return Response(200, copy.deepcopy(self.commits[suffix.rsplit("/", 1)[1]]))
            if suffix == "/pulls":
                page = int(urllib.parse.parse_qs(parsed.query)["page"][0])
                rows = self.page_override(page) if self.page_override else self.prs[(page - 1) * 100:page * 100]
                return Response(200, copy.deepcopy(rows))
            if suffix.startswith("/pulls/"):
                number = int(suffix.rsplit("/", 1)[1])
                value = next(copy.deepcopy(pr) for pr in self.prs if pr["number"] == number)
                value["head"]["sha"] = self.refs[value["head"]["ref"]]
                value["base"]["sha"] = self.refs[value["base"]["ref"]]
                return Response(200, value)
            raise AssertionError("unsupported fixture read: " + suffix)
        self.writes.append((method, suffix, copy.deepcopy(body)))
        if method == "POST" and suffix == "/git/blobs":
            data = base64.b64decode(body["content"])
            sha = git_hash("blob", data); self.blobs[sha] = data
            value, kind = {"sha": sha}, "CREATE_BLOB"
        elif method == "POST" and suffix == "/git/trees":
            files = tuple(SourceFile(x["path"], self.blobs[x["sha"]], int(x["mode"], 8)) for x in body["tree"])
            value, kind = {"sha": "f" * 40 if self.forge_tree else FrozenTree(files).tree_sha}, "CREATE_TREE"
        elif method == "POST" and suffix == "/git/commits":
            sha = git_hash("commit", json.dumps(body, sort_keys=True).encode() + str(len(self.commits)).encode())
            self.commits[sha] = {"sha": sha, "tree": {"sha": body["tree"]}, "parents": [{"sha": x} for x in body["parents"]]}
            value, kind = {"sha": sha}, "CREATE_COMMIT"
        elif method == "POST" and suffix == "/git/refs":
            branch = body["ref"].removeprefix("refs/heads/")
            if branch in self.refs:
                raise RemoteError(422)
            self.refs[branch] = body["sha"]
            value, kind = {"ref": body["ref"], "object": {"sha": body["sha"]}}, "CREATE_REF"
        elif method == "PATCH" and suffix.startswith("/git/refs/heads/"):
            self.assert_no_force(body)
            branch = suffix.removeprefix("/git/refs/heads/")
            if self.refs[branch] not in [x["sha"] for x in self.commits[body["sha"]]["parents"]]:
                raise RemoteError(409)
            self.refs[branch] = body["sha"]
            value, kind = {}, "UPDATE_REF"
        elif method == "POST" and suffix == "/pulls":
            number = len(self.prs) + 1
            value = {"number": number, "state": "open", "merged": False, "merged_at": None, "body": body["body"],
                     "head": {"ref": body["head"], "sha": self.refs[body["head"]], "repo": {"id": self.profile.repository_id}},
                     "base": {"ref": body["base"], "sha": self.refs[body["base"]], "repo": {"id": self.profile.repository_id}}}
            self.prs.append(copy.deepcopy(value)); kind = "CREATE_PR"
        else:
            raise AssertionError("unsupported fixture mutation: " + suffix)
        if self.after_write:
            self.after_write(kind)
        if self.lose_after == kind:
            self.lose_after = None
            raise RemoteError(503)
        return Response(201, value)

    @staticmethod
    def assert_no_force(body):
        if body.get("force") is not False:
            raise AssertionError("force-push is forbidden")


class PublicationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-m2-publication-")
        self.root = Path(self.temp.name)
        self.now = [1000.]
        self.c = Controller(self.root / "controller.sqlite", clock=lambda: self.now[0])
        self.journal = EngineeringJournal(self.c)
        self.profile = profile()
        self.project = self.c.project("Reusable fixture", self.profile.repository_id, self.profile.document)
        manifest = {"scope": {"paths": ["src/**"], "network": "none"},
                    "limits": {"max_attempts": 1, "runtime_seconds": 60},
                    "tasks": [{"id": "change", "kind": "code", "depends_on": [], "acceptance": "reviewable bounded change"},
                              {"id": "dependent", "kind": "code", "depends_on": ["change"], "acceptance": "after verified merge"}]}
        self.phase = self.c.phase(self.project, 1, manifest)
        self.c.decide(self.c.request_approval(self.phase, "owner"), "owner", grant=True)
        self.task = next(x["id"] for x in self.c.read("tasks") if x["local_id"] == "change")
        self.env = self.journal.reserve_simulated(self.task, self.profile, base_sha=BASE)
        self.baseline = FrozenTree((SourceFile("src/main.py", b"value = 1\n"), SourceFile("tests/test_guard.py", b"assert True\n")))
        work = self.baseline.export(self.root / "source")
        (work / "src/main.py").write_bytes(b"value = 2\n")
        self.candidate = freeze_candidate(work, envelope=self.env, baseline=self.baseline, policy=self.profile.paths,
            stopped=StopObservation(self.env.attempt_id, self.env.generation, True))
        self.verification = RecordedVerification([0]).verify(self.candidate, self.profile.verification, self.root / "verification")
        self.remote = FakeGitHub(self.profile, self.baseline)
        self.client = GitHubClient(self.profile, self.remote)
        self.publisher = Publisher(self.journal, self.profile, self.client)

    def tearDown(self):
        self.c.close(); self.temp.cleanup()

    def publish(self, **kwargs):
        return self.publisher.publish(self.candidate, self.verification, public_summary=kwargs.get("summary", "Change a bounded source value."))

    def task_state(self):
        return next(x["state"] for x in self.c.read("tasks") if x["id"] == self.task)

    def approve_replacement_phase(self, scope, *, kind="code", extra_limits=None):
        self.c.cancel(self.task)
        self.journal.settle_simulated_cancel(self.env)
        limits = {"max_attempts": 1, "runtime_seconds": 60, **(extra_limits or {})}
        phase = self.c.phase(self.project, 2, {"scope": scope, "limits": limits, "tasks": [
            {"id": "scoped", "kind": kind, "depends_on": [], "acceptance": "only approved paths"}]})
        self.c.decide(self.c.request_approval(phase, "owner"), "owner", grant=True)
        return next(x["id"] for x in self.c.read("tasks") if x["phase_id"] == phase)

    def test_narrow_phase_scope_is_derived_and_enforced_inside_broader_project(self):
        task = self.approve_replacement_phase({"paths": ["src/only/**"], "network": "none"})
        env = self.journal.reserve_simulated(task, self.profile, base_sha=BASE)
        self.assertEqual(env.allowed_paths, ("src/only/",))
        work = self.baseline.export(self.root / "narrow-source")
        (work / "src/only").mkdir(); (work / "src/only/new.py").write_bytes(b"value = 3\n")
        stop = StopObservation(env.attempt_id, env.generation, True)
        with self.assertRaises(BoundaryError):
            freeze_candidate(work, envelope=env, baseline=self.baseline, policy=self.profile.paths, stopped=stop)
        candidate = freeze_candidate(work, envelope=env, baseline=self.baseline,
                                    policy=self.profile.task_paths(env.allowed_paths), stopped=stop)
        verification = RecordedVerification([0]).verify(candidate, self.profile.verification, self.root / "narrow-verification")
        self.publisher.publish(candidate, verification, public_summary="A bounded change inside the approved subdirectory.")
        self.assertEqual(candidate.changed_paths, ("src/only/new.py",))

    def test_phase_scope_outside_project_policy_cannot_be_admitted(self):
        task = self.approve_replacement_phase({"paths": ["outside/**"]})
        with self.assertRaises(BoundaryError):
            self.journal.reserve_simulated(task, self.profile, base_sha=BASE)

    def test_unknown_phase_constraints_and_network_access_are_not_silently_ignored(self):
        task = self.approve_replacement_phase({"paths": ["src/**"], "network": "full"})
        with self.assertRaises(BoundaryError):
            self.journal.reserve_simulated(task, self.profile, base_sha=BASE)

    def test_unknown_phase_limit_is_not_silently_ignored(self):
        task = self.approve_replacement_phase({"paths": ["src/**"]}, extra_limits={"max_changed_bytes": 1})
        with self.assertRaises(BoundaryError):
            self.journal.reserve_simulated(task, self.profile, base_sha=BASE)

    def test_manual_external_phase_task_has_no_engineering_adapter(self):
        task = self.approve_replacement_phase({"paths": ["src/**"]}, kind="manual_external")
        with self.assertRaises(BoundaryError):
            self.journal.reserve_simulated(task, self.profile, base_sha=BASE)

    def test_source_bound_publication_and_replay_have_one_commit_ref_and_pr(self):
        first = self.publish()
        writes = len(self.remote.writes)
        self.assertEqual(self.publish(), first)
        self.assertEqual(len(self.remote.writes), writes)
        self.assertEqual(len(self.remote.prs), 1)
        head = self.remote.refs[self.profile.branch(self.task)]
        self.assertEqual(self.remote.commits[head]["tree"]["sha"], self.candidate.frozen.tree_sha)
        self.assertTrue(all(x["state"] == "CONFIRMED" for x in self.c.read("operations")))
        self.assertEqual(self.task_state(), "ACTIVE")  # CI has not been observed.
        self.assertIn("recorded simulation only", self.remote.prs[0]["body"])

    def test_simulated_receipt_cannot_reach_native_transport(self):
        native = mock.Mock(simulated=False)
        publisher = Publisher(self.journal, self.profile, GitHubClient(self.profile, native))
        with self.assertRaises(BoundaryError):
            publisher.publish(self.candidate, self.verification, public_summary="bounded")
        native.request.assert_not_called()

    def test_native_marked_candidate_cannot_use_fixture_publisher(self):
        with self.assertRaises(BoundaryError):
            self.publisher.publish(replace(self.candidate, simulated=False), self.verification, public_summary="bounded")
        self.assertEqual(self.remote.calls, [])

    def test_verification_profile_tree_and_change_manifest_are_rechecked(self):
        for candidate, receipt in ((self.candidate, replace(self.verification, tree_sha="a" * 40)),
                                    (replace(self.candidate, changed_paths=()), self.verification)):
            with self.assertRaises(BoundaryError):
                self.publisher.publish(candidate, receipt, public_summary="bounded")
        self.assertEqual(self.remote.writes, [])

    def test_spoofed_envelope_or_profile_cannot_bind_another_project(self):
        for env in (replace(self.env, task_id="a" * 32), replace(self.env, repository_id=102)):
            with self.assertRaises(BoundaryError):
                self.journal.bind_publication(env, self.profile)
        with self.assertRaises(BoundaryError):
            self.journal.bind_publication(self.env, replace(self.profile, full_name="fixture/other"))

    def test_wrong_repository_or_advanced_base_prevents_all_writes(self):
        self.remote.wrong_repository = True
        with self.assertRaises(BoundaryError):
            self.publish()
        self.assertEqual(self.remote.writes, [])

    def test_advanced_base_prevents_all_writes(self):
        self.remote.refs[self.profile.base_ref] = "9" * 40
        with self.assertRaises(BoundaryError):
            self.publish()
        self.assertEqual(self.remote.writes, [])

    def test_baseline_tree_must_match_exact_base_commit(self):
        self.remote.commits[BASE]["tree"]["sha"] = "a" * 40
        with self.assertRaises(BoundaryError):
            self.publish()
        self.assertEqual(self.remote.writes, [])

    def test_remote_tree_mismatch_cannot_reach_commit_or_branch(self):
        self.remote.forge_tree = True
        with self.assertRaises(BoundaryError):
            self.publish()
        self.assertFalse(any(suffix in ("/git/commits", "/git/refs", "/pulls") for _, suffix, _ in self.remote.writes))

    def test_lost_commit_response_blocks_without_searching_or_creating_second_commit(self):
        self.remote.lose_after = "CREATE_COMMIT"
        with self.assertRaises(RemoteError):
            self.publish()
        before = len(self.remote.writes)
        self.assertIn("UNKNOWN", [state for _, state in self.publisher.reconcile(self.env)])
        with self.assertRaises(BoundaryError):
            self.publish()
        self.assertEqual(len(self.remote.writes), before)
        self.assertEqual(len(self.remote.commits), 2)
        self.assertEqual(len(self.remote.prs), 0)

    def test_lost_ref_response_is_observed_without_repeating_write(self):
        self.remote.lose_after = "CREATE_REF"
        with self.assertRaises(RemoteError):
            self.publish()
        before = len(self.remote.writes)
        observations = self.publisher.reconcile(self.env)
        self.assertTrue(all(state == "CONFIRMED" for _, state in observations))
        self.assertEqual(len(self.remote.writes), before)
        self.assertEqual(self.task_state(), "BLOCKED")

    def test_missing_ref_after_ambiguous_dispatch_stays_unknown_without_repetition(self):
        self.remote.lose_after = "CREATE_REF"
        with self.assertRaises(RemoteError):
            self.publish()
        del self.remote.refs[self.profile.branch(self.task)]
        writes = len(self.remote.writes)
        self.assertIn("UNKNOWN", [state for _, state in self.publisher.reconcile(self.env)])
        self.assertEqual(len(self.remote.writes), writes)

    def test_lost_pr_response_preserves_one_pr_and_reconciles_after_restart(self):
        self.remote.lose_after = "CREATE_PR"
        with self.assertRaises(RemoteError):
            self.publish()
        writes = len(self.remote.writes)
        self.c.close()
        self.c = Controller(self.root / "controller.sqlite", clock=lambda: self.now[0])
        self.journal = EngineeringJournal(self.c)
        self.publisher = Publisher(self.journal, self.profile, self.client)
        observed = self.publisher.reconcile(self.env)
        self.assertTrue(all(state == "CONFIRMED" for _, state in observed))
        self.assertEqual(len(self.remote.prs), 1)
        self.assertEqual(len(self.remote.writes), writes)
        self.assertEqual(self.c.read("phases")[0]["state"], "PAUSED_RECOVERY")
        with self.assertRaises(BoundaryError):
            self.publish()

    def test_new_writes_stop_if_cancelled_between_object_uploads(self):
        def cancel(kind):
            if kind == "CREATE_BLOB":
                self.c.cancel(self.task)
        self.remote.after_write = cancel
        with self.assertRaises(BoundaryError):
            self.publish()
        self.assertEqual(len(self.remote.writes), 1)
        self.assertEqual(self.task_state(), "STOPPING")

    def test_cancel_while_pr_write_lands_preserves_remote_object(self):
        def cancel(kind):
            if kind == "CREATE_PR":
                self.c.cancel(self.task)
        self.remote.after_write = cancel
        self.publish()
        self.assertEqual(self.task_state(), "STOPPING")
        self.journal.settle_simulated_cancel(self.env)
        self.assertEqual(self.task_state(), "CANCELLED")
        self.assertEqual(len(self.remote.prs), 1)

    def test_policy_expiry_before_next_write_is_not_waived(self):
        def expire(kind):
            if kind == "CREATE_BLOB":
                self.now[0] += 8 * 86400
        self.remote.after_write = expire
        with self.assertRaises(BoundaryError):
            self.publish()
        self.assertEqual(len(self.remote.writes), 1)

    def test_exact_ci_readiness_keeps_global_slot_and_does_not_complete_dependency(self):
        number, head = self.publish()
        snapshot = ci_snapshot(head=head, base=BASE, pr=number, now=self.now[0])
        receipt = self.publisher.review_ready(self.env, snapshot)
        self.assertEqual(receipt.revision.head_sha, head)
        self.assertEqual(self.task_state(), "AWAITING_MERGE")
        self.assertEqual(self.c.db.execute("SELECT COUNT(*) FROM m2_slot").fetchone()[0], 1)
        dependent = next(x["id"] for x in self.c.read("tasks") if x["local_id"] == "dependent")
        with self.assertRaises(BusyController):
            self.journal.reserve_simulated(dependent, self.profile, base_sha=BASE)

    def test_ci_readiness_rereads_head_and_base_instead_of_trusting_old_snapshot(self):
        number, head = self.publish()
        snapshot = ci_snapshot(head=head, base=BASE, pr=number)
        self.remote.refs[self.profile.branch(self.task)] = "9" * 40
        with self.assertRaises(BoundaryError):
            self.publisher.review_ready(self.env, snapshot)
        self.assertEqual(self.task_state(), "BLOCKED")

    def test_incomplete_ci_and_auth_error_never_make_task_ready(self):
        number, head = self.publish()
        snapshot = replace(ci_snapshot(head=head, base=BASE, pr=number), complete=False)
        with self.assertRaises(BoundaryError):
            self.publisher.review_ready(self.env, snapshot)
        self.assertNotEqual(self.task_state(), "AWAITING_MERGE")

    def test_ci_read_retry_refreshes_observation_without_another_code_attempt(self):
        number, head = self.publish()
        snapshot = ci_snapshot(head=head, base=BASE, pr=number)
        self.publisher.review_ready(self.env, snapshot)
        self.assertIsNotNone(self.journal.current_readiness(self.env, self.profile))
        writes = len(self.remote.writes)
        self.remote.get_error = True
        with self.assertRaises(RemoteError):
            self.publisher.review_ready(self.env, snapshot)
        self.assertIsNone(self.journal.current_readiness(self.env, self.profile))
        self.remote.get_error = False
        self.publisher.review_ready(self.env, snapshot)
        self.assertIsNotNone(self.journal.current_readiness(self.env, self.profile))
        self.assertEqual(len(self.c.read("attempts")), 1)
        self.assertEqual(len(self.remote.writes), writes)

    def test_stale_saved_readiness_is_not_current_green(self):
        number, head = self.publish()
        self.publisher.review_ready(self.env, ci_snapshot(head=head, base=BASE, pr=number))
        self.now[0] += self.profile.ci.max_age_seconds + 1
        self.assertIsNone(self.journal.current_readiness(self.env, self.profile))

    def test_readiness_after_restart_requires_reconciliation_and_fresh_authority(self):
        number, head = self.publish()
        self.publisher.review_ready(self.env, ci_snapshot(head=head, base=BASE, pr=number))
        self.c.close()
        self.c = Controller(self.root / "controller.sqlite", clock=lambda: self.now[0])
        self.journal = EngineeringJournal(self.c)
        self.assertIsNone(self.journal.current_readiness(self.env, self.profile))
        self.assertEqual(self.c.db.execute("SELECT stage FROM m2_runs").fetchone()[0], "RECONCILING")
        self.assertEqual(self.c.db.execute("SELECT COUNT(*) FROM m2_slot").fetchone()[0], 1)

    def test_old_backup_does_not_repeat_publication_that_happened_after_snapshot(self):
        backup = self.root / "old-backup.sqlite"
        self.c.backup(backup)
        self.publish()
        writes = len(self.remote.writes)
        self.c.close()
        self.c = Controller(backup, clock=lambda: self.now[0])
        journal = EngineeringJournal(self.c)
        publisher = Publisher(journal, self.profile, self.client)
        publisher.reconcile(self.env)
        with self.assertRaises(BoundaryError):
            publisher.publish(self.candidate, self.verification, public_summary="Change a bounded source value.")
        self.assertEqual(len(self.remote.writes), writes)
        self.assertEqual(len(self.remote.prs), 1)
        self.assertEqual(self.c.read("phases")[0]["state"], "PAUSED_RECOVERY")

    def test_global_slot_covers_a_second_registered_project(self):
        other = profile(202, "second/project")
        project_id = self.c.project("Another reusable project", 202, other.document)
        phase = self.c.phase(project_id, 1, {"scope": {"paths": ["src/**"]},
            "limits": {"max_attempts": 1, "runtime_seconds": 60}, "tasks": [
                {"id": "change", "kind": "code", "depends_on": [], "acceptance": "other repository"}]})
        self.c.decide(self.c.request_approval(phase, "owner"), "owner", grant=True)
        task_id = next(x["id"] for x in self.c.read("tasks") if x["phase_id"] == phase)
        with self.assertRaises(BusyController):
            self.journal.reserve_simulated(task_id, other, base_sha=BASE)
        self.assertNotEqual(self.profile.branch(self.task), other.branch(task_id))

    def test_prepared_intent_can_cancel_only_before_dispatch_in_same_generation(self):
        op = self.journal.intent(self.env, self.profile, "CREATE_REF", {"branch": self.profile.branch(self.task), "sha": "a" * 40})
        self.c.cancel(self.task)
        self.journal.abort_prepared(op)
        self.journal.settle_simulated_cancel(self.env)
        self.assertEqual(self.task_state(), "CANCELLED")
        self.assertEqual(self.remote.writes, [])

    def test_unknown_dispatch_cannot_be_cancelled_as_never_sent(self):
        op = self.journal.intent(self.env, self.profile, "CREATE_REF", {"branch": self.profile.branch(self.task), "sha": "a" * 40})
        self.journal.begin_dispatch(op)
        self.journal.unknown(op)
        self.c.cancel(self.task)
        with self.assertRaises(BoundaryError):
            self.journal.abort_prepared(op)
        with self.assertRaises(BoundaryError):
            self.journal.settle_simulated_cancel(self.env)

    def test_restart_after_intent_or_dispatch_never_replays_write(self):
        op = self.journal.intent(self.env, self.profile, "CREATE_REF", {"branch": self.profile.branch(self.task), "sha": "a" * 40})
        self.journal.begin_dispatch(op)
        self.c.close()
        self.c = Controller(self.root / "controller.sqlite", clock=lambda: self.now[0])
        journal = EngineeringJournal(self.c)
        self.assertEqual(journal.operation(op)["state"], "UNKNOWN")
        with self.assertRaises(BoundaryError):
            journal.begin_dispatch(op)
        self.assertEqual(self.remote.writes, [])

    def test_approval_policy_change_cannot_dispatch_new_effect(self):
        op = self.journal.intent(self.env, self.profile, "CREATE_REF", {"branch": self.profile.branch(self.task), "sha": "a" * 40})
        self.c.change_policy(self.project, {"changed": True})
        with self.assertRaises(BoundaryError):
            self.journal.begin_dispatch(op)

    def test_durable_intent_and_outbox_rollback_together_on_write_failure(self):
        self.c.db.executescript("""CREATE TEMP TRIGGER fail_m2_intent BEFORE INSERT ON events
            WHEN NEW.action='m2_intent' BEGIN SELECT RAISE(ABORT,'synthetic storage failure'); END;""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.journal.intent(self.env, self.profile, "CREATE_REF", {"branch": "fixture"})
        self.assertEqual(self.c.read("operations"), [])
        self.assertEqual(self.c.read("outbox"), [])

    def test_closed_or_merged_lineage_never_opens_a_replacement_pr(self):
        self.publish()
        writes = len(self.remote.writes)
        self.remote.prs[0]["state"] = "closed"
        with self.assertRaises(BoundaryError):
            self.publish()
        self.assertEqual(len(self.remote.prs), 1)
        self.assertEqual(len(self.remote.writes), writes)

    def test_duplicate_closed_and_open_matches_block_instead_of_selecting_one(self):
        self.publish()
        self.remote.prs.append({**copy.deepcopy(self.remote.prs[0]), "number": 2, "state": "closed"})
        with self.assertRaises(BoundaryError):
            self.client.pull_requests(self.profile.branch(self.task))

    def test_pr_discovery_reads_all_pages_and_includes_closed_records(self):
        self.publish()
        wanted = copy.deepcopy(self.remote.prs[0]); wanted["state"] = "closed"
        unrelated = {**copy.deepcopy(wanted), "head": {"ref": "unrelated", "repo": {"id": 202}}}
        self.remote.page_override = lambda page: [unrelated] * 100 if page == 1 else ([wanted] if page == 2 else [])
        rows = self.client.pull_requests(self.profile.branch(self.task))
        self.assertEqual(rows, [wanted])
        self.assertTrue(any("state=all" in path and "page=2" in path for method, path, _ in self.remote.calls))

    def test_pagination_exhaustion_does_not_claim_no_existing_pr(self):
        unrelated = {"head": {"ref": "other", "repo": {"id": 202}}, "base": {"ref": "trunk", "repo": {"id": 202}}}
        self.remote.page_override = lambda page: [unrelated] * 100
        with self.assertRaises(BoundaryError):
            self.client.pull_requests(self.profile.branch(self.task))

    def test_malformed_pr_identity_cannot_be_treated_as_no_matching_pr(self):
        self.remote.page_override = lambda page: [{"head": {"ref": "x", "repo": None},
                                                   "base": {"ref": "trunk", "repo": {"id": 101}}}]
        with self.assertRaises(BoundaryError):
            self.client.pull_requests(self.profile.branch(self.task))

    def test_branch_lineage_does_not_change_with_attempt_display_or_project_names(self):
        self.assertEqual(self.profile.branch(self.task), self.profile.branch(replace(self.env, attempt_id="a" * 32).task_id))
        self.assertNotEqual(self.profile.branch(self.task), self.profile.branch("a" * 32))
        self.assertEqual(profile(202, "other/project").base_ref, "trunk")

    def test_public_summary_redacts_recognizable_credentials_before_journaling(self):
        secret = "ghp_" + "x" * 30
        self.publish(summary="Bounded change. " + secret)
        self.assertNotIn(secret, repr(self.c.read("events")))
        self.assertNotIn(secret, repr([row[0] for row in self.c.db.execute("SELECT request FROM m2_requests")]))
        self.assertNotIn(secret, repr([row[0] for row in self.c.db.execute("SELECT public_summary FROM m2_plans")]))
        self.assertNotIn(secret, self.remote.prs[0]["body"])

    def test_commit_author_is_profile_bound_and_does_not_use_ambient_identity(self):
        with mock.patch.dict(os.environ, {"GIT_AUTHOR_NAME": "untrusted ambient value", "GIT_AUTHOR_EMAIL": "untrusted@invalid"}):
            self.publish()
        request = next(body for _, suffix, body in self.remote.writes if suffix == "/git/commits")
        self.assertEqual(request["author"], self.profile.author.__dict__)
        self.assertNotEqual(self.profile.identity, replace(self.profile, author=CommitAuthor("Other", "other@example.invalid")).identity)
        self.assertNotIn("Co-authored-by", request["message"])

    def test_invalid_commit_identity_is_not_accepted(self):
        for name, email in (("Bad\nName", "fixture@example.invalid"), ("Good", "not an email")):
            with self.assertRaises(BoundaryError):
                CommitAuthor(name, email)

    def test_live_m1_fake_attempt_cannot_become_real_m2_authority(self):
        # Existing M1 fake operation kinds cannot bypass the M2 allowlist.
        with self.assertRaises(BoundaryError):
            self.journal.intent(self.env, self.profile, "MERGE", {})
        with self.assertRaises(BoundaryError):
            self.client.write("PUT", "/pulls/1/merge", {})
        with self.assertRaises(BoundaryError):
            self.client.write("PATCH", "/git/refs/heads/fixture", {"force": True})


class HTTPBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.profile = profile()
        self.token = "SYNTHETIC-TOKEN-NOT-A-REAL-CREDENTIAL"
        self.provider = mock.Mock(return_value=self.token)
        self.http = GitHubHTTP(self.profile, self.provider)

    def test_constructor_does_not_read_or_cache_credentials(self):
        self.provider.assert_not_called()
        self.assertNotIn(self.token, repr(self.http.__dict__))

    def test_token_supplier_failure_does_not_surface_its_secret_exception(self):
        self.provider.side_effect = RuntimeError(self.token)
        with self.assertRaises(BoundaryError) as caught:
            self.http.request("GET", "/repos/fixture/project")
        self.assertNotIn(self.token, str(caught.exception))

    def test_native_write_merge_admin_and_cross_repository_routes_never_request_token(self):
        for method, path in (("POST", "/repos/fixture/project/pulls"), ("PUT", "/repos/fixture/project/pulls/1/merge"),
                             ("GET", "/repos/fixture/other/pulls"), ("GET", "https://host.invalid/repos/fixture/project/pulls"),
                             ("GET", "/repos/fixture/project/../other/pulls"), ("GET", "/repos/fixture/project/actions/secrets")):
            with self.assertRaises(BoundaryError):
                self.http.request(method, path, {})
        self.provider.assert_not_called()

    def test_native_reader_uses_scoped_https_and_keeps_token_out_of_result(self):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.read.side_effect = [b'{"id":101,"full_name":"fixture/project"}', b'']
        self.http.opener = mock.Mock()
        self.http.opener.open.return_value = response
        client = GitHubClient(self.profile, self.http)
        self.assertEqual(client.repository()["id"], 101)
        request = self.http.opener.open.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.github.com/repos/fixture/project")
        self.assertEqual(request.headers["Authorization"], "Bearer " + self.token)
        self.assertNotIn(self.token, repr(client.repository) + repr(self.http.__dict__))

    def test_redirect_and_raw_provider_error_do_not_disclose_authentication(self):
        import urllib.error
        self.http.opener = mock.Mock()
        self.http.opener.open.side_effect = urllib.error.HTTPError("https://api.github.com", 403, self.token, {}, io.BytesIO(self.token.encode()))
        with self.assertRaises(RemoteError) as raised:
            self.http.request("GET", "/repos/fixture/project")
        self.assertEqual(raised.exception.status, 403)
        self.assertNotIn(self.token, str(raised.exception))

    def test_http_response_bound_and_unsafe_token_fail_closed(self):
        response = mock.MagicMock(); response.__enter__.return_value = response
        response.status = 200; response.read.return_value = b"x" * 65536
        self.http.opener = mock.Mock(); self.http.opener.open.return_value = response
        with self.assertRaises(RemoteError):
            self.http.request("GET", "/repos/fixture/project")
        self.provider.return_value = "unsafe\nheader"
        with self.assertRaises(BoundaryError):
            self.http.request("GET", "/repos/fixture/project")

    def test_redirect_handler_refuses_cross_origin_following(self):
        from loopn.engineering.github import _NoRedirect
        with self.assertRaises(RemoteError):
            _NoRedirect().redirect_request(None, None, 302, "redirect", {}, "https://other.invalid/")


if __name__ == "__main__":
    unittest.main()
