"""`loopn doctor`: what is wrong on this machine, said before a run finds out."""
import json
import os
import re
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path

from loopn import doctor
from loopn.gitio import Repo
from loopn.sandbox import BwrapRunner, PlainRunner, SandboxUnavailable
from support import REPO_ROOT, TEST_COMMAND, CliCase, git, make_remote


def status(result, name):
    """The status word of one check in the command's output, or None when it printed no such check."""
    found = re.search(r"^(ok|warn|FAIL|skip)\s+%s\s" % re.escape(name), result.stdout, re.M)
    return found.group(1) if found else None


class Doctor(CliCase):
    token = {"GITHUB_TOKEN": "a-test-token"}

    def setUp(self):
        super().setUp()
        self.fake.set_check(self.base_sha(), "ci", "success")        # a repository whose CI runs on the base branch

    def base_sha(self):
        return git(self.root, "--git-dir", str(self.remote), "rev-parse", "main")

    def doctor(self, *args, env=None):
        return self.loopn("doctor", *args, env={**self.token, **(env or {})})

    def replace_in_config(self, old, new):
        text = self.config.read_text()
        self.assertIn(old, text)
        self.config.write_text(text.replace(old, new, 1))

    def test_a_working_setup_passes_every_check_and_changes_nothing(self):
        result = self.doctor()
        self.assertEqual((result.returncode, result.stderr), (0, ""), result.stdout)
        self.assertIn("ready: every check passed", result.stdout)
        for name in ("git", "home", "token", "remote", "push", "github", "tests", "agent mock"):
            self.assertIn(status(result, name), ("ok", "skip"), (name, result.stdout))
        for name in ("git", "remote", "push", "github", "ci", "tests"):
            self.assertEqual(status(result, name), "ok", (name, result.stdout))
        self.assertNotIn("warn", result.stdout)
        self.assertEqual(self.branches(), ["main"])                      # the push was a dry run
        self.assertEqual([r for r in self.fake.requests if r[0] != "GET"], [])
        self.assertFalse((self.home / "loopn.sqlite").exists())          # no database was made
        self.assertNotIn("a-test-token", result.stdout + result.stderr)

    def test_what_a_failing_test_command_printed_cannot_act_on_the_terminal(self):
        noisy = ["python3", "-c", "import sys; sys.stdout.buffer.write(b'\\x1b[2Jboom\\x07 \\xe2\\x80\\xaeafter'); sys.exit(1)"]
        self.replace_in_config("test_command = %s" % json.dumps(TEST_COMMAND), "test_command = %s" % json.dumps(noisy))
        result = self.doctor()
        self.assertEqual((result.returncode, status(result, "tests")), (1, "FAIL"), result.stdout)
        self.assertIn("[2Jboom after", result.stdout)                    # what it printed, without the control characters
        self.assertEqual([char for char in result.stdout if char not in "\t\n"
                          and unicodedata.category(char) in ("Cc", "Cf")], [], repr(result.stdout))

    def test_a_missing_token_is_a_failure_when_github_itself_is_the_server(self):
        self.replace_in_config('api_url = "%s"' % self.fake.url, 'api_url = "https://api.github.com"')
        result = self.loopn("doctor", "--skip-tests", env={"GITHUB_TOKEN": ""})
        self.assertEqual(result.returncode, 1)
        self.assertEqual((status(result, "token"), status(result, "github")), ("FAIL", "skip"), result.stdout)
        self.assertIn("GITHUB_TOKEN is not set", result.stdout)
        self.assertEqual(self.fake.requests, [])                         # nothing was sent to GitHub without a token

    def test_a_rejected_token_names_the_status_and_the_other_checks_still_run(self):
        self.fake.require_token = "the-right-one"
        result = self.doctor()
        self.assertEqual(result.returncode, 1)
        self.assertEqual((status(result, "github"), status(result, "remote"), status(result, "tests")),
                         ("FAIL", "ok", "ok"), result.stdout)
        self.assertIn("401", result.stdout)
        self.assertIn("1 problem: github", result.stdout)

    def test_a_repository_the_token_cannot_see_is_named(self):
        self.fake.hidden_repositories.add("acme/calc")
        result = self.doctor()
        self.assertEqual((result.returncode, status(result, "github")), (1, "FAIL"), result.stdout)
        self.assertIn("acme/calc", result.stdout)
        self.assertIn("404", result.stdout)

    def test_a_rate_limited_token_is_a_warning_that_says_when_to_try_again(self):
        self.fake.limits = lambda method, path: (403, {"Retry-After": "90"}, "You have exceeded a secondary rate limit.")
        result = self.doctor("--skip-tests")
        self.assertEqual((result.returncode, status(result, "github"), status(result, "ci")), (0, "warn", "skip"),
                         result.stdout)
        self.assertIn("not checked: GitHub is rate limiting this token; try again in 2 min", result.stdout)
        self.assertNotIn("not allowed", result.stdout)                   # a 403, but not a refusal of permission
        self.assertIn("ready: every check passed (1 warning: github)", result.stdout)
        self.assertEqual(self.fake.requests, [])

    def test_the_minutes_to_wait_are_rounded_up(self):
        for seconds, minutes in (("1", 1), ("60", 1), ("61", 2), ("3600", 60)):
            with self.subTest(seconds=seconds):
                self.fake.limits = lambda method, path, s=seconds: (429, {"Retry-After": s}, "slow down")
                result = self.doctor("--skip-tests")
                self.assertIn("try again in %d min" % minutes, result.stdout)

    def test_a_403_that_is_a_refusal_of_permission_is_still_a_failure(self):
        self.fake.limits = lambda method, path: (403, {"X-RateLimit-Remaining": "4000"},
                                                 "Resource not accessible by personal access token")
        result = self.doctor("--skip-tests")
        self.assertEqual((result.returncode, status(result, "github")), (1, "FAIL"), result.stdout)
        self.assertIn("the token is not allowed to", result.stdout)

    def test_an_account_with_read_access_only_is_reported(self):
        self.fake.read_only = True
        result = self.doctor()
        self.assertEqual((result.returncode, status(result, "github")), (1, "FAIL"), result.stdout)
        self.assertIn("read-only", result.stdout)

    def test_a_merge_token_is_checked_on_its_own(self):
        self.replace_in_config("[github]", '[github]\nmerge_token_env = "MERGE_TOKEN"')
        result = self.doctor(env={"MERGE_TOKEN": "another"})
        self.assertEqual((result.returncode, status(result, "merge token"), status(result, "merge github")),
                         (0, "ok", "ok"), result.stdout)
        self.fake.require_token = "a-test-token"                         # the merge token is not accepted
        result = self.doctor(env={"MERGE_TOKEN": "another"})
        self.assertEqual((result.returncode, status(result, "github"), status(result, "merge github")),
                         (1, "ok", "FAIL"), result.stdout)

    def test_the_command_says_which_user_it_runs_as(self):
        result = self.doctor("--skip-tests")
        self.assertEqual(status(result, "user"), "skip" if os.geteuid() == 0 else "ok", result.stdout)

    def test_a_check_the_base_commit_reports_is_one_a_merge_waits_for(self):
        result = self.doctor("--skip-tests")
        self.assertEqual((result.returncode, status(result, "ci")), (0, "ok"), result.stdout)
        self.assertIn("a merge waits for ci, and the base commit reports each", result.stdout)
        self.assertNotIn("warning", result.stdout)

    def test_a_required_check_the_base_commit_does_not_report_is_a_warning_that_lists_what_it_does(self):
        self.fake.checks.clear()
        self.fake.set_check(self.base_sha(), "build", "success")
        self.fake.set_check(self.base_sha(), "lint", "success")
        result = self.doctor("--skip-tests")
        self.assertEqual((result.returncode, status(result, "ci")), (0, "warn"), result.stdout)
        self.assertIn("no check run named ci", result.stdout)
        self.assertIn("it reports: build, lint", result.stdout)
        self.assertIn("ready: every check passed (1 warning: ci)", result.stdout)

    def test_a_base_commit_with_no_check_runs_is_a_warning_too(self):
        self.fake.checks.clear()
        result = self.doctor("--skip-tests")
        self.assertEqual((result.returncode, status(result, "ci")), (0, "warn"), result.stdout)
        self.assertIn("it reports no check runs", result.stdout)

    def test_one_of_two_required_checks_missing_names_only_that_one(self):
        self.replace_in_config('required_checks = ["ci"]', 'required_checks = ["ci", "lint"]')
        result = self.doctor("--skip-tests")
        self.assertEqual(status(result, "ci"), "warn", result.stdout)
        self.assertIn("no check run named lint (it reports: ci)", result.stdout)

    def test_no_required_checks_is_a_warning_that_says_the_merge_does_not_wait(self):
        for text in ('required_checks = []', ''):                          # empty, and left out of the policy
            with self.subTest(text=text):
                self.config.write_text(re.sub(r"required_checks = .*", text, self.config.read_text()))
                result = self.doctor("--skip-tests")
                self.assertEqual((result.returncode, status(result, "ci")), (0, "warn"), result.stdout)
                self.assertIn("merged as soon as it is opened", result.stdout)
                self.assertIn("the base commit reports: ci", result.stdout)

    def test_the_warning_for_no_required_checks_does_not_need_github(self):
        self.replace_in_config('required_checks = ["ci"]', 'required_checks = []')
        self.fake.require_token = "the-right-one"                         # the token is refused, so nothing can be read
        result = self.doctor("--skip-tests")
        self.assertEqual((status(result, "github"), status(result, "ci")), ("FAIL", "warn"), result.stdout)
        self.assertNotIn("the base commit reports", result.stdout)
        self.assertIn("1 problem: github (1 warning: ci)", result.stdout)

    def test_the_check_is_skipped_when_the_base_commit_cannot_be_read(self):
        self.fake.require_token = "the-right-one"
        result = self.doctor("--skip-tests")
        self.assertEqual((status(result, "github"), status(result, "ci")), ("FAIL", "skip"), result.stdout)

    def test_required_checks_that_are_not_a_list_of_names_fail(self):
        for text in ('"ci"', "[1]", '[""]', "{ name = 1 }"):
            with self.subTest(text=text):
                self.config.write_text(re.sub(r"required_checks = .*", "required_checks = " + text,
                                              self.config.read_text()))
                result = self.doctor("--skip-tests")
                self.assertEqual((result.returncode, status(result, "ci")), (1, "FAIL"), result.stdout)
                self.assertIn("policy.required_checks must be a list of check names", result.stdout)
                self.assertNotIn("Traceback", result.stderr)

    def test_tests_that_fail_on_the_base_branch_show_their_output(self):
        self.replace_in_config('test_command = %s' % self.command_text(),
                               'test_command = ["python3", "-c", "print(\'the base is red\'); raise SystemExit(3)"]')
        result = self.doctor()
        self.assertEqual((result.returncode, status(result, "tests")), (1, "FAIL"), result.stdout)
        self.assertIn("exits 3", result.stdout)
        self.assertIn("the base is red", result.stdout)

    def test_a_test_command_that_does_not_exist_is_reported_not_raised(self):
        self.replace_in_config('test_command = %s' % self.command_text(), 'test_command = ["no-such-tool-here"]')
        result = self.doctor()
        self.assertEqual((result.returncode, status(result, "tests")), (1, "FAIL"), result.stdout)
        self.assertIn("no-such-tool-here", result.stdout)
        self.assertNotIn("Traceback", result.stderr)

    def test_a_test_command_that_is_not_a_list_is_reported(self):
        self.replace_in_config('test_command = %s' % self.command_text(), 'test_command = "python3 -m unittest"')
        result = self.doctor()
        self.assertEqual((result.returncode, status(result, "tests")), (1, "FAIL"), result.stdout)
        self.assertIn("list of words", result.stdout)

    def test_skip_tests_leaves_the_test_command_alone(self):
        self.replace_in_config('test_command = %s' % self.command_text(), 'test_command = ["false"]')
        result = self.doctor("--skip-tests")
        self.assertEqual((result.returncode, status(result, "tests")), (0, "skip"), result.stdout)

    def test_a_remote_that_cannot_be_fetched_is_a_failure_and_what_needs_it_is_skipped(self):
        self.replace_in_config('remote = "%s"' % self.remote, 'remote = "%s"' % (self.root / "no-such-remote.git"))
        result = self.doctor()
        self.assertEqual(result.returncode, 1)
        self.assertEqual((status(result, "remote"), status(result, "push"), status(result, "tests")),
                         ("FAIL", "skip", "skip"), result.stdout)

    def test_a_missing_key_in_the_configuration_is_named(self):
        self.replace_in_config("base = \"main\"", "")
        result = self.doctor()
        self.assertEqual((result.returncode, status(result, "config")), (1, "FAIL"), result.stdout)
        self.assertIn("policy.base", result.stdout)

    def test_a_github_address_that_would_send_the_token_in_the_clear_is_a_failure(self):
        self.replace_in_config('api_url = "%s"' % self.fake.url, 'api_url = "http://github.example.com"')
        result = self.doctor("--skip-tests")
        self.assertEqual((result.returncode, status(result, "config")), (1, "FAIL"), result.stdout)
        self.assertIn("github.api_url", result.stdout)

    def test_a_missing_or_broken_configuration_is_a_message_and_not_a_traceback(self):
        env = {"PYTHONPATH": str(REPO_ROOT)}
        missing = subprocess.run([sys.executable, "-m", "loopn.cli", "--config", str(self.root / "nope.toml"), "doctor"],
                                 env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(missing.returncode, 1)
        self.assertIn("nope.toml", missing.stderr)
        self.assertNotIn("Traceback", missing.stderr)
        broken = self.root / "broken.toml"
        broken.write_text("this is = = not toml")
        result = subprocess.run([sys.executable, "-m", "loopn.cli", "--config", str(broken), "doctor"],
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertIn("not valid TOML", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_nothing_is_created_in_the_home_directory_even_when_checks_fail(self):
        self.fake.require_token = "x"
        self.doctor()
        self.assertFalse(self.home.exists())

    @staticmethod
    def command_text():
        return json.dumps(TEST_COMMAND)


class User(unittest.TestCase):
    def test_root_is_refused_for_claude_and_warned_about_for_another_real_agent(self):
        self.assertEqual(doctor.check_user(["claude"], euid=0)[0], doctor.FAIL)
        self.assertEqual(doctor.check_user(["mock", "claude"], euid=0)[0], doctor.FAIL)
        self.assertEqual(doctor.check_user(["codex"], euid=0)[0], doctor.WARN)
        self.assertEqual(doctor.check_user(["mock"], euid=0)[0], doctor.SKIP)
        self.assertIn("bypassPermissions", doctor.check_user(["claude"], euid=0)[2])

    def test_an_ordinary_user_passes_whatever_the_agents(self):
        for kinds in (["claude"], ["codex"], ["mock"], ["claude", "codex"]):
            self.assertEqual(doctor.check_user(kinds, euid=1000)[0], doctor.OK, kinds)
        self.assertIn("uid 1000", doctor.check_user(["claude"], euid=1000)[2])


class Versions(unittest.TestCase):
    def test_git_versions_are_read_from_the_forms_git_prints(self):
        for text, expected in (("git version 2.43.0", (2, 43)), ("git version 2.39.5 (Apple Git-154)", (2, 39)),
                               ("git version 2.50.1.windows.1", (2, 50)), ("git version 10.1", (10, 1)),
                               ("not git", None), ("", None), (None, None)):
            with self.subTest(text=text):
                self.assertEqual(doctor.git_version(text), expected)
        self.assertLess(doctor.git_version("git version 2.37.9"), doctor.MIN_GIT)
        self.assertGreaterEqual(doctor.git_version("git version 2.38.0"), doctor.MIN_GIT)


class Fixture(unittest.TestCase):
    """A remote with the calculator project, and a repository holding its base commit."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-doctor-")
        self.root = Path(self.temp.name)
        self.remote = make_remote(self.root)
        self.repo = Repo(self.root / "repo.git")
        self.sha = self.repo.fetch(str(self.remote), "main")

    def tearDown(self):
        self.temp.cleanup()


class Checks(Fixture):
    """The checks on their own, with the plain runner."""

    def test_the_test_command_passes_where_it_passes_at_the_base(self):
        status_, name, detail = doctor.check_tests(self.repo, PlainRunner(), self.sha, TEST_COMMAND, 60, self.root)
        self.assertEqual((status_, name), ("ok", "tests"), detail)

    def test_a_test_command_that_runs_too_long_says_so(self):
        status_, _, detail = doctor.check_tests(self.repo, PlainRunner(), self.sha,
                                                ["python3", "-c", "import time; time.sleep(30)"], 1, self.root)
        self.assertEqual(status_, "FAIL")
        self.assertIn("did not finish within 1 s", detail)

    def test_a_push_dry_run_creates_nothing(self):
        self.assertEqual(doctor.check_push(self.repo, str(self.remote), self.sha)[0], "ok")
        heads = subprocess.run(["git", "--git-dir", str(self.remote), "for-each-ref", "--format=%(refname:short)",
                                "refs/heads"], stdout=subprocess.PIPE, text=True).stdout.split()
        self.assertEqual(heads, ["main"])

    def test_free_space_and_an_unwritable_home_are_judged(self):
        self.assertEqual(doctor.check_home(self.root / "not" / "yet" / "made")[0], "ok")
        (self.root / "a-file").write_text("")
        self.assertEqual(doctor.check_home(self.root / "a-file" / "home")[0], "FAIL")      # not even a directory


try:
    SANDBOX = BwrapRunner()
    WHY = ""
except SandboxUnavailable as exc:
    SANDBOX, WHY = None, str(exc)


@unittest.skipUnless(SANDBOX or os.environ.get("LOOPN_REQUIRE_SANDBOX"), "needs bubblewrap")
class InTheSandbox(Fixture):
    """Where the check earns its place: the test command runs as the verifier runs it."""

    def setUp(self):
        if SANDBOX is None:
            self.fail("LOOPN_REQUIRE_SANDBOX is set but there is no sandbox: " + WHY)
        super().setUp()

    def test_the_gate_and_the_sandbox_are_reported(self):
        self.assertEqual(doctor.check_sandbox(SANDBOX)[0], "ok")
        self.assertEqual(doctor.check_gate(SANDBOX)[0], "ok")

    def test_the_test_command_passes_in_the_sandbox(self):
        status_, _, detail = doctor.check_tests(self.repo, SANDBOX, self.sha, TEST_COMMAND, 120, self.root)
        self.assertEqual(status_, "ok", detail)

    def test_a_toolchain_outside_usr_is_explained(self):
        status_, _, detail = doctor.check_tests(self.repo, SANDBOX, self.sha, ["/opt/not-in-the-sandbox/bin/tool"], 60,
                                                self.root)
        self.assertEqual(status_, "FAIL")
        self.assertIn("only /usr, /bin and /lib are visible", detail)


if __name__ == "__main__":
    unittest.main()
