"""Shared fixture: a bare Git remote with a tiny project, a fake GitHub, a store and a pipeline."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from loopn import Store
from loopn.adapters import MockAdapter
from loopn.fakegithub import FakeGitHub
from loopn.github import GitHub
from loopn.gitio import Repo
from loopn.pipeline import Pipeline
from loopn.planner import MockPlanner
from loopn.tester import MockTester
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

# What claude 2.1.326 printed in stream-json mode with no login, shortened (same lines and values, without the long
# lists of tools, skills and usage counters). `subtype` is "success" although `is_error` is true.
CLAUDE_NOT_LOGGED_IN = "\n".join(json.dumps(item, ensure_ascii=False) for item in [
    {"type": "system", "subtype": "init", "cwd": "/tmp/cc-home", "session_id": "c621fdc9", "tools": ["Bash", "Edit", "Read"],
     "mcp_servers": [], "model": "claude-opus-5-5", "permissionMode": "default", "apiKeySource": "none",
     "claude_code_version": "2.1.326", "output_style": "default"},
    {"type": "assistant", "message": {"id": "4e2cbec3", "model": "<synthetic>", "role": "assistant", "type": "message",
                                      "stop_reason": "stop_sequence", "usage": {"input_tokens": 0, "output_tokens": 0},
                                      "content": [{"type": "text", "text": "Not logged in \u00b7 Please run /login"}]},
     "parent_tool_use_id": None, "session_id": "c621fdc9", "error": "authentication_failed", "is_api_error_message": True},
    {"type": "result", "subtype": "success", "is_error": True, "api_error_status": None, "duration_ms": 130,
     "duration_api_ms": 0, "num_turns": 1, "result": "Not logged in \u00b7 Please run /login", "stop_reason": "stop_sequence",
     "terminal_reason": "api_error", "session_id": "c621fdc9", "total_cost_usd": 0,
     "usage": {"input_tokens": 0, "output_tokens": 0}, "permission_denials": []}])
BROKEN = "def add(a, b):\n    return a - b\n"
TEST_COMMAND = ["python3", "-m", "unittest", "discover", "-s", "tests", "-q"]


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE).stdout.decode().strip()


PYTHON_PROJECT = {"src/calc.py": CALC, "tests/test_calc.py": TEST, ".github/workflows/ci.yml": "name: ci\n"}


def make_remote(root, files=None):
    """Create remote.git with one commit on main: the Python calculator, or the given files (path -> text)."""
    seed, remote = Path(root) / "seed", Path(root) / "remote.git"
    for rel, text in (PYTHON_PROJECT if files is None else files).items():
        (seed / rel).parent.mkdir(parents=True, exist_ok=True)
        (seed / rel).write_text(text)
    git(seed, "init", "-q", "-b", "main")
    git(seed, "add", "-A")
    git(seed, "-c", "user.name=Seed", "-c", "user.email=seed@example.invalid", "commit", "-q", "-m", "seed")
    git(root, "clone", "-q", "--bare", str(seed), str(remote))
    return remote


def push_from_outside(root, remote, path, text, message="change from outside"):
    """Someone else commits one file to the remote's main branch. Returns the new commit."""
    work = Path(root) / ("outside-%d" % len(list(Path(root).glob("outside-*"))))
    git(root, "clone", "-q", str(remote), str(work))
    (work / path).parent.mkdir(parents=True, exist_ok=True)
    (work / path).write_text(text)
    git(work, "add", "-A")
    git(work, "-c", "user.name=Someone", "-c", "user.email=someone@example.invalid", "commit", "-q", "-m", message)
    git(work, "push", "-q", "origin", "HEAD:main")
    return git(work, "rev-parse", "HEAD")


def manifest(tasks=None, max_attempts=1, paths=("src/**",)):
    tasks = tasks or [("mul", [])]
    return {"scope": {"paths": list(paths)},
            "limits": {"max_attempts": max_attempts, "runtime_seconds": 60},
            "tasks": [{"id": name, "kind": "code", "depends_on": deps, "acceptance": "implement " + name}
                      for name, deps in tasks]}


class PipelineCase(unittest.TestCase):
    required_checks = ["ci"]
    autonomy = {"level": "supervised"}   # the owner approves and merges, unless a test class says otherwise
    plans = {}
    hidden = None            # {task id: tester output, or a list of them} turns acceptance tests on
    concurrent = False       # True gives the store a connection per thread, as `parallel` above 1 needs
    review = None            # {"reviewers": [...]} turns on acting on what those people write on a pull request
    ci_timeout_minutes = None    # a number sets how long a pull request may wait for its checks (default 120)
    project_files = None     # the project under test as path -> text; the Python calculator when None
    test_command = TEST_COMMAND

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-e2e-")
        self.root = Path(self.temp.name)
        self.remote = make_remote(self.root, self.project_files)
        self.fake = FakeGitHub(self.remote)
        self.now = [1000.0]
        self.home = self.root / "home"
        self.store = Store(self.home / "loopn.sqlite", clock=lambda: self.now[0], concurrent=self.concurrent)
        self.policy = {"remote": str(self.remote), "base": "main", "test_command": self.test_command,
                       "protected": [".github/**", "tests/**"], "required_checks": self.required_checks,
                       "autonomy": self.autonomy,
                       "acceptance": {"hidden_tests": True} if self.hidden is not None else {}}
        if self.review:
            self.policy["review"] = self.review
        if self.ci_timeout_minutes is not None:
            self.policy["ci_timeout_minutes"] = self.ci_timeout_minutes
        self.project = self.store.project("Calc", "acme/calc", self.policy)
        self.revision = 0

    def tearDown(self):
        self.store.close()
        self.fake.close()
        self.temp.cleanup()

    def approve(self, tasks=None, max_attempts=1, paths=("src/**",)):
        self.revision += 1
        phase = self.store.phase(self.project, self.revision, manifest(tasks, max_attempts, paths))
        self.store.decide(self.store.request_approval(phase, "owner"), "owner", grant=True)

    def pipeline(self, script, owner="controller-a", parallel=1, adapter=None, runner=None):
        self.adapter = adapter or MockAdapter(script)
        self.planner = MockPlanner(self.plans)
        self.tester = MockTester(self.hidden) if self.hidden is not None else None
        return Pipeline(self.store, self.home, adapters={"mock": self.adapter}, planner=self.planner,
                        tester=self.tester, parallel=parallel,
                        github=GitHub(self.fake.url), runner=runner or PlainRunner(), owner=owner, poll=0)

    def push_file(self, path, text, message="change from outside"):
        """Someone else commits one file to the remote's main branch. Returns the new commit."""
        return push_from_outside(self.root, self.remote, path, text, message)

    def run_with_ci(self, pipeline, conclusion="success", rounds=20):
        """Run until idle, playing only CI: every open pull request head gets the given check result."""
        for _ in range(rounds):
            state = pipeline.run()
            if state == "idle":
                return state
            for pull in self.fake.pulls.values():
                if pull["state"] == "open" and pull["head_sha"] not in self.fake.checks:
                    self.fake.set_check(pull["head_sha"], "ci", conclusion)
        return state

    def goal(self, text=None):
        return next(g for g in self.store.read("goals") if text is None or g["text"] == text)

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


