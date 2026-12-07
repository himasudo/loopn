"""Supervised projects: the owner lets a pull request merge once it has passed its checks."""
import json
import unittest

from loopn.notify import Notifier
from loopn.pipeline import IDLE, WAITING
from loopn.store import Conflict

from support import MUL, CliCase, PipelineCase

GOOD = {"mul": [{"files": {"src/calc.py": MUL}}]}


class Supervised(PipelineCase):
    autonomy = {"level": "supervised"}

    def green(self):
        """A published attempt whose checks passed: it waits for the owner at CI_GREEN."""
        self.approve()
        pipeline = self.pipeline(GOOD)
        pipeline.run()
        attempt = self.attempt()
        self.fake.set_check(attempt["commit_sha"], "ci", "success")
        self.assertEqual(pipeline.run(), WAITING)
        self.assertEqual(self.attempt()["stage"], "CI_GREEN")
        return pipeline, self.attempt()

    def test_it_waits_until_the_owner_lets_it_merge_then_merges_it_itself(self):
        pipeline, attempt = self.green()
        self.assertEqual(pipeline.run(), WAITING)                       # still waiting: nobody said yes
        self.assertEqual(self.fake.merges, 0)
        self.store.approve_merge(attempt["id"], attempt["commit_sha"], "owner")
        self.assertTrue(self.store.merge_approved(attempt["id"], attempt["commit_sha"]))
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.fake.merges, 1)
        self.assertEqual((self.task()["state"], self.attempt()["state"]), ("COMPLETED", "DONE"))
        self.assertIn("MERGE", [op["kind"] for op in self.store.read("operations")])   # its own merge, recorded
        approved = [e for e in self.store.read("events") if e["action"] == "merge_approved"]
        self.assertEqual(json.loads(approved[0]["detail"]), {"by": "owner", "sha": attempt["commit_sha"]})

    def test_an_approval_is_for_the_commit_the_owner_looked_at(self):
        pipeline, attempt = self.green()
        with self.assertRaisesRegex(Conflict, "changed since you looked"):
            self.store.approve_merge(attempt["id"], "f" * 40, "owner")
        self.assertEqual(pipeline.run(), WAITING)
        self.assertEqual(self.fake.merges, 0)

    def test_only_an_attempt_that_passed_its_checks_can_be_approved(self):
        self.approve()
        pipeline = self.pipeline(GOOD)
        pipeline.run()
        attempt = self.attempt()                                         # published, checks not in yet
        with self.assertRaisesRegex(Conflict, "not waiting for a merge"):
            self.store.approve_merge(attempt["id"], attempt["commit_sha"], "owner")
        with self.assertRaisesRegex(Conflict, "unknown attempt"):
            self.store.approve_merge("0" * 32, attempt["commit_sha"], "owner")

    def test_the_owner_hears_that_a_pull_request_waits_for_them(self):
        notifier = Notifier({}, send=lambda *notice: None)
        notifier.once(self.store)                                        # first look: older events are not news
        pipeline, attempt = self.green()
        sent = notifier.once(self.store)
        self.assertIn(("approval", "Ready to merge: mul",
                       "Pull request #%d passed its checks and waits for you to let it merge" % attempt["pr_number"]),
                      sent)


class Autonomous(Supervised):
    autonomy = {"level": "autonomous"}

    def test_it_merges_without_asking(self):
        self.approve()
        pipeline = self.pipeline(GOOD)
        pipeline.run()
        self.fake.set_check(self.attempt()["commit_sha"], "ci", "success")
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.fake.merges, 1)

    # The supervised tests do not apply here.
    test_it_waits_until_the_owner_lets_it_merge_then_merges_it_itself = None
    test_an_approval_is_for_the_commit_the_owner_looked_at = None
    test_the_owner_hears_that_a_pull_request_waits_for_them = None
    test_only_an_attempt_that_passed_its_checks_can_be_approved = None


class MergeCommand(CliCase):
    level = "supervised"

    def test_loopn_merge_lets_a_waiting_pull_request_merge(self):
        self.approve()
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "waiting")
        early = self.loopn("merge", "mul")
        self.assertNotEqual(early.returncode, 0)
        self.assertIn("passed its checks", early.stderr)
        self.fake.set_check(self.fake.pulls[1]["head_sha"], "ci", "success")
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "waiting")      # CI_GREEN: waits for the owner
        self.assertEqual(self.fake.merges, 0)
        done = self.loopn("merge", "mul")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("pull request #1 will be merged", done.stdout)
        self.assertEqual(self.loopn("run", "--once").stdout.strip(), "idle")
        self.assertEqual(self.fake.merges, 1)
        self.assertIn("COMPLETED", self.loopn("status").stdout)

    def test_an_unknown_task_is_refused(self):
        self.approve()
        result = self.loopn("merge", "nope")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no task with that id", result.stderr)


if __name__ == "__main__":
    unittest.main()
