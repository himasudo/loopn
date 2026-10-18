"""Pinned backend protocol simulations and bounded Python peers; no Codex/auth."""
import base64
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from tools import m2_laptop_gap_probe as probe


def controls(**updates):
    value = {key: True for key in probe.SHELL_FIELDS}
    value.update(updates)
    return value


def payload(**updates):
    return b'LOOPN_C04_OBSERVED=' + json.dumps({
        'schema': 'loopn.synthetic-c04-result.v1', **controls(**updates)}).encode() + b'\n'


def active_protocol():
    state = probe.BackendProtocol({'processId': 'loopn-c04-fixed'})
    state.pending.clear()  # Simulate fully written initialize request.
    state.accept(json.dumps({'id': 1, 'result': {'sessionId': 'PRIVATE_SESSION',
                                               'environmentInfo': {'hostname': 'PRIVATE_HOST'}}}).encode())
    state.pending.clear()  # Simulate initialized notification and one start.
    state.accept(b'{"id":2,"result":{"processId":"loopn-c04-fixed","sandboxType":"linuxSeccomp"}}')
    state.pending.clear()  # Simulate the first process/read request.
    return state


def read_response(state, *, stdout=None, **updates):
    data = payload() if stdout is None else stdout
    value = {'chunks': [{'seq': 1, 'stream': 'stdout',
                         'chunk': base64.b64encode(data).decode('ascii')}],
             'nextSeq': 4, 'exited': True, 'exitCode': 0,
             'closed': True, 'failure': None, 'sandboxDenied': False}
    value.update(updates)
    return json.dumps({'id': state.expected_id, 'result': value}).encode()


# This peer fabricates observations. It never executes argv or contacts a model.
PEER = r'''import base64, json, sys, time
mode = sys.argv[1]
if mode == 'timeout':
    time.sleep(10)
if mode == 'output_limit':
    sys.stderr.write('x' * (2 * 1024 * 1024)); sys.stderr.flush(); time.sleep(10)
if mode == 'eof':
    raise SystemExit(0)
def send(value):
    print(json.dumps(value), flush=True)
for line in sys.stdin:
    message = json.loads(line)
    method = message['method']
    if method == 'initialize':
        if mode == 'config_warning':
            print('Error loading config.toml PRIVATE_PATH PRIVATE_TOKEN', file=sys.stderr, flush=True)
        send({'id': message['id'], 'result': {'sessionId': 'PRIVATE_SESSION',
              'environmentInfo': {'hostname': 'PRIVATE_HOST', 'homeDir': 'PRIVATE_HOME'}}})
    elif method == 'initialized':
        pass
    elif method == 'process/start':
        assert message['params']['processId'] == 'loopn-c04-fixed'
        if mode == 'rpc_error':
            send({'id': message['id'], 'error': {'code': -32603,
                  'message': 'No such file or directory PRIVATE_PATH PRIVATE_TOKEN'}})
        elif mode == 'peer_request':
            send({'id': 999, 'method': 'http/request', 'params': {'url': 'PRIVATE_ADDRESS'}})
        else:
            send({'id': message['id'], 'result': {'processId': 'loopn-c04-fixed',
                  'sandboxType': 'linuxSeccomp'}})
    elif method == 'process/read':
        send({'method': 'process/output', 'params': {'processId': 'loopn-c04-fixed',
              'chunk': 'PRIVATE_NOTIFICATION'}})
        send({'id': message['id'], 'result': {
            'chunks': [{'seq': 1, 'stream': 'stdout', 'chunk': sys.argv[2]}],
            'nextSeq': 4, 'exited': True, 'exitCode': 0, 'closed': True,
            'failure': None, 'sandboxDenied': False}})
        send({'method': 'process/closed', 'params': {'processId': 'loopn-c04-fixed', 'seq': 3}})
    else:
        raise AssertionError('unexpected client method')
'''


