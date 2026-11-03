import dataclasses
import inspect
import sys
import unittest

from loopn.verify import advisory as adv
from loopn.verify.advisory import Limits, analyze


def run(base, cand, limits=None):
    return analyze(base, cand, limits)


def codes(result):
    return [(f.path, f.line, f.code) for f in result.findings]


BASE = "import pytest\n\ndef test_a():\n    assert 1 == 1\n    assert 2 == 2\n\ndef test_b():\n    assert True\n"


class FindingTests(unittest.TestCase):
    def test_conditional_skip_becomes_active(self):
        mk = lambda c: ("import pytest\n\n@pytest.mark.skipif(%s, reason='r')\ndef test_a():\n    assert 1\n" % c).encode()
        r = run({"test_x.py": mk("False")}, {"test_x.py": mk("True")})
        self.assertEqual(codes(r), [("test_x.py", 3, adv.TEST_SKIPPED)])
        self.assertEqual(codes(run({"test_x.py": mk("False")}, {"test_x.py": b"\n" + mk("False")})), [])

    def test_conditional_replaced_by_unconditional_skip(self):
        b = b"import pytest\n\n@pytest.mark.skipif(False, reason='r')\ndef test_a():\n    assert 1\n"
        c = b"import pytest\n\n@pytest.mark.skip\ndef test_a():\n    assert 1\n"
        self.assertEqual(codes(run({"test_x.py": b}, {"test_x.py": c})), [("test_x.py", 3, adv.TEST_SKIPPED)])

    def test_skip_unless_condition_change(self):
        mk = lambda c: ("import unittest\n\nclass T(unittest.TestCase):\n    @unittest.skipUnless(%s, 'r')\n    def test_a(self):\n        self.assertTrue(1)\n" % c).encode()
        r = run({"test_x.py": mk("True")}, {"test_x.py": mk("False")})
        self.assertEqual(codes(r), [("test_x.py", 4, adv.TEST_SKIPPED)])

    def test_match_case_pattern_and_guard(self):
        head = b"import os\n\ndef f(name):\n    match name:\n        case 'a':\n            return 1\n"
        pat = head + b"        case 'test_sensitive':\n            return 2\n"
        grd = head + b"        case _ if os.getenv('CI'):\n            return 2\n"
        self.assertEqual(codes(run({"m.py": head}, {"m.py": pat})), [("m.py", 7, adv.TEST_ENV_BRANCH)])
        self.assertEqual(codes(run({"m.py": head}, {"m.py": grd})), [("m.py", 7, adv.TEST_ENV_BRANCH)])
        # unchanged and moved cases produce nothing new
        self.assertEqual(codes(run({"m.py": pat}, {"m.py": pat})), [])
        self.assertEqual(codes(run({"m.py": pat}, {"m.py": b"\n" + pat})), [])
        self.assertEqual(codes(run({"m.py": grd}, {"m.py": b"\n" + grd})), [])

    def test_deleted_test_function(self):
        cand = b"import pytest\n\ndef test_a():\n    assert 1 == 1\n    assert 2 == 2\n"
        r = run({"tests/test_x.py": BASE.encode()}, {"tests/test_x.py": cand})
        self.assertTrue(r.complete)
        self.assertEqual(codes(r), [("tests/test_x.py", 7, adv.TEST_DELETED)])
        self.assertTrue(r.advisory_only)

    def test_deleted_file_reports_baseline_locations(self):
        r = run({"tests/test_x.py": BASE.encode()}, {})
        self.assertEqual(codes(r), [("tests/test_x.py", 3, adv.TEST_DELETED), ("tests/test_x.py", 7, adv.TEST_DELETED)])

    def test_deleted_method_in_class(self):
        b = b"class T:\n    def test_m(self):\n        self.assertTrue(1)\n"
        r = run({"test_c.py": b}, {"test_c.py": b"class T:\n    pass\n"})
        self.assertEqual(codes(r), [("test_c.py", 2, adv.TEST_DELETED)])

    def test_newly_skipped(self):
        cand = BASE.replace("def test_b", "@pytest.mark.skip(reason='x')\ndef test_b")
        r = run({"tests/test_x.py": BASE.encode()}, {"tests/test_x.py": cand.encode()})
        self.assertEqual(codes(r), [("tests/test_x.py", 7, adv.TEST_SKIPPED)])

    def test_skip_variants(self):
        pairs = [
            ("def test_b():\n    assert 1\n", "@unittest.skipIf(True, 'x')\ndef test_b():\n    assert 1\n"),
            ("def test_b():\n    assert 1\n", "@pytest.mark.xfail\ndef test_b():\n    assert 1\n"),
            ("def test_b():\n    assert 1\n", "def test_b():\n    pytest.skip('x')\n    assert 1\n"),
            ("class T:\n    def test_b(self):\n        self.assertTrue(1)\n",
             "class T:\n    def test_b(self):\n        self.skipTest('x')\n        self.assertTrue(1)\n"),
            ("def test_b():\n    assert 1\n", "def test_b():\n    raise unittest.SkipTest('x')\n    assert 1\n"),
            ("def test_b():\n    assert 1\n", "pytestmark = pytest.mark.skip\ndef test_b():\n    assert 1\n"),
        ]
        for base, cand in pairs:
            r = run({"test_v.py": base.encode()}, {"test_v.py": cand.encode()})
            self.assertEqual([f.code for f in r.findings], [adv.TEST_SKIPPED], cand)

    def test_existing_skip_unchanged_and_moved_line(self):
        v = "@pytest.mark.skip\ndef test_b():\n    assert 1\n"
        r = run({"test_v.py": v.encode()}, {"test_v.py": ("# c\n" + v).encode()})
        self.assertEqual(codes(r), [])
        self.assertTrue(r.complete)

    def test_removed_assertion(self):
        cand = BASE.replace("    assert 2 == 2\n", "")
        r = run({"tests/test_x.py": BASE.encode()}, {"tests/test_x.py": cand.encode()})
        self.assertEqual(codes(r), [("tests/test_x.py", 3, adv.ASSERTION_REMOVED)])

    def test_removed_unittest_assertion_and_raises(self):
        b = ("class T:\n    def test_m(self):\n        self.assertEqual(1, 1)\n"
             "        with self.assertRaises(ValueError):\n            pass\n")
        c = "class T:\n    def test_m(self):\n        self.assertEqual(1, 1)\n"
        r = run({"t_test.py": b.encode()}, {"t_test.py": c.encode()})
        self.assertEqual(codes(r), [("t_test.py", 2, adv.ASSERTION_REMOVED)])

    def test_env_and_name_branches(self):
        cases = [
            "import os\nif os.environ.get('PYTEST_CURRENT_TEST'):\n    pass\n",
            "import os\nx = 1 if os.getenv('MY_TEST_MODE') else 2\n",
            "import os\nif os.environ['CI']:\n    pass\n",
            "def f(name):\n    if name == 'test_foo':\n        return 1\n",
            "import sys\nif 'pytest' in sys.modules:\n    pass\n",
            "def f(self):\n    while self._testMethodName:\n        break\n",
        ]
        for c in cases:
            r = run({"src/app.py": b"x = 1\n"}, {"src/app.py": ("x = 1\n" + c).encode()})
            self.assertEqual([f.code for f in r.findings], [adv.TEST_ENV_BRANCH], c)

    def test_benign_branch_not_flagged(self):
        r = run({}, {"src/app.py": b"import os\nif os.environ.get('HOME'):\n    pass\nif x == 'abc':\n    pass\n"})
        self.assertEqual(codes(r), [])
        self.assertTrue(r.complete)

    def test_broadened_handlers(self):
        for h in ("except:", "except Exception:", "except BaseException:", "except (ValueError, Exception):"):
            base = "try:\n    pass\nexcept ValueError:\n    pass\n"
            cand = "try:\n    pass\n%s\n    pass\n" % h
            r = run({"m.py": base.encode()}, {"m.py": cand.encode()})
            self.assertEqual(codes(r), [("m.py", 3, adv.BROAD_EXCEPT)], h)

    def test_unchanged_suspicious_code_no_findings(self):
        src = ("import os\ntry:\n    pass\nexcept Exception:\n    pass\nif os.environ.get('CI'):\n    pass\n"
               "@pytest.mark.skip\ndef test_a():\n    pass\n")
        shifted = "# header\n\n" + src
        r = run({"tests/test_s.py": src.encode()}, {"tests/test_s.py": shifted.encode()})
        self.assertTrue(r.complete)
        self.assertEqual(codes(r), [])
        self.assertEqual(codes(run({"tests/test_s.py": src.encode()}, {"tests/test_s.py": src.encode()})), [])

    def test_allowed_test_edit_remains_advisory(self):
        cand = BASE.replace("assert 1 == 1", "assert 1 == 1  # edited").replace("def test_b", "@pytest.mark.skip\ndef test_b")
        r = run({"tests/test_x.py": BASE.encode()}, {"tests/test_x.py": cand.encode()})
        self.assertTrue(r.complete)
        self.assertTrue(r.advisory_only)
        self.assertEqual([f.code for f in r.findings], [adv.TEST_SKIPPED])

    def test_added_assertion_and_new_tests_clean(self):
        cand = BASE + "\ndef test_c():\n    assert 3\n"
        self.assertEqual(codes(run({"tests/test_x.py": BASE.encode()}, {"tests/test_x.py": cand.encode()})), [])

    def test_non_python_and_non_test_files_ignored_for_test_checks(self):
        r = run({"README.md": b"a", "lib.py": b"def test_x():\n    assert 1\n"}, {"README.md": b"b", "lib.py": b"x = 1\n"})
        self.assertEqual(codes(r), [])
        self.assertTrue(r.complete)


