"""GitHub answers 401: the token has expired, was revoked, or was never set. The same token is refused every time, so
the run does not retry: it stops at once, says which token and what GitHub said, and keeps the work in progress."""
import argparse
import contextlib
import http.server
import io
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from loopn import Store, doctor
from loopn.cli import _run, build_pipeline, load_config
from loopn.fakegithub import FakeGitHub
from loopn.github import GitHub, GitHubError, RateLimited, TokenRefused
from loopn.gitio import GitError, Repo
from support import MUL, CliCase, PipelineCase, git, make_remote

SAID = "GitHub refused $GITHUB_TOKEN (401: Bad credentials): it has expired or been revoked, or it is not a GitHub token"


class TheClient(unittest.TestCase):
    """A 401 as the REST client meets it, from the fake that answers it as GitHub does."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="loopn-refused-")
        self.addCleanup(temp.cleanup)
        remote = make_remote(temp.name)
        git(temp.name, "--git-dir", str(remote), "update-ref", "refs/heads/work", "refs/heads/main")
        self.fake = FakeGitHub(remote)
        self.addCleanup(self.fake.close)
        self.fake.require_token = "the-right-one"
        self.token = "expired"
        self.github = GitHub(self.fake.url, lambda: self.token, retry_delay=0, label="$GITHUB_TOKEN")

    def test_a_read_is_refused_once_and_the_error_says_which_token_and_what_GitHub_said(self):
        with self.assertRaises(TokenRefused) as caught:
            self.github.repository("acme/calc")
        error = caught.exception
        self.assertEqual((error.status, error.label, error.sent), (401, "$GITHUB_TOKEN", True))
        self.assertEqual(str(error), SAID)
        self.assertEqual(self.fake.requests, [("GET", "/repos/acme/calc")])        # a read is repeated for a 502, not for this

    def test_a_write_is_refused_the_same_way_and_took_no_effect(self):
        with self.assertRaises(TokenRefused):
            self.github.create_pr("acme/calc", base="main", branch="work", title="t", body="b")
        with self.assertRaises(TokenRefused):
            self.github.merge_pr("acme/calc", 1, sha="0" * 40, method="squash")
        self.assertEqual((self.fake.pulls, self.fake.merges), ({}, 0))
        self.assertEqual([method for method, _ in self.fake.requests], ["POST", "PUT"])      # each sent once

    def test_it_is_a_GitHub_error_with_its_status_for_whoever_reads_the_status(self):
        with self.assertRaises(GitHubError) as caught:
            self.github.repository("acme/calc")
        self.assertIsInstance(caught.exception, TokenRefused)
        self.assertEqual(caught.exception.status, 401)
        self.assertEqual(caught.exception.said(), "Bad credentials")

    def test_no_token_to_send_is_said_as_such_and_not_as_a_refusal(self):
        self.token = ""
        with self.assertRaises(TokenRefused) as caught:
            self.github.repository("acme/calc")
        self.assertFalse(caught.exception.sent)
        self.assertEqual(str(caught.exception), "GitHub wants a token (401) and $GITHUB_TOKEN is empty or not set")

    def test_the_token_is_read_for_every_request_so_a_new_one_is_used_at_once(self):
        with self.assertRaises(TokenRefused):
            self.github.repository("acme/calc")
        self.token = "the-right-one"
        self.assertEqual(self.github.repository("acme/calc")["default_branch"], "main")

    def test_the_other_refusals_are_what_they_were(self):
        self.token = "the-right-one"
        self.fake.limits = lambda method, path: (403, {"X-RateLimit-Remaining": "4990"}, "Resource not accessible")
        with self.assertRaises(GitHubError) as caught:
            self.github.repository("acme/calc")
        self.assertNotIsInstance(caught.exception, TokenRefused)
        self.assertEqual(caught.exception.status, 403)
        self.fake.limits = lambda method, path: (429, {"Retry-After": "7"}, "slow down")
        with self.assertRaises(RateLimited):
            self.github.repository("acme/calc")
        self.fake.limits = None
        self.fake.hidden_repositories.add("acme/calc")
        with self.assertRaises(GitHubError) as caught:
            self.github.repository("acme/calc")
        self.assertNotIsInstance(caught.exception, TokenRefused)
        self.assertEqual(caught.exception.status, 404)

    def test_without_a_label_it_is_still_clear(self):
        error = TokenRefused(message='{"message": "Bad credentials"}')
        self.assertEqual(str(error), "GitHub refused the token (401: Bad credentials): "
                                     "it has expired or been revoked, or it is not a GitHub token")
        self.assertEqual(str(TokenRefused(sent=False)), "GitHub wants a token (401) and the token is empty or not set")


def done(argv, stderr, code=128):
    return subprocess.CompletedProcess(argv, code, b"", stderr.encode())


class TheGitSide(unittest.TestCase):
    """What git says when it is refused is turned into the same error. The wording is GitHub's and git's."""

    URL = "https://github.com/acme/calc.git"
    SENT = {"GIT_CONFIG_COUNT": "1"}      # what Repo._auth gives for an https remote when there is a token

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="loopn-refused-git-")
        self.addCleanup(temp.cleanup)
        self.repo = Repo(Path(temp.name) / "repo.git", label="$GITHUB_TOKEN")

    def run_git(self, stderr, *args, env=None):
        with mock.patch("loopn.gitio.subprocess.run", return_value=done(["git", *args], stderr)):
            return self.repo.git(*args, env=env)

    def test_each_way_GitHub_and_git_say_it_is_the_token(self):
        for stderr in (
                "remote: Invalid username or token. Password authentication is not supported for Git operations.\n"
                "fatal: Authentication failed for '%s/'" % self.URL,
                "remote: Invalid username or password.\nfatal: Authentication failed for '%s/'" % self.URL,
                "fatal: could not read Username for 'https://github.com': terminal prompts disabled",
                "fatal: unable to access '%s/': The requested URL returned error: 401" % self.URL):
            for args in (("fetch", "-q", self.URL), ("ls-remote", self.URL), ("push", "-q", self.URL)):
                with self.subTest(stderr=stderr.splitlines()[-1], command=args[0]):
                    with self.assertRaises(TokenRefused) as caught:
                        self.run_git(stderr, *args, env=self.SENT)
                    self.assertEqual((caught.exception.label, caught.exception.sent), ("$GITHUB_TOKEN", True))
                    self.assertIn("GitHub refused $GITHUB_TOKEN (401: ", str(caught.exception))
                    self.assertEqual(caught.exception.said(), stderr.splitlines()[-1])

    def test_no_token_was_sent_when_there_was_none_to_send(self):
        with self.assertRaises(TokenRefused) as caught:
            self.run_git("fatal: could not read Username for 'https://github.com': terminal prompts disabled",
                         "push", "-q", self.URL)
        self.assertFalse(caught.exception.sent)
        self.assertEqual(str(caught.exception), "GitHub wants a token (401) and $GITHUB_TOKEN is empty or not set")

    def test_other_failures_stay_what_they_were(self):
        for stderr in ("fatal: unable to access '%s/': Could not resolve host: github.com" % self.URL,
                       "remote: Permission to acme/calc.git denied to someone.\n"
                       "fatal: unable to access '%s/': The requested URL returned error: 403" % self.URL,
                       "fatal: couldn't find remote ref refs/heads/main",
                       "fatal: unable to access '%s/': The requested URL returned error: 500" % self.URL):
            with self.subTest(stderr=stderr.splitlines()[-1]):
                with self.assertRaises(GitError) as caught:
                    self.run_git(stderr, "fetch", "-q", self.URL, env=self.SENT)
                self.assertNotIsInstance(caught.exception, TokenRefused)

    def test_a_local_command_is_never_taken_for_a_refusal(self):
        with self.assertRaises(GitError) as caught:
            self.run_git("fatal: Authentication failed", "cat-file", "-p", "0" * 40)
        self.assertNotIsInstance(caught.exception, TokenRefused)


class AServerThatAnswers401(unittest.TestCase):
    """The same with real git: the wording a refused request gets is what this installation of git prints."""

    def setUp(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                body = b'{"message": "Bad credentials"}'
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="GitHub"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_POST = do_GET

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.base = "http://127.0.0.1:%d" % server.server_address[1]
        self.remote = self.base + "/acme/calc.git"
        temp = tempfile.TemporaryDirectory(prefix="loopn-refused-git-")
        self.addCleanup(temp.cleanup)
        self.repo = Repo(Path(temp.name) / "repo.git", label="$GITHUB_TOKEN")

    def test_fetch_ls_remote_and_push_are_each_a_refused_token(self):
        for call in (lambda: self.repo.fetch(self.remote, "main"),
                     lambda: self.repo.remote_head(self.remote, "main"),
                     lambda: self.repo.push(self.remote, "0" * 40, "work")):
            with self.assertRaises(TokenRefused) as caught:
                call()
            self.assertFalse(caught.exception.sent)             # an http remote is sent no token

    def test_the_token_that_was_sent_is_the_one_refused(self):
        sent = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.%s/.extraheader" % self.base,
                "GIT_CONFIG_VALUE_0": "Authorization: Basic eC1hY2Nlc3MtdG9rZW46ZXhwaXJlZA=="}
        with self.assertRaises(TokenRefused) as caught:
            self.repo.git("ls-remote", self.remote, "refs/heads/main", env=sent)
        self.assertTrue(caught.exception.sent)
        self.assertEqual(str(caught.exception)[:34], "GitHub refused $GITHUB_TOKEN (401:")


class Doctor(unittest.TestCase):
    def test_the_remote_and_the_push_check_say_which_token_was_refused(self):
        class Refusing:
            def fetch(self, remote, base):
                raise TokenRefused("$GITHUB_TOKEN", "fatal: Authentication failed")

            def push(self, remote, sha, branch, dry_run=False):
                raise TokenRefused("$GITHUB_TOKEN", "fatal: Authentication failed")

        result, sha = doctor.check_remote(Refusing(), "https://github.com/acme/calc.git", "main")
        self.assertEqual((result[0], result[1], sha), (doctor.FAIL, "remote", None))
        self.assertIn("GitHub refused $GITHUB_TOKEN (401: fatal: Authentication failed)", result[2])
        result = doctor.check_push(Refusing(), "https://github.com/acme/calc.git", "0" * 40)
        self.assertEqual((result[0], result[1]), (doctor.FAIL, "push"))
        self.assertIn("GitHub refused $GITHUB_TOKEN (401: fatal: Authentication failed)", result[2])
        self.assertNotIn("write access", result[2])      # the token is not accepted at all: that is not what it needs


class QuickStop(threading.Event):
    """A stop signal whose waits take no time, so that a worker's pause between tries is not waited for."""
    def wait(self, timeout=None):
        return self.is_set()


