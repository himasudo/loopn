# Loopn decision log

Last updated: 2026-10-25. Type: decisions. Related: [plan](00-PLAN.md), [HLD](03-HLD.md), [LLD](04-LLD.md), [tools](05-TOOLS.md).

One log for all decisions. Each entry: context, decision, alternatives considered, consequences, status. New entries go at the end. A decision that changes gets a new entry that supersedes the old one; the old one stays.

Status values: **Accepted**, **Proposed** (needs a spike or review), **Superseded by ADR-NNNN**.

| ADR | Title | Status |
| --- | --- | --- |
| 0001 | Deterministic supervisor, models only for judgement | Accepted |
| 0002 | Agent CLIs as adapters, with an auth-mode policy | Accepted |
| 0003 | SQLite by default behind a store interface | Accepted |
| 0004 | Compact run journal instead of an audit archive | Accepted |
| 0005 | Isolation and verification are performed outside the agent | Accepted (egress design Proposed, S1) |
| 0006 | No RAG and no MCP server in the first milestones | Accepted |
| 0007 | Observability exports are optional and read the journal | Accepted |
| 0008 | Mock adapter is part of the product | Accepted |
| 0009 | Rule-based per-task routing | Accepted |
| 0010 | Docs change in the same change as code | Accepted |
| 0011 | Planner generates draft roadmaps. The owner approves them | Accepted |
| 0012 | Bounded repair and automatic safe recovery | Accepted |
| 0013 | Memory-informed routing from the journal, no vector store | Accepted |
| 0014 | Autonomy levels and optional auto-merge with a separate credential | Accepted |
| 0015 | Autonomy milestones come before infrastructure milestones | Accepted |
| 0016 | Protect the adapter's own login with the CLIs' deny-read controls, verified by canary tests | Proposed (spike S7) |
| 0017 | Sandbox mechanism: bubblewrap, rootless Podman with a separate worker, or a hybrid | Proposed (owner decision, spikes S1, S4, S7) |

## ADR-0001. Deterministic supervisor, models only for judgement

- **Context.** The original design had a planner-centric supervisor. Scheduling, state changes and recovery must be reproducible and testable, and a model call there would add cost, variance and an injection path into the control logic.
- **Decision.** The controller, scheduler, reconciler, verifier and publisher are ordinary code. A model is used only inside an agent run, or later for optional planning or judgement outside the control path.
- **Alternatives.** An LLM supervisor that decides what to run next (rejected: not testable, not fail-closed). A hybrid with LLM routing (deferred; the journal makes it possible later).
- **Consequences.** Behaviour is covered by unit and crash tests. Task decomposition comes from the owner or from the planner (ADR-0011), which produces a manifest the owner approves.

## ADR-0002. Agent CLIs as adapters, with an auth-mode policy

- **Context.** The owner has ChatGPT Plus and Claude Pro. Both vendors ship CLIs that run non-interactively. Using the CLIs as they are avoids rebuilding the agent loop and keeps Loopn from handling subscription tokens.
- **Decision.** Each agent is an adapter that launches an unmodified CLI in the sandbox. Each adapter declares `auth = subscription | api_key`, `egress` hosts and `data_class`. Loopn never reads, copies, refreshes or shares subscription tokens (SEC-10). Each login lives in its own home directory visible only to that adapter.
- **Alternatives.** Calling provider APIs directly with a custom agent loop (more work, no subscription use). Pooling several logins (rejected: terms risk, SEC-10). Hosting for other people (not planned).
- **Consequences.** Error handling depends on what each CLI prints (spike S2). Terms for programmatic use of a plan login are tracked in SPEC OQ-1 and spike S6 and can change. API-key adapters use the same CLIs with different environment settings, so one code path covers subscriptions, keys and compatible endpoints.

## ADR-0003. SQLite by default behind a store interface

- **Context.** M1 uses SQLite with a single writer, WAL and full sync. It is simple and enough for one machine. Scale-out needs concurrent workers.
- **Decision.** All persistence goes through a `Store` protocol. SQLite is the default implementation. Postgres is added in M8 behind the same protocol and the same contract tests.
- **Alternatives.** Postgres from the start (heavier for a laptop deployment). A queue system plus a database (more moving parts than needed).
- **Consequences.** M2 includes the split of `store.py`. SQL that only works in one engine stays inside its implementation. The per-repository exclusivity moves from a unique partial index on attempts to a `repo_locks` table that works in both.

