"""End-to-end tests on the mock adapter: approval to merged pull request, and every refusal on the way."""
import os
import time
import unittest
from unittest import mock

from loopn.adapters import MockAdapter
from loopn.cli import _progress
from loopn.github import GitHubError, RateLimited
from loopn.pipeline import IDLE, WAITING
from loopn.publish import PublishRefused, publish
from loopn.store import JUDGED, StaleFence

from support import BROKEN, MUL, PipelineCase

GOOD = {"mul": [{"files": {"src/calc.py": MUL}}]}


class HappyPath(PipelineCase):
    def test_approved_task_becomes_a_merged_pull_request(self):
        self.approve()
        pipeline = self.pipeline(GOOD)
        self.assertEqual(pipeline.run(), WAITING)

        attempt = self.attempt()
        self.assertEqual(attempt["stage"], "PUBLISHED")
        commit, branch = attempt["commit_sha"], attempt["branch"]
        base = self.remote_git("rev-parse", "main")
        self.assertEqual(self.remote_branches(), [branch, "main"])
        self.assertEqual(self.remote_git("rev-parse", branch), commit)
        self.assertEqual(self.remote_git("rev-parse", commit + "^"), base)
        self.assertEqual(self.remote_git("rev-parse", commit + "^{tree}"), attempt["tree_sha"])
        self.assertEqual(self.remote_git("diff", "--name-only", base, commit), "src/calc.py")
        pull = self.fake.pulls[attempt["pr_number"]]
        self.assertEqual((pull["head_sha"], pull["base"]), (commit, "main"))
        self.assertIn(self.task()["id"], pull["body"])

        # A green check on some other commit must not count.
        self.fake.set_check("0" * 40, "ci", "success")
        self.assertEqual(pipeline.run(), WAITING)
        self.assertEqual(self.attempt()["stage"], "PUBLISHED")

        self.fake.set_check(commit, "ci", "success")
        self.assertEqual(pipeline.run(), WAITING)
        self.assertEqual(self.attempt()["stage"], "CI_GREEN")
        self.assertEqual(self.task()["state"], "ACTIVE")

        self.fake.merge(attempt["pr_number"])
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.task()["state"], "COMPLETED")
        self.assertEqual(self.attempt()["merge_sha"], commit)
        self.assertEqual(self.fake.created(), 1)
        self.assertFalse((self.home / "work" / attempt["id"]).exists())

    def test_dependent_task_starts_from_the_merged_result(self):
        self.approve([("mul", []), ("double", ["mul"])])
        script = {**GOOD, "double": [{"files": {"src/double.py": "from calc import mul\n"}}]}
        pipeline = self.pipeline(script)
        pipeline.run()
        self.assertEqual(self.adapter.calls, [("mul", 1)])  # dependency not merged yet
        first = self.attempt("mul")
        self.fake.set_check(first["commit_sha"], "ci", "success")
        pipeline.run()
        self.fake.merge(first["pr_number"])
        pipeline.run()
        second = self.attempt("double")
        self.assertEqual(second["base_sha"], first["commit_sha"])
        self.assertEqual(self.remote_git("diff", "--name-only", second["base_sha"], second["commit_sha"]),
                         "src/double.py")
        self.assertEqual(self.fake.created(), 2)

    def test_no_required_checks_goes_straight_to_awaiting_merge(self):
        self.store.change_policy(self.project, {**self.policy, "required_checks": []})
        self.approve()
        self.assertEqual(self.pipeline(GOOD).run(), WAITING)
        self.assertEqual(self.attempt()["stage"], "CI_GREEN")