class TheWorkers(PipelineCase):
    """The threads that work beside the caller's give up on a refused token at once, and after a few tries on
    anything else."""
    concurrent = True

    def worker(self, error, patience=3):
        pipeline = self.pipeline({}, parallel=2)
        calls = []

        def tick():
            calls.append(1)
            raise error
        pipeline.tick = tick
        stop = QuickStop()
        with contextlib.redirect_stdout(io.StringIO()):
            pipeline._work(stop, patience)              # on this thread: it returns when the worker gives up
        return pipeline, stop, len(calls)

    def test_a_refused_token_stops_the_worker_on_its_first_try(self):
        error = TokenRefused("$GITHUB_TOKEN", "Bad credentials")
        pipeline, stop, calls = self.worker(error)
        self.assertEqual(calls, 1)
        self.assertIs(pipeline.failure, error)
        self.assertTrue(stop.is_set())

    def test_any_other_error_is_tried_again_until_the_patience_is_used_up(self):
        error = RuntimeError("the network went away")
        pipeline, stop, calls = self.worker(error)
        self.assertEqual(calls, 3)
        self.assertIs(pipeline.failure, error)
        self.assertTrue(stop.is_set())

    def test_the_first_failure_is_the_one_kept(self):
        first = TokenRefused("$GITHUB_TOKEN")
        pipeline = self.pipeline({}, parallel=2)
        pipeline.failure = first
        pipeline.tick = mock.Mock(side_effect=TokenRefused("$LOOPN_MERGE_TOKEN"))
        pipeline._work(QuickStop(), 3)
        self.assertIs(pipeline.failure, first)


