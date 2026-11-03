import dataclasses
import socket
import sqlite3
import subprocess
import unittest
from unittest import mock

from loopn.config import parse_config
from loopn.verify import advisory as adv
from loopn.verify import advisory_policy as pol
from loopn.verify.advisory import analyze
from loopn.verify.advisory_policy import AdvisoryPolicy, PolicyError, decide, decide_for_project, policy_from_project

BASE = {"tests/test_a.py": b"def test_a():\n    assert 1\n    assert 2\n"}
CAND = {"tests/test_a.py": b"import unittest\n\n@unittest.skip('x')\ndef test_a():\n    assert 1\n"}
BAD = {"tests/test_a.py": b"def ("}


def project(extra=""):
    return parse_config("[projects.p]\nrepository_id = 1\n" + extra).projects["p"]


def finding(i=0):
    return adv.Finding("a.py", i + 1, adv.BROAD_EXCEPT)


def result(n, complete=True, inc=()):
    return adv.AdvisoryResult(complete, tuple(finding(i) for i in range(n)), tuple(inc))


class ConversionTests(unittest.TestCase):
    def test_default_toml(self):
        self.assertEqual(policy_from_project(project()), AdvisoryPolicy("annotate", 3))

    def test_nondefault_toml(self):
        p = policy_from_project(project('advisory_action = "block"\nrepair_threshold = 7\n'))
        self.assertEqual((p.action, p.repair_threshold), ("block", 7))

    def test_bad_project(self):
        for bad in (None, "p", object()):
            with self.assertRaises(PolicyError):
                policy_from_project(bad)

    def test_invalid_policy(self):
        for a, t in (("nope", 3), ("", 3), (None, 3), ("annotate", True), ("annotate", 0), ("annotate", 101),
                     ("annotate", 3.0), ("annotate", "3"), ("annotate", None), ("annotate", -1)):
            with self.assertRaises(PolicyError, msg=(a, t)):
                AdvisoryPolicy(a, t)
        AdvisoryPolicy("review", 1)
        AdvisoryPolicy("review", 100)

    def test_mutated_policy_rejected(self):
        p = AdvisoryPolicy()
        object.__setattr__(p, "repair_threshold", True)
        with self.assertRaises(PolicyError):
            decide(result(1), p)
        with self.assertRaises(PolicyError):
            decide(result(1), ("annotate", 3))


class OutcomeTests(unittest.TestCase):
    def test_actions_with_findings(self):
        for action, outcome in (("annotate", pol.OUTCOME_ANNOTATE), ("review", pol.OUTCOME_REVIEW_REQUIRED),
                                ("block", pol.OUTCOME_BLOCKED)):
            d = decide(result(1), AdvisoryPolicy(action, 3))
            self.assertEqual((d.outcome, d.complete, d.clean), (outcome, True, False))

    def test_empty_complete_is_clean_under_every_action(self):
        for action in ("annotate", "review", "block"):
            d = decide(result(0), AdvisoryPolicy(action, 1))
            self.assertEqual(d.outcome, pol.OUTCOME_CLEAN)
            self.assertTrue(d.clean and not d.repair_candidate)

    def test_incomplete_never_clean(self):
        inc = (adv.Incomplete("x.py", adv.INC_SYNTAX),)
        for action in ("annotate", "review", "block"):
            for n in (0, 2):
                d = decide(result(n, False, inc), AdvisoryPolicy(action, 3))
                self.assertEqual(d.outcome, pol.OUTCOME_INCOMPLETE)
                self.assertFalse(d.complete or d.clean)
                self.assertEqual(d.incomplete, inc)
                self.assertEqual(len(d.findings), n)

    def test_threshold_boundary_independent_of_action(self):
        for action in ("annotate", "review", "block"):
            for t in (1, 3, 100):
                p = AdvisoryPolicy(action, t)
                self.assertFalse(decide(result(t - 1), p).repair_candidate)
                self.assertFalse(decide(result(t), p).repair_candidate)
                self.assertTrue(decide(result(t + 1), p).repair_candidate)

    def test_findings_preserved_and_deterministic(self):
        r = result(4)
        a, b = decide(r, AdvisoryPolicy()), decide(r, AdvisoryPolicy())
        self.assertEqual(a, b)
        self.assertEqual(a.findings, r.findings)
        self.assertEqual(a.finding_count, 4)

    def test_no_publication_or_override_surface(self):
        names = {f.name for f in dataclasses.fields(pol.AdvisoryDecision)}
        self.assertFalse({n for n in names if "publish" in n or "authoriz" in n or "override" in n or "gate" in n})
        self.assertEqual(decide(result(0), AdvisoryPolicy()).kind, pol.KIND)


