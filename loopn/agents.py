"""Which agent does which job, and what happens when one is out of quota or logged out.

An agent that reports quota_exhausted or auth_expired is marked unavailable for a cooldown. The mark is
kept in the store, so a restart does not forget it. Work that needs an agent goes to the next one that
is available, or waits until the first is due back. The task is not touched: no attempt is used up and
nothing is blocked.

Three jobs can use different agents. Implementing a task follows `order`; after a rejected attempt it
prefers an agent that has not failed this task yet. Planning and writing acceptance tests follow their
own lists, and a tester prefers an agent other than the one implementing, so one model's blind spot is
less likely to sit on both sides of the check.
"""
from __future__ import annotations

from collections import Counter
import math

from .adapters.base import AUTH_EXPIRED, QUOTA_EXHAUSTED, AdapterUnavailable
from .planner import AgentPlanner
from .tester import AgentTester

COOLDOWNS = {QUOTA_EXHAUSTED: 1800, AUTH_EXPIRED: 900}


class AgentsUnavailable(Exception):
    """No agent allowed for this job can be used now. `seconds` is when the first one is due back."""

    def __init__(self, detail, seconds):
        super().__init__(detail)
        self.detail, self.seconds = detail, seconds


class Fleet:
    def __init__(self, store, adapters, *, order=None, planners=None, testers=None, repair="other",
                 independent_tests=True, cooldowns=None, timeout=900):
        self.store, self.adapters, self.timeout = store, adapters, timeout
        self.order = list(order or adapters)
        self.planners = list(planners or self.order)
        self.testers = list(testers or self.order)
        for names in (self.order, self.planners, self.testers):
            unknown = [name for name in names if name not in adapters]
            if unknown or not names:
                raise ValueError("unknown or missing agent: %s" % ", ".join(unknown or ["(none)"]))
        if repair not in ("other", "same"):
            raise ValueError("repair must be 'other' or 'same'")
        self.repair, self.independent_tests = repair, independent_tests
        self.cooldowns = {**COOLDOWNS, **(cooldowns or {})}

    # ---- health ------------------------------------------------------------------------

    def until(self, status):
        """When an agent that just reported `status` may be tried again."""
        return self.store.clock() + self.cooldowns.get(status, COOLDOWNS[QUOTA_EXHAUSTED])

    def mark(self, name, status, detail=""):
        self.store.agent_down(name, status, self.until(status), detail)

    def _usable(self, names):
        down = self.store.agents_down()
        return [name for name in names if name not in down]

    def wait(self, names):
        """Seconds until one of `names` can be used, or None when one can be used now."""
        down = self.store.agents_down()
        if any(name not in down for name in names):
            return None
        return max(1, math.ceil(min(down[name]["until"] for name in names) - self.store.clock()))

    def _none(self, job, names):
        down = self.store.agents_down()
        now = self.store.clock()
        parts = ["%s %s, back in %d min" % (name, down[name]["status"], math.ceil((down[name]["until"] - now) / 60))
                 for name in names if name in down]
        seconds = self.wait(names) or 1
        return AgentsUnavailable("no agent can %s: %s" % (job, "; ".join(parts) or "none ready"), seconds)

    # ---- implementing ------------------------------------------------------------------

    def route(self, ctx):
        """The agent for this attempt. Raises AgentsUnavailable when every agent is down."""
        usable = self._usable(self.order)
        if not usable:
            raise self._none("implement", self.order)
        if self.repair == "other" and len(self.order) > 1:
            tried = Counter(self.store.task_adapters(ctx["task_id"]))
            usable.sort(key=lambda name: tried[name])           # stable: ties keep the configured order
        return usable[0]

    # ---- planning and testing ----------------------------------------------------------

    def call(self, job, names, build, method, *args, **kwargs):
        """Run `method` of a role object built on the first usable agent; one that turns out to be
        down is marked and the next is tried."""
        for name in self._usable(names):
            try:
                return getattr(build(self.adapters[name]), method)(*args, **kwargs)
            except AdapterUnavailable as exc:
                self.mark(name, exc.status, exc.detail)
        raise self._none(job, names)

    def planner(self):
        return FleetPlanner(self)

    def tester(self):
        return FleetTester(self)


class FleetPlanner:
    name = "fleet"

    def __init__(self, fleet):
        self.fleet = fleet

    def wait(self):
        return self.fleet.wait(self.fleet.planners)

    def plan(self, goal, workspace, policy=None):
        return self.fleet.call("plan", self.fleet.planners, lambda adapter: AgentPlanner(adapter, self.fleet.timeout),
                               "plan", goal, workspace, policy=policy)


class FleetTester:
    name = "fleet"

    def __init__(self, fleet):
        self.fleet = fleet

    def write(self, task_id, acceptance, workspace, policy, feedback=None, avoid=None):
        names = self.fleet.testers
        if avoid in names and self.fleet.independent_tests:
            names = [name for name in names if name != avoid] + [avoid]
        return self.fleet.call("write tests", names, lambda adapter: AgentTester(adapter, self.fleet.timeout),
                               "write", task_id, acceptance, workspace, policy, feedback)
