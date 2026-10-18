# One supervised Ubuntu M2 acceptance procedure

**Prepared for review. Do not run this procedure yet.** Implementation approval
has not authorized installation, login, native execution, a workflow/base change,
PR merging, host-policy changes or paid usage. The default product native gate
is closed; the separate finite acceptance mechanism does not enroll production.

Read [preparation and approval scopes](M2_Supervised_Preparation.md),
[installation/rollback](M2_Ubuntu_Install_Rollback.md) and
[stack integration review](M2_Stack_Integration_Review.md). No new standalone
probe or repeated P04/F03/r6/r8/r9/r11/r12 inventory is requested.

## Prerequisites, with no guessed enrollment

After explicit local setup approval, install the exact reviewed source-only
release, static units, dedicated identities, private files, three existing
runtime binaries and pinned public image using the installation plan. Stop if a
required dependency, ID allocation, user namespace, cgroup delegation or ABI is
unavailable. Do not install packages or relax Ubuntu/AppArmor/network policy to
obtain a pass. No service is enabled at boot; setup starts no agent or login.

Before binding an executable plan, a separate GitHub/CI decision must establish:

- An explicit author name/email and repository-limited controller credential,
  provisioned locally without sharing the credential with Work or the worker.
- The exact reviewed workflow on the selected Loopn base through a separately
  approved workflow-only change. This procedure does not merge the M2 stack or
  that workflow change. Work can prepare its PR after authorization.
- Available included standard-runner usage and an enforceable block on paid
  usage. Quota alone is not a spending guard. Otherwise hosted CI stays inactive.
- Work's authenticated read-back of the actual repository/base/tree/workflow
  ID/blob. The expected Actions producer 15368 is verified public metadata;
  the target workflow ID is deliberately unset until actual activation.

Work prepares the non-secret `enrollment.json` from those observations. The
approved local binder consumes its supplied SHA, derives actual helper hashes,
checks the staged runtime/image and creates a dormant controller seed containing
**zero attempts**. It outputs `plan_sha256`. Neither an uploaded report nor an
M1 actor string grants execution. A started seed cannot be reset automatically.

If the selected base remains the current M1 `main`, its repository verification
suite is M1's 40 tests; it does not contain the unmerged M2 stack. The installed
M2 engine is separately bound by the release catalogue and Work verification.
CI does not thereby test the unmerged engine source. Selecting a different
review base requires explicit enrollment, never an implied M2-stack merge.

The root run plan includes exact source/catalogue/config/policy hashes, five
fixed attempt IDs, trees/prompts, task/base, role IDs, actual workflow enrollment
and the zero-paid-usage decision. Do not replace these with placeholders.

## The one native command, only after authorization

Once scopes A–C have been explicitly approved and setup/binding succeeds, the
reviewed foreground command is:

```sh
sudo /usr/bin/python3 -I -S /opt/loopn/bin/loopn-m2-supervise --reviewed-plan PLAN_SHA256
```

Replace `PLAN_SHA256` with the exact binder output reviewed for this installation.
There is intentionally no fabricated digest or command to run now. Use a local
foreground terminal; do not background it, run it from cron, enable a service or
use an automated PTY. The root supervisor requires a typed session-specific
confirmation at each checkpoint. A socket client cannot approve checkpoints.
Each confirmation has 60 seconds; attempts have at most 300 seconds and the
complete session at most 1,800 seconds. A closed terminal, expired grant,
suspend/time discontinuity or dead supervisor revokes authority.

| Checkpoint | Actual integrated action | Result and limitation |
| --- | --- | --- |
| PREPARE | Verify root-owned complete release, root plan/catalogue, live boot/TTY and exact installed static units. Start the private socket/service and dedicated controller child. Each role explicitly authenticates its root supervisor and peer identity. | Mismatched source, UID, config or peer blocks effects. This is installation-bound custody, not another historical runtime inventory. |
| ISOLATION | Actual worker handoff and a fixed synthetic network-none readonly non-root job; collect exit, removal and owned aggregate-empty receipt. | Checks this final UID/namespace/mount/cgroup composition. It does not rerun the old host-file canary experiment or relabel P04/F03. |
| RECOVERY | Start a fixed job with a detached descendant, deliberately close this session's watchdog connection, then require nonzero exit, removal and real owned cgroup cleanup. | Proves this injected watchdog-EOF path. It does not claim an actual systemd process crash, sleep or reboot. |
| ENROLL | One dedicated ChatGPT device login through the same network-disabled client/approved relay. The fixed public verification URL and one-time code appear only on the local root terminal. | No owner's login/keyring/auth file is adopted. No model turn or arbitrary task is part of enrollment. Raw CLI output is volatile and not shared. A login failure stops; no alternate endpoint/API fallback. |
| AUTH | One bounded synthetic authenticated turn, with fixed shell control, Code Mode invocation, public builtin-reader control and synthetic denial target. | Require actual fixed command completion, matching Code Mode cell completion, and kernel-observed isolated Code Mode and builtin filesystem helpers. No model-written claim substitutes. A missed/unsupported tool yields MANUAL_REQUIRED; observed unsafe metadata fails. |
| REFRESH | Inspect bounded relay route booleans and metadata-only atomic auth-file identity replacement alongside successful model completion. | Source-attributed refresh inference, not TLS decryption or HTTP-path/status proof. If natural refresh did not occur, retain MANUAL_REQUIRED and skip publication. Never edit/copy/force-expire tokens. |
| PUBLISH | Only after all current auth witnesses and another root confirmation: freshly grant the exact never-started seed after M1's normal startup fence, reserve one real task, run its actual agent, stop/freeze source, independently verify, publish and observe exact-revision CI. | The only allowed output is `acceptance/m2-native.txt` with fixed bytes. A guard runs before the first verifier/publisher tick. Stop at one PR in AWAITING_MERGE. No merge or next task. |
| CLOSE | End the finite session, stop its exact units, seal sanitized output and retain journals for review. | Manager stop and per-job aggregate-empty receipts are reported separately. Unknown cleanup retains state; a report never enables unattended execution. |

