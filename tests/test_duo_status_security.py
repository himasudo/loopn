"""Adversarial end-to-end tests: the status HTTP API must stay confidential and strictly read-only."""
import contextlib
import io
import json
import os
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from tests.test_duo_status_http import HttpBase
from tests.test_duo_status_records import GID, JID, goal_state, job_state
from tools.duo import pipeline, publication, status_api as sa, supervisor

SENTINELS = ('SENTINEL_SPEC_KEY', 'SENTINEL_PROMPT', 'SENTINEL_NESTED_PUB', 'SENTINEL_ERROR_TEXT',
             'SENTINEL_ADJACENT', 'SENTINEL_EXTERNAL', 'ghp_SENTINELTOKEN0123456789')
GID2 = 'goal-20260101T000000Z-cccc'
JID2 = 'duo-20260101T000000Z-dddd'


def rich_goal(gid=GID, **kw):
    st = goal_state(goal_id=gid, **kw)
    st.update({'spec': {'api_key': 'ghp_SENTINELTOKEN0123456789', 'note': 'SENTINEL_SPEC_KEY'},
               'last_error': 'SENTINEL_ERROR_TEXT /etc/shadow',
               'publication': {'status': 'PR_OPEN', 'url': 'https://x/SENTINEL_NESTED_PUB',
                               'nested': {'deep': {'token': 'SENTINEL_NESTED_PUB'}}}})
    st['tasks'] = [{'status': 'DONE', 'prompt': 'SENTINEL_PROMPT', 'error': 'SENTINEL_ERROR_TEXT'},
                   {'status': 'PENDING', 'prompt': 'SENTINEL_PROMPT'}]
    st['_sha256'] = pipeline.goal_state_sha(st)
    return st


def rich_job(jid=JID, **kw):
    st = job_state(job_id=jid, **kw)
    st.update({'spec': {'token': 'ghp_SENTINELTOKEN0123456789', 'k': 'SENTINEL_SPEC_KEY'},
               'error': 'SENTINEL_ERROR_TEXT', 'publication': {'url': 'SENTINEL_NESTED_PUB'},
               'prompt': 'SENTINEL_PROMPT'})
    return st


class SecurityBase(HttpBase):
    def setUp(self):
        super().setUp()
        self.ext = Path(self.tmp.name) / 'external'
        self.ext.mkdir()
        (self.ext / 'state.json').write_text('SENTINEL_EXTERNAL')
        (self.ext / 'secret.txt').write_text('SENTINEL_EXTERNAL')

    def snap(self):
        out = {}
        base = Path(self.tmp.name)
        for p in sorted(base.rglob('*')):
            st = p.lstat()
            entry = [stat.S_IFMT(st.st_mode), st.st_mode, st.st_mtime_ns, st.st_size, st.st_ino]
            if stat.S_ISLNK(st.st_mode):
                entry.append(os.readlink(p))
            elif stat.S_ISREG(st.st_mode):
                try:
                    entry.append(p.read_bytes())
                except PermissionError:
                    entry.append(None)
            elif stat.S_ISDIR(st.st_mode):
                try:
                    entry.append(sorted(os.listdir(p)))
                except PermissionError:
                    entry.append(None)
            out[str(p.relative_to(base))] = entry
        return out

    def assert_clean(self, raw, where=''):
        for s in SENTINELS + (str(self.root), self.tmp.name):
            self.assertNotIn(s.encode(), raw, where)

    def seed_realistic(self):
        self.put(JID, 'state.json', rich_job())
        self.put(JID, 'spec.json', {'secret': 'SENTINEL_SPEC_KEY'})
        self.put(JID, 'adjacent.log', b'SENTINEL_ADJACENT')
        self.put(GID, 'state.json', rich_goal())
        self.put(GID, 'state.prev.json', rich_goal())
        self.put(GID, 'goal.json', {'prompt': 'SENTINEL_PROMPT'})
        self.put(GID, 'events.jsonl', b'SENTINEL_ADJACENT\n')
        (self.root / 'adjacent.txt').write_text('SENTINEL_ADJACENT')

    TARGETS = ('/jobs', '/goals', '/jobs/' + JID, '/goals/' + GID, '/jobs/' + JID2, '/goals/' + GID2,
               '/jobs/duo-', '/goals/goal-x/y', '/adjacent.txt', '/jobs/..%2fexternal%2fstate.json',
               '/jobs/%2e%2e/external', '/goals/..', '/jobs/' + 'A' * 5000, '/jobs?x=SENTINEL_PROMPT')

    def hammer(self, rounds=2, targets=None):
        for _ in range(rounds):
            for t in targets or self.TARGETS:
                for m in ('GET', 'HEAD'):
                    st, h, raw = self.req(m, t)
                    self.assert_clean(raw, t)
                    self.assert_clean(json.dumps(h).encode(), t)
            for m in ('POST', 'PUT', 'DELETE', 'PATCH'):
                for t in ('/jobs/' + JID, '/goals/' + GID, '/goals'):
                    st, h, raw = self.req(m, t, b'{"status":"FAILED","x":"SENTINEL_PROMPT"}')
                    self.assertEqual(st, 405)
                    self.assert_clean(raw, t)


