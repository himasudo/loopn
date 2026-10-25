# Loopn high-level design

Last updated: 2026-10-25. Type: HLD. Related: [spec](01-SPEC.md), [threat model](02-THREAT-MODEL.md), [LLD](04-LLD.md), [tools](05-TOOLS.md), [decisions](06-DECISIONS.md).

How to read: sections 1 to 3 give the picture. Section 4 follows one task from start to merge. Sections 5 to 9 explain each part. Section 10 onward covers failure handling, scale and deployment. Each component names its status: **Implemented**, **Open PR**, or **Designed**.

## 1. What Loopn is

Loopn is a control plane. The owner approves a phase (a set of tasks). Loopn runs each task through an agent CLI in a sandbox, checks the result itself, publishes it as a pull request, waits for CI on that exact commit, and moves on after the owner merges. It records what happened so it can recover from crashes and choose between agents.

Loopn does not run the model loop. The agent CLI does that.

Beyond running approved tasks, Loopn can take an owner goal and propose the roadmap (planner), repair failed attempts within the approved attempt limit, recover from crashes without the owner when it can establish the previous state safely, route using its own history, and, only if the owner enables it, merge pre-authorized kinds of change. The owner authorizes a bounded amount of autonomy upfront. The rules that never relax are in [LLD section 17.1](04-LLD.md).

## 2. Context

```mermaid
flowchart LR
    OWN["Owner"]
    subgraph LOOPN["Loopn"]
        CP["Control plane"]
        WK["Workers"]
    end
    CLI1["Codex CLI"]
    CLI2["Claude Code CLI"]
    API["API-key endpoints"]
    GH["GitHub: repos, PRs, CI"]
    OBS["Prometheus, Grafana, OTLP collector"]
    OWN -->|"approve, cancel, view"| CP
    OWN -->|"review, merge"| GH
    CP --> WK
    WK -->|"launch"| CLI1
    WK -->|"launch"| CLI2
    CLI2 -.->|"base URL setting"| API
    CLI1 -.->|"key setting"| API
    CP -->|"push, PR, read checks"| GH
    CP -.->|"export, optional"| OBS
```

Solid arrows are always present. Dotted arrows are optional or configuration-dependent.

## 3. Components

| Component | Responsibility | Trust zone | Status | Milestone |
| --- | --- | --- | --- | --- |
| Domain: manifest, policy, states | Validate manifests, hash them, define legal state transitions | Z1 | Implemented (in `store.py`) | 1 |
| Store | Durable state behind one interface. SQLite first, Postgres later | Z1 | Implemented (SQLite, unsplit) | 1, 2, 6 |
| Controller | Approvals, claims, restart fencing, cancellation | Z1 | Implemented | 1 |
| Planner | Turns an owner goal into a draft manifest in a read-only workspace. Output is untrusted until the owner approves its hash | Z1 launches, Z2 runs | Designed | 4 |
| Repair and recovery policy | Decides repair attempts from verifier output and automatic resumption from the attempt stage | Z1 | Designed | 4 |
| Autonomy policy | Per-project levels and settings that gate repair, recovery and merge | Z1 | Designed | 5 |
| Project memory | Source-linked records and bounded context packages. Feeds routing and prompts | Z1 | Designed | 5 |
| Merge module | Optional auto-merge with its own credential. Off by default | Z1 | Designed | 5 |
| Scheduler and router | Pick the next eligible task and an adapter for it | Z1 | Designed | 2, 3, 6 |
| Adapters | Launch one kind of agent and normalize its result | Z1 launches, Z2 runs | Designed. Codex diagnostics in open PRs | 2, 3, 4 |
| Sandbox | Workspace, namespaces, cgroup limits, egress rule | Z1 builds, Z2 lives in it | Designed. Containment in open PRs | 2 |
| Verifier | Scope check, clean checkout, scans, test run, verdict | Z1 orchestrates, Z3 runs tests | Designed. Source freezing in open PRs | 2 |
| Publisher | Commit, push, PR, CI check, merge observation | Z1 | Designed. Exact CI and journal in open PRs | 2 |
| Reconciler | Compare Loopn's record with GitHub after a crash or doubt | Z1 | Designed | 2 |
| Journal | Runs and events, the source for exporters and scheduling | Z1 | Designed. `events` table implemented | 2, 3 |
| Exporters | OTLP and Prometheus, read-only over the journal | Z1 | Designed | 5 |
| Workers | Execute claimed attempts. In process for deployment A | Z1 | Designed | 2, 6 |
| API and UI | Owner interface over Tailscale | Z1 | Designed | 7 |
| Mock adapter | Deterministic fake agent for tests, demos and scale proof | Z1 | Designed | 2 |

