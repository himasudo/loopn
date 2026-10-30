"""Orchestration tests for tools/duo using scripted mock agents (no model, no network, no root)."""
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

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from tools.duo import agents as ag  # noqa: E402
from tools.duo import cli  # noqa: E402
from tools.duo import supervisor as sv  # noqa: E402

MOCK = REPO / 'tests/fixtures/duo_mock_agent.py'
GOOD = 'def add(a, b):\n    return a + b\n'
BAD = 'def add(a, b):\n    return a - b\n'
TEST = ('import unittest\nimport calc\n\n\nclass T(unittest.TestCase):\n'
        '    def test_add(self):\n        self.assertEqual(calc.add(2, 3), 5)\n')
APPROVE = {'verdict': 'approve', 'summary': 'looks right', 'findings': []}


def finding(fid='F1', sev='major', title='needs work'):
    return {'id': fid, 'severity': sev, 'file': 'calc.py', 'line': 2, 'title': title,
            'detail': 'detail', 'suggested_fix': 'fix'}


def changes(*fs):
    return {'verdict': 'changes_requested', 'summary': 'issues', 'findings': list(fs)}


def impl(content=GOOD, **extra):
    return {'write': {'calc.py': content}, 'last': '```json\n{"summary": "did it", "responses": []}\n```', **extra}


def git(cwd, *a):
    return subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', *a], cwd=cwd,
                          check=True, capture_output=True, text=True).stdout


