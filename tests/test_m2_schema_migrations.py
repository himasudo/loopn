"""Offline tests for explicit lease-schema adoption. Disposable checkout-local databases only."""
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

from loopn import Controller, Conflict, SQLiteStore
from loopn.engineering.journal import EngineeringJournal
from loopn.migrations import (LEASE_KEY, M2_LEASE_SCHEMA, MigrationError, ensure_lease_schema,
                              ensure_verdict_schema, split_statements)

ROOT = Path(__file__).resolve().parent.parent


def raw(path):
    return sqlite3.connect(path, isolation_level=None)


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-lschema-", dir=ROOT)
        os.chmod(self.temp.name, 0o700)
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "c.sqlite"

    def seeded(self, journal=False):
        c = Controller(self.path)
        project = c.project("p", 7, {"max_cost": 0})
        c.phase(project, 1, {"scope": {"paths": ["a"], "network": "none"},
                             "limits": {"max_attempts": 1, "runtime_seconds": 5},
                             "tasks": [{"id": "t", "kind": "investigation", "depends_on": [], "acceptance": "x"}]})
        if journal:
            EngineeringJournal(c)
        c.close()

    def dump(self):
        db = raw(self.path)
        try:
            out = {"schema": db.execute("SELECT type,name,sql FROM sqlite_master ORDER BY 1,2").fetchall()}
            for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                      "AND name NOT GLOB 'sqlite_*' ORDER BY 1").fetchall():
                out[name] = sorted(db.execute('SELECT * FROM "%s"' % name).fetchall(), key=repr)
            out["settings"] = [r for r in out["settings"] if r[0] != "generation"]
            return out
        finally:
            db.close()

    def activate(self):
        s = SQLiteStore(self.path)
        s.activate_leases()
        s.close()

    def mutate(self, *statements):
        db = raw(self.path)
        try:
            for s in statements:
                db.execute(s)
        finally:
            db.close()

    def rejects_open_and_activate(self):
        before = self.dump()
        with self.assertRaises(Conflict):
            SQLiteStore(self.path)
        self.assertEqual(self.dump(), before)


class AdoptionTests(Base):
    def test_adoption_preserves_records_and_validates_on_reopen(self):
        for journal in (False, True):
            with self.subTest(journal=journal):
                if self.path.exists():
                    self.path.unlink()
                self.seeded(journal)
                before = self.dump()
                self.activate()
                after = self.dump()
                for table in ("projects", "phases", "tasks", "approvals", "attempts", "operations"):
                    self.assertEqual(after[table], before[table])
                self.assertEqual(sorted(after["settings"]),
                                 sorted(before["settings"] + [(LEASE_KEY, "1")]))
                names = {n for _, n, _ in after["schema"]}
                self.assertIn("m2_repository_locks", names)
                self.assertNotIn("one_active_attempt", names)
                s = SQLiteStore(self.path)  # structural revalidation on every open
                self.assertTrue(s.leases_active())
                s.close()

    def test_verdict_and_journal_extensions_work_with_leases(self):
        self.seeded(journal=True)
        self.activate()
        db = raw(self.path)
        ensure_verdict_schema(db)
        db.close()
        SQLiteStore(self.path).close()
        db = raw(self.path)
        ensure_lease_schema(db)
        db.close()

    def test_journal_can_be_added_after_leases(self):
        self.seeded()
        self.activate()
        c = Controller(self.path)
        EngineeringJournal(c)
        c.close()
        SQLiteStore(self.path).close()

    def test_activation_requires_versioned_database(self):
        db = sqlite3.connect(self.path)
        db.execute("CREATE TABLE settings(k TEXT PRIMARY KEY, v TEXT NOT NULL)")
        db.commit()
        with self.assertRaises(MigrationError):
            ensure_lease_schema(db)
        db.close()

    def test_unresolved_legacy_state_refused_and_untouched(self):
        cases = ("running attempt", "global slot", "open job")
        for name in cases:
            with self.subTest(name):
                if self.path.exists():
                    self.path.unlink()
                self.seeded(journal=True)
                c = Controller(self.path)
                phase = c.read("phases")[0]["id"]
                nonce = c.request_approval(phase, "o")
                c.decide(nonce, "o", grant=True)
                tid = c.read("tasks")[0]["id"]
                c.close()
                if name == "running attempt":
                    self.mutate("INSERT INTO attempts VALUES('a','%s',1,'RUNNING',1,NULL)" % tid)
                elif name == "global slot":
                    self.mutate("INSERT INTO m2_slot VALUES(1,'%s')" % tid)
                else:
                    self.mutate("INSERT INTO attempts VALUES('a','%s',1,'FAILED',1,2)" % tid,
                                "INSERT INTO m2_jobs VALUES('j','a',1,'h','d','RUNNING',NULL,NULL,1,2)")
                before = self.dump()
                db = raw(self.path)
                with self.assertRaises(MigrationError):
                    ensure_lease_schema(db)
                db.close()
                self.assertEqual(self.dump(), before)

    def test_failed_activation_rolls_back_schema_marker_and_index(self):
        self.seeded()
        before = self.dump()
        db = raw(self.path)

        def boom(cursor):
            raise RuntimeError("injected")
        with self.assertRaises(MigrationError):
            ensure_lease_schema(db, _before_commit=boom)
        db.close()
        self.assertEqual(self.dump(), before)


class RejectionTests(Base):
    def test_lease_objects_without_marker(self):
        self.seeded()
        db = raw(self.path)
        db.execute("DROP INDEX one_active_attempt")
        for s in split_statements(M2_LEASE_SCHEMA):
            db.execute(s)
        db.close()
        self.rejects_open_and_activate()

    def test_marker_without_objects(self):
        self.seeded()
        self.mutate("INSERT INTO settings VALUES('%s','1')" % LEASE_KEY)
        self.rejects_open_and_activate()

    def test_unsupported_marker_version(self):
        self.seeded()
        self.activate()
        self.mutate("UPDATE settings SET v='2' WHERE k='%s'" % LEASE_KEY)
        self.rejects_open_and_activate()

    def test_global_index_restored_with_marker(self):
        self.seeded()
        self.activate()
        self.mutate("CREATE UNIQUE INDEX one_active_attempt ON attempts(state) WHERE state='RUNNING'")
        self.rejects_open_and_activate()

    def test_tampered_lease_structures(self):
        edits = {
            "dropped lock": ["DROP TABLE m2_repository_locks"],
            "extra column": ["ALTER TABLE m2_leases ADD COLUMN extra TEXT"],
            "dropped active index": ["DROP INDEX m2_one_active_lease"],
            "weakened index": ["DROP INDEX m2_one_active_lease",
                               "CREATE UNIQUE INDEX m2_one_active_lease ON m2_leases(repository_id)"],
            "extra table": ["CREATE TABLE m2_lease_extra(x)"],
            "trigger": ["CREATE TRIGGER m2_t AFTER INSERT ON m2_leases BEGIN DELETE FROM m2_repository_locks; END"],
        }
        for name, statements in edits.items():
            with self.subTest(name):
                if self.path.exists():
                    self.path.unlink()
                self.seeded()
                self.activate()
                self.mutate(*statements)
                self.rejects_open_and_activate()

    def test_tampered_baseline_with_leases(self):
        self.seeded()
        self.activate()
        self.mutate("ALTER TABLE attempts ADD COLUMN extra TEXT")
        self.rejects_open_and_activate()


if __name__ == "__main__":
    unittest.main()
