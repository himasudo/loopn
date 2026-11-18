"""The branch can move while a pull request waits for its checks: the owner pushes, or a bot does. Before it sends
the merge, Loopn looks at the branch. Where the change was checked it merges; anywhere else it puts the change on the
branch the way GitHub will, runs the project's checks on that result, and merges only if they pass. When they do not,
nothing is merged or closed, the agent is not blamed, and the pull request is left for the owner."""
import json
import os
from pathlib import Path

from loopn.github import GitHubError
from loopn.pipeline import IDLE, WAITING
from loopn.sandbox import PlainRunner
from loopn.verify import command_hash

from cheats import CANARY, HIDDEN, REFERENCE
from support import CALC, MUL, PipelineCase

GOOD = {"mul": [{"files": {"src/calc.py": MUL}}]}
THEIRS = CALC + "\n\ndef mul(a, b):\n    return b * a\n"       # a different mul in the same place of the same file
API = """import sys
import unittest
sys.path.insert(0, "src")
import calc


class Api(unittest.TestCase):
    def test_only_add_is_public(self):                       # holds on the branch as it was, fails once mul is added
        self.assertEqual([name for name in dir(calc) if not name.startswith("_")], ["add"])
"""


class Spy(PlainRunner):
    """Remembers what each run of the project's tests was given: what was in docs/, and the text of src/calc.py."""

    def __init__(self):
        self.seen = []

    def run(self, argv, **kwargs):
        directory = Path(kwargs["cwd"])
        if (directory / "src").is_dir():
            docs = sorted(os.listdir(directory / "docs")) if (directory / "docs").is_dir() else []
            self.seen.append((docs, (directory / "src" / "calc.py").read_text()))
        return super().run(argv, **kwargs)


class Case(PipelineCase):
    def published(self, script=GOOD):
        """The change is checked and published. The check on GitHub has not reported."""
        self.approve()
        self.spy = Spy()
        pipeline = self.pipeline(script, runner=self.spy)
        self.assertEqual(pipeline.run(), WAITING)
        return pipeline, self.attempt()

    def green(self, attempt):
        self.fake.set_check(attempt["commit_sha"], "ci", "success")

    def verdicts(self):
        return [json.loads(event["detail"]) for event in self.store.read("events") if event["action"] == "verdict"]

    def sent(self):
        """What Loopn changed on GitHub after the pull request was opened: a close or a merge."""
        return [(method, path) for method, path in self.fake.requests if method in ("PATCH", "PUT")]

    def pull(self, attempt):
        return self.fake.pulls[attempt["pr_number"]]

    def blocked_for(self, reason):
        """The task is blocked, its attempt is not counted, and what the attempt left is exactly the reason."""
        task, attempt = self.task(), self.attempt()
        self.assertEqual((task["state"], task["attempts_used"], attempt["state"]), ("BLOCKED", 0, "FAILED"))
        self.assertEqual((attempt["detail"], task["reason"]), (reason, reason))
        self.assertEqual(self.store.agent_outcomes(), {})              # nothing is counted against the agent