class Refusals(PipelineCase):
    def refused(self, script, expect, max_attempts=1, paths=("src/**",)):
        self.approve(max_attempts=max_attempts, paths=paths)
        self.assertEqual(self.pipeline(script).run(), IDLE)
        self.assertEqual(self.task()["state"], "BLOCKED")
        self.assertIn(expect, self.task()["reason"])
        self.assertEqual(self.remote_branches(), ["main"])
        self.assertEqual(self.fake.created(), 0)

    def test_failing_tests_are_not_published(self):
        self.refused({"mul": [{"files": {"src/calc.py": BROKEN}}]}, "tests failed")

    def test_agent_cannot_pass_by_editing_the_tests(self):
        gamed = {"src/calc.py": BROKEN, "tests/test_calc.py": "import unittest\n"}
        self.refused({"mul": [{"files": gamed}]}, "protected path: tests/test_calc.py")

    def test_agent_cannot_delete_the_tests(self):
        self.refused({"mul": [{"files": {"src/calc.py": MUL, "tests/test_calc.py": None}}]}, "protected path")

    def test_ci_configuration_is_protected(self):
        self.refused({"mul": [{"files": {"src/calc.py": MUL, ".github/workflows/ci.yml": "on: push\n"}}]},
                     "protected path: .github/workflows/ci.yml")

    def test_protected_paths_are_protected_in_any_letter_case(self):
        # With a scope this wide, a differently cased name is inside it: only the protected check can stop it.
        for path in ("Tests/test_calc.py", ".GitHub/workflows/ci.yml"):
            with self.subTest(path=path):
                self.tearDown()
                self.setUp()
                self.refused({"mul": [{"files": {"src/calc.py": MUL, path: "import unittest\n"}}]},
                             "protected path: " + path, paths=("**",))

    def test_out_of_scope_change(self):
        self.refused({"mul": [{"files": {"src/calc.py": MUL, "setup.py": "import os\n"}}]}, "out of scope: setup.py")

    def test_no_change_at_all(self):
        self.refused({"mul": [{"files": {}}]}, "no changes")

    def test_secret_in_change(self):
        leaked = MUL + '\nTOKEN = "ghp_' + "a" * 36 + '"\n'
        self.refused({"mul": [{"files": {"src/calc.py": leaked}}]}, "possible secret")

    def test_symlink_in_change(self):
        self.refused({"mul": [{"files": {"src/calc.py": MUL}, "symlinks": {"src/passwd": "/etc/passwd"}}]},
                     "symlink not allowed")

    def test_oversized_file(self):
        self.store.change_policy(self.project, {**self.policy, "max_file_bytes": 10})
        self.refused({"mul": [{"files": {"src/calc.py": MUL}}]}, "file too large")

    def test_agent_reported_failure(self):
        self.refused({"mul": [{"status": "failed", "detail": "gave up"}]}, "agent failed gave up")

    def test_an_agent_out_of_quota_makes_the_task_wait_instead_of_blocking_it(self):
        self.approve()
        self.assertEqual(self.pipeline({"mul": [{"status": "quota_exhausted"}]}).run(), WAITING)
        attempt = self.attempt()
        self.assertEqual((self.task()["state"], attempt["state"], attempt["stage"]), ("ACTIVE", "RUNNING", "CLAIMED"))
        self.assertIn("waiting: no agent can implement: mock quota_exhausted", attempt["detail"])
        self.assertEqual(list(self.store.agents_down()), ["mock"])
        self.assertEqual((self.remote_branches(), self.fake.created()), (["main"], 0))

    def test_planted_git_directory_is_ignored(self):
        self.approve()
        planted = {"src/calc.py": MUL, ".git/hooks/pre-commit": "#!/bin/sh\ntouch /tmp/pwned\n",
                   ".git/config": "[core]\n\tfsmonitor = touch /tmp/pwned\n"}
        self.assertEqual(self.pipeline({"mul": [{"files": planted}]}).run(), WAITING)
        attempt = self.attempt()
        names = self.remote_git("ls-tree", "-r", "--name-only", attempt["commit_sha"]).splitlines()
        self.assertFalse([name for name in names if name.startswith(".git/")])

    def test_second_attempt_can_fix_a_failure(self):
        self.approve(max_attempts=2)
        script = {"mul": [{"files": {"src/calc.py": BROKEN}}, {"files": {"src/calc.py": MUL}}]}
        self.assertEqual(self.pipeline(script).run(), WAITING)
        self.assertEqual(self.adapter.calls, [("mul", 1), ("mul", 2)])
        self.assertEqual(self.attempt()["n"], 2)
        self.assertEqual(self.fake.created(), 1)


class Published(PipelineCase):
    def published(self):
        self.approve()
        pipeline = self.pipeline(GOOD)
        pipeline.run()
        return pipeline, self.attempt()


