"""Targeted product-policy counterexamples. No native execution or external services."""
import copy
import dataclasses
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from loopn.config import ProjectConfig, SourceConfig
from loopn.engineering.contracts import BoundaryError
from loopn.engineering.profile import RepositoryProfile, baseline_test_digest
from loopn.engineering.verification import (RecordedVerification, VerificationReceipt, verification_source)
from loopn.engineering.handoff import source_packet
from loopn.engineering.worker import WorkerService
from loopn.engineering.worker_daemon import decode_profile
from loopn.publish.ci import CIPolicy, RequiredCheck
from loopn.sandbox.workspace import (Candidate, FrozenTree, HardGateFailure, PathPolicy, ReviewRequired,
                                     SourceFile, SourcePolicy, _test_edit, gate_change)
from loopn.store import encode, fingerprint
from loopn.verify import scope as scope_module
from loopn.verify.config import TrustedVerificationInputs, verification_policy_from_project
from loopn.verify.scope import ScopeError, ScopeRules, decode_scope_rules, parse_scope, scope_rules


class CountedTuple(tuple):
    """Count component visits, independent of machine speed."""
    def __iter__(self):
        for item in super().__iter__():
            self.visits += 1
            yield item


class CountedText(str):
    def __iter__(self):
        for item in super().__iter__():
            self.visits += 1
            yield item


class F01MatcherRegressionTests(unittest.TestCase):
    def test_recursive_zero_levels_and_descendant_boundaries(self):
        rules = ScopeRules(("src/",), ("src/**/critical.py", "docs/", "ci/?.yml"))
        for path in ("src/critical.py", "src/a/b/critical.py", "SRC/a/CRITICAL.py", "docs/a/b", "ci/a.yml"):
            self.assertTrue(rules.is_protected(path), path)
        for path in ("src/xcritical.py", "src/a/critical.pyc", "docstrings/a", "ci/ab.yml", "ci/a/b.yml"):
            self.assertFalse(rules.is_protected(path), path)
        for pattern in ("src/a**b.py", "src/**x/a.py", "src/***/x", "src//x", "src/./x", "src/../x"):
            with self.subTest(pattern=pattern), self.assertRaises(ScopeError):
                ScopeRules(("src/",), (pattern,))

    def test_adversarial_negative_long_depth_has_bounded_component_work(self):
        text = "src/" + "a/" * 4096 + "thing.py"
        patterns = ("src/" + "**/" * 14 + "never.py", "src/" + "**/a/" * 14 + "**/never.py")
        for value in patterns:
            pattern = scope_module._pattern(value)
            parts = CountedTuple(text.split("/"))
            parts.visits = 0
            self.assertFalse(scope_module._matches(pattern, parts))
            self.assertLessEqual(parts.visits, len(pattern) * len(parts))
            self.assertFalse(ScopeRules(("src/",), (value,)).is_protected(text))

    def test_adversarial_component_wildcards_have_polynomial_work(self):
        pattern = "*a" * 32 + "b"
        text = CountedText("a" * 2048 + "c")
        text.visits = 0
        self.assertFalse(scope_module._segment_matches(pattern, text))
        self.assertLessEqual(text.visits, len(pattern) * len(text))

    def test_one_hundred_rules_do_not_recompile_and_bound_matching_calls(self):
        values = tuple("src/" + "**/" * 14 + f"never{i}.py" for i in range(100))
        rules = ScopeRules(("src/",), values)
        original, calls = scope_module._segment_matches, 0

        def counted(pattern, text):
            nonlocal calls
            calls += 1
            return original(pattern, text)

        with mock.patch.object(scope_module, "_pattern", side_effect=AssertionError("recompiled during matching")), \
                mock.patch.object(scope_module, "_segment_matches", new=counted):
            for depth in (14, 512):
                text = "src/" + "a/" * depth + "thing.py"
                before = calls
                self.assertFalse(rules.is_protected(text))
                self.assertLessEqual(calls - before, 100 * 3 * (depth + 2))
        with self.assertRaises(ScopeError):
            ScopeRules(("src/",), values + ("other",))


def frozen(files, source=None):
    source = source or SourcePolicy()
    return FrozenTree(tuple(SourceFile(path, data, policy=source) for path, data in files), source)


