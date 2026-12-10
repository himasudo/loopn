"""Which agent does which job, and what happens when one is out of quota or logged out."""
import json
import os
from pathlib import Path
import unittest
from unittest import mock

from loopn import Store
from loopn.adapters import AUTH_EXPIRED, QUOTA_EXHAUSTED, AdapterUnavailable, MockAdapter, Result
from loopn.agents import AgentsUnavailable, Fleet
from loopn.github import GitHub
from loopn.pipeline import IDLE, WAITING, Pipeline
from loopn.planner import MANIFEST_SCHEMA
from loopn.sandbox import BwrapRunner, PlainRunner, SandboxUnavailable
from loopn.store import StaleFence

from cheats import CANARY, HIDDEN, REFERENCE
from support import BROKEN, MUL, CliCase, PipelineCase, git, manifest

GOOD = {"mul": [{"files": {"src/calc.py": MUL}}]}
HERE = Path(__file__).resolve().parent
try:
    BwrapRunner()
    SANDBOX = True
except SandboxUnavailable:
    SANDBOX = False
REQUIRED = os.environ.get("LOOPN_REQUIRE_SANDBOX") == "1"


def tests_answer():
    """What a tester agent answers: the shared acceptance fixture, in the shape the agent's schema asks for."""
    files = lambda found: [{"path": path, "content": text} for path, text in found.items()]
    return {"tests": files(HIDDEN), "canary": files(CANARY), "behaviors": ["multiplies two integers"],
            "reference": REFERENCE}


class Agent:
    """A scripted agent that can be put out of service: while `down` holds a status, every call reports it."""

    def __init__(self, name, script=GOOD, *, down=None, plan=None, tests=None):
        self.name, self.down, self.plan, self.tests = name, down, plan, tests
        self.inner = MockAdapter(script)
        self.refused = 0         # calls turned away while down
        self.answered = []       # "plan" and "tests" calls that were answered

    @property
    def calls(self):
        return self.inner.calls

    def run(self, workspace, **kwargs):
        if self.down:
            self.refused += 1
            return Result(self.down, "usage limit reached")
        return self.inner.run(workspace, **kwargs)

    def structured(self, workspace, prompt, schema, *, timeout, writable=True):
        if self.down:
            self.refused += 1
            raise AdapterUnavailable(self.down, "usage limit reached")
        job = "plan" if schema is MANIFEST_SCHEMA else "tests"
        self.answered.append(job)
        return json.loads(json.dumps(self.plan if job == "plan" else self.tests))


EMPTY = {"tests": [], "canary": [], "behaviors": [], "reference": []}      # an answer a real tester once gave


class Scribbler(Agent):
    """A tester that leaves a file in its copy of the repository, notes whether one was there already, and gives
    its answers in turn."""

    def __init__(self, name, *, answers):
        super().__init__(name)
        self.answers, self.saw = list(answers), []

    def structured(self, workspace, prompt, schema, *, timeout, writable=True):
        leftover = Path(workspace) / "tests" / "left_by_the_tester.py"
        self.saw.append(leftover.exists())
        leftover.parent.mkdir(exist_ok=True)
        leftover.write_text("x = 1\n")
        self.tests = self.answers.pop(0)
        return super().structured(workspace, prompt, schema, timeout=timeout, writable=writable)


class FleetCase(PipelineCase):
    def fleet_pipeline(self, agents, *, plans=False, tests=False, owner="controller-a", **options):
        adapters = {agent.name: agent for agent in agents}
        self.fleet = Fleet(self.store, adapters, **options)
        return Pipeline(self.store, self.home, adapters=adapters, github=GitHub(self.fake.url), runner=PlainRunner(),
                        planner=self.fleet.planner() if plans else None,
                        tester=self.fleet.tester() if tests else None, owner=owner, poll=0, fleet=self.fleet)

    def attempts(self):
        return [(a["n"], a["adapter"], a["state"], a["stage"]) for a in self.store.read("attempts")]


