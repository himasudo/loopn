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
NOT_INSTALLED = "not_installed"
STATUSES = (OK, FAILED, TIMEOUT, CRASHED, AUTH_EXPIRED, QUOTA_EXHAUSTED, NOT_INSTALLED)

# The agent itself is unavailable (out of quota, logged out, or its CLI cannot be found); the task did nothing wrong.
ADAPTER_UNAVAILABLE = (AUTH_EXPIRED, QUOTA_EXHAUSTED, NOT_INSTALLED)
# What the sandbox says when a path it was asked to show the agent is not there, such as a CLI that was moved.
_MISSING_PATH = "Can't find source path"


class NotInstalled(FileNotFoundError):
    """The agent's CLI is not where it was, nor anywhere it is looked for."""


def missing_cli(code, output):
    """A Result saying the CLI is gone, when the run failed because the sandbox could not find it; else None."""
    if code != 0 and _MISSING_PATH in (output or ""):
        return Result(NOT_INSTALLED, " ".join(output.split())[-300:])
    return None


@dataclass(frozen=True)
class Result:
    status: str
    detail: str = ""

    def __post_init__(self):
        if self.status not in STATUSES:
            raise ValueError("unknown adapter status: " + self.status)


class AdapterUnavailable(Exception):
    """Raised by an agent that cannot be used for now. The request itself is not at fault."""

    def __init__(self, status, detail=""):
        super().__init__("%s: %s" % (status, detail) if detail else status)
        self.status, self.detail = status, detail
