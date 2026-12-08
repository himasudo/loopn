"""Autonomous mode: a goal goes in, merged pull requests come out, and the owner is asked only at the limits."""
import json
import unittest

from loopn.github import GitHubError
from loopn.pipeline import IDLE, WAITING
from loopn.planner import check_plan
from loopn.store import Conflict, validate_policy

from support import BROKEN, MUL, PipelineCase, manifest

GOAL = "add multiplication and a doubling helper"
TWO_TASKS = manifest([("mul", []), ("double", ["mul"])], max_attempts=2)
SCRIPT = {"mul": [{"files": {"src/calc.py": MUL}}],
          "double": [{"files": {"src/double.py": "from calc import mul\n\n\ndef double(a):\n    return mul(a, 2)\n"}}]}


class RefusingMerge:
    """Stands in for the client's merge call: GitHub answers with this status and text."""
    def __init__(self, status, text):
        self.status, self.text = status, text

    def merge_pr(self, *args, **kwargs):
        raise GitHubError(self.status, self.text)


class Autonomous(PipelineCase):
    autonomy = {"level": "autonomous", "paths": ["src/**"], "max_tasks": 3}
    plans = {GOAL: TWO_TASKS, "one task": manifest(max_attempts=2)}

    def test_goal_becomes_merged_pull_requests_with_no_human_step(self):
        self.store.add_goal(self.project, GOAL)
        pipeline = self.pipeline(SCRIPT)
        self.assertEqual(self.run_with_ci(pipeline), IDLE)

        self.assertEqual(self.goal()["state"], "DONE")
        self.assertEqual([t["state"] for t in self.store.read("tasks")], ["COMPLETED", "COMPLETED"])
        approvals = self.store.read("approvals")
        self.assertEqual([(a["principal"], a["state"]) for a in approvals], [("loopn:autonomy", "GRANTED")])
        self.assertEqual((self.fake.created(), self.fake.merges), (2, 2))
        self.assertEqual(self.planner.calls, [GOAL])
        # The second task was built on the merged result of the first.
        first, second = self.attempt("mul"), self.attempt("double")
        self.assertEqual(second["base_sha"], first["merge_sha"])
        self.assertEqual(self.remote_git("rev-parse", "main"), second["commit_sha"])
        self.assertEqual(sorted(self.remote_git("ls-tree", "-r", "--name-only", "main", "src").splitlines()),
                         ["src/calc.py", "src/double.py"])
        kinds = sorted(op["kind"] for op in self.store.read("operations"))
        self.assertEqual(kinds, ["MERGE", "MERGE", "PR", "PR", "PUSH", "PUSH"])

    def test_merge_waits_for_ci_on_the_exact_commit(self):
        self.store.add_goal(self.project, "one task")
        pipeline = self.pipeline(SCRIPT)
        self.assertEqual(pipeline.run(), WAITING)
        self.fake.set_check("0" * 40, "ci", "success")          # green, but on some other commit
        self.assertEqual(pipeline.run(), WAITING)
        self.assertEqual(self.fake.merges, 0)
        self.fake.set_check(self.attempt()["commit_sha"], "ci", "success")
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.fake.merges, 1)

    def test_goals_for_one_project_run_one_after_another(self):
        self.store.add_goal(self.project, "one task")
        self.store.add_goal(self.project, GOAL)
        pipeline = self.pipeline({**SCRIPT, "mul": [{"files": {"src/calc.py": MUL}},
                                                    {"files": {"src/calc.py": MUL + "\n# again\n"}}]})
        pipeline.run()
        self.assertEqual(self.planner.calls, ["one task"])       # the second goal is not planned yet
        self.assertEqual(self.goal(GOAL)["state"], "QUEUED")
        self.run_with_ci(pipeline)
        self.assertEqual(self.goal("one task")["state"], "DONE")
        self.assertEqual(self.planner.calls, ["one task", GOAL])


