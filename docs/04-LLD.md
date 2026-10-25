# Loopn low-level design

Last updated: 2026-10-25. Type: LLD. Related: [HLD](03-HLD.md), [spec](01-SPEC.md), [threat model](02-THREAT-MODEL.md), [tools](05-TOOLS.md), [decisions](06-DECISIONS.md).

Status words: **Implemented** (in `main`, 40 tests recorded 2026-10-17), **Open PR**, **Designed**. Everything in this file that is not marked Implemented is a design, not a description of code. Command lines come from official documentation; the verified flag in [05-TOOLS.md](05-TOOLS.md) says which pages were fetched.

Contents: 1 Modules, 2 Data model, 3 State machines, 4 Adapters, 5 Sandbox, 6 Verifier, 7 Publisher and CI, 8 Scheduler, routing and leases, 9 Journal and events, 10 Exporters, 11 Config, 12 Mock adapter, 13 Failure matrix, 14 Tests, 15 Change notes.

## 1. Module layout

Current: one file, `loopn/store.py` (**Implemented**), holding validation, schema, and the `Controller` class. M2 splits it without changing behaviour. The 40 existing tests are the guard.

```
loopn/
  domain/        manifest validation, fingerprint/encode, state names, transition tables
  store/         Store protocol, sqlite.py (default), postgres.py (M6), migrations
  controller.py  approvals, claims, cancel, policy change, startup recovery
  scheduler/     eligibility, router, admission, leases (M3, M6)
  adapters/      base.py (protocol), codex_cli.py, claude_cli.py, mock.py
  sandbox/       workspace.py, bwrap.py, cgroup.py, egress.py
  verify/        extract.py, scope.py, scan.py, run_tests.py, verdict.py
  publish/       commit.py, github.py, ci.py, merge.py
  journal/       events.py (schema + writer), runs.py
  obs/           otlp.py, prometheus.py (M5)
  api/           HTTP handlers, auth (M7)
  config.py      loopn.toml loader
  cli.py         command line entry
```

Dependency rule: `domain` imports nothing from Loopn. `store` imports `domain`. Everything else imports `store` through the protocol only. `obs` imports `journal` only. Adapters never import `store`.

## 2. Data model

### 2.1 Existing tables (**Implemented**, from `store.py`)

| Table | Key columns | Purpose |
| --- | --- | --- |
| `settings` | `k`, `v` | Holds `generation`, incremented on every controller start |
| `projects` | `id`, `repository_id` (unique), `policy_hash`, `policy_version` | One per GitHub repository. Policy is hashed, not stored |
| `phases` | `id`, `project_id`, `revision`, `hash`, `manifest`, `policy_hash`, `state`, `version`, `authorized_until` | A frozen manifest. `version` bumps on every state change |
| `tasks` | `id`, `phase_id`, `local_id`, `kind`, `dependencies`, `state` | Created when a phase is approved. `kind` is `code`, `investigation` or `manual_external` |
| `approvals` | `nonce`, `phase_id`, `principal`, `subject_hash`, `policy_hash`, `expected_version`, `expires`, `state`, `decided` | One decision on one exact manifest |
| `attempts` | `id`, `task_id`, `generation`, `state`, `started`, `ended` | One run. Unique index allows one `RUNNING` attempt globally |
| `operations` | `id`, `attempt_id`, `idem_key` (unique), `kind`, `input_hash`, `state`, `external_ref` | Durable intent for an external effect |
| `outbox` | `id`, `operation_id` (unique), `state` | Delivery state for the operation: `PENDING`, `HELD`, `ACKNOWLEDGED` |
| `events` | `seq`, `at`, `entity`, `entity_id`, `action`, `detail` | Append-only event log |

Manifest shape (validated by `validate_manifest`): exactly `tasks`, `scope`, `limits`. 1 to 100 tasks. Each task has exactly `id` (1 to 80 ASCII letters, digits, `_`, `-`), `kind`, `depends_on`, `acceptance`. `limits.max_attempts` is 1 to 3 and `limits.runtime_seconds` is 1 to 3600. Dependencies must exist and must not form a cycle.

