"""A plan approved once and then not any more: its approval ran out, or the project's policy changed after it was given.
The owner approves the same plan again, for the same manifest hash and under the policy as it is now."""
import json
import sqlite3
import unittest

from loopn import ApprovalLost, Conflict
from loopn.pipeline import IDLE, WAITING

from support import MUL, CliCase, PipelineCase, manifest

WEEK = 7 * 86400
GOAL = "add multiplication"
GOOD = {"mul": [{"files": {"src/calc.py": MUL}}]}
AUTONOMOUS = {"level": "autonomous", "paths": ["src/**"], "max_tasks": 3}
TWO = [("mul", []), ("square", [])]


class Plans(PipelineCase):
    autonomy = {"level": "assisted"}

    def phase(self):
        return self.store.read("phases")[-1]

    def approvals(self):
        return [(row["state"], row["principal"], row["subject_hash"], row["policy_hash"])
                for row in self.store.read("approvals")]

    def policy_hash(self):
        return self.store.read("projects")[0]["policy_hash"]

    def lapse(self):
        self.now[0] += WEEK + 1

    def change_policy(self, **changes):
        return self.store.change_policy(self.project, {**self.policy, **changes})

    def block(self, local_id, reason):
        with self.store.tx() as cursor:
            cursor.execute("UPDATE tasks SET state='BLOCKED',reason=? WHERE local_id=?", (reason, local_id))


class AfterTheApprovalRanOut(Plans):
    def test_the_task_waits_unclaimed_and_the_plan_is_listed_with_why(self):
        self.approve()
        self.lapse()
        self.assertEqual(self.pipeline(GOOD).run(), IDLE)
        self.assertEqual((self.task()["state"], self.store.read("attempts")), ("QUEUED", []))
        self.assertEqual(self.store.lost_approvals(),
                         [{"id": self.phase()["id"], "hash": self.phase()["hash"], "why": "the approval ran out"}])

    def test_approving_again_binds_the_same_manifest_to_the_policy_as_it_is_and_the_task_goes_on(self):
        self.approve()
        first = self.phase()
        self.lapse()
        pipeline = self.pipeline(GOOD)
        done = self.store.reapprove(first["id"], "owner")
        until = self.now[0] + WEEK
        self.assertEqual(done, {"phase": first["id"], "hash": first["hash"], "until": until, "queued": [], "blocked": [],
                                "goal": None})
        phase = self.phase()
        self.assertEqual((phase["state"], phase["hash"], phase["authorized_until"], phase["version"]),
                         ("APPROVED", first["hash"], until, first["version"] + 1))
        self.assertEqual(self.approvals(), [("GRANTED", "owner", first["hash"], self.policy_hash()),
                                            ("GRANTED", "owner", first["hash"], self.policy_hash())])
        self.assertEqual(self.store.lost_approvals(), [])
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual((self.task()["state"], self.fake.merges), ("COMPLETED", 1))

    def test_the_approval_is_one_of_its_own_and_says_who_gave_it(self):
        self.approve()
        self.lapse()
        self.store.reapprove(self.phase()["id"], "someone else")
        first, second = self.store.read("approvals")
        self.assertEqual((first["principal"], second["principal"]), ("owner", "someone else"))
        self.assertGreater(second["decided"], first["decided"])
        events = [(row["entity"], row["action"]) for row in self.store.read("events")]
        self.assertIn(("phase", "approved_again"), events)
        self.assertEqual(events.count(("approval", "granted")), 2)

    def test_a_task_that_lost_its_approval_with_a_pull_request_open_is_taken_up_with_retry(self):
        self.approve()
        pipeline = self.pipeline(GOOD)
        self.assertEqual(pipeline.run(), WAITING)                    # published, and waiting for CI
        pull = self.attempt()["pr_number"]
        self.lapse()
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual((self.task()["state"], self.task()["reason"]), ("BLOCKED", "authorization lost"))

        with self.assertRaises(ApprovalLost) as caught:
            self.store.retry(self.task()["id"])
        self.assertEqual((caught.exception.phase, caught.exception.hash), (self.phase()["id"], self.phase()["hash"]))
        self.assertEqual(str(caught.exception), "task mul cannot go on: the approval of its plan has run out")

        done = self.store.reapprove(self.phase()["id"], "owner")
        self.assertEqual((done["queued"], done["blocked"]), ([], [("mul", "authorization lost")]))   # for retry to take up
        self.assertEqual(self.task()["state"], "BLOCKED")
        self.assertEqual(self.store.retry(self.task()["id"])["how"], "resumed")
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual((self.task()["state"], self.fake.created(), self.fake.merges), ("COMPLETED", 1, 1))
        self.assertTrue(self.fake.pulls[pull]["merged"])

    def test_it_is_refused_while_the_approval_is_in_force_and_records_nothing(self):
        self.approve()
        before = (self.approvals(), self.phase())
        with self.assertRaisesRegex(Conflict, "still in force"):
            self.store.reapprove(self.phase()["id"], "owner")
        self.assertEqual((self.approvals(), self.phase()), before)

    def test_the_day_before_it_runs_out_nothing_is_lost_and_the_moment_it_does_the_plan_is_listed(self):
        self.approve()
        self.now[0] += WEEK - 1
        self.assertEqual(self.store.lost_approvals(), [])
        self.now[0] += 1
        self.assertEqual([lost["why"] for lost in self.store.lost_approvals()], ["the approval ran out"])


