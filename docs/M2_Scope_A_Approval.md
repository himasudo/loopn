# M2 Scope A — Ubuntu local setup approval package

**Prepared for review on 2026-10-19. Installation is not authorized yet. Do not
run the installation or rollback commands until their scope is explicitly
approved.** This is the next step after PR #16, not another M0 investigation
or a redesign of M2. It does not merge a PR or authorize any later scope.

**Revision r2:** the owner independently passed the original PR #17 ZIP's
integrity review. This revision adds the requested runtime prerequisite before
installation writes. All **62 operational files**, the inner source archive,
source catalogue and runtime pins are unchanged from that reviewed ZIP. The
installer, frozen plan, commands, review records and outer ZIP have new identities.

The proposed decision is: approve the exact local identities, subordinate
mappings, private installation, dormant unit definitions, three existing runtime
copies, and one bounded public-image download described here. Keep authentication,
native acceptance, publisher enrollment, workflow activation and unattended
execution closed. Operational deactivation is a separate optional authorization;
full deletion of accounts, mappings or private data is not included.

## Evidence retained and limits

| Item | Established evidence / current limit |
| --- | --- |
| Billing | Owner-confirmed account-level $0 Actions budget with paid usage blocked, no payment method, 2,000 included minutes and $0 billable spend. Accepted without reinvestigation; budget unchanged. Actual hosted CI remains unverified. See `M2_Actions_Billing_Evidence.json`. |
| Ubuntu feasibility | Reuse the corrected M0 P04 and F03 PASS, earlier rootless/read-only/network controls, Tailscale/recovery prerequisites, r6/r8/r9 controls and r11/r12 three-component metadata evidence within their original scope. Do not repeat those probes. |
| Authenticated isolation | C04 remains PARTIAL. Previous authenticated/synthetic results are retained; they do not prove the final installed identity, relay, nested tools, Code Mode and refresh integration. |
| Offline baseline | PR #16's 554 passing Work tests and the original Scope A 80-test batch remain historical evidence. The original Scope A test cases are unchanged. The r2 prerequisite/ordering regressions are in `M2_Scope_A_Preflight_Verification.json`; the original `M2_Scope_A_Verification.json` is retained unchanged. |
| Source baseline | PR #16 commit `fe94af7de2528d70da943e0d142577355a6602b2`, tree `f4c64bf7b08317bba7a462d3a602fe545f9add0e`; open and unmerged when reviewed. |
| Actual installation | Not performed in Work. New-role rootless operation, image unpack/ABI compatibility and actual systemd behavior must not be inferred from simulations or existing owner-role tests. |

Routine custody checks performed while installing the exact files are required;
they are not a request to repeat the historical inventories or model trials.
The unchanged pin file's `spend_guard` describes a prerequisite already satisfied
by the owner's confirmation; it is not another billing investigation or CI approval.

## Corrections found against PR #16

1. **Runtime layout:** the PR #16 copier omitted the `parent_resource` bwrap
   location already established by r12. It now recognizes that same bounded
   candidate, with the original trust roots, exact ELF hashes, sizes, ownership,
   ancestry and no-capability checks. No PATH search or system-bwrap fallback.
2. **Setup helper lifetime:** a rootless image pull can leave trusted Podman
   storage helpers. The corrected binder runs it in a temporary, nonce-owned
   systemd unit with an independent lifetime and control-group stop policy.
   This is explicitly part of Scope A; the worker service/socket stay inactive.
3. **Image identity:** successful downloading alone was insufficient. The same
   temporary unit now checks the local image/config ID against the reviewed pin
   before setup succeeds. It executes no image payload.
   PR #16's later metadata check also compared Podman's documented bare `.Id`
   directly with a canonical `sha256:<hash>` pin. Both checks now map the exact
   full bare hash to that unchanged pin; no short-ID or manifest-digest substitute.

The standalone consolidator also preserves the foreground terminal for the two
root stagers, rejects dangling activation links and inherited unit overrides,
and records intent/observations. These preparation fixes need review with the
package. They do not change production native admission.

## Runtime prerequisite ordering — r2 correction

The original PR #17 did **not** guarantee discovery before persistent changes:
`Setup.install()` created the receipt directory, identities, installed files and
units before invoking `loopn-m2-stage-runtime`. The owner's reliability concern
is valid; r12 metadata alone never waived the copier's resolved-root rule.

