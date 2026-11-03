"""Offline tests: M2 journal schema ownership, adoption and reopen. Synthetic databases only."""
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

from loopn import Controller, Conflict, SQLiteStore
from loopn.engineering.contracts import BoundaryError
from loopn.engineering.journal import EngineeringJournal, SCHEMA
from loopn.migrations import (BASELINE_SCHEMA, JOURNAL_KEY, M2_JOURNAL_SCHEMA, MigrationError,
                              ensure_journal_schema)
from tests.test_merge_observation import make_profile

ROOT = Path(__file__).resolve().parent.parent
BASE = "6" * 40
HEAD = "7" * 40


def raw(path):
    return sqlite3.connect(path, isolation_level=None)


class Base(unittest.TestCase):
    def setUp(self):
        # Private, checkout-owned temporary directory (no host /tmp).
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-jmig-", dir=ROOT)
        os.chmod(self.temp.name, 0o700)
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "c.sqlite"
        self.now = [1000.]
        self.profile = make_profile()

    def controller(self, **kw):
        return Controller(self.path, clock=lambda: self.now[0], **kw)

    def snapshot(self):
        db = raw(self.path)
        try:
            schema = db.execute("SELECT type,name,sql FROM sqlite_master ORDER BY 1,2").fetchall()
            rows = {}
            for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                      "AND name NOT GLOB 'sqlite_*' ORDER BY 1").fetchall():
                rows[name] = sorted(db.execute('SELECT * FROM "%s"' % name).fetchall(), key=repr)
            # The fencing generation advances on every controller open by design.
            rows["settings"] = [r for r in rows["settings"] if r[0] != "generation"]
            return schema, rows
        finally:
            db.close()

    def populate(self, c, journal):
        project = c.project("Fixture", 101, self.profile.document)
        manifest = {"scope": {"paths": ["src/**"], "network": "none"},
                    "limits": {"max_attempts": 2, "runtime_seconds": 60},
                    "tasks": [{"id": "change", "kind": "code", "depends_on": [], "acceptance": "bounded"}]}
        phase = c.phase(project, 1, manifest)
        c.decide(c.request_approval(phase, "owner"), "owner", grant=True)
        self.task = c.read("tasks")[0]["id"]
        self.env = journal.reserve_simulated(self.task, self.profile, base_sha=BASE)
        self.branch = journal.bind_publication(self.env, self.profile)
        journal.remember(self.env, head_sha=HEAD, pr_number=5)

    def journal_version(self):
        db = raw(self.path)
        try:
            row = db.execute("SELECT v FROM settings WHERE k=?", (JOURNAL_KEY,)).fetchone()
            return row and row[0]
        finally:
            db.close()


