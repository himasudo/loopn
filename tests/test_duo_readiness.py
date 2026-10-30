"""Offline unit tests: no real namespaces, policy changes, credentials or network."""
import copy
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock
from tools.duo import readiness as r, sandbox as sb


def observed():
    return {'uid': 1000, 'euid': 1000, 'gid': 1000, 'groups': [1000],
            'nested_role': '', 'bwrap': {'mode': 0o100755, 'uid': 0, 'file_caps': False}, 'namespaces': {k: k + ':outer' for k in ('user', 'mnt', 'pid', 'ipc', 'uts', 'net')}}


def child(role='tests'):
    return json.dumps({'uid': 1000, 'gid': 1000, 'role': role,
                       'namespaces': {k: k + ':inner' for k in ('user', 'mnt', 'pid', 'ipc', 'uts', 'net')}})


class Readiness(unittest.TestCase):
    def check(self, code=0, out=None, err='', ctx=None, role='tests'):
        return r.check(['exact', '--unshare-net'], role=role,
                       runner=mock.Mock(return_value=subprocess.CompletedProcess([], code, child(role) if out is None else out, err)),
                       observe=lambda: ctx or observed())

    def test_ready_requires_role_identity_and_namespace_evidence(self):
        self.assertEqual(self.check().status, r.Status.READY)
        for field, value in [('uid', 0), ('gid', 0), ('role', 'implementer'), ('namespaces', observed()['namespaces'])]:
            data = json.loads(child()); data[field] = value
            self.assertEqual(self.check(out=json.dumps(data)).status, r.Status.CONTEXT_MISMATCH)
        self.assertEqual(self.check(out='').status, r.Status.PROBE_FAILED)

    def test_raw_evidence_and_role_denial(self):
        ctx = observed(); ctx['nested_role'] = 'tests'
        e = self.check(1, err='bwrap: Operation not permitted\nRAW\n', ctx=ctx)
        self.assertEqual(e.status, r.Status.NESTED_SANDBOX_DENIED)
        self.assertEqual(e.stderr, 'bwrap: Operation not permitted\nRAW\n')
        self.assertEqual(e.command, ('exact', '--unshare-net'))
        self.assertEqual(e.exit_status, 1)
        self.assertEqual(e.evidence()['context'], {**ctx, 'probe': None})
        self.assertEqual(self.check(1, err='Permission denied').status, r.Status.POLICY_DENIED)

    def test_network_and_credentials_are_separate(self):
        for text, status in [('network namespace unavailable', r.Status.NETWORK_NAMESPACE_UNAVAILABLE),
                             ('loopback_unavailable', r.Status.LOOPBACK_UNAVAILABLE),
                             ('credential_or_host_mount_detected', r.Status.CREDENTIAL_OR_HOST_MOUNT_DETECTED),
                             ('privileged_execution', r.Status.PRIVILEGED_EXECUTION),
                             ('unknown problem', r.Status.PROBE_FAILED)]:
            self.assertEqual(self.check(1, err=text).status, status)

    def test_root_and_unsupported_role_never_execute(self):
        run = mock.Mock(); ctx = observed(); ctx['euid'] = 0
        self.assertEqual(r.check([], role='tests', runner=run, observe=lambda: ctx).status, r.Status.PRIVILEGED_EXECUTION)
        self.assertEqual(r.check([], role='reviewer', runner=run, observe=observed).status, r.Status.UNSUPPORTED)
        run.assert_not_called()

    def test_missing_facility_and_timeout_fail_closed(self):
        for exc in (FileNotFoundError('missing bwrap'), subprocess.TimeoutExpired(['exact'], 20)):
            e = r.check(['exact'], role='tests', runner=mock.Mock(side_effect=exc), observe=observed)
            self.assertEqual(e.status, r.Status.PROBE_FAILED if isinstance(exc, subprocess.TimeoutExpired) else r.Status.UNSUPPORTED)
            self.assertTrue(e.stderr)

    def test_context_change_invalidates_probe(self):
        after = observed(); after['namespaces']['net'] = 'changed'
        e = r.check([], role='tests', runner=mock.Mock(return_value=subprocess.CompletedProcess([], 0, child(), '')),
                    observe=mock.Mock(side_effect=[observed(), after]))
        self.assertEqual(e.status, r.Status.CONTEXT_MISMATCH)

    def test_wrap_denial_preserves_evidence_and_never_returns_launch(self):
        failure = self.check(1, err='Permission denied')
        with tempfile.TemporaryDirectory() as d, mock.patch.object(r, 'check', return_value=failure) as check:
            with self.assertRaises(sb.SandboxError) as cm:
                sb.wrap(['expensive-agent'], role='implementer', cwd=d, sandbox_root=d, rw=[d], env={'SECRET_TOKEN': 'hidden'})
            self.assertEqual(cm.exception.evidence, failure.evidence())
            command = check.call_args.args[0]
            self.assertNotIn('hidden', command)
            self.assertNotIn('expensive-agent', command)
            for arg in ('--unshare-user', '--unshare-pid', '--unshare-ipc', '--unshare-uts', '--cap-drop', '--clearenv', sb.NETGATE):
                self.assertIn(arg, command)
            self.assertEqual(check.call_args.kwargs['role'], 'implementer')

    def test_test_role_never_shares_network(self):
        with self.assertRaises(sb.SandboxError):
            sb.wrap(['true'], role='tests', cwd='/', sandbox_root='/unused', network=True)
        ready = self.check()
        with tempfile.TemporaryDirectory() as d, mock.patch.object(r, 'check', return_value=ready) as check:
            command = sb.wrap(['true'], role='tests', cwd=d, sandbox_root=d, rw=[d])
            self.assertIn('--unshare-net', command)
            self.assertIn('--unshare-net', check.call_args.args[0])
            self.assertNotIn(sb.NETGATE, check.call_args.args[0])

    def test_early_gate_checks_both_roles_without_preparing_home(self):
        with mock.patch.object(r, 'check', side_effect=[self.check(role='implementer'), self.check()]) as check, mock.patch.object(sb, 'prepare_home') as home:
            self.assertTrue(sb.available()[0])
            self.assertEqual([c.kwargs['role'] for c in check.call_args_list], ['implementer', 'tests'])
            home.assert_not_called()

    def test_outer_loopback_requirement_is_read_only_and_fail_closed(self):
        run = mock.Mock()
        for flags in ('0x0', None):
            ctx = observed(); ctx['loopback_flags'] = flags
            e = r.check([], role='tests', runner=run, observe=lambda: ctx, require_loopback=True)
            self.assertEqual(e.status, r.Status.LOOPBACK_UNAVAILABLE)
        run.assert_not_called()

    def test_root_directory_mode_is_fingerprinted(self):
        from tools.duo import adopt
        with tempfile.TemporaryDirectory() as d:
            p = Path(d); p.chmod(0o700)
            before = adopt.fingerprint(p)
            p.chmod(0o750)
            self.assertNotEqual(before, adopt.fingerprint(p))

    def test_privileged_or_replaceable_bwrap_is_refused_without_execution(self):
        run = mock.Mock()
        for update in ({'mode': 0o104755}, {'mode': 0o100777}, {'uid': 1000}, {'file_caps': True}, {'mode': 0}):
            ctx = observed(); ctx['bwrap'].update(update)
            self.assertEqual(r.check([], role='tests', runner=run, observe=lambda: ctx).status, r.Status.UNSUPPORTED)
        run.assert_not_called()

    def test_timeout_preserves_partial_raw_output(self):
        run = mock.Mock(side_effect=subprocess.TimeoutExpired(['exact'], 20, output=b'partial out', stderr=b'raw error'))
        e = r.check(['exact'], role='tests', runner=run, observe=observed)
        self.assertEqual(e.stdout, 'partial out')
        self.assertIn('raw error', e.stderr)
        self.assertIsNone(e.exit_status)

    def test_supervisor_records_gate_denial_as_security_block(self):
        from tools.duo import supervisor as sv
        driver = sv.Runner.__new__(sv.Runner)
        driver.st = {'next': 'implement', 'segments': []}
        driver.spec = {'sandbox': False}
        driver.job = mock.Mock()
        driver.save = mock.Mock()
        driver.check_guards = mock.Mock()
        evidence = self.check(1, err='Permission denied').evidence()
        driver.loop = mock.Mock(side_effect=sb.SandboxError('gate refused', evidence))
        def finish(status, reason, kind):
            driver.st['status'] = status
        driver.finish = mock.Mock(side_effect=finish)
        self.assertEqual(driver.run(), sv.B_SECURITY)
        driver.job.event.assert_any_call('sandbox_readiness_denied', evidence=evidence, reason='gate refused')
        driver.finish.assert_called_once_with(sv.B_SECURITY, 'gate refused', 'sandbox_unavailable')
