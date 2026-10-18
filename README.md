# Loopn

Private, self-hosted engineering orchestration for an owner-operated Ubuntu machine.

M1's durable local core is merged. Its **40-test suite passed on the owner's
Ubuntu laptop** on 17 October 2026; the original core and regression tests are
retained unchanged.

M2 is being added in reviewable increments. The first provides detached,
bounded source snapshots, immutable Git tree identities, controller-owned Git
plumbing, conservative candidate gates, independent verification contracts and
pinned Codex JSONL/report ingestion. Subsequent increments add exact-revision CI
policy and a durable publication/reconciliation protocol with fixture transports.
The read-only CI collector, advisory history importer and separately reviewed
opt-in laptop feasibility tool bring the complete offline Work batch to
**329 tests**, including all 40 unchanged
M1 regressions. Native agent execution, verification and publication remain
unavailable; recorded results cannot establish laptop security or authorize live
publication. See [M2 scope and gates](docs/M2.md) and the
[current Work verification record](docs/M2_Helper_Verification.json).

The main adapter parser rejects typed CLI diagnostic/error items even when the
process exits zero and the turn completes. Missing, malformed or unreviewed
item types also block ingestion. Recognized item labels remain advisory;
accepting a label grants no tool permission or verification authority. Raw
payloads and diagnostic messages are discarded.

P04/F03 already passed on the Ubuntu laptop. The owner's r6 direct sandbox run
also passed all 11 scoped checks: the fixed payload, synthetic read/denial and
alias controls, private network namespace/routes and unchanged host canaries.
The owner's subsequent Ubuntu r8 named-profile run has **12 PASS, 0 FAIL,
0 SKIP and 1 MANUAL_REQUIRED**. It establishes the standalone configuration
compiler and synthetic command-environment path, including HOME/nested/alias
denial, private network/route observations and unchanged canaries. A synthetic
client marker was absent; this does not inventory real credentials. It used
empty temporary HOME/CODEX_HOME, file-only credential storage, managed
requirements and no login/model session. The remaining entry is NATIVE.

C04 remains PARTIAL. The owner's r9 Ubuntu run adds **B00 PASS**: all 11 controls
passed through the model-free stdio execution backend. The later authenticated
stage emitted one CLI diagnostic item, two agent messages and no command
events, followed by a completed turn and process exit zero. G01 and NATIVE
remain MANUAL_REQUIRED; authentication and command enforcement were not
established. The generic ENOENT has no confirmed cause. Older authenticated
commands remain on hold. The
[security ledger](docs/M2_Security_Evidence.md) and
[probe status](docs/M2_Laptop_Gap_Probe.md) preserve these scopes. No laptop
rerun of those passed checks is requested. Do not repeat M0, launcher
inspection, r6 direct helper or r8 named profile. No report enables the worker.

The [r9 startup check](docs/M2_Startup_Check.md) is now a historical trial;
**do not repeat it**. Its [owner evidence](docs/M2_Startup_Evidence.json) records
the completed backend controls separately from the unsuccessful later stage.
The [startup investigation](docs/M2_Startup_Investigation.md) records a known
staging omission for Code Mode and its limits: the report does not identify
whether that dependency was selected or caused this failure. The diagnostic
revision separates stderr, protocol-error and CLI-diagnostic classifications
without retaining private messages or changing execution/security policy.
The [runtime-bundle increment](docs/M2_Runtime_Bundle.md) now stages exactly
three reviewed binaries, including the host, and binds their hashes/layout to
the repository policy and frozen attempt. It is a custody prerequisite with no
execution or enrollment authority. The completed owner r11 inventory observes
the existing CLI hash and a trusted sibling Code Mode host. R00 remains
MANUAL_REQUIRED because the inventory omitted a known parent-resource bwrap
candidate already used by the earlier successful stager. This validator bug
does not establish that the installed helper is missing or revoke earlier
passes. The [owner runtime evidence](docs/M2_Runtime_Evidence.json) preserves
the exact observations. r12 shares the existing three helper candidates and
adds --inspect-helper: the sole new local request reads only helper metadata
and hashes, without rehashing CLI/host contents, copying binaries, opening
auth/config contents or starting a subprocess/model session. Older execution
commands and the completed r11 inventory must not be repeated.

Run the complete offline batch from the repository root on Python 3.11+:

```bash
python3 -m unittest discover -s tests -v
```

No Python dependencies, credentials, sudo, network, containers or model calls
are required. The M2 Git-object comparison uses the installed system Git in
disposable private fixtures. Verification command results are recorded fixtures;
repository build/test commands are never executed by that adapter.

No automatic merging, paid API fallback, infrastructure provisioning, laptop
security-policy change or EPYC test is implemented.

[M1 implementation and Ubuntu evidence](docs/M1.md)
