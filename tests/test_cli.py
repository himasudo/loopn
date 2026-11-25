"""The command line, driven as separate processes."""
import argparse
import contextlib
import io
import sqlite3
import tempfile
import threading
import time
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

from cheats import CANARY, HIDDEN, REFERENCE
from loopn import Store
from loopn.cli import _beat, _line, _plain, _run, _say, cmd_agents
from loopn.store import BusyController
from support import CliCase


class CommandLine(CliCase):
    def test_full_run_from_the_command_line(self):
        self.approve()
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "waiting")
        self.assertIn("PUBLISHED", self.loopn("status").stdout)
        self.fake.set_check(self.fake.pulls[1]["head_sha"], "ci", "success")
        self.loopn("run", "--once")
        self.fake.merge(1)
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "idle")
        self.assertIn("COMPLETED", self.loopn("status").stdout)

    def test_an_attempt_held_by_a_lease_is_waiting_not_idle(self):
        """Another run's attempt, its lease not yet out: this run cannot take it, but the work is not done."""
        self.approve()
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "waiting")
        with sqlite3.connect(self.home / "loopn.sqlite") as db:
            db.execute("UPDATE attempts SET stage='VERIFIED',lease_until=?", (time.time() + 3600,))
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "waiting")

    def test_approval_needs_the_exact_manifest_hash(self):
        self.assertEqual(self.loopn("project", "add").returncode, 0)
        phase = self.loopn("propose", str(self.root / "manifest.json")).stdout.split()[1]
        wrong = self.loopn("approve", phase, "0" * 64)
        self.assertNotEqual(wrong.returncode, 0)
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "idle")
        self.assertEqual(self.branches(), ["main"])

    def test_cancel_from_the_command_line(self):
        self.approve()
        self.loopn("run", "--once")
        self.assertEqual(self.loopn("cancel", "mul").stdout.strip(), "STOPPING")
        self.loopn("run", "--once")
        self.assertIn("CANCELLED", self.loopn("status").stdout)

    def test_a_github_address_that_would_send_the_token_in_the_clear_is_refused(self):
        self.approve()
        self.config.write_text(self.config.read_text().replace(self.fake.url, "http://github.example.com/api/v3", 1))
        result = self.loopn("run", "--once")
        self.assertEqual(result.returncode, 1)
        self.assertIn("github.api_url", result.stderr)
        self.assertEqual(self.branches(), ["main"])


class MeetingARateLimit(CliCase):
    """`loopn run` is not stopped by GitHub's rate limit: it waits, says so, and goes on."""

    def test_a_run_that_meets_the_limit_waits_and_then_goes_on_instead_of_failing(self):
        self.approve()
        self.fake.limits = lambda method, path: (429, {"Retry-After": "3600"}, "slow down") if method == "POST" else None
        result = self.loopn("run", "--once")
        self.assertEqual((result.returncode, result.stdout.strip(), result.stderr), (0, "waiting", ""))
        self.assertRegex(self.loopn("status").stdout,
                         r"RUNNING\s+VERIFIED\s+waiting: GitHub rate limit, retrying at \d\d:\d\d UTC")
        self.assertEqual((self.fake.created(), len(self.fake.limited)), (0, 1))
        again = self.loopn("run", "--once")                                   # GitHub's hour has not passed
        self.assertEqual((again.returncode, again.stdout.strip()), (0, "waiting"))
        self.assertEqual(len(self.fake.limited), 1)                            # so nothing was sent
        self.fake.limits = None
        self.expire_lease()                                                    # the hour passes
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "waiting")      # now for CI
        status = self.loopn("status").stdout
        self.assertIn("PUBLISHED", status)
        self.assertNotIn("rate limit", status)
        self.assertEqual(self.fake.created(), 1)


