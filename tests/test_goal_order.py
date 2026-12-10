"""A goal that builds on another waits for it: the planner says so, or the owner does, and the goal is planned once
the other is done, on the code that has what it added. A goal blocked before Loopn planned stuck goals again is
planned again too, and plans made before plans knew their goal are given it back."""
import sqlite3
import tempfile
import unittest
from pathlib import Path

from loopn.pipeline import IDLE
from loopn.planner import others_text
from loopn.store import Conflict, Store

from support import BROKEN, MUL, PipelineCase, manifest

MULTIPLY, DOUBLE = "add multiplication", "add a doubling helper that uses multiplication"
DOUBLE_CODE = "from calc import mul\n\n\ndef double(a):\n    return mul(a, 2)\n"
SCRIPT = {"mul": [{"files": {"src/calc.py": BROKEN}}, {"files": {"src/calc.py": MUL}}],
          "double": [{"files": {"src/double.py": DOUBLE_CODE}}]}


class BuildsOnAnother(PipelineCase):
    autonomy = {"level": "autonomous", "max_replans": 0}

    def setUp(self):
        super().setUp()
        self.first = self.store.add_goal(self.project, MULTIPLY)
        self.second = self.store.add_goal(self.project, DOUBLE)
        self.plans = {MULTIPLY: manifest(),
                      DOUBLE: {**manifest([("double", [])]),
                               "needs": [{"goal": self.first[:8], "why": "double calls the mul that goal adds"}]}}

    def test_a_goal_waits_while_the_goal_it_builds_on_is_stuck_and_goes_on_once_it_is_done(self):
        pipeline = self.pipeline(SCRIPT)
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual(self.goal(MULTIPLY)["state"], "BLOCKED")
        waiting = self.goal(DOUBLE)
        self.assertEqual((waiting["state"], waiting["phase_id"]), ("QUEUED", None))      # its plan was not kept
        self.assertEqual(waiting["reason"], "waiting for goal %s (blocked): double calls the mul that goal adds"
                         % self.first[:8])
        self.assertEqual(self.planner.calls, [MULTIPLY, DOUBLE])
        self.assertEqual([g["id"] for g in self.planner.others[0]], [self.second])        # each was shown the other
        self.assertEqual([(g["id"], g["state"]) for g in self.planner.others[1]], [(self.first, "BLOCKED")])
        self.assertEqual(self.run_with_ci(pipeline), IDLE)                                # it goes on waiting
        self.assertEqual(self.planner.calls, [MULTIPLY, DOUBLE])

        self.store.retry(self.task("mul")["id"])         # the owner takes the stuck goal up again
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual((self.goal(MULTIPLY)["state"], self.goal(DOUBLE)["state"]), ("DONE", "DONE"))
        self.assertEqual(self.planner.calls, [MULTIPLY, DOUBLE, DOUBLE])
        self.assertIsNone(self.planner.others[2])        # planned with the other goal done, on its code
        double = next(a for a in self.store.read("attempts") if a["task_id"] == self.task("double")["id"])
        self.assertEqual(double["base_sha"], self.attempt("mul")["merge_sha"])

    def test_a_need_the_owner_removed_is_not_put_back_by_the_planner(self):
        self.assertTrue(self.store.add_need(self.second, self.first, "owner", "it uses mul"))
        self.assertTrue(self.store.remove_need(self.second, self.first, "owner"))
        self.store.set_goal(self.first, "BLOCKED", "something else")      # so the second goal is planned first
        pipeline = self.pipeline(SCRIPT)
        pipeline.run()
        self.assertEqual(self.goal(DOUBLE)["state"], "RUNNING")
        self.assertEqual(self.store.needs(self.second), [])

    def test_two_goals_cannot_wait_for_each_other(self):
        self.store.add_need(self.second, self.first, "owner", "it uses mul")
        with self.assertRaisesRegex(Conflict, "wait for each other"):
            self.store.add_need(self.first, self.second, "owner", "the other way round")
        self.assertFalse(self.store.add_need(self.first, self.second, "planner", "x", source="planner"))
        with self.assertRaisesRegex(Conflict, "itself"):
            self.store.add_need(self.first, self.first, "owner", "x")
        self.assertEqual([n["id"] for n in self.store.needs(self.second)], [self.first])
        self.assertEqual(self.store.needs(self.first), [])

    def test_the_owner_makes_a_goal_wait_and_takes_it_back(self):
        self.store.set_goal(self.first, "BLOCKED", "something else")
        self.store.add_need(self.second, self.first, "owner", "it uses mul")
        self.plans[DOUBLE] = manifest([("double", [])])
        pipeline = self.pipeline(SCRIPT)
        pipeline.run()
        self.assertEqual((self.goal(DOUBLE)["state"], self.planner.calls), ("QUEUED", []))   # not even planned
        self.store.remove_need(self.second, self.first, "owner")
        pipeline.run()
        self.assertEqual(self.goal(DOUBLE)["state"], "RUNNING")


class BlockedBefore(PipelineCase):
    autonomy = {"level": "autonomous", "max_replans": 0}
    plans = {MULTIPLY: [manifest(), manifest([("mul2", [])])]}

    def test_a_goal_stuck_before_loopn_could_plan_it_again_is_planned_again(self):
        self.store.add_goal(self.project, MULTIPLY)
        pipeline = self.pipeline({**SCRIPT, "mul2": [{"files": {"src/calc.py": MUL}}]})
        self.run_with_ci(pipeline)
        self.assertEqual(self.goal()["state"], "BLOCKED")
        self.store.change_policy(self.project, {**self.policy, "autonomy": {"level": "autonomous", "max_replans": 1}})
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual((self.goal()["state"], self.goal()["replans"]), ("DONE", 1))
        self.assertIn("- mul (could not be done: verification: ", self.planner.histories[1])


class OldPlans(unittest.TestCase):
    def test_a_plan_its_goal_stopped_pointing_at_gets_its_goal_back_from_the_events(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "loopn.sqlite"
            with Store(path) as store:
                project = store.project("Calc", "acme/calc", {"remote": "r", "base": "main", "test_command": ["true"]})
                goal = store.add_goal(project, "a goal")
                store.plan_goal(goal, manifest())
                store.phase(project, 2, manifest())        # proposed by hand
            db = sqlite3.connect(path, isolation_level=None)
            db.execute("UPDATE phases SET goal_id=NULL")       # as an older Loopn left them
            db.execute("UPDATE goals SET phase_id=NULL, state='QUEUED'")
            db.close()
            with Store(path) as store:
                self.assertEqual([p["goal_id"] for p in store.read("phases")], [goal, None])


class Prompt(unittest.TestCase):
    def test_the_planner_is_shown_each_other_goal_by_id_and_state(self):
        text = others_text([{"id": "abcdef0123456789", "text": "Add the index", "state": "NEEDS_OWNER"}])
        self.assertIn("- abcdef01 (needs owner): Add the index", text)
        self.assertIn('list that goal in "needs" by its id', text)
        self.assertEqual(others_text([]), "")


if __name__ == "__main__":
    unittest.main()
