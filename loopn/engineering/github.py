"""Repository-scoped GitHub reader and gated publishing transport.

Native writes are disabled pending trusted enrollment. The connected tools used
to develop Loopn are separate from this product runtime adapter.
"""
from dataclasses import dataclass
import base64
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from .codex import strict_json
from .contracts import BoundaryError, object_id, require_native_execution
from .profile import ref_name
from .workspace import MAX_FILES, MAX_FILE_BYTES, safe_path
from loopn.store import encode


@dataclass(frozen=True)
class Response:
    status: int
    data: object


class RemoteError(BoundaryError):
    def __init__(self, status=None):
        self.status = status
        super().__init__("GitHub outcome unavailable; raw provider errors are not retained")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise RemoteError()


class GitHubHTTP:
    """No ambient credentials/proxies, redirects, retries or enrolled writes.

    token_provider must be a trusted local supplier; it is not called during
    construction and no token is stored in this object or an environment.
    No token provider or account enrollment is bundled with M2.
    """
    simulated = False

    def __init__(self, profile, token_provider):
        self.profile = profile
        self.prefix = "/repos/" + profile.full_name
        self.token_provider = token_provider
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def prepare(self, method, path, body=None):
        """Pure validation/serialization; never reads a credential or sends I/O.

        The writer is implemented for the future enrolled publisher. Calling
        prepare, or constructing a request, cannot authorize its dispatch.
        """
        if not isinstance(path, str) or len(path) > 4096 or any(ord(ch) < 33 or ord(ch) == 127 for ch in path):
            raise BoundaryError("invalid scoped GitHub request path")
        parsed = urllib.parse.urlsplit(path)
        if (parsed.scheme or parsed.netloc or parsed.fragment
                or not (parsed.path == self.prefix or parsed.path.startswith(self.prefix + "/"))
                or "\\" in parsed.path or "%" in parsed.path or "//" in parsed.path
                or ".." in urllib.parse.unquote(parsed.path).split("/")):
            raise BoundaryError("GitHub request escaped the enrolled repository")
        suffix = parsed.path[len(self.prefix):]
        allowed = (r"", r"/git/ref/heads/[A-Za-z0-9._/-]+", r"/git/commits/[0-9a-f]{40}",
                   r"/git/trees/[0-9a-f]{40}", r"/git/blobs/[0-9a-f]{40}",
                   r"/pulls(?:/[1-9][0-9]*)?", r"/actions/runs(?:/[1-9][0-9]*(?:/attempts/[1-9][0-9]*/jobs)?)?",
                   r"/check-runs/[1-9][0-9]*", r"/contents/\.github/workflows/[A-Za-z0-9._/-]+")
        if method == "GET":
            if body is not None or not any(re.fullmatch(pattern, suffix) for pattern in allowed):
                raise BoundaryError("unsupported repository read")
            data = None
        else:
            if parsed.query or not isinstance(body, dict):
                raise BoundaryError("typed scoped publishing request required")
            self._write_body(method, suffix, body)
            data = encode(body).encode()
            if len(data) > 2 * 1024 * 1024:
                raise BoundaryError("publishing request exceeds bounds")
        return urllib.request.Request("https://api.github.com" + path, data=data, method=method,
            headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2026-03-10",
                     "User-Agent": "Loopn", **({"Content-Type": "application/json"} if data is not None else {})})

    @staticmethod
    def _task_branch(branch):
        if not isinstance(branch, str) or not re.fullmatch(r"loopn/task-[0-9a-f]{32}", branch):
            raise BoundaryError("publisher may only write a task branch")

    def _write_body(self, method, suffix, body):
        def fields(*names):
            if set(body) != set(names):
                raise BoundaryError("publishing request fields differ from the supported protocol")
        if method == "POST" and suffix == "/git/blobs":
            fields("content", "encoding")
            if (body["encoding"] != "base64" or not isinstance(body["content"], str)
                    or len(body["content"]) > (MAX_FILE_BYTES + 2) // 3 * 4):
                raise BoundaryError("bounded source blob required")
            try:
                raw = base64.b64decode(body["content"], validate=True)
                if len(raw) > MAX_FILE_BYTES: raise ValueError()
            except (ValueError, UnicodeError):
                raise BoundaryError("invalid source blob encoding") from None
        elif method == "POST" and suffix == "/git/trees":
            fields("tree")
            rows = body["tree"]
            if not isinstance(rows, list) or len(rows) > MAX_FILES:
                raise BoundaryError("bounded complete source tree required")
            names = set()
            for row in rows:
                if (not isinstance(row, dict) or set(row) != {"path", "mode", "type", "sha"}
                        or row["type"] != "blob" or row["mode"] not in ("100644", "100755")):
                    raise BoundaryError("source-only tree entry required")
                safe_path(row["path"]); object_id(row["sha"])
                if row["path"].casefold() in names:
                    raise BoundaryError("duplicate source tree path")
                names.add(row["path"].casefold())
        elif method == "POST" and suffix == "/git/commits":
            fields("tree", "parents", "message", "author")
            object_id(body["tree"])
            if (not isinstance(body["parents"], list) or len(body["parents"]) != 1
                    or self.profile.author is None or body["author"] != self.profile.author.__dict__
                    or not isinstance(body["message"], str) or not 1 <= len(body["message"]) <= 2000):
                raise BoundaryError("exact parent and reviewed commit author required")
            object_id(body["parents"][0])
        elif method == "POST" and suffix == "/git/refs":
            fields("ref", "sha")
            if not isinstance(body["ref"], str) or not body["ref"].startswith("refs/heads/"):
                raise BoundaryError("task branch reference required")
            self._task_branch(body["ref"][len("refs/heads/"):]); object_id(body["sha"])
        elif method == "PATCH" and suffix.startswith("/git/refs/heads/"):
            fields("sha", "force")
            self._task_branch(suffix[len("/git/refs/heads/"):]); object_id(body["sha"])
            if body["force"] is not False:
                raise BoundaryError("force push is forbidden")
        elif method == "POST" and suffix == "/pulls":
            fields("head", "base", "title", "body", "draft")
            self._task_branch(body["head"])
            if (body["base"] != self.profile.base_ref or body["draft"] is not False
                    or not isinstance(body["title"], str) or not 1 <= len(body["title"]) <= 200
                    or not isinstance(body["body"], str) or not 1 <= len(body["body"]) <= 6000):
                raise BoundaryError("bounded task PR for the enrolled base required")
        else:
            raise BoundaryError("unsupported publishing endpoint; no merge/admin/workflow write capability")

    def request(self, method, path, body=None):
        if method != "GET":
            require_native_execution()  # before token supplier, serialization or I/O
            # The only native writer is the supervised controller, for one
            # exact declared publication envelope. The supplier separately
            # checks approved credential access before any read.
            from .supervision import require_publication
            require_publication(self.profile,method=method,path=path,body=body)
        request = self.prepare(method, path, body)
        try:
            token = self.token_provider()
        except Exception:
            raise BoundaryError("trusted authentication is unavailable") from None
        if not isinstance(token, str) or not token or len(token) > 10000 or any(not 33 <= ord(ch) <= 126 for ch in token):
            raise BoundaryError("trusted authentication is unavailable")
        request.add_header("Authorization", "Bearer " + token)
        deadline = time.monotonic() + 10
        try:
            with self.opener.open(request, timeout=10) as response:
                chunks, size = [], 0
                while True:
                    if time.monotonic() > deadline:
                        raise RemoteError()
                    chunk = response.read(65536)
                    if not chunk:
                        break
                    chunks.append(chunk); size += len(chunk)
                    if size > 2 * 1024 * 1024:
                        raise RemoteError()
                return Response(response.status, strict_json(b"".join(chunks)))
        except urllib.error.HTTPError as error:
            raise RemoteError(error.code) from None
        except (OSError, ValueError):
            raise RemoteError() from None


class GitHubClient:
    def __init__(self, profile, transport):
        if type(getattr(transport, "simulated", None)) is not bool:
            raise BoundaryError("explicit transport provenance required")
        self.profile, self.transport = profile, transport
        self.prefix = "/repos/" + profile.full_name

    @property
    def simulated(self):
        return self.transport.simulated

    def read(self, suffix, *, absent_ok=False):
        try:
            response = self.transport.request("GET", self.prefix + suffix)
        except RemoteError as error:
            if absent_ok and error.status == 404:
                return None
            raise
        if response.status == 404 and absent_ok:
            return None
        if response.status != 200:
            raise RemoteError(response.status)
        return response.data

    def write(self, method, suffix, body):
        # A fabricated successful simulated receipt cannot reach native HTTP.
        if self.simulated is not True:
            require_native_execution()
        if not ((method == "POST" and suffix in ("/git/blobs", "/git/trees", "/git/commits", "/git/refs", "/pulls"))
                or (method == "PATCH" and suffix.startswith("/git/refs/heads/") and body.get("force") is False)):
            raise BoundaryError("unsupported publishing operation; no merge or force-push capability")
        response = self.transport.request(method, self.prefix + suffix, body)
        if response.status not in (200, 201):
            raise RemoteError(response.status)
        return response.data

    def repository(self):
        data = self.read("")
        if (not isinstance(data, dict) or type(data.get("id")) is not int or data["id"] != self.profile.repository_id
                or not isinstance(data.get("full_name"), str) or data["full_name"].casefold() != self.profile.full_name.casefold()):
            raise BoundaryError("GitHub repository numeric identity does not match policy")
        return data

    def ref(self, branch):
        ref_name(branch)
        data = self.read("/git/ref/heads/" + branch, absent_ok=True)
        if data is None:
            return None
        if not isinstance(data, dict) or data.get("ref") != "refs/heads/" + branch or not isinstance(data.get("object"), dict):
            raise BoundaryError("invalid GitHub reference observation")
        return object_id(data["object"].get("sha"))

    def commit(self, sha):
        object_id(sha)
        data = self.read("/git/commits/" + sha)
        if not isinstance(data, dict) or data.get("sha") != sha or not isinstance(data.get("tree"), dict):
            raise BoundaryError("invalid Git commit observation")
        object_id(data["tree"].get("sha"))
        return data

    def pull_requests(self, branch):
        """Complete exact-lineage discovery, including closed and merged PRs."""
        ref_name(branch)
        matches = []
        for page in range(1, 21):
            query = urllib.parse.urlencode({"state": "all", "head": self.profile.full_name.split("/")[0] + ":" + branch,
                                            "base": self.profile.base_ref, "per_page": 100, "page": page})
            rows = self.read("/pulls?" + query)
            if not isinstance(rows, list) or len(rows) > 100:
                raise BoundaryError("invalid paginated PR observation")
            for row in rows:
                if not isinstance(row, dict) or not isinstance(row.get("head"), dict) or not isinstance(row.get("base"), dict):
                    raise BoundaryError("invalid PR identity observation")
                head, base = row["head"], row["base"]
                if (not isinstance(head.get("repo"), dict) or not isinstance(base.get("repo"), dict)
                        or type(head["repo"].get("id")) is not int or type(base["repo"].get("id")) is not int
                        or not isinstance(head.get("ref"), str) or not isinstance(base.get("ref"), str)):
                    raise BoundaryError("PR identity is incomplete; absence is not established")
                if (isinstance(head.get("repo"), dict) and isinstance(base.get("repo"), dict)
                        and (head["repo"].get("id"), head.get("ref"), base["repo"].get("id"), base.get("ref"))
                        == (self.profile.repository_id, branch, self.profile.repository_id, self.profile.base_ref)):
                    matches.append(row)
            if len(rows) < 100:
                if len(matches) > 1:
                    raise BoundaryError("multiple publication lineages require a decision")
                return matches
        raise BoundaryError("PR pagination limit reached; completeness is not established")

    def pr(self, number, branch, *, expected_head):
        if type(number) is not int or number <= 0:
            raise BoundaryError("exact PR number required")
        data = self.read("/pulls/" + str(number))
        if not isinstance(data, dict):
            raise BoundaryError("invalid PR observation")
        try:
            matching = (type(data["number"]) is int and type(data["head"]["repo"]["id"]) is int
                        and type(data["base"]["repo"]["id"]) is int
                        and (data["number"], data["head"]["repo"]["id"], data["head"]["ref"], data["head"]["sha"],
                         data["base"]["repo"]["id"], data["base"]["ref"])
                        == (number, self.profile.repository_id, branch, expected_head,
                            self.profile.repository_id, self.profile.base_ref))
        except (KeyError, TypeError):
            matching = False
        if not matching or data.get("state") != "open" or data.get("merged_at") is not None or data.get("merged") is True:
            raise BoundaryError("PR is stale, closed, merged or belongs to another lineage")
        return data

    def create_commit(self, candidate, parent, message, *, authorize):
        if self.profile.author is None:
            raise BoundaryError("publishing requires a reviewed commit author")
        for source in candidate.frozen.files:
            authorize()
            result = self.write("POST", "/git/blobs", {"content": base64.b64encode(source.content).decode("ascii"), "encoding": "base64"})
            if not isinstance(result, dict) or result.get("sha") != source.blob_sha:
                raise BoundaryError("published blob differs from frozen source")
        elements = [{"path": x.path, "mode": format(x.mode, "o"), "type": "blob", "sha": x.blob_sha} for x in candidate.frozen.files]
        authorize()
        tree = self.write("POST", "/git/trees", {"tree": elements})
        if not isinstance(tree, dict) or tree.get("sha") != candidate.frozen.tree_sha:
            raise BoundaryError("published tree differs from verified source")
        authorize()
        result = self.write("POST", "/git/commits", {"tree": candidate.frozen.tree_sha, "parents": [object_id(parent)],
            "message": message, "author": self.profile.author.__dict__})
        if not isinstance(result, dict):
            raise BoundaryError("invalid commit write result")
        return object_id(result.get("sha"))
