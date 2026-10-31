"""Trusted direct execution: offline lifecycles, real model-free Codex commands, fake GitHub.

No model requests, live credentials, service provisioning, sudo, or live GitHub writes.
Sandboxed security regressions remain in their existing suites.
"""
import io
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from tools.duo import agents as ag, cli, execution as ex, pipeline as pl
from tools.duo import publication as pub, supervisor as sv, sandbox as sb
from tests import test_duo_publication as fx
from tests import test_duo_github_transport as gfx


class Invocation(unittest.TestCase):
    def ctx(self, **over):
        return dict(system_prompt='task', cwd='/workspace', schema_path='/schema.json',
                    last_message='/last', role='reviewer', round=1, **over)

    def test_direct_claude_has_bypass_and_no_tool_or_mcp_restrictions(self):
        argv = ag.ClaudeImplementer({}).argv(self.ctx(execution_mode='direct'))
        self.assertEqual(argv[argv.index('--permission-mode') + 1], 'bypassPermissions')
        for flag in ('--allowedTools', '--disallowedTools', '--tools', '--strict-mcp-config', '--mcp-config'):
            self.assertNotIn(flag, argv)

    def test_direct_codex_has_full_access_and_never_config_for_review_and_planning(self):
        for role in ('reviewer', 'planner'):
            ctx = self.ctx(execution_mode='direct')
            ctx['role'] = role
            argv = ag.make_agent({'kind': 'codex'}, role).argv(ctx)
            self.assertEqual(argv[:4], [str(ag.CODEX_BIN), 'exec', '-s', 'danger-full-access'])
            self.assertIn('approval_policy="never"', argv)
            self.assertEqual(argv[argv.index('approval_policy="never"') - 1], '-c')
            self.assertNotIn('--ask-for-approval', argv)
            self.assertNotIn('--approve-for-me', argv)

    def test_sandboxed_and_legacy_agent_flags_are_unchanged(self):
        for selected in ({}, {'execution_mode': 'sandboxed'}):
            ctx = self.ctx(**selected)
            claude = ag.ClaudeImplementer({}).argv(ctx)
            codex = ag.CodexReviewer({}).argv(ctx)
            self.assertEqual(claude[claude.index('--permission-mode') + 1], 'acceptEdits')
            self.assertEqual(codex[codex.index('-s') + 1], 'read-only')
            self.assertIn('--allowedTools', claude)
            self.assertIn('Bash(sudo *)', claude[claude.index('--disallowedTools') + 1])
            self.assertNotIn('approval_policy="never"', codex)

    def test_direct_agents_can_run_python_without_polluting_the_review_tree(self):
        direct = ag.CodexReviewer({}).env(self.ctx(execution_mode='direct'))
        self.assertEqual(direct['PYTHONDONTWRITEBYTECODE'], '1')
        self.assertNotIn('PYTHONDONTWRITEBYTECODE', ag.CodexReviewer({}).env(self.ctx()))

    def test_selection_conflicts_unknown_modes_and_root_are_rejected(self):
        self.assertTrue(ex.select())
        self.assertFalse(ex.select(False))
        for sandbox, mode in ((True, 'direct'), (False, 'sandboxed'), (None, 'typo')):
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                ex.select(sandbox, mode)
        for field in ('getuid', 'geteuid'):
            with mock.patch.object(ex.os, field, return_value=0), self.assertRaisesRegex(ValueError, 'non-root'):
                ex.select(execution_mode='direct')

    def test_legacy_unsandboxed_is_never_inferred_as_direct(self):
        spec = {'sandbox': False}
        ex.check(spec, {})
        self.assertEqual(ex.mode(spec), 'legacy-unsandboxed')
        self.assertNotIn('execution_mode', spec)

    def test_bypass_refusal_diagnoses_sudo_without_environment_values(self):
        with mock.patch.dict(os.environ, {'SUDO_UID': 'dummy-private-value'}):
            diagnosis = ex.claude_bypass_refusal('--dangerously-skip-permissions cannot be used with root/sudo')
        self.assertIn('SUDO_UID=present', diagnosis)
        self.assertIn('uid=' + str(os.getuid()), diagnosis)
        self.assertIn('ssh loopnagent@VM', diagnosis)
        self.assertNotIn('dummy-private-value', diagnosis)
        self.assertIsNone(ex.claude_bypass_refusal('ordinary failure'))


