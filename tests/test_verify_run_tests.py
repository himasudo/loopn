import ast
import dataclasses
import unittest
from pathlib import Path

from loopn.verify import run_tests as rt
from loopn.verify.run_tests import RunObservation, RunOutcome, RunOutcomeError, RunSpec, classify

ID = dict(candidate_id="cand-1", tree_hash="tree-abc", profile_id="prof-1", command_id="cmd-1")


def spec(n=2, **kw):
    return RunSpec(**dict(ID, **kw), expected_repetitions=n)


def obs(i, status=0, finished=True, **kw):
    return RunObservation(**dict(ID, **kw), index=i, finished=finished, exit_status=status if finished else None)


class ClassifyTests(unittest.TestCase):
    def test_passed(self):
        r = classify(spec(3), [obs(0), obs(1), obs(2)])
        self.assertEqual((r.outcome, r.reasons, r.exit_statuses), ("passed", (), (0, 0, 0)))

    def test_failed(self):
        r = classify(spec(2), [obs(0, 1), obs(1, 1)])
        self.assertEqual((r.outcome, r.exit_statuses), ("tests_failed", (1, 1)))

    def test_nondeterministic(self):
        for statuses in ([0, 1], [1, 2], [-9, 0, 0]):
            r = classify(spec(len(statuses)), [obs(i, s) for i, s in enumerate(statuses)])
            self.assertEqual(r.outcome, "nondeterministic")

    def test_boundaries(self):
        for n in (1, 10):
            self.assertEqual(classify(spec(n), [obs(i) for i in range(n)]).outcome, "passed")
        self.assertEqual(classify(spec(1), [obs(0, 2)]).outcome, "tests_failed")
        for n in (0, 11, -1, True, 2.0, "2", None):
            with self.assertRaises(RunOutcomeError):
                spec(n)

    def test_order_independent(self):
        o = [obs(0, 0), obs(1, 3), obs(2, 0)]
        a = classify(spec(3), o)
        for perm in (o[::-1], [o[1], o[2], o[0]], set(o), frozenset(o)):
            self.assertEqual(classify(spec(3), perm), a)

    def test_missing(self):
        r = classify(spec(3), [obs(0), obs(2)])
        self.assertEqual((r.outcome, r.reasons), ("incomplete", (rt.RSN_MISSING,)))
        self.assertEqual(classify(spec(2), []).outcome, "incomplete")

    def test_unfinished(self):
        r = classify(spec(2), [obs(0), obs(1, finished=False)])
        self.assertEqual((r.outcome, r.reasons), ("incomplete", (rt.RSN_UNFINISHED,)))
        self.assertEqual(classify(spec(3), [obs(0, 0), obs(1, 1), obs(2, finished=False)]).outcome, "incomplete")

    def test_duplicates_order_independent(self):
        import itertools
        cases = [(1, [obs(0), obs(0, finished=False)]),
                 (1, [obs(0, 0), obs(0, 1)]),
                 (2, [obs(0, 0), obs(0, 1), obs(1, 0)]),
                 (2, [obs(0), obs(0), obs(1, finished=False)])]
        for n, items in cases:
            results = {classify(spec(n), list(p)) for p in itertools.permutations(items)}
            self.assertEqual(len(results), 1)
            r = results.pop()
            self.assertEqual(r.outcome, "incomplete")
            self.assertIn(rt.RSN_DUPLICATE, r.reasons)
        r = classify(spec(1), [obs(0), obs(0, finished=False)])
        self.assertEqual((r.exit_statuses, r.reasons), ((), (rt.RSN_DUPLICATE, rt.RSN_UNFINISHED)))

    def test_duplicate_extra(self):
        r = classify(spec(2), [obs(0), obs(0), obs(1)])
        self.assertEqual((r.outcome, r.reasons), ("incomplete", (rt.RSN_DUPLICATE,)))
        r = classify(spec(2), [obs(0), obs(1), obs(2)])
        self.assertEqual((r.outcome, r.reasons), ("incomplete", (rt.RSN_EXTRA,)))
        r = classify(spec(2), [obs(0), obs(0)])
        self.assertEqual(r.outcome, "incomplete")
        self.assertIn(rt.RSN_MISSING, r.reasons)
        self.assertEqual(classify(spec(2), [obs(0, 0), obs(0, 1), obs(1, 0)]).outcome, "incomplete")

    def test_identity_mismatch(self):
        for field in ID:
            r = classify(spec(2), [obs(0), obs(1, **{field: "other"})])
            self.assertEqual(r.outcome, "incomplete")
            self.assertIn(rt.RSN_MISMATCH, r.reasons)
        self.assertEqual(classify(spec(1), [obs(0, candidate_id="x")]).outcome, "incomplete")
        self.assertEqual(classify(spec(1), [obs(0), obs(1, tree_hash="x")]).outcome, "incomplete")

    def test_result_metadata(self):
        r = classify(spec(2), [obs(0), obs(1)])
        self.assertEqual((r.candidate_id, r.tree_hash, r.profile_id, r.command_id), tuple(ID.values()))
        self.assertEqual((r.kind, r.observed, r.expected_repetitions), ("repeated-test-outcome", 2, 2))
        names = [f.name for f in dataclasses.fields(r)]
        self.assertFalse([n for n in names if "authoriz" in n or "receipt" in n or "output" in n])
        with self.assertRaises(dataclasses.FrozenInstanceError):
            r.outcome = "x"


