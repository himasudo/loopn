import unittest

from loopn.engineering.profile import RepositoryProfile
from loopn.publish.ci import CIPolicy, RequiredCheck
from loopn.sandbox.workspace import (BoundaryError, Candidate, DEFAULT_SOURCE_POLICY, FrozenTree, HardGateFailure,
                                     PathPolicy, ReviewRequired, SourceFile, gate_change)
from loopn.engineering.verification import VerificationProfile
from loopn.verify.scope import ScopeError, ScopeRules, scope_rules

ALLOWED = ("src/", "tests/", "run.sh", "docs/x.md", "Makefile")


def tree(*files):
    return FrozenTree(tuple(SourceFile(*f) for f in files))


BASE = tree(("src/a.py", b"1\n"), ("tests/test_a.py", b"ok\n"), ("run.sh", b"#!/bin/sh\n", 0o100644),
            ("docs/x.md", b"d\n"), ("Makefile", b"all:\n"), ("other.txt", b"o\n"))
POLICY = PathPolicy(ALLOWED)


NAMES = {"src__a_py": "src/a.py", "tests__test_a_py": "tests/test_a.py", "run_sh": "run.sh", "docs__x_md": "docs/x.md",
         "other_txt": "other.txt", "src__new_sh": "src/new.sh"}


def after(**changes):
    files = {f.path: (f.path, f.content, f.mode) for f in BASE.files}
    for path, value in changes.items():
        path = NAMES.get(path, path)
        if value is None:
            files.pop(path, None)
        else:
            files[path] = (path,) + value
    return tree(*files.values())


def rules(**kw):
    return ScopeRules(ALLOWED, kw.pop("protected", ("docs/**",)), **kw)


class RulesTests(unittest.TestCase):
    def test_syntax_fails_closed(self):
        for bad in ({"paths": ["src/*.py"]}, {"paths": []}, {"paths": ["a"], "network": "all"}, {"paths": "src"}, [], {}):
            with self.subTest(bad=bad), self.assertRaises(ScopeError):
                scope_rules(bad)
        for pattern in ("a[b]", "{a,b}", "/abs", "a/../b", "a\\b", "", "a//b", "!x", "a\n"):
            with self.subTest(pattern=pattern), self.assertRaises(ScopeError):
                ScopeRules(("a",), (pattern,))
        with self.assertRaises(ScopeError):
            ScopeRules(("a",), ("x", "x"))
        with self.assertRaises(ScopeError):
            ScopeRules(("a",), (), allow_test_edits="yes")

    def test_protected_matching(self):
        r = ScopeRules(("src/",), ("docs/**", "*.lock", "ci/?.yml", "LICENSE"))
        for path in ("docs/a/b.md", "DOCS/a.md", "x.lock", "ci/a.yml", "LICENSE", "LICENSE/sub"):
            self.assertTrue(r.is_protected(path), path)
        for path in ("a/x.lock", "ci/ab.yml", "docsx/a", "LICENSE2", "src/a.py"):
            self.assertFalse(r.is_protected(path), path)

    def test_identity_binds_every_field(self):
        base = ScopeRules(("src/",)).identity
        for other in (ScopeRules(("src/", "a")), ScopeRules(("src/",), ("x",)), ScopeRules(("src/",), (), True),
                      ScopeRules(("src/",), (), False, True)):
            self.assertNotEqual(base, other.identity)


