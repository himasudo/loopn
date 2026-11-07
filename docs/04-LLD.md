# Loopn low-level design

Last updated: 2026-10-25. Type: LLD. Related: [HLD](03-HLD.md), [spec](01-SPEC.md), [threat model](02-THREAT-MODEL.md), [tools](05-TOOLS.md), [decisions](06-DECISIONS.md).

Status words: **Implemented** (in `main`, 40 tests recorded 2026-10-17), **Open PR**, **Designed**. Everything in this file that is not marked Implemented is a design, not a description of code. Command lines come from official documentation; the verified flag in [05-TOOLS.md](05-TOOLS.md) says which pages were fetched.

M Planner, 16 Bounded repair and automatic recovery, 17 Autonomy levels and merge policy, 18 Project memory, 19 Change notes.

## 1. Module layout

Current (**Implemented**): `loopn/domain/` (`canonical.py`: `encode`/`fingerprint`; `manifest.py`: `InvalidManifest`/`validate_manifest`) is extracted, standard-library only, and re-exported from `loopn/store.py` and `loopn` so existing imports keep working. `Controller` (still a `SQLiteStore` subclass, unchanged constructor, methods and exceptions) is extracted to `loopn/controller.py` (**Implemented**); `loopn.Controller` and `loopn.store.Controller` are the same class (the latter resolved lazily via module `__getattr__` to avoid a circular import). `loopn/store/` is now a package (**Implemented**): `base.py` holds the `Store` protocol and the shared `Conflict`/`BusyController` exceptions (no Loopn imports), `sqlite.py` holds `SQLiteStore` and the `SCHEMA` alias, and `__init__.py` re-exports the former `loopn.store` names (including `encode`, `fingerprint`, `validate_manifest`, `InvalidManifest`, `BASELINE_SCHEMA`, `migrate`) with the lazy `Controller` export. `loopn/migrations.py` stays in place; no behaviour change. `loopn/adapters/` is now a package (**Implemented**): `base.py` holds `AdapterRequest`, `AgentAdapter` and the `AdapterError`/`AdapterTimeout`/`AdapterMalformedResult` exceptions; `mock.py` holds `MockAdapter`, `MockOutcome` and `codex_stream`; `__init__.py` re-exports the former `loopn.adapters` names with identical objects. Neither imports `store` or `controller`; mock output still goes through the bounded `loopn.engineering.codex.parse_result`. `codex_cli.py` and `claude_cli.py` do not exist and native execution stays closed. `loopn/domain/states.py` (**Implemented**) holds the pure cancellation mapping (`cancellation_target`, `is_cancel_noop`) and fake-completion outcome selection (`fake_completion_state`, precedence: cancelled outcome or STOPPING task, then unauthorized, then passed code -> `AWAITING_MERGE`, other passed -> `COMPLETED`, else `BLOCKED`); standard library only. `Controller.cancel`/`finish_fake` still own reads, authority checks, transactions, writes and events. Not yet extracted: the remaining transition tables in `domain`, `journal/` and the rest of the layout below. M2 splits these without changing behaviour; the existing tests plus `tests/test_domain.py`, `tests/test_controller_imports.py` and `tests/test_store_imports.py` are the guard.

