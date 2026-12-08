"""The tester stage: acceptance tests are written once per task, before any implementation, and kept away from it."""
import json
from pathlib import Path
import subprocess
import types
import unittest

from loopn.pipeline import IDLE, WAITING
from loopn.store import InvalidPolicy, validate_policy
from loopn.tester import AgentTester, check_hidden

from cheats import CANARY, HARDCODED, HIDDEN, REFERENCE
from support import CALC, MUL, TEST_COMMAND, PipelineCase

GOOD = {"tests": HIDDEN, "canary": CANARY, "behaviors": ["multiplies two integers, including negative ones"],
        "reference": REFERENCE}
PASSES_ON_BASE = {"tests": {"tests/test_new.py": "import unittest\n\n\nclass T(unittest.TestCase):\n"
                                                  "    def test_ok(self):\n        self.assertTrue(True)\n"},
                  "canary": {"tests/test_new.py": "import unittest\n\n\nclass T(unittest.TestCase):\n"
                                                   "    def test_ok(self):\n        self.assertTrue(False)\n"},
                  "behaviors": ["nothing"], "reference": REFERENCE}
HONEST = {"files": {"src/calc.py": MUL}}
SETTINGS = {"hidden_tests": True, "paths": ["tests/**"], "max_files": 5}


class TesterStage(PipelineCase):
    hidden = {"mul": GOOD}

    def test_tests_are_written_before_the_agent_runs_and_stored_not_pushed(self):
        self.approve()
        pipeline = self.pipeline({"mul": [HONEST]})
        files_seen_by_the_agent = []
        run = pipeline.adapters["mock"].run

        def spy(workspace, **kwargs):
            files_seen_by_the_agent.extend(str(p.relative_to(workspace)) for p in Path(workspace).rglob("*"))
            return run(workspace, **kwargs)
        pipeline.adapters["mock"].run = spy
        self.assertEqual(pipeline.run(), WAITING)
        self.assertEqual(len(self.tester.calls), 1)
        self.assertEqual(self.store.hidden(self.task()["id"])["tests"], HIDDEN)
        self.assertNotIn("tests/test_acceptance_mul.py", files_seen_by_the_agent)
        branch = self.attempt()["branch"]
        self.assertEqual(self.remote_git("diff", "--name-only", "main", branch),
                         "src/calc.py\ntests/test_acceptance_mul.py")       # the accepted tests ship with the change
        self.assertEqual(self.remote_git("show", branch + ":tests/test_acceptance_mul.py"), HIDDEN["tests/test_acceptance_mul.py"].rstrip("\n"))
        self.assertNotIn("(4, 5), 21", self.remote_git("show", branch + ":tests/test_acceptance_mul.py"))  # not the canary
        self.assertEqual(list((self.home / "tester").iterdir()), [])

    def test_the_owner_can_have_the_tests_written_again_when_retrying(self):
        self.approve()
        pipeline = self.pipeline({"mul": [{"files": {"src/calc.py": HARDCODED}}, HONEST]})
        pipeline.run()
        task = self.task()
        self.assertEqual(task["state"], "BLOCKED")
        self.assertEqual(len(self.tester.calls), 1)
        self.assertEqual(self.store.retry(task["id"], new_tests=True)["how"], "queued")
        self.assertIsNone(self.store.hidden(task["id"]))
        self.assertEqual(pipeline.run(), WAITING)
        self.assertEqual(len(self.tester.calls), 2)                  # written again before the new attempt
        self.assertEqual(self.store.hidden(task["id"])["tests"], HIDDEN)
        self.assertEqual(self.attempt()["stage"], "PUBLISHED")

    def test_tests_stay_out_of_the_pull_request_when_the_policy_says_so(self):
        self.store.change_policy(self.project, {**self.policy, "acceptance": {"hidden_tests": True, "publish_tests": False}})
        self.approve()
        self.assertEqual(self.pipeline({"mul": [HONEST]}).run(), WAITING)
        self.assertEqual(self.remote_git("diff", "--name-only", "main", self.attempt()["branch"]), "src/calc.py")
        self.assertNotIn("added to this pull request", self.fake.pulls[1]["body"])

    def test_the_pushed_branch_passes_the_projects_own_test_command(self):
        self.approve()
        self.pipeline({"mul": [HONEST]}).run()
        checkout = self.root / "pushed"
        subprocess.run(["git", "clone", "-q", "--branch", self.attempt()["branch"], str(self.remote), str(checkout)],
                       check=True, timeout=60, stdin=subprocess.DEVNULL)
        result = subprocess.run(TEST_COMMAND, cwd=checkout, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_with_files_adds_and_replaces_even_where_a_directory_is_in_the_way(self):
        self.approve()
        pipeline = self.pipeline({"mul": [HONEST]})
        pipeline.run()
        repo = pipeline.repo(self.project)
        tree = repo.tree_of(self.attempt()["base_sha"])
        new = repo.entries(repo.with_files(tree, {"tests/x.py": "x\n", "src": "a file now\n"}))
        self.assertIn("tests/x.py", new)
        self.assertIn("src", new)
        self.assertNotIn("src/calc.py", new)
        self.assertIn("tests/test_calc.py", new)

    def test_the_tests_are_written_once_even_when_the_task_is_retried(self):
        self.approve(max_attempts=2)
        pipeline = self.pipeline({"mul": [{"files": {"src/calc.py": HARDCODED}}, HONEST]})
        self.assertEqual(pipeline.run(), WAITING)
        self.assertEqual(len(pipeline.adapters["mock"].calls), 2)
        self.assertEqual(len(self.tester.calls), 1)

    def test_a_failed_attempt_is_told_what_the_tests_check_but_not_their_values(self):
        self.approve(max_attempts=2)
        pipeline = self.pipeline({"mul": [{"files": {"src/calc.py": HARDCODED}}, HONEST]})
        pipeline.run()
        feedback = pipeline.adapters["mock"].feedback[1]
        self.assertIn("they check: multiplies two integers, including negative ones", feedback["reason"])
        self.assertEqual(feedback["test_output"], "")
        self.assertNotIn("mul(4, 5)", feedback["reason"])

    def test_the_next_attempt_gets_the_previous_change_as_a_diff(self):
        self.approve(max_attempts=2)
        pipeline = self.pipeline({"mul": [{"files": {"src/calc.py": HARDCODED}}, HONEST]})
        pipeline.run()
        diff = pipeline.adapters["mock"].feedback[1]["diff"]
        self.assertIn("+    if (a, b) == (2, 3):", diff)
        self.assertNotIn("test_acceptance_mul", diff)
        self.assertIsNone(pipeline.adapters["mock"].feedback[0])

    def test_the_pull_request_says_what_loopn_checked_and_what_the_tests_check_in_words(self):
        self.approve(max_attempts=2)
        pipeline = self.pipeline({"mul": [{"files": {"src/calc.py": HARDCODED}}, HONEST]})
        pipeline.run()
        body = self.fake.pulls[1]["body"]
        for text in ("### Loopn verification", "2 files: `src/calc.py`, `tests/test_acceptance_mul.py`",
                     "added to this pull request: `tests/test_acceptance_mul.py`", "Canary",
                     "Attempt | 2 of 2", "- multiplies two integers, including negative ones",
                     "The previous attempt was rejected: verification: acceptance tests failed"):
            self.assertIn(text, body)
        self.assertNotIn("(4, 5)", body)                     # the report names the file, not what it asserts
        self.assertNotIn("mul(4, 5)", body)

    def test_tests_that_pass_on_the_unmodified_repository_are_refused_and_the_tester_gets_one_retry(self):
        self.hidden = {"mul": [PASSES_ON_BASE, GOOD]}
        self.approve()
        self.assertEqual(self.pipeline({"mul": [HONEST]}).run(), WAITING)
        self.assertEqual(len(self.tester.calls), 2)
        self.assertIn("already pass on the base commit", self.tester.calls[1][1])
        self.assertEqual(self.store.hidden(self.task()["id"])["tests"], HIDDEN)

    def test_two_unusable_answers_block_the_task_without_running_the_agent(self):
        self.hidden = {"mul": PASSES_ON_BASE}
        self.approve()
        pipeline = self.pipeline({"mul": [HONEST]})
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.task()["state"], "BLOCKED")
        self.assertIn("could not write usable acceptance tests", self.attempt()["detail"])
        self.assertEqual(pipeline.adapters["mock"].calls, [])
        self.assertEqual(self.task()["attempts_used"], 0)       # the implementer's attempt was not spent
        self.assertIsNone(self.store.hidden(self.task()["id"]))

    def refused_then_accepted(self, bad, text):
        """The tester's first answer is `bad`; it must be refused for `text` and the retry (GOOD) accepted."""
        self.hidden = {"mul": [bad, GOOD]}
        self.approve()
        self.assertEqual(self.pipeline({"mul": [HONEST]}).run(), WAITING)
        self.assertEqual(len(self.tester.calls), 2)
        self.assertIn(text, self.tester.calls[1][1])

    def test_tests_that_fail_only_because_they_are_broken_are_refused(self):
        broken = {"tests/test_acceptance_mul.py": "def test(:\n"}
        self.refused_then_accepted({**GOOD, "tests": broken, "canary": {"tests/test_acceptance_mul.py": "def test(;\n"}},
                                   "fail against your reference solution")

    def test_tests_that_the_reference_solution_does_not_satisfy_are_refused(self):
        self.refused_then_accepted({**GOOD, "reference": [{"path": "src/calc.py", "old": "", "new": CALC}]},
                                   "fail against your reference solution")

    def test_the_retry_is_shown_the_test_output_and_the_reason_stays_one_line(self):
        wrong = {**GOOD, "reference": [{"path": "src/calc.py", "old": "", "new": CALC}]}
        self.hidden = {"mul": [wrong, wrong]}
        self.approve()
        pipeline = self.pipeline({"mul": [HONEST]})
        self.assertEqual(pipeline.run(), IDLE)
        feedback = self.tester.calls[1][1]
        reason, output = feedback.split("\nThe end of the test output:\n", 1)
        self.assertEqual(reason, "the tests fail against your reference solution (exit 1): they are wrong or it is")
        self.assertIn("test_acceptance_mul", output)                 # the tester learns which of its tests failed
        detail = self.attempt()["detail"]
        self.assertEqual(detail, "could not write usable acceptance tests: first answer: %s; second answer: %s"
                         % (reason, reason))
        self.assertNotIn("test_acceptance_mul", self.task()["reason"])  # nothing of the hidden tests in the reason
        notes = [json.loads(line)["x"] for line in pipeline.live_file("tests", self.task()["id"]).read_text().splitlines()
                 if json.loads(line)["k"] == "note"]
        refusals = [note for note in notes if note.startswith("Loopn refused this answer")]
        self.assertEqual(len(refusals), 2)
        self.assertIn("test_acceptance_mul", refusals[0])           # the owner's live view has the output too

    def test_a_canary_that_still_passes_against_the_reference_is_refused(self):
        path = "tests/test_acceptance_mul.py"
        harmless = HIDDEN[path].replace("import sys\n", "import sys  # canary\n")
        self.refused_then_accepted({**GOOD, "canary": {path: harmless}}, "canary still passes")

    def test_a_reference_edit_that_does_not_apply_is_refused(self):
        edit = {"path": "src/calc.py", "old": "no such text", "new": "x"}
        self.refused_then_accepted({**GOOD, "reference": [edit]}, "does not apply")

    def test_a_policy_that_requires_tests_without_a_tester_blocks_the_task(self):
        self.approve()
        pipeline = self.pipeline({"mul": [HONEST]})
        pipeline.tester = None
        self.assertEqual(pipeline.run(), IDLE)
        self.assertEqual(self.task()["state"], "BLOCKED")
        self.assertIn("no tester is configured", self.attempt()["detail"])
        self.assertEqual(pipeline.adapters["mock"].calls, [])

    def test_a_task_that_somehow_has_no_tests_is_not_verified_without_them(self):
        self.approve()
        pipeline = self.pipeline({"mul": [HONEST]})
        pipeline.tester.write = lambda *a, **k: (self.store.set_hidden(self.task()["id"], HIDDEN, CANARY) or
                                                  GOOD)
        original = self.store.hidden
        calls = []

        def vanishing(task_id):          # present when the tester stage looks, gone by verification
            calls.append(task_id)
            return None if len(calls) > 1 else original(task_id)
        self.store.hidden = vanishing
        self.assertEqual(pipeline.run(), IDLE)
        self.assertIn("required but missing", self.attempt()["detail"])
        self.assertEqual(self.fake.created(), 0)


