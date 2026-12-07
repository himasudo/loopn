"""What each subscription says about its own limits: how much of each window is used, and when it resets.

Claude Code and Codex meter a subscription in windows (five hours and a week on most plans; Codex on a free
ChatGPT plan has one window of thirty days). Both CLIs can say where a login stands without using any of it:

- Claude Code reports the windows after every run (a `rate_limit_event` in its stream-json output), and
  `claude -p /usage` prints them without calling a model.
- Codex answers `account/rateLimits/read` on `codex app-server`, also without calling a model.

Loopn keeps the latest reading of each account in the store. The dashboard shows it, a cooldown after a limit
is hit lasts until the window resets instead of a fixed time, and an account whose window is used up is set
aside before it is asked to work, and taken back once the window has reset.

A reading is a dict: {"plan": "pro" or None, "windows": [window, ...]}, and a window is
{"name": "5h", "used": 12.0 (percent), "resets_at": epoch seconds or None, "status": "allowed", "warning",
"rejected" or None}.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import threading
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .adapters.base import QUOTA_EXHAUSTED

FULL = 100.0                # percent of a window at which work is refused
LATE = 30                   # seconds past a reset before an account is used again
LONGEST = 31 * 86400        # a reset further away than this is not believed
SOURCE_NAMES = {"five_hour": "5h", "seven_day": "7d", "seven_day_opus": "7d opus", "seven_day_sonnet": "7d sonnet"}


def window_name(minutes):
    """A short name for a window of `minutes`: 5h, 7d, 30d."""
    if not isinstance(minutes, (int, float)) or minutes <= 0:
        return "window"
    if minutes % 1440 == 0:
        return "%dd" % (minutes // 1440)
    if minutes % 60 == 0:
        return "%dh" % (minutes // 60)
    return "%dm" % minutes


def _number(value):
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _window(name, used, resets_at, status):
    used = _number(used)
    resets_at = _number(resets_at)
    if status not in ("allowed", "allowed_warning", "warning", "rejected"):
        status = None
    return {"name": str(name)[:24], "used": None if used is None else round(max(0.0, min(used, 1000.0)), 1),
            "resets_at": resets_at, "status": "warning" if status == "allowed_warning" else status}


# ---- Claude Code ------------------------------------------------------------------------------------------

def from_claude_run(output):
    """The reading in a Claude Code run's stream-json output (its last rate_limit_event), or None."""
    for line in reversed(output.splitlines()):
        line = line.strip()
        if not (line.startswith("{") and "rate_limit_event" in line):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get("type") != "rate_limit_event":
            continue
        info = event.get("rate_limit_info")
        if not isinstance(info, dict):
            return None
        windows = []
        unified = info.get("unifiedWindows")
        if isinstance(unified, dict):
            for key, value in unified.items():
                if isinstance(value, dict):
                    utilization = _number(value.get("utilization"))
                    windows.append(_window(SOURCE_NAMES.get(key, key.replace("_", " ")),
                                           None if utilization is None else utilization * 100,
                                           value.get("resetsAt"), value.get("status")))
        if not windows and info.get("rateLimitType"):
            utilization = _number(info.get("utilization"))
            key = str(info["rateLimitType"])
            windows.append(_window(SOURCE_NAMES.get(key, key.replace("_", " ")),
                                   None if utilization is None else utilization * 100,
                                   info.get("resetsAt"), info.get("status")))
        if info.get("status") == "rejected":
            # The window that refused the run: say so even when the event names no window.
            key = SOURCE_NAMES.get(str(info.get("rateLimitType")), None)
            for window in windows:
                if key is None or window["name"] == key:
                    window["status"] = "rejected"
                    if window["resets_at"] is None:
                        window["resets_at"] = _number(info.get("resetsAt"))
        return {"plan": None, "windows": windows} if windows else None
    return None


_USAGE_LINE = re.compile(r"^\s*Current (session|week(?:\s*\(([^)]*)\))?)\s*:\s*(\d+(?:\.\d+)?)\s*%\s*used"
                         r"(?:\s*[·•-]\s*resets\s+(.+?))?\s*$", re.I | re.M)
_RESET = re.compile(r"^(?:(?P<mon>[A-Za-z]{3})[a-z]*\.?\s+(?P<day>\d{1,2}),?\s+)?(?:at\s+)?(?P<h>\d{1,2})(?::(?P<m>\d{2}))?"
                    r"\s*(?P<ap>am|pm)?\s*(?:\((?P<tz>[^)]+)\))?\s*$", re.I)
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


