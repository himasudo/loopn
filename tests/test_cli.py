"""The command line, driven as separate processes."""
import threading
import time
import unittest

from cheats import CANARY, HIDDEN, REFERENCE
from loopn import Store
from loopn.cli import _beat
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


if __name__ == "__main__":
    unittest.main()