class Implementing(FleetCase):
    def test_quota_moves_the_same_attempt_to_the_next_agent(self):
        self.approve()
        first, second = Agent("first", down=QUOTA_EXHAUSTED), Agent("second")
        self.assertEqual(self.fleet_pipeline([first, second]).run(), WAITING)
        self.assertEqual(self.attempts(), [(1, "second", "RUNNING", "PUBLISHED")])
        self.assertEqual(self.task()["attempts_used"], 1)
        self.assertEqual((first.calls, first.refused, second.calls), ([], 1, [("mul", 1)]))
        self.assertEqual(self.store.agents_down(),
                         {"first": {"status": QUOTA_EXHAUSTED, "until": 1000 + 1800, "reason": "usage limit reached"}})
        self.assertEqual(self.fake.created(), 1)

    def test_a_login_that_expired_is_retried_sooner_than_a_quota(self):
        self.approve()
        self.fleet_pipeline([Agent("first", down=AUTH_EXPIRED), Agent("second")]).run()
        self.assertEqual(self.store.agents_down()["first"]["until"], 1000 + 900)

    def test_cooldowns_can_be_configured(self):
        self.approve()
        self.fleet_pipeline([Agent("first", down=QUOTA_EXHAUSTED), Agent("second")],
                            cooldowns={QUOTA_EXHAUSTED: 60}).run()
        self.assertEqual(self.store.agents_down()["first"]["until"], 1000 + 60)

    def test_work_an_unavailable_agent_left_behind_is_not_published(self):
        self.approve()
        first = Agent("first", {"mul": [{"status": QUOTA_EXHAUSTED, "files": {"src/junk.py": "x = 1\n"}}]})
        self.fleet_pipeline([first, Agent("second")]).run()
        attempt = self.attempt()
        self.assertEqual(self.remote_git("diff", "--name-only", attempt["base_sha"], attempt["commit_sha"]),
                         "src/calc.py")

    def test_every_agent_down_leaves_the_task_waiting_and_untouched(self):
        self.approve()
        first, second = Agent("first", down=QUOTA_EXHAUSTED), Agent("second", down=AUTH_EXPIRED)
        pipeline = self.fleet_pipeline([first, second])
        self.assertEqual(pipeline.run(), WAITING)
        attempt = self.attempt()
        self.assertEqual((self.task()["state"], attempt["state"], attempt["stage"], attempt["n"]),
                         ("ACTIVE", "RUNNING", "CLAIMED", 1))
        self.assertTrue(attempt["detail"].startswith("waiting: no agent can implement: "), attempt["detail"])
        self.assertIn("first quota_exhausted, back in 30 min", attempt["detail"])
        self.assertIn("second auth_expired, back in 15 min", attempt["detail"])
        self.assertEqual((self.fake.created(), self.remote_branches()), (0, ["main"]))

        for _ in range(3):               # nobody is asked again while both cool down
            self.now[0] += 200
            pipeline.run()
        self.assertEqual((first.refused, second.refused), (1, 1))
        self.assertEqual(self.attempts(), [(1, None, "RUNNING", "CLAIMED")])

        self.now[0] = 1000 + 900         # the login cooldown is over, and that agent has its login back
        second.down = None
        self.assertEqual(pipeline.run(), WAITING)
        self.assertEqual(self.attempts(), [(1, "second", "RUNNING", "PUBLISHED")])
        self.assertEqual((first.refused, self.task()["attempts_used"]), (1, 1))

    def test_an_agent_whose_cooldown_ended_gets_one_more_try(self):
        self.approve()
        first = Agent("first", down=QUOTA_EXHAUSTED)
        pipeline = self.fleet_pipeline([first])
        pipeline.run()
        self.now[0] = 1000 + 1800
        pipeline.run()
        self.assertEqual(first.refused, 2)                                  # tried again, and refused again
        self.assertEqual(self.store.agents_down()["first"]["until"], 1000 + 1800 + 1800)
        self.assertEqual(self.attempts(), [(1, None, "RUNNING", "CLAIMED")])

    def test_a_rejected_attempt_goes_to_the_other_agent(self):
        self.approve(max_attempts=2)
        first = Agent("first", {"mul": [{"files": {"src/calc.py": BROKEN}}]})
        second = Agent("second")
        self.assertEqual(self.fleet_pipeline([first, second]).run(), WAITING)
        self.assertEqual([row[:3] for row in self.attempts()], [(1, "first", "FAILED"), (2, "second", "RUNNING")])
        self.assertEqual((first.calls, second.calls), ([("mul", 1)], [("mul", 2)]))

    def test_repair_can_stay_with_the_same_agent(self):
        self.approve(max_attempts=2)
        first = Agent("first", {"mul": [{"files": {"src/calc.py": BROKEN}}, {"files": {"src/calc.py": MUL}}]})
        second = Agent("second")
        self.fleet_pipeline([first, second], repair="same").run()
        self.assertEqual([row[1] for row in self.attempts()], ["first", "first"])
        self.assertEqual(second.calls, [])

    def test_when_both_have_failed_the_configured_order_decides_again(self):
        self.approve(max_attempts=3)
        bad = {"mul": [{"files": {"src/calc.py": BROKEN}}]}
        first = Agent("first", {"mul": [{"files": {"src/calc.py": BROKEN}}, {"files": {"src/calc.py": BROKEN}},
                                        {"files": {"src/calc.py": MUL}}]})
        second = Agent("second", bad)
        self.fleet_pipeline([first, second]).run()
        self.assertEqual([row[1] for row in self.attempts()], ["first", "second", "first"])

    def test_a_task_waiting_for_an_agent_can_be_cancelled(self):
        self.approve()
        pipeline = self.fleet_pipeline([Agent("first", down=QUOTA_EXHAUSTED)])
        pipeline.run()
        self.assertEqual(self.store.cancel(self.task()["id"]), "STOPPING")
        pipeline.run()
        self.assertEqual((self.task()["state"], self.attempts()), ("CANCELLED", [(1, None, "CANCELLED", "CLAIMED")]))


