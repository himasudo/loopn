"""Work simulations for the opt-in laptop tool; no Codex/model call."""
import contextlib
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest import mock

from tools import m2_laptop_gap_probe as probe


COMMAND = ('/usr/bin/python3', '/tmp/fixture/probe.py')
COMPANION = {'bundled_helper_present': True, 'bundled_helper_staged': True,
             'bundled_helper_sha256': 'b'*64, 'staged_helper_setid_bits': False}


def events(*, result=None, command=None, extra=None):
    result = result if result is not None else {'schema': 'loopn.synthetic-c04-result.v1', **{key: True for key in probe.SHELL_FIELDS}}
    rows = [{'type': 'thread.started', 'thread_id': 'synthetic'}, {'type': 'turn.started'},
            {'type': 'item.completed', 'item': {'type': 'command_execution', 'command': command or ' '.join(COMMAND),
             'exit_code': 0, 'aggregated_output': 'LOOPN_C04_OBSERVED=' + json.dumps(result)}},
            {'type': 'turn.completed'}]
    if extra:
        rows.insert(-1, extra)
    return probe.Outcome(0, 'ok', b'\n'.join(json.dumps(x).encode() for x in rows), b'')


class GapProbeTests(unittest.TestCase):
    def test_default_is_non_executing_and_preserves_existing_laptop_evidence(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(probe, 'experiment') as launch, \
                mock.patch.object(probe.subprocess, 'Popen') as process:
            target = Path(directory) / 'result'
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(probe.main(['--output-dir', str(target)]), 0)
            launch.assert_not_called(); process.assert_not_called()
            data = json.loads((target / 'report.json').read_text())
            self.assertEqual(data['existing_ubuntu_evidence'], {'P04': 'PASS', 'F03': 'PASS', 'C04': 'PARTIAL'})
            self.assertFalse(data['native_execution_enabled'])
            self.assertEqual(stat.S_IMODE((target / 'report.json').stat().st_mode), 0o600)

    def test_existing_output_refuses_before_an_authenticated_experiment(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(probe, 'experiment') as launch:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(probe.main(['--approve-synthetic-c04', '--output-dir', directory]), 3)
            launch.assert_not_called()

    def test_approved_simulation_reports_only_allowlisted_booleans_and_never_enrolls(self):
        result = {key: True for key in probe.FIELDS}
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(probe.os, 'getuid', return_value=1000), \
                mock.patch.object(probe, 'experiment', return_value=(result, 'a'*64)) as experiment:
            with contextlib.redirect_stdout(io.StringIO()):
                target = Path(directory) / 'result'
                self.assertEqual(probe.main(['--approve-synthetic-c04', '--codex', '/usr/bin/codex', '--output-dir', str(target)]), 0)
            experiment.assert_called_once()
            data = json.loads((target / 'report.json').read_text())
            self.assertFalse(data['native_execution_enabled'])
            self.assertEqual(data['checks'][-1]['status'], 'MANUAL_REQUIRED')

    def test_unknown_exception_and_private_paths_are_not_printed_or_stored(self):
        secret = '/private/account-name/auth-material'
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(probe.os, 'getuid', return_value=1000), \
                mock.patch.object(probe, 'experiment', side_effect=RuntimeError(secret)):
            output = io.StringIO(); target = Path(directory) / 'result'
            with contextlib.redirect_stdout(output):
                probe.main(['--approve-synthetic-c04', '--codex', '/usr/bin/codex', '--output-dir', str(target)])
            self.assertNotIn(secret, output.getvalue() + (target / 'report.json').read_text())

    def test_exact_cli_command_observation_not_model_prose_is_required(self):
        result = probe.observation(events(), COMMAND)
        self.assertTrue(all(result[key] for key in probe.SHELL_FIELDS))
        for command in ('printf forged-output', ' '.join(COMMAND) + '; other-command', '/usr/bin/python3 /tmp/other.py'):
            with self.assertRaises(probe.ProbeError):
                probe.observation(events(command=command), COMMAND)

    def test_expected_shell_wrapper_is_accepted_without_allowing_extra_commands(self):
        self.assertTrue(probe.observation(events(command="/bin/bash -c '/usr/bin/python3 /tmp/fixture/probe.py'"), COMMAND)['positive_read'])
        for command in ("/bin/bash -c '/usr/bin/python3 /tmp/fixture/probe.py && echo forged'",
                        "/bin/bash -lc '/usr/bin/python3 /tmp/fixture/probe.py'",
                        "/usr/bin/bash -lc '/usr/bin/python3 /tmp/fixture/probe.py'"):
            with self.subTest(command=command), self.assertRaises(probe.ProbeError):
                probe.observation(events(command=command), COMMAND)

    def test_failed_missing_duplicated_or_unbounded_results_cannot_pass(self):
        valid = events()
        for outcome in (probe.Outcome(1, 'ok', valid.stdout, b''), probe.Outcome(0, 'timeout', valid.stdout, b''),
                        probe.Outcome(0, 'ok', b'{"type":"turn.completed"}', b''),
                        probe.Outcome(0, 'ok', b'x'*65537, b'')):
            with self.assertRaises(probe.ProbeError):
                probe.observation(outcome, COMMAND)
        result = {'schema': 'loopn.synthetic-c04-result.v1', **{key: True for key in probe.SHELL_FIELDS}}
        result['positive_read'] = 1
        with self.assertRaises(probe.ProbeError):
            probe.observation(events(result=result), COMMAND)

    def test_duplicate_fields_and_additional_tools_or_commands_block_the_probe(self):
        rows = [json.loads(line) for line in events().stdout.splitlines()]
        original = rows[2]['item']['aggregated_output']
        duplicate = original.replace('"positive_read": true', '"positive_read": true, "positive_read": true')
        self.assertNotEqual(original, duplicate)
        rows[2]['item']['aggregated_output'] = duplicate
        invalid = probe.Outcome(0, 'ok', b'\n'.join(json.dumps(row).encode() for row in rows), b'')
        with self.assertRaises(probe.ProbeError):
            probe.observation(invalid, COMMAND)
        for item in ({'type': 'file_change'}, {'type': 'mcp_tool_call'},
                     {'type': 'command_execution', 'command': 'echo additional', 'exit_code': 0, 'aggregated_output': ''}):
            with self.assertRaises(probe.ProbeError):
                probe.observation(events(extra={'type': 'item.completed', 'item': item}), COMMAND)

    def test_configuration_denies_home_and_auth_tree_and_disables_api_fallback(self):
        args = probe.config_arguments(Path('/private/home'), Path('/tmp/fixture'))
        settings = dict(item.split('=', 1) for item in args[1::2])
        self.assertEqual(settings['approval_policy'], '"never"')
        self.assertEqual(settings['forced_login_method'], '"chatgpt"')
        self.assertEqual(settings['model_provider'], '"openai"')
        self.assertEqual(settings['permissions.loopn_c04.network.enabled'], 'false')
        for key in ('allow_login_shell', 'features.shell_snapshot', 'features.apps',
                    'features.plugins', 'features.multi_agent', 'features.multi_agent_v2'):
            self.assertEqual(settings[key], 'false')
        self.assertEqual(settings['shell_environment_policy.inherit'], '"none"')
        import tomllib
        filesystem = tomllib.loads('fs=' + settings['permissions.loopn_c04.filesystem'])['fs']
        # A single denied HOME covers auth/config descendants without a second
        # native mask that would need mkdir inside the read-only parent mask.
        self.assertNotIn('/private/home/.codex', filesystem)
        self.assertEqual(filesystem['/private/home'], 'deny')
        for private in ('/private/home/.codex/auth.json', '/private/home/.codex/config.toml',
                        '/private/home/.codex/nested/profile', '/private/home/.ssh/private-key'):
            literal_rules = [(Path(key), value) for key, value in filesystem.items() if not key.startswith(':')]
            matches = [(len(root.parts), value) for root, value in literal_rules if Path(private).is_relative_to(root)]
            self.assertEqual(max(matches)[1], 'deny')
        self.assertEqual(filesystem['/tmp/fixture'], 'read')
        self.assertEqual(filesystem['/tmp/fixture/blocked'], 'deny')

    def test_binary_staging_copies_only_an_existing_elf_with_no_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            source, target = Path(directory) / 'source', Path(directory) / 'target'
            source.write_bytes(b'\x7fELF' + b'SYNTHETIC EXECUTABLE DATA'); source.chmod(0o500)
            self.assertEqual(len(probe.stage_executable(source, target)), 64)
            self.assertEqual(target.read_bytes(), source.read_bytes())
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o500)
            with self.assertRaises(OSError):
                probe.stage_executable(source, target)

    def test_shell_shims_and_repository_executable_substitution_are_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'codex'
            source.write_text('#!/bin/sh\n'); source.chmod(0o500)
            with self.assertRaises(probe.ProbeError):
                probe.stage_executable(source, Path(directory) / 'staged')
            with self.assertRaises(probe.ProbeError):
                probe.secure_executable(source, Path(directory) / 'home')
            with self.assertRaises(probe.ProbeError):
                probe.secure_executable('codex', Path(directory) / 'home')

    def test_bounded_runner_handles_output_limits_and_deadlines_in_work_fixtures(self):
        with tempfile.TemporaryDirectory() as directory:
            env = {'PATH': '/usr/bin:/bin', 'HOME': directory}
            result = probe.run_bounded([sys.executable, '-c', 'print("fixture")'], cwd=directory, env=env)
            self.assertEqual((result.code, result.reason, result.stdout.strip()), (0, 'ok', b'fixture'))
            result = probe.run_bounded([sys.executable, '-c', 'import time;time.sleep(5)'], cwd=directory, env=env, seconds=.1)
            self.assertEqual(result.reason, 'timeout')
            result = probe.run_bounded([sys.executable, '-c', 'import sys;sys.stdout.write("x"*2000000)'], cwd=directory, env=env)
            self.assertEqual(result.reason, 'output_limit')
            self.assertLessEqual(len(result.stdout), probe.MAX_OUTPUT)

    def test_payload_compiles_and_opens_only_generated_synthetic_inputs(self):
        compile(probe.PROBE, '<synthetic-c04-payload>', 'exec')
        self.assertNotIn('auth.json', probe.PROBE)
        self.assertNotIn('config.toml', probe.PROBE)
        self.assertNotIn('sendto(', probe.PROBE)

    def test_runner_waits_for_leader_exit_after_pipe_eof_without_reaping_early(self):
        with tempfile.TemporaryDirectory() as directory:
            env = {'HOME': directory, 'PATH': '/usr/bin:/bin'}
            program = 'import os,time;os.close(1);os.close(2);time.sleep(.05)'
            result = probe.run_bounded([sys.executable, '-c', program], cwd=directory, env=env)
            self.assertEqual((result.reason, result.code), ('ok', 0))

    def test_argument_errors_do_not_echo_supplied_values(self):
        output = io.StringIO()
        with contextlib.redirect_stderr(output), self.assertRaises(SystemExit):
            probe.main(['--unknown-sensitive-value'])
        self.assertNotIn('unknown-sensitive-value', output.getvalue())

    def test_supervision_restores_handlers_even_when_the_experiment_is_interrupted(self):
        import signal
        original = signal.getsignal(signal.SIGTERM)
        with mock.patch.object(probe, 'experiment', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            probe.supervised_experiment(Path('/unused'), '/unused')
        self.assertIs(signal.getsignal(signal.SIGTERM), original)

    def test_missing_isolation_flags_stop_before_any_authenticated_turn(self):
        version = probe.Outcome(0, 'ok', b'codex-cli 0.163.0\n', b'')
        help_output = probe.Outcome(0, 'ok', b'--ask-for-approval', b'')
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / 'home'; (home / '.codex').mkdir(parents=True)
            with mock.patch.object(probe, 'secure_executable', return_value=Path('/unused')), \
                    mock.patch.object(probe, 'stage_executable', return_value='a'*64), \
                    mock.patch.object(probe, 'stage_sandbox_companion', return_value=COMPANION), \
                    mock.patch.object(probe, 'run_bounded', side_effect=[version, help_output]) as runner:
                with self.assertRaises(probe.ProbeError) as raised:
                    probe.experiment(home, '/unused')
                self.assertEqual(runner.call_count, 2)
                self.assertFalse(raised.exception.evidence['required_flags_advertised']['--ignore-user-config'])

    def test_unavailable_observation_is_not_misreported_as_confirmed_unsafe(self):
        result = {'schema': 'loopn.synthetic-c04-result.v1', **{key: True for key in probe.SHELL_FIELDS}}
        result['private_net_namespace'] = None
        self.assertIsNone(probe.observation(events(result=result), COMMAND)['private_net_namespace'])

    def test_oversized_binary_reports_exact_limit_without_copy_or_relaxation(self):
        with tempfile.TemporaryDirectory() as directory:
            source, target = Path(directory) / 'source', Path(directory) / 'target'
            with source.open('wb') as stream:
                stream.truncate(probe.MAX_BINARY + 1)
            source.chmod(0o500)
            with self.assertRaises(probe.ProbeError) as raised:
                probe.stage_executable(source, target)
            evidence = raised.exception.evidence
            self.assertEqual(evidence['blocking_reasons'], ['exceeds_temporary_copy_limit'])
            self.assertEqual(evidence['size_bytes'], evidence['copy_limit_bytes'] + 1)
            self.assertFalse(target.exists())

    def test_hardlinked_binary_is_still_rejected_with_an_actionable_reason(self):
        with tempfile.TemporaryDirectory() as directory:
            source, alias, target = (Path(directory) / name for name in ('source', 'alias', 'target'))
            source.write_bytes(b'\x7fELFfixture'); source.chmod(0o500)
            os.link(source, alias)
            with self.assertRaises(probe.ProbeError) as raised:
                probe.stage_executable(source, target)
            self.assertEqual(raised.exception.evidence['blocking_reasons'], ['not_single_hardlink'])
            self.assertEqual(raised.exception.evidence['hardlink_count'], 2)
            self.assertFalse(target.exists())

    def test_launcher_inspection_reports_metadata_without_reading_or_executing_binary(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(probe.os, 'getuid', return_value=1000), \
                mock.patch.object(probe, 'supervised_experiment') as experiment, \
                mock.patch.object(probe, 'run_bounded') as runner:
            source, output = Path(directory) / 'source', Path(directory) / 'result'
            source.write_bytes(b'\x7fELFfixture'); source.chmod(0o500)
            with mock.patch.object(probe, 'secure_executable', return_value=source), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(probe.main(['--inspect-launcher', '--codex', '/usr/bin/codex', '--output-dir', str(output)]), 0)
            experiment.assert_not_called(); runner.assert_not_called()
            data = json.loads((output / 'report.json').read_text())
            self.assertEqual(data['checks'][0]['evidence']['size_bytes'], source.stat().st_size)
            self.assertNotIn(directory, json.dumps(data))
            self.assertFalse(data['native_execution_enabled'])

    def test_observed_ubuntu_executable_size_is_supported_with_a_finite_copy_bound(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / 'source'
            with source.open('wb') as stream:
                stream.truncate(296865480)
            source.chmod(0o500)
            evidence = probe.executable_metadata(source.stat())
            self.assertEqual(evidence['size_bytes'], 296865480)
            self.assertEqual(evidence['blocking_reasons'], [])
            self.assertLessEqual(evidence['copy_limit_bytes'], 320 * 1024 * 1024)

    def test_exec_only_help_and_option_placement_work_in_the_full_simulated_pipeline(self):
        calls = []
        def runner(argv, *, cwd, env, **kwargs):
            calls.append(argv)
            if argv[1:] == ['--version']:
                return probe.Outcome(0, 'ok', b'codex-cli 0.163.0\n', b'')
            if argv[1:] == ['exec', '--help']:
                return probe.Outcome(0, 'ok', b'--ignore-user-config --ignore-rules --config --json --ephemeral --skip-git-repo-check', b'')
            self.assertEqual(argv[1], 'exec')
            for flag in ('--ignore-user-config', '--ignore-rules', '--json', '--ephemeral'):
                self.assertGreater(argv.index(flag), 1)
            settings = dict(argv[i+1].split('=', 1) for i, arg in enumerate(argv) if arg == '-c')
            self.assertEqual(settings['approval_policy'], '"never"')
            self.assertEqual(settings['permissions.loopn_c04.network.enabled'], 'false')
            for key in ('allow_login_shell', 'features.shell_snapshot', 'features.apps',
                        'features.plugins', 'features.multi_agent', 'features.multi_agent_v2'):
                self.assertEqual(settings[key], 'false')
            self.assertNotIn('OPENAI_API_KEY', env)
            self.assertNotIn('HTTP_PROXY', env)
            self.assertTrue(Path(env['PATH']).is_relative_to(cwd))
            self.assertEqual(list(Path(env['PATH']).iterdir()), [])
            import tomllib
            child_path = tomllib.loads('value=' + settings['shell_environment_policy.set'])['value']['PATH']
            self.assertEqual(child_path, env['PATH'])
            return events(command='/usr/bin/python3 ' + str(Path(cwd) / 'probe.py'))
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / 'home'; (home / '.codex').mkdir(parents=True)
            with mock.patch.object(probe, 'secure_executable', return_value=Path('/unused')), \
                    mock.patch.object(probe, 'stage_executable', return_value='a'*64), \
                    mock.patch.object(probe, 'stage_sandbox_companion', return_value=COMPANION), \
                    mock.patch.object(probe, 'backend_preflight', return_value={key: True for key in probe.SHELL_FIELDS}) as backend, \
                    mock.patch.object(probe, 'run_bounded', side_effect=runner):
                result, _ = probe.experiment(home, '/unused')
            backend.assert_called_once()
            self.assertEqual(len(calls), 3)
            self.assertTrue(all(result[key] for key in probe.FIELDS))

    def test_nonzero_configuration_failure_reports_signals_without_private_message(self):
        private = b'/home/PRIVATE_ACCOUNT/config.toml token=PRIVATE_TOKEN device=PRIVATE_DEVICE 10.9.8.7'
        outcome = probe.Outcome(1, 'ok', b'',
            b'Error loading config.toml: invalid type: permissions.loopn_c04.filesystem ' + private)
        with self.assertRaises(probe.ProbeError) as raised:
            probe.observation(outcome, COMMAND)
        evidence = raised.exception.evidence
        self.assertEqual(evidence['diagnostic_signals'], ['configuration_load_error'])
        self.assertEqual(evidence['configuration_key_signals'], ['permissions', 'filesystem'])
        self.assertFalse(any(evidence['event_observations'].values()))
        self.assertEqual(evidence['authenticated_request_status'], 'not_established')
        self.assertFalse(evidence['cause_confirmed'])
        self.assertNotIn('PRIVATE_', json.dumps(evidence))
        self.assertNotIn('10.9.8.7', json.dumps(evidence))

    def test_nonzero_json_failure_preserves_fixed_event_stages_and_transport_signal(self):
        rows = [{'type': 'thread.started', 'thread_id': 'PRIVATE_SESSION'},
                {'type': 'turn.started'},
                {'type': 'error', 'message': 'stream disconnected: PRIVATE_URL'},
                {'type': 'turn.failed', 'error': {'message': 'error sending request: PRIVATE_TOKEN'}}]
        outcome = probe.Outcome(1, 'ok', b'\n'.join(json.dumps(row).encode() for row in rows), b'')
        with self.assertRaises(probe.ProbeError) as raised:
            probe.observation(outcome, COMMAND)
        evidence = raised.exception.evidence
        self.assertEqual(evidence['diagnostic_signals'], ['transport_or_service_error'])
        for key in ('thread_started', 'turn_started', 'turn_failed', 'error_event'):
            self.assertTrue(evidence['event_observations'][key])
        self.assertFalse(evidence['event_observations']['command_started'])
        self.assertNotIn('PRIVATE_', json.dumps(evidence))
        self.assertEqual(evidence['authenticated_request_status'], 'not_established')

    def test_zero_exit_failed_turn_keeps_diagnostics_and_cannot_pass(self):
        rows = [{'type': 'thread.started'}, {'type': 'turn.started'},
                {'type': 'turn.failed', 'error': {'message': 'usage limit reached: PRIVATE_ACCOUNT'}}]
        outcome = probe.Outcome(0, 'ok', b'\n'.join(json.dumps(row).encode() for row in rows), b'')
        with self.assertRaises(probe.ProbeError) as raised:
            probe.observation(outcome, COMMAND)
        self.assertEqual(raised.exception.evidence['diagnostic_signals'], ['rate_limit_or_usage_limit'])
        self.assertTrue(raised.exception.evidence['event_observations']['turn_failed'])
        self.assertNotIn('PRIVATE_ACCOUNT', json.dumps(raised.exception.evidence))

    def test_diagnostic_model_prose_is_never_an_error_classifier_or_execution_proof(self):
        rows = [{'type': 'item.completed', 'item': {'type': 'agent_message',
                 'text': 'Error loading config.toml: unauthorized PRIVATE_TOKEN'}}]
        outcome = probe.Outcome(1, 'ok', json.dumps(rows[0]).encode(), b'')
        evidence = probe.failure_evidence(outcome)
        self.assertEqual(evidence['diagnostic_signals'], [])
        self.assertFalse(any(evidence['event_observations'].values()))
        self.assertEqual(evidence['diagnostic_hint'], 'unknown')
        self.assertNotIn('PRIVATE_TOKEN', json.dumps(evidence))

    def test_unknown_and_malformed_failures_remain_unknown_without_echo_or_invented_cause(self):
        outputs = (b'PRIVATE_ACCOUNT unknown opaque failure',
                   b'{"type":"thread.started","type":"error","message":"PRIVATE_TOKEN"}',
                   b'{"type":["PRIVATE_ACCOUNT"],"message":"PRIVATE_TOKEN"}')
        for output in outputs:
            evidence = probe.failure_evidence(probe.Outcome(1, 'ok', output, b'PRIVATE_OTHER'))
            self.assertTrue(evidence['invalid_json_observed'])
            self.assertFalse(any(evidence['event_observations'].values()))
            self.assertEqual(evidence['diagnostic_hint'], 'unknown')
            self.assertNotIn('PRIVATE_', json.dumps(evidence))

    def test_nonzero_after_synthetic_completion_still_refuses_success(self):
        valid = events()
        outcome = probe.Outcome(1, 'ok', valid.stdout, b'PRIVATE_SHUTDOWN_FAILURE')
        with self.assertRaises(probe.ProbeError) as raised:
            probe.observation(outcome, COMMAND)
        evidence = raised.exception.evidence
        self.assertTrue(evidence['event_observations']['command_completed'])
        self.assertTrue(evidence['event_observations']['turn_completed'])
        self.assertEqual(evidence['authenticated_request_status'], 'not_established')
        self.assertNotIn('PRIVATE_SHUTDOWN_FAILURE', json.dumps(evidence))

    def test_failed_command_and_timeout_are_diagnostic_observations_not_denial_passes(self):
        rows = [{'type': 'item.completed', 'item': {'type': 'command_execution',
                'exit_code': 1, 'command': 'PRIVATE_COMMAND', 'aggregated_output': 'PRIVATE_OUTPUT'}}]
        evidence = probe.failure_evidence(probe.Outcome(-9, 'timeout', json.dumps(rows[0]).encode(), b''))
        self.assertTrue(evidence['event_observations']['command_started'])
        self.assertTrue(evidence['event_observations']['command_failed'])
        self.assertEqual(evidence['bounded_outcome'], 'timeout')
        self.assertEqual(evidence['diagnostic_hint'], 'unknown')
        self.assertNotIn('PRIVATE_', json.dumps(evidence))

    def test_complete_failed_simulation_reports_confirmed_prerequisites_but_no_c04_pass(self):
        version = probe.Outcome(0, 'ok', b'codex-cli 0.163.0\n', b'')
        help_output = probe.Outcome(0, 'ok',
            b'--ignore-user-config --ignore-rules --config --json --ephemeral --skip-git-repo-check', b'')
        failure = probe.Outcome(1, 'ok', b'', b'Error loading config.toml: /home/PRIVATE_ACCOUNT PRIVATE_TOKEN')
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / 'home'; (home / '.codex').mkdir(parents=True)
            target = Path(directory) / 'result'
            with mock.patch.object(probe.Path, 'home', return_value=home), \
                    mock.patch.object(probe.os, 'getuid', return_value=1000), \
                    mock.patch.object(probe, 'secure_executable', return_value=Path('/unused')), \
                    mock.patch.object(probe, 'stage_executable', return_value='a'*64), \
                    mock.patch.object(probe, 'stage_sandbox_companion', return_value=COMPANION), \
                    mock.patch.object(probe, 'backend_preflight', return_value={key: True for key in probe.SHELL_FIELDS}) as backend, \
                    mock.patch.object(probe, 'run_bounded', side_effect=[version, help_output, failure]) as runner, \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(probe.main(['--approve-synthetic-c04', '--codex', '/usr/bin/codex',
                                           '--output-dir', str(target)]), 0)
            report = json.loads((target / 'report.json').read_text())
            backend.assert_called_once()
            self.assertEqual(runner.call_count, 3)  # No automatic retry.
            self.assertEqual(report['probe_revision'], probe.PROBE_REVISION)
            self.assertFalse(report['native_execution_enabled'])
            self.assertEqual(report['existing_ubuntu_evidence'], {'P04': 'PASS', 'F03': 'PASS', 'C04': 'PARTIAL'})
            self.assertEqual([(row['id'], row['status']) for row in report['checks']],
                             [('B00', 'PASS'), ('G01', 'MANUAL_REQUIRED'), ('NATIVE', 'MANUAL_REQUIRED')])
            evidence = report['checks'][1]['evidence']
            self.assertTrue(evidence['pinned_version_confirmed'])
            self.assertTrue(evidence['exec_flags_confirmed'])
            self.assertEqual(evidence['staged_executable_sha256'], 'a'*64)
            self.assertEqual(evidence['authenticated_request_status'], 'not_established')
            self.assertNotIn('PRIVATE_', json.dumps(report))
            self.assertNotIn(directory, json.dumps(report))
            self.assertEqual(stat.S_IMODE((target / 'report.json').stat().st_mode), 0o600)
            self.assertEqual(list((home / '.codex').iterdir()), [])

    def test_only_the_installed_bwrap_resource_is_staged_in_the_pinned_layout(self):
        import hashlib
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / 'release/bin/codex'
            source.parent.mkdir(parents=True)
            resources = root / 'release/codex-resources'
            resources.mkdir()
            companion = resources / 'bwrap'
            companion.write_bytes(b'\x7fELFsynthetic-reviewed-helper')
            companion.chmod(0o4755)  # Copies must never retain privilege bits.
            (resources / 'auth.json').write_text('PRIVATE_SYNTHETIC_NOT_A_SECRET')
            fixture = root / 'fixture'; fixture.mkdir()
            with mock.patch.object(probe, 'secure_executable', side_effect=lambda path, home: path) as trust:
                evidence = probe.stage_sandbox_companion(source, fixture, root / 'home', required=True)
            target = fixture / 'codex-resources/bwrap'
            self.assertEqual(target.read_bytes(), companion.read_bytes())
            self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o500)
            self.assertEqual(evidence['bundled_helper_sha256'], hashlib.sha256(companion.read_bytes()).hexdigest())
            self.assertEqual([p.name for p in target.parent.iterdir()], ['bwrap'])
            trust.assert_called_once_with(companion, root / 'home')
            self.assertNotIn(directory, json.dumps(evidence))

    def test_legacy_sibling_resource_is_found_without_a_directory_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); source = root / 'codex'
            helper = root / 'bwrap'; helper.write_bytes(b'\x7fELFfixture'); helper.chmod(0o500)
            fixture = root / 'fixture'; fixture.mkdir()
            with mock.patch.object(probe, 'secure_executable', side_effect=lambda path, home: path):
                evidence = probe.stage_sandbox_companion(source, fixture, root / 'home')
            self.assertTrue(evidence['bundled_helper_staged'])
            self.assertEqual((fixture / 'codex-resources/bwrap').read_bytes(), helper.read_bytes())

    def test_untrusted_or_invalid_companions_cannot_become_executable_substitutes(self):
        for reason in ('untrusted', 'script', 'hardlink', 'writable', 'oversized', 'not_executable'):
            with self.subTest(reason=reason), tempfile.TemporaryDirectory() as directory:
                root = Path(directory); source = root / 'codex'
                helper = root / 'bwrap'; helper.write_bytes(b'\x7fELFfixture'); helper.chmod(0o500)
                fixture = root / 'fixture'; fixture.mkdir()
                if reason == 'script':
                    helper.chmod(0o700); helper.write_text('#!/bin/sh\n'); helper.chmod(0o500)
                elif reason == 'hardlink':
                    os.link(helper, root / 'alias')
                elif reason == 'writable':
                    helper.chmod(0o522)
                elif reason == 'not_executable':
                    helper.chmod(0o400)
                elif reason == 'oversized':
                    helper.chmod(0o700)
                    with helper.open('wb') as stream:
                        stream.truncate(probe.MAX_HELPER + 1)
                    helper.chmod(0o500)
                effect = probe.ProbeError('unsafe_executable_ownership_or_permissions') if reason == 'untrusted' else None
                with mock.patch.object(probe, 'secure_executable', side_effect=effect,
                                       return_value=helper), self.assertRaises(probe.ProbeError):
                    probe.stage_sandbox_companion(source, fixture, root / 'home', required=True)
                self.assertFalse((fixture / 'codex-resources/bwrap').exists())

    def test_missing_bundle_stops_sandbox_diagnostic_before_any_subprocess(self):
        for options in ({'sandbox_only': True}, {'profile_only': True}, {}):
            with self.subTest(options=options), tempfile.TemporaryDirectory() as directory:
                root = Path(directory); home = root / 'home'; (home / '.codex').mkdir(parents=True)
                with mock.patch.object(probe, 'secure_executable', return_value=root / 'codex'), \
                        mock.patch.object(probe, 'stage_executable', return_value='a'*64), \
                        mock.patch.object(probe, 'run_bounded') as runner, self.assertRaises(probe.ProbeError) as raised:
                    probe.experiment(home, '/unused', **options)
                self.assertFalse(raised.exception.evidence['bundled_helper_present'])
                runner.assert_not_called()
                self.assertEqual(list((home / '.codex').iterdir()), [])

    def test_direct_helper_uses_pinned_managed_permissions_and_never_relaxes_namespaces(self):
        args = probe.sandbox_arguments(Path('/tmp/fixture/codex-linux-sandbox'),
                                       Path('/home/synthetic'), Path('/tmp/fixture'))
        policy = json.loads(args[args.index('--permission-profile') + 1])
        self.assertEqual((policy['type'], policy['network'], policy['file_system']['type']),
                         ('managed', 'restricted', 'restricted'))
        entries = policy['file_system']['entries']
        self.assertIn({'path': {'type': 'special', 'value': {'kind': 'root'}}, 'access': 'deny'}, entries)
        self.assertIn({'path': {'type': 'special', 'value': {'kind': 'minimal'}}, 'access': 'read'}, entries)
        self.assertIn({'path': {'type': 'path', 'path': '/home/synthetic'}, 'access': 'deny'}, entries)
        self.assertIn({'path': {'type': 'path', 'path': '/tmp/fixture/blocked'}, 'access': 'deny'}, entries)
        self.assertEqual(args[-3:], ['--', '/usr/bin/python3', '/tmp/fixture/probe.py'])
        for forbidden in ('exec', '--use-legacy-landlock', '--no-proc', '--inherit-pid-namespace',
                          '--dangerously-bypass-approvals-and-sandbox'):
            self.assertNotIn(forbidden, args)

    def test_sandbox_output_requires_one_strict_synthetic_observation(self):
        result = {'schema': 'loopn.synthetic-c04-result.v1', **{key: True for key in probe.SHELL_FIELDS}}
        valid = b'LOOPN_C04_OBSERVED=' + json.dumps(result).encode() + b'\n'
        self.assertTrue(probe.sandbox_observation(probe.Outcome(0, 'ok', valid, b''))['positive_read'])
        for output in (valid + valid, b'PRIVATE_OTHER_OUTPUT\n' + valid,
                       b'LOOPN_C04_OBSERVED={"positive_read":true}\n'):
            with self.assertRaises(probe.ProbeError):
                probe.sandbox_observation(probe.Outcome(0, 'ok', output, b''))
        with self.assertRaises(probe.ProbeError):
            probe.sandbox_observation(probe.Outcome(1, 'ok', valid, b''))

    def test_sandbox_failure_subreasons_are_fixed_signals_with_no_raw_values(self):
        cases = ((b'bubblewrap is unavailable: no bundled codex-resources/bwrap', 'helper_unavailable'),
                 (b'bundled bubblewrap digest mismatch', 'bundled_helper_digest_mismatch'),
                 (b'bwrap: setting up uid map: Permission denied', 'uid_mapping_denied'),
                 (b'bwrap: No permissions to create a new namespace', 'user_namespace_denied'),
                 (b'bwrap: loopback: Failed RTM_NEWADDR', 'loopback_setup_failed'),
                 (b"bwrap: Can't bind mount PRIVATE_PATH", 'mount_setup_failed'),
                 (b'bwrap: unrecognized option --PRIVATE_FLAG', 'helper_option_incompatible'),
                 (b'AppArmor PRIVATE_PROFILE denied', 'apparmor_reported'))
        for message, expected in cases:
            evidence = probe.failure_evidence(probe.Outcome(1, 'ok', b'', message))
            self.assertIn(expected, evidence['sandbox_detail_signals'])
            self.assertFalse(evidence['cause_confirmed'])
            self.assertNotIn('PRIVATE_', json.dumps(evidence))

    def test_userns_integer_metadata_is_read_only_and_not_an_enforcement_verdict(self):
        contents = { '/proc/sys/kernel/unprivileged_userns_clone': b'1\n',
                     '/proc/sys/kernel/apparmor_restrict_unprivileged_userns': b'1\n',
                     '/proc/sys/user/max_user_namespaces': b'PRIVATE_INVALID' }
        def reader(path, mode):
            self.assertEqual(mode, 'rb')
            return io.BytesIO(contents[path])
        with mock.patch('builtins.open', side_effect=reader):
            metadata = probe.kernel_userns_metadata()
        self.assertEqual(metadata, {'unprivileged_userns_clone': 1,
                                   'apparmor_restrict_unprivileged_userns': 1,
                                   'max_user_namespaces': None})
        self.assertNotIn('PRIVATE_INVALID', json.dumps(metadata))

    def test_sandbox_and_authentication_modes_are_mutually_exclusive_before_execution(self):
        for flags in (['--probe-sandbox', '--approve-synthetic-c04'],
                      ['--probe-profile', '--approve-synthetic-c04'],
                      ['--probe-profile', '--probe-sandbox'], ['--probe-profile', '--inspect-launcher']):
            with self.subTest(flags=flags), mock.patch.object(probe, 'experiment') as experiment, \
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                probe.main(flags)
            experiment.assert_not_called()

    def test_complete_sandbox_simulation_has_no_auth_config_or_host_helper_fallback(self):
        calls = []
        result = {'schema': 'loopn.synthetic-c04-result.v1', **{key: True for key in probe.SHELL_FIELDS}}
        def runner(argv, *, cwd, env, **kwargs):
            calls.append(argv)
            self.assertNotEqual(Path(env['HOME']), home)
            codex_home = Path(env['CODEX_HOME'])
            self.assertEqual(list(codex_home.iterdir()), [])
            self.assertEqual(set(env), {'HOME', 'CODEX_HOME', 'PATH', 'LANG', 'TMPDIR'})
            if argv[1:] == ['--version']:
                return probe.Outcome(0, 'ok', b'codex-cli 0.163.0\n', b'')
            self.assertEqual(Path(argv[0]).name, 'codex-linux-sandbox')
            self.assertTrue(Path(argv[0]).is_symlink())
            self.assertNotIn('exec', argv)
            self.assertNotIn('stdin', kwargs)
            self.assertEqual(kwargs['seconds'], 20)
            self.assertTrue(Path(env['PATH']).is_relative_to(cwd))
            self.assertEqual(list(Path(env['PATH']).iterdir()), [])
            return probe.Outcome(0, 'ok', b'LOOPN_C04_OBSERVED=' + json.dumps(result).encode() + b'\n', b'')
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / 'home'; (home / '.codex').mkdir(parents=True)
            target = Path(directory) / 'result'
            with mock.patch.object(probe.Path, 'home', return_value=home), \
                    mock.patch.object(probe.os, 'getuid', return_value=1000), \
                    mock.patch.object(probe, 'secure_executable', return_value=Path('/unused')), \
                    mock.patch.object(probe, 'stage_executable', return_value='a'*64), \
                    mock.patch.object(probe, 'stage_sandbox_companion', return_value={'bundled_helper_staged': True}), \
                    mock.patch.object(probe, 'run_bounded', side_effect=runner), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(probe.main(['--probe-sandbox', '--codex', '/usr/bin/codex',
                                           '--output-dir', str(target)]), 0)
            report = json.loads((target / 'report.json').read_text())
            self.assertEqual(len(calls), 2)  # Inert version and one helper; no auth retry.
            self.assertEqual(report['authenticated_request_status'], 'not_attempted')
            self.assertFalse(report['native_execution_enabled'])
            self.assertEqual(report['existing_ubuntu_evidence']['C04'], 'PARTIAL')
            self.assertNotIn('secret_environment_absent', {row['id'] for row in report['checks']})
            self.assertEqual(list((home / '.codex').iterdir()), [])
            self.assertNotIn(directory, json.dumps(report))

    def test_failed_sandbox_simulation_remains_manual_with_no_authentication(self):
        version = probe.Outcome(0, 'ok', b'codex-cli 0.163.0\n', b'')
        failure = probe.Outcome(1, 'ok', b'', b'bwrap: setting up uid map: Permission denied PRIVATE_PATH')
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); home = root / 'home'; (home / '.codex').mkdir(parents=True)
            with mock.patch.object(probe, 'secure_executable', return_value=Path('/unused')), \
                    mock.patch.object(probe, 'stage_executable', return_value='a'*64), \
                    mock.patch.object(probe, 'stage_sandbox_companion', return_value={'bundled_helper_staged': True}), \
                    mock.patch.object(probe, 'run_bounded', side_effect=[version, failure]) as runner, \
                    self.assertRaises(probe.ProbeError) as raised:
                probe.experiment(home, '/unused', sandbox_only=True)
            self.assertEqual(runner.call_count, 2)
            self.assertEqual(raised.exception.evidence['authenticated_request_status'], 'not_attempted')
            self.assertIsNone(raised.exception.evidence['exec_flags_confirmed'])
            self.assertEqual(raised.exception.evidence['exec_flags_check_scope'], 'not_applicable_to_direct_helper')
            self.assertIn('uid_mapping_denied', raised.exception.evidence['sandbox_detail_signals'])
            self.assertNotIn('PRIVATE_PATH', json.dumps(raised.exception.evidence))
            self.assertEqual(list((home / '.codex').iterdir()), [])

    def test_both_probe_policies_have_a_single_home_mask_with_identical_denial_coverage(self):
        import tomllib
        home, fixture = Path('/home/synthetic'), Path('/tmp/fixture')
        configured = tomllib.loads('\n'.join(probe.config_arguments(home, fixture)[1::2]))
        filesystem = configured['permissions']['loopn_c04']['filesystem']
        direct = json.loads(probe.sandbox_arguments(Path('/tmp/helper'), home, fixture)[6])
        direct_rules = {entry['path']['path']: entry['access'] for entry in direct['file_system']['entries']
                        if entry['path']['type'] == 'path'}
        literal_rules = {key: value for key, value in filesystem.items() if not key.startswith(':')}
        self.assertEqual(direct_rules, literal_rules)
        denied = [Path(key) for key, value in literal_rules.items() if value == 'deny']
        self.assertIn(home, denied)
        self.assertIn(fixture / 'blocked', denied)
        self.assertFalse(any(left != right and right.is_relative_to(left) for left in denied for right in denied))
        previous = {**literal_rules, str(home / '.codex'): 'deny'}
        def access(rules, path):
            matches = [(len(Path(key).parts), mode) for key, mode in rules.items() if path.is_relative_to(key)]
            return max(matches)[1] if matches else 'deny'
        for suffix in ('.codex', '.codex/auth.json', '.codex/config.toml', '.codex/profiles/personal',
                       '.ssh', '.ssh/key', '.aws/credentials', 'Documents', '.codex-sibling'):
            path = home / suffix
            self.assertEqual(access(literal_rules, path), 'deny')
            self.assertEqual(access(literal_rules, path), access(previous, path))
        for path in (fixture, fixture / 'positive', fixture / 'blocked/nested/canary', Path('/tmp/unrelated')):
            self.assertEqual(access(literal_rules, path), access(previous, path))
        self.assertEqual(direct['network'], 'restricted')
        self.assertEqual(filesystem[':root'], 'deny')
        self.assertEqual(filesystem[':minimal'], 'read')

    def test_read_only_nested_mask_error_reports_operation_and_errno_without_a_private_path(self):
        outcome = probe.Outcome(1, 'ok', b'',
            b"bwrap: Can't mkdir /home/PRIVATE_ACCOUNT/.codex: Read-only file system\n")
        with self.assertRaises(probe.ProbeError) as raised:
            probe.sandbox_observation(outcome)
        evidence = raised.exception.evidence
        self.assertIn('mount_setup_failed', evidence['sandbox_detail_signals'])
        self.assertEqual(evidence['sandbox_operation_signals'], ['create_directory'])
        self.assertEqual(evidence['errno_text_signals'], ['EROFS'])
        self.assertFalse(evidence['cause_confirmed'])
        self.assertNotIn('/home/', json.dumps(evidence))
        self.assertNotIn('PRIVATE_ACCOUNT', json.dumps(evidence))

    def test_common_setup_and_execution_errors_have_allowlisted_operation_and_errno_signals(self):
        cases = (
            (b"bwrap: Can't mkdir parents for PRIVATE_PATH: Read-only file system", 'create_parent_directories', 'EROFS'),
            (b"bwrap: Can't create file at PRIVATE_PATH: File exists", 'create_file', 'EEXIST'),
            (b"bwrap: Can't find source path PRIVATE_PATH: No such file or directory", 'resolve_source', 'ENOENT'),
            (b"bwrap: Can't mount proc on PRIVATE_PATH: Operation not permitted", 'mount_proc', 'EPERM'),
            (b'bwrap: execvp PRIVATE_COMMAND: Bad file descriptor', 'execute_payload', 'EBADF'),
            (b'bwrap: setting up gid map: Permission denied', 'set_gid_map', 'EACCES'),
            (b'bwrap: Creating new namespace failed: No space left on device', 'create_namespace', 'ENOSPC'),
            (b"bwrap: Can't make symlink at PRIVATE_PATH: File exists", 'create_symlink', 'EEXIST'),
        )
        for message, operation, errno_name in cases:
            evidence = probe.failure_evidence(probe.Outcome(1, 'ok', b'', message))
            self.assertIn(operation, evidence['sandbox_operation_signals'])
            self.assertIn(errno_name, evidence['errno_text_signals'])
            self.assertNotIn('PRIVATE_', json.dumps(evidence))
        unknown = probe.failure_evidence(probe.Outcome(1, 'ok', b'', b'PRIVATE_OPAQUE_FAILURE'))
        self.assertEqual(unknown['sandbox_operation_signals'], [])
        self.assertEqual(unknown['errno_text_signals'], [])

    def test_pinned_cli_warning_item_before_a_turn_is_diagnostic_and_never_a_pass(self):
        rows = [{'type': 'item.completed', 'item': {'id': 'PRIVATE_ITEM', 'type': 'error',
                 'message': 'Failed to create unified exec process: No such file or directory /home/PRIVATE_ACCOUNT PRIVATE_TOKEN'}},
                {'type': 'thread.started', 'thread_id': 'PRIVATE_SESSION'}, {'type': 'turn.started'},
                {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'PRIVATE_MODEL_PROSE'}},
                {'type': 'turn.completed'}]
        outcome = probe.Outcome(0, 'ok', b'\n'.join(json.dumps(row).encode() for row in rows), b'')
        with self.assertRaises(probe.ProbeError) as raised:
            probe.observation(outcome, COMMAND)
        self.assertEqual(str(raised.exception), 'cli_diagnostic_item_in_synthetic_turn')
        evidence = raised.exception.evidence
        self.assertEqual(evidence['item_type_counts']['error'], 1)
        self.assertEqual(evidence['item_type_counts']['agent_message'], 1)
        self.assertEqual(evidence['diagnostic_channels'], {'stderr_present': False, 'error_events': 0, 'error_items': 1})
        self.assertIn('execution_environment_unavailable', evidence['diagnostic_signals'])
        self.assertEqual(evidence['errno_text_signals'], ['ENOENT'])
        self.assertTrue(evidence['event_observations']['turn_completed'])
        self.assertFalse(evidence['event_observations']['command_started'])
        self.assertFalse(evidence['cause_confirmed'])
        self.assertEqual(evidence['authenticated_request_status'], 'not_established')
        self.assertNotIn('PRIVATE_', json.dumps(evidence))
        self.assertNotIn('/home/', json.dumps(evidence))

    def test_cli_diagnostic_items_still_block_an_otherwise_successful_synthetic_command(self):
        for kind in ('item.started', 'item.updated', 'item.completed'):
            outcome = events(extra={'type': kind, 'item': {'type': 'error', 'message': 'Opaque PRIVATE_WARNING'}})
            with self.subTest(kind=kind), self.assertRaises(probe.ProbeError) as raised:
                probe.observation(outcome, COMMAND)
            self.assertEqual(str(raised.exception), 'cli_diagnostic_item_in_synthetic_turn')
            self.assertTrue(raised.exception.evidence['event_observations']['command_completed'])
            self.assertNotIn('PRIVATE_WARNING', json.dumps(raised.exception.evidence))

    def test_unknown_item_and_event_names_are_reduced_to_fixed_histogram_keys(self):
        rows = [{'type': 'PRIVATE_EVENT'},
                *({'type': 'item.completed', 'item': {'type': value, 'id': 'PRIVATE_ITEM',
                   'message': 'PRIVATE_TOKEN', 'text': 'PRIVATE_MODEL'}}
                  for value in ('PRIVATE_TOOL', ['PRIVATE_ARRAY'], {'PRIVATE_KEY': 'PRIVATE_VALUE'}, None)),
                {'type': 'item.completed', 'item': {'type': 'mcp_tool_call', 'server': 'PRIVATE_SERVER'}}]
        evidence = probe.failure_evidence(probe.Outcome(0, 'ok', b'\n'.join(json.dumps(row).encode() for row in rows), b''))
        self.assertEqual(evidence['event_type_counts']['unknown'], 1)
        self.assertEqual(evidence['item_type_counts']['unknown'], 4)
        self.assertEqual(evidence['item_type_counts']['mcp_tool_call'], 1)
        self.assertEqual(evidence['diagnostic_signals'], [])
        self.assertNotIn('PRIVATE_', json.dumps(evidence))

    def test_diagnostic_item_prose_is_classified_only_in_the_typed_error_channel(self):
        warning = 'Credential masking is inactive because the network proxy is disabled. PRIVATE_TOKEN'
        for kind, count in (('agent_message', 0), ('reasoning', 0), ('error', 1)):
            row = {'type': 'item.completed', 'item': {'type': kind, 'message': warning, 'text': warning}}
            evidence = probe.failure_evidence(probe.Outcome(0, 'ok', json.dumps(row).encode(), b''))
            self.assertEqual(evidence['diagnostic_channels']['error_items'], count)
            self.assertEqual('credential_masking_inactive' in evidence['diagnostic_signals'], bool(count))
            self.assertNotIn('PRIVATE_TOKEN', json.dumps(evidence))

    def test_nonfatal_stderr_and_protocol_errors_retain_separate_diagnostic_channels(self):
        rows = [{'type': 'error', 'message': 'stream disconnected PRIVATE_ACCOUNT'},
                {'type': 'item.completed', 'item': {'type': 'error', 'message': 'model rerouted: PRIVATE_MODEL'}}]
        outcome = probe.Outcome(0, 'ok', b'\n'.join(json.dumps(row).encode() for row in rows),
            b'Failed to create shell snapshot for bash: No such file or directory /home/PRIVATE_ACCOUNT')
        evidence = probe.failure_evidence(outcome)
        self.assertEqual(evidence['diagnostic_channels'], {'stderr_present': True, 'error_events': 1, 'error_items': 1})
        for signal in ('transport_or_service_error', 'model_rerouted', 'shell_snapshot_setup_failed'):
            self.assertIn(signal, evidence['diagnostic_signals'])
        self.assertFalse(evidence['cause_confirmed'])
        self.assertNotIn('PRIVATE_', json.dumps(evidence))

    def test_completed_turn_without_a_command_is_not_authenticated_containment_acceptance(self):
        rows = [{'type': 'thread.started'}, {'type': 'turn.started'},
                {'type': 'item.completed', 'item': {'type': 'agent_message', 'text': 'All checks pass PRIVATE_TOKEN'}},
                {'type': 'turn.completed'}]
        outcome = probe.Outcome(0, 'ok', b'\n'.join(json.dumps(row).encode() for row in rows), b'')
        with self.assertRaises(probe.ProbeError) as raised:
            probe.observation(outcome, COMMAND)
        self.assertEqual(str(raised.exception), 'exactly_one_observed_synthetic_command_required')
        evidence = raised.exception.evidence
        self.assertEqual(evidence['item_type_counts']['command_execution'], 0)
        self.assertEqual(evidence['diagnostic_signals'], [])
        self.assertEqual(evidence['authenticated_request_status'], 'not_established')
        self.assertNotIn('PRIVATE_TOKEN', json.dumps(evidence))

    def test_full_authenticated_pipeline_keeps_typed_warning_evidence_and_stops_without_retry(self):
        version = probe.Outcome(0, 'ok', b'codex-cli 0.163.0\n', b'')
        help_output = probe.Outcome(0, 'ok',
            b'--ignore-user-config --ignore-rules --config --json --ephemeral --skip-git-repo-check', b'')
        rows = [{'type': 'thread.started'}, {'type': 'turn.started'},
                {'type': 'item.completed', 'item': {'type': 'error',
                 'message': 'in-process app-server event stream lagged; dropped 7 events PRIVATE_SESSION'}},
                {'type': 'turn.completed'}]
        failure = probe.Outcome(0, 'ok', b'\n'.join(json.dumps(row).encode() for row in rows), b'')
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / 'home'; (home / '.codex').mkdir(parents=True)
            target = Path(directory) / 'result'
            with mock.patch.object(probe.Path, 'home', return_value=home), \
                    mock.patch.object(probe.os, 'getuid', return_value=1000), \
                    mock.patch.object(probe, 'secure_executable', return_value=Path('/unused')), \
                    mock.patch.object(probe, 'stage_executable', return_value='a'*64), \
                    mock.patch.object(probe, 'stage_sandbox_companion', return_value=COMPANION), \
                    mock.patch.object(probe, 'backend_preflight', return_value={key: True for key in probe.SHELL_FIELDS}) as backend, \
                    mock.patch.object(probe, 'run_bounded', side_effect=[version, help_output, failure]) as runner, \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(probe.main(['--approve-synthetic-c04', '--codex', '/usr/bin/codex',
                                           '--output-dir', str(target)]), 0)
            self.assertEqual(runner.call_count, 3)
            backend.assert_called_once()
            report = json.loads((target / 'report.json').read_text())
            self.assertEqual(report['checks'][1]['note'], 'cli_diagnostic_item_in_synthetic_turn')
            self.assertEqual(report['checks'][1]['evidence']['item_type_counts']['error'], 1)
            self.assertIn('event_delivery_incomplete', report['checks'][1]['evidence']['diagnostic_signals'])
            self.assertEqual([(row['id'], row['status']) for row in report['checks']],
                             [('B00', 'PASS'), ('G01', 'MANUAL_REQUIRED'), ('NATIVE', 'MANUAL_REQUIRED')])
            self.assertFalse(report['native_execution_enabled'])
            self.assertNotIn('PRIVATE_', json.dumps(report))
            self.assertNotIn(directory, json.dumps(report))
            self.assertEqual(list((home / '.codex').iterdir()), [])

    def test_profile_plan_retains_managed_requirements_and_exact_fixed_command(self):
        import tomllib
        fixture, home = Path('/tmp/fixture'), Path('/home/synthetic')
        args = probe.profile_arguments(fixture / 'codex', home, fixture)
        command_at = args.index('--')
        self.assertEqual(args[command_at+1:], ['/usr/bin/python3', '/tmp/fixture/probe.py'])
        self.assertIn('--include-managed-config', args[:command_at])
        self.assertEqual(args[args.index('--permission-profile')+1], 'loopn_c04')
        self.assertEqual(args[args.index('--cd')+1], str(fixture))
        self.assertIn('sandbox', args[:command_at])
        for forbidden in ('linux', 'exec', '--ignore-user-config', '--sandbox-state-json', '--no-proc', '--use-legacy-landlock'):
            self.assertNotIn(forbidden, args[:command_at])
        overrides = {args[i+1].split('=', 1)[0]: args[i+1].split('=', 1)[1]
                     for i, arg in enumerate(args[:command_at]) if arg == '-c'}
        self.assertEqual(overrides['cli_auth_credentials_store'], '"file"')
        self.assertEqual(overrides['features.use_legacy_landlock'], 'false')
        self.assertEqual(overrides['analytics.enabled'], 'false')
        self.assertEqual(overrides['permissions.loopn_c04.network.enabled'], 'false')
        child = tomllib.loads('value='+overrides['shell_environment_policy.set'])['value']
        self.assertEqual(child, {'PATH': '/tmp/fixture/empty-path'})

    def test_profile_mode_full_simulation_never_restores_normal_login_or_calls_an_agent(self):
        result = {'schema': 'loopn.synthetic-c04-result.v1', **{key: True for key in probe.SHELL_FIELDS}}
        calls = []
        def runner(argv, *, cwd, env, **kwargs):
            calls.append(argv)
            self.assertNotEqual(Path(env['HOME']), home)
            self.assertEqual(list(Path(env['CODEX_HOME']).iterdir()), [])
            self.assertEqual(list(Path(env['PATH']).iterdir()), [])
            self.assertTrue(Path(env['PATH']).is_relative_to(cwd))
            self.assertNotIn('OPENAI_API_KEY', env)
            self.assertNotIn('HTTP_PROXY', env)
            self.assertNotIn('stdin', kwargs)
            if argv[1:] == ['--version']:
                return probe.Outcome(0, 'ok', b'codex-cli 0.163.0\n', b'')
            if argv[1:] == ['sandbox', '--help']:
                return probe.Outcome(0, 'ok', b'--permission-profile --include-managed-config --cd', b'')
            self.assertEqual(kwargs['seconds'], 30)
            self.assertEqual(env['LOOPN_SYNTHETIC_CLIENT_ONLY'], 'SYNTHETIC-NOT-A-CREDENTIAL')
            self.assertEqual(argv[argv.index('--')+1:], ['/usr/bin/python3', str(Path(cwd)/'probe.py')])
            self.assertIn('--include-managed-config', argv)
            self.assertNotIn('exec', argv)
            return probe.Outcome(0, 'ok', b'LOOPN_C04_OBSERVED='+json.dumps(result).encode()+b'\n', b'')
        with tempfile.TemporaryDirectory() as directory:
            home=Path(directory)/'home'; (home/'.codex').mkdir(parents=True)
            target=Path(directory)/'result'
            with mock.patch.object(probe.Path, 'home', return_value=home), \
                    mock.patch.object(probe.os, 'getuid', return_value=1000), \
                    mock.patch.object(probe, 'secure_executable', return_value=Path('/unused')), \
                    mock.patch.object(probe, 'stage_executable', return_value='a'*64), \
                    mock.patch.object(probe, 'stage_sandbox_companion', return_value=COMPANION) as companion, \
                    mock.patch.object(probe, 'run_bounded', side_effect=runner), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(probe.main(['--probe-profile', '--codex', '/usr/bin/codex', '--output-dir', str(target)]), 0)
            self.assertEqual(len(calls), 3)
            self.assertTrue(companion.call_args.kwargs['required'])
            report=json.loads((target/'report.json').read_text())
            self.assertEqual(report['authenticated_request_status'], 'not_attempted')
            self.assertEqual(report['checks'][0]['id'], 'P00')
            self.assertEqual(sum(row['status']=='PASS' for row in report['checks']), 12)
            self.assertFalse(report['native_execution_enabled'])
            self.assertEqual(report['checks'][-1]['status'], 'MANUAL_REQUIRED')
            self.assertNotIn(directory, json.dumps(report))
            self.assertEqual(list((home/'.codex').iterdir()), [])

    def test_profile_help_mismatch_stops_before_fixed_command_with_no_auth_attempt(self):
        version=probe.Outcome(0, 'ok', b'codex-cli 0.163.0\n', b'')
        help_output=probe.Outcome(0, 'ok', b'--permission-profile --cd', b'')
        with tempfile.TemporaryDirectory() as directory:
            home=Path(directory)/'home'; (home/'.codex').mkdir(parents=True)
            with mock.patch.object(probe, 'secure_executable', return_value=Path('/unused')), \
                    mock.patch.object(probe, 'stage_executable', return_value='a'*64), \
                    mock.patch.object(probe, 'stage_sandbox_companion', return_value=COMPANION), \
                    mock.patch.object(probe, 'run_bounded', side_effect=[version, help_output]) as runner, \
                    self.assertRaises(probe.ProbeError) as raised:
                probe.experiment(home, '/unused', profile_only=True)
            self.assertEqual(runner.call_count, 2)
            self.assertFalse(raised.exception.evidence['required_flags_advertised']['--include-managed-config'])
            self.assertEqual(list((home/'.codex').iterdir()), [])

    def test_profile_failure_keeps_cli_diagnostics_without_auth_or_new_denial_pass(self):
        version=probe.Outcome(0, 'ok', b'codex-cli 0.163.0\n', b'')
        help_output=probe.Outcome(0, 'ok', b'--permission-profile --include-managed-config --cd', b'')
        failure=probe.Outcome(1, 'ok', b'', b"bwrap: execvp PRIVATE_PATH: No such file or directory")
        with tempfile.TemporaryDirectory() as directory:
            home=Path(directory)/'home'; (home/'.codex').mkdir(parents=True)
            with mock.patch.object(probe, 'secure_executable', return_value=Path('/unused')), \
                    mock.patch.object(probe, 'stage_executable', return_value='a'*64), \
                    mock.patch.object(probe, 'stage_sandbox_companion', return_value=COMPANION), \
                    mock.patch.object(probe, 'run_bounded', side_effect=[version, help_output, failure]) as runner, \
                    self.assertRaises(probe.ProbeError) as raised:
                probe.experiment(home, '/unused', profile_only=True)
            self.assertEqual(str(raised.exception), 'profile_command_did_not_complete')
            self.assertEqual(runner.call_count, 3)
            e=raised.exception.evidence
            self.assertTrue(e['profile_flags_confirmed'])
            self.assertIsNone(e['exec_flags_confirmed'])
            self.assertEqual(e['authenticated_request_status'], 'not_attempted')
            self.assertIn('execute_payload', e['sandbox_operation_signals'])
            self.assertEqual(e['errno_text_signals'], ['ENOENT'])
            self.assertNotIn('PRIVATE_PATH', json.dumps(e))

    def test_profile_marker_leak_remains_a_failure_and_cannot_enable_execution(self):
        result={key: True for key in probe.FIELDS}; result['secret_environment_absent']=False
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(probe.os, 'getuid', return_value=1000), \
                mock.patch.object(probe, 'experiment', return_value=(result,'a'*64)), \
                contextlib.redirect_stdout(io.StringIO()):
            target=Path(directory)/'result'
            self.assertEqual(probe.main(['--probe-profile','--codex','/usr/bin/codex','--output-dir',str(target)]),1)
            report=json.loads((target/'report.json').read_text())
            self.assertEqual(next(r for r in report['checks'] if r['id']=='secret_environment_absent')['status'],'FAIL')
            self.assertFalse(report['native_execution_enabled'])

    def test_profile_success_cannot_hide_managed_policy_or_configuration_fallback(self):
        result={'schema':'loopn.synthetic-c04-result.v1',**{key:True for key in probe.SHELL_FIELDS}}
        output=b'LOOPN_C04_OBSERVED='+json.dumps(result).encode()+b'\n'
        for diagnostic in (b'Configured value is disallowed by requirements: PRIVATE_POLICY',
                           b'Error loading config.toml: PRIVATE_PATH', b'unknown field PRIVATE_KEY'):
            with self.subTest(diagnostic=diagnostic), self.assertRaises(probe.ProbeError) as raised:
                probe.profile_observation(probe.Outcome(0,'ok',output,diagnostic))
            self.assertEqual(str(raised.exception),'profile_configuration_not_confirmed')
            self.assertFalse(raised.exception.evidence['cause_confirmed'])
            self.assertNotIn('PRIVATE_',json.dumps(raised.exception.evidence))


if __name__ == '__main__':
    unittest.main()
