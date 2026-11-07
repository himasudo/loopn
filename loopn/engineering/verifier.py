"""Independent worker verifier wired to source custody and the durable jobs.

advance() makes one bounded state transition, never sleeps or runs host source.
Native admission/dispatch/stop proof remain unavailable. Fixtures exercise the
same lifecycle with explicit simulated provenance, not trusted native evidence.
"""
from dataclasses import dataclass

from loopn.store import encode
from .codex import strict_json
from .contracts import BoundaryError, require_native_execution
from .handoff import decode_receipt
from .jobs import OwnedJobs
from .podman import container_id, decode_plan
from .verification import VerificationReceipt, verification_source
from .worker import WorkerBackend
from .workspace import gate_change


@dataclass(frozen=True)
class VerificationProgress:
    state: str
    job_id: str | None = None
    receipt: VerificationReceipt | None = None


def _evidence(cursor, journal, candidate, profile):
    """Check controller-owned job/source evidence, never an agent assertion."""
    envelope = candidate.envelope
    journal._bound(cursor, envelope, profile)
    if (candidate.frozen.policy != profile.source or candidate.baseline.policy != profile.source
            or candidate.policy.identity != profile.task_paths(envelope.allowed_paths).identity
            or candidate.changed_paths != profile.gate(candidate)):
        raise BoundaryError("verification candidate differs from the approved frozen subject")
    run = cursor.execute('SELECT simulated FROM m2_runs WHERE attempt_id=?', (envelope.attempt_id,)).fetchone()
    if type(candidate.simulated) is not bool or bool(run[0]) != candidate.simulated:
        raise BoundaryError("verification attempt provenance mismatch")
    acceptance_source = verification_source(candidate, profile.verification)
    rows = cursor.execute('SELECT * FROM m2_jobs WHERE attempt_id=? ORDER BY ordinal', (envelope.attempt_id,)).fetchall()
    if len(rows) != len(profile.verification.schedule):
        raise BoundaryError("complete independent command set has not finished")
    for ordinal, row in enumerate(rows):
        plan = decode_plan(row['document'])
        container_id(row['container_id'])
        if (row['ordinal'] != ordinal or row['plan_hash'] != plan.identity or plan.ordinal != ordinal
                or plan.envelope != envelope or plan.repository_policy != profile.identity
                or plan.tree_sha != acceptance_source.tree_sha or plan.simulated != candidate.simulated
                or plan.worker_policy.identity != profile.job_policy_digest
                or plan.command != profile.verification.schedule[ordinal]
                or plan.image_id != profile.verification.image_digest
                or plan.runtime_seconds != min(envelope.runtime_seconds, profile.verification.runtime_seconds)
                or row['state'] != 'CLOSED' or type(row['exit_code']) is not int or row['exit_code'] != 0):
            raise BoundaryError("independent job is failed, incomplete or for another source/profile")
        if journal.controller.clock() < row['created']:
            raise BoundaryError("verification clock moved behind the owned job record")
        for kind in ('CREATE', 'START'):
            operations = cursor.execute('SELECT state FROM m2_job_operations WHERE job_id=? AND kind=?', (row['id'], kind)).fetchall()
            if len(operations) != 1 or operations[0][0] != 'OBSERVED':
                raise BoundaryError("independent job has an unresolved launch outcome")
        source = cursor.execute('SELECT * FROM m2_verifier_sources WHERE job_id=?', (row['id'],)).fetchone()
        if source is None:
            raise BoundaryError("independent job has no trusted source handoff observation")
        observed = decode_receipt(strict_json(source['document']))
        observed.require(plan, acceptance_source)
        if observed.identity != source['receipt_hash']:
            raise BoundaryError("source handoff observation digest mismatch")
        if profile.cgroup_policy_digest is not None:
            from .cgroups import CleanupReceipt
            stop = cursor.execute('SELECT * FROM m2_job_stops WHERE job_id=?', (row['id'],)).fetchone()
            if stop is None: raise BoundaryError('independent job lacks its kernel-scope stop receipt')
            value = strict_json(stop['document'])
            cleanup = CleanupReceipt(**value)
            cleanup.require(row['id'], plan, profile.cgroup_policy_digest)
            from loopn.store import fingerprint
            if fingerprint(value) != stop['receipt_hash']:
                raise BoundaryError('independent stop observation digest mismatch')
    return VerificationReceipt(candidate.identity, candidate.frozen.tree_sha, profile.verification.identity,
                               tuple(row['exit_code'] for row in rows), candidate.simulated,
                               acceptance_source.tree_sha if profile.verification.test_config_digest is not None else None)


def require_worker_verification(journal, candidate, profile, receipt):
    if candidate.simulated is not True or receipt.simulated is not True:
        require_native_execution()
    receipt.require(candidate, profile.verification)
    with journal.controller.tx() as cursor:
        actual = _evidence(cursor, journal, candidate, profile)
        row = cursor.execute('SELECT * FROM m2_verifications WHERE attempt_id=?', (candidate.envelope.attempt_id,)).fetchone()
        if (row is None or row['candidate_hash'] != candidate.identity or row['profile_hash'] != profile.identity
                or row['receipt_hash'] != actual.identity or receipt != actual
                or row['document'] != encode(actual.document)):
            raise BoundaryError("publication lacks the exact durable worker verification receipt")
    return actual