```
loopn/
  domain/        manifest validation, fingerprint/encode, state names, transition tables
  store/         Store protocol, sqlite.py (default), postgres.py (M8), migrations
  controller.py  approvals, claims, cancel, policy change, startup recovery
  scheduler/     eligibility, router, admission, leases (M3, M8)
  adapters/      base.py (protocol), codex_cli.py, claude_cli.py, mock.py
  sandbox/       workspace.py (implemented: detached source snapshots, `SourcePolicy`, `FrozenTree`, `Candidate`, `PathPolicy` and the capture/gate functions are defined there and `loopn.engineering.workspace` is an explicit compatibility re-export of the identical objects, including the private `_tree` and `_check_layout` helpers; only the `contracts` import line changed, so policy fingerprints, Git identities and stop/protected-path checks are unchanged; no sandbox backend is chosen), source.py (implemented: `GitHubSourceReader`, the bounded exact-revision GitHub source intake, is defined there and `loopn.engineering.source` is an explicit compatibility re-export of the identical class plus the previously exposed `base64`, `time`, `BoundaryError`, `FrozenTree`, `SourceFile` and `safe_path` names; only import lines changed, so request/time/size bounds, Git identity validation, protected-path and secret checks, policy fingerprints and the closed native gate are unchanged; agent source-policy propagation, verifier extraction and adapter egress are not part of it), cgroup.py (implemented: `CgroupPolicy`, `KernelCgroups`, `CgroupRegistry`, `CleanupReceipt` and `parse_events` are defined there and `loopn.engineering.cgroups` is an explicit compatibility re-export of the identical objects, including the private `_cgfs`, `_boot`, `_read`, `_write` and `_self_group` helpers; only import lines changed, so policy fingerprints, event parsing, custody/fencing and the closed native gate are unchanged; it remains coupled to the legacy `loopn.engineering` `codex.strict_json`, `contracts` and `runtime._directory`, to the journal-backed ledger and legacy worker/relay callers, and to the systemd `broker` leaf assumption; offline tests use a recorded driver only and no sandbox backend or security boundary has been validated), codex_policy.py (implemented: `CodexClientPolicy`, `WorkerIdentityPolicy` and `_toml`, the Codex permission profile recommended for porting in [the M1.5 review](07-M1.5-REVIEW.md) section 5, are defined there and `loopn.engineering.native_policy` is an explicit compatibility re-export of the identical objects plus the previously exposed `dataclass`, `hashlib`, `json`, `os`, `Path`, `re`, `fingerprint`, `BoundaryError`, `digest`, `PINNED_CLI` and `WorkerBinding` names; only import lines changed, so the policy document, settings, fingerprints, TOML serialization, invocation argv/stdin, client environment, prompt bound, repository startup-override rejection and auth-metadata checks are unchanged; it remains coupled to the legacy `loopn.engineering` `contracts`, `runtime` (`PINNED_CLI`, `_directory`), `worker` (`WorkerBinding`) and `codex` (`Invocation`) modules and to the worker, installation, relay and acceptance callers of the legacy path; `model_artifacts.ARTIFACTS` still lists only the legacy `native_policy.py`; offline tests use synthetic inputs and mocked kernel metadata; no sandbox backend is chosen, the Codex parser contract and closed native gate are unchanged, and no S7 validation or security boundary is claimed), bwrap.py, egress.py
  verify/        gitstore.py (implemented: `GitStore`, the controller-owned local Git object construction, is defined there and `loopn.engineering.gitstore` is an explicit compatibility re-export of the identical class plus the previously exposed `BoundaryError`, `FrozenTree`, `object_id`, `os`, `Path`, `shutil` and `subprocess` names; the code is moved verbatim apart from import lines, so constructor custody checks, trusted system Git selection, sanitized environment, disabled hooks and network protocols, the 15 s timeout, 4096-byte output limit and independent blob/tree identity checks are unchanged; offline tests mock subprocess; no sandbox backend is chosen), extract.py, scope.py, scan.py (implemented: `secret_candidate` is defined there, moved verbatim from `loopn.sandbox.workspace`; both `loopn.sandbox.workspace` and `loopn.engineering.workspace` re-export the identical function, `SourceFile` uses it, detection behavior, source policy fingerprints and Git tree identities are unchanged; journal redaction is separate and untouched), run_tests.py, verdict.py (the verification contract is not extracted yet)
  publish/       ci.py (implemented: CI policy and evaluation; `loopn.engineering.ci` is a compatibility re-export of the same objects), collector.py (implemented: read-only GitHub CI collector; `GitHubCICollector`, `CheckoutEvidence` and `positive` are defined there and `loopn.engineering.collector` re-exports the identical objects; the lazy `ReviewedCheckoutObserver` import now names `loopn.engineering.checkout`; strict/simple collection, budgets, pagination completeness, revision rereads and native authorization gates are unchanged; legacy history import is not part of it), github.py (implemented: `Response`, `RemoteError`, `GitHubHTTP`, `GitHubClient` and `_NoRedirect` are defined there and `loopn.engineering.github` is an exports-only compatibility shim of the identical objects; only import lines changed, so request validation, incremental base_tree construction, credential deferral, authorization callbacks, retry behavior and the closed native gate are unchanged), commit.py (implemented: `Publisher` and `OutcomeUnknown` are defined there and `loopn.engineering.publication` is an exports-only compatibility shim of the identical objects; only import lines changed, including the lazy `loopn.engineering.verifier` import, so durable intent-before-dispatch, reconciliation, authority checks, source-policy binding, summary redaction, exact-head CI readiness and the closed native gate are unchanged), checkout.py (implemented: `CheckoutContract` and `ReviewedCheckoutObserver` are defined there, moved verbatim apart from import lines, and `loopn.engineering.checkout` is an exports-only compatibility shim of the identical objects; generated workflow bytes, contract identity, profile matching, observer checks, optional strict mode, simple CI and the closed native gate are unchanged; `GitHubCICollector` still lazily imports the observer through the legacy module name, which resolves to the same class), merge.py (planned)
  planner/       goal to draft manifest (M4)
  autonomy/      levels, gates, repair and recovery decisions (M4, M5)
  memory/        project memory records and context packages (M5)
  journal/       events.py (schema + writer), runs.py  (runs.py **Implemented**: `EngineeringJournal`, `UnresolvedWork`, `decode_envelope`, `SCHEMA`, `KINDS` moved verbatim from `loopn/engineering/journal.py`, which is now an explicit re-export; `events.py` is still **Designed**, and schema ownership stays in `loopn/migrations.py`)
  obs/           otlp.py, prometheus.py (M7)
  api/           HTTP handlers, auth (M9)
  config.py      loopn.toml loader (implemented, passive; see 11.1)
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

**Schema versioning (implemented, `loopn/migrations.py`).** The schema version is the `settings` row `schema_version` (canonical decimal text, >= 1). Version 1 is the frozen pre-versioning baseline. On open, `SQLiteStore` runs `migrate()` inside one `BEGIN IMMEDIATE` transaction, after the flock and permission checks and before the integrity checks:

- A database with no objects is created at version 1.
- A database without `schema_version` is adopted as version 1 only if its tables, columns, foreign keys, indexes and the partial `one_active_attempt` index structurally match the baseline exactly. Anything else (missing or extra objects or columns) raises `Conflict` and nothing is written.
- Malformed values, and versions newer than the code supports, raise `Conflict`. Version 1 is re-validated structurally on every open.
- Pending migrations (`MIGRATIONS`, consecutive `(version, callable(cursor))` pairs starting at 2) run in order in the same transaction, each followed by a version update. Any exception rolls back every schema change and version advance. Migrations must use only transactional statements (no PRAGMA, no VACUUM); table rebuilds must account for `foreign_keys=ON`.
- `SQLiteStore(..., migrations=...)` injects a list for tests. No M2 tables are added yet; the table below stays **Designed**.
- **M2 journal schema ownership (implemented).** `loopn/migrations.py` owns `M2_JOURNAL_SCHEMA` (re-exported as `loopn.journal.runs.SCHEMA`, also `loopn.engineering.journal.SCHEMA`) and `ensure_journal_schema(db)`, which `EngineeringJournal.__init__` calls instead of `executescript`. It is a second, independent marker, the `settings` row `m2_journal_schema` (currently `1`), and does not change `schema_version`, so controller-only databases stay baseline-only. In one `BEGIN IMMEDIATE` transaction it (a) creates the journal objects and marker on a baseline database, or (b) adopts a database created by the earlier implementation (journal objects, no marker) only if every journal object matches the recognized definition exactly, then writes the marker. `migrate()` accepts a version-1 database whose full structure equals the baseline or the baseline plus the complete journal; any other extra, missing or altered object, a partial journal, a marker without objects, an unsupported marker value, or an unversioned database containing journal tables is rejected (`Conflict` from the controller, `BoundaryError` from the journal) with no repair and no data change. Failures roll back schema and marker together. Journal reopen runs the existing generation fencing and reconciliation, which never grants authority or replays external writes.


| Change | Reason | Milestone |
| --- | --- | --- |
| `attempts.stage` | Recovery needs to know which external effects may have happened | 2 |
| `attempts.repo_id`, `attempts.adapter_id`, `attempts.lease_id` | Per-repository exclusivity and routing | 2 |
| Replace `one_active_attempt` with a unique index on `repo_locks.repo_id` | Today the index forbids two running attempts anywhere. M8 needs one per repository | 2 (table), 6 (workers) |
| `runs` | One row per execution with termination reason, usage, cost, timings | 2 |
| `checkpoints` | Structured handoff between attempts of one task | 3 |
| `adapter_state` | `ok`, `auth_expired`, `quota_exhausted`, `unavailable`, with `retry_at` | 3 |
| `leases`, `workers`, `repo_locks` | Claiming, heartbeats, fences | 2 (one worker), 6 |
| `usage`, `budgets` | Spend tracking and caps | 4 |
| `verdicts` | Verifier output bound to base, tree, command and policy | 2 |
| `publications` | Branch, PR number, head SHA, check results, merge info | 2 |
| `plans` | Goal text, planner run, draft manifest hash, state (`DRAFT`, `SUBMITTED`, `APPROVED`, `REJECTED`) | 4 |
| `repairs` | Link from a failed attempt to its repair attempt with the failure class and feedback hash | 4 |
| `memory_records` | Kind, text, source task and commit, revision, superseded_by | 5 |
| `route_stats` (view) | Success rate and duration per adapter, task kind and failure class, computed from `runs` and `verdicts` | 5 |

Sketch of new tables (types are SQLite; Postgres equivalents in M8):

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

- Attempt `stage`: `PREPARING` → `AGENT` → `EXTRACTING` → `VERIFYING` → `PUBLISHING` → `AWAITING_CI` → `MERGING` (only when auto-merge applies). Each change is a transaction that also writes an event.
- Task `AWAITING_MERGE` → `COMPLETED` when the publisher observes a merge. → `BLOCKED` when the PR is closed unmerged or CI is red.
- Reconciliation exit: automatic when safe (section 16), otherwise the owner runs `reconcile` for a `BLOCKED_RECONCILIATION` task. The reconciler reads GitHub (branch, PR, check runs) and Loopn's operations, then proposes one of: mark operations `CONFIRMED` and continue from the recorded stage, mark task `QUEUED` for a new attempt (counts against `max_attempts`), or cancel. In M2 every exit needs an owner action. M4 makes the safe cases automatic (section 16).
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
| `budget_exceeded` | Usage over cap (M6) | None |
| `cancelled` | Task `STOPPING` | None |

Until S2 is answered, an unknown failure is `crash`. The router treats `crash` as consuming one attempt.

### 4.4 Rules for repository-supplied agent configuration (SEC-07)

Before an agent starts, the workspace builder:
1. Lists agent config in the base tree: `.claude/`, `CLAUDE.md`, `.mcp.json`, `.codex/`, `AGENTS.md`, and the equivalents for configured adapters.
2. Applies the project policy: `pin` (replace with a reviewed copy stored by Loopn), `strip` (remove from the workspace copy), or `refuse` (block the task).
3. Records the decision in the run's start event.

Default: `strip` hooks and MCP definitions, keep instruction files. A project may choose `pin`.

### 4.5 Protecting the adapter's own login from model-directed tools (SEC-16)

The outer sandbox (section 5) hides other adapters' logins and the owner's home. The CLI and the tools the model directs run in the same outer sandbox, so hiding the adapter's own login from the tools needs the CLI's own controls ([ADR-0016](06-DECISIONS.md)). Loopn writes these settings itself, outside the repository, so repository settings cannot weaken them (see 4.4).

| CLI | Control (from official docs, checked 2026-10-25) | Gap noted in the docs |
| --- | --- | --- |
| Claude Code | `sandbox.credentials`: entries with `mode: deny` for files (reads denied inside the sandbox) and environment variables (unset before each sandboxed command). `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB` strips credentials from all subprocesses | The sandbox covers shell commands only. File tools, MCP servers and hooks run outside it, so the Read tool needs permission rules. There is no built-in deny list, and the docs say the default still allows reading credential files. Protected paths deny writes to `.credentials.json`, but reads are not stated as blocked. `allowNestedUserNamespaces` and `enableWeakerNestedSandbox` weaken the guarantees |
| Codex | Permission profiles with `deny` for paths and glob patterns, documented as deny-read rules | The permissions page does not mention `auth.json` or `CODEX_HOME`, or environment variable filtering. Globs are snapshotted at process start |

Loopn's configuration for each adapter lists the login file paths and secret environment variables to deny, hides hooks and MCP (4.4), and refuses to start the adapter if the canary test (threat model section 5, item 15) failed for that CLI version.

Optional defense in depth (not required): scanning diffs and logs for the exact login value. It would require Loopn to read the login, which conflicts with the spirit of SEC-10, so it is only acceptable if Loopn keeps a hash and length, never the value. It is not relied on, since encoding or splitting a token defeats exact matching. Sending a login to the provider as prompt content is also not harmless: the content may be retained or logged differently from authentication headers.

## 5. Sandbox (**Designed**; the open PRs' containment code is reviewed in [07-M1.5-REVIEW.md](07-M1.5-REVIEW.md))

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
1. A Loopn-run allowlisting proxy on a Unix socket, bind-mounted into the sandbox, with the sandbox in an empty network namespace. The CLI uses a proxy setting pointed at a local forwarder. Only hostnames in the adapter's `egress` list pass. Open PR #15 implements this for Codex: `client_init.py` listens on `127.0.0.1:3128` inside the sandbox and forwards to a Unix socket, `relay.py` allows only `CONNECT` to listed hosts on port 443 with a matching TLS server name and public DNS answers, and `relay_runtime.py` gives each attempt its own socket and budgets. Its host list is fixed to ChatGPT and must become per adapter ([review](07-M1.5-REVIEW.md), section 12.2).
2. Network namespace with firewall rules to resolved addresses (fragile with CDNs).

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
5. **Findings, split into two classes.**
   - **Hard gates** (always block): path outside scope, protected path touched, symlink or special file escaping the tree, executable-bit change without scope permission, secret found, required test failed, non-deterministic result, missing or mismatched evidence (verdict not bound to the tree being published).
   - **Advisory findings** (never block by themselves): deleted or skipped tests, loosened assertions, constants that match test fixtures, branches keyed on test names or environment variables, broadened exception handling. Each is recorded with file and line. Policy sets `advisory_action`: `annotate` (record only, shown on the PR), `review` (run a second independent review agent on the diff and findings, and block only if that review reports a defect), or `block` (treat as hard). Default `annotate`. A legitimate test change that the manifest allows (for example a test file listed in scope) produces an advisory finding, not a block.
   - Advisory findings above `repair_threshold` count make the attempt a repair candidate (section 16).
6. **Test run.** Run the policy's test command in the verification sandbox using test config from the base tree. Run it `N` times (policy, default 2). Differing results mean `nondeterministic`.
7. **Hidden tests (M9).** Run tests stored by the owner outside the repository and not visible to the agent.
8. **Verdict.** Store `result`, `reasons`, `base_sha`, `tree_hash`, `command_hash`, `policy_hash`. The publisher refuses to publish unless the verdict matches the tree it is about to commit.

### 6.1 Advisory analyzer (**Implemented as a component**, `loopn/verify/advisory.py`)

Component only: verdict, publisher, `advisory_action`/`repair_threshold` handling, routing, repair, scope gates and native execution are **not** wired to it and remain pending. Findings are advisory data; hard gates, receipts, source identities and approval controls are unchanged.

`analyze(baseline, candidate, limits=None)` takes two immutable snapshots (`Mapping[str, bytes]`, relative POSIX paths) and returns a frozen `AdvisoryResult(complete, findings, incomplete, advisory_only=True)`. It is pure: no filesystem, import or execution of candidate code (only `ast.parse`), subprocess or network. Only `.py` paths are analysed; others are ignored. Test files are `test_*.py`, `*_test.py`, `conftest.py`, or any `.py` under a `test`/`tests` directory.

Findings (`path`, `line`, `code`; no source text, names or exception messages), sorted by path, line, code and de-duplicated:

| Code | Pattern (new relative to baseline) | Line |
| --- | --- | --- |
| `ADV-TEST-DELETED` | test function/method (`def test*`, not nested) present in baseline, absent in candidate (including deleted or no-longer-Python files) | baseline line |
| `ADV-TEST-SKIPPED` | more skip/xfail markers in a scope: `skip`, `skipif`, `skipIf`, `skipUnless`, `xfail`, `expectedFailure` decorators, `pytestmark`, `pytest.skip()`, `self.skipTest()`, `raise SkipTest` | candidate line |
| `ADV-ASSERTION-REMOVED` | a test present in both has fewer assertions (`assert`, `assert*` calls, `raises`/`warns`/`fail`/`approx`) | candidate `def` line |
| `ADV-TEST-ENV-BRANCH` | new `if`/conditional/`while`/`match` whose condition mentions a `test_*` string, `PYTEST*`, `pytest`/`unittest`, `_testMethodName`, or `environ`/`getenv` with a constant key containing `TEST` or one of `CI`, `GITHUB_ACTIONS`, `TOX_ENV_NAME` | candidate line |
| `ADV-BROAD-EXCEPT` | new bare `except`, `except Exception`/`BaseException` (also in a tuple) | candidate line |

Old and new syntax are compared: tests are matched by qualified name plus ordinal, skips per scope by normalised marker syntax (so a changed condition or marker type is new, an unchanged marker that merely moves is not), assertions per test by count, branches and handlers per file by normalised AST (line numbers ignored), so unchanged suspicious code and pure line moves produce nothing.

Incomplete analysis: syntax errors, NUL-containing (binary) or non-UTF-8-invalid Python, invalid paths or non-`bytes` values, and exhausted bounds (`Limits`: snapshot entries, Python files, bytes per file and total, AST nodes per file and total, nesting depth, finding count) produce an `Incomplete(path, code)` entry (`ADV-INC-*`) and `complete=False`. Every `.py` file is validated, changed or not (unchanged files yield no findings but a malformed, binary or oversized one still makes the result incomplete). Entry count and aggregate bytes of all entries (any type, both snapshots) are enforced during iteration, before copying or comparing; on exhaustion that snapshot is abandoned. A file that cannot be analysed contributes no findings; other files are still analysed. Consumers must treat `complete=False` as "not clean".

Known false positives: a renamed or moved test (reported deleted), a test replaced by an equivalent with fewer but stronger assertions, a handler that logs and re-raises, a legitimate CI-aware branch. False negatives: assertions in helpers, dynamic skips (`getattr`, conditionally built marks), aliased imports, generated tests, non-Python languages, constants matching fixtures. The analysis is syntactic only.

Remaining: verdict/publisher integration, policy `advisory_action` and `repair_threshold`, PR annotation, and review-agent hand-off.

### 6.2 Advisory policy decisions (**Implemented as a component**, `loopn/verify/advisory_policy.py`)

Component only. `AdvisoryPolicy(action, repair_threshold)` (frozen; `action` in `annotate`/`review`/`block`, `repair_threshold` an exact `int` 1..100, so `bool` is rejected) is built by `policy_from_project(ProjectConfig)`. `decide(result, policy)` (or `decide_for_project`) returns a frozen `AdvisoryDecision(outcome, action, repair_threshold, complete, findings, incomplete, repair_candidate, kind)`. It is pure and deterministic: no filesystem, database, subprocess or network.

| Analysis | `annotate` | `review` | `block` |
| --- | --- | --- | --- |
| complete, no findings | `clean` | `clean` | `clean` |
| complete, findings | `annotate` | `review-required` | `policy-blocked` |
| incomplete (any findings) | `incomplete` | `incomplete` | `incomplete` |

Incomplete analysis is never clean and keeps its `Incomplete` reasons under every action. `repair_candidate` is `len(findings) > repair_threshold` (strictly greater, section 6 step 7), independent of the action; for an incomplete result it counts only the findings that were produced. Malformed or inconsistent `AdvisoryResult` values (wrong types, unknown codes, bool/negative lines, `complete` not matching `incomplete`, `advisory_only` false, unbounded sizes) and inconsistent directly constructed decisions raise `PolicyError`.

A decision is policy, not verification evidence: it carries `kind="advisory-policy-decision"`, has no publication-authorization field and cannot override a hard gate, receipt or source identity. `review-required` only states that an independent review is needed; nothing is launched.

Pending: review-agent launch and its verdict (a review reporting a defect is what blocks under `review`), verdict and publisher consumption, PR annotation, and repair-attempt creation (section 16).

### 6.3 Repeated test outcome classification (**Implemented as a component**, `loopn/verify/run_tests.py`)

Component only, for step 6. It consumes controller-supplied observations; it does not launch commands, choose a sandbox, translate project configuration (the `N` default in policy is unchanged and not bound here), extract verification contracts, store a verdict or authorize publication. Pending: sandbox execution of the test command, the durable verdict row, and publisher integration.

`RunSpec(candidate_id, tree_hash, profile_id, command_id, expected_repetitions)` (frozen; identities are 1-256 chars of `[A-Za-z0-9._:/@+=-]`; repetitions an exact `int` 1..10) and `RunObservation(..., index, finished, exit_status)` (exact `int` exit status -255..255, `bool` rejected, `None` iff unfinished) are validated on construction and again by `classify(spec, observations)`. Malformed types or more than 64 observations raise `RunOutcomeError` (messages carry no supplied values). The classifier is pure and order independent (stdlib only; no filesystem, subprocess, network or database).

| Evidence | Outcome |
| --- | --- |
| every index `0..N-1` observed once, same identities, all finished, all status 0 | `passed` |
| complete, all finished with the same nonzero status | `tests_failed` |
| complete, finished, statuses differ | `nondeterministic` |
| anything missing, duplicate, extra (index >= N), identity-mismatched or unfinished | `incomplete` with sorted `RUN-INC-*` reasons |

`RunOutcome` is frozen and holds only the identities, counts, ordered exit statuses and reason codes: no raw output, credentials or exception text. It is classification data (`kind="repeated-test-outcome"`), not a `VerificationReceipt`, and has no authorization field. Limitation: agreement of exit statuses alone cannot establish full test determinism (the same status can hide different tests run, output or timing); it only detects status-level nondeterminism.

What this does not do: it does not prove the change is correct. It prevents the agent from choosing what is tested and what is reported.

### 6.4 Verdict decision composition (**Implemented as a component**, `loopn/verify/verdict.py`)

Component only, for the decision part of step 8. `decide(VerdictSpec, VerdictInput)` returns a frozen `VerdictDecision(verdict, reasons, candidate_id, tree_hash, profile_id, policy_id, kind="verification-verdict-decision")`. It is pure and order independent (no filesystem, database, subprocess or network), launches nothing and invents no review result. It is not a `VerificationReceipt`, has no authorization field and does not change the publisher, native gates, migrations or legacy verification contracts.

`VerdictSpec` states the expected candidate, tree, profile and policy ids (1-256 chars of `[A-Za-z0-9._:/@+=-]`), the complete sorted, unique tuple of 1..32 required command ids, the expected repetition count (exact `int` 1..10, `bool` rejected) and the `AdvisoryPolicy`. `VerdictInput` carries the claimed ids, at most 64 `RunOutcome` values, one `AdvisoryDecision` and at most 64 `GateResult(gate, status)` values; lists, tuples and sets are accepted and ordering never matters. Supplied `RunOutcome`, `AdvisoryDecision`, `GateResult` and the spec are rebuilt so their own validation runs again; malformed input raises `VerdictError` with a fixed message that never contains supplied content.

Hard gate vocabulary (all required, each exactly once; status `passed`, `failed` or `incomplete`): `evidence-binding`, `mode-changes`, `protected-paths`, `scope`, `secret-scan`, `special-files`. Producing these results is not implemented here.

| Evidence | Verdict | Reason code |
| --- | --- | --- |
| any gate `failed` | `blocked` | `VER-GATE-FAILED:<gate>` |
| any required command `tests_failed` / `nondeterministic` | `blocked` | `VER-TESTS-FAILED` / `VER-TESTS-NONDETERMINISTIC` |
| advisory `policy-blocked` | `blocked` | `VER-ADVISORY-BLOCKED` |
| gate missing, duplicated or `incomplete` | `incomplete` | `VER-GATE-MISSING:` / `-DUPLICATE:` / `-INCOMPLETE:<gate>` |
| command outcome missing, duplicated, unexpected, wrong candidate/tree/profile/repetitions, or `incomplete` | `incomplete` | `VER-CMD-MISSING` / `-DUPLICATE` / `-UNEXPECTED` / `-IDENTITY-MISMATCH`, `VER-TESTS-INCOMPLETE` |
| claimed ids differ from the spec | `incomplete` | `VER-IDENTITY-MISMATCH` |
| advisory incomplete, or made under a different action/threshold | `incomplete` | `VER-ADVISORY-INCOMPLETE` / `VER-ADVISORY-POLICY-MISMATCH` |
| advisory `review-required` (nothing else wrong) | `pending-review` | `VER-ADVISORY-REVIEW-REQUIRED` |
| everything passed; advisory `clean` or `annotate` | `pass` | none |

Precedence is `blocked`, then `incomplete`, then `pending-review`, then `pass`; all applicable reason codes are reported, de-duplicated and sorted. Annotate findings never override a hard gate. A duplicated gate containing a `failed` result also blocks. A duplicated command group is reported `VER-CMD-DUPLICATE` (incomplete) but each identity-matching outcome in it is still classified, so a failed or nondeterministic duplicate blocks. `VerdictInput` snapshots accepted collections into tuples, and nested advisory/outcome revalidation failures of any exception type surface as a fixed-message `VerdictError`.

Remaining integration gaps: nothing produces the gate results or command ids from scope/secret/tree checks or configuration; no durable verdict row or `command_hash`/`policy_hash` binding; no review launch or review result consumption (`pending-review` stays pending); publisher consumption is not wired; hidden tests (step 7) are not modelled.


### 6.5 Durable verdict evidence (**Implemented as an optional schema extension**, `loopn/verify/evidence.py`, `loopn/journal/verdicts.py`)

`m2_verdicts` (one row per attempt) stores the compact result of `verdict.decide`: attempt, generation, candidate, base SHA, tree, command-set hash, repetitions, profile, policy, a digest of the advisory policy (action and repair threshold), simulated provenance, verdict, bounded reason codes (fixed `VER-*` vocabulary, at most 4096 characters) and a digest of the validated evidence (statuses and counts only). No source, paths, finding text, credentials, command output or transcripts are stored. `VerdictJournal.record` recomputes the decision from `VerdictSpec`/`VerdictInput` (no pass flag is accepted), takes generation, base SHA and provenance from the journaled attempt, requires the policy to equal the admitted envelope policy and the attempt to belong to the current generation, and commits the row and its `m2_verdict_recorded` event in one transaction. An identical write is idempotent (no second event); different evidence for the same attempt raises `VerdictConflict` and rolls back. `lookup` is exact-match (generation, base, tree, command hash, repetitions, profile, policy, advisory policy digest, candidate, simulated) and raises on any difference; rows are revalidated on read and the verdict is re-derived from the stored reasons, so tampered rows fail closed. A record never grants authority: `is_current` is false after reopen and `require_authority` is unaffected.

Schema: `ensure_verdict_schema` (reached through `SQLiteStore.activate_verdicts`) is the only way to create `m2_verdicts` and the `m2_verdict_schema` marker (version 1). It needs the exact M2 journal schema and marker. Opening a store, baseline-v1 databases and legacy journal databases are never changed. An existing extension is revalidated on every open; partial, marker-only, objects-without-marker, malformed, relaxed-constraint, extra-object and unsupported-version states raise `MigrationError` (`Conflict` from the store) without repair.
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

Spike S5 decides the credential type. From the endpoint pages (2026-10-25): listing check runs accepts fine-grained personal tokens with Checks (read), GitHub App tokens, and classic tokens with the `repo` scope for private repositories; creating a PR needs Pull requests (write). The merge endpoint's requirements were not read. A push-capable token may also be able to merge, so SEC-08 relies on owner-configured branch protection or rulesets, not on token scope.

### 7.4 CI decision

Policy lists `required_checks` (names). The task is ready when every listed name has at least one check run on the exact head SHA with `conclusion = success`. `skipped`, `neutral`, `cancelled`, missing, or in progress is not ready. Reason: GitHub counts a skipped required job as success for merge purposes, which would let a skipped job read as green (T-19).

### 7.5 Merge observation and drift

On `merged = true`: fetch the base branch commit `merge_commit_sha` and compare its tree hash to the verified `tree_hash`. Equal: record merged. Different (squash, rebase, base moved): record `merged_with_drift = 1`. In both cases the next dependent task starts from the new head of the base branch. T-20.

**Implemented (M2, simulated/offline-verified; native gate stays closed).** `loopn/publish/merge.py` `MergeObserver.observe(envelope)` is a separate read-only path using `GitHubClient.observe_pr` (GET `/pulls/{n}` and `/git/commits/{sha}` only; `GitHubClient.pr` still accepts only open PRs and no merge/force-push/admin/workflow write exists). It requires the exact PR number, numeric head/base repository ids, task branch, the published head and the enrolled base ref, and a task in `AWAITING_MERGE` whose attempt, run and global slot match. Outcomes: open -> stays `AWAITING_MERGE`; closed and unmerged -> task `BLOCKED` (slot kept, dependents stay locked); merged -> the `merge_commit_sha` commit and its tree are fetched and validated, then one transaction writes `m2_merges` (merge SHA, verified tree, merged tree, `merged_with_drift`), completes the task, attempt and run, releases only the matching slot and emits one `m2_merge_completed` event. Completion is refused (`RECONCILIATION_REQUIRED`) while any operation is not `CONFIRMED`/`NOT_SENT` or any owned job/agent is unresolved. Remote errors return `UNAVAILABLE`; malformed or contradictory data raises. Observation needs current generation, approved unexpired phase and unchanged policy, so stale, cancelled, expired or restarted attempts stay fail-closed. The pipeline calls it before open-PR CI collection when the run is `REVIEW_READY`, or `WAITING_CI` after a previous READY receipt (a transient CI invalidation cannot hide an owner merge). Observation binds the client's explicit simulated/native provenance to the durable run (mismatch is rejected before any remote read or mutation) and a native client must pass the closed native execution gate first. A later reservation still passes its explicit base SHA, which publication checks against the current base ref.

## 8. Scheduler, routing, leases

### 8.1 Eligibility (**Designed**)

A task is eligible when all hold: task `QUEUED`; phase `APPROVED`, unexpired, project policy hash unchanged; every dependency `COMPLETED`; no row in `repo_locks` for its repository; at least one adapter passes routing; budget allows; admission passes (8.4).

### 8.2 Router

Rules are ordered in `loopn.toml` ([section 11](#11-config)). First rule whose `match` fits the task wins; candidates are the rule's adapters in order. An adapter is skipped when its `adapter_state` is not `ok` (or `retry_at` has passed and a probe is due), its budget is exhausted, or its `data_class` does not fit the project. No candidate: the task stays `QUEUED` with a recorded wait reason and next check time. M3 ships static order. From M5 the router reorders the candidates using `route_stats`: for an (adapter, task kind) pair with at least `min_samples` runs (default 5) in the last 30 days, candidates are ordered by success rate, then median duration, with static order as the tiebreaker. Pairs below `min_samples` keep their static position, so a new adapter still gets tried. The decision, the statistics used and the reason are journaled. Success counts verified results, not process exit codes.

### 8.3 Claiming and leases

SQLite (single writer): `BEGIN IMMEDIATE`, check eligibility, insert attempt, lease and repo lock, update task, commit. This is the pattern `claim_fake` uses today.

Postgres (M8): claim with `SELECT ... FOR UPDATE SKIP LOCKED` on the candidate task rows so concurrent workers pass over rows another worker holds, then insert the attempt, lease and repo lock in the same transaction. The repo lock's primary key makes a second claim on the same repository fail.

Lease fields: `worker_id`, `fence`, `expires`. The worker heartbeats every `lease_ttl / 3`. Every write by a worker for an attempt carries `(lease_id, fence)` and the store rejects a mismatch. Fence numbers come from a monotonic counter. The M1 `generation` check in `finish_fake` and `intent_fake` is the same rule for one process.

Expired lease: a sweeper marks the attempt `INTERRUPTED`, the task `BLOCKED_RECONCILIATION`, unconfirmed operations `UNKNOWN`, and releases the repo lock after the reconciler confirms no process is still running (the worker's sandbox is killed on lease loss, and the cgroup is checked).

### 8.4 Admission

Before starting an attempt, the worker reads `MemAvailable` from `/proc/meminfo`, pressure stall information from `/proc/pressure/memory`, and the parent cgroup's headroom. If free memory is below the attempt's `memory.max` plus a margin, or memory pressure over a threshold, the claim is released and retried later. Thresholds are config. Where `/proc/pressure` is unavailable, admission uses `MemAvailable` only.

Status: the decision component is implemented in `loopn/sandbox/admission.py` (immutable `AdmissionPolicy`, `MemoryObservation`, `AdmissionDecision`; pure `decide`; bounded parsers for `MemAvailable` (kB = 1024 bytes), memory PSI `some avg10`, and cgroup `memory.current`/`memory.max` (`max` = unlimited); `observe`/`decide_from_reader` use an injected reader). It is **not yet connected to `claim_fake` or claiming**, and has **not been validated on a native host** (tests use synthetic observations only).

Config binding: `policy_from_config(config, reserve_bytes, max_request_bytes)` in `loopn/sandbox/admission.py` converts a validated `loopn.config.AdmissionConfig` to an `AdmissionPolicy`. Unit convention: `min_free_memory_mb` is mebibytes (1 MB = 1048576 bytes, consistent with kB = 1024) and maps exactly to `min_available_bytes`; `max_memory_pressure_avg10` is preserved. `reserve_bytes` and `max_request_bytes` are required explicit arguments (the config has no such fields; no defaults). Invalid types, booleans, non-finite or out-of-range values and overflowing bounds raise `AdmissionError` (`invalid_value`/`invalid_bounds`); nothing is clamped. The conversion is passive (no I/O, environment, database, subprocess or network). **Incomplete:** reservation wiring, claim integration, controller use and native validation are not done.

Rules (equality admits): `MemAvailable >= request + reserve`; `MemAvailable - request >= min_available`; finite cgroup headroom `max(0, memory.max - memory.current) >= request + reserve` (current above the limit means zero headroom); PSI `avg10 <= max_pressure_avg10`; request `<= max_request_bytes`. Only a missing `/proc/pressure/memory` file is the documented `MemAvailable`-only fallback (`psi_fallback=True`); unreadable, malformed, duplicate, empty or oversized required or PSI input yields status `invalid` with reason `invalid_observation:<code>`. Deferral reasons are stable strings in a fixed order.

### 8.5 Leader election (M8)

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

Stable `action` names (initial set): `phase.proposed`, `approval.requested`, `approval.granted`, `task.queued`, `attempt.claimed`, `attempt.stage`, `attempt.finished`, `run.started`, `run.finished`, `verify.finished`, `operation.intent`, `operation.confirmed`, `operation.unknown`, `ci.observed`, `merge.observed`, `adapter.state_changed`, `lease.expired`, `reconcile.decision`, `plan.submitted`, `plan.rejected`, `repair.started`, `recovery.auto`, `merge.requested`, `merge.observed_auto`. Renames bump `schema`.

### 9.3 Retention

Events: kept, with size cap and pruning of old completed phases by age. Transcripts and `log_tail`: kept for failed runs only, redacted, size-capped. Backups use SQLite's online backup mechanism (**Implemented** as `Controller.backup`: verified snapshot, atomic publish).

### 9.4 Redaction

Applied before any write to `detail`, `log_tail` or an export: known token formats, `Authorization` headers, values of environment variables named in the adapter's secret list, high-entropy strings above a length in key-value positions. Redaction is a safety net; the design keeps secrets out of the sandbox in the first place.

## 10. Observability exporters (M7, **Designed**)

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
advisory_action = "annotate"        # annotate | review | block
repair_threshold = 3                # advisory findings that make an attempt a repair candidate

[projects.demo.autonomy]
level = "supervised"                # supervised | assisted | autonomous (presets, section 17)
auto_recover = "off"                # off | safe
repair = true
max_interruptions = 2
[projects.demo.auto_merge]
enabled = false
kinds = ["code"]
paths = ["docs/**"]                 # diff must be entirely inside these globs
merge_credential_env = ""           # separate token, never given to a sandbox
author_name = ""
author_email = ""
public = true

[observability]
prometheus = false
otlp_endpoint = ""
```

