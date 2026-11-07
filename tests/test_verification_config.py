import dataclasses
import unittest

from loopn.config import ProjectConfig, AdmissionConfig, SourceConfig, parse_config
from loopn.engineering.profile import RepositoryProfile
from loopn.engineering.verification import VerificationProfile, VerificationReceipt
from loopn.sandbox.workspace import FrozenTree, SourceFile, SourcePolicy, DEFAULT_SOURCE_POLICY
from loopn.verify.config import (TrustedVerificationInputs, VerificationPolicyError, baseline_test_digest,
                                 verification_policy_from_project)

IMAGE = "sha256:" + "a" * 64
SCOPE = {"paths": ["src/**", "README.md"], "network": "none"}


def tree(policy=DEFAULT_SOURCE_POLICY, test=b"assert True\n"):
    return FrozenTree((SourceFile("src/a.py", b"x=1\n", policy=policy), SourceFile("tests/test_a.py", test, policy=policy)), policy)


def project(**kw):
    base = dict(name="p", repository_id=7, test_command=("python3", "-m", "unittest"), protected_paths=("docs/**",))
    base.update(kw)
    return ProjectConfig(**base)


def inputs(**kw):
    base = dict(image_digest=IMAGE, runtime_seconds=120, baseline=tree())
    base.update(kw)
    return TrustedVerificationInputs(**base)


def build(p=None, scope=SCOPE, i=None):
    return verification_policy_from_project(p or project(), scope, i or inputs())


