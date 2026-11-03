import itertools
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAMES = ("CINotReady", "Check", "CIPolicy", "CIReceipt", "CISnapshot", "Job", "MODES", "PRRevision",
         "RequiredCheck", "RequiredJob", "Run", "decode_ci_policy", "evaluate_ci", "receipt_satisfies")

SCRIPT = r'''
import sys, importlib
for name in sys.argv[1:]:
    importlib.import_module(name)
import loopn.publish.ci as P, loopn.engineering.ci as L
from loopn.engineering.contracts import BoundaryError
for n in %r:
    assert getattr(P, n) is getattr(L, n), n
    if callable(getattr(P, n)):
        assert getattr(P, n).__module__ == "loopn.publish.ci", n
assert issubclass(P.CINotReady, BoundaryError)
print("ok")
''' % (NAMES,)

MODULES = ["loopn", "loopn.publish", "loopn.publish.ci", "loopn.engineering.ci"]

# Values computed from the pre-extraction loopn/engineering/ci.py.
STRICT_DOC = {"required": [{"workflow_id": 10, "workflow_path": ".github/workflows/verify.yml",
                            "workflow_blob_sha": "a" * 40, "app_id": 99, "event": "pull_request",
                            "name": "tests", "checkout": "head"}], "max_age_seconds": 120}
STRICT_ID = "b5f2c0a38da35df8bb26a5b63119683d3c98035c469ee420e64a44ec8426177e"
SIMPLE_ID = "a0936e006eebbcf7cfab938ebd85100454d098648fe26f1ddc50d4ac91405537"
SIMPLE1_ID = "f242f12d34efecbe518c090849467a8fa0e76313616371c9ed8805bf96bb4b91"
STRICT_RECEIPT_ID = "b6d64cc67109de9728cc1e60f7073fae287db56d2c97f9b8487e0438314acace"
SIMPLE_RECEIPT_ID = "d2bb0f347f262d6da6be956cf0b703d48f8832058ed5f16b80ad8d3bb4c26b46"


class PublishCIImportTests(unittest.TestCase):
    def test_import_orders_in_fresh_processes(self):
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        for r in (1, 2, 3, 4):
            for order in itertools.permutations(MODULES, r):
                with self.subTest(order=order):
                    proc = subprocess.run([sys.executable, "-c", SCRIPT, *order], capture_output=True,
                                          text=True, env=env, cwd=str(ROOT), timeout=60)
                    self.assertEqual(proc.returncode, 0, f"{order}: {proc.stderr}")
                    self.assertEqual(proc.stdout.strip(), "ok")

    def test_legacy_module_is_exports_only(self):
        src = (ROOT / "loopn" / "engineering" / "ci.py").read_text()
        self.assertNotIn("\nclass ", src)
        self.assertNotIn("\ndef ", src)
        self.assertGreaterEqual((ROOT / "loopn" / "publish" / "ci.py").read_text().count("\nclass "), 8)

    def test_pinned_policy_documents_and_receipt_identities(self):
        from loopn.engineering.ci import (CIPolicy, CIReceipt, PRRevision, RequiredCheck, RequiredJob,
                                          decode_ci_policy)
        strict = CIPolicy((RequiredJob(10, ".github/workflows/verify.yml", "a" * 40, 99, "pull_request", "tests"),))
        simple = CIPolicy.simple([RequiredCheck("tests", 99), RequiredCheck("lint", 98)], 60)
        one = CIPolicy.simple([RequiredCheck("tests", 99)], 60)
        self.assertEqual(strict.document, STRICT_DOC)
        self.assertEqual(strict.identity, STRICT_ID)
        self.assertEqual(simple.document, {"mode": "simple", "checks": [{"name": "tests", "app_id": 99},
                                           {"name": "lint", "app_id": 98}], "max_age_seconds": 60})
        self.assertEqual(simple.identity, SIMPLE_ID)
        self.assertEqual(one.identity, SIMPLE1_ID)
        for policy in (strict, simple):
            self.assertEqual(decode_ci_policy(json.loads(json.dumps(policy.document))), policy)
        rev = PRRevision(101, 1, "7" * 40, "6" * 40)
        self.assertEqual(CIReceipt(rev, strict.identity, ((20, 1, 40, 50),), 1000., True).identity, STRICT_RECEIPT_ID)
        self.assertEqual(CIReceipt(rev, one.identity, ((50,),), 1000., True, "simple").identity, SIMPLE_RECEIPT_ID)


if __name__ == "__main__":
    unittest.main()
