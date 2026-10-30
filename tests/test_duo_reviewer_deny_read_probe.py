"""Credential-free, model-free: a runner-written Codex permission profile denies Codex's TOOL COMMANDS read
access to CODEX_HOME (where the reviewer access token lives) -- race-free, unlike unlink-after-read.

Real Codex binary via `codex sandbox --permission-profile` (no API).  The control proves the denial comes
from the profile entry, not from something else.  Runs as the current uid outside any Duo sandbox.
"""
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from tools.duo import agents as ag  # noqa: E402
from tools.duo import reviewer_service as rs  # noqa: E402
from tools.duo import sandbox as sb  # noqa: E402

CODEX = Path(sb.CODEX_SOURCE) / 'bin/codex'
CONTROL = '[permissions.duo-review]\nextends = ":read-only"\n'


@unittest.skipUnless(CODEX.is_file(), 'installed Codex runtime not found')
class ReviewerProfileDeniesCodexHome(unittest.TestCase):
    def run_profile(self, config_text):
        tmp = Path(tempfile.mkdtemp(prefix='.duo-denyprobe-', dir=str(REPO)))
        self.addCleanup(shutil.rmtree, tmp, True)
        ws, chome = tmp / 'ws', tmp / 'codex-home'
        ws.mkdir(); chome.mkdir()
        (ws / 'visible.txt').write_text('x\n')
        (chome / 'auth.json').write_text('{"canary": "dummy"}\n')
        (chome / 'config.toml').write_text(config_text(chome) if callable(config_text) else config_text)
        script = (f'cat {ws}/visible.txt >/dev/null 2>&1 && echo ws-readable || echo ws-unreadable; '
                  '(echo x > written.txt) 2>/dev/null && echo ws-WRITABLE || echo ws-read-only; '
                  "/usr/bin/python3 -c \"import socket; s=socket.socket(); s.settimeout(3); s.connect(('1.1.1.1', 443))\" "
                  '>/dev/null 2>&1 && echo net-OPEN || echo net-denied; '
                  f'cat {chome}/auth.json >/dev/null 2>&1 && echo codex-home-READABLE || echo codex-home-denied; '
                  f'ls {chome} >/dev/null 2>&1 && echo codex-home-LISTABLE || echo codex-home-unlistable')
        env = {'HOME': str(tmp), 'CODEX_HOME': str(chome), 'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}
        res = ag.run_process([str(CODEX), 'sandbox', '--permission-profile', rs.CODEX_PROFILE, '--cd', str(ws), '--',
                              '/bin/sh', '-c', script], str(ws), '', 60, tmp / 'o', tmp / 'e', env=env)
        return res, (tmp / 'o').read_text().split(), (tmp / 'e').read_text()

    def test_control_profile_without_entry_can_read_codex_home(self):
        res, out, err = self.run_profile(CONTROL)
        self.assertEqual(out, ['ws-readable', 'ws-read-only', 'net-denied', 'codex-home-READABLE',
                               'codex-home-LISTABLE'], err[-800:])

    def test_runner_profile_denies_codex_home_and_stays_read_only_offline(self):
        res, out, err = self.run_profile(rs.codex_config_toml)
        self.assertEqual(out, ['ws-readable', 'ws-read-only', 'net-denied', 'codex-home-denied',
                               'codex-home-unlistable'], err[-800:])


if __name__ == '__main__':
    unittest.main()