def reset_time(text, now):
    """Epoch seconds for a reset written like `Dec 9, 8:30am (Asia/Kolkata)` or `4pm (Europe/Paris)`; None if unclear."""
    match = _RESET.match((text or "").strip())
    if not match:
        return None
    zone = None
    if match["tz"]:
        try:
            zone = ZoneInfo(match["tz"].strip())
        except (ZoneInfoNotFoundError, ValueError):
            return None
    here = dt.datetime.fromtimestamp(now, zone) if zone else dt.datetime.fromtimestamp(now).astimezone()
    hour, minute = int(match["h"]), int(match["m"] or 0)
    if match["ap"]:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if match["ap"].lower() == "pm" else 0)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    try:
        if match["mon"]:
            month = _MONTHS.index(match["mon"].lower()) + 1
            when = here.replace(month=month, day=int(match["day"]), hour=hour, minute=minute, second=0, microsecond=0)
            if when.timestamp() < now - 86400:
                when = when.replace(year=when.year + 1)
        else:
            when = here.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if when.timestamp() < now - 60:
                when += dt.timedelta(days=1)
    except ValueError:
        return None
    return when.timestamp()


def from_claude_usage(text, now):
    """The reading in what `claude -p /usage` prints, or None when it shows no window."""
    windows = []
    for match in _USAGE_LINE.finditer(text or ""):
        kind, which = match[1].lower(), (match[2] or "").lower()
        if kind == "session":
            name = "5h"
        elif "opus" in which:
            name = "7d opus"
        elif "sonnet" in which:
            name = "7d sonnet"
        else:
            name = "7d"
        used = float(match[3])
        windows.append(_window(name, used, reset_time(match[4], now) if match[4] else None,
                               "rejected" if used >= FULL else "allowed"))
    return {"plan": None, "windows": windows} if windows else None


# ---- Codex ------------------------------------------------------------------------------------------------

# Runs in the sandbox: starts `codex app-server`, asks for the login's limits, prints the answer, and stops.
# The app server stops as soon as its input closes, before it has answered, so the input stays open until then.
CODEX_DRIVER = r'''
import json, os, select, subprocess, sys, time
proc = subprocess.Popen([sys.argv[1], "app-server"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL)
asked = ({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "loopn", "version": "1"}}},
         {"method": "initialized"}, {"id": 2, "method": "account/rateLimits/read"})
proc.stdin.write(b"".join(json.dumps(message).encode() + b"\n" for message in asked))
proc.stdin.flush()
out, pending, answer = proc.stdout.fileno(), b"", None
deadline = time.monotonic() + float(sys.argv[2])
while answer is None and time.monotonic() < deadline:
    if not select.select([out], [], [], 0.5)[0]:
        continue
    chunk = os.read(out, 65536)
    if not chunk:
        break
    pending += chunk
    while answer is None and b"\n" in pending:
        line, pending = pending.split(b"\n", 1)
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict) and value.get("id") == 2:
            answer = value
proc.stdin.close()
proc.kill()
proc.wait()
print("LOOPN-LIMITS " + json.dumps(answer if answer is not None else {"error": "no answer"}))
'''


def from_codex(answer):
    """The reading in Codex's answer to account/rateLimits/read, or None."""
    if not isinstance(answer, dict) or not isinstance(answer.get("result"), dict):
        return None
    result = answer["result"]
    limits = result.get("rateLimits")
    if not isinstance(limits, dict):
        return None
    windows = []
    for key in ("primary", "secondary"):
        value = limits.get(key)
        if isinstance(value, dict):
            used = _number(value.get("usedPercent"))
            windows.append(_window(window_name(value.get("windowDurationMins")), used, value.get("resetsAt"),
                                   "rejected" if used is not None and used >= FULL else "allowed"))
    if result.get("ordinaryUsageAllowed") is False or limits.get("rateLimitReachedType"):
        for window in windows:
            if window["used"] is not None and window["used"] >= FULL:
                window["status"] = "rejected"
        if windows and not any(window["status"] == "rejected" for window in windows):
            windows[0]["status"] = "rejected"
    plan = limits.get("planType") if isinstance(limits.get("planType"), str) else None
    return {"plan": plan[:20] if plan else None, "windows": windows} if windows or plan else None


def codex_answer(output):
    """The JSON the driver printed, or None."""
    for line in reversed(output.splitlines()):
        if line.startswith("LOOPN-LIMITS "):
            try:
                return json.loads(line[len("LOOPN-LIMITS "):])
            except ValueError:
                return None
    return None


