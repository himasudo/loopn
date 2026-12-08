"""Taking up a task Loopn blocked: the pull request it left is carried on, or a new attempt is made."""
import json
import re
import unittest

from loopn import Store
from loopn.pipeline import IDLE, WAITING

from support import BROKEN, MUL, CliCase, PipelineCase, manifest

GOAL = "add multiplication"
GOOD = {"mul": [{"files": {"src/calc.py": MUL}}]}
REFUSAL = "At least 1 approving review is required by reviewers with write access."
AUTONOMOUS = {"level": "autonomous", "paths": ["src/**"], "max_tasks": 3}


class Retried(PipelineCase):
    autonomy = {**AUTONOMOUS, "max_replans": 0}       # the owner takes the task up; Loopn does not plan around it

    def retry(self, **options):
        return self.store.retry(self.task()["id"], **options)

    def states(self):
        return self.task()["state"], self.goal()["state"]


class AfterTheLimitOnCI(Retried):
    """The checks did not report within the limit: Loopn stopped waiting and left the pull request open."""
    plans = {GOAL: manifest(max_attempts=1)}
    ci_timeout_minutes = 5

    def blocked(self):
        self.store.add_goal(self.project, GOAL)
        pipeline = self.pipeline(GOOD)
        self.assertEqual(pipeline.run(), WAITING)
        self.now[0] += 6 * 60
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.states(), ("BLOCKED", "BLOCKED"))
        self.assertTrue(self.goal()["reason"].startswith("task mul: no result from CI within 5 minutes"))
        return pipeline

    def test_the_pull_request_goes_on_and_is_merged_when_the_checks_report(self):
        pipeline = self.blocked()
        pull = self.attempt()["pr_number"]
        self.assertEqual(self.retry(), {"how": "resumed", "n": 1, "of": 1, "stage": "PUBLISHED", "pr": pull, "goal": GOAL})
        self.assertEqual(self.states(), ("ACTIVE", "RUNNING"))
        self.assertEqual(pipeline.run(), WAITING)                    # no check yet, and the limit counts from the retry
        self.assertEqual(self.task()["state"], "ACTIVE")
        self.fake.set_check(self.attempt()["commit_sha"], "ci", "success")
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.states(), ("COMPLETED", "DONE"))
        self.assertEqual((self.fake.created(), self.fake.merges, len(self.store.read("attempts"))), (1, 1, 1))
        self.assertTrue(self.fake.pulls[pull]["merged"])
        self.assertEqual({op["state"] for op in self.store.read("operations")}, {"CONFIRMED"})
        self.assertEqual(self.adapter.calls, [("mul", 1)])           # the agent did not work again

    def test_the_limit_counts_again_from_each_retry(self):
        pipeline = self.blocked()
        self.retry()
        self.now[0] += 4 * 60
        self.assertEqual(pipeline.run(), WAITING)                    # ten minutes after the push, four after the retry
        self.now[0] += 2 * 60
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.states(), ("BLOCKED", "BLOCKED"))
        self.assertIn("within 5 minutes", self.task()["reason"])
        self.assertEqual((self.attempt()["n"], self.attempt()["state"]), (1, "FAILED"))
        self.assertEqual(self.retry()["how"], "resumed")             # and it can be taken up again
        self.assertEqual(self.task()["state"], "ACTIVE")
        self.assertEqual(self.fake.created(), 1)

    def test_a_new_attempt_opens_its_own_pull_request_and_leaves_the_old_one_open(self):
        pipeline = self.blocked()
        first = self.attempt()
        self.now[0] += 60                                            # so the new commit is not the old one
        self.assertEqual(self.retry(new_attempt=True), {"how": "queued", "n": 2, "of": 2, "stage": None, "pr": None,
                                                        "left_open": first["pr_number"], "goal": GOAL})
        self.assertEqual(self.states(), ("QUEUED", "RUNNING"))
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        attempts = self.store.read("attempts")
        self.assertEqual([(a["n"], a["state"]) for a in attempts], [(1, "FAILED"), (2, "DONE")])
        second = attempts[-1]
        self.assertTrue(first["branch"].endswith("-1") and second["branch"].endswith("-2"))
        self.assertEqual(self.fake.pulls[first["pr_number"]]["state"], "open")      # the owner's to close
        self.assertTrue(self.fake.pulls[second["pr_number"]]["merged"])
        self.assertIn("| Attempt | 2 of 2 |", self.fake.pulls[second["pr_number"]]["body"])
        self.assertEqual((self.fake.created(), self.fake.merges), (2, 1))
        self.assertEqual(self.states(), ("COMPLETED", "DONE"))
        self.assertEqual(self.adapter.calls, [("mul", 1), ("mul", 2)])

    def test_a_merge_the_owner_made_by_hand_while_the_check_never_reported_is_noticed_at_once(self):
        pipeline = self.blocked()
        self.fake.merge(1)                                           # in the browser, after Loopn stopped waiting
        self.retry()
        self.assertEqual(pipeline.run(), IDLE)                       # not waiting for a check that will not come
        self.assertEqual(self.states(), ("COMPLETED", "DONE"))
        self.assertEqual((self.fake.merges, self.fake.created(), len(self.store.read("attempts"))), (0, 1, 1))
        self.assertEqual(self.attempt()["merge_sha"], self.remote_git("rev-parse", "main"))
        self.assertEqual({op["state"] for op in self.store.read("operations")}, {"CONFIRMED"})
        self.assertEqual(self.adapter.calls, [("mul", 1)])

    def test_a_pull_request_the_owner_closed_by_hand_is_blocked_again_with_that_reason_and_then_gets_a_new_attempt(self):
        pipeline = self.blocked()
        self.fake.close_pr(1)
        self.assertEqual(self.retry()["how"], "resumed")             # it stopped for the limit, so it is taken up
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.states(), ("BLOCKED", "BLOCKED"))
        self.assertEqual(self.task()["reason"], "pull request closed without merge")
        self.assertEqual((self.fake.created(), len(self.store.read("attempts"))), (1, 1))
        self.now[0] += 60
        self.assertEqual(self.retry(), {"how": "queued", "n": 2, "of": 2, "stage": None, "pr": None,
                                        "left_open": None, "goal": GOAL})
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual(self.states(), ("COMPLETED", "DONE"))
        self.assertEqual((self.fake.created(), self.fake.merges), (2, 1))


