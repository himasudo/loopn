"""Worker IPC/filesystem/fault tests. No container, source command or agent runs.

SO_PEERCRED tests use real same-UID socket pairs, not a separate laptop account.
The service backend records Podman replies; it never launches a process.
"""
import base64
import copy
from dataclasses import replace
import json
import os
from pathlib import Path
import socket
import struct
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

from loopn import Controller
from loopn.store import encode, fingerprint
from loopn.engineering.contracts import BoundaryError, Envelope, StopObservation
from loopn.engineering.handoff import (MAX_PACKET, SourceStore, decode_source, receipt_for, source_packet)
from loopn.engineering.journal import EngineeringJournal
from loopn.engineering.jobs import OwnedJobs
from loopn.engineering.podman import BackendError, JobPlan, OfflineJobPolicy, PodmanBackend, decode_plan
from loopn.engineering.verification import VerificationProfile
from loopn.engineering.worker import (FramedChannel, UnixWorkerTransport, WorkerBackend, WorkerBinding,
                                      WorkerLedger, WorkerService, WIRE_SCHEMA, peer_uid)
from loopn.engineering.worker import _socket_parent
from loopn.engineering.workspace import FrozenTree, SourceFile, freeze_candidate
from test_jobs import RecordedPodman
from test_publication import profile


class RecordedChannel:
    simulated = True

    def __init__(self, service):
        self.service, self.binding = service, service.binding
        self.calls, self.lose_after, self.mutate = [], None, None

    def request(self, document):
        # Serialize both directions: no dataclass/object reference crosses RPC.
        request = json.loads(encode(document))
        self.calls.append(request)
        value = self.service.dispatch(request)
        if self.lose_after == document['operation']:
            self.lose_after = None
            raise OSError('PRIVATE_SYNTHETIC_TRANSPORT_ERROR')
        value = json.loads(encode(value))
        return self.mutate(value) if self.mutate else value


class WorkerFixture(unittest.TestCase):
    def setUp(self):
        # Runtime custody rejects world-writable ancestors, including /tmp.
        self.temp = tempfile.TemporaryDirectory(prefix='loopn-worker-fixture-', dir=Path.home())
        self.root = Path(self.temp.name); self.now = [1000.]
        (self.root / 'jobs').mkdir(mode=0o700)
        self.policy = OfflineJobPolicy(str(self.root / 'jobs'))
        self.binding = WorkerBinding('/run/loopn-fixture/worker.sock', 1101, 1102)
        self.profile = replace(profile(), job_policy_digest=self.policy.identity, worker_binding_digest=self.binding.identity,
            verification=VerificationProfile((('/usr/bin/python3', '-c', 'print(1)'),
                                              ('/usr/bin/python3', '-c', 'print(2)')), 'sha256:' + 'a' * 64))
        self.c = Controller(self.root / 'controller.sqlite', clock=lambda: self.now[0])
        self.journal = EngineeringJournal(self.c)
        self.project = self.c.project('Reusable fixture', self.profile.repository_id, self.profile.document)
        self.phase = self.c.phase(self.project, 1, {'scope': {'paths': ['src/**'], 'network': 'none'},
            'limits': {'max_attempts': 1, 'runtime_seconds': 60}, 'tasks': [
                {'id': 'change', 'kind': 'code', 'depends_on': [], 'acceptance': 'bounded fixture'}]})
        self.c.decide(self.c.request_approval(self.phase, 'owner'), 'owner', grant=True)
        self.task = self.c.read('tasks')[0]['id']
        self.env = self.journal.reserve_simulated(self.task, self.profile, base_sha='6' * 40)
        self.baseline = FrozenTree((SourceFile('src/main.py', b'value = 1\n'),))
        source = self.baseline.export(self.root / 'candidate')
        (source / 'src/main.py').write_bytes(b'value = 2\n')
        self.candidate = freeze_candidate(source, envelope=self.env, baseline=self.baseline,
            policy=self.profile.paths, stopped=StopObservation(self.env.attempt_id, self.env.generation, True))
        self.remote = RecordedPodman()
        self.ledger = WorkerLedger(self.root / 'worker.sqlite')
        self.service = WorkerService(self.ledger, (self.profile,), self.policy, PodmanBackend(self.remote),
                                     binding=self.binding, generation=self.c.generation, clock=lambda: self.now[0])
        self.channel = RecordedChannel(self.service)
        self.backend = WorkerBackend(self.channel)
        self.jobs = OwnedJobs(self.journal, self.backend)

    def tearDown(self):
        self.ledger.close(); self.c.close()
        # Fixtures own every path. Native recovery never recursively deletes
        # an uncertain tree; this only makes our temporary fixture removable.
        for directory, dirs, files in os.walk(self.root):
            os.chmod(directory, 0o700)
        self.temp.cleanup()

    def prepared(self, ordinal=0):
        ident = self.jobs.prepare(self.candidate, self.profile, self.policy, ordinal=ordinal)
        row = self.c.db.execute('SELECT * FROM m2_jobs WHERE id=?', (ident,)).fetchone()
        plan = decode_plan(row['document'])
        return ident, plan, row['deadline']

    def staged(self):
        ident, plan, deadline = self.prepared()
        self.backend.handoff(ident, plan, self.candidate.frozen, deadline=deadline)
        return ident, plan, deadline

    def request(self, kind, *, ident=None, plan=None, deadline=None, cid=None, operation=None, source=None):
        if ident is None: ident, plan, deadline = self.prepared()
        return {'schema': WIRE_SCHEMA, 'id': operation or 'd' * 32, 'job': ident, 'operation': kind,
                'plan': plan.document, 'container_id': cid, 'deadline': deadline, 'source': source}