class Limits(PipelineCase):
    autonomy = {"level": "autonomous", "paths": ["src/**"], "max_tasks": 1, "max_attempts": 2}
    plans = {"too many": TWO_TASKS,
             "outside paths": {**manifest(), "scope": {"paths": ["**"]}},
             "too many attempts": manifest(max_attempts=3),
             "broken plan": {"tasks": []},
             "fits": manifest()}

    def needs_owner(self, text, expect):
        self.store.add_goal(self.project, text)
        pipeline = self.pipeline(SCRIPT)
        self.assertEqual(pipeline.run(), IDLE)
        goal = self.goal()
        self.assertEqual(goal["state"], "NEEDS_OWNER")
        self.assertIn(expect, goal["reason"])
        self.assertEqual(self.store.read("tasks"), [])           # nothing runs before approval
        self.assertEqual(self.adapter.calls, [])
        return pipeline

    def test_plan_with_too_many_tasks_waits_for_the_owner(self):
        self.needs_owner("too many", "2 tasks; the limit is 1")

    def test_plan_asking_for_more_attempts_waits_for_the_owner(self):
        self.needs_owner("too many attempts", "3 attempts per task; the limit is 2")

    def test_plan_outside_the_allowed_paths_waits_then_runs_once_the_owner_approves(self):
        pipeline = self.needs_owner("outside paths", "outside the allowed paths")
        phase = self.goal()["phase_id"]
        self.store.decide(self.store.request_approval(phase, "owner"), "owner", grant=True)
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual(self.goal()["state"], "DONE")
        self.assertEqual(self.fake.merges, 1)                    # still merged without the owner

    def test_owner_rejection_blocks_the_goal(self):
        self.needs_owner("too many", "limit")
        phase = self.goal()["phase_id"]
        self.store.decide(self.store.request_approval(phase, "owner"), "owner", grant=False)
        self.pipeline(SCRIPT).run()
        self.assertEqual(self.goal()["state"], "BLOCKED")
        self.assertIn("rejected", self.goal()["reason"])

    def test_unusable_plan_blocks_the_goal(self):
        for text in ("broken plan", "a goal the planner has no answer for"):
            with self.subTest(goal=text):
                self.tearDown()
                self.setUp()
                self.store.add_goal(self.project, text)
                self.assertEqual(self.pipeline(SCRIPT).run(), IDLE)
                self.assertEqual(self.goal()["state"], "BLOCKED")
                self.assertIn("usable plan", self.goal()["reason"])
                self.assertEqual(self.store.read("phases"), [])

    def test_plan_inside_the_limits_is_approved_by_loopn(self):
        self.store.add_goal(self.project, "fits")
        self.assertEqual(self.run_with_ci(self.pipeline(SCRIPT)), IDLE)
        self.assertEqual(self.goal()["state"], "DONE")


class Levels(PipelineCase):
    plans = {"one task": manifest()}

    def run_level(self, level):
        self.store.change_policy(self.project, {**self.policy, "autonomy": {"level": level}})
        self.store.add_goal(self.project, "one task")
        pipeline = self.pipeline(SCRIPT)
        pipeline.run()
        return pipeline

    def test_assisted_waits_for_plan_approval_then_merges_itself(self):
        pipeline = self.run_level("assisted")
        self.assertEqual(self.goal()["state"], "NEEDS_OWNER")
        self.assertIn("assisted", self.goal()["reason"])
        phase = self.goal()["phase_id"]
        self.store.decide(self.store.request_approval(phase, "owner"), "owner", grant=True)
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual((self.goal()["state"], self.fake.merges), ("DONE", 1))

    def test_supervised_waits_for_the_owner_twice(self):
        pipeline = self.run_level("supervised")
        self.assertEqual(self.goal()["state"], "NEEDS_OWNER")
        phase = self.goal()["phase_id"]
        self.store.decide(self.store.request_approval(phase, "owner"), "owner", grant=True)
        self.assertEqual(self.run_with_ci(pipeline), WAITING)   # CI is green; the merge is the owner's
        self.assertEqual((self.attempt()["stage"], self.fake.merges), ("CI_GREEN", 0))
        self.fake.merge(1)
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.goal()["state"], "DONE")
        self.assertEqual(self.store.read("operations")[-1]["kind"], "PR")   # no merge operation by Loopn

    def test_autonomous_is_the_default_level(self):
        policy = validate_policy({"remote": "r", "base": "main", "test_command": ["true"]})
        self.assertEqual(policy["autonomy"]["level"], "autonomous")


