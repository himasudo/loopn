# Loopn specification

Last updated: 2026-10-25. Type: spec. Related: [plan](00-PLAN.md), [threat model](02-THREAT-MODEL.md), [HLD](03-HLD.md), [LLD](04-LLD.md).

This file says **what** Loopn must do and what it must not do. It does not say how. It is edited when a requirement changes, and each change gets a line in [06-DECISIONS.md](06-DECISIONS.md).

## 1. Problem

Coding agents (Codex CLI, Claude Code and others) work well on one task in one session. They do not by themselves:

- keep a plan across many tasks and across merges,
- check their own work independently of what they report,
- keep an approval from being widened by the agent,
- survive a crash or a quota or login failure without losing track of state or repeating an action,
- switch between providers when one has run out of allowance.

Loopn is a control plane that sits above one or more agent CLIs and provides those things for one or more repositories. The owner stays in control of approval and merge.

## 2. Goals and non-goals

Goals:
1. Run approved tasks through an agent, verify the result independently, publish it as a pull request, and bind the CI result to the exact commit.
2. Work with agents the owner already pays for (subscription CLIs), and with API-key endpoints under explicit budgets.
3. Route each task to an available adapter by rules, and handle login expiry and quota exhaustion as adapter states, not task failures.
4. Make verification hard to game.
5. Be useful beyond one laptop: several repositories, several workers, Postgres, standard observability exports.
6. Be understandable. The docs describe every component, tool and decision, and are updated with the code.

Non-goals:
- Being an agent. Loopn does not build prompts for a model loop, expose tools to a model, or execute tool calls. Those belong to the agent CLI.
- Multi-tenant hosting. One deployment has one owner (or one team that shares one set of repositories and uses its own credentials).
- Pooling, reselling or intermediating anyone's subscription credentials.
- Automatic merging.
- Replacing GitHub as the record of source, review and CI.

## 3. Deployments

| Name | Description | Store | Workers |
| --- | --- | --- | --- |
| A. Laptop | One owner, one machine, subscription CLIs. Default | SQLite | 1, in the controller process |
| B. Server | One team, one server, several repositories, optional API-key adapters | Postgres | N processes |
| C. Demo | Mock adapter, Prometheus, Grafana, compose file | SQLite or Postgres | N processes |

## 4. Glossary

| Term | Meaning |
| --- | --- |
| Project | A registered repository plus its policy |
| Policy | Per-project settings: build and test commands, protected paths, allowed adapters, required CI checks, author identity. Its hash is recorded in every approval |
| Phase | A versioned set of tasks proposed for approval. Identified by project and revision |
| Manifest | The phase content: tasks, scope, limits. Hashed as canonical JSON |
| Task | One unit of work in a phase, with kind, dependencies and acceptance text |
| Attempt | One run of one task on one adapter. A task has at most `max_attempts` attempts |
| Adapter | Code that launches one kind of agent and reports a result in a common shape |
| Workspace | A throwaway directory containing a copy of the base commit, where the agent runs |
| Verifier | Supervisor-side process that checks the agent's result on a clean checkout |
| Verdict | Verifier output, bound to base commit, tree hash, test command hash and policy hash |
| Checkpoint | Short structured record of a finished attempt for the next attempt or adapter |
| Journal | The durable record of runs and events kept by Loopn |
| Lease | Time-limited claim by a worker on an attempt, renewed by heartbeat |
| Fence | A number that increases whenever a claim is re-issued. Writes carrying an old fence are rejected |
| Operation | A durable record of an external effect (push, PR creation) with an idempotency key |
| Reconcile | Compare Loopn's record with GitHub's actual state before acting after a crash or doubt |

## 5. Requirements

Verify column: **T** automated test, **D** demonstration, **R** review of design or code. Milestones are in [00-PLAN.md](00-PLAN.md).

### 5.1 Functional (FR)

