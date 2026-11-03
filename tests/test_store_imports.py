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
db = sys.argv[1]
before = set(os.listdir(os.path.dirname(db)))
for name in sys.argv[2:]:
    importlib.import_module(name)
assert set(os.listdir(os.path.dirname(db))) == before, "import initialised storage"
import loopn, loopn.store, loopn.store.base, loopn.store.sqlite, loopn.controller, loopn.migrations, loopn.domain
S = loopn.store
assert S.Store is S.base.Store and S.SQLiteStore is S.sqlite.SQLiteStore
assert S.Conflict is S.base.Conflict and S.BusyController is S.base.BusyController
assert S.sqlite.Conflict is S.Conflict and S.sqlite.BusyController is S.BusyController
assert issubclass(S.BusyController, S.Conflict)
assert loopn.SQLiteStore is S.SQLiteStore and loopn.Store is S.Store
assert loopn.Conflict is S.Conflict and loopn.BusyController is S.BusyController
assert S.encode is loopn.domain.encode and S.fingerprint is loopn.domain.fingerprint
assert S.validate_manifest is loopn.domain.validate_manifest
assert S.InvalidManifest is loopn.domain.InvalidManifest and loopn.InvalidManifest is S.InvalidManifest
assert S.SCHEMA is loopn.migrations.BASELINE_SCHEMA is S.sqlite.SCHEMA
assert S.migrate is loopn.migrations.migrate
C = loopn.controller.Controller
assert S.Controller is C is loopn.Controller and issubclass(C, S.SQLiteStore)
assert S.SQLiteStore.__module__ == "loopn.store.sqlite"
with S.SQLiteStore(db) as st:
    assert isinstance(st, S.Store)
print("ok")
'''

MODULES = ["loopn", "loopn.controller", "loopn.store", "loopn.store.sqlite"]


class StoreImportTests(unittest.TestCase):
    def run_order(self, order):
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            os.chmod(tmp, 0o700)
            env = dict(os.environ, PYTHONPATH=str(ROOT))
            proc = subprocess.run([sys.executable, "-c", SCRIPT, os.path.join(tmp, "db.sqlite"), *order],
                                  capture_output=True, text=True, env=env, cwd=tmp, timeout=60)
        self.assertEqual(proc.returncode, 0, f"{order}: {proc.stderr}")
        self.assertEqual(proc.stdout.strip(), "ok")

    def test_all_import_orders(self):
        for order in itertools.permutations(MODULES):
            with self.subTest(order=order):
                self.run_order(order)

    def test_base_has_no_loopn_dependencies(self):
        src = (ROOT / "loopn" / "store" / "base.py").read_text()
        self.assertNotIn("loopn", src.replace("Loopn", ""))
        self.assertNotIn("from .", src)

    def test_store_is_package(self):
        import loopn.store
        self.assertTrue(hasattr(loopn.store, "__path__"))
        self.assertFalse((ROOT / "loopn" / "store.py").exists())

    def test_runtime_conformance(self):
        from loopn import Store, SQLiteStore

        class Partial:
            generation = 0

            def tx(self): ...

        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            os.chmod(tmp, 0o700)
            with SQLiteStore(os.path.join(tmp, "db.sqlite")) as store:
                self.assertIsInstance(store, Store)
        self.assertNotIsInstance(Partial(), Store)
        self.assertNotIsInstance(object(), Store)

    def test_exception_identity(self):
        import loopn
        from loopn.store import base, sqlite
        self.assertIs(loopn.Conflict, base.Conflict)
        self.assertIs(sqlite.Conflict, base.Conflict)
        self.assertIs(sqlite.BusyController, base.BusyController)
        self.assertTrue(issubclass(base.BusyController, base.Conflict))


if __name__ == "__main__":
    unittest.main()
