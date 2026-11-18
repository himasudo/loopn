"""Store tests: manifests, approvals, leases and fences, operations, verdicts, backup."""
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from loopn import (BusyController, Cancelled, Conflict, InvalidManifest, InvalidPolicy, StaleFence, Store,
                   validate_manifest, validate_policy)
from loopn.store import CI_TIMEOUT_MINUTES, NOTE_END, RATE_LIMIT_NOTE, ci_timeout_seconds


def manifest(max_attempts=1):
    return {
        "scope": {"paths": ["src/**"]},
        "limits": {"max_attempts": max_attempts, "runtime_seconds": 60},
        "tasks": [
            {"id": "first", "kind": "code", "depends_on": [], "acceptance": "add a function"},
            {"id": "second", "kind": "code", "depends_on": ["first"], "acceptance": "use the function"},
        ],
    }


def policy(**extra):
    return {"remote": "/nonexistent/remote.git", "base": "main", "test_command": ["true"], **extra}


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-store-")
        self.path = Path(self.temp.name) / "loopn.sqlite"
        self.now = [1000.0]
        self.store = Store(self.path, clock=lambda: self.now[0])

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def approve(self, repository="acme/widgets", max_attempts=1):
        project = self.store.project("Widgets", repository, policy())
        phase = self.store.phase(project, 1, manifest(max_attempts))
        nonce = self.store.request_approval(phase, "owner")
        self.assertEqual(self.store.decide(nonce, "owner", grant=True), "GRANTED")
        return project, phase

    def task(self, local_id):
        return next(t for t in self.store.read("tasks") if t["local_id"] == local_id)


class ManifestAndPolicyTests(unittest.TestCase):
    def test_dependency_cycle(self):
        m = manifest()
        m["tasks"][0]["depends_on"] = ["second"]
        with self.assertRaises(InvalidManifest):
            validate_manifest(m)

    def test_unknown_dependency_and_duplicate_ids(self):
        m = manifest()
        m["tasks"][1]["depends_on"] = ["missing"]
        with self.assertRaises(InvalidManifest):
            validate_manifest(m)
        m = manifest()
        m["tasks"][1]["id"] = "first"
        with self.assertRaises(InvalidManifest):
            validate_manifest(m)

    def test_extra_fields_and_unbounded_limits(self):
        for change in (lambda m: m.update(extra=1),
                       lambda m: m["tasks"][0].update(shell="rm -rf /"),
                       lambda m: m["limits"].update(max_attempts=4),
                       lambda m: m["limits"].update(runtime_seconds=3601),
                       lambda m: m["tasks"][0].update(kind="deploy")):
            m = manifest()
            change(m)
            with self.assertRaises(InvalidManifest):
                validate_manifest(m)

    def test_policy_defaults_and_rejections(self):
        full = validate_policy(policy())
        self.assertIn(".github/**", full["protected"])
        self.assertEqual(full["required_checks"], [])
        for bad in (policy(test_command="pytest"), policy(test_command=[]), policy(unknown=1),
                    policy(base="--upload-pack=x"), policy(max_files=0),
                    policy(author={"name": "a<b", "email": ""}), {"base": "main", "test_command": ["true"]}):
            with self.assertRaises(InvalidPolicy):
                validate_policy(bad)


class CiTimeoutSetting(unittest.TestCase):
    def test_without_the_setting_the_policy_is_what_it_was_and_the_wait_has_a_limit_of_two_hours(self):
        full = validate_policy(policy())
        self.assertNotIn("ci_timeout_minutes", full)         # not added, so the policy keeps the hash it had
        self.assertEqual(CI_TIMEOUT_MINUTES, 120)
        self.assertEqual(ci_timeout_seconds(full), 7200)

    def test_a_whole_number_of_minutes_from_one_to_a_day_is_taken_as_given(self):
        for minutes in (1, 90, 1440):
            with self.subTest(minutes=minutes):
                full = validate_policy(policy(ci_timeout_minutes=minutes))
                self.assertEqual(full["ci_timeout_minutes"], minutes)
                self.assertEqual(ci_timeout_seconds(full), 60 * minutes)

    def test_anything_else_is_refused(self):
        for bad in (0, -5, 1441, 1.5, "60", True, None, [60], {"minutes": 60}):
            with self.subTest(value=bad), self.assertRaises(InvalidPolicy):
                validate_policy(policy(ci_timeout_minutes=bad))

    def test_setting_it_changes_the_policys_hash(self):
        with tempfile.TemporaryDirectory() as folder:
            store = Store(Path(folder) / "loopn.sqlite")
            try:
                plain = store.project("A", "acme/a", policy())
                longer = store.project("B", "acme/b", policy(ci_timeout_minutes=240))
                row = {r["id"]: r for r in store.read("projects")}
                self.assertNotEqual(row[plain]["policy_hash"], row[longer]["policy_hash"])
            finally:
                store.close()


