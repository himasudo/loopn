"""Which agent does which job, and what happens when one is out of quota or logged out.

An agent that reports quota_exhausted or auth_expired is marked unavailable for a cooldown. The mark is
kept in the store, so a restart does not forget it. Work that needs an agent goes to the next one that
is available, or waits until the first is due back. The task is not touched: no attempt is used up and
nothing is blocked.

Three jobs can use different agents. Implementing a task follows `order`; after a rejected attempt it
prefers an agent that has not failed this task yet. Planning and writing acceptance tests follow their
own lists, and a tester prefers an agent other than the one implementing, so one model's blind spot is
less likely to sit on both sides of the check.

Agents are grouped by account: the subscription login they run on. Two agents on one login (a planner on a
large model and a worker on a small one, say) run out of quota and are logged out together, so a cooldown
reported by one applies to every agent on its account.

With `strategy = "outcomes"` the first attempt of a task goes to the agent whose work has been merged most
often lately, after every agent has been tried `min_judged` times. The record is read from the store; no
model is asked and nothing is guessed.
"""
from __future__ import annotations

from collections import Counter
import math

from . import limits
from .adapters.base import AUTH_EXPIRED, NOT_INSTALLED, QUOTA_EXHAUSTED, AdapterUnavailable
from .planner import AgentPlanner
from .tester import AgentTester

# Seconds an agent is set aside for, unless its login says when it is back. A CLI that cannot be found is looked
# for again after the shortest time: it may be an update that is halfway done.
COOLDOWNS = {QUOTA_EXHAUSTED: 1800, AUTH_EXPIRED: 900, NOT_INSTALLED: 300}
JOBS = {"plan": "plan", "write tests": "test", "implement": "implement"}
STRATEGIES = ("order", "outcomes")
MIN_JUDGED = 3          # judged attempts an agent needs before its record is trusted over trying it
WINDOW = 20             # an agent's record is its latest this-many judged attempts
PRIOR = 2               # merged and rejected attempts assumed before any evidence, so one result decides little


class AgentsUnavailable(Exception):
    """No agent allowed for this job can be used now. `seconds` is when the first one is due back."""

    def __init__(self, detail, seconds):
        super().__init__(detail)
        self.detail, self.seconds = detail, seconds


class Choice(str):
    """The name of the agent chosen for an attempt. `why` says what decided it when that is worth recording."""
    why = None


def shared_down(down, accounts):
    """`down` ({agent: {status, until, reason}}) with each cooldown applied to every agent on the same account.

    `accounts` maps agent names to account names; an agent missing from it is its own account. When several
    agents of one account are down, the cooldown that ends last applies. `agent` says which agent reported it.
    """
    worst = {}
    for name, info in down.items():
        account = accounts.get(name, name)
        if account not in worst or info["until"] > worst[account]["until"]:
            worst[account] = dict(info, agent=name)
    shared = {name: worst[account] for name, account in accounts.items() if account in worst}
    for name, info in down.items():
        shared.setdefault(name, dict(info, agent=name))
    return shared


def _whole(name, value, least):
    if isinstance(value, bool) or not isinstance(value, int) or value < least:
        raise ValueError("%s must be a whole number, at least %d" % (name, least))