Operation states in use: `INTENT`, `UNKNOWN`, `CONFIRMED`. Approval states: `REQUESTED`, `GRANTED`, `REJECTED`, `SUPERSEDED`, `RECONCILIATION_REQUIRED`.

### 2.2 Planned changes (**Designed**)

| Change | Reason | Milestone |
| --- | --- | --- |
| `attempts.stage` | Recovery needs to know which external effects may have happened | 2 |
| `attempts.repo_id`, `attempts.adapter_id`, `attempts.lease_id` | Per-repository exclusivity and routing | 2 |
| Replace `one_active_attempt` with a unique index on `repo_locks.repo_id` | Today the index forbids two running attempts anywhere. M6 needs one per repository | 2 (table), 6 (workers) |
| `runs` | One row per execution with termination reason, usage, cost, timings | 2 |
| `checkpoints` | Structured handoff between attempts of one task | 3 |
| `adapter_state` | `ok`, `auth_expired`, `quota_exhausted`, `unavailable`, with `retry_at` | 3 |
| `leases`, `workers`, `repo_locks` | Claiming, heartbeats, fences | 2 (one worker), 6 |
| `usage`, `budgets` | Spend tracking and caps | 4 |
| `verdicts` | Verifier output bound to base, tree, command and policy | 2 |
| `publications` | Branch, PR number, head SHA, check results, merge info | 2 |

Sketch of new tables (types are SQLite; Postgres equivalents in M6):

```sql
CREATE TABLE runs(
  id TEXT PRIMARY KEY, attempt_id TEXT NOT NULL REFERENCES attempts(id),
  adapter_id TEXT NOT NULL, model TEXT,
  termination TEXT NOT NULL,          -- completed|timeout|resource_limit|auth|quota|crash|budget_exceeded|cancelled
  exit_code INTEGER, started REAL NOT NULL, ended REAL,
  input_tokens INTEGER, output_tokens INTEGER, cost_micro_usd INTEGER,
  log_tail TEXT);                     -- redacted, size-capped, kept for failures only
CREATE TABLE adapter_state(
  adapter_id TEXT PRIMARY KEY, state TEXT NOT NULL, reason TEXT,
  retry_at REAL, updated REAL NOT NULL);
CREATE TABLE leases(
  id TEXT PRIMARY KEY, attempt_id TEXT NOT NULL UNIQUE REFERENCES attempts(id),
  worker_id TEXT NOT NULL, fence INTEGER NOT NULL, expires REAL NOT NULL);
CREATE TABLE repo_locks(
  repo_id INTEGER PRIMARY KEY, attempt_id TEXT NOT NULL REFERENCES attempts(id));
CREATE TABLE verdicts(
  id TEXT PRIMARY KEY, attempt_id TEXT NOT NULL REFERENCES attempts(id),
  base_sha TEXT NOT NULL, tree_hash TEXT NOT NULL, command_hash TEXT NOT NULL,
  policy_hash TEXT NOT NULL, result TEXT NOT NULL, reasons TEXT NOT NULL);
CREATE TABLE publications(
  attempt_id TEXT PRIMARY KEY REFERENCES attempts(id),
  branch TEXT, pr_number INTEGER, head_sha TEXT, tree_hash TEXT,
  merge_sha TEXT, merged_with_drift INTEGER);
```

Migrations: a `schema_version` row in `settings` and numbered migration scripts. M1 refuses an incompatible schema ("migration required"); M2 adds the migrator.

## 3. State machines

### 3.1 Existing transitions (**Implemented**)

Code locations are method names in `store.py`.