| ID | Requirement | Acceptance criterion | M | Verify |
| --- | --- | --- | --- | --- |
| FR-01 | Register projects with a policy | A project with policy is stored. Changing policy pauses its unapproved and approved phases | 1 | T |
| FR-02 | Validate phase manifests | Unknown fields, cycles, unknown dependencies, more than 100 tasks, attempts above 3 and runtime above 3600 s are rejected | 1 | T |
| FR-03 | Approve an exact manifest | Approval binds manifest hash, phase version and policy hash. A changed manifest, stale version or expired nonce is refused | 1 | T |
| FR-04 | Run a task in a sandboxed workspace through an adapter | Workspace built from the base commit. Agent runs under the sandbox rules in SEC-02. Result recorded | 2 | T, D |
| FR-05 | Verify independently | Verdict computed on a clean checkout by Loopn, not from the agent's report | 2 | T |
| FR-06 | Publish through the supervisor | Loopn creates the commit from the verified tree, pushes a branch, opens a PR. The agent holds no GitHub credential | 2 | T, D |
| FR-07 | Bind CI to the exact head | A task is ready only when every required check run on the pushed head SHA from the configured app has concluded `success`. A skipped required check counts as not ready | 2 | T |
| FR-08 | Owner merges in GitHub | Loopn observes the merge, records the merge commit, and releases dependent tasks. Loopn never merges | 2 | T, D |
| FR-09 | Mock adapter | Deterministic scripted scenarios (success, test failure, scope violation, quota, login expiry, hang, crash, flaky) usable in tests and demos | 2 | T |
| FR-10 | Route per task | Router picks an adapter from rules in config using task kind, adapter state, budget and preference. The decision and reason are journaled | 3 | T |
| FR-11 | Handle adapter state | `auth_expired` pauses the adapter and notifies the owner. `quota_exhausted` backs off or routes elsewhere. Neither consumes a task attempt | 3 | T |
| FR-12 | Resume across adapters | A later attempt starts from the Git state and a structured checkpoint, never from a copied partial workspace | 3 | T |
| FR-13 | Control commands | Pause, cancel and reject work from the CLI. Cancel of an active task stops the process tree | 1, 3 | T |
| FR-14 | API-key adapters | Any Anthropic-compatible or OpenAI-compatible endpoint can drive a supported agent CLI through configuration only | 4 | T, D |
| FR-15 | Budgets | Per-task and per-day spend caps stop a run and record `budget_exceeded` | 4 | T |
| FR-16 | Observability exports | Journal events export as OTLP spans and metrics and as a Prometheus endpoint. Off by default | 5 | T, D |
| FR-17 | Store interface | SQLite and Postgres pass the same store test suite | 2, 6 | T |
| FR-18 | Worker pool | N workers claim attempts through leases. Exactly one active attempt per repository | 6 | T |
| FR-19 | Resource-aware admission | A task is admitted only when free memory and memory pressure allow its limit | 6 | T |
| FR-20 | Mobile-first UI | Approve, reject, pause, cancel and see state from a phone over Tailscale | 7 | D |
| FR-21 | Configuration file | One TOML file defines adapters, routing, budgets, sandbox, store and exporters. Invalid config fails at start | 3 | T |

### 5.2 Security (SEC)

| ID | Requirement | Acceptance criterion | M | Verify |
| --- | --- | --- | --- | --- |
| SEC-01 | The agent has no GitHub credential and no access to Loopn state | Inside the sandbox, the database path, controller socket and publisher token are not visible | 2 | T |
| SEC-02 | Sandbox | Unprivileged user, own mount and PID namespace, only the workspace and required runtime visible, no container runtime socket, cgroup limits on memory, processes and CPU, network limited to what spike S1 decides | 2 | T |
| SEC-03 | Credential isolation per adapter | Each adapter runs with its own home directory holding only its own login. One adapter cannot read another's credentials or the owner's home | 2 | T |
| SEC-04 | Scope enforced after the run | Changed paths are checked against allowed paths. Writes to protected paths fail the task unless the approved manifest lists them. Symlinks leaving the tree, mode changes to executable or setuid, and submodule changes are rejected | 2 | T |
| SEC-05 | Verification uses supervisor-controlled inputs | Test commands and configuration come from the base commit and policy, not from the agent's working tree | 2 | T |
| SEC-06 | Secret scan before publish | A diff containing a credential pattern blocks publication | 2 | T |
| SEC-07 | Repository-supplied agent configuration is pinned | Hooks, MCP server definitions, and agent instruction files in the base tree are either in the approved manifest hash or the run is refused. Claude Code run non-interactively loads project hooks and MCP servers from the working directory unless bare mode is used | 2 | T |
| SEC-08 | Least-privilege publishing credential | The token can push to one repository and open PRs, cannot merge, and branch protection is required | 2 | R |
| SEC-09 | Authenticated UI | Tailnet identity plus session, CSRF and Origin checks, replay protection on approvals | 7 | T |
| SEC-10 | No credential intermediation | Loopn never stores, copies or forwards subscription OAuth tokens. Each owner's agent CLI uses that owner's own login. No shared login pools | 2 | R |
| SEC-11 | Redaction | Secrets are removed from journal records, logs and exports before they are written | 2 | T |
| SEC-12 | Authorship control | Loopn builds every commit. Author identity comes from project policy (name and email may be empty). Messages come from a template. No attribution trailers are added. Agent-written commit messages are discarded | 2 | T |

