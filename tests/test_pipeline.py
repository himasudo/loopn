"""End-to-end tests on the mock adapter: approval to merged pull request, and every refusal on the way."""
import unittest

from loopn.adapters import MockAdapter
from loopn.github import GitHubError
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
