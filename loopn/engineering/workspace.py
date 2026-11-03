"""Compatibility re-export. The implementation lives in loopn.sandbox.workspace."""
from loopn.sandbox.workspace import (
    MAX_FILES, MAX_BYTES, MAX_FILE_BYTES, MAX_DEPTH, POLICY_CEILINGS,
    SourcePolicy, DEFAULT_SOURCE_POLICY, source_policy, ReviewRequired,
    safe_path, secret_candidate, git_hash, SourceFile, _tree, _check_layout,
    FrozenTree, capture, protected_path, PathPolicy, Candidate,
    freeze_candidate, gate_change, BoundaryError, Envelope, StopObservation,
)

__all__ = [
    "MAX_FILES", "MAX_BYTES", "MAX_FILE_BYTES", "MAX_DEPTH", "POLICY_CEILINGS",
    "SourcePolicy", "DEFAULT_SOURCE_POLICY", "source_policy", "ReviewRequired",
    "safe_path", "secret_candidate", "git_hash", "SourceFile", "_tree", "_check_layout",
    "FrozenTree", "capture", "protected_path", "PathPolicy", "Candidate",
    "freeze_candidate", "gate_change", "BoundaryError", "Envelope", "StopObservation",
]
