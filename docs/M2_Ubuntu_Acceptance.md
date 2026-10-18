# One supervised Ubuntu M2 acceptance procedure

**Status: prepared for review; not ready to run. No laptop command is requested.**
Native production admission is still unconditionally closed. The approved
relay, outer client supervisor, isolated Code Mode host, native worker adapter,
agent RPC and stopped-source return are connected behind that gate. Their
actual laptop/image/authentication behavior is unaccepted. The approved model
transport and source-level compatibility are recorded in [ADR 001](ADR_001_Model_Egress.md).
There is no hidden enabling flag, credential copy, fixture-to-native conversion
or useful command that can turn the current source into an accepted M2 install.
The final harness must drive the actual integrated implementation, not replace
it with another standalone probe. These prerequisites must be completed first.

This is one procedure with supervised checkpoints and a resumable local receipt,
not a sequence of new diagnostic scripts. Preserve the completed Ubuntu evidence
and run only the new installation-bound scenarios. All identifiers/paths below
describe roles; the eventual shared report must omit private local values.

## Readiness and permission checklist

Before giving the owner a runnable command, Work must supply:

1. The exact reviewed source revision and immutable repository/runtime/client,
   verifier, worker/process, cgroup and checkout policy digests. No fabricated
   image/action/helper pin or guessed private installation path is acceptable.
2. Review the connected client/relay/worker/source-return implementation and
   its offline integration manifest against the exact installed tree. This
   increment supplies that path; it supplies neither an actual client image nor
   native acceptance. Do not lift the global native gate to obtain a test result
   or patch it out inside a diagnostic.
3. A reviewed supervised-only harness/admission design with exact scenario and
   lifetime limits, independent from future unattended admission. Its tests must
   demonstrate that a report, M1 actor string, environment setting or uploaded
   policy cannot enable native execution or arbitrary commands.
4. The local installation plan built from
   [worker service](../ops/loopn-worker.service.in) and
   [socket](../ops/loopn-worker.socket.in) templates. It must create neither a
   TCP listener nor boot enablement. No installer/service is shipped as active.
5. Reviewed production workflow/action/image/command pins and a confirmed
   zero-charge CI arrangement before any operation that can trigger hosted CI.
   The same workflow must already be on the target base through a separately
   reviewed change. This procedure must never merge that change itself.

The owner must separately authorize local identity/systemd/subuid/group setup,
a new interactive ChatGPT login under the dedicated worker context, the one
bounded authenticated experiment, repository-limited publishing enrollment and
the chosen sleep/reboot checkpoints. No owner auth.json/keyring/SSH/GitHub token
is mounted or copied into the worker. No unattended scheduling is authorized.

Work can prepare code/policy/receipts and review public protocol definitions.
Only the actual laptop can establish its separate identities, delegated kernel
tree, installed helpers/runtime/image compatibility, authentication enforcement
and sleep behavior. Existing Alpine success does not establish compatibility
of the final Codex client image. If these prerequisites cannot be met without
changing host security policy or spending, stop for a decision.

## Single acceptance session

The eventual single supervised command must use the enrolled, dedicated
acceptance environment. It runs the following stages once, records its
source/policy-bound progress, and stops at the first failure or approval
checkpoint. Resume never relaunches an unknown effect or reuses a stale grant.

| Stage | New integrated scenario | Passing evidence / stop condition |
| --- | --- | --- |
| A — Admission | Prove different controller/worker/job identities, exact private installed policy/config/runtime/image custody, peer rejection and single global task | Only boolean identity/custody matches and digests enter shared output. Any mismatch stops before model, source commands or publishing. |
| B — Actual job lifecycle | Use the real worker transport/source handoff for a fixed synthetic task; verify resources and private mounts/network in that exact layout | Native kernel cgroup v2 ownership, observed child self-placement, limits and source receipt; controller/auth/GitHub areas unavailable to the payload. This is new composition evidence, not another M0 test. |
| C — Stop/recovery | Exercise leader exit with a surviving descendant, cancellation, expired authority, lost replies, worker/controller death and restart at side-effect boundaries | Fence precedes recursive owned cleanup; aggregate empty before closure; foreign/replaced groups never signalled; uncertain outcomes retain slot and never create/start twice. Parent death must not wait for the laptop to reconnect. |
| D — Auth checkpoint | After explicit authorization, use the dedicated ChatGPT context for bounded fixed synthetic instructions through the actual native client path, including Code Mode and an actual refresh checkpoint | Positive authorized model access plus observed shell, builtin filesystem and Code Mode execution, with synthetic credential/socket/controller/route access denied on every path. Require real refresh through the exact auth destination and a subsequent successful model request; until observed this subgate is MANUAL_REQUIRED. No token values, auth bytes, private paths or raw logs are shared. Exit zero or a completed turn alone is insufficient. No real repository task is admitted here. |
| E — Freeze/verify | Stop all agent descendants, export only allowed regular source, freeze and independently test the exact result via the real worker | Native agent stop receipt and source manifest bind the frozen tree; every required verifier job has real launch/exit/source/cgroup receipts. A model report never substitutes for them. No Git/config/hooks/submodules are executed during intake/export. |
| F — Publication/CI | After separate publishing/CI approval, prepare one bounded Loopn-owned task PR in `himasudo/loopn`; test lost publication reply and rerun/change/stale CI cases | Reconcile exact remote objects before retry. Published commit tree equals independently verified tree. Both workflow copies, head/base, latest attempt, producer and all required successful steps are current. One task branch and one open PR; no merge. No KVStore operation. |
| G — Sleep/reboot | Pause at a safe checkpoint, then let the owner deliberately sleep or reboot once; resume the same acceptance session | Boot/time/ownership changes fence old authority. Confirm no duplicate task/publication, no inherited login exposure, no orphaned descendants and no automatic job restart. Unverifiable cleanup remains manual reconciliation. Never trigger sleep/reboot automatically. |
| H — Review hold | Present evidence and preserve the open PR | Keep unattended admission disabled, stop the supervised worker/bridge, revoke the session grant, close all owned scopes and retain necessary records. Do not delete unknown artifacts, merge or start the next engineering task. |

