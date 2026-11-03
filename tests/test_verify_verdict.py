import dataclasses
import itertools
import random
import unittest

from loopn.verify import advisory as adv
from loopn.verify import advisory_policy as pol
from loopn.verify import run_tests as rt
from loopn.verify import verdict as v

CAND, TREE, PROF, POLID = "cand-1", "tree-abc", "prof-1", "policy-1"
CMDS = ("cmd-a", "cmd-b")
SECRET = "SECRET-token-123"


def spec(action="annotate", cmds=CMDS, reps=2, **kw):
    args = dict(candidate_id=CAND, tree_hash=TREE, profile_id=PROF, policy_id=POLID, required_commands=cmds,
                expected_repetitions=reps, advisory_policy=pol.AdvisoryPolicy(action, 3))
    args.update(kw)
    return v.VerdictSpec(**args)


def outcome(cmd="cmd-a", statuses=(0, 0), **kw):
    ident = dict(candidate_id=CAND, tree_hash=TREE, profile_id=PROF)
    ident.update(kw)
    sp = rt.RunSpec(ident["candidate_id"], ident["tree_hash"], ident["profile_id"], cmd, 2)
    obs = [rt.RunObservation(*sp.identity(), i, s is not None, s) for i, s in enumerate(statuses)]
    return rt.classify(sp, obs)


def advisory(action="annotate", n=0, complete=True):
    inc = () if complete else (adv.Incomplete("", adv.INC_INPUT),)
    f = tuple(adv.Finding("a.py", i + 1, adv.BROAD_EXCEPT) for i in range(n))
    return pol.decide(adv.AdvisoryResult(complete, f, inc), pol.AdvisoryPolicy(action, 3))


def gates(**over):
    return tuple(v.GateResult(g, over.get(g.replace("-", "_"), v.GATE_PASSED)) for g in v.GATES)


def inp(**kw):
    args = dict(candidate_id=CAND, tree_hash=TREE, profile_id=PROF, policy_id=POLID,
                outcomes=(outcome("cmd-a"), outcome("cmd-b")), advisory=advisory(), gates=gates())
    args.update(kw)
    return v.VerdictInput(**args)


