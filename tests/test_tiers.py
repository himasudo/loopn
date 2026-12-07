"""Model tiers on shared subscriptions, usage records, pausing, and the commands that run Loopn as a service.

A strong model plans and an efficient one implements, often on one login. Agents on one login share its quota,
so a cooldown reported by one holds for all of them. The owner can pause the controller and clear a cooldown
from the command line or the dashboard, and `loopn up` keeps the controller running for goals added later.
"""
import http.client
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import tomllib
import unittest

from loopn import Store
from loopn.adapters.base import AUTH_EXPIRED, QUOTA_EXHAUSTED, AdapterUnavailable
from loopn.adapters.claude import ClaudeAdapter, check_effort
from loopn.adapters.codex import CodexAdapter
from loopn.agents import AgentsUnavailable, Fleet, shared_down
from loopn.cli import agent_account, agent_roles, agent_summaries, agent_tables
from loopn.sandbox import BwrapRunner, PlainRunner, SandboxUnavailable
from loopn import scaffold

from support import MUL, REPO_ROOT, CliCase, PipelineCase, manifest

TESTS = Path(__file__).resolve().parent
try:
    SANDBOX = BwrapRunner()       # the Claude CLI finds its login where the sandbox mounts it
except SandboxUnavailable:
    SANDBOX = None


class Job:
    """An agent stand-in for Fleet.call: `go` answers, or reports the agent unavailable."""

    def __init__(self, name, down=None):
        self.name, self.down = name, down

    def go(self):
        if self.down:
            raise AdapterUnavailable(self.down, "%s is out" % self.name)
        return self.name


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-tiers-")
        self.now = [1000.0]
        self.store = Store(Path(self.temp.name) / "loopn.sqlite", clock=lambda: self.now[0])

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()


class SharedAccounts(StoreCase):
    ACCOUNTS = {"claude-plan": "claude", "claude-work": "claude", "codex-plan": "codex", "codex-work": "codex"}

    def fleet(self, accounts=ACCOUNTS, **down):
        adapters = {name: Job(name, down.get(name.replace("-", "_"))) for name in self.ACCOUNTS}
        return Fleet(self.store, adapters, order=["claude-work", "codex-work"], planners=["claude-plan", "codex-plan"],
                     testers=["claude-work", "codex-work"], accounts=accounts)

    def test_a_cooldown_reported_by_one_agent_holds_for_its_whole_account(self):
        fleet = self.fleet()
        fleet.mark("claude-work", QUOTA_EXHAUSTED, "usage limit reached")
        down = fleet.down()
        self.assertEqual(sorted(down), ["claude-plan", "claude-work"])
        self.assertEqual(down["claude-plan"]["agent"], "claude-work")
        self.assertEqual(down["claude-plan"]["until"], 1000 + 1800)
        self.assertEqual(fleet.route({"task_id": "t"}), "codex-work")

    def test_the_planner_moves_to_the_other_subscription_when_its_own_is_out(self):
        fleet = self.fleet()
        fleet.mark("claude-work", QUOTA_EXHAUSTED)
        self.assertEqual(fleet.call("plan", fleet.planners, lambda adapter: adapter, "go"), "codex-plan")

    def test_a_planner_that_runs_out_takes_its_worker_down_with_it(self):
        fleet = self.fleet(claude_plan=QUOTA_EXHAUSTED)
        self.assertEqual(fleet.call("plan", fleet.planners, lambda adapter: adapter, "go"), "codex-plan")
        self.assertIn("claude-work", fleet.down())
        self.assertEqual(fleet.route({"task_id": "t"}), "codex-work")

    def test_with_both_subscriptions_out_work_waits_for_the_first_back(self):
        fleet = self.fleet()
        fleet.mark("claude-plan", AUTH_EXPIRED)
        fleet.mark("codex-work", QUOTA_EXHAUSTED)
        with self.assertRaises(AgentsUnavailable) as caught:
            fleet.route({"task_id": "t"})
        self.assertEqual(caught.exception.seconds, 900)            # the login comes back before the quota

    def test_the_cooldown_that_ends_last_applies_to_the_account(self):
        fleet = self.fleet()
        fleet.mark("claude-plan", AUTH_EXPIRED)                     # 900 s
        fleet.mark("claude-work", QUOTA_EXHAUSTED)                  # 1800 s
        self.assertEqual(fleet.down()["claude-plan"]["until"], 1000 + 1800)

    def test_agents_without_an_account_keep_their_own_cooldowns(self):
        fleet = self.fleet(accounts=None)
        fleet.mark("claude-work", QUOTA_EXHAUSTED)
        self.assertEqual(list(fleet.down()), ["claude-work"])
        self.assertEqual(fleet.route({"task_id": "t"}), "codex-work")

    def test_shared_down_keeps_agents_it_does_not_know(self):
        down = {"gone": {"status": QUOTA_EXHAUSTED, "until": 5, "reason": ""}}
        self.assertEqual(shared_down(down, {"a": "x"}), {"gone": {**down["gone"], "agent": "gone"}})

    def test_every_run_is_recorded_for_the_usage_view(self):
        fleet = self.fleet(claude_plan=QUOTA_EXHAUSTED)
        fleet.call("plan", fleet.planners, lambda adapter: adapter, "go")
        usage = self.store.agent_usage(0)
        self.assertEqual(usage["claude-plan"], {"runs": 1, "seconds": 0.0, "jobs": {"plan": 1}, "limited": 1})
        self.assertEqual(usage["codex-plan"]["jobs"], {"plan": 1})
        self.assertEqual(usage["codex-plan"]["limited"], 0)


