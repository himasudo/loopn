"""GitHubTransport tests against an offline fake HTTP/subprocess boundary.  Nothing leaves the process."""
import base64
import json
import os
import subprocess
import sys
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.duo import github_transport as gt  # noqa: E402
from tools.duo.publisher import TransportError  # noqa: E402

TOKEN = 'ghp_SUPERSECRETTOKEN123'
REPO = 'o/r'
A, B, C = 'a' * 40, 'b' * 40, 'c' * 40


def full(url):
    return gt.API + url if url.startswith('/') else url


class FakeHTTP:
    def __init__(self):
        self.routes, self.calls = {}, []

    def on(self, method, url, status=200, body=None, headers=None):
        self.routes.setdefault((method, full(url)), []).append(
            (status, headers or {}, json.dumps(body).encode() if body is not None else b''))

    def set(self, method, url, *responses):
        self.routes[(method, full(url))] = list(responses)

    def __call__(self, method, url, headers, body, timeout):
        self.calls.append((method, url, headers, json.loads(body) if body else None))
        q = self.routes.get((method, url))
        if not q:
            raise AssertionError(f'unexpected {method} {url}')
        r = q.pop(0) if len(q) > 1 else q[0]
        if isinstance(r, BaseException):
            raise r
        return r


class FakeRunner:
    def __init__(self):
        self.calls, self.results = [], []

    def __call__(self, argv, env, timeout):
        if '--git-path' in argv:  # untrusted, credential-free probe of the work repo's object directory
            assert 'GIT_CONFIG_COUNT' not in env
            return 0, b'/w/.git/objects\n', b''
        self.calls.append((argv, env))
        r = self.results.pop(0) if self.results else (0, b'', b'')
        if isinstance(r, BaseException):
            raise r
        return r


class Base(unittest.TestCase):
    def setUp(self):
        self.http, self.run = FakeHTTP(), FakeRunner()
        self.t = gt.GitHubTransport(lambda: TOKEN, http=self.http, runner=self.run)

    def err(self, fn, *a):
        with self.assertRaises(TransportError) as cm:
            fn(*a)
        self.assertNotIn(TOKEN, str(cm.exception))
        return cm.exception.kind

    def methods(self):
        return [c[0] for c in self.http.calls]


class TestErrors(Base):
    def test_status_mapping(self):
        for status, hdr, kind in ((401, {}, 'auth'), (403, {}, 'auth'), (403, {'X-RateLimit-Remaining': '0'}, 'quota'),
                                  (429, {}, 'quota'), (500, {}, 'other')):
            http = FakeHTTP()
            http.on('GET', f'/repos/{REPO}/git/ref/heads/main', status, {'message': TOKEN}, hdr)
            t = gt.GitHubTransport(lambda: TOKEN, http=http, runner=self.run)
            self.assertEqual(self.err(t.get_branch, REPO, 'main'), kind)

    def test_timeout_and_connection_errors(self):
        url = f'/repos/{REPO}/git/ref/heads/main'
        self.http.set('GET', url, TimeoutError())
        self.assertEqual(self.err(self.t.get_branch, REPO, 'main'), 'timeout')
        self.http.set('GET', url, OSError(TOKEN))
        self.assertEqual(self.err(self.t.get_branch, REPO, 'main'), 'other')

    def test_missing_credential(self):
        t = gt.GitHubTransport(lambda: '', http=self.http, runner=self.run)
        self.assertEqual(self.err(t.get_branch, REPO, 'main'), 'auth')
        self.assertEqual(self.err(t.push_branch, '/w', REPO, 'b', A), 'auth')
        self.assertEqual(self.http.calls + self.run.calls, [])

    def test_credential_provider_failure(self):
        def boom():
            raise RuntimeError(TOKEN)
        t = gt.GitHubTransport(boom, http=self.http, runner=self.run)
        self.assertEqual(self.err(t.get_branch, REPO, 'main'), 'auth')

    def test_malformed_json_rejected(self):
        self.http.set('GET', f'/repos/{REPO}/git/ref/heads/main', (200, {}, b'<html>'))
        self.assertEqual(self.err(self.t.get_branch, REPO, 'main'), 'other')

    def test_invalid_names_never_reach_boundary(self):
        for fn, args in ((self.t.get_branch, ('bad repo', 'main')), (self.t.get_branch, (REPO, '--force')),
                         (self.t.push_branch, ('/w', REPO, 'b', 'HEAD')), (self.t.find_prs, (REPO, 'a..b'))):
            self.assertEqual(self.err(fn, *args), 'other')
        self.assertEqual(self.http.calls + self.run.calls, [])

    def test_repr_has_no_secret(self):
        self.assertNotIn(TOKEN, repr(self.t))


