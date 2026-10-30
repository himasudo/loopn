"""Dedicated-identity Codex reviewer service: offline, credential-free, model-free.

A local listener imitates the systemd socket (Accept=yes): one `reviewer_service.py runner` per connection
with the connection on stdin/stdout.  Fake Codex executables script the behaviours.  Everything here runs
as the CURRENT uid: identity separation and ProtectHome are provisioning properties these tests cannot
provide (the real-binary selftest below records that /home is still visible without provisioning).
"""
import base64
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from tools.duo import agents as ag  # noqa: E402
from tools.duo import reviewer_service as rs  # noqa: E402
from tools.duo import sandbox as sb  # noqa: E402

APPROVE = {'verdict': 'approve', 'summary': 'ok', 'findings': []}
SECRET = 'dummy-codex-access-' + os.urandom(6).hex()
DOC = json.dumps({'OPENAI_API_KEY': None, 'tokens': {'id_token': 'h.e30.s', 'access_token': SECRET,
                                                     'refresh_token': '', 'account_id': 'a'}}).encode()

FAKE_CODEX = r'''#!/usr/bin/python3
import json, os, subprocess, sys, time
args = sys.argv[1:]
if args[0] == 'sandbox':
    print(json.dumps({'commands': EXPECT, 'canaries': {'paths_present': [], 'abstract_connected': False}})); sys.exit(0)
ws, last = args[args.index('-C') + 1], args[args.index('-o') + 1]
mode = open(os.path.join(ws, '.fake-mode')).read().split()
obs = ['argv-ok' if args[:3] == ['exec', '-c', 'default_permissions="duo-review"'] and '--ephemeral' in args
       and args[-1] == '-' and '-s' not in args and 'danger-full-access' not in ' '.join(args) else 'argv-bad']
home = os.environ['CODEX_HOME']
cfg = open(os.path.join(home, 'config.toml')).read()
obs.append('profile-ok' if 'extends = ":read-only"' in cfg and f'"{home}" = "deny"' in cfg else 'profile-bad')
f = open(os.path.join(home, 'auth.json')); doc = json.load(f); f.close()          # Codex itself may read it
obs.append('auth-read' if doc['tokens']['refresh_token'] == '' else 'auth-bad')
prompt = sys.stdin.read()
obs.append('prompt-ok' if 'REVIEW THIS' in prompt else 'prompt-bad')
try:
    open(os.path.join(ws, 'evil.txt'), 'w').write('x'); obs.append('ws-WRITABLE')
except OSError:
    obs.append('ws-not-writable')
obs.append('no-home' if not os.path.exists('/nonexistent-review-home-check') else 'x')
if mode[0] == 'tamper':                  # simulates a sandbox escape: same uid can restore write bits
    os.chmod(ws, 0o755); open(os.path.join(ws, 'planted.txt'), 'w').write('x')
if mode[0] == 'sleep':
    child = subprocess.Popen(['sleep', '120'])
    open(mode[1], 'w').write(f'{os.getpid()} {child.pid}')
    time.sleep(120)
review = dict(APPROVE, summary=' '.join(obs))
open(last, 'w').write(json.dumps(review)); print(json.dumps(review))
'''.replace('APPROVE', repr(APPROVE)).replace('EXPECT', repr(rs.SELFTEST_EXPECT))


class Service:
    """Accept loop standing in for systemd's per-connection service instances."""

    def __init__(self, tmp, codex):
        self.path = str(tmp / 'review.sock')
        self.rt = tmp / 'runtime'
        self.rt.mkdir()
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(self.path)
        self.srv.listen(4)
        self.procs = []
        self.env = {'LOOPN_DUO_REVIEWER_CODEX': str(codex), 'RUNTIME_DIRECTORY': str(self.rt),
                    'PATH': '/usr/local/bin:/usr/bin:/bin', 'LANG': 'C.UTF-8'}
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        while True:
            try:
                conn, _ = self.srv.accept()
            except OSError:
                return
            p = subprocess.Popen([sys.executable, '-I', rs.CLIENT, 'runner'], stdin=conn.fileno(),
                                 stdout=conn.fileno(), stderr=subprocess.DEVNULL, env=self.env)
            conn.close()
            self.procs.append(p)

    def close(self):
        self.srv.close()
        for p in self.procs:
            try:
                p.wait(timeout=15)
            except subprocess.TimeoutExpired:
                p.kill()


