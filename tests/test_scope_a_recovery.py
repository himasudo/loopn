"""Offline tests of the shipped operational recovery tool, not Ubuntu acceptance.

Fixtures hash real frozen source and use real temporary descriptor IO/journals.
UID/GID metadata, three large runtime blobs, host queries and service/Podman
execution are explicitly simulated. No system or network operation is allowed.
"""
import copy
import importlib.util
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

REPO=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('scope_a_recover_shipped',REPO/'tools/m2_scope_a_recover.py')
r=importlib.util.module_from_spec(spec);spec.loader.exec_module(r)
from loopn.engineering.installation import local_worker_components


class FixtureFS(r.FS):
    def __init__(self,anchor):
        super().__init__(anchor);self.overrides={};self.kernel_data={};self.pids=[];self.bad_read=set();self.runtime={};self.simulated_sockets=set()
    def inspect(self,fd,path):
        actual=os.fstat(fd);values={k:getattr(actual,k) for k in dir(actual) if k.startswith('st_')}
        uid,gid=0,0
        if path==r.HOME or path.startswith(r.HOME+'/') or path.startswith('/run/loopn-m2-worker/private'):uid=gid=r.WORKER
        if path.startswith('/var/lib/loopn-controller'):uid=gid=r.CONTROLLER
        if path=='/etc/loopn-m2' or path==r.ROOT:uid,gid=0,r.IPC
        if path in (r.CONFIG_FILES[0],r.CONFIG_FILES[1],r.ROOT+'/worker.py',r.ROOT+'/worker-plan.json'):uid,gid=0,r.IPC
        values.update(st_uid=uid,st_gid=gid)
        if path in ('/usr/bin/newuidmap','/usr/bin/newgidmap'):values['st_mode']|=stat.S_ISUID
        values.update(self.overrides.get(path,{}));return SimpleNamespace(**values)
    def read(self,path,*args,**kwargs):
        if path in self.bad_read:raise PermissionError('PRIVATE_PATH_MUST_NOT_LEAK')
        raw,record=super().read(path,*args,**kwargs)
        if path in self.runtime:record.update(self.runtime[path])
        return raw,record
    def kernel(self,path,limit=65536):
        if path not in self.kernel_data:raise FileNotFoundError()
        value=self.kernel_data[path]
        if isinstance(value,Exception):raise value
        return value
    def proc_names(self):return self.pids
    def socket_record(self,path):
        s=self.local(path).lstat();r.need(path in self.simulated_sockets and stat.S_IMODE(s.st_mode)==0o660,'BROKER_SOCKET_CUSTODY')
        return s.st_dev,s.st_ino
    def local(self,path):return Path(self.anchor)/path.lstrip('/')


class FixtureHost(r.Host):
    def __init__(self,fs):
        super().__init__(fs);self.calls=[];self.responses={};self.unit_rows={}
        self.passwd=b'root:x:0:0:root:/root:/bin/bash\nloopn-controller:x:61020:61020::/var/lib/loopn-controller:/usr/sbin/nologin\nloopn-worker:x:61021:61021::/var/lib/loopn-worker:/usr/sbin/nologin\n'
        self.groups=b'root:x:0:\nloopn-controller:x:61020:\nloopn-worker:x:61021:\nloopn-m2-ipc:x:61022:loopn-controller,loopn-worker\n'
    def command(self,argv,seconds=10,limit=1024*1024):
        argv=tuple(argv);self.calls.append(argv)
        if argv in self.responses:
            value=self.responses[argv]
            if isinstance(value,Exception):raise value
            return value
        if argv==('/usr/bin/getent','passwd'):raw=self.passwd
        elif argv==('/usr/bin/getent','group'):raw=self.groups
        elif argv[:2]==('/usr/bin/passwd','--status'):raw=argv[2].encode()+b' L 2026-01-01 0 99999 7 -1\n'
        elif argv==('/usr/bin/systemctl','--version'):raw=b'systemd 255\n'
        elif argv==('/usr/bin/dpkg-query','--show','--showformat=${Version}','podman'):raw=b'4.9.3+ds1-1ubuntu0.2'
        elif argv[:2]==('/usr/bin/dpkg-query','--search'):raw=b'fixture-package: fixed-helper\n'
        elif argv==('/usr/bin/systemctl','stop',r.UNIT):self.unit_rows[r.UNIT]={'LoadState':'not-found'};raw=b''
        else:raise AssertionError('Unexpected host command')
        return {'code':0,'stdout':raw,'stderr_hints':[]}
    def unit(self,name):
        if name in self.unit_rows:
            row=self.unit_rows[name]
            if isinstance(row,Exception):raise row
            return row.copy()
        if name==r.UNIT:return {'LoadState':'not-found'}
        return {'LoadState':'loaded','ActiveState':'inactive','UnitFileState':'static','DropInPaths':'','FragmentPath':'/etc/systemd/system/'+name}
    def components(self,pins):return local_worker_components(pins)


class SimulatedSocket:
    """Work denies AF_UNIX creation. Simulate the socket syscall surface only."""
    def __init__(self,fs,*args,**kwargs):self.fs=fs;self.closed=False
    def bind(self,path):
        # Exercise the artifact's descriptor-bound bind pathname exactly.
        import re
        match=re.fullmatch(r'/proc/self/fd/([0-9]+)/approval.sock',path)
        if match is None:raise AssertionError('Socket bind is not descriptor-bound')
        fd=os.open('approval.sock',os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600,dir_fd=int(match[1]));os.close(fd)
        self.fs.simulated_sockets.add(r.ROOT+'/approval.sock')
    def listen(self,*args):pass
    def settimeout(self,*args):pass
    def close(self):self.closed=True
    def connect(self,*args):raise ConnectionRefusedError()
    def __enter__(self):return self
    def __exit__(self,*args):self.close()


class Fixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        archive=Path(os.environ.get('LOOPN_RECOVERY_BASELINE_ARCHIVE',str(REPO.parent/'Loopn_M2_Scope_A_Review_r3/Loopn_M2_Scope_A_Source.tar.gz')))
        raw=archive.read_bytes()
        if r.digest(raw)!=r.CONTRACT['source_archive_sha256']:raise AssertionError('Frozen baseline archive differs')
        cls.source={}
        with tarfile.open(archive,'r:gz') as tf:
            for member in tf.getmembers():
                if member.isfile():cls.source[member.name]=tf.extractfile(member).read()
        cls.script=(REPO/'tools/m2_scope_a_recover.py').read_bytes()
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='loopn-recovery-offline-');self.addCleanup(self.temp.cleanup)
        self.fs=FixtureFS(self.temp.name);self.host=FixtureHost(self.fs)
        self.addCleanup(patch.stopall)
        patch.object(r.os,'fchown',lambda *a,**k:None).start()
        patch.object(r.os,'chown',lambda *a,**k:None).start()
        patch.object(r.os,'geteuid',lambda:0).start()
        patch.object(r.socket,'socket',lambda *a,**k:SimulatedSocket(self.fs,*a,**k)).start()
        for path,e in r.CONTRACT['receipt_directory_catalogue'].items():self.mkdir(path,e['mode'])
        for path,e in r.CONTRACT['receipt_file_catalogue'].items():
            if path.startswith('/opt/loopn/'):
                name=path[len('/opt/loopn/'):];content=self.source[name]
                self.assertEqual(r.digest(content),e['sha256']);self.assertEqual(len(content),e['size'])
            elif path.startswith('/etc/systemd/'):
                content=self.source['ops/reviewed/'+path.rsplit('/',1)[1]]
            else:
                content=b'INERT_RUNTIME_FIXTURE';self.fs.runtime[path]={'size':e['size'],'sha256':e['sha256']}
            self.put(path,content,e['mode'])
        self.mkdir('/usr/bin');self.mkdir('/usr/lib');self.mkdir('/proc');self.mkdir('/sys/fs/cgroup');self.mkdir('/var/tmp');self.mkdir('/opt');self.mkdir('/run')
        elf=b'\x7fELF\x02\x01\x01'+b'\x00'*11+(62).to_bytes(2,'little')+b'\x00'*44
        for program in (*r.HELPERS,'/usr/bin/systemctl','/usr/bin/systemd-run','/usr/bin/dpkg-query','/usr/bin/getent','/usr/bin/passwd'):
            self.put(program,elf,0o755)
        self.put('/usr/lib/os-release',b'ID=ubuntu\nVERSION_ID="24.04"\n')
        self.put('/etc/nsswitch.conf',b'passwd: files systemd\ngroup: files systemd\nsubid: files\n')
        for name in ('subuid','subgid'):self.put('/etc/'+name,b'owner:300000:65536\nloopn-worker:200000:65536\n')
        self.fs.kernel_data['/sys/fs/cgroup/cgroup.controllers']=b'cpu memory pids\n'
        self.pins={path:r.digest(elf) for path in r.HELPERS}
        binding,_,_,_,process=self.host.components(self.pins);self.process=process
        self.put(r.CONFIG_FILES[0],r.canonical(self.pins),0o440)
        self.put(r.CONFIG_FILES[1],r.canonical({'schema':'loopn.approved-image-stage.v1','process':{**process.__dict__,'binding':binding.__dict__}}),0o440)
        for path,data in zip(r.CONFIG_FILES[2:],process.configuration.values()):self.put(path,data,0o600)
        self.receipt={'schema':'loopn.scope-a-receipt.v1','plan_sha256':r.CONTRACT['plan_sha256'],'source_digest':r.CONTRACT['source_digest'],'status':'PARTIAL',
            'actions':[{'operation':name,'state':'INTENT' if i==103 else 'OBSERVED'} for i,name in enumerate(r.CONTRACT['expected_actions'])],
            'files':[self.fs.read(path,320*1024**2,keep=False)[1] for path in r.CONTRACT['receipt_file_catalogue']],
            'directories':[self.fs.record_dir(path) for path in r.CONTRACT['receipt_directory_catalogue']]}
        self.save_receipt();self.original=self.fs.local(r.BASE_RECEIPT).read_bytes()
        self.plan={'schema':'loopn.scope-a-recovery-plan.v1','scope':'A_IMAGE_RECOVERY_ONLY','artifact_sha256':r.digest(self.script),
            'approved_design_sha256':'54ea61156817937f54f1492320f41315de88dadccbc42e2a2609439b3d89586b',
            'original_plan_sha256':r.CONTRACT['plan_sha256'],'original_source_digest':r.CONTRACT['source_digest'],'additional_spend':0}
    def mkdir(self,path,mode=0o755):
        target=self.fs.local(path);target.mkdir(parents=True,exist_ok=True);target.chmod(mode)
    def put(self,path,data,mode=0o644):
        target=self.fs.local(path);target.parent.mkdir(parents=True,exist_ok=True)
        if target.exists():target.chmod(0o600)
        target.write_bytes(data);target.chmod(mode)
    def save_receipt(self):self.put(r.BASE_RECEIPT,r.canonical(self.receipt),0o600)
    def verify(self,postflight=False):
        self.verifier=r.Verifier(self.fs,self.host);return self.verifier.verify(postflight=postflight)
    def rejected(self,check):
        with self.assertRaises(r.Stop) as result:self.verify()
        rows={row['check_id']:row for row in self.verifier.checks.rows}
        self.assertIn(check,rows);self.assertEqual(rows[check]['status'],'FAIL');return rows
    def owned(self,nonce='a'*32,active='active'):
        return dict(LoadState='loaded',ActiveState=active,Transient='yes',Description='Loopn M2 Scope A image '+nonce,
            User='loopn-worker',Group='loopn-worker',DropInPaths='',ControlGroup='/system.slice/'+r.UNIT,MainPID='123',
            Restart='no',KillMode='control-group',Delegate='no',TasksMax='512',MemoryMax=str(1536*1024**2),
            CPUQuotaPerSecUSec='2s',RuntimeMaxUSec='3min 40s',TimeoutStopUSec='5s',SendSIGKILL='yes',Type='exec',SupplementaryGroups='loopn-m2-ipc',WorkingDirectory=r.HOME,UMask='0077')


