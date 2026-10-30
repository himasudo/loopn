"""Installation contract for the dedicated reviewer service: socket checks, rendered systemd units and the
digest-pinned installer.  Offline; nothing is installed on the host (the installer runs only with a
temporary DUO_INSTALL_PREFIX and never as root here)."""
import hashlib
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from tools.duo import reviewer_service as rs  # noqa: E402


def directives(text):
    out = []
    for line in text.splitlines():
        line = line.strip()
        if line and not line.startswith(('#', '[')) and '=' in line:
            k, v = line.split('=', 1)
            out.append((k, v))
    return out


def values(text, key):
    return [v for k, v in directives(text) if k == key]


class SocketContract(unittest.TestCase):
    def setUp(self):
        # Not under /tmp: a sticky world-writable directory is (correctly) never a trusted socket parent.
        # The workspace checkout's parents are owner-only; group-writable ones (e.g. some ~/.cache) are refused.
        self.tmp = Path(tempfile.mkdtemp(prefix='.duo-sockc-', dir=str(REPO)))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.tmp.chmod(0o755)
        self.dir = self.tmp / 'run'
        self.dir.mkdir(mode=0o755)
        self.dir.chmod(0o755)
        self.path = self.dir / 'review.sock'
        self.s = socket.socket(socket.AF_UNIX)
        self.s.bind(str(self.path))
        self.addCleanup(self.s.close)
        self.path.chmod(0o660)
        self.cfg = {'socket': str(self.path), 'reviewer_uid': os.getuid()}

    def check(self):
        # Our temp directories stand in for root-owned ones ONLY in these tests; production trusts root alone.
        return rs.check_socket(self.cfg, trusted_uids=(0, os.getuid()))

    def test_positive_contract(self):
        self.assertTrue(self.check())

    def test_default_trusts_only_root_owned_directories(self):
        with self.assertRaisesRegex(rs.ServiceError, 'not root-owned'):
            rs.check_socket(self.cfg)

    def test_sticky_world_writable_parent_refused(self):
        s = socket.socket(socket.AF_UNIX)
        d = Path(tempfile.mkdtemp(prefix='duo-sockc-tmp-'))           # under /tmp (1777)
        self.addCleanup(shutil.rmtree, d, True)
        self.addCleanup(s.close)
        d.chmod(0o755)
        s.bind(str(d / 'review.sock'))
        (d / 'review.sock').chmod(0o660)
        with self.assertRaisesRegex(rs.ServiceError, '/tmp is not root-owned and protected'):
            rs.check_socket({'socket': str(d / 'review.sock'), 'reviewer_uid': os.getuid()},
                            trusted_uids=(0, os.getuid()))

    def test_rejections(self):
        self.path.chmod(0o666)
        with self.assertRaisesRegex(rs.ServiceError, 'world permissions'):
            self.check()
        self.path.chmod(0o660)
        self.cfg['reviewer_uid'] = os.getuid() + 1
        with self.assertRaisesRegex(rs.ServiceError, 'owner'):
            self.check()
        self.cfg['reviewer_uid'] = os.getuid()
        self.dir.chmod(0o775)
        with self.assertRaisesRegex(rs.ServiceError, 'not root-owned and protected'):
            self.check()
        self.dir.chmod(0o755)
        link = self.dir / 'link.sock'
        link.symlink_to(self.path)
        self.cfg['socket'] = str(link)
        with self.assertRaisesRegex(rs.ServiceError, 'unexpected type'):
            self.check()
        plain = self.dir / 'plain.sock'
        plain.write_text('')
        plain.chmod(0o660)
        self.cfg['socket'] = str(plain)
        with self.assertRaisesRegex(rs.ServiceError, 'unexpected type'):
            self.check()
        self.cfg['socket'] = str(self.dir / 'absent.sock')
        with self.assertRaisesRegex(rs.ServiceError, 'absent'):
            self.check()

    def test_untraversable_directory_refused(self):
        # Finding 1: a 0750 parent the operator cannot traverse must be reported, not silently fail later.
        self.dir.chmod(0o000)
        self.addCleanup(self.dir.chmod, 0o755)
        if os.access(self.dir, os.X_OK):
            self.skipTest('running with permission-override privileges')
        with self.assertRaisesRegex(rs.ServiceError, 'not traversable'):
            self.check()


