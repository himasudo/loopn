# M2 security evidence

Updated 18 October 2026. This ledger distinguishes actual Ubuntu checks from
Work tests and preserves each result's scope. It is a status record, not an
executable enrollment grant. Native execution remains disabled.

## Completed on the owner's Ubuntu laptop

| Check | Status | Evidence and scope |
| --- | --- | --- |
| P04: bounded rootless container start | PASS | Owner confirmed the corrected validator passed on Ubuntu. The later conversation records 27 PASS, 0 FAIL and 2 SKIP. This supersedes P04 in the earlier saved report; it establishes the synthetic Alpine fixture, not the eventual Codex runtime. |
| F03: unmounted host-file canary | PASS | Owner confirmed the controlled canary test passed after that fix. It establishes that the unmounted synthetic host file was inaccessible in that fixture, distinct from a credential mounted for an authenticated client. |
| C04: authenticated Codex and shell | PASS within scope | Earlier supervised Codex 0.163.0 session authenticated, executed the shell probe, and denied a synthetic file while its host positive control was readable. No real credential contents were read or shared. |
| C04: specific auth/config and symlink denial | PASS within scope | Earlier synthetic file-specific auth/config denial and symlink checks passed. |
| r6 direct sandbox startup | PASS within scope | Owner supplied the r6 report: S00 completed using the pinned 0.163.0 executable and staged bundled helper, without login or model requests. No setid bits were present on the staged helper. This resolves startup for this direct raw-profile path. |
| r6 synthetic filesystem boundary | PASS within scope | Readable control, HOME-directory denial, nested-directory denial, symlink-to-HOME denial, proc-root alias denial and unchanged host canaries all passed. This supersedes the inconclusive earlier direct-directory attempt for this profile. It does not yet prove authenticated high-level exec policy compilation or full credential inventory. |
| r6 direct command-network observations | PASS within scope | Private network namespace, IPv4/IPv6 absence of external routes and UDP route-selection denial passed. No network payload was sent. These observations do not establish authenticated model transport or every possible egress path. |
| r8 named-profile/compiler startup | PASS within scope | Owner supplied the actual Ubuntu r8 report: P00 and the fixed command completed through the pinned 0.163.0 public sandbox CLI with managed requirements, empty temporary HOME/CODEX_HOME and no login/model request. The staged executable/helper hashes match the prior runs; helper setid bits are absent. This establishes this standalone configuration path, not authenticated exec/unified-tool startup. |
| r8 configured filesystem boundary | PASS within scope | Readable control, HOME/nested denial, symlink-to-HOME and proc-root alias denial, and unchanged host canaries passed under the named profile. |
| r8 configured command environment | PASS within scope | The synthetic client-only marker was absent in the command. This is one controlled marker, not a complete real-secret inventory or authenticated-client bootstrap result. |
| r8 configured command-network observations | PASS within scope | Private network namespace, IPv4/IPv6 absence of external routes and UDP route-selection denial passed through the named-profile path. No network payload was sent. Final client/controller/socket/LAN/tailnet isolation remains separate. |
| r9 stdio execution-backend preflight (B00) | PASS within scope | The fixed Python command completed through the pinned native execution backend, acknowledged linuxSeccomp, exited/closed with code zero and passed all eleven synthetic controls. Empty temporary client homes, no model/authentication request and explicit raw permissions; this is separate from r8's managed-profile/compiler result. Host canaries were rechecked before the later authenticated stage. |
| r11 runtime metadata inventory | MANUAL_REQUIRED overall; scoped observations retained | The CLI hash matches earlier runs. The trusted, single-link, nonprivileged x86_64 sibling Code Mode host was observed (74,277,776 bytes). Two helper candidates were absent; the inventory omitted the known parent-resource candidate. No complete helper-absence, runtime/C04 or execution verdict follows. |
| r12 helper metadata supplement (R01) | PASS within metadata scope | The parent-resource helper was observed as trusted, nonprivileged, single-link x86_64, 529,776 bytes. Its digest matches earlier successful runs. No CLI/host bytes were reread and no subprocess, authentication or model request occurred. NATIVE remains MANUAL_REQUIRED. |