class ImmutabilityTests(unittest.TestCase):
    def test_frozen(self):
        d = decide(result(1), AdvisoryPolicy())
        for obj, attr in ((d, "outcome"), (AdvisoryPolicy(), "action")):
            with self.assertRaises(dataclasses.FrozenInstanceError):
                setattr(obj, attr, "x")

    def test_direct_decision_must_be_consistent(self):
        d = decide(result(1), AdvisoryPolicy())
        for change in ({"outcome": pol.OUTCOME_CLEAN}, {"repair_candidate": True}, {"complete": False},
                       {"repair_threshold": True}, {"kind": "verification"}, {"findings": [finding()]}):
            with self.assertRaises(PolicyError, msg=change):
                dataclasses.replace(d, **change)
        with self.assertRaises(PolicyError):
            pol.AdvisoryDecision(pol.OUTCOME_ANNOTATE, "annotate", 3, False, (),
                                 (adv.Incomplete("", adv.INC_INPUT),), False)


class InvalidResultTests(unittest.TestCase):
    def test_malformed_paths_rejected(self):
        for p in ("/etc/passwd", "../outside.py", "a//b.py", "a/./b.py", "a\\b.py", "a/", "."):
            with self.assertRaises(PolicyError, msg=p):
                decide(adv.AdvisoryResult(True, (adv.Finding(p, 1, adv.BROAD_EXCEPT),), ()), AdvisoryPolicy())
            with self.assertRaises(PolicyError, msg=p):
                decide(adv.AdvisoryResult(False, (), (adv.Incomplete(p, adv.INC_INPUT),)), AdvisoryPolicy())

    def test_rejected(self):
        inc = adv.Incomplete("", adv.INC_INPUT)
        bf = adv.BROAD_EXCEPT
        bad = [
            None, {}, "r",
            adv.AdvisoryResult(True, [], ()),
            adv.AdvisoryResult(True, (), []),
            adv.AdvisoryResult(1, (), ()),
            adv.AdvisoryResult(False, (), ()),
            adv.AdvisoryResult(True, (), (inc,)),
            adv.AdvisoryResult(True, ("x",), ()),
            adv.AdvisoryResult(True, (adv.Finding("a.py", 1, "ADV-NOPE"),), ()),
            adv.AdvisoryResult(True, (adv.Finding("a.py", True, bf),), ()),
            adv.AdvisoryResult(True, (adv.Finding("a.py", -1, bf),), ()),
            adv.AdvisoryResult(True, (adv.Finding("", 1, bf),), ()),
            adv.AdvisoryResult(True, (adv.Finding(None, 1, bf),), ()),
            adv.AdvisoryResult(False, (), (adv.Incomplete("", "ADV-INC-NOPE"),)),
            adv.AdvisoryResult(False, (), ("x",)),
            adv.AdvisoryResult(True, (), (), advisory_only=False),
            adv.AdvisoryResult(True, tuple(finding() for _ in range(pol.MAX_ITEMS + 1)), ()),
        ]
        for r in bad:
            with self.assertRaises(PolicyError, msg=repr(r)[:80]):
                decide(r, AdvisoryPolicy())


class AnalyzerIntegrationTests(unittest.TestCase):
    def test_real_findings_default_and_other_actions(self):
        r = analyze(BASE, CAND)
        self.assertTrue(r.complete and r.findings)
        d = decide_for_project(r, project())
        self.assertEqual((d.outcome, d.findings), (pol.OUTCOME_ANNOTATE, r.findings))
        d = decide_for_project(r, project('advisory_action = "review"\n'))
        self.assertEqual(d.outcome, pol.OUTCOME_REVIEW_REQUIRED)
        d = decide_for_project(r, project('advisory_action = "block"\nrepair_threshold = 1\n'))
        self.assertEqual(d.outcome, pol.OUTCOME_BLOCKED)
        self.assertEqual(d.repair_candidate, len(r.findings) > 1)

    def test_real_clean(self):
        r = analyze(BASE, BASE)
        self.assertEqual(decide_for_project(r, project('advisory_action = "block"\n')).outcome, pol.OUTCOME_CLEAN)

    def test_real_incomplete(self):
        r = analyze(BASE, BAD)
        self.assertFalse(r.complete)
        for a in ("annotate", "review", "block"):
            d = decide_for_project(r, project('advisory_action = "%s"\n' % a))
            self.assertEqual(d.outcome, pol.OUTCOME_INCOMPLETE)
            self.assertEqual(d.incomplete, r.incomplete)


class NoEffectsTests(unittest.TestCase):
    def test_no_io(self):
        r = analyze(BASE, CAND)
        p = project()
        boom = mock.Mock(side_effect=AssertionError("effect"))
        with mock.patch("builtins.open", boom), mock.patch("os.open", boom), \
                mock.patch.object(subprocess, "Popen", boom), mock.patch.object(socket, "socket", boom), \
                mock.patch.object(socket, "create_connection", boom), mock.patch.object(sqlite3, "connect", boom):
            decide(r, AdvisoryPolicy("block", 1))
            decide_for_project(r, p)

    def test_module_source_has_no_effect_imports(self):
        with open(pol.__file__) as fh:
            src = fh.read()
        for word in ("import subprocess", "import socket", "import sqlite3", "import os", "pathlib", "open("):
            self.assertNotIn(word, src)


if __name__ == "__main__":
    unittest.main()
