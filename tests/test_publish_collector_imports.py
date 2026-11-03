import itertools
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
NAMES = ("GitHubCICollector", "CheckoutEvidence", "positive")
MODULES = ["loopn", "loopn.publish.collector", "loopn.engineering.collector", "loopn.engineering.checkout"]

# Fresh process: imports must not touch the network or create/open files outside imports of source.
SCRIPT = r'''
import os, sys, socket, importlib
def deny(*a, **k):
    raise AssertionError("network use during import")
socket.socket.connect = deny
socket.create_connection = deny
socket.getaddrinfo = deny
events = []
def hook(event, args):
    if event == "open" and len(args) > 1:
        mode, flags = args[1], args[2]
        if isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
            events.append(("write-open", args[0]))
    elif event in ("os.mkdir", "os.remove", "os.rename", "os.rmdir", "subprocess.Popen", "os.system",
                   "shutil.rmtree", "socket.connect"):
        events.append((event, args[0] if args else None))
sys.addaudithook(hook)
for name in sys.argv[1:]:
    importlib.import_module(name)
import loopn.publish.collector as P, loopn.engineering.collector as L
for n in %r:
    assert getattr(P, n) is getattr(L, n), n
    assert getattr(P, n).__module__ == "loopn.publish.collector", n
assert not [e for e in events if e[0] != "write-open" or "__pycache__" not in str(e[1])], events
print("ok")
''' % (NAMES,)


class PublishCollectorImportTests(unittest.TestCase):
    def test_import_orders_in_fresh_processes_without_effects(self):
        with tempfile.TemporaryDirectory() as cwd:
            before = os.listdir(cwd)
            env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1")
            for r in (1, 2, 3, 4):
                for order in itertools.permutations(MODULES, r):
                    with self.subTest(order=order):
                        proc = subprocess.run([sys.executable, "-c", SCRIPT, *order], capture_output=True,
                                              text=True, env=env, cwd=cwd, timeout=60)
                        self.assertEqual(proc.returncode, 0, f"{order}: {proc.stderr}")
                        self.assertEqual(proc.stdout.strip(), "ok")
            self.assertEqual(os.listdir(cwd), before)

    def test_legacy_module_is_exports_only(self):
        src = (ROOT / "loopn" / "engineering" / "collector.py").read_text()
        self.assertNotIn("\nclass ", src)
        self.assertNotIn("\ndef ", src)
        new = (ROOT / "loopn" / "publish" / "collector.py").read_text()
        self.assertIn("\nclass GitHubCICollector", new)
        self.assertIn("from loopn.engineering.checkout import ReviewedCheckoutObserver", new)

    def test_positive_rejects_non_positive_ints(self):
        from loopn.publish.collector import positive
        from loopn.publish.ci import CINotReady
        self.assertEqual(positive(3), 3)
        for bad in (0, -1, True, 1.0, "1", None):
            with self.subTest(bad=bad), self.assertRaises(CINotReady):
                positive(bad)


class NewPathBehaviorTests(unittest.TestCase):
    def test_simple_exact_head_collection_through_new_path(self):
        import test_simple_ci as S
        from loopn.engineering.github import GitHubClient
        from loopn.publish.collector import GitHubCICollector
        from loopn.publish.ci import evaluate_ci
        remote = S.Transport(S.simple_policy())
        client = GitHubClient(remote.profile, remote)
        snap = GitHubCICollector(client, clock=lambda: 1000.).collect(remote.revision, remote.branch)
        self.assertEqual((snap.runs, snap.mode), ((), "simple"))
        receipt = evaluate_ci(snap.revision, client.profile.ci, snap, now=1000.)
        self.assertEqual(receipt.selections, ((50,),))
        self.assertFalse(receipt.checkout_attested)
        remote.checks = [S.check_row(50, head="8" * 40)]
        with self.assertRaises(Exception) as ctx:
            GitHubCICollector(client, clock=lambda: 1000.).collect(remote.revision, remote.branch)
        self.assertEqual(type(ctx.exception).__name__, "CINotReady")

    def test_strict_checkout_evidence_through_new_path(self):
        import test_collector as C
        from loopn.engineering.github import GitHubClient
        from loopn.engineering.workspace import git_hash
        from loopn.engineering.contracts import BoundaryError
        from loopn.publish.ci import CINotReady, evaluate_ci
        from loopn.publish.collector import CheckoutEvidence, GitHubCICollector
        remote = C.CITransport()
        client = GitHubClient(remote.profile, remote)

        def observer(revision, raw, workflow, jobs):
            return CheckoutEvidence(client.profile.identity, raw["id"], raw["run_attempt"],
                                    git_hash("blob", workflow), revision.head_sha, (), True)

        def collect(obs):
            return GitHubCICollector(client, clock=lambda: 1000., checkout_observer=obs).collect(
                remote.revision, remote.branch)

        snap = collect(observer)
        self.assertTrue(snap.runs[0].checkout_attested)
        self.assertEqual(evaluate_ci(snap.revision, client.profile.ci, snap, now=1000.).selections,
                         ((20, 1, 40, 50),))
        self.assertFalse(collect(None).runs[0].checkout_attested)
        for field, value in (("policy_digest", "b" * 64), ("run_id", 21), ("attempt", 2),
                             ("workflow_blob_sha", "b" * 40), ("simulated", False)):
            with self.subTest(field=field), self.assertRaises(CINotReady):
                collect(lambda *a, f=field, v=value: replace(observer(*a), **{f: v}))
        remote.simulated = False  # native client: simulated observer cannot enroll; gate stays closed
        with self.assertRaisesRegex(BoundaryError, "native gate closed"):
            collect(observer)


if __name__ == "__main__":
    unittest.main()
