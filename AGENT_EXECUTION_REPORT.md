# Agent execution restoration — NOT READY

Date: 2026-10-30. Pinned HEAD remains
`d7fed9e7064f1d2fa330eb3081d1b4e235152043`.
This is source development in the existing isolated worktree. No Duo restart,
activation, installation, privileged test, VM/policy change, credential access,
network shell operation, GitHub publication, merge, or source commit was performed.
Existing dirty files, tracked bytecode, historical reports and receipts were retained.
Tests use disposable fixture repositories; no source history was rewritten.

## Result and requirement status

**Claude+Codex agent launches are NOT genuinely enabled in this environment.**
The nonsecret handoff and owned secret-stream implementation are present and
have passing offline contracts. No real bubblewrap payload or authenticated CLI
launch was executed. The required runtime is absent. Sandboxed Codex reviewer
execution still has no credential-free authenticated outer-sandbox contract and
is explicitly refused. This does not fulfill the complete restoration mission.
The incomplete operator validation controller remains a separate release gate;
it was not changed or represented as an independent containment oracle.

| Requirement | Status |
|---|---|
| Narrow nonsecret metadata transport | Implemented, offline contracts pass |
| Non-argv access-token transport and ownership | Implemented as owned stdin frame; real sandbox/CLI acceptance unexecuted |
| Agent/test process integration and cleanup | Implemented; offline ownership tests exercised; actual namespace teardown unexecuted |
| Confidential runtime view | Broad mounts removed; curated runtime prerequisite missing |
| Actual role/runtime review | Source/runtime entrypoints inspected; full CLI dependency closure and Codex auth contract incomplete |
| Offline regression coverage | New contracts pass; pre-existing failures and skip recorded below |
| Independent runtime acceptance | NOT EXECUTED |

## Changes

`tools/duo/sandbox.py` validates a plain dictionary containing only
`DUO_ROLE`, `DUO_ROUND`, `DUO_WORKSPACE`, `DUO_LAST_MESSAGE`, and
`PYTHONDONTWRITEBYTECODE`. Values must be exact strings, nonempty, at most
4096 UTF-8 bytes, with no control characters. Invalid encoding, unknown names,
partial agent metadata, wrong roles/workspaces, noncanonical absolute metadata
paths, noncanonical rounds and any bytecode value other than `1` fail closed.
All four agent metadata fields must appear together. Tests cannot supply agent
metadata. Rejected names and values are not interpolated into errors/evidence.
Metadata is nonsecret and deliberately appears in bwrap environment arguments.
Arbitrary `DUO_MOCK_*` inheritance was removed; scripted fixtures must use explicit
argv/data grants rather than a production environment wildcard.

The bwrap root mount now comes exclusively from
`/opt/loopn-duo/runtime-v1`, never host `/` or host `~/.local`.
The tree and ancestors must be root owned and not group/world writable;
special files, escaping links and populated private directories are refused.
Minimum dependency paths are checked. Data grants reject broad home/root/tmp,
credential/runtime locations, escaping symlinks and special files, including
Unix sockets. Private home, /tmp, /run, /proc and /dev remain separate.
Further user namespaces are explicitly disabled and asserted disabled.
Role-local readiness still checks user/PID/IPC/UTS namespaces, capabilities,
no_new_privs and network policy; it is never an acceptance attestation.

Claude's runtime entrypoint is fixed to `/usr/local/bin/duo-claude` inside the
curated image. Custom authenticated executable overrides are refused. A frozen
nonsecret `Launch` carries argv and an authentication flag; it stores no token.
`agents.run_process` obtains only the access-token value and expiry for this
launch, rejects malformed/oversize/non-ASCII/control-containing/near-expiry
values, and bounds the attempt by expiry minus 360 seconds. Automatic host-side
Claude refresh execution was removed. Operator login is a separate prerequisite.

The equivalent secret FD transport is the subprocess owner's stdin pipe:
`uint16 big-endian length || access-token ASCII bytes || normal prompt bytes`.
No token is placed in bwrap argv, launcher argv, bwrap/gate environment, generated
files, mounts, job metadata or reports. Bubblewrap 0.9.0's supplied help lists no
general FD-preservation option; inherited stdin avoids reliance on one.
The fixed in-sandbox launcher runs **after** the Landlock network gate. It reads
exactly the bounded frame with unbuffered reads, sets the CLI's access-token
environment and execs the fixed CLI with its prompt still on stdin. It cannot
select a program through the frame. Frame/exec errors emit only a fixed message.
No host-side agent code is run by this launcher.

