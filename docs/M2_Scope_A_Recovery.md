# Scope A image-only recovery: operational review v2

**Implementation review only. No laptop execution or recovery is authorized.**

This implements the independently reviewed v1 recovery design, ZIP SHA-256
`54ea61156817937f54f1492320f41315de88dadccbc42e2a2609439b3d89586b`.
It is a separate tool, stacked on private PR #17 r3. It changes none of the
62 installed operational files, existing policies, accounts, subIDs, runtime
binaries, unit definitions, trust roots, image pins or original receipt.
The original failure remains **UNDETERMINED**; discarded stderr is unavailable.
No old attempt, diagnostic, r11/r12, billing assessment or 554-test suite is repeated.

## v2 correction and review status

**Review only; not execution-ready. No laptop operation is authorized.**
The latest owner report has 177 PASS and one R08_HEADROOM_3 rejection before
recovery mutation; the original PARTIAL receipt was not written. Work reproduced
that same defect with the old artifact. The old positive fixture used 0755 for
/var/tmp and therefore missed its standard 01777 contract.

Only the read-only /var/tmp free-space query now accepts the exact root:root
01777 public leaf, or the pre-existing non-writable mode predicate. /var and
all ordinary trusted-directory traversal stay strict. The leaf is opened by
held parent descriptor with O_DIRECTORY/O_NOFOLLOW; root ownership/group and
mode plus device/inode are checked before/after fstatvfs and the name must still
identify that descriptor. No contents are listed/read/written, no permission
repair is made, and the original 10 GiB available-space threshold is unchanged.
Normal unrelated entries in a sticky directory are not trust evidence and do
not themselves invalidate a read-only capacity observation.

The existing diagnostic mechanism now distinguishes missing required objects/
helpers, permission denial and timeouts. Shared summaries list every independent
FAIL/SKIP with its stage, ID and sanitized expected/observed conditions; dependent
checks remain blocked. Ambiguous first-mkdir IO is RECOVERY_MUTATION_UNCERTAIN,
not a no-change claim. Exclusive no-retry behavior, first-failure preservation,
image policy, identities, all installed files/pins and the closed native gate
are unchanged. No new subsystem or dependency was added.

[Verification policy](Privileged_Verification_Policy.md) and
[host-contract matrix / gates A–D](M2_Host_Contract_Matrix.md) separate unit,
real Work syscall, representative container, disposable VM and owner evidence.
Work has no container runtime or VM/KVM/systemd manager, and no second mapped
UID/GID. Cross-owner/nonroot integration remains SKIP; real service/Podman
compatibility remains unverified. This review ZIP is not a recommendation to
retry on the laptop while the relevant integration gap is unresolved.

## Frozen inputs

| Input | SHA-256 |
| --- | --- |
| Operational tool | `7d3a9ae7ad343ee5d4d2d4495783af595b5b7a331e0da68e43cff71645c1d198` |
| Recovery plan (canonical bytes, no trailing newline) | `59bd5e9f46a2d6cbc57510bac8710bf77a8e7facda00ddc36358aaa896092870` |
| Original r3 installation plan | `d31e087f50cbdcfb7dee958fc8e3f0351cb317e3a2c7aaef5312e6c9d68f45db` |
| Unchanged source archive | `5df859ec31f46c6031aa5007af078e86675c70bc105571840aff99c2bab6c867` |
| Approved source contract | `f15339fad842bfc7c9750cd796a097529c4a0593bd06d4a15f7c03b319c2ebf2` |

The actual current protected receipt SHA and snapshot SHA are computed locally,
never invented by Work. `source_contract.json` is embedded unchanged as data
in the operational tool. `check_catalogue.json` maps every indexed file,
directory and helper check to its fixed public installation object and pins.

## Current-state gates

