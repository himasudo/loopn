# M2 runtime bundle and read-only inventory

Updated 18 October 2026. Native execution remains disabled. This increment
implements checked runtime-file custody inside the approved architecture;
it does not enroll a worker or repair the authenticated r9 failure.

## Implemented in Work

loopn/engineering/runtime.py requires a reviewed RuntimeManifest with exactly
three binary roles, declared CLI version 0.163.0, ELF architecture, byte sizes
and SHA-256 pins. Relative source paths are explicit controller policy, not
agent-selected discovery. The manifest identity also binds the output layout:

| Role | Fixed detached output |
| --- | --- |
| Codex | codex |
| Linux sandbox helper | codex-resources/bwrap |
| Code Mode host | codex-code-mode-host |

The host is deliberately beside the CLI. Pinned InstallContext can classify an
arbitrary detached executable as Other, where package-resource lookup is not
available and the host fallback uses the executable's directory. No package
manifest, arbitrary resource tree, auth/config file or installer is copied.

RepositoryProfile.runtime_bundle_digest is optional. Without it, existing
policy documents/identities remain byte-for-byte equivalent. Setting/changing
it changes the policy digest; staging refuses an older or mismatched frozen
attempt before file access. Policy data is not itself a human approval, and
the trusted controller must still admit an attempt through the journal.

The stager requires trusted no-follow directories and a private destination
parent, pins all source descriptors, then verifies size/hash/basic ELF header
and stable metadata while copying. It rejects linked, writable, privileged,
untrusted or mismatched sources. Output is owner-only, read/execute, with an
exclusive new destination. Checked reads/writes share a 30-second deadline and
component caps of 320 MiB for Codex/host and 16 MiB for bwrap. Kernel/filesystem
hangs are not bounded by a userspace clock. Work's world-writable checkout
ancestor is intentionally refused; positive tests use private temporary HOME
subdirectories without opening any existing HOME file.

Failure and interruption remove only fixed owned names through pinned
descriptors. Directory replacement or uncertain cleanup returns owned-cleanup
required and preserves unrelated data. SIGKILL may leave a private partial
bundle; no complete receipt exists and an existing destination is never
silently overwritten or adopted. Reconciliation is required before reuse.

A RuntimeStagingReceipt binds the manifest, repository policy, exact envelope
and observed artifact tuples. It has no native/sandbox acceptance bit and
NativeCodexAdapter continues to refuse execution. The receipt is not a
signature, runtime compatibility proof, immutable image, mount recipe or
attestation about later file state. A future image must establish its own job
identity, file access/modes, dependency closure and digest. Staging does not
defend a compromised controller or same-UID host.

## Completed r11 inventory and lookup correction

The owner supplied the actual r11 report and summary. Both entries are
MANUAL_REQUIRED: R00 and NATIVE. Within that partial inventory, the CLI hash
matches earlier runs and the sibling Code Mode host was observed as a trusted,
single-link, nonprivileged x86_64 ELF file of 74,277,776 bytes, SHA-256
8724d73ec190536233ab4628d24a071bfbcf27e5124f08fe35129f26fe48b916.
These are owner-reported metadata/hash observations, not new execution passes.
The [evidence record](M2_Runtime_Evidence.json) includes both artifact hashes.

r11 inspected two bwrap candidates and reported both absent. It mistakenly
omitted the parent-resource candidate already present in the successful
stage_sandbox_companion function and pinned 0.163.0 bundled_bwrap.rs. This is
a confirmed validator coverage defect; actual current helper presence at that
third path is not yet observed. Earlier staged-helper hashes and passes remain
credited. The report does not establish system-wide helper absence or the cause
of r9's authenticated ENOENT. Do not repeat the r11 command or its CLI/host reads.

r12 shares sandbox_companion_candidates between the existing stager and the
inventory. It preserves the original three-path order: resource beside the
CLI, resource beside its parent directory, then sibling bwrap. The same trust
roots and file/owner/mode/link guards apply. No PATH/system-bwrap, arbitrary
repository, Bazel, environment-derived or broad-search fallback is added.
Full inventory mode now knows six candidate binaries, but no full rerun is
requested. The helper-only supplement inspects only those three bwrap paths;
CLI metadata is checked to resolve the trusted installation, but CLI/host
contents are not opened or hashed. Each helper remains capped at 16 MiB;
the shared 30-second checked deadline and 1 GiB aggregate ceiling remain.
Kernel/filesystem hangs are not interruptible by that userspace deadline.

Reports contain fixed role/layout labels, public binary digests, byte sizes,
ELF architecture and safe metadata flags. They contain no private paths,
owner/device/account IDs, IPs, hostnames, credentials, raw errors or binary
content. A reported candidate is not a signed release/version-pairing verdict.