class Fleet:
    def __init__(self, store, adapters, *, order=None, planners=None, testers=None, repair="other",
                 independent_tests=True, cooldowns=None, timeout=900, strategy="order", min_judged=MIN_JUDGED,
                 window=WINDOW, accounts=None):
        self.store, self.adapters, self.timeout = store, adapters, timeout
        self.accounts = {name: (accounts or {}).get(name) or name for name in adapters}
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
        if strategy not in STRATEGIES:
            raise ValueError("strategy must be one of: %s" % ", ".join(STRATEGIES))
        _whole("min_judged", min_judged, 0)
        _whole("window", window, 1)
        if window < min_judged:
            raise ValueError("window must be at least min_judged, or no agent could ever have enough judged attempts")
        self.strategy, self.min_judged, self.window = strategy, min_judged, window
        self.cooldowns = {**COOLDOWNS, **(cooldowns or {})}
        for name, adapter in adapters.items():
            if hasattr(adapter, "on_limits"):         # a run that reports the login's limits keeps them current
                adapter.on_limits = lambda reading, name=name: self._seen(name, reading)

    def add(self, name, adapter, account=None):
        """Take on an agent while running: one for a login added from the dashboard. The adapters are shared with
        the pipeline and the limits watcher, so it is added there too; the accounts are replaced, not changed in
        place, as other threads may be reading them."""
        if name in self.adapters:
            raise ValueError("there is an agent named %s already" % name)
        if hasattr(adapter, "on_limits"):
            adapter.on_limits = lambda reading, name=name: self._seen(name, reading)
        self.accounts = {**self.accounts, name: account or name}
        self.adapters[name] = adapter

    def reconfigure(self, *, order, planners, testers):
        """Change who does which job, as a running controller does when the configuration is edited."""
        lists = [list(names) for names in (order, planners, testers)]
        for names in lists:
            unknown = [name for name in names if name not in self.adapters]
            if unknown or not names:
                raise ValueError("unknown or missing agent: %s" % ", ".join(unknown or ["(none)"]))
        self.order, self.planners, self.testers = lists

    # ---- health ------------------------------------------------------------------------

    def until(self, status, name=None):
        """When an agent that just reported `status` may be tried again.

        Out of quota, that is when the used-up window of its account resets, if the login says (limits.py);
        otherwise, and for an expired login, after the configured cooldown."""
        fallback = self.store.clock() + self.cooldowns.get(status, COOLDOWNS[QUOTA_EXHAUSTED])
        if status != QUOTA_EXHAUSTED or name is None:
            return fallback
        try:
            return self._reset(name) or fallback
        except Exception:                             # a reading that cannot be had never stops the work
            return fallback

    def _reset(self, name):
        """When the account of `name` has room again, from the latest reading of its limits, or None."""
        account, now = self.accounts.get(name, name), self.store.clock()
        reading = self.store.limits().get(account)
        reset = limits.used_up(reading, now)
        if reset is None and hasattr(self.adapters.get(name), "read_limits"):
            fresh = self.adapters[name].read_limits()     # the run did not say: ask the login itself
            if fresh:
                self.store.set_limits(account, fresh, source="check")
                reset = limits.used_up(fresh, now)
        return reset

    def _seen(self, name, reading):
        """Keep what a run reported about its account's limits. A failure to keep it never stops the work."""
        try:
            self.store.set_limits(self.accounts.get(name, name), reading, source="run")
        except Exception:
            pass

    def mark(self, name, status, detail=""):
        self.store.agent_down(name, status, self.until(status, name), detail)

    def down(self):
        """{agent: {status, until, reason, agent}} for every agent that cannot be used now, its account's included."""
        return shared_down(self.store.agents_down(), self.accounts)

    # ---- spreading work over the accounts ------------------------------------------------

    # How much of its tightest window an account has used, in the bands work is spread by. An account with less
    # used goes first, so work is spread over the subscriptions instead of one being used up before the next is
    # touched; the configured order decides within a band. An account with no reading is put in the middle band.
    BANDS = (50, 80)

    def band(self, name):
        """0, 1 or 2: the band of how much the agent's account has used of its tightest window (see BANDS)."""
        reading = self._readings.get(self.accounts.get(name, name))
        used = [w.get("used") for w in (reading or {}).get("windows", []) if isinstance(w, dict)]
        used = [u for u in used if isinstance(u, (int, float))]
        if not used:
            return 1
        return sum(max(used) >= limit for limit in self.BANDS)

    def by_room(self, names):
        """`names` with the agents whose accounts have the most quota left first (see BANDS)."""
        try:
            self._readings = self.store.limits()
        except Exception:                      # a reading that cannot be had never stops the work
            self._readings = {}
        return sorted(names, key=self.band)    # stable: within a band, the configured order

    _readings = {}

    def _usable(self, names):
        down = self.down()
        return [name for name in names if name not in down]

    def wait(self, names):
        """Seconds until one of `names` can be used, or None when one can be used now."""
        down = self.down()
        if any(name not in down for name in names):
            return None
        return max(1, math.ceil(min(down[name]["until"] for name in names) - self.store.clock()))

    def _none(self, job, names):
        down = self.down()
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
        usable = self.by_room(usable)
        if self.strategy == "outcomes":
            return self._by_outcomes(usable, ctx)
        if self.repair == "other" and len(self.order) > 1:
            tried = Counter(self.store.task_adapters(ctx["task_id"]))
            usable.sort(key=lambda name: tried[name])           # stable: ties keep the order above
        best = Choice(usable[0])
        first = next(name for name in self.order if name in usable)
        if best != first and self.band(best) < self.band(first):
            best.why = "most quota left (%s has used more of its limits)" % first
        return best

    def _by_outcomes(self, usable, ctx):
        """Pick among the usable agents by what became of their earlier attempts.

        In this order: for a repair, the agent the repair rule asks for (`other`: one that has failed this task
        least; `same`: the one that failed it last); then an agent with fewer than `min_judged` judged attempts,
        the least tried first, so every agent gets a record before the record decides; then the highest share
        of merged attempts, counting `PRIOR` of each kind before the first result so a single one decides
        little; then the configured order.
        """
        record = self.store.agent_outcomes(self.window)
        record = {name: record.get(name, {"judged": 0, "merged": 0}) for name in usable}
        failed = self.store.task_adapters(ctx["task_id"])
        count = Counter(failed)

        def key(name):
            judged, merged = record[name]["judged"], record[name]["merged"]
            repair = count[name] if self.repair == "other" else int(not failed or name != failed[-1])
            if judged < self.min_judged:
                return (repair, 0, judged)
            return (repair, 1, -(merged + PRIOR) / (judged + 2 * PRIOR))

        ranked = sorted(usable, key=key)                        # stable: ties keep the configured order
        best = Choice(ranked[0])
        if len(ranked) == 1:
            best.why = "only agent available"
        else:
            a, b = key(best), key(ranked[1])
            if a[0] != b[0]:
                best.why = ("has not failed this task" if self.repair == "other" else "the agent that tried this task last")
            elif a[1] == 0 and (b[1] == 1 or a[2] != b[2]):
                best.why = "still being tried out"
            elif a[1] == 1 and a[2] != b[2]:
                best.why = "best record"
            elif self.band(best) < self.band(ranked[1]):
                best.why = "most quota left"
            else:
                best.why = "first in the configured order"
        best.why = "outcomes: %s, %d of %d judged attempts merged; %s" % (
            best, record[best]["merged"], record[best]["judged"], best.why)
        return best

    # ---- planning and testing ----------------------------------------------------------

    def call(self, job, names, build, method, *args, **kwargs):
        """Run `method` of a role object built on the first usable agent; one that turns out to be
        down is marked and the next is tried."""
        for name in self._usable(names):
            started, status = self.store.clock(), "error"
            try:
                value = getattr(build(self.adapters[name]), method)(*args, **kwargs)
                status = "ok"
                return value
            except AdapterUnavailable as exc:
                status = exc.status
                self.mark(name, exc.status, exc.detail)
            finally:
                self.note(name, JOBS.get(job, job), started, status)
        raise self._none(job, names)

    def note(self, name, job, started, status):
        """Record one run for the usage view. A failure to record never stops the work."""
        try:
            self.store.agent_run(name, job, started, self.store.clock(), status)
        except Exception:
            pass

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

    def plan(self, goal, workspace, policy=None, history=None, others=None):
        """The plan of the first planner that gives a usable answer. One whose run fails, or whose answer is not a
        plan, is followed by the next, and the goal is given up only when each has failed; the error then says what
        each said."""
        failed, names = [], self.fleet.by_room(self.fleet.planners)
        while names:
            used = []

            def build(adapter):
                used.append(adapter)
                return AgentPlanner(adapter, self.fleet.timeout)
            try:
                return self.fleet.call("plan", names, build, "plan", goal, workspace, policy=policy, history=history,
                                       others=others)
            except ValueError as exc:
                name = next((n for n, a in self.fleet.adapters.items() if used and a is used[-1]), None)
                failed.append("%s: %s" % (name or "a planner", exc))
                if name not in names:
                    break
                names = names[names.index(name) + 1:]
        raise ValueError("; ".join(failed) or "no planner could plan")


