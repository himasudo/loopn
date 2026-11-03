"""Bounded pipe IO and closed native launch tests, with no spawned process."""
from dataclasses import replace
import os
from pathlib import Path
import signal
import subprocess
import threading
import unittest
from unittest import mock

from loopn.engineering.contracts import BoundaryError
from loopn.engineering.podman import BackendError, MAX_RESPONSE, PodmanBackend
from loopn.engineering.worker import WorkerBinding, WorkerService
from loopn.engineering.worker_process import (GLOBALS, PodmanProcessPolicy, WorkerPodmanTransport,
                                             _arguments, _collect)
from test_publication import profile
from test_worker import WorkerFixture


class RecordedProcess:
    """Only pipe descriptors and a writer thread; pid is never signalled."""
    pid = 2147483000

    def __init__(self, payload, code=0):
        read, write = os.pipe()
        self.stdout = os.fdopen(read, 'rb', buffering=0)
        self.code = code
        def writer():
            try:
                remaining = memoryview(payload)
                while remaining:
                    count = os.write(write, remaining[:16384]); remaining = remaining[count:]
            except BrokenPipeError:
                pass
            finally:
                os.close(write)
        self.thread = threading.Thread(target=writer); self.thread.start()

    def wait(self, timeout): return self.code
    def poll(self): return None

    def close(self):
        self.stdout.close(); self.thread.join(timeout=2)
        if self.thread.is_alive(): raise AssertionError('fixture writer did not stop')


class BoundedWorkerIOTests(unittest.TestCase):
    def test_real_pipe_capture_is_bounded_and_preserves_return_code(self):
        for payload in (b'', b'fixture\n', b'x' * MAX_RESPONSE):
            process = RecordedProcess(payload, 125)
            try:
                with mock.patch('os.killpg', side_effect=AssertionError('no process exists')):
                    reply = _collect(process)
                self.assertEqual(reply.code, 125); self.assertEqual(reply.output, payload)
            finally: process.close()

    def test_excessive_output_is_unknown_and_only_owned_cli_group_is_selected(self):
        process = RecordedProcess(b'x' * (MAX_RESPONSE + 1))
        try:
            with mock.patch('os.killpg') as kill:
                with self.assertRaises(BackendError): _collect(process)
            kill.assert_called_once_with(process.pid, signal.SIGKILL)
        finally: process.close()

    def test_elapsed_total_deadline_closes_pipe_and_bounds_reaping(self):
        process = RecordedProcess(b'fixture')
        try:
            with mock.patch('os.killpg') as kill:
                with self.assertRaises(BackendError): _collect(process, clock=mock.Mock(side_effect=[0, 11]))
            kill.assert_called_once_with(process.pid, signal.SIGKILL)
            self.assertTrue(process.stdout.closed)
        finally: process.close()

    def test_cli_wait_timeout_remains_unknown_and_raw_error_is_not_a_reply(self):
        process = RecordedProcess(b'fixture')
        process.wait = mock.Mock(side_effect=subprocess.TimeoutExpired('PRIVATE_SYNTHETIC_PATH', 1))
        try:
            with mock.patch('os.killpg'):
                with self.assertRaises(subprocess.TimeoutExpired): _collect(process)
            self.assertTrue(all(call.kwargs['timeout'] <= 10 for call in process.wait.call_args_list))
        finally: process.close()

    def test_mutation_arguments_reject_prefix_ids_flags_and_name_fallback(self):
        self.assertEqual(_arguments(('container', 'rm', 'a' * 64)), GLOBALS + ('container', 'rm', 'a' * 64))
        self.assertEqual(_arguments(('container', 'exists', 'loopn-job-' + 'a' * 32))[-1], 'loopn-job-' + 'a' * 32)
        for args in (('system', 'prune', '--all'), ('container', 'rm', '--all'),
                     ('container', 'rm', 'loopn-job-' + 'a' * 32),
                     ('container', 'kill', '--signal=TERM', 'a' * 64),
                     ('container', 'start', 'a' * 12), ('container', 'inspect', 'other'),
                     ('container', 'start', 'a' * 64, '--attach')):
            with self.assertRaises(BoundaryError): _arguments(args)

    def test_environment_is_constructed_without_ambient_credentials_or_remote_settings(self):
        binding = WorkerBinding('/run/fixture/worker.sock', 1101, 1102)
        config = PodmanProcessPolicy(binding, 'b' * 64, '/home/worker', '/run/user/1102')
        with mock.patch.dict(os.environ, {'GH_TOKEN': 'PRIVATE_SYNTHETIC_VALUE', 'CONTAINER_HOST': 'remote', 'SSH_AUTH_SOCK': 'private'}):
            self.assertEqual(set(config.environment), {'PATH', 'HOME', 'XDG_RUNTIME_DIR', 'XDG_CONFIG_HOME', 'LANG'})
            self.assertNotIn('PRIVATE_', repr(config.environment))
        self.assertNotEqual(config.identity, replace(config, binary_sha256='c' * 64).identity)
        self.assertNotEqual(config.identity, replace(config, runtime_directory='/run/user/1103').identity)
        self.assertNotIn('worker_process_digest', profile().document)


class NativeWorkerProcessTests(WorkerFixture):
    def test_create_audits_full_recipe_and_rejects_extra_privilege_mounts_or_wrong_labels(self):
        ident, plan, _ = self.prepared()
        args = plan.create_arguments(ident)
        self.assertEqual(_arguments(args), GLOBALS + args)
        variants = [args[:3] + ('--privileged',) + args[3:],
                    tuple('--network=host' if a == '--network=none' else a for a in args),
                    tuple('--label=io.loopn.job=' + 'b' * 32 if a.startswith('--label=io.loopn.job=') else a for a in args),
                    tuple('--pids-limit=9999' if a.startswith('--pids-limit=') else a for a in args),
                    ('container', 'create', '--privileged')]
        for value in variants:
            with self.assertRaises(BoundaryError): _arguments(value)

    def test_worker_process_policy_must_match_the_approved_profile_before_serving(self):
        policy = PodmanProcessPolicy(self.binding, 'b' * 64, '/home/worker', '/run/user/1102')
        native = PodmanBackend(WorkerPodmanTransport(policy))
        with self.assertRaises(BoundaryError): WorkerService(self.ledger, (self.profile,), self.policy, native,
                                                            binding=self.binding, generation=1)
        approved = replace(self.profile, worker_process_digest=policy.identity)
        service = WorkerService(self.ledger, (approved,), self.policy, native, binding=self.binding, generation=1)
        with mock.patch('subprocess.Popen', side_effect=AssertionError('native remains disabled')):
            with self.assertRaises(BoundaryError): service.dispatch({})

    def test_native_entry_points_do_no_file_socket_or_process_io_even_with_mutated_marker(self):
        config = PodmanProcessPolicy(self.binding, 'b' * 64, '/home/worker', '/run/user/1102')
        native = WorkerPodmanTransport(config); native.simulated = True
        with mock.patch('subprocess.Popen', side_effect=AssertionError('no process')), \
             mock.patch('os.open', side_effect=AssertionError('no native file access')):
            for action in (lambda: native.request(('container', 'exists', 'a' * 64)),
                           lambda: native._execute(('container', 'exists', 'a' * 64))):
                with self.assertRaises(BoundaryError): action()


if __name__ == '__main__': unittest.main()
