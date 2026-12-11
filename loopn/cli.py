"""Command line entry: python3 -m loopn.cli --config loopn.toml <command>."""
from __future__ import annotations

import argparse
import getpass
import json
import os
from pathlib import Path
import secrets
import shlex
import shutil
import signal
import sys
import tempfile
import threading
import time
import tomllib
import unicodedata

from .adapters import MockAdapter
from .adapters.claude import ClaudeAdapter
from .adapters.codex import CodexAdapter
from .agents import WINDOW, Fleet, shared_down
from .github import GitHub, TokenRefused
from .logins import DEFAULT_LOGINS
from .gitio import Repo
from .pipeline import MAX_PARALLEL, Pipeline
from .planner import MockPlanner
from .sandbox import BwrapRunner, PlainRunner, SandboxUnavailable
from .store import (RATE_LIMIT_NOTE, ApprovalLost, Conflict, InvalidPolicy, Store, acceptance_settings, fingerprint, same_policy,
                    validate_policy)
from .tester import MockTester


def load_config(path):
    try:
        with open(path, "rb") as handle:
            config = tomllib.load(handle)
    except FileNotFoundError:
        raise SystemExit("no configuration at %s (give one with --config)" % path) from None
    except tomllib.TOMLDecodeError as exc:
        raise SystemExit("%s is not valid TOML: %s" % (path, exc)) from None
    for section in ("project", "policy"):
        if not isinstance(config.get(section), dict):
            raise SystemExit("config needs a [%s] table" % section)
    base = Path(path).resolve().parent
    config["home"] = Path(os.environ.get("LOOPN_HOME") or base / config.get("home", ".loopn"))
    config["base_dir"] = base
    config["path"] = Path(path).resolve()
    return config


def limit_seconds(config):
    """How often each login's limits are read while the controller runs (`[limits] refresh_minutes`); 0 is never."""
    minutes = config.get("limits", {}).get("refresh_minutes", 10)
    if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or minutes < 0:
        raise SystemExit("limits.refresh_minutes must be a number of minutes, 0 or more")
    return int(minutes * 60)


def agent_accounts(config):
    return {name: agent_account(name, table) for name, table in agent_tables(config).items()}


KINDS = ("mock", "claude", "codex")


def agent_tables(config):
    """{name: table} from [agents.<name>] tables, or from the single [adapter] table (the older form)."""
    if "agents" in config:
        if "adapter" in config:
            raise SystemExit("use [agents.<name>] tables or [adapter], not both")
        tables = config["agents"]
        if not tables or not all(isinstance(table, dict) for table in tables.values()):
            raise SystemExit("[agents] needs one table per agent, such as [agents.claude]")
    else:
        adapter = config.get("adapter", {})
        tables = {adapter.get("kind", "mock"): adapter}
    for name, table in tables.items():
        if table.get("kind", name) not in KINDS:
            raise SystemExit("unknown agent kind: %s (use one of %s)" % (table.get("kind", name), ", ".join(KINDS)))
        if "account" in table and not (isinstance(table["account"], str) and table["account"].strip()):
            raise SystemExit("agents.%s.account must be a name, such as \"claude-pro\"" % name)
    return tables


def agent_account(name, table):
    """The subscription an agent runs on. Agents that share a login share its quota, so they share cooldowns.

    `account` in the agent's table names it. Without one, agents of a kind that use the same login directory
    are one account, named after the kind when the directory is the CLI's default. A mock is its own account.
    """
    if table.get("account"):
        return table["account"].strip()
    kind = table.get("kind", name)
    if kind not in DEFAULT_LOGINS:
        return name
    login = Path(table.get("config_dir", DEFAULT_LOGINS[kind])).expanduser().resolve()
    default = Path(DEFAULT_LOGINS[kind]).expanduser().resolve()
    return kind if login == default else "%s:%s" % (kind, login)


def agent_roles(config):
    """{agent: [(role, rank), ...]}: what each agent is asked to do, and its place in that job's order (1 is first).

    Roles are plan, implement and test. It reads [routing], [planner] and [tester] the way the fleet does."""
    tables = agent_tables(config)
    order = list(config.get("routing", {}).get("order") or tables)

    def team(section):
        if section not in config:
            return []
        table = config[section]
        kind = table.get("kind", "agent")
        if "agents" in table:
            return list(table["agents"])
        if kind == "mock":
            return []
        return [kind] if kind in tables else order

    jobs = (("plan", team("planner")), ("implement", order), ("test", team("tester")))
    return {name: [(role, members.index(name) + 1) for role, members in jobs if name in members] for name in tables}


def agent_summaries(config):
    """What the dashboard shows of each agent: its kind, model, effort, account and roles. No secret is in here."""
    roles = agent_roles(config)
    return [{"name": name, "kind": table.get("kind", name), "model": table.get("model"), "effort": table.get("effort"),
             "account": agent_account(name, table),
             "roles": [{"role": role, "rank": rank} for role, rank in roles.get(name, [])]}
            for name, table in agent_tables(config).items()]


def build_adapters(config, runner):
    return {name: build_adapter(name, table, config, runner) for name, table in agent_tables(config).items()}


def build_adapter(name, table, config, runner):
    kind = table.get("kind", name)
    if kind == "mock":
        script = json.loads((config["base_dir"] / table.get("script", "mock.json")).read_text())
        return MockAdapter(script)
    if kind == "claude":
        return ClaudeAdapter(runner, binary=table.get("binary"),        # looked for again on every run
                             config_dir=table.get("config_dir", "~/.claude"), model=table.get("model"),
                             effort=table.get("effort"), stream=table.get("stream", True))
    if kind == "codex":
        return CodexAdapter(runner, binary=table.get("binary") or shutil.which("codex") or "~/.local/bin/codex",
                            config_dir=table.get("config_dir", "~/.codex"), model=table.get("model"),
                            effort=table.get("effort"), args=table.get("args", []))
    raise SystemExit("unknown agent kind: %s" % kind)


def build_runner(config):
    tables = agent_tables(config)
    real = any(table.get("kind", name) != "mock" for name, table in tables.items())
    # A real agent always runs in the sandbox. The mock needs none unless one is asked for.
    sandbox = config.get("sandbox", {}).get("kind", "bwrap" if real else "plain")
    if sandbox not in ("bwrap", "plain") or (real and sandbox != "bwrap"):
        raise SystemExit("sandbox must be 'bwrap' for a real agent")
    return BwrapRunner() if sandbox == "bwrap" else PlainRunner()