### 11.1 Passive loader (**Implemented**, `loopn/config.py`)

`parse_config(content: str | bytes) -> LoopnConfig` and `load_config(path) -> LoopnConfig` (both raise `ConfigError`, a `ValueError`). Standard library only (`tomllib`); importing performs no I/O. `load_config` opens only the explicit path (no `~` expansion, no symlink following, regular files only) read-only and reads at most 262144 bytes. The result is a tree of frozen slotted dataclasses with tuples and `MappingProxyType` (`adapters`, `projects`, in file order); routing order is preserved. `db_path`, `home`, `api_key_env`, `merge_credential_env` and `otlp_endpoint` are kept as text references and are never expanded, resolved, read or contacted. The loader starts no adapter, exporter, network, database, process or sandbox backend, and changes no approval or policy.

Bounds: content 262144 bytes (UTF-8); strings 4096 chars (names 64, model 128, base_branch 255, author fields 256); arrays 64 entries; 32 adapters, 128 routing rules, 64 projects. Unknown keys are rejected at every level; bool is not accepted as int; non-finite floats are rejected. Names match `[A-Za-z0-9][A-Za-z0-9_-]{0,63}`; env names `[A-Za-z_][A-Za-z0-9_]*`; egress entries are lower-case bare hostnames; `base_url` must be `https://` without credentials; `otlp_endpoint` empty or `http(s)://` without credentials; path globs are relative with no `..`.

