"""Bounded M2 integration tick: verifier -> publisher -> exact CI -> human merge.

No agent execution, scheduler, authentication enrollment or merge is added.
The caller supplies an already stopped/frozen candidate and trusted adapters.
"""
from dataclasses import dataclass

from .ci import CINotReady, PRRevision
from .collector import GitHubCICollector
from .contracts import BoundaryError, require_native_execution
from .github import RemoteError
from .publication import Publisher
from .verifier import WorkerVerification


@dataclass(frozen=True)
class EngineeringProgress:
    state: str
    job_id: str | None = None
    pr_number: int | None = None
    head_sha: str | None = None


class EngineeringPipeline:
    def __init__(self, verifier, publisher, collector):
        if (not isinstance(verifier, WorkerVerification) or not isinstance(publisher, Publisher)
                or not isinstance(collector, GitHubCICollector) or verifier.journal is not publisher.journal
                or collector.client is not publisher.client):
            raise BoundaryError("one trusted journal, profile and collector/publisher client required")
        if verifier.backend.simulated != publisher.client.simulated:
            raise BoundaryError("worker and publishing provenance differ")
        self.verifier, self.publisher, self.collector = verifier, publisher, collector

    def advance(self, candidate, policy, *, public_summary):
        if candidate.simulated is not True or self.publisher.client.simulated is not True:
            require_native_execution()
        journal, profile = self.publisher.journal, self.publisher.profile
        envelope = candidate.envelope
        with journal.controller.tx() as cursor:
            journal._bound(cursor, envelope, profile, allow_observation=True)
            run = cursor.execute('SELECT stage FROM m2_runs WHERE attempt_id=?', (envelope.attempt_id,)).fetchone()
            publication = cursor.execute('SELECT * FROM m2_publications WHERE task_id=?', (envelope.task_id,)).fetchone()
        if run['stage'] in ('BLOCKED', 'OUTCOME_UNKNOWN', 'RECONCILING', 'CANCELLED'):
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
        revision = PRRevision(envelope.repository_id, number, head, envelope.base_sha)
        try:
            snapshot = self.collector.collect(revision, profile.branch(envelope.task_id))
            self.publisher.review_ready(envelope, snapshot)
        except (CINotReady, RemoteError):
            journal.wait_ci(envelope)
            return EngineeringProgress('WAITING_CI', pr_number=number, head_sha=head)
        return EngineeringProgress('AWAITING_MERGE', pr_number=number, head_sha=head)