class ConfidentialityAndImmutability(SecurityBase):
    def test_realistic_records_not_leaked_or_changed(self):
        self.seed_realistic()
        before = self.snap()
        self.hammer()
        self.assertEqual(self.snap(), before)
        st, b = self.get('/goals/' + GID)
        self.assertEqual((st, b['data']['checkpoint'], b['data']['publication_status']), (200, 'current', 'PR_OPEN'))
        st, b = self.get('/jobs/' + JID)
        self.assertEqual(st, 200)

    def test_malformed_and_corrupt_requests_preserve_bytes(self):
        self.seed_realistic()
        self.put(JID2, 'state.json', b'{"SENTINEL_ERROR_TEXT": ')
        self.put(GID2, 'state.json', b'\xff\xfeSENTINEL_ERROR_TEXT')
        before = self.snap()
        self.hammer()
        for t in ('/jobs/' + JID2, '/goals/' + GID2):
            st, h, raw = self.req('GET', t)
            self.assertEqual(st, 500)
            self.assert_clean(raw)
        self.assertEqual(self.snap(), before)

    def test_corrupt_current_with_valid_previous_not_repaired(self):
        prev = rich_goal(status='PAUSED_QUOTA')
        self.put(GID, 'state.json', dict(rich_goal(), status='FAILED'))      # stale checksum
        self.put(GID, 'state.prev.json', prev)
        self.put(GID2, 'state.json', b'{trunc SENTINEL_ERROR_TEXT')
        self.put(GID2, 'state.prev.json', rich_goal(GID2))
        before = self.snap()
        for _ in range(3):
            for g in (GID, GID2):
                st, b = self.get('/goals/' + g)
                self.assertEqual((st, b['data']['checkpoint']), (200, 'previous'))
            st, b = self.get('/goals')
            self.assertEqual([e['record']['checkpoint'] for e in b['data']['entries']], ['previous', 'previous'])
        self.assertEqual(self.get('/goals/' + GID)[1]['data']['status'], 'PAUSED_QUOTA')
        self.assertEqual(self.snap(), before)
        self.assertFalse((self.root / GID / 'state.json.tmp').exists())

    def test_both_checkpoints_bad_reports_first_error(self):
        self.put(GID, 'state.json', b'nope')
        self.put(GID, 'state.prev.json', dict(rich_goal(), status='FAILED'))
        before = self.snap()
        st, b = self.get('/goals/' + GID)
        self.assertEqual((st, b['error']['record_outcome']), (500, 'malformed_json'))
        self.assertEqual(self.snap(), before)

    def test_symlink_escapes(self):
        d = self.root / JID
        d.mkdir()
        os.symlink(self.ext / 'state.json', d / 'state.json')
        g = self.root / GID
        g.mkdir()
        os.symlink(self.ext / 'state.json', g / 'state.json')
        os.symlink(self.ext / 'secret.txt', g / 'state.prev.json')
        os.symlink(self.ext, self.root / JID2)                      # whole entry directory is a symlink
        os.symlink(self.ext, self.root / GID2)
        os.symlink('state.json', self.root / 'duo-20260101T000000Z-eeee')
        before = self.snap()
        for t in ('/jobs/' + JID, '/goals/' + GID, '/jobs/' + JID2, '/goals/' + GID2, '/jobs', '/goals'):
            st, h, raw = self.req('GET', t)
            self.assert_clean(raw, t)
            self.assertNotIn(b'SENTINEL_EXTERNAL', raw)
        self.assertEqual(self.get('/jobs/' + JID)[1]['error']['record_outcome'], 'unsafe_record')
        self.assertEqual(self.get('/goals/' + GID2)[1]['error']['record_outcome'], 'unsafe_record')
        self.assertEqual(self.snap(), before)

    def test_symlinked_jobs_root_dirs_not_escaped_via_dotdot(self):
        self.seed_realistic()
        for t in ('/jobs/%2e%2e%2fexternal', '/jobs/..%5cexternal', '/jobs/%252e%252e', '/goals/%2E%2E/external'):
            st, h, raw = self.req('GET', t)
            self.assertEqual(st, 400, t)
            self.assert_clean(raw)

    def test_oversized_and_nonregular_records(self):
        d = self.root / JID
        d.mkdir()
        with open(d / 'state.json', 'wb') as f:
            f.truncate(sa.MAX_RECORD_BYTES + 1)
        g = self.root / GID
        g.mkdir()
        os.mkfifo(g / 'state.json')
        os.mkdir(g / 'state.prev.json')
        j2 = self.root / JID2
        j2.mkdir()
        (j2 / 'state.json').mkdir()
        self.put(GID2, 'state.json', rich_goal(GID2))
        before = self.snap()
        self.assertEqual(self.get('/jobs/' + JID)[1]['error']['record_outcome'], 'record_too_large')
        self.assertEqual(self.get('/goals/' + GID)[1]['error']['record_outcome'], 'unsafe_record')
        self.assertEqual(self.get('/jobs/' + JID2)[1]['error']['record_outcome'], 'unsafe_record')
        st, b = self.get('/goals')
        self.assertEqual(st, 200)
        self.assertEqual(self.get('/goals/' + GID2)[0], 200)
        st, b = self.get('/jobs')
        self.assertEqual(st, 200)
        self.assertEqual(self.snap(), before)

    def test_malformed_shapes(self):
        shapes = [b'[]', b'null', b'"s"', b'1', b'{}', b'[' * 100000, b'{"a":' * 5000,
                  b'1' * 5000, b'{"x": 1e999}', b'']
        for i, raw in enumerate(shapes):
            self.put(JID, 'state.json', raw)
            self.put(GID, 'state.json', raw)
            before = self.snap()
            for t in ('/jobs/' + JID, '/goals/' + GID, '/jobs', '/goals'):
                st, h, body = self.req('GET', t)
                self.assertIn(st, (200, 500), (i, t))
                json.loads(body)
            self.assertEqual(self.snap(), before)
        bad = [dict(job_state(), rounds='x'), dict(job_state(), rounds=[1, None, 'x', []]),
               dict(job_state(), budget=[1]), dict(job_state(), next='x'), dict(job_state(), status=['READY']),
               dict(job_state(), job_id='duo-other'), dict(job_state(), status='SENTINEL_PROMPT')]
        for rec in bad:
            self.put(JID, 'state.json', rec)
            st, h, raw = self.req('GET', '/jobs/' + JID)
            self.assertIn(st, (200, 500))
            self.assert_clean(raw)
            self.assertNotIn(b'SENTINEL_PROMPT', raw)
        weird = rich_goal(pauses='SENTINEL_PROMPT', resumes='SENTINEL_PROMPT', publication=['SENTINEL_PROMPT'])
        weird['tasks'] = [None, 5, 'x', {'status': {'a': 1}}, {'status': 'SENTINEL_PROMPT'}, {'status': 'SENTINEL_X'}]
        weird['_sha256'] = pipeline.goal_state_sha(weird)
        self.put(GID, 'state.json', weird)
        st, h, raw = self.req('GET', '/goals/' + GID)
        self.assertEqual(st, 200)
        self.assert_clean(raw)
        self.assertEqual(json.loads(raw)['data']['tasks_by_status'], {'other': 2})
        self.assertIsNone(json.loads(raw)['data']['resumes'])

    def test_unexpected_exception_in_one_entry_does_not_break_list(self):
        self.put(GID, 'state.json', rich_goal())
        self.put(GID2, 'state.json', rich_goal(GID2))
        real = sa.project_goal

        def flaky(ident, st, source):
            if ident == GID:
                raise ValueError('SENTINEL_ERROR_TEXT ' + str(self.root))
            return real(ident, st, source)
        with mock.patch.object(sa, 'project_goal', flaky):
            st, h, raw = self.req('GET', '/goals')
            self.assertEqual(st, 200)
            self.assert_clean(raw)
            entries = json.loads(raw)['data']['entries']
            self.assertEqual([e['outcome'] for e in entries], ['unreadable', 'ok'])
            st, h, raw = self.req('GET', '/goals/' + GID)
            self.assertEqual(st, 500)
            self.assert_clean(raw)
        self.assertEqual(self.get('/goals/' + GID)[0], 200)

    def test_bad_entry_alongside_healthy_entries(self):
        self.put('duo-20260101T000000Z-0001', 'state.json', rich_job('duo-20260101T000000Z-0001'))
        self.put('duo-20260101T000000Z-0002', 'state.json', b'garbage SENTINEL_ERROR_TEXT')
        self.put('duo-20260101T000000Z-0003', 'state.json', rich_job('duo-20260101T000000Z-0003'))
        os.symlink(self.ext, self.root / 'duo-20260101T000000Z-0004')
        (self.root / 'duo-20260101T000000Z-0005').write_text('SENTINEL_ADJACENT')    # a file, not a dir
        st, h, raw = self.req('GET', '/jobs')
        self.assertEqual(st, 200)
        self.assert_clean(raw)
        outcomes = {e['id'][-4:]: e['outcome'] for e in json.loads(raw)['data']['entries']}
        self.assertEqual(outcomes['0001'], 'ok')
        self.assertEqual(outcomes['0003'], 'ok')
        self.assertEqual(outcomes['0002'], 'malformed_json')
        self.assertEqual(outcomes['0004'], 'unsafe_record')
        self.assertNotEqual(outcomes['0005'], 'ok')
        self.assertEqual(self.get('/jobs/duo-20260101T000000Z-0003')[0], 200)

    def test_unreadable_permissions_then_recovery(self):
        if os.geteuid() == 0:
            self.skipTest('root ignores permissions')
        self.put(JID, 'state.json', rich_job())
        self.put(GID, 'state.json', rich_goal())
        os.chmod(self.root / JID / 'state.json', 0)
        os.chmod(self.root / GID, 0)
        try:
            before = self.snap()
            for t in ('/jobs/' + JID, '/goals/' + GID, '/jobs', '/goals'):
                st, h, raw = self.req('GET', t)
                self.assertIn(st, (200, 500))
                self.assert_clean(raw)
            self.assertEqual(self.snap(), before)
        finally:
            os.chmod(self.root / JID / 'state.json', 0o644)
            os.chmod(self.root / GID, 0o755)
        self.assertEqual(self.get('/jobs/' + JID)[0], 200)
        self.assertEqual(self.get('/goals/' + GID)[0], 200)

    def test_server_survives_hostile_raw_requests(self):
        self.seed_realistic()
        before = self.snap()
        for payload in (b'GET /jobs HTTP/1.1\r\nHost: x\r\n' + b'A: ' + b'B' * 100000 + b'\r\n\r\n',
                        b'\x00\xff\xfe garbage\r\n\r\n', b'GET\r\n\r\n', b'POST /jobs HTTP/1.1\r\nContent-Length: 999999\r\n\r\n',
                        b'GET /jobs/SENTINEL_PROMPT\xc3\x28 HTTP/1.1\r\n\r\n', b'GET /' + b'a' * 70000 + b' HTTP/1.1\r\n\r\n'):
            s = socket.create_connection(('127.0.0.1', self.port), timeout=5)
            try:
                s.sendall(payload)
                data = b''
                try:
                    while True:
                        c = s.recv(65536)
                        if not c:
                            break
                        data += c
                except (socket.timeout, ConnectionError):
                    pass
            except (BrokenPipeError, ConnectionError):
                data = b''
            finally:
                s.close()
            self.assert_clean(data)
        self.assertEqual(self.get('/jobs/' + JID)[0], 200)
        self.assertEqual(self.snap(), before)

    def test_no_diagnostic_output(self):
        self.seed_realistic()
        self.put(JID2, 'state.json', b'SENTINEL_ERROR_TEXT')
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.hammer(1)
            for t in ('/jobs/' + JID2, '/jobs/%00SENTINEL_PROMPT', '/' + 'x' * 100000):
                try:
                    self.req('GET', t)
                except OSError:
                    pass
            s = socket.create_connection(('127.0.0.1', self.port), timeout=5)
            s.sendall(b'GET /jobs/SENTINEL_PROMPT HTTP/1.1\r\n')    # incomplete; then abrupt close
            s.close()
            self.get('/jobs')
        self.assertEqual((out.getvalue(), err.getvalue()), ('', ''))