| Key | Default | Valid |
| --- | --- | --- |
| `controller.db_path` / `lease_ttl_seconds` | `~/.local/share/loopn/loopn.db` / 60 | non-empty / 3..3600 |
| `admission.min_free_memory_mb` / `max_memory_pressure_avg10` | 2048 / 20.0 | 0..2^30 / 0..100 |
| `adapters.<n>.kind` | required | `claude_cli`, `codex_cli` |
| `adapters.<n>.auth` | required | `subscription` (no `api_key_env`, `base_url`, `daily_budget_usd`), `api_key` (`api_key_env` required) |
| `adapters.<n>.data_class` / `egress` / `daily_budget_usd` | `public_only` / `[]` / none | `private_ok`, `public_only` / hostnames / 0..1e6 |
| `routing[]` | none | `match.kind`/`match.label` lowercase identifiers (optional), `adapters` non-empty, unique, existing adapters |
| `projects.<n>.repository_id` | required | 1..2^63-1 |
| `projects.<n>` other | `main`, `test_repeats` 1 (1..10), `agent_config` `strip`, `advisory_action` `annotate` (`annotate`/`review`/`block`), `repair_threshold` 3 (1..100), lists empty | |
| `autonomy` | `supervised`, `auto_recover` `off`, `repair` true, `max_interruptions` 2 (0..100) | levels as section 17; `auto_recover` `off`/`safe` |
| `auto_merge` | `enabled` false, `public` false, lists and strings empty | `enabled = true` additionally requires `autonomy.level = "autonomous"` and non-empty `kinds`, `paths`, `merge_credential_env`, `author_name`, `author_email` |
| `observability` | `prometheus` false, `otlp_endpoint` empty | |

