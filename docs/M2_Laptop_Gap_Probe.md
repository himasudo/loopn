# M2 laptop sandbox diagnosis

P04 and F03 already passed on Ubuntu. The earlier authenticated, file-specific
and symlink C04 checks remain credited. Do not rerun M0 or refresh those passes.
The directory-wide/model-command integration gate remains partial.

## Current result and correction

The r4 owner report confirms the pinned executable was copied and its version
and exec flags were verified. The next invocation exited 1 with a sandbox-startup
signal, zero stdout and no observed JSON thread/turn/command events. Authentication
and model-request status remain unestablished. A category signal is not a root
cause or a successful denial result.

Static inspection of exact upstream 0.163.0 found a concrete staging omission:
the executable-only copy drops access to relatively located codex-resources/bwrap.
The revised tool copies only that existing installed helper, with the same
owner/mode/link/no-follow/ELF/change checks and an independent 16 MiB/20-second
copy bound. It does not copy a directory, config, auth file or arbitrary resource.
Destination files use mode 0500, stripping all setuid/setgid bits. Codex's own
compiled helper-digest check remains active where present.

This omission can explain a standalone-install failure. The uploaded report
does not yet prove that the laptop has the expected helper or that the host
will permit it. Do not conclude that Ubuntu/AppArmor is the cause, disable a
policy, install anything or retry authentication merely from this signal.

The earlier 283.1 MiB executable remains supported within the bounded 320 MiB
copy budget; trust gates remain in force. No launcher-metadata rerun is needed.

The r5 Ubuntu report confirms the installed helper was found and staged without
setid bits. Its direct invocation still exited 1, with zero stdout and a 64-byte
sandbox error. Authentication was not attempted. The observed integer policy
controls do not establish a host policy failure; no AppArmor or sysctl change
is warranted from this report.

Further exact-source review found another concrete probe defect: both modes
explicitly denied HOME and its already-denied .codex descendant. Version 0.163.0
keeps those two literal masks, creates the parent mask first, and makes it
read-only before attempting the child mount target. That sequence can fail
during directory creation. r6 removes the redundant .codex mask while retaining
the entire denied HOME, root deny, minimal tool reads, read-only fixture,
blocked fixture subtree and restricted network/namespaces. No descendant is
reopened. Credential and alias canaries retain the same acceptance conditions.
The precise discarded laptop error remains unconfirmed; the source-derived
explanation is consistent with the report, not a retroactive native pass.

Failures now include only allowlisted operation and errno-text labels as well
as the existing categories. For example, a private-path mkdir error can become
create_directory plus EROFS; its message, path and identifiers are discarded.
This avoids another opaque generic error while preserving privacy. Work's
system-bwrap namespace exercise was inconclusive and is not laptop evidence.
The direct mode records exec_flags_confirmed as null/not applicable; it does
not rerun exec-help or revoke the previously verified flag compatibility.

## Run the authentication-free check once after review

Download the standalone reviewed script; no merged PR, installed Loopn package,
dependencies, sudo or container image is needed. From its directory:

~~~bash
python3 m2_laptop_gap_probe.py --probe-sandbox --output-dir loopn-m2-sandbox-results-r6
~~~

The downloadable file may have a revision suffix; use that exact filename in
the command supplied with the download. Use a new results directory. Existing
destinations are refused before any execution.

This mode does the following:

1. Validates/stages the trusted native executable and installed bundled helper
   in a private disposable fixture outside the real HOME. A missing or unsafe
   helper stops the check; no system helper is adopted as a fallback.
2. Checks the pinned 0.163.0 version with a fresh empty temporary CODEX_HOME.
   No login-status call, normal Codex-home/config/dotenv lookup or model call is
   requested. The pinned arg0 sandbox-helper dispatch runs before dotenv,
   configuration and authentication loading.
3. Invokes that directly dispatched helper once, with a pinned managed,
   filesystem-restricted/network-restricted profile and one fixed absolute
   Python command. An empty private PATH prevents host bwrap/setuid fallback.
   It uses neither the normal exec/session path nor a prompt. No legacy
   Landlock, skipped proc isolation, inherited PID namespace, disabled sandbox
   or policy relaxation is selected.
