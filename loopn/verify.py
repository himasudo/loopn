"""Independent verification of a candidate tree.

Nothing here uses the agent's report. The change set is recomputed from two
trees in Loopn's own repository, and tests run on a fresh export of the tree.
"""
from __future__ import annotations

from fnmatch import fnmatchcase
from pathlib import Path
import re
import shutil
import tempfile
import unicodedata

from .store import fingerprint

SECRET_PATTERNS = [
    re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(rb"\bghp_[A-Za-z0-9]{36}\b"),
    re.compile(rb"\bgithub_pat_[A-Za-z0-9_]{40,}\b"),
    re.compile(rb"\bsk-ant-[A-Za-z0-9_-]{20,}\b"),
    re.compile(rb"\bAKIA[0-9A-Z]{16}\b"),
]


def _matches(path, patterns):
    return any(fnmatchcase(path, pattern) for pattern in patterns)


def _fold(text):
    """`text` as a checkout on a case-insensitive file system that normalises Unicode would see it."""
    return "".join(ch for ch in unicodedata.normalize("NFKC", text) if unicodedata.category(ch) != "Cf").casefold()


def _dotgit(part):
    """True for `.git` however a checkout might spell it: in another case, with invisible characters or trailing
    dots and spaces, as an NTFS stream, or as its NTFS short name."""
    return _fold(part).split(":", 1)[0].rstrip(". ") in (".git", "git~1")


def _protected(path, patterns):
    """True when the path is one the policy protects, whatever case or Unicode form it is written in. Scope is
    matched exactly (see check_changes): folding only ever widens what is refused."""
    if any(_dotgit(part) for part in path.split("/")) or _matches(path, patterns):
        return True
    folded = _fold(path)
    return any(fnmatchcase(folded, _fold(pattern)) for pattern in patterns)


def check_changes(repo, base_sha, tree_sha, scope, policy):
    """Return None when the change set is acceptable, otherwise the reason it is not."""
    changes = repo.changes(base_sha, tree_sha)
    if not changes:
        return "no changes"
    if len(changes) > policy["max_files"]:
        return "too many files changed: %d" % len(changes)
    allowed = scope.get("paths") if isinstance(scope.get("paths"), list) else []
    entries = repo.entries(tree_sha)
    for status, path in changes:
        if _protected(path, policy["protected"]):
            return "protected path: " + path
        if not _matches(path, allowed):
            return "out of scope: " + path
        if status == "D":
            continue
        mode, sha, size = entries[path]
        if mode == "120000":
            return "symlink not allowed: " + path
        if size > policy["max_file_bytes"]:
            return "file too large: " + path
        data = repo.blob(sha)
        if any(pattern.search(data) for pattern in SECRET_PATTERNS):
            return "possible secret in: " + path
    return None


def command_hash(policy, hidden=None):
    """Identifies what was run. Changing the hidden tests changes it, so an old verdict cannot be reused."""
    return fingerprint([policy["test_command"], hidden]) if hidden else fingerprint(policy["test_command"])


def _target(root, rel, create=False):
    """The path of rel inside root, refusing to walk through a symlink."""
    target = Path(root)
    parts = rel.split("/")
    for part in parts[:-1]:
        target = target / part
        if target.is_symlink():
            raise ValueError("symlink in the way: " + rel)
        if create:
            target.mkdir(exist_ok=True)
    target = target / parts[-1]
    if target.is_symlink():
        raise ValueError("symlink in the way: " + rel)
    return target


def _overlay(root, files):
    """Write files into an exported tree, replacing what is there."""
    for rel, text in files.items():
        target = _target(root, rel, create=True)
        if target.is_dir():
            shutil.rmtree(target)
        target.write_text(text)


def apply_edits(root, edits):
    """Apply [{"path", "old", "new"}] to an exported tree. An empty "old" replaces or creates the whole file.
    Raises ValueError when an edit does not apply exactly."""
    for edit in edits:
        target = _target(root, edit["path"], create=edit["old"] == "")
        if edit["old"] == "":
            if target.is_dir():
                raise ValueError("%s is a directory" % edit["path"])
            target.write_text(edit["new"])
            continue
        if not target.is_file():
            raise ValueError("%s does not exist" % edit["path"])
        text = target.read_text()
        if text.count(edit["old"]) != 1:
            raise ValueError("the old text must occur exactly once in " + edit["path"])
        target.write_text(text.replace(edit["old"], edit["new"]))


def exit_code(repo, runner, sha, files, policy, timeout, scratch, edits=()):
    """Exit status of the project's test command on `sha` with `edits` applied and `files` written over it.
    `scratch` must exist. 124 means the tests timed out."""
    return test_run(repo, runner, sha, files, policy, timeout, scratch, edits)[0]


