"""Scope A regressions and inert simulations, never laptop acceptance.

Only temporary Work files and anonymous pipes are real. Account, systemd,
Podman and privileged installation operations are not executed.
"""
import copy
from contextlib import ExitStack
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from loopn.engineering import install_runtime as runtime
from loopn.engineering import prepare_acceptance as binding
from loopn.engineering.contracts import BoundaryError
from tools import m2_scope_a_setup as setup


ROOT=Path(__file__).resolve().parents[1]
ABSENT={'LoadState':'not-found','ActiveState':'inactive'}


def archive_fixture(members=None, *, manifest_change=None):
    files={'loopn/file'+str(i)+'.py':b'# reviewed inert fixture\n' for i in range(40)}
    manifest={'schema':'loopn.installed-source.v1','files':{p:setup.sha(raw) for p,raw in files.items()}}
    if manifest_change:manifest_change(manifest)
    manifest_raw=setup.canonical(manifest)+b'\n';files['m2-release.json']=manifest_raw
    rows=list(files.items()) if members is None else members(files)
    output=io.BytesIO()
    with tarfile.open(fileobj=output,mode='w:gz') as archive:
        for name,raw in rows:
            member=tarfile.TarInfo(name)
            if raw is None:member.type=tarfile.SYMTYPE;member.linkname='loopn/file0.py'
            else:member.size=len(raw)
            archive.addfile(member,None if raw is None else io.BytesIO(raw))
    raw=output.getvalue()
    plan={'source':{'archive_sha256':setup.sha(raw),'manifest_sha256':setup.sha(manifest_raw),
        'installed_source_digest':setup.sha(setup.canonical(manifest)),'operational_files':40}}
    return raw,plan,files


class ScopeAArchiveTests(unittest.TestCase):
    def test_exact_catalogue_is_checked_without_extracting_or_executing(self):
        raw,plan,files=archive_fixture()
        with mock.patch('tarfile.TarFile.extractall',side_effect=AssertionError('no extraction')):
            self.assertEqual(setup.checked_archive(raw,plan),files)
    def test_digest_mismatch_precedes_archive_parsing(self):
        raw,plan,_=archive_fixture();plan['source']['archive_sha256']='0'*64
        with mock.patch('tarfile.open',side_effect=AssertionError('unreviewed archive')):
            with self.assertRaises(setup.Refused):setup.checked_archive(raw,plan)
    def test_traversal_absolute_duplicate_and_prefix_collision_are_rejected(self):
        for name in ('../escape','/escape','loopn/../escape','loopn//bad','loopn/file0.py','loopn/file0.py/child','loopn'):
            with self.subTest(name=name):
                raw,plan,_=archive_fixture(lambda f:list(f.items())+[(name,b'no')])
                with self.assertRaises(setup.Refused):setup.checked_archive(raw,plan)
    def test_link_special_and_cache_entries_are_rejected(self):
        for name,value in (('loopn/link',None),('loopn/__pycache__/cache.pyc',b'no')):
            raw,plan,_=archive_fixture(lambda f:list(f.items())+[(name,value)])
            with self.assertRaises(setup.Refused):setup.checked_archive(raw,plan)
    def test_unlisted_and_changed_source_do_not_satisfy_catalogue(self):
        for transform in (lambda f:list(f.items())+[('loopn/unlisted.py',b'no')],
                lambda f:[(n,b'changed' if n=='loopn/file0.py' else raw) for n,raw in f.items()]):
            raw,plan,_=archive_fixture(transform)
            with self.assertRaises(setup.Refused):setup.checked_archive(raw,plan)
    def test_manifest_identity_cannot_be_substituted(self):
        raw,plan,_=archive_fixture();plan['source']['installed_source_digest']='0'*64
        with self.assertRaises(setup.Refused):setup.checked_archive(raw,plan)
    def test_duplicate_json_fields_are_rejected(self):
        with self.assertRaises(setup.Refused):setup.decode(b'{"scope":"A","scope":"C"}')


def elf(role):
    header=bytearray(64);header[:7]=b'\x7fELF\x02\x01\x01'
    for start,value,size in ((16,2,2),(18,62,2),(20,1,4),(52,64,2)):header[start:start+size]=value.to_bytes(size,'little')
    return bytes(header)+role.encode()


