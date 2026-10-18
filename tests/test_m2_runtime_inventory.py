"""Known-binary inventory fixtures; no CLI, login, model or installed files."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from tools import m2_laptop_gap_probe as probe
from test_runtime import elf


class RuntimeInventoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='loopn-inventory-fixture-', dir=Path.home())
        self.home = Path(self.temp.name)
        self.binary = self.home / '.local/bin/codex'
        self.resource = self.binary.parent / 'codex-resources'
        self.resource.mkdir(mode=0o700, parents=True)
        self.paths = {'codex': self.binary, 'bwrap': self.resource / 'bwrap',
                      'code_mode_host': self.binary.parent / 'codex-code-mode-host'}
        for role, path in self.paths.items():
            self.write(path, elf(role))

    @staticmethod
    def write(path, data):
        if path.exists():
            path.chmod(0o700)
        path.write_bytes(data); path.chmod(0o500)

    def tearDown(self):
        self.temp.cleanup()

    def inventory(self):
        return probe.inspect_runtime(self.home, self.binary)

    def packaged_layout(self):
        package = self.home / '.codex/packages/standalone/0.163.0/vendor/x86_64-unknown-linux-musl'
        binary = package / 'codex/codex'
        binary.parent.mkdir(mode=0o700, parents=True)
        host = binary.parent / 'codex-code-mode-host'
        helper = package / 'codex-resources/bwrap'
        helper.parent.mkdir(mode=0o700)
        self.paths['codex'].rename(binary)
        self.paths['code_mode_host'].rename(host)
        self.paths['bwrap'].rename(helper)
        self.binary = binary
        self.paths = {'codex': binary, 'code_mode_host': host, 'bwrap': helper}
        self.resource = binary.parent / 'codex-resources'

    def test_parent_resource_helper_layout_is_seen_by_inventory_and_existing_stager(self):
        self.packaged_layout()
        self.resource.mkdir(mode=0o700)
        with mock.patch.object(probe.subprocess, 'Popen') as process:
            result = self.inventory()
            fixture = self.home / 'staging'; fixture.mkdir(mode=0o700)
            staged = probe.stage_sandbox_companion(self.binary, fixture, self.home, required=True)
        process.assert_not_called()
        helper = result['components']['bwrap'].get('parent_resource', {})
        self.assertEqual(helper.get('state'), 'OBSERVED')
        self.assertTrue(result['complete_supported_candidate_set'])
        self.assertEqual(helper['sha256'], staged['bundled_helper_sha256'])

    def test_helper_candidate_order_matches_the_reviewed_three_paths(self):
        self.packaged_layout()
        self.assertEqual(probe.sandbox_companion_candidates(self.binary), (
            ('resource', self.binary.parent / 'codex-resources/bwrap'),
            ('parent_resource', self.binary.parent.parent / 'codex-resources/bwrap'),
            ('sibling', self.binary.parent / 'bwrap')))

    def test_parent_resource_conflict_cannot_be_silently_selected(self):
        self.packaged_layout()
        self.write(self.binary.parent / 'bwrap', elf('different-helper'))
        result = self.inventory()
        self.assertFalse(result['complete_supported_candidate_set'])
        self.assertEqual(result['ambiguous_components'], ['bwrap'])

    def test_untrusted_parent_resource_is_not_hidden_by_trusted_sibling(self):
        self.packaged_layout()
        helper = self.paths['bwrap']; helper.unlink()
        outside = self.home / 'outside-helper'; self.write(outside, elf('untrusted'))
        helper.symlink_to(outside)
        self.write(self.binary.parent / 'bwrap', elf('bwrap'))
        result = self.inventory()
        self.assertEqual(result['components']['bwrap'].get('parent_resource', {}).get('state'),
                         'TRUST_NOT_ESTABLISHED')
        self.assertTrue(result['candidate_review_required'])
        self.assertFalse(result['complete_supported_candidate_set'])

    def test_helper_only_does_not_read_cli_host_or_auth_and_keeps_scope_explicit(self):
        self.packaged_layout()
        original = probe.os.open
        opened = []
        def open_file(path, *args, **kwargs):
            opened.append(Path(path))
            self.assertEqual(Path(path).name, 'bwrap')
            return original(path, *args, **kwargs)
        with mock.patch.object(probe.os, 'open', side_effect=open_file), \
                mock.patch.object(probe.os, 'listdir', side_effect=AssertionError('no enumeration')), \
                mock.patch.object(probe.subprocess, 'Popen') as process, \
                mock.patch.object(probe, 'stage_executable') as copy:
            result = probe.inspect_runtime(self.home, self.binary, helper_only=True)
        process.assert_not_called(); copy.assert_not_called()
        self.assertEqual(opened, [self.paths['bwrap']])
        self.assertEqual(result['inventory_roles'], ['bwrap'])
        self.assertEqual(set(result['components']), {'bwrap'})
        self.assertTrue(result['complete_supported_candidate_set'])
        self.assertFalse(result['runtime_bundle_verified'])
        self.assertFalse(result['authentication_attempted'])
        self.assertNotIn(str(self.home), json.dumps(result))

    def test_helper_only_missing_does_not_borrow_old_passes_or_hash_other_binaries(self):
        self.paths['bwrap'].unlink()
        with mock.patch.object(probe.os, 'open', side_effect=AssertionError('no other binary reads')):
            result = probe.inspect_runtime(self.home, self.binary, helper_only=True)
        self.assertFalse(result['complete_supported_candidate_set'])
        self.assertIsNone(result['architecture_consistent'])
        self.assertFalse(result['runtime_bundle_verified'])

    def test_helper_only_pipeline_reports_r01_and_never_enters_an_execution_path(self):
        self.packaged_layout()
        target = self.home / 'helper-report'
        original = probe.os.open
        opened, output = [], io.StringIO()
        def open_file(path, *args, **kwargs):
            opened.append(Path(path).name)
            return original(path, *args, **kwargs)
        with mock.patch.object(probe.Path, 'home', return_value=self.home), \
                mock.patch.object(probe.os, 'getuid', return_value=1000), \
                mock.patch.object(probe.os, 'open', side_effect=open_file), \
                mock.patch.object(probe, 'supervised_experiment') as experiment, \
                mock.patch.object(probe.subprocess, 'Popen') as child, contextlib.redirect_stdout(output):
            self.assertEqual(probe.main(['--inspect-helper', '--codex', str(self.binary),
                                         '--output-dir', str(target)]), 0)
        experiment.assert_not_called(); child.assert_not_called()
        report = json.loads((target / 'report.json').read_text())
        self.assertEqual([(item['id'], item['status']) for item in report['checks']],
                         [('R01', 'PASS'), ('NATIVE', 'MANUAL_REQUIRED')])
        self.assertEqual(set(opened), {'bwrap', 'report.json', 'summary.txt'})
        self.assertEqual(report['authenticated_request_status'], 'not_attempted')
        self.assertFalse(report['native_execution_enabled'])
        self.assertEqual(report['checks'][0]['evidence']['inventory_roles'], ['bwrap'])
        self.assertFalse(report['checks'][0]['evidence']['runtime_bundle_verified'])
        self.assertNotIn(str(self.home), output.getvalue() + json.dumps(report))
        self.assertEqual((target / 'report.json').stat().st_mode & 0o777, 0o600)

    def test_helper_mode_cannot_be_combined_with_any_other_mode(self):
        for other in ('--inspect-runtime', '--inspect-launcher', '--probe-profile',
                      '--probe-sandbox', '--approve-synthetic-c04'):
            with self.subTest(other=other), contextlib.redirect_stdout(io.StringIO()), \
                    mock.patch.object(probe.subprocess, 'Popen') as child:
                with self.assertRaises(SystemExit) as refused:
                    probe.main(['--inspect-helper', other])
                self.assertEqual(refused.exception.code, 2)
                child.assert_not_called()

    def test_helper_launcher_metadata_error_is_r01_manual_without_a_machine_safety_claim(self):
        self.binary.chmod(0o600)
        target = self.home / 'blocked-helper-report'
        with mock.patch.object(probe.Path, 'home', return_value=self.home), \
                mock.patch.object(probe.os, 'getuid', return_value=1000), \
                mock.patch.object(probe.subprocess, 'Popen') as child, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(probe.main(['--inspect-helper', '--codex', str(self.binary),
                                         '--output-dir', str(target)]), 0)
        child.assert_not_called()
        report = json.loads((target / 'report.json').read_text())
        self.assertEqual(report['checks'][0]['id'], 'R01')
        self.assertEqual(report['checks'][0]['status'], 'MANUAL_REQUIRED')
        self.assertEqual(report['checks'][0]['note'], 'trusted_native_executable_metadata_required')
        self.assertFalse(report['native_execution_enabled'])
        self.assertNotIn(str(self.home), json.dumps(report))

    def test_all_components_have_exact_hashes_without_a_subprocess_or_copy(self):
        with mock.patch.object(subprocess, 'Popen') as process, \
                mock.patch.object(probe, 'stage_executable') as copy, \
                mock.patch.object(probe.os, 'listdir', side_effect=AssertionError('no enumeration')):
            result = self.inventory()
        process.assert_not_called(); copy.assert_not_called()
        self.assertTrue(result['complete_supported_candidate_set'])
        self.assertEqual(result['ambiguous_components'], [])
        self.assertTrue(result['architecture_consistent'])
        for role, label in (('codex', 'native'), ('bwrap', 'resource'), ('code_mode_host', 'sibling')):
            observation = result['components'][role][label]
            self.assertEqual(observation['state'], 'OBSERVED')
            self.assertEqual(observation['sha256'], hashlib.sha256(elf(role)).hexdigest())
            self.assertEqual(observation['size_bytes'], len(elf(role)))
            self.assertEqual(observation['elf_architecture'], 'x86_64')
        for key in ('cli_version_verified_by_this_inventory', 'model_requested',
                    'authentication_attempted', 'subprocess_started', 'files_copied'):
            self.assertIs(result[key], False)
        self.assertNotIn(str(self.home), json.dumps(result))

    def test_missing_host_is_unavailable_evidence_not_a_machine_safety_claim(self):
        self.paths['code_mode_host'].unlink()
        result = self.inventory()
        self.assertFalse(result['complete_supported_candidate_set'])
        self.assertIsNone(result['architecture_consistent'])
        self.assertEqual(result['components']['code_mode_host'],
                         {'resource': {'state': 'ABSENT'}, 'sibling': {'state': 'ABSENT'}})
        self.assertNotIn('cause_confirmed', result)

    def test_resource_host_and_sibling_bwrap_layouts_are_known_candidates(self):
        self.paths['bwrap'].rename(self.binary.parent / 'bwrap')
        self.paths['code_mode_host'].rename(self.resource / 'codex-code-mode-host')
        result = self.inventory()
        self.assertTrue(result['complete_supported_candidate_set'])
        self.assertEqual(result['components']['bwrap']['sibling']['state'], 'OBSERVED')
        self.assertEqual(result['components']['code_mode_host']['resource']['state'], 'OBSERVED')

    def test_different_host_candidates_require_review_without_automatic_selection(self):
        self.write(self.resource / 'codex-code-mode-host', elf('different-host'))
        result = self.inventory()
        self.assertFalse(result['complete_supported_candidate_set'])
        self.assertEqual(result['ambiguous_components'], ['code_mode_host'])
        self.assertNotIn('selected_host', result)

    def test_identical_candidates_do_not_invent_a_version_or_execution_verdict(self):
        self.write(self.resource / 'codex-code-mode-host', elf('code_mode_host'))
        result = self.inventory()
        self.assertTrue(result['complete_supported_candidate_set'])
        self.assertEqual(result['ambiguous_components'], [])
        self.assertFalse(result['cli_version_verified_by_this_inventory'])
        self.assertFalse(result['authentication_attempted'])

    def test_untrusted_alternative_cannot_hide_behind_an_observed_sibling(self):
        outside = self.home / 'outside/codex-code-mode-host'; outside.parent.mkdir(mode=0o700)
        self.write(outside, elf('untrusted'))
        (self.resource / 'codex-code-mode-host').symlink_to(outside)
        result = self.inventory()
        self.assertFalse(result['complete_supported_candidate_set'])
        self.assertTrue(result['candidate_review_required'])
        self.assertEqual(result['components']['code_mode_host']['resource']['state'], 'TRUST_NOT_ESTABLISHED')

    def test_hardlink_and_privilege_bits_are_metadata_blocks_without_execution(self):
        host = self.paths['code_mode_host']
        os.link(host, self.home / 'host-alias')
        result = self.inventory()
        self.assertEqual(result['components']['code_mode_host']['sibling']['state'], 'METADATA_BLOCKED')
        self.assertFalse(result['complete_supported_candidate_set'])
        (self.home / 'host-alias').unlink(); host.chmod(0o4500)
        result = self.inventory()
        self.assertTrue(result['components']['code_mode_host']['sibling']['privilege_bits_present'])
        self.assertFalse(result['complete_supported_candidate_set'])

    def test_bad_elf_and_confirmed_architecture_disagreement_stay_distinct(self):
        host = self.paths['code_mode_host']; self.write(host, b'PRIVATE_NOT_ELF' * 10)
        result = self.inventory()
        self.assertEqual(result['components']['code_mode_host']['sibling']['state'], 'UNSUPPORTED_ELF')
        self.assertIsNone(result['architecture_consistent'])
        self.assertNotIn('PRIVATE_', json.dumps(result))
        self.write(host, elf('host', machine=183))
        result = self.inventory()
        self.assertFalse(result['architecture_consistent'])
        self.assertFalse(result['complete_supported_candidate_set'])

    def test_size_bound_is_checked_before_hashing(self):
        with mock.patch.object(probe, 'MAX_BINARY', 64):
            result = self.inventory()
        self.assertEqual(result['components']['codex']['native']['state'], 'METADATA_BLOCKED')
        self.assertIn('exceeds_temporary_copy_limit',
                      result['components']['codex']['native']['metadata']['blocking_reasons'])
        self.assertFalse(result['complete_supported_candidate_set'])

    def test_deadline_stops_reads_without_a_false_unsafe_verdict(self):
        calls = 0
        def clock():
            nonlocal calls
            calls += 1
            return 0. if calls == 1 else 31.
        with mock.patch.object(probe.time, 'monotonic', side_effect=clock), \
                mock.patch.object(probe.os, 'read', side_effect=AssertionError('no expired read')):
            result = self.inventory()
        self.assertEqual(result['components']['codex']['native']['state'], 'DEADLINE')
        self.assertFalse(result['complete_supported_candidate_set'])
        self.assertIsNone(result['architecture_consistent'])

    def test_short_reads_are_hashed_completely(self):
        original = probe.os.read
        with mock.patch.object(probe.os, 'read', side_effect=lambda fd, size: original(fd, min(size, 7))):
            result = self.inventory()
        self.assertTrue(result['complete_supported_candidate_set'])
        self.assertEqual(result['components']['codex']['native']['sha256'],
                         hashlib.sha256(elf('codex')).hexdigest())

    def test_source_metadata_changes_are_reported_as_unknown_instead_of_a_digest_pin(self):
        original = probe.os.read
        changed = False
        def read(fd, size):
            nonlocal changed
            result = original(fd, size)
            if result and not changed:
                changed = True
                info = self.binary.stat()
                os.utime(self.binary, ns=(info.st_atime_ns, info.st_mtime_ns + 10_000))
            return result
        with mock.patch.object(probe.os, 'read', side_effect=read):
            result = self.inventory()
        self.assertEqual(result['components']['codex']['native']['state'], 'CHANGED_OR_READ_BOUND')
        self.assertFalse(result['complete_supported_candidate_set'])

    def test_pipeline_writes_only_safe_advisory_inventory_and_never_starts_an_experiment(self):
        target = self.home / 'result'
        (self.binary.parent / 'auth.json').write_text('PRIVATE_AUTH_NOT_A_CREDENTIAL')
        (self.binary.parent / 'config.toml').write_text('PRIVATE_CONFIG')
        output, opened = io.StringIO(), []
        original = probe.os.open
        def open_file(path, *args, **kwargs):
            opened.append(Path(path).name)
            return original(path, *args, **kwargs)
        with mock.patch.object(probe.Path, 'home', return_value=self.home), \
                mock.patch.object(probe.os, 'getuid', return_value=1000), \
                mock.patch.object(probe.os, 'open', side_effect=open_file), \
                mock.patch.object(probe, 'supervised_experiment') as experiment, \
                mock.patch.object(probe.subprocess, 'Popen') as child, contextlib.redirect_stdout(output):
            self.assertEqual(probe.main(['--inspect-runtime', '--codex', str(self.binary),
                                         '--output-dir', str(target)]), 0)
        experiment.assert_not_called(); child.assert_not_called()
        report = json.loads((target / 'report.json').read_text())
        self.assertEqual([(item['id'], item['status']) for item in report['checks']],
                         [('R00', 'PASS'), ('NATIVE', 'MANUAL_REQUIRED')])
        self.assertEqual(report['authenticated_request_status'], 'not_attempted')
        self.assertFalse(report['native_execution_enabled'])
        self.assertEqual(set(opened), {'codex', 'bwrap', 'codex-code-mode-host', 'report.json', 'summary.txt'})
        for private in ('PRIVATE_', str(self.home)):
            self.assertNotIn(private, output.getvalue() + json.dumps(report))
        self.assertEqual((target / 'report.json').stat().st_mode & 0o777, 0o600)
        self.assertEqual((target / 'summary.txt').stat().st_mode & 0o777, 0o600)

    def test_incomplete_pipeline_stays_manual_and_default_and_mixed_flags_do_not_execute(self):
        self.paths['code_mode_host'].unlink()
        with mock.patch.object(probe.Path, 'home', return_value=self.home), \
                mock.patch.object(probe.os, 'getuid', return_value=1000), \
                mock.patch.object(probe.subprocess, 'Popen') as child, contextlib.redirect_stdout(io.StringIO()):
            target = self.home / 'missing'
            self.assertEqual(probe.main(['--inspect-runtime', '--codex', str(self.binary),
                                         '--output-dir', str(target)]), 0)
            report = json.loads((target / 'report.json').read_text())
            self.assertEqual(report['checks'][0]['status'], 'MANUAL_REQUIRED')
            with self.assertRaises(SystemExit) as refused:
                probe.main(['--inspect-runtime', '--approve-synthetic-c04'])
            self.assertEqual(refused.exception.code, 2)
            child.assert_not_called()


if __name__ == '__main__':
    unittest.main()