class WithoutTests(PipelineCase):
    def test_a_policy_without_hidden_tests_never_calls_a_tester(self):
        self.approve()
        pipeline = self.pipeline({"mul": [HONEST]})
        self.assertEqual(pipeline.run(), WAITING)
        self.assertIsNone(self.tester)
        self.assertIsNone(self.store.hidden(self.task()["id"]))
        self.assertNotIn("Acceptance tests", self.fake.pulls[1]["body"])
        self.assertIn("### Loopn verification", self.fake.pulls[1]["body"])


class Checks(unittest.TestCase):
    def check(self, hidden, existing=()):
        check_hidden(hidden, set(existing), SETTINGS)

    def refused(self, hidden, text, existing=()):
        with self.assertRaises(ValueError) as caught:
            self.check(hidden, existing)
        self.assertIn(text, str(caught.exception))

    def test_a_good_answer_passes(self):
        self.check(GOOD)

    def test_a_reference_with_too_many_edits_is_told_how_many_it_had(self):
        many = [{"path": "src/f%d.py" % n, "old": "", "new": "x = %d\n" % n} for n in range(12)]
        self.refused({**GOOD, "reference": many}, "1 to 10 edits (yours had 12 edits); replacing a whole file is one edit")
        self.refused({**GOOD, "reference": []}, "(yours had 0 edits)")
        self.refused({**GOOD, "reference": None}, "(yours had no list of edits)")

    def test_tests_must_be_inside_the_allowed_paths(self):
        self.refused({**GOOD, "tests": {"src/test_x.py": "x\n"}, "canary": {"src/test_x.py": "y\n"}}, "outside")

    def test_tests_must_not_overwrite_existing_files(self):
        self.refused(GOOD, "already exists", existing=["tests/test_acceptance_mul.py"])
        self.refused(GOOD, "already exists", existing=["tests/test_acceptance_mul.py/inner.py"])

    def test_the_canary_must_be_a_copy_of_a_test_file_with_exactly_one_changed_line(self):
        path = "tests/test_acceptance_mul.py"
        text = HIDDEN[path]
        self.refused({**GOOD, "canary": {"tests/other.py": text}}, "copy of one of the test files")
        self.refused({**GOOD, "canary": {path: text}}, "exactly one line")
        self.refused({**GOOD, "canary": {path: text.replace("20", "21").replace("-21", "-22")}}, "exactly one line")
        self.refused({**GOOD, "canary": {path: text + "\n# more\n"}}, "exactly one line")
        self.refused({**GOOD, "canary": {path: text, "tests/b.py": text}}, "exactly one canary")

    def test_the_reference_solution_must_stay_away_from_the_test_paths_and_the_git_directory(self):
        for path in ("tests/test_acceptance_mul.py", ".git/config", "../x.py"):
            edit = {"path": path, "old": "", "new": "x"}
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    self.check({**GOOD, "reference": [edit]})
        with self.assertRaises(ValueError):
            self.check({**GOOD, "reference": []})
        with self.assertRaises(ValueError):
            self.check({**GOOD, "reference": [{"path": "src/calc.py", "old": ""}]})

    def test_a_test_file_with_a_secret_is_refused(self):
        path = "tests/test_acceptance_mul.py"
        leaky = HIDDEN[path] + '\nKEY = "ghp_' + "c" * 36 + '"\n'
        self.refused({**GOOD, "tests": {path: leaky}, "canary": {path: leaky.replace("20", "21")}}, "secret")

    def test_there_must_be_a_description_in_words(self):
        self.refused({**GOOD, "behaviors": []}, "in words")

    def test_the_number_of_files_is_limited(self):
        many = {"tests/t%d.py" % i: "x%d\n" % i for i in range(6)}
        self.refused({"tests": many, "canary": {"tests/t0.py": "y\n"}, "behaviors": ["x"]}, "too many")

    def test_policy_settings_are_validated(self):
        base = {"remote": "r", "base": "main", "test_command": TEST_COMMAND}
        self.assertFalse(validate_policy(base)["acceptance"]["hidden_tests"])
        self.assertTrue(validate_policy({**base, "acceptance": {"hidden_tests": True}})["acceptance"]["hidden_tests"])
        for bad in ({"hidden_tests": "yes"}, {"paths": []}, {"max_files": 0}, {"other": 1}):
            with self.assertRaises(InvalidPolicy):
                validate_policy({**base, "acceptance": bad})


