"""When a task of a goal cannot be done, what is left of the goal is planned again: by Loopn, as many times as the
policy allows, or by the owner. A goal's plan is its own, so a blocked goal keeps it while the next goal runs. An
error that comes back the same way every time ends the attempt instead of being retried for ever."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from loopn.agents import FleetTester
from loopn.gitio import GitError
from loopn.pipeline import IDLE
from loopn.planner import history_text
from loopn.store import Conflict, Store

from cheats import CANARY, HIDDEN, REFERENCE
from support import BROKEN, MUL, PipelineCase, manifest

GOAL = "add multiplication and a doubling helper"
DOUBLE = "from calc import mul\n\n\ndef double(a):\n    return mul(a, 2)\n"
FIRST = manifest([("mul", []), ("double", ["mul"])])
AGAIN = manifest([("double-again", [])])
SCRIPT = {"mul": [{"files": {"src/calc.py": MUL}}],
          "double": [{"files": {"src/calc.py": BROKEN}}],          # fails the project's tests on every attempt
          "double-again": [{"files": {"src/double.py": DOUBLE}}]}


class Recovery(PipelineCase):
    autonomy = {"level": "autonomous", "max_replans": 2}
    plans = {GOAL: [FIRST, AGAIN]}

    def tasks(self):
        return [(t["local_id"], t["state"]) for t in self.store.read("tasks")]

    def test_a_task_that_cannot_be_done_has_what_is_left_of_its_goal_planned_again(self):
        self.store.add_goal(self.project, GOAL)
        self.assertEqual(self.run_with_ci(self.pipeline(SCRIPT)), IDLE)
        goal = self.goal()
        self.assertEqual((goal["state"], goal["replans"]), ("DONE", 1))
        self.assertEqual(self.tasks(), [("mul", "COMPLETED"), ("double", "BLOCKED"), ("double-again", "COMPLETED")])
        self.assertEqual(self.planner.calls, [GOAL, GOAL])
        self.assertIsNone(self.planner.histories[0])
        told = self.planner.histories[1]
        self.assertIn("- mul (merged): implement mul", told)
        self.assertIn("- double (could not be done: verification: ", told)
        self.assertIn("plan only what is left of the goal", told)
        self.assertEqual(self.fake.merges, 2)
        self.assertEqual([p["state"] for p in self.store.read("phases")], ["SUPERSEDED", "APPROVED"])
        self.assertEqual({p["goal_id"] for p in self.store.read("phases")}, {goal["id"]})
        with self.assertRaises(Conflict) as caught:        # the replaced plan's task is not taken up again
            self.store.retry(self.task("double")["id"])
        self.assertEqual(str(caught.exception), "task double cannot go on: its plan is superseded, not approved; its "
                                                "goal was planned again, and the new plan carries on with what was left")

    def test_loopn_plans_again_only_as_many_times_as_the_policy_allows(self):
        self.store.add_goal(self.project, GOAL)
        pipeline = self.pipeline(SCRIPT)
        self.planner.plans = {GOAL: [FIRST, manifest([("double", [])])]}     # every plan fails at the same task
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        goal = self.goal()
        self.assertEqual((goal["state"], goal["replans"]), ("BLOCKED", 2))
        self.assertEqual(len(self.planner.calls), 3)
        self.assertTrue(goal["reason"].startswith("task double: verification: "), goal["reason"])
        self.assertTrue(goal["reason"].endswith("(Loopn already planned what was left again twice, as many times as "
                                                "the policy allows)"), goal["reason"])
        self.assertEqual(self.fake.merges, 1)        # mul was merged once and not planned again: it was done

    def test_a_task_blocked_for_a_reason_a_new_plan_cannot_change_waits_for_the_owner(self):
        self.store.add_goal(self.project, GOAL)
        pipeline = self.pipeline(SCRIPT)
        self.fake.refuse_merge = True
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual(self.goal()["state"], "BLOCKED")
        self.assertTrue(self.goal()["reason"].startswith("task mul: GitHub refused the merge"))
        self.assertEqual(self.planner.calls, [GOAL])

    def test_the_owner_has_what_is_left_planned_again_and_what_was_merged_stays(self):
        self.store.change_policy(self.project, {**self.policy, "autonomy": {"level": "autonomous", "max_replans": 0}})
        self.store.add_goal(self.project, GOAL)
        pipeline = self.pipeline(SCRIPT)
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        goal = self.goal()
        self.assertEqual(goal["state"], "BLOCKED")
        self.assertEqual(self.store.retry_goal(goal["id"], "owner"), GOAL)
        queued = self.goal()
        self.assertEqual((queued["state"], queued["phase_id"], queued["created"]), ("QUEUED", goal["phase_id"], goal["created"]))
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual(self.goal()["state"], "DONE")
        self.assertIn("- mul (merged)", self.planner.histories[1])
        self.assertEqual(self.tasks(), [("mul", "COMPLETED"), ("double", "BLOCKED"), ("double-again", "COMPLETED")])


class BlockedGoalKeepsItsPlan(PipelineCase):
    autonomy = {"level": "autonomous", "max_replans": 0}
    plans = {"one task": manifest(), "the next goal": manifest([("other", [])])}

    def test_the_next_goal_runs_and_the_blocked_task_can_still_be_retried(self):
        self.store.add_goal(self.project, "one task")
        self.store.add_goal(self.project, "the next goal")
        pipeline = self.pipeline({"mul": [{"files": {"src/calc.py": BROKEN}}, {"files": {"src/calc.py": MUL}}],
                                  "other": [{"files": {"src/other.py": "X = 1\n"}}]})
        self.run_with_ci(pipeline)
        self.assertEqual((self.goal("one task")["state"], self.goal("the next goal")["state"]), ("BLOCKED", "DONE"))
        self.assertEqual([p["state"] for p in self.store.read("phases")], ["APPROVED", "APPROVED"])
        self.assertEqual(self.store.retry(self.task("mul")["id"])["how"], "queued")
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual(self.goal("one task")["state"], "DONE")

    def test_a_plan_proposed_by_hand_does_not_replace_a_goals_plan(self):
        self.store.add_goal(self.project, "one task")
        pipeline = self.pipeline({"mul": [{"files": {"src/calc.py": MUL}}]})
        pipeline.run()
        self.revision = 1                             # the goal's plan is the first
        self.approve([("other", [])])                 # proposed by hand while the goal's plan runs
        self.approve([("third", [])])                 # replaces the one proposed by hand before it, as it did
        self.assertEqual([(p["goal_id"] is not None, p["state"]) for p in self.store.read("phases")],
                         [(True, "APPROVED"), (False, "SUPERSEDED"), (False, "APPROVED")])


class FreshPlanWhenNothingRan(PipelineCase):
    autonomy = {"level": "autonomous"}
    plans = {}

    def test_a_goal_whose_planner_failed_is_planned_afresh(self):
        self.store.add_goal(self.project, GOAL)
        pipeline = self.pipeline({"mul": [{"files": {"src/calc.py": MUL}}]})
        pipeline.run()
        self.assertEqual(self.goal()["state"], "BLOCKED")
        self.planner.plans[GOAL] = manifest()
        self.store.retry_goal(self.goal()["id"], "owner")
        self.assertIsNone(self.goal()["phase_id"])
        pipeline.run()
        self.assertEqual(self.goal()["state"], "RUNNING")
        self.assertEqual(self.planner.histories, [None, None])


class History(unittest.TestCase):
    def test_each_task_says_what_became_of_it_in_one_line(self):
        text = history_text([
            {"id": "a", "acceptance": "Add a\nmore words", "state": "COMPLETED", "reason": None},
            {"id": "b", "acceptance": "Add b", "state": "BLOCKED", "reason": "verification: tests failed\nlong output"},
            {"id": "c", "acceptance": "Add c", "state": "BLOCKED", "reason": "phase superseded"},
            {"id": "d", "acceptance": "Add d", "state": "CANCELLED", "reason": "cancelled by owner"},
            {"id": "e", "acceptance": "Add e", "state": "QUEUED", "reason": None}])
        for line in ("- a (merged): Add a", "- b (could not be done: verification: tests failed): Add b",
                     "- c (not done): Add c", "- d (cancelled by the owner): Add d", "- e (not done): Add e"):
            self.assertIn(line, text)
        self.assertNotIn("long output", text)
        self.assertEqual(history_text([]), "")


class StuckErrors(PipelineCase):
    autonomy = {"level": "autonomous", "max_replans": 2}
    plans = {"one task": manifest()}

    def ticks(self, pipeline, limit=20):
        errors = []
        for _ in range(limit):
            try:
                if pipeline.tick() == IDLE:
                    return errors
            except Exception as exc:          # what the controller's loop would print and go on from
                errors.append(exc)
        return errors

    def test_an_error_that_comes_back_the_same_way_ends_the_attempt_and_is_not_planned_around(self):
        self.store.add_goal(self.project, "one task")
        pipeline = self.pipeline({"mul": [{"files": {"src/calc.py": MUL}}]})

        def broken_route(ctx):
            raise ValueError("behaviors must be at most 10 short sentences")
        pipeline.route = broken_route
        errors = self.ticks(pipeline)
        self.assertEqual([str(e) for e in errors], ["behaviors must be at most 10 short sentences"])
        self.assertEqual(self.task()["state"], "BLOCKED")
        self.assertEqual(self.task()["reason"], "Loopn could not get past an error at CLAIMED, 2 times in a row: "
                                                "ValueError: behaviors must be at most 10 short sentences")
        self.assertEqual(self.task()["attempts_used"], 0)        # not the work's fault
        self.assertEqual((self.goal()["state"], self.planner.calls), ("BLOCKED", ["one task"]))

    def test_an_error_from_outside_is_tried_again_until_it_goes_away(self):
        self.store.add_goal(self.project, "one task")
        pipeline = self.pipeline({"mul": [{"files": {"src/calc.py": MUL}}]})
        route, failures = pipeline.route, []

        def flaky_route(ctx):
            if len(failures) < 5:
                failures.append(1)
                raise GitError("git fetch failed: Could not resolve host: github.com")
            return route(ctx)
        pipeline.route = flaky_route
        errors = self.ticks(pipeline)
        self.assertEqual(len(errors), 5)
        self.assertEqual(self.task()["state"], "ACTIVE")         # published, waiting for CI
        self.assertEqual(self.fake.created(), 1)


class TesterAnswers(PipelineCase):
    PASSES_ON_BASE = {"tests": {"tests/test_new.py": "import unittest\n\n\nclass T(unittest.TestCase):\n"
                                                      "    def test_ok(self):\n        self.assertTrue(True)\n"},
                      "canary": {"tests/test_new.py": "import unittest\n\n\nclass T(unittest.TestCase):\n"
                                                       "    def test_ok(self):\n        self.assertTrue(False)\n"},
                      "behaviors": ["nothing"], "reference": REFERENCE}
    GOOD = {"tests": HIDDEN, "canary": CANARY, "behaviors": ["multiplies two integers"], "reference": REFERENCE}
    hidden = {"mul": GOOD}

    def test_an_answer_that_could_not_be_kept_is_refused_and_asked_for_again(self):
        self.hidden = {"mul": [{**self.GOOD, "behaviors": ["x" * 301]}, self.GOOD]}
        self.approve()
        pipeline = self.pipeline({"mul": [{"files": {"src/calc.py": MUL}}]})
        pipeline.run()
        self.assertEqual(len(self.tester.calls), 2)
        self.assertIn("behavior 1 is 301 characters long; keep each to one sentence of at most 300",
                      self.tester.calls[1][1])
        self.assertIsNotNone(self.store.hidden(self.task()["id"]))

    def test_every_tester_is_asked_before_the_task_is_given_up(self):
        self.hidden = {"mul": self.PASSES_ON_BASE}
        self.approve()
        pipeline = self.pipeline({"mul": [{"files": {"src/calc.py": MUL}}]})
        self.tester.tries = 3
        pipeline.run()
        self.assertEqual(len(self.tester.calls), 3)
        self.assertEqual(self.task()["state"], "BLOCKED")
        self.assertIn("; third answer: ", self.task()["reason"])

    def test_a_fleet_asks_each_of_its_testers_and_at_least_two(self):
        class Fleet:
            testers = ["a", "b", "c"]
        fleet = Fleet()
        self.assertEqual(FleetTester(fleet).tries, 3)
        fleet.testers = ["a"]
        self.assertEqual(FleetTester(fleet).tries, 2)


OLD_PHASES = """CREATE TABLE phases(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
 revision INTEGER NOT NULL, hash TEXT NOT NULL, manifest TEXT NOT NULL,
 policy_hash TEXT NOT NULL, state TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
 authorized_until REAL,
 UNIQUE(project_id,revision));"""
OLD_GOALS = """CREATE TABLE goals(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), text TEXT NOT NULL,
 state TEXT NOT NULL, phase_id TEXT REFERENCES phases(id), reason TEXT, created REAL NOT NULL);"""


class Upgrading(unittest.TestCase):
    def test_plans_made_before_they_knew_their_goal_are_linked_to_it(self):
        from support import manifest as plan
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "loopn.sqlite"
            with Store(path) as store:
                project = store.project("Calc", "acme/calc", {"remote": "r", "base": "main", "test_command": ["true"]})
                goal = store.add_goal(project, "a goal")
                store.plan_goal(goal, plan())
                store.phase(project, 2, plan())             # proposed by hand
            db = sqlite3.connect(path, isolation_level=None)
            phases = db.execute("SELECT id,project_id,revision,hash,manifest,policy_hash,state,version,authorized_until "
                                "FROM phases ORDER BY revision").fetchall()
            goals = db.execute("SELECT id,project_id,text,state,phase_id,reason,created FROM goals").fetchall()
            db.executescript("PRAGMA foreign_keys=OFF; DROP TABLE goals; DROP TABLE phases;" + OLD_PHASES + OLD_GOALS)
            db.executemany("INSERT INTO phases VALUES(%s)" % ",".join("?" * 9), phases)
            db.executemany("INSERT INTO goals VALUES(%s)" % ",".join("?" * 7), goals)
            db.close()
            with Store(path) as store:
                self.assertEqual([p["goal_id"] for p in store.read("phases")], [goal, None])
                self.assertEqual([g["replans"] for g in store.read("goals")], [0])
            with Store(path):                                       # and opening it again is harmless
                pass


if __name__ == "__main__":
    unittest.main()