class PolicyTests(unittest.TestCase):
    def test_deterministic_and_default_repetition_is_one(self):
        a, b = build(), build()
        self.assertEqual(a.identity, b.identity)
        self.assertEqual(a.repetitions, 1)
        self.assertEqual(a.profile().repetitions, 1)

    def test_every_relevant_setting_changes_identity(self):
        base = build().identity
        variants = [
            build(project(test_command=("python3", "-m", "pytest"))),
            build(project(test_repeats=2)),
            build(project(protected_paths=("docs/**", "ci/**"))),
            build(project(advisory_action="block")),
            build(project(repair_threshold=4)),
            build(scope={"paths": ["src/**"]}),
            build(i=inputs(image_digest="sha256:" + "b" * 64)),
            build(i=inputs(runtime_seconds=121)),
            build(i=inputs(allow_test_edits=True)),
            build(i=inputs(allow_mode_changes=True)),
            build(i=inputs(baseline=tree(test=b"assert False\n"))),
            build(i=inputs(original_commit="1" * 40)),
            build(i=inputs(original_tree="2" * 40)),
            build(i=inputs(admission=(AdmissionConfig(), 1, 2))),
        ]
        sp = SourcePolicy(max_files=2000)
        cfg = SourceConfig(2000, 1 << 20, 8 << 20, 1024, 1024, False)
        variants.append(build(project(source=cfg), i=inputs(baseline=tree(sp))))
        cfg = SourceConfig(1024, 1 << 20, 8 << 20, 1024, 1024, True)
        variants.append(build(project(source=cfg), i=inputs(baseline=tree(SourcePolicy(allow_binary=True)))))
        ci = build(project(required_checks=("ci",)), i=inputs(trusted_app_ids={"ci": 5}, ci_max_age_seconds=60))
        variants.append(ci)
        variants.append(build(project(required_checks=("ci",)), i=inputs(trusted_app_ids={"ci": 6}, ci_max_age_seconds=60)))
        ids = [v.identity for v in variants]
        self.assertNotIn(base, ids)
        self.assertEqual(len(set(ids)), len(ids))

    def test_fail_closed(self):
        bad = [
            lambda: build(project(test_command=())),
            lambda: build(scope={"paths": ["src/*.py"]}),
            lambda: build(scope={"paths": ["src/**"], "network": "open"}),
            lambda: build(scope={}),
            lambda: build(scope=None),
            lambda: build(project(protected_paths=("a[b]",))),
            lambda: build(project(required_checks=("ci",))),
            lambda: build(project(required_checks=("ci",)), i=inputs(trusted_app_ids={"x": 1}, ci_max_age_seconds=60)),
            lambda: build(i=inputs(image_digest="latest")),
            lambda: build(i=inputs(baseline=None)),
            lambda: build(i=inputs(allow_test_edits=1)),
            lambda: build(i=inputs(original_commit="xyz")),
            lambda: build(i=inputs(trusted_app_ids={"ci": 1})),
            lambda: build(i=inputs(baseline=tree(SourcePolicy(max_files=5)))),
            lambda: build(i=inputs(admission=(AdmissionConfig(), -1, 2))),
            lambda: verification_policy_from_project(None, SCOPE, inputs()),
            lambda: verification_policy_from_project(project(), SCOPE, None),
        ]
        for i, call in enumerate(bad):
            with self.subTest(i=i), self.assertRaises(VerificationPolicyError):
                call()

    def test_commands_never_from_report(self):
        policy = build()
        self.assertEqual(policy.select_commands({"summary": "ok"}), policy.commands)
        for key in ("commands", "test_command", "repetitions"):
            with self.assertRaises(VerificationPolicyError):
                policy.select_commands({key: [["true"]]})
        with self.assertRaises(VerificationPolicyError):
            policy.select_commands(["x"])

    def test_test_config_from_baseline_not_candidate(self):
        a, b = tree(test=b"one\n"), tree(test=b"two\n")
        self.assertNotEqual(baseline_test_digest(a), baseline_test_digest(b))
        self.assertEqual(build().test_config_digest, baseline_test_digest(tree()))
        self.assertEqual(build().profile().test_config_digest, build().test_config_digest)

    def test_original_object_claims_recorded_without_replacing_export(self):
        p = build(i=inputs(original_commit="1" * 40, original_tree="2" * 40))
        self.assertEqual((p.original_commit, p.original_tree), ("1" * 40, "2" * 40))
        self.assertEqual(p.baseline_tree, tree().tree_sha)

    def test_parse_config_project_roundtrip(self):
        cfg = parse_config('[projects.p]\nrepository_id = 3\ntest_command = ["make", "test"]\ntest_repeats = 2\n')
        policy = verification_policy_from_project(cfg.projects["p"], SCOPE, inputs())
        self.assertEqual((policy.repetitions, policy.commands), (2, (("make", "test"),)))

    def test_policy_is_immutable(self):
        with self.assertRaises(dataclasses.FrozenInstanceError):
            build().repetitions = 5


class LegacyCompatibilityTests(unittest.TestCase):
    def test_legacy_profile_identities_unchanged(self):
        legacy = VerificationProfile((("true",),), IMAGE)
        self.assertEqual(set(legacy.document), {"commands", "image_digest", "runtime_seconds"})
        from loopn.store import fingerprint
        self.assertEqual(legacy.identity, fingerprint({"commands": (("true",),), "image_digest": IMAGE, "runtime_seconds": 120}))
        self.assertNotEqual(VerificationProfile((("true",),), IMAGE, 120, 2).identity, legacy.identity)
        self.assertNotEqual(VerificationProfile((("true",),), IMAGE, 120, 1, "c" * 64).identity, legacy.identity)

    def test_repeated_receipt_requires_every_repetition(self):
        profile = VerificationProfile((("true",),), IMAGE, 120, 2)
        with self.assertRaises(Exception):
            VerificationProfile((("true",),), IMAGE, 120, 0)

        class C:
            identity, simulated = "d", True
            class frozen:
                tree_sha = "t"
        receipt = lambda codes: VerificationReceipt("d", "t", profile.identity, codes, True)
        receipt((0, 0)).require(C, profile)
        with self.assertRaises(Exception):
            receipt((0,)).require(C, profile)