def test_run(repo, runner, sha, files, policy, timeout, scratch, edits=()):
    """(exit status, output) of the project's test command, as for `exit_code`."""
    work = Path(tempfile.mkdtemp(prefix="accept-", dir=scratch))
    try:
        checkout = work / "tree"
        repo.export(sha, checkout)
        apply_edits(checkout, edits)
        _overlay(checkout, files)
        return runner.run(policy["test_command"], cwd=checkout, timeout=timeout, network=False)
    finally:
        shutil.rmtree(work, ignore_errors=True)


REFUSAL_OUTPUT = 3000      # characters of test output handed back to a tester whose tests fail its own solution


def _tail(text, limit):
    text = (text or "").strip()
    return text if len(text) <= limit else "…" + text[-limit:]


def fails_on_base(repo, runner, *, base_sha, tests, policy, timeout, scratch):
    """None when the tests fail on the base commit, as acceptance tests for new work must."""
    Path(scratch).mkdir(parents=True, exist_ok=True)
    code = exit_code(repo, runner, base_sha, tests, policy, timeout, scratch)
    if code == 124:
        return "acceptance tests timed out on the base commit"
    if code == 0:
        return "acceptance tests already pass on the base commit"
    return None


def check_tests(repo, runner, *, base_sha, hidden, policy, timeout, scratch):
    """Before anyone implements the task: do the tests and the canary behave? None when they do, else why not.

    The tests must fail on the base commit; pass once the tester's own reference solution is applied;
    and the canary must fail against that same solution. This catches tests that fail only because they
    are broken, and a canary that would reject a correct implementation.
    """
    tests = hidden["tests"]
    reason = fails_on_base(repo, runner, base_sha=base_sha, tests=tests, policy=policy, timeout=timeout,
                           scratch=scratch)
    if reason:
        return reason
    args = (policy, timeout, scratch, hidden["reference"])
    try:
        code, output = test_run(repo, runner, base_sha, tests, *args)
        if code == 124:
            return "the tests timed out against the reference solution"
        if code != 0:
            # The first line is the reason; the output after it is only for the tester and the owner's live view.
            return ("the tests fail against your reference solution (exit %d): they are wrong or it is\n"
                    "The end of the test output:\n%s" % (code, _tail(output, REFUSAL_OUTPUT)))
        code = exit_code(repo, runner, base_sha, {**tests, **hidden["canary"]}, *args)
    except ValueError as exc:
        return "the reference solution does not apply: %s" % exc
    if code == 124:
        return "the canary timed out against the reference solution"
    if code == 0:
        return "the canary still passes against your reference solution: it must fail"
    return None


def acceptance(repo, runner, *, base_sha, tree_sha, hidden, policy, timeout, scratch):
    """Run the hidden tests three ways. Returns None when all hold, otherwise the reason.

    1. On the base commit they must fail: otherwise they do not test this task.
    2. On the candidate they must pass.
    3. With one expected value changed (the canary) they must fail on the candidate: otherwise the
       candidate does not depend on what the tests expect (exit 0, patched assertions, copied answers).
    No test output is returned, so it cannot leak what the tests expect. A failure names what the
    tests check, in words, so the next attempt knows what to fix.
    """
    tests = hidden["tests"]
    args = (policy, timeout, scratch)
    reason = fails_on_base(repo, runner, base_sha=base_sha, tests=tests, policy=policy, timeout=timeout,
                           scratch=scratch)
    if reason:
        return reason
    code = exit_code(repo, runner, tree_sha, tests, *args)
    if code == 124:
        return "acceptance tests timed out"
    if code != 0:
        checks = "; ".join(hidden.get("behaviors") or [])
        return "acceptance tests failed (exit %d)%s" % (code, "; they check: " + checks if checks else "")
    code = exit_code(repo, runner, tree_sha, {**tests, **hidden["canary"]}, *args)
    if code == 124:
        return "canary timed out"
    if code == 0:
        return "canary passed: the result does not depend on what the tests expect"
    return None


def verify(repo, runner, *, base_sha, tree_sha, scope, policy, timeout, scratch, hidden=None):
    """Return (passed, reason, output). The test command comes from policy, never from the candidate."""
    reason = check_changes(repo, base_sha, tree_sha, scope, policy)
    if reason:
        return False, reason, ""
    Path(scratch).mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="verify-", dir=scratch))
    try:
        checkout = work / "tree"
        repo.export(tree_sha, checkout)
        code, output = runner.run(policy["test_command"], cwd=checkout, timeout=timeout, network=False)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if code == 0:
        if hidden:
            reason = acceptance(repo, runner, base_sha=base_sha, tree_sha=tree_sha, hidden=hidden,
                                policy=policy, timeout=timeout, scratch=scratch)
            if reason:
                return False, reason, ""
        return True, "tests passed", output
    return False, "tests timed out" if code == 124 else "tests failed (exit %d)" % code, output
