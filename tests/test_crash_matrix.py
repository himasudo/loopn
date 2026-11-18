"""Crash matrix: SIGKILL the controller process at every kill point and check what is left behind.

Each case runs the real command line in a child process, in autonomous mode: a
goal is added and nothing else is done by hand. The child kills itself with
SIGKILL at one named point, exactly as an out-of-memory kill or a power cut
would. A new process then takes over. Whatever the point, the goal must end
DONE with exactly one plan, one branch, one pull request and one merge.
"""
from pathlib import Path
import re
import signal
import unittest

from loopn.pipeline import KILL_POINTS

from cheats import CANARY, HIDDEN, REFERENCE
from support import REPO_ROOT, CliCase, git


class CrashMatrix(CliCase):
    level = "autonomous"
    hidden = {"mul": {"tests": HIDDEN, "canary": CANARY, "behaviors": ["multiplies two integers"],
                      "reference": REFERENCE}}

    def start(self):
        self.assertEqual(self.loopn("project", "add").returncode, 0)
        self.assertEqual(self.loopn("goal", "add", self.goal_text).returncode, 0)

    def after_kill(self, point):
        """What happens outside, after the controller died and before another one starts. Nothing, unless a class says so."""

    def drive(self, kill_plan):
        """Run to completion, dying once at each point in kill_plan, in order. Returns kills delivered."""
        plan, kills = list(kill_plan), []
        for _ in range(len(plan) * 2 + 12):
            point = plan[0] if plan else None
            result = self.loopn("run", "--once", crash_at=point)
            if result.returncode == -signal.SIGKILL:
                kills.append(plan.pop(0))
                if self.query("SELECT COUNT(*) FROM attempts WHERE state='RUNNING'")[0][0]:
                    # A live lease must keep everyone else out until it expires: a second
                    # controller started now changes nothing.
                    held = "SELECT fence, stage, owner FROM attempts"
                    before, events = self.query(held), self.query("SELECT COUNT(*) FROM events")
                    self.assertEqual(self.loopn("run", "--once").returncode, 0, point)
                    self.assertEqual((self.query(held), self.query("SELECT COUNT(*) FROM events")),
                                     (before, events), point)
                    self.expire_lease()
                self.after_kill(point)
                continue
            self.assertEqual(result.returncode, 0, result.stderr)
            if self.query("SELECT state FROM goals")[0][0] == "DONE":
                return kills
            self.assertEqual(result.stdout.strip(), "waiting", result.stderr)
            # The only outside event: CI goes green on the pushed commit. Nobody approves or merges by hand.
            pull = self.fake.pulls[1]
            if pull["head_sha"] not in self.fake.checks:
                self.fake.set_check(pull["head_sha"], "ci", "success")
        self.fail("did not complete; kills delivered: %s" % kills)

    def assert_landed(self, remote_git, commit, merge_sha):
        self.assertEqual(remote_git("rev-parse", "main"), commit)             # merged result is that commit
        self.assertEqual(merge_sha, commit)
        self.assertEqual(remote_git("diff", "--name-only", commit + "^", commit),
                         "src/calc.py\ntests/test_acceptance_mul.py")     # the change, and the tests it was accepted with

    def assert_clean_result(self):
        attempts = self.query("SELECT state, stage, commit_sha, branch, pr_number, merge_sha, n FROM attempts")
        self.assertEqual(len(attempts), 1)                       # the same attempt was resumed, never duplicated
        state, stage, commit, branch, number, merge_sha, n = attempts[0]
        self.assertEqual((state, stage, number, n), ("DONE", "CI_GREEN", 1, 1))
        self.assertEqual(self.fake.created(), 1)                 # exactly one pull request was ever created
        self.assertEqual(len(self.fake.pulls), 1)
        self.assertEqual(sorted(self.branches()), sorted([branch, "main"]))   # exactly one branch was pushed
        remote_git = lambda *args: git(self.root, "--git-dir", str(self.remote), *args)
        self.assertEqual(remote_git("rev-parse", branch), commit)
        self.assert_landed(remote_git, commit, merge_sha)
        operations = self.query("SELECT kind, state FROM operations ORDER BY kind")
        self.assertEqual(operations, [("MERGE", "CONFIRMED"), ("PR", "CONFIRMED"), ("PUSH", "CONFIRMED")])
        self.assertEqual(self.fake.merges, 1)                    # merged once, through the API, by Loopn
        self.assertEqual(self.query("SELECT state FROM phases"), [("APPROVED",)])     # exactly one plan
        self.assertEqual(self.query("SELECT principal, state FROM approvals"), [("loopn:autonomy", "GRANTED")])
        self.assertEqual(self.query("SELECT state FROM tasks"), [("COMPLETED",)])
        self.assertEqual(self.query("SELECT attempts_used FROM tasks")[0][0], 1)
        self.assertEqual(self.query("SELECT COUNT(*) FROM hidden")[0][0], 1)       # tests written once, kept out of Git
        for leftover in ("work", "verify", "tester"):                      # no workspace or checkout left on disk
            directory = self.home / leftover
            self.assertEqual(list(directory.iterdir()) if directory.exists() else [], [], leftover)

    def test_kill_at_each_point(self):
        for point in KILL_POINTS:
            with self.subTest(kill_point=point):
                self.tearDown()
                self.setUp()
                self.start()
                self.assertEqual(self.drive([point]), [point])
                self.assert_clean_result()

    def test_killed_at_every_point_in_one_run(self):
        """A death at every point in a row: each restart is killed at the next point."""
        self.start()
        self.assertEqual(self.drive(KILL_POINTS), list(KILL_POINTS))
        self.assert_clean_result()

    def test_killed_three_times_at_the_same_point(self):
        # Points that are reached again on every restart until the step behind them is confirmed.
        for point in ("after_agent", "publish.after_push_intent", "publish.after_pr_intent"):
            with self.subTest(kill_point=point):
                self.tearDown()
                self.setUp()
                self.start()
                self.assertEqual(self.drive([point] * 3), [point] * 3)
                self.assert_clean_result()

    def test_matrix_covers_every_kill_point_in_the_source(self):
        found = set()
        for path in (REPO_ROOT / "loopn").rglob("*.py"):
            found.update(re.findall(r'crash_point\("([^"]+)"\)', Path(path).read_text()))
        self.assertEqual(found, set(KILL_POINTS))


