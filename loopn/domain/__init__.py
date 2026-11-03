"""Dependency-free domain logic (no storage or engineering imports)."""
from .canonical import encode, fingerprint
from .manifest import InvalidManifest, validate_manifest
from .states import cancellation_target, fake_completion_state, is_cancel_noop

__all__ = ["encode", "fingerprint", "InvalidManifest", "validate_manifest",
           "cancellation_target", "fake_completion_state", "is_cancel_noop"]
