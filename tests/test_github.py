"""The GitHub client repeats reads that fail in transit and never repeats a write. A rate limit is told apart from
the other refusals and carries the time to wait."""
import http.client
import io
import json
import random
import tempfile
import unittest
import urllib.error
from pathlib import Path

from loopn import ci
from loopn.fakegithub import FAULTS, FakeGitHub, flaky
from loopn.github import RATE_LIMIT_CAP, RATE_LIMIT_WAIT, GitHub, GitHubError, RateLimited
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


def http_error(code, headers=None, body=b"{}"):
    return urllib.error.HTTPError("http://x", code, "err", headers or {}, io.BytesIO(body))


def said(message):
    return json.dumps({"message": message}).encode()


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


class RateLimits(unittest.TestCase):
    """GitHub refuses a request for its rate limit with a 429, or with a 403 that is also what a token without
    permission gets. The refusal had no effect, and the time to wait is minutes: the client says so and leaves
    the waiting to its caller, for a read and a write alike."""

    NOW = 1_000_000.0

    def setUp(self):
        self.now = self.NOW

    def refused(self, code, headers=None, body=b"{}", method="GET"):
        github = GitHub("http://127.0.0.1:1", retry_delay=0, clock=lambda: self.now)
        github.opener = Opener(http_error(code, headers, body), {"ok": 1})
        with self.assertRaises(GitHubError) as caught:
            github._request(method, "/x", None if method == "GET" else {"a": 1})
        self.assertEqual(github.opener.calls, 1)              # not sent again, however it is sent
        return caught.exception

    def wait_for(self, code, headers=None, body=b"{}"):
        error = self.refused(code, headers, body)
        self.assertIsInstance(error, RateLimited)
        self.assertEqual(error.status, code)
        return error.wait

    def test_a_429_is_a_rate_limit_with_the_wait_GitHub_gives(self):
        error = self.refused(429, {"Retry-After": "42"})
        self.assertIsInstance(error, RateLimited)
        self.assertEqual((error.status, error.wait), (429, 42))

    def test_with_no_time_given_the_wait_is_the_minute_GitHub_advises(self):
        self.assertEqual(RATE_LIMIT_WAIT, 60)
        self.assertEqual(self.wait_for(429), 60)
        self.assertEqual(self.wait_for(403, {"Retry-After": "soon"}), 60)

    def test_a_403_is_a_rate_limit_when_it_comes_with_retry_after(self):
        self.assertEqual(self.wait_for(403, {"Retry-After": "7"}, said("Forbidden")), 7)

    def test_a_403_is_a_rate_limit_when_no_requests_are_left(self):
        self.assertEqual(self.wait_for(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(int(self.NOW) + 100)},
                                       said("Forbidden")), 101)

    def test_a_403_is_a_rate_limit_when_its_message_names_one(self):
        for message in ("You have exceeded a secondary rate limit. Please wait a few minutes before you try again.",
                        "API rate limit exceeded for user ID 1234.", "API Rate Limit Exceeded",
                        "You have triggered an abuse detection mechanism and have been temporarily blocked."):
            with self.subTest(message=message):
                self.assertEqual(self.wait_for(403, {}, said(message)), 60)

    def test_a_403_that_is_a_refusal_of_permission_is_not_a_rate_limit(self):
        quiet = {"X-RateLimit-Remaining": "4999", "X-RateLimit-Reset": str(int(self.NOW) + 100)}
        for message, headers in (("Resource not accessible by personal access token", quiet),
                                 ("Must have admin rights to Repository.", {}), ("", {}), ("Forbidden", quiet)):
            with self.subTest(message=message):
                error = self.refused(403, headers, said(message))
                self.assertNotIsInstance(error, RateLimited)
                self.assertEqual(error.status, 403)

    def test_only_a_403_or_a_429_can_be_one(self):
        hint = {"Retry-After": "5", "X-RateLimit-Remaining": "0"}
        for code in (400, 401, 404, 405, 409, 422):
            with self.subTest(code=code):
                error = self.refused(code, hint, said("API rate limit exceeded"))
                self.assertNotIsInstance(error, RateLimited)
                self.assertEqual(error.status, code)

    def test_no_requests_left_waits_until_the_reset_and_a_second_more(self):
        out = {"X-RateLimit-Remaining": "0"}
        self.assertEqual(self.wait_for(429, {**out, "X-RateLimit-Reset": str(int(self.NOW) + 100)}), 101)
        self.assertEqual(self.wait_for(403, {**out, "X-RateLimit-Reset": str(int(self.NOW) + 100)}), 101)
        self.now = self.NOW + 0.4                              # a part of a second counts as a whole one
        self.assertEqual(self.wait_for(429, {**out, "X-RateLimit-Reset": str(int(self.NOW) + 100)}), 101)

    def test_with_requests_left_the_reset_is_not_what_is_waited_for(self):
        self.assertEqual(self.wait_for(429, {"X-RateLimit-Remaining": "10",
                                             "X-RateLimit-Reset": str(int(self.NOW) + 500)}), 60)
        self.assertEqual(self.wait_for(429, {"X-RateLimit-Reset": str(int(self.NOW) + 500)}), 60)
        self.assertEqual(self.wait_for(429, {"X-RateLimit-Remaining": "0"}), 60)          # no reset time given

    def test_retry_after_is_preferred_to_the_reset(self):
        self.assertEqual(self.wait_for(429, {"Retry-After": "5", "X-RateLimit-Remaining": "0",
                                             "X-RateLimit-Reset": str(int(self.NOW) + 500)}), 5)

    def test_the_wait_is_never_less_than_a_second_nor_more_than_an_hour(self):
        self.assertEqual(RATE_LIMIT_CAP, 3600)
        out = {"X-RateLimit-Remaining": "0"}
        for headers, wait in (({"Retry-After": "0"}, 1), ({"Retry-After": "-7"}, 1), ({"Retry-After": "1"}, 1),
                              ({"Retry-After": "2"}, 2), ({"Retry-After": "3600"}, 3600),
                              ({"Retry-After": "3601"}, 3600), ({"Retry-After": "99999999999999999999"}, 3600),
                              ({**out, "X-RateLimit-Reset": str(int(self.NOW) - 50)}, 1),
                              ({**out, "X-RateLimit-Reset": str(int(self.NOW) + 3599)}, 3600),
                              ({**out, "X-RateLimit-Reset": str(int(self.NOW) + 3598)}, 3599),
                              ({**out, "X-RateLimit-Reset": str(int(self.NOW) + 10 ** 6)}, 3600)):
            with self.subTest(headers=headers):
                self.assertEqual(self.wait_for(429, headers), wait)

    def test_a_header_that_is_not_a_whole_number_is_ignored(self):
        for value in ("soon", "nan", "inf", "-inf", "1.5", "", " "):
            with self.subTest(value=value):
                self.assertEqual(self.wait_for(429, {"Retry-After": value}), 60)
                self.assertEqual(self.wait_for(429, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": value}), 60)
        self.assertEqual(self.wait_for(403, {"X-RateLimit-Remaining": "none"}, said("rate limit")), 60)
        error = self.refused(403, {"X-RateLimit-Remaining": "none"}, said("Forbidden"))
        self.assertNotIsInstance(error, RateLimited)

    def test_header_names_are_read_whatever_their_case(self):
        for name in ("retry-after", "RETRY-AFTER", "Retry-after"):
            with self.subTest(name=name):
                self.assertEqual(self.wait_for(429, {name: "7"}), 7)
        self.assertEqual(self.wait_for(403, {"x-ratelimit-remaining": "0",
                                             "X-RATELIMIT-RESET": str(int(self.NOW) + 20)}, said("Forbidden")), 21)

    def test_a_read_and_a_write_are_alike(self):
        for method in ("GET", "POST", "PUT", "PATCH"):
            with self.subTest(method=method):
                error = self.refused(429, {"Retry-After": "9"}, method=method)
                self.assertEqual((type(error), error.wait), (RateLimited, 9))

    def test_it_is_a_GitHub_error_that_says_what_GitHub_said_and_when_to_try_again(self):
        error = self.refused(429, {"Retry-After": "42"}, said("slow down"))
        self.assertIsInstance(error, GitHubError)
        self.assertIn("(429)", str(error))
        self.assertIn("42 s", str(error))
        self.assertIn("slow down", str(error))

    def test_a_gateway_error_is_still_repeated_and_never_taken_for_a_rate_limit(self):
        github = GitHub("http://127.0.0.1:1", retry_delay=0)
        github.opener = Opener(http_error(503, {"Retry-After": "30"}), {"ok": 1})
        self.assertEqual(github._request("GET", "/x"), {"ok": 1})
        github.opener = Opener(*[http_error(503, {"Retry-After": "30"})] * 3)
        with self.assertRaises(GitHubError) as caught:
            github._request("GET", "/x")
        self.assertNotIsInstance(caught.exception, RateLimited)
        self.assertEqual((caught.exception.status, github.opener.calls), (503, 3))


class RateLimitsOverHttp(unittest.TestCase):
    """The same, as a server sends it: the fake refuses requests at the door, with no effect."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="loopn-limits-")
        self.addCleanup(temp.cleanup)
        remote = make_remote(temp.name)
        git(temp.name, "--git-dir", str(remote), "update-ref", "refs/heads/work", "refs/heads/main")
        self.fake = FakeGitHub(remote)
        self.addCleanup(self.fake.close)
        self.now = 5000.0
        self.github = GitHub(self.fake.url, retry_delay=0, clock=lambda: self.now)

    def create(self):
        return self.github.create_pr("acme/calc", base="main", branch="work", title="t", body="b")

    def test_a_write_that_was_refused_had_no_effect_and_the_same_call_works_later(self):
        self.fake.limits = lambda method, path: (403, {"Retry-After": "30"}, "You have exceeded a secondary rate limit.")
        with self.assertRaises(RateLimited) as caught:
            self.create()
        self.assertEqual((caught.exception.status, caught.exception.wait), (403, 30))
        self.assertEqual((self.fake.pulls, self.fake.created(), self.fake.requests), ({}, 0, []))
        self.assertEqual(self.fake.limited, [("POST", "/repos/acme/calc/pulls")])
        self.fake.limits = None
        self.assertEqual(self.create()["number"], 1)
        self.assertEqual(self.fake.created(), 1)

    def test_a_read_is_refused_once_and_not_sent_again(self):
        self.fake.limits = lambda method, path: (429, {"Retry-After": "11"}, "Too Many Requests")
        with self.assertRaises(RateLimited) as caught:
            self.github.repository("acme/calc")
        self.assertEqual((caught.exception.status, caught.exception.wait), (429, 11))
        self.assertEqual(self.fake.limited, [("GET", "/repos/acme/calc")])

    def test_the_reset_time_is_counted_from_the_clock_of_the_client(self):
        self.fake.limits = lambda method, path: (403, {"X-RateLimit-Limit": "5000", "X-RateLimit-Remaining": "0",
                                                       "X-RateLimit-Reset": "5090"}, "API rate limit exceeded")
        with self.assertRaises(RateLimited) as caught:
            self.github.repository("acme/calc")
        self.assertEqual(caught.exception.wait, 91)
        self.now = 5080.0
        with self.assertRaises(RateLimited) as caught:
            self.github.repository("acme/calc")
        self.assertEqual(caught.exception.wait, 11)

    def test_a_403_for_permission_comes_through_as_the_refusal_it_is(self):
        self.fake.limits = lambda method, path: (403, {"X-RateLimit-Remaining": "4990"}, "Resource not accessible")
        with self.assertRaises(GitHubError) as caught:
            self.github.repository("acme/calc")
        self.assertNotIsInstance(caught.exception, RateLimited)
        self.assertEqual(caught.exception.status, 403)


class WhatGitHubSaid(unittest.TestCase):
    """The reason GitHub gives for a refusal, read from the text kept of its answer."""

    def said(self, text, status=405):
        return GitHubError(status, text).said()

    def test_the_message_of_a_json_answer(self):
        body = json.dumps({"message": "Pull Request is not mergeable", "documentation_url": "https://docs.github.com/rest",
                           "status": "405"})
        self.assertEqual(self.said(body), "Pull Request is not mergeable")

    def test_quotes_and_line_breaks_are_read_as_json_reads_them(self):
        body = json.dumps({"message": 'Required status check "tests (3.11)" is expected.\nSee   the rules.'})
        self.assertEqual(self.said(body), 'Required status check "tests (3.11)" is expected. See the rules.')

    def test_an_answer_cut_short_after_the_message_still_gives_it(self):
        body = json.dumps({"message": "At least 1 approving review is required.",
                           "documentation_url": "https://docs.github.com/articles/about-protected-branches"})
        self.assertEqual(self.said(body[:body.index("documentation_url") + 6]), "At least 1 approving review is required.")

    def test_an_answer_cut_inside_the_message_gives_what_there_is(self):
        text = '{"message": "At least 1 appro'
        self.assertEqual(self.said(text), text)

    def test_the_first_message_is_the_one_that_counts(self):
        body = json.dumps({"message": "Validation Failed", "errors": [{"message": "No commits between main and work"}]})
        self.assertEqual(self.said(body), "Validation Failed")

    def test_an_escape_json_does_not_know_is_shown_as_sent_and_not_lost(self):
        text = '{"message": "bad \\q escape"}'
        self.assertEqual(self.said(text), text)

    def test_text_that_is_not_json_is_given_as_it_came_on_one_line(self):
        self.assertEqual(self.said("Not  Found\n"), "Not Found")

    def test_nothing_is_said_when_nothing_was_kept(self):
        self.assertEqual(GitHubError(405).said(), "")
        self.assertEqual(GitHubError(405, None).said(), "")
        self.assertEqual(self.said("   "), "")

    def test_the_text_of_the_error_is_unchanged(self):
        self.assertEqual(str(GitHubError(405, "why")), "GitHub request failed (405) why")


class ARefusedMerge(unittest.TestCase):
    """What the client keeps of a refused merge, from a server and from a 200 that says nothing was merged."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="loopn-merge-")
        self.addCleanup(temp.cleanup)
        remote = make_remote(temp.name)
        git(temp.name, "--git-dir", str(remote), "update-ref", "refs/heads/work", "refs/heads/main")
        self.fake = FakeGitHub(remote)
        self.addCleanup(self.fake.close)
        self.github = GitHub(self.fake.url, retry_delay=0)

    def merge(self):
        pull = self.github.create_pr("acme/calc", base="main", branch="work", title="t", body="b")
        return self.github.merge_pr("acme/calc", pull["number"], sha=pull["head_sha"], method="squash")

    def test_the_reason_the_server_gave_is_what_the_error_says(self):
        self.fake.refuse_merge = 'Required status check "tests (3.11)" is expected.'
        with self.assertRaises(GitHubError) as caught:
            self.merge()
        self.assertEqual(caught.exception.status, 405)
        self.assertEqual(caught.exception.said(), 'Required status check "tests (3.11)" is expected.')

    def test_a_refusal_with_no_reason_of_its_own_still_says_why_in_the_fakes_words(self):
        self.fake.refuse_merge = True
        with self.assertRaises(GitHubError) as caught:
            self.merge()
        self.assertEqual(caught.exception.said(), "Pull Request is not mergeable")

    def test_a_merge_answered_with_merged_false_gives_the_message_that_came_with_it(self):
        for answer, expected in (({"merged": False, "message": "Pull Request is not mergeable"}, "Pull Request is not mergeable"),
                                 ({"merged": False}, "not merged")):
            with self.subTest(answer=answer):
                github = GitHub("http://127.0.0.1:1", retry_delay=0)
                github.opener = Opener(answer)
                with self.assertRaises(GitHubError) as caught:
                    github.merge_pr("acme/calc", 1, sha="a" * 40, method="squash")
                self.assertEqual((caught.exception.status, caught.exception.said()), (405, expected))


class CheckRunsInPages(unittest.TestCase):
    """GitHub sends at most 100 check runs at a time. A required check on a page that was not read would look
    like one that never came."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="loopn-checks-")
        self.addCleanup(temp.cleanup)
        self.fake = FakeGitHub(make_remote(temp.name))
        self.addCleanup(self.fake.close)
        self.github = GitHub(self.fake.url, retry_delay=0)
        self.sha = "a" * 40

    def checks(self, count, **kwargs):
        for number in range(count):
            self.fake.set_check(self.sha, "job-%03d" % number, "success", **kwargs)

    def paths(self):
        return [path for method, path in self.fake.requests if "/check-runs" in path]

    def test_a_commit_with_few_runs_costs_one_request(self):
        self.checks(7)
        runs = self.github.check_runs("acme/calc", self.sha)
        self.assertEqual([run["name"] for run in runs], ["job-%03d" % n for n in range(7)])
        self.assertEqual(self.paths(), ["/repos/acme/calc/commits/%s/check-runs?per_page=100&page=1" % self.sha])

    def test_exactly_a_hundred_runs_cost_one_request(self):
        self.checks(100)
        self.assertEqual(len(self.github.check_runs("acme/calc", self.sha)), 100)
        self.assertEqual(len(self.paths()), 1)

    def test_a_commit_with_more_than_a_hundred_runs_is_read_in_pages(self):
        self.checks(250)
        runs = self.github.check_runs("acme/calc", self.sha)
        self.assertEqual([run["name"] for run in runs], ["job-%03d" % n for n in range(250)])
        self.assertEqual([path.rsplit("page=", 1)[1] for path in self.paths()], ["1", "2", "3"])

    def test_the_required_check_on_a_later_page_is_found(self):
        self.checks(130)
        self.fake.set_check(self.sha, "tests (3.11)", "success")
        state, detail = ci.evaluate(self.github.check_runs("acme/calc", self.sha), ["tests (3.11)"])
        self.assertEqual((state, detail), (ci.SUCCESS, ""))

    def test_a_failed_check_on_a_later_page_is_found_too(self):
        self.checks(130)
        self.fake.set_check(self.sha, "tests (3.11)", "failure")
        state, detail = ci.evaluate(self.github.check_runs("acme/calc", self.sha), ["tests (3.11)"])
        self.assertEqual(state, ci.FAILURE)

    def test_the_pages_are_limited(self):
        self.checks(450)
        runs = self.github.check_runs("acme/calc", self.sha, pages=2)
        self.assertEqual(len(runs), 200)
        self.assertEqual(len(self.paths()), 2)

    def test_an_answer_that_does_not_say_how_many_there_are_is_one_page(self):
        for answer in ({"check_runs": [{"name": "a", "status": "completed", "conclusion": "success"}]},
                       {"total_count": None, "check_runs": [{"name": "a", "status": "completed", "conclusion": "success"}]},
                       {"total_count": "9", "check_runs": [{"name": "a", "status": "completed", "conclusion": "success"}]}):
            with self.subTest(answer=answer):
                github = GitHub("http://127.0.0.1:1", retry_delay=0)
                github.opener = Opener(answer, answer)
                self.assertEqual([run["name"] for run in github.check_runs("acme/calc", self.sha)], ["a"])
                self.assertEqual(github.opener.calls, 1)

    def test_an_empty_page_ends_the_reading_even_if_the_count_is_larger(self):
        github = GitHub("http://127.0.0.1:1", retry_delay=0)
        github.opener = Opener({"total_count": 500, "check_runs": []}, {"total_count": 500, "check_runs": []})
        self.assertEqual(github.check_runs("acme/calc", self.sha), [])
        self.assertEqual(github.opener.calls, 1)

    def test_a_failure_on_a_later_page_is_not_hidden(self):
        self.checks(150)
        self.fake.limits = lambda method, path: (429, {"Retry-After": "7"}, "slow down") if "page=2" in path else None
        with self.assertRaises(RateLimited) as caught:
            self.github.check_runs("acme/calc", self.sha)
        self.assertEqual(caught.exception.wait, 7)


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
