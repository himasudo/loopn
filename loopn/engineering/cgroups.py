"""Compatibility re-export. The implementation lives in loopn.sandbox.cgroup."""
from loopn.sandbox.cgroup import (
    CGROUP2_MAGIC, SCHEMA, CgroupPolicy, parse_events, _cgfs, _boot, _read, _write,
    _self_group, KernelCgroups, CleanupReceipt, CgroupRegistry,
    BoundaryError, digest, opaque_id, require_native_execution, strict_json,
    encode, fingerprint, _directory,
)

__all__ = [
    "CGROUP2_MAGIC", "SCHEMA", "CgroupPolicy", "parse_events", "_cgfs", "_boot", "_read", "_write",
    "_self_group", "KernelCgroups", "CleanupReceipt", "CgroupRegistry",
    "BoundaryError", "digest", "opaque_id", "require_native_execution", "strict_json",
    "encode", "fingerprint", "_directory",
]
