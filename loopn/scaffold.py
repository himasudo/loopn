"""`loopn init`: a loopn.toml for a repository that already exists, from what the checkout says about itself.

It reads files and runs `git config`, `git symbolic-ref` and `git rev-parse` in the checkout. It writes one file,
the configuration, and sends nothing anywhere. What it cannot tell it leaves out, or asks for, and says so:
`loopn doctor` then runs the result the way a real run would.

The parts that read someone else's files (a remote address, a workflow) never raise on odd input: what they cannot
read they report as not understood.
"""
from __future__ import annotations

import itertools
import json
import os
import re
import shutil
import subprocess
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from .adapters.codex import offered_models
from .store import InvalidPolicy, validate_policy


class Problem(Exception):
    """Something the person has to say, because the checkout does not."""


# ---- the remote -----------------------------------------------------------------------------------------------

_OWNER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
_REPO = re.compile(r"[A-Za-z0-9._-]{1,100}")
_SCP = re.compile(r"^(?:[A-Za-z0-9._-]+@)?github\.com:(?P<path>[^/].*)$")


def _repository(path):
    parts = path.strip("/").split("/")
    if len(parts) != 2:
        return None
    owner, repo = parts
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not _OWNER.fullmatch(owner) or not _REPO.fullmatch(repo) or repo in (".", ".."):
        return None
    return owner, repo


def parse_remote(url):
    """(owner, repo, https address) for a GitHub remote in any of its usual spellings, else None.

    Credentials written into the address are dropped: the configuration never holds a secret, and Loopn pushes over
    https with the token from the environment, whatever the checkout's own remote uses.
    """
    text = url.strip() if isinstance(url, str) else ""
    if not text:
        return None
    found = _SCP.match(text)
    if found:
        path = found.group("path")
    else:
        try:
            parts = urllib.parse.urlsplit(text)
            host = parts.hostname
        except ValueError:
            return None
        if parts.scheme not in ("https", "http", "ssh", "git") or host != "github.com":
            return None
        path = parts.path
    pair = _repository(path)
    if pair is None:
        return None
    return pair[0], pair[1], "https://github.com/%s/%s.git" % pair


def has_credentials(url):
    """Whether an http(s) address has a user name or password written into it."""
    try:
        parts = urllib.parse.urlsplit(url.strip())
        return parts.scheme in ("http", "https") and bool(parts.username or parts.password)
    except (ValueError, AttributeError):
        return False


