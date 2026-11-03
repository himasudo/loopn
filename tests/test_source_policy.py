"""Explicit source-freezing policy. Offline: private temp dirs, fake GitHub, no Git binary."""
import base64
from pathlib import Path
from types import SimpleNamespace
import os
import sys
import tempfile
import unittest
from unittest import mock

from loopn.engineering.ci import CIPolicy, RequiredJob
from loopn.engineering.contracts import BoundaryError, Envelope, StopObservation
from loopn.engineering.profile import CommitAuthor, RepositoryProfile
from loopn.engineering.publication import Publisher
from loopn.engineering.source import GitHubSourceReader
from loopn.engineering.verification import RecordedVerification, VerificationProfile
from loopn.engineering.verifier import _evidence
from loopn.engineering.workspace import (
    DEFAULT_SOURCE_POLICY, FrozenTree, PathPolicy, SourceFile, SourcePolicy, capture, freeze_candidate, git_hash,
)

BASE = "6" * 40
PNG = b"\x89PNG\r\n\x1a\n\x00\x00\xff\xfe binary \x80\x81"
BIG = SourcePolicy(max_files=2048, max_file_bytes=4096, max_total_bytes=1 << 20,
                   max_directory_entries=2048, max_directories=64, allow_binary=True)


def local_tmp():
    """Private fixture parent inside the checkout, never system /tmp."""
    path = Path(__file__).resolve().parent.parent / ".test-fixtures"
    path.mkdir(mode=0o700, exist_ok=True)
    return path


def make_profile(source=DEFAULT_SOURCE_POLICY):
    return RepositoryProfile(101, "fixture/project", "trunk", PathPolicy(("src/",)),
        VerificationProfile((("trusted-test-command",),), "sha256:" + "a" * 64),
        CIPolicy((RequiredJob(10, ".github/workflows/verify.yml", "a" * 40, 99, "pull_request", "tests"),)),
        CommitAuthor("Fixture author", "fixture@example.invalid"), source=source)


def envelope(profile):
    return Envelope("1" * 32, 101, "2" * 32, "3" * 32, "4" * 64, profile.identity, BASE, 1, "code", 60, ("src/",))


def big_files(policy, count=1025):
    files = [SourceFile("assets/logo.png", PNG, policy=policy)]
    files += [SourceFile("src/f%04d.txt" % i, b"v%d\n" % i, policy=policy) for i in range(count - 1)]
    return files


class FakeSourceClient:
    simulated = True

    def __init__(self, profile, files, *, tamper=None):
        self.profile, self.tamper = profile, tamper
        # Tree identity is policy independent; hash it under a wide policy so
        # over-limit fixtures can be served to a stricter reader.
        wide = SourcePolicy(max_files=4096, max_file_bytes=1 << 20, max_total_bytes=1 << 24,
                            max_directory_entries=4096, max_directories=4096, allow_binary=True)
        self.tree = FrozenTree(tuple(SourceFile(x.path, x.content, x.mode, wide) for x in files), wide)
        self.blobs = {x.blob_sha: x for x in files}
        self.rows = [{"path": x.path, "type": "blob", "mode": format(x.mode, "o"), "sha": x.blob_sha, "size": len(x.content)}
                     for x in files]
        self.dirs = sorted({"/".join(x.path.split("/")[:i]) for x in files for i in range(1, len(x.path.split("/")))})
        self.rows += [{"path": d, "type": "tree", "mode": "040000", "sha": "0" * 40} for d in self.dirs]
        self.reads = 0

    def repository(self): return {}
    def ref(self, name): return BASE
    def commit(self, sha): return {"tree": {"sha": self.tree.tree_sha}}

    def read(self, path):
        if "/git/trees/" in path:
            return {"sha": self.tree.tree_sha, "truncated": False, "tree": list(self.rows)}
        self.reads += 1
        sha = path.rsplit("/", 1)[1]
        file = self.blobs[sha]
        value = {"sha": sha, "size": len(file.content), "encoding": "base64",
                 "content": base64.b64encode(file.content).decode()}
        return self.tamper(value) if self.tamper else value