class TestGit(Base):
    def test_fetch_base(self):
        self.run.results = [(0, b'', b''), (0, (A + '\n').encode(), b'')]
        self.assertEqual(self.t.fetch_base('/w', REPO, 'main'), A)
        fetch, rev, imp = self.run.calls
        self.assertIn('refs/heads/main', fetch[0])
        self.assertNotIn(TOKEN, ' '.join(fetch[0]))
        self.assertIn('http.https://github.com/.extraheader', fetch[1].values())
        self.assertNotIn('GIT_CONFIG_COUNT', rev[1])
        self.assertNotIn('GIT_CONFIG_COUNT', imp[1])  # credential only on the network call

    def test_fetch_failures(self):
        for res, kind in (((128, b'', b'fatal: Authentication failed'), 'auth'),
                          ((128, b'', b'HTTP 429 rate limit'), 'quota'),
                          ((128, b'', f'boom {TOKEN}'.encode()), 'other'),
                          (subprocess.TimeoutExpired('git', 1), 'timeout')):
            self.run.results = [res]
            self.assertEqual(self.err(self.t.fetch_base, '/w', REPO, 'main'), kind)
        self.run.results = [(0, b'', b''), (0, b'not-a-sha', b'')]
        self.assertEqual(self.err(self.t.fetch_base, '/w', REPO, 'main'), 'other')

    def test_error_text_scrubbed_before_truncation(self):
        import urllib.parse
        for form in (TOKEN, base64.b64encode(f'x-access-token:{TOKEN}'.encode()).decode(),
                     urllib.parse.quote(TOKEN, safe='')):
            self.run.results = [(128, b'', ('x' * 190 + form).encode())]
            with self.assertRaises(TransportError) as cm:
                self.t.fetch_base('/w', REPO, 'main')
            self.assertNotIn(TOKEN[:8], str(cm.exception))
            self.assertNotIn(form[:8], str(cm.exception))
            http = FakeHTTP()
            http.on('GET', f'/repos/{REPO}/git/ref/heads/main', 500, {'message': 'y' * 90 + form})
            t = gt.GitHubTransport(lambda: TOKEN, http=http, runner=self.run)
            with self.assertRaises(TransportError) as cm:
                t.get_branch(REPO, 'main')
            self.assertNotIn(form[:8], str(cm.exception))

    def test_push_is_exact_and_non_force(self):
        self.t.push_branch('/w', REPO, 'duo/x', A)
        argv, env = self.run.calls[-1]
        self.assertIn(f'{A}:refs/heads/duo/x', argv)
        self.assertEqual([a for a in argv if a.startswith('+') or 'force' in a], [])
        self.assertNotIn(TOKEN, ' '.join(argv))
        self.assertEqual(env['GIT_TERMINAL_PROMPT'], '0')

    def test_push_failures(self):
        for res, kind in (((1, b'', b'! [rejected] (non-fast-forward)'), 'other'),
                          ((128, b'', b'remote: Permission denied'), 'auth'),
                          (subprocess.TimeoutExpired('git', 1), 'timeout')):
            self.run.results = [res]
            self.assertEqual(self.err(self.t.push_branch, '/w', REPO, 'b', A), kind)


def ref(branch, sha):
    return {'ref': f'refs/heads/{branch}', 'object': {'sha': sha}}


class TestBranch(Base):
    def test_get_branch(self):
        self.http.on('GET', f'/repos/{REPO}/git/ref/heads/main', body=ref('main', A))
        self.assertEqual(self.t.get_branch(REPO, 'main'), A)
        self.assertEqual(self.http.calls[0][2]['Authorization'], f'Bearer {TOKEN}')

    def test_missing_branch(self):
        self.http.on('GET', f'/repos/{REPO}/git/ref/heads/x', 404, {'message': 'Not Found'})
        self.assertIsNone(self.t.get_branch(REPO, 'x'))

    def test_inexact_ref_rejected(self):
        self.http.on('GET', f'/repos/{REPO}/git/ref/heads/ma', body=[ref('main', A)])
        self.assertEqual(self.err(self.t.get_branch, REPO, 'ma'), 'other')
        self.http.on('GET', f'/repos/{REPO}/git/ref/heads/mb', body=ref('other', A))
        self.assertEqual(self.err(self.t.get_branch, REPO, 'mb'), 'other')


