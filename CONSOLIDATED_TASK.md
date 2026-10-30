You are working on an ISOLATED COPY of the preserved Loopn Duo two-blocker repair.
Do not use Duo's goal planner or alter any historical goal/job, installed CLI, branch or budget.

ALREADY CONFIRMED (do not rerun the historical diagnostics):
- Preserved integration commit d7fed9e7064f1d2fa330eb3081d1b4e235152043;
  baseline tree 5f098c82bbcd6995933b14bc1aa3178fef36200e.
- The snapshot identity repair and GitHub transport security repair have focused
  passing tests: 13 snapshot tests, 122 GitHub tests in the independent VM.
- Independent VM acceptance: SUPERVISOR 1 fail/35 tests; SANDBOX 8 failures,
  9 errors, 2 skips/25 tests; full suite 389 tests, 11 failures, 9 errors,
  2 skips. Full suite has already been run: do NOT rerun it in this task.
- Repeated missing probe.txt, beat and test-1.out, and implementer exit 1,
  suggest a shared sandbox launch failure. Exact cause still unproven.
- The previous trusted test VM launcher used sudo unshare --net --fork to create
  an OUTER network namespace, then launched Duo tests which themselves create
  Bubblewrap namespaces; loopback was not brought up in the outer namespace.
  Ubuntu 24.04 AppArmor restrictions may interfere with nested namespaces.
- INDEPENDENT failure: test_duo_pipeline.Adoption.
  test_fingerprint_detects_content_mode_and_symlink_changes;
  expected different fingerprints but got the same value.
- Two tests were skipped; their exact names/reasons need identification from
  existing test source and evidence. Do not remove/skip mandatory assertions.
- Existing candidate contains previously reviewed source changes to pipeline,
  supervisor, publisher and GitHub transport; do NOT discard these repairs.

MISSION: ONE COMPREHENSIVE CORRECTION PASS, WITH PERMANENT BUBBLEWRAP GATES.
This must not become a one-off workaround for the current test VM.

REQUIRED ROOT-CAUSE COVERAGE:
A. Inventory every intended launch context separately: ordinary developer shell,
   Codex managed sandbox, Duo implementer agent, Duo test runner, and independently
   trusted validation worker inside the test VM. Distinguish host bwrap success
   from nested bwrap refusal. Identify which context SHOULD allow additional
   namespace creation and which SHOULD fail closed by design.
B. Enumerate namespace and policy dependencies: Ubuntu/AppArmor profile and
   userns restrictions, user.max_user_namespaces and unprivileged_userns_clone,
   user/UID/GID maps, capabilities and seccomp/no-new-privileges, bwrap binary
   and arguments, PID/IPC/mount/net namespaces, cgroup and process containment,
   trusted root mounts and filesystem write boundaries, and rootless execution.
   Classify a missing/unsupported/denied prerequisite *before* any expensive
   agent round or full test suite. Do not assume all failures share one cause.
C. Treat network as its own dimension: outer --net namespace, local loopback
   initialization for localhost-only fixtures, nested network-namespace
   permission, and fail-closed egress denial. Do NOT solve loopback failure by
   connecting to the external network or sharing the host network namespace.
D. Distinguish application code bugs, test runner bugs, infrastructure-policy
   mismatch, and expected nested-denial contexts. Ensure a sandbox probe tests
   the SAME role, UID and containment context as the actual launch, rather than
   inferring success from a probe run at a different layer. Preserve raw error,
   exact command, exit status and role-specific reason code in evidence.
E. Preserve strong containment assertions: denied outside-workspace writes,
   denied host secrets/sockets, denied network egress, private home, symlink
   escape resistance, no capabilities/new privileges, descendant SIGKILL cleanup,
   and no privileged execution. A role passing `bwrap --help` is not acceptance.

IMPLEMENTATION AND TEST REQUIREMENTS:
1. Read previous evidence and candidate source, not rerun historical diagnostics.
   Build a single, explicit failure-classification table across all prior issues.
2. Fix proven defects inside this isolated workspace. Add a re-usable fail-fast
   'sandbox readiness' interface with typed outcomes (READY, POLICY_DENIED,
   NESTED_SANDBOX_DENIED, NETWORK_NAMESPACE_UNAVAILABLE, LOOPBACK_UNAVAILABLE,
   CREDENTIAL_OR_HOST_MOUNT_DETECTED, etc.); it must be read-only and must not
   change kernel, AppArmor, mount or user permissions. Adapt the enum to existing
   architecture and avoid speculative success assertions.
3. Add offline regression tests for status classification, role-specific
   probes, identity/namespace/policy discrepancies, preservation of detailed
   evidence, and refusal to launch under unsupported conditions. Add tests
   for negative security properties. Never skip a previously mandatory test.
4. Correct only independently demonstrated candidate-code defects including
   adoption fingerprint source/mode/symlink handling; do not misattribute all
   failures to bwrap. Identify all two skipped tests with reasons if existing
   records suffice, otherwise explicitly list evidence missing.
5. Design the separate OPERATOR-OWNED trusted VM acceptance launcher in
   validation/. If its isolation cannot be justified, deliver a NOT-READY
   design rather than executable unsafe shortcuts. Candidate-authored files
   are never independent verifier attestations. Avoid running candidate tests
   as root; root may only provide trusted launch/policy/evidence management.
6. For any necessary AppArmor accommodation, provide the narrowest documented
   reviewable profile design for the exact trusted executable and only in the
   isolated test VM; do NOT apply it or weaken host-wide restrictions. Explain
   why the proposed profile is safe, and explicitly flag any unverified premise.
7. Run only fast offline nonprivileged non-nested unit tests permitted in the
   existing Codex sandbox, with PYTHONDONTWRITEBYTECODE=1. No full 389-test
   suite or host validation during this correction pass. No sudo, policy
   changes, remote access, commits, push, merge, or real GitHub operations.
8. In CONSOLIDATED_FIX_REPORT.md include (a) failure matrix by context,
   (b) verified root causes versus hypotheses, (c) source changes and exact
   executed focused tests, (d) clear status for each security invariant,
   (e) skipped-test disposition, (f) exact prerequisites for independently
   operated acceptance on loopn-ubuntu-test, (g) an explicit durable
   STOP/GO decision. End with CANDIDATE_READY_FOR_INDEPENDENT_REVIEW or
   BLOCKED. Do NOT call it production ready.
9. A future release may proceed ONLY if the independent controller verifies
   the ACTUAL unchanged supervisor/sandbox acceptance, no unexpected skips,
   denied network/secret/host access, clean process teardown and provenance,
   and a complete full-suite run after all changes. Preserve older jobs,
   commits, tracked bytecode identities, receipts and installed CLI.

WORK AUTONOMOUSLY WITHIN THE ONE REPAIR WORKSPACE. The user has already provided
all historical diagnostics. Do not request another manual step to re-prove
previously recorded facts or burn another Duo planning budget.
