"""Recorded full prefix/pipeline and denial counterexamples; no native agent.

Real SQLite, bounded source IO and authenticated-channel serialization with
recorded cgroups/Podman/GitHub. These are Work simulations, not Ubuntu gates.
"""
import base64
import copy
from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import urllib.parse

from loopn import Controller
from loopn.store import encode
from loopn.engineering.agent import AgentPlan, WorkerAgent, decode_plan, final_result
from loopn.engineering.agent_process import NativeAgentProcess, RecordedAgentProcess, checked_python, RELAY_EXEC
from loopn.engineering.agent_controller import AgentCoordinator
from loopn.engineering.agent_rpc import AgentService, AgentBackend, WorkerRouter, SCHEMA
from loopn.engineering.cgroups import CgroupPolicy, CgroupRegistry, CleanupReceipt
from loopn.engineering.client_boundary import ClientBoundary, CODE_MODE_WRAPPER
from loopn.engineering.client_init import decode as decode_init, main as client_main
from loopn.engineering.collector import GitHubCICollector, CheckoutEvidence
from loopn.engineering.contracts import BoundaryError
from loopn.engineering.github import GitHubClient, Response
from loopn.engineering.journal import EngineeringJournal
from loopn.engineering.jobs import OwnedJobs
from loopn.engineering.model_artifacts import observe, ARTIFACTS
from loopn.engineering.native_policy import CodexClientPolicy
from loopn.engineering.pipeline import EngineeringPipeline
from loopn.engineering.podman import OfflineJobPolicy, PodmanBackend
from loopn.engineering.publication import Publisher
from loopn.engineering.relay import RelayPolicy
from loopn.engineering.relay_entry import main as relay_main
from loopn.engineering.source import GitHubSourceReader
from loopn.engineering.verifier import WorkerVerification
from loopn.engineering.verification import VerificationProfile
from loopn.engineering.worker import WorkerBinding, WorkerLedger, WorkerService, WorkerBackend
from loopn.engineering.worker_process import require_job_arguments, PodmanProcessPolicy
from loopn.engineering.worker_daemon import decode_client_setup
from loopn.engineering.native_policy import WorkerIdentityPolicy
from loopn.engineering.runtime import RuntimeArtifact, RuntimeManifest, OUTPUTS
from loopn.engineering.workspace import FrozenTree, SourceFile, capture
from test_collector import CITransport
from test_jobs import RecordedPodman
from test_native_boundaries import RecordedCgroups
from test_pipeline import CombinedGitHub
from test_worker import RecordedChannel


def events(status='ready'):
    report = {'status': status, 'summary': 'Bounded fixture', 'risks': [], 'tests_reported': []}
    return b'\n'.join(encode(e).encode() for e in (
        {'type':'thread.started','thread_id':'12345678-1234-1234-1234-123456789abc'},
        {'type':'turn.started'}, {'type':'item.completed','item':{'type':'agent_message','text':encode(report)}},
        {'type':'turn.completed'})) + b'\n'


class FullGitHub(CombinedGitHub):
    def __init__(self, policy, baseline, task):
        super().__init__(policy, baseline, task); self.baseline = baseline
    def request(self, method, path, body=None):
        suffix = urllib.parse.urlsplit(path).path.removeprefix('/repos/' + self.profile.full_name)
        if method == 'GET' and suffix.startswith('/git/trees/'):
            return Response(200, {'sha': self.baseline.tree_sha, 'truncated': False, 'tree': [
                {'path': f.path, 'mode': format(f.mode,'o'), 'type':'blob','sha':f.blob_sha,'size':len(f.content)} for f in self.baseline.files]})
        if method == 'GET' and suffix.startswith('/git/blobs/'):
            file = next(f for f in self.baseline.files if f.blob_sha == suffix.rsplit('/',1)[1])
            return Response(200, {'sha':file.blob_sha,'size':len(file.content),'encoding':'base64','content':base64.b64encode(file.content).decode()})
        return super().request(method, path, body)


class AgentFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='loopn-agent-fixture-', dir=Path.home())
        self.root = Path(self.temp.name); self.now = [1000.]
        for name in ('jobs','runtime','auth','relay'): (self.root/name).mkdir(mode=0o700)
        self.binding = WorkerBinding('/run/loopn-fixture/worker.sock',1101,1102)
        self.jobs_policy = OfflineJobPolicy(str(self.root/'jobs'))
        self.cgroup_policy = CgroupPolicy('/sys/fs/cgroup/loopn-worker.service/jobs',self.binding.identity)
        self.relay_policy = RelayPolicy(self.binding.identity,'a'*64,'b'*64)
        self.client = CodexClientPolicy('a'*64,self.binding.identity,self.relay_policy.identity,'sha256:'+'c'*64)
        self.boundary = ClientBoundary(self.binding,self.client,self.relay_policy,self.jobs_policy,self.cgroup_policy.identity,
            'd'*64,str(self.root/'runtime'),str(self.root/'auth'),str(self.root/'relay'),'b'*64)
        self.profile = replace(CITransport().profile,runtime_bundle_digest='a'*64,job_policy_digest=self.jobs_policy.identity,
            worker_binding_digest=self.binding.identity,worker_process_digest='d'*64,cgroup_policy_digest=self.cgroup_policy.identity,
            codex_policy_digest=self.client.identity,native_client_digest=self.boundary.identity,
            verification=VerificationProfile((('/usr/bin/python3','-c','print(1)'),), 'sha256:'+'e'*64))
        self.c = Controller(self.root/'controller.sqlite',clock=lambda:self.now[0]); self.journal = EngineeringJournal(self.c)
        project = self.c.project('Reusable fixture',self.profile.repository_id,self.profile.document)
        self.phase = self.c.phase(project,1,{'scope':{'paths':['src/**'],'network':'none'},'limits':{'max_attempts':1,'runtime_seconds':60},
            'tasks':[{'id':'change','kind':'code','depends_on':[],'acceptance':'bounded fixture'}]})
        self.c.decide(self.c.request_approval(self.phase,'owner'),'owner',grant=True)
        self.task = self.c.read('tasks')[0]['id']; self.env = self.journal.reserve_simulated(self.task,self.profile,base_sha='6'*40)
        self.baseline = FrozenTree((SourceFile('src/main.py',b'value = 1\n'),))
        self.ledger = WorkerLedger(self.root/'worker.sqlite'); self.driver = RecordedCgroups(self.cgroup_policy)
        self.scopes = CgroupRegistry(self.ledger,self.driver)
        self.remote = RecordedPodman(); self.remote.immediate_exit = True
        self.worker = WorkerService(self.ledger,(self.profile,),self.jobs_policy,PodmanBackend(self.remote),binding=self.binding,generation=1,
            clock=lambda:self.now[0],scopes=self.scopes)
        self.process = RecordedAgentProcess(self.scopes,self.boundary,stream=events(),edit=lambda p:(p/'src/main.py').write_bytes(b'value = 2\n'))
        self.agent = WorkerAgent(self.ledger,self.boundary,(self.profile,),self.scopes,self.process,b'# trusted fixture helper\n',clock=lambda:self.now[0])
        self.service = AgentService(self.agent); self.router = WorkerRouter(self.worker,self.service)
        self.channel = RecordedChannel(self.router); self.backend = AgentBackend(self.channel)
        self.jobs = OwnedJobs(self.journal,WorkerBackend(self.channel)); self.verifier = WorkerVerification(self.jobs)
        self.github = FullGitHub(self.profile,self.baseline,self.task)
        self.gh = GitHubClient(self.profile,self.github); self.publisher = Publisher(self.journal,self.profile,self.gh)
        def checkout(revision,run,workflow,jobs):
            return CheckoutEvidence(self.profile.identity,run['id'],run['run_attempt'],self.profile.ci.required[0].workflow_blob_sha,revision.head_sha,(),True)
        self.collector = GitHubCICollector(self.gh,clock=lambda:self.now[0],checkout_observer=checkout)
        self.pipeline = EngineeringPipeline(self.verifier,self.publisher,self.collector)
        self.coordinator = AgentCoordinator(self.journal,self.profile,self.boundary,self.backend,GitHubSourceReader(self.gh),self.pipeline)

    def tearDown(self):
        self.ledger.close(); self.c.close()
        for directory, _, _ in os.walk(self.root): os.chmod(directory,0o700)
        self.temp.cleanup()

    def prepare(self): return self.coordinator.prepare(self.env,prompt='Change the approved source value and report its result.')
    def advance(self): return self.coordinator.advance(self.env,self.jobs_policy,public_summary='A bounded source improvement.')
    def plan(self): return self.service.plans.get(self.env.attempt_id) or self.agent.recover(self.env.attempt_id)


