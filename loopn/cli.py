"""Command line entry: python3 -m loopn.cli --config loopn.toml <command>."""
from __future__ import annotations

import argparse
import getpass
import json
import os
from pathlib import Path
import sys
import time
import tomllib

from .adapters import MockAdapter
from .github import GitHub
from .pipeline import Pipeline
from .planner import MockPlanner
from .adapters.claude import ClaudeAdapter
from .planner import ClaudePlanner
from .sandbox import BwrapRunner, PlainRunner
from .store import Conflict, Store, acceptance_settings, fingerprint
from .tester import ClaudeTester, MockTester


def load_config(path):
    with open(path, "rb") as handle:
        config = tomllib.load(handle)
    for section in ("project", "policy"):
        if not isinstance(config.get(section), dict):
            raise SystemExit("config needs a [%s] table" % section)
    base = Path(path).resolve().parent
    config["home"] = Path(os.environ.get("LOOPN_HOME") or base / config.get("home", ".loopn"))
    config["base_dir"] = base
    return config


def build_pipeline(store, config):
    adapter = config.get("adapter", {})
    kind = adapter.get("kind", "mock")
    # A real agent always runs in the sandbox. The mock needs none unless one is asked for.
    sandbox = config.get("sandbox", {}).get("kind", "plain" if kind == "mock" else "bwrap")
    if sandbox not in ("bwrap", "plain") or (kind != "mock" and sandbox != "bwrap"):
        raise SystemExit("sandbox must be 'bwrap' for a real agent")
    runner = BwrapRunner() if sandbox == "bwrap" else PlainRunner()
    if kind == "mock":
        script = json.loads((config["base_dir"] / adapter.get("script", "mock.json")).read_text())
        adapters = {"mock": MockAdapter(script)}
    elif kind == "claude":
        adapters = {"claude": ClaudeAdapter(runner, binary=adapter.get("binary", "~/.local/bin/claude"),
                                            config_dir=adapter.get("config_dir", "~/.claude"),
                                            model=adapter.get("model"))}
    else:
        raise SystemExit("unknown adapter kind: %s" % kind)
    github = config.get("github", {})
    api = github.get("api_url", "https://api.github.com")
    token_env = github.get("token_env", "GITHUB_TOKEN")
    # Merging can use its own token, so the token that pushes branches need not be able to merge.
    merge_env = github.get("merge_token_env", token_env)
    planner = None
    if "planner" in config:
        planner_kind = config["planner"].get("kind", "mock")
        if planner_kind == "mock":
            planner = MockPlanner(json.loads((config["base_dir"] / config["planner"].get("plans", "plans.json")).read_text()))
        elif planner_kind == "claude" and kind == "claude":
            planner = ClaudePlanner(adapters["claude"])
        else:
            raise SystemExit("planner kind must be 'mock', or 'claude' with the claude adapter")
    tester = None
    if "tester" in config:
        tester_kind = config["tester"].get("kind", "mock")
        if tester_kind == "mock":
            tester = MockTester(json.loads((config["base_dir"] / config["tester"].get("tests", "hidden.json")).read_text()))
        elif tester_kind == "claude" and kind == "claude":
            tester = ClaudeTester(adapters["claude"])
        else:
            raise SystemExit("tester kind must be 'mock', or 'claude' with the claude adapter")
    if acceptance_settings(config["policy"])["hidden_tests"] and tester is None:
        raise SystemExit("policy.acceptance.hidden_tests is on, so the config needs a [tester] table")
    token = lambda: os.environ.get(token_env, "")
    return Pipeline(store, config["home"], adapters=adapters, github=GitHub(api, token), git_token=token,
                    merge_github=GitHub(api, lambda: os.environ.get(merge_env, "")),
                    planner=planner, tester=tester, runner=runner, poll=int(config.get("poll_seconds", 15)))


def _project_id(store, config):
    for row in store.read("projects"):
        if row["repository"] == config["project"]["repository"]:
            return row["id"]
    raise SystemExit("project is not registered; run `project add` first")


def cmd_project_add(store, config, args):
    print(store.project(config["project"]["name"], config["project"]["repository"], config["policy"]))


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
    print(store.decide(store.request_approval(args.phase, user), user, grant=not args.reject))


