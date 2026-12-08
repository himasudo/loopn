"""A live view of what an agent is doing, without changing what it does.

While an agent CLI runs, its output is copied, line by line, into a small file under the Loopn home
as normalized events: what the agent said, which tool it called, what came back, errors. `loopn serve`
reads those files and shows them. Nothing in the pipeline reads them, so a mistake in this module can
make the view wrong but cannot change what a task does.

The agent CLIs are read in the formats they already print: Claude Code with `--output-format
stream-json --verbose`, Codex with `--json`. Lines that are neither (warnings, log lines) are kept as
plain text. The files hold only what the agent printed, which never includes a credential: the agent
has none.
"""
from __future__ import annotations

from contextlib import contextmanager
import contextvars
import json
import os
from pathlib import Path
import re
import time

MAX_EVENTS = 4000
MAX_BYTES = 1_500_000
MAX_LINE = 1_000_000
READ_BYTES = 262_144
KEEP_FILES = 60
SAY, TOOL, RESULT, ERROR, NOTE, DONE, RAW = "say", "tool", "result", "error", "note", "done", "raw"
NAME = re.compile(r"(attempt|plan|tests)-[0-9a-f]{8,64}\.jsonl")   # use fullmatch

_current = contextvars.ContextVar("loopn_live", default=None)


@contextmanager
def tee(path, label=None):
    """While active, runners copy the output of the commands they start to `path` as normalized events."""
    token = _current.set((Path(path), label))
    try:
        yield
    finally:
        _current.reset(token)


def sink():
    """A LiveLog for the active tee, or None when there is none or the file cannot be opened."""
    current = _current.get()
    if current is None:
        return None
    try:
        return LiveLog(*current)
    except OSError:
        return None


def clip(text, limit):
    text = str(text).strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def event(kind, text, limit=400):
    return {"k": kind, "x": clip(text, limit)}


def _tool(name, args):
    args = args if isinstance(args, dict) else {}
    path = str(args.get("file_path") or args.get("path") or args.get("notebook_path") or "")
    path = path[len("/work/"):] if path.startswith("/work/") else path
    if name == "Bash":
        return "$ " + clip(str(args.get("command") or "").split("\n")[0], 280)
    if name in ("Read", "Write", "Edit", "MultiEdit", "NotebookEdit"):
        return "%s %s" % (name.lower(), path)
    if name in ("Grep", "Glob"):
        return "%s %s" % (name.lower(), args.get("pattern") or "")
    if name in ("WebFetch", "WebSearch"):
        return "%s %s" % (name, args.get("url") or args.get("query") or "")
    if name == "TodoWrite":
        return "update the task list"
    detail = args.get("description") or args.get("prompt")
    return "%s%s" % (name or "tool", ": " + clip(detail, 200) if detail else "")


def _blocks(message):
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    return [block for block in content or [] if isinstance(block, dict)]


def _flat(content):
    if isinstance(content, str):
        return content
    return "\n".join(str(part.get("text", "")) for part in content or [] if isinstance(part, dict))


def _claude(obj):
    kind = obj["type"]
    if kind == "system":
        if obj.get("subtype") == "init":
            return [event(NOTE, "claude started" + (" · " + str(obj["model"]) if obj.get("model") else ""))]
        if obj.get("subtype") == "api_retry":
            return [event(NOTE, "API retry %s: %s" % (obj.get("attempt"), obj.get("error") or obj.get("error_status")))]
        return []
    if kind == "assistant":
        found = []
        for block in _blocks(obj.get("message")):
            if block.get("type") == "text" and str(block.get("text", "")).strip():
                found.append(event(SAY, block["text"], 1200))
            elif block.get("type") == "tool_use":
                found.append(event(TOOL, _tool(block.get("name"), block.get("input")), 300))
        return found
    if kind == "user":
        return [event(ERROR if block.get("is_error") else RESULT, _flat(block.get("content")) or "(no output)")
                for block in _blocks(obj.get("message")) if block.get("type") == "tool_result"]
    if kind == "result":
        facts = []
        if obj.get("num_turns") is not None:
            facts.append("%s turns" % obj["num_turns"])
        if isinstance(obj.get("duration_ms"), (int, float)):
            facts.append("%.0f s" % (obj["duration_ms"] / 1000))
        text = ("failed" if obj.get("is_error") else "finished") + (" · " + ", ".join(facts) if facts else "")
        return [event(ERROR if obj.get("is_error") else DONE, text)]
    return []


