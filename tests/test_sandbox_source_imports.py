"""Offline checks for loopn.sandbox.source and its loopn.engineering.source re-export.

Recording fake clients only; sockets are blocked. Fresh interpreters (-I) run from a
private working directory inside the checkout.
"""
import base64
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from loopn.engineering import source as legacy
from loopn.engineering.ci import CIPolicy, RequiredJob
from loopn.engineering.contracts import BoundaryError, Envelope
from loopn.engineering.profile import CommitAuthor, RepositoryProfile
from loopn.engineering.verification import VerificationProfile
from loopn.sandbox import source as new
from loopn.sandbox.workspace import FrozenTree, PathPolicy, SourceFile, SourcePolicy

REPO = Path(__file__).resolve().parent.parent
FIXTURES = REPO / ".test-fixtures"
FIXTURES.mkdir(mode=0o700, exist_ok=True)
NAMES = ("GitHubSourceReader", "base64", "time", "BoundaryError", "FrozenTree", "SourceFile", "safe_path")
BASE = "6" * 40
PNG = b"\x89PNG\r\n\x1a\n\x00\x00\xff\xfe binary \x80\x81"
BIN = SourcePolicy(max_files=64, max_file_bytes=4096, max_total_bytes=1 << 20, allow_binary=True)

CHECK = """
import sys; sys.path.insert(0, %r)
%s
names = %r
a = sys.modules['loopn.engineering.source']
b = sys.modules['loopn.sandbox.source']
assert all(getattr(a, n) is getattr(b, n) for n in names), 'identity'
assert b.GitHubSourceReader.__module__ == 'loopn.sandbox.source'
print('ok')
"""


def profile_for(policy):
    return RepositoryProfile(101, "fixture/project", "trunk", PathPolicy(("src/",)),
        VerificationProfile((("trusted-test-command",),), "sha256:" + "a" * 64),
        CIPolicy((RequiredJob(10, ".github/workflows/verify.yml", "a" * 40, 99, "pull_request", "tests"),)),
        CommitAuthor("Fixture author", "fixture@example.invalid"), source=policy)


def envelope(profile, **kw):
    values = dict(project_id="1" * 32, repository_id=101, task_id="2" * 32, attempt_id="3" * 32,
                  phase_digest="4" * 64, policy_digest=profile.identity, base_sha=BASE, generation=1,
                  kind="code", runtime_seconds=60, allowed_paths=("src/",))
    values.update(kw)
    return Envelope(**values)


class RecordingClient:
    """Serves a fixed tree; records every call and never touches a network."""
    simulated = True

    def __init__(self, profile, files, *, refs=None, rows=None, truncated=False, tamper=None):
        self.profile, self.tamper, self.truncated = profile, tamper, truncated
        self.refs = list(refs or [BASE])
        self.calls = []
        self.files = files
        self.tree = FrozenTree(tuple(files), profile.source)
        self.blobs = {x.blob_sha: x for x in files}
        self.rows = rows if rows is not None else [
            {"path": x.path, "type": "blob", "mode": format(x.mode, "o"), "sha": x.blob_sha, "size": len(x.content)}
            for x in files]
        dirs = sorted({"/".join(x.path.split("/")[:i]) for x in files for i in range(1, len(x.path.split("/")))})
        if rows is None:
            self.rows += [{"path": d, "type": "tree", "mode": "040000", "sha": "0" * 40} for d in dirs]

    def repository(self):
        self.calls.append("repository")
        return {}

    def ref(self, name):
        self.calls.append("ref")
        return self.refs.pop(0) if len(self.refs) > 1 else self.refs[0]

    def commit(self, sha):
        self.calls.append("commit")
        return {"tree": {"sha": self.tree.tree_sha}}

    def read(self, path):
        self.calls.append(path)
        if "/git/trees/" in path:
            return {"sha": self.tree.tree_sha, "truncated": self.truncated, "tree": list(self.rows)}
        sha = path.rsplit("/", 1)[1]
        content = self.blobs[sha].content if sha in self.blobs else b""
        value = {"sha": sha, "size": len(content), "encoding": "base64",
                 "content": base64.b64encode(content).decode()}
        return self.tamper(value) if self.tamper else value


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-sandbox-src-", dir=FIXTURES)
        self.root = Path(self.temp.name)
        (self.root / "cwd").mkdir(mode=0o700)
        self.addCleanup(self.temp.cleanup)

    def fresh(self, imports):
        code = CHECK % (str(REPO), imports, NAMES)
        done = subprocess.run([sys.executable, "-I", "-c", code], cwd=self.root / "cwd",
                              env={"PYTHONPATH": str(REPO)}, capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "ok"), done.stderr)

    def test_legacy_first_in_fresh_process(self):
        self.fresh("import loopn.engineering.source\nimport loopn.sandbox.source")

    def test_sandbox_first_in_fresh_process(self):
        self.fresh("import loopn.sandbox.source\nimport loopn.engineering.source")

    def test_identities_and_exports(self):
        for name in NAMES:
            self.assertIs(getattr(legacy, name), getattr(new, name), name)
        self.assertEqual(set(legacy.__all__), set(NAMES))
        self.assertFalse(hasattr(legacy, "object_id"))


