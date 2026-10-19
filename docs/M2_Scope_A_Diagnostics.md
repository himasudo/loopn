# Scope A r3 custody diagnostics review

Prepared for independent review only. r2 was authorized and attempted; **r3 is
not authorized for installation, rollback or any other laptop action**. This is
a reporting correction to PR #17, not a redesign or a new security experiment.

## Finding and exact trace

There is exactly one raise site for `UNSAFE_DIRECTORY_CUSTODY`:
`ancestry(path, owners)`. It uses `lstat` on the checked directory and **every**
ancestor. It refuses a non-directory (including a symlink), an owner outside the
unchanged allowed set, or group/other write bits (`0o022`). The only routes are
`read_regular`'s parent check, the fixed prerequisite-program parent loop, and
the fixed installation-target parent loop. These predicates are unchanged.

The r2 main handler discarded the call context, ownership/mode observations and
failed ancestor. Therefore the owner's old report cannot distinguish these
28 call contexts or reconstruct the exact offending directory/condition. Its
no-changes flag is consistent with package validation or preflight stopping
before bootstrap; no particular folder or permission fix is inferred. Checksum
integrity proves file bytes, not safe ownership of their directory ancestry.

The r3 context map below is exhaustive for package validation and preflight.
Every row still applies the original literal-directory/no-group-or-other-write
policy; the owner column specifies the unchanged allowed owners. Each check
includes all ancestors, not just the immediate parent. A stable ID is chosen
before its operation, including resolution/open errors.

| Stage | Stable check ID | Checked object | Allowed owners |
| --- | --- | --- | --- |
| PACKAGE_VALIDATION | `PKG_PLAN_CUSTODY` | Frozen plan parent and every ancestor | Root or invoking operator |
| PACKAGE_VALIDATION | `PKG_INSTALLER_CUSTODY` | Resolved reviewed installer parent and every ancestor | Root or invoking operator |
| PACKAGE_VALIDATION | `PKG_ARCHIVE_CUSTODY` | Frozen source archive parent and every ancestor | Root or invoking operator |
| PREFLIGHT | `PF_OS_RELEASE_CUSTODY` | OS release parent and every ancestor | Root only |
| PREFLIGHT | `PF_PROGRAM_GROUPADD_CUSTODY` | Resolved groupadd parent and every ancestor | Root only |
| PREFLIGHT | `PF_PROGRAM_USERADD_CUSTODY` | Resolved useradd parent and every ancestor | Root only |
| PREFLIGHT | `PF_PROGRAM_USERMOD_CUSTODY` | Resolved usermod parent and every ancestor | Root only |
| PREFLIGHT | `PF_PROGRAM_GETENT_CUSTODY` | Resolved getent parent and every ancestor | Root only |
| PREFLIGHT | `PF_PROGRAM_SYSTEMCTL_CUSTODY` | Resolved systemctl parent and every ancestor | Root only |
| PREFLIGHT | `PF_PROGRAM_SYSTEMD_RUN_CUSTODY` | Resolved systemd-run parent and every ancestor | Root only |
| PREFLIGHT | `PF_PROGRAM_DPKG_QUERY_CUSTODY` | Resolved dpkg-query parent and every ancestor | Root only |
| PREFLIGHT | `PF_PROGRAM_PASSWD_CUSTODY` | Resolved passwd parent and every ancestor | Root only |
| PREFLIGHT | `PF_PROGRAM_PODMAN_CUSTODY` | Resolved podman parent and every ancestor | Root only |
| PREFLIGHT | `PF_PROGRAM_PYTHON3_CUSTODY` | Resolved python3 parent and every ancestor | Root only |
| PREFLIGHT | `PF_PROGRAM_CONMON_CUSTODY` | Resolved conmon parent and every ancestor | Root only |
| PREFLIGHT | `PF_PROGRAM_CRUN_CUSTODY` | Resolved crun parent and every ancestor | Root only |
| PREFLIGHT | `PF_PROGRAM_NEWUIDMAP_CUSTODY` | Resolved newuidmap parent and every ancestor | Root only |
| PREFLIGHT | `PF_PROGRAM_NEWGIDMAP_CUSTODY` | Resolved newgidmap parent and every ancestor | Root only |
| PREFLIGHT | `PF_PROGRAM_NOLOGIN_CUSTODY` | Resolved nologin parent and every ancestor | Root only |
| PREFLIGHT | `PF_NSSWITCH_CUSTODY` | NSS configuration parent and every ancestor | Root only |
| PREFLIGHT | `PF_SUBUID_CUSTODY` | Subordinate user-ID file parent and every ancestor | Root only |
| PREFLIGHT | `PF_SUBGID_CUSTODY` | Subordinate group-ID file parent and every ancestor | Root only |
| PREFLIGHT | `PF_TARGET_CONFIG_PARENT_CUSTODY` | New configuration directory parent and every ancestor | Root only |
| PREFLIGHT | `PF_TARGET_SOURCE_PARENT_CUSTODY` | Installed source directory parent and every ancestor | Root only |
| PREFLIGHT | `PF_TARGET_CONTROLLER_HOME_PARENT_CUSTODY` | Controller home parent and every ancestor | Root only |
| PREFLIGHT | `PF_TARGET_WORKER_HOME_PARENT_CUSTODY` | Worker home parent and every ancestor | Root only |
| PREFLIGHT | `PF_TARGET_WORKER_RUN_PARENT_CUSTODY` | Worker runtime directory parent and every ancestor | Root only |
| PREFLIGHT | `PF_TARGET_SUPERVISION_PARENT_CUSTODY` | Supervision directory parent and every ancestor | Root only |

