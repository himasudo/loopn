"""Offline checks for the publication protocol extraction into loopn.publish.commit.

Self-contained: in-memory journal and client doubles; no network, token, subprocess or native gate.
"""
import dataclasses
import itertools
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from loopn.engineering.contracts import BoundaryError, Envelope
from loopn.engineering.profile import CommitAuthor, RepositoryProfile
from loopn.engineering.verification import VerificationProfile, VerificationReceipt
from loopn.engineering.workspace import Candidate, FrozenTree, PathPolicy, SourceFile, SourcePolicy
from loopn.publish.ci import CINotReady, CIPolicy, PRRevision, RequiredJob
from loopn.publish.github import RemoteError

ROOT = Path(__file__).resolve().parents[1]
NAMES = ("Publisher", "OutcomeUnknown")
MODULES = ["loopn", "loopn.publish.commit", "loopn.engineering.publication", "loopn.engineering.pipeline"]
BASE = "b" * 40
COMMIT = "c" * 40

SCRIPT = r'''
import os, sys, socket, importlib
def deny(*a, **k):
    raise AssertionError("network use during import")
socket.socket.connect = deny
socket.create_connection = deny
socket.getaddrinfo = deny
events = []
def hook(event, args):
    if event == "open" and len(args) > 2:
        flags = args[2]
        if isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
            events.append(("write-open", args[0]))
        if os.path.basename(str(args[0])) in ("environ", ".netrc", "credentials", "token", "hosts.yml"):
            events.append(("credential-open", args[0]))
    elif event in ("os.mkdir", "os.remove", "os.rename", "os.rmdir", "subprocess.Popen", "os.system",
                   "shutil.rmtree", "socket.connect"):
        events.append((event, args[0] if args else None))
sys.addaudithook(hook)
for name in sys.argv[1:]:
    importlib.import_module(name)
import loopn.publish.commit as P, loopn.engineering.publication as L
for n in %r:
    assert getattr(P, n) is getattr(L, n), n
    assert getattr(P, n).__module__ == "loopn.publish.commit", n
assert not [e for e in events if e[0] != "write-open" or "__pycache__" not in str(e[1])], events
print("ok")
''' % (NAMES,)


class ImportTests(unittest.TestCase):
    def test_import_orders_in_fresh_processes_without_effects(self):
        with tempfile.TemporaryDirectory() as cwd:
            env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONDONTWRITEBYTECODE="1")
            for r in (1, 2, 3):
                for order in itertools.permutations(MODULES, r):
                    with self.subTest(order=order):
                        proc = subprocess.run([sys.executable, "-c", SCRIPT, *order], capture_output=True,
                                              text=True, env=env, cwd=cwd, timeout=60)
                        self.assertEqual(proc.returncode, 0, f"{order}: {proc.stderr}")
                        self.assertEqual(proc.stdout.strip(), "ok")
            self.assertEqual(os.listdir(cwd), [])

    def test_legacy_module_is_exports_only(self):
        src = (ROOT / "loopn" / "engineering" / "publication.py").read_text()
        self.assertNotIn("\nclass ", src)
        self.assertNotIn("\ndef ", src)
        new = (ROOT / "loopn" / "publish" / "commit.py").read_text()
        for name in NAMES:
            self.assertIn("\nclass " + name, new)
        self.assertNotIn("from .", new)

    def test_identity_in_process(self):
        import loopn.engineering.publication as L
        import loopn.publish.commit as P
        for n in NAMES:
            self.assertIs(getattr(L, n), getattr(P, n))
        self.assertTrue(issubclass(P.OutcomeUnknown, BoundaryError))


def make_profile(**kw):
    return RepositoryProfile(101, "fixture/project", "trunk", PathPolicy(("src/",)),
        VerificationProfile((("trusted-test-command",),), "sha256:" + "a" * 64),
        CIPolicy((RequiredJob(10, ".github/workflows/verify.yml", "a" * 40, 99, "pull_request", "tests"),)),
        CommitAuthor("Fixture author", "fixture@example.invalid"), **kw)