class Repair(PipelineCase):
    autonomy = {"level": "autonomous"}
    plans = {"one task": manifest(max_attempts=2)}

    def test_failed_verification_is_fed_to_the_next_attempt(self):
        self.store.add_goal(self.project, "one task")
        pipeline = self.pipeline({"mul": [{"files": {"src/calc.py": BROKEN}}, {"files": {"src/calc.py": MUL}}]})
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual(self.goal()["state"], "DONE")
        first, second = self.adapter.feedback
        self.assertIsNone(first)
        self.assertEqual((second["attempt"], second["adapter"]), (1, "mock"))
        self.assertIn("tests failed", second["reason"])
        self.assertIn("test_add", second["test_output"])         # the real failing test, not the agent's story
        self.assertEqual((self.fake.created(), self.fake.merges), (1, 1))

    def test_failed_ci_closes_the_pull_request_and_tries_again(self):
        self.store.add_goal(self.project, "one task")
        pipeline = self.pipeline({"mul": [{"files": {"src/calc.py": MUL}},
                                          {"files": {"src/calc.py": MUL + "\n# second try\n"}}]})
        self.assertEqual(pipeline.run(), WAITING)
        self.fake.set_check(self.attempt()["commit_sha"], "ci", "failure")
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual(self.goal()["state"], "DONE")
        self.assertEqual([(p["state"], p["merged"]) for p in self.fake.pulls.values()],
                         [("closed", False), ("closed", True)])
        self.assertIn("check ci concluded failure", self.adapter.feedback[1]["reason"])
        self.assertEqual(self.fake.merges, 1)

    def test_goal_is_blocked_when_a_task_runs_out_of_attempts(self):
        self.store.add_goal(self.project, "one task")
        pipeline = self.pipeline({"mul": [{"files": {"src/calc.py": BROKEN}}]})
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.adapter.calls, [("mul", 1), ("mul", 2)])
        self.assertEqual(self.goal()["state"], "BLOCKED")
        self.assertIn("task mul", self.goal()["reason"])
        self.assertEqual((self.fake.created(), self.fake.merges), (0, 0))


class ABlockedGoalBehindAnother(PipelineCase):
    autonomy = {"level": "autonomous"}
    plans = {"one task": manifest(), "the next goal": manifest([("other", [])])}

    def test_its_task_says_how_to_plan_what_is_left_once_a_later_plan_replaced_it(self):
        self.store.add_goal(self.project, "one task")
        self.store.add_goal(self.project, "the next goal")
        pipeline = self.pipeline({"mul": [{"files": {"src/calc.py": BROKEN}}],
                                  "other": [{"files": {"src/other.py": "X = 1\n"}}]})
        self.run_with_ci(pipeline)
        blocked = self.goal("one task")
        self.assertEqual((blocked["state"], self.goal("the next goal")["state"]), ("BLOCKED", "DONE"))
        with self.assertRaises(Conflict) as caught:
            self.store.retry(self.task("mul")["id"])
        self.assertEqual(str(caught.exception),
                         "task mul cannot go on: its plan is superseded, not approved; a later plan replaced it, so "
                         "plan what is left of its goal again: `loopn goal retry %s`, or Plan again on the dashboard"
                         % blocked["id"][:8])
        self.assertEqual(self.store.retry_goal(blocked["id"], "owner"), "one task")    # and that way is open


