"""Drive one attempt through its stages.

    CLAIMED -> WORKSPACE -> FROZEN -> VERIFIED -> PUBLISHED -> CI_GREEN -> done

The recorded stage is the last one that finished. After a restart the attempt
is claimed again with a new fence and continues from that stage. Stages before
PUBLISHED have no external effect and are simply redone; publishing reconciles
with the remote before sending anything.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil

from . import ci
from .adapters.base import ADAPTER_UNAVAILABLE, OK
from .gitio import Repo, UnsafeWorkspace
from .publish import crash_point, publish
from .store import Cancelled, Conflict, StaleFence
from .verify import command_hash, verify

IDLE, PROGRESS, WAITING = "idle", "progress", "waiting"

# Every place the tests can kill the controller. tests/test_crash_matrix.py kills at each one.
KILL_POINTS = (
    "after_claim", "after_workspace", "after_agent", "after_freeze", "after_tests", "after_verify",
    "publish.after_push_intent", "publish.after_push", "publish.after_pr_intent", "publish.after_pr",
    "after_publish", "after_ci_green", "before_complete",
)


class Pipeline:
    def __init__(self, store, home, *, adapters, github, runner, owner=None, poll=15, route=None):
        self.store, self.home = store, Path(home)
        self.adapters, self.github, self.runner = adapters, github, runner
        self.owner = owner or "controller-%d" % os.getpid()
        self.poll = poll
        self.route = route or (lambda ctx: next(iter(adapters)))
        # Nothing else runs in this home (the store lock guarantees it), so any
        # verification checkout found here was left by a controller that died.
        shutil.rmtree(self.home / "verify", ignore_errors=True)

    def repo(self, ctx):
        return Repo(self.home / "repos" / (ctx["project_id"] + ".git"))

    def workspace(self, attempt_id):
        return self.home / "work" / attempt_id

    def tick(self):
        """Claim one attempt and move it as far as it can go. Returns idle, progress or waiting."""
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

    def _drive(self, attempt_id, fence):
        store = self.store
        while True:
            ctx = store.context(attempt_id)
            repo, policy, stage = self.repo(ctx), ctx["policy"], ctx["stage"]

            if stage == "CLAIMED":
                base = repo.fetch(policy["remote"], policy["base"])
                store.advance(attempt_id, fence, "WORKSPACE", base_sha=base, adapter=self.route(ctx))
                crash_point("after_workspace")

            elif stage == "WORKSPACE":
                work = self.workspace(attempt_id)
                self._cleanup(attempt_id)  # an interrupted agent run is discarded, never reused
                work.parent.mkdir(parents=True, exist_ok=True)
                repo.export(ctx["base_sha"], work)
                adapter = self.adapters[ctx["adapter"]]
                result = adapter.run(work, task_id=ctx["local_id"], attempt=ctx["n"],
                                     prompt=ctx["acceptance"], timeout=ctx["limits"]["runtime_seconds"])
                crash_point("after_agent")
                if result.status in ADAPTER_UNAVAILABLE:
                    store.fail(attempt_id, fence, "adapter %s: %s" % (ctx["adapter"], result.status),
                               consume=False, retry=False)
                    self._cleanup(attempt_id)
                    return PROGRESS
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
                passed, reason, output = verify(
                    repo, self.runner, base_sha=ctx["base_sha"], tree_sha=ctx["tree_sha"], scope=ctx["scope"],
                    policy=policy, timeout=ctx["limits"]["runtime_seconds"], scratch=self.home / "verify")
                crash_point("after_tests")
                store.save_verdict(attempt_id, base_sha=ctx["base_sha"], tree_sha=ctx["tree_sha"],
                                   command_hash=command_hash(policy), policy_hash=ctx["policy_hash"],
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
                    store.fail(attempt_id, fence, "CI on %s: %s" % (ctx["commit_sha"][:12], detail), retry=False)
                    return PROGRESS
                store.advance(attempt_id, fence, "CI_GREEN")
                crash_point("after_ci_green")

            elif stage == "CI_GREEN":
                pull = self.github.get_pr(ctx["repository"], ctx["pr_number"])
                if pull["head_sha"] != ctx["commit_sha"]:
                    store.fail(attempt_id, fence, "pull request head changed after verification", retry=False)
                    return PROGRESS
                if pull["merged"]:
                    crash_point("before_complete")
                    store.complete(attempt_id, fence, pull["merge_sha"] or ctx["commit_sha"])
                    return PROGRESS
                if pull["state"] != "open":
                    store.fail(attempt_id, fence, "pull request closed without merge", retry=False)
                    return PROGRESS
                store.release(attempt_id, fence, retry_in=self.poll)
                return WAITING

            else:
                raise Conflict("unknown stage " + stage)