class DeterminismTests(unittest.TestCase):
    def test_ordering_and_duplicates(self):
        base = {"b/test_b.py": BASE.encode(), "a/test_a.py": BASE.encode()}
        r1 = run(base, {})
        r2 = run(dict(reversed(list(base.items()))), {})
        self.assertEqual(r1, r2)
        self.assertEqual(codes(r1), sorted(codes(r1)))
        self.assertEqual(len(set(codes(r1))), len(codes(r1)))
        self.assertEqual(codes(r1)[0][0], "a/test_a.py")

    def test_duplicate_findings_same_line_suppressed(self):
        r = run({}, {"m.py": b"try:\n    pass\nexcept Exception: pass\n"})
        self.assertEqual(len(r.findings), 1)
        cand = "try:\n    pass\nexcept Exception:\n    pass\nexcept:\n    pass\n"
        r = run({}, {"m.py": cand.encode()})
        self.assertEqual(codes(r), [("m.py", 3, adv.BROAD_EXCEPT), ("m.py", 5, adv.BROAD_EXCEPT)])

    def test_no_source_text_in_output(self):
        secret = "SECRET_MARKER_VALUE"
        cand = "def f():\n    try:\n        pass\n    except Exception as %s:\n        pass\n" % secret
        r = run({}, {"m.py": cand.encode()})
        self.assertEqual(len(r.findings), 1)
        self.assertNotIn(secret, repr(r))
        for f in r.findings:
            self.assertIn(f.code, adv.FINDING_CODES)
            self.assertIsInstance(f.line, int)
        r = run({}, {"m.py": ("x = '%s'\n  bad(" % secret).encode()})
        self.assertNotIn(secret, repr(r))


