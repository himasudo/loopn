"""Durable state for Loopn: projects, approved phases, tasks, attempts, operations, verdicts.

One SQLite file, one writer process (enforced with flock). Every state change is
a single transaction, so a restart can always resume from the recorded stage.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import tempfile
import threading
import time


class Conflict(RuntimeError):
    pass


class BusyController(Conflict):
    pass


class StaleFence(Conflict):
    """The caller no longer holds the attempt (its lease was taken over)."""


class Cancelled(Conflict):
    """The owner cancelled the task while the attempt was running."""


class ApprovalLost(Conflict):
    """The plan's approval ran out, or the project's policy changed after it was given. The plan can be approved
    again (`Store.reapprove`); `phase` and `hash` say which, for whoever tells the owner."""
    def __init__(self, message, phase, hash):
        super().__init__(message)
        self.phase, self.hash = phase, hash


class InvalidManifest(ValueError):
    pass


class InvalidPolicy(ValueError):
    pass


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)


def fingerprint(obj):
    return hashlib.sha256(encode(obj).encode("utf-8")).hexdigest()


def same_policy(stored, policy):
    """Whether a policy stored as text is the policy given, once both have their defaults. A project registered
    before a setting existed stores a policy without it; that is not a change to the policy."""
    try:
        return fingerprint(validate_policy(json.loads(stored))) == fingerprint(validate_policy(policy))
    except (InvalidPolicy, ValueError):
        return False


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


POLICY_DEFAULTS = {
    "protected": [".github/**", ".gitmodules", ".gitattributes"],
    "required_checks": [],
    "max_files": 200,
    "max_file_bytes": 1_000_000,
    "author": {"name": "Loopn", "email": ""},
    "autonomy": {},
    "acceptance": {},
}

# Acceptance tests are written per task by a second agent and kept away from the implementer.
# `hidden_tests` turns that on; `paths` is where the tests may be placed.
# `publish_tests` adds the accepted tests to the pull request, so the repository keeps them.
ACCEPTANCE_DEFAULTS = {"hidden_tests": False, "paths": ["tests/**"], "max_files": 5, "publish_tests": True}


def acceptance_settings(policy):
    """The policy's acceptance settings with defaults, also for a project registered before they existed."""
    return {**ACCEPTANCE_DEFAULTS, **policy.get("acceptance", {})}

# Whose comments on a pull request Loopn acts on (see review.py). Empty: none, and GitHub is not asked for them.
# Not part of POLICY_DEFAULTS, so a policy that does not mention it keeps the hash it had before.
REVIEW_DEFAULTS = {"reviewers": []}

# How long a pull request may wait for its required checks, counted from the push. Optional in the policy and not
# in POLICY_DEFAULTS, so a policy that does not mention it keeps the hash it had before; this is its value then.
CI_TIMEOUT_MINUTES = 120


def ci_timeout_seconds(policy):
    """Seconds the pipeline waits for the required checks of a pull request, also for a project registered
    before the setting existed."""
    return 60 * policy.get("ci_timeout_minutes", CI_TIMEOUT_MINUTES)
_LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?")


def review_settings(policy):
    """The policy's review settings with defaults, also for a project registered before they existed."""
    return {**REVIEW_DEFAULTS, **policy.get("review", {})}

# What Loopn may do without the owner. `autonomous` approves its own plans when they stay inside
# these limits and merges its own pull requests; `assisted` only merges; `supervised` does neither.
# `max_replans`: how many times Loopn plans what is left of a goal by itself when a task of it cannot be done.
AUTONOMY_DEFAULTS = {"level": "autonomous", "max_tasks": 10, "max_attempts": 3, "paths": ["**"],
                     "merge_method": "squash", "max_replans": 2}
LEVELS = ("autonomous", "assisted", "supervised")


def autonomy_settings(policy):
    """The policy's autonomy settings with defaults, also for a project registered before one of them existed."""
    return {**AUTONOMY_DEFAULTS, **policy.get("autonomy", {})}


BEHAVIOR_LENGTH = 300     # characters in one sentence of what a task's acceptance tests check


def check_keepable(tests, canary, behaviors):
    """Raise ValueError unless acceptance tests can be kept as they are: 1 to 20 files of tests and of canary at
    relative paths, of at most 64 KiB each, and at most 10 short sentences saying what they check. The tester's
    answer is checked with this before it is accepted (see tester.check_hidden), so what is accepted can be kept."""
    if not isinstance(behaviors, (list, tuple)) or len(behaviors) > 10:
        raise ValueError("say what the tests check in at most 10 sentences")
    for number, sentence in enumerate(behaviors, 1):
        if not isinstance(sentence, str) or not sentence.strip():
            raise ValueError("behavior %d is empty" % number)
        if len(sentence) > BEHAVIOR_LENGTH:
            raise ValueError("behavior %d is %d characters long; keep each to one sentence of at most %d"
                             % (number, len(sentence), BEHAVIOR_LENGTH))
    for name, files in (("tests", tests), ("canary", canary)):
        if not isinstance(files, dict) or not files or len(files) > 20:
            raise ValueError("%s must be 1 to 20 files" % name)
        for path, text in files.items():
            check_relative_path(path)
            if not isinstance(text, str) or len(text.encode()) > 65536:
                raise ValueError("%s file %s is not text of at most 64 KiB" % (name, path))


def check_relative_path(path):
    """Raise ValueError unless path is a plain relative path inside a repository."""
    parts = path.split("/") if isinstance(path, str) else [""]
    if not path or path.startswith("/") or "\\" in path or "" in parts or any(
            part in (".", "..", ".git") for part in parts):
        raise ValueError("bad path: %r" % (path,))


def _strings(value):
    return isinstance(value, list) and all(isinstance(x, str) and x for x in value)


def validate_policy(policy):
    """Return the policy with defaults applied, or raise InvalidPolicy."""
    if not isinstance(policy, dict):
        raise InvalidPolicy("policy must be a table")
    known = {"remote", "base", "test_command", "review", "ci_timeout_minutes", *POLICY_DEFAULTS}
    if set(policy) - known:
        raise InvalidPolicy("unknown policy field: " + ", ".join(sorted(set(policy) - known)))
    full = {**POLICY_DEFAULTS, **policy}
    if not isinstance(full.get("remote"), str) or not full["remote"]:
        raise InvalidPolicy("remote is required")
    if not isinstance(full.get("base"), str) or not full["base"] or full["base"].startswith("-"):
        raise InvalidPolicy("base branch is required")
    if not _strings(full.get("test_command")) or not full["test_command"]:
        raise InvalidPolicy("test_command must be a non-empty list of strings")
    if not _strings(full["protected"]) or not _strings(full["required_checks"]):
        raise InvalidPolicy("protected and required_checks must be lists of strings")
    for key in ("max_files", "max_file_bytes"):
        if type(full[key]) is not int or full[key] <= 0:
            raise InvalidPolicy(key + " must be a positive integer")
    autonomy = full["autonomy"]
    if not isinstance(autonomy, dict) or set(autonomy) - set(AUTONOMY_DEFAULTS):
        raise InvalidPolicy("unknown autonomy field")
    autonomy = full["autonomy"] = {**AUTONOMY_DEFAULTS, **autonomy}
    if (autonomy["level"] not in LEVELS or autonomy["merge_method"] not in ("merge", "squash", "rebase")
            or not _strings(autonomy["paths"])
            or type(autonomy["max_tasks"]) is not int or not 1 <= autonomy["max_tasks"] <= 100
            or type(autonomy["max_attempts"]) is not int or not 1 <= autonomy["max_attempts"] <= 3
            or type(autonomy["max_replans"]) is not int or not 0 <= autonomy["max_replans"] <= 5):
        raise InvalidPolicy("invalid autonomy settings")
    acceptance = full["acceptance"]
    if not isinstance(acceptance, dict) or set(acceptance) - set(ACCEPTANCE_DEFAULTS):
        raise InvalidPolicy("unknown acceptance field")
    acceptance = full["acceptance"] = {**ACCEPTANCE_DEFAULTS, **acceptance}
    if (type(acceptance["hidden_tests"]) is not bool or type(acceptance["publish_tests"]) is not bool
            or not _strings(acceptance["paths"])
            or not acceptance["paths"] or type(acceptance["max_files"]) is not int
            or not 1 <= acceptance["max_files"] <= 20):
        raise InvalidPolicy("invalid acceptance settings")
    if "ci_timeout_minutes" in full and (type(full["ci_timeout_minutes"]) is not int
                                         or not 1 <= full["ci_timeout_minutes"] <= 1440):
        raise InvalidPolicy("ci_timeout_minutes must be a whole number of minutes from 1 to 1440")
    if "review" in full:
        review = full["review"]
        if not isinstance(review, dict) or set(review) - set(REVIEW_DEFAULTS):
            raise InvalidPolicy("unknown review field")
        names = review.get("reviewers", [])
        if (not isinstance(names, list) or len(names) > 10
                or not all(isinstance(name, str) and _LOGIN.fullmatch(name) for name in names)):
            raise InvalidPolicy("review.reviewers must be a list of up to 10 GitHub logins")
    author = full["author"]
    if (not isinstance(author, dict) or set(author) != {"name", "email"}
            or not isinstance(author["name"], str) or not author["name"].strip()
            or not isinstance(author["email"], str)
            or any(ch in author["name"] + author["email"] for ch in "<>\n")):
        raise InvalidPolicy("author needs name and email")
    return full


SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS projects(
 id TEXT PRIMARY KEY, repository TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
 policy TEXT NOT NULL, policy_hash TEXT NOT NULL, policy_version INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS phases(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
 revision INTEGER NOT NULL, hash TEXT NOT NULL, manifest TEXT NOT NULL,
 policy_hash TEXT NOT NULL, state TEXT NOT NULL, version INTEGER NOT NULL DEFAULT 1,
 authorized_until REAL, goal_id TEXT REFERENCES goals(id),
 UNIQUE(project_id,revision));
CREATE TABLE IF NOT EXISTS tasks(
 id TEXT PRIMARY KEY, phase_id TEXT NOT NULL REFERENCES phases(id),
 local_id TEXT NOT NULL, kind TEXT NOT NULL, dependencies TEXT NOT NULL,
 acceptance TEXT NOT NULL, state TEXT NOT NULL,
 attempts_used INTEGER NOT NULL DEFAULT 0, reason TEXT,
 extra INTEGER NOT NULL DEFAULT 0,
 UNIQUE(phase_id,local_id));
CREATE TABLE IF NOT EXISTS approvals(
 nonce TEXT PRIMARY KEY, phase_id TEXT NOT NULL REFERENCES phases(id),
 principal TEXT NOT NULL, subject_hash TEXT NOT NULL, policy_hash TEXT NOT NULL,
 expected_version INTEGER NOT NULL, expires REAL NOT NULL,
 state TEXT NOT NULL, decided REAL);
CREATE TABLE IF NOT EXISTS attempts(
 id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
 project_id TEXT NOT NULL REFERENCES projects(id), n INTEGER NOT NULL,
 state TEXT NOT NULL, stage TEXT NOT NULL, fence INTEGER NOT NULL,
 owner TEXT NOT NULL, lease_until REAL NOT NULL,
 adapter TEXT, base_sha TEXT, tree_sha TEXT, commit_sha TEXT, branch TEXT,
 pr_number INTEGER, merge_sha TEXT, detail TEXT,
 started REAL NOT NULL, ended REAL,
 integrating INTEGER NOT NULL DEFAULT 0, exclusive INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS operations(
 id TEXT PRIMARY KEY, attempt_id TEXT NOT NULL REFERENCES attempts(id),
 idem_key TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, input_hash TEXT NOT NULL,
 state TEXT NOT NULL, external_ref TEXT);
CREATE TABLE IF NOT EXISTS verdicts(
 base_sha TEXT NOT NULL, tree_sha TEXT NOT NULL, command_hash TEXT NOT NULL,
 policy_hash TEXT NOT NULL, attempt_id TEXT NOT NULL REFERENCES attempts(id),
 passed INTEGER NOT NULL, reason TEXT NOT NULL, output TEXT NOT NULL, at REAL NOT NULL,
 PRIMARY KEY(base_sha,tree_sha,command_hash,policy_hash));
CREATE TABLE IF NOT EXISTS goals(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id), text TEXT NOT NULL,
 state TEXT NOT NULL, phase_id TEXT REFERENCES phases(id), reason TEXT, created REAL NOT NULL,
 replans INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS goal_needs(
 goal_id TEXT NOT NULL REFERENCES goals(id), needs TEXT NOT NULL REFERENCES goals(id), source TEXT NOT NULL,
 why TEXT NOT NULL, removed INTEGER NOT NULL DEFAULT 0, at REAL NOT NULL,
 PRIMARY KEY(goal_id, needs));
CREATE TABLE IF NOT EXISTS hidden(
 task_id TEXT PRIMARY KEY REFERENCES tasks(id), tests TEXT NOT NULL, canary TEXT NOT NULL,
 behaviors TEXT NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS agent_health(
 name TEXT PRIMARY KEY, status TEXT NOT NULL, until REAL NOT NULL, reason TEXT NOT NULL, since REAL NOT NULL);
CREATE TABLE IF NOT EXISTS agent_runs(
 seq INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT NOT NULL, job TEXT NOT NULL,
 started REAL NOT NULL, ended REAL NOT NULL, status TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events(
 seq INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, entity TEXT NOT NULL,
 entity_id TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS account_limits(
 account TEXT PRIMARY KEY, plan TEXT, windows TEXT NOT NULL, source TEXT NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS merge_approvals(
 attempt_id TEXT PRIMARY KEY REFERENCES attempts(id), sha TEXT NOT NULL, by TEXT NOT NULL, at REAL NOT NULL);
"""

# Made after the tables exist, and after an older database has been given the columns they use.
INDEXES = """
CREATE UNIQUE INDEX IF NOT EXISTS one_integrating_attempt_per_project
 ON attempts(project_id) WHERE state='RUNNING' AND integrating=1;
CREATE INDEX IF NOT EXISTS events_of_one_entity ON events(entity, entity_id);
CREATE INDEX IF NOT EXISTS agent_runs_by_time ON agent_runs(started);
"""

STAGES = ("CLAIMED", "WORKSPACE", "FROZEN", "VERIFIED", "PUBLISHED", "CI_GREEN")
_ATTEMPT_FIELDS = {"adapter", "base_sha", "tree_sha", "commit_sha", "branch", "pr_number", "detail"}
# How the pipeline words a rejection of the work itself; see Store.agent_outcomes.
JUDGED = ("verification: ", "CI on ", "review: ", "agent ", "workspace rejected: ")
# How the pipeline words an attempt whose work no longer fits the branch it was meant for. The task is
# tried again on the newer branch, alone (see Store.claim).
CONFLICT = "conflict with "
# How the pipeline words the end of an attempt whose pull request cannot be merged as it is: someone closed it, or
# someone pushed to its branch. `Store.retry` queues a new attempt for these and takes any other one up where it stopped.
PR_CLOSED = "pull request closed without merge"
PR_MOVED = "pull request head changed after verification"
# What the detail of an attempt starts with while GitHub's rate limit holds it back. What the detail said before, which
# is why its agent was chosen, follows after NOTE_END and comes back when the wait is over.
RATE_LIMIT_NOTE = "waiting: GitHub rate limit"
NOTE_END = " | "
# How the pipeline words a task for which no tester wrote acceptance tests that Loopn could use.
TESTS_UNUSABLE = "could not write usable acceptance tests"
# How a task's block is worded when planning what is left of its goal again may get past it: its work was rejected
# on every attempt it had, or no tester could write its tests. A smaller task, or one stated more exactly, may go
# through. Anything else is for the owner: they cancelled it, GitHub refused the merge, someone closed the pull
# request, CI never reported, the policy changed, or Loopn itself could not go on.
REPLANNABLE = JUDGED + (CONFLICT, TESTS_UNUSABLE)
_TABLES = ("projects", "phases", "tasks", "approvals", "attempts", "operations", "verdicts", "goals", "goal_needs", "hidden",
           "agent_health", "agent_runs", "events", "account_limits", "merge_approvals")
GOAL_LIVE = ("QUEUED", "PLANNED", "NEEDS_OWNER", "RUNNING")
AUTONOMY_PRINCIPAL = "loopn:autonomy"
# Why the queued tasks of a plan were blocked when the project's policy changed. `Store.reapprove` queues them again.
POLICY_CHANGED = "policy changed"
APPROVAL_LIFETIME = 7 * 86400      # seconds a granted approval lets the plan's tasks run


def _without_rate_limit_note(detail):
    """The detail with the note of a rate limit taken off its front, or None when nothing else was in it."""
    detail = detail or ""
    if detail.startswith(RATE_LIMIT_NOTE):
        detail = detail.partition(NOTE_END)[2]
    return detail or None


class Store:
    """The SQLite state. The controller opens it exclusively: a second controller on the same file is refused.

    Other commands open it with exclusive=False. Every change they make is one transaction, so they can
    run while the controller does; only the controller assumes nothing else is running.

    `threads=True` lets several threads share one store (the status server does). The caller then has to
    take turns: a connection must not be used by two threads at once.

    `concurrent=True` gives every thread that uses the store a connection of its own, so threads need not
    take turns. The controller uses it when it works on several attempts at once; each change is still one
    transaction, and SQLite lets one writer in at a time.
    """

    def __init__(self, path, *, clock=time.time, exclusive=True, threads=False, concurrent=False):
        if threads and concurrent:
            raise ValueError("threads and concurrent are two ways to use several threads; pick one")
        self.path = Path(path).expanduser().absolute()
        self.clock = clock
        self.lock_fd = None
        self.concurrent = concurrent
        self._shared = threads
        self._main = None
        self._local = threading.local()
        self._others = []
        self._guard = threading.Lock()
        self._closed = False
        if self.path.is_symlink():
            raise Conflict("database path must not be symlink")
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            if exclusive:
                lock_path = self.path.with_name(self.path.name + ".lock")
                self.lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
                info = os.fstat(self.lock_fd)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                    raise Conflict("unsafe lock file")
                try:
                    fcntl.flock(self.lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise BusyController("controller already running") from exc
            try:
                db_info = os.stat(self.path, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                if (not stat.S_ISREG(db_info.st_mode)
                        or db_info.st_uid != os.getuid()
                        or db_info.st_mode & 0o077):
                    raise Conflict("unsafe database permissions or file type")
            old_umask = os.umask(0o077)
            try:
                self._main = self._connect()
            finally:
                os.umask(old_umask)
            self._local.db = self._main
            self._main.executescript(SCHEMA)
            if self._main.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise Conflict("database integrity check failed")
            if self._main.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise Conflict("database foreign key check failed")
            columns = {row[1] for row in self._main.execute("PRAGMA table_info(attempts)")}
            if "fence" not in columns:
                raise Conflict("incompatible local schema: migration required")
            # A database made before attempts could run side by side: add what they use, and drop the
            # index that allowed one running attempt per project.
            for column in ("integrating", "exclusive"):
                if column not in columns:
                    try:
                        self._main.execute("ALTER TABLE attempts ADD COLUMN %s INTEGER NOT NULL DEFAULT 0" % column)
                    except sqlite3.OperationalError as exc:
                        if "duplicate column" not in str(exc):    # another process upgraded it first
                            raise
            # attempts the owner granted beyond the plan's (see `retry`)
            self._add_column("tasks", "extra", "INTEGER NOT NULL DEFAULT 0")
            # how many times Loopn planned what was left of a goal by itself (see `replan_goal`)
            self._add_column("goals", "replans", "INTEGER NOT NULL DEFAULT 0")
            if self._add_column("phases", "goal_id", "TEXT REFERENCES goals(id)"):
                # Plans made before a plan knew its goal: the goal that points at it is its goal.
                self._main.execute("UPDATE phases SET goal_id=(SELECT id FROM goals WHERE goals.phase_id=phases.id) "
                                   "WHERE goal_id IS NULL")
            self._link_old_plans()
            self._main.execute("DROP INDEX IF EXISTS one_active_attempt_per_project")
            self._main.executescript(INDEXES)
            with self.tx() as cursor:
                cursor.execute("INSERT OR IGNORE INTO settings VALUES ('fence','0')")
        except BaseException:
            self.close()
            raise

    def _link_old_plans(self):
        """Give a plan made before plans knew their goal the goal it was made for, which the event recorded when
        the goal was planned names. A goal that was planned again had stopped pointing at its earlier plan, which
        then looked like a plan proposed by hand. Plans proposed by hand have no such event and keep no goal."""
        try:
            self._main.execute("""UPDATE phases SET goal_id=(SELECT e.entity_id FROM events e WHERE e.entity='goal'
                    AND e.action='planned' AND json_extract(e.detail,'$.phase_id')=phases.id LIMIT 1)
                WHERE goal_id IS NULL AND EXISTS (SELECT 1 FROM events e WHERE e.entity='goal' AND e.action='planned'
                    AND json_extract(e.detail,'$.phase_id')=phases.id)""")
        except sqlite3.OperationalError as exc:
            if "json_extract" not in str(exc) and "locked" not in str(exc):   # an SQLite without JSON, or busy
                raise

    def _add_column(self, table, column, kind):
        """Give a table made by an older Loopn a column it lacks. True when this call added it."""
        if column in {row[1] for row in self._main.execute("PRAGMA table_info(%s)" % table)}:
            return False
        try:
            self._main.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, column, kind))
        except sqlite3.OperationalError as exc:
            if "duplicate column" not in str(exc):    # another process upgraded it first
                raise
            return False
        return True

    def _connect(self):
        """A new connection. Only the first one is made under the umask: the file exists by the time others are."""
        db = sqlite3.connect(self.path, isolation_level=None, timeout=5,
                             check_same_thread=not (self._shared or self.concurrent))
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        return db

    @property
    def db(self):
        """This thread's connection; None once the store is closed."""
        if self._closed:
            return None
        if not self.concurrent:
            return self._main
        connection = getattr(self._local, "db", None)
        if connection is None:
            with self._guard:
                if self._closed:
                    return None
                connection = self._connect()
                self._others.append(connection)
            self._local.db = connection
        return connection

    def close(self):
        with self._guard:
            self._closed = True
            connections = [self._main, *self._others]
            self._main, self._others = None, []
        for connection in connections:
            if connection is not None:
                connection.close()
        if self.lock_fd is not None:
            os.close(self.lock_fd)
            self.lock_fd = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    @contextmanager
    def tx(self):
        db = self.db
        if db is None:
            raise Conflict("closed store")
        cursor = db.cursor()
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

    # ---- projects, phases, approvals -------------------------------------------------

    def project(self, name, repository, policy):
        if (not isinstance(name, str) or not name.strip() or not isinstance(repository, str)
                or repository.count("/") != 1 or not all(repository.split("/"))):
            raise ValueError("project needs a name and an owner/name repository")
        policy = validate_policy(policy)
        ident = secrets.token_hex(16)
        with self.tx() as cursor:
            cursor.execute("INSERT INTO projects(id,repository,name,policy,policy_hash) VALUES(?,?,?,?,?)",
                           (ident, repository, name, encode(policy), fingerprint(policy)))
            self.event(cursor, "project", ident, "registered", {"repository": repository})
        return ident

    def change_policy(self, project_id, policy):
        """Apply a new policy. A policy change invalidates every approval made under the old policy. A plan that was
        approved is paused and its queued tasks are blocked, until the owner approves it again (`reapprove`). A plan
        that is still waiting for its first approval has nothing to take back: it goes on waiting, under the new
        policy, and a request for its approval made under the old one can no longer be decided. The same policy
        changes nothing and returns None; otherwise the numbers of plans paused, tasks blocked and plans left
        waiting."""
        policy = validate_policy(policy)
        with self.tx() as cursor:
            row = cursor.execute("SELECT policy,policy_hash FROM projects WHERE id=?", (project_id,)).fetchone()
            if row is None:
                raise Conflict("unknown project")
            wanted = fingerprint(policy)
            if row["policy_hash"] == wanted or same_policy(row["policy"], policy):
                return None
            cursor.execute("UPDATE projects SET policy=?,policy_hash=?,policy_version=policy_version+1 WHERE id=?",
                           (encode(policy), wanted, project_id))
            plans = cursor.execute("UPDATE phases SET state='PAUSED',version=version+1 WHERE project_id=? AND state='APPROVED'",
                                   (project_id,)).rowcount
            waiting = cursor.execute("UPDATE phases SET policy_hash=?,version=version+1 WHERE project_id=? AND state='AWAITING_APPROVAL'",
                                     (wanted, project_id)).rowcount
            tasks = cursor.execute("UPDATE tasks SET state='BLOCKED',reason=? WHERE state='QUEUED' AND phase_id IN (SELECT id FROM phases WHERE project_id=?)",
                                   (POLICY_CHANGED, project_id)).rowcount
            self.event(cursor, "project", project_id, "policy_changed", {})
            return {"plans": plans, "tasks": tasks, "waiting": waiting}

    def phase(self, project_id, revision, manifest):
        """Propose a plan by hand. It belongs to no goal, and replaces the plan proposed by hand before it."""
        validate_manifest(manifest)
        if type(revision) is not int or revision <= 0:
            raise ValueError("revision must be positive")
        with self.tx() as cursor:
            return self._phase(cursor, project_id, revision, manifest)

    def _phase(self, cursor, project_id, revision, manifest, goal_id=None):
        """Record a plan awaiting approval. It replaces the plan of the same goal that has not finished, if there
        is one (or the last plan proposed by hand, for a plan proposed by hand); the plans of other goals go on."""
        ident = secrets.token_hex(16)
        project = cursor.execute("SELECT policy_hash FROM projects WHERE id=?", (project_id,)).fetchone()
        if project is None:
            raise Conflict("unknown project")
        previous = cursor.execute("SELECT MAX(revision) AS latest FROM phases WHERE project_id=?",
                                  (project_id,)).fetchone()["latest"]
        if revision is None:
            revision = (previous or 0) + 1
        if previous is not None and revision <= previous:
            raise Conflict("phase revision is stale")
        replaced = [row["id"] for row in cursor.execute(
            "SELECT id FROM phases WHERE project_id=? AND goal_id IS ? AND state IN ('AWAITING_APPROVAL','APPROVED')",
            (project_id, goal_id))]
        for old in replaced:
            cursor.execute("UPDATE phases SET state='SUPERSEDED',version=version+1 WHERE id=?", (old,))
            cursor.execute("UPDATE tasks SET state='BLOCKED',reason='phase superseded' WHERE state='QUEUED' AND phase_id=?",
                           (old,))
            cursor.execute("UPDATE approvals SET state='SUPERSEDED' WHERE state='REQUESTED' AND phase_id=?", (old,))
        cursor.execute("INSERT INTO phases(id,project_id,revision,hash,manifest,policy_hash,state,goal_id) VALUES(?,?,?,?,?,?,?,?)",
                       (ident, project_id, revision, fingerprint(manifest), encode(manifest), project["policy_hash"],
                        "AWAITING_APPROVAL", goal_id))
        self.event(cursor, "phase", ident, "proposed", {"hash": fingerprint(manifest), "goal_id": goal_id})
        return ident

    def request_approval(self, phase_id, principal, *, ttl=3600):
        with self.tx() as cursor:
            return self._request(cursor, phase_id, principal, ttl)

    def _request(self, cursor, phase_id, principal, ttl):
        if not isinstance(principal, str) or not principal.strip() or type(ttl) is not int or not 1 <= ttl <= 86400:
            raise ValueError("invalid approval request")
        nonce = secrets.token_hex(16)
        phase = cursor.execute("SELECT * FROM phases WHERE id=?", (phase_id,)).fetchone()
        if phase is None or phase["state"] != "AWAITING_APPROVAL":
            raise Conflict("phase not awaiting approval")
        cursor.execute("INSERT INTO approvals VALUES(?,?,?,?,?,?,?,?,?)",
                       (nonce, phase_id, principal, phase["hash"], phase["policy_hash"], phase["version"], self.clock()+ttl, "REQUESTED", None))
        self.event(cursor, "approval", nonce, "requested", {"phase_id": phase_id})
        return nonce

    def approve(self, phase_id, principal, *, ttl=3600):
        """Request an approval and grant it in one transaction. A process that dies halfway leaves nothing behind:
        two steps would leave a request that nobody decided, and a second one made when it starts again."""
        with self.tx() as cursor:
            return self._decide(cursor, self._request(cursor, phase_id, principal, ttl), principal, grant=True)

    def decide(self, nonce, principal, *, grant):
        """Idempotent decision on the exact manifest hash, phase version and policy hash."""
        with self.tx() as cursor:
            return self._decide(cursor, nonce, principal, grant)

    def _decide(self, cursor, nonce, principal, grant):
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
                       ("APPROVED" if grant else "REJECTED", self.clock() + APPROVAL_LIFETIME if grant else None, phase["id"]))
        if grant:
            for task in json.loads(phase["manifest"])["tasks"]:
                cursor.execute("INSERT INTO tasks(id,phase_id,local_id,kind,dependencies,acceptance,state) VALUES(?,?,?,?,?,?,?)",
                               (secrets.token_hex(16), phase["id"], task["id"], task["kind"],
                                encode(task["depends_on"]), task["acceptance"], "QUEUED"))
        self.event(cursor, "approval", nonce, "granted" if grant else "rejected", {})
        return intended

    # ---- goals --------------------------------------------------------------------------

    def add_goal(self, project_id, text):
        if not isinstance(text, str) or not text.strip() or len(text) > 4000:
            raise ValueError("goal text is required")
        ident = secrets.token_hex(16)
        with self.tx() as cursor:
            if cursor.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone() is None:
                raise Conflict("unknown project")
            cursor.execute("INSERT INTO goals(id,project_id,text,state,created) VALUES(?,?,?,?,?)",
                           (ident, project_id, text.strip(), "QUEUED", self.clock()))
            self.event(cursor, "goal", ident, "added", {})
        return ident

    def live_goals(self):
        """The goals the controller moves on, each with its phase's state and manifest and its project's policy.

        A project takes up one goal at a time. Every goal it has in hand is listed: one that waits for its plan's
        approval, and every running one, so each is seen to finish (more than one runs only when the owner took a
        blocked goal up again while another ran). Only when it has none in hand is a queued goal listed, the one
        to plan next: a goal that has merged work and is to be planned again comes first, then the oldest. A
        queued goal that needs a goal that is not done yet waits (see `add_need`). A blocked goal holds up only
        the goals that need it.
        """
        rows = self.db.execute("""SELECT g.*, pr.policy, pr.repository, ph.state AS phase_state, ph.manifest AS phase_manifest
            FROM goals g JOIN projects pr ON pr.id=g.project_id LEFT JOIN phases ph ON ph.id=g.phase_id
            WHERE g.state IN ('QUEUED','PLANNED','NEEDS_OWNER','RUNNING')
              AND NOT (g.state='QUEUED' AND EXISTS (SELECT 1 FROM goal_needs n JOIN goals d ON d.id=n.needs
                       WHERE n.goal_id=g.id AND n.removed=0 AND d.state!='DONE'))
            ORDER BY g.state='QUEUED', g.phase_id IS NULL, g.created, g.rowid""").fetchall()
        found, busy = [], set()
        for row in rows:
            if row["state"] == "QUEUED" and row["project_id"] in busy:
                continue
            busy.add(row["project_id"])
            found.append({**dict(row), "policy": json.loads(row["policy"])})
        return found

    def plan_goal(self, goal_id, manifest):
        """Record a planner's manifest as a phase awaiting approval, linked to the goal, in one transaction. It
        replaces the goal's earlier plan, when the goal is planned again."""
        validate_manifest(manifest)
        with self.tx() as cursor:
            goal = cursor.execute("SELECT * FROM goals WHERE id=?", (goal_id,)).fetchone()
            if goal is None or goal["state"] != "QUEUED":
                raise Conflict("goal is not waiting for a plan")
            phase_id = self._phase(cursor, goal["project_id"], None, manifest, goal_id)
            cursor.execute("UPDATE goals SET state='PLANNED',phase_id=? WHERE id=?", (phase_id, goal_id))
            self.event(cursor, "goal", goal_id, "planned", {"phase_id": phase_id})
            return phase_id

    def set_goal(self, goal_id, state, reason=None):
        with self.tx() as cursor:
            cursor.execute("UPDATE goals SET state=?,reason=? WHERE id=?", (state, reason, goal_id))
            if cursor.rowcount != 1:
                raise Conflict("unknown goal")
            self.event(cursor, "goal", goal_id, "state", {"state": state, "reason": reason})

    def goal_progress(self, goal_id):
        """(finished, reason): finished is 'DONE', 'BLOCKED' or None while work can still happen."""
        goal = self.db.execute("SELECT phase_id FROM goals WHERE id=?", (goal_id,)).fetchone()
        tasks = self.db.execute("SELECT local_id,state,dependencies,reason FROM tasks WHERE phase_id=?",
                                (goal["phase_id"],)).fetchall()
        state = {task["local_id"]: task["state"] for task in tasks}
        if tasks and all(value == "COMPLETED" for value in state.values()):
            return "DONE", None
        for task in tasks:
            if task["state"] in ("ACTIVE", "STOPPING"):
                return None, None
            if task["state"] == "QUEUED" and all(state[dep] in ("COMPLETED", "QUEUED", "ACTIVE")
                                                 for dep in self._closure(tasks, task["local_id"])):
                return None, None
        stuck = next((task for task in tasks if task["state"] in ("BLOCKED", "CANCELLED")), None)
        return "BLOCKED", "task %s: %s" % (stuck["local_id"], stuck["reason"] or stuck["state"].lower()) if stuck else "no runnable task"

    def replannable(self, goal_id):
        """Why the goal's plan is stuck, when planning what is left of it again may get past that; else None.

        It may when every task that stopped was blocked for something a new plan can change (see REPLANNABLE).
        """
        tasks = self.db.execute("""SELECT t.local_id, t.state, t.reason FROM tasks t JOIN goals g ON g.phase_id=t.phase_id
            WHERE g.id=? AND t.state IN ('BLOCKED','CANCELLED') ORDER BY t.rowid""", (goal_id,)).fetchall()
        if not tasks or any(task["state"] != "BLOCKED" or not (task["reason"] or "").startswith(REPLANNABLE)
                            for task in tasks):
            return None
        return "; ".join("task %s: %s" % (task["local_id"], task["reason"]) for task in tasks)

    def replan_goal(self, goal_id, why, limit):
        """Queue a goal whose plan is stuck to be planned again, from what is left of it. Loopn does this by itself up
        to `limit` times for one goal; False once it has, and nothing is changed then. A goal is running when it
        gets stuck; it is blocked already when it got stuck under an older Loopn, or before the owner raised the
        limit."""
        with self.tx() as cursor:
            goal = cursor.execute("SELECT state, replans FROM goals WHERE id=?", (goal_id,)).fetchone()
            if goal is None or goal["state"] not in ("RUNNING", "BLOCKED"):
                raise Conflict("only a running or blocked goal is planned again by Loopn")
            if goal["replans"] >= limit:
                return False
            reason = "planning what is left again (%d of %d), because %s" % (goal["replans"] + 1, limit, why)
            cursor.execute("UPDATE goals SET state='QUEUED',reason=?,replans=replans+1 WHERE id=?", (reason, goal_id))
            self.event(cursor, "goal", goal_id, "state", {"state": "QUEUED", "reason": reason})
            self.event(cursor, "goal", goal_id, "replanning", {"why": why, "replans": goal["replans"] + 1})
            return True

    def blocked_goals(self):
        """The blocked goals, with their project's policy: Loopn looks at each for one it can plan again."""
        rows = self.db.execute("""SELECT g.*, pr.policy FROM goals g JOIN projects pr ON pr.id=g.project_id
            WHERE g.state='BLOCKED' ORDER BY g.created, g.rowid""").fetchall()
        return [{**dict(row), "policy": json.loads(row["policy"])} for row in rows]

    # ---- goals that build on each other ---------------------------------------------------

    def unfinished_goals(self, goal_id):
        """The other goals of the goal's project that are not done, oldest first, as [{"id", "text", "state"}]:
        the planner is asked whether the goal builds on one of them."""
        return [dict(row) for row in self.db.execute("""SELECT o.id, o.text, o.state FROM goals g JOIN goals o
            ON o.project_id=g.project_id AND o.id!=g.id WHERE g.id=? AND o.state!='DONE' ORDER BY o.created, o.rowid""",
            (goal_id,))]

    def needs(self, goal_id):
        """The goals this goal waits for, as [{"id", "text", "state", "why", "source"}], oldest first."""
        return [dict(row) for row in self.db.execute("""SELECT d.id, d.text, d.state, n.why, n.source FROM goal_needs n
            JOIN goals d ON d.id=n.needs WHERE n.goal_id=? AND n.removed=0 ORDER BY d.created, d.rowid""", (goal_id,))]

    def add_need(self, goal_id, needed, by, why, *, source="owner"):
        """Record that a goal builds on another: it is not planned while that one is not done. `source` is
        "planner" when the planner said so, and then a need the owner took away is not put back. A need that would
        make two goals wait for each other is refused. True when it was recorded."""
        if not isinstance(why, str) or not why.strip():
            raise ValueError("say why the goal needs the other")
        with self.tx() as cursor:
            both = cursor.execute("SELECT id, project_id FROM goals WHERE id IN (?,?)", (goal_id, needed)).fetchall()
            if goal_id == needed:
                raise Conflict("a goal cannot wait for itself")
            if len(both) != 2:
                raise Conflict("unknown goal")
            if both[0]["project_id"] != both[1]["project_id"]:
                raise Conflict("the goals belong to different projects")
            row = cursor.execute("SELECT removed FROM goal_needs WHERE goal_id=? AND needs=?", (goal_id, needed)).fetchone()
            if row is not None and (source == "planner" or not row["removed"]):
                return False
            if goal_id in self._needed_by(cursor, needed):
                if source == "planner":
                    return False
                raise Conflict("the other goal waits for this one already, so they would wait for each other")
            cursor.execute("INSERT OR REPLACE INTO goal_needs(goal_id,needs,source,why,removed,at) VALUES(?,?,?,?,0,?)",
                           (goal_id, needed, source, " ".join(why.split())[:500], self.clock()))
            self.event(cursor, "goal", goal_id, "needs", {"goal": needed, "by": by, "source": source})
            return True

    def remove_need(self, goal_id, needed, by):
        """The goal no longer waits for the other. True when it did."""
        with self.tx() as cursor:
            changed = cursor.execute("UPDATE goal_needs SET removed=1 WHERE goal_id=? AND needs=? AND removed=0",
                                     (goal_id, needed)).rowcount
            if changed:
                self.event(cursor, "goal", goal_id, "needs_removed", {"goal": needed, "by": by})
            return bool(changed)

    @staticmethod
    def _needed_by(cursor, goal_id):
        """Every goal `goal_id` waits for, directly or through others."""
        found, todo = set(), [goal_id]
        while todo:
            for row in cursor.execute("SELECT needs FROM goal_needs WHERE goal_id=? AND removed=0", (todo.pop(),)):
                if row["needs"] not in found:
                    found.add(row["needs"])
                    todo.append(row["needs"])
        return found

    def wait_for(self, goal_id, why):
        """A queued goal found to need a goal that is not done: it is not planned now, and says why."""
        with self.tx() as cursor:
            cursor.execute("UPDATE goals SET reason=? WHERE id=? AND state='QUEUED'", (why, goal_id))
            self.event(cursor, "goal", goal_id, "waiting", {"why": why})

    def goal_history(self, goal_id):
        """What became of the tasks of a goal that is planned again: every merged task of its earlier plans, and
        every task of its latest plan, as [{"id", "acceptance", "state", "reason"}] in the order they were planned."""
        rows = self.db.execute("""SELECT t.local_id, t.acceptance, t.state, t.reason, t.phase_id=g.phase_id AS latest
            FROM goals g JOIN phases p ON p.goal_id=g.id OR p.id=g.phase_id JOIN tasks t ON t.phase_id=p.id
            WHERE g.id=? ORDER BY p.revision, t.rowid""", (goal_id,)).fetchall()
        return [{"id": row["local_id"], "acceptance": row["acceptance"], "state": row["state"], "reason": row["reason"]}
                for row in rows if row["latest"] or row["state"] == "COMPLETED"]

    @staticmethod
    def _closure(tasks, local_id):
        deps, graph, todo = set(), {t["local_id"]: json.loads(t["dependencies"]) for t in tasks}, [local_id]
        while todo:
            for dep in graph[todo.pop()]:
                if dep not in deps:
                    deps.add(dep)
                    todo.append(dep)
        return deps

    def attempts_left(self, attempt_id):
        row = self.db.execute("""SELECT t.attempts_used, t.extra, p.manifest FROM attempts a JOIN tasks t ON t.id=a.task_id
            JOIN phases p ON p.id=t.phase_id WHERE a.id=?""", (attempt_id,)).fetchone()
        return json.loads(row["manifest"])["limits"]["max_attempts"] + row["extra"] - row["attempts_used"]

    def last_failure(self, task_id):
        """What the previous attempt of this task got wrong, for the next attempt. None on a first attempt."""
        row = self.db.execute("""SELECT a.n, a.adapter, a.detail, a.base_sha, a.tree_sha FROM attempts a
            WHERE a.task_id=? AND a.state='FAILED' ORDER BY a.rowid DESC LIMIT 1""", (task_id,)).fetchone()
        if row is None:
            return None
        verdict = self.db.execute("SELECT output FROM verdicts WHERE base_sha=? AND tree_sha=? AND passed=0",
                                  (row["base_sha"], row["tree_sha"])).fetchone()
        return {"attempt": row["n"], "adapter": row["adapter"], "reason": row["detail"],
                "test_output": verdict["output"] if verdict else "",
                "base_sha": row["base_sha"], "tree_sha": row["tree_sha"]}

    # ---- attempts: claim, lease, fence, stage ----------------------------------------

    def _next_fence(self, cursor):
        cursor.execute("UPDATE settings SET v=CAST(v AS INTEGER)+1 WHERE k='fence'")
        return int(cursor.execute("SELECT v FROM settings WHERE k='fence'").fetchone()[0])

    def _authorized(self, cursor, task_id):
        return self._not_authorized(cursor, task_id) is None

    def _not_authorized(self, cursor, task_id):
        """Why the task's plan does not let it run, in words; None when it does."""
        row = cursor.execute("""SELECT p.state, p.policy_hash, p.authorized_until, pr.policy_hash AS current
            FROM tasks t JOIN phases p ON t.phase_id=p.id JOIN projects pr ON p.project_id=pr.id
            WHERE t.id=?""", (task_id,)).fetchone()
        if row is None:
            return "it is not a known task"
        if row["state"] != "APPROVED":
            return "its plan is %s, not approved" % row["state"].lower().replace("_", " ")
        if row["policy_hash"] != row["current"]:
            return "the project's policy changed after its plan was approved"
        if row["authorized_until"] is None or self.clock() >= row["authorized_until"]:
            return "the approval of its plan has run out"
        return None

    def _approval_gone(self, db, phase):
        """Why a plan that was approved once no longer lets its tasks run, in few words: its approval ran out, or the
        project's policy changed after it was given. None when it still does, or was never approved."""
        if phase["authorized_until"] is None or phase["state"] not in ("APPROVED", "PAUSED"):
            return None
        current = db.execute("SELECT policy_hash FROM projects WHERE id=?", (phase["project_id"],)).fetchone()["policy_hash"]
        if phase["state"] == "PAUSED" or phase["policy_hash"] != current:
            return "the project's policy changed"
        if self.clock() >= phase["authorized_until"]:
            return "the approval ran out"
        return None

    def _cannot_approve_again(self, db, phase):
        """Why the plan cannot be approved again, in words; None when it can: it was approved once, its approval is
        gone, no newer plan has taken its place, and a task of it is still to be run."""
        if phase is None:
            return "unknown phase"
        if phase["authorized_until"] is None:
            return "this plan was not approved before, so it is approved, not approved again"
        newer = db.execute("SELECT MAX(revision) FROM phases WHERE project_id=? AND goal_id IS ?",
                           (phase["project_id"], phase["goal_id"])).fetchone()[0]
        if phase["state"] == "SUPERSEDED" or newer != phase["revision"]:
            return "a newer plan has taken its place"
        if phase["state"] not in ("APPROVED", "PAUSED"):
            return "this plan is %s, not approved" % phase["state"].lower().replace("_", " ")
        if self._approval_gone(db, phase) is None:
            return "the approval of this plan is still in force"
        if db.execute("SELECT 1 FROM tasks WHERE phase_id=? AND state IN ('QUEUED','BLOCKED','ACTIVE','STOPPING')",
                      (phase["id"],)).fetchone() is None:
            return "no task of this plan is left to run"
        return None

    def lost_approvals(self):
        """The plans whose approval is gone and that can be approved again, as [{id, hash, why}]: the owner is told
        which, and with what, in `loopn status`."""
        found = []
        for phase in self.db.execute("""SELECT * FROM phases WHERE authorized_until IS NOT NULL
                AND state IN ('APPROVED','PAUSED') ORDER BY revision""").fetchall():
            why = self._approval_gone(self.db, phase)
            if why and self._cannot_approve_again(self.db, phase) is None:
                found.append({"id": phase["id"], "hash": phase["hash"], "why": why})
        return found

    def reapprove(self, phase_id, principal):
        """Approve a plan again after its approval was lost: it ran out, or the project's policy changed after it was
        given. The same manifest, the same hash, is approved under the project's current policy, and that is recorded
        as an approval of its own, granted at once in one transaction. The tasks that were blocked only because the
        policy changed are queued again; any other blocked task is left for `retry`.

        Returns what was done, for the caller to say: the plan, its hash, how long the approval lasts, which tasks were
        queued again, which are still blocked and why, and the goal text if the plan's goal goes on.
        """
        if not isinstance(principal, str) or not principal.strip():
            raise ValueError("invalid approval request")
        with self.tx() as cursor:
            phase = cursor.execute("SELECT * FROM phases WHERE id=?", (phase_id,)).fetchone()
            why_not = self._cannot_approve_again(cursor, phase)
            if why_not:
                raise Conflict(why_not)
            current = cursor.execute("SELECT policy_hash FROM projects WHERE id=?", (phase["project_id"],)).fetchone()["policy_hash"]
            nonce, now = secrets.token_hex(16), self.clock()
            until = now + APPROVAL_LIFETIME
            cursor.execute("INSERT INTO approvals VALUES(?,?,?,?,?,?,?,?,?)",
                           (nonce, phase_id, principal, phase["hash"], current, phase["version"], now, "GRANTED", now))
            cursor.execute("UPDATE phases SET state='APPROVED',policy_hash=?,version=version+1,authorized_until=? WHERE id=?",
                           (current, until, phase_id))
            queued = [row["local_id"] for row in cursor.execute(
                "SELECT local_id FROM tasks WHERE phase_id=? AND state='BLOCKED' AND reason=? ORDER BY rowid",
                (phase_id, POLICY_CHANGED))]
            cursor.execute("UPDATE tasks SET state='QUEUED',reason=NULL WHERE phase_id=? AND state='BLOCKED' AND reason=?",
                           (phase_id, POLICY_CHANGED))
            blocked = [(row["local_id"], row["reason"]) for row in cursor.execute(
                "SELECT local_id, reason FROM tasks WHERE phase_id=? AND state='BLOCKED' ORDER BY rowid", (phase_id,))]
            goal = cursor.execute("SELECT id, state, text FROM goals WHERE phase_id=?", (phase_id,)).fetchone()
            goes_on = goal is not None and goal["state"] == "BLOCKED" and not blocked
            if goes_on:
                cursor.execute("UPDATE goals SET state='RUNNING',reason=NULL WHERE id=?", (goal["id"],))
                self.event(cursor, "goal", goal["id"], "state", {"state": "RUNNING", "reason": None})
            self.event(cursor, "approval", nonce, "granted", {"phase_id": phase_id, "again": True})
            self.event(cursor, "phase", phase_id, "approved_again", {"policy_hash": current})
            return {"phase": phase_id, "hash": phase["hash"], "until": until, "queued": queued, "blocked": blocked,
                    "goal": goal["text"] if goes_on else None}

    def _repair(self, cursor, task_id):
        """True when the task's last attempt did not fit the branch it was meant for (see CONFLICT)."""
        row = cursor.execute("SELECT detail FROM attempts WHERE task_id=? AND state='FAILED' ORDER BY rowid DESC LIMIT 1",
                             (task_id,)).fetchone()
        return bool(row and (row["detail"] or "").startswith(CONFLICT))

    def claim(self, owner, *, ttl=120, limit=1, skip=()):
        """Take over an expired attempt, or start one for the next runnable task.

        Up to `limit` attempts of one project run at once. A task whose last attempt did not fit the branch
        (see CONFLICT) is a repair and runs alone: it starts when the project has nothing running, and until
        then the project starts nothing else. `skip` holds the attempts the caller is already working on;
        their leases may run out while an agent works, but the caller still has them.

        Returns the attempt as a dict, or None when nothing is runnable. A takeover issues a new fence, so
        the previous holder's writes are refused.
        """
        now = self.clock()
        with self.tx() as cursor:
            for row in cursor.execute("SELECT * FROM attempts WHERE state='RUNNING' AND lease_until<=? ORDER BY started",
                                      (now,)).fetchall():
                if row["id"] in skip:
                    continue
                if not self._authorized(cursor, row["task_id"]):
                    self._end(cursor, row, "FAILED", "BLOCKED", "authorization lost")
                    continue
                fence = self._next_fence(cursor)
                cursor.execute("UPDATE attempts SET fence=?,owner=?,lease_until=? WHERE id=?",
                               (fence, owner, now + ttl, row["id"]))
                self.event(cursor, "attempt", row["id"], "resumed", {"fence": fence, "stage": row["stage"]})
                return dict(cursor.execute("SELECT * FROM attempts WHERE id=?", (row["id"],)).fetchone())
            running = {row["project_id"]: (row["n"], row["alone"]) for row in cursor.execute(
                "SELECT project_id, COUNT(*) AS n, MAX(exclusive) AS alone FROM attempts WHERE state='RUNNING' GROUP BY project_id")}
            runnable = []
            for task in cursor.execute("""SELECT t.*, p.project_id FROM tasks t JOIN phases p ON t.phase_id=p.id
                    WHERE t.state='QUEUED' AND t.kind='code' ORDER BY t.rowid""").fetchall():
                if not self._authorized(cursor, task["id"]):
                    continue
                done = all((cursor.execute("SELECT state FROM tasks WHERE phase_id=? AND local_id=?",
                                           (task["phase_id"], dep)).fetchone() or {"state": None})["state"] == "COMPLETED"
                           for dep in json.loads(task["dependencies"]))
                if done:
                    runnable.append((task, self._repair(cursor, task["id"])))
            repairing = {task["project_id"] for task, repair in runnable if repair}
            for task, repair in runnable:
                count, alone = running.get(task["project_id"], (0, 0))
                if alone or count >= limit:
                    continue                   # something is running alone here, or the project is as busy as allowed
                if repair and count:
                    continue                   # waits until the project is quiet
                if not repair and task["project_id"] in repairing:
                    continue                   # starts nothing new, so that the repair can start
                attempt_id, fence = secrets.token_hex(16), self._next_fence(cursor)
                cursor.execute("""INSERT INTO attempts(id,task_id,project_id,n,state,stage,fence,owner,lease_until,started,exclusive)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                               (attempt_id, task["id"], task["project_id"], task["attempts_used"] + 1,
                                "RUNNING", "CLAIMED", fence, owner, now + ttl, now, int(repair)))
                cursor.execute("UPDATE tasks SET state='ACTIVE',attempts_used=attempts_used+1,reason=NULL WHERE id=?",
                               (task["id"],))
                self.event(cursor, "attempt", attempt_id, "claimed", {"fence": fence, "alone": repair})
                return dict(cursor.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone())
        return None

    def integrate(self, attempt_id, fence):
        """Take the project's turn to merge. True once the attempt has it; False while another attempt does.

        Work is done side by side, but what gets merged is verified against the branch as it is when the
        merge happens, so one attempt at a time goes from there to the merge. The turn is kept until the
        attempt ends.
        """
        with self.tx() as cursor:
            row = self._held(cursor, attempt_id, fence)
            if row["integrating"]:
                return True
            if cursor.execute("SELECT 1 FROM attempts WHERE project_id=? AND state='RUNNING' AND integrating=1",
                              (row["project_id"],)).fetchone():
                return False
            cursor.execute("UPDATE attempts SET integrating=1 WHERE id=?", (attempt_id,))
            self.event(cursor, "attempt", attempt_id, "integrating", {})
            return True

    def _held(self, cursor, attempt_id, fence):
        row = cursor.execute("""SELECT a.*, t.state AS task_state FROM attempts a JOIN tasks t ON t.id=a.task_id
            WHERE a.id=?""", (attempt_id,)).fetchone()
        if row is None or row["state"] != "RUNNING" or row["fence"] != fence:
            raise StaleFence("attempt is no longer held by this caller")
        if row["task_state"] == "STOPPING":
            raise Cancelled("task was cancelled")
        return row

    def advance(self, attempt_id, fence, stage, *, ttl=120, **fields):
        """Record a completed stage and its results in one transaction."""
        if stage not in STAGES or set(fields) - _ATTEMPT_FIELDS:
            raise ValueError("unknown stage or field")
        with self.tx() as cursor:
            self._held(cursor, attempt_id, fence)
            sets = ",".join(k + "=?" for k in ("stage", "lease_until", *fields))
            cursor.execute("UPDATE attempts SET " + sets + " WHERE id=?",
                           (stage, self.clock() + ttl, *fields.values(), attempt_id))
            self.event(cursor, "attempt", attempt_id, "stage", {"stage": stage, **fields})

    def stage_since(self, attempt_id, stage):
        """When the attempt last reached the stage, from the event that recorded it; None if it never did.

        An attempt reaches a stage once, unless the owner takes it up again (`retry`): that is recorded as reaching
        it again, so what is timed from it starts over.
        """
        rows = self.db.execute("SELECT at, detail FROM events WHERE entity='attempt' AND entity_id=? AND action='stage' "
                               "ORDER BY seq DESC", (attempt_id,))
        return next((row["at"] for row in rows if json.loads(row["detail"]).get("stage") == stage), None)

    def heartbeat(self, attempt_id, fence, *, ttl=120):
        with self.tx() as cursor:
            self._held(cursor, attempt_id, fence)
            cursor.execute("UPDATE attempts SET lease_until=? WHERE id=?", (self.clock() + ttl, attempt_id))

    def release(self, attempt_id, fence, *, retry_in=0, detail=None):
        """Give up the lease without ending the attempt (used while waiting on CI, a merge or an agent).

        The attempt becomes claimable again after retry_in seconds. `detail` is what `status` shows meanwhile.
        """
        with self.tx() as cursor:
            self._held(cursor, attempt_id, fence)
            cursor.execute("UPDATE attempts SET lease_until=?, detail=COALESCE(?, detail) WHERE id=?",
                           (self.clock() + retry_in, detail, attempt_id))

    def rate_limited(self, attempt_id, fence, *, retry_in):
        """GitHub refused a request for its rate limit. The attempt can be claimed again after `retry_in` seconds,
        and says when, ahead of what its detail said, which `stop_waiting` brings back."""
        with self.tx() as cursor:
            row = self._held(cursor, attempt_id, fence)
            note = "%s, retrying at %s UTC" % (RATE_LIMIT_NOTE, time.strftime("%H:%M", time.gmtime(self.clock() + retry_in)))
            kept = _without_rate_limit_note(row["detail"])
            cursor.execute("UPDATE attempts SET lease_until=?, detail=? WHERE id=?",
                           (self.clock() + retry_in, note + NOTE_END + kept if kept else note, attempt_id))

    def stop_waiting(self, attempt_id, fence):
        """The attempt runs again: the note of the rate limit comes off the front of its detail."""
        with self.tx() as cursor:
            row = self._held(cursor, attempt_id, fence)
            if (row["detail"] or "").startswith(RATE_LIMIT_NOTE):
                cursor.execute("UPDATE attempts SET detail=? WHERE id=?",
                               (_without_rate_limit_note(row["detail"]), attempt_id))

    def _end(self, cursor, attempt, state, task_state, reason, merge_sha=None):
        cursor.execute("UPDATE attempts SET state=?,ended=?,detail=?,merge_sha=? WHERE id=?",
                       (state, self.clock(), reason, merge_sha, attempt["id"]))
        cursor.execute("UPDATE tasks SET state=?,reason=? WHERE id=?", (task_state, reason, attempt["task_id"]))
        self.event(cursor, "attempt", attempt["id"], "ended",
                   {"state": state, "task_state": task_state, "reason": reason})

    def complete(self, attempt_id, fence, merge_sha):
        with self.tx() as cursor:
            row = self._held(cursor, attempt_id, fence)
            self._end(cursor, row, "DONE", "COMPLETED", None, merge_sha)

    def fail(self, attempt_id, fence, reason, *, consume=True, retry=True):
        """End the attempt. The task is queued again while approved attempts remain.

        consume=False gives the attempt back (adapter quota or login failure).
        retry=False blocks the task regardless of remaining attempts.
        """
        with self.tx() as cursor:
            try:
                row = self._held(cursor, attempt_id, fence)
            except Cancelled:
                row = cursor.execute("SELECT * FROM attempts WHERE id=?", (attempt_id,)).fetchone()
                self._end(cursor, row, "CANCELLED", "CANCELLED", "cancelled by owner")
                return "CANCELLED"
            if not consume:
                cursor.execute("UPDATE tasks SET attempts_used=attempts_used-1 WHERE id=?", (row["task_id"],))
            task = cursor.execute("""SELECT t.attempts_used, t.extra, p.manifest FROM tasks t JOIN phases p ON p.id=t.phase_id
                WHERE t.id=?""", (row["task_id"],)).fetchone()
            limit = json.loads(task["manifest"])["limits"]["max_attempts"] + task["extra"]
            again = retry and task["attempts_used"] < limit and self._authorized(cursor, row["task_id"])
            task_state = "QUEUED" if again else "BLOCKED"
            self._end(cursor, row, "FAILED", task_state, reason)
            return task_state

    def cancel(self, task_id):
        with self.tx() as cursor:
            row = cursor.execute("SELECT state FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                raise Conflict("unknown task")
            state = row["state"]
            if state in ("CANCELLED", "COMPLETED", "STOPPING"):
                return state
            new_state = "STOPPING" if state == "ACTIVE" else "CANCELLED"
            cursor.execute("UPDATE tasks SET state=? WHERE id=?", (new_state, task_id))
            if new_state == "STOPPING":
                cursor.execute("UPDATE attempts SET lease_until=0 WHERE task_id=? AND state='RUNNING'", (task_id,))
            self.event(cursor, "task", task_id, "cancel_requested", {"state": new_state})
            return new_state

    def retry_goal(self, goal_id, by):
        """The owner has a blocked goal planned again. A goal whose plan ran is planned from what is left of it: the
        planner is told what was merged and what could not be done, and the new plan replaces the old. One whose
        plan never ran (the planner failed, or the owner rejected the plan) is planned afresh.

        The goal keeps its place in the queue, and waits while another goal is in hand. Loopn may plan it again by
        itself as many times as the policy allows, counted from here.
        """
        with self.tx() as cursor:
            goal = cursor.execute("SELECT * FROM goals WHERE id=?", (goal_id,)).fetchone()
            if goal is None:
                raise Conflict("unknown goal")
            if goal["state"] != "BLOCKED":
                raise Conflict("the goal is %s, not blocked" % goal["state"].lower().replace("_", " "))
            ran = goal["phase_id"] is not None and cursor.execute(
                "SELECT 1 FROM tasks WHERE phase_id=?", (goal["phase_id"],)).fetchone() is not None
            busy = cursor.execute("SELECT 1 FROM tasks WHERE phase_id=? AND state IN ('ACTIVE','STOPPING')",
                                  (goal["phase_id"],)).fetchone()
            if busy is not None:
                raise Conflict("a task of the goal is still being worked on or stopped; try again when it has ended")
            cursor.execute("UPDATE goals SET state='QUEUED',reason=NULL,replans=0,phase_id=? WHERE id=?",
                           (goal["phase_id"] if ran else None, goal_id))
            self.event(cursor, "goal", goal_id, "retried", {"by": by, "was": goal["reason"], "what_is_left": ran})
            return goal["text"]

    def retry(self, task_id, *, new_attempt=False, new_tests=False):
        """The owner takes up a blocked task again. Returns what was done, for the caller to say.

        `new_tests` forgets the task's acceptance tests, for when the owner judges them wrong rather than the
        work: a new attempt is queued and a tester writes them again before it starts.

        An attempt whose pull request is still there is carried on from where it stopped (`how` is "resumed"): it
        was waiting for something outside Loopn, such as a CI result, a review GitHub requires, or a check run again
        on GitHub. That is so when it stopped in PUBLISHED or CI_GREEN, Loopn did not close the pull request, and the
        reason was not that someone else closed it or pushed to its branch. Anything else, or `new_attempt`, queues
        a new attempt (`how` is "queued"), and `left_open` is the number of the pull request that stays open beside
        it, if one does. When the attempts the plan allows are used up, that is one more than the plan allowed.
        Nothing goes on if the plan is no longer approved.
        """
        with self.tx() as cursor:
            task = cursor.execute("""SELECT t.*, p.manifest FROM tasks t JOIN phases p ON p.id=t.phase_id
                WHERE t.id=?""", (task_id,)).fetchone()
            if task is None:
                raise Conflict("unknown task")
            if task["state"] != "BLOCKED":
                raise Conflict("task %s is %s, not blocked" % (task["local_id"], task["state"].lower()))
            why_not = self._not_authorized(cursor, task_id)
            if why_not:
                phase = cursor.execute("SELECT * FROM phases WHERE id=?", (task["phase_id"],)).fetchone()
                message = "task %s cannot go on: %s" % (task["local_id"], why_not)
                if phase["state"] == "SUPERSEDED":
                    goal = cursor.execute("SELECT id, state FROM goals WHERE id=?", (phase["goal_id"],)).fetchone()
                    if goal is None:
                        message += "; a later plan replaced it, so propose the work again in a new plan"
                    elif goal["state"] == "BLOCKED":
                        message += ("; a later plan of its goal replaced it, so plan what is left of the goal again: "
                                    "`loopn goal retry %s`, or Plan again on the dashboard" % goal["id"][:8])
                    else:
                        message += "; its goal was planned again, and the new plan carries on with what was left"
                if self._approval_gone(cursor, phase) and self._cannot_approve_again(cursor, phase) is None:
                    raise ApprovalLost(message, phase["id"], phase["hash"])
                raise Conflict(message)
            last = cursor.execute("SELECT * FROM attempts WHERE task_id=? ORDER BY rowid DESC LIMIT 1", (task_id,)).fetchone()
            open_pr = None            # the attempt whose pull request is still there, if there is one
            if (last is not None and last["state"] == "FAILED" and last["pr_number"] is not None
                    and last["stage"] in ("PUBLISHED", "CI_GREEN")
                    and not (last["detail"] or "").startswith(PR_CLOSED)
                    and cursor.execute("SELECT 1 FROM operations WHERE idem_key=?", (last["id"] + ":close",)).fetchone() is None):
                open_pr = last
            if new_tests:
                cursor.execute("DELETE FROM hidden WHERE task_id=?", (task_id,))
                self.event(cursor, "task", task_id, "hidden_tests_dropped", {"by": "owner"})
            if (open_pr is not None and not new_attempt and not new_tests
                    and not (open_pr["detail"] or "").startswith(PR_MOVED)):
                done = self._resume(cursor, task, open_pr)
            else:
                done = self._queue(cursor, task, open_pr)
            goal = cursor.execute("SELECT id, state, text FROM goals WHERE phase_id=?", (task["phase_id"],)).fetchone()
            if goal is not None and goal["state"] == "BLOCKED":
                cursor.execute("UPDATE goals SET state='RUNNING',reason=NULL WHERE id=?", (goal["id"],))
                self.event(cursor, "goal", goal["id"], "state", {"state": "RUNNING", "reason": None})
            done["goal"] = goal["text"] if goal is not None else None
            return done

    def _resume(self, cursor, task, attempt):
        """Make the attempt run again from the stage it stopped in. The controller takes it up on its next pass."""
        if attempt["integrating"] and cursor.execute(
                "SELECT 1 FROM attempts WHERE project_id=? AND state='RUNNING' AND integrating=1",
                (attempt["project_id"],)).fetchone():
            raise Conflict("another task of this project is in its turn to merge; try again when it has finished")
        was = " ".join((attempt["detail"] or "no reason was recorded").split())[:300]
        cursor.execute("UPDATE attempts SET state='RUNNING',ended=NULL,fence=?,lease_until=0,detail=? WHERE id=?",
                       (self._next_fence(cursor), "resumed by the owner; it had stopped: " + was, attempt["id"]))
        cursor.execute("UPDATE tasks SET state='ACTIVE',reason=NULL,attempts_used=MAX(attempts_used,?) WHERE id=?",
                       (attempt["n"], task["id"]))
        self.event(cursor, "attempt", attempt["id"], "stage", {"stage": attempt["stage"], "resumed": True})
        self.event(cursor, "task", task["id"], "retried", {"how": "resumed", "attempt": attempt["id"], "was": was})
        limit = json.loads(task["manifest"])["limits"]["max_attempts"] + task["extra"]
        return {"how": "resumed", "n": attempt["n"], "of": limit, "stage": attempt["stage"], "pr": attempt["pr_number"]}

    def _queue(self, cursor, task, left_open):
        """Queue a new attempt. A branch that was pushed keeps its attempt number, so the next one is numbered after it."""
        allowed = json.loads(task["manifest"])["limits"]["max_attempts"]
        pushed = cursor.execute("SELECT MAX(n) FROM attempts WHERE task_id=? AND branch IS NOT NULL",
                                (task["id"],)).fetchone()[0] or 0
        used = max(task["attempts_used"], pushed)
        extra = max(task["extra"], used + 1 - allowed)
        cursor.execute("UPDATE tasks SET state='QUEUED',reason=NULL,attempts_used=?,extra=? WHERE id=?",
                       (used, extra, task["id"]))
        self.event(cursor, "task", task["id"], "retried", {"how": "queued", "attempt": used + 1, "extra": extra})
        return {"how": "queued", "n": used + 1, "of": allowed + extra, "stage": None, "pr": None,
                "left_open": left_open["pr_number"] if left_open is not None else None}

    def context(self, attempt_id):
        """Everything a stage needs: attempt, task, manifest scope and limits, project policy."""
        row = self.db.execute("""SELECT a.*, t.local_id, t.acceptance, t.kind, t.extra, p.manifest,
                   pr.repository, pr.policy, pr.policy_hash, pr.name AS project_name
            FROM attempts a JOIN tasks t ON t.id=a.task_id JOIN phases p ON p.id=t.phase_id
            JOIN projects pr ON pr.id=a.project_id WHERE a.id=?""", (attempt_id,)).fetchone()
        if row is None:
            raise Conflict("unknown attempt")
        value = dict(row)
        manifest = json.loads(value.pop("manifest"))
        value["scope"] = manifest["scope"]
        value["limits"] = dict(manifest["limits"], max_attempts=manifest["limits"]["max_attempts"] + value.pop("extra"))
        value["policy"] = json.loads(value["policy"])
        return value

    # ---- agents: which can be used right now ------------------------------------------------

    def _agent_down(self, cursor, name, status, until, reason):
        cursor.execute("""INSERT INTO agent_health(name,status,until,reason,since) VALUES(?,?,?,?,?)
            ON CONFLICT(name) DO UPDATE SET status=excluded.status, until=excluded.until,
                reason=excluded.reason, since=excluded.since""",
                       (name, status, until, str(reason)[:300], self.clock()))
        self.event(cursor, "agent", name, "unavailable", {"status": status, "until": until})

    def agent_down(self, name, status, until, reason=""):
        """Remember that an agent cannot be used until `until` (out of quota, or logged out)."""
        with self.tx() as cursor:
            self._agent_down(cursor, name, status, until, reason)

    def agents_down(self):
        """{name: {status, until, reason}} for the agents whose cooldown has not ended."""
        rows = self.db.execute("SELECT * FROM agent_health WHERE until>?", (self.clock(),)).fetchall()
        return {row["name"]: {"status": row["status"], "until": row["until"], "reason": row["reason"]} for row in rows}

    def agents_ready(self, names, by):
        """Forget the cooldowns of `names`: their owner says they can be used again (a quota that has reset, a
        login renewed). Returns the names that were cooling down. The next run that finds otherwise marks them again."""
        with self.tx() as cursor:
            cleared = []
            for name in names:
                row = cursor.execute("SELECT 1 FROM agent_health WHERE name=? AND until>?", (name, self.clock())).fetchone()
                cursor.execute("DELETE FROM agent_health WHERE name=?", (name,))
                if row is not None:
                    cleared.append(name)
                    self.event(cursor, "agent", name, "ready", {"by": by})
            return cleared

    def agent_run(self, agent, job, started, ended, status):
        """Note one run of an agent's CLI (job: plan, implement or test), for the usage the dashboard shows.

        It is a record only: nothing decides anything from it. Subscription plans meter use in windows of
        hours, so the owner can see how much of each window the runs took."""
        with self.tx() as cursor:
            cursor.execute("INSERT INTO agent_runs(agent,job,started,ended,status) VALUES(?,?,?,?,?)",
                           (str(agent), str(job), float(started), float(ended), str(status)[:40]))

    def agent_usage(self, since):
        """{agent: {"runs": n, "seconds": s, "jobs": {job: n}, "limited": n}} for the runs that started after `since`."""
        usage = {}
        for row in self.db.execute("SELECT agent, job, ended-started AS took, status FROM agent_runs WHERE started>?",
                                   (since,)):
            entry = usage.setdefault(row["agent"], {"runs": 0, "seconds": 0.0, "jobs": {}, "limited": 0})
            entry["runs"] += 1
            entry["seconds"] += max(0.0, row["took"] or 0.0)
            entry["jobs"][row["job"]] = entry["jobs"].get(row["job"], 0) + 1
            entry["limited"] += row["status"] in ("quota_exhausted", "auth_expired")
        return usage

    def last_run_end(self, names):
        """When the latest run of any of `names` ended, or None."""
        if not names:
            return None
        row = self.db.execute("SELECT MAX(ended) FROM agent_runs WHERE agent IN (%s)" % ",".join("?" * len(names)),
                              list(names)).fetchone()
        return row[0]

    def put_setting(self, key, value):
        """Keep a small JSON value under `key` (None removes it): notes the controller leaves for the dashboard."""
        with self.tx() as cursor:
            if value is None:
                cursor.execute("DELETE FROM settings WHERE k=?", ("note:" + key,))
            else:
                cursor.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", ("note:" + key, encode(value)))

    def setting(self, key):
        row = self.db.execute("SELECT v FROM settings WHERE k=?", ("note:" + key,)).fetchone()
        try:
            return json.loads(row["v"]) if row else None
        except ValueError:
            return None

    # ---- subscription limits: what each login says about its own windows (limits.py) ------------------

    def set_limits(self, account, reading, *, source):
        """Keep the latest reading of an account's limits. A reading that names no plan keeps the one known, and one
        that shows no window (the CLI could not get them this time) keeps the windows known and when they were read."""
        windows = [dict(window) for window in reading.get("windows") or []][:8]
        with self.tx() as cursor:
            row = cursor.execute("SELECT plan FROM account_limits WHERE account=?", (account,)).fetchone()
            plan = reading.get("plan") or (row["plan"] if row else None)
            if not windows and row is not None:
                cursor.execute("UPDATE account_limits SET plan=? WHERE account=?", (plan, str(account)))
                return
            cursor.execute("INSERT OR REPLACE INTO account_limits(account,plan,windows,source,at) VALUES(?,?,?,?,?)",
                           (str(account), plan, encode(windows), str(source)[:20], self.clock()))

    def limits(self):
        """{account: {"plan", "windows", "source", "at"}} for every account read so far."""
        found = {}
        for row in self.db.execute("SELECT * FROM account_limits"):
            try:
                windows = json.loads(row["windows"])
            except ValueError:
                windows = []
            found[row["account"]] = {"plan": row["plan"], "windows": windows if isinstance(windows, list) else [],
                                     "source": row["source"], "at": row["at"]}
        return found

    def request_limits(self):
        """Ask the controller to read every account's limits now (the dashboard's refresh)."""
        with self.tx() as cursor:
            cursor.execute("INSERT OR REPLACE INTO settings VALUES('limits_requested',?)", (encode(self.clock()),))

    def limits_requested(self):
        row = self.db.execute("SELECT v FROM settings WHERE k='limits_requested'").fetchone()
        try:
            return float(json.loads(row["v"])) if row else None
        except (TypeError, ValueError):
            return None

    # ---- merges the owner approved (supervised projects) ------------------------------------------

    def approve_merge(self, attempt_id, sha, by):
        """The owner looked at this attempt's change and lets it be merged, as long as its head is still `sha`.

        Only an attempt whose pull request passed CI and waits for the owner can be approved."""
        with self.tx() as cursor:
            row = cursor.execute("SELECT state, stage, commit_sha FROM attempts WHERE id=?", (attempt_id,)).fetchone()
            if row is None:
                raise Conflict("unknown attempt")
            if row["state"] != "RUNNING" or row["stage"] != "CI_GREEN":
                raise Conflict("the attempt is not waiting for a merge; it is %s at %s"
                               % (row["state"].lower(), row["stage"].lower()))
            if row["commit_sha"] != sha:
                raise Conflict("the pull request changed since you looked; reload and look again")
            cursor.execute("INSERT OR REPLACE INTO merge_approvals(attempt_id,sha,by,at) VALUES(?,?,?,?)",
                           (attempt_id, sha, by, self.clock()))
            self.event(cursor, "attempt", attempt_id, "merge_approved", {"by": by, "sha": sha})

    def merge_approved(self, attempt_id, sha):
        """Whether the owner approved merging this attempt at commit `sha`."""
        row = self.db.execute("SELECT 1 FROM merge_approvals WHERE attempt_id=? AND sha=?", (attempt_id, sha)).fetchone()
        return row is not None

    # ---- pausing: the controller starts nothing new while paused ------------------------------

    def paused(self):
        """None while running, else {"by": who, "at": when}. Read on every tick, so a pause from another
        process (the dashboard, `loopn pause`) takes effect without a restart."""
        row = self.db.execute("SELECT v FROM settings WHERE k='paused'").fetchone()
        if row is None:
            return None
        try:
            value = json.loads(row["v"])
        except ValueError:
            return {"by": "unknown", "at": None}
        return value if isinstance(value, dict) else {"by": "unknown", "at": None}

    def set_paused(self, paused, by):
        """Pause or resume the controller. Returns whether anything changed.

        While paused the controller plans no goal and starts or takes up no attempt. Work it is partway through
        goes on to the next point where it would wait (an agent's run, a check on GitHub), and then waits there.
        """
        with self.tx() as cursor:
            was = cursor.execute("SELECT 1 FROM settings WHERE k='paused'").fetchone() is not None
            if paused == was:
                return False
            if paused:
                cursor.execute("INSERT INTO settings VALUES ('paused', ?)", (encode({"by": by, "at": self.clock()}),))
            else:
                cursor.execute("DELETE FROM settings WHERE k='paused'")
            self.event(cursor, "controller", "loopn", "paused" if paused else "resumed", {"by": by})
            return True

    def agent_unavailable(self, attempt_id, fence, name, status, until, reason=""):
        """The agent running this attempt is out of quota or logged out.

        In one transaction: remember that, and send the attempt back to be routed again. Nothing the
        agent did is kept, and the attempt is not used up.
        """
        with self.tx() as cursor:
            self._held(cursor, attempt_id, fence)
            self._agent_down(cursor, name, status, until, reason)
            cursor.execute("UPDATE attempts SET stage='CLAIMED', adapter=NULL, detail=?, lease_until=? WHERE id=?",
                           ("%s is %s; choosing another agent" % (name, status), self.clock() + 120, attempt_id))
            self.event(cursor, "attempt", attempt_id, "stage", {"stage": "CLAIMED", "agent_unavailable": name})

    def task_adapters(self, task_id):
        """The agents that already tried this task and failed, oldest first."""
        rows = self.db.execute("""SELECT adapter FROM attempts WHERE task_id=? AND state='FAILED' AND adapter IS NOT NULL
            ORDER BY started, rowid""", (task_id,)).fetchall()
        return [row["adapter"] for row in rows]

    def agent_outcomes(self, window=None):
        """What became of each agent's attempts: {agent: {"judged": n, "merged": m}}.

        An attempt counts once the work itself was judged: it was merged, or it was turned down by verification, by
        CI, by a reviewer, because the agent failed, or because its workspace was unsafe. Attempts that ended for another reason
        (cancelled, pull request changed or closed by someone, an error in loopn) say nothing about the agent and
        are left out. With `window`, only each agent's latest `window` such attempts are counted.
        """
        rows = self.db.execute("""SELECT adapter, state, detail FROM attempts
            WHERE adapter IS NOT NULL AND state IN ('DONE', 'FAILED') ORDER BY ended DESC, rowid DESC""").fetchall()
        outcomes = {}
        for row in rows:
            merged = row["state"] == "DONE"
            if not (merged or (row["detail"] or "").startswith(JUDGED)):
                continue
            record = outcomes.setdefault(row["adapter"], {"judged": 0, "merged": 0})
            if window is None or record["judged"] < window:
                record["judged"] += 1
                record["merged"] += merged
        return outcomes

    # ---- operations: durable record of external effects -----------------------------

    def intent(self, attempt_id, fence, key, kind, request):
        """Record the intent to perform an external effect before performing it.

        Returns the operation as a dict. A repeated key returns the existing
        record, so the caller can see whether the effect was already confirmed.
        """
        value_hash = fingerprint(request)
        with self.tx() as cursor:
            self._held(cursor, attempt_id, fence)
            prev = cursor.execute("SELECT * FROM operations WHERE idem_key=?", (key,)).fetchone()
            if prev:
                if (prev["attempt_id"], prev["kind"], prev["input_hash"]) != (attempt_id, kind, value_hash):
                    raise Conflict("idempotency mismatch: the %s recorded for this attempt was made for other input"
                                   % prev["kind"])
                return dict(prev)
            operation_id = secrets.token_hex(16)
            cursor.execute("INSERT INTO operations VALUES(?,?,?,?,?,?,?)",
                           (operation_id, attempt_id, key, kind, value_hash, "INTENT", None))
            self.event(cursor, "operation", operation_id, "intent", {"kind": kind})
            return dict(cursor.execute("SELECT * FROM operations WHERE id=?", (operation_id,)).fetchone())

    def operation(self, key):
        """The recorded external effect with this idempotency key, or None."""
        row = self.db.execute("SELECT * FROM operations WHERE idem_key=?", (key,)).fetchone()
        return dict(row) if row else None

    def confirm(self, operation_id, external_ref):
        if not isinstance(external_ref, str) or not external_ref.strip() or len(external_ref) > 128:
            raise Conflict("external reference required")
        with self.tx() as cursor:
            operation = cursor.execute("SELECT state,external_ref FROM operations WHERE id=?",
                                       (operation_id,)).fetchone()
            if operation is None or (operation["state"] == "CONFIRMED" and operation["external_ref"] != external_ref):
                raise Conflict("unknown or conflicting observation")
            cursor.execute("UPDATE operations SET state='CONFIRMED',external_ref=? WHERE id=?",
                           (external_ref, operation_id))
            self.event(cursor, "operation", operation_id, "confirmed", {"ref": external_ref})

    # ---- verdicts ---------------------------------------------------------------------

    def save_verdict(self, attempt_id, *, base_sha, tree_sha, command_hash, policy_hash, passed, reason, output):
        with self.tx() as cursor:
            cursor.execute("INSERT OR REPLACE INTO verdicts VALUES(?,?,?,?,?,?,?,?,?)",
                           (base_sha, tree_sha, command_hash, policy_hash, attempt_id,
                            1 if passed else 0, reason, output[-4000:], self.clock()))
            self.event(cursor, "attempt", attempt_id, "verdict",
                       {"tree_sha": tree_sha, "passed": bool(passed), "reason": reason})

    def passing_verdict(self, *, base_sha, tree_sha, command_hash, policy_hash):
        row = self.db.execute("""SELECT passed FROM verdicts WHERE base_sha=? AND tree_sha=?
            AND command_hash=? AND policy_hash=?""", (base_sha, tree_sha, command_hash, policy_hash)).fetchone()
        return bool(row and row["passed"])

    # ---- reads and backup -------------------------------------------------------------

    # ---- acceptance tests the agent never sees ------------------------------------------

    def set_hidden(self, task_id, tests, canary, behaviors=()):
        """Keep acceptance tests for a task, and a canary: the same tests with one expected value changed.

        Tests and canary are maps of relative path to text. They are never given to the agent.
        `behaviors` says in words what the tests check (no concrete values); it is what the
        implementer is told when they fail.
        """
        behaviors = list(behaviors)
        check_keepable(tests, canary, behaviors)
        with self.tx() as cursor:
            if cursor.execute("SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone() is None:
                raise Conflict("unknown task")
            cursor.execute("INSERT OR REPLACE INTO hidden(task_id,tests,canary,behaviors,at) VALUES(?,?,?,?,?)",
                           (task_id, json.dumps(tests, sort_keys=True), json.dumps(canary, sort_keys=True),
                            json.dumps(behaviors), self.clock()))
            self.event(cursor, "task", task_id, "hidden_tests_set", {"files": sorted(tests)})

    def drop_hidden(self, task_id):
        """Forget the task's acceptance tests, so the next attempt has them written again."""
        with self.tx() as cursor:
            cursor.execute("DELETE FROM hidden WHERE task_id=?", (task_id,))
            self.event(cursor, "task", task_id, "hidden_tests_dropped", {})

    def hidden(self, task_id):
        """The task's acceptance tests as {"tests", "canary", "behaviors"}, or None."""
        row = self.db.execute("SELECT tests, canary, behaviors FROM hidden WHERE task_id=?", (task_id,)).fetchone()
        if row is None:
            return None
        return {"tests": json.loads(row["tests"]), "canary": json.loads(row["canary"]),
                "behaviors": json.loads(row["behaviors"])}

    # ---- the controller: is one running? -----------------------------------------------------

    def note_controller(self, owner):
        """Record that a controller is running. `loopn serve` shows it; nothing else reads it."""
        with self.tx() as cursor:
            cursor.execute("INSERT OR REPLACE INTO settings VALUES('controller',?)",
                           (encode({"owner": owner, "pid": os.getpid(), "at": self.clock()}),))

    def controller_stopped(self):
        with self.tx() as cursor:
            cursor.execute("DELETE FROM settings WHERE k='controller'")

    def controller(self):
        """{owner, pid, at} of the controller that last called note_controller, or None."""
        row = self.db.execute("SELECT v FROM settings WHERE k='controller'").fetchone()
        return json.loads(row["v"]) if row else None

    def read(self, table):
        if table not in _TABLES:
            raise ValueError("unsupported table")
        return [dict(row) for row in self.db.execute("SELECT * FROM " + table)]

    def backup(self, destination):
        """Write a verified, consistent, unencrypted snapshot. It appears only when complete."""
        dest = Path(destination).expanduser().absolute()
        if dest == self.path or dest.exists() or dest.is_symlink():
            raise Conflict("backup destination exists or is source")
        fd, partial = tempfile.mkstemp(prefix="." + dest.name + ".", suffix=".partial", dir=dest.parent)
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