class FleetTester:
    name = "fleet"

    def __init__(self, fleet):
        self.fleet = fleet

    @property
    def tries(self):
        """How many answers a task's tests are asked for before the task is given up: one from each tester, and
        at least two, so even a single tester is told once why its answer was refused."""
        return max(2, len(self.fleet.testers))

    def write(self, task_id, acceptance, workspace, policy, feedback=None, avoid=None, tried=()):
        """The tests from the first usable tester. Agents in `tried` (whose answers were refused) go after the
        others, and `avoid` (the task's implementer) after all of them. The answer, or the ValueError for an
        unusable one, names the agent in `agent`."""
        testers = self.fleet.by_room(self.fleet.testers)
        names = [name for name in testers if name not in tried]
        names += [name for name in tried if name in testers]
        if avoid in names and self.fleet.independent_tests:
            names = [name for name in names if name != avoid] + [avoid]
        used = []

        def build(adapter):
            used.append(adapter)
            return AgentTester(adapter, self.fleet.timeout)
        try:
            value = self.fleet.call("write tests", names, build, "write", task_id, acceptance, workspace, policy,
                                    feedback)
        except ValueError as exc:
            exc.agent = self._name(used)
            raise
        return {**value, "agent": self._name(used)}

    def _name(self, used):
        return next((name for name, adapter in self.fleet.adapters.items() if used and adapter is used[-1]), None)
