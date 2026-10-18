# M2 supervised preparation — review boundary

Status: implementation and procedure prepared in Work; nothing installed,
authenticated, activated or run on Ubuntu by this change. No M2 PR is merged.
The private repository, approved v0.2 design, one-task limit and ₹0 additional
infrastructure budget remain the baseline. M3/M4 and EPYC are outside scope.

The preparation adds an explicit finite acceptance entry point. It does not
add production native admission. `NativeCodexAdapter.execute()` always rejects,
even inside a supervised session. Imports, constructors, reports, M1 actor
strings, environment variables and unit files do not enable native execution.

## What is implemented

- A foreground root supervisor with a real controlling terminal. It verifies a
  complete root-owned installed source catalogue and a separately reviewed run
  plan, creates an exclusive boot/nonce/UID/source-bound Unix endpoint, and
  obtains a separate typed local confirmation at each sensitive stage.
- Explicit controller/worker bootstrap using real saved/effective IDs,
  no-follow root-owned permit custody and root `SO_PEERCRED` PID/UID checks.
  Every native effect rechecks the live supervisor; positive grants are not
  cached. No socket request can approve a checkpoint without the root terminal.
- Fixed scenario envelopes, trees, prompts, policy digests and attempt IDs;
  maximum 300 seconds per attempt and 1,800 seconds per session. The ordinary
  scheduler has no route to this mechanism. There is one bounded engineering
  task, with one approved output file and a guard before its first verifier or
  publisher tick. A simulated/fake attempt cannot be promoted to native.
- Supervisor EOF/heartbeat loss feeds the existing independent, descriptor-bound
  cgroup watchdog. Clock discontinuity, suspend, terminal loss, expiry and
  restart revoke authority. Cleanup uses owned kernel scopes; a missing
  container, exited CLI or matching name is not a stop receipt.
- Dedicated device authentication through the same network-none client and
  restricted relay, without adopting the owner's login. Only the one-time code
  from the pinned CLI's fixed device prompt is shown on the local terminal.
  It is never included in shared output. Raw login output remains volatile.
- A controller-only credential supplier for an explicitly provisioned,
  repository-limited GitHub credential. It checks native stage/UID before
  opening its private file. No owner environment, keyring or credential helper
  is consulted. There is no merge endpoint, force push or workflow-write API.
- A metadata binder that creates only policy/seed files after approved setup.
  It hashes actual installed host helpers, checks private staged runtime
  custody and local image identity, freezes actual observed target workflow identity and the verified expected Actions producer and
  creates a fresh dormant controller seed with **zero attempts**. It refuses to
  reset a journal that has started. It starts no service, model or login.

## Authentication observations are separate from agent reports

Pinned Codex's `exec --json` mapping omits some underlying tool activity.
A completed turn or model-written summary cannot establish Code Mode or
builtin filesystem denial. The preparation therefore adds two narrow observers:

1. A trusted stdio supervisor in the Code Mode mount/PID/network namespaces.
   It forwards gRPC bytes unchanged and recognizes a bounded, uncompressed
   `ExecuteRequest` → matching `ExecutionStarted` → successful matching
   `ExecutionOutcome` sequence from the pinned protocol. It retains one boolean,
   not cell source, output or identifiers. Unsupported/compressed/oversized
   traffic before a match yields no witness. A match proves one completed cell,
   not every cell in the session. It never weakens or rewrites the protocol.
2. A root supervisor observer of **only the approved authentication cgroup**.
   It uses kernel cgroup/PID-birth/executable identity, a positive client-auth
   mount reference, distinct mount/network/PID namespaces, zero capabilities,
   no-new-privileges, missing private credential/socket paths, loopback-only
   interfaces and descriptor metadata. It inspects no auth contents and enters
   no namespace. It retains boolean results only. A short-lived helper that is
   missed or cannot be inspected remains `MANUAL_REQUIRED`.

The Code Mode child inherits stdio only. Its private audit socket stays with
its non-dumpable supervisor, which closes it to the child. The client control
socket is under `/out`, denied to shell/filesystem tools and absent from the
Code Mode mount tree. The readonly public shell probe is `/m2_probe.py`, outside
its denied `/policy` parent; this avoids reintroducing the parent/child mask
conflict found in the earlier Ubuntu tests. Directory denial uses directory
read permission, not `O_PATH` on an empty masked directory. Auth-file checks
use metadata-only `O_PATH`; they never read a live credential.

The acceptance pair requires both the native control witness and kernel
observations, plus an actual fixed command completion. No advisory agent text
satisfies these gates. A public ASCII PPM supplies a builtin-reader control
without relaxing the source intake's binary-file rejection. Image codec/tool
availability and helper observability still need the actual installed trial.

Token refresh is checked separately: an auth-destination connection, atomic
credential-file identity replacement and a successful model turn provide a
**source-attributed inference** about refresh in this pinned, hook-free client.
The relay is opaque TLS: it cannot prove the HTTP path/status or token contents.
If natural refresh is not observed, the result stays `MANUAL_REQUIRED`; tokens
are not edited, expired, copied or forced through an alternate endpoint.

