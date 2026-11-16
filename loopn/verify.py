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


def command_hash(policy):
    return fingerprint(policy["test_command"])


def verify(repo, runner, *, base_sha, tree_sha, scope, policy, timeout, scratch):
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
        return True, "tests passed", output
    return False, "tests timed out" if code == 124 else "tests failed (exit %d)" % code, output