class WritingTests(FleetCase):
    hidden = {}

    def test_the_tester_is_not_the_agent_that_implements(self):
        self.approve()
        first, second = Agent("first", tests=tests_answer()), Agent("second", tests=tests_answer())
        self.fleet_pipeline([first, second], tests=True).run()
        self.assertEqual((first.answered, second.answered), ([], ["tests"]))
        self.assertEqual(self.attempt()["adapter"], "first")
        self.assertEqual(self.store.hidden(self.task()["id"])["behaviors"], ["multiplies two integers"])

    def test_independent_tests_can_be_turned_off(self):
        self.approve()
        first, second = Agent("first", tests=tests_answer()), Agent("second", tests=tests_answer())
        self.fleet_pipeline([first, second], tests=True, independent_tests=False).run()
        self.assertEqual((first.answered, second.answered), (["tests"], []))

    def test_the_implementer_writes_the_tests_when_no_other_agent_can(self):
        self.approve()
        first, second = Agent("first", tests=tests_answer()), Agent("second", down=QUOTA_EXHAUSTED)
        self.fleet_pipeline([first, second], tests=True).run()
        self.assertEqual((first.answered, second.refused), (["tests"], 1))
        self.assertEqual(self.attempt()["adapter"], "first")

    def test_the_attempt_waits_when_no_agent_can_write_the_tests(self):
        self.approve()
        first, second = Agent("first"), Agent("second", down=QUOTA_EXHAUSTED, tests=tests_answer())
        pipeline = self.fleet_pipeline([first, second], tests=True, testers=["second"])
        self.assertEqual(pipeline.run(), WAITING)
        attempt = self.attempt()
        self.assertEqual((attempt["stage"], first.calls), ("CLAIMED", []))
        self.assertTrue(attempt["detail"].startswith("waiting: no agent can write tests: second quota_exhausted"),
                        attempt["detail"])
        self.assertIsNone(self.store.hidden(self.task()["id"]))

        self.now[0] = 1000 + 1800
        second.down = None
        self.assertEqual(pipeline.run(), WAITING)
        self.assertEqual((self.attempts(), first.calls), ([(1, "first", "RUNNING", "PUBLISHED")], [("mul", 1)]))
        self.assertIsNotNone(self.store.hidden(self.task()["id"]))


    def test_a_refused_answer_sends_the_retry_to_another_tester(self):
        self.approve()
        first, second, third = Agent("first"), Agent("second", tests=EMPTY), Agent("third", tests=tests_answer())
        self.fleet_pipeline([first, second, third], tests=True).run()
        self.assertEqual((first.answered, second.answered, third.answered), ([], ["tests"], ["tests"]))
        self.assertEqual(self.store.hidden(self.task()["id"])["behaviors"], ["multiplies two integers"])
        self.assertEqual(self.attempt()["adapter"], "first")

    def test_each_refused_answer_says_whose_it_was_and_why(self):
        self.approve()
        twice = tests_answer()
        twice["tests"] = twice["tests"] * 2
        first, second, third = Agent("first"), Agent("second", tests=EMPTY), Agent("third", tests=twice)
        self.fleet_pipeline([first, second, third], tests=True).run()
        self.assertEqual(self.task()["state"], "BLOCKED")
        self.assertEqual(self.attempt()["detail"],
                         "could not write usable acceptance tests: "
                         "first answer (second): ValueError: need tests and exactly one canary file; "
                         "second answer (third): ValueError: \"tests\" lists tests/test_acceptance_mul.py twice; "
                         "give each file once; "
                         "third answer (second): ValueError: need tests and exactly one canary file")   # one per tester
        self.assertEqual(first.calls, [])
        self.assertIsNone(self.store.hidden(self.task()["id"]))

    def test_the_retry_gets_a_clean_copy_of_the_repository(self):
        self.approve()
        first, second = Agent("first"), Scribbler("second", answers=[EMPTY, tests_answer()])
        self.fleet_pipeline([first, second], tests=True).run()
        self.assertEqual(second.saw, [False, False])     # the only other tester tries again, from a fresh copy
        self.assertIsNotNone(self.store.hidden(self.task()["id"]))