class WhoCanBeApprovedAgain(Plans):
    def test_a_plan_that_has_not_been_approved_before_is_approved_not_approved_again(self):
        phase = self.store.phase(self.project, 1, manifest())
        with self.assertRaisesRegex(Conflict, "not approved before"):
            self.store.reapprove(phase, "owner")
        self.change_policy(max_file_bytes=10)                         # it goes on waiting, and is approved as before
        self.assertEqual(self.phase()["state"], "AWAITING_APPROVAL")
        with self.assertRaisesRegex(Conflict, "not approved before"):
            self.store.reapprove(phase, "owner")
        self.assertEqual(self.store.lost_approvals(), [])

    def test_a_plan_a_newer_one_has_replaced_is_not_approved_again(self):
        self.approve()
        old = self.phase()["id"]
        self.lapse()
        self.approve()                                               # revision 2
        with self.assertRaisesRegex(Conflict, "newer plan has taken its place"):
            self.store.reapprove(old, "owner")
        self.assertEqual(self.store.lost_approvals(), [])

    def test_an_older_paused_plan_is_not_approved_again_beside_a_newer_one(self):
        self.approve()
        old = self.phase()["id"]
        self.change_policy(max_file_bytes=10)
        self.store.phase(self.project, 2, manifest())                # waits for its approval
        with self.assertRaisesRegex(Conflict, "newer plan has taken its place"):
            self.store.reapprove(old, "owner")
        self.assertEqual(self.store.lost_approvals(), [])

    def test_a_plan_with_no_task_left_is_neither_listed_nor_approved_again(self):
        self.approve()
        self.assertEqual(self.run_with_ci(self.pipeline(GOOD)), IDLE)
        self.assertEqual(self.task()["state"], "COMPLETED")
        self.lapse()
        self.assertEqual(self.store.lost_approvals(), [])
        with self.assertRaisesRegex(Conflict, "no task of this plan is left"):
            self.store.reapprove(self.phase()["id"], "owner")

    def test_a_task_that_is_cancelled_is_not_a_task_left(self):
        self.approve()
        self.store.cancel(self.task()["id"])
        self.lapse()
        self.assertEqual(self.store.lost_approvals(), [])

    def test_an_unknown_plan_and_a_bad_principal(self):
        with self.assertRaisesRegex(Conflict, "unknown phase"):
            self.store.reapprove("0" * 32, "owner")
        self.approve()
        self.lapse()
        for principal in ("", "  ", None):
            with self.assertRaises(ValueError):
                self.store.reapprove(self.phase()["id"], principal)
        self.assertEqual(len(self.store.read("approvals")), 1)

    def test_a_plan_that_was_rejected_is_not_approved_again(self):
        phase = self.store.phase(self.project, 1, manifest())
        self.store.decide(self.store.request_approval(phase, "owner"), "owner", grant=False)
        with self.assertRaisesRegex(Conflict, "not approved before"):
            self.store.reapprove(phase, "owner")