class CrashMatrixWithAMovedBranch(CrashMatrix):
    """The same kills, and after each one someone else pushes to the branch before the controller starts again.

    A controller that died after it recorded the push of a commit, and starts again when the branch has moved, has
    to publish that commit and not another one: the record is bound to it, and it may be on the remote already. The
    change is then looked at again on the branch as it is, and merged on top of what was pushed. Whatever the point,
    the goal ends done, nothing that was pushed is lost, and what landed passed where it landed.
    """

    def setUp(self):
        super().setUp()
        self.pushed = []

    def after_kill(self, point):
        number = len(self.pushed) + 1
        self.pushed.append(self.push_file("outside/%d.txt" % number, "number %d\n" % number, "outside %d" % number))

    def assert_landed(self, remote_git, commit, merge_sha):
        remote_git("merge-base", "--is-ancestor", merge_sha, "main")
        for number, pushed in enumerate(self.pushed, 1):                      # nothing pushed from outside was lost
            remote_git("merge-base", "--is-ancestor", pushed, "main")
            self.assertEqual(remote_git("show", "main:outside/%d.txt" % number), "number %d" % number)
        self.assertEqual(remote_git("rev-list", "--count", "main"), str(2 + len(self.pushed)))    # seed, pushes, the merge
        self.assertEqual(remote_git("diff", "--name-only", merge_sha + "^", merge_sha),
                         "src/calc.py\ntests/test_acceptance_mul.py")     # the change, and the tests it was accepted with
        self.assert_checked_where_it_landed(merge_sha, HIDDEN)


if __name__ == "__main__":
    unittest.main()
