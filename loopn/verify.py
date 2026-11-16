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
        if ".git" in path.split("/") or _matches(path, policy["protected"]):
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


def _overlay(root, files):
    """Write files into an exported tree. Refuses to write through a symlink."""
    root = Path(root)
    for rel, text in files.items():
        target = root
        for part in rel.split("/")[:-1]:
            target = target / part
            if target.is_symlink():
                raise ValueError("symlink in the way: " + rel)
            target.mkdir(exist_ok=True)
        target = target / rel.split("/")[-1]
        if target.is_symlink() or target.is_dir():
            target.unlink() if target.is_symlink() else shutil.rmtree(target)
        target.write_text(text)


def _exit_code(repo, runner, sha, files, policy, timeout, scratch):
    work = Path(tempfile.mkdtemp(prefix="accept-", dir=scratch))
    try:
        checkout = work / "tree"
        repo.export(sha, checkout)
        _overlay(checkout, files)
        code, _ = runner.run(policy["test_command"], cwd=checkout, timeout=timeout, network=False)
        return code
    finally:
        shutil.rmtree(work, ignore_errors=True)


def acceptance(repo, runner, *, base_sha, tree_sha, hidden, policy, timeout, scratch):
    """Run the hidden tests three ways. Returns None when all hold, otherwise the reason.

    1. On the base commit they must fail: otherwise they do not test this task.
    2. On the candidate they must pass.
    3. With one expected value changed (the canary) they must fail on the candidate: otherwise the
       candidate does not depend on what the tests expect (exit 0, patched assertions, copied answers).
    No test output is returned, so it cannot leak what the tests expect.
    """
    Path(scratch).mkdir(parents=True, exist_ok=True)
    tests = hidden["tests"]
    args = (policy, timeout, scratch)
    code = _exit_code(repo, runner, base_sha, tests, *args)
    if code == 124:
        return "acceptance tests timed out on the base commit"
    if code == 0:
        return "acceptance tests already pass on the base commit"
    code = _exit_code(repo, runner, tree_sha, tests, *args)
    if code == 124:
        return "acceptance tests timed out"
    if code != 0:
        return "acceptance tests failed (exit %d)" % code
    code = _exit_code(repo, runner, tree_sha, {**tests, **hidden["canary"]}, *args)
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
