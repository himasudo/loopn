"""Incremental base_tree publication. In-process transports only; no network, token or native gate."""
import base64
import hashlib
import json
import unittest
from unittest import mock

from loopn.engineering.ci import CIPolicy, RequiredJob
from loopn.engineering.contracts import BoundaryError
from loopn.engineering.github import GitHubClient, GitHubHTTP, Response
from loopn.engineering.profile import CommitAuthor, RepositoryProfile
from loopn.engineering.verification import VerificationProfile
from loopn.engineering.workspace import Candidate, FrozenTree, PathPolicy, SourceFile, SourcePolicy

PNG = b"\x89PNG\r\n\x1a\n\x00\x00\xff\xfe binary \x80\x81"
POLICY = SourcePolicy(max_files=2048, max_file_bytes=2 << 20, max_total_bytes=16 << 20,
                      max_directory_entries=2048, max_directories=64, allow_binary=True)
PARENT = "6" * 40


def make_profile(source=POLICY):
    return RepositoryProfile(101, "fixture/project", "trunk", PathPolicy(("src/", "assets/")),
        VerificationProfile((("trusted-test-command",),), "sha256:" + "a" * 64),
        CIPolicy((RequiredJob(10, ".github/workflows/verify.yml", "a" * 40, 99, "pull_request", "tests"),)),
        CommitAuthor("Fixture author", "fixture@example.invalid"), source=source)