class ExistingRuntimeLayoutTests(unittest.TestCase):
    def setUp(self):
        self.temporary=tempfile.TemporaryDirectory(dir=Path.home());self.addCleanup(self.temporary.cleanup)
        self.home=Path(self.temporary.name);self.base=self.home/'.codex/packages/standalone/version'
        self.cli=self.base/'bin/codex';self.bwrap=self.base/'codex-resources/bwrap';self.host=self.base/'bin/codex-code-mode-host'
        self.paths={'codex':self.cli,'bwrap':self.bwrap,'code_mode_host':self.host};self.pins={'artifacts':[]}
        for role,path in self.paths.items():
            path.parent.mkdir(parents=True,exist_ok=True);raw=elf(role);path.write_bytes(raw);path.chmod(0o500)
            self.pins['artifacts'].append({'role':role,'size_bytes':len(raw),'sha256':setup.sha(raw)})
        launcher=self.home/'.local/bin/codex';launcher.parent.mkdir(parents=True);launcher.symlink_to(self.cli)
        original=runtime.trusted
        def confined(path,roots,owner):
            if not path.is_relative_to(self.home):raise BoundaryError('nonfixture candidate')
            return original(path,roots,owner)
        self.patch=mock.patch.object(runtime,'trusted',side_effect=confined);self.patch.start();self.addCleanup(self.patch.stop)
    def test_r12_parent_resource_layout_resolves_with_original_trust_roots(self):
        self.assertEqual(runtime.discover_runtime(self.home,os.getuid(),self.pins),self.paths)
    def test_wrong_hash_never_uses_a_system_bwrap_fallback(self):
        self.bwrap.chmod(0o700);self.bwrap.write_bytes(elf('other'));self.bwrap.chmod(0o500)
        with self.assertRaises(BoundaryError):runtime.discover_runtime(self.home,os.getuid(),self.pins)
    def test_companion_symlink_outside_existing_roots_is_denied(self):
        outside=self.home/'outside-bwrap';outside.write_bytes(elf('bwrap'));outside.chmod(0o500)
        self.bwrap.unlink();self.bwrap.symlink_to(outside)
        with self.assertRaises(BoundaryError):runtime.discover_runtime(self.home,os.getuid(),self.pins)
    def test_group_writable_component_is_denied(self):
        self.bwrap.chmod(0o520)
        with self.assertRaises(BoundaryError):runtime.discover_runtime(self.home,os.getuid(),self.pins)
    def test_hardlinked_runtime_is_denied(self):
        os.link(self.bwrap,self.bwrap.parent/'extra-link')
        with self.assertRaises(BoundaryError):runtime.discover_runtime(self.home,os.getuid(),self.pins)


