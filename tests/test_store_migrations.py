"""Offline tests for versioned SQLite migrations. Synthetic databases only."""
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

from loopn import Controller, Conflict, SQLiteStore
from loopn.migrations import BASELINE_SCHEMA, split_statements

ROOT = Path(__file__).resolve().parent.parent
TABLES = ("settings", "projects", "phases", "tasks", "approvals", "attempts", "operations", "events")


def version_of(path):
    db = sqlite3.connect(path)
    try:
        row = db.execute("SELECT v FROM settings WHERE k='schema_version'").fetchone()
        return row and row[0]
    finally:
        db.close()


def create_a(cursor):
    cursor.execute("CREATE TABLE a(x)")


def partial_then_ok(cursor):
    cursor.execute("CREATE TABLE partial(x)")
    cursor.execute("INSERT INTO settings VALUES('junk','1')")


def fails(cursor):
    cursor.execute("CREATE TABLE never(x)")
    raise RuntimeError("injected")


class Base(unittest.TestCase):
    def setUp(self):
        # Private, checkout-owned temporary directory (no host /tmp).
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-mig-", dir=ROOT)
        os.chmod(self.temp.name, 0o700)
        self.path = Path(self.temp.name) / "c.sqlite"
        self.addCleanup(self.temp.cleanup)

    def legacy(self):
        """Create a pre-versioning database holding application records."""
        self.path.unlink(missing_ok=True)
        db = sqlite3.connect(self.path)
        db.executescript(BASELINE_SCHEMA)
        db.execute("INSERT INTO projects(id,repository_id,name,policy_hash) VALUES('p',1,'n','h')")
        db.execute("INSERT INTO phases(id,project_id,revision,hash,manifest,policy_hash,state) "
                   "VALUES('ph','p',1,'h','{}','h','APPROVED')")
        db.execute("INSERT INTO tasks VALUES('t','ph','a','code','[]','READY')")
        db.execute("INSERT INTO approvals VALUES('n','ph','me','s','h',1,9e9,'GRANTED',1.0)")
        db.execute("INSERT INTO attempts VALUES('at','t',3,'RUNNING',1.0,NULL)")
        db.execute("INSERT INTO operations VALUES('op','at','k','kind','h','INTENT',NULL)")
        db.execute("INSERT INTO events(at,entity,entity_id,action,detail) VALUES(1.0,'e','i','a','{}')")
        db.execute("INSERT INTO settings VALUES('generation','3')")
        db.commit()
        db.close()
        os.chmod(self.path, 0o600)

    def mutate(self, sql):
        db = sqlite3.connect(self.path)
        db.execute(sql)
        db.commit()
        db.close()

    def dump(self):
        db = sqlite3.connect(self.path)
        try:
            schema = db.execute("SELECT type,name,sql FROM sqlite_master ORDER BY 1,2").fetchall()
            return schema, {t: db.execute("SELECT * FROM " + t).fetchall() for t in TABLES}
        finally:
            db.close()