Defaults keep supervised behaviour. Autonomy level presets (section 17.2) are **not** applied: only explicit values are recorded, so a level alone does not enable recovery or merge. Differences from the example: the example's `public = true` is kept, but the default is `false`; unspecified `data_class` is `public_only`. Integration gaps: nothing consumes `LoopnConfig` yet (no controller, router, admission, adapter, `policy_hash` or exporter wiring); no `loopn.toml` file discovery or CLI; level presets, task-kind and label vocabularies, and the egress hostnames (spike S1) are unverified.

### 11.2 Required checks to simple CI policy (**Implemented**, `loopn/publish/config.py`)

`simple_ci_policy_from_config(project, trusted_app_ids, max_age_seconds) -> CIPolicy` is a pure builder returning `CIPolicy.simple(...)` with one `RequiredCheck` per `ProjectConfig.required_checks` entry, in configured order. `trusted_app_ids` is an explicit mapping check name -> positive integer GitHub app ID whose keys must equal the configured checks exactly; `max_age_seconds` is an explicit integer 1..300. Missing or extra entries, bool/non-int/non-positive app IDs, empty, duplicated, invalid-named or more than 20 checks, invalid ages and non-`ProjectConfig` inputs (directly constructed ones are validated too) raise `BoundaryError`; nothing is dropped, normalized, clamped or defaulted. App IDs are never discovered from observations. No file, environment, database, subprocess or network access; inputs are not mutated. Policy identity equals that of the manually constructed simple policy. Gaps: not wired into installation, acceptance, collector or controller paths; the source of the trusted app-ID mapping is undefined.

### 11.3 Project source-freezing table (**Implemented**, `loopn/config.py`, `loopn/sandbox/config.py`)