class GateTests(unittest.TestCase):
    def code(self, frozen, r):
        with self.assertRaises(HardGateFailure) as ctx:
            gate_change(BASE, frozen, POLICY, r)
        return ctx.exception.code

    def test_legacy_gate_unchanged(self):
        self.assertEqual(gate_change(BASE, after(src__a_py=(b"2\n", 0o100644)), POLICY), ("src/a.py",))
        with self.assertRaises(ReviewRequired):
            gate_change(BASE, after(tests__test_a_py=(b"x\n", 0o100644)), POLICY)
        self.assertEqual(gate_change(BASE, after(run_sh=(b"#!/bin/sh\n", 0o100755)), PathPolicy(ALLOWED)), ("run.sh",))

    def test_scope_protected_and_mode_are_hard_failures(self):
        self.assertEqual(self.code(after(other_txt=(b"x\n", 0o100644)), rules()), "scope")
        self.assertEqual(self.code(after(docs__x_md=(b"x\n", 0o100644)), rules()), "protected-path")
        self.assertEqual(self.code(after(docs__x_md=None), rules()), "protected-path")
        self.assertEqual(self.code(after(run_sh=(b"#!/bin/sh\n", 0o100755)), rules()), "executable-mode")
        self.assertEqual(self.code(after(src__new_sh=(b"x\n", 0o100755)), rules()), "executable-mode")
        self.assertEqual(self.code(after(src__a_py=(b"1\n", 0o100755)), rules(allow_test_edits=True)), "executable-mode")

    def test_permitted_mode_change_passes(self):
        out = gate_change(BASE, after(run_sh=(b"#!/bin/sh\n", 0o100755)), POLICY, rules(allow_mode_changes=True))
        self.assertEqual(out, ("run.sh",))

    def test_test_edits_need_explicit_permission(self):
        frozen = after(tests__test_a_py=(b"x\n", 0o100644))
        with self.assertRaises(ReviewRequired):
            gate_change(BASE, frozen, POLICY, rules())
        self.assertEqual(gate_change(BASE, frozen, POLICY, rules(allow_test_edits=True)), ("tests/test_a.py",))

    def test_permission_is_narrow(self):
        r = rules(allow_test_edits=True)
        with self.assertRaises(ReviewRequired):  # build files still need review
            gate_change(BASE, after(Makefile=(b"x\n", 0o100644)), POLICY, r)
        with self.assertRaises(ReviewRequired):  # deletions still need review
            gate_change(BASE, after(tests__test_a_py=None), POLICY, r)
        with self.assertRaises(ReviewRequired):  # no change
            gate_change(BASE, BASE, POLICY, r)
        self.assertEqual(self.code(after(other_txt=(b"x\n", 0o100644)), r), "scope")

    def test_config_and_ci_files_under_test_paths_stay_gated(self):
        policy = PathPolicy(("tests/", ".github/", "src/"))
        files = ("tests/pytest.ini", "tests/Makefile", "tests/AGENTS.md", "tests/conftest.py", ".github/workflows/test_ci.yml")
        base = tree(*[(p, b"o\n") for p in files])
        for path in files:
            changed = tree(*[(p, b"n\n" if p == path else b"o\n") for p in files])
            with self.assertRaises(ReviewRequired, msg=path):
                gate_change(base, changed, policy, ScopeRules(("tests/", ".github/"), (), True))

    def test_recursive_glob_covers_zero_directory_levels(self):
        r = ScopeRules(("src/",), ("src/**/critical.py",))
        for path in ("src/critical.py", "src/a/critical.py", "src/a/b/critical.py"):
            self.assertTrue(r.is_protected(path), path)
        self.assertFalse(r.is_protected("src/xcritical.py"))
        base = tree(("src/critical.py", b"1\n"))
        with self.assertRaises(HardGateFailure):
            gate_change(base, tree(("src/critical.py", b"2\n")), PathPolicy(("src/",)), r)

    def test_hard_failures_are_boundary_errors(self):
        self.assertTrue(issubclass(HardGateFailure, BoundaryError))

    def test_secret_and_size_checks_remain(self):
        with self.assertRaises(BoundaryError):
            SourceFile("src/k.py", b"ghp_" + b"A" * 20)
        with self.assertRaises(BoundaryError):
            SourceFile("src/b.bin", b"\0\1")

    def test_candidate_identity_binds_rules_only_when_present(self):
        from tests.test_engineering import envelope
        env = envelope()
        frozen = after(src__a_py=(b"2\n", 0o100644))
        mk = lambda r: Candidate(env, BASE, frozen, POLICY, ("src/a.py",), True, r)
        legacy = Candidate(env, BASE, frozen, POLICY, ("src/a.py",), True)
        self.assertEqual(mk(None).identity, legacy.identity)
        self.assertNotEqual(mk(rules()).identity, legacy.identity)
        self.assertNotEqual(mk(rules()).identity, mk(rules(allow_test_edits=True)).identity)


class ProfileBindingTests(unittest.TestCase):
    def test_profile_identity_binding(self):
        v = VerificationProfile((("true",),), "sha256:" + "a" * 64, test_config_digest="d" * 64)
        ci = CIPolicy.simple((RequiredCheck("ci", 1),), 60)
        mk = lambda **kw: RepositoryProfile(1, "o/r", "main", POLICY, v, ci, **kw)
        self.assertNotIn("verification_policy_digest", mk().document)
        r = ScopeRules(ALLOWED)
        self.assertNotEqual(mk().identity, mk(verification_policy_digest="a" * 64, scope_rules_digest=r.identity,
                                            baseline_tree="c" * 40, scope_rules=r).identity)
        with self.assertRaises(BoundaryError):
            mk(verification_policy_digest="bad")


if __name__ == "__main__":
    unittest.main()
