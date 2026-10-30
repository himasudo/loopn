"""Real Codex binary, real bubblewrap, no model and no credential: Codex's OWN command sandbox inside
Duo's read-only reviewer sandbox (the path that failed in the real-agent smoke test).

`codex sandbox --permission-profile :read-only --cd DIR -- CMD` runs a command under Codex's Linux sandbox without contacting any API.  It is
launched through the production path (wrap -> NETGATE -> CODEX_GATE with a dummy, refresh-free auth
document -> fixed Codex runtime).  These tests RECORD a blocker; they do not assert a fix:

* Ubuntu confines every child of /usr/bin/bwrap as `bwrap//&unpriv_bwrap` (`audit deny capability`),
  so Codex's default bubblewrap command sandbox cannot mount inside Duo's sandbox.
* Codex's only namespace-free alternative (`features.use_legacy_landlock`) refuses filesystem-restricted
  execution ("requires bubblewrap to isolate app-server sockets"), so read-only review commands
  cannot run there either.

If either assertion starts failing, the environment or Codex changed: re-evaluate the blocker in
agent-execution-evidence/REAL_AGENT_SMOKE_20261030.md.  Requires the installed Codex runtime.
"""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from tools.duo import agents as ag  # noqa: E402
from tools.duo import sandbox as sb  # noqa: E402

HAVE_CODEX = (Path(sb.CODEX_SOURCE) / 'bin/codex').is_file()
AVAILABLE, WHY = sb.available()
LEGACY_LANDLOCK = ('-c', 'features.use_legacy_landlock=true')
DOC = json.dumps({'OPENAI_API_KEY': None, 'tokens': {'id_token': 'h.e30.s', 'access_token': 'dummy-not-a-token',
                                                     'refresh_token': '', 'account_id': 'dummy'},
                  'last_refresh': '2026-10-30T00:00:00Z'}).encode()
SCRIPT = 'cat "$PWD/visible.txt" >/dev/null && echo inner-ran'


@unittest.skipUnless(HAVE_CODEX, f'installed Codex runtime not found at {sb.CODEX_SOURCE}')
@unittest.skipUnless(AVAILABLE, f'OS sandbox unavailable: {WHY}')
class CodexInnerSandboxBlocker(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='duo-codex-inner-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.ws = self.tmp / 'review'
        self.ws.mkdir()
        (self.ws / 'visible.txt').write_text('reviewed file\n')
        self.out = self.tmp / 'out'
        self.out.mkdir()

    def run_inner(self, extra=()):
        argv = [sb.CODEX_RUNTIME, *extra, 'sandbox', '--permission-profile', ':read-only', '--cd', str(self.ws),
                '--', '/bin/sh', '-c', SCRIPT]
        launch = sb.wrap(argv, role=sb.REVIEW_ROLE, cwd=self.ws, sandbox_root=self.tmp / 'sandbox',
                         rw=[self.out], ro=[self.ws], codex_auth=True)
        with mock.patch.object(sb, 'codex_auth_document', return_value=(DOC, 3600)):
            res = ag.run_process(launch, self.ws, '', 60, self.out / 'stdout', self.out / 'stderr')
        out, err = (self.out / 'stdout').read_text(), (self.out / 'stderr').read_text()
        self.assertNotIn('dummy-not-a-token', out + err)
        return res, out + err

    def test_default_nested_bwrap_sandbox_is_denied_by_the_apparmor_stack(self):
        res, text = self.run_inner()
        self.assertNotIn('inner-ran', text)
        self.assertIn('No permissions to create new namespace', text)

    def test_landlock_mode_refuses_filesystem_restricted_execution(self):
        res, text = self.run_inner(LEGACY_LANDLOCK)
        self.assertNotIn('inner-ran', text)
        self.assertNotEqual(res['exit'], 0)
        self.assertIn('filesystem-restricted execution requires bubblewrap', text)


if __name__ == '__main__':
    unittest.main()