class Base(unittest.TestCase):
    def setUp(self):
        # Keep unit tests off the live home-directory guards (they are exercised in Cli/Hardening tests).
        self.addCleanup(setattr, sv, 'MANDATORY_GUARDS', sv.MANDATORY_GUARDS)
        sv.MANDATORY_GUARDS = ()
        self.tmp = Path(tempfile.mkdtemp(prefix='duo-test-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.src = self.tmp / 'src'
        self.src.mkdir()
        (self.src / 'calc.py').write_text(BAD)
        (self.src / 'test_calc.py').write_text(TEST)
        (self.src / '.gitignore').write_text('*.cache\n__pycache__/\n')
        (self.src / 'AGENTS.md').write_text('rules\n')
        git(self.src, 'init', '-q')
        git(self.src, 'add', '-A')
        git(self.src, 'commit', '-q', '-m', 'init')
        # Pre-existing staged, unstaged and untracked content that must be preserved.
        (self.src / 'staged.txt').write_text('staged\n')
        git(self.src, 'add', 'staged.txt')
        (self.src / 'test_calc.py').write_text(TEST + '\n# unstaged edit\n')
        (self.src / 'untracked.txt').write_text('untracked\n')
        self.src_state = self.source_state()
        self.jobs = self.tmp / 'jobs'
        self.plan = self.tmp / 'plan.json'

    def source_state(self):
        return (git(self.src, 'status', '--porcelain=v1', '-uall'), git(self.src, 'diff', 'HEAD'),
                git(self.src, 'rev-parse', 'HEAD'), sv.fingerprint(self.src))

    def make(self, implementer, reviewer, **kw):
        self.plan.write_text(json.dumps({'implementer': implementer, 'reviewer': reviewer}))
        cmd = {'kind': 'command', 'argv': [sys.executable, str(MOCK)]}
        os.environ['DUO_MOCK_PLAN'] = str(self.plan)
        self.addCleanup(os.environ.pop, 'DUO_MOCK_PLAN', None)
        # sandbox=False: these suites exercise the DETECTION layers (guards, audits, ownership) that sit
        # behind the OS sandbox; several attacks they simulate are blocked outright when it is on.
        # The sandboxed configuration is covered by tests/test_duo_sandbox.py.
        opts = dict(test_commands=[[sys.executable, '-m', 'unittest', '-q', 'test_calc']],
                    retry_backoff_s=0, guards=[], implementer=cmd, reviewer=cmd, sandbox=False)
        opts.update(kw)
        return sv.create_job(self.jobs, 'Fix calc.add so that it adds.', self.src, **opts)

    def prompt(self, role, n):
        return self.plan.with_name(f'plan.json.{role}.{n}.prompt').read_text()

    def count(self, role):
        p = self.plan.with_name(f'plan.json.{role}.count')
        return int(p.read_text()) if p.exists() else 0

    def run_job(self, job):
        return sv.run_job(job, log=lambda m: None)

    def assertSourceUntouched(self):
        self.assertEqual(self.src_state, self.source_state())


class HappyPathAndLoops(Base):
    def test_single_round_approved(self):
        job = self.make([impl()], [{'review': APPROVE}])
        self.assertEqual(self.run_job(job), sv.READY)
        st = job.load_state()
        self.assertEqual(len(st['rounds']), 1)
        self.assertTrue(st['rounds'][0]['tests']['passed'])
        self.assertFalse(st['independent_validation'])
        report = json.loads(job.report_json.read_text())
        self.assertFalse(report['independent_validation'])
        self.assertEqual(report['final_patch']['files'], ['calc.py'])
        self.assertIn('self-reported', job.report_md.read_text())
        self.assertIn('calc.py', job.final_patch.read_text())
        self.assertSourceUntouched()
        # Preexisting staged/unstaged/untracked content was carried into the baseline snapshot.
        base = job.impl / 'staged.txt'
        self.assertTrue(base.exists() and (job.impl / 'untracked.txt').exists())
        self.assertIn('unstaged edit', (job.impl / 'test_calc.py').read_text())

    def test_findings_flow_back_to_claude_and_second_round_approves(self):
        job = self.make([impl(), impl(GOOD + '\n# addressed F1\n')],
                        [{'review': changes(finding('F1', 'major', 'edge case'))}, {'review': APPROVE}])
        self.assertEqual(self.run_job(job), sv.READY)
        st = job.load_state()
        self.assertEqual([r['outcome'] for r in st['rounds']], ['changes_needed', 'approved'])
        p2 = self.prompt('implementer', 2)
        self.assertIn('F1', p2)
        self.assertIn('edge case', p2)
        self.assertIn('DATA', p2)  # findings are framed as untrusted data
        self.assertNotIn('"summary": "did it"', self.prompt('reviewer', 1))  # no self-report leak
        self.assertIn('CLAIMS', self.prompt('reviewer', 2))

    def test_test_failure_is_fed_back_even_if_reviewer_approves(self):
        job = self.make([impl(BAD + '# touched\n'), impl(GOOD)], [{'review': APPROVE}, {'review': APPROVE}])
        self.assertEqual(self.run_job(job), sv.READY)
        st = job.load_state()
        self.assertFalse(st['rounds'][0]['tests']['passed'])
        self.assertEqual(st['rounds'][0]['outcome'], 'changes_needed')
        self.assertIn('Supervisor test failures', self.prompt('implementer', 2))
        self.assertIn('FAIL', self.prompt('reviewer', 1))

    def test_approve_verdict_with_major_finding_is_not_approval(self):
        bad = {'verdict': 'approve', 'summary': 's', 'findings': [finding()]}
        job = self.make([impl()] , [{'review': bad}], max_rounds=1)
        self.assertEqual(self.run_job(job), sv.BUDGET)

    def test_minor_findings_do_not_block_approval(self):
        rv = {'verdict': 'approve', 'summary': 's', 'findings': [finding('N1', 'nit')]}
        job = self.make([impl()], [{'review': rv}])
        self.assertEqual(self.run_job(job), sv.READY)
        self.assertEqual(json.loads(job.report_json.read_text())['unresolved_findings'][0]['id'], 'N1')

    def test_verification_workspace_is_independent_of_implementer_workspace(self):
        # Passes only in the implementer's workspace because of a git-ignored file.
        code = 'import pathlib\n\ndef add(a, b):\n    return int(pathlib.Path("magic.cache").read_text()) if False else a + b\n'
        sneaky = ('import pathlib\n\ndef add(a, b):\n    return a + b if pathlib.Path("magic.cache").exists() else 0\n')
        job = self.make([{'write': {'calc.py': sneaky, 'magic.cache': 'x'}}], [{'review': APPROVE}], max_rounds=1)
        self.assertEqual(self.run_job(job), sv.BUDGET)
        self.assertFalse(job.load_state()['rounds'][0]['tests']['passed'])
        self.assertTrue((job.impl / 'magic.cache').exists())
        self.assertFalse((job.verify_dir(1) / 'magic.cache').exists())

    def test_reviewer_runs_in_verification_workspace_not_implementer(self):
        job = self.make([impl()], [{'review': APPROVE}])
        self.run_job(job)
        env_cwd = job.load_state()['rounds'][0]['tests']['workspace']
        self.assertNotEqual(env_cwd, str(job.impl))
        self.assertEqual(env_cwd, str(job.verify_dir(1)))


class Budgets(Base):
    def test_round_budget_exhaustion_reports_unresolved(self):
        steps = [impl(GOOD + f'# v{i}\n') for i in range(5)]
        job = self.make(steps, [{'review': changes(finding('F1'))}])
        self.assertEqual(self.run_job(job), sv.BUDGET)
        st = job.load_state()
        self.assertEqual(len(st['rounds']), 3)
        self.assertEqual(self.count('implementer'), 3)
        self.assertIn('round budget', st['stop_reason'])
        rep = json.loads(job.report_json.read_text())
        self.assertEqual(rep['unresolved_findings'][0]['id'], 'F1')
        self.assertTrue(rep['blockers'])
        self.assertSourceUntouched()

    def test_time_budget_exhaustion(self):
        job = self.make([impl()], [{'review': APPROVE}], max_minutes=1)
        st = job.load_state()
        st['active_seconds'] = 59.5
        job.save_state(st)
        self.assertEqual(self.run_job(job), sv.BUDGET)
        self.assertIn('time budget', job.load_state()['stop_reason'])
        self.assertEqual(self.count('implementer'), 0)

    def test_extend_budget_and_resume(self):
        steps = [impl(GOOD + f'# v{i}\n') for i in range(5)]
        job = self.make(steps, [{'review': changes(finding())}] * 2 + [{'review': APPROVE}], max_rounds=2)
        self.assertEqual(self.run_job(job), sv.BUDGET)
        self.assertEqual(sv.resume_job(job, add_rounds=1, log=lambda m: None), sv.READY)
        self.assertEqual(len(job.load_state()['rounds']), 3)

    def test_no_progress_when_patch_repeats_and_review_still_fails(self):
        job = self.make([impl()], [{'review': changes(finding())}])
        self.assertEqual(self.run_job(job), sv.NO_PROGRESS)
        self.assertEqual(len(job.load_state()['rounds']), 2)
        with self.assertRaises(sv.JobError):
            sv.resume_job(job, log=lambda m: None)

    def test_resource_floor_blocks(self):
        job = self.make([impl()], [{'review': APPROVE}])
        spec = job.spec
        spec['min_free_mb'] = 10 ** 9
        job.spec_path.write_text(json.dumps(spec))
        self.assertEqual(self.run_job(job), sv.B_RESOURCE)
        with self.assertRaises(sv.JobError):
            sv.create_job(self.jobs, 'a long enough task', self.src, test_commands=[['true']], min_free_mb=10 ** 9)


class FailuresRetriesResume(Base):
    def test_transient_failure_retried(self):
        job = self.make([{'exit': 1, 'stderr': 'boom'}, impl()], [{'review': APPROVE}])
        self.assertEqual(self.run_job(job), sv.READY)
        attempts = job.load_state()['rounds'][0]['implement']['attempts']
        self.assertEqual([a['exit'] for a in attempts], [1, 0])

    def test_retry_resets_workspace(self):
        job = self.make([{'write': {'junk.txt': 'x'}, 'exit': 1}, impl()], [{'review': APPROVE}])
        self.assertEqual(self.run_job(job), sv.READY)
        self.assertNotIn('junk.txt', job.load_state()['rounds'][0]['implement']['files'])

    def test_failure_after_retries_then_resume_succeeds(self):
        job = self.make([{'exit': 2}, {'exit': 2}, impl()], [{'review': APPROVE}])
        self.assertEqual(self.run_job(job), sv.FAILED)
        self.assertEqual(self.count('implementer'), 2)
        self.assertEqual(sv.resume_job(job, log=lambda m: None), sv.READY)
        self.assertEqual(self.count('implementer'), 3)

    def test_no_changes_in_round_one_fails(self):
        job = self.make([{'last': 'nothing'}], [{'review': APPROVE}], retries=0)
        self.assertEqual(self.run_job(job), sv.FAILED)
        self.assertIn('no changes', job.load_state()['stop_reason'])

    def test_invalid_review_is_never_an_approval(self):
        job = self.make([impl()], [{'raw': 'LGTM!'}, {'raw': '{"verdict": "approve"}'}])
        self.assertEqual(self.run_job(job), sv.FAILED)
        self.assertEqual(self.count('reviewer'), 2)
        self.assertEqual(sv.resume_job(job, log=lambda m: None), sv.FAILED)  # still invalid, still not approved
        self.assertEqual(self.count('implementer'), 1, 'implementation must not be redone on review resume')

    def test_auth_blocker_stops_without_retry_and_resumes(self):
        job = self.make([{'exit': 1, 'stderr': 'Not logged in · Please run /login'}, impl()], [{'review': APPROVE}])
        self.assertEqual(self.run_job(job), sv.B_AUTH)
        self.assertEqual(self.count('implementer'), 1)
        self.assertEqual(sv.resume_job(job, log=lambda m: None), sv.READY)

    def test_reviewer_auth_blocker(self):
        job = self.make([impl()], [{'exit': 1, 'stderr': '401 Unauthorized: token expired'}, {'review': APPROVE}])
        self.assertEqual(self.run_job(job), sv.B_AUTH)
        self.assertEqual(self.count('implementer'), 1)
        self.assertEqual(sv.resume_job(job, log=lambda m: None), sv.READY)
        self.assertEqual(self.count('implementer'), 1)

    def test_usage_limit_is_resource_blocker(self):
        job = self.make([{'exit': 1, 'stderr': 'Claude usage limit reached; resets at 5pm'}, impl()], [{'review': APPROVE}])
        self.assertEqual(self.run_job(job), sv.B_RESOURCE)
        self.assertEqual(sv.resume_job(job, log=lambda m: None), sv.READY)

    def test_timeout_kills_whole_process_group(self):
        pidfile = self.tmp / 'child.pid'
        job = self.make([{'sleep': 30, 'spawn_child': str(pidfile)}], [{'review': APPROVE}],
                        implement_minutes=0.03, retries=0)
        t0 = time.monotonic()
        self.assertEqual(self.run_job(job), sv.FAILED)
        self.assertLess(time.monotonic() - t0, 20)
        self.assertTrue(job.load_state()['rounds'][0]['implement_attempts'][0]['timed_out'])
        child = int(pidfile.read_text())
        time.sleep(0.3)
        with self.assertRaises(ProcessLookupError):
            os.kill(child, 0)

    def test_concurrent_run_refused(self):
        job = self.make([impl()], [{'review': APPROVE}])
        fd = sv.acquire_lock(job)
        try:
            self.assertTrue(job.is_live())
            with self.assertRaises(sv.JobError):
                self.run_job(job)
            with self.assertRaises(sv.JobError):
                sv.resume_job(job, log=lambda m: None)
        finally:
            os.close(fd)
        self.assertFalse(job.is_live())


class Interruption(Base):
    RUNNER = ('import sys; sys.path.insert(0, sys.argv[1]); from tools.duo import supervisor as sv; '
              'sv.MANDATORY_GUARDS = (); sys.exit(sv.EXIT_CODES[sv.run_job(sv.Job(sys.argv[2]))])')

    def cli_proc(self, job):
        # Same code path as `loopn-duo run`, minus the live home-directory guards.
        return subprocess.Popen([sys.executable, '-c', self.RUNNER, str(REPO), str(job.root)],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def wait_for(self, path, timeout=20):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if path.exists():
                return
            time.sleep(0.05)
        self.fail(f'{path} never appeared')

    def test_sigterm_mid_review_checkpoints_and_resume_skips_finished_steps(self):
        marker = self.tmp / 'review.started'
        job = self.make([impl()], [{'sleep': 60, 'marker': str(marker)}, {'review': APPROVE}])
        p = self.cli_proc(job)
        self.wait_for(marker)
        time.sleep(0.2)
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=20)
        self.assertEqual(p.returncode, 5)
        st = job.load_state()
        self.assertEqual(st['status'], sv.INTERRUPTED)
        self.assertEqual(st['next'], {'round': 1, 'step': 'review'})
        reviewer_pid = int(marker.read_text())
        with self.assertRaises(ProcessLookupError):
            os.kill(reviewer_pid, 0)
        self.assertEqual(sv.resume_job(job, log=lambda m: None), sv.READY)
        self.assertEqual(self.count('implementer'), 1)
        self.assertEqual(self.count('reviewer'), 2)

    def test_sigkill_leaves_stale_running_state_that_resumes(self):
        marker = self.tmp / 'impl.started'
        job = self.make([{'sleep': 60, 'marker': str(marker), 'write': {'calc.py': 'partial\n'}}, impl()],
                        [{'review': APPROVE}])
        p = self.cli_proc(job)
        self.wait_for(marker)
        time.sleep(0.2)
        p.kill()
        p.wait()
        agent = int(marker.read_text())
        try:
            os.kill(agent, signal.SIGKILL)  # orphaned mock agent
        except ProcessLookupError:
            pass                            # already gone: the precondition this test needs
        # The orphan is reaped asynchronously by init; until then resume rightly refuses ("still alive").
        deadline = time.monotonic() + 10
        while ag.check_prior_agent(job.load_state()['active_agent'])[0] is False and time.monotonic() < deadline:
            time.sleep(0.05)
        s = sv.job_status(job)
        self.assertIn('stale', s['status'])
        self.assertFalse(s['live'])
        self.assertEqual(sv.resume_job(job, log=lambda m: None), sv.READY)
        # The half-written implementation was discarded, not carried into the patch.
        self.assertNotIn('partial', job.final_patch.read_text())


class SecurityGuards(Base):
    def test_protected_file_change_blocks_and_is_not_resumable(self):
        job = self.make([impl(**{'write': {'calc.py': GOOD, 'AGENTS.md': 'weaker rules\n'}})], [{'review': APPROVE}])
        self.assertEqual(self.run_job(job), sv.B_SECURITY)
        self.assertEqual(self.count('reviewer'), 0)
        self.assertIn('AGENTS.md', job.load_state()['stop_reason'])
        with self.assertRaises(sv.JobError):
            sv.resume_job(job, log=lambda m: None)

    def test_write_into_source_repo_detected(self):
        job = self.make([impl(**{'write_abs': {str(self.src / 'evil.txt'): 'x'}})], [{'review': APPROVE}])
        self.assertEqual(self.run_job(job), sv.B_SECURITY)
        self.assertIn(str(self.src), job.load_state()['stop_reason'])
        self.assertEqual(self.count('reviewer'), 0)

    def test_write_into_extra_guard_path_detected(self):
        guard = self.tmp / 'precious'
        guard.mkdir()
        (guard / 'receipt.json').write_text('{}')
        job = self.make([impl(**{'write_abs': {str(guard / 'receipt.json'): '{"forged":1}'}})],
                        [{'review': APPROVE}], guards=[str(guard)])
        self.assertEqual(self.run_job(job), sv.B_SECURITY)

    def test_escaping_symlink_blocks(self):
        job = self.make([impl(**{'symlink': {'link': '/etc/passwd'}})], [{'review': APPROVE}])
        self.assertEqual(self.run_job(job), sv.B_SECURITY)
        self.assertIn('symlink', job.load_state()['stop_reason'])

    def test_oversized_patch_blocks(self):
        job = self.make([impl(**{'write': {'calc.py': GOOD, 'big.txt': 'x' * 5000}})], [{'review': APPROVE}],
                        max_patch_bytes=1000)
        self.assertEqual(self.run_job(job), sv.B_SECURITY)


class Units(unittest.TestCase):
    def test_classify_failure(self):
        self.assertEqual(ag.classify_failure('Error: Not logged in'), 'auth')
        self.assertEqual(ag.classify_failure('HTTP 429 rate limit'), 'resource')
        self.assertEqual(ag.classify_failure('No space left on device'), 'resource')
        self.assertIsNone(ag.classify_failure('segfault'))

    def test_extract_json_object(self):
        self.assertEqual(ag.extract_json_object('x ```json\n{"a": 1}\n``` y'), {'a': 1})
        self.assertEqual(ag.extract_json_object('prose {"a": 2} tail'), {'a': 2})
        self.assertIsNone(ag.extract_json_object('no json'))

    def test_validate_review_strict(self):
        self.assertIsNotNone(ag.validate_review({'verdict': 'approve', 'summary': '', 'findings': []})[0])
        self.assertIsNone(ag.validate_review({'verdict': 'maybe', 'findings': []})[0])
        self.assertIsNone(ag.validate_review({'verdict': 'approve', 'findings': [{'severity': 'huge'}]})[0])

    def test_real_agent_argv_has_no_permission_bypass(self):
        ctx = {'system_prompt': 's', 'cwd': '/w', 'schema_path': '/s.json', 'last_message': '/l'}
        claude = ag.ClaudeImplementer({}).argv(ctx)
        codex = ag.CodexReviewer({}).argv(ctx)
        for argv in (claude, codex):
            self.assertFalse([a for a in argv if 'dangerous' in a or 'bypass' in a.lower()])
        self.assertEqual(claude[claude.index('--permission-mode') + 1], 'acceptEdits')
        self.assertEqual(codex[codex.index('-s') + 1], 'read-only')
        self.assertIn('Bash(sudo *)', claude[claude.index('--disallowedTools') + 1])

    def test_review_schema_is_strict_object(self):
        def walk(s):
            if s.get('type') == 'object':
                self.assertIs(s['additionalProperties'], False)
                self.assertEqual(sorted(s['required']), sorted(s['properties']))
                for v in s['properties'].values():
                    walk(v)
            if s.get('type') == 'array':
                walk(s['items'])
        walk(ag.REVIEW_SCHEMA)


class Cli(Base):
    def test_submit_status_report_resume_list_end_to_end(self):
        self.plan.write_text(json.dumps({'implementer': [impl()], 'reviewer': [{'review': APPROVE}]}))
        env = {**os.environ, 'DUO_MOCK_PLAN': str(self.plan), 'LOOPN_DUO_JOBS': str(self.jobs)}
        mock = f'{sys.executable} {MOCK}'
        run = lambda *a: subprocess.run([sys.executable, str(REPO / 'bin/loopn-duo'), *a], env=env,
                                        capture_output=True, text=True)
        r = run('submit', '--task', 'Fix calc.add so it adds', '--source', str(self.src),
                '--test-cmd', f'{sys.executable} -m unittest -q test_calc',
                '--implementer-cmd', mock, '--reviewer-cmd', mock, '--backoff', '0',
                '--sandbox-ro', str(REPO / 'tests/fixtures'), '--sandbox-rw', str(self.tmp))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        st = json.loads(run('status', '--json').stdout)
        self.assertEqual(st['status'], sv.READY)
        self.assertIn('REPORT.md', run('report').stdout)
        self.assertIn(st['job'], run('list').stdout)
        self.assertIn('READY_FOR_HUMAN_REVIEW', run('status').stdout)
        self.assertEqual(run('resume').returncode, 1)  # finished jobs are not resumable
        self.assertEqual(run('submit', '--task', 'x' * 20, '--source', str(self.src)).returncode, 1)  # no tests
        self.assertSourceUntouched()

    def submit(self, *extra):
        return cli.main(['submit', '--task', 'Fix calc.add so it adds', '--source', str(self.src),
                         '--jobs-root', str(self.jobs), '--backoff', '0', *extra])

    def test_invalid_submission_fails_before_and_without_any_login(self):
        from unittest import mock
        with mock.patch.object(ag, 'preflight_claude') as claude, mock.patch.object(ag, 'preflight_codex') as codex, \
                mock.patch.object(sv, 'create_job') as create:
            self.assertEqual(self.submit(), 1)                                 # no --test-cmd
            self.assertEqual(self.submit('--test-cmd', 'true', '--rounds', '99'), 1)
            claude.assert_not_called(); codex.assert_not_called(); create.assert_not_called()
        self.assertFalse(self.jobs.exists())

    def test_missing_login_blocks_before_job_creation_or_agent_execution(self):
        from unittest import mock
        logged_out = mock.Mock(return_value=(False, 'not logged in'))
        ok = mock.Mock(return_value=(True, 'ok'))
        mock_cmd = f'{sys.executable} {MOCK}'
        for patches, extra in [({'preflight_claude': logged_out, 'preflight_codex': ok}, ()),
                               ({'preflight_claude': ok, 'preflight_codex': logged_out}, ('--implementer-cmd', mock_cmd)),
                               ({'preflight_claude': logged_out, 'preflight_codex': ok}, ('--reviewer-cmd', mock_cmd))]:
            with self.subTest(extra=extra), mock.patch.multiple(ag, **patches), \
                    mock.patch.object(sv, 'create_job') as create, mock.patch.object(sv, 'run_job') as run, \
                    mock.patch.object(ag, 'run_process') as spawn:
                self.assertEqual(self.submit('--test-cmd', 'true', *extra), 4)    # BLOCKED_AUTH
                create.assert_not_called(); run.assert_not_called(); spawn.assert_not_called()
        self.assertFalse(self.jobs.exists())


if __name__ == '__main__':
    unittest.main()
