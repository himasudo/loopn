"""Durable, fail-closed M1 controller. No Codex, GitHub, shell, web, or agent execution.

The fake-attempt API exists exclusively for exercising persistence and recovery
semantics. This module is not an authenticated public server.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import tempfile
import time


class Conflict(RuntimeError):
    pass


class BusyController(Conflict):
    pass


class InvalidManifest(ValueError):
    pass


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)


def fingerprint(obj):
    return hashlib.sha256(encode(obj).encode("utf-8")).hexdigest()


def validate_manifest(manifest):
    """Reject unknown fields, invalid dependencies, cycles and unbounded jobs."""
    if not isinstance(manifest, dict) or set(manifest) != {"tasks", "scope", "limits"}:
        raise InvalidManifest("expected tasks, scope and limits")
    tasks, scope, limits = manifest["tasks"], manifest["scope"], manifest["limits"]
    if not isinstance(tasks, list) or not (1 <= len(tasks) <= 100):
        raise InvalidManifest("phase needs 1-100 tasks")
    if not isinstance(scope, dict) or not scope:
        raise InvalidManifest("scope is required")
    if (not isinstance(limits, dict)
            or type(limits.get("max_attempts")) is not int
            or not 1 <= limits["max_attempts"] <= 3
            or type(limits.get("runtime_seconds")) is not int
            or not 1 <= limits["runtime_seconds"] <= 3600):
        raise InvalidManifest("bounded attempts/runtime required")
    graph = {}
    for task in tasks:
        if not isinstance(task, dict) or set(task) != {"id", "kind", "depends_on", "acceptance"}:
            raise InvalidManifest("task fields invalid")
        key = task["id"]
        if (not isinstance(key, str) or not 1 <= len(key) <= 80
                or not all(ch.isascii() and (ch.isalnum() or ch in "_-") for ch in key)
                or key in graph):
            raise InvalidManifest("invalid or duplicate task id")
        if task["kind"] not in ("code", "investigation", "manual_external"):
            raise InvalidManifest("unsupported task kind")
        deps = task["depends_on"]
        if not isinstance(deps, list) or any(not isinstance(x, str) for x in deps) or len(deps) != len(set(deps)):
            raise InvalidManifest("invalid dependencies")
        if not isinstance(task["acceptance"], str) or not task["acceptance"].strip():
            raise InvalidManifest("acceptance required")
        graph[key] = deps
    if any(dep not in graph for deps in graph.values() for dep in deps):
        raise InvalidManifest("unknown dependency")
    visiting, visited = set(), set()

    def visit(node):
        if node in visiting:
            raise InvalidManifest("dependency cycle")
        if node not in visited:
            visiting.add(node)
            for dep in graph[node]:
                visit(dep)
            visiting.remove(node)
            visited.add(node)

    for node in graph:
        visit(node)
    try:
        encode(manifest)
    except (TypeError, ValueError) as exc:
        raise InvalidManifest("noncanonical manifest") from exc


SCHEMA = """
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