class SourceHandoffTests(WorkerFixture):
    def test_worker_import_is_exact_detached_readonly_and_reusable(self):
        ident, plan, deadline = self.prepared()
        receipt = self.backend.handoff(ident, plan, self.candidate.frozen, deadline=deadline)
        self.assertEqual(receipt, receipt_for(plan, self.candidate.frozen))
        source = Path(plan.source)
        self.assertEqual((source / 'src/main.py').read_bytes(), b'value = 2\n')
        self.assertEqual(source.stat().st_mode & 0o777, 0o500)
        self.assertEqual((source / 'src/main.py').stat().st_mode & 0o777, 0o400)
        self.assertFalse((source / '.git').exists())
        self.assertEqual(self.backend.source(ident, plan, deadline=deadline), receipt)
        self.assertEqual(SourceStore(self.policy).stage(plan, self.candidate.frozen), receipt)

    def test_packet_digest_mode_and_content_are_all_bound(self):
        tree = self.candidate.frozen
        self.assertEqual(decode_source(source_packet(tree)), tree)
        for change in ({'tree': 'e' * 40}, {'schema': 'other'}, {'extra': True}, {'files': {}}):
            with self.subTest(change=change), self.assertRaises(BoundaryError):
                decode_source({**source_packet(tree), **change})
        for item in ({'mode': True}, {'mode': 0o120000}, {'content': '!!'}, {'path': '../private'},
                     {'path': '.git/config'}, {'path': 'auth.json'},
                     {'content': base64.b64encode(b'\0').decode()}):
            value = source_packet(tree); value['files'][0].update(item)
            with self.subTest(item=item), self.assertRaises(BoundaryError): decode_source(value)

    def test_binary_secret_and_oversized_source_are_rejected_before_import(self):
        value = source_packet(self.candidate.frozen)
        for content in (b'\xff', b'sk-' + b'a' * 40, b'a' * (1024 * 1024 + 1)):
            value['files'][0]['content'] = base64.b64encode(content).decode()
            with self.assertRaises(BoundaryError): decode_source(value)
        self.assertEqual(list((self.root / 'jobs').iterdir()), [])

    def test_case_and_file_directory_collisions_are_rejected(self):
        value = source_packet(self.candidate.frozen)
        for path in ('SRC/MAIN.PY', 'src/main.py/child'):
            value['files'] = source_packet(self.candidate.frozen)['files'] * 1
            value['files'].append({**value['files'][0], 'path': path})
            with self.assertRaises(BoundaryError): decode_source(value)

    def test_tree_order_and_executable_modes_survive_handoff(self):
        ident, plan, _ = self.prepared()
        tree = FrozenTree((SourceFile('z', b'last\n'), SourceFile('a.b', b'flat\n'),
                           SourceFile('a/nested', b'#!/bin/false\n', 0o100755)))
        plan = replace(plan, tree_sha=tree.tree_sha)
        receipt = SourceStore(self.policy).stage(plan, tree)
        receipt.require(plan, tree)
        self.assertEqual(Path(plan.source, 'a/nested').stat().st_mode & 0o777, 0o500)

    def test_partial_import_is_never_overwritten_or_adopted(self):
        _, plan, _ = self.prepared()
        target = self.root / 'jobs' / self.env.attempt_id
        target.mkdir(mode=0o700); (target / 'source').mkdir(mode=0o700)
        with self.assertRaises(BoundaryError): SourceStore(self.policy).stage(plan, self.candidate.frozen)
        self.assertFalse((target / 'handoff.json').exists())

    def test_symlink_attempt_and_symlink_root_are_not_followed(self):
        _, plan, _ = self.prepared()
        (self.root / 'outside').mkdir(mode=0o700)
        (self.root / 'jobs' / self.env.attempt_id).symlink_to(self.root / 'outside', target_is_directory=True)
        with self.assertRaises(BoundaryError): SourceStore(self.policy).stage(plan, self.candidate.frozen)
        self.assertEqual(list((self.root / 'outside').iterdir()), [])
        (self.root / 'alias').symlink_to(self.root / 'jobs', target_is_directory=True)
        unsafe = replace(self.policy, jobs_root=str(self.root / 'alias'))
        with self.assertRaises(BoundaryError): SourceStore(unsafe).stage(replace(plan, worker_policy=unsafe), self.candidate.frozen)

    def test_tamper_hardlinks_symlinks_extra_files_and_mode_changes_fail_reread(self):
        _, plan, _ = self.staged()
        file = Path(plan.source, 'src/main.py'); original = file.read_bytes()
        mutations = ('content', 'hardlink', 'symlink', 'extra', 'mode')
        for mutation in mutations:
            os.chmod(file.parent, 0o700)
            if mutation == 'content': os.chmod(file, 0o600); file.write_bytes(b'changed\n'); os.chmod(file, 0o400)
            elif mutation == 'hardlink': os.link(file, file.with_name('alias'))
            elif mutation == 'symlink': file.unlink(); file.symlink_to(self.root / 'candidate/src/main.py')
            elif mutation == 'extra': file.with_name('extra').write_bytes(b'extra')
            else: os.chmod(file, 0o600)
            os.chmod(file.parent, 0o500)
            with self.subTest(mutation=mutation), self.assertRaises(BoundaryError): SourceStore(self.policy).observe(plan)
            os.chmod(file.parent, 0o700)
            for extra in ('alias', 'extra'):
                if file.with_name(extra).exists(): file.with_name(extra).unlink()
            file.unlink(); file.write_bytes(original); os.chmod(file, 0o400); os.chmod(file.parent, 0o500)

    def test_receipt_rebinding_and_untracked_metadata_are_rejected(self):
        _, plan, _ = self.staged()
        receipt = Path(plan.source).parent / 'handoff.json'
        original = receipt.read_bytes(); value = json.loads(original); value['simulated'] = False
        os.chmod(receipt, 0o600); receipt.write_text(json.dumps(value)); os.chmod(receipt, 0o400)
        with self.assertRaises(BoundaryError): SourceStore(self.policy).observe(plan)
        os.chmod(receipt, 0o600); receipt.write_bytes(original); os.chmod(receipt, 0o400)
        (receipt.parent / 'untracked').write_bytes(b'private')
        with self.assertRaises(BoundaryError): SourceStore(self.policy).observe(plan)

    def test_source_deadline_failure_never_returns_a_custody_receipt(self):
        _, plan, _ = self.prepared()
        with mock.patch('loopn.engineering.handoff._check_time', side_effect=BoundaryError('deadline')):
            with self.assertRaises(BoundaryError): SourceStore(self.policy).stage(plan, self.candidate.frozen)
        self.assertFalse(Path(plan.source).parent.joinpath('handoff.json').exists())


