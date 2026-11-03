# Ubuntu M2 installation and rollback plan

**Scope A update (2026-10-19):** use [M2_Scope_A_Approval.md](M2_Scope_A_Approval.md)
and its frozen consolidated bundle for the next local setup approval. That
review corrects the already evidenced parent-resource runtime layout, binds
trusted image-download helpers to a bounded temporary unit, and checks the image
ID during setup. The old source archive/digests below remain PR #16 historical
records, not the new Scope A package. Owner-confirmed $0 Actions blocking and
capacity are established in [M2_Actions_Billing_Evidence.json](M2_Actions_Billing_Evidence.json);
actual CI is still unverified. No installation or later scope is authorized.

**For review only. Do not execute this plan yet.** No installation, identity,
service, authentication, image download, host policy or GitHub activation has
been authorized by the implementation approval. The supplied acceptance tool
is dormant. Work has not performed any step below on the owner's laptop.

## Prerequisites and dependencies

Target Ubuntu 24.04 x86_64; systemd 255 or later with unified cgroup v2;
Podman **4.9.3**, system Python **3.12**, conmon, **crun**, newuidmap/newgidmap,
util-linux/account administration tools, CA certificates and ordinary rootless
subordinate mappings. Do not install or upgrade a missing dependency. Stop and
report a fixed missing-prerequisite reason instead.

Application, binder, observer, relay and acceptance driver use Python's standard
library only. No pip/npm package, grpc library, paid API SDK, server or agent
installation is required. The existing three Codex 0.163.0 ELF components are
copied only after their already reviewed byte hashes/sizes match. No launcher
is executed during staging; no auth file is opened or copied.

Host helper paths are `/usr/bin/podman`, canonical `/usr/bin/python3`,
`/usr/bin/conmon`, `/usr/bin/crun`, `/usr/bin/newuidmap`, `/usr/bin/newgidmap`.
`host_helper_pins()` checks descriptor hashes, root ownership, no unsafe writes,
package ownership, ELF architecture and privilege rules. Mapping helpers alone
may have their normal setuid-root bit; no file capabilities or other setid
helpers are accepted. Actual hashes are frozen during approved setup. Work
cannot provide them from a laptop version string.

The fixed public image is in [m2.pins.json](../policy/acceptance/m2.pins.json).
Its manifest is linux/amd64; the expected image/config ID must match after the
approved pull. No tag substitution, image build, registry login or paid mirror.
Allow local storage for the image, vfs copies, the 371.7 MB runtime bundle and
retained source/journals. A 10 GiB free-space reservation is a conservative
operating requirement, not a measured image-unpack size. Abort if unavailable.

## Exact identities and permissions

These numbers are **proposed allocations**, not claims that they are free.
Before changing anything, check name and numeric collisions, existing home/unit
paths, existing processes and both subordinate-ID files. Any conflict stops the
plan. Do not reuse an existing similarly named account or silently pick new IDs.

| Resource | Owner/group | Mode or policy |
| --- | --- | --- |
| `loopn-controller` | UID/GID **61020** | Locked, nologin, home `/var/lib/loopn-controller`; no sudo |
| `loopn-worker` | UID/GID **61021** | Locked, nologin, home `/var/lib/loopn-worker`; no sudo |
| `loopn-m2-ipc` | GID **61022** | Only the two dedicated roles; never add the owner's login |
| Worker subordinate UIDs/GIDs | **200000–265535**, 65,536 each | Reject overlap; add only the worker's exact mapping |
| `/opt/loopn` | root:root | Directories 0755, source/policy/bin files 0644; no links, caches or unlisted imports |
| `/opt/loopn/m2-release.json` | root:root | 0444, exact full operational file catalogue |
| `/etc/loopn-m2` | root:loopn-m2-ipc | 0750; frozen non-secret plans/contracts 0440; receipt 0600 |
| Both role homes | role:role | 0700, umask 0077 |
| Controller `acceptance`, `credentials` | controller:controller | 0700; SQLite and credential files 0600 |
| Worker `jobs`, `runtime`, `runtime/codex-resources`, `auth`, `relay`, `ledger`, `policy`, `.loopn-policy` | worker:worker | 0700; policy/config 0600; three runtime ELFs 0500 |
| `/run/loopn-m2-worker/worker.sock` | worker:loopn-m2-ipc | 0660; non-writable parent; `SO_PEERCRED` still mandatory |
| `/run/loopn-m2-worker/private` | worker:worker | 0700; private XDG runtime/storage metadata |
| `/run/loopn-m2-supervision` | root:loopn-m2-ipc | Created exclusively by foreground supervisor, 0750; permit 0440, socket 0660 |