The corrected order is:

1. `main()` validates the literal reviewed plan, installer bytes, source archive
   and every catalogue entry using `load_reviewed()`.
2. `Setup.install()` calls `Setup.preflight()` before its first `os.mkdir(ETC)`.
3. After read-only host-version checks, `preflight()` calls `preflight_runtime()`.
   It must discover **Codex, bwrap and the Code Mode host** and match all three
   approved hashes before preflight can return.
4. Only after the entire preflight succeeds may the first persistent installation
   action create `/etc/loopn-m2`, followed by receipt/account/file/unit operations.

The prerequisite is self-contained standard-library code; it imports or executes
no program from the uninstalled source archive. It uses the same four roots as
the unchanged copier: `/usr/bin`, `/usr/local/bin`, the original caller's
`~/.local/bin` and `~/.codex/packages/standalone`. Candidate ordering, resolved-root
and ancestor custody, executable/single-link ownership, no unsafe writes/setid
bits/capabilities, x86_64 ELF format, size, descriptor stability and full SHA-256
are checked. Read-only descriptors are closed after hashing; no launcher,
Codex command, login, model request or credential file is executed/opened.

In particular, a `parent_resource` bwrap **outside those approved roots remains
rejected even if its bytes match**. The fixed result is
`RUNTIME_PREFLIGHT_UNAVAILABLE`; no Loopn installation directory, account, file
or unit has been changed at that boundary. The existing error handler may write
only its sanitized result pair beside the review bundle. Runtime paths are not
included in that pair or persisted as a discovery report.

Preflight is a snapshot. The unchanged installed copier still discovers and
checks all three files again before creating destinations and verifies each
descriptor/hash during copying. A source changed after preflight can therefore
still stop a partially started install; no cached preflight result bypasses
those checks. This is required installation custody, not a repeat of r11/r12 or
a claim that the actual laptop layout has passed. The r2 review details and
offline counterexamples are in `M2_Scope_A_Preflight_Review.json`.

## Exact prerequisites; no automatic repair

- Existing Ubuntu **24.04 x86_64**, system Python **3.12**, systemd **255 or later**,
  unified cgroup v2 and Podman **4.9.3**. Existing `conmon`, `crun`, `newuidmap`,
  `newgidmap`, CA certificates and ordinary account/systemd administration tools.
  No apt, pip, npm, download of a new Codex version or package upgrade is allowed.
- Existing Codex **0.163.0** and its two already reviewed helpers. Only the three
  ELF files are opened and copied, with hashes/sizes from the unchanged runtime
  pin file. No CLI version command, login check, authentication file, owner
  configuration, `.codex` tree copy or model call is used.
- A local sudo-capable operator and a foreground Ubuntu terminal, kept open.
  The account shown in `SUDO_UID` identifies the existing trusted runtime owner;
  it is not stored in the shareable result. No remote root session is opened by
  Work. The bundle must have safe, non-symlink directory ancestry without group
  or world write permission. Only root/the invoking owner may own its files.
- Proposed UID/GIDs and range below must be unused in account enumeration,
  primary groups, both subordinate-ID files and running process identities.
  Local `files`/`systemd` account providers only; external/compat account or
  subordinate-ID providers need separate review. No silent alternate IDs.
- `/opt/loopn`, `/etc/loopn-m2`, both role homes, `/run/loopn-m2-worker` and the
  supervision directory must be absent. No existing or masked same-name unit,
  unit drop-in, inherited generic/prefix override or activation link is adopted.
- Conservative **10 GiB free** at `/opt`, `/var/lib` and `/var/tmp`, and **64 MiB**
  at `/run` and `/etc/systemd/system`. These are thresholds on each filesystem,
  not separate reservations when paths share one filesystem. `/var/tmp` is also
  checked because Podman can use it while downloading. They are not measured
  image-unpack requirements.
- Existing network access to the public Docker registry and its normal anonymous
  download endpoints. No registry login, owner registry credential, proxy
  fallback, mirror, paid service or infrastructure provisioning. Registry limits,
  TLS/DNS problems and disk/namespace restrictions cause a stop.

