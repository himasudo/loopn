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
        self.histories = []     # what each call was told of the goal's earlier plan; None when there was none
        self.others = []        # the other unfinished goals each call was shown; None when there were none

    def plan(self, goal, workspace, policy=None, history=None, others=None):
        self.calls.append(goal)
        self.histories.append(history)
        self.others.append(others)
        if goal not in self.plans:
            raise ValueError("no plan scripted for this goal")
        plan = self.plans[goal]
        if isinstance(plan, list):         # one plan per call for this goal; the last repeats
            plan = plan[min(self.calls.count(goal), len(plan)) - 1]
        return plan


MANIFEST_SCHEMA = {
    "type": "object", "required": ["tasks", "scope", "limits", "needs"], "additionalProperties": False,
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
        "needs": {"type": "array", "items": {
            "type": "object", "required": ["goal", "why"], "additionalProperties": False,
            "properties": {"goal": {"type": "string"}, "why": {"type": "string"}}}},
    },
}
# The planner's answer: a manifest, and in "needs" the other goals it builds on, which the pipeline takes off
# before the manifest is checked (see Pipeline._needs).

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
- "needs": [] unless other unfinished goals are listed below and this goal builds on one of them.
- Do not change any file. Answer with the plan only.
{history}{others}"""

OTHERS = """
Other goals of this project are not done yet:
{goals}
If this goal builds on what one of them adds (it uses a feature, file or interface that goal creates, so it
cannot be done well before that goal is), list that goal in "needs" by its id, with why in one sentence.
Loopn then plans this goal after that one is done, on the code that has it, and does not keep this plan. Only a
real need counts: two goals that merely touch the same files do not need each other.
"""


def others_text(goals):
    """What the planner is told of the project's other unfinished goals (see Store.unfinished_goals)."""
    if not goals:
        return ""
    return OTHERS.format(goals="\n".join("- %s (%s): %s" % (goal["id"][:8], goal["state"].lower().replace("_", " "),
                                                             _clip(goal["text"], 300)) for goal in goals))

HISTORY = """
This goal was planned before, and that plan did not finish. What became of its tasks:
{tasks}
The merged work is already in the repository: plan only what is left of the goal, and do not plan merged work
again. A task that could not be done needs a different plan, not the same one: split it into smaller tasks, or
say more exactly what must be true when it is done, as the reason it could not be done suggests.
"""


def _clip(text, limit):
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def history_text(tasks):
    """What the planner is told of a goal's earlier plan: each task, what became of it, and why one could not be
    done (see Store.goal_history). Empty when there was no earlier plan."""
    if not tasks:
        return ""
    lines = []
    for task in tasks:
        title = _clip(task["acceptance"].strip().split("\n", 1)[0], 120)
        if task["state"] == "COMPLETED":
            became = "merged"
        elif task["state"] == "CANCELLED":
            became = "cancelled by the owner"
        elif task["state"] == "BLOCKED" and task["reason"] != "phase superseded":
            became = "could not be done: " + _clip((task["reason"] or "no reason was recorded").split("\n", 1)[0], 500)
        else:
            became = "not done"
        lines.append("- %s (%s): %s" % (task["id"], became, title))
    return HISTORY.format(tasks="\n".join(lines))


class AgentPlanner:
    """Plans with a coding agent's CLI, in a read-only copy of the repository."""

    def __init__(self, adapter, timeout=900):
        self.adapter, self.timeout = adapter, timeout
        self.name = adapter.name

    def plan(self, goal, workspace, policy=None, history=None, others=None):
        limits = policy["autonomy"]
        prompt = PLAN_PROMPT.format(goal=goal, max_tasks=limits["max_tasks"], paths=", ".join(limits["paths"]),
                                    protected=", ".join(policy["protected"]), max_attempts=limits["max_attempts"],
                                    history=history or "", others=others_text(others))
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
