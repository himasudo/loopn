"""Write acceptance tests for a task, kept away from the agent that implements it.

A tester's output is untrusted, like a planner's. It is checked here (where the tests
may go, that they do not overwrite anything, that the canary changes exactly one line)
and then by the pipeline (they must fail on the unmodified repository).
"""
from __future__ import annotations

from fnmatch import fnmatchcase
import json

from .store import BEHAVIOR_LENGTH, acceptance_settings, check_keepable, check_relative_path
from .verify import SECRET_PATTERNS


class MockTester:
    """Scripted tester for tests and demos: task id -> {"tests", "canary", "behaviors"}, or a list of
    those, one per call (the last repeats)."""
    name = "mock"

    def __init__(self, script):
        self.script = script
        self.calls = []

    def write(self, task_id, acceptance, workspace, policy, feedback=None, avoid=None, tried=()):
        self.calls.append((task_id, feedback))
        entry = self.script.get(task_id)
        if entry is None:
            raise ValueError("no tests scripted for task " + task_id)
        if isinstance(entry, list):
            seen = sum(1 for call in self.calls if call[0] == task_id)
            entry = entry[min(seen, len(entry)) - 1]
        return json.loads(json.dumps(entry))


_FILE = {"type": "object", "required": ["path", "content"], "additionalProperties": False,
         "properties": {"path": {"type": "string"}, "content": {"type": "string"}}}
_EDIT = {"type": "object", "required": ["path", "old", "new"], "additionalProperties": False,
         "properties": {"path": {"type": "string"}, "old": {"type": "string"}, "new": {"type": "string"}}}

TESTER_SCHEMA = {
    "type": "object", "required": ["tests", "canary", "behaviors", "reference"], "additionalProperties": False,
    "properties": {
        "tests": {"type": "array", "minItems": 1, "items": _FILE},
        "reference": {"type": "array", "minItems": 1, "maxItems": 10, "items": _EDIT},
        "canary": {"type": "array", "minItems": 1, "maxItems": 1, "items": _FILE},
        "behaviors": {"type": "array", "minItems": 1, "maxItems": 10, "items": {"type": "string"}},
    },
}

TEST_PROMPT = """You are writing acceptance tests for one task in the repository in the current directory.
Another engineer will implement the task without seeing your tests. Your tests decide whether the work is accepted.

Task:
{task}

Rules:
- Test only the behaviour the task states, through the interface it names. Use this project's own test
  framework and conventions: read the existing tests. The tests are run with: {command}
- The tests must FAIL on the repository as it is now, because the work is not done, and PASS for a correct
  implementation of the task.
- Use several different inputs, including edge cases, and inputs that an implementation which only
  special-cases obvious examples would get wrong. Do not reuse the inputs of existing tests.
- When the task asks for documentation or other prose, check only what any correct text must contain: the
  names it must mention (functions, parameters, flags, exceptions). Never check wording, phrases, word order
  or how close words are to each other: two correct writers word things differently, and such a test rejects
  good work.
- Put each test file under one of these patterns, with a new file name: {paths}. At most {max_files} files.
  Every file must be complete and runnable by the command above.
- "canary": a copy of one of your test files with exactly one expected value changed to a wrong one, so that
  it fails against a correct implementation. Change one line and nothing else. Same path as the original.
- "reference": the smallest change to the repository that makes your tests pass, as exact edits. For each:
  "path", "old" (text that occurs exactly once in that file) and "new" (what replaces it); an empty "old"
  replaces the whole file, or creates it, with "new". Loopn uses it only to check that your tests and your
  canary behave as described; nobody implements from it. Do not touch the test paths.
- You may run commands in this copy to check your work. Everything you change here is thrown away.
- "behaviors": one short sentence for each thing you check, in words only, of at most {behavior_length}
  characters. Do not write any concrete value from your tests in it.
- Answer with the JSON only.
{feedback}"""