class WaitingForChecks(Published):
    """A check that never appears, or never finishes, cannot hold an attempt for ever. Until it ends, the attempt
    also holds the project's turn to merge."""

    def test_a_check_that_never_appears_ends_the_wait_after_two_hours(self):
        pipeline, attempt = self.published()
        self.now[0] += 119 * 60
        self.assertEqual(pipeline.run(), WAITING)
        self.assertEqual(self.attempt()["stage"], "PUBLISHED")
        self.now[0] += 2 * 60
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.task()["state"], "BLOCKED")
        self.assertEqual(self.task()["reason"], "no result from CI within 120 minutes of the push: "
                         "waiting for check: ci; the pull request is still open")
        self.assertEqual(self.attempt()["state"], "FAILED")
        self.assertEqual(self.fake.pulls[attempt["pr_number"]]["state"], "open")      # left for the owner
        self.assertEqual((self.fake.merges, self.fake.created()), (0, 1))

    def test_a_check_that_keeps_running_ends_the_wait_too(self):
        pipeline, attempt = self.published()
        self.fake.set_check(attempt["commit_sha"], "ci", None, status="in_progress")
        self.now[0] += 119 * 60
        self.assertEqual(pipeline.run(), WAITING)
        self.now[0] += 2 * 60
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.task()["state"], "BLOCKED")
        self.assertIn("check still running: ci", self.task()["reason"])

    def test_a_check_that_passed_late_is_a_pass(self):
        pipeline, attempt = self.published()
        self.now[0] += 10 * 60 * 60
        self.fake.set_check(attempt["commit_sha"], "ci", "success")
        self.assertEqual(pipeline.run(), WAITING)                    # supervised: now it waits for the owner
        self.assertEqual(self.attempt()["stage"], "CI_GREEN")
        self.assertEqual(self.task()["state"], "ACTIVE")

    def test_a_check_that_failed_late_is_a_failure_not_a_timeout(self):
        pipeline, attempt = self.published()
        self.now[0] += 10 * 60 * 60
        self.fake.set_check(attempt["commit_sha"], "ci", "failure")
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.task()["state"], "BLOCKED")
        self.assertIn("concluded failure", self.task()["reason"])
        self.assertNotIn("no result from CI", self.task()["reason"])

    def test_the_wait_is_counted_from_the_push_not_from_when_a_controller_started(self):
        self.published()
        self.now[0] += 100 * 60
        self.assertEqual(self.pipeline(GOOD, owner="controller-b").run(), WAITING)
        self.now[0] += 21 * 60
        self.assertEqual(self.pipeline(GOOD, owner="controller-c").run(), IDLE)
        self.assertEqual(self.task()["state"], "BLOCKED")
        self.assertIn("within 120 minutes", self.task()["reason"])

    def test_the_limit_is_reached_to_the_second(self):
        self.published()
        pipeline = self.pipeline(GOOD)
        self.now[0] += 120 * 60 - 1
        self.assertEqual(pipeline.run(), WAITING)
        self.now[0] += 1
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.task()["state"], "BLOCKED")

    def test_what_counts_is_the_time_since_the_push_not_the_time_the_agent_took(self):
        test = self

        class Slow(MockAdapter):
            def run(self, *args, **kwargs):
                test.now[0] += 3 * 60 * 60                                  # three hours of work
                return super().run(*args, **kwargs)

        self.approve()
        pipeline = self.pipeline(GOOD, adapter=Slow(GOOD))
        pipeline.run()
        self.assertEqual(self.attempt()["stage"], "PUBLISHED")
        self.now[0] += 100 * 60
        self.assertEqual(pipeline.run(), WAITING)
        self.now[0] += 21 * 60
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.task()["state"], "BLOCKED")

    def test_an_attempt_with_no_recorded_push_is_counted_from_when_it_started(self):
        self.now[0] = 500000.0                  # far from zero, so a missing start cannot be taken for the epoch
        pipeline, _ = self.published()
        self.store.db.execute("DELETE FROM events WHERE entity='attempt' AND action='stage' AND detail LIKE '%PUBLISHED%'")
        self.now[0] += 119 * 60
        self.assertEqual(pipeline.run(), WAITING)
        self.now[0] += 2 * 60
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.task()["state"], "BLOCKED")

    def test_the_agent_is_not_charged_for_a_check_that_never_came(self):
        pipeline, _ = self.published()
        self.now[0] += 121 * 60
        pipeline.run()
        self.assertEqual(self.task()["attempts_used"], 0)
        self.assertFalse(self.task()["reason"].startswith(JUDGED))
        self.assertEqual(self.store.agent_outcomes(), {})


class WaitingForChecksWithAttemptsLeft(Published):
    def test_it_is_not_tried_again_because_the_next_attempt_would_wait_the_same_way(self):
        self.approve(max_attempts=2)
        pipeline = self.pipeline(GOOD)
        pipeline.run()
        attempt = self.attempt()
        self.now[0] += 121 * 60
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.task()["state"], "BLOCKED")
        self.assertEqual(len(self.store.read("attempts")), 1)
        self.assertEqual(self.fake.created(), 1)
        self.assertEqual(self.fake.pulls[attempt["pr_number"]]["state"], "open")


class WaitingForChecksWithAShorterLimit(Published):
    ci_timeout_minutes = 5

    def test_the_policy_sets_the_limit(self):
        pipeline, _ = self.published()
        self.now[0] += 4 * 60
        self.assertEqual(pipeline.run(), WAITING)
        self.now[0] += 2 * 60
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.task()["state"], "BLOCKED")
        self.assertIn("within 5 minutes", self.task()["reason"])


