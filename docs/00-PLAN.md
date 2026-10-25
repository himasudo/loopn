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
- PRs #2 to #18 are open. They form one stack: #2 targets `main`, and each later PR targets the branch of the one before it. #18 is a draft. Their titles cover source freezing, exact CI binding, a publication journal, a verifier and publisher, owned containment, a restricted model relay, and Ubuntu setup and recovery ("Scope A"). Titles were read through the GitHub API. The code was not reviewed.
- From an earlier review session on 2026-10-20, not re-verified here: no real task has completed through the system, 8 tests failed because of a missing fixture, and an earlier installer run left partial system-level changes (users, groups, systemd units, directories) on the owner's laptop.

## 2. What changed from the original design

| Topic | Original | Now |
| --- | --- | --- |
| Agent | Codex only | Agent-neutral. Codex CLI, Claude Code CLI, API-key providers, and a mock adapter |
| Supervisor | Planner-centric | Deterministic controller. A model is called only for planning or judgement |
| Audit | Extensive retained evidence | One compact run journal. GitHub keeps GitHub-native evidence. See [ADR-0004](06-DECISIONS.md) |
| Scheduling | One global active task | One active task per repository, N workers (M6). Routing per task |
| Usage | Subscription only | Subscription CLIs by default, API-key adapters with budgets (M4) |
| Observability | None | Event schema from M2. OpenTelemetry and Prometheus exports (M5), off by default |
| Scale | Single laptop | Single laptop by default, Postgres plus worker pool as an option (M6) |
| Docs | Notes per milestone | Spec, HLD, LLD, tools reference and decisions, updated in the same change as code ([ADR-0010](06-DECISIONS.md)) |

Unchanged: human approval of an exact manifest hash, human merge in GitHub, fail-closed recovery, no automatic retry beyond the approved limit, verification outside the agent's control.

## 3. Milestones

Size is relative effort (S, M, L, XL). There are no dates. Each milestone ends when its acceptance criteria pass and its docs are updated.

| # | Milestone | Size | Done when |
| --- | --- | --- | --- |
| M0 | Docs, threat model, spikes S1 to S6 answered | M | These docs reviewed. Each spike has a recorded result |
| M1 | Durable SQLite controller | done | **Implemented** |
| M1.5 | Review of the open M2 PR chain | S | Each PR has a keep, port, rewrite or drop decision |
| M2 | Thin end-to-end slice | XL | One task goes from approval to merged PR through one real adapter and through the mock adapter |
| M3 | Routing, second adapter, adapter state, checkpoints | L | Tasks route across two adapters and survive quota or login expiry |
| M4 | API-key adapters with budgets | M | A run reports spend and stops at the cap |
| M5 | Observability exports | M | Dashboard shows runs, failures, latency and cost |
| M6 | Scale-out | XL | N workers drain a queue with no duplicate PRs after crashes |
| M7 | Mobile UI, hidden tests, hardening | L | Remaining spec items closed |

Order is fixed up to M3. M4 and M5 can swap. M6 needs the store interface and leases from M2, which is why those are required from the start.

### M0. Docs and spikes

Deliverables: these documents, plus a written result for each spike in section 4.
Acceptance: every requirement in [01-SPEC.md](01-SPEC.md) has an ID, an acceptance criterion and a milestone. Every tool in [05-TOOLS.md](05-TOOLS.md) has an official link and a verified flag.

### M1.5. Review of the open PR chain

For each of #2 to #18, read the diff and record a decision: keep as is, port into the new module layout, rewrite, or drop. Record it in a table in this file. Hypotheses from titles only (not verified):

| PR titles | Likely maps to | Hypothesis |
| --- | --- | --- |
| #2 source freezing, #3 exact CI, #4 publication journal, #5 CI metadata | `verify/`, `publish/` | Port after review |
| #6 to #9 diagnostics, startup preflight | `adapters/codex_cli.py` | Port parts. Diagnostics were Codex-specific |
| #10 runtime bundles | `sandbox/` | Review against the bubblewrap design |
| #11 to #13 owned jobs, worker handoff | `scheduler/`, `publish/` | Review against the lease design |
| #14 owned native containment | `sandbox/` | Review against [ADR-0005](06-DECISIONS.md) and spike S1 |
| #15 restricted model relay | `sandbox/egress.py` | May already solve the egress allowlist (spike S1) |
| #16 to #18 supervised preparation, Scope A setup and recovery | installer | Likely drop. The simplified design avoids system-level installation |