class Planning(FleetCase):
    autonomy = {"level": "autonomous", "paths": ["src/**"]}

    def test_planning_moves_to_the_next_agent(self):
        first, second = Agent("first", down=QUOTA_EXHAUSTED, plan=manifest()), Agent("second", plan=manifest())
        self.store.add_goal(self.project, "add multiplication")
        self.assertEqual(self.run_with_ci(self.fleet_pipeline([first, second], plans=True)), IDLE)
        self.assertEqual((self.goal()["state"], first.refused, second.answered), ("DONE", 1, ["plan"]))
        self.assertEqual(self.attempt()["adapter"], "second")          # first is still cooling down

    def test_the_goal_waits_in_the_queue_while_no_agent_can_plan(self):
        first = Agent("first", down=AUTH_EXPIRED, plan=manifest())
        pipeline = self.fleet_pipeline([first], plans=True)
        self.store.add_goal(self.project, "add multiplication")
        for _ in range(4):
            pipeline.run()
        self.assertEqual((self.goal()["state"], self.goal()["reason"], first.refused), ("QUEUED", None, 1))
        self.assertEqual(self.store.read("phases"), [])

        self.now[0] = 1000 + 900
        first.down = None
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual((self.goal()["state"], first.answered), ("DONE", ["plan"]))

    def test_planners_follow_their_own_list(self):
        first, second = Agent("first", plan=manifest()), Agent("second", plan=manifest())
        self.store.add_goal(self.project, "add multiplication")
        self.run_with_ci(self.fleet_pipeline([first, second], plans=True, planners=["second"]))
        self.assertEqual((first.answered, second.answered), ([], ["plan"]))
        self.assertEqual(self.attempt()["adapter"], "first")                        # implementing still follows `order`


class Health(FleetCase):
    def reopen(self):
        self.store.close()
        self.store = Store(self.home / "loopn.sqlite", clock=lambda: self.now[0])

    def test_a_cooldown_survives_a_restart(self):
        self.store.agent_down("first", QUOTA_EXHAUSTED, 1000 + 1800, "limit")
        self.reopen()
        self.assertEqual(self.store.agents_down()["first"]["status"], QUOTA_EXHAUSTED)
        self.now[0] += 1800
        self.assertEqual(self.store.agents_down(), {})

    def test_a_new_report_replaces_the_old_one(self):
        self.store.agent_down("first", AUTH_EXPIRED, 1900, "logged out")
        self.store.agent_down("first", QUOTA_EXHAUSTED, 2800, "limit")
        self.assertEqual(self.store.agents_down(), {"first": {"status": QUOTA_EXHAUSTED, "until": 2800, "reason": "limit"}})

    def test_marking_an_agent_unavailable_is_one_step_and_needs_the_current_fence(self):
        self.approve()
        attempt = self.store.claim("controller-a")
        self.store.advance(attempt["id"], attempt["fence"], "WORKSPACE", adapter="first")
        with self.assertRaises(StaleFence):
            self.store.agent_unavailable(attempt["id"], attempt["fence"] + 1, "first", QUOTA_EXHAUSTED, 5000.0)
        self.assertEqual((self.store.agents_down(), self.attempt()["stage"]), ({}, "WORKSPACE"))

        self.store.agent_unavailable(attempt["id"], attempt["fence"], "first", QUOTA_EXHAUSTED, 5000.0, "limit")
        row = self.attempt()
        self.assertEqual((row["state"], row["stage"], row["adapter"]), ("RUNNING", "CLAIMED", None))
        self.assertEqual((self.task()["state"], self.task()["attempts_used"]), ("ACTIVE", 1))
        self.assertEqual(self.store.agents_down()["first"]["until"], 5000.0)

    def test_which_agents_failed_a_task(self):
        self.approve(max_attempts=3)
        pipeline = self.fleet_pipeline([Agent("first", {"mul": [{"files": {"src/calc.py": BROKEN}}]}),
                                        Agent("second", {"mul": [{"files": {"src/calc.py": BROKEN}}]})])
        pipeline.run()
        self.assertEqual(self.store.task_adapters(self.task()["id"]), ["first", "second", "first"])

    def test_fleet_refuses_names_and_settings_it_cannot_use(self):
        adapters = {"first": MockAdapter({})}
        for options in ({"order": ["second"]}, {"planners": ["second"]}, {"testers": ["first", "second"]},
                        {"repair": "sometimes"}):
            with self.assertRaises(ValueError, msg=str(options)):
                Fleet(self.store, adapters, **options)


