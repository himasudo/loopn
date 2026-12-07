"""`loopn serve`: goals, tasks, agents and what each agent is doing, in a browser.

The server reads the SQLite file the controller writes (the store allows that: every change is one
transaction) and tails the live files the controller keeps (live.py). It changes state only through the
store calls the command line uses: add a goal, cancel or retry a task, approve or reject a plan, pause or
resume the controller, and clear an account's cooldown.

Every request to /api needs the access token as a bearer token. The page itself carries no data, so it
is served without one; it asks for the token and keeps it in the tab. The server is meant to be reached
on the loopback interface (through an SSH tunnel when Loopn runs elsewhere). It refuses to listen on
another interface without a token you chose, and it checks the Host header against rebinding.
"""
from __future__ import annotations

import getpass
import hmac
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import socketserver
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import live
from .agents import shared_down
from .store import ApprovalLost, Conflict

GOALS, MANUAL_PHASES, EVENTS = 30, 10, 40
CONTROLLER_FRESH = 10          # seconds: a controller that has not been heard from for longer is not running
MAX_BODY = 64 * 1024
MIN_TOKEN = 16
PAGE = (Path(__file__).parent / "web" / "index.html").read_text(encoding="utf-8")
WINDOWS = {"5h": 5 * 3600, "7d": 7 * 86400}   # subscription plans meter use in windows like these
RUNS = 400                                     # agent runs of the last day sent for the activity chart
NAME = re.compile(r"[\w.-]{1,64}")
CSP = ("default-src 'none'; script-src 'nonce-{n}'; style-src 'nonce-{n}'; connect-src 'self'; img-src data:; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
HEX = r"[0-9a-f]{8,64}"
REPOSITORY = re.compile(r"[\w.-]+/[\w.-]+")


class HttpError(Exception):
    def __init__(self, status, message, headers=None):
        super().__init__(message)
        self.status, self.message, self.headers = status, message, headers or {}


def _clip(value, limit):
    value = "" if value is None else str(value)
    return value if len(value) <= limit else value[:limit] + "…"


def _rows(db, sql, values):
    """Run `sql`, whose one %s is an IN list of `values`. No values, no rows."""
    if not values:
        return []
    return db.execute(sql % "(%s)" % ",".join("?" * len(values)), values).fetchall()


def _small(detail):
    """An event's detail with long strings cut short."""
    try:
        value = json.loads(detail)
    except (TypeError, ValueError):
        return {}
    return {str(k): _clip(v, 200) if isinstance(v, str) else v for k, v in value.items()} if isinstance(value, dict) else {}


class Dashboard:
    """What the page shows, and the three things it may change. No HTTP in here."""

    def __init__(self, store, home, *, repository, agents=(), web_url=None, window=None):
        self.window = window                    # how many of an agent's latest judged attempts make its record
        self.store = store                      # shared between threads: every use holds self.lock
        self.live_dir = Path(home) / "live"
        self.repository = repository
        self.agents = [dict(agent) for agent in agents]
        self.accounts = {agent["name"]: agent.get("account") or agent["name"] for agent in self.agents}
        self.web_url = web_url.rstrip("/") if web_url else None
        self.lock = threading.Lock()

    # ---- reading ---------------------------------------------------------------------

    def state(self):
        with self.lock:
            db = self.store.db
            db.execute("BEGIN")                 # one snapshot for everything below
            try:
                return self._state(db)
            finally:
                db.execute("COMMIT")

    def _pr_url(self, repository, number):
        if not (self.web_url and number and REPOSITORY.fullmatch(repository or "")):
            return None
        return "%s/%s/pull/%d" % (self.web_url, repository, number)

    def _state(self, db):
        store, now = self.store, self.store.clock()
        projects = {row["id"]: dict(row) for row in db.execute("SELECT * FROM projects")}
        goals = db.execute("SELECT * FROM goals ORDER BY created DESC, rowid DESC LIMIT ?", (GOALS,)).fetchall()
        manual = db.execute("""SELECT id FROM phases WHERE id NOT IN (SELECT phase_id FROM goals WHERE phase_id IS NOT NULL)
            ORDER BY rowid DESC LIMIT ?""", (MANUAL_PHASES,)).fetchall()
        wanted = [g["phase_id"] for g in goals if g["phase_id"]] + [row["id"] for row in manual]
        phases = {row["id"]: row for row in _rows(db, "SELECT * FROM phases WHERE id IN %s", wanted)}
        tasks = _rows(db, "SELECT * FROM tasks WHERE phase_id IN %s ORDER BY rowid", wanted)
        attempts = _rows(db, """SELECT a.* FROM attempts a JOIN tasks t ON t.id=a.task_id
            WHERE t.phase_id IN %s ORDER BY a.started, a.rowid""", wanted)
        tests = {row["task_id"]: len(json.loads(row["tests"])) for row in _rows(
            db, "SELECT h.task_id, h.tests FROM hidden h JOIN tasks t ON t.id=h.task_id WHERE t.phase_id IN %s", wanted)}
        events = db.execute("SELECT * FROM events ORDER BY seq DESC LIMIT ?", (EVENTS,)).fetchall()
        controller = store.controller()
        down = shared_down({row["name"]: {"status": row["status"], "until": row["until"], "reason": row["reason"]}
                            for row in db.execute("SELECT * FROM agent_health WHERE until>?", (now,))}, self.accounts)
        record = store.agent_outcomes(self.window)
        usage = {window: store.agent_usage(now - seconds) for window, seconds in WINDOWS.items()}
        runs = db.execute("SELECT agent, job, started, ended, status FROM agent_runs WHERE started>? "
                          "ORDER BY started DESC LIMIT ?", (now - 86400, RUNS)).fetchall()
        counts = {"tasks": {row[0]: row[1] for row in db.execute("SELECT state, COUNT(*) FROM tasks GROUP BY state")},
                  "goals": {row[0]: row[1] for row in db.execute("SELECT state, COUNT(*) FROM goals GROUP BY state")},
                  "attempts": db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0],
                  "merged": db.execute("SELECT COUNT(*) FROM attempts WHERE merge_sha IS NOT NULL").fetchone()[0],
                  "prs": db.execute("SELECT COUNT(*) FROM attempts WHERE pr_number IS NOT NULL").fetchone()[0]}
        try:
            files = set(os.listdir(self.live_dir))
        except OSError:
            files = set()

        by_task = {}
        for row in attempts:
            repository = projects.get(row["project_id"], {}).get("repository")
            by_task.setdefault(row["task_id"], []).append({
                "id": row["id"], "n": row["n"], "state": row["state"], "stage": row["stage"], "agent": row["adapter"],
                "pr": row["pr_number"], "pr_url": self._pr_url(repository, row["pr_number"]), "branch": row["branch"],
                "merging": bool(row["integrating"]),
                "detail": _clip(row["detail"], 600), "started": row["started"], "ended": row["ended"],
                "live": "attempt-%s.jsonl" % row["id"] in files})
        by_phase = {}
        for row in tasks:
            manifest = json.loads(phases[row["phase_id"]]["manifest"])
            by_phase.setdefault(row["phase_id"], []).append({
                "id": row["id"], "name": row["local_id"], "kind": row["kind"], "state": row["state"],
                "reason": _clip(row["reason"], 600), "after": json.loads(row["dependencies"]),
                "acceptance": _clip(row["acceptance"], 1500), "used": row["attempts_used"],
                "max_attempts": manifest["limits"]["max_attempts"] + row["extra"], "tests": tests.get(row["id"], 0),
                "tests_live": "tests-%s.jsonl" % row["id"] in files, "attempts": by_task.get(row["id"], [])})

        def phase(row):
            planned = None
            if row["state"] == "AWAITING_APPROVAL":     # the tasks exist only once the plan is approved
                manifest = json.loads(row["manifest"])
                planned = {"tasks": [{"name": t["id"], "kind": t["kind"], "after": t["depends_on"],
                                      "acceptance": _clip(t["acceptance"], 1500)} for t in manifest["tasks"]],
                           "limits": manifest["limits"], "scope": manifest["scope"]}
            return {"id": row["id"], "revision": row["revision"], "state": row["state"], "hash": row["hash"],
                    "planned": planned, "tasks": by_phase.get(row["id"], [])}

        plans = [{"id": g["id"], "text": _clip(g["text"], 1500), "state": g["state"], "reason": _clip(g["reason"], 600),
                  "created": g["created"], "plan_live": "plan-%s.jsonl" % g["id"] in files,
                  "replannable": g["state"] == "BLOCKED" and (
                      not g["phase_id"] or phases[g["phase_id"]]["state"] in ("REJECTED", "SUPERSEDED")),
                  "phase": phase(phases[g["phase_id"]]) if g["phase_id"] else None} for g in goals]
        plans += [{"id": None, "text": "Plan %d, proposed by hand" % phases[row["id"]]["revision"], "state": "MANUAL",
                   "reason": "", "created": None, "plan_live": False, "replannable": False,
                   "phase": phase(phases[row["id"]])} for row in manual]
        project = next((p for p in projects.values() if p["repository"] == self.repository), None)
        policy = json.loads(project["policy"]) if project else {}
        running = bool(controller and now - controller["at"] <= CONTROLLER_FRESH)
        paused = store.paused()

        def used(name, window):
            entry = usage[window].get(name, {"runs": 0, "seconds": 0.0, "jobs": {}, "limited": 0})
            return {**entry, "seconds": round(entry["seconds"], 1)}

        def health(name):
            if name not in down:
                return {"status": "ready", "until": None, "reason": "", "reported_by": None}
            info = down[name]
            return {"status": info["status"], "until": info["until"], "reason": _clip(info["reason"], 300),
                    "reported_by": info.get("agent")}

        agents = [{**agent, **health(agent["name"]),
                   "judged": record.get(agent["name"], {}).get("judged", 0),
                   "merged": record.get(agent["name"], {}).get("merged", 0),
                   "usage": {window: used(agent["name"], window) for window in WINDOWS}}
                  for agent in self.agents]
        accounts = []
        for name in dict.fromkeys(self.accounts.values()):
            members = [agent for agent in agents if self.accounts[agent["name"]] == name]
            accounts.append({"name": name, "kind": members[0].get("kind"), "agents": [m["name"] for m in members],
                             **{key: members[0][key] for key in ("status", "until", "reason", "reported_by")},
                             "usage": {window: {"runs": sum(m["usage"][window]["runs"] for m in members),
                                                "seconds": round(sum(m["usage"][window]["seconds"] for m in members), 1),
                                                "limited": sum(m["usage"][window]["limited"] for m in members)}
                                       for window in WINDOWS}})
        return {
            "now": now,
            "project": {"name": project["name"], "repository": project["repository"], "base": policy.get("base"),
                        "autonomy": policy.get("autonomy", {}).get("level"),
                        "url": ("%s/%s" % (self.web_url, project["repository"])
                                if self.web_url and REPOSITORY.fullmatch(project["repository"]) else None)} if project else None,
            "controller": {**({"running": True} if running else {"running": False,
                                                                  "last_seen": controller and controller["at"]}),
                           "paused": paused},
            "agents": agents,
            "accounts": accounts,
            "counts": counts,
            "runs": [{"agent": row["agent"], "job": row["job"], "started": row["started"], "ended": row["ended"],
                      "status": row["status"]} for row in runs],
            "goals": plans,
            "events": [{"seq": row["seq"], "at": row["at"], "entity": row["entity"], "id": row["entity_id"],
                        "action": row["action"], "detail": _small(row["detail"])} for row in events],
        }

    def live(self, kind, ident, offset):
        name = "%s-%s.jsonl" % (kind, ident)
        if not live.NAME.fullmatch(name):
            raise HttpError(404, "no such live view")
        return live.read(self.live_dir / name, offset)

    # ---- what can be changed ----------------------------------------------------------------

    def add_goal(self, text):
        with self.lock:
            row = self.store.db.execute("SELECT id FROM projects WHERE repository=?", (self.repository,)).fetchone()
            if row is None:
                raise HttpError(409, "the project is not registered; run `loopn project add` first")
            try:
                return {"id": self.store.add_goal(row["id"], text)}
            except ValueError as exc:
                raise HttpError(400, str(exc)) from None

    def cancel(self, task_id):
        with self.lock:
            if self.store.db.execute("SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone() is None:
                raise HttpError(404, "no such task")
            return {"state": self.store.cancel(task_id)}

    def retry(self, task_id, new_attempt=False, new_tests=False):
        """Take a blocked task up again, as `loopn retry` does."""
        with self.lock:
            row = self.store.db.execute("SELECT state FROM tasks WHERE id=?", (task_id,)).fetchone()
            if row is None:
                raise HttpError(404, "no such task")
            if row["state"] != "BLOCKED":
                raise HttpError(409, "only a blocked task can be retried; this one is %s" % row["state"].lower())
            try:
                done = self.store.retry(task_id, new_attempt=new_attempt, new_tests=new_tests)
            except ApprovalLost as exc:
                raise HttpError(409, "%s; approve the plan again first" % exc) from None
            return {"how": done["how"], "n": done["n"], "of": done["of"]}

    def retry_goal(self, goal_id):
        """Plan a blocked goal again, as `loopn goal retry` does."""
        with self.lock:
            if self.store.db.execute("SELECT 1 FROM goals WHERE id=?", (goal_id,)).fetchone() is None:
                raise HttpError(404, "no such goal")
            try:
                self.store.retry_goal(goal_id, _principal())
            except Conflict as exc:
                raise HttpError(409, str(exc)) from None
            return {"state": "QUEUED"}

    def set_paused(self, paused):
        with self.lock:
            return {"changed": self.store.set_paused(paused, _principal()), "paused": self.store.paused()}

    def agent_ready(self, name):
        """Clear the cooldown of an agent and of every agent on its account: its owner says the quota has reset."""
        with self.lock:
            if name not in self.accounts:
                raise HttpError(404, "no such agent")
            names = [other for other, account in self.accounts.items() if account == self.accounts[name]]
            return {"cleared": self.store.agents_ready(names, _principal()), "agents": names}

    def decide(self, phase_id, digest, approve):
        """Approve or reject a plan, bound to the manifest hash the owner was looking at."""
        with self.lock:
            phase = self.store.db.execute("SELECT hash FROM phases WHERE id=?", (phase_id,)).fetchone()
            if phase is None:
                raise HttpError(404, "no such plan")
            if phase["hash"] != digest:
                raise HttpError(409, "that is not the plan's hash; reload and look again")
            principal = _principal()
            return {"result": self.store.decide(self.store.request_approval(phase_id, principal), principal, grant=approve)}


def _principal():
    try:
        return "web:" + getpass.getuser()
    except Exception:                  # no user name in this environment
        return "web:owner"


def allowed_host(header, names):
    """Whether a Host header names this server: loopback, an address, or a name the owner listed."""
    if not header or "@" in header:
        return False
    try:
        name = urlsplit("//" + header).hostname
    except ValueError:
        return False
    if not name:
        return False
    if name == "localhost" or name in names:
        return True
    try:
        ipaddress.ip_address(name)           # a name can be rebound by whoever owns it; an address cannot
    except ValueError:
        return False
    return True


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    server_version = "loopn"
    sys_version = ""
    timeout = 20

    def log_message(self, format, *args):
        pass

    def do_GET(self):
        self._serve("GET")

    def do_POST(self):
        self._serve("POST")

    def do_HEAD(self):
        self._serve("HEAD")

    do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_HEAD

    def _serve(self, method):
        try:
            self._route(method)
        except HttpError as exc:
            self._send_json(exc.status, {"error": exc.message}, exc.headers)
        except Conflict as exc:                    # the store refused: the state is not what the page assumed
            self._send_json(409, {"error": str(exc)})
        except (ConnectionError, TimeoutError, socket.timeout):
            self.close_connection = True
        except Exception:
            traceback.print_exc(file=sys.stderr)
            self._send_json(500, {"error": "internal error"})

    def _route(self, method):
        server = self.server
        if not allowed_host(self.headers.get("Host"), server.hosts):
            raise HttpError(421, "unexpected Host header")
        if method not in ("GET", "POST"):
            raise HttpError(405, "method not allowed", {"Allow": "GET, POST"})
        url = urlsplit(self.path)
        path = url.path
        if method == "GET" and path in ("/", "/index.html"):
            return self._page()
        if method == "GET" and path == "/favicon.ico":
            return self._send(204, b"", "image/x-icon")
        if not path.startswith("/api/"):
            raise HttpError(404, "not found")
        self._authenticate()
        app = server.app
        if method == "GET":
            if path == "/api/state":
                return self._send_json(200, app.state())
            match = re.fullmatch(r"/api/live/(attempt|plan|tests)/(%s)" % HEX, path)
            if match:
                try:
                    offset = int(parse_qs(url.query).get("after", ["0"])[0])
                except ValueError:
                    raise HttpError(400, "after must be a number")
                return self._send_json(200, app.live(match.group(1), match.group(2), offset))
        elif method == "POST":
            if path == "/api/goals":
                text = self._body().get("text")
                if not isinstance(text, str) or not text.strip() or len(text) > 4000:
                    raise HttpError(400, "text is required (up to 4000 characters)")
                return self._send_json(200, app.add_goal(text))
            match = re.fullmatch(r"/api/tasks/(%s)/cancel" % HEX, path)
            if match:
                self._body()
                return self._send_json(200, app.cancel(match.group(1)))
            match = re.fullmatch(r"/api/goals/(%s)/retry" % HEX, path)
            if match:
                self._body()
                return self._send_json(200, app.retry_goal(match.group(1)))
            match = re.fullmatch(r"/api/tasks/(%s)/retry" % HEX, path)
            if match:
                body = self._body()
                new_attempt, new_tests = body.get("new_attempt", False), body.get("new_tests", False)
                if not isinstance(new_attempt, bool) or not isinstance(new_tests, bool):
                    raise HttpError(400, "new_attempt and new_tests must be true or false")
                return self._send_json(200, app.retry(match.group(1), new_attempt, new_tests))
            if path == "/api/control":
                paused = self._body().get("paused")
                if not isinstance(paused, bool):
                    raise HttpError(400, "paused must be true or false")
                return self._send_json(200, app.set_paused(paused))
            match = re.fullmatch(r"/api/agents/([^/]+)/ready", path)
            if match:
                self._body()
                if not NAME.fullmatch(match.group(1)):
                    raise HttpError(404, "no such agent")
                return self._send_json(200, app.agent_ready(match.group(1)))
            match = re.fullmatch(r"/api/phases/(%s)/decision" % HEX, path)
            if match:
                body = self._body()
                if not isinstance(body.get("hash"), str) or not isinstance(body.get("approve"), bool):
                    raise HttpError(400, "hash and approve are required")
                return self._send_json(200, app.decide(match.group(1), body["hash"], body["approve"]))
        raise HttpError(404, "not found")

    def _authenticate(self):
        scheme, _, value = self.headers.get("Authorization", "").partition(" ")
        if scheme.lower() == "bearer" and hmac.compare_digest(value.strip().encode(), self.server.token):
            return
        time.sleep(0.2)                       # a guess costs something
        raise HttpError(401, "access token needed", {"WWW-Authenticate": "Bearer"})

    def _body(self):
        if self.headers.get("Content-Type", "").split(";")[0].strip().lower() != "application/json":
            raise HttpError(415, "send application/json")
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            raise HttpError(411, "Content-Length is required") from None
        if not 0 <= length <= MAX_BODY:
            raise HttpError(413, "body too large")
        try:
            value = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            raise HttpError(400, "body is not JSON") from None
        if not isinstance(value, dict):
            raise HttpError(400, "body must be a JSON object")
        return value

    def _page(self):
        nonce = secrets.token_urlsafe(16)
        self._send(200, PAGE.replace("__NONCE__", nonce).encode(), "text/html; charset=utf-8",
                   {"Content-Security-Policy": CSP.format(n=nonce)})

    def _send_json(self, status, value, headers=None):
        self._send(status, json.dumps(value, separators=(",", ":")).encode(), "application/json", headers)

    def _send(self, status, body, content_type, headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if body:
            self.wfile.write(body)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 32

    def __init__(self, address, *, app, token, hosts):
        self.address_family = socket.AF_INET6 if ":" in address[0] else socket.AF_INET
        self.app, self.token, self.hosts = app, token.encode(), {host.lower() for host in hosts}
        super().__init__(address, Handler)

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)      # HTTPServer's own bind looks the host name up, which can hang
        self.server_name, self.server_port = self.server_address[:2]


def is_loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def make_server(store, home, *, repository, host="127.0.0.1", port=8470, token, agents=(), hosts=(), web_url=None,
                window=None):
    if len(token) < MIN_TOKEN:
        raise ValueError("the access token must be at least %d characters" % MIN_TOKEN)
    if web_url and not re.fullmatch(r"https?://[^\s/]+(/\S*)?", web_url):
        raise ValueError("web_url must be an http(s) address")
    app = Dashboard(store, home, repository=repository, agents=agents, web_url=web_url, window=window)
    return Server((host, port), app=app, token=token, hosts=hosts)