class CurrentState(Fixture):
    def test_exact_frozen_receipt_and_current_state(self):
        value=self.verify();self.assertEqual(len(value['files']),68);self.assertEqual(len(value['directories']),28)
        self.assertEqual(len(value['generated']['files']),4);self.assertEqual(value['stores']['RUNROOT'],{'state':'ABSENT'})
        self.assertFalse(self.fs.exists(r.ROOT));self.assertEqual(self.fs.local(r.BASE_RECEIPT).read_bytes(),self.original)
        self.assertFalse(any('podman' in c[0] for c in self.host.calls))
    def test_independent_file_unit_and_both_storage_failures(self):
        self.put('/opt/loopn/bin/loopn-worker',b'MODIFIED')
        self.host.unit_rows[r.WORKER_UNITS[0]]={'LoadState':'loaded','ActiveState':'active'}
        for path in (r.GRAPH,r.RUN):self.mkdir(path,0o700);self.put(path+'/known',b'UNREVIEWED')
        rows=self.rejected('R02_FILE_005')
        for check in ('R05_WORKER_UNIT_1','R07_GRAPHROOT','R07_RUNROOT'):self.assertEqual(rows[check]['status'],'FAIL')
        self.assertFalse(self.fs.exists(r.ROOT))
    def test_receipt_wrong_action_is_not_adopted(self):
        self.receipt['actions'][4]['operation']='wrong';self.save_receipt();self.rejected('R01_PARTIAL_RECEIPT')
    def test_receipt_completed_is_not_partial(self):
        self.receipt['status']='INSTALLED_NATIVE_DISABLED';self.save_receipt();self.rejected('R01_PARTIAL_RECEIPT')
    def test_receipt_duplicate_file_and_bad_inode(self):
        self.receipt['files'][0]['ino']=0;self.save_receipt();self.rejected('R01_PARTIAL_RECEIPT')
    def test_receipt_custody(self):
        self.fs.local(r.BASE_RECEIPT).chmod(0o640);self.rejected('R01_PARTIAL_RECEIPT')
    def test_replaced_object_same_bytes_rejected(self):
        path='/opt/loopn/bin/loopn-worker';p=self.fs.local(path);content=p.read_bytes();p.rename(p.with_name('old'))
        self.put(path,content);self.rejected('R02_FILE_005')
    def test_runtime_pin_not_assumed_from_presence(self):
        self.fs.runtime[r.HOME+'/runtime/codex']['sha256']='0'*64
        index=list(r.CONTRACT['receipt_file_catalogue']).index(r.HOME+'/runtime/codex')+1
        self.rejected('R02_FILE_'+format(index,'03d'))
    def test_source_symlink_rejected(self):
        p=self.fs.local('/opt/loopn/bin/loopn-worker');p.unlink();p.symlink_to('loopn-m2-bind');self.rejected('R02_FILE_005')
    def test_source_hardlink_rejected(self):
        p=self.fs.local('/opt/loopn/bin/loopn-worker');os.link(p,p.with_name('extra'));self.rejected('R02_FILE_005')
    def test_directory_owner_prevents_source_import(self):
        self.fs.overrides['/opt/loopn']={'st_uid':1234}
        with patch.object(self.host,'components',side_effect=AssertionError('must not import')):
            rows=self.rejected('R02_SOURCE_SET');self.assertEqual(rows['R03_POLICY_RECIPE']['status'],'SKIP')
    def test_bad_generated_files_independent(self):
        for path in r.CONFIG_FILES[1:]:self.put(path,b'wrong',0o440 if path.startswith('/etc/') else 0o600)
        rows=self.rejected('R03_POLICY_2')
        self.assertEqual(rows['R03_POLICY_3']['status'],'FAIL');self.assertEqual(rows['R03_POLICY_4']['status'],'FAIL')
    def test_bad_helper_hash_and_other_helper_custody(self):
        self.put('/usr/bin/podman',b'wrong',0o755);self.fs.overrides['/usr/bin/conmon']={'st_uid':1234}
        rows=self.rejected('R03_HELPER_1');self.assertEqual(rows['R03_HELPER_3']['status'],'FAIL')
    def test_unknown_policy_entries(self):
        self.put(r.HOME+'/.loopn-policy/extra',b'not allowed');self.rejected('R03_CONFIGURATION_SET')
    def test_nss_network_provider_blocks_queries_but_not_subids(self):
        self.put('/etc/nsswitch.conf',b'passwd: files ldap\ngroup: files\n')
        self.put('/etc/subgid',b'loopn-worker:200000:65536\nforeign:210000:1\n')
        rows=self.rejected('R04_NSS_PROVIDERS');self.assertEqual(rows['R04_SUBGID']['status'],'FAIL')
        self.assertFalse(any(c[0] in ('/usr/bin/getent','/usr/bin/passwd') for c in self.host.calls))
    def test_conflicting_account_identity(self):
        self.host.passwd+=b'foreign:x:61021:999::/tmp:/bin/bash\n';self.rejected('R04_ACCOUNT_2')
    def test_host_primary_id_uses_mapped_range(self):
        self.host.passwd+=b'foreign:x:240000:999::/tmp:/bin/bash\n';self.rejected('R04_PRIMARY_EXCLUSION')
    def test_foreign_group_membership(self):
        self.host.groups+=b'other:x:90:loopn-worker\n';self.rejected('R04_GROUP_EXCLUSION')
    def test_unlocked_account(self):
        self.host.responses[('/usr/bin/passwd','--status','loopn-worker')]={'code':0,'stdout':b'loopn-worker P\n','stderr_hints':[]}
        self.rejected('R04_PASSWORD_2')
    def test_subuid_numeric_alias(self):
        self.put('/etc/subuid',b'loopn-worker:200000:65536\n61021:300000:1\n');self.rejected('R04_SUBUID')
    def test_subid_overlap_and_duplicate_checked_independently(self):
        self.put('/etc/subuid',b'loopn-worker:200000:65536\nforeign:199999:2\n')
        self.put('/etc/subgid',b'loopn-worker:200000:65536\nloopn-worker:200000:65536\n')
        rows=self.rejected('R04_SUBUID');self.assertEqual(rows['R04_SUBGID']['status'],'FAIL')
    def test_unit_override(self):
        self.mkdir('/etc/systemd/system/service.d');self.rejected('R05_WORKER_UNIT_1')
    def test_activation_link(self):
        self.mkdir('/etc/systemd/system/multi-user.target.wants')
        self.fs.local('/etc/systemd/system/multi-user.target.wants/'+r.WORKER_UNITS[0]).symlink_to('../'+r.WORKER_UNITS[0])
        self.rejected('R05_WORKER_UNIT_1')
    def test_uncollected_image_unit(self):
        self.host.unit_rows[r.UNIT]=self.owned();self.rejected('R05_IMAGE_UNIT')
    def test_related_mapped_process(self):
        self.fs.pids=['123'];self.fs.kernel_data['/proc/123/status']=b'Uid:\t240001 240001 240001 240001\nGid:\t99 99 99 99\nGroups:\t99\n'
        self.rejected('R05_PROCESS_SNAPSHOT')
    def test_unavailable_process_metadata_fails_closed(self):
        self.fs.pids=['123'];self.fs.kernel_data['/proc/123/status']=PermissionError('private')
        self.rejected('R05_PROCESS_SNAPSHOT')
    def test_populated_cgroup(self):
        p='/sys/fs/cgroup/system.slice/'+r.WORKER_UNITS[0];self.mkdir(p);self.fs.kernel_data[p+'/cgroup.events']=b'populated 1\n'
        self.rejected('R05_CGROUP_1')
    def test_later_scope_and_unknown_home_state(self):
        self.put('/etc/loopn-m2/enrollment.json',b'NO SECRET READ');self.put(r.HOME+'/unknown',b'NO SECRET READ')
        rows=self.rejected('R06_ABSENT_3');self.assertEqual(rows['R06_NAMESPACE_4']['status'],'FAIL')
    def test_stores_verified_empty(self):
        for path in (r.GRAPH,r.RUN):self.mkdir(path,0o700)
        result=self.verify();self.assertTrue(all(v['state']=='VERIFIED_EMPTY' for v in result['stores'].values()))
    def test_graphroot_symlink(self):
        self.fs.local(r.GRAPH).symlink_to('/tmp');self.rejected('R07_GRAPHROOT')
    def test_runroot_wrong_custody(self):
        self.mkdir(r.RUN,0o755);self.rejected('R07_RUNROOT')
    def test_store_parent_unsafe_does_not_abort_other_checks(self):
        self.fs.overrides['/run/loopn-m2-worker/private']={'st_uid':1234}
        rows=self.rejected('R07_RUNROOT');self.assertIn('R08_CGROUP_V2',rows)
    def test_cgroup_v2_unavailable(self):
        del self.fs.kernel_data['/sys/fs/cgroup/cgroup.controllers'];self.rejected('R08_CGROUP_V2')
    def test_prior_recovery_namespace_is_never_adopted(self):
        self.mkdir(r.ROOT,0o750);self.put(r.ROOT+'/unknown',b'PRESERVE')
        self.rejected('R09_NO_PRIOR_RECOVERY');self.assertEqual(self.fs.local(r.ROOT+'/unknown').read_bytes(),b'PRESERVE')
    def test_public_report_contains_no_private_paths_or_values(self):
        self.fs.bad_read.add('/opt/loopn/bin/loopn-worker');self.rejected('R02_FILE_005')
        raw=r.canonical(r.safe_report(r.Stop('NOT/SAFE','secret-value'),self.verifier.checks))
        for private in (self.temp.name.encode(),b'PRIVATE_PATH',b'/opt/',b'secret-value'):self.assertNotIn(private,raw)



