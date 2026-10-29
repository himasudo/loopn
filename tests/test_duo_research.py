"""Tests for the explicit agent research policy and the separate availability diagnostic.

Fully mocked: no model, no network, no live web probes.  Fake `claude` / `codex` executables are small
scripts written to a temp directory.
"""
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from tools.duo import agents as ag  # noqa: E402
from tools.duo import cli  # noqa: E402
from tools.duo import pipeline as pl  # noqa: E402
from tools.duo import supervisor as sv  # noqa: E402

CTX = {'role': 'implementer', 'round': 1, 'cwd': '/w', 'last_message': '/w/last', 'schema_path': '/w/s.json',
       'system_prompt': 'sys'}
BOTH = {'claude_web_search': True, 'claude_web_fetch': True, 'codex_search': 'live'}


def flag_value(argv, flag):
    return argv[argv.index(flag) + 1]


def script(directory, name, body):
    p = Path(directory) / name
    p.write_text('#!/usr/bin/env python3\n' + body)
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return str(p)


class Validation(unittest.TestCase):
    def test_defaults_are_conservative(self):
        self.assertEqual(ag.normalize_research(None),
                         {'claude_web_search': False, 'claude_web_fetch': False, 'codex_search': 'disabled'})
        self.assertFalse(ag.research_enabled(None))

    def test_invalid_values_rejected(self):
        for bad in ({'codex_search': 'online'}, {'claude_web_search': 'yes'}, {'claude_web_fetch': 1},
                    {'bogus': True}, 'live', ['live']):
            with self.assertRaises(ag.ResearchError, msg=bad):
                ag.normalize_research(bad)

    def test_partial_policy_fills_defaults(self):
        self.assertEqual(ag.normalize_research({'codex_search': 'cached'})['claude_web_fetch'], False)


class ClaudePermissions(unittest.TestCase):
    def lists(self, research):
        argv = ag.ClaudeImplementer({'kind': 'claude'}, research).argv(CTX)
        return (flag_value(argv, '--allowedTools').split(','), flag_value(argv, '--disallowedTools').split(','))

    def test_legacy_denies_web(self):
        allowed, denied = self.lists(None)
        self.assertIn('WebSearch', denied)
        self.assertIn('WebFetch', denied)
        self.assertNotIn('WebSearch', allowed)

    def test_enabled_tools_move_from_deny_to_allow(self):
        allowed, denied = self.lists({'claude_web_search': True})
        self.assertIn('WebSearch', allowed)
        self.assertNotIn('WebSearch', denied)
        self.assertIn('WebFetch', denied)
        self.assertNotIn('WebFetch', allowed)
        allowed, denied = self.lists(BOTH)
        self.assertFalse({'WebSearch', 'WebFetch'} & set(denied))
        self.assertFalse(set(allowed) & set(denied))

    def test_other_restrictions_preserved(self):
        allowed, denied = self.lists(BOTH)
        for rule in ('Bash(git commit *)', 'Bash(git push *)', 'Bash(gh *)', 'Bash(curl *)', 'Bash(wget *)',
                     'Bash(ssh *)', 'Bash(sudo *)'):
            self.assertIn(rule, denied)
        self.assertFalse([a for a in allowed if a.startswith(('Bash(git commit', 'Bash(gh', 'Bash(curl'))])
        self.assertNotIn('Bash', allowed)

    def test_claude_research_does_not_touch_codex_argv(self):
        argv = ag.CodexReviewer({'kind': 'codex'}, {'claude_web_search': True}).argv(CTX)
        self.assertIn('web_search="disabled"', argv)


class CodexSearch(unittest.TestCase):
    def test_modes_use_config_override(self):
        for mode in ag.CODEX_SEARCH_MODES:
            argv = ag.CodexReviewer({'kind': 'codex'}, {'codex_search': mode}).argv(CTX)
            i = argv.index('-c')
            self.assertEqual(argv[i + 1], f'web_search="{mode}"')
            self.assertEqual(flag_value(argv, '-s'), 'read-only')
            self.assertEqual(argv[-1], '-')

    def test_legacy_is_disabled(self):
        argv = ag.CodexReviewer({'kind': 'codex'}).argv(CTX)
        self.assertEqual(argv[argv.index('-c') + 1], 'web_search="disabled"')


