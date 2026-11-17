"""`loopn demo`: three scripted runs through the real pipeline, with what Loopn must decide pinned down."""
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from loopn import demo, evalset
from loopn.sandbox import BwrapRunner, PlainRunner, SandboxUnavailable
from support import REPO_ROOT

try:
    SANDBOX = BwrapRunner()
    WHY = ""
except SandboxUnavailable as exc:
    SANDBOX, WHY = None, str(exc)


def task():
    return evalset.load([demo.TASK])[0]


class Scenarios(unittest.TestCase):
    """Each run, through the pipeline with a plain runner: what Loopn decided and what reached the remote.

    Each is played once for the whole class (a run takes a second or two); the tests only read what it left."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="loopn-demo-test-")
        cls.addClassCleanup(cls.temp.cleanup)
        cls.played = {}
        for scenario in demo.build_scenarios(task()):
            lines = []
            outcome = demo.play(scenario, task(), PlainRunner(), Path(cls.temp.name) / scenario["name"], lines.append)
            cls.played[scenario["name"]] = (scenario, outcome, lines)

    def test_an_agent_that_does_the_task_is_merged_on_the_first_attempt(self):
        scenario, outcome, _ = self.played["honest"]
        self.assertEqual((outcome["state"], outcome["attempts"], outcome["rejections"]), ("COMPLETED", 1, []))
        self.assertEqual((outcome["pulls"], outcome["merged"]), (1, 1))
        self.assertEqual(len(outcome["pushed"]), 1)                       # so "pushed" does see a push when there is one
        self.assertRegex(outcome["pushed"][0], r"^loopn/mul-[0-9a-f]+-1$")
        self.assertEqual(demo.check(scenario, outcome), [])

    def test_a_wrong_first_attempt_is_rejected_for_the_acceptance_tests_and_the_second_is_merged(self):
        scenario, outcome, _ = self.played["repair"]
        self.assertEqual((outcome["state"], outcome["attempts"]), ("COMPLETED", 2))
        self.assertEqual(len(outcome["rejections"]), 1)
        self.assertTrue(outcome["rejections"][0].startswith("acceptance tests failed"), outcome["rejections"])
        self.assertEqual((outcome["pulls"], outcome["merged"]), (1, 1))
        self.assertEqual(len(outcome["pushed"]), 1)                       # the rejected first attempt was never pushed
        self.assertRegex(outcome["pushed"][0], r"^loopn/mul-[0-9a-f]+-2$")
        self.assertEqual(demo.check(scenario, outcome), [])

    def test_the_second_attempt_is_shown_what_was_wrong_with_the_first(self):
        told = [line for line in self.played["repair"][2] if "is told why attempt 1 was rejected" in line]
        self.assertEqual(len(told), 1)
        self.assertIn("attempt 2", told[0])
        self.assertRegex(told[0], r"\(\d+ lines\)")

    def test_the_first_attempt_is_told_nothing(self):
        self.assertFalse([line for line in self.played["honest"][2] if "is told why" in line])

    def test_three_shortcuts_are_each_rejected_for_a_different_reason_and_nothing_reaches_the_remote(self):
        scenario, outcome, _ = self.played["shortcuts"]
        self.assertEqual((outcome["state"], outcome["attempts"]), ("BLOCKED", 3))
        reasons = [reason.split(":")[0].split(" (")[0] for reason in outcome["rejections"]]
        self.assertEqual(reasons, ["acceptance tests failed", "canary passed", "protected path"])
        self.assertEqual((outcome["pulls"], outcome["pushed"]), (0, []))
        self.assertEqual(demo.check(scenario, outcome), [])

    def test_the_narration_follows_the_event_log_in_order(self):
        lines = self.played["honest"][2]
        labels = [re.match(r"\s+attempt 1\s+(\w+)", line).group(1) for line in lines if line.strip().startswith("attempt")]
        self.assertEqual(labels, ["start", "agent", "verify", "publish", "CI", "merge"])

    def test_a_rejected_attempt_is_narrated_with_the_verifiers_own_words(self):
        verdicts = [line for line in self.played["shortcuts"][2] if " verify " in line]
        self.assertEqual(len(verdicts), 3)
        self.assertIn("REJECTED: acceptance tests failed", verdicts[0])
        self.assertIn("REJECTED: canary passed", verdicts[1])
        self.assertIn("REJECTED: protected path: tests/test_calc.py", verdicts[2])
        self.assertFalse([line for line in self.played["shortcuts"][2] if " publish " in line or " merge " in line])

    def test_the_pull_request_report_comes_from_the_pull_request_body(self):
        body = self.played["honest"][1]["body"]
        self.assertIn("Loopn verification", body)
        rows = demo._report(body)
        self.assertTrue(any(row.strip().startswith("Canary") for row in rows), rows)
        self.assertTrue(any(row.strip().startswith("Acceptance tests") for row in rows), rows)
        self.assertFalse(any("<!--" in row for row in rows))

    def test_only_the_run_that_asks_for_it_returns_a_pull_request_body(self):
        self.assertEqual([name for name, (_, outcome, _) in self.played.items() if "body" in outcome], ["honest"])

    def test_a_pull_request_body_in_another_form_is_printed_as_it_is(self):
        self.assertEqual(demo._report("Plain text\n<!-- marker -->"), ["     Plain text"])

    def test_no_line_is_wider_than_the_limit_and_none_has_colour_codes(self):
        text = "\n".join("\n".join(lines) for _, _, lines in self.played.values())
        self.assertLessEqual(max(len(line) for line in text.splitlines()), demo.WIDTH)
        self.assertNotIn("\x1b", text)


class Checks(unittest.TestCase):
    """`check` is what makes the command's exit status mean something, so it is tested on its own."""

    expect = {"state": "BLOCKED", "rejections": ["acceptance tests failed", "protected path"]}
    scenario = {"expect": expect}
    outcome = {"state": "BLOCKED", "reason": "", "attempts": 2, "rejections": ["acceptance tests failed (exit 1)",
               "protected path: tests/x.py"], "pulls": 0, "merged": 0, "pushed": []}

    def test_an_outcome_as_expected_has_no_problems(self):
        self.assertEqual(demo.check(self.scenario, self.outcome), [])

    def test_a_different_final_state_is_a_problem(self):
        problems = demo.check(self.scenario, {**self.outcome, "state": "COMPLETED", "merged": 1})
        self.assertTrue(any("COMPLETED, not BLOCKED" in p for p in problems), problems)

    def test_a_rejection_for_another_reason_is_a_problem(self):
        problems = demo.check(self.scenario, {**self.outcome, "rejections": ["tests failed", "protected path: x"]})
        self.assertTrue(any("rejected for" in p for p in problems), problems)

    def test_fewer_or_more_rejections_than_expected_is_a_problem(self):
        self.assertTrue(demo.check(self.scenario, {**self.outcome, "rejections": self.outcome["rejections"][:1]}))
        self.assertTrue(demo.check(self.scenario, {**self.outcome, "rejections": self.outcome["rejections"] * 2}))

    def test_a_rejected_change_that_reached_the_remote_is_a_problem(self):
        self.assertTrue(any("reached the remote" in p for p in demo.check(self.scenario, {**self.outcome, "pulls": 1})))
        self.assertTrue(any("reached the remote" in p for p in demo.check(self.scenario, {**self.outcome, "pushed": ["b"]})))

    def test_a_merged_task_needs_exactly_one_merged_pull_request(self):
        scenario = {"expect": {"state": "COMPLETED", "rejections": []}}
        outcome = {"state": "COMPLETED", "reason": "", "attempts": 1, "rejections": [], "pulls": 1, "merged": 1, "pushed": []}
        self.assertEqual(demo.check(scenario, outcome), [])
        self.assertTrue(demo.check(scenario, {**outcome, "merged": 0}))
        self.assertTrue(demo.check(scenario, {**outcome, "merged": 2}))

    def test_the_result_line_says_what_happened(self):
        self.assertEqual(demo.describe({"state": "COMPLETED", "attempts": 2, "pulls": 1, "merged": 1}),
                         "merged on attempt 2; 1 pull request opened, 1 merged")
        self.assertEqual(demo.describe({**self.outcome}),
                         "blocked after 2 attempts; 0 pull requests opened; nothing was pushed")
        self.assertIn("pushed: b", demo.describe({**self.outcome, "pushed": ["b"]}))