The existing identity-before-exec gate, durable identity callback, cancellation,
session/group teardown and bwrap parent/PID lifetime options remain. Gate FDs
are created under output-file ownership, close on spawn exceptions, and close
before exec. The stdin stream is explicitly closed on all post-spawn exits;
`communicate`'s retained input reference is cleared during cleanup. Failure to
obtain a process identity terminates the unreleased gate. Broken-pipe cleanup
cannot bypass process teardown. Sandbox wrapper processes receive an empty
operator environment; unexpected outer env is refused. Ambient
`CLAUDE_CODE_OAUTH_TOKEN` is stripped from ordinary unrelated process launches
as well. The final 22-test owner/capture check followed this change. No unsandboxed fallback
was added. Sandboxed reviewer requests now refuse instead of treating native
Codex read-only mode as host-file confidentiality.

## Runtime inspection and exact missing prerequisites

Read-only inspection (no execution of the CLIs) found:

* Claude default: `~/.local/bin/claude` points to
  `~/.local/share/claude/versions/2.1.311`. `file` and `readelf` identify an x86-64
  ELF with interpreter `/lib64/ld-linux-x86-64.so.2`; declared dependencies are
  librt, libc, ld-linux, libpthread, libdl and libm. Dynamic loading, helper tools,
  certificate/DNS/config and full runtime behavior were not proven by this list.
* Codex default: `~/.local/share/loopn-codex/node_modules/.bin/codex` points to
  `@openai/codex/bin/codex.js`. The supplied source has an `/usr/bin/env node`
  shebang, uses Node modules, resolves `@openai/codex-linux-x64` (or the vendor
  fallback), and launches `vendor/x86_64-unknown-linux-musl/bin/codex`.
  Mounting only the `.bin` shim would break it. Native Codex `exec -s read-only`
  is still the adapter policy but cannot protect host-readable secrets by itself.
* No operator credentials were opened. All secret-related tests mock the loader
  and use dummy values. No refresh credential was supplied to any child.

**Missing artifact:** operator-provisioned, reviewed, digest-pinned runtime root
at `/opt/loopn-duo/runtime-v1`. It must contain the complete Python standard
library/dynamic loader, bash/git and their dependencies, certificate and resolver
assets, plus the vetted Claude executable at `usr/local/bin/duo-claude` and its
complete dependency closure. The eventual Codex runtime must also carry Node,
the resolved package/vendor tree and helpers, or a separately verified native
entrypoint. Home/root/run/tmp must be empty; no operator credential files,
arbitrary host-local directories, host Unix sockets or user data may be copied
into it. Provisioning was neither authorized nor attempted.

Ownership checks are not an image signature/content approval system. Runtime
content review, digest pinning, ACL/mount/immutability validation and a complete
runtime dependency smoke test are operator prerequisites, not implemented image
provisioning. No partial host-library allowlist substitutes for this artifact.

## Test evidence

Commands below ran in the existing managed workspace-write sandbox, with no
shell network and bytecode writing disabled. Logs are in
`agent-execution-evidence/`. These are selected offline modules, not the complete
independent VM suite and not a rerun of the earlier 389-test result.

| Exact command (output redirected to log) | Exit | Tests | Result/log |
|---|---:|---:|---|
| `PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest tests.test_duo_agent_execution -v` | 0 | 16 | 16 pass, 0 skips; `new-tests-final2.log` |
| `PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest tests.test_duo_readiness tests.test_duo_release_hardening tests.test_duo_github_transport -v` | 1 | 72 | 68 pass, 2 failures, 2 errors, 0 skips; `prerequisites-and-transport-final.log` |
| `PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest tests.test_duo_supervisor tests.test_duo_hardening tests.test_duo_research -v` | 1 | 169 | 166 pass, 2 failures, 1 skip; `offline-regressions.log` |
| `PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest tests.test_duo_github_transport tests.test_duo_publisher -v` | 0 | 122 | 122 pass, 0 skips; `publishing.log` |
| `PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest tests.test_duo_agent_execution tests.test_duo_research.CaptureIsolation -v` | 0 | 22 | 22 pass, 0 skips; `final-owner-check.log` |
| `git diff --check` | 0 | n/a | no whitespace errors |

The launch contracts ran first with 11 tests (exit 0; initial log also in
`/tmp/duo-execution-new.log`), again with 11 (exit 0), then 14 (exit 0,
`new-tests.log`), then 16 (exit 0, `new-tests-final.log`), and after restoring
early role readiness probes with 16 (exit 0, `new-tests-final2.log`). The first
72-test prerequisite invocation had 67 pass, 2 failures and 3 errors (exit 1,
`prerequisites-and-transport.log`); the transient Mock argv error was removed by
moving runtime refusal before adapter construction. The final invocation has the
four remaining outcomes below. Earlier logs were retained, not relabeled.

Remaining pre-existing prerequisite failures/errors:

