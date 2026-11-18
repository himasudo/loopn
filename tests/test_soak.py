"""Random kills: SIGKILL the real controller at arbitrary instants and check what is left behind.

The crash matrix (test_crash_matrix.py) kills the controller at each named point. This test kills it
after a random delay, so it dies wherever it happens to be: starting up, inside a SQLite
transaction, between two Git commands, waiting for the test command, with another task halfway
through its own steps. The processes it started (git, the test command) are left running, as they
are after an out-of-memory kill. A new controller starts after every kill, as a supervisor would
start one. Whatever the kills were, a goal of three tasks, two of them at once, must end DONE with
one branch, one pull request and one merge per task, and nothing left on disk.

Four more kinds of goal send a task back, move the branch or make GitHub unreliable. In one, CI fails on
the first pull request of a task: it is closed, and the task's second attempt is merged. In another, two
tasks add a function to the same file: the one merged second no longer fits, is given back without using up
an attempt, and is done again alone on the new branch. In the third, CI fails as in the first, and GitHub
fails too: a request gets a 502 or no answer at all, before or after it took effect. The controller
stops on the first such error, as `loopn run --once` does, and a new one starts, so creating, merging
and closing a pull request each have to be found out again from what GitHub holds. In the fourth, someone
else commits to the base branch between the controller's rounds, so pull requests that were checked on
the branch as it was are merged onto the branch as it is: the change is looked at again on the new tip
before each merge, and what lands is a tree that a passing verdict covers.

The timing is real, so two runs do not die at the same places. LOOPN_SOAK_TRIALS (default 2) sets
how many goals of each kind are run, LOOPN_SOAK_SEED (default 1) the seed of the delays,
LOOPN_SOAK_PARALLEL (default 2) how many tasks the controller runs at once. A goal that ends with
fewer than MIN_KILLS kills, or without the task having been sent back, is checked like the others
but not counted, and another is run, because it proves little (with failing requests: at least one write
that failed). A failure prints the kill log: when each kill came, and which stage each running
attempt was in.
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

from loopn.fakegithub import flaky
from loopn.store import CONFLICT
from support import CALC, CliCase, REPO_ROOT, git, manifest

TASKS = [("alpha", []), ("bravo", []), ("charlie", ["alpha"])]    # alpha and bravo run together, charlie after alpha
FACTOR = {"alpha": 3, "bravo": 5, "charlie": 7}
TRIALS = int(os.environ.get("LOOPN_SOAK_TRIALS", "2"))
SEED = int(os.environ.get("LOOPN_SOAK_SEED", "1"))
PARALLEL = int(os.environ.get("LOOPN_SOAK_PARALLEL", "2"))     # tasks the controller runs at once; 1 is its default
KILLS = 10                    # kills per goal; after that the controller is left alone to finish
MIN_KILLS = 3                 # a goal with fewer kills is not counted
SHORTEST, LONGEST = 0.03, 1.5  # seconds before a kill, drawn evenly on a log scale
ROUND_LIMIT = 120             # seconds one controller may take when it is not killed
# How a controller ends when a request that the fake made to fail stopped it: a 502, or no answer at all. Any other
# status (a 422 for a second pull request, a 405 for a second merge) is Loopn's doing, not the fake's.
GITHUB_ERRORS = ("loopn.github.GitHubError: GitHub request failed (502)",
                 "loopn.github.GitHubError: GitHub request failed (network)")

Attempt = collections.namedtuple("Attempt", "task state stage n pr branch commit merge detail exclusive")


def source(name):
    return "def %s(x):\n    return x * %d\n" % (name, FACTOR[name])


def appended(name):
    """The same function, added to the end of src/calc.py."""
    return "\n\n" + source(name)


def acceptance(name, expected, module):
    return ('import sys\nimport unittest\nsys.path.insert(0, "src")\nimport %s\n\n\n'
            "class Acceptance(unittest.TestCase):\n    def test_%s(self):\n"
            "        self.assertEqual(%s.%s(6), %d)\n" % (module, name, module, name, expected))


def written(name, module=None):
    """What the tester writes for a task: tests, canary, behaviors, and a reference change to src/<module>.py."""
    path = "tests/test_acceptance_%s.py" % name
    reference = ({"path": "src/calc.py", "old": CALC, "new": CALC + appended(name)} if module == "calc"
                 else {"path": "src/%s.py" % name, "old": "", "new": source(name)})
    return {"tests": {path: acceptance(name, 6 * FACTOR[name], module or name)},
            "canary": {path: acceptance(name, 6 * FACTOR[name] + 1, module or name)},
            "behaviors": ["%s multiplies by %d" % (name, FACTOR[name])], "reference": [reference]}


class RandomKills(CliCase):
    level = "autonomous"
    script = {name: [{"files": {"src/%s.py" % name: source(name)}}] for name, _ in TASKS}
    hidden = {name: written(name) for name, _ in TASKS}
    max_attempts = 1
    broken = None               # the task whose first pull request fails CI, if any
    shared = ()                 # the tasks that add to src/calc.py
    sent_back = 0               # tasks a goal must have sent back to count
    faults = None               # (write rate, read rate): the share of GitHub requests that fail, if any
    rounds = 150                # controllers one goal may start

    @classmethod
    def setUpClass(cls):
        cls.landed = collections.Counter()       # the stage of every running attempt at every kill, over all goals
        cls.unconfirmed = collections.Counter()  # the external effects recorded as intended but not yet confirmed at a kill
        cls.injected = collections.Counter()     # the GitHub requests that were made to fail, by method and way

    def setUp(self):
        super().setUp()
        self.pushes = []        # the commits someone else made to the base branch, oldest first
        self.moved = 0          # the merges that landed on a branch that had moved since the pull request was made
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

    def between_rounds(self, rng):
        """Whatever happens outside while no controller runs. Nothing, unless a kind of goal says so."""

    def assert_merged(self, row, remote_git):
        """A merged attempt: the branch tip is what was merged, and it is on the base branch."""
        self.assertEqual(row.merge, row.commit, row.task)
        remote_git("merge-base", "--is-ancestor", row.commit, "main")      # fails if it is not on main

    def proves_something(self):
        """True when the goal did what its kind is for, so that it counts."""
        return True

    def play(self, rng, log):
        """Run the goal to the end, killing the controller at random instants. Returns the number of kills."""
        if self.faults:
            self.fake.faults = flaky(random.Random(rng.getrandbits(32)), *self.faults)
        kills = 0
        for number in range(self.rounds):
            if self.query("SELECT state FROM goals")[0][0] == "DONE":
                return kills
            self.between_rounds(rng)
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
            if process.returncode and self.faults and text.splitlines()[-1].startswith(GITHUB_ERRORS):
                log.append("%d: stopped after %.2fs by GitHub: %s" % (number, time.monotonic() - started,
                                                                      text.splitlines()[-1][:90]))
                self.expire_lease()        # a thread of it may have been partway through an attempt
                continue
            self.assertEqual(process.returncode, 0, text)
            log.append("%d: finished after %.2fs: %s" % (number, time.monotonic() - started, text.splitlines()[-1:]))
            self.pass_ci()
        self.fail("did not complete\n" + self.state())

    def state(self):
        """What the database says about the goal, the tasks and their attempts: for a goal that did not end."""
        lines = ["goal: %s" % (self.query("SELECT state, reason FROM goals")[0],)]
        lines += ["task %s: %s, %s, used %s" % row for row in self.query(
            "SELECT local_id, state, reason, attempts_used FROM tasks ORDER BY local_id")]
        lines += ["attempt %s %d: %s at %s, pr %s, merge %s, %s" % row for row in self.query(
            """SELECT t.local_id, a.n, a.state, a.stage, a.pr_number, substr(a.merge_sha, 1, 12), a.detail
            FROM attempts a JOIN tasks t ON t.id=a.task_id ORDER BY t.local_id, a.rowid""")]
        lines += ["operation %s %s: %s" % row for row in self.query("SELECT kind, state, external_ref FROM operations")]
        return "\n".join(lines)

    def assert_sent_back(self, tries):
        """Which tasks had a second attempt, and why. tries: task -> its attempts, oldest first."""
        self.assertEqual({name: len(attempts) for name, attempts in tries.items()}, {name: 1 for name in tries})

    def assert_clean_result(self):
        """Check everything the goal left behind. Returns how many tasks were sent back."""
        self.assertEqual(self.query("PRAGMA integrity_check"), [("ok",)])
        rows = [Attempt(*row) for row in self.query("""
            SELECT t.local_id, a.state, a.stage, a.n, a.pr_number, a.branch, a.commit_sha, a.merge_sha, a.detail, a.exclusive
            FROM attempts a JOIN tasks t ON t.id=a.task_id ORDER BY t.local_id, a.rowid""")]
        names = sorted(name for name, _ in TASKS)
        tries = {name: [row for row in rows if row.task == name] for name in names}
        for name, attempts in tries.items():                     # none missing, none duplicated
            self.assertTrue(attempts, name)
            self.assertEqual(attempts[-1][1:3], ("DONE", "CI_GREEN"), name)
            self.assertEqual({row.state for row in attempts[:-1]} - {"FAILED"}, set(), name)
        self.assert_sent_back(tries)

        published = [row for row in rows if row.pr is not None]    # one pull request for each, ever, and no other
        self.assertEqual(len({row.pr for row in published}), len(published))
        self.assertEqual(self.fake.created(), len(published))
        self.assertEqual(len(self.fake.pulls), len(published))
        self.assertEqual(self.fake.merges, len(names))             # merged once per task, through the API
        self.assertEqual(sorted(self.branches()), sorted([row.branch for row in published] + ["main"]))
        remote_git = lambda *args: git(self.root, "--git-dir", str(self.remote), *args)
        for row in published:
            pull = self.fake.pulls[row.pr]
            self.assertEqual(remote_git("rev-parse", row.branch), row.commit, row.task)
            if row.state == "DONE":
                self.assert_merged(row, remote_git)
            else:                                                   # CI failed on it: closed, and never merged
                self.assertIsNone(row.merge, row.task)
                self.assertEqual((pull["state"], pull["merged"]), ("closed", False), row.task)
                with self.assertRaises(subprocess.CalledProcessError, msg=row.task):
                    remote_git("merge-base", "--is-ancestor", row.commit, "main")
        self.assertEqual(remote_git("rev-list", "--count", "main"),
                         str(1 + len(names) + len(self.pushes)))   # the seed, one each, and what was pushed from outside
        self.assertEqual(remote_git("rev-list", "--merges", "main"), "")                   # history stays linear
        files = set(remote_git("ls-tree", "-r", "--name-only", "main").splitlines())
        for name in names:
            module = "calc" if name in self.shared else name
            self.assertLessEqual({"src/%s.py" % module, "tests/test_acceptance_%s.py" % name}, files)
        for name in self.shared:
            self.assertIn("def %s(" % name, remote_git("show", "main:src/calc.py"))   # no one's change was lost
        for number in range(1, len(self.pushes) + 1):                              # nor the pushes from outside
            self.assertIn("outside/%d.txt" % number, files)

        closed = [row for row in published if row.state == "FAILED"]
        counts = {"MERGE": len(names), "PR": len(published), "PUSH": len(published)}
        if closed:
            counts["CLOSE"] = len(closed)
        self.assertEqual(self.query("SELECT kind, state, COUNT(*) FROM operations GROUP BY kind, state ORDER BY kind"),
                         [(kind, "CONFIRMED", counts[kind]) for kind in sorted(counts)])
        charged = {name: sum(1 for row in tries[name] if row.pr is not None or row.state == "DONE") for name in names}
        self.assertEqual(self.query("SELECT local_id, state, attempts_used FROM tasks ORDER BY local_id"),
                         [(name, "COMPLETED", charged[name]) for name in names])
        self.assertEqual(self.query("SELECT state FROM phases"), [("APPROVED",)])         # one plan
        self.assertEqual(self.query("SELECT principal, state FROM approvals"), [("loopn:autonomy", "GRANTED")])
        self.assertEqual(self.query("SELECT COUNT(*) FROM hidden")[0][0], len(names))     # tests written once each
        for leftover in ("work", "verify", "plan", "tester"):
            directory = self.home / leftover
            self.assertEqual(list(directory.iterdir()) if directory.exists() else [], [], leftover)
        return sum(1 for attempts in tries.values() if len(attempts) > 1)

    def goal(self, seed, log):
        """One goal, run to the end under kills. Returns how many kills there were, and how many tasks were sent back."""
        self.assertEqual(self.loopn("project", "add").returncode, 0)
        self.assertEqual(self.loopn("goal", "add", self.goal_text).returncode, 0)
        try:
            kills = self.play(random.Random(seed), log)
            return kills, self.assert_clean_result()
        except AssertionError as exc:
            raise AssertionError("seed %d: %s\nkill log:\n  %s" % (seed, exc, "\n  ".join(log))) from None

    def test_random_kills(self):
        counted = total = pushed = moved = 0
        for number in range(3 * TRIALS):
            if counted == TRIALS:
                break
            if number:
                self.tearDown()
                self.setUp()
            kills, sent_back = self.goal(SEED + number, [])
            writes = sum(1 for method, _, _ in self.fake.faulted if method != "GET")
            self.injected.update((method, way) for method, _, way in self.fake.faulted)
            total += kills
            pushed += len(self.pushes)
            moved += self.moved
            counted += (kills >= MIN_KILLS and sent_back >= self.sent_back and writes >= bool(self.faults)
                        and self.proves_something())
        self.assertEqual(counted, TRIALS, "the controller was seldom killed, no task was sent back, no write failed, or no "
                                          "merge landed on a moved branch: this proves little")
        if "LOOPN_SOAK_TRIALS" in os.environ:
            sys.stderr.write("\n%s: %d goals, %d kills\n  attempts running at a kill, by stage: %s\n"
                             "  effects recorded but not confirmed at a kill: %s\n"
                             % (type(self).__name__, counted, total, dict(sorted(self.landed.items())),
                                dict(sorted(self.unconfirmed.items()))))
            if self.faults:
                sys.stderr.write("  requests made to fail, by method and way: %s\n"
                                 % dict(sorted(self.injected.items())))
            if pushed:
                sys.stderr.write("  commits pushed from outside: %d; merges onto a branch that had moved: %d\n" % (pushed, moved))


class RandomKillsWithFailedCI(RandomKills):
    """CI fails on bravo's first pull request. It is closed, bravo is tried again, and the second one is merged."""
    max_attempts = 2
    broken = "bravo"
    sent_back = 1
    script = {**RandomKills.script, "bravo": [{"files": {"src/bravo.py": source("bravo")}},
                                              {"files": {"src/bravo.py": source("bravo") + "# second try\n"}}]}

    def assert_sent_back(self, tries):
        self.assertEqual({name: len(attempts) for name, attempts in tries.items()},
                         {name: 2 if name == self.broken else 1 for name in tries})
        first, second = tries[self.broken]
        self.assertEqual((first.state, first.stage, first.n, second.n), ("FAILED", "PUBLISHED", 1, 2))
        self.assertIn("check ci concluded failure", first.detail)
        self.assertIn("check ci concluded failure", self.fake.pulls[second.pr]["body"])    # the new pull request says why