def pull(n, head=A, ref_='br', state='open', merged_at=None):
    return {'number': n, 'state': state, 'merged_at': merged_at,
            'head': {'ref': ref_, 'sha': head, 'repo': {'full_name': REPO}},
            'base': {'ref': 'main', 'repo': {'full_name': REPO}}}


PULLS = f'/repos/{REPO}/pulls?state=all&head=o:br&per_page=100'


class TestPRs(Base):
    def test_pagination_and_approvals(self):
        nxt = gt.API + PULLS + '&page=2'
        self.http.on('GET', PULLS, body=[pull(1, state='closed', merged_at='t')],
                     headers={'Link': f'<{nxt}>; rel="next"'})
        self.http.on('GET', nxt, body=[pull(2)])
        self.http.on('GET', f'/repos/{REPO}/pulls/2/reviews?per_page=100', body=[
            {'user': {'login': 'u1'}, 'state': 'APPROVED', 'commit_id': A},
            {'user': {'login': 'u2'}, 'state': 'APPROVED', 'commit_id': B},  # stale revision
            {'user': {'login': 'u3'}, 'state': 'APPROVED', 'commit_id': A},
            {'user': {'login': 'u3'}, 'state': 'CHANGES_REQUESTED', 'commit_id': A},
            {'user': {'login': 'u4'}, 'state': 'COMMENTED', 'commit_id': A}])
        for u in ('u1', 'u3'):
            self.http.on('GET', f'/repos/{REPO}/collaborators/{u}/permission', body={'permission': 'write'})
        prs = self.t.find_prs(REPO, 'br')
        self.assertEqual([(p['number'], p['state'], p['merged'], p['approvals']) for p in prs],
                         [(1, 'merged', True, 0), (2, 'open', False, 1)])
        self.assertEqual(prs[1]['base_repo'], REPO)
        self.assertEqual(prs[1]['head_sha'], A)

    def test_page_failure_is_not_partial(self):
        nxt = gt.API + PULLS + '&page=2'
        self.http.on('GET', PULLS, body=[pull(1)], headers={'Link': f'<{nxt}>; rel="next"'})
        self.http.on('GET', nxt, 429, {'message': 'x'})
        self.assertEqual(self.err(self.t.find_prs, REPO, 'br'), 'quota')

    def test_loop_page_cap_and_foreign_link(self):
        self.http.on('GET', PULLS, body=[], headers={'Link': f'<{gt.API + PULLS}>; rel="next"'})
        self.assertEqual(self.err(self.t.find_prs, REPO, 'br'), 'other')
        self.http.routes.clear()
        self.http.on('GET', PULLS, body=[], headers={'Link': '<https://evil.example/x>; rel="next"'})
        self.assertEqual(self.err(self.t.find_prs, REPO, 'br'), 'other')
        self.assertTrue(all(c[1].startswith(gt.API) for c in self.http.calls))
        t = gt.GitHubTransport(lambda: TOKEN, http=self.http, runner=self.run, max_pages=1)
        self.http.routes.clear()
        self.http.on('GET', PULLS, body=[], headers={'Link': f'<{gt.API}/repos/{REPO}/pulls?page=2>; rel="next"'})
        self.assertEqual(self.err(t.find_prs, REPO, 'br'), 'other')

    def test_malformed_records(self):
        self.http.on('GET', PULLS, body=[{'number': 1}])
        self.assertEqual(self.err(self.t.find_prs, REPO, 'br'), 'other')
        self.http.routes.clear()
        self.http.on('GET', PULLS, body={'message': 'oops'})
        self.assertEqual(self.err(self.t.find_prs, REPO, 'br'), 'other')

    def test_create_pr(self):
        self.http.on('POST', f'/repos/{REPO}/pulls', 201, {'number': 7})
        self.assertEqual(self.t.create_pr(REPO, 'main', 'br', 't', 'b'), 7)
        self.assertEqual(self.http.calls[0][3]['head'], 'br')
        self.assertEqual(self.http.calls[0][3]['base'], 'main')

    def test_create_pr_failures(self):
        self.http.on('POST', f'/repos/{REPO}/pulls', 422, {'message': 'exists'})
        self.assertEqual(self.err(self.t.create_pr, REPO, 'main', 'br', 't', 'b'), 'other')
        self.http.set('POST', f'/repos/{REPO}/pulls', TimeoutError())
        self.assertEqual(self.err(self.t.create_pr, REPO, 'main', 'br', 't', 'b'), 'timeout')


