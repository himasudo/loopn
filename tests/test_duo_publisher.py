"""Publisher tests: disposable local git repos + an in-memory fake GitHub.  No network, no real writes."""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.duo import publisher as pb  # noqa: E402

REPO = 'himasudo/loopn'
ENV = {'GIT_AUTHOR_NAME': 'T', 'GIT_AUTHOR_EMAIL': 't@x', 'GIT_COMMITTER_NAME': 'T', 'GIT_COMMITTER_EMAIL': 't@x',
       'GIT_AUTHOR_DATE': '2026-01-01T00:00:00Z', 'GIT_COMMITTER_DATE': '2026-01-01T00:00:00Z'}


def git(repo, *a, input=None):
    return pb.run_git(repo, *a, input=input, env=ENV).stdout.decode().strip()


def commit_files(repo, files, msg='c'):
    for p, c in files.items():
        f = Path(repo, p)
        if c is None:
            f.unlink()
        else:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(c)
    git(repo, 'add', '-A')
    git(repo, 'commit', '-q', '-m', msg)
    return git(repo, 'rev-parse', 'HEAD')


def init(path):
    subprocess.run(['git', 'init', '-q', '-b', 'main', str(path)], check=True, env=pb.git_env())
    return path


class FakeGitHub(pb.Transport):
    def __init__(self, remote):
        self.remote = remote  # local repo acting as remote
        self.branches, self.prs, self.calls = {}, [], []
        self.rules = {'complete': True, 'required_checks': [], 'required_approvals': 0}
        self.checks = {}
        self.fail = {}  # method -> (error, after_effect)
        self.merged = []

    def _maybe_fail(self, name):
        f = self.fail.pop(name, None)
        return f

    def fetch_base(self, work, repo, branch):
        self.calls.append('fetch')
        git(work, 'fetch', '-q', str(self.remote), branch)
        return git(work, 'rev-parse', 'FETCH_HEAD')

    def get_branch(self, repo, branch):
        if branch == 'main':
            return git(self.remote, 'rev-parse', 'main')
        return self.branches.get(branch)

    def push_branch(self, work, repo, branch, sha):
        self.calls.append(('push', branch, sha))
        f = self._maybe_fail('push')
        if f and not f[1]:
            raise f[0]
        self.branches[branch] = sha
        if f:
            raise f[0]

    def find_prs(self, repo, head):
        f = self._maybe_fail('find_prs')
        if f:
            raise f[0]
        return [dict(p) for p in self.prs if p['head_ref'] == head]

    def create_pr(self, repo, base, branch, title, body):
        self.calls.append(('create_pr', title, body))
        f = self._maybe_fail('create_pr')
        if f and not f[1]:
            raise f[0]
        self.prs.append({'number': len(self.prs) + 1, 'state': 'open', 'merged': False, 'base_repo': repo,
                         'base_ref': base, 'head_repo': repo, 'head_ref': branch,
                         'head_sha': self.branches[branch], 'approvals': 0})
        if f:
            raise f[0]

    def get_rules(self, repo, base):
        return self.rules

    def get_checks(self, repo, sha):
        return self.checks

    def merge_pr(self, repo, number, head, base, method):
        self.calls.append(('merge', number, head, base))
        f = self._maybe_fail('merge')
        if f and not f[1]:
            raise f[0]
        self.merged.append(number)
        self.prs[number - 1].update(state='closed', merged=True)
        if f:
            raise f[0]
        return 'm' * 40


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        t = Path(self.tmp)
        # private history: unrelated ancestry to the remote
        self.priv = init(t / 'priv')
        self.pbase = commit_files(self.priv, {'a.txt': 'one\n', 'b.txt': 'b\n'})
        self.phead = commit_files(self.priv, {'a.txt': 'one\ntwo\n', 'new.txt': 'n\n'})
        self.remote = init(t / 'remote')
        commit_files(self.remote, {'a.txt': 'one\n', 'b.txt': 'b\n', 'other.txt': 'x\n'})
        self.work = init(t / 'work')
        self.gh = FakeGitHub(self.remote)
        self.acc = pb.Accepted(self.pbase, self.phead, pb.source_changes(self.priv, self.pbase, self.phead),
                               summary='Add two and new file.')
        self.tree = None
        self.auth = pb.Authorization(True, REPO, 'main', allow_push=True, allow_pr=True, allow_merge=True)

    def pub(self, auth=True, **kw):
        a = kw.pop('authorization', None)
        if a is None:
            a = self.auth if auth else pb.Authorization()
        return pb.Publisher(self.gh, os.path.join(self.tmp, 'state.json'), REPO, 'main', authorization=a, **kw)

    def candidate_tree(self):
        p = self.pub()
        # compute tree via a throw-away prepare with permissive evidence
        class E: pass
        base = self.gh.fetch_base(self.work, REPO, 'main')
        patch = pb.run_git(self.priv, 'diff', '--binary', '--full-index', self.pbase, self.phead).stdout
        env = {'GIT_INDEX_FILE': os.path.join(self.tmp, 'idx')}
        pb.run_git(self.work, 'read-tree', base, env=env)
        pb.run_git(self.work, 'apply', '--cached', '--binary', input=patch, env=env)
        return pb.run_git(self.work, 'write-tree', env=env).stdout.decode().strip()

    def evidence(self, tree=None):
        tree = tree or self.candidate_tree()
        return pb.Evidence({'revision': tree, 'passed': True, 'commands': ['python3 -m unittest']},
                           {'revision': tree, 'approved': True, 'independent': True, 'reviewer': 'codex'})

    def run_pub(self, p=None, **kw):
        p = p or self.pub()
        ev = kw.pop('evidence', None) or self.evidence()
        return p.publish(self.priv, self.work, kw.pop('acc', self.acc), ev, 'Add two', **kw)


