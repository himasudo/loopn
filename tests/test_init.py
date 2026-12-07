"""`loopn init`: a configuration written from what a checkout says, and what it does when the checkout says too little."""
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from loopn import scaffold
from loopn.cli import load_config
from loopn.store import validate_policy
from support import REPO_ROOT

# The workflow of this repository, and the check runs GitHub reported for it on a pull request's head commit
# (`gh api repos/himasudo/loopn/commits/<sha>/check-runs`): the job `tests` over a matrix of two Python versions.
THIS_REPOSITORY_WORKFLOW = (REPO_ROOT / ".github" / "workflows" / "tests.yml").read_text()
WHAT_GITHUB_REPORTED = ["tests (3.11)", "tests (3.13)"]

SIMPLE = """name: ci
on: pull_request
jobs:
  lint:
    runs-on: ubuntu-24.04
    steps:
      - run: echo lint
  unit:
    name: Unit tests
    runs-on: ubuntu-24.04
    steps:
      - run: echo unit
"""


def workflow(on="pull_request", jobs=None):
    return "name: w\non: %s\njobs:\n%s" % (on, jobs if jobs is not None else "  a:\n    runs-on: x\n    steps:\n      - run: y\n")


def make_checkout(root, files=None, remote="https://github.com/acme/calc.git", branch="main"):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", branch, str(root)], check=True)
    for name, text in (files if files is not None else {"src/calc.py": "x = 1\n", "tests/test_calc.py": "import unittest\n"}).items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q",
                    "--allow-empty", "-m", "seed"], check=True)
    if remote:
        subprocess.run(["git", "-C", str(root), "remote", "add", "origin", remote], check=True)
    return root


def tree(root, files):
    root = Path(root)
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


class Remote(unittest.TestCase):
    def test_every_usual_spelling_of_a_github_address_gives_the_same_answer(self):
        want = ("acme", "calc", "https://github.com/acme/calc.git")
        for url in ("https://github.com/acme/calc.git", "https://github.com/acme/calc", "https://github.com/acme/calc/",
                    "http://github.com/acme/calc.git", "git@github.com:acme/calc.git", "github.com:acme/calc",
                    "ssh://git@github.com/acme/calc.git", "ssh://git@github.com:22/acme/calc.git",
                    "git://github.com/acme/calc.git", "  https://github.com/acme/calc.git\n",
                    "https://GitHub.com/acme/calc.git"):
            self.assertEqual(scaffold.parse_remote(url), want, url)

    def test_names_keep_the_letters_they_were_written_with_and_may_hold_dots_and_dashes(self):
        self.assertEqual(scaffold.parse_remote("git@github.com:Some-Org/my.repo_2.git")[:2], ("Some-Org", "my.repo_2"))

    def test_credentials_in_an_address_are_not_carried_into_the_result(self):
        url = "https://someone:s3cret-token@github.com/acme/calc.git"
        self.assertEqual(scaffold.parse_remote(url), ("acme", "calc", "https://github.com/acme/calc.git"))
        self.assertNotIn("s3cret", repr(scaffold.parse_remote(url)))
        self.assertTrue(scaffold.has_credentials(url))
        self.assertTrue(scaffold.has_credentials("https://ghp_abc@github.com/acme/calc.git"))
        self.assertFalse(scaffold.has_credentials("https://github.com/acme/calc.git"))
        self.assertFalse(scaffold.has_credentials("git@github.com:acme/calc.git"))     # `git` is not a secret

    def test_an_address_that_is_not_a_plain_github_repository_is_refused(self):
        for url in (None, "", 7, "   ", "https://gitlab.com/acme/calc.git", "git@gitlab.com:acme/calc.git",
                    "https://github.com.evil.example/acme/calc.git", "https://evil.example/github.com/acme/calc.git",
                    "https://github.com@evil.example/acme/calc.git", "https://github.com/acme", "https://github.com/acme/calc/x",
                    "https://github.com/", "ftp://github.com/acme/calc.git", "file:///github.com/acme/calc",
                    "/srv/git/calc.git", "../calc", "github.com:/acme/calc.git", "https://github.com/../calc",
                    "https://github.com/acme/..", "https://github.com/-acme/calc", "https://github.com/acme/ca lc",
                    "https://github.com/acme/calc\\x", "https://[::1/acme/calc"):
            self.assertIsNone(scaffold.parse_remote(url), url)

    def test_whatever_it_is_given_it_answers_or_refuses_and_never_raises(self):
        rng = random.Random(7)
        pieces = ["https://", "git@", "github.com", ":", "/", "acme", "calc", ".git", "@", "..", " ", "\n", "[", "]",
                  "%", "?", "#", "ssh://", "x", "\u0000", "é"]
        for _ in range(2000):
            url = "".join(rng.choice(pieces) for _ in range(rng.randint(0, 9)))
            found = scaffold.parse_remote(url)
            self.assertTrue(found is None or found[2] == "https://github.com/%s/%s.git" % found[:2], url)
            scaffold.has_credentials(url)


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-init-")
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def test_origins_default_branch_wins(self):
        bare = self.root / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "trunk", str(bare)], check=True)
        seed = make_checkout(self.root / "seed", branch="trunk", remote=None)
        subprocess.run(["git", "-C", str(seed), "push", "-q", str(bare), "trunk"], check=True, stderr=subprocess.DEVNULL)
        subprocess.run(["git", "clone", "-q", str(bare), str(self.root / "clone")], check=True)
        subprocess.run(["git", "-C", str(self.root / "clone"), "checkout", "-q", "-b", "feature"], check=True)
        self.assertEqual(scaffold.base_branch(self.root / "clone"), ("trunk", "origin/HEAD"))

    def test_without_origins_head_it_is_the_branch_that_is_checked_out(self):
        checkout = make_checkout(self.root / "co", branch="develop")
        self.assertEqual(scaffold.base_branch(checkout), ("develop", "the checked-out branch"))

    def test_with_nothing_to_go_on_it_is_main_and_says_it_is_a_default(self):
        checkout = make_checkout(self.root / "co")
        subprocess.run(["git", "-C", str(checkout), "checkout", "-q", "--detach"], check=True)
        branch, how = scaffold.base_branch(checkout)
        self.assertEqual(branch, "main")
        self.assertIn("default", how)
        self.assertEqual(scaffold.base_branch(self.root / "not-a-repository")[0], "main")


class Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-init-")
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def found(self, files):
        root = self.root / "t"
        shutil.rmtree(root, ignore_errors=True)                  # one tree per case
        return scaffold.detect_tests(tree(root, files))

    def test_each_convention_gives_its_command(self):
        cases = [
            ({"Makefile": "build:\n\tcc x.c\n\ntest: build\n\t./a.out\n"}, ["make", "test"]),
            ({"package.json": json.dumps({"scripts": {"test": "jest"}})}, ["npm", "test", "--silent"]),
            ({"pytest.ini": "[pytest]\n"}, ["python3", "-m", "pytest", "-q"]),
            ({"pyproject.toml": "[tool.pytest.ini_options]\naddopts = '-q'\n"}, ["python3", "-m", "pytest", "-q"]),
            ({"tox.ini": "[pytest]\n"}, ["python3", "-m", "pytest", "-q"]),
            ({"setup.cfg": "[tool:pytest]\n"}, ["python3", "-m", "pytest", "-q"]),
            ({"tests/test_calc.py": "pass\n"}, ["python3", "-m", "unittest", "discover", "-s", "tests", "-q"]),
            ({"test/calc_test.py": "pass\n"}, ["python3", "-m", "unittest", "discover", "-s", "test", "-q"]),
            ({"go.mod": "module x\n"}, ["go", "test", "./..."]),
            ({"Cargo.toml": "[package]\n"}, ["cargo", "test", "--quiet"]),
        ]
        for files, command in cases:
            with self.subTest(files=list(files)):
                found = self.found(files)
                self.assertIsNotNone(found)
                self.assertEqual(found[0], command)
                self.assertTrue(found[1])

    def test_what_names_no_command_gives_none(self):
        for files in ({}, {"README.md": "hi\n"}, {"Makefile": "build:\n\tcc x.c\n"},
                      {"package.json": json.dumps({"scripts": {"test": 'echo "Error: no test specified" && exit 1'}})},
                      {"package.json": "{ not json"}, {"package.json": "[1, 2]"}, {"package.json": json.dumps({"scripts": []})},
                      {"pyproject.toml": "[project]\nname = 'x'\n"}, {"tests/notes.txt": "x\n"}, {"tests/helper.py": "x = 1\n"}):
            with self.subTest(files=files):
                self.assertIsNone(self.found(files))

    def test_a_command_a_repository_declares_comes_before_a_conventional_one(self):
        found = self.found({"Makefile": "test:\n\tpytest\n", "pytest.ini": "[pytest]\n", "tests/test_a.py": "pass\n"})
        self.assertEqual(found[0], ["make", "test"])
        found = self.found({"pytest.ini": "[pytest]\n", "tests/test_a.py": "pass\n", "go.mod": "module x\n"})
        self.assertEqual(found[0], ["python3", "-m", "pytest", "-q"])

    def test_a_test_target_has_to_be_a_target(self):
        self.assertIsNone(self.found({"Makefile": "# test: nothing\nbuild:\n\techo test: not a target\n"}))


