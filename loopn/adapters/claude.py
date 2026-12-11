"""Claude Code adapter: runs `claude -p` inside the sandbox, on the owner's own subscription login.

The CLI gets the workspace (read-write for a task, read-only for planning),
its own login directory, and outbound TCP 443. It gets no GitHub token and no
other part of the host. Loopn does not read or copy the login; it mounts the
directory the vendor CLI already uses.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import tempfile
import time

from .. import limits
from ..sandbox import HOME
from .base import (ADAPTER_UNAVAILABLE, AUTH_EXPIRED, CRASHED, FAILED, NOT_INSTALLED, OK, QUOTA_EXHAUSTED, TIMEOUT,
                   AdapterUnavailable, NotInstalled, Result, missing_cli)

_QUOTA = re.compile(r"usage limit|rate limit|quota|out of (credits|usage)|limit reached|credit balance|"
                    r"\b429\b|overloaded", re.I)
_AUTH = re.compile(r"not logged in|/login|login required|invalid (api key|token|credentials)|"
                   r"authentication[ _](failed|error|required)|unauthori[sz]ed|\b401\b|"
                   r"token (has )?expired|please (log|sign) ?in|not authenticated", re.I)

TASK_PROMPT = """You are working in a copy of a repository, in the current directory.

Task: make the following true of the repository. It describes the result you are to produce, not what is there
now; files and functions it names may not exist yet, and creating them is part of the task.
{task}

Rules:
- Make the smallest change that completes the task.
- Do not edit or delete tests or CI configuration. Loopn runs its own checks on your result.
- Do not run git commands. Do not push anything.
- When the work is done, stop.
"""

FEEDBACK = """
A previous attempt at this task was rejected by an independent check.
Reason: {reason}
Test output:
{output}
{previous}Fix the cause. Do not work around the check.
"""

PREVIOUS = """The change that attempt made, as a diff against the original (start from it or replace it):
{diff}
"""


_EFFORT = re.compile(r"[a-z][a-z0-9_-]{0,15}")


def check_effort(effort):
    """The reasoning effort to ask for (such as low, medium or high), or None for the CLI's own default.

    The levels differ between CLIs and models and change over time, so only the shape is checked here;
    the CLI says when it does not know a level.
    """
    if effort is None or effort == "":
        return None
    if not isinstance(effort, str) or not _EFFORT.fullmatch(effort):
        raise ValueError("effort must be a single lowercase word such as low, medium or high")
    return effort


def task_prompt(task, feedback=None):
    """The prompt for one attempt: the task, and what the previous attempt got wrong when there was one."""
    text = TASK_PROMPT.format(task=task.strip())
    if feedback:
        diff = feedback.get("diff") or ""
        text += FEEDBACK.format(reason=feedback.get("reason") or "", output=feedback.get("test_output") or "(none)",
                                previous=PREVIOUS.format(diff=diff) if diff else "")
    return text


def parse_result(output):
    """The CLI's final result object, or None. It is the last `result` line, in json and in stream-json output."""
    for line in reversed(output.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict) and value.get("type") == "result":
                return value
    return None


def classify(code, output):
    """Map an exit code and output to an adapter Result."""
    if code == 124:
        return Result(TIMEOUT, "agent ran out of time")
    result = parse_result(output)
    if code == 0 and result is not None and not result.get("is_error"):
        return Result(OK, str(result.get("result") or "")[:500])
    said = str(result.get("result") or result.get("subtype") or "").strip() if result else ""
    text = said + "\n" + output[-2000:]          # what is searched; what is reported is `said`, not the raw output
    if _QUOTA.search(text):
        return Result(QUOTA_EXHAUSTED, (said or text.strip())[:300])
    if _AUTH.search(text):
        return Result(AUTH_EXPIRED, (said or text.strip())[:300])
    if result is not None:
        return Result(FAILED, (said or text.strip())[:300])
    return Result(CRASHED, "exit %s: %s" % (code, output.strip()[-300:]))