## 4. One task from start to merge

```mermaid
sequenceDiagram
    autonumber
    participant O as Owner
    participant C as Controller
    participant S as Scheduler
    participant W as Worker
    participant A as Agent in sandbox
    participant V as Verifier
    participant P as Publisher
    participant G as GitHub
    O->>C: approve phase, manifest hash
    C->>C: bind hash, version, policy, expiry. create queued tasks
    S->>S: choose eligible task and adapter
    S->>W: lease attempt with fence
    W->>W: build workspace from base commit
    W->>A: launch agent with task prompt and limits
    A-->>W: exit, final message, usage
    W->>V: extract changes from workspace
    V->>V: scope check, secret scan, clean checkout, tests
    V-->>C: verdict bound to base, tree, command, policy
    C->>P: publish intent with idempotency key
    P->>G: push branch and open PR
    G-->>P: required checks on head SHA
    P-->>C: checks green on exact head
    O->>G: review and merge
    P->>G: observe merge
    P-->>C: task completed, dependents released
```

Notes on each step:
1. Approval is the only way work becomes runnable. The approval is tied to the exact manifest hash, so a changed manifest needs a new approval.
2. A task is eligible when its phase is approved and not expired, all its dependencies are COMPLETED, no other attempt is active on its repository, an adapter is available, the budget allows it and resources allow it.
3. The agent sees a copy of the base commit. It has no GitHub credential and cannot reach Loopn's state.
4. Loopn recomputes everything the agent claims. It reads the changed files itself, applies them to a clean checkout of the base, and runs the policy's test command in a separate sandbox.
5. Publishing is recorded as an operation with an idempotency key before it happens. After a crash, Loopn asks GitHub what exists before acting again.
6. By default Loopn does not merge. The task becomes AWAITING_MERGE after green checks and COMPLETED only after Loopn sees the merge. With auto-merge enabled for the project and a qualifying change, Loopn merges itself (step 5 of section 9).

### 4.1 Goal to roadmap (M4)

```mermaid
flowchart LR
    G["Owner goal"] --> PR["Planner run, read-only workspace"]
    PR --> VL{"Validate manifest, scope, limits"}
    VL -->|"invalid, first time"| PR
    VL -->|"invalid again"| RJ["Plan rejected"]
    VL -->|"valid"| SB["Submitted as phase revision"]
    SB --> AP{"Owner approves exact hash"}
    AP -->|"yes"| TQ["Tasks queued"]
    AP -->|"no"| RJ
```

### 4.2 Repair and recovery (M4)

```mermaid
flowchart TD
    V["Verifier result"] --> D{"Result"}
    D -->|"pass"| PUB["Publish"]
    D -->|"hard-gate failure"| BL["BLOCKED, owner notified"]
    D -->|"repairable failure"| AT{"Attempts left?"}
    AT -->|"yes"| FB["Build feedback from observed failure"]
    FB --> NA["New attempt from base plus previous tree"]
    NA --> V
    AT -->|"no"| BL
    CR["Controller restart"] --> ST{"Attempt stage and operations"}
    ST -->|"before any external effect"| RQ["Task back to queue"]
    ST -->|"operation unknown"| RC{"GitHub evidence unambiguous?"}
    RC -->|"yes"| CT["Confirm or retry once, continue"]
    RC -->|"no"| BR["BLOCKED_RECONCILIATION"]
```

## 5. State machines

Existing states come from `loopn/store.py`. States marked planned are added in M2.

### Phase

```mermaid
stateDiagram-v2
    [*] --> AWAITING_APPROVAL: proposed
    AWAITING_APPROVAL --> APPROVED: grant
    AWAITING_APPROVAL --> REJECTED: reject
    AWAITING_APPROVAL --> SUPERSEDED: newer revision
    APPROVED --> SUPERSEDED: newer revision
    AWAITING_APPROVAL --> PAUSED: policy changed
    APPROVED --> PAUSED: policy changed
    APPROVED --> PAUSED_RECOVERY: controller restart
```

An approval lasts 7 days (`authorized_until`). After that the phase no longer authorizes work.

### Task

```mermaid
stateDiagram-v2
    [*] --> QUEUED: phase approved
    QUEUED --> ACTIVE: claim
    ACTIVE --> AWAITING_MERGE: code task passed
    ACTIVE --> COMPLETED: non-code task passed
    ACTIVE --> BLOCKED: failed or unauthorized
    ACTIVE --> STOPPING: cancel requested
    STOPPING --> CANCELLED: process stopped
    ACTIVE --> BLOCKED_RECONCILIATION: restart during attempt
    QUEUED --> BLOCKED: policy changed or superseded
    QUEUED --> BLOCKED_RECONCILIATION: restart
    AWAITING_MERGE --> COMPLETED: merge observed (planned)
    AWAITING_MERGE --> BLOCKED: PR closed unmerged (planned)
    QUEUED --> CANCELLED: cancel
    BLOCKED --> CANCELLED: cancel
    AWAITING_MERGE --> CANCELLED: cancel
    BLOCKED_RECONCILIATION --> CANCELLED: cancel
```

