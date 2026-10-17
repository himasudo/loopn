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
        self.assertTrue(probe.observation(events(command="/bin/bash -lc '/usr/bin/python3 /tmp/fixture/probe.py'"), COMMAND)['positive_read'])
        with self.assertRaises(probe.ProbeError):
            probe.observation(events(command="/bin/bash -lc '/usr/bin/python3 /tmp/fixture/probe.py && echo forged'"), COMMAND)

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
        import tomllib
        filesystem = tomllib.loads('fs=' + settings['permissions.loopn_c04.filesystem'])['fs']
        self.assertEqual(filesystem['/private/home/.codex'], 'deny')
        self.assertEqual(filesystem['/private/home'], 'deny')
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
            self.assertNotIn('OPENAI_API_KEY', env)
            self.assertNotIn('HTTP_PROXY', env)
            return events(command='/usr/bin/python3 ' + str(Path(cwd) / 'probe.py'))
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory) / 'home'; (home / '.codex').mkdir(parents=True)
            with mock.patch.object(probe, 'secure_executable', return_value=Path('/unused')), \
                    mock.patch.object(probe, 'stage_executable', return_value='a'*64), \
                    mock.patch.object(probe, 'run_bounded', side_effect=runner):
                result, _ = probe.experiment(home, '/unused')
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
                    mock.patch.object(probe, 'run_bounded', side_effect=[version, help_output, failure]) as runner, \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(probe.main(['--approve-synthetic-c04', '--codex', '/usr/bin/codex',
                                           '--output-dir', str(target)]), 0)
            report = json.loads((target / 'report.json').read_text())
            self.assertEqual(runner.call_count, 3)  # No automatic retry.
            self.assertEqual(report['probe_revision'], 'm2-gap-r4')
            self.assertFalse(report['native_execution_enabled'])
            self.assertEqual(report['existing_ubuntu_evidence'], {'P04': 'PASS', 'F03': 'PASS', 'C04': 'PARTIAL'})
            self.assertTrue(all(row['status'] == 'MANUAL_REQUIRED' for row in report['checks']))
            evidence = report['checks'][0]['evidence']
            self.assertTrue(evidence['pinned_version_confirmed'])
            self.assertTrue(evidence['exec_flags_confirmed'])
            self.assertEqual(evidence['staged_executable_sha256'], 'a'*64)
            self.assertEqual(evidence['authenticated_request_status'], 'not_established')
            self.assertNotIn('PRIVATE_', json.dumps(report))
            self.assertNotIn(directory, json.dumps(report))
            self.assertEqual(stat.S_IMODE((target / 'report.json').stat().st_mode), 0o600)
            self.assertEqual(list((home / '.codex').iterdir()), [])


if __name__ == '__main__':
    unittest.main()
