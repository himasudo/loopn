LOOPN DUO — BOUNDED AGENT-EXECUTION RESTORATION.

Work only in this isolated existing-worktree copy. This is an implementation task,
not authorization to activate, run privileged tests, edit VM policy, or publish.
Keep the current pinned HEAD, preserved history, earlier source fixes and evidence.
Do not restart Duo, change job budgets, clean tracked bytecode, or rewrite receipts.

KNOWN CONFIRMED FAILURES (do not re-diagnose the earlier 389-test run):
A) tools/duo/agents.py Agent.env(ctx) supplies DUO_ROLE, DUO_ROUND,
   DUO_WORKSPACE, DUO_LAST_MESSAGE. Runner.call_agent hands them to
   sandbox.wrap(), but tools/duo/sandbox.py now refuses every nonempty env.
   It also causes sandboxed test commands' PYTHONDONTWRITEBYTECODE to fail.
B) Sandboxed Claude implementer is refused before token lookup. Previous code
   leaked CLAUDE_CODE_OAUTH_TOKEN via bwrap --setenv/argv. The stopgap fixed
   that leak by disabling functionality, not by implementing safe transport.
C) --ro-bind / / plus broad ~/.local re-exposure is NOT confidentiality.
   Read-only host filesystem mounts may expose secrets and Unix sockets.
D) Nested bwrap and AppArmor tests differ across environments. Existing
   readiness-only checks are not independent containment attestation.
E) GitHub PR publishing is P0. Preserve the already developed transport,
   branch protection, credential filtering and exact-revision checks.
   Never add auto-merges or push to real GitHub in this pass.

MISSION: implement a genuinely functional, fail-closed sandboxed agent launch,
not another new refusal-only hardening layer. Focus on the agent execution path;
keep the incomplete operator validation controller as a separate release gate.

MANDATORY DEVELOPMENT REQUIREMENTS:
1. Implement a minimal, narrowly allowlisted nonsecret environment handoff for
   DUO_* metadata and PYTHONDONTWRITEBYTECODE. Verify strict names/types/sizes,
   reject arbitrary injection and ambiguity, and preserve exact role boundaries.
2. For the Claude access token, design/implement an owned secret FD or equivalent
   *non-argv* handoff with controlled inheritance, close-on-exec discipline,
   timeout/interrupt/process cleanup, strict lifetime and no refresh token in
   untrusted view. Never put secret values in bwrap argv, generated launcher
   argv, diagnostic logs, job reports, environment of unrelated processes,
   Git, or any shared/mounted file. A launcher itself must not run arbitrary
   host-side agent code or turn a token into a reusable unsandboxed capability.
   If the necessary process API cannot support this safely, document a precise
   blocker and keep launch refusal; do not claim it works.
3. Coordinate changes across sandbox.py, agents.py, supervisor.py and launch
   ownership so that actual implementer/test invocations can use the handoff.
   Preserve durable identity-before-exec, timeout, cancellation, process-tree
   teardown, private homes, no_new_privs, capability drops, and namespace denial.
4. Replace unsafe broad host mounts only with a narrow, verifiable runtime
   allowance. Do not substitute an incomplete mount allowlist that breaks the
   CLI, and never expose operator Claude/Codex refresh tokens, arbitrary
   ~/.local contents, host Unix sockets or unrelated users' data. If immutable
   runtime rootfs provisioning is required, treat it as a separate operator
   prerequisite and report the exact missing artifact; do not weaken policy.
5. Review the *actual* Claude and Codex binary/runtime dependencies and role
   paths from supplied source. Ensure regular sandboxed command fixture,
   Codex reviewer and Claude implementer behavior is clearly differentiated;
   do not introduce an unsandboxed fallback or disable security tests.
6. Add offline regression tests: nonsecret metadata is passed safely; dummy
   secrets never appear in command lines, exceptions, reports, transcripts or
   stored files; illegal environment variables fail closed; FD and process
   closure on error/timeout; no forbidden mounts; refusal paths are tested.
   Include a functional scripted-agent launch contract test (if actual bwrap
   cannot run in managed Codex sandbox, document that as unexecuted runtime
   acceptance rather than fake or skip it).
7. Run the relevant new and pre-existing offline tests inside the existing
   Codex workspace-write sandbox with no shell network. Capture exact commands,
   exit codes, test counts, failures and skips. Do NOT rerun the complete
   independent VM suite here. Do not change or skip its acceptance assertions.
8. Produce AGENT_EXECUTION_REPORT.md with precise changes, runtime feasibility,
   passing/failing tests, all known limits, operational prerequisites, exact
   independent acceptance next steps, and whether Claude+Codex agent launches
   are genuinely enabled. Explicitly mark NOT READY if any requirement is unmet.

NO privileged commands, package installs, actual credential access, network
shell operations, GitHub publish/merge, commits, installation, VM operations or
changes outside this workspace. No retroactive verification claims.
Work autonomously as far as source changes and offline regression tests allow.