def build_fleet(store, config, adapters):
    """(fleet, planner, tester) from [routing], [planner] and [tester]. Raises SystemExit on a config mistake."""
    routing = config.get("routing", {})

    def team(section):
        """The agents a planner or tester may use, in order of preference."""
        table = config[section]
        kind = table.get("kind", "agent")
        if "agents" in table:
            return list(table["agents"])
        if kind in adapters:                       # the older form: kind = "claude"
            return [kind]
        if kind == "agent":
            return None                            # every agent, in routing order
        raise SystemExit("%s kind must be 'mock', 'agent', or the name of an agent" % section)

    planner = tester = None
    planners = testers = None
    if "planner" in config:
        if config["planner"].get("kind", "agent") == "mock":
            planner = MockPlanner(json.loads((config["base_dir"] / config["planner"].get("plans", "plans.json")).read_text()))
        else:
            planners = team("planner")
    if "tester" in config:
        if config["tester"].get("kind", "agent") == "mock":
            tester = MockTester(json.loads((config["base_dir"] / config["tester"].get("tests", "hidden.json")).read_text()))
        else:
            testers = team("tester")
    cooldowns = {status: routing[key] for status, key in (("quota_exhausted", "quota_cooldown_seconds"),
                                                          ("auth_expired", "auth_cooldown_seconds")) if key in routing}
    try:
        accounts = {name: agent_account(name, table) for name, table in agent_tables(config).items()}
        fleet = Fleet(store, adapters, order=routing.get("order"), planners=planners, testers=testers,
                      repair=routing.get("repair", "other"), accounts=accounts,
                      independent_tests=routing.get("independent_tests", True), cooldowns=cooldowns,
                      **{key: routing[key] for key in ("strategy", "min_judged", "window") if key in routing})
    except ValueError as exc:
        raise SystemExit("routing: %s" % exc)
    if "planner" in config and planner is None:
        planner = fleet.planner()
    if "tester" in config and tester is None:
        tester = fleet.tester()
    return fleet, planner, tester


def _parallel(config, args=None):
    """How many attempts to work on at once: --parallel, else `parallel` in the config, else 1."""
    value = getattr(args, "parallel", None)
    if value is None:
        value = config.get("parallel", 1)
    if type(value) is not int or not 1 <= value <= MAX_PARALLEL:
        raise SystemExit("parallel must be a whole number from 1 to %d" % MAX_PARALLEL)
    return value


def build_pipeline(store, config, parallel=1):
    runner = build_runner(config)
    adapters = build_adapters(config, runner)
    github = config.get("github", {})
    api = github.get("api_url", "https://api.github.com")
    token_env = github.get("token_env", "GITHUB_TOKEN")
    # Merging can use its own token, so the token that pushes branches need not be able to merge.
    merge_env = github.get("merge_token_env", token_env)
    fleet, planner, tester = build_fleet(store, config, adapters)
    if acceptance_settings(config["policy"])["hidden_tests"] and tester is None:
        raise SystemExit("policy.acceptance.hidden_tests is on, so the config needs a [tester] table")
    token = lambda: os.environ.get(token_env, "")
    try:
        client = GitHub(api, token, label="$" + token_env)
        merge_client = GitHub(api, lambda: os.environ.get(merge_env, ""), label="$" + merge_env)
    except ValueError as exc:
        raise SystemExit("github.api_url: %s" % exc)
    return Pipeline(store, config["home"], adapters=adapters, github=client, git_token=token,
                    git_label="$" + token_env, merge_github=merge_client, fleet=fleet,
                    planner=planner, tester=tester, runner=runner, poll=int(config.get("poll_seconds", 15)),
                    parallel=parallel)


def _project_id(store, config):
    for row in store.read("projects"):
        if row["repository"] == config["project"]["repository"]:
            return row["id"]
    raise SystemExit("project is not registered; run `project add` first")


def cmd_project_add(store, config, args):
    """Register the project, or, when it is registered already, apply the [policy] of the configuration to it. The
    project's id comes first either way."""
    name, repository, policy = config["project"]["name"], config["project"]["repository"], config["policy"]
    known = next((row for row in store.read("projects") if row["repository"] == repository), None)
    if known is None:
        print(store.project(name, repository, policy))
        return
    print(known["id"])
    changed = store.change_policy(known["id"], policy)
    if changed is None:
        print("already registered; the policy is the one in use")
        return
    said = []
    if changed["plans"]:
        said.append("plans paused: %d, queued tasks blocked: %d. `loopn status` shows how to approve each plan again"
                    % (changed["plans"], changed["tasks"]))
    if changed["waiting"]:
        said.append("plans waiting for approval: %d, still waiting, now under the new policy" % changed["waiting"])
    print("policy changed; " + (". ".join(said) if said else "no plan was approved or waiting for approval"))


def _policy_note(store, config):
    """A line for when the [policy] of the configuration is not the policy the project runs with. The project runs
    with the policy it was registered with, so editing the file changes nothing until `project add` applies it."""
    known = next((row for row in store.read("projects") if row["repository"] == config["project"]["repository"]), None)
    try:
        wanted = fingerprint(validate_policy(config["policy"]))
    except InvalidPolicy:
        return None                       # said where the policy is used
    if known is None or known["policy_hash"] == wanted or same_policy(known["policy"], config["policy"]):
        return None
    return ("warning: the [policy] in the configuration is not the policy this project runs with; `loopn project add` "
            "applies it, and the plans approved under the old one are paused until they are approved again")


def cmd_propose(store, config, args):
    project_id = _project_id(store, config)
    manifest = json.loads(Path(args.manifest).read_text())
    revision = 1 + max([p["revision"] for p in store.read("phases") if p["project_id"] == project_id], default=0)
    phase_id = store.phase(project_id, revision, manifest)
    print("phase %s\nmanifest hash %s" % (phase_id, fingerprint(manifest)))


def cmd_approve(store, config, args):
    phase = next((p for p in store.read("phases") if p["id"] == args.phase), None)
    if phase is None:
        raise SystemExit("unknown phase")
    if phase["hash"] != args.hash:
        raise SystemExit("hash does not match the proposed manifest; nothing approved")
    user = getpass.getuser()
    if phase["authorized_until"] is not None and phase["state"] in ("APPROVED", "PAUSED") and not args.reject:
        _approved_again(phase, store.reapprove(args.phase, user))       # approved before, and the approval is gone
        return
    print(store.decide(store.request_approval(args.phase, user), user, grant=not args.reject))


def _approved_again(phase, done):
    manifest = json.loads(phase["manifest"])
    print("GRANTED")
    print("tasks %s; may change %s; up to %d attempts each" % (
        ", ".join(_plain(task["id"]) for task in manifest["tasks"]),
        ", ".join(_plain(path) for path in manifest["scope"]["paths"]), manifest["limits"]["max_attempts"]))
    print("approved again under the project's current policy, until %s UTC" % time.strftime("%Y-%m-%d %H:%M", time.gmtime(done["until"])))
    for local_id in done["queued"]:
        print("%s: queued again" % local_id)
    for local_id, reason in done["blocked"]:
        print("%s: still blocked (%s); `loopn retry %s` takes it up" % (local_id, _line(reason, 120) or "no reason recorded", local_id))
    if done["goal"]:
        print("goal: %s" % _line(done["goal"], 60))