@unittest.skipUnless(ag.CODEX_BIN.is_file(), 'installed Codex CLI unavailable for model-free probes')
class RealCodexCommands(unittest.TestCase):
    def test_exec_accepts_generated_direct_flags_without_model_or_credentials(self):
        with tempfile.TemporaryDirectory(prefix='duo-direct-cli-') as td:
            root = Path(td)
            ctx = dict(execution_mode='direct', cwd=root, schema_path=root / 'schema', last_message=root / 'last')
            argv = ag.CodexReviewer({}).argv(ctx)
            env = {'HOME': td, 'CODEX_HOME': td, 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}
            r = subprocess.run([*argv, '--help'], env=env, capture_output=True, text=True, timeout=20)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn('danger-full-access', r.stdout)
            self.assertFalse((root / 'auth.json').exists())

    def test_installed_codex_executes_read_write_shell_and_network_under_direct_profile(self):
        # `codex sandbox -P :danger-full-access` exercises the installed Codex command executor
        # without inference. Derive the permission profile and approval setting from our adapter.
        with tempfile.TemporaryDirectory(prefix='duo-direct-probe-') as td, socket.socket() as listener:
            root = Path(td)
            ws = root / 'workspace'
            ws.mkdir()
            (ws / 'source.txt').write_text('exact source')
            ch = root / 'codex-home'
            ch.mkdir()
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            listener.settimeout(5)
            ctx = dict(execution_mode='direct', cwd=ws, schema_path=root / 'schema', last_message=root / 'last')
            argv = ag.CodexReviewer({}).argv(ctx)
            profile = ':' + argv[argv.index('-s') + 1]
            config = argv[argv.index('-c') + 1]
            script = (
                'import os,socket; from pathlib import Path; '
                f'assert os.getuid()=={os.getuid()} and os.getuid()!=0; '
                "assert Path('source.txt').read_text()=='exact source'; "
                f'Path({str(root / "outside-workspace")!r}).write_text("write-ok"); '
                f's=socket.create_connection({listener.getsockname()!r},timeout=3); '
                's.sendall(b"network-ok"); s.close(); print("local-command-ok")')
            command = [argv[0], 'sandbox', '-c', config, '--permission-profile', profile, '--cd', str(ws),
                       '--', '/bin/sh', '-c', 'exec "$@"', 'duo-probe', sys.executable, '-I', '-c', script]
            env = {'HOME': td, 'CODEX_HOME': str(ch), 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}
            with mock.patch.dict(os.environ, env, clear=True):
                result = ag.run_process(command, ws, '', 20, root / 'out', root / 'err')
            self.assertEqual(result['exit'], 0, (root / 'err').read_text())
            self.assertEqual((root / 'out').read_text(), 'local-command-ok\n')
            self.assertEqual((root / 'outside-workspace').read_text(), 'write-ok')
            conn, _ = listener.accept()
            with conn:
                self.assertEqual(conn.recv(32), b'network-ok')
            self.assertFalse((ch / 'auth.json').exists())


class DirectBase(fx.Base):
    def setUp(self):
        self.host_guards = sv.MANDATORY_GUARDS
        super().setUp()
        self.write_policy(allow_direct_development=True)

    def binding(self, **kw):
        return pub.resolve_binding(self.src, execution_mode='direct', jobs_root=self.jobs, **kw)

    def make_job(self, implementer, reviewer, publish=True, **kw):
        self.plan.write_text(json.dumps({'implementer': implementer, 'reviewer': reviewer}))
        opts = dict(test_commands=[[sys.executable, '-m', 'unittest', '-q', 'test_calc']],
                    retry_backoff_s=0, guards=[], implementer=fx.CMD, reviewer=fx.CMD,
                    execution_mode='direct', publish=self.binding() if publish else None)
        opts.update(kw)
        return sv.create_job(self.jobs, 'Fix calc.add so that it adds.', self.src, **opts)

    def assertNoMerge(self):
        super().assertNoMerge()
        self.assertFalse([c for c in self.gh.calls if isinstance(c, tuple) and
                          any('force' in str(v) or str(v).startswith('+') for v in c)])

    def reap(self, proc):
        if proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


