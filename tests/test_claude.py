"""The Claude Code adapter and planner, against a stand-in CLI (tests/fake_claude/claude).

Runs unsandboxed everywhere, and again inside bubblewrap where that is available.
"""
import os
from pathlib import Path
import tempfile
import unittest

from loopn.adapters.claude import ClaudeAdapter, classify, parse_result, task_prompt
from loopn.gitio import Repo
from loopn.planner import AgentPlanner, check_plan
from loopn.tester import AgentTester, check_hidden
from loopn.sandbox import BwrapRunner, PlainRunner, SandboxUnavailable
from loopn.store import validate_manifest, validate_policy

from support import CLAUDE_NOT_LOGGED_IN, PipelineCase

STUB = Path(__file__).resolve().parent / "fake_claude" / "claude"
try:
    SANDBOX = BwrapRunner()
except SandboxUnavailable:
    SANDBOX = None
REQUIRED = os.environ.get("LOOPN_REQUIRE_SANDBOX") == "1"


class AdapterCase(unittest.TestCase):
    sandboxed = False

    def setUp(self):
        if self.sandboxed and SANDBOX is None:
            if REQUIRED:
                self.fail("sandbox required but unavailable")
            self.skipTest("no usable bubblewrap")
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-claude-")
        self.work = Path(self.temp.name) / "work"
        self.login = Path(self.temp.name) / "login"
        self.work.mkdir()
        self.login.mkdir()
        runner = SANDBOX if self.sandboxed else PlainRunner()
        self.adapter = ClaudeAdapter(runner, binary=STUB, config_dir=self.login, allow_unsandboxed=not self.sandboxed)

    def tearDown(self):
        if hasattr(self, "temp"):
            self.temp.cleanup()

    def run_task(self, prompt, timeout=30, feedback=None):
        return self.adapter.run(self.work, task_id="mul", attempt=1, prompt=prompt, timeout=timeout, feedback=feedback)


class Outcomes(AdapterCase):
    def test_success_edits_the_workspace(self):
        result = self.run_task("add mul")
        self.assertEqual(result.status, "ok")
        self.assertIn("def mul", (self.work / "src" / "calc.py").read_text())

    def test_quota_and_login_are_adapter_states_not_task_failures(self):
        self.assertEqual(self.run_task("QUOTA").status, "quota_exhausted")
        self.assertEqual(self.run_task("LOGIN").status, "auth_expired")

    def test_agent_error_crash_and_timeout(self):
        self.assertEqual(self.run_task("REFUSE").status, "failed")
        self.assertEqual(self.run_task("CRASH").status, "crashed")
        self.assertEqual(self.run_task("HANG", timeout=2).status, "timeout")

    def test_feedback_from_a_rejected_attempt_reaches_the_agent(self):
        self.run_task("add mul", feedback={"reason": "verification: tests failed", "test_output": "FAIL test_add"})
        self.assertIn("second attempt", (self.work / "src" / "calc.py").read_text())

    def test_planner_returns_a_valid_plan_inside_the_limits(self):
        policy = validate_policy({"remote": "r", "base": "main", "test_command": ["true"],
                                  "autonomy": {"paths": ["src/**"]}})
        for goal in ("add multiplication", "add multiplication NO-STRUCTURED"):
            plan = AgentPlanner(self.adapter, timeout=30).plan(goal, self.work, policy=policy)
            validate_manifest(plan)
            self.assertIsNone(check_plan(plan, policy))
        self.assertEqual(list(self.work.iterdir()), [])            # planning changed nothing

    def test_tester_returns_tests_and_a_canary_and_changes_nothing(self):
        policy = validate_policy({"remote": "r", "base": "main", "test_command": ["true"],
                                  "acceptance": {"hidden_tests": True}})
        hidden = AgentTester(self.adapter, timeout=30).write("mul", "add mul(a, b)", self.work, policy)
        check_hidden(hidden, set(), policy["acceptance"])
        self.assertEqual(list(hidden["tests"]), ["tests/test_acceptance_mul.py"])
        self.assertEqual(list(self.work.iterdir()), [])


class OutcomesInSandbox(Outcomes):
    sandboxed = True

    def test_login_directory_is_the_only_host_state_the_cli_can_write(self):
        self.run_task("add mul")
        self.assertEqual((self.login / "seen-by-cli").read_text(), "yes")


class Prompts(unittest.TestCase):
    def test_a_first_attempt_gets_only_the_task(self):
        text = task_prompt("add mul", None)
        self.assertIn("add mul", text)
        self.assertNotIn("rejected", text)

    def test_a_repair_attempt_gets_the_reason_the_output_and_the_previous_change(self):
        feedback = {"reason": "verification: tests failed (exit 1)", "test_output": "FAIL: test_add",
                    "diff": "+def mul(a, b):\n+    return 0\n"}
        text = task_prompt("add mul", feedback)
        for part in ("tests failed (exit 1)", "FAIL: test_add", "diff against the original", "+    return 0"):
            self.assertIn(part, text)

    def test_a_repair_attempt_without_a_diff_says_nothing_about_one(self):
        text = task_prompt("add mul", {"reason": "adapter crashed", "test_output": ""})
        self.assertIn("adapter crashed", text)
        self.assertNotIn("diff against the original", text)


