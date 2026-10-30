"""Offline launch contracts. These do not attest bubblewrap containment."""
import base64
import json
import os
import time
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from tools.duo import agents as ag, sandbox as sb, readiness as r


class Execution(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env = {'DUO_ROLE': 'implementer', 'DUO_ROUND': '1',
                    'DUO_WORKSPACE': str(self.root), 'DUO_LAST_MESSAGE': str(self.root / 'last')}

    def wrap(self, env=None, **kwargs):
        ready = r.Result(r.Status.READY, 'implementer', (), 0, '', '', {})
        with mock.patch.object(sb, 'runtime_root', return_value=Path('/curated-runtime')), mock.patch.object(r, 'check', return_value=ready):
            return sb.wrap(['/usr/bin/python3', '-c', 'pass'], role='implementer',
                           cwd=self.root, sandbox_root=self.root / 'sandbox', rw=[self.root],
                           env=self.env if env is None else env, **kwargs)

    def test_metadata_exactly_passed_and_no_host_runtime_mounts(self):
        command = self.wrap()
        for key, val in self.env.items():
            i = command.index(key)
            self.assertEqual(command[i-1:i+2], ['--setenv', key, val])
        mounts = [command[i+1:i+3] for i, a in enumerate(command) if a == '--ro-bind']
        self.assertEqual(mounts, [['/curated-runtime', '/']])
        self.assertIn('--disable-userns', command)
        self.assertIn('--assert-userns-disabled', command)
        self.assertNotIn(str(sb.HOME / '.local'), command)

    def test_test_bytecode_environment(self):
        self.assertEqual(sb.metadata_env({'PYTHONDONTWRITEBYTECODE': '1'}, role='tests', cwd=self.root),
                         {'PYTHONDONTWRITEBYTECODE': '1'})

    def test_invalid_environment_never_echoes_values(self):
        secret = 'dummy-secret-do-not-serialize'
        cases = [{'CLAUDE_CODE_OAUTH_TOKEN': secret}, {'PATH': secret},
                 {1: secret}, {'PYTHONDONTWRITEBYTECODE': '0'}, [],
                 {**self.env, 'DUO_ROLE': 'reviewer'}, {**self.env, 'DUO_ROUND': '01'},
                 {**self.env, 'DUO_ROUND': True}, {**self.env, 'DUO_LAST_MESSAGE': '/x/../y'},
                 {**self.env, 'DUO_LAST_MESSAGE': 'x'*4097}, {'DUO_ROLE': 'implementer'},
                 {**self.env, 'DUO_LAST_MESSAGE': '/x\n' + secret}]
        for env in cases:
            with self.subTest(env_type=type(env).__name__), self.assertRaises(sb.SandboxError) as cm:
                self.wrap(env)
            self.assertNotIn(secret, str(cm.exception))

    def test_unsafe_runtime_refuses_before_home_probe_or_credentials(self):
        # A worker-owned (replaceable) system tree, a present-but-unvetted operator image,
        # and a missing CLI install each refuse before any home, probe or credential access.
        cases = [{'SYSTEM_TREES': (str(self.root),)}, {'RUNTIME_ROOT': self.root},
                 {'CLAUDE_SOURCE': self.root / 'absent-claude'}]
        for patches in cases:
            with self.subTest(patches=sorted(patches)), mock.patch.multiple(sb, **patches), \
                    mock.patch.object(sb, 'prepare_home') as home, mock.patch.object(r, 'check') as probe, \
                    mock.patch.object(sb, 'claude_access_token') as token:
                with self.assertRaises(sb.SandboxError):
                    sb.wrap([sb.CLAUDE_RUNTIME], role='implementer', cwd=self.root, sandbox_root=self.root,
                            claude_auth=True)
                home.assert_not_called(); probe.assert_not_called(); token.assert_not_called()

    def test_special_files_and_broad_mounts_refused(self):
        for p in ('/', '/tmp', '/etc', '/run', str(sb.HOME), str(sb.HOME.parent), str(sb.HOME / '.local'), str(sb.HOME / '.claude')):
            with self.assertRaises(sb.SandboxError):
                sb.validate_grants([p])
        fifo = self.root / 'fifo'; os.mkfifo(fifo)
        with self.assertRaises(sb.SandboxError):
            sb.validate_grants([self.root])

    def test_claude_handoff_restricts_target_and_role(self):
        for role, target in [('tests', sb.CLAUDE_RUNTIME), ('implementer', '/tmp/fake')]:
            with self.assertRaises(sb.SandboxError):
                sb.wrap([target], role=role, cwd=self.root, sandbox_root=self.root, claude_auth=True)

    def run_contract(self, code, timeout=5, on_spawn=None):
        # TOKEN_GATE runs directly here solely to test owned stream framing and
        # exec/prompt behavior. This is NOT a fake bubblewrap acceptance test.
        command = (sys.executable, '-I', '-c', sb.TOKEN_GATE,
                   sys.executable, '-I', '-c', code)
        launch = sb.Launch(command, True)
        secret = 'dummy-secret-do-not-serialize'
        with mock.patch.object(sb, 'BWRAP', sys.executable), mock.patch.object(sb, 'claude_access_token', return_value=(secret, 3600)), mock.patch.object(ag.subprocess, 'Popen', wraps=subprocess.Popen) as popen:
            result = ag.run_process(launch, self.root, 'fixture prompt', timeout,
                                    self.root / 'out', self.root / 'err', on_spawn=on_spawn)
            self.assertNotIn(secret, repr(popen.call_args))
        self.assertNotIn(secret, repr(result))
        for p in self.root.rglob('*'):
            if p.is_file():
                self.assertNotIn(secret.encode(), p.read_bytes())
        return result

    def test_functional_scripted_agent_stream_and_prompt_contract(self):
        code = "import os,sys; t=os.environ.pop('CLAUDE_CODE_OAUTH_TOKEN'); assert len(t)==33; assert sys.stdin.read()=='fixture prompt'; print('contract-ok')"
        # Compare length without printing/serializing the dummy credential.
        code = code.replace('==33', "==%d" % len('dummy-secret-do-not-serialize'))
        result = self.run_contract(code)
        self.assertEqual(result['exit'], 0)
        self.assertEqual((self.root / 'out').read_text(), 'contract-ok\n')

    def test_timeout_closes_owned_stream_and_process(self):
        before = set(os.listdir('/proc/self/fd'))
        result = self.run_contract('import time; time.sleep(20)', timeout=1)
        self.assertTrue(result['timed_out'])
        self.assertEqual(before, set(os.listdir('/proc/self/fd')))

    def test_identity_record_error_closes_stream_without_agent_exec(self):
        marker = self.root / 'executed'
        before = set(os.listdir('/proc/self/fd'))
        def reject(identity):
            raise RuntimeError('durable write failed')
        with self.assertRaisesRegex(RuntimeError, 'durable write failed'):
            self.run_contract('from pathlib import Path; Path(%r).touch()' % str(marker), on_spawn=reject)
        self.assertFalse(marker.exists())
        self.assertEqual(before, set(os.listdir('/proc/self/fd')))

    def test_bad_frame_refuses_without_echo(self):
        p = subprocess.run([sys.executable, '-I', '-c', sb.TOKEN_GATE, '/bin/true'],
                           input=b'\xff\xffdummy-secret', capture_output=True)
        self.assertEqual(p.returncode, 126)
        self.assertEqual(p.stderr, b'duo-sandbox: credential handoff failed\n')

    def test_spawn_error_closes_gate_fds(self):
        before = set(os.listdir('/proc/self/fd'))
        with mock.patch.object(ag.subprocess, 'Popen', side_effect=OSError('fixture spawn denial')):
            result = ag.run_process(['/bin/true'], self.root, '', 1, self.root / 'out', self.root / 'err')
        self.assertEqual(result['exit'], 127)
        self.assertEqual(before, set(os.listdir('/proc/self/fd')))

    def test_interrupt_closes_stream_and_never_releases_agent(self):
        before = set(os.listdir('/proc/self/fd'))
        ag.INTERRUPT.set()
        try:
            with self.assertRaises(ag.Interrupted):
                self.run_contract('import time; time.sleep(20)')
        finally:
            ag.INTERRUPT.clear()
        self.assertEqual(before, set(os.listdir('/proc/self/fd')))

    def test_secret_launch_cannot_be_used_as_host_exec(self):
        with mock.patch.object(sb, 'claude_access_token') as token:
            with self.assertRaises(sb.SandboxError):
                ag.run_process(sb.Launch(('/tmp/untrusted',), True), self.root, '', 5,
                               self.root / 'out', self.root / 'err')
            token.assert_not_called()

    def test_invalid_token_refuses_before_spawn_without_value_in_exception(self):
        for value, lifetime in [('dummy-secret\n', 3600), ('dummy-secret', 1), ('dummy-secret', float('nan'))]:
            with mock.patch.object(sb, 'claude_access_token', return_value=(value, lifetime)), mock.patch.object(ag.subprocess, 'Popen') as spawn:
                with self.assertRaises(sb.SandboxError) as cm:
                    ag.run_process(sb.Launch((sb.BWRAP,), True), self.root, '', 5,
                                   self.root / 'out', self.root / 'err')
                spawn.assert_not_called()
                self.assertNotIn(value, str(cm.exception))

    def test_probe_and_final_view_for_test_role_are_consistent(self):
        ready = r.Result(r.Status.READY, 'tests', (), 0, '', '', {})
        with mock.patch.object(sb, 'runtime_root', return_value=Path('/curated-runtime')), mock.patch.object(r, 'check', return_value=ready) as probe:
            command = sb.wrap(['/bin/true'], role='tests', cwd=self.root,
                              sandbox_root=self.root / 'sandbox', rw=[self.root],
                              env={'PYTHONDONTWRITEBYTECODE': '1'})
        self.assertIn('--unshare-net', command)
        self.assertIn('--unshare-net', probe.call_args.args[0])
        self.assertNotIn(sb.NETGATE, command)

    def test_host_view_never_mounts_host_root_home_or_local(self):
        with mock.patch.object(sb, 'RUNTIME_ROOT', self.root / 'absent'):
            view = sb.runtime_mounts()
        sources = [view[i + 1] for i, a in enumerate(view) if a == '--ro-bind']
        self.assertIn('/usr', sources)
        for src in sources:
            self.assertNotEqual(src, '/')
            self.assertFalse(Path(src).is_relative_to(sb.HOME), src)
            self.assertFalse(any(Path(src).is_relative_to(p) for p in ('/opt', '/var', '/srv', '/mnt', '/media', '/tmp')), src)
        dests = [view[i + 2] for i, a in enumerate(view) if a == '--ro-bind']
        self.assertNotIn('/etc', dests)                       # an allowlist, never /etc wholesale
        self.assertFalse([d for d in dests if d.startswith('/etc/ssl/private')])

    def test_wrapped_root_is_remounted_read_only_after_all_mounts(self):
        command = self.wrap()
        i = command.index('--remount-ro')
        self.assertEqual(command[i + 1], '/')
        self.assertGreater(i, max(j for j, a in enumerate(command) if a in ('--bind', '--ro-bind')))

    def test_fixture_plan_only_for_agents_and_never_with_credentials(self):
        plan = str(self.root / 'plan.json')
        self.assertEqual(sb.metadata_env({**self.env, 'DUO_MOCK_PLAN': plan}, role='implementer', cwd=self.root)['DUO_MOCK_PLAN'], plan)
        for env, role in [({'DUO_MOCK_PLAN': plan}, 'tests'), ({**self.env, 'DUO_MOCK_PLAN': 'rel/plan'}, 'implementer'),
                          ({'DUO_MOCK_PLAN': plan, 'PYTHONDONTWRITEBYTECODE': '1'}, 'implementer')]:
            with self.subTest(role=role), self.assertRaises(sb.SandboxError):
                sb.metadata_env(env, role=role, cwd=self.root)
        with self.assertRaises(sb.SandboxError):
            sb.wrap([sb.CLAUDE_RUNTIME], role='implementer', cwd=self.root, sandbox_root=self.root,
                    env={**self.env, 'DUO_MOCK_PLAN': plan}, claude_auth=True)

    def codex_auth(self, payload):
        claims = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip('=')
        home = self.root / 'fakehome'
        (home / '.codex').mkdir(parents=True, exist_ok=True)
        (home / '.codex/auth.json').write_text(json.dumps({'OPENAI_API_KEY': None, 'tokens': {
            'id_token': 'h.id.s', 'access_token': f'h.{claims}.s', 'refresh_token': 'dummy-refresh-do-not-forward',
            'account_id': 'acct'}}))
        return home

    def test_codex_document_drops_refresh_token_and_bounds_lifetime(self):
        home = self.codex_auth({'exp': int(time.time()) + 7200})
        with mock.patch.object(sb, 'HOME', home):
            doc, lifetime = sb.codex_auth_document()
        self.assertNotIn(b'dummy-refresh-do-not-forward', doc)
        self.assertEqual(json.loads(doc)['tokens']['refresh_token'], '')
        self.assertTrue(7000 < lifetime <= 7200)
        for bad in ({}, {'exp': 'soon'}):
            with mock.patch.object(sb, 'HOME', self.codex_auth(bad)):
                self.assertEqual(sb.codex_auth_document(), (None, None))
        auth = json.loads((home / '.codex/auth.json').read_text()); auth['OPENAI_API_KEY'] = 'sk-dummy'
        (home / '.codex/auth.json').write_text(json.dumps(auth))
        with mock.patch.object(sb, 'HOME', home):
            self.assertEqual(sb.codex_auth_document(), (None, None))  # paid API-key mode never forwarded

    def test_codex_gate_installs_document_once_and_refuses_refresh_tokens(self):
        target = self.root / 'codex-home'
        probe = "import os,sys; print(os.environ['CODEX_HOME']); print(oct(os.stat(os.environ['CODEX_HOME']+'/auth.json').st_mode & 0o777)); print(sys.stdin.read())"
        good = json.dumps({'tokens': {'access_token': 'a', 'refresh_token': ''}}).encode()
        p = subprocess.run([sys.executable, '-I', '-c', sb.CODEX_GATE, str(target), sys.executable, '-I', '-c', probe],
                           input=len(good).to_bytes(2, 'big') + good + b'prompt', capture_output=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.decode().split('\n')[:3], [str(target), '0o600', 'prompt'])
        bad = json.dumps({'tokens': {'access_token': 'a', 'refresh_token': 'dummy-refresh'}}).encode()
        for frame, home in [(len(bad).to_bytes(2, 'big') + bad, self.root / 'h2'),
                            (len(good).to_bytes(2, 'big') + good, target)]:   # second write to an existing home refuses
            p = subprocess.run([sys.executable, '-I', '-c', sb.CODEX_GATE, str(home), '/bin/true'], input=frame, capture_output=True)
            self.assertEqual(p.returncode, 126)
            self.assertEqual(p.stderr, b'duo-sandbox: credential handoff failed\n')
        self.assertFalse((self.root / 'h2').exists())

    def test_codex_reviewer_plan_is_read_only_gated_and_tokenless(self):
        ws = self.root / 'review'; ws.mkdir()
        out = self.root / 'out'; out.mkdir()
        env = {'DUO_ROLE': 'reviewer', 'DUO_ROUND': '1', 'DUO_WORKSPACE': str(ws), 'DUO_LAST_MESSAGE': str(out / 'last')}
        ready = r.Result(r.Status.READY, sb.REVIEW_ROLE, (), 0, '', '', {})
        with mock.patch.object(sb, 'runtime_root', return_value=self.root), mock.patch.object(r, 'check', return_value=ready) as probe, \
                mock.patch.object(sb, 'codex_auth_document') as creds:
            (self.root / sb.CODEX_RUNTIME.lstrip('/')).parent.mkdir(parents=True)
            (self.root / sb.CODEX_RUNTIME.lstrip('/')).touch()
            launch = sb.wrap([sb.CODEX_RUNTIME, 'exec', '-s', 'read-only', '-'], role=sb.REVIEW_ROLE, cwd=ws,
                             sandbox_root=self.root / 'sandbox', rw=[out], ro=[ws], env=env, codex_auth=True)
            creds.assert_not_called()
        self.assertIsInstance(launch, sb.Launch)
        self.assertTrue(launch.codex_auth and not launch.claude_auth)
        a = launch.argv
        self.assertIn(['--ro-bind', str(ws), str(ws)], [list(a[i:i + 3]) for i in range(len(a))])
        self.assertNotIn(['--bind', str(ws), str(ws)], [list(a[i:i + 3]) for i in range(len(a))])
        self.assertLess(a.index(sb.NETGATE), a.index(sb.CODEX_GATE))
        self.assertEqual(a[a.index(sb.CODEX_GATE) + 1], sb.CODEX_HOME)
        self.assertTrue(sb.CODEX_HOME.startswith('/run/'))
        self.assertEqual(probe.call_args.kwargs['role'], sb.REVIEW_ROLE)
        for wrong in (dict(role='implementer'), dict(role='reviewer'), dict(network=False)):
            with self.subTest(**wrong), self.assertRaises(sb.SandboxError):
                sb.wrap([sb.CODEX_RUNTIME], **{'role': sb.REVIEW_ROLE, 'cwd': ws, 'sandbox_root': self.root, 'codex_auth': True, **wrong})

    def test_codex_launch_frame_never_serialized(self):
        doc = json.dumps({'tokens': {'access_token': 'dummy-codex-access', 'refresh_token': ''}}).encode()
        # Compare a length so the probe's own argv never carries the dummy credential.
        code = ("import os,json; d=json.load(open(os.environ['CODEX_HOME']+'/auth.json')); "
                "assert len(d['tokens']['access_token'])==%d; print('codex-ok')" % len('dummy-codex-access'))
        launch = sb.Launch((sys.executable, '-I', '-c', sb.CODEX_GATE, str(self.root / 'ch'), sys.executable, '-I', '-c', code), codex_auth=True)
        with mock.patch.object(sb, 'BWRAP', sys.executable), mock.patch.object(sb, 'codex_auth_document', return_value=(doc, 3600)), \
                mock.patch.object(ag.subprocess, 'Popen', wraps=subprocess.Popen) as popen:
            result = ag.run_process(launch, self.root, 'review prompt', 5, self.root / 'out', self.root / 'err')
            self.assertNotIn('dummy-codex-access', repr(popen.call_args))
        self.assertEqual(result['exit'], 0, (self.root / 'err').read_text())
        self.assertEqual((self.root / 'out').read_text(), 'codex-ok\n')
        self.assertNotIn('dummy-codex-access', repr(result))
        for bad in [(None, None), (doc, 10), (b'\n' + doc, 3600)]:
            with mock.patch.object(sb, 'codex_auth_document', return_value=bad), mock.patch.object(ag.subprocess, 'Popen') as spawn:
                with self.assertRaises(sb.SandboxError):
                    ag.run_process(sb.Launch((sb.BWRAP,), codex_auth=True), self.root, '', 5, self.root / 'o', self.root / 'e')
                spawn.assert_not_called()

    def test_supervisor_routes_sandboxed_reviewer_read_only(self):
        from tools.duo import supervisor as sv
        runner = sv.Runner.__new__(sv.Runner)
        runner.spec = {'sandbox': True, 'retries': 0, 'sandbox_rw': [], 'sandbox_ro': []}
        runner.step_timeout = mock.Mock(return_value=60)
        def owned(argv, cwd, stdin, timeout, out, err, env, **tag):
            Path(out).write_text(''); Path(err).write_text('fixture failure')
            return {'exit': 1, 'timed_out': False, 'duration_s': 0}
        runner.run_owned = mock.Mock(side_effect=owned)
        runner.job = mock.Mock(root=self.root)
        runner.job.round_dir.return_value = self.root
        runner.save = mock.Mock()
        ws = self.root / 'review'; ws.mkdir()
        agent = ag.Agent({'argv': ['/usr/bin/python3', 'mock.py']})
        with mock.patch.dict(os.environ, {'DUO_MOCK_PLAN': str(self.root / 'plan.json')}), \
                mock.patch.object(sb, 'runtime_mounts', return_value=[]), \
                mock.patch.object(sb, 'wrap', return_value=['bwrap-plan']) as wrap:
            with self.assertRaises(sv.Stop):
                runner.call_agent(agent, 'reviewer', 1, 'review', 'prompt', ws, 1)
        kw = wrap.call_args.kwargs
        self.assertEqual(kw['role'], sb.REVIEW_ROLE)
        self.assertIn(ws, kw['ro'])
        self.assertNotIn(ws, kw['rw'])
        self.assertFalse(kw['network'])
        self.assertFalse(kw['codex_auth'])
        self.assertEqual(kw['env']['DUO_MOCK_PLAN'], str(self.root / 'plan.json'))
        self.assertEqual(runner.run_owned.call_args.args[0], ['bwrap-plan'])
        self.assertEqual(runner.run_owned.call_args.args[6], {})

    def test_ready_claude_plan_orders_network_gate_before_token_gate(self):
        (self.root / sb.CLAUDE_RUNTIME.lstrip('/')).parent.mkdir(parents=True)
        (self.root / sb.CLAUDE_RUNTIME.lstrip('/')).touch()
        ready = r.Result(r.Status.READY, 'implementer', (), 0, '', '', {})
        with mock.patch.object(sb, 'runtime_root', return_value=self.root), mock.patch.object(r, 'check', return_value=ready), mock.patch.object(sb, 'claude_access_token') as token:
            launch = sb.wrap([sb.CLAUDE_RUNTIME, '-p'], role='implementer', cwd=self.root,
                             sandbox_root=self.root / 'sandbox', rw=[self.root],
                             env=self.env, claude_auth=True)
            token.assert_not_called()
        self.assertIsInstance(launch, sb.Launch)
        self.assertLess(launch.argv.index(sb.NETGATE), launch.argv.index(sb.TOKEN_GATE))
        self.assertEqual(launch.argv[-2:], (sb.CLAUDE_RUNTIME, '-p'))