class DirectPublication(DirectBase):
    test_exact_reviewed_tree_opens_one_pr = fx.JobLifecycle.test_ready_job_publishes_exact_reviewed_tree_as_one_pr
    test_crash_recovery_after_pr_creation = fx.JobLifecycle.test_crash_after_pr_creation_recovers_without_duplicate_pr
    test_transport_auth_retry = fx.JobLifecycle.test_transport_failure_is_retryable_and_cli_retry_opens_exactly_one_pr
    test_changed_policy_refuses_publication = fx.JobLifecycle.test_policy_changed_after_creation_refuses_without_remote_writes
    test_remote_base_moved = fx.JobLifecycle.test_remote_base_moved_requires_fresh_review_and_pushes_nothing
    test_unbound_job_never_contacts_github = fx.JobLifecycle.test_unbound_job_never_contacts_github

    def test_direct_policy_default_false_and_strict_boolean(self):
        for opts in ({}, {'allow_direct_development': False}):
            self.write_policy(**opts)
            with self.assertRaisesRegex(pub.PolicyError, 'allow_direct_development'):
                self.binding()
        for value in ('true', 1, None):
            self.write_policy(allow_direct_development=value)
            with self.assertRaisesRegex(pub.PolicyError, 'true or false'):
                pub.load_policy(self.policy_file)

    def test_scripted_agents_are_opt_in(self):
        self.write_policy(allow_direct_development=True, allow_scripted_agents=False)
        job = self.make_job([fx.impl()], [{'review': fx.APPROVE}])
        self.assertEqual(self.run_job(job), sv.READY)
        self.assertEqual(self.pub(job)['status'], pub.REFUSED)
        self.assertEqual(self.remote_writes(), [])

    def test_custom_executable_cannot_pose_as_an_independent_model_reviewer(self):
        self.write_policy(allow_direct_development=True, allow_scripted_agents=False)
        job = self.make_job([fx.impl()], [{'review': fx.APPROVE}])
        self.assertEqual(self.run_job(job), sv.READY)
        spec = job.spec
        spec['implementer'] = {'kind': 'claude'}
        spec['reviewer'] = {'kind': 'codex', 'binary': str(fx.MOCK)}
        sv.atomic_write(job.spec_path, json.dumps(spec))
        rec = sv.publish_ready_job(job, log=lambda m: None)
        self.assertEqual(rec['status'], pub.REFUSED)
        self.assertIn('custom agent executable', rec['error'])
        self.assertEqual(self.remote_writes(), [])

    def test_legacy_unsandboxed_cannot_acquire_direct_consent(self):
        with self.assertRaisesRegex(pub.PolicyError, 'explicit direct'):
            pub.resolve_binding(self.src, sandbox=False)
        sandbox_binding = pub.resolve_binding(self.src)
        with self.assertRaisesRegex(sv.JobError, 'consent'):
            sv.create_job(self.jobs, 'Fix the addition function.', self.src, test_commands=[['true']],
                          execution_mode='direct', publish=sandbox_binding)

    def test_binding_execution_mode_cannot_be_swapped_or_added_later(self):
        binding = self.binding()
        with self.assertRaisesRegex(sv.JobError, 'sandboxed'):
            sv.create_job(self.jobs, 'Fix the addition function.', self.src, test_commands=[['true']],
                          publish=binding, sandbox=False)
        job = self.make_job([fx.impl()], [{'review': fx.APPROVE}], publish=False)
        self.assertEqual(self.run_job(job), sv.READY)
        with self.assertRaisesRegex(sv.JobError, 'not bound'):
            sv.publish_ready_job(job, log=lambda m: None)
        self.assertEqual(self.gh.calls, [])

    def test_direct_publishing_requires_clean_committed_source(self):
        (self.src / 'uncommitted').write_text('x')
        with self.assertRaisesRegex(pub.PolicyError, 'clean git checkout'):
            self.binding()

    def test_publication_refuses_source_drift_after_creation(self):
        job = self.make_job([fx.impl()], [{'review': fx.APPROVE}])
        self.assertEqual(self.run_job(job), sv.READY)
        (self.src / 'calc.py').write_text('changed after review\n')
        before = list(self.gh.calls)
        self.assertEqual(sv.publish_ready_job(job, log=lambda m: None)['status'], pub.REFUSED)
        self.assertEqual(self.gh.calls, before)

    def test_allow_no_tests_does_not_authorize_publication(self):
        job = self.make_job([fx.impl()], [{'review': fx.APPROVE}], test_commands=[], allow_no_tests=True)
        self.assertEqual(self.run_job(job), sv.READY)
        self.assertEqual(self.pub(job)['status'], pub.REFUSED)
        self.assertEqual(self.remote_writes(), [])

    def test_same_model_implementer_and_reviewer_cannot_authorize_publication(self):
        job = self.make_job([fx.impl()], [{'review': fx.APPROVE}])
        self.assertEqual(self.run_job(job), sv.READY)
        spec = job.spec
        spec['implementer'] = spec['reviewer'] = {'kind': 'codex'}
        sv.atomic_write(job.spec_path, json.dumps(spec))
        before = list(self.gh.calls)
        rec = sv.publish_ready_job(job, log=lambda m: None)
        self.assertEqual(rec['status'], pub.REFUSED)
        self.assertIn('not independent', rec['error'])
        self.assertEqual(self.gh.calls, before)

    def test_revoked_consent_is_refused_on_retry_even_after_pr_open(self):
        job = self.make_job([fx.impl()], [{'review': fx.APPROVE}])
        self.assertEqual(self.run_job(job), sv.READY)
        self.write_policy(allow_direct_development=False)
        before = list(self.gh.calls)
        self.assertEqual(sv.publish_ready_job(job, log=lambda m: None)['status'], pub.REFUSED)
        self.assertEqual(before, self.gh.calls)

    def test_invalid_approval_and_failed_tests_never_publish(self):
        cases = [([fx.impl()], [{'raw': 'LGTM'}]),
                 ([fx.impl(fx.BAD)], [{'review': fx.APPROVE}]),
                 ([fx.impl()], [{'review': {**fx.APPROVE, 'findings': [{
                     'id': 'F', 'severity': 'major', 'file': 'calc.py', 'line': 1,
                     'title': 'bug', 'detail': 'bad', 'suggested_fix': 'fix'}]}}])]
        for impl, review in cases:
            with self.subTest(review=review):
                job = self.make_job(impl, review, max_rounds=1, retries=0)
                self.assertNotEqual(self.run_job(job), sv.READY)
                self.assertIsNone(self.pub(job))
        self.assertEqual(self.remote_writes(), [])

    def test_report_journal_and_pr_body_label_direct_mode(self):
        job = self.make_job([fx.impl()], [{'review': fx.APPROVE}])
        log = []
        self.assertEqual(sv.run_job(job, log=log.append), sv.READY)
        self.assertIn(ex.DIRECT_LABEL, '\n'.join(log))
        self.assertIn(ex.DIRECT_LABEL, job.report_md.read_text())
        self.assertEqual(json.loads(job.report_json.read_text())['execution_label'], ex.DIRECT_LABEL)
        self.assertIn(ex.DIRECT_LABEL, job.events_path.read_text())
        body = next(c[2] for c in self.gh.calls if isinstance(c, tuple) and c[0] == 'create_pr')
        self.assertIn(ex.DIRECT_LABEL, body)
        self.assertIn('accessible to agents', body)
        self.assertNoSecretPersisted(self.jobs)
        self.assertNoMerge()

    def test_direct_uses_existing_non_force_github_transport(self):
        # Exercise the real transport implementation through a direct job, with HTTP/git I/O faked.
        job = self.make_job([fx.impl()], [{'review': fx.APPROVE}])
        self.assertEqual(self.run_job(job), sv.READY)
        rec = self.pub(job)
        from tools.duo.github_transport import GitHubTransport
        runner = gfx.FakeRunner()
        transport = GitHubTransport(lambda: self.secret, runner=runner)
        transport.push_branch(job.root / 'publish/work.git', fx.GH_REPO, rec['branch'], rec['candidate'])
        argv, env = runner.calls[-1]
        self.assertIn(f'{rec["candidate"]}:refs/heads/{rec["branch"]}', argv)
        self.assertFalse([a for a in argv if a.startswith('+') or 'force' in a])
        self.assertNotIn(self.secret, ' '.join(argv))
        self.assertNoSecretPersisted(self.jobs)
        self.assertNoMerge()