class RuntimePreflightTests(unittest.TestCase):
    def setUp(self):
        # Reuse only the inert ELF fixture, not inherited test cases. No real
        # Codex execution, OS-account change or laptop inventory occurs here.
        ExistingRuntimeLayoutTests.setUp(self)
        self.files={'policy/runtime/codex-0.163.0-linux-x86_64.pins.json':setup.canonical(self.pins)}
        self.s=setup.Setup({},'a'*64,self.files,os.getuid(),self.home)
        patch=mock.patch.object(setup.pwd,'getpwuid',return_value=SimpleNamespace(pw_dir=str(self.home)))
        patch.start();self.addCleanup(patch.stop)
        record=setup.file_record
        def fixture_only(path,**kwargs):
            if kwargs.get('runtime_pin') is not None and not Path(path).is_relative_to(self.home):raise setup.Refused('nonfixture candidate')
            return record(path,**kwargs)
        patch=mock.patch.object(setup,'file_record',side_effect=fixture_only)
        patch.start();self.addCleanup(patch.stop)
    def refresh_pins(self):self.files['policy/runtime/codex-0.163.0-linux-x86_64.pins.json']=setup.canonical(self.pins)
    def write_fixture(self,path,raw):
        if path.exists():path.chmod(0o700)
        path.write_bytes(raw);path.chmod(0o500)
    def deny_install_mutations(self):
        stack=ExitStack();self.addCleanup(stack.close)
        for name in ('mkdir','chown','chmod','fchown','fchmod','unlink','replace','write'):
            stack.enter_context(mock.patch.object(os,name,side_effect=AssertionError('installation write before runtime admission')))
        for name in ('persist','call','install_file','record'):
            stack.enter_context(mock.patch.object(self.s,name,side_effect=AssertionError('installation operation before runtime admission')))
        stack.enter_context(mock.patch.object(subprocess,'Popen',side_effect=AssertionError('no command execution')))
        stack.enter_context(mock.patch.object(setup,'command',side_effect=AssertionError('runtime must reject before host commands')))
        stack.enter_context(mock.patch.object(setup.sys,'version_info',(3,12,0)))
        stack.enter_context(mock.patch.object(os,'uname',return_value=SimpleNamespace(machine='x86_64')))
        stack.enter_context(mock.patch.object(setup,'read_regular',return_value=b'ID=ubuntu\nVERSION_ID="24.04"\n'))
        return stack
    def assert_install_rejected_before_writes(self):
        with self.deny_install_mutations():
            with self.assertRaisesRegex(setup.Refused,'^RUNTIME_PREFLIGHT_UNAVAILABLE$'):self.s.install()
        self.assertIsNone(self.s.data)
    def test_all_existing_companion_layouts_have_copier_parity(self):
        for bwrap in (self.cli.parent/'codex-resources/bwrap',self.bwrap,self.cli.parent/'bwrap'):
            for host in (self.cli.parent/'codex-resources/codex-code-mode-host',self.host):
                with self.subTest(bwrap=bwrap.name,host=host.name):
                    bwrap.parent.mkdir(parents=True,exist_ok=True);host.parent.mkdir(parents=True,exist_ok=True)
                    for role,path in (('bwrap',bwrap),('code_mode_host',host)):self.write_fixture(path,elf(role))
                    with mock.patch.object(subprocess,'Popen',side_effect=AssertionError('no execution')):
                        self.assertEqual(self.s.preflight_runtime(),runtime.discover_runtime(self.home,os.getuid(),self.pins))
                    bwrap.unlink();host.unlink()
    def test_missing_each_component_stops_actual_install_before_any_write(self):
        for role,path in self.paths.items():
            with self.subTest(role=role):
                raw=path.read_bytes();path.unlink();self.assert_install_rejected_before_writes();path.write_bytes(raw);path.chmod(0o500)
    def test_bad_hash_for_each_component_stops_actual_install_before_any_write(self):
        for pin in self.pins['artifacts']:
            with self.subTest(role=pin['role']):
                good=pin['sha256'];pin['sha256']='0'*64;self.refresh_pins()
                self.assert_install_rejected_before_writes();pin['sha256']=good;self.refresh_pins()
    def test_matching_parent_resource_outside_roots_stops_before_any_write(self):
        launcher=self.home/'.local/bin/codex';launcher.unlink();launcher.write_bytes(elf('codex'));launcher.chmod(0o500)
        outside=launcher.parent.parent/'codex-resources/bwrap';outside.parent.mkdir();outside.write_bytes(elf('bwrap'));outside.chmod(0o500)
        host=launcher.parent/'codex-code-mode-host';host.write_bytes(elf('code_mode_host'));host.chmod(0o500)
        with mock.patch.object(setup,'file_record',wraps=setup.file_record) as record:
            self.assert_install_rejected_before_writes()
            self.assertNotIn(outside,[call.args[0] for call in record.call_args_list])
        with self.assertRaises(BoundaryError):runtime.discover_runtime(self.home,os.getuid(),self.pins)
    def test_symlink_escape_is_not_opened_even_if_pinned_bytes_match(self):
        outside=self.home/'outside-bwrap';outside.write_bytes(elf('bwrap'));outside.chmod(0o500)
        self.bwrap.unlink();self.bwrap.symlink_to(outside)
        with mock.patch.object(setup,'file_record',wraps=setup.file_record) as record:
            self.assert_install_rejected_before_writes()
            self.assertNotIn(outside,[call.args[0] for call in record.call_args_list])
    def test_mode_link_and_format_restrictions_match_the_copier(self):
        for mode in (0o520,0o4500,0o400):
            with self.subTest(mode=mode):
                self.bwrap.chmod(mode);self.assert_install_rejected_before_writes()
                with self.assertRaises(BoundaryError):runtime.discover_runtime(self.home,os.getuid(),self.pins)
        self.bwrap.chmod(0o500);link=self.bwrap.parent/'extra-link';os.link(self.bwrap,link)
        self.assert_install_rejected_before_writes();link.unlink()
        raw=b'X'*self.bwrap.stat().st_size;self.write_fixture(self.bwrap,raw)
        next(pin for pin in self.pins['artifacts'] if pin['role']=='bwrap')['sha256']=setup.sha(raw);self.refresh_pins()
        self.assert_install_rejected_before_writes()
        with self.assertRaises(BoundaryError):runtime.discover_runtime(self.home,os.getuid(),self.pins)
    def test_file_capabilities_are_rejected_without_execution(self):
        with mock.patch.object(os,'listxattr',return_value=['security.capability']):self.assert_install_rejected_before_writes()
    def test_runtime_reads_use_read_only_fds_and_close_them(self):
        real_open=os.open;real_close=os.close;opened=[];closed=[]
        def open_readonly(path,flags,*args,**kwargs):
            self.assertFalse(flags&(os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC|os.O_APPEND))
            fd=real_open(path,flags,*args,**kwargs);opened.append(fd);return fd
        def close(fd):closed.append(fd);return real_close(fd)
        with mock.patch.object(os,'open',side_effect=open_readonly),mock.patch.object(os,'close',side_effect=close),mock.patch.object(subprocess,'Popen',side_effect=AssertionError('no execution')):
            self.assertEqual(self.s.preflight_runtime(),self.paths)
        self.assertEqual(len(opened),3);self.assertEqual(opened,closed)
    def test_all_three_pass_before_first_persistent_installation_action(self):
        events=[];record=setup.file_record;real_lexists=os.path.lexists
        class FirstMutation(Exception):pass
        def observe(path,**kwargs):
            value=record(path,**kwargs)
            if kwargs.get('runtime_pin') is not None:events.append(kwargs['runtime_pin']['role'])
            return value
        def first_mutation(*args,**kwargs):events.append('FIRST_WRITE');raise FirstMutation()
        def metadata(path,*args,**kwargs):
            if str(path)=='/usr/lib/os-release':return b'ID=ubuntu\nVERSION_ID="24.04"\n'
            if str(path)=='/etc/nsswitch.conf':return b'passwd: files systemd\ngroup: files systemd\nsubid: files\n'
            return b''
        def command(argv,**kwargs):
            if argv==('/usr/bin/systemctl','--version'):return 0,b'systemd 255\n'
            if argv==('/usr/bin/getent','passwd'):return 0,b'root:x:0:0::/:/bin/sh\n'
            if argv==('/usr/bin/getent','group'):return 0,b'root:x:0:\n'
            raise AssertionError('unexpected metadata command')
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(setup.sys,'version_info',(3,12,0)))
            stack.enter_context(mock.patch.object(os,'uname',return_value=SimpleNamespace(machine='x86_64')))
            stack.enter_context(mock.patch.object(setup,'PROGRAMS',()))
            stack.enter_context(mock.patch.object(setup,'read_regular',side_effect=metadata))
            stack.enter_context(mock.patch.object(setup,'file_record',side_effect=observe))
            stack.enter_context(mock.patch.object(setup,'command',side_effect=command))
            stack.enter_context(mock.patch.object(setup,'ancestry'))
            stack.enter_context(mock.patch.object(Path,'is_file',return_value=True))
            stack.enter_context(mock.patch.object(setup,'require_absent_units'))
            stack.enter_context(mock.patch('os.path.lexists',side_effect=lambda p:real_lexists(p) if Path(p).is_relative_to(self.home) else False))
            stack.enter_context(mock.patch.object(os,'statvfs',return_value=SimpleNamespace(f_bavail=20*1024**3,f_frsize=1)))
            stack.enter_context(mock.patch.object(Path,'iterdir',return_value=iter(())))
            stack.enter_context(mock.patch.object(os,'mkdir',side_effect=first_mutation))
            stack.enter_context(mock.patch.object(subprocess,'Popen',side_effect=AssertionError('no execution')))
            with self.assertRaises(FirstMutation):self.s.install()
        self.assertEqual(events,['codex','bwrap','code_mode_host','FIRST_WRITE']);self.assertIsNone(self.s.data)
    def test_source_changed_after_preflight_is_still_rejected_by_copier(self):
        self.s.preflight_runtime();raw=self.bwrap.read_bytes();self.write_fixture(self.bwrap,raw[:-1]+b'X')
        pin=next(pin for pin in self.pins['artifacts'] if pin['role']=='bwrap')
        with self.assertRaises(BoundaryError):runtime.checked(self.bwrap,pin,os.getuid())
    def test_source_changed_during_preflight_hash_is_not_accepted(self):
        read=os.read;changed=False
        def mutate(fd,count):
            nonlocal changed
            block=read(fd,count)
            if count==1024*1024 and not changed:
                changed=True;raw=self.bwrap.read_bytes();self.write_fixture(self.bwrap,raw[:-1]+b'X')
            return block
        pin=next(pin for pin in self.pins['artifacts'] if pin['role']=='bwrap')
        with mock.patch.object(os,'read',side_effect=mutate):
            with self.assertRaises(setup.Refused):setup.file_record(self.bwrap,limit=pin['size_bytes'],runtime_pin=pin,runtime_owner=os.getuid())


