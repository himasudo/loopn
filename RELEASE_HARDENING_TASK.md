Loopn Duo consolidated security/release hardening in this isolated worktree.

Do not repeat historical snapshot or 389-test diagnostics. The October 30 review
verified current readiness/adopt source hashes and 20 offline unit tests.

NEW INDEPENDENTLY CONFIRMED SOURCE DEFECT:
- sandbox.wrap appends base_env values as bwrap `--setenv KEY VALUE` argv.
- supervisor.call_agent supplies CLAUDE_CODE_OAUTH_TOKEN in that env for Claude.
- A dummy token was verified to occur in bwrap argv. This leaks secrets through
  process argv visibility and potentially logging. FIX this before any adoption.
  Do not remove private-home/clearenv requirements or place refresh tokens in
  sandboxes. Use a secure FD/launcher design if needed, and test that neither
  bwrap nor wrapper argv, logs, reports, and state contain dummy secrets.
  Preserve bounded process lifecycle and no_new_privs. If full secure transport
  is not implementable with available source, fail closed and document blocker.

ADDITIONAL SOURCE REVIEW GAPS:
- `sandbox.wrap` publicly accepts `role='reviewer'` but readiness.check rejects
  that role. Confirm reachable paths, correct the contract or reject it explicitly,
  and add regression coverage. Do not silently unsandbox native reviewer actions.
- `--ro-bind / /` and re-exposed host ~/.local are not confidentiality boundaries.
  Review mount/secret/socket exposure and document or fix concrete reachable
  problems without broadly redesigning Loopn or weakening existing assertions.
- Agent Landlock limits TCP connect ports but not UDP. Do not claim total egress
  control; preserve actual access needed for provider APIs and independently
  block network for test workers.
- Readiness READY is only a prerequisite. Check all required contexts/roles,
  loopback behavior and exact runtime conditions. Do not turn a readiness pass
  into an acceptance attestation.

UNIMPLEMENTED RELEASE BLOCKER:
validation/TRUSTED_VM_ACCEPTANCE_DESIGN.md is NOT-READY. Produce an operator-
owned, testable *candidate* validation controller under a clearly separate
`validation/operator/` path, with safe defaults and no privileged execution in
this Codex pass. Explore using the disposable credential-free KVM VM as the
outer security boundary, with networking disabled by the hypervisor before
untrusted candidate execution, instead of stacking an unnecessary outer
`unshare --net` that caused nested-bwrap failures. Require independent review
of that design, and verify no host-shared files/sockets/agents and no other NICs.
If that topology cannot satisfy full isolation, do not implement a shortcut.
The controller must pin exact source/runtime/policy, keep trustworthy external
logs, require zero unexpected skips, and exercise unchanged supervisor/sandbox,
snapshot, adoption and GitHub tests, including negative canaries and descendant
cleanup. Its privileged setup must never execute candidate Python as root.
No host-wide AppArmor/sysctl weakening, no generic unconfined profiles; use only
independently reviewed appropriately restricted VM policy, if needed.
The controller must never modify the live dev installation or historical goals.
Do not run full acceptance until the trusted environment is independently
approved and available.

EXECUTION RULES:
- Modify only this isolated workspace. No network commands, git commits/pushes,
  VM operations, privileged operations, live service changes, reset, or goal resume.
- Run targeted offline unit tests where possible; preserve all evidence and
  record exact commands, counts, skips, failures, hashes.
- Add regression tests for the exposed argv secret and any actual code repairs.
- Do not weaken/skip existing sandbox or security tests to obtain a pass.
- Prepare RELEASE_HARDENING_REPORT.md with exact changes, tests, unresolved
  issues, and proposed operator-owned validation sequence. If blocked stop.
