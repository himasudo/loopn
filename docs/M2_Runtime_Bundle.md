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

## Why a local inventory is needed

Work has the actual r9 B00 pass and earlier checks, but has no access to the
installed Code Mode host's bytes, size, location class or digest. Those cannot
be inferred from the successful direct Python preflight or copied CLI hash.
The inventory obtains just those prerequisite observations without another
CLI, login, model turn, sandbox test or paid service.

The inspected paths are only the trusted native CLI and the resource/sibling
candidates for bwrap and codex-code-mode-host. No directory is enumerated and
no arbitrary package manifest, dotenv, auth file, config or environment
inventory is opened. Up to five admitted binaries are hashed, with fixed
per-component caps, a 1 GiB aggregate read cap and a checked 30-second deadline.
The same blocking-filesystem limitation applies. Nothing is copied or run.

Reports contain fixed role/layout labels, public binary digests, byte sizes,
ELF architecture and safe metadata flags. They contain no private paths,
owner/device/account IDs, IPs, hostnames, credentials, raw errors or binary
content. A reported candidate is not a signed release/version-pairing verdict.

## One command after independent review

Save the supplied standalone file as m2_laptop_gap_probe_r11.py, then run:

```bash
python3 m2_laptop_gap_probe_r11.py --inspect-runtime --output-dir loopn-m2-runtime-inventory-r11
```

No merged PR, package installation, sudo, service, new login or second script
is required. Use a new output directory; existing results are refused. This
mode is mutually exclusive with every execution mode. Use only this inventory
command; earlier authenticated commands remain on hold.

Share only:

- loopn-m2-runtime-inventory-r11/report.json
- loopn-m2-runtime-inventory-r11/summary.txt

R00 PASS means a complete supported candidate set was observed with one
architecture and no differing candidate hashes. Missing, unreadable, changed,
unadmitted, expired or ambiguous candidates remain MANUAL_REQUIRED. Unknown
architecture consistency is null rather than a false unsafe-machine claim.
The script does not select a candidate for execution. Unsupported layouts
remain unknown; no broad search, fallback, install or host security change is
attempted. CLI version is not rechecked by executing it.

This leaves P04/F03, prior C04 subchecks, r6/r8 and r9 B00 credited. It cannot
complete C04, establish selected model/tool dispatch, enroll a worker or prove
credential/network/descendant isolation. After examining the safe report, Work
can prepare the actual reviewed artifact pins and identify any remaining
controlled runtime experiment. No owner-created manifest is requested.

## Source review and tests

Pinned source installs a restricted V8 helper/tool global surface and rejects
module imports. No Node filesystem/network API is installed in the reviewed
surface. Those facts are not proof of native V8 containment or of the actual
installed binary's behavior. The host defaults to stdio; other listeners and
telemetry need explicit options. Its normal client launcher creates a separate
process group and scrubs only defined environment keys, so owned CLI-group
cleanup cannot certify all native descendants. Review the final container/
cgroup, credentials, network, IPC and tool-dispatch boundaries before launch.

The full offline Work batch passes 320 tests: all 275 prior cases, including
all 40 unchanged M1 cases, and 45 new file-custody/inventory cases. Synthetic ELF fixtures
are never executed. Codex, model/auth requests, container isolation and the
actual Ubuntu inventory are not exercised by Work. Source hashes and pinned
upstream identities are in M2_Runtime_Verification.json.

Primary source files, all at rust-v0.163.0 in openai/codex:

- [InstallContext and host lookup](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/install-context/src/lib.rs)
- [V8 global installation](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/code-mode-runtime/src/runtime/globals.rs)
- [Static/dynamic module import rejection](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/code-mode-runtime/src/runtime/module_loader.rs)
- [Host transport and telemetry options](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/code-mode-host/src/main.rs)
- [Client-side host launch](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/code-mode/src/remote_session/connection.rs)
