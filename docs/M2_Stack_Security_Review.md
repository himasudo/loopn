# M2 architectural and security review: PR #2–#13

Review date: 18 October 2026. Baseline: approved architecture v0.2, sections
8–11, and the existing M2 completion plan. Repository: private `himasudo/loopn`.
This review covers the composed implementation, not twelve independent test
reports. It does not certify an installed laptop or authorize execution.

**Disposition: retain the architecture; block native admission.** The source,
controller, worker, independent verifier, publication and CI contracts fit the
approved design. Several cross-component failure paths needed correction.
Those corrections and dormant native containment are implemented in this
increment. The approved ADR 001 relay and native agent prefix are now connected
in the subsequent relay increment described below, but not enrolled or accepted
on the laptop. No M2 completion or unattended readiness is claimed.

## Frozen review scope

All twelve PRs were open and unmerged when reviewed. Their source is included
in the PR #13 tree `253917cd9e03f9f729992e4fb5687b79cd9c8a30`; local and remote
commit authorship differs, so tree identity is used for source comparison.
The exact per-PR commits are also recorded in the verification manifest.

| PR | Main responsibility | Reviewed head |
| --- | --- | --- |
| #2 | Source/candidate gates, Codex contract, independent verification | `8b260ff9847f2fda1f9793a3c202aeb11a47ad0c` |
| #3 | Exact-revision CI evaluation | `f0caf9fe4fb570434a5d972c5b09e78268378a76` |
| #4 | Durable publication and reconciliation | `2236909745dd80d7c30fa2c192d8494058894978` |
| #5 | Read-only CI observations and advisory history | `ad0e7409b8d99ad4cdb2d94864a18c5a5e20d4d6` |
| #6 | Opt-in feasibility probe | `ed25a95c53d9b7d8f25d3ffb8e9726a6af063358` |
| #7 | Diagnostic event semantics | `1ea2688c0c51a8915cf810b6186bd0bd9a7fd51a` |
| #8 | Bounded startup investigation | `a634259f0c85f41501b9218ce8c38862d53d469e` |
| #9 | Diagnostic provenance | `a0dfa368fb2e9262b09823458f73048391a10501` |
| #10 | Complete pinned runtime custody | `95c132d0ea411013963216572963405886513ef3` |
| #11 | Owned job lifecycle and recovery | `8bb9962824978a998a5393df316ef5c6c7778a30` |
| #12 | Worker protocol and source handoff | `4c489c30ba2aedd29bf99240b9e19a3e8ed6aec2` |
| #13 | Verifier, publisher, CI pipeline and native IO | `9e02347e00779be8f6a2b289d9b977290f2545e5` |

The M1 store, its original tests and the other baseline test files are retained
byte-for-byte. The original runner is not reinstated as an execution fallback.
Historical diagnostic tools remain evidence tools, not the product runner.

## Trust chain and invariants

| Boundary | Required invariant | Review result |
| --- | --- | --- |
| Phase → attempt | Exact phase/policy/repository/base, current generation, dependency and attempt budget; one global slot | Existing M1/M2 checks retained. Verification deadlines now also stop at phase authorization expiry. Reports and M1 principal strings cannot enroll a native run. |
| Attempt → worker | Kernel peer identity, enrolled repository/command/image, durable deduplication, no raw shell RPC | Binding substitution is now rejected at the connected service entry. New daemon checks real/saved UID/GID, supplementary groups and effective/permitted/ambient capabilities. Native IO rebinds arguments and targets to the worker journal. |
| Runtime → client | Complete three-component runtime; configuration cannot widen authority | Existing observed hashes retained. The relay increment connects strict policy, the isolated Code Mode host, actual native adapter and dedicated auth metadata checks behind the unchanged closed gate. Source alignment is not authenticated acceptance. |
| Job → stop | Stop all owned descendants, fence future launch, then observe aggregate emptiness | New cgroup v2 custody, boot/inode checks, durable fencing and required cleanup receipts. Container absence and a dead CLI remain insufficient. Actual kernel behavior is unverified on the laptop. |
| Source → verifier | Exact stopped/frozen bytes, no Git metadata/config execution, same tree for every command | SourceStore and verifier receipts retained. New GitHubSourceReader reconstructs the base tree from exact blobs with repository/ref rechecks and bounds; no clone, hooks, filters or source code is executed. |
| Verifier → publisher | Every required command actually launched, exited zero and closed; exact candidate/tree/policy/provenance | Cgroup-bound profiles now require every durable stop receipt too. Existing publication intents/read-back and unknown-result rules retained. |
| PR → CI → review | Current head/base, trusted workflow/producer/attempt, complete results, evidence of checkout | New narrow reviewed workflow contract checks both parent copies and successful ordered API step observations. Readiness is invalidated on unexpected collector failure. No logs, artifacts or agent text grant checkout authority. |
| Review → merge | Separate human merge authorization | No merge method added. Phase approval, CI readiness and an open PR do not authorize merging. |