class ReopenTests(Base):
    def test_controller_and_journal_reopen_through_public_constructors(self):
        c = self.controller()
        EngineeringJournal(c)
        c.close()
        c = self.controller()  # failed before this change: baseline structure check
        EngineeringJournal(c)
        c.close()
        self.assertEqual(self.journal_version(), "1")

    def test_repeated_reopen_preserves_records_and_identities(self):
        c = self.controller()
        j = EngineeringJournal(c)
        self.populate(c, j)
        c.close()
        first = None
        for _ in range(3):
            c = self.controller()
            EngineeringJournal(c)
            pub = c.db.execute("SELECT * FROM m2_publications").fetchone()
            self.assertEqual((pub["task_id"], pub["branch"], pub["head_sha"], pub["pr_number"]),
                             (self.task, self.branch, HEAD, 5))
            self.assertEqual(len(c.read("attempts")), 1)
            c.close()
            state = self.snapshot()
            if first is not None:
                self.assertEqual(state[0], first[0])
                self.assertEqual(state[1]["m2_publications"], first[1]["m2_publications"])
            first = state

    def test_existing_database_from_previous_implementation_is_adopted(self):
        self.controller().close()
        db = raw(self.path)
        db.executescript(SCHEMA)  # exactly what the old constructor did
        db.close()
        self.assertIsNone(self.journal_version())
        c = self.controller()
        EngineeringJournal(c)
        c.close()
        self.assertEqual(self.journal_version(), "1")

    def test_baseline_only_database_is_unchanged_by_controller(self):
        self.controller().close()
        db = raw(self.path)
        names = {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
        db.close()
        self.assertFalse([n for n in names if n.startswith("m2_")])
        self.assertIsNone(self.journal_version())

    def test_injected_migrations_still_work_on_baseline_only(self):
        def make(cursor):
            cursor.execute("CREATE TABLE extra(x)")
        SQLiteStore(self.path, migrations=[(2, make)]).close()
        db = raw(self.path)
        self.assertEqual(db.execute("SELECT v FROM settings WHERE k='schema_version'").fetchone()[0], "2")
        db.close()


class FailClosedTests(Base):
    def fresh(self):
        self.controller().close()

    def assertRejected(self):
        before = self.snapshot()
        with self.assertRaises((Conflict, BoundaryError)):
            c = self.controller()
            try:
                EngineeringJournal(c)
            finally:
                c.close()
        self.assertEqual(self.snapshot(), before)

    def test_unknown_extra_object_is_rejected(self):
        self.fresh()
        db = raw(self.path)
        db.executescript(SCHEMA)
        db.execute("INSERT INTO settings VALUES(?,?)", (JOURNAL_KEY, "1"))
        db.execute("CREATE TABLE stray(x)")
        db.close()
        self.assertRejected()

    def test_malformed_journal_table_is_rejected(self):
        self.fresh()
        db = raw(self.path)
        db.executescript(SCHEMA.replace("CHECK(singleton=1)", ""))
        db.close()
        self.assertRejected()

    def test_changed_unique_constraint_with_marker_is_rejected(self):
        self.fresh()
        db = raw(self.path)
        db.executescript(SCHEMA.replace("UNIQUE(repository_id,branch)", "UNIQUE(branch)"))
        db.execute("INSERT INTO settings VALUES(?,?)", (JOURNAL_KEY, "1"))
        db.close()
        self.assertRejected()

    def test_partial_journal_schema_is_rejected_without_repair(self):
        self.fresh()
        db = raw(self.path)
        db.execute("CREATE TABLE m2_slot(singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
                   "task_id TEXT NOT NULL REFERENCES tasks(id))")
        db.close()
        self.assertRejected()

    def test_unsupported_marker_version_is_rejected(self):
        self.fresh()
        db = raw(self.path)
        db.executescript(SCHEMA)
        db.execute("INSERT INTO settings VALUES(?,?)", (JOURNAL_KEY, "2"))
        db.close()
        self.assertRejected()

    def test_marker_without_journal_objects_is_rejected(self):
        self.fresh()
        db = raw(self.path)
        db.execute("INSERT INTO settings VALUES(?,?)", (JOURNAL_KEY, "1"))
        db.close()
        self.assertRejected()

    def test_missing_journal_table_with_marker_is_rejected(self):
        self.fresh()
        db = raw(self.path)
        db.executescript(SCHEMA)
        db.execute("INSERT INTO settings VALUES(?,?)", (JOURNAL_KEY, "1"))
        db.execute("DROP TABLE m2_merges")
        db.close()
        # The controller itself no longer recognises this as baseline+journal.
        before = self.snapshot()
        with self.assertRaises(Conflict):
            self.controller()
        self.assertEqual(self.snapshot(), before)

    def test_unversioned_database_with_journal_tables_is_rejected(self):
        db = raw(self.path)
        db.executescript(BASELINE_SCHEMA)
        db.executescript(SCHEMA)
        db.close()
        os.chmod(self.path, 0o600)
        before = self.snapshot()
        with self.assertRaises(Conflict):
            self.controller()
        self.assertEqual(self.snapshot(), before)

    def test_future_schema_version_is_rejected_by_controller(self):
        self.fresh()
        db = raw(self.path)
        db.execute("UPDATE settings SET v='9' WHERE k='schema_version'")
        db.close()
        before = self.snapshot()
        with self.assertRaises(Conflict):
            self.controller()
        self.assertEqual(self.snapshot(), before)


class PopulatedMarkerTests(Base):
    """Controller must reject bad journal markers before generation/recovery updates."""

    def populated(self):
        c = self.controller()
        j = EngineeringJournal(c)
        self.populate(c, j)
        op = j.intent(self.env, self.profile, "CREATE_COMMIT", {"message": "x"})
        j.begin_dispatch(op)
        c.close()

    def full_dump(self):
        db = raw(self.path)
        try:
            out = {}
            for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                      "AND name NOT GLOB 'sqlite_*' ORDER BY 1").fetchall():
                out[name] = sorted(db.execute('SELECT * FROM "%s"' % name).fetchall(), key=repr)
            out["schema"] = db.execute("SELECT type,name,sql FROM sqlite_master ORDER BY 1,2").fetchall()
            return out
        finally:
            db.close()

    def assertControllerRejects(self, mutate):
        self.populated()
        db = raw(self.path)
        mutate(db)
        db.close()
        before = self.full_dump()  # includes generation and attempt states
        with self.assertRaises(Conflict):
            self.controller()
        self.assertEqual(self.full_dump(), before)

    def test_unsupported_marker_with_complete_journal(self):
        self.assertControllerRejects(
            lambda db: db.execute("UPDATE settings SET v='2' WHERE k=?", (JOURNAL_KEY,)))

    def assertUnversionedRejects(self, marker):
        c = self.controller()
        c.project("Fixture", 101, self.profile.document)
        c.close()
        db = raw(self.path)
        db.execute("DELETE FROM settings WHERE k='schema_version'")
        db.execute("INSERT INTO settings(k,v) VALUES(?,?)", (JOURNAL_KEY, marker))
        db.close()
        before = self.full_dump()
        with self.assertRaises(Conflict):
            self.controller()
        self.assertEqual(self.full_dump(), before)

    def test_unversioned_baseline_with_marker_only(self):
        self.assertUnversionedRejects("1")

    def test_unversioned_baseline_with_unsupported_marker(self):
        self.assertUnversionedRejects("2")

    def test_marker_without_journal_objects(self):
        self.assertControllerRejects(lambda db: db.execute("DROP TABLE m2_merges"))