class BoundedImageStageTests(unittest.TestCase):
    def test_unit_has_finite_worker_identity_resources_and_no_native_payload(self):
        args=binding.image_stage_arguments('fixture nonce')
        for value in ('--wait','--pipe','--collect','--no-ask-password','--expand-environment=no','--property=User=loopn-worker',
                '--property=RuntimeMaxSec=220','--property=TimeoutStopSec=5','--property=KillMode=control-group',
                '--property=Delegate=no','--property=Restart=no','--property=TasksMax=512','--property=MemoryMax=1536M'):
            self.assertIn(value,args)
        self.assertEqual(args[-6:],('/usr/bin/python3','-B','-I','-S','/opt/loopn/bin/loopn-m2-bind','--worker-image'))
        self.assertNotIn('--supervised-acceptance',args);self.assertNotIn('enable',args)
    def test_nonroot_cannot_start_even_the_temporary_unit(self):
        with mock.patch.object(os,'getresuid',return_value=(1000,)*3),mock.patch.object(binding,'image_unit_status',side_effect=AssertionError('no manager IO')):
            with self.assertRaises(BoundaryError):binding.image_child()
    def test_preexisting_unit_is_never_adopted_or_stopped(self):
        with mock.patch.object(os,'getresuid',return_value=(0,)*3),mock.patch.object(binding,'image_unit_status',return_value={'LoadState':'loaded'}),mock.patch.object(subprocess,'run') as run:
            with self.assertRaises(BoundaryError):binding.image_child()
            run.assert_not_called()
    def test_completed_image_stage_is_only_a_metadata_result(self):
        result={'download_completed':True,'image_identity_checked':True,'container_executed':False}
        with mock.patch.object(os,'getresuid',return_value=(0,)*3),mock.patch.object(binding,'image_unit_status',side_effect=[ABSENT,ABSENT,ABSENT]),mock.patch.object(subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout=setup.canonical(result))) as run:
            self.assertEqual(binding.image_child(),result)
            self.assertEqual(run.call_args.kwargs['timeout'],235);self.assertNotIn('HOME',run.call_args.kwargs['env'])
    def test_timeout_stops_only_the_nonce_owned_temporary_unit(self):
        owned={'LoadState':'loaded','ActiveState':'active','Transient':'yes','Description':'Loopn M2 Scope A image '+'a'*32,'User':'loopn-worker'}
        with mock.patch.object(os,'getresuid',return_value=(0,)*3),mock.patch.object(binding.secrets,'token_hex',return_value='a'*32),mock.patch.object(binding,'image_unit_status',side_effect=[ABSENT,owned,ABSENT]),mock.patch.object(subprocess,'run',side_effect=[subprocess.TimeoutExpired('fixture',235),SimpleNamespace(returncode=0)]) as run:
            with self.assertRaises(subprocess.TimeoutExpired):binding.image_child()
            self.assertEqual(run.call_args.args[0],('/usr/bin/systemctl','stop',binding.IMAGE_UNIT))
    def test_foreign_or_replaced_unit_is_retained_after_timeout(self):
        foreign={'LoadState':'loaded','ActiveState':'active','Transient':'yes','Description':'other','User':'loopn-worker'}
        with mock.patch.object(os,'getresuid',return_value=(0,)*3),mock.patch.object(binding,'image_unit_status',side_effect=[ABSENT,foreign]),mock.patch.object(subprocess,'run',side_effect=subprocess.TimeoutExpired('fixture',235)) as run:
            with self.assertRaises(BoundaryError):binding.image_child()
            self.assertEqual(run.call_count,1)
    def test_image_child_refuses_wrong_role_before_any_io(self):
        with mock.patch.object(binding,'image_child',side_effect=AssertionError('no start')):
            with self.assertRaises(BoundaryError):binding.child('--worker-image',61020)
    def image_inspect(self,observed):
        from loopn.engineering.installation import local_worker_components,HELPERS
        from loopn.engineering.worker_process import PodmanProcessPolicy
        from loopn.engineering.podman import Reply
        worker,_,_,_,process=local_worker_components({p:'b'*64 for p in HELPERS})
        document={'schema':'loopn.approved-image-stage.v1','process':{**process.__dict__,'binding':worker.__dict__}}
        pins=json.loads((ROOT/'policy/acceptance/m2.pins.json').read_text())
        reader,writer=os.pipe();os.close(writer)
        pull=SimpleNamespace(stdout=os.fdopen(reader,'rb',buffering=0),wait=mock.Mock(return_value=0))
        with mock.patch.object(os,'getresuid',return_value=(61021,)*3),mock.patch.object(binding,'root_read',side_effect=[setup.canonical(document),setup.canonical(pins)]),\
                mock.patch.object(PodmanProcessPolicy,'require_configuration'),mock.patch.object(PodmanProcessPolicy,'require_helpers'),\
                mock.patch.object(subprocess,'Popen',side_effect=[pull,object()]) as popen,\
                mock.patch('loopn.engineering.worker_process._collect',return_value=Reply(0,observed)),mock.patch('builtins.print') as printed:
            code=binding.main(['--worker-image'])
        return code,popen,printed
    def test_download_success_alone_is_not_image_identity_acceptance(self):
        code,popen,_=self.image_inspect(b'0'*64+b'\n')
        self.assertEqual(code,2);self.assertEqual(popen.call_count,2)
        self.assertIn('inspect',popen.call_args.args[0]);self.assertNotIn('start',popen.call_args.args[0])
    def test_exact_image_id_passes_without_executing_the_image(self):
        pin=json.loads((ROOT/'policy/acceptance/m2.pins.json').read_text())['image']['image_id']
        code,popen,printed=self.image_inspect(pin[7:].encode()+b'\n')
        self.assertEqual(code,0);result=json.loads(printed.call_args.args[0]);self.assertTrue(result['image_identity_checked']);self.assertFalse(result['container_executed'])
    def test_documented_bare_id_is_exactly_mapped_to_canonical_pin(self):
        pin='sha256:'+'a'*64
        self.assertTrue(binding.image_id_matches(b'a'*64+b'\n',pin))
        for raw in (b'b'*64,b'a'*12,b'A'*64,b'a'*64+b'\n'+b'a'*64,pin.encode()):self.assertFalse(binding.image_id_matches(raw,pin))