### 5.3 Reliability (REL)

| ID | Requirement | Acceptance criterion | M | Verify |
| --- | --- | --- | --- | --- |
| REL-01 | No duplicate external effect after a crash | With SIGKILL injected at each pipeline stage, a restart never produces a second push or PR. Unknown operations are reconciled against GitHub first | 2 | T |
| REL-02 | No retries beyond approval | A task never gets more attempts than `max_attempts`. Adapter failures such as quota or login expiry do not count and do not loop | 2, 3 | T |
| REL-03 | Idempotent operations | Repeating an operation with the same key and input returns the same record. The same key with different input is refused | 1 | T |
| REL-04 | Fail closed on restart | Running attempts become interrupted, approved phases pause for recovery, nothing resumes without reconciliation | 1 | T |
| REL-05 | Runtime limits | An attempt exceeding its runtime limit has its whole process tree killed | 2 | T |
| REL-06 | Consistent backups | Backup is a verified, consistent snapshot published atomically and never overwrites an existing file | 1 | T |
| REL-07 | Bounded disk use | Workspaces, logs and transcripts follow a small lifecycle policy. Full transcripts are kept only for failed runs, size-capped | 3 | T |

### 5.4 Verification strength (VER)

| ID | Requirement | Acceptance criterion | M | Verify |
| --- | --- | --- | --- | --- |
| VER-01 | Protected test infrastructure | Edits to test files, test configuration, build files and CI workflows are rejected unless approved | 2 | T |
| VER-02 | Clean checkout | Tests run on the base commit plus the agent's diff in a fresh directory with a clean environment and no network | 2 | T |
| VER-03 | Weakened-test detection | Deleted tests, new skip or expected-failure markers, trivially true assertions and broadened exception handling are flagged | 2 | T |
| VER-04 | Determinism check | Tests run a configurable number of times. Differing results fail the task as non-deterministic | 3 | T |
| VER-05 | Special-casing detection | Literals copied from test inputs into source, and branches on test environment variables, are flagged | 3 | T |
| VER-06 | Hidden tests | A held-out test set the agent never sees decides pass or fail | 7 | T |
| VER-07 | Coverage of changed lines | Changed source lines must be executed by the tests. Mutation testing on changed code is optional | 7 | T |

### 5.5 Observability (OBS)

| ID | Requirement | Acceptance criterion | M | Verify |
| --- | --- | --- | --- | --- |
| OBS-01 | Journal | One row per attempt with adapter, model, config version, base SHA, tree hash, timings, termination, exit status, test counts, verdict, retries, files changed, scope violations, usage, peak memory, failure reason | 2, 3 | T |
| OBS-02 | Stable event schema | Events carry a schema version. Existing fields are not changed without a version bump | 2 | T |
| OBS-03 | Exporters read the journal only | Exporters have no write path into controller state | 5 | R |
| OBS-04 | OTLP | Spans per attempt and per stage, and metrics, exported to a configured endpoint | 5 | T |
| OBS-05 | Prometheus | `/metrics` endpoint with the metric set in LLD section 10. Labels have bounded cardinality | 5 | T |
| OBS-06 | Dashboard | A sample Grafana dashboard shows runs, failures, latency and cost | 5 | D |
| OBS-07 | Usage and cost | Token counts and cost are recorded where the CLI reports them and marked as estimates | 4 | T |
| OBS-08 | Off by default | No exporter runs and no port opens unless configured | 5 | T |

