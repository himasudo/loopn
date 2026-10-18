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
**241 tests**, including all 40 unchanged
M1 regressions. Native agent execution, verification and publication remain
unavailable; recorded results cannot establish laptop security or authorize live
publication. See [M2 scope and gates](docs/M2.md) and the
[current Work verification record](docs/M2_Gap_Probe_Verification.json).

P04/F03 already passed on the Ubuntu laptop. The owner's r6 direct sandbox run
also passed all 11 scoped checks: the fixed payload, synthetic read/denial and
alias controls, private network namespace/routes and unchanged host canaries.
C04 remains partially verified because this run used no authentication or model
client. The [security ledger](docs/M2_Security_Evidence.md) preserves those
completed checks. The subsequent authenticated r6 turn completed without an
observed command; it remains inconclusive. The r7 reporter now preserves safe
event/item-type counts and typed CLI diagnostic categories without accepting
them as passes. Its authenticated synthetic profile explicitly disables login
shells, snapshots and unnecessary app/plugin/multi-agent surfaces. See the
[single opt-in trial](docs/M2_Laptop_Gap_Probe.md), after review. Do not repeat
M0, launcher inspection or the successful direct sandbox run. Neither the
report nor a synthetic trial enables the native worker.

The latest Ubuntu r7 result confirms a CLI diagnostic item, two agent messages
and no command execution. Its ENOENT cause remains unresolved. Further
authenticated retries are on hold. The r8 tool adds an authentication-free
named-profile/compiler and environment check using a fixed command, empty
temporary HOME/CODEX_HOME, file-only credential storage and managed requirements.
It exercises a layer the successful raw-helper check bypassed. No model session
is requested, and its outcome cannot establish authenticated exec acceptance.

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