class ScopeAPreflightAndAdmissionTests(unittest.TestCase):
    def test_dangling_activation_link_is_rejected_before_installation(self):
        with tempfile.TemporaryDirectory() as temp:
            wants=Path(temp)/'multi-user.target.wants';wants.mkdir();(wants/setup.UNITS[0]).symlink_to('/absent-reviewed-unit')
            with mock.patch.object(setup,'UNIT_BASES',(temp,)),mock.patch.object(setup,'unit_state',side_effect=AssertionError('collision must stop first')):
                with self.assertRaises(setup.Refused):setup.require_absent_units()
    def test_prefix_dropin_is_rejected_without_loading_it(self):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp)/'loopn-.service.d').mkdir()
            with mock.patch.object(setup,'UNIT_BASES',(temp,)),mock.patch.object(setup,'unit_state',side_effect=AssertionError('override must stop first')):
                with self.assertRaises(setup.Refused):setup.require_absent_units()
    def test_idle_default_performs_no_host_or_credential_io(self):
        with mock.patch('os.open',side_effect=AssertionError('no IO')),mock.patch('subprocess.Popen',side_effect=AssertionError('no process')),mock.patch('builtins.print'):
            self.assertEqual(setup.main([]),0)
    def test_missing_reviewed_digest_stops_before_root_confirmation(self):
        with mock.patch.object(setup,'confirm',side_effect=AssertionError('no confirmation')),mock.patch('builtins.print'):
            self.assertEqual(setup.main(['--install']),2)
    def test_nonroot_stops_before_opening_terminal(self):
        with mock.patch.object(os,'getresuid',return_value=(1000,)*3),mock.patch('os.open',side_effect=AssertionError('no IO')):
            with self.assertRaises(setup.Refused):setup.confirm('a'*64,'INSTALL_SCOPE_A')
    def test_operator_interrupt_is_a_fixed_stop_without_automatic_retry(self):
        with mock.patch.object(setup,'confirm',side_effect=KeyboardInterrupt),mock.patch('subprocess.Popen',side_effect=AssertionError('no process')),mock.patch('builtins.print') as printed:
            self.assertEqual(setup.main(['--install','--reviewed-plan','a'*64]),2)
            self.assertIn('OPERATOR_INTERRUPTED',printed.call_args.args[0])
    def test_collision_free_allocation_accepts_without_executing_commands(self):
        setup.collision_checks(b'root:x:0:0::/:/bin/sh\n',b'root:x:0:\n',b'fixture:100000:65536\n',b'fixture:100000:65536\n')
    def test_existing_name_numeric_or_host_subrange_identity_is_refused(self):
        for row in (b'loopn-worker:x:1000:1000::/:/bin/sh\n',b'fixture:x:61020:1000::/:/bin/sh\n',
                b'fixture:x:210000:1000::/:/bin/sh\n',b'fixture:x:1000:61022::/:/bin/sh\n'):
            with self.subTest(row=row):
                with self.assertRaises(setup.Refused):setup.collision_checks(row,b'root:x:0:\n',b'',b'')
    def test_overlapping_or_numeric_principal_submaps_are_refused(self):
        for row in (b'existing:165536:65536\n',b'existing:60000:2000\n',b'61021:100000:65536\n',b'loopn-worker:100000:65536\n'):
            with self.assertRaises(setup.Refused):setup.collision_checks(b'root:x:0:0::/:/bin/sh\n',b'root:x:0:\n',row,b'')
    def test_malformed_or_overflow_submap_is_not_ignored(self):
        for row in (b'fixture:1:0\n',b'fixture:4294967295:2\n',b'fixture:nan:1\n',b'incomplete\n'):
            with self.assertRaises(setup.Refused):setup.intervals(row)
    def test_foreground_root_stagers_keep_tty_without_killing_operator_group(self):
        reader,writer=os.pipe();os.close(writer)
        stream=os.fdopen(reader,'rb',buffering=0)
        process=SimpleNamespace(stdout=stream,pid=12345,wait=mock.Mock(return_value=0),poll=mock.Mock(return_value=0))
        with mock.patch.object(subprocess,'Popen',return_value=process) as popen,mock.patch('os.killpg',side_effect=AssertionError('operator group must not be killed')):
            self.assertEqual(setup.command(('/reviewed/stager',),foreground=True),(0,b''))
            self.assertFalse(popen.call_args.kwargs['start_new_session'])
            self.assertEqual(set(popen.call_args.kwargs['env']),{'PATH','LANG'})
    def test_failed_action_keeps_its_intent_instead_of_success_receipt(self):
        s=setup.Setup({},'a'*64,{},1000,Path('/fixture'));s.data={'actions':[]}
        snapshots=[]
        def persist():snapshots.append(copy.deepcopy(s.data))
        with mock.patch.object(s,'persist',side_effect=persist):
            with self.assertRaises(RuntimeError):s.action('fixed-operation',lambda:(_ for _ in ()).throw(RuntimeError()))
        self.assertEqual(snapshots[0]['actions'][0]['state'],'INTENT');self.assertEqual(s.data['actions'][0]['state'],'INTENT')
    def test_changed_directory_receipt_stops_postflight_before_host_queries(self):
        with tempfile.TemporaryDirectory() as temp:
            path=Path(temp);info=path.stat();s=setup.Setup({},'a'*64,{},1000,path)
            s.data={'files':[],'directories':[{'path':temp,'dev':info.st_dev,'ino':info.st_ino,'uid':info.st_uid,'gid':info.st_gid,'mode':0o755}]}
            with mock.patch.object(setup,'unit_state',side_effect=AssertionError('custody must stop first')):
                with self.assertRaises(setup.Refused):s.postflight()


