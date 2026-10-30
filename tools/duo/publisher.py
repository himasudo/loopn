"""Trusted exact-revision GitHub publisher (Duo-owned; never run by agents).

Flow: reconcile the private integration history onto the freshly fetched remote base using the
accepted source changes (not shared ancestry) -> deterministic candidate commit -> require
validation + independent review evidence for exactly that candidate tree -> push the exact commit
-> reuse/create the PR (verified by repo, base, branch, head sha) -> inspect rules/checks fully ->
merge with an expected head against the verified base.

Every mutation requires an explicit Authorization (disabled by default).  Credentials live only
inside the injected Transport; local git runs with credential variables scrubbed.  Retries always
re-read actual remote state first, so crashes/timeouts never produce duplicate branches, PRs or
merges.  Nothing here force-pushes or bypasses protections.
"""
import hashlib
import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field

STATE_VERSION = 1
PHASES = ('prepared', 'pushed', 'pr_open', 'merged')
_SECRET_ENV = re.compile(r'(TOKEN|SECRET|PASSWORD|CREDENTIAL|SSH_AUTH_SOCK|ASKPASS|^GIT_CONFIG)', re.I)
_ATTRIBUTION = re.compile(r'^[ \t]*(co-authored-by:.*claude.*|.*generated with .*claude.*|.*noreply@anthropic\.com.*)$',
                          re.I | re.M)


class PublishError(Exception):
    """Base class; the publisher refuses to proceed."""


class UnexpectedChange(PublishError): pass
class StaleBaseline(PublishError): pass
class ConflictError(PublishError): pass
class MissingEvidence(PublishError): pass
class CandidateChanged(PublishError): pass
class NotAuthorized(PublishError): pass
class StateError(PublishError): pass
class TransactionMismatch(StateError, CandidateChanged): pass


class Blocked(PublishError):
    """A precise blocker (e.g. required CI unavailable, auth failure); safe to retry later."""

    def __init__(self, code, detail):
        super().__init__(f'{code}: {detail}')
        self.code, self.detail = code, detail


class TransportError(Exception):
    """kind: auth | quota | timeout | other"""

    def __init__(self, kind, message=''):
        super().__init__(f'{kind}: {message}')
        self.kind = kind


class Transport:
    """Injectable Git/GitHub boundary.  Real implementations hold the credentials."""

    def fetch_base(self, work_repo, repo, branch):  # -> sha of fetched remote branch, present in work_repo
        raise NotImplementedError

    def get_branch(self, repo, branch):  # -> sha or None
        raise NotImplementedError

    def push_branch(self, work_repo, repo, branch, sha):  # non-force push of exactly `sha`
        raise NotImplementedError

    def find_prs(self, repo, head_branch):
        """-> [{number,state,merged,base_repo,base_ref,head_repo,head_ref,head_sha,approvals}]"""
        raise NotImplementedError

    def create_pr(self, repo, base, branch, title, body):
        raise NotImplementedError

    def get_rules(self, repo, base):  # -> {'complete':bool,'required_checks':[..],'required_approvals':int}
        raise NotImplementedError

    def get_checks(self, repo, sha):  # -> {check_name: 'success'|'failure'|'pending'}
        raise NotImplementedError

    def merge_pr(self, repo, number, expected_head, expected_base, method):  # -> merge sha
        raise NotImplementedError


@dataclass(frozen=True)
class Authorization:
    enabled: bool = False
    repo: str = ''
    base: str = ''
    branch: str = ''
    commit: str = ''
    allow_push: bool = False
    allow_pr: bool = False
    allow_merge: bool = False

    def check(self, action, repo, base, branch, commit):
        if not self.enabled:
            raise NotAuthorized('publishing is disabled')
        if not getattr(self, f'allow_{action}'):
            raise NotAuthorized(f'{action} not authorized')
        if (self.repo, self.base, self.branch, self.commit) != (repo, base, branch, commit):
            raise NotAuthorized(f'authorization does not cover {repo}:{branch}@{commit} -> {base}')


@dataclass
class Accepted:
    """What the reviewer accepted: private baseline/head and the exact resulting (mode, blob) per path."""
    source_base: str
    source_head: str
    changes: dict  # path -> (mode, blob sha), or None for deletion
    summary: str = ''
    notes: list = field(default_factory=list)


