"""Deterministic, side-effect-free mock adapter.

The mock never spawns a process, reads a credential or touches the network, and
never sleeps: elapsed time is declared by the script and compared with the
request timeout. Mock output goes through the same bounded Codex JSONL parser
as native output (loopn.engineering.codex.parse_result), so malformed results
fail identically. Nothing here authorizes native execution.
"""
from dataclasses import dataclass
import json

from ..engineering.codex import parse_result
from ..engineering.contracts import BoundaryError
from .base import AdapterError, AdapterMalformedResult, AdapterRequest, AdapterTimeout, AgentAdapter


def codex_stream(status="ready", summary="done", risks=(), tests_reported=(), *, session="0123456789abcdef"):
    """Build a well-formed (stream, final_report) byte pair for the mock."""
    events = [{"type": "thread.started", "thread_id": session}, {"type": "turn.started"},
              {"type": "item.completed", "item": {"type": "agent_message", "text": summary}},
              {"type": "turn.completed"}]
    report = {"status": status, "summary": summary, "risks": list(risks), "tests_reported": list(tests_reported)}
    return "\n".join(json.dumps(e) for e in events).encode(), json.dumps(report).encode()


@dataclass(frozen=True)
class MockOutcome:
    """One scripted reply. `elapsed` is declared, never waited."""
    stream: bytes = b""
    final_report: bytes = b""
    exit_code: int = 0
    elapsed: float = 0.0
    error: str | None = None


class MockAdapter(AgentAdapter):
    """Replays scripted outcomes in order; identical script gives identical results."""

    def __init__(self, outcomes=None):
        self._outcomes = list(outcomes) if outcomes is not None else [MockOutcome(*codex_stream())]
        self.requests = []

    def run(self, request):
        if not isinstance(request, AdapterRequest):
            raise TypeError("AdapterRequest required")
        self.requests.append(request)
        if not self._outcomes:
            raise AdapterError("mock script exhausted")
        outcome = self._outcomes.pop(0)
        if outcome.elapsed > request.timeout_seconds:
            raise AdapterTimeout("agent exceeded %s seconds" % request.timeout_seconds)
        if outcome.error is not None:
            raise AdapterError(outcome.error)
        try:
            return parse_result(outcome.stream, outcome.final_report, exit_code=outcome.exit_code)
        except BoundaryError as exc:
            raise AdapterMalformedResult(str(exc)) from None
