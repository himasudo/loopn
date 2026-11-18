"""Minimal GitHub REST client: pull requests, check runs and what reviewers wrote. Standard library only."""
from __future__ import annotations

import http.client
import ipaddress
import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request


# When GitHub refuses a request for its rate limit and does not say for how long, the wait it advises for a secondary
# limit; and the longest wait taken from what it says, since a limit on a token resets within the hour.
RATE_LIMIT_WAIT = 60
RATE_LIMIT_CAP = 3600

# The first "message" in the text of a JSON answer, which is where GitHub says why it refused. A regular expression
# and not a parser, because the text kept of an error may have been cut short in the middle of the object.
_MESSAGE = re.compile(r'"message"\s*:\s*("(?:[^"\\]|\\.)*")')


class GitHubError(RuntimeError):
    def __init__(self, status, message=""):
        super().__init__("GitHub request failed (%s) %s" % (status, message))
        self.status = status
        self.message = message

    def said(self):
        """GitHub's own words for the refusal, on one line: the `message` of its JSON answer when it can be read,
        else the text as it came. Empty when GitHub said nothing."""
        text = self.message if isinstance(self.message, str) else ""
        found = _MESSAGE.search(text)
        if found:
            try:
                text = json.loads(found.group(1))
            except ValueError:
                pass
        return " ".join(text.split())


class RateLimited(GitHubError):
    """GitHub refused the request because of a rate limit, so it did nothing, and it may be sent again after
    `wait` seconds. Nothing here waits: whoever called decides how to spend the time."""
    def __init__(self, status, wait, message=""):
        super().__init__(status, "rate limit, to be tried again in %d s: %s" % (wait, message))
        self.wait = wait


class TokenRefused(GitHubError):
    """GitHub does not accept the token it was sent (a 401): it has expired or been revoked, it is not a GitHub
    token, or there was none to send. The same token is refused every time, so nothing retries after this.

    `label` is what the token is called to the person (the variable it is read from), `sent` whether there was
    one. The request, or the git command, had no effect."""
    def __init__(self, label="the token", message="", sent=True):
        super().__init__(401, message)
        self.label, self.sent = label, sent

    def __str__(self):
        if not self.sent:
            return "GitHub wants a token (401) and %s is empty or not set" % self.label
        said = self.said()
        return "GitHub refused %s (401%s): it has expired or been revoked, or it is not a GitHub token" % (
            self.label, ": " + said if said else "")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # never forward the token to another host


def _checked(api_url):
    """The API address without a trailing slash, or ValueError: the token is sent to it, so it must be https
    (http only for this machine, which the tests and a local stand-in use). The address is not repeated in the
    error, since it may carry a password."""
    parts = urllib.parse.urlsplit(api_url if isinstance(api_url, str) else "")
    host = parts.hostname or ""
    try:
        here = ipaddress.ip_address(host).is_loopback
    except ValueError:
        here = host == "localhost"
    if not host or not (parts.scheme == "https" or (parts.scheme == "http" and here)):
        raise ValueError("the GitHub API address must start with https:// (http:// is allowed only for localhost)")
    return api_url.rstrip("/")


def _text(error):
    """What GitHub said with an error status, cut short. The body may itself be cut short in transit."""
    try:
        return error.read().decode("utf-8", "replace")[:200]
    except (OSError, http.client.HTTPException):
        return ""