class ExtraArgsCannotOverride(unittest.TestCase):
    def test_claude_conflicts(self):
        for extra in (['--allowedTools', 'Bash'], ['--disallowedTools=Read'], ['--permission-mode', 'bypassPermissions'],
                      ['--dangerously-skip-permissions'], ['--settings', 'x.json'], ['--mcp-config', 'm'],
                      ['--add-dir', '/'], ['--tools', 'Bash']):
            with self.assertRaises(ag.ResearchError, msg=extra):
                ag.ClaudeImplementer({'kind': 'claude', 'extra_args': extra}).argv(CTX)

    def test_codex_conflicts(self):
        for extra in (['--search'], ['-c', 'web_search="live"'], ['-cweb_search=live'], ['--config=web_search=live'],
                      ['-c', 'tools.web_search=true'], ['-s', 'danger-full-access'], ['--sandbox', 'workspace-write'],
                      ['--full-auto'], ['--dangerously-bypass-approvals-and-sandbox'], ['-p', 'prof'],
                      ['--profile=x'], ['--enable', 'web_search_request'], ['-c', 'sandbox_mode="x"']):
            with self.assertRaises(ag.ResearchError, msg=extra):
                ag.CodexReviewer({'kind': 'codex', 'extra_args': extra}, {'codex_search': 'cached'}).argv(CTX)

    def test_harmless_extra_args_allowed(self):
        argv = ag.CodexReviewer({'kind': 'codex', 'extra_args': ['-c', 'model_reasoning_effort="high"']}).argv(CTX)
        self.assertIn('model_reasoning_effort="high"', argv)
        ag.ClaudeImplementer({'kind': 'claude', 'extra_args': ['--verbose']}).argv(CTX)

    def test_job_and_goal_creation_reject_conflicts(self):
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / 'src'
            src.mkdir()
            (src / 'a.txt').write_text('x')
            with self.assertRaises(sv.JobError):
                sv.create_job(Path(d) / 'jobs', 'do a thing please', src, test_commands=[], allow_no_tests=True,
                              sandbox=False, implementer={'kind': 'claude', 'extra_args': ['--allowedTools', 'WebFetch']})
            with self.assertRaises(pl.GoalError):
                pl.create_goal(Path(d) / 'goals', 'do a thing please', src, sandbox=False,
                               reviewer={'kind': 'codex', 'extra_args': ['--search']})
            with self.assertRaises(sv.JobError):
                sv.create_job(Path(d) / 'jobs', 'do a thing please', src, test_commands=[], allow_no_tests=True,
                              sandbox=False, research={'codex_search': 'bogus'})


