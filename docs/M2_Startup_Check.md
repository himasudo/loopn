# M2 r9 consolidated startup check — completed trial

The owner has supplied the actual r9 Ubuntu result: **B00 PASS**, G01 and NATIVE
MANUAL_REQUIRED. All eleven model-free backend controls passed; the later
authenticated stage emitted no command and a CLI diagnostic. Its cause remains
unconfirmed. See [the evidence record](M2_Startup_Evidence.json) and
[current investigation](M2_Startup_Investigation.md). **Do not rerun this
command.** The command and method below are historical documentation. The
canonical tool's r10 revision changed diagnostics only. The owner completed
the subsequent r11 inventory; its host observation and omitted-helper-path
defect are recorded in the [runtime guide](M2_Runtime_Bundle.md). The completed
r12 helper supplement passed R01 with the earlier helper digest. The runtime
inventory is closed; no new local command is requested. None of these revisions
claims a startup repair; r9, r11 and r12 remain historical and must not be repeated.

Prepared 18 October 2026. Independent review is required before the owner elects
to run the opt-in experiment. Work has not run real Codex or authenticated
containment. Prior Ubuntu passes remain credited: P04/F03, earlier C04 subchecks,
r6 raw helper (11 PASS) and r8 named profile (12 PASS). Do not repeat them.

## Why this is a different check

Pinned 0.163.0's debug-sandbox command directly launches its child with
TokioCommand. Agent execution goes through LocalProcess and the shared pipe/
process-setup launcher. Thus the successful r8 standalone profile does not
establish startup of that backend. The authenticated r6/r7 reports contain no
command events and only a generic ENOENT signal; their precise cause cannot be
reconstructed from retained evidence. r9 does not claim to repair that cause.

The standalone exec-server's process/start route uses the same LocalProcess
backend. r9 can first exercise it using a fixed command without a model turn,
then conditionally perform one expressly approved synthetic exec turn. This is
a feasibility diagnostic, not an architectural replacement or worker launch.

## Historical reviewed command — do not repeat

The owner ran the reviewed standalone r9 file with:

```bash
python3 m2_laptop_gap_probe_r9.py --approve-synthetic-c04 --output-dir loopn-m2-startup-results-r9
```

The canonical source is tools/m2_laptop_gap_probe.py. No installed Loopn package,
merged PR, sudo, dependency installation, extra probe or second command is
needed. The result directory must be new; existing output is refused before
execution. Keep the terminal open. The explicit flag approves at most one
bounded authenticated synthetic turn, after the preflight gates pass. Default
execution starts no subprocess; other modes remain mutually exclusive.

## What the command does

1. Reuses the trusted executable/helper admission and bounded staging. Native
   version must be 0.163.0, helpers must be trusted and staged without setid
   bits, and private client/command PATH remains required. It never copies
   authentication, arbitrary install trees or normal user configuration.
2. Uses empty temporary HOME/CODEX_HOME for compatibility and backend startup.
   It verifies exec isolation flags and exec-server's stdio/strict-config/PID
   isolation flags. Missing compatibility stops before an authenticated turn;
   there is no fallback to another CLI version, helper, policy or provider.
3. Starts exec-server with --strict-config, --listen stdio:// and explicit
   isolated Linux PID namespaces. No TCP, public, tailnet, Unix-domain listener
   or remote registration is requested. The only protocol requests are one
   initialize, initialized, one process/start and bounded process/read polls.
   There is no session resume, HTTP/filesystem RPC, peer-request handling,
   process-start retry, model prompt or supplied real login in this stage.
4. Sends one fixed absolute Python command with restricted network, root/HOME
   denial, minimal reads, a read-only fixture and denied nested fixture. Paths
   use the pinned executor file-URI schema. This is an explicit raw backend
   policy, not a new managed-requirement/compiler attestation. The separate r8
   managed named-profile result remains credited. Backend configuration is
   loaded strictly; no host requirement is edited or disabled.