The r6 direct report has **11 PASS, 0 FAIL, 0 SKIP and 1 MANUAL_REQUIRED**. The
remaining entry is NATIVE: actual rootless job identity, controller isolation,
enrolled profile, descendant recovery and M2 end-to-end acceptance. Its
authenticated_request_status is not_attempted and native_execution_enabled is
false. **Overall C04 remains PARTIAL**, with the completed subchecks credited.

The newer r8 named-profile report has **12 PASS, 0 FAIL, 0 SKIP and
1 MANUAL_REQUIRED**. P00 plus all 11 synthetic controls passed. Its remaining
entry is NATIVE; authenticated_request_status is not_attempted and
native_execution_enabled is false. This supersedes the pending request to run
the named-profile experiment. It does not establish the exact cause of the
earlier authenticated failures or authorize a retry or worker enrollment.

The separate authenticated r6 report has **2 MANUAL_REQUIRED** entries. The
process exited 0 within its bound and emitted thread/turn start and turn
completion, but no command events. Its generic unexpected-item rejection and
installation/ENOENT signal do not identify the rejected type or the native
cause. There is no new authenticated containment result. The same executable
and helper hashes were confirmed; helper setid bits remained absent. The
successful direct result is retained separately in the machine-readable record.

The owner then supplied the authenticated **r7** report. It also has
**2 MANUAL_REQUIRED**, exit 0 and a completed turn, with no command events.
Its new type counts establish exactly one CLI error/diagnostic item and two
agent-message items; all other tool-type counts and unknown counts are zero.
The existing binary/helper hashes and no-setid staging were confirmed again.
The diagnostic classification remains generic installation/ENOENT; the report
does not establish the exact cause, command execution or a new containment pass.
No earlier pass is revoked. Older authenticated commands remain on hold.

The actual **r9 Ubuntu report** now has **1 PASS and 2 MANUAL_REQUIRED**. B00
credits all eleven model-free backend controls. The later authenticated-stage
process exited zero and completed a turn, but emitted no command events, two
agent messages and one CLI diagnostic item. The normal dotenv absence guard
passed, version/flags and existing executable/helper digests were confirmed,
and helper setid bits remained absent. G01 remains MANUAL_REQUIRED with
authentication not_established. The generic ENOENT cannot identify the failing
component: the old classifier pooled stderr and typed diagnostic messages.
Neither a model-backed command nor a post-authenticated-stage canary verdict
is established by this report. B00's preflight result stays credited. NATIVE
remains MANUAL_REQUIRED and native_execution_enabled is false. Do not rerun r9.

The actual **r11 Ubuntu report** has **2 MANUAL_REQUIRED** and no execution.
Its [runtime evidence record](M2_Runtime_Evidence.json) preserves both original
artifact digests, the CLI/host observations, unknown complete-set architecture
and the absence of CLI/auth/model/copy activity. The host exists in the normal
installation; the detached r9 fixture omitted it, but no report proves that
caused ENOENT. r11's helper lookup missed a third path already used by the
successful stager. That confirmed validator defect does not revoke earlier
helper passes, prove current helper absence or confirm its current location.
Do not repeat CLI/host inventory. r12 shares the existing three helper paths
and supplies a helper-only read mode; no existing execution boundary is relaxed.

The owner has now completed **r12: 1 PASS and 1 MANUAL_REQUIRED**. R01 observes
the previously omitted parent-resource helper, with the exact earlier digest
and matching x86_64 architecture. The [evidence record](M2_Runtime_Evidence.json)
retains both new artifact digests and the exact observation. The combined
r11/r12 metadata inventory is complete; the original R00 stays MANUAL_REQUIRED.
These are observations from two runs, not a contemporaneous full-bundle or
execution attestation. The actual pins are prepared in controller policy and
the strict loader feeds the existing policy-bound stager, which rechecks bytes
at staging time. There is no new local inventory command or authenticated retry.

