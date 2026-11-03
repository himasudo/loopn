# M2 completion: from runtime inventory to a supervised PR

Baseline remains approved architecture v0.2, sections 8–11 and milestone M2.
This is a progress and completion boundary, not a new architecture or permission
to start M3/M4, merge changes or execute unattended agents.

## Current operational gates

[Host-contract evidence and operational gates](M2_Host_Contract_Matrix.md) and
[privileged verification policy](Privileged_Verification_Policy.md) govern the
next acceptance step. **A** Scope A reconciliation, **B** real bounded isolated
Codex task, **C** independent verification/real task PR/exact CI and **D** required
interruption/recovery all remain OPEN. The owner's latest recovery preflight
has 177 PASS and one /var/tmp rejection with no mutation; the corrected artifact
is for review, not an approved retry. Mocked tests or development PRs do not
close these gates. Historical evidence below retains its original scope.

## Combined stack review and native containment increment

The [PR #2–#13 architectural/security review](M2_Stack_Security_Review.md)
records cross-component invariants, corrected counterexamples and remaining
blockers. Native cgroup custody, fencing, aggregate empty receipts, a blocked
child launcher/watchdog, private pinned Podman/helper configuration, separate
worker daemon composition, strict client configuration and an exact-head
checkout observer are now implemented behind the closed gate. Actual identity,
kernel/runtime compatibility and authentication are not enrolled. The existing
453-test baseline and all 482 tests from that increment are unchanged. The
relay integration's current Work batch and provenance are recorded in
[M2_Relay_Verification.json](M2_Relay_Verification.json).

The [single Ubuntu acceptance procedure](M2_Ubuntu_Acceptance.md) is prepared
for review, with explicit readiness prerequisites. It is not a request to run
another probe. The relay increment now connects the native outer client,
isolated Code Mode host, durable agent IPC and stopped-source return to the
existing verifier/publisher/CI pipeline. Actual final-image authentication,
token refresh, tool denial and recovery remain unaccepted. No constructor,
report or unit template enables native
execution. Existing P04/F03 and scoped C04/runtime evidence remain unchanged.

[ADR 001](ADR_001_Model_Egress.md) is **approved for implementation**. Its
credentialless private Unix relay is implemented with exact ChatGPT model/auth
destinations, validated numeric dialing and opaque end-to-end TLS. The outer
client has no direct route. Commands and Code Mode require actual namespace
and file/socket denial, with hooks/browser/plugin paths disabled. No direct
or paid API fallback exists. See [relay integration](M2_Model_Relay.md) for
interfaces, fault handling and compatibility limits. Installation/login/native
trial authorization is still separate. No new laptop test is requested.

## Inventory is complete

The owner r11/r12 reports account for the installed CLI, Code Mode host and
bwrap metadata. R12's helper digest matches the earlier successful runs.
P04/F03 and the scoped C04/r6/r8/r9 B00 passes remain credited. R11's original
R00 remains MANUAL_REQUIRED; combining its CLI/host observations with r12's
helper observation does not rewrite that result or certify native execution.
The [evidence record](M2_Runtime_Evidence.json) preserves those boundaries.

Actual binary pins are prepared in
[controller policy](../policy/runtime/codex-0.163.0-linux-x86_64.pins.json).
The strict parse_runtime_pins function consumes that configuration with
controller-reviewed relative installation paths and produces a RuntimeManifest
for the existing hash/policy-bound stager. No owner-created manifest or further
inventory command is requested. Work has not copied or run these laptop binaries.

## Three remaining implementation blocks

Progress in the first block: [OwnedJobs](M2_Owned_Jobs.md) now implements
durable container operation records, single-dispatch create/start, exact-ID
ownership checks, slot retention and conservative recovery. The offline Podman
recipe and policy binding are implemented and exercised with a recorded backend.
The [worker transport/source handoff](M2_Worker_Transport.md) now supplies typed
IPC, peer-UID checks, worker-side durable deduplication and exact source custody.
The [verifier/publisher integration](M2_Verifier_Publisher.md) connects serial
independent jobs, durable source/result receipts, PR publication and exact CI
through the human merge wait. The separate worker's bounded native Podman IO
and native GitHub write serialization are implemented behind closed gates.
These are implemented connections, not laptop enrollment or native exit
acceptance. No new laptop command is requested.

| Block | Implement in Work first | Completion evidence requiring the final environment |
| --- | --- | --- |
| Native worker and recovery | Connect runtime staging and detached source to the approved separate job identity/mounts, controlled CLI configuration, distinct model/command network boundaries and owned container/cgroup lifecycle. Bind create/start/stop/reconcile to the existing frozen envelope and journal. Handle interruption and unknown outcomes before any retry. | A controlled trial against that exact implementation establishes controller/credential denial, actual job identity, model versus command access and descendant cleanup/recovery. Prior helper/profile passes stay credited within their scopes. Sleep/reboot remain deliberate owner actions. |
| Independent verification and native publication | Export the exact stopped/frozen tree into the reviewed offline verifier; connect its observed receipt to the repository-scoped publisher, durable intents/reconciliation and trusted exact-revision checkout/CI collection. Keep credentials in the trusted broker and enforce current phase/policy authority. | Final verifier isolation, repository-limited credential enrollment and actual revision/workflow/check identities. Work fixtures cannot enroll these components. No paid API or infrastructure fallback. |
| Supervised M2 exit task | Prepare one bounded task and its reviewed execution/verification profile. Use the integrated path rather than another standalone diagnostic fixture. | One supervised task yields a reviewable PR whose published tree is the independently verified tree, with complete exact-revision CI and no credential exposure or merge. This is the approved M2 exit criterion. |

Remaining work within those blocks is native identity/runtime/image enrollment,
scoped supervised admission and actual cgroup/kernel/authenticated model,
refresh, command and Code Mode acceptance, plus production checkout/publisher
enrollment. Native source return is now connected, not accepted. The controller pipeline and worker source/IO
connections no longer need to be replaced by more standalone feasibility
probes. Native cleanup still cannot issue a stop receipt from absence or CLI
exit; a cgroup-bound profile requires its owned kernel-scope receipt. The integrated Work fixture is explicitly simulated; it does not close
any of these remaining target-environment gates.

These are implementation blocks, not three more inventory scripts or a promise
that all laptop acceptance can be established without a real trial. Keep work
in reviewable feature-branch PRs. No PR is merged without explicit approval.

## Rules for the remaining local work

Finish the runnable implementation and offline checks in Work before asking
the owner to operate the laptop. A local request must identify the precise
unresolved boundary, why existing evidence does not establish it, the approved
action scope and the safe results to share. Consolidate related target-machine
checks against the final implementation where feasible. Fix failures in Work
and reuse completed evidence instead of requesting the same feasibility test.

An authentication-sensitive or disruptive trial still needs explicit approval;
a report or constructor flag never grants it. Keep NativeCodexAdapter disabled
until the separately reviewed containment/enrollment boundary exists. The
first actual task remains supervised. Manual GitHub merging is independent
of phase approval; authenticated in-app merging stays M4.

The budget remains ₹0 additional infrastructure spending. Do not install
software, provision paid resources, weaken host security, alter KVStore or run
EPYC validation as part of these changes.

## Supervised preparation increment

The Work preparation requested after PR #15 is now implemented: finite
supervised-only admission, exact inactive systemd/CI contracts, reviewed public
image/action pins, actual-host/target-CI binding, dedicated-login path, native
observation and the one integrated acceptance driver. Read the
[preparation](M2_Supervised_Preparation.md), [stack review](M2_Stack_Integration_Review.md),
[install/rollback plan](M2_Ubuntu_Install_Rollback.md) and
[acceptance procedure](M2_Ubuntu_Acceptance.md) as the current readiness boundary.
Earlier sections preserve historical implementation/evidence scope.

This closes preparation work, not M2 acceptance. The production adapter remains
closed; the finite mechanism needs separate installation/auth/execution/CI
approvals and actual Ubuntu evidence. Natural refresh, final tool namespaces,
owned kernel cleanup, target workflow/credential enrollment, deliberate recovery
and one exact-CI PR remain governed by the procedure. Existing Ubuntu passes
are preserved, and no additional standalone inventory is requested.
