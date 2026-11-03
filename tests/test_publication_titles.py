"""Descriptive PR titles from the redacted public summary. Self-contained, offline, in-process fakes only."""
import base64
import copy
import json
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from loopn import Controller
from loopn.engineering.ci import CIPolicy, RequiredJob
from loopn.engineering.contracts import BoundaryError, StopObservation
from loopn.engineering.github import GitHubClient, RemoteError, Response
from loopn.engineering.journal import EngineeringJournal
from loopn.engineering.profile import CommitAuthor, RepositoryProfile
from loopn.engineering.verification import RecordedVerification, VerificationProfile
from loopn.engineering.workspace import FrozenTree, PathPolicy, SourceFile, freeze_candidate, git_hash
from loopn.publish.commit import MAX_TITLE, Publisher, derive_title, generic_title

BASE = "6" * 40
TOKEN = "ghp_" + "A1b2C3d4" * 3  # synthetic
ZWSP, RLO, IDEOSPACE = "​", "‮", "　"


class FakeGitHub:
    simulated = True

    def __init__(self, policy, baseline):
        self.profile = policy
        self.refs = {policy.base_ref: BASE}
        self.commits = {BASE: {"sha": BASE, "tree": {"sha": baseline.tree_sha}, "parents": []}}
        self.blobs, self.prs, self.writes = {}, [], []
        self.lose_after = None

    def request(self, method, path, body=None):
        parsed = urllib.parse.urlsplit(path)
        suffix = parsed.path.removeprefix("/repos/" + self.profile.full_name)
        if method == "GET":
            if suffix == "":
                return Response(200, {"id": self.profile.repository_id, "full_name": self.profile.full_name})
            if suffix.startswith("/git/ref/heads/"):
                branch = suffix.removeprefix("/git/ref/heads/")
                if branch not in self.refs:
                    return Response(404, {})
                return Response(200, {"ref": "refs/heads/" + branch, "object": {"sha": self.refs[branch]}})
            if suffix.startswith("/git/commits/"):
                return Response(200, copy.deepcopy(self.commits[suffix.rsplit("/", 1)[1]]))
            if suffix == "/pulls":
                page = int(urllib.parse.parse_qs(parsed.query)["page"][0])
                return Response(200, copy.deepcopy(self.prs[(page - 1) * 100:page * 100]))
            if suffix.startswith("/pulls/"):
                number = int(suffix.rsplit("/", 1)[1])
                value = next(copy.deepcopy(pr) for pr in self.prs if pr["number"] == number)
                value["head"]["sha"] = self.refs[value["head"]["ref"]]
                value["base"]["sha"] = self.refs[value["base"]["ref"]]
                return Response(200, value)
            raise AssertionError(suffix)
        self.writes.append((method, suffix, copy.deepcopy(body)))
        if method == "POST" and suffix == "/git/blobs":
            data = base64.b64decode(body["content"])
            sha = git_hash("blob", data); self.blobs[sha] = data
            value, kind = {"sha": sha}, "CREATE_BLOB"
        elif method == "POST" and suffix == "/git/trees":
            files = tuple(SourceFile(x["path"], self.blobs[x["sha"]], int(x["mode"], 8)) for x in body["tree"])
            value, kind = {"sha": FrozenTree(files).tree_sha}, "CREATE_TREE"
        elif method == "POST" and suffix == "/git/commits":
            sha = git_hash("commit", json.dumps(body, sort_keys=True).encode() + str(len(self.commits)).encode())
            self.commits[sha] = {"sha": sha, "tree": {"sha": body["tree"]}, "parents": [{"sha": x} for x in body["parents"]]}
            value, kind = {"sha": sha}, "CREATE_COMMIT"
        elif method == "POST" and suffix == "/git/refs":
            self.refs[body["ref"].removeprefix("refs/heads/")] = body["sha"]
            value, kind = {"ref": body["ref"], "object": {"sha": body["sha"]}}, "CREATE_REF"
        elif method == "POST" and suffix == "/pulls":
            value = {"number": len(self.prs) + 1, "state": "open", "merged": False, "merged_at": None,
                     "body": body["body"], "title": body["title"],
                     "head": {"ref": body["head"], "sha": self.refs[body["head"]], "repo": {"id": self.profile.repository_id}},
                     "base": {"ref": body["base"], "sha": self.refs[body["base"]], "repo": {"id": self.profile.repository_id}}}
            self.prs.append(copy.deepcopy(value)); kind = "CREATE_PR"
        else:
            raise AssertionError(method + " " + suffix)
        if self.lose_after == kind:
            self.lose_after = None
            raise RemoteError(503)
        return Response(201, value)