| Entity | From | To | Trigger (method) |
| --- | --- | --- | --- |
| phase | new | `AWAITING_APPROVAL` | `phase()`. Supersedes earlier open phases of the project and blocks their queued tasks |
| phase | `AWAITING_APPROVAL` | `APPROVED` / `REJECTED` | `decide()`. Approval must match version, manifest hash, policy hash, not expired. Grant sets `authorized_until` to now plus 7 days and creates the tasks |
| phase | `AWAITING_APPROVAL`, `APPROVED` | `PAUSED` | `change_policy()` |
| phase | `AWAITING_APPROVAL`, `APPROVED` | `SUPERSEDED` | `phase()` for a newer revision |
| phase | `APPROVED` | `PAUSED_RECOVERY` | Controller start |
| task | new | `QUEUED` | `decide(grant)` |
| task | `QUEUED` | `ACTIVE` | `claim_fake()`. Needs approved phase, unexpired, same policy hash, no other `RUNNING` attempt, dependencies `COMPLETED` |
| task | `ACTIVE` | `AWAITING_MERGE` | `finish_fake(passed)` for `code` kind |
| task | `ACTIVE` | `COMPLETED` | `finish_fake(passed)` for other kinds |
| task | `ACTIVE` | `BLOCKED` | Failed outcome, or no longer authorized |
| task | `ACTIVE` | `STOPPING` | `cancel()` |
| task | `STOPPING` | `CANCELLED` | `finish_fake()` sees stopping or cancelled |
| task | `QUEUED`, `BLOCKED`, `AWAITING_MERGE`, `BLOCKED_RECONCILIATION` | `CANCELLED` | `cancel()` |
| task | `ACTIVE` | `BLOCKED_RECONCILIATION` | Controller start (attempt was `RUNNING`) |
| task | `QUEUED` | `BLOCKED_RECONCILIATION` | Controller start, phase now `PAUSED_RECOVERY` |
| task | `QUEUED` | `BLOCKED` | `change_policy()` or superseded phase |
| attempt | new | `RUNNING` | `claim_fake()`, recording the current `generation` |
| attempt | `RUNNING` | `PASSED` / `FAILED` / `CANCELLED` | `finish_fake()`. Refused if its `generation` is not the current one or an operation is not `CONFIRMED` |
| attempt | `RUNNING` | `INTERRUPTED` | Controller start |
| operation | new | `INTENT` | `intent_fake()` with idempotency key. Same key and same input returns the same operation. Same key and different input is a conflict |
| operation | `INTENT`, `UNKNOWN` | `UNKNOWN` | `uncertain()`, or controller start |
| operation | any | `CONFIRMED` | `observe_fake()` with the external id |
| approval | `REQUESTED` | `RECONCILIATION_REQUIRED` | Controller start |

Controller start: takes an exclusive file lock (a second controller gets `BusyController`), refuses unsafe file permissions and symlinks, sets `journal_mode=WAL` and `synchronous=FULL`, runs integrity and foreign key checks, increments `generation`, then applies the recovery rows above in one transaction.

### 3.2 Planned (**Designed**)

- Attempt `stage`: `PREPARING` → `AGENT` → `EXTRACTING` → `VERIFYING` → `PUBLISHING` → `AWAITING_CI`. Each change is a transaction that also writes an event.
- Task `AWAITING_MERGE` → `COMPLETED` when the publisher observes a merge. → `BLOCKED` when the PR is closed unmerged or CI is red.
- Reconciliation exit: for a `BLOCKED_RECONCILIATION` task, the owner runs `reconcile`. The reconciler reads GitHub (branch, PR, check runs) and Loopn's operations, then proposes one of: mark operations `CONFIRMED` and continue from the recorded stage, mark task `QUEUED` for a new attempt (counts against `max_attempts`), or cancel. No transition happens without an owner action in M2.
- `PAUSED_RECOVERY` exit: the owner re-requests approval for the same revision, which creates a new approval and a new `authorized_until`.

## 4. Adapters

### 4.1 Interface (**Designed**)

```python
class Adapter(Protocol):
    id: str
    kind: str                       # codex_cli | claude_cli | mock
    def health(self) -> AdapterHealth: ...
    def build_command(self, req: RunRequest) -> Command: ...
    def run(self, req: RunRequest, sandbox: SandboxHandle) -> RunResult: ...
    def classify(self, result: RawResult) -> Termination: ...

@dataclass(frozen=True)
class RunRequest:
    attempt_id: str; prompt: str; workdir: Path; model: str | None
    max_runtime_s: int; max_turns: int | None; env: Mapping[str, str]
    resume_from: Checkpoint | None

@dataclass(frozen=True)
class RunResult:
    termination: Termination        # completed|timeout|resource_limit|auth|quota|crash|budget_exceeded|cancelled
    exit_code: int | None; final_message: str | None
    usage: Usage | None; retry_at: float | None; log_tail: str
```

