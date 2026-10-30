# Dedicated Codex reviewer service

Status: **not provisioned; installed-service acceptance remains blocked on operator provisioning**.
Nothing in this workspace installs or starts the service. Without operator configuration Duo retains
its existing prompt-only Codex review inside the Duo sandbox. Recovery evidence and automatic GitHub
PR publication are independent of this service and remain in place.

The original nested-sandbox blocker is recorded in
`agent-execution-evidence/REAL_AGENT_SMOKE_20261030.md` and
`tests/test_duo_codex_inner_sandbox.py`. Do not work around it by granting capabilities, changing
AppArmor, disabling sandboxing or launching the reviewer as the operator.

## Security contract

1. The socket parent `/run/loopn-duo-review` belongs to **root:root, mode 0755**. systemd's
   `SocketUser`/`SocketGroup` apply to the socket node, not its parent. `DirectoryMode=0755` permits
   traversal; the node itself is `duo-reviewer:OPERATOR_GROUP`, mode 0660. Duo checks the socket type,
   owner, access, every parent owner/mode and traversal before credential acquisition.
2. Before sending any request or credential bytes, the client verifies the activated runner's
   **kernel-supplied SCM_CREDENTIALS**. `SO_PEERCRED` alone identifies the creator of the listening
   socket (systemd/root), not the account running an accepted connection.
