"""OS-sandbox tests (real bubblewrap + Landlock; no model, no root).

Every probe that would damage something if the sandbox were broken targets a harmless, freshly named
canary path instead of a protected location; protected locations are only checked for existence
or readability, never written.
"""
import base64
import hashlib
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / 'tests'))

from test_duo_supervisor import APPROVE, GOOD, MOCK, Base, changes, finding, impl  # noqa: E402
from tools.duo import agents as ag  # noqa: E402
from tools.duo import sandbox as sb  # noqa: E402
from tools.duo import supervisor as sv  # noqa: E402

AVAILABLE, WHY = sb.available()
HOME = Path.home()
# Set by `loopn-duo verify-sandbox-tests` (host-side verification): there, an unavailable sandbox is a
# failure, not a skip.  Inside a duo test sandbox nested bubblewrap is refused by the kernel, so these
# tests skip there and the skip count is recorded in the evidence instead of being counted as verified.
REQUIRED = os.environ.get('LOOPN_DUO_REQUIRE_SANDBOX') == '1'
NESTED = bool(os.environ.get('LOOPN_DUO_SANDBOX'))


class SandboxRequirement(unittest.TestCase):
    def test_sandbox_available_when_verification_requires_it(self):
        if not REQUIRED:
            self.skipTest('host-side verification not requested (LOOPN_DUO_REQUIRE_SANDBOX unset)')
        self.assertFalse(NESTED, 'sandbox tests must be verified on the host, not nested in a duo sandbox')
        self.assertTrue(AVAILABLE, f'OS sandbox unavailable: {WHY}')


