"""Cross-component counterexamples from the PR #2–#13 review.

No native container, credential, cgroup write, network or real agent execution.
Kernel-cgroup observations below are recorded, never laptop acceptance.
"""
import base64
import copy
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import tomllib
from types import SimpleNamespace
import unittest
from unittest import mock
import urllib.parse

from loopn.store import encode
from loopn.engineering.cgroups import CgroupPolicy, CgroupRegistry, KernelCgroups, parse_events, _cgfs
from loopn.engineering.checkout import CheckoutContract, ReviewedCheckoutObserver
from loopn.engineering.collector import GitHubCICollector
from loopn.engineering.contracts import BoundaryError, NativeCodexAdapter
from loopn.engineering.github import GitHubClient, Response
from loopn.engineering.native_policy import CodexClientPolicy, WorkerIdentityPolicy
from loopn.engineering.podman import PodmanBackend
from loopn.engineering.source import GitHubSourceReader
from loopn.engineering.verification import VerificationProfile
from loopn.engineering.verifier import WorkerVerification, require_worker_verification
from loopn.engineering.worker import WorkerBinding, WorkerService
from loopn.engineering.worker_daemon import decode_setup, main as daemon_main
from loopn.engineering.worker_process import (BLOCKED_EXEC, DEADLINE_GUARD, PodmanProcessPolicy,
                                              WorkerPodmanTransport, require_job_arguments)
from loopn.engineering.workspace import FrozenTree, SourceFile, git_hash
from test_collector import CITransport
from test_engineering import envelope
from test_pipeline import PipelineFixture
from test_publication import profile
from test_worker import WorkerFixture


class RecordedCgroups:
    simulated = True

    def __init__(self, policy):
        self.policy, self.pins, self.live, self.kills = policy, {}, {}, []
        self.boot = 'b' * 64
        self.fail_create = False
        self.before_kill = None

    def create(self, ident, plan):
        pin = {'boot': self.boot, 'device': 1, 'inode': len(self.pins) + 1}
        self.pins[ident] = copy.deepcopy(pin); self.live[ident] = False
        if self.fail_create: raise BoundaryError('recorded interrupted scope creation')
        return pin

    def check(self, ident, pin):
        if self.pins.get(ident) != pin or pin['boot'] != self.boot:
            raise BoundaryError('recorded scope replaced or old boot')

    def empty(self, ident, pin):
        self.check(ident, pin)
        return not self.live[ident]

    def kill(self, ident, pin):
        self.check(ident, pin)
        if self.before_kill: self.before_kill(ident)
        self.kills.append(ident); self.live[ident] = False

    def attach(self, ident, pin, process):
        self.check(ident, pin); self.live[ident] = True


