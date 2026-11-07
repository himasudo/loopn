"""Immutable scope rules for the revised verification flow (LLD section 18.2).

Pure: no filesystem, environment, subprocess, database or network access. Rules come from trusted
inputs (the approved manifest scope, ``ProjectConfig.protected_paths`` and explicit permissions),
never from a candidate or an adapter report. Unsupported syntax raises ``ScopeError``.
"""
from dataclasses import dataclass, field
from functools import lru_cache

from loopn.store import fingerprint

MAX_RULES = 100
_MAX_PATTERN = 240
_UNSUPPORTED = set("[]{}\\!") | {chr(i) for i in range(32)} | {chr(127)}


class ScopeError(ValueError):
    """Unsupported or malformed scope rule."""


def _allowed(values):
    """Only exact source paths and directory prefixes; no glob syntax in allowed tokens."""
    from loopn.engineering.contracts import BoundaryError
    from loopn.sandbox.workspace import safe_path
    if (type(values) is not tuple or not 1 <= len(values) <= MAX_RULES
            or any(type(x) is not str or not x or any(ch in _UNSUPPORTED or ch in "*?" for ch in x)
                   for x in values)
            or len(set(values)) != len(values)):
        raise ScopeError("invalid allowed scope tokens")
    try:
        for value in values:
            safe_path(value[:-1] if value.endswith("/") else value)
    except BoundaryError as exc:
        raise ScopeError("invalid allowed scope token") from exc
    return values


@lru_cache(maxsize=MAX_RULES * 10)
def _pattern(value):
    """Validate and tokenize a protected glob once. ``**`` must be a whole component."""
    if (type(value) is not str or not value or len(value.encode()) > _MAX_PATTERN
            or value.startswith("/") or ":" in value or any(ch in _UNSUPPORTED for ch in value)):
        raise ScopeError("unsupported protected path pattern")
    parts = value.casefold().split("/")
    if parts[-1] == "":
        parts[-1] = "**"
    if any(part in ("", ".", "..") or part.endswith((".", " "))
           or ("**" in part and part != "**") for part in parts):
        raise ScopeError("unsupported protected path pattern")
    # Adjacent recursive components are equivalent to one and need no extra states.
    return tuple(part for i, part in enumerate(parts) if part != "**" or i == 0 or parts[i - 1] != "**")


def _segment_matches(pattern, text):
    """Match one component in O(len(pattern) * len(text)) time and O(len(text)) space."""
    if not any(ch in pattern for ch in "*?"):
        return pattern == text
    previous = [True] + [False] * len(text)
    for token in pattern:
        current = [previous[0] and token == "*"]
        for i, char in enumerate(text, 1):
            current.append((previous[i] or current[i - 1]) if token == "*"
                           else previous[i - 1] and (token == "?" or token == char))
        previous = current
    return previous[-1]


def _matches(pattern, parts):
    """DP over components, with no recursion or regex backtracking.

    For D path components, P pattern components and component length L, at most P*D states
    are visited; component matching costs at most O(pattern characters * D * L) in total.
    A completed pattern also protects descendants, preserving the literal/glob prefix contract.
    """
    previous = [True] + [False] * len(parts)
    for segment in pattern:
        current = [previous[0] and segment == "**"]
        for i, part in enumerate(parts, 1):
            current.append((previous[i] or current[i - 1]) if segment == "**"
                           else previous[i - 1] and _segment_matches(segment, part))
        previous = current
    return any(previous)


@dataclass(frozen=True, slots=True)
class ScopeRules:
    """Canonical change rules. Enrollment, rather than a candidate, supplies their authority."""
    allowed: tuple
    protected: tuple = ()
    allow_test_edits: bool = False
    allow_mode_changes: bool = False
    _patterns: tuple = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        _allowed(self.allowed)
        if (type(self.protected) is not tuple or len(self.protected) > MAX_RULES
                or any(type(x) is not str for x in self.protected)
                or len(set(self.protected)) != len(self.protected)
                or type(self.allow_test_edits) is not bool or type(self.allow_mode_changes) is not bool):
            raise ScopeError("invalid scope rules")
        object.__setattr__(self, "_patterns", tuple(_pattern(rule) for rule in self.protected))

    def is_protected(self, path):
        parts = path.casefold().split("/")
        return any(_matches(pattern, parts) for pattern in self._patterns)

    def in_scope(self, path):
        return any(path.startswith(rule) if rule.endswith("/") else path == rule for rule in self.allowed)

    @property
    def document(self):
        return {"schema": "loopn.scope-rules.v1", "allowed": list(self.allowed), "protected": list(self.protected),
                "allow_test_edits": self.allow_test_edits, "allow_mode_changes": self.allow_mode_changes}

    @property
    def identity(self):
        return fingerprint(self.document)


def canonical_scope_rules(value):
    """Validate the exact type and rebuild derived state; never call candidate-supplied methods."""
    if type(value) is not ScopeRules:
        raise ScopeError("canonical ScopeRules required")
    return ScopeRules(value.allowed, value.protected, value.allow_test_edits, value.allow_mode_changes)


def decode_scope_rules(document):
    """Decode only the canonical enrolled document, revalidating every constructor field."""
    keys = {"schema", "allowed", "protected", "allow_test_edits", "allow_mode_changes"}
    if (type(document) is not dict or set(document) != keys or document["schema"] != "loopn.scope-rules.v1"
            or type(document["allowed"]) is not list or type(document["protected"]) is not list):
        raise ScopeError("canonical scope rules document required")
    return ScopeRules(tuple(document["allowed"]), tuple(document["protected"]),
                      document["allow_test_edits"], document["allow_mode_changes"])


def parse_scope(scope):
    """Approved manifest scope -> allowed path tuple, via the existing ``phase_paths`` converter."""
    from loopn.engineering.contracts import BoundaryError
    from loopn.engineering.profile import phase_paths
    try:
        return _allowed(phase_paths(scope))
    except BoundaryError as exc:
        raise ScopeError("unsupported or missing approved scope") from exc


def scope_rules(scope, protected_paths=(), *, allow_test_edits=False, allow_mode_changes=False):
    protected = tuple(protected_paths)
    return ScopeRules(parse_scope(scope), protected, allow_test_edits, allow_mode_changes)