class AfterThePolicyChanged(Plans):
    def test_a_plan_still_waiting_goes_on_waiting_under_the_new_policy_and_an_old_request_is_stale(self):
        phase = self.store.phase(self.project, 1, manifest())
        old = self.store.request_approval(phase, "owner")
        before, old_policy = self.phase(), self.policy_hash()
        self.assertEqual(self.change_policy(ci_timeout_minutes=60), {"plans": 0, "tasks": 0, "waiting": 1})
        self.assertNotEqual(self.policy_hash(), old_policy)
        self.assertEqual((self.phase()["state"], self.phase()["policy_hash"], self.phase()["version"] > before["version"]),
                         ("AWAITING_APPROVAL", self.policy_hash(), True))
        self.assertEqual(self.phase()["hash"], before["hash"])
        with self.assertRaises(Conflict):
            self.store.decide(old, "owner", grant=True)                # asked under the old policy: no longer decidable
        self.assertEqual(self.store.read("tasks"), [])
        self.assertEqual(self.store.lost_approvals(), [])
        self.assertEqual(self.store.approve(phase, "owner"), "GRANTED")
        self.assertEqual([row[3] for row in self.approvals() if row[0] == "GRANTED"], [self.policy_hash()])
        self.assertEqual((self.phase()["state"], self.task()["state"]), ("APPROVED", "QUEUED"))
        self.assertEqual(self.run_with_ci(self.pipeline(GOOD)), IDLE)
        self.assertEqual((self.task()["state"], self.fake.merges), ("COMPLETED", 1))

    def test_the_plan_is_paused_its_queued_tasks_blocked_and_approving_again_undoes_both(self):
        self.approve()
        first = self.phase()
        old_policy = self.policy_hash()
        self.assertEqual(self.change_policy(ci_timeout_minutes=60), {"plans": 1, "tasks": 1, "waiting": 0})
        self.assertNotEqual(self.policy_hash(), old_policy)
        self.assertEqual((self.phase()["state"], self.task()["state"], self.task()["reason"]),
                         ("PAUSED", "BLOCKED", "policy changed"))
        pipeline = self.pipeline(GOOD)
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.store.read("attempts"), [])
        self.assertEqual(self.store.lost_approvals(),
                         [{"id": first["id"], "hash": first["hash"], "why": "the project's policy changed"}])

        done = self.store.reapprove(first["id"], "owner")
        self.assertEqual((done["queued"], done["blocked"]), (["mul"], []))
        self.assertEqual((self.phase()["state"], self.phase()["policy_hash"]), ("APPROVED", self.policy_hash()))
        self.assertEqual((self.task()["state"], self.task()["reason"]), ("QUEUED", None))
        self.assertEqual([row[3] for row in self.approvals()], [old_policy, self.policy_hash()])      # not the old one
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual((self.task()["state"], self.fake.merges), ("COMPLETED", 1))

    def test_a_policy_stored_without_a_later_setting_is_the_same_policy(self):
        self.approve()
        old = {key: value for key, value in self.store.read("projects")[0]["policy"].items() if key != "acceptance"} \
            if isinstance(self.store.read("projects")[0]["policy"], dict) else json.loads(self.store.read("projects")[0]["policy"])
        old.pop("acceptance", None)
        with self.store.tx() as cursor:                   # a project registered before the setting existed
            cursor.execute("UPDATE projects SET policy=?,policy_hash=?", (json.dumps(old, sort_keys=True), "0" * 64))
        before = (self.phase(), self.task())
        self.assertIsNone(self.store.change_policy(self.project, self.policy))
        self.assertEqual((self.phase(), self.task()), before)

    def test_the_same_policy_changes_nothing(self):
        self.approve()
        before = (self.phase(), self.task(), self.policy_hash(), len(self.store.read("events")))
        self.assertIsNone(self.change_policy())
        self.assertEqual((self.phase(), self.task(), self.policy_hash(), len(self.store.read("events"))), before)
        self.assertEqual(self.store.lost_approvals(), [])

    def test_a_policy_with_nothing_waiting_or_approved_changes_and_pauses_nothing(self):
        self.assertEqual(self.change_policy(ci_timeout_minutes=60), {"plans": 0, "tasks": 0, "waiting": 0})

    def test_an_unknown_project_is_refused(self):
        with self.assertRaisesRegex(Conflict, "unknown project"):
            self.store.change_policy("0" * 32, self.policy)

    def test_only_the_tasks_blocked_by_the_policy_are_queued_again(self):
        self.approve(TWO)
        self.block("square", "review: a reviewer asked for changes")
        self.change_policy(ci_timeout_minutes=60)
        self.assertEqual({t["local_id"]: (t["state"], t["reason"]) for t in self.store.read("tasks")},
                         {"mul": ("BLOCKED", "policy changed"), "square": ("BLOCKED", "review: a reviewer asked for changes")})
        done = self.store.reapprove(self.phase()["id"], "owner")
        self.assertEqual((done["queued"], done["blocked"]), (["mul"], [("square", "review: a reviewer asked for changes")]))
        self.assertEqual({t["local_id"]: t["state"] for t in self.store.read("tasks")},
                         {"mul": "QUEUED", "square": "BLOCKED"})

    def test_a_completed_task_stays_completed(self):
        self.approve(TWO)
        with self.store.tx() as cursor:
            cursor.execute("UPDATE tasks SET state='COMPLETED' WHERE local_id='mul'")
        self.change_policy(ci_timeout_minutes=60)
        self.store.reapprove(self.phase()["id"], "owner")
        self.assertEqual({t["local_id"]: t["state"] for t in self.store.read("tasks")},
                         {"mul": "COMPLETED", "square": "QUEUED"})

    def test_a_policy_changed_twice_is_approved_under_the_last(self):
        self.approve()
        self.change_policy(ci_timeout_minutes=60)
        self.change_policy(ci_timeout_minutes=90)
        self.store.reapprove(self.phase()["id"], "owner")
        self.assertEqual(self.phase()["policy_hash"], self.policy_hash())
        self.assertEqual(json.loads(self.store.read("projects")[0]["policy"])["ci_timeout_minutes"], 90)

    def test_retry_names_no_command_for_a_paused_plan_that_a_newer_one_has_replaced(self):
        self.approve()
        self.change_policy(ci_timeout_minutes=60)                     # the plan is paused, its task blocked
        self.store.phase(self.project, 2, manifest())                 # and a newer plan takes its place
        self.assertEqual(self.store.lost_approvals(), [])
        with self.assertRaisesRegex(Conflict, "task mul cannot go on: its plan is paused, not approved") as caught:
            self.store.retry(self.task()["id"])
        self.assertNotIsInstance(caught.exception, ApprovalLost)

    def test_approving_again_after_the_policy_changed_back_is_still_needed(self):
        self.approve()
        self.change_policy(ci_timeout_minutes=60)
        self.change_policy()                                          # the old policy again, which is a change too
        self.assertEqual(self.phase()["state"], "PAUSED")
        self.assertEqual(len(self.store.lost_approvals()), 1)