class ReviewedPlanTests(unittest.TestCase):
    def plan(self,source):
        return {'schema':setup.SCHEMA,'baseline':{'pr':16,'commit':'fe94af7de2528d70da943e0d142577355a6602b2','tree':'f4c64bf7b08317bba7a462d3a602fe545f9add0e'},
            'source':source,'script_sha256':setup.sha(b'reviewed inert script'),'additional_spend':0,'billing_evidence':{'source':'owner_confirmation'},'approved_scope':'A_ONLY'}
    def test_foreign_scope_cannot_reach_script_or_archive_read(self):
        _,fixture,_=archive_fixture();plan=self.plan(fixture['source']);plan['approved_scope']='NATIVE'
        raw=setup.canonical(plan)
        with mock.patch.object(setup,'read_regular',side_effect=[raw]) as read:
            with self.assertRaises(setup.Refused):setup.load_reviewed(Path('/fixture'),setup.sha(raw),1000)
            self.assertEqual(read.call_count,1)
    def test_exact_plan_binds_script_archive_and_every_source_file(self):
        archive,fixture,files=archive_fixture();raw=setup.canonical(self.plan(fixture['source']))
        with mock.patch.object(setup,'read_regular',side_effect=[raw,b'reviewed inert script',archive]):
            self.assertEqual(setup.load_reviewed(Path('/fixture'),setup.sha(raw),1000)[1],files)


class OwnedDeactivationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir=Path.home());self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)/'installed';self.root.mkdir();self.root.chmod(0o755)
        self.source=self.root/'source.py';self.source.write_bytes(b'# reviewed\n');self.source.chmod(0o644)
        self.private=Path(self.temp.name)/'private';self.private.write_bytes(b'retained fixture\n')
        info=self.root.stat()
        self.receipt={'schema':'loopn.scope-a-receipt.v1','plan_sha256':'a'*64,'status':'INSTALLED_NATIVE_DISABLED','actions':[],
            'files':[setup.file_record(self.source)],'directories':[{'path':str(self.root),'dev':info.st_dev,'ino':info.st_ino,'uid':info.st_uid,'gid':info.st_gid,'mode':0o755}]}
        self.s=setup.Setup({},'a'*64,{},os.getuid(),Path(self.temp.name))
        patches=(mock.patch.object(setup,'SOURCE',self.root),mock.patch.object(setup,'read_regular',side_effect=lambda *a,**k:setup.canonical(self.receipt)),
            mock.patch.object(setup,'unit_state',return_value=ABSENT),mock.patch.object(self.s,'persist'),mock.patch.object(self.s,'call'))
        for patch in patches:patch.start();self.addCleanup(patch.stop)
    def test_only_recorded_unchanged_source_is_removed_private_state_retained(self):
        self.s.deactivate();self.assertFalse(self.root.exists());self.assertTrue(self.private.exists())
        self.assertEqual(self.s.data['status'],'DEACTIVATED_PRIVATE_STATE_RETAINED')
    def test_changed_file_is_retained_without_daemon_reload(self):
        self.source.write_bytes(b'changed\n')
        with self.assertRaises(setup.Refused):self.s.deactivate()
        self.assertTrue(self.source.exists());self.s.call.assert_not_called()
    def test_replaced_inode_with_identical_bytes_is_retained(self):
        old=self.root/'old';self.source.rename(old);self.source.write_bytes(b'# reviewed\n');self.source.chmod(0o644)
        with self.assertRaises(setup.Refused):self.s.deactivate()
        self.assertTrue(self.source.exists())
    def test_active_foreign_unit_is_not_stopped_or_removed(self):
        with mock.patch.object(setup,'unit_state',return_value={'LoadState':'loaded','ActiveState':'active','FragmentPath':'/foreign'}):
            with self.assertRaises(setup.Refused):self.s.deactivate()
        self.assertTrue(self.source.exists());self.s.call.assert_not_called()
    def test_unlisted_file_is_retained_and_directory_removal_does_not_force_it(self):
        extra=self.root/'unknown';extra.write_bytes(b'retain\n')
        with self.assertRaises(OSError):self.s.deactivate()
        self.assertTrue(extra.exists());self.assertTrue(self.private.exists())
    def test_later_scope_state_blocks_scope_a_cleanup(self):
        with mock.patch('os.path.lexists',return_value=True):
            with self.assertRaises(setup.Refused):self.s.deactivate()
        self.assertTrue(self.source.exists());self.s.call.assert_not_called()