def make_tar(members):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w') as tf:
        for info, data in members:
            tf.addfile(info, io.BytesIO(data) if data is not None else None)
    return buf.getvalue()


class Base(unittest.TestCase):
    codex_source = None

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='duo-revsvc-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        codex = self.codex_source or self.tmp / 'fake-codex'
        if not self.codex_source:
            codex.write_text(FAKE_CODEX)
            codex.chmod(0o755)
        self.svc = Service(self.tmp, codex)
        self.addCleanup(self.svc.close)
        self.cfg = {'schema': rs.SCHEMA, 'socket': self.svc.path, 'reviewer_uid': os.getuid()}
        self.ws = self.tmp / 'review'
        self.ws.mkdir()
        (self.ws / 'calc.py').write_text('def add(a, b):\n    return a + b\n')
        (self.ws / '.fake-mode').write_text('ok\n')
        self.out = self.tmp / 'agent-out'
        self.out.mkdir()
        self.schema = self.tmp / 'schema.json'
        self.schema.write_text(json.dumps(ag.REVIEW_SCHEMA))

    def review(self, stdin=None, timeout=60, doc=DOC, launch=None):
        stdin = stdin if stdin is not None else rs.review_request(self.ws, 'REVIEW THIS', self.schema, 60)
        launch = launch or rs.review_launch(self.cfg, self.out / 'last-message')
        with mock.patch.object(sb, 'codex_auth_document', return_value=(doc, 3600)), \
                mock.patch.object(ag.subprocess, 'Popen', wraps=subprocess.Popen) as spawn:
            res = ag.run_process(launch, str(self.tmp), stdin, timeout, self.tmp / 'stdout', self.tmp / 'stderr')
        self.assertNotIn(SECRET, repr(spawn.call_args_list), 'token in a host-side argv or environment')
        return res, (self.tmp / 'stdout').read_text(), (self.tmp / 'stderr').read_text()

    def assertNothingPersisted(self):
        self.svc.close()
        for p in self.tmp.rglob('*'):
            if p.is_file() and not p.is_symlink():
                self.assertNotIn(SECRET.encode(), p.read_bytes(), f'token persisted in {p}')
        self.assertEqual(list(self.svc.rt.iterdir()), [], 'runner left its private work directory behind')


class ReviewPath(Base):
    def test_review_round_trip_read_only_pinned_and_token_free(self):
        res, out, err = self.review()
        self.assertEqual(res['exit'], 0, err)
        review = json.loads((self.out / 'last-message').read_text())
        self.assertEqual(review['summary'].split(), ['argv-ok', 'profile-ok', 'auth-read', 'prompt-ok',
                                                     'ws-not-writable', 'no-home'])
        self.assertIsNone(ag.validate_review(review)[1])
        self.assertFalse((self.ws / 'evil.txt').exists())          # Duo's own workspace is never exposed
        self.assertNothingPersisted()

    def test_workspace_change_is_detected_even_if_read_only_bits_are_bypassed(self):
        (self.ws / '.fake-mode').write_text('tamper\n')
        res, out, err = self.review()
        self.assertEqual(res['exit'], 124)
        self.assertIn('workspace changed during review', err)
        self.assertFalse((self.out / 'last-message').exists())
        self.assertNothingPersisted()

    def test_timeout_kills_the_codex_process_group(self):
        pids = self.tmp / 'pids'
        (self.ws / '.fake-mode').write_text(f'sleep {pids}\n')
        res, out, err = self.review(timeout=3)
        self.assertTrue(res['timed_out'])
        end = time.monotonic() + 15
        alive = [int(p) for p in pids.read_text().split()]
        while alive and time.monotonic() < end:
            alive = [p for p in alive if ag.proc_identity(p) and ag.proc_identity(p)['state'] != 'Z']
            time.sleep(0.1)
        self.assertEqual(alive, [], 'codex or its child survived client cancellation')
        self.assertNothingPersisted()


