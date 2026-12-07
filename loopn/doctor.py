"""The checks behind `loopn doctor`: what would stop a run, found before the run finds it.

Each check returns (status, name, detail). Nothing here changes anything on GitHub: the only requests are reads,
and the push is a dry run, which makes the server decide whether this token may push without creating a branch.
"""
from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from .github import GitHub, GitHubError, RateLimited, TokenRefused
from .gitio import GitError

OK, WARN, FAIL, SKIP = "ok", "warn", "FAIL", "skip"     # a warning is printed and does not fail the command
MIN_GIT = (2, 38)        # `git merge-tree --write-tree`, used when the branch moves while an attempt works
MIN_FREE_BYTES = 1 << 30
PROBE_BRANCH = "loopn/doctor-check"


def git_version(text):
    """(major, minor) from the output of `git --version`, or None."""
    found = re.search(r"\bversion (\d+)\.(\d+)", text or "")
    return (int(found.group(1)), int(found.group(2))) if found else None


def check_git():
    try:
        proc = subprocess.run(["git", "--version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return FAIL, "git", "cannot run git: %s" % exc
    text = proc.stdout.decode("utf-8", "replace").strip()
    version = git_version(text)
    if version is None:
        return FAIL, "git", "did not understand `git --version`: %s" % text[:80]
    if version < MIN_GIT:
        return FAIL, "git", "%s is too old: %d.%d or newer is needed for `git merge-tree --write-tree`" % (
            text, MIN_GIT[0], MIN_GIT[1])
    return OK, "git", text


def check_home(home):
    """The directory the database, repositories and live logs go in: writable, with room."""
    home = Path(home)
    probe = home
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    if not os.access(probe, os.W_OK | os.X_OK) or not probe.is_dir():
        return FAIL, "home", "%s cannot be written to (%s)" % (home, probe)
    free = shutil.disk_usage(probe).free
    detail = "%s, %.1f GB free" % (home, free / (1 << 30))
    if free < MIN_FREE_BYTES:
        return FAIL, "home", detail + ": less than 1 GB, which a long run can fill"
    return OK, "home", detail


def check_user(kinds, euid=None):
    """Claude Code refuses `--permission-mode bypassPermissions` as root, and the process limit the sandbox sets
    (RLIMIT_NPROC) does not bind root. `kinds` is the agent kinds in the configuration."""
    if euid is None:
        if not hasattr(os, "geteuid"):
            return SKIP, "user", "cannot tell which user this is"
        euid = os.geteuid()
    if euid == 0:
        if "claude" in kinds:
            return FAIL, "user", ("running as root: Claude Code refuses --permission-mode bypassPermissions as root, "
                                  "so run Loopn as an ordinary user")
        if set(kinds) - {"mock"}:
            return WARN, "user", "running as root: the sandbox's process limit does not bind root; run Loopn as an ordinary user"
        return SKIP, "user", "running as root, which only the scripted agent allows"
    return OK, "user", "running as an ordinary user (uid %d)" % euid


def check_sandbox(runner):
    """A bubblewrap runner exists when it could be built; this says how the agent and the tests are isolated."""
    if not runner.isolated:
        return SKIP, "sandbox", "the scripted agent runs without one"
    return OK, "sandbox", "bubblewrap creates a sandbox here"


def sandbox_failure(exc):
    detail = str(exc)
    if "ermission" in detail or "not permitted" in detail:
        detail += (" (Ubuntu 24.04 restricts unprivileged user namespaces; "
                   "see `sysctl kernel.apparmor_restrict_unprivileged_userns`)")
    return FAIL, "sandbox", detail


def check_gate(runner):
    """Agents reach their provider on port 443 only, through a Landlock rule. Needs Linux 6.7 or newer."""
    with tempfile.TemporaryDirectory(prefix="loopn-doctor-") as scratch:
        try:
            code, output = runner.run(["true"], cwd=scratch, timeout=30, network="https", capture=1000)
        except OSError as exc:
            return FAIL, "network gate", str(exc)
    if code != 0:
        return FAIL, "network gate", "%s (outbound limited to port 443 needs Linux 6.7 or newer)" % (
            output.strip()[-200:] or "exit %s" % code)
    return OK, "network gate", "outbound connections are limited to port 443"


def check_token(env_name, api_url, label="token"):
    """The token is only needed when GitHub itself is the server: a local stand-in does not ask for one."""
    if os.environ.get(env_name):
        return OK, label, "%s is set" % env_name
    if api_url.startswith("https://"):
        return FAIL, label, "%s is not set" % env_name
    return SKIP, label, "%s is not set, which a local GitHub stand-in does not need" % env_name


def check_github(client, repository, sha, label="github"):
    """Read the repository, its pull requests and the check runs of the base commit, as a run does."""
    try:
        info = client.repository(repository)
        client.find_pr(repository, PROBE_BRANCH)
        if sha:
            client.check_runs(repository, sha)
    except RateLimited as exc:
        # Not a fault of the token or the setup: a run waits such a limit out, so this is a warning, not a failure.
        return WARN, label, "not checked: GitHub is rate limiting this token; try again in %d min" % math.ceil(exc.wait / 60)
    except TokenRefused as exc:
        return FAIL, label, str(exc)
    except GitHubError as exc:
        reason = {403: "the token is not allowed to (a fine-grained token needs Pull requests and Checks read access)",
                  404: "the token cannot see %s (wrong name, or the token's repositories do not include it)" % repository,
                  "network": "GitHub could not be reached"}.get(exc.status, "unexpected answer")
        return FAIL, label, "%s: %s" % (reason, exc)
    if info.get("push") is False:
        return FAIL, label, "%s is readable, but this account has read-only access to it" % repository
    if not sha:
        return OK, label, "%s and its pull requests are readable (check runs not tried: no base commit)" % repository
    return OK, label, "%s, its pull requests and check runs are readable" % repository


def base_checks(client, repository, sha):
    """The names of the check runs the base commit has, or None when they could not be read."""
    if not sha:
        return None
    try:
        return sorted({run["name"] for run in client.check_runs(repository, sha)})
    except GitHubError:
        return None


def check_ci(required, seen, label="ci"):
    """What a merge waits for. `seen` is what base_checks returned.

    A pull request is merged when every required check has passed on its head commit. With none required that is
    at once, whatever CI says. A name that no workflow reports is waited for until the timeout of the wait
    (policy.ci_timeout_minutes) gives up, since nothing says it will not come, so a name the base commit does not
    report is worth a look (it is expected when the workflow runs on pull requests only).
    """
    if not isinstance(required, list) or not all(isinstance(name, str) and name for name in required):
        return FAIL, label, "policy.required_checks must be a list of check names, such as [\"tests\"]"
    if not required:
        detail = ("policy.required_checks is empty, so a pull request is merged as soon as it is opened, "
                  "whatever CI says")
        if seen:
            detail += "\nthe base commit reports: %s (name the ones that must pass in policy.required_checks)" % ", ".join(seen)
        return WARN, label, detail
    if seen is None:
        return SKIP, label, "needs the check runs of the base commit"
    missing = [name for name in required if name not in seen]
    if not missing:
        return OK, label, "a merge waits for %s, and the base commit reports each" % ", ".join(required)
    reported = "it reports: %s" % ", ".join(seen) if seen else "it reports no check runs"
    return WARN, label, ("the base commit has no check run named %s (%s)\n"
                         "expected if that workflow runs on pull requests only; a name no workflow reports "
                         "holds every pull request until the CI timeout gives up" % (", ".join(missing), reported))


def _tail(text, lines=12, chars=1200):
    kept = "\n".join(text.strip().splitlines()[-lines:])
    return kept[-chars:]


def check_remote(repo, remote, base):
    """Fetch the base branch as a run does. Returns (result, sha or None)."""
    try:
        sha = repo.fetch(remote, base)
    except (TokenRefused, GitError) as exc:
        return (FAIL, "remote", "cannot fetch %s from the remote: %s" % (base, exc)), None
    return (OK, "remote", "%s is at %s" % (base, sha[:12])), sha


def check_push(repo, remote, sha):
    """A dry-run push: the server is asked whether this token may push, and nothing is created."""
    try:
        repo.push(remote, sha, PROBE_BRANCH, dry_run=True)
    except TokenRefused as exc:
        return FAIL, "push", "the remote would refuse a push: %s" % exc
    except GitError as exc:
        return FAIL, "push", "the remote would refuse a push: %s (the token needs write access to the contents)" % exc
    return OK, "push", "a dry-run push to the remote is accepted; nothing was created"


def check_tests(repo, runner, sha, command, timeout, work):
    """The test command, run on the base branch the way the verifier runs it: in the sandbox, without network."""
    if not command or not isinstance(command, list) or not all(isinstance(part, str) for part in command):
        return FAIL, "tests", "policy.test_command must be a list of words, such as [\"python3\", \"-m\", \"unittest\"]"
    checkout = Path(work) / "checkout"
    repo.export(sha, checkout)
    started = time.monotonic()
    try:
        code, output = runner.run(command, cwd=checkout, timeout=timeout, network=False, capture=4000)
    except OSError as exc:
        return FAIL, "tests", "%s could not be started: %s" % (command[0], exc)
    took = time.monotonic() - started
    if code == 0:
        return OK, "tests", "the test command passes on the base branch in %.1f s" % took
    if code == 124:
        return FAIL, "tests", "the test command did not finish within %d s (`--timeout` allows more)" % timeout
    lines = ["the test command exits %s on the base branch, so every attempt would be judged against a failing base" % code]
    if runner.isolated and (code in (126, 127) or "not found" in output or "No such file" in output):
        lines.append("only /usr, /bin and /lib are visible inside the sandbox, so a toolchain installed "
                     "elsewhere (under /opt or a home directory) is not found")
    return FAIL, "tests", "\n".join(lines + [_tail(output)])


def check_agent(name, adapter):
    if not hasattr(adapter, "probe"):
        return SKIP, "agent " + name, "scripted"
    ok, detail = adapter.probe()
    if not ok:
        return FAIL, "agent " + name, detail
    warning = getattr(adapter, "model_warning", lambda: None)()
    if warning:
        return WARN, "agent " + name, "starts in the sandbox, but its %s; set `model` on [agents.%s]" % (warning, name)
    return OK, "agent " + name, "starts in the sandbox: %s" % detail


def github_client(api_url, env_name):
    return GitHub(api_url, lambda: os.environ.get(env_name, ""), label="$" + env_name)