class TerminalFixture:
    def __init__(self,callback=None):self.approvals=[];self.callback=callback;self.alive=True
    def live(self):return self.alive
    def confirm(self,*values):
        self.approvals.append(values)
        if self.callback:self.callback()


class RecoveryTransaction(Fixture):
    def run_mock(self,fail_phase=None,exit_code=0,cleanup_conflict=False,terminal=None,**kwargs):
        fixture=self;instances=[];original_broker=r.Broker;self.capture_calls=[]
        class SupervisedBroker(original_broker):
            def start(broker):
                instances.append(broker);fixture.host.unit_rows[r.UNIT]=fixture.owned(broker.nonce)
                fixture.fs.kernel_data['/proc/123/cgroup']=('0::/system.slice/'+r.UNIT+'\n').encode()
        def simulated_manager(argv,**options):
            self.capture_calls.append((argv,options));broker=instances[-1]
            self.assertEqual(argv,r.image_arguments(broker.nonce))
            try:
                for i,phase in enumerate(r.PHASES,1):
                    request={'schema':'loopn.scope-a-worker-event.v1','nonce':broker.nonce,'seq':i,'phase':phase,
                        'ok':phase!=fail_phase,'code':0 if phase in ('I31_PULL_EXIT','I41_INSPECT_EXIT') else None,
                        'hints':[],'image_id':r.IMAGE_ID if phase=='I42_IMAGE_ID' and phase!=fail_phase else None,
                        'reason':'SPAWN_ERROR' if phase==fail_phase else 'NONE'}
                    if phase=='I30_PULL':
                        self.mkdir(r.GRAPH,0o700);self.mkdir(r.RUN,0o700);self.put(r.GRAPH+'/fixture-image-metadata',b'INERT_MOCK_IMAGE')
                    try:broker.accept_request(request,123,r.WORKER,r.WORKER)
                    except r.Stop as error:broker.failure=error;raise
                return {'code':exit_code,'stdout':r.canonical({'image_id':r.IMAGE_ID,'container_executed':False}),'stderr_hints':[]}
            finally:
                self.host.unit_rows[r.UNIT]=self.owned('f'*32) if cleanup_conflict else {'LoadState':'not-found'}
        with patch.object(r,'Broker',SupervisedBroker),patch.object(r,'capture',side_effect=simulated_manager):
            return r.run_recovery(self.fs,self.host,self.plan,self.script,terminal or TerminalFixture(),**kwargs)
    def assert_original(self):self.assertEqual(self.fs.local(r.BASE_RECEIPT).read_bytes(),self.original)
    def test_complete_operational_transaction_and_readonly_acceptance_chain(self):
        state=r.MutationState();value=self.run_mock(state=state)
        self.assertTrue(state.begun and state.completed);self.assertFalse(value['native_execution_enabled']);self.assert_original()
        check=r.read_completion(self.fs,self.host,self.plan,self.script)
        self.assertTrue(check['scope_a_chain_verified']);self.assertEqual(check['original_receipt_status'],'PARTIAL')
        self.assertEqual(len(self.capture_calls),1);self.assertEqual(value['pull_invocations'],1)
    def test_confirmation_binds_actual_receipt_artifact_and_snapshot(self):
        terminal=TerminalFixture();self.run_mock(terminal=terminal)
        approval=terminal.approvals[0]
        self.assertEqual(approval[0],r.digest(r.canonical(self.plan)));self.assertEqual(approval[2],r.digest(self.original))
        self.assertEqual(approval[1],r.digest(self.fs.read(r.PRIVATE+'/snapshot.json')[0]))
    def test_snapshot_change_after_confirmation_starts_no_recovery(self):
        terminal=TerminalFixture(lambda:self.put('/etc/subuid',b'owner:400000:65536\nloopn-worker:200000:65536\n'))
        state=r.MutationState()
        with self.assertRaisesRegex(r.Stop,'R10_SNAPSHOT_CHANGED'):self.run_mock(terminal=terminal,state=state)
        self.assertFalse(state.begun);self.assertFalse(self.fs.exists(r.ROOT));self.assertEqual(self.capture_calls,[])
    def test_explicit_confirmation_denied_has_no_host_effect(self):
        def reject():raise r.Stop('R10_EXACT_CONFIRMATION_REQUIRED')
        state=r.MutationState()
        with self.assertRaises(r.Stop):self.run_mock(terminal=TerminalFixture(reject),state=state)
        self.assertFalse(state.begun);self.assertFalse(self.fs.exists(r.ROOT))
    def _assert_phase_failure(self,phase):
        state=r.MutationState()
        with self.assertRaises(r.Stop) as error:self.run_mock(fail_phase=phase,state=state)
        self.assertEqual(error.exception.check_id,phase);self.assertTrue(state.begun);self.assertFalse(state.completed)
        self.assertFalse(self.fs.exists(r.PRIVATE+'/completion.json'));self.assert_original()
    def test_systemd_nonzero_is_separate_from_worker_stage(self):
        state=r.MutationState()
        with self.assertRaisesRegex(r.Stop,'I10_SYSTEMD_START_OR_EARLY_EXIT'):self.run_mock(exit_code=1,state=state)
        self.assertTrue(state.begun);self.assertFalse(state.completed);self.assert_original()
    def test_cleanup_foreign_nonce_never_stopped(self):
        with self.assertRaisesRegex(r.Stop,'I50_UNIT_OWNERSHIP_UNCONFIRMED'):self.run_mock(cleanup_conflict=True)
        self.assertNotIn(('/usr/bin/systemctl','stop',r.UNIT),self.host.calls);self.assertFalse(self.fs.exists(r.PRIVATE+'/completion.json'))
    def test_primary_failure_not_masked_by_cleanup_uncertainty(self):
        with self.assertRaises(r.Stop) as error:self.run_mock(fail_phase='I31_PULL_EXIT',cleanup_conflict=True)
        self.assertEqual(error.exception.check_id,'I31_PULL_EXIT');self.assertEqual(error.exception.cleanup_check,'I50_UNIT_OWNERSHIP_UNCONFIRMED')
    def test_second_invocation_never_replays(self):
        self.run_mock();before={p.relative_to(self.fs.local(r.ROOT)):p.read_bytes() for p in self.fs.local(r.PRIVATE).iterdir()}
        state=r.MutationState()
        with self.assertRaises(r.Stop):self.run_mock(state=state)
        self.assertFalse(state.begun);self.assertEqual(self.capture_calls,[])
        after={p.relative_to(self.fs.local(r.ROOT)):p.read_bytes() for p in self.fs.local(r.PRIVATE).iterdir()};self.assertEqual(before,after)
    def test_interrupted_first_journal_write_stays_consumed(self):
        state=r.MutationState();original=self.fs.atomic_new
        def fail(path,*args,**kwargs):
            if path.endswith('/snapshot.json'):raise OSError('PRIVATE_WRITE_ERROR')
            return original(path,*args,**kwargs)
        with patch.object(self.fs,'atomic_new',side_effect=fail):
            with self.assertRaises(OSError):self.run_mock(state=state)
        self.assertTrue(state.begun);self.assertTrue(self.fs.exists(r.ROOT));self.assertEqual(self.capture_calls,[]);self.assert_original()
    def test_interrupted_event_preserves_pending_file(self):
        state=r.MutationState();original=self.fs.atomic_new
        def fail(path,*args,**kwargs):
            if path.endswith('event-0002.json'):
                self.fs.new_file(r.PRIVATE+'/.pending-test',b'PARTIAL');raise KeyboardInterrupt()
            return original(path,*args,**kwargs)
        with patch.object(self.fs,'atomic_new',side_effect=fail):
            with self.assertRaises(KeyboardInterrupt):self.run_mock(state=state)
        self.assertTrue(state.begun);self.assertTrue(self.fs.exists(r.PRIVATE+'/.pending-test'));self.assertFalse(self.fs.exists(r.PRIVATE+'/completion.json'))
    def test_tampered_completion_nonce_is_rejected(self):
        self.run_mock();value=r.decode(self.fs.read(r.PRIVATE+'/completion.json')[0]);value['nonce']='f'*32
        self.put(r.PRIVATE+'/completion.json',r.canonical(value),0o600)
        with self.assertRaisesRegex(r.Stop,'CHAIN_ORIGINAL_SNAPSHOT_CHANGED'):r.read_completion(self.fs,self.host,self.plan,self.script)
    def test_tampered_worker_plan_is_rejected(self):
        self.run_mock();self.put(r.ROOT+'/worker-plan.json',b'{}',0o440)
        with self.assertRaisesRegex(r.Stop,'CHAIN_WORKER_PLAN'):r.read_completion(self.fs,self.host,self.plan,self.script)
    def test_torn_record_and_extra_record_rejected(self):
        self.run_mock();self.put(r.PRIVATE+'/.pending-interrupted',b'partial',0o600)
        with self.assertRaisesRegex(r.Stop,'CHAIN_UNKNOWN_OR_INTERRUPTED_RECORD'):r.read_completion(self.fs,self.host,self.plan,self.script)
    def test_event_chain_replay_rejected(self):
        self.run_mock();event=r.decode(self.fs.read(r.PRIVATE+'/event-0003.json')[0]);event['seq']=2
        self.put(r.PRIVATE+'/event-0003.json',r.canonical(event),0o600)
        with self.assertRaisesRegex(r.Stop,'CHAIN_EVENT_LINK'):r.read_completion(self.fs,self.host,self.plan,self.script)
    def test_original_receipt_cannot_be_promoted_or_modified(self):
        self.run_mock();self.receipt['status']='INSTALLED_NATIVE_DISABLED';self.save_receipt()
        with self.assertRaises(r.Stop):r.read_completion(self.fs,self.host,self.plan,self.script)
    def test_current_image_storage_change_rejected_without_podman(self):
        self.run_mock();self.put(r.GRAPH+'/fixture-image-metadata',b'CHANGED')
        with self.assertRaisesRegex(r.Stop,'CHAIN_CURRENT_STATE_CHANGED'):r.read_completion(self.fs,self.host,self.plan,self.script)
        self.assertFalse(any(c[0]=='/usr/bin/podman' for c in self.host.calls))
    def test_completion_committed_flag_survives_reader_failure(self):
        state=r.MutationState()
        with patch.object(r,'read_completion',side_effect=r.Stop('CHAIN_TEST_FAILURE')):
            with self.assertRaises(r.Stop):self.run_mock(state=state)
        self.assertFalse(state.completed);self.assertTrue(state.sealed);self.assertTrue(self.fs.exists(r.PRIVATE+'/completion.json'))
        self.assertEqual(r.safe_report(r.Stop('CHAIN_TEST_FAILURE'),begun=state.begun,completed=state.completed,sealed=state.sealed)['status'],'MANUAL_REQUIRED')


