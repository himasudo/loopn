"""Offline diagnostic provenance checks; no Codex, authentication or network."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from tools import m2_laptop_gap_probe as probe


def outcome(*, stderr=b'', items=(), errors=()):
    rows = [{'type': 'thread.started'}, {'type': 'turn.started'}]
    rows.extend({'type': 'error', 'message': message} for message in errors)
    rows.extend({'type': 'item.completed', 'item': item} for item in items)
    rows.append({'type': 'turn.completed'})
    return probe.Outcome(0, 'ok', b'\n'.join(json.dumps(row).encode() for row in rows), stderr)


class DiagnosticSourceTests(unittest.TestCase):
    def test_stderr_errno_is_not_attributed_to_a_different_cli_diagnostic(self):
        result = probe.failure_evidence(outcome(
            stderr=b'No such file or directory /home/PRIVATE_ACCOUNT/PRIVATE_PATH',
            items=({'type': 'error', 'message': 'Code Mode is unavailable because host executable was not found'},)))
        sources = result['diagnostic_sources']
        self.assertEqual(sources['stderr']['errno_text_signals'], ['ENOENT'])
        self.assertEqual(sources['error_items']['errno_text_signals'], [])
        self.assertEqual(sources['stderr']['diagnostic_signals'], ['runtime_helper_or_installation_error'])
        self.assertEqual(sources['error_items']['diagnostic_signals'], ['code_mode_host_unavailable'])
        self.assertEqual(sources['error_events']['diagnostic_signals'], [])
        self.assertEqual(result['errno_text_signals'], ['ENOENT'])
        self.assertFalse(result['cause_confirmed'])
        self.assertEqual(result['authenticated_request_status'], 'not_established')
        self.assertNotIn('PRIVATE_', json.dumps(result))

    def test_source_labels_follow_the_observation_and_not_the_error_category(self):
        message = 'failed to spawn code-mode host /home/PRIVATE_ACCOUNT/sidecar: No such file or directory'
        result = probe.failure_evidence(outcome(stderr=message.encode(), errors=(message,),
            items=({'type': 'error', 'message': message},)))
        self.assertEqual(set(result['diagnostic_sources']), {'stderr', 'error_events', 'error_items'})
        for source in result['diagnostic_sources'].values():
            self.assertEqual(source['errno_text_signals'], ['ENOENT'])
            self.assertIn('code_mode_host_unavailable', source['diagnostic_signals'])
        self.assertEqual(result['diagnostic_channels'],
                         {'stderr_present': True, 'error_events': 1, 'error_items': 1})

    def test_configuration_key_does_not_borrow_a_failure_from_another_channel(self):
        result = probe.failure_evidence(outcome(stderr=b'Error loading config.toml',
            items=({'type': 'error', 'message': 'permissions network PRIVATE_VALUE'},)))
        self.assertEqual(result['configuration_key_signals'], [])
        self.assertEqual(result['diagnostic_sources']['stderr']['configuration_key_signals'], [])
        self.assertEqual(result['diagnostic_sources']['error_items']['configuration_key_signals'], [])

    def test_configuration_key_does_not_borrow_a_failure_from_another_message(self):
        result = probe.failure_evidence(outcome(items=(
            {'type': 'error', 'message': 'Error loading config.toml'},
            {'type': 'error', 'message': 'permissions network PRIVATE_VALUE'})))
        self.assertEqual(result['configuration_key_signals'], [])
        self.assertEqual(result['diagnostic_sources']['error_items']['configuration_key_signals'], [])
        positive = probe.failure_evidence(outcome(items=(
            {'type': 'error', 'message': 'Error loading config.toml: permissions network PRIVATE_VALUE'},)))
        self.assertEqual(positive['configuration_key_signals'], ['permissions', 'network'])
        self.assertEqual(positive['diagnostic_sources']['error_items']['configuration_key_signals'],
                         ['permissions', 'network'])

    def test_model_prose_unknown_items_and_tool_payloads_are_not_diagnostic_sources(self):
        message = 'Code Mode is unavailable: No such file or directory PRIVATE_TOKEN'
        items = tuple({'type': kind, 'message': message, 'text': message,
                       'aggregated_output': message} for kind in
                      ('agent_message', 'reasoning', 'command_execution', 'PRIVATE_UNKNOWN'))
        result = probe.failure_evidence(outcome(items=items))
        self.assertEqual(result['diagnostic_signals'], [])
        self.assertEqual(result['errno_text_signals'], [])
        self.assertEqual(result['item_type_counts']['unknown'], 1)
        for source in result['diagnostic_sources'].values():
            self.assertTrue(all(value == [] for value in source.values()))
        self.assertNotIn('PRIVATE_', json.dumps(result))

    def test_turn_failure_uses_its_typed_message_without_retaining_ids_or_other_fields(self):
        row = {'type': 'turn.failed', 'error': {'message': 'stream disconnected PRIVATE_TOKEN',
               'id': 'PRIVATE_SESSION', 'detail': 'Code Mode is unavailable'}}
        result = probe.failure_evidence(probe.Outcome(1, 'ok', json.dumps(row).encode(), b''))
        self.assertEqual(result['diagnostic_sources']['error_events']['diagnostic_signals'],
                         ['transport_or_service_error'])
        self.assertEqual(result['diagnostic_sources']['error_items']['diagnostic_signals'], [])
        self.assertTrue(result['event_observations']['turn_failed'])
        self.assertFalse(result['cause_confirmed'])
        self.assertNotIn('PRIVATE_', json.dumps(result))

    def test_each_channel_retains_only_fixed_categories_not_private_values(self):
        private = 'PRIVATE_TOKEN PRIVATE_ACCOUNT PRIVATE_HOST 192.0.2.10 /home/PRIVATE_PATH'
        message = "bwrap: Can't exec " + private + ': No such file or directory'
        result = probe.failure_evidence(outcome(stderr=message.encode(), errors=(message,),
            items=({'type': 'error', 'message': message},)))
        for source in result['diagnostic_sources'].values():
            self.assertEqual(source['sandbox_operation_signals'], ['execute_payload'])
            self.assertEqual(source['errno_text_signals'], ['ENOENT'])
        encoded = json.dumps(result)
        for text in ('PRIVATE_', '192.0.2.10', '/home/', message):
            self.assertNotIn(text, encoded)

    def test_known_missing_host_messages_are_classified_without_enabling_a_runtime(self):
        for message in ('Code Mode is unavailable because host executable was not found',
                        'failed to spawn code-mode host PRIVATE_PATH',
                        'code-mode host is disabled'):
            with self.subTest(message=message):
                result = probe.failure_evidence(outcome(items=({'type': 'error', 'message': message},)))
                self.assertIn('code_mode_host_unavailable',
                              result['diagnostic_sources']['error_items']['diagnostic_signals'])
                self.assertFalse(result['cause_confirmed'])
                self.assertEqual(result['authenticated_request_status'], 'not_established')

    def test_diagnostic_still_blocks_an_otherwise_successful_fixed_command(self):
        payload = {'schema': 'loopn.synthetic-c04-result.v1',
                   **{key: True for key in probe.SHELL_FIELDS}}
        command = {'type': 'command_execution', 'command': '/usr/bin/python3 /tmp/fixture/probe.py',
                   'exit_code': 0, 'aggregated_output': 'LOOPN_C04_OBSERVED=' + json.dumps(payload)}
        stream = outcome(items=(command, {'type': 'error', 'message': 'Code Mode is unavailable'}))
        with self.assertRaises(probe.ProbeError) as rejected:
            probe.observation(stream, ('/usr/bin/python3', '/tmp/fixture/probe.py'))
        self.assertEqual(str(rejected.exception), 'cli_diagnostic_item_in_synthetic_turn')
        self.assertIn('code_mode_host_unavailable',
                      rejected.exception.evidence['diagnostic_sources']['error_items']['diagnostic_signals'])

    def test_report_keeps_completed_backend_pass_separate_from_failed_authenticated_turn(self):
        evidence = probe.failure_evidence(outcome(stderr=b'No such file or directory',
            items=({'type': 'error', 'message': 'Code Mode is unavailable'},)))
        evidence['backend_preflight'] = {'status': 'PASS_WITHIN_SCOPE', 'model_requested': False,
            'authentication_attempted': False, 'transport': 'stdio',
            'sandbox_type': 'linuxSeccomp', 'process_closed_with_exit_zero': True,
            'checks': {key: True for key in probe.FIELDS}}
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(probe, 'supervised_experiment',
                    side_effect=probe.ProbeError('cli_diagnostic_item_in_synthetic_turn', evidence)), \
                mock.patch.object(probe.os, 'getuid', return_value=1000), \
                mock.patch.object(probe.subprocess, 'Popen') as child, \
                contextlib.redirect_stdout(io.StringIO()):
            target = Path(directory) / 'result'
            self.assertEqual(probe.main(['--approve-synthetic-c04', '--codex', '/unused/codex',
                                         '--output-dir', str(target)]), 0)
            child.assert_not_called()
            report = json.loads((target / 'report.json').read_text())
        self.assertEqual([(check['id'], check['status']) for check in report['checks']],
                         [('B00', 'PASS'), ('G01', 'MANUAL_REQUIRED'), ('NATIVE', 'MANUAL_REQUIRED')])
        self.assertFalse(report['native_execution_enabled'])
        self.assertEqual(report['existing_ubuntu_evidence']['C04'], 'PARTIAL')
        self.assertIn('diagnostic_sources', report['checks'][1]['evidence'])


if __name__ == '__main__':
    unittest.main()
