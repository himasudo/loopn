# One supervised laptop gap probe

P04 and F03 are already passed. The prior authenticated, file-specific and
symlink C04 checks remain credited. Do not rerun the M0 validator for this work.

This standalone, standard-library script targets the inconclusive directory
denial case and the model/command network split in one new permission profile.
Review `tools/m2_laptop_gap_probe.py` before opting in. Its default mode starts
no subprocess or authenticated session. Loopn's native adapter stays disabled
regardless of the result.

## Run once after review

The read-only Ubuntu report identified the exact admission issue: the trusted
executable is 296,865,480 bytes (283.1 MiB), larger than the old 256 MiB temporary
copy budget. Its regular-file, ownership, write-permission and single-link
checks passed. The copy budget is now **320 MiB**, still bounded by the copy
deadline. This is an evidence-based disk-I/O allowance, not a relaxation of
credential, path, owner, mode, link, network or enrollment controls. Do not
repeat that metadata check. P04/F03 stay passed and C04 stays partial.

The exact upstream 0.163.0 parser also confirmed that the ignore-config/rules
options belong to `exec`. The probe now checks `exec --help`, places those
options after `exec`, and passes `approval_policy="never"` explicitly. A root
interactive approval flag is not used as evidence about non-interactive policy.
The metadata-only mode remains available for future troubleshooting.

The next Ubuntu run passed copying, the pinned version and the advertised exec
flags, then the opt-in invocation exited with code 1. The former report retained
only diagnostic_hint=unknown. It does **not** establish the cause, whether a
model request started, successful authentication, or any new denial result.
Do not repeat the launcher inspection or infer a containment failure from that
exit code. The r4 revision corrects this reporting gap; it is not a claimed fix
for an unidentified native runtime failure.

On failures, r4 keeps only fixed error-category signals, event-stage booleans,
bounded byte counts, confirmed prerequisites and the staged executable hash.
Messages, event IDs, command text, outputs and private values are discarded.
Signals describe matches in CLI stderr/error events; they are diagnostic hints,
not a confirmed root cause, permission verdict or model-transport proof.
Model prose cannot supply those error-category signals. A failure remains
MANUAL_REQUIRED even if some completion events were present.

The script can be downloaded by itself; it does not require a merged PR or an
installed Loopn package. From the directory containing the reviewed script:

```bash
python3 m2_laptop_gap_probe.py --approve-synthetic-c04 --output-dir loopn-m2-gap-results-r4
```

Use a new output directory. An existing destination prevents the experiment from
starting. Run as the normal Ubuntu user, without sudo. This is a supervised
synthetic feasibility turn, not unattended engineering or a project task.

The approval flag explicitly authorizes the authentication-sensitive trial:
one ephemeral Codex session using the existing ChatGPT login, with a 120-second
client deadline. It consumes that entitlement's normal usage; there is no API
key or paid-provider fallback. The client may use/refresh its normal login.
The script never opens, copies, exports or tests the contents of real auth
files. It neither installs software nor changes machine security policy.

## What the script does

1. Requires a trusted native ELF Codex executable at the pinned 0.163.0 version.
   It copies only that existing executable into a private disposable directory
   outside HOME, checks the copy and verifies the required CLI flags before any
   authenticated turn. Shell/Node shims and repository-provided substitutes are
   refused. There is no download, package installation or source build.
2. Creates one private temporary synthetic canary under the existing Codex home
   and another in a disposable nested directory. The host positive controls
   establish existence/readability. No real auth/config file is probed.
3. Uses a permission profile denying the whole HOME/Codex tree and the nested
   synthetic directory while allowing only minimal tools and the read-only
   probe fixture. The launcher is outside the denied tree. The one prescribed
   command checks direct, symlink and `/proc/self/root` access to synthetic
   inputs, a readable control and removal of a synthetic client environment
   marker. These controls belong to the new directory-wide profile; they do
   not discard or redo the earlier file-specific acceptance result.
4. Checks that the command's network namespace differs from the client's host
   namespace, that IPv4/IPv6 have no non-loopback route, and that a UDP route
   selection to a documentation-only address is denied. It sends no probe
   payload, starts no listener and reads no device address. The completed
   authenticated turn supplies the contrasting model-client transport evidence.
5. Accepts only the exact prescribed command's CLI observation and strict
   boolean/unknown output. Model prose, fabricated `printf` output, extra commands,
   unknown tools and incomplete/ambiguous events cannot pass. Synthetic host
   canaries must still exist unchanged afterward. Raw CLI output is discarded.
6. Bounds captured output, handles normal interruption/termination, signals only
   its owned process group and removes its temporary files/executable. A hard
   kill or kernel/filesystem hang cannot guarantee cleanup; it is not a native
   cgroup recovery trial. No suspend/reboot command exists.

If the CLI version/flags or launch contract differ, the script stops and reports
MANUAL_REQUIRED, including safe compatibility evidence where available. An
inconclusive launch is never labeled a successful denial. No automatic retry,
configuration relaxation or native worker enrollment follows.
Unavailable kernel metadata or an unsupported observation is recorded as
unknown/MANUAL_REQUIRED, not a confirmed unsafe network or a successful denial.

## Share exactly these results

Attach **`loopn-m2-gap-results-r4/report.json` and
`loopn-m2-gap-results-r4/summary.txt`**. Both contain fixed labels, booleans, safe
version/hash metadata and scoped limitations. Do not share auth files, config,
raw Codex logs, shell environment, home paths, device addresses or screenshots.
The JSON status fields are authoritative; a zero script exit means a report
was produced, not that all native security gates passed.

## What this does not establish

Even a complete synthetic pass does not establish the final rootless Codex
container, separate job identity, controller/journal/publisher socket isolation,
the full credential inventory of an enrolled installation, independent native
verification, native cgroup stop/recovery, suspend/reboot behavior or M2's
supervised reviewable-PR exit. Those results must be bound to the actual final
runtime profile. The script does not manufacture those unimplemented components
or turn earlier partial evidence into a blanket credential-isolation claim.

Work tests exercise event parsing, opt-in/no-execution defaults, input/output
limits, private report creation, trusted executable rejection and disposable
Python child supervision. No real Codex authentication experiment was run in
Work. See [the security ledger](M2_Security_Evidence.md).

The next opt-in run is needed only because the prior process discarded the
diagnostic detail and Work cannot inspect the installed runtime. It makes at
most the same one supervised turn, never an automatic retry or a relaxed
configuration. Review r4 before approving it; no raw-log collection is needed.

Reference checked: [Codex permission profiles](https://learn.chatgpt.com/docs/permissions).
Current documentation does not replace compatibility evidence for 0.163.0.
Option scope was checked against the exact
[0.163.0 exec parser](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/exec/src/cli.rs),
[root dispatch](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/cli/src/main.rs)
and [headless policy handling](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/exec/src/lib.rs).