class AfterGitHubRefusedTheMerge(Retried):
    plans = {GOAL: manifest(max_attempts=1)}

    def refused(self):
        self.store.add_goal(self.project, GOAL)
        pipeline = self.pipeline(GOOD)
        self.assertEqual(pipeline.run(), WAITING)
        self.fake.set_check(self.attempt()["commit_sha"], "ci", "success")
        self.fake.refuse_merge = REFUSAL
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.states(), ("BLOCKED", "BLOCKED"))
        self.assertEqual(self.task()["reason"], "GitHub refused the merge (405): " + REFUSAL)
        self.assertEqual((self.attempt()["stage"], self.attempt()["state"]), ("CI_GREEN", "FAILED"))
        self.assertEqual((self.fake.pulls[1]["state"], self.fake.merges), ("open", 0))
        return pipeline

    def test_the_merge_is_made_once_the_owner_has_changed_what_github_wanted(self):
        pipeline = self.refused()
        self.fake.refuse_merge = False                               # the review was given
        self.assertEqual(self.retry(), {"how": "resumed", "n": 1, "of": 1, "stage": "CI_GREEN", "pr": 1, "goal": GOAL})
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.states(), ("COMPLETED", "DONE"))
        self.assertEqual((self.fake.created(), self.fake.merges, len(self.store.read("attempts"))), (1, 1, 1))
        self.assertEqual(sorted(op["kind"] for op in self.store.read("operations")), ["MERGE", "PR", "PUSH"])
        self.assertEqual({op["state"] for op in self.store.read("operations")}, {"CONFIRMED"})
        self.assertEqual(self.remote_git("rev-parse", "main"), self.attempt()["commit_sha"])
        self.assertEqual(self.adapter.calls, [("mul", 1)])

    def test_a_merge_the_owner_made_on_github_is_taken_as_it_is(self):
        pipeline = self.refused()
        self.fake.merge(1)                                           # by hand, in the browser
        self.retry()
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.states(), ("COMPLETED", "DONE"))
        self.assertEqual((self.fake.merges, self.fake.created()), (0, 1))     # Loopn merged nothing itself
        self.assertEqual(self.attempt()["merge_sha"], self.remote_git("rev-parse", "main"))
        self.assertEqual({op["state"] for op in self.store.read("operations")}, {"CONFIRMED"})

    def test_a_merge_that_is_still_refused_blocks_the_task_again_with_the_same_pull_request(self):
        pipeline = self.refused()
        self.retry()
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.states(), ("BLOCKED", "BLOCKED"))
        self.assertEqual(self.task()["reason"], "GitHub refused the merge (405): " + REFUSAL)
        self.assertEqual((self.fake.pulls[1]["state"], self.fake.merges, self.fake.created()), ("open", 0, 1))
        self.assertEqual(len(self.store.read("attempts")), 1)
        self.fake.refuse_merge = False
        self.retry()
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.states(), ("COMPLETED", "DONE"))
        self.assertEqual(self.fake.merges, 1)

    def test_a_pull_request_changed_after_it_was_verified_is_not_merged_and_needs_a_new_attempt(self):
        pipeline = self.refused()
        self.fake.pulls[1]["head_sha"] = "f" * 40                    # someone pushed to the pull request's branch
        self.fake.refuse_merge = False
        self.assertEqual(self.retry()["how"], "resumed")             # it stopped for the refusal, so it is taken up
        self.assertEqual(pipeline.run(), IDLE)                       # and then the branch is not what was verified
        self.assertEqual(self.task()["reason"], "pull request head changed after verification")
        self.assertEqual((self.states(), self.fake.merges), (("BLOCKED", "BLOCKED"), 0))
        self.now[0] += 60
        done = self.retry()
        self.assertEqual((done["how"], done["n"], done["of"], done["left_open"]), ("queued", 2, 2, 1))
        self.assertEqual(self.states(), ("QUEUED", "RUNNING"))
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual((self.states(), self.fake.merges, self.fake.created()), (("COMPLETED", "DONE"), 1, 2))


