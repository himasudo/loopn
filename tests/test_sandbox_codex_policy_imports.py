"""Offline checks for loopn.sandbox.codex_policy and its loopn.engineering.native_policy re-export.

Expected values below were computed from the pre-relocation native_policy.py (git HEAD) and are
pinned here independently of the new module. Synthetic files live in private checkout-owned
directories; no CLI, login material, account lookup, cgroup or host temp directory is touched.
"""
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from loopn.engineering import native_policy as legacy
from loopn.engineering.ci import CIPolicy, RequiredJob
from loopn.engineering.contracts import BoundaryError, Envelope
from loopn.engineering import runtime
from loopn.engineering.profile import CommitAuthor, RepositoryProfile
from loopn.engineering.verification import VerificationProfile
from loopn.engineering.worker import WorkerBinding
from loopn.engineering.workspace import FrozenTree, PathPolicy, SourceFile
from loopn.sandbox import codex_policy as new

REPO = Path(__file__).resolve().parent.parent
FIXTURES = REPO / ".test-fixtures"
FIXTURES.mkdir(mode=0o700, exist_ok=True)
NAMES = ("dataclass", "hashlib", "json", "os", "Path", "re", "fingerprint", "BoundaryError", "digest",
         "PINNED_CLI", "WorkerBinding", "WorkerIdentityPolicy", "_toml", "CodexClientPolicy")

POLICY_ID = "08f5749d56020a98ae9f9537cfc5fd7596844fe34c5a5cd1f144f8945c6d570b"
SETTINGS_SHA = "9da06fe09d8cf8dbd87c8c181182b5ba3e4ce73434ae8a09797ca0bf2874ea98"
DOCUMENT_SHA = "59dae68ee8cafa84427b230f5ccd98aa34da86622a8915a5380601541c7b252f"
PROFILE_ID = "43cb805af071929dd567095475aac8b25e9eac1dae6864c57d90fcc1bd78cb7b"
ENVELOPE_ID = "6d1048c0161767ebf0455121892c7f097fc9b843eefad556bc6dc9d9e9dcfdf9"
ARGV_SHA = "b07131511442af1cb3a7ba2bb0d19a05f5acc63b0cb4390b89841bed91b3cd5b"
WORKER_ID = "49834e80e133609dc9042c4246bc07236a7c13c53954cfbceb81eaf95c733add"
IMAGE = "sha256:" + "d" * 64

CHECK = """
import sys; sys.path.insert(0, %r)
import socket, subprocess, os
def _no(*a, **k): raise AssertionError('forbidden at import time')
socket.socket.connect = _no; socket.create_connection = _no
subprocess.Popen.__init__ = _no; os.system = _no; os.fork = _no; os.execv = _no
before = (os.getcwd(), dict(os.environ), sorted(os.listdir('.')))
%s
assert before == (os.getcwd(), dict(os.environ), sorted(os.listdir('.'))), 'mutation'
names = %r
a = sys.modules['loopn.engineering.native_policy']
b = sys.modules['loopn.sandbox.codex_policy']
assert all(getattr(a, n) is getattr(b, n) for n in names), 'identity'
for n in ('CodexClientPolicy', 'WorkerIdentityPolicy', '_toml'):
    assert getattr(b, n).__module__ == 'loopn.sandbox.codex_policy' if n != '_toml' else b._toml.__module__ == b.__name__
print('ok')
"""


def policy():
    return new.CodexClientPolicy("a" * 64, "b" * 64, "c" * 64, IMAGE)


def subject(p=None, **changes):
    p = p or policy()
    prof = RepositoryProfile(
        101, "fixture/project", "trunk", PathPolicy(("src/",)),
        VerificationProfile((("trusted-test-command",),), "sha256:" + "a" * 64),
        CIPolicy((RequiredJob(10, ".github/workflows/verify.yml", "a" * 40, 99, "pull_request", "tests"),)),
        CommitAuthor("Fixture author", "fixture@example.invalid"))
    prof = replace(prof, runtime_bundle_digest="a" * 64, worker_binding_digest="b" * 64,
                   codex_policy_digest=p.identity)
    env = Envelope("1" * 32, 101, "2" * 32, "3" * 32, "4" * 64, prof.identity, "6" * 40, 1, "code", 60, ("src/",))
    return env, replace(prof, **changes)