class CgroupIntegrationTests(WorkerFixture):
    def setUp(self):
        binding = WorkerBinding('/run/loopn-fixture/worker.sock', 1101, 1102)
        self.cgroup_policy = CgroupPolicy('/sys/fs/cgroup/loopn-worker.service/jobs', binding.identity)
        with mock.patch('test_worker.profile', return_value=replace(profile(), cgroup_policy_digest=self.cgroup_policy.identity)):
            super().setUp()
        self.driver = RecordedCgroups(self.cgroup_policy)
        self.scopes = CgroupRegistry(self.ledger, self.driver)
        self.service = WorkerService(self.ledger, (self.profile,), self.policy, PodmanBackend(self.remote),
            binding=self.binding, generation=1, clock=lambda: self.now[0], scopes=self.scopes)
        self.channel.service = self.service
        self.verifier = WorkerVerification(self.jobs)
        self.remote.immediate_exit = True

    def test_container_absence_cannot_close_until_owned_subtree_is_drained_and_fenced(self):
        ident, _, _ = self.staged(); self.jobs.create(ident); self.jobs.start(ident)
        self.driver.live[ident] = True  # leader exited, recorded descendant remains
        self.driver.before_kill = lambda job: self.assertEqual(
            self.ledger.db.execute('SELECT state FROM worker_scopes WHERE job_id=?', (job,)).fetchone()[0], 'SEALED')
        receipt = self.jobs.cleanup(ident)
        self.assertTrue(receipt.simulated); self.assertEqual(self.driver.kills, [ident])
        self.assertEqual(self.jobs.status(ident)['state'], 'CLOSED')
        self.assertEqual(self.c.db.execute('SELECT COUNT(*) FROM m2_job_stops').fetchone()[0], 1)
        calls = len(self.remote.calls); self.jobs.cleanup(ident)
        self.assertEqual(len(self.remote.calls), calls)

    def test_boot_or_inode_replacement_holds_slot_and_does_not_signal_foreign_scope(self):
        ident, _, _ = self.staged(); self.jobs.create(ident)
        self.driver.pins[ident]['inode'] += 1
        with self.assertRaises(BoundaryError): self.jobs.cleanup(ident)
        self.assertNotEqual(self.jobs.status(ident)['state'], 'CLOSED')
        self.assertEqual(self.driver.kills, [])
        self.assertEqual(self.c.db.execute('SELECT COUNT(*) FROM m2_job_stops').fetchone()[0], 0)

    def test_incomplete_scope_creation_cannot_be_adopted_or_dispatched_again(self):
        ident, plan, _ = self.staged(); self.driver.fail_create = True
        with self.assertRaises(BoundaryError): self.jobs.create(ident)
        with self.assertRaises(BoundaryError): self.scopes.reserve(ident, plan)
        self.assertFalse(any(call[1] == 'create' for call in self.remote.calls))

    def test_fenced_scope_cannot_attach_another_child_and_next_ordinal_gets_new_scope(self):
        ident, plan, _ = self.staged(); self.jobs.create(ident); self.jobs.start(ident); self.jobs.cleanup(ident)
        with self.assertRaises(BoundaryError): self.scopes.attach(ident, plan, object())
        next_id, next_plan, deadline = self.prepared(1)
        self.backend.handoff(next_id, next_plan, self.candidate.frozen, deadline=deadline)
        self.jobs.create(next_id)
        self.assertNotEqual(next_id, ident)

    def test_independent_receipt_requires_every_cgroup_stop_proof(self):
        for _ in range(3): progress = self.verifier.advance(self.candidate, self.profile, self.policy)
        self.assertEqual(progress.state, 'READY')
        require_worker_verification(self.journal, self.candidate, self.profile, progress.receipt)
        self.c.db.execute('DELETE FROM m2_job_stops WHERE job_id=(SELECT id FROM m2_jobs WHERE ordinal=1)')
        with self.assertRaises(BoundaryError): require_worker_verification(self.journal, self.candidate, self.profile, progress.receipt)

    def test_never_dispatched_cancellation_needs_no_kernel_signal(self):
        ident, _, _ = self.prepared(); self.c.cancel(self.task); self.jobs.cleanup(ident)
        self.journal.settle_simulated_cancel(self.env)
        self.assertEqual(self.driver.kills, [])
        self.assertFalse(any(call[1] in ('create', 'start', 'kill', 'rm') for call in self.remote.calls))

    def test_worker_job_budget_cannot_outlive_phase_authorization(self):
        self.c.db.execute('UPDATE phases SET authorized_until=? WHERE id=?', (self.now[0] + 3, self.phase))
        _, _, deadline = self.prepared()
        self.assertEqual(deadline, self.now[0] + 3)

    def test_low_level_io_refuses_a_valid_recipe_for_a_different_subject_or_container(self):
        from loopn.store import encode
        ident, plan, _ = self.staged()
        row = {'plan': encode(plan.document), 'container_id': None}
        require_job_arguments(ident, plan, plan.create_arguments(ident), row)
        changed = tuple('--pids-limit=129' if a == '--pids-limit=128' else a for a in plan.create_arguments(ident))
        with self.assertRaises(BoundaryError): require_job_arguments(ident, plan, changed, row)
        with self.assertRaises(BoundaryError): require_job_arguments(ident, plan, ('container', 'start', 'a' * 64), row)
        row['container_id'] = 'b' * 64
        require_job_arguments(ident, plan, ('container', 'rm', 'b' * 64), row)
        with self.assertRaises(BoundaryError): require_job_arguments(ident, plan, ('container', 'rm', 'a' * 64), row)


