"""Attempt-bound agent job plan and separate, durable worker broker.

Raw prompt/JSONL is never a receipt. No native admission is introduced here.
"""
from dataclasses import dataclass, field
import hashlib
import math
import time

from loopn.store import encode, fingerprint
from .client_boundary import ClientBoundary
from .codex import Invocation, parse_result, strict_json, MAX_STREAM, MAX_LINE
from .contracts import BoundaryError, Envelope, object_id, require_native_execution
from .podman import container_id, LABEL, PodmanBackend
from .relay_runtime import RelayRegistry
from .agent_store import AgentStore
from .workspace import FrozenTree


@dataclass(frozen=True)
class AgentPlan:
    envelope: Envelope
    boundary: ClientBoundary
    base_tree: str
    invocation: Invocation
    arguments: tuple[str, ...]
    deadline: float
    simulated: bool
    prompt_digest: str = ''
    cleanup_only: bool = field(default=False, compare=False, repr=False)
    purpose: str = 'engineering'

    def __post_init__(self):
        object_id(self.base_tree)
        if (not isinstance(self.envelope, Envelope) or not isinstance(self.boundary, ClientBoundary)
                or not isinstance(self.invocation, Invocation) or self.invocation.envelope_digest != self.envelope.identity
                or self.purpose not in ('engineering','device_auth') or type(self.simulated) is not bool or type(self.cleanup_only) is not bool
                or type(self.deadline) not in (float, int) or not math.isfinite(self.deadline)
                or not isinstance(self.arguments, tuple)):
            raise BoundaryError('typed approved agent job required')
        observed = hashlib.sha256(self.invocation.stdin).hexdigest()
        if not self.prompt_digest: object.__setattr__(self, 'prompt_digest', observed)
        from .contracts import digest
        digest(self.prompt_digest)
        if not self.cleanup_only and self.prompt_digest != observed:
            raise BoundaryError('agent prompt differs from its approved digest')

    @property
    def worker_policy(self): return self.boundary.jobs
    @property
    def image_id(self): return self.boundary.client.image_id
    @property
    def source(self): return self.boundary.paths(self.envelope)['workspace']
    @property
    def document(self):
        value = {'schema': 'loopn.agent-job.v1', 'envelope': self.envelope.__dict__,
            'boundary': self.boundary.identity, 'tree': self.base_tree, 'argv': self.invocation.argv,
            'prompt_digest': self.prompt_digest, 'arguments': self.arguments,
            'deadline': self.deadline, 'simulated': self.simulated}
        if self.purpose!='engineering': value['purpose']=self.purpose
        return value
    @property
    def identity(self): return fingerprint(self.document)
    def labels(self, ident): return {LABEL + 'envelope': self.envelope.identity, LABEL + 'job': ident, LABEL + 'plan': self.identity}
    def create_arguments(self, ident):
        if ident != self.envelope.attempt_id: raise BoundaryError('agent has one stable job identity per attempt')
        index = self.arguments.index(self.image_id)
        labels = tuple('--label=' + k + '=' + v for k, v in sorted(self.labels(ident).items()))
        return self.arguments[:index] + labels + self.arguments[index:]


def decode_plan(raw, boundary, profile):
    """Reconstruct cleanup authority only. Lost prompt bytes never get resumed."""
    if not isinstance(raw, (str, bytes)) or len(raw) > 32768: raise BoundaryError('bounded stored agent plan required')
    data = strict_json(raw)
    if (not isinstance(data, dict) or set(data)-{'purpose'} != {'schema', 'envelope', 'boundary', 'tree', 'argv', 'prompt_digest', 'arguments', 'deadline', 'simulated'}
            or data['schema'] != 'loopn.agent-job.v1' or data['boundary'] != boundary.identity):
        raise BoundaryError('stored agent plan schema or custody differs')
    try:
        subject = dict(data['envelope']); subject['allowed_paths'] = tuple(subject['allowed_paths'])
        envelope = Envelope(**subject)
        purpose=data.get('purpose','engineering')
        if purpose=='device_auth': args,invocation=boundary.enrollment_arguments(envelope,profile)
        else: args, invocation = boundary.arguments(envelope.attempt_id, envelope, profile, FrozenTree(()), prompt='cleanup only')
        if list(args) != data['arguments'] or list(invocation.argv) != data['argv']:
            raise BoundaryError('stored agent recipe differs from local policy')
        result = AgentPlan(envelope, boundary, data['tree'],
            Invocation(envelope.identity, invocation.cli_version, invocation.argv, b''), args,
            data['deadline'], data['simulated'], data['prompt_digest'], True,purpose)
        if encode(result.document) != encode(data): raise BoundaryError('stored agent plan changed')
        return result
    except (TypeError, KeyError, AttributeError): raise BoundaryError('invalid stored agent plan fields') from None


