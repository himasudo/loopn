"""Turn a goal into a task manifest, and decide whether Loopn may approve that manifest itself.

A planner's output is untrusted. It goes through the same manifest validation
as an owner-written one, then through check_plan, which compares it with the
limits the owner set once in project policy. Inside the limits and at the
`autonomous` level, Loopn approves it. Otherwise it waits for the owner.
"""
from __future__ import annotations


class MockPlanner:
    """Scripted planner for tests and demos: a mapping from goal text to a manifest."""
    name = "mock"

    def __init__(self, plans):
        self.plans = plans
        self.calls = []

    def plan(self, goal, workspace, policy=None):
        self.calls.append(goal)
        if goal not in self.plans:
            raise ValueError("no plan scripted for this goal")
        return self.plans[goal]


MANIFEST_SCHEMA = {
    "type": "object", "required": ["tasks", "scope", "limits"], "additionalProperties": False,
    "properties": {
        "tasks": {"type": "array", "minItems": 1, "items": {
            "type": "object", "required": ["id", "kind", "depends_on", "acceptance"], "additionalProperties": False,
            "properties": {"id": {"type": "string"}, "kind": {"type": "string", "enum": ["code"]},
                           "depends_on": {"type": "array", "items": {"type": "string"}},
                           "acceptance": {"type": "string"}}}},
        "scope": {"type": "object", "required": ["paths"], "additionalProperties": False,
                  "properties": {"paths": {"type": "array", "minItems": 1, "items": {"type": "string"}}}},
        "limits": {"type": "object", "required": ["max_attempts", "runtime_seconds"], "additionalProperties": False,
                   "properties": {"max_attempts": {"type": "integer"}, "runtime_seconds": {"type": "integer"}}},
    },
}

PLAN_PROMPT = """You are planning work in the repository in the current directory. Read it, then split the
goal below into the smallest set of tasks that can each be done and tested on their own.

Goal:
{goal}

Constraints:
- At most {max_tasks} tasks. Task ids: letters, digits, '-' and '_' only.
- Each task's "acceptance" starts with a one-line title of at most 60 characters saying what the task adds
  or changes (it becomes the pull request's title), then says exactly what must be true when it is done.
- Keep each task small. Before anyone implements it, a tester writes its acceptance tests and a working
  reference solution of at most 10 file edits, so a task that would change more than about five files, or
  several separate parts (a server, a page and a command), is too big: split it.
- "depends_on" lists the ids of tasks that must be merged first.
- "scope.paths" lists glob patterns the tasks may change, chosen from: {paths}.
  Never include tests or CI configuration: {protected}.
- "limits": max_attempts at most {max_attempts}; runtime_seconds between 60 and 3600.
- Do not change any file. Answer with the plan only.
"""


class AgentPlanner:
    """Plans with a coding agent's CLI, in a read-only copy of the repository."""

    def __init__(self, adapter, timeout=900):
        self.adapter, self.timeout = adapter, timeout
        self.name = adapter.name

    def plan(self, goal, workspace, policy=None):
        limits = policy["autonomy"]
        prompt = PLAN_PROMPT.format(goal=goal, max_tasks=limits["max_tasks"], paths=", ".join(limits["paths"]),
                                    protected=", ".join(policy["protected"]), max_attempts=limits["max_attempts"])
        try:
            return self.adapter.structured(workspace, prompt, MANIFEST_SCHEMA, timeout=self.timeout, writable=False)
        except ValueError as exc:
            raise ValueError("planner " + str(exc)) from None


def _covered(pattern, allowed):
    for candidate in allowed:
        if candidate in ("**", "*") or candidate == pattern:
            return True
        if candidate.endswith("/**") and pattern.startswith(candidate[:-2]):
            return True
    return False


def check_plan(manifest, policy):
    """Return None when the plan is inside the project's autonomy limits, otherwise why it is not."""
    limits = policy["autonomy"]
    tasks = manifest["tasks"]
    if len(tasks) > limits["max_tasks"]:
        return "plan has %d tasks; the limit is %d" % (len(tasks), limits["max_tasks"])
    if manifest["limits"]["max_attempts"] > limits["max_attempts"]:
        return "plan asks for %d attempts per task; the limit is %d" % (
            manifest["limits"]["max_attempts"], limits["max_attempts"])
    for task in tasks:
        if task["kind"] != "code":
            return "task %s is of kind %s, which Loopn does not run" % (task["id"], task["kind"])
    paths = manifest["scope"].get("paths")
    if not isinstance(paths, list) or not paths or not all(isinstance(p, str) and p for p in paths):
        return "plan does not say which paths it may change"
    for pattern in paths:
        if not _covered(pattern, limits["paths"]):
            return "plan wants to change %s, which is outside the allowed paths" % pattern
    return None