class TitleDerivationTests(unittest.TestCase):
    def d(self, text):
        return derive_title(text, "t" * 32)

    def test_first_nonblank_line_and_whitespace(self):
        self.assertEqual(self.d("\n  \t \n  Fix   the\tparser \nsecond line"), "Fix the parser")
        self.assertEqual(self.d("a b" + IDEOSPACE + "c"), "a b c")

    def test_control_and_format_characters_removed(self):
        self.assertEqual(self.d("Fi\x00x\x1b[31m it" + RLO + ZWSP), "Fix[31m it")
        self.assertEqual(self.d("\x07\x08\n" + ZWSP + "\nreal"), "real")

    def test_unicode_preserved_and_cap_counts_code_points(self):
        self.assertEqual(self.d("Ünïcode ✓ 修正"), "Ünïcode ✓ 修正")
        self.assertEqual(self.d("é" * 500), "é" * MAX_TITLE)
        self.assertEqual(len(self.d("x " * 300)), MAX_TITLE - 1)  # trailing space stripped
        self.assertEqual(self.d("x" * 500), "x" * MAX_TITLE)

    def test_fallback(self):
        for text in ("", "   \n\t\n", ZWSP + RLO, "\ud800"):
            self.assertEqual(self.d(text), generic_title("t" * 32))
        self.assertEqual(generic_title("t" * 32), "Engineering task " + "t" * 12)


class PublisherTitleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-titles-")
        self.root = Path(self.temp.name)
        self.c = Controller(self.root / "controller.sqlite", clock=lambda: 1000.)
        self.journal = EngineeringJournal(self.c)
        self.profile = RepositoryProfile(101, "fixture/project", "trunk", PathPolicy(("src/",)),
            VerificationProfile((("trusted-test-command",),), "sha256:" + "a" * 64),
            CIPolicy((RequiredJob(10, ".github/workflows/verify.yml", "a" * 40, 99, "pull_request", "tests"),)),
            CommitAuthor("Fixture author", "fixture@example.invalid"))
        project = self.c.project("Titles", 101, self.profile.document)
        manifest = {"scope": {"paths": ["src/**"], "network": "none"},
                    "limits": {"max_attempts": 1, "runtime_seconds": 60},
                    "tasks": [{"id": "change", "kind": "code", "depends_on": [], "acceptance": "bounded change"}]}
        phase = self.c.phase(project, 1, manifest)
        self.c.decide(self.c.request_approval(phase, "owner"), "owner", grant=True)
        self.task = next(x["id"] for x in self.c.read("tasks") if x["local_id"] == "change")
        self.env = self.journal.reserve_simulated(self.task, self.profile, base_sha=BASE)
        self.baseline = FrozenTree((SourceFile("src/main.py", b"value = 1\n"),))
        work = self.baseline.export(self.root / "source")
        (work / "src/main.py").write_bytes(b"value = 2\n")
        self.candidate = freeze_candidate(work, envelope=self.env, baseline=self.baseline, policy=self.profile.paths,
            stopped=StopObservation(self.env.attempt_id, self.env.generation, True))
        self.verification = RecordedVerification([0]).verify(self.candidate, self.profile.verification, self.root / "v")
        self.remote = FakeGitHub(self.profile, self.baseline)
        self.publisher = Publisher(self.journal, self.profile, GitHubClient(self.profile, self.remote))

    def tearDown(self):
        self.c.close(); self.temp.cleanup()

    def publish(self, summary):
        return self.publisher.publish(self.candidate, self.verification, public_summary=summary)

    def pr_requests(self):
        return [json.loads(o["request"]) for o in self.journal.pending(self.env) if o["kind"] == "CREATE_PR"]

    def pr_writes(self):
        return [w for w in self.remote.writes if w[1] == "/pulls"]

    def test_title_reaches_fake_request_intent_and_body_is_intact(self):
        self.publish("\n  Tighten   value handling \nDetails follow.")
        sent = self.pr_writes()
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][2]["title"], "Tighten value handling")
        self.assertEqual(self.pr_requests()[0]["title"], "Tighten value handling")
        body = sent[0][2]["body"]
        self.assertIn("<!-- loopn:repository=101:task=" + self.task + " -->", body)
        self.assertIn("recorded simulation only; no native tests or agent execution", body)
        self.assertIn("Human review and merge remain separate.", body)

    def test_fallback_title_when_summary_has_no_usable_text(self):
        self.publish(ZWSP + "\n \t ")
        self.assertEqual(self.pr_writes()[0][2]["title"], generic_title(self.task))

    def test_credentials_never_reach_title_or_journal(self):
        for summary in (TOKEN + " fix", "x" * (MAX_TITLE - 5) + TOKEN, "Authorization: abc"):
            with self.subTest(summary=summary[:30]):
                self.tearDown(); self.setUp()
                self.publish(summary)
                title = self.pr_writes()[0][2]["title"]
                self.assertLessEqual(len(title), MAX_TITLE)
                for secret in (TOKEN[:8], "abc"):
                    self.assertNotIn(secret, title)
                    self.assertNotIn(secret, json.dumps(self.pr_requests()))

    def test_credential_reassembled_by_normalization_is_redacted(self):
        split = TOKEN[:3] + ZWSP + TOKEN[3:]
        nul = TOKEN[:5] + "\x00" + TOKEN[5:]
        for summary in (split + " fix", "x" * (MAX_TITLE - 5) + split, nul + " fix", "x" * (MAX_TITLE - 5) + nul):
            with self.subTest(summary=summary[:30]):
                self.assertNotIn(TOKEN[:8], derive_title(summary, "t" * 32))
                self.tearDown(); self.setUp()
                self.publish(summary)
                self.assertNotIn(TOKEN[:8], self.pr_writes()[0][2]["title"])
                self.assertNotIn(TOKEN[:8], json.dumps(self.pr_requests()))

    def test_native_gate_still_refuses(self):
        native = mock.Mock(simulated=False)
        publisher = Publisher(self.journal, self.profile, GitHubClient(self.profile, native))
        with self.assertRaises(BoundaryError):
            publisher.publish(self.candidate, self.verification, public_summary="Title")
        native.request.assert_not_called()

    def test_replay_of_new_confirmed_operation_makes_no_new_effect(self):
        first = self.publish("Descriptive title")
        writes = len(self.remote.writes)
        self.assertEqual(self.publish("Descriptive title"), first)
        self.assertEqual((len(self.remote.writes), len(self.remote.prs)), (writes, 1))
        self.assertEqual(len(self.pr_requests()), 1)

    def test_lost_pr_response_reconciles_new_title_without_duplicate(self):
        self.remote.lose_after = "CREATE_PR"
        with self.assertRaises(RemoteError):
            self.publish("Lost response title")
        writes = len(self.remote.writes)
        self.assertTrue(all(s == "CONFIRMED" for _, s in self.publisher.reconcile(self.env)))
        self.assertEqual((len(self.remote.writes), len(self.remote.prs)), (writes, 1))
        self.assertEqual(self.pr_requests()[0]["title"], "Lost response title")

    def legacy_publish(self, lose):
        """Publish with the pre-change generic title by pinning the derivation, as an older release did."""
        self.remote.lose_after = "CREATE_PR" if lose else None
        # block() is stubbed so the attempt stays authorized and replay reaches the _effect path itself.
        with mock.patch("loopn.publish.commit.derive_title", lambda s, t: generic_title(t)), \
                mock.patch.object(self.journal, "block"):
            if lose:
                with self.assertRaises(RemoteError):
                    self.publish("Legacy summary")
            else:
                self.publish("Legacy summary")

    def test_legacy_confirmed_operation_keeps_generic_title_on_replay(self):
        self.legacy_publish(False)
        writes = len(self.remote.writes)
        self.publish("Legacy summary")
        self.assertEqual((len(self.remote.writes), len(self.remote.prs)), (writes, 1))
        self.assertEqual([r["title"] for r in self.pr_requests()], [generic_title(self.task)])
        self.assertEqual(len([o for o in self.c.read("operations") if o["kind"] == "CREATE_PR"]), 1)

    def test_legacy_ambiguous_dispatch_reconciles_and_replays_without_duplicate(self):
        self.legacy_publish(True)
        writes = len(self.remote.writes)
        self.publish("Legacy summary")  # UNKNOWN dispatch is observed and confirmed, not resent
        self.assertEqual((len(self.remote.writes), len(self.remote.prs)), (writes, 1))
        self.assertEqual([r["title"] for r in self.pr_requests()], [generic_title(self.task)])
        self.assertEqual(self.pr_writes()[0][2]["title"], generic_title(self.task))
        self.assertTrue(all(s == "CONFIRMED" for _, s in self.publisher.reconcile(self.env)))

    def test_legacy_unreconciled_replay_does_not_redispatch(self):
        self.legacy_publish(True)
        self.remote.prs.clear()  # remote shows nothing: outcome stays ambiguous
        writes = len(self.remote.writes)
        with self.assertRaises(BoundaryError):
            self.publish("Legacy summary")
        self.assertEqual(len(self.remote.writes), writes)
        self.assertEqual(len(self.pr_requests()), 1)


if __name__ == "__main__":
    unittest.main()
