"""Offline tests for revised repository-scoped lease claims. Disposable checkout-local databases only."""
import copy
import math
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

from loopn import Controller, Conflict, SQLiteStore
from loopn.store import LeaseStore

ROOT = Path(__file__).resolve().parent.parent
TABLES = ("projects", "phases", "tasks", "approvals", "attempts", "operations", "events",
          "m2_workers", "m2_fences", "m2_leases", "m2_repository_locks")


def manifest(attempts=1):
    return {
        "scope": {"paths": ["src/**"], "network": "none"},
        "limits": {"max_attempts": attempts, "runtime_seconds": 60},
        "tasks": [
            {"id": "probe", "kind": "investigation", "depends_on": [], "acceptance": "synthetic report"},
            {"id": "change", "kind": "code", "depends_on": ["probe"], "acceptance": "reviewable PR"},
        ],
    }


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-lease-", dir=ROOT)
        os.chmod(self.temp.name, 0o700)
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "c.sqlite"
        self.now = [1000.]
        self.c = Controller(self.path, clock=lambda: self.now[0])
        self.addCleanup(lambda: self.c.close())

    def setup_repo(self, repo, attempts=1, policy=None):
        project = self.c.project("p%d" % repo, repo, policy or {"max_cost": 0})
        phase = self.c.phase(project, 1, manifest(attempts))
        nonce = self.c.request_approval(phase, "owner")
        self.c.decide(nonce, "owner", grant=True)
        return project, phase

    def task(self, phase, local_id="probe"):
        return next(t for t in self.c.read("tasks") if t["phase_id"] == phase and t["local_id"] == local_id)["id"]

    def active(self):
        self.c.activate_leases()
        self.c.register_worker("w1")
        self.c.register_worker("w2")

    def snapshot(self):
        leases = self.c.leases_active()
        return {t: sorted(map(repr, self.c.read(t))) for t in TABLES if leases or not t.startswith("m2_")}

    def reopen(self):
        self.c.close()
        self.c = SQLiteStore(self.path, clock=lambda: self.now[0])
        self.addCleanup(lambda: self.c.close())


