"""Offline reviewer regressions. Only dummy documents, socketpairs and a fake CLI; no provisioning."""
import base64
import io
import json
import os
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from tools.duo import agents as ag, reviewer_service as rs, sandbox as sb
from test_duo_reviewer_service import DOC, FAKE_CODEX, SECRET


class RunnerContract(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='duo-security-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ws = self.root / 'ws'
        self.ws.mkdir()
        (self.ws / '.fake-mode').write_text('ok')
        (self.ws / 'visible.txt').write_text('selftest\n')
        self.schema = self.root / 'schema.json'
        self.schema.write_text(json.dumps(ag.REVIEW_SCHEMA))
        self.codex = self.root / 'fake-codex'
        self.codex.write_text(FAKE_CODEX)
        self.codex.chmod(0o755)

    def request(self, mode='review', **changes):
        req = json.loads(rs.review_request(self.ws, 'REVIEW THIS', self.schema, 60, mode=mode))
        req['meta'].update(changes)
        return req

    def run_runner(self, req=None, auth=DOC):
        req = req or self.request()
        incoming, outgoing = io.BytesIO(), io.BytesIO()
        for kind, data in ((b'Q', json.dumps(req['meta']).encode()), (b'A', auth),
                           (b'T', base64.b64decode(req['tar_b64'])), (b'P', req['prompt'].encode())):
            rs.send(incoming, kind, data)
        incoming.seek(0)
        with mock.patch.dict(os.environ, {'LOOPN_DUO_REVIEWER_CODEX': str(self.codex)}):
            rs.runner_main(incoming, outgoing, workroot=self.root)
        self.assertFalse(list(self.root.glob('review-*')), 'private credential/work directory survived')
        outgoing.seek(0)
        frames = []
        while outgoing.tell() < len(outgoing.getvalue()):
            frames.append(rs.recv(outgoing))
        self.assertNotIn(SECRET.encode(), outgoing.getvalue())
        return frames

    def test_review_round_trip_with_private_profile_and_refresh_free_auth(self):
        frames = self.run_runner()
        result = json.loads(frames[-1][1])
        self.assertEqual(frames[-1][0], b'R')
        self.assertEqual(result['exit'], 0)
        self.assertTrue(result['unchanged'])
        summary = json.loads(result['last_message'])['summary']
        self.assertIn('argv-ok profile-ok auth-read prompt-ok ws-not-writable', summary)

    def test_nullable_account_id_from_the_existing_credential_producer_is_accepted(self):
        doc = json.loads(DOC)
        doc['tokens']['account_id'] = None
        result = json.loads(self.run_runner(auth=json.dumps(doc).encode())[-1][1])
        self.assertEqual(result['exit'], 0)

    def test_refresh_hidden_fields_and_paid_api_documents_refused_before_exec(self):
        for doc in ({'tokens': {'access_token': 'dummy', 'refresh_token': 'dummy-refresh'}},
                    {'tokens': {'access_token': 'dummy', 'refresh_token': '', 'other': 'dummy-refresh'}},
                    {'tokens': {'access_token': 'dummy', 'refresh_token': ''}, 'OPENAI_API_KEY': 'dummy'},
                    {'tokens': {'refresh_token': ''}}):
            with self.subTest(doc=doc), mock.patch.object(rs.subprocess, 'Popen') as spawn:
                frames = self.run_runner(auth=json.dumps(doc).encode())
                self.assertEqual(frames[-1][0], b'X')
                spawn.assert_not_called()

    def test_invalid_selftest_canaries_and_authenticated_selftests_refused(self):
        for canaries in ([], {'paths': ['/tmp/x\0']}, {'paths': ['relative']},
                         {'abstract_socket': 5}, {'extra': 'value'}):
            with self.subTest(canaries=canaries), mock.patch.object(rs.subprocess, 'Popen') as spawn:
                frames = self.run_runner(self.request('selftest', canaries=canaries), auth=b'')
                self.assertEqual(frames[-1][0], b'X')
                spawn.assert_not_called()
        self.assertEqual(self.run_runner(self.request('selftest'))[-1][0], b'X')
        self.assertEqual(self.run_runner(self.request(canaries={}))[-1][0], b'X')

    def test_profile_and_cli_overrides_pin_the_same_denials(self):
        home = self.root / 'codex-home'
        config = tomllib.loads(rs.codex_config_toml(home))
        profile = config['permissions'][rs.CODEX_PROFILE]
        self.assertEqual(profile, {'extends': ':read-only', 'filesystem': {str(home): 'deny', '/proc': 'deny'}})
        for mode in ('review', 'selftest'):
            argv = rs._codex_argv(self.request(mode)['meta'], self.ws, self.schema, self.root / 'last', home)
            config_argv = argv[:argv.index('--')] if '--' in argv else argv
            overrides = [tomllib.loads(config_argv[i + 1]) for i, arg in enumerate(config_argv[:-1]) if arg == '-c']
            self.assertIn({'permissions': config['permissions']}, overrides)
            self.assertIn({'default_permissions': rs.CODEX_PROFILE}, overrides)
            if mode == 'review':
                self.assertIn('--ignore-rules', argv)
                self.assertIn({'approval_policy': 'never'}, overrides)

    def test_tampering_is_detected_and_timeout_drains_descendants(self):
        (self.ws / '.fake-mode').write_text('tamper')
        result = json.loads(self.run_runner()[-1][1])
        self.assertFalse(result['unchanged'])
        pids = self.root / 'pids'
        (self.ws / '.fake-mode').write_text(f'sleep {pids}')
        result = json.loads(self.run_runner(self.request(timeout_s=1))[-1][1])
        self.assertTrue(result['timed_out'])
        for pid in pids.read_text().split():
            identity = ag.proc_identity(int(pid))
            self.assertTrue(identity is None or identity['state'] == 'Z', 'descendant survived timeout')


class SocketChecks(unittest.TestCase):
    """Pure contract tests; native filesystem socket tests remain in test_duo_reviewer_install."""
    def check(self, *, directory_uid=0, directory_mode=0o755, traversable=True):
        path = Path(rs.SOCKET_PATH)

        def lstat(p):
            if p == path:
                return SimpleNamespace(st_mode=stat.S_IFSOCK | 0o660, st_uid=71)
            return SimpleNamespace(st_mode=stat.S_IFDIR | directory_mode, st_uid=directory_uid)

        def access(p, mode):
            return traversable or p == path

        with mock.patch.object(Path, 'lstat', lstat), mock.patch.object(os, 'access', side_effect=access):
            return rs.check_socket({'socket': str(path), 'reviewer_uid': 71})

    def test_root_owned_traversable_parent_is_accepted(self):
        self.assertTrue(self.check())

    def test_reviewer_owned_or_writable_parent_is_refused(self):
        for args in ({'directory_uid': 71}, {'directory_mode': 0o775}):
            with self.subTest(args=args), self.assertRaisesRegex(rs.ServiceError, 'root-owned and protected'):
                self.check(**args)

    def test_old_untraversable_directory_is_refused(self):
        with self.assertRaisesRegex(rs.ServiceError, 'not traversable'):
            self.check(directory_mode=0o750, traversable=False)


def credentials_available():
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
        return True
    except OSError:
        return False


@unittest.skipUnless(credentials_available(), 'execution sandbox denies SO_PASSCRED; installed acceptance remains required')
class ActivatedIdentity(unittest.TestCase):
    def pair(self):
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        a.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
        return a, b

    def test_credentials_identify_sender_instead_of_socket_creator(self):
        a, b = self.pair()
        peer_pid, _, _ = struct.unpack('3i', a.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        code = ('import os,socket,struct; s=socket.socket(fileno=0); '
                's.sendmsg([b"H"], [(socket.SOL_SOCKET, socket.SCM_CREDENTIALS, '
                'struct.pack("3i",os.getpid(),os.getuid(),os.getgid()))])')
        with subprocess.Popen([sys.executable, '-I', '-c', code], stdin=b, stderr=subprocess.PIPE) as p:
            sender_pid, uid, _ = rs.verify_runner(a, os.getuid())
            self.assertEqual(sender_pid, p.pid)
            self.assertEqual(uid, os.getuid())
            self.assertNotEqual(sender_pid, peer_pid)
            p.communicate(timeout=5)
            self.assertEqual(p.returncode, 0)

    def test_wrong_identity_refused_before_client_sends_any_auth(self):
        a, b = self.pair()
        b.sendmsg([b'H'], [(socket.SOL_SOCKET, socket.SCM_CREDENTIALS,
                           struct.pack('3i', os.getpid(), os.getuid(), os.getgid()))])
        with tempfile.TemporaryFile() as stdin:
            req = json.dumps({'meta': {'mode': 'review'}}).encode()
            stdin.write(len(DOC).to_bytes(2, 'big') + DOC + req)
            stdin.seek(0)
            with self.assertRaisesRegex(rs.ServiceError, 'configured reviewer account'):
                rs.client_main('', os.getuid() + 1, '', stdin_fd=stdin.fileno(), connect=lambda: a)
        b.setblocking(False)
        with self.assertRaises(BlockingIOError):
            b.recv(1)                       # no Q or credential bytes sent


class InstalledSelftestEvaluation(unittest.TestCase):
    def test_only_configured_kernel_uid_is_accepted(self):
        s = mock.Mock()
        s.recvmsg.return_value = (b'H', [(socket.SOL_SOCKET, socket.SCM_CREDENTIALS,
                                       struct.pack('3i', 52, os.getuid(), os.getgid()))], 0, None)
        self.assertEqual(rs.verify_runner(s, os.getuid()), (52, os.getuid(), os.getgid()))
        with self.assertRaises(rs.ServiceError):
            rs.verify_runner(s, os.getuid() + 1)

    def test_bad_or_missing_kernel_credentials_refused(self):
        for data, ancillary, flags in [(b'H', [], 0), (b'H', [], socket.MSG_CTRUNC),
                                       (b'X', [(socket.SOL_SOCKET, socket.SCM_CREDENTIALS,
                                                struct.pack('3i', 1, os.getuid(), os.getgid()))], 0)]:
            s = mock.Mock()
            s.recvmsg.return_value = (data, ancillary, flags, None)
            with self.subTest(data=data, flags=flags), self.assertRaises(rs.ServiceError):
                rs.verify_runner(s, os.getuid())

    def test_no_credentials_and_missing_runtime_boundary_fails_closed(self):
        cfg = {'socket': '/run/example', 'reviewer_uid': os.getuid() + 1}
        hidden = {'paths_present': [], 'abstract_connected': False}
        service = dict(rs.SERVICE_EXPECT, uid=cfg['reviewer_uid'], netns='net:[different]',
                       cgroup='0::/system.slice/loopn-duo-review@example.service',
                       runtime_uid=cfg['reviewer_uid'], runtime_mode=0o700, credential_canary_present=True,
                       canaries=hidden)
        observed = {'commands': rs.SELFTEST_EXPECT, 'service': service, 'canaries': hidden}

        def run(argv, cwd, request, timeout, out, err, env):
            self.assertIsInstance(argv, list)  # never a credential-bearing Launch
            self.assertTrue(request.startswith('\0\0'))
            Path(out).write_text('SELFTEST ' + json.dumps(observed) + '\n')
            Path(err).write_text('')
            return {'exit': 0, 'timed_out': False}

        with mock.patch.object(rs, 'check_socket'), mock.patch.object(ag, 'run_process', side_effect=run), \
                mock.patch.object(sb, 'codex_auth_document') as credentials:
            self.assertTrue(rs.selftest(cfg)['passed'])
            for field, value in [('netns', os.readlink('/proc/self/ns/net')), ('runtime_mode', 0o755),
                                 ('credential_canary_present', False), ('cgroup', ''), ('uid', os.getuid())]:
                with self.subTest(field=field), mock.patch.dict(service, {field: value}):
                    self.assertFalse(rs.selftest(cfg)['passed'])
            credentials.assert_not_called()


if __name__ == '__main__':
    unittest.main()
