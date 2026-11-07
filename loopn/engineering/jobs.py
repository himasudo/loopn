"""Durable owned-container lifecycle on the exclusive M1/M2 controller.

Create/start are single-dispatch operations. Recovery observes recorded exact
identities; it never launches/restarts a job. Stop/remove can be retried only
after fresh ownership inspection and always use a full container ID. Container
absence alone grants no native descendant-stop or execution authority.
"""
import secrets

from loopn import BusyController
from loopn.store import encode, fingerprint
from .contracts import BoundaryError, StopObservation, opaque_id, require_native_execution
from .podman import BackendError, JobPlan, OfflineJobPolicy, OwnershipError, PodmanBackend, decode_plan
from .profile import RepositoryProfile
from .verification import verification_source
from .workspace import Candidate, gate_change


class OwnedJobs:
    def __init__(self, journal, backend=None):
        self.journal = journal
        self.controller = journal.controller
        self.backend = backend if backend is not None else PodmanBackend()
        if not isinstance(self.backend, PodmanBackend):
            raise BoundaryError("typed container backend required")

    def _job(self, cursor, ident):
        opaque_id(ident)
        row = cursor.execute("SELECT * FROM m2_jobs WHERE id=?", (ident,)).fetchone()
        if row is None:
            raise BoundaryError("unknown owned job")
        plan = decode_plan(row["document"])
        if (row["plan_hash"] != plan.identity or row["attempt_id"] != plan.envelope.attempt_id
                or row["ordinal"] != plan.ordinal or plan.simulated != self.backend.simulated):
            raise BoundaryError("stored job subject or backend provenance mismatch")
        self.journal._bound(cursor, plan.envelope, require_authority=False)
        run = cursor.execute("SELECT simulated FROM m2_runs WHERE attempt_id=?", (plan.envelope.attempt_id,)).fetchone()
        if bool(run["simulated"]) != plan.simulated:
            raise BoundaryError("job provenance differs from the admitted attempt")
        return row, plan

    def status(self, ident):
        with self.controller.tx() as cursor:
            row, plan = self._job(cursor, ident)
            return self._status(row, plan)

    @staticmethod
    def _status(row, plan):
        # Raw plan paths/argv, Podman inspection/environment and errors are
        # never emitted as events or returned in this status surface.
        return {"id": row["id"], "state": row["state"], "tree_sha": plan.tree_sha,
                "plan_digest": plan.identity, "exit_code": row["exit_code"],
                "deadline": row["deadline"], "simulated": plan.simulated}

    def prepare(self, candidate, profile, policy, *, ordinal=0):
        if self.backend.simulated is not True:
            require_native_execution()
        if (not isinstance(candidate, Candidate) or not isinstance(profile, RepositoryProfile)
                or not isinstance(policy, OfflineJobPolicy)
                or type(candidate.simulated) is not bool or candidate.simulated != self.backend.simulated
                or profile.job_policy_digest != policy.identity
                or type(ordinal) is not int or not 0 <= ordinal < len(profile.verification.schedule)):
            raise BoundaryError("matching admitted offline job policy and candidate required")
        if hasattr(self.backend, "binding") and profile.worker_binding_digest != self.backend.binding.identity:
            raise BoundaryError("worker identity/channel differs from the approved repository policy")
        if profile.cgroup_policy_digest is not None and not hasattr(self.backend, 'drain'):
            raise BoundaryError('the approved job requires a worker cgroup cleanup authority')
        if candidate.changed_paths != profile.gate(candidate):
            raise BoundaryError("candidate change identity differs from the frozen source")
        source = verification_source(candidate, profile.verification)
        plan = JobPlan(candidate.envelope, profile.identity, policy, ordinal, source.tree_sha,
                       profile.verification.image_digest, profile.verification.schedule[ordinal],
                       min(candidate.envelope.runtime_seconds, profile.verification.runtime_seconds), candidate.simulated)
        c = self.controller
        with c.tx() as cursor:
            self.journal._bound(cursor, candidate.envelope, profile)
            agent = cursor.execute('SELECT state FROM m2_agents WHERE attempt_id=?', (candidate.envelope.attempt_id,)).fetchone()
            if agent is not None and agent['state'] != 'READY':
                raise BoundaryError('independent verification cannot overlap an unreturned agent/relay')
            if candidate.policy.allowed != candidate.envelope.allowed_paths:
                raise BoundaryError("candidate paths differ from the frozen phase")
            run = cursor.execute("SELECT simulated FROM m2_runs WHERE attempt_id=?", (plan.envelope.attempt_id,)).fetchone()
            if bool(run["simulated"]) != plan.simulated:
                raise BoundaryError("job provenance differs from the admitted attempt")
            previous = cursor.execute("SELECT id,plan_hash FROM m2_jobs WHERE attempt_id=? AND ordinal=?",
                                      (plan.envelope.attempt_id, ordinal)).fetchone()
            if previous is not None:
                if previous["plan_hash"] != plan.identity:
                    raise BoundaryError("job plan changed after reservation")
                self._job(cursor, previous["id"])
                return previous["id"]
            if cursor.execute("SELECT 1 FROM m2_jobs WHERE state!='CLOSED'").fetchone():
                raise BusyController("an owned job still requires cleanup or reconciliation")
            prior = cursor.execute("SELECT ordinal,state,exit_code FROM m2_jobs WHERE attempt_id=? ORDER BY ordinal",
                                   (plan.envelope.attempt_id,)).fetchall()
            if ordinal and (len(prior) != ordinal or any(
                    row["ordinal"] != index or row["state"] != "CLOSED" or row["exit_code"] != 0
                    for index, row in enumerate(prior))):
                raise BoundaryError("earlier verification commands have not completed successfully")
            attempt = cursor.execute("SELECT started FROM attempts WHERE id=?", (plan.envelope.attempt_id,)).fetchone()
            now = c.clock()
            grant = cursor.execute('SELECT p.authorized_until FROM tasks t JOIN phases p ON p.id=t.phase_id WHERE t.id=?',
                                   (plan.envelope.task_id,)).fetchone()
            deadline = min(attempt["started"] + plan.envelope.runtime_seconds, now + profile.verification.runtime_seconds,
                           grant['authorized_until'])
            if now < attempt["started"] or now >= deadline:
                raise BoundaryError("job clock/budget requires reconciliation")
            ident = secrets.token_hex(16)
            cursor.execute("INSERT INTO m2_jobs VALUES(?,?,?,?,?,'PLANNED',NULL,NULL,?,?)",
                           (ident, plan.envelope.attempt_id, ordinal, plan.identity, encode(plan.document), now, deadline))
            if profile.cgroup_policy_digest is not None:
                cursor.execute('INSERT INTO m2_cgroup_jobs VALUES(?,?)', (ident, profile.cgroup_policy_digest))
            c.event(cursor, "job", ident, "m2_job_prepared", {"plan": plan.identity, "simulated": plan.simulated})
            return ident

    def _begin(self, ident, kind):
        if kind not in ("CREATE", "START", "STOP", "REMOVE"):
            raise BoundaryError("unsupported owned job operation")
        c = self.controller
        with c.tx() as cursor:
            row, plan = self._job(cursor, ident)
            if row["state"] in ("CLOSED", "CONFLICT"):
                raise BoundaryError("closed or conflicting job cannot dispatch")
            if kind in ("CREATE", "START"):
                self.journal._bound(cursor, plan.envelope)
                if (c.clock() < row["created"] or c.clock() >= row["deadline"]
                        or cursor.execute("SELECT 1 FROM m2_job_operations WHERE job_id=? AND kind=?", (ident, kind)).fetchone()):
                    raise BoundaryError("expired, stale-clock or previously dispatched job cannot run")
            required = {"CREATE": "PLANNED", "START": "CREATED", "STOP": "RUNNING"}
            if kind in required and row["state"] != required[kind]:
                raise BoundaryError("illegal owned job operation transition")
            if kind == "START" and not cursor.execute(
                    "SELECT 1 FROM m2_job_operations WHERE job_id=? AND kind='CREATE' AND state='OBSERVED'", (ident,)).fetchone():
                raise BoundaryError("container creation must be observed before start")
            if kind == "REMOVE" and row["state"] not in ("CREATED", "EXITED"):
                raise BoundaryError("only observed nonrunning containers may be removed")
            if kind != "CREATE" and row["container_id"] is None:
                raise BoundaryError("recorded full container identity required")
            operation = secrets.token_hex(16)
            cursor.execute("INSERT INTO m2_job_operations VALUES(?,?,?,'DISPATCHING',?)", (operation, ident, kind, c.generation))
            state = {"CREATE": "CREATING", "START": "STARTING", "STOP": "STOPPING", "REMOVE": "REMOVING"}[kind]
            cursor.execute("UPDATE m2_jobs SET state=? WHERE id=?", (state, ident))
            c.event(cursor, "job", ident, "m2_job_dispatch", {"operation": operation, "kind": kind})
            return operation, plan, row["container_id"]

    def _operation_result(self, ident, operation, *, known):
        c = self.controller
        with c.tx() as cursor:
            self._job(cursor, ident)
            cursor.execute("UPDATE m2_job_operations SET state=? WHERE id=? AND job_id=?",
                           ("OBSERVED" if known else "UNKNOWN", operation, ident))
            if not known:
                cursor.execute("UPDATE m2_jobs SET state='UNKNOWN' WHERE id=? AND state NOT IN ('CLOSED','CONFLICT')", (ident,))
            c.event(cursor, "job", ident, "m2_job_operation_observed" if known else "m2_job_outcome_unknown", {"operation": operation})

    def _failed(self, ident, operation, error):
        self._operation_result(ident, operation, known=False)
        if isinstance(error, OwnershipError):
            with self.controller.tx() as cursor:
                self._job(cursor, ident)
                cursor.execute("UPDATE m2_jobs SET state='CONFLICT' WHERE id=? AND state!='CLOSED'", (ident,))
                self.controller.event(cursor, "job", ident, "m2_job_identity_conflict", {})

    def _observe(self, ident, observation):
        c = self.controller
        with c.tx() as cursor:
            row, plan = self._job(cursor, ident)
            if row["state"] in ("CLOSED", "CONFLICT"):
                return
            created = cursor.execute("SELECT id FROM m2_job_operations WHERE job_id=? AND kind='CREATE'", (ident,)).fetchone()
            started = cursor.execute("SELECT id FROM m2_job_operations WHERE job_id=? AND kind='START'", (ident,)).fetchone()
            if observation is None:
                # An unknown create can still complete late. Absence of a name
                # is never proof that it was not dispatched or cannot appear.
                state = "REMOVED" if row["container_id"] is not None else "UNKNOWN" if created else "PLANNED"
                cursor.execute("UPDATE m2_jobs SET state=? WHERE id=?", (state, ident))
            else:
                if created is None or row["container_id"] not in (None, observation.ident):
                    raise OwnershipError("untracked or conflicting container cannot be adopted")
                state = ("CREATED" if observation.state in ("created", "configured") else
                         "RUNNING" if observation.state in ("running", "paused") else
                         "REMOVING" if observation.state == "removing" else "EXITED")
                cursor.execute("UPDATE m2_jobs SET state=?,container_id=?,exit_code=? WHERE id=?",
                               (state, observation.ident, observation.exit_code if started else None, ident))
                # A matching concrete container resolves create loss. No start
                # is implied or performed by this observation.
                cursor.execute("UPDATE m2_job_operations SET state='OBSERVED' WHERE job_id=? AND kind='CREATE'", (ident,))
            c.event(cursor, "job", ident, "m2_job_reconciled", {"state": state})

    def reconcile(self, ident):
        with self.controller.tx() as cursor:
            row, plan = self._job(cursor, ident)
            if row["state"] in ("CLOSED", "CONFLICT"):
                return self._status(row, plan)
            known_id = row["container_id"]
        try:
            observation = self.backend.inspect(ident, plan, known_id, deadline=row["deadline"])
            self._observe(ident, observation)
        except (BackendError, OwnershipError) as error:
            with self.controller.tx() as cursor:
                self._job(cursor, ident)
                cursor.execute("UPDATE m2_jobs SET state=? WHERE id=? AND state!='CLOSED'",
                               ("CONFLICT" if isinstance(error, OwnershipError) else "UNKNOWN", ident))
                self.controller.event(cursor, "job", ident, "m2_job_identity_conflict" if isinstance(error, OwnershipError)
                                      else "m2_job_observation_unavailable", {})
            raise
        return self.status(ident)

    def create(self, ident):
        operation, plan, _ = self._begin(ident, "CREATE")
        try:
            deadline = self.status(ident)["deadline"]
            cid = self.backend.create(ident, plan, operation=operation, deadline=deadline)
            observation = self.backend.inspect(ident, plan, cid, deadline=deadline)
            if observation is None:
                raise BackendError("created container identity not observed")
            self._observe(ident, observation)
        except BaseException as error:
            self._failed(ident, operation, error)
            raise
        self._operation_result(ident, operation, known=True)
        return self.status(ident)

    def start(self, ident):
        # Reinspect identity immediately before selecting a full-ID target.
        self.reconcile(ident)
        operation, plan, cid = self._begin(ident, "START")
        try:
            self.backend.start(cid, ident=ident, plan=plan, operation=operation, deadline=self.status(ident)["deadline"])
        except BaseException as error:
            self._failed(ident, operation, error)
            raise
        self._operation_result(ident, operation, known=True)
        return self.reconcile(ident)

    def cleanup(self, ident):
        self.reconcile(ident)
        if self.status(ident)["state"] == "PLANNED":
            self.abandon_planned(ident)
        for kind, states in (("STOP", ("RUNNING",)), ("REMOVE", ("CREATED", "EXITED"))):
            state = self.status(ident)["state"]
            if state in states:
                operation, plan, cid = self._begin(ident, kind)
                try:
                    (self.backend.stop if kind == "STOP" else self.backend.remove)(
                        cid, ident=ident, plan=plan, operation=operation, deadline=self.status(ident)["deadline"])
                except BaseException as error:
                    self._failed(ident, operation, error)
                    raise
                self._operation_result(ident, operation, known=True)
                self.reconcile(ident)
        with self.controller.tx() as cursor:
            row, plan = self._job(cursor, ident)
            group = cursor.execute('SELECT policy_hash FROM m2_cgroup_jobs WHERE job_id=?', (ident,)).fetchone()
            previous = cursor.execute('SELECT * FROM m2_job_stops WHERE job_id=?', (ident,)).fetchone()
            undispatched = not cursor.execute('SELECT 1 FROM m2_job_operations WHERE job_id=?', (ident,)).fetchone()
        if row['state'] == 'CLOSED' and undispatched and previous is None:
            return StopObservation(plan.envelope.attempt_id, plan.envelope.generation, True, plan.simulated)
        if group is not None:
            from .cgroups import CleanupReceipt
            from .codex import strict_json
            if previous is not None:
                data = strict_json(previous['document'])
                receipt = CleanupReceipt(**data)
                receipt.require(ident, plan, group[0])
                if fingerprint(data) != previous['receipt_hash'] or row['state'] != 'CLOSED':
                    raise BoundaryError('stored owned-descendant receipt is inconsistent')
            else:
                if row['state'] != 'REMOVED': raise BoundaryError('container cleanup remains unresolved before kernel closure')
                receipt = self.backend.drain(ident, plan, row['container_id'], deadline=row['deadline'])
                receipt.require(ident, plan, group[0])
                with self.controller.tx() as cursor:
                    current, _ = self._job(cursor, ident)
                    if current['state'] != 'REMOVED': raise BoundaryError('job changed before cgroup closure')
                    cursor.execute('INSERT INTO m2_job_stops VALUES(?,?,?)', (ident, encode(receipt.__dict__), fingerprint(receipt.__dict__)))
                    cursor.execute("UPDATE m2_jobs SET state='CLOSED' WHERE id=?", (ident,))
                    self.controller.event(cursor, 'job', ident, 'm2_owned_cgroup_cleanup_confirmed',
                                          {'receipt': fingerprint(receipt.__dict__), 'simulated': receipt.simulated})
            return StopObservation(plan.envelope.attempt_id, plan.envelope.generation, True, receipt.simulated)
        with self.controller.tx() as cursor:
            row, plan = self._job(cursor, ident)
            if plan.simulated is not True or self.backend.simulated is not True:
                raise BoundaryError("native cgroup descendant-stop proof is not enrolled")
            if row["state"] == "CLOSED":
                return StopObservation(plan.envelope.attempt_id, plan.envelope.generation, True, True)
            if row["state"] != "REMOVED":
                raise BoundaryError("owned container cleanup remains unresolved")
            cursor.execute("UPDATE m2_jobs SET state='CLOSED' WHERE id=?", (ident,))
            self.controller.event(cursor, "job", ident, "m2_simulated_job_cleanup_confirmed", {})
            return StopObservation(plan.envelope.attempt_id, plan.envelope.generation, True, True)

    def abandon_planned(self, ident):
        with self.controller.tx() as cursor:
            row, plan = self._job(cursor, ident)
            if (row["state"] != "PLANNED" or plan.envelope.generation != self.controller.generation
                    or cursor.execute("SELECT 1 FROM m2_job_operations WHERE job_id=?", (ident,)).fetchone()):
                raise BoundaryError("only a live-generation undispatched job can be abandoned")
            cursor.execute("UPDATE m2_jobs SET state='CLOSED' WHERE id=?", (ident,))
            self.controller.event(cursor, "job", ident, "m2_job_abandoned_before_dispatch", {})

    def stop_required(self, ident):
        with self.controller.tx() as cursor:
            row, plan = self._job(cursor, ident)
            if row["state"] == "CLOSED":
                return False
            try:
                self.journal._bound(cursor, plan.envelope)
            except BoundaryError:
                return True
            return self.controller.clock() < row["created"] or self.controller.clock() >= row["deadline"]