class AfterTheAttemptsWereUsedUp(Retried):
    plans = {GOAL: manifest(max_attempts=2)}

    def test_one_more_attempt_is_made_and_merged(self):
        self.store.add_goal(self.project, GOAL)
        pipeline = self.pipeline({"mul": [{"files": {"src/calc.py": BROKEN}}, {"files": {"src/calc.py": BROKEN}},
                                          {"files": {"src/calc.py": MUL}}]})
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual((self.task()["state"], self.task()["attempts_used"], self.goal()["state"]),
                         ("BLOCKED", 2, "BLOCKED"))
        self.assertEqual(self.adapter.calls, [("mul", 1), ("mul", 2)])
        self.assertEqual(self.fake.created(), 0)
        self.assertEqual(self.retry(), {"how": "queued", "n": 3, "of": 3, "stage": None, "pr": None, "left_open": None,
                                        "goal": GOAL})
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual(self.adapter.calls, [("mul", 1), ("mul", 2), ("mul", 3)])
        self.assertEqual(self.states(), ("COMPLETED", "DONE"))
        last = self.attempt()
        self.assertEqual(last["n"], 3)
        self.assertTrue(last["branch"].endswith("-3"))
        self.assertIn("| Attempt | 3 of 3 |", self.fake.pulls[last["pr_number"]]["body"])
        self.assertEqual((self.fake.created(), self.fake.merges), (1, 1))
        self.assertEqual(self.adapter.feedback[2]["attempt"], 2)     # the new attempt is told what the last one got wrong
        self.assertTrue(self.adapter.feedback[2]["reason"].startswith("verification: "))

    def test_each_retry_after_a_failure_gives_one_more_attempt(self):
        self.store.add_goal(self.project, GOAL)
        pipeline = self.pipeline({"mul": [{"files": {"src/calc.py": BROKEN}}]})
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual(self.retry()["of"], 3)
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual((self.task()["state"], self.task()["attempts_used"]), ("BLOCKED", 3))
        self.assertEqual(self.retry()["of"], 4)
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual((self.task()["state"], self.task()["attempts_used"], self.goal()["state"]), ("BLOCKED", 4, "BLOCKED"))
        self.assertEqual(self.adapter.calls, [("mul", n) for n in (1, 2, 3, 4)])
        self.assertEqual((self.fake.created(), self.fake.merges), (0, 0))