# ---- what a reading means ------------------------------------------------------------------------------------

def used_up(reading, now):
    """When the account can be used again if one of its windows is used up (the latest such reset), else None."""
    if not reading:
        return None
    resets = [window["resets_at"] for window in reading.get("windows", [])
              if (window.get("status") == "rejected" or (window.get("used") or 0) >= FULL)
              and window.get("resets_at") and now < window["resets_at"] <= now + LONGEST]
    return max(resets) + LATE if resets else None


def has_room(reading):
    """True when the reading shows windows and none of them is used up."""
    windows = (reading or {}).get("windows") or []
    return bool(windows) and all(window.get("status") != "rejected" and window.get("used") is not None
                                 and window["used"] < FULL for window in windows)


# ---- keeping readings current ----------------------------------------------------------------------------------

class LimitWatch:
    """Reads each account's limits now and then, and acts on what it reads. Runs on a thread of its own.

    An account is read when the controller starts, every `every` seconds after that, a short while after one of
    its agents has run (a run is what moves the numbers), and when someone asks for it from the dashboard. When a
    window is used up, the account is set aside until it resets; when an account that was set aside for its quota
    shows room again, it is taken back.
    """

    AFTER_RUN = 120          # seconds after a run before reading again
    LOOK = 5                 # seconds between looks at whether anything is due

    def __init__(self, path, adapters, accounts, *, every=600, clock=time.time):
        self.path, self.adapters, self.accounts = path, adapters, accounts
        self.every, self.clock = every, clock
        self.last = {}                       # account: when it was last read (tried)

    def owners(self):
        """{agent: account}. `accounts` may be a function, for a controller that takes on agents as it runs."""
        return self.accounts() if callable(self.accounts) else self.accounts

    def readers(self):
        """{account: (agent name, adapter)} for each account with an agent that can read its limits."""
        found, owners = {}, self.owners()
        for name, adapter in list(self.adapters.items()):
            account = owners.get(name, name)
            if account not in found and hasattr(adapter, "read_limits"):
                found[account] = (name, adapter)
        return found

    def due(self, store, account, names):
        now = self.clock()
        last = self.last.get(account)
        if last is None:
            return True
        asked = store.limits_requested()
        if asked is not None and asked > last:
            return True
        if self.every and now - last >= self.every:
            return True
        ran = store.last_run_end(names)
        return ran is not None and ran > last and now - last >= self.AFTER_RUN

    def once(self, store, force=False):
        """Read every account that is due. Returns the accounts read."""
        read, owners = [], self.owners()
        for account, (name, adapter) in self.readers().items():
            names = [agent for agent, owner in owners.items() if owner == account] or [name]
            if not (force or self.due(store, account, names)):
                continue
            self.last[account] = self.clock()
            try:
                reading = adapter.read_limits()
            except Exception:
                reading = None
            if not reading:
                continue
            store.set_limits(account, reading, source="check")
            if not reading.get("windows"):
                continue                # the login named its plan but not its windows this time: the last reading stands
            self.act(store, account, names, reading)
            read.append(account)
        return read

    def act(self, store, account, names, reading):
        now = self.clock()
        until = used_up(reading, now)
        down = store.agents_down()
        cooling = {name: down[name] for name in names if name in down}
        if until is not None:
            if not any(info["status"] == QUOTA_EXHAUSTED and info["until"] >= until - LATE for info in cooling.values()):
                full = ", ".join(window["name"] for window in reading["windows"]
                                 if window.get("status") == "rejected" or (window.get("used") or 0) >= FULL)
                store.agent_down(names[0], QUOTA_EXHAUSTED, until, "the %s limit is used up" % (full or "plan's"))
        elif has_room(reading) and cooling and all(info["status"] == QUOTA_EXHAUSTED for info in cooling.values()):
            store.agents_ready(list(cooling), "loopn:limits")

    def run(self, stop):
        """Look every few seconds until `stop` is set. Opens its own connection: a store belongs to its thread."""
        from .store import Store
        try:
            with Store(self.path, exclusive=False) as store:
                while not stop.is_set():
                    try:
                        self.once(store)
                    except Exception:
                        pass                 # a failed reading never stops the controller
                    stop.wait(self.LOOK)
        except Exception:
            return


def start(path, adapters, accounts, stop, every=600):
    """Start a LimitWatch on a daemon thread. Returns the thread."""
    watch = LimitWatch(path, adapters, accounts, every=every)
    thread = threading.Thread(target=watch.run, args=(stop,), name="loopn-limits", daemon=True)
    thread.start()
    return thread