@dataclass
class Evidence:
    validation: dict = None  # {'revision': tree, 'passed': True, 'commands': [...]}
    review: dict = None  # {'revision': tree, 'approved': True, 'independent': True, 'reviewer': str}


@dataclass(frozen=True)
class Identity:
    name: str = 'Duo Automation'
    email: str = 'duo-automation@users.noreply.github.com'


def git_env(extra=None):
    env = {k: v for k, v in os.environ.items() if not _SECRET_ENV.search(k)}
    env.update({'GIT_TERMINAL_PROMPT': '0', 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': os.devnull})
    env.update(extra or {})
    return env


def run_git(repo, *args, input=None, env=None, check=True):
    p = subprocess.run(['git', '-C', str(repo), *args], input=input, capture_output=True,
                       env=git_env(env), timeout=120)
    if check and p.returncode:
        raise PublishError(f'git {args[0]} failed: {p.stderr.decode(errors="replace").strip()}')
    return p


def _out(repo, *args, **kw):
    return run_git(repo, *args, **kw).stdout.decode().strip()


def source_changes(repo, base, head):
    """Raw path->(new mode, new blob) map of base..head (no rename detection)."""
    raw = run_git(repo, 'diff', '--raw', '-z', '--no-renames', '--no-abbrev', base, head).stdout.split(b'\0')
    out, i = {}, 0
    while i + 1 < len(raw) and raw[i]:
        meta = raw[i].decode().split()
        out[raw[i + 1].decode()] = None if meta[4] == 'D' else (meta[1].lstrip(':'), meta[3])
        i += 2
    return out


def clean_message(text):
    """Drop automatic assistant attribution footers."""
    return re.sub(r'\n{3,}', '\n\n', _ATTRIBUTION.sub('', text)).strip() + '\n'


def slug(text):
    return re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-')[:40] or 'change'


def _describe(accepted):
    lines = []
    if accepted.summary:
        lines += [accepted.summary, '']
    lines += ['Accepted changes:'] + [f'- {"delete" if b is None else "update"} {p}'
                                      for p, b in sorted(accepted.changes.items())]
    lines += [''] + [f'Note: {n}' for n in accepted.notes] if accepted.notes else []
    return lines


def _validation(evidence, tree):
    v, r = evidence.validation, evidence.review
    cmds = f' ({"; ".join(v["commands"])})' if v.get('commands') else ''
    return ['Validation:', f'- local tests passed for tree {tree}{cmds}',
            f'- independent review approved by {r.get("reviewer", "reviewer")}']


def commit_message(kind, title, accepted, evidence, tree):
    return clean_message('\n'.join([title, '', f'Kind: {kind}', ''] + _describe(accepted) + [''] +
                                   _validation(evidence, tree)))


def pr_body(kind, accepted, evidence, tree, commit):
    return clean_message('\n'.join([f'{kind.capitalize()} candidate prepared by automation.', ''] +
                                   _describe(accepted) + [''] + _validation(evidence, tree) +
                                   ['', f'Candidate commit: {commit}']))


class State:
    """Durable, versioned, atomically written transaction state."""

    def __init__(self, path):
        self.path = str(path)
        self.data = None

    def load(self):
        if not os.path.exists(self.path):
            self.data = None
            return None
        try:
            with open(self.path) as f:
                d = json.load(f)
        except (OSError, ValueError) as e:
            raise StateError(f'unreadable state {self.path}: {e}')
        if not isinstance(d, dict) or d.get('version') != STATE_VERSION or d.get('phase') not in PHASES:
            raise StateError(f'unsupported or corrupt state in {self.path}')
        self.data = d
        return d

    def save(self, **updates):
        d = dict(self.data or {}, version=STATE_VERSION)
        d.update(updates)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(self.path)), prefix='.state')
        with os.fdopen(fd, 'w') as f:
            json.dump(d, f, sort_keys=True, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)
        self.data = d