class Controller:
    """Exclusive SQLite writer with crash fencing and simulated attempts only.

    A second controller is rejected by flock. After a crash, an in-flight
    attempt is marked INTERRUPTED, its task BLOCKED_RECONCILIATION, and all
    unconfirmed operations UNKNOWN; it is never automatically re-run.
    """
    def __init__(self, path, *, clock=time.time):
        self.path = Path(path).expanduser().absolute()
        self.clock = clock
        self.db = None
        self.lock_fd = None
        if self.path.is_symlink():
            raise Conflict("database path must not be symlink")
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock_path = self.path.with_name(self.path.name + ".lock")
        self.lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(self.lock_fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise Conflict("unsafe lock file")
            try:
                fcntl.flock(self.lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise BusyController("controller already running") from exc
            # Refuse pre-existing database files that are readable/writable
            # by other users, foreign-owned, or not regular files.
            try:
                db_info = os.stat(self.path, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                if (not stat.S_ISREG(db_info.st_mode)
                        or db_info.st_uid != os.getuid()
                        or db_info.st_mode & 0o077):
                    raise Conflict("unsafe database permissions or file type")
            # New files must not be group/world readable.
            old_umask = os.umask(0o077)
            try:
                self.db = sqlite3.connect(self.path, isolation_level=None, timeout=5)
            finally:
                os.umask(old_umask)
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA busy_timeout=5000")
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.executescript(SCHEMA)
            if self.db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise Conflict("database integrity check failed")
            if self.db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise Conflict("database foreign key check failed")
            columns = {row[1] for row in self.db.execute("PRAGMA table_info(phases)")}
            if "authorized_until" not in columns:
                raise Conflict("incompatible local schema: migration required")
            with self.tx() as cursor:
                cursor.execute("INSERT OR IGNORE INTO settings VALUES ('generation','0')")
                cursor.execute("UPDATE settings SET v=CAST(v AS INTEGER)+1 WHERE k='generation'")
                self.generation = int(cursor.execute("SELECT v FROM settings WHERE k='generation'").fetchone()[0])
                # There is deliberately no integration that can resume real work.
                for attempt in cursor.execute("SELECT id,task_id FROM attempts WHERE state='RUNNING'").fetchall():
                    cursor.execute("UPDATE attempts SET state='INTERRUPTED',ended=? WHERE id=?",
                                   (self.clock(), attempt["id"]))
                    cursor.execute("UPDATE tasks SET state='BLOCKED_RECONCILIATION' WHERE id=?",
                                   (attempt["task_id"],))
                    cursor.execute("UPDATE operations SET state='UNKNOWN' WHERE attempt_id=? AND state='INTENT'",
                                   (attempt["id"],))
                    cursor.execute("UPDATE outbox SET state='HELD' WHERE operation_id IN (SELECT id FROM operations WHERE attempt_id=?) AND state='PENDING'",
                                   (attempt["id"],))
                    self.event(cursor, "attempt", attempt["id"], "interrupted_on_restart", {})
                # Restarted or restored approval records cannot authorize
                # work until controller reconciliation is implemented in M2.
                cursor.execute("UPDATE phases SET state='PAUSED_RECOVERY',version=version+1 WHERE state='APPROVED'")
                cursor.execute("""UPDATE tasks SET state='BLOCKED_RECONCILIATION'
                    WHERE state='QUEUED' AND phase_id IN
                    (SELECT id FROM phases WHERE state='PAUSED_RECOVERY')""")
                cursor.execute("UPDATE approvals SET state='RECONCILIATION_REQUIRED' WHERE state='REQUESTED'")
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None
        if self.lock_fd is not None:
            os.close(self.lock_fd)
            self.lock_fd = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    @contextmanager
    def tx(self):
        if self.db is None:
            raise Conflict("closed controller")
        cursor = self.db.cursor()
        cursor.execute("BEGIN IMMEDIATE")
        try:
            yield cursor
            cursor.execute("COMMIT")
        except BaseException:
            cursor.execute("ROLLBACK")
            raise
        finally:
            cursor.close()

    def event(self, cursor, entity, ident, action, details):
        cursor.execute("INSERT INTO events(at,entity,entity_id,action,detail) VALUES(?,?,?,?,?)",
                       (self.clock(), entity, ident, action, encode(details)))

    def project(self, name, repository_id, policy):
        if not isinstance(name, str) or not name.strip() or type(repository_id) is not int or repository_id <= 0 or not isinstance(policy, dict) or not policy:
            raise ValueError("invalid project")
        ident = secrets.token_hex(16)
        with self.tx() as cursor:
            cursor.execute("INSERT INTO projects(id,repository_id,name,policy_hash) VALUES(?,?,?,?)",
                           (ident, repository_id, name, fingerprint(policy)))
            self.event(cursor, "project", ident, "registered", {"repository_id": repository_id})
        return ident

    def phase(self, project_id, revision, manifest):
        validate_manifest(manifest)
        if type(revision) is not int or revision <= 0:
            raise ValueError("revision must be positive")
        ident = secrets.token_hex(16)
        with self.tx() as cursor:
            project = cursor.execute("SELECT policy_hash FROM projects WHERE id=?", (project_id,)).fetchone()
            if project is None:
                raise Conflict("unknown project")
            previous = cursor.execute("SELECT MAX(revision) AS latest FROM phases WHERE project_id=?",
                                      (project_id,)).fetchone()["latest"]
            if previous is not None and revision <= previous:
                raise Conflict("phase revision is stale")
            cursor.execute("UPDATE phases SET state='SUPERSEDED',version=version+1 WHERE project_id=? AND state IN ('AWAITING_APPROVAL','APPROVED')",
                           (project_id,))
            cursor.execute("UPDATE tasks SET state='BLOCKED' WHERE state='QUEUED' AND phase_id IN (SELECT id FROM phases WHERE project_id=? AND state='SUPERSEDED')",
                           (project_id,))
            cursor.execute("UPDATE approvals SET state='SUPERSEDED' WHERE state='REQUESTED' AND phase_id IN (SELECT id FROM phases WHERE project_id=? AND state='SUPERSEDED')",
                           (project_id,))
            cursor.execute("INSERT INTO phases(id,project_id,revision,hash,manifest,policy_hash,state) VALUES(?,?,?,?,?,?,?)",
                           (ident, project_id, revision, fingerprint(manifest), encode(manifest), project["policy_hash"], "AWAITING_APPROVAL"))
            self.event(cursor, "phase", ident, "proposed", {"hash": fingerprint(manifest)})
        return ident

    def request_approval(self, phase_id, principal, *, ttl=3600):
        if not isinstance(principal, str) or not principal.strip() or type(ttl) is not int or not 1 <= ttl <= 86400:
            raise ValueError("invalid approval request")
        nonce = secrets.token_hex(16)
        with self.tx() as cursor:
            phase = cursor.execute("SELECT * FROM phases WHERE id=?", (phase_id,)).fetchone()
            if phase is None or phase["state"] != "AWAITING_APPROVAL":
                raise Conflict("phase not awaiting approval")
            cursor.execute("INSERT INTO approvals VALUES(?,?,?,?,?,?,?,?,?)",
                           (nonce, phase_id, principal, phase["hash"], phase["policy_hash"], phase["version"], self.clock()+ttl, "REQUESTED", None))
            self.event(cursor, "approval", nonce, "requested", {"phase_id": phase_id})
        return nonce

    def decide(self, nonce, principal, *, grant):
        """Idempotent decision on exact frozen manifest. Principal is not authenticated in M1."""
        with self.tx() as cursor:
            approval = cursor.execute("SELECT * FROM approvals WHERE nonce=?", (nonce,)).fetchone()
            if approval is None or approval["principal"] != principal:
                raise Conflict("unknown approval or wrong principal")
            intended = "GRANTED" if grant else "REJECTED"
            if approval["state"] == intended:
                if grant:
                    active = cursor.execute("SELECT state,authorized_until FROM phases WHERE id=?",
                                            (approval["phase_id"],)).fetchone()
                    if (active is None or active["state"] != "APPROVED"
                            or active["authorized_until"] is None
                            or self.clock() >= active["authorized_until"]):
                        raise Conflict("historical grant no longer authorizes work")
                return intended
            if approval["state"] != "REQUESTED":
                raise Conflict("conflicting replay")
            phase = cursor.execute("SELECT * FROM phases WHERE id=?", (approval["phase_id"],)).fetchone()
            policy = cursor.execute("SELECT policy_hash FROM projects WHERE id=?", (phase["project_id"],)).fetchone()
            if (self.clock() >= approval["expires"] or phase["version"] != approval["expected_version"]
                    or phase["hash"] != approval["subject_hash"] or phase["policy_hash"] != policy["policy_hash"]
                    or phase["state"] != "AWAITING_APPROVAL"):
                raise Conflict("expired, stale or invalidated approval")
            cursor.execute("UPDATE approvals SET state=?, decided=? WHERE nonce=?",
                           (intended, self.clock(), nonce))
            cursor.execute("UPDATE phases SET state=?,version=version+1,authorized_until=? WHERE id=?",
                           ("APPROVED" if grant else "REJECTED", self.clock() + 7 * 86400 if grant else None, phase["id"]))
            if grant:
                for task in json.loads(phase["manifest"])["tasks"]:
                    cursor.execute("INSERT INTO tasks VALUES(?,?,?,?,?,?)",
                                   (secrets.token_hex(16), phase["id"], task["id"], task["kind"],
                                    encode(task["depends_on"]), "QUEUED"))
            self.event(cursor, "approval", nonce, "granted" if grant else "rejected", {})
            return intended

    def claim_fake(self, task_id):
        """Test adapter only. No actual job, external API, or network call."""
        with self.tx() as cursor:
            task = cursor.execute("""SELECT t.*,p.project_id,p.policy_hash,p.state AS phase_state,p.authorized_until
                FROM tasks t JOIN phases p ON t.phase_id=p.id WHERE t.id=?""", (task_id,)).fetchone()
            if (task is None or task["state"] != "QUEUED" or task["phase_state"] != "APPROVED"
                    or task["authorized_until"] is None or self.clock() >= task["authorized_until"]):
                raise Conflict("task not approved and queued")
            current = cursor.execute("SELECT policy_hash FROM projects WHERE id=?", (task["project_id"],)).fetchone()
            if current["policy_hash"] != task["policy_hash"]:
                raise Conflict("policy changed")
            if cursor.execute("SELECT 1 FROM attempts WHERE state='RUNNING'").fetchone():
                raise BusyController("one active task globally")
            for predecessor in json.loads(task["dependencies"]):
                row = cursor.execute("SELECT state FROM tasks WHERE phase_id=? AND local_id=?",
                                     (task["phase_id"], predecessor)).fetchone()
                if row is None or row["state"] != "COMPLETED":
                    raise Conflict("dependency has not completed")
            attempt_id = secrets.token_hex(16)
            cursor.execute("INSERT INTO attempts VALUES(?,?,?,?,?,?)",
                           (attempt_id, task_id, self.generation, "RUNNING", self.clock(), None))
            cursor.execute("UPDATE tasks SET state='ACTIVE' WHERE id=?", (task_id,))
            self.event(cursor, "attempt", attempt_id, "fake_claim", {"generation": self.generation})
        return attempt_id

    def finish_fake(self, attempt_id, *, outcome):
        if outcome not in ("passed", "failed", "cancelled"):
            raise ValueError("invalid fake outcome")
        with self.tx() as cursor:
            row = cursor.execute("""SELECT a.*,t.kind,t.state AS task_state
                FROM attempts a JOIN tasks t ON t.id=a.task_id WHERE a.id=?""", (attempt_id,)).fetchone()
            if row is None or row["state"] != "RUNNING" or row["generation"] != self.generation:
                raise Conflict("stale or inactive attempt")
            if cursor.execute("SELECT 1 FROM operations WHERE attempt_id=? AND state!='CONFIRMED'",
                              (attempt_id,)).fetchone():
                raise Conflict("unreconciled operation")
            policy = cursor.execute("""SELECT p.state, p.policy_hash, p.authorized_until,
                       pr.policy_hash AS current_policy
                FROM tasks t JOIN phases p ON t.phase_id=p.id
                JOIN projects pr ON p.project_id=pr.id WHERE t.id=?""",
                (row["task_id"],)).fetchone()
            unauthorized = (policy["state"] != "APPROVED" or policy["policy_hash"] != policy["current_policy"]
                            or policy["authorized_until"] is None or self.clock() >= policy["authorized_until"])
            new_state = ("CANCELLED" if outcome == "cancelled" or row["task_state"] == "STOPPING"
                         else ("BLOCKED" if unauthorized
                               else ("AWAITING_MERGE" if outcome == "passed" and row["kind"] == "code"
                                     else "COMPLETED" if outcome == "passed" else "BLOCKED")))
            cursor.execute("UPDATE attempts SET state=?,ended=? WHERE id=?",
                           (outcome.upper(), self.clock(), attempt_id))
            cursor.execute("UPDATE tasks SET state=? WHERE id=?", (new_state, row["task_id"]))
            self.event(cursor, "attempt", attempt_id, "fake_finished",
                       {"outcome": outcome, "task_state": new_state})

    def cancel(self, task_id):
        with self.tx() as cursor:
            row = cursor.execute("SELECT state FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                raise Conflict("unknown task")
            state = row["state"]
            if state in ("CANCELLED", "COMPLETED", "STOPPING"):
                return state
            if state == "ACTIVE":
                new_state = "STOPPING"
            elif state in ("QUEUED", "BLOCKED", "AWAITING_MERGE", "BLOCKED_RECONCILIATION"):
                new_state = "CANCELLED"
            else:
                raise Conflict("unsupported cancellation transition")
            cursor.execute("UPDATE tasks SET state=? WHERE id=?", (new_state, task_id))
            self.event(cursor, "task", task_id, "cancel_requested", {"state": new_state})
            return new_state

    def intent_fake(self, attempt_id, key, kind, request):
        """Durable operation/outbox intent only; never sends anything."""
        if not isinstance(key, str) or not key or kind not in ("FAKE_PUSH", "FAKE_PR", "FAKE_NOTICE"):
            raise ValueError("unsupported operation")
        value_hash = fingerprint(request)
        with self.tx() as cursor:
            prev = cursor.execute("SELECT * FROM operations WHERE idem_key=?", (key,)).fetchone()
            if prev:
                if (prev["attempt_id"], prev["kind"], prev["input_hash"]) != (attempt_id, kind, value_hash):
                    raise Conflict("idempotency mismatch")
                return prev["id"]
            attempt = cursor.execute("""SELECT a.state, a.generation, t.state AS task_state,
                       p.state AS phase_state, p.authorized_until, p.policy_hash,
                       pr.policy_hash AS current_policy
                FROM attempts a JOIN tasks t ON a.task_id=t.id
                JOIN phases p ON t.phase_id=p.id
                JOIN projects pr ON p.project_id=pr.id WHERE a.id=?""", (attempt_id,)).fetchone()
            if (attempt is None or attempt["state"] != "RUNNING"
                    or attempt["generation"] != self.generation or attempt["task_state"] != "ACTIVE"
                    or attempt["phase_state"] != "APPROVED"
                    or attempt["policy_hash"] != attempt["current_policy"]
                    or attempt["authorized_until"] is None or self.clock() >= attempt["authorized_until"]):
                raise Conflict("attempt is stale, cancelled or unauthorized")
            operation_id = secrets.token_hex(16)
            cursor.execute("INSERT INTO operations VALUES(?,?,?,?,?,?,?)",
                           (operation_id, attempt_id, key, kind, value_hash, "INTENT", None))
            cursor.execute("INSERT INTO outbox VALUES(?,?,?)",
                           (secrets.token_hex(16), operation_id, "PENDING"))
            self.event(cursor, "operation", operation_id, "fake_intent", {"kind": kind})
            return operation_id

    def uncertain(self, operation_id):
        with self.tx() as cursor:
            row = cursor.execute("SELECT state FROM operations WHERE id=?", (operation_id,)).fetchone()
            if row is None or row["state"] not in ("INTENT", "UNKNOWN"):
                raise Conflict("not a pending operation")
            cursor.execute("UPDATE operations SET state='UNKNOWN' WHERE id=?", (operation_id,))
            cursor.execute("UPDATE outbox SET state='HELD' WHERE operation_id=?", (operation_id,))
            self.event(cursor, "operation", operation_id, "outcome_unknown", {})

    def observe_fake(self, operation_id, observed_id):
        """Only simulation; external IDs will need trusted API verification in M2."""
        if not isinstance(observed_id, str) or not observed_id.strip() or len(observed_id) > 128:
            raise Conflict("observed id required")
        with self.tx() as cursor:
            operation = cursor.execute("SELECT state,external_ref FROM operations WHERE id=?",
                                       (operation_id,)).fetchone()
            if operation is None or (operation["state"] == "CONFIRMED" and operation["external_ref"] != observed_id):
                raise Conflict("unknown or conflicting observation")
            cursor.execute("UPDATE operations SET state='CONFIRMED',external_ref=? WHERE id=?",
                           (observed_id, operation_id))
            cursor.execute("UPDATE outbox SET state='ACKNOWLEDGED' WHERE operation_id=?", (operation_id,))
            self.event(cursor, "operation", operation_id, "fake_confirmed", {})

    def change_policy(self, project_id, policy):
        if not isinstance(policy, dict) or not policy:
            raise ValueError("policy required")
        with self.tx() as cursor:
            cursor.execute("UPDATE projects SET policy_hash=?,policy_version=policy_version+1 WHERE id=?",
                           (fingerprint(policy), project_id))
            if cursor.rowcount != 1:
                raise Conflict("unknown project")
            cursor.execute("UPDATE phases SET state='PAUSED',version=version+1 WHERE project_id=? AND state IN ('AWAITING_APPROVAL','APPROVED')",
                           (project_id,))
            cursor.execute("UPDATE tasks SET state='BLOCKED' WHERE state='QUEUED' AND phase_id IN (SELECT id FROM phases WHERE project_id=?)",
                           (project_id,))
            self.event(cursor, "project", project_id, "policy_changed", {})

    def read(self, table):
        if table not in ("projects", "phases", "tasks", "approvals", "attempts", "operations", "outbox", "events"):
            raise ValueError("unsupported table")
        return [dict(row) for row in self.db.execute("SELECT * FROM " + table)]

    def backup(self, destination):
        """Publish a verified, consistent UNENCRYPTED SQLite snapshot atomically.

        No final-path file appears until backup, integrity check and file sync
        succeed. A crash may leave a hidden .partial fixture, not a complete
        snapshot. The operator must use an encrypted storage destination.
        """
        dest = Path(destination).expanduser().absolute()
        if dest == self.path or dest.exists() or dest.is_symlink():
            raise Conflict("backup destination exists or is source")
        # Exclusive temp file on the destination filesystem. Hard-link publish
        # below refuses to overwrite a destination created concurrently.
        fd, partial = tempfile.mkstemp(prefix="." + dest.name + ".",
                                      suffix=".partial", dir=dest.parent)
        published = False
        try:
            os.fchmod(fd, 0o600)
            os.close(fd)
            fd = -1
            target = sqlite3.connect(partial)
            try:
                self.db.backup(target)
                if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise Conflict("invalid backup snapshot")
                if target.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise Conflict("invalid backup relationships")
            finally:
                target.close()
            fd = os.open(partial, os.O_RDONLY | os.O_NOFOLLOW)
            os.fsync(fd)
            os.close(fd)
            fd = -1
            os.link(partial, dest, follow_symlinks=False)
            published = True
            os.unlink(partial)
            dir_fd = os.open(dest.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except BaseException:
            if published:
                os.unlink(dest)
            raise
        finally:
            if fd != -1:
                os.close(fd)
            try:
                os.unlink(partial)
            except FileNotFoundError:
                pass