class TheRunLoop(unittest.TestCase):
    """`loopn run` does not wait and try again after a refused token: the next try would be refused too."""

    def run_loop(self, once, *errors):
        class Pipeline:
            poll, failure, calls = 0, None, 0

            def tick(self):
                self.calls += 1
                if self.calls <= len(errors):
                    raise errors[self.calls - 1]
                return "idle"

            def working(self):
                return False

        pipeline, out = Pipeline(), io.StringIO()
        with tempfile.TemporaryDirectory() as temp, Store(Path(temp) / "loopn.sqlite") as store, \
                mock.patch("loopn.cli.time.sleep") as slept, contextlib.redirect_stdout(out):
            try:
                _run(store, pipeline, argparse.Namespace(once=once, follow=False))
            except Exception as exc:
                return exc, pipeline.calls, slept.call_count, out.getvalue()
        return None, pipeline.calls, slept.call_count, out.getvalue()

    def test_the_first_refusal_ends_the_run_with_nothing_printed_about_trying_again(self):
        for once in (False, True):
            with self.subTest(once=once):
                refused = TokenRefused("$GITHUB_TOKEN", "Bad credentials")
                raised, calls, slept, printed = self.run_loop(once, refused, RuntimeError("never reached"))
                self.assertIs(raised, refused)
                self.assertEqual((calls, slept, printed), (1, 0, ""))

    def test_any_other_error_is_still_tried_again(self):
        raised, calls, slept, printed = self.run_loop(False, RuntimeError("the network went away"))
        self.assertEqual((raised, calls, slept), (None, 2, 1))
        self.assertTrue(printed.startswith("retrying after error (1): the network went away"), printed)

    def test_a_worker_thread_that_was_refused_ends_the_run_with_its_error(self):
        refused = TokenRefused("$GITHUB_TOKEN")

        class Pipeline:
            poll, failure = 0, refused

            def tick(self):
                raise AssertionError("looked again after a worker gave up")

        with tempfile.TemporaryDirectory() as temp, Store(Path(temp) / "loopn.sqlite") as store:
            with self.assertRaises(TokenRefused) as caught:
                _run(store, Pipeline(), argparse.Namespace(once=False, follow=False))
        self.assertIs(caught.exception, refused)