| Check family | Implementation and stop condition |
| --- | --- |
| R00 | Exact external plan SHA, canonical plan, unchanged design/source anchors, zero spend, exact tool hash, protected package ancestry; no override flags. |
| R01 | Literal root:root 0600 single-link receipt, strict JSON without duplicate fields; exact 104-action sequence, 103 OBSERVED plus final INTENT, status PARTIAL, exact 68-file and 28-directory recipes. |
| R02 | Current full hashes, size/type/owner/group/mode/link/capability checks and original device/inode IDs; exact 63-file installed source set. All three installed runtime copies are hashed, without discovery, recopying or execution. |
| R03 | Existing six-key helper map; six pinned packaged ELF descriptors with original privilege rules; each helper gets its own check. All four already-present generated policies must have exact deterministic bytes/custody. No repair, enrollment or rewrite. |
| R04 | Local NSS providers before identity queries; separate account, locked-password, group and primary-ID checks; both subordinate files parsed independently, exact worker mapping, numeric-alias/host-ID/range exclusion and global overlap rejection. |
| R05 | Each worker unit static/inactive with exact fragment and no activation links or generic/prefix/unit overrides in the original search roots. Image unit absent. Independent bounded process and two cgroup checks; unavailable metadata rejects. |
| R06 | Individual later-scope absence checks and exact private namespace inventories. Empty auth/jobs/relay/ledger/policy/controller directories; no secret file contents are opened. |
| R07 | Graphroot and runroot independently classified ABSENT or literal worker:worker 0700 VERIFIED_EMPTY. Any populated, inaccessible, foreign, linked, special or unknown state rejects. No preflight Podman command. |
| R08 | Independent interpreter, Ubuntu, command custody, systemd, Podman package-version, cgroup-v2 and original five storage-headroom checks. No install or policy adjustment. |
| R09 | Entire recovery namespace must be absent. Existing successful, partial, empty or unknown recovery state is retained and blocks replay. |
| R10 | Root real/effective/saved identity, live foreground controlling terminal, fresh exact confirmation bound to plan/artifact, current receipt, verified snapshot and random attempt nonce; full read-only recheck before mutation. |

Failures are not converted into safe configurations. Independent checks continue
when their prerequisites are available; dependent imports and identity queries
are SKIP when their source/NSS boundary is unverified. Any FAIL or SKIP rejects
recovery. Indexed and condition IDs, stage and expected/observed booleans are
sanitized; no live UID, path, process ID, host/device/account identifier or raw
exception is published. The complete private snapshot is retained only after
approval. A rejected preflight creates no recovery namespace or installation
changes; only a new sanitized output pair may be written beside this package.

## Single-attempt transaction

1. Verify every gate without executing Podman, a runtime, image or repository code.
2. Display the actual receipt/plan/snapshot hashes on the local terminal. The
   operator must type the complete derived 64-hex challenge followed by
   `RECOVER_SCOPE_A_IMAGE_ONCE` within 60 seconds. `yes`, stdin, environment or a
   saved report is not an approval permit. Recheck the complete snapshot.
3. Exclusively create the fixed recovery namespace, root-only locked journal,
   private snapshot and frozen plan, and the root/IPC read-only worker copy.
   The first successful mkdir consumes this version's sole attempt, including
   a crash before the first journal record. No force, resume, retry or reset exists.
4. Root creates a descriptor-bound Unix approval socket. Every worker step needs
   a new live reply, exact nonce/sequence, peer UID **and GID**, manager MainPID,
   exact nonce-owned transient-unit recipe and matching process cgroup. The
   journal event is durably committed before its permission reply. Retaining the
   worker copy or nonce cannot authorize another pull after the root broker exits.
5. Start only the finite temporary image unit. It rechecks source/policy/config/
   helpers, consumes one pull permission, and performs one fixed pinned pull.
   Only a successful pull permits one fixed image inspect. Require the complete
   bare 64-hex config/image ID corresponding to the unchanged sha256 pin.
6. Verify ownership before any unit stop. Never stop a foreign/replaced unit.
   Verify inactivity/collection and the cgroup absence/unpopulated condition.
   Close and join the broker before postflight; cleanup uncertainty blocks
   completion and is reported separately from the first operation failure.
7. Re-run the complete Scope A postflight, including unchanged receipt, 68 files,
   28 directories, four policies/helper records, identities, dormant units,
   credentials/later-state absence and both current storage boundaries. Commit
   separate postflight, final linked events and completion records exclusively.

The journal uses held no-follow directory descriptors, single-link files,
exclusive creation, flock, write loops, fsync and no-replace link publication.
Only a newly created, identity-checked `.pending-<nonce>` link is removed during
its own successful publication. Interrupted temps, partial records and unknown
objects are preserved. No old file, receipt, store, lock, unit or attempt result
is adopted, overwritten, deleted or reset.

The worker environment is exactly the original seven-key process policy;
owner/GitHub/SSH/Codex/API/proxy environment is not inherited by Podman. It has
no controller or GitHub credentials. No auth/session or image payload is run.
This setup pull necessarily uses the host's existing network to obtain the
fixed public image; it is a future, explicitly approved mutation, not a probe.
No paid/API fallback, alternate registry/store/driver or retry is implemented.

## Bounded phases and evidence

