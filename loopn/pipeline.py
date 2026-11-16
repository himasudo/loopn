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
requests; `assisted` only merges; `supervised` waits for the owner for both.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil

from . import ci, live
from .adapters.base import ADAPTER_UNAVAILABLE, OK
from .agents import AgentsUnavailable, Fleet
from .github import GitHubError
from .gitio import Repo, UnsafeWorkspace
from .planner import check_plan
from .publish import crash_point, publish
from .store import AUTONOMY_PRINCIPAL, Cancelled, Conflict, InvalidManifest, StaleFence, acceptance_settings
from .tester import check_hidden
from .verify import check_tests, command_hash, verify

IDLE, PROGRESS, WAITING = "idle", "progress", "waiting"

# Every place the tests can kill the controller. tests/test_crash_matrix.py kills at each one.
KILL_POINTS = (
    "after_plan", "after_plan_recorded", "after_plan_approved",
    "after_claim", "after_tests_written", "after_workspace", "after_agent", "after_freeze", "after_tests", "after_verify",
    "publish.after_push_intent", "publish.after_push", "publish.after_pr_intent", "publish.after_pr",
    "after_publish", "after_ci_green", "merge.after_intent", "merge.after_merge", "before_complete",
)


class Pipeline:
    def __init__(self, store, home, *, adapters, github, runner, planner=None, tester=None, merge_github=None,
                 git_token=None, owner=None, poll=15, route=None, fleet=None):
        self.store, self.home = store, Path(home)
        self.adapters, self.github, self.runner = adapters, github, runner
        self.planner, self.tester = planner, tester
        self.merge_github = merge_github or github   # merging can use its own credential
        self.git_token = git_token                   # for fetch and push over HTTPS; never given to an agent
        self.owner = owner or "controller-%d" % os.getpid()
        self.poll = poll
        self.fleet = fleet or Fleet(store, adapters)   # which agent is usable now, and which one an attempt gets
        self.route = route or self.fleet.route
        # Nothing else runs in this home (the store lock guarantees it), so any
        # checkout found here was left by a controller that died.
        for leftover in ("verify", "plan", "tester"):
            shutil.rmtree(self.home / leftover, ignore_errors=True)
        live.prune(self.home / "live")

    def repo(self, project_id):
        return Repo(self.home / "repos" / (project_id + ".git"), token=self.git_token)

    def workspace(self, attempt_id):
        return self.home / "work" / attempt_id

    def live_file(self, kind, ident):
        """Where what an agent does is copied for `loopn serve` while it works (kind: plan, tests, attempt)."""
        return self.home / "live" / ("%s-%s.jsonl" % (kind, ident))

    def tick(self):
        """Move one goal or one attempt as far as it can go. Returns idle, progress or waiting."""
        if self._goals():
            return PROGRESS
        attempt = self.store.claim(self.owner)
        if attempt is None:
            return IDLE
        attempt_id, fence = attempt["id"], attempt["fence"]
        crash_point("after_claim")
        try:
            return self._drive(attempt_id, fence)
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
        except Exception:
            # Unexpected or transient (network, git). Keep the attempt; retry later.
            try:
                self.store.release(attempt_id, fence, retry_in=self.poll)
            except Conflict:
                pass
            raise

    def run(self, max_ticks=1000):
        """Tick until nothing is runnable or everything left is waiting on GitHub."""
        waiting = 0
        for _ in range(max_ticks):
            state = self.tick()
            if state == IDLE:
                return WAITING if waiting else IDLE
            waiting = waiting + 1 if state == WAITING else 0
            if waiting >= 2:
                break
        return WAITING

    def _cleanup(self, attempt_id):
        shutil.rmtree(self.workspace(attempt_id), ignore_errors=True)

    # ---- goals: plan, approve, finish ---------------------------------------------------

    def _goals(self):
        """Advance each project's current goal by one step. True if anything changed.

        Every step is decided from recorded state, so a restart repeats at most
        the planner run, which has no external effect.
        """
        store, changed = self.store, False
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
                elif state == "PLANNED":
                    manifest = next(p for p in store.read("phases") if p["id"] == goal["phase_id"])["manifest"]
                    reason = check_plan(json.loads(manifest), policy)
                    if policy["autonomy"]["level"] != "autonomous":
                        reason = "autonomy level is %s" % policy["autonomy"]["level"]
                    if reason:
                        store.set_goal(goal["id"], "NEEDS_OWNER", reason)
                    else:
                        nonce = store.request_approval(goal["phase_id"], AUTONOMY_PRINCIPAL)
                        store.decide(nonce, AUTONOMY_PRINCIPAL, grant=True)
                        crash_point("after_plan_approved")
                        store.set_goal(goal["id"], "RUNNING")
                    changed = True
            elif state == "RUNNING":
                finished, reason = store.goal_progress(goal["id"])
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
        try:
            repo.export(repo.fetch(policy["remote"], policy["base"]), work)
            try:
                with live.tee(self.live_file("plan", goal["id"]), "planner"):
                    manifest = self.planner.plan(goal["text"], work, policy=policy)
                crash_point("after_plan")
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
        shutil.rmtree(work, ignore_errors=True)
        work.parent.mkdir(parents=True, exist_ok=True)
        try:
            repo.export(base, work)
            existing = set(repo.entries(base))
            refused = None
            for _ in range(2):          # one retry, told why the first answer was refused
                try:
                    with live.tee(self.live_file("tests", ctx["task_id"]), "tester"):
                        hidden = self.tester.write(ctx["local_id"], ctx["acceptance"], work, policy, refused,
                                                   avoid=implementer)
                    check_hidden(hidden, existing, settings)
                    refused = check_tests(repo, self.runner, base_sha=base, hidden=hidden, policy=policy,
                                          timeout=ctx["limits"]["runtime_seconds"], scratch=self.home / "verify")
                except (ValueError, TypeError, KeyError) as exc:
                    refused = "%s: %s" % (type(exc).__name__, exc)
                if refused is None:
                    break
            else:
                return "could not write usable acceptance tests: " + refused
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
                with live.tee(self.live_file("attempt", attempt_id), ctx["adapter"]):
                    result = adapter.run(work, task_id=ctx["local_id"], attempt=ctx["n"], prompt=ctx["acceptance"],
                                         timeout=ctx["limits"]["runtime_seconds"], feedback=feedback)
                crash_point("after_agent")
                if result.status in ADAPTER_UNAVAILABLE:
                    # Not the task's fault: mark the agent down and route the same attempt again.
                    store.agent_unavailable(attempt_id, fence, ctx["adapter"], result.status,
                                            self.fleet.until(result.status), result.detail)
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
                publish(store, repo, self.github, attempt_id, fence)
                crash_point("after_publish")

            elif stage == "PUBLISHED":
                runs = self.github.check_runs(ctx["repository"], ctx["commit_sha"])
                state, detail = ci.evaluate(runs, policy["required_checks"])
                if state == ci.PENDING:
                    store.release(attempt_id, fence, retry_in=self.poll)
                    return WAITING
                if state == ci.FAILURE:
                    reason = "CI on %s: %s" % (ctx["commit_sha"][:12], detail)
                    if store.attempts_left(attempt_id) > 0:
                        # Another attempt will open its own pull request; close this one first.
                        close = store.intent(attempt_id, fence, attempt_id + ":close", "CLOSE",
                                             {"number": ctx["pr_number"]})
                        if close["state"] != "CONFIRMED":
                            self.github.close_pr(ctx["repository"], ctx["pr_number"])
                            store.confirm(close["id"], str(ctx["pr_number"]))
                        store.fail(attempt_id, fence, reason)
                    else:
                        store.fail(attempt_id, fence, reason, retry=False)
                    return PROGRESS
                store.advance(attempt_id, fence, "CI_GREEN")
                crash_point("after_ci_green")

            elif stage == "CI_GREEN":
                pull = self.github.get_pr(ctx["repository"], ctx["pr_number"])
                if pull["head_sha"] != ctx["commit_sha"]:
                    store.fail(attempt_id, fence, "pull request head changed after verification", retry=False)
                    return PROGRESS
                merges = policy["autonomy"]["level"] in ("autonomous", "assisted")
                if pull["merged"]:
                    merge_sha = pull["merge_sha"] or ctx["commit_sha"]
                    if merges:
                        self._record_merge(attempt_id, fence, ctx, merge_sha)
                    crash_point("before_complete")
                    store.complete(attempt_id, fence, merge_sha)
                    return PROGRESS
                if pull["state"] != "open":
                    store.fail(attempt_id, fence, "pull request closed without merge", retry=False)
                    return PROGRESS
                if not merges:
                    store.release(attempt_id, fence, retry_in=self.poll)
                    return WAITING
                self._merge(attempt_id, fence, ctx)   # then loop: the next pass sees it merged

            else:
                raise Conflict("unknown stage " + stage)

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
                raise Conflict("GitHub refused the merge (%s)" % exc.status) from None
            raise
        crash_point("merge.after_merge")
        self.store.confirm(operation["id"], merge_sha)

    def _record_merge(self, attempt_id, fence, ctx, merge_sha):
        """The merge is visible on GitHub; make sure its operation record says so (it may predate a crash)."""
        operation = self._merge_intent(attempt_id, fence, ctx)
        if operation["state"] != "CONFIRMED":
            self.store.confirm(operation["id"], merge_sha)
