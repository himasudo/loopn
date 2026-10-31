import http.client
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from tests.test_duo_status_records import GID, JID, goal_state, job_state
from tools.duo import cli, status_api as sa

REPO = Path(__file__).resolve().parents[1]


class HttpBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'jobs'
        self.root.mkdir()
        (Path(self.tmp.name) / 'secret.txt').write_text('TOPSECRET')
        self.server = sa.make_server(self.root, '127.0.0.1', 0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.05})
        self.thread.start()
        self.addCleanup(self.stop)

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive())

    def put(self, ident, name, data):
        d = self.root / ident
        d.mkdir(exist_ok=True)
        (d / name).write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())

    def req(self, method, target, body=None):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            c.putrequest(method, target, skip_accept_encoding=True)
            c.putheader('Content-Length', str(len(body or b'')))
            c.endheaders(body)
            r = c.getresponse()
            raw = r.read()
            return r.status, dict(r.getheaders()), raw
        finally:
            c.close()

    def get(self, target):
        st, h, raw = self.req('GET', target)
        return st, json.loads(raw)

    def tree(self):
        return sorted((str(p), p.stat().st_mtime_ns) for p in Path(self.tmp.name).rglob('*'))


class RouteTests(HttpBase):
    def test_four_routes(self):
        self.put(JID, 'state.json', job_state())
        self.put(GID, 'state.json', goal_state())
        st, b = self.get('/jobs')
        self.assertEqual((st, b['data']['kind'], b['data']['count']), (200, 'job_list', 1))
        st, b = self.get('/jobs/' + JID)
        self.assertEqual((st, b['ok'], b['data']['status']), (200, True, 'READY_FOR_HUMAN_REVIEW'))
        st, b = self.get('/goals')
        self.assertEqual((st, b['data']['kind'], b['data']['entries'][0]['id']), (200, 'goal_list', GID))
        st, b = self.get('/goals/' + GID)
        self.assertEqual((st, b['data']['tasks_total']), (200, 3))
        self.assertNotIn('SECRET', json.dumps(b))

    def test_headers_and_head(self):
        self.put(JID, 'state.json', job_state())
        st, h, raw = self.req('GET', '/jobs/' + JID)
        self.assertTrue(h['Content-Type'].startswith('application/json'))
        hs, hh, hraw = self.req('HEAD', '/jobs/' + JID)
        self.assertEqual((hs, hraw), (200, b''))
        self.assertEqual(hh['Content-Length'], h['Content-Length'])
        self.assertEqual(self.req('HEAD', '/jobs/duo-nope')[::2], (404, b''))

    def test_missing_and_invalid(self):
        st, b = self.get('/jobs/duo-20260101T000000Z-zzzz')
        self.assertEqual((st, b['error']['code']), (404, 'not_found'))
        st, b = self.get('/goals/not-a-goal')
        self.assertEqual((st, b['error']['code']), (400, 'invalid_identifier'))
        self.assertEqual(self.get('/nothing')[0], 404)
        self.assertEqual(self.get('/jobs/' + JID + '/x')[0], 404)

    def test_corrupt_records_do_not_stop_server(self):
        self.put(JID, 'state.json', b'{not json SECRET')
        self.put(GID, 'state.json', dict(goal_state(), status='FAILED'))   # stale checksum
        for target in ('/jobs/' + JID, '/goals/' + GID):
            st, b = self.get(target)
            self.assertEqual((st, b['error']['code']), (500, 'corrupt_record'))
            self.assertNotIn('SECRET', json.dumps(b))
            self.assertNotIn(str(self.root), json.dumps(b))
        self.assertEqual(self.get('/jobs/' + JID)[1]['error']['record_outcome'], 'malformed_json')
        st, b = self.get('/jobs')
        self.assertEqual(st, 200)
        self.assertEqual(b['data']['entries'][0]['outcome'], 'malformed_json')
        self.put('duo-20260101T000000Z-cccc', 'other', b'')   # directory without state.json
        self.assertEqual(self.get('/jobs/duo-20260101T000000Z-cccc')[1]['error']['record_outcome'],
                         'missing_record')
        self.assertEqual(self.get('/goals')[0], 200)

    def test_symlinked_state_not_followed(self):
        d = self.root / JID
        d.mkdir()
        os.symlink(Path(self.tmp.name) / 'secret.txt', d / 'state.json')
        st, h, raw = self.req('GET', '/jobs/' + JID)
        self.assertEqual(st, 500)
        self.assertNotIn(b'TOPSECRET', raw)

    def test_traversal_and_malformed_routes(self):
        for t in ('/jobs/../secret.txt', '/jobs/%2e%2e', '/jobs/..%2fsecret.txt', '/jobs/%2F', '/jobs/a%5Cb',
                  '/jobs/..\\x', '/jobs//', '//jobs', '/jobs/./' + JID, '/../etc/passwd', 'jobs',
                  'http://example.com/jobs', '/jobs/' + 'a' * 600, '/jobs/%00', '/jobs/caf%C3%A9',
                  '/jobs/' + JID + '/', '/etc/passwd', '/secret.txt', '/'):
            st, h, raw = self.req('GET', t.replace(' ', '%20'))
            self.assertIn(st, (400, 404), t)
            self.assertNotIn(b'TOPSECRET', raw, t)
            self.assertTrue(json.loads(raw)['ok'] is False, t)

    def test_mutation_methods_rejected_without_change(self):
        self.put(JID, 'state.json', job_state())
        before = self.tree()
        for m in ('POST', 'PUT', 'DELETE', 'PATCH', 'OPTIONS', 'TRACE', 'CONNECT', 'FOO'):
            st, h, raw = self.req(m, '/jobs/' + JID, b'{"x":1}')
            self.assertEqual(st, 405, m)
            self.assertEqual(h['Allow'], 'GET, HEAD')
            self.assertEqual(json.loads(raw)['error']['code'], 'method_not_allowed')
        self.assertEqual(self.tree(), before)
        self.assertEqual(self.get('/jobs/' + JID)[0], 200)

    def test_read_only_no_writes(self):
        self.put(JID, 'state.json', job_state())
        self.put(GID, 'state.json', goal_state())
        before = self.tree()
        for t in ('/jobs', '/goals', '/jobs/' + JID, '/goals/' + GID, '/jobs/x'):
            self.req('GET', t)
        self.assertEqual(self.tree(), before)

    def test_missing_jobs_root(self):
        self.root.rmdir()
        self.assertEqual(self.get('/jobs')[0], 503)
        self.assertEqual(self.get('/jobs/' + JID)[0], 404)