## Pins and target-derived values

| Item | Review result | Remaining local/account fact |
| --- | --- | --- |
| Codex, bundled bwrap, Code Mode host | Existing three actual Ubuntu artifact hashes/sizes retained unchanged | New account/final image compatibility, not another inventory |
| Client/verifier image | Published linux/amd64 manifest `3d361d7fea344d55ac7a0f51ed7faa99213808ccc96fc9b9170adb95b6570b96`; config/image ID `720762d97dcd513c0e9e578cbc6cd97bb633f8f9e268ef75b73fd4f4621ea200` | Not downloaded or executed in Work; ELF/loader/CA/Python availability is unaccepted |
| Checkout action | `actions/checkout@11d5960a326750d5838078e36cf38b85af677262`, inspected `action.yml` blob `24e73e5a12126edc2adb9e5cd1bf245ce85bde56` | Standard runner/action execution remains a GitHub trust assumption |
| Workflow and commands | Literal reviewed bytes in `ops/reviewed/loopn-verify.yml`; exact same image/commands locally and in CI | No active workflow installed; actual target workflow ID must be read after approved activation; expected Actions app 15368 was verified from vendor check metadata and is rechecked on every target run |
| Host helpers | Fixed paths, privilege/package rules and enrollment procedure finalized | Actual installed ELF hashes bound during approved setup, never guessed from a version string |
| GitHub spending | No workflow/cache/artifact action activated here | Owner must confirm available included usage and an enforceable block on paid usage before activation |

The full Python/Debian image is approximately 411.6 MB compressed according to
its frozen vendor metadata. It supplies a larger compatibility-oriented base
and larger attack/storage surface than a custom minimal image. Published
metadata does not establish installed paths, ABI or sandbox behavior. No image
build, pull, package installation or compatibility result was invented.

`ubuntu-24.04` pins the supported runner family, not an immutable GitHub VM.
The action commit and container bytes are pinned; GitHub's runner, checkout
implementation, Docker/Podman engines and host kernel remain trusted execution
infrastructure. Exact source/command/image equality is not a claim of identical
host performance or an uncompromised GitHub runner.

## Approval decisions for the owner

These are separate future approvals. This document authorizes none of them.

| Decision | Exact scope | Excluded |
| --- | --- | --- |
| A — Local setup | New nologin identities/groups/subordinate IDs, listed private directories, root-owned release, two static systemd units and their private delegation; copy only three pinned runtime ELFs; download the exact public image | No package install/upgrade, host-policy relaxation, boot enablement, Tailscale/firewall/VPN change or auth adoption |
| B — Authentication/acceptance | One foreground finite session; restricted synthetic containers, deliberate watchdog EOF fault, one dedicated ChatGPT device login and one bounded synthetic authenticated turn under existing entitlement | No owner-auth copy, paid/API fallback, unattended task, forced token manipulation or automatic retry |
| C — GitHub/CI/publishing | Reviewed author and repository-limited credential; exact workflow-only base installation after hard zero-paid-usage confirmation; one independently verified task PR in private `himasudo/loopn` if all current auth gates pass | No M2-stack merge, automatic PR merge, broader repository changes, workflow-write credential for the worker or KVStore change |
| D — Disruption | A separately chosen safe sleep/reboot/crash checkpoint and cleanup-only read-back | Never automatic; not implied by A–C |

The first installation can be approved independently. Work can then use actual
GitHub observations to supply the final non-secret enrollment file; the binder
fills host hashes on the laptop without another diagnostic inventory request.
A fresh login may not refresh within the finite session. An explicitly approved
`retained_auth` plan reuses that dedicated login and prior layout/watch evidence,
runs only new auth/refresh observations, and can then reach the same supervised
publishing checkpoint. It never copies credentials or reruns an unknown attempt.

## Honest trust limits

A root terminal is an explicit local approval channel, not cryptographic proof
that a human is present. A trusted administrator can deliberately automate a
PTY or change installed code. The guarantee is that Loopn's scheduler, uploaded
reports, unauthenticated UI calls and arbitrary flags cannot enable unattended
native work. Root, kernel, systemd, the installed controller/worker, pinned
client and container/runtime infrastructure are trusted components.

A fully compromised controller can steal its publishing credential; a fully
compromised worker account can steal its dedicated Codex login. Same-UID host
compromise is not defeated by file modes. The design contains untrusted tools
in actual namespaces, separates controller credentials, minimizes token scope,
checks custody, limits lifetimes and fails closed. It does not claim protection
against a compromised host kernel/root account or undetected sandbox escape.

Old Ubuntu P04/F03 remain PASS within their original scope. r6/r8/r9 controls and
r11/r12 runtime observations remain credited; C04 was partial. No old proof is
promoted to final native acceptance, and none is silently invalidated.

Read [installation/rollback](M2_Ubuntu_Install_Rollback.md),
[consolidated acceptance](M2_Ubuntu_Acceptance.md) and
[complete stack review](M2_Stack_Integration_Review.md) before any authorization.
