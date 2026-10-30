# Operator-owned acceptance launcher — NOT-READY

This is a reviewable specification, not an executable launcher or an independent
attestation. Do not execute candidate tests through the historical host verifier
as a substitute. No configuration in this directory is trusted merely because
it is present in the candidate. Target: disposable `loopn-ubuntu-test` only.

## October 30 candidate topology amendment — still NOT-READY

See [operator candidate](operator/README.md). Prefer a disposable credential-free
KVM guest with networking disabled by the hypervisor (zero NICs) before candidate
execution as the outer security boundary. The outer unshare-net/minimal outer
mount layering below is a historical proposal, not a requirement to stack around
nested bwrap. The amended topology requires independent review and verification
of absent host shares, sockets, agents, credentials and additional NICs. Inner
test workers retain their network namespace isolation. Guest loopback and each
inner fixture must be tested in their actual contexts. No trusted execution,
external logging or watchdog backend is available; the candidate only emits
pinned plans and refuses execution. No acceptance claim follows.

## Original proposed trust and launch sequence (superseded where amended)

1. An independent controller pins the VM image, kernel, AppArmor policy,
   root-owned launcher and verifier binary hashes, Python/bwrap versions and
   modes, candidate source/mode/symlink manifest and preserved baseline commit
   d7fed9e7064f1d2fa330eb3081d1b4e235152043/tree
   5f098c82bbcd6995933b14bc1aa3178fef36200e. Preserve all tracked bytecode bytes.
   Verify independent copies of actual acceptance tests, not candidate claims.
2. Provision no credentials, guest agents exposing host services, shared host
   directories, forwarded sockets, cloud metadata access or NIC egress. Root
   manages only launch/policy/evidence, never imports candidate Python. Candidate
   source must not supply shell fragments, mount sources or policy options.
3. Trusted root setup makes an OUTER network namespace with no external
   interfaces/routes; brings **only that namespace's lo UP**, verifies local
   bind/connect fixture functionality and denied external TCP/UDP/IPv4/IPv6.
   Never substitute the host net namespace. Loopback UP in the host does not
   establish outer or nested loopback readiness. Every inner private net fixture
   must establish its own readiness or fail; never drop `--unshare-net`.
4. Build a minimal outer mount view from an allowlist of trusted runtime roots,
   fresh proc/dev/tmp/run, private home, RO verified source, ephemeral workspace,
   no block devices or runtime sockets. No `--ro-bind / /`: RO sockets can still
   be connected to; RO secret files can still be read. Resolve mount sources
   under trusted FDs; reject symlink/overlap escapes. A runtime root/image and
   interpreter that candidate code can replace is not trusted.
5. Before candidate entry, drop supplementary groups and all host capabilities,
   switch real/effective/saved UID/GID to a dedicated nonzero test account,
   require no_new_privs and no setuid/file-capability bwrap. Supply subordinate
   maps if the reviewed rootless launcher needs them; record exact maps. Rootless
   bwrap must work from **this worker**, not just from the root setup process.
6. Place worker and all descendants in a root-owned cgroup v2 subtree with
   memory.max, pids.max, cpu.max and wall-clock limits; deny candidate cgroup
   control. An independent watchdog uses cgroup.kill and verifies populated=0
   on normal completion, timeout and abrupt SIGKILL of the controller/leader.
   PID/session cleanup supplements cgroups; it does not replace this check.
7. Permit only required inner user/mount/PID/IPC/UTS/net namespace operations
   from the trusted worker. Seccomp must allow needed clone/unshare/mount and
   Landlock syscalls; allowing those must not restore host mount/capability
   authority. Record NNP, seccomp filters, LSM label, UID/GID maps, namespace
   inodes, cgroup path, sysctls and bwrap argv at the worker and actual launch.
   Ordinary agent tool contexts remain denied additional namespaces unless
   explicitly required and reviewed. Do not grant them this worker profile.
8. The same nonroot worker probes both implementer and tests views immediately
   before launching their actual commands. Bind evidence to identity, policy,
   network, mounts and role; fail if any changes. Early `sandbox.available()` is
   only a preliminary prerequisite check. `wrap()` repeats for the concrete view.
   `readiness.check(..., require_loopback=True)` can reject a down outer lo;
   it does not initialize it or certify a socket fixture.
9. Stream stdout/stderr, exact argv (never credentials), exit/signal status,
   reason codes, skips, namespace/identity/policy observations and file hashes
   to controller-owned append-only storage outside candidate write access.
   Record trusted controller provenance separately from candidate evidence.

## Mandatory independent gates

First test negative controls in a disposable worker: writes outside approved
workspaces, symlink escapes, host secrets and sockets, network egress (including
UDP and allowed API ports in the OUTER namespace), private home, effective/
permitted/ambient capabilities, NNP, privileged/setuid execution, process escape
and descendant cleanup after SIGKILL. Readiness READY is not these tests.

Then run unchanged actual `tests.test_duo_supervisor` (including CLI acceptance),
`tests.test_duo_sandbox`, the snapshot/integration identity regressions, adoption,
and GitHub transport/publisher tests with fake transports. Strict sandbox mode
requires `LOOPN_DUO_REQUIRE_SANDBOX=1`; reject ANY skip. The token-only credential
test needs independently controlled synthetic credentials, never real login
credentials, with an assertion that only the dummy access token is exposed.
Finally run full discovery after all changes; record complete counts and raw
logs, not an assumed historical count of 389 (new tests increase it). No release
unless all mandatory assertions actually execute, provenance matches and the
cgroup is empty. Reverify if any source, runtime or policy changes.

## Narrow AppArmor review proposal — not installed, not proven

Do not change `kernel.apparmor_restrict_unprivileged_userns`,
`kernel.unprivileged_userns_clone` or host-wide profile policy. First distinguish
an AppArmor audit denial from seccomp, sysctl, map or nested-kernel refusal.
Only if audit evidence proves it necessary, review a named profile attached to
a controller-installed immutable exact executable such as
`/usr/local/libexec/loopn-validation-worker-v1` in this VM. No wildcard attachment,
no profile for `/usr/bin/python3`, shells, generic bwrap or user-writable paths.
The launcher has fixed arguments and refuses candidate-selected executables or
policy. Restrict runtime reads, ephemeral workspace writes, executable
transitions, signals, proc access and required namespace operations. Deny
network egress independently through the outer net namespace, and deny host
secrets/sockets via absent mounts. `userns,` is the proposed additional rule,
subject to the installed AppArmor parser/kernel ABI and audit review. It alone
is not a complete profile. Required child bwrap/exec label transitions must be
explicit and reviewed; an inherited permission that also enables arbitrary
candidate programs to create namespaces is an UNVERIFIED risk, not an accepted
premise. An `unconfined` profile with `userns,` is not an acceptable design.

No concrete allowlist, label-transition proof, seccomp ruleset, rootless mapping
proof, minimal runtime image or cgroup watchdog has been independently supplied.
Therefore isolation cannot yet be justified: **NOT-READY; no executable shortcut
is provided.** The operator must own and independently review implementation.