class AgentIntegrationTests(AgentFixture):
    def test_recorded_agent_cleanup_to_frozen_verification_publication_exact_ci(self):
        self.assertEqual(self.prepare().state,'AGENT_RUNNING')
        self.assertEqual(self.advance().state,'AGENT_RUNNING')
        self.assertEqual(self.c.db.execute('SELECT COUNT(*) FROM m2_jobs').fetchone()[0],0)
        self.process.completed = True
        for _ in range(5):
            result = self.advance()
            if result.state == 'AWAITING_MERGE': break
        self.assertEqual(result.state,'AWAITING_MERGE')
        candidate = self.coordinator.candidate(self.env)
        self.assertTrue(candidate.simulated); self.assertEqual(candidate.frozen.files[0].content,b'value = 2\n')
        self.assertEqual(self.driver.kills,[self.env.attempt_id])
        self.assertEqual(self.ledger.db.execute('SELECT state FROM worker_relays').fetchone()[0],'CLOSED')
        self.assertEqual(self.c.db.execute('SELECT COUNT(*) FROM m2_job_stops').fetchone()[0],1)
        self.assertEqual(len(self.github.publication.prs),1)
        self.assertEqual(self.c.read('tasks')[0]['state'],'AWAITING_MERGE')
        self.assertEqual(self.c.db.execute('SELECT COUNT(*) FROM m2_slot').fetchone()[0],1)
        self.assertFalse(any('merge' in suffix for _,suffix,_ in self.github.publication.writes))

    def test_duplicate_prepare_or_start_never_dispatches_again(self):
        self.prepare(); plan = self.plan()
        with self.assertRaises(BoundaryError): self.prepare()
        with self.assertRaises(BoundaryError): self.agent.start(plan)
        self.assertEqual(self.process.started,{self.env.attempt_id})

    def test_cancel_drains_relay_and_agent_before_releasing_slot(self):
        self.prepare(); self.c.cancel(self.task)
        with self.assertRaises(BoundaryError): self.journal.settle_simulated_cancel(self.env)
        self.assertEqual(self.advance().state,'CANCELLED')
        self.assertEqual(self.driver.kills,[self.env.attempt_id])
        self.assertEqual(self.c.db.execute('SELECT COUNT(*) FROM m2_slot').fetchone()[0],0)
        self.assertEqual(self.remote.calls,[])

    def test_lost_start_response_holds_slot_without_relaunch_and_allows_cancel(self):
        self.channel.lose_after = 'START'
        with self.assertRaises(BoundaryError): self.prepare()
        self.assertEqual(self.advance().state,'RECONCILIATION_REQUIRED')
        self.assertEqual(self.process.started,{self.env.attempt_id})
        self.assertEqual(self.c.db.execute('SELECT COUNT(*) FROM m2_slot').fetchone()[0],1)
        self.c.cancel(self.task); self.assertEqual(self.advance().state,'CANCELLED')

    def test_lost_finished_source_reply_can_cancel_without_relaunch_or_publication(self):
        self.prepare(); self.process.completed = True; self.channel.lose_after = 'FINISH'
        with self.assertRaises(BoundaryError): self.advance()
        self.assertEqual(self.agent._row(self.plan())['state'],'FROZEN')
        self.assertEqual(self.advance().state,'RECONCILIATION_REQUIRED')
        self.assertEqual(self.remote.calls,[])
        self.c.cancel(self.task); self.assertEqual(self.advance().state,'CANCELLED')
        self.assertEqual(len(self.process.started),1)

    def test_invalid_finished_report_can_be_cancelled_using_existing_cleanup(self):
        self.prepare(); self.process.stream = b'{}\n'; self.process.completed = True
        with self.assertRaises(BoundaryError): self.advance()
        self.assertEqual(self.agent._row(self.plan())['state'],'FAILED')
        self.c.cancel(self.task); self.assertEqual(self.advance().state,'CANCELLED')
        self.assertEqual(self.driver.kills,[self.env.attempt_id])

    def test_controller_reopen_fences_running_prefix_without_resuming(self):
        self.prepare(); self.coordinator.journal = EngineeringJournal(self.c)
        self.assertEqual(self.advance().state,'RECONCILIATION_REQUIRED')
        self.assertEqual(len(self.process.started),1); self.assertEqual(self.remote.calls,[])

    def test_verifier_cannot_overlap_the_agent_even_with_a_fabricated_stopped_candidate(self):
        from loopn.engineering.workspace import Candidate, gate_change
        self.prepare()
        frozen = capture(Path(self.boundary.paths(self.env)['workspace']))
        policy = self.profile.task_paths(self.env.allowed_paths)
        fake = Candidate(self.env,self.baseline,frozen,policy,gate_change(self.baseline,frozen,policy),True)
        with self.assertRaises(BoundaryError): self.jobs.prepare(fake,self.profile,self.jobs_policy)
        self.assertEqual(self.remote.calls,[])

    def test_worker_restart_cannot_recover_prompt_or_restart_prepared_agent(self):
        plan = self.agent.prepare(self.env,self.baseline,'PRIVATE_SYNTHETIC_PROMPT',1060.)
        self.assertNotIn('PRIVATE_SYNTHETIC_PROMPT',self.ledger.db.execute('SELECT plan FROM worker_jobs').fetchone()[0])
        recovered = self.agent.recover(self.env.attempt_id)
        self.assertEqual(plan.identity,recovered.identity); self.assertEqual(recovered.invocation.stdin,b'')
        self.assertTrue(recovered.cleanup_only)
        with self.assertRaises(BoundaryError): self.agent.start(recovered)
        self.assertTrue(self.agent.finish(recovered,cancel=True).empty)

    def test_source_or_policy_tampering_between_prepare_and_start_is_denied(self):
        plan = self.agent.prepare(self.env,self.baseline,'bounded task',1060.)
        path = Path(self.boundary.paths(self.env)['workspace'])/'src/main.py'; path.write_bytes(b'changed\n')
        with self.assertRaises(BoundaryError): self.agent.start(plan)
        self.assertFalse(self.process.started)

    def test_generation_expiry_and_policy_mismatch_prevent_launch(self):
        plan = self.agent.prepare(self.env,self.baseline,'bounded task',1060.)
        self.ledger.fence(2)
        with self.assertRaises(BoundaryError): self.agent.start(plan)
        self.assertFalse(self.process.started)

    def test_prepared_policy_cannot_add_a_startup_file_or_replace_wrapper(self):
        plan = self.agent.prepare(self.env,self.baseline,'bounded task',1060.)
        path = Path(self.boundary.paths(self.env)['policy']); path.chmod(0o700)
        (path/'unexpected.py').write_bytes(b'# unreviewed\n')
        with self.assertRaises(BoundaryError): self.agent.start(plan)
        self.assertFalse(self.process.started)

    def test_unsafe_source_configuration_stops_before_worker_or_model(self):
        baseline = FrozenTree((SourceFile('.codex/config.toml',b'model = "unreviewed"\n'),))
        with self.assertRaises(BoundaryError): self.agent.prepare(self.env,baseline,'bounded task',1060.)
        self.assertEqual(self.ledger.db.execute('SELECT COUNT(*) FROM worker_jobs').fetchone()[0],0)
        self.assertFalse(self.process.started)

    def test_private_client_environment_contains_no_auth_or_direct_proxy_override(self):
        args,_ = self.boundary.arguments(self.env.attempt_id,self.env,self.profile,self.baseline,prompt='bounded')
        self.assertIn('--network=none',args); self.assertIn('--http-proxy=false',args)
        self.assertIn('--unsetenv-all',args); self.assertIn('--read-only',args)
        self.assertFalse(any('API_KEY=' in arg or 'TOKEN=' in arg or 'PROXY=' in arg for arg in args))
        settings = self.client.settings
        self.assertFalse(settings['permissions.loopn_m2.network.enabled'])
        self.assertTrue(settings['features.code_mode_host']['disable_in_process_fallback'])
        self.assertEqual(settings['shell_environment_policy.inherit'],'none')
        self.assertFalse(settings['features.hooks']); self.assertFalse(settings['features.in_app_browser'])

    def test_invalid_agent_result_cleans_up_but_does_not_verify_or_publish(self):
        self.prepare(); self.process.stream = events().replace(b'"turn.completed"',b'"turn.failed"'); self.process.completed = True
        with self.assertRaises(BoundaryError): self.advance()
        self.assertEqual(self.agent._row(self.plan())['state'],'FAILED')
        self.assertEqual(self.driver.kills,[self.env.attempt_id]); self.assertEqual(self.remote.calls,[])
        self.assertEqual(self.github.publication.writes,[])

    def test_decision_request_retains_owner_boundary_without_verification(self):
        self.process.stream = events('needs_decision'); self.prepare(); self.process.completed = True
        self.assertEqual(self.advance().state,'AWAITING_DECISION')
        self.assertEqual(self.remote.calls,[]); self.assertEqual(self.github.publication.writes,[])
        self.assertEqual(self.c.db.execute('SELECT COUNT(*) FROM m2_slot').fetchone()[0],1)

    def test_live_source_cannot_be_exported_as_independent_candidate(self):
        self.prepare()
        with self.assertRaises(BoundaryError): self.coordinator.candidate(self.env)
        self.assertEqual(self.agent.finish(self.plan()),None)

    def test_relabelled_recording_cannot_become_native(self):
        self.process.simulated = False
        with self.assertRaises(BoundaryError): self.process.start(None,None)
        with self.assertRaises(BoundaryError): WorkerAgent(self.ledger,self.boundary,(self.profile,),self.scopes,self.process,b'')

    def test_durable_native_argument_binding_accepts_only_exact_agent_recipe(self):
        plan = self.agent.prepare(self.env,self.baseline,'bounded task',1060.)
        ident = self.env.attempt_id; row = self.ledger.db.execute('SELECT * FROM worker_jobs WHERE id=?',(ident,)).fetchone()
        require_job_arguments(ident,plan,plan.create_arguments(ident),row)
        bad = plan.create_arguments(ident)[:-1] + ('/unreviewed.py',)
        with self.assertRaises(BoundaryError): require_job_arguments(ident,plan,bad,row)
        with self.assertRaises(BoundaryError): require_job_arguments(ident,plan,('container','start','--attach','--interactive','a'*64),row)
        self.ledger.db.execute('UPDATE worker_jobs SET container_id=? WHERE id=?', ('a'*64,ident))
        row = self.ledger.db.execute('SELECT * FROM worker_jobs WHERE id=?',(ident,)).fetchone()
        require_job_arguments(ident,plan,('container','start','--attach','--interactive','a'*64),row)
        with self.assertRaises(BoundaryError): require_job_arguments(ident,plan,('container','start','a'*64),row)

    def test_cross_attempt_and_changed_recovery_recipe_are_denied(self):
        plan = self.agent.prepare(self.env,self.baseline,'bounded task',1060.)
        raw = json.loads(encode(plan.document)); raw['arguments'].append('--privileged')
        with self.assertRaises(BoundaryError): decode_plan(encode(raw),self.boundary,self.profile)
        with self.assertRaises(BoundaryError): self.boundary.arguments('f'*32,self.env,self.profile,self.baseline,prompt='bounded')

    def test_client_startup_schema_binds_all_local_policies_and_has_no_enable_flag(self):
        manifest = RuntimeManifest('0.163.0','x86_64',tuple(RuntimeArtifact(role,path,'a'*64,64) for role,path in OUTPUTS.items()))
        identity = WorkerIdentityPolicy(self.binding,1102)
        process = PodmanProcessPolicy(self.binding,'e'*64,str(self.root/'worker-home'),str(self.root/'worker-run'),
            self.cgroup_policy.identity,'f'*64,identity.identity,
            tuple((path,'e'*64) for path in ('/usr/bin/conmon','/usr/bin/crun','/usr/bin/newuidmap','/usr/bin/newgidmap')))
        relay = replace(self.relay_policy,runtime_digest=manifest.identity)
        client = replace(self.client,runtime_digest=manifest.identity,outer_network_digest=relay.identity)
        boundary = replace(self.boundary,client=client,relay=relay,worker_process_digest=process.identity)
        profile = replace(self.profile,runtime_bundle_digest=manifest.identity,worker_process_digest=process.identity,
            codex_policy_digest=client.identity,native_client_digest=boundary.identity)
        document = {'schema':'loopn.native-client.v1','client':client.__dict__,'relay':relay.__dict__,
            'paths':{key:getattr(boundary,key) for key in ('runtime_root','auth_root','relay_root')},
            'helper_digest':boundary.helper_digest,'runtime_manifest':manifest.document}
        args = (self.binding,self.jobs_policy,self.cgroup_policy,process,(profile,))
        parsed_boundary, parsed_manifest = decode_client_setup(encode(document).encode(),*args)
        self.assertEqual(parsed_boundary,boundary); self.assertEqual(parsed_manifest.document,manifest.document)
        for change in ({'enable_native':True},{'helper_digest':'f'*64},{'runtime_manifest':{}}, {'client':{**client.__dict__,'image_id':'latest'}}):
            with self.assertRaises(BoundaryError): decode_client_setup(encode({**document,**change}).encode(),*args)