class TestReconcile(Base):
    def test_candidate_deterministic_and_remote_based(self):
        p = self.pub()
        ev = self.evidence()
        c1 = p.prepare(self.priv, self.work, self.acc, ev, 'T')
        c2 = p.prepare(self.priv, self.work, self.acc, ev, 'T')
        self.assertEqual(c1, c2)
        self.assertEqual(git(self.work, 'rev-parse', c1[0] + '^'), c1[2])
        self.assertEqual(git(self.work, 'show', c1[0] + ':other.txt'), 'x')
        self.assertEqual(git(self.work, 'log', '-1', '--format=%an <%ae>', c1[0]),
                         'Duo Automation <duo-automation@users.noreply.github.com>')

    def test_unexpected_source_difference(self):
        acc = pb.Accepted(self.pbase, self.phead, {'a.txt': self.acc.changes['a.txt']})
        with self.assertRaises(pb.UnexpectedChange):
            self.pub().prepare(self.priv, self.work, acc, self.evidence(), 'T')

    def test_conflict(self):
        commit_files(self.remote, {'a.txt': 'ONE\n'})
        with self.assertRaises(pb.ConflictError):
            self.pub().prepare(self.priv, self.work, self.acc, self.evidence('x'), 'T')

    def test_stale_baseline(self):
        orig = self.gh.fetch_base

        ev = self.evidence()
        done = []

        def fetch(*a):
            sha = orig(*a)
            if not done:
                done.append(1)
                commit_files(self.remote, {'late.txt': 'l\n'})
            return sha
        self.gh.fetch_base = fetch
        with self.assertRaises(pb.StaleBaseline):
            self.run_pub(evidence=ev)

    def test_missing_or_wrong_evidence(self):
        p = self.pub()
        tree = self.candidate_tree()
        for ev in (pb.Evidence(), pb.Evidence({'revision': tree, 'passed': True}, None),
                   pb.Evidence({'revision': tree, 'passed': True}, {'revision': tree, 'approved': True}),
                   pb.Evidence({'revision': 'bad', 'passed': True},
                               {'revision': tree, 'approved': True, 'independent': True})):
            with self.assertRaises(pb.MissingEvidence):
                p.prepare(self.priv, self.work, self.acc, ev, 'T')

    def test_reviewed_revision_changed_requires_fresh_evidence(self):
        reviewed = git(self.priv, 'rev-parse', self.phead + '^{tree}')
        with self.assertRaises(pb.MissingEvidence) as cm:
            self.pub().prepare(self.priv, self.work, self.acc, self.evidence(reviewed), 'T')
        self.assertIn('fresh validation', str(cm.exception))

    def test_message_no_claude_footer(self):
        ev = self.evidence()
        msg = pb.commit_message('feature', 'T', self.acc, ev, 'abc')
        body = pb.pr_body('milestone', self.acc, ev, 'abc', 'c' * 40)
        for text in (msg, body):
            self.assertNotIn('Claude', text)
            self.assertIn('a.txt', text)
            self.assertIn('independent review', text)
        self.assertNotIn('Co-Authored-By', pb.clean_message('x\n\nCo-Authored-By: Claude <noreply@anthropic.com>\n'))

    def test_git_env_scrubs_credentials(self):
        os.environ['GITHUB_TOKEN'] = 'secret'
        self.addCleanup(os.environ.pop, 'GITHUB_TOKEN', None)
        self.assertNotIn('GITHUB_TOKEN', pb.git_env())