class WhileAControllerRuns(CliCase):
    """Only `run` is the controller. Everything else can be used while it works."""

    def test_status_goals_and_cancel_work_while_the_controller_holds_the_store(self):
        self.approve()
        self.loopn("run", "--once")
        with Store(self.home / "loopn.sqlite") as controller:             # what `loopn run` holds for its whole life
            self.assertIn("PUBLISHED", self.loopn("status").stdout)
            added = self.loopn("goal", "add", "something else")
            self.assertEqual((added.returncode, len(added.stdout.strip())), (0, 32))
            self.assertEqual(self.loopn("cancel", "mul").stdout.strip(), "STOPPING")
            second = self.loopn("run", "--once")                          # a second controller is still refused
            self.assertEqual(second.returncode, 1)
            self.assertIn("controller already running", second.stderr)
            self.assertEqual(sorted(g["text"] for g in controller.read("goals") if g["state"] == "QUEUED"), ["something else"])
        with self.assertRaises(BusyController):
            with Store(self.home / "loopn.sqlite"), Store(self.home / "loopn.sqlite"):
                pass

    def test_a_controller_says_it_is_running_and_says_when_it_stops(self):
        with Store(self.home / "loopn.sqlite", exclusive=False) as watcher:
            self.assertIsNone(watcher.controller())
            stop = threading.Event()
            thread = threading.Thread(target=_beat, args=(watcher.path, "controller-test", stop), daemon=True)
            thread.start()
            deadline = time.time() + 20
            while watcher.controller() is None and time.time() < deadline:
                time.sleep(0.05)
            seen = watcher.controller()
            self.assertEqual(seen["owner"], "controller-test")
            self.assertLess(abs(seen["at"] - time.time()), 20)
            stop.set()
            thread.join(10)
            self.assertIsNone(watcher.controller())

    def test_a_controller_that_finishes_leaves_no_claim_to_be_running(self):
        self.approve()
        self.loopn("run", "--once")
        with Store(self.home / "loopn.sqlite", exclusive=False) as watcher:
            self.assertIsNone(watcher.controller())

    def test_a_beat_that_cannot_be_written_never_stops_the_caller(self):
        stop = threading.Event()
        thread = threading.Thread(target=_beat, args=(self.root / "no" / "such" / "place" / "x.sqlite" / "nested", "c", stop))
        (self.root / "no").write_text("a file, so the store cannot be created below it")
        thread.start()
        thread.join(10)
        self.assertFalse(thread.is_alive())


class CommandLineWithAcceptanceTests(CliCase):
    hidden = {"mul": {"tests": HIDDEN, "canary": CANARY, "behaviors": ["multiplies two integers"],
                      "reference": REFERENCE}}

    def test_status_and_tests_show_what_was_written_and_what_happened(self):
        self.approve()
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "waiting")
        status = self.loopn("status").stdout
        self.assertIn("acceptance tests: 1 file, written before the first attempt", status)
        self.assertIn("attempt 1  RUNNING", status)
        shown = self.loopn("tests", "mul").stdout
        for text in ("multiplies two integers", "--- tests/test_acceptance_mul.py", "calc.mul(4, 5), 20",
                     "canary of tests/test_acceptance_mul.py", "calc.mul(4, 5), 21"):
            self.assertIn(text, shown)
        self.assertNotEqual(self.loopn("tests", "nothing").returncode, 0)


# What an agent writes, or a test prints, can hold anything: here, in order, an escape sequence that clears the screen,
# one that sets the window title, a bell, an eight-bit control sequence, a right-to-left override, a zero-width space
# and a null byte.
ESCAPES = "\x1b[2J\x1b]0;owned\x07\x9b31m\u202eevil\u200b\x00done"
LEFT = "[2J]0;owned31mevildone"          # what remains of it: the characters themselves, which do nothing


def acting(text):
    """The characters of `text` that a terminal could act on: control and format characters, but not tabs or line breaks."""
    return [char for char in text if char not in "\t\n" and unicodedata.category(char) in ("Cc", "Cf")]