class ApprovalTests(StoreCase):
    def test_approval_materializes_tasks_once(self):
        project = self.store.project("Widgets", "acme/widgets", policy())
        phase = self.store.phase(project, 1, manifest())
        nonce = self.store.request_approval(phase, "owner")
        self.assertEqual(self.store.read("tasks"), [])
        self.store.decide(nonce, "owner", grant=True)
        self.store.decide(nonce, "owner", grant=True)
        self.assertEqual(len(self.store.read("tasks")), 2)
        with self.assertRaises(Conflict):
            self.store.decide(nonce, "owner", grant=False)

    def test_approving_in_one_step_records_the_request_and_its_grant(self):
        project = self.store.project("Widgets", "acme/widgets", policy())
        phase = self.store.phase(project, 1, manifest())
        self.assertEqual(self.store.approve(phase, "loopn:autonomy"), "GRANTED")
        self.assertEqual([(a["principal"], a["state"]) for a in self.store.read("approvals")],
                         [("loopn:autonomy", "GRANTED")])
        self.assertEqual([e["action"] for e in self.store.read("events") if e["entity"] == "approval"],
                         ["requested", "granted"])
        self.assertEqual(len(self.store.read("tasks")), 2)

    def test_approving_in_one_step_leaves_no_request_behind_when_the_grant_does_not_happen(self):
        # A controller can die between asking and deciding. Asked on its own, the request stays requested for good
        # and the restart makes a second one; in one transaction there is nothing to find and nothing to repeat.
        project = self.store.project("Widgets", "acme/widgets", policy())
        phase = self.store.phase(project, 1, manifest())
        with mock.patch.object(Store, "_decide", side_effect=Conflict("stopped here")):
            with self.assertRaises(Conflict):
                self.store.approve(phase, "loopn:autonomy")
        self.assertEqual(self.store.read("approvals"), [])
        self.assertEqual([e for e in self.store.read("events") if e["entity"] == "approval"], [])
        self.assertEqual(self.store.approve(phase, "loopn:autonomy"), "GRANTED")
        self.assertEqual(len(self.store.read("approvals")), 1)

    def test_wrong_principal_and_expiry(self):
        project = self.store.project("Widgets", "acme/widgets", policy())
        phase = self.store.phase(project, 1, manifest())
        nonce = self.store.request_approval(phase, "owner", ttl=10)
        with self.assertRaises(Conflict):
            self.store.decide(nonce, "someone-else", grant=True)
        self.now[0] += 11
        with self.assertRaises(Conflict):
            self.store.decide(nonce, "owner", grant=True)

    def test_reject_materializes_nothing(self):
        project = self.store.project("Widgets", "acme/widgets", policy())
        phase = self.store.phase(project, 1, manifest())
        self.store.decide(self.store.request_approval(phase, "owner"), "owner", grant=False)
        self.assertEqual(self.store.read("tasks"), [])

    def test_policy_change_invalidates_pending_approval_and_queued_work(self):
        project = self.store.project("Widgets", "acme/widgets", policy())
        phase = self.store.phase(project, 1, manifest())
        nonce = self.store.request_approval(phase, "owner")
        self.store.change_policy(project, policy(max_files=5))
        with self.assertRaises(Conflict):
            self.store.decide(nonce, "owner", grant=True)
        project2, _ = self.approve("acme/other")
        self.store.change_policy(project2, policy(max_files=5))
        self.assertIsNone(self.store.claim("w"))
        self.assertEqual(self.task("first")["state"], "BLOCKED")

    def test_new_phase_supersedes_old_one(self):
        project, _ = self.approve()
        self.store.phase(project, 2, manifest())
        self.assertEqual(self.task("first")["state"], "BLOCKED")
        with self.assertRaises(Conflict):
            self.store.phase(project, 2, manifest())

    def test_authorization_expires(self):
        self.approve()
        self.now[0] += 7 * 86400 + 1
        self.assertIsNone(self.store.claim("w"))

    def test_repository_is_unique(self):
        self.store.project("Widgets", "acme/widgets", policy())
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.project("Again", "acme/widgets", policy())
        with self.assertRaises(ValueError):
            self.store.project("Bad", "no-slash", policy())


