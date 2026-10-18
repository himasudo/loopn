"""Typed agent prefix over the existing peer-authenticated private worker IPC.

The controller transmits bounded source/prompt, not mounts, routes, credentials
or command flags. The worker compiles its own recipe from enrolled policy.
"""
import secrets

from loopn.store import encode, fingerprint
from .agent import WorkerAgent
from .codex import strict_json
from .contracts import BoundaryError, Envelope, opaque_id, require_native_execution
from .handoff import decode_source, source_packet
from .worker import FramedChannel, UnixWorkerTransport, WorkerBinding


SCHEMA = 'loopn.agent-rpc.v1'
OPERATIONS = {'PREPARE', 'ENROLL', 'START', 'FINISH', 'CANCEL', 'STATUS'}
SQL = '''CREATE TABLE IF NOT EXISTS worker_agent_operations(
 id TEXT PRIMARY KEY, attempt_id TEXT NOT NULL, kind TEXT NOT NULL,
 request_hash TEXT NOT NULL, state TEXT NOT NULL, response TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS worker_agent_once ON worker_agent_operations(attempt_id,kind)
 WHERE kind IN ('PREPARE','START');'''


class AgentService:
    def __init__(self, agent):
        if not isinstance(agent, WorkerAgent): raise BoundaryError('typed worker agent required')
        self.agent, self.binding, self.simulated = agent, agent.boundary.binding, agent.simulated
        self.plans = {}
        agent.ledger.db.executescript(SQL)
        agent.ledger.db.execute("UPDATE worker_agent_operations SET state='UNKNOWN' WHERE state='DISPATCHING'")

    def dispatch(self, request):
        if not self.simulated: require_native_execution()
        try: return self._dispatch(request)
        except (Exception, KeyboardInterrupt):
            raise BoundaryError('agent operation unavailable or requires reconciliation') from None

    def _dispatch(self, request):
        if not self.simulated: require_native_execution()
        if (not isinstance(request, dict) or set(request) != {'schema', 'id', 'attempt', 'operation', 'payload'}
                or request['schema'] != SCHEMA or request['operation'] not in OPERATIONS):
            raise BoundaryError('exact typed agent request required')
        operation, ident, kind = opaque_id(request['id']), opaque_id(request['attempt']), request['operation']
        payload, db = request['payload'], self.agent.ledger.db
        if not isinstance(payload, dict): raise BoundaryError('agent request payload must be typed')
        request_hash = fingerprint(request)
        old = db.execute('SELECT * FROM worker_agent_operations WHERE id=?', (operation,)).fetchone()
        if old:
            if old['request_hash'] != request_hash or old['state'] != 'OBSERVED':
                raise BoundaryError('changed or unknown agent operation cannot dispatch again')
            return strict_json(old['response'])
        if kind in ('PREPARE','ENROLL', 'START') and db.execute('SELECT 1 FROM worker_agent_operations WHERE attempt_id=? AND kind=?', (ident, kind)).fetchone():
            raise BoundaryError('agent launch operation was already dispatched')
        db.execute("INSERT INTO worker_agent_operations VALUES(?,?,?,?,'DISPATCHING',NULL)", (operation, ident, kind, request_hash))
        try:
            if kind in ('PREPARE','ENROLL'):
                if set(payload) != {'envelope', 'source', 'prompt', 'deadline'}: raise BoundaryError('exact prepare fields required')
                subject = dict(payload['envelope']); subject['allowed_paths'] = tuple(subject['allowed_paths'])
                envelope = Envelope(**subject)
                if envelope.attempt_id != ident: raise BoundaryError('agent request subject differs')
                plan = self.agent.prepare(envelope, decode_source(payload['source']), payload['prompt'], payload['deadline'],purpose='device_auth' if kind=='ENROLL' else 'engineering')
                self.plans[ident] = plan
                result = {'state': 'PREPARED'}
            else:
                if payload: raise BoundaryError('agent observation/mutation accepts no extra fields')
                plan = self.plans.get(ident) or self.agent.recover(ident)
                if kind == 'START':
                    self.agent.start(plan); result = {'state': 'RUNNING'}
                    self.plans[ident] = self.agent.recover(ident)  # discard volatile prompt after single dispatch
                elif kind == 'STATUS': result = {'state': self.agent._row(plan)['state']}
                else:
                    value = self.agent.finish(plan, cancel=kind == 'CANCEL')
                    state = self.agent._row(plan)['state']
                    result = {'state': state}
                    if state == 'FROZEN':
                        tree, report = value
                        result.update(source=source_packet(tree), report=report,
                                      cleanup=strict_json(self.agent._row(plan)['cleanup']))
                    elif state == 'CANCELLED': result['cleanup'] = value.__dict__
                    if state in ('FROZEN','CANCELLED','FAILED'): self.plans.pop(ident, None)
            response = {'schema': SCHEMA, 'id': operation, 'attempt': ident, 'plan': plan.identity,
                        'simulated': self.simulated, 'result': result}
            db.execute("UPDATE worker_agent_operations SET state='OBSERVED',response=? WHERE id=?", (encode(response), operation))
            return response
        except BaseException:
            db.execute("UPDATE worker_agent_operations SET state='UNKNOWN' WHERE id=?", (operation,)); raise