PROT = f'/repos/{REPO}/branches/main/protection'
RULES = f'/repos/{REPO}/rules/branches/main?per_page=100'


class TestRules(Base):
    def rules(self, prot=None, rules=()):
        self.http.routes.clear()
        if prot is None:
            self.http.on('GET', PROT, 404, {'message': 'Branch not protected'})
        else:
            self.http.on('GET', PROT, 200, prot)
        self.http.on('GET', RULES, body=list(rules))
        return self.t.get_rules(REPO, 'main')

    def test_unprotected(self):
        self.assertEqual(self.rules(), {'complete': True, 'unsupported': [], 'required_checks': [],
                                        'required_approvals': 0, 'allowed_merge_methods': None})

    def test_supported_protection_and_ruleset(self):
        r = self.rules({'required_status_checks': {'contexts': ['ci'], 'checks': [{'context': 'lint', 'app_id': -1}]},
                        'required_pull_request_reviews': {'required_approving_review_count': 1},
                        'allow_force_pushes': {'enabled': False}},
                       [{'type': 'pull_request', 'parameters': {'required_approving_review_count': 2}},
                        {'type': 'required_status_checks',
                         'parameters': {'required_status_checks': [{'context': 'unit'}]}},
                        {'type': 'non_fast_forward'}])
        self.assertEqual((r['complete'], r['required_checks'], r['required_approvals']),
                         (True, ['ci', 'lint', 'unit'], 2))

    def test_unsupported_protections_incomplete(self):
        for prot in ({'required_signatures': {'enabled': True}}, {'required_linear_history': {'enabled': True}},
                     {'restrictions': {'users': []}}, {'brand_new_rule': {}},
                     {'required_pull_request_reviews': {'require_code_owner_reviews': True}},
                     {'required_pull_request_reviews': {'dismissal_restrictions': {'users': [1]}}},
                     {'required_status_checks': {'checks': [{'context': 'x', 'app_id': 5}]}}):
            r = self.rules(prot)
            self.assertFalse(r['complete'], prot)
            self.assertTrue(r['unsupported'])

    def test_unknown_nested_requirements_incomplete(self):
        for prot in ({'required_pull_request_reviews': {'required_approving_review_count': 1, 'new_req': True}},
                     {'required_status_checks': {'contexts': ['ci'], 'new_req': True}}):
            self.assertFalse(self.rules(prot)['complete'], prot)
        for rule in ({'type': 'pull_request', 'parameters': {'new_req': 1}},
                     {'type': 'required_status_checks', 'parameters': {'required_status_checks': [], 'x': 1}},
                     {'type': 'required_status_checks',
                      'parameters': {'required_status_checks': [{'context': 'a', 'new_req': 1}]}},
                     {'type': 'deletion', 'parameters': {'x': 1}}):
            self.assertFalse(self.rules(None, [rule])['complete'], rule)

    def test_unsupported_rulesets_incomplete(self):
        for rule in ({'type': 'merge_queue'}, {'type': 'required_signatures'}, {'type': 'workflows'},
                     {'type': 'pull_request', 'parameters': {'require_last_push_approval': True}},
                     {'type': 'required_status_checks',
                      'parameters': {'required_status_checks': [{'context': 'x', 'integration_id': 1}]}},
                     {'nope': 1}):
            self.assertFalse(self.rules(None, [rule])['complete'], rule)

    def test_unobservable_protection(self):
        self.http.on('GET', PROT, 404, {'message': 'Not Found'})
        self.http.on('GET', RULES, body=[])
        self.assertFalse(self.t.get_rules(REPO, 'main')['complete'])

    def test_protection_permission_failure(self):
        self.http.on('GET', PROT, 403, {'message': 'Resource not accessible'})
        self.assertEqual(self.err(self.t.get_rules, REPO, 'main'), 'auth')

    def test_ruleset_pagination_error(self):
        self.http.on('GET', PROT, 404, {'message': 'Branch not protected'})
        nxt = gt.API + RULES + '&page=2'
        self.http.on('GET', RULES, body=[], headers={'Link': f'<{nxt}>; rel="next"'})
        self.http.on('GET', nxt, 500, {})
        self.assertEqual(self.err(self.t.get_rules, REPO, 'main'), 'other')


