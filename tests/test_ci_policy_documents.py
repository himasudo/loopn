import json
import unittest

from loopn.engineering.ci import CIPolicy, RequiredCheck, RequiredJob, decode_ci_policy
from loopn.engineering.contracts import BoundaryError
from loopn.engineering.profile import CommitAuthor, RepositoryProfile
from loopn.engineering.verification import VerificationProfile
from loopn.engineering.worker_daemon import decode_profile
from loopn.engineering.workspace import PathPolicy

JOB = RequiredJob(10, ".github/workflows/verify.yml", "a" * 40, 99, "pull_request", "tests")
STRICT = CIPolicy((JOB,))
SIMPLE = CIPolicy.simple([RequiredCheck("tests", 99), RequiredCheck("lint", 98)], 60)


def profile(ci):
    return RepositoryProfile(101, "fixture/project", "trunk", PathPolicy(("src/",)),
        VerificationProfile((("trusted-test-command",),), "sha256:" + "a" * 64), ci,
        CommitAuthor("Fixture author", "fixture@example.invalid"))


def wire(value):
    return json.loads(json.dumps(value))


class CIPolicyDocumentTests(unittest.TestCase):
    def test_round_trip_preserves_values_and_identity(self):
        for policy in (STRICT, SIMPLE):
            got = decode_ci_policy(wire(policy.document))
            self.assertEqual(got, policy)
            self.assertEqual(got.identity, policy.identity)
            self.assertEqual(got.mode, policy.mode)

    def test_profile_loader_preserves_identity(self):
        for policy in (STRICT, SIMPLE):
            original = profile(policy)
            loaded = decode_profile(wire(original.document))
            self.assertEqual(loaded, original)
            self.assertEqual(loaded.ci.mode, policy.mode)
            self.assertEqual(loaded.identity, original.identity)

    def test_profile_loader_rejects_bad_ci(self):
        raw = wire(profile(SIMPLE).document)
        raw["ci"]["required"] = wire(STRICT.document)["required"]
        with self.assertRaises(BoundaryError):
            decode_profile(raw)

    def test_fail_closed(self):
        s, t = wire(SIMPLE.document), wire(STRICT.document)

        def mut(base, f):
            d = json.loads(json.dumps(base)); f(d); return d
        bad = [
            None, [], "simple", {},
            mut(s, lambda d: d.update(mode="strict")),
            mut(s, lambda d: d.update(mode="other")),
            mut(s, lambda d: d.update(mode=None)),
            mut(s, lambda d: d.update(required=t["required"])),
            mut(t, lambda d: d.update(checks=s["checks"])),
            mut(t, lambda d: d.update(mode="simple")),
            mut(s, lambda d: d.update(extra=1)),
            mut(t, lambda d: d.update(extra=1)),
            mut(s, lambda d: d.pop("checks")),
            mut(s, lambda d: d.pop("max_age_seconds")),
            mut(t, lambda d: d.pop("required")),
            mut(s, lambda d: d.update(checks=[])),
            mut(t, lambda d: d.update(required=[])),
            mut(s, lambda d: d.update(checks="tests")),
            mut(s, lambda d: d["checks"].append("tests")),
            mut(s, lambda d: d["checks"][0].update(extra=1)),
            mut(s, lambda d: d["checks"][0].pop("app_id")),
            mut(s, lambda d: d["checks"][0].update(app_id=True)),
            mut(s, lambda d: d["checks"][0].update(name="")),
            mut(s, lambda d: d["checks"].append(dict(d["checks"][0]))),
            mut(s, lambda d: d.update(max_age_seconds=True)),
            mut(s, lambda d: d.update(max_age_seconds=301)),
            mut(t, lambda d: d["required"][0].update(extra=1)),
            mut(t, lambda d: d["required"][0].pop("name")),
            mut(t, lambda d: d["required"][0].update(event="schedule")),
            mut(t, lambda d: d["required"][0].update(workflow_path="x.yml")),
            mut(t, lambda d: d["required"][0].update(workflow_blob_sha="zz")),
            mut(t, lambda d: d["required"][0].update(checkout="other")),
            mut(t, lambda d: d["required"][0].update(workflow_id=1.0)),
            mut(t, lambda d: d["required"].append(dict(d["required"][0]))),
        ]
        for document in bad:
            with self.assertRaises(BoundaryError, msg=repr(document)):
                decode_ci_policy(document)


if __name__ == "__main__":
    unittest.main()