class ClaudeAdapter:
    name = "claude"

    def __init__(self, runner, *, binary=None, config_dir, model=None, effort=None, stream=True, allow_unsandboxed=False):
        if not runner.isolated and not allow_unsandboxed:
            raise ValueError("the Claude Code adapter only runs inside the sandbox")
        self.runner = runner
        self.configured = binary         # the path the settings name, if any; it is looked for again on every run
        self.config_dir = Path(config_dir).expanduser().resolve()
        self.model = model
        self.effort = check_effort(effort)
        self.stream = stream             # stream-json lets the live view follow the run; the result line is the same
        self.on_limits = None            # called with each reading of the login's limits a run reports (limits.py)

    @property
    def binary(self):
        """The CLI, found again each time (see logins.find_binary). Raises NotInstalled when there is none."""
        from ..logins import find_binary            # logins imports the adapters
        found = find_binary("claude", self.configured)
        if found is None:
            raise NotInstalled("Claude Code was not found: not at %s, not on PATH, not in ~/.local/bin, and not "
                               "unpacked by the Claude desktop app" % (self.configured or "a path in the settings"))
        return found.resolve()

    def ask(self, workspace, prompt, *, timeout, writable=True, schema=None):
        """One non-interactive CLI run. Returns (exit_code, output)."""
        argv = [self.binary, "-p", "--output-format", "stream-json" if self.stream else "json",
                "--permission-mode", "bypassPermissions", "--no-session-persistence"]
        if self.stream:
            argv.append("--verbose")                       # the CLI refuses stream-json in print mode without it
        if self.model:
            argv += ["--model", self.model]
        if self.effort:
            argv += ["--effort", self.effort]
        if schema is not None:
            argv += ["--json-schema", json.dumps(schema)]
        code, output = self.runner.run(argv, cwd=workspace, timeout=timeout, network="https",
                                       ro=[self.binary.parent], rw=[(self.config_dir, HOME + "/.claude")], env=self._env(),
                                       stdin=prompt, capture=400_000, writable=writable)
        self._report(output)
        return code, output

    def _env(self):
        # In the sandbox the login directory is mounted at a fixed place; unsandboxed (tests only) it is where it is.
        return {"CLAUDE_CONFIG_DIR": HOME + "/.claude" if self.runner.isolated else str(self.config_dir),
                "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}

    def _report(self, output):
        """Hand the limits the run reported to whoever keeps them. Never fails the run."""
        if self.on_limits is None:
            return
        try:
            reading = limits.from_claude_run(output)
            if reading:
                self.on_limits(reading)
        except Exception:
            pass

    def run(self, workspace, *, task_id, attempt, prompt, timeout, feedback=None):
        try:
            code, output = self.ask(workspace, task_prompt(prompt, feedback), timeout=timeout)
        except NotInstalled as exc:
            return Result(NOT_INSTALLED, str(exc))
        return missing_cli(code, output) or classify(code, output)

    def structured(self, workspace, prompt, schema, *, timeout, writable=True):
        """One run that must answer with an object matching `schema` (planner and tester use this).

        Raises AdapterUnavailable when the CLI is out of quota or logged out, ValueError for any other failure.
        """
        try:
            code, output = self.ask(workspace, prompt, timeout=timeout, writable=writable, schema=schema)
        except NotInstalled as exc:
            raise AdapterUnavailable(NOT_INSTALLED, str(exc)) from None
        result = parse_result(output)
        if code != 0 or result is None or result.get("is_error"):
            outcome = missing_cli(code, output) or classify(code, output)
            if outcome.status in ADAPTER_UNAVAILABLE:
                raise AdapterUnavailable(outcome.status, outcome.detail)
            raise ValueError("run failed: " + output.strip()[-200:])
        value = result.get("structured_output")
        if value is None:
            value = json.loads(str(result.get("result") or ""))
        if not isinstance(value, dict):
            raise ValueError("the answer is not a JSON object")
        return value

    def probe(self):
        """(ok, detail): can the CLI start inside the sandbox, and has it a login? Costs no model call."""
        with tempfile.TemporaryDirectory(prefix="loopn-probe-") as scratch:
            try:
                code, output = self.runner.run([self.binary, "--version"], cwd=scratch, timeout=30, capture=2000,
                                               ro=[self.binary.parent], writable=False)
            except OSError as exc:
                return False, str(exc)
            if code != 0:
                return False, output.strip()[-200:]
            if not self.signed_in(scratch):
                return False, ("%s starts, but has no login in %s: sign in from the dashboard's Agents page, or run "
                               "`claude` once and sign in with /login"
                               % (output.strip()[-80:], self.config_dir))
        return True, output.strip()[-200:]

    def auth_status(self, scratch):
        """What `claude auth status` says (a dict), or None when it says nothing readable."""
        try:
            code, output = self.runner.run([self.binary, "auth", "status"], cwd=scratch, timeout=30, capture=4000,
                                           ro=[self.binary.parent], rw=[(self.config_dir, HOME + "/.claude")],
                                           env=self._env(), writable=False)
            status = json.loads(output[output.index("{"):output.rindex("}") + 1])
        except (OSError, ValueError):
            return None
        return status if isinstance(status, dict) else None

    def signed_in(self, scratch):
        """False when `claude auth status` says there is no login; True otherwise, also when it cannot tell."""
        status = self.auth_status(scratch)    # None from an older CLI without `auth status`: the first real call will say
        return not (status is not None and status.get("loggedIn") is False)

    def read_limits(self):
        """The login's plan and the windows of its limits, from `auth status` and `/usage`; None when neither says.

        Neither calls a model, so reading costs nothing of the subscription."""
        with tempfile.TemporaryDirectory(prefix="loopn-limits-") as scratch:
            status = self.auth_status(scratch) or {}
            if status.get("loggedIn") is False:
                return None
            try:
                code, output = self.runner.run(
                    [self.binary, "-p", "--output-format", "json", "--no-session-persistence"], cwd=scratch, timeout=60,
                    network="https", ro=[self.binary.parent], rw=[(self.config_dir, HOME + "/.claude")], env=self._env(),
                    stdin="/usage", capture=20_000, writable=False)
            except OSError:
                return None
        result = parse_result(output)
        reading = limits.from_claude_usage(str(result.get("result") or "") if result else "", time.time())
        plan = status.get("subscriptionType")
        plan = plan[:20] if isinstance(plan, str) and plan.strip() else None
        if reading is None and plan is None:
            return None
        return {"plan": plan, "windows": (reading or {}).get("windows", [])}