class MigrationTests(Base):
    def test_fresh_database_gets_version_and_reopen_is_idempotent(self):
        SQLiteStore(self.path).close()
        self.assertEqual(version_of(self.path), "1")
        before = self.dump()
        SQLiteStore(self.path).close()
        SQLiteStore(self.path).close()
        self.assertEqual(self.dump(), before)

    def test_adoption_preserves_every_record(self):
        self.legacy()
        before = self.dump()[1]
        SQLiteStore(self.path).close()
        after = self.dump()[1]
        self.assertEqual(after.pop("settings"), before.pop("settings") + [("schema_version", "1")])
        self.assertEqual(after, before)
        self.assertEqual(version_of(self.path), "1")

    def test_controller_restart_fencing_after_adoption(self):
        self.legacy()
        with Controller(self.path) as controller:
            self.assertEqual(controller.generation, 4)
            self.assertEqual(len(controller.read("approvals")), 1)
            self.assertEqual(controller.read("operations")[0]["id"], "op")
        self.assertEqual(version_of(self.path), "1")

    def test_future_and_malformed_versions_fail_closed(self):
        for bad in ("2", "99", "", "abc", "1.0", "01", "0", "-1", " 1", "١"):
            with self.subTest(bad=bad):
                self.legacy()
                db = sqlite3.connect(self.path)
                db.execute("INSERT INTO settings VALUES('schema_version',?)", (bad,))
                db.commit()
                db.close()
                before = self.dump()
                with self.assertRaises(Conflict):
                    SQLiteStore(self.path)
                self.assertEqual(self.dump(), before)

    def test_incompatible_unversioned_schemas_fail_closed(self):
        variants = {
            "missing column": "ALTER TABLE phases DROP COLUMN authorized_until",
            "extra column": "ALTER TABLE tasks ADD COLUMN extra TEXT",
            "extra table": "CREATE TABLE stray(x)",
            "missing index": "DROP INDEX one_active_attempt",
            "missing table": "DROP TABLE outbox",
        }
        for name, sql in variants.items():
            with self.subTest(name):
                self.legacy()
                self.mutate(sql)
                before = self.dump()
                with self.assertRaises(Conflict):
                    SQLiteStore(self.path)
                self.assertEqual(self.dump(), before)
                self.assertIsNone(version_of(self.path))

    def test_semantic_schema_variants_fail_closed(self):
        variants = {
            "generated column": lambda s: s.replace(
                "state TEXT NOT NULL, UNIQUE(phase_id,local_id));",
                "state TEXT NOT NULL, g TEXT AS (kind||'x'), UNIQUE(phase_id,local_id));"),
            "column collation": lambda s: s.replace(
                "CREATE TABLE IF NOT EXISTS tasks(\n id TEXT PRIMARY KEY",
                "CREATE TABLE IF NOT EXISTS tasks(\n id TEXT COLLATE NOCASE PRIMARY KEY"),
            "check constraint": lambda s: s.replace(
                "dependencies TEXT NOT NULL,", "dependencies TEXT NOT NULL CHECK(dependencies='[]'),"),
            "conflict replace": lambda s: s.replace(
                "nonce TEXT PRIMARY KEY,", "nonce TEXT PRIMARY KEY ON CONFLICT REPLACE,"),
            "on update cascade": lambda s: s.replace(
                "phase_id TEXT NOT NULL REFERENCES phases(id),\n local_id",
                "phase_id TEXT NOT NULL REFERENCES phases(id) ON UPDATE CASCADE,\n local_id"),
            "deferrable fk": lambda s: s.replace(
                "REFERENCES projects(id),", "REFERENCES projects(id) DEFERRABLE INITIALLY DEFERRED,"),
            "no autoincrement": lambda s: s.replace("PRIMARY KEY AUTOINCREMENT", "PRIMARY KEY"),
            "without rowid": lambda s: s.replace(
                "state TEXT NOT NULL);\nCREATE TABLE IF NOT EXISTS events",
                "state TEXT NOT NULL) WITHOUT ROWID;\nCREATE TABLE IF NOT EXISTS events"),
        }
        for name, edit in variants.items():
            with self.subTest(name):
                self.legacy()
                schema = edit(BASELINE_SCHEMA)
                self.assertNotEqual(schema, BASELINE_SCHEMA)
                self.path.unlink()
                db = sqlite3.connect(self.path)
                db.executescript(schema)
                db.execute("INSERT INTO projects(id,repository_id,name,policy_hash) VALUES('p',1,'n','h')")
                db.commit()
                db.close()
                os.chmod(self.path, 0o600)
                before = self.dump()
                with self.assertRaises(Conflict):
                    SQLiteStore(self.path)
                self.assertEqual(self.dump(), before)
                self.assertIsNone(version_of(self.path))

    def test_sqlite_lookalike_names_are_not_exempt(self):
        extras = [
            "CREATE TABLE sqliteXextra(a)",
            "CREATE TRIGGER sqliteXerase AFTER INSERT ON events BEGIN DELETE FROM approvals; END",
        ]
        for sql in extras:
            with self.subTest(sql):
                self.legacy()
                self.mutate(sql)
                before = self.dump()
                with self.assertRaises(Conflict):
                    SQLiteStore(self.path)
                self.assertEqual(self.dump(), before)
                self.assertIsNone(version_of(self.path))

    def test_foreign_database_untouched(self):
        db = sqlite3.connect(self.path)
        db.execute("CREATE TABLE other(a)")
        db.execute("INSERT INTO other VALUES(1)")
        db.commit()
        db.close()
        os.chmod(self.path, 0o600)
        with self.assertRaises(Conflict):
            SQLiteStore(self.path)
        db = sqlite3.connect(self.path)
        self.assertEqual(db.execute("SELECT name FROM sqlite_master").fetchall(), [("other",)])
        db.close()

    def test_tampered_version_one_schema_fails(self):
        SQLiteStore(self.path).close()
        self.mutate("DROP INDEX one_active_attempt")
        with self.assertRaises(Conflict):
            SQLiteStore(self.path)

    def test_ordered_upgrades_apply_once_and_old_code_refuses_newer_data(self):
        self.legacy()
        calls = []

        def m2(cursor):
            calls.append(2)
            cursor.execute("CREATE TABLE leases(id TEXT PRIMARY KEY)")

        def m3(cursor):
            calls.append(3)
            cursor.execute("ALTER TABLE leases ADD COLUMN owner TEXT")

        SQLiteStore(self.path, migrations=[(2, m2), (3, m3)]).close()
        self.assertEqual(calls, [2, 3])
        self.assertEqual(version_of(self.path), "3")
        SQLiteStore(self.path, migrations=[(2, m2), (3, m3)]).close()
        self.assertEqual(calls, [2, 3])
        with self.assertRaises(Conflict):
            SQLiteStore(self.path)

    def test_failing_migration_rolls_back_schema_and_version(self):
        migrations = [(2, partial_then_ok), (3, fails)]
        self.legacy()
        before = self.dump()
        with self.assertRaises(Conflict):
            SQLiteStore(self.path, migrations=migrations)
        self.assertEqual(self.dump(), before)
        self.assertIsNone(version_of(self.path))

    def test_failure_after_successful_upgrade_keeps_prior_version(self):
        SQLiteStore(self.path, migrations=[(2, create_a)]).close()
        before = self.dump()
        with self.assertRaises(Conflict):
            SQLiteStore(self.path, migrations=[(2, create_a), (3, partial_then_ok), (4, fails)])
        self.assertEqual(self.dump(), before)
        self.assertEqual(version_of(self.path), "2")

    def test_failing_migration_on_fresh_database_leaves_no_schema(self):
        with self.assertRaises(Conflict):
            SQLiteStore(self.path, migrations=[(2, fails)])
        db = sqlite3.connect(self.path)
        self.assertEqual(db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0], 0)
        db.close()

    def test_migration_list_must_be_consecutive(self):
        with self.assertRaises(Conflict):
            SQLiteStore(self.path, migrations=[(3, create_a)])

    def test_statement_splitter(self):
        self.assertEqual(len(split_statements(BASELINE_SCHEMA)), 10)

    def test_lock_and_permission_checks_still_enforced(self):
        first = SQLiteStore(self.path)
        with self.assertRaises(Conflict):
            SQLiteStore(self.path)
        first.close()
        os.chmod(self.path, 0o644)
        with self.assertRaises(Conflict):
            SQLiteStore(self.path)


if __name__ == "__main__":
    unittest.main()
