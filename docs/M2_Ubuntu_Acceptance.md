# One supervised Ubuntu M2 acceptance procedure

**Status: prepared for review; not ready to run. No laptop command is requested.**
Native production admission is still unconditionally closed. The authenticated
client's outer mount/network execution and source-return path are not connected.
The model transport decision is recorded in [ADR 001](ADR_001_Model_Egress.md).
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
2. The connected client outer boundary, enforced model route, bounded mutable
   workspace/output export and stopped-source handoff. The current client
   compiler alone is insufficient. Do not lift the global native gate to obtain
   a test result or patch it out inside a diagnostic.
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
| D — Auth checkpoint | After explicit authorization, use the dedicated ChatGPT context for one bounded fixed synthetic instruction through the actual native client path | A real command/Code Mode execution must be observed. Use synthetic controls; model connectivity succeeds while command credential/host/controller/route access fails. Keep token contents, raw CLI output, socket data and private paths out of reports. Exit zero or a completed turn alone is insufficient. No real repository task is admitted here. |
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
