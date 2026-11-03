"""Focused Scope A diagnostics simulations. No real installer/host experiment.

Account utilities, manager commands and installed paths are mocked. Real I/O is
confined to temporary result fixtures; no runtime, auth or container is executed.
"""
from contextlib import ExitStack
import errno
import io
import json
import os
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from tools import m2_scope_a_setup as setup


SECRET_PATH='/home/private-owner/private-device/review-package'
PRIVATE_UID=184927
PRIVATE_GID=184928
PLAN='a'*64
ROOT=Path(__file__).resolve().parents[1]
ANCESTRY=setup.ancestry


def metadata(mode=stat.S_IFDIR|0o755,uid=0,gid=0):
    return SimpleNamespace(st_mode=mode,st_uid=uid,st_gid=gid)


def custody_error():
    with mock.patch.object(Path,'lstat',return_value=metadata(stat.S_IFDIR|0o775,PRIVATE_UID,PRIVATE_GID)):
        try:ANCESTRY(Path(SECRET_PATH),{0,PRIVATE_UID})
        except setup.Refused as error:return error
    raise AssertionError('unsafe custody accepted')


class DirectoryCustodyDiagnosticTests(unittest.TestCase):
    def test_each_original_predicate_remains_fail_closed_with_correct_conditions(self):
        cases=((stat.S_IFDIR|0o775,PRIVATE_UID,'group_writable',True),
            (stat.S_IFDIR|0o757,PRIVATE_UID,'other_writable',True),
            (stat.S_IFDIR|0o755,99999,'owner_matches_policy',False),
            (stat.S_IFLNK|0o777,PRIVATE_UID,'object_kind','SYMLINK'),
            (stat.S_IFREG|0o644,PRIVATE_UID,'object_kind','REGULAR_FILE'))
        for mode,uid,key,want in cases:
            with self.subTest(condition=key),mock.patch.object(Path,'lstat',return_value=metadata(mode,uid,PRIVATE_GID)):
                with self.assertRaisesRegex(setup.Refused,'^UNSAFE_DIRECTORY_CUSTODY$') as caught:
                    setup.ancestry(SECRET_PATH,{0,PRIVATE_UID})
                error=caught.exception
                self.assertEqual(error.observed[key],want)
                self.assertEqual(error.expected['owner_policy'],'ROOT_OR_INVOKING_OPERATOR')
                self.assertEqual(error.private['owner_id'],uid)
                self.assertEqual(error.private['failing_path'],SECRET_PATH)
    def test_root_only_policy_does_not_admit_operator_owned_ancestors(self):
        with mock.patch.object(Path,'lstat',return_value=metadata(uid=PRIVATE_UID)):
            with self.assertRaises(setup.Refused) as caught:setup.ancestry(SECRET_PATH,{0})
        self.assertEqual(caught.exception.expected['owner_policy'],'ROOT_ONLY')
        self.assertFalse(caught.exception.observed['owner_matches_policy'])
    def test_ancestor_location_is_coarse_public_and_exact_only_in_private_record(self):
        def observed(path):return metadata(stat.S_IFDIR|(0o777 if path==Path(SECRET_PATH).parent else 0o755))
        with mock.patch.object(Path,'lstat',autospec=True,side_effect=observed):
            with self.assertRaises(setup.Refused) as caught:setup.ancestry(SECRET_PATH,{0})
        self.assertEqual(caught.exception.observed['directory_position'],'ANCESTOR')
        self.assertEqual(caught.exception.private['failing_path'],str(Path(SECRET_PATH).parent))
    def test_safe_literal_directories_still_check_every_ancestor(self):
        with mock.patch.object(Path,'lstat',return_value=metadata()) as inspect:
            setup.ancestry(SECRET_PATH,{0})
        self.assertEqual(inspect.call_count,len(Path(SECRET_PATH).parents)+1)
    def test_metadata_error_is_unknown_not_a_false_unsafe_configuration(self):
        error=PermissionError(errno.EACCES,'private-host-details',SECRET_PATH)
        with mock.patch.object(Path,'lstat',side_effect=error):
            with self.assertRaisesRegex(setup.Refused,'^DIRECTORY_CUSTODY_METADATA_UNAVAILABLE$') as caught:
                setup.ancestry(SECRET_PATH,{0})
        self.assertEqual(caught.exception.observed,{'metadata_available':False,'directory_position':'CHECKED_DIRECTORY'})
        self.assertNotIn('owner_matches_policy',caught.exception.observed)
        self.assertEqual(caught.exception.private['errno'],errno.EACCES)
    def test_regular_file_ownership_and_mode_evidence_is_sanitized(self):
        info=SimpleNamespace(st_mode=stat.S_IFREG|0o664,st_uid=PRIVATE_UID,st_gid=PRIVATE_GID,st_nlink=2,st_size=12)
        with (mock.patch.object(setup,'ancestry'),mock.patch.object(os,'open',return_value=91),mock.patch.object(os,'close') as close,
                mock.patch.object(os,'fstat',return_value=info)):
            with self.assertRaisesRegex(setup.Refused,'^UNSAFE_FILE_CUSTODY$') as caught:
                setup.read_regular(SECRET_PATH,10,{0},mode=0o600)
        self.assertFalse(caught.exception.observed['single_link'])
        self.assertFalse(caught.exception.observed['exact_mode_matches'])
        self.assertFalse(caught.exception.observed['within_size_bound'])
        close.assert_called_once_with(91)