The source release contains **only** `loopn/`, `bin/`, `ops/`, `policy/` and its
manifest. Do not copy a checkout, Git metadata, tests, owner HOME or credentials
into `/opt/loopn`. The manifest enumerates every operational file and catches
unlisted package/module substitutions. Root-owned files are not an assurance
against a malicious root administrator; they prevent the dedicated roles and
untrusted jobs from changing the reviewed program.

## Installation sequence after approval A

The source-only review archive is `Loopn_M2_Review_Source.tar.gz` (156,725 bytes).
Its SHA-256 is
`c26b2f2beb01c9f99ca702f9ae7359d34b66640afc144a80bb2fdce89f571e09`.
It contains 62 reviewed operational files and `m2-release.json`, no runtime
binaries, credentials or installer auto-execution. The exact manifest is
[M2_Release_Manifest.json](M2_Release_Manifest.json), SHA-256
`d93da25a34d24179ca9bcbb185001df465ef32cd5b9c2198956abea4964c0ba4`.
The installed source/catalogue identity is
`0db2314e65d52b2942c3c8cd7f7443b1e516a81cda1f7a506a41a35c67371766`.
These are source-byte identities, not compatibility or installation evidence.

Use the exact reviewed source archive and manifest SHA supplied with the
preparation PR. Verify the archive SHA before extraction, inspect its member
list, reject links/special files/path escapes, and verify every manifest entry
before copying into the previously absent `/opt/loopn`. Do not extract arbitrary
repository archives as root or overwrite an existing installation.

Record each intended/created account, group, range, directory and file in the
root-only installation receipt **before moving to the next operation**. File
records include owner/mode/device/inode/hash and whether newly created. A crash
between intent and observation is unknown, not proof that nothing changed.
The receipt must not contain token values or owner installation paths.

Following the collision/overlap checks, the account operations are exactly:

```sh
groupadd --gid 61020 loopn-controller
groupadd --gid 61021 loopn-worker
groupadd --gid 61022 loopn-m2-ipc
useradd --system --uid 61020 --gid 61020 --home-dir /var/lib/loopn-controller --no-create-home --shell /usr/sbin/nologin --no-log-init loopn-controller
useradd --system --uid 61021 --gid 61021 --home-dir /var/lib/loopn-worker --no-create-home --shell /usr/sbin/nologin --no-log-init loopn-worker
usermod --append --groups loopn-m2-ipc loopn-controller
usermod --append --groups loopn-m2-ipc loopn-worker
usermod --add-subuids 200000-265535 --add-subgids 200000-265535 loopn-worker
```

Create **only** the directories in the table with those numeric owners/modes,
including the initially empty runtime resources directory. Copy the two exact
reviewed unit files to the previously absent destinations:

| Installed file | Reviewed source |
| --- | --- |
| `/etc/systemd/system/loopn-m2-worker.service` | `ops/reviewed/loopn-m2-worker.service` |
| `/etc/systemd/system/loopn-m2-worker.socket` | `ops/reviewed/loopn-m2-worker.socket` |

