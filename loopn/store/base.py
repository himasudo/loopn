"""Store protocol and shared storage exceptions (imports nothing from Loopn)."""
from __future__ import annotations

from typing import Protocol, runtime_checkable


class Conflict(RuntimeError):
    pass


class BusyController(Conflict):
    pass


@runtime_checkable
class Store(Protocol):
    """Durable storage contract used by the controller and its journals.

    ``tx`` yields a cursor inside one atomic transaction (commit on success,
    rollback on any exception). ``event`` appends to the journal through that
    cursor so a mutation and its event commit together.
    """
    generation: int

    def tx(self): ...

    def event(self, cursor, entity, ident, action, details): ...

    def read(self, table): ...

    def backup(self, destination): ...

    def close(self): ...


@runtime_checkable
class VerdictStore(Protocol):
    """Optional extension: a Store that can explicitly activate durable verdict storage.

    Activation is never implicit; opening a store leaves baseline-v1 and legacy journal
    databases exactly as they were.
    """
    def activate_verdicts(self): ...

    def verdicts_active(self): ...


@runtime_checkable
class LeaseStore(Protocol):
    """Optional extension: explicitly activated repository-scoped leases with store-assigned fences.

    Activation is never implicit and is refused while unresolved legacy execution state exists.
    """
    def activate_leases(self): ...

    def leases_active(self): ...

    def register_worker(self, worker_id): ...

    def claim(self, task_id, worker_id, *, repository_id, ttl): ...

    def heartbeat(self, attempt_id, worker_id, fence, *, ttl): ...

    def release(self, attempt_id, worker_id, fence, *, outcome): ...