class CustodyCallsiteTests(unittest.TestCase):
    def test_all_three_package_reads_identify_their_actual_callsite(self):
        plan=json.loads((ROOT/'docs/M2_Scope_A_Plan.json').read_bytes());plan['script_sha256']=setup.sha(b'fixture script')
        raw=setup.canonical(plan)
        for before,check in (([], 'PKG_PLAN_CUSTODY'),([raw],'PKG_INSTALLER_CUSTODY'),([raw,b'fixture script'],'PKG_ARCHIVE_CUSTODY')):
            progress=setup.Progress()
            with self.subTest(check=check),mock.patch.object(setup,'read_regular',side_effect=[*before,custody_error()]):
                with self.assertRaises(setup.Refused) as caught:setup.load_reviewed(Path(SECRET_PATH),setup.sha(raw),PRIVATE_UID,progress)
            report=setup.report_context(progress,caught.exception)
            self.assertEqual((report['stage'],report['check_id']),('PACKAGE_VALIDATION',check))
            self.assertEqual(report['persistent_installation_state'],'NO_PERSISTENT_INSTALLATION_STARTED')
            self.assertTrue(report['observed']['group_writable'])
    def test_all_25_preflight_custody_contexts_report_distinct_fixed_ids_before_writes(self):
        expected=['PF_OS_RELEASE_CUSTODY',*setup.PROGRAM_CHECK_IDS.values(),'PF_NSSWITCH_CUSTODY','PF_SUBUID_CUSTODY','PF_SUBGID_CUSTODY',
            *('PF_TARGET_'+name+'_PARENT_CUSTODY' for name in ('CONFIG','SOURCE','CONTROLLER_HOME','WORKER_HOME','WORKER_RUN','SUPERVISION'))]
        self.assertEqual(len(expected),25);self.assertEqual(len(set(expected)),25)
        for index,check in enumerate(expected):
            progress=setup.Progress();s=setup.Setup({},PLAN,{},PRIVATE_UID,Path(SECRET_PATH),progress);seen=[]
            def ancestry(path,owners):
                seen.append((path,owners))
                if len(seen)==index+1:raise custody_error()
            def read(path,*args,**kwargs):
                setup.ancestry(Path(path).parent,{0})
                return {'/usr/lib/os-release':b'ID=ubuntu\nVERSION_ID="24.04"\n','/etc/nsswitch.conf':b'passwd: files\ngroup: files\n'}.get(str(path),b'')
            def command(argv,**kwargs):
                if argv==('/usr/bin/systemctl','--version'):return 0,b'systemd 255\n'
                if argv[0]=='/usr/bin/getent':return 0,b'root:x:0:0::/:/bin/sh\n' if argv[-1]=='passwd' else b'root:x:0:\n'
                raise AssertionError('unexpected command')
            with self.subTest(check=check),ExitStack() as stack:
                for target,name,value in ((setup.sys,'version_info',(3,12,0)),(os,'uname',SimpleNamespace(machine='x86_64'))):
                    stack.enter_context(mock.patch.object(target,name,value if name=='version_info' else mock.Mock(return_value=value)))
                stack.enter_context(mock.patch.object(s,'preflight_runtime',return_value={}))
                stack.enter_context(mock.patch.object(setup,'ancestry',side_effect=ancestry))
                stack.enter_context(mock.patch.object(setup,'read_regular',side_effect=read))
                stack.enter_context(mock.patch.object(Path,'resolve',autospec=True,side_effect=lambda path,**kw:path))
                stack.enter_context(mock.patch.object(Path,'lstat',return_value=metadata(stat.S_IFREG|0o755)))
                stack.enter_context(mock.patch.object(Path,'is_file',return_value=True))
                stack.enter_context(mock.patch.object(setup,'command',side_effect=command))
                stack.enter_context(mock.patch('os.path.lexists',return_value=False))
                stack.enter_context(mock.patch.object(os,'mkdir',side_effect=AssertionError('no installation write')))
                stack.enter_context(mock.patch.object(s,'persist',side_effect=AssertionError('no receipt write')))
                with self.assertRaises(setup.Refused) as caught:s.install()
            report=setup.report_context(progress,caught.exception)
            self.assertEqual(report['stage'],'PREFLIGHT');self.assertEqual(report['check_id'],check)
            self.assertIs(report['persistent_system_changes_began'],False)
            self.assertEqual(report['persistent_installation_state'],'NO_PERSISTENT_INSTALLATION_STARTED')
    def test_runtime_discovery_remains_a_separate_stage_and_error_family(self):
        s=setup.Setup({},PLAN,{},PRIVATE_UID,Path(SECRET_PATH))
        with (mock.patch.object(setup.sys,'version_info',(3,12,0)),mock.patch.object(os,'uname',return_value=SimpleNamespace(machine='x86_64')),
                mock.patch.object(setup,'read_regular',return_value=b'ID=ubuntu\nVERSION_ID="24.04"'),
                mock.patch.object(s,'preflight_runtime',side_effect=setup.Refused('RUNTIME_PREFLIGHT_UNAVAILABLE')),
                mock.patch.object(os,'mkdir',side_effect=AssertionError('no mutation'))):
            with self.assertRaises(setup.Refused) as caught:s.install()
        self.assertEqual(s.progress.check_id,'PF_PINNED_RUNTIME_DISCOVERY')
        self.assertEqual(str(caught.exception),'RUNTIME_PREFLIGHT_UNAVAILABLE')