Reconciliation exits (BLOCKED_RECONCILIATION back to QUEUED after GitHub state is confirmed) are designed in [LLD section 7](04-LLD.md) and do not exist yet.

### Attempt stages (planned)

An attempt keeps its existing state (`RUNNING`, `PASSED`, `FAILED`, `CANCELLED`, `INTERRUPTED`) and gains a `stage` column: `PREPARING`, `AGENT`, `EXTRACTING`, `VERIFYING`, `PUBLISHING`, `AWAITING_CI`. The stage tells recovery which external effects may already have happened.

## 6. Adapter layer

An adapter turns "run this task with this model under these limits" into a process, and turns the process result into a common record: termination reason, exit code, final message, usage, log tail.

Adapter kinds:

| Kind | Auth mode | Typical use |
| --- | --- | --- |
| `codex_cli` | Saved ChatGPT login, or `CODEX_API_KEY` | Codex on a Plus plan or API key |
| `claude_cli` | Saved Claude login, or `ANTHROPIC_API_KEY` | Claude Code on a Pro or Max plan or API key |
| `claude_cli` with base URL | API key for a compatible endpoint | Low-cost or free providers |
| `mock` | None | Tests, demos, scale proof |

Adapter state is separate from task state. States: `ok`, `auth_expired`, `quota_exhausted`, `unavailable`. A login or quota failure changes the adapter's state and pauses new work on it. It does not mark the task failed and does not use up one of the task's attempts. Retry time comes from the adapter's reported reset time when available, otherwise from backoff.

Routing is rule-based from the config file: match on task kind and labels, then the first adapter in the list that is `ok`, within budget, and allowed by the project's `data_class`. If none qualifies, the task waits with a recorded reason and a next-check time.

## 7. Sandbox

The agent runs as an unprivileged user inside:
- a new mount namespace showing the workspace and a read-only runtime (Python, Node, git) and nothing else,
- a new PID namespace and session,
- a per-adapter home directory containing only that adapter's login,
- cgroup v2 limits on memory, process count and CPU,
- a network rule that allows the model provider and nothing else (spike S1).

Why not a container engine: it adds a daemon and a socket that must never be visible to the agent. Bubblewrap and cgroups need no daemon. The details are in [LLD section 5](04-LLD.md) and [ADR-0005](06-DECISIONS.md).

## 8. Verification pipeline

```mermaid
flowchart LR
    W["Workspace after agent exit"] --> X["Extract changed files by comparing against base tree"]
    X --> SC{"Scope check: allowed paths, protected paths, symlinks, modes"}
    SC -->|"fail"| BL["BLOCKED with reason"]
    SC -->|"pass"| CK["Fresh checkout of base plus changes"]
    CK --> SS{"Secret scan on diff"}
    SS -->|"fail"| BL
    SS -->|"pass"| HE{"Weakened-test and special-casing flags"}
    HE -->|"fail"| BL
    HE -->|"pass"| RT["Run policy test command in verification sandbox, N times"]
    RT --> VD{"Verdict"}
    VD -->|"fail or non-deterministic"| BL
    VD -->|"pass"| REC["Verdict record bound to base, tree, command, policy"]
```

Everything in this pipeline runs on files Loopn read itself. It never uses the workspace's `.git`, its test configuration, or the agent's account of what it did.

## 9. Publication

1. Loopn builds a commit whose tree equals the verified tree. Author comes from project policy, message from a template. No trailers are added. The agent's own commit messages are discarded.
2. It records a PUSH intent (idempotency key = attempt id plus tree hash), pushes `loopn/<phase>/<task>`, records a PR intent, opens the PR.
3. It polls check runs for the pushed head SHA from the configured app, comparing against the policy's required check names. A required check that was skipped does not count as passing.
4. When all required checks conclude `success`, the task becomes AWAITING_MERGE and the owner is notified.
5. If auto-merge is enabled for the project and the change qualifies (kind, diff paths, verdict, exact-head checks, branch protection), Loopn merges with its separate credential ([LLD section 17.3](04-LLD.md)). Otherwise the owner merges. In both cases Loopn then reads the PR (`merged`, `merge_commit_sha`) and the resulting commit on the base branch. If its tree differs from the verified tree (base moved, squash or rebase), the task records `merged_with_drift`. Dependents start from the new base commit in either case.