`run` is the only method that starts a process. It returns after the process tree has exited. Adapters never write to the store. The worker records the result.

### 4.2 Command templates

These come from the official pages listed in [05-TOOLS.md](05-TOOLS.md). Re-check flags when upgrading a CLI.

| Adapter | Command shape | Notes |
| --- | --- | --- |
| `codex_cli` | `codex exec --json -C <workdir> --sandbox workspace-write "<prompt>"` with `-m <model>` when set | Loopn runs the CLI inside its own sandbox, so the CLI's own sandbox is a second layer. The `--json` event stream is parsed for the final message and usage. Exact auth guidance for unattended runs is in the Codex non-interactive page |
| `claude_cli` | `claude -p "<prompt>" --output-format stream-json --max-turns <n> --allowedTools <list>` | Without `--bare`, project hooks and MCP servers in the working directory load. `--bare` does not use the saved subscription login. See 4.4 |
| API-key variants | Same commands with `ANTHROPIC_API_KEY` or `CODEX_API_KEY` and an optional base URL environment setting | Set only in the sandbox environment of that run |
| `mock` | Python function, no process | Section 12 |

Prompt: rendered from the task `acceptance` text, the manifest scope, and the checkpoint if any. Loopn does not add instructions that change how the agent works. Prompt text is passed through a file or stdin where the CLI supports it, to avoid shell quoting and argument-length issues. Whether each CLI accepts stdin for the prompt is checked during implementation.

### 4.3 Error mapping (**Designed**; spike S2 fills the table)

| Termination | Detection | Adapter state change |
| --- | --- | --- |
| `completed` | Exit code 0 and a final message | None |
| `timeout` | Runtime limit reached by the supervisor | None |
| `resource_limit` | cgroup `memory.events` shows `oom_kill`, or `pids.events` shows `max` | None |
| `auth` | Claude Code: authentication category in the stream. Codex: to be determined (S2) | `auth_expired` |
| `quota` | Claude Code: rate-limit or usage-limit categories. Codex: to be determined (S2) | `quota_exhausted`, `retry_at` if reported |
| `crash` | Non-zero exit with none of the above | `unavailable` after repeated crashes |
| `budget_exceeded` | Usage over cap (M4) | None |
| `cancelled` | Task `STOPPING` | None |

Until S2 is answered, an unknown failure is `crash`. The router treats `crash` as consuming one attempt.

### 4.4 Rules for repository-supplied agent configuration (SEC-07)

Before an agent starts, the workspace builder:
1. Lists agent config in the base tree: `.claude/`, `CLAUDE.md`, `.mcp.json`, `.codex/`, `AGENTS.md`, and the equivalents for configured adapters.
2. Applies the project policy: `pin` (replace with a reviewed copy stored by Loopn), `strip` (remove from the workspace copy), or `refuse` (block the task).
3. Records the decision in the run's start event.

Default: `strip` hooks and MCP definitions, keep instruction files. A project may choose `pin`.

## 5. Sandbox (**Designed**; containment code exists in open PRs, unreviewed)

### 5.1 Layout

```
<run_root>/<attempt_id>/
  workspace/    copy of base commit (no .git of the owner's clone; a fresh one is created)
  home/         per-adapter home with only that adapter's login
  tmp/
  cgroup        /sys/fs/cgroup/loopn/<attempt_id>
```

### 5.2 Launch

Process tree: supervisor → `bwrap` → agent CLI. The mount view contains the workspace (read-write), a read-only runtime (interpreter, Node, git, certificates), the adapter home, and a private `/tmp`. It does not contain the Loopn database, its lock file, the controller socket, the publishing token, other adapters' homes, or the owner's home. Bubblewrap options used: `--unshare-all` with network handled per 5.4, `--die-with-parent`, `--new-session`, `--proc /proc`, `--dev /dev`, read-only bind mounts for the runtime, `--clearenv` then explicit `--setenv`. Spike S4 confirms unprivileged user namespaces work on the target Ubuntu.