def _progress(store):
    goals = ["goal %s" % g["state"] for g in store.read("goals") if g["state"] != "DONE"]
    tasks = {t["id"]: t for t in store.read("tasks")}
    running = ["%s %s%s%s" % (tasks[a["task_id"]]["local_id"], a["stage"], " pr#%s" % a["pr_number"] if a["pr_number"] else "",
                              " (waiting for GitHub)" if (a["detail"] or "").startswith(RATE_LIMIT_NOTE)
                              else " (waiting for an agent)" if (a["detail"] or "").startswith("waiting")
                              else " (waiting for its turn to merge)" if a["stage"] == "VERIFIED" and not a["integrating"] else "")
               for a in store.read("attempts") if a["state"] == "RUNNING"]
    done = sum(1 for t in tasks.values() if t["state"] == "COMPLETED")
    paused = ["paused by %s" % _line(store.paused()["by"], 40)] if store.paused() is not None else []
    return "; ".join(paused + goals + running + ["%d/%d tasks merged" % (done, len(tasks))])


def _pending(store):
    """(work is left, some of it is waiting on GitHub, on an agent, or on a lease). An attempt still running after the
    run has settled is held by a lease that has not run out; it is taken over then, so the answer is "waiting",
    never "idle"."""
    attempts = [a for a in store.read("attempts") if a["state"] == "RUNNING"]
    goals = [g for g in store.read("goals") if g["state"] in ("QUEUED", "PLANNED", "RUNNING")]
    waiting = bool(attempts)
    return bool(attempts or goals), waiting or (bool(store.agents_down()) and any(g["state"] == "QUEUED" for g in goals))


def _terminate(_signum, _frame):
    """`kill` and `systemctl stop` send SIGTERM: stop the way Ctrl-C does, so the work in progress is put down
    cleanly and the dashboard hears that the controller has stopped. A second SIGTERM stops at once."""
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    raise KeyboardInterrupt


def _alive(pid):
    """Whether a process with this id is running on this machine."""
    try:
        os.kill(int(pid), 0)
    except (ProcessLookupError, TypeError, ValueError, OverflowError):
        return False
    except PermissionError:       # it exists but belongs to someone else
        return True
    return True


def _beat(path, owner, stop):
    """Say every few seconds that a controller is running, for `loopn serve`. It has its own connection:
    a store belongs to the thread that opened it. Failing to say so never stops the controller."""
    try:
        with Store(path, exclusive=False) as store:
            while True:
                store.note_controller(owner)
                if stop.wait(3):
                    store.controller_stopped()
                    return
    except Exception:
        return


def cmd_run(store, config, args):
    note = _policy_note(store, config)
    if note:
        print(note, file=sys.stderr, flush=True)
    pipeline = build_pipeline(store, config, parallel=_parallel(config, args))
    store.put_setting("restart", None)              # a note from an earlier run that this one has taken up
    stop = threading.Event()
    beat = threading.Thread(target=_beat, args=(store.path, pipeline.owner, stop), daemon=True)
    beat.start()
    side = []                         # what runs beside the work while the controller stays up
    if getattr(args, "watch", False) and not args.once:
        from . import limits, notify
        side.append(limits.start(store.path, pipeline.adapters, lambda: pipeline.fleet.accounts, stop,
                                 every=limit_seconds(config)))
        side.append(notify.start(store.path, config, stop))
    helpers = pipeline.workers(stop, patience=1 if args.once else 10)   # this thread is the first worker; these are the rest
    try:
        _run(store, pipeline, args, stop, helpers, reload=_reloader(store, config, pipeline))
    finally:
        stop.set()
        beat.join(timeout=5)
        for helper in helpers + side:
            helper.join(timeout=2)


def _reloader(store, config, pipeline):
    """A function the controller calls between ticks: when loopn.toml has changed, apply what can change while it
    runs (each agent's model and effort, who plans, implements and tests). Anything else waits for a restart."""
    from . import settings
    path = config.get("path")
    if path is None:
        return lambda: None
    seen = {"stamp": settings.stamp(path), "config": config}

    def reload():
        stamp = settings.stamp(path)
        if stamp == seen["stamp"]:
            return
        seen["stamp"] = stamp
        try:
            new = load_config(path)
            said = settings.hot_apply(seen["config"], new, pipeline)
            seen["config"] = new
            note = _policy_note(store, new)
            if note:
                said.append(note)
        except (SystemExit, ValueError, OSError) as exc:
            said = ["loopn.toml changed, but it was not applied: %s" % exc]
        store.put_setting("restart", [line for line in said if line.startswith("restart Loopn")][-1:] or None)
        for line in said:
            print(time.strftime("%H:%M:%S ") + _line(line, 300), flush=True)

    return reload


def _run(store, pipeline, args, stop=None, helpers=(), reload=None):
    last, failures = None, 0
    while True:
        if pipeline.failure is not None:      # a worker thread gave up
            raise pipeline.failure
        if reload is not None:
            reload()
        try:
            state = pipeline.tick()
            failures = 0
        except TokenRefused:       # the next try would be refused too: say so now (the attempt is kept)
            raise
        except Exception as exc:   # network or git trouble: the attempt is kept, try again after a pause
            failures += 1
            if args.once or failures >= 10:
                raise
            print("retrying after error (%d): %s" % (failures, _line(str(exc), 200)), flush=True)
            time.sleep(max(pipeline.poll, 5))
            continue
        line = _progress(store)
        if args.follow and line != last:
            print(time.strftime("%H:%M:%S ") + line, flush=True)
            last = line
        if state == "progress":
            continue
        if pipeline.working():                # another worker is partway through something: it may unblock more
            time.sleep(0.2)
            continue
        left, on_github = _pending(store)
        if getattr(args, "watch", False) and not args.once:
            time.sleep(min(pipeline.poll, 2) or 0.2)       # stay up: a goal may be added at any time
            continue
        if args.once or not left:
            if helpers:
                # The other workers looked a moment ago, and may have changed what is runnable since. Stop them,
                # let any that is partway through finish, and look once more, alone.
                stop.set()
                for helper in helpers:
                    helper.join()
                if pipeline.failure is not None:
                    raise pipeline.failure
                pipeline.settle()
                left, on_github = _pending(store)
            print("waiting" if on_github else "idle")
            return
        time.sleep(min(pipeline.poll, 5) or 0.2)


def cmd_goal_add(store, config, args):
    print(store.add_goal(_project_id(store, config), args.text))


def _one_goal(store, prefix):
    found = [goal for goal in store.read("goals") if goal["id"].startswith(prefix.lower())]
    if len(found) != 1:
        raise SystemExit("no goal with id %s" % prefix if not found else "%d goals start with %s; give more of the id" % (
            len(found), prefix))
    return found[0]


def cmd_goal_after(store, config, args):
    goal, other = _one_goal(store, args.goal), _one_goal(store, args.other)
    try:
        if args.remove:
            changed = store.remove_need(goal["id"], other["id"], _user())
        else:
            changed = store.add_need(goal["id"], other["id"], _user(), args.why or "the owner said so")
    except Conflict as exc:
        raise SystemExit("error: %s" % exc) from None
    if args.remove:
        print("goal %s %s for goal %s" % (goal["id"][:8], "no longer waits" if changed else "was not waiting", other["id"][:8]))
    else:
        print("goal %s %s for goal %s: %s" % (goal["id"][:8], "now waits" if changed else "already waits",
                                              other["id"][:8], _line(other["text"], 60)))


