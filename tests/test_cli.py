"""The command line, driven as separate processes."""
import unittest

from cheats import CANARY, HIDDEN, REFERENCE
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