class AttemptTests(StoreCase):
    def test_claim_respects_dependencies_and_one_attempt_per_project(self):
        self.approve()
        attempt = self.store.claim("w")
        self.assertEqual(self.store.context(attempt["id"])["local_id"], "first")
        self.assertIsNone(self.store.claim("w2"))  # lease is live, dependency not done
        self.store.advance(attempt["id"], attempt["fence"], "WORKSPACE", base_sha="b" * 40)
        self.store.complete(attempt["id"], attempt["fence"], "m" * 40)
        self.assertEqual(self.task("first")["state"], "COMPLETED")
        second = self.store.claim("w")
        self.assertEqual(self.store.context(second["id"])["local_id"], "second")

    def test_two_projects_run_independently(self):
        self.approve("acme/one")
        self.approve("acme/two")
        first, second = self.store.claim("w"), self.store.claim("w")
        self.assertNotEqual(first["project_id"], second["project_id"])
        self.assertIsNone(self.store.claim("w"))

    def test_expired_lease_is_taken_over_and_old_fence_is_refused(self):
        self.approve()
        old = self.store.claim("crashed-worker", ttl=60)
        self.store.advance(old["id"], old["fence"], "WORKSPACE", base_sha="b" * 40, ttl=60)
        self.now[0] += 61
        new = self.store.claim("new-worker", ttl=60)
        self.assertEqual(new["id"], old["id"])
        self.assertEqual(new["stage"], "WORKSPACE")
        self.assertGreater(new["fence"], old["fence"])
        for stale_write in (lambda: self.store.advance(old["id"], old["fence"], "FROZEN", tree_sha="t" * 40),
                            lambda: self.store.heartbeat(old["id"], old["fence"]),
                            lambda: self.store.intent(old["id"], old["fence"], "k", "PUSH", {}),
                            lambda: self.store.complete(old["id"], old["fence"], "m" * 40),
                            lambda: self.store.fail(old["id"], old["fence"], "late failure")):
            with self.assertRaises(StaleFence):
                stale_write()
        # The stale holder changed nothing, and the valid holder is not blocked by it.
        self.store.advance(new["id"], new["fence"], "FROZEN", tree_sha="t" * 40)
        self.assertEqual(self.store.read("attempts")[0]["stage"], "FROZEN")
        self.assertEqual(self.task("first")["state"], "ACTIVE")

    def test_heartbeat_keeps_the_lease(self):
        self.approve()
        attempt = self.store.claim("w", ttl=60)
        self.now[0] += 50
        self.store.heartbeat(attempt["id"], attempt["fence"], ttl=60)
        self.now[0] += 50
        self.assertIsNone(self.store.claim("other"))

    def test_release_makes_attempt_claimable_after_delay(self):
        self.approve()
        attempt = self.store.claim("w")
        self.store.release(attempt["id"], attempt["fence"], retry_in=15)
        self.assertIsNone(self.store.claim("w"))
        self.now[0] += 15
        self.assertEqual(self.store.claim("w")["id"], attempt["id"])

    def test_failure_requeues_until_attempts_are_used(self):
        self.approve(max_attempts=2)
        first = self.store.claim("w")
        self.assertEqual(self.store.fail(first["id"], first["fence"], "tests failed"), "QUEUED")
        second = self.store.claim("w")
        self.assertEqual(second["n"], 2)
        self.assertEqual(self.store.fail(second["id"], second["fence"], "tests failed"), "BLOCKED")
        self.assertEqual(self.task("first")["reason"], "tests failed")
        self.assertIsNone(self.store.claim("w"))

    def test_adapter_failure_does_not_consume_an_attempt(self):
        self.approve(max_attempts=1)
        attempt = self.store.claim("w")
        self.store.fail(attempt["id"], attempt["fence"], "quota", consume=False, retry=False)
        self.assertEqual(self.task("first")["attempts_used"], 0)
        self.assertEqual(self.task("first")["state"], "BLOCKED")

    def test_cancel_active_task_stops_the_attempt(self):
        self.approve()
        attempt = self.store.claim("w")
        self.assertEqual(self.store.cancel(self.task("first")["id"]), "STOPPING")
        with self.assertRaises(Cancelled):
            self.store.advance(attempt["id"], attempt["fence"], "WORKSPACE")
        self.assertEqual(self.store.fail(attempt["id"], attempt["fence"], "x"), "CANCELLED")
        self.assertEqual(self.task("first")["state"], "CANCELLED")

    def test_cancel_queued_task_is_terminal(self):
        self.approve()
        self.assertEqual(self.store.cancel(self.task("first")["id"]), "CANCELLED")
        self.assertIsNone(self.store.claim("w"))

    def test_resume_after_authorization_loss_blocks_the_task(self):
        project, _ = self.approve()
        self.store.claim("w", ttl=60)
        self.store.change_policy(project, policy(max_files=5))
        self.now[0] += 61
        self.assertIsNone(self.store.claim("w"))
        self.assertEqual(self.task("first")["state"], "BLOCKED")

    def test_unknown_stage_or_field_is_rejected(self):
        self.approve()
        attempt = self.store.claim("w")
        with self.assertRaises(ValueError):
            self.store.advance(attempt["id"], attempt["fence"], "MERGED")
        with self.assertRaises(ValueError):
            self.store.advance(attempt["id"], attempt["fence"], "WORKSPACE", state="DONE")