class AfterCIFailedOnEveryAttempt(Retried):
    plans = {GOAL: manifest(max_attempts=2)}

    def failed(self):
        self.store.add_goal(self.project, GOAL)
        pipeline = self.pipeline(GOOD)
        self.assertEqual(self.run_with_ci(pipeline, conclusion="failure"), IDLE)
        self.assertEqual(self.states(), ("BLOCKED", "BLOCKED"))
        self.assertTrue(self.task()["reason"].startswith("CI on "))
        self.assertEqual([self.fake.pulls[n]["state"] for n in (1, 2)], ["closed", "open"])    # the last one is the owner's
        self.assertEqual((self.fake.created(), self.fake.merges), (2, 0))
        return pipeline

    def test_a_new_attempt_has_its_own_pull_request_and_the_last_one_stays_open(self):
        pipeline = self.failed()
        self.now[0] += 60
        self.assertEqual(self.retry(new_attempt=True), {"how": "queued", "n": 3, "of": 3, "stage": None, "pr": None,
                                                        "left_open": 2, "goal": GOAL})
        self.assertEqual(self.run_with_ci(pipeline, conclusion="success"), IDLE)
        self.assertEqual(self.states(), ("COMPLETED", "DONE"))
        self.assertEqual((self.fake.created(), self.fake.merges), (3, 1))
        self.assertEqual([self.fake.pulls[n]["state"] for n in (1, 2, 3)], ["closed", "open", "closed"])
        self.assertTrue(self.fake.pulls[3]["merged"])
        self.assertEqual(self.adapter.calls, [("mul", 1), ("mul", 2), ("mul", 3)])

    def test_the_open_pull_request_is_taken_up_and_blocks_again_while_its_check_still_fails(self):
        pipeline = self.failed()
        reason = self.task()["reason"]
        done = self.retry()
        self.assertEqual((done["how"], done["n"], done["of"], done["stage"], done["pr"]), ("resumed", 2, 2, "PUBLISHED", 2))
        self.assertEqual(self.run_with_ci(pipeline, conclusion="failure"), IDLE)
        self.assertEqual(self.states(), ("BLOCKED", "BLOCKED"))
        self.assertEqual(self.task()["reason"], reason)
        self.assertEqual((self.fake.created(), self.fake.merges, len(self.store.read("attempts"))), (2, 0, 2))
        self.assertEqual(self.fake.pulls[2]["state"], "open")

    def test_the_open_pull_request_is_merged_when_the_owner_has_made_its_check_pass(self):
        pipeline = self.failed()
        self.fake.set_check(self.attempt()["commit_sha"], "ci", "success")      # re-run on GitHub, and it passed
        self.assertEqual(self.retry()["how"], "resumed")
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.states(), ("COMPLETED", "DONE"))
        self.assertEqual((self.fake.created(), self.fake.merges, len(self.store.read("attempts"))), (2, 1, 2))
        self.assertTrue(self.fake.pulls[2]["merged"])
        self.assertEqual(self.adapter.calls, [("mul", 1), ("mul", 2)])


class AfterAReviewerAskedForChanges(PipelineCase):
    """A listed reviewer asked for changes and no attempt was left: the pull request is open and blocked."""
    autonomy = {"level": "assisted"}
    review = {"reviewers": ["owner"]}
    script = {"mul": [{"files": {"src/calc.py": MUL}}, {"files": {"src/calc.py": MUL + "\n# x and y, as asked\n"}}]}

    def asked(self):
        self.approve([("mul", [])], max_attempts=1)
        pipeline = self.pipeline(self.script)
        self.assertEqual(pipeline.run(), WAITING)
        self.fake.set_check(self.fake.pulls[1]["head_sha"], "ci", "success")
        self.fake.comment(1, "owner", "/loopn fix rename the parameters")
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertTrue(self.task()["reason"].startswith("review: "), self.task()["reason"])
        self.assertEqual((self.fake.pulls[1]["state"], self.fake.created(), self.fake.merges), ("open", 1, 0))
        return pipeline

    def test_taking_up_the_same_pull_request_blocks_it_again_while_the_request_stands(self):
        pipeline = self.asked()
        reason = self.task()["reason"]
        done = self.store.retry(self.task()["id"])
        self.assertEqual((done["how"], done["stage"], done["pr"]), ("resumed", "CI_GREEN", 1))
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual((self.task()["state"], self.task()["reason"]), ("BLOCKED", reason))
        self.assertEqual((self.fake.created(), self.fake.merges, len(self.store.read("attempts"))), (1, 0, 1))

    def test_a_new_attempt_works_on_what_was_asked_and_the_old_pull_request_stays_open(self):
        pipeline = self.asked()
        done = self.store.retry(self.task()["id"], new_attempt=True)
        self.assertEqual((done["how"], done["n"], done["of"], done["left_open"]), ("queued", 2, 2, 1))
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual(self.task()["state"], "COMPLETED")
        self.assertIn("rename the parameters", self.adapter.feedback[1]["reason"])
        self.assertEqual((self.fake.pulls[1]["state"], self.fake.pulls[2]["merged"]), ("open", True))
        self.assertEqual((self.fake.created(), self.fake.merges), (2, 1))