class WorkerDispatchTests(WorkerFixture):
    def test_owned_jobs_operate_through_typed_rpc_and_keep_legacy_recipe(self):
        ident, plan, _ = self.staged()
        self.remote.immediate_exit = True
        self.jobs.create(ident); self.jobs.start(ident); self.jobs.cleanup(ident)
        self.assertEqual(self.jobs.status(ident)['exit_code'], 0)
        self.assertEqual(self.jobs.status(ident)['state'], 'CLOSED')
        self.assertTrue(all('arguments' not in call and 'token' not in call for call in self.channel.calls))
        self.assertEqual([call['operation'] for call in self.channel.calls].count('CREATE'), 1)

    def test_create_requires_source_custody_before_any_container_mutation(self):
        ident, _, _ = self.prepared()
        with self.assertRaises(BackendError): self.jobs.create(ident)
        self.assertEqual(self.remote.calls, [])
        self.assertEqual(self.jobs.status(ident)['state'], 'UNKNOWN')

    def test_exact_retry_returns_recorded_response_without_second_effect(self):
        ident, plan, deadline = self.staged()
        request = self.request('CREATE', ident=ident, plan=plan, deadline=deadline)
        first = self.service.dispatch(request)
        self.assertEqual(self.service.dispatch(request), first)
        self.assertEqual(sum(call[1] == 'create' for call in self.remote.calls), 1)
        changed = {**request, 'deadline': deadline - 1}
        with self.assertRaises(BackendError): self.service.dispatch(changed)
        with self.assertRaises(BackendError): self.service.dispatch({**request, 'id': 'c' * 32})

    def test_unknown_worker_create_is_never_redispatched_but_exact_object_can_be_observed(self):
        ident, plan, deadline = self.staged(); self.remote.lose_after = 'create'
        request = self.request('CREATE', ident=ident, plan=plan, deadline=deadline)
        with self.assertRaises(BackendError): self.service.dispatch(request)
        with self.assertRaises(BackendError): self.service.dispatch(request)
        result = self.backend.inspect(ident, plan, deadline=deadline)
        self.assertIsNotNone(result)
        self.assertEqual(sum(call[1] == 'create' for call in self.remote.calls), 1)

    def test_lost_rpc_create_response_uses_existing_controller_recovery(self):
        ident, _, _ = self.staged(); self.channel.lose_after = 'CREATE'
        with self.assertRaises(BackendError): self.jobs.create(ident)
        self.assertEqual(self.jobs.reconcile(ident)['state'], 'CREATED')
        self.jobs.cleanup(ident)
        self.assertEqual(sum(call[1] == 'create' for call in self.remote.calls), 1)

    def test_worker_rechecks_source_before_start_but_allows_cleanup_after_tamper(self):
        ident, plan, _ = self.staged(); self.jobs.create(ident)
        file = Path(plan.source, 'src/main.py'); os.chmod(file, 0o600)
        file.write_bytes(b'tampered\n'); os.chmod(file, 0o400)
        with self.assertRaises(BackendError): self.jobs.start(ident)
        self.jobs.cleanup(ident)
        self.assertFalse(any(call[1] == 'start' for call in self.remote.calls))

    def test_worker_restart_marks_dispatch_unknown_and_never_starts_it(self):
        ident, plan, deadline = self.staged()
        request = self.request('CREATE', ident=ident, plan=plan, deadline=deadline)
        self.ledger.db.execute("INSERT INTO worker_operations VALUES(?,?,?,?,'DISPATCHING',NULL)",
                               (request['id'], ident, 'CREATE', fingerprint(request)))
        self.ledger.close(); self.ledger = WorkerLedger(self.root / 'worker.sqlite')
        self.service = WorkerService(self.ledger, (self.profile,), self.policy, PodmanBackend(self.remote),
                                     binding=self.binding, generation=2, clock=lambda: self.now[0])
        with self.assertRaises(BackendError): self.service.dispatch(request)
        self.assertEqual(self.ledger.db.execute("SELECT state FROM worker_operations WHERE kind='CREATE'").fetchone()[0], 'UNKNOWN')
        self.assertEqual(self.remote.calls, [])
        with self.assertRaises(BoundaryError): self.ledger.fence(1)

    def test_worker_rejects_expired_future_deadline_and_changed_profile_before_io(self):
        ident, plan, deadline = self.prepared()
        request = self.request('CREATE', ident=ident, plan=plan, deadline=deadline)
        for change in ({'deadline': 999}, {'deadline': 2000}, {'deadline': True}, {'deadline': float('inf')},
                       {'plan': replace(plan, command=('/bin/sh', '-c', 'id')).document},
                       {'plan': replace(plan, image_id='sha256:' + 'b' * 64).document},
                       {'plan': replace(plan, ordinal=19).document},
                       {'plan': replace(plan, simulated=False).document},
                       {'operation': 'SHELL'}, {'arguments': ['--privileged']}):
            with self.subTest(change=list(change)), self.assertRaises(BackendError):
                self.service.dispatch({**request, **change})
        self.assertEqual(self.remote.calls, [])

    def test_reply_request_plan_and_provenance_cannot_be_substituted(self):
        ident, plan, deadline = self.staged()
        for change in ({'id': 'c' * 32}, {'plan': 'c' * 64}, {'simulated': False}, {'schema': 'other'}, {'extra': True}):
            self.channel.mutate = lambda value: {**value, **change}
            with self.subTest(change=change), self.assertRaises(BackendError):
                self.backend.inspect(ident, plan, deadline=deadline)

    def test_unknown_container_id_and_unrecorded_matching_name_are_not_adopted(self):
        ident, plan, deadline = self.staged()
        self.remote.materialize(plan.create_arguments(ident))
        with self.assertRaises(BackendError): self.backend.inspect(ident, plan, deadline=deadline)
        with self.assertRaises(BackendError): self.backend._mutation('e' * 64, 'STOP', ident=ident, plan=plan,
                                                                   operation='d' * 32, deadline=deadline)
        self.assertFalse(any(call[1] in ('kill', 'rm') for call in self.remote.calls))

    def test_cancellation_and_generation_fences_retain_cleanup_without_start(self):
        ident, _, _ = self.staged(); self.jobs.create(ident)
        self.c.cancel(self.task)
        with self.assertRaises(BoundaryError): self.jobs.start(ident)
        self.jobs.cleanup(ident)
        self.assertEqual(self.jobs.status(ident)['state'], 'CLOSED')

    def test_worker_fence_is_reread_even_by_an_already_constructed_service(self):
        ident, plan, deadline = self.staged(); self.jobs.create(ident)
        self.ledger.fence(2)
        request = self.request('START', ident=ident, plan=plan, deadline=deadline,
                               cid=next(iter(self.remote.containers)))
        with self.assertRaises(BackendError): self.service.dispatch(request)
        self.jobs.cleanup(ident)
        self.assertFalse(any(call[1] == 'start' for call in self.remote.calls))

    def test_running_job_cleanup_survives_source_tamper_and_expiry(self):
        ident, plan, _ = self.staged(); self.jobs.create(ident); self.jobs.start(ident)
        file = Path(plan.source, 'src/main.py'); os.chmod(file, 0o600); file.write_bytes(b'tampered')
        self.now[0] += 200; self.ledger.fence(2)
        self.jobs.cleanup(ident)
        self.assertEqual(self.jobs.status(ident)['state'], 'CLOSED')
        self.assertEqual([c[1] for c in self.remote.calls].count('kill'), 1)

    def test_changed_job_identity_cannot_duplicate_the_same_frozen_plan(self):
        ident, plan, deadline = self.staged()
        request = self.request('SOURCE', ident='a' * 32, plan=plan, deadline=deadline)
        with self.assertRaises(BackendError): self.service.dispatch(request)
        self.assertEqual(self.remote.calls, [])

    def test_binding_change_invalidates_policy_and_worker_pair(self):
        self.assertNotEqual(self.profile.identity, replace(self.profile, worker_binding_digest='e' * 64).identity)
        self.backend.binding = replace(self.binding, worker_uid=1103)
        with self.assertRaises(BoundaryError): self.prepared()
        with self.assertRaises(BoundaryError): WorkerService(self.ledger, (self.profile,), self.policy, PodmanBackend(self.remote),
                                                            binding=self.backend.binding, generation=1)

    def test_private_errors_and_inspection_fields_do_not_cross_the_rpc(self):
        ident, plan, deadline = self.staged(); self.jobs.create(ident)
        self.assertNotIn('PRIVATE_', encode(self.backend.inspect(ident, plan, deadline=deadline).__dict__))
        self.remote.fail_before = 'inspect'
        with self.assertRaises(BackendError) as error: self.backend.inspect(ident, plan, deadline=deadline)
        self.assertNotIn('PRIVATE_', str(error.exception))

    def test_native_endpoints_and_mutated_fixture_markers_cannot_connect_or_execute(self):
        native = UnixWorkerTransport(self.binding)
        with mock.patch('socket.socket', side_effect=AssertionError('no native connection')), \
             mock.patch('subprocess.Popen', side_effect=AssertionError('no native process')):
            for action in (lambda: native.request({}), lambda: native._request({}),
                           lambda: self.service.serve_connected(None, self.binding)):
                with self.assertRaises(BoundaryError): action()
            self.service.simulated = False
            with self.assertRaises(BoundaryError): self.service.dispatch({})