class Outcomes(FleetCase):
    """Routing by what became of earlier attempts. Each test gives the record directly: {agent: (merged, judged)}."""

    def route(self, record, *, failed=(), **options):
        fleet = Fleet(self.store, {name: Agent(name) for name in record}, strategy="outcomes", **options)
        found = {name: {"merged": merged, "judged": judged} for name, (merged, judged) in record.items()}
        with mock.patch.object(self.store, "agent_outcomes", return_value=found), \
                mock.patch.object(self.store, "task_adapters", return_value=list(failed)):
            return fleet.route({"task_id": "task"})

    def test_the_best_record_wins_once_every_agent_has_enough_attempts(self):
        choice = self.route({"a": (2, 5), "b": (4, 5)})
        self.assertEqual((choice, choice.why), ("b", "outcomes: b, 4 of 5 judged attempts merged; best record"))

    def test_an_agent_with_too_few_attempts_is_tried_before_the_record_decides(self):
        choice = self.route({"a": (5, 5), "b": (0, 2)})
        self.assertEqual((choice, choice.why), ("b", "outcomes: b, 0 of 2 judged attempts merged; still being tried out"))

    def test_the_least_tried_agent_goes_first(self):
        self.assertEqual(self.route({"a": (0, 2), "b": (0, 1), "c": (3, 3)}), "b")

    def test_min_judged_says_how_much_evidence_is_enough(self):
        record = {"a": (1, 1), "b": (0, 0)}
        self.assertEqual(self.route(record), "b")                      # three are needed: b has none, so it is tried
        self.assertEqual(self.route(record, min_judged=0), "a")        # none are needed: a's one merge is enough
        self.assertEqual(self.route({"a": (0, 1), "b": (0, 0)}, min_judged=0), "b")

    def test_one_result_decides_little(self):
        self.assertEqual(self.route({"a": (1, 1), "b": (7, 10)}, min_judged=1), "b")     # 3/5 against 9/14

    def test_a_tie_goes_to_the_configured_order(self):
        record = {"a": (2, 4), "b": (2, 4)}
        choice = self.route(record)
        self.assertEqual((choice, choice.why), ("a", "outcomes: a, 2 of 4 judged attempts merged; first in the configured order"))
        self.assertEqual(self.route(record, order=["b", "a"]), "b")
        self.assertEqual(self.route({"a": (0, 0), "b": (0, 0)}), "a")

    def test_a_repair_goes_to_an_agent_that_has_not_failed_the_task(self):
        choice = self.route({"a": (9, 10), "b": (1, 10)}, failed=["a"])
        self.assertEqual((choice, choice.why), ("b", "outcomes: b, 1 of 10 judged attempts merged; has not failed this task"))

    def test_a_repair_can_stay_with_the_agent_that_failed_last(self):
        record = {"a": (1, 10), "b": (9, 10)}
        choice = self.route(record, failed=["b", "a"], repair="same")
        self.assertEqual((choice, choice.why),
                         ("a", "outcomes: a, 1 of 10 judged attempts merged; the agent that tried this task last"))
        self.assertEqual(self.route(record, repair="same"), "b")         # a first attempt goes by the record

    def test_an_agent_in_cooldown_is_not_chosen(self):
        self.store.agent_down("b", QUOTA_EXHAUSTED, 5000.0)
        choice = self.route({"a": (1, 10), "b": (9, 10)})
        self.assertEqual((choice, choice.why), ("a", "outcomes: a, 1 of 10 judged attempts merged; only agent available"))

    def test_when_every_agent_is_down_the_attempt_waits_for_the_first_to_return(self):
        self.store.agent_down("a", QUOTA_EXHAUSTED, 3000.0)
        self.store.agent_down("b", AUTH_EXPIRED, 2000.0)
        with self.assertRaises(AgentsUnavailable) as caught:
            self.route({"a": (1, 1), "b": (0, 1)})
        self.assertEqual(caught.exception.seconds, 1000)

    def test_the_order_strategy_does_not_look_at_the_record(self):
        fleet = Fleet(self.store, {name: Agent(name) for name in ("a", "b")})
        with mock.patch.object(self.store, "agent_outcomes", return_value={"b": {"merged": 9, "judged": 9}}) as record:
            choice = fleet.route({"task_id": "task"})
        self.assertEqual((choice, getattr(choice, "why", None)), ("a", None))
        record.assert_not_called()

    def test_the_record_is_the_configured_window(self):
        fleet = Fleet(self.store, {"a": Agent("a")}, strategy="outcomes", window=7)
        with mock.patch.object(self.store, "agent_outcomes", return_value={}) as record:
            fleet.route({"task_id": "task"})
        record.assert_called_once_with(7)

    def test_fleet_refuses_strategies_and_numbers_it_cannot_use(self):
        adapters = {"first": MockAdapter({})}
        for options in ({"strategy": "random"}, {"min_judged": -1}, {"min_judged": 1.5}, {"min_judged": True},
                        {"window": 0}, {"window": "20"}, {"min_judged": 5, "window": 4}):
            with self.assertRaises(ValueError, msg=str(options)):
                Fleet(self.store, adapters, **options)
        Fleet(self.store, adapters, strategy="outcomes", min_judged=0, window=1)
        Fleet(self.store, adapters, strategy="outcomes", min_judged=3, window=3)