Provenance: owner-supplied r6, r7, r8 and r9 report.json and summary.txt, with each
scope and reported revision retained separately. Their hashes and safe observations are
recorded in M2_Gap_Probe_Verification.json and M2_Startup_Evidence.json. These are owner-reported runtime
evidence, not a signed runtime attestation or authorization grant. Earlier
P04/F03 and C04 provenance is the owner's correction and recorded conversation;
the saved report(3).json predates those results. No missing raw artifact turns
an already reported pass back into a failure. No private paths, device/account
identifiers, auth contents or raw command logs are needed in this ledger.

## Outstanding integration evidence

| Gate | What remains |
| --- | --- |
| Authenticated high-level command profile | The raw-helper, standalone named profile and r9 model-free execution backend have scoped Ubuntu passes. The later r9 authenticated stage still observed no command, as in r6/r7. Resolve the selected tool runtime and trusted dependency packaging before proposing another authenticated trial. A B00 pass does not certify that higher-level path. |
| Actual runtime dependency enrollment | Metadata inventory is complete across r11/r12; actual hashes/sizes are prepared and consumed through strict controller-policy loading. The helper digest and all architectures match. Review actual manifest/path binding and establish release/ABI/dispatch compatibility for the final native runtime. A custody receipt is not enrollment. No more metadata inventory is requested. |
| Complete credential boundary | Inventory the final client's bootstrap/config/auth surface and alternate access paths without reading real secrets. A synthetic environment-marker denial is not proof that every real credential is absent. The normal authenticated client can load bootstrap state and may refresh its login. |
| Complete network boundary | The direct namespace/route observations passed. Still establish the final worker's host/controller/LAN/tailnet/socket isolation and reviewed model-client transport; a command permission profile does not itself constrain all client service traffic. |
| Controller and identity separation | Establish the actual job identity, exposed mounts/environment/sockets and inability to access the controller journal/publisher credentials. Existing fixture isolation remains credited. |
| Native process recovery | The owned-job journal/protocol now passes Work fault-injection and restart tests: no create/start replay, full-ID cleanup, retained unknown/conflict slots and cancellation fencing. The native transport and cgroup-stop proof remain unavailable. Confirm actual descendants stop in the final enrolled worker before source freeze; these Work results are not native acceptance. |
| Pinned integration compatibility | Exercise the exact enrolled invocation, source export and independent verifier. The pinned direct seam and Work fixtures are not enrollment evidence. |
| Native GitHub and exact CI | Verify repository-limited credentials, actual permissions, checkout attestation and complete exact-revision observations. Fixture publishing/CI results cannot establish these. |
| M2 exit | One supervised real task produces the exact verified tree and reviewable PR, with complete exact-revision CI and no merge or credential exposure. |

Sleep/reboot trials remain deliberate owner actions. Cost/entitlement and image
provenance retain their own evidence requirements. None of these gates removes
credit for P04/F03 or the successful C04/direct-helper/named-profile subchecks.

## Avoiding redundant laptop work

Do not rerun M0, launcher metadata inspection, the completed r6 direct-helper
test or the completed r8 named-profile test. The [probe guide](M2_Laptop_Gap_Probe.md)
now records the r8 command as historical evidence, not a new request. The
[r9 startup guide](M2_Startup_Check.md) now records a completed trial, not a new
command request. Its model-free backend pass need not be repeated. All older
authenticated commands remain on hold. r11 is also complete and must not be
repeated. r12 is also completed: the metadata inventory is closed. There is no
new local command request. Use the actual pins in the implementation and
retain each existing scoped pass. See the three remaining
[M2 implementation blocks](M2_Completion.md). Any later laptop trial must target
the reviewed implementation and a specific unresolved gate, consolidated where
possible; it must not restart the completed feasibility/inventory sequence.
The remaining diagnostic boundary is authenticated client bootstrap and the
exec/unified-tool path. The standalone profile pass alone cannot identify or
repair the earlier ENOENT cause; helper aliases, added runtime read roots,
normal client bootstrap and tool startup differ between these paths. Static
source review is not a runtime result. No unattended engineering or enrollment
follows. Work tests and read-only integration work do not validate Ubuntu.