class PlainText(unittest.TestCase):
    def test_what_a_terminal_would_act_on_is_dropped_and_the_rest_stays(self):
        self.assertEqual(_plain(ESCAPES), LEFT)
        self.assertEqual(_plain("tab\there\nnext line"), "tab\there\nnext line")
        self.assertEqual(_plain("na\u00efve \u65e5\u672c\u8a9e \u2713 \U0001f642"), "na\u00efve \u65e5\u672c\u8a9e \u2713 \U0001f642")

    def test_white_space_that_is_not_a_space_a_tab_or_a_line_break_becomes_a_space(self):
        self.assertEqual(_plain("a\rb\x0bc\x0cd\x85e\u2028f\u00a0g"), "a b c d e f g")

    def test_every_code_point_is_kept_or_dropped_by_its_kind(self):
        everything = "".join(chr(code) for code in range(0x110000) if not 0xD800 <= code <= 0xDFFF)
        shown = _plain(everything)
        self.assertEqual(acting(shown), [])
        self.assertEqual({char for char in shown if char.isspace()}, {" ", "\t", "\n"})
        readable = {char for char in everything if unicodedata.category(char)[0] in "LNPSM"}
        self.assertLessEqual(readable, set(shown))                 # nothing a person reads is lost
        self.assertEqual(_plain(shown), shown)

    def test_a_line_is_plain_on_one_line_and_cut_to_its_limit(self):
        self.assertEqual(_line("a  b\n\n c\t" + ESCAPES, 100), "a b c " + LEFT)
        self.assertEqual(_line("x" * 300, 200), "x" * 197 + "...")
        self.assertEqual((_line("ab", 2), _line("abcdef", 5), _line(None, 5), _line("", 5)), ("ab", "ab...", "", ""))

    def test_a_line_of_an_eval_run_is_plain(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            _say("claude   mul   failed   1 attempt   3s  " + ESCAPES)
        self.assertEqual(out.getvalue(), "claude   mul   failed   1 attempt   3s  " + LEFT + "\n")


class ARetriedError(unittest.TestCase):
    def test_the_error_is_shown_plain_and_cut_to_one_short_line(self):
        class Flaky:
            poll, failure, calls = 0, None, 0

            def tick(self):
                self.calls += 1
                if self.calls == 1:
                    raise RuntimeError("GitHub said:\n" + ESCAPES + " " + "x" * 500)
                return "idle"

            def working(self):
                return False

        out = io.StringIO()
        with tempfile.TemporaryDirectory() as temp, Store(Path(temp) / "loopn.sqlite") as store, \
                mock.patch("loopn.cli.time.sleep"), contextlib.redirect_stdout(out):
            _run(store, Flaky(), argparse.Namespace(once=False, follow=False))
        first, *rest = out.getvalue().splitlines()
        self.assertEqual(acting(out.getvalue()), [])
        self.assertTrue(first.startswith("retrying after error (1): GitHub said: " + LEFT + " xxx"), first)
        self.assertEqual(len(first), len("retrying after error (1): ") + 200)
        self.assertEqual(rest, ["idle"])


class WhatAnAgentSaysAboutItself(unittest.TestCase):
    def test_the_probe_of_an_agent_is_shown_plain_on_one_line(self):
        class Agent:
            def probe(self):
                return True, "claude 9.9\n" + ESCAPES

        out = io.StringIO()
        with tempfile.TemporaryDirectory() as temp, Store(Path(temp) / "loopn.sqlite") as store, \
                mock.patch("loopn.cli.build_runner"), mock.patch("loopn.cli.build_fleet"), \
                mock.patch("loopn.cli.build_adapters", return_value={"claude": Agent()}), contextlib.redirect_stdout(out):
            cmd_agents(store, {}, None)
        self.assertEqual(out.getvalue(), "claude     starts in the sandbox: claude 9.9 " + LEFT + "\n")


class TerminalText(CliCase):
    """`loopn status` prints reasons and details. They hold what an agent wrote or a test printed, so none of it may act."""

    def write(self, sql, *values):
        db = sqlite3.connect(self.home / "loopn.sqlite")
        try:
            db.execute(sql, values)
            db.commit()
        finally:
            db.close()

    def started(self):
        self.approve()
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "waiting")      # the task has an attempt, published
        self.assertEqual(self.loopn("goal", "add", "a goal that nothing runs").returncode, 0)

    def test_a_reason_and_a_detail_are_shown_without_control_characters(self):
        self.started()
        self.write("UPDATE goals SET reason=?", "blocked: " + ESCAPES)
        self.write("UPDATE tasks SET reason=?", "tests failed: " + ESCAPES)
        self.write("UPDATE attempts SET detail=?", "waiting: " + ESCAPES)
        shown = self.loopn("status").stdout
        self.assertEqual(acting(shown), [], repr(shown))
        for text in ("  [blocked: " + LEFT + "]", "tests failed: " + LEFT, "waiting: " + LEFT):
            self.assertIn(text, shown)

    def test_a_goal_reason_is_on_one_line_and_cut_as_a_task_reason_is(self):
        self.started()
        self.write("UPDATE goals SET reason=?", "task mul: first line\nsecond line " + "x" * 500)
        row = next(line for line in self.loopn("status").stdout.splitlines() if line.startswith("goal "))
        self.assertTrue(row.endswith("...]"), row)
        self.assertEqual(len(row.split("  [", 1)[1]), 200 + 1, row)                # the 200 characters and the bracket
        self.assertIn("task mul: first line second line xxx", row)


NOTE = "\n# \x1b[2Jthe screen\x07 \u202eis rewritten\n"     # a comment at the end of each test file


class AcceptanceTestsWithEscapes(CliCase):
    hidden = {"mul": {"tests": {path: text + NOTE for path, text in HIDDEN.items()},
                      "canary": {path: text + NOTE for path, text in CANARY.items()},
                      "behaviors": ["multiplies\x1b[2J two integers"], "reference": REFERENCE}}

    def test_the_tests_are_shown_without_control_characters(self):
        self.approve()
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "waiting")
        shown = self.loopn("tests", "mul").stdout
        self.assertEqual(acting(shown), [], repr(shown))
        self.assertIn("  - multiplies[2J two integers", shown)
        self.assertEqual(shown.count("# [2Jthe screen is rewritten"), 2, shown)       # in the tests and in the canary
        self.assertIn("calc.mul(4, 5), 20", shown)                                     # the rest is as it was


if __name__ == "__main__":
    unittest.main()
