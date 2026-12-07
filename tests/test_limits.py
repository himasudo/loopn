"""Subscription limits: what each login says about its windows, and what Loopn does with it (limits.py)."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from loopn import Store
from loopn.adapters import MockAdapter
from loopn.adapters.claude import ClaudeAdapter
from loopn.adapters.codex import CodexAdapter
from loopn.agents import Fleet
from loopn.cli import describe_limits
from loopn.limits import (LimitWatch, codex_answer, from_claude_run, from_claude_usage, from_codex, has_room, reset_time,
                          used_up, window_name)
from loopn.sandbox import BwrapRunner, PlainRunner, SandboxUnavailable

from support import REPO_ROOT

HERE = Path(__file__).resolve().parent
CLAUDE, CODEX = HERE / "fake_claude" / "claude", HERE / "fake_codex" / "codex"
try:
    SANDBOX = BwrapRunner()
except SandboxUnavailable:
    SANDBOX = None
REQUIRED = os.environ.get("LOOPN_REQUIRE_SANDBOX") == "1"

# What claude 2.1.335 printed after a run on a Pro plan (the event, shortened to the fields Loopn reads).
CLAUDE_EVENT = json.dumps({"type": "rate_limit_event", "rate_limit_info": {
    "status": "allowed", "resetsAt": 1796683200, "rateLimitType": "five_hour", "overageStatus": "rejected",
    "isUsingOverage": False, "unifiedWindows": {
        "five_hour": {"utilization": 0, "resetsAt": 1796683200, "status": "allowed"},
        "seven_day": {"utilization": 0.56, "resetsAt": 1796785200, "status": "allowed"}}}})
# What `claude -p /usage` printed on the same login.
CLAUDE_USAGE = ("You are currently using your subscription to power your Claude Code usage\n\n"
                "Current session: 0% used · resets Dec 8, 4:10am (Asia/Kolkata)\n"
                "Current week (all models): 57% used · resets Dec 9, 8:30am (Asia/Kolkata)\n\n"
                "What's contributing to your usage?\nApproximate · sessions on this machine only\n")
# What codex-cli 0.163.0 answered to account/rateLimits/read on a free ChatGPT plan.
CODEX_FREE = {"id": 2, "result": {"ordinaryUsageAllowed": True, "rateLimits": {
    "limitId": "codex", "primary": {"usedPercent": 8, "windowDurationMins": 43200, "resetsAt": 1799242804},
    "secondary": None, "credits": {"hasCredits": False}, "planType": "free", "rateLimitReachedType": None}}}
NOW = 1796665000.0          # 2026-12-07 17:36 UTC, when those were read


class Readings(unittest.TestCase):
    def test_a_claude_run_reports_each_window_as_a_share_used(self):
        reading = from_claude_run("noise\n" + CLAUDE_EVENT + '\n{"type": "result"}')
        self.assertEqual(reading["windows"], [
            {"name": "5h", "used": 0.0, "resets_at": 1796683200.0, "status": "allowed"},
            {"name": "7d", "used": 56.0, "resets_at": 1796785200.0, "status": "allowed"}])

    def test_a_refused_claude_run_marks_the_window_that_refused_it(self):
        event = json.loads(CLAUDE_EVENT)
        event["rate_limit_info"]["status"] = "rejected"
        event["rate_limit_info"]["unifiedWindows"]["five_hour"]["utilization"] = 1.0
        reading = from_claude_run(json.dumps(event))
        self.assertEqual([(w["name"], w["status"]) for w in reading["windows"]], [("5h", "rejected"), ("7d", "allowed")])
        self.assertEqual(used_up(reading, NOW), 1796683200 + 30)

    def test_a_run_without_an_event_reports_nothing(self):
        self.assertIsNone(from_claude_run('{"type": "result", "result": "rate limit mentioned in passing"}'))
        self.assertIsNone(from_claude_run('{"type": "rate_limit_event", "rate_limit_info": "?"}'))

    def test_claude_usage_text_gives_the_same_windows_with_their_reset_times(self):
        reading = from_claude_usage(CLAUDE_USAGE, NOW)
        self.assertEqual([(w["name"], w["used"], w["status"]) for w in reading["windows"]],
                         [("5h", 0.0, "allowed"), ("7d", 57.0, "allowed")])
        # 4:10am on Dec 8 in Kolkata is 22:40 UTC on Dec 7; the week resets on Dec 9 at 03:00 UTC
        self.assertEqual(reading["windows"][0]["resets_at"], 1796683200.0)
        self.assertEqual(reading["windows"][1]["resets_at"], 1796785200.0)

    def test_reset_times_the_cli_may_print(self):
        self.assertEqual(reset_time("6pm (UTC)", NOW), 1796666400.0)               # later today, 18:00
        self.assertEqual(reset_time("5pm (UTC)", NOW), 1796749200.0)               # 17:00 has passed: tomorrow
        self.assertEqual(reset_time("6:05PM (UTC)", NOW), 1796666700.0)
        self.assertEqual(reset_time("Jan 2, 9am (UTC)", NOW), 1798880400.0)        # early next year
        for unclear in ("soon", "25pm (UTC)", "4pm (Not/AZone)", "Feb 30, 1am (UTC)", ""):
            self.assertIsNone(reset_time(unclear, NOW), unclear)

    def test_usage_text_without_windows_is_no_reading(self):
        self.assertIsNone(from_claude_usage("Your organisation does not show usage.", NOW))

    def test_a_used_up_usage_line_is_refused(self):
        reading = from_claude_usage("Current session: 100% used · resets 6pm (UTC)", NOW)
        self.assertEqual(reading["windows"][0]["status"], "rejected")
        self.assertEqual(used_up(reading, NOW), 1796666400 + 30)

    def test_codex_names_its_windows_by_their_length(self):
        reading = from_codex(CODEX_FREE)
        self.assertEqual(reading, {"plan": "free", "windows": [
            {"name": "30d", "used": 8.0, "resets_at": 1799242804.0, "status": "allowed"}]})
        self.assertEqual((window_name(300), window_name(10080), window_name(90)), ("5h", "7d", "90m"))

    def test_codex_says_when_ordinary_use_is_refused(self):
        answer = json.loads(json.dumps(CODEX_FREE))
        answer["result"]["ordinaryUsageAllowed"] = False
        answer["result"]["rateLimits"]["primary"]["usedPercent"] = 100
        reading = from_codex(answer)
        self.assertEqual(reading["windows"][0]["status"], "rejected")
        self.assertEqual(used_up(reading, NOW), 1799242804 + 30)
        self.assertFalse(has_room(reading))

    def test_an_error_or_a_missing_answer_is_no_reading(self):
        self.assertIsNone(from_codex({"id": 2, "error": {"message": "not signed in"}}))
        self.assertIsNone(from_codex(None))
        self.assertIsNone(codex_answer("LOOPN-LIMITS {broken"))
        self.assertEqual(codex_answer("noise\nLOOPN-LIMITS {\"id\": 2}\n"), {"id": 2})

    def test_room_and_resets(self):
        self.assertTrue(has_room(from_codex(CODEX_FREE)))
        self.assertFalse(has_room({"windows": []}))
        self.assertIsNone(used_up(from_codex(CODEX_FREE), NOW))
        far = {"windows": [{"name": "5h", "used": 100.0, "resets_at": NOW + 60 * 86400, "status": "rejected"}]}
        self.assertIsNone(used_up(far, NOW))             # a reset two months away is not believed
        past = {"windows": [{"name": "5h", "used": 100.0, "resets_at": NOW - 10, "status": "rejected"}]}
        self.assertIsNone(used_up(past, NOW))

    def test_a_reading_in_one_line(self):
        line = describe_limits("claude", {"plan": "pro", "windows": [
            {"name": "5h", "used": 12.0, "resets_at": None, "status": "allowed"},
            {"name": "7d", "used": 100.0, "resets_at": None, "status": "rejected"}]})
        self.assertEqual(line, "claude (pro): 5h 12% used; 7d 100% used (used up)")


class AdapterCase(unittest.TestCase):
    sandboxed = False

    def setUp(self):
        if self.sandboxed and SANDBOX is None:
            if REQUIRED:
                self.fail("sandbox required but unavailable")
            self.skipTest("no usable bubblewrap")
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-limits-")
        root = Path(self.temp.name)
        self.work, self.claude_login, self.codex_login = root / "work", root / "claude", root / "codex"
        for path in (self.work, self.claude_login, self.codex_login):
            path.mkdir()
        runner = SANDBOX if self.sandboxed else PlainRunner()
        self.claude = ClaudeAdapter(runner, binary=CLAUDE, config_dir=self.claude_login,
                                    allow_unsandboxed=not self.sandboxed)
        self.codex = CodexAdapter(runner, binary=CODEX, config_dir=self.codex_login, allow_unsandboxed=not self.sandboxed)
        self.store = Store(root / "home" / "loopn.sqlite")

    def tearDown(self):
        if hasattr(self, "temp"):
            self.store.close()
            self.temp.cleanup()


class AdapterReadings(AdapterCase):
    def test_claude_reads_its_plan_and_windows_without_calling_a_model(self):
        reading = self.claude.read_limits()
        self.assertEqual(reading["plan"], "pro")
        self.assertEqual([(w["name"], w["used"]) for w in reading["windows"]], [("5h", 12.0), ("7d", 57.0)])
        self.assertIsNotNone(reading["windows"][0]["resets_at"])

    def test_a_signed_out_claude_has_no_reading(self):
        (self.claude_login / "logged-out").write_text("")
        self.assertIsNone(self.claude.read_limits())

    def test_codex_reads_its_plan_and_windows_from_the_app_server(self):
        reading = self.codex.read_limits()
        self.assertEqual(reading["plan"], "plus")
        self.assertEqual([(w["name"], w["used"], w["status"]) for w in reading["windows"]],
                         [("5h", 8.0, "allowed"), ("7d", 41.0, "allowed")])

    def test_codex_without_an_answer_has_no_reading(self):
        (self.codex_login / "NO_LIMITS").write_text("")
        self.assertIsNone(self.codex.read_limits())

    def test_a_claude_run_hands_its_reading_to_the_fleet(self):
        Fleet(self.store, {"claude": self.claude})
        self.claude.run(self.work, task_id="mul", attempt=1, prompt="add mul", timeout=30)
        kept = self.store.limits()["claude"]
        self.assertEqual(kept["source"], "run")
        self.assertEqual([(w["name"], w["used"]) for w in kept["windows"]], [("5h", 12.0), ("7d", 57.0)])

    def test_out_of_quota_lasts_until_the_window_resets(self):
        fleet = Fleet(self.store, {"claude": self.claude})
        result = self.claude.run(self.work, task_id="mul", attempt=1, prompt="QUOTA", timeout=30)
        self.assertEqual(result.status, "quota_exhausted")
        resets = self.store.limits()["claude"]["windows"][0]["resets_at"]
        self.assertEqual(fleet.until("quota_exhausted", "claude"), resets + 30)
        self.assertAlmostEqual(resets, time.time() + 7200, delta=60)

    def test_codex_out_of_quota_asks_the_login_when_it_resets(self):
        (self.codex_login / "OUT_OF_QUOTA").write_text("")
        fleet = Fleet(self.store, {"codex": self.codex})
        self.assertAlmostEqual(fleet.until("quota_exhausted", "codex"), time.time() + 5400 + 30, delta=60)
        self.assertEqual(self.store.limits()["codex"]["plan"], "plus")

    def test_without_a_reading_the_cooldown_is_the_configured_one(self):
        fleet = Fleet(self.store, {"mock": MockAdapter({})}, cooldowns={"quota_exhausted": 600})
        self.assertAlmostEqual(fleet.until("quota_exhausted", "mock"), time.time() + 600, delta=5)
        fleet = Fleet(self.store, {"claude": self.claude})
        self.assertAlmostEqual(fleet.until("auth_expired", "claude"), time.time() + 900, delta=5)

    def test_the_watch_sets_a_used_up_account_aside_and_takes_it_back(self):
        watch = LimitWatch(self.store.path, {"codex-plan": self.codex, "codex-work": self.codex},
                           {"codex-plan": "codex", "codex-work": "codex"})
        self.assertEqual(watch.once(self.store, force=True), ["codex"])
        self.assertEqual(self.store.agents_down(), {})
        (self.codex_login / "OUT_OF_QUOTA").write_text("")
        watch.once(self.store, force=True)
        down = self.store.agents_down()
        self.assertEqual(list(down), ["codex-plan"])               # one mark: the account's other agents share it
        self.assertEqual(down["codex-plan"]["status"], "quota_exhausted")
        self.assertIn("5h limit is used up", down["codex-plan"]["reason"])
        watch.once(self.store, force=True)
        self.assertEqual(len([e for e in self.store.read("events") if e["action"] == "unavailable"]), 1)
        (self.codex_login / "OUT_OF_QUOTA").unlink()
        watch.once(self.store, force=True)
        self.assertEqual(self.store.agents_down(), {})
        ready = [e for e in self.store.read("events") if e["action"] == "ready"]
        self.assertEqual(json.loads(ready[-1]["detail"]), {"by": "loopn:limits"})

    def test_the_watch_leaves_an_expired_login_alone(self):
        self.store.agent_down("codex", "auth_expired", time.time() + 900, "logged out")
        LimitWatch(self.store.path, {"codex": self.codex}, {"codex": "codex"}).once(self.store, force=True)
        self.assertEqual(self.store.agents_down()["codex"]["status"], "auth_expired")

    def test_an_account_is_read_again_when_asked_after_a_run_and_on_schedule(self):
        clock = [5000.0]
        watch = LimitWatch(self.store.path, {"codex": self.codex}, {"codex": "codex"}, every=600, clock=lambda: clock[0])
        self.assertEqual(watch.once(self.store), ["codex"])           # first look
        self.assertEqual(watch.once(self.store), [])
        clock[0] += 130
        self.store.agent_run("codex", "implement", clock[0] - 20, clock[0] - 10, "ok")
        self.assertEqual(watch.once(self.store), ["codex"])           # a run since the last reading
        self.assertEqual(watch.once(self.store), [])
        self.store.request_limits()
        self.assertEqual(watch.once(self.store), ["codex"])           # the dashboard asked
        clock[0] += 601
        self.assertEqual(watch.once(self.store), ["codex"])           # on schedule

    def test_a_read_that_shows_no_window_keeps_the_last_reading(self):
        """The CLI prints /usage without its windows when it could not get them; that is not a reading of 0%."""
        watch = LimitWatch(self.store.path, {"claude": self.claude}, {"claude": "claude"})
        self.assertEqual(watch.once(self.store, force=True), ["claude"])
        before = self.store.limits()["claude"]
        (self.claude_login / "NO_USAGE").write_text("")
        self.assertEqual(self.claude.read_limits(), {"plan": "pro", "windows": []})
        self.assertEqual(watch.once(self.store, force=True), [])          # not counted as read
        self.assertEqual(self.store.limits()["claude"], before)             # windows and their time kept

    def test_a_reading_without_a_plan_keeps_the_plan_known(self):
        self.store.set_limits("claude", {"plan": "pro", "windows": []}, source="check")
        self.store.set_limits("claude", {"plan": None, "windows": [{"name": "5h", "used": 3.0}]}, source="run")
        self.assertEqual(self.store.limits()["claude"]["plan"], "pro")


class AdapterReadingsInSandbox(AdapterReadings):
    sandboxed = True


class Command(unittest.TestCase):
    """`loopn limits` and `loopn status` as processes, in the sandbox the real kinds need."""

    def setUp(self):
        if SANDBOX is None:
            if REQUIRED:
                self.fail("sandbox required but unavailable")
            self.skipTest("no usable bubblewrap")
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-limits-cli-")
        self.root = Path(self.temp.name)
        (self.root / "claude").mkdir()
        (self.root / "codex").mkdir()
        self.config = self.root / "loopn.toml"
        self.config.write_text("\n".join([
            '[project]', 'name = "Calc"', 'repository = "acme/calc"',
            '[policy]', 'remote = "/nowhere"', 'base = "main"', 'test_command = ["true"]',
            '[agents.claude-plan]', 'kind = "claude"', 'model = "opus"', 'binary = "%s"' % CLAUDE,
            'config_dir = "%s"' % (self.root / "claude"),
            '[agents.claude-work]', 'kind = "claude"', 'model = "sonnet"', 'binary = "%s"' % CLAUDE,
            'config_dir = "%s"' % (self.root / "claude"),
            '[agents.codex-work]', 'kind = "codex"', 'binary = "%s"' % CODEX, 'config_dir = "%s"' % (self.root / "codex"),
            '']))

    def tearDown(self):
        if hasattr(self, "temp"):
            self.temp.cleanup()

    def loopn(self, *args):
        env = {**os.environ, "PYTHONPATH": str(REPO_ROOT)}
        return subprocess.run([sys.executable, "-m", "loopn.cli", "--config", str(self.config), *args], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=120)

    def test_limits_reads_each_login_once_and_status_shows_them(self):
        done = self.loopn("limits")
        self.assertEqual(done.returncode, 0, done.stderr)
        lines = done.stdout.splitlines()
        self.assertEqual(len(lines), 2, done.stdout)                 # two logins, though three agents
        self.assertRegex(lines[0], r"^claude:[^ ]* \(pro\): 5h 12% used, resets .+; 7d 57% used, resets .+$")
        self.assertRegex(lines[1], r"^codex:[^ ]* \(plus\): 5h 8% used, resets .+; 7d 41% used, resets .+$")
        status = self.loopn("status")
        self.assertIn("limits claude:", status.stdout)
        self.assertIn("(plus): 5h 8% used", status.stdout)


if __name__ == "__main__":
    unittest.main()
