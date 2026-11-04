"""Fenced run lifecycle over revised repository leases (LLD section 6.6).

Requires the explicitly activated lease and lifecycle schemas (``activate_leases`` then
``activate_lifecycle(budget_bytes)``) and the M2 journal. Every worker mutation (stage change, verdict
write, publication dispatch, heartbeat, release) is authorized by the matching ACTIVE lease, worker and
store-assigned fence inside the mutating transaction; a due lease is first failed-stop durably. Claims go
through the existing pure admission decision against an injected observation and a durable reservation, so
a deferral or invalid observation writes nothing and simultaneous claims cannot oversubscribe the budget.

Expiry, cancellation and restart interrupt the attempt, block its task, hold uncertain operations (never
dispatched again) and retain the repository lock under a hold. The hold ends only after matching mock
quiescence and owner-directed reconciliation; a synthetic observation never authorizes native cleanup, and
recording a verified external observation never grants execution authority or revives approval.
"""
from dataclasses import dataclass

from loopn.engineering.contracts import BoundaryError
from loopn.sandbox import admission
from loopn.store.base import Conflict

WORKER_STAGES = ("RESERVED", "PREPARING", "EXECUTING", "VERIFYING", "PUBLISHING")
MAX_NOTE = 128
MAX_SOURCE = 32
UNRESOLVED_AGENTS = "('CANCELLED','READY','FAILED','DECISION_REQUIRED')"


class AdmissionDeferred(Conflict):
    """Admission refused the claim (deferral or invalid observation); nothing was written."""

    def __init__(self, decision):
        super().__init__("admission " + decision.status + ": " + ",".join(decision.reasons))
        self.decision = decision


@dataclass(frozen=True)
class QuiescenceObservation:
    """Statement that the work of one fenced attempt has stopped. Only source ``mock`` can satisfy a mock run."""
    attempt_id: str
    fence: int
    source: str


def _bounded(value, name, limit):
    if not isinstance(value, str) or not value.isascii() or not value.isprintable() or len(value) > limit:
        raise ValueError(f"invalid {name}")
    return value


