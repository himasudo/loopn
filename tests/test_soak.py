"""Random kills: SIGKILL the real controller at arbitrary instants and check what is left behind.

The crash matrix (test_crash_matrix.py) kills the controller at each named point. This test kills it
after a random delay, so it dies wherever it happens to be: starting up, inside a SQLite
transaction, between two Git commands, waiting for the test command, with another task halfway
through its own steps. The processes it started (git, the test command) are left running, as they
are after an out-of-memory kill. A new controller starts after every kill, as a supervisor would
start one. Whatever the kills were, a goal of three tasks, two of them at once, must end DONE with
one branch, one pull request and one merge per task, and nothing left on disk.

The timing is real, so two runs do not die at the same places. LOOPN_SOAK_TRIALS (default 2) sets
how many goals are run, LOOPN_SOAK_SEED (default 1) the seed of the delays. A failure prints the
kill log: when each kill came, and which stage each running attempt was in.
"""
import collections
import json
import math
import os
import random
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from support import CliCase, REPO_ROOT, git, manifest

TASKS = [("alpha", []), ("bravo", []), ("charlie", ["alpha"])]    # alpha and bravo run together, charlie after alpha
FACTOR = {"alpha": 3, "bravo": 5, "charlie": 7}
TRIALS = int(os.environ.get("LOOPN_SOAK_TRIALS", "2"))
SEED = int(os.environ.get("LOOPN_SOAK_SEED", "1"))
KILLS = 10                    # kills per goal; after that the controller is left alone to finish
SHORTEST, LONGEST = 0.03, 1.5  # seconds before a kill, drawn evenly on a log scale
ROUND_LIMIT = 120             # seconds one controller may take when it is not killed


def source(name):
    return "def %s(x):\n    return x * %d\n" % (name, FACTOR[name])


def acceptance(name, expected):
    return ('import sys\nimport unittest\nsys.path.insert(0, "src")\nimport %s\n\n\n'
            "class Acceptance(unittest.TestCase):\n    def test_%s(self):\n"
            "        self.assertEqual(%s.%s(6), %d)\n" % (name, name, name, name, expected))


def hidden(name):
    path = "tests/test_acceptance_%s.py" % name
    return {"tests": {path: acceptance(name, 6 * FACTOR[name])}, "canary": {path: acceptance(name, 6 * FACTOR[name] + 1)},
            "behaviors": ["%s multiplies by %d" % (name, FACTOR[name])],
            "reference": [{"path": "src/%s.py" % name, "old": "", "new": source(name)}]}