def make_candidate(profile):
    before = FrozenTree((SourceFile("src/a.txt", b"one\n"),))
    after = FrozenTree((SourceFile("src/a.txt", b"two\n"),))
    envelope = Envelope("a" * 32, 101, "1" * 32, "2" * 32, "1" * 64, "2" * 64,
                        BASE, 1, "code", 60, ("src/",))
    cand = Candidate(envelope, before, after, profile.task_paths(("src/",)), ("src/a.txt",), True)
    receipt = VerificationReceipt(cand.identity, after.tree_sha, profile.verification.identity, (0,), True)
    return cand, receipt


class Journal:
    """In-memory durable-journal double. `log` is the ordered record of every call."""

    def __init__(self):
        self.log, self.ops, self.parent, self.state = [], {}, None, "active"
        self.authority = True
        self.summary = None

    def bind_publication(self, envelope, profile):
        self.log.append("bind")
        return profile.branch(envelope.task_id)

    def plan(self, envelope, profile, candidate, summary, observed_head):
        self.log.append("plan")
        self.summary = summary
        if self.parent is None:
            self.parent = observed_head or envelope.base_sha
        return {"parent_sha": self.parent}

    def intent(self, envelope, profile, kind, request):
        key = (kind, json.dumps(request, sort_keys=True))
        if key not in self.ops:
            self.ops[key] = {"id": len(self.ops) + 1, "kind": kind, "request": key[1], "state": "NOT_SENT",
                             "external_ref": None, "dispatch_generation": None}
            self.log.append("intent:" + kind)
        return self.ops[key]["id"]

    def _get(self, op_id):
        return next(o for o in self.ops.values() if o["id"] == op_id)

    def operation(self, op_id):
        return dict(self._get(op_id))

    def begin_dispatch(self, op_id):
        op = self._get(op_id)
        op["dispatch_generation"] = 1
        op["state"] = "DISPATCHED"
        self.log.append("dispatch:" + op["kind"])

    def confirm(self, op_id, ref):
        op = self._get(op_id)
        op["state"], op["external_ref"] = "CONFIRMED", ref
        self.log.append("confirm:" + op["kind"])

    def unknown(self, op_id):
        op = self._get(op_id)
        op["state"] = "UNKNOWN"
        self.log.append("unknown:" + op["kind"])

    def pending(self, envelope):
        return [dict(o) for o in self.ops.values()]

    def require_authority(self, envelope, profile):
        self.log.append("authority")
        if not self.authority:
            raise BoundaryError("authority revoked")

    def remember(self, envelope, **kw):
        self.log.append("remember")

    def block(self, envelope):
        self.state = "blocked"
        self.log.append("block")

    def wait_ci(self, envelope):
        self.state = "waiting_ci"
        self.log.append("wait_ci")

    def review_ready(self, envelope, profile, snapshot):
        self.log.append("review_ready")
        return "ready"


class Client:
    simulated = True

    def __init__(self, profile):
        self.profile = profile
        self.refs, self.commits, self.prs, self.writes, self.events = {profile.base_ref: BASE}, {}, {}, [], []
        self.base_tree = None
        self.lose_commit = False
        self.fail_ref_write = None

    def repository(self):
        self.events.append("repository")

    def ref(self, name):
        return self.refs.get(name)

    def commit(self, sha):
        if sha == BASE:
            return {"tree": {"sha": self.base_tree}, "parents": []}
        return self.commits[sha]

    def create_commit(self, candidate, parent, summary, authorize):
        authorize()
        self.events.append("create_commit")
        self.writes.append("commit")
        self.commits[COMMIT] = {"tree": {"sha": candidate.frozen.tree_sha}, "parents": [{"sha": parent}]}
        if self.lose_commit:
            raise RemoteError("response lost")
        return COMMIT

    def write(self, method, path, body):
        self.events.append(method + " " + path)
        self.writes.append(method + " " + path)
        if self.fail_ref_write:
            raise self.fail_ref_write
        if path == "/git/refs":
            self.refs[body["ref"].removeprefix("refs/heads/")] = body["sha"]
        elif path.startswith("/git/refs/heads/"):
            self.refs[path.removeprefix("/git/refs/heads/")] = body["sha"]
        elif path == "/pulls":
            self.prs[body["head"]] = {"number": 7, "body": body["body"]}
            return {"number": 7}
        return {}

    def pull_requests(self, branch):
        return [{"number": self.prs[branch]["number"]}] if branch in self.prs else []

    def pr(self, number, branch, expected_head):
        row = self.prs[branch]
        if self.refs.get(branch) != expected_head:
            raise BoundaryError("PR head differs")
        return {**row, "base": {"sha": self.refs[self.profile.base_ref]}}