class Lifecycle(DirectBase):
    def test_multiple_rounds_require_both_passing_tests_and_independent_approval(self):
        job = self.make_job([fx.impl('def add(a, b):\n    return a * b\n'), fx.impl()],
                            [{'review': fx.APPROVE}])
        self.assertEqual(self.run_job(job), sv.READY)
        rounds = job.load_state()['rounds']
        self.assertEqual(len(rounds), 2)
        self.assertFalse(rounds[0]['tests']['passed'])
        self.assertTrue(rounds[1]['tests']['passed'])
        self.assertEqual(rounds[1]['outcome'], 'approved')
        self.assertEqual(len(self.gh.prs), 1)
        self.assertNoMerge()

    def test_legacy_unsandboxed_job_resume_keeps_original_profile_and_files(self):
        self.plan.write_text(json.dumps({'implementer': [fx.impl()], 'reviewer': [
            {'exit': 1, 'stderr': 'usage limit reached'}, {'review': fx.APPROVE}]}))
        job = sv.create_job(self.jobs, 'Fix calc.add so that it adds.', self.src,
                            test_commands=[[sys.executable, '-m', 'unittest', '-q', 'test_calc']],
                            implementer=fx.CMD, reviewer=fx.CMD, sandbox=False, retries=0, guards=[])
        spec_before = job.spec_path.read_bytes()
        self.assertEqual(self.run_job(job), sv.B_RESOURCE)
        self.assertEqual(sv.resume_job(job, log=lambda m: None), sv.READY)
        self.assertEqual(job.spec_path.read_bytes(), spec_before)
        self.assertNotIn('execution_mode', job.spec)
        self.assertNotIn('execution_mode', job.load_state())
        self.assertEqual(sv.job_status(job)['execution_mode'], 'legacy-unsandboxed')

    def test_direct_does_not_silently_create_a_publishing_policy(self):
        self.policy_file.unlink()
        with mock.patch.object(cli, 'detach') as detached, redirect_stdout(io.StringIO()):
            command = f'{sys.executable} {fx.MOCK}'
            self.assertEqual(cli.main(['submit', '--execution-mode', 'direct', '--source', str(self.src),
                '--jobs-root', str(self.jobs), '--task', 'Fix calc.add so that it adds.', '--test-cmd', 'true',
                '--implementer-cmd', command, '--reviewer-cmd', command, '--detach']), 0)
        self.assertIsNone(detached.call_args.args[0].spec['publish'])
        self.assertFalse(self.policy_file.exists())
        self.assertEqual(self.gh.calls, [])

    def test_direct_keeps_guard_and_review_tree_checks(self):
        for action in ({'write_abs': {str(self.src / 'drift'): 'x'}},
                       {'write': {'calc.py': fx.BAD}}):
            with self.subTest(action=action):
                # The first case writes to the guarded source; the second mutates the review tree.
                impl = fx.impl(**action) if 'write_abs' in action else fx.impl()
                review = {'review': fx.APPROVE, **(action if 'write' in action else {})}
                job = self.make_job([impl], [review], publish=False)
                self.assertEqual(self.run_job(job), sv.B_SECURITY)

    def test_cli_direct_submit_and_resume_preserve_state_without_sandbox_or_service(self):
        self.plan.write_text(json.dumps({'implementer': [fx.impl()], 'reviewer': [
            {'exit': 1, 'stderr': 'usage limit reached'}, {'review': fx.APPROVE}]}))
        command = f'{sys.executable} {fx.MOCK}'
        args = ['submit', '--execution-mode', 'direct', '--source', str(self.src), '--jobs-root', str(self.jobs),
                '--task', 'Fix calc.add so that it adds.', '--test-cmd', f'{sys.executable} -m unittest -q test_calc',
                '--implementer-cmd', command, '--reviewer-cmd', command, '--backoff', '0', '--retries', '0']
        with mock.patch.object(sb, 'available', side_effect=AssertionError('no bwrap probe')), \
                mock.patch.object(sb, 'wrap', side_effect=AssertionError('no wrapper')), \
                mock.patch.object(sv.rs, 'load_config', side_effect=AssertionError('no service')), \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(args), 4)
            job = sv.find_job(self.jobs, 'latest')
            self.assertEqual(job.spec['execution_mode'], 'direct')
            self.assertEqual(job.load_state()['execution_mode'], 'direct')
            self.assertIs(job.spec['sandbox'], False)
            self.assertEqual(cli.main(['resume', job.root.name, '--jobs-root', str(self.jobs)]), 0)
        self.assertIn(ex.DIRECT_LABEL, out.getvalue())
        self.assertEqual(len(self.gh.prs), 1)
        self.assertEqual(int(self.plan.with_name('plan.json.implementer.count').read_text()), 1)
        self.assertNoMerge()

    def test_cli_default_selection_remains_sandboxed(self):
        self.plan.write_text(json.dumps({'implementer': [fx.impl()], 'reviewer': [{'review': fx.APPROVE}]}))
        command = f'{sys.executable} {fx.MOCK}'
        with mock.patch.object(sb, 'available', return_value=(True, 'ok')), \
                mock.patch.object(cli, 'detach') as detached, redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(['submit', '--source', str(self.src), '--jobs-root', str(self.jobs),
                '--task', 'Fix calc.add so that it adds.', '--test-cmd', 'true', '--implementer-cmd', command,
                '--reviewer-cmd', command, '--detach']), 0)
        job = detached.call_args.args[0]
        self.assertIs(job.spec['sandbox'], True)
        self.assertEqual(job.spec['execution_mode'], 'sandboxed')
        self.assertEqual(job.load_state()['execution_mode'], 'sandboxed')

    def test_spec_state_mismatch_refuses_execution_instead_of_changing_mode(self):
        job = self.make_job([fx.impl()], [{'review': fx.APPROVE}])
        spec = job.spec
        spec['execution_mode'], spec['sandbox'] = 'sandboxed', True
        sv.atomic_write(job.spec_path, json.dumps(spec))
        with self.assertRaisesRegex(sv.JobError, 'differs'):
            self.run_job(job)
        self.assertEqual(self.gh.calls, [])

    def test_direct_reviewer_argv_bypasses_all_duo_sandbox_and_credential_paths(self):
        job = self.make_job([fx.impl()], [{'review': fx.APPROVE}])
        runner = sv.Runner(job, log=lambda m: None)
        def fail(argv, cwd, prompt, timeout, out, err, env, **tags):
            Path(out).write_text('')
            Path(err).write_text('fixture failed')
            return dict(exit=1, timed_out=False, duration_s=0)
        runner.run_owned = mock.Mock(side_effect=fail)
        runner.spec['retries'] = 0
        with mock.patch.object(sb, 'wrap') as wrap, mock.patch.object(sv.rs, 'load_config') as service, \
                mock.patch.object(runner, 'ensure_codex_token') as token:
            with self.assertRaises(sv.Stop):
                runner.call_agent(ag.CodexReviewer({}), 'reviewer', 1, 'review', 'inspect', job.impl, 1)
        argv = runner.run_owned.call_args.args[0]
        self.assertEqual(argv[2:6], ['-s', 'danger-full-access', '-c', 'approval_policy="never"'])
        wrap.assert_not_called(); service.assert_not_called(); token.assert_not_called()

    def test_claude_bypass_refusal_stops_with_diagnosis_without_fallback(self):
        job = self.make_job([fx.impl()], [{'review': fx.APPROVE}])
        runner = sv.Runner(job, log=lambda m: None)
        def refuse(argv, cwd, prompt, timeout, out, err, env, **tags):
            Path(out).write_text('')
            Path(err).write_text('--dangerously-skip-permissions cannot be used with root/sudo')
            return dict(exit=1, timed_out=False, duration_s=0)
        runner.run_owned = mock.Mock(side_effect=refuse)
        with self.assertRaises(sv.Stop) as stopped:
            runner.call_agent(ag.ClaudeImplementer({}), 'implementer', 1, 'implement', 'task', job.impl, 1)
        self.assertEqual(stopped.exception.status, sv.B_AUTH)
        self.assertIn('ssh loopnagent@VM', stopped.exception.reason)
        self.assertEqual(runner.run_owned.call_count, 1)
        argv = runner.run_owned.call_args.args[0]
        self.assertIn('bypassPermissions', argv)
        self.assertNotIn('acceptEdits', argv)

    def test_detached_direct_job_reloads_selection_and_can_resume(self):
        sv.MANDATORY_GUARDS = self.host_guards
        job = self.make_job([fx.impl()], [{'exit': 1, 'stderr': 'usage limit reached'},
                                         {'review': fx.APPROVE}], publish=False, retries=0)
        with redirect_stdout(io.StringIO()):
            proc = cli.detach(job)
        self.addCleanup(self.reap, proc)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if job.load_state()['status'] == sv.B_RESOURCE and not job.is_live():
                break
            time.sleep(.05)
        self.assertEqual(job.load_state()['status'], sv.B_RESOURCE)
        self.assertEqual(job.spec['execution_mode'], 'direct')
        self.assertEqual(sv.resume_job(sv.Job(job.root), log=lambda m: None), sv.READY)
        self.assertIn(ex.DIRECT_LABEL, (job.root / 'supervisor.log').read_text())

    def test_cancel_direct_process_group_and_resume(self):
        sv.MANDATORY_GUARDS = self.host_guards
        marker, child = self.tmp / 'started', self.tmp / 'child'
        job = self.make_job([fx.impl(marker=str(marker), spawn_child=str(child), sleep=30), fx.impl()],
                            [{'review': fx.APPROVE}], publish=False)
        with redirect_stdout(io.StringIO()):
            proc = cli.detach(job)
        self.addCleanup(self.reap, proc)
        deadline = time.monotonic() + 20
        while not child.exists() and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertTrue(child.exists())
        runner_pid = job.load_state()['segments'][-1]['pid']
        os.kill(runner_pid, signal.SIGTERM)
        while time.monotonic() < deadline and (job.is_live() or job.load_state()['status'] != sv.INTERRUPTED):
            time.sleep(.05)
        self.assertEqual(job.load_state()['status'], sv.INTERRUPTED)
        with self.assertRaises(ProcessLookupError):
            os.kill(int(child.read_text()), 0)
        self.assertEqual(sv.resume_job(job, log=lambda m: None), sv.READY)
        self.assertEqual(job.load_state()['execution_mode'], 'direct')