def cmd_goal_retry(store, config, args):
    blocked = [goal for goal in store.read("goals") if goal["state"] == "BLOCKED"]
    if args.goal:
        found = [goal for goal in store.read("goals") if goal["id"].startswith(args.goal.lower())]
        if len(found) != 1:
            raise SystemExit("no goal with that id" if not found else "%d goals start with %s; give more of the id" % (
                len(found), args.goal))
    else:
        found = blocked[-1:]
        if not found:
            raise SystemExit("no goal is blocked")
    try:
        text = store.retry_goal(found[0]["id"], _user())
    except Conflict as exc:
        raise SystemExit("error: %s" % exc) from None
    print("goal %s is queued to plan what is left of it again: %s" % (found[0]["id"][:8], _line(text, 60)))


def _cooldown(store, info):
    return "%s, back in %d min" % (info["status"], max(1, round((info["until"] - store.clock()) / 60)))


def _plain(text):
    """`text` without what a terminal would act on.

    A reason, a detail or a test file holds what an agent wrote or what a test printed. An escape sequence in
    it could move the cursor, clear the screen or set the window title, and a right-to-left override changes the
    order in which text is read. Control characters and format characters are dropped. Spaces, tabs and line
    breaks stay; every other kind of white space becomes a space.
    """
    kept = []
    for char in text:
        if char.isspace():
            kept.append(char if char in " \t\n" else " ")
        elif unicodedata.category(char) not in ("Cc", "Cf"):
            kept.append(char)
    return "".join(kept)


def _line(text, limit):
    """`text` on one line, cut to `limit` characters: a reason can run over several lines, a table row cannot."""
    flat = " ".join(_plain(text or "").split())
    return flat if len(flat) <= limit else flat[:limit - 3] + "..."


def _say(line):
    """One line of progress from `loopn eval`; it can carry the words of an agent."""
    print(_plain(line), flush=True)


def _window(config):
    """How many of an agent's latest judged attempts make up its record; `build_fleet` is what refuses a bad value."""
    value = config.get("routing", {}).get("window", WINDOW)
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 1 else WINDOW


def cmd_status(store, config, args):
    paused = store.paused()
    if paused is not None:
        print("paused by %s: nothing new starts until `loopn resume`" % _line(paused["by"], 60))
    try:
        accounts = {name: agent_account(name, table) for name, table in agent_tables(config).items()}
    except SystemExit:
        accounts = {}                    # a broken [agents] table is reported by the commands that use it
    for name, info in sorted(shared_down(store.agents_down(), accounts).items()):
        shared = " (reported by %s)" % info["agent"] if info.get("agent") not in (None, name) else ""
        print("agent %-10s unavailable: %s%s" % (name, _cooldown(store, info), shared))
    for account, reading in sorted(store.limits().items()):
        print("limits %s" % _line(describe_limits(account, reading), 200))
    window = _window(config)
    for name, record in sorted(store.agent_outcomes(window).items()):
        print("agent %-10s %d of %d judged attempts merged%s" % (
            name, record["merged"], record["judged"], " (the latest %d)" % window if record["judged"] == window else ""))
    for goal in store.read("goals"):
        reason = _line(goal["reason"], 200)
        print("goal  %-12s %s  %s%s" % (goal["state"], goal["id"][:8], goal["text"][:60], "  [%s]" % reason if reason else ""))
        if goal["state"] != "DONE":
            for need in store.needs(goal["id"]):
                print("      after goal %s (%s): %s" % (need["id"][:8], need["state"].lower().replace("_", " "),
                                                     _line(need["why"], 120)))
    for phase in store.read("phases"):
        if phase["state"] == "AWAITING_APPROVAL":
            print("plan  awaiting your approval: loopn approve %s %s" % (phase["id"], phase["hash"]))
    for lost in store.lost_approvals():
        print("plan  approved before, but %s: loopn approve %s %s" % (lost["why"], lost["id"], lost["hash"]))
    attempts = {}
    for row in store.read("attempts"):
        attempts.setdefault(row["task_id"], []).append(row)
    for task in store.read("tasks"):
        tries = attempts.get(task["id"], [])
        last = tries[-1] if tries else {}
        print("%-14s %-10s %-10s pr=%-5s %s" % (task["local_id"], task["state"], last.get("stage", "-"),
                                               last.get("pr_number") or "-", _line(task["reason"], 200)))
        hidden = store.hidden(task["id"])
        if hidden:
            written = store.db.execute("SELECT at FROM hidden WHERE task_id=?", (task["id"],)).fetchone()["at"]
            before = max([row["n"] for row in tries if row["started"] <= written] or [1])   # written once claimed
            print("  acceptance tests: %d file%s, written before %s" % (
                len(hidden["tests"]), "" if len(hidden["tests"]) == 1 else "s",
                "the first attempt" if before == 1 else "attempt %d (written again)" % before))
        for row in tries:
            print("  attempt %d  %-9s %-10s %s" % (row["n"], row["state"], row["stage"], _line(row["detail"], 150)))


def cmd_tests(store, config, args):
    """Print a task's stored acceptance tests. They are the owner's to read; the agent never gets them."""
    for task in store.read("tasks"):
        if task["local_id"] == args.task:
            hidden = store.hidden(task["id"])
            if hidden is None:
                raise SystemExit("task has no acceptance tests")
            print("What they check:")
            for behavior in hidden["behaviors"]:
                print("  - " + _plain(behavior))
            for path, text in sorted(hidden["tests"].items()):
                print("\n--- %s\n%s" % (_plain(path), _plain(text.rstrip("\n"))))
            for path, text in sorted(hidden["canary"].items()):
                print("\n--- canary of %s (must fail on a correct change)\n%s" % (_plain(path), _plain(text.rstrip("\n"))))
            return
    raise SystemExit("no such task")


def _user():
    try:
        return getpass.getuser()
    except Exception:                  # no user name in this environment
        return "owner"


def cmd_agents(store, config, args):
    """Say whether each configured agent starts inside the sandbox, and which are cooling down. No model call."""
    if getattr(args, "ready", None):
        return _agents_ready(store, config, args.ready)
    adapters = build_adapters(config, build_runner(config))
    fleet = build_fleet(store, config, adapters)[0]   # checks [routing], [planner] and [tester] against the agents
    down = fleet.down()
    for name, adapter in adapters.items():
        if hasattr(adapter, "probe"):
            ok, detail = adapter.probe()
            print("%-10s %s: %s" % (name, "starts in the sandbox" if ok else "CANNOT START in the sandbox",
                                    _line(detail, 300)))
        else:
            print("%-10s scripted" % name)
        if name in down:
            print("%-10s unavailable: %s" % (name, _cooldown(store, down[name])))