Missing prerequisites cause a fixed, sanitized stop reason. Do not install a
dependency, change AppArmor, sysctl, seccomp, firewall, VPN or Tailscale settings,
or relax the checks to continue. No separate preflight command is requested.

## Exact system changes proposed

| Resource | Exact change |
| --- | --- |
| Controller identity | `loopn-controller`, UID/GID **61020**, locked password, `/usr/sbin/nologin`, home `/var/lib/loopn-controller`, no sudo membership |
| Worker identity | `loopn-worker`, UID/GID **61021**, locked password, nologin, home `/var/lib/loopn-worker`, no sudo membership |
| IPC group | `loopn-m2-ipc`, GID **61022**; supplementary members exactly the two roles. The owner's login is not added. |
| Worker subordinate IDs | Add only `loopn-worker:200000:65536` to each of `/etc/subuid` and `/etc/subgid`, after overlap checks. Range **200000–265535**. |
| Installed program | `/opt/loopn`, root:root; directories **0755**, **62** catalogued source/bin/ops/policy files **0644**, manifest **0444**. No repository checkout, Git metadata, tests or caches. |
| Private plan directory | `/etc/loopn-m2`, root:IPC **0750**. Root receipt **0600**; frozen helper/image process records root:IPC **0440**. |
| Role homes | Each role:role **0700**. Controller `acceptance`, `credentials` **0700**, initially empty. |
| Worker directories | `jobs`, `runtime`, `runtime/codex-resources`, `auth`, `relay`, `ledger`, `policy`, `.loopn-policy`, `.config`, `.local`, `.local/share`, `.local/share/containers`: worker:worker **0700**. Auth remains empty. |
| Runtime | Three new worker-owned **0500** files: `runtime/codex`, `runtime/codex-resources/bwrap`, `runtime/codex-code-mode-host`. **371,673,032 bytes** total, checked against existing pins. Originals unchanged. |
| Private Podman configuration | Worker-owned **0600** `.loopn-policy/containers.conf` and `storage.conf`; vfs graphroot under the worker's `.local/share/containers/storage`, runroot under `/run/loopn-m2-worker/private/containers`; fixed conmon/crun, no hooks/remote connection, fresh allowlisted Podman environment. |
| Runtime directory | `/run/loopn-m2-worker` root:root **0755**, `private` worker:worker **0700**. No Loopn IPC socket or supervision permit is created. |
| Dormant systemd units | Exact root:root **0644** `/etc/systemd/system/loopn-m2-worker.service` and `.socket`, then `systemctl daemon-reload`. Both static and inactive; neither is started or enabled. |
| Temporary setup service | Only `loopn-m2-image-stage.service`, transient, worker identity, fresh nonce, `Type=exec`, `Restart=no`, `RuntimeMaxSec=220`, stop timeout **5s**, `KillMode=control-group`, `SendSIGKILL=yes`, `Delegate=no`, **512 tasks / 1536M / 200% CPU**. Wait/collect; stop only the nonce-owned unit if needed. No installed boot unit for it. |
| Image store | Download the fixed public linux/amd64 image into only the new worker's private store, then inspect its ID. **411,620,271 compressed bytes** in seven layers; unpacked/vfs overhead is additional. No image execution. |
| Local receipt/result | Atomic root-only `/etc/loopn-m2/scope-a-receipt.json` with operation intents, owned file device/inode/owner/mode/hash and directory identities. Sanitized owner-readable `report.json` and `summary.txt` beside the review bundle. Ordinary account utilities/systemd/Podman may update their own local metadata, backups and journals. |

Worker cgroup settings are installed as reviewed, not activated or proven:
`Delegate=cpu memory pids`, `DelegateSubgroup=broker`, `TasksMax=512`,
`MemoryMax=1536M`, `CPUQuota=200%`, `KillMode=control-group`, stop timeout 5s,
`Restart=no`. Later activation must still prove the separate worker, broker/jobs
layout and aggregate descendant cleanup. The temporary image service uses a
different cgroup and no delegation. Its manager stop is not that native proof.

The fixed image reference is:

```text
docker.io/library/python@sha256:3d361d7fea344d55ac7a0f51ed7faa99213808ccc96fc9b9170adb95b6570b96
```

