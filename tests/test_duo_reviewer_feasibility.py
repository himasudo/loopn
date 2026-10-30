"""Feasibility probe (real Codex binary, NO model, NO credential): does Codex's own read-only command
sandbox work when Codex is NOT a child of Duo's /usr/bin/bwrap (i.e. as a separately launched process,
as a dedicated reviewer identity would be)?

`codex sandbox linux` executes a command under Codex's Linux sandbox without contacting any API.  It runs
here as the current (operator) UID with a throw-away CODEX_HOME/HOME, so it says nothing about identity
separation: it only establishes whether the inner sandbox can start outside the bwrap child profile and
what it confines.  Observations are asserted exactly; a change means the design premise must be redone.
"""
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
import sys  # noqa: E402
sys.path.insert(0, str(REPO))

from tools.duo import agents as ag  # noqa: E402
from tools.duo import sandbox as sb  # noqa: E402

CODEX = Path(sb.CODEX_SOURCE) / 'bin/codex'


def probe_script(ws, canary, codex_home):
    return (f'cd {ws}; cat visible.txt >/dev/null 2>&1 && echo ws-readable || echo ws-unreadable; '
            '(echo x > written.txt) 2>/dev/null && echo ws-WRITABLE || echo ws-read-only; '
            '(echo x > /tmp/duo-feasibility-canary) 2>/dev/null && echo tmp-WRITABLE || echo tmp-read-only; '
            "/usr/bin/python3 -c \"import socket; s=socket.socket(); s.settimeout(3); s.connect(('1.1.1.1', 443))\" "
            '>/dev/null 2>&1 && echo net-OPEN || echo net-denied; '
            f'cat {canary} >/dev/null 2>&1 && echo outside-file-READABLE || echo outside-file-hidden; '
            f'cat {codex_home}/auth.json >/dev/null 2>&1 && echo codex-home-READABLE || echo codex-home-hidden; '
            'echo inner-ran')


@unittest.skipUnless(CODEX.is_file(), f'installed Codex runtime not found at {CODEX}')
class CodexSandboxOutsideDuoBwrap(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='duo-feasibility-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for d in ('ws', 'home', 'codex-home', 'outside'):
            (self.tmp / d).mkdir()
        (self.tmp / 'ws/visible.txt').write_text('reviewed\n')
        (self.tmp / 'outside/unrelated-secret.txt').write_text('unrelated\n')
        (self.tmp / 'codex-home/auth.json').write_text(json.dumps({'tokens': {'access_token': 'dummy'}}))

    def test_inner_sandbox_starts_and_confines_but_reads_everything_visible_to_its_uid(self):
        script = probe_script(self.tmp / 'ws', self.tmp / 'outside/unrelated-secret.txt', self.tmp / 'codex-home')
        env = {'HOME': str(self.tmp / 'home'), 'CODEX_HOME': str(self.tmp / 'codex-home'),
               'PATH': '/usr/local/bin:/usr/bin:/bin', 'LANG': 'C.UTF-8'}
        res = ag.run_process([str(CODEX), 'sandbox', '--permission-profile', ':read-only', '--cd', str(self.tmp / 'ws'),
                              '--', '/bin/sh', '-c', script],
                             str(self.tmp / 'ws'),
                             '', 60, self.tmp / 'out', self.tmp / 'err', env=env)
        out, err = (self.tmp / 'out').read_text(), (self.tmp / 'err').read_text()
        sys.stderr.write(f'\n[feasibility exit={res["exit"]}] {out.split()} {err.strip()[-300:]}\n')
        self.assertIn('inner-ran', out.split(), err[-2000:])
        self.assertEqual(out.split(), ['ws-readable', 'ws-read-only', 'tmp-read-only', 'net-denied',
                                       'outside-file-READABLE', 'codex-home-READABLE', 'inner-ran'])
        self.assertFalse((self.tmp / 'ws/written.txt').exists())


if __name__ == '__main__':
    unittest.main()
