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
from .pipeline import IDLE, Pipeline
from .planner import MockPlanner
from .sandbox import PlainRunner
from .store import Conflict, Store, fingerprint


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
    if adapter.get("kind", "mock") != "mock":
        raise SystemExit("only the mock adapter exists so far")
    script = json.loads((config["base_dir"] / adapter.get("script", "mock.json")).read_text())
    github = config.get("github", {})
    api = github.get("api_url", "https://api.github.com")
    token_env = github.get("token_env", "GITHUB_TOKEN")
    # Merging can use its own token, so the token that pushes branches need not be able to merge.
    merge_env = github.get("merge_token_env", token_env)
    planner = None
    if "planner" in config:
        if config["planner"].get("kind", "mock") != "mock":
            raise SystemExit("only the mock planner exists so far")
        planner = MockPlanner(json.loads((config["base_dir"] / config["planner"].get("plans", "plans.json")).read_text()))
    return Pipeline(store, config["home"], adapters={"mock": MockAdapter(script)},
                    github=GitHub(api, lambda: os.environ.get(token_env, "")),
                    merge_github=GitHub(api, lambda: os.environ.get(merge_env, "")),
                    planner=planner, runner=PlainRunner(), poll=int(config.get("poll_seconds", 15)))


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


def cmd_run(store, config, args):
    pipeline = build_pipeline(store, config)
    while True:
        state = pipeline.run()
        if args.once or state == IDLE:
            print(state)
            return
        time.sleep(pipeline.poll)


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
        attempts[row["task_id"]] = row
    for task in store.read("tasks"):
        attempt = attempts.get(task["id"], {})
        print("%-14s %-10s %-10s pr=%-5s %s" % (task["local_id"], task["state"], attempt.get("stage", "-"),
                                               attempt.get("pr_number") or "-", task["reason"] or ""))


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
    run.set_defaults(func=cmd_run)
    sub.add_parser("status").set_defaults(func=cmd_status)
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