class Units(unittest.TestCase):
    def test_socket_unit(self):
        u = rs.socket_unit('loopnagent')
        self.assertEqual(values(u, 'ListenStream'), [rs.SOCKET_PATH])
        self.assertEqual(values(u, 'DirectoryMode'), ['0755'])      # traversable parent (finding 1)
        self.assertEqual(values(u, 'SocketMode'), ['0660'])          # only reviewer + operator group
        self.assertEqual(values(u, 'SocketUser'), [rs.REVIEWER_USER])
        self.assertEqual(values(u, 'SocketGroup'), ['loopnagent'])
        self.assertEqual(values(u, 'Accept'), ['yes'])

    def test_service_unit_boundaries(self):
        u = rs.service_unit()
        d = dict(directives(u))
        self.assertEqual(d['User'], rs.REVIEWER_USER)
        self.assertEqual(d['ExecStart'], '/usr/bin/python3 -I /usr/local/libexec/loopn-duo/reviewer_service.py runner')
        for key, want in (('StandardInput', 'socket'), ('StandardOutput', 'socket'), ('TemporaryFileSystem', '/:ro'),
                          ('ProtectHome', 'yes'), ('ProtectSystem', 'strict'), ('PrivateTmp', 'yes'),
                          ('PrivateDevices', 'yes'), ('ProtectProc', 'invisible'), ('NoNewPrivileges', 'yes'),
                          ('CapabilityBoundingSet', ''), ('AmbientCapabilities', ''), ('RestrictSUIDSGID', 'yes'),
                          ('KillMode', 'control-group'), ('UMask', '0077'),
                          ('NetworkNamespacePath', rs.NETWORK_NAMESPACE)):
            self.assertEqual(d.get(key), want, key)
        self.assertEqual(set(d['IPAddressDeny'].split()), {'localhost', 'link-local', 'multicast'})
        self.assertNotIn('IPAddressAllow', d)
        self.assertNotIn('AF_PACKET', d['RestrictAddressFamilies'])
        # Codex's command sandbox needs a user namespace; never restrict, never grant capabilities.
        self.assertNotIn('RestrictNamespaces', d)
        for forbidden in ('BindPaths', 'ReadWritePaths', 'AmbientCapabilities=CAP', 'PrivateUsers'):
            self.assertNotIn(forbidden + '=', u.replace('AmbientCapabilities=\n', ''), forbidden)
        # Filesystem view (finding 3): only system paths and the root-owned runtime, never host data/sockets.
        sources = []
        for v in values(u, 'BindReadOnlyPaths'):
            for item in v.split():
                sources.append(item.lstrip('-').split(':')[0])
        allowed = ('/usr/bin', '/usr/sbin', '/usr/lib', '/usr/share/ca-certificates', '/usr/share/git-core',
                   '/etc/', '/usr/local/lib/loopn-duo/codex', '/usr/local/libexec/loopn-duo')
        for s in sources:
            self.assertNotIn(s, ('/usr', '/usr/local', '/usr/share'))
            self.assertTrue(s.startswith(allowed), s)
            for bad in ('/home', '/run', '/var', '/tmp', '/root', '/srv', '/opt', '/mnt', '/media', '/proc', '/sys'):
                self.assertFalse(s == bad or s.startswith(bad + '/'), s)
        self.assertNotIn('/etc/shadow', sources)
        self.assertFalse([s for s in sources if s in ('/etc', '/etc/ssl', '/etc/ssl/private')])


