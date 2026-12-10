"""`loopn serve`: goals, tasks, agents and what each agent is doing, in a browser.

The server reads the SQLite file the controller writes (the store allows that: every change is one
transaction) and tails the live files the controller keeps (live.py). It changes state only through the
store calls the command line uses: add a goal, cancel or retry a task, approve or reject a plan, let a
supervised pull request merge, pause or resume the controller, clear an account's cooldown and ask for its
limits to be read. It shows the change an attempt made from the controller's own copy of the repository, and
it edits the few settings settings.py allows in loopn.toml.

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
import subprocess
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import live, logins, notify, settings
from .adapters.base import AUTH_EXPIRED
from .agents import shared_down
from .gitio import _env as git_env
from .store import ApprovalLost, Conflict, InvalidPolicy, validate_policy

GOALS, MANUAL_PHASES, EVENTS = 30, 10, 40
DIFF_LIMIT = 400_000           # characters of a change the page is sent; the file list is always whole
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

    def __init__(self, store, home, *, repository, agents=(), web_url=None, window=None, config_path=None):
        self.window = window                    # how many of an agent's latest judged attempts make its record
        self.store = store                      # shared between threads: every use holds self.lock
        self.home = Path(home)
        self.live_dir = self.home / "live"
        self.repository = repository
        self.agents = [dict(agent) for agent in agents]
        self.accounts = {agent["name"]: agent.get("account") or agent["name"] for agent in self.agents}
        self.web_url = web_url.rstrip("/") if web_url else None
        self.config_path = Path(config_path) if config_path else None
        self.config_stamp = settings.stamp(self.config_path) if self.config_path else None
        self.lock = threading.Lock()
        self.logins = logins.Logins()           # sign-ins started from the page

    def config(self):
        """The configuration as the file says now."""
        from .cli import load_config
        if self.config_path is None:
            raise HttpError(404, "this server was started without a configuration file")
        try:
            return load_config(self.config_path)
        except SystemExit as exc:
            raise HttpError(409, str(exc)) from None

    def _follow_config(self):
        """Show the agents as loopn.toml says now: the page may have changed their models a moment ago."""
        if self.config_path is None:
            return
        stamp = settings.stamp(self.config_path)
        if stamp == self.config_stamp:
            return
        self.config_stamp = stamp
        from .cli import agent_summaries
        try:
            self.agents = agent_summaries(self.config())
            self.accounts = {agent["name"]: agent.get("account") or agent["name"] for agent in self.agents}
        except (HttpError, SystemExit, ValueError):
            pass                                # a broken file: keep showing what was there

    # ---- reading ---------------------------------------------------------------------

    def state(self):
        with self.lock:
            self._follow_config()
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
        manual = db.execute("""SELECT id FROM phases WHERE goal_id IS NULL
            AND id NOT IN (SELECT phase_id FROM goals WHERE phase_id IS NOT NULL) ORDER BY rowid DESC LIMIT ?""",
                            (MANUAL_PHASES,)).fetchall()
        # The plans a goal had before it was planned again, those that ran: what they merged is part of the goal.
        earlier = _rows(db, """SELECT p.id, p.goal_id FROM phases p JOIN goals g ON g.id=p.goal_id
            WHERE p.goal_id IN %s AND p.id IS NOT g.phase_id AND EXISTS (SELECT 1 FROM tasks t WHERE t.phase_id=p.id)
            ORDER BY p.revision""", [g["id"] for g in goals])
        before = {}
        for row in earlier:
            before.setdefault(row["goal_id"], []).append(row["id"])
        needs = {}
        for row in _rows(db, """SELECT n.goal_id, d.id, d.text, d.state, n.why, n.source FROM goal_needs n
                JOIN goals d ON d.id=n.needs WHERE n.removed=0 AND n.goal_id IN %s ORDER BY d.created""",
                         [g["id"] for g in goals]):
            needs.setdefault(row["goal_id"], []).append({"id": row["id"], "text": _clip(row["text"], 300),
                                                        "state": row["state"], "why": _clip(row["why"], 500),
                                                        "source": row["source"]})
        wanted = ([g["phase_id"] for g in goals if g["phase_id"]] + [row["id"] for row in manual]
                  + [row["id"] for row in earlier])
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
        approved = {row["attempt_id"] for row in _rows(
            db, "SELECT m.attempt_id FROM merge_approvals m JOIN attempts a ON a.id=m.attempt_id AND a.commit_sha=m.sha "
                "WHERE m.attempt_id IN %s", [row["id"] for row in attempts])}
        readings = store.limits()

        by_task = {}
        for row in attempts:
            repository = projects.get(row["project_id"], {}).get("repository")
            by_task.setdefault(row["task_id"], []).append({
                "id": row["id"], "n": row["n"], "state": row["state"], "stage": row["stage"], "agent": row["adapter"],
                "pr": row["pr_number"], "pr_url": self._pr_url(repository, row["pr_number"]), "branch": row["branch"],
                "merging": bool(row["integrating"]), "changed": bool(row["tree_sha"] and row["base_sha"]),
                "commit": row["commit_sha"], "merge_approved": row["id"] in approved,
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
                  "replannable": g["state"] == "BLOCKED", "replans": g["replans"],
                  "phase": phase(phases[g["phase_id"]]) if g["phase_id"] else None,
                  "earlier": [phase(phases[ident]) for ident in before.get(g["id"], [])],
                  "needs": needs.get(g["id"], [])} for g in goals]
        plans += [{"id": None, "text": "Plan %d, proposed by hand" % phases[row["id"]]["revision"], "state": "MANUAL",
                   "reason": "", "created": None, "plan_live": False, "replannable": False, "replans": 0,
                   "phase": phase(phases[row["id"]]), "earlier": [], "needs": []} for row in manual]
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
                             "limits": readings.get(name),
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
                           "paused": paused, "restart": store.setting("restart"),
                           "limits_requested": store.limits_requested()},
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

    def diff(self, attempt_id):
        """The change an attempt made, as the controller's copy of the repository has it: what its pull request
        holds once it has one, else what the agent left. {"files": [...], "diff": text, "cut": bool}."""
        with self.lock:
            row = self.store.db.execute("SELECT project_id, base_sha, tree_sha, commit_sha FROM attempts WHERE id=?",
                                        (attempt_id,)).fetchone()
        if row is None:
            raise HttpError(404, "no such attempt")
        head = row["commit_sha"] or row["tree_sha"]
        if not (row["base_sha"] and head):
            raise HttpError(409, "this attempt has not made a change yet")
        repo = self.home / "repos" / (row["project_id"] + ".git")
        if not (repo / "HEAD").is_file():
            raise HttpError(404, "the controller's copy of the repository is gone")

        def git(*args):
            proc = subprocess.run(["git", "--git-dir", str(repo), *args], env=git_env(), stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
            if proc.returncode != 0:
                raise HttpError(409, "git could not show this change: %s" % _clip(
                    proc.stderr.decode("utf-8", "replace").strip(), 200))
            return proc.stdout

        base = row["base_sha"]
        flags = ("--no-color", "--no-ext-diff", "--no-textconv", "--no-renames")
        files = []
        for record in git("diff", "--numstat", "-z", *flags, base, head).decode("utf-8", "replace").split("\0"):
            parts = record.split("\t", 2)
            if len(parts) == 3:
                added, removed, path = parts
                files.append({"path": path, "added": int(added) if added.isdigit() else None,
                              "removed": int(removed) if removed.isdigit() else None, "binary": added == "-"})
        text = git("diff", *flags, base, head).decode("utf-8", "replace")
        return {"base": base, "head": head, "pr": bool(row["commit_sha"]), "files": files[:2000],
                "diff": text[:DIFF_LIMIT], "cut": len(text) > DIFF_LIMIT}

    def settings(self):
        return settings.view(self.config())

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
        """Plan what is left of a blocked goal again, as `loopn goal retry` does."""
        with self.lock:
            if self.store.db.execute("SELECT 1 FROM goals WHERE id=?", (goal_id,)).fetchone() is None:
                raise HttpError(404, "no such goal")
            try:
                self.store.retry_goal(goal_id, _principal())
            except Conflict as exc:
                raise HttpError(409, str(exc)) from None
            return {"state": "QUEUED"}

    def goal_needs(self, goal_id, needed, wanted, why):
        """Make a goal wait for another goal, or stop waiting for it, as `loopn goal after` does."""
        with self.lock:
            try:
                if wanted:
                    self.store.add_need(goal_id, needed, _principal(), why or "the owner said so")
                else:
                    self.store.remove_need(goal_id, needed, _principal())
            except Conflict as exc:
                raise HttpError(404 if str(exc) == "unknown goal" else 409, str(exc)) from None
            return {"needs": [need["id"] for need in self.store.needs(goal_id)]}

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

    def approve_merge(self, attempt_id, sha):
        """Let a supervised attempt's pull request merge, bound to the commit the owner was looking at."""
        with self.lock:
            try:
                self.store.approve_merge(attempt_id, sha, _principal())
            except Conflict as exc:
                raise HttpError(404 if str(exc) == "unknown attempt" else 409, str(exc)) from None
            return {"approved": True}

    def refresh_limits(self):
        with self.lock:
            self.store.request_limits()
            return {"requested": True}

    def change_settings(self, changes):
        """Write the changes to loopn.toml; a running controller applies them. The autonomy level is applied to
        the project here, as `loopn project add` would, so plans approved under the old level wait to be approved
        again."""
        config = self.config()
        try:
            new = settings.edit(self.config_path, changes, config)
        except settings.Refused as exc:
            raise HttpError(400, str(exc)) from None
        said = {"saved": True}
        level = new.get("policy", {}).get("autonomy", {}).get("level")
        if any(list(path) == ["policy", "autonomy", "level"] for path, _ in changes):
            with self.lock:
                row = self.store.db.execute("SELECT id, policy FROM projects WHERE repository=?",
                                            (self.repository,)).fetchone()
                if row is not None:
                    policy = json.loads(row["policy"])
                    policy.setdefault("autonomy", {})["level"] = level
                    try:
                        changed = self.store.change_policy(row["id"], validate_policy(policy))
                    except InvalidPolicy as exc:
                        raise HttpError(400, str(exc)) from None
                    said["policy"] = changed
        with self.lock:
            self.config_stamp = None             # show the new models on the next look
        return said

    def test_notice(self):
        """Send a notice everywhere [notify] says, now. {channel: delivered}."""
        done = notify.deliver(self.config(), "approval", "Loopn test notice",
                              "Notices from Loopn for %s reach you here" % self.repository)
        if not done:
            raise HttpError(409, "no way to send a notice is set up: turn on desktop notices or give an ntfy topic")
        return {"delivered": done}

    # ---- logins ------------------------------------------------------------------------

    def _tables(self, config):
        from .cli import agent_tables
        try:
            return agent_tables(config)
        except SystemExit as exc:
            raise HttpError(409, str(exc)) from None

    @staticmethod
    def _configured_binary(tables, kind):
        return next((table["binary"] for name, table in tables.items()
                     if table.get("kind", name) == kind and table.get("binary")), None)

    def logins_view(self):
        """The sign-ins started here, and which CLIs this machine can sign in with."""
        tables = self._tables(self.config())
        return {"runs": self.logins.view(),
                "kinds": {kind: {"installed": logins.find_binary(kind, self._configured_binary(tables, kind)) is not None}
                          for kind in logins.KINDS},
                "folder": settings.tilde(logins.logins_root())}

    def start_login(self, kind=None, label=None, account=None, first=False):
        """Start the CLI's own sign-in: for a new account (kind and label), or again for an account (its name).

        A new account's agents are added to loopn.toml once the CLI says the login is there."""
        from .cli import agent_account
        config = self.config()
        tables = self._tables(config)
        if account is not None:
            members = {name: table for name, table in tables.items() if agent_account(name, table) == account}
            if not members:
                raise HttpError(404, "no such account")
            name, table = next(iter(members.items()))
            kind = table.get("kind", name)
            if kind not in logins.KINDS:
                raise HttpError(409, "a %s agent has no login to sign in" % kind)
            folder, binary = settings.login_folder(table, kind), logins.find_binary(kind, table.get("binary"))
            purpose, created = "renew", False
            after = lambda run: self._signed_in_again(sorted(members))
        else:
            if kind not in logins.KINDS:
                raise HttpError(400, "kind is claude or codex")
            if not isinstance(label, str) or not logins.LABEL.fullmatch(label):
                raise HttpError(400, "give the account a short name: lowercase letters, digits and dashes, up to 20")
            account = "%s-%s" % (kind, label)
            folder = logins.logins_root() / account
            binary = logins.find_binary(kind, self._configured_binary(tables, kind))
            try:                                   # what would be refused after the sign-in is refused now
                settings.plan_account(config, kind, label, folder, first, binary)
            except settings.Refused as exc:
                raise HttpError(409, str(exc)) from None
            purpose, created = "add", not folder.exists()
            after = lambda run: self._add_account(kind, label, folder, first, binary)
        if binary is None:
            raise HttpError(409, "the %s CLI is not installed on this machine" % kind)
        run = logins.LoginRun(kind, binary, folder, account=account, purpose=purpose, after=after, created=created)
        try:
            self.logins.add(run)
        except logins.LoginError as exc:
            raise HttpError(409, str(exc)) from None
        return run.view()

    def _add_account(self, kind, label, folder, first, binary):
        try:
            plan = settings.add_account(self.config_path, self.config(), kind, label, folder, first, binary)
        except (settings.Refused, HttpError) as exc:
            raise RuntimeError("loopn.toml was not changed: %s" % exc) from None
        with self.lock:
            self.config_stamp = None
            self.store.request_limits()
        return {"account": plan["account"], "agents": list(plan["tables"])}

    def _signed_in_again(self, names):
        with self.lock:
            down = self.store.agents_down()
            expired = [name for name in names if down.get(name, {}).get("status") == AUTH_EXPIRED]
            cleared = self.store.agents_ready(expired, _principal()) if expired else []
            self.store.request_limits()
        return {"cleared": cleared}

    def _login(self, run_id):
        try:
            return self.logins.get(run_id)
        except logins.LoginError as exc:
            raise HttpError(404, str(exc)) from None

    def paste_login_code(self, run_id, code):
        run = self._login(run_id)
        try:
            run.paste(code)
        except logins.LoginError as exc:
            raise HttpError(409, str(exc)) from None
        return run.view()

    def cancel_login(self, run_id):
        run = self._login(run_id)
        try:
            run.cancel()
        except logins.LoginError as exc:
            raise HttpError(409, str(exc)) from None
        return run.view()

    def remove_account(self, account):
        """Take an account's agents out of loopn.toml. Its login folder is kept."""
        try:
            names = settings.remove_account(self.config_path, self.config(), account)
        except settings.Refused as exc:
            raise HttpError(409, str(exc)) from None
        with self.lock:
            self.config_stamp = None
        return {"removed": names}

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
            match = re.fullmatch(r"/api/attempts/(%s)/diff" % HEX, path)
            if match:
                return self._send_json(200, app.diff(match.group(1)))
            if path == "/api/settings":
                return self._send_json(200, app.settings())
            if path == "/api/logins":
                return self._send_json(200, app.logins_view())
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
            match = re.fullmatch(r"/api/goals/(%s)/needs" % HEX, path)
            if match:
                body = self._body()
                needed, wanted, why = body.get("goal"), body.get("wait", True), body.get("why", "")
                if (not isinstance(needed, str) or not re.fullmatch(HEX, needed) or not isinstance(wanted, bool)
                        or not isinstance(why, str) or len(why) > 500):
                    raise HttpError(400, "goal is the id of the goal to wait for; wait is true or false")
                return self._send_json(200, app.goal_needs(match.group(1), needed, wanted, why))
            match = re.fullmatch(r"/api/tasks/(%s)/retry" % HEX, path)
            if match:
                body = self._body()
                new_attempt, new_tests = body.get("new_attempt", False), body.get("new_tests", False)
                if not isinstance(new_attempt, bool) or not isinstance(new_tests, bool):
                    raise HttpError(400, "new_attempt and new_tests must be true or false")
                return self._send_json(200, app.retry(match.group(1), new_attempt, new_tests))
            match = re.fullmatch(r"/api/attempts/(%s)/merge" % HEX, path)
            if match:
                sha = self._body().get("sha")
                if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40,64}", sha):
                    raise HttpError(400, "sha is required: the commit you looked at")
                return self._send_json(200, app.approve_merge(match.group(1), sha))
            if path == "/api/settings":
                changes = self._body().get("changes")
                if (not isinstance(changes, list) or not 1 <= len(changes) <= 40
                        or not all(isinstance(c, dict) and isinstance(c.get("path"), list) and 1 <= len(c["path"]) <= 4
                                   and all(isinstance(part, str) for part in c["path"]) for c in changes)):
                    raise HttpError(400, "changes must be a list of {path, value}")
                return self._send_json(200, app.change_settings([(c["path"], c.get("value")) for c in changes]))
            if path == "/api/limits/refresh":
                self._body()
                return self._send_json(200, app.refresh_limits())
            if path == "/api/logins":
                body = self._body()
                account, first = body.get("account"), body.get("first", False)
                if not isinstance(first, bool):
                    raise HttpError(400, "first must be true or false")
                if account is not None:
                    if not isinstance(account, str) or not 0 < len(account) <= 300:
                        raise HttpError(400, "account must be an account's name")
                    return self._send_json(200, app.start_login(account=account))
                return self._send_json(200, app.start_login(kind=body.get("kind"), label=body.get("label"), first=first))
            match = re.fullmatch(r"/api/logins/([0-9a-f]{16})/(code|cancel)", path)
            if match:
                body = self._body()
                if match.group(2) == "cancel":
                    return self._send_json(200, app.cancel_login(match.group(1)))
                code = body.get("code")
                if not isinstance(code, str) or not 0 < len(code) <= 1000:
                    raise HttpError(400, "code is required")
                return self._send_json(200, app.paste_login_code(match.group(1), code))
            if path == "/api/accounts/remove":
                account = self._body().get("account")
                if not isinstance(account, str) or not 0 < len(account) <= 300:
                    raise HttpError(400, "account must be an account's name")
                return self._send_json(200, app.remove_account(account))
            if path == "/api/notify/test":
                self._body()
                return self._send_json(200, app.test_notice())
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

    def server_close(self):
        self.app.logins.close()                       # a sign-in waiting for its owner ends with the page
        super().server_close()


def is_loopback(host):
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def make_server(store, home, *, repository, host="127.0.0.1", port=8470, token, agents=(), hosts=(), web_url=None,
                window=None, config_path=None):
    if len(token) < MIN_TOKEN:
        raise ValueError("the access token must be at least %d characters" % MIN_TOKEN)
    if web_url and not re.fullmatch(r"https?://[^\s/]+(/\S*)?", web_url):
        raise ValueError("web_url must be an http(s) address")
    app = Dashboard(store, home, repository=repository, agents=agents, web_url=web_url, window=window,
                    config_path=config_path)
    return Server((host, port), app=app, token=token, hosts=hosts)
