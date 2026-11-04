"""Durable, fail-closed M1 store package.

Compatibility surface of the former single-file ``loopn/store.py``.
"""
from __future__ import annotations

import os  # noqa: F401  (``loopn.store.os`` is patched by existing tests)

from ..domain import InvalidManifest, encode, fingerprint, validate_manifest
from ..migrations import BASELINE_SCHEMA, MigrationError, migrate
from .base import BusyController, Conflict, LeaseStore, LifecycleStore, Store
from .sqlite import SCHEMA, SQLiteStore

__all__ = ["Store", "LeaseStore", "LifecycleStore", "SQLiteStore", "Conflict", "BusyController", "InvalidManifest",
           "encode", "fingerprint", "validate_manifest", "SCHEMA", "BASELINE_SCHEMA",
           "MigrationError", "migrate"]


def __getattr__(name):
    # Compatibility export: Controller lives in loopn.controller, which imports
    # this package, so resolve it lazily to avoid a circular import.
    if name == "Controller":
        from ..controller import Controller
        return Controller
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
