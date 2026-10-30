# Release hardening — BLOCKED / NOT READY

October 30, 2026. Work confined to this isolated worktree. No network commands,
VM operations, privileged operations, service changes, commits/pushes, adoption,
goal resume, historical snapshot diagnostics or full acceptance were performed.
The prior 20-test diagnostic selection was not rerun; the targeted selection
below includes new regressions and the existing readiness unit module.
Pre-existing edits and evidence were retained.

## Confirmed secret leak: fail closed

`sandbox.wrap` no longer serializes caller environment values into bwrap argv.
It runs a credential-free readiness probe, then refuses any nonempty caller env
with a static error. Builtin USER/LOGNAME/LANG values are fixed rather than read
from ambient environment. Probe and launch builtin environments now match.
Private homes, clearenv, PID/session lifetime controls, capability dropping,
Landlock and no_new_privs were preserved.

`Runner.call_agent` refuses sandboxed Claude implementers before credential
lookup, refresh, argv construction or process launch. The token injection into
wrap was removed. No refresh token is introduced into a sandbox. There is no
secure FD transport implementation in this patch. The list-only wrap API and
owned-process FD gate need a coordinated independently reviewed design with
FD lifetime/closure, bounded launch and cleanup, exec-time environment injection,
credential-free probes, and secret-safe errors. Until then adoption is blocked.

Compatibility cost is deliberate: all agents needing caller env (including
DUO metadata/mock settings) cannot launch through wrap. Existing successful
sandboxed feedback/Claude acceptance assertions were left unchanged, not skipped
or weakened. They cannot establish acceptance of this fail-closed candidate.
Secrets already present in arbitrary caller argv, payload output or host files
are not generically sanitized by this change; no such guarantee is claimed.

New offline regressions check a dummy OAuth env value cannot enter the returned
launch (the call raises), readiness argv/evidence, exception text or generated
private-home files; supervisor refusal precedes credentials, events and owned
process launch, so no bwrap/wrapper or agent output/report/state is created by
that path. No real process argv sampling or runtime log/state confidentiality
acceptance was performed; independent negative canaries remain required.

## Roles and reachable exposure

`wrap(role='reviewer')` and `prepare_home(..., 'reviewer')` explicitly refuse
before filesystem setup/readiness. Removed unreachable reviewer auth-file bind,
which would have exposed writable host Codex refresh credentials. Readiness
supports implementer/tests only. `available()` checks those two roles; wrap
rechecks its assembled actual view. READY remains a launch prerequisite only.

Supervisor routes only implementer through wrap. Native Codex reviewer retains
its existing `exec -s read-only` contract and protected extra-argument policy;
this is a separate native context requiring independent runtime verification,
not bwrap acceptance. Sandboxed-job Claude reviewer previously reached the
host without a native sandbox: it now explicitly refuses. Scripted command
reviewers retain their existing host path for fixtures; that path has no bwrap
confidentiality attestation and must not be mistaken for one.

Concrete unresolved mount exposure: `--ro-bind / /` exposes readable files and
connectable Unix sockets outside private /run,/tmp,/home masks; other users'
homes, /var or /opt data and custom socket locations may remain readable or
connectable. Re-exposing all host ~/.local exposes arbitrary runtime data,
secrets and sockets beneath it; masking ~/.local/state alone is insufficient.
No claim is made that a read-only bind prevents connect(). Caller ro/rw binds
can also re-expose masked paths. A reviewed runtime allowlist/absent sensitive
mount topology is needed; no broad mount redesign was attempted. Existing
private home/socket assertions were retained. A credential-free VM can bound
host exposure for acceptance but does not repair production host exposure.

Agent Landlock permits TCP connect only to 443/53; UDP is unrestricted and
allowed TCP ports are not endpoint restrictions. It is not total egress control.
Production provider API access remains unchanged. Test workers retain mandatory
private network namespaces and reject network=True. Outer guest loopback,
inner loopback socket fixtures, IPv4/IPv6 and TCP/UDP denial must each be checked
in the exact context; no READY result initializes or attests those fixtures.
Readiness does not certify every mount, socket or native reviewer policy, and
its observation-to-launch interval is not an atomic security attestation.

## Operator candidate and proposed validation