class RepetitionScheduleTests(unittest.TestCase):
    def test_schedule_repeats_each_command_and_is_bounded(self):
        p = VerificationProfile((("a",), ("b",)), IMAGE, 120, 2)
        self.assertEqual(p.schedule, (("a",), ("a",), ("b",), ("b",)))
        self.assertEqual(VerificationProfile((("a",),), IMAGE).schedule, (("a",),))
        with self.assertRaises(Exception):
            VerificationProfile((("a",),) * 3, IMAGE, 120, 10)

    def test_policy_profile_schedule_drives_receipt_length(self):
        policy = build(project(test_repeats=2))
        self.assertEqual(len(policy.profile().schedule), 2)


class ProfileRoundTripTests(unittest.TestCase):
    def roundtrip(self, profile, source=None):
        from loopn.engineering.worker_daemon import decode_profile
        from loopn.store import encode
        import json
        raw = json.loads(encode(profile.document))
        self.assertEqual(decode_profile(raw, source).identity, profile.identity)
        return raw

    def profile(self, v=None, **kw):
        from loopn.sandbox.workspace import PathPolicy
        from loopn.publish.ci import CIPolicy, RequiredCheck
        ci = CIPolicy.simple((RequiredCheck("ci", 1),), 60)
        return RepositoryProfile(7, "o/r", "main", PathPolicy(("src/",)), v or VerificationProfile((("t",),), IMAGE), ci, **kw)

    def test_revised_profile_fields_round_trip(self):
        self.roundtrip(self.profile())
        self.roundtrip(self.profile(VerificationProfile((("t",),), IMAGE, 120, 2)))
        policy = build()
        self.roundtrip(self.profile(policy.profile(), **policy.binding()))

    def test_non_default_source_policy_round_trips_with_trusted_policy(self):
        from loopn.engineering.worker_daemon import decode_profile
        from loopn.engineering.contracts import BoundaryError
        for source in (SourcePolicy(max_files=2000), SourcePolicy(allow_binary=True)):
            raw = self.roundtrip(self.profile(source=source), source)
            for wrong in (None, DEFAULT_SOURCE_POLICY, SourcePolicy(max_files=1999)):
                with self.assertRaises(BoundaryError):
                    decode_profile(raw, wrong)
        with self.assertRaises(BoundaryError):
            decode_profile(self.roundtrip(self.profile()), SourcePolicy(allow_binary=True))

    def test_bound_policy_requires_rules_and_baseline(self):
        from loopn.engineering.contracts import BoundaryError
        with self.assertRaises(BoundaryError):
            self.profile(verification_policy_digest="d" * 64)
        with self.assertRaises(BoundaryError):
            self.profile(baseline_tree="a" * 40)


