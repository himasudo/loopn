"""The Codex adapter, against a stand-in CLI (tests/fake_codex/codex) and against output captured from the real one.

Runs unsandboxed everywhere, and again inside bubblewrap where that is available.
"""
import json
import os
from pathlib import Path
import platform
import tempfile
import unittest

from loopn.adapters.base import AdapterUnavailable
from loopn.adapters.codex import CodexAdapter, classify, events, messages, native_binary, strict_schema
from loopn.planner import MANIFEST_SCHEMA, AgentPlanner, check_plan
from loopn.sandbox import BwrapRunner, PlainRunner, SandboxUnavailable
from loopn.store import validate_manifest, validate_policy
from loopn.tester import TESTER_SCHEMA, AgentTester, check_hidden

from support import PipelineCase

STUB = Path(__file__).resolve().parent / "fake_codex" / "codex"
try:
    SANDBOX = BwrapRunner()
except SandboxUnavailable:
    SANDBOX = None
REQUIRED = os.environ.get("LOOPN_REQUIRE_SANDBOX") == "1"

# What codex-cli 0.169.0 printed with no login (shortened): transient errors, then a failed turn.
NOT_LOGGED_IN = "\n".join([
    'WARNING: proceeding, even though we could not create PATH aliases',
    '{"type":"thread.started","thread_id":"01a1e550"}',
    '{"type":"turn.started"}',
    '{"type":"error","message":"Reconnecting... 2/5 (unexpected status 401 Unauthorized: Missing bearer or basic '
    'authentication in header, url: wss://api.openai.com/v1/responses)"}',
    '2026-11-16T17:03:41Z ERROR codex_api::endpoint::responses_websocket: failed to connect to Responses WebSocket',
    '{"type":"item.completed","item":{"id":"item_0","type":"error","message":"Falling back from WebSockets to HTTPS"}}',
    '{"type":"turn.failed","error":{"message":"unexpected status 401 Unauthorized: Missing bearer or basic '
    'authentication in header, url: https://api.openai.com/v1/responses"}}'])


class AdapterCase(unittest.TestCase):
    sandboxed = False

    def setUp(self):
        if self.sandboxed and SANDBOX is None:
            if REQUIRED:
                self.fail("sandbox required but unavailable")
            self.skipTest("no usable bubblewrap")
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-codex-")
        self.work = Path(self.temp.name) / "work"
        self.login = Path(self.temp.name) / "login"
        self.work.mkdir()
        self.login.mkdir()
        self.runner = SANDBOX if self.sandboxed else PlainRunner()
        self.adapter = CodexAdapter(self.runner, binary=STUB, config_dir=self.login,
                                    allow_unsandboxed=not self.sandboxed)

    def tearDown(self):
        if hasattr(self, "temp"):
            self.temp.cleanup()

    def run_task(self, prompt, timeout=30, feedback=None):
        return self.adapter.run(self.work, task_id="mul", attempt=1, prompt=prompt, timeout=timeout, feedback=feedback)

    def argv(self):
        return json.loads((self.login / "argv.json").read_text())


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

    def test_the_cli_is_started_without_its_own_sandbox_and_with_the_prompt_on_stdin(self):
        self.run_task("add mul")
        argv = self.argv()
        for flag in ("--dangerously-bypass-approvals-and-sandbox", "--skip-git-repo-check", "--ephemeral",
                     "--ignore-user-config", "--json"):
            self.assertIn(flag, argv)
        self.assertEqual(argv[-1], "-")
        self.assertNotIn("--output-schema", argv)
        self.assertNotIn("-m", argv)

    def test_model_and_extra_arguments_are_passed_through(self):
        adapter = CodexAdapter(self.runner, binary=STUB, config_dir=self.login, model="gpt-test",
                               args=["-c", 'model_reasoning_effort="high"'], allow_unsandboxed=not self.sandboxed)
        adapter.run(self.work, task_id="mul", attempt=1, prompt="add mul", timeout=30)
        argv = self.argv()
        self.assertEqual(argv[argv.index("-m") + 1], "gpt-test")
        self.assertIn('model_reasoning_effort="high"', argv)

    def test_planner_returns_a_valid_plan_inside_the_limits(self):
        policy = validate_policy({"remote": "r", "base": "main", "test_command": ["true"],
                                  "autonomy": {"paths": ["src/**"]}})
        plan = AgentPlanner(self.adapter, timeout=30).plan("add multiplication", self.work, policy=policy)
        validate_manifest(plan)
        self.assertIsNone(check_plan(plan, policy))
        self.assertEqual(list(self.work.iterdir()), [])            # planning changed nothing
        self.assertIn("--output-schema", self.argv())

    def test_an_answer_that_is_not_json_is_an_error_not_a_plan(self):
        with self.assertRaises(ValueError):
            self.adapter.structured(self.work, "NO-JSON", MANIFEST_SCHEMA, timeout=30, writable=False)

    def test_tester_returns_tests_and_a_canary_and_changes_nothing(self):
        policy = validate_policy({"remote": "r", "base": "main", "test_command": ["true"],
                                  "acceptance": {"hidden_tests": True}})
        hidden = AgentTester(self.adapter, timeout=30).write("mul", "add mul(a, b)", self.work, policy)
        check_hidden(hidden, set(), policy["acceptance"])
        self.assertEqual(list(hidden["tests"]), ["tests/test_acceptance_mul.py"])
        self.assertEqual(list(self.work.iterdir()), [])

    def test_a_structured_run_out_of_quota_is_raised_as_unavailable(self):
        (self.login / "OUT_OF_QUOTA").write_text("")
        with self.assertRaises(AdapterUnavailable) as caught:
            self.adapter.structured(self.work, "plan it", MANIFEST_SCHEMA, timeout=30, writable=False)
        self.assertEqual(caught.exception.status, "quota_exhausted")

    def test_probe_starts_the_cli_and_reports_its_version(self):
        self.assertEqual(self.adapter.probe(), (True, "codex-cli 0.0.0-test"))
        broken = CodexAdapter(self.runner, binary=self.work / "missing", config_dir=self.login,
                              allow_unsandboxed=not self.sandboxed)
        self.assertFalse(broken.probe()[0])