Both are root:root 0644, **static**, with no `[Install]`, automatic restart or
boot target. Do not run `systemctl enable` or start either unit during setup.
`systemctl daemon-reload` loads the new definitions after recording their hashes.
The binder/supervisor reject conflicting fragments, any loaded drop-in, or
changed unit bytes. Existing generic `loopn-worker.*.in` files are historical
review templates, not the selected installed units.

The service uses `Delegate=cpu memory pids`, `DelegateSubgroup=broker`,
`KillMode=control-group`, `Restart=no`, `TasksMax=512`, `MemoryMax=1536M` and
`CPUQuota=200%`. The worker creates only its already delegated `jobs` child and
per-attempt children. No delegation or write to unrelated cgroups occurs.
Do not set broker-wide no-new-privileges/empty capability bounding sets that
would break the existing setuid mapping helpers. The payload contracts still
enforce no-new-privileges, zero capabilities and network-none themselves.

Stage the **existing** runtime with the reviewed helper:

```sh
sudo /usr/bin/python3 -I -S /opt/loopn/bin/loopn-m2-stage-runtime
```

It resolves only standard trusted installed Codex locations for the sudo caller,
checks all three exact existing pins before copying, checks them again during
copy, refuses overwrites and strips no additional authority into the result.
An unsupported layout stops for explicit path review. This is installation
custody checking, not a repeated r11/r12 diagnostic or authentication trial.

Generate the exact private Podman configuration, freeze helper pins and pull
only the reviewed public image in one approved setup operation:

```sh
sudo /usr/bin/python3 -I -S /opt/loopn/bin/loopn-m2-bind --stage-image
```

This uses vfs, fixed conmon/crun, no hooks/remote connection and private
worker graphroot/runroot. It drops to the worker identity and clears the
ambient environment. The download has a 180-second budget and bounded,
discarded output. It starts no container, authentication or model. Later
binding refuses helper hashes that changed after this stage. The download
arguments are exactly:

```text
--remote=false --log-level=error --events-backend=none pull --platform=linux/amd64 docker.io/library/python@sha256:3d361d7fea344d55ac7a0f51ed7faa99213808ccc96fc9b9170adb95b6570b96
```

Do not execute the image. If registry quota, download, disk or hash/ID validation
fails, stop; no paid registry, larger runner, package or host-network fallback.
An approved setup operator must retain/reconcile any worker storage helper
created by the trusted rootless pull; it is not agent descendant-stop evidence.

## GitHub enrollment after separate approval C

Work supplies the exact inactive workflow in a separate workflow-only change,
checks the zero-paid-usage decision before activation, and does **not** merge it
without the owner's explicit merge authorization. This does not merge any M2
stack PR. The reviewed workflow must exist byte-for-byte on the selected base.

Work then reads the actual repository ID, selected base commit/tree, workflow ID
and exact blob. The expected GitHub Actions producer **15368** was verified
from the vendor repository's actual check metadata; target run/check linkage is
still verified separately. Work prepares `enrollment.json` with schema
`loopn.acceptance-enrollment.v1` and exactly:

```text
repository_id, full_name, base_ref, author,
workflow_enrollment {workflow_id, app_id, workflow_blob_sha, base_sha},
baseline (existing bounded source-packet schema), ci_zero_spend_confirmed
```

There are no null/guessed executable CI identities. `author` is an explicitly
reviewed name/email; ordinary messages contain no unnecessary AI trailer.
Integration authorship/activity remains visible. Put the reviewed enrollment at
`/etc/loopn-m2/enrollment.json`, root:IPC 0440, using its supplied SHA.

Provision a fine-grained repository-limited publishing credential **locally** in
`/var/lib/loopn-controller/credentials/github.token` (controller 0600). Use a
hidden local prompt, never a command argument, shell environment, Git URL, chat
message or attachment. Needed permissions are repository metadata/contents and
PR writes plus Actions/check observations; no administration or workflow-write
scope. Coarse GitHub PR-write permissions may permit merging outside Loopn if
stolen: the controller remains trusted. Loopn's adapter supplies no merge API.
No worker/client mount includes this directory. No credential is created here.