def runs(*rs):
    return {'total_count': len(rs), 'check_runs': [{'name': n, 'status': s, 'conclusion': c} for n, s, c in rs]}


class TestChecks(Base):
    base = f'/repos/{REPO}/commits/{A}'

    def test_checks(self):
        nxt = gt.API + self.base + '/check-runs?per_page=100&page=2'
        self.http.on('GET', self.base + '/check-runs?per_page=100',
                     body=runs(('a', 'completed', 'success'), ('b', 'in_progress', None)),
                     headers={'Link': f'<{nxt}>; rel="next"'})
        self.http.on('GET', nxt, body=runs(('c', 'completed', 'neutral'), ('a', 'completed', 'failure'),
                                           ('d', 'completed', 'success')))
        self.http.on('GET', self.base + '/statuses?per_page=100', body=[
            {'context': 'd', 'state': 'failure'}, {'context': 'd', 'state': 'success'},
            {'context': 'e', 'state': 'success'}, {'context': 'f', 'state': 'pending'}])
        self.assertEqual(self.t.get_checks(REPO, A), {'a': 'failure', 'b': 'pending', 'c': 'failure', 'd': 'failure',
                                                      'e': 'success', 'f': 'pending'})

    def test_check_failures(self):
        url = self.base + '/check-runs?per_page=100'
        self.http.on('GET', url, 401, {})
        self.assertEqual(self.err(self.t.get_checks, REPO, A), 'auth')
        self.http.routes.clear()
        self.http.on('GET', url, body={'check_runs': 'x'})
        self.assertEqual(self.err(self.t.get_checks, REPO, A), 'other')
        self.http.routes.clear()
        self.http.on('GET', url, body=runs())
        self.http.on('GET', self.base + '/statuses?per_page=100', body=[{'state': 'success'}])
        self.assertEqual(self.err(self.t.get_checks, REPO, A), 'other')
        self.assertEqual(self.err(self.t.get_checks, REPO, 'HEAD'), 'other')


PR = f'/repos/{REPO}/pulls/5'
STRICT = {'required_status_checks': {'strict': True, 'contexts': []}, 'enforce_admins': {'enabled': True}}


