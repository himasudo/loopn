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
from ..migrations import LEASE_KEY, LIFECYCLE_KEY, MigrationError, ensure_lease_schema, ensure_lifecycle_schema
from .base import Conflict

MAX_TTL = 3600
MAX_VERSION = 32
WORKER_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}")
LEASE_TABLES = ("m2_workers", "m2_fences", "m2_leases", "m2_repository_locks")
LIFECYCLE_TABLES = ("m2_lifecycle_config", "m2_lifecycle", "m2_reservations", "m2_holds", "m2_observations")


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

    def activate_lifecycle(self, budget_bytes=None):
        """Explicitly create or revalidate the fenced lifecycle extension (durable immutable budget)."""
        if self.db is None:
            raise Conflict("closed controller")
        try:
            ensure_lifecycle_schema(self.db, budget_bytes)
        except MigrationError as exc:
            raise Conflict(str(exc)) from exc

    def lifecycle_active(self):
        if self.db is None:
            raise Conflict("closed controller")
        return self.db.execute("SELECT 1 FROM settings WHERE k=?", (LIFECYCLE_KEY,)).fetchone() is not None

    def _lifecycle_on(self, cursor):
        return cursor.execute("SELECT 1 FROM settings WHERE k=?", (LIFECYCLE_KEY,)).fetchone() is not None

    def _require_lifecycle(self, cursor):
        if not self._lifecycle_on(cursor):
            raise Conflict("lease lifecycle is not activated")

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

    def attempt_lifecycle(self, cursor, attempt_id):
        """True for attempts claimed through the fenced lifecycle (legacy fake APIs must not touch them)."""
        return (self._lease_tables(cursor) and self._lifecycle_on(cursor) and cursor.execute(
            "SELECT 1 FROM m2_lifecycle WHERE attempt_id=?", (attempt_id,)).fetchone() is not None)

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
            if self._lifecycle_on(cursor):
                raise Conflict("lifecycle claims require an admission decision")
            return self._claim_tx(cursor, task_id, worker_id, repository_id, ttl)

    def _claim_tx(self, cursor, task_id, worker_id, repository_id, ttl):
        """Claim inside the caller's transaction (shared by plain and admission-gated claims)."""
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

    def approved_deadline(self, cursor, attempt_id, *, runtime_limit=True):
        """Latest instant the approval allows this attempt to run: phase authority and the runtime limit."""
        row = cursor.execute("""SELECT a.started,p.manifest,p.authorized_until FROM attempts a
            JOIN tasks t ON t.id=a.task_id JOIN phases p ON p.id=t.phase_id WHERE a.id=?""",
            (attempt_id,)).fetchone()
        if row is None:
            raise Conflict("unknown attempt")
        deadline = row["authorized_until"] if row["authorized_until"] is not None else row["started"]
        try:
            limits = json.loads(row["manifest"]).get("limits")
            runtime = limits.get("runtime_seconds") if isinstance(limits, dict) else None
        except (ValueError, AttributeError):
            runtime = None
        if runtime_limit and type(runtime) in (int, float) and math.isfinite(runtime) and runtime > 0:
            deadline = min(deadline, row["started"] + runtime)
        return deadline

    def authorize_lease(self, cursor, attempt_id, worker_id, fence, *, wide=False):
        """Current lease authority for a worker mutation, or Conflict.

        Matches the exact worker and store-assigned fence on an ACTIVE lease that still holds the
        repository lock, for the running generation, an ACTIVE task and an unexpired lease inside the
        approved deadline with phase and policy authority intact and no reconciliation hold. ``wide``
        also accepts the CI-wait and review-wait stages of a lifecycle attempt (journal mutations).
        """
        lease = self._owned(cursor, attempt_id, worker_id, fence)
        row = cursor.execute("""SELECT a.state,a.generation,t.state AS task_state,p.state AS phase_state,
                p.policy_hash,p.authorized_until,pr.policy_hash AS current_policy
            FROM attempts a JOIN tasks t ON t.id=a.task_id JOIN phases p ON p.id=t.phase_id
            JOIN projects pr ON pr.id=p.project_id WHERE a.id=?""", (attempt_id,)).fetchone()
        now = self.clock()
        states = [("RUNNING", "ACTIVE")]
        if wide:
            states += [("WAITING_CI", "ACTIVE"), ("REVIEW_READY", "AWAITING_MERGE")]
        if (row["state"], row["task_state"]) not in states or row["generation"] != self.generation:
            raise Conflict("stale or inactive attempt")
        if now >= lease["expires"] or now >= self.approved_deadline(cursor, attempt_id):
            raise Conflict("lease expired")
        if (row["phase_state"] != "APPROVED" or row["policy_hash"] != row["current_policy"]
                or row["authorized_until"] is None or now >= row["authorized_until"]):
            raise Conflict("approval no longer authorizes work")
        if self._lifecycle_on(cursor) and cursor.execute(
                "SELECT 1 FROM m2_holds WHERE attempt_id=?", (attempt_id,)).fetchone():
            raise Conflict("attempt is held for reconciliation")
        return lease

    def lease_live(self, cursor, attempt_id):
        """True when a leased attempt's lease is ACTIVE, unexpired, in budget of time and not held."""
        lease = cursor.execute("SELECT * FROM m2_leases WHERE attempt_id=?", (attempt_id,)).fetchone()
        if lease is None or lease["state"] != "ACTIVE":
            return False
        now = self.clock()
        return (now < lease["expires"] and now < self.approved_deadline(cursor, attempt_id)
                and not (self._lifecycle_on(cursor) and cursor.execute(
                    "SELECT 1 FROM m2_holds WHERE attempt_id=?", (attempt_id,)).fetchone()))

    def _hold(self, cursor, attempt_id, reason):
        """Fail-stop one leased attempt in the caller's transaction; the repository lock is retained.

        The attempt is interrupted, uncertain operations become UNKNOWN and their outbox rows HELD
        (nothing is dispatched again), and a hold keeps the lock until quiescence and owner
        reconciliation are recorded. Idempotent; never revives approval.
        """
        lease = cursor.execute("SELECT * FROM m2_leases WHERE attempt_id=?", (attempt_id,)).fetchone()
        if lease is None or lease["state"] != "ACTIVE":
            return False
        if cursor.execute("SELECT 1 FROM m2_holds WHERE attempt_id=?", (attempt_id,)).fetchone():
            return False
        now = self.clock()
        attempt = cursor.execute("SELECT task_id,state FROM attempts WHERE id=?", (attempt_id,)).fetchone()
        if attempt["state"] in ("RUNNING", "WAITING_CI", "REVIEW_READY"):
            cursor.execute("UPDATE attempts SET state='INTERRUPTED',ended=? WHERE id=?", (now, attempt_id))
        if reason != "cancelled":
            cursor.execute("UPDATE tasks SET state='BLOCKED_RECONCILIATION' WHERE id=? "
                           "AND state IN ('ACTIVE','STOPPING','AWAITING_MERGE')",
                           (attempt["task_id"],))
        cursor.execute("UPDATE outbox SET state='HELD' WHERE state IN ('PENDING','DISPATCHING') AND operation_id IN "
                       "(SELECT id FROM operations WHERE attempt_id=?)", (attempt_id,))
        cursor.execute("UPDATE operations SET state='UNKNOWN' WHERE attempt_id=? AND state='INTENT'", (attempt_id,))
        tables = {r[0] for r in cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "m2_runs" in tables:
            cursor.execute("UPDATE m2_runs SET stage='RECONCILING' WHERE attempt_id=? AND stage NOT IN ('CANCELLED','COMPLETED')",
                           (attempt_id,))
        cursor.execute("INSERT INTO m2_holds VALUES(?,?,?,?,0,'HELD',?)",
                       (attempt_id, lease["repository_id"], lease["fence"], reason, now))
        self.event(cursor, "attempt", attempt_id, "lease_held",
                   {"reason": reason, "fence": lease["fence"], "repository_id": lease["repository_id"]})
        return True

    def expire_leases(self, attempt_id=None):
        """Fail-stop every running lease past its expiry or approved deadline; returns the held attempt ids."""
        held = []
        with self.tx() as cursor:
            self._require_leases(cursor)
            self._require_lifecycle(cursor)
            now = self.clock()
            sql = ("SELECT l.attempt_id,l.expires FROM m2_leases l JOIN attempts a ON a.id=l.attempt_id "
                   "WHERE l.state='ACTIVE'")
            args = ()
            if attempt_id is not None:
                sql += " AND l.attempt_id=?"
                args = (attempt_id,)
            for row in cursor.execute(sql, args).fetchall():
                if now >= min(row["expires"], self.approved_deadline(cursor, row["attempt_id"])):
                    if self._hold(cursor, row["attempt_id"], "expired"):
                        held.append(row["attempt_id"])
        return held

    def hold_leases_on_restart(self, cursor):
        """Hold every ACTIVE lease whose attempt a restart interrupted (called from controller startup)."""
        if not (self._lease_tables(cursor) and self._lifecycle_on(cursor)):
            return []
        held = []
        for row in cursor.execute("SELECT attempt_id FROM m2_leases WHERE state='ACTIVE'").fetchall():
            if self._hold(cursor, row["attempt_id"], "restart"):
                held.append(row["attempt_id"])
        return held

    def hold_task_on_cancel(self, cursor, task_id):
        """Fail-stop the leased attempt (if any) of a task being cancelled."""
        if not (self._lease_tables(cursor) and self._lifecycle_on(cursor)):
            return
        for row in cursor.execute("""SELECT l.attempt_id FROM m2_leases l JOIN attempts a ON a.id=l.attempt_id
                WHERE l.state='ACTIVE' AND a.task_id=?""", (task_id,)).fetchall():
            self._hold(cursor, row["attempt_id"], "cancelled")

    def lifecycle_stage(self, cursor, attempt_id, stage, *, only_from=None, note=""):
        """Set a run's stage; for lifecycle attempts also bump the version and emit the bounded event together."""
        if only_from is not None and cursor.execute(
                "SELECT 1 FROM m2_runs WHERE attempt_id=? AND stage=?", (attempt_id, only_from)).fetchone() is None:
            return False
        if self.attempt_lifecycle(cursor, attempt_id):
            version = cursor.execute("SELECT version FROM m2_lifecycle WHERE attempt_id=?", (attempt_id,)).fetchone()[0] + 1
            if version > MAX_VERSION:
                raise Conflict("stage event bound reached")
            cursor.execute("UPDATE m2_lifecycle SET version=? WHERE attempt_id=?", (version, attempt_id))
            self.event(cursor, "attempt", attempt_id, "m2_stage", {"version": version, "stage": stage, "note": note})
        cursor.execute("UPDATE m2_runs SET stage=? WHERE attempt_id=?", (stage, attempt_id))
        return True

    def heartbeat(self, attempt_id, worker_id, fence, *, ttl):
        """Heartbeat and durably record newly due lifecycle expiry even across a transaction boundary."""
        try:
            return self._heartbeat_checked(attempt_id, worker_id, fence, ttl=ttl)
        except Conflict:
            # An expiry can occur after the initial sweep, inside the write transaction.
            # A failed transaction rolls back, so reconcile the due lease after rollback.
            if self.leases_active() and self.lifecycle_active():
                self.expire_leases(attempt_id)
            raise

    def _heartbeat_checked(self, attempt_id, worker_id, fence, *, ttl):
        _ttl(ttl)
        if self.leases_active() and self.lifecycle_active():
            self.expire_leases(attempt_id)
        with self.tx() as cursor:
            lease = self._owned(cursor, attempt_id, worker_id, fence)
            attempt = cursor.execute("SELECT state,generation FROM attempts WHERE id=?", (attempt_id,)).fetchone()
            now = self.clock()
            if attempt["state"] != "RUNNING" or attempt["generation"] != self.generation:
                raise Conflict("stale or inactive attempt")
            if now >= lease["expires"]:
                raise Conflict("lease expired")
            if self._lifecycle_on(cursor):
                self.authorize_lease(cursor, attempt_id, worker_id, fence)
            # Legacy leases are capped by phase authority; the runtime limit joins once lifecycle is active.
            ceiling = self.approved_deadline(cursor, attempt_id, runtime_limit=self._lifecycle_on(cursor))
            if now >= ceiling:
                raise Conflict("approved deadline reached")
            expires = min(now + ttl, ceiling)
            cursor.execute("UPDATE m2_leases SET heartbeat=?,expires=? WHERE attempt_id=?",
                           (now, expires, attempt_id))
            self.event(cursor, "attempt", attempt_id, "lease_heartbeat", {"fence": fence, "expires": expires})
        return expires

    def release(self, attempt_id, worker_id, fence, *, outcome):
        """Release only with current authority; persist a newly due hold after a rejected transaction."""
        try:
            return self._release_checked(attempt_id, worker_id, fence, outcome=outcome)
        except Conflict:
            # A lease expiring between release's two transactions must acquire a
            # durable reconciliation hold even though the final write was refused.
            if self.leases_active() and self.lifecycle_active():
                self.expire_leases(attempt_id)
            raise

    def _release_checked(self, attempt_id, worker_id, fence, *, outcome):
        """End the lease and free the repository lock; the fence counter is retained.

        A lease whose attempt was interrupted by a controller restart is released without
        touching the attempt or task, which stay blocked for reconciliation.
        """
        if outcome not in FAKE_OUTCOMES:
            raise ValueError("invalid outcome")
        if self.leases_active() and self.lifecycle_active():
            self.expire_leases(attempt_id)
        with self.tx() as cursor:
            lease = self._owned(cursor, attempt_id, worker_id, fence)
            lifecycle = self._lifecycle_on(cursor)
            if lifecycle and (cursor.execute("SELECT 1 FROM m2_holds WHERE attempt_id=?", (attempt_id,)).fetchone()
                              or cursor.execute("SELECT state FROM attempts WHERE id=?",
                                                (attempt_id,)).fetchone()[0] == "INTERRUPTED"):
                raise Conflict("attempt is held for reconciliation")
            expired = False
            if lifecycle:
                now = self.clock()
                if now >= min(lease["expires"], self.approved_deadline(cursor, attempt_id)):
                    # Expiry between the sweep and this transaction: fail-stop durably, keep the lock.
                    self._hold(cursor, attempt_id, "expired")
                    expired = True
        if expired:
            raise Conflict("lease expired; attempt is held for reconciliation")
        with self.tx() as cursor:
            lease = self._owned(cursor, attempt_id, worker_id, fence)
            lifecycle = self._lifecycle_on(cursor)
            if lifecycle and (cursor.execute("SELECT 1 FROM m2_holds WHERE attempt_id=?", (attempt_id,)).fetchone()
                              or self.clock() >= min(lease["expires"], self.approved_deadline(cursor, attempt_id))):
                raise Conflict("lease expired or attempt held for reconciliation")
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
            if lifecycle:
                cursor.execute("UPDATE m2_reservations SET state='RELEASED' WHERE attempt_id=?", (attempt_id,))
            self.event(cursor, "attempt", attempt_id, "lease_released", details)
