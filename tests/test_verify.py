"""verify.check_changes on its own: which paths are refused, and in which spellings."""
import unittest

from loopn import verify

POLICY = {"max_files": 20, "max_file_bytes": 1000, "protected": [".github/**", "tests/**", ".gitmodules"]}


class Repo:
    """Just enough of loopn.gitio.Repo for check_changes: some added files, all plain."""

    def __init__(self, paths):
        self.paths = paths

    def changes(self, base, tree):
        return [("A", path) for path in self.paths]

    def entries(self, tree):
        return {path: ("100644", "sha", 10) for path in self.paths}

    def blob(self, sha):
        return b"x = 1\n"


def check(path, scope=("**",), protected=None):
    policy = POLICY if protected is None else {**POLICY, "protected": protected}
    return verify.check_changes(Repo([path]), "base", "tree", {"paths": list(scope)}, policy)


class ProtectedPaths(unittest.TestCase):
    def refused(self, paths, **kwargs):
        for path in paths:
            with self.subTest(path=path):
                self.assertEqual(check(path, **kwargs), "protected path: " + path)

    def test_a_path_the_policy_names_is_refused(self):
        self.refused(["tests/test_calc.py", "tests/deep/er/test_calc.py", ".github/workflows/ci.yml", ".gitmodules"])

    def test_letter_case_makes_no_difference(self):
        self.refused(["Tests/test_calc.py", "TESTS/a/b.py", ".GitHub/workflows/ci.yml", ".GITHUB/workflows/ci.yml",
                      ".GITMODULES"])

    def test_another_unicode_spelling_makes_no_difference(self):
        self.refused(["t​ests/a.py",                  # a zero-width space inside the name
                      "ｔests/a.py",                   # a fullwidth t
                      ".gith‌ub/workflows/ci.yml",    # a zero-width non-joiner
                      "te­sts/a.py"])                 # a soft hyphen

    def test_every_spelling_of_dot_git_is_refused_in_any_directory(self):
        self.refused([".git/config", "src/.git/config", "src/.GIT/config", "src/.Git/hooks/pre-commit",
                      "src/.git./config", "src/.git /config", "src/.git::$INDEX_ALLOCATION/config",
                      "src/git~1/config", "src/GIT~1/config", "src/.g‌it/config", "src/.﻿git/config",
                      "src/．git/config"])

    def test_dot_git_is_refused_when_the_policy_protects_nothing(self):
        self.refused(["src/.GIT/config"], protected=[])

    def test_a_pattern_written_in_capitals_protects_every_spelling(self):
        self.refused(["Docs/a.md", "docs/a.md", "DOCS/A.md"], protected=["Docs/**"])

    def test_the_policy_decides_not_a_fixed_list(self):
        self.assertIsNone(check("tests/test_calc.py", protected=[]))
        self.assertIsNone(check("Tests/test_calc.py", protected=[".github/**"]))

    def test_names_that_only_look_similar_are_allowed(self):
        for path in ("src/calc.py", "src/.gitignore", "src/.gitkeep", "src/.github_notes.md", "src/gitlike/x.py",
                     "src/contests/a.py", "docs/tests_overview.md", "src/git~10/x.py", "src/.gitx/a.py"):
            with self.subTest(path=path):
                self.assertIsNone(check(path), path)

    def test_a_pattern_that_matches_the_exact_spelling_still_does(self):
        # Folding must only add to what is refused. "A" is outside [!a] exactly but not once folded.
        self.refused(["A/x"], protected=["[!a]*/x"])

    def test_protected_is_decided_before_scope(self):
        self.assertEqual(check("tests/a.py", scope=("src/**",)), "protected path: tests/a.py")
        self.assertEqual(check("Tests/a.py", scope=("src/**",)), "protected path: Tests/a.py")


class Scope(unittest.TestCase):
    def test_scope_is_matched_exactly(self):
        self.assertIsNone(check("src/calc.py", scope=("src/**",)))
        self.assertEqual(check("SRC/calc.py", scope=("src/**",)), "out of scope: SRC/calc.py")
        self.assertEqual(check("src/calc.py", scope=("SRC/**",)), "out of scope: src/calc.py")

    def test_nothing_is_in_scope_without_paths(self):
        self.assertEqual(verify.check_changes(Repo(["src/a.py"]), "b", "t", {}, POLICY), "out of scope: src/a.py")


if __name__ == "__main__":
    unittest.main()