Nothing is deleted. Dropped branches stay in Git history. Existing partial installation state on the laptop is not touched by this work. Migrating or removing it is a separate task.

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
- Escape tests pass: reading another adapter's credential directory, reaching a non-allowlisted host, writing a protected path, forking without limit.

### M3. Routing, second adapter, adapter state, checkpoints

Deliverables: Claude Code and Codex adapters both working. Rule-based router from `loopn.toml`. Adapter state machine (`ok`, `auth_expired`, `quota_exhausted`, `unavailable`). Resume at a Git checkpoint with a fresh run. Structured checkpoints with revision ids. Full run journal.
Acceptance: a quota or login failure on one adapter pauses that adapter, routes eligible tasks to the other, and never retries the failed task beyond its approved attempts.

### M4. API-key adapters with budgets

Deliverables: adapters that drive an agent CLI against any Anthropic-compatible or OpenAI-compatible endpoint through configuration. Token and cost tracking per run. Budgets per task and per day.
Acceptance: a run reports its spend. A run that reaches its cap is stopped and recorded as `budget_exceeded`.
Default: no API-key adapter is enabled unless configured (SPEC CST-01).

### M5. Observability exports

Deliverables: stable event schema with a version field, an OTLP exporter (spans and metrics), a Prometheus `/metrics` endpoint, a sample Grafana dashboard in a compose profile.
Acceptance: dashboard shows runs, failures, latency and cost from a mock-adapter load run. Exporters are off by default and read only from the journal.

### M6. Scale-out

Deliverables: Postgres store implementation, worker processes with leases and heartbeats, per-repository locks, resource-aware admission, leader election for the control plane.
Acceptance: with the mock adapter, N workers drain a task queue of M tasks across several repositories with no duplicate PRs, including when workers are killed at random. Proposed targets are N = 10 and M = 500. Adjust after the first measurement, and record the measured numbers in the README.

### M7. Mobile UI, hidden tests, hardening

Deliverables: authenticated mobile-first UI over Tailscale, hidden-test support in the verifier, optional coverage-of-changed-lines check, remaining threat-model items.
Acceptance: all SPEC requirements are verified or explicitly deferred with a recorded reason.

## 4. Spikes

Each spike is a time-boxed experiment. Record the question, the method, the result and the decision in [06-DECISIONS.md](06-DECISIONS.md).

| ID | Question | Needed by | Why it is open |
| --- | --- | --- | --- |
| S1 | How does the sandbox reach the model provider and nothing else? Options: Loopn-run allowlisting proxy over a Unix socket, a network namespace with firewall rules, or the existing relay from PR #15 | M2 | Network isolation and provider access conflict. The design depends on the answer |
| S2 | What does each CLI emit on auth failure, quota exhaustion, timeout and crash? | M2 (Codex), M3 (Claude Code) | Claude Code documents error categories in its stream. Codex's error taxonomy was not found in the docs read |
| S3 | Can subscription quota state be observed through a supported interface? | M3 | If not, the scheduler uses only observed failures |
| S4 | Do unprivileged user namespaces work for bubblewrap on the target Ubuntu version, and what profile is needed? | M2 | Distribution policy may restrict them. Not verified |
| S5 | Which GitHub credential can read check runs with least privilege? | M2 | The GitHub page read for this plan lists calling the Checks API as unsupported for fine-grained personal tokens. A GitHub App or a classic token may be needed |
| S6 | What are the current provider terms for each adapter's authentication mode? | M3 | See SPEC section 8, open questions OQ-1 |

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

- Multi-tenant hosting, shared subscription credentials or any pooling of subscription logins (SEC-10).
- A custom MCP server that exposes the controller to agents ([ADR-0006](06-DECISIONS.md)).
- Vector search or RAG, until a retrieval problem is observed ([ADR-0006](06-DECISIONS.md)).
- Automatic merge.
- A recursive or self-modifying harness. The run journal is designed so a later project can read it.
