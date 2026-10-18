# M2 complete-stack integration and security review

Review date: 18 October 2026. Scope: approved architecture v0.2, M1 main
`506ea52f6f219c04e1a0d4d990ba5f2632533270`, the composed PR #2–#15 stack and
this supervised-preparation increment. No architecture replacement, M3/M4 work,
KVStore change, automatic merge, paid service or native run is included.

**Disposition: reviewable preparation; production native admission stays closed.**
The finite acceptance exception is explicitly separate from the scheduler and
cannot enroll unattended operation. Actual installation, authentication, final
image/nested sandbox, native recovery and the exit-task PR are still unaccepted.
The implementation is ready for the owner to review those scoped actions.

## Frozen scope and evidence

PR #2–#13 heads and findings R01–R10 are preserved in the
[earlier stack review](M2_Stack_Security_Review.md). This review rechecks their
composed invariants against the following cumulative source, not just each
component's unit-test count:

| Increment | Exact reviewed source | Role in the composition |
| --- | --- | --- |
| #2–#13 | #13 head `9e02347e00779be8f6a2b289d9b977290f2545e5`; tree `253917cd9e03f9f729992e4fb5687b79cd9c8a30` | Frozen source, runtime custody, controller journal, worker IPC, independent verifier, publisher and exact CI |
| #14 | Head `8d8e74d7005fe98953305d2873df034160f469bd`; tree `a7af87005f94164ef2e0dab4d91a998dfcbcb889` | Dedicated native identity, kernel cgroup/descendant cleanup, descriptor-bound launch, trusted checkout |
| #15 | Head `8426b4ffbdbfd31bb20be77ff6ef1a9a79fb60c7`; tree `7c8562d19498e36499e7adf63f5f02bab6c6f4b5` | ADR 001 restricted relay, authenticated client/Code Mode isolation, durable source return |
| This increment | Operational/test digests in `M2_Supervised_Verification.json`; complete installed-source catalogue | Finite root supervision, dedicated enrollment, native observation, fixed acceptance driver and dormant install/CI contracts |

All 519 baseline tests, M1 store/tests, runtime pins, historical probes and
Ubuntu evidence JSON files remain unchanged. P04/F03 remain PASS; r6/r8/r9 B00
and r11/r12 retain their scopes. r9's authenticated completion had zero commands
and does not establish complete C04. No new inventory or old experiment is
requested. Source review and recorded OS/HTTP fixtures are not laptop evidence.

## Cross-component invariants