class InstallationStartTrackingTests(unittest.TestCase):
    def setup_fixture(self):return setup.Setup({},PLAN,{},PRIVATE_UID,Path(SECRET_PATH))
    def test_rejected_preflight_never_starts_bootstrap_or_receipt(self):
        s=self.setup_fixture()
        with (mock.patch.object(s,'preflight',side_effect=custody_error()),mock.patch.object(os,'mkdir') as mkdir,
                mock.patch.object(s,'persist') as persist):
            with self.assertRaises(setup.Refused):s.install()
        mkdir.assert_not_called();persist.assert_not_called()
        self.assertEqual(s.progress.installation_state(),'NO_PERSISTENT_INSTALLATION_STARTED')
    def test_uncertain_bootstrap_creation_is_not_reported_as_no_changes(self):
        s=self.setup_fixture()
        with mock.patch.object(s,'preflight'),mock.patch.object(os,'mkdir',side_effect=OSError(errno.EIO,'private',SECRET_PATH)):
            with self.assertRaises(OSError):s.install()
        self.assertEqual(s.progress.installation_state(),'PERSISTENT_INSTALLATION_START_UNKNOWN')
        self.assertIsNone(s.progress.persistent_started);self.assertEqual(s.progress.check_id,'IN_RECEIPT_DIRECTORY_CREATE')
    def test_exclusive_creation_collision_is_not_adopted_or_called_a_new_install(self):
        s=self.setup_fixture()
        with mock.patch.object(s,'preflight'),mock.patch.object(os,'mkdir',side_effect=FileExistsError),mock.patch.object(s,'persist') as persist:
            with self.assertRaises(FileExistsError):s.install()
        persist.assert_not_called();self.assertEqual(s.progress.installation_state(),'NO_PERSISTENT_INSTALLATION_STARTED')
    def test_successful_mkdir_then_metadata_failure_is_partial_even_without_receipt(self):
        s=self.setup_fixture()
        with (mock.patch.object(s,'preflight'),mock.patch.object(os,'mkdir'),mock.patch.object(os,'chmod',side_effect=PermissionError),
                mock.patch.object(s,'persist') as persist):
            with self.assertRaises(PermissionError):s.install()
        persist.assert_not_called();self.assertIsNone(s.data)
        self.assertIs(s.progress.persistent_started,True);self.assertEqual(s.progress.installation_state(),'PARTIAL_INSTALLATION')
        self.assertEqual(s.progress.check_id,'IN_RECEIPT_DIRECTORY_METADATA')
    def test_private_operation_paths_never_become_shared_check_ids(self):
        s=self.setup_fixture();s.data={'actions':[]};s.progress.persistent_started=True
        with mock.patch.object(s,'persist'):
            with self.assertRaises(setup.Refused):s.action('mkdir:'+SECRET_PATH,lambda:(_ for _ in ()).throw(custody_error()))
        self.assertEqual(s.progress.check_id,'IN_MKDIR')
        self.assertEqual(s.data['actions'][0]['operation'],'mkdir:'+SECRET_PATH)
    def test_completed_installation_is_not_downgraded_when_reporting_fails(self):
        progress=setup.Progress();progress.persistent_started=True;progress.completed=True
        report=setup.report_context(progress,OSError())
        self.assertTrue(report['installation_completed']);self.assertEqual(report['persistent_installation_state'],'INSTALLATION_COMPLETED')


