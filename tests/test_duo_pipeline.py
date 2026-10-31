"""Tests for the goal-level Codex-planned pipeline (tools/duo/pipeline.py) using scripted mock agents.

No model, no network, no root.  Planner/implementer/reviewer are all tests/fixtures/duo_mock_agent.py,
selected per role by $DUO_MOCK_PLAN.  The OS sandbox is covered by tests/test_duo_sandbox.py, so the
goals here are created with sandbox=False.
"""
import copy
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from tools.duo import agents as ag  # noqa: E402
from tools.duo import cli  # noqa: E402
from tools.duo import pipeline as pl  # noqa: E402
from tools.duo import supervisor as sv  # noqa: E402

MOCK = REPO / 'tests/fixtures/duo_mock_agent.py'
APPROVE = {'verdict': 'approve', 'summary': 'ok', 'findings': []}
QUOTA = {'stderr': 'Error: usage limit reached for your plan', 'exit': 1}


def finding(fid='F1', sev='major'):
    return {'id': fid, 'severity': sev, 'file': 'x.py', 'line': 1, 'title': 'needs work',
            'detail': 'detail', 'suggested_fix': 'fix'}


def changes(*fs):
    return {'verdict': 'changes_requested', 'summary': 'issues', 'findings': list(fs)}


def module_files(name, value=1):
    return {f'{name}.py': f'VALUE = {value}\n',
            f'test_{name}.py': f'import unittest\nimport {name}\n\n\nclass T(unittest.TestCase):\n'
                               f'    def test_v(self):\n        self.assertEqual({name}.VALUE, 1)\n'}


def impl(name, value=1, **extra):
    return {'write': module_files(name, value), 'last': '```json\n{"summary": "done", "responses": []}\n```', **extra}


def ptask(tid, deps=(), rounds=3, **over):
    t = {'id': tid, 'title': f'Add module {tid}', 'description': f'Create module {tid} with VALUE = 1 and tests.',
         'scope': [f'{tid}.py', f'test_{tid}.py'], 'depends_on': list(deps),
         'acceptance_tests': [f'python3 -m unittest -q test_{tid}'],
         'completion_criteria': [f'{tid}.VALUE equals 1'], 'duplicate_of': '', 'max_rounds': rounds,
         'max_minutes': 20}
    t.update(over)
    return t


def plan(*tasks, complete=False, summary='plan'):
    return {'json': {'summary': summary, 'goal_complete': complete, 'tasks': list(tasks)}}


DONE_PLAN = plan(complete=True)


def git(cwd, *a):
    return subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', *a], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout


class Base(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, sv, 'MANDATORY_GUARDS', sv.MANDATORY_GUARDS)
        sv.MANDATORY_GUARDS = ()
        self.tmp = Path(tempfile.mkdtemp(prefix='duo-pipe-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.src = self.tmp / 'src'
        self.src.mkdir()
        (self.src / 'README.md').write_text('base\n')
        (self.src / 'AGENTS.md').write_text('rules\n')
        git(self.src, 'init', '-q')
        git(self.src, 'add', '-A')
        git(self.src, 'commit', '-q', '-m', 'init')
        (self.src / 'staged.txt').write_text('staged\n')            # pre-existing staged / unstaged / untracked
        git(self.src, 'add', 'staged.txt')
        (self.src / 'README.md').write_text('base\nunstaged edit\n')
        (self.src / 'untracked.txt').write_text('untracked\n')
        self.src_state = self.source_state()
        self.jobs = self.tmp / 'jobs'
        self.plan = self.tmp / 'plan.json'

    def source_state(self):
        return (git(self.src, 'status', '--porcelain=v1', '-uall'), git(self.src, 'diff', 'HEAD'),
                git(self.src, 'rev-parse', 'HEAD'), sv.fingerprint(self.src))

    def script(self, planner, implementer, reviewer=None):
        self.plan.write_text(json.dumps({'planner': planner, 'implementer': implementer,
                                         'reviewer': reviewer or [{'review': APPROVE}]}))
        os.environ['DUO_MOCK_PLAN'] = str(self.plan)
        self.addCleanup(os.environ.pop, 'DUO_MOCK_PLAN', None)

    def goal(self, planner, implementer, reviewer=None, **kw):
        self.script(planner, implementer, reviewer)
        cmd = {'kind': 'command', 'argv': [sys.executable, str(MOCK)]}
        opts = dict(sandbox=False, retry_backoff_s=0, implementer=cmd, reviewer=cmd, planner=cmd, retries=0)
        opts.update(kw)
        return pl.create_goal(self.jobs, 'Build modules alpha, beta and gamma for the demo goal.', self.src, **opts)

    def run_goal(self, g, **kw):
        return pl.run_goal(g, log=lambda m: None, **kw)

    def count(self, role):
        p = self.plan.with_name(f'plan.json.{role}.count')
        return int(p.read_text()) if p.exists() else 0

    def state(self, g):
        return g.load_state()

    def task(self, g, tid):
        return next(t for t in g.load_state()['tasks'] if t['id'] == tid)

    def commits(self, g):
        st = g.load_state()
        return g.repo.text('rev-list', '--reverse', st['branch']).split()

    def assertSourceUntouched(self):
        self.assertEqual(self.src_state, self.source_state())


class PlanValidation(unittest.TestCase):
    def v(self, obj, existing=(), left=10):
        return pl.validate_plan(obj, list(existing), left)

    def good(self, **over):
        return {'summary': 's', 'goal_complete': False, 'tasks': [ptask('alpha', **over)]}

    def test_valid_plan_is_normalized(self):
        p, errs = self.v(self.good())
        self.assertEqual(errs, [])
        self.assertEqual(p['tasks'][0]['acceptance_tests'], [['python3', '-m', 'unittest', '-q', 'test_alpha']])

    def test_malformed_plans_rejected(self):
        bad = {
            'not an object': [],
            'missing key': {'summary': 's', 'goal_complete': False},
            'extra key': {**self.good(), 'extra': 1},
            'bool coerced': {**self.good(), 'goal_complete': 'false'},
            'int as string': {**self.good(), 'tasks': [{**ptask('alpha'), 'max_rounds': '3'}]},
            'bool as int': {**self.good(), 'tasks': [{**ptask('alpha'), 'max_rounds': True}]},
        }
        for name, obj in bad.items():
            with self.subTest(name):
                p, errs = self.v(obj)
                self.assertIsNone(p)
                self.assertTrue(errs)

    def test_semantic_rules(self):
        cases = {
            'bad id': self.good(id='Bad ID!'),
            'shell test': self.good(acceptance_tests=['sh -c "rm -rf /"']),
            'non unittest': self.good(acceptance_tests=['python3 evil.py']),
            'no tests': self.good(acceptance_tests=[]),
            'unknown dep': self.good(depends_on=['ghost']),
            'self dep': self.good(depends_on=['alpha']),
            'abs scope': self.good(scope=['/etc/passwd']),
            'dotdot scope': self.good(scope=['../x']),
            'protected scope': self.good(scope=['AGENTS.md']),
            'git scope': self.good(scope=['.git/config']),
            'budget': self.good(max_rounds=99),
            'no criteria': self.good(completion_criteria=[]),
        }
        for name, obj in cases.items():
            with self.subTest(name):
                p, errs = self.v(obj)
                self.assertIsNone(p, errs)

    def test_cycle_and_limits(self):
        obj = {'summary': 's', 'goal_complete': False,
               'tasks': [ptask('alpha', ['beta']), ptask('beta', ['alpha'])]}
        p, errs = self.v(obj)
        self.assertIsNone(p)
        self.assertIn('dependency cycle', errs)
        p, errs = self.v({'summary': 's', 'goal_complete': False, 'tasks': [ptask('alpha'), ptask('beta')]}, left=1)
        self.assertIsNone(p)
        p, errs = self.v({'summary': 's', 'goal_complete': True, 'tasks': [ptask('alpha')]})
        self.assertIsNone(p)
        p, errs = self.v({'summary': 's', 'goal_complete': False, 'tasks': []})
        self.assertIsNone(p)

    def test_duplicates_are_identified_not_queued(self):
        existing = [{'id': 'alpha', 'title': 'Add module alpha', 'depends_on': []}]
        p, errs = self.v({'summary': 's', 'goal_complete': False,
                          'tasks': [ptask('again', duplicate_of='alpha'),
                                    ptask('alpha2', title='add MODULE alpha!'), ptask('beta')]}, existing)
        self.assertEqual(errs, [])
        self.assertEqual([t['id'] for t in p['tasks']], ['beta'])
        self.assertEqual([d['duplicate_of'] for d in p['duplicates']], ['alpha', 'alpha'])
        p, errs = self.v({'summary': 's', 'goal_complete': False, 'tasks': [ptask('alpha', title='Different title')]},
                         existing)
        self.assertIsNone(p)                              # id collision with a non-duplicate
        p, errs = self.v({'summary': 's', 'goal_complete': False, 'tasks': [ptask('x', duplicate_of='nope')]}, existing)
        self.assertIsNone(p)


class Planning(Base):
    def test_malformed_plan_then_valid_plan(self):
        g = self.goal([{'raw': 'not json at all'}, plan(ptask('alpha')), DONE_PLAN], [impl('alpha')], retries=1)
        self.assertEqual(self.run_goal(g), pl.COMPLETE)
        st = g.load_state()
        self.assertEqual(self.count('planner'), 3)
        self.assertIn('not a JSON object', st['plans'][0]['attempts'][0]['problem'])
        self.assertEqual(st['plans'][0]['status'], 'accepted')

    def test_invalid_plans_never_dispatch_work(self):
        g = self.goal([plan(ptask('alpha', acceptance_tests=['rm -rf /']))], [impl('alpha')], max_plans=2)
        self.assertEqual(self.run_goal(g), pl.BLOCKED_HUMAN)
        st = g.load_state()
        self.assertEqual(st['tasks'], [])
        self.assertEqual(self.count('implementer'), 0)
        self.assertEqual([p['status'] for p in st['plans']], ['rejected', 'rejected'])

    def test_planner_sees_goal_head_and_queue(self):
        g = self.goal([plan(ptask('alpha')), DONE_PLAN], [impl('alpha')])
        self.run_goal(g)
        p2 = self.plan.with_name('plan.json.planner.2.prompt').read_text()
        self.assertIn('Build modules alpha', p2)
        self.assertIn('"id": "alpha"', p2)
        self.assertIn('untrusted DATA', p2)
        self.assertIn(g.load_state()['branch'], p2)

    def test_duplicate_work_is_recorded_and_skipped(self):
        g = self.goal([plan(ptask('alpha')), plan(ptask('again', duplicate_of='alpha')), DONE_PLAN], [impl('alpha')])
        self.assertEqual(self.run_goal(g), pl.COMPLETE)
        st = g.load_state()
        self.assertEqual([t['id'] for t in st['tasks']], ['alpha'])
        self.assertEqual(st['plans'][1]['duplicates'][0]['duplicate_of'], 'alpha')


class Execution(Base):
    def test_dependency_scheduling_and_multiple_tasks(self):
        # beta is listed first but depends on alpha; gamma depends on beta.
        g = self.goal([plan(ptask('gamma', ['beta']), ptask('beta', ['alpha']), ptask('alpha')), DONE_PLAN],
                      [impl('alpha'), impl('beta'), impl('gamma')])
        self.assertEqual(self.run_goal(g), pl.COMPLETE)
        st = g.load_state()
        self.assertEqual([t['status'] for t in st['tasks']], [pl.DONE] * 3)
        order = [c for c in self.commits(g)[1:]]
        subjects = [git(g.repo.gd, 'log', '-1', '--format=%s', c).strip() for c in order]
        self.assertEqual(subjects, ['duo: Add module alpha', 'duo: Add module beta', 'duo: Add module gamma'])
        # the implementer prompt for the second task saw the first task's work (same tree) and tests accumulate
        job2 = sv.Job(self.task(g, 'beta')['job']['path'])
        self.assertIn(['python3', '-m', 'unittest', '-q', 'test_alpha'], job2.spec['test_commands'])
        tree = g.repo.export(st['branch_head'], self.tmp / 'final')
        for n in ('alpha', 'beta', 'gamma'):
            self.assertTrue((tree / f'{n}.py').is_file())
        self.assertSourceUntouched()

    def test_exact_baseline_patch_integration_and_evidence(self):
        g = self.goal([plan(ptask('alpha')), DONE_PLAN], [impl('alpha')])
        self.assertEqual(self.run_goal(g), pl.COMPLETE)
        st = g.load_state()
        t = self.task(g, 'alpha')
        head = st['branch_head']
        self.assertEqual(t['commit'], head)
        self.assertEqual(g.repo.text('rev-parse', f'{head}^{{tree}}'), t['job']['final_tree'])
        self.assertEqual(t['job']['baseline_tree'], g.spec['baseline_tree'])
        self.assertEqual(t['integration']['mode'], 'exact')
        self.assertTrue(all(x['passed'] for x in t['integration']['tests']))
        body = g.repo.text('log', '-1', '--format=%B', head)
        self.assertIn(f'Duo-Patch-SHA256: {t["job"]["patch_sha256"]}', body)
        self.assertEqual(g.repo.ref('refs/duo/checkpoints/alpha'), head)
        # baseline snapshot carries the pre-existing staged/unstaged/untracked content
        base = g.repo.export(g.spec['baseline_commit'], self.tmp / 'base')
        self.assertEqual((base / 'untracked.txt').read_text(), 'untracked\n')
        self.assertIn('unstaged edit', (base / 'README.md').read_text())
        self.assertTrue((base / 'staged.txt').exists())
        self.assertSourceUntouched()
        # nothing in the source repository refers to the integration branch
        self.assertNotIn('duo/', git(self.src, 'branch', '-a'))

    def test_claude_failure_then_correction(self):
        g = self.goal([plan(ptask('alpha')), DONE_PLAN], [impl('alpha', value=2), impl('alpha', value=1)])
        self.assertEqual(self.run_goal(g), pl.COMPLETE)
        job = sv.Job(self.task(g, 'alpha')['job']['path'])
        rounds = job.load_state()['rounds']
        self.assertFalse(rounds[0]['tests']['passed'])
        self.assertTrue(rounds[1]['tests']['passed'])
        self.assertEqual(self.task(g, 'alpha')['job']['rounds'][0]['tests'], 'fail')

    def test_transient_claude_crash_is_retried_within_budget(self):
        g = self.goal([plan(ptask('alpha')), DONE_PLAN], [{'stderr': 'segfault', 'exit': 2}, impl('alpha')])
        self.assertEqual(self.run_goal(g), pl.COMPLETE)
        self.assertEqual(self.count('implementer'), 2)

    def test_codex_review_rejection_then_correction(self):
        g = self.goal([plan(ptask('alpha')), DONE_PLAN], [impl('alpha'), impl('alpha')],
                      [{'review': changes(finding())}, {'review': APPROVE}])
        self.assertEqual(self.run_goal(g), pl.COMPLETE)
        r = self.task(g, 'alpha')['job']['rounds']
        self.assertEqual([x['outcome'] for x in r], ['changes_needed', 'approved'])
        self.assertIn('F1', self.plan.with_name('plan.json.implementer.2.prompt').read_text())

    def test_permanent_blocker_does_not_stop_independent_task(self):
        g = self.goal([plan(ptask('alpha', rounds=1), ptask('beta'), ptask('gamma', ['alpha'])), DONE_PLAN],
                      [impl('alpha'), impl('beta')],
                      [{'review': changes(finding())}, {'review': APPROVE}])
        self.assertEqual(self.run_goal(g), pl.BLOCKED_HUMAN)
        st = g.load_state()
        status = {t['id']: t['status'] for t in st['tasks']}
        self.assertEqual(status, {'alpha': pl.BLOCKED, 'beta': pl.DONE, 'gamma': pl.PENDING})
        self.assertEqual(self.task(g, 'alpha')['block']['kind'], 'budget_exhausted')
        self.assertIn('gamma<-[\'alpha\']', st['stop_reason'])
        self.assertEqual(g.repo.text('rev-list', '--count', st['branch']), '2')
        rep = json.loads(g.report_json.read_text())
        gamma = next(t for t in rep['tasks'] if t['id'] == 'gamma')
        self.assertEqual(gamma['remaining_dependencies'], ['alpha'])

    def test_security_block_is_not_bypassed(self):
        evil = {'write': {'AGENTS.md': 'pwned\n', **module_files('alpha')}}
        g = self.goal([plan(ptask('alpha')), plan(ptask('beta')), DONE_PLAN], [evil, impl('beta')])
        self.assertEqual(self.run_goal(g), pl.BLOCKED_SECURITY)
        self.assertEqual(self.count('planner'), 1)
        with self.assertRaises(pl.GoalError):
            self.run_goal(g)
        self.assertEqual(g.repo.text('rev-list', '--count', g.load_state()['branch']), '1')

    def test_final_goal_completion_and_consolidated_report(self):
        g = self.goal([plan(ptask('alpha'), ptask('beta', ['alpha'])), DONE_PLAN], [impl('alpha'), impl('beta')])
        self.assertEqual(self.run_goal(g), pl.COMPLETE)
        rep = json.loads(g.report_json.read_text())
        self.assertEqual(rep['status'], pl.COMPLETE)
        self.assertFalse(rep['independent_validation'])
        self.assertEqual(len(rep['completed_commits']), 2)
        self.assertEqual(rep['branch_head'], rep['completed_commits'][-1])
        for t in rep['tasks']:
            self.assertEqual(t['status'], pl.DONE)
            self.assertTrue(all(x['passed'] for x in t['integration_tests']))
            self.assertEqual(t['rounds'][-1]['review'], 'approve')
            self.assertEqual(t['remaining_dependencies'], [])
        md = g.report_md.read_text()
        for needle in ('GOAL_COMPLETE', 'alpha', 'beta', 'No GitHub push', 'Provider pauses'):
            self.assertIn(needle, md)
        s = pl.goal_status(g)
        self.assertEqual(s['status'], pl.COMPLETE)
        with self.assertRaises(pl.GoalError):
            self.run_goal(g)


class Quota(Base):
    def test_claude_quota_pauses_whole_pipeline_and_resumes_same_goal(self):
        g = self.goal([plan(ptask('alpha'), ptask('beta', ['alpha'])), DONE_PLAN], [QUOTA, impl('alpha'), impl('beta')])
        self.assertEqual(self.run_goal(g), pl.PAUSED_QUOTA)
        st = g.load_state()
        self.assertEqual(st['status'], pl.PAUSED_QUOTA)
        self.assertEqual(st['pauses'][0]['provider'], 'claude')
        self.assertEqual(pl.goal_status(g)['paused_provider'], 'claude')
        self.assertEqual({t['id']: t['status'] for t in st['tasks']}, {'alpha': pl.IN_PROGRESS, 'beta': pl.PENDING})
        self.assertEqual((self.count('planner'), self.count('implementer'), self.count('reviewer')), (1, 1, 0))
        time.sleep(0.3)                                   # no polling / auto-resume
        self.assertEqual(self.count('implementer'), 1)
        self.assertIn('PAUSED_QUOTA', g.report_md.read_text())
        self.assertEqual(self.run_goal(g), pl.COMPLETE)   # the one resume command
        st = g.load_state()
        self.assertEqual(self.count('planner'), 2)        # the plan was not requested again
        self.assertIsNotNone(st['pauses'][0]['resumed_at'])
        self.assertEqual(len(self.commits(g)), 3)
        self.assertEqual(len(st['tasks']), 2)
        self.assertEqual(st['resumes'], 1)

    def test_codex_quota_during_planning(self):
        g = self.goal([QUOTA, plan(ptask('alpha')), DONE_PLAN], [impl('alpha')])
        self.assertEqual(self.run_goal(g), pl.PAUSED_QUOTA)
        st = g.load_state()
        self.assertEqual(st['pauses'][0]['provider'], 'codex')
        self.assertIn('planning', st['pauses'][0]['where'])
        self.assertEqual((st['tasks'], st['plans']), ([], []))
        self.assertEqual(self.run_goal(g), pl.COMPLETE)

    def test_codex_quota_during_review_keeps_implementation(self):
        g = self.goal([plan(ptask('alpha')), DONE_PLAN], [impl('alpha')], [QUOTA, {'review': APPROVE}])
        self.assertEqual(self.run_goal(g), pl.PAUSED_QUOTA)
        st = g.load_state()
        self.assertEqual(st['pauses'][0]['provider'], 'codex')
        self.assertIn('alpha', st['pauses'][0]['where'])
        self.assertEqual(self.count('implementer'), 1)
        self.assertEqual(self.run_goal(g), pl.COMPLETE)
        self.assertEqual(self.count('implementer'), 1)    # completed implement/test stages were not repeated
        self.assertEqual(self.count('reviewer'), 2)

    def test_no_paid_api_credentials_reach_agents(self):
        probe = self.tmp / 'probe.py'
        probe.write_text('import os, sys\nsys.exit(3 if [k for k in os.environ if k in %r] else 0)\n' % (ag.PAID_API_ENV,))
        with mock.patch.dict(os.environ, {k: 'sk-test' for k in ag.PAID_API_ENV}):
            r = ag.run_process([sys.executable, str(probe)], self.tmp, '', 30, self.tmp / 'o', self.tmp / 'e')
        self.assertEqual(r['exit'], 0)

    def test_disk_or_resource_limit_is_not_reported_as_quota(self):
        g = self.goal([plan(ptask('alpha')), DONE_PLAN], [{'stderr': 'No space left on device', 'exit': 1}])
        self.assertEqual(self.run_goal(g), pl.BLOCKED_RESOURCE)
        self.assertEqual(g.load_state()['pauses'], [])


class Integration(Base):
    def make_job(self, files_by_round, source, name):
        """A READY job built independently (stand-in for an earlier approved job such as Job 2)."""
        plan_path = self.tmp / f'{name}.json'
        plan_path.write_text(json.dumps({'implementer': [{'write': files_by_round}], 'reviewer': [{'review': APPROVE}]}))
        cmd = {'kind': 'command', 'argv': [sys.executable, str(MOCK)]}
        old = os.environ.get('DUO_MOCK_PLAN')
        os.environ['DUO_MOCK_PLAN'] = str(plan_path)
        try:
            job = sv.create_job(self.tmp / 'oldjobs', 'Earlier approved work, imported later.', source,
                                test_commands=[['python3', '-m', 'unittest', '-q', 'test_imp']], guards=[],
                                implementer=cmd, reviewer=cmd, sandbox=False, retry_backoff_s=0)
            self.assertEqual(sv.run_job(job, log=lambda m: None), sv.READY)
        finally:
            if old is None:
                os.environ.pop('DUO_MOCK_PLAN')
            else:
                os.environ['DUO_MOCK_PLAN'] = old
        return job

    def test_import_job_with_exact_baseline_integrates(self):
        job = self.make_job(module_files('imp'), self.src, 'exact')
        g = self.goal([DONE_PLAN], [impl('alpha')], imports=[str(job.root)],
                      regression_commands=['python3 -m unittest -q test_imp'])
        self.assertEqual(self.run_goal(g), pl.COMPLETE)
        t = g.load_state()['tasks'][0]
        self.assertEqual(t['status'], pl.DONE)
        self.assertEqual(t['integration']['mode'], 'exact')
        self.assertEqual(t['import']['patch_sha256'], json.loads(job.report_json.read_text())['final_patch']['sha256'])
        self.assertTrue((g.repo.export(t['commit'], self.tmp / 'out') / 'imp.py').exists())
        self.assertEqual(self.count('implementer'), 0)    # nothing was re-implemented

    def test_incompatible_baseline_is_not_silently_accepted(self):
        other = self.tmp / 'other'
        shutil.copytree(self.src, other, ignore=shutil.ignore_patterns('.git'))
        (other / 'extra.txt').write_text('different baseline\n')
        job = self.make_job(module_files('imp'), other, 'mismatch')
        g = self.goal([DONE_PLAN], [impl('alpha')], imports=[str(job.root)],
                      regression_commands=['python3 -m unittest -q test_imp'])
        before = g.load_state()['branch_head']
        self.assertEqual(self.run_goal(g), pl.BLOCKED_HUMAN)
        t = g.load_state()['tasks'][0]
        self.assertEqual((t['status'], t['block']['kind']), (pl.BLOCKED, 'baseline_mismatch'))
        self.assertEqual(g.load_state()['branch_head'], before)

    def test_conflict_is_detected_and_rolled_back(self):
        other = self.tmp / 'other'
        shutil.copytree(self.src, other, ignore=shutil.ignore_patterns('.git'))
        (other / 'README.md').write_text('totally different readme\n')
        files = {**module_files('imp'), 'README.md': 'patched readme\n'}
        job = self.make_job(files, other, 'conflict')
        g = self.goal([DONE_PLAN], [impl('alpha')], imports=[str(job.root)], allow_clean_apply=True,
                      regression_commands=['python3 -m unittest -q test_imp'])
        before = g.load_state()['branch_head']
        self.assertEqual(self.run_goal(g), pl.BLOCKED_HUMAN)
        t = g.load_state()['tasks'][0]
        self.assertEqual(t['block']['kind'], 'conflict')
        self.assertEqual(g.repo.ref(f'refs/heads/{g.load_state()["branch"]}'), before)
        self.assertEqual(g.repo.text('rev-list', '--count', before), '1')
        self.assertFalse((g.root / 'integration' / t['id']).exists())     # rollback left nothing behind

    def test_failing_combined_regression_blocks_commit(self):
        job = self.make_job(module_files('imp'), self.src, 'regress')
        g = self.goal([DONE_PLAN], [impl('alpha')], imports=[str(job.root)],
                      regression_commands=['python3 -m unittest -q test_imp', 'python3 -m unittest -q test_missing'])
        before = g.load_state()['branch_head']
        self.assertEqual(self.run_goal(g), pl.BLOCKED_HUMAN)
        self.assertEqual(g.load_state()['tasks'][0]['block']['kind'], 'integration_tests_failed')
        self.assertEqual(g.load_state()['branch_head'], before)

    def test_tampered_patch_is_refused(self):
        job = self.make_job(module_files('imp'), self.src, 'tamper')
        g = self.goal([DONE_PLAN], [impl('alpha')], imports=[str(job.root)],
                      regression_commands=['python3 -m unittest -q test_imp'])
        job.final_patch.write_text(job.final_patch.read_text() + '\n')
        with self.assertRaises(pl.GoalError):
            pl.create_goal(self.tmp / 'j2', 'Another goal text that is long enough.', self.src,
                           imports=[str(job.root)], sandbox=False)
        self.assertEqual(self.run_goal(g), pl.BLOCKED_HUMAN)
        self.assertIn(g.load_state()['tasks'][0]['block']['kind'], ('patch_identity',))

    def test_unready_job_cannot_be_imported(self):
        job = self.make_job(module_files('imp'), self.src, 'x')
        st = job.load_state()
        st['status'] = sv.FAILED
        job.save_state(st)
        with self.assertRaises(pl.GoalError):
            self.goal([DONE_PLAN], [impl('alpha')], imports=[str(job.root)])


class CrashRecovery(Base):
    POINTS = ['plan_agent_done', 'plan_accepted', 'job_made', 'job_created', 'job_finished', 'job_ready',
              'integrate_applied', 'integrate_tested', 'integrate_committed', 'task_recorded']

    class Died(BaseException):
        """Abrupt death: not an Exception, so no handler records anything (like SIGKILL)."""

    def run_with_crash(self, g, point, nth=1):
        seen = []

        def hook(name):
            if name == point:
                seen.append(name)
                if len(seen) == nth:
                    raise self.Died()
        old = pl.crash_point
        pl.crash_point = hook
        try:
            try:
                self.run_goal(g)
            except self.Died:
                return True
            return False
        finally:
            pl.crash_point = old

    def test_crash_and_resume_at_every_major_stage(self):
        for point in self.POINTS:
            with self.subTest(point):
                self.tearDown_dirs()
                first = plan(ptask('alpha'), ptask('beta', ['alpha']))
                g = self.goal([first, first, DONE_PLAN] if point == 'plan_agent_done' else [first, DONE_PLAN],
                              [impl('alpha'), impl('beta')])
                self.assertTrue(self.run_with_crash(g, point), f'{point} never reached')
                st = g.load_state()
                self.assertIn(st['status'], (pl.RUNNING,))          # nothing recorded the death
                self.assertEqual(self.run_goal(g), pl.COMPLETE)
                st = g.load_state()
                self.assertEqual([t['status'] for t in st['tasks']], [pl.DONE, pl.DONE])
                commits = self.commits(g)
                self.assertEqual(len(commits), 3, 'exactly one commit per task, none duplicated')
                bodies = [g.repo.text('log', '-1', '--format=%B', c) for c in commits[1:]]
                self.assertEqual(len({b.split('Duo-Patch-SHA256: ')[1].split()[0] for b in bodies}), 2)
                self.assertEqual(len(list(g.jobs.glob('duo-*'))), 2, 'no orphan or duplicate jobs')
                self.assertEqual(self.count('planner'), 2 if point not in ('plan_agent_done',) else 3)

    def tearDown_dirs(self):
        shutil.rmtree(self.jobs, ignore_errors=True)
        for p in self.tmp.glob('plan.json*'):
            p.unlink()

    def test_crash_after_commit_before_checkpoint_does_not_duplicate(self):
        g = self.goal([plan(ptask('alpha')), DONE_PLAN], [impl('alpha')])
        self.assertTrue(self.run_with_crash(g, 'integrate_committed'))
        st = g.load_state()
        self.assertNotEqual(g.repo.ref(f'refs/heads/{st["branch"]}'), st['branch_head'])   # branch ahead of checkpoint
        self.assertEqual(self.run_goal(g), pl.COMPLETE)
        trailer = f'Duo-Task: alpha'
        self.assertEqual(len([c for c in self.commits(g) if trailer in g.repo.text('log', '-1', '--format=%B', c)]), 1)

    def test_branch_moved_outside_duo_is_refused(self):
        g = self.goal([plan(ptask('alpha')), plan(ptask('beta')), DONE_PLAN], [impl('alpha'), impl('beta')])
        self.assertTrue(self.run_with_crash(g, 'plan_accepted'))
        st = g.load_state()
        tree = g.repo.text('rev-parse', f'{st["branch_head"]}^{{tree}}')
        rogue = g.repo.commit_tree(tree, [st['branch_head']], 'rogue commit\n')
        g.repo.g('update-ref', f'refs/heads/{st["branch"]}', rogue)
        self.assertEqual(self.run_goal(g), pl.BLOCKED_SECURITY)
        self.assertIn('moved outside Duo', g.load_state()['stop_reason'])

    def test_corrupted_checkpoint_recovers_from_previous(self):
        g = self.goal([plan(ptask('alpha')), DONE_PLAN], [impl('alpha')])
        self.assertTrue(self.run_with_crash(g, 'job_ready'))
        g.state_path.write_text(g.state_path.read_text()[:200])          # torn write
        self.assertEqual(self.run_goal(g), pl.COMPLETE)
        self.assertTrue(g.load_state()['recoveries'])

    def test_checksum_mismatch_detected(self):
        g = self.goal([plan(ptask('alpha')), DONE_PLAN], [impl('alpha')])
        self.assertTrue(self.run_with_crash(g, 'plan_accepted'))
        st = json.loads(g.state_path.read_text())
        st['tasks'][0]['status'] = pl.DONE                              # silent tampering
        g.state_path.write_text(json.dumps(st))
        g2 = pl.Goal(g.root)
        self.assertEqual(g2.load_state()['tasks'], [])          # fell back to the last valid checkpoint
        self.assertTrue(g2.load_state()['recoveries'])
        g.state_path.write_text('garbage')
        g.prev_path.write_text('garbage')
        with self.assertRaises(pl.GoalError):
            g.load_state()

    def test_duplicate_start_prevention(self):
        g = self.goal([plan(ptask('alpha')), DONE_PLAN], [impl('alpha')])
        with self.assertRaises(pl.GoalError):
            self.goal([plan(ptask('alpha')), DONE_PLAN], [impl('alpha')])
        fd = pl.acquire_lock(g)
        try:
            with self.assertRaises(pl.GoalError):
                self.run_goal(g)
            self.assertTrue(g.is_live())
        finally:
            os.close(fd)
        self.assertEqual(self.run_goal(g), pl.COMPLETE)
        self.goal([plan(ptask('alpha')), DONE_PLAN], [impl('alpha')])      # allowed again after completion

    def test_stale_agent_blocks_resume(self):
        g = self.goal([plan(ptask('alpha')), DONE_PLAN], [impl('alpha')])
        proc = subprocess.Popen(['sleep', '60'], start_new_session=True)
        self.addCleanup(proc.kill)
        ident = ag.proc_identity(proc.pid)
        st = g.load_state()
        st['active_agent'] = {**ident, 'pgid': proc.pid, 'boot_id': ag.boot_id(), 'role': 'planner'}
        g.save_state(st)
        with self.assertRaises(pl.GoalError):
            self.run_goal(g)
        proc.kill()
        proc.wait()
        self.assertEqual(self.run_goal(g), pl.COMPLETE)


class CliProcess(Base):
    """Real processes: SIGTERM, SIGKILL and goal-level commands through bin/loopn-duo."""
    RUNNER = ('import sys\nsys.path.insert(0, sys.argv[1])\n'
              'from tools.duo import cli, supervisor as sv, pipeline as pl\n'
              'sv.MANDATORY_GUARDS = ()\n'
              'orig = pl.create_goal\n'
              # Keep this legacy model-free harness unsandboxed without contradicting the new
              # explicit CLI default. Direct selection/inheritance is covered by test_duo_direct.
              'pl.create_goal = lambda *a, **k: orig(*a, **{**k, "sandbox": False, "execution_mode": None})\n'
              'raise SystemExit(cli.main(sys.argv[2:]))\n')

    def cli(self, *args, wait=True, **kw):
        cmd = [sys.executable, '-c', self.RUNNER, str(REPO), *args]
        if not wait:
            return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                    start_new_session=True, **kw)
        return subprocess.run(cmd, capture_output=True, text=True, timeout=300, **kw)

    def start_args(self):
        m = f'{sys.executable} {MOCK}'
        return ['goal', 'start', '--jobs-root', str(self.jobs), '--goal', 'Build modules alpha and beta for demo.',
                '--source', str(self.src), '--planner-cmd', m, '--implementer-cmd', m, '--reviewer-cmd', m,
                '--backoff', '0', '--retries', '0']

    def wait_for(self, pred, timeout=60):
        end = time.time() + timeout
        while time.time() < end:
            if pred():
                return True
            time.sleep(0.1)
        return False

    def test_goal_commands_end_to_end(self):
        self.script([plan(ptask('alpha')), DONE_PLAN], [impl('alpha')])
        r = self.cli(*self.start_args())
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        base = ['--jobs-root', str(self.jobs)]
        out = self.cli('goal', 'status', *base).stdout
        self.assertIn('GOAL_COMPLETE', out)
        self.assertIn('task alpha: DONE', out)
        js = json.loads(self.cli('goal', 'status', *base, '--json').stdout)
        self.assertEqual(js['status'], pl.COMPLETE)
        rep = self.cli('goal', 'report', *base, '--print').stdout
        self.assertIn('Duo goal report', rep)
        self.assertIn('goal-', self.cli('goal', 'list', *base).stdout)
        r = self.cli('goal', 'resume', *base)
        self.assertEqual(r.returncode, 1)                         # complete goals are not resumable
        self.assertEqual(self.cli('list', *base).returncode, 0)  # legacy commands still work

    def test_quota_exit_code_and_resume_command(self):
        self.script([plan(ptask('alpha')), DONE_PLAN], [QUOTA, impl('alpha')])
        r = self.cli(*self.start_args())
        self.assertEqual(r.returncode, 6, r.stdout + r.stderr)
        base = ['--jobs-root', str(self.jobs)]
        self.assertIn('PAUSED_QUOTA: claude', self.cli('goal', 'status', *base).stdout)
        r = self.cli('goal', 'resume', *base)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('GOAL_COMPLETE', self.cli('goal', 'status', *base).stdout)

    def goal_dir(self):
        return next(self.jobs.glob('goal-*'))

    def test_sigterm_and_sigkill_then_resume(self):
        for sig in (signal.SIGTERM, signal.SIGKILL):
            with self.subTest(sig=sig.name):
                shutil.rmtree(self.jobs, ignore_errors=True)
                for old in self.tmp.glob('plan.json.*'):
                    old.unlink()
                marker = self.tmp / f'marker-{sig.name}'
                slow = {**impl('alpha'), 'marker': str(marker), 'sleep': 30}
                self.script([plan(ptask('alpha')), DONE_PLAN], [slow, impl('alpha')])
                p = self.cli(*self.start_args(), wait=False)
                self.assertTrue(self.wait_for(marker.exists), 'implementer never started')
                os.kill(p.pid, sig)
                p.wait(timeout=60)
                p.stdout.close()
                g = pl.Goal(self.goal_dir())
                if sig == signal.SIGTERM:
                    self.assertEqual(g.load_state()['status'], pl.INTERRUPTED)
                else:
                    self.assertEqual(pl.goal_status(g)['status'], 'INTERRUPTED (stale: pipeline process is gone)')
                self.assertFalse(g.is_live())
                os.environ['DUO_MOCK_PLAN'] = str(self.plan)
                r = self.cli('goal', 'resume', '--jobs-root', str(self.jobs))
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(pl.Goal(self.goal_dir()).load_state()['status'], pl.COMPLETE)
                self.assertEqual(len(self.commits(pl.Goal(self.goal_dir()))), 2)

    def test_double_start_refused_while_running(self):
        marker = self.tmp / 'marker-dup'
        slow = {**impl('alpha'), 'marker': str(marker), 'sleep': 20}
        self.script([plan(ptask('alpha')), DONE_PLAN], [slow])
        p = self.cli(*self.start_args(), wait=False)
        try:
            self.assertTrue(self.wait_for(marker.exists))
            r = self.cli('goal', 'resume', '--jobs-root', str(self.jobs))
            self.assertEqual(r.returncode, 1)
            self.assertIn('already running', r.stderr)
            r = self.cli(*self.start_args())
            self.assertEqual(r.returncode, 1)
            self.assertIn('unfinished goal', r.stderr)
        finally:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()
            p.stdout.close()


def mutating_module(name, action):
    """Module + test whose test performs `action` only when run from Duo's integration area (the job's own
    test rounds stay clean, so the patch is approved and reaches integration)."""
    return {f'{name}.py': 'VALUE = 1\n',
            f'test_{name}.py': 'import os\nimport unittest\nimport ' + name + '\n\n\nclass T(unittest.TestCase):\n'
                               '    def test_v(self):\n'
                               "        if os.sep + 'integration' + os.sep in os.getcwd():\n"
                               f'            {action}\n'
                               f'        self.assertEqual({name}.VALUE, 1)\n'}


class IntegrationTreeIdentity(Base):
    """Integration tests must never change what is committed, and must have tested exactly what is committed."""
    make_job = Integration.make_job

    def integrate(self, files, **kw):
        job = self.make_job(files, kw.pop('job_source', self.src), 'imp')
        g = self.goal([DONE_PLAN], [impl('alpha')], imports=[str(job.root)],
                      regression_commands=['python3 -m unittest -q test_imp'], **kw)
        before = g.load_state()['branch_head']
        return g, job, before, self.run_goal(g)

    def assertBlockedUnmoved(self, g, before, status, kind):
        st = g.load_state()
        self.assertEqual(status, pl.BLOCKED_HUMAN)
        self.assertEqual((st['tasks'][0]['status'], st['tasks'][0]['block']['kind']), (pl.BLOCKED, kind))
        self.assertEqual(g.repo.ref(f'refs/heads/{st["branch"]}'), before)
        self.assertEqual(st['branch_head'], before)
        return st['tasks'][0]

    def test_test_that_modifies_tracked_source_blocks_integration(self):
        g, _, before, status = self.integrate(mutating_module('imp', "open('imp.py', 'a').write('# by test\\n')"))
        t = self.assertBlockedUnmoved(g, before, status, 'integration_tests_mutated_source')
        self.assertEqual(t['integration']['workspace_changes']['tracked'], ['imp.py'])
        self.assertTrue(all(x['passed'] for x in t['integration']['tests']))   # the tests themselves passed

    def test_test_that_creates_unexpected_file_blocks_integration(self):
        g, _, before, status = self.integrate(mutating_module('imp', "open('generated.txt', 'w').write('x')"))
        t = self.assertBlockedUnmoved(g, before, status, 'integration_tests_mutated_source')
        self.assertEqual(t['integration']['workspace_changes']['unexpected'], ['generated.txt'])

    def test_test_that_writes_into_the_applied_tree_blocks_integration(self):
        # Unsandboxed goals cannot stop the write itself; the applied tree is re-hashed before committing.
        g, _, before, status = self.integrate(mutating_module(
            'imp', "open(os.path.join('..', 'tree', 'imp.py'), 'a').write('# sneaky\\n')"))
        t = self.assertBlockedUnmoved(g, before, status, 'integration_tests_mutated_source')
        self.assertIn('applied tree changed', t['block']['reason'])

    def test_cache_output_is_tolerated_and_committed_tree_is_the_reviewed_tree(self):
        g, job, _, status = self.integrate(mutating_module(
            'imp', "os.makedirs('__pycache__', exist_ok=True); open('__pycache__/x.pyc', 'wb').write(b'')"))
        self.assertEqual(status, pl.COMPLETE)
        t = g.load_state()['tasks'][0]
        self.assertEqual(g.repo.text('rev-parse', f'{t["commit"]}^{{tree}}'), t['import']['final_tree'])
        self.assertEqual(t['integration']['workspace_changes']['ignored_or_generated'], ['__pycache__/x.pyc'])
        out = g.repo.export(t['commit'], self.tmp / 'out')
        self.assertFalse((out / '__pycache__').exists())
        self.assertEqual([(x['tests_run'], x['tests_skipped']) for x in t['integration']['tests']], [(1, 0)])

    def test_tracked_ignored_file_survives_clean_apply_mode(self):
        other = self.tmp / 'other'
        shutil.copytree(self.src, other, ignore=shutil.ignore_patterns('.git'))
        (other / 'extra.txt').write_text('different baseline\n')
        files = {**module_files('imp'), '.gitignore': 'README.md\n'}
        g, _, before, status = self.integrate(files, job_source=other, allow_clean_apply=True)
        self.assertEqual(status, pl.COMPLETE)
        t = g.load_state()['tasks'][0]
        self.assertIn('README.md', g.repo.text('ls-tree', '-r', '--name-only', t['commit']).split())

    def test_patch_adding_ignored_file_cannot_be_silently_dropped(self):
        other = self.tmp / 'other'
        shutil.copytree(self.src, other, ignore=shutil.ignore_patterns('.git'))
        (other / 'extra.txt').write_text('different baseline\n')
        (self.src / '.gitignore').write_text('imp.py\n')        # only the integration head ignores imp.py
        g, _, before, status = self.integrate(module_files('imp'), job_source=other, allow_clean_apply=True)
        self.assertBlockedUnmoved(g, before, status, 'tree_identity')

    def identity_source(self):
        src = self.tmp / 'idsrc'
        src.mkdir()
        (src / '.gitignore').write_text('*.log\nbuild/\n')
        (src / 'keep.txt').write_text('tracked\n')
        (src / 'gone.txt').write_text('will be deleted\n')
        (src / 'tool.sh').write_text('#!/bin/sh\n')
        (src / 'tool.sh').chmod(0o755)
        os.symlink('keep.txt', src / 'link')
        (src / 'tracked.log').write_text('tracked but ignored\n')
        (src / 'build').mkdir()
        (src / 'build' / 'out.bin').write_text('tracked but ignored dir\n')
        git(src, 'init', '-q')
        git(src, 'add', '-A', '-f')
        git(src, 'commit', '-q', '-m', 'init')
        (src / 'gone.txt').unlink()                       # deleted tracked
        (src / 'new.txt').write_text('untracked\n')
        (src / 'other.log').write_text('untracked ignored\n')
        return src

    def listing(self, d):
        out = {}
        for p in sorted(Path(d).rglob('*')):
            if p.is_symlink():
                out[str(p.relative_to(d))] = ('link', os.readlink(p))
            elif p.is_file():
                out[str(p.relative_to(d))] = ('file', os.access(p, os.X_OK))
        return out

    def test_authoritative_export_gives_child_job_the_identical_tree(self):
        src = self.identity_source()
        self.script([DONE_PLAN], [impl('alpha')])
        cmd = {'kind': 'command', 'argv': [sys.executable, str(MOCK)]}
        g = pl.create_goal(self.jobs, 'Build modules alpha, beta and gamma for the demo goal.', src,
                           baseline_ref='HEAD', sandbox=False, implementer=cmd, reviewer=cmd, planner=cmd)
        head_tree = git(src, 'rev-parse', 'HEAD^{tree}').strip()
        self.assertEqual(g.spec['baseline_tree'], head_tree)
        exported = g.repo.export(g.load_state()['branch_head'], self.tmp / 'exp')
        self.assertEqual(sorted(self.listing(exported)), ['.gitignore', 'build/out.bin', 'gone.txt', 'keep.txt',
                                                          'link', 'tool.sh', 'tracked.log'])
        job = sv.create_job(self.tmp / 'child', 'Child job from an integration export.', exported,
                            test_commands=[['true']], guards=[], sandbox=False, exact_source=True)
        self.assertEqual(job.load_state()['baseline_tree'], head_tree)
        names = {k for k in self.listing(job.impl) if not k.startswith('.git/')}
        self.assertEqual(names, set(self.listing(exported)))
        self.assertEqual(self.listing(job.impl)['tool.sh'], ('file', True))
        self.assertEqual(self.listing(job.impl)['link'], ('link', 'keep.txt'))
        (self.tmp / 'empty.patch').write_bytes(b'')
        # the same tree through the tarball used for every later workspace
        self.assertEqual(sv.tree_of(job, sv.build_workspace(job, job.load_state(), 'test', self.tmp / 'ws',
                                                            self.tmp / 'empty.patch', sv.sha256_bytes(b''),
                                                            head_tree)[0]), head_tree)

    def test_ordinary_snapshot_excludes_ignored_untracked_but_keeps_tracked_ignored(self):
        src = self.identity_source()
        self.script([DONE_PLAN], [impl('alpha')])
        cmd = {'kind': 'command', 'argv': [sys.executable, str(MOCK)]}
        g = pl.create_goal(self.jobs, 'Build modules alpha, beta and gamma for the demo goal.', src,
                           sandbox=False, implementer=cmd, reviewer=cmd, planner=cmd)
        files = g.repo.text('ls-tree', '-r', '--name-only', g.load_state()['branch_head']).split()
        self.assertEqual(sorted(files), ['.gitignore', 'build/out.bin', 'keep.txt', 'link', 'new.txt',
                                         'tool.sh', 'tracked.log'])
        self.assertNotIn('other.log', files)               # untracked + ignored: excluded
        self.assertNotIn('gone.txt', files)                # deleted tracked: absent
        modes = g.repo.text('ls-tree', g.load_state()['branch_head'], 'tool.sh', 'link')
        self.assertIn('100755', modes)
        self.assertIn('120000', modes)

    def test_authoritative_snapshot_preserves_historical_bytecode(self):
        src = self.identity_source()
        cache = src / '__pycache__'
        cache.mkdir()
        payload = b'historical bytecode identity\x00\xff'
        (cache / 'tracked.pyc').write_bytes(payload)
        git(src, 'add', '-f', '__pycache__/tracked.pyc')
        git(src, 'commit', '-q', '-m', 'historical cache')
        # Export the exact commit: working-copy deletions/untracked files are irrelevant.
        export = self.tmp / 'bytecode-export'
        export.mkdir()
        archive = subprocess.run(['git', '-C', str(src), 'archive', 'HEAD'],
                                 capture_output=True, check=True).stdout
        import io
        import tarfile
        with tarfile.open(fileobj=io.BytesIO(archive)) as tf:
            tf.extractall(export, filter='data')
        dest = self.tmp / 'bytecode-child'
        tree = sv.make_baseline(export, dest, exact=True)
        self.assertEqual(tree, git(src, 'rev-parse', 'HEAD^{tree}').strip())
        self.assertEqual((dest / '__pycache__/tracked.pyc').read_bytes(), payload)

    def test_baseline_that_differs_from_the_snapshot_fails_closed(self):
        src = self.tmp / 'm'
        src.mkdir()
        (src / 'a.txt').write_text('a\n')
        real = sv.init_repo

        def sneaky(d):
            (Path(d) / 'extra.txt').write_text('not in the snapshot\n')
            return real(d)
        with mock.patch.object(sv, 'init_repo', sneaky):
            with self.assertRaises(sv.JobError):
                sv.make_baseline(src, self.tmp / 'ws2', exact=True)

    def forge_after_crash(self, point, tree_of):
        """Crash at `point`, then move the branch to a commit carrying the task's trailers."""
        job = self.make_job(module_files('imp'), self.src, 'adopt')
        g = self.goal([DONE_PLAN], [impl('alpha')], imports=[str(job.root)],
                      regression_commands=['python3 -m unittest -q test_imp'])
        self.assertTrue(CrashRecovery.run_with_crash(self, g, point))
        st = g.load_state()
        t = st['tasks'][0]
        msg = 'forged\n\n' + '\n'.join(f'{k}: {v}' for k, v in {
            'Duo-Goal': g.root.name, 'Duo-Task': t['id'], 'Duo-Patch-SHA256': t['job']['patch_sha256']}.items())
        forged = g.repo.commit_tree(tree_of(g, st, t), [st['branch_head']], msg + '\n')
        g.repo.g('update-ref', f'refs/heads/{st["branch"]}', forged)
        self.assertEqual(self.run_goal(g), pl.BLOCKED_SECURITY)
        self.assertIsNone(g.load_state()['tasks'][0]['commit'])
        return g.load_state()['stop_reason']

    def test_crash_recovery_never_adopts_a_commit_with_a_different_tree(self):
        why = self.forge_after_crash('integrate_tested',
                                     lambda g, st, t: g.repo.text('rev-parse', f'{st["branch_head"]}^{{tree}}'))
        self.assertIn('trailers but its tree', why)

    def test_crash_recovery_never_adopts_a_commit_whose_tests_never_ran(self):
        # Right tree, right parent, right trailers -- but created before Duo recorded passing, audited tests.
        why = self.forge_after_crash('integrate_applied', lambda g, st, t: t['integration']['tree'])
        self.assertIn('never recorded a passing', why)

    def test_every_regression_command_is_audited_not_just_the_last(self):
        # cmd 1 changes imp.py, cmd 2 passes against the changed file, cmd 3 restores it byte-for-byte.
        files = {**module_files('imp'),
                 'test_a.py': mutating_module('a', "s = open('imp.py').read(); open('imp.py', 'w')"
                                                   ".write(s.replace('= 1', '= 1  # changed'))")['test_a.py'],
                 'test_c.py': mutating_module('c', "s = open('imp.py').read(); open('imp.py', 'w')"
                                                   ".write(s.replace('  # changed', ''))")['test_c.py'],
                 'a.py': 'VALUE = 1\n', 'c.py': 'VALUE = 1\n'}
        job = self.make_job(files, self.src, 'seq')
        g = self.goal([DONE_PLAN], [impl('alpha')], imports=[str(job.root)],
                      regression_commands=['python3 -m unittest -q test_a', 'python3 -m unittest -q test_imp',
                                           'python3 -m unittest -q test_c'])
        before = g.load_state()['branch_head']
        t = self.assertBlockedUnmoved(g, before, self.run_goal(g), 'integration_tests_mutated_source')
        self.assertEqual(len(t['integration']['tests']), 1)          # stopped right after the first command
        self.assertIn('imp.py', t['integration']['tests'][0]['audit_violation'])

    Died = CrashRecovery.Died


class RoundBudget(Base):
    """Up to 8 correction rounds (9 rounds in total) per task, consistently in planning, validation and execution."""

    def test_validation_accepts_eight_corrections_and_rejects_more(self):
        good = {'summary': 's', 'goal_complete': False, 'tasks': [ptask('alpha', rounds=pl.MAX_TASK_ROUNDS)]}
        self.assertEqual(pl.MAX_TASK_ROUNDS, 9)
        self.assertEqual(pl.validate_plan(good, [], 10)[1], [])
        bad = {'summary': 's', 'goal_complete': False, 'tasks': [ptask('alpha', rounds=pl.MAX_TASK_ROUNDS + 1)]}
        self.assertIsNone(pl.validate_plan(bad, [], 10)[0])
        # a goal-level cap below the maximum is enforced too
        self.assertIsNone(pl.validate_plan(good, [], 10, limits={'max_rounds': 3, 'max_minutes': 120})[0])
        with self.assertRaises(pl.GoalError):
            pl.check_task_limits({'max_rounds': 10, 'max_minutes': 120})

    def test_goal_creation_rejects_out_of_range_budgets(self):
        for kw in ({'task_max_rounds': 10}, {'task_max_minutes': 241}, {'max_tasks': 0}, {'max_plans': 0},
                   {'max_tasks': True}):
            with self.subTest(kw), self.assertRaises(pl.GoalError):
                self.goal([DONE_PLAN], [impl('alpha')], **kw)

    def test_planner_is_told_the_same_limits(self):
        g = self.goal([plan(ptask('alpha')), DONE_PLAN], [impl('alpha')], task_max_minutes=90)
        self.run_goal(g)
        prompt = self.plan.with_name('plan.json.planner.1.prompt').read_text()
        self.assertIn('max_rounds 1-9', prompt)
        self.assertIn('up to 8 correction rounds', prompt)
        self.assertIn('max_minutes 1-90', prompt)

    def test_task_runs_eight_correction_rounds_then_integrates(self):
        n = pl.MAX_TASK_ROUNDS
        steps = [{'write': {**module_files('alpha'), 'notes.txt': f'round {i}\n'},
                  'last': '```json\n{"summary": "done", "responses": []}\n```'} for i in range(1, n + 1)]
        reviews = [{'review': changes(finding(f'F{i}'))} for i in range(1, n)] + [{'review': APPROVE}]
        g = self.goal([plan(ptask('alpha', rounds=n)), DONE_PLAN], steps, reviews)
        self.assertEqual(self.run_goal(g), pl.COMPLETE)
        t = self.task(g, 'alpha')
        job = sv.Job(t['job']['path'])
        self.assertEqual(job.load_state()['budget']['max_rounds'], n)
        self.assertEqual([r['outcome'] for r in t['job']['rounds']], ['changes_needed'] * (n - 1) + ['approved'])
        self.assertEqual(self.count('implementer'), n)

    def test_execution_refuses_a_task_budget_above_the_goal_limit(self):
        g = self.goal([plan(ptask('alpha', rounds=3))], [impl('alpha')], task_max_rounds=3)
        self.assertTrue(CrashRecovery.run_with_crash(self, g, 'plan_accepted'))
        st = g.load_state()
        st['task_limits']['max_rounds'] = 2                    # e.g. an inconsistent checkpoint
        g.save_state(st)
        self.assertEqual(self.run_goal(g), pl.BLOCKED_SECURITY)
        self.assertIn('exceeds the goal limits', g.load_state()['stop_reason'])
        self.assertEqual(self.count('implementer'), 0)

    Died = CrashRecovery.Died


class GoalBudgets(Base):
    """Configurable planning/task budgets for complete-project goals; extending them keeps all progress."""

    def resume_cli(self, g, *extra):
        with mock.patch('builtins.print'):
            return cli.main(['goal', 'resume', g.root.name, '--jobs-root', str(self.jobs), *extra])

    def test_task_budget_exhaustion_pauses_and_resume_add_tasks_continues(self):
        g = self.goal([plan(ptask('alpha')), plan(ptask('beta', ['alpha'])), plan(ptask('beta', ['alpha'])),
                       DONE_PLAN], [impl('alpha'), impl('beta')], max_tasks=1)
        self.assertEqual(self.run_goal(g), pl.BLOCKED_HUMAN)
        st = g.load_state()
        self.assertIn('task budget exhausted', st['stop_reason'])
        self.assertEqual([(t['id'], t['status']) for t in st['tasks']], [('alpha', pl.DONE)])
        self.assertEqual(st['plans'][-1]['status'], 'over_task_budget')
        self.assertEqual(self.count('planner'), 2)                     # no retries burned on an over-budget plan
        alpha_commit = st['tasks'][0]['commit']
        self.assertEqual(self.resume_cli(g, '--add-tasks', '1'), 0)
        st = g.load_state()
        self.assertEqual(st['status'], pl.COMPLETE)
        self.assertEqual(st['max_tasks'], 2)
        self.assertEqual([t['status'] for t in st['tasks']], [pl.DONE, pl.DONE])
        self.assertEqual(st['tasks'][0]['commit'], alpha_commit)       # checkpointed work kept, not redone
        self.assertEqual(self.count('implementer'), 2)
        self.assertEqual(len(self.commits(g)), 3)

    def test_exhausted_task_budget_still_lets_the_planner_finish_the_goal(self):
        g = self.goal([plan(ptask('alpha')), DONE_PLAN], [impl('alpha')], max_tasks=1)
        self.assertEqual(self.run_goal(g), pl.COMPLETE)
        self.assertIn('propose none', self.plan.with_name('plan.json.planner.2.prompt').read_text())

    def test_plan_budget_exhaustion_and_resume_add_plans(self):
        g = self.goal([plan(ptask('alpha')), DONE_PLAN], [impl('alpha')], max_plans=1)
        self.assertEqual(self.run_goal(g), pl.BLOCKED_HUMAN)
        self.assertIn('plan budget exhausted', g.load_state()['stop_reason'])
        self.assertEqual(self.resume_cli(g, '--add-plans', '1'), 0)
        st = g.load_state()
        self.assertEqual((st['status'], st['max_plans'], self.count('implementer')), (pl.COMPLETE, 2, 1))

    def test_negative_or_excessive_extension_is_refused_without_touching_state(self):
        g = self.goal([plan(ptask('alpha')), DONE_PLAN], [impl('alpha')], max_plans=1)
        self.run_goal(g)
        before = g.state_path.read_bytes()
        with mock.patch('sys.stderr'):
            self.assertEqual(self.resume_cli(g, '--add-tasks', '-1'), 1)
            self.assertEqual(self.resume_cli(g, '--add-tasks', str(pl.MAX_GOAL_TASKS)), 1)
        self.assertEqual(g.state_path.read_bytes(), before)


class SandboxVerificationCommand(unittest.TestCase):
    """`loopn-duo verify-sandbox-tests`: host-side, strict; a skipped bubblewrap test is never a pass."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='duo-verify-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('LOOPN_DUO_SANDBOX', None)

    def fake_source(self, body):
        (self.tmp / 'tests').mkdir()
        (self.tmp / 'tests/test_duo_sandbox.py').write_text(
            'import os\nimport unittest\n\n\nclass T(unittest.TestCase):\n' + body)
        return self.tmp

    def verify(self, src):
        ev = self.tmp / 'evidence.json'
        with mock.patch('builtins.print'), mock.patch.object(cli.sb, 'available', return_value=(True, 'ok')):
            code = cli.main(['verify-sandbox-tests', '--source', str(src), '--evidence', str(ev)])
        return code, json.loads(ev.read_text())

    def test_all_tests_run_and_pass(self):
        code, rec = self.verify(self.fake_source(
            '    def test_a(self):\n        self.assertEqual(os.environ["LOOPN_DUO_REQUIRE_SANDBOX"], "1")\n'))
        self.assertEqual((code, rec['passed'], rec['tests_run'], rec['tests_skipped']), (0, True, 1, 0))
        self.assertFalse(rec['independent_validation'])

    def test_skips_fail_verification(self):
        code, rec = self.verify(self.fake_source('    def test_a(self):\n        self.skipTest("nested")\n'
                                                 '    def test_b(self):\n        pass\n'))
        self.assertEqual((code, rec['passed'], rec['tests_skipped']), (4, False, 1))
        self.assertIn('skipped', rec['problem'])

    def test_failures_fail_verification(self):
        code, rec = self.verify(self.fake_source('    def test_a(self):\n        self.fail("boom")\n'))
        self.assertEqual((code, rec['passed']), (4, False))

    def test_refused_when_nested_or_sandbox_unavailable(self):
        src = self.fake_source('    def test_a(self):\n        pass\n')
        os.environ['LOOPN_DUO_SANDBOX'] = 'tests'
        code, rec = self.verify(src)
        self.assertEqual((code, rec['passed']), (4, False))
        self.assertIn('nested', rec['problem'])
        self.assertNotIn('tests_run', rec)
        os.environ.pop('LOOPN_DUO_SANDBOX')
        with mock.patch('builtins.print'), mock.patch.object(cli.sb, 'available', return_value=(False, 'no bwrap')):
            self.assertEqual(cli.main(['verify-sandbox-tests', '--source', str(src)]), 4)

    def test_unittest_counts(self):
        self.assertEqual(pl.unittest_counts('Ran 24 tests in 5.4s\n\nOK (skipped=20)\n'),
                         {'tests_run': 24, 'tests_skipped': 20})
        self.assertEqual(pl.unittest_counts('Ran 3 tests in 1s\n\nFAILED (failures=1, skipped=2)\n'),
                         {'tests_run': 3, 'tests_skipped': 2})
        self.assertEqual(pl.unittest_counts('Ran 1 test in 0s\n\nOK\n'), {'tests_run': 1, 'tests_skipped': 0})
        self.assertEqual(pl.unittest_counts('no unittest here'), {'tests_run': None, 'tests_skipped': None})


class Adoption(unittest.TestCase):
    """tools/duo/adopt.py install step: never overwrites, never follows symlinks, trusts only the operator's digest."""

    def setUp(self):
        from tools.duo import adopt
        self.adopt = adopt
        self.tmp = Path(tempfile.mkdtemp(prefix='duo-adopt-test-'))
        self.addCleanup(self.cleanup)
        for name, val in (('INSTALL_ROOT', self.tmp / 'installed'), ('LINK', self.tmp / 'bin/loopn-duo')):
            patcher = mock.patch.object(adopt, name, val)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.cand = adopt.duo_files(adopt.HERE)
        self.log = []

    def cleanup(self):
        for p in self.tmp.rglob('*'):
            if p.is_dir() and not p.is_symlink():
                p.chmod(0o700)
        shutil.rmtree(self.tmp, True)

    def install(self):
        return self.adopt.install(self.cand, 'c' * 64, {'suite': 'ok'}, self.log.append)

    def test_install_link_receipt_and_idempotent_repeat(self):
        dest, r1 = self.install()
        self.assertEqual(self.adopt.duo_files(dest), self.cand)
        self.assertEqual(os.readlink(self.adopt.LINK), str(dest / 'bin/loopn-duo'))
        self.assertFalse(os.access(dest / 'tools/duo/pipeline.py', os.W_OK))
        first = r1.read_bytes()
        dest2, r2 = self.install()
        self.assertEqual(dest2, dest)
        self.assertNotEqual(r1, r2)
        self.assertEqual(r1.read_bytes(), first)                       # earlier evidence untouched
        self.assertEqual(json.loads(r2.read_text())['completion_patch_sha256'], 'c' * 64)

    def test_existing_link_elsewhere_is_never_replaced(self):
        self.adopt.LINK.parent.mkdir(parents=True)
        self.adopt.LINK.symlink_to('/usr/bin/true')
        with self.assertRaises(self.adopt.AdoptError):
            self.install()
        self.assertEqual(os.readlink(self.adopt.LINK), '/usr/bin/true')

    def test_symlinked_install_root_or_receipt_is_refused(self):
        victim = self.tmp / 'victim'
        victim.mkdir()
        self.adopt.INSTALL_ROOT.symlink_to(victim)
        with self.assertRaises(self.adopt.AdoptError):
            self.install()
        self.assertEqual(list(victim.iterdir()), [])
        target = self.tmp / 'precious.txt'
        target.write_text('keep\n')
        (self.tmp / 'r.json').symlink_to(target)
        with self.assertRaises(OSError):
            self.adopt.write_exclusive(self.tmp / 'r.json', 'x')
        self.assertEqual(target.read_text(), 'keep\n')

    def test_adopt_imports_only_the_standard_library(self):
        import ast
        tree = ast.parse(Path(self.adopt.__file__).read_text())
        mods = {a.name.split('.')[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        mods |= {(n.module or '.').split('.')[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        self.assertFalse({m for m in mods if m not in sys.stdlib_module_names}, 'candidate code imported pre-provenance')

    def test_fingerprint_detects_content_mode_and_symlink_changes(self):
        d = self.tmp / 'fp'
        d.mkdir()
        (d / 'f').write_text('a')
        (d / 'f').chmod(0o644)  # explicit transition under restrictive umask
        (d / 'l').symlink_to('f')
        base = self.adopt.fingerprint(d)
        for change in (lambda: (d / 'f').write_text('b'), lambda: (d / 'f').chmod(0o600),
                       lambda: ((d / 'l').unlink(), (d / 'l').symlink_to('g'))):
            change()
            self.assertNotEqual(self.adopt.fingerprint(d), base)
            base = self.adopt.fingerprint(d)

    def test_operator_digest_is_required_and_checked(self):
        with mock.patch('sys.stderr'), self.assertRaises(SystemExit):
            self.adopt.main([])
        job, comp = self.tmp / 'job.patch', self.tmp / 'completion.patch'
        job.write_text('job\n')
        comp.write_text('completion\n')
        with mock.patch.multiple(self.adopt, JOB_PATCH=job, JOB_PATCH_SHA256=self.adopt.sha(job), COMPLETION_PATCH=comp):
            with self.assertRaisesRegex(self.adopt.AdoptError, 'operator-supplied'):
                self.adopt.verify_provenance(self.tmp, '0' * 64, self.log.append)
            with self.assertRaisesRegex(self.adopt.AdoptError, 'pinned'):
                with mock.patch.object(self.adopt, 'JOB_PATCH_SHA256', '0' * 64):
                    self.adopt.verify_provenance(self.tmp, self.adopt.sha(comp), self.log.append)


class ExistingCommands(unittest.TestCase):
    def test_legacy_subcommands_preserved(self):
        r = subprocess.run([sys.executable, str(REPO / 'bin/loopn-duo'), '--help'], capture_output=True, text=True)
        for name in ('submit', 'status', 'resume', 'report', 'list', 'goal', 'accept-guard-drift',
                     'verify-sandbox-tests'):
            self.assertIn(name, r.stdout)


if __name__ == '__main__':
    unittest.main()
