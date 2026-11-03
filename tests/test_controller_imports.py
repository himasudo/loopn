import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SCRIPT = r'''
import sys, os
first, db = sys.argv[1], sys.argv[2]
__import__(first)
import loopn, loopn.store, loopn.controller
from loopn.store import SQLiteStore, BusyController
C = loopn.controller.Controller
assert C.__module__ == "loopn.controller", C.__module__
assert loopn.Controller is C and loopn.store.Controller is C
from loopn.store import Controller as FromStore
assert FromStore is C and issubclass(C, SQLiteStore)
c = C(db)
assert isinstance(c, SQLiteStore) and c.generation == 1
try:
    C(db)
except BusyController:
    pass
else:
    raise SystemExit("second controller not fenced")
c.close()
c2 = C(db)
assert c2.generation == 2
c2.close()
print("ok")
'''


class ControllerImportTests(unittest.TestCase):
    def run_first(self, first):
        with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
            os.chmod(tmp, 0o700)
            env = dict(os.environ, PYTHONPATH=str(ROOT))
            proc = subprocess.run([sys.executable, "-c", SCRIPT, first, os.path.join(tmp, "db.sqlite")],
                                  capture_output=True, text=True, env=env, cwd=tmp, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "ok")

    def test_import_loopn_first(self):
        self.run_first("loopn")

    def test_import_store_first(self):
        self.run_first("loopn.store")

    def test_import_controller_first(self):
        self.run_first("loopn.controller")


if __name__ == "__main__":
    unittest.main()
