"""Drive goals and attempts.

A goal becomes a plan (a task manifest), the plan is approved, and each task
runs as an attempt through these stages:

    CLAIMED -> WORKSPACE -> FROZEN -> VERIFIED -> PUBLISHED -> CI_GREEN -> done

The recorded stage is the last one that finished. After a restart the attempt
is claimed again with a new fence and continues from that stage. Stages before
PUBLISHED have no external effect and are simply redone; publishing and merging
reconcile with GitHub before sending anything.

What happens without the owner depends on the project's autonomy level:
`autonomous` approves plans that are inside the project limits and merges pull
requests; `assisted` only merges; `supervised` waits for the owner for both. The
owner lets a supervised pull request merge from the dashboard or `loopn merge`,
or merges it on GitHub.

With `parallel` above 1, that many threads each take an attempt, so tasks of one
project are worked on side by side. They share the checks and the merge: an
attempt that has passed the project's checks waits for its turn, then is put on
the branch as it is by then, checked again if the branch moved, and published,
so what is merged has been checked against what it is merged into. Work that
cannot be put on the branch is done again by itself, on the new branch.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import threading

from . import ci, live, review
from .adapters.base import ADAPTER_UNAVAILABLE, OK
from .agents import AgentsUnavailable, Fleet
from .github import GitHubError, RateLimited, TokenRefused
from .gitio import GitError, Repo, UnsafeWorkspace
from .planner import check_plan, history_text
from .publish import crash_point, publish
from .store import (AUTONOMY_PRINCIPAL, CONFLICT, PR_CLOSED, PR_MOVED, RATE_LIMIT_NOTE, TESTS_UNUSABLE, Cancelled,
                    Conflict, InvalidManifest, StaleFence, acceptance_settings, autonomy_settings, ci_timeout_seconds,
                    review_settings)
from .tester import check_hidden
from .verify import check_tests, command_hash, verify

IDLE, PROGRESS, WAITING = "idle", "progress", "waiting"
MAX_PARALLEL = 8
MAX_TESTERS = 4     # answers asked for a task's acceptance tests before it is given up

# Errors from outside Loopn, which may go away by themselves: the network, GitHub, git, the disk, the database being
# busy. An attempt that meets one is kept and taken up again later, sooner the first times. Any other error comes
# from what Loopn was given or from Loopn itself, and the same step meets it again every time: it ends the attempt
# the second time in a row (once may be a race), and the owner is told, instead of the step being run for ever.
TRANSIENT = (OSError, GitError, GitHubError, sqlite3.OperationalError, subprocess.SubprocessError)
STUCK_AFTER = 2
LONGEST_WAIT = 900  # seconds between tries of an attempt held up by an error from outside

# Every place the tests can kill the controller. tests/test_crash_matrix.py kills at each one.
KILL_POINTS = (
    "after_plan", "after_plan_recorded", "after_plan_approved",
    "after_claim", "after_tests_written", "after_workspace", "after_agent", "after_freeze", "after_tests", "after_verify",
    "publish.after_push_intent", "publish.after_push", "publish.after_pr_intent", "publish.after_pr",
    "after_publish", "after_ci_green", "merge.after_intent", "merge.after_merge", "before_complete",
)


class Pipeline:
    def __init__(self, store, home, *, adapters, github, runner, planner=None, tester=None, merge_github=None,
                 git_token=None, git_label="the token", owner=None, poll=15, route=None, fleet=None, parallel=1):
        if type(parallel) is not int or not 1 <= parallel <= MAX_PARALLEL:
            raise ValueError("parallel must be a whole number from 1 to %d" % MAX_PARALLEL)
        if parallel > 1 and not store.concurrent:
            raise ValueError("working on several attempts at once needs a store opened with concurrent=True")
        self.store, self.home = store, Path(home)
        self.parallel = parallel
        self._driving, self._guard = set(), threading.Lock()   # attempts a thread of this process is working on
        self._goals_lock = threading.Lock()                    # goals are planned one at a time
        self._errors = {}                                      # attempt id -> (what failed, times in a row)
        self.failure = None                                    # what stopped a worker thread, for the caller
        self.adapters, self.github, self.runner = adapters, github, runner
        self.planner, self.tester = planner, tester
        self.merge_github = merge_github or github   # merging can use its own credential
        self.git_token = git_token                   # for fetch and push over HTTPS; never given to an agent
        self.git_label = git_label                   # what it is called when the remote refuses it
        self.owner = owner or "controller-%d" % os.getpid()
        self.poll = poll
        self.fleet = fleet or Fleet(store, adapters)   # which agent is usable now, and which one an attempt gets
        self.route = route or self.fleet.route
        # Nothing else runs in this home (the store lock guarantees it), so any checkout found here was left by a
        # controller that died. That includes the workspaces: an attempt that resumes where its agent was working
        # exports a new one, and an attempt past that never reads one, so a death between recording the frozen
        # tree and removing the directory would otherwise leave it there for good.
        for leftover in ("work", "verify", "plan", "tester"):
            shutil.rmtree(self.home / leftover, ignore_errors=True)
        live.prune(self.home / "live")

    def repo(self, project_id):
        return Repo(self.home / "repos" / (project_id + ".git"), token=self.git_token, label=self.git_label)

    def workspace(self, attempt_id):
        return self.home / "work" / attempt_id

    def live_file(self, kind, ident):
        """Where what an agent does is copied for `loopn serve` while it works (kind: plan, tests, attempt)."""
        return self.home / "live" / ("%s-%s.jsonl" % (kind, ident))

    def tick(self):
        """Move one goal or one attempt as far as it can go. Returns idle, progress or waiting.

        Several threads may tick at once when `parallel` is above 1: each takes a different attempt, and
        only one at a time works on goals. While the controller is paused nothing new is started: no goal
        is planned and no attempt is claimed or taken over.
        """
        if self.store.paused() is not None:
            return IDLE
        if self._goals_lock.acquire(blocking=False):
            try:
                if self._goals():
                    return PROGRESS
            finally:
                self._goals_lock.release()
        with self._guard:   # claiming and noting it are one step, so `working` never misses an attempt just claimed
            attempt = self.store.claim(self.owner, limit=self.parallel, skip=self._driving)
            if attempt is None:
                return IDLE
            self._driving.add(attempt["id"])
        try:
            return self._attempt(attempt["id"], attempt["fence"])
        finally:
            with self._guard:
                self._driving.discard(attempt["id"])

    def _attempt(self, attempt_id, fence):
        crash_point("after_claim")
        try:
            done = self._drive(attempt_id, fence)
            self._errors.pop(attempt_id, None)
            return done
        except Cancelled:
            self.store.fail(attempt_id, fence, "cancelled by owner")
            self._cleanup(attempt_id)
            return PROGRESS
        except StaleFence:
            return PROGRESS  # another holder took over; nothing here may write
        except Conflict as exc:
            self.store.fail(attempt_id, fence, str(exc), retry=False)
            self._cleanup(attempt_id)
            return PROGRESS
        except RateLimited as limited:
            # GitHub did nothing with the request and nothing is wrong with the task: wait as long as GitHub says,
            # in the open, and carry on from the same stage. Sending again sooner could get the token banned.
            try:
                self.store.rate_limited(attempt_id, fence, retry_in=limited.wait)
            except Conflict:
                pass
            return WAITING
        except Exception as exc:
            return self._error(attempt_id, fence, exc)

    def _error(self, attempt_id, fence, exc):
        """An attempt met an error nothing above handles. Keep it and take it up again later, or, when the same step
        failed the same way the time before and the error is not one from outside (see TRANSIENT), end it."""
        stage = (self.store.db.execute("SELECT stage FROM attempts WHERE id=?", (attempt_id,)).fetchone()
                 or {"stage": "?"})["stage"]
        what = (stage, type(exc).__name__, str(exc))
        seen, times = self._errors.get(attempt_id, (None, 0))
        times = times + 1 if seen == what else 1
        self._errors[attempt_id] = (what, times)
        if not isinstance(exc, TRANSIENT) and times >= STUCK_AFTER:
            self._errors.pop(attempt_id, None)
            try:
                self.store.fail(attempt_id, fence, "Loopn could not get past an error at %s, %d times in a row: %s: %s"
                                % (stage, times, type(exc).__name__, " ".join(str(exc).split())[:500]),
                                consume=False, retry=False)
            except (Conflict, StaleFence):
                pass
            self._cleanup(attempt_id)
            return PROGRESS
        try:
            wait = min(self.poll * 2 ** (times - 1), LONGEST_WAIT) if isinstance(exc, TRANSIENT) else self.poll
            self.store.release(attempt_id, fence, retry_in=wait)
        except Conflict:
            pass
        raise exc

    def working(self):
        """True while some thread is partway through an attempt or a plan."""
        with self._guard:
            return bool(self._driving) or self._goals_lock.locked()

    def workers(self, stop, patience=10):
        """Start the threads that tick alongside the caller's, so `parallel` run together. `stop` ends them.

        A worker that fails `patience` times in a row gives up: `failure` says why, and `stop` is set. One that
        is told the token is refused gives up at once, since the next try would be refused too.
        """
        threads = [threading.Thread(target=self._work, args=(stop, patience), daemon=True,
                                    name="loopn-worker-%d" % number)
                   for number in range(1, self.parallel)]
        for thread in threads:
            thread.start()
        return threads

    def _work(self, stop, patience):
        failures = 0
        while not stop.is_set():
            try:
                state = self.tick()
                failures = 0
            except TokenRefused as exc:
                self.failure = self.failure or exc
                stop.set()
                return
            except Exception as exc:   # as in the caller's loop: keep going, give up after a few in a row
                failures += 1
                if failures >= patience:
                    self.failure = self.failure or exc
                    stop.set()
                    return
                print("retrying after error (%d): %s" % (failures, str(exc)[:200]), flush=True)
                stop.wait(max(self.poll, 5))
                continue
            if state != PROGRESS:
                stop.wait(min(self.poll, 5) or 0.2)

    def run(self, max_ticks=1000):
        """Tick until nothing is runnable or everything left is waiting on GitHub.

        With parallel above 1 the bulk is done by that many threads, and what they leave is settled by one.
        """
        if self.parallel > 1:
            self._run_together(max_ticks)
        return self.settle(max_ticks)

    def settle(self, max_ticks=1000):
        """`run` on the calling thread alone. Call it when no other thread ticks: it sees the state as it is."""
        waiting = 0
        for _ in range(max_ticks):
            state = self.tick()
            if state == IDLE:
                return WAITING if waiting else IDLE
            waiting = waiting + 1 if state == WAITING else 0
            if waiting >= 2:
                break
        return WAITING

    def _run_together(self, max_ticks):
        """Tick with `parallel` threads until each one's last tick found nothing to do.

        That is a guess, not a proof: a thread's last tick may have looked at things before another thread
        changed them. So the caller settles the rest alone.
        """
        stop, lock, quiet, errors = threading.Event(), threading.Lock(), set(), []

        def work(me):
            for _ in range(max_ticks):
                if stop.is_set():
                    return
                with lock:
                    quiet.discard(me)
                try:
                    state = self.tick()
                except BaseException as exc:
                    errors.append(exc)
                    stop.set()
                    return
                if state == PROGRESS:
                    continue
                with lock:
                    quiet.add(me)
                    if len(quiet) == self.parallel:
                        stop.set()
                stop.wait(min(self.poll, 5) or 0.01)

        threads = [threading.Thread(target=work, args=(me,)) for me in range(self.parallel)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        if errors:
            raise errors[0]

    def _cleanup(self, attempt_id):
        shutil.rmtree(self.workspace(attempt_id), ignore_errors=True)

    # ---- goals: plan, approve, finish ---------------------------------------------------

    def _goals(self):
        """Advance each project's current goal by one step. True if anything changed.

        Every step is decided from recorded state, so a restart repeats at most
        the planner run, which has no external effect.
        """
        store, changed = self.store, False
        for goal in store.blocked_goals():
            # A goal that got stuck on its tasks under an older Loopn, or before the owner raised the limit, is planned
            # again as one that gets stuck now would be, in its turn. One blocked for anything else, such as a planner
            # that could not plan it, is not: planning it again would fail the same way and use up its re-plans.
            if not (goal["reason"] or "").startswith("task "):
                continue
            why = store.replannable(goal["id"])
            if why and store.replan_goal(goal["id"], why, autonomy_settings(goal["policy"])["max_replans"]):
                changed = True
        for goal in store.live_goals():
            state, policy = goal["state"], goal["policy"]
            if state == "QUEUED":
                if self.planner is None:
                    store.set_goal(goal["id"], "BLOCKED", "no planner is configured")
                    changed = True
                elif getattr(self.planner, "wait", lambda: None)() is None and self._plan(goal):
                    changed = True              # otherwise every agent that can plan is down: the goal stays queued
            elif state in ("PLANNED", "NEEDS_OWNER"):
                phase = goal["phase_state"]
                if phase == "APPROVED":
                    store.set_goal(goal["id"], "RUNNING")
                    changed = True
                elif phase != "AWAITING_APPROVAL":
                    store.set_goal(goal["id"], "BLOCKED", "plan was %s" % phase.lower())
                    changed = True
                else:
                    # Decided on every pass, under the policy as it is now: a plan that waits for the owner goes
                    # ahead by itself once the policy allows it (the level became autonomous, the limits grew).
                    reason = check_plan(json.loads(goal["phase_manifest"]), policy)
                    if policy["autonomy"]["level"] != "autonomous":
                        reason = "autonomy level is %s" % policy["autonomy"]["level"]
                    if not reason:
                        store.approve(goal["phase_id"], AUTONOMY_PRINCIPAL)
                        crash_point("after_plan_approved")
                        store.set_goal(goal["id"], "RUNNING")
                        changed = True
                    elif state == "PLANNED" or reason != goal["reason"]:
                        store.set_goal(goal["id"], "NEEDS_OWNER", reason)      # recorded once per reason
                        changed = True
            elif state == "RUNNING":
                finished, reason = store.goal_progress(goal["id"])
                if finished == "BLOCKED":
                    # A task could not be done. When a new plan may get past that, plan what is left again, up to the
                    # policy's limit; the new plan is approved as any plan is. Otherwise the owner is needed.
                    why, limit = store.replannable(goal["id"]), autonomy_settings(policy)["max_replans"]
                    if why and store.replan_goal(goal["id"], why, limit):
                        changed = True
                        continue
                    if why and goal["replans"]:
                        times = {1: "once", 2: "twice"}.get(goal["replans"], "%d times" % goal["replans"])
                        reason += (" (Loopn already planned what was left again %s, as many times as the policy "
                                   "allows)" % times)
                if finished:
                    store.set_goal(goal["id"], finished, reason)
                    changed = True
        return changed

    def _plan(self, goal):
        """Plan one goal. False when no agent could be used, so nothing changed and the goal stays queued."""
        store, policy = self.store, goal["policy"]
        repo = self.repo(goal["project_id"])
        work = self.home / "plan" / goal["id"]
        shutil.rmtree(work, ignore_errors=True)
        work.parent.mkdir(parents=True, exist_ok=True)
        # A goal planned again is planned from what is left of it: the planner is told what became of its tasks.
        # It is also shown the project's other unfinished goals, and says whether this goal builds on one of them.
        told = {}
        history = history_text(store.goal_history(goal["id"])) if goal["phase_id"] else ""
        if history:
            told["history"] = history
        others = store.unfinished_goals(goal["id"])
        if others:
            told["others"] = others
        try:
            repo.export(repo.fetch(policy["remote"], policy["base"]), work)
            try:
                with live.tee(self.live_file("plan", goal["id"]), "planner"):
                    manifest = dict(self.planner.plan(goal["text"], work, policy=policy, **told))
                crash_point("after_plan")
                if self._needs(goal, manifest.pop("needs", None), others):
                    return True             # planned after the goal it builds on; this plan is not kept
                store.plan_goal(goal["id"], manifest)
            except AgentsUnavailable:
                return False
            except (InvalidManifest, ValueError, TypeError, KeyError) as exc:
                store.set_goal(goal["id"], "BLOCKED", "planner did not produce a usable plan: %s" % exc)
                return True
            crash_point("after_plan_recorded")
        finally:
            shutil.rmtree(work, ignore_errors=True)
        return True

    def _needs(self, goal, needs, others):
        """Record the goals the planner said this goal builds on. True when one of them is not done yet: the goal then
        waits for it, and is planned once it is done, on the code that has what that goal adds."""
        if not isinstance(needs, list) or not others:
            return False
        waiting = []
        for need in needs:
            if not isinstance(need, dict) or not isinstance(need.get("goal"), str) or not str(need.get("why", "")).strip():
                continue
            ref = need["goal"].strip().lower()
            found = [other for other in others if len(ref) >= 4 and other["id"].startswith(ref)]
            if len(found) != 1:
                continue                    # not one of the goals it was shown
            self.store.add_need(goal["id"], found[0]["id"], "planner", str(need["why"]), source="planner")
        for need in self.store.needs(goal["id"]):
            if need["state"] != "DONE":
                waiting.append("goal %s (%s): %s" % (need["id"][:8], need["state"].lower().replace("_", " "), need["why"]))
        if waiting:
            self.store.wait_for(goal["id"], "waiting for " + "; ".join(waiting))
        return bool(waiting)

    def _ensure_tests(self, ctx, repo, base, attempt_id, implementer=None):
        """Write the task's acceptance tests once, before its first attempt does any work.

        Returns None when the task has them or needs none, otherwise why it cannot go on. The tests
        are kept in the store, never in the repository or any workspace an implementer can see.
        """
        store, policy = self.store, ctx["policy"]
        settings = acceptance_settings(policy)
        if not settings["hidden_tests"] or store.hidden(ctx["task_id"]) is not None:
            return None
        if self.tester is None:
            return "the policy requires acceptance tests but no tester is configured"
        work = self.home / "tester" / attempt_id
        work.parent.mkdir(parents=True, exist_ok=True)
        try:
            existing = set(repo.entries(base))
            refused, refusals, tried = None, [], []
            # One answer from each tester, at least two: each try after the first is told why the one before it was
            # refused, and goes to a tester that has not answered yet when there is one.
            tries = min(max(2, getattr(self.tester, "tries", 2)), MAX_TESTERS)
            for turn in ("first", "second", "third", "fourth")[:tries]:
                shutil.rmtree(work, ignore_errors=True)
                repo.export(base, work)         # a clean copy: nothing the first try wrote is left for the second
                agent = None
                try:
                    with live.tee(self.live_file("tests", ctx["task_id"]), "tester"):
                        hidden = self.tester.write(ctx["local_id"], ctx["acceptance"], work, policy, refused,
                                                   avoid=implementer, tried=tuple(tried))
                    agent = hidden.get("agent") if isinstance(hidden, dict) else None
                    check_hidden(hidden, existing, settings)
                    refused = check_tests(repo, self.runner, base_sha=base, hidden=hidden, policy=policy,
                                          timeout=ctx["limits"]["runtime_seconds"], scratch=self.home / "verify")
                except (ValueError, TypeError, KeyError) as exc:
                    agent = agent or getattr(exc, "agent", None)
                    refused = "%s: %s" % (type(exc).__name__, exc)
                if refused is None:
                    break
                if agent:
                    tried.append(agent)         # the retry goes to another tester first, when there is one
                # The retry and the owner's live view get all of it, test output included; the reason, which a
                # later implementer may be shown, gets only the first line, so it never shows the hidden tests.
                live.note(self.live_file("tests", ctx["task_id"]), "Loopn refused this answer: " + refused)
                summary = refused.split("\n", 1)[0]
                refusals.append("%s answer%s: %s" % (turn, " (%s)" % agent if agent else "", summary))
            else:
                return TESTS_UNUSABLE + ": " + "; ".join(refusals)
            store.set_hidden(ctx["task_id"], hidden["tests"], hidden["canary"], hidden["behaviors"])
            crash_point("after_tests_written")
        finally:
            shutil.rmtree(work, ignore_errors=True)
        return None

    # ---- attempts -------------------------------------------------------------------------

    def _drive(self, attempt_id, fence):
        store = self.store
        while True:
            ctx = store.context(attempt_id)
            if (ctx["detail"] or "").startswith(RATE_LIMIT_NOTE):
                store.stop_waiting(attempt_id, fence)       # it runs again: the wait for GitHub is over
            repo, policy, stage = self.repo(ctx["project_id"]), ctx["policy"], ctx["stage"]

            if stage == "CLAIMED":
                base = repo.fetch(policy["remote"], policy["base"])
                try:
                    name = self.route(ctx)
                    reason = self._ensure_tests(ctx, repo, base, attempt_id, name)
                except AgentsUnavailable as down:
                    # Every agent that could do this is out of quota or logged out. Keep the attempt, look again
                    # when the first is due back.
                    store.release(attempt_id, fence, retry_in=down.seconds, detail="waiting: " + down.detail)
                    return WAITING
                if reason:
                    store.fail(attempt_id, fence, reason, consume=False, retry=False)
                    return PROGRESS
                store.advance(attempt_id, fence, "WORKSPACE", base_sha=base, adapter=name,
                              detail=getattr(name, "why", None))     # why this agent, when routing kept a reason
                crash_point("after_workspace")

            elif stage == "WORKSPACE":
                work = self.workspace(attempt_id)
                self._cleanup(attempt_id)  # an interrupted agent run is discarded, never reused
                work.parent.mkdir(parents=True, exist_ok=True)
                repo.export(ctx["base_sha"], work)
                adapter = self.adapters[ctx["adapter"]]
                feedback = store.last_failure(ctx["task_id"])
                if feedback and feedback["base_sha"] and feedback["tree_sha"]:
                    feedback["diff"] = repo.diff(feedback["base_sha"], feedback["tree_sha"])
                started = store.clock()
                with live.tee(self.live_file("attempt", attempt_id), ctx["adapter"]):
                    result = adapter.run(work, task_id=ctx["local_id"], attempt=ctx["n"], prompt=ctx["acceptance"],
                                         timeout=ctx["limits"]["runtime_seconds"], feedback=feedback)
                if self.fleet is not None:
                    self.fleet.note(ctx["adapter"], "implement", started, result.status)
                crash_point("after_agent")
                if result.status in ADAPTER_UNAVAILABLE:
                    # Not the task's fault: mark the agent down and route the same attempt again.
                    store.agent_unavailable(attempt_id, fence, ctx["adapter"], result.status,
                                            self.fleet.until(result.status, ctx["adapter"]), result.detail)
                    self._cleanup(attempt_id)
                    continue
                if result.status != OK:
                    store.fail(attempt_id, fence, "agent %s %s" % (result.status, result.detail))
                    self._cleanup(attempt_id)
                    return PROGRESS
                try:
                    tree = repo.capture(work)
                except UnsafeWorkspace as exc:
                    store.fail(attempt_id, fence, "workspace rejected: %s" % exc)
                    self._cleanup(attempt_id)
                    return PROGRESS
                store.advance(attempt_id, fence, "FROZEN", tree_sha=tree)
                self._cleanup(attempt_id)
                crash_point("after_freeze")

            elif stage == "FROZEN":
                hidden = store.hidden(ctx["task_id"])
                if hidden is None and acceptance_settings(policy)["hidden_tests"]:
                    store.fail(attempt_id, fence, "acceptance tests are required but missing",
                               consume=False, retry=False)
                    return PROGRESS
                passed, reason, output = verify(
                    repo, self.runner, hidden=hidden, base_sha=ctx["base_sha"], tree_sha=ctx["tree_sha"], scope=ctx["scope"],
                    policy=policy, timeout=ctx["limits"]["runtime_seconds"], scratch=self.home / "verify")
                crash_point("after_tests")
                store.save_verdict(attempt_id, base_sha=ctx["base_sha"], tree_sha=ctx["tree_sha"],
                                   command_hash=command_hash(policy, hidden), policy_hash=ctx["policy_hash"],
                                   passed=passed, reason=reason, output=output)
                if not passed:
                    store.fail(attempt_id, fence, "verification: " + reason)
                    return PROGRESS
                store.advance(attempt_id, fence, "VERIFIED")
                crash_point("after_verify")

            elif stage == "VERIFIED":
                # The checks above ran on the branch as it was when this attempt began. What is merged has to
                # have been checked against the branch as it is, and only one attempt at a time can be sure of
                # that: it waits for its turn, then puts its work on the branch as it is now.
                if not store.integrate(attempt_id, fence):
                    store.release(attempt_id, fence, retry_in=min(self.poll, 5))
                    return WAITING
                tip = repo.fetch(policy["remote"], policy["base"])
                if tip != ctx["base_sha"] and not store.operation(attempt_id + ":push"):
                    # Once the push is recorded the commit is fixed: it may be on the remote already, and the
                    # record is bound to it. Moving the attempt now would make another commit, and publishing it
                    # would be refused for it. A branch that moved after that is looked at before the merge.
                    if self._move(repo, ctx, tip, attempt_id, fence):
                        continue                     # now FROZEN on the new branch: checked again
                    return PROGRESS
                publish(store, repo, self.github, attempt_id, fence)
                crash_point("after_publish")

            elif stage == "PUBLISHED":
                runs = self.github.check_runs(ctx["repository"], ctx["commit_sha"])
                state, detail = ci.evaluate(runs, policy["required_checks"])
                if state != ci.SUCCESS and self._gone(attempt_id, fence, ctx, policy,
                                                      self.github.get_pr(ctx["repository"], ctx["pr_number"])):
                    # The pull request was merged, closed or pushed to on GitHub while it waited. A check that
                    # never reports, or one that fails after a merge, would not say so.
                    return PROGRESS
                if state == ci.PENDING:
                    since = store.stage_since(attempt_id, "PUBLISHED")
                    limit = ci_timeout_seconds(policy)
                    if store.clock() - (ctx["started"] if since is None else since) >= limit:
                        # A name no workflow reports, or a runner that never starts, would otherwise hold this
                        # attempt, and with it the project's turn to merge, for ever. Not the agent's doing, so
                        # nothing is charged to it; the pull request stays open for the owner.
                        store.fail(attempt_id, fence, "no result from CI within %d minutes of the push: %s; "
                                   "the pull request is still open" % (limit // 60, detail), consume=False, retry=False)
                        return PROGRESS
                    store.release(attempt_id, fence, retry_in=self.poll)
                    return WAITING
                if state == ci.FAILURE:
                    self._send_back(attempt_id, fence, ctx, "CI on %s: %s" % (ctx["commit_sha"][:12], detail))
                    return PROGRESS
                store.advance(attempt_id, fence, "CI_GREEN")
                crash_point("after_ci_green")

            elif stage == "CI_GREEN":
                pull = self.github.get_pr(ctx["repository"], ctx["pr_number"])
                if self._gone(attempt_id, fence, ctx, policy, pull):
                    return PROGRESS
                if pull["state"] != "open":
                    # Closed by this controller, to send the work back for what a reviewer asked; it stopped
                    # before saying so.
                    self._send_back(attempt_id, fence, ctx, "review: " + (
                        self._asked(policy, ctx) or "the pull request was closed after a reviewer asked for changes"))
                    return PROGRESS
                merges = policy["autonomy"]["level"] in ("autonomous", "assisted")
                asked = self._asked(policy, ctx)
                if asked:
                    self._send_back(attempt_id, fence, ctx, "review: " + asked)
                    return PROGRESS
                if not merges and not store.merge_approved(attempt_id, ctx["commit_sha"]):
                    store.release(attempt_id, fence, retry_in=self.poll)     # supervised: the owner lets it merge
                    return WAITING
                if not self._still_fits(repo, policy, ctx, attempt_id, fence):
                    return PROGRESS
                self._merge(attempt_id, fence, ctx)   # then loop: the next pass sees it merged

            else:
                raise Conflict("unknown stage " + stage)

    def _gone(self, attempt_id, fence, ctx, policy, pull):
        """End the attempt when GitHub shows its pull request is no longer what was verified and published.

        True when it did: the head is not the verified commit (someone pushed to the branch), or the pull request
        was merged (by the owner, or by this controller before it stopped), or it was closed by someone else.
        False when the pull request is open and unchanged, and also when it was closed by this controller to send
        the work back: the caller knows why.
        """
        store = self.store
        if pull["head_sha"] != ctx["commit_sha"]:
            store.fail(attempt_id, fence, PR_MOVED, retry=False)
            return True
        if pull["merged"]:
            merge_sha = pull["merge_sha"] or ctx["commit_sha"]
            if (policy["autonomy"]["level"] in ("autonomous", "assisted")
                    or store.merge_approved(attempt_id, ctx["commit_sha"])):
                self._record_merge(attempt_id, fence, ctx, merge_sha)
            crash_point("before_complete")
            store.complete(attempt_id, fence, merge_sha)
            return True
        if pull["state"] != "open" and not store.operation(attempt_id + ":close"):
            store.fail(attempt_id, fence, PR_CLOSED, retry=False)
            return True
        return False

    def _move(self, repo, ctx, tip, attempt_id, fence):
        """The branch moved on while this attempt worked: put its changes on the branch as it is now.

        True when that worked and the attempt is back at FROZEN, to be checked on the new branch. False when
        the attempt ended instead. Its changes may not fit (they touch what another attempt changed), or the
        acceptance tests may now clash with files that have since arrived. Neither is the agent's fault, so
        the attempt is given back, unless it already ran alone and could not have been disturbed by another.
        """
        store = self.store
        tree, paths = repo.merge(ctx["base_sha"], ctx["tree_sha"], tip)
        if tree is None:
            shown = ", ".join(paths[:5]) + (" and more" if len(paths) > 5 else "")
            store.fail(attempt_id, fence, "%s%s: %s" % (CONFLICT, tip[:12], shown), consume=bool(ctx["exclusive"]))
            self._cleanup(attempt_id)
            return False
        clash = self._clash(repo, store.hidden(ctx["task_id"]), tip)
        if clash:
            store.drop_hidden(ctx["task_id"])
            store.fail(attempt_id, fence, "the branch now has %s, where the acceptance tests were to go; "
                       "they will be written again" % ", ".join(clash[:3]), consume=False)
            return False
        store.advance(attempt_id, fence, "FROZEN", base_sha=tip, tree_sha=tree)
        return True

    def _clash(self, repo, hidden, tip):
        """The paths where the acceptance tests were to go that the branch `tip` now has."""
        if not hidden:
            return []
        there = repo.entries(tip)
        return sorted(path for path in hidden["tests"]
                      if path in there or any(name.startswith(path + "/") for name in there))

    def _still_fits(self, repo, policy, ctx, attempt_id, fence):
        """Before the merge is sent: the branch is where the change was checked, or the change is checked where it is.

        The change was checked on the branch as it was when the attempt took its turn. GitHub merges it into the
        branch as it is when the merge is sent, and the branch may have moved while CI ran: the owner pushed, or a
        bot did. Then the change is put on the branch as it is, the way GitHub will, and the project's checks are
        run on that result. True when the merge may be sent. False when the attempt ended instead, because the
        change conflicts with what arrived or no longer passes with it. That is not the agent's doing: nothing is
        charged to it, and the pull request stays open for the owner.
        """
        store = self.store
        tip = repo.fetch(policy["remote"], policy["base"])
        if tip == ctx["base_sha"]:
            return True
        tree, paths = repo.merge(ctx["base_sha"], ctx["tree_sha"], tip)
        if tree is None:
            shown = ", ".join(paths[:5]) + (" and more" if len(paths) > 5 else "")
            store.fail(attempt_id, fence, "%s%s after the pull request was opened: %s" % (CONFLICT, tip[:12], shown),
                       consume=False, retry=False)
            return False
        hidden = store.hidden(ctx["task_id"])
        clash = self._clash(repo, hidden, tip)
        if clash:
            passed, reason = False, "the branch now has %s, where the acceptance tests were to go" % ", ".join(clash[:3])
        else:
            passed, reason, output = verify(repo, self.runner, hidden=hidden, base_sha=tip, tree_sha=tree,
                                            scope=ctx["scope"], policy=policy, timeout=ctx["limits"]["runtime_seconds"],
                                            scratch=self.home / "verify")
            store.save_verdict(attempt_id, base_sha=tip, tree_sha=tree, command_hash=command_hash(policy, hidden),
                               policy_hash=ctx["policy_hash"], passed=passed, reason=reason, output=output)
        if passed:
            return True
        store.fail(attempt_id, fence, "the branch moved to %s after the pull request was opened, and the change no "
                   "longer passes there: %s" % (tip[:12], reason), consume=False, retry=False)
        return False

    def _send_back(self, attempt_id, fence, ctx, reason):
        """End an attempt whose pull request is open, for a reason found after it was published.

        When another attempt is left it will open its own pull request, so this one is closed first. Otherwise
        the task is blocked and the pull request stays open for the owner.
        """
        store = self.store
        if store.attempts_left(attempt_id) > 0:
            close = store.intent(attempt_id, fence, attempt_id + ":close", "CLOSE", {"number": ctx["pr_number"]})
            if close["state"] != "CONFIRMED":
                self.github.close_pr(ctx["repository"], ctx["pr_number"])
                store.confirm(close["id"], str(ctx["pr_number"]))
            store.fail(attempt_id, fence, reason)
        else:
            store.fail(attempt_id, fence, reason, retry=False)

    def _asked(self, policy, ctx):
        """What a reviewer the policy lists asked to have changed on this attempt's pull request, or None."""
        names = review_settings(policy)["reviewers"]
        if not names:
            return None
        repository, number = ctx["repository"], ctx["pr_number"]
        return review.wanted(names, self.github.reviews(repository, number),
                             self.github.line_comments(repository, number), self.github.comments(repository, number))

    def _merge_intent(self, attempt_id, fence, ctx):
        return self.store.intent(attempt_id, fence, attempt_id + ":merge", "MERGE",
                                 {"number": ctx["pr_number"], "sha": ctx["commit_sha"]})

    def _merge(self, attempt_id, fence, ctx):
        """Merge the pull request, only if its head is still the verified commit."""
        operation = self._merge_intent(attempt_id, fence, ctx)
        crash_point("merge.after_intent")
        try:
            merge_sha = self.merge_github.merge_pr(ctx["repository"], ctx["pr_number"], sha=ctx["commit_sha"],
                                                   method=ctx["policy"]["autonomy"]["merge_method"])
        except GitHubError as exc:
            if exc.status in (405, 409, 422):
                # GitHub's reason is what the owner needs: a required review, a check that branch protection
                # expects and `required_checks` does not list, a merge method the repository does not allow.
                said = exc.said()
                raise Conflict("GitHub refused the merge (%s)%s" % (exc.status, ": " + said if said else "")) from None
            raise
        crash_point("merge.after_merge")
        self.store.confirm(operation["id"], merge_sha)

    def _record_merge(self, attempt_id, fence, ctx, merge_sha):
        """The merge is visible on GitHub; make sure its operation record says so (it may predate a crash)."""
        operation = self._merge_intent(attempt_id, fence, ctx)
        if operation["state"] != "CONFIRMED":
            self.store.confirm(operation["id"], merge_sha)