class ChangedOnGitHubWhileWaiting(Published):
    """The owner can merge or close the pull request, or push to its branch, while Loopn waits for its check. A check
    that never reports, or one that fails after the merge, says nothing about that, so the pull request is read
    whenever the check has not passed. The subclasses give the state of the check; what Loopn does about the pull
    request does not depend on it."""
    check = None                                  # None: it has not reported; else (conclusion, status)

    def published(self):
        self.approve(max_attempts=2)              # a task wrongly sent to a new attempt would show
        pipeline = self.pipeline(GOOD)
        pipeline.run()
        attempt = self.attempt()
        if self.check:
            self.fake.set_check(attempt["commit_sha"], "ci", self.check[0], status=self.check[1])
        return pipeline, attempt

    def sent(self):
        """What Loopn changed on GitHub after the pull request was opened: a close or a merge."""
        return [(method, path) for method, path in self.fake.requests if method in ("PATCH", "PUT")]

    def kinds(self):
        return sorted(op["kind"] for op in self.store.read("operations"))

    def test_a_merge_made_on_github_is_the_end_of_the_task(self):
        pipeline, attempt = self.published()
        self.fake.merge(attempt["pr_number"])
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual((self.task()["state"], self.attempt()["state"]), ("COMPLETED", "DONE"))
        self.assertEqual(self.attempt()["merge_sha"], self.remote_git("rev-parse", "main"))
        self.assertEqual((self.fake.created(), self.fake.merges, len(self.store.read("attempts"))), (1, 0, 1))
        self.assertEqual(self.sent(), [])
        # Loopn records a merge it finds on GitHub when it is the one that merges; the owner's, in supervised mode, is not its own.
        self.assertEqual(self.kinds(), ["PR", "PUSH"] if self.autonomy["level"] == "supervised" else ["MERGE", "PR", "PUSH"])
        self.assertEqual({op["state"] for op in self.store.read("operations")}, {"CONFIRMED"})

    def test_a_merge_with_no_merge_commit_named_is_recorded_as_the_verified_commit(self):
        pipeline, attempt = self.published()
        self.fake.pulls[attempt["pr_number"]].update(merged=True, state="closed", merge_sha=None)
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual((self.task()["state"], self.attempt()["merge_sha"]), ("COMPLETED", attempt["commit_sha"]))

    def test_a_pull_request_closed_on_github_blocks_the_task_and_is_not_closed_again(self):
        pipeline, attempt = self.published()
        self.fake.close_pr(attempt["pr_number"])
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual((self.task()["state"], self.attempt()["state"]), ("BLOCKED", "FAILED"))
        self.assertEqual(self.task()["reason"], "pull request closed without merge")
        self.assertEqual((self.fake.created(), len(self.store.read("attempts"))), (1, 1))          # not tried again
        self.assertEqual((self.task()["attempts_used"], self.sent()), (1, []))                     # charged, as at CI_GREEN
        self.assertEqual(self.kinds(), ["PR", "PUSH"])

    def test_a_commit_pushed_to_the_branch_blocks_the_task_and_the_pull_request_stays_open(self):
        pipeline, attempt = self.published()
        self.fake.pulls[attempt["pr_number"]]["head_sha"] = "f" * 40
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual((self.task()["state"], self.attempt()["state"]), ("BLOCKED", "FAILED"))
        self.assertEqual(self.task()["reason"], "pull request head changed after verification")
        self.assertEqual(self.fake.pulls[attempt["pr_number"]]["state"], "open")
        self.assertEqual((self.fake.created(), self.fake.merges, len(self.store.read("attempts"))), (1, 0, 1))
        self.assertEqual((self.task()["attempts_used"], self.sent()), (1, []))

    def test_what_was_merged_after_a_push_is_not_taken_for_the_verified_work(self):
        pipeline, attempt = self.published()
        self.fake.pulls[attempt["pr_number"]].update(head_sha="f" * 40, merged=True, state="closed", merge_sha="f" * 40)
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual((self.task()["state"], self.task()["reason"]),
                         ("BLOCKED", "pull request head changed after verification"))
        self.assertEqual(self.kinds(), ["PR", "PUSH"])

    def test_a_merge_made_on_github_after_the_limit_is_still_the_end_of_the_task_not_a_timeout(self):
        pipeline, attempt = self.published()
        self.now[0] += 3 * 60 * 60                                   # well past the limit
        self.fake.merge(attempt["pr_number"])
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual((self.task()["state"], self.attempt()["state"]), ("COMPLETED", "DONE"))

    def test_a_pull_request_closed_on_github_after_the_limit_is_reported_as_closed_not_as_a_timeout(self):
        pipeline, attempt = self.published()
        self.now[0] += 3 * 60 * 60
        self.fake.close_pr(attempt["pr_number"])
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.task()["reason"], "pull request closed without merge")

    def test_a_pull_request_nobody_touched_goes_on_as_the_check_says(self):
        pipeline, attempt = self.published()
        self.assertEqual(pipeline.run(), WAITING)
        self.assertEqual((self.attempt()["stage"], self.task()["state"]), ("PUBLISHED", "ACTIVE"))
        self.assertEqual((self.sent(), self.fake.pulls[attempt["pr_number"]]["state"]), ([], "open"))


class ChangedOnGitHubWhileACheckRuns(ChangedOnGitHubWhileWaiting):
    check = (None, "in_progress")


class ChangedOnGitHubAfterACheckFailed(ChangedOnGitHubWhileWaiting):
    check = ("failure", "completed")

    def test_a_pull_request_nobody_touched_goes_on_as_the_check_says(self):
        pipeline, attempt = self.published()
        pipeline.run()
        first = self.store.read("attempts")[0]
        self.assertEqual(first["state"], "FAILED")
        self.assertIn("concluded failure", first["detail"])
        self.assertEqual(self.fake.pulls[attempt["pr_number"]]["state"], "closed")         # sent back: closed here
        self.assertEqual([method for method, path in self.sent()], ["PATCH"])
        self.assertIn("CLOSE", self.kinds())

    def test_a_pull_request_closed_here_before_the_controller_died_is_not_mistaken_for_one_closed_by_someone_else(self):
        class Died(BaseException):
            pass

        pipeline, attempt = self.published()
        with mock.patch.object(self.store, "fail", side_effect=Died()):
            with self.assertRaises(Died):
                pipeline.tick()
        self.assertEqual(self.fake.pulls[attempt["pr_number"]]["state"], "closed")         # closed, attempt not yet ended
        self.assertEqual(self.attempt()["state"], "RUNNING")
        self.now[0] += 1000                                                                # its lease runs out
        self.pipeline(GOOD, owner="controller-b").run()
        first = self.store.read("attempts")[0]
        self.assertEqual(first["state"], "FAILED")
        self.assertIn("concluded failure", first["detail"])                # sent back for the check, as it was going to be
        self.assertEqual([method for method, path in self.sent()], ["PATCH"])     # closed once, by the one that died


