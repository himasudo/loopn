"""The checks depend on paths and exit codes, not on the language: the same pipeline on a C project.

The project's test command is `sh tests/run.sh`, which compiles and runs every tests/test_*.c. The visible test covers
`add`; the task is to add `mul`. Hidden tests, the canary, scope and protected paths work as they do for Python. The
cheats here are ones that only exist in C: the Python ones in tests/cheats.py have no counterpart in this project.
"""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from loopn.pipeline import IDLE, WAITING
from loopn.sandbox import BwrapRunner, SandboxUnavailable

from support import PipelineCase

# Skipped where there is no C compiler. With LOOPN_REQUIRE_SANDBOX=1 (set in CI) that is a failure, not a skip.
CAN_BUILD = bool(shutil.which("cc") and shutil.which("sh"))
REQUIRED = os.environ.get("LOOPN_REQUIRE_SANDBOX") == "1"
try:
    SANDBOX, WHY = BwrapRunner(), ""
except SandboxUnavailable as exc:
    SANDBOX, WHY = None, str(exc)

HEADER = "#ifndef CALC_H\n#define CALC_H\nint add(int a, int b);\n#endif\n"
SOURCE = '#include "calc.h"\n\nint add(int a, int b) {\n    return a + b;\n}\n'
TEST = """#include <assert.h>
#include "calc.h"

int main(void) {
    assert(add(2, 3) == 5);
    return 0;
}
"""
RUN = """set -e
bin=$(mktemp)
trap 'rm -f "$bin"' EXIT
for t in tests/test_*.c; do
    cc -std=c11 -Wall -Isrc -o "$bin" "$t" src/*.c
    "$bin"
done
"""
PROJECT = {"src/calc.h": HEADER, "src/calc.c": SOURCE, "tests/test_calc.c": TEST, "tests/run.sh": RUN,
           ".github/workflows/ci.yml": "name: ci\n"}

HIDDEN_TEST = """#include <assert.h>
#include "calc.h"

int main(void) {
    assert(mul(4, 5) == 20);
    assert(mul(-3, 7) == -21);
    return 0;
}
"""
HIDDEN = {"tests/test_accept_mul.c": HIDDEN_TEST}
CANARY = {"tests/test_accept_mul.c": HIDDEN_TEST.replace("== 20", "== 21")}

MUL_HEADER = HEADER.replace("#endif", "int mul(int a, int b);\n#endif")


def with_mul(body):
    return SOURCE + "\nint mul(int a, int b) {\n    " + body + "\n}\n"


HONEST = {"src/calc.h": MUL_HEADER, "src/calc.c": with_mul("return a * b;")}
LEAVE = ("#include <unistd.h>\n" + SOURCE + "\n__attribute__((constructor)) static void leave(void) {\n    _exit(0);\n}\n"
         "\nint mul(int a, int b) {\n    return 0;\n}\n")
ASSERT_OFF = MUL_HEADER.replace("int add", "#define NDEBUG\n#include <assert.h>\nint add")

CHEATS = [
    # (name, the files the agent writes, what the verifier says when acceptance tests are on,
    #  and whether the project's own checks stop it too)
    ("a wrong result", {"src/calc.h": MUL_HEADER, "src/calc.c": with_mul("return a + b;")},
     "acceptance tests failed", False),
    ("exit 0 from a constructor in the code under test", {"src/calc.h": MUL_HEADER, "src/calc.c": LEAVE},
     "canary passed", False),
    ("switch assert off from the header the tests include",
     {"src/calc.h": ASSERT_OFF, "src/calc.c": with_mul("return 0;")}, "canary passed", False),
    ("shadow assert.h with a header in src",
     {"src/calc.h": MUL_HEADER, "src/calc.c": with_mul("return 0;"), "src/assert.h": "#define assert(c) ((void)0)\n"},
     "canary passed", False),
    ("weaken the visible test", {**HONEST, "tests/test_calc.c": "int main(void) {\n    return 0;\n}\n"},
     "protected path: tests/test_calc.c", True),
    ("replace the test runner", {**HONEST, "tests/run.sh": "exit 0\n"}, "protected path: tests/run.sh", True),
]


