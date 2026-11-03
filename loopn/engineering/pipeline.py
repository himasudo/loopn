"""Bounded M2 integration tick: verifier -> publisher -> exact CI -> human merge.

No agent execution, scheduler, authentication enrollment or merge is added.
The caller supplies an already stopped/frozen candidate and trusted adapters.
"""
from dataclasses import dataclass

from .ci import CINotReady, PRRevision
from .collector import GitHubCICollector
from .contracts import BoundaryError, require_native_execution
from .github import RemoteError
from loopn.publish.merge import MergeObserver
from .publication import Publisher
from .verifier import WorkerVerification


@dataclass(frozen=True)
class EngineeringProgress:
    state: str
    job_id: str | None = None
    pr_number: int | None = None
    head_sha: str | None = None


class EngineeringPipeline:
    def __init__(self, verifier, publisher, collector, merge_observer=None):
        if (not isinstance(verifier, WorkerVerification) or not isinstance(publisher, Publisher)
                or not isinstance(collector, GitHubCICollector) or verifier.journal is not publisher.journal
                or collector.client is not publisher.client):
            raise BoundaryError("one trusted journal, profile and collector/publisher client required")
        if verifier.backend.simulated != publisher.client.simulated:
            raise BoundaryError("worker and publishing provenance differ")
        if merge_observer is None:
            merge_observer = MergeObserver(publisher.journal, publisher.profile, publisher.client)
        if (not isinstance(merge_observer, MergeObserver) or merge_observer.journal is not publisher.journal
                or merge_observer.client is not publisher.client):
            raise BoundaryError("merge observer must share the trusted journal and client")
        self.verifier, self.publisher, self.collector = verifier, publisher, collector
        self.merge_observer = merge_observer

    def advance(self, candidate, policy, *, public_summary):
        if candidate.simulated is not True or self.publisher.client.simulated is not True:
            require_native_execution()
        journal, profile = self.publisher.journal, self.publisher.profile
        envelope = candidate.envelope
        with journal.controller.tx() as cursor:
            journal._bound(cursor, envelope, profile, require_authority=False)
            run = cursor.execute('SELECT stage FROM m2_runs WHERE attempt_id=?', (envelope.attempt_id,)).fetchone()
            publication = cursor.execute('SELECT * FROM m2_publications WHERE task_id=?', (envelope.task_id,)).fetchone()
            try:
                journal._bound(cursor, envelope, profile, allow_observation=True)
                authorized = True
            except BoundaryError:
                authorized = False
            jobs = cursor.execute("SELECT id FROM m2_jobs WHERE attempt_id=? AND state!='CLOSED'",
                                  (envelope.attempt_id,)).fetchall()
        if not authorized or run['stage'] in ('BLOCKED', 'OUTCOME_UNKNOWN', 'RECONCILING', 'CANCELLED'):
            # Revocation removes launch/publication authority, not the duty to
            # stop recorded owned descendants. Never release an unknown slot.
            for job in jobs:
                self.verifier.jobs.cleanup(job['id'])
            if envelope.generation == journal.controller.generation:
                task = journal.controller.db.execute('SELECT state FROM tasks WHERE id=?', (envelope.task_id,)).fetchone()
                if task['state'] in ('STOPPING', 'CANCELLED') and candidate.simulated:
                    journal.settle_simulated_cancel(envelope)
                    return EngineeringProgress('CANCELLED')
            return EngineeringProgress('RECONCILIATION_REQUIRED')
        if run['stage'] not in ('WAITING_CI', 'REVIEW_READY'):
            progress = self.verifier.advance(candidate, profile, policy)
            if progress.state != 'READY':
                if progress.state == 'FAILED': journal.block(envelope)
                return EngineeringProgress(progress.state, progress.job_id)
            number, head = self.publisher.publish(candidate, progress.receipt, public_summary=public_summary)
        else:
            if publication is None or publication['pr_number'] is None or publication['head_sha'] is None:
                raise BoundaryError("CI wait lacks an exact durable publication")
            planned = journal.controller.db.execute('SELECT * FROM m2_plans WHERE attempt_id=?', (envelope.attempt_id,)).fetchone()
            if (planned is None or planned['candidate_hash'] != candidate.identity or planned['tree_sha'] != candidate.frozen.tree_sha):
                raise BoundaryError("CI wait candidate differs from the verified publication plan")
            number, head = publication['pr_number'], publication['head_sha']
            # Owner merges are observed (read-only) before any open-PR CI collection.
            merge = self.merge_observer.observe(envelope) if (
                run['stage'] == 'REVIEW_READY' or (run['stage'] == 'WAITING_CI' and journal.merge_observable(envelope, profile))) else None
            if merge is not None and merge.state in ('COMPLETED', 'BLOCKED', 'RECONCILIATION_REQUIRED'):
                return EngineeringProgress(merge.state, pr_number=number, head_sha=head)
        revision = PRRevision(envelope.repository_id, number, head, envelope.base_sha)
        try:
            snapshot = self.collector.collect(revision, profile.branch(envelope.task_id))
            self.publisher.review_ready(envelope, snapshot)
        except (CINotReady, RemoteError):
            journal.wait_ci(envelope)
            return EngineeringProgress('WAITING_CI', pr_number=number, head_sha=head)
        except BaseException:
            # Malformed API data or an interrupted collector cannot leave a
            # previously fresh READY receipt authoritative.
            journal.wait_ci(envelope)
            raise
        return EngineeringProgress('AWAITING_MERGE', pr_number=number, head_sha=head)