class Usage(StoreCase):
    def test_only_runs_inside_the_window_count(self):
        self.store.agent_run("codex-work", "implement", 100, 160, "ok")
        self.store.agent_run("codex-work", "test", 500, 530, "ok")
        self.store.agent_run("codex-work", "implement", 600, 610, "quota_exhausted")
        usage = self.store.agent_usage(400)["codex-work"]
        self.assertEqual((usage["runs"], usage["seconds"], usage["limited"]), (2, 40.0, 1))
        self.assertEqual(usage["jobs"], {"test": 1, "implement": 1})

    def test_clearing_a_cooldown_says_which_agents_were_cooling_down(self):
        self.store.agent_down("claude-work", QUOTA_EXHAUSTED, 5000, "limit")
        self.assertEqual(self.store.agents_ready(["claude-plan", "claude-work"], "owner"), ["claude-work"])
        self.assertEqual(self.store.agents_down(), {})
        self.assertEqual([e["action"] for e in self.store.read("events") if e["entity"] == "agent"], ["unavailable", "ready"])


class Pausing(PipelineCase):
    plans = {"add multiplication": manifest()}

    def test_a_paused_controller_starts_no_attempt_until_resumed(self):
        self.approve()
        pipeline = self.pipeline({"mul": [{"files": {"src/calc.py": MUL}}]})
        self.assertTrue(self.store.set_paused(True, "owner"))
        self.assertEqual(pipeline.tick(), "idle")
        self.assertEqual(self.store.read("attempts"), [])
        self.assertTrue(self.store.set_paused(False, "owner"))
        self.assertNotEqual(pipeline.tick(), "idle")
        self.assertEqual(len(self.store.read("attempts")), 1)

    def test_a_paused_controller_plans_no_goal(self):
        self.store.add_goal(self.project, "add multiplication")
        pipeline = self.pipeline({})
        self.store.set_paused(True, "owner")
        self.assertEqual(pipeline.tick(), "idle")
        self.assertEqual(self.goal()["state"], "QUEUED")
        self.store.set_paused(False, "owner")
        pipeline.tick()
        self.assertNotEqual(self.goal()["state"], "QUEUED")

    def test_pausing_twice_changes_nothing_the_second_time(self):
        self.assertTrue(self.store.set_paused(True, "a"))
        self.assertFalse(self.store.set_paused(True, "b"))
        self.assertEqual(self.store.paused()["by"], "a")
        self.assertFalse(self.store.set_paused(False, "a") and self.store.set_paused(False, "a"))
        self.assertIsNone(self.store.paused())
        self.assertEqual([e["action"] for e in self.store.read("events") if e["entity"] == "controller"], ["paused", "resumed"])