def _codex(obj, state):
    kind = obj["type"]
    item = obj["item"] if isinstance(obj.get("item"), dict) else {}
    what, ident = item.get("type") or item.get("item_type"), item.get("id")
    if kind == "thread.started":
        return [event(NOTE, "codex started")]
    if kind == "turn.completed":
        usage = obj.get("usage") if isinstance(obj.get("usage"), dict) else {}
        used = ", %s tokens in, %s out" % (usage.get("input_tokens"), usage.get("output_tokens")) if usage else ""
        return [event(DONE, "turn finished" + used)]
    if kind == "turn.failed":
        error = obj.get("error")
        return [event(ERROR, error.get("message") if isinstance(error, dict) else error or "turn failed")]
    if kind == "error":
        message = str(obj.get("message") or "")
        return [event(NOTE if message.startswith("Reconnecting") else ERROR, message)]
    if kind in ("item.started", "item.updated") and what == "command_execution":
        if ident in state:
            return []
        state[ident] = True
        return [event(TOOL, "$ " + clip(str(item.get("command") or "").split("\n")[0], 280), 300)]
    if kind != "item.completed":
        return []
    if what in ("agent_message", "assistant_message"):
        return [event(SAY, item.get("text") or "", 1200)] if str(item.get("text") or "").strip() else []
    if what == "command_execution":
        found = []
        if ident not in state:
            found.append(event(TOOL, "$ " + clip(str(item.get("command") or "").split("\n")[0], 280), 300))
        output = str(item.get("aggregated_output") or "").strip()
        found.append(event(RESULT if item.get("exit_code") in (0, None) else ERROR,
                           "exit %s%s" % (item.get("exit_code"), ": " + output[-300:] if output else "")))
        return found
    if what == "file_change":
        paths = [str(change.get("path")) for change in item.get("changes") or [] if isinstance(change, dict)]
        return [event(TOOL, "edit " + ", ".join(path[len("/work/"):] if path.startswith("/work/") else path
                                                 for path in paths))]
    if what == "mcp_tool_call":
        return [event(TOOL, "%s.%s" % (item.get("server"), item.get("tool")))]
    if what == "web_search":
        return [event(TOOL, "search " + str(item.get("query") or ""))]
    if what == "error":
        return [event(ERROR, item.get("message") or "error")]
    return []


def normalize(line, state=None):
    """The events for one line of agent output: a list of {"k": kind, "x": text}. Never raises."""
    state = state if state is not None else {}
    line = line.strip()
    if not line:
        return []
    try:
        obj = json.loads(line) if line.startswith("{") else None
    except ValueError:
        obj = None
    if not isinstance(obj, dict):
        return [event(RAW, line, 300)]            # a warning or log line: shown as it is
    try:
        if obj.get("type") in ("system", "assistant", "user", "result", "stream_event"):
            return _claude(obj)
        return _codex(obj, state) if isinstance(obj.get("type"), str) else []
    except (KeyError, TypeError, AttributeError, ValueError):
        return []


def note(path, text, limit=4000):
    """Add a note to a live file, such as why Loopn refused what the agent gave. Never raises."""
    try:
        log = LiveLog(path)
    except OSError:
        return
    log._put(event(NOTE, text, limit))
    log.close()


class LiveLog:
    """Receives raw output as it arrives and appends the normalized events to a file."""

    def __init__(self, path, label=None):
        path = Path(path)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.file = open(path, "ab")
        self.partial = b""
        self.state = {}
        self.count = self.size = 0
        self.full = False
        if label:
            self._put(event(NOTE, "%s started" % label))

    def write(self, chunk):
        self.partial += chunk
        *lines, self.partial = self.partial.split(b"\n")
        if len(self.partial) > MAX_LINE:
            lines.append(self.partial[:MAX_LINE])
            self.partial = b""
        for line in lines:
            self._line(line)

    def _line(self, raw):
        for found in normalize(raw.decode("utf-8", "replace"), self.state):
            self._put(found)

    def _put(self, found):
        if self.full:
            return
        if self.count >= MAX_EVENTS or self.size >= MAX_BYTES:
            found, self.full = event(NOTE, "output truncated"), True
        data = (json.dumps({"at": round(time.time(), 1), **found}, separators=(",", ":")) + "\n").encode()
        try:
            self.file.write(data)
            self.file.flush()
        except OSError:
            self.full = True
            return
        self.count += 1
        self.size += len(data)

    def close(self):
        try:
            if self.partial:
                self._line(self.partial)
                self.partial = b""
            self.file.close()
        except OSError:
            pass


def read(path, offset=0, limit=500):
    """What was appended to a live file since byte `offset`, as {"events", "next", "age", "reset", "more"}.

    Only complete lines are returned, and `next` is where to continue. An offset past the end means the
    file was replaced: reading starts over and `reset` says so. A file that does not exist yet reads as
    nothing. `age` is the seconds since the file last changed (None when there is no file), `more` says
    that another call would return more right away.
    """
    try:
        with open(path, "rb") as handle:
            info = os.fstat(handle.fileno())
            reset = not 0 <= offset <= info.st_size
            offset = 0 if reset else offset
            handle.seek(offset)
            data = handle.read(READ_BYTES)
    except OSError:
        return {"events": [], "next": offset, "age": None, "reset": False, "more": False}
    end = data.rfind(b"\n") + 1
    if end == 0 and len(data) == READ_BYTES:
        end = len(data)                    # one line longer than the window can never complete: skip it
    found, position = [], 0
    while position < end and len(found) < limit:
        stop = data.find(b"\n", position, end)
        stop = end if stop < 0 else stop
        raw, position = data[position:stop], min(stop + 1, end)
        try:
            value = json.loads(raw)
        except ValueError:
            continue
        if isinstance(value, dict) and isinstance(value.get("k"), str):
            found.append({"at": value.get("at"), "k": value["k"], "x": str(value.get("x", ""))})
    return {"events": found, "next": offset + position, "age": round(max(0.0, time.time() - info.st_mtime), 1),
            "reset": reset, "more": position < end or len(data) == READ_BYTES}


def prune(directory, keep=KEEP_FILES):
    """Keep the newest `keep` live files; older ones are only history."""
    try:
        files = sorted((p for p in Path(directory).iterdir() if NAME.fullmatch(p.name)),
                       key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return
    for old in files[keep:]:
        try:
            old.unlink()
        except OSError:
            pass