class OutcomeTests(StoreCase):
    """What became of each agent's attempts, for routing and for the status view."""

    def setUp(self):
        super().setUp()
        self.projects = 0

    def attempt(self, agent, ended, *, claimed_only=False):
        """One attempt by `agent` in a project of its own. `ended` is None for a merge, or the reason it failed."""
        self.projects += 1
        repository = "acme/p%d" % self.projects
        project = self.store.project("P%d" % self.projects, repository, policy())
        phase = self.store.phase(project, 1, {"scope": {"paths": ["src/**"]},
                                              "limits": {"max_attempts": 1, "runtime_seconds": 60},
                                              "tasks": [{"id": "t", "kind": "code", "depends_on": [], "acceptance": "x"}]})
        self.store.decide(self.store.request_approval(phase, "owner"), "owner", grant=True)
        claimed = self.store.claim("w")
        if agent is not None:
            self.store.advance(claimed["id"], claimed["fence"], "WORKSPACE", adapter=agent, base_sha="b" * 40)
        self.now[0] += 1
        if claimed_only:
            return claimed
        if ended is None:
            self.store.complete(claimed["id"], claimed["fence"], "m" * 40)
        else:
            self.store.fail(claimed["id"], claimed["fence"], ended)
        return claimed

    def test_a_merge_and_every_rejection_of_the_work_count(self):
        self.attempt("claude", None)
        for reason in ("verification: tests failed (exit 1)", "CI on 0123456789ab: lint failed",
                       "agent timeout after 600s", "workspace rejected: unsupported file type: src/x",
                       "verification: no changes"):
            self.attempt("claude", reason)
        self.assertEqual(self.store.agent_outcomes(), {"claude": {"judged": 6, "merged": 1}})

    def test_attempts_that_say_nothing_about_the_agent_do_not_count(self):
        for reason in ("pull request head changed after verification", "pull request closed without merge",
                       "acceptance tests are required but missing", "unknown stage X", "", "cancelled by owner",
                       "no result from CI within 120 minutes of the push: waiting for check: ci; "
                       "the pull request is still open"):
            self.attempt("claude", reason)
        self.attempt(None, "verification: no changes")                 # nobody had been chosen yet
        self.attempt("claude", None, claimed_only=True)                 # still running
        self.assertEqual(self.store.agent_outcomes(), {})

    def test_a_cancelled_attempt_is_not_counted(self):
        claimed = self.attempt("claude", None, claimed_only=True)
        self.store.cancel(claimed["task_id"])
        self.assertEqual(self.store.fail(claimed["id"], claimed["fence"], "verification: no changes"), "CANCELLED")
        self.assertEqual(self.store.agent_outcomes(), {})

    def test_an_attempt_that_went_back_to_be_routed_again_is_not_counted(self):
        claimed = self.attempt("claude", None, claimed_only=True)
        self.store.agent_unavailable(claimed["id"], claimed["fence"], "claude", "quota_exhausted", 5000.0)
        self.assertEqual(self.store.agent_outcomes(), {})

    def test_each_agent_has_its_own_record(self):
        self.attempt("claude", None)
        self.attempt("codex", "verification: tests failed (exit 1)")
        self.attempt("codex", None)
        self.attempt("codex", None)
        self.assertEqual(self.store.agent_outcomes(),
                         {"claude": {"judged": 1, "merged": 1}, "codex": {"judged": 3, "merged": 2}})

    def test_the_window_keeps_each_agents_latest_judged_attempts(self):
        for _ in range(3):
            self.attempt("claude", "verification: no changes")
        self.attempt("claude", "pull request closed without merge")    # not judged: takes no place in the window
        self.attempt("claude", None)
        self.attempt("claude", None)
        self.attempt("codex", "verification: no changes")
        self.assertEqual(self.store.agent_outcomes()["claude"], {"judged": 5, "merged": 2})
        self.assertEqual(self.store.agent_outcomes(4)["claude"], {"judged": 4, "merged": 2})
        self.assertEqual(self.store.agent_outcomes(2)["claude"], {"judged": 2, "merged": 2})
        self.assertEqual(self.store.agent_outcomes(2)["codex"], {"judged": 1, "merged": 0})