class DescriptorJournal(Fixture):
    def test_atomic_record_never_replaces_existing(self):
        self.mkdir(r.ROOT,0o750);self.mkdir(r.PRIVATE,0o700);self.put(r.PRIVATE+'/existing.json',b'OLD',0o600)
        with self.assertRaises(FileExistsError):self.fs.atomic_new(r.PRIVATE+'/existing.json',b'NEW')
        self.assertEqual(self.fs.local(r.PRIVATE+'/existing.json').read_bytes(),b'OLD')
        self.assertTrue(any(p.name.startswith('.pending-') for p in self.fs.local(r.PRIVATE).iterdir()))
    def test_parent_symlink_never_followed(self):
        self.fs.local(r.ROOT).symlink_to('/tmp')
        with self.assertRaises((r.Stop,OSError)):self.fs.new_file(r.ROOT+'/MUST_NOT_EXIST',b'NO')
    def test_journal_existing_namespace_never_adopted(self):
        snapshot=self.verify();self.mkdir(r.ROOT,0o750);state=r.MutationState()
        with self.assertRaises(FileExistsError):r.Journal(self.fs,self.plan,self.script,snapshot,'a'*32,state)
        self.assertFalse(state.begun)
    def test_interrupted_link_preserves_temp(self):
        self.mkdir(r.ROOT,0o750);self.mkdir(r.PRIVATE,0o700)
        with patch.object(r.os,'link',side_effect=OSError('private')):
            with self.assertRaises(OSError):self.fs.atomic_new(r.PRIVATE+'/record.json',b'NEW')
        self.assertFalse(self.fs.exists(r.PRIVATE+'/record.json'));self.assertEqual(len(self.fs.entries(r.PRIVATE)),1)
    def test_interrupted_fsync_never_reports_success(self):
        self.mkdir(r.ROOT,0o750);self.mkdir(r.PRIVATE,0o700)
        with patch.object(r.os,'fsync',side_effect=OSError('private')):
            with self.assertRaises(OSError):self.fs.atomic_new(r.PRIVATE+'/record.json',b'NEW')
        self.assertFalse(self.fs.exists(r.PRIVATE+'/record.json'))
    def test_interrupted_temp_unlink_preserves_both_names(self):
        self.mkdir(r.ROOT,0o750);self.mkdir(r.PRIVATE,0o700)
        with patch.object(r.os,'unlink',side_effect=OSError('private')):
            with self.assertRaises(OSError):self.fs.atomic_new(r.PRIVATE+'/record.json',b'NEW')
        self.assertTrue(self.fs.exists(r.PRIVATE+'/record.json'));self.assertEqual(len(self.fs.entries(r.PRIVATE)),2)
        with self.assertRaises(r.Stop):self.fs.read(r.PRIVATE+'/record.json') # nlink=2 remains fail closed


class BrokerAndCleanup(Fixture):
    def setUp(self):
        super().setUp();self.nonce='a'*32;self.mkdir(r.ROOT,0o750)
        self.journal=SimpleNamespace(event=lambda *a:None)
        self.host.unit_rows[r.UNIT]=self.owned(self.nonce)
        self.fs.kernel_data['/proc/123/cgroup']=('0::/system.slice/'+r.UNIT+'\n').encode()
        self.broker=r.Broker(self.fs,self.host,self.journal,self.nonce,lambda:True);self.addCleanup(self.broker.close)
    def request(self,phase='I20_IDENTITY',seq=1,**changes):
        value={'schema':'loopn.scope-a-worker-event.v1','nonce':self.nonce,'seq':seq,'phase':phase,'ok':True,'code':None,'hints':[],'image_id':None,'reason':'NONE'}
        value.update(changes);return value
    def test_peer_uid_denied(self):
        with self.assertRaisesRegex(r.Stop,'BROKER_WORKER_PEER'):self.broker.accept_request(self.request(),123,1000,r.WORKER)
    def test_peer_gid_denied(self):
        with self.assertRaisesRegex(r.Stop,'BROKER_WORKER_PEER'):self.broker.accept_request(self.request(),123,r.WORKER,1000)
    def test_peer_pid_is_bound_to_systemd_mainpid(self):
        with self.assertRaisesRegex(r.Stop,'BROKER_MAIN_PROCESS'):self.broker.accept_request(self.request(),124,r.WORKER,r.WORKER)
    def test_peer_cgroup_denied(self):
        self.fs.kernel_data['/proc/123/cgroup']=b'0::/other\n'
        with self.assertRaisesRegex(r.Stop,'BROKER_PROCESS_CGROUP'):self.broker.accept_request(self.request(),123,r.WORKER,r.WORKER)
    def test_manager_nonce_denied(self):
        self.host.unit_rows[r.UNIT]=self.owned('b'*32)
        with self.assertRaisesRegex(r.Stop,'I50_UNIT_OWNERSHIP_UNCONFIRMED'):self.broker.accept_request(self.request(),123,r.WORKER,r.WORKER)
    def test_event_replay_denied(self):
        self.broker.accept_request(self.request(),123,r.WORKER,r.WORKER)
        with self.assertRaisesRegex(r.Stop,'BROKER_EVENT_ORDER'):self.broker.accept_request(self.request(),123,r.WORKER,r.WORKER)
    def test_reordered_phase_denied(self):
        with self.assertRaisesRegex(r.Stop,'BROKER_EVENT_ORDER'):self.broker.accept_request(self.request('I30_PULL'),123,r.WORKER,r.WORKER)
    def test_lost_foreground_denied(self):
        self.broker.live=lambda:False
        with self.assertRaisesRegex(r.Stop,'BROKER_LIVE_APPROVAL'):self.broker.accept_request(self.request(),123,r.WORKER,r.WORKER)
    def test_expired_foreground_denied(self):
        self.broker.started-=236
        with self.assertRaisesRegex(r.Stop,'BROKER_LIVE_APPROVAL'):self.broker.accept_request(self.request(),123,r.WORKER,r.WORKER)
    def test_unknown_hint_and_raw_reason_denied(self):
        for request in (self.request(hints=['PRIVATE_VALUE']),self.request(reason='/private/path')):
            with self.assertRaises(r.Stop):self.broker.accept_request(request,123,r.WORKER,r.WORKER)
    def test_closed_broker_retains_socket_for_no_replay(self):
        self.broker.close();self.assertTrue(self.fs.exists(r.ROOT+'/approval.sock'))
        with self.assertRaises(ConnectionRefusedError):
            with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:sock.connect(str(self.fs.local(r.ROOT+'/approval.sock')))
    def test_owned_only_stop_and_cgroup_proof(self):
        self.assertTrue(r.cleanup_owned(self.fs,self.host,self.nonce,True))
        self.assertIn(('/usr/bin/systemctl','stop',r.UNIT),self.host.calls)
    def test_no_cleanup_of_unowned_unit(self):
        self.host.unit_rows[r.UNIT]=self.owned('f'*32)
        with self.assertRaisesRegex(r.Stop,'I50_UNIT_OWNERSHIP_UNCONFIRMED'):r.cleanup_owned(self.fs,self.host,self.nonce,True)
        self.assertEqual(self.host.calls,[])
    def test_changed_resource_recipe_is_not_owned(self):
        self.host.unit_rows[r.UNIT]['Delegate']='yes'
        with self.assertRaisesRegex(r.Stop,'I50_UNIT_RECIPE_DIFFERS'):r.cleanup_owned(self.fs,self.host,self.nonce,True)
    def test_populated_cgroup_cleanup_fails_closed(self):
        self.host.unit_rows[r.UNIT]={'LoadState':'not-found'};self.mkdir(r.CGROUP);self.fs.kernel_data[r.CGROUP+'/cgroup.events']=b'populated 1\n'
        with self.assertRaisesRegex(r.Stop,'I50_CGROUP_STILL_POPULATED'):r.cleanup_owned(self.fs,self.host,self.nonce,True)
    def test_manager_duration_renderings_normalized_without_relaxing(self):
        row=self.owned();row['RuntimeMaxUSec']='220s';row['CPUQuotaPerSecUSec']='2000000us';self.assertTrue(r.owned_unit(row,self.nonce))
        row['RuntimeMaxUSec']='221s'
        with self.assertRaises(r.Stop):r.owned_unit(row,self.nonce)