| Boundary | Review result and enforcement | Important limit |
| --- | --- | --- |
| Human phase → attempt | M1 phase/policy hash, dependencies, generation, attempt/time budget and global slot still gate the real task. `reserve_supervised` requires the exact root-approved envelope and creates a native row directly; fake/simulated attempts cannot be promoted. | M1 actor strings remain audit labels. Root TTY approvals are the finite experiment's authority, not dashboard authentication or M4 merge approval. |
| Supervisor → roles | Root-owned boot/nonce/source/catalogue/UID-bound permit; explicit bootstrap; live root SO_PEERCRED PID/UID; fresh challenge per effect; no positive cache. Only fixed scenario subjects and ordered typed checkpoints. | Root/kernel/installed controller are trusted. An administrator can deliberately automate a PTY or change trusted code; no cryptographic human-presence claim. |
| Roles → worker | Distinct real/saved identities/groups/capabilities, private Unix socket and exact config hashes. Typed worker protocol rebuilds approved arguments. Policy identities allow the same repository's fixed profiles without cross-profile adoption. | Group modes supplement kernel peer checks. A compromised worker can access its own dedicated Codex auth; it must not hold controller credentials. |
| Launch → kernel scope | Durable intent and single dispatch, root-owned installed launch helpers, self-placement through owned cgroup descriptors, acknowledged placement, fixed attempt/image/resource limits. Create/source handoff/start now also require an exact active scenario. | Helper SHA enrollment identifies installed bytes; package ownership is not remote package-signature verification. Rootless and nested behavior still require the final Ubuntu layout. |
| Client → relay | Network-none outer client, private Unix bridge, exact two CONNECT destinations/443, strict Host/SNI, safe DNS answers, validated numeric peers, end-to-end TLS, bounded routes/streams/lifetime. Relay/resolver/client share owned aggregate resources. | Opaque TLS cannot enforce encrypted paths or attest server internals. Trusted-client compromise/domain fronting, ECH or new required hosts remain explicit risks or fail-closed incompatibilities. |
| Tools → secrets/network | Named read-denial policy and actual inner mount/PID/network boundaries; Code Mode separate bwrap host with closed inherited audit/socket descriptors, cleared environment and no in-process fallback. Hooks/browser/plugins/startup overrides stay disabled. | A policy string or proxy variable is not isolation proof. Actual command/control and sampled kernel helper observations are required; finite witnesses are not exhaustive sandbox assurance. |
| Auth → evidence | Dedicated device auth uses the same restricted relay; no owner auth adoption. Loopn reads metadata, never credential content. Code Mode completion comes from a private trusted gRPC witness; builtin helper identity/isolation comes from the root cgroup observer. | No model summary or zero exit proves tool execution. Missing tool/protocol/sampling evidence remains MANUAL_REQUIRED. A matched Code Mode cell does not prove every cell. |
| Refresh → evidence | Validated auth/model route booleans, atomic dedicated auth-file identity replacement and successful model completion. No auth bytes printed/hashed/copied by Loopn. | This is source-attributed inference in the pinned hook-free client, not decrypted HTTP proof. No natural refresh means an open gate, not a forced-token experiment. |
| Stop → source | Fence launch/relay, stop owned aggregate, require actual empty receipt, remove owned container/socket, then bounded regular-file capture. Agent mutable custody remains separate from immutable verifier custody. Lost final reply reconciles the existing receipt only. | CLI exit, container absence, equal-looking request fields or an absent post-reboot path cannot prove descendant stop. Unknown outcomes retain the slot. |
| Source → verification | Exact GitHub base reconstructed from bounded blobs without clone/config/hooks; reviewed path/diff/test gates; frozen tree and actual ordered command/exit/cleanup receipts. Native acceptance adds an exact-content guard before the first pipeline tick. | Allowed content/path policies are conservative, not proof against all malicious source or test weakening. The independent verifier still executes source only in its reviewed isolated job. |
| Verified tree → GitHub | Exact tree/parent/branch, durable writes/intents, conditional object read-back and PR reconciliation. Controller-only private scoped token; write gate binds the approved publishing subject before token access. | A stolen PR-write credential may permit merges through GitHub outside Loopn. Controller trust and credential scope are essential; the adapter supplies no merge endpoint. |
| PR → exact CI | Both base/head workflow blobs, action commit, image/command contract, exact PR head, latest workflow attempt, actual producer/check/run/job linkage and complete successful steps. Unexpected collection failures retain WAITING_CI/slot. | Trusted API step metadata plus reviewed workflow is an attestation under GitHub trust, not runner cryptographic measurement. Standard hosted runner family is mutable. No hosted workflow is activated by this PR. |
| Crash/expiry → recovery | Independent parent/deadline/boot-time watchdog also observes root-supervisor EOF/heartbeat; owned cgroup descriptors only. Static service has no restart/boot activation; final manager stop is separate from per-job cleanup receipts. | Live watchdog EOF is prepared; unit death/sleep/reboot remain separate native gates. Expired admission cannot be used to relaunch or fabricate cleanup; private state is retained for reconciliation. |

## Findings corrected during this increment

1. **The unconditional gate had no safe finite trial path.** Added an independent
   installed root/TTY supervisor and narrowly bound explicit role bootstrap.
   The production adapter still always rejects, even inside a supervised session.
   No scheduler/report/env flag can enable the finite path. Its stage/subject
   checks also cover handoff, reserve, create and start rather than only exec.
2. **Baseline JSONL does not expose every tool path.** Pinned source maps some
   events away. A completed model message cannot establish Code Mode or builtin
   filesystem isolation. Added the narrow trusted gRPC completion witness and
   metadata-only root observer. Missed/unsupported traffic never becomes PASS.
3. **The audit channel itself could become authority for untrusted Code Mode.**
   Its wrapper preserves one private FD only into the trusted namespace proxy;
   that proxy is non-dumpable and closes extra FDs to the host child. `/out` is
   absent from the Code Mode mount tree and denied to other tools. The outer
   client checks peer UID and plan nonce. Kernel observation separately rejects
   unexpected Code Mode socket inheritance. Root/worker/runtime remain trusted.
4. **A probe below a denied `/policy` parent would recreate the old mask problem.**
   Its exact readonly public pathname is now `/m2_probe.py`; directory denial
   tests actual read permissions instead of O_PATH on an empty mask. Credential
   probes use metadata-only O_PATH and never open credential contents.
5. **The one allowed task needed an exact output guard before any publication.**
   Added a trusted coordinator candidate guard, applied on the first frozen
   result and READY replay. The acceptance task permits one fixed file/content;
   independent verifier/publisher/CI still run normally afterward.
