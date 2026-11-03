"""Passive conversion of configured source bounds to the existing ``SourcePolicy``."""
from loopn.engineering.contracts import BoundaryError
from loopn.sandbox.workspace import SourcePolicy

_FIELDS = ("max_files", "max_file_bytes", "max_total_bytes", "max_directory_entries",
           "max_directories", "allow_binary")


def source_policy_from_config(config) -> SourcePolicy:
    """Convert a ``loopn.config.SourceConfig`` to a ``SourcePolicy``.

    Direct instances are validated: the exact config type is required and every bound is
    checked by ``SourcePolicy`` itself (exact int/bool, 1..ceiling, file <= total), so no
    value is clamped or defaulted. Failures raise ``BoundaryError``. No environment,
    filesystem, subprocess, database or network access; the input is not mutated.
    Lifecycle propagation and runtime consumption of the policy are not wired here.
    """
    kind = type(config)
    if (kind.__module__, kind.__qualname__) != ("loopn.config", "SourceConfig"):
        raise BoundaryError("config must be a SourceConfig")
    return SourcePolicy(**{k: getattr(config, k) for k in _FIELDS})
