"""Codex CLI adapter: runs `codex exec` inside the sandbox, on the owner's own ChatGPT login.

The CLI gets the workspace (read-write for a task, read-only for planning), its own login
directory, and outbound TCP 443. It gets no GitHub token and no other part of the host.
Loopn does not read or copy the login; it mounts the directory the vendor CLI already uses.

Codex has a sandbox of its own, and it does not nest inside ours, so it is switched off:
the bubblewrap sandbox around it is the boundary. For that reason the adapter, like the
Claude one, refuses to run outside the sandbox.
"""
from __future__ import annotations

import json
from pathlib import Path
import platform
import re
import shutil
import sys
import tempfile

from .. import limits
from ..sandbox import HOME
from .base import (ADAPTER_UNAVAILABLE, AUTH_EXPIRED, CRASHED, FAILED, OK, QUOTA_EXHAUSTED, TIMEOUT,
                   AdapterUnavailable, Result, missing_cli)
from .claude import check_effort, task_prompt

_QUOTA = re.compile(r"usage[ _]limit|rate[ _]limit|quota|out of (credits|usage)|limit reached|credit balance|"
                    r"try again at|\b429\b|overloaded", re.I)
_AUTH = re.compile(r"not logged in|logged out|codex login|login required|invalid (api key|token|credentials)|"
                   r"authentication[ _](failed|error|required)|unauthori[sz]ed|\b401\b|token (has )?expired|"
                   r"refresh token|sign(ing)? in again|log out and sign in|please (log|sign) ?in|not authenticated",
                   re.I)

# Keywords the strict structured-output mode of the API may refuse. Loopn checks counts and shapes itself.
_UNSUPPORTED = ("minItems", "maxItems", "minLength", "maxLength", "pattern", "format", "minimum", "maximum",
                "uniqueItems", "default")


def offered_models(config_dir):
    """The models Codex was told this login can use, from the list it keeps in its config directory; [] if none.

    A ChatGPT plan offers only some models (Plus has fewer than Pro), and Codex refreshes the list when it starts.
    """
    try:
        data = json.loads((Path(config_dir).expanduser() / "models_cache.json").read_text(encoding="utf-8"))
        return [model["slug"] for model in data.get("models", [])
                if isinstance(model, dict) and isinstance(model.get("slug"), str)]
    except (OSError, ValueError, AttributeError):
        return []


def strict_schema(schema):
    """A copy of the schema without keywords the API's strict mode may reject."""
    if isinstance(schema, dict):
        return {key: strict_schema(value) for key, value in schema.items() if key not in _UNSUPPORTED}
    if isinstance(schema, list):
        return [strict_schema(value) for value in schema]
    return schema


def events(output):
    """The JSON events in the CLI's output, in order. Other lines (warnings, log lines) are ignored."""
    found = []
    for line in output.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict) and isinstance(value.get("type"), str):
                found.append(value)
    return found


def messages(found):
    """The agent's messages, in order. Older CLI versions called them assistant_message."""
    texts = []
    for event in found:
        item = event.get("item")
        if event["type"] == "item.completed" and isinstance(item, dict):
            if (item.get("type") or item.get("item_type")) in ("agent_message", "assistant_message"):
                if isinstance(item.get("text"), str):
                    texts.append(item["text"])
    return texts


def failure(found):
    """Why the run failed, from its own events, or "" when it says nothing."""
    for event in reversed(found):
        if event["type"] == "turn.failed":
            error = event.get("error")
            return str(error.get("message") if isinstance(error, dict) else error or "")
    for event in reversed(found):
        text = str(event.get("message") or "")
        if event["type"] == "error" and text and not text.startswith("Reconnecting"):
            return text
    return ""


def classify(code, output):
    """Map an exit code and output to an adapter Result."""
    if code == 124:
        return Result(TIMEOUT, "agent ran out of time")
    found = events(output)
    kinds = [event["type"] for event in found]
    if code == 0 and "turn.completed" in kinds and "turn.failed" not in kinds:
        said = messages(found)
        return Result(OK, (said[-1] if said else "")[:500])
    reason = failure(found)
    text = reason or output[-2000:]
    if _QUOTA.search(text):
        return Result(QUOTA_EXHAUSTED, text.strip()[:300])
    if _AUTH.search(text):
        return Result(AUTH_EXPIRED, text.strip()[:300])
    if found:
        return Result(FAILED, (reason or "exit %s without a completed turn" % code).strip()[:300])
    return Result(CRASHED, "exit %s: %s" % (code, output.strip()[-300:]))


def native_binary(path):
    """The static executable to run. npm installs a Node launcher and the sandbox has no Node, so use what it starts."""
    path = Path(path).expanduser().resolve()
    try:
        with open(path, "rb") as handle:
            first = handle.read(128).split(b"\n")[0]
    except OSError:
        return path                                    # missing or unreadable: the probe and the first run say so
    if not (first.startswith(b"#!") and b"node" in first):
        return path
    package = path.parent.parent                       # <prefix>/node_modules/@openai/codex
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(platform.machine().lower(), "")
    for base in (package / "node_modules" / "@openai", package.parent):
        for found in sorted(base.glob("codex-*%s/vendor/*/bin/codex" % ("-" + arch if arch else ""))):
            return found.resolve()
    raise ValueError("%s is a Node launcher and its platform package was not found next to it; "
                     "set binary to the native codex executable" % path)