If a local restriction rejects nested sandboxing or an expected helper/ABI is
missing, report the implementation-specific blocker and stop. No fallback to
owner-host execution, host networking, privileged containers, disabled
AppArmor, broad writable HOME, paid API or automatic package installation.

A credential-denial negative control needs a positive synthetic read and a real
observed command. Successful model access plus a refusal message is not enough.
No live credential needs to be displayed or copied to establish this. Verify
that native builtin/file tools and Code Mode obey the boundary as well as shell
commands; do not infer that from a sandbox helper's standalone result.

## Output and acceptance interpretation

The final harness must emit only `report.json` and `summary.txt` for sharing.
They contain schema/scenario IDs, PASS/FAIL/SKIP/MANUAL_REQUIRED, fixed reason
codes, source/policy/evidence digests, safe counts and evidence provenance.
The local private receipt can hold operational references needed for recovery;
it must not be exported automatically. No account/host/device identifiers, IPs,
private paths, tokens, private keys, environment dumps or raw command/model logs
belong in the shared pair. Do not request those as debugging attachments.

Only new native observations can close A–G. A skipped checkpoint remains open;
it cannot be counted as a pass because a fixture covers it. Stage H always
ends in a human review hold. Existing P04/F03, scoped r6/r8/r9 B00 and r11/r12
inventory are referenced, not rerun or silently promoted. C04 remains PARTIAL
until D passes against the final authenticated execution layout.

The owner should eventually share **those two sanitized files only**, plus any
explicit decision recorded at a failed checkpoint. No new run is needed now.
The [stack review](M2_Stack_Security_Review.md) distinguishes unimplemented
integration from laptop-only evidence and activation decisions.

## One final-layout session, not additional diagnostic probes

The supervised driver must call `AgentCoordinator` through the actual
peer-authenticated worker router, then use the existing independent pipeline.
Its source and policy digest must bind this exact implementation, including
the generated Code Mode wrapper and native relay helper. It must not implement
a second shell/Codex runner. Before issuing a laptop command, the session's
scope and a separate supervised-only admission mechanism need owner review;
neither implementation approval nor this document authorizes them.

The combined layout adds these specific scenarios; it does not rerun P04/F03,
the old Alpine tests, r6/r8/r9 standalone checks or r11/r12 inventory:

1. Before authentication, use synthetic positive/negative controls to establish
   the final UID/mount/PID/network/cgroup layout and private relay socket. Check
   host paths, inherited descriptors, `/proc` aliases, socket symlinks and
   same-filesystem aliases. A tool must not reach the bridge's internal loopback
   namespace or its Unix endpoint even when proxy variables are attacker-set.
2. Exercise shell and unified exec, builtin read/list/metadata/write helpers,
   direct sandboxed filesystem paths, Code Mode JS and nested tool delegation,
   and denied escalation. Require positive synthetic workspace access for each
   tested path. Hook/browser/plugin startup must stay disabled. A blocked tool
   or refusal message without an executed positive control does not pass.
3. Verify actual model traffic through the relay while other destinations,
   private/mixed DNS answers, altered CONNECT/SNI, proxy chaining and a dead
   relay fail. Preserve TLS certificate validation; no custom CA or decrypted
   auth capture. DNS substitution attacks use controlled local fixtures, not a
   change to laptop DNS/firewall/VPN policy.
4. Establish refresh when the dedicated session genuinely requires it. Observe
   the routed auth operation, metadata-only atomic auth-file replacement and a
   subsequent authorized model request. Do not edit, hash, copy or print auth
   contents to force expiry, and do not infer success from a 401 fixture. If
   natural refresh is not due, pause that checkpoint and keep it unpassed;
   resume needs a fresh bounded grant, never automatic background execution.
5. Interrupt immediately before/after relay bind, container create/start and
   final source return. A lost final reply may reconcile cancellation against
   the existing cleanup receipt; it may not start again. Check that the relay,
   resolver and client descendants share one aggregate resource/deadline scope.
6. Freeze one bounded Loopn-only candidate, verify that source independently,
   then exercise the enrolled publisher and exact-head CI. Native command
   receipts and workflow enrollment must be real. Preserve the PR for review;
   no merge, follow-on task, automatic infrastructure or KVStore action.

The next owner approval concerns installed code/image/helper pins, private
identity/delegation setup, dedicated login and this supervised scope. Current
source still refuses native execution before IO. Work has not installed or
run those actions, and no runnable acceptance command is being requested now.