class WorkerVerification:
    def __init__(self, jobs):
        if not isinstance(jobs, OwnedJobs) or not isinstance(jobs.backend, WorkerBackend):
            raise BoundaryError("independent verification requires the typed separate-worker adapter")
        self.jobs, self.journal, self.backend = jobs, jobs.journal, jobs.backend

    def advance(self, candidate, profile, policy):
        if candidate.simulated is not True or self.backend.simulated is not True:
            require_native_execution()
        c = self.journal.controller
        self.journal.require_authority(candidate.envelope, profile)
        if profile.worker_binding_digest != self.backend.binding.identity or profile.job_policy_digest != policy.identity:
            raise BoundaryError("verification worker differs from the approved profile")
        rows = c.db.execute('SELECT * FROM m2_jobs WHERE attempt_id=? ORDER BY ordinal', (candidate.envelope.attempt_id,)).fetchall()
        for row in rows:
            # Unknown dispatches and an already-created but not-started job do
            # not become an implicit resume/start on a later controller tick.
            if row['state'] in ('UNKNOWN', 'RECONCILING', 'CONFLICT', 'CREATED', 'CREATING', 'STARTING', 'STOPPING', 'REMOVING'):
                return VerificationProgress('RECONCILIATION_REQUIRED', row['id'])
        completed = [row for row in rows if row['state'] == 'CLOSED']
        if any(row['exit_code'] != 0 for row in completed):
            return VerificationProgress('FAILED', completed[-1]['id'])
        if len(completed) == len(profile.verification.schedule):
            with c.tx() as cursor:
                receipt = _evidence(cursor, self.journal, candidate, profile)
                row = cursor.execute('SELECT * FROM m2_verifications WHERE attempt_id=?', (candidate.envelope.attempt_id,)).fetchone()
                if row is not None and (row['candidate_hash'], row['profile_hash'], row['document'], row['receipt_hash']) != (
                        candidate.identity, profile.identity, encode(receipt.document), receipt.identity):
                    raise BoundaryError("verification result changed after completion")
                if row is None:
                    cursor.execute('INSERT INTO m2_verifications VALUES(?,?,?,?,?)',
                                   (candidate.envelope.attempt_id, candidate.identity, profile.identity, encode(receipt.document), receipt.identity))
                    c.event(cursor, 'attempt', candidate.envelope.attempt_id, 'm2_worker_verification_complete',
                            {'receipt': receipt.identity, 'simulated': receipt.simulated})
            return VerificationProgress('READY', receipt=receipt)
        ident = self.jobs.prepare(candidate, profile, policy, ordinal=len(completed))
        with c.tx() as cursor:
            row, plan = self.jobs._job(cursor, ident)
            deadline = row['deadline']
        try:
            state = row['state']
            if state == 'PLANNED':
                acceptance_source = verification_source(candidate, profile.verification)
                receipt = self.backend.handoff(ident, plan, acceptance_source, deadline=deadline)
                # Read worker custody again; a cached successful HANDOFF reply
                # alone says nothing about source state at the next launch.
                observed = self.backend.source(ident, plan, deadline=deadline)
                observed.require(plan, acceptance_source)
                if observed != receipt:
                    raise BoundaryError("worker custody changed after import")
                with c.tx() as cursor:
                    self.journal._bound(cursor, candidate.envelope, profile)
                    previous = cursor.execute('SELECT * FROM m2_verifier_sources WHERE job_id=?', (ident,)).fetchone()
                    if previous is not None and (previous['document'], previous['receipt_hash']) != (encode(observed.document), observed.identity):
                        raise BoundaryError("job source observation changed")
                    cursor.execute('INSERT OR IGNORE INTO m2_verifier_sources VALUES(?,?,?)',
                                   (ident, encode(observed.document), observed.identity))
                    c.event(cursor, 'job', ident, 'm2_verifier_source_observed', {'source': observed.identity})
                self.jobs.create(ident)
                self.jobs.start(ident)
            elif state in ('RUNNING', 'EXITED'):
                self.jobs.reconcile(ident)
            else:
                return VerificationProgress('RECONCILIATION_REQUIRED', ident)
            status = self.jobs.status(ident)
            if status['state'] == 'RUNNING':
                if self.jobs.stop_required(ident):
                    self.jobs.cleanup(ident)
                    return VerificationProgress('FAILED', ident)
                return VerificationProgress('WAITING', ident)
            if status['state'] == 'EXITED':
                self.jobs.cleanup(ident)
                return VerificationProgress('PENDING' if self.jobs.status(ident)['exit_code'] == 0 else 'FAILED', ident)
            return VerificationProgress('RECONCILIATION_REQUIRED', ident)
        except BaseException:
            # Do not retry an ambiguous RPC, launch another job or return a
            # verification receipt. Cleanup/reconciliation use the job journal.
            raise