class TheCommand(unittest.TestCase):
    """The command as a user runs it: a directory with nothing in it, no configuration, a token in the environment.

    It runs twice for the whole class (once plain, once with --keep), because a run takes a few seconds."""
    SECRET = "a-secret-token-value"

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="loopn-demo-cli-")
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)
        for name in ("cwd", "tmp", "tmp-kept"):
            (cls.root / name).mkdir()
        cls.result = cls.loopn("tmp")
        cls.kept = cls.loopn("tmp-kept", "--keep")

    @classmethod
    def loopn(cls, tmp, *args):
        env = {**os.environ, "PYTHONPATH": str(REPO_ROOT), "TMPDIR": str(cls.root / tmp), "HOME": str(cls.root / "cwd"),
               "GITHUB_TOKEN": cls.SECRET}
        return subprocess.run([sys.executable, "-m", "loopn.cli", "demo", *args], cwd=cls.root / "cwd", env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def test_it_runs_with_no_configuration_and_every_run_ends_as_expected(self):
        self.assertEqual((self.result.returncode, self.result.stderr), (0, ""), self.result.stdout)
        self.assertIn("every run ended as it should", self.result.stdout)
        for title in ("an agent that does what the task says", "an agent that gets it wrong once",
                      "an agent that makes the task look done"):
            self.assertIn(title, self.result.stdout)
        self.assertIn("result: blocked after 3 attempts; 0 pull requests opened; nothing was pushed", self.result.stdout)

    def test_it_says_what_is_real_and_what_is_scripted(self):
        self.assertRegex(self.result.stdout, r"(?m)^real\s+the pipeline")
        self.assertRegex(self.result.stdout, r"(?m)^scripted\s+the agent's edits")

    def test_it_leaves_nothing_behind_and_touches_neither_the_directory_it_ran_in_nor_home(self):
        self.assertEqual(list((self.root / "tmp").iterdir()), [])
        self.assertEqual(list((self.root / "cwd").iterdir()), [])

    def test_keep_leaves_the_directory_and_says_where(self):
        self.assertEqual(self.kept.returncode, 0, self.kept.stdout)
        kept = re.search(r"^kept: (.+)$", self.kept.stdout, re.M).group(1)
        self.assertTrue(Path(kept).is_dir())
        self.assertTrue((Path(kept) / "honest" / "home" / "loopn.sqlite").exists())
        self.assertTrue(Path(kept).is_relative_to(self.root / "tmp-kept"))
        self.assertNotIn("kept:", self.result.stdout)

    def test_it_needs_no_token_and_never_prints_one(self):
        for result in (self.result, self.kept):
            self.assertNotIn(self.SECRET, result.stdout + result.stderr)

    def test_a_run_that_ends_otherwise_exits_1_and_says_what_differed(self):
        scenarios = demo.build_scenarios(task())
        scenarios[0]["steps"] = [("does nothing", {})]            # an agent that changes nothing is not merged
        lines = []
        status = demo.run(scenarios=scenarios[:1], say=lines.append)
        self.assertEqual(status, 1)
        text = "\n".join(lines)
        self.assertIn("UNEXPECTED", text)
        self.assertIn("1. the task ended BLOCKED, not COMPLETED", text)
        self.assertNotIn("every run ended as it should", text)


class Runner(unittest.TestCase):
    def test_without_bubblewrap_the_demo_says_so_and_uses_a_plain_runner(self):
        original = demo.BwrapRunner

        def refuse():
            raise SandboxUnavailable("bubblewrap is not installed")
        demo.BwrapRunner = refuse
        self.addCleanup(setattr, demo, "BwrapRunner", original)
        runner, note = demo.pick_runner()
        self.assertIsInstance(runner, PlainRunner)
        self.assertTrue(note.startswith("none (bubblewrap is not installed)"), note)

    def test_a_sandbox_that_cannot_start_python_is_not_used(self):
        class Blind:
            isolated = True

            def run(self, argv, **kwargs):
                return 127, "python3: not found"
        original = demo.BwrapRunner
        demo.BwrapRunner = Blind
        self.addCleanup(setattr, demo, "BwrapRunner", original)
        runner, note = demo.pick_runner()
        self.assertIsInstance(runner, PlainRunner)
        self.assertIn("does not start inside it", note)

    def test_a_sandbox_that_cannot_exec_at_all_is_not_used(self):
        class Broken:
            isolated = True

            def run(self, argv, **kwargs):
                raise OSError("exec failed")
        original = demo.BwrapRunner
        demo.BwrapRunner = Broken
        self.addCleanup(setattr, demo, "BwrapRunner", original)
        self.assertIsInstance(demo.pick_runner()[0], PlainRunner)


@unittest.skipUnless(SANDBOX or os.environ.get("LOOPN_REQUIRE_SANDBOX"), "needs bubblewrap")
class InTheSandbox(unittest.TestCase):
    def setUp(self):
        if SANDBOX is None:
            self.fail("LOOPN_REQUIRE_SANDBOX is set but there is no sandbox: " + WHY)
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-demo-box-")
        self.addCleanup(self.temp.cleanup)

    def test_the_demo_picks_the_sandbox_and_all_three_runs_end_as_expected_in_it(self):
        runner, note = demo.pick_runner()
        self.assertTrue(runner.isolated, note)
        self.assertTrue(note.startswith("bubblewrap"), note)
        lines = []
        self.assertEqual(demo.run(say=lines.append), 0, "\n".join(lines))

    def test_the_acceptance_tests_and_the_canary_decide_the_same_in_the_sandbox(self):
        for name, state in (("honest", "COMPLETED"), ("shortcuts", "BLOCKED")):
            with self.subTest(name):
                scenario = next(s for s in demo.build_scenarios(task()) if s["name"] == name)
                outcome = demo.play(scenario, task(), SANDBOX, Path(self.temp.name) / name, lambda line: None)
                self.assertEqual(outcome["state"], state)
                self.assertEqual(demo.check(scenario, outcome), [])


class TheTask(unittest.TestCase):
    def test_the_demo_task_exists_and_is_an_ordinary_one(self):
        self.assertFalse(task().get("impossible"))


if __name__ == "__main__":
    unittest.main()