5. Requires an acknowledged Linux sandbox plus complete exited/closed output
   and all synthetic read/denial/alias/environment/network controls. It
   rechecks the host canaries before authentication. False observations are
   FAIL; unavailable observations are MANUAL_REQUIRED. Either prevents the
   authenticated stage. A sandbox acknowledgement or CLI exit alone cannot pass.
6. Checks only the metadata of normal Codex dotenv. The pinned normal client
   loads this before ignore-user-config/rules flags, potentially introducing
   environment that the outer launcher excluded. A present file, symlink,
   directory or uncheckable metadata stops authentication. No contents are
   opened, copied, printed, renamed or deleted. If this blocks, share the safe
   report; do not change the file or security settings as a workaround.
7. Only after all gates pass, restores normal authentication discovery for
   one existing-ChatGPT-login synthetic exec turn, bounded to 120 seconds.
   It retains ignore-user-config/rules, non-login shell, disabled snapshots/
   apps/plugins/multi-agent, restricted command network and HOME/alias denial.
   The model is asked to run only the fixed payload once. Acceptance still
   requires exactly that observed CLI command and strict synthetic output;
   prose, diagnostic items, alternate tools/commands or extra commands cannot
   pass. No engineering repository or untrusted repository code is executed.
   The normal client can refresh its login or write normal client metadata;
   the validator itself never opens/copies real authentication contents.

The stdio exchange has a 30-second deadline, 1 MiB total captured wire/output,
64 KiB frames and at most 128 read polls. Reads observe one process; they do not
retry execution. Owned server groups are signalled before reaping the leader.
Existing version/help/copy/turn limits and owned-group/fixture cleanup remain.
Hard kill, kernel/filesystem hangs, escaped native descendants and sleep/reboot
recovery are not proved by this Python process-group supervision.

No install, firewall/VPN/security-policy edit, service exposure, paid resource,
API-key fallback, PR merge or EPYC benchmark is requested. Included ChatGPT
usage may be consumed by the single opt-in turn; no additional paid fallback
is selected. Native Loopn execution remains disabled on every outcome.

## Share exactly these files

- loopn-m2-startup-results-r9/report.json
- loopn-m2-startup-results-r9/summary.txt

Do not send raw CLI logs, configuration/auth files, environment inventories,
device addresses, hostnames or account/session identifiers. The report retains
fixed stages and diagnostic categories only; initialization environment/session
metadata and private RPC/error messages are discarded.

B00 PASS credits the fixed model-free backend preflight only. G01
MANUAL_REQUIRED identifies an unfinished compatibility/bootstrap/turn stage;
its JSON evidence records whether authentication was not attempted. Successful
backend controls remain credited if a later stage fails. NATIVE always stays
MANUAL_REQUIRED. Exit 1 means an observed control failed; exit 0 only means a
report was written without a recorded FAIL, not that M2 is accepted.

Even full synthetic success does not enroll a worker or establish the complete
real credential inventory, controller/publisher/socket separation, final
rootless job identity, model-client transport, native cgroup recovery, exact CI
checkout attestation or M2 end-to-end PR acceptance. Dotenv absence is a
point-in-time check and cannot defeat a compromised same-UID host. Overall C04
stays PARTIAL until the remaining boundaries have their own reviewed evidence.

## Review and Work verification

The complete offline suite is recorded in M2_Startup_Verification.json. CLI/
authentication responses are simulations; real local peers are disposable
Python programs that fabricate protocol results and never execute the submitted
argv. These tests validate the tool, not the Ubuntu laptop or native Codex.

Pinned primary sources:

- [Debug-sandbox direct child launch](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/cli/src/debug_sandbox.rs)
- [Exec-server CLI configuration and transport](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/cli/src/exec_server_command.rs)
- [RPC process handler delegates to LocalProcess](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/exec-server/src/server/process_handler.rs)
- [Shared LocalProcess sandbox launch](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/exec-server/src/local_process.rs)
- [Pinned initialize/start/read protocol](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/exec-server-protocol/src/protocol.rs)
- [Executor file-URI permission schema](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/file-system/src/lib.rs)
- [Process setup helper](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/utils/pty/src/spawn_helper.rs)
- [Normal startup dotenv before flags](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/arg0/src/lib.rs)