class RandomKillsWithConflict(RandomKills):
    """alpha and bravo both add a function to src/calc.py. The one merged second no longer fits the branch.

    It is given back, which does not use up an attempt, and redone alone on the branch as it now is. It never
    became a pull request. Which one it is depends on which was merged first, so the test does not name it.
    """
    shared = ("alpha", "bravo")
    sent_back = 1
    script = {**RandomKills.script, "alpha": [{"append": {"src/calc.py": appended("alpha")}}],
              "bravo": [{"append": {"src/calc.py": appended("bravo")}}]}
    hidden = {**RandomKills.hidden, "alpha": written("alpha", "calc"), "bravo": written("bravo", "calc")}

    def setUp(self):
        if PARALLEL < 2:
            self.skipTest("one task at a time, nothing is merged under another's feet")
        super().setUp()

    def assert_sent_back(self, tries):
        again = [name for name, attempts in tries.items() if len(attempts) > 1]
        self.assertLessEqual(len(again), 1, tries)         # a goal where one task finished before the other began has none
        self.assertTrue(set(again) <= set(self.shared), again)
        for name in again:
            first, second = tries[name]
            self.assertEqual((first.state, first.stage, first.pr, first.branch, first.commit, first.exclusive),
                             ("FAILED", "VERIFIED", None, None, None, 0), name)
            self.assertTrue(first.detail.startswith(CONFLICT), first.detail)
            self.assertIn("src/calc.py", first.detail)
            self.assertEqual((second.n, second.exclusive), (1, 1), name)    # not charged, so it is the first, and alone