class Effort(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-effort-")
        self.login = Path(self.temp.name) / "login"
        self.login.mkdir()
        self.work = Path(self.temp.name) / "work"
        self.work.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def argv(self):
        return json.loads((self.login / "argv.json").read_text())

    def test_codex_is_asked_for_the_model_and_reasoning_effort(self):
        adapter = CodexAdapter(PlainRunner(), binary=TESTS / "fake_codex" / "codex", config_dir=self.login,
                               model="gpt-plan", effort="high", allow_unsandboxed=True)
        adapter.ask(self.work, "anything", timeout=30)
        argv = self.argv()
        self.assertEqual(argv[argv.index("-m") + 1], "gpt-plan")
        self.assertEqual(argv[argv.index("-c") + 1], 'model_reasoning_effort="high"')

    @unittest.skipIf(SANDBOX is None, "needs the sandbox")
    def test_claude_is_asked_for_the_model_and_effort(self):
        adapter = ClaudeAdapter(SANDBOX, binary=TESTS / "fake_claude" / "claude", config_dir=self.login,
                                model="opus", effort="low")
        adapter.ask(self.work, "anything", timeout=30)
        argv = self.argv()
        self.assertEqual(argv[argv.index("--model") + 1], "opus")
        self.assertEqual(argv[argv.index("--effort") + 1], "low")

    @unittest.skipIf(SANDBOX is None, "needs the sandbox")
    def test_no_effort_leaves_the_cli_default(self):
        adapter = ClaudeAdapter(SANDBOX, binary=TESTS / "fake_claude" / "claude", config_dir=self.login)
        adapter.ask(self.work, "anything", timeout=30)
        self.assertNotIn("--effort", self.argv())

    def test_an_effort_that_is_not_one_word_is_refused(self):
        for bad in ("high; rm -rf /", "HIGH", "--model", 3, "a" * 40):
            with self.assertRaises(ValueError, msg=bad):
                check_effort(bad)
        self.assertEqual(check_effort("xhigh"), "xhigh")
        self.assertIsNone(check_effort(""))


TIERED = """
[project]
name = "x"
repository = "o/x"
[policy]
remote = "r"
base = "main"
test_command = ["true"]
[agents.claude-plan]
kind = "claude"
model = "opus"
effort = "high"
[agents.claude-work]
kind = "claude"
model = "sonnet"
[agents.codex-plan]
kind = "codex"
model = "gpt-6-astra"
[agents.codex-work]
kind = "codex"
config_dir = "/elsewhere/.codex"
[planner]
agents = ["claude-plan", "codex-plan"]
[routing]
order = ["codex-work", "claude-work"]
[tester]
agents = ["claude-work", "codex-work"]
"""


class Configuration(unittest.TestCase):
    def test_agents_on_the_same_login_are_one_account(self):
        config = tomllib.loads(TIERED)
        accounts = {name: agent_account(name, table) for name, table in agent_tables(config).items()}
        self.assertEqual(accounts["claude-plan"], "claude")
        self.assertEqual(accounts["claude-work"], "claude")
        self.assertEqual(accounts["codex-plan"], "codex")
        self.assertEqual(accounts["codex-work"], "codex:/elsewhere/.codex")       # another login is another account

    def test_an_account_named_in_the_config_wins_and_a_mock_is_its_own(self):
        self.assertEqual(agent_account("w", {"kind": "codex", "account": " team-plus "}), "team-plus")
        self.assertEqual(agent_account("scripted", {"kind": "mock"}), "scripted")
        with self.assertRaises(SystemExit):
            agent_tables({"agents": {"a": {"kind": "mock", "account": ""}}})

    def test_roles_follow_planner_routing_and_tester(self):
        roles = agent_roles(tomllib.loads(TIERED))
        self.assertEqual(roles["claude-plan"], [("plan", 1)])
        self.assertEqual(roles["codex-plan"], [("plan", 2)])
        self.assertEqual(roles["codex-work"], [("implement", 1), ("test", 2)])
        self.assertEqual(roles["claude-work"], [("implement", 2), ("test", 1)])

    def test_without_lists_every_agent_does_every_job_in_order(self):
        config = {"agents": {"claude": {}, "codex": {}}, "planner": {"kind": "agent"}, "tester": {"kind": "agent"}}
        self.assertEqual(agent_roles(config)["codex"], [("plan", 2), ("implement", 2), ("test", 2)])
        self.assertEqual(agent_roles({"adapter": {"kind": "mock"}, "planner": {"kind": "mock"}})["mock"], [("implement", 1)])

    def test_the_summary_for_the_dashboard_holds_no_paths_or_secrets(self):
        summary = {a["name"]: a for a in agent_summaries(tomllib.loads(TIERED))}
        self.assertEqual(summary["claude-plan"], {"name": "claude-plan", "kind": "claude", "model": "opus", "effort": "high",
                                                  "account": "claude", "roles": [{"role": "plan", "rank": 1}]})
        self.assertNotIn("config_dir", summary["codex-work"])

    def test_init_tiered_writes_a_planner_and_a_worker_per_cli(self):
        findings = scaffold.Findings(Path("."), "o/x", "https://github.com/o/x.git", "origin", "main", "", ["true"], "",
                                     [".github/**"], ["ci"], "")
        config = tomllib.loads(scaffold.render(scaffold.build(findings, agents=["codex", "claude"], tiered=True)))
        self.assertEqual(list(config["agents"]), ["codex-plan", "codex-work", "claude-plan", "claude-work"])
        self.assertEqual(config["planner"]["agents"], ["codex-plan", "claude-plan"])
        self.assertEqual(config["routing"]["order"], ["codex-work", "claude-work"])
        self.assertEqual(config["tester"]["agents"], ["codex-work", "claude-work"])
        self.assertEqual(config["agents"]["claude-plan"]["kind"], "claude")
        self.assertEqual(config["agents"]["codex-plan"]["effort"], "high")
        self.assertEqual(agent_account("claude-plan", config["agents"]["claude-plan"]),
                         agent_account("claude-work", config["agents"]["claude-work"]))

    def test_init_without_tiers_is_unchanged(self):
        findings = scaffold.Findings(Path("."), "o/x", "https://github.com/o/x.git", "origin", "main", "", ["true"], "",
                                     [".github/**"], ["ci"], "")
        config = tomllib.loads(scaffold.render(scaffold.build(findings, agents=["codex"])))
        self.assertEqual(config["agents"], {"codex": {}})
        self.assertEqual(config["planner"]["agents"], ["codex"])


class Commands(CliCase):
    def test_pause_and_resume_from_the_command_line(self):
        self.approve()
        self.assertIn("paused", self.loopn("pause").stdout)
        self.assertEqual(self.loopn("pause").stdout.strip(), "already paused")
        self.assertIn("paused by cli:", self.loopn("status").stdout)
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "idle")
        self.assertEqual(self.branches(), ["main"])                    # nothing was started
        self.assertEqual(self.loopn("resume").stdout.strip(), "resumed")
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "waiting")
        self.assertEqual(len(self.fake.pulls), 1)

    def test_clear_a_cooldown_from_the_command_line(self):
        self.loopn("project", "add")
        self.assertIn("was not cooling down", self.loopn("agents", "--ready", "mock").stdout)
        self.query_write("INSERT INTO agent_health VALUES ('mock','quota_exhausted',%d,'limit',0)" % (time.time() + 600))
        self.assertIn("cooldown cleared", self.loopn("agents", "--ready", "mock").stdout)
        self.assertEqual(self.query("SELECT COUNT(*) FROM agent_health"), [(0,)])
        self.assertNotEqual(self.loopn("agents", "--ready", "nobody").returncode, 0)

    def query_write(self, sql):
        db = sqlite3.connect(self.home / "loopn.sqlite")
        try:
            db.execute(sql)
            db.commit()
        finally:
            db.close()

    def wait_for(self, check, seconds=30):
        deadline = time.time() + seconds
        while time.time() < deadline:
            value = check()
            if value:
                return value
            time.sleep(0.2)
        self.fail("timed out")

    def start(self, *args):
        env = {**os.environ, "PYTHONPATH": str(REPO_ROOT), "LOOPN_SERVE_TOKEN": "test-token-" + "x" * 16}
        process = subprocess.Popen([sys.executable, "-m", "loopn.cli", "--config", str(self.config), *args], env=env,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        def stop():
            if process.poll() is None:
                process.kill()
                process.wait()
            process.stdout.close()
            process.stderr.close()
        self.addCleanup(stop)
        return process

    def goal_state(self):
        rows = self.query("SELECT state FROM goals")
        return rows[0][0] if rows else None

    def test_run_watch_stays_up_and_plans_a_goal_added_later(self):
        self.loopn("project", "add")
        process = self.start("run", "--watch")
        time.sleep(1.5)
        self.assertIsNone(process.poll(), "run --watch exited with nothing to do")
        self.assertEqual(self.loopn("goal", "add", self.goal_text).returncode, 0)
        self.assertEqual(self.wait_for(lambda: self.goal_state() == "NEEDS_OWNER" and "NEEDS_OWNER"), "NEEDS_OWNER")
        process.send_signal(signal.SIGINT)
        process.wait(15)

    def test_up_serves_the_dashboard_while_the_controller_runs(self):
        self.loopn("project", "add")
        process = self.start("up", "--port", "0")
        line = process.stdout.readline()
        match = re.search(r"http://127\.0\.0\.1:(\d+)/", line)
        self.assertTrue(match, line)
        port = int(match.group(1))

        def call(method, path, body=None):
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            headers = {"Authorization": "Bearer test-token-" + "x" * 16}
            if body is not None:
                headers["Content-Type"] = "application/json"
            connection.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
            response = connection.getresponse()
            data = json.loads(response.read())
            connection.close()
            return response.status, data

        self.wait_for(lambda: call("GET", "/api/state")[1]["controller"]["running"])
        self.assertEqual(call("POST", "/api/goals", {"text": self.goal_text})[0], 200)
        self.wait_for(lambda: self.goal_state() == "NEEDS_OWNER")
        status, body = call("POST", "/api/control", {"paused": True})
        self.assertEqual((status, body["changed"]), (200, True))
        self.assertTrue(call("GET", "/api/state")[1]["controller"]["paused"]["by"].startswith("web:"))
        process.send_signal(signal.SIGINT)
        self.assertEqual(process.wait(15), 0)


if __name__ == "__main__":
    unittest.main()
