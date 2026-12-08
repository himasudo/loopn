# Loopn

**A self-hosted control plane for autonomous coding agents.**

Loopn turns a goal for a GitHub repository into a plan, delegates tasks to Claude Code or Codex, independently verifies their changes, and delivers pull requests with policy-controlled approval and merging.

The focus is not on generating more code. It is on making agent-generated changes verifiable, recoverable and safe to integrate.

## Features

- **Agent orchestration** — dependency-aware planning, Claude Code and Codex adapters, routing, retries and repair feedback.
- **Two subscriptions, two tiers** — run on a Claude Pro and a ChatGPT Plus login together: a stronger model at high effort plans, an efficient one implements, and a quota hit on one login moves the work to the other.
- **Independent verification** — protected paths, scope checks, secret scanning, project tests, optional hidden acceptance tests and mutation canaries.
- **Crash recovery** — durable SQLite state, leases, fencing and reconciliation of GitHub operations after interruption.
- **Parallel execution** — isolated task workspaces, serialized merges and re-verification when the base branch changes.
- **Sandboxing** — Linux bubblewrap and Landlock; agents do not receive the controller's GitHub token or repository history.
- **GitHub delivery** — pull requests, required CI checks, verified commit SHAs and configurable approval policies.
- **Dashboard** — follow goals, plans, tasks and agent output live; read each attempt's diff; approve plans and, in supervised mode, let a pull request merge; retry or cancel tasks; pause the controller; change models, routing, autonomy and notifications from a settings page that edits `loopn.toml`.
- **Accounts from the dashboard** — add another Claude or ChatGPT account, sign an expired login in again, or remove one, from the Agents page: Loopn runs the CLI's own sign-in and shows its link and code, and a running controller takes the new account on at once.
- **Real subscription limits** — each login's own meters (5-hour and weekly windows on Claude; Codex's windows) read without spending any of them; a used-up login is set aside until the exact reset time, then taken back.
- **Notifications** — desktop notices, phone notices through an [ntfy](https://ntfy.sh) topic, and browser notices when a plan or pull request waits for you, a task is blocked, a login needs you, or a goal is done.
- **Background service** — `loopn service install` runs `loopn up` as a systemd user service that survives closing the terminal and starts at login.

## Architecture

```mermaid
flowchart TD
    G[Goal] --> P[Planner]
    P --> Q[Task queue]
    Q --> A[Sandboxed coding agent]
    Q --> T[Independent test writer]
    A --> V[Verifier]
    T --> V
    V -->|Rejected: retry or block| Q
    V -->|Accepted| PR[GitHub pull request]
    PR --> CI[Required CI checks]
    CI -->|Pass and policy allows| M[Merge]
    S[(SQLite execution state)] --- Q
    S --- V
    S --- PR
```

The controller owns execution state, Git credentials, verification and publishing. Coding agents operate on isolated copies of the repository; test commands run separately without network access. Hidden acceptance tests, when enabled, are written before implementation and withheld from the coding agent.

## Quick start

**Requirements:** Python 3.11+, Git 2.38+. For real agents, use Linux with bubblewrap, Landlock support (kernel 6.7+), a configured agent CLI and a non-root account.

```bash
git clone https://github.com/himasudo/loopn.git
cd loopn
python3 -m venv .venv
source .venv/bin/activate
pip install .
loopn demo
```

The demo requires no agent subscription, GitHub token or network access at runtime. It exercises the real pipeline with scripted agents and a local GitHub stand-in: a successful change, a failed change repaired on retry, and a change blocked by the verifier.

### Use with a GitHub repository

Sign in to each CLI once on its own first (`claude`, then `/login`; `codex login`): Loopn uses those logins, and the desktop apps' logins are not shared with the CLIs. More accounts can be added later from the dashboard (Agents → Add account). Then run these commands from a checkout of a test repository:

```bash
export GITHUB_TOKEN=...  # fine-grained token scoped to the target repository
loopn init --agent claude --agent codex --tiered
loopn doctor
loopn project add
loopn goal add "Describe the change you want"
loopn up                 # the controller and the dashboard; `loopn run` is the controller alone
```

`--tiered` writes two agents per CLI that share one login: `claude-plan` (Opus, high effort) and `codex-plan` (high effort) plan, `claude-work` (Sonnet) and `codex-work` (medium effort) write the code and the hidden tests. Leave out `--tiered` for one agent per CLI, or `--agent codex` for one subscription. Model names and efforts are plain settings in `loopn.toml`; see [Subscriptions and model tiers](docs/technical-reference.md#subscriptions-and-model-tiers).

Before running, review the generated `loopn.toml`: restrict allowed paths, enable hidden acceptance tests and configure required CI checks. Use supervised mode for initial trials. An empty required-check list does not gate merging on CI.

| Autonomy mode | Plan approval | Merge |
| --- | --- | --- |
| `autonomous` (default) | Within policy limits | Automatic |
| `assisted` | Manual | Automatic |
| `supervised` | Manual | Manual |

### Monitor execution

```bash
loopn up        # prints http://127.0.0.1:8470/#token=... ; open it
loopn status    # the same picture in the terminal
loopn limits    # each login's limits: how much of each window is used, and when it resets
loopn merge mul # supervised: let task mul's pull request merge once its checks pass
loopn pause     # start nothing new; `loopn resume` goes on
loopn agents    # versions, cooldowns, `--ready NAME` ends one early
```

`loopn serve` runs the dashboard alone, beside a `loopn run` started elsewhere. To keep Loopn running after you close the terminal:

```bash
loopn service install   # a systemd user service; `loopn service status` prints the dashboard's address
```

![The Loopn dashboard: goals awaiting approval, agents and their subscriptions, and recent activity](docs/dashboard.png)

## Testing and validation

```bash
python3 -m unittest discover -s tests -v
```

The existing test suite covers crash injection, retries, concurrency, GitHub failure simulation, sandbox boundaries and attempts to manipulate verification. The documented scripted cheat suite rejected 17 of 17 cases with hidden acceptance tests enabled. This is not a guarantee against all forms of test manipulation.

A real Claude Code run successfully planned and delivered two changes through GitHub Actions: [PR #1](https://github.com/himasudo/loopn-demo/pull/1) and [PR #2](https://github.com/himasudo/loopn-demo/pull/2).

## Project status

Experimental, single-controller software. Codex, parallel execution and several advanced verification and recovery paths have been tested with mocks or stand-in CLIs, but have not yet been validated end-to-end with real agents. Use a disposable repository and review the security limitations before enabling unattended merging.

## Documentation

[Technical reference](docs/technical-reference.md) — configuration, sandbox boundaries, architecture details, execution stages, recovery, evaluation, known limitations and CLI usage.

## License

Loopn is licensed under the [MIT License](LICENSE).

Copyright © 2026 Himanshu Kandpal.
