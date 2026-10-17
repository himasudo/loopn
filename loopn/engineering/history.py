"""Advisory legacy registry import. Imported history never grants authority."""
from dataclasses import asdict, dataclass
import hashlib
import re
import urllib.parse

from loopn.store import encode, fingerprint
from .codex import Redactor, strict_json
from .contracts import BoundaryError, digest, object_id


SCHEMA = """
CREATE TABLE IF NOT EXISTS m2_history_batches(
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
 repository_id INTEGER NOT NULL, source_hash TEXT NOT NULL, profile_hash TEXT NOT NULL,
 imported_at REAL NOT NULL, UNIQUE(project_id,source_hash,profile_hash));
CREATE TABLE IF NOT EXISTS m2_history_records(
 batch_id TEXT NOT NULL REFERENCES m2_history_batches(id), legacy_id TEXT NOT NULL,
 document TEXT NOT NULL, PRIMARY KEY(batch_id,legacy_id));
"""


@dataclass(frozen=True)
class HistoricalRecord:
    legacy_id: str
    title: str
    reported_status: str
    reported_stage: str | None
    reported_published: bool
    task_digest: str | None
    commit_sha: str | None
    pr_number: int | None
    authority: str = "none"
    verification: str = "not_reconciled"


def parse_registry(payload, profile):
    if not isinstance(payload, bytes) or not 1 <= len(payload) <= 512 * 1024:
        raise BoundaryError("bounded legacy registry bytes required")
    data = strict_json(payload)
    if (not isinstance(data, dict) or set(data) != {"version", "tasks"}
            or type(data["version"]) is not int or data["version"] != 2
            or not isinstance(data["tasks"], dict) or len(data["tasks"]) > 1000):
        raise BoundaryError("supported version-2 registry required")
    records = []
    for key, row in data["tasks"].items():
        if (not re.fullmatch(r"[a-z][a-z0-9-]{2,49}", key) or not isinstance(row, dict)
                or row.get("task_id", key) != key or row.get("status") not in
                ("running", "failed", "pr_ready_for_review", "merged_historical")):
            raise BoundaryError("legacy record identity or status is invalid")
        title = row.get("title")
        if not isinstance(title, str) or not title.strip() or len(title) > 110:
            raise BoundaryError("bounded legacy display title required")
        published = row.get("published", False)
        if type(published) is not bool:
            raise BoundaryError("legacy published flag must be a boolean claim")
        stage = row.get("last_stage")
        if stage not in (None, "reserved", "codex", "source_gates", "local_tests", "commit",
                         "push", "create_pr", "ci", "ready_for_review"):
            raise BoundaryError("unsupported legacy stage")
        task_sha, commit = row.get("task_sha256"), row.get("commit_sha")
        task_sha = None if task_sha == "" else task_sha
        commit = None if commit == "" else commit
        if task_sha is not None:
            digest(task_sha)
        if commit is not None:
            object_id(commit)
        number, url = None, row.get("pr_url", "")
        if not isinstance(url, str) or len(url) > 400:
            raise BoundaryError("invalid legacy PR reference")
        if url:
            parsed = urllib.parse.urlsplit(url)
            prefix = "/" + profile.full_name + "/pull/"
            if (parsed.scheme != "https" or parsed.netloc != "github.com" or parsed.query or parsed.fragment
                    or not parsed.path.startswith(prefix) or not re.fullmatch(r"[1-9][0-9]{0,9}", parsed.path[len(prefix):])):
                raise BoundaryError("legacy PR belongs to another repository or unsupported resource")
            number = int(parsed.path[len(prefix):])
        records.append(HistoricalRecord(key, Redactor().text(title), row["status"], stage,
                                        published, task_sha, commit, number))
    return tuple(sorted(records, key=lambda x: x.legacy_id))


class HistoryImporter:
    def __init__(self, controller):
        self.controller = controller
        if controller.db is None:
            raise BoundaryError("open exclusive controller required")
        controller.db.executescript(SCHEMA)

    def import_registry(self, project_id, profile, payload):
        records = parse_registry(payload, profile)
        source_hash = hashlib.sha256(payload).hexdigest()
        batch_id = fingerprint({"project": project_id, "repository": profile.repository_id,
                                "profile": profile.identity, "source": source_hash})
        c = self.controller
        with c.tx() as cursor:
            project = cursor.execute("SELECT repository_id,policy_hash FROM projects WHERE id=?", (project_id,)).fetchone()
            if project is None or (project["repository_id"], project["policy_hash"]) != (profile.repository_id, profile.identity):
                raise BoundaryError("history import requires the matching current project profile")
            if cursor.execute("SELECT 1 FROM m2_history_batches WHERE id=?", (batch_id,)).fetchone():
                return batch_id
            cursor.execute("INSERT INTO m2_history_batches VALUES(?,?,?,?,?,?)",
                           (batch_id, project_id, profile.repository_id, source_hash, profile.identity, c.clock()))
            cursor.executemany("INSERT INTO m2_history_records VALUES(?,?,?)",
                               [(batch_id, record.legacy_id, encode(asdict(record))) for record in records])
            c.event(cursor, "history", batch_id, "m2_advisory_history_imported", {"records": len(records), "authority": "none"})
        return batch_id

    def records(self, batch_id):
        digest(batch_id)
        return tuple(strict_json(row[0]) for row in self.controller.db.execute(
            "SELECT document FROM m2_history_records WHERE batch_id=? ORDER BY legacy_id", (batch_id,)))