class ChangedOnGitHubWhenLoopnMerges(ChangedOnGitHubWhileWaiting):
    autonomy = {"level": "assisted"}


class ChangedOnGitHubWhenLoopnMergesAfterACheckFailed(ChangedOnGitHubAfterACheckFailed):
    autonomy = {"level": "assisted"}


class ReadingThePullRequestWhileWaiting(Published):
    """The pull request is read while the check has not passed, and not once more by the poll that sees it pass:
    the stage that follows reads it itself."""

    def reads(self):
        """(check-run reads, pull request reads) so far."""
        gets = [path for method, path in self.fake.requests if method == "GET"]
        return sum("/check-runs" in path for path in gets), sum(path.endswith("/pulls/1") for path in gets)

    def test_one_read_for_each_poll_that_has_no_result_and_none_for_the_one_that_does(self):
        pipeline, attempt = self.published()
        before = self.reads()
        self.assertEqual(before[0], before[1])                       # each poll so far had no result: one read each
        self.assertEqual(pipeline.tick(), WAITING)
        self.assertEqual(self.reads(), (before[0] + 1, before[1] + 1))
        self.fake.set_check(attempt["commit_sha"], "ci", "success")
        before = self.reads()
        self.assertEqual(pipeline.tick(), WAITING)                   # supervised: CI_GREEN, waiting for the owner
        self.assertEqual(self.attempt()["stage"], "CI_GREEN")
        self.assertEqual(self.reads(), (before[0] + 1, before[1] + 1))    # CI_GREEN's own read, not PUBLISHED's as well