class WhenLoopnMerges(Case):
    autonomy = {"level": "assisted"}

    def test_a_branch_that_has_not_moved_is_merged_with_no_further_check(self):
        pipeline, attempt = self.published()
        self.green(attempt)
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual((self.task()["state"], self.fake.merges), ("COMPLETED", 1))
        self.assertEqual(len(self.spy.seen), 1)                       # the one before the pull request was opened
        self.assertEqual(len(self.verdicts()), 1)
        self.assertEqual(self.remote_git("rev-parse", "main"), attempt["commit_sha"])

    def test_a_branch_that_moved_with_unrelated_work_is_merged_after_the_change_passes_on_it(self):
        pipeline, attempt = self.published()
        pushed = self.push_file("docs/notes.md", "someone else\n")
        self.green(attempt)
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual((self.task()["state"], self.attempt()["state"], self.fake.merges), ("COMPLETED", "DONE", 1))
        self.assertEqual(self.spy.seen, [([], MUL), (["notes.md"], MUL)])      # the second run had both changes
        verdicts = self.verdicts()
        self.assertEqual([v["passed"] for v in verdicts], [True, True])
        merged = self.attempt()["merge_sha"]
        self.assertEqual(self.remote_git("rev-parse", "main"), merged)
        self.assertEqual(self.remote_git("rev-parse", merged + "^"), pushed)      # on top of what was pushed
        self.assertEqual(self.remote_git("show", "main:docs/notes.md"), "someone else")
        self.assertEqual(self.remote_git("show", "main:src/calc.py"), MUL.strip())
        self.assertEqual(self.remote_git("rev-parse", merged + "^{tree}"), verdicts[1]["tree_sha"])   # checked is landed
        context = self.store.context(attempt["id"])
        self.assertTrue(self.store.passing_verdict(base_sha=pushed, tree_sha=verdicts[1]["tree_sha"],
                                                   command_hash=command_hash(context["policy"]),
                                                   policy_hash=context["policy_hash"]))     # kept for the branch it passed on

    def test_a_branch_that_moved_in_a_way_that_conflicts_is_not_merged_and_the_pull_request_stays_open(self):
        pipeline, attempt = self.published()
        pushed = self.push_file("src/calc.py", THEIRS)
        self.green(attempt)
        self.assertEqual(pipeline.run(), IDLE)
        self.blocked_for("conflict with %s after the pull request was opened: src/calc.py" % pushed[:12])
        self.assertEqual((self.fake.merges, self.pull(attempt)["state"], self.sent()), (0, "open", []))
        self.assertEqual(self.remote_git("rev-parse", "main"), pushed)
        self.assertEqual(len(self.spy.seen), 1)                       # there was nothing to run
        self.assertEqual(sorted(op["kind"] for op in self.store.read("operations")), ["PR", "PUSH"])   # no merge was sent

    def test_the_files_that_conflict_are_named_up_to_five(self):
        names = ["src/f%d.py" % number for number in range(1, 7)]
        pipeline, attempt = self.published({"mul": [{"files": {name: "X = 1\n" for name in names}}]})
        for name in names:
            pushed = self.push_file(name, "X = 2\n")
        self.green(attempt)
        self.assertEqual(pipeline.run(), IDLE)
        self.blocked_for("conflict with %s after the pull request was opened: %s and more"
                         % (pushed[:12], ", ".join(names[:5])))

    def test_a_change_that_passes_alone_but_fails_with_what_arrived_is_not_merged_and_the_pull_request_stays_open(self):
        pipeline, attempt = self.published()
        pushed = self.push_file("tests/test_api.py", API)
        self.green(attempt)
        self.assertEqual(pipeline.run(), IDLE)
        self.blocked_for("the branch moved to %s after the pull request was opened, and the change no longer passes "
                         "there: tests failed (exit 1)" % pushed[:12])
        self.assertEqual([v["passed"] for v in self.verdicts()], [True, False])     # the failure is on record
        self.assertEqual((self.fake.merges, self.pull(attempt)["state"], self.sent()), (0, "open", []))
        self.assertEqual(self.remote_git("rev-parse", "main"), pushed)

    def test_the_owner_can_merge_what_was_refused_and_retry_notices(self):
        pipeline, attempt = self.published()
        self.push_file("tests/test_api.py", API)
        self.green(attempt)
        pipeline.run()
        self.assertEqual(self.task()["state"], "BLOCKED")
        self.fake.merge(attempt["pr_number"])
        self.assertEqual(self.store.retry(self.task()["id"])["how"], "resumed")
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual((self.task()["state"], self.attempt()["state"], len(self.store.read("attempts"))),
                         ("COMPLETED", "DONE", 1))

    def test_when_what_conflicted_is_taken_off_the_branch_retry_checks_again_and_merges(self):
        pipeline, attempt = self.published()
        self.push_file("src/calc.py", THEIRS)
        self.green(attempt)
        pipeline.run()
        self.assertEqual(self.task()["state"], "BLOCKED")
        self.push_file("src/calc.py", CALC)                          # the owner takes it out again
        self.assertEqual(self.store.retry(self.task()["id"])["how"], "resumed")
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual((self.task()["state"], self.fake.merges, len(self.store.read("attempts"))), ("COMPLETED", 1, 1))
        self.assertEqual(self.remote_git("show", "main:src/calc.py"), MUL.strip())

    def test_a_new_attempt_redoes_the_work_on_the_branch_as_it_is_now(self):
        script = {"mul": [{"files": {"src/calc.py": MUL}},
                          {"files": {"src/calc.py": THEIRS + "\n\ndef sub(a, b):\n    return a - b\n"}}]}
        pipeline, attempt = self.published(script)
        self.push_file("src/calc.py", THEIRS)
        self.green(attempt)
        pipeline.run()
        self.assertEqual(self.task()["state"], "BLOCKED")
        done = self.store.retry(self.task()["id"], new_attempt=True)
        self.assertEqual((done["how"], done["n"], done["left_open"]), ("queued", 2, attempt["pr_number"]))
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual((self.task()["state"], self.attempt()["n"], self.adapter.calls), ("COMPLETED", 2, [("mul", 1), ("mul", 2)]))
        self.assertEqual(self.pull(attempt)["state"], "open")          # the first pull request is the owner's to close
        self.assertIn("def sub", self.remote_git("show", "main:src/calc.py"))
        self.assertIn("return b * a", self.remote_git("show", "main:src/calc.py"))     # what was pushed is still there

    def test_a_branch_that_moves_again_before_a_merge_that_had_to_wait_is_checked_again(self):
        pipeline, attempt = self.published()
        self.push_file("docs/notes.md", "someone else\n")
        self.green(attempt)
        self.fake.limits = lambda method, path: ((429, {"Retry-After": "600"}, "slow down")
                                                 if method == "PUT" and path.endswith("/merge") else None)
        self.assertEqual(pipeline.run(), WAITING)                    # checked on the first move; the merge was refused
        self.assertEqual((self.fake.merges, self.spy.seen[-1]), (0, (["notes.md"], MUL)))
        self.push_file("docs/more.md", "and someone more\n")
        self.fake.limits = None
        self.now[0] += 600
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.spy.seen[-1], (["more.md", "notes.md"], MUL))   # on the branch as it was at the end
        self.assertEqual(self.remote_git("show", "main:docs/more.md"), "and someone more")
        self.assertEqual((self.task()["state"], self.fake.merges), ("COMPLETED", 1))


