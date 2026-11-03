"""Offline checks for the GitHub transport/client extraction into loopn.publish.github."""
import io
import itertools
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
NAMES = ("Response", "RemoteError", "GitHubHTTP", "GitHubClient", "_NoRedirect")
MODULES = ["loopn", "loopn.publish.github", "loopn.engineering.github", "loopn.publish.collector",
           "loopn.engineering.collector"]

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
import loopn.publish.github as P, loopn.engineering.github as L
for n in %r:
    assert getattr(P, n) is getattr(L, n), n
    assert getattr(P, n).__module__ == "loopn.publish.github", n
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
        src = (ROOT / "loopn" / "engineering" / "github.py").read_text()
        self.assertNotIn("\nclass ", src)
        self.assertNotIn("\ndef ", src)
        new = (ROOT / "loopn" / "publish" / "github.py").read_text()
        for name in ("Response", "RemoteError", "_NoRedirect", "GitHubHTTP", "GitHubClient"):
            self.assertIn("\nclass " + name, new)

    def test_identity_in_process(self):
        import loopn.engineering.github as L
        import loopn.publish.github as P
        for n in NAMES:
            self.assertIs(getattr(L, n), getattr(P, n))


class FakeResponse:
    status = 200

    def __init__(self, raw=b"{}"):
        self.buf = io.BytesIO(raw)

    def read(self, n):
        return self.buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class TransportTests(unittest.TestCase):
    def setUp(self):
        import test_incremental_publication as I
        from loopn.publish.github import GitHubHTTP
        self.calls = []
        self.http = GitHubHTTP(I.make_profile(), self.token)
        self.prefix = self.http.prefix

    def token(self):
        self.calls.append("token")
        return "tok-secret-123"

    def test_construction_and_prepare_do_not_read_credentials(self):
        self.http.prepare("GET", self.prefix)
        self.http.prepare("POST", self.prefix + "/git/blobs", {"content": "", "encoding": "base64"})
        self.assertEqual(self.calls, [])

    def test_repository_scoping(self):
        from loopn.engineering.contracts import BoundaryError
        for path in ("/repos/other/repo", self.prefix + "x", self.prefix + "/../x", "https://evil.example" + self.prefix,
                     self.prefix + "//git", self.prefix + "/a%2fb", self.prefix + "#f", "/user", self.prefix + "/git/refs"):
            with self.subTest(path=path), self.assertRaises(BoundaryError):
                self.http.prepare("GET", path)
        req = self.http.prepare("GET", self.prefix + "/pulls/3")
        self.assertEqual(req.full_url, "https://api.github.com" + self.prefix + "/pulls/3")
        self.assertFalse(req.has_header("Authorization"))
        self.assertEqual(self.calls, [])

    def test_redirects_refused(self):
        from loopn.publish.github import RemoteError, _NoRedirect
        with self.assertRaises(RemoteError):
            _NoRedirect().redirect_request(None, None, 302, "Found", {}, "https://evil.example")
        handlers = [type(h) for h in self.http.opener.handlers]
        self.assertIn(_NoRedirect, handlers)
        self.assertNotIn(urllib.request.HTTPRedirectHandler, handlers)

    def test_transport_failures_are_sanitized(self):
        from loopn.publish.github import RemoteError
        failures = [OSError("leak tok-secret-123"), ValueError("leak tok-secret-123"),
                    urllib.error.HTTPError("https://x", 502, "leak tok-secret-123", {}, io.BytesIO(b"leak"))]
        for exc in failures:
            with self.subTest(exc=type(exc).__name__), mock.patch.object(self.http.opener, "open", side_effect=exc):
                with self.assertRaises(RemoteError) as ctx:
                    self.http.request("GET", self.prefix)
                self.assertNotIn("tok-secret", str(ctx.exception))
                self.assertNotIn("leak", repr(ctx.exception.args))
                self.assertIsNone(ctx.exception.__cause__)
                self.assertEqual(ctx.exception.status, 502 if isinstance(exc, urllib.error.HTTPError) else None)

    def test_get_reads_credential_only_at_request_and_sends_bearer(self):
        seen = []

        def opener(request, timeout):
            seen.append(request)
            return FakeResponse(b'{"a": 1}')
        with mock.patch.object(self.http.opener, "open", side_effect=opener):
            self.assertEqual(self.calls, [])
            response = self.http.request("GET", self.prefix)
        self.assertEqual((response.status, response.data), (200, {"a": 1}))
        self.assertEqual(self.calls, ["token"])
        self.assertEqual(seen[0].get_header("Authorization"), "Bearer tok-secret-123")

    def test_bad_credentials_refused_without_dispatch(self):
        from loopn.engineering.contracts import BoundaryError
        for bad in (None, "", "has space", "x" * 10001, 5):
            http = type(self.http)(self.http.profile, lambda bad=bad: bad)
            with self.subTest(bad=bad), mock.patch.object(http.opener, "open") as op:
                with self.assertRaises(BoundaryError):
                    http.request("GET", self.prefix)
                op.assert_not_called()

    def test_native_writes_refused_before_credential_or_dispatch(self):
        from loopn.engineering.contracts import BoundaryError
        from loopn.publish.github import GitHubClient
        body = {"content": "", "encoding": "base64"}
        with mock.patch.object(self.http.opener, "open") as op, mock.patch.object(self.http, "prepare") as prep:
            with self.assertRaises(BoundaryError):
                self.http.request("POST", self.prefix + "/git/blobs", body)
            with self.assertRaises(BoundaryError):
                GitHubClient(self.http.profile, self.http).write("POST", "/git/blobs", body)
            op.assert_not_called()
            prep.assert_not_called()
        self.assertEqual(self.calls, [])

    def test_client_requires_explicit_transport_provenance(self):
        from loopn.engineering.contracts import BoundaryError
        from loopn.publish.github import GitHubClient
        with self.assertRaises(BoundaryError):
            GitHubClient(self.http.profile, object())


if __name__ == "__main__":
    unittest.main()
