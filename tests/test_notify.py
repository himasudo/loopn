"""Notices: which events become one, and where each goes."""
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest import mock

from loopn import Store, notify
from loopn.notify import Notifier, deliver, plain, settings

from test_server import manifest

POLICY = {"remote": "/nowhere/calc.git", "base": "main", "test_command": ["true"], "required_checks": ["ci"],
          "autonomy": {"level": "supervised"}}


class Settings(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(settings({}), {"desktop": True, "ntfy": None, "ntfy_token_env": None, "command": None,
                                        "events": list(notify.KINDS)})

    def test_only_https_topics_and_known_events_are_taken(self):
        chosen = settings({"notify": {"desktop": False, "ntfy": "http://ntfy.sh/x", "events": ["done", "gossip"],
                                      "command": ["notify-me"]}})
        self.assertEqual((chosen["desktop"], chosen["ntfy"], chosen["events"], chosen["command"]),
                         (False, None, ["done"], ["notify-me"]))

    def test_text_is_one_short_line_without_control_characters(self):
        self.assertEqual(plain("a\nb\tc\x1b[31m‮ d", 100), "a b c[31m d")
        self.assertEqual(plain("x" * 50, 10), "x" * 9 + "…")


class Delivery(unittest.TestCase):
    def senders(self):
        self.sent = []
        return {"desktop": lambda title, body: self.sent.append(("desktop", title, body)) or True,
                "ntfy": lambda url, title, body, kind, token: self.sent.append(("ntfy", url, kind, token)) or True,
                "command": lambda argv, title, body, kind: self.sent.append(("command", argv, kind)) or False}

    def test_each_channel_that_is_set_up_gets_the_notice(self):
        config = {"notify": {"ntfy": "https://ntfy.example/loopn-abc", "ntfy_token_env": "NTFY_TOKEN",
                             "command": ["my-pager"]}}
        with mock.patch.object(notify.shutil, "which", return_value="/usr/bin/notify-send"), \
                mock.patch.dict(os.environ, {"NTFY_TOKEN": "tk_secret"}):
            done = deliver(config, "blocked", "Goal blocked", "line one\nline two", senders=self.senders())
        self.assertEqual(done, {"desktop": True, "ntfy": True, "command": False})
        self.assertIn(("desktop", "Goal blocked", "line one line two"), self.sent)
        self.assertIn(("ntfy", "https://ntfy.example/loopn-abc", "blocked", "tk_secret"), self.sent)
        self.assertIn(("command", ["my-pager"], "blocked"), self.sent)

    def test_without_notify_send_the_desktop_is_skipped(self):
        with mock.patch.object(notify.shutil, "which", return_value=None):
            self.assertEqual(deliver({}, "done", "t", "b", senders=self.senders()), {})

    def test_ntfy_posts_the_notice_with_its_title_and_priority(self):
        seen = {}

        class Response:
            status = 200
            def __enter__(self):
                return self
            def __exit__(self, *exc):
                return False

        def opener(request, timeout):
            seen.update(url=request.full_url, data=request.data, headers=dict(request.header_items()),
                        method=request.get_method())
            return Response()

        self.assertTrue(notify.ntfy("https://ntfy.sh/topic", "Héllo", "body", "approval", token="tk", opener=opener))
        self.assertEqual((seen["url"], seen["data"], seen["method"]), ("https://ntfy.sh/topic", b"body", "POST"))
        self.assertEqual(seen["headers"]["Priority"], "high")
        self.assertEqual(seen["headers"]["Authorization"], "Bearer tk")
        self.assertEqual(seen["headers"]["Title"], "Héllo".encode("utf-8"))

        def broken(request, timeout):
            raise OSError("no network")
        self.assertFalse(notify.ntfy("https://ntfy.sh/topic", "t", "b", "done", opener=broken))

    def test_the_owners_command_gets_the_notice_as_arguments_and_environment(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "out.json"
            script = Path(temp) / "hook"
            script.write_text("#!%s\nimport json, os, sys\njson.dump({'argv': sys.argv[1:], 'kind': os.environ['LOOPN_KIND']}, "
                              "open(%r, 'w'))\n" % (sys.executable, str(out)))
            script.chmod(script.stat().st_mode | stat.S_IXUSR)
            self.assertTrue(notify.command([str(script), "--loud"], "Title", "Body", "login"))
            self.assertEqual(json.loads(out.read_text()), {"argv": ["--loud", "Title", "Body"], "kind": "login"})
        self.assertFalse(notify.command(["/nonexistent/hook"], "t", "b", "done"))


class Notices(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-notify-")
        self.now = [1000.0]
        self.store = Store(Path(self.temp.name) / "loopn.sqlite", clock=lambda: self.now[0])
        self.project = self.store.project("Calc", "acme/calc", POLICY)
        self.sent = []
        self.notifier = Notifier({}, accounts={"claude-plan": "claude", "claude-work": "claude"},
                                 clock=lambda: self.now[0], send=lambda *notice: self.sent.append(notice))

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_what_happened_before_the_first_look_is_not_news(self):
        self.store.add_goal(self.project, "old goal")
        self.assertEqual(self.notifier.once(self.store), [])
        self.assertEqual(self.sent, [])

    def test_goals_that_need_the_owner_or_ended(self):
        self.notifier.once(self.store)
        goal = self.store.add_goal(self.project, "add mul")
        self.store.plan_goal(goal, manifest())
        self.store.set_goal(goal, "NEEDS_OWNER", "autonomy level is supervised")
        other = self.store.add_goal(self.project, "add div")
        self.store.set_goal(other, "BLOCKED", "the planner gave up")
        sent = self.notifier.once(self.store)
        self.assertEqual(sent, [("approval", "A plan waits for your approval", "add mul"),
                                ("blocked", "Goal blocked", "add div: the planner gave up")])
        self.assertEqual(self.sent, sent)
        self.assertEqual(self.notifier.once(self.store), [])                     # each event once

    def test_a_used_up_limit_is_told_once_per_account_in_a_while(self):
        self.notifier.once(self.store)
        self.store.agent_down("claude-work", "quota_exhausted", 1000 + 3600, "limit")
        self.store.agent_down("claude-plan", "quota_exhausted", 1000 + 3600, "limit")    # same login: no second notice
        sent = self.notifier.once(self.store)
        self.assertEqual([(kind, title) for kind, title, _ in sent], [("limit", "claude limit used up")])
        self.assertIn("work goes to the other agents", sent[0][2])
        self.now[0] += notify.SAME + 1
        self.store.agent_down("claude-work", "auth_expired", self.now[0] + 60, "401")
        self.store.agent_down("claude-work", "quota_exhausted", self.now[0] + 60, "limit")
        self.assertEqual([kind for kind, _, _ in self.notifier.once(self.store)], ["login", "limit"])

    def test_events_the_owner_turned_off_are_not_sent(self):
        self.notifier.config = {"notify": {"events": ["done"]}}
        self.notifier.once(self.store)
        goal = self.store.add_goal(self.project, "x")
        self.store.set_goal(goal, "BLOCKED", "why")
        self.assertEqual(self.notifier.once(self.store), [])
        self.store.set_goal(goal, "DONE", "")
        self.notifier.once(self.store)
        self.assertEqual(self.sent, [("done", "Goal done", "x")])

    def test_a_notice_that_cannot_be_sent_stops_nothing(self):
        def broken(*notice):
            raise RuntimeError("no desktop")
        self.notifier.send = broken
        self.notifier.once(self.store)
        goal = self.store.add_goal(self.project, "x")
        self.store.set_goal(goal, "DONE", "")
        self.assertEqual(len(self.notifier.once(self.store)), 1)
        self.assertEqual(self.notifier.once(self.store), [])                     # and it moved past it


if __name__ == "__main__":
    unittest.main()
