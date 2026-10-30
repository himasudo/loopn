"""Credential-free acceptance of the ACTUAL installed systemd reviewer, never a local substitute.

Opt in after operator provisioning with LOOPN_DUO_TEST_INSTALLED_REVIEWER=1. The independently approved
SHA256SUMS digest and a public, operator-writable /var/lib canary directory are required (see the guide).
This test does not install/restart services, acquire credentials, call a model, or change host policy.
"""
import hashlib
import grp
import os
import pwd
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools.duo import reviewer_service as rs, sandbox as sb


@unittest.skipUnless(os.environ.get('LOOPN_DUO_TEST_INSTALLED_REVIEWER') == '1',
                     'operator provisioning required; set LOOPN_DUO_TEST_INSTALLED_REVIEWER=1 to test installed service')
class InstalledSystemdContract(unittest.TestCase):
    def protected_file(self, path):
        p = Path(path)
        for d in p.parents:
            st = d.lstat()
            self.assertTrue(stat.S_ISDIR(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o022, str(d))
        st = p.lstat()
        self.assertTrue(stat.S_ISREG(st.st_mode) and st.st_uid == 0 and not st.st_mode & 0o022, str(p))
        return p.read_bytes()

    def test_installed_digests_socket_and_service_boundaries(self):
        cfg = rs.load_config()
        self.assertIsNotNone(cfg, 'installed acceptance requires an explicit operator config')
        self.assertEqual(cfg['socket'], rs.SOCKET_PATH)
        self.assertEqual(cfg['reviewer_uid'], pwd.getpwnam(rs.REVIEWER_USER).pw_uid)
        rs.check_socket(cfg)
        approved = os.environ.get('LOOPN_DUO_REVIEWER_APPROVED_SHA256SUMS', '')
        self.assertRegex(approved, r'^[0-9a-f]{64}$', 'provide the independently approved digest, not a fresh checksum')
        sums = self.protected_file('/usr/local/lib/loopn-duo/INSTALLED-SHA256SUMS')
        self.assertEqual(hashlib.sha256(sums).hexdigest(), approved)
        files = {}
        for line in sums.decode().splitlines():
            self.assertRegex(line, r'^[0-9a-f]{64}  [a-zA-Z0-9_@./-]+$')
            digest, rel = line.split('  ', 1)
            self.assertNotIn(rel, files)
            files[rel] = digest
        expected = {'libexec/reviewer_service.py', 'systemd/loopn-duo-review.socket',
                    'systemd/loopn-duo-review@.service', *('codex/' + p for p in rs.STAGE_CODEX_FILES)}
        self.assertEqual(set(files), expected)
        for rel, digest in files.items():
            if rel.startswith('libexec/'):
                path = '/usr/local/libexec/loopn-duo/reviewer_service.py'
            elif rel.startswith('codex/'):
                path = '/usr/local/lib/loopn-duo/' + rel
            else:
                path = '/etc/systemd/system/' + Path(rel).name
            self.assertEqual(hashlib.sha256(self.protected_file(path)).hexdigest(), digest, path)
            mode = Path(path).stat().st_mode & 0o7777
            executable = rel in {'codex/bin/codex', 'codex/codex-path/rg', 'codex/codex-resources/bwrap'}
            self.assertEqual(mode, 0o755 if executable else 0o644, path)
        # Drop-ins could silently weaken otherwise digest-pinned unit files.
        for unit in ('loopn-duo-review.socket', 'loopn-duo-review@.service'):
            r = subprocess.run(['/usr/bin/systemctl', 'show', unit, '--property=FragmentPath',
                                '--property=DropInPaths', '--property=NeedDaemonReload'],
                               capture_output=True, text=True, timeout=10, check=True)
            properties = dict(line.split('=', 1) for line in r.stdout.splitlines() if '=' in line)
            self.assertEqual(properties['FragmentPath'], '/etc/systemd/system/' + unit)
            self.assertEqual(properties['DropInPaths'], '')
            self.assertEqual(properties['NeedDaemonReload'], 'no')

        # The /var/lib fixture is world-readable/traversable so a denial proves mount isolation, not DAC.
        fixture_root = Path(os.environ.get('LOOPN_DUO_REVIEWER_CANARY_DIR',
                                          '/var/lib/loopn-duo-review-canaries'))
        self.assertTrue(fixture_root.is_relative_to('/var/lib') and fixture_root != Path('/var/lib'))
        for p in (fixture_root, *fixture_root.parents):
            st = p.lstat()
            self.assertTrue(stat.S_ISDIR(st.st_mode) and st.st_mode & 0o005 == 0o005, str(p))
        with tempfile.TemporaryDirectory(prefix='duo-installed-') as td, \
                tempfile.TemporaryDirectory(prefix='canary-', dir=fixture_root) as vd:
            paths = []
            sockets = []
            try:
                for d in (Path(td), Path(vd)):
                    d.chmod(0o755)
                    f = d / 'public-canary.txt'
                    f.write_text('public credential-free reviewer canary\n')
                    f.chmod(0o644)
                    s = socket.socket(socket.AF_UNIX)
                    sockets.append(s)
                    s.bind(str(d / 'public-canary.sock'))
                    s.listen(8)
                    (d / 'public-canary.sock').chmod(0o666)
                    paths.extend([str(f), str(d / 'public-canary.sock')])
                    with socket.socket(socket.AF_UNIX) as control:
                        control.connect(str(d / 'public-canary.sock'))
                name = 'duo-reviewer-canary-' + os.urandom(10).hex()
                s = socket.socket(socket.AF_UNIX)
                sockets.append(s)
                s.bind('\0' + name)
                s.listen(8)
                with socket.socket(socket.AF_UNIX) as control:
                    control.connect('\0' + name)
                with mock.patch.object(sb, 'codex_auth_document', side_effect=AssertionError('no credentials allowed')):
                    result = rs.selftest(cfg, {'paths': paths, 'abstract_socket': name})
                self.assertTrue(result['passed'], result)
                group = grp.getgrnam(rs.REVIEWER_USER).gr_gid
                service = result['observed']['service']
                self.assertEqual(service['gid'], group)
                self.assertLessEqual(set(service['groups']), {group}, 'reviewer has supplementary host groups')
                # Every fixture remains present/reachable on the host. Both the runner and its tool
                # command must have reported the paths absent and the abstract socket unreachable.
                self.assertTrue(all(os.path.lexists(p) for p in paths))
            finally:
                for s in sockets:
                    s.close()
        runtime = result['observed']['service']['runtime_directory']
        self.assertRegex(runtime, r'^/run/loopn-duo-review-[^/]+$')
        deadline = time.monotonic() + 10
        while os.path.lexists(runtime) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertFalse(os.path.lexists(runtime), 'systemd did not remove the per-connection runtime directory')


if __name__ == '__main__':
    unittest.main()