## 10. Failure handling

| Event | Detection | Response |
| --- | --- | --- |
| Controller crash or restart | Startup finds RUNNING attempts | Attempts become INTERRUPTED. Tasks become BLOCKED_RECONCILIATION. Approved phases become PAUSED_RECOVERY. Unconfirmed operations become UNKNOWN. Nothing re-runs automatically |
| Controller crash, project has `auto_recover = safe` (M4) | Startup classifies each interrupted attempt by stage | Before any external effect: back to the queue, bounded by `max_interruptions`. Unknown operation: resume only after unambiguous GitHub evidence. Otherwise as the row above |
| Crash between push and PR | Operation in UNKNOWN | Reconciler asks GitHub whether the branch and PR exist, then confirms or retries once under the same key |
| Agent hangs | Runtime limit | Kill process tree. Attempt FAILED with reason `timeout` |
| Agent exceeds memory or process limits | cgroup events | Attempt FAILED with reason `resource_limit` |
| Login expired | Adapter error classification | Adapter `auth_expired`. Owner notified. Task waits or routes elsewhere. No attempt consumed |
| Quota exhausted | Adapter error classification | Adapter `quota_exhausted` with retry time. Same handling |
| Scope violation | Scope check | Task BLOCKED with the paths listed |
| Tests fail | Verifier | Repairable: a new attempt with observed failure feedback while attempts remain (M4). Otherwise task BLOCKED with the failure summary in the checkpoint |
| Non-deterministic tests | Repeated runs differ | Task BLOCKED with reason `nondeterministic` |
| CI red | Check conclusion | Repairable while attempts remain (M4): a repair attempt adds a commit to the task's PR branch. Otherwise task BLOCKED with the failing check names |
| PR closed unmerged | PR state | Task BLOCKED with reason `pr_closed` |
| Worker disappears (M8) | Lease expiry | Same as controller crash for that attempt only |
| Budget reached (M6) | Usage tracking | Process stopped. Attempt FAILED with reason `budget_exceeded` |

## 11. Observability

The journal is the source. Exporters only read it ([ADR-0007](06-DECISIONS.md)).

```mermaid
flowchart LR
    EV["Controller and workers emit events"] --> JR[("Journal tables")]
    JR --> UIQ["UI and CLI queries"]
    JR --> SCH["Scheduler and router statistics"]
    JR -.-> OT["OTLP exporter"]
    JR -.-> PM["Prometheus endpoint"]
    OT -.-> COL["Collector"]
    PM -.-> PRO["Prometheus server"]
    PRO -.-> GRA["Grafana"]
```

The journal serves three purposes: recovery, routing statistics, and export. Exports carry ids, counts, durations and cost estimates. They carry no file contents or prompts.

## 12. Scale-out (M8)

```mermaid
flowchart TB
    subgraph CPG["Control plane, one active leader"]
        LD["Scheduler, reconciler, API"]
    end
    PG[("Postgres")]
    subgraph POOL["Workers"]
        W1["Worker 1"]
        W2["Worker 2"]
        WN["Worker N"]
    end
    LD <--> PG
    W1 <--> PG
    W2 <--> PG
    WN <--> PG
    W1 --> SB1["Sandbox"]
    W2 --> SB2["Sandbox"]
    WN --> SBN["Sandbox"]
```

- Workers claim attempts by lease. A lease has an owner, an expiry and a fence number. Heartbeats extend it.
- A repository lock allows one active attempt per repository.
- If a worker stops heartbeating, the lease expires and the attempt is treated like a crash: interrupted, blocked for reconciliation, never re-run by itself.
- Writes from a worker carry its fence. The store rejects a stale one. M1's `generation` check is the single-process form of the same rule.
- The control plane elects one leader so exactly one scheduler runs.
- Admission checks free memory and memory pressure before starting an attempt.

## 13. Deployment topologies

| | A. Laptop | B. Server | C. Demo |
| --- | --- | --- | --- |
| Processes | One | Control plane plus N workers | Compose: control plane, workers, Prometheus, Grafana |
| Store | SQLite | Postgres | SQLite or Postgres |
| Adapters | Subscription CLIs | Any, per config | Mock |
| UI exposure | Tailscale Serve to localhost backend | Tailscale or internal network | Localhost |

## 14. What is deliberately absent

- No agent loop, no tool execution, no prompt engineering beyond rendering the task and checkpoint.
- No vector store or RAG ([ADR-0006](06-DECISIONS.md)).
- No exposure of the controller to agents through MCP ([ADR-0006](06-DECISIONS.md)).
- No auto-merge unless the owner enables it per project. It is off by default ([ADR-0014](06-DECISIONS.md)).
- No hosted multi-tenant mode.
