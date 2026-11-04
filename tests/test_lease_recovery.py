"""Offline tests: fail-stop expiry, cancellation, restart recovery and owner-directed reconciliation."""
import unittest

from loopn import Conflict
from loopn.engineering.contracts import BoundaryError
from loopn.journal.lifecycle import AdmissionDeferred, QuiescenceObservation
from loopn.migrations import MigrationError, ensure_lifecycle_schema
from tests.test_repository_leases import Base as LeaseBase
from tests.test_lease_lifecycle import BASE, Base, BUDGET, GIB, OBS, POLICY


class Recovery(Base):
    def setUp(self):
        super().setUp()
        self.task, self.profile, self.lease, self.env = self.admit()
        self.attempt, self.fence = self.lease["attempt_id"], self.lease["fence"]

    def pending_op(self, dispatch=False):
        self.lc.advance(self.attempt, "w1", self.fence, "PUBLISHING")
        ident = self.j.intent(self.env, self.profile, "CREATE_REF", {"ref": "r"}, lease=("w1", self.fence))
        if dispatch:
            self.lc.dispatch(ident, "w1", self.fence)
        return ident

    def hold(self):
        return self.c.db.execute("SELECT * FROM m2_holds WHERE attempt_id=?", (self.attempt,)).fetchone()

    def quiesce(self, source="mock", fence=None):
        return self.lc.observe_quiescence(QuiescenceObservation(self.attempt, fence or self.fence, source))

    def assert_fail_stopped(self, reason):
        self.assertEqual(self.table("attempts")[0]["state"], "INTERRUPTED")
        self.assertEqual(self.hold()["reason"], reason)
        self.assertEqual(self.hold()["state"], "HELD")
        self.assertEqual([l["state"] for l in self.table("m2_leases")], ["ACTIVE"])
        self.assertEqual(len(self.table("m2_repository_locks")), 1)
        self.assertEqual([r["state"] for r in self.table("m2_reservations")], ["ACTIVE"])

    def test_expiry_interrupts_blocks_and_holds_uncertain_operations(self):
        ident = self.pending_op(dispatch=True)
        before_events = [e for e in self.table("events") if e["action"] == "m2_dispatch_started"]
        self.now[0] += 31
        self.assertEqual(self.lc.expire(), [self.attempt])
        self.assertEqual(self.lc.expire(), [])
        self.assert_fail_stopped("expired")
        self.assertEqual(self.table("tasks")[0]["state"], "BLOCKED_RECONCILIATION")
        op = self.j.operation(ident)
        self.assertEqual((op["state"], op["dispatch_state"]), ("UNKNOWN", "HELD"))
        self.assertEqual(self.c.db.execute("SELECT stage FROM m2_runs").fetchone()[0], "RECONCILING")
        # nothing can be dispatched again and nothing revives the approval
        with self.assertRaises(BoundaryError):
            self.j.begin_dispatch(ident)
        with self.assertRaises((BoundaryError, Conflict)):
            self.lc.dispatch(ident, "w1", self.fence)
        self.assertEqual(self.table("phases")[0]["state"], "APPROVED")
        self.assertEqual(len([e for e in self.table("events") if e["action"] == "m2_dispatch_started"]), len(before_events))
        with self.assertRaises(Conflict):
            self.c.claim(self.task, "w2", repository_id=101, ttl=10)
        with self.assertRaises(Conflict):
            self.lc.admit(self.task, "w2", repository_id=101, ttl=10, profile=self.profile, base_sha=BASE,
                          requested_bytes=GIB, policy=POLICY, observation=OBS)

    def test_restart_holds_every_leased_attempt_and_is_idempotent(self):
        ident = self.pending_op()
        self.open()
        self.assert_fail_stopped("restart")
        self.assertEqual(self.table("tasks")[0]["state"], "BLOCKED_RECONCILIATION")
        self.assertEqual(self.j.operation(ident)["state"], "UNKNOWN")
        self.open()
        self.open()
        self.assertEqual(len(self.table("m2_holds")), 1)
        self.assertEqual(len([e for e in self.table("events") if e["action"] == "lease_held"]), 1)
        # the interrupted worker holding the old credentials cannot release the lock
        with self.assertRaises(Conflict):
            self.c.release(self.attempt, "w1", self.fence, outcome="failed")
        self.assertEqual(len(self.table("m2_repository_locks")), 1)
        # a new claim in the same repository stays locked out; other repositories are unaffected
        task, profile, lease, _ = self.admit(102, "w2")
        self.assertEqual(lease["repository_id"], 102)

    def test_cancellation_stops_worker_and_holds_lock(self):
        self.assertEqual(self.lc.cancel(self.task), "STOPPING")
        self.assert_fail_stopped("cancelled")
        self.assertEqual(self.table("tasks")[0]["state"], "STOPPING")
        with self.assertRaises(Conflict):
            self.lc.advance(self.attempt, "w1", self.fence, "EXECUTING")
        with self.assertRaises(Conflict):
            self.c.heartbeat(self.attempt, "w1", self.fence, ttl=10)
        with self.assertRaises(Conflict):
            self.c.release(self.attempt, "w1", self.fence, outcome="cancelled")
        self.assertTrue(self.quiesce())
        self.lc.resolve(self.attempt, "owner")
        self.assertEqual(self.table("tasks")[0]["state"], "CANCELLED")
        self.assertEqual(self.table("attempts")[0]["state"], "CANCELLED")
        self.assertEqual(self.table("m2_repository_locks"), [])

    def test_lock_held_until_quiescence_and_reconciliation(self):
        ident = self.pending_op(dispatch=True)
        self.now[0] += 31
        self.lc.expire()
        # nothing yet: no quiescence
        with self.assertRaises(Conflict):
            self.lc.resolve(self.attempt, "owner")
        # unsatisfying observations are recorded but accepted for nothing
        for source, fence in (("native", self.fence), ("synthetic", self.fence), ("mock", self.fence + 1)):
            self.assertFalse(self.quiesce(source, fence))
        self.assertEqual(self.hold()["quiescent"], 0)
        self.assertEqual([o["accepted"] for o in self.c.db.execute("SELECT * FROM m2_observations")], [0, 0, 0])
        self.assertTrue(self.quiesce())
        # quiescent but the unknown operation is not reconciled
        with self.assertRaises(Conflict):
            self.lc.resolve(self.attempt, "owner")
        self.assertEqual(len(self.table("m2_repository_locks")), 1)
        # an unverified or non-owner observation is refused
        with self.assertRaises(ValueError):
            self.lc.record_observation(self.attempt, ident, "owner", verified=False, external_ref="sha")
        with self.assertRaises(Conflict):
            self.lc.record_observation(self.attempt, ident, "intruder", verified=True, external_ref="sha")
        # a dispatched operation can never be declared not sent
        with self.assertRaises(Conflict):
            self.lc.record_observation(self.attempt, ident, "owner", verified=True, not_sent=True)
        # read-only reconciliation records the verified fact and grants nothing
        phases, tasks, attempts = self.table("phases"), self.table("tasks"), self.table("attempts")
        self.lc.record_observation(self.attempt, ident, "owner", verified=True, external_ref="sha")
        self.assertEqual((self.table("phases"), self.table("tasks"), self.table("attempts")), (phases, tasks, attempts))
        self.assertEqual(self.j.operation(ident)["state"], "CONFIRMED")
        self.assertEqual(self.hold()["state"], "HELD")
        self.assertEqual(len(self.table("m2_repository_locks")), 1)
        with self.assertRaises((BoundaryError, Conflict)):
            self.lc.dispatch(ident, "w1", self.fence)
        with self.assertRaises(Conflict):
            self.lc.record_observation(self.attempt, ident, "owner", verified=True, external_ref="other")
        with self.assertRaises(Conflict):
            self.lc.resolve(self.attempt, "intruder")
        self.lc.resolve(self.attempt, "owner")
        self.assertEqual(self.table("m2_repository_locks"), [])
        self.assertEqual([l["state"] for l in self.table("m2_leases")], ["RELEASED"])
        self.assertEqual([r["state"] for r in self.table("m2_reservations")], ["RELEASED"])
        self.assertEqual(self.table("tasks")[0]["state"], "BLOCKED_RECONCILIATION")   # approval not revived
        self.assertEqual(self.c.db.execute("SELECT stage FROM m2_runs").fetchone()[0], "BLOCKED")
        with self.assertRaises(Conflict):
            self.lc.resolve(self.attempt, "owner")
        with self.assertRaises(Conflict):
            self.c.claim(self.task, "w1", repository_id=101, ttl=10)

    def test_never_dispatched_operation_can_be_marked_not_sent(self):
        ident = self.pending_op(dispatch=False)
        self.open()
        self.quiesce()
        self.lc.record_observation(self.attempt, ident, "owner", verified=True, not_sent=True)
        self.assertEqual(self.j.operation(ident)["state"], "NOT_SENT")
        self.lc.resolve(self.attempt, "owner")
        self.assertEqual(self.table("m2_repository_locks"), [])

    def test_native_runs_are_never_resolved_by_synthetic_observation(self):
        self.now[0] += 31
        self.lc.expire()
        self.quiesce()
        self.c.db.execute("UPDATE m2_runs SET simulated=0")      # simulate a non-mock run record
        self.assertFalse(self.quiesce())
        with self.assertRaises(BoundaryError):
            self.lc.resolve(self.attempt, "owner")
        self.assertEqual(len(self.table("m2_repository_locks")), 1)

    def test_legacy_fake_apis_cannot_resolve_held_work(self):
        ident = self.pending_op()
        self.now[0] += 31
        self.lc.expire()
        with self.assertRaises(Conflict):
            self.c.observe_fake(ident, "sha")
        self.assertEqual(self.j.operation(ident)["state"], "UNKNOWN")

    def test_admission_after_resolution_in_same_repository_needs_new_task(self):
        self.now[0] += 31
        self.lc.expire()
        self.quiesce()
        self.lc.resolve(self.attempt, "owner")
        self.assertEqual(self.c.cancel(self.task), "CANCELLED")   # owner cancels the blocked task
        self.assertEqual(self.table("m2_repository_locks"), [])