class MalformedTests(unittest.TestCase):
    def test_observation_fields(self):
        base = dict(ID, index=0, finished=True, exit_status=0)
        bad = [dict(index=True), dict(index=-1), dict(index=1.0), dict(index="0"), dict(exit_status=True),
               dict(exit_status=False), dict(exit_status=0.0), dict(exit_status="0"), dict(exit_status=None),
               dict(exit_status=256), dict(exit_status=-256), dict(finished=1), dict(finished=False),
               dict(candidate_id=""), dict(candidate_id=1), dict(tree_hash="a b"), dict(profile_id="x\n"),
               dict(command_id="a" * 257), dict(command_id=None)]
        for b in bad:
            with self.assertRaises(RunOutcomeError, msg=str(b)):
                RunObservation(**dict(base, **b))
        RunObservation(**dict(base, exit_status=255))
        RunObservation(**dict(base, exit_status=-255))

    def test_spec_fields(self):
        for k in ID:
            for v in ("", None, 5, "bad value", "x" * 257):
                with self.assertRaises(RunOutcomeError):
                    spec(2, **{k: v})

    def test_classify_inputs(self):
        with self.assertRaises(RunOutcomeError):
            classify(None, [])
        for bad in (None, "abc", {0: obs(0)}, [obs(0), "x"], iter([obs(0)]), [obs(i) for i in range(65)]):
            with self.assertRaises(RunOutcomeError):
                classify(spec(1), bad)

    def test_forged_values_rejected(self):
        o = obs(0)
        object.__setattr__(o, "exit_status", True)
        with self.assertRaises(RunOutcomeError):
            classify(spec(1), [o])
        s = spec(1)
        object.__setattr__(s, "expected_repetitions", 99)
        with self.assertRaises(RunOutcomeError):
            classify(s, [obs(0)])

    def test_error_text_has_no_values(self):
        with self.assertRaises(RunOutcomeError) as cm:
            RunObservation(**dict(ID, index=0, finished=True, exit_status="SECRET-token"))
        self.assertNotIn("SECRET", str(cm.exception))

    def test_outcome_consistency(self):
        base = dict(expected_repetitions=2, observed=2, reasons=(), kind="repeated-test-outcome", **ID)
        RunOutcome("passed", exit_statuses=(0, 0), **base)
        for outcome, st in (("passed", (0, 1)), ("tests_failed", (0, 0)), ("nondeterministic", (1, 1)),
                            ("passed", (0,)), ("bogus", (0, 0)), ("incomplete", (0, 0))):
            with self.assertRaises(RunOutcomeError):
                RunOutcome(outcome, exit_statuses=st, **base)


class PurityTests(unittest.TestCase):
    def test_imports_stdlib_only(self):
        tree = ast.parse(Path(rt.__file__).read_text())
        mods = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        mods |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        self.assertEqual(mods, {"re", "dataclasses"})


if __name__ == "__main__":
    unittest.main()
