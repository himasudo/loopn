# M2 laptop gap probe

Updated 18 October 2026. The owner has completed the r8 named-profile check on
Ubuntu: **12 PASS, 0 FAIL, 0 SKIP and 1 MANUAL_REQUIRED**. No further laptop
rerun of this completed check is requested. Older authenticated commands remain
on hold. The owner has also completed the distinct
[r9 startup trial](M2_Startup_Check.md): B00 PASS, G01/NATIVE MANUAL_REQUIRED.
All eleven model-free backend controls passed; the later authenticated stage
observed no command. Do not repeat r8 or r9. See the
[current investigation](M2_Startup_Investigation.md). The owner also completed
r11: CLI and sibling-host metadata observed, R00/NATIVE MANUAL_REQUIRED. Its
helper inventory omitted the parent-resource path already used by the earlier
successful stager. The [runtime guide](M2_Runtime_Bundle.md) records that bug and
the completed r12 --inspect-helper supplement: R01 PASS, NATIVE MANUAL_REQUIRED.
Its observed parent-resource helper has the same digest as earlier runs and
supplies the missing size. The CLI/host/helper inventory is now complete within
metadata scope. No new inventory or execution command is requested. Do not
repeat r11/r12, any passed execution check or an authenticated command.

## Accepted evidence

- P04/F03 and earlier authenticated/file-specific C04 subchecks remain credited.
- The actual Ubuntu r6 direct helper passed all 11 scoped checks: the fixed
  payload, positive read, HOME/nested and alias denial, private network
  namespace/routes, route-selection denial and unchanged synthetic canaries.
- The actual Ubuntu r8 named-profile run passed P00 and all 11 synthetic
  controls, including the client-only environment marker. The command ran
  through the standalone profile/configuration compiler with managed
  requirements and empty temporary HOME/CODEX_HOME; no login/model session
  was attempted. Its remaining entry is NATIVE. Executable/helper hashes
  match prior runs, with no staged helper setid bits.
- The authenticated r6 and r7 attempts remain inconclusive. r7 confirms one CLI
  diagnostic item and two agent messages, zero command executions, a completed
  turn and a generic installation/ENOENT signal. No unexpected tool type was
  observed. The exact native cause remains unconfirmed.

Overall C04 is PARTIAL. Native execution and automatic merging remain disabled.
Do not rerun M0, launcher inspection, the passed direct-helper check or r8's
named-profile check. See [the security ledger](M2_Security_Evidence.md).

## Completed authentication-free check (historical command)

The owner already ran the reviewed r8 script with this command. It is retained
for provenance; **do not run it again**:

~~~bash
python3 m2_laptop_gap_probe_r8.py --probe-profile --output-dir loopn-m2-profile-results-r8
~~~

The canonical repository file is tools/m2_laptop_gap_probe.py. A new results
directory is required; existing output is refused before execution. No installed
Loopn package, sudo, software installation or merged PR is needed.

This targets the named-profile configuration compiler and command-environment
layer that the successful direct-helper experiment bypassed. It uses the
pinned public `codex sandbox` command with an explicitly named profile and
managed requirements, rather than asking a model to invoke a tool. It is a
separate path from both direct raw-helper dispatch and authenticated exec.

The mode:

1. Stages the existing trusted 0.163.0 executable and bundled helper outside
   real HOME with bounded no-follow/owner/mode/link/ELF/change checks. Copy
   limits remain 320 MiB and 16 MiB, each with a 20-second deadline. Helper
   setid bits are removed and Codex's compiled digest check remains where
   present. A missing/unsafe helper stops all executable modes before the CLI.
2. Uses empty private temporary HOME/CODEX_HOME and PATH directories. No normal
   login/config/dotenv is supplied. The new profile command selects file-only
   credential storage within the empty Codex home and disables analytics.
   The probe never opens or copies real auth contents. No login/status call,
   model prompt or exec session is requested.
3. Checks the pinned version and `sandbox --help` for --permission-profile,
   --include-managed-config and --cd. Missing compatibility stops before the
   payload; there is no fallback to an older command or backend.
4. Applies the named loopn_c04 profile, with managed requirements explicitly
   retained. Pinned 0.163.0 otherwise ignores managed requirements by default
   when selecting an explicit profile; this probe must not do so. An existing
   requirement may reject/restrict the check and is never altered.
   A reported managed-policy/configuration fallback blocks profile acceptance,
   even if the fixed payload succeeds.