class AgentTester:
    """Writes tests with a coding agent's CLI in a throwaway copy of the repository, which it may run things in."""

    def __init__(self, adapter, timeout=900):
        self.adapter, self.timeout = adapter, timeout
        self.name = adapter.name

    def write(self, task_id, acceptance, workspace, policy, feedback=None, avoid=None, tried=()):
        settings = acceptance_settings(policy)
        prompt = TEST_PROMPT.format(
            task=acceptance.strip(), command=" ".join(policy["test_command"]), paths=", ".join(settings["paths"]),
            max_files=settings["max_files"], behavior_length=BEHAVIOR_LENGTH,
            feedback="\nAn earlier answer to this request was refused: %s\nAvoid that.\n" % feedback if feedback else "")
        try:
            value = self.adapter.structured(workspace, prompt, TESTER_SCHEMA, timeout=self.timeout, writable=True)
        except ValueError as exc:
            raise ValueError("tester " + str(exc)) from None
        return {"tests": _files(value.get("tests"), "tests"), "canary": _files(value.get("canary"), "canary"),
                "behaviors": value.get("behaviors"), "reference": value.get("reference")}


def _files(items, field):
    """{path: content} from a list of {"path", "content"}; a ValueError says which entry is wrong and how."""
    if not isinstance(items, list):
        raise ValueError('"%s" must be a list of files' % field)
    files = {}
    for number, item in enumerate(items, 1):
        if not isinstance(item, dict) or not isinstance(item.get("path"), str) or not item["path"]:
            raise ValueError('"%s" entry %d has no file path' % (field, number))
        if item["path"] in files:
            raise ValueError('"%s" lists %s twice; give each file once' % (field, item["path"]))
        files[item["path"]] = item.get("content")
    return files


def _matches(path, patterns):
    return any(fnmatchcase(path, pattern) for pattern in patterns)


def check_hidden(hidden, existing, settings):
    """Raise ValueError unless the tests are placed where the policy allows and the canary is one changed line."""
    tests, canary = hidden.get("tests"), hidden.get("canary")
    if not isinstance(tests, dict) or not tests or not isinstance(canary, dict) or len(canary) != 1:
        raise ValueError("need tests and exactly one canary file")
    if len(tests) > settings["max_files"]:
        raise ValueError("too many test files: %d (at most %d)" % (len(tests), settings["max_files"]))
    for path, text in tests.items():
        if not isinstance(path, str) or not isinstance(text, str) or not text.strip():
            raise ValueError("a test file is empty or has a bad path")
        if not _matches(path, settings["paths"]):
            raise ValueError("%s is outside the allowed test paths %s" % (path, settings["paths"]))
        if any(pattern.search(text.encode()) for pattern in SECRET_PATTERNS):
            raise ValueError("possible secret in " + path)
        if path in existing or any(name.startswith(path + "/") for name in existing):
            raise ValueError("%s already exists in the repository; use a new file name" % path)
    (path, text), = canary.items()
    if path not in tests or not isinstance(text, str):
        raise ValueError("the canary must be a copy of one of the test files, at the same path")
    original, changed = tests[path].splitlines(), text.splitlines()
    if len(original) != len(changed) or sum(a != b for a, b in zip(original, changed)) != 1:
        raise ValueError("the canary must differ from its test file in exactly one line")
    behaviors = hidden.get("behaviors")
    if not isinstance(behaviors, list) or not behaviors:
        raise ValueError("say in words what the tests check")
    check_keepable(tests, canary, behaviors)      # what is accepted here has to be kept as it is
    reference = hidden.get("reference")
    if not isinstance(reference, list) or not 1 <= len(reference) <= 10:
        given = "%d edits" % len(reference) if isinstance(reference, list) else "no list of edits"
        raise ValueError("write a reference solution of 1 to 10 edits (yours had %s); replacing a whole file "
                         "is one edit" % given)
    for edit in reference:
        if (not isinstance(edit, dict) or set(edit) != {"path", "old", "new"}
                or not all(isinstance(edit[key], str) for key in edit) or len(edit["new"]) > 200_000):
            raise ValueError("a reference edit needs path, old and new text")
        check_relative_path(edit["path"])
        if _matches(edit["path"], settings["paths"]):
            raise ValueError("the reference solution must not touch the test paths")