## ADR-0004. Compact run journal instead of an audit archive

- **Context.** An earlier design retained extensive evidence. It costs disk space and its use case was unclear. GitHub already records pushes, PRs, review, CI results and merges.
- **Decision.** Keep one journal: events, runs (usage and termination), verdicts and publications. Keep transcripts only for failed runs, redacted and size-capped. Do not archive full agent sessions. Use GitHub for GitHub-native evidence.
- **Alternatives.** Full retention (cost, privacy). No journal (no recovery data, no routing statistics, no exports).
- **Consequences.** The journal is the input for recovery, routing and observability. Its event schema is versioned (LLD 9). Investigating a past success relies on the PR and CI history in GitHub.

## ADR-0005. Isolation and verification are performed outside the agent

- **Context.** The agent is untrusted. It can edit tests, claim success, or try to read credentials.
- **Decision.**
  1. The agent runs in an unprivileged sandbox built from bubblewrap, cgroup v2 limits and an egress allowlist. No container daemon.
  2. The agent holds no GitHub credential. Loopn alone pushes and opens PRs.
  3. Loopn reads the workspace as data, never trusts its `.git`, and recomputes the change set against the base tree.
  4. Tests run in a separate sandbox from the base test configuration, repeated, and the verdict is bound to base, tree, command and policy.
  5. Loopn creates the commit. Agent commits and messages are discarded. No attribution trailers are added.
- **Alternatives.** Docker or a similar engine (daemon and socket exposure). VMs (heavier, slower start). Trusting the agent's own sandbox only (single layer, vendor-controlled).
- **Consequences.** Needs unprivileged user namespaces and cgroup delegation on the host (spike S4). Egress control is open (spike S1). The verifier reduces the ways to game tests but does not prove correctness, so the owner still reviews the PR.

## ADR-0006. No RAG and no MCP server in the first milestones

- **Context.** The agent CLIs already read, search and edit the repository. Retrieval infrastructure adds cost and an extra data path.
- **Decision.** No vector store, no retrieval layer, and no MCP server that exposes Loopn to agents. Revisit only when a concrete retrieval failure is observed in journal data (for example agents repeatedly missing relevant files in a large repository).
- **Alternatives.** Add RAG early for context (unproven benefit). Expose task and checkpoint tools through MCP (gives agents a channel into the control plane).
- **Consequences.** Checkpoints are plain structured text passed in the prompt. Project-specific MCP configuration inside repositories is treated as untrusted (LLD 4.4).

## ADR-0007. Observability exports are optional and read the journal

- **Context.** Serving other users and bigger systems requires metrics and traces. A laptop deployment does not.
- **Decision.** Exporters (OTLP, Prometheus) are separate modules that read the journal. Off by default. Events carry stable names, a schema version and trace ids from M2 so M7 adds no instrumentation inside the control path. Label values come from small fixed sets.
- **Alternatives.** Instrument code directly (couples control path to exporters). Skip until needed (rejected by the owner: it must be in the plan).
- **Consequences.** M7 is mostly an exporter and a dashboard. Cost and token data come from runs.

## ADR-0008. Mock adapter is part of the product

- **Context.** Scale, failure handling and observability must be demonstrable without spending model quota.
- **Decision.** A deterministic mock adapter with named scenarios (LLD 12) ships from M2. It drives integration tests, failure demos and the M8 load test.
- **Alternatives.** Test only against real agents (costly, non-deterministic).
- **Consequences.** Scale claims come from mock runs and are labelled as such. Real-agent results are shown separately.

## ADR-0009. Rule-based per-task routing

- **Context.** The owner wants different agents for different tasks and handling of expired logins and exhausted quotas.
- **Decision.** Routing rules in `loopn.toml` match on task kind and labels and list adapters in order. Adapter health (`ok`, `auth_expired`, `quota_exhausted`, `unavailable`) filters the list. A login or quota failure does not consume a task attempt.
- **Alternatives.** Learned or LLM routing (needs data, hard to test). One global adapter (no fallback).
- **Consequences.** Routing is explainable from config and journal. Statistics-based routing can be added later using the journal.