def blob_id(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def tree_id(entries):
    """Independent Git tree hashing over {path: (octal mode, blob sha)}; shares no code with the product."""
    def build(prefix):
        groups = {}
        for path, (mode, sha) in entries.items():
            if path.startswith(prefix):
                head, _, tail = path[len(prefix):].partition("/")
                groups.setdefault(head, []).append((tail, mode, sha))
        rows = []
        for head, items in groups.items():
            name = head.encode()
            if len(items) == 1 and not items[0][0]:
                _, mode, sha = items[0]
                rows.append((name, mode.encode() + b" " + name + b"\0" + bytes.fromhex(sha)))
            else:
                rows.append((name + b"/", b"40000 " + name + b"\0" + bytes.fromhex(build(prefix + head + "/"))))
        body = b"".join(raw for _, raw in sorted(rows))
        return hashlib.sha1(b"tree %d\0" % len(body) + body).hexdigest()
    return build("")


class ReconstructingTransport:
    """Models GitHub base_tree semantics and hashes the reconstructed tree itself."""
    simulated = True

    def __init__(self, baseline, *, wrong_blob=False, wrong_tree=False):
        self.trees = {baseline.tree_sha: {x.path: (format(x.mode, "o"), x.blob_sha) for x in baseline.files}}
        self.known = {x.blob_sha for x in baseline.files}
        self.uploaded, self.writes, self.created = [], [], []
        self.wrong_blob, self.wrong_tree = wrong_blob, wrong_tree

    def request(self, method, path, body=None):
        suffix = path.removeprefix("/repos/fixture/project")
        self.writes.append((method, suffix, body))
        if suffix == "/git/blobs":
            data = base64.b64decode(body["content"], validate=True)
            sha = blob_id(data)
            self.known.add(sha); self.uploaded.append(sha)
            return Response(201, {"sha": "0" * 40 if self.wrong_blob else sha})
        if suffix == "/git/trees":
            entries = dict(self.trees[body["base_tree"]])  # unknown base fails loudly
            for row in body["tree"]:
                assert row["sha"] in self.known, "tree references a blob the remote lacks"
                entries[row["path"]] = (row["mode"], row["sha"])
            sha = tree_id(entries)
            self.trees[sha] = entries
            return Response(201, {"sha": "f" * 40 if self.wrong_tree else sha})
        if suffix == "/git/commits":
            self.created.append(body)
            return Response(201, {"sha": "c" * 40})
        raise AssertionError(suffix)

    def tree_rows(self):
        return [w[2] for w in self.writes if w[1] == "/git/trees"][0]


def files(count=1100):
    out = [SourceFile("src/pkg/f%04d.txt" % i, b"v%d\n" % i, policy=POLICY) for i in range(count)]
    out.append(SourceFile("assets/logo.png", PNG, policy=POLICY))
    out.append(SourceFile("assets/tool.sh", b"#!/bin/sh\n", 0o100644, POLICY))
    return out


def candidate(base_files, edit):
    baseline = FrozenTree(tuple(base_files), POLICY)
    frozen = FrozenTree(tuple(edit(list(base_files))), POLICY)
    return Candidate(None, baseline, frozen, PathPolicy(("src/", "assets/")), (), True)


def replace(rows, path, content=None, mode=None):
    out = []
    for x in rows:
        if x.path == path:
            x = SourceFile(path, x.content if content is None else content, x.mode if mode is None else mode, POLICY)
        out.append(x)
    return out


def one_edit(rows):
    return replace(rows, "src/pkg/f0000.txt", b"x\n")


class IncrementalPublicationTests(unittest.TestCase):
    def publish(self, cand, **kw):
        transport = ReconstructingTransport(cand.baseline, **kw)
        commit = GitHubClient(make_profile(), transport).create_commit(cand, PARENT, "Change.", authorize=lambda: None)
        return transport, commit

    def test_sparse_change_over_1024_files_with_binary_and_large_file(self):
        big = b"L" * (1536 * 1024) + b"\x00"  # above the legacy 1 MiB per-file limit
        base = files() + [SourceFile("assets/big.bin", b"\x00small", policy=POLICY)]
        cand = candidate(base, lambda rows: replace(rows, "assets/big.bin", big) + [
            SourceFile("assets/new.png", PNG + b"2", policy=POLICY)])
        self.assertGreater(len(cand.baseline.files), 1024)
        transport, commit = self.publish(cand)
        self.assertEqual(commit, "c" * 40)
        self.assertEqual(sorted(transport.uploaded), sorted([blob_id(big), blob_id(PNG + b"2")]))
        body = transport.tree_rows()
        self.assertEqual(sorted(r["path"] for r in body["tree"]), ["assets/big.bin", "assets/new.png"])
        self.assertEqual(body["base_tree"], cand.baseline.tree_sha)
        # Independently reconstructed result equals the frozen identity.
        self.assertEqual(tree_id(transport.trees[cand.frozen.tree_sha]), cand.frozen.tree_sha)
        self.assertEqual(transport.created[0]["tree"], cand.frozen.tree_sha)
        self.assertEqual(len(transport.writes), 4)  # two blobs, one tree, one commit

    def test_added_modified_nested_and_binary_changes(self):
        def edit(rows):
            rows = replace(rows, "src/pkg/f0001.txt", b"changed\n")
            rows = replace(rows, "assets/logo.png", PNG + b"\xff")
            return rows + [SourceFile("src/deep/er/est/new.txt", b"new\n", policy=POLICY)]
        cand = candidate(files(5), edit)
        transport, _ = self.publish(cand)
        self.assertEqual(len(transport.uploaded), 3)
        paths = sorted(r["path"] for r in transport.tree_rows()["tree"])
        self.assertEqual(paths, ["assets/logo.png", "src/deep/er/est/new.txt", "src/pkg/f0001.txt"])
        self.assertEqual(tree_id(transport.trees[cand.frozen.tree_sha]), cand.frozen.tree_sha)

    def test_mode_only_change_reuses_blob_without_upload(self):
        cand = candidate(files(3), lambda rows: replace(rows, "assets/tool.sh", mode=0o100755))
        transport, _ = self.publish(cand)
        self.assertEqual(transport.uploaded, [])
        self.assertEqual(transport.tree_rows()["tree"], [
            {"path": "assets/tool.sh", "mode": "100755", "type": "blob", "sha": blob_id(b"#!/bin/sh\n")}])
        self.assertEqual(tree_id(transport.trees[cand.frozen.tree_sha]), cand.frozen.tree_sha)

    def test_deletion_and_empty_delta_refused_before_any_write(self):
        for edit in (lambda rows: [x for x in rows if x.path != "src/pkg/f0000.txt"], lambda rows: rows):
            cand = candidate(files(3), edit)
            transport = ReconstructingTransport(cand.baseline)
            with self.assertRaises(BoundaryError):
                GitHubClient(make_profile(), transport).create_commit(cand, PARENT, "x", authorize=lambda: None)
            self.assertEqual(transport.writes, [])

    def test_policy_mismatch_refused_before_any_write(self):
        cand = candidate(files(3), one_edit)
        transport = ReconstructingTransport(cand.baseline)
        with self.assertRaises(BoundaryError):
            GitHubClient(make_profile(SourcePolicy()), transport).create_commit(cand, PARENT, "x", authorize=lambda: None)
        self.assertEqual(transport.writes, [])

    def test_wrong_blob_or_tree_response_prevents_commit(self):
        cand = candidate(files(3), one_edit)
        for kw in ({"wrong_blob": True}, {"wrong_tree": True}):
            transport = ReconstructingTransport(cand.baseline, **kw)
            with self.subTest(kw=kw), self.assertRaises(BoundaryError):
                GitHubClient(make_profile(), transport).create_commit(cand, PARENT, "x", authorize=lambda: None)
            self.assertEqual(transport.created, [])

    def test_revoked_authority_prevents_subsequent_writes(self):
        cand = candidate(files(3), one_edit)
        for allowed in range(3):  # blob, tree, commit
            count = []
            def authorize():
                if len(count) >= allowed:
                    raise BoundaryError("revoked")
                count.append(1)
            transport = ReconstructingTransport(cand.baseline)
            with self.subTest(allowed=allowed), self.assertRaises(BoundaryError):
                GitHubClient(make_profile(), transport).create_commit(cand, PARENT, "x", authorize=authorize)
            self.assertEqual(len(transport.writes), allowed)
            self.assertEqual(transport.created, [])

    def test_authorship_is_the_configured_author(self):
        transport, _ = self.publish(candidate(files(3), one_edit))
        self.assertEqual(transport.created[0]["author"], make_profile().author.__dict__)
        self.assertEqual(transport.created[0]["parents"], [PARENT])


class RequestValidationTests(unittest.TestCase):
    def setUp(self):
        self.http = GitHubHTTP(make_profile(SourcePolicy(max_files=4, max_file_bytes=16, max_total_bytes=64)),
                               mock.Mock())
        self.prefix = "/repos/fixture/project"
        self.row = {"path": "src/a", "mode": "100644", "type": "blob", "sha": "b" * 40}

    def tree(self, rows, base="a" * 40, **extra):
        body = {"tree": rows, **extra}
        if base is not None:
            body["base_tree"] = base
        return self.http.prepare("POST", self.prefix + "/git/trees", body)

    def test_valid_incremental_request_is_accepted(self):
        self.tree([self.row])
        self.tree([self.row], base=None)  # full-tree form remains valid
        self.http.token_provider.assert_not_called()

    def test_invalid_requests_are_rejected(self):
        row = self.row
        bad_rows = [
            [], [{**row, "path": "../x"}], [{**row, "path": "src//x"}], [{**row, "path": "/abs"}],
            [{**row, "path": ".git/config"}], [{**row, "path": ""}], [{**row, "path": 5}],
            [row, {**row, "path": "SRC/A"}], [row, dict(row)],
            [{**row, "mode": "120000"}], [{**row, "mode": "040000"}], [{**row, "type": "tree"}],
            [{**row, "type": "commit"}],
            [{**row, "sha": None, "mode": "000000"}], [{**row, "sha": None}], [{**row, "sha": "B" * 40}],
            [{**row, "sha": "b" * 39}], [{"path": "src/a", "mode": "100644", "type": "blob"}],
            [{**row, "extra": 1}],
            [row, {**row, "path": "src/a/b"}],
            [{**row, "path": "src/%d" % i} for i in range(5)],  # exceeds trusted max_files=4
        ]
        for rows in bad_rows:
            with self.subTest(rows=rows), self.assertRaises(BoundaryError):
                self.tree(rows)
        for base in ("a" * 39, "A" * 40, "", None, 7, "a" * 41):
            with self.subTest(base=base), self.assertRaises(BoundaryError):
                self.http.prepare("POST", self.prefix + "/git/trees", {"base_tree": base, "tree": [row]})
        with self.assertRaises(BoundaryError):
            self.tree([row], other=1)
        with self.assertRaises(BoundaryError):
            self.tree("not-a-list")

    def test_secret_path_checks_still_apply(self):
        with self.assertRaises(BoundaryError):
            self.tree([{**self.row, "path": "src/.GIT/x"}])

    def test_blob_bounds_follow_trusted_policy_not_legacy_constant(self):
        def blob(size):
            return {"content": base64.b64encode(b"x" * size).decode(), "encoding": "base64"}
        self.http.prepare("POST", self.prefix + "/git/blobs", blob(16))
        with self.assertRaises(BoundaryError):
            self.http.prepare("POST", self.prefix + "/git/blobs", blob(17))
        wide = GitHubHTTP(make_profile(), mock.Mock())  # 2 MiB policy exceeds legacy 1 MiB
        wide.prepare("POST", self.prefix + "/git/blobs", blob(1536 * 1024))
        with self.assertRaises(BoundaryError):
            wide.prepare("POST", self.prefix + "/git/blobs", blob(2 * 1024 * 1024 + 1))
        legacy = GitHubHTTP(make_profile(SourcePolicy()), mock.Mock())
        with self.assertRaises(BoundaryError):
            legacy.prepare("POST", self.prefix + "/git/blobs", blob(1024 * 1024 + 1))

    def test_policy_file_count_exceeds_legacy_limit(self):
        rows = [{**self.row, "path": "src/f%d" % i} for i in range(1500)]
        body = {"base_tree": "a" * 40, "tree": rows}
        GitHubHTTP(make_profile(), mock.Mock()).prepare("POST", self.prefix + "/git/trees", body)
        with self.assertRaises(BoundaryError):
            GitHubHTTP(make_profile(SourcePolicy()), mock.Mock()).prepare("POST", self.prefix + "/git/trees", body)

    def test_directory_bounds_apply_to_requested_paths(self):
        row = self.row

        def http(**bounds):
            return GitHubHTTP(make_profile(SourcePolicy(max_files=4, max_file_bytes=16, max_total_bytes=64, **bounds)),
                              mock.Mock())
        body = {"base_tree": "a" * 40, "tree": [row, {**row, "path": "src/b"}]}
        url = self.prefix + "/git/trees"
        http(max_directories=2, max_directory_entries=2).prepare("POST", url, body)
        with self.assertRaises(BoundaryError):  # root plus src exceeds one directory
            http(max_directories=1, max_directory_entries=2).prepare("POST", url, body)
        with self.assertRaises(BoundaryError):  # src holds two entries
            http(max_directories=2, max_directory_entries=1).prepare("POST", url, body)

    def test_tree_ceiling_follows_policy_beyond_legacy_2mib(self):
        policy = SourcePolicy(max_files=20000, max_total_bytes=64 << 20, max_directory_entries=20000)
        deep = "src/" + "/".join(["d" * 60] * 3) + "/"
        rows = [{**self.row, "path": deep + "f%05d" % i} for i in range(20000)]
        body = {"base_tree": "a" * 40, "tree": rows}
        self.assertGreater(len(json.dumps(body)), 2 * 1024 * 1024)
        GitHubHTTP(make_profile(policy), mock.Mock()).prepare("POST", self.prefix + "/git/trees", body)
        small = SourcePolicy(max_files=4, max_file_bytes=16, max_total_bytes=64)
        with self.assertRaises(BoundaryError):
            GitHubHTTP(make_profile(small), mock.Mock()).prepare("POST", self.prefix + "/git/trees", body)

    def test_tree_ceiling_accounts_for_json_escaping_of_supported_paths(self):
        policy = SourcePolicy(max_files=10000, max_total_bytes=64 << 20, max_directory_entries=10000)
        http = GitHubHTTP(make_profile(policy), mock.Mock())
        url = self.prefix + "/git/trees"
        for stem in ('"' * 220, "é" * 115):  # 2x and 3x ASCII-JSON expansion, both within 240 bytes
            rows = [{**self.row, "path": "src/%s%05d" % (stem, i)} for i in range(10000)]
            body = {"base_tree": "a" * 40, "tree": rows}
            self.assertGreater(len(json.dumps(body, separators=(",", ":"))), 4 * 1024 * 1024 + 1024)
            http.prepare("POST", url, body)


if __name__ == "__main__":
    unittest.main()