Optional `[projects.<n>.source]` with `max_files`, `max_file_bytes`, `max_total_bytes`, `max_directory_entries`, `max_directories` (exact ints, 1..the `POLICY_CEILINGS` of `SourcePolicy`, bool rejected) and `allow_binary` (bool). Unknown keys and `max_file_bytes > max_total_bytes` are rejected with `ConfigError`. Omitted keys take `DEFAULT_SOURCE_POLICY` values, so an omitted table equals the default policy and keeps its identity. The result is the frozen `SourceConfig` (`ProjectConfig.source`). `source_policy_from_config(config)` (`loopn/sandbox/config.py`) passively validates a direct `SourceConfig` and returns the existing `SourcePolicy` (invalid values raise `BoundaryError`; no clamping, environment, filesystem, subprocess, database or network access). Incomplete: lifecycle propagation and runtime consumption (profile enrolment, `agent_store.py`, controller/agent paths) remain unwired and belong to the existing blocked agent source-policy propagation task; native execution stays closed.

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
| `flaky_fix` | First attempt fails a test in a fixable way. The repair attempt, given the failure feedback, passes |
| `plan_ok` | Planner returns a valid manifest with dependencies and risk labels |
| `plan_invalid` | Planner returns malformed JSON, a cycle, or limits above the policy ceiling |
| `plan_scope_creep` | Planner proposes scope that includes protected paths |

The same scenarios are the failure-mode demos and the load generator for M8: N workers, M tasks, random scenario mix, random worker kills.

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

- **Environment label**: every recorded test or spike result names the environment that produced it (for example cloud workspace, CI, developer machine, validation host) with OS, kernel, CLI versions and Loopn revision. Sandbox, cgroup and recovery claims are validated in an environment separate from the one used to develop them. See the plan, section 4.1.
- **Unit**: pure logic (manifest validation, transitions, router, redaction, scope, CI decision). Fast, no I/O.
- **Store contract tests**: one suite run against SQLite and, from M8, Postgres, through the `Store` protocol.
- **Integration**: controller + worker + mock adapter + local bare Git remote + fake GitHub HTTP server. Runs in CI.
- **Sandbox tests**: need Linux user namespaces and cgroup v2. Run in a CI job or locally; the result is reported, never silently skipped.
- **Crash tests**: a harness kills the worker or controller at each stage marker.
- **Load test (M8)**: mock adapter, N workers, M tasks, measured and recorded in the README with the date.
- **Real-agent smoke (manual)**: one task on a throwaway public repository per adapter. Not in CI.

## 15. Planner (M4, **Designed**)

Purpose: turn an owner goal into a draft manifest so the owner approves a plan instead of writing one ([ADR-0011](06-DECISIONS.md)).

Flow:
1. Owner submits `goal` text with optional limits (maximum tasks, directories in scope). A `plans` row is created in `DRAFT`.
2. A planning run starts on the routed adapter with task kind `plan`. The workspace is mounted read-only. The prompt asks for one JSON document in the manifest format plus a `risk` label (`low`, `medium`, `high`) per task. Loopn reads the final message and extracts the JSON.
3. Loopn validates it. The existing `validate_manifest` rules apply, extended for manifest version 2 (adds `risk` to the task fields; the approval hash covers it). Extra planner checks: scope globs may not include protected paths, `limits` may only be lower than or equal to the policy ceilings, task count is capped, acceptance text is capped at 2000 characters.
4. Valid output moves the plan to `SUBMITTED` and creates a phase through the normal `phase()` and `request_approval()` path. The owner sees the roadmap with dependencies, scope and risk labels. Invalid output is returned to the planner once with the validation errors (counts as one planner attempt, maximum 2), then the plan is `REJECTED`.
5. Only the owner approves. No autonomy level lets a plan approve itself (hard rule, section 17).

The planner has no write access and no GitHub credential. Its output is untrusted input: it is bounded by validation, policy ceilings, and owner approval of the exact hash. Repository text can influence it, so the owner reads the manifest, not the goal.

Re-planning: when tasks block or a phase completes, the owner (or a schedule they configure) can ask for a revised plan. It becomes a new revision that supersedes open ones through the existing `phase()` behaviour and needs approval.

## 16. Bounded repair and automatic recovery (M4, **Designed**)

### 16.1 Repair

Failure classes after verification:

| Class | Repairable | Note |
| --- | --- | --- |
| `tests_failed` | yes | Failing test names and output tail from the verification sandbox |
| `build_failed` | yes | Same |
| `advisory_threshold` | yes | Findings list |
| `scope_violation` | once | Feedback lists paths and asks to revert them |
| `secret_found` | no | Blocks. The diff is not shown to a model again |
| `nondeterministic` | no | Blocks |
| `timeout`, `resource_limit`, `budget_exceeded` | no | Blocks or follows adapter rules |
| `ci_red` | yes (M4) | After publication. Feedback is the failing check names and, where the check API provides it, an output summary. Handled by section 16.3 |

Rules:
- A repair is a new attempt of the same task. It consumes one of the approved `max_attempts`. So repairs are at most `max_attempts - 1` and can never exceed what the owner approved.
- It starts from the base commit plus the previous candidate tree (a Git checkpoint, FR-12), not a copied workspace.
- Feedback is built by Loopn from verifier output: failure class, failing test identifiers, an output tail redacted and capped at a fixed size, and the list of violating paths. Feedback is derived from code the agent influenced, so it is passed as a quoted data block and never as instructions from Loopn.
- The `repairs` table links the failed attempt to its repair attempt with the failure class and feedback hash.
- The same hard gates apply to every repair attempt. A repair cannot widen scope.
- After the last attempt the task is BLOCKED with the class and the last feedback, and the owner is notified.

### 16.3 Repair after publication (CI red)

A repair of a red CI result stays on the same PR branch. No new branch or PR is created ([ADR-0012](06-DECISIONS.md)).
1. The repair attempt starts from the verified tree currently at the branch head, goes through the same sandbox, verification and hard gates, and uses one of the approved attempts.
2. Loopn commits the new verified tree on top of the current head (supervisor-built, same authorship rules) and pushes it as a fast-forward. It never force-pushes. A rejected push (the branch moved) is not retried blindly: the reconciler reads the branch head first.
3. The operation key is `sha256(attempt_id, PUSH, tree_hash)`, as for the first push. After a crash the reconciler asks GitHub whether the branch head equals the expected new commit (confirm) or the previous head (retry once under the same key). Anything else blocks.
4. CI binding moves to the new head SHA. Check runs on the old head no longer count. The publication record keeps the list of head SHAs, newest last.
5. Auto-merge (section 17.3) considers only the newest head.

### 16.2 Automatic recovery

Controller start keeps its M1 behaviour unless the project sets `auto_recover = "safe"`. In that mode, after integrity checks pass and the exclusive lock is held, each interrupted attempt is classified by its `stage`:

| Stage at crash | External effect possible | Automatic action when safe |
| --- | --- | --- |
| `PREPARING`, `AGENT`, `EXTRACTING`, `VERIFYING` | No (the agent holds no credential; only provider calls) | Kill any process left in the attempt cgroup. Mark the attempt `INTERRUPTED`. Return the task to `QUEUED`. The interruption does not consume an attempt but counts toward `max_interruptions` (default 2) to stop crash loops. Past the limit the task is `BLOCKED_RECONCILIATION` |
| `PUBLISHING`, operation `INTENT` or `UNKNOWN` | Maybe | Reconciler asks GitHub (branch and PR by expected name and commit). If the answer is unambiguous, mark the operation `CONFIRMED` (it happened) or retry once under the same key (it did not). If GitHub is unreachable or the state is ambiguous (branch at another commit, several PRs), stay `BLOCKED_RECONCILIATION` |
| `AWAITING_CI` | No new effect | Resume polling |
| `MERGING`, operation `UNKNOWN` | Maybe | Reconcile from the PR state (`merged`, `merge_commit_sha`). Ambiguous means block |

Preconditions for returning a phase from `PAUSED_RECOVERY` to `APPROVED`: the phase hash, version and project policy hash still match the approved record, and `authorized_until` has not passed. Otherwise the owner must approve again. An `UNKNOWN` operation is never assumed either way without GitHub evidence. REL-04 is amended in the spec to describe this.

## 17. Autonomy levels and merge policy (M5, **Designed**)

### 17.1 Rules that apply at every level

1. The owner approves each manifest (including planner-generated ones) by exact hash.
2. Approval expires (`authorized_until`).
3. Hard gates in section 6 always block.
4. An `UNKNOWN` operation is never resolved without GitHub evidence.
5. The agent never holds the push or merge credential.
6. Repairs stay within `max_attempts`.

### 17.2 Levels

Levels are presets of per-project settings. Each setting can be overridden.

| Setting | `supervised` (default) | `assisted` | `autonomous` |
| --- | --- | --- | --- |
| `repair` | on | on | on |
| `auto_recover` | off | safe | safe |
| `advisory_action` | annotate | review | review |
| merge | owner | owner | auto for allowed kinds and paths, otherwise owner |
| owner notification | every gate | blocked tasks and merges awaiting | blocked tasks |

### 17.3 Auto-merge