class OutcomesInSandbox(Outcomes):
    sandboxed = True

    def test_login_directory_is_the_only_host_state_the_cli_can_write(self):
        self.run_task("add mul")
        self.assertEqual((self.login / "seen-by-cli").read_text(), "yes")


class Classification(unittest.TestCase):
    def test_no_login_is_auth_expired_from_the_final_event_not_the_retries(self):
        result = classify(1, NOT_LOGGED_IN)
        self.assertEqual(result.status, "auth_expired")
        self.assertIn("401", result.detail)

    def test_usage_limit_is_quota(self):
        output = '{"type":"turn.failed","error":{"message":"You\'ve hit your usage limit. Try again at 3:42 PM."}}'
        self.assertEqual(classify(1, output).status, "quota_exhausted")

    def test_expired_refresh_token_is_a_login_problem(self):
        output = ('{"type":"turn.failed","error":{"message":"Your access token could not be refreshed because your '
                  'refresh token was already used. Please log out and sign in again."}}')
        self.assertEqual(classify(1, output).status, "auth_expired")

    def test_success_mentioning_a_limit_is_still_success(self):
        output = ('{"type":"item.completed","item":{"id":"i","type":"agent_message","text":"added the rate limit and '
                  'a login page"}}\n{"type":"turn.completed","usage":{}}')
        result = classify(0, output)
        self.assertEqual((result.status, result.detail), ("ok", "added the rate limit and a login page"))

    def test_older_cli_versions_called_the_message_assistant_message(self):
        output = '{"type":"item.completed","item":{"id":"i","item_type":"assistant_message","text":"done"}}'
        self.assertEqual(messages(events(output)), ["done"])

    def test_exit_zero_without_a_completed_turn_is_not_success(self):
        self.assertEqual(classify(0, '{"type":"turn.started"}').status, "failed")

    def test_a_failed_turn_with_exit_zero_is_not_success(self):
        output = '{"type":"turn.completed","usage":{}}\n{"type":"turn.failed","error":{"message":"boom"}}'
        self.assertEqual(classify(0, output).status, "failed")

    def test_no_events_at_all_is_a_crash_or_a_usage_error(self):
        self.assertEqual(classify(2, "error: unexpected argument '--nope'").status, "crashed")
        self.assertEqual(classify(1, "Error: 401 Unauthorized").status, "auth_expired")

    def test_timeout_is_reported_as_such(self):
        self.assertEqual(classify(124, "").status, "timeout")

    def test_lines_that_are_not_events_are_ignored(self):
        found = events('warning\n{"no": "type"}\n{broken\n["list"]\n{"type":"turn.started"}')
        self.assertEqual([event["type"] for event in found], ["turn.started"])


class Schema(unittest.TestCase):
    def test_keywords_the_strict_mode_may_refuse_are_removed_everywhere(self):
        for schema in (MANIFEST_SCHEMA, TESTER_SCHEMA):
            text = json.dumps(strict_schema(schema))
            for keyword in ("minItems", "maxItems"):
                self.assertNotIn(keyword, text)
            self.assertIn('"additionalProperties": false', text)
        self.assertIn("minItems", json.dumps(MANIFEST_SCHEMA))      # the original is not modified

    def test_required_and_enum_survive(self):
        cleaned = strict_schema(MANIFEST_SCHEMA)
        self.assertEqual(cleaned["required"], ["tasks", "scope", "limits", "needs"])
        self.assertEqual(cleaned["properties"]["tasks"]["items"]["properties"]["kind"]["enum"], ["code"])