class Refusals(Base):
    def request(self, **meta_over):
        req = json.loads(rs.review_request(self.ws, 'REVIEW THIS', self.schema, 60))
        req['meta'].update(meta_over)
        return json.dumps(req), req

    def assertRefused(self, res, err, text):
        self.assertEqual(res['exit'], 125, err)
        self.assertIn(text, err)
        self.assertFalse((self.out / 'last-message').exists())

    def test_digest_mismatch_refused_before_codex(self):
        stdin, _ = self.request(tar_sha256='0' * 64)
        res, out, err = self.review(stdin)
        self.assertRefused(res, err, 'do not match the pinned digest')

    def test_unsafe_tar_members_refused(self):
        evil = []
        for name, kind, link in (('../escape.txt', tarfile.REGTYPE, ''), ('/abs.txt', tarfile.REGTYPE, ''),
                                 ('link', tarfile.SYMTYPE, '/etc/passwd'), ('fifo', tarfile.FIFOTYPE, '')):
            info = tarfile.TarInfo(name)
            info.type, info.linkname, info.size = kind, link, 1 if kind == tarfile.REGTYPE else 0
            evil.append([(info, b'x' if kind == tarfile.REGTYPE else None)])
        for members in evil:
            tar = make_tar(members)
            stdin, req = self.request(tar_sha256=__import__('hashlib').sha256(tar).hexdigest())
            req['tar_b64'] = base64.b64encode(tar).decode()
            with self.subTest(member=members[0][0].name):
                res, out, err = self.review(json.dumps(req))
                self.assertRefused(res, err, 'workspace refused')

    def test_refresh_token_and_missing_credential_refused(self):
        bad = json.dumps({'tokens': {'access_token': 'a', 'refresh_token': 'dummy-refresh'}}).encode()
        res, out, err = self.review(doc=bad)
        self.assertRefused(res, err, 'refresh token is never accepted')
        argv = list(rs.review_launch(self.cfg, self.out / 'last-message').argv)
        r = ag.run_process(argv, str(self.tmp), '\x00\x00' + rs.review_request(self.ws, 'x', self.schema, 60),
                           30, self.tmp / 'o2', self.tmp / 'e2', env={})
        self.assertEqual(r['exit'], 125)
        self.assertIn('credential frame is required', (self.tmp / 'e2').read_text())

    def test_wrong_peer_identity_refused_before_any_request(self):
        self.cfg['reviewer_uid'] = os.getuid() + 1
        res, out, err = self.review()
        self.assertRefused(res, err, 'is not the configured reviewer account')

    def test_forged_service_launch_refused_before_credentials(self):
        with mock.patch.object(sb, 'codex_auth_document') as creds:
            for argv in [('/bin/sh', '-c', 'cat'), (sys.executable, '-I', '/tmp/other.py', 'client', 's', '1', 'l')]:
                with self.subTest(argv=argv), self.assertRaises(sb.SandboxError):
                    ag.run_process(sb.Launch(argv, codex_auth=True, service_review=True), str(self.tmp), '', 5,
                                   self.tmp / 'o', self.tmp / 'e')
            creds.assert_not_called()