class RandomKills(CliCase):
    level = "autonomous"
    script = {name: [{"files": {"src/%s.py" % name: source(name)}}] for name, _ in TASKS}
    hidden = {name: hidden(name) for name, _ in TASKS}

    landed = collections.Counter()      # the stage of every running attempt at every kill, over all goals

    def setUp(self):
        super().setUp()
        (self.root / "plans.json").write_text(json.dumps({self.goal_text: manifest(TASKS)}))

    def spawn(self):
        env = {**os.environ, "PYTHONPATH": str(REPO_ROOT)}
        env.pop("LOOPN_CRASH_AT", None)
        out = tempfile.TemporaryFile("w+")
        command = [sys.executable, "-m", "loopn.cli", "--config", str(self.config), "run", "--once", "--parallel", "2"]
        return subprocess.Popen(command, env=env, stdout=out, stderr=out), out

    def where(self):
        """What each running attempt was doing, and the last thing recorded. Counts the stages in `landed`."""
        stages = [row[0] for row in self.query("SELECT stage FROM attempts WHERE state='RUNNING' ORDER BY started")]
        self.landed.update(stages or ["no attempt running"])
        last = self.query("SELECT entity, action FROM events ORDER BY seq DESC LIMIT 1")
        return "running %s, last event %s" % (stages or "none", "%s %s" % last[0] if last else "-")

    def pass_ci(self):
        """The only outside event: CI goes green on every pushed commit. Nobody approves or merges by hand."""
        for pull in list(self.fake.pulls.values()):
            if pull["state"] == "open" and pull["head_sha"] not in self.fake.checks:
                self.fake.set_check(pull["head_sha"], "ci", "success")

    def play(self, rng, log):
        """Run the goal to the end, killing the controller at random instants. Returns the number of kills."""
        kills = 0
        for number in range(150):
            if self.query("SELECT state FROM goals")[0][0] == "DONE":
                return kills
            delay = math.exp(rng.uniform(math.log(SHORTEST), math.log(LONGEST))) if kills < KILLS else ROUND_LIMIT
            started = time.monotonic()
            process, out = self.spawn()
            try:
                process.wait(timeout=delay)
            except subprocess.TimeoutExpired:
                process.send_signal(signal.SIGKILL)
                process.wait()
                out.close()
                if delay == ROUND_LIMIT:
                    self.fail("the controller was still running after %d seconds" % ROUND_LIMIT)
                kills += 1
                log.append("%d: killed after %.2fs; %s" % (number, time.monotonic() - started, self.where()))
                self.expire_lease()        # stands in for the lease running out
                continue
            out.seek(0)
            text = out.read().strip()
            out.close()
            self.assertEqual(process.returncode, 0, text)
            log.append("%d: finished after %.2fs: %s" % (number, time.monotonic() - started, text.splitlines()[-1:]))
            self.pass_ci()
        self.fail("did not complete")

    def assert_clean_result(self):
        self.assertEqual(self.query("PRAGMA integrity_check"), [("ok",)])
        rows = self.query("""SELECT t.local_id, a.state, a.stage, a.n, a.pr_number, a.branch, a.commit_sha, a.merge_sha
                             FROM attempts a JOIN tasks t ON t.id=a.task_id ORDER BY t.local_id""")
        names = sorted(name for name, _ in TASKS)
        self.assertEqual([row[:4] for row in rows], [(name, "DONE", "CI_GREEN", 1) for name in names])   # none duplicated
        self.assertEqual(len({row[4] for row in rows}), len(names))
        self.assertEqual(self.fake.created(), len(names))        # one pull request each, ever
        self.assertEqual(len(self.fake.pulls), len(names))
        self.assertEqual(self.fake.merges, len(names))           # merged once each, through the API
        self.assertEqual(sorted(self.branches()), sorted([row[5] for row in rows] + ["main"]))
        remote_git = lambda *args: git(self.root, "--git-dir", str(self.remote), *args)
        for name, _, _, _, _, branch, commit, merge_sha in rows:
            self.assertEqual(remote_git("rev-parse", branch), commit, name)
            self.assertEqual(merge_sha, commit, name)
            remote_git("merge-base", "--is-ancestor", commit, "main")          # fails if it is not on main
        self.assertEqual(remote_git("rev-list", "--count", "main"), str(1 + len(names)))   # the seed and one each
        self.assertEqual(remote_git("rev-list", "--merges", "main"), "")                   # history stays linear
        files = set(remote_git("ls-tree", "-r", "--name-only", "main").splitlines())
        for name in names:
            self.assertLessEqual({"src/%s.py" % name, "tests/test_acceptance_%s.py" % name}, files)
        self.assertEqual(self.query("SELECT kind, state, COUNT(*) FROM operations GROUP BY kind, state ORDER BY kind"),
                         [(kind, "CONFIRMED", len(names)) for kind in ("MERGE", "PR", "PUSH")])
        self.assertEqual(self.query("SELECT local_id, state, attempts_used FROM tasks ORDER BY local_id"),
                         [(name, "COMPLETED", 1) for name in names])
        self.assertEqual(self.query("SELECT state FROM phases"), [("APPROVED",)])         # one plan
        self.assertEqual(self.query("SELECT principal, state FROM approvals"), [("loopn:autonomy", "GRANTED")])
        self.assertEqual(self.query("SELECT COUNT(*) FROM hidden")[0][0], len(names))     # tests written once each
        for leftover in ("work", "verify", "plan", "tester"):
            directory = self.home / leftover
            self.assertEqual(list(directory.iterdir()) if directory.exists() else [], [], leftover)

    def test_random_kills(self):
        total = 0
        for trial in range(TRIALS):
            with self.subTest(trial=trial, seed=SEED + trial):
                if trial:
                    self.tearDown()
                    self.setUp()
                rng, log = random.Random(SEED + trial), []
                self.assertEqual(self.loopn("project", "add").returncode, 0)
                self.assertEqual(self.loopn("goal", "add", self.goal_text).returncode, 0)
                try:
                    kills = self.play(rng, log)
                    self.assertGreaterEqual(kills, 3, "the controller was hardly ever killed, so this proves nothing")
                    total += kills
                    self.assert_clean_result()
                except AssertionError as exc:
                    raise AssertionError("%s\nkill log:\n  %s" % (exc, "\n  ".join(log))) from None
        if "LOOPN_SOAK_TRIALS" in os.environ:
            sys.stderr.write("\n%d goals, %d kills; attempts running at a kill, by stage: %s\n"
                             % (TRIALS, total, dict(sorted(self.landed.items()))))


if __name__ == "__main__":
    unittest.main()
