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
**519 tests**, including all 40 unchanged
M1 regressions. Native agent execution, verification and publication remain
unavailable; recorded results cannot establish laptop security or authorize live
publication. See [M2 scope and gates](docs/M2.md) and the
[current Work verification record](docs/M2_Relay_Verification.json).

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
execution or enrollment authority. The completed owner r11/r12 inventory now
accounts for all three installed components. r12 R01 passed, finding the
parent-resource helper with the exact earlier digest. The
[owner evidence](docs/M2_Runtime_Evidence.json) retains each result's scope;
r11's original R00 remains MANUAL_REQUIRED rather than becoming a retroactive
pass. No more inventory command is requested.

The actual observed binary hashes/sizes are now in
[the runtime pins](policy/runtime/codex-0.163.0-linux-x86_64.pins.json).
parse_runtime_pins binds those controller-supplied bytes to explicit reviewed
relative source paths, producing a normal RuntimeManifest for the existing
policy-bound stager. It rejects uploaded reports, duplicate/extra fields and
unsupported content; it opens no files and grants no execution authority.
Private paths are not guessed or stored in the pins. See the
[remaining M2 implementation blocks](docs/M2_Completion.md). Older execution
commands and completed inventory modes must not be repeated.

The [owned-job lifecycle](docs/M2_Owned_Jobs.md) now journals container
create/start/stop/remove operations, checks full ownership identities and
reconciles crashes/unknown outcomes without relaunching a job. Unresolved jobs
hold the global slot and block cancellation settlement. An offline Podman plan
binds the frozen tree, reviewed command/image, resources and fixed recipe to
the admitted policy. These are implemented controller/protocol components with
recorded backend tests. The [typed separate-worker transport and exact source
handoff](docs/M2_Worker_Transport.md) now connect this lifecycle to private worker
custody, peer-UID authentication and worker-side durable replay handling. The
[verifier/publisher pipeline](docs/M2_Verifier_Publisher.md) connects serial
verification jobs, exact durable receipts, publication, complete exact-revision
CI and the human merge wait. Bounded native worker IO and GitHub request
serialization are implemented behind the still-closed execution/enrollment
gate. Actual separate-identity/credential/network/cgroup and native checkout
acceptance remain outstanding. No new laptop command is requested.

The [PR #2–#13 stack review](docs/M2_Stack_Security_Review.md) now checks the
whole authority/source/job/verification/publication/CI chain. The next increment
adds the dormant separate worker daemon, private pinned runtime configuration,
owned cgroup fencing/cleanup/watchdog, a strict client-policy compiler, exact
GitHub source intake and a narrow trusted checkout contract. It also fixes
revocation-before-cleanup and stale readiness after unexpected CI failure.
All 453 baseline tests remain unchanged. Kernel and external effects in the new
Work tests are recorded; no laptop security gate is promoted by those results.
The [consolidated Ubuntu acceptance procedure](docs/M2_Ubuntu_Acceptance.md) is
prepared for review and explicitly **not ready to run**. Authenticated native
client execution and enrollment remain open; no new diagnostic run is requested.

The approved [ADR 001 relay](docs/ADR_001_Model_Egress.md) is now implemented
behind the closed gate, together with an isolated Code Mode host, durable agent
RPC, attached native client IO and stopped source return into the existing
verifier/publisher/exact-CI pipeline. See [integration and recovery](docs/M2_Model_Relay.md).
Only exact ChatGPT model/auth destinations are allowed; there is no direct
network or paid API fallback. Hooks/browser/plugin paths are disabled. Local
TLS forwarding and the full simulated agent-to-PR/CI path are tested; actual
final-image authentication, refresh, every tool path, identities and cgroups
still require separately authorized consolidated supervised acceptance.

The [supervised preparation](docs/M2_Supervised_Preparation.md) now supplies a
finite root/TTY acceptance path, dedicated authentication, native observation,
reviewed inactive image/workflow/unit pins and an exact installation/rollback
plan. The [complete PR #2–#15 review](docs/M2_Stack_Integration_Review.md) and
[one acceptance procedure](docs/M2_Ubuntu_Acceptance.md) are ready for review.
No installation, authentication, native session, active CI, merge or paid usage
is authorized. The production adapter stays closed. The
[current offline verification](docs/M2_Supervised_Verification.json) preserves
all 519 baseline tests and historical Ubuntu evidence; it is not laptop proof.

Run the complete offline batch from the repository root on Python 3.11+:

```bash
python3 -m unittest discover -s tests -v
```

No additional Python dependencies, credentials, sudo, external network, containers or model calls
are required. The M2 Git-object comparison uses the installed system Git in
disposable private fixtures. Verification command results are recorded fixtures;
repository build/test commands are never executed by that adapter.
The relay TLS fixture uses installed OpenSSL to create an ephemeral test
certificate for anonymous Unix sockets; it is skipped explicitly if OpenSSL
is unavailable. No real auth material is used or published.

No automatic merging, paid API fallback, infrastructure provisioning, laptop
security-policy change or EPYC test is implemented.

[M1 implementation and Ubuntu evidence](docs/M1.md)