class Fixture(unittest.TestCase):
    def setUp(self):
        from loopn.publish.commit import Publisher
        self.profile = make_profile()
        self.cand, self.receipt = make_candidate(self.profile)
        self.journal = Journal()
        self.client = Client(self.profile)
        self.client.base_tree = self.cand.baseline.tree_sha
        self.pub = Publisher(self.journal, self.profile, self.client)
        self.env = self.cand.envelope
        self.branch = self.profile.branch(self.env.task_id)

    def publish(self, summary="Public change."):
        return self.pub.publish(self.cand, self.receipt, public_summary=summary)


class DurabilityTests(Fixture):
    def test_publish_happy_path_and_intent_precedes_dispatch(self):
        self.assertEqual(self.publish(), (7, COMMIT))
        log = self.journal.log
        for kind in ("CREATE_COMMIT", "CREATE_REF", "CREATE_PR"):
            self.assertLess(log.index("intent:" + kind), log.index("dispatch:" + kind), kind)
            self.assertLess(log.index("dispatch:" + kind), log.index("confirm:" + kind), kind)
        self.assertEqual(self.client.writes, ["commit", "POST /git/refs", "POST /pulls"])
        self.assertLess(log.index("dispatch:CREATE_COMMIT"), log.index("dispatch:CREATE_REF"))
        self.assertEqual(self.client.refs[self.branch], COMMIT)

    def test_dispatch_is_recorded_before_the_client_write(self):
        seen = []
        original = self.client.create_commit

        def spy(*a, **k):
            seen.append(list(self.journal.log))
            return original(*a, **k)
        self.client.create_commit = spy
        self.publish()
        self.assertIn("intent:CREATE_COMMIT", seen[0])
        self.assertIn("dispatch:CREATE_COMMIT", seen[0])

    def test_confirmed_effects_are_read_back_without_redispatch(self):
        self.publish()
        writes, log = list(self.client.writes), len(self.journal.log)
        self.assertEqual(self.publish(), (7, COMMIT))
        self.assertEqual(self.client.writes, writes)
        self.assertEqual([x for x in self.journal.log[log:] if x.startswith(("dispatch", "unknown"))], [])

    def test_confirmed_effect_that_disappeared_is_unknown_not_rewritten(self):
        from loopn.publish.commit import OutcomeUnknown
        self.publish()
        writes = list(self.client.writes)
        del self.client.refs[self.branch]
        with self.assertRaises(OutcomeUnknown):
            self.publish()
        self.assertEqual(self.client.writes, writes)
        self.assertEqual(self.journal.state, "blocked")

    def test_ambiguous_effect_stays_blocked_without_repeated_writes(self):
        from loopn.publish.commit import OutcomeUnknown
        self.client.lose_commit = True
        with self.assertRaises(RemoteError):
            self.publish()
        self.assertEqual(self.journal.state, "blocked")
        self.assertEqual(self.client.writes, ["commit"])
        # The commit may exist remotely but was never recorded: no search, no second write.
        self.client.lose_commit = False
        for _ in range(3):
            with self.assertRaises(OutcomeUnknown):
                self.publish()
        self.assertEqual(self.client.writes, ["commit"])
        self.assertEqual(self.journal.log.count("dispatch:CREATE_COMMIT"), 1)

    def test_unconfirmed_write_readback_records_unknown(self):
        from loopn.publish.commit import OutcomeUnknown
        original = self.client.write
        # Accepted but not applied: exact-resource read-back must not confirm it.
        self.client.write = lambda m, p, b: {} if p == "/git/refs" else original(m, p, b)
        with self.assertRaises(OutcomeUnknown):
            self.publish()
        self.assertIn("unknown:CREATE_REF", self.journal.log)
        self.assertNotIn("dispatch:CREATE_PR", self.journal.log)

    def test_interruption_after_dispatch_records_unknown(self):
        self.client.fail_ref_write = KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.publish()
        self.assertIn("dispatch:CREATE_REF", self.journal.log)
        self.assertIn("unknown:CREATE_REF", self.journal.log)
        self.assertNotIn("confirm:CREATE_REF", self.journal.log)
        self.assertEqual(self.journal.state, "blocked")
        self.assertEqual(self.client.writes.count("POST /git/refs"), 1)

    def test_authority_revocation_refuses_dispatch_of_remote_write(self):
        self.journal.authority = False
        with self.assertRaises(BoundaryError):
            self.publish()
        self.assertEqual(self.client.writes, [])
        self.assertEqual(self.journal.state, "blocked")

    def test_summary_is_redacted_before_it_is_journaled(self):
        secret = "ghp_" + "A" * 30
        self.publish("Fix. token " + secret + " authorization: Bearer xyz")
        self.assertNotIn(secret, self.journal.summary)
        self.assertNotIn("Bearer xyz", self.journal.summary)
        self.assertIn("[REDACTED]", self.journal.summary)
        self.assertNotIn(secret, self.client.prs[self.branch]["body"])
        for bad in ("", "  ", "x" * 2001, None):
            with self.subTest(bad=bad), self.assertRaises(BoundaryError):
                self.publish(bad)