class MergeSafety(PipelineCase):
    autonomy = {"level": "autonomous"}
    plans = {"one task": manifest()}

    def published(self):
        self.store.add_goal(self.project, "one task")
        pipeline = self.pipeline(SCRIPT)
        pipeline.run()
        self.fake.set_check(self.attempt()["commit_sha"], "ci", "success")
        return pipeline

    def test_refused_merge_blocks_the_task_and_the_goal(self):
        pipeline = self.published()
        self.fake.refuse_merge = True
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.task()["state"], "BLOCKED")
        self.assertEqual(self.task()["reason"], "GitHub refused the merge (405): Pull Request is not mergeable")
        self.assertEqual(self.goal()["state"], "BLOCKED")

    def test_the_owner_is_told_why_github_refused_the_merge(self):
        pipeline = self.published()
        self.fake.refuse_merge = "At least 1 approving review is required by reviewers with write access."
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.task()["reason"], "GitHub refused the merge (405): "
                         "At least 1 approving review is required by reviewers with write access.")
        self.assertEqual(self.fake.merges, 0)
        self.assertEqual(self.fake.pulls[1]["state"], "open")      # left for the owner

    def test_every_refusal_that_blocks_says_what_github_said(self):
        for status, text, expected in (
                (405, json.dumps({"message": "Required status check \"tests\" is expected."}),
                 "GitHub refused the merge (405): Required status check \"tests\" is expected."),
                (409, json.dumps({"message": "Base branch was modified. Review and try the merge again."}),
                 "GitHub refused the merge (409): Base branch was modified. Review and try the merge again."),
                (422, json.dumps({"message": "Merge method squash is not allowed."}),
                 "GitHub refused the merge (422): Merge method squash is not allowed."),
                (405, "", "GitHub refused the merge (405)"),
                (409, "   ", "GitHub refused the merge (409)")):
            with self.subTest(status=status, text=text):
                self.tearDown()
                self.setUp()
                pipeline = self.published()
                pipeline.merge_github = RefusingMerge(status, text)
                self.assertEqual(pipeline.run(), IDLE)
                self.assertEqual((self.task()["state"], self.task()["reason"]), ("BLOCKED", expected))

    def test_a_failure_that_is_not_a_refusal_does_not_block_the_task(self):
        pipeline = self.published()
        pipeline.merge_github = RefusingMerge(500, json.dumps({"message": "Server Error"}))
        with self.assertRaises(GitHubError):
            pipeline.run()
        self.assertEqual(self.task()["state"], "ACTIVE")

    def test_commit_pushed_to_the_branch_after_verification_is_never_merged(self):
        pipeline = self.published()
        self.fake.pulls[1]["head_sha"] = "f" * 40
        pipeline.run()
        self.assertEqual(self.fake.merges, 0)
        self.assertIn("head changed", self.task()["reason"])

    def test_lost_merge_response_does_not_merge_twice(self):
        pipeline = self.published()
        self.fake.lose_response.add("PUT merge")
        with self.assertRaises(GitHubError):
            pipeline.run()
        self.assertEqual(self.task()["state"], "ACTIVE")
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual((self.goal()["state"], self.fake.merges), ("DONE", 1))
        merge = [op for op in self.store.read("operations") if op["kind"] == "MERGE"]
        self.assertEqual([op["state"] for op in merge], ["CONFIRMED"])


class PlanCheck(unittest.TestCase):
    def policy(self, **autonomy):
        return validate_policy({"remote": "r", "base": "main", "test_command": ["true"], "autonomy": autonomy})

    def test_path_rules(self):
        policy = self.policy(paths=["src/**", "docs/guide.md"])
        allowed = lambda paths: check_plan({**manifest(), "scope": {"paths": paths}}, policy)
        self.assertIsNone(allowed(["src/**"]))
        self.assertIsNone(allowed(["src/api/**", "docs/guide.md"]))
        self.assertIn("srcx/**", allowed(["srcx/**"]))
        self.assertIn("docs/**", allowed(["docs/**"]))
        self.assertIn("**", allowed(["**"]))
        self.assertIn("which paths", allowed([]))

    def test_only_code_tasks_can_be_self_approved(self):
        plan = manifest()
        plan["tasks"][0]["kind"] = "manual_external"
        self.assertIn("manual_external", check_plan(plan, self.policy()))


if __name__ == "__main__":
    unittest.main()
