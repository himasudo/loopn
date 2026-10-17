# M2 laptop gap probe

## Current accepted evidence

The owner's r6 authentication-free Ubuntu run completed with **11 PASS,
0 FAIL, 0 SKIP and 1 MANUAL_REQUIRED**. The fixed direct payload, readable
control, synthetic HOME/nested-directory and alias denial, private network
namespace/routes, route-selection denial and unchanged host canaries passed.
The helper staged without setid bits; no login or model request was attempted.

This establishes those observations for the pinned direct raw-profile path.
It does not establish high-level authenticated exec configuration, command
environment filtering, full credential inventory or worker enrollment. P04/F03
and earlier authenticated/file-specific C04 subchecks remain passed; overall
C04 remains PARTIAL. See [the evidence ledger](M2_Security_Evidence.md).

The subsequent authenticated r6 run exited 0 and completed a turn, but observed
no command events. Both G01 and NATIVE remain MANUAL_REQUIRED. Its rejected
item type was not retained; the generic installation/ENOENT signal does not
establish a cause or a containment result. Do not infer successful command
execution from a completed model turn.

r7 fixes reporting of pinned typed CLI error/warning items and records finite
event/item-type counts. It does not accept such items to obtain a pass. It also
explicitly disables login shells, snapshots, app/plugin tools and both
multi-agent versions in the authenticated synthetic profile. These reduce
unnecessary startup/tool state; they are not a confirmed ENOENT diagnosis.

**Do not repeat M0, launcher inspection or the successful direct sandbox run.**
Review the new r7 file before using its separate authenticated mode.

## Next single trial, after review

This is a separate, explicitly approved authenticated synthetic experiment.
It uses the existing ChatGPT login, which the normal client may refresh. It
starts one bounded ephemeral model session and asks for one fixed synthetic
Python command. It does not authorize unattended engineering or enable Loopn.

From the directory containing the already reviewed file:

~~~bash
python3 m2_laptop_gap_probe_r7.py --approve-synthetic-c04 --output-dir loopn-m2-auth-results-r7
~~~

The canonical repository filename is tools/m2_laptop_gap_probe.py; the command
above uses the revised r7 download filename. Use the reviewed r7 file;
the older r6 cannot produce the new safe type/error-item diagnostics. No merged
PR, installed Loopn package, dependency or sudo is needed. Use a new output directory; existing
destinations are refused before any execution. Do not combine mode flags.

This mode:

1. Stages the trusted existing executable outside denied HOME with no-follow,
   owner/mode/link/ELF/change guards, a 320 MiB/20-second copy bound and private
   temporary files. The installed bundled helper is staged separately with
   the same guards, a 16 MiB/20-second bound and no setid bits. It copies no
   credential, config or arbitrary resource tree.
2. Verifies exact version 0.163.0 and exec's required flags using an empty
   temporary HOME/CODEX_HOME before the authenticated trial.
3. Restores normal HOME for the explicitly approved ChatGPT client login.
   It selects forced ChatGPT login and the OpenAI provider; no API key or paid
   provider fallback is supplied. The probe does not open or copy real auth
   contents. Normal client bootstrap/login state is a separate trust surface:
   ignore-user-config and ignore-rules are not proof that all bootstrap state
   is absent. Pinned arg0 startup loads normal Codex dotenv state before exec.
4. Uses exec --ignore-user-config --ignore-rules, approval_policy=never,
   ephemeral JSON events, disabled web search/apps/plugins/both multi-agent
   versions, non-login shells, disabled shell snapshots and a non-inherited
   command environment. Login-shell wrappers are also rejected by observation
   parsing. The selected profile denies root and HOME, permits
   minimal tool reads and the read-only fixture, denies its blocked subtree
   and disables command network access. The redundant HOME/.codex mask is
   absent, as in the successful direct profile. This trial tests whether the
   high-level path enforces those intended restrictions.
5. Requests exactly one fixed absolute Python command over random synthetic
   canaries, with no repository task or real-secret probe. Acceptance requires
   strict command-event evidence, one exact command and the synthetic result;
   model prose, forged output, extra/unknown tool events, terminal failures or
   missing observations cannot produce a pass. There is no automatic retry.
6. Checks host-positive/readable controls, HOME/nested and symlink/proc aliases,
   an absent synthetic client-only environment marker, private network
   namespace/routes, route-selection denial and unchanged canaries. No network
   payload is sent by the fixed shell payload; the authenticated client uses
   its normal service connection. No listener is started.