class WhenTheControllerWasAnotherProcess(Retried):
    """The owner retries from another process, while a controller may be running or may have died."""
    plans = {GOAL: manifest(max_attempts=1)}
    ci_timeout_minutes = 5

    def test_a_controller_that_started_after_the_retry_takes_the_attempt_where_it_stopped(self):
        self.store.add_goal(self.project, GOAL)
        first = self.pipeline(GOOD, owner="controller-a")
        self.assertEqual(first.run(), WAITING)
        self.now[0] += 6 * 60
        self.assertEqual(first.run(), IDLE)
        self.assertEqual(self.retry()["how"], "resumed")
        second = self.pipeline(GOOD, owner="controller-b")           # another controller, as after a restart
        self.assertEqual(second.run(), WAITING)
        self.fake.set_check(self.attempt()["commit_sha"], "ci", "success")
        self.assertEqual(second.run(), IDLE)
        self.assertEqual(self.states(), ("COMPLETED", "DONE"))
        self.assertEqual((self.fake.created(), self.fake.merges), (1, 1))
        self.assertEqual(self.adapter.calls, [])                     # nothing was run by the second one's agent

    def test_the_attempt_is_free_for_any_controller_to_take_at_once_under_a_new_fence(self):
        self.store.add_goal(self.project, GOAL)
        first = self.pipeline(GOOD, owner="controller-a")
        self.assertEqual(first.run(), WAITING)
        old_fence = self.attempt()["fence"]
        self.now[0] += 6 * 60
        self.assertEqual(first.run(), IDLE)
        self.retry()
        self.assertGreater(self.attempt()["fence"], old_fence)       # what held the old fence is out of date
        self.assertEqual(self.attempt()["lease_until"], 0)


