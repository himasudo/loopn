"""Pure task transition decisions (standard library only; no storage)."""
from __future__ import annotations

FAKE_OUTCOMES = ("passed", "failed", "cancelled")
CANCEL_IDEMPOTENT_STATES = ("CANCELLED", "COMPLETED", "STOPPING")
CANCEL_IMMEDIATE_STATES = ("QUEUED", "BLOCKED", "AWAITING_MERGE", "BLOCKED_RECONCILIATION")


def cancellation_target(state):
    """Return the task state a cancel request leads to, or None if unsupported.

    Terminal/stopping states map to themselves (idempotent: caller must not
    write or emit an event when the result equals ``state`` for these).
    """
    if state in CANCEL_IDEMPOTENT_STATES:
        return state
    if state == "ACTIVE":
        return "STOPPING"
    if state in CANCEL_IMMEDIATE_STATES:
        return "CANCELLED"
    return None


def is_cancel_noop(state):
    """True when cancelling ``state`` changes nothing and emits no event."""
    return state in CANCEL_IDEMPOTENT_STATES


def fake_completion_state(outcome, task_kind, task_state, unauthorized):
    """Task state after a fake attempt finishes.

    Precedence: cancelled outcome or STOPPING task -> CANCELLED; then
    unauthorized -> BLOCKED; then passed code task -> AWAITING_MERGE;
    other passed -> COMPLETED; anything else -> BLOCKED.
    """
    if outcome == "cancelled" or task_state == "STOPPING":
        return "CANCELLED"
    if unauthorized:
        return "BLOCKED"
    if outcome == "passed":
        return "AWAITING_MERGE" if task_kind == "code" else "COMPLETED"
    return "BLOCKED"