Expected image/config ID:
`sha256:720762d97dcd513c0e9e578cbc6cd97bb633f8f9e268ef75b73fd4f4621ea200`.
Podman's `.Id` metadata is the same full hash without the `sha256:` prefix.
An immutable published pin identifies bytes; it does not prove this image works
with the laptop, nested Codex sandbox or authenticated runtime.

## Consolidated instructions — for approval review, not execution now

Download `Loopn_M2_Scope_A_Review_r2.zip`, extract as the local operator so the files
are in `~/Downloads/Loopn_M2_Scope_A_Review_r2/`, and independently review this document,
the script and the source archive. Do not extract the inner source archive as
root. No code from KVStore or another repository is involved.

After explicit Scope A authorization, the complete install sequence is:

```sh
cd "$HOME/Downloads/Loopn_M2_Scope_A_Review_r2"
sha256sum --strict --check SHA256SUMS
sudo -- /usr/bin/python3 -B -I -S ./Loopn_M2_Scope_A.py --install --reviewed-plan c10fc8f3429dbc16afcd04c13b64e311258db5dfc9fc68834e92cc27a0120906
```

Continue only if **every checksum matches** the independently reviewed package.
The literal plan digest above is the external review anchor; do not replace it
with a freshly calculated value to make an altered bundle pass. The root script
checks its own bytes, the exact archive, full catalogue, baseline and scope again
before installation. Without action flags it only prints an inert description.
It has no unattended, resume, arbitrary-command or native-enable option.

The local terminal asks for exactly:

```text
c10fc8f3429d INSTALL_SCOPE_A
```

The confirmation expires after 60 seconds. Leave the terminal open. Root helpers
retain that terminal; the download uses the bounded temporary service, never
the worker service. No prompt should request Codex, GitHub or registry credentials.
If one appears outside the reviewed flow, stop rather than supply them.

The script runs these account commands internally, once, after collision checks;
**do not run this list separately**:

```sh
/usr/sbin/groupadd --gid 61020 loopn-controller
/usr/sbin/groupadd --gid 61021 loopn-worker
/usr/sbin/groupadd --gid 61022 loopn-m2-ipc
/usr/sbin/useradd --system --uid 61020 --gid 61020 --home-dir /var/lib/loopn-controller --no-create-home --shell /usr/sbin/nologin --no-log-init loopn-controller
/usr/sbin/useradd --system --uid 61021 --gid 61021 --home-dir /var/lib/loopn-worker --no-create-home --shell /usr/sbin/nologin --no-log-init loopn-worker
/usr/sbin/usermod --append --groups loopn-m2-ipc loopn-controller
/usr/sbin/usermod --append --groups loopn-m2-ipc loopn-worker
/usr/sbin/usermod --add-subuids 200000-265535 --add-subgids 200000-265535 loopn-worker
```

It creates the directories/files from the table with fixed owners/modes, installs
the two pinned unit definitions, reloads definitions and invokes only these
reviewed root staging entry points:

```sh
/usr/bin/systemctl daemon-reload
/usr/bin/python3 -B -I -S /opt/loopn/bin/loopn-m2-stage-runtime
/usr/bin/python3 -B -I -S /opt/loopn/bin/loopn-m2-bind --stage-image
```

The existing owner's `SUDO_UID` is forwarded only to the runtime copier. No
ambient owner environment reaches Podman. The image stager uses this fixed
temporary-unit recipe; `ROOT_GENERATED_NONCE` is replaced internally:

```text
/usr/bin/systemd-run --unit=loopn-m2-image-stage.service --quiet --wait --pipe --collect --no-ask-password --expand-environment=no
  --description="Loopn M2 Scope A image ROOT_GENERATED_NONCE"
  --property=Type=exec --property=User=loopn-worker --property=Group=loopn-worker --property=SupplementaryGroups=loopn-m2-ipc
  --property=WorkingDirectory=/var/lib/loopn-worker --property=UMask=0077 --property=Restart=no
  --property=RuntimeMaxSec=220 --property=TimeoutStopSec=5 --property=KillMode=control-group --property=SendSIGKILL=yes
  --property=Delegate=no --property=TasksMax=512 --property=MemoryMax=1536M --property=CPUQuota=200%
  --setenv=PATH=/usr/bin:/bin --setenv=HOME=/var/lib/loopn-worker --setenv=LANG=C.UTF-8
  /usr/bin/python3 -B -I -S /opt/loopn/bin/loopn-m2-bind --worker-image
```