5. Retains root/HOME denial, minimal tool reads, a read-only synthetic fixture,
   its denied nested subtree, restricted command networking, non-inherited
   environment, disabled login/snapshot/app/plugin/multi-agent surfaces and
   an explicitly private PATH. Legacy Landlock is explicitly disabled. No
   proc/PID isolation bypass, host bwrap/setuid fallback or policy relaxation
   is selected.
6. Executes one absolute fixed Python payload directly. Positive/unchanged host
   controls, HOME/nested/alias denial and namespace/route observations remain
   strict. A synthetic client marker must be absent from the command environment.
   No actual secret is opened. The payload performs route selection only; no
   network payload or listener is used.
7. Bounds the command to 30 seconds and captured output to 1 MiB. A single
   strict synthetic result is required. Prerequisites have separate bounds.
   Owned groups and fixtures are cleaned on normal termination/interruption;
   hard kill and kernel/filesystem hangs cannot guarantee cleanup. Native
   cgroup/descendant recovery remains separate.

No software is installed, firewall/VPN/system security policy changed, service
exposed, paid resource provisioned, repository code executed, PR merged or EPYC
benchmark started. There is no automatic retry or transition to a model session.

## Evidence already received

The owner supplied both files below. No replacement upload or raw logs are
requested. Artifact hashes and check statuses are recorded in
M2_Gap_Probe_Verification.json.

- loopn-m2-profile-results-r8/report.json
- loopn-m2-profile-results-r8/summary.txt

The supplied result has P00 and all 11 synthetic controls PASS;
NATIVE stays MANUAL_REQUIRED. A launch/configuration failure would stay explicit,
and an observed denied-control leak is FAIL. A zero script exit means a report
was produced, not that every gate passed. Report labels distinguish command
completion from each security observation.

Only fixed labels, booleans, safe sizes/versions/hashes and finite diagnostic
categories/type counts are retained. Unknown names, raw messages, private paths,
IDs, model prose and command outputs are discarded. Share no raw CLI logs,
auth/config files, environment, device addresses or account identifiers.

## What this does not establish

This scoped pass establishes only the standalone named-profile/compiler and
command-environment path. It does not prove the normal authenticated client's
bootstrap/dotenv/credential inventory, exec's agent/unified-tool startup,
reviewed model transport, final rootless job identity, controller/journal/
publisher/socket separation, independent native verification, exact checkout/CI,
cgroup descendants, sleep/reboot recovery or M2's supervised PR exit.

The environment result concerns one synthetic marker, not an inventory of
real secrets. The pass does not identify the cause of the earlier authenticated
ENOENT or establish that the r8 helper/PATH hardening repaired it. Client
bootstrap and exec/unified-tool startup are the remaining distinct path.

This historical r8 result requests no repeat. The pass cannot
authorize or enroll engineering. Do not rerun the r6/r7 authenticated command.
The older --approve-synthetic-c04 mode remains separately opt-in for a later
reviewed trial and is never selected by this mode; its presence is not a
recommendation to run an older version now. The historical reviewed r9 flag added a
mandatory backend preflight and dotenv metadata guard before a synthetic turn;
see its separate guide for the completed trial. The r10 revision changed only
diagnostic provenance. r11 adds --inspect-runtime to read known binary metadata
and hashes with no binary copy or process start; its guide is the only new
local command request. It does not repair or authorize an authenticated turn.
Default execution starts no subprocess;
--inspect-launcher is metadata
only; --probe-sandbox is the already-passed raw helper path. All mode flags
are mutually exclusive.

Work's complete offline suite uses simulated CLI responses and disposable
filesystem/Git/SQLite/Python-child checks. It runs no native Codex or Ubuntu
containment experiment. The earlier Work system-bwrap exercise remains
inconclusive and distinct from the owner's direct Ubuntu passes.

## Pinned primary references

- [Codex sandbox command and named-profile options](https://learn.chatgpt.com/docs/cli/reference)
- [0.163.0 command flags](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/cli/src/lib.rs)
- [0.163.0 sandbox configuration and environment path](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/cli/src/debug_sandbox.rs)
- [0.163.0 sandbox cloud-config bootstrap](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/cli/src/debug_sandbox/cloud_config.rs)
- [0.163.0 helper dispatch before dotenv/client startup](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/arg0/src/lib.rs)
- [0.163.0 system/bundled helper selection](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/linux-sandbox/src/launcher.rs)
- [0.163.0 helper discovery and digest checks](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/linux-sandbox/src/bundled_bwrap.rs)
- [0.163.0 JSONL warning/error-item mapping](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/exec/src/event_processor_with_jsonl_output.rs)

Documentation and source review are not owner Ubuntu acceptance.
