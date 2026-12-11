"""Telling the owner when Loopn needs them, or has finished something, while they are not looking at the page.

The controller reads the events it records and turns the ones that matter into short notices:

    approval  a plan waits for approval, or a pull request waits for the owner to let it merge
    blocked   a goal or a task is blocked
    login     an agent's login has expired
    limit     a subscription's limit is used up (work goes to the other agents meanwhile)
    done      a goal is done

A notice goes to the desktop (`notify-send`, on by default when it is installed), to a phone through an ntfy
topic (https://ntfy.sh or a server of the owner's own; off until a topic is set), and to a command of the
owner's choosing, each as `[notify]` in loopn.toml says. ntfy topics are public to whoever knows the name, and a
notice carries the goal's words, so a topic should be a long random name, or on a server that asks for a token.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
import unicodedata
import urllib.request

KINDS = ("approval", "blocked", "login", "limit", "done")
PRIORITY = {"approval": "high", "login": "high", "blocked": "default", "limit": "default", "done": "low"}
LOOK = 3                    # seconds between looks at the events
SAME = 1800                 # seconds in which a repeated login or limit notice for one account is left out


def plain(text, limit):
    """`text` on one line, without control or format characters, cut to `limit` characters."""
    kept = "".join(" " if char.isspace() else char for char in str(text or "")
                   if char.isspace() or unicodedata.category(char) not in ("Cc", "Cf"))
    flat = " ".join(kept.split())
    return flat if len(flat) <= limit else flat[:limit - 1] + "…"


def settings(config):
    """[notify] from the configuration, with its defaults filled in."""
    table = config.get("notify", {}) if isinstance(config.get("notify", {}), dict) else {}
    kinds = table.get("events", list(KINDS))
    command = table.get("command")
    return {"desktop": table.get("desktop", True) is not False,
            "ntfy": table.get("ntfy") if isinstance(table.get("ntfy"), str) and table.get("ntfy").startswith("https://") else None,
            "ntfy_token_env": table.get("ntfy_token_env") if isinstance(table.get("ntfy_token_env"), str) else None,
            "command": [str(part) for part in command] if isinstance(command, list) and command else None,
            "events": [kind for kind in kinds if kind in KINDS] if isinstance(kinds, list) else list(KINDS)}


# ---- delivering one notice ----------------------------------------------------------------------------------------

def desktop(title, body):
    """Show a notice on this machine's desktop. True when notify-send took it."""
    binary = shutil.which("notify-send")
    if binary is None:
        return False
    try:
        return subprocess.run([binary, "--app-name=Loopn", title, body], timeout=10, stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def ntfy(url, title, body, kind, token=None, opener=urllib.request.urlopen):
    """Publish a notice to an ntfy topic. True when the server took it."""
    headers = {"Title": title.encode("utf-8"), "Priority": PRIORITY.get(kind, "default"), "Tags": "loopn," + kind,
               "Content-Type": "text/plain; charset=utf-8"}
    if token:
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request(url, data=body.encode("utf-8"), headers=headers, method="POST")
    try:
        with opener(request, timeout=15) as response:
            return 200 <= response.status < 300
    except (OSError, ValueError):
        return False


def command(argv, title, body, kind):
    """Run the owner's command with the notice as its last two arguments. True when it exits with 0."""
    try:
        env = {**os.environ, "LOOPN_KIND": kind, "LOOPN_TITLE": title, "LOOPN_BODY": body}
        return subprocess.run(argv + [title, body], timeout=30, env=env, stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def deliver(config, kind, title, body, *, senders=None):
    """Send one notice everywhere [notify] says. Returns {channel: delivered} for the channels tried."""
    chosen = settings(config)
    senders = senders or {"desktop": desktop, "ntfy": ntfy, "command": command}
    title, body = plain(title, 100), plain(body, 400)
    done = {}
    if chosen["desktop"] and shutil.which("notify-send"):
        done["desktop"] = senders["desktop"](title, body)
    if chosen["ntfy"]:
        token = os.environ.get(chosen["ntfy_token_env"] or "", "") or None
        done["ntfy"] = senders["ntfy"](chosen["ntfy"], title, body, kind, token)
    if chosen["command"]:
        done["command"] = senders["command"](chosen["command"], title, body, kind)
    return done


# ---- which events are worth a notice ------------------------------------------------------------------------------

class Notifier:
    """Turns the events after `seq` into notices. It keeps the last event it has looked at in the store, so a
    restart neither repeats notices nor sends the ones from before the controller started."""

    def __init__(self, config, *, accounts=None, clock=time.time, send=None):
        self.config, self.clock = config, clock
        self.accounts = accounts or {}
        self.send = send or (lambda kind, title, body: deliver(self.config, kind, title, body))
        self.recent = {}                  # (kind, account): when a notice about it was last sent

    def notices(self, store, events):
        """[(kind, title, body)] for `events` (rows of the events table)."""
        found = []
        for event in events:
            try:
                detail = json.loads(event["detail"])
            except (TypeError, ValueError):
                detail = {}
            found.extend(self._about(store, event, detail if isinstance(detail, dict) else {}))
        return found

    def _about(self, store, event, detail):
        entity, action, ident = event["entity"], event["action"], event["entity_id"]
        if entity == "goal" and action == "state":
            goal = store.db.execute("SELECT text FROM goals WHERE id=?", (ident,)).fetchone()
            text = goal["text"] if goal else "a goal"
            state, reason = detail.get("state"), detail.get("reason") or ""
            if state == "NEEDS_OWNER":
                return [("approval", "A plan waits for your approval", text)]
            if state == "BLOCKED":
                return [("blocked", "Goal blocked", "%s: %s" % (text, reason) if reason else text)]
            if state == "DONE":
                return [("done", "Goal done", text)]
            return []
        if entity == "attempt" and action == "ended" and detail.get("task_state") == "BLOCKED":
            task = self._task(store, ident)
            return [("blocked", "Task %s blocked" % task, detail.get("reason") or "it needs you to look at it")]
        if entity == "attempt" and action == "stage" and detail.get("stage") == "CI_GREEN":
            row = store.db.execute("""SELECT a.pr_number, pr.policy FROM attempts a JOIN projects pr ON pr.id=a.project_id
                WHERE a.id=?""", (ident,)).fetchone()
            try:
                level = json.loads(row["policy"])["autonomy"]["level"] if row else None
            except (KeyError, TypeError, ValueError):
                level = None
            if level == "supervised":
                return [("approval", "Ready to merge: %s" % self._task(store, ident),
                         "Pull request #%s passed its checks and waits for you to let it merge" % row["pr_number"])]
            return []
        if entity == "agent" and action == "unavailable":
            account = self.accounts.get(ident, ident)
            status = detail.get("status")
            kind = {"auth_expired": "login", "not_installed": "login", "quota_exhausted": "limit"}.get(status)
            if kind is None or self.clock() - self.recent.get((kind, account), -SAME) < SAME:
                return []
            self.recent[(kind, account)] = self.clock()
            if status == "not_installed":
                return [("login", "%s: its CLI was not found" % account,
                         "Loopn looks for it again every few minutes, the desktop app's newest copy included; work "
                         "goes to the other agents meanwhile")]
            if kind == "login":
                return [("login", "%s needs you to sign in again" % account,
                         "Its login expired; work goes to the other agents until you sign in again from the "
                         "dashboard's Agents page")]
            until = detail.get("until")
            back = time.strftime("%a %H:%M", time.localtime(until)) if isinstance(until, (int, float)) else "later"
            return [("limit", "%s limit used up" % account, "Back %s; work goes to the other agents meanwhile" % back)]
        return []

    @staticmethod
    def _task(store, attempt_id):
        row = store.db.execute("SELECT t.local_id FROM attempts a JOIN tasks t ON t.id=a.task_id WHERE a.id=?",
                               (attempt_id,)).fetchone()
        return row["local_id"] if row else "a task"

    def once(self, store):
        """Send a notice for each event since the last look. Returns the notices sent."""
        last = store.setting("notify_seq")
        newest = store.db.execute("SELECT MAX(seq) FROM events").fetchone()[0] or 0
        if not isinstance(last, int):
            store.put_setting("notify_seq", newest)          # first start: what happened before is not news
            return []
        events = store.db.execute("SELECT * FROM events WHERE seq>? ORDER BY seq LIMIT 200", (last,)).fetchall()
        if not events:
            return []
        wanted = set(settings(self.config)["events"])
        sent = []
        for kind, title, body in self.notices(store, events):
            if kind in wanted:
                try:
                    self.send(kind, title, body)
                except Exception:
                    pass                    # a notice that cannot be sent never stops the controller
                sent.append((kind, title, body))
        store.put_setting("notify_seq", events[-1]["seq"])
        return sent

    def run(self, path, stop, config_path=None):
        from .cli import agent_accounts, load_config
        from .settings import stamp
        from .store import Store
        seen = stamp(config_path) if config_path else None
        try:
            with Store(path, exclusive=False) as store:
                while not stop.is_set():
                    if config_path:
                        now = stamp(config_path)
                        if now != seen:
                            seen = now
                            try:
                                self.config = load_config(config_path)
                                self.accounts = agent_accounts(self.config)    # a login may have been added
                            except (SystemExit, OSError):
                                pass
                    try:
                        self.once(store)
                    except Exception:
                        pass
                    stop.wait(LOOK)
        except Exception:
            return


def start(path, config, stop):
    """Start a Notifier for the controller on a daemon thread. Returns the thread."""
    from .cli import agent_accounts
    try:
        accounts = agent_accounts(config)
    except SystemExit:
        accounts = {}
    notifier = Notifier(config, accounts=accounts)
    thread = threading.Thread(target=notifier.run, args=(path, stop, config.get("path")), name="loopn-notify",
                              daemon=True)
    thread.start()
    return thread