3. The runner accepts only refresh-free subscription documents. It constructs the Codex invocation
   itself, pins the entire `duo-review` permissions table at CLI precedence, extends `:read-only`,
   denies all command access to `CODEX_HOME`, and denies `/proc` to prevent alternative process-root,
   FD or memory paths. Review mode ignores execpolicy rules and never approves escalation. The
   profile is installed before auth is written, so **the first tool command is already denied**.
   Auth remains private until final cleanup; security does not depend on an unlink-after-first-read
   race or the assumption that Codex reads auth only once. Codex itself can reread auth as needed.
   The credential-free probe keeps dummy access AND refresh canaries present throughout execution.
   Permission profile behavior is described in the
   [official OpenAI documentation](https://learn.chatgpt.com/docs/permissions); the approved runtime
   still must pass the actual installed probe.
4. The service starts with an empty read-only root and an explicit system binary/library, CA and
   `/etc` allowlist, plus the verified runtime and runner. It does not bind all of `/usr` or
   `/usr/local`. Host `/home`, `/var/lib`, `/srv`, `/opt`, arbitrary data and filesystem Unix sockets
   are absent. Its only writable storage is private per-instance runtime/tmp/device storage.
   A **separate network namespace** is mandatory to hide host abstract Unix sockets too.
   `NetworkNamespacePath=/run/netns/loopn-duo-review` has no fallback. Local TCP is denied by systemd
   IP filtering, and Codex tool commands have no network. Namespace/DNS/API egress provisioning is
   deliberately outside the installer.
5. A deterministic, digest-pinned tar carries the workspace. Unsafe paths, escaping links and special
   files are refused; extraction uses the `data` filter. The runner makes it read-only and checks its
   manifest after execution. Duo rejects changes. The client remains under `agents.run_process` for
   identity-before-exec, timeout, interrupt and drain. Disconnect kills the Codex process group;
   systemd `KillMode=control-group` owns all service descendants and removes per-instance storage.

## Review and render (unprivileged, no credential)

```sh
bin/loopn-duo reviewer-service render --out /tmp/duo-reviewer-bundle --operator-group loopnagent
```

Render into a fresh directory. The bundle contains only the runner, four minimal Codex runtime files,
the generated socket/service units, `SHA256SUMS`, and `install.sh`. The output reports the runner source
digest, an aggregate of runtime path/digest lines, every file digest, the manifest digest, and installer
digest. **Freshly generated hashes are identities, not approval.** Independently review these exact
source/unit/installer bytes and compare runtime hashes to the approved Codex distribution. Record the
approved installer and manifest digests outside this writable bundle. Do not simply trust hashes read
back from an unreviewed checkout or copy a whole mutable runtime tree as root.

## Privileged operator provisioning (not performed here)

Provision the `duo-reviewer` system account with its own group, no supplementary operator groups, no
login shell, no home and no credentials. The operator group must contain only authorized Duo callers.
Prepare root-owned, non-writable-by-others ancestors of `/usr/local/lib/loopn-duo`,
`/usr/local/libexec/loopn-duo`, and `/etc/systemd/system`.

The following bootstrap uses only trusted system utilities. Run it in a root operator shell **after**
independent approval, substituting the two recorded digests. Copy first, reject links/special files,
then verify the installer in private root-owned storage before executing any candidate code as root:

```sh
set -eu
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
REVIEW_BUNDLE=/tmp/duo-reviewer-bundle
APPROVED_INSTALLER=REPLACE_WITH_INDEPENDENTLY_APPROVED_64_HEX_DIGEST
APPROVED_SUMS=REPLACE_WITH_INDEPENDENTLY_APPROVED_64_HEX_DIGEST
ROOT_STAGE=$(mktemp -d /root/duo-reviewer-install.XXXXXX)
cp -R -- "$REVIEW_BUNDLE/." "$ROOT_STAGE/"
if [ -n "$(find "$ROOT_STAGE" ! -type f ! -type d)" ]; then
  echo 'refused: links or special files in bundle' >&2
  exit 1
fi
chmod -R go-rwx "$ROOT_STAGE"
printf '%s  %s\n' "$APPROVED_INSTALLER" "$ROOT_STAGE/install.sh" | sha256sum --strict --check --status
sh "$ROOT_STAGE/install.sh" "$APPROVED_SUMS"
```

The verified installer copies into another private root-owned staging directory and verifies the
approved manifest digest, exact listed file set and all source/runtime/unit digests **before replacing
installed artifacts**. It fixes executable/data modes, clears inherited special permissions, and
records `INSTALLED-SHA256SUMS`. It does not create accounts, set up networking, enable services or write
operator configuration. `DUO_INSTALL_PREFIX` exists only for nonprivileged temporary-directory tests.

Remaining required provisioning:

* Prepare `/run/netns/loopn-duo-review` as a genuinely separate, root-controlled network namespace,
  with a reviewed DNS/API egress route. Recreate it before the socket is enabled after reboot.
  Do not point this path at the host network namespace. Do not expose host-local services through its
  egress route. A namespace without egress permits offline acceptance but cannot perform live reviews.
* Provide a root-owned, mode 0644 `/etc/loopn-duo-review/resolv.conf` under a protected root-owned
  directory. It must select a resolver reachable from that namespace, not the host's 127.0.0.53 stub.
* Repair/create the socket parent explicitly, including on upgrades from the old 0750 recipe:
  `install -d -o root -g root -m 0755 /run/loopn-duo-review`. On subsequent socket creation,
  `DirectoryMode=0755` recreates a missing parent as root.
* For installed acceptance, create the public dummy-fixture directory:
  `install -d -o loopnagent -g loopnagent -m 0755 /var/lib/loopn-duo-review-canaries`.
  It contains only temporary non-secret files/sockets, created and removed by the test.
* Review the generated units, then run `systemctl daemon-reload` and enable/start
  `loopn-duo-review.socket`. A missing namespace or resolver file must fail service startup.

Only then write the operator's mode 0600 `~/.config/loopn-duo/reviewer-service.json` under a mode 0700
directory, using the dedicated account's numeric UID:

```json
{"schema":"loopn.duo-reviewer-service.v1","socket":"/run/loopn-duo-review/review.sock","reviewer_uid":REPLACE_WITH_UID}
```

## Credential-free installed acceptance

As the unprivileged operator, outside this coding environment:

```sh
bin/loopn-duo reviewer-service selftest
LOOPN_DUO_TEST_INSTALLED_REVIEWER=1 \
LOOPN_DUO_REVIEWER_APPROVED_SHA256SUMS=REPLACE_WITH_INDEPENDENTLY_APPROVED_64_HEX_DIGEST \
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_duo_reviewer_installed.py' -v
```

The installed test requires the actual systemd socket, kernel-verified runner UID, approved installed
digests/owners/modes, no unit drop-ins or pending daemon reload, a distinct network namespace and a
systemd service cgroup. It sends an **empty** auth frame and uses `codex sandbox`, never `codex exec`
or a model. It proves workspace reads work, writes and command networking fail, and the still-present
dummy auth document and `/proc` are denied. Public files and listening filesystem sockets in host
`/tmp` AND `/var/lib`, plus a live host abstract Unix socket, remain reachable to the test while both
the runner and command must see them absent/unreachable. It checks systemd removes per-instance
runtime storage after the request. Opt-in with missing provisioning is a failure, not a skip.

The default offline suite leaves installed acceptance explicitly skipped. Fake/local listeners and
static unit assertions are useful regressions; they cannot certify an installed service. This
workspace's execution restrictions also deny filesystem socket binding, SO_PASSCRED and real Codex
sandbox startup. Those checks must run in the provisioned operator context with protections intact.

Next action: independently approve the rendered source/runtime/installer digests, perform the above
root provisioning (including the separate network namespace and DNS), then run both credential-free
installed checks. Live token/model acceptance remains unverified until those pass. Do not weaken the
units to make a smoke test pass. Provider API egress destination policy remains an operator concern;
the Codex goal planner still uses the existing command-free Duo path.