def _git(root, *args):
    """The output of a read-only git command in the checkout, or None when it fails."""
    try:
        done = subprocess.run(["git", "-C", str(root), *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=30, env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_PAGER": "cat"})
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.decode("utf-8", "replace").strip() if done.returncode == 0 else None


def base_branch(root):
    """(branch, how it was found): what origin says is its default branch, else the branch checked out."""
    head = _git(root, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    if head and head.startswith("origin/") and not head[7:].startswith("-"):
        return head[7:], "origin/HEAD"
    current = _git(root, "symbolic-ref", "--quiet", "--short", "HEAD")
    if current and not current.startswith("-"):
        return current, "the checked-out branch"
    return "main", "a default: no origin/HEAD and no branch is checked out"


# ---- the tests --------------------------------------------------------------------------------------------------

_TEST_DIRS = ("tests", "test", "__tests__")


def _read(path, limit=200_000):
    try:
        with open(path, "rb") as handle:
            return handle.read(limit).decode("utf-8", "replace")
    except OSError:
        return None


def _has_python_tests(directory):
    try:
        for index, entry in enumerate(sorted(os.listdir(directory))):
            if index > 500:
                break
            if re.fullmatch(r"test_.*\.py|.*_test\.py", entry):
                return True
    except OSError:
        pass
    return False


def detect_tests(root):
    """(command, why) for how the repository says it is tested, or None.

    Only the top of the checkout is looked at, and only conventions that name a command: a Makefile's `test`
    target, a package.json `test` script, a pytest configuration, unittest files in tests/, go.mod, Cargo.toml. The
    command is a guess; `loopn doctor` runs it as the verifier does (in the sandbox, with no network).
    """
    root = Path(root)
    for name in ("Makefile", "makefile", "GNUmakefile"):
        text = _read(root / name)
        if text is not None and re.search(r"^test\s*:", text, re.M):
            return ["make", "test"], "%s has a test target" % name
    text = _read(root / "package.json")
    if text is not None:
        try:
            script = (json.loads(text).get("scripts") or {}).get("test")
        except (ValueError, AttributeError):
            script = None
        if isinstance(script, str) and script.strip() and "no test specified" not in script:
            return ["npm", "test", "--silent"], "package.json has a test script"
    for name, marker in (("pytest.ini", None), ("pyproject.toml", "[tool.pytest"), ("tox.ini", "[pytest]"),
                         ("setup.cfg", "[tool:pytest]")):
        text = _read(root / name)
        if text is not None and (marker is None or marker in text):
            return ["python3", "-m", "pytest", "-q"], "%s configures pytest" % name
    for directory in _TEST_DIRS:
        if _has_python_tests(root / directory):
            return ["python3", "-m", "unittest", "discover", "-s", directory, "-q"], "%s/ has Python test files" % directory
    if (root / "go.mod").is_file():
        return ["go", "test", "./..."], "go.mod"
    if (root / "Cargo.toml").is_file():
        return ["cargo", "test", "--quiet"], "Cargo.toml"
    return None


def detect_protected(root, test_command):
    """Paths the agent may not change. A `protected` list replaces the defaults, so they are repeated here."""
    root = Path(root)
    paths = [".github/**", ".gitmodules", ".gitattributes"]
    paths += [directory + "/**" for directory in _TEST_DIRS if (root / directory).is_dir()]
    paths += [name for name in ("conftest.py", "pytest.ini", "tox.ini") if (root / name).is_file()]
    if test_command[:2] == ["make", "test"]:
        paths += [name for name in ("Makefile", "makefile", "GNUmakefile") if (root / name).is_file()]
    return list(dict.fromkeys(paths))


# ---- the checks a merge waits for ---------------------------------------------------------------------------------

_KEY = re.compile(r"""^(?:"([^"]*)"|'([^']*)'|([A-Za-z0-9_.\-/]+))\s*:(?:\s+(.*))?$""")
_FLOW_LIST = re.compile(r"^\[(.*)\]$")
_MAX_COMBINATIONS = 50


def _strip_comment(line):
    quote, skip = None, False
    for index, char in enumerate(line):
        if skip:
            skip = False
        elif quote:
            if char == "\\" and quote == '"':
                skip = True
            elif char == quote:
                quote = None
        elif char in "\"'":
            quote = char
        elif char == "#" and (index == 0 or line[index - 1] in " \t"):
            return line[:index]
    return line


def _lines(text):
    """[(indent, text)] for the lines that hold something, comments removed; None for tabs in the indentation."""
    rows = []
    for raw in text.splitlines():
        if "\t" in raw[:len(raw) - len(raw.lstrip())]:
            return None
        line = _strip_comment(raw).rstrip()
        stripped = line.lstrip(" ")
        if stripped and stripped not in ("---", "..."):
            rows.append((len(line) - len(stripped), stripped))
    return rows


def _key(content):
    """(key, value) for a `key: value` line, else None."""
    found = _KEY.match(content)
    if not found:
        return None
    key = found.group(1) if found.group(1) is not None else found.group(2) if found.group(2) is not None else found.group(3)
    return key, (found.group(4) or "").strip()


def _scalar(value):
    """(text, was it quoted). The text is None for a quoted value with an escape that is not understood."""
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        inner = value[1:-1]
        if value[0] == "'":
            return inner.replace("''", "'"), True
        out, index = [], 0
        while index < len(inner):
            if inner[index] != "\\":
                out.append(inner[index])
            elif index + 1 < len(inner) and inner[index + 1] in '"\\/':
                index += 1
                out.append(inner[index])
            else:
                return None, True
            index += 1
        return "".join(out), True
    return value, False


def _flow_items(inner):
    """The items of `a, "b, c", 'd'`, split at the commas outside quotes."""
    items, current, quote = [], "", None
    for char in inner:
        if quote:
            current += char
            if char == quote:
                quote = None
        elif char in "\"'":
            quote = char
            current += char
        elif char == ",":
            items.append(current)
            current = ""
        else:
            current += char
    if current.strip():
        items.append(current)
    return [item.strip() for item in items]


_YAML_WORDS = {"yes", "no", "on", "off", "y", "n", "null", "~", "true", "false"}


def _matrix_value(text):
    """The text GitHub shows for one matrix value, or None when that cannot be told from the file: an expression, a
    mapping, or a plain value YAML reads as something other than text (3.10 is the number 3.1; 3.0 is shown as 3;
    `on` and `no` are booleans; 010 is an octal number)."""
    value, quoted = _scalar(text)
    if not value or "${{" in value or value[0] in "{[&*!|>%@`" or ": " in value:
        return None
    if quoted or value in ("true", "false"):
        return value
    if value.lower() in _YAML_WORDS:
        return None
    if re.fullmatch(r"-?(0|[1-9]\d*)", value):
        return value
    if re.fullmatch(r"-?(0|[1-9]\d*)\.\d+", value):
        return value if repr(float(value)) == value and not value.endswith(".0") else None
    if re.fullmatch(r"[-+.]?\d.*|[-+]?\.(inf|nan)", value, re.I):
        return None                                                    # some other number, or version-like text
    return value if re.fullmatch(r"[A-Za-z0-9_.\-+/@]+", value) else None


def _matrix(lines):
    """([values of each dimension], None) or (None, why not) for the lines under `matrix:`."""
    if not lines:
        return None, "its matrix is empty"
    indent = lines[0][0]
    dimensions, index = [], 0
    while index < len(lines):
        depth, content = lines[index]
        if depth != indent:
            return None, "its matrix is laid out in a way that is not understood"
        pair = _key(content)
        if pair is None:
            return None, "its matrix is laid out in a way that is not understood"
        key, inline = pair
        if key in ("include", "exclude"):
            return None, "its matrix has `%s`" % key
        index += 1
        raw = []
        if inline:
            flow = _FLOW_LIST.match(inline)
            if not flow:
                return None, "its matrix has a value that is not a list"
            raw = _flow_items(flow.group(1))
        else:
            while index < len(lines):
                depth, item = lines[index]
                if depth < indent or (depth == indent and not item.startswith("- ")):
                    break                                       # the next dimension
                if not item.startswith("- "):
                    return None, "its matrix is laid out in a way that is not understood"
                raw.append(item[2:].strip())
                index += 1
        values = [_matrix_value(item) for item in raw]
        if not values or None in values:
            return None, "a matrix value of %s cannot be told as GitHub shows it" % key
        dimensions.append(values)
    return dimensions, None


@dataclass
class Job:
    id: str
    name: str | None = None
    why_not: str | None = None
    dimensions: list = field(default_factory=list)

    def check_names(self):
        base = self.name or self.id
        if not self.dimensions:
            return [base]
        return ["%s (%s)" % (base, ", ".join(values)) for values in itertools.product(*self.dimensions)]


def _job(job_id, inline, body):
    job = Job(job_id)
    if inline:
        job.why_not = "it is written in a way that is not understood"
        return job
    if not body:
        job.why_not = "it has no steps that can be read"
        return job
    indent = body[0][0]
    keys = [(i, _key(content)) for i, (depth, content) in enumerate(body) if depth == indent]
    for position, (index, pair) in enumerate(keys):
        if pair is None:
            continue
        key, value = pair
        end = keys[position + 1][0] if position + 1 < len(keys) else len(body)
        if key == "name":
            literal, quoted = _scalar(value)
            if not literal or "${{" in literal or (not quoted and literal[0] in "|>&*!"):
                job.why_not = "its name is not plain text (an expression, or an escape that is not understood), so the check's name cannot be told"
            else:
                job.name = literal
        elif key == "uses":
            job.why_not = "it calls a reusable workflow, whose checks are named after it"
        elif key == "if":
            job.why_not = "it has a condition (`if`), and a job that is skipped counts as a failure"
        elif key == "strategy":
            inner = body[index + 1:end]
            for offset, (depth, content) in enumerate(inner):
                pair = _key(content)
                if pair and pair[0] == "matrix":
                    if pair[1]:
                        job.why_not = "its matrix is written inline or as an expression"
                    else:
                        taken = []
                        for line in inner[offset + 1:]:
                            if line[0] <= depth:
                                break
                            taken.append(line)
                        dimensions, reason = _matrix(taken)
                        job.dimensions = dimensions or []
                        if reason:
                            job.why_not = reason
                    break
    if job.why_not is None and len(list(itertools.islice(itertools.product(*job.dimensions), _MAX_COMBINATIONS + 1))) > _MAX_COMBINATIONS:
        job.why_not = "its matrix has more than %d combinations" % _MAX_COMBINATIONS
    return job


def read_workflow(text):
    """(runs on pull requests, whether it filters by path, jobs), or None when the file is not understood."""
    lines = _lines(text if isinstance(text, str) else "")
    if not lines:
        return None
    sections, current = {}, None
    for depth, content in lines:
        pair = _key(content) if depth == 0 else None
        if pair is not None:
            current = sections.setdefault(pair[0], [pair[1], []])
        elif current is not None:
            current[1].append((depth, content))
    if "on" not in sections or "jobs" not in sections:
        return None
    on_text = " ".join([sections["on"][0]] + [content for _, content in sections["on"][1]])
    runs_on_pull_request = bool(re.search(r"(?<![\w-])pull_request(?![\w-])", on_text))
    filters_paths = bool(re.search(r"(?<![\w-])paths(?:-ignore)?\s*:", on_text))
    rows = sections["jobs"][1]
    jobs = []
    if rows:
        indent = rows[0][0]
        starts = [i for i, (depth, content) in enumerate(rows) if depth == indent and _key(content)]
        for position, start in enumerate(starts):
            end = starts[position + 1] if position + 1 < len(starts) else len(rows)
            key, inline = _key(rows[start][1])
            jobs.append(_job(key, inline, [row for row in rows[start + 1:end] if row[0] > indent]))
    return runs_on_pull_request, filters_paths, jobs


def detect_checks(root):
    """([check names], [what was left out and why]) from the workflows that run on pull requests.

    A pull request is merged when every name in `required_checks` has passed on its head commit, so a name that no
    workflow reports leaves it waiting, and a job that is skipped counts as a failure. A job whose name cannot be
    told from the file is left out and listed; `loopn doctor` compares the result with what the base commit reports.
    """
    folder = Path(root) / ".github" / "workflows"
    names, notes = [], []
    try:
        files = sorted(entry for entry in os.listdir(folder) if entry.endswith((".yml", ".yaml")))[:50]
    except OSError:
        return names, ["there is no .github/workflows directory, so no checks can be listed"]
    for entry in files:
        path = folder / entry
        text = None if path.is_symlink() else _read(path)
        parsed = read_workflow(text) if text is not None else None
        if parsed is None:
            notes.append("%s: not understood, so none of its checks are listed" % entry)
            continue
        on_pull_request, filters_paths, jobs = parsed
        if not on_pull_request:
            notes.append("%s: does not run on pull requests, so a pull request never has its checks" % entry)
            continue
        for job in jobs:
            if job.why_not:
                notes.append("%s: job %s is left out because %s" % (entry, job.id, job.why_not))
            else:
                names += job.check_names()
        if filters_paths:
            notes.append("%s: runs only for some paths, so a pull request that changes none of them has no such "
                         "check and a merge would wait for it" % entry)
    return list(dict.fromkeys(names)), notes


# ---- the configuration --------------------------------------------------------------------------------------------

_ESCAPES = {"\\": "\\\\", '"': '\\"', "\b": "\\b", "\t": "\\t", "\n": "\\n", "\f": "\\f", "\r": "\\r"}


def toml_string(text):
    """A TOML basic string: backslash, quote and control characters escaped, everything else as it is."""
    out = []
    for char in text:
        if char in _ESCAPES:
            out.append(_ESCAPES[char])
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            out.append("\\u%04x" % ord(char))
        else:
            out.append(char)
    return '"%s"' % "".join(out)


def toml_list(items):
    return "[%s]" % ", ".join(toml_string(item) for item in items)


AGENTS = ("claude", "codex")
LEVELS = ("autonomous", "assisted", "supervised")
# With --tiered each CLI gets two agents on the same login: a strong model that plans, and an efficient one that
# implements tasks and writes the hidden acceptance tests. Change the models to any your subscription offers
# (`/model` in either CLI lists them).
TIERS = {
    "claude": ({"model": "opus", "effort": "high"}, {"model": "sonnet"}),
    "codex": ({"effort": "high"}, {"effort": "medium"}),
}
# Which Codex models suit each tier, strongest first. A ChatGPT plan offers only some of them (Plus has no
# gpt-6-astra or gpt-6.1-sol), so the first one Codex lists for this login is chosen; with no list, the CLI's default.
CODEX_MODELS = {
    "plan": ("gpt-6-astra", "gpt-6.1-sol", "gpt-6-sol", "gpt-5.6-terra", "gpt-6-luna", "gpt-5.6-luna"),
    "work": ("gpt-6.1-sol", "gpt-6-sol", "gpt-6-luna", "gpt-5.6-terra", "gpt-5.6-luna"),
}


def codex_tiers(offered):
    """The plan and work tables for Codex, with the best model of each tier that `offered` holds."""
    plan, work = ({**table} for table in TIERS["codex"])
    for table, job in ((plan, "plan"), (work, "work")):
        model = next((name for name in CODEX_MODELS[job] if name in offered), None)
        if model:
            table["model"] = model
    return plan, work


@dataclass
class Findings:
    root: Path
    repository: str
    remote: str
    remote_how: str
    base: str
    base_how: str
    test_command: list
    test_how: str
    protected: list
    checks: list
    checks_how: str
    notes: list = field(default_factory=list)
    author: str = "Loopn"


def inspect(path, repository=None, base=None, test_command=None, checks=None):
    """What the checkout says. Raises Problem when something it cannot say is needed."""
    root = Path(path)
    if not root.is_dir():
        raise Problem("%s is not a directory" % path)
    top = _git(root, "rev-parse", "--show-toplevel")
    if not top:
        raise Problem("%s is not inside a Git checkout" % path)
    root = Path(top)
    notes = []
    url = _git(root, "config", "--get", "remote.origin.url")
    if repository:
        pair = _repository(repository) if isinstance(repository, str) else None
        if pair is None:
            raise Problem("--repository must look like OWNER/REPO")
        repo_name, remote, how = "%s/%s" % pair, "https://github.com/%s/%s.git" % pair, "--repository"
    else:
        if not url:
            raise Problem("the checkout has no remote named origin; give the repository with --repository OWNER/REPO")
        parsed = parse_remote(url)
        if parsed is None:
            raise Problem("origin is not a GitHub address that Loopn can use (%s); give the repository with "
                          "--repository OWNER/REPO" % _without_credentials(url))
        repo_name, remote, how = "%s/%s" % parsed[:2], parsed[2], "origin"
        if has_credentials(url):
            notes.append("origin has a user name or password in its address; it was not copied")
    branch, branch_how = (base, "--base") if base else base_branch(root)
    if test_command:
        command, test_how = list(test_command), "--test-command"
    else:
        found = detect_tests(root)
        if found is None:
            raise Problem("could not tell how this repository is tested; give the command with --test-command, "
                          "for example --test-command \"python3 -m unittest discover -q\"")
        command, test_how = found
    if checks is not None:
        required, checks_how = list(checks), "--required-check"
    else:
        required, check_notes = detect_checks(root)
        checks_how = ".github/workflows" if required else "none found"
        notes += check_notes
    return Findings(root, repo_name, remote, how, branch, branch_how, command, test_how,
                    detect_protected(root, command), required, checks_how, notes)


def _without_credentials(url):
    return re.sub(r"//[^/@]*@", "//", url)[:120]


def build(findings, agents=("claude",), autonomy="autonomous", hidden_tests=True, parallel=1, author=None, tiered=False,
          codex_offered=None):
    """The configuration as a dict, checked by the same rules `loopn project add` applies to the policy.

    `codex_offered` is the list of models Codex has for this login; None reads it from ~/.codex.
    """
    if not agents or any(agent not in AGENTS for agent in agents) or len(set(agents)) != len(agents):
        raise Problem("--agent must be claude or codex, each at most once")
    if autonomy not in LEVELS:
        raise Problem("--autonomy must be one of %s" % ", ".join(LEVELS))
    if type(parallel) is not int or not 1 <= parallel <= 8:
        raise Problem("--parallel must be a whole number from 1 to 8")
    policy = {
        "remote": findings.remote, "base": findings.base, "test_command": findings.test_command,
        "protected": findings.protected, "required_checks": findings.checks,
        "author": {"name": (author or findings.author).strip(), "email": ""},
        "autonomy": {"level": autonomy, "paths": ["**"], "max_tasks": 3, "max_attempts": 2},
        "acceptance": {"hidden_tests": bool(hidden_tests)},
    }
    try:
        validate_policy(policy)
    except InvalidPolicy as exc:
        hint = " (set it with --author)" if "author" in str(exc) else ""
        raise Problem("the configuration would not be accepted: %s%s" % (exc, hint)) from None
    tables, planners, workers = {}, [], []
    for agent in agents:
        found = shutil.which("claude") if agent == "claude" else None
        binary = {"binary": found} if found else {}
        if not tiered:
            tables[agent] = binary
            planners.append(agent)
            workers.append(agent)
            continue
        if agent == "codex":
            plan, work = codex_tiers(offered_models(os.environ.get("CODEX_HOME") or "~/.codex")
                                     if codex_offered is None else codex_offered)
        else:
            plan, work = TIERS[agent]
        tables[agent + "-plan"] = {"kind": agent, **plan, **binary}
        tables[agent + "-work"] = {"kind": agent, **work, **binary}
        planners.append(agent + "-plan")
        workers.append(agent + "-work")
    return {"parallel": parallel, "project": {"name": findings.repository.split("/")[1], "repository": findings.repository},
            "policy": policy, "agents": tables, "agent_order": workers, "planners": planners, "testers": workers,
            "tiered": bool(tiered)}


def render(config):
    """The text of the configuration file, with a comment where a value is a choice the person should look at."""
    policy, autonomy = config["policy"], config["policy"]["autonomy"]
    out = ["# Written by `loopn init`. Run `loopn doctor` before the first goal.", ""]
    if config["parallel"] != 1:
        out += ["parallel = %d" % config["parallel"], ""]
    out += ["[project]", "name = " + toml_string(config["project"]["name"]),
            "repository = " + toml_string(config["project"]["repository"]), "",
            "[policy]", "remote = " + toml_string(policy["remote"]), "base = " + toml_string(policy["base"]),
            "# Run in the sandbox: only /usr is visible there, and there is no network.",
            "test_command = " + toml_list(policy["test_command"]),
            "# Replaces the default list, so the defaults are repeated. Add what decides how the tests run.",
            "protected = " + toml_list(policy["protected"]),
            "# The checks a merge waits for. Empty means a pull request is merged as soon as it is opened.",
            "required_checks = " + toml_list(policy["required_checks"]), "",
            "[policy.author]", "name = " + toml_string(policy["author"]["name"]), 'email = ""', "",
            "[policy.autonomy]",
            '# "autonomous": Loopn approves plans inside the limits below and merges; "assisted": you approve plans;',
            '# "supervised": you approve plans and merges.',
            "level = " + toml_string(autonomy["level"]),
            '# A plan may only change these paths; narrow them, for example ["src/**"].',
            "paths = " + toml_list(autonomy["paths"]),
            "max_tasks = %d" % autonomy["max_tasks"], "max_attempts = %d" % autonomy["max_attempts"], "",
            "[policy.acceptance]", "hidden_tests = %s" % ("true" if policy["acceptance"]["hidden_tests"] else "false"), ""]
    if config.get("tiered"):
        out += ["# Two agents per CLI, on the same login (so they share its quota and its cooldowns): one plans on a",
                "# strong model, one implements and writes the hidden tests on an efficient one. Any model your",
                "# subscription offers works here; `/model` in either CLI lists them.", ""]
    for name, table in config["agents"].items():
        out.append("[agents.%s]" % name)
        out += ["%s = %s" % (key, toml_string(value)) for key, value in table.items()]
        out.append("")
    order = toml_list(config["agent_order"])
    planners = toml_list(config.get("planners", config["agent_order"]))
    testers = toml_list(config.get("testers", config["agent_order"]))
    out += ["[routing]", "# Who implements a task, in order; a retry goes to one that has not failed it yet.", "order = " + order, "",
            "[planner]", "agents = " + planners, "", "[tester]", "# A tester other than the task's implementer is preferred.",
            "agents = " + testers, ""]
    return "\n".join(out)


def _model(table):
    return " ".join(filter(None, [table.get("model") or "default model", table.get("effort")]))


def describe(findings, config, written):
    """Lines saying what was written and where each value came from, and what to do next."""
    policy = config["policy"]
    rows = [("repository", findings.repository, findings.remote_how),
            ("remote", findings.remote, ""),
            ("base branch", findings.base, findings.base_how),
            ("test command", " ".join(findings.test_command), findings.test_how),
            ("protected", ", ".join(policy["protected"]), ""),
            ("required checks", ", ".join(policy["required_checks"]) or "none", findings.checks_how),
            *([("planners", ", ".join("%s (%s)" % (name, _model(config["agents"][name])) for name in config["planners"]), ""),
               ("workers", ", ".join("%s (%s)" % (name, _model(config["agents"][name])) for name in config["agent_order"]), "")]
              if config.get("tiered") else [("agents", ", ".join(config["agent_order"]), "")]),
            *[("  claude", table.get("binary") or "not found on PATH; the default location is used", "")
              for name, table in config["agents"].items() if table.get("kind", name) == "claude"][:1],
            ("author", policy["author"]["name"], "no email"),
            ("autonomy", "%s, plans of up to %d tasks inside %s, %d attempts per task" % (
                policy["autonomy"]["level"], policy["autonomy"]["max_tasks"], ", ".join(policy["autonomy"]["paths"]),
                policy["autonomy"]["max_attempts"]), ""),
            ("hidden tests", "on" if policy["acceptance"]["hidden_tests"] else "off", "")]
    out = ["wrote %s" % written]
    out += ["  %-16s %s%s" % (label, value, "  (%s)" % how if how else "") for label, value, how in rows]
    if not policy["required_checks"]:
        out += ["", "no checks are required, so a pull request would be merged as soon as it is opened; name the "
                    "ones that must pass in required_checks"]
    if findings.notes:
        out += [""] + ["note: " + note for note in findings.notes]
    return out