class TestMerge(Base):
    def setUp(self):
        super().setUp()
        self.t = gt.GitHubTransport(lambda: TOKEN, http=self.http, runner=self.run, base_pinner=lambda *a: True)
        self.http.on('GET', PR, body=pull(5, A))
        self.http.on('GET', f'/repos/{REPO}/git/ref/heads/main', body=ref('main', B))
        self.http.on('GET', f'/repos/{REPO}/branches/main/protection', body={})
        self.http.on('GET', f'/repos/{REPO}/rules/branches/main?per_page=100', body=[])
        self.http.on('PUT', PR + '/merge', body={'merged': True, 'sha': C})

    def test_behind_base_with_bypass_capable_token_fails_closed(self):
        # A does not include pinned base B. A bypass token and successful atomic
        # pinner must not substitute for independent ancestry verification.
        for protection, rules in (
                (STRICT, []),
                ({}, [{'type': 'required_status_checks', 'parameters': {
                    'strict_required_status_checks_policy': True,
                    'required_status_checks': []}}])):
            with self.subTest(protection=protection, rules=rules):
                self.http.calls.clear()
                self.http.set('GET', PROT, (200, {}, json.dumps(protection).encode()))
                self.http.set('GET', RULES, (200, {}, json.dumps(rules).encode()))
                with self.assertRaisesRegex(TransportError, 'unsupported'):
                    self.t.merge_pr(REPO, 5, A, B, 'squash')
                self.assertNotIn('PUT', self.methods())

    def test_merge_pins_head_and_base(self):
        self.assertEqual(self.t.merge_pr(REPO, 5, A, B, 'squash'), C)
        put = [c for c in self.http.calls if c[0] == 'PUT'][0]
        self.assertEqual(put[3], {'sha': A, 'merge_method': 'squash'})
        self.assertEqual(self.methods(), ['GET', 'GET', 'GET', 'GET', 'PUT'])

    def test_unsupported_or_unobservable_protection_blocks_put(self):
        bad = ({'required_signatures': {'enabled': True}}, {'brand_new': 1},
               {'required_status_checks': {'checks': [{'context': 'ci', 'app_id': -1, 'new_requirement': True}]}})
        for prot in bad:
            self.http.set('GET', f'/repos/{REPO}/branches/main/protection', (200, {}, json.dumps(prot).encode()))
            self.assertEqual(self.err(self.t.merge_pr, REPO, 5, A, B, 'squash'), 'other')
        self.http.set('GET', f'/repos/{REPO}/branches/main/protection', (404, {}, b'{"message": "nope"}'))
        self.assertEqual(self.err(self.t.merge_pr, REPO, 5, A, B, 'squash'), 'other')
        self.http.set('GET', f'/repos/{REPO}/branches/main/protection', (200, {}, json.dumps(STRICT).encode()))
        self.http.set('GET', f'/repos/{REPO}/rules/branches/main?per_page=100',
                      (200, {}, json.dumps([{'type': 'merge_queue'}]).encode()))
        self.assertEqual(self.err(self.t.merge_pr, REPO, 5, A, B, 'squash'), 'other')
        self.assertNotIn('PUT', self.methods())

    def test_required_checks_and_approvals_enforced_before_put(self):
        prot = {'required_status_checks': {'contexts': ['ci']},
                'required_pull_request_reviews': {'required_approving_review_count': 1}}
        self.http.set('GET', f'/repos/{REPO}/branches/main/protection', (200, {}, json.dumps(prot).encode()))
        base = f'/repos/{REPO}/commits/{A}'
        self.http.on('GET', base + '/check-runs?per_page=100', body={'check_runs': [
            {'name': 'ci', 'status': 'completed', 'conclusion': 'failure'}]})
        self.http.on('GET', base + '/statuses?per_page=100', body=[])
        self.http.on('GET', PR + '/reviews?per_page=100', body=[])
        self.assertEqual(self.err(self.t.merge_pr, REPO, 5, A, B, 'squash'), 'other')
        self.http.set('GET', base + '/check-runs?per_page=100', (200, {}, json.dumps({'check_runs': [
            {'name': 'ci', 'status': 'completed', 'conclusion': 'success'}]}).encode()))
        self.assertEqual(self.err(self.t.merge_pr, REPO, 5, A, B, 'squash'), 'other')  # no approval
        self.assertNotIn('PUT', self.methods())
        self.http.set('GET', PR + '/reviews?per_page=100', (200, {}, json.dumps([
            {'user': {'login': 'u'}, 'state': 'APPROVED', 'commit_id': A}]).encode()))
        perm = f'/repos/{REPO}/collaborators/u/permission'
        for resp in ((200, {}, b'{"permission": "read"}'), (200, {}, b'{"permission": "triage"}'),
                     (200, {}, b'{}'), (404, {}, b'{"message": "x"}'), (403, {}, b'{"message": "x"}'),
                     (429, {}, b'{"message": "x"}'), TimeoutError()):
            self.http.set('GET', perm, resp)
            self.assertIn(self.err(self.t.merge_pr, REPO, 5, A, B, 'squash'), ('other', 'auth', 'quota', 'timeout'))
        self.assertNotIn('PUT', self.methods())
        self.http.set('GET', perm, (200, {}, b'{"permission": "write"}'))
        self.assertEqual(self.t.merge_pr(REPO, 5, A, B, 'squash'), C)

    def test_disallowed_merge_method_never_reaches_put(self):
        rules = f'/repos/{REPO}/rules/branches/main?per_page=100'
        pr = lambda m: json.dumps([{'type': 'pull_request', 'parameters': {'allowed_merge_methods': m}}]).encode()
        self.http.set('GET', rules, (200, {}, pr(['squash'])))
        for method in ('merge', 'rebase'):
            self.assertEqual(self.err(self.t.merge_pr, REPO, 5, A, B, method), 'other')
        self.assertNotIn('PUT', self.methods())
        self.http.set('GET', rules, (200, {}, json.dumps([
            {'type': 'pull_request', 'parameters': {'allowed_merge_methods': ['squash', 'merge']}},
            {'type': 'pull_request', 'parameters': {'allowed_merge_methods': ['rebase', 'merge']}}]).encode()))
        self.assertEqual(self.err(self.t.merge_pr, REPO, 5, A, B, 'squash'), 'other')
        self.http.set('GET', rules, (200, {}, pr('squash')))
        self.assertEqual(self.err(self.t.merge_pr, REPO, 5, A, B, 'squash'), 'other')  # malformed
        self.assertNotIn('PUT', self.methods())
        self.http.set('GET', rules, (200, {}, pr(['squash'])))
        self.assertEqual(self.t.merge_pr(REPO, 5, A, B, 'squash'), C)

    def test_stale_head_refused_before_put(self):
        self.assertEqual(self.err(self.t.merge_pr, REPO, 5, C, B, 'squash'), 'other')
        self.assertNotIn('PUT', self.methods())

    def test_moved_base_refused_before_put(self):
        self.assertEqual(self.err(self.t.merge_pr, REPO, 5, A, C, 'squash'), 'other')
        self.assertNotIn('PUT', self.methods())

    def test_closed_or_merged_or_foreign_pr_refused(self):
        foreign = pull(5, A)
        foreign['base']['repo']['full_name'] = 'x/y'
        for p in (pull(5, A, state='closed'), pull(5, A, state='closed', merged_at='t'), foreign):
            self.http.set('GET', PR, (200, {}, json.dumps(p).encode()))
            self.assertEqual(self.err(self.t.merge_pr, REPO, 5, A, B, 'squash'), 'other')
        self.assertNotIn('PUT', self.methods())

    def test_invalid_request_arguments(self):
        for args in ((REPO, 5, 'HEAD', B, 'squash'), (REPO, 5, A, 'main', 'squash'), (REPO, 5, A, B, 'fast'),
                     (REPO, '5', A, B, 'squash'), (REPO, True, A, B, 'squash')):
            self.assertEqual(self.err(self.t.merge_pr, *args), 'other')
        self.assertEqual(self.http.calls, [])

    def test_server_rejections_and_ambiguity(self):
        for status, kind in ((409, 'other'), (405, 'other'), (403, 'auth'), (429, 'quota')):
            self.http.set('PUT', PR + '/merge', (status, {}, b'{"message": "no"}'))
            self.assertEqual(self.err(self.t.merge_pr, REPO, 5, A, B, 'squash'), kind)
        self.http.set('PUT', PR + '/merge', TimeoutError())
        self.assertEqual(self.err(self.t.merge_pr, REPO, 5, A, B, 'squash'), 'timeout')

    def test_unconfirmed_merge_response(self):
        for body in ({'merged': False, 'sha': C}, {'merged': True}, []):
            self.http.set('PUT', PR + '/merge', (200, {}, json.dumps(body).encode()))
            self.assertEqual(self.err(self.t.merge_pr, REPO, 5, A, B, 'squash'), 'other')


    def test_unpinnable_base_refused(self):
        # no pinner / a pinner that says no or raises: never reaches the PUT, even with strict protection
        # (a base that advanced to an ancestor of the candidate would still look up to date)
        for pinner in (None, lambda *a: False, lambda *a: 1, self._boom):
            t = gt.GitHubTransport(lambda: TOKEN, http=self.http, runner=self.run, base_pinner=pinner)
            self.assertEqual(self.err(t.merge_pr, REPO, 5, A, B, 'squash'), 'other')
        self.assertNotIn('PUT', self.methods())

    @staticmethod
    def _boom(*a):
        raise RuntimeError('x')

    def test_pinner_receives_exact_base(self):
        seen = []
        t = gt.GitHubTransport(lambda: TOKEN, http=self.http, runner=self.run,
                               base_pinner=lambda *a: seen.append(a) or True)
        t.merge_pr(REPO, 5, A, B, 'squash')
        self.assertEqual(seen, [(REPO, 'main', B)])


