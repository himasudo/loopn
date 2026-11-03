import itertools
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SCRIPT = r'''
import sys, importlib
for name in sys.argv[1:]:
    importlib.import_module(name)
import loopn.adapters as A, loopn.adapters.base as B, loopn.adapters.mock as M
for n in ("AdapterRequest", "AgentAdapter", "AdapterError", "AdapterTimeout", "AdapterMalformedResult"):
    assert getattr(A, n) is getattr(B, n) and getattr(B, n).__module__ == "loopn.adapters.base", n
for n in ("MockAdapter", "MockOutcome", "codex_stream"):
    assert getattr(A, n) is getattr(M, n) and getattr(M, n).__module__ == "loopn.adapters.mock", n
assert issubclass(M.MockAdapter, B.AgentAdapter)
assert issubclass(B.AdapterTimeout, B.AdapterError) and issubclass(B.AdapterMalformedResult, B.AdapterError)
print("ok")
'''

MODULES = ["loopn", "loopn.adapters", "loopn.adapters.base", "loopn.adapters.mock"]


class AdapterImportTests(unittest.TestCase):
    def test_all_import_orders(self):
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        for r in (1, 2, 3, 4):
            for order in itertools.permutations(MODULES, r):
                with self.subTest(order=order):
                    proc = subprocess.run([sys.executable, "-c", SCRIPT, *order], capture_output=True,
                                          text=True, env=env, cwd=str(ROOT), timeout=60)
                    self.assertEqual(proc.returncode, 0, f"{order}: {proc.stderr}")
                    self.assertEqual(proc.stdout.strip(), "ok")

    def test_package_layout_and_no_store_dependency(self):
        import loopn.adapters
        self.assertTrue(hasattr(loopn.adapters, "__path__"))
        self.assertFalse((ROOT / "loopn" / "adapters.py").exists())
        for name in ("__init__", "base", "mock"):
            src = (ROOT / "loopn" / "adapters" / f"{name}.py").read_text()
            for bad in ("store", "controller", "migrations"):
                self.assertNotIn(f"import {bad}", src)
                self.assertNotIn(f".{bad} import", src)
                self.assertNotIn(f"loopn.{bad}", src)


if __name__ == "__main__":
    unittest.main()