class Publisher:
    def __init__(self, transport, state_path, repo, base, *, identity=Identity(), authorization=Authorization(),
                 kind='feature', merge_method='squash'):
        if kind not in ('feature', 'milestone'):
            raise ValueError('kind must be feature or milestone')
        if merge_method not in ('squash', 'merge', 'rebase'):
            raise ValueError('merge_method must be squash, merge or rebase')
        self.t, self.state = transport, State(state_path)
        self.repo, self.base, self.identity, self.auth = repo, base, identity, authorization
        self.kind, self.merge_method = kind, merge_method

    # -- local reconciliation ------------------------------------------------------------
    def prepare(self, private_repo, work_repo, accepted, evidence, title):
        """Build the deterministic candidate on the fetched remote base; return (commit, tree, base_sha)."""
        actual = source_changes(private_repo, accepted.source_base, accepted.source_head)
        if actual != accepted.changes:
            diff = sorted(set(actual.items()) ^ set(accepted.changes.items()), key=str)
            raise UnexpectedChange(f'source differs from accepted changes: {diff[:5]}')
        if not actual:
            raise UnexpectedChange('no accepted changes to publish')
        base_sha = self.t.fetch_base(work_repo, self.repo, self.base)
        remote = self.t.get_branch(self.repo, self.base)
        if remote != base_sha:
            raise StaleBaseline(f'fetched base {base_sha} but remote {self.base} is now {remote}')
        patch = run_git(private_repo, 'diff', '--binary', '--full-index', '--no-renames',
                        accepted.source_base, accepted.source_head).stdout
        tmpdir = tempfile.mkdtemp(prefix='duo-publish-')
        env = {'GIT_INDEX_FILE': os.path.join(tmpdir, 'index')}
        try:
            run_git(work_repo, 'read-tree', base_sha, env=env)
            ap = run_git(work_repo, 'apply', '--cached', '--binary', input=patch, env=env, check=False)
            if ap.returncode:
                raise ConflictError(f'accepted changes do not apply to {self.base}@{base_sha}: '
                                    f'{ap.stderr.decode(errors="replace").strip()}')
            tree = _out(work_repo, 'write-tree', env=env)
        finally:
            for n in os.listdir(tmpdir):
                os.unlink(os.path.join(tmpdir, n))
            os.rmdir(tmpdir)
        if tree == _out(work_repo, 'rev-parse', f'{base_sha}^{{tree}}'):
            raise UnexpectedChange(f'accepted changes are already present in {self.base}')
        self._require_evidence(evidence, tree, _out(private_repo, 'rev-parse', f'{accepted.source_head}^{{tree}}'))
        when = _out(private_repo, 'show', '-s', '--format=%ct', accepted.source_head) + ' +0000'
        msg = commit_message(self.kind, title, accepted, evidence, tree)
        env = {'GIT_AUTHOR_NAME': self.identity.name, 'GIT_AUTHOR_EMAIL': self.identity.email,
               'GIT_COMMITTER_NAME': self.identity.name, 'GIT_COMMITTER_EMAIL': self.identity.email,
               'GIT_AUTHOR_DATE': when, 'GIT_COMMITTER_DATE': when}
        commit = _out(work_repo, 'commit-tree', tree, '-p', base_sha, input=msg.encode(), env=env)
        return commit, tree, base_sha

    @staticmethod
    def _require_evidence(ev, tree, reviewed_tree):
        fresh = '' if tree == reviewed_tree else (
            f' (reconciliation changed the reviewed revision {reviewed_tree}; fresh validation and review required)')
        v, r = ev.validation or {}, ev.review or {}
        if not v.get('passed'):
            raise MissingEvidence(f'no passing local validation{fresh}')
        if not (r.get('approved') and r.get('independent')):
            raise MissingEvidence(f'no independent review approval{fresh}')
        for name, e in (('validation', v), ('review', r)):
            if e.get('revision') != tree:
                raise MissingEvidence(f'{name} is for {e.get("revision")}, candidate tree is {tree}{fresh}')

    # -- remote publication --------------------------------------------------------------
    def publish(self, private_repo, work_repo, accepted, evidence, title, merge=False):
        """Idempotent and resumable: each call re-reads real remote state before acting."""
        st = self.state.load()
        ident = self._identity(accepted, evidence, title)
        if st:
            self._require_identity(st, ident)
        if st and st['phase'] == 'merged':
            return st
        if st and self._recorded_merged(st):
            self.state.save(phase='merged')
            return self.state.data
        commit, tree, base_sha = self.prepare(private_repo, work_repo, accepted, evidence, title)
        branch = f'duo/{self.kind}/{slug(title)}-{tree[:12]}'
        if st:
            unpublished = st['phase'] == 'prepared' and self._call(self.t.get_branch, self.repo, st['branch']) is None
            if unpublished and (st['candidate'], st['base_sha']) != (commit, base_sha):
                st = None  # recorded candidate never reached the remote: safe to replace
            elif st['base_sha'] != base_sha:
                raise StaleBaseline(f'{self.base} moved from {st["base_sha"]} to {base_sha} after publication began')
            elif (st['candidate'], st['tree']) != (commit, tree):
                raise CandidateChanged(f'transaction is bound to candidate {st["candidate"]}, now {commit}')
        if not st:
            self.state.save(candidate=commit, tree=tree, base_sha=base_sha, branch=branch, phase='prepared',
                            repo=self.repo, base=self.base, title=title, identity=ident)
        pr = self._ensure_branch_and_pr(work_repo, branch, commit, accepted, evidence, tree, title)
        if merge:
            self._merge(pr, commit, base_sha)
        return self.state.data

    def _identity(self, accepted, evidence, title):
        """Digest of every material input that decides what this transaction publishes and where."""
        material = {'repo': self.repo, 'base': self.base, 'kind': self.kind, 'merge_method': self.merge_method,
                    'title': title, 'source_base': accepted.source_base, 'source_head': accepted.source_head,
                    'changes': {p: None if c is None else list(c) for p, c in accepted.changes.items()},
                    'author': [self.identity.name, self.identity.email], 'summary': accepted.summary,
                    'notes': list(accepted.notes or []),
                    'commands': list((evidence.validation or {}).get('commands') or []),
                    'reviewer': (evidence.review or {}).get('reviewer')}
        return hashlib.sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()

    def _require_identity(self, st, ident):
        """Fail closed unless the saved transaction is provably the current request."""
        saved = st.get('identity')
        if not isinstance(saved, str) or not saved:
            raise StateError('saved transaction has no identity binding; cannot associate it with this request')
        for key in ('candidate', 'branch', 'base_sha'):
            if not isinstance(st.get(key), str) or not st[key]:
                raise StateError(f'saved transaction is incomplete: missing {key}')
        if (st.get('repo'), st.get('base')) != (self.repo, self.base) or saved != ident:
            raise TransactionMismatch(f'saved transaction ({st.get("repo")}:{st.get("base")}) does not belong to this '
                             f'publication request ({self.repo}:{self.base})')

    def _recorded_merged(self, st):
        """Did the recorded transaction's exact PR already merge (e.g. crash before state was saved)?"""
        for p in self._call(self.t.find_prs, self.repo, st['branch']):
            key = (p['base_repo'], p['base_ref'], p['head_repo'], p['head_ref'], p['head_sha'])
            if (p['state'] == 'merged' or p.get('merged')) and key == (
                    self.repo, self.base, self.repo, st['branch'], st['candidate']):
                return True
        return False

    def _call(self, fn, *a):
        try:
            return fn(*a)
        except TransportError as e:
            self.state.save(last_error=e.kind)
            note = '' if e.kind in ('auth', 'quota') else '; remote state is re-inspected on retry'
            raise Blocked(f'transport-{e.kind}', f'{e}{note}')

    def _ensure_branch_and_pr(self, work_repo, branch, commit, acc, ev, tree, title):
        remote = self._call(self.t.get_branch, self.repo, branch)
        if remote not in (None, commit):
            raise ConflictError(f'remote branch {branch} is at {remote}, not candidate {commit}; refusing to overwrite')
        if remote is None:
            self.auth.check('push', self.repo, self.base, branch, commit)
            try:
                self.t.push_branch(work_repo, self.repo, branch, commit)
            except Exception as e:  # outcome unknown (timeout/crash): verify actual state below
                err = e
            else:
                err = None
            remote = self._call(self.t.get_branch, self.repo, branch)
            if remote != commit:
                if isinstance(err, TransportError) and err.kind in ('auth', 'quota'):
                    raise Blocked(f'transport-{err.kind}', str(err))
                raise Blocked('push-unverified', f'branch {branch} is {remote}, expected {commit}: {err}')
        if self.state.data['phase'] == 'prepared':
            self.state.save(phase='pushed')
        pr = self._find_pr(branch, commit)
        if pr is None:
            self.auth.check('pr', self.repo, self.base, branch, commit)
            err = None
            try:
                self.t.create_pr(self.repo, self.base, branch, title, pr_body(self.kind, acc, ev, tree, commit))
            except Exception as e:
                err = e
            pr = self._find_pr(branch, commit)
            if pr is None:
                if isinstance(err, TransportError) and err.kind in ('auth', 'quota'):
                    raise Blocked(f'transport-{err.kind}', str(err))
                raise Blocked('pr-unverified', f'no PR found for {branch} after creation attempt: {err}')
        if pr['state'] != 'merged' and not pr.get('merged'):
            self.state.save(phase='pr_open', pr_number=pr['number'])
        return pr

    def _find_pr(self, branch, commit):
        match = []
        for p in self._call(self.t.find_prs, self.repo, branch):
            if p.get('state') == 'closed' and not p.get('merged'):
                continue
            key = (p['base_repo'], p['base_ref'], p['head_repo'], p['head_ref'], p['head_sha'])
            if key != (self.repo, self.base, self.repo, branch, commit):
                raise ConflictError(f'PR #{p["number"]} uses branch {branch} but does not match '
                                    f'{self.repo}:{self.base} <- {branch}@{commit}')
            match.append(p)
        if len(match) > 1:
            raise ConflictError(f'duplicate PRs for {branch}: {[p["number"] for p in match]}')
        return match[0] if match else None

    def inspect(self, pr, commit):
        """Complete rule/check inspection; returns only if merging is permitted."""
        rules = self._call(self.t.get_rules, self.repo, self.base)
        if not rules.get('complete'):
            why = rules.get('unsupported') or 'data could not be fully read'
            raise Blocked('rules-incomplete', f'branch protection/ruleset not fully supported or observable: {why}')
        need = list(rules.get('required_checks', []))
        if need:
            checks = self._call(self.t.get_checks, self.repo, commit)
            missing = [c for c in need if c not in checks]
            if missing:
                raise Blocked('ci-unavailable', f'required checks not reported for {commit}: {sorted(missing)}')
            bad = {c: checks[c] for c in need if checks[c] != 'success'}
            if bad:
                raise Blocked('ci-not-passing', f'required checks not successful: {bad}')
        if rules.get('required_approvals', 0) > pr.get('approvals', 0):
            raise Blocked('approvals-missing', f'{rules["required_approvals"]} approvals required, '
                                               f'{pr.get("approvals", 0)} present')
        return rules

    def _merge(self, pr, commit, base_sha):
        branch = self.state.data['branch']
        if pr['state'] == 'merged' or pr.get('merged'):
            self.state.save(phase='merged')
            return
        if pr['head_sha'] != commit:
            raise CandidateChanged(f'PR head {pr["head_sha"]} is not the verified candidate {commit}')
        self.auth.check('merge', self.repo, self.base, branch, commit)
        current = self._call(self.t.get_branch, self.repo, self.base)
        if current != base_sha:
            raise StaleBaseline(f'{self.base} moved to {current}; verified base was {base_sha}')
        live = self._find_pr(branch, commit)  # re-read: head/approvals may have changed since discovery
        if live is None or live['number'] != pr['number']:
            raise CandidateChanged(f'PR #{pr["number"]} for {branch}@{commit} is no longer present')
        if live['state'] == 'merged' or live.get('merged'):
            self.state.save(phase='merged')
            return
        self.inspect(live, commit)
        try:
            merge_sha = self.t.merge_pr(self.repo, pr['number'], commit, base_sha, self.merge_method)
        except Exception as e:  # outcome unknown: reconcile real state, never blindly retry
            now = self._find_pr(branch, commit)
            if now is not None and (now['state'] == 'merged' or now.get('merged')):
                self.state.save(phase='merged')
                return
            kind = getattr(e, 'kind', 'crash')
            if kind in ('auth', 'quota'):
                raise Blocked(f'transport-{kind}', str(e))
            raise Blocked('merge-unverified', f'{e}; PR #{pr["number"]} not merged, re-inspect before retry')
        self.state.save(phase='merged', merge_sha=merge_sha)