class LeaseTests(Base):
    def test_protocol_and_inactive_by_default(self):
        self.assertIsInstance(self.c, LeaseStore)
        self.assertFalse(self.c.leases_active())
        _, phase = self.setup_repo(1)
        with self.assertRaises(Conflict):
            self.c.register_worker("w1")
        with self.assertRaises(Conflict):
            self.c.claim(self.task(phase), "w1", repository_id=1, ttl=60)

    def test_claim_creates_attempt_lease_lock_and_event(self):
        self.active()
        _, phase = self.setup_repo(1)
        lease = self.c.claim(self.task(phase), "w1", repository_id=1, ttl=60)
        self.assertEqual(lease["fence"], 1)
        self.assertEqual(lease["expires"], 1060.)
        self.assertEqual([a["state"] for a in self.c.read("attempts")], ["RUNNING"])
        self.assertEqual(len(self.c.read("m2_leases")), 1)
        self.assertEqual(self.c.read("m2_repository_locks")[0]["attempt_id"], lease["attempt_id"])
        self.assertEqual(self.c.read("events")[-1]["action"], "lease_claimed")
        self.assertEqual(next(t for t in self.c.read("tasks") if t["id"] == lease["task_id"])["state"], "ACTIVE")

    def test_competing_claims_one_owner_per_repository(self):
        self.active()
        _, phase = self.setup_repo(1, attempts=2)
        self.c.claim(self.task(phase), "w1", repository_id=1, ttl=60)
        # Same task, other task in the same repository, other worker: all denied.
        for task, worker in ((self.task(phase), "w2"), (self.task(phase, "change"), "w2")):
            before = self.snapshot()
            with self.assertRaises(Conflict):
                self.c.claim(task, worker, repository_id=1, ttl=60)
            self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(self.c.read("m2_repository_locks")), 1)

    def test_lock_row_and_unique_index_enforce_exclusivity_below_claim(self):
        self.active()
        _, phase = self.setup_repo(1)
        lease = self.c.claim(self.task(phase), "w1", repository_id=1, ttl=60)
        with self.assertRaises(sqlite3.IntegrityError):
            self.c.db.execute("INSERT INTO m2_repository_locks VALUES(1,?,2)", (lease["attempt_id"],))
        with self.assertRaises(sqlite3.IntegrityError):
            self.c.db.execute("INSERT INTO m2_leases VALUES('x','w2',1,2,0,0,9,'ACTIVE')")

    def test_independent_repositories_hold_distinct_leases(self):
        self.active()
        _, p1 = self.setup_repo(1)
        _, p2 = self.setup_repo(2)
        a = self.c.claim(self.task(p1), "w1", repository_id=1, ttl=60)
        b = self.c.claim(self.task(p2), "w2", repository_id=2, ttl=60)
        self.assertNotEqual(a["attempt_id"], b["attempt_id"])
        self.assertEqual({r["repository_id"] for r in self.c.read("m2_repository_locks")}, {1, 2})
        self.assertEqual(sum(a["state"] == "RUNNING" for a in self.c.read("attempts")), 2)
        # Fences are per repository.
        self.assertEqual((a["fence"], b["fence"]), (1, 1))

    def test_denied_claims_leave_no_trace_and_consume_no_budget(self):
        self.active()
        project, phase = self.setup_repo(1)
        task = self.task(phase)
        other_project, other_phase = self.setup_repo(2)
        cases = {
            "unknown worker": lambda: self.c.claim(task, "nobody", repository_id=1, ttl=60),
            "unknown task": lambda: self.c.claim("missing", "w1", repository_id=1, ttl=60),
            "wrong repository": lambda: self.c.claim(task, "w1", repository_id=2, ttl=60),
            "dependency": lambda: self.c.claim(self.task(phase, "change"), "w1", repository_id=1, ttl=60),
        }
        for name, call in cases.items():
            with self.subTest(name):
                before = self.snapshot()
                with self.assertRaises(Conflict):
                    call()
                self.assertEqual(self.snapshot(), before)
                self.assertEqual(self.c.read("attempts"), [])
        # Budget is untouched: a valid claim still succeeds afterwards.
        self.assertEqual(self.c.claim(task, "w1", repository_id=1, ttl=60)["fence"], 1)

    def test_injected_failure_rolls_back_everything(self):
        self.active()
        _, phase = self.setup_repo(1)
        task = self.task(phase)
        before = self.snapshot()
        original = self.c.event

        def boom(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError("injected")
        self.c.event = boom
        with self.assertRaises(RuntimeError):
            self.c.claim(task, "w1", repository_id=1, ttl=60)
        self.c.event = original
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.c.read("m2_fences"), [])
        self.assertEqual(self.c.claim(task, "w1", repository_id=1, ttl=60)["fence"], 1)

    def test_worker_supplied_fence_and_malformed_ttl_rejected(self):
        self.active()
        _, phase = self.setup_repo(1)
        task = self.task(phase)
        before = self.snapshot()
        with self.assertRaises(ValueError):
            self.c.claim(task, "w1", repository_id=1, ttl=60, fence=99)
        for ttl in (0, -1, True, None, "60", math.nan, math.inf, 3601, [60]):
            with self.subTest(ttl=ttl):
                with self.assertRaises(ValueError):
                    self.c.claim(task, "w1", repository_id=1, ttl=ttl)
        for worker in ("", "../x", None, "a b", "x" * 65):
            with self.assertRaises(ValueError):
                self.c.claim(task, worker, repository_id=1, ttl=60)
        for repo in (0, -1, True, "1", 1.0):
            with self.assertRaises(ValueError):
                self.c.claim(task, "w1", repository_id=repo, ttl=60)
        self.assertEqual(self.snapshot(), before)

    def test_expired_approval_policy_change_and_supersession_deny(self):
        self.active()
        project, phase = self.setup_repo(1)
        task = self.task(phase)
        self.now[0] += 7 * 86400
        with self.assertRaises(Conflict):
            self.c.claim(task, "w1", repository_id=1, ttl=60)
        self.now[0] = 1000.
        self.c.change_policy(project, {"max_cost": 5})
        with self.assertRaises(Conflict):
            self.c.claim(task, "w1", repository_id=1, ttl=60)
        self.assertEqual(self.c.read("attempts"), [])

    def test_tampered_approval_denies(self):
        self.active()
        _, phase = self.setup_repo(1)
        task = self.task(phase)
        for column, bad in (("subject_hash", "'x'"), ("policy_hash", "'x'"), ("state", "'REJECTED'"),
                            ("expected_version", "99")):
            with self.subTest(column):
                good = self.c.db.execute("SELECT %s FROM approvals" % column).fetchone()[0]
                self.c.db.execute("UPDATE approvals SET %s=%s" % (column, bad))
                with self.assertRaises(Conflict):
                    self.c.claim(task, "w1", repository_id=1, ttl=60)
                self.c.db.execute("UPDATE approvals SET %s=?" % column, (good,))
                self.assertEqual(self.c.read("attempts"), [])
        self.assertEqual(self.c.claim(task, "w1", repository_id=1, ttl=60)["fence"], 1)

    def test_attempt_budget_exhausted(self):
        self.active()
        _, phase = self.setup_repo(1, attempts=1)
        task = self.task(phase)
        lease = self.c.claim(task, "w1", repository_id=1, ttl=60)
        self.c.release(lease["attempt_id"], "w1", lease["fence"], outcome="failed")
        self.c.db.execute("UPDATE tasks SET state='QUEUED' WHERE id=?", (task,))
        before = self.snapshot()
        with self.assertRaises(Conflict):
            self.c.claim(task, "w1", repository_id=1, ttl=60)
        self.assertEqual(self.snapshot(), before)

    def test_heartbeat_and_release_require_lease_worker_and_fence(self):
        self.active()
        _, phase = self.setup_repo(1)
        lease = self.c.claim(self.task(phase), "w1", repository_id=1, ttl=60)
        attempt, fence = lease["attempt_id"], lease["fence"]
        self.now[0] += 10
        for args in ((attempt, "w2", fence), (attempt, "w1", fence + 1), ("nope", "w1", fence)):
            with self.assertRaises(Conflict):
                self.c.heartbeat(*args, ttl=60)
            with self.assertRaises(Conflict):
                self.c.release(*args, outcome="passed")
        for bad in (0, -1, True, "1", None):
            with self.assertRaises(ValueError):
                self.c.heartbeat(attempt, "w1", bad, ttl=60)
        self.assertEqual(self.c.heartbeat(attempt, "w1", fence, ttl=100), 1110.)
        self.assertEqual(self.c.read("m2_leases")[0]["expires"], 1110.)
        self.c.release(attempt, "w1", fence, outcome="passed")
        self.assertEqual(self.c.read("m2_repository_locks"), [])
        self.assertEqual(self.c.read("m2_leases")[0]["state"], "RELEASED")
        self.assertEqual(self.c.read("attempts")[0]["state"], "PASSED")
        for call in (lambda: self.c.heartbeat(attempt, "w1", fence, ttl=60),
                     lambda: self.c.release(attempt, "w1", fence, outcome="passed")):
            with self.assertRaises(Conflict):
                call()

    def test_expired_lease_cannot_heartbeat_and_keeps_lock(self):
        self.active()
        _, phase = self.setup_repo(1, attempts=2)
        lease = self.c.claim(self.task(phase), "w1", repository_id=1, ttl=60)
        self.now[0] += 61
        with self.assertRaises(Conflict):
            self.c.heartbeat(lease["attempt_id"], "w1", lease["fence"], ttl=60)
        # Expiry does not hand the repository to another worker.
        with self.assertRaises(Conflict):
            self.c.claim(self.task(phase, "change"), "w2", repository_id=1, ttl=60)
        self.assertEqual(len(self.c.read("m2_repository_locks")), 1)

    def test_fences_increase_and_survive_reopen(self):
        self.active()
        _, phase = self.setup_repo(1)
        first = self.c.claim(self.task(phase), "w1", repository_id=1, ttl=60)
        self.c.release(first["attempt_id"], "w1", first["fence"], outcome="passed")
        self.reopen()
        self.assertTrue(self.c.leases_active())
        second = self.c.claim(self.task(phase, "change"), "w2", repository_id=1, ttl=60)
        self.assertEqual((first["fence"], second["fence"]), (1, 2))
        self.assertEqual(self.c.read("m2_workers")[0]["id"], "w1")
        # The old owner's fence no longer works.
        with self.assertRaises(Conflict):
            self.c.release(first["attempt_id"], "w1", first["fence"], outcome="passed")

    def test_restart_interrupts_attempt_and_old_lease_is_stale(self):
        self.active()
        _, phase = self.setup_repo(1)
        lease = self.c.claim(self.task(phase), "w1", repository_id=1, ttl=60)
        self.c.close()
        self.c = Controller(self.path, clock=lambda: self.now[0])
        with self.assertRaises(Conflict):
            self.c.heartbeat(lease["attempt_id"], "w1", lease["fence"], ttl=60)
        self.c.release(lease["attempt_id"], "w1", lease["fence"], outcome="failed")
        self.assertEqual(self.c.read("attempts")[0]["state"], "INTERRUPTED")
        self.assertEqual(self.c.read("m2_repository_locks"), [])
        self.assertEqual(self.c.read("tasks")[0]["state"], "BLOCKED_RECONCILIATION")

    def test_legacy_claim_still_global_and_unchanged(self):
        self.active()
        _, phase = self.setup_repo(1)
        _, other = self.setup_repo(2)
        lease = self.c.claim(self.task(phase), "w1", repository_id=1, ttl=60)
        from loopn import BusyController
        with self.assertRaises(BusyController):
            self.c.claim_fake(self.task(other))
        self.c.release(lease["attempt_id"], "w1", lease["fence"], outcome="passed")
        self.c.claim_fake(self.task(other))
        # A running legacy attempt without a lease blocks revised claims.
        _, third = self.setup_repo(3)
        with self.assertRaises(Conflict):
            self.c.claim(self.task(third), "w1", repository_id=3, ttl=60)

    def test_retained_legacy_slot_blocks_claims(self):
        from loopn.engineering.journal import EngineeringJournal
        EngineeringJournal(self.c)
        self.active()
        _, p1 = self.setup_repo(1)
        _, p2 = self.setup_repo(2)
        self.c.db.execute("INSERT INTO m2_slot VALUES(1,?)", (self.task(p1),))
        self.c.db.commit()
        before = self.snapshot()
        with self.assertRaises(Conflict):
            self.c.claim(self.task(p2), "w1", repository_id=2, ttl=60)
        self.assertEqual(self.snapshot(), before)

    def test_unresolved_operation_blocks_claim_and_keeps_lock_after_restart(self):
        self.active()
        _, phase = self.setup_repo(1)
        lease = self.c.claim(self.task(phase), "w1", repository_id=1, ttl=60)
        self.c.db.execute("INSERT INTO operations VALUES('op',?,'k','kind','h','UNKNOWN',NULL)", (lease["attempt_id"],))
        self.c.db.commit()
        self.c.close()
        self.c = Controller(self.path, clock=lambda: self.now[0])
        self.assertEqual(self.c.read("attempts")[0]["state"], "INTERRUPTED")
        before = self.snapshot()
        with self.assertRaises(Conflict):
            self.c.release(lease["attempt_id"], "w1", lease["fence"], outcome="failed")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(self.c.read("m2_repository_locks")), 1)

    def test_legacy_admission_respects_retained_repository_lock_after_restart(self):
        self.active()
        project, phase = self.setup_repo(1)
        self.c.claim(self.task(phase), "w1", repository_id=1, ttl=60)
        self.c.close()
        self.c = Controller(self.path, clock=lambda: self.now[0])
        other = self.c.phase(project, 2, manifest())
        self.c.decide(self.c.request_approval(other, "owner"), "owner", grant=True)
        before = self.snapshot()
        with self.assertRaises(Conflict):
            self.c.claim_fake(self.task(other))
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(self.c.read("m2_repository_locks")), 1)

    def test_legacy_finish_cannot_bypass_lease_expiration(self):
        self.active()
        _, phase = self.setup_repo(1)
        lease = self.c.claim(self.task(phase), "w1", repository_id=1, ttl=1)
        self.now[0] = 1002.
        before = self.snapshot()
        with self.assertRaises(Conflict):
            self.c.finish_fake(lease["attempt_id"], outcome="passed")
        self.assertEqual(self.snapshot(), before)

    def test_expired_lease_cannot_complete(self):
        self.active()
        _, phase = self.setup_repo(1)
        lease = self.c.claim(self.task(phase), "w1", repository_id=1, ttl=1)
        for now in (1001., 1002.):
            self.now[0] = now
            before = self.snapshot()
            with self.assertRaises(Conflict):
                self.c.release(lease["attempt_id"], "w1", lease["fence"], outcome="passed")
            self.assertEqual(self.snapshot(), before)