Bind local installed facts and the reviewed enrollment in one setup operation:

```sh
sudo /usr/bin/python3 -I -S /opt/loopn/bin/loopn-m2-bind --reviewed-enrollment ENROLLMENT_SHA256 --mode initial
```

`ENROLLMENT_SHA256` is replaced with the exact supplied digest, not a guessed
value. This command checks role identities, installed source/units/helpers,
private runtime/image custody, and creates frozen configs plus one dormant
approved phase seed with **zero attempts**. It prints a `plan_sha256` only with
safe source/mode metadata. It starts no service, container, login or model.
The M1 principal is an audit label; only the later root terminal session grants
native authority. The first runtime open must be generation 1 and still runs
M1's normal restart fence. Only the new root PUBLISH confirmation can freshly
authorize that exact pristine, never-started seed, for at most 300 seconds and
the session lifetime. A started seed cannot be reset. Unknown or conflicting
state stops preparation; interrupted work cannot use this exception.

## Rollback: operational deactivation before deletion

Rollback itself needs approval to stop services or remove installed resources.
It is never performed by Work on the laptop, and never follows broad `rm -rf`,
`podman prune`, user-wide process killing or restoring whole system files.

1. Revoke/close this live supervisor's socket/watch connections. Stop **only**
   the two exact receipt-owned unit names after comparing installed byte hashes,
   fragment paths and drop-ins. If the definitions changed, stop for inspection;
   do not signal an unrelated replacement by name.
2. Wait for systemd's bounded control-group stop. For any unfinished attempt,
   use its recorded boot/device/inode-bound kernel scope and actual aggregate
   empty observation. Neither a missing path after reboot nor absent container
   proves old descendants stopped. Uncertain cleanup retains the journal/slot.
3. Preserve the controller DB, worker journals, auth directory, token and
   evidence in their 0700 role homes. Do not export them, discard unknown writes,
   run logout/revoke actions, or delete secrets without separate authorization.
4. Remove the exact unit files **only** when receipt owner/mode/hash/inode still
   match and both are inactive; reload systemd. Remove this session's stale Unix
   artifacts only after its root peer is gone and owned work is reconciled.
5. Remove only newly created, unchanged manifest files from `/opt/loopn`; remove
   their empty directories. Unlisted/replaced files are retained. Do not overwrite
   a previous installation, which this plan refuses to adopt in the first place.
6. Retain the locked dedicated accounts, group/ranges and private homes by
   default so secret-bearing numeric UIDs are not accidentally reused. After
   separate destructive-cleanup approval and proof of no remaining UID/subuid
   processes/data, remove only receipt-created exact mappings/accounts/groups.
   Never replace complete `/etc/subuid`, `/etc/subgid`, passwd or group files.
   Image removal is exact-ID and worker-store-only after container reconciliation;
   no system/owner image or cache is pruned.

A failed manager stop or final report sealing produces a non-success session
exit and an explicit fixed reason. The final pair distinguishes manager stop
from per-job cgroup-empty receipts. Stale permits remain non-authorizing because
the live root peer, boot and expiry checks fail. Automatic reboot activation or
unattended execution is not a rollback or recovery option.

## Primary references checked during preparation

- [systemd 255 delegation/resource control](https://www.freedesktop.org/software/systemd/man/255/systemd.resource-control.html)
- [Podman 4.9.3 create contract](https://docs.podman.io/en/v4.9.3/markdown/podman-create.1.html)
- [GitHub Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions): Free private-repository allowances are quota-limited; they are not an unconditional zero-cost guarantee. Hard paid-usage blocking and current included capacity need account confirmation.
- [Immutable action pins](https://docs.github.com/en/actions/reference/security/secure-use)
- [Supported REST versions](https://docs.github.com/en/rest/about-the-rest-api/api-versions): the existing `2026-03-10` header is supported.