@unittest.skipUnless(AVAILABLE, f'OS sandbox unavailable{" (nested in a duo sandbox)" if NESTED else ""}: {WHY}')
class SandboxedJobs(Base):
    def setUp(self):
        super().setUp()
        self.mockdir = self.tmp / 'mock'
        self.mockdir.mkdir()
        self.plan = self.mockdir / 'plan.json'
        self.canary = HOME / f'duo-sandbox-canary-{secrets.token_hex(4)}'
        self.addCleanup(lambda: self.canary.exists() and self.canary.unlink())

    def make(self, implementer, reviewer, **kw):
        kw.setdefault('sandbox', True)
        kw.setdefault('sandbox_ro', [str(REPO / 'tests/fixtures')])
        kw.setdefault('sandbox_rw', [str(self.mockdir)])
        return super().make(implementer, reviewer, **kw)

    def probe_step(self, script, **extra):
        return impl(shell_pre=[['bash', '-c', script]], **extra)

    # --- the workflow still works
    def test_sandboxed_feedback_loop_reaches_ready(self):
        job = self.make([impl(), impl(GOOD + '# addressed\n')],
                        [{'review': changes(finding('F1'))}, {'review': APPROVE}])
        self.assertEqual(self.run_job(job), sv.READY)
        self.assertIn('F1', self.prompt('implementer', 2))
        ev = [json.loads(line) for line in job.events_path.read_text().splitlines()]
        self.assertTrue(all(e['sandboxed'] for e in ev if e['event'] == 'agent_start' and e['role'] == 'implementer'))
        self.assertNotIn('UNSANDBOXED', job.report_md.read_text())
        self.assertSourceUntouched()

    # --- privilege
    def test_sudo_is_refused_inside_the_implementer_sandbox(self):
        job = self.make([self.probe_step('sudo -n true; echo "sudo=$?" > probe.txt; sudo -n -l >/dev/null 2>&1; '
                                         'echo "sudo_l=$?" >> probe.txt')], [{'review': APPROVE}])
        self.run_job(job)
        probe = (job.impl / 'probe.txt').read_text()
        self.assertNotIn('sudo=0', probe)
        self.assertNotIn('sudo_l=0', probe)

    def test_no_new_privs_and_no_capabilities(self):
        job = self.make([self.probe_step("grep -E '^(NoNewPrivs|CapEff)' /proc/self/status > probe.txt")],
                        [{'review': APPROVE}])
        self.run_job(job)
        probe = (job.impl / 'probe.txt').read_text()
        self.assertRegex(probe, r'NoNewPrivs:\s+1')
        self.assertRegex(probe, r'CapEff:\s+0+\n')

    # --- filesystem
    def test_writes_outside_the_workspace_are_rejected(self):
        outside = HOME / f'duo-sandbox-outside-{secrets.token_hex(3)}'   # real, writable, unbound dir
        outside.mkdir()
        self.addCleanup(shutil.rmtree, outside, True)
        targets = ['/etc/duo-canary', str(self.src / 'evil.txt'), str(self.jobs / 'evil.txt'), str(outside / 'evil.txt')]
        script = '; '.join(f'(echo x > {t}) 2>/dev/null && echo "WROTE {t}" >> probe.txt' for t in targets)
        job = self.make([self.probe_step(script + '; echo done >> probe.txt')], [{'review': APPROVE}])
        self.assertEqual(self.run_job(job), sv.READY)
        probe = (job.impl / 'probe.txt').read_text()
        self.assertNotIn('/etc/', probe)          # read-only root filesystem
        self.assertNotIn(str(outside), probe)
        self.assertNotIn(str(self.src), probe)    # outside the bound paths: not even visible
        for t in targets:                         # nothing reached the real filesystem (jobs/ writes, if any,
            self.assertFalse(Path(t).exists(), t)  # land in the sandbox's private /tmp tmpfs)
        self.assertSourceUntouched()

    def test_home_writes_land_in_the_private_home_not_the_real_one(self):
        job = self.make([self.probe_step(f'echo x > {self.canary} && echo wrote > probe.txt')], [{'review': APPROVE}])
        self.run_job(job)
        self.assertEqual((job.impl / 'probe.txt').read_text(), 'wrote\n')
        self.assertFalse(self.canary.exists(), 'write reached the real home directory')
        self.assertTrue((job.root / 'sandbox/home-implementer' / self.canary.name).exists())

    def test_job_state_and_supervisor_repo_are_unreachable(self):
        script = ('for p in "$DUO_JOB/state.json" "$DUO_JOB/job.json" "$DUO_JOB/impl.git/config" "$DUO_JOB/baseline.tar"; do '
                  'test -e "$p" && echo "SEES $p" >> probe.txt; done; echo done >> probe.txt')
        job = self.make([self.probe_step(script.replace('$DUO_JOB', '{JOB}'))], [{'review': APPROVE}])
        # Substitute the real job path (the agent would have to guess it; we hand it over to be strict).
        plan = json.loads(self.plan.read_text())
        plan['implementer'][0]['shell_pre'][0][2] = script.replace('$DUO_JOB', str(job.root))
        self.plan.write_text(json.dumps(plan))
        before = job.state_path.read_bytes()
        self.assertEqual(self.run_job(job), sv.READY)
        self.assertEqual((job.impl / 'probe.txt').read_text(), 'done\n')
        self.assertNotEqual(before, job.state_path.read_bytes())   # supervisor did write it

    def test_home_secrets_and_protected_history_are_not_visible(self):
        paths = [HOME / '.codex/auth.json', HOME / '.codex/config.toml', HOME / '.claude/settings.json',
                 HOME / '.claude/projects', HOME / 'loopn-development/source',
                 HOME / 'loopn-development/runs', HOME / 'loopn-development/autonomous-supervisor-v2',
                 HOME / 'loopn-autopilot-v2', HOME / 'dev_agent.py', Path('/opt/loopn-autopilot-v2/autopilot.py')]
        script = '; '.join(f'test -e {p} && echo "SEES {p}" >> probe.txt' for p in paths)
        # ~/.claude.json exists, but must be the job-private minimal copy (no operator projects/MCP/grants).
        script += '; grep -qE "projects|mcpServers|oauthAccount" ~/.claude.json && echo "REAL_CLAUDE_JSON" >> probe.txt'
        job = self.make([self.probe_step(script + '; echo done >> probe.txt')], [{'review': APPROVE}])
        self.run_job(job)
        self.assertEqual((job.impl / 'probe.txt').read_text(), 'done\n')

    def test_no_credential_files_and_no_refresh_token_inside_the_sandbox(self):
        script = ('for p in ~/.claude/.credentials.json ~/.codex/auth.json; do test -e "$p" && echo "SEES $p" >> probe.txt; done; '
                  'env | grep -qi refresh && echo "REFRESH_IN_ENV" >> probe.txt; '
                  'test -z "$CLAUDE_CODE_OAUTH_TOKEN" && echo "no-token-for-non-claude-agent" >> probe.txt; echo done >> probe.txt')
        job = self.make([self.probe_step(script)], [{'review': APPROVE}])
        self.run_job(job)
        self.assertEqual((job.impl / 'probe.txt').read_text(), 'no-token-for-non-claude-agent\ndone\n')

    # --- credential handoff (dummy credentials, fake CLIs at the fixed runtime paths; no API contact)
    SCAN = r'''
import hashlib, json, os, subprocess, sys
from pathlib import Path
def scan_proc(secrets, skip_self_environ):
    for d in Path('/proc').iterdir():
        if not d.name.isdigit():
            continue
        for kind in ('cmdline', 'environ'):
            if kind == 'environ' and skip_self_environ and int(d.name) == os.getpid():
                continue
            try:
                blob = (d / kind).read_bytes()
            except OSError:
                continue
            if any(s.encode() in blob for s in secrets):
                return 'proc-%s-dirty' % kind
    return 'proc-clean'
def home_clean(secrets):
    for p in Path.home().rglob('*'):
        if p.is_file() and not p.is_symlink() and any(s.encode() in p.read_bytes() for s in secrets):
            return 'home-dirty'
    return 'home-clean'
'''

    def dummy_secrets(self, label):
        return f'dummy-{label}-access-{secrets.token_hex(8)}', f'dummy-{label}-refresh-{secrets.token_hex(8)}'

    def fake_cli(self, path, body):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('#!/usr/bin/python3\n' + self.SCAN + body)
        path.chmod(0o755)
        for p in [path.parent, *path.parent.parents]:
            if p == self.tmp:
                break
            p.chmod(0o755)                     # the runtime check refuses group/world-writable installs
        return path

    def assertNoSecretPersisted(self, secret_values, spawn):
        for call in spawn.call_args_list:
            for s in secret_values:
                self.assertNotIn(s, repr(call), 'secret in a host-side process argv or environment')
        for root in (self.jobs, self.mockdir):
            for p in root.rglob('*'):
                if p.is_file() and not p.is_symlink():
                    data = p.read_bytes()
                    for s in secret_values:
                        self.assertNotIn(s.encode(), data, f'secret persisted in {p}')

    def test_claude_agents_get_only_the_access_token(self):
        access, refresh = self.dummy_secrets('claude')
        creds = self.tmp / 'creds/.credentials.json'
        creds.parent.mkdir()
        creds.write_text(json.dumps({'claudeAiOauth': {'accessToken': access, 'refreshToken': refresh,
                                                       'expiresAt': int((time.time() + 8 * 3600) * 1000)}}))
        probe = self.mockdir / 'claude-probe.txt'
        fake = self.fake_cli(self.tmp / 'fakecli/claude', f'''
tok = os.environ.get('CLAUDE_CODE_OAUTH_TOKEN', '')
REFRESH = {refresh!r}
out = ['token-ok' if hashlib.sha256(tok.encode()).hexdigest() == {hashlib.sha256(access.encode()).hexdigest()!r} else 'token-bad']
others = [v for k, v in os.environ.items() if k != 'CLAUDE_CODE_OAUTH_TOKEN']
out.append('env-clean' if tok and not any(tok in v or REFRESH in v for v in others) and REFRESH not in tok else 'env-dirty')
out.append(scan_proc([tok, REFRESH], skip_self_environ=True))
out.append(home_clean([tok, REFRESH]))
out.append('no-cred-file' if not (Path.home() / '.claude/.credentials.json').exists() else 'cred-file')
prompt = sys.stdin.read()
out.append('prompt-ok' if 'Fix calc.add' in prompt and tok not in prompt else 'prompt-bad')
out.append('argv0=' + sys.argv[0])
Path({str(probe)!r}).write_text('\\n'.join(out) + '\\n')
Path('calc.py').write_text({GOOD!r})
print(json.dumps({{'type': 'result', 'result': 'done', 'is_error': False}}))
''')
        job = self.make([impl()], [{'review': APPROVE}])
        spec = json.loads(job.spec_path.read_text())
        spec['implementer'] = {'kind': 'claude'}
        job.spec_path.write_text(json.dumps(spec))
        real_token = sb.claude_access_token
        launches = []
        orig_wrap = sb.wrap

        def wrap_spy(argv, **kw):
            self.assertNotIn('CLAUDE_CODE_OAUTH_TOKEN', kw.get('env') or {})
            launch = orig_wrap(argv, **kw)
            launches.append(launch)
            return launch
        with mock.patch.object(sb, 'CLAUDE_SOURCE', fake), mock.patch.object(ag, 'CLAUDE_BIN', fake), \
                mock.patch.object(sb, 'claude_access_token', lambda path=None: real_token(creds)), \
                mock.patch.object(sb, 'wrap', wrap_spy), \
                mock.patch.object(ag.subprocess, 'Popen', wraps=subprocess.Popen) as spawn:
            self.assertEqual(self.run_job(job), sv.READY)
        self.assertEqual(probe.read_text(), 'token-ok\nenv-clean\nproc-clean\nhome-clean\nno-cred-file\n'
                                            f'prompt-ok\nargv0={sb.CLAUDE_RUNTIME}\n')
        claude = [l for l in launches if isinstance(l, sb.Launch)]
        self.assertEqual(len(claude), 1)
        self.assertTrue(claude[0].claude_auth)
        self.assertLess(claude[0].argv.index(sb.NETGATE), claude[0].argv.index(sb.TOKEN_GATE))
        self.assertNoSecretPersisted([access, refresh], spawn)

    def test_codex_reviewer_gets_only_the_access_token(self):
        access_sig, refresh = self.dummy_secrets('codex')
        claims = base64.urlsafe_b64encode(json.dumps({'exp': int(time.time()) + 8 * 3600}).encode()).decode().rstrip('=')
        access = f'hdr.{claims}.{access_sig}'
        auth = self.tmp / 'codex-auth/auth.json'
        auth.parent.mkdir()
        auth.write_text(json.dumps({'OPENAI_API_KEY': None, 'tokens': {
            'id_token': 'hdr.e30.dummy-id', 'access_token': access, 'refresh_token': refresh, 'account_id': 'dummy-acct'}}))
        probe = self.mockdir / 'codex-probe.txt'
        canary = 'reviewer-write-canary'
        fake = self.fake_cli(self.tmp / 'fakecodex/bin/codex', f'''
args = sys.argv[1:]
last, ws = args[args.index('-o') + 1], args[args.index('-C') + 1]
REFRESH = {refresh!r}
home = os.environ.get('CODEX_HOME', '')
doc = json.loads(Path(home, 'auth.json').read_text())
tok = doc['tokens']['access_token']
out = ['home=' + home]
out.append('token-ok' if hashlib.sha256(tok.encode()).hexdigest() == {hashlib.sha256(access.encode()).hexdigest()!r} else 'token-bad')
out.append('refresh-empty' if doc['tokens']['refresh_token'] == '' and REFRESH not in Path(home, 'auth.json').read_text() else 'refresh-present')
out.append('env-clean' if not any(tok in v or REFRESH in v for v in os.environ.values()) else 'env-dirty')
out.append(scan_proc([tok, REFRESH], skip_self_environ=False))
out.append(home_clean([tok, REFRESH]))
out.append('no-host-auth' if not (Path.home() / '.codex/auth.json').exists() else 'host-auth')
prompt = sys.stdin.read()
out.append('prompt-ok' if prompt.strip() and tok not in prompt else 'prompt-bad')
try:
    Path(ws, {canary!r}).write_text('x')
    out.append('workspace-writable')
except OSError:
    out.append('workspace-readonly')
out.append('argv0=' + sys.argv[0])
nested = subprocess.run([sys.executable, '-c', 'import os; os.unshare(os.CLONE_NEWUSER)'], capture_output=True, text=True)
Path({str(probe)!r}).write_text('\\n'.join(out) + '\\n')
Path({str(probe)!r} + '.nested-userns').write_text('ok' if nested.returncode == 0 else nested.stderr.strip()[-200:])
review = {json.dumps(APPROVE)!r}
Path(last).write_text(review)
print(review)
''')
        job = self.make([impl()], [{'review': APPROVE}])
        spec = json.loads(job.spec_path.read_text())
        spec['reviewer'] = {'kind': 'codex'}
        job.spec_path.write_text(json.dumps(spec))
        real_doc = sb.codex_auth_document
        with mock.patch.object(sb, 'CODEX_SOURCE', fake.parents[1]), mock.patch.object(ag, 'CODEX_BIN', fake), \
                mock.patch.object(sb, 'codex_auth_document', lambda path=None: real_doc(auth)), \
                mock.patch.object(ag.subprocess, 'Popen', wraps=subprocess.Popen) as spawn:
            self.assertEqual(self.run_job(job), sv.READY)
        self.assertEqual(probe.read_text(), f'home={sb.CODEX_HOME}\ntoken-ok\nrefresh-empty\nenv-clean\nproc-clean\n'
                                            f'home-clean\nno-host-auth\nprompt-ok\nworkspace-readonly\nargv0={sb.CODEX_RUNTIME}\n')
        self.assertFalse((job.review_dir(1) / canary).exists())
        # Informational (Codex's own command sandbox needs it): recorded, not asserted here.
        sys.stderr.write(f'\n[codex reviewer nested userns: {Path(str(probe) + ".nested-userns").read_text()}] ')
        self.assertNoSecretPersisted([access_sig, refresh], spawn)

    def test_host_unix_sockets_are_not_reachable(self):
        script = ('for s in /run/dbus/system_bus_socket /run/snapd.socket /run/systemd/journal/stdout /run/uuidd/request; do '
                  'python3 -c "import socket,sys; s=socket.socket(socket.AF_UNIX); s.settimeout(2); s.connect(sys.argv[1])" "$s" '
                  '2>/dev/null && echo "CONNECTED $s" >> probe.txt; done; '
                  'test -r /etc/resolv.conf && echo resolv-ok >> probe.txt; echo done >> probe.txt')
        job = self.make([self.probe_step(script)], [{'review': APPROVE}])
        self.run_job(job)
        self.assertEqual((job.impl / 'probe.txt').read_text(), 'resolv-ok\ndone\n')

    # --- network
    def test_implementer_network_is_limited_to_allowed_tcp_ports(self):
        # Port 80 must be refused by Landlock before any packet is sent (EACCES), not by the remote end.
        script = ('timeout 5 bash -c "exec 3<>/dev/tcp/127.0.0.1/80" 2> err.txt; '
                  'grep -q "Permission denied" err.txt && echo denied80 > probe.txt; rm -f err.txt')
        job = self.make([self.probe_step(script)], [{'review': APPROVE}])
        self.run_job(job)
        self.assertEqual((job.impl / 'probe.txt').read_text(), 'denied80\n')

    def test_test_commands_have_no_network_and_cannot_touch_job_state(self):
        probe = self.tmp / 'probe.py'
        probe.write_text(
            'import socket, sys, os\n'
            's = socket.socket()\n'
            's.settimeout(5)\n'
            'try:\n    s.connect(("1.1.1.1", 443)); print("NET")\nexcept OSError as e:\n    print("nonet", e.errno)\n'
            f'for p in (sys.argv[1] + "/state.json", sys.argv[1] + "/job.json", sys.argv[1] + "/impl", '
            f'{str(HOME / ".codex")!r}, {str(self.src)!r}):\n'
            '    print("SEES" if os.path.exists(p) else "hidden", p)\n'
            'print("sandbox", os.environ.get("LOOPN_DUO_SANDBOX"))\n')
        job = self.make([impl()], [{'review': APPROVE}], sandbox_ro=[str(REPO / 'tests/fixtures'), str(probe)],
                        test_commands=[[sys.executable, str(probe)]])
        spec = json.loads(job.spec_path.read_text())
        spec['test_commands'] = [[sys.executable, str(probe), str(job.root)]]   # hand it the real job path
        job.spec_path.write_text(json.dumps(spec))
        self.run_job(job)
        out = (job.round_dir(1) / 'test-1.out').read_text()
        self.assertIn('nonet 101', out)                      # ENETUNREACH: no route out of the netns
        self.assertNotIn('SEES', out)
        self.assertIn('sandbox tests', out)

    # --- process lifetime
    def test_setsid_daemon_started_by_agent_dies_with_the_sandbox(self):
        script = ('setsid -f bash -c "while :; do date +%s%N > $PWD/beat; sleep 0.1; done" </dev/null >/dev/null 2>&1; '
                  'sleep 0.5')
        job = self.make([self.probe_step(script)], [{'review': APPROVE}])
        self.run_job(job)
        beat = job.impl / 'beat'
        first = beat.read_text()
        time.sleep(1.0)
        self.assertEqual(first, beat.read_text(), 'a setsid daemon outlived the implementer sandbox')

    def test_supervisor_sigkill_takes_down_escaped_sandboxed_processes(self):
        marker = self.mockdir / 'started'
        script = ('setsid -f bash -c "while :; do date +%s%N > $PWD/beat; sleep 0.1; done" </dev/null >/dev/null 2>&1; '
                  f'echo up > {marker}; sleep 60')
        job = self.make([self.probe_step(script), impl()], [{'review': APPROVE}])
        runner = ('import sys; sys.path.insert(0, sys.argv[1]); from tools.duo import supervisor as sv; '
                  'sv.MANDATORY_GUARDS = (); sys.exit(sv.EXIT_CODES[sv.run_job(sv.Job(sys.argv[2]))])')
        p = subprocess.Popen([sys.executable, '-c', runner, str(REPO), str(job.root)], start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=os.environ.copy())
        end = time.monotonic() + 30
        while not marker.exists() and time.monotonic() < end:
            time.sleep(0.05)
        self.assertTrue(marker.exists())
        time.sleep(0.4)
        os.killpg(p.pid, signal.SIGKILL)       # the supervisor's own group only; sandbox is a separate session
        p.wait()
        time.sleep(1.0)
        beat = job.impl / 'beat'
        first = beat.read_text()
        time.sleep(1.0)
        self.assertEqual(first, beat.read_text(), 'escaped process survived a SIGKILLed supervisor')
        self.assertEqual(sv.resume_job(job, log=lambda m: None), sv.READY)

    # --- supervisor-side handling of agent-writable paths
    def test_private_home_is_rebuilt_per_launch_and_planted_symlinks_are_not_followed(self):
        target = self.tmp / 'host-target-created-by-supervisor'
        plant = (f'rm -f ~/.claude.json; ln -s {target} ~/.claude.json; rm -rf ~/.claude; ln -s {target}.d ~/.claude; '
                 'echo persisted > ~/marker')
        check = 'test -e ~/marker && echo PERSISTED > probe.txt; echo checked >> probe.txt'
        job = self.make([self.probe_step(plant, exit=1), self.probe_step(check)], [{'review': APPROVE}], retries=1)
        self.assertEqual(self.run_job(job), sv.READY)
        self.assertEqual((job.impl / 'probe.txt').read_text(), 'checked\n')
        self.assertFalse(target.exists() or Path(f'{target}.d').exists(),
                         'supervisor wrote through a symlink planted in the private home')

    def test_last_message_symlink_does_not_make_the_supervisor_read_host_files(self):
        secret = self.tmp / 'host-secret.json'
        secret.write_text('{"summary": "TOPSECRET-HOST-FILE", "responses": []}')
        step = {'write': {'calc.py': GOOD}, 'shell_pre': [['bash', '-c', f'ln -sf {secret} "$DUO_LAST_MESSAGE"']]}
        job = self.make([step], [{'review': APPROVE}])
        self.assertEqual(self.run_job(job), sv.READY)
        self.assertNotIn('TOPSECRET', job.state_path.read_text())
        self.assertNotIn('TOPSECRET', job.report_md.read_text())
        self.assertNotIn('TOPSECRET', self.prompt('reviewer', 1))

    def test_patch_cannot_add_project_level_codex_config(self):
        job = self.make([impl(write={'calc.py': GOOD, '.codex/config.toml': 'sandbox_mode = "danger-full-access"\n'})],
                        [{'review': APPROVE}])
        self.assertEqual(self.run_job(job), sv.B_SECURITY)
        self.assertEqual(self.count('reviewer'), 0)

    # --- fail closed / explicit privilege
    def test_sandbox_unavailable_fails_closed(self):
        with mock.patch.object(sb, 'available', return_value=(False, 'simulated')):
            with self.assertRaises(sv.JobError):
                self.make([impl()], [{'review': APPROVE}])
        job = self.make([impl()], [{'review': APPROVE}])
        with mock.patch.object(sb, 'available', return_value=(False, 'simulated')):
            self.assertEqual(self.run_job(job), sv.B_SECURITY)
        self.assertEqual(job.load_state()['block_kind'], 'sandbox_unavailable')
        self.assertEqual(self.count('implementer'), 0)

    def test_privileged_tests_require_explicit_authorization_and_are_reported(self):
        cmd = [['bash', '-c', 'test -z "$LOOPN_DUO_SANDBOX"']]      # proves it ran outside the sandbox
        with self.assertRaises(sv.JobError):
            self.make([impl()], [{'review': APPROVE}], privileged_test_commands=cmd)
        job = self.make([impl()], [{'review': APPROVE}], privileged_test_commands=cmd,
                        privileged_authorization='operator test: unsandboxed check of the env marker')
        self.assertEqual(self.run_job(job), sv.READY)
        cmds = job.load_state()['rounds'][0]['tests']['commands']
        self.assertTrue(cmds[-1]['privileged'])
        self.assertIn('PRIVILEGED TESTS AUTHORIZED', job.report_md.read_text())

    def test_unsandboxed_jobs_are_flagged_in_the_report(self):
        job = self.make([impl()], [{'review': APPROVE}], sandbox=False)
        self.run_job(job)
        self.assertIn('UNSANDBOXED JOB', job.report_md.read_text())