The relevant dependency is not just a sequence of adapter calls: cancellation
and recovery must cross back through the same ownership chain after launch
authority has disappeared. Verification and publication must consume durable
observations from that chain rather than accept equal-looking caller fields.

## Findings and corrections

### R01 — Revocation could prevent cleanup

The pipeline checked current phase/task authority before reaching cleanup.
Cancellation, policy replacement or interruption could therefore reject a tick
while a recorded job continued. It now establishes the immutable subject first,
then checks authority. Lost authority permits cleanup of recorded jobs only;
it permits no launch/publication. Unknown effects retain the slot. Tests cover
running cancellation, policy revocation and no-dispatch cancellation through
the real controller/worker/verifier integration with recorded external effects.

### R02 — Native stop proof was absent

Podman CLI collection and container disappearance did not establish descendant
cleanup. New KernelCgroups prepares only children of an already systemd-delegated
service, checks the kernel cgroup v2 filesystem, boot and inode custody, and
enforces CPU/memory/swap/PID/depth/descendant limits. A ledger fence precedes
recursive `cgroup.kill`; aggregate `cgroup.events` must then show empty before
the job can close or contribute to verification. An incomplete/replaced scope
remains unknown. It is never adopted by matching its name.

The trusted child self-places with `0` through an inherited cgroup descriptor,
closes that descriptor, acknowledges placement, and waits for the parent's
kernel check before executing Podman. This avoids migrating a possibly reused
numeric PID. An independent trusted watchdog outside the job observes parent
pipe EOF, deadline and boot-time/wall-clock discontinuities. It targets only
pre-opened owned cgroup descriptors. systemd's final service stop is a separate
backstop. No watcher or policy can certify that an untested local runtime obeys
this layout; native compatibility remains an acceptance gate.

### R03 — Native configuration and identity were assumptions

The new socket-activated daemon composes the worker ledger, kernel registry and
bounded transport under one enrolled binding. Its local policy decoder rejects
extra/changed fields, mixed process/profile digests, reports and enable flags.
The entry point requires a root-owned installation outside job mounts. The
socket is local Unix only; peer UID validation remains required independently
of its group permissions. Review-only systemd unit templates are supplied,
without installation, enablement or automatic restart.

Private `CONTAINERS_CONF`/`CONTAINERS_STORAGE_CONF` bytes are checked exactly:
no ambient hooks, remote endpoints or user-selected storage program; vfs avoids
an implicit FUSE helper dependency. The selected OCI runtime, conmon, rootless
mapping helpers, Podman and launcher interpreter need reviewed pins. Mapping
helpers alone may have their normal setuid-root bit; unrelated setuid/setgid
or file capabilities are refused. Broker no-new-privileges must not be added
blindly: that can prevent rootless UID mapping. Container commands still drop
capabilities and enforce no-new-privileges. No system policy was changed.

### R04 — The old Codex plan is not a native credential boundary

`workspace-write` and read-only authentication files do not establish read
denial. The new client compiler selects the pinned named-permission profile,
denies the client/runtime/policy/output paths to commands, uses an empty
inherited command environment, forces the existing ChatGPT authentication
method, and disables unnecessary integrations. It rejects `.codex`, `.agents`,
`.mcp.json` and `.env` source components before launch. `--ignore-user-config`
does not disable project config; `--ignore-rules` addresses execution rules.
Repositories needing those components require explicit masked-source support;
they are not silently deleted from a baseline.

Auth preflight checks dedicated-directory/file metadata only. No token is read,
copied, hashed or exported. A dedicated worker login is required; an owner-home
mount or copied login is not a substitute. **An outer-network policy digest is
not network enforcement.** At PR #14 these were remaining implementation
boundaries. The approved relay increment now connects the bridge, native
adapter, mutable workspace and stop-to-freeze handoff, without enrolling any
of them. Actual authenticated acceptance remains separate from scoped old C04
results. No existing credential context is adopted.

