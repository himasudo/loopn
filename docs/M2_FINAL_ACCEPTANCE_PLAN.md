# Revised M2 final acceptance plan

Status: planned, not executed. This document does not change harness-owned acceptance configuration.
The product correction's focused tests are recorded separately in `AUTOPILOT_FINDINGS.md`.

Build one controller-owned runner after the revised M2 slice is implemented and independently reviewed.
The runner must bind a single immutable source manifest containing paths, modes and content hashes,
the independently checked baseline Git identity where objects are available, the candidate revision,
the runner's own hash, the trusted baseline-check manifest and all enrolled policy identities.
Uncommitted source must be identified by its complete content manifest, never just the checkout's HEAD.
Recheck that manifest before and after testing and before publication; any change invalidates the result.
Original commit/tree fields supplied to a policy remain claims until their Git objects are independently checked.

Use static filesystem/AST inventory before importing tests. Discover every `tests/test_*.py` module in
the immutable baseline and candidate, and every test case exposed by the eventual unittest loader.
Inventory helpers and transitive test imports too. Produce a reviewed classification for every module;
new or unclassified modules must stop selection rather than disappear silently. Include all relevant
existing configuration, source/secret, workspace, import compatibility, store/migration, admission,
lease/lifecycle, worker/jobs/handoff, verification/verdict, publisher/CI, controller and pipeline tests.
Use the immutable baseline versions of existing checks against candidate code; candidate test edits
are supplemental. Include new reviewed regressions from the candidate as an additional check source.
Neither candidate discovery nor candidate-controlled runner configuration can remove a baseline check.

Exclude historical Duo and frozen PR #18 Scope A execution from this revised M2 runner explicitly,
including `tests/test_scope_a_setup.py`, `tests/test_scope_a_diagnostics.py` and
`tests/test_scope_a_recovery.py`. Never execute or import `tools/m2_scope_a_recover.py`.
Record these exclusions as outside this runner's scope, with no pass or skipped-pass credit.
Audit test imports before loading; no test may activate native/privileged code, services, model
authentication, external networking or real GitHub writes under this offline runner. Do not weaken
source custody to make fixtures run. Existing fixtures that require writes outside the permitted
checkout or unsafe ancestor custody require an independently authorized harness environment;
they cannot be waived as passing here. Do not repurpose HOME or change host/VM permissions.

The same invocation must discover and require all three implemented regression groups below;
an empty group, missing case or import/discovery error fails the run. Freeze the final case inventory
at review time instead of assuming a historical test count.

| Mandatory group | Current entry point | Required evidence |
| --- | --- | --- |
| F01 protected matching | `tests.test_verification_regressions.F01MatcherRegressionTests` | Zero-directory recursion, grammar rejection, deep negative cases, component and character polynomial work bounds, 100 rules, no compilation during matching. |
| F02 test-source authority | `tests.test_verification_regressions.F02TestSourceRegressionTests` | Explicit genuine source permission, config/dependency/security/script/deletion refusals, immutable baseline check bytes, worker intake rejection, acceptance-tree receipt binding, legacy identity. |
| F03/F08 policy trust | `tests.test_verification_regressions.F03PolicyTrustRegressionTests` | Fake identities/methods/subclasses refused, exact type, immutable canonical rules, recomputed document binding to enrollment, scope constructor/factory/document validation, source-policy roundtrips. |

Run the selected checks through one orchestrator with one aggregate result and per-case evidence,
using only reviewed schedules and bounded repetitions. Report actual discovered/executed counts,
failures, errors, skips, commands, revision/content hashes and environment details. An unmet required
check, a fixture/custody error, missing immutable input or skipped required test prevents acceptance.
Keep recorded fixtures labelled simulation; they do not establish native isolation or live publication.

As later M2 tasks implement behavior, add corresponding integration/fault tests to this same inventory.
The following are future obligations, with no pass status in this correction:

- Durable DB-backed worker -> all repeated schedule entries -> source/stop evidence -> receipt ->
  offline publisher, with candidate code plus immutable baseline tests, and complete command ordinals.
- Lost or duplicate handoff/launch outcomes, restart, interruption, failed repetitions, partial receipts,
  stale generation/policy/source, tampered acceptance trees, and blocked publication until reconciliation.
- Non-default source-policy propagation through the actual approved daemon enrollment path, beyond
  current decoder roundtrips and fail-closed behavior.
- Required GitHub publication integration, exact head/base and receipt validation, replay/idempotence,
  unknown external outcomes, CI gates and no merge. Offline fault tests come first; any real external
  writes need separate explicit authorization and remain required later M2 scope.

The frozen PR #18 v2 recovery ZIP and r3 source archive are absent from this harness. They must not be
synthesized or counted as tested. The literal `/var/tmp` capacity/custody contract, helper pins,
privilege isolation, single-attempt policy, closed native gate and 10 GiB headroom remain unchanged.
Completion of the offline runner is review evidence for its stated scope, never supervisor approval,
native acceptance or complete M2 acceptance by itself.