class Config(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='duo-revcfg-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.tmp.chmod(0o700)
        self.p = self.tmp / 'reviewer-service.json'

    def write(self, **over):
        data = {'schema': rs.SCHEMA, 'socket': '/run/loopn-duo-review/review.sock', 'reviewer_uid': os.getuid() + 1}
        data.update(over)
        self.p.write_text(json.dumps(data))
        self.p.chmod(0o600)

    def test_rules(self):
        self.assertIsNone(rs.load_config(self.tmp / 'absent.json'))
        self.write()
        self.assertEqual(rs.load_config(self.p)['reviewer_uid'], os.getuid() + 1)
        for over in ({'reviewer_uid': os.getuid()}, {'reviewer_uid': 0}, {'reviewer_uid': '1001'},
                     {'socket': 'relative.sock'}, {'extra': 1}, {'schema': 'other'}):
            self.write(**over)
            with self.subTest(over=over), self.assertRaises(rs.ServiceError):
                rs.load_config(self.p)
        self.write()
        self.p.chmod(0o666)
        with self.assertRaises(rs.ServiceError):
            rs.load_config(self.p)


class SupervisorRouting(Base):
    def test_sandboxed_codex_review_goes_to_the_service_not_duo_bwrap(self):
        from tools.duo import supervisor as sv
        runner = sv.Runner.__new__(sv.Runner)
        runner.spec = {'sandbox': True, 'retries': 0, 'sandbox_rw': [], 'sandbox_ro': []}
        runner.step_timeout = mock.Mock(return_value=60)
        runner.ensure_codex_token = mock.Mock(return_value=60)
        runner.save = mock.Mock()
        runner.job = mock.Mock(root=self.tmp)
        runner.job.round_dir.return_value = self.tmp
        shutil.copy(self.schema, self.tmp / 'review-schema.json')
        seen = {}

        def owned(argv, cwd, stdin, timeout, out, err, env, **tag):
            seen.update(argv=argv, stdin=stdin, env=env)
            Path(out).write_text(''); Path(err).write_text('fixture failure')
            return {'exit': 1, 'timed_out': False, 'duration_s': 0}
        runner.run_owned = mock.Mock(side_effect=owned)
        agent = ag.CodexReviewer({})
        with mock.patch.object(rs, 'load_config', return_value=self.cfg), mock.patch.object(sb, 'wrap') as wrap, \
                mock.patch.object(rs, 'check_socket', return_value=True) as contract, \
                mock.patch.object(sb, 'runtime_mounts') as mounts:
            with self.assertRaises(sv.Stop):
                runner.call_agent(agent, 'reviewer', 1, 'review', 'REVIEW THIS', self.ws, 1)
            wrap.assert_not_called(); mounts.assert_not_called()
            contract.assert_called_once_with(self.cfg)
        self.assertIsInstance(seen['argv'], sb.Launch)
        self.assertTrue(seen['argv'].service_review and seen['argv'].codex_auth)
        self.assertEqual(seen['env'], {})
        req = json.loads(seen['stdin'])
        self.assertEqual(req['meta']['tar_sha256'], rs.workspace_tar(self.ws)[1])     # exact source pinned
        self.assertEqual(req['meta']['mode'], 'review')
        self.assertIn('REVIEW THIS', req['prompt'])

    def test_without_service_config_the_existing_path_is_unchanged(self):
        from tools.duo import supervisor as sv
        runner = sv.Runner.__new__(sv.Runner)
        runner.spec = {'sandbox': True, 'retries': 0, 'sandbox_rw': [], 'sandbox_ro': []}
        runner.step_timeout = mock.Mock(return_value=60)
        runner.ensure_codex_token = mock.Mock(return_value=60)
        runner.job = mock.Mock(root=self.tmp)
        runner.job.round_dir.return_value = self.tmp
        runner.run_owned = mock.Mock(side_effect=RuntimeError('stop here'))
        with mock.patch.object(rs, 'load_config', return_value=None), mock.patch.object(sb, 'runtime_mounts'), \
                mock.patch.object(sb, 'wrap', return_value=['bwrap-plan']) as wrap:
            with self.assertRaisesRegex(RuntimeError, 'stop here'):
                runner.call_agent(ag.CodexReviewer({}), 'reviewer', 1, 'review', 'p', self.ws, 1)
        self.assertEqual(wrap.call_args.kwargs['role'], sb.REVIEW_ROLE)


@unittest.skipUnless((Path(sb.CODEX_SOURCE) / 'bin/codex').is_file(), 'installed Codex runtime not found')
class RealCodexSelftest(Base):
    """REAL Codex sandbox command through the real service path (no model, no credential), current uid."""
    codex_source = Path(sb.CODEX_SOURCE) / 'bin/codex'

    def test_selftest_runs_codex_read_only_sandbox_outside_duo_bwrap(self):
        (self.ws / 'visible.txt').write_text('selftest\n')
        req = '\x00\x00' + rs.review_request(self.ws, '', None, 60, mode='selftest')
        argv = [sys.executable, '-I', rs.CLIENT, 'client', self.svc.path, str(os.getuid()), str(self.out / 'last')]
        res = ag.run_process(argv, str(self.tmp), req, 90, self.tmp / 'stdout', self.tmp / 'stderr', env={})
        out = (self.tmp / 'stdout').read_text()
        self.assertEqual(res['exit'], 0, (self.tmp / 'stderr').read_text()[-1500:])
        got = json.loads([l for l in out.splitlines() if l.startswith('SELFTEST ')][-1][len('SELFTEST '):])
        sys.stderr.write(f'\n[real selftest via service path: {got}] ')
        cmds = got['commands']
        # Provided by Codex's own sandbox + the runner profile, even unprovisioned:
        for word in ('ws-readable', 'ws-read-only', 'net-denied', 'codex-home-denied', 'selftest-done'):
            self.assertIn(word, cmds)
        # NOT provided without the installed service (dedicated uid, TemporaryFileSystem, IPAddressDeny):
        self.assertIn('home-VISIBLE', cmds)
        self.assertNotEqual(cmds, rs.SELFTEST_EXPECT)
        self.assertNotEqual({k: got['service'][k] for k in rs.SERVICE_EXPECT}, rs.SERVICE_EXPECT)
        self.assertEqual(got['service']['uid'], os.getuid())
        self.assertNothingPersisted()


if __name__ == '__main__':
    unittest.main()
