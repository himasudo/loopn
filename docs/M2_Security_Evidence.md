# M2 security evidence

Updated 17 October 2026. This ledger distinguishes actual Ubuntu checks from
Work tests and preserves the scope of each result. It is a status record, not
an executable enrollment grant. Native execution remains disabled.

## Completed on the owner's Ubuntu laptop

| Check | Status | Evidence and scope |
| --- | --- | --- |
| P04: bounded rootless container start | PASS | Owner confirmed the corrected validator passed on Ubuntu. The later conversation records 27 PASS, 0 FAIL and 2 SKIP. This supersedes P04 in the earlier saved report; it establishes the synthetic Alpine fixture, not the eventual Codex runtime. |
| F03: unmounted host-file canary | PASS | Owner confirmed the controlled canary test passed after that fix. It establishes that the unmounted synthetic host file was inaccessible in that fixture. It is distinct from a credential mounted for an authenticated client. |
| C04: authenticated Codex and shell | PASS within scope | Earlier supervised Codex 0.163.0 session authenticated, executed the shell probe, and denied a synthetic file while the same probe could read its host positive control. No real credential contents were read or shared. |
| C04: specific auth/config and symlink denial | PASS within scope | Synthetic probes for file-specific auth/config denial and a symlink access path passed. These are meaningful partial credential-isolation evidence. |
| C04: directory-wide denial | INCONCLUSIVE | Denying the Codex directory also prevented the executable under its standalone installation from launching. No shell probe ran in that attempt; this is neither a denial success nor evidence that credentials were exposed. |

Provenance: the owner's correction in this session and the later recorded
validation/C04 conversation results. The saved `report(3).json` predates those
results. The later raw JSON/C04 transcript is not attached to this repository;
no missing raw artifact turns an already reported pass back into a failure.
No usernames, device names, addresses, auth files or token material are needed
to preserve these results.

## Outstanding integration evidence

| Gate | What remains |
| --- | --- |
| Complete credential boundary | A working pinned native profile must let the model client authenticate while command/file tools cannot read the full credential-bearing scope or alternate paths. Resolve the directory/executable conflict and retain positive controls. Do not read real secrets to prove denial. |
| Command network boundary | Prove host, controller, LAN, tailnet, DNS and internet egress are denied for commands while the authenticated model client retains only its reviewed transport. The earlier offline Alpine network test does not establish this mixed network profile. |
| Controller and identity separation | Establish the actual job identity, exposed mounts/environment/sockets and inability to access the controller journal/publisher credentials. Existing fixture isolation remains credited. |
| Native process recovery | Confirm owned Codex/container descendants stop before source freeze and reconcile after interruption. Existing synthetic container cleanup is not a native Codex lifecycle result. |
| Pinned integration compatibility | Exercise the exact enrolled invocation, source export and independent verifier; flags and normalized fixtures alone are not runtime evidence. |
| M2 exit | One supervised real task produces the exact verified tree and reviewable PR, with complete exact-revision CI and no merge or credential exposure. |

Sleep/reboot trials remain deliberate owner actions. Cost/entitlement and image
provenance retain their own evidence requirements. None of these gates removes
credit for P04/F03 or the successful C04 subchecks.

## Avoiding redundant laptop work

Continue CI collection, history import and deterministic fault tests in Work
without laptop access. Do not rerun the full M0 validator or repeat the passed
file/symlink probes merely to refresh this ledger. Any further laptop command
must target a named remaining gate, use disposable synthetic inputs, bound
execution and output, and distinguish an inconclusive launch from a tested
denial. Authentication-sensitive, network-exposing and disruptive trials remain
explicitly opt-in. A synthetic or partial pass cannot enable the native adapter.

The [single opt-in probe](M2_Laptop_Gap_Probe.md) now targets the directory-wide
launcher conflict and mixed model/command profile. It is prepared for independent
review, not run in Work. Its temporary synthetic controls use that new profile;
P04/F03 and the old file-specific C04 checks are not rerun. Other native gates
remain scoped to the eventual enrolled runtime.

The subsequent uploaded gap report stopped at `unsupported_native_executable`
with MANUAL_REQUIRED before any CLI/authenticated turn. Its empty evidence
object cannot distinguish size, link-count, type or permission admission.
This is not a failed credential-isolation check. The diagnostic revision adds
metadata-only inspection; it preserves the existing copy/trust limits and does
not change P04/F03/C04 acceptance.

The subsequent read-only Ubuntu report resolves the admission issue: its only
blocking reason is `exceeds_temporary_copy_limit`, with size 296,865,480 bytes
against the old 268,435,456-byte budget. Regular-file, trusted-owner,
non-group/world-writable and single-link checks passed. The temporary disk-I/O
budget is corrected to 320 MiB. No machine isolation failure or C04 verdict is
inferred, no prior check is revoked, and native execution remains disabled.

The next Ubuntu opt-in run passed copying, exact-version detection and required
exec-help checks, then returned exit code 1 with bounded_outcome=ok and an
unknown diagnostic hint. This shows a bounded invocation failure, not its
cause. Authentication/model-request and command-start status are unestablished;
there is no new credential-isolation verdict. The r4 revision retains only
fixed diagnostic categories and event flags for a future explicitly approved
trial. It changes no runtime/security setting, makes no automatic retry, and
cannot reconstruct or certify the failed run from discarded logs. The original
P04/F03 passes and partial C04 evidence remain credited.

The r4 report now records sandbox_startup_failed, zero stdout and no JSON
thread/turn/command events. It confirms pinned version/help prerequisites but
does not establish an authenticated request or the actual native cause. Exact
upstream inspection identified a tool defect: staging the executable alone
omits relatively discovered installed bwrap resources. The trusted helper is
now staged separately with unchanged trust guards, a 16 MiB bound and all
setid bits stripped. That static defect is not yet proof of the laptop cause.

The next requested local action is one authentication-free direct sandbox-helper
probe using empty temporary CODEX_HOME/PATH, no host/setuid helper fallback,
and the pinned restricted raw permission-profile contract. Results are scoped
to that direct enforcer; they cannot prove client authentication, client
environment filtering, actual high-level policy compilation or native runtime
acceptance. Failed namespace/integrity observations will remain unresolved
without installing software or changing host policy. No new owner result is
claimed from Work fixtures and no further authenticated retry is requested now.

The r5 owner report confirms the installed helper was present/staged without
setid bits. Its authentication-free direct invocation still exited 1 with no
stdout and a generic sandbox signal; the 64-byte stderr was not retained.
No denial result or authenticated request is inferred. Its kernel integer
values do not prove an AppArmor restriction or justify a policy change.

Pinned-source review established a probe policy defect: redundant HOME and
HOME/.codex literal denies produce parent-first read-only masking before the
child mount target is created. r6 uses only the already-denied HOME, keeping
credential descendants denied and retaining all existing canary/network/namespace
acceptance. This source-derived explanation is consistent with the report;
the discarded native error cannot be reconstructed as confirmed evidence.
Operation and errno-text signals are now allowlisted, with no raw paths or
messages retained. Work's independent system-bwrap mount exercise was
inconclusive and does not establish this fix on Ubuntu. P04/F03 remain passed,
C04 remains partial and the native adapter stays disabled.
