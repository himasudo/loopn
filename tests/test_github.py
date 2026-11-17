"""The GitHub client repeats reads that fail in transit and never repeats a write."""
import http.client
import io
import json
import unittest
import urllib.error

from loopn.github import GitHub, GitHubError


class Response:
    def __init__(self, value):
        self.body = json.dumps(value).encode()

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Opener:
    """Answers each call with the next item: an exception is raised, anything else is returned as JSON."""
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), 0

    def open(self, request, timeout=None):
        self.calls += 1
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return Response(answer)


def http_error(code):
    return urllib.error.HTTPError("http://x", code, "err", {}, io.BytesIO(b"{}"))


class Retries(unittest.TestCase):
    def client(self, *answers):
        github = GitHub("http://127.0.0.1:1", retry_delay=0)
        github.opener = Opener(*answers)
        return github

    def test_a_read_survives_a_reset_connection(self):
        github = self.client(ConnectionResetError(), ConnectionResetError(), {"number": 3, "ok": True})
        self.assertEqual(github._request("GET", "/x"), {"number": 3, "ok": True})
        self.assertEqual(github.opener.calls, 3)

    def test_a_read_gives_up_after_three_tries(self):
        github = self.client(*[ConnectionResetError()] * 3)
        with self.assertRaises(GitHubError) as caught:
            github._request("GET", "/x")
        self.assertEqual(caught.exception.status, "network")
        self.assertEqual(github.opener.calls, 3)

    def test_a_read_survives_a_gateway_error_but_not_a_missing_resource(self):
        github = self.client(http_error(503), {"ok": 1})
        self.assertEqual(github._request("GET", "/x"), {"ok": 1})
        github = self.client(http_error(404), {"ok": 1})
        with self.assertRaises(GitHubError) as caught:
            github._request("GET", "/x")
        self.assertEqual((caught.exception.status, github.opener.calls), (404, 1))

    def test_a_write_is_never_repeated(self):
        for method in ("POST", "PUT", "PATCH"):
            with self.subTest(method=method):
                github = self.client(ConnectionResetError(), {"ok": 1})
                with self.assertRaises(GitHubError):
                    github._request(method, "/x", {"a": 1})
                self.assertEqual(github.opener.calls, 1)

    def test_a_read_survives_a_response_cut_short(self):
        github = self.client(http.client.IncompleteRead(b"[{", 40), http.client.BadStatusLine(""), {"ok": 1})
        self.assertEqual(github._request("GET", "/x"), {"ok": 1})
        self.assertEqual(github.opener.calls, 3)

    def test_a_write_cut_short_is_a_network_error_and_is_not_repeated(self):
        for error in (http.client.IncompleteRead(b"", 40), http.client.BadStatusLine("")):
            with self.subTest(error=type(error).__name__):
                github = self.client(error, {"ok": 1})
                with self.assertRaises(GitHubError) as caught:
                    github._request("PUT", "/x", {"a": 1})
                self.assertEqual((caught.exception.status, github.opener.calls), ("network", 1))

    def test_an_error_whose_body_cannot_be_read_still_carries_its_status(self):
        class Broken:
            def read(self, *args):
                raise http.client.IncompleteRead(b"", 5)

            def close(self):
                pass

        for code, answers in ((422, 1), (503, 3)):
            with self.subTest(code=code):
                github = self.client(*[urllib.error.HTTPError("http://x", code, "err", {}, Broken())] * answers)
                with self.assertRaises(GitHubError) as caught:
                    github._request("GET", "/x")
                self.assertEqual((caught.exception.status, github.opener.calls), (code, answers))


class Address(unittest.TestCase):
    """The token goes in the Authorization header, so it only goes over https, or to this machine."""

    def test_https_and_this_machine_are_accepted(self):
        for url in ("https://api.github.com", "https://ghe.example.com/api/v3/", "http://127.0.0.1:8080",
                    "http://127.0.0.2", "http://localhost:1", "http://[::1]:9"):
            with self.subTest(url=url):
                GitHub(url)

    def test_anything_else_is_refused_without_repeating_what_was_written(self):
        for url in ("http://api.github.com", "http://ghe.example.com/api/v3", "http://127.0.0.1.example.com",
                    "http://localhost.example.com", "ftp://ghe.example.com", "api.github.com", "https:///v3", ""):
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    GitHub(url)
        with self.assertRaises(ValueError) as caught:
            GitHub("http://owner:hunter2@ghe.example.com")
        self.assertNotIn("hunter2", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