class AgentBoundaryTests(unittest.TestCase):
    def test_native_io_is_closed_before_process_auth_network_or_file_access(self):
        native = object.__new__(NativeAgentProcess)
        with mock.patch('subprocess.Popen',side_effect=AssertionError('process forbidden')), mock.patch('os.open',side_effect=AssertionError('file forbidden')):
            for method,args in ((native.preflight,(None,None)),(native.start,(None,None)),(native.result,(None,)),(native.stop,(None,)),(native.drained,(None,))):
                with self.assertRaises(BoundaryError): method(*args)
            with self.assertRaises(BoundaryError): relay_main([])
            with self.assertRaises(BoundaryError):
                with checked_python('a'*64): pass

    def test_container_helper_refuses_host_before_policy_socket_and_process(self):
        with (mock.patch('os.getpid',return_value=1234), mock.patch('builtins.open',side_effect=AssertionError('file forbidden')),
              mock.patch('socket.socket',side_effect=AssertionError('socket forbidden'))):
            self.assertEqual(client_main(),125)

    def test_wrapper_clears_inherited_descriptors_and_uses_real_private_namespaces(self):
        self.assertIn('os.closerange',CODE_MODE_WRAPPER)
        self.assertIn("'--unshare-all'",CODE_MODE_WRAPPER); self.assertIn("'--clearenv'",CODE_MODE_WRAPPER)
        self.assertNotIn("'--share-net'",CODE_MODE_WRAPPER)
        self.assertNotIn("'--ro-bind','/client'",CODE_MODE_WRAPPER)
        self.assertIn("'--proc','/proc'",CODE_MODE_WRAPPER)

    def test_model_artifact_observer_hashes_only_reviewed_implementation_files(self):
        source = Path(__file__).resolve().parents[1]/'loopn/engineering'
        with tempfile.TemporaryDirectory(prefix='loopn-artifacts-',dir=Path.home()) as temporary:
            root = Path(temporary)
            for name in ARTIFACTS: (root/name).write_bytes((source/name).read_bytes())
            value = observe(root)
            self.assertEqual(len(value),64); self.assertEqual(value,observe(root))
            (root/'client_init.py').write_bytes(b'# changed trusted helper\n')
            self.assertNotEqual(value,observe(root))

    def test_final_message_must_match_strict_terminal_events(self):
        self.assertEqual(final_result(events(),0).status,'ready')
        for stream in (events()+b'{}\n',events().replace(b'"turn.completed"',b'"error"'),b'x'*1048577):
            with self.assertRaises(BoundaryError): final_result(stream,0)

    def test_relay_launcher_self_places_and_requires_release_before_exec(self):
        from types import SimpleNamespace
        class Done(Exception): pass
        for release in (b'R',b''):
            calls = []
            fake = SimpleNamespace(environ={'LANG':'C.UTF-8'},close=lambda fd:calls.append(('close',fd)),
                set_inheritable=lambda fd,v:calls.append(('inheritable',fd,v)),
                write=lambda fd,v:calls.append(('write',fd,v)),read=lambda fd,n:release)
            def execute(path,argv,env): calls.append(('exec',path,argv,env)); raise Done()
            def leave(code): calls.append(('exit',code)); raise Done()
            fake.execve, fake._exit = execute, leave
            fake_sys = SimpleNamespace(argv=['launcher','10','11','12','13','14','-I','-S','-c','trusted'])
            with mock.patch.dict('sys.modules',{'os':fake,'sys':fake_sys}),self.assertRaises(Done):
                exec(compile(RELAY_EXEC,'trusted-relay-launcher','exec'),{})
            self.assertLess(calls.index(('write',13,b'0\n')),calls.index(('write',14,b'A')))
            if release:
                effect = next(c for c in calls if c[0]=='exec')
                self.assertEqual(effect[1],'/proc/self/fd/11'); self.assertEqual(effect[2][0],'python3')
                self.assertNotIn('HOME',effect[3])
            else: self.assertFalse(any(c[0]=='exec' for c in calls))
