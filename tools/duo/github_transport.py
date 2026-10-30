"""Fail-closed GitHub implementation of publisher.Transport (trusted Duo process only).

Two injectable boundaries keep this testable offline:
  http(method, url, headers, body, timeout) -> (status, response_headers, body_bytes)
  runner(argv, env, timeout)                -> (returncode, stdout_bytes, stderr_bytes)
The credential is obtained from `token_provider()` only inside an operation, handed to the boundary
solely as an Authorization header / a subprocess environment, and scrubbed from every error.
Anything unsupported, truncated or ambiguous raises TransportError (or reports complete=False).
"""
import base64
import contextlib
import json
import os
import re
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request

from pathlib import Path

from .publisher import TransportError, Transport

API = 'https://api.github.com'
MAX_PAGES = 50
PER_PAGE = 100
_REPO = re.compile(r'^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')
_BRANCH = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_./-]*$')
_SHA = re.compile(r'^[0-9a-f]{40}$')
_NEXT = re.compile(r'<([^>]+)>\s*;\s*rel="next"')
_RANK = {'success': 0, 'pending': 1, 'failure': 2}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: the default handler would replay the Authorization header at the new location."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, 'redirect refused', headers, fp)


_OPENER = urllib.request.build_opener(_NoRedirect)


def _default_http(method, url, headers, body, timeout):
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with _OPENER.open(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def _default_runner(argv, env, timeout):
    p = subprocess.run(argv, capture_output=True, env=env, timeout=timeout)
    return p.returncode, p.stdout, p.stderr


def _check(value, pattern, what):
    if not isinstance(value, str) or not pattern.match(value) or '..' in value or value.endswith(('/', '.lock')):
        raise TransportError('other', f'invalid {what}')
    return value


class GitHubTransport(Transport):
    def __init__(self, token_provider, *, http=_default_http, runner=_default_runner, api=API,
                 git_host='https://github.com', timeout=60, max_pages=MAX_PAGES, base_pinner=None):
        # base_pinner(repo, base_ref, expected_base) -> True only if the server will atomically reject the merge
        # unless the base is still expected_base (GitHub's merge endpoint cannot); absent => merging is refused
        self._base_pinner = base_pinner
        self._token_provider, self._http, self._runner = token_provider, http, runner
        self._api, self._git_host = api.rstrip('/'), git_host.rstrip('/')
        self._timeout, self._max_pages = timeout, max_pages

    def __repr__(self):
        return f'GitHubTransport({self._api})'

    # -- plumbing ------------------------------------------------------------------------
    def _token(self):
        try:
            tok = self._token_provider()
        except Exception:
            raise TransportError('auth', 'credential unavailable')
        if not isinstance(tok, str) or not tok.strip():
            raise TransportError('auth', 'credential unavailable')
        return tok

    @staticmethod
    def _scrub(text, token):
        text = text if isinstance(text, str) else repr(text)
        for secret in (token, base64.b64encode(f'x-access-token:{token}'.encode()).decode(),
                       urllib.parse.quote(token or '', safe=''), urllib.parse.quote_plus(token or '')):
            if secret:
                text = text.replace(secret, '***')
        return text

    def _request(self, method, path, body=None, allow=()):
        """-> (status, headers, parsed json).  2xx and `allow` statuses are returned, the rest raised."""
        token = self._token()
        url = path if path.startswith('http') else self._api + path
        if not url.startswith(self._api + '/'):
            raise TransportError('other', 'refusing to follow a foreign URL')
        headers = {'Authorization': f'Bearer {token}', 'Accept': 'application/vnd.github+json',
                   'X-GitHub-Api-Version': '2022-11-28', 'User-Agent': 'duo-publisher'}
        data = None if body is None else json.dumps(body).encode()
        if data is not None:
            headers['Content-Type'] = 'application/json'
        try:
            status, rh, raw = self._http(method, url, headers, data, self._timeout)
        except (TimeoutError, subprocess.TimeoutExpired):
            raise TransportError('timeout', f'{method} {path} timed out; outcome unknown')
        except OSError as e:
            if 'timed out' in str(e).lower():
                raise TransportError('timeout', f'{method} {path} timed out; outcome unknown')
            raise TransportError('other', self._scrub(f'{method} {path}: {type(e).__name__}', token))
        rh = {str(k).lower(): str(v) for k, v in (rh or {}).items()}
        good = 200 <= status < 300 or status in allow
        try:
            parsed = json.loads(raw) if raw else None
        except ValueError:
            parsed = None
            if good and status != 204:
                raise TransportError('other', f'{method} {path}: malformed response')
        if good:
            return status, rh, parsed
        msg = parsed.get('message', '') if isinstance(parsed, dict) else ''
        low = str(msg).lower()
        if status == 429 or (status == 403 and (rh.get('x-ratelimit-remaining') == '0' or 'retry-after' in rh
                                                or 'rate limit' in low or 'abuse' in low)):
            raise TransportError('quota', self._scrub(f'{method} {path}: HTTP {status}', token))
        if status in (401, 403):
            raise TransportError('auth', self._scrub(f'{method} {path}: HTTP {status}', token))
        raise TransportError('other', f'{self._scrub(f"{method} {path}: HTTP {status} {msg}", token)[:200]}')

    def _pages(self, path, key=None):
        """All items of a paginated list; a truncated or looping walk is an error, never a partial list."""
        url, seen, items = f'{path}{"&" if "?" in path else "?"}per_page={PER_PAGE}', set(), []
        for _ in range(self._max_pages):
            if url in seen:
                raise TransportError('other', f'pagination loop at {path}')
            seen.add(url)
            _, rh, body = self._request('GET', url)
            page = body.get(key) if key and isinstance(body, dict) else body
            if not isinstance(page, list):
                raise TransportError('other', f'unexpected response shape for {path}')
            items += page
            m = _NEXT.search(rh.get('link', ''))
            if not m:
                return items
            url = m.group(1)
        raise TransportError('other', f'{path} has more than {self._max_pages} pages; refusing partial data')

    def _git(self, args, with_token, git_dir=None):
        """Use only fixed trusted process settings, never ambient Git/trace/loader settings.

        Credentialed runs use a private empty git dir, HTTPS only, and a scoped header.
        The same environment isolation applies to credential-free object discovery/import.
        """
        env = {'PATH': '/usr/bin:/bin', 'LC_ALL': 'C',
               'GIT_TERMINAL_PROMPT': '0', 'GIT_CONFIG_NOSYSTEM': '1',
               'GIT_CONFIG_GLOBAL': os.devnull}
        token = ''
        argv = ['git']
        if git_dir:
            env['GIT_DIR'] = str(git_dir)
        if with_token:
            token = self._token()
            basic = base64.b64encode(f'x-access-token:{token}'.encode()).decode()
            cfg = [('core.hooksPath', os.devnull), ('credential.helper', ''), ('core.fsmonitor', 'false'),
                   ('http.proxy', ''), (f'http.{self._git_host}/.extraheader', f'Authorization: Basic {basic}')]
            env.update({'GIT_CONFIG_COUNT': str(len(cfg)), 'GIT_ALLOW_PROTOCOL': 'https', 'GIT_TERMINAL_PROMPT': '0'})
            for i, (k, v) in enumerate(cfg):
                env[f'GIT_CONFIG_KEY_{i}'], env[f'GIT_CONFIG_VALUE_{i}'] = k, v
        verb = next((a for a in args if a in ('fetch', 'push', 'rev-parse')), 'command')
        try:
            rc, out, err = self._runner([*argv, *args], env, self._timeout)
        except (TimeoutError, subprocess.TimeoutExpired):
            raise TransportError('timeout', f'git {verb} timed out; outcome unknown')
        except OSError as e:
            raise TransportError('other', f'git {verb}: {type(e).__name__}')
        if rc:
            text = self._scrub(err.decode(errors='replace').strip(), token)[:200]
            low = text.lower()
            kind = ('auth' if any(w in low for w in ('authentication', 'permission denied', 'could not read username',
                                                      'invalid credentials', '403', '401')) else
                    'quota' if 'rate limit' in low or '429' in low else 'other')
            raise TransportError(kind, f'git {verb} failed: {text}')
        return out.decode(errors='replace').strip()

    @contextlib.contextmanager
    def _trusted_gitdir(self, work_repo):
        """A throw-away git dir that borrows the work repo's objects read-only but none of its config or hooks."""
        objects = self._git(['-C', str(work_repo), 'rev-parse', '--path-format=absolute', '--git-path', 'objects'],
                            False)
        if not objects.startswith('/'):
            raise TransportError('other', 'cannot locate work repository objects')
        with tempfile.TemporaryDirectory(prefix='duo-git-') as d:
            root = Path(d)
            (root / 'objects' / 'info').mkdir(parents=True)
            (root / 'objects' / 'pack').mkdir()
            (root / 'refs').mkdir()
            (root / 'HEAD').write_text('ref: refs/heads/main\n')
            (root / 'config').write_text('[core]\n\trepositoryformatversion = 0\n')
            (root / 'objects' / 'info' / 'alternates').write_text(objects + '\n')
            yield root

    # -- Transport -----------------------------------------------------------------------
    def fetch_base(self, work_repo, repo, branch):
        _check(repo, _REPO, 'repo')
        _check(branch, _BRANCH, 'branch')
        with self._trusted_gitdir(work_repo) as gd:
            self._git(['fetch', '--no-tags', '-q', f'{self._git_host}/{repo}.git', f'refs/heads/{branch}'], True, gd)
            sha = self._git(['rev-parse', '--verify', 'FETCH_HEAD^{commit}'], False, gd)
            if not _SHA.match(sha):
                raise TransportError('other', 'fetch produced no commit')
            # credential-free local import of the fetched commit into the work repository
            self._git(['-C', str(work_repo), 'fetch', '--no-tags', '-q', str(gd), sha], False)
        return sha

    def get_branch(self, repo, branch):
        _check(repo, _REPO, 'repo')
        _check(branch, _BRANCH, 'branch')
        status, _, body = self._request('GET', f'/repos/{repo}/git/ref/heads/{branch}', allow=(404,))
        if status == 404:
            return None
        obj = body.get('object') if isinstance(body, dict) else None
        sha = obj.get('sha') if isinstance(obj, dict) else None
        if not isinstance(body, dict) or body.get('ref') != f'refs/heads/{branch}' or not _SHA.match(str(sha)):
            raise TransportError('other', 'unexpected ref response')
        return sha

    def push_branch(self, work_repo, repo, branch, sha):
        _check(repo, _REPO, 'repo')
        _check(branch, _BRANCH, 'branch')
        _check(sha, _SHA, 'sha')
        # no '+' prefix and no --force: the remote rejects anything but a create/fast-forward
        with self._trusted_gitdir(work_repo) as gd:
            self._git(['push', '--porcelain', '--no-verify', f'{self._git_host}/{repo}.git',
                       f'{sha}:refs/heads/{branch}'], True, gd)

    def find_prs(self, repo, head_branch):
        _check(repo, _REPO, 'repo')
        _check(head_branch, _BRANCH, 'branch')
        out = []
        for p in self._pages(f'/repos/{repo}/pulls?state=all&head={repo.split("/")[0]}:{head_branch}'):
            try:
                head, base = p['head'], p['base']
                if head.get('ref') != head_branch:
                    continue
                merged = bool(p.get('merged_at') or p.get('merged'))
                entry = {'number': int(p['number']), 'state': 'merged' if merged else p['state'], 'merged': merged,
                         'base_repo': (base.get('repo') or {}).get('full_name', ''), 'base_ref': base['ref'],
                         'head_repo': (head.get('repo') or {}).get('full_name', ''), 'head_ref': head['ref'],
                         'head_sha': head['sha']}
            except (KeyError, TypeError, ValueError, AttributeError):
                raise TransportError('other', 'malformed pull request record')
            entry['approvals'] = (self._approvals(repo, entry['number'], entry['head_sha'])
                                  if entry['state'] == 'open' else 0)
            out.append(entry)
        return out

    def _approvals(self, repo, number, head_sha):
        """Approvals current for exactly head_sha (latest review per user; stale ones never count)."""
        latest = {}
        for r in self._pages(f'/repos/{repo}/pulls/{number}/reviews'):
            try:
                user, state = (r.get('user') or {}).get('login'), r['state']
            except (KeyError, AttributeError):
                raise TransportError('other', 'malformed review record')
            if not user or state in ('COMMENTED', 'PENDING'):
                continue
            latest[user] = (state, r.get('commit_id'))
        return sum(1 for u, (s, c) in latest.items()
                   if s == 'APPROVED' and c == head_sha and self._can_approve(repo, u))

    def _can_approve(self, repo, user):
        """Only reviewers with write access satisfy required reviews; an unobservable permission raises."""
        if not isinstance(user, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}(\[bot\])?', user):
            raise TransportError('other', 'unexpected reviewer login')
        _, _, res = self._request('GET', f'/repos/{repo}/collaborators/{user}/permission')
        perm = res.get('permission') if isinstance(res, dict) else None
        if not isinstance(perm, str):
            raise TransportError('other', 'reviewer permission not observable')
        return perm in ('admin', 'maintain', 'write')

    def create_pr(self, repo, base, branch, title, body):
        _check(repo, _REPO, 'repo')
        _check(base, _BRANCH, 'base')
        _check(branch, _BRANCH, 'branch')
        _, _, res = self._request('POST', f'/repos/{repo}/pulls', body={
            'title': title, 'head': branch, 'base': base, 'body': body, 'maintainer_can_modify': False,
            'draft': False})
        return res.get('number') if isinstance(res, dict) else None

    _PROT_KEYS = {'url', 'required_status_checks', 'required_pull_request_reviews', 'enforce_admins',
                  'required_linear_history', 'allow_force_pushes', 'allow_deletions', 'block_creations',
                  'required_conversation_resolution', 'required_signatures', 'restrictions', 'lock_branch',
                  'allow_fork_syncing'}

    def get_rules(self, repo, base):
        _check(repo, _REPO, 'repo')
        _check(base, _BRANCH, 'base')
        checks, approvals, bad = set(), 0, []
        status, _, prot = self._request('GET', f'/repos/{repo}/branches/{base}/protection', allow=(404,))
        if status == 404:
            if 'not protected' not in str((prot or {}).get('message', '')).lower():
                bad.append('protection not observable')
        elif not isinstance(prot, dict):
            raise TransportError('other', 'malformed protection response')
        else:
            self._protection(prot, checks, bad)
            approvals = self._protection_reviews(prot, bad)
        methods = None  # None: unrestricted; otherwise the intersection across applicable rulesets
        for r in self._pages(f'/repos/{repo}/rules/branches/{base}'):
            self._ruleset_rule(r, checks, bad)
            if isinstance(r, dict) and r.get('type') == 'pull_request' and isinstance(r.get('parameters'), dict):
                params = r['parameters']
                try:
                    approvals = max(approvals, int(params.get('required_approving_review_count') or 0))
                except (TypeError, ValueError):
                    bad.append('ruleset:pull_request parameters')
                if 'allowed_merge_methods' in params:
                    m = params['allowed_merge_methods']
                    if (not isinstance(m, list) or not all(x in ('merge', 'squash', 'rebase') for x in m)):
                        bad.append('ruleset:allowed_merge_methods malformed')
                    else:
                        methods = set(m) if methods is None else methods & set(m)
        return {'complete': not bad, 'unsupported': sorted(set(bad)), 'required_checks': sorted(checks),
                'required_approvals': approvals,
                'allowed_merge_methods': None if methods is None else sorted(methods)}

    def _protection(self, prot, checks, bad):
        bad += [f'protection:{k}' for k in prot if k not in self._PROT_KEYS]
        for k in ('required_signatures', 'required_conversation_resolution', 'lock_branch', 'required_linear_history'):
            if (prot.get(k) or {}).get('enabled'):
                bad.append(f'protection:{k}')
        if prot.get('restrictions'):
            bad.append('protection:restrictions')
        rsc = prot.get('required_status_checks')
        if rsc:
            if not isinstance(rsc, dict) or set(rsc) - {'url', 'strict', 'contexts', 'contexts_url', 'checks'}:
                bad.append('protection:required_status_checks shape')
                return
            # Atomic base identity alone does not establish candidate ancestry. Until an
            # independent exact-revision ancestry boundary exists, reject strict policies.
            if rsc.get('strict', False) is not False:
                bad.append('protection:strict status checks unsupported')
            checks.update(rsc.get('contexts') or [])
            for c in rsc.get('checks') or []:
                if not isinstance(c, dict) or not c.get('context') or set(c) - {'context', 'app_id'}:
                    bad.append('protection:malformed check')
                elif c.get('app_id') not in (None, -1):
                    bad.append('protection:app-bound check')  # the reporting app cannot be verified by name
                else:
                    checks.add(c['context'])

    @staticmethod
    def _protection_reviews(prot, bad):
        rev = prot.get('required_pull_request_reviews')
        if not rev:
            return 0
        if not isinstance(rev, dict) or set(rev) - {
                'url', 'required_approving_review_count', 'require_code_owner_reviews', 'require_last_push_approval',
                'dismiss_stale_reviews', 'dismissal_restrictions', 'bypass_pull_request_allowances'}:
            bad.append('protection:required_pull_request_reviews shape')
            return 0
        for k in ('require_code_owner_reviews', 'require_last_push_approval'):
            if rev.get(k):
                bad.append(f'protection:{k}')
        for k in ('dismissal_restrictions', 'bypass_pull_request_allowances'):
            if any((rev.get(k) or {}).get(x) for x in ('users', 'teams', 'apps')):
                bad.append(f'protection:{k}')
        return int(rev.get('required_approving_review_count') or 0)

    @staticmethod
    def _ruleset_rule(r, checks, bad):
        if not isinstance(r, dict) or 'type' not in r:
            bad.append('ruleset:malformed')
            return
        t, params = r['type'], r.get('parameters') or {}
        if not isinstance(params, dict):
            bad.append('ruleset:malformed')
            return
        if t in ('deletion', 'non_fast_forward', 'creation'):
            if params:
                bad.append(f'ruleset:{t} parameters')
            return
        known = {'required_status_checks': {'required_status_checks', 'strict_required_status_checks_policy',
                                            'do_not_enforce_on_create'},
                 'pull_request': {'required_approving_review_count', 'dismiss_stale_reviews_on_push',
                                  'require_code_owner_review', 'require_last_push_approval',
                                  'required_review_thread_resolution', 'allowed_merge_methods'}}
        if set(params) - known.get(t, set()):
            bad.append(f'ruleset:{t} parameters')
            return
        if t == 'required_status_checks':
            if params.get('strict_required_status_checks_policy', False) is not False:
                bad.append('ruleset:strict status checks unsupported')
            for c in params.get('required_status_checks') or []:
                if (not isinstance(c, dict) or not c.get('context') or c.get('integration_id') is not None
                        or set(c) - {'context', 'integration_id'}):
                    bad.append('ruleset:app-bound or malformed check')
                else:
                    checks.add(c['context'])
        elif t == 'pull_request':
            for k in ('require_code_owner_review', 'require_last_push_approval', 'required_review_thread_resolution'):
                if params.get(k):
                    bad.append(f'ruleset:{k}')
        else:
            bad.append(f'ruleset:{t}')

    def get_checks(self, repo, sha):
        _check(repo, _REPO, 'repo')
        _check(sha, _SHA, 'sha')
        out = {}

        def put(name, state):
            if name not in out or _RANK[state] > _RANK[out[name]]:
                out[name] = state

        for r in self._pages(f'/repos/{repo}/commits/{sha}/check-runs', 'check_runs'):
            try:
                put(r['name'], 'pending' if r['status'] != 'completed' else
                    'success' if r.get('conclusion') == 'success' else 'failure')
            except (KeyError, TypeError):
                raise TransportError('other', 'malformed check run')
        latest = {}
        for s in self._pages(f'/repos/{repo}/commits/{sha}/statuses'):  # newest first
            try:
                latest.setdefault(s['context'], s['state'])
            except (KeyError, TypeError):
                raise TransportError('other', 'malformed status')
        for name, st in latest.items():
            put(name, 'success' if st == 'success' else 'pending' if st == 'pending' else 'failure')
        return out

    def merge_pr(self, repo, number, expected_head, expected_base, method):
        _check(repo, _REPO, 'repo')
        _check(expected_head, _SHA, 'expected head')
        _check(expected_base, _SHA, 'expected base')
        if method not in ('squash', 'merge', 'rebase') or not isinstance(number, int) or isinstance(number, bool):
            raise TransportError('other', 'invalid merge request')
        _, _, pr = self._request('GET', f'/repos/{repo}/pulls/{number}')
        try:
            base_ref, head_sha, base_repo = pr['base']['ref'], pr['head']['sha'], pr['base']['repo']['full_name']
            state, merged = pr['state'], pr.get('merged')
        except (KeyError, TypeError):
            raise TransportError('other', 'malformed pull request')
        if (state, bool(merged), head_sha, base_repo) != ('open', False, expected_head, repo):
            raise TransportError('other', 'stale revision: pull request is not open at the expected head')
        # GitHub's merge endpoint conditions only on the head sha; strict status checks do not pin the base either
        # (a base that advances to an ancestor of the head stays "up to date"). Refuse unless an atomic pin exists.
        try:
            pinned = self._base_pinner is not None and self._base_pinner(repo, base_ref, expected_base) is True
        except Exception:
            pinned = False
        if not pinned:
            raise TransportError('other', 'cannot atomically pin the base revision; refusing to merge')
        if self.get_branch(repo, base_ref) != expected_base:
            raise TransportError('other', 'stale revision: base branch moved; refusing to merge')
        # protections are re-inspected here, independent of the pinner and of any earlier Publisher.inspect
        rules = self.get_rules(repo, base_ref)
        if not rules['complete']:
            raise TransportError('other', 'unsupported or unobservable protections; refusing to merge')
        if rules['allowed_merge_methods'] is not None and method not in rules['allowed_merge_methods']:
            raise TransportError('other', 'merge method not allowed by rulesets; refusing to merge')
        if rules['required_checks']:
            states = self.get_checks(repo, expected_head)
            if any(states.get(c) != 'success' for c in rules['required_checks']):
                raise TransportError('other', 'required checks not successful at the candidate head')
        if rules['required_approvals'] and self._approvals(repo, number, expected_head) < rules['required_approvals']:
            raise TransportError('other', 'insufficient approvals for the candidate head')
        # `sha` makes GitHub itself reject the merge (409) if the head moved
        _, _, res = self._request('PUT', f'/repos/{repo}/pulls/{number}/merge',
                                  body={'sha': expected_head, 'merge_method': method})
        sha = res.get('sha') if isinstance(res, dict) else None
        if not isinstance(res, dict) or res.get('merged') is not True or not _SHA.match(str(sha)):
            raise TransportError('other', 'merge not confirmed by response')
        return sha