class BoundedProcess(unittest.TestCase):
    def command(self,code,**limits):return r.capture((sys.executable,'-I','-B','-c',code),**limits)
    def test_both_pipes_drained_and_only_hints_returned(self):
        value=self.command("import os;os.write(1,b'OK');os.write(2,b'PRIVATE_TOKEN permission denied')")
        self.assertEqual(value['stdout'],b'OK');self.assertEqual(value['stderr_hints'],['STORAGE_OR_PERMISSION']);self.assertNotIn(b'PRIVATE_TOKEN',r.canonical(str(value)))
    def test_stdout_limit(self):
        with self.assertRaisesRegex(r.Stop,'STDOUT_BOUND'):self.command("import os;os.write(1,b'x'*10000)",stdout_limit=100)
    def test_stderr_limit(self):
        with self.assertRaisesRegex(r.Stop,'STDERR_BOUND'):self.command("import os;os.write(2,b'x'*10000)",stderr_limit=100)
    def test_deadline(self):
        with self.assertRaisesRegex(r.Stop,'PROCESS_DEADLINE'):self.command('import time;time.sleep(2)',seconds=.1)
    def test_liveness_revocation(self):
        with self.assertRaisesRegex(r.Stop,'FOREGROUND_SESSION_LOST'):self.command('import time;time.sleep(2)',live=lambda:False)
    def test_nonzero_exit_preserved(self):self.assertEqual(self.command('raise SystemExit(17)')['code'],17)
    def test_spawn_error_has_no_raw_output(self):
        with self.assertRaises(FileNotFoundError):r.capture(('/THIS_IS_AN_OFFLINE_ABSENT_FIXTURE',))
    def test_default_cli_inert(self):
        with patch.object(r.os,'open',side_effect=AssertionError('host open')),patch.object(r.subprocess,'Popen',side_effect=AssertionError('execution')),patch.object(r.socket,'socket',side_effect=AssertionError('socket')):
            self.assertEqual(r.main([]),0)
    def test_invalid_cli_private_values_not_echoed(self):
        import io
        out=io.StringIO()
        with patch.object(sys,'stderr',out):self.assertEqual(r.main(['--PRIVATE_SECRET']),2)
        self.assertNotIn('PRIVATE_SECRET',out.getvalue());self.assertIn('INVALID_ARGUMENTS',out.getvalue())


def phase_failure_test(phase):
    def test(self):self._assert_phase_failure(phase)
    return test
for _phase in r.PHASES:
    setattr(RecoveryTransaction,'test_independent_failure_'+_phase.lower(),phase_failure_test(_phase))



class WorkerOperational(Fixture):
    def setUp(self):
        super().setUp();self.nonce='a'*32;self.events=[];self.commands=[];self.stage_fault=None
        snapshot=self.verify();snapshot['recovery_nonce']=self.nonce
        self.journal=r.Journal(self.fs,self.plan,self.script,snapshot,self.nonce);self.addCleanup(self.journal.close)
    def execute(self,turn=None,worker_uid=r.WORKER):
        def request(nonce,seq,phase,**data):
            self.assertEqual(nonce,self.nonce);self.assertEqual(seq,len(self.events)+1)
            self.events.append((phase,data))
            if data.get('ok') is False:raise r.Stop(phase,'WORKER_STAGE_FAILED')
            if self.stage_fault:self.stage_fault(phase)
        def process(argv,**kwargs):
            self.commands.append((argv,kwargs));self.assertEqual(kwargs['env'],self.process.environment);self.assertEqual(kwargs['cwd'],r.HOME)
            self.assertEqual(set(kwargs['env']),{'PATH','HOME','XDG_RUNTIME_DIR','XDG_CONFIG_HOME','LANG','CONTAINERS_CONF','CONTAINERS_STORAGE_CONF'})
            if turn:return turn(argv)
            return {'code':0,'stdout':r.IMAGE_ID.encode()+b'\n' if 'inspect' in argv else b'FIXED_PULL_OUTPUT_NOT_RETAINED','stderr_hints':[]}
        import io
        with patch.object(r.os,'getresuid',return_value=(worker_uid,)*3),patch.object(r.os,'getresgid',return_value=(r.WORKER,)*3),patch.object(r.os,'getgroups',return_value=[r.WORKER,r.IPC]),patch.object(r,'worker_request',side_effect=request),patch.object(r,'capture',side_effect=process),patch.object(sys,'stdout',io.StringIO()),patch.object(sys,'stderr',io.StringIO()):
            return r.worker_main(self.nonce,self.fs,self.host)
    def test_fixed_worker_performs_one_pull_one_exact_inspect_and_no_execution(self):
        self.assertEqual(self.execute(),0);self.assertEqual([e[0] for e in self.events],list(r.PHASES));self.assertEqual(len(self.commands),2)
        pull=self.commands[0][0];inspect=self.commands[1][0]
        self.assertEqual(pull,('/usr/bin/podman','--remote=false','--log-level=error','--events-backend=none','pull','--platform=linux/amd64',r.IMAGE))
        self.assertEqual(inspect[-3:],('--format','{{.Id}}',r.IMAGE));self.assertFalse(any('run' in cmd for cmd,_ in self.commands))
    def test_identity_failure_invokes_no_helper(self):
        self.assertEqual(self.execute(worker_uid=1000),2);self.assertEqual(self.commands,[])
    def test_helper_drift_between_root_verification_and_worker_is_stopped(self):
        def change(phase):
            if phase=='I22_CONFIGURATION':self.put('/usr/bin/podman',b'MODIFIED',0o755)
        self.stage_fault=change;self.assertEqual(self.execute(),2)
        self.assertEqual(self.events[-1][0],'I23_HELPERS');self.assertEqual(self.commands,[])
    def test_configuration_mismatch_stops_before_pull(self):
        self.put(r.CONFIG_FILES[2],b'MODIFIED',0o600);self.assertEqual(self.execute(),2)
        self.assertEqual(self.events[-1][0],'I22_CONFIGURATION');self.assertEqual(self.commands,[])
    def test_source_change_stops_before_pull(self):
        self.put('/opt/loopn/bin/loopn-worker',b'MODIFIED');self.assertEqual(self.execute(),2)
        self.assertEqual(self.events[-1][0],'I21_POLICY');self.assertEqual(self.commands,[])
    def test_pull_spawn_failure(self):
        def turn(argv):raise OSError('PRIVATE_PATH_NEVER_PRINTED')
        self.assertEqual(self.execute(turn),2);self.assertEqual(self.events[-1],('I31_PULL_EXIT',{'ok':False,'reason':'SPAWN_ERROR'}));self.assertEqual(len(self.commands),1)
    def test_pull_nonzero_rootless_error(self):
        self.assertEqual(self.execute(lambda argv:{'code':125,'stdout':b'','stderr_hints':['NAMESPACE_OR_MAPPING']}),2)
        phase,data=self.events[-1];self.assertEqual(phase,'I31_PULL_EXIT');self.assertEqual(data['code'],125);self.assertEqual(len(self.commands),1)
    def test_pull_timeout(self):
        def turn(argv):raise r.Stop('PROCESS_DEADLINE','TIMEOUT')
        self.assertEqual(self.execute(turn),2);self.assertEqual(self.events[-1][1]['reason'],'TIMEOUT')
    def test_pull_output_limit(self):
        def turn(argv):raise r.Stop('STDERR_BOUND','OUTPUT_LIMIT')
        self.assertEqual(self.execute(turn),2);self.assertEqual(self.events[-1][1]['reason'],'OUTPUT_LIMIT')
    def test_inspect_nonzero(self):
        def turn(argv):return {'code':125 if 'inspect' in argv else 0,'stdout':b'','stderr_hints':[]}
        self.assertEqual(self.execute(turn),2);self.assertEqual(self.events[-1][0],'I41_INSPECT_EXIT');self.assertEqual(len(self.commands),2)
    def test_inspect_spawn_failure(self):
        def turn(argv):
            if 'inspect' in argv:raise OSError('private')
            return {'code':0,'stdout':b'','stderr_hints':[]}
        self.assertEqual(self.execute(turn),2);self.assertEqual(self.events[-1][0],'I41_INSPECT_EXIT')
    def test_exact_image_config_mismatch(self):
        def turn(argv):return {'code':0,'stdout':b'0'*64,'stderr_hints':[]}
        self.assertEqual(self.execute(turn),2);self.assertEqual(self.events[-1][0],'I42_IMAGE_ID');self.assertEqual(self.events[-1][1]['reason'],'IMAGE_MISMATCH')
    def test_short_image_or_manifest_id_not_accepted(self):
        def turn(argv):return {'code':0,'stdout':r.IMAGE.split('@')[1].encode(),'stderr_hints':[]}
        self.assertEqual(self.execute(turn),2);self.assertEqual(self.events[-1][0],'I42_IMAGE_ID')
    def test_no_live_parent_means_no_pull(self):
        with patch.object(r,'worker_request',side_effect=ConnectionRefusedError()),patch.object(r.os,'getresuid',return_value=(r.WORKER,)*3),patch.object(r.os,'getresgid',return_value=(r.WORKER,)*3),patch.object(r.os,'getgroups',return_value=[r.IPC]),patch.object(r,'capture',side_effect=AssertionError('no pull')):
            self.assertEqual(r.worker_main(self.nonce,self.fs,self.host),2)


