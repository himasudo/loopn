"""The command line, driven as separate processes."""
import unittest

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


if __name__ == "__main__":
    unittest.main()