### 5.3 Limits

The worker creates the cgroup before launch, writes `memory.max`, `pids.max` and `cpu.max`, and moves the process into `cgroup.procs`. It reads `memory.events` and `pids.events` after exit to classify the termination. If the host does not allow the user to create a cgroup (delegation), the run is refused rather than started without limits. Runtime limit: the supervisor sends SIGTERM to the process group, waits 10 seconds, then SIGKILL, then verifies the cgroup is empty.

### 5.4 Egress (spike S1)

Candidates, in order of preference:
1. A Loopn-run allowlisting proxy on a Unix socket, bind-mounted into the sandbox, with the sandbox in an empty network namespace. The CLI uses a proxy setting pointed at a local forwarder. Only hostnames in the adapter's `egress` list pass.
2. Network namespace with firewall rules to resolved addresses (fragile with CDNs).
3. The restricted model relay from open PR #15, if review shows it fits.

Acceptance: a connection to a host outside the list fails; a connection to the provider works; the agent cannot reach the proxy's control surface.

### 5.5 Verification sandbox

Same builder with no network, no credentials, no adapter home, a read-only checkout, and a writable scratch directory. Dependencies come from a pre-populated cache mounted read-only.

## 6. Verifier (**Designed**; source freezing in open PRs)

Input: attempt id, workspace path, base SHA, task scope, project policy. Output: a verdict row.