class TestRedirects(unittest.TestCase):
    def test_redirects_are_refused(self):
        import urllib.error
        import urllib.request
        h = gt._NoRedirect()
        req = urllib.request.Request('https://api.github.com/x', headers={'Authorization': 'Bearer s'})
        for new in ('https://evil.example/x', 'http://api.github.com/x', 'https://api.github.com/y'):
            with self.assertRaises(urllib.error.HTTPError):
                h.redirect_request(req, None, 302, 'Found', {}, new)
        kinds = [type(x) for x in gt._OPENER.handlers]
        self.assertIn(gt._NoRedirect, kinds)
        self.assertNotIn(urllib.request.HTTPRedirectHandler, kinds)


class TestSecrets(Base):
    def _env(self, call):
        return call[1]

    def test_git_isolated_from_repository_config(self):
        self.t.push_branch('/w', REPO, 'b', A)
        argv, env = self.run.calls[-1]
        self.assertNotIn('-C', argv)
        self.assertIn('--no-verify', argv)
        self.assertIn('GIT_DIR', env)
        self.assertNotEqual(env['GIT_DIR'], '/w/.git')
        cfg = {env[f'GIT_CONFIG_KEY_{i}']: env[f'GIT_CONFIG_VALUE_{i}'] for i in range(int(env['GIT_CONFIG_COUNT']))}
        self.assertEqual(cfg['core.hooksPath'], os.devnull)
        self.assertEqual(cfg['credential.helper'], '')
        self.assertIn('http.https://github.com/.extraheader', cfg)
        self.assertEqual(env['GIT_ALLOW_PROTOCOL'], 'https')
        self.assertEqual(env['GIT_CONFIG_GLOBAL'], os.devnull)

    def test_fetch_uses_private_gitdir_and_credential_free_import(self):
        self.run.results = [(0, b'', b''), (0, (A + '\n').encode(), b'')]
        self.assertEqual(self.t.fetch_base('/w', REPO, 'main'), A)
        creds = [c for c in self.run.calls if 'GIT_CONFIG_COUNT' in c[1]]
        self.assertEqual(len(creds), 1)
        self.assertNotIn('-C', creds[0][0])
        for argv, env in self.run.calls:
            if 'GIT_CONFIG_COUNT' not in env:
                self.assertFalse(any(TOKEN in v for v in env.values()))

    def test_inherited_trace_and_loader_settings_never_reach_git(self):
        hostile = {'GIT_TRACE': '/trace', 'GIT_TRACE_CURL': '/curl-trace',
                   'GIT_CURL_VERBOSE': '1', 'GIT_TRACE_REDACT': '0',
                   'GIT_TRACE2_EVENT': '/events', 'GIT_TRACE2_PERF': '/perf',
                   'GIT_TRACE2_CONFIG_PARAMS': 'http.*.extraheader',
                   'GIT_TRACE2_ENV_VARS': 'GIT_CONFIG_VALUE_4',
                   'GIT_CONFIG_PARAMETERS': "'trace2.eventTarget=/trace'",
                   'LD_PRELOAD': '/evil.so', 'HOME': '/untrusted', 'PATH': '/evil'}
        with mock.patch.dict(os.environ, hostile):
            self.t.push_branch('/w', REPO, 'b', A)
            self.run.results = [(0, b'', b''), (0, (A + '\n').encode(), b'')]
            self.t.fetch_base('/w', REPO, 'main')
        for argv, env in self.run.calls:
            self.assertEqual(env['PATH'], '/usr/bin:/bin')
            for key in hostile.keys() - {'PATH'}:
                self.assertNotIn(key, env)
            self.assertFalse(any(k.startswith('GIT_TRACE') for k in env))

    def test_repo_env_is_stripped(self):
        os.environ['GIT_CONFIG_PARAMETERS'] = "'core.hooksPath=/evil'"
        self.addCleanup(os.environ.pop, 'GIT_CONFIG_PARAMETERS')
        self.t.push_branch('/w', REPO, 'b', A)
        self.assertNotIn('GIT_CONFIG_PARAMETERS', self.run.calls[-1][1])

    def test_token_only_in_trusted_boundary(self):
        self.t.push_branch('/w', REPO, 'b', A)
        argv, env = self.run.calls[-1]
        self.assertNotIn(TOKEN, ' '.join(argv))
        enc = base64.b64encode(f'x-access-token:{TOKEN}'.encode()).decode()
        self.assertTrue(any(enc in v for v in env.values()))

    def test_default_env_has_no_ambient_credentials(self):
        os.environ['GITHUB_TOKEN'] = 'ambient'
        self.addCleanup(os.environ.pop, 'GITHUB_TOKEN')
        self.t.push_branch('/w', REPO, 'b', A)
        self.assertNotIn('GITHUB_TOKEN', self.run.calls[-1][1])


if __name__ == '__main__':
    unittest.main()