if __name__ == "__main__":
    unittest.main()


class Answers(unittest.TestCase):
    """What is wrong with a tester's file lists is said precisely, so the owner and the retry can act on it."""

    def refused(self, answer):
        adapter = types.SimpleNamespace(name="stub", structured=lambda *args, **kwargs: answer)
        with self.assertRaises(ValueError) as caught:
            AgentTester(adapter).write("mul", "add mul(a, b)", Path("."), {"test_command": ["true"]})
        return str(caught.exception)

    def answer(self, **changes):
        files = [{"path": "tests/test_a.py", "content": "x"}]
        return {"tests": files, "canary": files, "behaviors": ["b"], "reference": [], **changes}

    def test_a_file_listed_twice_is_named(self):
        twice = [{"path": "tests/test_a.py", "content": "x"}, {"path": "tests/test_a.py", "content": "y"}]
        self.assertEqual(self.refused(self.answer(tests=twice)),
                         '"tests" lists tests/test_a.py twice; give each file once')

    def test_an_entry_without_a_path_is_numbered(self):
        self.assertEqual(self.refused(self.answer(canary=[{"path": "", "content": "x"}])),
                         '"canary" entry 1 has no file path')
        self.assertEqual(self.refused(self.answer(tests=[{"path": "tests/test_a.py", "content": "x"}, "x"])),
                         '"tests" entry 2 has no file path')

    def test_a_list_that_is_not_a_list_is_named(self):
        self.assertEqual(self.refused(self.answer(tests={"tests/test_a.py": "x"})),
                         '"tests" must be a list of files')