## ADR-0010. Docs change in the same change as code

- **Context.** Fast agent-written code left the owner without an understanding of architecture and tools.
- **Decision.** A change that alters behaviour updates the matching doc section in the same change. Each task ends with a summary of at most five lines (what, why, tool or API, official link) that goes into LLD "Change notes" and into this log when a choice was made. CI flags changes under `loopn/` with no change under `docs/` (M2).
- **Alternatives.** Docs after the fact (go stale). Quizzes and generated docs (rejected by the owner as impractical).
- **Consequences.** The check is coarse; it does not prove the doc is right. Review of doc diffs stays with the owner.

## ADR-0011. Planner generates draft roadmaps. The owner approves them

- **Context.** Requiring the owner to write every task keeps Loopn from making sustained progress on a goal. A review of the first design (2026-10-25) identified this as the largest autonomy gap.
- **Decision.** A planner run (an agent in a read-only workspace) turns a goal into a draft manifest with dependencies and risk labels. Loopn validates it, bounds it by policy ceilings, and submits it through the normal approval path. Only the owner approves. No setting lets a plan approve itself.
- **Alternatives.** Owner-written manifests only (the earlier design). Self-approving plans (removes the one gate that bounds everything after it).
- **Consequences.** Planner output is untrusted input (SEC-14, T-22). The manifest format gains a `risk` field (version 2). Auto-merge never relies on that label (ADR-0014).

## ADR-0012. Bounded repair and automatic safe recovery

- **Context.** Stopping at every test failure or restart makes the owner a bottleneck. The original design blocked on both.
- **Decision.**
  1. A repairable verification failure gets another attempt that receives verifier-observed feedback, starting from the base plus the previous candidate tree. Repairs consume approved attempts, so the owner's bound holds. Hard-gate failures are not repaired.
  2. With `auto_recover = safe`, an interrupted attempt resumes without the owner when no external effect can have happened, or when GitHub evidence resolves an uncertain operation unambiguously. Everything else stays blocked. Crash loops are bounded.
- **Alternatives.** Unlimited repair (unbounded cost and gaming surface). Always manual recovery (the earlier design, kept as the default setting).
  3. A repair of red CI adds a commit to the existing PR branch as a fast-forward push. It does not open a new branch or PR per fix, so one task keeps one PR and one review history.
- **Consequences.** REL-04 is amended. The `stage` column becomes required. Feedback is derived from agent-influenced output and is passed as quoted data (T-22, T-24).

## ADR-0013. Memory-informed routing from the journal, no vector store

- **Context.** Static routing cannot use what Loopn has already observed. The owner wants scheduling that is aware of history. ADR-0006 rules out RAG infrastructure.
- **Decision.** Routing statistics (success and duration by adapter, task kind and failure class) computed from the journal reorder static candidates once enough samples exist. Separately, short source-linked memory records feed a size-capped context package assembled by code. No embeddings or vector search.
- **Alternatives.** Static routing only. LLM-chosen routing. Vector memory (unproven need, extra data path).
- **Consequences.** With a single owner there is little history early on, so `min_samples` keeps new adapters in rotation. Stored text is untrusted input (SEC-15). Revisit ADR-0006 only if the package fails to find relevant context in practice.

## ADR-0014. Autonomy levels and optional auto-merge with a separate credential

- **Context.** Mandatory manual merge limits autonomy and should be a policy choice. The owner wants auto-merge available for people who need it. The first design assumed the push and PR token could not merge (SEC-08). GitHub's permission model may let a push-capable token merge as well (OQ-9), so the owner's branch protection or rulesets are what prevent unauthorized merges.
- **Decision.**
  1. Per-project autonomy levels (`supervised` default, `assisted`, `autonomous`) are presets of settings, with overrides. Always-on rules hold at every level (LLD 17.1).
  2. Auto-merge is off by default and needs `auto_merge.enabled` plus the `autonomous` level. Eligibility is decided from task kind, diff paths against an allowlist, verdict, exact-head required checks and branch protection. It does not use agent- or planner-assigned labels.
  3. It uses a separate merge credential, held only by the merge module and absent from sandboxes. The push and PR credential does not gain merge rights.