### 5.6 Scale (SCL)

| ID | Requirement | Acceptance criterion | M | Verify |
| --- | --- | --- | --- | --- |
| SCL-01 | Per-repository exclusivity | Two workers never run attempts on the same repository at once | 6 | T |
| SCL-02 | Lease expiry | A worker that stops heartbeating loses its lease. Its attempt becomes interrupted and blocked for reconciliation, never re-run automatically | 6 | T |
| SCL-03 | Fencing | A write carrying a stale fence is rejected | 6 | T |
| SCL-04 | Scale test | With the mock adapter and random worker kills, N workers drain M tasks across several repositories with no duplicate PRs. Proposed N = 10, M = 500, to be adjusted after measuring | 6 | T |
| SCL-05 | Leader election | Exactly one control-plane instance schedules at a time | 6 | T |

### 5.7 Cost (CST)

| ID | Requirement | Acceptance criterion | M | Verify |
| --- | --- | --- | --- | --- |
| CST-01 | Zero spend by default | With the default config, no metered API is called | 2 | T |
| CST-02 | Demonstrable cheaply | The demo plan in the plan document runs on the mock adapter, one subscription, and free or about $10 endpoints | 6 | D |

### 5.8 Documentation (DOC)

| ID | Requirement | Acceptance criterion | M | Verify |
| --- | --- | --- | --- | --- |
| DOC-01 | Docs change with code | CI fails when `loopn/` changes and `docs/` does not | 2 | T |
| DOC-02 | Every tool documented | Each tool used is in [05-TOOLS.md](05-TOOLS.md) with an official link and a verified flag | 2 | R |
| DOC-03 | Per-task summary | Each completed task adds a summary of at most five lines to the LLD change notes | 2 | R |
| DOC-04 | Decisions recorded | Each real choice has an entry in [06-DECISIONS.md](06-DECISIONS.md) | 2 | R |

## 6. Constraints and assumptions

- Python 3.11 or later, from the existing README. Standard library first.
- Linux host with user namespaces and cgroup v2 for the sandbox (spike S4).
- GitHub is the remote and the CI provider.
- The owner has at least one working agent CLI login or API key.
- Agent CLI behaviour changes between versions. Adapters pin and record the CLI version in the journal.

## 7. Existing behaviour that must not regress

The 40 M1 tests encode these rules. They carry over into the new module layout:
- One writer process per database (file lock). Foreign-owned or group-readable database files are refused.
- Approvals bind manifest hash, phase version and policy hash, expire, and are idempotent.
- A new phase revision supersedes older unapproved or approved revisions of the same project.
- A task starts only when its dependencies are COMPLETED. A code task that passes becomes AWAITING_MERGE, not COMPLETED.
- A restart marks running attempts interrupted and pauses approved phases for recovery.

## 8. Open questions

| ID | Question | Resolved by |
| --- | --- | --- |
| OQ-1 | Provider terms for automated use of each authentication mode. Checked on 2026-10-25: Anthropic's support article says `claude -p` and the Agent SDK can still be used with subscription limits, that Max and Team plans gained monthly API credits on 2026-10-07, and that an earlier announced change was paused "for now". Anthropic's Claude Code legal page says advertised limits assume ordinary individual use, and that developers must not route requests through subscription credentials on behalf of their users. OpenAI's Codex docs say API keys are the right default for automation, ChatGPT-managed login is for trusted runners only, and not for public or open-source repositories. ChatGPT plan terms for automation were not read | Spike S6 |
| OQ-2 | Whether bubblewrap works unprivileged on the target Ubuntu version | Spike S4 |
| OQ-3 | The egress design: provider reachable, everything else blocked | Spike S1 |
| OQ-4 | Whether subscription quota state is observable | Spike S3 |
| OQ-5 | Which GitHub credential can read check runs with least privilege | Spike S5 |
| OQ-6 | Codex error events for auth and quota failures | Spike S2 |
| OQ-7 | Data handling of cheap and free endpoints. Many free tiers use prompts for training, so they are limited to public repositories | Policy field `data_class` per adapter, set by the owner |
| OQ-8 | Which of the open M2 PRs are reused | M1.5 |
