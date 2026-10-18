"""Durable agent prefix for the existing verifier/publisher/exact-CI pipeline.

Native admission is still closed. Unknown dispatches retain the global task
slot; recovery may stop recorded work, never reconstruct a prompt or relaunch.
"""
import secrets

from loopn.store import encode
from .agent import AgentPlan, decode_plan
from .agent_rpc import AgentBackend
from .cgroups import CleanupReceipt
from .codex import strict_json
from .contracts import BoundaryError, require_native_execution
from .handoff import decode_source, source_packet
from .pipeline import EngineeringPipeline, EngineeringProgress
from .source import GitHubSourceReader
from .workspace import Candidate, gate_change


class AgentCoordinator:
    def __init__(self, journal, profile, boundary, backend, source, pipeline, *, candidate_guard=None):
        if (type(backend) is not AgentBackend or type(source) is not GitHubSourceReader
                or not isinstance(pipeline, EngineeringPipeline) or pipeline.publisher.journal is not journal
                or pipeline.publisher.profile != profile or source.client is not pipeline.publisher.client
                or backend.binding != boundary.binding or backend.simulated != pipeline.publisher.client.simulated):
            raise BoundaryError('one approved source/agent/verifier/publisher composition required')
        self.journal, self.profile, self.boundary, self.backend = journal, profile, boundary, backend
        if candidate_guard is not None and not callable(candidate_guard): raise BoundaryError('trusted candidate guard must be callable')
        self.source, self.pipeline,self.candidate_guard = source, pipeline,candidate_guard

    def _row(self, envelope):
        with self.journal.controller.tx() as cursor:
            self.journal._bound(cursor, envelope, self.profile, require_authority=False)
            row = cursor.execute('SELECT * FROM m2_agents WHERE attempt_id=?', (envelope.attempt_id,)).fetchone()
        if row is None: raise BoundaryError('agent prefix is not prepared')
        plan = decode_plan(row['plan'], self.boundary, self.profile)
        if row['plan_hash'] != plan.identity or plan.envelope != envelope or plan.simulated != self.backend.simulated:
            raise BoundaryError('controller agent subject changed')
        return row, plan

    def _effect(self, plan, kind, *, source=None, prompt=None, final_state=None):
        c, envelope = self.journal.controller, plan.envelope
        ident = secrets.token_hex(16)
        with c.tx() as cursor:
            self.journal._bound(cursor, envelope, self.profile, require_authority=kind in ('PREPARE', 'START'))
            cursor.execute("INSERT INTO m2_agent_operations VALUES(?,?,?,'DISPATCHING')", (ident, envelope.attempt_id, kind))
        try:
            value = self.backend.request(plan, kind, operation=ident, source=source, prompt=prompt)
            with c.tx() as cursor:
                cursor.execute("UPDATE m2_agent_operations SET state='OBSERVED' WHERE id=?", (ident,))
                if final_state is not None:
                    if value != {'state': final_state}: raise BoundaryError('unexpected agent operation state')
                    cursor.execute('UPDATE m2_agents SET state=? WHERE attempt_id=?', (final_state, envelope.attempt_id))
            return value
        except BaseException:
            with c.tx() as cursor:
                cursor.execute("UPDATE m2_agent_operations SET state='UNKNOWN' WHERE id=?", (ident,))
                cursor.execute("UPDATE m2_agents SET state='UNKNOWN' WHERE attempt_id=?", (envelope.attempt_id,))
            raise

    def prepare(self, envelope, *, prompt):
        if not self.backend.simulated: require_native_execution()
        self.journal.require_authority(envelope, self.profile)
        self.boundary.require(self.profile, envelope)
        c = self.journal.controller
        if c.db.execute('SELECT 1 FROM m2_agents WHERE attempt_id=?', (envelope.attempt_id,)).fetchone():
            raise BoundaryError('agent already prepared or unknown; no implicit retry')
        baseline = self.source.read(envelope)  # immutable exact Git base, no checkout code
        self.journal.require_authority(envelope, self.profile)
        grant = c.db.execute('SELECT p.authorized_until,a.started FROM tasks t JOIN phases p ON p.id=t.phase_id JOIN attempts a ON a.task_id=t.id WHERE a.id=?', (envelope.attempt_id,)).fetchone()
        deadline = min(grant['authorized_until'], grant['started'] + envelope.runtime_seconds)
        if not c.clock() < deadline: raise BoundaryError('agent attempt budget expired during source intake')
        args, invocation = self.boundary.arguments(envelope.attempt_id, envelope, self.profile, baseline, prompt=prompt)
        plan = AgentPlan(envelope, self.boundary, baseline.tree_sha, invocation, args, deadline, self.backend.simulated)
        with c.tx() as cursor:
            self.journal._bound(cursor, envelope, self.profile)
            if cursor.execute("SELECT 1 FROM m2_jobs WHERE state!='CLOSED'").fetchone():
                raise BoundaryError('independent job still owns the worker')
            cursor.execute("INSERT INTO m2_agents VALUES(?,?,?,?,'PREPARING',NULL,NULL,NULL)",
                (envelope.attempt_id, encode(plan.document), plan.identity, encode(source_packet(baseline))))
        self._effect(plan, 'PREPARE', source=baseline, prompt=prompt, final_state='PREPARED')
        # The prompt is intentionally volatile. START immediately in this live
        # controller flow; a restart of either side leaves cleanup-only state.
        self._effect(plan, 'START', final_state='RUNNING')
        return EngineeringProgress('AGENT_RUNNING')

    def candidate(self, envelope):
        row, plan = self._row(envelope)
        if row['state'] != 'READY': raise BoundaryError('agent candidate lacks a stopped source return')
        cleanup = CleanupReceipt(**strict_json(row['cleanup']))
        cleanup.require(envelope.attempt_id, plan, self.boundary.cgroup_policy_digest)
        baseline, frozen = decode_source(strict_json(row['baseline'])), decode_source(strict_json(row['frozen']))
        if baseline.tree_sha != plan.base_tree: raise BoundaryError('returned agent baseline changed')
        policy = self.profile.task_paths(envelope.allowed_paths)
        return Candidate(envelope, baseline, frozen, policy, gate_change(baseline, frozen, policy), plan.simulated)

    def advance(self, envelope, jobs_policy, *, public_summary):
        if not self.backend.simulated: require_native_execution()
        row, plan = self._row(envelope)
        if row['state'] == 'READY':
            return self._advance_candidate(envelope,jobs_policy,public_summary)
        try: self.journal.require_authority(envelope, self.profile); authorized = True
        except BoundaryError: authorized = False
        if not authorized:
            result = self._effect(plan, 'CANCEL')
            cleanup = CleanupReceipt(**result.get('cleanup', {}))
            cleanup.require(envelope.attempt_id, plan, self.boundary.cgroup_policy_digest)
            if result.get('state') != 'CANCELLED': raise BoundaryError('agent cancellation is not confirmed')
            with self.journal.controller.tx() as cursor:
                cursor.execute("UPDATE m2_agents SET state='CANCELLED',cleanup=? WHERE attempt_id=?", (encode(cleanup.__dict__), envelope.attempt_id))
            task = self.journal.controller.db.execute('SELECT state FROM tasks WHERE id=?', (envelope.task_id,)).fetchone()
            if plan.simulated and envelope.generation == self.journal.controller.generation and task[0] in ('STOPPING', 'CANCELLED'):
                self.journal.settle_simulated_cancel(envelope)
                return EngineeringProgress('CANCELLED')
            return EngineeringProgress('RECONCILIATION_REQUIRED')
        if row['state'] != 'RUNNING': return EngineeringProgress('RECONCILIATION_REQUIRED')
        c = self.journal.controller
        with c.tx() as cursor: cursor.execute("UPDATE m2_agents SET state='POLLING' WHERE attempt_id=?", (envelope.attempt_id,))
        result = self._effect(plan, 'FINISH')
        if result == {'state': 'RUNNING'}:
            with c.tx() as cursor: cursor.execute("UPDATE m2_agents SET state='RUNNING' WHERE attempt_id=?", (envelope.attempt_id,))
            return EngineeringProgress('AGENT_RUNNING')
        try:
            if set(result) != {'state', 'source', 'report', 'cleanup'} or result['state'] != 'FROZEN':
                raise BoundaryError('agent source return is incomplete')
            cleanup = CleanupReceipt(**result['cleanup'])
            cleanup.require(envelope.attempt_id, plan, self.boundary.cgroup_policy_digest)
            frozen, baseline = decode_source(result['source']), decode_source(strict_json(row['baseline']))
            report = result['report']
            if not isinstance(report, dict) or report.get('provenance') != 'agent_reported' or report.get('status') not in ('ready','needs_decision','failed'):
                raise BoundaryError('agent advisory report is unsupported')
            state = {'ready': 'READY', 'needs_decision': 'DECISION_REQUIRED', 'failed': 'FAILED'}[report['status']]
            if state == 'READY': gate_change(baseline, frozen, self.profile.task_paths(envelope.allowed_paths))
            with c.tx() as cursor:
                cursor.execute('UPDATE m2_agents SET state=?,cleanup=?,frozen=?,report=? WHERE attempt_id=?',
                    (state, encode(cleanup.__dict__), encode(source_packet(frozen)), encode(report), envelope.attempt_id))
            if state != 'READY':
                self.journal.block(envelope)
                return EngineeringProgress('AWAITING_DECISION' if state == 'DECISION_REQUIRED' else 'FAILED')
        except BaseException:
            # Source/result validation failure does not turn into launch or
            # publication authority. Keep the slot for explicit resolution.
            self.journal.block(envelope)
            raise
        # Publication/CI own their unknown and waiting transitions. A validated
        # source return must not reclassify their failures as source failures.
        return self._advance_candidate(envelope,jobs_policy,public_summary)

    def _advance_candidate(self,envelope,jobs_policy,public_summary):
        candidate=self.candidate(envelope)
        if self.candidate_guard is not None: self.candidate_guard(candidate)
        return self.pipeline.advance(candidate,jobs_policy,public_summary=public_summary)