class RateLimitedByGitHub(Published):
    """GitHub says to slow down. The request did nothing and the task is not at fault: the attempt waits for the
    time GitHub gives, says so, and goes on from the same stage, after a restart too."""
    autonomy = {"level": "assisted"}              # Loopn merges, so the merge can be refused too

    def refuse(self, method, ending, wait=600, code=429):
        """Until lifted, requests of this kind are refused for the rate limit."""
        self.fake.limits = lambda m, path: ((code, {"Retry-After": str(wait)}, "slow down")
                                            if m == method and path.split("?")[0].endswith(ending) else None)

    def sent(self):
        return len(self.fake.requests) + len(self.fake.limited)

    def waits(self, note="waiting: GitHub rate limit, retrying at 00:26 UTC", stage="VERIFIED", until=1600.0):
        attempt = self.attempt()
        self.assertEqual((attempt["state"], attempt["stage"]), ("RUNNING", stage))
        self.assertEqual(attempt["detail"], note)
        self.assertEqual(attempt["lease_until"], until)
        self.assertEqual((self.task()["state"], self.task()["attempts_used"]), ("ACTIVE", 1))   # the one attempt, still
        self.assertEqual([row["state"] for row in self.store.read("attempts")], ["RUNNING"])
        self.assertEqual(self.store.agent_outcomes(), {})

    def test_a_pull_request_refused_for_the_rate_limit_is_opened_when_the_wait_is_over(self):
        self.approve()
        pipeline = self.pipeline(GOOD)
        self.refuse("POST", "/pulls")
        self.assertEqual(pipeline.run(), WAITING)
        self.waits()
        self.assertEqual((self.fake.created(), self.fake.limited), (0, [("POST", "/repos/acme/calc/pulls")]))
        sent = self.sent()
        self.now[0] += 599
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.sent(), sent)                          # nothing goes out before GitHub's time is up
        self.fake.limits = None
        self.now[0] += 1
        self.assertEqual(pipeline.run(), WAITING)                    # opened; now it waits for the check
        attempt = self.attempt()
        self.assertEqual((attempt["stage"], self.fake.created()), ("PUBLISHED", 1))
        self.fake.set_check(attempt["commit_sha"], "ci", "success")
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.task()["state"], "COMPLETED")
        self.assertEqual((self.fake.merges, self.fake.created(), len(self.store.read("attempts"))), (1, 1, 1))

    def test_a_read_of_the_check_runs_is_refused_and_the_wait_for_CI_goes_on(self):
        pipeline, attempt = self.published()
        self.refuse("GET", "/check-runs", wait=300)
        self.now[0] += 60
        self.assertEqual(pipeline.run(), WAITING)
        self.waits(stage="PUBLISHED", until=1360.0, note="waiting: GitHub rate limit, retrying at 00:22 UTC")
        self.fake.limits = None
        self.fake.set_check(attempt["commit_sha"], "ci", "success")
        self.now[0] += 300
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.task()["state"], "COMPLETED")
        self.assertEqual((self.fake.merges, self.fake.created()), (1, 1))

    def test_a_read_of_the_pull_request_while_the_check_is_pending_is_refused_and_the_wait_goes_on(self):
        pipeline, attempt = self.published()
        self.refuse("GET", "/pulls/%d" % attempt["pr_number"], wait=300)
        self.now[0] += 60
        self.assertEqual(pipeline.run(), WAITING)
        self.waits(stage="PUBLISHED", until=1360.0, note="waiting: GitHub rate limit, retrying at 00:22 UTC")
        self.assertEqual(self.fake.limited, [("GET", "/repos/acme/calc/pulls/%d" % attempt["pr_number"])])
        self.fake.limits = None
        self.fake.set_check(attempt["commit_sha"], "ci", "success")
        self.now[0] += 300
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.task()["state"], "COMPLETED")
        self.assertEqual((self.fake.merges, self.fake.created()), (1, 1))

    def test_a_merge_refused_for_the_rate_limit_is_made_once_when_the_wait_is_over(self):
        pipeline, attempt = self.published()
        self.fake.set_check(attempt["commit_sha"], "ci", "success")
        self.refuse("PUT", "/merge", wait=1800)
        self.assertEqual(pipeline.run(), WAITING)
        self.waits(stage="CI_GREEN", until=2800.0, note="waiting: GitHub rate limit, retrying at 00:46 UTC")
        self.assertEqual((self.fake.merges, self.fake.limited), (0, [("PUT", "/repos/acme/calc/pulls/%d/merge" % attempt["pr_number"])]))
        operation = next(op for op in self.store.read("operations") if op["kind"] == "MERGE")
        self.assertEqual(operation["state"], "INTENT")               # recorded before it was sent, not confirmed
        self.fake.limits = None
        self.now[0] += 1800
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.task()["state"], "COMPLETED")
        self.assertEqual(self.fake.merges, 1)
        self.assertEqual([op["state"] for op in self.store.read("operations") if op["kind"] == "MERGE"], ["CONFIRMED"])

    def test_a_restart_during_the_wait_does_not_send_early_and_carries_on_after_it(self):
        self.approve()
        self.refuse("POST", "/pulls", wait=900)
        self.assertEqual(self.pipeline(GOOD).run(), WAITING)
        self.fake.limits = None
        self.now[0] += 899
        sent = self.sent()
        self.assertEqual(self.pipeline(GOOD, owner="controller-b").run(), IDLE)
        self.assertEqual(self.sent(), sent)
        self.now[0] += 1
        self.assertEqual(self.pipeline(GOOD, owner="controller-c").run(), WAITING)
        self.assertEqual((self.attempt()["stage"], self.fake.created()), ("PUBLISHED", 1))

    def test_the_wait_is_what_GitHub_said_within_a_second_and_an_hour(self):
        for wait, held in ((5, 5), (1800, 1800), (99999, 3600), (0, 1)):
            with self.subTest(wait=wait):
                self.tearDown()
                self.setUp()
                self.approve()
                self.refuse("POST", "/pulls", wait=wait)
                self.pipeline(GOOD).run()
                self.assertEqual(self.attempt()["lease_until"], 1000.0 + held)

    def test_the_time_in_the_note_is_UTC_whatever_the_zone_of_the_machine(self):
        self.approve()
        self.refuse("POST", "/pulls", wait=3600)
        self.addCleanup(time.tzset)                                  # after the zone below is put back
        with mock.patch.dict(os.environ, {"TZ": "Asia/Kolkata"}):
            time.tzset()
            self.pipeline(GOOD).run()
        self.assertEqual(self.attempt()["detail"], "waiting: GitHub rate limit, retrying at 01:16 UTC")

    def test_a_wait_noted_by_a_controller_that_lost_the_attempt_changes_nothing(self):
        pipeline, attempt = self.published()
        self.now[0] += 1
        taken = self.store.claim("controller-b")                      # the lease had run out: a higher fence now
        self.assertGreater(taken["fence"], attempt["fence"])
        with mock.patch.object(pipeline, "_drive", side_effect=RateLimited(429, 600, "slow down")):
            self.assertEqual(pipeline._attempt(attempt["id"], attempt["fence"]), WAITING)
        self.assertNotIn("rate limit", self.attempt()["detail"] or "")
        self.assertEqual(self.attempt()["fence"], taken["fence"])

    def test_a_403_that_says_it_is_a_rate_limit_is_waited_for_too(self):
        self.approve()
        self.fake.limits = lambda m, path: ((403, {}, "You have exceeded a secondary rate limit.")
                                            if m == "POST" else None)
        self.assertEqual(self.pipeline(GOOD).run(), WAITING)
        self.waits(note="waiting: GitHub rate limit, retrying at 00:17 UTC", until=1060.0)

    def test_a_403_for_permission_is_not_waited_for(self):
        self.approve()
        self.fake.limits = lambda m, path: (403, {}, "Resource not accessible by personal access token") if m == "POST" else None
        pipeline = self.pipeline(GOOD)
        with self.assertRaises(GitHubError):
            pipeline.run()
        self.assertNotIn("rate limit", (self.attempt()["detail"] or ""))

    def test_one_request_goes_out_each_time_the_wait_is_over_however_long_the_limit_lasts(self):
        self.approve()
        pipeline = self.pipeline(GOOD)
        self.refuse("POST", "/pulls", wait=300)
        for round_ in range(1, 7):
            self.assertEqual(pipeline.run(), WAITING)
            self.assertEqual(pipeline.run(), IDLE)
            self.assertEqual(len(self.fake.limited), round_)
            self.now[0] += 300
        self.assertEqual((self.attempt()["state"], self.task()["attempts_used"], self.fake.created()), ("RUNNING", 1, 0))

    def test_the_progress_line_tells_a_wait_for_github_from_one_for_an_agent_and_from_none(self):
        pipeline, attempt = self.published()
        pr = attempt["pr_number"]
        self.assertEqual(_progress(self.store), "mul PUBLISHED pr#%d; 0/1 tasks merged" % pr)     # waiting for CI is not a wait
        self.refuse("GET", "/check-runs")
        pipeline.run()
        self.assertEqual(_progress(self.store), "mul PUBLISHED pr#%d (waiting for GitHub); 0/1 tasks merged" % pr)
        self.store.release(attempt["id"], self.attempt()["fence"], detail="waiting: no agent can implement: x")
        self.assertEqual(_progress(self.store), "mul PUBLISHED pr#%d (waiting for an agent); 0/1 tasks merged" % pr)