class LearningFromOutcomes(FleetCase):
    """Four independent tasks and two agents: `weak` changes nothing, `strong` does the work."""
    autonomy = {"level": "autonomous", "paths": ["src/**"]}
    tasks = [(name, []) for name in ("t1", "t2", "t3", "t4")]

    def agents(self):
        return (Agent("weak", {name: [{"files": {}}] for name, _ in self.tasks}),
                Agent("strong", {name: [{"files": {"src/%s.py" % name: "x = 1\n"}}] for name, _ in self.tasks}))

    def routed(self):
        """What the pipeline recorded when it chose an agent: [(agent, why)], oldest first."""
        found = []
        for event in self.store.read("events"):
            detail = json.loads(event["detail"])
            if event["action"] == "stage" and detail.get("stage") == "WORKSPACE":
                found.append((detail["adapter"], detail.get("detail")))
        return found

    def test_an_agent_whose_work_is_rejected_stops_getting_first_attempts(self):
        self.approve(self.tasks, max_attempts=3)
        pipeline = self.fleet_pipeline(self.agents(), strategy="outcomes", min_judged=1)
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual([(a["adapter"], a["state"]) for a in self.store.read("attempts")],
                         [("weak", "FAILED"), ("strong", "DONE"), ("strong", "DONE"), ("strong", "DONE"), ("strong", "DONE")])
        self.assertEqual(self.store.agent_outcomes(),
                         {"weak": {"judged": 1, "merged": 0}, "strong": {"judged": 4, "merged": 4}})
        self.assertEqual(self.routed(), [
            ("weak", "outcomes: weak, 0 of 0 judged attempts merged; first in the configured order"),
            ("strong", "outcomes: strong, 0 of 0 judged attempts merged; has not failed this task"),
            ("strong", "outcomes: strong, 1 of 1 judged attempts merged; best record"),
            ("strong", "outcomes: strong, 2 of 2 judged attempts merged; best record"),
            ("strong", "outcomes: strong, 3 of 3 judged attempts merged; best record")])

    def test_each_way_the_pipeline_rejects_the_work_is_counted(self):
        """The store recognises rejections by their wording, so this drives the real pipeline into each one."""
        self.approve([("agent", []), ("workspace", []), ("verification", []), ("ci", [])], max_attempts=1)
        solo = Agent("solo", {"agent": [{"status": "failed", "detail": "gave up"}],
                              "workspace": [{"files": {'src/a"b.py': "x = 1\n"}}],
                              "verification": [{"files": {}}],
                              "ci": [{"files": {"src/ci.py": "x = 1\n"}}]})
        self.run_with_ci(self.fleet_pipeline([solo]), conclusion="failure")
        reasons = {task["local_id"]: task["reason"] for task in self.store.read("tasks")}
        for name, start in (("agent", "agent failed"), ("workspace", "workspace rejected: "),
                            ("verification", "verification: "), ("ci", "CI on ")):
            self.assertTrue(reasons[name].startswith(start), reasons)
        self.assertEqual(self.store.agent_outcomes(), {"solo": {"judged": 4, "merged": 0}})

    def test_without_the_strategy_the_first_agent_in_the_order_gets_every_first_attempt(self):
        self.approve(self.tasks, max_attempts=3)
        self.assertEqual(self.run_with_ci(self.fleet_pipeline(self.agents())), IDLE)
        self.assertEqual([(a["adapter"], a["state"]) for a in self.store.read("attempts")],
                         [("weak", "FAILED"), ("strong", "DONE")] * 4)
        self.assertEqual({why for _, why in self.routed()}, {None})


class WhyThisAgent(FleetCase):
    def test_the_attempt_says_why_while_it_runs(self):
        self.approve()
        pipeline = self.fleet_pipeline([Agent("first"), Agent("second")], strategy="outcomes")
        self.assertEqual(pipeline.run(), WAITING)
        self.assertEqual(self.attempt()["detail"],
                         "outcomes: first, 0 of 0 judged attempts merged; first in the configured order")

    def test_nothing_is_said_when_the_order_decides(self):
        self.approve()
        self.assertEqual(self.fleet_pipeline([Agent("first"), Agent("second")]).run(), WAITING)
        self.assertIsNone(self.attempt()["detail"])