class FailureReportTests(unittest.TestCase):
    def main_simulation(self, *, operation=None,read_error=None,report_error=None,action='install'):
        captured={};printed=io.StringIO();instances=[]
        original=setup.Setup
        def construct(*args,**kwargs):
            s=original(*args,**kwargs);instances.append(s)
            if operation is not None:setattr(s,action,lambda:operation(s))
            s.persist=mock.Mock() # in-memory receipt observations only
            return s
        def load(package,expected,owner,progress):
            progress.mark('PACKAGE_VALIDATION','PKG_PLAN_CUSTODY')
            if read_error is not None:raise read_error
            return {},{}
        def report(*args,**kwargs):
            captured.update(args=args,**kwargs)
            if report_error is not None:raise report_error
        with (mock.patch.object(setup,'confirm'),mock.patch.dict(os.environ,{'SUDO_UID':str(PRIVATE_UID)}),
                mock.patch('os.path.lexists',return_value=False),mock.patch.object(setup,'load_reviewed',side_effect=load),
                mock.patch.object(setup,'Setup',side_effect=construct),mock.patch.object(setup,'shared_report',side_effect=report),
                mock.patch('sys.stderr',printed),mock.patch.object(setup.subprocess,'Popen',side_effect=AssertionError('no command'))):
            code=setup.main(['--'+action,'--reviewed-plan',PLAN])
        return code,captured,printed.getvalue(),instances
    def test_main_package_rejection_shares_no_identifiers_and_reports_no_installation_started(self):
        code,shared,console,instances=self.main_simulation(read_error=custody_error())
        self.assertEqual(code,2);self.assertEqual(instances,[])
        self.assertFalse(shared['changes']);self.assertEqual(shared['context']['check_id'],'PKG_PLAN_CUSTODY')
        self.assertEqual(shared['context']['persistent_installation_state'],'NO_PERSISTENT_INSTALLATION_STARTED')
        self.assertTrue(shared['context']['observed']['group_writable'])
        text=console+json.dumps(shared['context'])
        for private in (SECRET_PATH,str(PRIVATE_UID),str(PRIVATE_GID),'private-owner','private-device'):self.assertNotIn(private,text)
        self.assertIn(SECRET_PATH,json.dumps(shared['private']))
    def test_main_preflight_failure_never_rewrites_a_receipt(self):
        def reject(s):s.progress.mark('PREFLIGHT','PF_SUBUID_CUSTODY');raise custody_error()
        code,shared,console,instances=self.main_simulation(operation=reject)
        self.assertEqual(code,2);instances[0].persist.assert_not_called()
        self.assertEqual(shared['context']['stage'],'PREFLIGHT');self.assertFalse(shared['changes'])
        self.assertIn('NO_PERSISTENT_INSTALLATION_STARTED',console)
    def test_reading_old_deactivation_receipt_then_rejecting_does_not_mark_it_partial(self):
        def reject(s):
            s.data={'status':'INSTALLED_NATIVE_DISABLED'};s.progress.mark('DEACTIVATION_PREFLIGHT','DA_LATER_SCOPE_ABSENT')
            raise setup.Refused('LATER_SCOPE_REQUIRES_SEPARATE_RECOVERY')
        code,shared,console,instances=self.main_simulation(operation=reject,action='deactivate')
        self.assertEqual(code,2);instances[0].persist.assert_not_called()
        self.assertEqual(instances[0].data['status'],'INSTALLED_NATIVE_DISABLED')
        self.assertEqual(shared['context']['persistent_installation_state'],'NOT_AN_INSTALLATION_ATTEMPT')
        self.assertIs(shared['context']['persistent_system_changes_began'],False)
    def test_result_write_failure_preserves_original_check_and_sanitized_console(self):
        code,shared,console,_=self.main_simulation(read_error=custody_error(),report_error=OSError(errno.EACCES,'private-owner',SECRET_PATH))
        self.assertEqual(code,2);self.assertIn('PKG_PLAN_CUSTODY',console);self.assertIn('UNAVAILABLE_PRESERVE_EXISTING_RESULTS',console)
        self.assertNotIn(SECRET_PATH,console);self.assertNotIn('private-owner',console)
    def test_main_reports_partial_and_uncertain_changes_without_calling_them_preflight(self):
        for started,state in ((True,'PARTIAL_INSTALLATION'),(None,'PERSISTENT_INSTALLATION_START_UNKNOWN')):
            def reject(s):
                s.progress.mark('INSTALLATION','IN_INITIAL_RECEIPT');s.progress.persistent_started=started
                if started:s.data={'status':'INSTALLING'}
                raise OSError(errno.EIO,'private-device',SECRET_PATH)
            with self.subTest(state=state):
                code,shared,console,instances=self.main_simulation(operation=reject)
                self.assertEqual(code,2);self.assertTrue(shared['changes'])
                self.assertEqual(shared['context']['persistent_installation_state'],state)
                self.assertIn(state,console);self.assertNotIn(SECRET_PATH,console)
                if started:
                    instances[0].persist.assert_called_once_with();self.assertEqual(instances[0].data['status'],'PARTIAL')
                else:instances[0].persist.assert_not_called()
    def test_main_reporting_failure_does_not_rewrite_a_completed_installation(self):
        def complete(s):
            s.progress.persistent_started=True;s.progress.completed=True;s.data={'status':'INSTALLED_NATIVE_DISABLED'}
        code,shared,console,instances=self.main_simulation(operation=complete,report_error=PermissionError)
        self.assertEqual(code,2);instances[0].persist.assert_not_called()
        self.assertEqual(instances[0].data['status'],'INSTALLED_NATIVE_DISABLED')
        self.assertIn('INSTALLATION_COMPLETED',console)
        self.assertTrue(shared['context']['installation_completed'])
    def test_existing_result_is_rejected_before_package_validation_or_setup(self):
        with (mock.patch.object(setup,'confirm'),mock.patch.dict(os.environ,{'SUDO_UID':str(PRIVATE_UID)}),
                mock.patch('os.path.lexists',return_value=True),mock.patch.object(setup,'load_reviewed') as load,
                mock.patch.object(setup,'Setup') as construct,mock.patch.object(setup,'shared_report',side_effect=FileExistsError),
                mock.patch('sys.stderr',new_callable=io.StringIO) as console):
            self.assertEqual(setup.main(['--install','--reviewed-plan',PLAN]),2)
        load.assert_not_called();construct.assert_not_called()
        self.assertIn('PKG_NEW_RESULT_REQUIRED',console.getvalue())
        self.assertIn('NO_PERSISTENT_INSTALLATION_STARTED',console.getvalue())
    def test_raw_os_error_paths_and_messages_never_enter_console_or_shared_conditions(self):
        error=PermissionError(errno.EACCES,'private-owner/private-device',SECRET_PATH)
        code,shared,console,_=self.main_simulation(read_error=error)
        self.assertEqual(code,2)
        self.assertNotIn('private-owner',console+json.dumps(shared['context']))
        self.assertEqual(shared['private']['os_error']['filename'],SECRET_PATH)
    def test_shared_condition_filter_rejects_unrecognized_fields_values_and_numeric_ids(self):
        error=setup.Refused('UNSAFE_DIRECTORY_CUSTODY',expected={'owner_policy':SECRET_PATH,'path':SECRET_PATH},
            observed={'owner_id':PRIVATE_UID,'object_kind':SECRET_PATH,'group_writable':SECRET_PATH,'other_writable':True})
        public=setup.report_context(setup.Progress(),error)
        self.assertEqual(public['observed'],{'other_writable':True})
        self.assertNotIn(SECRET_PATH,json.dumps(public));self.assertNotIn(str(PRIVATE_UID),json.dumps(public))
    def test_fixed_fallback_reason_does_not_copy_a_private_refused_message(self):
        self.assertEqual(setup.failure_reason(setup.Refused(SECRET_PATH)),'SETUP_STOPPED_PRESERVE_PRIVATE_RECEIPT_NO_AUTOMATIC_RETRY')
    def test_actual_result_pair_and_root_only_diagnostic_are_separate_and_not_overwritten(self):
        progress=setup.Progress();progress.mark('PACKAGE_VALIDATION','PKG_PLAN_CUSTODY');error=custody_error()
        with tempfile.TemporaryDirectory() as temp,mock.patch.object(os,'fchown') as chown:
            # The production entry point requires root. Tests exercise actual
            # temporary modes/exclusivity and inspect mocked root handoff calls.
            setup.shared_report(Path(temp),os.getuid(),PLAN,'MANUAL_REQUIRED','UNSAFE_DIRECTORY_CUSTODY',action='install',changes=False,
                context=setup.report_context(progress,error),private=setup.private_diagnostic(progress,error,'UNSAFE_DIRECTORY_CUSTODY'))
            result=setup.result_directory(Path(temp),'install')
            pair=(result/'report.json').read_text()+(result/'summary.txt').read_text()
            for private in (SECRET_PATH,str(PRIVATE_UID),str(PRIVATE_GID),'private-device'):self.assertNotIn(private,pair)
            report=json.loads((result/'report.json').read_bytes())
            self.assertEqual(report['schema'],'loopn.scope-a-result.v2');self.assertTrue(report['private_diagnostic_record_created'])
            private=result/'private-diagnostics/diagnostic.json'
            self.assertIn(SECRET_PATH,private.read_text());self.assertIn(str(PRIVATE_UID),private.read_text())
            self.assertEqual(stat.S_IMODE(private.stat().st_mode),0o600)
            self.assertEqual(stat.S_IMODE(private.parent.stat().st_mode),0o700)
            self.assertIn(mock.call(mock.ANY,0,0),chown.call_args_list)
            original=(result/'report.json').read_bytes();private_original=private.read_bytes()
            with self.assertRaises(FileExistsError):
                setup.shared_report(Path(temp),os.getuid(),PLAN,'MANUAL_REQUIRED','OTHER_REASON',action='install',changes=False)
            self.assertEqual((result/'report.json').read_bytes(),original);self.assertEqual(private.read_bytes(),private_original)
    def test_existing_result_symlink_is_never_followed_or_adopted(self):
        with tempfile.TemporaryDirectory() as temp:
            outside=Path(temp)/'retained';outside.mkdir();(outside/'sentinel').write_bytes(b'unchanged')
            setup.result_directory(Path(temp),'install').symlink_to(outside)
            with self.assertRaises(FileExistsError):
                setup.shared_report(Path(temp),os.getuid(),PLAN,'MANUAL_REQUIRED','FIXED_REASON',action='install',changes=False)
            self.assertEqual(list(outside.iterdir()),[outside/'sentinel'])
    def test_replaced_result_directory_custody_is_rejected_before_any_file_write(self):
        info=SimpleNamespace(st_mode=stat.S_IFDIR|0o700,st_uid=PRIVATE_UID,st_dev=1,st_ino=2)
        with (tempfile.TemporaryDirectory() as temp,mock.patch.object(os,'fstat',return_value=info),
                mock.patch.object(setup,'write_all',side_effect=AssertionError('no private write'))):
            parent=os.open(temp,os.O_RDONLY|os.O_DIRECTORY)
            try:
                with self.assertRaisesRegex(setup.Refused,'^RESULT_DIRECTORY_CUSTODY_UNCONFIRMED$'):
                    setup.fresh_result_directory(parent,'fixed-result')
            finally:os.close(parent)


if __name__=='__main__':unittest.main()