- **Alternatives.** No auto-merge (the earlier design). One credential for push, PR and merge (one leak then allows merging). GitHub's own auto-merge feature (still needs a credential that may enable it, though GitHub then enforces the merge conditions; not excluded as an implementation of step 3).
- **Consequences.** New threat T-21 and requirement SEC-13. A separate merge credential isolates who holds it (only the merge module); it may not differ in GitHub permissions from the push credential, so the owner's repository rules remain the real guard. Spike S5 is extended to find the least-privilege merge credential and whether the merge call can require the expected head SHA (OQ-9). Nothing changes for users who leave auto-merge off.

## ADR-0015. Autonomy milestones come before infrastructure milestones

- **Context.** The first roadmap put API-key adapters, observability and scale-out before anything that reduces owner intervention.
- **Decision.** New M4 (planner, bounded repair, safe recovery) and M5 (autonomy levels, memory-informed routing, optional auto-merge) come right after M3. API-key adapters, observability, scale-out and the mobile UI become M6 to M9. They stay in the plan and in the spec with their acceptance criteria. Only their order changed.
- **Alternatives.** Keep the original order. Drop the infrastructure milestones (rejected by the owner).
- **Consequences.** Demonstrating scale and observability comes later but is still required. Milestone numbers M4 to M7 in earlier notes now read M6 to M9.

## ADR-0016. Protect the adapter's own login with the CLIs' deny-read controls, verified by canary tests

- **Context.** The CLI must read its login, and the agent's tools run alongside it. The first design accepted this risk for subscription logins and relied on egress limits and scanning. An independent review pointed out that both vendors document controls that deny model-directed tools access to credential files, and that preventing the read is stronger than detecting a leak. Reading the documentation confirmed the controls exist but are partial.
- **Decision.** Use each CLI's own controls (Claude Code `sandbox.credentials` plus permission rules for file tools, Codex filesystem `deny` rules) to deny reads of the adapter's login files and secret environment variables to model-directed tools. Require a canary test per tool path and per CLI version, and refuse to start an adapter whose canary fails. Keep egress limits, secret scanning and redaction as further layers. Exact-value scanning is optional and must not make Loopn retain a login value.
- **Alternatives.** Accept the exposure (the first design). A credential-holding relay (conflicts with SEC-10 and provider terms; remains the fallback if S7 shows the native controls are insufficient inside the outer sandbox).
- **Consequences.** Adds SEC-16 and spike S7. Depends on vendor controls that can change and on nested-sandbox behaviour that is not yet tested. Status stays Proposed until S7 is recorded.

## ADR-0017. Sandbox mechanism: bubblewrap, rootless Podman with a separate worker, or a hybrid

- **Context.** ADR-0005 chose bubblewrap and cgroup v2 and rejected a container engine because of a daemon and socket. The M1.5 review ([07-M1.5-REVIEW.md](07-M1.5-REVIEW.md)) found an existing, tested stack that uses rootless Podman, a separate worker UID, systemd units and cgroup custody. Rootless Podman has no long-running daemon by default, so ADR-0005's stated reason does not apply to Podman itself. The real differences are the second UID, install-time setup and the helper chain. In that stack, an authenticated Codex run never executed a command inside the isolation, and the Scope A installation did not complete.
- **Options.**
  1. bubblewrap plus cgroup v2 in the controller's tree.
  2. Rootless Podman and a separate worker UID (the existing stack).
  3. Hybrid: define a sandbox backend interface, build bubblewrap first, add the Podman and worker backend for the M8 worker pool.
- **Environments.** The owner's test VM (Ubuntu Server 24.04, rootless Podman, cgroup v2, AppArmor, with bubblewrap explored) and development VM can evaluate both mechanisms side by side. See the plan, section 4.1.
- **Recommendation.** Option 3. The portable parts (source freezing, publication, CI, the Codex contract) do not depend on the choice, so they can be ported now. The stronger boundary stays available for workers.
- **Status.** Proposed. Depends on S4 (bubblewrap on the target Ubuntu), S1 (egress) and S7 (credential protection). Needs the owner's decision.

## Spike results

None recorded yet. Add one entry per spike (S1 to S7): question, method, environment (with OS and CLI versions), result, decision, date.