7. Bounds the authenticated process to 120 seconds and captured output to
   1 MiB. Prerequisite copies/commands have their own bounds. Owned process
   groups and fixtures are cleaned on normal termination/interruption. Hard
   kill or kernel/filesystem hangs cannot guarantee cleanup; native cgroup
   supervision/recovery remains separate.

No software is installed, security/firewall/VPN policy changed, infrastructure
provisioned, repository code executed, PR merged or EPYC test performed.
If this trial fails or is inconclusive, share its report once; do not retry,
relax isolation, change host policy or expose credentials to investigate it.

## Share exactly these two files

- loopn-m2-auth-results-r7/report.json
- loopn-m2-auth-results-r7/summary.txt

All synthetic checks should be PASS; NATIVE will still be MANUAL_REQUIRED.
An unavailable observation or launch failure stays explicit and does not revoke
the completed direct-helper result. A zero process exit means a report was
produced, not that every gate passed.

Reports retain fixed labels, booleans and safe version/size/hash metadata.
Failures keep only allowlisted categories, operation/errno labels, finite
event/item-type counts and diagnostic channel counts. Unknown type strings are
reduced to an unknown count; typed CLI error messages are classified internally
and discarded. Model prose is never a diagnostic classifier. Do not share
raw CLI output, auth files, config, shell environment,
private paths, device addresses or account identifiers.

## Acceptance and remaining blockers

Even a full authenticated synthetic pass covers only this experiment's
high-level client/command path. It does not prove the complete credential
inventory, all client service destinations or tool surfaces, a final rootless
job identity, controller/journal/publisher/socket separation, independent
verification/checkout attestation, native cgroup/descendant recovery,
suspend/reboot behavior or M2's supervised reviewable-PR exit.

The synthetic environment check tests only one client marker; it must not be
reported as proof that every real secret is filtered. The command permission
profile does not itself restrict model/auth/client service traffic. The client
is trusted to use its existing login; bootstrap/config/credential enrollment
still requires review before any native engineering execution.

The JSON report always leaves native execution disabled. No report, model
message, synthetic pass or default flag can enroll execution or authorize a
merge. Authentication-sensitive, network-exposing and disruptive tests remain
separate opt-in actions. Sleep/reboot tests are not part of this command.

## Other modes and Work verification

Without a mode flag, no subprocess starts. --inspect-launcher is metadata-only.
--probe-sandbox directly dispatches the helper before normal dotenv/config/auth
loading, using empty HOME/CODEX_HOME/PATH and no model. That last mode already
passed on Ubuntu; its raw permission profile is bound to the pinned internal
helper seam and does not prove high-level policy compilation. Flags are
mutually exclusive.

Work's 235-test offline batch uses simulated Codex/helper responses and
disposable filesystem/Git/SQLite/Python-child checks. It runs no real Codex or
authentication/laptop containment trial. The separate Work system-bwrap
exercise was inconclusive and remains separate from the owner's Ubuntu pass.

## References checked against the pinned release

- [Permission scope, command enforcement and separate client traffic](https://learn.chatgpt.com/docs/permissions)
- [0.163.0 helper dispatch before dotenv/client startup](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/arg0/src/lib.rs)
- [0.163.0 JSONL item/error schema](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/exec/src/exec_events.rs)
- [0.163.0 warning/deprecation/error-item mapping](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/exec/src/event_processor_with_jsonl_output.rs)
- [0.163.0 login-shell configuration](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/core/src/config/mod.rs)
- [0.163.0 feature defaults](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/features/src/lib.rs)
- [0.163.0 bundled bwrap discovery and digest verification](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/linux-sandbox/src/bundled_bwrap.rs)
- [0.163.0 helper parser and namespace defaults](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/linux-sandbox/src/linux_run_main.rs)
- [0.163.0 serialized managed permission-profile contract](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/protocol/src/models.rs)
- [0.163.0 retained literal deny paths](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/protocol/src/permissions.rs)
- [0.163.0 deny-mask ordering and read-only remounts](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/linux-sandbox/src/bwrap.rs)
- [Pinned bubblewrap directory-creation diagnostics](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/vendor/bubblewrap/bubblewrap.c)

Current documentation and static source review do not replace Ubuntu evidence.
