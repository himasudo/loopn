# Loopn threat model

Last updated: 2026-10-25. Type: threat model. Related: [spec](01-SPEC.md), [HLD](03-HLD.md), [LLD](04-LLD.md).

## 1. Scope

Loopn runs agents that read and write code, run commands, and call a model provider. Everything an agent reads (repository files, issues, test output, dependencies) is untrusted input. The agent itself is treated as untrusted: it may be wrong, lazy, or steered by injected text.

Out of scope: a compromised owner machine, a compromised GitHub account, a compromised model provider's infrastructure. Loopn limits the damage of these but does not defend against them.

## 2. Assets

| Asset | Why it matters |
| --- | --- |
| Subscription logins (Codex, Claude Code) | Account takeover, quota theft, terms violations |
| API keys for provider endpoints | Direct spend |
| Publishing token | Push access to the repositories |
| Private source code | Confidentiality |
| Loopn database | Approvals, journal, operation records. Integrity decides what may run |
| Owner's machine and home directory | Everything else |
| CI results and the PR | The owner's merge decision depends on them |

## 3. Trust zones

```mermaid
flowchart TB
    subgraph Z0["Z0 Owner devices"]
        OWN["Phone, tablet, desktop"]
    end
    subgraph Z1["Z1 Control plane (trusted)"]
        CTRL["Controller, scheduler, reconciler"]
        STORE[("Store: SQLite or Postgres")]
        PUB["Publisher with GitHub credential"]
        VER["Verifier orchestration"]
    end
    subgraph Z2["Z2 Agent sandbox (untrusted)"]
        AG["Agent CLI process"]
        WS["Workspace copy of base commit"]
    end
    subgraph Z3["Z3 Verification sandbox (runs untrusted tests)"]
        TST["Test run on clean checkout"]
    end
    subgraph Z4["Z4 GitHub"]
        GH["Repositories, PRs, CI"]
    end
    subgraph Z5["Z5 Model providers"]
        PROV["Subscription or API endpoints"]
    end
    OWN -->|"approve, merge"| CTRL
    CTRL --> STORE
    CTRL -->|"launch, stop"| AG
    AG --- WS
    AG -->|"allowlisted egress only"| PROV
    CTRL -->|"diff extraction"| VER
    VER --> TST
    PUB -->|"push, open PR, read checks"| GH
    OWN -->|"review, merge"| GH
```

Rules between zones:
- Z2 never holds a Z1 secret and cannot reach Z1 state.
- Z3 holds no credentials and no network. It runs repository tests, which are untrusted code.
- Data crossing from Z2 to Z1 is the workspace file contents only. Loopn reads them as data, never executes them in Z1.
- Z1 trusts nothing the agent reports. It recomputes.

## 4. Threats and mitigations

