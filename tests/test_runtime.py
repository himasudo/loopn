"""Real disposable filesystem checks; synthetic ELF bytes are never executed."""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from loopn.engineering.ci import CIPolicy, RequiredJob
from loopn.engineering.contracts import BoundaryError, Envelope, NativeCodexAdapter
from loopn.engineering.profile import RepositoryProfile
from loopn.engineering import runtime
from loopn.engineering.verification import VerificationProfile
from loopn.engineering.workspace import PathPolicy


def elf(role, machine=62):
    header = bytearray(64)
    header[:7] = b'\x7fELF\x02\x01\x01'
    header[16:18] = (2).to_bytes(2, 'little')
    header[18:20] = machine.to_bytes(2, 'little')
    header[20:24] = (1).to_bytes(4, 'little')
    header[52:54] = (64).to_bytes(2, 'little')
    return bytes(header) + b'SYNTHETIC-NOT-EXECUTABLE-' + role.encode()


def policy(bundle=None):
    return RepositoryProfile(101, 'fixture/project', 'trunk', PathPolicy(('src/',)),
        VerificationProfile((('trusted-test-command',),), 'sha256:' + 'a' * 64),
        CIPolicy((RequiredJob(10, '.github/workflows/verify.yml', 'a' * 40, 99, 'pull_request', 'tests'),)),
        runtime_bundle_digest=bundle)


def envelope(profile):
    return Envelope('1' * 32, 101, '2' * 32, '3' * 32, '4' * 64,
                    profile.identity, '6' * 40, 1, 'code', 120, ('src/',))


