"""The command line, driven as separate processes, including a real SIGKILL in the middle of publishing."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest

from loopn.fakegithub import FakeGitHub

from support import MUL, TEST_COMMAND, git, make_remote, manifest

REPO_ROOT = Path(__file__).resolve().parent.parent


class CommandLine(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-cli-")
        self.root = Path(self.temp.name)
        self.remote = make_remote(self.root)
        self.fake = FakeGitHub(self.remote)
        self.config = self.root / "loopn.toml"
        self.config.write_text("\n".join([
            'poll_seconds = 0',
            '[project]', 'name = "Calc"', 'repository = "acme/calc"',
            '[policy]', 'remote = "%s"' % self.remote, 'base = "main"',
            'test_command = %s' % json.dumps(TEST_COMMAND),
            'protected = [".github/**", "tests/**"]', 'required_checks = ["ci"]',
            '[github]', 'api_url = "%s"' % self.fake.url,
            '[adapter]', 'kind = "mock"', 'script = "mock.json"', '']))
        (self.root / "mock.json").write_text(json.dumps({"mul": [{"files": {"src/calc.py": MUL}}]}))
        (self.root / "manifest.json").write_text(json.dumps(manifest()))

    def tearDown(self):
        self.fake.close()
        self.temp.cleanup()

    def loopn(self, *args, crash_at=None):
        env = {**os.environ, "PYTHONPATH": str(REPO_ROOT)}
        env.pop("LOOPN_CRASH_AT", None)
        if crash_at:
            env["LOOPN_CRASH_AT"] = crash_at
        return subprocess.run([sys.executable, "-m", "loopn.cli", "--config", str(self.config), *args],
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def approve(self):
        self.assertEqual(self.loopn("project", "add").returncode, 0)
        proposed = self.loopn("propose", str(self.root / "manifest.json")).stdout.split()
        phase, digest = proposed[1], proposed[-1]
        wrong = self.loopn("approve", phase, "0" * 64)
        self.assertNotEqual(wrong.returncode, 0)
        self.assertEqual(self.loopn("approve", phase, digest).stdout.strip(), "GRANTED")

    def branches(self):
        return git(self.root, "--git-dir", str(self.remote), "for-each-ref", "--format=%(refname:short)",
                   "refs/heads").split()

    def test_full_run_from_the_command_line(self):
        self.approve()
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "waiting")
        status = self.loopn("status").stdout
        self.assertIn("PUBLISHED", status)
        sha = self.fake.pulls[1]["head_sha"]
        self.fake.set_check(sha, "ci", "success")
        self.loopn("run", "--once")
        self.fake.merge(1)
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "idle")
        self.assertIn("COMPLETED", self.loopn("status").stdout)

    def test_sigkill_between_push_and_pull_request_leaves_one_of_each(self):
        self.approve()
        killed = self.loopn("run", "--once", crash_at="publish.after_push")
        self.assertEqual(killed.returncode, -signal.SIGKILL)
        self.assertEqual(len(self.branches()), 2)        # branch was pushed
        self.assertEqual(len(self.fake.pulls), 0)        # pull request was not created yet
        # The dead controller's lease has to run out before anyone may take over.
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "idle")
        self.expire_lease()
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "waiting")
        self.assertEqual(len(self.branches()), 2)
        self.assertEqual(self.fake.created(), 1)
        self.assertEqual(self.fake.pulls[1]["head_sha"],
                         git(self.root, "--git-dir", str(self.remote), "rev-parse", self.fake.pulls[1]["branch"]))

    def expire_lease(self):
        import sqlite3
        db = sqlite3.connect(self.root / ".loopn" / "loopn.sqlite")
        db.execute("UPDATE attempts SET lease_until=0 WHERE state='RUNNING'")
        db.commit()
        db.close()


if __name__ == "__main__":
    unittest.main()