class ForAGoal(Plans):
    autonomy = AUTONOMOUS
    plans = {GOAL: manifest(TWO)}

    def started(self):
        self.store.add_goal(self.project, GOAL)
        pipeline = self.pipeline({**GOOD, "square": [{"files": {"src/square.py": "def square(x):\n    return x * x\n"}}]})
        pipeline.tick()                                              # planned
        pipeline.tick()                                              # approved by Loopn
        self.assertEqual((self.goal()["state"], self.phase()["state"]), ("RUNNING", "APPROVED"))
        return pipeline

    def test_the_goal_blocked_by_the_policy_goes_on_when_the_plan_is_approved_again(self):
        pipeline = self.started()
        self.change_policy(ci_timeout_minutes=60)
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.goal()["state"], "BLOCKED")
        self.assertEqual(self.goal()["reason"], "task mul: policy changed")
        done = self.store.reapprove(self.phase()["id"], "owner")
        self.assertEqual((done["queued"], done["goal"]), (["mul", "square"], GOAL))
        self.assertEqual((self.goal()["state"], self.goal()["reason"]), ("RUNNING", None))
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual((self.goal()["state"], self.fake.merges), ("DONE", 2))

    def test_the_goal_stays_blocked_while_a_task_of_its_plan_is_blocked_for_another_reason(self):
        pipeline = self.started()
        self.block("square", "review: a reviewer asked for changes")
        self.change_policy(ci_timeout_minutes=60)
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.goal()["state"], "BLOCKED")
        done = self.store.reapprove(self.phase()["id"], "owner")
        self.assertEqual((done["goal"], self.goal()["state"]), (None, "BLOCKED"))

    def test_a_goal_that_is_not_blocked_is_left_as_it_is(self):
        self.started()
        self.lapse()
        self.assertEqual(self.goal()["state"], "RUNNING")
        done = self.store.reapprove(self.phase()["id"], "owner")
        self.assertEqual((done["goal"], self.goal()["state"]), (None, "RUNNING"))

    def planned(self):
        self.store.add_goal(self.project, GOAL)
        pipeline = self.pipeline({**GOOD, "square": [{"files": {"src/square.py": "def square(x):\n    return x * x\n"}}]})
        pipeline.tick()                                              # planned, and not approved yet
        self.assertEqual((self.goal()["state"], self.phase()["state"]), ("PLANNED", "AWAITING_APPROVAL"))
        return pipeline

    def test_a_plan_waiting_when_the_policy_changed_is_approved_by_loopn_under_the_new_one(self):
        pipeline = self.planned()
        self.change_policy(ci_timeout_minutes=60)
        self.assertEqual((self.goal()["state"], self.phase()["state"]), ("PLANNED", "AWAITING_APPROVAL"))
        pipeline.tick()
        self.assertEqual((self.goal()["state"], self.phase()["state"], self.phase()["policy_hash"]),
                         ("RUNNING", "APPROVED", self.policy_hash()))
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual((self.goal()["state"], self.fake.merges), ("DONE", 2))

    def test_a_plan_waiting_when_the_limits_shrank_goes_to_the_owner_who_approves_it(self):
        pipeline = self.planned()
        self.change_policy(autonomy={**AUTONOMOUS, "max_tasks": 1})
        pipeline.tick()
        self.assertEqual((self.goal()["state"], self.phase()["state"]), ("NEEDS_OWNER", "AWAITING_APPROVAL"))
        self.assertEqual(self.store.approve(self.phase()["id"], "owner"), "GRANTED")
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual((self.goal()["state"], self.fake.merges), ("DONE", 2))

    def waiting_for_the_owner(self, **changes):
        pipeline = self.planned()
        self.change_policy(**changes)
        pipeline.tick()
        self.assertEqual((self.goal()["state"], self.phase()["state"]), ("NEEDS_OWNER", "AWAITING_APPROVAL"))
        return pipeline

    def goal_states(self):
        return [json.loads(row["detail"]) for row in self.store.read("events")
                if row["entity"] == "goal" and row["action"] == "state"]

    def test_a_plan_waiting_for_the_owner_goes_ahead_when_the_level_becomes_autonomous(self):
        pipeline = self.waiting_for_the_owner(autonomy={**AUTONOMOUS, "level": "supervised"})
        self.assertEqual(self.goal()["reason"], "autonomy level is supervised")
        self.change_policy(autonomy=AUTONOMOUS)
        pipeline.tick()
        self.assertEqual((self.goal()["state"], self.phase()["state"]), ("RUNNING", "APPROVED"))
        self.assertEqual([(state, principal) for state, principal, _, _ in self.approvals()],
                         [("GRANTED", "loopn:autonomy")])
        self.assertEqual(self.run_with_ci(pipeline), IDLE)
        self.assertEqual((self.goal()["state"], self.fake.merges), ("DONE", 2))

    def test_a_plan_waiting_for_the_owner_goes_ahead_when_the_limits_grow(self):
        pipeline = self.waiting_for_the_owner(autonomy={**AUTONOMOUS, "max_tasks": 1})
        self.assertIn("the limit is 1", self.goal()["reason"])
        self.change_policy(autonomy=AUTONOMOUS)
        pipeline.tick()
        self.assertEqual((self.goal()["state"], self.phase()["state"]), ("RUNNING", "APPROVED"))

    def test_the_reason_a_plan_waits_follows_the_policy_and_is_recorded_once(self):
        pipeline = self.waiting_for_the_owner(autonomy={**AUTONOMOUS, "level": "supervised"})
        for _ in range(3):
            pipeline.tick()
        self.assertEqual(self.goal_states(), [{"state": "NEEDS_OWNER", "reason": "autonomy level is supervised"}])
        self.change_policy(autonomy={**AUTONOMOUS, "level": "assisted"})
        pipeline.tick()
        pipeline.tick()
        self.assertEqual((self.goal()["state"], self.goal()["reason"]), ("NEEDS_OWNER", "autonomy level is assisted"))
        self.assertEqual([state["reason"] for state in self.goal_states()],
                         ["autonomy level is supervised", "autonomy level is assisted"])
        self.assertEqual(self.approvals(), [])