class RateLimitedWhileTheOwnerDecides(Published):
    """Supervised: after the checks the attempt waits for the owner to merge, and reads the pull request to see."""

    def test_the_note_of_the_wait_goes_when_the_attempt_runs_again(self):
        pipeline, attempt = self.published()
        self.fake.set_check(attempt["commit_sha"], "ci", "success")
        self.assertEqual(pipeline.run(), WAITING)
        self.assertEqual(self.attempt()["stage"], "CI_GREEN")
        self.fake.limits = lambda m, path: (429, {"Retry-After": "120"}, "slow down") if m == "GET" and "/pulls/" in path else None
        self.assertEqual(pipeline.run(), WAITING)
        self.assertEqual(self.attempt()["detail"], "waiting: GitHub rate limit, retrying at 00:18 UTC")
        self.fake.limits = None
        self.now[0] += 120
        self.assertEqual(pipeline.run(), WAITING)                    # still the owner's to merge
        self.assertEqual((self.attempt()["stage"], self.attempt()["detail"]), ("CI_GREEN", None))

    def test_what_the_attempt_said_about_its_agent_stays_through_the_wait(self):
        pipeline, attempt = self.published()
        self.fake.set_check(attempt["commit_sha"], "ci", "success")
        pipeline.run()
        why = "outcomes: mock, 0 of 0 judged attempts merged; only agent available"
        self.store.db.execute("UPDATE attempts SET detail=? WHERE id=?", (why, attempt["id"]))
        self.fake.limits = lambda m, path: (429, {"Retry-After": "120"}, "slow down") if m == "GET" and "/pulls/" in path else None
        pipeline.run()
        self.assertEqual(self.attempt()["detail"], "waiting: GitHub rate limit, retrying at 00:18 UTC | " + why)
        self.fake.limits = None
        self.now[0] += 120
        pipeline.run()
        self.assertEqual(self.attempt()["detail"], why)
        self.fake.merge(attempt["pr_number"])
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.task()["state"], "COMPLETED")


class AfterPublication(PipelineCase):
    def published(self):
        self.approve()
        pipeline = self.pipeline(GOOD)
        pipeline.run()
        return pipeline, self.attempt()

    def test_failed_check_blocks_the_task(self):
        pipeline, attempt = self.published()
        self.fake.set_check(attempt["commit_sha"], "ci", "failure")
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.task()["state"], "BLOCKED")
        self.assertIn("concluded failure", self.task()["reason"])

    def test_skipped_required_check_is_not_a_pass(self):
        pipeline, attempt = self.published()
        self.fake.set_check(attempt["commit_sha"], "ci", "skipped")
        pipeline.run()
        self.assertEqual(self.task()["state"], "BLOCKED")

    def test_running_check_keeps_waiting(self):
        pipeline, attempt = self.published()
        self.fake.set_check(attempt["commit_sha"], "ci", None, status="in_progress")
        self.assertEqual(pipeline.run(), WAITING)
        self.assertEqual(self.attempt()["stage"], "PUBLISHED")

    def test_pull_request_closed_without_merge(self):
        pipeline, attempt = self.published()
        self.fake.set_check(attempt["commit_sha"], "ci", "success")
        self.fake.close_pr(attempt["pr_number"])
        pipeline.run()
        self.assertEqual(self.task()["state"], "BLOCKED")
        self.assertIn("closed without merge", self.task()["reason"])

    def test_commit_added_to_the_branch_after_verification_blocks_completion(self):
        pipeline, attempt = self.published()
        self.fake.set_check(attempt["commit_sha"], "ci", "success")
        # Someone pushed another commit to the PR branch, and that is what got merged.
        self.fake.pulls[attempt["pr_number"]].update(head_sha="f" * 40, merged=True, state="closed",
                                                      merge_sha="f" * 40)
        pipeline.run()
        self.assertEqual(self.task()["state"], "BLOCKED")
        self.assertIn("head changed", self.task()["reason"])

    def test_cancel_while_waiting(self):
        pipeline, attempt = self.published()
        self.assertEqual(self.store.cancel(self.task()["id"]), "STOPPING")
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.task()["state"], "CANCELLED")