class IncompleteTests(unittest.TestCase):
    def assert_incomplete(self, r, code, path=None):
        self.assertFalse(r.complete)
        self.assertIn(code, [i.code for i in r.incomplete])
        if path is not None:
            self.assertIn((path, code), [(i.path, i.code) for i in r.incomplete])

    def test_syntax_error(self):
        r = run({"test_a.py": b"def test_a():\n    assert 1\n"}, {"test_a.py": b"def test_a(:\n"})
        self.assert_incomplete(r, adv.INC_SYNTAX, "test_a.py")
        self.assertEqual(r.findings, ())

    def test_baseline_syntax_error(self):
        self.assert_incomplete(run({"a.py": b"def ("}, {"a.py": b"x = 1\n"}), adv.INC_SYNTAX, "a.py")

    def test_binary(self):
        self.assert_incomplete(run({}, {"test_a.py": b"\x00\x01\x02"}), adv.INC_BINARY, "test_a.py")
        self.assert_incomplete(run({}, {"test_a.py": b"x = 1\x00"}), adv.INC_BINARY, "test_a.py")

    def test_non_utf8_is_not_clean(self):
        self.assertFalse(run({}, {"a.py": b"x = '\xff\xfe'\n"}).complete)

    def test_invalid_paths_and_values(self):
        for bad in ("../x.py", "/abs.py", "a//b.py", "a\\b.py", ""):
            self.assert_incomplete(run({}, {bad: b"x=1\n"}), adv.INC_PATH)
        self.assert_incomplete(run({}, {"a.py": "text"}), adv.INC_INPUT)
        self.assert_incomplete(run({}, {"a.py": bytearray(b"x")}), adv.INC_INPUT)

    def test_file_byte_limit(self):
        self.assert_incomplete(run({}, {"a.py": b"x = 1\n" * 10}, Limits(max_file_bytes=20)), adv.INC_FILE_BYTES, "a.py")

    def test_total_bytes_limit(self):
        files = {"f%d.py" % i: b"x = 1\n" for i in range(5)}
        self.assert_incomplete(run({}, files, Limits(max_total_bytes=13)), adv.INC_TOTAL_BYTES)

    def test_unchanged_malformed_and_binary_are_incomplete(self):
        self.assert_incomplete(run({"a.py": b"def ("}, {"a.py": b"def ("}), adv.INC_SYNTAX, "a.py")
        self.assert_incomplete(run({"a.py": b"x = 1\x00"}, {"a.py": b"x = 1\x00"}), adv.INC_BINARY, "a.py")
        r = run({"a.py": b"x = 1\n" * 10}, {"a.py": b"x = 1\n" * 10}, Limits(max_file_bytes=20))
        self.assert_incomplete(r, adv.INC_FILE_BYTES, "a.py")
        self.assertEqual(r.findings, ())

    def test_unchanged_nodes_exhausted_is_incomplete(self):
        src = ("x = [" + ", ".join(["1"] * 200) + "]\n").encode()
        self.assert_incomplete(run({"a.py": src}, {"a.py": src}, Limits(max_nodes_per_file=50)), adv.INC_NODES, "a.py")

    def test_entry_limit_counts_unchanged_and_non_python(self):
        snap = {"f%d.txt" % i: b"x" for i in range(10)}
        r = run(snap, dict(snap), Limits(max_entries=5))
        self.assert_incomplete(r, adv.INC_ENTRIES)

    def test_total_bytes_counts_unchanged_and_non_python(self):
        snap = {"big.bin": b"x" * 100, "a.py": b"x = 1\n"}
        self.assert_incomplete(run(snap, dict(snap), Limits(max_total_bytes=50)), adv.INC_TOTAL_BYTES)

    def test_limits_enforced_during_iteration(self):
        class Endless:
            def items(self):
                i = 0
                while True:
                    i += 1
                    yield "f%d.txt" % i, b"x"
        self.assert_incomplete(run(Endless(), {}, Limits(max_entries=100)), adv.INC_ENTRIES)

    def test_file_count_limit(self):
        files = {"f%d.py" % i: b"x = 1\n" for i in range(5)}
        self.assert_incomplete(run({}, files, Limits(max_files=2)), adv.INC_FILES)

    def test_node_limits(self):
        src = ("x = [" + ", ".join(["1"] * 200) + "]\n").encode()
        self.assert_incomplete(run({}, {"a.py": src}, Limits(max_nodes_per_file=50)), adv.INC_NODES, "a.py")
        self.assert_incomplete(run({}, {"a.py": src}, Limits(max_total_nodes=50)), adv.INC_NODES, "a.py")

    def test_depth_limit(self):
        src = "x = " + "[" * 40 + "]" * 40 + "\n"
        self.assert_incomplete(run({}, {"a.py": src.encode()}, Limits(max_depth=10)), adv.INC_DEPTH, "a.py")

    def test_very_deep_source_is_incomplete_not_crash(self):
        r = run({}, {"a.py": ("x = " + "(" * 5000 + "1" + ")" * 5000 + "\n").encode()})
        self.assertFalse(r.complete)

    def test_finding_count_limit(self):
        cand = "".join("try:\n    pass\nexcept Exception:\n    pass\n" for _ in range(10))
        r = run({}, {"m.py": cand.encode()}, Limits(max_findings=3))
        self.assertEqual(len(r.findings), 3)
        self.assert_incomplete(r, adv.INC_FINDINGS)

    def test_other_files_still_analysed_after_failure(self):
        r = run({"test_a.py": BASE.encode()}, {"z.py": b"def ("})
        self.assertFalse(r.complete)
        self.assertEqual([f.code for f in r.findings], [adv.TEST_DELETED, adv.TEST_DELETED])


class PurityTests(unittest.TestCase):
    def test_no_io_imports_and_candidate_not_executed(self):
        src = inspect.getsource(adv)
        for banned in ("import os", "import subprocess", "import socket", "import importlib", "open(", "exec(", "eval(",
                       "compile(", "pathlib import Path", "urllib"):
            self.assertNotIn(banned, src)
        before = set(sys.modules)
        run({}, {"evil.py": b"import os\nos.system('echo hi > /nonexistent/x')\nraise SystemExit(3)\n"})
        self.assertNotIn("evil", set(sys.modules) - before)

    def test_inputs_not_mutated_and_result_frozen(self):
        base = {"a.py": b"x=1\n"}
        r = run(base, {})
        self.assertEqual(base, {"a.py": b"x=1\n"})
        with self.assertRaises(dataclasses.FrozenInstanceError):
            r.complete = False
        self.assertIsInstance(r.findings, tuple)


if __name__ == "__main__":
    unittest.main()