class FromTheCommandLine(CliCase):
    def lapse(self):
        db = sqlite3.connect(self.home / "loopn.sqlite")
        db.execute("UPDATE phases SET authorized_until=1")
        db.commit()
        db.close()

    def change_policy(self):
        self.config.write_text(self.config.read_text().replace('required_checks = ["ci"]',
                                                               'required_checks = ["ci"]\nci_timeout_minutes = 130'))

    def command(self):
        return "loopn approve %s %s" % (self.phase, self.digest)

    def test_a_project_added_twice_is_not_an_error_and_has_the_same_id(self):
        first = self.loopn("project", "add")
        again = self.loopn("project", "add")
        self.assertEqual((first.returncode, again.returncode, again.stderr), (0, 0, ""))
        self.assertEqual(again.stdout.splitlines(), [first.stdout.strip(), "already registered; the policy is the one in use"])

    def test_a_changed_policy_is_applied_by_adding_the_project_again(self):
        self.approve()
        self.change_policy()
        warned = self.loopn("run", "--once")
        self.assertEqual((warned.returncode, warned.stdout.strip()), (0, "waiting"))
        self.assertIn("warning: the [policy] in the configuration is not the policy this project runs with", warned.stderr)
        self.assertEqual(self.fake.created(), 1)                       # it went on under the policy it had

        applied = self.loopn("project", "add")
        self.assertEqual(applied.returncode, 0)
        self.assertRegex(applied.stdout, r"^[0-9a-f]{32}\npolicy changed; plans paused: 1, queued tasks blocked: 0\. ")
        status = self.loopn("status").stdout
        self.assertIn("plan  approved before, but the project's policy changed: " + self.command(), status)

    def test_a_plan_waiting_for_its_first_approval_when_the_policy_changed_is_approved_as_before(self):
        self.assertEqual(self.loopn("project", "add").returncode, 0)
        phase, digest = (lambda out: (out[1], out[-1]))(self.loopn("propose", str(self.root / "manifest.json")).stdout.split())
        self.change_policy()
        applied = self.loopn("project", "add")
        self.assertRegex(applied.stdout, r"^[0-9a-f]{32}\npolicy changed; plans waiting for approval: 1, still waiting, "
                                         r"now under the new policy\n$")
        status = self.loopn("status").stdout
        self.assertIn("plan  awaiting your approval: loopn approve %s %s" % (phase, digest), status)
        self.assertNotIn("approved before", status)
        granted = self.loopn("approve", phase, digest)
        self.assertEqual((granted.returncode, granted.stdout.strip()), (0, "GRANTED"))
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "waiting")
        self.assertEqual(self.fake.created(), 1)

    def test_a_changed_policy_with_no_plan_says_so(self):
        self.assertEqual(self.loopn("project", "add").returncode, 0)
        self.change_policy()
        self.assertEqual(self.loopn("project", "add").stdout.splitlines()[1],
                         "policy changed; no plan was approved or waiting for approval")

    def test_the_plan_is_approved_again_for_its_exact_hash_and_the_task_goes_on(self):
        self.approve()
        self.change_policy()
        self.assertEqual(self.loopn("project", "add").returncode, 0)
        self.assertRegex(self.loopn("status").stdout, r"mul +BLOCKED +- +pr=- +policy changed")
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "idle")
        self.assertEqual(self.branches(), ["main"])

        wrong = self.loopn("approve", self.phase, "0" * 64)
        self.assertNotEqual(wrong.returncode, 0)
        self.assertIn("hash does not match the proposed manifest; nothing approved", wrong.stderr)
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "idle")

        granted = self.loopn("approve", self.phase, self.digest)
        self.assertEqual(granted.returncode, 0, granted.stderr)
        first, plan, until, *rest = granted.stdout.splitlines()
        self.assertEqual((first, plan), ("GRANTED", "tasks mul; may change src/**; up to 1 attempts each"))
        self.assertRegex(until, r"^approved again under the project's current policy, until \d{4}-\d\d-\d\d \d\d:\d\d UTC$")
        self.assertEqual(rest, ["mul: queued again"])
        self.assertNotIn("approved before", self.loopn("status").stdout)

        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "waiting")
        self.fake.set_check(self.fake.pulls[1]["head_sha"], "ci", "success")
        self.loopn("run", "--once")
        self.fake.merge(1)
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "idle")
        self.assertIn("COMPLETED", self.loopn("status").stdout)

    def test_an_approval_that_ran_out_is_listed_and_approved_again_the_same_way(self):
        self.approve()
        self.lapse()
        self.assertIn("plan  approved before, but the approval ran out: " + self.command(), self.loopn("status").stdout)
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "idle")
        self.assertEqual(self.fake.created(), 0)
        granted = self.loopn("approve", self.phase, self.digest)
        self.assertEqual(granted.stdout.splitlines()[0], "GRANTED")
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "waiting")
        self.assertEqual(self.fake.created(), 1)

    def test_retry_says_how_to_approve_the_plan_again(self):
        self.approve()
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "waiting")
        self.lapse()
        self.expire_lease()
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "idle")
        self.assertIn("authorization lost", self.loopn("status").stdout)

        refused = self.loopn("retry", "mul")
        self.assertEqual(refused.returncode, 1)
        self.assertEqual(refused.stdout, "")
        self.assertEqual(refused.stderr, "error: task mul cannot go on: the approval of its plan has run out.\n"
                                         "Approve the plan again: %s\n" % self.command())
        self.assertEqual(self.loopn("approve", self.phase, self.digest).stdout.splitlines()[-1],
                         "mul: still blocked (authorization lost); `loopn retry mul` takes it up")
        self.assertEqual(self.loopn("retry", "mul").stdout.strip(), "mul: attempt 1 of 1 goes on from PUBLISHED (pull request #1)")

    def test_a_plan_in_force_cannot_be_approved_again_and_a_rejection_is_not_one(self):
        self.approve()
        again = self.loopn("approve", self.phase, self.digest)
        self.assertEqual(again.returncode, 1)
        self.assertEqual(again.stderr, "error: the approval of this plan is still in force\n")
        self.lapse()
        rejected = self.loopn("approve", self.phase, self.digest, "--reject")
        self.assertEqual(rejected.returncode, 1)
        self.assertIn("phase not awaiting approval", rejected.stderr)
        self.assertIn("approved before", self.loopn("status").stdout)

    def test_a_run_with_the_policy_it_was_registered_with_says_nothing(self):
        self.approve()
        self.assertEqual(self.loopn("run", "--once").stderr, "")

    def test_a_run_with_a_policy_that_is_not_valid_leaves_that_to_where_it_is_used(self):
        self.approve()
        self.config.write_text(self.config.read_text().replace('base = "main"', 'base = 7'))
        result = self.loopn("run", "--once")
        self.assertNotIn("warning: the [policy]", result.stderr)


if __name__ == "__main__":
    unittest.main()