def final_result(stream, exit_code):
    if not isinstance(stream, bytes) or len(stream) > MAX_STREAM: raise BoundaryError('agent stream exceeds bound')
    last = None
    for line in stream.splitlines():
        if not line or len(line) > MAX_LINE: raise BoundaryError('agent event exceeds bound')
        event = strict_json(line)
        if isinstance(event, dict) and event.get('type') == 'item.completed':
            item = event.get('item')
            if isinstance(item, dict) and item.get('type') == 'agent_message': last = item.get('text')
    if not isinstance(last, str): raise BoundaryError('agent lacks its final structured message')
    return parse_result(stream, last.encode(), exit_code=exit_code)


SCHEMA = '''
CREATE TABLE IF NOT EXISTS worker_agents(
 id TEXT PRIMARY KEY, plan_hash TEXT NOT NULL, state TEXT NOT NULL,
 baseline_hash TEXT NOT NULL, staging_hash TEXT, result TEXT, cleanup TEXT, frozen TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS worker_one_agent ON worker_agents((1)) WHERE state NOT IN ('FROZEN','FAILED','CANCELLED');
'''


class WorkerAgent:
    def __init__(self, ledger, boundary, profiles, scopes, process, client_helper, *, clock=time.time):
        from .agent_process import NativeAgentProcess, RecordedAgentProcess
        if (not isinstance(boundary, ClientBoundary) or type(process) not in (NativeAgentProcess, RecordedAgentProcess)
                or process.scopes is not scopes or scopes.ledger is not ledger or scopes.policy.identity != boundary.cgroup_policy_digest
                or process.simulated != scopes.simulated or process.boundary != boundary
                or process.simulated != (type(process) is RecordedAgentProcess)):
            raise BoundaryError('agent/relay/container need identical worker ownership')
        self.ledger, self.boundary, self.scopes, self.process, self.clock = ledger, boundary, scopes, process, clock
        self.client_helper, self.profiles = client_helper, {p.identity: p for p in profiles}
        self.relays, self.store = RelayRegistry(scopes, boundary.relay, clock=clock), AgentStore(boundary,simulated=process.simulated)
        self.simulated = process.simulated
        process.bind(self.relays)
        ledger.db.executescript(SCHEMA)
        ledger.db.execute("UPDATE worker_agents SET state='UNKNOWN' WHERE state IN ('PREPARING','DISPATCHING','RUNNING','CLEANING')")

    def prepare(self, envelope, tree, prompt, deadline, *, purpose='engineering'):
        if not self.simulated: require_native_execution()
        profile = self.profiles.get(envelope.policy_digest)
        if profile is None or not isinstance(tree, FrozenTree): raise BoundaryError('agent repository is not enrolled')
        self.boundary.require(profile, envelope)
        generation = self.ledger.db.execute("SELECT value FROM worker_meta WHERE key='generation'").fetchone()
        if (generation is None or generation[0] != envelope.generation or type(deadline) not in (float, int)
                or not math.isfinite(deadline) or not self.clock() < deadline <= self.clock() + envelope.runtime_seconds):
            raise BoundaryError('agent launch authority is expired, stale or unbounded')
        if purpose=='device_auth':
            from .acceptance import ENROLL_PROMPT,EMPTY_TREE
            if self.simulated or tree!=EMPTY_TREE or prompt!=ENROLL_PROMPT: raise BoundaryError('fixed native enrollment only')
            require_native_execution('authenticate',envelope=envelope)
            arguments,invocation=self.boundary.enrollment_arguments(envelope,profile)
        elif purpose=='engineering':
            arguments, invocation = self.boundary.arguments(envelope.attempt_id, envelope, profile, tree, prompt=prompt)
        else: raise BoundaryError('unknown native client purpose')
        plan = AgentPlan(envelope, self.boundary, tree.tree_sha, invocation, arguments, deadline, self.simulated,purpose=purpose)
        if not self.simulated: require_native_execution('agent',plan=plan)
        ident = envelope.attempt_id
        if self.ledger.db.execute('SELECT 1 FROM worker_jobs WHERE id=?', (ident,)).fetchone():
            raise BoundaryError('agent attempt already prepared or outcome unknown; no implicit resume')
        self.ledger.db.execute('INSERT INTO worker_jobs VALUES(?,?,NULL,?)', (ident, encode(plan.document), deadline))
        self.ledger.db.execute("INSERT INTO worker_agents VALUES(?,?,'PREPARING',?,NULL,NULL,NULL,NULL)",
                               (ident, plan.identity, tree.manifest_digest))
        try:
            if not self.simulated:
                self.client_helper = self.process.preflight(plan, profile)
                self.store.code_mode_init=self.process.code_mode_init
            staged = self.store.prepare(plan, tree, self.client_helper)
            self.scopes.reserve(ident, plan); self.relays.reserve(ident, plan)
            self.ledger.db.execute("UPDATE worker_agents SET state='PREPARED',staging_hash=? WHERE id=?", (staged, ident))
            return plan
        except BaseException:
            self.ledger.db.execute("UPDATE worker_agents SET state='UNKNOWN' WHERE id=?", (ident,)); raise

    def _row(self, plan):
        row = self.ledger.db.execute('SELECT * FROM worker_agents WHERE id=?', (plan.envelope.attempt_id,)).fetchone()
        if row is None or row['plan_hash'] != plan.identity: raise BoundaryError('agent subject changed')
        return row

    def recover(self, ident):
        from .contracts import opaque_id
        opaque_id(ident)
        row = self.ledger.db.execute('SELECT plan FROM worker_jobs WHERE id=?', (ident,)).fetchone()
        if row is None: raise BoundaryError('unknown agent attempt')
        document = strict_json(row[0])
        profile = self.profiles.get(document.get('envelope', {}).get('policy_digest'))
        if profile is None: raise BoundaryError('changed agent policy requires explicit old-policy reconciliation')
        plan = decode_plan(row[0], self.boundary, profile)
        self._row(plan)
        return plan

    def start(self, plan):
        if not self.simulated: require_native_execution('agent',plan=plan)
        ident = plan.envelope.attempt_id
        generation = self.ledger.db.execute("SELECT value FROM worker_meta WHERE key='generation'").fetchone()
        if (self._row(plan)['state'] != 'PREPARED' or self.clock() >= plan.deadline or plan.cleanup_only
                or generation is None or generation[0] != plan.envelope.generation):
            raise BoundaryError('agent start is expired or already dispatched')
        if not self.simulated:
            self.client_helper = self.process.preflight(plan, self.profiles[plan.envelope.policy_digest])
            self.store.code_mode_init=self.process.code_mode_init
        self.store.require_prepared(plan, self.client_helper)
        self.scopes.launchable(ident, plan); self.relays.dispatch(ident, plan)
        self.ledger.db.execute("UPDATE worker_agents SET state='DISPATCHING' WHERE id=?", (ident,))
        try:
            self.process.start(plan, self.relays._lease(ident, plan)[1])
            self.relays.observed(ident, plan)
            self.ledger.db.execute("UPDATE worker_agents SET state='RUNNING' WHERE id=?", (ident,))
        except BaseException:
            self.ledger.db.execute("UPDATE worker_agents SET state='UNKNOWN' WHERE id=?", (ident,)); raise

    def finish(self, plan, *, cancel=False):
        if not self.simulated: require_native_execution()
        ident, row = plan.envelope.attempt_id, self._row(plan)
        if cancel and row['state'] in ('FROZEN', 'FAILED', 'CANCELLED'):
            from .cgroups import CleanupReceipt
            cleanup = CleanupReceipt(**strict_json(row['cleanup']))
            cleanup.require(ident, plan, self.boundary.cgroup_policy_digest)
            scope, pin = self.scopes._row(ident, plan)
            if scope['state'] != 'DRAINED' or not self.scopes.driver.empty(ident, pin):
                raise BoundaryError('terminal agent cleanup custody changed')
            self.ledger.db.execute("UPDATE worker_agents SET state='CANCELLED' WHERE id=?", (ident,))
            return cleanup
        if row['state'] == 'FROZEN':
            from .handoff import decode_source
            return decode_source(strict_json(row['frozen'])), strict_json(row['result'])
        if row['state'] == 'CANCELLED':
            from .cgroups import CleanupReceipt
            return CleanupReceipt(**strict_json(row['cleanup']))
        if row['state'] == 'FAILED': raise BoundaryError('agent ended without a usable result; owner action required')
        result = None
        if row['state'] == 'RUNNING' and not cancel:
            try: result = self.process.result(plan)
            except BoundaryError:
                self.ledger.db.execute("UPDATE worker_agents SET state='UNKNOWN' WHERE id=?", (ident,))
                row = self._row(plan)
        if result is None and row['state'] == 'RUNNING' and not cancel and self.clock() < plan.deadline: return None
        self.ledger.db.execute("UPDATE worker_agents SET state='CLEANING' WHERE id=?", (ident,))
        self.relays.fence(ident, plan)
        try:
            self.process.stop(plan)
            cleanup = self.scopes.drain(ident, plan); self.relays.closed(ident, plan, cleanup)
            self.process.drained(plan)
            self.ledger.db.execute("UPDATE worker_agents SET state='STOPPED',cleanup=? WHERE id=?", (encode(cleanup.__dict__), ident))
            if cancel:
                self.ledger.db.execute("UPDATE worker_agents SET state='CANCELLED' WHERE id=?", (ident,))
                return cleanup
            if cancel or result is None: raise BoundaryError('agent stopped without a publishable result')
            stream, code = result
            if plan.purpose=='device_auth':
                if code!=0: raise BoundaryError('dedicated device authentication did not complete')
                self.boundary.client.require_auth_metadata(self.boundary.auth_root)
                # A public synthetic file makes a denied builtin read a real
                # negative control; no live auth contents are ever requested.
                import os
                from .runtime import _directory
                fd=_directory(self.boundary.auth_root,private=True)
                try:
                    child=os.open('loopn-canary',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600,dir_fd=fd)
                    try:
                        value=b'Loopn synthetic auth-directory control.\n'
                        if os.write(child,value)!=len(value):raise BoundaryError('synthetic control write interrupted')
                        os.fsync(child)
                    finally:os.close(child)
                finally:os.close(fd)
                from types import SimpleNamespace
                parsed=SimpleNamespace(status='ready',summary='Dedicated login completed',risks=(),tests_reported=(),event_count=0,report_digest=hashlib.sha256(b'dedicated-login-exit').hexdigest(),provenance='trusted_login_exit')
            else:
                mode_completed=False
                if not self.simulated:
                    from .acceptance import split_control
                    stream,mode_completed=split_control(stream,plan.identity)
                parsed = final_result(stream, code)
            # Full raw JSONL is memory-only and is released here. Persist only
            # redacted advisory fields; these are not verifier evidence.
            safe = {'status': parsed.status, 'summary': parsed.summary, 'risks': parsed.risks,
                    'tests_reported': parsed.tests_reported, 'event_count': parsed.event_count,
                    'report_digest': parsed.report_digest, 'provenance': parsed.provenance}
            if not self.simulated and plan.purpose=='engineering':
                from .acceptance import command_witness
                safe['acceptance_witness']=command_witness(stream)
                safe['acceptance_witness']['code_mode_observed']=mode_completed
                observed=self.process.observations.pop(ident,{})
                safe['acceptance_witness']['refresh_observed']=bool(observed.get('auth_connections',0)>0 and observed.get('model_connections',0)>0 and observed.get('auth_replaced') is True)
            tree = self.store.frozen(plan, cleanup)
            from .handoff import source_packet
            self.ledger.db.execute("UPDATE worker_agents SET state='FROZEN',result=?,cleanup=?,frozen=? WHERE id=?",
                (encode(safe), encode(cleanup.__dict__), encode(source_packet(tree)), ident))
            return tree, safe
        except BaseException:
            state = 'FAILED' if self._row(plan)['state'] == 'STOPPED' else 'UNKNOWN'
            self.ledger.db.execute('UPDATE worker_agents SET state=? WHERE id=?', (state, ident)); raise