class StageTimeTests(StoreCase):
    def test_the_time_an_attempt_reached_a_stage_comes_from_the_event_that_recorded_it(self):
        self.approve()
        attempt = self.store.claim("w")
        self.assertIsNone(self.store.stage_since(attempt["id"], "PUBLISHED"))
        self.now[0] += 10
        self.store.advance(attempt["id"], attempt["fence"], "WORKSPACE", adapter="mock", base_sha="b" * 40)
        self.now[0] += 10
        self.store.advance(attempt["id"], attempt["fence"], "PUBLISHED", commit_sha="c" * 40, branch="x", pr_number=1)
        self.now[0] += 500
        self.store.release(attempt["id"], attempt["fence"], retry_in=0)       # waiting does not move it
        self.assertEqual(self.store.stage_since(attempt["id"], "WORKSPACE"), 1010.0)
        self.assertEqual(self.store.stage_since(attempt["id"], "PUBLISHED"), 1020.0)
        self.assertIsNone(self.store.stage_since(attempt["id"], "CI_GREEN"))

    def test_it_is_the_latest_time_and_it_belongs_to_the_attempt(self):
        self.approve(max_attempts=2)
        first = self.store.claim("w")
        self.store.advance(first["id"], first["fence"], "VERIFIED", base_sha="b" * 40, tree_sha="t" * 40)
        self.now[0] += 5
        self.store.advance(first["id"], first["fence"], "VERIFIED")                 # reached again: the time starts over
        self.assertEqual(self.store.stage_since(first["id"], "VERIFIED"), 1005.0)
        self.assertIsNone(self.store.stage_since("someone-elses", "VERIFIED"))
        self.store.fail(first["id"], first["fence"], "verification: no")
        self.now[0] += 5
        second = self.store.claim("w")
        self.assertIsNone(self.store.stage_since(second["id"], "VERIFIED"))
        self.store.advance(second["id"], second["fence"], "VERIFIED", base_sha="b" * 40, tree_sha="t" * 40)
        self.assertEqual(self.store.stage_since(second["id"], "VERIFIED"), 1010.0)
        self.assertEqual(self.store.stage_since(first["id"], "VERIFIED"), 1005.0)