class ReviewRegressionTests(PipelineFixture):
    def test_cancelled_pipeline_drains_running_job_without_current_launch_authority(self):
        self.remote.immediate_exit = False
        self.assertEqual(self.advance().state, 'WAITING')
        self.c.cancel(self.task)
        self.assertEqual(self.advance().state, 'CANCELLED')
        self.assertEqual([c[1] for c in self.remote.calls].count('kill'), 1)
        self.assertEqual(self.github.publication.writes, [])

    def test_policy_revocation_stops_owned_work_and_retains_reconciliation_slot(self):
        self.remote.immediate_exit = False; self.advance()
        self.c.change_policy(self.project, {'reviewed replacement': True})
        self.assertEqual(self.advance().state, 'RECONCILIATION_REQUIRED')
        self.assertEqual([c[1] for c in self.remote.calls].count('kill'), 1)
        self.assertEqual(self.c.db.execute('SELECT COUNT(*) FROM m2_slot').fetchone()[0], 1)

    def test_unexpected_collector_failure_invalidates_previous_ready_receipt(self):
        for _ in range(3): self.advance()
        self.assertIsNotNone(self.journal.current_readiness(self.env, self.profile))
        with mock.patch.object(self.collector, 'collect', side_effect=ValueError('recorded malformed provider shape')):
            with self.assertRaises(ValueError): self.advance()
        self.assertIsNone(self.journal.current_readiness(self.env, self.profile))
        self.assertEqual(self.c.read('tasks')[0]['state'], 'ACTIVE')


