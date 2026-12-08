"""Publish a verified tree: deterministic commit, push, pull request.

Each external effect is recorded as an intent before it is sent and confirmed
after it is observed. On a retry the remote is inspected first, so a crash at
any point never produces a second branch or a second pull request.
"""
from __future__ import annotations

import os
import signal

from .store import Conflict, acceptance_settings
from .verify import command_hash


class PublishRefused(Conflict):
    pass


def crash_point(name):
    """Test hook: die here, as SIGKILL would, when LOOPN_CRASH_AT names this point."""
    if os.environ.get("LOOPN_CRASH_AT") == name:
        os.kill(os.getpid(), signal.SIGKILL)


def branch_name(ctx):
    return "loopn/%s-%s-%d" % (ctx["local_id"], ctx["task_id"][:8], ctx["n"])


TITLE_LENGTH = 72


def pr_title(ctx):
    """"<task id>: <first line of the acceptance>", which the planner is asked to make a short title; a longer
    line is cut at a word and ends in an ellipsis."""
    line = " ".join(ctx["acceptance"].strip().splitlines()[0].split())
    if len(line) > TITLE_LENGTH:
        cut = line[:TITLE_LENGTH - 1]
        if " " in cut:
            cut = cut.rsplit(" ", 1)[0]
        line = cut.rstrip(" ,;:.") + "…"
    return "%s: %s" % (ctx["local_id"], line)


def marker(ctx):
    return "<!-- loopn:task=%s attempt=%d -->" % (ctx["task_id"], ctx["n"])


def pull_body(ctx, policy, changes, hidden, previous, shipped=()):
    """What Loopn itself checked, for the person reviewing the pull request. Nothing here comes from the agent."""
    shown = ", ".join("`%s`" % path for _, path in changes[:10]) + (" and more" if len(changes) > 10 else "")
    rows = [("Change", "%d file%s: %s" % (len(changes), "" if len(changes) == 1 else "s", shown)),
            ("Scope", "inside `%s`; no protected path touched" % "`, `".join(ctx["scope"]["paths"])),
            ("Symlinks, size, secrets", "none found"),
            ("Project tests", "passed on a clean checkout: `%s`" % " ".join(policy["test_command"]))]
    if hidden:
        added = "; added to this pull request: " + ", ".join("`%s`" % path for path in sorted(shipped)) if shipped else ""
        rows += [("Acceptance tests", "written before the agent started and never shown to it; "
                                      "they fail on the base commit and pass on this change" + added),
                 ("Canary", "the same tests with one expected value changed fail on this change, as they must")]
    rows.append(("Attempt", "%d of %d" % (ctx["n"], ctx["limits"]["max_attempts"])))
    lines = ["### Loopn verification", "", "| Check | Result |", "| --- | --- |"]
    lines += ["| %s | %s |" % row for row in rows]
    if hidden and hidden.get("behaviors"):
        lines += ["", "The acceptance tests check:"] + ["- " + behavior for behavior in hidden["behaviors"]]
    if previous:
        lines += ["", "The previous attempt was rejected: %s" % " ".join(str(previous["reason"]).split())[:400]]
    return "\n".join(lines)


def publish(store, repo, github, attempt_id, fence):
    """Returns (commit_sha, branch, pr_number). Safe to call again after any interruption."""
    ctx = store.context(attempt_id)
    policy, base, tree = ctx["policy"], ctx["base_sha"], ctx["tree_sha"]
    hidden = store.hidden(ctx["task_id"])
    if not store.passing_verdict(base_sha=base, tree_sha=tree, command_hash=command_hash(policy, hidden),
                                 policy_hash=ctx["policy_hash"]):
        raise PublishRefused("no passing verdict for this exact tree, base, test command and policy")
    shipped = hidden["tests"] if hidden and acceptance_settings(policy)["publish_tests"] else {}
    if shipped:     # the verdict covers this exact tree plus these tests: they ran together on the candidate
        tree = repo.with_files(tree, shipped)
    title = pr_title(ctx)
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
            previous = store.last_failure(ctx["task_id"]) if ctx["n"] > 1 else None
            report = pull_body(ctx, policy, repo.changes(base, tree), hidden, previous, shipped)
            body = "%s\n\n%s\n\nBase `%s`, tree `%s`.\n\n%s\n" % (
                ctx["acceptance"].strip(), report, base[:12], tree[:12], marker(ctx))
            existing = github.create_pr(ctx["repository"], base=policy["base"], branch=branch,
                                        title=title, body=body)
            crash_point("publish.after_pr")
        if existing["head_sha"] != commit or marker(ctx) not in existing["body"]:
            raise Conflict("pull request for %s is not the one this attempt would create" % branch)
        number = existing["number"]
        store.confirm(pull["id"], str(number))

    store.advance(attempt_id, fence, "PUBLISHED", commit_sha=commit, branch=branch, pr_number=number)
    return commit, branch, number
