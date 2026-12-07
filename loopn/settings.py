"""The settings the dashboard may change in loopn.toml, and how a running controller takes them up.

The page can change a short list of things: each agent's model and effort, who plans, implements and writes
the tests, the autonomy level, and where notifications go. Nothing on that list can make Loopn run a program
it was not already running, or reach a host the owner did not name; the binaries, the login directories, the
test command and the rest of the policy are changed in the file.

An edit rewrites only the lines it changes, so comments and layout stay. The new text is read back before it
is written, and it is written only if it says what was asked and nothing else changed. A controller that is
running notices the change and applies the models, efforts and routing at once; the autonomy level is applied
to the project the way `loopn project add` does it, when the page changes it.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import tempfile
import tomllib

from .adapters.claude import check_effort
from .adapters.codex import offered_models
from .store import LEVELS

MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/\[\]-]{0,79}")
NTFY = re.compile(r"https://[A-Za-z0-9.-]+(:\d{1,5})?/[A-Za-z0-9_-]{1,64}")
CLAUDE_MODELS = ("opus", "sonnet", "haiku")
EFFORTS = {"claude": ("low", "medium", "high", "xhigh", "max"), "codex": ("minimal", "low", "medium", "high", "xhigh")}
LISTS = {("routing", "order"), ("planner", "agents"), ("tester", "agents")}


class Refused(ValueError):
    """The edit was not made. The message says why, in words for the owner."""


def stamp(path):
    """Something that changes when the file does."""
    try:
        info = os.stat(path)
    except OSError:
        return None
    return (info.st_mtime_ns, info.st_size, info.st_ino)


# ---- what the page shows ---------------------------------------------------------------------------------------

def view(config):
    """The editable settings, with the choices the page offers for each."""
    from .cli import agent_account, agent_tables
    tables = agent_tables(config)
    agents = []
    for name, table in tables.items():
        kind = table.get("kind", name)
        model = table.get("model")
        if kind == "claude":
            models = list(CLAUDE_MODELS)
        elif kind == "codex":
            models = offered_models(os.environ.get("CODEX_HOME") or table.get("config_dir", "~/.codex"))
        else:
            models = []
        if model and model not in models:
            models.insert(0, model)
        agents.append({"name": name, "kind": kind, "model": model, "effort": table.get("effort"),
                       "account": agent_account(name, table), "models": models,
                       "efforts": list(EFFORTS.get(kind, ()))})
    routing = config.get("routing", {})

    def team(section):
        table = config.get(section)
        if table is None or table.get("kind", "agent") == "mock":
            return None                         # scripted: nothing to choose
        if "agents" in table:
            return list(table["agents"])
        kind = table.get("kind", "agent")
        return [kind] if kind in tables else list(routing.get("order") or tables)

    notify = config.get("notify", {})
    return {
        "file": str(config.get("path") or ""),
        "agents": agents,
        "routing": {"order": list(routing.get("order") or tables), "planners": team("planner"), "testers": team("tester")},
        "autonomy": config.get("policy", {}).get("autonomy", {}).get("level", "autonomous"),
        "notify": {"desktop": notify.get("desktop", True) is not False, "ntfy": notify.get("ntfy") or "",
                   "desktop_available": shutil.which("notify-send") is not None},
    }


# ---- checking a change ---------------------------------------------------------------------------------------------

def check(config, path, value):
    """The value to write for one change (None removes the key), or Refused. `path` is a list of names."""
    from .cli import agent_tables
    tables = agent_tables(config)
    path = tuple(path)
    if len(path) == 3 and path[0] == "agents" and path[2] in ("model", "effort"):
        name, key = path[1], path[2]
        if name not in tables:
            raise Refused("there is no agent named %s" % name)
        if value in (None, ""):
            return None
        if not isinstance(value, str):
            raise Refused("%s must be text" % key)
        if key == "model":
            if not MODEL.fullmatch(value):
                raise Refused("%r is not a model name" % value[:40])
            return value
        try:
            return check_effort(value)
        except ValueError as exc:
            raise Refused(str(exc)) from None
    if path in LISTS:
        section = config.get(path[0])
        if path[0] != "routing" and (section is None or section.get("kind", "agent") == "mock"):
            raise Refused("the [%s] table is scripted; change it in the file" % path[0])
        if not isinstance(value, list) or not value or not all(isinstance(name, str) for name in value):
            raise Refused("give at least one agent")
        unknown = [name for name in value if name not in tables]
        if unknown:
            raise Refused("unknown agent: %s" % ", ".join(unknown))
        if len(set(value)) != len(value):
            raise Refused("an agent is listed twice")
        return list(value)
    if path == ("policy", "autonomy", "level"):
        if value not in LEVELS:
            raise Refused("the autonomy level is one of %s" % ", ".join(LEVELS))
        return value
    if path == ("notify", "desktop"):
        if not isinstance(value, bool):
            raise Refused("desktop is on or off")
        return value
    if path == ("notify", "ntfy"):
        if value in (None, ""):
            return None
        if not isinstance(value, str) or not NTFY.fullmatch(value.strip()):
            raise Refused("give an ntfy topic address such as https://ntfy.sh/a-long-random-name")
        return value.strip()
    raise Refused("%s cannot be changed from the dashboard" % ".".join(path))


# ---- rewriting the file -------------------------------------------------------------------------------------------

_HEADER = re.compile(r"^\s*\[(?!\[)\s*(.+?)\s*\]\s*(?:#.*)?$")
_ANY_HEADER = re.compile(r"^\s*\[")
_KEY = re.compile(r"^\s*(?:\"([^\"]*)\"|([A-Za-z0-9_-]+))\s*=")
_BARE = re.compile(r"[A-Za-z0-9_-]+")


def _parts(name):
    """The names in a table header such as agents."claude plan" -> ["agents", "claude plan"]."""
    parts, buf, quoted = [], "", False
    for char in name:
        if char == '"':
            quoted = not quoted
        elif char == "." and not quoted:
            parts.append(buf.strip())
            buf = ""
        else:
            buf += char
    parts.append(buf.strip())
    return parts


def _header(table):
    return "[%s]" % ".".join(part if _BARE.fullmatch(part) else '"%s"' % part.replace('"', '\\"') for part in table)


def toml_value(value):
    """`value` written as TOML: text, a list of text, true or false."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        out = ['"']
        for char in value:
            if char in '"\\':
                out.append("\\" + char)
            elif ord(char) < 0x20 or ord(char) == 0x7f:
                out.append("\\u%04x" % ord(char))
            else:
                out.append(char)
        return "".join(out) + '"'
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(item) for item in value) + "]"
    raise TypeError("cannot write %r" % (value,))


