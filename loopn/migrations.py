"""Transactional, versioned SQLite schema migrations (LLD section 2.2).

Version 1 is the schema that existed before versioning. Unversioned databases
are adopted only after explicit structural validation against that baseline.
Every failure raises MigrationError and rolls back, so application records and
schema are left as they were.
"""
from __future__ import annotations

import re
import sqlite3

BASELINE_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS projects(
 id TEXT PRIMARY KEY, repository_id INTEGER NOT NULL UNIQUE, name TEXT NOT NULL,
 policy_hash TEXT NOT NULL, policy_version INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS phases(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
 revision INTEGER NOT NULL, hash TEXT NOT NULL, manifest TEXT NOT NULL,
 policy_hash TEXT NOT NULL, state TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
 authorized_until REAL,
 UNIQUE(project_id,revision));
CREATE TABLE IF NOT EXISTS tasks(
 id TEXT PRIMARY KEY, phase_id TEXT NOT NULL REFERENCES phases(id),
 local_id TEXT NOT NULL, kind TEXT NOT NULL, dependencies TEXT NOT NULL,
 state TEXT NOT NULL, UNIQUE(phase_id,local_id));
CREATE TABLE IF NOT EXISTS approvals(
 nonce TEXT PRIMARY KEY, phase_id TEXT NOT NULL REFERENCES phases(id),
 principal TEXT NOT NULL, subject_hash TEXT NOT NULL, policy_hash TEXT NOT NULL,
 expected_version INTEGER NOT NULL, expires REAL NOT NULL,
 state TEXT NOT NULL, decided REAL);
CREATE TABLE IF NOT EXISTS attempts(
 id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
 generation INTEGER NOT NULL, state TEXT NOT NULL, started REAL NOT NULL, ended REAL);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_attempt ON attempts(state) WHERE state='RUNNING';
CREATE TABLE IF NOT EXISTS operations(
 id TEXT PRIMARY KEY, attempt_id TEXT NOT NULL REFERENCES attempts(id),
 idem_key TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, input_hash TEXT NOT NULL,
 state TEXT NOT NULL, external_ref TEXT);
CREATE TABLE IF NOT EXISTS outbox(
 id TEXT PRIMARY KEY, operation_id TEXT NOT NULL UNIQUE REFERENCES operations(id),
 state TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events(
 seq INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, entity TEXT NOT NULL,
 entity_id TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL);
"""

M2_JOURNAL_SCHEMA = """
CREATE TABLE IF NOT EXISTS m2_runs(
 attempt_id TEXT PRIMARY KEY REFERENCES attempts(id),
 envelope TEXT NOT NULL, profile_hash TEXT NOT NULL,
 stage TEXT NOT NULL, simulated INTEGER NOT NULL CHECK(simulated IN (0,1)));
CREATE TABLE IF NOT EXISTS m2_slot(
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), task_id TEXT NOT NULL REFERENCES tasks(id));
CREATE TABLE IF NOT EXISTS m2_requests(
 operation_id TEXT PRIMARY KEY REFERENCES operations(id), request TEXT NOT NULL,
 dispatch_generation INTEGER);
CREATE TABLE IF NOT EXISTS m2_publications(
 task_id TEXT PRIMARY KEY REFERENCES tasks(id), repository_id INTEGER NOT NULL,
 branch TEXT NOT NULL, head_sha TEXT, pr_number INTEGER,
 UNIQUE(repository_id,branch));
CREATE TABLE IF NOT EXISTS m2_plans(
 attempt_id TEXT PRIMARY KEY REFERENCES attempts(id),
 candidate_hash TEXT NOT NULL, tree_sha TEXT NOT NULL,
 parent_sha TEXT NOT NULL, public_summary TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS m2_ci_receipts(
 attempt_id TEXT PRIMARY KEY REFERENCES attempts(id), document TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS m2_jobs(
 id TEXT PRIMARY KEY, attempt_id TEXT NOT NULL REFERENCES attempts(id),
 ordinal INTEGER NOT NULL, plan_hash TEXT NOT NULL, document TEXT NOT NULL,
 state TEXT NOT NULL, container_id TEXT, exit_code INTEGER,
 created REAL NOT NULL, deadline REAL NOT NULL,
 UNIQUE(attempt_id,ordinal));
CREATE UNIQUE INDEX IF NOT EXISTS m2_one_owned_job ON m2_jobs((1)) WHERE state!='CLOSED';
CREATE TABLE IF NOT EXISTS m2_job_operations(
 id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES m2_jobs(id),
 kind TEXT NOT NULL, state TEXT NOT NULL, generation INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS m2_verifier_sources(
 job_id TEXT PRIMARY KEY REFERENCES m2_jobs(id), document TEXT NOT NULL, receipt_hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS m2_verifications(
 attempt_id TEXT PRIMARY KEY REFERENCES attempts(id), candidate_hash TEXT NOT NULL,
 profile_hash TEXT NOT NULL, document TEXT NOT NULL, receipt_hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS m2_cgroup_jobs(
 job_id TEXT PRIMARY KEY REFERENCES m2_jobs(id), policy_hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS m2_job_stops(
 job_id TEXT PRIMARY KEY REFERENCES m2_jobs(id), document TEXT NOT NULL, receipt_hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS m2_agents(
 attempt_id TEXT PRIMARY KEY REFERENCES attempts(id), plan TEXT NOT NULL, plan_hash TEXT NOT NULL,
 baseline TEXT NOT NULL, state TEXT NOT NULL, cleanup TEXT, frozen TEXT, report TEXT);
CREATE TABLE IF NOT EXISTS m2_agent_operations(
 id TEXT PRIMARY KEY, attempt_id TEXT NOT NULL REFERENCES m2_agents(attempt_id),
 kind TEXT NOT NULL, state TEXT NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS m2_agent_launch_once ON m2_agent_operations(attempt_id,kind)
 WHERE kind IN ('PREPARE','START');
CREATE TABLE IF NOT EXISTS m2_merges(
 task_id TEXT PRIMARY KEY REFERENCES tasks(id), attempt_id TEXT NOT NULL UNIQUE REFERENCES attempts(id),
 repository_id INTEGER NOT NULL, branch TEXT NOT NULL, pr_number INTEGER NOT NULL,
 head_sha TEXT NOT NULL, base_ref TEXT NOT NULL, merge_sha TEXT NOT NULL,
 verified_tree TEXT NOT NULL, merged_tree TEXT NOT NULL,
 merged_with_drift INTEGER NOT NULL CHECK(merged_with_drift IN (0,1)), observed_at REAL NOT NULL);
"""

# Optional extension: compact durable verifier verdicts. Never created implicitly;
# only ensure_verdict_schema activates it (requires the M2 journal schema).
M2_VERDICT_SCHEMA = """
CREATE TABLE IF NOT EXISTS m2_verdicts(
 attempt_id TEXT PRIMARY KEY REFERENCES attempts(id),
 generation INTEGER NOT NULL CHECK(generation>=0),
 candidate_id TEXT NOT NULL, base_sha TEXT NOT NULL, tree_hash TEXT NOT NULL,
 command_hash TEXT NOT NULL, repetitions INTEGER NOT NULL CHECK(repetitions BETWEEN 1 AND 10),
 profile_id TEXT NOT NULL, policy_id TEXT NOT NULL,
 advisory_hash TEXT NOT NULL,
 simulated INTEGER NOT NULL CHECK(simulated IN (0,1)),
 verdict TEXT NOT NULL CHECK(verdict IN ('pass','blocked','incomplete','pending-review')),
 reasons TEXT NOT NULL CHECK(length(reasons)<=4096), evidence_hash TEXT NOT NULL);
"""

# Optional extension: revised repository-scoped leases. Never created implicitly;
# only ensure_lease_schema activates it. Activation drops the legacy global
# one_active_attempt index (the repository lock enforces exclusivity per repository).
M2_LEASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS m2_workers(
 id TEXT PRIMARY KEY, registered REAL NOT NULL);
CREATE TABLE IF NOT EXISTS m2_fences(
 repository_id INTEGER PRIMARY KEY, fence INTEGER NOT NULL CHECK(fence>=0));
CREATE TABLE IF NOT EXISTS m2_leases(
 attempt_id TEXT PRIMARY KEY REFERENCES attempts(id),
 worker_id TEXT NOT NULL REFERENCES m2_workers(id),
 repository_id INTEGER NOT NULL, fence INTEGER NOT NULL CHECK(fence>0),
 acquired REAL NOT NULL, heartbeat REAL NOT NULL, expires REAL NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('ACTIVE','RELEASED')),
 UNIQUE(repository_id,fence));
CREATE UNIQUE INDEX IF NOT EXISTS m2_one_active_lease ON m2_leases(repository_id) WHERE state='ACTIVE';
CREATE TABLE IF NOT EXISTS m2_repository_locks(
 repository_id INTEGER PRIMARY KEY,
 attempt_id TEXT NOT NULL UNIQUE REFERENCES m2_leases(attempt_id),
 fence INTEGER NOT NULL CHECK(fence>0));
"""

# Optional extension: fenced run lifecycle on top of revised leases (budget, stage versions,
# durable memory reservations, retained-lock holds and reconciliation observations).
# Never created implicitly; only ensure_lifecycle_schema activates it.
M2_LIFECYCLE_SCHEMA = """
CREATE TABLE IF NOT EXISTS m2_lifecycle_config(
 singleton INTEGER PRIMARY KEY CHECK(singleton=1),
 budget_bytes INTEGER NOT NULL CHECK(budget_bytes>0));
CREATE TABLE IF NOT EXISTS m2_lifecycle(
 attempt_id TEXT PRIMARY KEY REFERENCES m2_leases(attempt_id),
 version INTEGER NOT NULL CHECK(version BETWEEN 1 AND 32),
 deadline REAL NOT NULL);
CREATE TABLE IF NOT EXISTS m2_reservations(
 attempt_id TEXT PRIMARY KEY REFERENCES m2_leases(attempt_id),
 bytes INTEGER NOT NULL CHECK(bytes>0),
 state TEXT NOT NULL CHECK(state IN ('ACTIVE','RELEASED')));
CREATE TABLE IF NOT EXISTS m2_holds(
 attempt_id TEXT PRIMARY KEY REFERENCES m2_leases(attempt_id),
 repository_id INTEGER NOT NULL, fence INTEGER NOT NULL CHECK(fence>0),
 reason TEXT NOT NULL CHECK(reason IN ('expired','restart','cancelled')),
 quiescent INTEGER NOT NULL CHECK(quiescent IN (0,1)),
 state TEXT NOT NULL CHECK(state IN ('HELD','RESOLVED')),
 created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS m2_observations(
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 attempt_id TEXT NOT NULL REFERENCES m2_leases(attempt_id),
 kind TEXT NOT NULL CHECK(kind IN ('quiescence','operation')),
 subject TEXT NOT NULL, value TEXT NOT NULL,
 accepted INTEGER NOT NULL CHECK(accepted IN (0,1)), at REAL NOT NULL);
"""

VERSION_KEY = "schema_version"
JOURNAL_KEY = "m2_journal_schema"
JOURNAL_VERSION = 1
VERDICT_KEY = "m2_verdict_schema"
VERDICT_VERSION = 1
LEASE_KEY = "m2_lease_schema"
LEASE_VERSION = 1
LIFECYCLE_KEY = "m2_lifecycle_schema"
LIFECYCLE_VERSION = 1
BASELINE_VERSION = 1

# Ordered (target_version, callable(cursor)) pairs for versions after the
# baseline. Each callable runs inside the migration transaction and must only
# use statements SQLite can roll back (no PRAGMAs, no VACUUM).
MIGRATIONS: tuple = ()


class MigrationError(RuntimeError):
    pass


def split_statements(script):
    """Split a script into complete statements so they run inside our transaction."""
    statements, buffer = [], ""
    for line in script.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            statements.append(buffer.strip())
            buffer = ""
    if buffer.strip():
        raise MigrationError("incomplete SQL statement in migration")
    return statements


def _baseline(cursor):
    for statement in split_statements(BASELINE_SCHEMA):
        cursor.execute(statement)


_QUOTED = re.compile(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|\[[^\]]*\]|`(?:[^`]|``)*`")


def _normalize_sql(sql):
    """Drop whitespace and fold case outside quoted literals/identifiers; keep quoted text verbatim."""
    out, pos = [], 0
    for m in _QUOTED.finditer(sql):
        out.append("".join(sql[pos:m.start()].split()).casefold())
        out.append(m.group())
        pos = m.end()
    out.append("".join(sql[pos:].split()).casefold())
    return "".join(out)


def _signature(db):
    """Structural fingerprint: objects, columns, keys, indexes (not data)."""
    sig = {}
    rows = db.execute("SELECT type,name,tbl_name,sql FROM sqlite_master "
                      "WHERE name NOT GLOB 'sqlite_*' ORDER BY type,name").fetchall()
    for kind, name, table, sql in rows:
        entry = {"table": table}
        if kind == "table":
            # table_xinfo adds the hidden/generated flag (index 6) to table_info.
            entry["columns"] = [tuple(r[1:7]) for r in db.execute(f'PRAGMA table_xinfo("{name}")')]
            upper = (sql or "").upper()
            entry["autoincrement"] = "AUTOINCREMENT" in upper
            # The baseline declares no collations or generated columns anywhere.
            entry["collate"] = "COLLATE" in upper
            entry["generated"] = "GENERATED" in upper or " AS (" in upper or " AS(" in upper
            entry["options"] = ("WITHOUT ROWID" in upper, "STRICT" in upper)
            # Table SQL text catches what PRAGMAs do not expose: CHECK constraints,
            # conflict clauses and foreign-key actions/deferrability.
            entry["sql"] = _normalize_sql(sql or "")
            entry["fks"] = sorted(tuple(r[2:5]) + (r[6], r[7])
                                  for r in db.execute(f'PRAGMA foreign_key_list("{name}")'))
            indexes = []
            for idx in db.execute(f'PRAGMA index_list("{name}")'):
                cols = tuple((r[2], r[4], r[5]) for r in db.execute(
                    f'PRAGMA index_xinfo("{idx[1]}")'))
                indexes.append((idx[3], idx[2], idx[4], cols))
            entry["indexes"] = sorted(indexes)
        elif kind == "index":
            entry["sql"] = " ".join((sql or "").split())
        sig[(kind, name)] = entry
    return sig


def _reference(journal, verdict=False, lease=False, lifecycle=False):
    ref = sqlite3.connect(":memory:", isolation_level=None)
    try:
        cursor = ref.cursor()
        _baseline(cursor)
        if lease:
            cursor.execute("DROP INDEX one_active_attempt")
            for statement in split_statements(M2_LEASE_SCHEMA):
                cursor.execute(statement)
        if lifecycle:
            for statement in split_statements(M2_LIFECYCLE_SCHEMA):
                cursor.execute(statement)
        if journal:
            for statement in split_statements(M2_JOURNAL_SCHEMA):
                cursor.execute(statement)
        if verdict:
            for statement in split_statements(M2_VERDICT_SCHEMA):
                cursor.execute(statement)
        return _signature(ref)
    finally:
        ref.close()


def _is_baseline(db):
    return _signature(db) == _reference(False)


def _is_baseline_or_journal(db):
    """Baseline, or baseline plus exactly the recognized M2 journal objects."""
    sig = _signature(db)
    return any(sig == _reference(j, v, lease, lifecycle) for lease, lifecycle in ((False, False), (True, False), (True, True))
               for j, v in ((False, False), (True, False), (True, True)))


def ensure_journal_schema(db, _before_commit=None):
    """Create or adopt the M2 journal schema in one transaction, or raise MigrationError.

    Fresh baseline databases get the journal objects and a version marker.
    Databases created before the marker existed are adopted only when the
    journal objects match the recognized definition exactly. Partial, malformed,
    marker-only or unsupported-version states are rejected and left untouched.
    """
    ref = _reference(True)
    own = {key for key in ref if key not in _reference(False)}
    cursor = db.cursor()
    try:
        cursor.execute("BEGIN IMMEDIATE")
        try:
            row = db.execute("SELECT v FROM settings WHERE k=?", (VERSION_KEY,)).fetchone()
            if row is None:
                raise MigrationError("journal requires a versioned controller database")
            version = parse_version(row[0])
            present = {(k, n) for k, n in db.execute(
                "SELECT type,name FROM sqlite_master WHERE name NOT GLOB 'sqlite_*'")}
            marker = db.execute("SELECT v FROM settings WHERE k=?", (JOURNAL_KEY,)).fetchone()
            if marker is not None and marker[0] != str(JOURNAL_VERSION):
                raise MigrationError("unsupported M2 journal schema version")
            have = present & own
            _check_lease_marker(db, present)
            _check_verdict_marker(db, present)
            if version == BASELINE_VERSION and not _is_baseline_or_journal(db):
                raise MigrationError("version 1 schema does not match baseline")
            if not have:
                if marker is not None:
                    raise MigrationError("journal marker present but journal schema missing")
                for statement in split_statements(M2_JOURNAL_SCHEMA):
                    cursor.execute(statement)
            else:
                actual = _signature(db)
                if have != own or any(actual[k] != ref[k] for k in own):
                    raise MigrationError("partial or malformed M2 journal schema")
            if marker is None:
                cursor.execute("INSERT INTO settings(k,v) VALUES(?,?)", (JOURNAL_KEY, str(JOURNAL_VERSION)))
            if _before_commit is not None:
                _before_commit(cursor)
            cursor.execute("COMMIT")
        except BaseException as exc:
            cursor.execute("ROLLBACK")
            if isinstance(exc, (MigrationError, KeyboardInterrupt, SystemExit)):
                raise
            raise MigrationError(f"journal schema failed: {exc}") from exc
    finally:
        cursor.close()


def parse_version(raw):
    if (not isinstance(raw, str) or not raw.isascii() or not raw.isdigit()
            or raw != str(int(raw)) or int(raw) < 1):
        raise MigrationError("malformed schema_version")
    return int(raw)


def _validate_migrations(migrations):
    for offset, (version, func) in enumerate(migrations):
        if version != BASELINE_VERSION + 1 + offset or not callable(func):
            raise MigrationError("migrations must be callable and consecutive from version 2")


def migrate(db, migrations=None):
    """Bring db to the latest version, or raise MigrationError leaving it unchanged.

    db must be a connection with isolation_level=None. Returns the final version.
    """
    migrations = MIGRATIONS if migrations is None else tuple(migrations)
    _validate_migrations(migrations)
    latest = BASELINE_VERSION + len(migrations)
    cursor = db.cursor()
    try:
        cursor.execute("BEGIN IMMEDIATE")
        try:
            current = _prepare(db, cursor)
            if current > latest:
                raise MigrationError(f"database schema version {current} is newer than supported {latest}")
            for version, func in migrations:
                if version > current:
                    func(cursor)
                    cursor.execute("UPDATE settings SET v=? WHERE k=?", (str(version), VERSION_KEY))
            cursor.execute("COMMIT")
        except BaseException as exc:
            cursor.execute("ROLLBACK")
            if isinstance(exc, (MigrationError, KeyboardInterrupt, SystemExit)):
                raise
            raise MigrationError(f"migration failed: {exc}") from exc
    finally:
        cursor.close()
    return latest


def _prepare(db, cursor):
    """Create, adopt or read the version inside the open transaction."""
    if db.execute("SELECT 1 FROM sqlite_master WHERE name NOT GLOB 'sqlite_*' LIMIT 1").fetchone() is None:
        _baseline(cursor)
        cursor.execute("INSERT INTO settings(k,v) VALUES(?,?)", (VERSION_KEY, str(BASELINE_VERSION)))
        return BASELINE_VERSION
    settings = [tuple(r[1:3]) for r in db.execute("PRAGMA table_info(settings)")]
    if settings != [("k", "TEXT"), ("v", "TEXT")]:
        raise MigrationError("incompatible unversioned schema: settings table missing or malformed")
    row = db.execute("SELECT v FROM settings WHERE k=?", (VERSION_KEY,)).fetchone()
    if row is None:
        if not _is_baseline(db):
            raise MigrationError("incompatible unversioned schema: does not match baseline")
        _check_journal_marker(db)
        _check_lease_marker(db)
        cursor.execute("INSERT INTO settings(k,v) VALUES(?,?)", (VERSION_KEY, str(BASELINE_VERSION)))
        return BASELINE_VERSION
    version = parse_version(row[0])
    if version == BASELINE_VERSION and not _is_baseline_or_journal(db):
        raise MigrationError("version 1 schema does not match baseline")
    _check_journal_marker(db)
    _check_lease_marker(db)
    return version


def _check_journal_marker(db):
    """Reject unsupported or inconsistent journal markers before any recovery runs."""
    marker = db.execute("SELECT v FROM settings WHERE k=?", (JOURNAL_KEY,)).fetchone()
    if marker is None:
        _check_verdict_marker(db, {(k, n) for k, n in db.execute(
            "SELECT type,name FROM sqlite_master WHERE name NOT GLOB 'sqlite_*'")})
        return
    if marker[0] != str(JOURNAL_VERSION):
        raise MigrationError("unsupported M2 journal schema version")
    own = {key for key in _reference(True) if key not in _reference(False)}
    present = {(k, n) for k, n in db.execute(
        "SELECT type,name FROM sqlite_master WHERE name NOT GLOB 'sqlite_*'")}
    if not own <= present:
        raise MigrationError("journal marker present but journal schema missing")
    _check_verdict_marker(db, present)


def _verdict_own():
    return {key for key in _reference(True, True) if key not in _reference(True)}


def _check_verdict_marker(db, present):
    """The verdict extension is all-or-nothing and only valid together with the journal marker."""
    marker = db.execute("SELECT v FROM settings WHERE k=?", (VERDICT_KEY,)).fetchone()
    have = present & _verdict_own()
    if marker is None:
        if have:
            raise MigrationError("verdict objects present without verdict marker")
        return
    if marker[0] != str(VERDICT_VERSION):
        raise MigrationError("unsupported verdict schema version")
    if db.execute("SELECT 1 FROM settings WHERE k=?", (JOURNAL_KEY,)).fetchone() is None:
        raise MigrationError("verdict marker present without journal marker")
    if have != _verdict_own():
        raise MigrationError("verdict marker present but verdict schema missing")
    ref = _reference(True, True)
    actual = _signature(db)
    if any(actual[k] != ref[k] for k in _verdict_own()):
        raise MigrationError("malformed verdict schema")


def ensure_verdict_schema(db, _before_commit=None):
    """Explicitly activate (or re-validate) the versioned verdict extension, or raise MigrationError.

    Requires a versioned database that already carries the exact M2 journal schema and marker.
    Partial, malformed, marker-only and unsupported states are rejected and left untouched.
    """
    cursor = db.cursor()
    try:
        cursor.execute("BEGIN IMMEDIATE")
        try:
            row = db.execute("SELECT v FROM settings WHERE k=?", (VERSION_KEY,)).fetchone()
            if row is None:
                raise MigrationError("verdicts require a versioned controller database")
            version = parse_version(row[0])
            if version > BASELINE_VERSION + len(MIGRATIONS):
                raise MigrationError("unsupported database schema version")
            if version == BASELINE_VERSION and not _is_baseline_or_journal(db):
                raise MigrationError("version 1 schema does not match baseline")
            jm = db.execute("SELECT v FROM settings WHERE k=?", (JOURNAL_KEY,)).fetchone()
            if jm is None or jm[0] != str(JOURNAL_VERSION):
                raise MigrationError("verdicts require the M2 journal schema")
            present = {(k, n) for k, n in db.execute(
                "SELECT type,name FROM sqlite_master WHERE name NOT GLOB 'sqlite_*'")}
            _check_lease_marker(db, present)
            own = _verdict_own()
            marker = db.execute("SELECT v FROM settings WHERE k=?", (VERDICT_KEY,)).fetchone()
            if marker is None and not (present & own):
                for statement in split_statements(M2_VERDICT_SCHEMA):
                    cursor.execute(statement)
                cursor.execute("INSERT INTO settings(k,v) VALUES(?,?)", (VERDICT_KEY, str(VERDICT_VERSION)))
                present = {(k, n) for k, n in db.execute(
                    "SELECT type,name FROM sqlite_master WHERE name NOT GLOB 'sqlite_*'")}
            _check_verdict_marker(db, present)
            if not _is_baseline_or_journal(db):
                raise MigrationError("unrecognized schema objects")
            if _before_commit is not None:
                _before_commit(cursor)
            cursor.execute("COMMIT")
        except BaseException as exc:
            cursor.execute("ROLLBACK")
            if isinstance(exc, (MigrationError, KeyboardInterrupt, SystemExit)):
                raise
            raise MigrationError(f"verdict schema failed: {exc}") from exc
    finally:
        cursor.close()


def _lease_own():
    return {key for key in _reference(False, False, True) if key not in _reference(False)}


def _check_lease_marker(db, present=None):
    """The lease extension is all-or-nothing, and its marker means the global index is gone."""
    if present is None:
        present = {(k, n) for k, n in db.execute(
            "SELECT type,name FROM sqlite_master WHERE name NOT GLOB 'sqlite_*'")}
    marker = db.execute("SELECT v FROM settings WHERE k=?", (LEASE_KEY,)).fetchone()
    own = _lease_own()
    have = present & own
    legacy_index = ("index", "one_active_attempt") in present
    _check_lifecycle_marker(db, present, marker is not None)
    if marker is None:
        if have:
            raise MigrationError("lease objects present without lease marker")
        return
    if marker[0] != str(LEASE_VERSION):
        raise MigrationError("unsupported lease schema version")
    if have != own:
        raise MigrationError("lease marker present but lease schema missing")
    if legacy_index:
        raise MigrationError("lease marker present but global attempt index remains")
    ref = _reference(False, False, True)
    actual = _signature(db)
    if any(actual[k] != ref[k] for k in own):
        raise MigrationError("malformed lease schema")


def _lifecycle_own():
    return {key for key in _reference(False, False, True, True) if key not in _reference(False, False, True)}


def _check_lifecycle_marker(db, present, leases):
    """The lifecycle extension is all-or-nothing and only valid with the lease extension and journal."""
    marker = db.execute("SELECT v FROM settings WHERE k=?", (LIFECYCLE_KEY,)).fetchone()
    own = _lifecycle_own()
    have = present & own
    if marker is None:
        if have:
            raise MigrationError("lifecycle objects present without lifecycle marker")
        return
    if marker[0] != str(LIFECYCLE_VERSION):
        raise MigrationError("unsupported lifecycle schema version")
    if not leases:
        raise MigrationError("lifecycle marker present without lease marker")
    if db.execute("SELECT 1 FROM settings WHERE k=?", (JOURNAL_KEY,)).fetchone() is None:
        raise MigrationError("lifecycle marker present without journal marker")
    if have != own:
        raise MigrationError("lifecycle marker present but lifecycle schema missing")
    ref = _reference(False, False, True, True)
    actual = _signature(db)
    if any(actual[k] != ref[k] for k in own):
        raise MigrationError("malformed lifecycle schema")


def _unresolved_legacy_state(db):
    """Describe unresolved legacy execution state that revised leases must not adopt, or None."""
    tables = {n for (n,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    checks = [
        ("running attempt", "SELECT 1 FROM attempts WHERE state='RUNNING'"),
        ("active task", "SELECT 1 FROM tasks WHERE state IN "
                        "('ACTIVE','STOPPING','AWAITING_MERGE','AWAITING_DECISION','BLOCKED_RECONCILIATION')"),
        ("unconfirmed operation", "SELECT 1 FROM operations WHERE state NOT IN ('CONFIRMED','NOT_SENT')"),
    ]
    if "m2_slot" in tables:
        checks.append(("global slot", "SELECT 1 FROM m2_slot"))
    if "m2_jobs" in tables:
        checks.append(("open job", "SELECT 1 FROM m2_jobs WHERE state!='CLOSED'"))
    for name, sql in checks:
        if db.execute(sql).fetchone() is not None:
            return name
    return None


def ensure_lease_schema(db, _before_commit=None):
    """Explicitly activate (or re-validate) revised repository leases, or raise MigrationError.

    Requires a versioned database whose structure is a recognized one. Activation is refused
    while unresolved legacy execution state exists; it then drops the global one-active-attempt
    index in the same transaction that creates the lease objects and marker.
    """
    cursor = db.cursor()
    try:
        cursor.execute("BEGIN IMMEDIATE")
        try:
            row = db.execute("SELECT v FROM settings WHERE k=?", (VERSION_KEY,)).fetchone()
            if row is None:
                raise MigrationError("leases require a versioned controller database")
            version = parse_version(row[0])
            if version > BASELINE_VERSION + len(MIGRATIONS):
                raise MigrationError("unsupported database schema version")
            if version == BASELINE_VERSION and not _is_baseline_or_journal(db):
                raise MigrationError("version 1 schema does not match baseline")
            present = {(k, n) for k, n in db.execute(
                "SELECT type,name FROM sqlite_master WHERE name NOT GLOB 'sqlite_*'")}
            marker = db.execute("SELECT v FROM settings WHERE k=?", (LEASE_KEY,)).fetchone()
            if marker is None and not (present & _lease_own()):
                if ("index", "one_active_attempt") not in present:
                    raise MigrationError("global attempt index missing before lease activation")
                _check_journal_marker(db)
                unresolved = _unresolved_legacy_state(db)
                if unresolved is not None:
                    raise MigrationError(f"unresolved legacy execution state ({unresolved}); refusing adoption")
                cursor.execute("DROP INDEX one_active_attempt")
                for statement in split_statements(M2_LEASE_SCHEMA):
                    cursor.execute(statement)
                cursor.execute("INSERT INTO settings(k,v) VALUES(?,?)", (LEASE_KEY, str(LEASE_VERSION)))
                present = {(k, n) for k, n in db.execute(
                    "SELECT type,name FROM sqlite_master WHERE name NOT GLOB 'sqlite_*'")}
            _check_lease_marker(db, present)
            if not _is_baseline_or_journal(db):
                raise MigrationError("unrecognized schema objects")
            if _before_commit is not None:
                _before_commit(cursor)
            cursor.execute("COMMIT")
        except BaseException as exc:
            cursor.execute("ROLLBACK")
            if isinstance(exc, (MigrationError, KeyboardInterrupt, SystemExit)):
                raise
            raise MigrationError(f"lease schema failed: {exc}") from exc
    finally:
        cursor.close()


def ensure_lifecycle_schema(db, budget_bytes=None, _before_commit=None):
    """Explicitly activate (or re-validate) the fenced lifecycle extension, or raise MigrationError.

    Requires active revised leases and the M2 journal schema. The memory budget is durable and
    immutable: it is required on first activation and must match on every later call that names it.
    """
    if budget_bytes is not None and (type(budget_bytes) is not int or budget_bytes <= 0):
        raise MigrationError("invalid lifecycle budget")
    cursor = db.cursor()
    try:
        cursor.execute("BEGIN IMMEDIATE")
        try:
            row = db.execute("SELECT v FROM settings WHERE k=?", (VERSION_KEY,)).fetchone()
            if row is None:
                raise MigrationError("lifecycle requires a versioned controller database")
            version = parse_version(row[0])
            if version > BASELINE_VERSION + len(MIGRATIONS):
                raise MigrationError("unsupported database schema version")
            if version == BASELINE_VERSION and not _is_baseline_or_journal(db):
                raise MigrationError("version 1 schema does not match baseline")
            if db.execute("SELECT 1 FROM settings WHERE k=?", (LEASE_KEY,)).fetchone() is None:
                raise MigrationError("lifecycle requires activated revised leases")
            jm = db.execute("SELECT v FROM settings WHERE k=?", (JOURNAL_KEY,)).fetchone()
            if jm is None or jm[0] != str(JOURNAL_VERSION):
                raise MigrationError("lifecycle requires the M2 journal schema")
            present = {(k, n) for k, n in db.execute(
                "SELECT type,name FROM sqlite_master WHERE name NOT GLOB 'sqlite_*'")}
            _check_lease_marker(db, present)
            marker = db.execute("SELECT v FROM settings WHERE k=?", (LIFECYCLE_KEY,)).fetchone()
            if marker is None and not (present & _lifecycle_own()):
                if budget_bytes is None:
                    raise MigrationError("lifecycle activation requires a budget")
                if (db.execute("SELECT 1 FROM m2_leases WHERE state='ACTIVE'").fetchone()
                        or db.execute("SELECT 1 FROM m2_repository_locks").fetchone()):
                    raise MigrationError("unresolved pre-lifecycle leases; refusing lifecycle activation")
                for statement in split_statements(M2_LIFECYCLE_SCHEMA):
                    cursor.execute(statement)
                cursor.execute("INSERT INTO m2_lifecycle_config VALUES(1,?)", (budget_bytes,))
                cursor.execute("INSERT INTO settings(k,v) VALUES(?,?)", (LIFECYCLE_KEY, str(LIFECYCLE_VERSION)))
                present = {(k, n) for k, n in db.execute(
                    "SELECT type,name FROM sqlite_master WHERE name NOT GLOB 'sqlite_*'")}
            _check_lifecycle_marker(db, present, True)
            stored = db.execute("SELECT budget_bytes FROM m2_lifecycle_config").fetchall()
            if len(stored) != 1:
                raise MigrationError("lifecycle budget is missing or ambiguous")
            if budget_bytes is not None and stored[0][0] != budget_bytes:
                raise MigrationError("lifecycle budget differs from the durable configuration")
            if not _is_baseline_or_journal(db):
                raise MigrationError("unrecognized schema objects")
            if _before_commit is not None:
                _before_commit(cursor)
            cursor.execute("COMMIT")
        except BaseException as exc:
            cursor.execute("ROLLBACK")
            if isinstance(exc, (MigrationError, KeyboardInterrupt, SystemExit)):
                raise
            raise MigrationError(f"lifecycle schema failed: {exc}") from exc
    finally:
        cursor.close()