Inside it, only the fixed trusted Podman pull and image metadata inspection run:

```text
/usr/bin/podman --remote=false --log-level=error --events-backend=none pull --platform=linux/amd64 docker.io/library/python@sha256:3d361d7fea344d55ac7a0f51ed7faa99213808ccc96fc9b9170adb95b6570b96
/usr/bin/podman --remote=false --log-level=error --events-backend=none image inspect --format {{.Id}} docker.io/library/python@sha256:3d361d7fea344d55ac7a0f51ed7faa99213808ccc96fc9b9170adb95b6570b96
```

The CLI argv contains `{{.Id}}` as one literal argument. Pull output is bounded
and discarded; raw tool logs, DNS/IP addresses, owner paths and identifiers are
not part of the shared result. Normal public-registry anonymous token exchanges
may occur as part of downloading; no human account login is performed.

Metadata-only prerequisites/confirmation also use fixed `getent`,
`systemctl --version/show`, `dpkg-query --search` and `passwd --status` commands.
Directory creation, ownership, modes, file copies and hashing use Python APIs;
there is no shell payload or arbitrary repository code execution.

### Results and stop conditions

Exit **0** and `INSTALLED_NATIVE_DISABLED` mean the exact setup completed,
runtime/image custody matched, files/directories match the private receipt,
the two worker units are static/inactive, the temporary setup unit is inactive
or collected, auth/credential directories are empty, and no Loopn worker socket,
supervision permit, enrollment, run plan or controller database exists.

Share **only** `Loopn_M2_Scope_A_Result/report.json` and `summary.txt`. They contain
the plan identity, status, fixed reason and action-scope flags; no host/account
identifiers, IPs, private paths, binary paths, raw output or secrets. Flags such
as `authentication_started=false` describe this tool's actions, not an inventory
of unrelated sessions on the laptop. A result never enrolls native execution.

Exit **2** / `MANUAL_REQUIRED` means stop. Some earlier changes may exist;
`system_changes_may_exist` makes that explicit. Preserve the private root receipt
and share only the sanitized pair if produced, or the fixed stop reason. No
automatic retry/adoption or rollback follows a partial result. A crash between
creating the receipt directory and its first durable receipt is also unknown.
Do not upload the receipt, account databases, worker store, journals, auth files
or raw CLI logs. Do not run an old diagnostic probe to work around a setup stop.

## Risks and rollback

- This intentionally adds local security identities, mappings, files and manager
  definitions. It is not an atomic transaction. OS account utilities can update
  normal database backups; replacing complete host databases is not rollback.
- The download is bounded (180s pull, 10s inspect, 220s service lifetime, 5s stop;
  parent setup calls have separate deadlines). Slow networks, registry limits,
  namespace restrictions or resource limits can leave a partial private store.
  Do not automatically increase resources, change host policy or retry.
- Killing trusted setup helpers can leave stale Podman runtime metadata; later
  installed-layout acceptance must verify normal recovery. An inactive setup
  unit is not a native descendant-empty or sleep/reboot acceptance result.
- `/run` directories disappear on reboot. Scope A adds no tmpfiles/boot startup.
  Do not rerun this installer after reboot or partial setup; a later reviewed
  operation may recreate only the required owned transient directories.
- Timeouts bound user-space waits; they cannot guarantee recovery from a kernel
  or storage hang. Disconnects/crashes retain private evidence for reconciliation.

**Optional operational deactivation, only after a separate explicit approval:**

```sh
cd "$HOME/Downloads/Loopn_M2_Scope_A_Review_r2"
sha256sum --strict --check SHA256SUMS
sudo -- /usr/bin/python3 -B -I -S ./Loopn_M2_Scope_A.py --deactivate --reviewed-plan c10fc8f3429dbc16afcd04c13b64e311258db5dfc9fc68834e92cc27a0120906
```

Type `c10fc8f3429d DEACTIVATE_SCOPE_A`. This is for the exact Scope A receipt,
before later enrollment/native activity. It refuses later-scope state, active or
overridden units, foreign manager fragments and replaced files. It never stops
a worker or signals a UID. It verifies unchanged source/unit ownership, modes,
device/inode/hash; removes only those recorded files; reloads systemd; and removes
only the recorded empty `/opt/loopn` directories. Unknown/unlisted files stay.
Missing or ambiguous records stop cleanup, including after interrupted deletion.