class CliTests(unittest.TestCase):
    def parse(self, argv):
        captured = {}
        orig = cli.cmd_serve
        try:
            def fake(a):
                captured['a'] = a
                return 0
            # fn is bound at parser build time, so patch the module attribute first
            cli.cmd_serve = fake
            self.assertEqual(cli.main(argv), 0)
        finally:
            cli.cmd_serve = orig
        return captured['a']

    def test_defaults(self):
        a = self.parse(['serve'])
        self.assertEqual((a.host, a.port, a.jobs_root), ('127.0.0.1', 8765, None))
        self.assertEqual(sa.DEFAULT_HOST, '127.0.0.1')
        a = self.parse(['serve', '--jobs-root', '/x', '--port', '0'])
        self.assertEqual((a.jobs_root, a.port), ('/x', 0))

    def test_root_selection(self):
        class A:
            jobs_root = None
        old = os.environ.get('LOOPN_DUO_JOBS')
        os.environ['LOOPN_DUO_JOBS'] = '/env/root'
        try:
            self.assertEqual(str(cli.jobs_root(A)), '/env/root')
        finally:
            if old is None:
                del os.environ['LOOPN_DUO_JOBS']
            else:
                os.environ['LOOPN_DUO_JOBS'] = old

    def spawn(self, root, *extra):
        return subprocess.Popen([sys.executable, '-I', '-B', str(REPO / 'bin/loopn-duo'), 'serve',
                                 '--jobs-root', str(root), '--port', '0', *extra],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def test_serve_subprocess_and_clean_shutdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / JID).mkdir()
            (root / JID / 'state.json').write_text(json.dumps(job_state()))
            p = self.spawn(root)
            try:
                line = p.stdout.readline()
                self.assertIn('http://127.0.0.1:', line)
                port = int(line.split('http://127.0.0.1:')[1].split('/')[0])
                c = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
                c.request('GET', '/jobs/' + JID)
                r = c.getresponse()
                self.assertEqual(json.loads(r.read())['data']['id'], JID)
                c.close()
                p.send_signal(signal.SIGTERM)
                self.assertEqual(p.wait(10), 0)
            finally:
                if p.poll() is None:
                    p.kill()
                    p.wait()
                p.stdout.close()
                p.stderr.close()

    def test_bad_port(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = subprocess.run([sys.executable, '-I', '-B', str(REPO / 'bin/loopn-duo'), 'serve',
                                '--jobs-root', tmp, '--port', '70000'], capture_output=True, text=True)
            self.assertEqual(r.returncode, 2)


if __name__ == '__main__':
    unittest.main()
