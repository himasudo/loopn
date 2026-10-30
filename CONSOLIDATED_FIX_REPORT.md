# Consolidated correction pass

Decision: **STOP for acceptance, adoption and release**. Offline corrections are
reviewable; independent containment and unchanged acceptance remain unresolved.
No production-readiness claim. No historical diagnostics or full suite rerun.

## Evidence and scope

Preserved integration commit `d7fed9e7064f1d2fa330eb3081d1b4e235152043`,
baseline tree `5f098c82bbcd6995933b14bc1aa3178fef36200e`.
Read `CONSOLIDATED_TASK.md`, `PRIOR_REPAIR_MANIFEST.json`, candidate source/tests,
prior `.duo-two-blocker-repair.aDJJyN9r/evidence/SUMMARY.json` and its
`working-tree/DUO_BLOCKER_REPAIR_REPORT.md`, the snapshot repair report, and
`duo-repair-host-check/{sandbox.json,sandbox.log,full-suite.log,verify.log}` in
the parent development directory. These are existing records, not new validation.
The host record says 25 sandbox tests / zero skips / passed and explicitly
`independent_validation:false`. It does not establish nested VM acceptance.

User-supplied independent VM results remain authoritative: snapshot 13 passed;
GitHub 122 passed; supervisor 1 failure/35; sandbox 8 failures, 9 errors, 2 skips/25;
full suite 389 tests, 11 failures, 9 errors, 2 skips. Never sum these as independent
unique defects: suite failures overlap. Detailed independent VM raw logs were
not included in this workspace; exact original commands/statuses beyond supplied
facts must not be invented.

## Single failure-classification matrix

| Context / prior issue | Classification and evidence | Required behavior / disposition |
| --- | --- | --- |
| Ordinary developer shell; historical host bwrap success | Existing host record passed, different UID/policy layer from nested VM | Allow rootless namespaces only when local prerequisites and actual role view pass; no inference about another layer |
| Codex managed sandbox; previous namespace refusal | Expected restricted/nested-policy context; prior report quotes “No permissions to create new namespace”; current pass does not reprobe | Fail closed for additional namespace launches; offline mocked tests only |
| Duo implementer agent | Parent supervisor creates bwrap view; tool children are already contained. Historical implementer exit 1 alone has no proven cause | Parent must support required namespaces and Landlock. No assumption that arbitrary tool children should create more namespaces; denial in that context is expected unless explicitly reviewed |
| Duo test runner | Parent launches `tests` view with private net/user/PID/IPC/UTS/mount namespaces | Gate that same role/context. Tests requesting another Duo sandbox need an independently contained worker that supports nesting; never bypass assertions |
| Trusted VM validation worker, outer net namespace | Infrastructure-policy mismatch suspected; old launcher did not bring outer lo UP | Must permit rootless nested bwrap while retaining outer containment; down loopback is a distinct fixture prerequisite failure, not proof of AppArmor denial |
| Missing probe.txt, beat, test-1.out; sandbox 8 failures/9 errors; supervisor 1 failure | Launch failure hypothesis supported by missing outputs, exact cause unproven | Preserve raw errors/role/argv/status. Do not relabel missing files as an application defect or a pass |
| Nested namespace creation refusal | Could be AppArmor, seccomp, sysctl, mappings, capability or kernel policy | Classify explicit network errors separately; generic EPERM remains policy/nested denial, not an AppArmor diagnosis |
| Adoption fingerprint content/mode/symlink assertion | Proven test fixture defect: chmod 0600 can be a no-op under restrictive umask; source already hashes content/mode/link targets | Set initial 0644 and retain all assertions. Source also demonstrably omitted root directory metadata; include root and test root mode change |
| Snapshot identity and GitHub transport blockers | Previously focused passing evidence, source repairs preserved | No historical replay; independent final candidate regression still required |
| Two independent VM skips | Source identifies likely sites, raw per-test VM skip lines missing | Explicit disposition below; never count as verified |
| Full suite 11 failures / 9 errors | Overlapping sandbox symptoms plus independent adoption assertion; exhaustive per-test attribution unavailable | No claim that all have one cause; unchanged full acceptance required after changes |

## Changes

* `tools/duo/readiness.py`: typed read-only readiness interface. Records role,
  exact credential-free probe command, full stdout/stderr, exit status (null if
  no exit was observed), parent UID/GID/groups, maps, namespace inodes, AppArmor
  label, namespace sysctls, cgroup, process status (caps/seccomp/NNP), bwrap mode/
  owner/file capabilities and loopback flags. Collects inner role/identity/maps/
  status/namespaces. Missing observations remain explicit. No policy mutation.
* Root execution and setid/file-capability/replaceable bwrap are refused. Probe
  success needs nonzero identity, no effective/permitted/ambient capabilities,
  NNP, hidden home credential files and distinct required namespaces. Malformed
  output, timeout, role/identity mismatch or context changes fail closed.
  Network/loopback/credential diagnostics have separate statuses. Permission
  text alone cannot distinguish LSM from seccomp/sysctl denial.
* `sandbox.available()` checks both actual role policy shapes without preparing
  a home. `sandbox.wrap()` repeats an inert probe using its concrete assembled
  mounts, namespace flags, role and Landlock path before returning an expensive
  launch command. Caller environment/credentials and application payload are
  excluded from the probe; required identity/path environment is retained.
  Exact probe argv is evidence, not a fabricated copy of the application argv.
  Added explicit rootless user namespace and capability drop. Tests cannot
  request shared networking. No fallback or cached readiness result.
* `supervisor.py` retains readiness-denial evidence in a security event and
  blocks with security status instead of treating it as an unexplained bug.
  Early admission/segment failures retain JSON readiness evidence in the reason.