TREE = FrozenTree((SourceFile("src/main.py", b"x\n"),))


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-sandbox-cp-", dir=FIXTURES)
        self.root = Path(self.temp.name)
        (self.root / "cwd").mkdir(mode=0o700)
        self.addCleanup(self.temp.cleanup)

    def fresh(self, imports):
        code = CHECK % (str(REPO), imports, NAMES)
        done = subprocess.run([sys.executable, "-I", "-c", code], cwd=self.root / "cwd",
                              env={"PYTHONPATH": str(REPO)}, capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "ok"), done.stderr)

    def test_legacy_first_in_fresh_process(self):
        self.fresh("import loopn.engineering.native_policy\nimport loopn.sandbox.codex_policy")

    def test_sandbox_first_in_fresh_process(self):
        self.fresh("import loopn.sandbox.codex_policy\nimport loopn.engineering.native_policy")

    def test_identities_and_exports(self):
        for name in NAMES:
            self.assertIs(getattr(legacy, name), getattr(new, name), name)
        self.assertEqual(set(legacy.__all__), set(NAMES))
        for cls in (new.CodexClientPolicy, new.WorkerIdentityPolicy, new._toml):
            self.assertEqual(cls.__module__, "loopn.sandbox.codex_policy")
        self.assertIn("class CodexClientPolicy", (REPO / "loopn/sandbox/codex_policy.py").read_text())
        self.assertNotIn("class CodexClientPolicy", (REPO / "loopn/engineering/native_policy.py").read_text())