* `Readiness.test_test_role_never_shares_network`: its readiness mock does not
  provision/mock the new required runtime; runtime refusal precedes its assertion.
* `Readiness.test_early_gate_checks_both_roles_without_preparing_home`: same absent
  runtime, so availability is false before its mocked role probes.
* `Readiness.test_wrap_denial_preserves_evidence_and_never_returns_launch`: its
  `SECRET_TOKEN` environment is now rejected before a readiness probe; the test
  expects the later probe's evidence instead.
* `SecretAndRoleContract.test_environment_secret_never_enters_launch_or_evidence`:
  secret injection is refused before probing; the test dereferences the absent
  probe call. Its no-secret checks still precede that error.

Remaining supervisor/hardening outcomes:

* `Cli.test_submit_status_report_resume_list_end_to_end` and
  `Protection.test_cli_protect_is_additive_and_validated`: sandboxed CLI submission
  refuses the absent runtime, returning 1 instead of the downstream expected
  status. No host fallback or assertion changes were made.
* `OfflineIsolation.test_paid_api_env_not_inherited_and_tests_have_no_network`:
  existing skip, message `bubblewrap unavailable`. It is unverified, not passing
  containment evidence. No security test was disabled or acceptance assertion
  changed in this pass.

New tests cover exact metadata, role/size/name/value denial, bytecode policy,
forbidden mounts, missing-runtime refusal before credentials, fixed Claude target,
network-before-token ordering, malformed frames, secret absence from Popen argv,
env, returned records and stored fixture files, prompt delivery, timeout,
interrupt, spawn failure, identity persistence failure and FD counts after cleanup.
The functional scripted-agent test invokes TOKEN_GATE directly with a dummy
credential to exercise process/stream/exec behavior. It deliberately mocks the
bwrap executable identity for that contract: **it proves no namespace or real
Claude behavior**. No bubblewrap acceptance execution was faked or skipped by
this new test.

## Known limits and independent acceptance next steps

1. Runtime artifact absence prevents actual command, Claude and test execution.
   Provision and independently review the complete artifact and pin its digest;
   do not activate the current candidate as a workaround.
2. An authenticated, confidential Codex reviewer contract remains unimplemented.
   No operator `.codex/auth.json` or refresh token may be mounted. Resolve and
   independently test short-lived reviewer auth and separate read-only workspace
   plus private output/schema grants before claiming Duo works.
3. The final trusted CLI necessarily receives its access token. CLI descendants'
   environment handling, debug logging, transcript persistence and intentional
   secret output have not been proven safe. A malicious token-bearing program
   can disclose its own token; these tests demonstrate absence of incidental
   serialization by the owner, not universal output redaction. This is a release
   blocker for the requirement about unrelated process environments. Python byte
   buffers are released, not guaranteed physically zeroized. No real credential
   lifetime/proc-visibility audit was performed.
4. Data grants are checked before mount construction, not pinned by opened path
   handles; hostile concurrent mutation/ACLs and privileged runtime replacement
   require independent review. Special-file rejection and immutable runtime
   ownership checks are useful but not independent confidentiality attestation.
5. Landlock retains the earlier TCP-port policy; UDP and destination identity are
   not constrained by that policy. DNS and API compatibility, namespace denial,
   AppArmor, nested bwrap and PID-namespace teardown need actual environment
   acceptance. No policy was modified to obtain it.
6. First reconcile the four offline fixture expectations above with the reviewed
   replacement contract, without weakening independent security assertions.
   Require all selected regressions to pass with genuine prerequisites present.
7. In a separately authorized credential-free independent VM, record exact
   revision/image/runtime/policy/test-oracle digests and execute the existing
   `LOOPN_DUO_REQUIRE_SANDBOX=1 PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest tests.test_duo_sandbox -v`
   acceptance with zero allowed skips; inspect and resolve the existing real-auth
   test prerequisite without exposing operator credentials or counting a skip as
   success. Do not run that suite in this managed sandbox. Follow the unchanged
   operator acceptance plan for other VM assertions; controller readiness is not
   independent attestation.
8. Add real sandbox scripted-agent, Claude-compatible offline CLI, and Codex
   reviewer acceptance with dummy auth, command-line/env sampling, stderr/stdout/
   transcript/report/file scans, socket/secret canaries, timeout/interrupt/
   supervisor-death teardown, and nested namespace denial. After independent
   review, separately authorize any live short-lived credential smoke test.
9. Keep GitHub publication isolated: the existing credential-filtered transport,
   branch protection and exact-revision checks were preserved and 122 selected
   publishing tests passed. No live publish, push, auto-merge or merge occurred.

Unmet requirements above keep this candidate **NOT READY**. The result is a
reviewable transport/runtime-boundary implementation with explicit remaining
blockers, not completed operational restoration or retroactive verification.