* `adopt.py` includes root metadata in its fingerprint. Existing content,
  descendant modes and no-follow symlink target handling retained. The fixture
  now establishes an actual mode transition. Fingerprinting is not an atomic
  filesystem snapshot; use quiescent input as before.
* New offline tests cover denial/refusal, namespace/identity/policy context
  discrepancies, per-role probes, raw evidence, partial timeout output,
  privileged bwrap refusal, network override refusal and root metadata.
* `validation/TRUSTED_VM_ACCEPTANCE_DESIGN.md` supplies the separate operator
  specification and narrow AppArmor review proposal. **NOT-READY**, deliberately
  no executable unsafe launcher. No profile or sysctl was applied.

READY means observed launch prerequisites only. This interface is not an
independent verifier and does not certify all negative security properties.
The optional outer loopback check reads interface flags; it cannot prove
localhost socket fixture behavior or initialize an interface. Namespace/LSM
state may change after a probe; actual bwrap failure still must stop launch.

## Security invariants and limits

| Invariant | Current correction evidence and remaining acceptance |
| --- | --- |
| Outside-workspace writes denied | Existing RO root / explicit RW binds preserved; real denial assertions unchanged, not executed here |
| Host secrets and sockets denied | Home credential probe added, private home/run masking retained. Whole RO root and `.local` re-exposure are **not** a complete confidentiality proof; outer allowlist mounts required. Independent acceptance pending |
| Network egress denied | Test private net cannot be overridden. Agent policy intentionally permits TCP 443/53 and does not restrict UDP; this is **not** total egress denial. Trusted worker must deny all external traffic in outer namespace; pending |
| Private home | Existing recreation retained; probe checks known credential files, not every possible secret; independent negative canaries pending |
| Symlink escape resistance | Existing workspace/audit guards retained; no new live escape acceptance performed |
| No capabilities/new privileges | Explicit cap drop/userns; child NNP/effective/permitted/ambient checks; root/setid/file-capability bwrap refused; actual runtime acceptance pending |
| Descendant SIGKILL cleanup | PID namespace/die-with-parent retained; independent process/cgroup teardown acceptance pending |
| No privileged candidate execution | Readiness refuses UID/EUID 0, tests run nonprivileged. Trusted root may only manage launch/evidence/policy; no candidate import |
| Strong mandatory assertions | No sandbox acceptance test changed, removed or newly skipped. No host network workaround, sudo or policy relaxation |
| Provenance and historical identities | No commits, branch movement, installed CLI writes, job/goal/budget changes, receipt rewrites or bytecode writes. Candidate files are not verifier attestations |

## Skipped-test disposition

The only explicit runtime skip sites in current sandbox source are:

1. `tests.test_duo_sandbox.SandboxRequirement.test_sandbox_available_when_verification_requires_it`:
   `host-side verification not requested (LOOPN_DUO_REQUIRE_SANDBOX unset)`.
2. `tests.test_duo_sandbox.SandboxedJobs.test_claude_agents_get_only_the_access_token`:
   `no Claude credentials on this host`.

There is also a class-wide unavailable-sandbox skip decorator. The recorded
25-test run with two skips is consistent with these two explicit sites, but
source alone cannot establish the exact VM skip identities/reasons. Missing:
independent VM verbose per-test skip lines and its REQUIRE_SANDBOX/credential
fixture configuration. The separate existing host log has zero skips. Do not
substitute it or assert these likely names are independently confirmed. Strict
future acceptance sets REQUIRE_SANDBOX=1 and uses isolated synthetic credential
fixtures; reject every skip rather than deleting a mandatory assertion.

## Executed focused tests

All commands were offline in the existing Codex sandbox, nonprivileged,
non-nested, with `PYTHONDONTWRITEBYTECODE=1`. No sandbox test module was imported
or real readiness probe invoked. Adoption tests use temporary fixture paths;
the installation fixture never targets the real installed CLI.

Command: `PYTHONDONTWRITEBYTECODE=1 python3 -m unittest -v tests.test_duo_readiness tests.test_duo_pipeline.Adoption`.
Progressive results as coverage was added: 15/15, 17/17, 19/19, zero skips;
final post-review result: **20 tests passed, zero skips, exit 0**.
Raw final output: `validation/offline-unit-tests.log`. `git diff --check` passed.
AST parsing of the six correction Python files passed. A read-only hash check
confirmed prior pipeline/publisher/transport identities and both untouched prior
test files against the supplied manifest. All 11 tracked bytecode files match
HEAD byte-for-byte. `validation/CORRECTION_SOURCE_MANIFEST.json` records source
hashes/modes and bytecode names; it explicitly is not independent validation.
No full suite, real GitHub, sudo, remote access or host validation performed.

## Durable STOP / GO

GO only for independent review of this source delta. STOP for activation,
release and any claim that the historical VM failures are resolved. On
`loopn-ubuntu-test`, independent controller must implement and review the exact
outer network/loopback, mount allowlist, UID/maps, LSM/seccomp, cgroup watchdog,
immutable runtime and evidence prerequisites in the validation design. Audit
proof must precede any exact-executable AppArmor accommodation; no generic
Python/shell/bwrap unconfined exception. Required namespace inheritance and
profile transition safety remain unverified premises.

Release may proceed only after independently captured actual unchanged
supervisor/sandbox acceptance, no unexpected skips, denied external network /
secrets / host access, clean descendant teardown and exact provenance, followed
by a complete full-suite run after every final source/policy change. Preserve
all older jobs, commits, budgets, tracked bytecode, receipts and installed CLI.
The unresolved independent worker boundary prevents a comprehensive acceptance
claim. This report is candidate-authored development evidence only.

BLOCKED
