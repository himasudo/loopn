"""Shared fixture: a bare Git remote with a tiny project, a fake GitHub, a store and a pipeline."""
from pathlib import Path
import subprocess
import tempfile
import unittest

from loopn import Store
from loopn.adapters import MockAdapter
from loopn.fakegithub import FakeGitHub
from loopn.github import GitHub
from loopn.pipeline import Pipeline
from loopn.sandbox import PlainRunner

CALC = "def add(a, b):\n    return a + b\n"
TEST = """import sys
import unittest
sys.path.insert(0, "src")
import calc


class CalcTests(unittest.TestCase):
    def test_add(self):
        self.assertEqual(calc.add(2, 3), 5)

    def test_mul_when_present(self):
        if hasattr(calc, "mul"):
            self.assertEqual(calc.mul(2, 3), 6)
"""
MUL = CALC + "\n\ndef mul(a, b):\n    return a * b\n"
BROKEN = "def add(a, b):\n    return a - b\n"
TEST_COMMAND = ["python3", "-m", "unittest", "discover", "-s", "tests", "-q"]


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE).stdout.decode().strip()


def make_remote(root):
    """Create remote.git with one commit on main. Returns its path."""
    seed, remote = Path(root) / "seed", Path(root) / "remote.git"
    (seed / "src").mkdir(parents=True)
    (seed / "tests").mkdir()
    (seed / ".github" / "workflows").mkdir(parents=True)
    (seed / "src" / "calc.py").write_text(CALC)
    (seed / "tests" / "test_calc.py").write_text(TEST)
    (seed / ".github" / "workflows" / "ci.yml").write_text("name: ci\n")
    git(seed, "init", "-q", "-b", "main")
    git(seed, "add", "-A")
    git(seed, "-c", "user.name=Seed", "-c", "user.email=seed@example.invalid", "commit", "-q", "-m", "seed")
    git(root, "clone", "-q", "--bare", str(seed), str(remote))
    return remote


def manifest(tasks=None, max_attempts=1):
    tasks = tasks or [("mul", [])]
    return {"scope": {"paths": ["src/**"]},
            "limits": {"max_attempts": max_attempts, "runtime_seconds": 60},
            "tasks": [{"id": name, "kind": "code", "depends_on": deps, "acceptance": "implement " + name}
                      for name, deps in tasks]}


class PipelineCase(unittest.TestCase):
    required_checks = ["ci"]

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-e2e-")
        self.root = Path(self.temp.name)
        self.remote = make_remote(self.root)
        self.fake = FakeGitHub(self.remote)
        self.now = [1000.0]
        self.home = self.root / "home"
        self.store = Store(self.home / "loopn.sqlite", clock=lambda: self.now[0])
        self.policy = {"remote": str(self.remote), "base": "main", "test_command": TEST_COMMAND,
                       "protected": [".github/**", "tests/**"], "required_checks": self.required_checks}
        self.project = self.store.project("Calc", "acme/calc", self.policy)
        self.revision = 0

    def tearDown(self):
        self.store.close()
        self.fake.close()
        self.temp.cleanup()

    def approve(self, tasks=None, max_attempts=1):
        self.revision += 1
        phase = self.store.phase(self.project, self.revision, manifest(tasks, max_attempts))
        self.store.decide(self.store.request_approval(phase, "owner"), "owner", grant=True)

    def pipeline(self, script, owner="controller-a"):
        self.adapter = MockAdapter(script)
        return Pipeline(self.store, self.home, adapters={"mock": self.adapter},
                        github=GitHub(self.fake.url), runner=PlainRunner(), owner=owner, poll=0)

    def task(self, local_id="mul"):
        return next(t for t in self.store.read("tasks") if t["local_id"] == local_id)

    def attempt(self, local_id="mul"):
        task_id = self.task(local_id)["id"]
        return [a for a in self.store.read("attempts") if a["task_id"] == task_id][-1]

    def remote_branches(self):
        return sorted(line.split("refs/heads/")[1] for line in
                      git(self.root, "--git-dir", str(self.remote), "for-each-ref", "refs/heads").splitlines())

    def remote_git(self, *args):
        return git(self.root, "--git-dir", str(self.remote), *args)