class TestPublish(Base):
    def test_disabled_by_default(self):
        with self.assertRaises(pb.NotAuthorized):
            self.run_pub(self.pub(auth=False))
        self.assertEqual(self.gh.branches, {})

    def test_authorization_must_match_commit(self):
        with self.assertRaises(pb.NotAuthorized):
            self.run_pub(self.pub(authorization=pb.Authorization(True, REPO, 'main', 'duo/feature/x', 'f' * 40, True, True, True)))

    def test_push_exact_commit_and_pr_reuse(self):
        a = pb.Authorization(True, REPO, 'main', allow_push=True, allow_pr=True)
        c, _, _ = self.pub().prepare(self.priv, self.work, self.acc, self.evidence(), 'Add two')
        br = f'duo/feature/add-two-{self.candidate_tree()[:12]}'
        a = pb.Authorization(True, REPO, 'main', br, c, True, True, True)
        st = self.run_pub(self.pub(authorization=a))
        self.assertEqual(st['phase'], 'pr_open')
        self.assertEqual(self.gh.branches[br], c)
        self.run_pub(self.pub(authorization=a))
        self.assertEqual(len(self.gh.prs), 1)
        self.assertEqual(len([x for x in self.gh.calls if x[0] == 'push']), 1)
        body = [x for x in self.gh.calls if x[0] == 'create_pr'][0][2]
        self.assertNotIn('Claude', body)

    def authorized(self):
        c, _, _ = self.pub().prepare(self.priv, self.work, self.acc, self.evidence(), 'Add two')
        br = f'duo/feature/add-two-{self.candidate_tree()[:12]}'
        return pb.Authorization(True, REPO, 'main', br, c, True, True, True), br, c

    def test_foreign_pr_not_reused(self):
        a, br, c = self.authorized()
        self.gh.branches[br] = c
        self.gh.prs.append({'number': 1, 'state': 'open', 'merged': False, 'base_repo': REPO, 'base_ref': 'other',
                            'head_repo': REPO, 'head_ref': br, 'head_sha': c, 'approvals': 0})
        with self.assertRaises(pb.ConflictError):
            self.run_pub(self.pub(authorization=a))

    def test_existing_branch_at_other_commit_not_overwritten(self):
        a, br, c = self.authorized()
        self.gh.branches[br] = 'e' * 40
        with self.assertRaises(pb.ConflictError):
            self.run_pub(self.pub(authorization=a))
        self.assertEqual(self.gh.branches[br], 'e' * 40)

    def test_crash_after_push_and_pr_create_no_duplicates(self):
        a, br, c = self.authorized()
        self.gh.fail['push'] = (pb.TransportError('timeout'), True)
        self.gh.fail['create_pr'] = (pb.TransportError('timeout'), True)
        self.run_pub(self.pub(authorization=a))  # both effects landed; reconciled in-call
        self.assertEqual(len(self.gh.prs), 1)
        self.assertEqual(len([x for x in self.gh.calls if x[0] == 'push']), 1)

    def test_auth_failure_then_retry(self):
        a, br, c = self.authorized()
        self.gh.fail['push'] = (pb.TransportError('auth', '401'), False)
        with self.assertRaises(pb.Blocked) as cm:
            self.run_pub(self.pub(authorization=a))
        self.assertIn('transport-auth', cm.exception.code)
        self.assertEqual(self.run_pub(self.pub(authorization=a))['phase'], 'pr_open')
        self.assertEqual(len(self.gh.prs), 1)

    def test_quota_on_lookup(self):
        a, br, c = self.authorized()
        self.gh.fail['find_prs'] = (pb.TransportError('quota', '403 rate'), False)
        with self.assertRaises(pb.Blocked) as cm:
            self.run_pub(self.pub(authorization=a))
        self.assertEqual(cm.exception.code, 'transport-quota')

    def test_candidate_change_after_push_rejected(self):
        a, br, c = self.authorized()
        self.run_pub(self.pub(authorization=a))
        import json
        p = os.path.join(self.tmp, 'state.json')
        d = json.load(open(p))
        d['candidate'] = 'd' * 40
        json.dump(d, open(p, 'w'))
        with self.assertRaises(pb.CandidateChanged):
            self.run_pub(self.pub(authorization=a))

    def test_state_version_checked(self):
        a, br, c = self.authorized()
        self.run_pub(self.pub(authorization=a))
        import json
        p = os.path.join(self.tmp, 'state.json')
        d = json.load(open(p))
        d['version'] = 99
        json.dump(d, open(p, 'w'))
        with self.assertRaises(pb.StateError):
            self.run_pub(self.pub(authorization=a))


