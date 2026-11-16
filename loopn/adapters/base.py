"""What every agent adapter returns.

An adapter launches one kind of agent in a workspace directory and reports how
the run ended. It never touches the store, Git history or GitHub.
"""
from __future__ import annotations

from dataclasses import dataclass

OK = "ok"
FAILED = "failed"
TIMEOUT = "timeout"
CRASHED = "crashed"
AUTH_EXPIRED = "auth_expired"
QUOTA_EXHAUSTED = "quota_exhausted"
STATUSES = (OK, FAILED, TIMEOUT, CRASHED, AUTH_EXPIRED, QUOTA_EXHAUSTED)

# The adapter itself is unavailable; the task did nothing wrong and keeps its attempt.
ADAPTER_UNAVAILABLE = (AUTH_EXPIRED, QUOTA_EXHAUSTED)


@dataclass(frozen=True)
class Result:
    status: str
    detail: str = ""

    def __post_init__(self):
        if self.status not in STATUSES:
            raise ValueError("unknown adapter status: " + self.status)
