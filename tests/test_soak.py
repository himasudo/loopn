"""Random kills: SIGKILL the real controller at arbitrary instants and check what is left behind.

The crash matrix (test_crash_matrix.py) kills the controller at each named point. This test kills it
after a random delay, so it dies wherever it happens to be: starting up, inside a SQLite
transaction, between two Git commands, waiting for the test command, with another task halfway
through its own steps. The processes it started (git, the test command) are left running, as they
are after an out-of-memory kill. A new controller starts after every kill, as a supervisor would
start one. Whatever the kills were, a goal of three tasks, two of them at once, must end DONE with
one branch, one pull request and one merge per task, and nothing left on disk.

A second goal is the same, except that CI fails on the first pull request of one task. That pull
request is closed and the task is tried again, so the kills also land in the closing and in the
second attempt, which is merged.

The timing is real, so two runs do not die at the same places. LOOPN_SOAK_TRIALS (default 2) sets
how many goals are run, LOOPN_SOAK_SEED (default 1) the seed of the delays, LOOPN_SOAK_PARALLEL
(default 2) how many tasks the controller runs at once. A goal that ends with fewer than MIN_KILLS
kills is checked like the others but not counted, and another is run, because it proves little.
A failure prints the kill log: when each kill came, and which stage each running attempt was in.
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
PARALLEL = int(os.environ.get("LOOPN_SOAK_PARALLEL", "2"))     # tasks the controller runs at once; 1 is its default
KILLS = 10                    # kills per goal; after that the controller is left alone to finish
MIN_KILLS = 3                 # a goal with fewer kills is not counted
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
    max_attempts = 1
    broken = None               # the task whose first pull request fails CI, if any

    landed = collections.Counter()      # the stage of every running attempt at every kill, over all goals
    unconfirmed = collections.Counter()  # the external effects recorded as intended but not yet confirmed at a kill

    def setUp(self):
        super().setUp()
        (self.root / "plans.json").write_text(json.dumps({self.goal_text: manifest(TASKS, max_attempts=self.max_attempts)}))

    def spawn(self):
        env = {**os.environ, "PYTHONPATH": str(REPO_ROOT)}
        env.pop("LOOPN_CRASH_AT", None)
        out = tempfile.TemporaryFile("w+")
        command = [sys.executable, "-m", "loopn.cli", "--config", str(self.config), "run", "--once", "--parallel", str(PARALLEL)]
        return subprocess.Popen(command, env=env, stdout=out, stderr=out), out

    def where(self):
        """What each running attempt was doing, and the last thing recorded. Counts the stages in `landed`."""
        stages = [row[0] for row in self.query("SELECT stage FROM attempts WHERE state='RUNNING' ORDER BY started")]
        effects = [row[0] for row in self.query("SELECT kind FROM operations WHERE state='INTENT' ORDER BY kind")]
        self.landed.update(stages or ["no attempt running"])
        self.unconfirmed.update(effects)
        last = self.query("SELECT entity, action FROM events ORDER BY seq DESC LIMIT 1")
        return "running %s, unconfirmed %s, last event %s" % (stages or "none", effects or "none",
                                                              "%s %s" % last[0] if last else "-")

    def pass_ci(self):
        """The only outside event: CI finishes on every pushed commit. Nobody approves or merges by hand.

        CI passes, except on the first pull request of the task named in `broken`.
        """
        for pull in list(self.fake.pulls.values()):
            if pull["state"] == "open" and pull["head_sha"] not in self.fake.checks:
                first = (self.broken and pull["branch"].startswith("loopn/%s-" % self.broken)
                         and pull["branch"].endswith("-1"))
                self.fake.set_check(pull["head_sha"], "ci", "failure" if first else "success")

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
        rows = self.query("""SELECT t.local_id, a.state, a.stage, a.n, a.pr_number, a.branch, a.commit_sha, a.merge_sha, a.detail
                             FROM attempts a JOIN tasks t ON t.id=a.task_id ORDER BY t.local_id, a.n""")
        names = sorted(name for name, _ in TASKS)
        tries = {name: 2 if name == self.broken else 1 for name in names}
        wanted = []
        for name in names:
            if name == self.broken:
                wanted.append((name, "FAILED", "PUBLISHED", 1))        # its pull request was closed
            wanted.append((name, "DONE", "CI_GREEN", tries[name]))
        self.assertEqual([row[:4] for row in rows], wanted)            # none duplicated, none missing
        self.assertEqual(len({row[4] for row in rows}), len(rows))     # a pull request number each
        self.assertEqual(self.fake.created(), len(rows))               # one pull request per attempt, ever
        self.assertEqual(len(self.fake.pulls), len(rows))
        self.assertEqual(self.fake.merges, len(names))                 # merged once per task, through the API
        self.assertEqual(sorted(self.branches()), sorted([row[5] for row in rows] + ["main"]))
        remote_git = lambda *args: git(self.root, "--git-dir", str(self.remote), *args)
        for name, state, _, n, number, branch, commit, merge_sha, detail in rows:
            self.assertEqual(remote_git("rev-parse", branch), commit, name)
            pull = self.fake.pulls[number]
            if state == "DONE":
                self.assertEqual(merge_sha, commit, name)
                remote_git("merge-base", "--is-ancestor", commit, "main")      # fails if it is not on main
                if n > 1:
                    self.assertIn("check ci concluded failure", pull["body"])   # the new pull request says why
            else:
                self.assertIsNone(merge_sha, name)
                self.assertEqual((pull["state"], pull["merged"]), ("closed", False), name)
                self.assertIn("check ci concluded failure", detail)
                with self.assertRaises(subprocess.CalledProcessError, msg=name):
                    remote_git("merge-base", "--is-ancestor", commit, "main")  # it never reached main
        self.assertEqual(remote_git("rev-list", "--count", "main"), str(1 + len(names)))   # the seed and one each
        self.assertEqual(remote_git("rev-list", "--merges", "main"), "")                   # history stays linear
        files = set(remote_git("ls-tree", "-r", "--name-only", "main").splitlines())
        for name in names:
            self.assertLessEqual({"src/%s.py" % name, "tests/test_acceptance_%s.py" % name}, files)
        counts = {"MERGE": len(names), "PR": len(rows), "PUSH": len(rows)}
        if self.broken:
            counts["CLOSE"] = 1
        self.assertEqual(self.query("SELECT kind, state, COUNT(*) FROM operations GROUP BY kind, state ORDER BY kind"),
                         [(kind, "CONFIRMED", counts[kind]) for kind in sorted(counts)])
        self.assertEqual(self.query("SELECT local_id, state, attempts_used FROM tasks ORDER BY local_id"),
                         [(name, "COMPLETED", tries[name]) for name in names])
        self.assertEqual(self.query("SELECT state FROM phases"), [("APPROVED",)])         # one plan
        self.assertEqual(self.query("SELECT principal, state FROM approvals"), [("loopn:autonomy", "GRANTED")])
        self.assertEqual(self.query("SELECT COUNT(*) FROM hidden")[0][0], len(names))     # tests written once each
        for leftover in ("work", "verify", "plan", "tester"):
            directory = self.home / leftover
            self.assertEqual(list(directory.iterdir()) if directory.exists() else [], [], leftover)

    def goal(self, seed, log):
        """One goal, run to the end under kills. Returns how many there were."""
        self.assertEqual(self.loopn("project", "add").returncode, 0)
        self.assertEqual(self.loopn("goal", "add", self.goal_text).returncode, 0)
        try:
            kills = self.play(random.Random(seed), log)
            self.assert_clean_result()
        except AssertionError as exc:
            raise AssertionError("seed %d: %s\nkill log:\n  %s" % (seed, exc, "\n  ".join(log))) from None
        return kills

    def test_random_kills(self):
        counted = total = 0
        for number in range(3 * TRIALS):
            if counted == TRIALS:
                break
            if number:
                self.tearDown()
                self.setUp()
            kills = self.goal(SEED + number, [])
            total += kills
            counted += kills >= MIN_KILLS
        self.assertEqual(counted, TRIALS, "the controller was seldom killed, so this proves little")
        if "LOOPN_SOAK_TRIALS" in os.environ:
            sys.stderr.write("\n%s: %d goals, %d kills\n  attempts running at a kill, by stage: %s\n"
                             "  effects recorded but not confirmed at a kill: %s\n"
                             % (type(self).__name__, counted, total, dict(sorted(self.landed.items())),
                                dict(sorted(self.unconfirmed.items()))))


class RandomKillsWithFailedCI(RandomKills):
    """CI fails on bravo's first pull request. It is closed, bravo is tried again, and the second one is merged."""
    max_attempts = 2
    broken = "bravo"
    script = {**RandomKills.script, "bravo": [{"files": {"src/bravo.py": source("bravo")}},
                                              {"files": {"src/bravo.py": source("bravo") + "# second try\n"}}]}
    landed = collections.Counter()
    unconfirmed = collections.Counter()


if __name__ == "__main__":
    unittest.main()