The locked accounts, IPC group, subordinate mappings, both private homes,
runtime copies, image store, generated private policies, `/run` directories and
root receipt are **retained** by default. This is operational deactivation,
not restoration of every pre-installation byte. Full purge needs a separate
destructive-cleanup decision after proving no processes/data remain for these
UID/subUIDs. No `rm -rf`, `podman prune`, broad process killing, user deletion,
range deletion, credential deletion or account-database restoration is provided
or authorized here. Share only the separate deactivation result pair.

## Decisions left separate

| Decision | Scope A authorizes it? |
| --- | --- |
| Exact installation, identities/mappings, dormant units and bounded image download above | Proposed approval now; not yet granted |
| Scope A operational deactivation above | Separate optional approval |
| Dedicated ChatGPT authentication / token refresh experiment | No |
| Supervised native isolation, Code Mode, recovery and one engineering attempt | No |
| GitHub credential provisioning, workflow/base activation, hosted CI or publication | No; billing evidence alone does not authorize execution |
| Sleep/reboot/unit-death tests or changes to host security policy | No |
| Unattended agents, paid API/infrastructure, PR merging, KVStore changes, EPYC work | No |

After successful Scope A, the next review uses its setup result to prepare the
already designed consolidated supervised acceptance; no new standalone laptop
diagnostic series is planned. M2 remains incomplete until its actual native,
source-return, verification, refresh and exact-CI gates are established.

## Reviewed identities and primary references

- Plan SHA-256: `c10fc8f3429dbc16afcd04c13b64e311258db5dfc9fc68834e92cc27a0120906`.
- Consolidator SHA-256: `564358483a2958c8cf22cf49a7e3988636f4c9943b31b007869a82a929080504`.
- Source archive SHA-256: `5df859ec31f46c6031aa5007af078e86675c70bc105571840aff99c2bab6c867` (158,367 bytes).
- Release manifest SHA-256: `b80b09e587c15e9cb28cd471c8d2c81a9f79d5d9b0b025ac7db0ade4b1e381d7`.
- Installed source/catalogue identity: `4004c8bbc231e6528dc32963c55e9b712f61d38c7dae342e9724282071548e3d`.

These supersede only the operational package proposed for Scope A. PR #16's old
archive/catalogue and its 554-test evidence are retained under their old names.
The new files are identities of reviewed bytes, not new laptop evidence.
The original PR #17 ZIP, its review JSON and 80-test manifest are also historical
r1 records, retained unchanged. Current r2 review/evidence filenames include
`Preflight`; their plan identity matches the current `Loopn_M2_Scope_A_Plan.json`.

- [Ubuntu 24.04 useradd](https://manpages.ubuntu.com/manpages/noble/man8/useradd.8.html): system accounts, locked default password, no-home behavior.
- [Ubuntu 24.04 usermod](https://manpages.ubuntu.com/manpages/noble/man8/usermod.8.html): exact subordinate-range additions require our own overlap checking.
- [systemd 255 systemd-run](https://www.freedesktop.org/software/systemd/man/255/systemd-run.html): transient units, wait/collect, no password request and environment expansion control.
- [systemd 255 resource control](https://www.freedesktop.org/software/systemd/man/255/systemd.resource-control.html): delegation, resource limits and `DelegateSubgroup`.
- [systemd 255 execution](https://www.freedesktop.org/software/systemd/man/255/systemd.exec.html): runtime-directory ownership/lifetime.
- [Podman 4.9.3](https://docs.podman.io/en/v4.9.3/markdown/podman.1.html) and [pull](https://docs.podman.io/en/v4.9.3/markdown/podman-pull.1.html): rootless private paths, temporary download storage and digest/platform selection.
- [Podman 4.9.3 image inspect](https://docs.podman.io/en/v4.9.3/markdown/podman-image-inspect.1.html): `.Id` is the full bare hash; `.Digest` is a different field.
- [Python 3.12 descriptor APIs](https://docs.python.org/3.12/library/os.html#os.fstat): read-only open flags and metadata/read operations on the same descriptor.

No billing research was repeated. Version-specific documentation supports the
proposed setup contract; it does not replace execution on the actual Ubuntu host.