REPO_ROOT = Path(__file__).resolve().parent.parent


class CliCase(unittest.TestCase):
    """Drives the command line as separate processes against a fake GitHub in this process."""
    script = {"mul": [{"files": {"src/calc.py": MUL}}]}
    level = "supervised"
    hidden = None            # {task id: {"tests", "canary", "behaviors"}} turns acceptance tests on
    goal_text = "add multiplication to the calculator"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-cli-")
        self.root = Path(self.temp.name)
        self.remote = make_remote(self.root)
        self.fake = FakeGitHub(self.remote)
        self.home = self.root / ".loopn"
        self.config = self.root / "loopn.toml"
        self.config.write_text("\n".join([
            'poll_seconds = 0',
            '[project]', 'name = "Calc"', 'repository = "acme/calc"',
            '[policy]', 'remote = "%s"' % self.remote, 'base = "main"',
            'test_command = %s' % json.dumps(TEST_COMMAND),
            'protected = [".github/**", "tests/**"]', 'required_checks = ["ci"]',
            '[policy.autonomy]', 'level = "%s"' % self.level,
            '[github]', 'api_url = "%s"' % self.fake.url,
            '[adapter]', 'kind = "mock"', 'script = "mock.json"',
            '[planner]', 'kind = "mock"', 'plans = "plans.json"',
            *(['[policy.acceptance]', 'hidden_tests = true', '[tester]', 'kind = "mock"', 'tests = "hidden.json"']
              if self.hidden else []), '']))
        (self.root / "hidden.json").write_text(json.dumps(self.hidden or {}))
        (self.root / "plans.json").write_text(json.dumps({self.goal_text: manifest()}))
        (self.root / "mock.json").write_text(json.dumps(self.script))
        (self.root / "manifest.json").write_text(json.dumps(manifest()))

    def tearDown(self):
        self.fake.close()
        self.temp.cleanup()

    def loopn(self, *args, crash_at=None, env=None):
        env = {**os.environ, "PYTHONPATH": str(REPO_ROOT), **(env or {})}
        env.pop("LOOPN_CRASH_AT", None)
        if crash_at:
            env["LOOPN_CRASH_AT"] = crash_at
        return subprocess.run([sys.executable, "-m", "loopn.cli", "--config", str(self.config), *args],
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def approve(self):
        self.assertEqual(self.loopn("project", "add").returncode, 0)
        proposed = self.loopn("propose", str(self.root / "manifest.json")).stdout.split()
        self.phase, self.digest = proposed[1], proposed[-1]
        self.assertEqual(self.loopn("approve", self.phase, self.digest).stdout.strip(), "GRANTED")

    def push_file(self, path, text, message="change from outside"):
        """Someone else commits one file to the remote's main branch. Returns the new commit."""
        return push_from_outside(self.root, self.remote, path, text, message)

    def assert_checked_where_it_landed(self, merged, tests):
        """The merge commit holds a tree that passed on the commit it was merged onto, with the accepted tests added.

        What is published is the tree that passed with the tests added to it, so that is what has to be on the branch,
        whatever moved the branch in between.
        """
        parent, tree = git(self.root, "--git-dir", str(self.remote), "rev-parse", merged + "^", merged + "^{tree}").split()
        [mirror] = (self.home / "repos").iterdir()
        repo = Repo(mirror)
        passed = [found for (found,) in self.query("SELECT tree_sha FROM verdicts WHERE base_sha='%s' AND passed=1" % parent)]
        self.assertIn(tree, [repo.with_files(found, tests) for found in passed],
                      "what was merged onto %s is not a tree that passed there" % parent[:12])

    def branches(self):
        return git(self.root, "--git-dir", str(self.remote), "for-each-ref", "--format=%(refname:short)",
                   "refs/heads").split()

    def query(self, sql):
        db = sqlite3.connect(self.home / "loopn.sqlite")
        try:
            return db.execute(sql).fetchall()
        finally:
            db.close()

    def expire_lease(self):
        """Stand in for the lease running out after a controller died."""
        db = sqlite3.connect(self.home / "loopn.sqlite")
        db.execute("UPDATE attempts SET lease_until=0 WHERE state='RUNNING'")
        db.commit()
        db.close()