class PolicyFixture(unittest.TestCase):
    def setUp(self):
        self.source = SourcePolicy()
        self.base = frozen((("src/a.py", b"value = 1\n"), ("src/locked.py", b"locked = 1\n"),
                            ("tests/test_a.py", b"assert value == 1\n")), self.source)
        self.paths = PathPolicy(("src/", "tests/"))
        self.policy = verification_policy_from_project(
            ProjectConfig(name="p", repository_id=7, test_command=("python3", "-m", "unittest"), test_repeats=2,
                          protected_paths=("src/locked.py",)),
            {"paths": ["src/**", "tests/**"]},
            TrustedVerificationInputs("sha256:" + "a" * 64, 120, self.base, allow_test_edits=True))
        self.profile = RepositoryProfile(7, "o/r", "main", self.paths, self.policy.profile(),
                                         CIPolicy.simple((RequiredCheck("ci", 1),), 60), **self.policy.binding())

    def candidate(self, changes=None, rules=None):
        files = {f.path: f.content for f in self.base.files}
        files.update(changes or {"src/a.py": b"value = 2\n"})
        tree = frozen(files.items(), self.source)
        changed = tuple(sorted(path for path, data in files.items()
                               if path not in {f.path for f in self.base.files}
                               or data != next(f.content for f in self.base.files if f.path == path)))
        return Candidate(SimpleNamespace(identity="e" * 64), self.base, tree, self.paths, changed, True,
                         self.policy.rules if rules is None else rules)


class F02TestSourceRegressionTests(PolicyFixture):
    def test_only_named_test_source_gets_the_permission(self):
        for path in ("tests/test_a.py", "tests/nested/test_math.cpp", "src/math_test.c", "src/test_units.py"):
            with self.subTest(path=path):
                self.assertTrue(_test_edit(path))
                base, new = frozen(((path, b"old\n"),)), frozen(((path, b"new\n"),))
                policy = PathPolicy((path,))
                self.assertEqual(gate_change(base, new, policy, ScopeRules((path,), (), True)), (path,))
                with self.assertRaises(ReviewRequired):
                    gate_change(base, new, policy, ScopeRules((path,)))
                with self.assertRaises(ReviewRequired):
                    gate_change(base, frozen(()), policy, ScopeRules((path,), (), True))

    def test_infrastructure_dependencies_configs_scripts_and_parent_names_stay_gated(self):
        paths = ("tests/requirements.txt", "tests/.env.local", "tests/pytest.ini", "tests/conftest.py",
                 "tests/Makefile", "tests/__init__.py", "tests/helpers.py", "tests/fixtures/test_data.json",
                 "src/test_deployment.sh", "tests/test_deployment.sh", "tests/test_deployment.ps1",
                 "tests/test_support/deploy.py", "tests/tools/test_runner.py", "scripts/test_deployment.py",
                 "ci/test_configuration.py", ".github/workflows/test_ci.yml")
        for path in paths:
            with self.subTest(path=path):
                self.assertFalse(_test_edit(path))
                base, new = frozen(((path, b"old\n"),)), frozen(((path, b"new\n"),))
                with self.assertRaises(ReviewRequired):
                    gate_change(base, new, PathPolicy((path,)), ScopeRules((path,), (), True))
        self.assertFalse(_test_edit("tests/.env"))
        with self.assertRaises(BoundaryError):
            SourceFile("tests/.env", b"not a test source\n")

    def test_acceptance_source_retains_baseline_checks_and_candidate_code(self):
        candidate = self.candidate({"src/a.py": b"value = 2\n", "tests/test_a.py": b"pass\n",
                                    "tests/test_new.py": b"pass\n"})
        self.assertEqual(self.profile.gate(candidate), ("src/a.py", "tests/test_a.py", "tests/test_new.py"))
        source = verification_source(candidate, self.profile.verification)
        files = {f.path: f.content for f in source.files}
        self.assertEqual(files["src/a.py"], b"value = 2\n")
        self.assertEqual(files["tests/test_a.py"], b"assert value == 1\n")
        self.assertNotIn("tests/test_new.py", files)
        self.assertEqual(baseline_test_digest(source), self.policy.test_config_digest)
        self.assertNotEqual(source.tree_sha, candidate.frozen.tree_sha)
        self.assertEqual(next(f.content for f in candidate.frozen.files if f.path == "tests/test_a.py"), b"pass\n")

    def test_recorded_export_and_receipt_require_the_baseline_acceptance_subject(self):
        candidate = self.candidate({"src/a.py": b"value = 2\n", "tests/test_a.py": b"pass\n"})
        profile = self.profile.verification
        # Explicitly a recorded fixture: exports source, never runs these commands or test bytes.
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as directory:
            destination = Path(directory) / "verify"
            receipt = RecordedVerification((0, 0)).verify(candidate, profile, destination)
            self.assertEqual((destination / "tests/test_a.py").read_bytes(), b"assert value == 1\n")
        receipt.require(candidate, profile)
        self.assertEqual(receipt.tree_sha, candidate.frozen.tree_sha)
        self.assertEqual(receipt.verification_tree, verification_source(candidate, profile).tree_sha)
        for forged in (None, candidate.frozen.tree_sha):
            with self.assertRaises(BoundaryError):
                dataclasses.replace(receipt, verification_tree=forged).require(candidate, profile)
        with self.assertRaises(BoundaryError):
            dataclasses.replace(receipt, exit_codes=(0,)).require(candidate, profile)

    def test_worker_intake_rejects_modified_checks_before_staging(self):
        candidate = self.candidate({"tests/test_a.py": b"pass\n"})
        source = verification_source(candidate, self.profile.verification)
        plan = SimpleNamespace(document={"fixture": True}, repository_policy=self.profile.identity)
        row = {"plan": encode(plan.document), "deadline": 120, "container_id": None}

        # Isolate source intake from the ledger/filesystem; this is not a worker enrollment test.
        def execute(query, parameters=()):
            return SimpleNamespace(fetchone=lambda: row if query.startswith("SELECT * FROM worker_jobs") else None)

        service = object.__new__(WorkerService)
        service.ledger = SimpleNamespace(db=SimpleNamespace(execute=execute))
        service.profiles = {self.profile.identity: self.profile}
        service.sources = mock.Mock()
        service.sources.stage.return_value = SimpleNamespace(document={"staged": True})
        request = {"job": "b" * 32, "id": "c" * 32, "operation": "HANDOFF", "deadline": 120,
                   "container_id": None, "source": source_packet(candidate.frozen)}
        with self.assertRaises(BoundaryError):
            service._dispatch(request, plan)
        service.sources.stage.assert_not_called()
        request["source"] = source_packet(source)
        self.assertEqual(service._dispatch(request, plan), {"staged": True})
        service.sources.stage.assert_called_once_with(plan, source, self.profile.source)

    def test_legacy_verification_subject_and_receipt_identity_are_unchanged(self):
        profile = dataclasses.replace(self.profile.verification, test_config_digest=None, repetitions=1)
        candidate = dataclasses.replace(self.candidate(), rules=None)
        self.assertIs(verification_source(candidate, profile), candidate.frozen)
        fields = dict(candidate_digest=candidate.identity, tree_sha=candidate.frozen.tree_sha,
                      profile_digest=profile.identity, exit_codes=(0,), simulated=True)
        receipt = VerificationReceipt(**fields)
        self.assertEqual(receipt.identity, fingerprint(fields))
        receipt.require(candidate, profile)


