"""Agent adapter interface: request, abstract adapter and exceptions.

The interface is the only seam through which an agent may be asked to work.
It has no Store or Controller dependency. Nothing here authorizes native execution.
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass
import math

from ..engineering.codex import AgentResult


class AdapterError(Exception):
    """The adapter could not produce a usable result."""


class AdapterTimeout(AdapterError):
    """The agent exceeded the request timeout."""


class AdapterMalformedResult(AdapterError):
    """The agent output violated the bounded result contract."""


@dataclass(frozen=True)
class AdapterRequest:
    task_id: str
    prompt: str
    timeout_seconds: float

    def __post_init__(self):
        if (not isinstance(self.task_id, str) or not self.task_id or not isinstance(self.prompt, str)
                or type(self.timeout_seconds) not in (int, float) or not math.isfinite(self.timeout_seconds)
                or self.timeout_seconds <= 0):
            raise ValueError("task id, prompt and a positive finite timeout are required")


class AgentAdapter(ABC):
    @abstractmethod
    def run(self, request: AdapterRequest) -> AgentResult:
        """Return a validated advisory result or raise an AdapterError."""
