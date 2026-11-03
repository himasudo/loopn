"""Domain state decisions plus Controller-level cancellation guards."""
import itertools
import tempfile
import unittest
from pathlib import Path

from loopn import Controller, Conflict
from loopn.domain.states import cancellation_target, fake_completion_state, is_cancel_noop
from tests.test_store import manifest


class CancellationTests(unittest.TestCase):
    def test_supported_sources(self):
        self.assertEqual(cancellation_target("ACTIVE"), "STOPPING")
        for state in ("QUEUED", "BLOCKED", "AWAITING_MERGE", "BLOCKED_RECONCILIATION"):
            self.assertEqual(cancellation_target(state), "CANCELLED")
            self.assertFalse(is_cancel_noop(state))
        self.assertFalse(is_cancel_noop("ACTIVE"))

    def test_terminal_idempotent(self):
        for state in ("CANCELLED", "COMPLETED", "STOPPING"):
            self.assertTrue(is_cancel_noop(state))
            self.assertEqual(cancellation_target(state), state)

    def test_unsupported(self):
        for state in ("RUNNING", "FAILED", "", "queued", None, "SUPERSEDED"):
            self.assertIsNone(cancellation_target(state))
            self.assertFalse(is_cancel_noop(state))


class CompletionTests(unittest.TestCase):
    def test_matrix(self):
        for outcome, kind, task_state, unauth in itertools.product(
                ("passed", "failed", "cancelled"), ("code", "investigation"), ("ACTIVE", "STOPPING"),
                (False, True)):
            if outcome == "cancelled" or task_state == "STOPPING":
                want = "CANCELLED"
            elif unauth or outcome == "failed":
                want = "BLOCKED"
            elif kind == "code":
                want = "AWAITING_MERGE"
            else:
                want = "COMPLETED"
            self.assertEqual(fake_completion_state(outcome, kind, task_state, unauth), want,
                             (outcome, kind, task_state, unauth))

    def test_explicit_cases(self):
        self.assertEqual(fake_completion_state("passed", "code", "ACTIVE", False), "AWAITING_MERGE")
        self.assertEqual(fake_completion_state("passed", "investigation", "ACTIVE", False), "COMPLETED")
        self.assertEqual(fake_completion_state("failed", "code", "ACTIVE", False), "BLOCKED")
        self.assertEqual(fake_completion_state("passed", "code", "ACTIVE", True), "BLOCKED")
        self.assertEqual(fake_completion_state("passed", "code", "STOPPING", True), "CANCELLED")


class ControllerCancelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-states-")
        self.controller = Controller(Path(self.temp.name) / "c.sqlite", clock=lambda: 1000.)
        project = self.controller.project("KVStore", 100, {"max_cost": 0})
        phase = self.controller.phase(project, 1, manifest())
        nonce = self.controller.request_approval(phase, "owner")
        self.controller.decide(nonce, "owner", grant=True)
        self.task = next(t for t in self.controller.read("tasks") if t["local_id"] == "probe")["id"]

    def tearDown(self):
        self.controller.close()
        self.temp.cleanup()

    def state(self):
        return next(t for t in self.controller.read("tasks") if t["id"] == self.task)["state"]

    def test_repeated_terminal_cancel_emits_no_event(self):
        self.assertEqual(self.controller.cancel(self.task), "CANCELLED")
        count = len(self.controller.read("events"))
        self.assertEqual(self.controller.cancel(self.task), "CANCELLED")
        self.assertEqual(len(self.controller.read("events")), count)

    def test_unsupported_cancel_leaves_state_and_events(self):
        with self.controller.tx() as cursor:
            cursor.execute("UPDATE tasks SET state='RUNNING' WHERE id=?", (self.task,))
        count = len(self.controller.read("events"))
        with self.assertRaisesRegex(Conflict, "unsupported cancellation transition"):
            self.controller.cancel(self.task)
        self.assertEqual(self.state(), "RUNNING")
        self.assertEqual(len(self.controller.read("events")), count)

    def test_unknown_task(self):
        with self.assertRaisesRegex(Conflict, "unknown task"):
            self.controller.cancel("missing")


if __name__ == "__main__":
    unittest.main()