class PolicyTests(unittest.TestCase):
    def test_documents_fingerprints_and_settings(self):
        p = policy()
        self.assertEqual(p.identity, POLICY_ID)
        self.assertEqual(legacy.CodexClientPolicy("a" * 64, "b" * 64, "c" * 64, IMAGE).identity, POLICY_ID)
        digest = lambda v: hashlib.sha256(json.dumps(v, sort_keys=True).encode()).hexdigest()
        self.assertEqual(digest(p.settings), SETTINGS_SHA)
        self.assertEqual(digest(p.document), DOCUMENT_SHA)
        s = p.settings
        self.assertEqual((s["approval_policy"], s["forced_login_method"], s["web_search"]),
                         ("never", "chatgpt", "disabled"))
        self.assertIs(s["permissions.loopn_m2.network.enabled"], False)
        self.assertEqual(s["permissions.loopn_m2.filesystem"][":root"], "deny")
        self.assertEqual(s["permissions.loopn_m2.filesystem"]["/client"], "deny")
        self.assertEqual(s["shell_environment_policy.inherit"], "none")
        self.assertEqual(p.document["cli_version"], "0.163.0")
        self.assertEqual(p.document["source_config"], "reject-before-start")
        self.assertIs(p.document["unattended"], False)
        self.assertEqual(p.document["image_id"], IMAGE)

    def test_toml_serialization(self):
        self.assertEqual(new._toml({"a": {"b": [1, "é", None, True]}}), '{"a"={"b"=[1, "\\u00e9", null, true]}}')
        self.assertEqual(new._toml("x\"y"), '"x\\"y"')
        self.assertEqual(new._toml(False), "false")
        self.assertEqual(new._toml({}), "{}")

    def test_invocation_argv_stdin_and_environment(self):
        p = policy()
        env, prof = subject(p)
        self.assertEqual(prof.identity, PROFILE_ID)
        self.assertEqual(env.identity, ENVELOPE_ID)
        inv = p.invocation(env, prof, TREE, prompt="héllo prompt")
        self.assertEqual(inv.argv[:15], (
            "/runtime/codex", "exec", "--strict-config", "--ignore-user-config", "--ignore-rules",
            "--ephemeral", "--json", "--cd", "/workspace", "--skip-git-repo-check", "--output-schema",
            "/policy/report.schema.json", "--output-last-message", "/out/report.json", "-c"))
        self.assertEqual(inv.argv[-1], "-")
        self.assertEqual(len(inv.argv), 71)
        self.assertEqual(hashlib.sha256(json.dumps(inv.argv).encode()).hexdigest(), ARGV_SHA)
        self.assertEqual(inv.stdin, "héllo prompt".encode())
        self.assertEqual((inv.envelope_digest, inv.cli_version), (ENVELOPE_ID, "0.163.0"))
        self.assertEqual(p.client_environment, {"PATH": "/runtime:/usr/bin:/bin", "HOME": "/client",
                                                "CODEX_HOME": "/client", "TMPDIR": "/tmp", "LANG": "C.UTF-8"})

    def test_invalid_digests_and_images(self):
        good = ("a" * 64, "b" * 64, "c" * 64, IMAGE)
        for index in range(3):
            for bad in ("", "A" * 64, "a" * 63, "a" * 65, None, 7, "sha256:" + "a" * 64):
                args = list(good); args[index] = bad
                with self.assertRaises(BoundaryError, msg=(index, bad)):
                    new.CodexClientPolicy(*args)
        for bad in ("", "d" * 64, "sha256:" + "d" * 63, "sha256:" + "D" * 64, "sha256:" + "d" * 64 + "\n",
                    "sha512:" + "d" * 64, None, b"sha256:" + b"d" * 64):
            with self.assertRaises(BoundaryError, msg=bad):
                new.CodexClientPolicy(*good[:3], bad)

    def test_mismatched_subjects_rejected(self):
        p = policy()
        env, prof = subject(p)
        cases = [
            (env, replace(prof, codex_policy_digest="0" * 64)),
            (env, replace(prof, runtime_bundle_digest="0" * 64)),
            (env, replace(prof, worker_binding_digest="0" * 64)),
            (replace(env, policy_digest="0" * 64), prof),
            (replace(env, repository_id=202), prof),
        ]
        for e, pr in cases:
            with self.assertRaises(BoundaryError):
                p.invocation(e, pr, TREE, prompt="ok")

    def test_prompt_limits(self):
        p = policy()
        env, prof = subject(p)
        self.assertEqual(len(p.invocation(env, prof, TREE, prompt="a" * 65536).stdin), 65536)
        for bad in ("a" * 65537, "é" * 32769, "", "  \n\t", None, b"bytes", 5):
            with self.assertRaises(BoundaryError, msg=repr(bad)[:20]):
                p.invocation(env, prof, TREE, prompt=bad)

    def test_repository_startup_overrides_rejected(self):
        p = policy()
        env, prof = subject(p)
        for path in (".codex/config.toml", ".agents/skills/x", ".mcp.json", ".env", "src/.CODEX/x",
                     "pkg/.Env", "a/.agents"):
            with mock.patch("subprocess.Popen", side_effect=AssertionError("no CLI")):
                with self.assertRaises(BoundaryError, msg=path):
                    p.invocation(env, prof, FrozenTree((SourceFile(path, b"fixture"),)), prompt="ok")
        p.invocation(env, prof, FrozenTree((SourceFile("src/env.py", b"fixture"),)), prompt="ok")


class MetadataTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-sandbox-auth-", dir=FIXTURES)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.root.chmod(0o700)
        self.auth = self.root / "auth.json"
        self.auth.write_bytes(b"synthetic, not a credential")
        self.auth.chmod(0o600)
        # Ancestor custody is not under test (and /home is nobody-owned on the dev VM): skip only the
        # non-private ancestor walk; the final private-directory ownership/mode check stays real.
        real = runtime._trusted
        patcher = mock.patch.object(runtime, "_trusted",
                                    lambda info, *, private=False: real(info, private=True) if private else None)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_safe_metadata_accepted_without_reading_contents(self):
        with mock.patch("builtins.open", side_effect=AssertionError("never read auth contents")):
            policy().require_auth_metadata(self.root)

    def test_unsafe_metadata_rejected(self):
        p = policy()
        self.auth.chmod(0o640)
        with self.assertRaises(BoundaryError): p.require_auth_metadata(self.root)
        self.auth.chmod(0o600)
        self.auth.write_bytes(b"")
        with self.assertRaises(BoundaryError): p.require_auth_metadata(self.root)
        self.auth.write_bytes(b"x" * 65537)
        with self.assertRaises(BoundaryError): p.require_auth_metadata(self.root)
        self.auth.unlink()
        with self.assertRaises(BoundaryError): p.require_auth_metadata(self.root)
        (self.root / "real").write_bytes(b"x"); (self.root / "real").chmod(0o600)
        self.auth.symlink_to("real")
        with self.assertRaises(BoundaryError): p.require_auth_metadata(self.root)
        self.auth.unlink()
        self.auth.mkdir()
        with self.assertRaises(BoundaryError): p.require_auth_metadata(self.root)

    def test_hardlinked_auth_rejected(self):
        os.link(self.auth, self.root / "alias")
        with self.assertRaises(BoundaryError): policy().require_auth_metadata(self.root)

    def test_startup_overrides_in_auth_directory_rejected(self):
        for name in ("config.toml", ".env", "AGENTS.md", "skills", "agents", "mcp.json", "hooks.json",
                     ".codex", ".agents", ".mcp.json", "plugins"):
            path = self.root / name
            path.touch()
            with self.assertRaises(BoundaryError, msg=name):
                policy().require_auth_metadata(self.root)
            path.unlink()
        policy().require_auth_metadata(self.root)

    def test_relative_or_private_violations_rejected(self):
        with self.assertRaises(BoundaryError): policy().require_auth_metadata("relative/dir")
        self.root.chmod(0o755)
        with self.assertRaises(BoundaryError): policy().require_auth_metadata(self.root)
        self.root.chmod(0o700)


class WorkerIdentityTests(unittest.TestCase):
    STATUS = b"CapEff:\t0000000000000000\nCapPrm:\t0000000000000000\nCapAmb:\t0000000000000000\n"

    def check(self, uid=(1102,) * 3, gid=(1102,) * 3, groups=(1102, 1200), status=None):
        identity = new.WorkerIdentityPolicy(WorkerBinding("/run/loopn/worker.sock", 1101, 1102), 1102, (1200,))
        with mock.patch("os.getresuid", return_value=uid), mock.patch("os.getresgid", return_value=gid), \
             mock.patch("os.getgroups", return_value=list(groups)), \
             mock.patch("builtins.open", return_value=io.BytesIO(status or self.STATUS)):
            identity.require_current()

    def test_identity_fingerprint(self):
        binding = WorkerBinding("/run/loopn/worker.sock", 1101, 1102)
        self.assertEqual(new.WorkerIdentityPolicy(binding, 1102, (1200, 1100)).identity, WORKER_ID)
        self.assertEqual(new.WorkerIdentityPolicy(binding, 1102, (1100, 1200)).identity, WORKER_ID)

    def test_current_identity_accepted_and_mismatches_rejected(self):
        self.check()
        for kwargs in ({"uid": (1102, 0, 1102)}, {"uid": (1103,) * 3}, {"gid": (1102, 1102, 0)},
                       {"groups": (1102,)}, {"groups": (1102, 1200, 1300)}, {"groups": (1102, 1200, 0)}):
            with self.assertRaises(BoundaryError, msg=kwargs):
                self.check(**kwargs)

    def test_capabilities_rejected(self):
        for field in ("CapEff", "CapPrm", "CapAmb"):
            status = self.STATUS.replace(field.encode() + b":\t0000000000000000", field.encode() + b":\t0000000000000001")
            with self.assertRaises(BoundaryError, msg=field):
                self.check(status=status)
        with self.assertRaises(BoundaryError): self.check(status=b"CapEff:\t0\n")
        with self.assertRaises(BoundaryError): self.check(status=b"x" * 65537)

    def test_policy_validation(self):
        binding = WorkerBinding("/run/loopn/worker.sock", 1101, 1102)
        for args in ((binding, 0), (binding, -1), (binding, 2**31), (binding, True), (binding, 5, (5, 5)),
                     (binding, 5, tuple(range(10, 18))), (binding, 5, [6]), ("binding", 5), (binding, 5, (0,))):
            with self.assertRaises(BoundaryError, msg=args):
                new.WorkerIdentityPolicy(*args)


if __name__ == "__main__":
    unittest.main()