class TestMerge(TestPublish):
    def merge(self, a, **kw):
        return self.run_pub(self.pub(authorization=a), merge=True, **kw)

    def test_merge_no_required_checks(self):
        a, br, c = self.authorized()
        st = self.merge(a)
        self.assertEqual(st['phase'], 'merged')
        self.assertEqual(self.gh.calls[-1], ('merge', 1, c, st['base_sha']))
        self.assertEqual(self.merge(a)['phase'], 'merged')  # idempotent
        self.assertEqual(self.gh.merged, [1])

    def test_required_ci_unavailable(self):
        a, br, c = self.authorized()
        self.gh.rules['required_checks'] = ['ci/build']
        with self.assertRaises(pb.Blocked) as cm:
            self.merge(a)
        self.assertEqual(cm.exception.code, 'ci-unavailable')
        self.assertIn('ci/build', cm.exception.detail)
        self.assertEqual(self.gh.merged, [])
        self.gh.checks = {'ci/build': 'success'}
        self.assertEqual(self.merge(a)['phase'], 'merged')

    def test_failing_check_and_incomplete_rules_and_approvals(self):
        a, br, c = self.authorized()
        self.gh.rules['required_checks'] = ['ci']
        self.gh.checks = {'ci': 'failure'}
        with self.assertRaises(pb.Blocked) as cm:
            self.merge(a)
        self.assertEqual(cm.exception.code, 'ci-not-passing')
        self.gh.rules = {'complete': False}
        with self.assertRaises(pb.Blocked) as cm:
            self.merge(a)
        self.assertEqual(cm.exception.code, 'rules-incomplete')
        self.gh.rules = {'complete': True, 'required_checks': [], 'required_approvals': 1}
        with self.assertRaises(pb.Blocked) as cm:
            self.merge(a)
        self.assertEqual(cm.exception.code, 'approvals-missing')
        self.assertEqual(self.gh.merged, [])

    def test_base_moved_before_merge(self):
        a, br, c = self.authorized()
        self.run_pub(self.pub(authorization=a))
        commit_files(self.remote, {'late.txt': 'l\n'})
        with self.assertRaises(pb.StaleBaseline):
            self.merge(a)
        self.assertEqual(self.gh.merged, [])

    def test_unsupported_rules_reported_in_blocker(self):
        a, br, c = self.authorized()
        self.gh.rules = {'complete': False, 'unsupported': ['ruleset:merge_queue']}
        with self.assertRaises(pb.Blocked) as cm:
            self.merge(a)
        self.assertEqual(cm.exception.code, 'rules-incomplete')
        self.assertIn('merge_queue', cm.exception.detail)
        self.assertEqual(self.gh.merged, [])

    def test_pr_head_moves_before_final_reread(self):
        a, br, c = self.authorized()
        self.run_pub(self.pub(authorization=a))
        orig = self.gh.get_branch

        def moved(repo, branch):
            if branch == 'main':
                self.gh.prs[0]['head_sha'] = 'f' * 40  # head moved after discovery, before the final re-read
            return orig(repo, branch)
        self.gh.get_branch = moved
        with self.assertRaises(pb.ConflictError):
            self.merge(a)
        self.assertEqual(self.gh.merged, [])

    def test_invalid_merge_method_rejected(self):
        with self.assertRaises(ValueError):
            self.pub(merge_method='force-push')

    def test_pr_head_changed(self):
        a, br, c = self.authorized()
        self.run_pub(self.pub(authorization=a))
        self.gh.prs[0]['head_sha'] = 'f' * 40
        with self.assertRaises(pb.ConflictError):
            self.merge(a)

    def test_merge_requires_merge_authorization(self):
        a, br, c = self.authorized()
        a = pb.Authorization(True, REPO, 'main', br, c, True, True, False)
        with self.assertRaises(pb.NotAuthorized):
            self.merge(a)

    def test_merge_crash_after_effect_reconciled(self):
        a, br, c = self.authorized()
        self.gh.fail['merge'] = (pb.TransportError('timeout'), True)
        self.assertEqual(self.merge(a)['phase'], 'merged')
        self.assertEqual(self.gh.merged, [1])

    def test_merge_timeout_without_effect_blocks_then_retries(self):
        a, br, c = self.authorized()
        self.gh.fail['merge'] = (pb.TransportError('timeout'), False)
        with self.assertRaises(pb.Blocked) as cm:
            self.merge(a)
        self.assertEqual(cm.exception.code, 'merge-unverified')
        self.assertEqual(self.merge(a)['phase'], 'merged')
        self.assertEqual(self.gh.merged, [1])