class ReaderTests(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(socket.socket, "connect", side_effect=AssertionError("network used"))
        patch.start()
        self.addCleanup(patch.stop)

    def files(self, policy=BIN):
        return [SourceFile("assets/logo.png", PNG, policy=policy),
                SourceFile("src/run.sh", b"#!/bin/sh\n", 0o100755, policy),
                SourceFile("src/a.txt", b"one\n", policy=policy)]

    def setup(self, policy=BIN, **kw):
        profile = profile_for(policy)
        client = RecordingClient(profile, self.files(policy), **kw)
        return legacy.GitHubSourceReader(client), client, envelope(profile)

    def test_exact_reconstruction_with_binary_policy(self):
        reader, client, env = self.setup()
        frozen = reader.read(env)
        self.assertIs(type(reader), new.GitHubSourceReader)
        self.assertEqual(frozen.tree_sha, client.tree.tree_sha)
        self.assertIs(frozen.policy, BIN)
        self.assertEqual({x.path: x.content for x in frozen.files}, {x.path: x.content for x in client.files})
        self.assertEqual({x.path: x.mode for x in frozen.files}["src/run.sh"], 0o100755)
        # current() twice (repository+ref), commit, tree, three blobs
        self.assertEqual(client.calls[:2], ["repository", "ref"])
        self.assertEqual(client.calls[-2:], ["repository", "ref"])
        self.assertEqual(len(client.calls), 2 + 1 + 1 + 3 + 2)
        self.assertEqual(sum("/git/blobs/" in c for c in client.calls), 3)

    def test_default_policy_refuses_binary(self):
        profile = profile_for(SourcePolicy())
        client = RecordingClient(profile_for(BIN), self.files())
        client.profile = profile
        with self.assertRaises(BoundaryError):
            new.GitHubSourceReader(client).read(envelope(profile))

    def test_policy_envelope_mismatch(self):
        reader, client, env = self.setup()
        for bad in (envelope(client.profile, policy_digest="9" * 64), envelope(client.profile, repository_id=102)):
            with self.assertRaises(BoundaryError):
                reader.read(bad)
        self.assertEqual(client.calls, [])

    def test_base_moved_on_first_and_final_reread(self):
        reader, client, env = self.setup(refs=[BASE, "7" * 40])
        with self.assertRaisesRegex(BoundaryError, "base moved"):
            reader.read(env)
        self.assertEqual(client.calls[-2:], ["repository", "ref"])
        self.assertGreater(len(client.calls), 6)
        reader, client, env = self.setup(refs=["7" * 40])
        with self.assertRaisesRegex(BoundaryError, "base moved"):
            reader.read(env)
        self.assertEqual(client.calls, ["repository", "ref"])

    def test_truncated_tree(self):
        reader, client, env = self.setup(truncated=True)
        with self.assertRaisesRegex(BoundaryError, "complete bounded"):
            reader.read(env)
        self.assertFalse(any("/git/blobs/" in c for c in client.calls))

    def test_invalid_blob_identity(self):
        cases = {
            "bytes": lambda v: dict(v, content=base64.b64encode(b"X" * v["size"]).decode()),
            "sha": lambda v: dict(v, sha="8" * 40),
            "size": lambda v: dict(v, size=v["size"] + 1),
            "encoding": lambda v: dict(v, encoding="utf-8"),
            "base64": lambda v: dict(v, content="!!!notbase64"),
        }
        for name, tamper in cases.items():
            with self.subTest(name):
                reader, _, env = self.setup(tamper=tamper)
                with self.assertRaises(BoundaryError):
                    reader.read(env)
        reader, client, env = self.setup()
        client.rows[0] = dict(client.rows[0], sha="not-a-sha")
        with self.assertRaises(BoundaryError):
            reader.read(env)

    def test_disallowed_entry_types(self):
        for name, change in {
            "symlink": {"mode": "120000"}, "submodule": {"type": "commit", "mode": "160000"},
            "badmode": {"mode": "100666"}, "oversize": {"size": 4097}, "badsize": {"size": True},
        }.items():
            with self.subTest(name):
                reader, client, env = self.setup()
                client.rows[0] = dict(client.rows[0], **change)
                with self.assertRaisesRegex(BoundaryError, "requires review"):
                    reader.read(env)
        reader, client, env = self.setup()
        client.rows.append({"path": "src/A.TXT", "type": "blob", "mode": "100644", "sha": "1" * 40, "size": 1})
        with self.assertRaisesRegex(BoundaryError, "case-colliding"):
            reader.read(env)
        reader, client, env = self.setup()
        client.rows.append({"path": "../escape", "type": "blob", "mode": "100644", "sha": "1" * 40, "size": 1})
        with self.assertRaises(BoundaryError):
            reader.read(env)

    def test_protected_secret_paths_refused(self):
        profile = profile_for(BIN)
        for path in ("src/id_rsa.pem", ".git/config"):
            with self.subTest(path):
                with self.assertRaises(BoundaryError):
                    client = RecordingClient(profile, [SourceFile(path, b"x", policy=BIN)])
                    legacy.GitHubSourceReader(client).read(envelope(profile))

    def test_deadline_exhaustion(self):
        profile = profile_for(BIN)
        client = RecordingClient(profile, self.files())
        for jump_at in (1, 2, 4):  # before first call, after a call, mid-run
            ticks = {"n": 0}
            def clock(jump_at=jump_at, ticks=ticks):
                ticks["n"] += 1
                return 0.0 if ticks["n"] <= jump_at else 1000.0
            with self.subTest(jump_at=jump_at), self.assertRaisesRegex(BoundaryError, "deadline|time bounds"):
                new.GitHubSourceReader(client, monotonic=clock).read(envelope(profile))

    def test_request_count_within_bound(self):
        policy = SourcePolicy(max_files=1, max_file_bytes=4096, max_total_bytes=1 << 20, allow_binary=True)
        profile = profile_for(policy)
        client = RecordingClient(profile, [SourceFile("src/a.txt", b"x", policy=policy)])
        new.GitHubSourceReader(client).read(envelope(profile))
        self.assertEqual(len(client.calls), 7)
        self.assertLessEqual(len(client.calls), policy.max_files + 8)


if __name__ == "__main__":
    unittest.main()
