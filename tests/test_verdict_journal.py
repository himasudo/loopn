"""Offline tests: durable verdict evidence on disposable checkout-local databases."""
import dataclasses
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

from loopn import Controller
from loopn.engineering.contracts import BoundaryError
from loopn.engineering.journal import EngineeringJournal
from loopn.journal.verdicts import VerdictConflict, VerdictJournal
from loopn.verify import evidence as ev
from loopn.verify import advisory as adv
from loopn.verify import verdict as v
from tests import test_verify_verdict as tv
from tests.test_merge_observation import make_profile

ROOT = Path(__file__).resolve().parent.parent
BASE = "6" * 40


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-verdict-", dir=ROOT)
        os.chmod(self.temp.name, 0o700)
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "c.sqlite"
        self.profile = make_profile()
        self.policy = self.profile.identity
        self.now = [1000.]

    def open(self):
        c = Controller(self.path, clock=lambda: self.now[0])
        self.addCleanup(c.close)
        return c

    def populate(self, c, journal):
        project = c.project("Fixture", 101, self.profile.document)
        manifest = {"scope": {"paths": ["src/**"], "network": "none"},
                    "limits": {"max_attempts": 3, "runtime_seconds": 60},
                    "tasks": [{"id": "change", "kind": "code", "depends_on": [], "acceptance": "bounded"}]}
        phase = c.phase(project, 1, manifest)
        c.decide(c.request_approval(phase, "owner"), "owner", grant=True)
        self.task = c.read("tasks")[0]["id"]
        self.env = journal.reserve_simulated(self.task, self.profile, base_sha=BASE)
        self.attempt = self.env.attempt_id

    def spec(self, **kw):
        kw.setdefault("policy_id", self.policy)
        return tv.spec(**kw)

    def evidence(self, **kw):
        kw.setdefault("policy_id", self.policy)
        return tv.inp(**kw)

    def fresh(self):
        c = self.open()
        j = EngineeringJournal(c)
        c.activate_verdicts()
        self.populate(c, j)
        return c, j, VerdictJournal(c)

    def events(self, c):
        return [r for r in c.read("events") if r["action"] == "m2_verdict_recorded"]


