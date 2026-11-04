"""M2 transactional integration state on the existing exclusive M1 journal.

No schema changes to M1 tables or fake APIs. New tables retain typed request
bindings. Restarts remain fail-closed; reconciliation observes effects but
never grants phase authority or blindly repeats an unknown write.
"""
import json
import secrets

from loopn import BusyController
from loopn.store.base import Conflict
from loopn.migrations import M2_JOURNAL_SCHEMA, MigrationError, ensure_journal_schema
from loopn.store import encode, fingerprint
from loopn.engineering.contracts import BoundaryError, Envelope, object_id
from loopn.engineering.profile import phase_paths


# Owned by loopn.migrations (versioned, transactional); kept here for compatibility.
SCHEMA = M2_JOURNAL_SCHEMA
KINDS = {"CREATE_COMMIT", "CREATE_REF", "UPDATE_REF", "CREATE_PR"}


def decode_envelope(value):
    data = json.loads(value)
    if not isinstance(data.get("allowed_paths"), list):
        raise BoundaryError("integration state lacks approved task path binding")
    data["allowed_paths"] = tuple(data["allowed_paths"])
    return Envelope(**data)


class UnresolvedWork(BoundaryError):
    """External operations or owned jobs still need reconciliation."""


class EngineeringJournal:
    def __init__(self, controller):
        self.controller = controller
        if controller.db is None:
            raise BoundaryError("open exclusive controller required")
        try:
            ensure_journal_schema(controller.db)
        except MigrationError as exc:
            raise BoundaryError(f"journal schema rejected: {exc}") from exc
        with controller.tx() as cursor:
            cursor.execute("""UPDATE m2_runs SET stage='RECONCILING'
                WHERE attempt_id IN (SELECT id FROM attempts WHERE generation!=? OR state='INTERRUPTED')
                AND stage NOT IN ('CANCELLED','BLOCKED')""", (controller.generation,))
            # M1 already fences RUNNING attempts on startup. Also retain unknown
            # dispatches from a snapshot where that attempt was already ended.
            cursor.execute("""UPDATE operations SET state='UNKNOWN' WHERE id IN
                (SELECT r.operation_id FROM m2_requests r JOIN operations o ON r.operation_id=o.id
                 JOIN outbox b ON b.operation_id=o.id WHERE b.state='DISPATCHING') AND state='INTENT'""")
            cursor.execute("""UPDATE outbox SET state='HELD' WHERE operation_id IN
                (SELECT operation_id FROM m2_requests WHERE operation_id IN
                 (SELECT id FROM operations WHERE state='UNKNOWN'))""")
            cursor.execute("UPDATE m2_job_operations SET state='UNKNOWN' WHERE state='DISPATCHING' AND generation!=?", (controller.generation,))
            cursor.execute("""UPDATE m2_jobs SET state='RECONCILING' WHERE state!='CLOSED'
                AND attempt_id IN (SELECT id FROM attempts WHERE generation!=?)""", (controller.generation,))
            cursor.execute("UPDATE m2_agent_operations SET state='UNKNOWN' WHERE state='DISPATCHING'")
            cursor.execute("""UPDATE m2_agents SET state='UNKNOWN' WHERE state IN ('PREPARING','STARTING','RUNNING','POLLING')
                OR (state='PREPARED' AND attempt_id IN (SELECT id FROM attempts WHERE generation!=?))""", (controller.generation,))

    def _authorized(self, cursor, attempt_id, *, allow_observation=False):
        c = self.controller
        row = cursor.execute("""SELECT a.*,t.state AS task_state,p.state AS phase_state,
                   p.authorized_until,p.hash AS phase_hash,p.policy_hash,
                   pr.policy_hash AS current_policy
            FROM attempts a JOIN tasks t ON t.id=a.task_id JOIN phases p ON p.id=t.phase_id
            JOIN projects pr ON pr.id=p.project_id WHERE a.id=?""", (attempt_id,)).fetchone()
        eligible = row is not None and ((row["state"] == "RUNNING" and row["task_state"] == "ACTIVE")
            or (allow_observation and (row["state"], row["task_state"]) in (("REVIEW_READY", "AWAITING_MERGE"), ("WAITING_CI", "ACTIVE"))))
        if (not eligible or row["generation"] != c.generation or row["phase_state"] != "APPROVED"
                or row["policy_hash"] != row["current_policy"] or row["authorized_until"] is None
                or c.clock() >= row["authorized_until"]):
            raise BoundaryError("current attempt, phase and policy authority required")
        run = cursor.execute("SELECT * FROM m2_runs WHERE attempt_id=?", (attempt_id,)).fetchone()
        if run is None:
            raise BoundaryError("M1 fake attempt is not an M2 execution authority")
        if c.attempt_leased(cursor, attempt_id) and not allow_observation and not c.lease_live(cursor, attempt_id):
            raise BoundaryError("lease is expired, released or held for reconciliation")
        envelope = decode_envelope(run["envelope"])
        if envelope.phase_digest != row["phase_hash"] or envelope.policy_digest != row["current_policy"]:
            raise BoundaryError("execution subject changed")
        return row, run, envelope

    def _sweep(self, attempt_id):
        c = self.controller
        with c.tx() as cursor:
            leased = c.attempt_leased(cursor, attempt_id)
        if leased and c.lifecycle_active():
            try:
                c.expire_leases(attempt_id)  # fail-stop a due lease durably before judging this call
            except Conflict as exc:
                raise BoundaryError(f"lease lifecycle unavailable: {exc}") from exc

    def _gate(self, cursor, attempt_id, lease):
        """Lifecycle attempts need current lease credentials for every stage-changing mutation."""
        c = self.controller
        leased = c.attempt_leased(cursor, attempt_id)
        if leased != (lease is not None):
            raise BoundaryError("lease credentials are required exactly for leased attempts")
        if leased:
            try:
                c.authorize_lease(cursor, attempt_id, *lease, wide=True)
            except (Conflict, ValueError, TypeError) as exc:
                raise BoundaryError(f"lease authority rejected: {exc}") from exc

    def _bound(self, cursor, envelope, profile=None, *, require_authority=True, allow_observation=False):
        if require_authority:
            _, _, actual = self._authorized(cursor, envelope.attempt_id, allow_observation=allow_observation)
        else:
            row = cursor.execute("SELECT envelope FROM m2_runs WHERE attempt_id=?", (envelope.attempt_id,)).fetchone()
            if row is None:
                raise BoundaryError("unknown integration attempt")
            actual = decode_envelope(row["envelope"])
        if actual != envelope or (profile is not None and (profile.identity != actual.policy_digest or profile.repository_id != actual.repository_id)):
            raise BoundaryError("integration envelope/profile does not match the admitted subject")
        return actual

    def reserve_simulated(self, task_id, profile, *, base_sha):
        """Exercise admission only. Native admission has no public enable path."""
        return self._reserve(task_id,profile,base_sha=base_sha)

    def reserve_supervised(self,envelope,profile):
        """One exact root-approved task, never promotion of a fake attempt."""
        from loopn.engineering.contracts import require_native_execution
        require_native_execution('job_launch',envelope=envelope)
        return self._reserve(envelope.task_id,profile,base_sha=envelope.base_sha,supervised=envelope)

    def _reserve(self,task_id,profile, *, base_sha,supervised=None):
        c = self.controller
        object_id(base_sha)
        with c.tx() as cursor:
            task = cursor.execute("""SELECT t.*,p.project_id,p.hash AS phase_hash,p.policy_hash,
                    p.manifest,p.state AS phase_state,p.authorized_until,pr.repository_id,
                    pr.policy_hash AS current_policy
                FROM tasks t JOIN phases p ON p.id=t.phase_id
                JOIN projects pr ON pr.id=p.project_id WHERE t.id=?""", (task_id,)).fetchone()
            if (task is None or task["kind"] not in ("code", "investigation")
                    or task["state"] != "QUEUED" or task["phase_state"] != "APPROVED"
                    or task["authorized_until"] is None or c.clock() >= task["authorized_until"]
                    or task["policy_hash"] != task["current_policy"]
                    or task["current_policy"] != profile.identity
                    or task["repository_id"] != profile.repository_id):
                raise BoundaryError("task/profile is unapproved, stale or not executable")
            if cursor.execute("SELECT 1 FROM m2_slot").fetchone() or cursor.execute(
                    "SELECT 1 FROM m2_jobs WHERE state!='CLOSED'").fetchone() or cursor.execute(
                    "SELECT 1 FROM tasks WHERE state IN ('ACTIVE','STOPPING','AWAITING_MERGE','AWAITING_DECISION')").fetchone():
                raise BusyController("one admitted task globally, including review and decision waits")
            if c.repository_locked(cursor, task["repository_id"]):
                raise BusyController("repository is locked by a retained lease")
            for predecessor in json.loads(task["dependencies"]):
                row = cursor.execute("SELECT state FROM tasks WHERE phase_id=? AND local_id=?", (task["phase_id"], predecessor)).fetchone()
                if row is None or row["state"] != "COMPLETED":
                    raise BoundaryError("dependency is not complete")
            manifest = json.loads(task["manifest"])
            limits = manifest["limits"]
            if set(limits) != {"max_attempts", "runtime_seconds"}:
                raise BoundaryError("unsupported phase limit fields require policy review")
            allowed_paths = profile.task_paths(phase_paths(manifest["scope"])).allowed
            if cursor.execute("SELECT COUNT(*) FROM attempts WHERE task_id=?", (task_id,)).fetchone()[0] >= limits["max_attempts"]:
                raise BoundaryError("authorized attempt budget exhausted")
            ident = secrets.token_hex(16) if supervised is None else supervised.attempt_id
            envelope = Envelope(task["project_id"], task["repository_id"], task_id, ident,
                                task["phase_hash"], task["current_policy"], base_sha,
                                c.generation, task["kind"], limits["runtime_seconds"], allowed_paths)
            if supervised is not None and envelope!=supervised: raise BoundaryError('supervised phase/task differs from reviewed subject')
            cursor.execute("INSERT INTO attempts VALUES(?,?,?,?,?,?)", (ident, task_id, c.generation, "RUNNING", c.clock(), None))
            cursor.execute("INSERT INTO m2_runs VALUES(?,?,?,?,?)", (ident, encode(envelope.__dict__), profile.identity, "RESERVED",int(supervised is None)))
            cursor.execute("INSERT INTO m2_slot VALUES(1,?)", (task_id,))
            cursor.execute("UPDATE tasks SET state='ACTIVE' WHERE id=?", (task_id,))
            c.event(cursor, "attempt", ident, "m2_simulated_reserved" if supervised is None else "m2_supervised_reserved", {"generation": c.generation})
        return envelope

    def bind_lease(self, cursor, lease, profile, *, base_sha):
        """Journal the mock run of a lease just claimed in the caller's transaction.

        Revised leases never use the legacy global slot and never create native runs: the run is
        simulated, so reconciliation can only ever be satisfied by mock quiescence.
        """
        c = self.controller
        object_id(base_sha)
        task = cursor.execute("""SELECT t.*,p.project_id,p.hash AS phase_hash,p.manifest,pr.repository_id,
                pr.policy_hash AS current_policy
            FROM tasks t JOIN phases p ON p.id=t.phase_id JOIN projects pr ON pr.id=p.project_id
            WHERE t.id=?""", (lease["task_id"],)).fetchone()
        if (task is None or task["kind"] not in ("code", "investigation")
                or task["current_policy"] != profile.identity or task["repository_id"] != profile.repository_id):
            raise BoundaryError("task/profile is not executable under a revised lease")
        manifest = json.loads(task["manifest"])
        limits = manifest["limits"]
        if set(limits) != {"max_attempts", "runtime_seconds"}:
            raise BoundaryError("unsupported phase limit fields require policy review")
        allowed_paths = profile.task_paths(phase_paths(manifest["scope"])).allowed
        envelope = Envelope(task["project_id"], task["repository_id"], lease["task_id"], lease["attempt_id"],
                            task["phase_hash"], task["current_policy"], base_sha, c.generation, task["kind"],
                            limits["runtime_seconds"], allowed_paths)
        cursor.execute("INSERT INTO m2_runs VALUES(?,?,?,?,?)",
                       (lease["attempt_id"], encode(envelope.__dict__), profile.identity, "RESERVED", 1))
        return envelope

    def bind_publication(self, envelope, profile):
        c = self.controller
        with c.tx() as cursor:
            self._bound(cursor, envelope, profile)
            expected = (profile.repository_id, profile.branch(envelope.task_id))
            row = cursor.execute("SELECT * FROM m2_publications WHERE task_id=?", (envelope.task_id,)).fetchone()
            if row is not None and (row["repository_id"], row["branch"]) != expected:
                raise BoundaryError("publication lineage identity conflict")
            cursor.execute("INSERT OR IGNORE INTO m2_publications(task_id,repository_id,branch) VALUES(?,?,?)", (envelope.task_id, *expected))
            return expected[1]

    def require_authority(self, envelope, profile):
        with self.controller.tx() as cursor:
            self._bound(cursor, envelope, profile)

    def intent(self, envelope, profile, kind, request, *, lease=None):
        if kind not in KINDS:
            raise BoundaryError("unsupported publication operation")
        c = self.controller
        self._sweep(envelope.attempt_id)
        key = fingerprint({"repository": profile.repository_id, "task": envelope.task_id, "kind": kind, "request": request})
        with c.tx() as cursor:
            self._bound(cursor, envelope, profile)
            self._gate(cursor, envelope.attempt_id, lease)
            previous = cursor.execute("SELECT * FROM operations WHERE idem_key=?", (key,)).fetchone()
            if previous is not None:
                if previous["input_hash"] != fingerprint(request):
                    raise BoundaryError("publication idempotency conflict")
                return previous["id"]
            ident = secrets.token_hex(16)
            cursor.execute("INSERT INTO operations VALUES(?,?,?,?,?,?,NULL)",
                           (ident, envelope.attempt_id, key, kind, fingerprint(request), "INTENT"))
            cursor.execute("INSERT INTO m2_requests VALUES(?,?,NULL)", (ident, encode(request)))
            cursor.execute("INSERT INTO outbox VALUES(?,?,?)", (secrets.token_hex(16), ident, "PENDING"))
            c.event(cursor, "operation", ident, "m2_intent", {"kind": kind})
        return ident

    def plan(self, envelope, profile, candidate, public_summary, *, observed_head, lease=None):
        c = self.controller
        self._sweep(envelope.attempt_id)
        with c.tx() as cursor:
            self._bound(cursor, envelope, profile)
            self._gate(cursor, envelope.attempt_id, lease)
            row = cursor.execute("SELECT * FROM m2_plans WHERE attempt_id=?", (envelope.attempt_id,)).fetchone()
            if row is not None:
                if (row["candidate_hash"], row["tree_sha"], row["public_summary"]) != (candidate.identity, candidate.frozen.tree_sha, public_summary):
                    raise BoundaryError("publication plan changed after it was journaled")
                return dict(row)
            lineage = cursor.execute("SELECT head_sha FROM m2_publications WHERE task_id=?", (envelope.task_id,)).fetchone()
            if lineage is None or observed_head != lineage["head_sha"]:
                raise BoundaryError("untracked or conflicting task branch must be reconciled")
            parent = lineage["head_sha"] or envelope.base_sha
            cursor.execute("INSERT INTO m2_plans VALUES(?,?,?,?,?)", (envelope.attempt_id, candidate.identity, candidate.frozen.tree_sha, parent, public_summary))
            c.lifecycle_stage(cursor, envelope.attempt_id, "PUBLISHING")
            c.event(cursor, "attempt", envelope.attempt_id, "m2_publication_planned", {"candidate": candidate.identity})
            return {"attempt_id": envelope.attempt_id, "candidate_hash": candidate.identity,
                    "tree_sha": candidate.frozen.tree_sha, "parent_sha": parent, "public_summary": public_summary}

    def pending(self, envelope):
        with self.controller.tx() as cursor:
            self._bound(cursor, envelope, require_authority=False)
            return [self.operation(row[0]) for row in cursor.execute(
                "SELECT o.id FROM operations o JOIN m2_requests r ON r.operation_id=o.id WHERE o.attempt_id=? ORDER BY o.rowid", (envelope.attempt_id,)).fetchall()]

    def block(self, envelope):
        c = self.controller
        with c.tx() as cursor:
            self._bound(cursor, envelope, require_authority=False)
            unknown = cursor.execute("SELECT 1 FROM operations WHERE attempt_id=? AND state='UNKNOWN'", (envelope.attempt_id,)).fetchone()
            cursor.execute("UPDATE m2_runs SET stage=? WHERE attempt_id=? AND stage!='CANCELLED'", ("OUTCOME_UNKNOWN" if unknown else "BLOCKED", envelope.attempt_id))
            cursor.execute("UPDATE tasks SET state='BLOCKED' WHERE id=? AND state IN ('ACTIVE','AWAITING_MERGE')", (envelope.task_id,))
            c.event(cursor, "attempt", envelope.attempt_id, "m2_blocked_for_reconciliation", {})

    def operation(self, ident):
        row = self.controller.db.execute("""SELECT o.*,r.request,r.dispatch_generation,b.state AS dispatch_state
            FROM operations o JOIN m2_requests r ON r.operation_id=o.id
            JOIN outbox b ON b.operation_id=o.id WHERE o.id=?""", (ident,)).fetchone()
        if row is None:
            raise BoundaryError("unknown integration operation")
        if fingerprint(json.loads(row["request"])) != row["input_hash"]:
            raise BoundaryError("integration request digest mismatch")
        return dict(row)

    def begin_dispatch(self, ident, *, lease=None):
        """Start one dispatch. Leased attempts need ``lease=(worker_id, fence)`` current lease authority."""
        c = self.controller
        attempt_id = self.operation(ident)["attempt_id"]
        with c.tx() as cursor:
            leased = c.attempt_leased(cursor, attempt_id)
        if leased and c.lifecycle_active():
            try:
                c.expire_leases(attempt_id)  # fail-stop a due lease durably before judging this call
            except Conflict as exc:
                raise BoundaryError(f"lease lifecycle unavailable: {exc}") from exc
        with c.tx() as cursor:
            row = self.operation(ident)
            if leased != (lease is not None):
                raise BoundaryError("lease credentials are required exactly for leased attempts")
            if leased:
                try:
                    c.authorize_lease(cursor, attempt_id, *lease)
                except (Conflict, ValueError) as exc:
                    raise BoundaryError(f"lease authority rejected: {exc}") from exc
            self._authorized(cursor, row["attempt_id"])
            if row["state"] != "INTENT" or row["dispatch_state"] != "PENDING" or row["dispatch_generation"] is not None:
                raise BoundaryError("unknown or previously dispatched operation must be reconciled")
            cursor.execute("UPDATE m2_requests SET dispatch_generation=? WHERE operation_id=?", (c.generation, ident))
            cursor.execute("UPDATE outbox SET state='DISPATCHING' WHERE operation_id=?", (ident,))
            c.event(cursor, "operation", ident, "m2_dispatch_started", {})

    def unknown(self, ident):
        self.controller.uncertain(ident)

    def confirm(self, ident, external_ref):
        # Called by the trusted read-back reconciler, not agent data. Recovery
        # observations remain legal after cancellation/expiry; new writes do not.
        if not isinstance(external_ref, str) or not external_ref or len(external_ref) > 128:
            raise BoundaryError("bounded external identity required")
        c = self.controller
        with c.tx() as cursor:
            row = self.operation(ident)
            if row["state"] == "CONFIRMED" and row["external_ref"] != external_ref:
                raise BoundaryError("conflicting publication observation")
            cursor.execute("UPDATE operations SET state='CONFIRMED',external_ref=? WHERE id=?", (external_ref, ident))
            cursor.execute("UPDATE outbox SET state='ACKNOWLEDGED' WHERE operation_id=?", (ident,))
            c.event(cursor, "operation", ident, "m2_observed", {})

    def remember(self, envelope, *, head_sha, pr_number=None, lease=None):
        object_id(head_sha)
        c = self.controller
        self._sweep(envelope.attempt_id)
        with c.tx() as cursor:
            self._bound(cursor, envelope, require_authority=False)
            self._gate(cursor, envelope.attempt_id, lease)
            row = cursor.execute("SELECT * FROM m2_publications WHERE task_id=?", (envelope.task_id,)).fetchone()
            if row is None or row["repository_id"] != envelope.repository_id:
                raise BoundaryError("missing publication lineage")
            if pr_number is not None and (type(pr_number) is not int or pr_number <= 0 or row["pr_number"] not in (None, pr_number)):
                raise BoundaryError("conflicting PR identity")
            cursor.execute("UPDATE m2_publications SET head_sha=?,pr_number=COALESCE(?,pr_number) WHERE task_id=?",
                           (head_sha, pr_number, envelope.task_id))
            if pr_number is not None:
                c.lifecycle_stage(cursor, envelope.attempt_id, "WAITING_CI", only_from="PUBLISHING")

    def review_ready(self, envelope, profile, snapshot, *, lease=None):
        from loopn.engineering.ci import PRRevision, evaluate_ci
        from loopn.engineering.contracts import require_native_execution
        if snapshot.simulated is not True:
            require_native_execution()
        c = self.controller
        self._sweep(envelope.attempt_id)
        with c.tx() as cursor:
            self._bound(cursor, envelope, profile, allow_observation=True)
            self._gate(cursor, envelope.attempt_id, lease)
            publication = cursor.execute("SELECT * FROM m2_publications WHERE task_id=?", (envelope.task_id,)).fetchone()
            run = cursor.execute('SELECT simulated FROM m2_runs WHERE attempt_id=?', (envelope.attempt_id,)).fetchone()
            if (publication is None or type(snapshot.simulated) is not bool or snapshot.simulated != bool(run[0])
                    or cursor.execute("SELECT 1 FROM operations WHERE attempt_id=? AND state!='CONFIRMED'", (envelope.attempt_id,)).fetchone()):
                raise BoundaryError("publication or exact-revision CI is not ready")
            revision = PRRevision(envelope.repository_id, publication["pr_number"], publication["head_sha"], envelope.base_sha)
            receipt = evaluate_ci(revision, profile.ci, snapshot, now=c.clock())
            cursor.execute("INSERT OR REPLACE INTO m2_ci_receipts VALUES(?,?)", (envelope.attempt_id, encode({**receipt.__dict__, "revision": receipt.revision.__dict__})))
            c.lifecycle_stage(cursor, envelope.attempt_id, "REVIEW_READY")
            cursor.execute("UPDATE attempts SET state='REVIEW_READY',ended=? WHERE id=?", (c.clock(), envelope.attempt_id))
            cursor.execute("UPDATE tasks SET state='AWAITING_MERGE' WHERE id=?", (envelope.task_id,))
            c.event(cursor, "attempt", envelope.attempt_id,
                    "m2_simulated_review_ready" if snapshot.simulated else "m2_native_review_ready", {"ci_receipt": receipt.identity})
            # m2_slot is deliberately retained throughout the human merge wait.
        return receipt

    def wait_ci(self, envelope, *, lease=None):
        """Invalidate readiness after a transient read/CI failure; no code retry."""
        c = self.controller
        self._sweep(envelope.attempt_id)
        with c.tx() as cursor:
            self._bound(cursor, envelope, require_authority=False)
            self._gate(cursor, envelope.attempt_id, lease)
            task = cursor.execute("SELECT state FROM tasks WHERE id=?", (envelope.task_id,)).fetchone()
            if envelope.generation != c.generation or task["state"] not in ("ACTIVE", "AWAITING_MERGE"):
                return
            if cursor.execute("SELECT 1 FROM operations WHERE attempt_id=? AND state='UNKNOWN'", (envelope.attempt_id,)).fetchone():
                return
            c.lifecycle_stage(cursor, envelope.attempt_id, "WAITING_CI")
            cursor.execute("UPDATE attempts SET state='WAITING_CI' WHERE id=?", (envelope.attempt_id,))
            cursor.execute("UPDATE tasks SET state='ACTIVE' WHERE id=?", (envelope.task_id,))
            c.event(cursor, "attempt", envelope.attempt_id, "m2_ci_observation_not_ready", {})

    def current_readiness(self, envelope, profile):
        """A historical READY event/receipt is never a current green verdict."""
        c = self.controller
        with c.tx() as cursor:
            self._bound(cursor, envelope, profile, require_authority=False)
            row = cursor.execute("SELECT r.stage,c.document FROM m2_runs r LEFT JOIN m2_ci_receipts c ON c.attempt_id=r.attempt_id WHERE r.attempt_id=?", (envelope.attempt_id,)).fetchone()
            if row["stage"] != "REVIEW_READY" or row["document"] is None:
                return None
            try:
                self._authorized(cursor, envelope.attempt_id, allow_observation=True)
            except BoundaryError:
                return None
            data = json.loads(row["document"])
            if data["policy_digest"] != profile.ci.identity or not 0 <= c.clock() - data["fetched_at"] <= profile.ci.max_age_seconds:
                return None
            return data

    def settle_simulated_cancel(self, envelope):
        c = self.controller
        with c.tx() as cursor:
            self._bound(cursor, envelope, require_authority=False)
            row = cursor.execute("SELECT t.state,r.simulated FROM tasks t JOIN attempts a ON a.task_id=t.id JOIN m2_runs r ON r.attempt_id=a.id WHERE a.id=?", (envelope.attempt_id,)).fetchone()
            if row is None or row["simulated"] != 1 or row["state"] not in ("STOPPING", "CANCELLED"):
                raise BoundaryError("matching simulated cancellation required")
            if cursor.execute("SELECT 1 FROM operations WHERE attempt_id=? AND state NOT IN ('CONFIRMED','NOT_SENT')", (envelope.attempt_id,)).fetchone():
                raise BoundaryError("cancellation still has an unknown remote outcome")
            if cursor.execute("SELECT 1 FROM m2_jobs WHERE attempt_id=? AND state!='CLOSED'", (envelope.attempt_id,)).fetchone():
                raise BoundaryError("owned jobs must be reconciled before cancellation releases the slot")
            if cursor.execute("SELECT 1 FROM m2_agents WHERE attempt_id=? AND state NOT IN ('CANCELLED','READY','FAILED','DECISION_REQUIRED')", (envelope.attempt_id,)).fetchone():
                raise BoundaryError('owned agent/relay must be drained before cancellation releases the slot')
            cursor.execute("UPDATE tasks SET state='CANCELLED' WHERE id=?", (envelope.task_id,))
            cursor.execute("UPDATE attempts SET state='CANCELLED',ended=? WHERE id=?", (c.clock(), envelope.attempt_id))
            cursor.execute("UPDATE m2_runs SET stage='CANCELLED' WHERE attempt_id=?", (envelope.attempt_id,))
            cursor.execute("DELETE FROM m2_slot WHERE task_id=?", (envelope.task_id,))
            c.event(cursor, "task", envelope.task_id, "m2_simulated_cancel_settled", {})

    def abort_prepared(self, ident):
        """Cancel only a proven never-dispatched intent in this live generation."""
        c = self.controller
        with c.tx() as cursor:
            row = self.operation(ident)
            binding = cursor.execute("SELECT a.generation,t.state FROM attempts a JOIN tasks t ON t.id=a.task_id WHERE a.id=?", (row["attempt_id"],)).fetchone()
            if (binding is None or binding["generation"] != c.generation or binding["state"] not in ("STOPPING", "CANCELLED")
                    or row["state"] != "INTENT" or row["dispatch_state"] != "PENDING" or row["dispatch_generation"] is not None):
                raise BoundaryError("operation is not proven never-dispatched in this generation")
            cursor.execute("UPDATE operations SET state='NOT_SENT' WHERE id=?", (ident,))
            cursor.execute("UPDATE outbox SET state='ACKNOWLEDGED' WHERE operation_id=?", (ident,))
            c.event(cursor, "operation", ident, "m2_cancelled_before_dispatch", {})

    def merge_record(self, task_id):
        row = self.controller.db.execute("SELECT * FROM m2_merges WHERE task_id=?", (task_id,)).fetchone()
        return None if row is None else dict(row)

    def merge_subject(self, envelope, profile, *, simulated):
        """Durable lineage an owner merge must match, or the recorded merge if already complete."""
        with self.controller.tx() as cursor:
            self._bound(cursor, envelope, profile, require_authority=False)
            done = cursor.execute("SELECT * FROM m2_merges WHERE task_id=?", (envelope.task_id,)).fetchone()
            if done is not None:
                return {"recorded": dict(done)}
            return self._merge_lineage(cursor, envelope, profile, simulated)

    def merge_observable(self, envelope, profile):
        """True when the run previously reached merge readiness (a CI receipt exists) and is awaiting or re-waiting CI."""
        with self.controller.tx() as cursor:
            self._bound(cursor, envelope, profile, require_authority=False)
            return cursor.execute("SELECT 1 FROM m2_ci_receipts WHERE attempt_id=?", (envelope.attempt_id,)).fetchone() is not None

    def _merge_lineage(self, cursor, envelope, profile, simulated):
        self._bound(cursor, envelope, profile, allow_observation=True)
        task = cursor.execute("SELECT state FROM tasks WHERE id=?", (envelope.task_id,)).fetchone()
        attempt = cursor.execute("SELECT state FROM attempts WHERE id=?", (envelope.attempt_id,)).fetchone()
        run = cursor.execute("SELECT stage,simulated FROM m2_runs WHERE attempt_id=?", (envelope.attempt_id,)).fetchone()
        pub = cursor.execute("SELECT * FROM m2_publications WHERE task_id=?", (envelope.task_id,)).fetchone()
        receipt = cursor.execute("SELECT 1 FROM m2_ci_receipts WHERE attempt_id=?", (envelope.attempt_id,)).fetchone()
        plan = cursor.execute("SELECT tree_sha FROM m2_plans WHERE attempt_id=?", (envelope.attempt_id,)).fetchone()
        slot = cursor.execute("SELECT task_id FROM m2_slot").fetchall()
        # A transient CI invalidation (WAITING_CI/ACTIVE) after a prior READY receipt must not hide an owner merge.
        ready = (task["state"], attempt["state"], run["stage"]) == ("AWAITING_MERGE", "REVIEW_READY", "REVIEW_READY")
        rewait = (task["state"], attempt["state"], run["stage"]) == ("ACTIVE", "WAITING_CI", "WAITING_CI") and receipt is not None
        if (not (ready or rewait) or type(simulated) is not bool or bool(run["simulated"]) != simulated
                or pub is None or pub["pr_number"] is None or pub["head_sha"] is None or plan is None
                or pub["repository_id"] != profile.repository_id or pub["branch"] != profile.branch(envelope.task_id)
                or [x["task_id"] for x in slot] != [envelope.task_id]):
            raise BoundaryError("task is not awaiting merge with a durable matching publication lineage")
        return {"pr_number": pub["pr_number"], "head_sha": pub["head_sha"], "branch": pub["branch"],
                "verified_tree": plan["tree_sha"]}

    def complete_merge(self, envelope, profile, observation, *, simulated):
        """Atomically record an observed owner merge, complete the task and release only its slot."""
        c = self.controller
        with c.tx() as cursor:
            self._bound(cursor, envelope, profile, require_authority=False)
            done = cursor.execute("SELECT * FROM m2_merges WHERE task_id=?", (envelope.task_id,)).fetchone()
            if done is not None:
                if (done["pr_number"], done["head_sha"], done["merge_sha"], done["merged_tree"]) != (
                        observation.number, observation.head_sha, observation.merge_sha, observation.merged_tree):
                    raise BoundaryError("conflicting merge observation for a completed task")
                return dict(done)
            lineage = self._merge_lineage(cursor, envelope, profile, simulated)
            if (lineage["pr_number"], lineage["head_sha"]) != (observation.number, observation.head_sha):
                raise BoundaryError("merge observation differs from the published lineage")
            attempt = envelope.attempt_id
            if (cursor.execute("SELECT 1 FROM operations WHERE attempt_id=? AND state NOT IN ('CONFIRMED','NOT_SENT')", (attempt,)).fetchone()
                    or cursor.execute("SELECT 1 FROM m2_jobs WHERE attempt_id=? AND state!='CLOSED'", (attempt,)).fetchone()
                    or cursor.execute("""SELECT 1 FROM m2_job_operations o JOIN m2_jobs j ON j.id=o.job_id
                        WHERE j.attempt_id=? AND o.state IN ('DISPATCHING','UNKNOWN')""", (attempt,)).fetchone()
                    or cursor.execute("SELECT 1 FROM m2_agents WHERE attempt_id=? AND state NOT IN ('CANCELLED','READY','FAILED','DECISION_REQUIRED')", (attempt,)).fetchone()
                    or cursor.execute("SELECT 1 FROM m2_agent_operations WHERE attempt_id=? AND state IN ('DISPATCHING','UNKNOWN')", (attempt,)).fetchone()):
                raise UnresolvedWork("unresolved external operations or owned jobs remain")
            drift = int(observation.merged_tree != lineage["verified_tree"])
            cursor.execute("INSERT INTO m2_merges VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (envelope.task_id, attempt, profile.repository_id, lineage["branch"], observation.number,
                 observation.head_sha, profile.base_ref, observation.merge_sha, lineage["verified_tree"],
                 observation.merged_tree, drift, c.clock()))
            if (cursor.execute("UPDATE tasks SET state='COMPLETED' WHERE id=? AND state IN ('AWAITING_MERGE','ACTIVE')", (envelope.task_id,)).rowcount != 1
                    or cursor.execute("UPDATE attempts SET state='COMPLETED' WHERE id=? AND state IN ('REVIEW_READY','WAITING_CI')", (attempt,)).rowcount != 1
                    or cursor.execute("UPDATE m2_runs SET stage='COMPLETED' WHERE attempt_id=? AND stage IN ('REVIEW_READY','WAITING_CI')", (attempt,)).rowcount != 1
                    or cursor.execute("DELETE FROM m2_slot WHERE task_id=?", (envelope.task_id,)).rowcount != 1):
                raise BoundaryError("completion did not match exactly one task, attempt, run and slot")
            c.event(cursor, "task", envelope.task_id, "m2_merge_completed",
                    {"merge_sha": observation.merge_sha, "merged_with_drift": bool(drift)})
            return dict(cursor.execute("SELECT * FROM m2_merges WHERE task_id=?", (envelope.task_id,)).fetchone())

    def block_unmerged(self, envelope, profile, observation, *, simulated):
        """A confirmed closed-unmerged PR blocks the task; the slot stays and dependents stay locked."""
        c = self.controller
        with c.tx() as cursor:
            self._bound(cursor, envelope, profile, require_authority=False)
            task = cursor.execute("SELECT state FROM tasks WHERE id=?", (envelope.task_id,)).fetchone()
            if task["state"] == "BLOCKED":
                return False
            lineage = self._merge_lineage(cursor, envelope, profile, simulated)
            if (lineage["pr_number"], lineage["head_sha"]) != (observation.number, observation.head_sha):
                raise BoundaryError("closed observation differs from the published lineage")
            cursor.execute("UPDATE tasks SET state='BLOCKED' WHERE id=? AND state IN ('AWAITING_MERGE','ACTIVE')", (envelope.task_id,))
            cursor.execute("UPDATE m2_runs SET stage='BLOCKED' WHERE attempt_id=?", (envelope.attempt_id,))
            c.event(cursor, "task", envelope.task_id, "m2_pr_closed_unmerged", {"pr_number": observation.number})
            return True
