"""Canonical JSON encoding and fingerprints. Standard library only."""
from __future__ import annotations

import hashlib
import json


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)


def fingerprint(obj):
    return hashlib.sha256(encode(obj).encode("utf-8")).hexdigest()