class TheAttempt(PipelineCase):
    """The attempt a refusal interrupted is kept, charged nothing, and goes on when GitHub accepts the token."""

    def test_the_attempt_is_kept_and_goes_on_with_a_token_GitHub_accepts(self):
        self.approve()
        self.fake.require_token = "the-right-one"
        pipeline = self.pipeline({"mul": [{"files": {"src/calc.py": MUL}}]})
        pipeline.github = pipeline.merge_github = GitHub(self.fake.url, lambda: "expired", label="$GITHUB_TOKEN")
        with self.assertRaises(TokenRefused):
            pipeline.run()
        attempt = self.attempt()
        self.assertEqual((attempt["state"], attempt["stage"], self.task()["attempts_used"]), ("RUNNING", "VERIFIED", 1))
        self.assertEqual(self.fake.created(), 0)

        pipeline.github = pipeline.merge_github = GitHub(self.fake.url, lambda: "the-right-one")
        self.assertEqual(self.run_with_ci(pipeline), "waiting")                # the pull request waits for the owner
        self.assertEqual((self.fake.created(), self.attempt()["stage"]), (1, "CI_GREEN"))
        self.assertEqual(len(self.remote_branches()), 2)                       # main and the one branch


class TheCommandLine(CliCase):
    """`loopn run` with a token that has expired."""

    def setUp(self):
        super().setUp()
        self.fake.require_token = "the-right-one"

    def test_the_run_stops_at_once_with_one_line_and_the_work_is_kept(self):
        self.approve()
        for args in (("run",), ("run", "--once")):
            with self.subTest(args=args):
                result = self.loopn(*args, env={"GITHUB_TOKEN": "expired"})
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "")
                self.assertEqual(result.stderr, "error: %s.\nThe work in progress is kept. Set a token GitHub accepts "
                                                "and run again.\n" % SAID)
        self.assertEqual(self.fake.created(), 0)
        self.assertRegex(self.loopn("status").stdout, r"RUNNING\s+VERIFIED")

        again = self.loopn("run", "--once", env={"GITHUB_TOKEN": "the-right-one"})
        self.assertEqual((again.returncode, again.stdout.strip(), again.stderr), (0, "waiting", ""))
        self.assertEqual(self.fake.created(), 1)
        self.assertIn("PUBLISHED", self.loopn("status").stdout)

    def test_a_token_that_is_not_set_is_said_to_be_not_set(self):
        self.approve()
        result = self.loopn("run", "--once", env={"GITHUB_TOKEN": ""})
        self.assertEqual(result.returncode, 1)
        self.assertTrue(result.stderr.startswith("error: GitHub wants a token (401) and $GITHUB_TOKEN is empty or not set.\n"),
                        result.stderr)

    def test_the_token_named_in_the_message_is_the_one_in_the_configuration(self):
        self.approve()
        self.config.write_text(self.config.read_text().replace('[github]\n', '[github]\ntoken_env = "LOOPN_TOKEN"\n'))
        result = self.loopn("run", "--once", env={"LOOPN_TOKEN": "expired", "GITHUB_TOKEN": "the-right-one"})
        self.assertEqual(result.returncode, 1)
        self.assertIn("GitHub refused $LOOPN_TOKEN (401: Bad credentials)", result.stderr)

    def test_a_workers_refusal_ends_the_run_the_same_way(self):
        self.approve()
        result = self.loopn("run", "--parallel", "2", env={"GITHUB_TOKEN": "expired"})
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("GitHub refused $GITHUB_TOKEN (401: Bad credentials)", result.stderr)
        self.assertNotIn("Traceback", result.stderr)