Two later postflight calls also reach the same helper: `PO_SUBUID_CUSTODY` and
`PO_SUBGID_CUSTODY` (stage `POSTFLIGHT`, root only). Separately authorized
operational deactivation reaches it via `DA_RECEIPT_CUSTODY` (stage
`DEACTIVATION_PREFLIGHT`, root only, exact receipt file mode 0600). They are not
preflight installation acceptance and are not newly authorized. There are no
other callers of `read_regular` or `ancestry` in this installer.

`preflight_runtime` is a different check, `PF_PINNED_RUNTIME_DISCOVERY`. Its
existing source-custody/digest/ELF checks retain their own error family and the
aggregate `RUNTIME_PREFLIGHT_UNAVAILABLE` stop. It cannot be mistaken for
`UNSAFE_DIRECTORY_CUSTODY`. Its four trust roots, candidate order, resolved-root
constraint, all three pinned hashes, and copy-time rechecks remain identical.
It still must pass before the first persistent installation change.

## Shared result contract

`report.json` now uses `loopn.scope-a-result.v2`. Existing scope/action/security
flags remain; additive fields are `stage`, `check_id`, `expected`, `observed`,
`persistent_system_changes_began`, `persistent_installation_state` and
`private_diagnostic_record_created`. A result names the **first** failed check;
it does not continue scanning after rejection. Non-custody errors retain the
same stable call context and generic check-completion evidence; no unsafe
ownership condition is invented when metadata could not be read.

Expected custody conditions contain the required object kind, `ROOT_ONLY` or
`ROOT_OR_INVOKING_OPERATOR`, and false group/other write booleans. Observations
contain object kind, owner-policy match, owner class (`ROOT`,
`APPROVED_NONROOT`, `OTHER`), write booleans and a coarse directory position
(`CHECKED_DIRECTORY` or `ANCESTOR`). File-custody rejection additionally reports
single-link, size-bound and requested exact-mode match booleans. Absolute paths,
actual UID/GID values, full host modes and ancestor depth are not shared.

A metadata syscall failure is `DIRECTORY_CUSTODY_METADATA_UNAVAILABLE` with
`metadata_available=false`; ownership/type/write results are absent, not false
claims of an unsafe configuration. The original fail-closed rejection remains.
The conditions serializer accepts only specific boolean keys and enum values.
Raw `OSError`/other exception messages, filenames, command stdout/stderr,
account names, device identifiers, environment and secrets never enter shared
reports or the sanitized console fallback.

Illustrative synthetic fragment only — **not the diagnosis of the r2 laptop**:

```json
{
  "status": "MANUAL_REQUIRED",
  "reason": "UNSAFE_DIRECTORY_CUSTODY",
  "stage": "PACKAGE_VALIDATION",
  "check_id": "PKG_PLAN_CUSTODY",
  "expected": {
    "object_kind": "DIRECTORY",
    "owner_policy": "ROOT_OR_INVOKING_OPERATOR",
    "group_writable": false,
    "other_writable": false
  },
  "observed": {
    "metadata_available": true,
    "object_kind": "DIRECTORY",
    "owner_matches_policy": true,
    "owner_class": "APPROVED_NONROOT",
    "group_writable": true,
    "other_writable": false,
    "directory_position": "ANCESTOR"
  },
  "persistent_system_changes_began": false,
  "persistent_installation_state": "NO_PERSISTENT_INSTALLATION_STARTED",
  "installation_completed": false,
  "system_changes_may_exist": false,
  "native_execution_enabled": false
}
```

`summary.txt` repeats the stage, ID, expected/observed conditions and change
state. If a new result cannot be created, the console still emits those same
sanitized fields and `result_write_status`. It never prints the private record.
No raw traceback is part of normal caught failure handling. Uncatchable process
termination or a kernel/storage hang can still prevent any record.

## Persistent-change semantics and recovery

`Progress` is memory-only. It grants no permission and adds no probe or command.
Package validation and preflight keep `persistent_system_changes_began=false`.
Immediately before the exclusive bootstrap `mkdir` it becomes null (unknown);
a successful `mkdir` makes it true **before** chmod or the initial receipt.
An exclusive-creation collision is refused without adoption and remains false
for this invocation. Other indeterminate creation errors remain unknown.