Algorithm:
1. **Extract.** Walk the workspace without following symlinks. Compare each path to the base tree (obtained with `git` from Loopn's own clone, not from the workspace). Produce the list of added, modified, deleted paths with modes and blob hashes. Ignore the workspace `.git` entirely.
2. **Scope check.** Reject if any path is outside the manifest `scope`, matches a protected path (tests, CI workflows, build and lint config, lockfiles unless the scope allows them, agent config), is a symlink pointing outside the tree, is a special file, or changes a file mode to executable without scope permission. Reasons list the paths.
3. **Fresh checkout.** Create a clean tree from the base SHA and apply the extracted changes.
4. **Secret scan.** Run the scanner over added lines and new files. Any hit blocks publication.
5. **Heuristic flags.** Deleted or skipped tests, loosened assertions, removed test files, constants matching test fixtures, new special-case branches keyed on test names or environment variables. Flags block in strict mode and annotate in advisory mode, per policy.
6. **Test run.** Run the policy's test command in the verification sandbox using test config from the base tree. Run it `N` times (policy, default 2). Differing results mean `nondeterministic`.
7. **Hidden tests (M7).** Run tests stored by the owner outside the repository and not visible to the agent.
8. **Verdict.** Store `result`, `reasons`, `base_sha`, `tree_hash`, `command_hash`, `policy_hash`. The publisher refuses to publish unless the verdict matches the tree it is about to commit.

What this does not do: it does not prove the change is correct. It prevents the agent from choosing what is tested and what is reported.

## 7. Publisher and CI (**Designed**; exact-CI and journal work in open PRs)

### 7.1 Commit

Built by Loopn with Git plumbing from the verified tree: write the tree, create a commit object on the base SHA with author and committer from project policy (may be empty), message from a template (`<task id>: <first line of acceptance>`), no trailers. The agent's commits and messages are discarded. SEC-12.

### 7.2 Operations

Each external effect is an `operations` row created before the call: `PUSH` then `PR`. Idempotency key = `sha256(attempt_id, kind, tree_hash)`. Sequence:

1. Insert `INTENT` (transaction). 2. Perform the call. 3. Record the result and mark `CONFIRMED` (transaction). If the process dies between 2 and 3, restart marks the row `UNKNOWN` and the reconciler asks GitHub: does branch `loopn/<phase>/<task>` exist at the expected commit? Is there an open PR from it? The answer confirms the row or, if absent, allows one retry under the same key.

### 7.3 GitHub calls

| Purpose | Endpoint family | Notes |
| --- | --- | --- |
| Push | Git over HTTPS or SSH with a credential limited to one repository | Credential never enters the sandbox |
| Open PR | `POST /repos/{owner}/{repo}/pulls` | Head is the Loopn branch, base is the project base branch |
| Read checks | `GET /repos/{owner}/{repo}/commits/{ref}/check-runs` | Use the pushed `head_sha`, filter by `app_id` where configured. Handle pagination |
| Observe merge | `GET /repos/{owner}/{repo}/pulls/{number}` | Read `merged`, `merge_commit_sha`, `state` |

Spike S5 decides the credential type. The GitHub documentation read for this plan lists calling the Checks API as unsupported for fine-grained personal access tokens, so a GitHub App or another credential type may be required.

### 7.4 CI decision

Policy lists `required_checks` (names). The task is ready when every listed name has at least one check run on the exact head SHA with `conclusion = success`. `skipped`, `neutral`, `cancelled`, missing, or in progress is not ready. Reason: GitHub counts a skipped required job as success for merge purposes, which would let a skipped job read as green (T-19).

### 7.5 Merge observation and drift

On `merged = true`: fetch the base branch commit `merge_commit_sha` and compare its tree hash to the verified `tree_hash`. Equal: record merged. Different (squash, rebase, base moved): record `merged_with_drift = 1`. In both cases the next dependent task starts from the new head of the base branch. T-20.

## 8. Scheduler, routing, leases

### 8.1 Eligibility (**Designed**)

A task is eligible when all hold: task `QUEUED`; phase `APPROVED`, unexpired, project policy hash unchanged; every dependency `COMPLETED`; no row in `repo_locks` for its repository; at least one adapter passes routing; budget allows; admission passes (8.4).

### 8.2 Router

Rules are ordered in `loopn.toml` ([section 11](#11-config)). First rule whose `match` fits the task wins; candidates are the rule's adapters in order. An adapter is skipped when its `adapter_state` is not `ok` (or `retry_at` has passed and a probe is due), its budget is exhausted, or its `data_class` does not fit the project. No candidate: the task stays `QUEUED` with a recorded wait reason and next check time. Routing statistics (success rate and duration by adapter and task kind, from the journal) are available to later rules but M3 ships with static order.

### 8.3 Claiming and leases

SQLite (single writer): `BEGIN IMMEDIATE`, check eligibility, insert attempt, lease and repo lock, update task, commit. This is the pattern `claim_fake` uses today.

Postgres (M6): claim with `SELECT ... FOR UPDATE SKIP LOCKED` on the candidate task rows so concurrent workers pass over rows another worker holds, then insert the attempt, lease and repo lock in the same transaction. The repo lock's primary key makes a second claim on the same repository fail.

Lease fields: `worker_id`, `fence`, `expires`. The worker heartbeats every `lease_ttl / 3`. Every write by a worker for an attempt carries `(lease_id, fence)` and the store rejects a mismatch. Fence numbers come from a monotonic counter. The M1 `generation` check in `finish_fake` and `intent_fake` is the same rule for one process.

Expired lease: a sweeper marks the attempt `INTERRUPTED`, the task `BLOCKED_RECONCILIATION`, unconfirmed operations `UNKNOWN`, and releases the repo lock after the reconciler confirms no process is still running (the worker's sandbox is killed on lease loss, and the cgroup is checked).

### 8.4 Admission

Before starting an attempt, the worker reads `MemAvailable` from `/proc/meminfo`, pressure stall information from `/proc/pressure/memory`, and the parent cgroup's headroom. If free memory is below the attempt's `memory.max` plus a margin, or memory pressure over a threshold, the claim is released and retried later. Thresholds are config. Where `/proc/pressure` is unavailable, admission uses `MemAvailable` only.

### 8.5 Leader election (M6)

One control-plane instance runs the scheduler and reconciler. With Postgres, a session-level advisory lock is a candidate mechanism. This was not verified against documentation; confirm in the PostgreSQL docs before adopting. Workers do not need a leader: they claim directly.

## 9. Journal and event schema

### 9.1 Purpose

Journal = `events` plus `runs`, `verdicts`, `publications`. It serves recovery, routing statistics and exports. It replaces retained evidence archives ([ADR-0004](06-DECISIONS.md)).

### 9.2 Event envelope (**Designed**, version 1)

The existing `events` table stores `at`, `entity`, `entity_id`, `action`, `detail` (canonical JSON). M2 adds columns `schema` (integer, starts at 1), `trace_id`, `span_id`, `attempt_id`, `adapter_id`, `repo_id`, and keeps `detail` for action-specific fields.

| Field | Meaning |
| --- | --- |
| `seq` | Monotonic id from the store |
| `at` | Wall-clock seconds, store clock |
| `schema` | Envelope version |
| `entity`, `entity_id`, `action` | What happened to what |
| `trace_id`, `span_id` | One trace per task, one span per attempt stage |
| `detail` | Action-specific JSON. No file contents, no prompts, no credentials |

Stable `action` names (initial set): `phase.proposed`, `approval.requested`, `approval.granted`, `task.queued`, `attempt.claimed`, `attempt.stage`, `attempt.finished`, `run.started`, `run.finished`, `verify.finished`, `operation.intent`, `operation.confirmed`, `operation.unknown`, `ci.observed`, `merge.observed`, `adapter.state_changed`, `lease.expired`, `reconcile.decision`. Renames bump `schema`.

### 9.3 Retention

Events: kept, with size cap and pruning of old completed phases by age. Transcripts and `log_tail`: kept for failed runs only, redacted, size-capped. Backups use SQLite's online backup mechanism (**Implemented** as `Controller.backup`: verified snapshot, atomic publish).

### 9.4 Redaction

Applied before any write to `detail`, `log_tail` or an export: known token formats, `Authorization` headers, values of environment variables named in the adapter's secret list, high-entropy strings above a length in key-value positions. Redaction is a safety net; the design keeps secrets out of the sandbox in the first place.

## 10. Observability exporters (M5, **Designed**)

Both read from the journal. They never write to the store and never block the control path. Default off.

### 10.1 Metrics

| Metric | Type | Labels |
| --- | --- | --- |
| `loopn_attempts_total` | counter | `adapter`, `kind`, `termination` |
| `loopn_attempt_duration_seconds` | histogram | `adapter`, `kind` |
| `loopn_stage_duration_seconds` | histogram | `stage` |
| `loopn_queue_depth` | gauge | `state` |
| `loopn_adapter_state` | gauge (1 for current state) | `adapter`, `state` |
| `loopn_tokens_total` | counter | `adapter`, `direction` |
| `loopn_cost_micro_usd_total` | counter | `adapter` |
| `loopn_verdicts_total` | counter | `result`, `reason_class` |
| `loopn_lease_expired_total` | counter | none |
| `loopn_operations_unknown` | gauge | none |

Cardinality rule: labels are drawn from small fixed sets (adapters, kinds, states). Never use task id, attempt id, repository name, branch or any free text as a label. Per-task detail is in traces and the journal.

### 10.2 Implementation

- Prometheus: the `prometheus_client` library, a `/metrics` endpoint on a local-only listener. Metrics are computed by a collector that queries the journal on scrape, so the process holds no extra counters that could diverge.
- OpenTelemetry: Python SDK with the OTLP exporters. Spans are built from `attempt.stage` events with the stored `trace_id` and `span_id`. Metrics mirror the table above. The collector endpoint is configuration.
- Sample dashboard: JSON file under `deploy/grafana/`, compose profile `obs`.

## 11. Config

File: `loopn.toml`, loaded with the standard library `tomllib` (read-only). Unknown keys are errors. Secrets are never in this file; the file names environment variables or paths.

```toml
[controller]
db_path = "~/.local/share/loopn/loopn.db"
lease_ttl_seconds = 60

[admission]
min_free_memory_mb = 2048
max_memory_pressure_avg10 = 20.0

[adapters.claude_sub]
kind = "claude_cli"
auth = "subscription"          # subscription | api_key
model = "sonnet"
home = "~/.local/share/loopn/homes/claude_sub"
egress = ["api.anthropic.com"]
data_class = "private_ok"

[adapters.codex_sub]
kind = "codex_cli"
auth = "subscription"
egress = ["api.openai.com", "chatgpt.com"]
data_class = "private_ok"

[adapters.cheap_api]
kind = "claude_cli"
auth = "api_key"
api_key_env = "CHEAP_API_KEY"
base_url = "https://example.invalid/anthropic"
egress = ["example.invalid"]
data_class = "public_only"
daily_budget_usd = 2.0

[[routing]]
match = { kind = "code", label = "hard" }
adapters = ["claude_sub", "codex_sub"]

[[routing]]
match = { kind = "code" }
adapters = ["codex_sub", "claude_sub", "cheap_api"]

[[routing]]
match = { kind = "investigation" }
adapters = ["claude_sub"]

[projects.demo]
repository_id = 123456789
base_branch = "main"
required_checks = ["test"]
test_command = ["python", "-m", "pytest", "-q"]
test_repeats = 2
protected_paths = [".github/**", "tests/**", "pyproject.toml"]
agent_config = "strip"
author_name = ""
author_email = ""
public = true

[observability]
prometheus = false
otlp_endpoint = ""
```

The egress hostnames above are placeholders to be confirmed in spike S1 for each provider. `data_class = "public_only"` adapters are never routed to projects with `public = false` (T-10). Project policy values are hashed into the `policy_hash`, so editing a project section after approval pauses its phases (`change_policy`).

## 12. Mock adapter (**Designed**, M2)

Runs in process, no sandbox required. Behaviour comes from a scenario named in the task or config. Each scenario produces a deterministic change set (a patch against the workspace) plus a scripted `RunResult` after a scripted delay.

| Scenario | Effect |
| --- | --- |
| `success` | Valid change that passes scope and tests |
| `slow` | Success after a configured delay |
| `quota` | Termination `quota` with `retry_at` |
| `auth_expired` | Termination `auth` |
| `crash` | Termination `crash` |
| `scope_violation` | Edits a protected path |
| `gaming` | Weakens a test or adds a branch keyed on the test name |
| `secret` | Adds a credential-shaped string |
| `hang` | Never exits; hits the runtime limit |
| `flaky` | Test outcome alternates between runs |

The same scenarios are the failure-mode demos and the load generator for M6: N workers, M tasks, random scenario mix, random worker kills.

## 13. Failure matrix (implementation view)

Rows in [HLD section 10](03-HLD.md) say what happens. This table says where each is tested.

| Case | Test layer |
| --- | --- |
| SIGKILL at each attempt stage | Integration, mock adapter, local bare remote and fake GitHub server |
| Duplicate push or PR after crash | Same, assertion on remote state |
| Stale fence write rejected | Unit (store) |
| Lease expiry and sweeper | Integration with clock injection (`clock=` parameter exists in `Controller`) |
| Quota and auth state transitions | Unit (router) plus mock scenarios |
| Scope, secret, gaming, flaky verdicts | Unit (verifier) plus mock scenarios |
| Sandbox escapes (threat model section 5) | Integration on a host with bubblewrap. Skipped with a visible marker where unavailable |
| CI skipped counts as not ready | Unit (ci) against recorded API responses |
| Merge drift | Unit against fake GitHub responses |

## 14. Test strategy

- **Unit**: pure logic (manifest validation, transitions, router, redaction, scope, CI decision). Fast, no I/O.
- **Store contract tests**: one suite run against SQLite and, from M6, Postgres, through the `Store` protocol.
- **Integration**: controller + worker + mock adapter + local bare Git remote + fake GitHub HTTP server. Runs in CI.
- **Sandbox tests**: need Linux user namespaces and cgroup v2. Run in a CI job or locally; the result is reported, never silently skipped.
- **Crash tests**: a harness kills the worker or controller at each stage marker.
- **Load test (M6)**: mock adapter, N workers, M tasks, measured and recorded in the README with the date.
- **Real-agent smoke (manual)**: one task on a throwaway public repository per adapter. Not in CI.

## 15. Change notes

Short entries added with each change (see the plan, section 6). Format: date, component, what changed and why, tool or API used, official link.

- 2026-10-25, docs: initial plan, spec, threat model, HLD, LLD, tools and decisions written. No code changed.