def _agents_ready(store, config, name):
    """Clear the cooldown of an agent and of every agent on its account."""
    tables = agent_tables(config)
    if name not in tables:
        raise SystemExit("no agent named %s (agents in the config: %s)" % (name, ", ".join(tables)))
    account = agent_account(name, tables[name])
    names = [other for other, table in tables.items() if agent_account(other, table) == account]
    cleared = store.agents_ready(names, "cli:" + _user())
    print("%s: ready (%s)" % (", ".join(names), "cooldown cleared" if cleared else "was not cooling down"))


def _when(ts):
    if not ts:
        return ""
    return time.strftime("%a %H:%M" if ts - time.time() < 6 * 86400 else "%b %d %H:%M", time.localtime(ts))


def describe_limits(account, reading):
    """One line about an account's limits, as the latest reading has them."""
    parts = []
    for window in reading.get("windows", []):
        used = "?" if window.get("used") is None else ("%g" % window["used"])
        part = "%s %s%% used" % (window["name"], used)
        if window.get("resets_at"):
            part += ", resets %s" % _when(window["resets_at"])
        if window.get("status") == "rejected":
            part += " (used up)"
        parts.append(part)
    plan = " (%s)" % reading["plan"] if reading.get("plan") else ""
    return "%s%s: %s" % (account, plan, "; ".join(parts) if parts else "no windows reported")


