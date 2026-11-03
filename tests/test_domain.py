import ast
import copy
import hashlib
import sys
import unittest
from pathlib import Path

import loopn
from loopn import store
from loopn.domain.canonical import encode, fingerprint
from loopn.domain.manifest import InvalidManifest, validate_manifest

DOMAIN = Path(loopn.__file__).parent / "domain"


def good():
    return {
        "tasks": [
            {"id": "a", "kind": "code", "depends_on": [], "acceptance": "ok"},
            {"id": "b", "kind": "investigation", "depends_on": ["a"], "acceptance": "ok"},
        ],
        "scope": {"paths": ["x"]},
        "limits": {"max_attempts": 2, "runtime_seconds": 60},
    }


class DomainImportTests(unittest.TestCase):
    def test_only_stdlib_and_domain_imports(self):
        files = list(DOMAIN.glob("*.py"))
        self.assertGreaterEqual(len(files), 3)
        siblings = {p.stem for p in files}
        for path in files:
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.ImportFrom) and node.level:
                    self.assertEqual(node.level, 1, path)
                    self.assertIn((node.module or "").split(".")[0], siblings, path)
                elif isinstance(node, ast.ImportFrom):
                    self.assertIn(node.module.split(".")[0], sys.stdlib_module_names, path)
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertIn(alias.name.split(".")[0], sys.stdlib_module_names, path)

    def test_compatible_exports(self):
        self.assertIs(store.encode, encode)
        self.assertIs(store.fingerprint, fingerprint)
        self.assertIs(store.validate_manifest, validate_manifest)
        self.assertIs(store.InvalidManifest, InvalidManifest)
        self.assertIs(loopn.InvalidManifest, InvalidManifest)
        self.assertTrue(issubclass(InvalidManifest, ValueError))


class CanonicalTests(unittest.TestCase):
    OBJ = {"b": [1, 2.5, None, True], "a": {"z": "é", "y": -0.0}}

    def test_fixed_bytes_and_hashes(self):
        self.assertEqual(encode(self.OBJ), '{"a":{"y":-0.0,"z":"\\u00e9"},"b":[1,2.5,null,true]}')
        self.assertEqual(fingerprint(self.OBJ),
                         "3e56e3e089f9a8f3ad883f0230a81867c8a7782e45361756982f95a04390a595")
        self.assertEqual(fingerprint({}),
                         "44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a")
        self.assertEqual(fingerprint(self.OBJ), hashlib.sha256(encode(self.OBJ).encode()).hexdigest())

    def test_key_order_irrelevant(self):
        self.assertEqual(encode({"a": 1, "b": 2}), encode({"b": 2, "a": 1}))

    def test_non_finite_rejected(self):
        for bad in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ValueError):
                encode({"x": bad})
        with self.assertRaises(TypeError):
            encode({"x": object()})


class ManifestTests(unittest.TestCase):
    def rejects(self, m, text=None):
        with self.assertRaises(InvalidManifest) as cm:
            validate_manifest(m)
        if text:
            self.assertIn(text, str(cm.exception))

    def test_accepts_valid(self):
        self.assertIsNone(validate_manifest(good()))

    def test_top_level(self):
        self.rejects([], "expected tasks")
        m = good(); m["extra"] = 1
        self.rejects(m, "expected tasks")
        m = good(); m["tasks"] = []
        self.rejects(m, "1-100")
        m = good(); m["scope"] = {}
        self.rejects(m, "scope is required")

    def test_task_count_boundary(self):
        m = good()
        m["tasks"] = [{"id": f"t{i}", "kind": "code", "depends_on": [], "acceptance": "x"} for i in range(100)]
        validate_manifest(m)
        m["tasks"].append({"id": "t100", "kind": "code", "depends_on": [], "acceptance": "x"})
        self.rejects(m, "1-100")

    def test_limits(self):
        for attempts, runtime, ok in ((1, 1, True), (3, 3600, True), (0, 60, False), (4, 60, False),
                                      (1, 0, False), (1, 3601, False), (True, 60, False), (1, 60.0, False)):
            m = good(); m["limits"] = {"max_attempts": attempts, "runtime_seconds": runtime}
            if ok:
                validate_manifest(m)
            else:
                self.rejects(m, "bounded")
        m = good(); m["limits"] = {"max_attempts": 1}
        self.rejects(m, "bounded")
        m = good(); m["limits"] = []
        self.rejects(m, "bounded")

    def test_task_fields_and_ids(self):
        m = good(); m["tasks"][0]["extra"] = 1
        self.rejects(m, "task fields")
        m = good(); m["tasks"][1]["id"] = "a"
        self.rejects(m, "duplicate")
        for bad in ("", "x" * 81, "a b", "é", 5):
            m = good(); m["tasks"][0]["id"] = bad
            self.rejects(m, "invalid or duplicate")
        m = good(); m["tasks"][0]["id"] = "x" * 80; m["tasks"][1]["depends_on"] = ["x" * 80]
        validate_manifest(m)
        m = good(); m["tasks"][0]["kind"] = "shell"
        self.rejects(m, "kind")
        m = good(); m["tasks"][0]["acceptance"] = "  "
        self.rejects(m, "acceptance")

    def test_dependencies(self):
        m = good(); m["tasks"][1]["depends_on"] = ["a", "a"]
        self.rejects(m, "invalid dependencies")
        m = good(); m["tasks"][1]["depends_on"] = [1]
        self.rejects(m, "invalid dependencies")
        m = good(); m["tasks"][1]["depends_on"] = ["zz"]
        self.rejects(m, "unknown dependency")

    def test_cycles(self):
        m = good(); m["tasks"][0]["depends_on"] = ["b"]
        self.rejects(m, "cycle")
        m = good(); m["tasks"][0]["depends_on"] = ["a"]
        self.rejects(m, "cycle")

    def test_non_finite_values(self):
        m = good(); m["scope"] = {"x": float("nan")}
        self.rejects(m, "noncanonical")
        m = good(); m["scope"] = {"x": object()}
        self.rejects(m, "noncanonical")

    def test_input_not_mutated(self):
        m = good(); before = copy.deepcopy(m)
        validate_manifest(m)
        self.assertEqual(m, before)


if __name__ == "__main__":
    unittest.main()