class AdditionalFailureBranches(Fixture):
    def test_regular_file_cannot_be_real_socket(self):
        self.mkdir(r.ROOT,0o750);self.put(r.ROOT+'/approval.sock',b'',0o660)
        with self.assertRaises(r.Stop):r.FS.socket_record(self.fs,r.ROOT+'/approval.sock')
    def test_storage_fifo_is_not_adopted(self):
        os.mkfifo(self.fs.local(r.GRAPH),0o600)
        with self.assertRaises((r.Stop,OSError)):self.fs.storage(r.GRAPH)
    def test_unavailable_storage_listing_fails_closed(self):
        self.mkdir(r.GRAPH,0o700);original=self.fs.entries
        with patch.object(self.fs,'entries',side_effect=lambda p:(_ for _ in ()).throw(PermissionError()) if p==r.GRAPH else original(p)):
            self.rejected('R07_GRAPHROOT')
    def test_wrong_runroot_owner(self):
        self.mkdir(r.RUN,0o700);self.fs.overrides[r.RUN]={'st_uid':0,'st_gid':0};self.rejected('R07_RUNROOT')
    def test_duplicate_cgroup_event_is_not_empty_proof(self):
        with self.assertRaisesRegex(r.Stop,'CGROUP_EVENT_SCHEMA'):r.empty_cgroup(b'populated 0\npopulated 1\n','X_EMPTY')
    def test_global_subid_overlap_excluded(self):
        self.put('/etc/subgid',b'loopn-worker:200000:65536\nfirst:300000:65536\nsecond:300001:1\n');self.rejected('R04_SUBGID')
    def test_unparseable_subid_is_not_silently_skipped(self):
        self.put('/etc/subuid',b'loopn-worker:200000:65536\nmalformed\n');self.rejected('R04_SUBUID')
    def test_missing_nss_database_blocks_identity_queries(self):
        self.put('/etc/nsswitch.conf',b'hosts: files dns\n');self.rejected('R04_NSS_PROVIDERS')
        self.assertFalse(any(c[0]=='/usr/bin/getent' for c in self.host.calls))
    def test_package_hash_validation_of_exact_artifact(self):
        self.mkdir('/review',0o700);self.put('/review/m2_scope_a_recover.py',self.script)
        self.put('/review/Loopn_Scope_A_Recovery_Plan.json',r.canonical(self.plan))
        plan,script=r.read_plan('/review/m2_scope_a_recover.py',r.digest(r.canonical(self.plan)),123,self.fs)
        self.assertEqual(script,self.script);self.assertEqual(plan,self.plan)
    def test_changed_artifact_rejected(self):
        self.mkdir('/review',0o700);self.put('/review/m2_scope_a_recover.py',self.script+b'\n# modified\n')
        self.put('/review/Loopn_Scope_A_Recovery_Plan.json',r.canonical(self.plan))
        with self.assertRaisesRegex(r.Stop,'R00_ARTIFACT_DIGEST'):r.read_plan('/review/m2_scope_a_recover.py',r.digest(r.canonical(self.plan)),123,self.fs)
    def test_wrong_frozen_plan_sha_rejected(self):
        self.mkdir('/review',0o700);self.put('/review/Loopn_Scope_A_Recovery_Plan.json',r.canonical(self.plan))
        with self.assertRaisesRegex(r.Stop,'R00_RECOVERY_PLAN_DIGEST'):r.read_plan('/review/m2_scope_a_recover.py','0'*64,123,self.fs)
    def test_foreign_recovery_scope_is_not_accepted(self):
        self.mkdir('/review',0o700);plan=dict(self.plan,scope='B');self.put('/review/Loopn_Scope_A_Recovery_Plan.json',r.canonical(plan))
        with self.assertRaisesRegex(r.Stop,'R00_EXACT_SCOPE'):r.read_plan('/review/m2_scope_a_recover.py',r.digest(r.canonical(plan)),123,self.fs)
    def test_query_helper_substitution_denied_before_execution(self):
        self.fs.overrides['/usr/bin/getent']={'st_uid':1234}
        with patch.object(r,'capture',side_effect=AssertionError('untrusted executable')):
            with self.assertRaises(r.Stop):r.Host(self.fs).command(('/usr/bin/getent','passwd'))
    def test_privacy_error_message_not_used_in_report(self):
        raw=r.canonical(r.safe_report(OSError('/PRIVATE/HOME token=secret hostname=private')))
        self.assertNotIn(b'PRIVATE',raw);self.assertNotIn(b'secret',raw);self.assertIn(b'NO_RECOVERY_MUTATION_STARTED',raw)



class RemainingSafetyBranches(Fixture):
    def test_each_generated_file_ownership_is_checked(self):
        self.fs.overrides[r.CONFIG_FILES[0]]={'st_gid':0};self.rejected('R03_HELPER_MAP')
    def test_helper_elf_and_package_identity_independently_denied(self):
        self.pins['/usr/bin/crun']=r.digest(b'NOT_ELF');self.put('/usr/bin/crun',b'NOT_ELF',0o755)
        self.put(r.CONFIG_FILES[0],r.canonical(self.pins),0o440)
        self.host.responses[('/usr/bin/dpkg-query','--search','/usr/bin/conmon')]={'code':1,'stdout':b'','stderr_hints':[]}
        rows=self.rejected('R03_HELPER_4');self.assertEqual(rows['R03_HELPER_3']['status'],'FAIL')
    def test_python_symlink_is_confined_to_usr_bin(self):
        path=self.fs.local('/usr/bin/python3');path.unlink();path.symlink_to('../../private/python3')
        self.rejected('R03_HELPER_2')
    def test_recovery_stop_exit_error(self):
        self.host.unit_rows[r.UNIT]=self.owned()
        self.host.responses[('/usr/bin/systemctl','stop',r.UNIT)]={'code':1,'stdout':b'','stderr_hints':[]}
        with self.assertRaisesRegex(r.Stop,'I50_STOP_COMMAND_FAILED'):r.cleanup_owned(self.fs,self.host,'a'*32,True)
    def test_recovery_stop_state_still_active(self):
        row=self.owned();self.host.unit_rows[r.UNIT]=row
        self.host.responses[('/usr/bin/systemctl','stop',r.UNIT)]={'code':0,'stdout':b'','stderr_hints':[]}
        with self.assertRaisesRegex(r.Stop,'I50_STOP_UNCONFIRMED'):r.cleanup_owned(self.fs,self.host,'a'*32,True)
    def test_unit_query_unavailable_is_not_stop_proof(self):
        self.host.unit_rows[r.UNIT]=PermissionError('PRIVATE_UNIT_DETAIL')
        with self.assertRaises(PermissionError):r.cleanup_owned(self.fs,self.host,'a'*32,True)
    def test_missing_owned_observation_never_proves_stop(self):
        self.assertFalse(r.cleanup_owned(self.fs,self.host,'a'*32,False))
    def test_storage_tree_bound(self):
        self.mkdir(r.GRAPH,0o700);self.put(r.GRAPH+'/one',b'1');self.put(r.GRAPH+'/two',b'2')
        with self.assertRaisesRegex(r.Stop,'STORAGE_TREE_BOUND'):self.fs.metadata_tree(r.GRAPH,limit=1)
    def test_storage_tree_special_object_rejected(self):
        self.mkdir(r.GRAPH,0o700);os.mkfifo(self.fs.local(r.GRAPH+'/fifo'),0o600)
        with self.assertRaisesRegex(r.Stop,'STORAGE_ENTRY_TYPE'):self.fs.metadata_tree(r.GRAPH)
    def test_large_directory_listing_bound(self):
        self.mkdir(r.GRAPH,0o700);self.put(r.GRAPH+'/one',b'1');self.put(r.GRAPH+'/two',b'2')
        with self.assertRaisesRegex(r.Stop,'DIRECTORY_ENTRY_BOUND'):self.fs.entries(r.GRAPH,limit=1)
    def test_duplicate_json_field_never_adopted(self):
        with self.assertRaisesRegex(r.Stop,'JSON_DUPLICATE_FIELD'):r.decode(b'{"status":1,"status":2}')
    def test_short_write_preserved_as_interruption(self):
        self.mkdir(r.ROOT,0o750);self.mkdir(r.PRIVATE,0o700)
        with patch.object(r.os,'write',return_value=0):
            with self.assertRaisesRegex(r.Stop,'JOURNAL_WRITE'):self.fs.atomic_new(r.PRIVATE+'/record',b'UNWRITTEN')
        self.assertFalse(self.fs.exists(r.PRIVATE+'/record'));self.assertEqual(len(self.fs.entries(r.PRIVATE)),1)
    def test_descriptor_entry_replacement_during_read(self):
        path='/opt/loopn/bin/loopn-worker';actual=self.fs.local(path);read=r.os.read;replaced=False
        def race(fd,n):
            nonlocal replaced
            value=read(fd,n)
            if value and not replaced:
                replaced=True;actual.rename(actual.with_name('old-held-inode'));self.put(path,value)
            return value
        with patch.object(r.os,'read',side_effect=race):
            with self.assertRaisesRegex(r.Stop,'FILE_ENTRY_CHANGED'):self.fs.read(path)
    def test_sanitized_report_preserves_three_check_stages(self):
        groups=[]
        for i in range(3):
            group=r.Checks();group.run('R02_FILE_001',lambda:True);groups.append(group)
        report=r.safe_report(r.Stop('R99_COMPLETE'),groups,begun=True,completed=True,sealed=True)
        self.assertEqual([row['stage'] for row in report['checks']],['PREFLIGHT','AFTER_CONFIRMATION','POSTFLIGHT'])
    def test_frame_limit_and_eof(self):
        for raw in (b'x'*2100,b''):
            class Frame:
                def recv(self,n):return raw
            with self.assertRaises(r.Stop):r.frame_receive(Frame())



class DurableFailures(Fixture):
    def test_lock_failure_closes_descriptor_and_consumes_attempt(self):
        snapshot=self.verify();state=r.MutationState();opened=[];real_open=r.os.open;real_close=r.os.close;closed=[]
        def track_open(*args,**kwargs):
            fd=real_open(*args,**kwargs)
            if args[0]=='lock':opened.append(fd)
            return fd
        def track_close(fd):closed.append(fd);return real_close(fd)
        with patch.object(r.os,'open',side_effect=track_open),patch.object(r.os,'close',side_effect=track_close),patch.object(r.fcntl,'flock',side_effect=BlockingIOError()):
            with self.assertRaises(BlockingIOError):r.Journal(self.fs,self.plan,self.script,snapshot,'a'*32,state)
        self.assertTrue(state.begun);self.assertEqual(len(opened),1);self.assertIn(opened[0],closed);self.assertTrue(self.fs.exists(r.ROOT))
    def test_disk_space_and_os_failure_both_reported(self):
        self.put('/usr/lib/os-release',b'ID=other\nVERSION_ID=0\n')
        with patch.object(r.os,'fstatvfs',return_value=SimpleNamespace(f_bavail=0,f_frsize=4096)):
            rows=self.rejected('R08_UBUNTU_RELEASE')
        for i in range(1,6):self.assertEqual(rows['R08_HEADROOM_'+str(i)]['status'],'FAIL')
    def test_unexpected_catch_remains_sanitized(self):
        checks=r.Checks();checks.run('R02_FILE_001',lambda:(_ for _ in ()).throw(RuntimeError('/PRIVATE secret')))
        self.assertEqual(checks.rows[0],{'check_id':'R02_FILE_001','status':'FAIL','reason':'OBSERVATION_UNAVAILABLE'})


