"""Offline tests: fenced lease lifecycle, admission and budget. Disposable checkout-local databases only."""
import dataclasses
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

from loopn import Conflict, Controller
from loopn.engineering.contracts import BoundaryError
from loopn.engineering.journal import EngineeringJournal
from loopn.journal.lifecycle import AdmissionDeferred, LeaseLifecycle
from loopn.journal.verdicts import VerdictJournal
from loopn.sandbox import admission as a
from tests import test_verify_verdict as tv
from tests.test_merge_observation import make_profile

ROOT = Path(__file__).resolve().parent.parent
BASE = "6" * 40
GIB = 1 << 30
BUDGET = 8 * GIB
POLICY = a.AdmissionPolicy(reserve_bytes=GIB, min_available_bytes=GIB, max_pressure_avg10=10.0,
                           max_request_bytes=4 * GIB)
OBS = a.MemoryObservation(64 * GIB, 0, None, 0.0)


def manifest():
    return {"scope": {"paths": ["src/**"], "network": "none"},
            "limits": {"max_attempts": 3, "runtime_seconds": 60},
            "tasks": [{"id": "change", "kind": "code", "depends_on": [], "acceptance": "bounded"}]}


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-lifecycle-", dir=ROOT)
        os.chmod(self.temp.name, 0o700)
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "c.sqlite"
        self.now = [1000.]
        self.profile = make_profile()
        self.c = self.j = self.vj = self.lc = None
        self.open(first=True)

    def open(self, first=False):
        if self.c is not None:
            self.c.close()
        self.c = Controller(self.path, clock=lambda: self.now[0])
        self.addCleanup(self.c.close)
        self.j = EngineeringJournal(self.c)
        if first:
            self.c.activate_verdicts()
            self.c.activate_leases()
            self.c.activate_lifecycle(BUDGET)
            self.c.register_worker("w1")
            self.c.register_worker("w2")
        self.vj = VerdictJournal(self.c)
        self.lc = LeaseLifecycle(self.c, self.j, self.vj)
        return self.c

    def approve(self, repo=101, profile=None):
        profile = profile or dataclasses.replace(self.profile, repository_id=repo)
        project = self.c.project("P%d" % repo, repo, profile.document)
        phase = self.c.phase(project, 1, manifest())
        self.c.decide(self.c.request_approval(phase, "owner"), "owner", grant=True)
        task = next(t for t in self.c.read("tasks") if t["phase_id"] == phase)["id"]
        return task, profile

    def admit(self, repo=101, worker="w1", nbytes=GIB, observation=OBS, ttl=30):
        task, profile = self.approve(repo)
        lease, env = self.lc.admit(task, worker, repository_id=repo, ttl=ttl, profile=profile, base_sha=BASE,
                                   requested_bytes=nbytes, policy=POLICY, observation=observation)
        return task, profile, lease, env

    def table(self, name):
        if name == "m2_runs":
            return [dict(r) for r in self.c.db.execute("SELECT * FROM m2_runs")]
        return self.c.read(name)

    def snapshot(self):
        return {t: sorted(map(repr, self.table(t))) for t in
                ("tasks", "attempts", "m2_leases", "m2_repository_locks", "m2_reservations", "m2_lifecycle", "m2_runs",
                 "m2_holds", "operations", "outbox")}