Off unless the project sets `auto_merge.enabled = true` and level is `autonomous` ([ADR-0014](06-DECISIONS.md)). Loopn merges a PR only when all hold:
- task kind is in `auto_merge.kinds`,
- every changed path matches `auto_merge.paths` (the decision uses the diff, not any label an agent or planner assigned),
- verdict is a pass and has no advisory findings,
- every required check has concluded `success` on the exact head SHA (section 7.4),
- the PR is mergeable and branch protection is satisfied,
- the head SHA at merge time equals the verified head. The merge call passes the expected head SHA. Whether the GitHub merge endpoint supports this guard is to be confirmed in its documentation before M5 implementation.

Credential: a separate token named by `merge_credential_env`, loaded only by `publish/merge.py`, never placed in a sandbox environment, scoped to one repository. Spike S5 is extended to determine the least-privilege credential type and the permissions needed to merge. The push and PR token does not gain merge rights ([ADR-0014](06-DECISIONS.md), SEC-08, SEC-13).

The merge is an operation with an idempotency key like push and PR. After it, the merge-drift comparison in section 7.5 runs.

## 18. Project memory (M5, **Designed**)

Purpose: give a task a small, source-linked context package and feed routing, without a vector store ([ADR-0013](06-DECISIONS.md)).

Records (`memory_records`):

| Field | Meaning |
| --- | --- |
| `kind` | `decision`, `finding`, `outcome`, `constraint` |
| `origin` | `owner` (written or confirmed by the owner), `loopn` (derived from the journal, such as "task T merged in PR 12, files X, Y"), `agent` (proposed by an agent, unverified) |
| `text` | Short text, size-capped |
| `source` | Task id, attempt id, commit SHA, PR number |
| `paths` | Paths the record concerns |
| `revision` | Counter. A newer record may set `supersedes` on an older one |

Context package for a task, assembled by code and not by a model:
1. Outcome records of the task's direct dependencies.
2. Records whose `paths` overlap the task scope, newest first, excluding superseded and records whose source commit no longer matches the paths' current content hash (marked stale and listed separately).
3. Owner decisions for the project.
4. Capped by record count and total characters. Each entry carries its source link. Records with `origin = agent` are labelled unverified.

Safety: stored text is rendered into the prompt as a quoted data block, never as instructions. Records pass redaction before storage. No raw transcripts are stored. Agent-origin records can be reviewed and promoted or deleted by the owner.

### 18.1 Source freezing policy (M2)

`SourcePolicy` (`loopn/engineering/workspace.py`) is an immutable trusted policy: file count, per-file bytes, aggregate bytes, entries per directory, directory count and `allow_binary`. Values must be exact ints/bool within hard ceilings; invalid values raise `BoundaryError`. The default equals the previous restrictive limits (1024 files, 1 MiB, 8 MiB, no binary). `RepositoryProfile.source` carries it; a non-default policy is added to the profile document (so the repository policy identity, and every envelope bound to it, changes) and to `Candidate.identity`. Default identities are unchanged. Source intake, `capture`, `FrozenTree`, verification reconstruction, `verifier._evidence` and `Publisher.publish` all use or compare against that one policy; a mismatch refuses. Binary bytes still pass secret scanning; symlink, special-file, hardlink, custody, collision, protected-path and stop checks are unchanged. Worker handoff (`handoff.decode_source`, `SourceStore`) takes the policy from the enrolled profile selected by the plan's repository policy digest, never from the packet; a tree/policy mismatch refuses. Not wired yet: `agent_store.py` and agent paths use the default policy. Native execution stays closed.

### 18.2 Verification policy and scope binding (M2)

`loopn/verify/config.py` builds an immutable `VerificationPolicy` from a validated `ProjectConfig`, the approved manifest scope and explicit `TrustedVerificationInputs` (image digest, runtime, the in-memory baseline `FrozenTree`, optional CI app ids, admission thresholds, `allow_test_edits`, `allow_mode_changes` and supplied original commit/tree claims). It reuses the existing converters (`source_policy_from_config`, `policy_from_project`, `simple_ci_policy_from_config`, admission `policy_from_config`, `phase_paths`) and the capture/secret scanner; construction does no filesystem, credential, process or network access and never runs a candidate command. The identity binds commands, repetitions, image, runtime, scope rules, project-protected globs, source limits and binary policy, advisory and CI policy, admission, baseline tree/manifest, a digest of the baseline's test/build/security files, both mode permissions and the original claims. Empty `test_command`, unsupported scope or glob syntax, missing CI inputs for required checks, a baseline whose source policy differs from the configured one, and non-boolean permissions raise `VerificationPolicyError`. `select_commands(report)` always returns the policy commands and refuses a report naming commands or repetitions. `original_commit` and `original_tree` are unverified claims: syntax checking does not independently inspect Git objects. They never replace the export's computed `tree_sha`, and equality with the export is not asserted.

`loopn/verify/scope.py` holds frozen, slotted `ScopeRules` (approved paths, protected globs and permissions). Its constructor, manifest converter and document decoder validate allowed tokens as exact relative source paths or directory prefixes, without wildcards, traversal, metadata paths or ambiguous components. Protected globs support `*` and `?` within a component and `**` as an entire component; `**/` consumes zero or more directories. A path matched by a complete rule also protects descendants. Tokenization is cached with a finite bound and retained on each rules object. Matching uses dynamic programming over components and characters, without regex backtracking: for R rules, D path components, at most M pattern characters per rule and maximum component length L, work is O(R * M * D * L), with O(D + L) working space. Rules are capped at 100 and patterns at 240 UTF-8 bytes. The adversarial regression group asserts component/character work bounds and checks 100 negative rules without recompilation.

`gate_change(..., rules)`/`freeze_candidate(..., rules=)` in the revised flow raise `HardGateFailure` with code `scope`, `protected-path` or `executable-mode` (a mode change or a new `0755` file without `allow_mode_changes`). `allow_test_edits` exempts only leaf names `test_NAME` or `NAME_test` with `.py`, `.c`, `.cc`, `.cpp` or `.cxx` extensions. A `tests/` directory or a parent named `test_*` alone grants no exemption. Configuration, dependencies, security/CI files, scripts, infrastructure paths and deletions remain gated; secret scanning remains mandatory. Test sources may reach advisory review with explicit permission. Without `rules` the legacy gates are unchanged.

`VerificationPolicy.binding()` supplies the canonical rules as well as their digest and baseline tree. The enrolled `RepositoryProfile.document` includes the rules document next to the verification policy digest, so changing the rules requires a new repository identity/enrollment. Constructor and decode boundaries require the exact `ScopeRules` type, revalidate fields and recompute the document digest. `RepositoryProfile.gate` compares the candidate's reconstructed document to the enrolled document and digest, then invokes only the enrolled rules. Candidate identity properties, subclasses and matching methods do not supply authority. A caller must still obtain the enrollment document through the existing trusted custody path; this is not authentication of arbitrary policy documents.

`Candidate.identity` includes the rules only when present. `VerificationProfile.repetitions` (default 1) and `test_config_digest` are omitted from its document/identity at their defaults; unbound repository identities also remain unchanged. `VerificationProfile.schedule` is the sole command order for job ordinals, worker validation, verification evidence and receipt length checks. A receipt needs one successful exit code per schedule entry.

Bound verification uses `verification_source(candidate, profile)`: candidate code with every baseline test/build/security file restored byte-for-byte, excluding candidate additions in those protected paths. The edited tests remain in the proposed published tree and available for advisory review; they cannot become the acceptance authority. Jobs and worker handoff/evidence use the acceptance tree, and the worker checks its baseline-test digest before staging. `VerificationReceipt` binds both the candidate tree and `verification_tree`; receipts for only the candidate's changed tests are refused. Legacy receipts omit the new field and keep their identity. Recorded verification remains a simulation and never executes commands.

**Repetitions.** The current default stays `test_repeats = 1` (also the configuration default). The proposed default of two (to detect nondeterminism) is not adopted here: changing it would alter every existing policy identity and cost; an owner opts in per project with `test_repeats = 2`, which changes the policy identity. Classification of repeated runs is `loopn.verify.run_tests`.

Reapplication callers (`verifier.py`, `jobs.py`, `publish/commit.py`) use `RepositoryProfile.gate` for revised policy. Non-default source policies round-trip through `decode_profile`/`decode_setup` only when the corresponding trusted `SourcePolicy` is supplied; `main()` does not supply such policies, so normal daemon enrollment remains fail-closed and is not proven end to end. `m2-verifier-publication-integration` must finish and exercise the durable DB-backed worker -> repeated verification -> receipt -> offline publisher path, including the acceptance-tree binding and restart/fault cases. Required later M2 scope includes real GitHub publication with exact revision, verified publishing, no automatic merge and separate authorization; it is not optional functionality. No real GitHub writes or native execution are authorized by this policy task. The single final acceptance runner is planned in [M2_FINAL_ACCEPTANCE_PLAN.md](M2_FINAL_ACCEPTANCE_PLAN.md); it has not been run.

## 19. Change notes

Short entries added with each change (see the plan, section 6). Format: date, component, what changed and why, tool or API used, official link.

