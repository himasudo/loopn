"""Offline checks for loopn.verify.gitstore and its loopn.engineering.gitstore re-export.

Git is never executed: subprocess.run and the system-Git ownership observations are mocked.
Private temp dirs only; fresh interpreters (-I) run from a private working directory.
"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from loopn.engineering import gitstore as legacy
from loopn.engineering.contracts import BoundaryError
from loopn.sandbox.workspace import FrozenTree, SourceFile
from loopn.verify import gitstore as new

REPO = Path(__file__).resolve().parent.parent
FIXTURES = REPO / ".test-fixtures"
FIXTURES.mkdir(mode=0o700, exist_ok=True)
NAMES = ("GitStore", "BoundaryError", "FrozenTree", "object_id", "os", "Path", "shutil", "subprocess")

CHECK = """
import sys; sys.path.insert(0, %r)
%s
names = %r
a = sys.modules['loopn.engineering.gitstore']
b = sys.modules['loopn.verify.gitstore']
assert all(getattr(a, n) is getattr(b, n) for n in names), 'identity'
assert b.GitStore.__module__ == 'loopn.verify.gitstore'
print('ok')
"""


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-verify-gs-", dir=FIXTURES)
        self.root = Path(self.temp.name)
        self.root.chmod(0o700)
        (self.root / "cwd").mkdir(mode=0o700)
        self.addCleanup(self.temp.cleanup)

    def fresh(self, imports):
        code = CHECK % (str(REPO), imports, NAMES)
        done = subprocess.run([sys.executable, "-I", "-c", code], cwd=self.root / "cwd",
                              env={"PYTHONPATH": str(REPO)}, capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "ok"), done.stderr)

    def test_legacy_first_in_fresh_process(self):
        self.fresh("import loopn.engineering.gitstore\nimport loopn.verify.gitstore")

    def test_verify_first_in_fresh_process(self):
        self.fresh("import loopn.verify.gitstore\nimport loopn.engineering.gitstore")

    def test_identities_and_exports(self):
        for name in NAMES:
            self.assertIs(getattr(legacy, name), getattr(new, name), name)
        self.assertEqual(set(legacy.__all__), set(NAMES))


class MockedGitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-verify-gs-", dir=FIXTURES)
        self.base = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.parent = self.base / "stores"
        self.parent.mkdir(mode=0o700)
        (self.base / "bin").mkdir()
        self.fake_git = self.base / "bin" / "git"
        self.fake_git.write_text("")
        self.fake_git.parent.chmod(0o755)
        self.chain = {self.fake_git, *self.fake_git.parents}
        real_stat = Path.stat
        chain = self.chain

        def stat(path, *a, **k):
            if path in chain:
                return SimpleNamespace(st_uid=0, st_mode=0o755)
            return real_stat(path, *a, **k)
        for p in (mock.patch.object(Path, "stat", stat),
                  mock.patch("loopn.verify.gitstore.shutil.which", return_value=str(self.fake_git))):
            p.start()
            self.addCleanup(p.stop)
        self.calls = []

    def make(self, runner, name="store"):
        with mock.patch("loopn.verify.gitstore.subprocess.run", runner):
            return new.GitStore(self.parent / name)

    def frozen(self):
        return FrozenTree((SourceFile("src/a.py", b"x = 1\n"), SourceFile("README", b"hi\n")))

    def runner(self, frozen=None, blob=None, tree=None, returncode=0, stdout=None, exc=None):
        def run(argv, **kw):
            self.calls.append((argv, kw))
            if exc:
                raise exc
            cmd = next(a for a in argv if a in ("init", "hash-object", "mktree"))
            if cmd == "init":
                out = b""
            elif cmd == "hash-object":
                out = (blob or next(f.blob_sha for f in frozen.files if f.content == kw["input"])).encode() + b"\n"
            else:
                out = (tree or frozen.tree_sha).encode() + b"\n"
            return SimpleNamespace(returncode=returncode, stdout=out if stdout is None else stdout)
        return run

    def with_runner(self, store, runner, frozen):
        with mock.patch("loopn.verify.gitstore.subprocess.run", runner):
            return store.store(frozen)

    def test_initialization_observations(self):
        store = self.make(self.runner())
        argv, kw = self.calls[0]
        self.assertEqual(argv[0], str(self.fake_git.resolve()))
        self.assertIn("core.hooksPath=" + str(store.hooks), argv)
        self.assertIn("protocol.allow=never", argv)
        self.assertIn("core.fsmonitor=false", argv)
        self.assertIn("--object-format=sha1", argv)
        self.assertEqual(kw["timeout"], 15)
        self.assertIs(kw["check"], False)
        self.assertEqual(kw["stderr"], subprocess.DEVNULL)
        self.assertEqual(kw["env"]["GIT_CONFIG_NOSYSTEM"], "1")
        self.assertEqual(kw["env"]["GIT_CONFIG_GLOBAL"], "/dev/null")
        self.assertEqual(kw["env"]["PATH"], "/usr/bin:/bin")
        self.assertEqual(store.root.stat().st_mode & 0o777, 0o700)

    def test_store_builds_blobs_and_trees(self):
        frozen = self.frozen()
        store = self.make(self.runner(frozen))
        self.calls.clear()
        self.assertEqual(self.with_runner(store, self.runner(frozen), frozen), frozen.tree_sha)
        cmds = [next(a for a in c[0] if a in ("hash-object", "mktree")) for c in self.calls]
        self.assertEqual(cmds.count("hash-object"), 2)
        self.assertEqual(cmds.count("mktree"), 2)
        self.assertIn("--no-filters", self.calls[0][0])

    def test_mismatched_git_output_rejected(self):
        frozen = self.frozen()
        store = self.make(self.runner(frozen))
        for kwargs in (dict(blob="0" * 40), dict(tree="1" * 40), dict(tree="nothex")):
            with self.subTest(kwargs=kwargs), self.assertRaises(BoundaryError):
                self.with_runner(store, self.runner(frozen, **kwargs), frozen)

    def test_subprocess_failures_rejected(self):
        cases = (dict(returncode=1), dict(stdout=b"x" * 4097),
                 dict(exc=subprocess.TimeoutExpired("git", 15)), dict(exc=OSError("gone")))
        for number, kwargs in enumerate(cases):
            with self.subTest(kwargs=kwargs), self.assertRaises(BoundaryError):
                self.make(self.runner(**kwargs), name="s%d" % number)

    def test_constructor_custody_checks(self):
        with self.assertRaises(BoundaryError):
            new.GitStore("relative")
        self.parent.chmod(0o755)
        with self.assertRaises(BoundaryError):
            self.make(self.runner(), name="loose")
        self.parent.chmod(0o700)

    def test_untrusted_git_rejected(self):
        with mock.patch("loopn.verify.gitstore.shutil.which", return_value=None):
            with self.assertRaises(BoundaryError):
                self.make(self.runner(), name="nogit")
        real = Path.stat
        writable = lambda p, *a, **k: (SimpleNamespace(st_uid=0, st_mode=0o777) if p in self.chain
                                       else real(p, *a, **k))
        with mock.patch.object(Path, "stat", writable), self.assertRaises(BoundaryError):
            self.make(self.runner(), name="writable")


if __name__ == "__main__":
    unittest.main()