class NoLifecycleCalls(SecurityBase):
    def test_http_never_calls_lifecycle_publication_recovery_or_subprocess(self):
        self.seed_realistic()
        boom = mock.Mock(side_effect=AssertionError('forbidden call'))
        patches = [mock.patch.object(subprocess, n, boom) for n in ('Popen', 'run', 'call', 'check_call', 'check_output')]
        patches += [mock.patch.object(os, n, boom) for n in ('system', 'fork', 'execv', 'execvp', 'posix_spawn',
                                                              'rename', 'replace', 'unlink', 'remove', 'rmdir',
                                                              'mkdir', 'makedirs', 'chmod', 'utime', 'symlink')]
        for mod in (pipeline, supervisor, publication):
            for name in dir(mod):
                obj = getattr(mod, name)
                if callable(obj) and not isinstance(obj, type) and getattr(obj, '__module__', None) == mod.__name__ \
                        and name not in ('goal_state_sha',) and not name.startswith('__'):
                    patches.append(mock.patch.object(mod, name, boom))
        patches += [mock.patch.object(pipeline.Goal, n, boom, create=True)
                    for n in ('save', 'write', 'append_event', 'lock', 'checkpoint', 'recover')
                    if hasattr(pipeline.Goal, n)]
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            self.hammer(1)
            for t in ('/jobs', '/goals', '/jobs/' + JID, '/goals/' + GID):
                self.assertEqual(self.req('GET', t)[0], 200)
        boom.assert_not_called()

    def test_status_module_does_not_import_process_apis(self):
        src = Path(sa.__file__).read_text()
        for needle in ('subprocess', 'os.system', 'run_goal', 'run_job', 'resume_', 'publish(', 'recover', 'os.rename',
                       'os.replace', 'os.unlink', 'os.write', 'O_WRONLY', 'O_RDWR', 'O_CREAT', 'O_APPEND', 'O_TRUNC'):
            self.assertNotIn(needle, src, needle)