class Installation(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-codex-install-")
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def npm_layout(self, with_native=True):
        """prefix/node_modules/@openai/codex (a Node launcher) and the platform package beside it."""
        scope = self.root / "lib" / "node_modules" / "@openai"
        launcher = scope / "codex" / "bin" / "codex.js"
        launcher.parent.mkdir(parents=True)
        launcher.write_text("#!/usr/bin/env node\nconsole.log('launcher')\n")
        (self.root / "bin").mkdir()
        (self.root / "bin" / "codex").symlink_to(launcher)
        if with_native:
            for package in ("codex-linux-x64", "codex-linux-arm64"):
                native = scope / package / "vendor" / "triple" / "bin" / "codex"
                native.parent.mkdir(parents=True)
                native.write_bytes(b"\x7fELF")
                (native.parent.parent / "codex-path").mkdir()
        return scope

    def test_an_npm_launcher_is_replaced_by_the_native_executable_it_starts(self):
        scope = self.npm_layout()
        found = native_binary(self.root / "bin" / "codex")            # through the symlink npm makes
        wanted = "codex-linux-x64" if platform.machine().lower() in ("x86_64", "amd64") else "codex-linux-arm64"
        self.assertEqual(found, (scope / wanted / "vendor" / "triple" / "bin" / "codex").resolve())

    def test_a_launcher_without_its_platform_package_is_refused_with_a_remedy(self):
        self.npm_layout(with_native=False)
        with self.assertRaises(ValueError) as caught:
            native_binary(self.root / "bin" / "codex")
        self.assertIn("native codex executable", str(caught.exception))

    def test_a_native_executable_and_a_missing_path_are_returned_as_they_are(self):
        native = self.root / "codex"
        native.write_bytes(b"\x7fELF")
        self.assertEqual(native_binary(native), native.resolve())
        self.assertEqual(native_binary(self.root / "nothing"), (self.root / "nothing").resolve())

    def test_the_vendor_layout_mounts_its_root_and_puts_the_helpers_on_the_path(self):
        self.npm_layout()
        adapter = CodexAdapter(PlainRunner(), binary=self.root / "bin" / "codex", config_dir=self.root,
                               allow_unsandboxed=True)
        vendor = adapter.binary.parent.parent
        self.assertEqual(adapter.root, vendor)
        self.assertTrue(adapter._env()["PATH"].startswith(str(vendor / "codex-path") + ":"))

    def test_a_lone_executable_mounts_only_its_own_directory_and_keeps_the_default_path(self):
        adapter = CodexAdapter(PlainRunner(), binary=STUB, config_dir=self.root, allow_unsandboxed=True)
        self.assertEqual(adapter.root, STUB.parent)
        self.assertNotIn("PATH", adapter._env())

    def test_real_agent_is_refused_outside_the_sandbox(self):
        with self.assertRaises(ValueError):
            CodexAdapter(PlainRunner(), binary=STUB, config_dir="/tmp")


class EndToEnd(PipelineCase):
    """Goal to merged pull request with the Codex adapter, planner and tester (stand-in CLI) in place of the mocks."""
    autonomy = {"level": "autonomous", "paths": ["src/**"]}
    hidden = {}

    def test_autonomous_goal_with_acceptance_tests_written_by_codex(self):
        login = self.root / "login"
        login.mkdir()
        pipeline = self.pipeline({})
        adapter = CodexAdapter(SANDBOX or PlainRunner(), binary=STUB, config_dir=login,
                               allow_unsandboxed=SANDBOX is None)
        pipeline.adapters = {"codex": adapter}
        pipeline.route = lambda ctx: "codex"
        pipeline.planner = AgentPlanner(adapter, timeout=30)
        pipeline.tester = AgentTester(adapter, timeout=30)
        if SANDBOX:
            pipeline.runner = SANDBOX
        self.store.add_goal(self.project, "add multiplication to the calculator")
        self.assertEqual(self.run_with_ci(pipeline), "idle")
        self.assertEqual(self.goal()["state"], "DONE")
        self.assertEqual(self.attempt()["adapter"], "codex")
        self.assertEqual(self.store.hidden(self.task()["id"])["behaviors"],
                         ["multiplies two integers, including negative ones"])
        self.assertEqual(self.remote_git("show", "--name-only", "--format=", "main"),
                         "src/calc.py\ntests/test_acceptance_mul.py")


if __name__ == "__main__":
    unittest.main()