6. **A downstream first-tick CI error could enter source-result handling.**
   Narrowed that exception boundary so downstream failures retain their own
   durable WAITING_CI state and exclusive slot. No agent retry is authorized.
7. **A rejected initial root approval could stop someone else's service.**
   Cleanup may stop units only after this supervisor successfully starts its
   exclusive broker and dispatches its own unit start. The rejection path is
   regression-tested to perform no unit mutation.
8. **A manager stop was too easy to conflate with aggregate cleanup.**
   Final report sealing adds a separate SESSION_TEARDOWN result; individual
   cgroup receipts remain mandatory. A failed stop/seal produces non-success.
   Stale runtime files are not adopted or blanket-deleted.
9. **Unknown install/CI values must not be convenient executable placeholders.**
   Added exact published image/action pins and literal inactive workflow bytes.
   Actual host hashes and actual target workflow ID are bound only during
   approved setup/activation. Unknown IDs or changed helper bytes block plans.
10. **CI's checkout directory contained Git metadata absent from local intake.**
    The common verification command now excludes `.git` when making its private
    test copy. The actual copy behavior is tested with a synthetic Git metadata
    canary. CI and the independent verifier receive the same tracked source;
    checkout credentials remain disabled. The literal dormant workflow is
    regenerated from the same reviewed command, without activating it.
11. **M1's startup fence correctly paused the prepared acceptance seed.**
    Keeping its old approval would either block the native task or tempt an
    unsafe general recovery bypass. M1 is unchanged. After the new root PUBLISH
    confirmation, a separate M2 grant accepts only the first runtime open of
    the exact pristine one-phase/one-task seed, with zero attempts and the exact
    fenced version/state/manifest/policy. It records fresh authority bounded by
    both 300 seconds and the current root session. Replay, changed state and any
    previously started journal fail. No interrupted work is reauthorized.
12. **Observer metadata must remain bounded and fail closed on an unsafe helper.**
    Cumulative process identities and auth-file identity replacements now have
    fixed caps, not only per-scan bounds. Exceeding them blocks acceptance.
    A recognized helper with unexpected real/saved IDs cannot be ignored as
    mere absence, and an unsafe verdict remains sticky after other positive
    observations. No credential content or process log is retained.

## Native acceptance limits that remain visible

The installed image, ELF loaders/CA paths, nested bwrap privileges, rootless
service mappings, kernel observer visibility and actual pinned protocol traffic
have not run in Work. Existing Alpine tests do not prove those composed facts.
No direct networking, privileged mode, disabled AppArmor, broad owner HOME,
new packages, alternate model service or paid API can substitute.

The root observer is a small new trusted component with bounded sampling of
one auth attempt's owned cgroup. PID birth and scope/executable identity checks
reduce alias/reuse errors; they do not eliminate observation gaps or prove every
untrusted tool invocation. Unknown/unstable/missed processes yield no positive
witness. Root policy/source review and the finite live trial are complementary.

The readonly ASCII PPM positive fixture preserves the original UTF-8-only source
contract. Pinned builtin image code accesses the sandboxed filesystem before
codec decoding, but actual image-tool availability/decoder support is not
promised. If the intended filesystem path cannot be positively observed,
AUTH_FILESYSTEM remains open rather than treating a refusal or decode error as
credential-denial success.

The recovery scenario deliberately severs the root watchdog connection while a
detached descendant is alive. It is not a systemd unit crash, laptop sleep or
reboot. Existing recorded tests exercise wider lost-reply/stale-CI/restart
counterexamples. The report keeps deliberate native reboot/unit-recreation work
MANUAL_REQUIRED, subject to separate disruption approval. No generic retry is
added to recover uncertainty.

The first finite session may end before token refresh is due. Retained-auth mode
skips prior layout/recovery/enrollment and requires fresh current witnesses and
another root approval. It cannot reset a started publication seed or resume an
unknown task. No session grants future production execution, regardless of exit.

## Verification and release disposition

The new test file covers supervisor default denial, peer/nonce/subject/stage
rules, expiry/suspend, retained-auth restrictions, malformed/fragmented protocol,
command/control spoofing, kernel evidence rules, config/run-plan binding,
dormant seed custody, original first-tick CI regression, exact output guard and
no foreign unit stop after approval rejection. The full offline manifest records
the final batch and all preserved baseline hashes.

Offline results establish Work behavior only. The acceptance procedure and
installation/rollback plan are ready for review; all action scopes remain
unapproved. Do not merge this or earlier PRs, install, authenticate, execute a
native session, activate CI, alter host policy, spend or modify KVStore/EPYC.
M2 remains open until the owner reviews actual final-environment evidence and
the supervised exit task, including any explicitly accepted remaining limits.