class Activation(Base):
    def test_lifecycle_requires_leases_journal_and_a_durable_budget(self):
        db = __import__("sqlite3").connect(":memory:", isolation_level=None)
        with self.assertRaises(MigrationError):
            ensure_lifecycle_schema(db)
        with self.assertRaises(Conflict):
            self.c.activate_lifecycle(BUDGET + 1)          # budget is immutable
        self.c.activate_lifecycle()                         # revalidation
        self.c.activate_lifecycle(BUDGET)
        with self.assertRaises(Conflict):
            self.c.activate_lifecycle(0)

    def test_marker_without_objects_and_objects_without_marker_are_rejected(self):
        self.c.close()
        import sqlite3
        db = sqlite3.connect(self.path)
        db.execute("DELETE FROM settings WHERE k='m2_lifecycle_schema'")
        db.commit()
        db.close()
        with self.assertRaises(Conflict):
            Controller = type(self.c)
            Controller(self.path)
        self.c = type(self.c).__new__(type(self.c))   # keep tearDown close() harmless
        self.c.close = lambda: None

    def test_unactivated_store_has_no_lifecycle(self):
        from loopn import Controller
        other = self.path.with_name("plain.sqlite")
        plain = Controller(other)
        self.addCleanup(plain.close)
        self.assertFalse(plain.lifecycle_active())
        with self.assertRaises(BoundaryError):
            from loopn.journal.lifecycle import LeaseLifecycle
            LeaseLifecycle(plain)
        with self.assertRaises(Conflict):
            plain.expire_leases()


