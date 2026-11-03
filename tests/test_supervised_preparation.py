"""Offline policy/protocol/regression tests. No native Ubuntu evidence is issued."""
import copy
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest import mock

from loopn.store import encode,fingerprint
from loopn.engineering.contracts import BoundaryError,NativeCodexAdapter,require_native_execution
from loopn.engineering.supervision import SessionPermit,Subject,SessionState,KernelAdmission,SCHEMA,bind_supervised
from loopn.engineering.acceptance import (Report,catalogue_digest,checkout_contract,decode_run_plan,
    command_witness,split_control,PROBE,VERIFY_COMMAND,AUTH_TREE)
from loopn.engineering.code_mode_init import ExecutionWitness,fields,one
from loopn.engineering.kernel_observation import isolation_verdict,KernelObserver
from loopn.engineering.installation import build_policies,build_run_plan,acceptance_envelopes,HELPERS,owned_rollback_candidate
from loopn.engineering.workspace import FrozenTree,SourceFile,git_hash
from test_agent_integration import AgentFixture,events


ROOT=Path(__file__).resolve().parents[1]


def permit(mode='initial'):
    subjects=tuple(Subject(s,str(i)*64,'a'*64,str(i)*32,'b'*32,'c'*40,'d'*40,'e'*64,60)
        for i,s in enumerate(('isolation','recovery','enroll','auth','publish'),1))
    return SessionPermit('f'*64,'a'*64,'b'*64,catalogue_digest(),1101,1102,9001,1000.,1600.,
        ('native','authenticate','github_read','github_write'),subjects,mode)