The pinned debug-sandbox CLI directly uses TokioCommand to launch its sandbox
child. The main exec environment uses LocalProcess and the shared sandbox/pipe
launcher. The standalone stdio exec-server routes process/start through that
same LocalProcess backend, allowing a fixed-command preflight without a model
turn. This source-confirmed path distinction explains why r8 does not establish
that backend's startup; it does not reconstruct the old ENOENT cause.

Normal arg0 startup loads Codex dotenv before exec parses ignore-user-config.
r9 refuses the authenticated stage if that file is present or its metadata is
unavailable, without opening or changing it. An absence check is point-in-time;
it does not defeat a compromised same-UID environment or establish the full
client credential inventory. The obtained B00 pass covers only its explicit
raw backend policy, not named-profile/managed-requirement compilation or worker
enrollment. The [current investigation](M2_Startup_Investigation.md) identifies
the tool's missing Code Mode host staging, but does not attribute the old
ENOENT to it or silently copy/enable another runtime.

The new controller-only runtime stager requires a complete three-component
manifest and matching repository-policy/attempt digests. Its receipt describes
bounded file custody only; real signing/release identity, ABI, model tool mode,
credential/network boundaries and native descendant cleanup remain separate.
No real installed host has been copied or run in Work. The restricted V8 API
and rejected module imports in pinned source do not establish a native security
boundary. The host's separate process group reinforces the open requirement
for ownership and cleanup of the entire enrolled container/cgroup.

## Earlier startup investigation, retained with its limits

- Launcher metadata established that the trusted 296,865,480-byte executable
  exceeded only the old 256 MiB copy budget. The budget became 320 MiB with
  owner/mode/link/no-follow checks unchanged. No machine security failure was
  inferred and the metadata test need not be repeated.
- Earlier bounded invocations returned startup signals without payload events.
  Raw stderr was intentionally discarded; those reports cannot establish an
  exact native cause, authentication outcome or successful denial.
- Exact 0.163.0 source review found executable-only staging omitted the
  relatively discovered bundled helper. Only that trusted helper is now
  copied, bounded to 16 MiB/20 seconds, with setid bits removed and Codex's
  compiled digest check retained where present.
- The r5 helper staged successfully but the direct run failed. Kernel integer
  context did not prove an AppArmor/user-namespace restriction or justify any
  host policy change.
- Pinned source also showed redundant HOME and HOME/.codex masks. Parent-first
  read-only masking can prevent creation of the nested mount target. r6 keeps
  one denied HOME, preserving descendant coverage and all canary/network
  conditions. The actual r6 direct run now passes; this supports the correction
  without reconstructing the old discarded error as a confirmed cause.
- Work's separate system-bwrap mount exercise was inconclusive. Its result
  remains separate from both the 228 passing offline tests and the owner's
  successful r6 Ubuntu evidence.
- The authenticated r6 report exposed missing diagnostic coverage. Pinned CLI
  warnings/deprecations/non-fatal diagnostics can be item.type=error; the old
  reporter ignored those messages and omitted type metadata. r7 retains safe
  finite type counts and fixed error-item categories, keeping such items
  disqualifying for a pass. The old rejected type cannot be reconstructed.
- r7 explicitly disables login shells, shell snapshots, app/plugin tools and
  both multi-agent versions in the synthetic authenticated profile. This
  avoids unnecessary startup/tool state without weakening filesystem/network
  boundaries. It is not claimed as the confirmed cause of the older ENOENT.
- r8 adds the pinned public CLI's named-profile sandbox command as a separate
  model-free diagnostic. Explicit profiles otherwise ignore managed requirements
  by default, so the probe requires --include-managed-config. The bundled helper
  is now mandatory in every executable mode; private empty PATH is required for
  both the client and configured command environment. This removes the prior
  authenticated mode's opportunity to select a system helper. The uploaded
  authenticated reports do not prove that system-helper selection caused their
  failure. The later actual r8 named-profile success is recorded above; it is
  not evidence that an authenticated retry now works.

See the guide's pinned-source references. Current permission documentation
separates sandboxed commands from model/authentication/client service traffic;
those surfaces retain separate acceptance requirements.