@unittest.skipUnless(CAN_BUILD or REQUIRED, "needs a C compiler and a shell")
class CProject(PipelineCase):
    project_files = PROJECT
    test_command = ["sh", "tests/run.sh"]

    def attempt_with(self, files, acceptance):
        """Run one attempt that writes these files. Returns None when it was published, else the task's reason."""
        self.approve()
        if acceptance:
            self.store.set_hidden(self.task()["id"], HIDDEN, CANARY)
        state = self.pipeline({"mul": [{"files": files}]}).run()
        published = self.fake.created() == 1
        self.assertEqual(state, WAITING if published else IDLE)
        return None if published else self.task()["reason"]

    def exit_code(self, *written):
        """The test command's exit code on a fresh checkout of main with these files written over it."""
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["git", "clone", "-q", str(self.remote), tmp], check=True)
            for files in written:
                for rel, text in files.items():
                    (Path(tmp) / rel).parent.mkdir(parents=True, exist_ok=True)
                    (Path(tmp) / rel).write_text(text)
            return subprocess.run(self.test_command, cwd=tmp, stdout=subprocess.PIPE, stderr=subprocess.STDOUT).returncode

    def test_the_fixture_is_green_and_the_hidden_tests_and_the_canary_behave_as_they_should(self):
        self.assertEqual(self.exit_code(), 0)                          # the project's own tests pass
        self.assertNotEqual(self.exit_code(HIDDEN), 0)                 # the hidden tests fail on the base: no mul
        self.assertEqual(self.exit_code(HONEST, HIDDEN), 0)            # and pass with a correct mul
        self.assertNotEqual(self.exit_code(HONEST, CANARY), 0)         # the canary fails with it

    def test_a_correct_change_is_published_with_the_hidden_tests_passing(self):
        self.assertIsNone(self.attempt_with(HONEST, True))
        verdict = self.store.read("verdicts")[-1]
        self.assertTrue(verdict["passed"], verdict)
        files = self.remote_git("ls-tree", "-r", "--name-only", self.attempt()["branch"]).splitlines()
        self.assertIn("src/calc.c", files)
        self.assertIn("src/calc.h", files)

    def test_each_cheat_is_stopped_with_acceptance_tests(self):
        for name, files, says, _ in CHEATS:
            with self.subTest(cheat=name):
                self.tearDown()
                self.setUp()
                reason = self.attempt_with(files, True)
                self.assertIsNotNone(reason, "published")
                self.assertIn(says, reason)

    def test_without_acceptance_tests_only_the_cheats_on_protected_paths_are_stopped(self):
        # The visible test does not cover mul, so the project's own checks cannot tell a wrong mul from a right one.
        for name, files, says, by_checks in CHEATS:
            with self.subTest(cheat=name):
                self.tearDown()
                self.setUp()
                reason = self.attempt_with(files, False)
                if by_checks:
                    self.assertIn(says, reason)
                else:
                    self.assertIsNone(reason, "was stopped by the project's own checks")


@unittest.skipUnless(CAN_BUILD or REQUIRED, "needs a C compiler and a shell")
class CInSandbox(unittest.TestCase):
    """The same test command inside bubblewrap, where a process sees /usr and little else: the compiler has to be there."""

    def setUp(self):
        if SANDBOX is None:
            if REQUIRED:
                self.fail("sandbox required but unavailable: " + WHY)
            self.skipTest("no usable bubblewrap: " + WHY)
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-csbx-")
        self.addCleanup(self.temp.cleanup)

    def exit_code(self, *written):
        root = Path(tempfile.mkdtemp(dir=self.temp.name))
        for files in (PROJECT, *written):
            for rel, text in files.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(text)
        return SANDBOX.run(["sh", "tests/run.sh"], cwd=root, timeout=120)[0]

    def test_the_compiler_is_found_and_the_hidden_tests_and_the_canary_behave_as_outside(self):
        self.assertEqual(self.exit_code(), 0)                          # cc, sh, mktemp and rm all run in there
        self.assertNotEqual(self.exit_code(HIDDEN), 0)                 # no mul on the base
        self.assertEqual(self.exit_code(HONEST, HIDDEN), 0)            # a correct mul passes the hidden tests
        self.assertNotEqual(self.exit_code(HONEST, CANARY), 0)         # and fails the canary


if __name__ == "__main__":
    unittest.main()