class ServeProcess(unittest.TestCase):
    def test_cli_process_output_has_no_secrets_and_leaves_state(self):
        repo = Path(__file__).resolve().parents[1]
        import http.client
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / JID).mkdir()
            (root / JID / 'state.json').write_bytes(json.dumps(rich_job()).encode())
            (root / GID).mkdir()
            (root / GID / 'state.json').write_bytes(b'broken SENTINEL_ERROR_TEXT')
            (root / GID / 'state.prev.json').write_bytes(json.dumps(rich_goal()).encode())
            snap = {str(p): (p.stat().st_mtime_ns, p.read_bytes()) for p in root.rglob('*') if p.is_file()}
            p = subprocess.Popen([sys.executable, '-I', '-B', str(repo / 'bin/loopn-duo'), 'serve', '--jobs-root',
                                  str(root), '--port', '0'], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                port = int(p.stdout.readline().split('http://127.0.0.1:')[1].split('/')[0])
                for t in ('/jobs/' + JID, '/goals/' + GID, '/jobs/%2e%2e', '/goals', '/jobs/duo-nope'):
                    c = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
                    c.request('GET', t)
                    body = c.getresponse().read()
                    c.close()
                    for s in SENTINELS:
                        self.assertNotIn(s.encode(), body)
                s = socket.create_connection(('127.0.0.1', port), timeout=5)
                s.sendall(b'BAD\x00 SENTINEL_PROMPT\r\n')
                s.close()
                c = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
                c.request('POST', '/goals', body=b'SENTINEL_PROMPT')
                self.assertEqual(c.getresponse().status, 405)
                c.close()
                p.terminate()
                out, err = p.communicate(timeout=10)
            finally:
                if p.poll() is None:
                    p.kill()
                    p.communicate()
            for s in SENTINELS:
                self.assertNotIn(s, out)
                self.assertNotIn(s, err)
            self.assertNotIn('Traceback', err)
            self.assertEqual(snap, {str(q): (q.stat().st_mtime_ns, q.read_bytes()) for q in root.rglob('*') if q.is_file()})


if __name__ == '__main__':
    unittest.main()
