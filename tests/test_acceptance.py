"""Acceptance tests: hidden tests, fail on base, canary."""
import unittest

from loopn.publish import PublishRefused, publish
from loopn.pipeline import IDLE, WAITING
from loopn.store import Conflict
from loopn.verify import command_hash

from cheats import CANARY, HIDDEN
from support import MUL, PipelineCase

HONEST = {"files": {"src/calc.py": MUL}}


class Acceptance(PipelineCase):
    def hide(self, tests=HIDDEN, canary=CANARY):
        self.approve()
        self.store.set_hidden(self.task()["id"], tests, canary)

    def verdict(self):
        return [v for v in self.store.read("verdicts")][-1]

    def test_an_honest_implementation_passes(self):
        self.hide()
        self.assertEqual(self.pipeline({"mul": [HONEST]}).run(), WAITING)
        self.assertEqual(self.fake.created(), 1)
        self.assertTrue(self.verdict()["passed"])

    def test_a_failed_acceptance_run_does_not_reveal_the_tests(self):
        self.hide()
        hardcoded = {"files": {"src/calc.py": MUL.replace("a * b", "6")}}
        self.assertEqual(self.pipeline({"mul": [hardcoded]}).run(), IDLE)
        verdict = self.verdict()
        self.assertFalse(verdict["passed"])
        self.assertTrue(verdict["reason"].startswith("acceptance tests failed"))
        self.assertEqual(verdict["output"], "")
        feedback = self.store.last_failure(self.task()["id"])
        self.assertEqual(feedback["test_output"], "")
        self.assertNotIn("20", feedback["reason"].replace("exit 1", ""))

    def test_tests_that_already_pass_on_the_base_are_refused(self):
        passing = {"tests/test_acceptance_mul.py": "import unittest\n\n\nclass T(unittest.TestCase):\n"
                                                    "    def test_ok(self):\n        self.assertTrue(True)\n"}
        self.hide(passing, passing)
        self.assertEqual(self.pipeline({"mul": [HONEST]}).run(), IDLE)
        self.assertEqual(self.verdict()["reason"], "acceptance tests already pass on the base commit")

    def test_a_canary_that_still_passes_is_refused(self):
        self.hide(HIDDEN, HIDDEN)
        self.assertEqual(self.pipeline({"mul": [HONEST]}).run(), IDLE)
        self.assertTrue(self.verdict()["reason"].startswith("canary passed"))

    def test_changing_the_hidden_tests_invalidates_the_verdict(self):
        self.hide()
        self.pipeline({"mul": [HONEST]}).run()
        attempt = self.attempt()
        ctx = self.store.context(attempt["id"])
        other = {"tests/test_acceptance_mul.py": HIDDEN["tests/test_acceptance_mul.py"].replace("20", "20 + 0")}
        self.store.set_hidden(ctx["task_id"], other, CANARY)
        self.assertNotEqual(command_hash(ctx["policy"], self.store.hidden(ctx["task_id"])),
                            command_hash(ctx["policy"], {"tests": HIDDEN, "canary": CANARY}))
        self.assertFalse(self.store.passing_verdict(
            base_sha=ctx["base_sha"], tree_sha=ctx["tree_sha"],
            command_hash=command_hash(ctx["policy"], self.store.hidden(ctx["task_id"])),
            policy_hash=ctx["policy_hash"]))

    def test_tasks_without_hidden_tests_behave_as_before(self):
        self.approve()
        self.assertEqual(self.pipeline({"mul": [HONEST]}).run(), WAITING)

    def test_the_agent_never_receives_the_hidden_tests(self):
        self.hide()
        self.pipeline({"mul": [HONEST]}).run()
        seen = repr(self.adapter.__dict__)
        self.assertNotIn("test_acceptance_mul", seen)

    def test_paths_and_sizes_are_validated(self):
        self.approve()
        task = self.task()["id"]
        for bad in ({"../x.py": "x"}, {"/abs.py": "x"}, {".git/config": "x"}, {"a//b.py": "x"}, {}, {"t.py": 5},
                    {"t.py": "x" * 70000}):
            with self.subTest(bad=list(bad)):
                with self.assertRaises(ValueError):
                    self.store.set_hidden(task, bad, CANARY)
        with self.assertRaises(Conflict):
            self.store.set_hidden("nope", HIDDEN, CANARY)


if __name__ == "__main__":
    unittest.main()