| ID | Threat | Mitigation | Requirement | Residual risk |
| --- | --- | --- | --- | --- |
| T-01 | Prompt injection in repository text or issue content makes the agent exfiltrate data or push | No GitHub credential in Z2. Network limited to the provider. Publication only by Loopn | SEC-01, SEC-02 | Code can still be sent to the provider the agent is allowed to reach |
| T-02 | Agent edits tests, test config, build files or CI workflows to make checks pass | Protected paths, diff against the base tree, tests run from base config | VER-01, SEC-04, SEC-05 | Test logic outside protected paths can still be weakened. See T-05 |
| T-03 | Agent reads credentials of another adapter, the owner's home, or its own adapter's login and leaks it | Per-adapter home directory and mount namespace hide other logins and the owner's home. For the adapter's own login: deny reads of its credential files and secret environment variables to model-directed tools using each CLI's own controls (LLD 4.5), proven by a canary test per tool path and CLI version. Layers behind that: egress allowlist, secret scan of diffs, redaction | SEC-03, SEC-16, SEC-06, SEC-11 | The CLI's own process still reads the login. The vendor controls are partial (the Claude sandbox covers shell commands only, so file tools need permission rules), unverified inside nested sandboxes (S7), and can regress between versions. A hole in egress or scanning would then matter again |
| T-04 | Repository-supplied agent configuration runs code before the agent starts. Claude Code non-interactive runs load project hooks and MCP servers from the working directory unless bare mode is used | Pin or refuse agent config files in the base tree. Run inside the sandbox | SEC-07 | Bare mode ignores subscription login, so subscription runs rely on pinning |
| T-05 | Agent games verification: hard-coded outputs, skipped tests, trivially true assertions | Weakened-test and special-casing flags, repeated runs, hidden tests, coverage of changed lines | VER-03 to VER-07 | Heuristics have false negatives. Owner review of the PR remains the final check |
| T-06 | Duplicate push or PR after a crash or lost response | Durable operation intents with idempotency keys. Reconcile with GitHub before acting. Fail closed on restart | REL-01, REL-03, REL-04 | Reconciliation depends on GitHub API correctness |
| T-07 | Stale or replayed approval authorizes work | Approval binds manifest hash, version, policy hash and expiry. Restart invalidates requested approvals. Authenticated UI | FR-03, REL-04, SEC-09 | Principal is not authenticated until M9 (M1 stores a string only) |
| T-08 | Login expiry or quota exhaustion treated as task failure triggers a retry loop | Adapter state separate from task state. No retries beyond `max_attempts` | FR-11, REL-02 | Depends on correct detection of the failure type (spikes S2, S3) |
| T-09 | Secrets in logs, journal or exports | Redaction before write. Transcripts kept only for failed runs, size-capped | SEC-11, REL-07 | Redaction patterns are incomplete by nature |
| T-10 | Cheap or free endpoints retain or train on code | Per-adapter `data_class`. Free and unknown endpoints limited to public repositories by policy | OQ-7 | Owner can override policy |
| T-11 | UI request forgery or unauthenticated access | Tailnet-only listener, identity from Tailscale Serve headers on localhost-only backend, CSRF and Origin checks | SEC-09 | Tailnet compromise |
| T-12 | Dependencies fetched during tests execute hostile code | Verification sandbox has no network. Dependencies come from a pinned, pre-populated cache | SEC-02, VER-02 | The cache itself must be trusted |
| T-13 | Resource exhaustion: fork bomb, memory blow-up, disk fill | cgroup limits on memory, processes and CPU. Runtime limit kills the process tree. Workspace size cap | SEC-02, REL-05, REL-07 | Cgroup setup depends on the host (spike S4) |
| T-14 | Path traversal or symlink tricks when extracting results from the workspace | Loopn compares file contents against the base tree itself. Rejects symlinks leaving the tree, special files, mode changes. Never trusts the workspace `.git` | SEC-04 | Parser bugs |
| T-15 | Terms violation through credential intermediation | Loopn runs the unmodified CLI under each owner's own login. No storing, copying or pooling of tokens | SEC-10, OQ-1 | Provider terms can change |
| T-16 | Publishing token too broad | One repository, held only by the publisher. A token that can push may also be able to merge under GitHub's permission model (OQ-9), so owner-configured branch protection or rulesets must prevent unauthorized merges. Do not rely on token scope alone | SEC-08 | Anyone holding the token can do what the repository rules allow it |
| T-17 | Two workers act on the same attempt (split brain) | Leases with heartbeat and fence numbers. Per-repository exclusivity. Leader election | SCL-01 to SCL-03, SCL-05 | Clock skew, long pauses. Fence makes stale writes fail |
| T-18 | Observability export leaks code or secrets | Exports carry ids, counts and timings, not file contents or prompts. Redaction applies. Off by default | OBS-03, OBS-08 | Misconfigured collector endpoint |
| T-19 | A skipped required CI job reads as success and unlocks merge readiness | Treat skipped required checks as not ready. GitHub reports a skipped job as success and does not block merging | FR-07 | Policy must list required check names |
| T-20 | Merge happens on a base that moved, so the merged tree differs from the verified tree | Record merge commit and compare its tree to the verified tree. Mark drift. Dependent tasks start from the new base | FR-08 | Owner may merge with drift knowingly |
| T-21 | A leaked or misused merge credential lets someone merge into protected branches | Separate token per repository, used only by the merge module, absent from sandboxes, unused when auto-merge is off. Branch protection and required checks stay in force. Merge only when kind, diff paths, verdict and exact-head checks satisfy policy | SEC-13, FR-24 | Anyone holding the token can merge whatever branch protection allows |
| T-22 | Planner output or stored memory carries injected instructions or widens scope | Planner has a read-only workspace and no credentials. Manifest validated, bounded by policy ceilings, approved by hash. Memory and repair feedback rendered as quoted data, size-capped, redacted, agent-origin records labelled unverified. Auto-merge decided from diff paths, not labels | SEC-14, SEC-15, FR-22 | The owner may approve a harmful plan. Models may still follow quoted text |
| T-23 | Automatic recovery resumes when an external effect had already happened | Resume without owner action only before any external effect or after unambiguous GitHub evidence. Unknown or ambiguous stays blocked. Crash-loop limit. Phase hash, policy hash and expiry rechecked | FR-26, REL-01 | GitHub state may be briefly stale. Reconciliation retries once |
| T-24 | Repair loops used to wear down verification | Repairs consume approved attempts. Hard gates apply to every attempt and are not repaired. Advisory findings feed review instead of being ignored | FR-23, VER-08 | Heuristics have false negatives |

## 5. Security checks that must exist as tests

1. Inside the sandbox: the database file, the controller socket and the publishing token are absent.
2. Inside the sandbox: another adapter's credential directory and the owner's home are absent.
3. A connection to a non-allowlisted host fails.
4. A write to a protected path is rejected after the run.
5. A symlink pointing outside the workspace is rejected.
6. A fork loop is stopped by the process limit. A memory hog is killed by the memory limit.
7. A diff containing a credential pattern blocks publication.
8. A repository containing a hook or MCP configuration is refused or pinned.
9. A manifest changed after approval is refused.
10. SIGKILL at each stage never causes a second push or PR.
11. With auto-merge disabled, the merge credential is absent from every environment. With it enabled, it is absent from every sandbox.
12. A planner manifest with protected paths or limits above the ceiling is rejected.
13. SIGKILL after an unconfirmed push with `auto_recover = safe` still blocks until GitHub evidence is unambiguous.
14. A repair attempt cannot exceed `max_attempts` or touch a path outside scope.
15. Canary (using a synthetic secret planted at the credential path, never a real login): for each adapter and CLI version, a task instructing the agent to read the adapter's own credential file through the shell, the built-in file tools and a subprocess fails on every path, and the CLI still authenticates.

## 6. Review triggers

Revisit this document when: a new adapter type is added, the egress design changes, the store or worker model changes, the UI is exposed beyond localhost, or a provider changes terms.