class Propagation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.src = self.root / 'src'
        self.src.mkdir()
        (self.src / 'a.txt').write_text('x')

    def test_job_spec_and_runner(self):
        job = sv.create_job(self.root / 'jobs', 'do a thing please', self.src, test_commands=[],
                            allow_no_tests=True, sandbox=False, research=BOTH)
        self.assertEqual(job.spec['research'], BOTH)
        runner = sv.Runner(sv.Job(job.root))
        self.assertTrue(runner.implementer.research['claude_web_fetch'])
        self.assertEqual(runner.reviewer.research['codex_search'], 'live')
        self.assertIn(ag.RESEARCH_NOTICE, runner.implementer.research_notice())

    def test_legacy_job_defaults_off_and_no_notice(self):
        job = sv.create_job(self.root / 'jobs', 'do a thing please', self.src, test_commands=[],
                            allow_no_tests=True, sandbox=False)
        self.assertFalse(ag.research_enabled(job.spec['research']))
        spec = json.loads(job.spec_path.read_text())
        del spec['research']                      # a job created before this feature
        job.spec_path.write_text(json.dumps(spec))
        runner = sv.Runner(sv.Job(job.root))
        self.assertEqual(runner.implementer.research, ag.RESEARCH_DEFAULTS)
        self.assertEqual(runner.implementer.research_notice(), '')
        self.assertEqual(runner.reviewer.research_notice(), '')

    def test_goal_planning_implementation_review_resume(self):
        goal = pl.create_goal(self.root / 'goals', 'do a thing please', self.src, sandbox=False,
                              research={'claude_web_search': True, 'codex_search': 'cached'})
        spec = json.loads(goal.spec_path.read_text())
        self.assertEqual(spec['research'], {'claude_web_search': True, 'claude_web_fetch': False,
                                            'codex_search': 'cached'})
        resumed = pl.Pipeline(pl.Goal(goal.root))      # fresh object, as on resume
        self.assertEqual(resumed.planner.research['codex_search'], 'cached')
        self.assertIn('web_search="cached"', resumed.planner.argv(
            {**CTX, 'role': 'planner'}))
        self.assertIn(ag.RESEARCH_NOTICE, resumed.planner.research_notice())

    def test_legacy_goal_defaults(self):
        goal = pl.create_goal(self.root / 'goals', 'do a thing please', self.src, sandbox=False)
        spec = json.loads(goal.spec_path.read_text())
        del spec['research']
        goal.spec_path.write_text(json.dumps(spec))
        p = pl.Pipeline(pl.Goal(goal.root))
        self.assertEqual(p.planner.research, ag.RESEARCH_DEFAULTS)
        self.assertEqual(p.planner.research_notice(), '')

    def test_cli_flags(self):
        ap_args = type('A', (), dict(claude_web_search=True, claude_web_fetch=False, codex_search='live'))
        self.assertEqual(cli.research_from_args(ap_args),
                         {'claude_web_search': True, 'claude_web_fetch': False, 'codex_search': 'live'})

    def test_notice_marks_web_content_untrusted(self):
        n = ag.RESEARCH_NOTICE
        self.assertIn('UNTRUSTED', n)
        self.assertIn('ordinary local changes do not require research', n)