- 2026-10-25, docs: initial plan, spec, threat model, HLD, LLD, tools and decisions written. No code changed.
- 2026-10-25, docs: autonomy revision. Added milestones M4 (planner, bounded repair, safe recovery) and M5 (autonomy levels, memory, optional auto-merge), renumbered old M4 to M7 as M6 to M9. ADR-0011 to ADR-0015. No code changed.
- 2026-10-25, docs: M1.5 code-level review completed. Egress option 1 now points to PR #15's relay and bridge. M2 gains policy-driven freeze limits, `base_tree` commits and a simple CI mode. No code changed.
- 2026-10-27, M2 source freezing: explicit `SourcePolicy` bounds replace hard-coded snapshot limits, bound to repository and candidate identity (section 18.1). Offline tests only; no native change.


**Incremental publication trees.** `GitHubClient.create_commit` no longer uploads the whole frozen tree. It computes the baseline-to-frozen delta itself from `candidate.baseline` and `candidate.frozen` (not from `candidate.changed_paths`), refuses deletions, an empty delta and a candidate whose baseline/frozen policy differs from `profile.source` before any write, uploads only added or content-changed blobs, and sends `POST /git/trees` with `base_tree = candidate.baseline.tree_sha` and one entry per added or changed path. A mode-only change sends the existing blob identity and no blob upload. The returned blob identities and the returned tree must equal the frozen identities (recomputed from content) or no commit is created; `authorize()` runs before every write. Request validation (`GitHubHTTP._write_body`) now takes blob size, base64 length, request ceiling and entry count from the trusted `profile.source` instead of the legacy constants, requires a 40-hex `base_tree` when present, rejects empty incremental trees, non-blob/non-regular entries, null/deletion entries, malformed or case-duplicate paths and file/directory path collisions, applies `max_directories`/`max_directory_entries` to the requested paths, derives the tree request ceiling from `max_files` (400 bytes per row, never below 2 MiB), and keeps `safe_path` and secret rules unchanged. Native writes stay closed; the supervised publication envelope is unchanged.

**Simple exact-head CI mode.** `CIPolicy` has an explicit trusted `mode`. `CIPolicy.simple(checks)` builds the documented default for newly constructed policies: `RequiredCheck(name, app_id)` gates, evaluated on check runs of the exact published head, with no generated workflow, workflow-blob pin, checkout observer or synthetic-merge proof. The legacy positional form `CIPolicy(required_jobs)` stays `mode="strict"` and keeps its policy, profile and receipt identities byte-for-byte; strict still requires pinned workflow bytes, checkout attestation (`checkout_attested`) and synthetic-merge parents. A simple policy contributes `{"mode": "simple", "checks": [...], "max_age_seconds": ...}` to `RepositoryProfile.document`, so changing mode or checks changes the profile identity; the receipt carries `mode` (included in its identity unless strict) and `receipt_satisfies(receipt, policy)` requires the same mode and policy digest, so a simple receipt never satisfies a strict policy. `evaluate_ci` also refuses a snapshot whose mode differs from the policy. Simple evaluation requires, per gate, a check run with the configured name from the configured app on the current head; matching checks for a gate must all belong to one check suite (same-name checks from independent suites are ambiguous duplicates and reject); within that suite the highest check id is the latest rerun and must be completed/success (older successes are superseded, other apps' same-name checks are ignored, any matching check on another head rejects). A simple receipt is never checkout-attested (`CIReceipt.checkout_attested` is false). `GitHubCICollector._simple` reads `GET /commits/{head}/check-runs?filter=all` (added to the read allowlist) through the same 100-request/45-second budget and pagination completeness rules (total below the 1000 search cap, no duplicates), brackets it with the PR head/base and ref rereads, reads the check runs twice and rejects any difference. The checkout observer is never invoked in simple mode. Native execution gates and authorization are unchanged. **Policy documents.** `loopn.publish.ci.decode_ci_policy(document)` (also importable from the legacy `loopn.engineering.ci`, which only re-exports the identical objects) is the exact inverse of `CIPolicy.document` and is used by `worker_daemon.decode_profile`. Two formats are accepted: legacy strict `{"required": [RequiredJob fields incl. checkout], "max_age_seconds"}` (no `mode` key) and explicit simple `{"mode": "simple", "checks": [{"name", "app_id"}], "max_age_seconds"}`. Anything else raises `BoundaryError`: non-dict, `mode` other than `simple` (including an explicit `"strict"`), mixed `required`/`checks`, missing or unknown keys at any level, non-list gates, and any value rejected by `RequiredJob`/`RequiredCheck`/`CIPolicy` validation. A malformed simple document never falls back to strict, and the decoded policy must re-emit a document equal to the input, so policy and repository identities are preserved. Not wired yet: `installation.py` and `acceptance.py` still build strict policies; native gates are unchanged.

### PR titles (`Publisher`, `loopn/publish/commit.py`)

A new `CREATE_PR` request carries a title derived from the already redacted `public_summary` (redaction runs on the whole summary first, so a credential crossing the cut cannot survive): the first line that is nonblank after normalization; Unicode whitespace runs collapse to one space; control (Cc), format (Cf) and surrogate (Cs) characters are dropped; the result is capped at 200 code points and right-stripped. If no usable text remains the generic `Engineering task <first 12 of task id>` title is used. The title is part of the journaled request (and so of the idempotency key). Before dispatch, `publish` compares any already journaled `CREATE_PR` for the attempt, ignoring `title`; if everything else matches, the recorded title is reused, so legacy generic-title operations (confirmed or ambiguous) keep their request identity and replay or reconcile without another PR. Body markers, validation disclaimers, the publish API, the durable protocol and the closed native gate are unchanged.


### Repository-scoped leases (M2, `loopn/store/leases.py`)

Revised storage is activated explicitly (`SQLiteStore.activate_leases()`); until then every legacy API, including the global running-attempt slot, behaves unchanged. Activation validates the known schema, keeps all records, creates `m2_workers`, `m2_fences`, `m2_leases` and `m2_repository_locks`, and replaces global exclusivity with a per-repository lock. It refuses to adopt unresolved legacy state.

`claim(task, worker, repository_id=, ttl=)` runs in one transaction: it checks exact granted approval, unexpired authorization, repository identity, unchanged policy, completed dependencies and the manifest attempt budget. It then creates the attempt, lease, repository lock, the next store-assigned fence and the event. Any denial or failure rolls everything back and consumes no budget. Workers cannot supply fences; TTLs must be finite, positive and bounded. `heartbeat` and `release` require the matching ACTIVE lease, worker and fence, and the lock row at that fence. Fence counters are per repository, never reset, and survive reopen. Worker ids are unauthenticated labels, not credentials.

### Fenced run lifecycle (M2, `loopn/journal/lifecycle.py`)

A second explicit activation, `activate_lifecycle(budget_bytes)`, layers a lifecycle on revised leases and the M2 journal (`m2_lifecycle_config`, `m2_lifecycle`, `m2_reservations`, `m2_holds`, `m2_observations`). The memory budget is durable and immutable. Until activation every lease and legacy API behaves as before; once active, plain `claim` is refused so no runnable claim exists without an admission decision, and legacy fake intent, observation and finish APIs refuse lifecycle attempts.

- **Admission.** `LeaseLifecycle.admit` takes a `MemoryObservation` (or an injected observer) and the existing pure `loopn.sandbox.admission.decide`. Inside one transaction it sums ACTIVE reservations, refuses a request that would exceed the budget, charges outstanding reservations against the live observation, and only then claims the lease, journals a simulated (mock-only) `m2_runs` row, writes the lifecycle row and the durable reservation. Deferral, an invalid observation, or any later failure writes nothing. Native admission has no path here.
- **Fencing.** `LeaseStore.authorize_lease` runs inside the mutating transaction of every worker mutation (stage `advance`, verdict `record(lease=)`, publication `begin_dispatch(lease=)`, `heartbeat`, `release`). It requires the exact ACTIVE lease, worker and store-assigned fence with the repository lock, a RUNNING attempt of the current generation, an ACTIVE task, an unexpired lease inside the approved deadline, intact phase/policy authority and no hold. Leased attempts reject the legacy credential-less entry points. A due lease is first failed-stopped durably (`expire_leases`), because a rejected transaction cannot persist its own expiry.
- **Stages and events.** Stages move forward only (`RESERVED, PREPARING, EXECUTING, VERIFYING, PUBLISHING`); the stage, the lifecycle version (at most 32) and the bounded ASCII event commit together.
- **Deadlines.** The approved deadline is `min(phase authorized_until, attempt start + runtime_seconds)`. A lifecycle claim caps the initial lease, and heartbeat never extends beyond it. Legacy leases keep their phase-authority cap only.
- **Fail-stop.** Expiry, cancellation (`Controller.cancel`) and controller restart interrupt the attempt, block the task (`BLOCKED_RECONCILIATION`; a cancelled task stays `STOPPING`), turn INTENT operations UNKNOWN and HOLD their outbox rows (never dispatched again) and create an `m2_holds` row. The lease, repository lock and reservation are retained; approval is never revived.
- **Reconciliation.** `observe_quiescence` accepts only source `mock` with the matching fence on a simulated run; anything else is recorded as not accepted. `record_observation` (owner principal, verified only) confirms an UNKNOWN operation or marks a provably never-dispatched one NOT_SENT; it changes no task, attempt, hold or approval. `resolve` (owner principal) frees the lock and reservation only with quiescence, every operation CONFIRMED/NOT_SENT and no open owned work, and refuses non-simulated runs, so no synthetic observation authorizes native cleanup.