OLD_TASKS = """CREATE TABLE tasks(
 id TEXT PRIMARY KEY, phase_id TEXT NOT NULL REFERENCES phases(id),
 local_id TEXT NOT NULL, kind TEXT NOT NULL, dependencies TEXT NOT NULL,
 acceptance TEXT NOT NULL, state TEXT NOT NULL,
 attempts_used INTEGER NOT NULL DEFAULT 0, reason TEXT,
 UNIQUE(phase_id,local_id));"""


class UpgradingForRetry(unittest.TestCase):
    def test_a_database_from_before_granted_attempts_is_upgraded_in_place(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "loopn.sqlite"
            with Store(path) as store:                      # a current database, then made to look old
                project = store.project("Widgets", "acme/widgets", policy())
                phase = store.phase(project, 1, manifest(2))
                store.decide(store.request_approval(phase, "owner"), "owner", grant=True)
                store.claim("w")
            db = sqlite3.connect(path, isolation_level=None)
            rows = db.execute("SELECT id,phase_id,local_id,kind,dependencies,acceptance,state,attempts_used,reason "
                              "FROM tasks").fetchall()
            db.executescript("DROP TABLE tasks;" + OLD_TASKS)
            db.executemany("INSERT INTO tasks VALUES(%s)" % ",".join("?" * 9), rows)
            db.close()
            with Store(path) as store:
                self.assertIn("extra", {row[1] for row in store.db.execute("PRAGMA table_info(tasks)")})
                self.assertEqual([(t["local_id"], t["state"], t["attempts_used"], t["extra"]) for t in store.read("tasks")],
                                 [("first", "ACTIVE", 1, 0), ("second", "QUEUED", 0, 0)])
            with Store(path):                                       # and opening it again is harmless
                pass


class UpgradingTwice(unittest.TestCase):
    def test_a_process_that_finds_the_column_already_added_goes_on(self):
        """Another process added it between this one's look at the table and its own change."""
        class Stale(sqlite3.Connection):
            def execute(self, sql, *args):
                rows = super().execute(sql, *args)
                return [row for row in rows if row[1] != "extra"] if sql.startswith("PRAGMA table_info(tasks)") else rows

        real = sqlite3.connect
        with tempfile.TemporaryDirectory() as temp, mock.patch("sqlite3.connect", lambda *a, **k: real(*a, factory=Stale, **k)):
            with Store(Path(temp) / "loopn.sqlite") as store:
                self.assertEqual(store.db.execute("SELECT COUNT(extra) FROM tasks").fetchone()[0], 0)

    def test_any_other_failure_of_the_change_is_not_hidden(self):
        class Refusing(sqlite3.Connection):
            def execute(self, sql, *args):
                if sql.startswith("ALTER TABLE tasks ADD COLUMN extra"):
                    raise sqlite3.OperationalError("database is locked")
                rows = super().execute(sql, *args)
                return [row for row in rows if row[1] != "extra"] if sql.startswith("PRAGMA table_info(tasks)") else rows

        real = sqlite3.connect
        with tempfile.TemporaryDirectory() as temp, mock.patch("sqlite3.connect", lambda *a, **k: real(*a, factory=Refusing, **k)):
            with self.assertRaisesRegex(sqlite3.OperationalError, "database is locked"):
                Store(Path(temp) / "loopn.sqlite")


class RateLimitNoteTests(StoreCase):
    """GitHub's rate limit holds an attempt back. Its note goes in front of what the detail said, which is why its
    agent was chosen, and comes off again when the wait is over."""
    WHY = "outcomes: mock, 0 of 0 judged attempts merged; only agent available"

    def detail(self, attempt):
        return next(row["detail"] for row in self.store.read("attempts") if row["id"] == attempt["id"])

    def claimed(self, why=None):
        self.approve()
        attempt = self.store.claim("w")
        if why:
            self.store.advance(attempt["id"], attempt["fence"], "WORKSPACE", adapter="mock", base_sha="b" * 40, detail=why)
        return attempt

    def test_the_note_says_when_to_try_again_and_the_attempt_cannot_be_claimed_before(self):
        attempt = self.claimed()
        self.store.rate_limited(attempt["id"], attempt["fence"], retry_in=600)          # 1000 + 600 s is 00:26:40
        self.assertEqual(self.detail(attempt), "waiting: GitHub rate limit, retrying at 00:26 UTC")
        self.assertIsNone(self.store.claim("w"))
        self.now[0] += 599
        self.assertIsNone(self.store.claim("w"))
        self.now[0] += 1
        self.assertEqual(self.store.claim("w")["id"], attempt["id"])

    def test_what_the_detail_said_stays_behind_the_note_and_comes_back(self):
        attempt = self.claimed(self.WHY)
        self.store.rate_limited(attempt["id"], attempt["fence"], retry_in=60)
        self.assertEqual(self.detail(attempt), "waiting: GitHub rate limit, retrying at 00:17 UTC | " + self.WHY)
        self.store.stop_waiting(attempt["id"], attempt["fence"])
        self.assertEqual(self.detail(attempt), self.WHY)
        self.store.stop_waiting(attempt["id"], attempt["fence"])                        # nothing more to take off
        self.assertEqual(self.detail(attempt), self.WHY)

    def test_a_detail_that_has_the_separator_in_it_comes_back_whole(self):
        attempt = self.claimed("first | second | third")
        self.store.rate_limited(attempt["id"], attempt["fence"], retry_in=60)
        self.store.stop_waiting(attempt["id"], attempt["fence"])
        self.assertEqual(self.detail(attempt), "first | second | third")

    def test_a_second_limit_replaces_the_note_and_keeps_the_rest_once(self):
        attempt = self.claimed(self.WHY)
        self.store.rate_limited(attempt["id"], attempt["fence"], retry_in=60)
        self.now[0] += 100
        self.store.rate_limited(attempt["id"], attempt["fence"], retry_in=300)         # 1100 + 300 s is 00:23:20
        self.assertEqual(self.detail(attempt), "waiting: GitHub rate limit, retrying at 00:23 UTC | " + self.WHY)
        self.store.stop_waiting(attempt["id"], attempt["fence"])
        self.assertEqual(self.detail(attempt), self.WHY)

    def test_with_nothing_said_before_nothing_is_left_when_the_note_goes(self):
        attempt = self.claimed()
        self.assertIsNone(self.detail(attempt))
        self.store.rate_limited(attempt["id"], attempt["fence"], retry_in=60)
        self.store.stop_waiting(attempt["id"], attempt["fence"])
        self.assertIsNone(self.detail(attempt))

    def test_any_other_detail_is_left_alone(self):
        attempt = self.claimed()
        for kept in ("waiting: no agent can implement: mock quota_exhausted", self.WHY, "waiting for check: ci",
                     "a waiting: GitHub rate limit in the middle", "", "waiting: GitHub rate"):
            with self.subTest(kept=kept):
                self.store.release(attempt["id"], attempt["fence"], retry_in=0, detail=kept)
                self.store.stop_waiting(attempt["id"], attempt["fence"])
                self.assertEqual(self.detail(attempt), kept)

    def test_only_the_holder_of_the_attempt_can_note_the_wait_or_end_it(self):
        old = self.claimed()
        self.now[0] += 121
        new = self.store.claim("w2")
        self.assertGreater(new["fence"], old["fence"])
        with self.assertRaises(StaleFence):
            self.store.rate_limited(old["id"], old["fence"], retry_in=60)
        self.assertIsNone(self.detail(new))
        self.store.rate_limited(new["id"], new["fence"], retry_in=60)
        with self.assertRaises(StaleFence):
            self.store.stop_waiting(old["id"], old["fence"])
        self.assertIn("rate limit", self.detail(new))

    def test_the_time_is_in_UTC_whatever_the_zone_of_the_machine(self):
        attempt = self.claimed()
        self.addCleanup(time.tzset)                                   # after the zone below is put back
        with mock.patch.dict(os.environ, {"TZ": "Asia/Kolkata"}):
            time.tzset()
            self.store.rate_limited(attempt["id"], attempt["fence"], retry_in=3600)
        self.assertEqual(self.detail(attempt), "waiting: GitHub rate limit, retrying at 01:16 UTC")

    def test_the_note_starts_as_the_progress_line_and_the_page_expect(self):
        self.assertEqual((RATE_LIMIT_NOTE, NOTE_END), ("waiting: GitHub rate limit", " | "))


class OperationAndVerdictTests(StoreCase):
    def test_intent_is_idempotent_and_survives_reopen(self):
        self.approve()
        attempt = self.store.claim("w")
        first = self.store.intent(attempt["id"], attempt["fence"], "a:push", "PUSH", {"sha": "1"})
        self.assertEqual(first["state"], "INTENT")
        self.store.confirm(first["id"], "abc")
        with self.assertRaises(Conflict):
            self.store.intent(attempt["id"], attempt["fence"], "a:push", "PUSH", {"sha": "2"})
        with self.assertRaises(Conflict):
            self.store.confirm(first["id"], "different")
        self.store.close()
        self.store = Store(self.path, clock=lambda: self.now[0])
        again = self.store.intent(attempt["id"], attempt["fence"], "a:push", "PUSH", {"sha": "1"})
        self.assertEqual((again["id"], again["state"], again["external_ref"]), (first["id"], "CONFIRMED", "abc"))
        self.assertEqual(len(self.store.read("operations")), 1)

    def test_verdict_is_bound_to_every_input(self):
        self.approve()
        attempt = self.store.claim("w")
        key = dict(base_sha="b", tree_sha="t", command_hash="c", policy_hash="p")
        self.store.save_verdict(attempt["id"], passed=True, reason="ok", output="", **key)
        self.assertTrue(self.store.passing_verdict(**key))
        for field in key:
            self.assertFalse(self.store.passing_verdict(**{**key, field: "other"}))
        self.store.save_verdict(attempt["id"], passed=False, reason="failed", output="", **key)
        self.assertFalse(self.store.passing_verdict(**key))

    def test_event_failure_rolls_back_the_whole_change(self):
        self.approve()
        with mock.patch.object(self.store, "event", side_effect=RuntimeError("disk full")):
            with self.assertRaises(RuntimeError):
                self.store.claim("w")
        self.assertEqual(self.store.read("attempts"), [])
        self.assertEqual(self.task("first")["state"], "QUEUED")


class FileSafetyTests(StoreCase):
    def test_second_store_in_same_process_is_refused(self):
        with self.assertRaises(BusyController):
            Store(self.path)

    def test_second_process_is_refused(self):
        code = "import sys; from loopn import Store, BusyController\ntry:\n Store(sys.argv[1])\nexcept BusyController:\n sys.exit(7)"
        result = subprocess.run([sys.executable, "-c", code, str(self.path)], cwd=os.getcwd())
        self.assertEqual(result.returncode, 7)

    def test_database_permissions_fail_closed(self):
        self.store.close()
        os.chmod(self.path, 0o644)
        with self.assertRaises(Conflict):
            Store(self.path)
        os.chmod(self.path, 0o600)
        self.store = Store(self.path)

    def test_read_allows_known_tables_only(self):
        with self.assertRaises(ValueError):
            self.store.read("sqlite_master")

    def test_backup_is_consistent_and_never_overwrites(self):
        self.approve()
        dest = Path(self.temp.name) / "backup.sqlite"
        self.store.backup(dest)
        copy = sqlite3.connect(dest)
        self.assertEqual(copy.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 2)
        copy.close()
        with self.assertRaises(Conflict):
            self.store.backup(dest)

    def test_failed_backup_leaves_no_file(self):
        dest = Path(self.temp.name) / "backup.sqlite"
        with mock.patch("os.link", side_effect=OSError("no space")):
            with self.assertRaises(OSError):
                self.store.backup(dest)
        self.assertEqual([p.name for p in Path(self.temp.name).iterdir() if "backup" in p.name], [])


if __name__ == "__main__":
    unittest.main()
