# Loopn plan

Last updated: 2026-10-25. Type: plan. Related: [spec](01-SPEC.md), [HLD](03-HLD.md), [LLD](04-LLD.md), [decisions](06-DECISIONS.md).

Status words used in all docs:

| Word | Meaning |
| --- | --- |
| **Implemented** | In `main` and covered by tests |
| **Open PR** | Written, in an unmerged pull request, not reviewed for this plan |
| **Designed** | Specified in these docs, no code |
| **Spike** | Open question that needs a time-boxed experiment before design is final |

## 1. Where things stand (checked 2026-10-25)

- `main` contains milestone M1 only (PR #1, merged): `loopn/store.py` (523 lines, one `Controller` class over SQLite) and `tests/test_store.py`. [docs/M1.md](M1.md) records 40 tests passing on 2026-10-17. They were not re-run for this plan.
- PRs #2 to #18 are open (about 32,000 added lines). They form one stack: #2 targets `main`, and each later PR targets the branch of the one before it. #18 is a draft. Their titles cover source freezing, exact CI binding, a publication journal, a verifier and publisher, owned containment, a restricted model relay, and Ubuntu setup and recovery ("Scope A"). Titles were read through the GitHub API. The code was not reviewed.
- Re-checked on 2026-10-25 from the PR contents ([07-M1.5-REVIEW.md](07-M1.5-REVIEW.md)): no real isolated Codex task has completed (the repository's own gates A to D are open and native execution is closed); 9 tests at the head of #18 fail because they need an external archive that is not in the repository (the earlier review recorded 8); the Scope A installation stopped with a custody error and its original receipt is recorded as PARTIAL. System-level changes on the laptop were not inspected here.

## 2. What changed from the original design

| Topic | Original | Now |
| --- | --- | --- |
| Agent | Codex only | Agent-neutral. Codex CLI, Claude Code CLI, API-key providers, and a mock adapter |
| Supervisor | Planner-centric | Deterministic controller. A model is called only for planning or judgement |
| Audit | Extensive retained evidence | One compact run journal. GitHub keeps GitHub-native evidence. See [ADR-0004](06-DECISIONS.md) |
| Scheduling | One global active task | One active task per repository, N workers (M8). Routing per task |
| Usage | Subscription only | Subscription CLIs by default, API-key adapters with budgets (M6) |
| Observability | None | Event schema from M2. OpenTelemetry and Prometheus exports (M7), off by default |
| Scale | Single laptop | Single laptop by default, Postgres plus worker pool as an option (M8) |
| Autonomy | Owner supplies every task and merges every PR | Planner proposes roadmaps, bounded repair, automatic safe recovery, autonomy levels, optional auto-merge (M4, M5) |
| Docs | Notes per milestone | Spec, HLD, LLD, tools reference and decisions, updated in the same change as code ([ADR-0010](06-DECISIONS.md)) |

Unchanged: human approval of an exact manifest hash (including generated plans), no automatic retry beyond the approved limit, verification outside the agent's control. Changed to defaults with optional relaxation: human merge in GitHub (auto-merge is an optional policy, off by default) and fail-closed recovery (automatic only where LLD section 16.2 marks it safe, off by default).

## 3. Milestones

Size is relative effort (S, M, L, XL). There are no dates. Each milestone ends when its acceptance criteria pass and its docs are updated.

| # | Milestone | Size | Done when |
| --- | --- | --- | --- |
| M0 | Docs, threat model, spikes S1 to S6 answered | M | These docs reviewed. Each spike has a recorded result |
| M1 | Durable SQLite controller | done | **Implemented** |
| M1.5 | Review of the open M2 PR chain | S | Each PR has a keep, port, rewrite or drop decision |
| M2 | Thin end-to-end slice | XL | One task goes from approval to merged PR through one real adapter and through the mock adapter |
| M3 | Routing, second adapter, adapter state, checkpoints | L | Tasks route across two adapters and survive quota or login expiry |
| M4 | Autonomy core: goal-to-roadmap planning, bounded repair, automatic safe recovery | L | A goal produces an approved roadmap. A failing test triggers bounded repair. A crash before any external effect resumes without owner action |
| M5 | Autonomy policy and memory-informed routing, optional auto-merge | M | Per-project autonomy levels are enforced. Routing uses journal statistics. Auto-merge works for pre-authorized task kinds and is off by default |
| M6 | API-key adapters with budgets | M | A run reports spend and stops at the cap |
| M7 | Observability exports | M | Dashboard shows runs, failures, latency and cost |
| M8 | Scale-out | XL | N workers drain a queue with no duplicate PRs after crashes |
| M9 | Mobile UI, hidden tests, hardening | L | Remaining spec items closed |

Order is fixed up to M5. M6 and M7 can swap. M4 and M5 come before the infrastructure milestones because they reduce how often the owner must intervene (ADR-0015). M8 needs the store interface and leases from M2, which is why those are required from the start.

### M0. Docs and spikes

Deliverables: these documents, plus a written result for each spike in section 4, produced by one consolidated harness that runs on the environments in section 4.1 and writes one report that names the environment for each result.
Acceptance: every requirement in [01-SPEC.md](01-SPEC.md) has an ID, an acceptance criterion and a milestone. Every tool in [05-TOOLS.md](05-TOOLS.md) has an official link and a verified flag.

### M1.5. Review of the open PR chain

Status: **review done 2026-10-25**, decisions await the owner. Full report: [07-M1.5-REVIEW.md](07-M1.5-REVIEW.md). It rests on PR descriptions, module structure, sampled code and a test run of every PR, not on a line-by-line read (the report lists the limits).

Recommendation summary (keep, port, rewrite, park, drop):

| PRs | Recommendation |
| --- | --- |
| #2 source freezing and gates, #3 exact CI, #4 publication journal, #5 CI collector | Port into `verify/` and `publish/`. Drop the history import in #5 |
| #7 diagnostic rejection, #9 diagnostic classification | Keep and port into `adapters/codex_cli` |
| #13 verifier and pipeline | Port behind a sandbox backend interface |
| #14 containment | Port the cgroup custody and launcher ideas. Park the daemon, units and policy compiler |
| #10 runtime bundles, #11 owned Podman jobs | Rewrite (reduced) or park, depending on the sandbox decision |
| #12 worker transport | Park for M8. Port the source read-back check |
| #6 gap probes, #8 startup preflight | Park. Their recorded results are evidence for S4 and S7 |
| #15 model relay | Keep as an unactivated fallback for S1 and S7 |
| #16 supervisor and acceptance driver, #17 and #18 Scope A installer and recovery | Drop from the product and freeze. Keep the documents as evidence. Do not touch the laptop state |

Open decision: sandbox mechanism (bubblewrap in the controller tree, rootless Podman with a separate worker, or a hybrid behind an interface), [ADR-0017](06-DECISIONS.md). Nothing is deleted. Dropped branches stay in Git history.

### M2. Thin end-to-end slice

Goal: prove the whole pipeline once, small.

Deliverables:
1. Module layout from [LLD section 1](04-LLD.md). `store.py` is split without changing behaviour. The 40 existing tests keep passing.
2. Store interface with the SQLite implementation ([ADR-0003](06-DECISIONS.md)).
3. Adapter interface plus the mock adapter and one real CLI adapter.
4. Sandbox: workspace builder, bubblewrap launch, cgroup limits, egress rule from spike S1.
5. Verifier: scope check, clean checkout, secret scan, test run, verdict record.
6. Publisher: supervisor-authored commit, push, PR, exact-head CI check, merge observation.
7. Run journal and the event schema ([LLD section 9](04-LLD.md)).
8. Lease-based task claiming, even with one worker.
9. Crash matrix test and sandbox escape tests.

Acceptance criteria:
- Integration test on the mock adapter: approval to merged PR against a local bare Git remote and a fake GitHub server. Runs in CI.
- Real run: one task through one real adapter on a throwaway public GitHub repository. A PR is opened, the required check is observed on the exact head SHA, the owner merges, the task becomes COMPLETED.
- SIGKILL at every pipeline stage leaves no duplicate push or PR (SPEC REL-01).
- Escape tests pass: reading the adapter's own credential file through each tool path (shell, file tools, subprocess), reading another adapter's credential directory, reaching a non-allowlisted host, writing a protected path, forking without limit.

### M3. Routing, second adapter, adapter state, checkpoints

Deliverables: Claude Code and Codex adapters both working. Rule-based router from `loopn.toml`. Adapter state machine (`ok`, `auth_expired`, `quota_exhausted`, `unavailable`). Resume at a Git checkpoint with a fresh run. Structured checkpoints with revision ids. Full run journal.
Acceptance: a quota or login failure on one adapter pauses that adapter, routes eligible tasks to the other, and never retries the failed task beyond its approved attempts.

### M4. Autonomy core

Deliverables:
1. **Planner.** An agent run in a read-only workspace that investigates the repository for an owner-supplied goal and outputs a draft manifest: tasks, dependencies, acceptance text, risk class per task. The existing manifest validator checks the output. The owner approves it like any manifest (ADR-0011, [LLD section 15](04-LLD.md)).
2. **Bounded repair.** When verification fails with a fixable reason (failed tests, advisory findings above threshold), the task gets another attempt that receives the verifier's observed failure as feedback. Attempts stay within `max_attempts`. After the last attempt the task is BLOCKED and the owner is told why (ADR-0012, [LLD section 16](04-LLD.md)).
3. **Automatic safe recovery.** After a restart, tasks whose attempt stopped before any external effect and whose operations are all CONFIRMED resume from the recorded stage or start a new attempt without owner action. Tasks with an UNKNOWN operation stay blocked until the reconciler confirms GitHub state ([LLD section 16](04-LLD.md)).
4. Hard gates versus advisory findings in the verifier ([LLD section 6](04-LLD.md)).
5. Repair of red CI by adding a commit to the task's PR branch, without a new branch or PR ([LLD section 16.3](04-LLD.md)).

Acceptance (end to end): give Loopn a small three-task project with the mock agent, approve the generated plan once, inject a repairable test failure and a controller crash, and show it reaching reviewable PRs with no further owner action. Component acceptance: from a goal and a mock agent, the planner produces a roadmap that passes validation; a mock `flaky_fix` scenario fails once and passes on the repair attempt; SIGKILL before publication resumes without owner action; SIGKILL after an unconfirmed push still blocks and reconciles. REL-04 is amended accordingly (see SPEC).

### M5. Autonomy policy and memory-informed routing

Deliverables:
1. **Autonomy levels** per project, enforced by the supervisor ([LLD section 17](04-LLD.md)): which actions may proceed without the owner (plan approval window, repair, recovery, merge) and which cannot.
2. **Routing from journal statistics:** success rate and duration by adapter, task kind and verification-failure type, used by the router after the static rules ([LLD section 8](04-LLD.md)).
3. **Project memory:** short revision-aware records of decisions and findings, linked to source commits and tasks, assembled into a bounded context package for a task ([LLD section 18](04-LLD.md)). No vector store.
4. **Optional auto-merge** with a separate merge credential, per project and task kind, off by default ([ADR-0014](06-DECISIONS.md)).

Acceptance: a project at the lowest level asks the owner for every gate; a project with auto-merge enabled merges a pre-authorized docs-only task after required checks and leaves a code task awaiting the owner; routing changes its choice after the journal shows an adapter failing a task kind; a context package contains only stored records with source links and stays under its size cap.

### M6. API-key adapters with budgets

Deliverables: adapters that drive an agent CLI against any Anthropic-compatible or OpenAI-compatible endpoint through configuration. Token and cost tracking per run. Budgets per task and per day.
Acceptance: a run reports its spend. A run that reaches its cap is stopped and recorded as `budget_exceeded`.
Default: no API-key adapter is enabled unless configured (SPEC CST-01).

### M7. Observability exports

Deliverables: stable event schema with a version field, an OTLP exporter (spans and metrics), a Prometheus `/metrics` endpoint, a sample Grafana dashboard in a compose profile.
Acceptance: dashboard shows runs, failures, latency and cost from a mock-adapter load run. Exporters are off by default and read only from the journal.

### M8. Scale-out

Deliverables: Postgres store implementation, worker processes with leases and heartbeats, per-repository locks, resource-aware admission, leader election for the control plane.
Acceptance: with the mock adapter, N workers drain a task queue of M tasks across several repositories with no duplicate PRs, including when workers are killed at random. Proposed targets are N = 10 and M = 500. Adjust after the first measurement, and record the measured numbers in the README.

### M9. Mobile UI, hidden tests, hardening

Deliverables: authenticated mobile-first UI over Tailscale, hidden-test support in the verifier, optional coverage-of-changed-lines check, remaining threat-model items.
Acceptance: all SPEC requirements are verified or explicitly deferred with a recorded reason.

## 4. Spikes

Each spike is a time-boxed experiment. Record the question, the method, the result and the decision in [06-DECISIONS.md](06-DECISIONS.md).

| ID | Question | Needed by | Why it is open |
| --- | --- | --- | --- |
| S1 | How does the sandbox reach the model provider and nothing else? Options: Loopn-run allowlisting proxy over a Unix socket, a network namespace with firewall rules, or the existing relay from PR #15 | M2 | Network isolation and provider access conflict. The design depends on the answer |
| S2 | What does each CLI emit on auth failure, quota exhaustion, timeout and crash? | M2 (Codex), M3 (Claude Code) | Claude Code documents error categories in its stream. Codex's error taxonomy was not found in the docs read |
| S3 | Can subscription quota state be observed through a supported interface? Both CLIs reportedly have a `/status` command that shows usage (not verified here). Whether Loopn can get reliable machine-readable quota without scraping or touching the login is open | M3 | If not, the scheduler uses only observed failures and conservative backoff |
| S4 | Do unprivileged user namespaces work for bubblewrap on the target Ubuntu version, and what profile is needed? | M2 | Distribution policy may restrict them. Not verified |
| S5 | Which GitHub credential can read check runs and open PRs with least privilege, and what does merging require? Partly answered from the endpoint pages on 2026-10-25: listing check runs accepts fine-grained personal tokens with Checks (read) and GitHub App tokens; creating a PR needs Pull requests (write). The merge endpoint's requirements and its expected-head guard were not read (OQ-9). A reviewer reports Contents (write) for merging, not verified here | M2 (checks), M5 (merge) | If merging needs the same permission as pushing, the push token can also merge, so the owner's repository rules, not token scope, are what prevent an unwanted merge (SEC-08) |
| S6 | What are the current provider terms for each adapter's authentication mode? | M3 | See SPEC section 8, open questions OQ-1 |
| S7 | Do the CLIs' own credential-deny controls (Claude Code `sandbox.credentials` and permission rules, Codex filesystem `deny` rules) block the shell, built-in file tools, hooks, MCP and subprocesses from reading the CLI's login, while the CLI still authenticates, when run inside Loopn's bubblewrap sandbox? | M2 | Documentation says the Claude sandbox covers shell commands only and warns about nested user namespaces. Codex documentation does not mention its auth file. Needs a test per CLI version |

## 4.1 Engineering and validation environments

These are the owner's current engineering infrastructure. They are not limits on what Loopn supports: local SQLite, PostgreSQL server and multi-worker deployments all remain product targets. Facts below come from the owner's account; none was checked from this workspace, which has no access to the VMs or the laptop.

| Environment | Role | Rules |
| --- | --- | --- |
| Owner's Ubuntu laptop | Daily machine. Holds the protected partial Scope A installation, its receipt and staged resources | Do not modify. No installer retry, system configuration change, artifact removal or privileged operation without separate approval |
| `loopn-ubuntu-dev` (KVM/libvirt guest) | Implementation, debugging, experiments, rehearsals | Holds retained Phase 2 fixtures, OCI artifacts and worker storage under `/var/lib/loopn-dev-a`. An earlier run stopped at `DEV_POOL_RETENTION_LIMIT`, a configured 1 GiB fixture allowance (not a full disk). Do not delete existing evidence to make room |
| `loopn-ubuntu-test` (KVM/libvirt guest) | Independent integration, containment, security and recovery validation | Ubuntu Server 24.04 with cgroup v2, rootless Podman, crun, subordinate ID helpers and AppArmor. Bubblewrap was also explored. Keep separate from development. Need not run continuously |

Rules for experiments (spikes S1, S2, S4, S7 and later acceptance):
1. Do not start, reset, delete or reconfigure either VM without the owner's approval.
2. Use synthetic credentials for negative security tests. Never print, copy or export real login material.
3. Record the environment that produced each result (laptop, dev VM, test VM, cloud workspace, CI) with the OS and CLI versions.
4. A passing VM experiment is not proof that a deployment is secure or production-ready.
5. Prefer one consolidated harness that runs related checks and writes one reviewable report, not repeated manual commands. It is an M0 deliverable for the spikes.
6. For S1, S4 and S7, evaluate the existing containment mechanisms (Podman and the PR stack's probes) against the bubblewrap design on these VMs before choosing (ADR-0017).

Environment assumptions to verify before relying on them: the dev VM's current address and state, whether the test VM still matches the described configuration, the effect of Ubuntu 24.04's AppArmor policy on unprivileged user namespaces for bubblewrap (S4; I believe 24.04 restricts them by default, which I have not verified), and whether the 1 GiB retention allowance applies to new tests.

## 5. Demonstration plan (free or cheap)

| Claim | How it is shown | Cost |
| --- | --- | --- |
| Pipeline works end to end | Recorded run of one real task on a throwaway public repository | Existing subscription |
| Scheduler, leases, no duplicates at scale | Mock adapter with scripted latencies and failures, N workers, kill tests | Free, runs in CI |
| API-key adapters and budgets | A free-tier or low-cost endpoint on a public demo repository only | Free to about $10 |
| Observability | Prometheus and Grafana in a compose profile fed by the mock load run | Free |
| Failure handling | Mock scenarios: quota, login expiry, scope violation, test gaming, crash | Free |

Rules for demos:
- Public demo repositories only. Many free tiers use prompts for training.
- State the measured numbers and the date they were measured. Free-tier limits change without notice.
- Scale claims come from the mock adapter results, not from real model runs.

## 6. Documentation workflow

Rule ([ADR-0010](06-DECISIONS.md)): a change that alters behaviour updates the matching doc page in the same change.

Per task, the agent that did the work ends with a summary of at most five lines: what changed, why, which tool or API it uses, and the official link. The summary goes into the component's section of [04-LLD.md](04-LLD.md) under "Change notes", and into [06-DECISIONS.md](06-DECISIONS.md) when a real choice was made.

Mechanical check (M2): CI fails when files under `loopn/` change and nothing under `docs/` does. A stricter mapping from source module to doc section can follow.

## 7. Explicitly not planned

- Auto-merge enabled by default. It is an optional policy (ADR-0014).
- Multi-tenant hosting, shared subscription credentials or any pooling of subscription logins (SEC-10).
- A custom MCP server that exposes the controller to agents ([ADR-0006](06-DECISIONS.md)).
- Vector search or RAG, until a retrieval problem is observed ([ADR-0006](06-DECISIONS.md)).
- A recursive or self-modifying harness. The run journal is designed so a later project can read it.
