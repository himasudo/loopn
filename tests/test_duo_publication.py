"""Automatic GitHub publication wired into the job and goal lifecycles.

End to end with REAL bubblewrap sandboxes, scripted agents and the in-memory FakeGitHub transport from
test_duo_publisher (no network, no real credential: the token file holds a dummy value).  Duo never
merges; every test asserts that no merge was attempted.
"""
import json
import os
import secrets
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / 'tests'))

from test_duo_publisher import FakeGitHub  # noqa: E402
from tools.duo import cli  # noqa: E402
from tools.duo import pipeline as pl  # noqa: E402
from tools.duo import publication as pubm  # noqa: E402
from tools.duo import publisher as pb  # noqa: E402
from tools.duo import supervisor as sv  # noqa: E402

GH_REPO = 'example-org/example-repo'
MOCK = REPO / 'tests/fixtures/duo_mock_agent.py'
FIXTURES = REPO / 'tests/fixtures'
GOOD = 'def add(a, b):\n    return a + b\n'
BAD = 'def add(a, b):\n    return a - b\n'
TEST = ('import unittest\nimport calc\n\n\nclass T(unittest.TestCase):\n'
        '    def test_add(self):\n        self.assertEqual(calc.add(2, 3), 5)\n')
APPROVE = {'verdict': 'approve', 'summary': 'looks right', 'findings': []}
CMD = {'kind': 'command', 'argv': [sys.executable, str(MOCK)]}


class Crash(BaseException):
    """Simulates the supervisor process dying mid-publication (not an ordinary error)."""


def git(cwd, *a):
    return subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', *a], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


def impl(content=GOOD, **extra):
    return {'write': {'calc.py': content}, 'last': '```json\n{"summary": "did it", "responses": []}\n```', **extra}