def invalid_completion_test(key,value,expected):
    def test(self):
        self.run_mock();path=r.PRIVATE+'/completion.json';body=r.decode(self.fs.read(path)[0]);body[key]=value;self.put(path,r.canonical(body),0o600)
        with self.assertRaisesRegex(r.Stop,expected):r.read_completion(self.fs,self.host,self.plan,self.script)
    return test
for _key,_value,_expected in (
    ('unreviewed_extra',True,'CHAIN_COMPLETION_SCHEMA'),
    ('image_inspect_invocations',True,'CHAIN_COMPLETION_SCOPE'),
    ('additional_spend',False,'CHAIN_COMPLETION_SCOPE'),
    ('artifact_sha256','0'*64,'CHAIN_PLAN_CHANGED'),
    ('native_execution_enabled',True,'CHAIN_COMPLETION_SCOPE'),
    ('original_attempt_rewritten',True,'CHAIN_COMPLETION_SCOPE')):
    setattr(RecoveryTransaction,'test_completion_rejects_'+_key,invalid_completion_test(_key,_value,_expected))



class ForegroundAdmission(unittest.TestCase):
    def test_nonroot_cannot_open_approval_terminal(self):
        with patch.object(r.os,'getresuid',return_value=(1000,)*3),patch.object(r.os,'open',side_effect=AssertionError('no tty open')):
            with self.assertRaisesRegex(r.Stop,'R10_ROOT_REQUIRED'):r.Terminal()
    def test_background_terminal_is_closed_and_rejected(self):
        with patch.object(r.os,'getresuid',return_value=(0,)*3),patch.object(r.os,'open',return_value=99),patch.object(r.os,'isatty',return_value=False),patch.object(r.os,'close') as close:
            with self.assertRaisesRegex(r.Stop,'R10_FOREGROUND_TERMINAL_REQUIRED'):r.Terminal()
            close.assert_called_once_with(99)
    def terminal(self):
        value=object.__new__(r.Terminal);value.fd=99;return value
    def test_exact_challenge_uses_all_three_current_hashes(self):
        receipt,plan,snapshot='a'*64,'b'*64,'c'*64
        expected=r.digest(r.canonical({'recovery_plan':plan,'snapshot':snapshot,'receipt':receipt}))+' RECOVER_SCOPE_A_IMAGE_ONCE'
        terminal=self.terminal()
        with patch.object(terminal,'live',return_value=True),patch.object(r.os,'write') as output,patch.object(r.select,'select',return_value=([99],[],[])),patch.object(r.os,'read',return_value=(expected+'\n').encode()):
            terminal.confirm(plan,snapshot,receipt);self.assertIn(expected.encode(),output.call_args.args[1])
    def test_wrong_or_expired_confirmation_cannot_admit(self):
        terminal=self.terminal()
        with patch.object(terminal,'live',return_value=True),patch.object(r.os,'write'),patch.object(r.select,'select',return_value=([],[],[])),patch.object(r.os,'read',side_effect=AssertionError('no read after deadline')):
            with self.assertRaisesRegex(r.Stop,'R10_EXACT_CONFIRMATION_REQUIRED'):terminal.confirm('a'*64,'b'*64,'c'*64)
    def test_wrong_confirmation_cannot_admit(self):
        terminal=self.terminal()
        with patch.object(terminal,'live',return_value=True),patch.object(r.os,'write'),patch.object(r.select,'select',return_value=([99],[],[])),patch.object(r.os,'read',return_value=b'yes\n'):
            with self.assertRaisesRegex(r.Stop,'R10_EXACT_CONFIRMATION_REQUIRED'):terminal.confirm('a'*64,'b'*64,'c'*64)


def worker_failure_report_test(self):
    self.broker.index=5
    request=self.request('I31_PULL_EXIT',6,ok=False,code=125,hints=['NAMESPACE_OR_MAPPING'],reason='EXIT_NONZERO')
    with self.assertRaises(r.Stop) as failure:self.broker.accept_request(request,123,r.WORKER,r.WORKER)
    value=r.safe_report(failure.exception,begun=True)
    self.assertEqual(value['image_operation'],{'phase':'I31_PULL_EXIT','code':125,'hints':['NAMESPACE_OR_MAPPING'],'reason':'EXIT_NONZERO'})
    self.assertNotIn(self.temp.name,r.canonical(value).decode())
BrokerAndCleanup.test_worker_failure_code_and_hints_reach_sanitized_report=worker_failure_report_test




def uncertain_broker_stop_test(self):
    import threading
    broker_type=r.Broker
    real_close=broker_type.close
    def uncertain_close(broker):
        real_close(broker)
        raise r.Stop('I51_BROKER_STOP_UNCONFIRMED')
    with patch.object(broker_type,'close',uncertain_close):
        with self.assertRaisesRegex(r.Stop,'I51_BROKER_STOP_UNCONFIRMED'):self.run_mock()
    self.assertFalse(self.fs.exists(r.PRIVATE+'/completion.json'));self.assert_original()
RecoveryTransaction.test_listener_stop_uncertainty_blocks_completion=uncertain_broker_stop_test




def query_program_change_test(self):
    terminal=TerminalFixture(lambda:self.put('/usr/bin/systemd-run',b'CHANGED_QUERY_EXECUTABLE',0o755))
    state=r.MutationState()
    with self.assertRaisesRegex(r.Stop,'R10_SNAPSHOT_CHANGED_AFTER_CONFIRMATION'):self.run_mock(terminal=terminal,state=state)
    self.assertFalse(state.begun);self.assertFalse(self.fs.exists(r.ROOT));self.assertEqual(self.capture_calls,[])
RecoveryTransaction.test_query_program_change_after_confirmation_rejects=query_program_change_test




def nonregular_read_has_no_open_test(self):
    self.mkdir(r.ROOT,0o750);path=r.ROOT+'/unknown-fifo';os.mkfifo(self.fs.local(path),0o600)
    real_open=r.os.open
    def guarded_open(name,*args,**kwargs):
        if name=='unknown-fifo':raise AssertionError('unverified nonregular leaf must never be opened')
        return real_open(name,*args,**kwargs)
    with patch.object(r.os,'open',side_effect=guarded_open):
        with self.assertRaisesRegex(r.Stop,'FILE_CUSTODY'):self.fs.read(path)
RemainingSafetyBranches.test_nonregular_leaf_rejected_before_open=nonregular_read_has_no_open_test