def _whole(value):
    """A header's value as a whole number, or None. Not float(): that accepts nan and inf."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _rate_limit_wait(code, headers, text, now):
    """Seconds to wait if this error answer is a rate limit, else None.

    A 429 always is one. A 403 is also what a token without permission gets, so it counts only when GitHub says
    it is a limit: it sends Retry-After, or says no requests are left, or names the limit in its message.
    The wait is what GitHub gives: Retry-After, else the time the limit resets, else RATE_LIMIT_WAIT.
    """
    headers = {str(name).lower(): value for name, value in headers.items()}
    retry_after = _whole(headers.get("retry-after"))
    reset = _whole(headers.get("x-ratelimit-reset"))
    exhausted = _whole(headers.get("x-ratelimit-remaining")) == 0
    named = any(phrase in text.lower() for phrase in ("rate limit", "abuse detection"))
    if not (code == 429 or (code == 403 and ("retry-after" in headers or exhausted or named))):
        return None
    if retry_after is not None:
        wait = retry_after
    elif exhausted and reset is not None:
        wait = math.ceil(reset - now) + 1
    else:
        wait = RATE_LIMIT_WAIT
    return min(max(wait, 1), RATE_LIMIT_CAP)


def _pr(value):
    return {"number": value["number"], "head_sha": value["head"]["sha"], "branch": value["head"]["ref"],
            "state": value["state"], "merged": bool(value.get("merged_at")),
            "merge_sha": value.get("merge_commit_sha"), "body": value.get("body") or ""}


class GitHub:
    def __init__(self, api_url="https://api.github.com", token_provider=lambda: "", timeout=30, retry_delay=0.5,
                 clock=time.time, label="the token"):
        self.api = _checked(api_url)
        self.token_provider = token_provider
        self.label = label          # what the token is called when GitHub refuses it
        self.timeout = timeout
        self.retry_delay = retry_delay
        self.clock = clock
        self.opener = urllib.request.build_opener(_NoRedirect)

    def _request(self, method, path, body=None):
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                   "User-Agent": "loopn"}
        token = self.token_provider()
        if token:
            headers["Authorization"] = "Bearer " + token
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.api + path, data=data, headers=headers, method=method)
        # Only a read is repeated. A write is never sent twice here: publishing and merging reconcile
        # with GitHub after an uncertain answer instead.
        tries = 3 if method == "GET" else 1
        for attempt in range(1, tries + 1):
            try:
                with self.opener.open(request, timeout=self.timeout) as response:
                    return json.loads(response.read().decode("utf-8") or "null")
            except urllib.error.HTTPError as exc:
                if attempt < tries and exc.code in (500, 502, 503, 504):
                    time.sleep(self.retry_delay * attempt)
                    continue
                text = _text(exc)
                if exc.code == 401:      # the same token gets the same answer: not repeated, and not worth waiting for
                    raise TokenRefused(self.label, text, sent=bool(token)) from None
                # Not repeated here, for a read or a write: GitHub did nothing with it, but the time to wait is
                # minutes, and what to do meanwhile is for the caller.
                wait = _rate_limit_wait(exc.code, getattr(exc, "headers", None) or {}, text, self.clock())
                if wait is not None:
                    raise RateLimited(exc.code, wait, text) from None
                raise GitHubError(exc.code, text) from None
            except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as exc:
                if attempt < tries:
                    time.sleep(self.retry_delay * attempt)
                    continue
                raise GitHubError("network", type(exc).__name__) from None

    def repository(self, repository):
        """What the token can see of the repository: whether this account may push to it (None when GitHub
        does not say) and its default branch."""
        value = self._request("GET", "/repos/%s" % repository)
        permissions = value.get("permissions")
        return {"push": permissions.get("push") if isinstance(permissions, dict) else None,
                "default_branch": value.get("default_branch")}

    def find_pr(self, repository, branch):
        """The pull request whose head is this branch of this repository, or None."""
        owner = repository.split("/")[0]
        query = urllib.parse.urlencode({"head": owner + ":" + branch, "state": "all", "per_page": "100"})
        rows = [row for row in self._request("GET", "/repos/%s/pulls?%s" % (repository, query))
                if row["head"]["ref"] == branch]
        return _pr(rows[0]) if rows else None

    def create_pr(self, repository, *, base, branch, title, body):
        return _pr(self._request("POST", "/repos/%s/pulls" % repository,
                                 {"base": base, "head": branch, "title": title, "body": body}))

    def get_pr(self, repository, number):
        return _pr(self._request("GET", "/repos/%s/pulls/%d" % (repository, number)))

    def merge_pr(self, repository, number, *, sha, method):
        """Merge only if the pull request head is still exactly `sha`. Returns the merge commit SHA."""
        value = self._request("PUT", "/repos/%s/pulls/%d/merge" % (repository, number),
                              {"sha": sha, "merge_method": method})
        if not value.get("merged"):
            raise GitHubError(405, value.get("message", "not merged"))
        return value["sha"]

    def close_pr(self, repository, number):
        self._request("PATCH", "/repos/%s/pulls/%d" % (repository, number), {"state": "closed"})

    def check_runs(self, repository, sha, pages=10):
        """The check runs of a commit. GitHub sends 100 at a time and says how many there are in all, so a commit
        with more is read page by page (up to `pages`). A required check on a page not read would look like one
        that never came, and the attempt would wait for it until the CI timeout."""
        rows = []
        for page in range(1, pages + 1):
            value = self._request("GET", "/repos/%s/commits/%s/check-runs?per_page=100&page=%d" % (repository, sha, page))
            batch = value["check_runs"]
            rows += batch
            total = value.get("total_count")
            if not batch or not isinstance(total, int) or len(rows) >= total:
                break
        return [{"name": run["name"], "status": run["status"], "conclusion": run.get("conclusion")} for run in rows]

    def _pages(self, path, pages=3):
        """Up to `pages` pages of a list, 100 rows each, oldest first."""
        rows = []
        for page in range(1, pages + 1):
            batch = self._request("GET", "%s?per_page=100&page=%d" % (path, page))
            rows += batch
            if len(batch) < 100:
                break
        return rows

    def reviews(self, repository, number):
        """The reviews of a pull request: who, which state, what they said."""
        return [{"id": row["id"], "user": (row.get("user") or {}).get("login") or "", "state": row.get("state") or "",
                 "body": row.get("body") or ""}
                for row in self._pages("/repos/%s/pulls/%d/reviews" % (repository, number))]

    def line_comments(self, repository, number):
        """The comments made on lines of the change, each with the review it belongs to."""
        return [{"id": row["id"], "review": row.get("pull_request_review_id"), "user": (row.get("user") or {}).get("login") or "",
                 "path": row.get("path") or "", "line": row.get("line") or row.get("original_line"), "body": row.get("body") or ""}
                for row in self._pages("/repos/%s/pulls/%d/comments" % (repository, number))]

    def comments(self, repository, number):
        """The comments in the pull request's conversation."""
        return [{"id": row["id"], "user": (row.get("user") or {}).get("login") or "", "body": row.get("body") or ""}
                for row in self._pages("/repos/%s/issues/%d/comments" % (repository, number))]
