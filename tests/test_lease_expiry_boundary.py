"""Regression for expiry races across the already-performed sweep and the mutating transaction."""
from tests.test_lease_recovery import JournalFences
from loopn import Conflict


class ExpiryBoundary(JournalFences):
    def test_expiry_before_heartbeat_tx_makes_durable_hold(self):
        self.now[0] = 1029.
        tx = self.c.tx
        expire = self.c.expire_leases
        calls = [0]

        def first_sweep_before_due(attempt_id=None):
            calls[0] += 1
            if calls[0] == 1:
                return []
            return expire(attempt_id)

        def time_steps_forward():
            self.now[0] = 1031.
            return tx()

        self.c.expire_leases = first_sweep_before_due
        self.c.tx = time_steps_forward
        with self.assertRaises(Conflict):
            self.c.heartbeat(self.attempt, "w1", self.fence, ttl=10)
        self.assertEqual(calls[0], 2)
        self.assertEqual(self.c.db.execute("SELECT state FROM m2_holds").fetchone()[0], "HELD")
        self.assertEqual(self.c.db.execute("SELECT state FROM attempts").fetchone()[0], "INTERRUPTED")
        self.assertEqual(len(self.table("m2_repository_locks")), 1)

    def test_expiry_between_release_transactions_makes_durable_hold(self):
        self.now[0] = 1029.
        tx = self.c.tx
        expire = self.c.expire_leases
        calls = [0]
        tx_count = [0]

        def first_sweep_before_due(attempt_id=None):
            calls[0] += 1
            if calls[0] == 1:
                return []
            return expire(attempt_id)

        def time_steps_forward():
            tx_count[0] += 1
            if tx_count[0] == 2:
                self.now[0] = 1031.
            return tx()

        self.c.expire_leases = first_sweep_before_due
        self.c.tx = time_steps_forward
        with self.assertRaises(Conflict):
            self.c.release(self.attempt, "w1", self.fence, outcome="failed")
        self.assertGreaterEqual(tx_count[0], 3)
        self.assertEqual(calls[0], 2)
        self.assertEqual(self.c.db.execute("SELECT state FROM m2_holds").fetchone()[0], "HELD")
        self.assertEqual(self.c.db.execute("SELECT state FROM attempts").fetchone()[0], "INTERRUPTED")
        self.assertEqual(len(self.table("m2_repository_locks")), 1)
        self.assertEqual(self.table("m2_reservations")[0]["state"], "ACTIVE")