class RandomKillsWithFlakyGitHub(RandomKillsWithFailedCI):
    """The goal where CI fails once, with GitHub failing too.

    Three in ten writes and one in twenty reads fail, in one of four ways: a 502 or no answer, before the
    request took effect or after. Creating a pull request, merging it and closing it are each sent once, so
    after an answer that never came the controller has to look at what GitHub holds and carry on from there.
    """
    faults = (0.3, 0.05)
    rounds = 300


class RandomKillsWithOutsidePushes(RandomKills):
    """Someone else commits to the base branch between the controller's rounds.

    After a round, and before the next controller starts, there is an even chance that a commit adds a file
    under outside/ to the branch (at most MAX_PUSHES in a goal). Nothing a task touches is changed, so every
    change still fits and still passes, but a pull request is seldom merged onto the branch it was made on:
    the controller has to look at the branch again before each merge, and move a change that still waits for
    its turn onto the new tip. The kills land in the middle of that, when the change is being checked a second
    time, or just after the check and before the merge. Every merge has to leave a tree that a passing verdict
    covers (the one for the tip it was merged onto), and no commit, a task's or an outsider's, may be lost.
    """
    chance = 0.5
    MAX_PUSHES = 8

    def between_rounds(self, rng):
        if len(self.pushes) < self.MAX_PUSHES and rng.random() < self.chance:
            self.push_outside()

    def push_outside(self):
        number = len(self.pushes) + 1
        self.pushes.append(self.push_file("outside/%d.txt" % number, "pushed by someone else, number %d\n" % number,
                                          "outside %d" % number))

    def assert_merged(self, row, remote_git):
        remote_git("merge-base", "--is-ancestor", row.merge, "main")                 # on the branch
        self.moved += row.merge != row.commit                                        # made anew on a branch that had moved
        self.assert_checked_where_it_landed(row.merge, self.hidden[row.task]["tests"])

    def proves_something(self):
        return self.moved >= 1


if __name__ == "__main__":
    unittest.main()