class WhenTheOwnerMerges(Case):
    """The owner decides, with the checks in front of them: Loopn does not check again."""
    autonomy = {"level": "supervised"}

    def test_a_branch_that_moved_is_left_to_the_owner(self):
        pipeline, attempt = self.published()
        self.push_file("src/calc.py", THEIRS)
        self.green(attempt)
        self.assertEqual(pipeline.run(), WAITING)
        now = self.attempt()
        self.assertEqual((now["stage"], now["state"], self.task()["state"]), ("CI_GREEN", "RUNNING", "ACTIVE"))
        self.assertEqual(len(self.verdicts()), 1)
        self.assertEqual((self.fake.merges, self.pull(attempt)["state"]), (0, "open"))


class WhileTheChangeIsBeingPublished(Case):
    """The branch moves after Loopn recorded the push of a commit and before the pull request was opened.

    The commit is the one that was recorded: it may be on the remote already, and the record is bound to it. A commit
    made for the branch as it now is would not match the record, so the attempt is not moved. The branch is looked at
    before the merge, as for any pull request.
    """
    autonomy = {"level": "assisted"}

    def test_a_failed_request_and_a_push_before_the_next_try_do_not_block_the_task(self):
        self.approve()
        pipeline = self.pipeline(GOOD)
        self.fake.faults = lambda method, path: "502 before" if method == "POST" and path.endswith("/pulls") else None
        with self.assertRaises(GitHubError):                           # the push went; the pull request did not open
            pipeline.run()
        self.assertEqual([(op["kind"], op["state"]) for op in self.store.read("operations")],
                         [("PUSH", "CONFIRMED"), ("PR", "INTENT")])
        recorded = self.attempt()
        self.assertEqual(recorded["stage"], "VERIFIED")
        pushed = self.push_file("docs/notes.md", "someone else\n")
        self.fake.faults = None
        self.assertEqual(pipeline.run(), WAITING)
        attempt = self.attempt()
        self.assertEqual((attempt["stage"], attempt["base_sha"]), ("PUBLISHED", recorded["base_sha"]))
        self.assertEqual(self.remote_branches(), sorted([attempt["branch"], "main"]))        # one branch, pushed once
        self.assertEqual(self.remote_git("rev-parse", attempt["branch"]), attempt["commit_sha"])
        self.green(attempt)
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual((self.task()["state"], self.attempt()["state"], self.fake.created(), self.fake.merges),
                         ("COMPLETED", "DONE", 1, 1))
        merged = self.attempt()["merge_sha"]
        self.assertEqual(self.remote_git("rev-parse", merged + "^"), pushed)                  # on top of what was pushed
        self.assertEqual(self.remote_git("show", "main:docs/notes.md"), "someone else")
        self.assertEqual(self.remote_git("show", "main:src/calc.py"), MUL.strip())
        self.assertEqual([v["passed"] for v in self.verdicts()], [True, True])               # and checked there


class AcceptanceTestsOnAMovedBranch(Case):
    autonomy = {"level": "assisted"}
    hidden = {"mul": {"tests": HIDDEN, "canary": CANARY, "behaviors": ["multiplies two integers"],
                      "reference": REFERENCE}}

    def test_the_acceptance_tests_are_run_on_the_moved_branch_too(self):
        pipeline, attempt = self.published()
        self.push_file("docs/notes.md", "someone else\n")
        self.green(attempt)
        before = len(self.spy.seen)
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.task()["state"], "COMPLETED")
        self.assertGreaterEqual(len(self.spy.seen) - before, 4)       # the project's tests, then base, candidate, canary
        self.assertTrue(all(docs == ["notes.md"] for docs, _ in self.spy.seen[before:]))

    def stopped_by_what_arrived(self, path, content):
        pipeline, attempt = self.published()
        pushed = self.push_file(path, content)
        self.green(attempt)
        self.assertEqual(pipeline.run(), IDLE)
        self.blocked_for("the branch moved to %s after the pull request was opened, and the change no longer passes "
                         "there: the branch now has tests/test_acceptance_mul.py, where the acceptance tests were to go"
                         % pushed[:12])
        self.assertEqual((self.fake.merges, self.pull(attempt)["state"], self.sent()), (0, "open", []))
        self.assertEqual([v["passed"] for v in self.verdicts()], [True])         # no verdict for a check never run

    def test_a_path_the_acceptance_tests_were_to_go_to_that_has_arrived_on_the_branch_stops_the_merge(self):
        self.stopped_by_what_arrived("tests/test_acceptance_mul.py", "# the owner's own\n")

    def test_a_directory_where_an_acceptance_test_was_to_go_stops_the_merge_too(self):
        self.stopped_by_what_arrived("tests/test_acceptance_mul.py/keep.txt", "the owner's own\n")