class DirectGoals(DirectBase):
    seed = fx.GoalLifecycle.seed
    script = fx.GoalLifecycle.script

    def goal(self, planner, implementer, reviewer=None):
        self.plan.write_text(json.dumps({'planner': planner, 'implementer': implementer,
                                         'reviewer': reviewer or [{'review': fx.APPROVE}]}))
        return pl.create_goal(self.jobs, 'Add module alpha for the demo goal.', self.src,
                              execution_mode='direct', retry_backoff_s=0, implementer=fx.CMD,
                              reviewer=fx.CMD, planner=fx.CMD, retries=0, publish=self.binding())

    test_publication_recovery_opens_one_pr = fx.GoalLifecycle.test_failed_goal_publication_is_resumable_without_duplicates

    def test_goal_inherits_direct_to_planner_children_regression_and_report(self):
        g = self.goal(*self.script())
        with mock.patch.object(sb, 'available', side_effect=AssertionError('no bwrap')), \
                mock.patch.object(sb, 'wrap', side_effect=AssertionError('no wrapper')), \
                mock.patch.object(sv.rs, 'load_config', side_effect=AssertionError('no service')):
            self.assertEqual(pl.run_goal(g, log=lambda m: None), pl.COMPLETE)
        self.assertEqual(g.spec['execution_mode'], 'direct')
        self.assertEqual(g.load_state()['execution_mode'], 'direct')
        children = [sv.Job(p) for p in g.jobs.glob('duo-*')]
        self.assertEqual(len(children), 1)
        for child in children:
            self.assertEqual(child.spec['execution_mode'], 'direct')
            self.assertEqual(child.load_state()['execution_mode'], 'direct')
            self.assertIs(child.spec['sandbox'], False)
            self.assertIsNone(child.spec.get('publish'))  # goal publishes the combined reviewed chain
        self.assertIn(ex.DIRECT_LABEL, g.report_md.read_text())
        self.assertIn('Same-UID credentials', g.report_md.read_text())
        events = [json.loads(l) for l in g.events_path.read_text().splitlines()]
        self.assertTrue(all(not e['sandboxed'] for e in events if e['event'] == 'plan_start'))
        self.assertEqual(len(self.gh.prs), 1)
        self.assertNoMerge()
        self.assertNoSecretPersisted(self.jobs)

    def test_cli_detached_goal_quota_resume_preserves_direct_and_publishes(self):
        planner, impl = self.script()
        self.plan.write_text(json.dumps({'planner': [{'exit': 1, 'stderr': 'usage limit reached'}, *planner],
                                         'implementer': impl, 'reviewer': [{'review': fx.APPROVE}]}))
        command = f'{sys.executable} {fx.MOCK}'
        with mock.patch.object(cli, 'detach_goal') as detached, redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(['goal', 'start', '--execution-mode', 'direct', '--source', str(self.src),
                '--jobs-root', str(self.jobs), '--goal', 'Add module alpha for the demo goal.',
                '--implementer-cmd', command, '--reviewer-cmd', command, '--planner-cmd', command,
                '--backoff', '0', '--retries', '0', '--detach']), 0)
        g = detached.call_args.args[0]
        # Use the actual detached runner, then continue with the fake GitHub transport in this process.
        with redirect_stdout(io.StringIO()):
            proc = cli.detach_goal(g)
        self.addCleanup(self.reap, proc)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if g.load_state()['status'] == pl.PAUSED_QUOTA and not g.is_live():
                break
            time.sleep(.05)
        self.assertEqual(g.load_state()['status'], pl.PAUSED_QUOTA)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(['goal', 'resume', g.root.name, '--jobs-root', str(self.jobs)]), 0)
        self.assertEqual(g.spec['execution_mode'], 'direct')
        self.assertIn(ex.DIRECT_LABEL, (g.root / 'pipeline.log').read_text())
        self.assertEqual(len(self.gh.prs), 1)
        self.assertNoMerge()

    def test_planner_adapter_receives_direct_full_access(self):
        g = self.goal(*self.script())
        pipeline = pl.Pipeline(g, log=lambda m: None)
        pipeline.planner = ag.CodexReviewer({})
        ctx = dict(cwd=self.src, schema_path=g.root / 'plan-schema.json', last_message=g.root / 'last',
                   role='planner', round=1)
        with mock.patch.object(sb, 'wrap') as wrap:
            argv, env = pipeline.planner_launch(ctx, self.src, self.tmp, self.tmp)
        self.assertIn('danger-full-access', argv)
        self.assertIn('approval_policy="never"', argv)
        self.assertIn('run local shell/network', pipeline.plan_prompt(1))
        wrap.assert_not_called()

    def test_goal_mode_mismatch_is_refused(self):
        g = self.goal(*self.script())
        st = g.load_state()
        st['execution_mode'] = 'sandboxed'
        g.save_state(st)
        with self.assertRaisesRegex(pl.GoalError, 'differs'):
            pl.run_goal(g, log=lambda m: None)
        self.assertEqual(self.gh.calls, [])

    def test_new_direct_goal_does_not_convert_or_replace_existing_legacy_goal(self):
        old = pl.create_goal(self.jobs, 'Add module alpha for the demo goal.', self.src,
                             sandbox=False, implementer=fx.CMD, reviewer=fx.CMD, planner=fx.CMD)
        before = (old.spec_path.read_bytes(), old.state_path.read_bytes())
        direct = self.goal(*self.script())
        self.assertNotEqual(old.root, direct.root)
        self.assertEqual((old.spec_path.read_bytes(), old.state_path.read_bytes()), before)
        self.assertNotIn('execution_mode', old.spec)
        with self.assertRaisesRegex(pl.GoalError, 'unfinished goal'):
            self.goal(*self.script())

    def test_orphan_child_with_changed_profile_is_refused_instead_of_adopted(self):
        g = self.goal(*self.script())
        class Died(BaseException):
            pass
        def crash(point):
            if point == 'job_made':
                raise Died()
        with mock.patch.object(pl, 'crash_point', side_effect=crash), self.assertRaises(Died):
            pl.run_goal(g, log=lambda m: None)
        child = sv.Job(next(g.jobs.glob('duo-*')))
        spec, st = child.spec, child.load_state()
        spec['execution_mode'], spec['sandbox'] = 'sandboxed', True
        st['execution_mode'] = 'sandboxed'
        sv.atomic_write(child.spec_path, json.dumps(spec))
        child.save_state(st)
        self.assertEqual(pl.run_goal(g, log=lambda m: None), pl.BLOCKED_SECURITY)
        self.assertEqual(len(list(g.jobs.glob('duo-*'))), 1)
        self.assertEqual(self.remote_writes(), [])

    def test_goal_crash_after_child_creation_adopts_same_direct_job(self):
        g = self.goal(*self.script())
        class Died(BaseException):
            pass
        def crash(point):
            if point == 'job_made':
                raise Died()
        with mock.patch.object(pl, 'crash_point', side_effect=crash):
            with self.assertRaises(Died):
                pl.run_goal(g, log=lambda m: None)
        children = list(g.jobs.glob('duo-*'))
        self.assertEqual(len(children), 1)
        self.assertEqual(sv.Job(children[0]).spec['execution_mode'], 'direct')
        self.assertEqual(pl.run_goal(g, log=lambda m: None), pl.COMPLETE)
        self.assertEqual(list(g.jobs.glob('duo-*')), children)
        self.assertEqual(len(self.gh.prs), 1)
        self.assertNoMerge()

    def test_goal_checks_actual_child_review_again_on_publication_retry(self):
        g = self.goal(*self.script())
        self.gh.fail['create_pr'] = (fx.pb.TransportError('timeout', 'retry'), False)
        self.assertEqual(pl.run_goal(g, log=lambda m: None), pl.PUBLISH_BLOCKED)
        child = sv.Job(next(g.jobs.glob('duo-*')))
        st = child.load_state()
        review_file = Path(st['rounds'][-1]['review']['file'])
        review_file.write_text(json.dumps({**fx.APPROVE, 'verdict': 'changes_requested'}))
        before = list(self.gh.calls)
        self.assertEqual(pl.run_goal(g, log=lambda m: None), pl.BLOCKED_SECURITY)
        self.assertEqual(g.load_state()['publication']['status'], pub.REFUSED)
        self.assertEqual(self.gh.calls, before)
        self.assertNoMerge()


if __name__ == '__main__':
    unittest.main()