| Phase | Evidence / failure separation |
| --- | --- |
| I10 | systemd-run spawn/stream/start or early service exit; a collected unit and a nonzero code alone do not distinguish every cause. No invented retrospective diagnosis. |
| I20 / I21 | Dedicated worker identity, frozen copy and verified installed source/policy. |
| I22 / I23 | Exact configuration and packaged helper verification, before pull. |
| I30 / I31 | Single pull authorization and independent pull spawn, timeout, output-limit or nonzero-exit evidence. |
| I40 / I41 | Single inspect authorization and separate inspect operation/exit evidence. |
| I42 / I43 | Exact expected config ID and bounded fixed success response. Short IDs, manifest digest substitution or unexpected output reject. |
| I50 / I51 | Nonce-owned service/cgroup cleanup and broker termination, independent of the first failure. |
| R90 / R99 | Full postflight plus unchanged original state, then linked completion. |

Temporary-unit bounds remain Type=exec, worker/worker plus IPC group,
Restart=no, Delegate=no, RuntimeMaxSec=220, TimeoutStopSec=5,
KillMode=control-group, SendSIGKILL=yes, TasksMax=512, MemoryMax=1536M,
CPUQuota=200%, UMask=0077 and the original worker home. Root supervision is
235 seconds, pull 180 seconds, inspect 10 seconds, stop query/action bounded.
Both stdout and stderr are drained with streaming limits: 64 KiB each for
Podman; 4 KiB stdout and 64 KiB stderr for systemd-run. Raw stderr is discarded;
only fixed namespace/mapping, storage/permission, rate-limit and network/TLS
clues survive. Clues are not causal proof. Shared results include bounded exit
codes and fixed phase/reason enums. Source hash reads and metadata walks also
have explicit size/count/time bounds; suspend time revokes live authorization.

The independent service RuntimeMaxSec remains the backstop if the supervising
process crashes. A parent process kill or a current PID snapshot alone is never
considered a descendant-cleanup proof. No broad host process kill is present.

## Completion and later supervised acceptance

`scope-a-receipt.json` stays byte-identical and **PARTIAL**, including the old
final INTENT. The new completion links the actual old receipt SHA, frozen plan,
worker artifact, initial/current snapshots, nonce, complete ordered hash-chain,
one pull, one inspect, exact image ID and owned-stop proof. All 16 successful
journal events, record names, schema/booleans, lock/socket custody and worker
plan/copy are checked. Unknown/torn/replayed or modified records reject.

The separate `--verify-completion` reader is read-only, root/foreground and
frozen-plan gated. It validates this full chain **and current postflight**,
returns `original_receipt_status: PARTIAL`, and grants no native permit. It does
not invoke Podman or activate a service. The 62 installed tools remain unchanged;
a later supervised procedure must explicitly use this precheck, not relabel the
old receipt or accept the new marker alone. No compatibility or native-admission
authority is inferred from completion. Image bytes are not fully rehashed by
the storage metadata inventory; actual pinned image validation remains a
separate authorized native acceptance requirement.

A new completion record that was published but failed chain verification is
reported as `COMPLETION_PRESENT_REQUIRES_REVIEW`, never success. An existing
record blocks another recovery attempt even when report creation failed.
Root is trusted: the hash chain detects inconsistent/changed records, not a
malicious root rewriting every record. Runtime changes, reboot/removal of /run,
package updates or post-snapshot image writes can invalidate current acceptance;
there is no automatic recreation or policy repair.

## Expected writes and privacy

| Location | Authorized future effect only |
| --- | --- |
| `/etc/loopn-m2/scope-a-recovery` | New root:IPC 0750 namespace, worker.py and worker-plan.json root:IPC 0440, local Unix socket root:IPC 0660; socket name retained after close. |
| Its `private` child | Root:root 0700; 0600 lock, initial snapshot, frozen plan, exclusive numbered events, postflight and completion if successful. Interrupted names retained. |
| Original fixed graphroot/runroot | Only the one pinned public-image pull/inspect may initialize or write storage after approval; no pre-existing populated store allowed. |
| systemd runtime | One nonce-owned transient setup image unit only; no persistent unit edits or worker/controller activation. |
| Fresh package's `tools/Loopn_Scope_A_Recovery_Result` equivalent | New 0700 operator-owned output directory, two 0600 sanitized files. In the supplied flat ZIP this is `Loopn_Scope_A_Recovery_Result` beside the script. No overwrite. |

Private snapshots contain fixed paths, actual object/ownership metadata and
nonsecret policy/account database fingerprints; they stay local under root-only
custody. No private files, credentials, keys, auth data, environment, arbitrary
journal lines or raw CLI output are copied into the shared pair. Neither recovery
nor diagnostic rollback/cleanup of a failed attempt is automatic.

