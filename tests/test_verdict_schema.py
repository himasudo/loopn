"""Offline tests: explicit, versioned verdict schema extension. Disposable checkout-local databases only."""
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

from loopn import Controller, Conflict
from loopn.engineering.contracts import BoundaryError
from loopn.engineering.journal import EngineeringJournal
from loopn.journal.verdicts import VerdictJournal
from loopn.migrations import (JOURNAL_KEY, M2_VERDICT_SCHEMA, VERDICT_KEY, MigrationError,
                              ensure_journal_schema, ensure_verdict_schema)

ROOT = Path(__file__).resolve().parent.parent


def raw(path):
    return sqlite3.connect(path, isolation_level=None)


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-vschema-", dir=ROOT)
        os.chmod(self.temp.name, 0o700)
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "c.sqlite"

    def controller(self):
        return Controller(self.path)

    def journaled(self):
        c = self.controller()
        EngineeringJournal(c)
        c.close()

    def snapshot(self):
        db = raw(self.path)
        try:
            out = {"schema": db.execute("SELECT type,name,sql FROM sqlite_master ORDER BY 1,2").fetchall()}
            for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                      "AND name NOT GLOB 'sqlite_*' ORDER BY 1").fetchall():
                out[name] = sorted(db.execute('SELECT * FROM "%s"' % name).fetchall(), key=repr)
            out["settings"] = [r for r in out.get("settings", []) if r[0] != "generation"]
            return out
        finally:
            db.close()

    def mutate(self, *statements):
        db = raw(self.path)
        try:
            for s in statements:
                db.execute(s)
        finally:
            db.close()

    def activate_raw(self):
        db = raw(self.path)
        try:
            ensure_verdict_schema(db)
        finally:
            db.close()

    def assert_rejected_untouched(self, action=None):
        before = self.snapshot()
        with self.assertRaises(MigrationError):
            (action or self.activate_raw)()
        self.assertEqual(self.snapshot(), before)


class DefaultTests(Base):
    def test_baseline_and_journal_defaults_never_activate(self):
        c = self.controller()
        self.assertFalse(c.verdicts_active())
        c.close()
        self.assertEqual(self.snapshot().get("m2_verdicts"), None)
        self.assertNotIn(VERDICT_KEY, dict(self.snapshot()["settings"]))
        self.journaled()
        snap = self.snapshot()
        self.assertNotIn("m2_verdicts", snap)
        self.assertNotIn(VERDICT_KEY, dict(snap["settings"]))
        c = self.controller()
        EngineeringJournal(c)
        self.assertFalse(c.verdicts_active())
        c.close()
        self.assertEqual(self.snapshot(), snap)

    def test_verdict_journal_requires_explicit_activation(self):
        self.journaled()
        c = self.controller()
        self.addCleanup(c.close)
        with self.assertRaises(BoundaryError):
            VerdictJournal(c)
        self.assertNotIn("m2_verdicts", self.snapshot())

    def test_activation_requires_journal_schema(self):
        c = self.controller()
        before = self.snapshot()
        with self.assertRaises(Conflict):
            c.activate_verdicts()
        c.close()
        self.assertEqual(self.snapshot(), before)


class ActivationTests(Base):
    def test_activate_is_idempotent_and_survives_reopen(self):
        self.journaled()
        c = self.controller()
        c.activate_verdicts()
        self.assertTrue(c.verdicts_active())
        c.close()
        after = self.snapshot()
        self.assertEqual(dict(after["settings"])[VERDICT_KEY], "1")
        for _ in range(2):
            c = self.controller()  # plain open validates the extension
            self.assertTrue(c.verdicts_active())
            c.activate_verdicts()
            EngineeringJournal(c)
            VerdictJournal(c)
            c.close()
        self.assertEqual(self.snapshot(), after)

    def test_failure_before_commit_rolls_back(self):
        self.journaled()
        before = self.snapshot()
        db = raw(self.path)
        try:
            def boom(cursor):
                raise RuntimeError("injected")
            with self.assertRaises(MigrationError):
                ensure_verdict_schema(db, _before_commit=boom)
        finally:
            db.close()
        self.assertEqual(self.snapshot(), before)

    def test_journal_adoption_still_works_beside_extension(self):
        self.journaled()
        c = self.controller()
        c.activate_verdicts()
        c.close()
        db = raw(self.path)
        try:
            ensure_journal_schema(db)
        finally:
            db.close()


