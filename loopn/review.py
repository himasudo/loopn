"""What a reviewer asked for on a pull request Loopn opened.

Comments on a pull request are text from other people. Loopn acts only on comments from the logins the project's
policy lists, and only when one of them asks: a review that requests changes, or a line starting with
`/loopn fix` in a review or a comment. (GitHub does not let anyone request changes on their own pull request,
and Loopn opens its pull requests with the owner's token, so for the owner the command is the way to ask.)
Everything those reviewers wrote on the pull request then goes to the next attempt as its feedback.
"""
from __future__ import annotations

import re

COMMAND = re.compile(r"^\s*/loopn\s+fix\b[ \t]*(.*)$", re.I)
MAX_ITEMS, MAX_ITEM, MAX_TOTAL = 30, 1500, 8000
_DECISIONS = ("APPROVED", "CHANGES_REQUESTED", "DISMISSED")


def _lines(body):
    """The lines of a comment that are not the command itself; what follows the command on its line is kept."""
    kept, asked = [], False
    for line in (body or "").replace("\r", "").split("\n"):
        found = COMMAND.match(line)
        if found:
            asked = True
            line = found.group(1).strip()
        if line.strip():
            kept.append(line.rstrip())
    return "\n".join(kept), asked


def wanted(reviewers, reviews, line_comments, comments):
    """The feedback for the next attempt if one of `reviewers` asked for changes, otherwise None.

    `reviews`, `line_comments` and `comments` are the lists the GitHub client returns, oldest first. A review
    still being written (PENDING) is not yet anyone's request. A request for changes stands until the same
    reviewer approves or the review is dismissed.
    """
    allowed = {name.lower() for name in reviewers}
    mine = lambda row: str(row.get("user") or "").lower() in allowed
    decisions = {}
    for review in reviews:
        if mine(review) and review["state"] in _DECISIONS:
            decisions[review["user"].lower()] = review["state"]
    asked = "CHANGES_REQUESTED" in decisions.values()
    pending = {review["id"] for review in reviews if review["state"] == "PENDING"}
    items = []
    for review in reviews:
        if mine(review) and review["state"] != "PENDING":
            text, command = _lines(review["body"])
            asked = asked or command
            if text:
                items.append("%s, in a review: %s" % (review["user"], text))
    for comment in line_comments:
        if mine(comment) and comment.get("review") not in pending:
            text, command = _lines(comment["body"])
            asked = asked or command
            if text:
                items.append("%s, on %s%s: %s" % (comment["user"], comment["path"],
                                                  ":%s" % comment["line"] if comment.get("line") else "", text))
    for comment in comments:
        if mine(comment):
            text, command = _lines(comment["body"])
            asked = asked or command
            if text:
                items.append("%s: %s" % (comment["user"], text))
    if not asked:
        return None
    shown, size = [], 0
    for item in items[:MAX_ITEMS]:
        item = item if len(item) <= MAX_ITEM else item[:MAX_ITEM] + " ..."
        if size + len(item) > MAX_TOTAL:
            break
        shown.append(item)
        size += len(item)
    text = "a reviewer asked for changes to this pull request."
    if shown:
        text += " What they wrote:\n" + "\n".join("- " + item.replace("\n", "\n  ") for item in shown)
        if len(shown) < len(items):
            text += "\n(%d more comments are not shown)" % (len(items) - len(shown))
    else:
        text += " They did not say what to change."
    return text