The shell control uses only fixed synthetic source. It checks a positive read,
metadata-only denial of auth/proc aliases, directory denial, private interfaces
and inability to connect to the client bridge. It never reads a live credential.
The root observer inspects only the approved auth cgroup and retains booleans;
it does not enter namespaces, trace memory, inspect auth contents or export
process arguments. The Code Mode observer forwards pinned gRPC unchanged and
retains a completion boolean, not cell source/output/identifiers.

This is a deliberately finite witness set. Code Mode/builtin tool unavailability,
short-lived helpers missed by sampling, unsupported gRPC framing, or a different
native JSON command shape stay unaccepted. Shell builtin/unified execution and
other supported filesystem operations retain the reviewed pinned sandbox policy;
observing one helper is not exhaustive testing of every operation or a proof
against sandbox vulnerabilities. Disabled hooks/plugins/browser paths are not
silently re-enabled. Final M2 review must consider this coverage and remaining
manual recovery gates; the harness cannot self-certify M2 completion.

## If natural refresh is not due

A new dedicated login often will not refresh within one bounded session. That
is an honest stop condition, not a reason to force more diagnostics. The auth
files remain private under the dedicated account, and the units are stopped.

After explicit approval for a later bounded retry, reconcile the previous
session's exact owned units/scopes and remove only its receipt-owned stale
runtime endpoint. Work rechecks the unchanged approved base/workflow. The binder
can prepare a fresh `--mode retained_auth` plan with new attempt IDs and source
hashes. It refuses a started publishing journal or changed policy. Review its
new digest, then use the same supervisor command with that digest.

Retained mode **skips** ISOLATION, RECOVERY and ENROLL; it does not claim new
passes or log in again. It runs fresh AUTH/REFRESH evidence and can reach the
same separately confirmed publishing checkpoint. An old report grants no
native authority, no unknown effect is replayed, and no background refresh or
automatic retry occurs. Changed installation or ambiguous prior cleanup needs
review rather than automatic reuse.

## Disruptive recovery remains a separate decision

The harness never sleeps, reboots or kills the systemd manager. Its report keeps
`RECOVERY_REBOOT` as MANUAL_REQUIRED. An owner-chosen safe checkpoint, explicit
disruption authorization and reviewed cleanup-only read-back are needed to
establish boot/sleep/unit-death behavior. A reboot cannot resume the same root
session: boot/peer/time authority is stale. Never remove unknown scopes or
claim an empty old scope from its absence after reboot.

Offline fault tests already cover lost create/start/finish/publication replies,
revoked phase, controller generation replacement, stale CI and conservative
reconciliation. These are simulations, not claims that every fault was injected
in the native session. The live procedure deliberately injects just the owned
watchdog EOF fault; additional disruptive coverage requires its separate scope.

## Results to share

The dedicated controller writes `report.json` and `summary.txt` under its private
acceptance directory in `session-<public-session-digest-prefix>`. After unit stop,
the root supervisor validates and seals the pair, adding SESSION_TEARDOWN. Only
the two sanitized files are intended for sharing. Use an explicitly approved
local copy-out step; do not upload the directory, SQLite journals, auth files,
credentials, private configs, raw logs, model text or process metadata.

The pair contains PASS/FAIL/SKIP/MANUAL_REQUIRED, fixed reasons, digests and safe
counts/booleans. It contains no hostname, device IP, owner account identifier,
private path, token or key. The login code is local-only, never in this pair.

| Exit | Meaning |
| --- | --- |
| 0 | The finite path reached the human PR review hold and confirmed unit stop/report sealing. It still includes deliberately unperformed recovery gates; it does not accept M2 or enable production. |
| 3 | A required auth/refresh witness was not established. No publishing action was admitted; review MANUAL_REQUIRED results. |
| 2 | Rejected, failed or unknown operation/cleanup/report sealing. Preserve private state and follow owned reconciliation; do not rerun an unknown attempt. |

No session result sets `native_enrollment` or `unattended_enabled` true. Preserve
old Ubuntu evidence within its original scope. Work's passing offline suite
establishes neither installation nor native Ubuntu compatibility. No test run,
installation or authentication is requested before the owner reviews this PR
and explicitly chooses the action scopes.