### R05 — Checkout metadata alone did not prove the tested revision

The new contract generates one fully literal same-repository PR workflow:
reviewed commit-pinned checkout, explicit head SHA, no persisted checkout
credential, exact-source assertion and pinned offline verification image.
The observer checks the exact workflow on head **and base**, then the required
ordered successful steps from the actual job API. The collector still checks
trusted producer, complete jobs/checks, current PR/ref identity and latest run
attempt. A different base workflow, skipped source bind or changing linkage
cannot attest checkout.

This deliberately supports one exact-head workflow/job, not arbitrary YAML,
reusable workflows or merge-result CI. It does not prove the GitHub runner or
the reviewed action itself is uncompromised. The action and image pins in tests
are synthetic; no production pins or installed workflow are claimed. An actual
contract must be reviewed and present on the target base. Nothing was placed
under `.github/workflows`, so this change requests no Actions run or budget.

### R06 — Unexpected collection failure could retain old readiness

Expected not-ready/remote failures already withdrew readiness. Unexpected
collection exceptions or interruption now do so too before propagation. This
does not retry verification, publication or an agent. A historical ready event
remains historical and cannot become current green evidence.

### R07 — A standalone Code Mode process was not an OS isolation boundary

Pinned Codex source starts its separate host with stdio and a process group,
and exposes in-process fallback. Neither establishes file/socket denial. The
relay increment overlays a generated wrapper at the resolved host path. It
closes extra descriptors and execs the original pinned binary inside bwrap's
private mount/PID/network namespaces, without client auth/socket/source mounts
or inherited environment. Both host selection and no-fallback are explicit.
Original runtime bytes remain pinned independently of generated policy bytes.
Builtin filesystem helpers and all nested tool paths still need native
acceptance. A shell-only denial test cannot certify them.

### R08 — Default lifecycle hooks added a different subprocess path

The pinned feature registry enables hooks and browser integration by default.
The policy now disables those, plugins, tool suggestions and both shell
snapshot paths. Auth preflight also rejects hook/plugin/startup overrides.
Untrusted source configuration is rejected before launch; it is not loaded
then removed. This narrows the accepted tool surface rather than assuming
every subprocess inherits the ordinary shell sandbox.

### R09 — Mutable agent custody conflicted with immutable verifier custody

An integrated counterexample showed that placing agent files under the
verifier's attempt directory violates SourceStore's exact directory receipt.
Agent source/policy now lives under a separate `agent-workspaces` namespace.
The strict original verifier import and its tests are unchanged. A controller
agent row must be READY before any verifier job can be prepared. The worker's
single active cgroup independently prevents concurrent agent/verifier launch.
Return requires relay fencing, same-scope cleanup, confirmed container removal,
owned socket cleanup and bounded regular-source capture.

### R10 — A lost final reply could strand a fully cleaned attempt

The worker may have drained and frozen an agent before the controller loses
the reply. Repeating START or FINISH cannot reconstruct the prompt or grant
execution authority. Cancellation now reconciles terminal FROZEN/FAILED state
using its existing owned cleanup receipt, revalidates the scope and closes
the controller row. A malformed result is persisted separately from successful
cleanup; it cannot count as independent verification. Lost prepare/start/finish,
restart, generation replacement and cancellation all retain the slot until
their own cleanup/remote-outcome obligations are satisfied.

## Remaining release blockers

| ID | Blocker | Needed before closing it |
| --- | --- | --- |
| L01 | No actual separate worker/delegated service installation | Review and locally authorize identity/group/subuid/subgid, installed-code custody, socket, private runtime and systemd delegation. No owner credential is moved. Work cannot provision or inspect that laptop. |
| L02 | Authenticated native client path connected but not enrolled/accepted | The approved relay, private client namespace, isolated Code Mode host, worker RPC and source return are implemented. Need actual final-image model/refresh and every tool path's denial, under the separately authorized dedicated login context. |
| L03 | Native nested compatibility and recovery unproved | Against the final implementation: checked-descriptor Podman execution, rootless helpers, nested sandbox, cgroup layout, parent death, cleanup and explicit sleep/reboot checkpoints. No automatic host-policy relaxation. |
| L04 | Production checkout contract and publishing credential not enrolled | Reviewed real action/image/workflow/command pins, required workflow on base, repository-limited controller credential, verified zero-charge CI arrangement. Work publication of implementation PRs is not this runtime enrollment. |
| L05 | Supervised M2 exit task not performed | The integrated implementation yields exactly one reviewable PR with identical stopped, verified and published source, fresh exact-revision CI, recovery evidence and no merge. |