class Protected(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-init-")
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def test_the_defaults_are_repeated_because_a_list_replaces_them(self):
        self.assertEqual(scaffold.detect_protected(self.root, ["x"]), [".github/**", ".gitmodules", ".gitattributes"])
        from loopn.store import POLICY_DEFAULTS
        for path in POLICY_DEFAULTS["protected"]:
            self.assertIn(path, scaffold.detect_protected(self.root, ["x"]))

    def test_test_directories_and_the_files_that_decide_how_tests_run_are_added_when_they_exist(self):
        tree(self.root, {"tests/a.py": "", "test/b.py": "", "conftest.py": "", "pytest.ini": "", "src/x.py": "", "Makefile": ""})
        self.assertEqual(scaffold.detect_protected(self.root, ["python3", "-m", "pytest"]),
                         [".github/**", ".gitmodules", ".gitattributes", "tests/**", "test/**", "conftest.py", "pytest.ini"])
        self.assertIn("Makefile", scaffold.detect_protected(self.root, ["make", "test"]))
        self.assertNotIn("Makefile", scaffold.detect_protected(self.root, ["python3", "-m", "pytest"]))


class Workflows(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-init-")
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def checks(self, **files):
        """detect_checks over a tree with these workflow files (name -> text)."""
        folder = self.root / ".github" / "workflows"
        if folder.exists():
            for entry in folder.iterdir():
                entry.unlink()
        folder.mkdir(parents=True, exist_ok=True)
        for name, text in files.items():
            (folder / name.replace("_", ".")).write_text(text)
        return scaffold.detect_checks(self.root)

    def test_this_repositorys_workflow_gives_the_names_github_reported_for_it(self):
        names, notes = self.checks(tests_yml=THIS_REPOSITORY_WORKFLOW)
        self.assertEqual(names, WHAT_GITHUB_REPORTED)
        self.assertEqual(notes, [])

    def test_a_job_is_named_by_its_name_when_it_has_one_and_by_its_id_when_it_does_not(self):
        self.assertEqual(self.checks(ci_yml=SIMPLE)[0], ["lint", "Unit tests"])

    def test_the_event_can_be_written_in_any_of_the_forms_yaml_allows(self):
        for on in ("pull_request", "[push, pull_request]", '"pull_request"', "\n  push:\n    branches: [main]\n  pull_request:\n",
                   "\n  pull_request:\n    branches:\n      - main\n", "\n  - push\n  - pull_request\n",
                   "{ pull_request: { branches: [main] } }", "\n  pull_request: # on every one\n"):
            with self.subTest(on=on):
                names, notes = self.checks(w_yml=workflow(on) if not on.startswith("\n  - ") else
                                           "name: w\non:\n- push\n- pull_request\njobs:\n  a:\n    runs-on: x\n")
                self.assertEqual(names, ["a"], notes)

    def test_a_workflow_that_does_not_run_on_pull_requests_contributes_nothing_and_says_so(self):
        for on in ("push", "[push, workflow_dispatch]", "\n  push:\n    branches: [main]\n", "pull_request_target",
                   "\n  schedule:\n    - cron: '0 0 * * *'\n", "workflow_call", "\n  push:\n    tags: [pull_request_x]\n"):
            with self.subTest(on=on):
                names, notes = self.checks(w_yml=workflow(on))
                self.assertEqual(names, [])
                self.assertEqual(len(notes), 1)
                self.assertIn("does not run on pull requests", notes[0])

    def test_jobs_whose_check_name_cannot_be_told_are_left_out_one_by_one_with_the_reason(self):
        text = workflow(jobs="""  plain:
    runs-on: x
  conditional:
    if: github.event.pull_request.draft == false
    runs-on: x
  reusable:
    uses: ./.github/workflows/other.yml
  expression:
    name: build on ${{ matrix.os }}
    runs-on: x
  indirect:
    strategy:
      matrix: ${{ fromJson(needs.plan.outputs.matrix) }}
    runs-on: x
  extra:
    strategy:
      matrix:
        os: [a, b]
        include:
          - os: c
    runs-on: x
""")
        names, notes = self.checks(w_yml=text)
        self.assertEqual(names, ["plain"])
        joined = "\n".join(notes)
        for job, reason in (("conditional", "a job that is skipped counts as a failure"), ("reusable", "reusable workflow"),
                            ("expression", "its name is not plain text"), ("indirect", "written inline or as an expression"),
                            ("extra", "`include`")):
            self.assertIn("job %s is left out because" % job, joined)
            self.assertIn(reason, joined)

    def test_a_matrix_is_expanded_the_way_github_names_the_runs(self):
        def names(matrix, name=None):
            jobs = "  build:\n%s    strategy:\n      matrix:\n%s    runs-on: x\n" % (
                "    name: %s\n" % name if name else "", matrix)
            return self.checks(w_yml=workflow(jobs=jobs))[0]
        self.assertEqual(names("        python: ['3.11', \"3.13\"]\n"), ["build (3.11)", "build (3.13)"])
        self.assertEqual(names("        python:\n          - '3.11'\n          - '3.13'\n"), ["build (3.11)", "build (3.13)"])
        self.assertEqual(names("        python:\n        - '3.11'\n        - '3.13'\n"), ["build (3.11)", "build (3.13)"])
        self.assertEqual(names("        os: [ubuntu-24.04, macos-14]\n        python: ['3.11', '3.13']\n"),
                         ["build (ubuntu-24.04, 3.11)", "build (ubuntu-24.04, 3.13)", "build (macos-14, 3.11)", "build (macos-14, 3.13)"])
        self.assertEqual(names("        node: [18, 20]\n"), ["build (18)", "build (20)"])
        self.assertEqual(names("        python: [3.11, 3.12]\n"), ["build (3.11)", "build (3.12)"])
        self.assertEqual(names("        python: ['3.11']\n", name="Tests"), ["Tests (3.11)"])

    def test_a_value_yaml_would_rewrite_is_not_guessed(self):
        for values in ("[3.10, 3.11]", "[3.0]", "[3.10]", "[on, off]", "[010]", "[1e3]", "[0x1F]", "[3.11.2]", "[.5]", "[+1]"):
            jobs = "  build:\n    strategy:\n      matrix:\n        python: %s\n    runs-on: x\n" % values
            names, notes = self.checks(w_yml=workflow(jobs=jobs))
            self.assertEqual(names, [], values)
            self.assertIn("cannot be told as GitHub shows it", notes[0])

    def test_a_matrix_with_too_many_combinations_is_left_out(self):
        values = "[%s]" % ", ".join("'%d'" % n for n in range(8))
        jobs = "  build:\n    strategy:\n      matrix:\n        a: %s\n        b: %s\n    runs-on: x\n" % (values, values)
        names, notes = self.checks(w_yml=workflow(jobs=jobs))
        self.assertEqual(names, [])
        self.assertIn("more than 50 combinations", notes[0])

    def test_a_path_filter_is_noted_because_a_merge_would_wait_for_a_check_that_never_comes(self):
        names, notes = self.checks(w_yml=workflow("\n  pull_request:\n    paths:\n      - 'src/**'\n"))
        self.assertEqual(names, ["a"])
        self.assertEqual(len(notes), 1)
        self.assertIn("runs only for some paths", notes[0])
        names, notes = self.checks(w_yml=workflow("\n  pull_request:\n    paths-ignore: ['docs/**']\n"))
        self.assertIn("runs only for some paths", notes[0])

    def test_several_workflows_are_read_in_name_order_and_a_name_is_listed_once(self):
        names, _ = self.checks(b_yml=workflow(jobs="  tests:\n    runs-on: x\n  lint:\n    runs-on: x\n"),
                               a_yml=workflow(jobs="  build:\n    runs-on: x\n  tests:\n    runs-on: x\n"))
        self.assertEqual(names, ["build", "tests", "lint"])

    def test_yaml_and_yml_are_read_and_nothing_else_is(self):
        folder = self.root / ".github" / "workflows"
        folder.mkdir(parents=True)
        (folder / "a.yaml").write_text(workflow(jobs="  from-yaml:\n    runs-on: x\n"))
        (folder / "b.yml").write_text(workflow(jobs="  from-yml:\n    runs-on: x\n"))
        (folder / "c.txt").write_text(workflow(jobs="  from-txt:\n    runs-on: x\n"))
        (folder / "d.yml.bak").write_text(workflow(jobs="  from-bak:\n    runs-on: x\n"))
        self.assertEqual(scaffold.detect_checks(self.root)[0], ["from-yaml", "from-yml"])

    def test_a_symlinked_workflow_is_not_followed(self):
        outside = self.root / "outside.yml"
        outside.write_text(workflow(jobs="  linked:\n    runs-on: x\n"))
        folder = self.root / ".github" / "workflows"
        folder.mkdir(parents=True)
        (folder / "link.yml").symlink_to(outside)
        names, notes = scaffold.detect_checks(self.root)
        self.assertEqual(names, [])
        self.assertIn("link.yml: not understood", notes[0])

    def test_no_workflows_at_all_is_said(self):
        names, notes = scaffold.detect_checks(self.root)
        self.assertEqual(names, [])
        self.assertIn("no .github/workflows directory", notes[0])

    def test_windows_line_endings_comments_and_a_document_start_are_read(self):
        text = ("---\r\n# a comment\r\nname: w # trailing\r\non: [push, pull_request] # both\r\njobs:\r\n"
                "  a: # first\r\n    runs-on: x\r\n    name: \"Quoted # not a comment\"\r\n")
        self.assertEqual(self.checks(w_yml=text)[0], ["Quoted # not a comment"])

    def test_a_hash_is_a_comment_only_after_a_space_and_outside_quotes(self):
        text = ("name: w\non: pull_request\njobs:\n  a:\n    name: C# build\n    runs-on: x\n"
                "  b:\n    name: 'it''s # not' # but this is\n    runs-on: x\n"
                "  c:\n    name: \"say \\\" # still\\\" please\" # comment\n    runs-on: x\n")
        self.assertEqual(self.checks(w_yml=text)[0], ["C# build", "it's # not", 'say " # still" please'])

    def test_a_double_quoted_name_is_read_with_the_escapes_YAML_gives_it(self):
        text = ("name: w\non: pull_request\njobs:\n  a:\n    name: \"back\\\\slash\"\n    runs-on: x\n"
                "  b:\n    name: \"a\\/b\"\n    runs-on: x\n")
        self.assertEqual(self.checks(w_yml=text)[0], ["back\\slash", "a/b"])

    def test_an_escape_in_a_quoted_name_that_is_not_understood_leaves_the_job_out(self):
        text = 'name: w\non: pull_request\njobs:\n  a:\n    name: "caf\\u00e9"\n    runs-on: x\n  b:\n    name: "tab\\there"\n    runs-on: x\n'
        names, notes = self.checks(w_yml=text)
        self.assertEqual(names, [])
        self.assertEqual(len(notes), 2)
        self.assertIn("an escape that is not understood", notes[0])

    def test_text_that_is_not_a_workflow_is_not_understood_and_is_said(self):
        for text in ("", "just words\n", "on: pull_request\n", "jobs:\n  a:\n    runs-on: x\n", "\tjobs:\n\t\ta:\n",
                     "name: w\non: pull_request\njobs:\n\ta:\n\t\truns-on: x\n", "\x00\x01\x02", "{{{{", "- a\n- b\n"):
            with self.subTest(text=text):
                names, notes = self.checks(w_yml=text)
                self.assertEqual(names, [])
                self.assertEqual(len(notes), 1)
                self.assertIn("not understood", notes[0])

    def test_a_file_that_is_not_text_is_not_understood(self):
        folder = self.root / ".github" / "workflows"
        folder.mkdir(parents=True)
        (folder / "bin.yml").write_bytes(bytes(range(256)) * 20)
        names, notes = scaffold.detect_checks(self.root)
        self.assertEqual(names, [])
        self.assertIn("not understood", notes[0])

    def test_a_job_with_nothing_inside_has_no_name_to_give(self):
        text = "name: w\non: pull_request\njobs:\n  empty:\n  inline: {runs-on: x}\n  fine:\n    runs-on: x\n"
        names, notes = self.checks(w_yml=text)
        self.assertEqual(names, ["fine"])
        self.assertEqual(len(notes), 2)

    def test_whatever_the_text_is_it_is_read_or_not_understood_and_never_raises(self):
        rng = random.Random(11)
        pieces = ["on:", "jobs:", "  tests:", "    name: x", "    strategy:", "      matrix:", "        python: [3.11, 3.13]",
                  "        include:", "- a", "  - b", "\t", "pull_request", "{", "}", "[", "]", '"', "'", "#", "${{ x }}", ":",
                  "---", "    uses: a/b", "    if: true", "    runs-on: x", "\r", "\x00", "é", "  ", "        os:", "          - ubuntu"]
        for _ in range(3000):
            text = rng.choice(["\n", " ", "\r\n"]).join(rng.choice(pieces) for _ in range(rng.randint(0, 40)))
            found = scaffold.read_workflow(text)
            if found is not None:
                on_pull_request, filters, jobs = found
                for job in jobs:
                    if not job.why_not:
                        self.assertTrue(all(isinstance(name, str) and name for name in job.check_names()), text)
        self.assertIsNone(scaffold.read_workflow(None))


class Strings(unittest.TestCase):
    def test_every_ascii_character_and_some_others_survive_a_round_trip_through_toml(self):
        samples = [chr(n) for n in range(0x80)] + ["é", "日本", "\u2028", "\U0001F600", 'a "quoted" \\ name', "tab\there", "x\ny\r\nz"]
        for text in samples + ["".join(samples)]:
            self.assertEqual(tomllib.loads("x = " + scaffold.toml_string(text))["x"], text, repr(text))
        self.assertEqual(tomllib.loads("x = " + scaffold.toml_list(["a", 'b"c', "d\\e"]))["x"], ["a", 'b"c', "d\\e"])


class Build(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-init-")
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.checkout = make_checkout(self.root / "co", {"src/calc.py": "x\n", "tests/test_calc.py": "y\n",
                                                         ".github/workflows/tests.yml": THIS_REPOSITORY_WORKFLOW})
        subprocess.run(["git", "-C", str(self.checkout), "config", "user.name", "Somebody Else"], check=True)

    def findings(self, **overrides):
        return scaffold.inspect(self.checkout, **overrides)

    def test_the_findings_come_from_the_checkout(self):
        found = self.findings()
        self.assertEqual((found.repository, found.remote, found.remote_how), ("acme/calc", "https://github.com/acme/calc.git", "origin"))
        self.assertEqual((found.base, found.base_how), ("main", "the checked-out branch"))
        self.assertEqual(found.test_command, ["python3", "-m", "unittest", "discover", "-s", "tests", "-q"])
        self.assertEqual(found.checks, WHAT_GITHUB_REPORTED)
        self.assertEqual(found.protected, [".github/**", ".gitmodules", ".gitattributes", "tests/**"])
        self.assertEqual(found.author, "Loopn")                                # not whatever the user's git is set to

    def test_the_text_is_valid_toml_that_the_real_loader_and_policy_rules_accept(self):
        with mock.patch("loopn.scaffold.shutil.which", return_value="/home/me/.local/bin/claude"):
            config = scaffold.build(self.findings())
        text = scaffold.render(config)
        data = tomllib.loads(text)
        self.assertEqual(data, {
            "project": {"name": "calc", "repository": "acme/calc"},
            "policy": {"remote": "https://github.com/acme/calc.git", "base": "main",
                       "test_command": ["python3", "-m", "unittest", "discover", "-s", "tests", "-q"],
                       "protected": [".github/**", ".gitmodules", ".gitattributes", "tests/**"],
                       "required_checks": WHAT_GITHUB_REPORTED,
                       "author": {"name": "Loopn", "email": ""},
                       "autonomy": {"level": "autonomous", "paths": ["**"], "max_tasks": 3, "max_attempts": 2},
                       "acceptance": {"hidden_tests": True}},
            "agents": {"claude": {"binary": "/home/me/.local/bin/claude"}},
            "routing": {"order": ["claude"]}, "planner": {"agents": ["claude"]}, "tester": {"agents": ["claude"]}})
        validate_policy(data["policy"])
        path = self.root / "loopn.toml"
        path.write_text(text)
        loaded = load_config(path)
        self.assertEqual(loaded["policy"], data["policy"])

    def test_two_agents_in_order_and_the_other_choices_are_written_as_given(self):
        with mock.patch("loopn.scaffold.shutil.which", return_value=None):
            config = scaffold.build(self.findings(), agents=["codex", "claude"], autonomy="supervised",
                                    hidden_tests=False, parallel=3, author="Ann \"Q\" O'Neil \\ Jr.")
        data = tomllib.loads(scaffold.render(config))
        self.assertEqual(data["agents"], {"codex": {}, "claude": {}})
        self.assertEqual((data["routing"]["order"], data["planner"]["agents"], data["tester"]["agents"]),
                         (["codex", "claude"],) * 3)
        self.assertEqual(data["policy"]["autonomy"]["level"], "supervised")
        self.assertIs(data["policy"]["acceptance"]["hidden_tests"], False)
        self.assertEqual(data["parallel"], 3)
        self.assertEqual(data["policy"]["author"], {"name": "Ann \"Q\" O'Neil \\ Jr.", "email": ""})

    def test_the_claude_binary_is_recorded_only_when_it_was_found(self):
        with mock.patch("loopn.scaffold.shutil.which", return_value="/usr/local/bin/claude") as which:
            self.assertEqual(scaffold.build(self.findings())["agents"], {"claude": {"binary": "/usr/local/bin/claude"}})
            which.assert_called_with("claude")
        with mock.patch("loopn.scaffold.shutil.which", return_value=None):
            self.assertEqual(scaffold.build(self.findings())["agents"], {"claude": {}})
            self.assertEqual(scaffold.build(self.findings(), agents=["codex"])["agents"], {"codex": {}})

    def test_choices_that_would_not_be_accepted_are_refused_before_anything_is_written(self):
        for kwargs, words in (({"agents": []}, "--agent"), ({"agents": ["gemini"]}, "--agent"),
                              ({"agents": ["claude", "claude"]}, "--agent"), ({"autonomy": "reckless"}, "--autonomy"),
                              ({"parallel": 0}, "--parallel"), ({"parallel": 9}, "--parallel"), ({"parallel": "2"}, "--parallel"),
                              ({"author": "  "}, "--author"), ({"author": "a<b"}, "--author"), ({"author": "two\nlines"}, "--author")):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(scaffold.Problem) as caught:
                    scaffold.build(self.findings(), **kwargs)
                self.assertIn(words, str(caught.exception))

    def test_overrides_replace_what_is_detected(self):
        found = self.findings(repository="other/thing", base="develop", test_command=["make", "check"], checks=["only"])
        self.assertEqual((found.repository, found.remote, found.base, found.test_command, found.checks),
                         ("other/thing", "https://github.com/other/thing.git", "develop", ["make", "check"], ["only"]))
        self.assertEqual((found.remote_how, found.base_how, found.test_how, found.checks_how),
                         ("--repository", "--base", "--test-command", "--required-check"))

    def test_what_the_checkout_cannot_say_is_asked_for_by_flag_name(self):
        with self.assertRaises(scaffold.Problem) as caught:
            scaffold.inspect(self.root / "nowhere")
        self.assertIn("not a directory", str(caught.exception))
        plain = self.root / "plain"
        plain.mkdir()
        with self.assertRaises(scaffold.Problem) as caught:
            scaffold.inspect(plain)
        self.assertIn("not inside a Git checkout", str(caught.exception))
        bare = make_checkout(self.root / "bare", remote=None)
        with self.assertRaises(scaffold.Problem) as caught:
            scaffold.inspect(bare)
        self.assertIn("--repository", str(caught.exception))
        foreign = make_checkout(self.root / "foreign", remote="https://gitlab.com/acme/calc.git")
        with self.assertRaises(scaffold.Problem) as caught:
            scaffold.inspect(foreign)
        self.assertIn("--repository", str(caught.exception))
        untested = make_checkout(self.root / "untested", {"README.md": "x\n"})
        with self.assertRaises(scaffold.Problem) as caught:
            scaffold.inspect(untested)
        self.assertIn("--test-command", str(caught.exception))
        for bad in ("calc", "acme/calc/extra", "https://github.com/acme/calc", "-x/y", "a b/c"):
            with self.assertRaises(scaffold.Problem, msg=bad):
                scaffold.inspect(self.checkout, repository=bad)

    def test_a_subdirectory_of_a_checkout_is_the_checkout(self):
        self.assertEqual(scaffold.inspect(self.checkout / "src").root.resolve(), self.checkout.resolve())

    def test_a_secret_in_origins_address_is_neither_written_nor_printed(self):
        subprocess.run(["git", "-C", str(self.checkout), "remote", "set-url", "origin",
                        "https://octocat:s3cret-token@github.com/acme/calc.git"], check=True)
        found = self.findings()
        config = scaffold.build(found)
        everything = scaffold.render(config) + "\n".join(scaffold.describe(found, config, "loopn.toml"))
        self.assertNotIn("s3cret", everything)
        self.assertNotIn("octocat", everything)
        self.assertTrue(any("user name or password" in note for note in found.notes))
        subprocess.run(["git", "-C", str(self.checkout), "remote", "set-url", "origin", "https://s3cret@evil.example/a/b"], check=True)
        with self.assertRaises(scaffold.Problem) as caught:
            scaffold.inspect(self.checkout)
        self.assertNotIn("s3cret", str(caught.exception))

    def test_no_required_checks_is_said_in_the_description(self):
        found = self.findings(checks=[])
        lines = scaffold.describe(found, scaffold.build(found), "loopn.toml")
        self.assertTrue(any("merged as soon as it is opened" in line for line in lines), lines)
        found = self.findings()
        lines = scaffold.describe(found, scaffold.build(found), "loopn.toml")
        self.assertFalse(any("merged as soon as it is opened" in line for line in lines), lines)


class Command(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-init-")
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.checkout = make_checkout(self.root / "co", {"src/calc.py": "x\n", "tests/test_calc.py": "y\n",
                                                         ".github/workflows/tests.yml": THIS_REPOSITORY_WORKFLOW})
        self.config = self.root / "home" / "loopn.toml"

    def path(self):
        """Git, the system directories and a directory of ours: no claude unless a test puts one there."""
        return ":".join([str(self.bin), os.path.dirname(shutil.which("git")), "/usr/bin", "/bin"])

    def loopn(self, *args, config=None, path=True, env=None):
        command = [sys.executable, "-m", "loopn.cli", "--config", str(config or self.config), "init",
                   *([str(self.checkout)] if path is True else [str(path)] if path else []), *args]
        environment = {**os.environ, "PYTHONPATH": str(REPO_ROOT), "PATH": self.path(), **(env or {})}
        return subprocess.run(command, env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def test_it_writes_the_configuration_says_what_it_found_and_what_to_do_next(self):
        result = self.loopn()
        self.assertEqual((result.returncode, result.stderr), (0, ""), result.stdout)
        data = tomllib.loads(self.config.read_text())
        self.assertEqual(data["policy"]["required_checks"], WHAT_GITHUB_REPORTED)
        for text in ("wrote %s" % self.config, "acme/calc  (origin)", "tests (3.11), tests (3.13)", "unittest discover",
                     "GITHUB_TOKEN", "--config %s doctor" % self.config, "project add", "goal add", " up "):
            self.assertIn(text, result.stdout)

    def test_the_checkout_itself_is_not_changed(self):
        before = subprocess.run(["git", "-C", str(self.checkout), "status", "--porcelain"], stdout=subprocess.PIPE, text=True).stdout
        names = sorted(os.listdir(self.checkout))
        self.assertEqual(self.loopn().returncode, 0)
        self.assertEqual(subprocess.run(["git", "-C", str(self.checkout), "status", "--porcelain"], stdout=subprocess.PIPE,
                                        text=True).stdout, before)
        self.assertEqual(sorted(os.listdir(self.checkout)), names)

    def test_the_configuration_it_writes_is_one_the_next_command_accepts(self):
        self.assertEqual(self.loopn().returncode, 0)
        home = self.root / "loopn-home"
        result = subprocess.run([sys.executable, "-m", "loopn.cli", "--config", str(self.config), "project", "add"],
                                env={**os.environ, "PYTHONPATH": str(REPO_ROOT), "LOOPN_HOME": str(home)},
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual((result.returncode, result.stderr), (0, ""), result.stdout)
        self.assertTrue(result.stdout.strip())
        self.assertTrue((home / "loopn.sqlite").exists())

    def test_an_existing_configuration_is_never_overwritten(self):
        self.config.parent.mkdir()
        self.config.write_text("# mine\n")
        result = self.loopn()
        self.assertEqual(result.returncode, 1)
        self.assertIn("already exists", result.stderr)
        self.assertEqual(self.config.read_text(), "# mine\n")
        self.assertNotIn("Traceback", result.stderr)

    def test_the_directory_for_the_configuration_is_made(self):
        deep = self.root / "a" / "b" / "loopn.toml"
        self.assertEqual(self.loopn(config=deep).returncode, 0)
        self.assertTrue(deep.exists())

    def test_what_it_cannot_tell_is_a_message_that_names_the_flag_and_writes_nothing(self):
        cases = [({"remote": None}, "--repository"), ({"remote": "https://gitlab.com/a/b.git"}, "--repository"),
                 ({"files": {"README.md": "x\n"}}, "--test-command")]
        for index, (options, flag) in enumerate(cases):
            with self.subTest(options=options):
                kwargs = {key: value for key, value in options.items() if key in ("remote", "files")}
                checkout = make_checkout(self.root / ("odd%d" % index), **kwargs)
                config = self.root / ("odd%d.toml" % index)
                result = self.loopn(config=config, path=checkout)
                self.assertEqual(result.returncode, 1)
                self.assertIn(flag, result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertFalse(config.exists())
        self.assertEqual(self.loopn(path=self.root / "missing").returncode, 1)
        self.assertEqual(self.loopn(path=self.root).returncode, 1)                  # a directory that is no checkout

    def test_the_flags_that_fill_in_what_the_checkout_does_not_say_are_enough(self):
        checkout = make_checkout(self.root / "bare", {"README.md": "x\n"}, remote=None)
        config = self.root / "bare.toml"
        result = self.loopn("--repository", "acme/thing", "--test-command", "sh 'tests/run it.sh' --fast", "--base", "trunk",
                            config=config, path=checkout)
        self.assertEqual((result.returncode, result.stderr), (0, ""), result.stdout)
        policy = tomllib.loads(config.read_text())["policy"]
        self.assertEqual((policy["remote"], policy["base"], policy["test_command"]),
                         ("https://github.com/acme/thing.git", "trunk", ["sh", "tests/run it.sh", "--fast"]))
        self.assertEqual(policy["required_checks"], [])
        self.assertIn("merged as soon as it is opened", result.stdout)

    def test_a_test_command_with_an_open_quote_is_a_message(self):
        result = self.loopn("--test-command", "sh 'oops")
        self.assertEqual(result.returncode, 1)
        self.assertIn("--test-command", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_required_checks_given_replace_the_detected_ones_and_none_can_be_asked_for(self):
        result = self.loopn("--required-check", "build", "--required-check", "lint (3.12)")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(tomllib.loads(self.config.read_text())["policy"]["required_checks"], ["build", "lint (3.12)"])
        none = self.root / "none.toml"
        result = self.loopn("--no-required-checks", config=none)
        self.assertEqual(tomllib.loads(none.read_text())["policy"]["required_checks"], [])
        self.assertIn("merged as soon as it is opened", result.stdout)

    def test_the_choices_are_written_as_given(self):
        result = self.loopn("--agent", "codex", "--agent", "claude", "--autonomy", "assisted", "--no-hidden-tests",
                            "--parallel", "2", "--author", "Ann Example")
        self.assertEqual((result.returncode, result.stderr), (0, ""), result.stdout)
        data = tomllib.loads(self.config.read_text())
        self.assertEqual((data["routing"]["order"], data["policy"]["autonomy"]["level"], data["parallel"],
                          data["policy"]["acceptance"]["hidden_tests"], data["policy"]["author"]),
                         (["codex", "claude"], "assisted", 2, False, {"name": "Ann Example", "email": ""}))
        for flags in (["--agent", "gemini"], ["--autonomy", "reckless"], ["--parallel", "0"], ["--parallel", "x"]):
            self.assertNotEqual(self.loopn(*flags, config=self.root / "x.toml").returncode, 0, flags)
        self.assertFalse((self.root / "x.toml").exists())

    def test_a_claude_on_the_path_is_recorded_and_none_is_said(self):
        fake = self.bin / "claude"
        fake.write_text("#!/bin/sh\n")
        fake.chmod(0o755)
        result = self.loopn()
        self.assertEqual(tomllib.loads(self.config.read_text())["agents"]["claude"], {"binary": str(fake)})
        self.assertIn(str(fake), result.stdout)
        fake.unlink()
        other = self.root / "other.toml"
        result = self.loopn(config=other)
        self.assertEqual(tomllib.loads(other.read_text())["agents"]["claude"], {})
        self.assertIn("not found on PATH", result.stdout)

    def test_a_configuration_inside_the_checkout_is_noted_because_its_home_would_be_made_there_too(self):
        inside = self.checkout / "loopn.toml"
        result = self.loopn(config=inside)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(".gitignore", result.stdout)
        outside = self.root / "outside.toml"
        self.assertNotIn(".gitignore", self.loopn(config=outside).stdout)

    def test_the_default_name_in_the_current_directory_needs_no_flag_in_the_next_steps(self):
        env = {**os.environ, "PYTHONPATH": str(REPO_ROOT), "PATH": self.path()}
        result = subprocess.run([sys.executable, "-m", "loopn.cli", "init", str(self.checkout)], cwd=self.root, env=env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual((result.returncode, result.stderr), (0, ""), result.stdout)
        self.assertTrue((self.root / "loopn.toml").exists())
        self.assertIn("\n  loopn doctor\n", result.stdout)
        self.assertNotIn("--config", result.stdout)

    def test_it_needs_no_token_no_network_and_no_agent_and_prints_no_token(self):
        result = self.loopn(env={"GITHUB_TOKEN": "ghp_should_never_appear_1234567890"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("ghp_should_never_appear", result.stdout + result.stderr + self.config.read_text())

    def test_help_lists_every_flag(self):
        result = subprocess.run([sys.executable, "-m", "loopn.cli", "init", "--help"], env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.assertEqual(result.returncode, 0)
        for flag in ("--repository", "--base", "--test-command", "--required-check", "--no-required-checks", "--agent",
                     "--autonomy", "--author", "--no-hidden-tests", "--parallel"):
            self.assertIn(flag, result.stdout)


if __name__ == "__main__":
    unittest.main()