def _progress(store):
    goals = ["goal %s" % g["state"] for g in store.read("goals") if g["state"] != "DONE"]
    tasks = {t["id"]: t for t in store.read("tasks")}
    running = ["%s %s%s" % (tasks[a["task_id"]]["local_id"], a["stage"], " pr#%s" % a["pr_number"] if a["pr_number"] else "")
               for a in store.read("attempts") if a["state"] == "RUNNING"]
    done = sum(1 for t in tasks.values() if t["state"] == "COMPLETED")
    return "; ".join(goals + running + ["%d/%d tasks merged" % (done, len(tasks))])


def _pending(store):
    """(work is left, some of it is waiting on GitHub)."""
    attempts = [a for a in store.read("attempts") if a["state"] == "RUNNING"]
    goals = [g for g in store.read("goals") if g["state"] in ("QUEUED", "PLANNED", "RUNNING")]
    return bool(attempts or goals), any(a["stage"] in ("PUBLISHED", "CI_GREEN") for a in attempts)


def cmd_run(store, config, args):
    pipeline = build_pipeline(store, config)
    last, failures = None, 0
    while True:
        try:
            state = pipeline.tick()
            failures = 0
        except Exception as exc:   # network or git trouble: the attempt is kept, try again after a pause
            failures += 1
            if args.once or failures >= 10:
                raise
            print("retrying after error (%d): %s" % (failures, str(exc)[:200]), flush=True)
            time.sleep(max(pipeline.poll, 5))
            continue
        line = _progress(store)
        if args.follow and line != last:
            print(time.strftime("%H:%M:%S ") + line, flush=True)
            last = line
        if state == "progress":
            continue
        left, on_github = _pending(store)
        if args.once or not left:
            print("waiting" if on_github else "idle")
            return
        time.sleep(min(pipeline.poll, 5) or 0.2)


def cmd_goal_add(store, config, args):
    print(store.add_goal(_project_id(store, config), args.text))


def cmd_status(store, config, args):
    for goal in store.read("goals"):
        print("goal  %-12s %s%s" % (goal["state"], goal["text"][:60],
                                    "  [%s]" % goal["reason"] if goal["reason"] else ""))
    for phase in store.read("phases"):
        if phase["state"] == "AWAITING_APPROVAL":
            print("plan  awaiting your approval: loopn approve %s %s" % (phase["id"], phase["hash"]))
    attempts = {}
    for row in store.read("attempts"):
        attempts.setdefault(row["task_id"], []).append(row)
    for task in store.read("tasks"):
        tries = attempts.get(task["id"], [])
        last = tries[-1] if tries else {}
        print("%-14s %-10s %-10s pr=%-5s %s" % (task["local_id"], task["state"], last.get("stage", "-"),
                                               last.get("pr_number") or "-", task["reason"] or ""))
        hidden = store.hidden(task["id"])
        if hidden:
            print("  acceptance tests: %d file%s, written before the first attempt" % (
                len(hidden["tests"]), "" if len(hidden["tests"]) == 1 else "s"))
        for row in tries:
            print("  attempt %d  %-9s %-10s %s" % (row["n"], row["state"], row["stage"], (row["detail"] or "")[:150]))


def cmd_tests(store, config, args):
    """Print a task's stored acceptance tests. They are the owner's to read; the agent never gets them."""
    for task in store.read("tasks"):
        if task["local_id"] == args.task:
            hidden = store.hidden(task["id"])
            if hidden is None:
                raise SystemExit("task has no acceptance tests")
            print("What they check:")
            for behavior in hidden["behaviors"]:
                print("  - " + behavior)
            for path, text in sorted(hidden["tests"].items()):
                print("\n--- %s\n%s" % (path, text.rstrip("\n")))
            for path, text in sorted(hidden["canary"].items()):
                print("\n--- canary of %s (must fail on a correct change)\n%s" % (path, text.rstrip("\n")))
            return
    raise SystemExit("no such task")


def cmd_cancel(store, config, args):
    for task in store.read("tasks"):
        if task["local_id"] == args.task and task["state"] not in ("COMPLETED", "CANCELLED"):
            print(store.cancel(task["id"]))
            return
    raise SystemExit("no open task with that id")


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
    run.set_defaults(func=cmd_run)
    sub.add_parser("status").set_defaults(func=cmd_status)
    tests = sub.add_parser("tests", help="print a task's stored acceptance tests")
    tests.add_argument("task")
    tests.set_defaults(func=cmd_tests)
    cancel = sub.add_parser("cancel")
    cancel.add_argument("task")
    cancel.set_defaults(func=cmd_cancel)
    args = parser.parse_args(argv)
    config = load_config(args.config)
    try:
        with Store(config["home"] / "loopn.sqlite") as store:
            args.func(store, config, args)
    except (Conflict, ValueError) as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