class ActivationTests(Base):
    def test_unresolved_legacy_state_is_not_adopted(self):
        _, phase = self.setup_repo(1)
        self.c.claim_fake(self.task(phase))
        before = self.snapshot()
        with self.assertRaises(Conflict):
            self.c.activate_leases()
        self.assertFalse(self.c.leases_active())
        self.assertEqual(self.snapshot(), before)
        self.assertIsNotNone(self.c.db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='one_active_attempt'").fetchone())

    def test_activation_keeps_records_and_drops_only_global_index(self):
        self.setup_repo(1)
        before = self.snapshot()
        self.c.activate_leases()
        self.c.activate_leases()  # idempotent revalidation
        after = self.snapshot()
        self.assertEqual({k: v for k, v in after.items() if not k.startswith("m2_")}, before)
        self.assertIsNone(self.c.db.execute("SELECT 1 FROM sqlite_master WHERE name='one_active_attempt'").fetchone())

    def test_settled_not_sent_operation_is_adoptable(self):
        self.setup_repo(1)
        task = self.task(self.c.read("phases")[0]["id"])
        self.c.db.execute("INSERT INTO attempts VALUES('a',?,1,'CANCELLED',1,2)", (task,))
        self.c.db.execute("INSERT INTO operations VALUES('op','a','k','kind','h','NOT_SENT',NULL)")
        self.c.db.commit()
        self.c.activate_leases()
        self.assertTrue(self.c.leases_active())
        self.assertEqual(len(self.c.read("operations")), 1)


if __name__ == "__main__":
    unittest.main()