| State | Meaning |
| --- | --- |
| `NO_PERSISTENT_INSTALLATION_STARTED` | No installation-path changes began in this invocation; reporting artifacts are excluded. Existing host state has not been certified absent. |
| `PERSISTENT_INSTALLATION_START_UNKNOWN` | Bootstrap was attempted but completion cannot be confirmed. Preserve any private state. |
| `PARTIAL_INSTALLATION` | Bootstrap succeeded and installation did not complete, including failure before a durable receipt. |
| `INSTALLATION_COMPLETED` | Final installed receipt persisted; a subsequent report failure does not downgrade it. Native execution remains disabled. |
| `NOT_AN_INSTALLATION_ATTEMPT` | Deactivation only; changes from that invocation are reported separately. |

The existing intent/observed receipt is preserved for begun installation changes.
A preflight rejection never rewrites a previously read receipt as `PARTIAL`.
The broader `system_changes_may_exist` remains conservative for begun/uncertain
operations, existing deactivation state or a detected configuration/receipt directory; it is not a whole-host audit. No
new rollback, cleanup, adoption, alternate-ID or automatic-retry behavior exists.
No attempt history is inferred from a newly empty package folder.

## Protected local diagnostic record

When failure reporting succeeds, the new result has a root:root 0700
`private-diagnostics` child with a root:root 0600 `diagnostic.json` file. This is
**inside the bundle-side result**, not a new installed system path. It holds the
stage/ID, exact requested/failing directory paths, actual UID/GID and octal mode
or errno/filename metadata when available. It reads no extra file contents and
retains no auth material, process environment, account databases or tool logs.
The record is capped at 32 KiB. No private path is needed in the shared pair.

New directories/files are exclusive and descriptor-relative, using no-follow
opens. Directory inode/custody is checked before root writes. The result stays
root-owned 0700 until all records are written and synchronized; only its shared
pair and outer directory are handed to the operator. The private child remains
root-only. If unsafe result custody or a write failure prevents this, the
original failure context survives in the sanitized console and the tool stops.
An old result (directory, file or symlink) is never replaced. Because the bundle
parent can belong to the operator, this local record can be renamed/deleted by
that owner; it is not an immutable installed receipt or a new trust root.

**Share report.json and summary.txt only**, or the sanitized stop output if
those files could not be made. Do not share the private child, entire result
folder, root receipt or raw logs. No permission repair commands are proposed.

## Existing r2 result and future one-attempt procedure

1. Keep the r2 ZIP, extracted directory and entire old result unchanged. Its
   exact plan identity is `c10fc8f3429dbc16afcd04c13b64e311258db5dfc9fc68834e92cc27a0120906`.
2. Independently review the r3 ZIP hash and **all** internal SHA256SUMS entries;
   extract into a separate new `Loopn_M2_Scope_A_Review_r3` directory, never over
   r2. Do not move old results into r3, delete or rename a result to unlock retry,
   or substitute a newly calculated plan hash for the reviewed literal anchor.
3. **Do not run install/deactivate now.** Prior r2 authorization does not cover
   r3. The exact consolidated command and TTY phrase are frozen in `README.md`;
   they are only for a later explicit authorization of these exact bytes.
4. That single supervised attempt, if approved later, retains the same full
   preflight and bounded Scope A actions. A custody rejection stops with the
   mapped check, observed conditions and explicit no-installation-started state;
   a later failure reports partial/unknown state. No separate diagnostic loop.
5. On any stop, retain records and share only the new sanitized pair or stop
   output. No automatic rerun, rollback, authentication or policy change follows.

## Scope and verification limits

The r3 diff is confined to the standalone setup reporter, focused diagnostics
regressions, frozen plan's installer hash and review documentation/evidence.
All 62 operational file hashes and inner archive/catalogue are unchanged;
production native admission, relay, worker, helpers, image, workflow and runtime
pins are not modified. Default invocation remains inert; no new action flag,
network request, fallback, installed dependency or trust root was added.

Focused Work tests cover all 28 contexts, original rejection predicates,
metadata-unavailable cases, private-data exclusion, protected result records,
pre-existing results, console fallback, bootstrap uncertainty, genuine partial
changes and completed-receipt preservation. The 56 existing Scope A tests remain
byte-identical and are included in the focused batch. No laptop, r11/r12,
554-test, billing, hosted-CI, installation, authentication, native execution or
EPYC validation is claimed or requested. Exact counts/hashes are recorded in
`M2_Scope_A_Diagnostics_Verification.json`.

Primary API references used for this narrow source review:
[Python 3.12 os descriptor/lstat APIs](https://docs.python.org/3.12/library/os.html#os.lstat)
and [Python 3.12 stat predicates/mode bits](https://docs.python.org/3.12/library/stat.html).
The code and Work fixtures, not documentation, establish the reported test results.