class NativePolicyTests(unittest.TestCase):
    def test_a_relabelled_recorded_driver_cannot_become_native_cleanup_authority(self):
        policy = CgroupPolicy('/sys/fs/cgroup/worker.service/jobs', 'a' * 64)
        driver = RecordedCgroups(policy); driver.simulated = False
        with self.assertRaises(BoundaryError): CgroupRegistry(None, driver)

    def test_native_plan_uses_read_denial_chatgpt_only_and_no_ambient_command_environment(self):
        policy = CodexClientPolicy('a' * 64, 'b' * 64, 'c' * 64, 'sha256:' + 'd' * 64)
        p = replace(profile(), runtime_bundle_digest=policy.runtime_digest,
                    worker_binding_digest=policy.worker_binding_digest, codex_policy_digest=policy.identity)
        env = replace(envelope(), policy_digest=p.identity)
        tree = FrozenTree((SourceFile('src/main.py', b'fixture\n'),))
        invocation = policy.invocation(env, p, tree, prompt='private synthetic prompt')
        argv = invocation.argv
        self.assertNotIn('--sandbox', argv); self.assertIn('--strict-config', argv); self.assertIn('--ephemeral', argv)
        settings = tomllib.loads('\n'.join(argv[i + 1] for i, value in enumerate(argv) if value == '-c'))
        self.assertEqual(settings['forced_login_method'], 'chatgpt')
        self.assertEqual(settings['permissions']['loopn_m2']['filesystem']['/client'], 'deny')
        self.assertFalse(settings['permissions']['loopn_m2']['network']['enabled'])
        self.assertEqual(settings['shell_environment_policy']['inherit'], 'none')
        self.assertNotIn('CODEX_HOME', settings['shell_environment_policy']['set'])
        self.assertNotIn('private synthetic prompt', repr(invocation))
        with self.assertRaises(BoundaryError): NativeCodexAdapter().execute(env, invocation=invocation, approved=True)
        for path in ('.codex/config.toml', '.agents/skills/x', '.mcp.json'):
            with self.assertRaises(BoundaryError):
                policy.invocation(env, p, FrozenTree((SourceFile(path, b'fixture'),)), prompt='fixture')

    def test_auth_preflight_reads_only_metadata_and_refuses_dotenv_or_foreign_overrides(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as name:
            root = Path(name); auth = root / 'auth.json'; auth.write_bytes(b'not a credential'); auth.chmod(0o600)
            policy = CodexClientPolicy('a' * 64, 'b' * 64, 'c' * 64, 'sha256:' + 'd' * 64)
            with mock.patch('builtins.open', side_effect=AssertionError('never read auth contents')):
                policy.require_auth_metadata(root)
                (root / '.env').touch()
                with self.assertRaises(BoundaryError): policy.require_auth_metadata(root)

    def test_worker_identity_checks_saved_ids_groups_and_capabilities_without_account_lookup(self):
        binding = WorkerBinding('/run/loopn/worker.sock', 1101, 1102)
        identity = WorkerIdentityPolicy(binding, 1102, (1200,))
        status = b'CapEff:\t0000000000000000\nCapPrm:\t0000000000000000\nCapAmb:\t0000000000000000\n'
        with mock.patch('os.getresuid', return_value=(1102,) * 3), mock.patch('os.getresgid', return_value=(1102,) * 3), \
             mock.patch('os.getgroups', return_value=[1102, 1200]), mock.patch('builtins.open', return_value=io.BytesIO(status)):
            identity.require_current()
        with mock.patch('os.getresuid', return_value=(1102, 0, 1102)):
            with self.assertRaises(BoundaryError): identity.require_current()
        with self.assertRaises(BoundaryError): WorkerIdentityPolicy(binding, 0)

    def test_watchdog_and_blocked_launcher_compile_but_native_io_is_still_closed(self):
        compile(BLOCKED_EXEC, '<reviewed launcher>', 'exec'); compile(DEADLINE_GUARD, '<reviewed watchdog>', 'exec')
        binding = WorkerBinding('/run/loopn/worker.sock', 1101, 1102)
        process = WorkerPodmanTransport(PodmanProcessPolicy(binding, 'a' * 64, '/home/worker', '/run/user/1102'))
        kernel = KernelCgroups(CgroupPolicy('/sys/fs/cgroup/worker.service/jobs', binding.identity))
        with mock.patch('subprocess.Popen', side_effect=AssertionError('no native process')), \
             mock.patch('os.open', side_effect=AssertionError('no kernel write')):
            for action in (lambda: process.request_for_job('a' * 32, None, ('container', 'start', 'a' * 64)),
                           lambda: process._guard('a' * 32, None, 1), lambda: kernel.create('a' * 32, None),
                           lambda: kernel.kill('a' * 32, {})):
                with self.assertRaises(BoundaryError): action()

    def test_cgroup_evidence_requires_kernel_mount_and_explicit_populated_state(self):
        with tempfile.TemporaryFile() as file:
            with self.assertRaises(BoundaryError): _cgfs(file.fileno())
        self.assertTrue(parse_events(b'populated 0\nfrozen 0\n'))
        self.assertFalse(parse_events(b'populated 1\nfrozen 0\n'))
        for raw in (b'', b'populated 0\npopulated 0\n', b'frozen 0\n', b'populated true\n'):
            with self.assertRaises(BoundaryError): parse_events(raw)


class LauncherProtocolTests(unittest.TestCase):
    def guard(self, value, *, populated=b'populated 0\n', wall=(100, 100), boot=(10, 10)):
        # Execute only the fixed trusted helper text with recorded modules.
        # No subprocess, actual clock change, descriptor or kernel signal.
        fake_os = SimpleNamespace(write=mock.Mock(return_value=1), close=mock.Mock(), lseek=mock.Mock(),
                                  read=mock.Mock(side_effect=[value, populated]))
        fake_time = SimpleNamespace(time=mock.Mock(side_effect=wall), CLOCK_BOOTTIME=7,
                                    clock_gettime=mock.Mock(side_effect=boot))
        fake_select = SimpleNamespace(select=mock.Mock(return_value=([13], [], [])))
        modules = {'os': fake_os, 'time': fake_time, 'select': fake_select,
                   'sys': SimpleNamespace(argv=['guard', '11', '12', '13', '14', '200'])}
        with mock.patch.dict('sys.modules', modules): exec(DEADLINE_GUARD, {})
        return fake_os, fake_select

    def test_parent_eof_or_unclean_fence_kills_only_the_pinned_owned_scope(self):
        for value, populated in ((b'', b'populated 0\n'), (b'D', b'populated 1\n'), (b'X', b'populated 0\n')):
            fake, _ = self.guard(value, populated=populated)
            self.assertEqual(fake.write.call_args_list, [mock.call(14, b'R'), mock.call(12, b'1\n')])

    def test_clean_fence_is_accepted_only_after_aggregated_kernel_empty_observation(self):
        fake, _ = self.guard(b'D')
        fake.lseek.assert_called_once_with(11, 0, 0)
        self.assertEqual(fake.write.call_args_list, [mock.call(14, b'R')])

    def test_deadline_sleep_and_backwards_wall_clock_fail_closed_without_waiting(self):
        for wall, boot in (((100, 201), (10, 111)), ((100, 120), (10, 160)), ((100, 90), (10, 10))):
            fake, selector = self.guard(b'', wall=wall, boot=boot)
            selector.select.assert_not_called()
            self.assertEqual(fake.write.call_args_list[-1], mock.call(12, b'1\n'))

    def test_trusted_child_self_places_and_acknowledges_before_release_or_exec(self):
        for release in (b'R', b''):
            fake = SimpleNamespace(close=mock.Mock(), set_inheritable=mock.Mock(), write=mock.Mock(return_value=2),
                read=mock.Mock(return_value=release), _exit=mock.Mock(side_effect=SystemExit(125)),
                execve=mock.Mock(), environ={'HOME': 'synthetic'})
            modules = {'os': fake, 'sys': SimpleNamespace(argv=['launch', '11', '12', '13', '14', '15', 'container', 'start'])}
            with mock.patch.dict('sys.modules', modules):
                if release: exec(BLOCKED_EXEC, {})
                else:
                    with self.assertRaises(SystemExit): exec(BLOCKED_EXEC, {})
            self.assertEqual(fake.write.call_args_list, [mock.call(14, b'0\n'), mock.call(15, b'A')])
            fake.close.assert_any_call(14); fake.close.assert_any_call(15)
            if release: fake.execve.assert_called_once_with('/proc/self/fd/12', ['podman', 'container', 'start'], {'HOME': 'synthetic'})
            else: fake.execve.assert_not_called()


class NativeSetupTests(unittest.TestCase):
    def setup_document(self):
        binding = WorkerBinding('/run/loopn-worker/worker.sock', 1101, 1102)
        identity = WorkerIdentityPolicy(binding, 1102)
        cg = CgroupPolicy('/sys/fs/cgroup/system.slice/loopn-worker.service/jobs', binding.identity)
        from loopn.engineering.podman import OfflineJobPolicy
        jobs = OfflineJobPolicy('/var/lib/loopn-worker/jobs')
        process = PodmanProcessPolicy(binding, 'a' * 64, '/var/lib/loopn-worker', '/run/user/1102',
                                      cg.identity, 'b' * 64, identity.identity,
                                      tuple((path, 'c' * 64) for path in ('/usr/bin/conmon', '/usr/bin/crun',
                                                                        '/usr/bin/newuidmap', '/usr/bin/newgidmap')))
        p = replace(profile(), job_policy_digest=jobs.identity, worker_binding_digest=binding.identity,
                    worker_process_digest=process.identity, cgroup_policy_digest=cg.identity)
        return {'schema': 'loopn.native-worker.v1', 'binding': binding.__dict__,
                'identity': {'primary_gid': 1102, 'supplementary_gids': []}, 'job_policy': jobs.__dict__,
                'cgroup_root': cg.root, 'process': {k: v for k, v in process.__dict__.items() if k != 'binding'},
                'generation': 1, 'repositories': [p.document]}

    def test_local_setup_binds_identity_limits_process_and_profile_without_an_enable_flag(self):
        from loopn.store import encode
        doc = self.setup_document()
        result = decode_setup(encode(doc).encode())
        self.assertEqual(result[4].identity, result[5][0].worker_process_digest)
        variants = []
        for key, value in (('enable', True), ('generation', True), ('identity', {'primary_gid': 0, 'supplementary_gids': []})):
            changed = copy.deepcopy(doc); changed[key] = value; variants.append(changed)
        changed = copy.deepcopy(doc); changed['process']['binary_sha256'] = 'c' * 64; variants.append(changed)
        changed = copy.deepcopy(doc); changed['repositories'][0]['automatic_merge'] = True; variants.append(changed)
        for value in variants:
            with self.assertRaises(BoundaryError): decode_setup(encode(value).encode())

    def test_daemon_entry_is_closed_before_config_ledger_listener_or_kernel_io(self):
        with mock.patch('loopn.engineering.worker_daemon.load_setup', side_effect=AssertionError('no private config read')), \
             mock.patch('builtins.print'):
            self.assertEqual(daemon_main(['--config', '/never-read/private-policy.json']), 2)

    def test_native_container_configuration_is_exact_and_has_no_ambient_hook_override(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as directory:
            root = Path(directory); (root / '.loopn-policy').mkdir(mode=0o700)
            binding = WorkerBinding('/run/loopn/worker.sock', 1101, 1102)
            process = PodmanProcessPolicy(binding, 'a' * 64, str(root), '/run/user/1102', 'b' * 64, 'c' * 64, 'd' * 64)
            for name, data in process.configuration.items():
                path = root / '.loopn-policy' / name; path.write_bytes(data); path.chmod(0o400)
            process.require_configuration()
            self.assertIn(b'hooks_dir=[]', process.configuration['containers.conf'])
            config = root / '.loopn-policy/containers.conf'; config.chmod(0o600); config.write_bytes(b'[engine]\nremote=true\n'); config.chmod(0o400)
            with self.assertRaises(BoundaryError): process.require_configuration()

    def test_reviewed_helper_hashes_and_privileges_are_checked_before_launch(self):
        import hashlib
        process = decode_setup(encode(self.setup_document()).encode())[4]
        pins = tuple((path, hashlib.sha256(b'fixture').hexdigest()) for path, _ in process.helper_pins)
        process = replace(process, helper_pins=pins)
        def metadata(fd):
            mapping = fd in (22, 23)
            return SimpleNamespace(st_mode=stat.S_IFREG | (0o4555 if mapping else 0o555), st_uid=0, st_gid=0, st_nlink=1,
                                   st_size=7, st_dev=1, st_ino=fd, st_mtime_ns=1, st_ctime_ns=1)
        with mock.patch('loopn.engineering.worker_process._directory', return_value=19), \
             mock.patch('os.open', side_effect=[20, 21, 22, 23]), mock.patch('os.close'), \
             mock.patch('os.fstat', side_effect=metadata), mock.patch('os.listxattr', return_value=[]), \
             mock.patch('os.read', side_effect=[b'fixture', b''] * 4), mock.patch('time.monotonic', return_value=0):
            process.require_helpers(1)
        with mock.patch('loopn.engineering.worker_process._directory', return_value=19), \
             mock.patch('os.open', return_value=20), mock.patch('os.close'), \
             mock.patch('os.fstat', side_effect=metadata), mock.patch('os.listxattr', return_value=[]), \
             mock.patch('os.read', side_effect=[b'drifted', b'']), mock.patch('time.monotonic', return_value=0):
            with self.assertRaises(BoundaryError): process.require_helpers(1)
        bad = (('/tmp/crun', 'b' * 64), *process.helper_pins[1:])
        with self.assertRaises(BoundaryError): replace(process, helper_pins=bad)
        self.assertNotEqual(process.identity, replace(process, helper_pins=tuple((p, 'd' * 64) for p, _ in pins)).identity)


class ContractTransport(CITransport):
    def __init__(self, contract):
        super().__init__()
        self.workflow = contract.workflow
        rule = replace(self.profile.ci.required[0], workflow_blob_sha=git_hash('blob', self.workflow))
        self.profile = replace(self.profile, ci=replace(self.profile.ci, required=(rule,)),
            verification=VerificationProfile(contract.commands, contract.image_id), checkout_contract_digest=contract.identity)
        self.content.update(content=base64.b64encode(self.workflow).decode(), sha=rule.workflow_blob_sha, size=len(self.workflow))
        self.jobs[0]['steps'] = [{'name': name, 'number': index + 2, 'status': 'completed', 'conclusion': 'success'}
                               for index, name in enumerate(contract.steps)]
        self.base_content = copy.deepcopy(self.content)

    def request(self, method, path, body=None):
        parsed = urllib.parse.urlsplit(path)
        if '/contents/' in parsed.path and urllib.parse.parse_qs(parsed.query).get('ref') == [self.revision.base_sha]:
            self.calls.append(path)
            return Response(200, copy.deepcopy(self.base_content))
        return super().request(method, path, body)


class TrustedCheckoutTests(unittest.TestCase):
    def setUp(self):
        self.contract = CheckoutContract('.github/workflows/verify.yml', 'd' * 40,
            'ghcr.io/fixture/verifier@sha256:' + 'b' * 64, 'sha256:' + 'a' * 64,
            (('/usr/bin/python3', '-m', 'unittest', 'discover', '-s', '/source/tests'),))
        self.remote = ContractTransport(self.contract)
        self.client = GitHubClient(self.remote.profile, self.remote)
        self.observer = ReviewedCheckoutObserver(self.client, self.contract)
        self.collector = GitHubCICollector(self.client, clock=lambda: 1000., checkout_observer=self.observer)

    def test_collector_derives_checkout_from_reviewed_bytes_both_parents_and_required_steps(self):
        snapshot = self.collector.collect(self.remote.revision, self.remote.branch)
        self.assertTrue(snapshot.runs[0].checkout_attested)
        self.assertTrue(snapshot.simulated)
        self.assertEqual(snapshot.runs[0].tested_sha, self.remote.revision.head_sha)
        self.assertTrue(any('ref=' + self.remote.revision.base_sha in call for call in self.remote.calls))

    def test_different_base_workflow_and_skipped_or_missing_bind_steps_never_attest(self):
        self.remote.base_content['content'] = base64.b64encode(b'different workflow').decode()
        with self.assertRaises(BoundaryError): self.collector.collect(self.remote.revision, self.remote.branch)
        self.remote.base_content = copy.deepcopy(self.remote.content)
        for key in ('status', 'conclusion'):
            original = self.remote.jobs[0]['steps'][1][key]
            self.remote.jobs[0]['steps'][1][key] = 'skipped'
            with self.assertRaises(BoundaryError): self.collector.collect(self.remote.revision, self.remote.branch)
            self.remote.jobs[0]['steps'][1][key] = original

    def test_no_paid_or_untrusted_workflow_is_installed_and_no_native_observer_is_enabled(self):
        raw = self.contract.workflow
        self.assertIn(b'persist-credentials: false', raw); self.assertIn(b'--network=none', raw)
        self.assertNotIn(b'pull_request_target', raw); self.assertNotIn(b'continue-on-error', raw)
        self.assertNotIn(b'${{ secrets.', raw)
        self.remote.simulated = False
        with self.assertRaises(BoundaryError): self.collector.collect(self.remote.revision, self.remote.branch)


class SourceIntakeTests(unittest.TestCase):
    def test_exact_read_only_intake_reconstructs_blob_modes_tree_and_current_base(self):
        p = profile(); tree = FrozenTree((SourceFile('src/main.py', b'fixture\n', 0o100755),))
        env = replace(envelope(), policy_digest=p.identity)
        file = tree.files[0]
        class SourceTransport:
            simulated = True
            def request(self, method, path, body=None):
                if method != 'GET': raise AssertionError('source intake wrote to GitHub')
                suffix = path.removeprefix('/repos/fixture/project')
                if suffix == '': data = {'id': p.repository_id, 'full_name': p.full_name}
                elif suffix.startswith('/git/ref/'): data = {'ref': 'refs/heads/trunk', 'object': {'sha': env.base_sha}}
                elif suffix.startswith('/git/commits/'): data = {'sha': env.base_sha, 'tree': {'sha': tree.tree_sha}}
                elif suffix.startswith('/git/trees/'): data = {'sha': tree.tree_sha, 'truncated': False, 'tree': [
                    {'path': file.path, 'mode': '100755', 'type': 'blob', 'sha': file.blob_sha, 'size': len(file.content)}]}
                elif suffix.startswith('/git/blobs/'): data = {'sha': file.blob_sha, 'size': len(file.content),
                    'encoding': 'base64', 'content': base64.b64encode(file.content).decode()}
                else: raise AssertionError('unexpected source endpoint')
                return Response(200, data)
        reader = GitHubSourceReader(GitHubClient(p, SourceTransport()))
        self.assertEqual(reader.read(env), tree)
        with self.assertRaises(BoundaryError): reader.read(replace(env, repository_id=102))


if __name__ == '__main__': unittest.main()