class ScopeASharedResultTests(unittest.TestCase):
    def test_partial_changes_are_explicit_and_private_metadata_not_exported(self):
        with tempfile.TemporaryDirectory() as temp,mock.patch('os.chown'),mock.patch('os.fchown'):
            setup.shared_report(Path(temp),os.getuid(),'a'*64,'MANUAL_REQUIRED','FIXED_SETUP_COMMAND_FAILED',action='install',changes=True)
            raw=(Path(temp)/'Loopn_M2_Scope_A_Result/report.json').read_bytes();report=json.loads(raw)
        self.assertTrue(report['system_changes_may_exist']);self.assertFalse(report['installation_completed'])
        self.assertFalse(report['native_acceptance_established']);self.assertFalse(report['billing_reinvestigated'])
        for forbidden in ('uid','hostname','device_ip','account','path','stdout','stderr','token'):self.assertNotIn(forbidden,report)
    def test_deactivation_does_not_overwrite_install_result(self):
        with tempfile.TemporaryDirectory() as temp,mock.patch('os.chown'),mock.patch('os.fchown'):
            for action in ('install','deactivate'):setup.shared_report(Path(temp),os.getuid(),'a'*64,'FIXTURE','FIXED_REASON',action=action,changes=True)
            self.assertTrue(setup.result_directory(Path(temp),'install').is_dir());self.assertTrue(setup.result_directory(Path(temp),'deactivate').is_dir())


if __name__=='__main__':unittest.main()