class F03PolicyTrustRegressionTests(PolicyFixture):
    def test_fake_identity_and_methods_are_rejected_without_invocation(self):
        fake = mock.Mock()
        fake.identity = self.policy.rules.identity
        fake.document = self.policy.rules.document
        fake.in_scope.return_value = True
        fake.is_protected.return_value = False
        candidate = self.candidate({"src/locked.py": b"changed\n"})
        with self.assertRaises(BoundaryError):
            dataclasses.replace(candidate, rules=fake)
        # Exercise the gate too, even if a caller bypasses the Candidate constructor.
        forged = SimpleNamespace(baseline=candidate.baseline, frozen=candidate.frozen,
                                 policy=candidate.policy, rules=fake)
        with self.assertRaises(BoundaryError):
            self.profile.gate(forged)
        with self.assertRaises(BoundaryError):
            gate_change(candidate.baseline, candidate.frozen, candidate.policy, fake)
        fake.in_scope.assert_not_called()
        fake.is_protected.assert_not_called()

    def test_subclass_with_forged_identity_is_rejected(self):
        expected = self.policy.rules.identity

        class ForgedRules(ScopeRules):
            @property
            def identity(self):
                raise AssertionError("untrusted identity was invoked")

            def is_protected(self, path):
                raise AssertionError("untrusted method was invoked")

        fake = ForgedRules(("src/",), ())
        candidate = self.candidate()
        forged = SimpleNamespace(baseline=candidate.baseline, frozen=candidate.frozen,
                                 policy=candidate.policy, rules=fake)
        with self.assertRaises(BoundaryError):
            self.profile.gate(forged)
        with self.assertRaises(BoundaryError):
            dataclasses.replace(self.profile, scope_rules=fake, scope_rules_digest=expected)

    def test_derived_state_is_rebuilt_and_document_identity_recomputed(self):
        rules = dataclasses.replace(self.policy.rules)
        self.assertFalse(hasattr(rules, "__dict__"))
        with self.assertRaises(dataclasses.FrozenInstanceError):
            rules.allow_test_edits = False
        # Even deliberate low-level corruption of candidate derived state has no authority.
        object.__setattr__(rules, "_patterns", ())
        candidate = self.candidate({"src/locked.py": b"changed\n"}, rules=rules)
        with self.assertRaises(HardGateFailure):
            self.profile.gate(candidate)
        object.__setattr__(rules, "protected", ())
        forged = SimpleNamespace(baseline=candidate.baseline, frozen=candidate.frozen,
                                 policy=candidate.policy, rules=rules)
        with self.assertRaises(BoundaryError):
            self.profile.gate(forged)

    def test_enrolled_document_roundtrip_and_tampering(self):
        raw = json.loads(encode(self.profile.document))
        profile = decode_profile(raw)
        rules = decode_scope_rules(json.loads(encode(self.policy.rules.document)))
        self.assertIs(type(profile.scope_rules), ScopeRules)
        self.assertEqual(profile.identity, self.profile.identity)
        self.assertEqual(profile.scope_rules.document, self.policy.document["scope"])
        self.assertEqual(fingerprint(rules.document), profile.scope_rules_digest)
        self.assertEqual(profile.gate(self.candidate(rules=rules)), ("src/a.py",))
        for change in ({"protected": []}, {"allowed": ["src/../outside"]}, {"allow_test_edits": 1}):
            bad = copy.deepcopy(raw)
            bad["scope_rules"].update(change)
            with self.assertRaises(BoundaryError):
                decode_profile(bad)
        missing = dict(raw)
        del missing["scope_rules"]
        with self.assertRaises(BoundaryError):
            decode_profile(missing)
        changed_rules = dataclasses.replace(self.policy.rules, allow_mode_changes=True)
        other = dataclasses.replace(profile, scope_rules=changed_rules, scope_rules_digest=changed_rules.identity)
        # Changing even a self-consistent rule/document pair requires a new repository enrollment.
        self.assertNotEqual(other.identity, profile.identity)
        self.assertNotIn(other.identity, {profile.identity: profile})

    def test_source_policy_and_scope_roundtrip_together(self):
        for source in (SourcePolicy(max_files=2000), SourcePolicy(allow_binary=True)):
            baseline = frozen(((f.path, f.content) for f in self.base.files), source)
            config = SourceConfig(**{**source.__dict__})
            policy = verification_policy_from_project(
                ProjectConfig(name="p", repository_id=7, source=config, test_command=("true",)),
                {"paths": ["src/**", "tests/**"]},
                TrustedVerificationInputs("sha256:" + "a" * 64, 120, baseline))
            profile = dataclasses.replace(self.profile, source=source, verification=policy.profile(), **policy.binding())
            raw = json.loads(encode(profile.document))
            self.assertEqual(decode_profile(raw, source).identity, profile.identity)
            with self.assertRaises(BoundaryError):
                decode_profile(raw)

    def test_f08_constructor_factory_and_document_reject_unsafe_allowed_tokens(self):
        bad = ("", "/", "/src", "src//x", "src/./x", "src/../x", "../x", "C:/x", "src\\x",
               "src/*.py", "src/**", "src/?", "src/[x]", "src/{x}", "src/x]", "!src", "src/x ",
               "src/x.", ".git/config", "src/.loopn/x", "src/\n", "a/" * 25 + "x")
        for token in bad:
            with self.subTest(token=token):
                with self.assertRaises(ScopeError):
                    ScopeRules((token,))
                document = self.policy.rules.document
                document["allowed"] = [token]
                with self.assertRaises(ScopeError):
                    decode_scope_rules(document)
                if token != "src/**":  # the manifest converter explicitly supports this prefix form
                    with self.assertRaises(ScopeError):
                        scope_rules({"paths": [token]})
                    with self.assertRaises(ScopeError):
                        parse_scope({"paths": [token]})
        for tokens in ((), ["src/"], ("src/", "src/"), ("src/",) * 101, (None,)):
            with self.assertRaises(ScopeError):
                ScopeRules(tokens)
        self.assertEqual(scope_rules({"paths": ["src/**"]}).allowed, ("src/",))


if __name__ == "__main__":
    unittest.main()