L01/L03 require the laptop. L02 now concerns final-image/native acceptance;
it must not be disguised as another historical authentication probe.
L04 requires an owner-reviewed activation/base change and budget evidence, not
blindly adding an active workflow to this PR. These remain blockers regardless
of the number of passing offline tests. The consolidated acceptance procedure
records readiness prerequisites; it is not advertised as a runnable test yet.

[ADR 001](ADR_001_Model_Egress.md) was approved for implementation on
18 October 2026. The restricted per-attempt Unix relay is implemented; direct
egress remains excluded. The next approval boundary is scoped installation,
dedicated authentication and supervised native acceptance, not a repeat of
the architecture choice. No report, plan, constructor or environment value
can lift the unconditional native execution gate in this implementation.

## Evidence reuse and limits

P04 and F03 remain actual Ubuntu PASS. The r6 direct helper, r8 named profile,
r9 model-free backend and r11/r12 runtime inventory remain credited exactly
as recorded. Scoped C04 remains PARTIAL; the unsuccessful r9 authenticated turn
did not produce a command event and its ENOENT cause is unconfirmed. This review
does not request a repeat of M0, inventory or any passed standalone probe.

The new Work checks use real SQLite/filesystem custody and recorded
Podman/cgroup/HTTP/checkout behavior. Watchdog/launcher control flow is exercised
with fake OS/clock modules, not real kernel writes or process signals. The
normal temporary filesystem is correctly rejected as cgroup v2 evidence.
No Work result proves a different UID, nested sandbox, live authentication,
laptop sleep, hosted workflow or real supervised task. See the
[original review manifest](M2_Native_Boundary_Verification.json) and
[relay integration manifest](M2_Relay_Verification.json). The original 482
tests are byte-for-byte retained. New relay tests additionally use actual local
TLS over anonymous Unix socket pairs; no external IP socket/model request is
opened. This verifies opaque forwarding, not real Codex proxy/auth acceptance.

Host-root/kernel compromise and compromise of the trusted controller are outside
the containment guarantee. A compromised worker can invalidate its own receipts;
it must not possess controller/publisher credentials. Rootless containers share
the kernel. Quotas are not a charge-prevention control. No automatic resource
purchase, API fallback, PR merge or EPYC operation is added.

## Primary references checked

- [Codex authentication](https://developers.openai.com/codex/auth): file/keyring
  credentials and the need to protect the CLI authentication context.
- [Codex permissions](https://developers.openai.com/codex/permissions): read
  denial, rule specificity and network separation; allowlisted strings are not
  proof that a proxy is in use.
- [Pinned exec CLI](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/exec/src/cli.rs)
  and [config loading](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/exec/src/lib.rs):
  actual 0.163.0 flags and loader behavior, distinct from newer documentation.
- [Linux cgroup v2](https://docs.kernel.org/admin-guide/cgroup-v2.html): recursive
  kill, aggregate populated state, domain-controller and delegation constraints.
- [Podman 4.9.3](https://docs.podman.io/en/v4.9.3/markdown/podman.1.html)
  and [Ubuntu containers.conf](https://manpages.ubuntu.com/manpages/noble/man5/containers.conf.5.html):
  local globals, runtime/helper selection, hooks and explicit config override.
- [systemd delegation](https://systemd.io/CGROUP_DELEGATION/)
  and [resource control](https://www.freedesktop.org/software/systemd/man/255/systemd.resource-control.html):
  delegate-owned subtrees and the broker subgroup.
- [GitHub workflow events](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows):
  pull-request merge refs and explicit PR-head checkout.

## Subsequent preparation review

This is the historical PR #2–#13 review with #15 relay findings retained. The
current composed PR #2–#15 and finite-supervision review is
[M2_Stack_Integration_Review.md](M2_Stack_Integration_Review.md). Public pins,
installation/rollback and the consolidated acceptance implementation are now
prepared for owner review. Actual installation/authentication/native/CI evidence
is still absent; this update grants no execution authority or PR merging.