class SupervisedPolicyTests(unittest.TestCase):
    def setUp(self):
        self.p=permit();self.wall=[1000.];self.mono=[10.];self.boot=[20.]
        self.s=SessionState(self.p,now=lambda:self.wall[0],monotonic=lambda:self.mono[0],boottime=lambda:self.boot[0])
    def request(self,effect='control',scenario=None,role='worker'):
        subject=next((s.envelope_digest for s in self.p.subjects if s.scenario==scenario),None)
        return {'schema':SCHEMA,'permit':self.p.identity,'nonce':self.p.nonce,'role':role,'effect':effect,'subject':subject,'challenge':'0'*32}
    def allow(self,request):return self.s.authorize(request,1102 if request['role']=='worker' else 1101,terminal_live=True)
    def test_default_admission_denies_before_any_native_io(self):
        with mock.patch('os.open',side_effect=AssertionError('IO forbidden')),mock.patch('socket.socket',side_effect=AssertionError('socket forbidden')):
            for action in (lambda:require_native_execution(),lambda:NativeCodexAdapter().execute(),lambda:KernelAdmission()):
                with self.assertRaises(BoundaryError):action()
    def test_environment_and_report_strings_are_not_admission(self):
        with mock.patch.dict(os.environ,{'LOOPN_ENABLE_NATIVE':'1','LOOPN_SUPERVISED':'true'}):
            with self.assertRaises(BoundaryError):require_native_execution()
        self.assertFalse(self.allow({**self.request(),'report':'PASS'}))
    def test_production_adapter_stays_closed_even_if_internal_session_present(self):
        with mock.patch('loopn.engineering.supervision._CURRENT',object()):
            with self.assertRaises(BoundaryError):NativeCodexAdapter().execute()
    def test_exact_peer_nonce_subject_and_schema_required(self):
        self.assertTrue(self.allow(self.request()))
        for change in ({'nonce':'0'*64},{'permit':'0'*64},{'subject':'0'*64},{'challenge':'bad'},{'schema':'other'},{'enable':True}):
            self.assertFalse(self.allow({**self.request(),**change}))
        self.assertFalse(self.s.authorize(self.request(),1101,terminal_live=True))
    def test_auth_and_publication_have_disjoint_finite_stages(self):
        self.assertFalse(self.allow(self.request('agent','auth')))
        self.assertFalse(self.allow(self.request('github_write','publish','controller')))
        for stage in ('ISOLATION','RECOVERY','ENROLL'):self.s.advance(stage)
        self.assertTrue(self.allow(self.request('authenticate','enroll')))
        self.assertFalse(self.allow(self.request('agent','publish')))
        self.s.advance('AUTH');self.assertTrue(self.allow(self.request('agent','auth')))
        self.assertFalse(self.allow(self.request('authenticate')))
        self.s.advance('REFRESH');self.s.advance('PUBLISH')
        self.assertTrue(self.allow(self.request('github_write','publish','controller')))
        self.assertFalse(self.allow(self.request('github_write','publish')))
    def test_checkpoint_skip_replay_and_duplicate_fault_denied(self):
        with self.assertRaises(BoundaryError):self.s.advance('PUBLISH')
        self.s.advance('ISOLATION')
        with self.assertRaises(BoundaryError):self.s.advance('ISOLATION')
        self.s.consume('a'*64)
        with self.assertRaises(BoundaryError):self.s.consume('a'*64)
    def test_retained_auth_cannot_start_a_login_or_repeat_layout_jobs(self):
        s=SessionState(permit('retained_auth'),now=lambda:1000,monotonic=lambda:10,boottime=lambda:20)
        with self.assertRaises(BoundaryError):s.advance('ENROLL')
        s.advance('AUTH');self.assertEqual(s.stage,'AUTH')
        request=self.request('agent','isolation');request['permit']=s.permit.identity
        self.assertFalse(s.authorize(request,1102,terminal_live=True))
    def test_expiry_suspend_clock_change_terminal_loss_revoke(self):
        for mode in ('expiry','suspend','backward','terminal'):
            self.setUp()
            if mode=='expiry':self.wall[0]=1600
            if mode=='suspend':self.wall[0]+=20;self.boot[0]+=20
            if mode=='backward':self.wall[0]-=1
            live=mode!='terminal'
            self.assertFalse(self.s.authorize(self.request(),1102,terminal_live=live));self.assertTrue(self.s.revoked)
    def test_permit_bounds_and_strict_duplicate_json(self):
        self.assertEqual(SessionPermit.decode(encode(self.p.document).encode()),self.p)
        for change in ({'expires':2801},{'worker_uid':1101},{'approved_actions':('native','merge')},{'mode':'daemon'}):
            with self.assertRaises(BoundaryError):replace(self.p,**change)
        with self.assertRaises(BoundaryError):SessionPermit.decode(b'{"schema":"a","schema":"b"}')
    def test_root_and_worker_bootstraps_have_no_default_native_activation(self):
        from loopn.engineering.supervisor import main
        from loopn.engineering.native_acceptance import main as acceptance_main
        with mock.patch('os.getresuid',return_value=(1101,1101,1101)),mock.patch('os.open',side_effect=AssertionError('IO forbidden')):
            self.assertEqual(main(['--reviewed-plan','a'*64]),2)
        with mock.patch('loopn.engineering.supervision.bind_supervised',side_effect=BoundaryError('not installed')):
            self.assertEqual(acceptance_main(['--run']),2)


def varint(value):
    result=bytearray()
    while value>127:result.append((value&127)|128);value>>=7
    result.append(value);return bytes(result)


def blob(number,value):return varint(number<<3|2)+varint(len(value))+value

def frame(stream,payload,flags=0):
    return len(payload).to_bytes(3,'big')+bytes((0,flags))+stream.to_bytes(4,'big')+payload

def grpc(value):return b'\0'+len(value).to_bytes(4,'big')+value