class Classification(unittest.TestCase):
    def test_result_line_is_found_among_other_output(self):
        output = 'warning: something\n{"type":"system"}\n{"type":"result","is_error":false,"result":"ok"}\n'
        self.assertEqual(parse_result(output)["result"], "ok")
        self.assertIsNone(parse_result("no json here"))

    def test_success_mentioning_a_limit_is_still_success(self):
        output = '{"type":"result","is_error":false,"result":"implemented the rate limit and login page"}'
        self.assertEqual(classify(0, output).status, "ok")

    def test_what_a_signed_out_cli_printed_is_an_expired_login(self):
        """Captured from claude 2.1.326. The result says `success` and `is_error` is true; only the latter counts."""
        self.assertTrue(parse_result(CLAUDE_NOT_LOGGED_IN)["is_error"])
        self.assertEqual(classify(1, CLAUDE_NOT_LOGGED_IN).status, "auth_expired")
        self.assertEqual(classify(0, CLAUDE_NOT_LOGGED_IN).status, "auth_expired")      # even if the exit code were 0

    def test_the_reason_is_the_cli_message_not_its_raw_output(self):
        for code in (0, 1):
            detail = classify(code, CLAUDE_NOT_LOGGED_IN).detail
            self.assertNotIn("{", detail)
            self.assertIn("login", detail.lower())

    def test_error_without_a_result_object(self):
        self.assertEqual(classify(1, "Error: 401 Unauthorized").status, "auth_expired")
        self.assertEqual(classify(1, "API Error: 429 rate limit").status, "quota_exhausted")
        self.assertEqual(classify(1, "node: bad option").status, "crashed")

    def test_real_agent_is_refused_outside_the_sandbox(self):
        with self.assertRaises(ValueError):
            ClaudeAdapter(PlainRunner(), binary=STUB, config_dir="/tmp")


class GitToken(unittest.TestCase):
    def test_token_goes_in_the_environment_for_https_remotes_only(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Repo(Path(temp) / "r.git", token=lambda: "s3cr3t-token")
            env = repo._auth("https://github.com/acme/calc.git")
            self.assertEqual(env["GIT_CONFIG_KEY_0"], "http.https://github.com/.extraheader")
            self.assertTrue(env["GIT_CONFIG_VALUE_0"].startswith("Authorization: Basic "))
            self.assertNotIn("s3cr3t-token", " ".join(env.values()))   # sent encoded, never as a bare argument
            self.assertEqual(repo._auth("/local/path.git"), {})
            self.assertEqual(Repo(Path(temp) / "n.git")._auth("https://github.com/a/b.git"), {})


class EndToEnd(PipelineCase):
    """Goal to merged pull request with the Claude adapter and planner (stand-in CLI) in place of the mocks."""
    autonomy = {"level": "autonomous", "paths": ["src/**"]}

    def test_autonomous_goal_with_the_claude_adapter(self):
        login = self.root / "login"
        login.mkdir()
        pipeline = self.pipeline({})
        adapter = ClaudeAdapter(SANDBOX or PlainRunner(), binary=STUB, config_dir=login,
                                allow_unsandboxed=SANDBOX is None)
        pipeline.adapters = {"claude": adapter}
        pipeline.route = lambda ctx: "claude"
        pipeline.planner = AgentPlanner(adapter, timeout=30)
        if SANDBOX:
            pipeline.runner = SANDBOX
        self.store.add_goal(self.project, "add multiplication to the calculator")
        self.assertEqual(self.run_with_ci(pipeline), "idle")
        self.assertEqual(self.goal()["state"], "DONE")
        self.assertEqual(self.attempt()["adapter"], "claude")
        self.assertEqual(self.fake.merges, 1)
        self.assertIn("def mul", self.remote_git("show", "main:src/calc.py"))


class AcceptanceEndToEnd(PipelineCase):
    """The same goal, with acceptance tests on and the Claude tester (stand-in CLI) writing them."""
    autonomy = {"level": "autonomous", "paths": ["src/**"]}
    hidden = {}

    def test_autonomous_goal_with_acceptance_tests_written_by_the_claude_tester(self):
        login = self.root / "login"
        login.mkdir()
        pipeline = self.pipeline({})
        adapter = ClaudeAdapter(SANDBOX or PlainRunner(), binary=STUB, config_dir=login,
                                allow_unsandboxed=SANDBOX is None)
        pipeline.adapters = {"claude": adapter}
        pipeline.route = lambda ctx: "claude"
        pipeline.planner = AgentPlanner(adapter, timeout=30)
        pipeline.tester = AgentTester(adapter, timeout=30)
        if SANDBOX:
            pipeline.runner = SANDBOX
        self.store.add_goal(self.project, "add multiplication to the calculator")
        self.assertEqual(self.run_with_ci(pipeline), "idle")
        self.assertEqual(self.goal()["state"], "DONE")
        self.assertEqual(self.store.hidden(self.task()["id"])["behaviors"],
                         ["multiplies two integers, including negative ones"])
        self.assertEqual(self.remote_git("show", "--name-only", "--format=", "main"),
                         "src/calc.py\ntests/test_acceptance_mul.py")


if __name__ == "__main__":
    unittest.main()
