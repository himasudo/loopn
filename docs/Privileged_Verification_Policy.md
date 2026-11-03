# Verification policy for privileged Loopn changes

A focused fix must reduce the next real failure risk. Passing mocked tests,
source size and PR counts do not close an operational gate. No new runner,
service, dependency, VM framework or paid environment is introduced here.

## Three layers

| Layer | Required use | Evidence it cannot supply |
| --- | --- | --- |
| A: fast offline | Small regression against the failing input before/after the fix; literal external-contract fixtures; parsers, policy, state transitions, durable records, malformed inputs and negative security cases. Reuse existing relevant tests. | Real package/kernel/service/agent compatibility. An injected result remains simulated. |
| B: environment integration | Real Linux descriptor/permission/subprocess checks first. Use an already available disposable, non-privileged Ubuntu 24.04 container for package/layout/config loading where sufficient. Use a separately available isolated Ubuntu 24.04 VM for accounts/subIDs, systemd lifecycle, rootless Podman, cgroups, crash/recovery and restart. | Ordinary containers share a kernel and cannot establish the required systemd boot, host policy, independent UID/cgroup or reboot behavior. Never add privileged mode, host mounts or relaxed policy to get a pass. |
| C: owner host | Only the final installed, pinned and composed boundary that still needs the actual laptop: dedicated runtime/auth/Code Mode, actual host policy and controller/credential denial, sleep/reboot, finite task, real PR/exact CI. Explicit authorization and preserved prior state are mandatory. | A successful inventory, version check, container or synthetic experiment does not attest the whole installed workflow. |

Work currently has no Podman/Docker, QEMU/KVM or systemd manager. Its real
filesystem checks are **Work Linux syscall evidence**, not a representative
Ubuntu container or VM. Its UID/GID mappings also prohibit a second synthetic
identity: the two cross-owner/nonroot integration tests are SKIP. Preserve that
limit; do not request sudo, install tools or fabricate passes. The exact current
coverage is in [the host-contract matrix](M2_Host_Contract_Matrix.md).

## Before changing code

Reproduce the actual failure using the smallest safe input. Record the failing
check and previous artifact hash, then add a regression from the external
contract or observed input. Do not build all fixtures from the implementation's
own catalogue, permission defaults or policy constructor. Keep a literal case
for standard public temporary directories, missing required helpers, extracted
package modes and exact OS identity. Reuse the frozen approved baseline for
compatibility; it is not an independent oracle for those external assumptions.

Run related tests as a batch. Re-run after a relevant change or failure, and
once against the exact final packaged bytes. Do not repeat unrelated historical
suites, inventories, billing checks or owner probes. Prior evidence retains its
original scope and does not expire merely because this PR adds a regression.

## Diagnostics contract

Every new or modified installer/recovery/acceptance operation must carry a
stable stage/check ID, sanitized expected/observed conditions and a state of
no changes, uncertain first mutation, partial operation, or verified completion.
Missing required objects/prerequisites, denied access, process nonzero exits,
timeouts and unknown observations must be distinguishable. Never turn an
observation failure into a confirmed unsafe/safe configuration.

Collect every safely independent failure in one run; a prerequisite failure
blocks dependent checks with SKIP. Retain the first failure when cleanup also
fails, plus the independent cleanup check. Bound both output streams while
reading; retain only fixed categories and bounded exit codes. Shared summaries
must list all FAIL/SKIP IDs and conditions, with no raw exception, private path,
log, environment, credential, host or account detail. Privileged attempts have
no implicit retry, reset, policy repair or state adoption.

These mechanisms already existed in part: Scope A r3 stage/custody diagnostics,
recovery Checks, bounded capture, exclusive Journal, source/receipt hashes,
separate cleanup evidence, completion reader, and finite native admission are
reused. This follow-up only closes the identified temporary-directory,
classification, summary and ambiguous-bootstrap gaps. Installed legacy source
is unchanged; this policy does not assert that every old generic error was
rewritten or that unavailable VM integration passed.

## Release and authorization gates

1. **Before review packaging:** the narrow regression and relevant Layer A
   suite pass; execute available relevant real-environment checks. Record
   environments, artifact hashes and each PASS/FAIL/SKIP. Reject a code failure.
2. **Review-only package with gaps:** missing environments are explicit release
   blockers, not waived tests. A read-only Linux filesystem correction may be
   frozen for independent source review when its real syscall contract passed.
   That does not make the image-staging/service transaction execution-ready.
3. **Before proposing another privileged attempt:** review the exact unchanged
   pins and mutation scope, independent review, relevant container/VM evidence
   or an explicit residual-risk decision. No failed owner run becomes a generic
   permission to retry. Work cannot supply the missing VM here; do not build or
   provision an environment without authorization.
4. **Final package:** one ZIP, immutable input hashes, checksum list, expected
   writes, rollback/retention limits, privacy rules, and one future consolidated
   procedure. Verify and test its exact extracted bytes. Keep all older packages
   and results. The original PARTIAL receipt is never rewritten as completed.
5. **Owner operation:** separate exact-artifact authorization followed by the
   fresh foreground receipt/snapshot-bound challenge. Native, authentication,
   CI, merge and disruptive tests retain separate approvals. The ₹0 additional
   spend limit is unchanged.

## Small integration plan; no infrastructure project

When an existing disposable Ubuntu 24.04 environment becomes available, reuse
this test module and frozen package. First run the literal filesystem/package
contracts without host mounts or privileged containers. Validate the six
installed helper descriptors, import the pinned installed source under its
actual identity, and parse the four generated policies with the actual pinned
runtime packages. Do not regard text equality as Podman accepting a config.

For the VM batch, use a clean snapshot and synthetic local identities/data:
missing helper and unsafe package rejection before writes; partial receipt and
store conflicts; one supervised nonce-owned image unit, `--wait --collect`
success/failure and bounded output; actual rootless storage/namespace creation;
owned cgroup stop, process death and interrupted exclusive recovery. Record all
results from the same artifact. Snapshot restore is only for that disposable
VM, never a way to erase the owner's PARTIAL receipt or replay its attempt.
No VM/image download, installation, service or pull is authorized now.

Then request only the remaining composed owner-host acceptance in the existing
single procedure. Additional proposals—making a VM available, activating CI,
authentication, supervised native task and disruptive recovery—remain separate
approval decisions. No large VM automation framework is proposed.