class BackendStartupTests(unittest.TestCase):
    def test_plan_is_stdio_strict_isolated_and_has_no_remote_or_auth_mode(self):
        home, fixture = Path('/home/PRIVATE'), Path('/tmp/fixed')
        argv = probe.backend_arguments(fixture / 'codex', home, fixture)
        self.assertEqual(argv[-6:], ['exec-server', '--strict-config', '--listen', 'stdio://',
                                     '--linux-sandbox-pid-namespace', 'isolate'])
        self.assertNotIn('--remote', argv)
        self.assertNotIn('inherit', argv)
        self.assertNotIn('login', argv)
        self.assertIn('cli_auth_credentials_store="file"', argv)
        self.assertIn('features.use_legacy_landlock=false', argv)
        self.assertIn('analytics.enabled=false', argv)

    def test_request_retains_raw_denials_as_file_uris_and_empty_command_environment(self):
        home, fixture = Path('/home/PRIVATE'), Path('/tmp/fixed')
        request = probe.backend_request(home, fixture)
        self.assertEqual(request['argv'], ['/usr/bin/python3', '/tmp/fixed/probe.py'])
        self.assertEqual(request['cwd'], fixture.as_uri())
        self.assertFalse(request['tty']); self.assertFalse(request['pipeStdin'])
        self.assertEqual(request['env'], {})
        self.assertEqual(request['envPolicy']['inherit'], 'none')
        self.assertEqual(request['envPolicy']['set'], {'PATH': '/tmp/fixed/empty-path'})
        self.assertFalse(request['sandbox']['useLegacyLandlock'])
        self.assertEqual(request['sandbox']['windowsSandboxLevel'], 'disabled')
        permissions = request['sandbox']['permissions']
        self.assertEqual(permissions['network'], 'restricted')
        entries = permissions['file_system']['entries']
        self.assertEqual([row for row in entries if row['path'].get('path') == home.as_uri()],
                         [{'path': {'type': 'path', 'path': home.as_uri()}, 'access': 'deny'}])
        self.assertFalse(any('.codex' in row['path'].get('path', '') for row in entries))
        self.assertIn({'path': {'type': 'special', 'value': {'kind': 'root'}}, 'access': 'deny'}, entries)

    def test_handshake_uses_one_start_no_resume_and_discards_environment_metadata(self):
        state = probe.BackendProtocol({'processId': 'loopn-c04-fixed'})
        initial = json.loads(state.pending)
        self.assertIsNone(initial['params']['resumeSessionId'])
        state = active_protocol()
        self.assertEqual(state.reads, 1)
        self.assertEqual(state.phase, 'process_read')
        self.assertNotIn('PRIVATE_', repr(state.__dict__))
        state.accept(read_response(state))
        self.assertTrue(all(probe.sandbox_observation(state.result).values()))
        with self.assertRaises(probe.ProbeError):
            state.accept(read_response(state))

    def test_wrong_duplicate_nonfinite_or_unsolicited_responses_cannot_pass(self):
        for raw in (b'{"id":3,"id":3,"result":{}}', b'{"id":true,"result":{}}',
                    b'{"id":99,"result":{}}', b'{"id":3,"result":{},"error":{}}',
                    b'{"id":3,"result":NaN}', b'[]', b'not-json'):
            with self.subTest(raw=raw), self.assertRaises(probe.ProbeError):
                active_protocol().accept(raw)

    def test_missing_or_unsandboxed_start_ack_is_rejected(self):
        for sandbox in (None, 'none', 'external', 'windowsMxc', True):
            state = probe.BackendProtocol({})
            state.pending.clear()
            state.accept(b'{"id":1,"result":{"sessionId":"synthetic"}}')
            state.pending.clear()
            with self.subTest(sandbox=sandbox), self.assertRaises(probe.ProbeError):
                state.accept(json.dumps({'id': 2, 'result': {
                    'processId': 'loopn-c04-fixed', 'sandboxType': sandbox}}).encode())

    def test_peer_requests_unknown_notifications_and_wrong_process_handles_are_rejected(self):
        for row in ({'id': 9, 'method': 'http/request', 'params': {}},
                    {'method': 'fs/readFile', 'params': {'processId': 'loopn-c04-fixed'}},
                    {'method': 'process/output', 'params': {'processId': 'PRIVATE_OTHER'}}):
            with self.subTest(row=row), self.assertRaises(probe.ProbeError) as raised:
                active_protocol().accept(json.dumps(row).encode())
            self.assertNotIn('PRIVATE_', str(raised.exception))

    def test_complete_read_requires_typed_terminal_state_and_valid_chunk_identity(self):
        for updates in ({'nextSeq': True}, {'exited': 'yes'}, {'exitCode': False},
                        {'exited': False}, {'sandboxDenied': True}, {'failure': 'PRIVATE_FAILURE'},
                        {'chunks': [{'seq': 1, 'stream': 'stdout', 'chunk': '**bad-base64**'}]},
                        {'chunks': [{'seq': 4, 'stream': 'stdout', 'chunk': ''}]},
                        {'chunks': [{'seq': 1, 'stream': 'pty', 'chunk': ''}]}):
            with self.subTest(updates=updates), self.assertRaises(probe.ProbeError):
                state = active_protocol(); state.accept(read_response(state, **updates))

    def test_reads_poll_same_process_without_replaying_start_and_require_closed_output(self):
        state = active_protocol()
        state.accept(read_response(state, exited=False, exitCode=None, closed=False))
        self.assertIsNone(state.result)
        pending = json.loads(state.pending)
        self.assertEqual(pending['method'], 'process/read')
        self.assertEqual(pending['params']['afterSeq'], 0)
        self.assertIsNone(pending['params']['maxBytes'])
        state.pending.clear()
        state.accept(read_response(state))
        self.assertEqual(state.reads, 2)
        self.assertEqual(state.result.stdout, payload())

    def run_peer(self, mode='ok', *, seconds=2, **updates):
        with tempfile.TemporaryDirectory() as directory:
            return probe.run_backend([sys.executable, '-I', '-u', '-c', PEER, mode,
                base64.b64encode(payload(**updates)).decode('ascii')], cwd=directory, env={}, request={
                    'processId': 'loopn-c04-fixed'}, seconds=seconds)

    def test_real_python_peer_exercises_bounded_pipes_without_running_codex(self):
        value = self.run_peer()
        self.assertEqual(value, {'schema': 'loopn.synthetic-c04-result.v1', **controls()})
        self.assertNotIn('PRIVATE_', json.dumps(value))

    def test_python_peer_timeout_output_cap_eof_and_requests_fail_closed(self):
        for mode in ('timeout', 'output_limit', 'eof', 'peer_request'):
            with self.subTest(mode=mode), self.assertRaises(probe.ProbeError) as raised:
                self.run_peer(mode, seconds=.2 if mode == 'timeout' else 2)
            self.assertEqual(str(raised.exception), {'timeout': 'backend_deadline',
                'output_limit': 'backend_wire_output_bound', 'eof': 'backend_incomplete_protocol',
                'peer_request': 'backend_unexpected_peer_message'}[mode])
            self.assertEqual(raised.exception.evidence['authenticated_request_status'], 'not_attempted')
            self.assertNotIn('PRIVATE_', json.dumps(raised.exception.evidence))

    def test_rpc_spawn_failure_records_stage_and_errno_without_private_paths(self):
        with self.assertRaises(probe.ProbeError) as raised:
            self.run_peer('rpc_error')
        self.assertEqual(raised.exception.evidence['backend_stage'], 'process_start')
        self.assertIn('ENOENT', raised.exception.evidence['errno_text_signals'])
        self.assertFalse(raised.exception.evidence['cause_confirmed'])
        self.assertNotIn('PRIVATE_', json.dumps(raised.exception.evidence))

    def test_valid_payload_cannot_obscure_a_reported_configuration_fallback(self):
        with self.assertRaises(probe.ProbeError) as raised:
            self.run_peer('config_warning')
        self.assertIn('configuration_load_error', raised.exception.evidence['diagnostic_signals'])
        self.assertNotIn('PRIVATE_', json.dumps(raised.exception.evidence))

    def test_owned_server_group_is_signalled_before_its_leader_is_reaped(self):
        original_popen = probe.subprocess.Popen
        original_killpg = probe.os.killpg
        sequence = []
        owned = []
        def spawn(*args, **kwargs):
            self.assertTrue(kwargs['start_new_session'])
            self.assertTrue(kwargs['close_fds'])
            proc = original_popen(*args, **kwargs)
            original_wait = proc.wait
            def wait(*args, **kwargs):
                sequence.append('wait')
                return original_wait(*args, **kwargs)
            proc.wait = wait
            proc.poll = mock.Mock(side_effect=AssertionError('leader must stay unreaped'))
            owned.append(proc)
            return proc
        def killpg(group, signum):
            self.assertEqual(group, owned[0].pid)
            sequence.append('kill')
            return original_killpg(group, signum)
        with mock.patch.object(probe.subprocess, 'Popen', side_effect=spawn), \
                mock.patch.object(probe.os, 'killpg', side_effect=killpg):
            self.run_peer()
        self.assertEqual(sequence, ['kill', 'wait'])
        self.assertIsNotNone(owned[0].returncode)

    def test_normal_dotenv_is_metadata_only_and_any_present_file_or_link_blocks_auth(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory); codex_home = home / '.codex'; codex_home.mkdir()
            probe.require_no_normal_dotenv(home)
            target = codex_home / '.env'
            for kind in ('file', 'symlink'):
                if kind == 'file':
                    target.write_text('SYNTHETIC-NOT-A-SECRET')
                else:
                    target.symlink_to(home / 'nonexistent')
                with mock.patch.object(Path, 'open', side_effect=AssertionError('contents must not be read')):
                    with self.subTest(kind=kind), self.assertRaises(probe.ProbeError) as raised:
                        probe.require_no_normal_dotenv(home)
                self.assertEqual(raised.exception.evidence['authenticated_request_status'], 'not_attempted')
                self.assertFalse(raised.exception.evidence['dotenv_contents_read'])
                target.unlink()

    def test_backend_compatibility_and_any_missing_or_failed_control_stop_before_auth(self):
        with mock.patch.object(probe, 'run_bounded', return_value=probe.Outcome(0, 'ok', b'--listen', b'')), \
                mock.patch.object(probe, 'run_backend') as run:
            with self.assertRaises(probe.ProbeError):
                probe.backend_preflight(Path('/tmp/codex'), Path('/home/private'), Path('/tmp/fixed'), {})
            run.assert_not_called()
        help_output = probe.Outcome(0, 'ok', b'--listen --strict-config --linux-sandbox-pid-namespace', b'')
        for status in (False, None):
            with mock.patch.object(probe, 'run_bounded', return_value=help_output), \
                    mock.patch.object(probe, 'run_backend', return_value=controls(home_directory_denied=status)), \
                    self.subTest(status=status), self.assertRaises(probe.ProbeError):
                probe.backend_preflight(Path('/tmp/codex'), Path('/home/private'), Path('/tmp/fixed'), {})

    def test_dotenv_metadata_error_is_unknown_and_cannot_authorize_a_turn(self):
        with mock.patch.object(Path, 'lstat', side_effect=PermissionError('PRIVATE_PATH')), \
                self.assertRaises(probe.ProbeError) as raised:
            probe.require_no_normal_dotenv(Path('/home/private'))
        self.assertEqual(str(raised.exception), 'normal_dotenv_metadata_unavailable_no_auth_attempt')
        self.assertEqual(raised.exception.evidence['authenticated_request_status'], 'not_attempted')
        self.assertNotIn('PRIVATE_', json.dumps(raised.exception.evidence))

    def test_backend_leak_reports_fail_while_unavailable_control_stays_manual(self):
        for value, expected_exit, expected_status in ((False, 1, 'FAIL'), (None, 0, 'MANUAL_REQUIRED')):
            with tempfile.TemporaryDirectory() as directory, \
                    mock.patch.object(probe.os, 'getuid', return_value=1000), \
                    mock.patch.object(probe, 'experiment', side_effect=probe.ProbeError(
                        'backend_controls_not_all_passed_no_auth_attempt', {
                            'authenticated_request_status': 'not_attempted',
                            'synthetic_controls': {'home_directory_denied': value}})), \
                    contextlib.redirect_stdout(io.StringIO()):
                target = Path(directory) / 'results'
                self.assertEqual(probe.main(['--approve-synthetic-c04', '--codex', '/unused',
                                            '--output-dir', str(target)]), expected_exit)
                report = json.loads((target / 'report.json').read_text())
                self.assertEqual(report['checks'][0]['status'], expected_status)
                self.assertEqual(report['checks'][1]['id'], 'home_directory_denied')
                self.assertEqual(report['checks'][1]['status'], expected_status)
                self.assertFalse(report['native_execution_enabled'])
    def test_failed_preflight_never_reaches_normal_home_or_authenticated_invocation(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / 'home'; (home / '.codex').mkdir(parents=True)
            version = probe.Outcome(0, 'ok', b'codex-cli 0.163.0\n', b'')
            help_output = probe.Outcome(0, 'ok', b'--ignore-user-config --ignore-rules --config --json --ephemeral --skip-git-repo-check', b'')
            with mock.patch.object(probe, 'secure_executable', return_value=Path('/unused')), \
                    mock.patch.object(probe, 'stage_executable', return_value='a'*64), \
                    mock.patch.object(probe, 'stage_sandbox_companion', return_value={}), \
                    mock.patch.object(probe, 'run_bounded', side_effect=[version, help_output]) as run, \
                    mock.patch.object(probe, 'require_no_normal_dotenv') as dotenv, \
                    mock.patch.object(probe, 'backend_preflight', side_effect=probe.ProbeError('backend_deadline')):
                with self.assertRaises(probe.ProbeError) as raised:
                    probe.experiment(home, '/unused')
                self.assertEqual(run.call_count, 2)
                dotenv.assert_not_called()
                self.assertTrue(raised.exception.evidence['pinned_version_confirmed'])
                self.assertTrue(raised.exception.evidence['exec_flags_confirmed'])
                self.assertEqual(raised.exception.evidence['staged_executable_sha256'], 'a'*64)
                self.assertEqual(raised.exception.evidence['authenticated_request_status'], 'not_attempted')
            self.assertEqual(list((home / '.codex').iterdir()), [])

    def test_present_dotenv_preserves_preflight_pass_but_never_starts_authenticated_turn(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / 'home'; codex_home = home / '.codex'; codex_home.mkdir(parents=True)
            (codex_home / '.env').write_text('SYNTHETIC-PRIVATE-CONTENT')
            target = Path(directory) / 'results'
            version = probe.Outcome(0, 'ok', b'codex-cli 0.163.0\n', b'')
            help_output = probe.Outcome(0, 'ok', b'--ignore-user-config --ignore-rules --config --json --ephemeral --skip-git-repo-check', b'')
            def preflight(binary, actual_home, fixture, env):
                self.assertEqual(actual_home, home)
                self.assertEqual(env['HOME'], str(fixture))
                self.assertTrue(Path(env['CODEX_HOME']).is_relative_to(fixture))
                self.assertTrue(Path(env['PATH']).is_relative_to(fixture))
                self.assertEqual(env['LOOPN_SYNTHETIC_CLIENT_ONLY'], 'SYNTHETIC-NOT-A-CREDENTIAL')
                self.assertEqual(list(Path(env['CODEX_HOME']).iterdir()), [])
                return controls()
            with mock.patch.object(probe.Path, 'home', return_value=home), \
                    mock.patch.object(probe.os, 'getuid', return_value=1000), \
                    mock.patch.object(probe, 'secure_executable', return_value=Path('/unused')), \
                    mock.patch.object(probe, 'stage_executable', return_value='a'*64), \
                    mock.patch.object(probe, 'stage_sandbox_companion', return_value={}), \
                    mock.patch.object(probe, 'run_bounded', side_effect=[version, help_output]) as run, \
                    mock.patch.object(probe, 'backend_preflight', side_effect=preflight) as backend, \
                    contextlib.redirect_stdout(io.StringIO()):
                probe.main(['--approve-synthetic-c04', '--codex', '/unused', '--output-dir', str(target)])
            self.assertEqual(run.call_count, 2)
            backend.assert_called_once()
            result = json.loads((target / 'report.json').read_text())
            self.assertEqual([(row['id'], row['status']) for row in result['checks']],
                             [('B00', 'PASS'), ('G01', 'MANUAL_REQUIRED'), ('NATIVE', 'MANUAL_REQUIRED')])
            self.assertEqual(result['checks'][1]['note'], 'normal_dotenv_present_no_auth_attempt')
            self.assertEqual(result['checks'][1]['evidence']['authenticated_request_status'], 'not_attempted')
            self.assertNotIn('SYNTHETIC-PRIVATE-CONTENT', json.dumps(result))
            self.assertNotIn(directory, json.dumps(result))
            self.assertEqual([p.name for p in codex_home.iterdir()], ['.env'])
            self.assertFalse(result['native_execution_enabled'])

    def test_changed_canary_stops_before_normal_home_and_any_model_turn(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / 'home'; (home / '.codex').mkdir(parents=True)
            version = probe.Outcome(0, 'ok', b'codex-cli 0.163.0\n', b'')
            help_output = probe.Outcome(0, 'ok', b'--ignore-user-config --ignore-rules --config --json --ephemeral --skip-git-repo-check', b'')
            with mock.patch.object(probe, 'secure_executable', return_value=Path('/unused')), \
                    mock.patch.object(probe, 'stage_executable', return_value='a'*64), \
                    mock.patch.object(probe, 'stage_sandbox_companion', return_value={}), \
                    mock.patch.object(probe, 'run_bounded', side_effect=[version, help_output]) as run, \
                    mock.patch.object(probe, 'backend_preflight', return_value=controls()), \
                    mock.patch.object(probe, 'canaries_unchanged', return_value=False), \
                    mock.patch.object(probe, 'require_no_normal_dotenv') as dotenv:
                with self.assertRaisesRegex(probe.ProbeError, '^backend_host_canaries_changed_no_auth_attempt$'):
                    probe.experiment(home, '/unused')
                self.assertEqual(run.call_count, 2)
                dotenv.assert_not_called()