4. Uses random synthetic canaries under the existing Codex home and a nested
   fixture. Host-readable positive controls establish existence. The payload
   tests HOME/nested-directory denial, direct/symlink/proc-root aliases, a
   readable fixture control and unchanged host canaries. Real credential
   contents are never opened or copied by the probe.
5. Observes private network namespace/routes and one UDP route-selection
   denial to a documentation address, with no send/sendto, listener or network
   payload. This is a direct command-network observation, not proof of model
   transport, every egress path, or the future enrolled worker.
6. Reads only three fixed public integer namespace-policy controls when
   available. Values are context, not an enforcement verdict: an AppArmor-related
   value alone does not establish whether this executable is blocked.
7. Requires one strict synthetic result, bounds the helper to 20 seconds and
   captured output to 1 MiB, and cleans its fixtures/owned process group on
   normal termination or interruption. A hard kill or kernel/filesystem hang
   cannot guarantee cleanup; native cgroup recovery is a separate gate.

Environment-filtering acceptance is intentionally omitted in this direct mode:
there is no authenticated model-client environment to separate. A successful
payload is reported as a direct helper result, never as full C04 or enrollment.

The other modes remain separate: no flag starts no subprocess;
--inspect-launcher observes metadata only; --approve-synthetic-c04 opts into a
bounded authenticated synthetic session using the existing ChatGPT login.
Flags are mutually exclusive. **Do not rerun the authenticated mode now.**
That later mode may use/refresh the normal client's login and normal bootstrap
state; the direct check does not validate its full credential/environment
inventory. There is no paid API/provider fallback or automatic retry.

## Share only these results

Attach:

- loopn-m2-sandbox-results-r6/report.json
- loopn-m2-sandbox-results-r6/summary.txt

They contain fixed labels, booleans, safe size/version/hash metadata and bounded
integer kernel context. Failures retain fixed category/subreason signals and
event flags; raw messages, paths, commands, outputs, IDs and private values are
discarded. A signal match is not a confirmed cause. Never share auth files,
config, shell environment, raw Codex logs, device addresses or account names.
A zero exit means the report was produced, not that all gates passed.

## Acceptance and remaining blockers

Even a full direct synthetic pass does not prove authentication or the mixed
model/command profile, the full credential inventory, client config/rule
isolation, final rootless worker/job identity, controller/journal/publisher
socket isolation, independent native verification, cgroup stop/recovery,
suspend/reboot behavior or M2's supervised reviewable-PR exit. Its raw permission
profile is bound to this internal 0.163.0 helper seam, not an enrollment grant
or proof that a higher-level configuration compiled to the same policy.

A missing/untrusted helper, namespace denial, integrity failure, unsupported
policy or unavailable observation remains explicit. No automated install,
security-policy change, retry, alternate sandbox or worker enrollment follows.
The single local check is necessary because Work cannot inspect the installed
package or kernel enforcement. P04/F03 and older C04 subchecks remain credited.

Work tests use simulated Codex/helper results and disposable filesystem/Python
child checks. They execute no native Codex, authentication experiment, Podman,
repository code or laptop containment trial. See M2_Security_Evidence.md.

## References checked against the pinned release

- [Permission-profile scope and Linux enforcement](https://learn.chatgpt.com/docs/permissions)
- [0.163.0 helper dispatch before dotenv/client startup](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/arg0/src/lib.rs)
- [0.163.0 bundled bwrap discovery and digest verification](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/linux-sandbox/src/bundled_bwrap.rs)
- [0.163.0 helper parser and namespace defaults](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/linux-sandbox/src/linux_run_main.rs)
- [0.163.0 serialized managed permission-profile contract](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/protocol/src/models.rs)
- [0.163.0 retained literal deny paths](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/protocol/src/permissions.rs)
- [0.163.0 deny-mask ordering and read-only remounts](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/linux-sandbox/src/bwrap.rs)
- [Pinned bubblewrap directory-creation diagnostics](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/vendor/bubblewrap/bubblewrap.c)

Current documentation and static source review do not replace actual Ubuntu
runtime evidence.