class HeadroomHostContract(Fixture):
    """Literal public-directory contracts, independent of policy constructors."""
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.contract=json.loads((REPO/'tests/fixtures/scope_a_host_contract.json').read_bytes())
    def test_normal_sticky_var_tmp_full_preflight(self):
        self.fs.local('/var/tmp').chmod(0o1777);self.verify()
    def test_normal_and_adversarial_modes(self):
        for case in self.contract['capacity_modes']:
            with self.subTest(mode=case['mode']):
                self.fs.local('/var/tmp').chmod(int(case['mode'],8))
                if case['allowed']:self.fs.var_tmp_capacity()
                else:
                    with self.assertRaisesRegex(r.Stop,'VAR_TMP_CAPACITY_CUSTODY'):self.fs.var_tmp_capacity()
    def test_wrong_owner_and_group(self):
        for override in ({'st_uid':9999},{'st_gid':9999}):
            with self.subTest(override=override):
                self.fs.overrides['/var/tmp']=override
                with self.assertRaisesRegex(r.Stop,'VAR_TMP_CAPACITY_CUSTODY'):self.fs.var_tmp_capacity()
    def test_sticky_capacity_leaf_does_not_change_trusted_custody(self):
        self.fs.local('/var/tmp').chmod(0o1777)
        with self.assertRaisesRegex(r.Stop,'DIRECTORY_CUSTODY'):
            with self.fs.directory('/var/tmp'):pass
        for path in ('/opt/loopn',r.ROOT):
            self.mkdir(path,0o1777)
            with self.assertRaisesRegex(r.Stop,'DIRECTORY_CUSTODY'):
                with self.fs.directory(path):pass
    def test_var_ancestor_remains_strict(self):
        self.fs.local('/var').chmod(0o1777)
        with self.assertRaisesRegex(r.Stop,'DIRECTORY_CUSTODY'):self.fs.var_tmp_capacity()
    def test_symlink_leaf_never_followed(self):
        p=self.fs.local('/var/tmp');p.rmdir();p.symlink_to('/tmp')
        with self.assertRaisesRegex(r.Stop,'VAR_TMP_LITERAL_DIRECTORY'):self.fs.var_tmp_capacity()
    def test_descriptor_substitution_before_open(self):
        actual=self.fs.local('/var/tmp');real_open=r.os.open;changed=False
        def substitute(name,*args,**kwargs):
            nonlocal changed
            if name=='tmp' and not changed:
                changed=True;actual.rename(actual.with_name('old-capacity'));actual.mkdir(mode=0o755)
            return real_open(name,*args,**kwargs)
        with patch.object(r.os,'open',side_effect=substitute):
            with self.assertRaisesRegex(r.Stop,'VAR_TMP_IDENTITY_CHANGED'):self.fs.var_tmp_capacity()
    def test_symlink_substitution_during_query(self):
        actual=self.fs.local('/var/tmp');real_query=r.os.fstatvfs
        def substitute(fd):
            actual.rename(actual.with_name('old-capacity'));actual.symlink_to('old-capacity');return real_query(fd)
        with patch.object(r.os,'fstatvfs',side_effect=substitute):
            with self.assertRaisesRegex(r.Stop,'VAR_TMP_ENTRY_CHANGED'):self.fs.var_tmp_capacity()
    def test_mode_change_during_query(self):
        real_query=r.os.fstatvfs
        def change(fd):
            value=real_query(fd);self.fs.local('/var/tmp').chmod(0o777);return value
        with patch.object(r.os,'fstatvfs',side_effect=change):
            with self.assertRaisesRegex(r.Stop,'VAR_TMP_IDENTITY_CHANGED'):self.fs.var_tmp_capacity()
    def test_busy_sticky_directory_contents_are_not_trusted_or_inventoried(self):
        self.fs.local('/var/tmp').chmod(0o1777);real_query=r.os.fstatvfs
        def normal_activity(fd):
            value=real_query(fd);self.put('/var/tmp/unrelated-temporary-file',b'UNTRUSTED');return value
        with patch.object(r.os,'fstatvfs',side_effect=normal_activity),patch.object(r.os,'scandir',side_effect=AssertionError('no content scan')):
            self.fs.var_tmp_capacity()
    def test_original_space_requirement_unchanged(self):
        self.assertEqual(self.contract['headroom_bytes'],10*1024**3)
        self.fs.local('/var/tmp').chmod(0o1777)
        with patch.object(r.os,'fstatvfs',return_value=SimpleNamespace(f_bavail=1,f_frsize=4096)):
            self.rejected('R08_HEADROOM_3')
    def test_extracted_package_modes_remain_strict(self):
        for case in self.contract['package_directory_modes']:
            self.mkdir('/reviewed-package',int(case['mode'],8))
            if case['allowed']:
                with self.fs.directory('/reviewed-package'):pass
            else:
                with self.assertRaisesRegex(r.Stop,'DIRECTORY_CUSTODY'):
                    with self.fs.directory('/reviewed-package'):pass
    def test_base_distribution_does_not_imply_derivative_support(self):
        for case in self.contract['release_cases']:
            self.put('/usr/lib/os-release',case['text'].encode())
            verifier=r.Verifier(self.fs,self.host);verifier.prerequisites()
            row=next(x for x in verifier.checks.rows if x['check_id']=='R08_UBUNTU_RELEASE')
            self.assertEqual(row['status'],'PASS' if case['allowed'] else 'FAIL')
    def test_missing_crun_is_a_prerequisite_failure(self):
        self.fs.local(self.contract['missing_helper']).unlink();rows=self.rejected('R03_HELPER_4')
        self.assertEqual(rows['R03_HELPER_4']['reason'],'MISSING_PREREQUISITE')
    def test_permission_failure_is_distinct_and_summary_is_actionable(self):
        self.fs.bad_read.add('/usr/bin/crun');rows=self.rejected('R03_HELPER_4')
        self.assertEqual(rows['R03_HELPER_4']['reason'],'PERMISSION_DENIED')
        report=r.safe_report(r.Stop('VERIFICATION_REJECTED','CURRENT_STATE_NOT_VERIFIED'),self.verifier.checks)
        summary=r.summary_text(report)
        self.assertIn('PREFLIGHT R03_HELPER_4',summary);self.assertIn('PERMISSION_DENIED',summary)
        for private in (self.temp.name,'/usr/bin/crun','PRIVATE_PATH'):self.assertNotIn(private,summary)
    def test_uncertain_first_mkdir_is_not_reported_as_no_changes(self):
        snapshot=self.verify();state=r.MutationState()
        with patch.object(self.fs,'mkdir_new',side_effect=OSError(5,'PRIVATE_IO_DETAIL')):
            with self.assertRaises(OSError):r.Journal(self.fs,self.plan,self.script,snapshot,'a'*32,state)
        report=r.safe_report(OSError(5,'PRIVATE_IO_DETAIL'),begun=state.begun,uncertain=state.uncertain)
        self.assertEqual(report['recovery_state'],'RECOVERY_MUTATION_UNCERTAIN');self.assertFalse(report['native_execution_enabled'])
    def test_known_create_denial_is_no_changes(self):
        snapshot=self.verify();state=r.MutationState()
        with patch.object(self.fs,'mkdir_new',side_effect=PermissionError()):
            with self.assertRaises(PermissionError):r.Journal(self.fs,self.plan,self.script,snapshot,'a'*32,state)
        self.assertFalse(state.begun or state.uncertain)


class WorkFilesystemContract(unittest.TestCase):
    """Actual Linux IO and child identities; no systemd/Podman or laptop proof."""
    verification_layer='B_WORK_FILESYSTEM'
    def test_real_work_var_tmp_capacity_is_read_only(self):
        before=os.lstat('/var/tmp')
        if not stat.S_ISDIR(before.st_mode) or (before.st_uid,before.st_gid,stat.S_IMODE(before.st_mode))!=(0,0,0o1777):
            self.skipTest('Work does not expose the exact standard directory contract')
        with patch.object(r.os,'scandir',side_effect=AssertionError('no listing')),patch.object(r.os,'mkdir',side_effect=AssertionError('no create')),patch.object(r.os,'chmod',side_effect=AssertionError('no chmod')),patch.object(r.os,'chown',side_effect=AssertionError('no chown')),patch.object(r.os,'unlink',side_effect=AssertionError('no unlink')):
            capacity=r.FS().var_tmp_capacity()
        after=os.lstat('/var/tmp')
        self.assertEqual((before.st_dev,before.st_ino,before.st_uid,before.st_gid,before.st_mode),(after.st_dev,after.st_ino,after.st_uid,after.st_gid,after.st_mode))
        self.assertGreater(capacity.f_frsize,0)
    def test_real_modes_and_symlink_rejection(self):
        anchor=self.root_fixture();leaf=anchor/'var/tmp';fs=r.FS(anchor)
        cases=json.loads((REPO/'tests/fixtures/scope_a_host_contract.json').read_bytes())['capacity_modes']
        for case in cases:
            leaf.chmod(int(case['mode'],8))
            if case['allowed']:fs.var_tmp_capacity()
            else:
                with self.assertRaisesRegex(r.Stop,'VAR_TMP_CAPACITY_CUSTODY'):fs.var_tmp_capacity()
        leaf.rmdir();leaf.symlink_to('/var/tmp')
        with self.assertRaisesRegex(r.Stop,'VAR_TMP_LITERAL_DIRECTORY'):fs.var_tmp_capacity()
    def test_actual_package_directory_mode_custody(self):
        anchor=self.root_fixture();package=anchor/'package';package.mkdir(mode=0o755);fs=r.FS(anchor)
        cases=json.loads((REPO/'tests/fixtures/scope_a_host_contract.json').read_bytes())['package_directory_modes']
        for case in cases:
            package.chmod(int(case['mode'],8))
            if case['allowed']:
                with fs.directory('/package'):pass
            else:
                with self.assertRaisesRegex(r.Stop,'DIRECTORY_CUSTODY'):
                    with fs.directory('/package'):pass
    def root_fixture(self):
        if os.geteuid()!=0:self.skipTest('Root-owned temporary fixture unavailable; do not rerun with sudo')
        temp=tempfile.TemporaryDirectory(prefix='loopn-host-contract-');self.addCleanup(temp.cleanup)
        anchor=Path(temp.name);anchor.chmod(0o755);(anchor/'var').mkdir(mode=0o755);(anchor/'var/tmp').mkdir(mode=0o1777);(anchor/'var/tmp').chmod(0o1777)
        return anchor
    def require_other_identity(self):
        for kind in ('uid','gid'):
            ranges=[tuple(map(int,line.split())) for line in Path('/proc/self/'+kind+'_map').read_text().splitlines()]
            if not any(start<=65534<start+count for start,outer,count in ranges):
                self.skipTest('Work has no mapped synthetic identity; ownership and nonroot integration remain unverified')
    def test_real_owner_and_group_rejections(self):
        self.require_other_identity()
        anchor=self.root_fixture();p=anchor/'var/tmp';fs=r.FS(anchor)
        for uid,gid in ((65534,0),(0,65534)):
            try:os.chown(p,uid,gid)
            except PermissionError:self.skipTest('Temporary ownership fixture unavailable in Work')
            with self.assertRaisesRegex(r.Stop,'VAR_TMP_CAPACITY_CUSTODY'):fs.var_tmp_capacity()
        os.chown(p,0,0);fs.var_tmp_capacity()
    def test_actual_lower_privilege_loading_capacity_and_sticky_semantics(self):
        self.require_other_identity()
        anchor=self.root_fixture();artifact=anchor/'recovery.py';artifact.write_bytes((REPO/'tools/m2_scope_a_recover.py').read_bytes());artifact.chmod(0o644)
        victim=anchor/'var/tmp/synthetic-root-owned';victim.write_bytes(b'ONLY_SYNTHETIC_DATA');victim.chmod(0o600)
        code="""import importlib.util,json,os,sys
s=importlib.util.spec_from_file_location('checked',sys.argv[1]);m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
v=m.FS(sys.argv[2]).var_tmp_capacity();denied=False
try:os.unlink(sys.argv[2]+'/var/tmp/synthetic-root-owned')
except PermissionError:denied=True
name=sys.argv[2]+'/var/tmp/synthetic-child-owned';fd=os.open(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600);os.close(fd);os.unlink(name)
print(json.dumps(dict(nonroot=os.geteuid()!=0,capacity=v.f_frsize>0,other_owner_delete_denied=denied,own_temporary_cleanup=True)))
"""
        try:
            result=subprocess.run((sys.executable,'-B','-I','-S','-c',code,str(artifact),str(anchor)),user=65534,group=65534,extra_groups=(),env={'PATH':'/usr/bin:/bin','LANG':'C.UTF-8'},cwd='/',stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=5,check=False)
        except PermissionError:self.skipTest('Unprivileged child creation unavailable; do not alter policy')
        self.assertEqual(result.returncode,0,'fixed subprocess failed; no private stderr shared')
        self.assertEqual(json.loads(result.stdout),{'nonroot':True,'capacity':True,'other_owner_delete_denied':True,'own_temporary_cleanup':True})
        self.assertTrue(victim.is_file())

if __name__=='__main__':unittest.main()