def _value_end(lines, start):
    """The index of the last line of the value that starts on line `start` (an array may run over several)."""
    depth, quote = 0, None
    for index in range(start, len(lines)):
        line = lines[index]
        text = line.split("=", 1)[1] if index == start else line
        escaped = False
        for char in text:
            if quote:
                if escaped:
                    escaped = False
                elif char == "\\" and quote == '"':
                    escaped = True
                elif char == quote:
                    quote = None
            elif char in "\"'":
                quote = char
            elif char == "#":
                break
            elif char in "[{":
                depth += 1
            elif char in "]}":
                depth -= 1
        if depth <= 0:
            return index
    return len(lines) - 1


def set_key(text, table, key, value):
    """`text` with `key` in `[table]` set to `value` (None removes it). Comments and other lines are kept."""
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    start = end = None
    for index, line in enumerate(lines):
        match = _HEADER.match(line)
        if start is None:
            if match and _parts(match.group(1)) == list(table):
                start = index
        elif _ANY_HEADER.match(line):
            end = index
            break
    new = None if value is None else "%s = %s\n" % (key if _BARE.fullmatch(key) else toml_value(key), toml_value(value))
    if start is None:
        if new is None:
            return "".join(lines)
        tail = "" if not lines or lines[-1].strip() == "" else "\n"
        return "".join(lines) + tail + _header(table) + "\n" + new
    end = len(lines) if end is None else end
    for index in range(start + 1, end):
        match = _KEY.match(lines[index])
        if match and (match.group(1) or match.group(2)) == key:
            last = _value_end(lines, index)
            indent = lines[index][:len(lines[index]) - len(lines[index].lstrip())]
            lines[index:last + 1] = [] if new is None else [indent + new]
            return "".join(lines)
    if new is None:
        return "".join(lines)
    at = start + 1
    for index in range(start + 1, end):
        if lines[index].strip() and not lines[index].lstrip().startswith("#"):
            at = index + 1
    lines.insert(at, new)
    return "".join(lines)


def _without(data, path):
    """A copy of nested dicts `data` with the key at `path` taken out."""
    copy = dict(data)
    if len(path) == 1:
        copy.pop(path[0], None)
        return copy
    inner = copy.get(path[0])
    if isinstance(inner, dict):
        copy[path[0]] = _without(inner, path[1:])
        if not copy[path[0]] and path[0] not in data:
            copy.pop(path[0])
    return copy


def _get(data, path):
    for part in path:
        if not isinstance(data, dict) or part not in data:
            return None
        data = data[part]
    return data