class RecordTests(Base):
    def test_pass_recorded_with_exact_bindings(self):
        c, j, vj = self.fresh()
        rec = vj.record(self.spec(), self.evidence(), attempt_id=self.attempt)
        self.assertEqual((rec.verdict, rec.reasons, rec.passed), ("pass", (), True))
        self.assertEqual((rec.attempt_id, rec.generation, rec.candidate_id, rec.base_sha, rec.tree_hash,
                          rec.profile_id, rec.policy_id, rec.repetitions, rec.simulated),
                         (self.attempt, c.generation, tv.CAND, BASE, tv.TREE, tv.PROF, self.policy, 2, True))
        self.assertEqual(rec.command_hash, ev.command_hash(tv.CMDS))
        self.assertEqual(len(self.events(c)), 1)

    def test_decision_recomputed_not_trusted(self):
        c, j, vj = self.fresh()
        e = self.evidence(gates=tv.gates(secret_scan=v.GATE_FAILED))
        rec = vj.record(self.spec(), e, attempt_id=self.attempt)
        self.assertEqual(rec.verdict, "blocked")
        self.assertIn(v.R_GATE_FAILED + v.GATE_SECRETS, rec.reasons)
        with self.assertRaises(ev.EvidenceError):  # a forged pass with reasons is not representable
            dataclasses.replace(rec, verdict="pass")
        with self.assertRaises(ev.EvidenceError):
            dataclasses.replace(rec, verdict="incomplete")

    def test_all_verdicts_survive_reopen(self):
        cases = {
            "pass": self.evidence(),
            "blocked": self.evidence(gates=tv.gates(scope=v.GATE_FAILED)),
            "incomplete": self.evidence(outcomes=(tv.outcome("cmd-a"),)),
            "pending-review": self.evidence(advisory=tv.advisory("review", 5)),
        }
        specs = {k: self.spec() for k in cases}
        specs["pending-review"] = self.spec(action="review")
        for verdict, e in cases.items():
            with self.subTest(verdict=verdict):
                self.path = Path(self.temp.name) / (verdict + ".sqlite")
                c, j, vj = self.fresh()
                rec = vj.record(specs[verdict], e, attempt_id=self.attempt)
                self.assertEqual(rec.verdict, verdict)
                c.close()
                c = self.open()
                vj = VerdictJournal(c)
                got = vj.lookup(specs[verdict], attempt_id=self.attempt, generation=rec.generation,
                                base_sha=BASE, simulated=True)
                self.assertEqual(got, rec)
                self.assertLessEqual(len(got.reasons), len(v.REASONS))
                self.assertFalse(vj.is_current(got))

    def test_historical_record_does_not_restore_authority(self):
        c, j, vj = self.fresh()
        rec = vj.record(self.spec(), self.evidence(), attempt_id=self.attempt)
        c.close()
        c = self.open()
        j = EngineeringJournal(c)
        vj = VerdictJournal(c)
        got = vj.lookup(self.spec(), attempt_id=self.attempt, generation=rec.generation, base_sha=BASE, simulated=True)
        self.assertFalse(vj.is_current(got))
        with self.assertRaises(BoundaryError):
            j.require_authority(self.env, self.profile)
        with self.assertRaises(BoundaryError):  # cannot add/alter verdicts for a past generation
            vj.record(self.spec(), self.evidence(), attempt_id=self.attempt)

    def test_idempotent_identical_write(self):
        c, j, vj = self.fresh()
        a = vj.record(self.spec(), self.evidence(), attempt_id=self.attempt)
        b = vj.record(self.spec(), self.evidence(), attempt_id=self.attempt)
        self.assertEqual(a, b)
        self.assertEqual(c.db.execute("SELECT COUNT(*) FROM m2_verdicts").fetchone()[0], 1)
        self.assertEqual(len(self.events(c)), 1)

    def test_conflicting_evidence_rolls_back(self):
        c, j, vj = self.fresh()
        first = vj.record(self.spec(), self.evidence(), attempt_id=self.attempt)
        before = c.read("events")
        for spec, e in [(self.spec(), self.evidence(gates=tv.gates(scope=v.GATE_FAILED))),
                        (self.spec(reps=3), self.evidence()),
                        (self.spec(tree_hash="tree-other"), self.evidence(tree_hash="tree-other")),
                        (self.spec(candidate_id="cand-2"), self.evidence(candidate_id="cand-2")),
                        (self.spec(profile_id="prof-2"), self.evidence(profile_id="prof-2")),
                        (self.spec(cmds=("cmd-a",)), self.evidence(outcomes=(tv.outcome("cmd-a"),)))]:
            with self.assertRaises(VerdictConflict):
                vj.record(spec, e, attempt_id=self.attempt)
        self.assertEqual(c.read("events"), before)
        self.assertEqual(vj.lookup(self.spec(), attempt_id=self.attempt, generation=first.generation,
                                   base_sha=BASE, simulated=True), first)

    def test_policy_must_match_admitted_subject(self):
        c, j, vj = self.fresh()
        with self.assertRaises(VerdictConflict):
            vj.record(self.spec(policy_id="policy-x"), self.evidence(policy_id="policy-x"), attempt_id=self.attempt)
        self.assertEqual(c.db.execute("SELECT COUNT(*) FROM m2_verdicts").fetchone()[0], 0)

    def test_event_failure_rolls_back_verdict(self):
        c, j, vj = self.fresh()
        with mock.patch.object(c, "event", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                vj.record(self.spec(), self.evidence(), attempt_id=self.attempt)
        self.assertEqual(c.db.execute("SELECT COUNT(*) FROM m2_verdicts").fetchone()[0], 0)
        self.assertEqual(self.events(c), [])
        vj.record(self.spec(), self.evidence(), attempt_id=self.attempt)
        self.assertEqual(len(self.events(c)), 1)

    def test_unknown_attempt_and_malformed_inputs_rejected(self):
        c, j, vj = self.fresh()
        with self.assertRaises(BoundaryError):
            vj.record(self.spec(), self.evidence(), attempt_id="nope")
        with self.assertRaises(BoundaryError):
            vj.record(object(), self.evidence(), attempt_id=self.attempt)
        with self.assertRaises(BoundaryError):
            vj.record(self.spec(), object(), attempt_id=self.attempt)
        self.assertEqual(c.db.execute("SELECT COUNT(*) FROM m2_verdicts").fetchone()[0], 0)

    def test_no_raw_content_retained(self):
        c, j, vj = self.fresh()
        findings = tuple(adv.Finding("secret/" + tv.SECRET + ".py", 1, adv.BROAD_EXCEPT) for _ in range(1))
        a = tv.pol.decide(adv.AdvisoryResult(True, findings, ()), tv.pol.AdvisoryPolicy("annotate", 3))
        vj.record(self.spec(), self.evidence(advisory=a), attempt_id=self.attempt)
        dump = repr(c.db.execute("SELECT * FROM m2_verdicts").fetchall()[0:1] and
                    [tuple(r) for r in c.db.execute("SELECT * FROM m2_verdicts")]) + repr(self.events(c))
        self.assertNotIn(tv.SECRET, dump)
        self.assertNotIn("secret/", dump)
        cols = [r[1] for r in c.db.execute("PRAGMA table_info(m2_verdicts)")]
        self.assertFalse({"document", "transcript", "source", "output"} & set(cols))


class LookupTests(Base):
    def test_exact_match_and_each_alteration_rejected(self):
        c, j, vj = self.fresh()
        rec = vj.record(self.spec(), self.evidence(), attempt_id=self.attempt)
        good = dict(attempt_id=self.attempt, generation=rec.generation, base_sha=BASE, simulated=True)
        self.assertEqual(vj.lookup(self.spec(), **good), rec)
        alterations = [
            (self.spec(), dict(good, base_sha="7" * 40)),
            (self.spec(tree_hash="tree-x"), good),
            (self.spec(cmds=("cmd-a", "cmd-c")), good),
            (self.spec(reps=3), good),
            (self.spec(profile_id="prof-x"), good),
            (self.spec(policy_id="policy-x"), good),
            (self.spec(candidate_id="cand-x"), good),
            (self.spec(), dict(good, simulated=False)),
            (self.spec(), dict(good, generation=rec.generation + 1)),
        ]
        for i, (spec, kw) in enumerate(alterations):
            with self.subTest(i=i), self.assertRaises(VerdictConflict):
                vj.lookup(spec, **kw)
        self.assertIsNone(vj.lookup(self.spec(), **dict(good, attempt_id="other-attempt")))

    def test_advisory_policy_action_and_threshold_are_bound(self):
        c, j, vj = self.fresh()
        a = tv.pol.decide(adv.AdvisoryResult(True, (adv.Finding("src/a.py", 1, adv.BROAD_EXCEPT),), ()),
                          tv.pol.AdvisoryPolicy("annotate", 3))
        rec = vj.record(self.spec(), self.evidence(advisory=a), attempt_id=self.attempt)
        self.assertTrue(rec.passed)
        good = dict(attempt_id=self.attempt, generation=rec.generation, base_sha=BASE, simulated=True)
        self.assertEqual(vj.lookup(self.spec(), **good), rec)
        for changed in (self.spec(action="block"), self.spec(advisory_policy=tv.pol.AdvisoryPolicy("annotate", 4))):
            with self.assertRaises(VerdictConflict):
                vj.lookup(changed, **good)

    def test_tampered_row_fails_closed(self):
        c, j, vj = self.fresh()
        rec = vj.record(self.spec(), self.evidence(), attempt_id=self.attempt)
        good = dict(attempt_id=self.attempt, generation=rec.generation, base_sha=BASE, simulated=True)
        c.db.execute("UPDATE m2_verdicts SET reasons='VER-BOGUS'")
        with self.assertRaises(BoundaryError):
            vj.lookup(self.spec(), **good)
        c.db.execute("UPDATE m2_verdicts SET reasons='VER-TESTS-FAILED'")  # pass with reasons -> inconsistent
        with self.assertRaises(BoundaryError):
            vj.lookup(self.spec(), **good)
        c.db.execute("UPDATE m2_verdicts SET reasons='',verdict='blocked'")
        with self.assertRaises(BoundaryError):
            vj.lookup(self.spec(), **good)


class RecordShapeTests(unittest.TestCase):
    def test_record_validation(self):
        base = dict(attempt_id="a", generation=1, candidate_id="c", base_sha=BASE, tree_hash="t",
                    command_hash="0" * 64, repetitions=1, profile_id="p", policy_id="q", advisory_hash="2" * 64,
                    simulated=True, verdict="pass", reasons=(), evidence_hash="1" * 64)
        ev.VerdictRecord(**base)
        for k, bad in [("generation", True), ("generation", -1), ("repetitions", 0), ("repetitions", 11),
                       ("simulated", 1), ("base_sha", "abc"), ("command_hash", "x"), ("advisory_hash", "x"), ("reasons", ["a"]),
                       ("verdict", "ok"), ("attempt_id", "a b")]:
            with self.subTest(k=k, bad=bad), self.assertRaises(ev.EvidenceError):
                ev.VerdictRecord(**dict(base, **{k: bad}))

    def test_verdict_from_reasons_matches_decide(self):
        for e in (tv.inp(), tv.inp(gates=tv.gates(scope=v.GATE_FAILED)), tv.inp(outcomes=(tv.outcome("cmd-a"),)),
                  tv.inp(advisory=tv.advisory("review", 5), ), tv.inp(policy_id="zzz")):
            d = v.decide(tv.spec(action="review") if e.advisory.action == "review" else tv.spec(), e)
            self.assertEqual(ev.verdict_from_reasons(d.reasons), d.verdict)


if __name__ == "__main__":
    unittest.main()