class TheNames(CliCase):
    """What a refused token is called is the variable it is read from."""

    def pipeline(self):
        with Store(self.home / "loopn.sqlite") as store:
            return build_pipeline(store, load_config(self.config))

    def test_the_clients_and_the_repository_are_given_the_names_of_the_variables(self):
        pipeline = self.pipeline()
        self.assertEqual((pipeline.github.label, pipeline.merge_github.label, pipeline.git_label),
                         ("$GITHUB_TOKEN", "$GITHUB_TOKEN", "$GITHUB_TOKEN"))
        self.config.write_text(self.config.read_text().replace(
            '[github]\n', '[github]\ntoken_env = "LOOPN_TOKEN"\nmerge_token_env = "LOOPN_MERGE_TOKEN"\n'))
        pipeline = self.pipeline()
        self.assertEqual((pipeline.github.label, pipeline.merge_github.label, pipeline.git_label),
                         ("$LOOPN_TOKEN", "$LOOPN_MERGE_TOKEN", "$LOOPN_TOKEN"))
        self.assertEqual(pipeline.repo("project").label, "$LOOPN_TOKEN")

    def test_doctor_says_which_token_GitHub_refused(self):
        self.fake.require_token = "the-right-one"
        result = self.loopn("doctor", "--skip-tests", env={"GITHUB_TOKEN": "expired"})
        self.assertEqual(result.returncode, 1)
        self.assertRegex(result.stdout, r"FAIL  github +GitHub refused \$GITHUB_TOKEN \(401: Bad credentials\): ")


class TheMergeToken(CliCase):
    """The merge can have a token of its own, and then that is the one the message names."""
    level = "assisted"

    def test_a_refused_merge_names_the_merge_token(self):
        self.fake.require_token = "the-right-one"
        self.config.write_text(self.config.read_text().replace('[github]\n', '[github]\nmerge_token_env = "LOOPN_MERGE_TOKEN"\n'))
        self.approve()
        env = {"GITHUB_TOKEN": "the-right-one", "LOOPN_MERGE_TOKEN": "expired"}
        self.assertEqual(self.loopn("run", "--once", env=env).stdout.strip(), "waiting")
        self.fake.set_check(self.fake.pulls[1]["head_sha"], "ci", "success")
        result = self.loopn("run", "--once", env=env)
        self.assertEqual(result.returncode, 1)
        self.assertIn("GitHub refused $LOOPN_MERGE_TOKEN (401: Bad credentials)", result.stderr)
        self.assertEqual(self.fake.merges, 0)
        env["LOOPN_MERGE_TOKEN"] = "the-right-one"
        self.assertEqual(self.loopn("run", "--once", env=env).stdout.strip(), "idle")
        self.assertEqual(self.fake.merges, 1)


if __name__ == "__main__":
    unittest.main()
