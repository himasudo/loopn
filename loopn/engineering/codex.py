"""Pinned Codex invocation contract and bounded, untrusted JSONL ingestion.

This module never spawns Codex, reads auth files, sources profiles or calls an
API. Invocation plans are not runnable authority; the native backend is closed.
"""
from dataclasses import dataclass, field
import json
import re

from .contracts import BoundaryError, Envelope
from loopn.store import fingerprint


MAX_STREAM = 1024 * 1024
MAX_LINE = 64 * 1024
MAX_EVENTS = 4096
# Pinned 0.163.0 ThreadItemDetails discriminators. Error items also carry CLI
# warnings/config diagnostics; none may be discarded into a ready report.
# This admits labels for advisory ingestion, not tool execution authority or
# evidence that any command, file change or reported test actually succeeded.
ITEM_TYPES = frozenset({
    "agent_message", "reasoning", "command_execution", "file_change",
    "mcp_tool_call", "collab_tool_call", "web_search", "todo_list",
})
REPORT_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "status": {"type": "string", "enum": ["ready", "needs_decision", "failed"]},
        "summary": {"type": "string", "maxLength": 4000},
        "risks": {"type": "array", "maxItems": 20, "items": {"type": "string", "maxLength": 1000}},
        "tests_reported": {"type": "array", "maxItems": 30, "items": {"type": "string", "maxLength": 1000}},
    },
    "required": ["status", "summary", "risks", "tests_reported"],
}


class Redactor:
    """Defense in depth; raw event/command streams are never persisted here."""
    def __init__(self, canaries=()):
        self.canaries = tuple(canaries)

    def text(self, value):
        for canary in self.canaries:
            value = value.replace(canary, "[REDACTED]")
        value = re.sub(r"(?:gh[pousr]_[A-Za-z0-9_]{16,}|github_pat_[A-Za-z0-9_]{16,}|sk-[A-Za-z0-9_-]{16,})", "[REDACTED]", value)
        value = re.sub(r"(?is)-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----", "[REDACTED]", value)
        value = re.sub(r"(?i)(?:authorization|access_token|refresh_token|api_key)\s*[:=]\s*[^\s,;]+", "[REDACTED]", value)
        # Strip terminal/control escape characters. Frontends must still escape
        # text; this is not HTML sanitization or complete secret detection.
        return "".join(ch for ch in value if ch in "\n\t" or (ord(ch) >= 32 and ord(ch) != 127))


@dataclass(frozen=True)
class Invocation:
    envelope_digest: str
    cli_version: str
    argv: tuple[str, ...]
    stdin: bytes = field(repr=False)
    session_id: str | None = None


def plan(envelope: Envelope, *, cli_version, prompt, session_id=None):
    if not isinstance(cli_version, str) or not re.fullmatch(r"\d+\.\d+\.\d+", cli_version):
        raise BoundaryError("explicit installed CLI version required")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode()) > MAX_LINE:
        raise BoundaryError("bounded task prompt required")
    if session_id is not None:
        # Resume is intentionally a separate, unimplemented native contract;
        # never fall back to --last or silently start a fresh billable session.
        raise BoundaryError("native exact-session resume requires separate compatibility evidence")
    argv = (
        "codex", "exec", "--ignore-user-config", "--ignore-rules",
        "--json", "--sandbox", "workspace-write", "--skip-git-repo-check",
        "--output-schema", "/policy/report.schema.json",
        "--output-last-message", "/out/report.json",
        "-c", 'approval_policy="never"', "-c", "sandbox_workspace_write.network_access=false", "-",
    )
    # Capability of every flag, including config/rule isolation, still has to
    # be established for this exact installed version before native launch.
    return Invocation(envelope.identity, cli_version, argv, prompt.encode())


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise BoundaryError("duplicate JSON field")
        result[key] = value
    return result


def strict_json(raw):
    try:
        return json.loads(raw, object_pairs_hook=_unique_object,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise BoundaryError("invalid bounded JSON") from None


@dataclass(frozen=True)
class AgentResult:
    session_id: str
    status: str
    summary: str
    risks: tuple[str, ...]
    tests_reported: tuple[str, ...]
    event_count: int
    unknown_events: int
    report_digest: str
    provenance: str = "agent_reported"


def parse_result(stream: bytes, final_report: bytes, *, exit_code, redactor=None):
    if (type(exit_code) is not int or exit_code != 0 or not isinstance(stream, bytes)
            or not isinstance(final_report, bytes) or len(stream) > MAX_STREAM
            or len(final_report) > MAX_LINE):
        raise BoundaryError("agent process or output bound failed")
    lines = stream.splitlines()
    if not lines or len(lines) > MAX_EVENTS or any(not line or len(line) > MAX_LINE for line in lines):
        raise BoundaryError("invalid JSONL framing or event bound")
    session, started, completed, unknown = None, False, False, 0
    for line in lines:
        event = strict_json(line)
        if not isinstance(event, dict):
            raise BoundaryError("event must be an object")
        kind = event.get("type")
        if completed:
            raise BoundaryError("event after terminal turn")
        if kind == "thread.started":
            value = event.get("thread_id")
            if session is not None or started or not isinstance(value, str) or not re.fullmatch(r"[0-9a-f-]{16,80}", value):
                raise BoundaryError("invalid or duplicate session identity")
            session = value
        elif kind == "turn.started":
            if session is None or started:
                raise BoundaryError("invalid turn start")
            started = True
        elif kind == "turn.completed":
            if not started:
                raise BoundaryError("completion without a started turn")
            completed = True
        elif kind in ("turn.failed", "error"):
            raise BoundaryError("agent reported a failed turn")
        elif kind in ("item.started", "item.updated", "item.completed"):
            if not started or not isinstance(event.get("item"), dict):
                raise BoundaryError("item outside a started turn")
            item_kind = event["item"].get("type")
            if item_kind == "error":
                # Pinned CLI diagnostics can accompany exit zero and a
                # completed turn. Keep their free-text messages out of errors.
                raise BoundaryError("agent emitted a diagnostic item")
            if not isinstance(item_kind, str) or item_kind not in ITEM_TYPES:
                raise BoundaryError("unsupported agent item contract")
            # Command text, stdout, reasoning, MCP payloads and arbitrary event
            # fields are not retained as logs or accepted as observed evidence.
        else:
            unknown += 1
    if not completed or unknown:
        raise BoundaryError("missing terminal semantics or unsupported event contract")
    report = strict_json(final_report)
    if not isinstance(report, dict) or set(report) != set(REPORT_SCHEMA["required"]):
        raise BoundaryError("final report schema mismatch")
    if report["status"] not in ("ready", "needs_decision", "failed"):
        raise BoundaryError("invalid final report status")
    if not isinstance(report["summary"], str) or not report["summary"].strip() or len(report["summary"]) > 4000:
        raise BoundaryError("invalid final report summary")
    for key, count in (("risks", 20), ("tests_reported", 30)):
        value = report[key]
        if not isinstance(value, list) or len(value) > count or any(not isinstance(x, str) or len(x) > 1000 for x in value):
            raise BoundaryError("invalid final report list")
    clean = redactor or Redactor()
    safe = {key: clean.text(value) if isinstance(value, str) else [clean.text(x) for x in value]
            for key, value in report.items()}
    return AgentResult(session, safe["status"], safe["summary"], tuple(safe["risks"]),
                       tuple(safe["tests_reported"]), len(lines), unknown, fingerprint(safe))