if __name__ == '__main__':
    unittest.main()


class TestTransactionIdentity(TestPublish):
    def merged_state(self):
        a, br, c = self.authorized()
        self.run_pub(self.pub(authorization=a), merge=True)
        return a

    def edit_state(self, fn):
        import json
        p = os.path.join(self.tmp, 'state.json')
        d = json.load(open(p))
        fn(d)
        json.dump(d, open(p, 'w'))

    def attempt(self, a, **kw):
        return self.run_pub(self.pub(authorization=a, **kw), merge=True)

    def test_different_repository_rejected(self):
        a = self.merged_state()
        other = pb.Publisher(self.gh, os.path.join(self.tmp, 'state.json'), 'other/repo', 'main', authorization=a)
        with self.assertRaises(pb.StateError):
            self.run_pub(other, merge=True)

    def test_different_base_branch_rejected(self):
        a = self.merged_state()
        other = pb.Publisher(self.gh, os.path.join(self.tmp, 'state.json'), REPO, 'release', authorization=a)
        with self.assertRaises(pb.StateError):
            self.run_pub(other, merge=True)

    def test_different_source_change_rejected(self):
        a = self.merged_state()
        head2 = commit_files(self.priv, {'new.txt': 'changed\n'})
        acc2 = pb.Accepted(self.phead, head2, pb.source_changes(self.priv, self.phead, head2))
        with self.assertRaises(pb.StateError):
            self.run_pub(self.pub(authorization=a), merge=True, acc=acc2)

    def test_different_settings_rejected(self):
        a = self.merged_state()
        with self.assertRaises(pb.StateError):
            self.attempt(a, merge_method='rebase')
        with self.assertRaises(pb.StateError):
            self.attempt(a, kind='milestone')

    def test_matching_completed_transaction_idempotent(self):
        a = self.merged_state()
        st = self.attempt(a)
        self.assertEqual(st['phase'], 'merged')
        self.assertEqual(self.gh.merged, [1])

    def test_recovered_remote_merge_matching_and_mismatched(self):
        a = self.merged_state()
        self.edit_state(lambda d: d.update(phase='pr_open'))
        self.assertEqual(self.attempt(a)['phase'], 'merged')
        self.edit_state(lambda d: d.update(phase='pr_open'))
        other = pb.Publisher(self.gh, os.path.join(self.tmp, 'state.json'), REPO, 'release', authorization=a)
        with self.assertRaises(pb.StateError):
            self.run_pub(other, merge=True)
        self.assertEqual(self.gh.merged, [1])

    def test_changed_commit_inputs_rejected_completed_and_recovered(self):
        import dataclasses
        a = self.merged_state()
        acc_sum = dataclasses.replace(self.acc, summary='Different summary.')
        acc_notes = dataclasses.replace(self.acc, notes=['extra note'])
        ev = self.evidence()
        ev_cmd = pb.Evidence(dict(ev.validation, commands=['other']), ev.review)
        ev_rev = pb.Evidence(ev.validation, dict(ev.review, reviewer='someone'))
        variants = [dict(acc=acc_sum), dict(acc=acc_notes), dict(evidence=ev_cmd), dict(evidence=ev_rev)]
        for phase in ('merged', 'pr_open'):
            for kw in variants:
                self.edit_state(lambda d: d.update(phase=phase))
                with self.assertRaises(pb.StateError):
                    self.run_pub(self.pub(authorization=a), merge=True, **kw)
            self.edit_state(lambda d: d.update(phase=phase))
            with self.assertRaises(pb.StateError):
                self.attempt(a, identity=pb.Identity(name='Duo Automation', email='other@example.com'))
        self.assertEqual(self.gh.merged, [1])

    def test_legacy_or_corrupt_identity_fails_closed(self):
        import json
        a = self.merged_state()
        good = json.load(open(os.path.join(self.tmp, 'state.json')))
        for mutate in (lambda d: d.pop('identity'), lambda d: d.update(identity=''), lambda d: d.update(identity=5),
                       lambda d: d.update(identity='0' * 64), lambda d: d.pop('branch'),
                       lambda d: d.pop('candidate'), lambda d: d.update(repo='other/repo')):
            self.edit_state(lambda d: (d.clear(), d.update(good)))
            self.edit_state(mutate)
            with self.assertRaises(pb.StateError):
                self.attempt(a)
        self.assertEqual(self.gh.merged, [1])