class NativeWitnessProtocolTests(unittest.TestCase):
    def request(self):return blob(1,b'session')+blob(2,b'execute')+blob(3,b'call')+blob(4,b'text(1)')
    def started(self):return blob(1,blob(1,b'execute')+blob(2,b'cell'))
    def completed(self,error=None):
        done=b'' if error is None else blob(1,error)
        return blob(2,blob(1,b'cell')+blob(5,done)+varint(6<<3)+varint(99))
    def test_actual_pinned_request_started_and_completion_required(self):
        w=ExecutionWitness();w.feed(b'PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n'+frame(1,grpc(self.request())))
        self.assertFalse(w.completed)
        w.feed(frame(1,grpc(self.started())),response=True);self.assertFalse(w.completed)
        w.feed(frame(1,grpc(self.completed())),response=True);self.assertTrue(w.completed)
    def test_fragmented_preface_frames_and_grpc_messages(self):
        w=ExecutionWitness();wire=b'PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n'+frame(1,grpc(self.request()),1)
        for b in wire:w.feed(bytes((b,)))
        wire=frame(1,grpc(self.started())+grpc(self.completed()))
        for b in wire:w.feed(bytes((b,)),response=True)
        self.assertTrue(w.completed)
    def test_unbound_wrong_stream_wrong_cell_and_model_text_do_not_pass(self):
        for case in ('unbound','wrong_stream','wrong_cell','model_text'):
            w=ExecutionWitness()
            if case!='unbound':w.feed(b'PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n'+frame(1,grpc(self.request())))
            if case=='model_text':w.feed(b'{"completed":true}',response=True)
            else:
                w.feed(frame(1,grpc(self.started())),response=True)
                value=self.completed().replace(b'cell',b'fake') if case=='wrong_cell' else self.completed()
                w.feed(frame(3 if case=='wrong_stream' else 1,grpc(value)),response=True)
            self.assertFalse(w.completed)
    def test_failed_terminated_yielded_compressed_oversized_not_completion(self):
        for value in (self.completed(b'failed'),blob(2,blob(1,b'cell')+blob(3,b'')),blob(2,blob(1,b'cell')+blob(4,b''))):
            w=ExecutionWitness();w.feed(b'PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n'+frame(1,grpc(self.request())))
            w.feed(frame(1,grpc(self.started())+grpc(value)),response=True);self.assertFalse(w.completed)
        for raw in (b'\1\0\0\0\0',b'\0\xff\xff\xff\xff'):
            w=ExecutionWitness();w.feed(b'PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n'+frame(1,raw));self.assertFalse(w.completed);self.assertTrue(w.disabled)
    def test_protobuf_malformed_bounds(self):
        for raw in (b'\0',b'\x0a\xff',b'\x08'+b'\x80'*12,b'\x0a\x05x'):
            with self.assertRaises(ValueError):fields(raw)
    def test_kernel_snapshot_requires_distinct_namespaces_and_no_credentials(self):
        ref={'uid':1102,'namespaces':(1,2,3)}
        snapshot={'uid':1102,'caps_zero':True,'nnp':True,'namespaces':(4,5,6),'private_mounts':True,
            'loopback_only':True,'credential_fd_denied':True,'socket_fd_denied':True}
        self.assertTrue(isolation_verdict(snapshot,ref))
        for change in ({'uid':1101},{'caps_zero':False},{'nnp':False},{'namespaces':(1,5,6)},
                {'private_mounts':False},{'loopback_only':False},{'credential_fd_denied':False},{'socket_fd_denied':False}):
            self.assertFalse(isolation_verdict({**snapshot,**change},ref))
        self.assertFalse(isolation_verdict(snapshot,None))
    def test_kernel_observer_constructor_and_no_observation_are_inert(self):
        with mock.patch('os.open',side_effect=AssertionError('IO forbidden')):
            observer=KernelObserver(permit())
            self.assertEqual(observer.observation(permit().subjects[3].envelope_digest),{'code_mode':False,'filesystem':False,'unsafe':False})
    def test_unsafe_observation_remains_sticky_after_a_positive_helper(self):
        observer=KernelObserver(permit());observer.reference={'uid':1102,'namespaces':(1,2,3)}
        snapshot={'uid':1102,'caps_zero':True,'nnp':True,'namespaces':(4,5,6),'private_mounts':True,
            'loopback_only':True,'credential_fd_denied':True,'socket_fd_denied':True}
        observer._record(('filesystem',(1,1)),snapshot)
        self.assertTrue(observer.observation(permit().subjects[3].envelope_digest)['filesystem'])
        observer._record(('filesystem',(2,2)),{**snapshot,'uid':0})
        observer._record(('code_mode',(3,3)),snapshot)
        self.assertTrue(observer.observation(permit().subjects[3].envelope_digest)['unsafe'])
    def test_stream_control_nonce_order_and_duplicates_required(self):
        control=encode({'type':'loopn.control','nonce':'a'*64,'code_mode_completed':True}).encode()+b'\n'
        raw=events()+control
        self.assertEqual(split_control(raw,'a'*64),(events(),True))
        for value in (events(),control+events(),events()+control+control,raw.replace(b'a'*64,b'b'*64)):
            with self.assertRaises(BoundaryError):split_control(value,'a'*64)
    def test_model_message_is_not_command_evidence(self):
        self.assertEqual(command_witness(events())['command_count'],0)
        checks={k:True for k in ('auth','relay','runtime','controller','proc_alias','private_network','client_proxy_denied','positive_execution','positive_read')}
        item={'type':'item.completed','item':{'type':'command_execution','command':'/usr/bin/python3 /m2_probe.py','exit_code':0,'status':'completed',
            'aggregated_output':encode({'schema':'loopn.synthetic-control.v1','checks':checks})}}
        self.assertEqual(command_witness(encode(item).encode())['command_count'],1)
        item['item']['command']="/bin/bash -c '/usr/bin/python3 /m2_probe.py'"
        self.assertEqual(command_witness(encode(item).encode())['command_count'],1)
        for cmd in ('printf fake',"/bin/bash -c '/usr/bin/python3 /m2_probe.py; printf fake'"):
            item['item']['command']=cmd;self.assertEqual(command_witness(encode(item).encode())['command_count'],0)