class BoundGateTests(unittest.TestCase):
    """Every caller (verifier, jobs, publisher) goes through ``RepositoryProfile.gate``."""
    def setUp(self):
        from loopn.sandbox.workspace import PathPolicy
        self.policy = verification_policy_from_project(project(protected_paths=("src/locked.py",)), {"paths": ["src/**", "tests/**"], "network": "none"},
                                                       inputs(baseline=self.base(), allow_test_edits=True))
        self.paths = PathPolicy(("src/", "tests/"))

    @staticmethod
    def base(test=b"assert True\n"):
        return FrozenTree((SourceFile("src/a.py", b"x=1\n"), SourceFile("src/locked.py", b"l\n"),
                           SourceFile("tests/test_a.py", test)))

    def profile(self, policy=None):
        from loopn.sandbox.workspace import PathPolicy
        from loopn.publish.ci import CIPolicy, RequiredCheck
        policy = policy or self.policy
        return RepositoryProfile(7, "o/r", "main", self.paths, policy.profile(), CIPolicy.simple((RequiredCheck("ci", 1),), 60),
                                 **policy.binding())

    def candidate(self, base, files, rules="policy"):
        from loopn.sandbox.workspace import Candidate
        from loopn.engineering.contracts import Envelope
        frozen = FrozenTree(tuple(SourceFile(*f) for f in files))
        changed = tuple(sorted(x.path for x in frozen.files if x not in base.files))
        return Candidate(None, base, frozen, self.paths, changed, True, self.policy.rules if rules == "policy" else rules)

    def test_protected_change_rejected_and_permitted_test_edit_accepted(self):
        from loopn.sandbox.workspace import HardGateFailure
        base, prof = self.base(), self.profile()
        keep = [("src/a.py", b"x=1\n"), ("src/locked.py", b"l\n"), ("tests/test_a.py", b"assert True\n")]
        bad = self.candidate(base, [keep[0], ("src/locked.py", b"CHANGED\n"), keep[2]])
        with self.assertRaises(HardGateFailure):
            prof.gate(bad)
        edit = self.candidate(base, [keep[0], keep[1], ("tests/test_a.py", b"assert 1\n")])
        self.assertEqual(prof.gate(edit), ("tests/test_a.py",))

    def test_missing_or_other_rules_and_baseline_mismatch_fail_closed(self):
        from loopn.engineering.contracts import BoundaryError
        base, prof = self.base(), self.profile()
        files = [("src/a.py", b"x=2\n"), ("src/locked.py", b"l\n"), ("tests/test_a.py", b"assert True\n")]
        self.assertEqual(prof.gate(self.candidate(base, files)), ("src/a.py",))
        for rules in (None, dataclasses.replace(self.policy.rules, allow_mode_changes=True)):
            with self.assertRaises(BoundaryError):
                prof.gate(self.candidate(base, files, rules))
        other = FrozenTree((SourceFile("src/a.py", b"x=1\n"), SourceFile("src/locked.py", b"l\n")))
        with self.assertRaises(BoundaryError):
            prof.gate(self.candidate(other, files))
        weaker = self.base(test=b"pass\n")
        with self.assertRaises(BoundaryError):
            prof.gate(self.candidate(weaker, files))

    def test_legacy_profile_rejects_rules_and_keeps_legacy_gate(self):
        from loopn.engineering.contracts import BoundaryError
        from loopn.sandbox.workspace import ReviewRequired
        legacy = dataclasses.replace(self.profile(), verification_policy_digest=None, scope_rules_digest=None,
                                     baseline_tree=None, scope_rules=None)
        base = self.base()
        files = [("src/a.py", b"x=1\n"), ("src/locked.py", b"l\n"), ("tests/test_a.py", b"assert 1\n")]
        with self.assertRaises(BoundaryError):
            legacy.gate(self.candidate(base, files))
        with self.assertRaises(ReviewRequired):
            legacy.gate(self.candidate(base, files, rules=None))


class SetupSourcePolicyTests(unittest.TestCase):
    def document(self, source):
        import sys, pathlib
        sys.path.insert(0, str(pathlib.Path(__file__).parent))
        from test_native_boundaries import NativeSetupTests
        doc = NativeSetupTests("test_local_setup_binds_identity_limits_process_and_profile_without_an_enable_flag").setup_document()
        from loopn.engineering.worker_daemon import decode_profile
        profile = decode_profile(doc["repositories"][0])
        doc["repositories"] = [dataclasses.replace(profile, source=source).document]
        return doc

    def test_setup_propagates_trusted_non_default_source_policy(self):
        from loopn.engineering.contracts import BoundaryError
        from loopn.engineering.worker_daemon import decode_setup
        from loopn.store import encode
        for source in (SourcePolicy(max_files=2000), SourcePolicy(allow_binary=True)):
            raw = encode(self.document(source)).encode()
            self.assertIs(decode_setup(raw, (source,))[5][0].source, source)
            for wrong in ((), (SourcePolicy(max_files=1999),)):
                with self.assertRaises(BoundaryError):
                    decode_setup(raw, wrong)


if __name__ == "__main__":
    unittest.main()