class Crash(BaseException):
    """Simulated process death (not caught by publisher's Exception handlers)."""


class TestCrashRecovery(TestPublish):
    def test_crash_after_merge_before_state_saved(self):
        a, br, c = self.authorized()
        self.run_pub(self.pub(authorization=a))
        orig = self.gh.merge_pr

        def merge(repo, number, head, base, method):
            orig(repo, number, head, base, method)
            commit_files(self.remote, {'merged.txt': 'm\n'})  # remote main advances
            raise Crash()
        self.gh.merge_pr = merge
        with self.assertRaises(Crash):
            self.run_pub(self.pub(authorization=a), merge=True)
        self.gh.merge_pr = orig
        st = self.run_pub(self.pub(authorization=a), merge=True)
        self.assertEqual(st['phase'], 'merged')
        self.assertEqual(self.gh.merged, [1])

    def test_crash_after_push_before_pushed_state(self):
        a, br, c = self.authorized()
        ev = self.evidence()
        orig = pb.State.save

        def save(state, **u):
            if u.get('phase') == 'pushed':
                raise Crash()
            return orig(state, **u)
        pb.State.save = save
        try:
            with self.assertRaises(Crash):
                self.run_pub(self.pub(authorization=a), evidence=ev)
        finally:
            pb.State.save = orig
        self.assertIn(br, self.gh.branches)
        acc2 = pb.Accepted(self.pbase, self.phead, self.acc.changes, summary='x')
        # changed inputs must not abandon the published revision
        with self.assertRaises(pb.CandidateChanged):
            self.run_pub(self.pub(authorization=a), evidence=ev, acc=acc2)
        # unchanged inputs resume
        self.assertEqual(self.run_pub(self.pub(authorization=a), evidence=ev)['phase'], 'pr_open')
        self.assertEqual(len(self.gh.prs), 1)


class TestModes(Base):
    def _head(self, mutate):
        git(self.priv, 'checkout', '-q', '-b', 'm', self.phead)
        mutate()
        git(self.priv, 'add', '-A')
        git(self.priv, 'commit', '-q', '-m', 'm')
        return git(self.priv, 'rev-parse', 'HEAD')

    def test_executable_bit_mismatch(self):
        head = self._head(lambda: os.chmod(Path(self.priv, 'b.txt'), 0o755))
        acc = pb.Accepted(self.pbase, head, pb.source_changes(self.priv, self.pbase, self.phead))
        with self.assertRaises(pb.UnexpectedChange):
            self.pub().prepare(self.priv, self.work, acc, self.evidence('x'), 'T')
        self.assertEqual(pb.source_changes(self.priv, self.phead, head)['b.txt'][0], '100755')

    def test_file_to_symlink_mismatch(self):
        def mut():
            os.unlink(Path(self.priv, 'new.txt'))
            os.symlink('n', Path(self.priv, 'new.txt'))
        head = self._head(mut)
        acc = pb.Accepted(self.pbase, head, pb.source_changes(self.priv, self.pbase, self.phead))
        with self.assertRaises(pb.UnexpectedChange):
            self.pub().prepare(self.priv, self.work, acc, self.evidence('x'), 'T')
