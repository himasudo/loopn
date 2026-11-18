"""The GitHub client repeats reads that fail in transit and never repeats a write."""
import http.client
import io
import json
import random
import tempfile
import unittest
import urllib.error
from pathlib import Path

from loopn.fakegithub import FAULTS, FakeGitHub, flaky
from loopn.github import GitHub, GitHubError
from support import git, make_remote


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


class Faults(unittest.TestCase):
    """The fake can fail a request as a struggling GitHub does, with or without the request having taken effect,
    and the real client reports each of them as what it is."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="loopn-faults-")
        self.addCleanup(temp.cleanup)
        remote = make_remote(temp.name)
        git(temp.name, "--git-dir", str(remote), "update-ref", "refs/heads/work", "refs/heads/main")
        self.fake = FakeGitHub(remote)
        self.addCleanup(self.fake.close)
        self.github = GitHub(self.fake.url, retry_delay=0)

    def fail(self, *kinds):
        """The next requests fail in these ways, one each; after that none does."""
        queue = list(kinds)
        self.fake.faults = lambda method, path: queue.pop(0) if queue else None

    def create(self):
        return self.github.create_pr("acme/calc", base="main", branch="work", title="t", body="b")

    def test_a_write_that_failed_before_it_took_effect_changed_nothing(self):
        for kind, status in (("502 before", 502), ("drop before", "network")):
            with self.subTest(kind=kind):
                self.fail(kind)
                with self.assertRaises(GitHubError) as caught:
                    self.create()
                self.assertEqual(caught.exception.status, status)
                self.assertEqual((self.fake.pulls, self.fake.created()), ({}, 0))   # not a request that was served
                self.assertEqual(self.fake.faulted[-1][::2], ("POST", kind))
        self.assertEqual(self.create()["number"], 1)                 # and the same call works when GitHub recovers
        self.assertEqual(self.fake.created(), 1)

    def test_a_write_that_failed_after_it_took_effect_is_found_by_asking(self):
        for kind, status in (("502 after", 502), ("drop after", "network")):
            with self.subTest(kind=kind):
                self.setUp()
                self.fail(kind)
                with self.assertRaises(GitHubError) as caught:
                    self.create()
                self.assertEqual(caught.exception.status, status)
                self.assertEqual((len(self.fake.pulls), self.fake.created()), (1, 1))
                self.assertEqual(self.github.find_pr("acme/calc", "work")["number"], 1)
                with self.assertRaises(GitHubError) as again:         # sending it again would make a second one
                    self.create()
                self.assertEqual(again.exception.status, 422)

    def test_a_merge_and_a_close_whose_answer_was_lost_took_effect_once(self):
        self.create()
        self.fail("drop after")
        with self.assertRaises(GitHubError) as caught:
            self.github.merge_pr("acme/calc", 1, sha=self.fake.pulls[1]["head_sha"], method="merge")
        self.assertEqual(caught.exception.status, "network")
        self.assertEqual((self.fake.merges, self.github.get_pr("acme/calc", 1)["merged"]), (1, True))
        self.fail("502 before")
        with self.assertRaises(GitHubError):
            self.github.close_pr("acme/calc", 1)
        self.assertEqual(self.fake.pulls[1]["state"], "closed")        # a merged pull request stays merged
        self.assertTrue(self.fake.pulls[1]["merged"])

    def test_a_read_is_repeated_through_a_fault_of_either_kind(self):
        for kind in FAULTS:
            with self.subTest(kind=kind):
                self.fail(kind)
                before = len(self.fake.requests)
                self.assertEqual(self.github.repository("acme/calc")["default_branch"], "main")
                served = len(self.fake.requests) - before
                self.assertEqual(served, 2 if kind.endswith("after") else 1)    # an "after" fault was served, then sent again
                self.assertEqual(self.fake.faulted[-1][::2], ("GET", kind))

    def test_flaky_draws_the_ways_and_the_rates_it_is_given(self):
        always = flaky(random.Random(1), writes=1.0, reads=0.0)
        self.assertEqual({always("POST", "/x") for _ in range(100)}, set(FAULTS))
        self.assertEqual({always("GET", "/x") for _ in range(100)}, {None})
        never = flaky(random.Random(1), writes=0.0, reads=1.0)
        self.assertEqual({never("PUT", "/x") for _ in range(100)}, {None})
        self.assertEqual({faults for faults in (never("GET", "/x") for _ in range(100))}, set(FAULTS))
        first = [flaky(random.Random(7))("PATCH", "/x") for _ in range(50)]
        again = [flaky(random.Random(7))("PATCH", "/x") for _ in range(50)]
        self.assertEqual(first, again)                              # the same seed fails the same requests
        rng = random.Random(3)
        mine = flaky(rng, writes=0.3, reads=0.05)
        rate = sum(mine("POST", "/x") is not None for _ in range(4000)) / 4000
        self.assertTrue(0.25 < rate < 0.35, rate)


if __name__ == "__main__":
    unittest.main()