class VerdictTests(unittest.TestCase):
    def run_(self, evidence=None, sp=None):
        return v.decide(sp or spec(), evidence or inp())

    def test_pass(self):
        d = self.run_()
        self.assertEqual((d.verdict, d.reasons, d.passed), (v.VERDICT_PASS, (), True))
        self.assertEqual((d.candidate_id, d.tree_hash, d.profile_id, d.policy_id), (CAND, TREE, PROF, POLID))

    def test_annotate_findings_pass_but_never_override_gates(self):
        e = inp(advisory=advisory("annotate", 2))
        self.assertEqual(self.run_(e).verdict, v.VERDICT_PASS)
        d = self.run_(inp(advisory=advisory("annotate", 2), gates=gates(secret_scan=v.GATE_FAILED)))
        self.assertEqual(d.verdict, v.VERDICT_BLOCKED)

    def test_gate_vocabulary_fixed(self):
        self.assertEqual(v.GATES, tuple(sorted(v.GATES)))
        self.assertEqual(len(v.GATES), 6)
        with self.assertRaises(v.VerdictError):
            v.GateResult("other", v.GATE_PASSED)
        with self.assertRaises(v.VerdictError):
            v.GateResult("scope", "ok")

    def test_each_failed_gate_blocks_under_every_action(self):
        for g in v.GATES:
            for action in pol.ADVISORY_ACTIONS:
                with self.subTest(g=g, action=action):
                    ev = inp(advisory=advisory(action), gates=tuple(
                        v.GateResult(x, v.GATE_FAILED if x == g else v.GATE_PASSED) for x in v.GATES))
                    d = self.run_(ev, spec(action))
                    self.assertEqual(d.verdict, v.VERDICT_BLOCKED)
                    self.assertIn(v.R_GATE_FAILED + g, d.reasons)

    def test_missing_gate_incomplete(self):
        for g in v.GATES:
            ev = inp(gates=tuple(x for x in gates() if x.gate != g))
            d = self.run_(ev)
            self.assertEqual(d.verdict, v.VERDICT_INCOMPLETE)
            self.assertEqual(d.reasons, (v.R_GATE_MISSING + g,))
        self.assertEqual(self.run_(inp(gates=())).verdict, v.VERDICT_INCOMPLETE)

    def test_incomplete_and_duplicate_gate(self):
        d = self.run_(inp(gates=gates(scope=v.GATE_INCOMPLETE)))
        self.assertEqual((d.verdict, d.reasons), (v.VERDICT_INCOMPLETE, (v.R_GATE_INCOMPLETE + "scope",)))
        d = self.run_(inp(gates=gates() + (v.GateResult("scope", v.GATE_PASSED),)))
        self.assertEqual((d.verdict, d.reasons), (v.VERDICT_INCOMPLETE, (v.R_GATE_DUPLICATE + "scope",)))
        d = self.run_(inp(gates=gates() + (v.GateResult("scope", v.GATE_FAILED),)))
        self.assertEqual(d.verdict, v.VERDICT_BLOCKED)
        self.assertIn(v.R_GATE_DUPLICATE + "scope", d.reasons)

    def test_failed_and_nondeterministic_tests_block(self):
        d = self.run_(inp(outcomes=(outcome("cmd-a", (1, 1)), outcome("cmd-b"))))
        self.assertEqual((d.verdict, d.reasons), (v.VERDICT_BLOCKED, (v.R_TESTS_FAILED,)))
        d = self.run_(inp(outcomes=(outcome("cmd-a", (0, 1)), outcome("cmd-b"))))
        self.assertEqual((d.verdict, d.reasons), (v.VERDICT_BLOCKED, (v.R_NONDETERMINISTIC,)))

    def test_incomplete_test_evidence(self):
        d = self.run_(inp(outcomes=(outcome("cmd-a", (0, None)), outcome("cmd-b"))))
        self.assertEqual((d.verdict, d.reasons), (v.VERDICT_INCOMPLETE, (v.R_TESTS_INCOMPLETE,)))

    def test_blocking_beats_incomplete(self):
        d = self.run_(inp(outcomes=(outcome("cmd-a", (1, 1)),), gates=()))
        self.assertEqual(d.verdict, v.VERDICT_BLOCKED)
        self.assertIn(v.R_CMD_MISSING, d.reasons)

    def test_command_set_completeness(self):
        d = self.run_(inp(outcomes=(outcome("cmd-a"),)))
        self.assertEqual((d.verdict, d.reasons), (v.VERDICT_INCOMPLETE, (v.R_CMD_MISSING,)))
        d = self.run_(inp(outcomes=()))
        self.assertEqual(d.verdict, v.VERDICT_INCOMPLETE)
        d = self.run_(inp(outcomes=(outcome("cmd-a"), outcome("cmd-b"), outcome("cmd-b"))))
        self.assertEqual((d.verdict, d.reasons), (v.VERDICT_INCOMPLETE, (v.R_CMD_DUPLICATE,)))
        d = self.run_(inp(outcomes=(outcome("cmd-a"), outcome("cmd-b"), outcome("cmd-z"))))
        self.assertEqual((d.verdict, d.reasons), (v.VERDICT_INCOMPLETE, (v.R_CMD_UNEXPECTED,)))
        # a passing duplicate cannot hide behind a failing one: still not a pass
        d = self.run_(inp(outcomes=(outcome("cmd-a"), outcome("cmd-b"), outcome("cmd-b", (1, 1)))))
        self.assertFalse(d.passed)

    def test_duplicate_groups_preserve_blocking_classifications(self):
        for st, code in (((1, 1), v.R_TESTS_FAILED), ((0, 1), v.R_NONDETERMINISTIC)):
            d = self.run_(inp(outcomes=(outcome("cmd-a"), outcome("cmd-b"), outcome("cmd-b", st))))
            self.assertEqual((d.verdict, d.reasons), (v.VERDICT_BLOCKED, tuple(sorted((code, v.R_CMD_DUPLICATE)))))

    def test_malformed_nested_fields_raise_verdict_error(self):
        a = advisory("annotate", 1)
        object.__setattr__(a.findings[0], "code", [])
        with self.assertRaises(v.VerdictError):
            self.run_(inp(advisory=a))
        a = advisory("annotate", 0, complete=False)
        object.__setattr__(a.incomplete[0], "code", [])
        with self.assertRaises(v.VerdictError):
            self.run_(inp(advisory=a))
        a = advisory()
        object.__setattr__(a, "findings", 5)
        with self.assertRaises(v.VerdictError):
            self.run_(inp(advisory=a))

    def test_collections_are_snapshotted(self):
        outs, gs = [outcome("cmd-a"), outcome("cmd-b")], list(gates())
        e = inp(outcomes=outs, gates=gs)
        outs.clear()
        gs.clear()
        self.assertEqual(len(e.outcomes), 2)
        self.assertIs(type(e.gates), tuple)
        self.assertTrue(self.run_(e).passed)

    def test_outcome_identity_mismatch(self):
        for kw in ({"candidate_id": "other"}, {"tree_hash": "other"}, {"profile_id": "other"}):
            with self.subTest(kw=kw):
                d = self.run_(inp(outcomes=(outcome("cmd-a", **kw), outcome("cmd-b"))))
                self.assertEqual((d.verdict, d.reasons), (v.VERDICT_INCOMPLETE, (v.R_CMD_MISMATCH,)))
        d = self.run_(inp(outcomes=(outcome("cmd-a"), outcome("cmd-b"))), spec(reps=3))
        self.assertEqual((d.verdict, d.reasons), (v.VERDICT_INCOMPLETE, (v.R_CMD_MISMATCH,)))

    def test_input_identity_mismatch(self):
        for kw in ({"candidate_id": "x"}, {"tree_hash": "x"}, {"profile_id": "x"}, {"policy_id": "x"}):
            d = self.run_(inp(**kw))
            self.assertEqual((d.verdict, d.reasons), (v.VERDICT_INCOMPLETE, (v.R_IDENTITY,)))

    def test_advisory_outcomes(self):
        d = self.run_(inp(advisory=advisory("review", 1)), spec("review"))
        self.assertEqual((d.verdict, d.reasons), (v.VERDICT_PENDING_REVIEW, (v.R_ADV_REVIEW,)))
        d = self.run_(inp(advisory=advisory("review", 0)), spec("review"))
        self.assertTrue(d.passed)
        d = self.run_(inp(advisory=advisory("block", 1)), spec("block"))
        self.assertEqual((d.verdict, d.reasons), (v.VERDICT_BLOCKED, (v.R_ADV_BLOCKED,)))
        for a in pol.ADVISORY_ACTIONS:
            d = self.run_(inp(advisory=advisory(a, 0, False)), spec(a))
            self.assertEqual((d.verdict, d.reasons), (v.VERDICT_INCOMPLETE, (v.R_ADV_INCOMPLETE,)))

    def test_pending_review_does_not_override_incomplete_or_block(self):
        ev = inp(advisory=advisory("review", 1), gates=gates(scope=v.GATE_INCOMPLETE))
        self.assertEqual(self.run_(ev, spec("review")).verdict, v.VERDICT_INCOMPLETE)
        ev = inp(advisory=advisory("review", 1), gates=gates(scope=v.GATE_FAILED))
        self.assertEqual(self.run_(ev, spec("review")).verdict, v.VERDICT_BLOCKED)

    def test_advisory_policy_mismatch(self):
        d = self.run_(inp(advisory=advisory("block", 1)), spec("annotate"))
        self.assertEqual((d.verdict, d.reasons), (v.VERDICT_INCOMPLETE, (v.R_ADV_MISMATCH,)))
        other = pol.decide(adv.AdvisoryResult(True, (), ()), pol.AdvisoryPolicy("annotate", 5))
        self.assertFalse(self.run_(inp(advisory=other)).passed)

    def test_revalidation_of_tampered_objects(self):
        o = outcome("cmd-a")
        object.__setattr__(o, "outcome", rt.TESTS_FAILED)  # inconsistent with statuses
        with self.assertRaises(v.VerdictError) as cm:
            self.run_(inp(outcomes=(o, outcome("cmd-b"))))
        self.assertNotIn("cmd", str(cm.exception))
        a = advisory("annotate", 1)
        object.__setattr__(a, "outcome", pol.OUTCOME_CLEAN)
        with self.assertRaises(v.VerdictError):
            self.run_(inp(advisory=a))
        g = v.GateResult("scope", v.GATE_PASSED)
        object.__setattr__(g, "status", "bogus")
        with self.assertRaises(v.VerdictError):
            self.run_(inp(gates=(g,)))
        s = spec()
        object.__setattr__(s, "expected_repetitions", True)
        with self.assertRaises(v.VerdictError):
            v.decide(s, inp())
        s = spec()
        object.__setattr__(s.advisory_policy, "repair_threshold", True)
        with self.assertRaises(v.VerdictError):
            v.decide(s, inp())

    def test_structurally_incomplete_objects(self):
        s = spec()
        object.__delattr__(s, "candidate_id")
        with self.assertRaises(v.VerdictError):
            v.decide(s, inp())
        e = inp()
        object.__delattr__(e, "outcomes")
        with self.assertRaises(v.VerdictError):
            self.run_(e)
        g = v.GateResult("scope", v.GATE_PASSED)
        object.__delattr__(g, "status")
        with self.assertRaises(v.VerdictError):
            self.run_(inp(gates=(g,)))
        o = outcome("cmd-a")
        object.__delattr__(o, "outcome")
        with self.assertRaises(v.VerdictError):
            self.run_(inp(outcomes=(o, outcome("cmd-b"))))

    def test_invalid_types(self):
        with self.assertRaises(v.VerdictError):
            v.decide(None, inp())
        with self.assertRaises(v.VerdictError):
            v.decide(spec(), None)
        with self.assertRaises(v.VerdictError):
            v.decide(spec(), object())
        bad = [
            dict(candidate_id=1), dict(tree_hash=""), dict(profile_id="a b"), dict(policy_id=None),
            dict(required_commands=["cmd-a"]), dict(required_commands=()), dict(required_commands=("b", "a")),
            dict(required_commands=("a", "a")), dict(required_commands=(1,)), dict(expected_repetitions=True),
            dict(expected_repetitions=0), dict(expected_repetitions=11), dict(expected_repetitions="2"),
            dict(advisory_policy=None), dict(advisory_policy="annotate"),
            dict(required_commands=tuple(f"c{i:02d}" for i in range(33))),
        ]
        for kw in bad:
            with self.subTest(kw=kw), self.assertRaises(v.VerdictError):
                spec(**kw)
        for kw in (dict(outcomes=None), dict(outcomes=("x",)), dict(gates=None), dict(gates=("scope",)),
                   dict(advisory=None), dict(advisory=adv.AdvisoryResult(True, (), ())), dict(candidate_id=b"x")):
            with self.subTest(kw=kw), self.assertRaises(v.VerdictError):
                inp(**kw)
        with self.assertRaises(v.VerdictError):
            v.GateResult(True, v.GATE_PASSED)

    def test_collection_bounds(self):
        many = tuple(outcome("cmd-a") for _ in range(v.MAX_OUTCOMES + 1))
        with self.assertRaises(v.VerdictError):
            inp(outcomes=many)
        at_limit = tuple(outcome("cmd-a") for _ in range(v.MAX_OUTCOMES))
        self.assertFalse(self.run_(inp(outcomes=at_limit)).passed)
        with self.assertRaises(v.VerdictError):
            inp(gates=tuple(v.GateResult("scope", v.GATE_PASSED) for _ in range(v.MAX_GATE_RESULTS + 1)))
        cmds = tuple(f"c{i:02d}" for i in range(v.MAX_COMMANDS))
        self.assertEqual(len(spec(cmds=cmds).required_commands), v.MAX_COMMANDS)
        ev = inp(outcomes=tuple(outcome(c) for c in cmds))
        self.assertTrue(v.decide(spec(cmds=cmds), ev).passed)

    def test_ordering_invariance(self):
        outs = (outcome("cmd-a", (1, 1)), outcome("cmd-b"), outcome("cmd-b", (0, 1)), outcome("cmd-z"))
        gs = gates(scope=v.GATE_FAILED) + (v.GateResult("scope", v.GATE_PASSED),)
        expected = self.run_(inp(outcomes=outs, gates=gs))
        rnd = random.Random(1)
        for _ in range(30):
            o, g = list(outs), list(gs)
            rnd.shuffle(o)
            rnd.shuffle(g)
            for wrap in (tuple, list, frozenset):
                self.assertEqual(self.run_(inp(outcomes=wrap(o), gates=wrap(g))), expected)
        for perm in itertools.permutations(outs):
            self.assertEqual(self.run_(inp(outcomes=perm, gates=gs)), expected)

    def test_reasons_stable_deduplicated_and_content_free(self):
        d = self.run_(inp(outcomes=(outcome("cmd-a", (1, 1)), outcome("cmd-b", (1, 1))), gates=()))
        self.assertEqual(list(d.reasons), sorted(set(d.reasons)))
        self.assertEqual(d.reasons.count(v.R_TESTS_FAILED), 1)
        self.assertTrue(set(d.reasons) <= set(v.REASONS))
        f = adv.Finding(SECRET + ".py", 1, adv.BROAD_EXCEPT)
        a = pol.decide(adv.AdvisoryResult(True, (f,), ()), pol.AdvisoryPolicy("block", 3))
        d = self.run_(inp(advisory=a), spec("block"))
        self.assertNotIn(SECRET, repr(d))

    def test_error_messages_omit_supplied_content(self):
        for fn in (lambda: spec(candidate_id=SECRET + " bad"), lambda: inp(tree_hash=SECRET + " "),
                   lambda: v.GateResult(SECRET, "passed"), lambda: spec(cmds=(SECRET + " ",))):
            with self.assertRaises(v.VerdictError) as cm:
                fn()
            self.assertNotIn(SECRET, str(cm.exception))

    def test_decision_validation_and_immutability(self):
        d = self.run_()
        with self.assertRaises(dataclasses.FrozenInstanceError):
            d.verdict = v.VERDICT_BLOCKED
        fields = {k: getattr(d, k) for k in d.__dataclass_fields__}
        for kw in ({"verdict": "ok"}, {"reasons": ("x",)}, {"verdict": v.VERDICT_BLOCKED},
                   {"reasons": (v.R_TESTS_FAILED,)}, {"kind": "receipt"},
                   {"verdict": v.VERDICT_BLOCKED, "reasons": (v.R_TESTS_FAILED, v.R_CMD_MISSING)}):
            with self.subTest(kw=kw), self.assertRaises(v.VerdictError):
                v.VerdictDecision(**{**fields, **kw})
        self.assertFalse(hasattr(d, "authorized"))


if __name__ == "__main__":
    unittest.main()