class InstallBundle(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='duo-install-'))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.codex = self.tmp / 'codex-src'
        for rel in rs.STAGE_CODEX_FILES:
            p = self.codex / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b'#!/bin/sh\necho ' + rel.encode() + b'\n')
            p.chmod(0o755)
        (self.codex / 'codex-resources/voice').mkdir(parents=True)
        (self.codex / 'codex-resources/voice/huge.so').write_bytes(b'not staged')   # unused runtime parts
        self.bundle = self.tmp / 'bundle'
        self.info = rs.render_install(self.bundle, operator_group='loopnagent', codex_source=self.codex)
        self.prefix = self.tmp / 'root'
        self.prefix.mkdir()

    def install(self, digest=None, prefix=True):
        env = {'PATH': '/usr/bin:/bin'}
        if prefix:
            env['DUO_INSTALL_PREFIX'] = str(self.prefix)
        args = [] if digest == '' else [digest or self.info['sha256sums_sha256']]
        return subprocess.run(['/bin/sh', str(self.bundle / 'install.sh'), *args], env=env,
                              capture_output=True, text=True, timeout=60)

    def installed(self):
        return [p.relative_to(self.prefix).as_posix() for p in sorted(self.prefix.rglob('*')) if p.is_file()]

    def test_bundle_digests_cover_exactly_the_staged_files(self):
        sums = (self.bundle / 'SHA256SUMS').read_bytes()
        self.assertEqual(hashlib.sha256(sums).hexdigest(), self.info['sha256sums_sha256'])
        self.assertEqual(hashlib.sha256((self.bundle / 'install.sh').read_bytes()).hexdigest(),
                         self.info['install_sh_sha256'])
        listed = {line.split('  ', 1)[1] for line in sums.decode().splitlines()}
        stage = self.bundle / 'stage'
        self.assertEqual(listed, {p.relative_to(stage).as_posix() for p in stage.rglob('*') if p.is_file()})
        self.assertIn('libexec/reviewer_service.py', listed)
        self.assertNotIn('codex/codex-resources/voice/huge.so', listed)
        for line in sums.decode().splitlines():
            digest, rel = line.split('  ', 1)
            self.assertEqual(hashlib.sha256((stage / rel).read_bytes()).hexdigest(), digest)
        self.assertEqual((stage / 'libexec/reviewer_service.py').read_bytes(), Path(rs.CLIENT).read_bytes())

    def test_verified_install_places_exactly_the_bundle(self):
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        got = self.installed()
        self.assertIn('usr/local/libexec/loopn-duo/reviewer_service.py', got)
        self.assertIn('usr/local/lib/loopn-duo/codex/bin/codex', got)
        self.assertIn('etc/systemd/system/loopn-duo-review@.service', got)
        self.assertIn('etc/systemd/system/loopn-duo-review.socket', got)
        self.assertEqual((self.prefix / 'usr/local/lib/loopn-duo/INSTALLED-SHA256SUMS').read_bytes(),
                         (self.bundle / 'SHA256SUMS').read_bytes())
        self.assertFalse([p for p in got if '.install.' in p])                   # temp area removed
        for line in (self.bundle / 'SHA256SUMS').read_text().splitlines():
            digest, rel = line.split('  ', 1)
            dest = {'libexec/reviewer_service.py': 'usr/local/libexec/loopn-duo/reviewer_service.py'}.get(rel) or (
                'usr/local/lib/loopn-duo/' + rel if rel.startswith('codex/') else 'etc/systemd/system/' + Path(rel).name)
            self.assertEqual(hashlib.sha256((self.prefix / dest).read_bytes()).hexdigest(), digest, rel)

    def assertRefusedNothingInstalled(self, r, code, text):
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        self.assertIn(text, r.stderr)
        self.assertEqual(self.installed(), [])

    def test_unreviewed_digest_refused(self):
        self.assertRefusedNothingInstalled(self.install('0' * 64), 3, 'does not match the reviewed digest')

    def test_bad_or_missing_digest_argument(self):
        for bad in ('', 'xyz', 'A' * 64, '0' * 63):
            with self.subTest(bad=bad):
                self.assertRefusedNothingInstalled(self.install(bad), 2, 'usage')

    def test_file_modified_after_render_refused(self):
        (self.bundle / 'stage/libexec/reviewer_service.py').write_text('import os  # substituted\n')
        self.assertRefusedNothingInstalled(self.install(), 3, 'file digest mismatch')

    def test_runtime_substitution_refused(self):
        (self.bundle / 'stage/codex/bin/codex').write_bytes(b'substituted runtime')
        self.assertRefusedNothingInstalled(self.install(), 3, 'file digest mismatch')

    def test_source_runtime_review_digests_and_fixed_modes(self):
        self.assertEqual(self.info['source_sha256'], hashlib.sha256(Path(rs.CLIENT).read_bytes()).hexdigest())
        lines = (self.bundle / 'SHA256SUMS').read_text().splitlines()
        runtime = '\n'.join(line for line in lines if line.split('  ', 1)[1].startswith('codex/')) + '\n'
        self.assertEqual(self.info['runtime_sha256'], hashlib.sha256(runtime.encode()).hexdigest())
        # Bytes alone do not pin modes. An attacker changing modes cannot install set-id executables.
        p = self.bundle / 'stage/codex/bin/codex'
        p.chmod(0o6777)
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.prefix / 'usr/local/lib/loopn-duo/codex/bin/codex').stat().st_mode & 0o7777, 0o755)
        self.assertEqual((self.prefix / 'usr/local/lib/loopn-duo/codex/codex-package.json').stat().st_mode & 0o7777, 0o644)

    def test_rewritten_checksum_list_refused(self):
        p = self.bundle / 'stage/codex/bin/codex'
        p.write_text('#!/bin/sh\necho evil\n')
        sums = (self.bundle / 'SHA256SUMS').read_text().replace(
            hashlib.sha256(b'#!/bin/sh\necho bin/codex\n').hexdigest(), hashlib.sha256(p.read_bytes()).hexdigest())
        (self.bundle / 'SHA256SUMS').write_text(sums)
        self.assertRefusedNothingInstalled(self.install(), 3, 'does not match the reviewed digest')

    def test_extra_file_or_symlink_refused(self):
        (self.bundle / 'stage/codex/extra.so').write_text('unlisted')
        self.assertRefusedNothingInstalled(self.install(), 3, 'differ from SHA256SUMS')
        (self.bundle / 'stage/codex/extra.so').unlink()
        (self.bundle / 'stage/codex/link').symlink_to('/etc/shadow')
        self.assertRefusedNothingInstalled(self.install(), 3, 'links or special files')

    @unittest.skipIf(os.geteuid() == 0, 'running as root')
    def test_real_install_requires_root(self):
        self.assertRefusedNothingInstalled(self.install(prefix=False), 2, 'must run as root')

    def test_render_refuses_existing_output_and_bad_group(self):
        with self.assertRaises(rs.ServiceError):
            rs.render_install(self.bundle, operator_group='loopnagent', codex_source=self.codex)
        with self.assertRaises(rs.ServiceError):
            rs.render_install(self.tmp / 'b2', operator_group='bad group;', codex_source=self.codex)
        (self.codex / 'bin/codex').unlink()
        (self.codex / 'bin/codex').symlink_to('/bin/true')
        with self.assertRaisesRegex(rs.ServiceError, 'not a regular file'):
            rs.render_install(self.tmp / 'b3', operator_group='loopnagent', codex_source=self.codex)


if __name__ == '__main__':
    unittest.main()