class PolicyValidationTests(unittest.TestCase):
    def test_default_is_legacy_and_valid(self):
        self.assertEqual((DEFAULT_SOURCE_POLICY.max_files, DEFAULT_SOURCE_POLICY.max_file_bytes,
                          DEFAULT_SOURCE_POLICY.max_total_bytes, DEFAULT_SOURCE_POLICY.allow_binary),
                         (1024, 1024 * 1024, 8 * 1024 * 1024, False))
        self.assertTrue(DEFAULT_SOURCE_POLICY.is_default)
        self.assertFalse(BIG.is_default)

    def test_malformed_values_fail_closed(self):
        for key in ("max_files", "max_file_bytes", "max_total_bytes", "max_directory_entries", "max_directories"):
            for bad in (0, -1, True, 1.5, "10", None, 1 << 40):
                with self.subTest(key=key, bad=bad), self.assertRaises(BoundaryError):
                    SourcePolicy(**{key: bad})
        for bad in (1, 0, "yes", None):
            with self.assertRaises(BoundaryError):
                SourcePolicy(allow_binary=bad)
        with self.assertRaises(BoundaryError):
            SourcePolicy(max_file_bytes=100, max_total_bytes=50)
        with self.assertRaises(BoundaryError):
            FrozenTree((), policy={"max_files": 5})
        with self.assertRaises(BoundaryError):
            RepositoryProfile(101, "fixture/project", "trunk", PathPolicy(("src/",)),
                VerificationProfile((("c",),), "sha256:" + "a" * 64),
                CIPolicy((RequiredJob(10, ".github/workflows/verify.yml", "a" * 40, 99, "pull_request", "tests"),)),
                source={"max_files": 5})

    def test_default_identities_unchanged_and_policy_bound(self):
        legacy = make_profile()
        self.assertNotIn("source_policy", legacy.document)
        self.assertNotEqual(legacy.identity, make_profile(BIG).identity)
        self.assertNotEqual(make_profile(BIG).identity, make_profile(SourcePolicy(max_files=2049, max_file_bytes=4096,
            max_total_bytes=1 << 20, max_directory_entries=2048, max_directories=64, allow_binary=True)).identity)

    def test_binary_requires_policy_and_is_secret_scanned(self):
        with self.assertRaises(BoundaryError):
            SourceFile("a.bin", PNG)
        self.assertEqual(SourceFile("a.bin", PNG, policy=BIG).content, PNG)
        with self.assertRaises(BoundaryError):
            SourceFile("a.bin", b"\x00\xff-----BEGIN RSA PRIVATE KEY-----\x00", policy=BIG)
        with self.assertRaises(BoundaryError):
            SourceFile("a.bin", b"\x00\xffsk-abcdefghijklmnopqrstuvwxyz", policy=BIG)
        with self.assertRaises(BoundaryError):
            SourceFile("id_rsa", b"\x00\xff", policy=BIG)
        with self.assertRaises(BoundaryError):
            FrozenTree((SourceFile("a.bin", PNG, policy=BIG),))  # policy mismatch


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-source-policy-", dir=local_tmp())
        self.root = Path(self.temp.name).resolve()
        os.chmod(self.root, 0o700)
        self.addCleanup(self.temp.cleanup)

    def tree(self, name, files, policy):
        return FrozenTree(tuple(files), policy).export(self.root / name)

    def test_1025_files_with_binary_roundtrip(self):
        frozen = FrozenTree(tuple(big_files(BIG)), BIG)
        with self.assertRaises(BoundaryError):
            capture(frozen.export(self.root / "a"))  # default refuses
        observed = capture(self.root / "a", BIG)
        self.assertEqual(len(observed.files), 1025)
        self.assertEqual((observed.tree_sha, observed.manifest_digest), (frozen.tree_sha, frozen.manifest_digest))
        self.assertEqual((self.root / "a/assets/logo.png").read_bytes(), PNG)

    def test_default_file_count_boundary(self):
        files = [SourceFile("f%d" % i, b"x") for i in range(1024)]
        self.assertEqual(len(FrozenTree(tuple(files)).files), 1024)
        with self.assertRaises(BoundaryError):
            FrozenTree(tuple(files + [SourceFile("extra", b"x")]))

    def test_each_limit_at_and_beyond_boundary(self):
        p = SourcePolicy(max_files=3, max_file_bytes=4, max_total_bytes=8, max_directory_entries=3, max_directories=2)
        ok = [SourceFile("a", b"1234", policy=p), SourceFile("b", b"1234", policy=p)]
        FrozenTree(tuple(ok), p)
        with self.assertRaises(BoundaryError):
            SourceFile("c", b"12345", policy=p)
        with self.assertRaises(BoundaryError):
            FrozenTree(tuple(ok + [SourceFile("c", b"1", policy=p)]), p)  # total 9 > 8
        with self.assertRaises(BoundaryError):
            FrozenTree(tuple(SourceFile(n, b"", policy=p) for n in "abcd"), p)  # 4 files > 3
        # capture: files
        d = self.tree("files3", [SourceFile(n, b"", policy=p) for n in "abc"], p)
        self.assertEqual(len(capture(d, p).files), 3)
        (d / "d").write_bytes(b"")
        with self.assertRaises(BoundaryError):
            capture(d, p)
        # capture: per-file bytes
        d = self.tree("bytes", [SourceFile("a", b"1234", policy=p)], p)
        capture(d, p)
        (d / "a").write_bytes(b"12345")
        with self.assertRaises(BoundaryError):
            capture(d, p)
        # capture: aggregate bytes
        d = self.tree("total", ok, p)
        capture(d, p)
        (d / "c").write_bytes(b"1")
        with self.assertRaises(BoundaryError):
            capture(d, p)

    def test_directory_enumeration_bounds(self):
        p = SourcePolicy(max_files=64, max_directory_entries=3, max_directories=3)
        d = self.tree("entries", [SourceFile(n, b"", policy=p) for n in "abc"], p)
        capture(d, p)
        (d / "d").write_bytes(b"")
        with self.assertRaises(BoundaryError):
            capture(d, p)
        d = self.tree("dirs", [SourceFile("a/x", b"", policy=p), SourceFile("b/x", b"", policy=p)], p)
        capture(d, p)  # root + 2 = 3 directories
        (d / "c").mkdir()
        (d / "c/x").write_bytes(b"")
        with self.assertRaises(BoundaryError):
            capture(d, p)

    def test_filesystem_safety_still_enforced_with_binary_policy(self):
        d = self.tree("safe", [SourceFile("a.bin", PNG, policy=BIG), SourceFile("t", b"x", policy=BIG)], BIG)
        capture(d, BIG)
        (d / "link").symlink_to("a.bin")
        with self.assertRaises(BoundaryError):
            capture(d, BIG)
        (d / "link").unlink()
        os.link(d / "a.bin", d / "hard.bin")
        with self.assertRaises(BoundaryError):
            capture(d, BIG)
        os.unlink(d / "hard.bin")
        os.mkfifo(d / "fifo")
        with self.assertRaises(BoundaryError):
            capture(d, BIG)
        os.unlink(d / "fifo")
        (d / "secret.pem").write_bytes(PNG)
        with self.assertRaises(BoundaryError):
            capture(d, BIG)
        os.unlink(d / "secret.pem")
        (d / "Clash.BIN").write_bytes(b"\x00")
        (d / "clash.bin").write_bytes(b"\x00")
        if len(os.listdir(d)) == 4:
            with self.assertRaises(BoundaryError):
                capture(d, BIG)
        (d / "a.bin").chmod(0o666)
        os.chmod(d, 0o770)
        with self.assertRaises(BoundaryError):
            capture(d, BIG)
        with self.assertRaises(BoundaryError):
            capture(d, "not a policy")

    def test_stop_observation_still_required(self):
        profile = make_profile(BIG)
        base = FrozenTree((SourceFile("src/a.txt", b"1\n", policy=BIG),), BIG)
        work = base.export(self.root / "w")
        (work / "src/a.txt").write_bytes(b"2\n")
        env = envelope(profile)
        with self.assertRaises(BoundaryError):
            freeze_candidate(work, envelope=env, baseline=base, policy=profile.paths,
                             stopped=StopObservation(env.attempt_id, env.generation, False))