class AdmissionTests(Base):
    def test_admit_creates_lease_run_reservation_and_lifecycle_together(self):
        task, profile, lease, env = self.admit()
        self.assertEqual(env.attempt_id, lease["attempt_id"])
        self.assertEqual([r["stage"] for r in self.table("m2_runs")], ["RESERVED"])
        self.assertEqual([(r["bytes"], r["state"]) for r in self.table("m2_reservations")], [(GIB, "ACTIVE")])
        self.assertEqual(self.table("m2_lifecycle")[0]["version"], 1)
        self.assertTrue(self.c.repository_locked(self.c.db.cursor(), 101))
        self.assertEqual(self.c.db.execute("SELECT 1 FROM m2_slot").fetchone(), None)

    def test_plain_claim_refused_once_lifecycle_active(self):
        task, _ = self.approve()
        with self.assertRaises(Conflict):
            self.c.claim(task, "w1", repository_id=101, ttl=30)
        self.assertEqual(self.table("attempts"), [])

    def test_deferral_and_invalid_observations_write_nothing(self):
        task, profile = self.approve()
        before = self.snapshot()
        events = len(self.table("events"))
        bad = (a.MemoryObservation(GIB, 0, None, 0.0),          # defers: insufficient available memory
               a.MemoryObservation(64 * GIB, 0, None, 99.0),    # defers: pressure
               None, "observation", 7,                          # invalid observation objects
               lambda: (_ for _ in ()).throw(a.AdmissionError("unreadable", "injected")))
        for observation in bad:
            with self.assertRaises(AdmissionDeferred, msg=repr(observation)):
                self.lc.admit(task, "w1", repository_id=101, ttl=30, profile=profile, base_sha=BASE,
                              requested_bytes=GIB, policy=POLICY, observation=observation)
        with self.assertRaises(AdmissionDeferred):
            self.lc.admit(task, "w1", repository_id=101, ttl=30, profile=profile, base_sha=BASE,
                          requested_bytes=0, policy=POLICY, observation=OBS)
        with self.assertRaises(AdmissionDeferred):
            self.lc.admit(task, "w1", repository_id=101, ttl=30, profile=profile, base_sha=BASE,
                          requested_bytes=True, policy=POLICY, observation=OBS)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(self.table("events")), events)
        self.assertEqual(self.c.read("tasks")[0]["state"], "QUEUED")

    def test_injected_observer_is_used(self):
        task, profile = self.approve()
        calls = []
        lease, _ = self.lc.admit(task, "w1", repository_id=101, ttl=30, profile=profile, base_sha=BASE,
                                 requested_bytes=GIB, policy=POLICY, observation=lambda: calls.append(1) or OBS)
        self.assertEqual(calls, [1])
        self.assertEqual(lease["worker_id"], "w1")

    def test_reservations_cannot_oversubscribe_budget(self):
        self.admit(101, nbytes=4 * GIB)
        self.admit(102, "w2", nbytes=4 * GIB)
        task, profile = self.approve(103)
        with self.assertRaises(AdmissionDeferred) as cm:
            self.lc.admit(task, "w1", repository_id=103, ttl=30, profile=profile, base_sha=BASE,
                          requested_bytes=GIB, policy=POLICY, observation=OBS)
        self.assertEqual(cm.exception.decision.reasons, ("reservation_budget_exhausted",))
        self.assertEqual(sum(r["bytes"] for r in self.table("m2_reservations") if r["state"] == "ACTIVE"), BUDGET)

    def test_outstanding_reservations_count_against_live_observation(self):
        tight = a.MemoryObservation(5 * GIB, 0, None, 0.0)
        self.admit(101, nbytes=2 * GIB, observation=tight)    # 5 >= 2+1 reserve, 5-2 >= 1
        task, profile = self.approve(102)
        with self.assertRaises(AdmissionDeferred) as cm:      # effective 3 GiB cannot cover 3 GiB plus reserve
            self.lc.admit(task, "w2", repository_id=102, ttl=30, profile=profile, base_sha=BASE,
                          requested_bytes=3 * GIB, policy=POLICY, observation=tight)
        self.assertIn(a.R_INSUFFICIENT_AVAILABLE, cm.exception.decision.reasons)

    def test_reservation_is_durable_across_restart_and_released_on_release(self):
        self.admit(nbytes=4 * GIB)
        self.admit(102, "w2", nbytes=4 * GIB)
        self.open()
        task, profile = self.approve(103)
        with self.assertRaises(AdmissionDeferred):
            self.lc.admit(task, "w1", repository_id=103, ttl=30, profile=profile, base_sha=BASE,
                          requested_bytes=GIB, policy=POLICY, observation=OBS)

    def test_release_frees_reservation_and_lock(self):
        _, _, lease, _ = self.admit()
        self.c.release(lease["attempt_id"], "w1", lease["fence"], outcome="passed")
        self.assertEqual([r["state"] for r in self.table("m2_reservations")], ["RELEASED"])
        self.assertEqual(self.table("m2_repository_locks"), [])

    def test_unregistered_worker_and_wrong_repository_leave_no_residue(self):
        task, profile = self.approve()
        before = self.snapshot()
        with self.assertRaises(Conflict):
            self.lc.admit(task, "ghost", repository_id=101, ttl=30, profile=profile, base_sha=BASE,
                          requested_bytes=GIB, policy=POLICY, observation=OBS)
        with self.assertRaises(Conflict):
            self.lc.admit(task, "w1", repository_id=102, ttl=30, profile=profile, base_sha=BASE,
                          requested_bytes=GIB, policy=POLICY, observation=OBS)
        other = dataclasses.replace(profile, repository_id=102)
        with self.assertRaises(BoundaryError):
            self.lc.admit(task, "w1", repository_id=101, ttl=30, profile=other, base_sha=BASE,
                          requested_bytes=GIB, policy=POLICY, observation=OBS)
        self.assertEqual(self.snapshot(), before)