class RefusalTests(Fixture):
    def untouched(self):
        self.assertEqual(self.journal.log, [])
        self.assertEqual(self.client.writes + self.client.events, [])

    def test_native_publication_refused_before_external_effects(self):
        self.client.simulated = False
        with self.assertRaises(BoundaryError) as ctx:
            self.publish()
        self.assertIn("native gate closed", str(ctx.exception))
        self.untouched()
        self.client.simulated = True
        native = dataclasses.replace(self.cand, simulated=False)
        with self.assertRaises(BoundaryError):
            self.pub.publish(native, self.receipt, public_summary="x")
        self.untouched()
        with self.assertRaises(BoundaryError):
            self.pub.publish(self.cand, dataclasses.replace(self.receipt, simulated=False), public_summary="x")
        self.untouched()

    def test_source_policy_binding(self):
        from loopn.publish.commit import Publisher
        strict = SourcePolicy(max_files=10, max_file_bytes=1024, max_total_bytes=4096,
                              max_directory_entries=10, max_directories=4, allow_binary=False)
        other = dataclasses.replace(self.profile, source=strict)
        with self.assertRaises(BoundaryError):
            Publisher(self.journal, other, Client(other)).publish(self.cand, self.receipt, public_summary="x")
        self.untouched()

    def test_client_profile_mismatch_and_non_code_task(self):
        from loopn.publish.commit import Publisher
        other = dataclasses.replace(self.profile, repository_id=102)
        with self.assertRaises(BoundaryError):
            Publisher(self.journal, other, self.client)
        inv = dataclasses.replace(self.env, kind="investigation")
        with self.assertRaises(BoundaryError):
            self.pub.publish(dataclasses.replace(self.cand, envelope=inv), self.receipt, public_summary="x")
        self.untouched()

    def test_unverified_candidate_and_missing_author(self):
        bad = dataclasses.replace(self.receipt, exit_codes=(1,))
        with self.assertRaises(BoundaryError):
            self.pub.publish(self.cand, bad, public_summary="x")
        self.untouched()
        self.pub.profile = dataclasses.replace(self.profile, author=None)
        with self.assertRaises(BoundaryError):
            self.publish()
        self.untouched()

    def test_worker_verification_import_is_lazy_and_resolved_from_engineering(self):
        profile = dataclasses.replace(self.profile, worker_binding_digest="3" * 64)
        self.pub.profile = profile
        cand, receipt = make_candidate(profile)
        with mock.patch("loopn.engineering.verifier.require_worker_verification",
                        side_effect=BoundaryError("worker evidence missing")) as req:
            with self.assertRaises(BoundaryError) as ctx:
                self.pub.publish(cand, receipt, public_summary="x")
        self.assertEqual(str(ctx.exception), "worker evidence missing")
        req.assert_called_once()
        self.assertNotIn("dispatch:CREATE_COMMIT", self.journal.log)
        self.assertEqual(self.client.writes, [])


