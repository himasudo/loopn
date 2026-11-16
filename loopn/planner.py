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

    def plan(self, goal, workspace):
        self.calls.append(goal)
        if goal not in self.plans:
            raise ValueError("no plan scripted for this goal")
        return self.plans[goal]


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