class CodexAdapter:
    name = "codex"

    def __init__(self, runner, *, binary, config_dir, model=None, effort=None, args=(), allow_unsandboxed=False):
        if not runner.isolated and not allow_unsandboxed:
            raise ValueError("the Codex adapter only runs inside the sandbox")
        self.runner = runner
        self.binary = native_binary(binary)
        self.config_dir = Path(config_dir).expanduser().resolve()
        self.model = model
        self.effort = check_effort(effort)
        self.args = [str(arg) for arg in args]
        # The vendor layout is <root>/bin/codex with helpers (ripgrep) in <root>/codex-path; mount the root.
        root = self.binary.parent.parent
        self.root = root if (root / "codex-path").is_dir() else self.binary.parent
        self.helpers = root / "codex-path" if (root / "codex-path").is_dir() else None

    def _env(self):
        # In the sandbox the login directory is mounted at a fixed place; unsandboxed (tests only) it is where it is.
        env = {"CODEX_HOME": HOME + "/.codex" if self.runner.isolated else str(self.config_dir)}
        if self.helpers is not None:
            env["PATH"] = "%s:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin" % self.helpers
        return env

    def ask(self, workspace, prompt, *, timeout, writable=True, schema=None):
        """One non-interactive CLI run. Returns (exit_code, output)."""
        argv = [self.binary, "exec", "--json", "--color", "never", "--skip-git-repo-check", "--ephemeral",
                "--ignore-user-config", "--dangerously-bypass-approvals-and-sandbox"]
        if self.model:
            argv += ["-m", self.model]
        if self.effort:
            argv += ["-c", 'model_reasoning_effort="%s"' % self.effort]
        argv += self.args
        ro, scratch = [self.root], None
        try:
            if schema is not None:
                scratch = tempfile.mkdtemp(prefix="loopn-schema-")
                Path(scratch, "schema.json").write_text(json.dumps(strict_schema(schema)))
                argv += ["--output-schema", str(Path(scratch, "schema.json"))]
                ro.append(scratch)
            argv.append("-")                                   # the prompt comes on stdin
            return self.runner.run(argv, cwd=workspace, timeout=timeout, network="https", ro=ro,
                                   rw=[(self.config_dir, HOME + "/.codex")], env=self._env(),
                                   stdin=prompt, capture=400_000, writable=writable)
        finally:
            if scratch is not None:
                shutil.rmtree(scratch, ignore_errors=True)

    def run(self, workspace, *, task_id, attempt, prompt, timeout, feedback=None):
        code, output = self.ask(workspace, task_prompt(prompt, feedback), timeout=timeout)
        return missing_cli(code, output) or classify(code, output)

    def structured(self, workspace, prompt, schema, *, timeout, writable=True):
        """One run that must answer with an object matching `schema` (planner and tester use this).

        Raises AdapterUnavailable when the CLI is out of quota or logged out, ValueError for any other failure.
        """
        code, output = self.ask(workspace, prompt, timeout=timeout, writable=writable, schema=schema)
        outcome = missing_cli(code, output) or classify(code, output)
        if outcome.status in ADAPTER_UNAVAILABLE:
            raise AdapterUnavailable(outcome.status, outcome.detail)
        if outcome.status != OK:
            raise ValueError("run failed: %s %s" % (outcome.status, outcome.detail))
        for text in reversed(messages(events(output))):
            try:
                value = json.loads(text)
            except ValueError:
                continue
            if isinstance(value, dict):
                return value
        raise ValueError("the agent gave no JSON object")

    def read_limits(self):
        """The login's plan and the windows of its limits, from `codex app-server`; None when it does not say.

        It calls no model, so reading costs nothing of the subscription."""
        python = getattr(self.runner, "python", None) or sys.executable
        with tempfile.TemporaryDirectory(prefix="loopn-limits-") as scratch:
            try:
                code, output = self.runner.run([python, "-I", "-c", limits.CODEX_DRIVER, self.binary, "20"], cwd=scratch,
                                               timeout=40, network="https", ro=[self.root],
                                               rw=[(self.config_dir, HOME + "/.codex")], env=self._env(),
                                               capture=40_000, writable=False)
            except OSError:
                return None
        return limits.from_codex(limits.codex_answer(output))

    def model_warning(self):
        """Why the configured model may be refused, or None: Codex did not list it for this login."""
        offered = offered_models(self.config_dir)
        if self.model and offered and self.model not in offered:
            return "model %s is not among those Codex lists for this login (%s)" % (self.model, ", ".join(offered))
        return None

    def probe(self):
        """(ok, detail): can the CLI start inside the sandbox? Costs no model call."""
        with tempfile.TemporaryDirectory(prefix="loopn-probe-") as scratch:
            # An empty CODEX_HOME: the version needs no login, and without one Codex warns that the path is missing.
            home = Path(scratch, "codex-home")
            home.mkdir()
            env = {**self._env(), "CODEX_HOME": HOME + "/.codex" if self.runner.isolated else str(home)}
            try:
                code, output = self.runner.run([self.binary, "--version"], cwd=scratch, timeout=30, capture=2000,
                                               ro=[self.root], rw=[(home, HOME + "/.codex")], env=env, writable=False)
                if code != 0:
                    return False, output.strip()[-200:]
                status, said = self.runner.run([self.binary, "login", "status"], cwd=scratch, timeout=30, capture=2000,
                                               ro=[self.root], rw=[(self.config_dir, HOME + "/.codex")],
                                               env=self._env(), writable=False)
            except OSError as exc:
                return False, str(exc)
        if status != 0 and "not logged in" in said.lower():
            return False, ("%s starts, but has no login in %s: sign in from the dashboard's Agents page, or run "
                           "`codex login`" % (output.strip()[-80:], self.config_dir))
        return True, output.strip()[-200:]
