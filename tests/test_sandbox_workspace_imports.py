"""Offline checks for loopn.sandbox.workspace and its loopn.engineering.workspace re-export.

Private temp dirs only; fresh interpreters (-I) run from a private working directory.
"""
import dataclasses
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from loopn.engineering import workspace as legacy
from loopn.engineering.contracts import BoundaryError, Envelope, StopObservation
from loopn.sandbox import workspace as new

REPO = Path(__file__).resolve().parent.parent
FIXTURES = REPO / ".test-fixtures"
FIXTURES.mkdir(mode=0o700, exist_ok=True)
NAMES = ("MAX_FILES", "MAX_BYTES", "MAX_FILE_BYTES", "MAX_DEPTH", "POLICY_CEILINGS",
         "SourcePolicy", "DEFAULT_SOURCE_POLICY", "source_policy", "ReviewRequired",
         "safe_path", "secret_candidate", "git_hash", "SourceFile", "_tree", "_check_layout",
         "FrozenTree", "capture", "protected_path", "PathPolicy", "Candidate",
         "freeze_candidate", "gate_change", "BoundaryError", "Envelope", "StopObservation")
PNG = b"\x89PNG\r\n\x1a\n\x00\x00\xff\xfe binary \x80\x81"
ALLOWED = ("src/", "tests/", "Makefile", ".github/", "AGENTS.md")


def envelope():
    return Envelope("1" * 32, 101, "2" * 32, "3" * 32, "4" * 64, "5" * 64, "6" * 40, 1, "code", 60, ALLOWED)


CHECK = """
import sys; sys.path.insert(0, %r)
%s
names = %r
a = sys.modules['loopn.engineering.workspace']
b = sys.modules['loopn.sandbox.workspace']
assert all(getattr(a, n) is getattr(b, n) for n in names), 'identity'
assert b.SourcePolicy.__module__ == 'loopn.sandbox.workspace'
print('ok')
"""


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-sandbox-ws-", dir=FIXTURES)
        self.root = Path(self.temp.name)
        (self.root / "cwd").mkdir(mode=0o700)
        self.addCleanup(self.temp.cleanup)

    def fresh(self, imports):
        code = CHECK % (str(REPO), imports, NAMES)
        done = subprocess.run([sys.executable, "-I", "-c", code], cwd=self.root / "cwd",
                              env={"PYTHONPATH": str(REPO)}, capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "ok"), done.stderr)

    def test_legacy_first_in_fresh_process(self):
        self.fresh("import loopn.engineering.workspace\nimport loopn.sandbox.workspace")

    def test_sandbox_first_in_fresh_process(self):
        self.fresh("import loopn.sandbox.workspace\nimport loopn.engineering.workspace")

    def test_sandbox_package_import_is_inert(self):
        code = ("import sys; sys.path.insert(0, %r)\n" % str(REPO) +
                "import loopn.sandbox\n"
                "assert 'loopn.sandbox.workspace' not in sys.modules\n"
                "assert 'loopn.engineering.workspace' not in sys.modules\nprint('ok')")
        done = subprocess.run([sys.executable, "-I", "-c", code], cwd=self.root / "cwd",
                              env={"PYTHONPATH": str(REPO)}, capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "ok"), done.stderr)

    def test_identities_and_exports(self):
        for name in NAMES:
            self.assertIs(getattr(legacy, name), getattr(new, name), name)
        self.assertEqual(set(legacy.__all__), set(NAMES))

    def test_policy_fingerprints_and_git_identities_unchanged(self):
        self.assertEqual(new.DEFAULT_SOURCE_POLICY.identity, legacy.DEFAULT_SOURCE_POLICY.identity)
        self.assertTrue(new.DEFAULT_SOURCE_POLICY.is_default)
        wide = new.SourcePolicy(max_files=2048, max_file_bytes=4096, max_total_bytes=1 << 20,
                                max_directory_entries=2048, max_directories=64, allow_binary=True)
        self.assertEqual(wide.identity, legacy.SourcePolicy(**wide.__dict__).identity)
        self.assertNotEqual(wide.identity, new.DEFAULT_SOURCE_POLICY.identity)
        self.assertEqual(new.git_hash("blob", b""), "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391")
        tree = new.FrozenTree((new.SourceFile("a", b"x\n"),))
        self.assertEqual(tree.tree_sha, legacy.FrozenTree((legacy.SourceFile("a", b"x\n"),)).tree_sha)


class BehaviorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-sandbox-ws-", dir=FIXTURES)
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.base = new.FrozenTree((new.SourceFile("src/main.py", b"value = 1\n"),
                                    new.SourceFile("tests/test_guard.py", b"assert True\n")))
        self.work = self.base.export(self.root / "candidate")
        self.policy = new.PathPolicy(ALLOWED)
        self.env = envelope()
        self.stop = StopObservation(self.env.attempt_id, self.env.generation, True)

    def freeze(self, stop=None):
        return legacy.freeze_candidate(self.work, envelope=self.env, baseline=self.base,
                                       policy=self.policy, stopped=stop or self.stop)

    def test_detached_export_and_capture(self):
        self.assertFalse((self.work / ".git").exists())
        self.assertEqual(new.capture(self.work).tree_sha, self.base.tree_sha)
        second = self.base.export(self.root / "other")
        self.assertNotEqual((second / "src/main.py").stat().st_ino, (self.work / "src/main.py").stat().st_ino)
        with self.assertRaises(FileExistsError):
            self.base.export(self.work)

    def test_candidate_through_legacy_path(self):
        (self.work / "src/main.py").write_bytes(b"value = 2\n")
        cand = self.freeze()
        self.assertEqual(cand.changed_paths, ("src/main.py",))
        self.assertIs(type(cand), new.Candidate)

    def test_stopped_generation_enforced(self):
        (self.work / "src/main.py").write_bytes(b"value = 2\n")
        for stop in (dataclasses.replace(self.stop, descendants_stopped=False),
                     dataclasses.replace(self.stop, generation=2),
                     dataclasses.replace(self.stop, attempt_id="a" * 32)):
            with self.assertRaises(BoundaryError):
                self.freeze(stop)

    def test_protected_path_refused(self):
        (self.work / "tests/test_guard.py").write_bytes(b"assert False\n")
        with self.assertRaises(new.ReviewRequired):
            self.freeze()

    def test_policy_bound_binary_snapshot(self):
        (self.work / "src/blob.bin").write_bytes(PNG)
        with self.assertRaises(BoundaryError):
            new.capture(self.work)
        allow = new.SourcePolicy(max_file_bytes=4096, max_total_bytes=1 << 20, allow_binary=True)
        frozen = new.capture(self.work, allow)
        self.assertIs(frozen.policy, allow)
        self.assertIn(PNG, [f.content for f in frozen.files])
        self.assertEqual(frozen.tree_sha, legacy.capture(self.work, allow).tree_sha)


if __name__ == "__main__":
    unittest.main()