class ReconcileAndReadinessTests(Fixture):
    def snapshot(self, **kw):
        values = dict(repository_id=101, pr_number=7, head_sha=COMMIT, base_sha=BASE)
        values.update(kw)
        return SimpleNamespace(revision=PRRevision(**values))

    def test_reconcile_performs_no_writes_or_authority_revival(self):
        self.client.lose_commit = True
        with self.assertRaises(RemoteError):
            self.publish()
        self.client.lose_commit = False
        self.journal.authority = False
        log, writes = len(self.journal.log), list(self.client.writes)
        self.assertEqual(self.pub.reconcile(self.env), ((1, "UNKNOWN"),))
        self.assertEqual(self.client.writes, writes)
        self.assertEqual(self.journal.log[log:], [])
        self.assertEqual(self.journal.state, "blocked")

    def test_reconcile_confirms_exact_remote_state_only(self):
        self.client.fail_ref_write = RemoteError("lost")
        with self.assertRaises(RemoteError):
            self.publish()
        # The ref write actually landed although its response was lost.
        self.client.refs[self.branch] = COMMIT
        writes, log = list(self.client.writes), len(self.journal.log)
        self.journal.authority = False
        result = self.pub.reconcile(self.env)
        self.assertIn((2, "CONFIRMED"), result)
        self.assertEqual(self.client.writes, writes)
        self.assertNotIn("authority", self.journal.log[log:])
        self.assertNotIn("dispatch:CREATE_PR", self.journal.log)

    def test_ci_readiness_accepts_exact_revision_and_rejects_moved_ones(self):
        self.publish()
        self.assertEqual(self.pub.review_ready(self.env, self.snapshot()), "ready")
        self.assertEqual(self.journal.log.count("review_ready"), 1)
        for label, change in (("head", dict(head_sha="d" * 40)), ("base", dict(base_sha="e" * 40)),
                              ("repository", dict(repository_id=102))):
            with self.subTest(label), self.assertRaises(BoundaryError):
                self.pub.review_ready(self.env, self.snapshot(**change))
        self.assertEqual(self.journal.log.count("review_ready"), 1)
        self.assertEqual(self.journal.state, "blocked")

    def test_ci_readiness_rejects_moved_remote_branch_and_base(self):
        self.publish()
        self.client.refs[self.profile.base_ref] = "e" * 40
        with self.assertRaises(BoundaryError):
            self.pub.review_ready(self.env, self.snapshot())
        self.client.refs[self.profile.base_ref] = BASE
        self.client.refs[self.branch] = "d" * 40
        with self.assertRaises(BoundaryError):
            self.pub.review_ready(self.env, self.snapshot())
        self.assertEqual(self.journal.log.count("review_ready"), 0)

    def test_ci_not_ready_waits_instead_of_blocking(self):
        self.publish()
        self.journal.review_ready = mock.Mock(side_effect=CINotReady("pending"))
        with self.assertRaises(CINotReady):
            self.pub.review_ready(self.env, self.snapshot())
        self.assertEqual(self.journal.state, "waiting_ci")


if __name__ == "__main__":
    unittest.main()