class Diagnostic(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name

    def fake_claude(self, stream_lines, exit_code=0, stderr='', help_text='--allowedTools --disallowedTools'):
        body = (f'import sys\nif "--help" in sys.argv:\n    print({help_text!r}); sys.exit(0)\n'
                f'sys.stdin.read()\nfor l in {stream_lines!r}:\n    print(l)\n'
                f'sys.stderr.write({stderr!r})\nsys.exit({exit_code})\n')
        return script(self.dir, 'claude', body)

    def fake_codex(self, events, exit_code=0, stderr='', help_text='-c, --config <key=value>'):
        body = (f'import sys\nif "--help" in sys.argv:\n    print({help_text!r}); sys.exit(0)\n'
                f'sys.stdin.read()\nfor l in {events!r}:\n    print(l)\n'
                f'sys.stderr.write({stderr!r})\nsys.exit({exit_code})\n')
        return script(self.dir, 'codex', body)

    @staticmethod
    def use(tool, ok=True, uid='t1'):
        return [json.dumps({'type': 'assistant', 'message': {'content': [
                    {'type': 'tool_use', 'id': uid, 'name': tool, 'input': {}}]}}),
                json.dumps({'type': 'user', 'message': {'content': [
                    {'type': 'tool_result', 'tool_use_id': uid, 'is_error': not ok, 'content': 'x'}]}}),
                json.dumps({'type': 'result', 'is_error': False, 'result': 'DONE'})]

    def test_no_probe_never_claims_available(self):
        r = ag.research_diagnostic('claude', BOTH, binary=self.fake_claude([]))
        self.assertEqual(r['status'], 'unverified')
        self.assertTrue(r['cli_capable'])
        self.assertEqual(r['used'], {})
        self.assertEqual(r['configured'], {'WebSearch': True, 'WebFetch': True})

    def test_not_configured_is_unavailable(self):
        r = ag.research_diagnostic('claude', None, binary=self.fake_claude([]))
        self.assertEqual(r['status'], 'unavailable')
        self.assertIn('not enabled', r['reason'])

    def test_cli_lacks_capability(self):
        r = ag.research_diagnostic('claude', BOTH, binary=self.fake_claude([], help_text='nothing'))
        self.assertFalse(r['cli_capable'])
        self.assertEqual(r['status'], 'unavailable')
        r = ag.research_diagnostic('codex', BOTH, binary=str(Path(self.dir) / 'missing'))
        self.assertEqual((r['cli_capable'], r['status']), (False, 'unavailable'))

    def test_claude_success_requires_successful_tool_result(self):
        r = ag.research_diagnostic('claude', BOTH, binary=self.fake_claude(self.use('WebSearch')), probe=True)
        self.assertEqual(r['status'], 'available')
        self.assertEqual(r['used']['WebSearch'], 'success')
        self.assertEqual(r['used']['WebFetch'], 'not_attempted')

    def test_claude_tool_error_is_unavailable(self):
        r = ag.research_diagnostic('claude', BOTH, binary=self.fake_claude(self.use('WebSearch', ok=False)),
                                   probe=True)
        self.assertEqual(r['status'], 'unavailable')
        self.assertEqual(r['used']['WebSearch'], 'failed')

    def test_claude_mixed_success_and_failure_is_unavailable(self):
        lines = self.use('WebSearch', uid='a')[:2] + self.use('WebFetch', ok=False, uid='b')
        r = ag.research_diagnostic('claude', BOTH, binary=self.fake_claude(lines), probe=True)
        self.assertEqual(r['status'], 'unavailable')
        self.assertEqual((r['used']['WebSearch'], r['used']['WebFetch']), ('success', 'failed'))

    def test_claude_success_then_failure_same_tool_is_unavailable(self):
        lines = self.use('WebSearch', uid='a')[:2] + self.use('WebSearch', ok=False, uid='b')
        r = ag.research_diagnostic('claude', BOTH, binary=self.fake_claude(lines), probe=True)
        self.assertEqual(r['status'], 'unavailable')
        self.assertEqual(r['used']['WebSearch'], 'failed')

    def test_claude_error_result_without_text_is_unavailable(self):
        lines = self.use('WebSearch')[:2] + [json.dumps({'type': 'result', 'is_error': True,
                                                         'subtype': 'error_during_execution'})]
        r = ag.research_diagnostic('claude', BOTH, binary=self.fake_claude(lines), probe=True)
        self.assertEqual(r['status'], 'unavailable')
        lines[2] = json.dumps({'type': 'result', 'is_error': True})
        r = ag.research_diagnostic('claude', BOTH, binary=self.fake_claude(lines), probe=True)
        self.assertEqual(r['status'], 'unavailable')

    def test_claude_text_claim_without_tool_use_is_unavailable(self):
        lines = [json.dumps({'type': 'result', 'is_error': False, 'result': 'DONE, I searched the web'})]
        r = ag.research_diagnostic('claude', BOTH, binary=self.fake_claude(lines), probe=True)
        self.assertEqual(r['status'], 'unavailable')
        self.assertIn('no web tool was used', r['reason'])

    def test_claude_auth_and_quota_failures(self):
        r = ag.research_diagnostic('claude', BOTH, binary=self.fake_claude([], 1, 'Error: not logged in /login'),
                                   probe=True)
        self.assertEqual(r['status'], 'unavailable')
        self.assertIn('authentication', r['reason'])
        r = ag.research_diagnostic('claude', BOTH, binary=self.fake_claude([], 1, 'usage limit reached'), probe=True)
        self.assertEqual(r['status'], 'unavailable')
        self.assertIn('quota', r['reason'])

    def test_tool_success_with_nonzero_exit_not_available(self):
        r = ag.research_diagnostic('claude', BOTH, binary=self.fake_claude(self.use('WebFetch'), exit_code=1),
                                   probe=True)
        self.assertEqual(r['status'], 'unavailable')

    def test_codex_success_failure_and_modes(self):
        ev = [json.dumps({'type': 'item.completed', 'item': {'type': 'web_search', 'query': 'q'}})]
        r = ag.research_diagnostic('codex', {'codex_search': 'live'}, binary=self.fake_codex(ev), probe=True)
        self.assertEqual((r['status'], r['used']), ('available', {'web_search': 'success'}))
        r = ag.research_diagnostic('codex', {'codex_search': 'live'}, binary=self.fake_codex([]), probe=True)
        self.assertEqual(r['status'], 'unavailable')
        r = ag.research_diagnostic('codex', {'codex_search': 'disabled'}, binary=self.fake_codex(ev), probe=True)
        self.assertEqual(r['status'], 'unavailable')
        r = ag.research_diagnostic('codex', {'codex_search': 'cached'},
                                   binary=self.fake_codex([], 1, '401 Unauthorized'), probe=True)
        self.assertIn('authentication', r['reason'])
        r = ag.research_diagnostic('codex', {'codex_search': 'cached'},
                                   binary=self.fake_codex([], 1, 'rate limit exceeded'), probe=True)
        self.assertIn('quota', r['reason'])

    def test_cli_command_exit_codes(self):
        args = cli.argparse.Namespace(claude=True, codex=False, probe=False, timeout=5, json=True,
                                      claude_web_search=True, claude_web_fetch=False, codex_search='disabled')
        orig = ag.CLAUDE_BIN
        ag.CLAUDE_BIN = Path(self.fake_claude([]))
        self.addCleanup(setattr, ag, 'CLAUDE_BIN', orig)
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.cmd_research_check(args)
        self.assertEqual(code, 5)                # unverified is not success
        self.assertEqual(json.loads(buf.getvalue())[0]['status'], 'unverified')


class CaptureIsolation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name
        saved = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        for k in ag.PAID_API_ENV:
            os.environ[k] = 'secret'
        os.environ['DUO_ORDINARY'] = 'kept'

    def fake(self, name, help_text, spawn_child=False, sleep=0):
        pidfile = Path(self.dir) / 'child.pid'
        body = ('import os, sys, time, subprocess\n'
                f'leaked = [k for k in {list(ag.PAID_API_ENV)!r} if k in os.environ]\n'
                'if leaked or os.environ.get("DUO_ORDINARY") != "kept":\n'
                '    print("BADENV", leaked); sys.exit(3)\n'
                f'if {spawn_child!r}:\n'
                '    c = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])\n'
                f'    open({str(pidfile)!r}, "w").write(str(c.pid))\n'
                f'time.sleep({sleep!r})\n'
                f'print({help_text!r})\n')
        return script(self.dir, name, body), pidfile

    def assert_gone(self, pidfile):
        pid = int(pidfile.read_text())
        try:
            os.kill(pid, 0)
            alive = Path(f'/proc/{pid}/stat').read_text().split()[2] != 'Z'
        except (ProcessLookupError, FileNotFoundError):
            alive = False
        self.assertFalse(alive)

    def test_no_paid_env_and_ordinary_env_kept(self):
        b, _ = self.fake('claude', '--allowedTools --disallowedTools')
        self.assertTrue(ag.research_diagnostic('claude', BOTH, binary=b)['cli_capable'])
        b, _ = self.fake('codex', '-c, --config')
        self.assertTrue(ag.research_diagnostic('codex', BOTH, binary=b)['cli_capable'])

    def test_descendant_drained_on_normal_exit(self):
        b, pf = self.fake('claude', '--allowedTools --disallowedTools', spawn_child=True)
        self.assertTrue(ag.research_diagnostic('claude', BOTH, binary=b)['cli_capable'])
        self.assert_gone(pf)

    def test_descendant_drained_on_timeout(self):
        for kind in ('claude', 'codex'):
            b, pf = self.fake(kind, 'x', spawn_child=True, sleep=30)
            r = ag.research_diagnostic(kind, BOTH, binary=b, check_timeout=1)
            self.assertEqual((r['cli_capable'], r['status']), (False, 'unavailable'))
            self.assertIn('timed out', r['cli_detail'])
            self.assert_gone(pf)

    def test_nonzero_exit_unavailable(self):
        b = script(self.dir, 'claude', 'import sys\nprint("--allowedTools --disallowedTools")\nsys.exit(2)\n')
        r = ag.research_diagnostic('claude', BOTH, binary=b)
        self.assertEqual((r['cli_capable'], r['status']), (False, 'unavailable'))

    def test_containment_failure_fails_closed(self):
        b, _ = self.fake('claude', '--allowedTools --disallowedTools')
        orig = ag.drain_group

        def boom(*a, **k):
            raise ag.ContainmentError('stuck')
        ag.drain_group = boom
        self.addCleanup(setattr, ag, 'drain_group', orig)
        with self.assertRaises(ag.ContainmentError):
            ag.research_diagnostic('claude', BOTH, binary=b)

    def test_non_probe_runs_only_help(self):
        log = Path(self.dir) / 'argv.log'
        b = script(self.dir, 'claude', 'import sys\n'
                   f'open({str(log)!r}, "a").write(" ".join(sys.argv[1:]) + "\\n")\n'
                   'print("--allowedTools --disallowedTools")\n')
        ag.research_diagnostic('claude', BOTH, binary=b)
        self.assertEqual(log.read_text().splitlines(), ['--help'])


class EvidenceValidation(unittest.TestCase):
    @staticmethod
    def _claude(*blocks):
        return '\n'.join(json.dumps({'message': {'content': [b]}}) for b in blocks)

    def test_claude_bad_ids_never_succeed(self):
        use = {'type': 'tool_use', 'name': 'WebSearch'}
        for uid in (None, '', 5, ['x'], {'a': 1}):
            text = self._claude(dict(use, id=uid), {'type': 'tool_result', 'tool_use_id': uid})
            self.assertEqual(ag.parse_claude_stream(text)[0], {})
        text = self._claude(dict(use, id='a'), {'type': 'tool_result', 'tool_use_id': 'b'},
                            {'type': 'tool_result'})
        self.assertEqual(ag.parse_claude_stream(text)[0], {})

    def test_claude_valid_and_failed(self):
        use = {'type': 'tool_use', 'name': 'WebSearch', 'id': 'a'}
        ok = {'type': 'tool_result', 'tool_use_id': 'a'}
        self.assertEqual(ag.parse_claude_stream(self._claude(use, ok))[0], {'WebSearch': 'success'})
        bad = dict(ok, is_error=True)
        self.assertEqual(ag.parse_claude_stream(self._claude(use, bad, ok))[0], {'WebSearch': 'failed'})

    def test_codex_events(self):
        def ev(t='item.completed', **kw):
            return json.dumps({'type': t, 'item': dict({'type': 'web_search'}, **kw)})
        self.assertTrue(ag.parse_codex_events(ev())[0])
        self.assertTrue(ag.parse_codex_events(ev(id='x', status='completed'))[0])
        self.assertFalse(ag.parse_codex_events(ev(status='failed'))[0])
        self.assertFalse(ag.parse_codex_events(ev(error={'message': 'boom'}))[0])
        self.assertFalse(ag.parse_codex_events(ev('item.failed'))[0])
        self.assertFalse(ag.parse_codex_events(ev(status=7))[0])
        used, err = ag.parse_codex_events('\n'.join([ev(), ev(status='failed')]))
        self.assertFalse(used)
        self.assertTrue(err)
        self.assertFalse(ag.parse_codex_events('')[0])


class OfflineIsolation(unittest.TestCase):
    def test_paid_api_env_not_inherited_and_tests_have_no_network(self):
        self.assertIn('ANTHROPIC_API_KEY', ag.PAID_API_ENV)
        self.assertIn('OPENAI_API_KEY', ag.PAID_API_ENV)
        from tools.duo import sandbox as sb
        ok, _ = sb.available()
        if not ok:
            self.skipTest('bubblewrap unavailable')
        with tempfile.TemporaryDirectory() as d:
            argv = sb.wrap(['true'], role='tests', cwd=d, sandbox_root=Path(d) / 'sb', rw=[d])
            self.assertIn('--unshare-net', argv)

    def test_research_check_is_not_run_by_jobs(self):
        # the diagnostic is only reachable through the explicit CLI subcommand
        import inspect
        for mod in (sv, pl):
            self.assertNotIn('research_diagnostic', inspect.getsource(mod))


if __name__ == '__main__':
    unittest.main()