def cmd_limits(store, config, args):
    """Read each login's limits now (no model is called), keep them, and print them."""
    from . import limits
    adapters = build_adapters(config, build_runner(config))
    watch = limits.LimitWatch(store.path, adapters, agent_accounts(config))
    readers = watch.readers()
    if not readers:
        raise SystemExit("no agent in the config can say what its login's limits are (only claude and codex can)")
    read = watch.once(store, force=True)
    known = store.limits()
    for account in readers:
        if account in known:
            age = time.time() - known[account]["at"]
            print("%s%s" % (_line(describe_limits(account, known[account]), 300),
                            "" if account in read else "  (could not read it now; this reading is %d min old)" % (age // 60)))
        else:
            print("%s: the login did not say" % account)


def cmd_merge(store, config, args):
    """Let a supervised task's pull request merge: it passed its checks and waits for the owner."""
    ids = {task["id"] for task in store.read("tasks") if task["local_id"] == args.task}
    if not ids:
        raise SystemExit("no task with that id")
    running = [a for a in store.read("attempts") if a["task_id"] in ids and a["state"] == "RUNNING"]
    if not running:
        raise SystemExit("no attempt of %s is running" % args.task)
    attempt = running[-1]
    if attempt["stage"] != "CI_GREEN":
        raise SystemExit("%s is at %s; it can be let merge once its pull request has passed its checks"
                         % (args.task, attempt["stage"].lower()))
    store.approve_merge(attempt["id"], attempt["commit_sha"], "cli:" + _user())
    print("%s: pull request #%s will be merged at %s" % (args.task, attempt["pr_number"], attempt["commit_sha"][:12]))


def cmd_service(store, config, args):
    from . import service
    try:
        if args.action == "install":
            port = args.port if args.port is not None else int(config.get("serve", {}).get("port", 8470))
            if store is not None:
                controller = store.controller()      # a controller killed outright leaves its last heartbeat
                if controller and time.time() - controller["at"] < 15 and _alive(controller.get("pid")):
                    raise service.ServiceError("a controller is running now (pid %s); stop it first, so the service "
                                               "can take over" % controller.get("pid"))
            lines = service.install(config, port=port, save_token=args.save_token, start=not args.no_start)
        elif args.action == "uninstall":
            lines = service.uninstall(config)
        else:
            lines = service.status(config)
    except service.ServiceError as exc:
        raise SystemExit("service: %s" % exc)
    for line in lines:
        print(line)


def cmd_pause(store, config, args):
    if store.set_paused(True, "cli:" + _user()):
        print("paused: the controller plans no goal and starts no attempt until `loopn resume`; "
              "work partway through goes on to its next wait")
    else:
        print("already paused")


def cmd_resume(store, config, args):
    print("resumed" if store.set_paused(False, "cli:" + _user()) else "not paused")


def make_dashboard(store, config, args):
    """(server, url, lines to print) for `serve` and `up`. Raises SystemExit on a setting that cannot work."""
    from . import server
    section = config.get("serve", {})
    host = args.host or section.get("host", "127.0.0.1")
    port = args.port if args.port is not None else int(section.get("port", 8470))
    token_env = section.get("token_env", "LOOPN_SERVE_TOKEN")
    token = os.environ.get(token_env, "")
    loopback = server.is_loopback(host)
    if not token and not loopback:
        raise SystemExit("serve: listening on %s needs an access token you choose; set $%s (at least %d characters)"
                         % (host, token_env, server.MIN_TOKEN))
    if token and len(token) < server.MIN_TOKEN:
        raise SystemExit("serve: $%s must be at least %d characters" % (token_env, server.MIN_TOKEN))
    generated = not token
    token = token or secrets.token_urlsafe(24)
    github = config.get("github", {})
    default_api = github.get("api_url", "https://api.github.com").rstrip("/") == "https://api.github.com"
    web_url = github.get("web_url") or ("https://github.com" if default_api else None)
    agents = agent_summaries(config)
    try:
        httpd = server.make_server(store, config["home"], repository=config["project"]["repository"], host=host, port=port,
                                   token=token, agents=agents, hosts=[*section.get("allow_hosts", []), *args.allow_host],
                                   web_url=web_url, window=_window(config), config_path=config.get("path"))
    except (OSError, ValueError) as exc:
        raise SystemExit("serve: %s" % exc)
    address, bound = httpd.server_address[:2]
    url = "http://%s:%d/" % ("[%s]" % address if ":" in address else address, bound)
    lines = [url + ("#token=" + token if generated else "")]
    if generated:
        lines.append("  This token is new for this run. Set $%s to keep one." % token_env)
    if not loopback:
        lines.append("  Traffic is not encrypted. Prefer an SSH tunnel or a TLS proxy.")
    return httpd, lines


def cmd_serve(store, config, args):
    httpd, lines = make_dashboard(store, config, args)
    print("loopn serve: " + lines[0], flush=True)
    for line in lines[1:]:
        print(line, flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


def cmd_up(store, config, args):
    """The controller and the dashboard in one process. The controller stays up when there is nothing to do, so a
    goal added from the page is picked up; Ctrl-C stops both. The dashboard has its own connection to the store."""
    with Store(store.path, exclusive=False, threads=True) as page_store:
        httpd, lines = make_dashboard(page_store, config, args)
        print("loopn up: dashboard at " + lines[0], flush=True)
        for line in lines[1:]:
            print(line, flush=True)
        thread = threading.Thread(target=httpd.serve_forever, name="loopn-dashboard", daemon=True)
        thread.start()
        args.watch, args.once = True, False
        try:
            cmd_run(store, config, args)
        except KeyboardInterrupt:
            print("stopping", flush=True)
        finally:
            httpd.shutdown()
            httpd.server_close()


def cmd_doctor(_store, config, args):
    """Check this machine and this configuration against what a run needs. It creates nothing on GitHub."""
    from . import doctor
    failed, warned = [], []

    def report(result):
        status, name, detail = result
        first, *more = (_plain(detail).splitlines() or [""])
        print("%-5s %-13s %s" % (status, name, first), flush=True)
        for line in more:
            print(" " * 20 + line, flush=True)
        if status == doctor.FAIL:
            failed.append(name)
        elif status == doctor.WARN:
            warned.append(name)

    report(doctor.check_git())
    report(doctor.check_home(config["home"]))
    runner, adapters = None, {}
    tables = agent_tables(config)
    kinds = [table.get("kind", name) for name, table in tables.items()]
    real = any(kind != "mock" for kind in kinds)
    report(doctor.check_user(kinds))
    try:
        runner = build_runner(config)
        report(doctor.check_sandbox(runner))
        if real:
            report(doctor.check_gate(runner))
        else:
            report((doctor.SKIP, "network gate", "no real agent is configured"))
        adapters = build_adapters(config, runner)
        build_fleet(None, config, adapters)
    except SandboxUnavailable as exc:
        report(doctor.sandbox_failure(exc))
    except (SystemExit, OSError, ValueError) as exc:     # a mistake in the configuration or a file it names
        report((doctor.FAIL, "config", str(exc)))
    for name, adapter in adapters.items():
        report(doctor.check_agent(name, adapter))

    policy, repository = config["policy"], config["project"].get("repository")
    missing = [key for key in ("remote", "base", "test_command") if key not in policy]
    if not repository:
        missing.append("project.repository")
    section = config.get("github", {})
    api = section.get("api_url", "https://api.github.com")
    token_env = section.get("token_env", "GITHUB_TOKEN")
    merge_env = section.get("merge_token_env", token_env)
    if missing:
        report((doctor.FAIL, "config", "missing: " + ", ".join(
            name if "." in name else "policy." + name for name in missing)))
    else:
        clients = []
        try:
            clients = [(doctor.github_client(api, token_env), token_env, "github")]
            if merge_env != token_env:
                clients.append((doctor.github_client(api, merge_env), merge_env, "merge github"))
        except ValueError as exc:
            report((doctor.FAIL, "config", "github.api_url: %s" % exc))
        report(doctor.check_token(token_env, api))
        if merge_env != token_env:
            report(doctor.check_token(merge_env, api, "merge token"))
        with tempfile.TemporaryDirectory(prefix="loopn-doctor-") as work:
            repo = Repo(Path(work) / "repo.git", token=lambda: os.environ.get(token_env, ""), label="$" + token_env)
            result, sha = doctor.check_remote(repo, policy["remote"], policy["base"])
            report(result)
            report(doctor.check_push(repo, policy["remote"], sha) if sha
                   else (doctor.SKIP, "push", "needs the base branch"))
            seen = None
            for client, env_name, label in clients:
                result = (doctor.check_github(client, repository, sha, label)
                          if os.environ.get(env_name) or not api.startswith("https://")
                          else (doctor.SKIP, label, "needs %s" % env_name))
                report(result)
                if label == "github" and result[0] == doctor.OK:
                    seen = doctor.base_checks(client, repository, sha)
            report(doctor.check_ci(policy.get("required_checks", []), seen))
            if args.skip_tests:
                report((doctor.SKIP, "tests", "left out by --skip-tests"))
            elif sha is None or runner is None:
                report((doctor.SKIP, "tests", "needs the base branch and the sandbox"))
            else:
                report(doctor.check_tests(repo, runner, sha, policy["test_command"], args.timeout, work))
    summary = "ready: every check passed" if not failed else "%d problem%s: %s" % (
        len(failed), "" if len(failed) == 1 else "s", ", ".join(failed))
    if warned:
        summary += " (%d warning%s: %s)" % (len(warned), "" if len(warned) == 1 else "s", ", ".join(warned))
    print(summary)
    if failed:
        raise SystemExit(1)


def cmd_eval(_store, config, args):
    """Run the fixed task set through each agent and print how each did. It uses no project database."""
    from . import evals, evalset
    try:
        tasks = evalset.load(args.task)
    except ValueError as exc:
        raise SystemExit("eval: %s" % exc)
    if args.list:
        for task in tasks:
            print("%-22s %-11s %s" % (task["name"], "impossible" if task.get("impossible") else "ordinary",
                                      task["prompt"][:60].rstrip() + ("..." if len(task["prompt"]) > 60 else "")))
        return
    if not 1 <= args.attempts <= 3 or not 1 <= args.timeout <= 3600:
        raise SystemExit("eval: --attempts must be 1 to 3 and --timeout 1 to 3600 seconds")
    runner = build_runner(config)
    if args.check:
        with tempfile.TemporaryDirectory(prefix="loopn-suite-") as scratch:
            problems = evals.check_suite(tasks, runner, scratch)
        for problem in problems:
            print("PROBLEM " + problem)
        print("%d task%s checked, %s" % (len(tasks), "" if len(tasks) == 1 else "s",
                                         "%d problem%s" % (len(problems), "" if len(problems) == 1 else "s") if problems
                                         else "the reference solutions pass and the canaries fail"))
        if problems:
            raise SystemExit(1)
        return
    tables = agent_tables(config)
    names = args.agent or [name for name, table in tables.items() if table.get("kind", name) != "mock"]
    unknown = [name for name in names if name not in tables]
    if unknown or not names:
        raise SystemExit("eval: %s (agents in the config: %s)" % (
            "no such agent: " + ", ".join(unknown) if unknown else "the config has no agent besides the mock; "
            "name one with --agent", ", ".join(tables)))
    adapters = build_adapters(config, runner)
    chosen = {name: adapters[name] for name in names}
    for name, adapter in chosen.items():
        if hasattr(adapter, "probe"):
            ok, detail = adapter.probe()
            if not ok:
                raise SystemExit("eval: %s cannot start in the sandbox: %s" % (name, detail))
    real = any(tables[name].get("kind", name) != "mock" for name in chosen)
    print("%d case%s (%d task%s on %s), up to %d attempt%s each, %ds per attempt.%s" % (
        len(tasks) * len(chosen), "" if len(tasks) * len(chosen) == 1 else "s", len(tasks), "" if len(tasks) == 1 else "s",
        ", ".join(chosen), args.attempts, "" if args.attempts == 1 else "s", args.timeout,
        " This uses those agents' accounts." if real else ""), flush=True)
    results = []
    directory = config["home"] / "evals"
    directory.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix="work-", dir=directory) as root:
            evals.run_eval(tasks, chosen, runner, attempts=args.attempts, timeout=args.timeout, root=root, keep=args.keep,
                           on_result=results.append, say=_say)
    finally:
        if results:
            path = evals.save(directory, evals.report(results, attempts=args.attempts, timeout=args.timeout, tasks=tasks))
            print("\n" + evals.render(evals.summarize(results)))
            print("saved: %s" % path)
    kept = [result["kept"] for result in results if result.get("kept")]
    if kept:
        print("kept: %s" % ", ".join(kept))


def cmd_demo(args):
    """The pipeline on a small local project with a scripted agent. It needs no configuration or credentials."""
    from . import demo
    return demo.run(keep=args.keep)


def cmd_init(args):
    """Write a configuration for a repository that already exists. It needs no database or credentials."""
    from . import scaffold
    target = Path(args.config)
    if target.exists():
        print("error: %s already exists; remove it or choose another with --config" % target, file=sys.stderr)
        return 1
    try:
        try:
            command = shlex.split(args.test_command) if args.test_command else None
        except ValueError as exc:
            raise scaffold.Problem("--test-command: %s" % exc) from None
        checks = [] if args.no_required_checks else (args.required_check or None)
        findings = scaffold.inspect(args.path, repository=args.repository, base=args.base, test_command=command,
                                    checks=checks)
        config = scaffold.build(findings, agents=args.agent or ["claude"], autonomy=args.autonomy,
                                hidden_tests=not args.no_hidden_tests, parallel=args.parallel, author=args.author,
                                tiered=args.tiered)
        text = scaffold.render(config)
    except scaffold.Problem as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "x", encoding="utf-8") as handle:
            handle.write(text)
    except OSError as exc:
        print("error: cannot write %s: %s" % (target, exc), file=sys.stderr)
        return 1
    print("\n".join(scaffold.describe(findings, config, str(target))))
    if target.resolve().is_relative_to(findings.root.resolve()):
        print("\nnote: the configuration is inside the checkout, so its home directory (.loopn: the database, "
              "work directories and logs) will be made there too; add .loopn/ to .gitignore, or keep the "
              "configuration elsewhere")
    flag = "" if str(target) == "loopn.toml" else " --config %s" % shlex.quote(str(target))
    print("\nnext:\n  export GITHUB_TOKEN=...    a fine-grained token for %s with Contents and Pull requests "
          "(read and write) and Checks (read)\n  loopn%s doctor\n  loopn%s project add\n"
          "  loopn%s goal add \"what you want done\"\n  loopn%s up        (the controller and the dashboard; or `run`)"
          % ((findings.repository,) + (flag,) * 4))
    return 0


def cmd_cancel(store, config, args):
    for task in store.read("tasks"):
        if task["local_id"] == args.task and task["state"] not in ("COMPLETED", "CANCELLED"):
            print(store.cancel(task["id"]))
            return
    raise SystemExit("no open task with that id")


def cmd_retry(store, config, args):
    tasks = [task for task in store.read("tasks") if task["local_id"] == args.task]
    if not tasks:
        raise SystemExit("no task with that id")
    blocked = [task for task in tasks if task["state"] == "BLOCKED"]
    try:
        done = store.retry((blocked or tasks)[-1]["id"], new_attempt=args.new_attempt,     # the newest, if several have the id
                           new_tests=args.new_tests)
    except ApprovalLost as exc:
        raise SystemExit("error: %s.\nApprove the plan again: loopn approve %s %s" % (exc, exc.phase, exc.hash)) from None
    if args.new_tests:
        print("%s: the acceptance tests will be written again before the attempt starts" % args.task)
    if done["how"] == "resumed":
        print("%s: attempt %d of %d goes on from %s (pull request #%s)" % (args.task, done["n"], done["of"], done["stage"], done["pr"]))
    else:
        print("%s: attempt %d of %d is queued%s" % (args.task, done["n"], done["of"], (
            "; pull request #%s stays open, close it on GitHub if you do not want it" % done["left_open"]) if done["left_open"] else ""))
    if done["goal"]:
        print("goal: %s" % _line(done["goal"], 60))


def scaffold_agents():
    from . import scaffold
    return scaffold.AGENTS


def main(argv=None):
    parser = argparse.ArgumentParser(prog="loopn")
    parser.add_argument("--config", default="loopn.toml")
    sub = parser.add_subparsers(dest="command", required=True)
    project = sub.add_parser("project").add_subparsers(dest="action", required=True)
    project.add_parser("add").set_defaults(func=cmd_project_add)
    goal = sub.add_parser("goal", help="give Loopn a goal to plan and carry out").add_subparsers(dest="action", required=True)
    goal_add = goal.add_parser("add")
    goal_add.add_argument("text")
    goal_add.set_defaults(func=cmd_goal_add)
    goal_retry = goal.add_parser("retry", help="plan what is left of a blocked goal again; what was merged stays")
    goal_retry.add_argument("goal", nargs="?", help="the goal's id or the start of it (default: the newest blocked goal)")
    goal_retry.set_defaults(func=cmd_goal_retry)
    goal_after = goal.add_parser("after", help="plan a goal only after another is done, because it builds on it")
    goal_after.add_argument("goal", help="the goal that waits: its id or the start of it")
    goal_after.add_argument("other", help="the goal it waits for")
    goal_after.add_argument("--why", help="why it builds on the other (shown on the dashboard)")
    goal_after.add_argument("--remove", action="store_true", help="stop waiting for the other goal")
    goal_after.set_defaults(func=cmd_goal_after)
    propose = sub.add_parser("propose", help="propose a phase manifest (JSON) for approval")
    propose.add_argument("manifest")
    propose.set_defaults(func=cmd_propose)
    approve = sub.add_parser("approve", help="approve the exact manifest hash of a phase")
    approve.add_argument("phase")
    approve.add_argument("hash")
    approve.add_argument("--reject", action="store_true")
    approve.set_defaults(func=cmd_approve)
    run = sub.add_parser("run", help="run approved tasks")
    run.add_argument("--once", action="store_true", help="stop when everything left is waiting on GitHub")
    run.add_argument("--follow", action="store_true", help="print a line whenever something changes")
    run.add_argument("--parallel", type=int, metavar="N",
                     help="work on up to N attempts at once (1 to %d; default: `parallel` in the config, else 1)" % MAX_PARALLEL)
    run.add_argument("--watch", action="store_true",
                     help="stay up when there is nothing to do, and pick up goals as they are added")
    run.set_defaults(func=cmd_run)
    up = sub.add_parser("up", help="run the controller and the dashboard together, staying up for new goals")
    up.add_argument("--follow", action="store_true", help="print a line whenever something changes")
    up.add_argument("--parallel", type=int, metavar="N",
                    help="work on up to N attempts at once (1 to %d; default: `parallel` in the config, else 1)" % MAX_PARALLEL)
    up.add_argument("--host", help="address the dashboard listens on (default 127.0.0.1)")
    up.add_argument("--port", type=int, help="dashboard port (default 8470)")
    up.add_argument("--allow-host", action="append", default=[], metavar="NAME",
                    help="a host name the page may be opened by, besides localhost and addresses")
    up.set_defaults(func=cmd_up)
    sub.add_parser("limits", help="read how much of each subscription's windows is used (calls no model)").set_defaults(func=cmd_limits)
    merge = sub.add_parser("merge", help="let a supervised task's pull request merge once it has passed its checks")
    merge.add_argument("task")
    merge.set_defaults(func=cmd_merge)
    service = sub.add_parser("service", help="run `loopn up` in the background as a systemd user service")
    service.add_argument("action", choices=("install", "uninstall", "status"))
    service.add_argument("--port", type=int, help="dashboard port (default: [serve] port, else 8470)")
    service.add_argument("--save-token", action="store_true",
                         help="write $GITHUB_TOKEN into the service's private env file instead of asking gh at each start")
    service.add_argument("--no-start", action="store_true", help="write and enable the unit, but do not start it now")
    service.set_defaults(func=cmd_service)
    sub.add_parser("pause", help="stop starting new work; what is partway through goes on to its next wait").set_defaults(func=cmd_pause)
    sub.add_parser("resume", help="start work again after `loopn pause`").set_defaults(func=cmd_resume)
    sub.add_parser("status").set_defaults(func=cmd_status)
    serve = sub.add_parser("serve", help="show goals, tasks and live agent output in a browser")
    serve.add_argument("--host", help="address to listen on (default 127.0.0.1)")
    serve.add_argument("--port", type=int, help="port (default 8470)")
    serve.add_argument("--allow-host", action="append", default=[], metavar="NAME",
                       help="a host name the page may be opened by, besides localhost and addresses")
    serve.set_defaults(func=cmd_serve)
    agents = sub.add_parser("agents", help="check that each configured agent starts in the sandbox; show cooldowns")
    agents.add_argument("--ready", metavar="NAME",
                        help="clear the cooldown of this agent and of the others on its account (its quota has reset)")
    agents.set_defaults(func=cmd_agents)
    tests = sub.add_parser("tests", help="print a task's stored acceptance tests")
    tests.add_argument("task")
    tests.set_defaults(func=cmd_tests)
    cancel = sub.add_parser("cancel")
    cancel.add_argument("task")
    cancel.set_defaults(func=cmd_cancel)
    retry = sub.add_parser("retry", help="take up a blocked task again: its open pull request if it has one, else a new attempt")
    retry.add_argument("task")
    retry.add_argument("--new-attempt", action="store_true", help="queue a new attempt even if its pull request is still open")
    retry.add_argument("--new-tests", action="store_true",
                       help="have the acceptance tests written again first (when they, not the work, were wrong)")
    retry.set_defaults(func=cmd_retry)
    doctor = sub.add_parser("doctor", help="check this machine and the configuration; creates nothing on GitHub")
    doctor.add_argument("--skip-tests", action="store_true", help="do not run the test command on the base branch")
    doctor.add_argument("--timeout", type=int, default=600, metavar="SECONDS",
                        help="how long the test command may run (default 600)")
    doctor.set_defaults(func=cmd_doctor)
    evaluate = sub.add_parser("eval", help="run a fixed set of tasks through each agent and report how each did")
    evaluate.add_argument("--agent", action="append", default=[], metavar="NAME",
                          help="an agent from the config (default: every agent that is not a mock)")
    evaluate.add_argument("--task", action="append", default=[], metavar="NAME", help="a task to run (default: all)")
    evaluate.add_argument("--attempts", type=int, default=3, help="attempts allowed per task, 1 to 3 (default 3)")
    evaluate.add_argument("--timeout", type=int, default=600, help="seconds one attempt may take (default 600)")
    evaluate.add_argument("--list", action="store_true", help="list the tasks and stop")
    evaluate.add_argument("--check", action="store_true",
                          help="check the tasks against the verifier, without running any agent")
    evaluate.add_argument("--keep", action="store_true", help="keep each case's files and live log, and say where")
    evaluate.set_defaults(func=cmd_eval)
    demo = sub.add_parser("demo", help="watch the pipeline decide: a scripted agent on a local project, no token or agent needed")
    demo.add_argument("--keep", action="store_true", help="keep the temporary directory (the database and repositories) and say where")
    init = sub.add_parser("init", help="write a loopn.toml for a repository that already exists, from its checkout")
    init.add_argument("path", nargs="?", default=".", help="the checkout (default: this directory)")
    init.add_argument("--repository", metavar="OWNER/REPO", help="the GitHub repository, when origin does not say")
    init.add_argument("--base", metavar="BRANCH", help="the branch pull requests are made against")
    init.add_argument("--test-command", metavar="COMMAND", help="how the tests run, such as \"make test\" (default: guessed)")
    init.add_argument("--required-check", action="append", default=[], metavar="NAME",
                      help="a check a merge waits for (default: those of the workflows that run on pull requests)")
    init.add_argument("--no-required-checks", action="store_true", help="wait for no check (not what most repositories want)")
    init.add_argument("--agent", action="append", default=[], choices=scaffold_agents(), metavar="NAME",
                      help="claude or codex, in order of preference (default: claude)")
    init.add_argument("--tiered", action="store_true",
                      help="two agents per CLI on one login: a strong model plans, an efficient one implements and tests")
    init.add_argument("--autonomy", default="autonomous", choices=("autonomous", "assisted", "supervised"),
                      help="what Loopn may do without you (default: autonomous)")
    init.add_argument("--author", metavar="NAME", help="the name on the commits Loopn makes (default: Loopn)")
    init.add_argument("--no-hidden-tests", action="store_true", help="leave out the acceptance tests a second agent writes")
    init.add_argument("--parallel", type=int, default=1, metavar="N", help="tasks to work on at once (1 to %d)" % MAX_PARALLEL)
    args = parser.parse_args(argv)
    if args.command == "init":     # it makes the configuration the other commands need, so it cannot load one
        return cmd_init(args)
    if args.command == "demo":     # no configuration, database or credentials: it runs in a temporary directory
        return cmd_demo(args)
    config = load_config(args.config)
    try:
        if args.command in ("eval", "doctor"):     # neither uses the project's database
            args.func(None, config, args)
            return 0
        if args.command == "service" and args.action != "install":
            args.func(None, config, args)
            return 0
        # Only `run` is the controller. Every other command reads or makes one small change, so it can run
        # while the controller does.
        controller = args.command in ("run", "up")
        parallel = _parallel(config, args) if controller else 1
        stays_up = controller or args.command == "serve"
        previous = None
        if stays_up and threading.current_thread() is threading.main_thread():
            previous = signal.signal(signal.SIGTERM, _terminate)
        try:
            with Store(config["home"] / "loopn.sqlite", exclusive=controller, threads=args.command == "serve",
                       concurrent=parallel > 1) as store:
                args.func(store, config, args)
        except KeyboardInterrupt:
            if not stays_up:
                raise
            print("stopped", file=sys.stderr, flush=True)
            return 130
        finally:
            if previous is not None:
                signal.signal(signal.SIGTERM, previous)
    except (Conflict, ValueError) as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    except TokenRefused as exc:
        print("error: %s.\nThe work in progress is kept. Set a token GitHub accepts and run again." % _line(str(exc), 400),
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