class FenceTests(Base):
    def setUp(self):
        super().setUp()
        self.task, self.profile, self.lease, self.env = self.admit()
        self.attempt, self.fence = self.lease["attempt_id"], self.lease["fence"]

    def intent(self):
        self.lc.advance(self.attempt, "w1", self.fence, "PUBLISHING")
        ident = self.j.intent(self.env, self.profile, "CREATE_REF", {"ref": "x"}, lease=("w1", self.fence))
        return ident

    def rejects_all(self, worker, fence, attempt=None):
        attempt = attempt or self.attempt
        ident = self.intent_id
        with self.assertRaises(Conflict):
            self.lc.advance(attempt, worker, fence, "EXECUTING")
        with self.assertRaises(Conflict):
            self.c.heartbeat(attempt, worker, fence, ttl=10)
        if attempt == self.attempt:  # a dispatch names its attempt through the operation it starts
            with self.assertRaises((BoundaryError, Conflict)):
                self.lc.dispatch(ident, worker, fence)
        with self.assertRaises((BoundaryError, Conflict)):
            self.lc.record_verdict(tv.spec(policy_id=self.profile.identity), tv.inp(policy_id=self.profile.identity),
                                   attempt_id=attempt, worker_id=worker, fence=fence)
        with self.assertRaises(Conflict):
            self.c.release(attempt, worker, fence, outcome="failed")

    def test_wrong_worker_fence_and_attempt_rejected_everywhere(self):
        self.intent_id = self.intent()
        before = self.snapshot()
        self.rejects_all("w2", self.fence)
        self.rejects_all("w1", self.fence + 1)
        self.rejects_all("w1", self.fence, attempt="0" * 32)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.j.operation(self.intent_id)["dispatch_state"], "PENDING")

    def test_current_credentials_work(self):
        ident = self.intent()
        self.lc.dispatch(ident, "w1", self.fence)
        self.assertEqual(self.j.operation(ident)["dispatch_state"], "DISPATCHING")
        rec = self.lc.record_verdict(tv.spec(policy_id=self.profile.identity), tv.inp(policy_id=self.profile.identity),
                                     attempt_id=self.attempt, worker_id="w1", fence=self.fence)
        self.assertEqual(rec.verdict, "pass")

    def test_legacy_entry_points_cannot_bypass_fences(self):
        ident = self.intent()
        with self.assertRaises(BoundaryError):
            self.j.begin_dispatch(ident)
        with self.assertRaises(BoundaryError):
            self.vj.record(tv.spec(policy_id=self.profile.identity), tv.inp(policy_id=self.profile.identity),
                           attempt_id=self.attempt)
        with self.assertRaises(Conflict):
            self.c.intent_fake(self.attempt, "k", "FAKE_PUSH", {})
        with self.assertRaises(Conflict):
            self.c.finish_fake(self.attempt, outcome="passed")

    def test_stale_credentials_after_restart_rejected(self):
        ident = self.intent()
        self.open()
        self.intent_id = ident
        before = self.snapshot()
        self.rejects_all("w1", self.fence)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.j.operation(ident)["dispatch_state"], "HELD")

    def test_expired_lease_rejected_and_fails_stop_durably(self):
        self.intent_id = self.intent()
        self.now[0] += 31
        with self.assertRaises(Conflict):
            self.lc.advance(self.attempt, "w1", self.fence, "EXECUTING")
        self.assertEqual(self.c.read("attempts")[0]["state"], "INTERRUPTED")
        self.assertEqual(self.c.read("tasks")[0]["state"], "BLOCKED_RECONCILIATION")
        self.assertEqual([h["reason"] for h in self.table("m2_holds")], ["expired"])
        self.rejects_all("w1", self.fence)

    def test_revoked_approval_or_policy_change_rejects_worker_writes(self):
        self.intent_id = self.intent()
        self.c.change_policy(self.c.read("projects")[0]["id"], {"max_cost": 1})
        with self.assertRaises(Conflict):
            self.lc.advance(self.attempt, "w1", self.fence, "EXECUTING")
        with self.assertRaises((BoundaryError, Conflict)):
            self.lc.dispatch(self.intent_id, "w1", self.fence)

    def test_stage_and_versioned_event_commit_together(self):
        self.assertEqual(self.lc.advance(self.attempt, "w1", self.fence, "PREPARING", "ok"), 2)
        self.assertEqual(self.lc.advance(self.attempt, "w1", self.fence, "VERIFYING"), 3)
        stages = [e for e in self.table("events") if e["action"] == "m2_stage"]
        self.assertEqual([("PREPARING", 2), ("VERIFYING", 3)],
                         [(json.loads(e["detail"])["stage"], json.loads(e["detail"])["version"]) for e in stages])
        self.assertEqual(self.table("m2_runs")[0]["stage"], "VERIFYING")
        with self.assertRaises(Conflict):      # stages never move backward or repeat
            self.lc.advance(self.attempt, "w1", self.fence, "PREPARING")
        with self.assertRaises(ValueError):
            self.lc.advance(self.attempt, "w1", self.fence, "REVIEW_READY")
        with self.assertRaises(ValueError):
            self.lc.advance(self.attempt, "w1", self.fence, "EXECUTING", "x" * 129)
        self.assertEqual(len([e for e in self.table("events") if e["action"] == "m2_stage"]), 2)

    def test_event_failure_rolls_back_stage(self):
        original = self.c.event

        def failing(cursor, entity, ident, action, details):
            if action == "m2_stage":
                raise sqlite3.OperationalError("injected")
            return original(cursor, entity, ident, action, details)
        self.c.event = failing
        with self.assertRaises(sqlite3.OperationalError):
            self.lc.advance(self.attempt, "w1", self.fence, "EXECUTING")
        self.assertEqual(self.table("m2_runs")[0]["stage"], "RESERVED")
        self.assertEqual(self.table("m2_lifecycle")[0]["version"], 1)

    def test_heartbeat_never_exceeds_approved_deadlines(self):
        self.now[0] += 10
        self.assertEqual(self.c.heartbeat(self.attempt, "w1", self.fence, ttl=3600), 1060.)   # started 1000 + runtime 60
        self.now[0] = 1059
        self.assertEqual(self.c.heartbeat(self.attempt, "w1", self.fence, ttl=3600), 1060.)
        self.now[0] = 1060
        with self.assertRaises(Conflict):
            self.c.heartbeat(self.attempt, "w1", self.fence, ttl=10)
        self.assertEqual(self.c.read("attempts")[0]["state"], "INTERRUPTED")

    def test_heartbeat_capped_by_phase_authority(self):
        phase = self.c.read("phases")[0]
        self.c.db.execute("UPDATE phases SET authorized_until=? WHERE id=?", (1020., phase["id"]))
        self.now[0] = 1015
        self.assertEqual(self.c.heartbeat(self.attempt, "w1", self.fence, ttl=3600), 1020.)

    def test_initial_expiry_is_capped_by_deadline(self):
        self.assertEqual(self.lease["expires"], 1030.)
        task, profile, lease, _ = self.admit(102, "w2", ttl=3600)
        self.assertEqual(lease["expires"], 1060.)


if __name__ == "__main__":
    unittest.main()