class RuntimeBundleTests(unittest.TestCase):
    def setUp(self):
        # The install trust walk excludes world-writable ancestors. Work's
        # checkout has one, so use a private disposable HOME subdirectory.
        # No existing HOME file, credentials or configuration is opened.
        self.temp = tempfile.TemporaryDirectory(prefix='loopn-runtime-fixture-', dir=Path.home())
        self.root = Path(self.temp.name)
        self.install = self.root / 'installation'; self.install.mkdir(mode=0o700)
        self.parent = self.root / 'controller'; self.parent.mkdir(mode=0o700)
        self.target = self.parent / 'runtime'
        self.data, artifacts = {}, []
        paths = {'codex': 'bin/codex', 'bwrap': 'bin/codex-resources/bwrap',
                 'code_mode_host': 'bin/codex-code-mode-host'}
        for role, relative in paths.items():
            source = self.install / relative
            source.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            data = elf(role); source.write_bytes(data); source.chmod(0o500)
            self.data[role] = data
            artifacts.append(runtime.RuntimeArtifact(role, relative, hashlib.sha256(data).hexdigest(), len(data)))
        self.manifest = runtime.RuntimeManifest('0.163.0', 'x86_64', tuple(artifacts))
        self.profile = policy(self.manifest.identity)
        self.envelope = envelope(self.profile)

    def tearDown(self):
        for directory, dirs, files in os.walk(self.root, followlinks=False):
            if not Path(directory).is_symlink():
                Path(directory).chmod(0o700)
            for name in files:
                file = Path(directory) / name
                if not file.is_symlink():
                    file.chmod(0o600)
        self.temp.cleanup()

    def stage(self, **changes):
        return runtime.stage_runtime(changes.get('manifest', self.manifest),
            changes.get('installation', self.install), changes.get('target', self.target),
            profile=changes.get('profile', self.profile), envelope=changes.get('envelope', self.envelope))

    def pins(self):
        return {'schema': 'loopn.codex-runtime-pins.v1', 'cli_version': '0.163.0',
                'architecture': 'x86_64',
                'artifacts': [{'role': item.role, 'sha256': item.sha256, 'size_bytes': item.size_bytes}
                              for item in self.manifest.artifacts]}

    def parse_pins(self, data=None, paths=None):
        return runtime.parse_runtime_pins(json.dumps(self.pins() if data is None else data).encode(),
            source_paths=({item.role: item.source_path for item in self.manifest.artifacts}
                          if paths is None else paths))

    def test_binary_pins_load_into_existing_policy_bound_staging_without_execution(self):
        with mock.patch.object(subprocess, 'Popen', side_effect=AssertionError('no process')):
            manifest = self.parse_pins()
            self.assertEqual(manifest.identity, self.manifest.identity)
            receipt = self.stage(manifest=manifest)
        receipt.require(manifest, self.profile, self.envelope)

    def test_pin_record_order_is_canonical_but_supplied_paths_stay_policy_bound(self):
        data = self.pins(); data['artifacts'].reverse()
        self.assertEqual(self.parse_pins(data).identity, self.manifest.identity)
        paths = {item.role: item.source_path for item in self.manifest.artifacts}
        paths['codex'] = 'another/codex'
        changed = self.parse_pins(data, paths)
        self.assertNotEqual(changed.identity, self.manifest.identity)
        with mock.patch.object(runtime, '_directory', side_effect=AssertionError('no file access')), \
                self.assertRaises(BoundaryError):
            self.stage(manifest=changed)

    def test_pin_loader_rejects_owner_reports_and_admission_flags(self):
        for data in ({'schema': 'loopn.m2-gap-report.v1', 'checks': []},
                     {**self.pins(), 'native_execution_enabled': True},
                     {**self.pins(), 'source_paths': {}},
                     {**self.pins(), 'schema': 'loopn.codex-runtime-bundle.v1'}):
            with self.subTest(data=list(data)), self.assertRaises(BoundaryError):
                self.parse_pins(data)

    def test_pin_loader_rejects_duplicate_json_fields_including_component_pins(self):
        raw = json.dumps(self.pins()).encode()
        for payload in (raw.replace(b'"cli_version": "0.163.0"',
                                     b'"cli_version": "0.163.0", "cli_version": "0.163.0"'),
                        raw.replace(b'"size_bytes":', b'"size_bytes": 64, "size_bytes":', 1)):
            with self.subTest(payload_length=len(payload)), self.assertRaises(BoundaryError):
                runtime.parse_runtime_pins(payload,
                    source_paths={item.role: item.source_path for item in self.manifest.artifacts})

    def test_pin_loader_rejects_missing_extra_duplicate_and_untyped_roles(self):
        records = self.pins()['artifacts']
        for artifacts in (records[:-1], records + [records[0]], [records[0]] * 3,
                          [None, *records[1:]], [{**records[0], 'role': []}, *records[1:]],
                          [{**records[0], 'role': 'auth'}, *records[1:]],
                          [{**records[0], 'source_path': 'auth.json'}, *records[1:]]):
            with self.subTest(artifacts_type=type(artifacts)), self.assertRaises(BoundaryError):
                self.parse_pins({**self.pins(), 'artifacts': artifacts})

    def test_pin_loader_enforces_existing_version_architecture_size_and_digest_bounds(self):
        for change in ({'cli_version': '0.164.0'}, {'architecture': 'unknown'},
                       {'architecture': []}):
            with self.subTest(change=change), self.assertRaises(BoundaryError):
                self.parse_pins({**self.pins(), **change})
        records = self.pins()['artifacts']
        for change in ({'size_bytes': True}, {'size_bytes': 63}, {'size_bytes': 999999999},
                       {'sha256': 'a' * 63}, {'sha256': 'A' * 64}):
            with self.subTest(change=change), self.assertRaises(BoundaryError):
                self.parse_pins({**self.pins(), 'artifacts': [{**records[0], **change}, *records[1:]]})

    def test_pin_loader_requires_all_explicit_relative_paths_without_guessing(self):
        paths = {item.role: item.source_path for item in self.manifest.artifacts}
        for value in ({}, {**paths, 'extra': 'extra'}, {**paths, 'codex': '/bin/codex'},
                      {**paths, 'codex': '../codex'}, {**paths, 'codex': 'bin/auth.json'},
                      {**paths, 'codex': None}, list(paths)):
            with self.subTest(paths_type=type(value)), self.assertRaises(BoundaryError):
                self.parse_pins(paths=value)

    def test_pin_input_is_bounded_strict_bytes_and_does_not_open_files(self):
        paths = {item.role: item.source_path for item in self.manifest.artifacts}
        with mock.patch.object(runtime.os, 'open', side_effect=AssertionError('no filesystem access')):
            self.parse_pins()
            for raw in ('{}', b'', b'\xff', b'[]', b'NaN', b' ' * (runtime.MAX_PINS_BYTES + 1)):
                with self.subTest(raw_type=type(raw)), self.assertRaises(BoundaryError):
                    runtime.parse_runtime_pins(raw, source_paths=paths)

    def test_committed_real_binary_pins_match_all_three_retained_owner_observations(self):
        root = Path(__file__).resolve().parents[1]
        raw = (root / 'policy/runtime/codex-0.163.0-linux-x86_64.pins.json').read_bytes()
        evidence = json.loads((root / 'docs/M2_Runtime_Evidence.json').read_text())
        manifest = runtime.parse_runtime_pins(raw,
            source_paths={item.role: item.source_path for item in self.manifest.artifacts})
        observations = {'codex': evidence['inventory']['components']['codex']['native'],
            'code_mode_host': evidence['inventory']['components']['code_mode_host']['sibling'],
            'bwrap': evidence['r12_supplement']['inventory']['components']['bwrap']['parent_resource']}
        self.assertEqual({item.role: (item.sha256, item.size_bytes) for item in manifest.artifacts},
            {role: (value['sha256'], value['size_bytes']) for role, value in observations.items()})
        self.assertFalse(evidence['native_execution_enabled'])
        self.assertFalse(evidence['combined_inventory']['runtime_bundle_verified'])
        with self.assertRaises(BoundaryError):
            NativeCodexAdapter().execute(manifest)

    def test_complete_bundle_copies_only_pinned_bytes_without_starting_a_process(self):
        (self.install / 'bin/auth.json').write_text('PRIVATE_SYNTHETIC_AUTH')
        (self.install / 'bin/config.toml').write_text('PRIVATE_SYNTHETIC_CONFIG')
        with mock.patch.object(subprocess, 'Popen', side_effect=AssertionError('no process')), \
                mock.patch.object(runtime.os, 'listdir', side_effect=AssertionError('no directory enumeration')):
            receipt = self.stage()
        self.assertEqual(receipt.manifest_digest, self.manifest.identity)
        receipt.require(self.manifest, self.profile, self.envelope)
        files = sorted(str(file.relative_to(self.target)) for file in self.target.rglob('*') if file.is_file())
        self.assertEqual(files, ['codex', 'codex-code-mode-host', 'codex-resources/bwrap'])
        for role, relative in runtime.OUTPUTS.items():
            file = self.target / relative
            self.assertEqual(file.read_bytes(), self.data[role])
            self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o500)
            self.assertEqual(file.stat().st_nlink, 1)
        for directory in (self.target, self.target / 'codex-resources'):
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o500)
        self.assertNotIn('PRIVATE_', json.dumps(receipt.__dict__))
        self.assertNotIn(str(self.root), json.dumps(receipt.__dict__))

    def test_missing_extra_duplicate_or_untyped_components_are_rejected(self):
        artifacts = self.manifest.artifacts
        for values in (artifacts[:-1], artifacts + (artifacts[0],),
                       (artifacts[0], artifacts[0], artifacts[2]), list(artifacts),
                       (artifacts[0], artifacts[1], {})):
            with self.subTest(values=type(values)), self.assertRaises(BoundaryError):
                replace(self.manifest, artifacts=values)

    def test_version_architecture_digest_size_and_role_bounds_are_strict(self):
        for change in ({'cli_version': '0.162.0'}, {'cli_version': None}, {'architecture': 'unknown'},
                       {'architecture': []}):
            with self.subTest(change=change), self.assertRaises(BoundaryError):
                replace(self.manifest, **change)
        artifact = self.manifest.artifacts[0]
        for change in ({'role': 'auth'}, {'sha256': 'ABC'}, {'sha256': 'a' * 63},
                       {'size_bytes': True}, {'size_bytes': 0}, {'size_bytes': 63},
                       {'size_bytes': runtime.LIMITS[artifact.role] + 1}):
            with self.subTest(change=change), self.assertRaises(BoundaryError):
                replace(artifact, **change)

    def test_source_paths_cannot_target_auth_or_escape_the_installation(self):
        artifact = self.manifest.artifacts[0]
        for path in ('/bin/codex', '../codex', 'bin/../codex', './codex', 'bin//codex',
                     'bin/auth.json', '.codex/codex', 'bin\\codex', 'bad\n/codex',
                     'bin/codex/', 'x/' * 8 + 'codex', None):
            with self.subTest(path=path), self.assertRaises(BoundaryError):
                replace(artifact, source_path=path)

    def test_manifest_identity_is_canonical_and_changes_with_reviewed_content(self):
        self.assertEqual(self.manifest.identity,
                         replace(self.manifest, artifacts=self.manifest.artifacts[::-1]).identity)
        artifact = self.manifest.artifacts[0]
        for change in ({'sha256': 'f' * 64}, {'source_path': 'other/codex'},
                       {'size_bytes': artifact.size_bytes + 1}):
            changed = replace(self.manifest, artifacts=(replace(artifact, **change), *self.manifest.artifacts[1:]))
            self.assertNotEqual(self.manifest.identity, changed.identity)
        self.assertNotEqual(self.manifest.identity, replace(self.manifest, architecture='aarch64').identity)

    def test_output_layout_is_part_of_the_reviewed_manifest_identity(self):
        original = self.manifest.identity
        with mock.patch.dict(runtime.OUTPUTS, {'code_mode_host': 'codex-resources/codex-code-mode-host'}):
            self.assertNotEqual(original, self.manifest.identity)
        host = next(item for item in self.manifest.document['artifacts'] if item['role'] == 'code_mode_host')
        self.assertEqual(host['output_path'], 'codex-code-mode-host')

    def test_existing_policy_document_stays_unchanged_until_a_runtime_is_bound(self):
        original = policy()
        self.assertNotIn('runtime_bundle_digest', original.document)
        self.assertEqual(original.document, replace(original, runtime_bundle_digest=None).document)
        self.assertNotEqual(original.identity, self.profile.identity)
        self.assertEqual(self.profile.document['runtime_bundle_digest'], self.manifest.identity)
        with self.assertRaises(BoundaryError):
            replace(original, runtime_bundle_digest='invalid')

    def test_runtime_or_policy_change_is_fenced_before_any_filesystem_access(self):
        changed = replace(self.manifest, architecture='aarch64')
        cases = ({'manifest': changed}, {'profile': policy()},
                 {'envelope': replace(self.envelope, policy_digest='f' * 64)},
                 {'envelope': replace(self.envelope, repository_id=102)})
        for changes in cases:
            with self.subTest(changes=list(changes)), \
                    mock.patch.object(runtime, '_directory') as access, self.assertRaises(BoundaryError):
                self.stage(**changes)
            access.assert_not_called()
        self.assertFalse(self.target.exists())

    def test_a_complete_old_phase_cannot_adopt_a_new_runtime_policy(self):
        old = policy()
        self.assertNotEqual(envelope(old).policy_digest, self.profile.identity)
        with self.assertRaises(BoundaryError):
            self.stage(envelope=envelope(old))
        self.assertFalse(self.target.exists())

    def test_missing_host_stops_before_creating_a_partial_bundle(self):
        host = self.install / 'bin/codex-code-mode-host'
        host.unlink()
        with self.assertRaises(BoundaryError):
            self.stage()
        self.assertFalse(self.target.exists())

    def test_existing_destination_and_unrelated_files_are_not_overwritten(self):
        self.target.mkdir(mode=0o700)
        marker = self.target / 'unrelated'; marker.write_bytes(b'KEEP')
        with self.assertRaises(BoundaryError):
            self.stage()
        self.assertEqual(marker.read_bytes(), b'KEEP')
        self.assertEqual([file.name for file in self.target.iterdir()], ['unrelated'])

    def test_source_and_destination_symlinks_are_rejected_without_following(self):
        original = self.install / 'bin/codex'; original.rename(self.root / 'outside-codex')
        original.symlink_to(self.root / 'outside-codex')
        with self.assertRaises(BoundaryError):
            self.stage()
        self.assertFalse(self.target.exists())
        original.unlink(); original.write_bytes(self.data['codex']); original.chmod(0o500)
        alias = self.root / 'controller-alias'; alias.symlink_to(self.parent, target_is_directory=True)
        with self.assertRaises(BoundaryError):
            self.stage(target=alias / 'runtime')
        self.assertFalse(self.target.exists())

    def test_intermediate_installation_symlink_is_rejected(self):
        binary_dir = self.install / 'bin'; moved = self.root / 'moved-bin'; binary_dir.rename(moved)
        binary_dir.symlink_to(moved, target_is_directory=True)
        with self.assertRaises(BoundaryError):
            self.stage()
        self.assertFalse(self.target.exists())

    def test_hardlinked_components_are_not_staged(self):
        source = self.install / 'bin/codex'
        os.link(source, self.root / 'second-link')
        with self.assertRaises(BoundaryError):
            self.stage()
        self.assertFalse(self.target.exists())

    def test_foreign_component_owner_is_refused_even_with_matching_bytes(self):
        original = runtime.os.fstat
        inode = (self.install / 'bin/codex').stat().st_ino
        def fstat(fd):
            info = original(fd)
            if info.st_ino == inode and stat.S_ISREG(info.st_mode):
                fields = {key: getattr(info, key) for key in dir(info) if key.startswith('st_')}
                fields['st_uid'] = 999_999
                return SimpleNamespace(**fields)
            return info
        with mock.patch.object(runtime.os, 'fstat', side_effect=fstat), self.assertRaises(BoundaryError):
            self.stage()
        self.assertFalse(self.target.exists())

    def test_nonregular_and_nonexecutable_components_are_refused(self):
        source = self.install / 'bin/codex'
        source.unlink(); os.mkfifo(source, mode=0o700)
        with self.assertRaises(BoundaryError):
            self.stage()
        source.unlink(); source.write_bytes(self.data['codex']); source.chmod(0o400)
        with self.assertRaises(BoundaryError):
            self.stage()
        self.assertFalse(self.target.exists())

    def test_writable_or_privileged_source_modes_are_refused(self):
        source = self.install / 'bin/codex'
        for mode in (0o522, 0o570, 0o4500, 0o2500):
            source.chmod(mode)
            with self.subTest(mode=mode), self.assertRaises(BoundaryError):
                self.stage()
            self.assertFalse(self.target.exists())

    def test_writable_install_directory_and_nonprivate_destination_parent_are_refused(self):
        self.install.chmod(0o722)
        with self.assertRaises(BoundaryError):
            self.stage()
        self.install.chmod(0o700); self.parent.chmod(0o755)
        with self.assertRaises(BoundaryError):
            self.stage()
        self.assertFalse(self.target.exists())

    def test_a_private_install_below_a_writable_ancestor_is_still_refused(self):
        public = self.root / 'public'; public.mkdir(mode=0o700)
        moved = public / 'installation'; self.install.rename(moved)
        public.chmod(0o777)
        with self.assertRaises(BoundaryError):
            self.stage(installation=moved)
        self.assertFalse(self.target.exists())

    def test_overlapping_or_relative_paths_cannot_modify_the_installation(self):
        cases = ({'target': self.install / 'runtime'}, {'target': self.root},
                 {'installation': Path('relative')}, {'target': Path('relative')})
        for changes in cases:
            with self.subTest(changes=list(changes)), self.assertRaises(BoundaryError):
                self.stage(**changes)
        self.assertFalse((self.install / 'runtime').exists())

    def test_digest_and_size_mismatches_are_not_accepted_as_version_evidence(self):
        source = self.install / 'bin/codex'
        source.chmod(0o700); source.write_bytes(self.data['codex'][:-1] + b'X'); source.chmod(0o500)
        with self.assertRaises(BoundaryError):
            self.stage()
        self.assertFalse(self.target.exists())
        source.chmod(0o700); source.write_bytes(self.data['codex'] + b'X'); source.chmod(0o500)
        with self.assertRaises(BoundaryError):
            self.stage()
        self.assertFalse(self.target.exists())

    def test_elf_format_and_architecture_are_checked_even_when_hashes_match(self):
        source = self.install / 'bin/codex'
        for index, value in ((0, 0), (4, 1), (5, 2), (16, 1), (18, 1), (20, 2), (52, 0)):
            data = bytearray(self.data['codex']); data[index] = value
            source.chmod(0o700); source.write_bytes(data); source.chmod(0o500)
            changed = replace(self.manifest, artifacts=(replace(self.manifest.artifacts[0],
                sha256=hashlib.sha256(data).hexdigest()), *self.manifest.artifacts[1:]))
            changed_policy = policy(changed.identity)
            with self.subTest(index=index), self.assertRaises(BoundaryError):
                self.stage(manifest=changed, profile=changed_policy, envelope=envelope(changed_policy))
            self.assertFalse(self.target.exists())

    def test_partial_writes_preserve_exact_content_without_retries_of_staging(self):
        original = runtime.os.write
        def short(fd, data):
            return original(fd, data[:3])
        with mock.patch.object(runtime.os, 'write', side_effect=short):
            receipt = self.stage()
        receipt.require(self.manifest, self.profile, self.envelope)
        for role, relative in runtime.OUTPUTS.items():
            self.assertEqual((self.target / relative).read_bytes(), self.data[role])

    def test_metadata_change_during_copy_refuses_otherwise_matching_bytes(self):
        original = runtime.os.read
        changed = False
        def read(fd, size):
            nonlocal changed
            value = original(fd, size)
            if value and not changed:
                changed = True
                source = self.install / 'bin/codex-resources/bwrap'
                info = source.stat()
                os.utime(source, ns=(info.st_atime_ns, info.st_mtime_ns + 10_000))
            return value
        with mock.patch.object(runtime.os, 'read', side_effect=read), self.assertRaises(BoundaryError):
            self.stage()
        self.assertFalse(self.target.exists())

    def test_deadline_and_write_failure_clean_only_the_new_owned_bundle(self):
        for patcher in (mock.patch.object(runtime.time, 'monotonic', side_effect=[0., 31.]),
                        mock.patch.object(runtime.os, 'write', side_effect=OSError('PRIVATE_PATH'))):
            with patcher, self.assertRaises(BoundaryError) as refused:
                self.stage()
            self.assertNotIn('PRIVATE_', str(refused.exception))
            self.assertFalse(self.target.exists())

    def test_interrupt_cleans_the_owned_partial_bundle_and_is_not_swallowed(self):
        with mock.patch.object(runtime.os, 'write', side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            self.stage()
        self.assertFalse(self.target.exists())

    def test_zero_progress_write_fails_instead_of_looping_or_publishing(self):
        with mock.patch.object(runtime.os, 'write', return_value=0), self.assertRaises(BoundaryError):
            self.stage()
        self.assertFalse(self.target.exists())

    def test_replaced_resource_directory_is_not_recursively_deleted_on_failure(self):
        original = runtime.os.write
        replaced = False
        def write(fd, data):
            nonlocal replaced
            if not replaced:
                replaced = True
                resources = self.target / 'codex-resources'
                resources.rename(self.target / 'held-resources')
                resources.mkdir(mode=0o700)
                (resources / 'unrelated').write_bytes(b'KEEP')
                raise OSError('PRIVATE_PATH')
            return original(fd, data)
        with mock.patch.object(runtime.os, 'write', side_effect=write), self.assertRaises(BoundaryError) as refused:
            self.stage()
        self.assertIn('owned cleanup required', str(refused.exception))
        self.assertEqual((self.target / 'codex-resources/unrelated').read_bytes(), b'KEEP')

    def test_replaced_bundle_directory_is_not_removed_on_failure(self):
        def write(fd, data):
            self.target.rename(self.parent / 'held-runtime')
            self.target.mkdir(mode=0o700)
            (self.target / 'unrelated').write_bytes(b'KEEP')
            raise OSError('PRIVATE_PATH')
        with mock.patch.object(runtime.os, 'write', side_effect=write), self.assertRaises(BoundaryError) as refused:
            self.stage()
        self.assertIn('owned cleanup required', str(refused.exception))
        self.assertEqual((self.target / 'unrelated').read_bytes(), b'KEEP')

    def test_receipt_cannot_be_reused_for_another_attempt_policy_or_artifact(self):
        receipt = self.stage()
        for bad in (replace(receipt, envelope_digest='f' * 64), replace(receipt, policy_digest='f' * 64),
                    replace(receipt, manifest_digest='f' * 64), replace(receipt, artifacts=receipt.artifacts[:-1])):
            with self.assertRaises(BoundaryError):
                bad.require(self.manifest, self.profile, self.envelope)
        with self.assertRaises(BoundaryError):
            receipt.require(self.manifest, self.profile, replace(self.envelope, attempt_id='9' * 32))

    def test_successful_staging_grants_no_native_execution_authority(self):
        receipt = self.stage()
        with mock.patch.object(subprocess, 'Popen') as process, self.assertRaises(BoundaryError):
            NativeCodexAdapter().execute(receipt=receipt)
        process.assert_not_called()
        self.assertFalse(hasattr(receipt, 'native_execution_enabled'))


if __name__ == '__main__':
    unittest.main()