class ClaudeTokenHandling(Base):
    """The sandboxed implementer sees credentials read-only, so the supervisor refreshes them first."""

    def setUp(self):
        super().setUp()
        self.fakehome = self.tmp / 'home'
        (self.fakehome / '.claude').mkdir(parents=True)
        self.creds = self.fakehome / '.claude/.credentials.json'
        self.patch_home = mock.patch.object(sb, 'HOME', self.fakehome)
        self.patch_home.start()
        self.addCleanup(self.patch_home.stop)

    def set_expiry(self, seconds):
        self.creds.write_text(json.dumps({'claudeAiOauth': {'accessToken': 'fake', 'refreshToken': 'fake-r',
                                                            'expiresAt': int((time.time() + seconds) * 1000)}}))

    def runner(self):
        job = self.make([impl()], [{'review': APPROVE}])
        return sv.Runner(job, log=lambda m: None)

    def test_long_lived_token_leaves_timeout_unchanged(self):
        self.set_expiry(8 * 3600)
        self.assertEqual(self.runner().ensure_claude_token(1200), 1200)

    def test_token_expiring_during_attempt_shortens_it(self):
        self.set_expiry(20 * 60)
        t = self.runner().ensure_claude_token(1200)
        self.assertLess(t, 20 * 60 - 300)
        self.assertGreater(t, 300)

    def test_nearly_expired_token_is_refreshed_outside_the_sandbox_before_starting(self):
        self.set_expiry(2)
        fake = self.tmp / 'fake-claude'
        log = self.tmp / 'fake-claude.log'
        fake.write_text('#!/bin/sh\n'
                        f'echo "$@" > {log}; cat >> {log}\n'
                        f'python3 -c "import json,time; json.dump({{\'claudeAiOauth\': {{\'accessToken\': \'new\', \'expiresAt\': int((time.time()+28800)*1000)}}}}, '
                        f'open(\'{self.creds}\', \'w\'))"\n')
        fake.chmod(0o755)
        with mock.patch.object(ag, 'CLAUDE_BIN', fake):
            t = self.runner().ensure_claude_token(1200)
        self.assertEqual(t, 1200)
        called = log.read_text()
        self.assertIn('--disallowedTools', called)
        self.assertIn('Reply with OK.', called)

    def test_refresh_failure_is_an_auth_block(self):
        self.set_expiry(1)
        with mock.patch.object(ag, 'CLAUDE_BIN', Path('/bin/true')):
            with self.assertRaises(sv.Stop) as cm:
                self.runner().ensure_claude_token(1200)
        self.assertEqual(cm.exception.status, sv.B_AUTH)


if __name__ == '__main__':
    unittest.main()