## r12 completed: inventory closed

The owner supplied r12: **R01 PASS, NATIVE MANUAL_REQUIRED**. The omitted
parent-resource bwrap is observed as a trusted, single-link, nonprivileged
x86_64 ELF file of 529,776 bytes, SHA-256
77360cb751ccedc5971391444ac86a8a33c15b04d6b4a6fe45f5d25496e62c4c.
It matches the helper digest from the earlier successful runs. The
[evidence record](M2_Runtime_Evidence.json) retains the new report/summary
digests and exact metadata. No CLI/host content, copy, subprocess, auth or
model request was involved. No further inventory command is requested.

r11 supplies the CLI/host metadata and r12 supplies the helper metadata. This
closes the three-component inventory within that scope; it is not a fresh
single-run bundle attestation or an execution result. r11's original R00
remains MANUAL_REQUIRED and runtime_bundle_verified remains false. Actual
staging reopens and checks exact bytes against the pins; changed installed
bytes are refused. C04 remains PARTIAL and NATIVE remains MANUAL_REQUIRED.

The command below is retained only as historical provenance. **Do not rerun**:

```bash
python3 m2_laptop_gap_probe_r12.py --inspect-helper --output-dir loopn-m2-helper-inventory-r12
```

R01 PASS is explicitly helper-only, with inventory_roles [bwrap]. No candidate
is selected for execution. Work has compared the helper digest/architecture
with the retained r9/r11 evidence; they match. P04/F03, prior C04 subchecks,
r6/r8 and r9 B00 remain credited. This cannot complete C04, establish selected
model/tool dispatch, enroll a worker or prove credential/network/descendant isolation.

## Runtime configuration implemented

policy/runtime/codex-0.163.0-linux-x86_64.pins.json now contains the three
observed binary roles, hashes, byte sizes and declared CLI version/architecture.
It contains no host paths, credentials, repository IDs or execution flag.
This is prepared controller policy for review, not automatic admission of an
owner report or proof of signed release provenance/version pairing.

parse_runtime_pins(raw, source_paths=...) accepts at most 4 KiB of strict JSON
from trusted controller configuration. It rejects duplicate/extra fields,
report schemas, incomplete/untyped components and unsupported values. The
caller supplies all three reviewed relative paths under the trusted install
root; they are not inferred from metadata labels or read from agent content.
The resulting RuntimeManifest flows directly into the existing policy-bound
stage_runtime API. Tests exercise that flow with disposable synthetic bytes.
Actual laptop binaries are not staged in Work.

Paths join the manifest identity, so the project policy and frozen attempt must
match before file access. A new manifest still needs the normal phase/policy
admission; this parser cannot start a process, grant a receipt, enable the
worker, widen an approved phase or approve a merge. There is no new local
command. Remaining integration work is listed in [M2_Completion.md](M2_Completion.md).

## Source review and tests

Pinned source installs a restricted V8 helper/tool global surface and rejects
module imports. No Node filesystem/network API is installed in the reviewed
surface. Those facts are not proof of native V8 containment or of the actual
installed binary's behavior. The host defaults to stdio; other listeners and
telemetry need explicit options. Its normal client launcher creates a separate
process group and scrubs only defined environment keys, so owned CLI-group
cleanup cannot certify all native descendants. Review the final container/
cgroup, credentials, network, IPC and tool-dispatch boundaries before launch.

The full offline Work batch passes 338 tests: all 329 prior cases, including
all 40 unchanged M1 cases, and nine new pin-loading regressions. The prior
lookup regressions preserve the parent-path, ambiguity and untrusted-alternative
checks. Synthetic ELF fixtures
are never executed. Codex, model/auth requests, container isolation and the
actual Ubuntu inventory are not exercised by Work. Source hashes and pinned
upstream identities are in the current M2_Runtime_Verification.json; the
earlier 329-test record remains in M2_Helper_Verification.json and the original
320-test record remains in Git history. The stager calls
the shared candidate function with exactly its existing paths/order; executable
experiment arguments, authentication, payloads and acceptance are unchanged.

Primary source files, all at rust-v0.163.0 in openai/codex:

- [InstallContext and host lookup](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/install-context/src/lib.rs)
- [V8 global installation](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/code-mode-runtime/src/runtime/globals.rs)
- [Static/dynamic module import rejection](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/code-mode-runtime/src/runtime/module_loader.rs)
- [Host transport and telemetry options](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/code-mode-host/src/main.rs)
- [Client-side host launch](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/code-mode/src/remote_session/connection.rs)
- [Three non-Bazel helper candidates](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/linux-sandbox/src/bundled_bwrap.rs)