class WorkerChannelTests(unittest.TestCase):
    def test_socket_ancestry_accepts_the_worker_owner_and_rejects_other_or_writable_owners(self):
        # Metadata predicates are simulated, no ownership/ACL is changed.
        binding = WorkerBinding('/run/worker.sock', 1101, 1102)
        real_stat = os.fstat
        def metadata(fd, *, uid, extra_mode=0):
            info = real_stat(fd)
            return SimpleNamespace(st_uid=uid, st_mode=info.st_mode | extra_mode)
        with mock.patch('os.fstat', side_effect=lambda fd: metadata(fd, uid=1102)):
            fd = _socket_parent(binding); os.close(fd)
        for uid, extra in ((1103, 0), (1102, 0o020), (1102, 0o002)):
            with mock.patch('os.fstat', side_effect=lambda fd: metadata(fd, uid=uid, extra_mode=extra)):
                with self.assertRaises(BoundaryError): _socket_parent(binding)

    def test_real_peer_credentials_and_framed_exchange(self):
        left, right = socket.socketpair()
        with left, right:
            self.assertEqual(peer_uid(left), os.getuid())
            a, b = FramedChannel(left, os.getuid()), FramedChannel(right, os.getuid())
            value = {'schema': WIRE_SCHEMA, 'public': 'fixture'}
            a.send(value); self.assertEqual(b.receive(), value)
            b.send({'ok': True}); self.assertEqual(a.receive(), {'ok': True})

    def test_wrong_peer_is_rejected_before_any_payload_read(self):
        left, right = socket.socketpair()
        with left, right, self.assertRaises(BoundaryError): FramedChannel(left, os.getuid() + 1)

    def test_fragmented_frame_is_read_completely(self):
        left, right = socket.socketpair()
        with left, right:
            payload = b'{"ok":true}'
            def send():
                for byte in struct.pack('!I', len(payload)) + payload: right.sendall(bytes([byte]))
            thread = threading.Thread(target=send); thread.start()
            self.assertEqual(FramedChannel(left, os.getuid()).receive(), {'ok': True}); thread.join(timeout=2)
            self.assertFalse(thread.is_alive())

    def test_oversized_empty_duplicate_and_truncated_frames_fail_closed(self):
        for payload in (struct.pack('!I', MAX_PACKET + 1), struct.pack('!I', 0),
                        struct.pack('!I', 13) + b'{"x":1,"x":2}', struct.pack('!I', 20) + b'{}'):
            left, right = socket.socketpair()
            with left, right:
                right.sendall(payload); right.shutdown(socket.SHUT_WR)
                with self.assertRaises(BoundaryError): FramedChannel(left, os.getuid()).receive()

    def test_deadline_is_total_not_renewed_for_a_new_read(self):
        left, right = socket.socketpair(); now = [0.]
        with left, right:
            channel = FramedChannel(left, os.getuid(), seconds=1, clock=lambda: now[0])
            now[0] = 2
            with self.assertRaises(BackendError): channel.receive()

    def test_binding_never_allows_same_uid_root_relative_or_abstract_socket(self):
        for path, controller, worker in (('/run/test.sock', 1, 1), ('/run/test.sock', 0, 2),
                                         ('relative', 1, 2), ('\0abstract', 1, 2), ('/run/../x', 1, 2)):
            with self.assertRaises(BoundaryError): WorkerBinding(path, controller, worker)


if __name__ == '__main__': unittest.main()
