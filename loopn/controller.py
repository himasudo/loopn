"""Controller: exclusive SQLite writer with crash fencing (extracted from loopn.store).

Behaviour is unchanged from M1; fake-attempt API only, no real execution.
"""
from __future__ import annotations

import json
import secrets
import time

from .domain import encode, fingerprint, validate_manifest
from .domain.states import FAKE_OUTCOMES, cancellation_target, fake_completion_state, is_cancel_noop
from .store import BusyController, Conflict, SQLiteStore


class Controller(SQLiteStore):
    """Exclusive SQLite writer with crash fencing and simulated attempts only.

    A second controller is rejected by flock. After a crash, an in-flight
    attempt is marked INTERRUPTED, its task BLOCKED_RECONCILIATION, and all
    unconfirmed operations UNKNOWN; it is never automatically re-run.
    """
    def __init__(self, path, *, clock=time.time):
        super().__init__(path, clock=clock)
        try:
            with self.tx() as cursor:
                self.begin_generation(cursor)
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
                # Leased attempts keep their repository lock under a hold until reconciled.
                self.hold_leases_on_restart(cursor)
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
            repository = cursor.execute("SELECT repository_id FROM projects WHERE id=?", (task["project_id"],)).fetchone()
            if self.repository_locked(cursor, repository["repository_id"]):
                raise Conflict("repository is locked by a retained lease")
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
        if outcome not in FAKE_OUTCOMES:
            raise ValueError("invalid fake outcome")
        with self.tx() as cursor:
            row = cursor.execute("""SELECT a.*,t.kind,t.state AS task_state
                FROM attempts a JOIN tasks t ON t.id=a.task_id WHERE a.id=?""", (attempt_id,)).fetchone()
            if row is None or row["state"] != "RUNNING" or row["generation"] != self.generation:
                raise Conflict("stale or inactive attempt")
            if self.attempt_leased(cursor, attempt_id):
                raise Conflict("leased attempts finish through lease release")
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
            new_state = fake_completion_state(outcome, row["kind"], row["task_state"], unauthorized)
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
            if is_cancel_noop(state):
                return state
            new_state = cancellation_target(state)
            if new_state is None:
                raise Conflict("unsupported cancellation transition")
            cursor.execute("UPDATE tasks SET state=? WHERE id=?", (new_state, task_id))
            self.hold_task_on_cancel(cursor, task_id)
            self.event(cursor, "task", task_id, "cancel_requested", {"state": new_state})
            return new_state

    def intent_fake(self, attempt_id, key, kind, request):
        """Durable operation/outbox intent only; never sends anything."""
        if not isinstance(key, str) or not key or kind not in ("FAKE_PUSH", "FAKE_PR", "FAKE_NOTICE"):
            raise ValueError("unsupported operation")
        value_hash = fingerprint(request)
        with self.tx() as cursor:
            if self.attempt_lifecycle(cursor, attempt_id):
                raise Conflict("lifecycle attempts use fenced journal operations")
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
            if self.attempt_lifecycle(cursor, cursor.execute("SELECT attempt_id FROM operations WHERE id=?",
                                                             (operation_id,)).fetchone()[0]):
                raise Conflict("lifecycle operations are reconciled by the owner through the lifecycle")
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
