# Host-contract evidence and M2 operational gates

Target remains the approved Ubuntu 24.04 implementation. An OS-release match
alone establishes no derivative-distribution or general Linux support. No port
or new infrastructure is part of this correction.

The latest owner report has 178 preflight results: 177 PASS and only
R08_HEADROOM_3 FAIL, no recovery mutation, no receipt write. It establishes the
reported current preflight conditions, not successful image staging/recovery.
The private receipt bytes/hash remain local. Work has reproduced the same
01777 rejection using the previous artifact before correcting it.

| Assumption | Layer A | Real Work Linux | Representative container | Disposable VM | Owner hardware evidence / remaining limit |
| --- | --- | --- | --- | --- | --- |
| Six required helpers, including crun | Missing crun and hash/ELF negatives | Package suite not present | NOT RUN | NOT RUN | R03_HELPER_1–6 PASS in latest report. Actual new image-service use unverified. |
| Safe extracted package ancestry | Literal 0755/0750 accept; 0775/01777 reject | Real mode checks executed | NOT RUN | NOT RUN | Prior package/custody failures retained; latest package validation proceeded. No permission repair requested. |
| Public root:root /var/tmp 01777 | Literal positive/adversarial modes, ownership and race tests | Real read-only capacity and root-owned temporary mode/symlink tests | NOT RUN | NOT RUN | Previous validator rejected writable leaf; new reader not run on laptop. |
| Cross-owner sticky deletion / nonroot loading | Ownership boundary negatives injected | SKIP: secondary UID/GID not mapped | NOT RUN | NOT RUN | Actual worker's composed image-staging boundary unaccepted. |
| Exact OS identity | Ubuntu 24.04 accepted; Mint ID_LIKE Ubuntu and other version rejected | No compatibility claim | NOT RUN | NOT RUN | R08_UBUNTU_RELEASE PASS means that checked file matched, not broad Linux support. |
| Generated policy/source loading | Frozen source and exact recipe bytes; helper/config drift negatives | Source imports and bounded Python subprocess IO exercised | NOT RUN | NOT RUN | R02/R03 PASS; actual Podman parsing/use not established by byte equality. |
| Transient unit / wait / collect | Nonce, phase, timeout and error paths simulated | No systemd manager; NOT RUN | Insufficient for required manager/boot proof | NOT RUN | Units observed dormant and old temporary unit absent; original stderr unavailable. Absence is not success. |
| Rootless namespaces and graphroot/runroot initialization | Existing-state classes and pinned commands tested | No runtime; NOT RUN | Limited isolated-container guarantees only | NOT RUN | Prior P04/F03 and scoped C04 evidence retained; dedicated image-staging transaction unaccepted. |
| Failure output and cleanup | Streaming bounds, exit categories, first-failure preservation; summaries list FAIL/SKIP | Trusted Python pipe/timeout behavior | NOT RUN | NOT RUN | Original generic staging error is not retrospectively diagnosed. New structured phases unrun on hardware. |
| Partial receipt and exclusive attempt | Exact recipe, no replace/replay, interruption and uncertain bootstrap | Real temporary journal/descriptor IO | NOT RUN | NOT RUN | Original PARTIAL preserved; latest rejection did not consume a recovery attempt. No permission to retry now. |

NOT RUN/SKIP are evidence gaps. Tests whose host edges are injected remain
Layer A even when real temporary file IO occurs inside the fixture. Real Work
syscalls prove only the stated Linux behavior, not Ubuntu systemd/Podman or
credential containment. The machine verification records counts by layer and
keeps `privileged_execution_ready: false` while these gaps remain.

## Why the previous loop was inefficient

The generic private/trusted-directory rule was applied to a public temporary
leaf used only for free-space metadata. The positive fixture created that leaf
as 0755, so additional tests against the same fixture could not challenge 01777.
Fake helper/package/manager answers and policy constructors supplied expected
host facts; they did not exercise missing packages, actual config parsing or a
manager. Packaging therefore advanced with insufficient environmental evidence.
Earlier generic error/output handling also hid the first failing suboperation,
while installation was allowed to leave partial state. These were integration
and release-gate gaps, not reasons to relax Loopn-owned custody or run more
unrelated tests. Existing diagnostics and recovery controls are reused.

## Operational gates (not code/test/PR counts)

| Gate | Status | Evidence required to close |
| --- | --- | --- |
| A — Scope A reconciled | OPEN | New exact artifact reviewed; representative transaction integration or explicit residual-risk decision; separately authorized owner recovery, full current-state/postflight and verified linked completion. The original receipt stays PARTIAL. |
| B — bounded supervised Codex task under real isolation | OPEN | Approved identities/image/runtime, relay/auth/refresh/Code Mode and real filesystem/socket/network/cgroup containment for the composed task. Prior partial evidence remains credited. |
| C — independent verification, real PR, exact CI | OPEN | Verifier-owned source and actual command/cleanup evidence, one Loopn-generated task PR and exact revision/workflow/check linkage. Development PR #18 is not this acceptance PR. Billing remains established; actual CI is unverified. |
| D — interruption and recovery | OPEN | Approved combined real process/unit interruption and required sleep/reboot/restart evidence; unknown outcomes retain state. Offline crash simulation is not host acceptance. |

Next executable target remains A, then B/C through the existing single M2
acceptance path, and D. The current Work blocker is absence of a representative
container/VM environment, not another laptop inventory. No image pull, service,
VM setup, laptop test, authentication, CI activation, merge, policy change,
KVStore change or EPYC operation is requested or authorized here.

Primary references checked for this correction: systemd 255
[file hierarchy](https://www.freedesktop.org/software/systemd/man/255/file-hierarchy.html),
[temporary directories](https://systemd.io/TEMPORARY_DIRECTORIES/),
[systemd-run collect](https://www.freedesktop.org/software/systemd/man/255/systemd-run.html),
[Podman 4.9.3 environment and rootless storage](https://docs.podman.io/en/v4.9.3/markdown/podman.1.html),
and [fstatvfs](https://man7.org/linux/man-pages/man2/fstatvfs.2.html).
