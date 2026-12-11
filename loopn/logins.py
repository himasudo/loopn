"""Signing a Claude or Codex login in from the dashboard.

Each CLI signs itself in. Loopn starts the CLI's own login command with the login folder set, shows the owner the
link it prints (and, for Codex, its one-time code), and passes on a code the owner pastes back (Claude, when its
page shows one). Loopn never sees a password or a token: the CLI writes the login into the folder, as
`claude auth login` and `codex login --device-auth` do in a terminal.

No browser is opened on this machine: the dashboard may be on another one, and the owner chooses the browser, so
the account signed in there is the one they mean.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import subprocess
import threading
import time

KINDS = ("claude", "codex")
LABEL = re.compile(r"[a-z0-9][a-z0-9-]{0,19}")
DEFAULT_LOGINS = {"claude": "~/.claude", "codex": "~/.codex"}
FOLDER_ENV = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME"}
DEFAULT_BINARIES = {"claude": "~/.local/bin/claude", "codex": "~/.local/bin/codex"}
TIMEOUT = 15 * 60          # Codex's one-time code lasts 15 minutes; nobody waits longer for Claude's page
KEEP = 10 * 60             # how long a finished sign-in stays listed
MAX_WAITING = 3
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*(?:\x07|\x1b\\)")
_LINK = re.compile(r"https://[^\s\"'<>\x00-\x1f]+")
_CODE = re.compile(r"[A-Z0-9]{4,8}-[A-Z0-9]{4,8}")
_PASTE = re.compile(r"[\x21-\x7e]{1,1000}")


class LoginError(ValueError):
    """A sign-in that cannot start, or a request it cannot take."""


def logins_root():
    """Where the logins Loopn adds live: one folder each, private to this user."""
    return Path(os.environ.get("XDG_DATA_HOME") or "~/.local/share").expanduser() / "loopn" / "logins"


# Where the Claude desktop app unpacks the Claude Code it ships, one folder per version: <version>/<build>/claude.
DESKTOP_CLAUDE = ("~/.config/Claude/claude-code", "~/Library/Application Support/Claude/claude-code")


def _version(path):
    return tuple(int(part) if part.isdigit() else 0 for part in path.parent.parent.name.split("."))


def desktop_claude():
    """The newest Claude Code the desktop app has unpacked, or None. The app replaces it when it updates."""
    found = [path for root in DESKTOP_CLAUDE for path in Path(root).expanduser().glob("*/*/claude")
             if path.is_file() and os.access(path, os.X_OK)]
    return max(found, key=_version) if found else None


def find_binary(kind, configured=None):
    """The agent's CLI, looked for each time it is needed, so that one that moves (an update) is found again: the
    one the agent's settings name, if it is still there; else the one on PATH; else the usual place; else, for
    Claude, the newest one the desktop app has unpacked. None if there is none."""
    for candidate in (configured, shutil.which(kind), DEFAULT_BINARIES[kind]):
        if candidate:
            path = Path(candidate).expanduser()
            if path.is_file() and os.access(path, os.X_OK):
                return path
    return desktop_claude() if kind == "claude" else None


_PASS = re.compile(r"(HOME|PATH|USER|LOGNAME|SHELL|LANG|LANGUAGE|LC_[A-Z]+|TZ|TMPDIR|XDG_[A-Z_]+|SSL_CERT_(FILE|DIR)|"
                   r"NODE_EXTRA_CA_CERTS|REQUESTS_CA_BUNDLE|(HTTPS?|ALL|NO)_PROXY|(https?|all|no)_proxy)")


def login_env(kind, folder):
    """The environment for the CLI: what a program needs to run and reach the network, its login folder, and no way
    to open a browser here. Nothing else the controller holds (its GitHub token, the dashboard's token) is passed."""
    env = {key: value for key, value in os.environ.items() if _PASS.fullmatch(key)}
    env[FOLDER_ENV[kind]] = str(folder)
    env["BROWSER"] = shutil.which("true") or "/bin/true"
    env["NO_COLOR"] = "1"
    return env


def command(kind, binary):
    if kind == "claude":
        return [str(binary), "auth", "login", "--claudeai"]
    if kind == "codex":
        return [str(binary), "login", "--device-auth"]
    raise LoginError("only a Claude or Codex login can be signed in")


def signed_in(kind, binary, folder, run=subprocess.run):
    """Whether the CLI says the folder holds a login now."""
    argv = [str(binary), "auth", "status"] if kind == "claude" else [str(binary), "login", "status"]
    try:
        result = run(argv, env=login_env(kind, folder), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                     stderr=subprocess.STDOUT, timeout=30, cwd=str(folder))
    except (OSError, subprocess.TimeoutExpired):
        return False
    output = result.stdout.decode("utf-8", "replace") if isinstance(result.stdout, bytes) else str(result.stdout)
    if kind == "claude":
        try:
            status = json.loads(output[output.index("{"):output.rindex("}") + 1])
        except ValueError:
            return False
        return isinstance(status, dict) and status.get("loggedIn") is True
    return result.returncode == 0 and "not logged in" not in output.lower()


def clean(text):
    return _ANSI.sub("", text).replace("\r", "")


class LoginRun:
    """One sign-in: the CLI's login command, what it printed, and how it ended.

    state: waiting (for the owner), checking (the CLI finished; asking it whether the login is there), done,
    failed, cancelled or expired. `after` runs once the login is there; its result or error ends the run."""

    def __init__(self, kind, binary, folder, *, account, purpose, after=None, created=False, clock=time.time,
                 popen=subprocess.Popen, check=signed_in, timeout=TIMEOUT):
        if kind not in KINDS:
            raise LoginError("only a Claude or Codex login can be signed in")
        self.id = secrets.token_hex(8)
        self.kind, self.binary, self.folder = kind, Path(binary), Path(folder)
        self.account, self.purpose, self.after, self.created = account, purpose, after, created
        self.clock, self.popen, self.check, self.timeout = clock, popen, check, timeout
        self.state, self.link, self.code, self.message, self.result = "waiting", None, None, "", None
        self.started, self.ended = clock(), None
        self.pasted, self.stopping = False, None
        self.text = ""
        self.lock = threading.Lock()
        self.process = None

    # ---- running ----------------------------------------------------------------------

    def start(self):
        if self.created:
            logins_root().mkdir(parents=True, exist_ok=True, mode=0o700)
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.process = self.popen(command(self.kind, self.binary), env=login_env(self.kind, self.folder),
                                  cwd=str(self.folder), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, start_new_session=True)
        threading.Thread(target=self._follow, name="loopn-login", daemon=True).start()
        timer = threading.Timer(self.timeout, self._expire)
        timer.daemon = True
        timer.start()
        return self

    def _follow(self):
        stream = self.process.stdout
        while True:
            try:
                chunk = os.read(stream.fileno(), 4096)
            except OSError:
                break
            if not chunk:
                break
            with self.lock:
                self.text = (self.text + clean(chunk.decode("utf-8", "replace")))[-20_000:]
                self._read_text()
        code = self.process.wait()
        with self.lock:
            stopping = self.stopping
        if stopping:
            self._end(stopping, "the sign-in was cancelled" if stopping == "cancelled"
                      else "the sign-in was not finished in time; start it again")
            return
        if code != 0:
            self._end("failed", self._said() or "the %s CLI ended with status %d" % (self.kind, code))
            return
        with self.lock:
            self.state = "checking"
        if not self.check(self.kind, self.binary, self.folder):
            self._end("failed", "the CLI finished, but it says there is no login in %s" % self.folder)
            return
        try:
            result = self.after(self) if self.after else None
        except Exception as exc:          # signed in, but what was to follow could not be done
            self._end("failed", "signed in, but %s" % exc, keep=True)
            return
        with self.lock:
            self.result = result
        self._end("done", "signed in")

    def _read_text(self):
        if self.link is None:
            found = _LINK.search(self.text)
            if found:
                self.link = found.group(0).rstrip(".,;)")
        if self.kind == "codex" and self.code is None:
            for line in self.text.split("\n"):
                if _CODE.fullmatch(line.strip()):
                    self.code = line.strip()
                    break

    def _said(self):
        """The CLI's last words worth showing: its last line that is not a prompt or a link."""
        for line in reversed(self.text.split("\n")):
            line = line.strip()
            if ">" in line and "Paste code" in line:
                line = line.split(">", 1)[1].strip()
            if line and not _LINK.fullmatch(line):
                return line[:300]
        return ""

    def _end(self, state, message, keep=False):
        with self.lock:
            self.state, self.message, self.ended = state, message, self.clock()
        if state != "done" and self.created and not keep:
            forget(self.folder)

    def _expire(self):
        self._stop("expired")

    def _stop(self, why):
        with self.lock:
            if self.state != "waiting" or self.process is None:
                return False
            self.stopping = self.stopping or why
        try:
            os.killpg(self.process.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        killer = threading.Timer(5, self._kill)
        killer.daemon = True
        killer.start()
        return True

    def _kill(self):
        if self.process is not None and self.process.poll() is None:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

    # ---- what the owner does ------------------------------------------------------------

    def paste(self, code):
        """Give Claude the code its page showed."""
        if self.kind != "claude":
            raise LoginError("only a Claude sign-in asks for a code")
        code = code.strip() if isinstance(code, str) else ""
        if not _PASTE.fullmatch(code):
            raise LoginError("paste the code the page showed, as it is")
        with self.lock:
            if self.state != "waiting":
                raise LoginError("this sign-in is not waiting for a code")
            if self.pasted:
                raise LoginError("a code was given already; start again if it was the wrong one")
            self.pasted = True
        try:
            self.process.stdin.write((code + "\n").encode())
            self.process.stdin.flush()
        except (OSError, ValueError):
            raise LoginError("the sign-in has ended") from None

    def cancel(self):
        if not self._stop("cancelled"):
            raise LoginError("this sign-in is not waiting")

    def view(self):
        with self.lock:
            return {"id": self.id, "kind": self.kind, "account": self.account, "purpose": self.purpose,
                    "state": self.state, "link": self.link, "code": self.code, "message": self.message,
                    "started": self.started, "ended": self.ended, "result": self.result,
                    "can_paste": self.kind == "claude" and self.state == "waiting" and not self.pasted}


def forget(folder):
    """Remove a login folder Loopn made for a sign-in that did not finish. Only one under logins_root()."""
    folder, root = Path(folder).resolve(), logins_root().resolve()
    if folder.parent == root and folder.is_dir() and not folder.is_symlink():
        shutil.rmtree(folder, ignore_errors=True)


class Logins:
    """The sign-ins the dashboard has started."""

    def __init__(self, clock=time.time):
        self.clock = clock
        self.runs = {}
        self.lock = threading.Lock()

    def add(self, run):
        with self.lock:
            now = self.clock()
            for key in [key for key, old in self.runs.items() if old.ended and now - old.ended > KEEP]:
                del self.runs[key]
            waiting = [old for old in self.runs.values() if old.state in ("waiting", "checking")]
            if any(old.folder == run.folder for old in waiting):
                raise LoginError("a sign-in for this login is already waiting; finish or cancel it first")
            if len(waiting) >= MAX_WAITING:
                raise LoginError("%d sign-ins are waiting already; finish or cancel one first" % len(waiting))
            self.runs[run.id] = run
        try:
            run.start()
        except OSError as exc:
            with self.lock:
                self.runs.pop(run.id, None)
            if run.created:
                forget(run.folder)
            raise LoginError("the %s CLI could not be started: %s" % (run.kind, exc)) from None
        return run

    def get(self, run_id):
        with self.lock:
            run = self.runs.get(run_id)
        if run is None:
            raise LoginError("no such sign-in")
        return run

    def view(self):
        with self.lock:
            runs = list(self.runs.values())
        return [run.view() for run in sorted(runs, key=lambda run: run.started, reverse=True)]

    def close(self):
        """Stop every sign-in still waiting: the dashboard is going away."""
        with self.lock:
            runs = list(self.runs.values())
        for run in runs:
            run._stop("cancelled")