class WorkerRouter:
    """One authenticated listener and identity for agent and verifier protocols."""
    def __init__(self, verifier, agent):
        if (not isinstance(agent, AgentService) or verifier.ledger is not agent.agent.ledger
                or verifier.binding != agent.binding or verifier.scopes is not agent.agent.scopes
                or verifier.simulated != agent.simulated):
            raise BoundaryError('agent/verifier router ownership differs')
        self.verifier, self.agent, self.binding, self.backend = verifier, agent, verifier.binding, verifier.backend

    def dispatch(self, request):
        if isinstance(request, dict) and request.get('schema') == SCHEMA: return self.agent.dispatch(request)
        return self.verifier.dispatch(request)

    def serve_connected(self, connection, binding):
        import os
        require_native_execution()
        if binding != self.binding or os.geteuid() != binding.worker_uid or self.agent.simulated:
            raise BoundaryError('separate authenticated worker identity required')
        channel = FramedChannel(connection, binding.controller_uid)
        channel.send(self.dispatch(channel.receive()))


class AgentBackend:
    def __init__(self, channel):
        if type(getattr(channel, 'simulated', None)) is not bool or not isinstance(getattr(channel, 'binding', None), WorkerBinding):
            raise BoundaryError('typed worker channel/provenance required')
        if not channel.simulated and type(channel) is not UnixWorkerTransport:
            raise BoundaryError('native agent requires the authenticated Unix worker channel')
        self.channel, self.binding, self.simulated = channel, channel.binding, channel.simulated

    def request(self, plan, kind, *, operation=None, source=None, prompt=None):
        if not self.simulated: require_native_execution()
        if kind not in OPERATIONS or plan.simulated != self.simulated: raise BoundaryError('agent operation/provenance differs')
        payload = {} if kind not in ('PREPARE','ENROLL') else {'envelope': plan.envelope.__dict__, 'source': source_packet(source),
            'prompt': prompt, 'deadline': plan.deadline}
        operation = secrets.token_hex(16) if operation is None else opaque_id(operation)
        try:
            response = self.channel.request({'schema': SCHEMA, 'id': operation, 'attempt': plan.envelope.attempt_id,
                                             'operation': kind, 'payload': payload})
        except Exception: raise BoundaryError('agent channel outcome unavailable; reconciliation required') from None
        if (not isinstance(response, dict) or set(response) != {'schema', 'id', 'attempt', 'plan', 'simulated', 'result'}
                or response['schema'] != SCHEMA or response['id'] != operation
                or response['attempt'] != plan.envelope.attempt_id or response['plan'] != plan.identity
                or type(response['simulated']) is not bool or response['simulated'] != self.simulated
                or not isinstance(response['result'], dict)):
            raise BoundaryError('agent reply binding differs')
        return response['result']