## Consolidated future procedure — NOT AUTHORIZED NOW

Preserve every r1/r2/r3 installer and v1 recovery attempt directory, output
and private receipt, including the latest no-mutation result. Preserve
the reviewed design ZIP. Extract this new review ZIP into a **fresh separate**
operator-owned directory. Do not reuse, rename/delete to unlock, or populate an
old result/recovery directory. Do not change permissions, policies or storage to
make a rejection disappear. No dependency is installed by this package.

Independent review first: verify the outer ZIP hash supplied with delivery,
then all internal checksums. Optionally reproduce only these focused offline
tests **without sudo**, directing results to a fresh directory outside the ZIP:

```sh
python3 -B run_offline_tests.py --output-dir ../loopn-recovery-offline-review-v1
```

That command runs only copied tests and the frozen source in a temporary Work/
review fixture; it is not laptop acceptance. It executes no operational mode.
The included machine report separates Layer A from real Work filesystem
checks and explicit unavailable integration. Actual Ubuntu execution remains
unperformed. An environment SKIP never becomes PASS.

**Only after the integration gaps are reviewed and a new explicit authorization
covering these exact hashes:** the
single consolidated foreground recovery command from the verified flat package is:

```sh
sha256sum -c SHA256SUMS && test ! -e Loopn_Scope_A_Recovery_Result && sudo -- /usr/bin/python3 -B -I -S ./m2_scope_a_recover.py --recover --reviewed-recovery 59bd5e9f46a2d6cbc57510bac8710bf77a8e7facda00ddc36358aaa896092870
```

This command is future review material, not current permission. Its in-process
challenge adds a fresh decision on the actual current receipt and snapshot.
Cancel before answering it to prevent recovery writes. If anything rejects,
stop: **do not rerun, roll back, remove files, reset storage or invoke helpers**.
Share only the new `report.json` and `summary.txt`, or sanitized console JSON if
output creation failed. Keep private records local. No further laptop command
is requested now.

For a subsequently authorized acceptance session, the immutable reader can be
called with `--verify-completion --reviewed-recovery 59bd5e9f46a2d6cbc57510bac8710bf77a8e7facda00ddc36358aaa896092870` instead of
`--recover`; it creates no output files and does not require removing an existing
result directory. It is not part of today's authorization and is not a retry.

## Focused offline verification and remaining evidence

The package includes the actual operational tool, canonical plan, frozen source
archive/contract, indexed check catalogue, focused tests, isolated runner and
machine-readable/human-readable verification. The runner checks every internal
checksum and file name, tool/plan SHA and all 63 baseline source hashes before
copying the exact shipped tool/tests into a temporary isolated export. It runs
only this recovery test module; it cannot select M1/M2 full-suite or native modes.

Real Work checks: exact artifact/source hashes; temporary descriptor IO,
exclusive/no-replace journal persistence and interruptions; trusted synthetic
Python subprocess pipes, timeouts, output limits and child teardown. Simulated:
UID/GID ownership/roles, three large pinned runtime blobs unavailable in Work,
host package/systemd/account state, Unix socket syscalls/credentials (Work denies
socket creation), transient unit lifecycle, image pull and inspect. Tests exercise
the actual worker/coordinator/reader paths with those boundaries injected.

No result establishes actual Ubuntu runtime hashes, namespace/credential/kernel
socket behavior, registry access, image download, native compatibility or service
execution. Prior owner evidence remains established within its existing scope.
The supervised acceptance gates remain closed; later authentication, relay,
native agents, hosted CI, merges, KVStore and EPYC are outside this artifact.


## v2 executed evidence and unverified integration

Layer A: 171 PASS, no failures/errors/skips. Real Work filesystem: three PASS
(actual standard /var/tmp read-only capacity; actual literal modes/symlink
rejection; strict extracted-package modes), two SKIP because no secondary
synthetic UID/GID is mapped. The 176 collected tests have no failures/errors,
but the overall all-contract gate is **blocked**, not PASS. The runner returns
exit 2 and `passed: false`, `test_execution_successful: true`,
`privileged_execution_ready: false` for that explicit environment gap.
No representative Ubuntu container, disposable VM, systemd/Podman transaction
or new owner-host test was performed. Current helpers/policies/units/runtime
compatibility remain within the earlier owner's evidence only. A final fresh
ZIP extraction is checked against the included deterministic machine report
before publication; independent review remains pending.