See [operator candidate](validation/operator/README.md) and
[amended design](validation/TRUSTED_VM_ACCEPTANCE_DESIGN.md).
`validation/operator/controller.py` provides independently reviewable offline
manifest pinning and inventory preflight. Source bytes/modes/types/symlinks,
operator runtime/policy/image/test/controller review digests and required gates
are explicit. Its valid plan exits 2 with NOT_READY; --execute refuses. This is
a partial candidate controller, not the missing trusted acceptance executor.
Operator declarations are not actual hypervisor observations. Manifest traversal
requires immutable staged source and a future independently verified backend.

Proposed sequence: independent review/copy to operator-owned immutable storage;
credential-free disposable KVM guest with zero NICs before candidate entry;
verify no host shares, sockets, agents, passthrough or other host access; trusted
fixed root setup only, never candidate Python as root; nonroot worker with NNP,
restricted reviewed VM policy and independently controlled cgroup limits/watchdog;
prove guest loopback works and external TCP/UDP/IPv4/IPv6 fails; preserve inner
test network blocking and probe actual roles/contexts; execute negative canaries
and normal/timeout/SIGKILL descendant cleanup; stream trustworthy external logs;
run unchanged supervisor/CLI, sandbox, snapshot/tree-identity, adoption and fake
GitHub transport/publisher suites then full discovery with zero unexpected skips;
reverify all pins and cgroup empty. No outer unshare-net layer is required by
this candidate topology; independent review must establish the VM boundary.
No generic unconfined profile or host-wide AppArmor/sysctl weakening is proposed.

Absent independent approval, runtime/policy proof, trusted execution backend,
external log collector, test oracles/canaries and cgroup watchdog are blockers.
The controller cannot yet exercise those gates or collect trustworthy external
logs. It refuses execution instead of supplying an isolation shortcut. Live dev
installation and historical goals were not modified.

## Exact checks and evidence

All three runs used:

```
python3 -m unittest -v tests.test_duo_release_hardening tests.test_duo_readiness
```

- `validation/release-targeted-tests-attempt-1.log`: 20 tests, 19 passed,
  1 fixture error, zero skips; exit 1. New test used Mock as job.root, causing
  TypeError before the production refusal. Fixed fixture to a temporary Path.
- `validation/release-targeted-tests-attempt-2.log`: 20 passed, zero failures,
  errors or skips; exit 0.
- After adding Claude reviewer refusal regression and matching probe env,
  `validation/release-targeted-tests-attempt-3.log`: 21 passed (7 new and
  14 readiness), zero failures, errors or skips; exit 0.

No acceptance suites or real sandbox probes were run. No historical suite count
was used as a target. Existing acceptance tests were not changed. Current source
and new evidence SHA256s are recorded below; these are local evidence hashes,
not an independent acceptance receipt.

```text
b016afe6a78b8e0cb27a5f9af9ee5267f683e4aeb5a3abe642449dc7d4743378  tools/duo/sandbox.py
92fe47c7455d0f914df095d9f852bf9cbd8bcbb801fe5395cddd01573231f871  tools/duo/supervisor.py
2cae1085d6346132b7a91dcbc09fadddd7a3ca1c9d4191307dc490c4f62bc8b3  tests/test_duo_release_hardening.py
0183c1e764e57615371516f520709238ec543e61714587ac658dc2a5695c9330  validation/operator/controller.py
0f2cca29b7c3b544c0b0ee9b357f2869db264f200a685f39ed7ba2f856d81fdc  validation/operator/README.md
36c4afeb6b31ff52bd58864ece4de360321e480c49e9cb89445ff8035c5a2b4f  validation/TRUSTED_VM_ACCEPTANCE_DESIGN.md
a2b9fe17d4f2d9e3ead34c2134756911747e438611c2c7cf78423035ee95ea12  validation/release-targeted-tests-attempt-1.log
41cbb5dc1cdcf167a153d2a403a751380e13c615550b5ecf25cae9e7603bcbef  validation/release-targeted-tests-attempt-2.log
950e0b45ac9bdea773585694f1c5ed5d1d8017e09999f7895fc5a955b2f7173c  validation/release-targeted-tests-attempt-3.log
```