class RetryFromTheCommandLine(CliCase):
    level = "assisted"

    def refused(self):
        """The task the command line shows after GitHub refused to merge its pull request."""
        self.approve()
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "waiting")
        self.fake.set_check(self.fake.pulls[1]["head_sha"], "ci", "success")
        self.fake.refuse_merge = REFUSAL
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "idle")
        status = self.loopn("status").stdout
        self.assertRegex(status, r"mul\s+BLOCKED\s+CI_GREEN\s+pr=1\s+GitHub refused the merge \(405\): At least 1")
        self.assertEqual(self.fake.merges, 0)

    def test_the_pull_request_goes_on_where_it_stopped(self):
        self.refused()
        self.fake.refuse_merge = False
        result = self.loopn("retry", "mul")
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (0, "mul: attempt 1 of 1 goes on from CI_GREEN (pull request #1)\n", ""))
        self.assertRegex(self.loopn("status").stdout, r"mul\s+ACTIVE\s+CI_GREEN\s+pr=1\s")
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "idle")
        self.assertRegex(self.loopn("status").stdout, r"mul\s+COMPLETED\s+")
        self.assertEqual((self.fake.merges, self.fake.created()), (1, 1))

    def test_a_new_attempt_is_queued_and_the_old_pull_request_is_said_to_stay_open(self):
        self.refused()
        self.fake.refuse_merge = False
        result = self.loopn("retry", "mul", "--new-attempt")
        self.assertEqual((result.returncode, result.stdout, result.stderr), (
            0, "mul: attempt 2 of 2 is queued; pull request #1 stays open, close it on GitHub if you do not want it\n", ""))
        self.assertRegex(self.loopn("status").stdout, r"mul\s+QUEUED\s")
        self.loopn("run", "--once")                                  # the new attempt opens its pull request
        self.fake.set_check(self.fake.pulls[2]["head_sha"], "ci", "success")
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "idle")
        self.assertRegex(self.loopn("status").stdout, r"mul\s+COMPLETED\s")
        self.assertEqual((self.fake.created(), self.fake.merges), (2, 1))
        self.assertEqual(self.fake.pulls[1]["state"], "open")
        self.assertTrue(self.fake.pulls[2]["merged"])

    def test_a_task_that_is_not_blocked_is_refused_with_the_reason(self):
        self.approve()
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "waiting")
        result = self.loopn("retry", "mul")
        self.assertEqual((result.returncode, result.stdout, result.stderr), (1, "", "error: task mul is active, not blocked\n"))
        self.assertRegex(self.loopn("status").stdout, r"mul\s+ACTIVE\s+PUBLISHED\s")

    def test_when_two_plans_used_the_id_it_is_the_newest_blocked_task_that_is_taken_up(self):
        self.refused()
        newer = manifest()
        newer["tasks"][0]["acceptance"] = "implement mul again"
        (self.root / "newer.json").write_text(json.dumps(newer))
        proposed = self.loopn("propose", str(self.root / "newer.json")).stdout.split()
        self.assertEqual(self.loopn("approve", proposed[1], proposed[-1]).stdout.strip(), "GRANTED")
        result = self.loopn("retry", "mul")              # the blocked task's plan was replaced, and the new one is not blocked
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (1, "", "error: task mul cannot go on: its plan is superseded, not approved; a later plan "
                                 "replaced it, so propose the work again in a new plan\n"))
        self.loopn("run", "--once")                                          # the new plan's task opens its pull request
        self.fake.set_check(self.fake.pulls[2]["head_sha"], "ci", "success")
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "idle")  # and GitHub refuses that merge too
        self.assertEqual(len(re.findall(r"mul\s+BLOCKED\s", self.loopn("status").stdout)), 2)
        self.fake.refuse_merge = False
        result = self.loopn("retry", "mul")              # now both are blocked: the newest is the one taken up
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (0, "mul: attempt 1 of 1 goes on from CI_GREEN (pull request #2)\n", ""))
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "idle")
        self.assertTrue(self.fake.pulls[2]["merged"])
        self.assertEqual((self.fake.pulls[1]["state"], self.fake.merges), ("open", 1))

    def test_an_id_that_is_no_task_is_refused(self):
        self.approve()
        result = self.loopn("retry", "nope")
        self.assertEqual((result.returncode, result.stdout), (1, ""))
        self.assertIn("no task with that id", result.stderr)

    def test_it_works_while_a_controller_holds_the_store(self):
        self.refused()
        self.fake.refuse_merge = False
        with Store(self.home / "loopn.sqlite"):                      # what `loopn run` holds for its whole life
            result = self.loopn("retry", "mul")
            self.assertEqual((result.returncode, result.stderr), (0, ""))
            self.assertRegex(self.loopn("status").stdout, r"mul\s+ACTIVE\s+CI_GREEN\s")
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "idle")
        self.assertRegex(self.loopn("status").stdout, r"mul\s+COMPLETED\s")

    def test_a_controller_that_dies_after_the_retry_leaves_it_to_the_next_one(self):
        self.refused()
        self.fake.refuse_merge = False
        self.assertEqual(self.loopn("retry", "mul").returncode, 0)
        died = self.loopn("run", "--once", crash_at="merge.after_intent")
        self.assertNotEqual(died.returncode, 0)
        self.assertEqual(self.fake.merges, 0)
        self.expire_lease()
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "idle")
        self.assertRegex(self.loopn("status").stdout, r"mul\s+COMPLETED\s")
        self.assertEqual((self.fake.merges, self.fake.created()), (1, 1))


class RetryOfAGoalFromTheCommandLine(CliCase):
    level = "autonomous"

    def test_the_goal_of_the_task_is_named_and_goes_on_with_it(self):
        self.assertEqual(self.loopn("project", "add").returncode, 0)
        self.assertEqual(self.loopn("goal", "add", self.goal_text).returncode, 0)
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "waiting")
        self.fake.set_check(self.fake.pulls[1]["head_sha"], "ci", "success")
        self.fake.refuse_merge = REFUSAL
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "idle")
        self.assertRegex(self.loopn("status").stdout,
                         r"goal  BLOCKED\s+[0-9a-f]{8}  add multiplication to the calculator  \[task mul: GitHub refused the merge \(405\)")
        self.fake.refuse_merge = False
        result = self.loopn("retry", "mul")
        self.assertEqual((result.returncode, result.stdout, result.stderr), (
            0, "mul: attempt 1 of 1 goes on from CI_GREEN (pull request #1)\ngoal: add multiplication to the calculator\n", ""))
        self.assertRegex(self.loopn("status").stdout, r"goal  RUNNING\s+[0-9a-f]{8}  add multiplication to the calculator")
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "idle")
        self.assertRegex(self.loopn("status").stdout, r"goal  DONE\s+[0-9a-f]{8}  add multiplication to the calculator")
        self.assertEqual((self.fake.merges, self.fake.created()), (1, 1))


if __name__ == "__main__":
    unittest.main()
