"""Revised repository-scoped lease claims (explicitly activated storage only).

A claim atomically checks exact approval, repository identity, policy, dependencies and the
attempt budget, then creates the attempt, lease, repository lock, fence and event in one
transaction. Fences are assigned by the store and never accepted from a worker.
"""
from __future__ import annotations

import json
import math
import re
import secrets

from ..domain.states import FAKE_OUTCOMES, fake_completion_state
from ..migrations import LEASE_KEY, MigrationError, ensure_lease_schema
from .base import Conflict

MAX_TTL = 3600
WORKER_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}")
LEASE_TABLES = ("m2_workers", "m2_fences", "m2_leases", "m2_repository_locks")


def _worker(worker_id):
    if not isinstance(worker_id, str) or WORKER_ID.fullmatch(worker_id) is None:
        raise ValueError("invalid worker id")
    return worker_id


def _ttl(ttl):
    if (type(ttl) not in (int, float) or not math.isfinite(ttl) or ttl <= 0 or ttl > MAX_TTL):
        raise ValueError("invalid lease ttl")
    return ttl


def _fence(fence):
    if type(fence) is not int or fence <= 0:
        raise ValueError("invalid fence")
    return fence


class LeaseMixin:
    """Lease operations for SQLiteStore (needs ``tx``, ``event``, ``clock``, ``generation``, ``db``)."""

    def activate_leases(self):
        """Explicitly create or revalidate revised leases (fail closed, no repair)."""
        if self.db is None:
            raise Conflict("closed controller")
        try:
            ensure_lease_schema(self.db)
        except MigrationError as exc:
            raise Conflict(str(exc)) from exc

    def leases_active(self):
        if self.db is None:
            raise Conflict("closed controller")
        return self.db.execute("SELECT 1 FROM settings WHERE k=?", (LEASE_KEY,)).fetchone() is not None

    def _require_leases(self, cursor):
        if cursor.execute("SELECT 1 FROM settings WHERE k=?", (LEASE_KEY,)).fetchone() is None:
            raise Conflict("revised leases are not activated")

    def _lease_tables(self, cursor):
        names = {r[0] for r in cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        return all(t in names for t in LEASE_TABLES)

    def repository_locked(self, cursor, repository_id):
        """True when revised storage holds a repository lock (legacy admission must then refuse)."""
        return (self._lease_tables(cursor) and cursor.execute(
            "SELECT 1 FROM m2_repository_locks WHERE repository_id=?", (repository_id,)).fetchone() is not None)

    def attempt_leased(self, cursor, attempt_id):
        """True for attempts owned by a revised lease; legacy completion APIs must not finish them."""
        return (self._lease_tables(cursor) and cursor.execute(
            "SELECT 1 FROM m2_leases WHERE attempt_id=?", (attempt_id,)).fetchone() is not None)

    def register_worker(self, worker_id):
        """Durable, idempotent worker identity. Unauthenticated: the id is a label, not a credential."""
        _worker(worker_id)
        with self.tx() as cursor:
            self._require_leases(cursor)
            if cursor.execute("SELECT 1 FROM m2_workers WHERE id=?", (worker_id,)).fetchone() is None:
                cursor.execute("INSERT INTO m2_workers VALUES(?,?)", (worker_id, self.clock()))
                self.event(cursor, "worker", worker_id, "registered", {})
        return worker_id

    def claim(self, task_id, worker_id, *, repository_id, ttl, fence=None):
        """Atomically claim one approved task for a registered worker; returns the lease record."""
        if fence is not None:
            raise ValueError("fences are assigned by the store")
        _worker(worker_id)
        _ttl(ttl)
        if type(repository_id) is not int or repository_id <= 0:
            raise ValueError("invalid repository id")
        with self.tx() as cursor:
            self._require_leases(cursor)
            if cursor.execute("SELECT 1 FROM m2_workers WHERE id=?", (worker_id,)).fetchone() is None:
                raise Conflict("unknown worker")
            now = self.clock()
            task = cursor.execute("""SELECT t.*,p.project_id,p.hash AS phase_hash,p.policy_hash,p.version AS phase_version,
                    p.manifest,p.state AS phase_state,p.authorized_until,pr.repository_id,
                    pr.policy_hash AS current_policy
                FROM tasks t JOIN phases p ON p.id=t.phase_id
                JOIN projects pr ON pr.id=p.project_id WHERE t.id=?""", (task_id,)).fetchone()
            if (task is None or task["state"] != "QUEUED" or task["phase_state"] != "APPROVED"
                    or task["authorized_until"] is None or now >= task["authorized_until"]):
                raise Conflict("task not approved and queued")
            if task["repository_id"] != repository_id:
                raise Conflict("repository identity mismatch")
            if task["policy_hash"] != task["current_policy"]:
                raise Conflict("policy changed")
            grant = cursor.execute("""SELECT 1 FROM approvals WHERE phase_id=? AND state='GRANTED'
                    AND subject_hash=? AND policy_hash=? AND expected_version+1=?""",
                    (task["phase_id"], task["phase_hash"], task["policy_hash"], task["phase_version"])).fetchone()
            if grant is None:
                raise Conflict("no exact granted approval")
            for predecessor in json.loads(task["dependencies"]):
                row = cursor.execute("SELECT state FROM tasks WHERE phase_id=? AND local_id=?",
                                     (task["phase_id"], predecessor)).fetchone()
                if row is None or row["state"] != "COMPLETED":
                    raise Conflict("dependency has not completed")
            limits = json.loads(task["manifest"]).get("limits")
            budget = limits.get("max_attempts") if isinstance(limits, dict) else None
            if type(budget) is not int or budget <= 0:
                raise Conflict("no valid attempt budget")
            if cursor.execute("SELECT COUNT(*) FROM attempts WHERE task_id=?", (task_id,)).fetchone()[0] >= budget:
                raise Conflict("authorized attempt budget exhausted")
            if cursor.execute("""SELECT 1 FROM attempts a WHERE a.state='RUNNING'
                    AND NOT EXISTS(SELECT 1 FROM m2_leases l WHERE l.attempt_id=a.id)""").fetchone():
                raise Conflict("unresolved legacy attempt is running")
            if cursor.execute("""SELECT 1 FROM operations o WHERE o.state NOT IN ('CONFIRMED','NOT_SENT')
                    AND NOT EXISTS(SELECT 1 FROM m2_leases l WHERE l.attempt_id=o.attempt_id)""").fetchone():
                raise Conflict("unresolved legacy operation")
            tables = {r[0] for r in cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if (("m2_slot" in tables and cursor.execute("SELECT 1 FROM m2_slot").fetchone())
                    or ("m2_jobs" in tables
                        and cursor.execute("SELECT 1 FROM m2_jobs WHERE state!='CLOSED'").fetchone())):
                raise Conflict("legacy execution state is retained")
            if cursor.execute("SELECT 1 FROM m2_repository_locks WHERE repository_id=?",
                              (repository_id,)).fetchone():
                raise Conflict("repository is locked")
            cursor.execute("INSERT OR IGNORE INTO m2_fences VALUES(?,0)", (repository_id,))
            cursor.execute("UPDATE m2_fences SET fence=fence+1 WHERE repository_id=?", (repository_id,))
            new_fence = cursor.execute("SELECT fence FROM m2_fences WHERE repository_id=?",
                                       (repository_id,)).fetchone()[0]
            attempt_id = secrets.token_hex(16)
            expires = now + ttl
            cursor.execute("INSERT INTO attempts VALUES(?,?,?,?,?,?)",
                           (attempt_id, task_id, self.generation, "RUNNING", now, None))
            cursor.execute("INSERT INTO m2_leases VALUES(?,?,?,?,?,?,?,?)",
                           (attempt_id, worker_id, repository_id, new_fence, now, now, expires, "ACTIVE"))
            cursor.execute("INSERT INTO m2_repository_locks VALUES(?,?,?)", (repository_id, attempt_id, new_fence))
            cursor.execute("UPDATE tasks SET state='ACTIVE' WHERE id=?", (task_id,))
            self.event(cursor, "attempt", attempt_id, "lease_claimed",
                       {"worker_id": worker_id, "repository_id": repository_id, "fence": new_fence,
                        "generation": self.generation, "expires": expires})
        return {"attempt_id": attempt_id, "task_id": task_id, "worker_id": worker_id,
                "repository_id": repository_id, "fence": new_fence, "expires": expires}

    def _owned(self, cursor, attempt_id, worker_id, fence):
        """The matching ACTIVE lease that still holds the repository lock at this fence, or Conflict."""
        _worker(worker_id)
        _fence(fence)
        self._require_leases(cursor)
        lease = cursor.execute("SELECT * FROM m2_leases WHERE attempt_id=?", (attempt_id,)).fetchone()
        if (lease is None or lease["state"] != "ACTIVE" or lease["worker_id"] != worker_id
                or lease["fence"] != fence):
            raise Conflict("lease does not match worker and fence")
        lock = cursor.execute("SELECT 1 FROM m2_repository_locks WHERE repository_id=? AND attempt_id=? AND fence=?",
                              (lease["repository_id"], attempt_id, fence)).fetchone()
        if lock is None:
            raise Conflict("repository lock is not held by this lease")
        return lease

    def heartbeat(self, attempt_id, worker_id, fence, *, ttl):
        _ttl(ttl)
        with self.tx() as cursor:
            lease = self._owned(cursor, attempt_id, worker_id, fence)
            attempt = cursor.execute("SELECT state,generation FROM attempts WHERE id=?", (attempt_id,)).fetchone()
            now = self.clock()
            if attempt["state"] != "RUNNING" or attempt["generation"] != self.generation:
                raise Conflict("stale or inactive attempt")
            if now >= lease["expires"]:
                raise Conflict("lease expired")
            cursor.execute("UPDATE m2_leases SET heartbeat=?,expires=? WHERE attempt_id=?",
                           (now, now + ttl, attempt_id))
            self.event(cursor, "attempt", attempt_id, "lease_heartbeat", {"fence": fence, "expires": now + ttl})
        return now + ttl

    def release(self, attempt_id, worker_id, fence, *, outcome):
        """End the lease and free the repository lock; the fence counter is retained.

        A lease whose attempt was interrupted by a controller restart is released without
        touching the attempt or task, which stay blocked for reconciliation.
        """
        if outcome not in FAKE_OUTCOMES:
            raise ValueError("invalid outcome")
        with self.tx() as cursor:
            lease = self._owned(cursor, attempt_id, worker_id, fence)
            row = cursor.execute("""SELECT a.state,a.generation,t.id AS task_id,t.kind,t.state AS task_state,
                    p.state AS phase_state,p.policy_hash,p.authorized_until,pr.policy_hash AS current_policy
                FROM attempts a JOIN tasks t ON t.id=a.task_id JOIN phases p ON p.id=t.phase_id
                JOIN projects pr ON pr.id=p.project_id WHERE a.id=?""", (attempt_id,)).fetchone()
            now = self.clock()
            details = {"fence": fence, "outcome": outcome}
            if cursor.execute("SELECT 1 FROM operations WHERE attempt_id=? AND state NOT IN ('CONFIRMED','NOT_SENT')",
                              (attempt_id,)).fetchone():
                raise Conflict("unreconciled operation")
            if row["state"] == "RUNNING" and row["generation"] == self.generation:
                if outcome == "passed" and now >= lease["expires"]:
                    raise Conflict("lease expired")
                unauthorized = (row["phase_state"] != "APPROVED" or row["policy_hash"] != row["current_policy"]
                                or row["authorized_until"] is None or now >= row["authorized_until"])
                new_state = fake_completion_state(outcome, row["kind"], row["task_state"], unauthorized)
                cursor.execute("UPDATE attempts SET state=?,ended=? WHERE id=?", (outcome.upper(), now, attempt_id))
                cursor.execute("UPDATE tasks SET state=? WHERE id=?", (new_state, row["task_id"]))
                details["task_state"] = new_state
            elif row["state"] == "RUNNING":
                raise Conflict("stale or inactive attempt")
            cursor.execute("DELETE FROM m2_repository_locks WHERE repository_id=? AND attempt_id=?",
                           (lease["repository_id"], attempt_id))
            cursor.execute("UPDATE m2_leases SET state='RELEASED' WHERE attempt_id=?", (attempt_id,))
            self.event(cursor, "attempt", attempt_id, "lease_released", details)