class TwoScriptedAgents(CliCase):
    """Two scripted agents named in the config, in this order. The first reports that it is out of quota."""
    first = {"mul": [{"status": "quota_exhausted"}]}
    second = GOOD

    def setUp(self):
        super().setUp()
        (self.root / "first.json").write_text(json.dumps(self.first))
        (self.root / "second.json").write_text(json.dumps(self.second))
        self.config.write_text(self.config.read_text().replace(
            '[adapter]\nkind = "mock"\nscript = "mock.json"\n',
            '[agents.first]\nkind = "mock"\nscript = "first.json"\n'
            '[agents.second]\nkind = "mock"\nscript = "second.json"\n'
            '[routing]\norder = ["first", "second"]\n'))

    def asked(self, name):
        return self.query("SELECT count(*) FROM events WHERE entity='agent' AND entity_id='%s'" % name)[0][0]


class SecondAgentTakesOver(TwoScriptedAgents):
    def test_the_attempt_moves_to_the_second_agent_and_status_says_why(self):
        self.approve()
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "waiting")
        self.assertEqual(self.query("SELECT n, adapter, state, stage FROM attempts"),
                         [(1, "second", "RUNNING", "PUBLISHED")])
        status = self.loopn("status").stdout
        self.assertIn("agent first      unavailable: quota_exhausted, back in 30 min", status)
        self.assertIn("PUBLISHED", status)
        agents = self.loopn("agents").stdout
        self.assertIn("first      scripted", agents)
        self.assertIn("first      unavailable: quota_exhausted, back in 30 min", agents)
        self.assertIn("second     scripted", agents)
        self.assertNotIn("second     unavailable", agents)

    def test_the_run_goes_on_to_a_merged_pull_request(self):
        self.approve()
        self.loopn("run", "--once")
        self.fake.set_check(self.fake.pulls[1]["head_sha"], "ci", "success")
        self.loopn("run", "--once")
        self.fake.merge(1)
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "idle")
        status = self.loopn("status").stdout
        self.assertIn("COMPLETED", status)
        self.assertIn("agent second     1 of 1 judged attempts merged", status)
        self.assertNotIn("agent first      1 of", status)


class RoutingByOutcomes(TwoScriptedAgents):
    def setUp(self):
        super().setUp()
        self.config.write_text(self.config.read_text().replace(
            'order = ["first", "second"]', 'order = ["first", "second"]\nstrategy = "outcomes"\nmin_judged = 1'))

    def test_status_says_why_the_agent_was_chosen(self):
        self.approve()
        self.loopn("run", "--once")
        self.assertIn("outcomes: second, 0 of 0 judged attempts merged; only agent available", self.loopn("status").stdout)


class EveryAgentDown(TwoScriptedAgents):
    second = {"mul": [{"status": "auth_expired"}]}

    def test_the_attempt_waits_and_status_says_for_whom(self):
        self.approve()
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "waiting")
        self.assertEqual(self.query("SELECT n, adapter, state, stage FROM attempts"), [(1, None, "RUNNING", "CLAIMED")])
        status = self.loopn("status").stdout
        self.assertIn("agent first      unavailable: quota_exhausted, back in 30 min", status)
        self.assertIn("agent second     unavailable: auth_expired, back in 15 min", status)
        self.assertIn("waiting: no agent can implement", status)
        self.assertEqual(self.branches(), ["main"])

    def test_nobody_is_asked_again_while_they_cool_down(self):
        self.approve()
        self.loopn("run", "--once")
        for _ in range(2):
            self.assertEqual(self.loopn("run", "--once").stdout.strip(), "waiting")
        self.assertEqual((self.asked("first"), self.asked("second")), (1, 1))
        self.assertEqual(self.query("SELECT n, state, stage FROM attempts"), [(1, "RUNNING", "CLAIMED")])


class ConfigurationMistakes(CliCase):
    def rewrite(self, old, new):
        self.config.write_text(self.config.read_text().replace(old, new))

    def refused(self, expect):
        failed = self.loopn("agents")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn(expect, failed.stderr)

    def test_both_forms_of_agent_config_are_refused(self):
        self.rewrite("[planner]", '[agents.other]\nkind = "mock"\n[planner]')
        self.refused("not both")

    def test_routing_must_name_agents_that_exist(self):
        self.rewrite('[adapter]\nkind = "mock"\nscript = "mock.json"\n',
                     '[agents.mock]\nkind = "mock"\nscript = "mock.json"\n[routing]\norder = ["claude"]\n')
        self.refused("routing: unknown or missing agent: claude")

    def routing(self, *lines):
        self.rewrite('[adapter]\nkind = "mock"\nscript = "mock.json"\n',
                     '[agents.mock]\nkind = "mock"\nscript = "mock.json"\n[routing]\n' + "\n".join(lines) + "\n")

    def test_a_routing_strategy_that_does_not_exist_is_refused(self):
        self.routing('strategy = "random"')
        self.refused("routing: strategy must be one of: order, outcomes")

    def test_routing_numbers_must_be_whole_and_fit_together(self):
        original = self.config.read_text()
        for lines, expect in ((['min_judged = -1'], "min_judged must be a whole number, at least 0"),
                              (['window = 0'], "window must be a whole number, at least 1"),
                              (['window = "20"'], "window must be a whole number, at least 1"),
                              (['min_judged = 5', 'window = 4'], "window must be at least min_judged")):
            self.config.write_text(original)
            self.routing(*lines)
            self.refused("routing: " + expect)

    def test_an_unknown_kind_is_refused(self):
        self.rewrite('[adapter]\nkind = "mock"', '[adapter]\nkind = "gpt"')
        self.refused("unknown agent kind: gpt")