class Recovery(PipelineCase):
    def test_lost_response_to_pr_creation_does_not_create_a_second_pr(self):
        self.approve()
        pipeline = self.pipeline(GOOD)
        self.fake.lose_response.add("POST pulls")
        with self.assertRaises(GitHubError):
            pipeline.run()
        self.assertEqual(self.attempt()["stage"], "VERIFIED")
        self.assertEqual(len(self.fake.pulls), 1)
        self.assertEqual(pipeline.run(), WAITING)
        self.assertEqual(self.attempt()["stage"], "PUBLISHED")
        self.assertEqual(self.attempt()["pr_number"], 1)
        self.assertEqual(self.fake.created(), 1)
        self.assertEqual(len(self.remote_branches()), 2)

    def test_publishing_twice_gives_the_same_commit_and_pull_request(self):
        self.approve()
        pipeline = self.pipeline(GOOD)
        pipeline.run()
        attempt = self.attempt()
        again = self.store.claim("controller-a")
        result = publish(self.store, pipeline.repo(self.project), pipeline.github,
                         again["id"], again["fence"])
        self.assertEqual(result, (attempt["commit_sha"], attempt["branch"], attempt["pr_number"]))
        self.assertEqual(self.fake.created(), 1)

    def test_controller_that_died_mid_agent_is_replaced(self):
        self.approve()

        class Died(BaseException):
            pass

        first = self.pipeline(GOOD, owner="controller-a")
        original = self.adapter.run

        def run_then_die(workspace, **kw):
            original(workspace, **kw)
            raise Died()

        self.adapter.run = run_then_die
        with self.assertRaises(Died):
            first.tick()
        dead = self.attempt()
        self.assertEqual((dead["state"], dead["stage"]), ("RUNNING", "WORKSPACE"))

        second = self.pipeline(GOOD, owner="controller-b")
        self.assertEqual(second.tick(), IDLE)          # lease still live: nobody may take it
        self.now[0] += 121
        self.assertEqual(second.run(), WAITING)        # taken over with a new fence, agent re-run cleanly
        resumed = self.attempt()
        self.assertEqual(resumed["id"], dead["id"])
        self.assertGreater(resumed["fence"], dead["fence"])
        self.assertEqual(resumed["stage"], "PUBLISHED")
        with self.assertRaises(StaleFence):             # the dead controller's fence can no longer write
            self.store.advance(dead["id"], dead["fence"], "FROZEN", tree_sha="0" * 40)
        self.assertEqual(self.fake.created(), 1)

    def test_a_workspace_left_by_a_death_after_the_tree_was_frozen_is_removed_when_a_controller_starts(self):
        # The stage is recorded first and the directory removed after it. A controller that dies in between leaves the
        # directory, and an attempt that is already past that stage never goes back to remove it.
        self.approve()

        class Died(BaseException):
            pass

        first = self.pipeline(GOOD, owner="controller-a")
        cleanup, calls = first._cleanup, []

        def die_after_freezing(attempt_id):
            calls.append(attempt_id)
            if len(calls) == 2:               # the first call clears the way for the agent, the second follows FROZEN
                raise Died()
            cleanup(attempt_id)

        first._cleanup = die_after_freezing
        with self.assertRaises(Died):
            first.tick()
        dead = self.attempt()
        self.assertEqual((dead["state"], dead["stage"]), ("RUNNING", "FROZEN"))
        work = self.home / "work"
        self.assertEqual([path.name for path in work.iterdir()], [dead["id"]])

        second = self.pipeline(GOOD, owner="controller-b")
        self.assertFalse(work.exists())                      # gone as soon as a controller starts
        self.now[0] += 121
        self.assertEqual(second.run(), WAITING)
        self.assertEqual(self.attempt()["stage"], "PUBLISHED")
        self.assertEqual(self.fake.created(), 1)
        self.assertFalse(work.exists())

    def test_tree_that_was_not_the_one_verified_is_never_published(self):
        self.approve()
        pipeline = self.pipeline(GOOD)
        attempt = self.store.claim("controller-a")
        ctx = self.store.context(attempt["id"])
        repo = pipeline.repo(self.project)
        base = repo.fetch(str(self.remote), "main")
        other_tree = repo.tree_of(base)
        self.store.advance(attempt["id"], attempt["fence"], "WORKSPACE", base_sha=base, adapter="mock")
        self.store.advance(attempt["id"], attempt["fence"], "FROZEN", tree_sha="1" * 40)
        self.store.save_verdict(attempt["id"], base_sha=base, tree_sha="1" * 40, command_hash="c",
                                policy_hash=ctx["policy_hash"], passed=True, reason="ok", output="")
        # A passing verdict exists for another tree and another command; this tree has none.
        self.store.advance(attempt["id"], attempt["fence"], "VERIFIED", tree_sha=other_tree)
        with self.assertRaises(PublishRefused):
            publish(self.store, repo, pipeline.github, attempt["id"], attempt["fence"])
        self.assertEqual(self.remote_branches(), ["main"])
        self.assertEqual(self.fake.created(), 0)


if __name__ == "__main__":
    unittest.main()
