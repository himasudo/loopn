"""Manifest validation. Depends only on the standard library and loopn.domain."""
from __future__ import annotations

from .canonical import encode


class InvalidManifest(ValueError):
    pass


def validate_manifest(manifest):
    """Reject unknown fields, invalid dependencies, cycles and unbounded jobs."""
    if not isinstance(manifest, dict) or set(manifest) != {"tasks", "scope", "limits"}:
        raise InvalidManifest("expected tasks, scope and limits")
    tasks, scope, limits = manifest["tasks"], manifest["scope"], manifest["limits"]
    if not isinstance(tasks, list) or not (1 <= len(tasks) <= 100):
        raise InvalidManifest("phase needs 1-100 tasks")
    if not isinstance(scope, dict) or not scope:
        raise InvalidManifest("scope is required")
    if (not isinstance(limits, dict)
            or type(limits.get("max_attempts")) is not int
            or not 1 <= limits["max_attempts"] <= 3
            or type(limits.get("runtime_seconds")) is not int
            or not 1 <= limits["runtime_seconds"] <= 3600):
        raise InvalidManifest("bounded attempts/runtime required")
    graph = {}
    for task in tasks:
        if not isinstance(task, dict) or set(task) != {"id", "kind", "depends_on", "acceptance"}:
            raise InvalidManifest("task fields invalid")
        key = task["id"]
        if (not isinstance(key, str) or not 1 <= len(key) <= 80
                or not all(ch.isascii() and (ch.isalnum() or ch in "_-") for ch in key)
                or key in graph):
            raise InvalidManifest("invalid or duplicate task id")
        if task["kind"] not in ("code", "investigation", "manual_external"):
            raise InvalidManifest("unsupported task kind")
        deps = task["depends_on"]
        if not isinstance(deps, list) or any(not isinstance(x, str) for x in deps) or len(deps) != len(set(deps)):
            raise InvalidManifest("invalid dependencies")
        if not isinstance(task["acceptance"], str) or not task["acceptance"].strip():
            raise InvalidManifest("acceptance required")
        graph[key] = deps
    if any(dep not in graph for deps in graph.values() for dep in deps):
        raise InvalidManifest("unknown dependency")
    visiting, visited = set(), set()

    def visit(node):
        if node in visiting:
            raise InvalidManifest("dependency cycle")
        if node not in visited:
            visiting.add(node)
            for dep in graph[node]:
                visit(dep)
            visiting.remove(node)
            visited.add(node)

    for node in graph:
        visit(node)
    try:
        encode(manifest)
    except (TypeError, ValueError) as exc:
        raise InvalidManifest("noncanonical manifest") from exc