class TransactionTests(Base):
    def test_injected_failure_after_create_rolls_back_schema_and_marker(self):
        self.controller().close()
        before = self.snapshot()
        db = raw(self.path)

        def boom(cursor):
            raise RuntimeError("injected")
        with self.assertRaises(MigrationError):
            ensure_journal_schema(db, boom)
        self.assertFalse(db.in_transaction)
        db.close()
        self.assertEqual(self.snapshot(), before)

    def test_injected_failure_during_adoption_leaves_marker_absent(self):
        self.controller().close()
        db = raw(self.path)
        db.executescript(SCHEMA)
        db.close()
        before = self.snapshot()
        db = raw(self.path)
        with self.assertRaises(MigrationError):
            ensure_journal_schema(db, lambda cursor: 1 / 0)
        db.close()
        self.assertEqual(self.snapshot(), before)
        self.assertIsNone(self.journal_version())

    def test_ensure_is_idempotent(self):
        self.controller().close()
        db = raw(self.path)
        ensure_journal_schema(db)
        after_first = self.snapshot()
        ensure_journal_schema(db)
        db.close()
        self.assertEqual(self.snapshot(), after_first)
        self.assertEqual(M2_JOURNAL_SCHEMA, SCHEMA)


class RestartTests(Base):
    def test_real_close_and_reopen_fences_and_reconciles_without_replay_or_authority(self):
        c = self.controller()
        j = EngineeringJournal(c)
        self.populate(c, j)
        op = j.intent(self.env, self.profile, "CREATE_COMMIT", {"message": "x"})
        j.begin_dispatch(op)  # simulated write in flight; no client exists
        gen = c.generation
        c.close()

        c = self.controller()
        self.assertEqual(c.generation, gen + 1)
        j = EngineeringJournal(c)
        self.assertEqual(c.db.execute("SELECT stage FROM m2_runs").fetchone()["stage"], "RECONCILING")
        row = j.operation(op)
        self.assertEqual((row["state"], row["dispatch_state"]), ("UNKNOWN", "HELD"))
        attempt = c.read("attempts")[0]
        self.assertEqual(attempt["generation"], gen)
        self.assertNotEqual(attempt["state"], "RUNNING")
        # No fresh authority and no replay.
        with self.assertRaises(BoundaryError):
            j.begin_dispatch(op)
        with self.assertRaises(BoundaryError):
            j.require_authority(self.env, self.profile)
        with self.assertRaises(BoundaryError):
            j.intent(self.env, self.profile, "CREATE_REF", {"ref": "x"})
        self.assertEqual(c.db.execute("SELECT dispatch_generation FROM m2_requests").fetchone()[0], gen)
        self.assertEqual(len(c.read("operations")), 1)
        c.close()
        c = self.controller()
        j = EngineeringJournal(c)
        self.assertEqual(j.operation(op)["state"], "UNKNOWN")
        c.close()


if __name__ == "__main__":
    unittest.main()
