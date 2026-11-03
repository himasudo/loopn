"""Offline M1 tests. Uses only temporary SQLite databases and fake attempts."""
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import stat
import tempfile
import unittest
from unittest import mock

from loopn import Controller, Conflict, BusyController, InvalidManifest, SQLiteStore, Store
from loopn.store import validate_manifest


def manifest():
    return {
        "scope": {"paths": ["src/**"], "network": "none"},
        "limits": {"max_attempts": 1, "runtime_seconds": 60},
        "tasks": [
            {"id": "probe", "kind": "investigation", "depends_on": [], "acceptance": "synthetic report"},
            {"id": "change", "kind": "code", "depends_on": ["probe"], "acceptance": "reviewable PR"},
        ],
    }


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-m1-")
        self.path = Path(self.temp.name) / "controller.sqlite"
        self.now = [1000.]
        self.controller = Controller(self.path, clock=lambda: self.now[0])

    def tearDown(self):
        self.controller.close()
        self.temp.cleanup()

    def prepare(self, *, project_repo=100):
        project_id = self.controller.project("KVStore", project_repo, {"max_cost": 0})
        phase_id = self.controller.phase(project_id, 1, manifest())
        return project_id, phase_id

    def approve(self):
        project, phase = self.prepare()
        nonce = self.controller.request_approval(phase, "owner")
        self.assertEqual(self.controller.decide(nonce, "owner", grant=True), "GRANTED")
        return project, phase

    def task(self, local_id):
        return next(t for t in self.controller.read("tasks") if t["local_id"] == local_id)["id"]

    def test_initially_empty_and_no_automated_execution(self):
        self.assertEqual(self.controller.read("tasks"), [])
        self.assertEqual(self.controller.read("attempts"), [])
        self.assertFalse(hasattr(self.controller, "run_agent"))

    def test_invalid_graph_cycle(self):
        m = manifest()
        m["tasks"][0]["depends_on"] = ["change"]
        with self.assertRaises(InvalidManifest):
            validate_manifest(m)

    def test_unknown_dependency_and_duplicate_ids(self):
        m = manifest()
        m["tasks"][1]["depends_on"] = ["missing"]
        with self.assertRaises(InvalidManifest):
            validate_manifest(m)
        m = manifest()
        m["tasks"][1]["id"] = "probe"
        with self.assertRaises(InvalidManifest):
            validate_manifest(m)

    def test_extra_fields_or_unsupported_unbounded_resources(self):
        m = manifest()
        m["shell"] = "rm -rf /"
        with self.assertRaises(InvalidManifest):
            validate_manifest(m)
        m = manifest()
        m["limits"]["runtime_seconds"] = 999999
        with self.assertRaises(InvalidManifest):
            validate_manifest(m)

    def test_approval_once_and_duplicate_tap(self):
        self.approve()
        phase = self.controller.read("phases")[0]
        approval = self.controller.read("approvals")[0]
        self.assertEqual(self.controller.decide(approval["nonce"], "owner", grant=True), "GRANTED")
        self.assertEqual(len(self.controller.read("tasks")), 2)
        self.assertEqual(phase["state"], "APPROVED")
        with self.assertRaises(Conflict):
            self.controller.decide(approval["nonce"], "owner", grant=False)

    def test_wrong_principal_and_expiry(self):
        _, phase = self.prepare()
        nonce = self.controller.request_approval(phase, "owner", ttl=10)
        with self.assertRaises(Conflict):
            self.controller.decide(nonce, "other", grant=True)
        self.now[0] += 11
        with self.assertRaises(Conflict):
            self.controller.decide(nonce, "owner", grant=True)
        self.assertEqual(self.controller.read("tasks"), [])

    def test_policy_revision_invalidates_approval(self):
        project, phase = self.prepare()
        nonce = self.controller.request_approval(phase, "owner")
        self.controller.change_policy(project, {"max_cost": 0, "paths": []})
        with self.assertRaises(Conflict):
            self.controller.decide(nonce, "owner", grant=True)
        self.assertEqual(self.controller.read("tasks"), [])

    def test_reject_phase_materializes_no_tasks(self):
        _, phase = self.prepare()
        nonce = self.controller.request_approval(phase, "owner")
        self.assertEqual(self.controller.decide(nonce, "owner", grant=False), "REJECTED")
        self.assertEqual(self.controller.read("tasks"), [])

    def test_dependency_blocks_until_completed(self):
        self.approve()
        with self.assertRaises(Conflict):
            self.controller.claim_fake(self.task("change"))
        attempt = self.controller.claim_fake(self.task("probe"))
        self.controller.finish_fake(attempt, outcome="passed")
        self.assertEqual(next(t for t in self.controller.read("tasks") if t["local_id"] == "probe")["state"], "COMPLETED")
        second = self.controller.claim_fake(self.task("change"))
        self.controller.finish_fake(second, outcome="passed")
        self.assertEqual(next(t for t in self.controller.read("tasks") if t["local_id"] == "change")["state"], "AWAITING_MERGE")

    def test_one_global_active_attempt(self):
        self.approve()
        active = self.controller.claim_fake(self.task("probe"))
        other_project = self.controller.project("Other", 201, {"max_cost": 0})
        other_manifest = manifest()
        other_manifest["tasks"] = [other_manifest["tasks"][0]]
        other_phase = self.controller.phase(other_project, 1, other_manifest)
        other_nonce = self.controller.request_approval(other_phase, "owner")
        self.controller.decide(other_nonce, "owner", grant=True)
        other_task = next(t["id"] for t in self.controller.read("tasks") if t["phase_id"] == other_phase)
        with self.assertRaises(BusyController):
            self.controller.claim_fake(other_task)
        self.controller.finish_fake(active, outcome="failed")

    def test_fake_attempt_cancellation_stops_then_finishes(self):
        self.approve()
        task = self.task("probe")
        attempt = self.controller.claim_fake(task)
        self.assertEqual(self.controller.cancel(task), "STOPPING")
        self.assertEqual(next(t for t in self.controller.read("tasks") if t["id"] == task)["state"], "STOPPING")
        self.controller.finish_fake(attempt, outcome="cancelled")
        self.assertEqual(next(t for t in self.controller.read("tasks") if t["id"] == task)["state"], "CANCELLED")

    def test_cancel_queued_is_terminal(self):
        self.approve()
        task = self.task("probe")
        self.assertEqual(self.controller.cancel(task), "CANCELLED")
        with self.assertRaises(Conflict):
            self.controller.claim_fake(task)

    def test_idempotent_operation_and_durable_outbox(self):
        self.approve()
        attempt = self.controller.claim_fake(self.task("probe"))
        operation = self.controller.intent_fake(attempt, "unique-operation", "FAKE_NOTICE", {"text": "pending"})
        self.assertEqual(self.controller.intent_fake(attempt, "unique-operation", "FAKE_NOTICE", {"text": "pending"}), operation)
        self.assertEqual(len(self.controller.read("outbox")), 1)
        with self.assertRaises(Conflict):
            self.controller.intent_fake(attempt, "unique-operation", "FAKE_NOTICE", {"text": "different"})
        with self.assertRaises(Conflict):
            self.controller.finish_fake(attempt, outcome="passed")
        self.controller.uncertain(operation)
        self.assertEqual(self.controller.read("operations")[0]["state"], "UNKNOWN")
        with self.assertRaises(Conflict):
            self.controller.finish_fake(attempt, outcome="passed")
        self.controller.observe_fake(operation, "simulated-receipt")
        self.controller.finish_fake(attempt, outcome="passed")
        self.assertEqual(self.controller.read("outbox")[0]["state"], "ACKNOWLEDGED")

    def test_conflicting_observation_rejected(self):
        self.approve()
        attempt = self.controller.claim_fake(self.task("probe"))
        operation = self.controller.intent_fake(attempt, "once", "FAKE_PR", {"head": "abc"})
        self.controller.observe_fake(operation, "pr1")
        with self.assertRaises(Conflict):
            self.controller.observe_fake(operation, "pr2")

    def test_crash_recovery_blocks_attempt_and_uncertain_effect(self):
        self.approve()
        attempt = self.controller.claim_fake(self.task("probe"))
        self.controller.intent_fake(attempt, "maybe-posted", "FAKE_PUSH", {"sha": "abc"})
        self.controller.close()
        self.controller = Controller(self.path, clock=lambda: self.now[0])
        self.assertEqual(self.controller.read("attempts")[0]["state"], "INTERRUPTED")
        self.assertEqual(self.controller.read("tasks")[0]["state"], "BLOCKED_RECONCILIATION")
        self.assertEqual(self.controller.read("operations")[0]["state"], "UNKNOWN")
        self.assertEqual(self.controller.read("outbox")[0]["state"], "HELD")
        with self.assertRaises(Conflict):
            self.controller.finish_fake(attempt, outcome="passed")

    def test_second_controller_is_refused(self):
        with self.assertRaises(BusyController):
            Controller(self.path, clock=lambda: self.now[0])

    def test_event_journal_commits_with_mutations(self):
        self.approve()
        events = self.controller.read("events")
        self.assertEqual([x["seq"] for x in events], list(range(1, len(events)+1)))
        self.assertTrue(any(x["action"] == "granted" for x in events))

    def test_project_scoping_unique_repository_id(self):
        self.controller.project("first", 101, {"allow": False})
        with self.assertRaises(sqlite3.IntegrityError):
            self.controller.project("second", 101, {"allow": False})
        self.assertEqual(len(self.controller.read("projects")), 1)

    def test_policy_change_blocks_inflight_fake_result(self):
        project, phase = self.approve()
        attempt = self.controller.claim_fake(self.task("probe"))
        self.controller.change_policy(project, {"max_cost": 0, "revision": 2})
        self.controller.finish_fake(attempt, outcome="passed")
        task = next(t for t in self.controller.read("tasks") if t["local_id"] == "probe")
        self.assertEqual(task["state"], "BLOCKED")


    def test_new_phase_supersedes_pending_approval(self):
        project, first = self.prepare()
        old_nonce = self.controller.request_approval(first, "owner")
        second = self.controller.phase(project, 2, manifest())
        self.assertEqual(next(x for x in self.controller.read("phases") if x["id"] == first)["state"], "SUPERSEDED")
        with self.assertRaises(Conflict):
            self.controller.decide(old_nonce, "owner", grant=True)
        self.assertEqual(self.controller.read("tasks"), [])
        new_nonce = self.controller.request_approval(second, "owner")
        self.controller.decide(new_nonce, "owner", grant=True)
        self.assertEqual(len(self.controller.read("tasks")), 2)
        with self.assertRaises(Conflict):
            self.controller.phase(project, 1, manifest())

    def test_new_phase_blocks_old_queued_tasks(self):
        project, first = self.approve()
        old_task = self.task("probe")
        self.controller.phase(project, 2, manifest())
        self.assertEqual(next(t for t in self.controller.read("tasks") if t["id"] == old_task)["state"], "BLOCKED")
        with self.assertRaises(Conflict):
            self.controller.claim_fake(old_task)

    def test_new_revision_fences_active_attempt(self):
        project, first = self.approve()
        task = self.task("probe")
        attempt = self.controller.claim_fake(task)
        self.controller.phase(project, 2, manifest())
        with self.assertRaises(Conflict):
            self.controller.intent_fake(attempt, "late", "FAKE_PR", {"x": 1})
        self.controller.finish_fake(attempt, outcome="passed")
        self.assertEqual(next(t for t in self.controller.read("tasks") if t["id"] == task)["state"], "BLOCKED")

    def test_cancelled_attempt_cannot_intend_new_side_effect(self):
        self.approve()
        task = self.task("probe")
        attempt = self.controller.claim_fake(task)
        self.controller.cancel(task)
        with self.assertRaises(Conflict):
            self.controller.intent_fake(attempt, "too-late", "FAKE_PUSH", {"head": "x"})
        self.controller.finish_fake(attempt, outcome="cancelled")

    def test_policy_change_blocks_new_operation_intents(self):
        project, phase = self.approve()
        attempt = self.controller.claim_fake(self.task("probe"))
        self.controller.change_policy(project, {"max_cost": 0, "scope": "changed"})
        with self.assertRaises(Conflict):
            self.controller.intent_fake(attempt, "late", "FAKE_NOTICE", {"message": "no"})
        self.controller.finish_fake(attempt, outcome="passed")
        self.assertEqual(next(t for t in self.controller.read("tasks") if t["local_id"] == "probe")["state"], "BLOCKED")

    def test_phase_authorization_expires_without_reauthorizing(self):
        self.approve()
        self.now[0] += 7 * 86400
        with self.assertRaises(Conflict):
            self.controller.claim_fake(self.task("probe"))

    def test_expiry_while_fake_attempt_active_blocks_completion(self):
        self.approve()
        task = self.task("probe")
        attempt = self.controller.claim_fake(task)
        self.now[0] += 7 * 86400
        with self.assertRaises(Conflict):
            self.controller.intent_fake(attempt, "expired", "FAKE_NOTICE", {"x": 1})
        self.controller.finish_fake(attempt, outcome="passed")
        self.assertEqual(next(t for t in self.controller.read("tasks") if t["id"] == task)["state"], "BLOCKED")


    def test_restart_pauses_approved_queued_work(self):
        self.approve()
        task_id = self.task("probe")
        old_nonce = self.controller.read("approvals")[0]["nonce"]
        self.controller.close()
        self.controller = Controller(self.path, clock=lambda: self.now[0])
        self.assertEqual(self.controller.read("phases")[0]["state"], "PAUSED_RECOVERY")
        self.assertEqual(next(t for t in self.controller.read("tasks") if t["id"] == task_id)["state"],
                         "BLOCKED_RECONCILIATION")
        with self.assertRaises(Conflict):
            self.controller.claim_fake(task_id)
        with self.assertRaises(Conflict):
            self.controller.decide(old_nonce, "owner", grant=True)

    def test_restart_invalidates_unanswered_nonce(self):
        _, phase = self.prepare()
        old_nonce = self.controller.request_approval(phase, "owner")
        self.controller.close()
        self.controller = Controller(self.path, clock=lambda: self.now[0])
        with self.assertRaises(Conflict):
            self.controller.decide(old_nonce, "owner", grant=True)
        fresh_nonce = self.controller.request_approval(phase, "owner")
        self.assertEqual(self.controller.decide(fresh_nonce, "owner", grant=True), "GRANTED")

    def test_old_backup_does_not_reactivate_approved_queue(self):
        self.approve()
        original_task = self.task("probe")
        snapshot = Path(self.temp.name) / "precrash-backup.sqlite"
        self.controller.backup(snapshot)
        self.controller.close()
        self.controller = Controller(snapshot, clock=lambda: self.now[0])
        self.assertEqual(self.controller.read("phases")[0]["state"], "PAUSED_RECOVERY")
        with self.assertRaises(Conflict):
            self.controller.claim_fake(original_task)


    def test_other_process_cannot_be_second_controller(self):
        program = ("import sys\nfrom loopn import Controller, BusyController\n"
                   "try:\n c=Controller(sys.argv[1]); c.close()\n"
                   "except BusyController:\n print('BUSY')\n"
                   "else:\n print('OPENED')\n")
        child = subprocess.run([sys.executable, "-c", program, str(self.path)],
                               capture_output=True, text=True, timeout=10, check=True)
        self.assertEqual(child.stdout.strip(), "BUSY")

    def test_sigkill_of_owned_synthetic_child_fences_restart(self):
        # The child creates its own authorization after startup. Restarting
        # the controller intentionally invalidates authorizations from a
        # previous process, so pre-creating a task here would be incorrect.
        self.controller.close()
        ready = Path(self.temp.name) / "child-ready"
        program = (
            "import sys,time\nfrom pathlib import Path\nfrom loopn import Controller\n"
            "with Controller(sys.argv[1]) as c:\n"
            " p=c.project('KVStore',100,{'max_cost':0})\n"
            " m={'scope':{'paths':['src/**']},'limits':{'max_attempts':1,'runtime_seconds':60},"
            "'tasks':[{'id':'probe','kind':'investigation','depends_on':[],'acceptance':'synthetic'}]}\n"
            " phase=c.phase(p,1,m)\n"
            " nonce=c.request_approval(phase,'owner')\n"
            " c.decide(nonce,'owner',grant=True)\n"
            " attempt=c.claim_fake(c.read('tasks')[0]['id'])\n"
            " c.intent_fake(attempt,'crash-probe','FAKE_PUSH',{'tree':'synthetic'})\n"
            " Path(sys.argv[2]).write_text('ready')\n time.sleep(300)\n"
        )
        child = subprocess.Popen([sys.executable, "-c", program, str(self.path), str(ready)],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 8
            while not ready.exists() and time.monotonic() < deadline:
                if child.poll() is not None:
                    self.fail("synthetic child terminated before ready")
                time.sleep(0.05)
            self.assertTrue(ready.exists(), "synthetic child did not become ready")
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=5)
        self.controller = Controller(self.path, clock=lambda: self.now[0])
        self.assertEqual(self.controller.read("attempts")[0]["state"], "INTERRUPTED")
        self.assertEqual(self.controller.read("operations")[0]["state"], "UNKNOWN")
        self.assertEqual(self.controller.read("outbox")[0]["state"], "HELD")
        self.assertEqual(self.controller.read("tasks")[0]["state"], "BLOCKED_RECONCILIATION")


    def test_partial_backup_failure_never_publishes_final_name(self):
        self.prepare()
        destination = Path(self.temp.name) / "backup-atomic.sqlite"
        with mock.patch("loopn.store.os.link", side_effect=OSError("simulated disk failure")):
            with self.assertRaises(OSError):
                self.controller.backup(destination)
        self.assertFalse(destination.exists())
        self.assertEqual(list(Path(self.temp.name).glob(".backup-atomic.sqlite.*.partial")), [])
        self.assertEqual(len(self.controller.read("projects")), 1)

    def test_backup_never_overwrites_existing_destination(self):
        self.prepare()
        destination = Path(self.temp.name) / "unrelated.sqlite"
        destination.write_bytes(b"DO_NOT_REPLACE")
        with self.assertRaises(Conflict):
            self.controller.backup(destination)
        self.assertEqual(destination.read_bytes(), b"DO_NOT_REPLACE")

    def test_backup_publish_is_atomic_exclusive(self):
        self.prepare()
        destination = Path(self.temp.name) / "backup-published.sqlite"
        original_link = os.link

        def check_publish(src, dst, *, follow_symlinks=True):
            self.assertFalse(Path(dst).exists())
            with sqlite3.connect(src) as snapshot:
                self.assertEqual(snapshot.execute("PRAGMA integrity_check").fetchone()[0], "ok")
                self.assertEqual(snapshot.execute("SELECT COUNT(*) FROM projects").fetchone()[0], 1)
            return original_link(src, dst, follow_symlinks=follow_symlinks)

        with mock.patch("loopn.store.os.link", side_effect=check_publish):
            self.controller.backup(destination)
        self.assertTrue(destination.exists())
        self.assertEqual(list(Path(self.temp.name).glob(".backup-published.sqlite.*.partial")), [])

    def test_database_permissions_fail_closed(self):
        self.prepare()
        self.controller.close()
        os.chmod(self.path, 0o644)
        with self.assertRaises(Conflict):
            Controller(self.path, clock=lambda: self.now[0])
        os.chmod(self.path, 0o600)
        self.controller = Controller(self.path, clock=lambda: self.now[0])
        self.assertEqual(len(self.controller.read("projects")), 1)

    def test_database_corrupt_foreign_key_fails_startup(self):
        self.controller.close()
        with sqlite3.connect(self.path) as outside:
            outside.execute("PRAGMA foreign_keys=OFF")
            outside.execute("INSERT INTO tasks(id,phase_id,local_id,kind,dependencies,state) VALUES(?,?,?,?,?,?)",
                            ("orphan", "missing-phase", "orphan", "code", "[]", "QUEUED"))
        with self.assertRaises(Conflict):
            Controller(self.path, clock=lambda: self.now[0])

    def test_event_failure_rolls_back_entire_mutation(self):
        self.controller.db.executescript("""
            CREATE TEMP TRIGGER simulated_storage_error BEFORE INSERT ON events
            BEGIN SELECT RAISE(ABORT, 'synthetic storage error'); END;
        """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "synthetic storage error"):
            self.controller.project("KVStore", 1234, {"max_cost": 0})
        # Failure of the event insert must roll back the preceding project insert.
        self.assertEqual(self.controller.read("projects"), [])
        self.assertEqual(self.controller.read("events"), [])
        # The connection must also remain usable after rolling back the failure.
        self.controller.db.execute("DROP TRIGGER simulated_storage_error")
        project_id = self.controller.project("KVStore", 1234, {"max_cost": 0})
        self.assertEqual(self.controller.read("projects")[0]["id"], project_id)
        self.assertEqual(self.controller.read("events")[0]["action"], "registered")

    def test_backup_from_wal_contains_committed_events(self):
        project, phase = self.prepare()
        nonce = self.controller.request_approval(phase, "owner")
        self.controller.decide(nonce, "owner", grant=True)
        target = Path(self.temp.name) / "wal-consistent.sqlite"
        self.controller.backup(target)
        with sqlite3.connect(target) as snapshot:
            self.assertEqual(snapshot.execute("SELECT COUNT(*) FROM projects").fetchone()[0], 1)
            self.assertEqual(snapshot.execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 2)
            self.assertEqual(snapshot.execute("SELECT COUNT(*) FROM events").fetchone()[0], len(self.controller.read("events")))

    def test_sql_table_allowlist(self):
        with self.assertRaises(ValueError):
            self.controller.read("projects;DROP TABLE projects")

    def test_consistent_sqlite_backup(self):
        self.prepare()
        target = Path(self.temp.name) / "offline-copy.sqlite"
        self.controller.backup(target)
        self.assertTrue(target.exists())
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        with sqlite3.connect(target) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM projects").fetchone()[0], 1)
        with self.assertRaises(Conflict):
            self.controller.backup(target)




class StoreProtocolTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-store-")
        self.path = Path(self.temp.name) / "store.sqlite"

    def tearDown(self):
        self.temp.cleanup()

    def test_controller_and_sqlite_store_satisfy_protocol(self):
        with SQLiteStore(self.path) as store:
            self.assertIsInstance(store, Store)
            self.assertNotIsInstance(object(), Store)
        with Controller(self.path) as controller:
            self.assertIsInstance(controller, Store)
            self.assertIsInstance(controller, SQLiteStore)

    def test_store_tx_commits_and_rolls_back_with_events(self):
        with SQLiteStore(self.path) as store:
            with store.tx() as cursor:
                store.event(cursor, "t", "1", "committed", {})
            with self.assertRaises(RuntimeError):
                with store.tx() as cursor:
                    store.event(cursor, "t", "2", "rolled_back", {})
                    raise RuntimeError("abort")
            self.assertEqual([e["action"] for e in store.read("events")], ["committed"])
            with self.assertRaises(ValueError):
                store.read("settings")

    def test_store_keeps_exclusive_lock_and_closes_idempotently(self):
        store = SQLiteStore(self.path)
        with self.assertRaises(BusyController):
            SQLiteStore(self.path)
        store.close()
        store.close()
        with self.assertRaises(Conflict):
            with store.tx():
                pass
        SQLiteStore(self.path).close()

    def test_store_has_no_controller_recovery_side_effects(self):
        with Controller(self.path) as controller:
            first = controller.generation
        with SQLiteStore(self.path) as store:
            self.assertEqual(store.generation, 0)
        with Controller(self.path) as controller:
            self.assertEqual(controller.generation, first + 1)

    def test_store_backup_is_verified_snapshot(self):
        with SQLiteStore(self.path) as store:
            with store.tx() as cursor:
                store.event(cursor, "t", "1", "kept", {})
            target = Path(self.temp.name) / "snap.sqlite"
            store.backup(target)
            with self.assertRaises(Conflict):
                store.backup(target)
        with sqlite3.connect(target) as db:
            self.assertEqual(db.execute("SELECT action FROM events").fetchall(), [("kept",)])
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)

if __name__ == "__main__":
    unittest.main()