class RealAgentsOnTheCommandLine(CliCase):
    """Claude and Codex (stand-in CLIs) in the sandbox, named in the config: planning, writing tests, implementing."""
    level = "autonomous"
    hidden = {"unused": {}}          # turns acceptance tests on; the [tester] table is replaced below

    def setUp(self):
        if not SANDBOX:
            if REQUIRED:
                self.fail("sandbox required but unavailable")
            self.skipTest("no usable bubblewrap")
        super().setUp()
        for name in ("claude-login", "codex-login"):
            (self.root / name).mkdir()
        text = self.config.read_text().replace('[adapter]\nkind = "mock"\nscript = "mock.json"\n', "\n".join([
            '[agents.claude]', 'binary = "%s"' % (HERE / "fake_claude" / "claude"),
            'config_dir = "%s"' % (self.root / "claude-login"),
            '[agents.codex]', 'binary = "%s"' % (HERE / "fake_codex" / "codex"),
            'config_dir = "%s"' % (self.root / "codex-login"),
            '[routing]', 'order = ["claude", "codex"]', '']))
        text = text.replace('[planner]\nkind = "mock"\nplans = "plans.json"\n', '[planner]\nagents = ["claude", "codex"]\n')
        text = text.replace('[tester]\nkind = "mock"\ntests = "hidden.json"\n', '[tester]\nagents = ["codex", "claude"]\n')
        text = text.replace('[policy.autonomy]\nlevel = "autonomous"\n',
                            '[policy.autonomy]\nlevel = "autonomous"\npaths = ["src/**"]\n')
        self.config.write_text(text)
        self.assertEqual(self.loopn("project", "add").returncode, 0)
        self.assertEqual(self.loopn("goal", "add", self.goal_text).returncode, 0)

    def run_to_the_end(self):
        for _ in range(8):
            done = self.loopn("run", "--once")
            self.assertEqual(done.returncode, 0, done.stderr)
            for pull in self.fake.pulls.values():
                if pull["state"] == "open" and pull["head_sha"] not in self.fake.checks:
                    self.fake.set_check(pull["head_sha"], "ci", "success")
            if done.stdout.strip() == "idle":
                return
        self.fail("the goal did not finish: " + self.loopn("status").stdout)

    def merged(self):
        return git(self.root, "--git-dir", str(self.remote), "show", "--name-only", "--format=", "main")

    def test_agents_command_checks_each_agent_in_the_sandbox(self):
        agents = self.loopn("agents").stdout
        self.assertRegex(agents, r"claude\s+starts in the sandbox: ")
        self.assertRegex(agents, r"codex\s+starts in the sandbox: ")
        self.assertIn("codex-cli 0.0.0-test", agents)

    def test_claude_implements_what_codex_wrote_the_tests_for(self):
        self.run_to_the_end()
        self.assertEqual(self.query("SELECT adapter, state FROM attempts"), [("claude", "DONE")])
        self.assertEqual(self.query("SELECT state FROM goals"), [("DONE",)])
        self.assertIn("acceptance tests: 1 file", self.loopn("status").stdout)
        self.assertEqual(self.merged(), "src/calc.py\ntests/test_acceptance_mul.py")

    def test_codex_does_everything_when_claude_has_no_quota(self):
        (self.root / "claude-login" / "OUT_OF_QUOTA").write_text("")
        self.run_to_the_end()
        self.assertEqual(self.query("SELECT adapter, state FROM attempts"), [("codex", "DONE")])
        self.assertEqual(self.query("SELECT state FROM goals"), [("DONE",)])
        self.assertIn("agent claude     unavailable: quota_exhausted", self.loopn("status").stdout)
        self.assertEqual(self.merged(), "src/calc.py\ntests/test_acceptance_mul.py")


if __name__ == "__main__":
    unittest.main()
