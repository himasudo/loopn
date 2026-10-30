# Reviewer security validation — 2026-10-30

Source corrections are implemented. **The dedicated service is not installed or accepted.**
Privileged provisioning and real credential/model acceptance were not performed.

The existing workspace changes and recovery evidence were retained. This task changes only the
reviewer service, its CLI selftest/render integration, reviewer tests and documentation; it adds this
validation record and a separate evidence directory. Automatic GitHub PR publication remains in place.

## Corrections

| Issue | Correction and regression coverage |
| --- | --- |
| Socket parent ownership/traversal | Generated `DirectoryMode=0755`, explicit root:root provisioning/upgrade instruction, protected ancestor and traversal checks, pure offline contract tests and native socket tests retained. |
| Access/refresh token reads before cleanup | CLI-pinned `duo-review` profile denies `CODEX_HOME` and `/proc` from the first command. Refresh-bearing/unknown credential fields are refused; the producer's nullable account ID remains supported. Dummy access/refresh canaries remain present during the installed probe. |
| Unrelated files and Unix sockets | Empty read-only root, narrower system allowlist without all `/usr` or `/usr/local`, private runtime/tmp/devices. Required separate network namespace hides host abstract sockets; missing namespace or namespace DNS configuration fails startup. |
| Approved source/runtime installation | Independent installer/manifest approval, copy-before-verification into protected root-owned staging, rejection of links/special/unlisted files, source/runtime/unit digest checks, protected destination ancestors and normalized runtime modes. |
| Actual installed service tests | Opt-in suite verifies approved installed bytes, owners/modes, loaded unit paths/drop-ins/reload state, kernel runner identity, dedicated groups, real service cgroup, separate network namespace, live public host file/socket canaries and runtime cleanup. No credential acquisition or model call. |

Systemd socket activation also required replacing the old `SO_PEERCRED` assumption: the listening
socket's creator is systemd/root. The runner now sends an `SCM_CREDENTIALS` greeting, checked by Linux
and verified before the client releases request/auth bytes. Mock and native sender-identity regressions
cover the distinction. No root-peer exception was added.

## Executed checks

| Check | Result |
| --- | --- |
| Final targeted reviewer selection | **28 run: 25 passed, 3 skipped**, no failures/errors. |
| Fake GitHub transport + publisher | **122 passed**, no skips/failures/errors. No remote publishing occurred. |
| Broad offline discovery | **497 run: 427 passed, 11 failures, 31 errors, 28 skips.** This is not an acceptance pass. Final focused regressions were rerun after the last changes. |
| Real Codex deny-read control/profile probes | Both failed before executing their commands; sandbox startup blocker below. |
| Rendered actual-runtime bundle | Seven staged files; every manifest checksum verified. No installation performed. |
| `systemd-analyze verify` | Generated socket and service units accepted (exit 0). |
| Python / installer shell syntax | Passed. |
| `git diff --check` | Passed. |

Final targeted command:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=tests python3 -m unittest \
  test_duo_reviewer_security test_duo_reviewer_install.InstallBundle \
  test_duo_reviewer_install.Units test_duo_reviewer_installed -v
```

Other executed suites:

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=tests python3 -m unittest test_duo_github_transport test_duo_publisher -q
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_duo_*.py'
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_duo_reviewer_deny_read_probe.py' -v
```

Logs, rendered unit/installer copies, checksums and candidate metadata are in
[`reviewer-security-evidence/20261030`](../reviewer-security-evidence/20261030/).

## Exact blockers

* This execution sandbox rejects filesystem Unix socket binding and `SO_PASSCRED` with
  `PermissionError: [Errno 1] Operation not permitted`. Native service/socket tests remain intact.
  Two new native identity tests explicitly skip when this prerequisite is unavailable; deterministic
  identity/contract regressions still run. Installed acceptance has a separate explicit opt-in and
  fails, rather than skipping, if opted in without its provisioning prerequisites.
* Host root-owned paths appear as UID 65534 in this environment. Existing sandbox and policy ownership
  gates consequently refuse them as replaceable, causing readiness, CLI and publication lifecycle
  failures. One release-hardening assertion also fails because that earlier gate prevents the mocked
  readiness call. These protections were preserved.
* Local Codex is `codex-cli 0.163.0`. Both the unchanged control policy and denied-home policy stop at
  `error building bubblewrap command: app-server socket directory must be a user-owned directory with
  mode 0700`. There is no runtime denial success claim from these probes.
* No dedicated account/unit/network namespace/DNS installation was performed. Actual systemd mount
  topology, IP filtering, command sandbox compatibility and installed cleanup remain unverified.
  A private network namespace must be provisioned at `/run/netns/loopn-duo-review`, with root-controlled
  `/etc/loopn-duo-review/resolv.conf`. API egress must be provisioned before live review can work.
  The installed test additionally needs the public operator-writable
  `/var/lib/loopn-duo-review-canaries` directory. Its fixtures contain no credentials.

## Candidate and next action

The unprivileged rendered bundle is at `/tmp/duo-reviewer-candidate-20261030-uq2roys3/bundle`. It is **not approved or installed**.
Its manifest SHA-256 is `734c49951ca049c7dc58978d9c1ced224097274fcfbc21c152756a4e90c4aa31`.
The source, aggregate runtime, installer and per-file hashes are recorded in
[`candidate.json`](../reviewer-security-evidence/20261030/candidate.json).

Next action: an operator independently approves these exact source/runtime/installer bytes, copies
and verifies the bundle in private root-owned storage, provisions the dedicated identity plus the
required separate network namespace/DNS and public fixture directory, and enables the reviewed socket.
Then, as the unprivileged operator, run `reviewer-service selftest` and the opt-in installed suite with
the independently approved manifest digest. The exact bootstrap and commands are in
[`DUO_REVIEWER_SERVICE.md`](DUO_REVIEWER_SERVICE.md). Keep current containment in place until acceptance
passes. No real credential was accessed; no privileged operation, AppArmor change, sandbox bypass,
commit, push or PR merge was performed by this task.
