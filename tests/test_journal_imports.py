import ast
import itertools
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SCRIPT = r'''
import sys, os, importlib
sys.dont_write_bytecode = True
cwd_before = set(os.listdir("."))
events = []
def hook(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "subprocess.Popen", "os.system", "os.exec", "os.fork", "os.posix_spawn"):
        events.append(event)
    if event == "open":
        if isinstance(args[0], int):
            return
        path, mode = str(args[0]), args[1] or "r"
        if any(c in str(mode) for c in "wax+") or "credential" in path.lower() or "/.ssh" in path or "/.config" in path:
            events.append(("open", path, mode))
sys.addaudithook(hook)
for name in sys.argv[1:]:
    importlib.import_module(name)
assert not events, events
assert set(os.listdir(".")) == cwd_before, "import wrote to the filesystem"
import loopn.journal, loopn.journal.runs, loopn.engineering.journal
import loopn.controller, loopn.publish.commit, loopn.publish.merge, loopn.engineering.publication
import loopn.engineering.contracts as contracts
R, L, P = loopn.journal.runs, loopn.engineering.journal, loopn.journal
for n in ("EngineeringJournal", "UnresolvedWork", "decode_envelope", "SCHEMA", "KINDS"):
    assert getattr(R, n) is getattr(L, n) is getattr(P, n), n
assert R.EngineeringJournal.__module__ == R.UnresolvedWork.__module__ == "loopn.journal.runs"
assert R.decode_envelope.__module__ == "loopn.journal.runs"
assert issubclass(R.UnresolvedWork, contracts.BoundaryError)
import loopn.migrations as M
assert R.SCHEMA is M.M2_JOURNAL_SCHEMA
assert loopn.publish.merge.UnresolvedWork is R.UnresolvedWork
assert not events, events
assert set(os.listdir(".")) == cwd_before
print("ok")
'''

MODULES = ["loopn.journal", "loopn.journal.runs", "loopn.engineering.journal",
           "loopn.controller", "loopn.publish.commit"]


class JournalImportTests(unittest.TestCase):
    def run_order(self, order):
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            os.chmod(tmp, 0o700)
            env = dict(os.environ, PYTHONPATH=str(ROOT))
            proc = subprocess.run([sys.executable, "-c", SCRIPT, *order], capture_output=True,
                                  text=True, env=env, cwd=tmp, timeout=60)
        self.assertEqual(proc.returncode, 0, f"{order}: {proc.stderr}")
        self.assertEqual(proc.stdout.strip(), "ok")

    def test_every_import_order(self):
        for size in (1, 2, 3):
            for order in itertools.permutations(MODULES, size):
                with self.subTest(order=order):
                    self.run_order(order)

    def test_all_modules_together(self):
        for order in (MODULES, MODULES[::-1]):
            self.run_order(order)

    def test_legacy_module_is_explicit_reexport_only(self):
        tree = ast.parse((ROOT / "loopn/engineering/journal.py").read_text())
        for node in tree.body:
            self.assertNotIsInstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
        imports = [n for n in tree.body if isinstance(n, ast.ImportFrom)]
        self.assertEqual([n.module for n in imports], ["loopn.journal.runs"])
        self.assertFalse(any(a.name == "*" for a in imports[0].names))
        self.assertFalse((ROOT / "loopn/journal/runs.py").read_text().count("from .contracts"))

    def test_persisted_values_and_constants(self):
        from loopn.journal import runs
        from loopn.engineering import journal
        self.assertEqual(journal.KINDS, {"CREATE_COMMIT", "CREATE_REF", "UPDATE_REF", "CREATE_PR"})
        self.assertEqual(journal.__all__, ["EngineeringJournal", "KINDS", "SCHEMA", "UnresolvedWork", "decode_envelope"])
        self.assertIs(journal.SCHEMA, runs.SCHEMA)
        with self.assertRaises(journal.UnresolvedWork):
            raise runs.UnresolvedWork("x")


if __name__ == "__main__":
    unittest.main()
