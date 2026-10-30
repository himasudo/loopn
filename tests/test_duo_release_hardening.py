"""Offline regression tests; no namespaces, network, credentials or VM operations."""
from pathlib import Path
import tempfile
import unittest
from unittest import mock
from tools.duo import sandbox as sb, readiness as r, supervisor as sv
from validation.operator import controller as ctl


class SecretAndRoleContract(unittest.TestCase):
    def test_environment_secret_never_enters_launch_or_evidence(self):
        secret = 'dummy-' + 'oauth-secret-for-regression'
        ready = r.Result(r.Status.READY, 'implementer', (), 0, '', '', {})
        with tempfile.TemporaryDirectory() as d, mock.patch.object(r, 'check', return_value=ready) as check:
            with self.assertRaises(sb.SandboxError) as raised:
                sb.wrap(['agent'], role='implementer', cwd=d, sandbox_root=d,
                        env={'CLAUDE_CODE_OAUTH_TOKEN': secret})
            self.assertNotIn(secret, repr(check.call_args))
            self.assertNotIn(secret, str(raised.exception))
            self.assertNotIn(secret, repr(raised.exception.evidence))
            self.assertNotIn(secret, ''.join(p.read_text() for p in Path(d).rglob('*') if p.is_file()))
            self.assertIn('--clearenv', check.call_args.args[0])
            self.assertIn(sb.NETGATE, check.call_args.args[0])

    def test_claude_supervisor_blocks_before_credentials_or_process(self):
        runner = sv.Runner.__new__(sv.Runner)
        runner.spec = {'sandbox': True, 'retries': 0}
        runner.step_timeout = mock.Mock(return_value=60)
        runner.run_owned = mock.Mock()
        with tempfile.TemporaryDirectory() as d:
            runner.job = mock.Mock()
            runner.job.root = Path(d)
            runner.job.round_dir.return_value = Path(d)
            agent = mock.Mock(kind='claude')
            agent.research_notice.return_value = ''
            unsafe = sb.SandboxError('host system source is replaceable; launch refused')
            with mock.patch.object(sb, 'runtime_mounts', side_effect=unsafe), \
                    mock.patch.object(sb, 'claude_access_token') as creds, mock.patch.object(runner, 'ensure_claude_token', create=True) as refresh:
                with self.assertRaises(sb.SandboxError):
                    runner.call_agent(agent, 'implementer', 1, 'implement', 'prompt', d, 1)
                creds.assert_not_called()
                refresh.assert_not_called()
                runner.run_owned.assert_not_called()
                agent.argv.assert_not_called()
                runner.job.event.assert_not_called()

    def test_claude_reviewer_is_not_silently_launched_on_host(self):
        runner = sv.Runner.__new__(sv.Runner)
        runner.spec = {'sandbox': True, 'retries': 0}
        runner.step_timeout = mock.Mock(return_value=60)
        runner.run_owned = mock.Mock()
        with tempfile.TemporaryDirectory() as d:
            runner.job = mock.Mock(root=Path(d))
            runner.job.round_dir.return_value = Path(d)
            agent = mock.Mock(kind='claude')
            agent.research_notice.return_value = ''
            with self.assertRaisesRegex(sb.SandboxError, 'reviewer'):
                runner.call_agent(agent, 'reviewer', 1, 'review', 'prompt', d, 1)
            runner.run_owned.assert_not_called()
            agent.argv.assert_not_called()

    def test_reviewer_rejected_before_home_or_probe(self):
        with mock.patch.object(sb, 'prepare_home') as home, mock.patch.object(r, 'check') as check:
            with self.assertRaisesRegex(sb.SandboxError, 'reviewer'):
                sb.wrap(['codex'], role='reviewer', cwd='/', sandbox_root='/unused')
            home.assert_not_called()
            check.assert_not_called()
        with self.assertRaises(sb.SandboxError):
            sb.prepare_home('/unused', 'reviewer')


class OperatorCandidate(unittest.TestCase):
    def inventory(self):
        return {**{k: 'a' * 64 for k in ('independent_review_digest', 'vm_image_digest', 'kernel_digest', 'runtime_digest', 'policy_digest', 'controller_digest', 'test_oracle_digest')},
                'nics': [], 'host_shares': [], 'forwarded_sockets': [], 'guest_agents': [],
                'credential_free': True, 'hypervisor_network_disabled_before_candidate': True}

    def test_safe_plan_never_attests_acceptance(self):
        with tempfile.TemporaryDirectory() as d:
            p = ctl.plan(d, self.inventory())
            self.assertFalse(p['acceptance'])
            self.assertEqual(p['status'], 'NOT_READY')
            self.assertEqual(p['allowed_skips'], 0)
            self.assertEqual(p['environment']['LOOPN_DUO_REQUIRE_SANDBOX'], '1')
            self.assertIn('tests.test_duo_sandbox', p['commands'][0])

    def test_missing_pins_and_host_connections_fail_closed(self):
        with tempfile.TemporaryDirectory() as d:
            for key in self.inventory():
                inv = self.inventory(); del inv[key]
                with self.subTest(key=key), self.assertRaises(ValueError):
                    ctl.plan(d, inv)
            for key in ('nics', 'host_shares', 'forwarded_sockets', 'guest_agents'):
                inv = self.inventory(); inv[key] = ['unexpected']
                with self.subTest(key=key), self.assertRaises(ValueError):
                    ctl.plan(d, inv)

    def test_manifest_pins_modes_bytes_and_symlinks(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'file'; p.write_text('a')
            a = ctl.digest(ctl.manifest(d)); p.write_text('b')
            b = ctl.digest(ctl.manifest(d)); p.chmod(0o700)
            c = ctl.digest(ctl.manifest(d)); (Path(d) / 'link').symlink_to('/absent')
            self.assertEqual(len({a, b, c, ctl.digest(ctl.manifest(d))}), 4)