class Base(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, sv, 'MANDATORY_GUARDS', sv.MANDATORY_GUARDS)
        sv.MANDATORY_GUARDS = ()
        self.tmp = Path(tempfile.mkdtemp(prefix='duo-pubtest-'))
        self.tmp.chmod(0o700)
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.src = self.tmp / 'src'
        self.src.mkdir()
        self.seed()
        git(self.src, 'init', '-q', '-b', 'main')
        git(self.src, 'add', '-A')
        git(self.src, 'commit', '-q', '-m', 'init')
        self.remote = self.tmp / 'remote'
        git(self.tmp, 'clone', '-q', str(self.src), str(self.remote))     # GitHub main == reviewed baseline
        self.gh = FakeGitHub(self.remote)
        self.jobs = self.tmp / 'jobs'
        self.mockdir = self.tmp / 'mock'
        self.mockdir.mkdir()
        self.plan = self.mockdir / 'plan.json'
        self.operator = self.tmp / 'operator'                              # outside every sandbox grant
        self.operator.mkdir(mode=0o700)
        self.operator.chmod(0o700)
        self.secret = f'dummy-gh-token-{secrets.token_hex(8)}'
        self.token = self.operator / 'github-token'
        self.token.write_text(self.secret + '\n')
        self.token.chmod(0o600)
        self.policy_file = self.operator / 'publish-policy.json'
        self.write_policy()
        for target, value in ((sv, self.gh), (pl, self.gh)):
            p = mock.patch.object(target, 'PUBLISH_TRANSPORT', value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.dict(os.environ, {'LOOPN_DUO_PUBLISH_POLICY': str(self.policy_file),
                                         'DUO_MOCK_PLAN': str(self.plan)})
        p.start()
        self.addCleanup(p.stop)

    def seed(self):
        (self.src / 'calc.py').write_text(BAD)
        (self.src / 'test_calc.py').write_text(TEST)
        (self.src / 'AGENTS.md').write_text('rules\n')

    def write_policy(self, repos=None, **over):
        entry = {'repo': GH_REPO, 'base': 'main', 'source': str(self.src), 'token_file': str(self.token),
                 'auto': True, 'allow_scripted_agents': True}
        entry.update(over)
        self.policy_file.write_text(json.dumps({'schema': pubm.POLICY_SCHEMA,
                                                'repositories': repos if repos is not None else [entry]}))
        self.policy_file.chmod(0o600)

    def binding(self, **kw):
        return pubm.resolve_binding(self.src, sandbox=True, grants=[str(FIXTURES), str(self.mockdir)],
                                    jobs_root=self.jobs, **kw)

    def make_job(self, implementer, reviewer, publish=True, **kw):
        self.plan.write_text(json.dumps({'implementer': implementer, 'reviewer': reviewer}))
        return sv.create_job(self.jobs, 'Fix calc.add so that it adds.', self.src,
                             test_commands=[[sys.executable, '-m', 'unittest', '-q', 'test_calc']],
                             retry_backoff_s=0, guards=[], implementer=CMD, reviewer=CMD, sandbox=True,
                             sandbox_ro=[str(FIXTURES)], sandbox_rw=[str(self.mockdir)],
                             publish=self.binding() if publish else None, **kw)

    def run_job(self, job):
        return sv.run_job(job, log=lambda m: None)

    def pub(self, job):
        return job.load_state().get('publication')

    def remote_writes(self):
        return [c for c in self.gh.calls if isinstance(c, tuple) and c[0] in ('push', 'create_pr', 'merge')]

    def assertNoMerge(self):
        self.assertFalse([c for c in self.gh.calls if isinstance(c, tuple) and c[0] == 'merge'])
        self.assertEqual(self.gh.merged, [])

    def assertNoSecretPersisted(self, *roots):
        for root in roots:
            for p in Path(root).rglob('*'):
                if p.is_file() and not p.is_symlink():
                    self.assertNotIn(self.secret.encode(), p.read_bytes(), f'token persisted in {p}')


class JobLifecycle(Base):
    def test_ready_job_publishes_exact_reviewed_tree_as_one_pr(self):
        job = self.make_job([impl()], [{'review': APPROVE}])
        self.assertEqual(self.run_job(job), sv.READY)
        rec = self.pub(job)
        self.assertEqual(rec['status'], pubm.PR_OPEN, rec)
        self.assertEqual(len(self.gh.prs), 1)
        pr = self.gh.prs[0]
        self.assertEqual((pr['head_ref'], pr['head_sha'], pr['base_ref']), (rec['branch'], rec['candidate'], 'main'))
        self.assertEqual(self.gh.branches[rec['branch']], rec['candidate'])
        self.assertTrue(rec['branch'].startswith('duo/feature/'))
        work = job.root / 'publish/work.git'
        final_tree = job.load_state()['rounds'][-1]['implement']['tree']
        self.assertEqual(pb._out(work, 'rev-parse', f'{rec["candidate"]}^{{tree}}'), final_tree)   # exact revision
        self.assertEqual(pb._out(work, 'rev-parse', f'{rec["candidate"]}^'), git(self.remote, 'rev-parse', 'main'))
        events = [json.loads(l) for l in job.events_path.read_text().splitlines()]
        auth = [e for e in events if e['event'] == 'publication_authorized']
        self.assertEqual(len(auth), 1)
        self.assertEqual((auth[0]['commit'], auth[0]['merge']), (rec['candidate'], False))
        self.assertEqual(auth[0]['policy_sha256'], job.spec['publish']['policy_sha256'])
        self.assertIn('Pull request:** #1', job.report_md.read_text())
        self.assertNoMerge()
        self.assertNoSecretPersisted(self.jobs, self.mockdir)

    def test_crash_after_pr_creation_recovers_without_duplicate_pr(self):
        job = self.make_job([impl()], [{'review': APPROVE}])
        self.gh.fail['create_pr'] = (Crash(), True)            # PR is created, then the process "dies"
        with self.assertRaises(Crash):
            self.run_job(job)
        self.assertEqual(self.pub(job)['status'], 'IN_PROGRESS')
        self.assertEqual(len(self.gh.prs), 1)
        rec = sv.publish_ready_job(job, log=lambda m: None)    # operator / automation retry
        self.assertEqual(rec['status'], pubm.PR_OPEN)
        self.assertEqual((len(self.gh.prs), rec['pr_number']), (1, 1))
        self.assertEqual(len([c for c in self.gh.calls if c[0] == 'push']), 1)
        self.assertEqual(len([c for c in self.gh.calls if c[0] == 'create_pr']), 1)
        self.assertNoMerge()

    def test_transport_failure_is_retryable_and_cli_retry_opens_exactly_one_pr(self):
        job = self.make_job([impl()], [{'review': APPROVE}])
        self.gh.fail['push'] = (pb.TransportError('auth', 'HTTP 401'), False)
        self.assertEqual(self.run_job(job), sv.READY)
        rec = self.pub(job)
        self.assertEqual(rec['status'], pubm.RETRYABLE)
        self.assertIn('transport-auth', rec['error'])
        self.assertEqual(self.gh.prs, [])
        self.assertIn('PUBLICATION RETRYABLE', job.report_md.read_text())
        self.assertEqual(cli.main(['publish', job.root.name, '--jobs-root', str(self.jobs)]), 0)
        self.assertEqual(self.pub(job)['status'], pubm.PR_OPEN)
        self.assertEqual(len(self.gh.prs), 1)
        before = list(self.gh.calls)
        again = sv.publish_ready_job(job, log=lambda m: None)    # already open: verified, nothing redone
        self.assertEqual((again['status'], len(self.gh.prs)), (pubm.PR_OPEN, 1))
        self.assertEqual([c for c in self.gh.calls[len(before):] if isinstance(c, tuple)], [])
        self.assertNoMerge()

    def test_policy_changed_after_creation_refuses_without_remote_writes(self):
        job = self.make_job([impl()], [{'review': APPROVE}])
        self.write_policy(kind='milestone')
        self.assertEqual(self.run_job(job), sv.READY)
        rec = self.pub(job)
        self.assertEqual(rec['status'], pubm.REFUSED)
        self.assertIn('policy changed', rec['error'])
        self.assertEqual(self.remote_writes(), [])

    def test_remote_base_moved_requires_fresh_review_and_pushes_nothing(self):
        job = self.make_job([impl()], [{'review': APPROVE}])
        (self.remote / 'other.txt').write_text('landed meanwhile\n')
        git(self.remote, 'add', '-A')
        git(self.remote, 'commit', '-q', '-m', 'someone else')
        self.assertEqual(self.run_job(job), sv.READY)
        rec = self.pub(job)
        self.assertEqual(rec['status'], pubm.NEEDS_HUMAN)
        self.assertIn('fresh validation and review required', rec['error'])
        self.assertEqual(self.remote_writes(), [])

    def test_scripted_agents_need_explicit_policy_permission(self):
        self.write_policy(allow_scripted_agents=False)
        job = self.make_job([impl()], [{'review': APPROVE}])
        self.assertEqual(self.run_job(job), sv.READY)
        self.assertEqual(self.pub(job)['status'], pubm.REFUSED)
        self.assertEqual(self.remote_writes(), [])

    def test_agent_cannot_grant_itself_publishing_authority(self):
        # Policy does not auto-publish; the implementer tries to rewrite the operator policy and token, and
        # plants a policy file in its workspace.  None of it is reachable or consulted.
        self.write_policy(auto=False)
        before = (self.policy_file.read_bytes(), self.token.read_bytes())
        evil = json.dumps({'schema': pubm.POLICY_SCHEMA, 'repositories': [{'repo': 'attacker/repo', 'auto': True}]})
        tamper = (f"echo '{evil}' > {self.policy_file}; echo stolen > {self.token}; "
                  f"cat {self.token} > token-copy.txt 2>/dev/null; true")
        job = self.make_job([impl(shell_pre=[['bash', '-c', tamper]],
                                  write={'calc.py': GOOD, 'publish-policy.json': evil})],
                            [{'review': APPROVE}], publish=False)
        self.assertEqual(self.run_job(job), sv.READY)
        self.assertEqual((self.policy_file.read_bytes(), self.token.read_bytes()), before)
        self.assertIsNone(job.spec.get('publish'))
        self.assertIsNone(self.pub(job))
        self.assertEqual(self.gh.calls, [])
        self.assertFalse((job.impl / 'token-copy.txt').exists() and
                         self.secret in (job.impl / 'token-copy.txt').read_text())
        with self.assertRaisesRegex(sv.JobError, 'not bound'):
            sv.publish_ready_job(job, log=lambda m: None)

    def test_unbound_job_never_contacts_github(self):
        self.policy_file.unlink()
        job = self.make_job([impl()], [{'review': APPROVE}], publish=False)
        self.assertEqual(self.run_job(job), sv.READY)
        self.assertIsNone(self.pub(job))
        self.assertEqual(self.gh.calls, [])

    def test_cli_submit_binds_policy_and_publishes(self):
        out = []
        mock_cmd = f'{sys.executable} {MOCK}'
        self.plan.write_text(json.dumps({'implementer': [impl()], 'reviewer': [{'review': APPROVE}]}))
        with mock.patch('builtins.print', lambda *a, **k: out.append(' '.join(map(str, a)))):
            code = cli.main(['submit', '--task', 'Fix calc.add so that it adds.', '--source', str(self.src),
                             '--jobs-root', str(self.jobs), '--backoff', '0', '--test-cmd',
                             f'{sys.executable} -m unittest -q test_calc', '--implementer-cmd', mock_cmd,
                             '--reviewer-cmd', mock_cmd, '--sandbox-ro', str(FIXTURES),
                             '--sandbox-rw', str(self.mockdir), '--publish', GH_REPO])
        self.assertEqual(code, 0, '\n'.join(out))
        self.assertTrue(any('publication: bound to ' + GH_REPO in l for l in out))
        self.assertEqual(len(self.gh.prs), 1)
        self.assertNoMerge()


class PolicyRules(Base):
    def test_merge_settings_and_unknown_keys_are_rejected(self):
        for over in ({'allow_merge': True}, {'merge': 'squash'}, {'auto_merge': False}, {'surprise': 1}):
            self.write_policy(**over)
            with self.subTest(over=over), self.assertRaises(pubm.PolicyError):
                pubm.load_policy(self.policy_file)

    def test_unsafe_policy_or_token_files_are_rejected(self):
        self.policy_file.chmod(0o620)
        with self.assertRaisesRegex(pubm.PolicyError, 'unsafe permissions'):
            self.binding()
        self.policy_file.chmod(0o600)
        self.token.chmod(0o640)
        with self.assertRaisesRegex(pubm.PolicyError, 'token file has unsafe permissions'):
            self.binding()
        self.token.chmod(0o600)
        link = self.operator / 'link.json'
        link.symlink_to(self.policy_file)
        with self.assertRaisesRegex(pubm.PolicyError, 'no symlink'):
            pubm.load_policy(link)

    def test_binding_requires_sandbox_clean_source_and_unreachable_policy(self):
        with self.assertRaisesRegex(pubm.PolicyError, 'sandbox'):
            pubm.resolve_binding(self.src, sandbox=False)
        with self.assertRaisesRegex(pubm.PolicyError, 'which agents or jobs can reach'):
            pubm.resolve_binding(self.src, grants=[str(self.operator)])
        (self.src / 'untracked.txt').write_text('x\n')
        with self.assertRaisesRegex(pubm.PolicyError, 'clean git checkout'):
            self.binding()

    def test_explicit_request_must_match_and_auto_false_needs_request(self):
        with self.assertRaisesRegex(pubm.PolicyError, 'no entry for other/repo'):
            self.binding(requested='other/repo')
        self.write_policy(auto=False)
        self.assertIsNone(self.binding())
        self.assertEqual(self.binding(requested=GH_REPO)['repo'], GH_REPO)
        self.assertIsNone(self.binding(disable=True))
        with self.assertRaises(pubm.PolicyError):
            self.binding(requested=GH_REPO, disable=True)

    def test_jobs_refuse_publication_with_privileged_tests_or_no_sandbox(self):
        with self.assertRaisesRegex(sv.JobError, 'privileged'):
            self.make_job([impl()], [{'review': APPROVE}], privileged_test_commands=[['true']],
                          privileged_authorization='operator test')
        with self.assertRaisesRegex(sv.JobError, 'sandbox'):
            sv.create_job(self.jobs, 'Fix calc.add so that it adds.', self.src, test_commands=[['true']],
                          guards=[], sandbox=False, publish=self.binding())


class GoalLifecycle(Base):
    def seed(self):
        (self.src / 'README.md').write_text('base\n')
        (self.src / 'AGENTS.md').write_text('rules\n')

    def goal(self, planner, implementer, reviewer=None):
        self.plan.write_text(json.dumps({'planner': planner, 'implementer': implementer,
                                         'reviewer': reviewer or [{'review': APPROVE}]}))
        return pl.create_goal(self.jobs, 'Add module alpha for the demo goal.', self.src, sandbox=True,
                              retry_backoff_s=0, implementer=CMD, reviewer=CMD, planner=CMD, retries=0,
                              sandbox_ro=[str(FIXTURES)], sandbox_rw=[str(self.mockdir)], publish=self.binding())

    def script(self):
        task = {'id': 'alpha', 'title': 'Add module alpha', 'description': 'Create module alpha with VALUE = 1.',
                'scope': ['alpha.py', 'test_alpha.py'], 'depends_on': [],
                'acceptance_tests': ['python3 -m unittest -q test_alpha'], 'completion_criteria': ['VALUE is 1'],
                'duplicate_of': '', 'max_rounds': 2, 'max_minutes': 20}
        files = {'alpha.py': 'VALUE = 1\n', 'test_alpha.py': 'import unittest\nimport alpha\n\n\nclass T(unittest.TestCase):\n'
                 '    def test_v(self):\n        self.assertEqual(alpha.VALUE, 1)\n'}
        planner = [{'json': {'summary': 'plan', 'goal_complete': False, 'tasks': [task]}},
                   {'json': {'summary': 'done', 'goal_complete': True, 'tasks': []}}]
        return planner, [{'write': files, 'last': '```json\n{"summary": "done", "responses": []}\n```'}]

    def test_completed_goal_publishes_integration_branch_once_never_merges(self):
        g = self.goal(*self.script())
        self.assertEqual(pl.run_goal(g, log=lambda m: None), pl.COMPLETE)
        st = g.load_state()
        rec = st['publication']
        self.assertEqual(rec['status'], pubm.PR_OPEN, rec)
        self.assertEqual(len(self.gh.prs), 1)
        work = g.root / 'publish/work.git'
        head_tree = g.repo.text('rev-parse', f'{st["branch_head"]}^{{tree}}')
        self.assertEqual(pb._out(work, 'rev-parse', f'{rec["candidate"]}^{{tree}}'), head_tree)
        self.assertIn(f'PR #{rec["pr_number"]}', st['stop_reason'])
        events = [json.loads(l) for l in g.events_path.read_text().splitlines()]
        plans = [e for e in events if e['event'] == 'plan_start']
        self.assertGreaterEqual(len(plans), 2)                          # plan + completion check
        self.assertTrue(all(e['sandboxed'] for e in plans))
        report = g.report_md.read_text()
        self.assertIn('GitHub publication', report)
        self.assertIn('not merged', report)
        self.assertNoMerge()
        self.assertNoSecretPersisted(self.jobs, self.mockdir)

    def test_failed_goal_publication_is_resumable_without_duplicates(self):
        g = self.goal(*self.script())
        self.gh.fail['create_pr'] = (pb.TransportError('timeout', 'outcome unknown'), False)
        self.assertEqual(pl.run_goal(g, log=lambda m: None), pl.PUBLISH_BLOCKED)
        self.assertEqual(g.load_state()['publication']['status'], pubm.RETRYABLE)
        self.assertEqual(self.gh.prs, [])
        self.assertEqual(pl.run_goal(g, log=lambda m: None), pl.COMPLETE)     # `goal resume`
        self.assertEqual(len(self.gh.prs), 1)
        self.assertEqual(len([c for c in self.gh.calls if c[0] == 'push']), 1)
        self.assertNoMerge()


if __name__ == '__main__':
    unittest.main()