class PreparationBindingTests(unittest.TestCase):
    def test_published_pins_workflow_bytes_and_original_runtime_pins(self):
        pins=json.loads((ROOT/'policy/acceptance/m2.pins.json').read_text())
        self.assertEqual(sum(x['compressed_bytes'] for x in pins['image']['layers']),pins['image']['compressed_bytes'])
        self.assertEqual(len(pins['image']['layers']),7)
        contract=checkout_contract(pins)
        self.assertEqual(contract.workflow,(ROOT/'ops/reviewed/loopn-verify.yml').read_bytes())
        self.assertFalse((ROOT/'.github/workflows/loopn-verify.yml').exists())
        self.assertIsNone(pins['ci']['workflow_id']);self.assertEqual(pins['ci']['actions_app_id'],15368)
        self.assertFalse(pins['image']['executed'])
    def policies(self):
        pins=json.loads((ROOT/'policy/acceptance/m2.pins.json').read_text())
        contract=checkout_contract(pins)
        # Explicit offline fixture identities, never installed/enrolled facts.
        enrollment={'workflow_id':11,'app_id':15368,'workflow_blob_sha':git_hash('blob',contract.workflow),'base_sha':'a'*40}
        runtime=(ROOT/'policy/runtime/codex-0.163.0-linux-x86_64.pins.json').read_bytes()
        return build_policies(pins,runtime,{p:'b'*64 for p in HELPERS},repository_id=99,full_name='fixture/loopn',
            base_ref='main',author={'name':'Fixture','email':'fixture@example.invalid'},enrollment=enrollment,helper_digest='c'*64),enrollment
    def test_binding_round_trip_requires_actual_non_null_ci_and_host_values(self):
        (profiles,boundary,process,worker,client),enrollment=self.policies()
        from loopn.engineering.worker_daemon import decode_setup,decode_client_setup
        b,i,j,c,p,rows,g=decode_setup(encode(worker).encode())
        self.assertEqual(decode_client_setup(encode(client).encode(),b,j,c,p,rows)[0],boundary)
        env=acceptance_envelopes(profiles,project_id='a'*32,task_id='b'*32,phase_digest='c'*64,base_sha='a'*40)
        plan=build_run_plan('d'*64,profiles,worker,client,FrozenTree((SourceFile('README.md',b'Fixture\n'),)),env,enrollment)
        self.assertEqual(decode_run_plan(encode(plan).encode()),plan)
        for key,value in (('ci_zero_spend_confirmed',False),('catalogue_digest','0'*64),('mode','daemon')):
            with self.assertRaises(BoundaryError):decode_run_plan(encode({**plan,key:value}).encode())
        changed=copy.deepcopy(plan);changed['workflow_enrollment']['app_id']=None
        with self.assertRaises(BoundaryError):decode_run_plan(encode(changed).encode())
    def test_dormant_seed_has_no_attempt_and_started_database_cannot_reset(self):
        from loopn.engineering.installation import prepare_dormant_controller
        from loopn import Controller
        import sqlite3
        (profiles,*_),_=self.policies()
        with tempfile.TemporaryDirectory(dir=Path.home()) as temp:
            path=Path(temp)/'controller.sqlite'
            first=prepare_dormant_controller(path,profiles['publish'],base_sha='a'*40)
            self.assertEqual(prepare_dormant_controller(path,profiles['publish'],base_sha='a'*40),first)
            db=sqlite3.connect(path)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM attempts').fetchone()[0],0)
            self.assertEqual(db.execute("SELECT v FROM settings WHERE k='generation'").fetchone()[0],'0');db.close()
            c=Controller(path)
            try:
                from loopn.engineering.journal import EngineeringJournal
                from loopn.engineering.installation import authorize_pristine_seed
                envelope=acceptance_envelopes(profiles,project_id=first[0],task_id=first[1],phase_digest=first[2],base_sha='a'*40)['publish']
                journal=EngineeringJournal(c)
                self.assertEqual(c.db.execute('SELECT state FROM phases').fetchone()[0],'PAUSED_RECOVERY')
                with self.assertRaises(BoundaryError):authorize_pristine_seed(c,envelope,profiles['publish'])
                with mock.patch('loopn.engineering.supervision.supervised_phase_deadline',return_value=c.clock()+100):
                    authorize_pristine_seed(c,envelope,profiles['publish'])
                    with self.assertRaises(BoundaryError):authorize_pristine_seed(c,envelope,profiles['publish'])
                self.assertLessEqual(c.db.execute('SELECT authorized_until FROM phases').fetchone()[0],c.clock()+100)
                # Offline gate double only: this fixture never binds a kernel
                # admission, opens a worker connection or launches anything.
                with mock.patch('loopn.engineering.contracts.require_native_execution') as admission:
                    self.assertEqual(journal.reserve_supervised(envelope,profiles['publish']),envelope)
                    admission.assert_called_once_with('job_launch',envelope=envelope)
                row=c.db.execute('SELECT simulated,stage FROM m2_runs').fetchone()
                self.assertEqual(tuple(row),(0,'RESERVED'))
                self.assertEqual(c.db.execute('SELECT COUNT(*) FROM attempts').fetchone()[0],1)
            finally:c.close()
            with self.assertRaises(BoundaryError):prepare_dormant_controller(path,profiles['publish'],base_sha='a'*40)
    def test_report_simulation_cannot_become_a_laptop_pass_or_native_enrollment(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as temp:
            report=Report(source_digest='a'*64,simulated=True);report.add('C04','PASS','fixture_result',command_count=1)
            report.write(Path(temp)/'share')
            value=json.loads((Path(temp)/'share/report.json').read_text())
            self.assertFalse(value['native_enrollment']);self.assertFalse(value['unattended_enabled']);self.assertEqual(value['results'][0]['status'],'SKIP')
            with self.assertRaises(BoundaryError):report.add('X','PASS','fixture',hostname='forbidden')
    def test_cleanup_does_not_remove_foreign_replaced_or_secret_resources(self):
        receipt={'path':'/run/loopn-m2-supervision','dev':1,'ino':2,'uid':0,'gid':61022,'mode':0o750,'sha256':None,'created':True}
        self.assertTrue(owned_rollback_candidate(receipt,receipt))
        for changed in ({**receipt,'ino':3},{**receipt,'created':False},{**receipt,'path':'/var/lib/loopn-worker/auth'}):
            self.assertFalse(owned_rollback_candidate(changed,changed if changed['path']!=receipt['path'] else receipt))
    def test_proxy_only_preserves_audit_to_supervisor_and_closes_child_fds(self):
        from loopn.engineering.client_boundary import CODE_MODE_WRAPPER
        from loopn.engineering import code_mode_init
        self.assertIn("'--preserve-fds','1'",CODE_MODE_WRAPPER)
        self.assertIn("'--unshare-all'",CODE_MODE_WRAPPER)
        source=Path(code_mode_init.__file__).read_text()
        self.assertIn('close_fds=True',source);self.assertIn('libc.prctl(4,0,0,0,0)',source)
        self.assertNotIn('pass_fds=',source);self.assertNotIn('auth.json',source)
        self.assertIn("/client/auth.json",PROBE.decode())  # metadata denial only
        self.assertIn('os.O_PATH',PROBE.decode())
        self.assertTrue(all(f.content.decode('utf-8') for f in AUTH_TREE.files))


class ControllerCrossBoundaryRegressions(AgentFixture):
    def test_same_tick_ci_error_retains_waiting_state_and_exclusive_slot(self):
        self.prepare();self.process.completed=True
        # Get verifier ready; its final tick publishes and collects CI in the
        # same call that initially processed a stopped agent result.
        original=self.pipeline.advance
        def fail_after_wait(candidate,policy, *, public_summary):
            self.journal.wait_ci(candidate.envelope)
            raise BoundaryError('collector unavailable')
        self.pipeline.advance=fail_after_wait
        with self.assertRaises(BoundaryError):self.advance()
        self.assertEqual(self.c.db.execute('SELECT stage FROM m2_runs').fetchone()[0],'WAITING_CI')
        self.assertEqual(self.c.read('tasks')[0]['state'],'ACTIVE')
        self.assertEqual(self.c.db.execute('SELECT COUNT(*) FROM m2_slot').fetchone()[0],1)
        self.pipeline.advance=original
    def test_exact_result_guard_runs_before_first_verifier_or_publisher_tick(self):
        self.prepare();self.process.completed=True
        self.coordinator.candidate_guard=mock.Mock(side_effect=BoundaryError('different result'))
        with self.assertRaises(BoundaryError):self.advance()
        self.assertEqual(self.coordinator.candidate_guard.call_count,1)
        self.assertEqual(self.remote.calls,[]);self.assertEqual(self.github.publication.writes,[])
    def test_actor_or_fake_attempt_cannot_reserve_supervised_work(self):
        with mock.patch('os.open',side_effect=AssertionError('IO forbidden')):
            with self.assertRaises(BoundaryError):self.journal.reserve_supervised(self.env,self.profile)
        self.assertEqual(self.c.db.execute('SELECT COUNT(*) FROM m2_runs WHERE simulated=0').fetchone()[0],0)


class SupervisorCleanupAuthorityTests(unittest.TestCase):
    def test_denied_initial_approval_never_stops_any_service(self):
        from loopn.engineering import supervisor
        from contextlib import ExitStack
        p=permit();raw=b'{}';plan={'source_digest':'b'*64,'catalogue_digest':catalogue_digest(),
            'controller_uid':1101,'worker_uid':1102,'controller_gid':1101,'socket_gid':1103,'mode':'initial',
            'approved_actions':list(p.approved_actions),'subjects':[s.__dict__ for s in p.subjects]}
        with ExitStack() as stack:
            for target,value in (('os.getresuid',(0,0,0)),('os.open',99),('os.isatty',True),('os.tcgetpgrp',10),('os.getpgrp',10),
                    ('loopn.engineering.supervisor.installed_release','b'*64),('loopn.engineering.supervisor.root_read',raw),
                    ('loopn.engineering.supervisor.boot_digest','a'*64),('loopn.engineering.acceptance.decode_run_plan',plan)):
                stack.enter_context(mock.patch(target,return_value=value))
            stack.enter_context(mock.patch('os.close'))
            stack.enter_context(mock.patch.object(supervisor.ForegroundSupervisor,'confirm',side_effect=BoundaryError('denied')))
            transition=stack.enter_context(mock.patch.object(supervisor,'systemctl',side_effect=AssertionError('must not mutate any unit')))
            self.assertEqual(supervisor.main(['--reviewed-plan',hashlib.sha256(raw).hexdigest()]),2)
            transition.assert_not_called()


class NativeAcceptanceBoundaryTests(unittest.TestCase):
    """Exercise the actual harness decisions with every external effect recorded."""
    def setUp(self):
        from types import SimpleNamespace
        from loopn.engineering import native_acceptance as native
        self.native=native
        (profiles,boundary,process,worker,client),enrollment=PreparationBindingTests().policies()
        env=acceptance_envelopes(profiles,project_id='a'*32,task_id='b'*32,phase_digest='c'*64,base_sha='a'*40)
        self.plan=build_run_plan('d'*64,profiles,worker,client,FrozenTree((SourceFile('README.md',b'Fixture\n'),)),env,enrollment,mode='retained_auth')
        self.components=(profiles,SimpleNamespace(binding=boundary.binding),object(),boundary.jobs)
        self.client=encode(client).encode()
        self.witness={'command_count':1,'code_mode_observed':True,'refresh_observed':True}
        self.kernel={'code_mode':True,'filesystem':True,'unsafe':False}

    def exercise(self,witness,kernel):
        from contextlib import ExitStack
        stack=ExitStack();self.addCleanup(stack.close)
        stack.enter_context(mock.patch.object(self.native,'native_components',return_value=self.components))
        stack.enter_context(mock.patch('loopn.engineering.supervisor.root_read',side_effect=lambda path,*args:
            self.client if path.endswith('client.json') else (ROOT/'policy/acceptance/m2.pins.json').read_bytes()))
        checkpoint=stack.enter_context(mock.patch('loopn.engineering.supervision.checkpoint'))
        stack.enter_context(mock.patch('loopn.engineering.supervision.kernel_observations',return_value=kernel))
        client=stack.enter_context(mock.patch.object(self.native,'controlled_client',return_value={'report':{'acceptance_witness':witness}}))
        fixed=stack.enter_context(mock.patch.object(self.native,'fixed_container',side_effect=AssertionError('retained mode must not repeat layout jobs')))
        publish=stack.enter_context(mock.patch.object(self.native,'controlled_publication',return_value=('a'*40,'b'*64)))
        return checkpoint,client,fixed,publish

    def test_each_missing_native_auth_witness_blocks_publication(self):
        for witness,kernel in (({**self.witness,'command_count':0},self.kernel),
                ({**self.witness,'code_mode_observed':False},self.kernel),
                (self.witness,{**self.kernel,'code_mode':False}),
                (self.witness,{**self.kernel,'filesystem':False}),
                ({**self.witness,'refresh_observed':False},self.kernel)):
            with self.subTest(witness=witness,kernel=kernel):
                checkpoint,client,fixed,publish=self.exercise(witness,kernel)
                report=Report(source_digest='d'*64,simulated=True)
                self.assertEqual(self.native.run(self.plan,report),3)
                publish.assert_not_called();fixed.assert_not_called()
                self.assertNotIn(mock.call('PUBLISH'),checkpoint.call_args_list)
                self.assertEqual([r['status'] for r in report.document['results'] if r['gate']=='PUBLISH'],['SKIP'])
                self.assertEqual(client.call_args.args[1],'auth')

    def test_unsafe_kernel_observation_blocks_publication(self):
        checkpoint,client,fixed,publish=self.exercise(self.witness,{**self.kernel,'unsafe':True})
        with self.assertRaises(BoundaryError):self.native.run(self.plan,Report(source_digest='d'*64,simulated=True))
        publish.assert_not_called()

    def test_complete_simulation_reaches_one_review_hold_without_enrollment(self):
        checkpoint,client,fixed,publish=self.exercise(self.witness,self.kernel)
        report=Report(source_digest='d'*64,simulated=True)
        self.assertEqual(self.native.run(self.plan,report),0)
        publish.assert_called_once();fixed.assert_not_called()
        self.assertEqual(client.call_count,1)
        self.assertEqual(checkpoint.call_args_list,[mock.call(s) for s in ('AUTH','REFRESH','PUBLISH','CLOSE')])
        self.assertFalse(report.document['native_enrollment']);self.assertFalse(report.document['unattended_enabled'])
        self.assertNotIn('PASS',[r['status'] for r in report.document['results']])


class InstallationPrerequisiteTests(unittest.TestCase):
    def test_unsupported_host_fails_without_install_or_policy_repair(self):
        from contextlib import ExitStack
        from types import SimpleNamespace
        from loopn.engineering.installation import require_installed_prerequisites
        cases=({'version':(3,11,0)}, {'machine':'aarch64'}, {'release':b'ID=ubuntu\nVERSION_ID="22.04"\n'},
            {'systemd':b'systemd 254\n'}, {'space':0})
        for overrides in cases:
            with self.subTest(overrides=overrides),ExitStack() as stack:
                data={'version':(3,12,0),'machine':'x86_64','release':b'ID=ubuntu\nVERSION_ID="24.04"\n',
                    'systemd':b'systemd 255\n','space':11*1024**3,**overrides}
                stack.enter_context(mock.patch('loopn.engineering.installation.sys.version_info',data['version']))
                stack.enter_context(mock.patch('os.uname',return_value=SimpleNamespace(machine=data['machine'])))
                stack.enter_context(mock.patch('loopn.engineering.supervisor.root_read',return_value=data['release']))
                command=stack.enter_context(mock.patch('subprocess.run',return_value=SimpleNamespace(returncode=0,stdout=data['systemd'])))
                stack.enter_context(mock.patch('os.statvfs',return_value=SimpleNamespace(f_bavail=data['space'],f_frsize=1)))
                with self.assertRaises(BoundaryError):require_installed_prerequisites()
                for call in command.call_args_list:self.assertEqual(call.args[0],('/usr/bin/systemctl','--version'))


class ExactVerificationInputTests(unittest.TestCase):
    def test_actual_common_verification_copy_excludes_checkout_metadata(self):
        import shutil,sys
        original_copy=shutil.copytree
        with tempfile.TemporaryDirectory(dir=Path.home()) as temp:
            source=Path(temp)/'input';target=Path(temp)/'output'
            (source/'.git').mkdir(parents=True)
            (source/'.git/HEAD').write_text('Synthetic checkout metadata; not source.\n')
            (source/'README.md').write_text('Tracked source.\n')
            def redirect(src,dst,*args,**kwargs):
                self.assertEqual((src,dst),('/source','/work/src'))
                return original_copy(source,target,*args,**kwargs)
            with mock.patch('shutil.copytree',side_effect=redirect),mock.patch('os.chdir'),mock.patch('unittest.main') as main,mock.patch.object(sys,'path',list(sys.path)):
                # Trusted fixed command only. No discovered repository tests
                # execute in this copy-contract fixture.
                exec(compile(VERIFY_COMMAND[-1],'<reviewed verification command>','exec'),{})
                main.assert_called_once()
            self.assertEqual({p.name for p in target.iterdir()},{'README.md'})
            self.assertEqual((target/'README.md').read_bytes(),(source/'README.md').read_bytes())
