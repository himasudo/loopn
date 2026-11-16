"""Publish a verified tree: deterministic commit, push, pull request.

Each external effect is recorded as an intent before it is sent and confirmed
after it is observed. On a retry the remote is inspected first, so a crash at
any point never produces a second branch or a second pull request.
"""
from __future__ import annotations

import os
import signal

from .store import Conflict
from .verify import command_hash


class PublishRefused(Conflict):
    pass


def crash_point(name):
    """Test hook: die here, as SIGKILL would, when LOOPN_CRASH_AT names this point."""
    if os.environ.get("LOOPN_CRASH_AT") == name:
        os.kill(os.getpid(), signal.SIGKILL)


def branch_name(ctx):
    return "loopn/%s-%s-%d" % (ctx["local_id"], ctx["task_id"][:8], ctx["n"])


def marker(ctx):
    return "<!-- loopn:task=%s attempt=%d -->" % (ctx["task_id"], ctx["n"])


def publish(store, repo, github, attempt_id, fence):
    """Returns (commit_sha, branch, pr_number). Safe to call again after any interruption."""
    ctx = store.context(attempt_id)
    policy, base, tree = ctx["policy"], ctx["base_sha"], ctx["tree_sha"]
    hidden = store.hidden(ctx["task_id"])
    if not store.passing_verdict(base_sha=base, tree_sha=tree, command_hash=command_hash(policy, hidden),
                                 policy_hash=ctx["policy_hash"]):
        raise PublishRefused("no passing verdict for this exact tree, base, test command and policy")
    title = "%s: %s" % (ctx["local_id"], ctx["acceptance"].strip().splitlines()[0][:72])
    author = policy["author"]
    commit = repo.commit(tree, base, title + "\n\n" + ctx["acceptance"].strip() + "\n",
                         name=author["name"], email=author["email"], when=ctx["started"])
    branch, remote = branch_name(ctx), policy["remote"]

    push = store.intent(attempt_id, fence, attempt_id + ":push", "PUSH", {"branch": branch, "sha": commit})
    if push["state"] != "CONFIRMED":
        crash_point("publish.after_push_intent")
        head = repo.remote_head(remote, branch)
        if head is None:
            repo.push(remote, commit, branch)
            crash_point("publish.after_push")
        elif head != commit:
            raise Conflict("remote branch %s already points at a different commit" % branch)
        store.confirm(push["id"], commit)

    pull = store.intent(attempt_id, fence, attempt_id + ":pr", "PR",
                        {"branch": branch, "sha": commit, "base": policy["base"]})
    if pull["state"] == "CONFIRMED":
        number = int(pull["external_ref"])
    else:
        crash_point("publish.after_pr_intent")
        existing = github.find_pr(ctx["repository"], branch)
        if existing is None:
            body = "%s\n\nBase `%s`, tree `%s`. Tests passed on a clean checkout: `%s`.\n\n%s\n" % (
                ctx["acceptance"].strip(), base[:12], tree[:12], " ".join(policy["test_command"]), marker(ctx))
            existing = github.create_pr(ctx["repository"], base=policy["base"], branch=branch,
                                        title=title, body=body)
            crash_point("publish.after_pr")
        if existing["head_sha"] != commit or marker(ctx) not in existing["body"]:
            raise Conflict("pull request for %s is not the one this attempt would create" % branch)
        number = existing["number"]
        store.confirm(pull["id"], str(number))

    store.advance(attempt_id, fence, "PUBLISHED", commit_sha=commit, branch=branch, pr_number=number)
    return commit, branch, number
