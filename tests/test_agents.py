"""Which agent does which job, and what happens when one is out of quota or logged out."""
import json
import os
from pathlib import Path
import unittest

from loopn import Store
from loopn.adapters import AUTH_EXPIRED, QUOTA_EXHAUSTED, AdapterUnavailable, MockAdapter, Result
from loopn.agents import Fleet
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
        self.assertIn("COMPLETED", self.loopn("status").stdout)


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