def _prune(data):
    """Nested dicts without the empty tables an edit may leave or add."""
    return {key: _prune(value) if isinstance(value, dict) else value for key, value in data.items()
            if not (isinstance(value, dict) and not _prune(value))}


def edit(path, changes, config):
    """Apply `changes` ([(path, value), ...], checked with `check`) to the file at `path`, all or nothing."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
        before = tomllib.loads(text)
    except (OSError, ValueError) as exc:
        raise Refused("cannot read %s: %s" % (path.name, exc)) from None
    wanted = [(tuple(key), check(config, key, value)) for key, value in changes]
    for key, value in wanted:
        text = set_key(text, key[:-1], key[-1], value)
    try:
        after = tomllib.loads(text)
    except ValueError as exc:
        raise Refused("%s writes one of these settings in a form the dashboard cannot change (%s); edit the file "
                      "by hand" % (path.name, exc)) from None
    expected, seen = before, after
    for key, value in wanted:
        if _get(after, key) != value:
            raise Refused("%s writes %s in a form the dashboard cannot change; edit the file by hand"
                          % (path.name, ".".join(key)))
        expected, seen = _without(expected, key), _without(seen, key)
    if _prune(expected) != _prune(seen):
        raise Refused("the edit would have changed more than was asked; %s was left as it was" % path.name)
    _write(path, text)
    return after


def _write(path, text):
    """Replace the file in one step, with the same permissions, keeping the old one as <name>.bak."""
    mode = os.stat(path).st_mode & 0o777
    fd, temp = tempfile.mkstemp(prefix="." + path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp, mode)
        shutil.copy2(path, path.with_name(path.name + ".bak"))
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except FileNotFoundError:
            pass
        raise


# ---- applying the file to a running controller -------------------------------------------------------------------

HOT = ("model", "effort")


def hot_apply(old, new, pipeline):
    """Apply what changed between configurations `old` and `new` to a running pipeline. Returns lines to show.

    Each agent's model and effort and the three teams change at once. Anything else in the agents and routing
    tables waits for a restart, and the lines say so."""
    from .cli import agent_tables
    said, restart = [], []
    old_tables, tables = agent_tables(old), agent_tables(new)
    adapters, fleet = pipeline.adapters, pipeline.fleet
    if set(tables) != set(old_tables):
        restart.append("agents were added or removed")
    for name in set(tables) & set(old_tables) & set(adapters):
        table, before = tables[name], old_tables[name]
        rest = {key: value for key, value in table.items() if key not in HOT}
        if rest != {key: value for key, value in before.items() if key not in HOT}:
            restart.append("the settings of %s other than its model and effort changed" % name)
        adapter = adapters[name]
        if not hasattr(adapter, "model"):
            continue
        model, effort = table.get("model"), check_effort(table.get("effort"))
        if (model, effort) != (adapter.model, adapter.effort):
            adapter.model, adapter.effort = model, effort
            said.append("%s now uses %s%s" % (name, model or "its CLI's default model",
                                               " at %s effort" % effort if effort else ""))
    routing = new.get("routing", {})
    for key in ("repair", "strategy", "min_judged", "window", "independent_tests", "quota_cooldown_seconds",
                "auth_cooldown_seconds"):
        if routing.get(key) != old.get("routing", {}).get(key):
            restart.append("routing.%s changed" % key)
    for section in ("planner", "tester"):
        kind = lambda config: config.get(section, {}).get("kind", "agent") if section in config else None
        if kind(new) != kind(old) or (kind(new) == "mock" and new.get(section) != old.get(section)):
            restart.append("the [%s] table changed" % section)
    if fleet is not None and not restart:
        order = list(routing.get("order") or adapters)

        def team(section):
            table = new.get(section)
            if table is None or table.get("kind", "agent") == "mock":
                return None
            if "agents" in table:
                return list(table["agents"])
            return [table["kind"]] if table.get("kind") in adapters else None

        planners, testers = team("planner") or order, team("tester") or order
        if (order, planners, testers) != (fleet.order, fleet.planners, fleet.testers):
            fleet.reconfigure(order=order, planners=planners, testers=testers)
            said.append("implementers: %s; planners: %s; testers: %s" % (", ".join(order), ", ".join(planners),
                                                                          ", ".join(testers)))
    for name in ("serve", "sandbox", "github", "parallel", "poll_seconds", "home", "limits"):
        if new.get(name) != old.get(name):
            restart.append("[%s] changed" % name if isinstance(new.get(name, old.get(name)), dict) else "%s changed" % name)
    if restart:
        said.append("restart Loopn to apply the rest: " + "; ".join(dict.fromkeys(restart)))
    return said