class LeaseLifecycle:
    def __init__(self, controller, journal=None, verdicts=None):
        self.controller = controller
        if getattr(controller, "db", None) is None:
            raise BoundaryError("open exclusive controller required")
        try:
            if not (controller.leases_active() and controller.lifecycle_active()):
                raise BoundaryError("lease lifecycle is not activated")
        except Conflict as exc:
            raise BoundaryError(str(exc)) from exc
        self.journal = journal
        self.verdicts = verdicts

    # -- admission and claim -------------------------------------------------------------------
    def admit(self, task_id, worker_id, *, repository_id, ttl, profile, base_sha, requested_bytes, policy,
              observation):
        """Admission-gated claim; returns ``(lease, envelope)``. ``observation`` is a MemoryObservation or
        a zero-argument injected observer returning one (AdmissionError there is an invalid observation)."""
        c = self.controller
        if self.journal is None:
            raise BoundaryError("journal required for admission")
        if callable(observation):
            try:
                observation = observation()
            except admission.AdmissionError as exc:
                raise AdmissionDeferred(admission.AdmissionDecision(
                    admission.INVALID, (f"{admission.R_INVALID_OBSERVATION}:{exc.code}",))) from exc
        if not isinstance(observation, admission.MemoryObservation) or type(requested_bytes) is not int:
            raise AdmissionDeferred(admission.AdmissionDecision(admission.INVALID, (admission.R_INVALID_OBSERVATION,)))
        from loopn.store.leases import _ttl, _worker
        _worker(worker_id)
        _ttl(ttl)
        if type(repository_id) is not int or repository_id <= 0:
            raise ValueError("invalid repository id")
        with c.tx() as cursor:
            c._require_leases(cursor)
            c._require_lifecycle(cursor)
            budget = cursor.execute("SELECT budget_bytes FROM m2_lifecycle_config").fetchone()[0]
            reserved = cursor.execute("SELECT COALESCE(SUM(bytes),0) FROM m2_reservations WHERE state='ACTIVE'").fetchone()[0]
            if requested_bytes <= 0 or reserved + requested_bytes > budget:
                raise AdmissionDeferred(admission.AdmissionDecision(admission.DEFER, ("reservation_budget_exhausted",)))
            # Outstanding reservations are not yet visible in the live observation: charge them against it.
            seen = observation
            adjusted = admission.MemoryObservation(
                max(0, seen.mem_available_bytes - reserved), min(seen.cgroup_current_bytes + reserved, admission.MAX_VALUE),
                seen.cgroup_max_bytes, seen.pressure_avg10)
            decision = admission.decide(policy, requested_bytes, adjusted)
            if not decision.admitted:
                raise AdmissionDeferred(decision)
            lease = c._claim_tx(cursor, task_id, worker_id, repository_id, ttl)
            attempt_id = lease["attempt_id"]
            deadline = c.approved_deadline(cursor, attempt_id)
            now = c.clock()
            if now >= deadline:
                raise Conflict("approved deadline already reached")
            lease["expires"] = min(lease["expires"], deadline)
            cursor.execute("UPDATE m2_leases SET expires=? WHERE attempt_id=?", (lease["expires"], attempt_id))
            envelope = self.journal.bind_lease(cursor, lease, profile, base_sha=base_sha)
            cursor.execute("INSERT INTO m2_lifecycle VALUES(?,?,?)", (attempt_id, 1, deadline))
            cursor.execute("INSERT INTO m2_reservations VALUES(?,?,'ACTIVE')", (attempt_id, requested_bytes))
            c.event(cursor, "attempt", attempt_id, "lifecycle_admitted",
                    {"version": 1, "stage": "RESERVED", "bytes": requested_bytes, "deadline": deadline})
        return lease, envelope

    # -- fenced worker mutations ---------------------------------------------------------------
    def advance(self, attempt_id, worker_id, fence, stage, note=""):
        """Move the run forward one or more stages; the stage and its bounded versioned event commit together."""
        c = self.controller
        if stage not in WORKER_STAGES:
            raise ValueError("invalid stage")
        _bounded(note, "note", MAX_NOTE)
        c.expire_leases(attempt_id)
        with c.tx() as cursor:
            c.authorize_lease(cursor, attempt_id, worker_id, fence)
            row = cursor.execute("""SELECT r.stage,l.version FROM m2_runs r JOIN m2_lifecycle l ON l.attempt_id=r.attempt_id
                WHERE r.attempt_id=?""", (attempt_id,)).fetchone()
            if row is None:
                raise Conflict("attempt has no lifecycle")
            if row["stage"] not in WORKER_STAGES or WORKER_STAGES.index(stage) <= WORKER_STAGES.index(row["stage"]):
                raise Conflict("stage must advance")
            c.lifecycle_stage(cursor, attempt_id, stage, note=note)
        return row["version"] + 1

    def record_verdict(self, spec, evidence, *, attempt_id, worker_id, fence):
        if self.verdicts is None:
            raise BoundaryError("verdict journal required")
        return self.verdicts.record(spec, evidence, attempt_id=attempt_id, lease=(worker_id, fence))

    def dispatch(self, ident, worker_id, fence):
        if self.journal is None:
            raise BoundaryError("journal required")
        return self.journal.begin_dispatch(ident, lease=(worker_id, fence))

    # -- fail-stop and reconciliation ----------------------------------------------------------
    def expire(self):
        """Fail-stop every due lease; returns the held attempt ids."""
        return self.controller.expire_leases()

    def cancel(self, task_id):
        return self.controller.cancel(task_id)

    def _held(self, cursor, attempt_id):
        hold = cursor.execute("SELECT * FROM m2_holds WHERE attempt_id=?", (attempt_id,)).fetchone()
        if hold is None or hold["state"] != "HELD":
            raise Conflict("attempt is not held for reconciliation")
        return hold

    def _owner(self, cursor, attempt_id, principal):
        if not isinstance(principal, str) or not principal.strip():
            raise ValueError("owner principal required")
        grant = cursor.execute("""SELECT 1 FROM approvals ap JOIN phases p ON p.id=ap.phase_id
            JOIN tasks t ON t.phase_id=p.id JOIN attempts a ON a.task_id=t.id
            WHERE a.id=? AND ap.state='GRANTED' AND ap.principal=?""", (attempt_id, principal)).fetchone()
        if grant is None:
            raise Conflict("principal is not the approving owner")

    def observe_quiescence(self, observation):
        """Record a quiescence statement; returns True only if it satisfies the hold (matching mock run)."""
        c = self.controller
        if not isinstance(observation, QuiescenceObservation) or type(observation.fence) is not int:
            raise ValueError("invalid quiescence observation")
        _bounded(observation.source, "source", MAX_SOURCE)
        with c.tx() as cursor:
            hold = self._held(cursor, observation.attempt_id)
            run = cursor.execute("SELECT simulated FROM m2_runs WHERE attempt_id=?", (observation.attempt_id,)).fetchone()
            accepted = (observation.source == "mock" and run is not None and run["simulated"] == 1
                        and observation.fence == hold["fence"])
            cursor.execute("INSERT INTO m2_observations(attempt_id,kind,subject,value,accepted,at) VALUES(?,?,?,?,?,?)",
                           (observation.attempt_id, "quiescence", str(observation.fence), observation.source,
                            int(accepted), c.clock()))
            if accepted:
                cursor.execute("UPDATE m2_holds SET quiescent=1 WHERE attempt_id=?", (observation.attempt_id,))
            c.event(cursor, "attempt", observation.attempt_id, "m2_quiescence_observed", {"accepted": accepted})
        return accepted

    def record_observation(self, attempt_id, operation_id, principal, *, verified, external_ref=None, not_sent=False):
        """Owner-directed read-only reconciliation of one held operation.

        Records a verified external observation (or a proven never-dispatched write). It resolves only the
        operation row: no task, attempt, hold or approval state changes and nothing is dispatched.
        """
        c = self.controller
        if verified is not True:
            raise ValueError("only verified observations are recorded")
        if (external_ref is None) == (not_sent is not True):
            raise ValueError("exactly one of external_ref or not_sent is required")
        if external_ref is not None:
            _bounded(external_ref, "external_ref", 128)
            if not external_ref:
                raise ValueError("invalid external_ref")
        with c.tx() as cursor:
            self._held(cursor, attempt_id)
            self._owner(cursor, attempt_id, principal)
            op = cursor.execute("""SELECT o.state,o.external_ref,b.state AS outbox,r.dispatch_generation
                FROM operations o JOIN outbox b ON b.operation_id=o.id
                LEFT JOIN m2_requests r ON r.operation_id=o.id WHERE o.id=? AND o.attempt_id=?""",
                (operation_id, attempt_id)).fetchone()
            if op is None:
                raise Conflict("unknown operation for attempt")
            if not_sent:
                if (op["state"] not in ("UNKNOWN", "INTENT") or op["outbox"] not in ("HELD", "PENDING")
                        or op["dispatch_generation"] is not None):
                    raise Conflict("operation is not proven never-dispatched")
                cursor.execute("UPDATE operations SET state='NOT_SENT' WHERE id=?", (operation_id,))
                cursor.execute("UPDATE outbox SET state='ACKNOWLEDGED' WHERE operation_id=?", (operation_id,))
                value = "not_sent"
            else:
                if op["state"] == "NOT_SENT" or (op["state"] == "CONFIRMED" and op["external_ref"] != external_ref):
                    raise Conflict("conflicting observation")
                cursor.execute("UPDATE operations SET state='CONFIRMED',external_ref=? WHERE id=?", (external_ref, operation_id))
                cursor.execute("UPDATE outbox SET state='ACKNOWLEDGED' WHERE operation_id=?", (operation_id,))
                value = external_ref
            cursor.execute("INSERT INTO m2_observations(attempt_id,kind,subject,value,accepted,at) VALUES(?,?,?,?,1,?)",
                           (attempt_id, "operation", operation_id, value, c.clock()))
            c.event(cursor, "operation", operation_id, "m2_reconciled", {"not_sent": bool(not_sent)})

    def resolve(self, attempt_id, principal):
        """Owner-directed end of a hold: free the repository lock and reservation once everything is settled.

        Requires matching mock quiescence, every operation CONFIRMED or NOT_SENT and no open owned work. The task
        stays blocked (approval is not revived) except a cancelled task, which settles to CANCELLED.
        """
        c = self.controller
        with c.tx() as cursor:
            hold = self._held(cursor, attempt_id)
            self._owner(cursor, attempt_id, principal)
            run = cursor.execute("SELECT simulated FROM m2_runs WHERE attempt_id=?", (attempt_id,)).fetchone()
            if run is None or run["simulated"] != 1:
                raise BoundaryError("native cleanup is never authorized by this lifecycle")
            if hold["quiescent"] != 1:
                raise Conflict("mock quiescence has not been observed")
            if (cursor.execute("SELECT 1 FROM operations WHERE attempt_id=? AND state NOT IN ('CONFIRMED','NOT_SENT')", (attempt_id,)).fetchone()
                    or cursor.execute("SELECT 1 FROM m2_jobs WHERE attempt_id=? AND state!='CLOSED'", (attempt_id,)).fetchone()
                    or cursor.execute("""SELECT 1 FROM m2_job_operations o JOIN m2_jobs j ON j.id=o.job_id
                        WHERE j.attempt_id=? AND o.state IN ('DISPATCHING','UNKNOWN')""", (attempt_id,)).fetchone()
                    or cursor.execute(f"SELECT 1 FROM m2_agents WHERE attempt_id=? AND state NOT IN {UNRESOLVED_AGENTS}", (attempt_id,)).fetchone()
                    or cursor.execute("SELECT 1 FROM m2_agent_operations WHERE attempt_id=? AND state IN ('DISPATCHING','UNKNOWN')", (attempt_id,)).fetchone()):
                raise Conflict("unreconciled operations or owned work remain")
            attempt = cursor.execute("SELECT task_id FROM attempts WHERE id=?", (attempt_id,)).fetchone()
            task = cursor.execute("SELECT state FROM tasks WHERE id=?", (attempt["task_id"],)).fetchone()
            stage = "BLOCKED"
            if hold["reason"] == "cancelled" and task["state"] in ("STOPPING", "CANCELLED"):
                cursor.execute("UPDATE tasks SET state='CANCELLED' WHERE id=?", (attempt["task_id"],))
                cursor.execute("UPDATE attempts SET state='CANCELLED' WHERE id=?", (attempt_id,))
                stage = "CANCELLED"
            cursor.execute("DELETE FROM m2_repository_locks WHERE repository_id=? AND attempt_id=?",
                           (hold["repository_id"], attempt_id))
            cursor.execute("UPDATE m2_leases SET state='RELEASED' WHERE attempt_id=?", (attempt_id,))
            cursor.execute("UPDATE m2_reservations SET state='RELEASED' WHERE attempt_id=?", (attempt_id,))
            cursor.execute("UPDATE m2_holds SET state='RESOLVED' WHERE attempt_id=?", (attempt_id,))
            cursor.execute("UPDATE m2_runs SET stage=? WHERE attempt_id=?", (stage, attempt_id))
            c.event(cursor, "attempt", attempt_id, "m2_hold_resolved", {"reason": hold["reason"], "stage": stage})