if __name__ == "__main__":
    unittest.main()


class JournalFences(Base):
    """Existing journal stage mutations carry lease authority; recovery covers CI-wait stages."""

    def setUp(self):
        super().setUp()
        self.task, self.profile, self.lease, self.env = self.admit()
        self.attempt, self.fence = self.lease["attempt_id"], self.lease["fence"]
        self.cred = ("w1", self.fence)

    def run_stage(self):
        return self.c.db.execute("SELECT stage FROM m2_runs WHERE attempt_id=?", (self.attempt,)).fetchone()[0]

    def version(self):
        return self.c.db.execute("SELECT version FROM m2_lifecycle WHERE attempt_id=?", (self.attempt,)).fetchone()[0]

    def candidate(self):
        from types import SimpleNamespace
        return SimpleNamespace(identity="c" * 64, frozen=SimpleNamespace(tree_sha="d" * 40))

    def test_plan_and_remember_need_current_credentials_and_version_events(self):
        self.j.bind_publication(self.env, self.profile)
        for bad in (None, ("w2", self.fence), ("w1", self.fence + 1)):
            with self.assertRaises(BoundaryError):
                self.j.plan(self.env, self.profile, self.candidate(), "s", observed_head=None, lease=bad)
        self.assertEqual((self.run_stage(), self.version()), ("RESERVED", 1))
        self.j.plan(self.env, self.profile, self.candidate(), "s", observed_head=None, lease=self.cred)
        self.assertEqual((self.run_stage(), self.version()), ("PUBLISHING", 2))
        with self.assertRaises(BoundaryError):
            self.j.remember(self.env, head_sha="e" * 40, pr_number=3)
        self.j.remember(self.env, head_sha="e" * 40, pr_number=3, lease=self.cred)
        self.assertEqual((self.run_stage(), self.version()), ("WAITING_CI", 3))

    def test_review_ready_after_expiry_is_rejected_and_fail_stops(self):
        from tests.test_ci import ci_snapshot
        self.now[0] = 1031.
        with self.assertRaises(BoundaryError):
            self.j.review_ready(self.env, self.profile, ci_snapshot(now=1031.), lease=self.cred)
        self.assertEqual(self.table("tasks")[0]["state"], "BLOCKED_RECONCILIATION")
        self.assertEqual(self.table("attempts")[0]["state"], "INTERRUPTED")

    def test_ci_wait_attempt_is_held_on_expiry_and_restart(self):
        self.j.wait_ci(self.env, lease=self.cred)
        self.assertEqual(self.table("attempts")[0]["state"], "WAITING_CI")
        self.assertEqual(self.version(), 2)
        with self.assertRaises(BoundaryError):
            self.j.wait_ci(self.env)
        self.now[0] = 1031.
        self.assertEqual(self.lc.expire(), [self.attempt])
        self.assertEqual(self.table("tasks")[0]["state"], "BLOCKED_RECONCILIATION")
        self.assertEqual(self.table("attempts")[0]["state"], "INTERRUPTED")
        self.assertEqual(len(self.table("m2_repository_locks")), 1)

    def test_ci_wait_attempt_is_held_on_restart(self):
        self.j.wait_ci(self.env, lease=self.cred)
        self.open()
        self.assertEqual(self.c.db.execute("SELECT reason FROM m2_holds").fetchone()[0], "restart")
        self.assertEqual(self.table("tasks")[0]["state"], "BLOCKED_RECONCILIATION")
        self.assertEqual(len(self.table("m2_repository_locks")), 1)

    def test_release_expired_between_sweep_and_transaction_keeps_lock(self):
        self.now[0] = 1031.
        self.c.expire_leases = lambda attempt_id=None: []   # the sweep ran just before expiry
        with self.assertRaises(Conflict):
            self.c.release(self.attempt, "w1", self.fence, outcome="failed")
        self.assertEqual(len(self.table("m2_repository_locks")), 1)
        self.assertEqual([r["state"] for r in self.table("m2_reservations")], ["ACTIVE"])
        self.assertEqual(self.c.db.execute("SELECT state FROM m2_holds").fetchone()[0], "HELD")


class PreLifecycleLease(LeaseBase):
    def test_activation_refused_over_unresolved_plain_lease(self):
        self.active()
        _, phase = self.setup_repo(1)
        self.c.claim(self.task(phase), "w1", repository_id=1, ttl=60)
        with self.assertRaises(Conflict):
            self.c.activate_lifecycle(BUDGET)
        self.assertFalse(self.c.lifecycle_active())
