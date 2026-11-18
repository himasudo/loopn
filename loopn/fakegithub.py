"""In-process fake of the GitHub endpoints Loopn uses, for tests and demos.

It reads branch heads from a local bare repository (the same one Loopn pushes
to), so a pull request's head SHA is whatever was really pushed. It can drop a
response after applying the effect, to exercise recovery from a lost reply, and
it can fail any request the way a bad gateway or a dropped connection does,
before or after the request took effect (`faults`, `flaky`), and it can refuse
requests for a rate limit (`limits`).
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import subprocess
import sys
import threading
import urllib.parse


class _Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        # A client killed in the middle of a request is an ordinary event in the tests that kill the controller.
        if not isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError)):
            super().handle_error(request, client_address)


# How a request can fail. "before": the request had no effect. "after": it took effect and the client was not told.
FAULTS = ("502 before", "drop before", "502 after", "drop after")


def flaky(rng, writes=0.3, reads=0.05):
    """A `faults` function for FakeGitHub: a read fails with probability `reads`, a write with probability
    `writes`, in one of the four ways above drawn evenly. `rng` is a random.Random."""
    def faults(method, path):
        if rng.random() < (reads if method == "GET" else writes):
            return rng.choice(FAULTS)
        return None
    return faults


class FakeGitHub:
    def __init__(self, remote):
        self.remote = str(remote)
        self.pulls = {}            # number -> dict
        self.checks = {}           # sha -> {name: {"status", "conclusion"}}
        self.requests = []         # (method, path)
        self.lose_response = set() # {"POST pulls"} or {"PUT merge"}: apply the effect once, then drop the reply
        self.faults = None         # (method, path) -> None or one of FAULTS: fail that request in that way
        self.faulted = []          # (method, path, fault) of every request failed that way
        self.limits = None         # (method, path) -> None or (status, headers, message): refuse that request for a
                                   # rate limit, as GitHub does, before it has any effect
        self.limited = []          # (method, path) of every request refused that way
        self.refuse_merge = False  # answer merge requests with 405, as branch protection would; a string is the reason given
        self.merges = 0            # merges performed through the API
        self.require_token = None  # when set, a request without this bearer token is answered with 401
        self.hidden_repositories = set()   # "owner/name" answered with 404, as for a repository the token cannot see
        self.read_only = False     # report that the account may not push
        self._ids = 0              # ids of reviews and comments
        self._lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, code, value, headers=()):
                data = json.dumps(value).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                for name, text in dict(headers).items():
                    self.send_header(name, str(text))
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _handle(self, method):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"null") if length else None
                headers = ()
                with fake._lock:
                    limit = fake.limits(method, self.path) if fake.limits else None
                    fault = None if limit else fake.faults(method, self.path) if fake.faults else None
                    if fault:
                        fake.faulted.append((method, self.path, fault))
                    if limit:                                  # refused at the door: nothing is recorded as served
                        fake.limited.append((method, self.path))
                        code, headers, message = limit
                        value, drop = {"message": message}, False
                    elif fault and fault.endswith("before"):     # not a request that was served: nothing is recorded
                        code, value, drop = 502, {"message": "Bad Gateway"}, fault.startswith("drop")
                    else:
                        fake.requests.append((method, self.path))
                        if fake.require_token and self.headers.get("Authorization") != "Bearer " + fake.require_token:
                            code, value, drop = 401, {"message": "Bad credentials"}, False
                        else:
                            code, value, drop = fake._route(method, self.path, body)
                        if fault == "502 after":
                            code, value = 502, {"message": "Bad Gateway"}
                        elif fault == "drop after":
                            drop = True
                if drop:
                    self.close_connection = True
                    self.connection.close()
                    return
                self._send(code, value, headers)

            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

            def do_PUT(self):
                self._handle("PUT")

            def do_PATCH(self):
                self._handle("PATCH")

        ThreadingHTTPServer.request_queue_size = 128     # a busy CI machine reset connections at the default of 5
        self.server = _Server(("127.0.0.1", 0), Handler)
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    # ---- test controls -----------------------------------------------------------------

    def _git(self, *args):
        return subprocess.run(["git", "--git-dir", self.remote, *args], check=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout.decode().strip()

    def set_check(self, sha, name, conclusion, status="completed"):
        with self._lock:
            self.checks.setdefault(sha, {})[name] = {"status": status, "conclusion": conclusion}

    def merge(self, number):
        """Put the pull request on its base branch, as an owner merge would (see `_merge`)."""
        with self._lock:
            if not self._merge(self.pulls[number]):
                raise AssertionError("pull request %d conflicts with its base branch" % number)

    def _merge(self, pull):
        """Merge the pull request into its base branch. True when it was merged, False when it conflicts.

        When nothing arrived on the branch since the change was made, the branch is fast-forwarded to the head. When
        something did, the change is merged onto the branch as it is now, in one new commit on top of it, as GitHub
        does; the pushes in between are kept, and a change that conflicts with them is refused.
        """
        ref = "refs/heads/" + pull["base"]
        tip = self._git("rev-parse", ref)
        made_on = self._git("merge-base", tip, pull["head_sha"])
        sha = pull["head_sha"]
        if tip != made_on:
            merged = subprocess.run(["git", "--git-dir", self.remote, "merge-tree", "--write-tree", "--merge-base=" + made_on,
                                     tip, sha], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if merged.returncode != 0:
                return False
            who = {"GIT_AUTHOR_NAME": "GitHub", "GIT_AUTHOR_EMAIL": "noreply@github.com",
                   "GIT_COMMITTER_NAME": "GitHub", "GIT_COMMITTER_EMAIL": "noreply@github.com"}
            sha = subprocess.run(["git", "--git-dir", self.remote, "commit-tree", merged.stdout.decode().split("\n")[0],
                                  "-p", tip, "-m", "Merge pull request #%d" % pull["number"]], check=True,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={**os.environ, **who}).stdout.decode().strip()
        self._git("update-ref", ref, sha)
        pull.update(state="closed", merged=True, merge_sha=sha)
        return True

    def close_pr(self, number):
        with self._lock:
            self.pulls[number]["state"] = "closed"

    def review(self, number, user, state="COMMENTED", body="", comments=()):
        """A review by `user`; `comments` are (path, line, text) on lines of the change."""
        with self._lock:
            pull = self.pulls[number]
            self._ids += 1
            review = self._ids
            pull.setdefault("reviews", []).append({"id": review, "user": {"login": user}, "state": state, "body": body,
                                                   "commit_id": pull["head_sha"]})
            for path, line, text in comments:
                self._ids += 1
                pull.setdefault("line_comments", []).append({"id": self._ids, "pull_request_review_id": review,
                                                             "user": {"login": user}, "path": path, "line": line, "body": text})
            return review

    def comment(self, number, user, body):
        """A comment in the pull request's conversation."""
        with self._lock:
            self._ids += 1
            self.pulls[number].setdefault("comments", []).append({"id": self._ids, "user": {"login": user}, "body": body})

    def created(self):
        return sum(1 for method, path in self.requests if method == "POST" and path.endswith("/pulls"))

    # ---- routing -----------------------------------------------------------------------

    def _view(self, pull):
        return {"number": pull["number"], "state": pull["state"], "body": pull["body"], "title": pull["title"],
                "head": {"ref": pull["branch"], "sha": pull["head_sha"]}, "base": {"ref": pull["base"]},
                "merged_at": "2026-01-01T00:00:00Z" if pull["merged"] else None,
                "merge_commit_sha": pull["merge_sha"]}

    def _route(self, method, raw_path, body):
        parsed = urllib.parse.urlparse(raw_path)
        path, query = parsed.path, urllib.parse.parse_qs(parsed.query)
        match = re.fullmatch(r"/repos/([^/]+)/([^/]+)", path)
        if match and method == "GET":
            name = "/".join(match.groups())
            if name in self.hidden_repositories:
                return 404, {"message": "Not Found"}, False
            return 200, {"full_name": name, "default_branch": "main",
                         "permissions": {"pull": True, "push": not self.read_only, "admin": False}}, False
        match = re.fullmatch(r"/repos/([^/]+)/([^/]+)/pulls", path)
        if match and method == "GET":
            head = (query.get("head") or [""])[0].split(":", 1)[-1]
            rows = [self._view(p) for p in self.pulls.values()
                    if p["repository"] == "/".join(match.groups()) and (not head or p["branch"] == head)]
            return 200, rows, False
        if match and method == "POST":
            if any(p["branch"] == body["head"] and p["state"] == "open" for p in self.pulls.values()):
                return 422, {"message": "A pull request already exists"}, False
            try:
                sha = self._git("rev-parse", "--verify", "refs/heads/" + body["head"])
            except subprocess.CalledProcessError:
                return 422, {"message": "head branch not found"}, False
            number = len(self.pulls) + 1
            self.pulls[number] = {"number": number, "repository": "/".join(match.groups()), "branch": body["head"],
                                  "base": body["base"], "head_sha": sha, "title": body["title"],
                                  "body": body.get("body") or "", "state": "open", "merged": False,
                                  "merge_sha": None}
            drop = "POST pulls" in self.lose_response
            self.lose_response.discard("POST pulls")
            return 201, self._view(self.pulls[number]), drop
        match = re.fullmatch(r"/repos/[^/]+/[^/]+/pulls/(\d+)", path)
        if match and method == "GET":
            pull = self.pulls.get(int(match.group(1)))
            return (200, self._view(pull), False) if pull else (404, {"message": "Not Found"}, False)
        if match and method == "PATCH":
            pull = self.pulls.get(int(match.group(1)))
            if pull is None:
                return 404, {"message": "Not Found"}, False
            if body.get("state") == "closed" and not pull["merged"]:
                pull["state"] = "closed"
            return 200, self._view(pull), False
        match = re.fullmatch(r"/repos/[^/]+/[^/]+/pulls/(\d+)/merge", path)
        if match and method == "PUT":
            pull = self.pulls.get(int(match.group(1)))
            if pull is None:
                return 404, {"message": "Not Found"}, False
            if self.refuse_merge or pull["state"] != "open":
                reason = self.refuse_merge if isinstance(self.refuse_merge, str) else "Pull Request is not mergeable"
                return 405, {"message": reason, "documentation_url": "https://docs.github.com/rest"}, False
            if body.get("sha") != pull["head_sha"]:
                return 409, {"message": "Head branch was modified. Review and try the merge again."}, False
            if not self._merge(pull):
                return 405, {"message": "Pull Request is not mergeable"}, False
            self.merges += 1
            drop = "PUT merge" in self.lose_response
            self.lose_response.discard("PUT merge")
            return 200, {"merged": True, "sha": pull["merge_sha"], "message": "Pull Request successfully merged"}, drop
        match = re.fullmatch(r"/repos/[^/]+/[^/]+/(?:pulls/(\d+)/(reviews|comments)|issues/(\d+)/(comments))", path)
        if match and method == "GET":
            number = int(match.group(1) or match.group(3))
            kind = match.group(2) or match.group(4)
            if number not in self.pulls:
                return 404, {"message": "Not Found"}, False
            rows = self.pulls[number].get({"reviews": "reviews", "comments": "line_comments" if match.group(1) else "comments"}[kind], [])
            size = int((query.get("per_page") or ["30"])[0])
            page = int((query.get("page") or ["1"])[0])
            return 200, rows[(page - 1) * size:page * size], False
        match = re.fullmatch(r"/repos/[^/]+/[^/]+/commits/([0-9a-f]+)/check-runs", path)
        if match and method == "GET":
            runs = [{"name": name, **value} for name, value in self.checks.get(match.group(1), {}).items()]
            size = min(int((query.get("per_page") or ["30"])[0]), 100)   # as GitHub: 30 unless asked, 100 at most
            page = int((query.get("page") or ["1"])[0])
            return 200, {"total_count": len(runs), "check_runs": runs[(page - 1) * size:page * size]}, False
        return 404, {"message": "Not Found"}, False