class SourceIntakeTests(unittest.TestCase):
    def reader(self, files, policy, **kw):
        profile = make_profile(policy)
        client = FakeSourceClient(profile, files, **kw)
        return GitHubSourceReader(client), client, envelope(profile)

    def test_1025_files_with_binary_via_fake_github(self):
        reader, client, env = self.reader(big_files(BIG), BIG)
        frozen = reader.read(env)
        self.assertEqual(len(frozen.files), 1025)
        self.assertEqual(frozen.tree_sha, client.tree.tree_sha)
        self.assertEqual(frozen.policy, BIG)
        self.assertIn(PNG, [x.content for x in frozen.files])

    def test_default_policy_refuses_binary_and_large_trees(self):
        profile = make_profile()
        files = [SourceFile("src/%d.txt" % i, b"x") for i in range(1025 - 1)]
        files.append(SourceFile("assets/logo.png", PNG, policy=BIG))
        client = FakeSourceClient(make_profile(BIG), files)
        client.profile = profile
        with self.assertRaises(BoundaryError):
            GitHubSourceReader(client).read(envelope(profile))
        with self.assertRaises(BoundaryError):
            self.reader([SourceFile("src/%d.txt" % i, b"x") for i in range(1025)], DEFAULT_SOURCE_POLICY)[0].read(
                envelope(make_profile()))

    def test_directory_bounds_through_intake_and_frozen_tree(self):
        p = SourcePolicy(max_files=4, max_file_bytes=16, max_total_bytes=64,
                         max_directory_entries=1, max_directories=1)
        mk = lambda *paths: [SourceFile(x, b"x", policy=p) for x in paths]
        reader, _, env = self.reader(mk("a"), p)
        self.assertEqual(len(reader.read(env).files), 1)
        for paths in (("a", "b"), ("d/a",)):
            reader, _, env = self.reader(mk(*paths), p)
            with self.assertRaises(BoundaryError):
                reader.read(env)
            with self.assertRaises(BoundaryError):
                FrozenTree(tuple(mk(*paths)), p)
        q = SourcePolicy(max_files=4, max_file_bytes=16, max_total_bytes=64,
                         max_directory_entries=2, max_directories=2)
        mk = lambda *paths: [SourceFile(x, b"x", policy=q) for x in paths]
        self.assertEqual(len(FrozenTree(tuple(mk("a", "d/a")), q).files), 2)
        with self.assertRaises(BoundaryError):
            FrozenTree(tuple(mk("a", "d/a", "d/e/a")), q)
        with self.assertRaises(BoundaryError):
            FrozenTree(tuple(mk("a", "d/a", "e/a")), q)

    def test_file_count_boundary_through_intake(self):
        p = SourcePolicy(max_files=4, max_file_bytes=16, max_total_bytes=64)
        mk = lambda n: [SourceFile("f%d" % i, b"x", policy=p) for i in range(n)]
        reader, _, env = self.reader(mk(4), p)
        self.assertEqual(len(reader.read(env).files), 4)
        reader, client, env = self.reader(mk(5), p)
        with self.assertRaises(BoundaryError):
            reader.read(env)

    def test_size_boundaries_through_intake(self):
        p = SourcePolicy(max_files=4, max_file_bytes=4, max_total_bytes=8)
        reader, _, env = self.reader([SourceFile("a", b"1234", policy=p), SourceFile("b", b"1234", policy=p)], p)
        reader.read(env)
        big = SourcePolicy(max_files=4, max_file_bytes=8, max_total_bytes=64)
        files = [SourceFile("a", b"12345", policy=big)]
        reader, client, env = self.reader(files, p)  # advertised size 5 > 4
        with self.assertRaises(BoundaryError):
            reader.read(env)
        files = [SourceFile(n, b"1234", policy=p) for n in "abc"]  # total 12 > 8
        files = [SourceFile(n, b"1234", policy=big) for n in "abc"]
        reader, client, env = self.reader(files, p)
        with self.assertRaises(BoundaryError):
            reader.read(env)

    def test_oversized_or_inconsistent_blob_response_rejected(self):
        p = SourcePolicy(max_files=4, max_file_bytes=16, max_total_bytes=64)
        files = [SourceFile("a", b"hello", policy=p)]
        for tamper in (lambda v: {**v, "content": base64.b64encode(b"x" * 100000).decode()},
                       lambda v: {**v, "size": 99},
                       lambda v: {**v, "content": base64.b64encode(b"HELLO").decode()},
                       lambda v: {**v, "encoding": "utf-8"}):
            reader, _, env = self.reader(files, p, tamper=tamper)
            with self.assertRaises(BoundaryError):
                reader.read(env)

    def test_binary_blob_with_secret_rejected(self):
        files = [SourceFile("a.bin", b"\x00\xff" + b"x" * 10, policy=BIG)]
        reader, client, env = self.reader(files, BIG, tamper=lambda v: {
            **v, "content": base64.b64encode(b"\x00\xffsk-abcdefghijklmnopqrstu").decode()})
        client.rows[0]["size"] = 12
        with self.assertRaises(BoundaryError):
            reader.read(env)

    def test_envelope_bound_to_source_policy(self):
        reader, client, env = self.reader(big_files(BIG, 3), BIG)
        client.profile = make_profile()  # authorization from a different policy
        with self.assertRaises(BoundaryError):
            reader.read(env)


class EvidenceBindingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-source-policy-", dir=local_tmp())
        self.root = Path(self.temp.name).resolve()
        os.chmod(self.root, 0o700)
        self.addCleanup(self.temp.cleanup)
        self.profile = make_profile(BIG)
        self.env = envelope(self.profile)
        self.base = FrozenTree((SourceFile("src/a.txt", b"1\n", policy=BIG), SourceFile("assets/x.png", PNG, policy=BIG)), BIG)

    def candidate(self, base, profile, name="w"):
        work = base.export(self.root / name)
        (work / "src/a.txt").write_bytes(b"2\n")
        return freeze_candidate(work, envelope=envelope(profile), baseline=base, policy=profile.paths,
                                stopped=StopObservation(self.env.attempt_id, self.env.generation, True))

    def test_candidate_identity_binds_policy(self):
        cand = self.candidate(self.base, self.profile)
        text = FrozenTree((SourceFile("src/a.txt", b"1\n"),))
        legacy_profile = make_profile()
        legacy = self.candidate(text, legacy_profile, "legacy")
        other = SourcePolicy(max_files=2048, max_file_bytes=4096, max_total_bytes=1 << 20,
                             max_directory_entries=2048, max_directories=64, allow_binary=False)
        text_other = FrozenTree((SourceFile("src/a.txt", b"1\n", policy=other),), other)
        other_candidate = self.candidate(text_other, make_profile(other), "other")
        self.assertEqual(len({cand.identity, legacy.identity, other_candidate.identity}), 3)
        self.assertEqual(cand.frozen.policy, BIG)

    def test_verification_reconstructs_with_candidate_policy(self):
        cand = self.candidate(self.base, self.profile)
        receipt = RecordedVerification([0]).verify(cand, self.profile.verification, self.root / "v")
        receipt.require(cand, self.profile.verification)
        self.assertEqual((self.root / "v/assets/x.png").read_bytes(), PNG)

    def test_publication_rejects_mismatched_source_policy(self):
        cand = self.candidate(self.base, self.profile)
        receipt = RecordedVerification([0]).verify(cand, self.profile.verification, self.root / "v")
        for profile in (make_profile(), make_profile(SourcePolicy(max_files=4096, max_file_bytes=4096,
                max_total_bytes=1 << 20, max_directory_entries=2048, max_directories=64, allow_binary=True))):
            client = SimpleNamespace(profile=profile, simulated=True)
            with self.assertRaisesRegex(BoundaryError, "source policy"):
                Publisher(None, profile, client).publish(cand, receipt, public_summary="Change.")

    def test_verifier_evidence_rejects_mismatched_source_policy(self):
        cand = self.candidate(self.base, self.profile)
        journal = mock.MagicMock()
        for profile in (make_profile(), make_profile(SourcePolicy(max_files=4096, max_file_bytes=4096,
                max_total_bytes=1 << 20, max_directory_entries=2048, max_directories=64, allow_binary=True))):
            with self.assertRaisesRegex(BoundaryError, "differs from the approved"):
                _evidence(mock.MagicMock(), journal, cand, profile)

    def test_receipt_for_other_policy_candidate_is_not_reusable(self):
        cand = self.candidate(self.base, self.profile)
        receipt = RecordedVerification([0]).verify(cand, self.profile.verification, self.root / "v")
        other = SourcePolicy(max_files=2048, max_file_bytes=4096, max_total_bytes=1 << 20,
                             max_directory_entries=2048, max_directories=64, allow_binary=False)
        base = FrozenTree((SourceFile("src/a.txt", b"1\n", policy=other),), other)
        cand2 = self.candidate(base, make_profile(other), "w2")
        with self.assertRaises(BoundaryError):
            receipt.require(cand2, self.profile.verification)


sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_worker as tw  # noqa: E402  (fixtures reused; its tests are not collected here)
from dataclasses import replace  # noqa: E402
from loopn.engineering import runtime  # noqa: E402
from loopn.engineering.handoff import SourceStore, decode_source, source_packet  # noqa: E402
from loopn.engineering.podman import BackendError  # noqa: E402


class WorkerPathTests(tw.WorkerFixture):
    def setUp(self):
        real, orig_profile = tempfile.TemporaryDirectory, tw.profile
        # In this harness "/" and "/home" are owned by an unmapped uid (65534) and the
        # checkout root is group-writable, so the strict runtime ancestor check rejects
        # any local fixture (the existing worker tests fail identically). Treat only
        # those ancestors as trusted; fixture directories themselves stay strict.
        checkout = os.stat(local_tmp().parent)
        strict = runtime._trusted

        def trusted(info, *, private=False):
            if not private and (info.st_uid == 65534 or (info.st_dev, info.st_ino) == (checkout.st_dev, checkout.st_ino)):
                return strict(SimpleNamespace(st_mode=info.st_mode & ~0o022, st_uid=0), private=private)
            return strict(info, private=private)
        patcher = mock.patch.object(runtime, "_trusted", trusted)
        patcher.start()
        self.addCleanup(patcher.stop)
        with mock.patch.object(tw.tempfile, "TemporaryDirectory", lambda **kw: real(**{**kw, "dir": local_tmp()})), \
                mock.patch.object(tw, "profile", lambda: replace(orig_profile(), source=BIG)):
            super().setUp()
        self.assertTrue(str(self.root).startswith(str(local_tmp())))
        self.tree = FrozenTree(tuple(big_files(BIG)), BIG)

    def planned(self):
        ident, plan, deadline = self.prepared()
        return ident, replace(plan, tree_sha=self.tree.tree_sha), deadline

    def test_authorized_large_binary_tree_completes_worker_handoff(self):
        ident, plan, deadline = self.planned()
        receipt = self.backend.handoff(ident, plan, self.tree, deadline=deadline)
        self.assertEqual(self.backend.source(ident, plan, deadline=deadline), receipt)
        self.assertEqual((Path(plan.source) / "assets/logo.png").read_bytes(), PNG)
        self.assertEqual(sum(1 for _ in Path(plan.source).rglob("*") if _.is_file()), 1025)

    def test_packet_cannot_widen_policy_and_mismatches_fail_closed(self):
        ident, plan, deadline = self.planned()
        packet = source_packet(self.tree)
        self.assertEqual(decode_source(packet, BIG), self.tree)
        with self.assertRaises(BoundaryError):
            decode_source(packet)  # default policy: >1024 files / binary
        with self.assertRaises(BoundaryError):
            decode_source(packet, SourcePolicy(max_files=2048, max_file_bytes=4096, max_total_bytes=1 << 20,
                                               max_directory_entries=2048, max_directories=64))  # no binary
        with self.assertRaises(BoundaryError):
            SourceStore(self.policy).stage(plan, self.tree)  # default store policy
        with self.assertRaises(BoundaryError):
            SourceStore(self.policy).stage(plan, FrozenTree(tuple(self.tree.files[:2]), BIG), DEFAULT_SOURCE_POLICY)
        self.backend.handoff(ident, plan, self.tree, deadline=deadline)
        with self.assertRaises(BoundaryError):
            SourceStore(self.policy).observe(plan)  # default-policy reread refuses

    def test_default_profile_worker_rejects_large_binary_handoff(self):
        ident, plan, deadline = self.planned()
        self.service.profiles = {k: replace(v, source=DEFAULT_SOURCE_POLICY) for k, v in self.service.profiles.items()}
        with self.assertRaises(BackendError):
            self.backend.handoff(ident, plan, self.tree, deadline=deadline)


if __name__ == "__main__":
    unittest.main()
