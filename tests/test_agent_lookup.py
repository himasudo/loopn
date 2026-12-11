"""Agents are found again on every run, so a CLI that an update moved is picked up by itself; one that cannot be found
is set aside like one out of quota, and its work goes to the next agent; and work goes first to the accounts with the
most quota left."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from loopn import logins
from loopn.adapters import AdapterUnavailable, MockAdapter, Result
from loopn.adapters.base import NOT_INSTALLED, missing_cli
from loopn.adapters.claude import ClaudeAdapter
from loopn.pipeline import IDLE, WAITING
from loopn.planner import MANIFEST_SCHEMA
from loopn.sandbox import PlainRunner

from support import MUL, manifest
from test_agents import GOOD, Agent, FleetCase


def executable(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\necho claude\n")
    path.chmod(0o755)
    return path


class Finding(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        desktop = self.root / "Claude" / "claude-code"
        for patcher in (mock.patch.object(logins, "DESKTOP_CLAUDE", (str(desktop),)),
                        mock.patch.object(logins, "DEFAULT_BINARIES", {"claude": str(self.root / "nowhere"),
                                                                       "codex": str(self.root / "nowhere")}),
                        mock.patch("loopn.logins.shutil.which", return_value=None)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.desktop = desktop

    def test_a_path_that_an_update_removed_falls_back_to_the_newest_copy_the_desktop_app_unpacked(self):
        executable(self.desktop / "2.1.9" / "aaa" / "claude")
        newest = executable(self.desktop / "2.1.341" / "bfc" / "claude")
        executable(self.desktop / "2.1.40" / "ccc" / "claude")
        gone = self.desktop / "2.1.335" / "e72" / "claude"
        self.assertEqual(logins.find_binary("claude", str(gone)), newest)

    def test_a_path_that_is_there_is_used_and_codex_is_not_looked_for_in_the_desktop_app(self):
        mine = executable(self.root / "bin" / "claude")
        executable(self.desktop / "2.1.341" / "bfc" / "claude")
        self.assertEqual(logins.find_binary("claude", str(mine)), mine)
        self.assertIsNone(logins.find_binary("codex", None))

    def test_a_claude_found_nowhere_is_reported_as_not_installed(self):
        adapter = ClaudeAdapter(PlainRunner(), binary=str(self.root / "gone" / "claude"), config_dir=self.root,
                                allow_unsandboxed=True)
        result = adapter.run(self.root, task_id="t", attempt=1, prompt="p", timeout=5)
        self.assertEqual(result.status, NOT_INSTALLED)
        self.assertIn("Claude Code was not found", result.detail)
        with self.assertRaises(AdapterUnavailable) as caught:
            adapter.structured(self.root, "p", {}, timeout=5)
        self.assertEqual(caught.exception.status, NOT_INSTALLED)
        self.assertFalse(adapter.probe()[0])

    def test_the_sandbox_saying_a_path_is_gone_is_the_cli_not_being_there(self):
        said = "bwrap: Can't find source path /home/x/.config/Claude/claude-code/2.1.335/e72: No such file or directory"
        self.assertEqual(missing_cli(1, said).status, NOT_INSTALLED)
        self.assertIsNone(missing_cli(0, said))
        self.assertIsNone(missing_cli(1, "some other failure"))


class Missing(FleetCase):
    autonomy = {"level": "autonomous"}

    def test_work_for_an_agent_whose_cli_is_gone_goes_to_the_next_and_it_is_looked_for_again_soon(self):
        self.approve()
        first, second = Agent("first", down=NOT_INSTALLED), Agent("second")
        self.assertEqual(self.fleet_pipeline([first, second]).run(), WAITING)
        self.assertEqual(self.attempts(), [(1, "second", "RUNNING", "PUBLISHED")])
        self.assertEqual(self.store.agents_down()["first"]["until"], 1000 + 300)

    def test_a_planner_that_fails_is_followed_by_the_next_and_the_goal_is_planned(self):
        class Broken(Agent):
            def structured(self, workspace, prompt, schema, *, timeout, writable=True):
                self.answered.append("plan")
                raise ValueError("run failed: something odd")
        self.store.add_goal(self.project, "one task")
        broken, good = Broken("broken"), Agent("good", plan=manifest())
        self.fleet_pipeline([broken, good], plans=True).run()
        self.assertEqual(self.goal()["state"], "RUNNING")
        self.assertEqual((broken.answered, good.answered), (["plan"], ["plan"]))

    def test_the_goal_is_given_up_only_when_every_planner_failed_and_says_what_each_said(self):
        class Broken(Agent):
            def structured(self, workspace, prompt, schema, *, timeout, writable=True):
                raise ValueError("run failed: " + self.name)
        self.store.add_goal(self.project, "one task")
        self.fleet_pipeline([Broken("a"), Broken("b")], plans=True).run()
        self.assertEqual(self.goal()["state"], "BLOCKED")
        self.assertEqual(self.goal()["reason"], "planner did not produce a usable plan: a: planner run failed: a; "
                                                "b: planner run failed: b")

    def test_a_goal_whose_planner_failed_does_not_use_up_its_re_plans(self):
        self.store.add_goal(self.project, "one task")
        goal = self.goal()["id"]
        self.approve()                                    # a plan of the goal ran, and its task is stuck
        self.store.db.execute("UPDATE phases SET goal_id=?", (goal,))
        self.store.db.execute("UPDATE tasks SET state='BLOCKED', reason='verification: tests failed'")
        self.store.db.execute("UPDATE goals SET state='BLOCKED', phase_id=(SELECT id FROM phases), "
                              "reason='planner did not produce a usable plan: planner run failed'")
        self.fleet_pipeline([Agent("good", plan=manifest())], plans=True).run()
        self.assertEqual((self.goal()["state"], self.goal()["replans"]), ("BLOCKED", 0))


class Spreading(FleetCase):
    def reading(self, account, used):
        self.store.set_limits(account, {"plan": "pro", "windows": [{"name": "5h", "used": used, "resets_at": None}]},
                              source="test")

    def test_work_goes_first_to_the_account_with_the_most_quota_left(self):
        self.approve()
        self.reading("first", 85)
        self.reading("second", 10)
        first, second = Agent("first"), Agent("second")
        self.fleet_pipeline([first, second]).run()
        self.assertEqual(self.attempts(), [(1, "second", "RUNNING", "PUBLISHED")])
        self.assertEqual(self.store.read("attempts")[0]["detail"], "most quota left (first has used more of its limits)")

    def test_within_a_band_the_configured_order_decides(self):
        self.approve()
        self.reading("first", 30)
        self.reading("second", 5)
        self.fleet_pipeline([Agent("first"), Agent("second")]).run()
        self.assertEqual(self.attempts(), [(1, "first", "RUNNING", "PUBLISHED")])

    def test_the_bands(self):
        self.fleet_pipeline([Agent("a"), Agent("b"), Agent("c"), Agent("d")])
        for name, used in (("a", 95), ("b", 60), ("c", 0)):
            self.reading(name, used)
        self.assertEqual(self.fleet.by_room(["a", "b", "c", "d"]), ["c", "b", "d", "a"])   # no reading: the middle


if __name__ == "__main__":
    unittest.main()