class FailClosedTests(Base):
    def setUp(self):
        super().setUp()
        self.journaled()

    def test_unsupported_marker_version(self):
        self.mutate("INSERT INTO settings VALUES('%s','2')" % VERDICT_KEY)
        self.assert_rejected_untouched()
        with self.assertRaises(Conflict):
            self.controller()

    def test_marker_without_objects(self):
        self.mutate("INSERT INTO settings VALUES('%s','1')" % VERDICT_KEY)
        self.assert_rejected_untouched()
        with self.assertRaises(Conflict):
            self.controller()

    def test_objects_without_marker(self):
        self.mutate(*[s for s in M2_VERDICT_SCHEMA.strip().split(";\n") if s.strip()])
        self.assert_rejected_untouched()
        with self.assertRaises(Conflict):
            self.controller()

    def test_malformed_table_with_marker(self):
        self.activate_raw()
        self.mutate("DROP TABLE m2_verdicts",
                    "CREATE TABLE m2_verdicts(attempt_id TEXT PRIMARY KEY, verdict TEXT)")
        self.assert_rejected_untouched()
        with self.assertRaises(Conflict):
            self.controller()

    def test_relaxed_check_constraint_is_rejected(self):
        self.activate_raw()
        sql = M2_VERDICT_SCHEMA.replace("verdict IN ('pass','blocked','incomplete','pending-review')",
                                        "length(verdict)>0")
        self.mutate("DROP TABLE m2_verdicts", sql)
        self.assert_rejected_untouched()

    def test_altered_check_literals_are_rejected(self):
        for bad in ("'PASS'", "'p ass'"):
            with self.subTest(bad=bad):
                self.tearDown_db()
                self.activate_raw()
                self.mutate("DROP TABLE m2_verdicts", M2_VERDICT_SCHEMA.replace("'pass'", bad))
                self.assert_rejected_untouched()
                with self.assertRaises(Conflict):
                    self.controller()

    def tearDown_db(self):
        if self.path.exists():
            self.path.unlink()
        self.journaled()

    def test_unsupported_base_version_is_not_activated(self):
        self.mutate("UPDATE settings SET v='999' WHERE k='schema_version'")
        self.assert_rejected_untouched()

    def test_journal_adoption_does_not_repair_verdict_state(self):
        self.activate_raw()
        self.mutate("DELETE FROM settings WHERE k='%s'" % JOURNAL_KEY)

        def adopt():
            db = raw(self.path)
            try:
                ensure_journal_schema(db)
            finally:
                db.close()
        self.assert_rejected_untouched(adopt)

    def test_missing_table_with_marker(self):
        self.activate_raw()
        self.mutate("DROP TABLE m2_verdicts")
        self.assert_rejected_untouched()
        with self.assertRaises(Conflict):
            self.controller()

    def test_extra_object_is_rejected_without_repair(self):
        self.activate_raw()
        self.mutate("CREATE TABLE stray(x)")
        self.assert_rejected_untouched()
        with self.assertRaises(Conflict):
            self.controller()

    def test_verdict_marker_without_journal_marker(self):
        self.activate_raw()
        self.mutate("DELETE FROM settings WHERE k='%s'" % JOURNAL_KEY)
        self.assert_rejected_untouched()

    def test_malformed_base_version(self):
        self.mutate("UPDATE settings SET v='x' WHERE k='schema_version'")
        self.assert_rejected_untouched()

    def test_verdict_journal_rejects_damaged_extension(self):
        c = self.controller()
        c.activate_verdicts()
        c.db.execute("ALTER TABLE m2_verdicts ADD COLUMN extra TEXT")
        with self.assertRaises(BoundaryError):
            VerdictJournal(c)
        c.close()


class LegacyTests(Base):
    def test_unversioned_database_with_verdict_table_rejected(self):
        db = raw(self.path)
        db.executescript(M2_VERDICT_SCHEMA)
        db.close()
        before = self.snapshot()
        with self.assertRaises(Conflict):
            self.controller()
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    unittest.main()
