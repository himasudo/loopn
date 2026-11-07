# AUTOPILOT_FINDINGS

## M2 agent adapter interface + mock (round 1)
- Added `loopn/adapters.py`: `AgentAdapter` ABC, `AdapterRequest`, `MockAdapter`/`MockOutcome`, `codex_stream`, and
  `AdapterError`/`AdapterTimeout`/`AdapterMalformedResult`. The mock never sleeps or spawns anything. Timeout is a
  declared `elapsed` compared with the request timeout. Results are validated by the existing
  `loopn.engineering.codex.parse_result` (no duplicated parser). Store/SQLiteStore, supervisor and native adapter are untouched.
- Added `tests/test_adapters.py` (9 tests: success, determinism, failure, timeout, 13 malformed subcases, request validation).
- Command: `python3 -m unittest tests.test_adapters` -> Ran 9, OK.
- Command: `python3 -m unittest tests.test_store tests.test_adapters tests.test_engineering tests.test_pipeline` -> Ran 102, 2 errors,
  both unrelated to this change: `WorkspaceTests...git_plumbing...` ("unsafe system Git installation", environment) and
  `tests.test_pipeline` import of bare `test_collector` (needs tests/ on sys.path).
  I did not run the full suite or a baseline comparison, so these two are not confirmed pre-existing.
- Gaps: no real Claude/Codex adapter (native stays closed); adapter is not yet wired into Controller/pipeline; PR #18 v2 recovery ZIP and r3 archive absent (not synthesized). Independent Codex review not performed by me.

## M2 SQLite versioned migrations (round 1)
- Added `loopn/migrations.py` (baseline schema, structural validator, ordered transactional `migrate()`, `MigrationError`).
  `loopn/store.py` now calls `migrate()` instead of `executescript(SCHEMA)` (`SCHEMA` kept as an alias of the baseline);
  `SQLiteStore`/`Controller` gained only an optional keyword `migrations=` on `SQLiteStore` for test injection. Store interface,
  flock, permission checks, integrity checks and Controller restart fencing are unchanged. `MIGRATIONS` is empty: no M2 tables, no scheduler, no native execution.
- Behavior change: incompatible unversioned databases are now rejected before any table is created (previously `CREATE IF NOT EXISTS` ran first).
- Added `tests/test_store_migrations.py` (15 tests, incl. rejection of generated-column, collation, no-AUTOINCREMENT, WITHOUT ROWID, CHECK, ON CONFLICT REPLACE, ON UPDATE CASCADE and DEFERRABLE FK variants (round 3: whitespace/case-normalised table SQL is now part of the structural fingerprint) via table_xinfo/index_xinfo plus DDL checks: fresh/idempotent, adoption keeps all records, Controller fencing, future/malformed versions,
  incompatible schemas, foreign DB, tampered v1, ordered upgrades, injected failing migration rollback, lock/permissions). Existing tests unchanged.
- Commands and results: `python3 -m unittest -q tests.test_store_migrations` -> Ran 16, OK (round 4: the `NOT LIKE 'sqlite_%'` filter treated `_` as a wildcard and exempted names like `sqliteXerase`; now `NOT GLOB 'sqlite_*'`, with a lookalike table/trigger rejection test); `python3 -m unittest -q tests.test_store` -> Ran 45, OK;
  `python3 -m unittest discover -s tests -p 'test_adapter*.py'` -> Ran 9, OK. The full suite was not run.
- Updated docs/04-LLD.md section 2.2.
- Remaining gaps: no real migration exists yet (only injected ones are exercised); the structural check is derived from the frozen baseline, not an
  independently reviewed fixture from a real production database; no downgrade path; PR #18's frozen v2 recovery ZIP and r3 source archive are
  absent from this harness (not synthesized); external native acceptance remains unperformed and the native gate stays closed. Not production acceptance.

- Round 3 rerun: `tests.test_store_migrations` + `tests.test_store` -> Ran 60, OK; adapter discover -> Ran 9, OK. Full `discover -s tests` has environment failures (runtime-dir ownership, missing r3 archive; failures=5 errors=143 skipped=5), not attributable to this change.

## M2 domain extraction (m2-extract-domain-validation, round 1)
- Moved `encode`/`fingerprint` to `loopn/domain/canonical.py` and `InvalidManifest`/`validate_manifest` to `loopn/domain/manifest.py`
  (code moved verbatim); `loopn/domain/__init__.py` re-exports them. `loopn/store.py` imports them from `.domain` (dropped its unused `hashlib` import), so
  `loopn.store.*` and `loopn.InvalidManifest` are the identical objects. No change to schema, migrations, controller, journal, adapters or native gates.
- Added `tests/test_domain.py` (14 tests): AST check that domain modules import only stdlib/sibling domain modules, identity of re-exports, fixed canonical
  bytes/SHA-256 examples (values computed from the pre-change HEAD code), NaN/Infinity/non-serialisable rejection, manifest boundaries (task count 1/100/101,
  limits, ids, kinds, duplicates, unknown deps, cycles, self-cycle, non-finite scope). Existing tests unchanged.
- Updated docs/04-LLD.md section 1 to separate completed domain extraction from remaining layout work.
- Commands/results: `python3 -m unittest -q tests.test_domain` -> Ran 14, OK; `tests.test_store` -> Ran 45, OK; `tests.test_store_migrations` -> Ran 16, OK;
  `python3 -m unittest discover -s tests -p 'test_adapter*.py'` -> Ran 9, OK. Full suite not run.
- Gaps: importing `loopn.domain.*` still runs `loopn/__init__.py`, which imports `loopn.store` (needed for compatible public imports); "no storage initialisation"
  holds (no DB is opened) but the standalone-import property is verified statically by AST, not by an isolated import. State names/transition tables remain in store.py;
  store/, controller, journal etc. not split. PR #18's frozen v2 recovery ZIP and r3 source archive are absent from this harness (not synthesized). Not production acceptance.

## M2 policy-bound source freezing (m2-policy-bound-source-freezing, round 1)
- Added `SourcePolicy` (frozen, validated) in `loopn/engineering/workspace.py`: `max_files`, `max_file_bytes`, `max_total_bytes`, `max_directory_entries`,
  `max_directories` (exact ints, 1..hard ceiling 65536 / 64 MiB / 512 MiB) and `allow_binary` (exact bool). Anything else raises `BoundaryError`. Default =
  legacy limits (1024 files, 1 MiB/file, 8 MiB total, 1024 entries/dirs, no binary).
- `SourceFile`/`FrozenTree`/`capture` take the policy (default restrictive); a tree rejects files carrying a different policy. Binary files skip the UTF-8/NUL gate only
  when `allow_binary`; the secret regex and filename gates always run on the bytes. Symlink, special-file, hardlink, ownership/mode, path-collision, protected-path and
  stop-observation checks are untouched.
- `RepositoryProfile.source` (default policy). `document`/`identity` include `source_policy` only for a non-default policy, so existing identities are unchanged and any
  changed policy changes the repository identity that envelopes/authorization bind. `GitHubSourceReader` uses `profile.source` for request count, tree rows, blob size,
  base64 length and totals. `Candidate.identity` adds the baseline/frozen policy identities only when non-default. `freeze_candidate` captures with the baseline's policy;
  `RecordedVerification` reconstructs with the candidate's policy; `verifier._evidence` and `Publisher.publish` reject a candidate whose baseline/frozen policy differs from `profile.source`.
- Tests: `tests/test_source_policy.py` (23 tests): validation, 1025 files + binary through fake GitHub intake and capture/export/reconstruction, each limit at and beyond its boundary,
  oversized/inconsistent blobs, binary secret scan, filesystem safety, identity binding, publication/verifier mismatch. No Git binary, network or credentials.
- Commands/results: `python3 -m unittest -q tests.test_source_policy` -> Ran 23, OK (round 2: FrozenTree and GitHub intake now enforce max_directories and max_directory_entries via the implied hierarchy; tree-row cap tightened to max_files+max_directories); `tests.test_store` + `tests.test_store_migrations` + `tests.test_domain` -> Ran 75, OK;
  `python3 -m unittest discover -s tests -p 'test_adapter*.py'` -> Ran 9, OK. Full `python3 -m unittest discover -s tests` -> Ran 724, failures=5 errors=143 skipped=5
  (same failure/error counts as the earlier recorded run; causes are environmental: runtime-dir ownership, missing r3 archive, system Git, sqlite baseline schema). I did not run a clean-baseline diff.
- Round 3: worker path wired. `handoff.decode_source`, `_capture`, `SourceStore.stage/observe` take a trusted `SourcePolicy` (default = legacy limits); `WorkerService` supplies
  `profiles[plan.repository_policy].source` (the enrolled profile, whose identity binds the policy), never anything from the packet. `stage` rejects a tree whose policy differs from the
  authorized one. `handoff.py`/`worker.py` are outside the listed scope but required for this. Tests (+3, `WorkerPathTests`, total 26): authorized 1,025-file binary tree completes HANDOFF/SOURCE
  through the recorded worker channel; default/no-binary/mismatched policies fail closed; a default-profile worker rejects the same handoff. Fixtures now live in checkout-local `.test-fixtures`
  (removed after use). Because `/`, `/home` are owned by uid 65534 and the checkout root is group-writable here, the worker-path tests patch `runtime._trusted` to accept only those
  ancestors (existing `test_worker` fails identically in this environment: 27 errors); fixture directories remain strict.
  Rerun: `tests.test_source_policy` -> Ran 26, OK; test_store 45, test_store_migrations 16, test_domain 14, adapter discover 9, all OK. Full discover: Ran 727, failures=5 errors=143 skipped=5 (environmental, as before).
- Gaps: `agent_store.py` and agent_* paths still decode with the default policy (fail closed for non-default trees); MAX_PACKET (12 MiB) still bounds worker IPC frames; the verifier mismatch check is tested with a mocked journal;
  native execution stays closed; PR #18 frozen v2 recovery ZIP and r3 source archive are absent (not synthesized). Not native or production acceptance. Status: ready_for_review.

## Round: incremental base_tree publication (m2-incremental-base-tree-publication)

Status: ready_for_review (human review only; not native or production acceptance).

- Changes: `loopn/engineering/github.py`. `create_commit` computes an independent baseline-to-frozen delta, refuses deletions/empty delta/source-policy mismatch before any write, uploads only added or
  content-changed blobs, sends `POST /git/trees` with `base_tree=candidate.baseline.tree_sha` and only changed entries (mode-only changes reuse the existing blob sha, no upload), and requires blob
  and tree responses to equal the frozen identities before creating the commit with the configured author. `authorize()` precedes every write. `_write_body` takes blob size, request ceiling and entry
  count from `profile.source` (legacy 1 MiB / 1024 only via the default policy); new tree checks: `base_tree` is a 40-hex id, incremental tree non-empty, null/deletion/tree/symlink entries, duplicate
  (case-folded) paths and file/directory collisions rejected; `safe_path`/secret checks unchanged. `docs/04-LLD.md` documents it.
- Tests: new `tests/test_incremental_publication.py` (15 tests) with a transport that reconstructs the tree from baseline entries plus the request and hashes it with its own Git tree
  implementation: 1,102-file binary baseline with sparse change and a 1.5 MiB file (above the legacy limit), add/modify/nested/binary, mode-only, deletion/empty/policy refusal, wrong blob/tree
  responses, revoked authority at each write, authorship, and request validation/bounds.
- Commands/results: `python3 -m unittest -q tests.test_incremental_publication` -> Ran 15, OK; `tests.test_source_policy` -> Ran 26, OK; `tests.test_store tests.test_store_migrations tests.test_domain`
  -> Ran 75, OK; `python3 -m unittest discover -s tests -p 'test_adapter*.py'` -> Ran 9, OK. Full `python3 -m unittest discover -s tests` -> Ran 740, failures=5 errors=159 skipped=5
  (previous 727 run: failures=5 errors=143; the +13 tests pass; +16 errors are the legacy fixture issue below, confirmed by name-level diff against the original github.py).
- Round 2: tree requests now apply `max_directories`/`max_directory_entries` via `_check_layout` (requested paths alone), and the tree serialization ceiling is derived from trusted `max_files` (round 3: 880 bytes/row = 240-byte path at worst-case 3x ASCII-JSON escaping + framing; tested with quote and non-ASCII paths; +1 test, 16 total in test_incremental_publication). +2 tests.
- Incompatible legacy fixture (not edited, not weakened): `FakeGitHub` in `tests/test_publication.py` builds the tree solely from `body["tree"]` and ignores `base_tree`, so against a sparse request it
  returns a different tree id and 16 tests in `test_publication` (publication/replay/reconciliation flows) now fail with "published tree differs from verified source". The product check
  correctly refuses; the fixture needs to model `base_tree` (as the new transport does). `test_publication` also needs `tests/` on sys.path (run via `discover -s tests`) and 4 of its tests
  already error on the baseline sqlite schema migration in this environment.
- Remaining gaps: reconciliation controls/publisher code untouched and only covered by the stale legacy fixture; real GitHub `base_tree` semantics are not exercised (in-process only); native acceptance
  outstanding and the native gate remains closed; PR #18 frozen v2 recovery ZIP and r3 source archive are absent in this harness (not synthesized).

## M2 simple exact-head CI mode (m2-simple-exact-head-ci, round 1)
- `ci.py`: `RequiredCheck`, `CIPolicy.mode` ("strict" default for the legacy positional form, "simple" via `CIPolicy.simple`), `CIPolicy.document`, `Check.name`,
  `CISnapshot.mode`, `CIReceipt.mode`/`checkout_attested`, `receipt_satisfies`, `_evaluate_simple`. Strict evaluation code and strict identities are unchanged (receipt `mode` is omitted from a strict receipt identity).
- `collector.py`: `_simple` collects check runs for the exact head with revision rereads, request/time budget, pagination completeness and a double read. `profile.py`: `ci` document now comes from `CIPolicy.document` (identical for strict).
- `github.py` (outside the listed scope, one allowlist line): added `GET /commits/<40-hex>/check-runs`; required because simple mode needs a check listing. Still read-only.
- Deviation to note: "simple as default" is realised as the documented default constructor `CIPolicy.simple`; bare `CIPolicy(required)` stays strict because existing strict tests/installers construct it that way and must stay unchanged.
- Tests: `tests/test_simple_ci.py` (24 tests, offline fake API, no observer/workflow, receipt `checkout_attested` false). Existing tests untouched.
- Commands/results: `python3 -m unittest -q tests.test_simple_ci` Ran 24 OK (round 2: simple collection now rereads the PR revision after the final check listing; head/base-move test added); `tests.test_ci` Ran 19 OK; `discover -s tests -p test_collector.py` Ran 18 OK;
  `tests.test_store tests.test_store_migrations tests.test_domain` Ran 75 OK; `tests.test_source_policy tests.test_incremental_publication` Ran 42 OK.
- Full `discover -s tests`: Ran 766, failures=5, errors=159, skipped=5. Not compared against a pre-change baseline in this round (I did not stash). Known unrelated failures: `test_publication`
  "published tree differs from verified source" (19 errors; the previously reported publication fixture incompatibility with incremental trees), recovery/runtime/native/worker setUp errors from the environment.
- Remaining gaps: `installation.py`, `worker_daemon.py`, `acceptance.py`, `checkout.py` and `journal.py` still assume strict policies (journal stores the receipt dict; simple receipts store `mode`); no simple-mode enrollment path or journal test; the publication fixture incompatibility is not fixed; PR #18 frozen v2 recovery ZIP and r3 source archive absent (not synthesized); native gate remains closed. Status: ready_for_review (checked portion only; not production acceptance).

## Round 3 update
- Reviewer R1 fixed: simple evaluation now rejects same-name, same-app checks spanning more than one check suite; reruns within one suite still select the highest id. Test `test_same_name_checks_from_independent_suites_rejected` added.
- Re-ran: tests.test_simple_ci 25 OK; test_ci.py 19 OK; test_collector.py 18 OK; store/migrations/domain 75 OK; source_policy+incremental_publication 42 OK.
- Remaining gaps unchanged: frozen v2 recovery ZIP and r3 source archive absent; installation/worker/acceptance still build strict policies.

## Round 4
- Reviewer R1 fixed: simple collection no longer fabricates `suite_id=1`; a matching check with absent, null, non-dict or non-positive-int `check_suite.id` raises CINotReady. Test `test_missing_or_malformed_suite_identity_rejected` added (older failure + newer success).
- Commands (actual counts): `tests.test_simple_ci` Ran 26 OK; `test_ci.py` Ran 19 OK; `test_collector.py` Ran 18 OK; `test_store test_store_migrations test_domain` Ran 75 OK; `test_source_policy test_incremental_publication` Ran 42 OK.
- Remaining gaps unchanged: frozen v2 recovery ZIP and r3 archive absent; earlier-reported publication fixture incompatibility noted above. Status: ready_for_review.

## Task m2-extract-controller-module (round 1)
- Changes: `Controller` moved verbatim to new `loopn/controller.py` (imports `SQLiteStore`, `Conflict`, `BusyController` from `.store`, `encode`/`fingerprint`/`validate_manifest` from `.domain`). `loopn/store.py` no longer defines it; it exposes `Controller` via module `__getattr__` (lazy import) so `from loopn.store import Controller` works without a circular import whichever module is imported first. `loopn/__init__.py` imports `Controller` from `.controller`. `docs/04-LLD.md` section 1 updated. No schema, scheduling, recovery, authorization, native gate or harness changes; existing tests untouched.
- New `tests/test_controller_imports.py` (3 tests): fresh subprocess per import-first order (`loopn`, `loopn.store`, `loopn.controller`), checks class identity/`__module__`, `isinstance(…, SQLiteStore)`, construction in a checkout-local temp dir, second-controller `BusyController` fencing and generation increment on restart.
- Commands/results: `python3 -m unittest -q tests.test_controller_imports` Ran 3 OK; `tests.test_store tests.test_store_migrations tests.test_domain` Ran 75 OK; `discover -s tests -p 'test_adapter*.py'` Ran 9 OK; `discover -s tests` Ran 772, failures=5, errors=159, skipped=5 (same failure/error counts as the previously recorded environment-related baseline; not re-compared via stash).
- Remaining gaps: `store/` package, `journal/`, domain state tables not extracted; PR #18 frozen v2 recovery ZIP and r3 source archive absent (not synthesized). Status: ready_for_review (checked portion only).

## M2 extract store package (round 1)
- Replaced `loopn/store.py` with package `loopn/store/`: `base.py` (`Store` protocol, `Conflict`, `BusyController`; no Loopn imports),
  `sqlite.py` (`SQLiteStore` moved verbatim, `SCHEMA` alias), `__init__.py` (re-exports `Store`, `SQLiteStore`, `Conflict`, `BusyController`,
  `InvalidManifest`, `encode`, `fingerprint`, `validate_manifest`, `SCHEMA`, `BASELINE_SCHEMA`, `MigrationError`, `migrate`; lazy `Controller` via `__getattr__`;
  `os` kept in the namespace because tests patch `loopn.store.os.link`). `loopn/migrations.py`, Controller and existing tests untouched. No schema, scheduling, recovery or authorization change.
- Added `tests/test_store_imports.py` (5 tests): all 24 orderings of importing `loopn`, `loopn.controller`, `loopn.store`, `loopn.store.sqlite` in fresh processes
  (no files created by import, identity of exports/exceptions, Controller subclass of the same `SQLiteStore`), base has no Loopn imports, package check, runtime `Store` conformance (positive/negative), exception identity.
- Commands (all OK): `python3 -m unittest -q tests.test_store_imports` Ran 5; `tests.test_controller_imports` Ran 3;
  `tests.test_store tests.test_store_migrations tests.test_domain` Ran 75; `tests.test_adapters` Ran 9. Full suite not run.
- Remaining gaps: `tools/m2_scope_a_recover.py` still lists `/opt/loopn/loopn/store.py` in its frozen file manifest (not executed or edited; deployment
  manifests need a separate reviewed update); runtime `Store` check is structural only (method presence); PR #18's frozen v2 recovery ZIP and r3 source archive
  are absent from this harness (not synthesized); native gate stays closed; not production acceptance.

## M2 adapters package extraction (m2-extract-adapters-package, round 1)
- Status: ready_for_review (checked portion only; not production acceptance).
- Replaced `loopn/adapters.py` with package `loopn/adapters/`: `base.py` (AdapterRequest, AgentAdapter, AdapterError/Timeout/MalformedResult),
  `mock.py` (MockAdapter, MockOutcome, codex_stream), `__init__.py` re-exports. Code moved verbatim; parser (`engineering.codex.parse_result`),
  timeout semantics and advisory results unchanged. No Store/Controller import in the package. Existing tests unchanged.
- Added `tests/test_adapter_imports.py` (2 tests): fresh-process subprocess checks over all ordered subsets (1-4 modules) of
  loopn, loopn.adapters, .base, .mock for object identity/ownership; source check for no store/controller dependency and no `adapters.py`.
- Commands: `python3 -m unittest -q tests.test_adapter_imports tests.test_adapters` -> Ran 11, OK;
  `python3 -m unittest -q tests.test_store_imports tests.test_controller_imports tests.test_store tests.test_store_migrations tests.test_domain` -> Ran 83, OK.
  Full suite not run.
- Updated docs/04-LLD.md section 1.
- Remaining gaps: PR #18 frozen v2 recovery ZIP and r3 source archive absent (not synthesized); no native Codex/Claude adapter; external native acceptance
  unperformed and native gate closed; no independent review by me.

## M2 CI policy document round trip (m2-ci-policy-document-roundtrip, round 1)
- Status: ready_for_review (checked portion only; not native or production acceptance).
- Added `decode_ci_policy` in `loopn/engineering/ci.py` (inverse of `CIPolicy.document`; legacy strict without `mode`, explicit `mode: simple`; exact key sets, existing RequiredJob/RequiredCheck/CIPolicy validation, final `policy.document == document` check). `worker_daemon.decode_profile` now calls it instead of always building a strict policy (previously a simple profile document failed to load).
- Added `tests/test_ci_policy_documents.py` (4 tests, synthetic in-memory fixtures): JSON round trip of simple and strict with equal values/identity, `decode_profile` path with both modes preserving RepositoryProfile equality and identity, mixed-mode profile rejected, 30+ malformed/mixed/unsupported-mode/unknown-field documents rejected. Existing tests unchanged.
- Updated docs/04-LLD.md (Policy documents paragraph).
- Commands: `python3 -m unittest -q tests.test_ci_policy_documents` Ran 4 OK; `tests.test_simple_ci tests.test_ci` Ran 45 OK; `discover -s tests -p test_collector.py` Ran 18 OK; store/controller/domain group Ran 83 OK.
- Full `python3 -m unittest discover -s tests`: Ran 783, failures=5, errors=159, skipped=5. Visible causes are environmental (missing r3 source archive FileNotFoundError, sandbox/bwrap/native ownership assertions); I did not run a pre-change baseline, so unrelated-ness is inferred from messages, not proven.
- Remaining gaps: PR #18 frozen v2 recovery ZIP and r3 source archive absent (not synthesized); `installation.py`/`acceptance.py` still build strict policies; native gate closed, no native acceptance.

## M2 extract CI into publish package (m2-extract-publish-ci, round 1)
- Status: ready_for_review (checked portion only; not native or production acceptance).
- Moved the CI implementation to `loopn/publish/ci.py` (new package `loopn/publish/__init__.py`); the only code change is `from .contracts import` -> `from loopn.engineering.contracts import`. `loopn/engineering/ci.py` is now a re-export shim (explicit imports + `__all__`, no definitions), so both paths expose identical objects. Other callers unchanged and not migrated.
- Added `tests/test_publish_ci_imports.py` (3 tests): fresh-process import-order checks (all ordered subsets of 4 modules) for identity of 14 public names and `__module__ == loopn.publish.ci`; shim has no class/def; fixed expected values captured from the pre-extraction module for strict and simple policy documents/identities, strict and simple receipt identities, and decode round trip.
- Updated docs/04-LLD.md (package layout line, Policy documents paragraph).
- Commands: `python3 -m unittest -q tests.test_publish_ci_imports` Ran 3 OK; `python3 -m unittest -q tests.test_simple_ci tests.test_ci tests.test_ci_policy_documents` Ran 49 OK; `python3 -m unittest discover -s tests -p test_collector.py` Ran 18 OK. Existing tests unchanged.
- Also ran `discover -s tests -p test_publication.py` (51 tests, 20 errors: "published tree differs from verified source", MigrationError baseline schema) and `-p test_pipeline.py` (27 tests, 22 errors). I could not run a pre-change baseline in this sandbox, so I infer but have not proven these are pre-existing/environmental (the earlier round also recorded a failing full suite). Full suite not run this round.
- Remaining gaps: PR #18 frozen v2 recovery ZIP and r3 source archive absent (not synthesized); `installation.py`/`acceptance.py` still build strict policies; native gate closed, no native acceptance; no independent review by me.

## M2 extract CI collector into publish package (m2-extract-publish-collector, round 1)
- Status: ready_for_review (checked portion only; not native or production acceptance).
- Moved the collector to `loopn/publish/collector.py`; only changes are import lines (`.ci` -> `loopn.publish.ci`, `.contracts`/`.workspace` -> `loopn.engineering.*`) and the lazy `from .checkout import ReviewedCheckoutObserver` -> `from loopn.engineering.checkout import ...`. `loopn/engineering/collector.py` is now an exports-only shim (`GitHubCICollector`, `CheckoutEvidence`, `positive`). No check, budget, pagination, authorization or provenance logic changed; existing tests unchanged; callers not migrated.
- Added `tests/test_publish_collector_imports.py` (5 tests): fresh-process runs over all ordered subsets (1-4) of loopn, publish.collector, engineering.collector, engineering.checkout checking object identity/`__module__`, with an audit hook plus network patches asserting no network, subprocess or write/create effects from import and an empty cwd afterwards; shim has no class/def; `positive` validation; offline simple exact-head collection (including other-head rejection) and strict collection with CheckoutEvidence (attested, unattested without observer, five mis-bound evidence fields rejected, native client with simulated observer hits closed native gate).
- Commands: `python3 -m unittest -q tests.test_publish_collector_imports` Ran 5 OK; `python3 -m unittest discover -s tests -p test_collector.py` Ran 18 OK; `python3 -m unittest -q tests.test_simple_ci tests.test_ci tests.test_ci_policy_documents tests.test_publish_ci_imports` Ran 52 OK. Full suite not run (earlier rounds recorded environmental failures).
- Updated docs/04-LLD.md (package layout).
- Remaining gaps: `tools/m2_scope_a_recover.py` frozen manifest lists engineering/collector.py but not publish/collector.py (not executed or edited; needs a separate reviewed update); PR #18 frozen v2 recovery ZIP and r3 source archive absent (not synthesized); native gate closed, no native acceptance; legacy history import not ported.

## M2 extract GitHub transport/client into publish package (m2-extract-publish-github, round 1)
- Status: ready_for_review (checked portion only; not native or production acceptance).
- Moved `Response`, `RemoteError`, `_NoRedirect`, `GitHubHTTP`, `GitHubClient` to `loopn/publish/github.py`; only import lines changed (`.codex/.contracts/.profile/.workspace` and the lazy `.supervision` import now name `loopn.engineering.*`). `loopn/engineering/github.py` is an exports-only shim (explicit import + `__all__`, no definitions). Callers and existing tests unchanged.
- Added `tests/test_publish_github_imports.py` (11 tests): fresh-process import orders (all ordered subsets 1-3 of 5 modules, incl. both collectors) checking identity/`__module__`, audit-hook/network patches for no network, subprocess, write effects or credential-file opens; shim has no class/def; repository scoping; redirect refusal; sanitized transport failures (no token/provider text, status kept for HTTPError); deferred credential read (only inside `request`, bad tokens refused before dispatch); native writes refused before token, `prepare` or dispatch; transport provenance required.
- Commands: `python3 -m unittest -q tests.test_publish_github_imports` Ran 11 OK; `tests.test_incremental_publication` Ran 16 OK; `tests.test_publish_collector_imports tests.test_collector` Ran 23 OK; `tests.test_simple_ci tests.test_ci tests.test_ci_policy_documents tests.test_publish_ci_imports` Ran 52 OK. Full suite not run (earlier rounds recorded environmental failures in publication/pipeline tests; separately blocked fixtures not repaired).
- Updated docs/04-LLD.md (package layout).
- Remaining gaps: `tools/m2_scope_a_recover.py` frozen manifest still lists only engineering/github.py (not executed or edited; needs a separate reviewed update); PR #18 frozen v2 recovery ZIP and r3 source archive absent (not synthesized); native acceptance unperformed and native gate closed; no independent review by me.

## M2 extract publication protocol into publish package (m2-extract-publish-commit, round 1)
- Status: ready_for_review (checked portion only; not native or production acceptance).
- Moved `Publisher` and `OutcomeUnknown` to `loopn/publish/commit.py`; only import lines changed (`.ci/.github` -> `loopn.publish.*`, `.codex/.contracts/.profile/.workspace` and the lazy `.verifier` import -> `loopn.engineering.*`). `loopn/engineering/publication.py` is an exports-only shim (explicit import + `__all__`, no definitions). Callers (`pipeline.py`, `native_acceptance.py`) and existing tests unchanged. `loopn/publish/__init__.py` docstring updated.
- Added `tests/test_publish_commit_imports.py` (22 tests, in-memory journal/client doubles, independent of `tests/test_publication.py`): fresh-process import orders (all ordered subsets 1-3 of 4 modules) checking identity/`__module__`, no network/subprocess/credential-file/write effects and empty cwd; shim has no class/def; intent-before-dispatch-before-confirm for commit/ref/PR; confirmed effects read back without redispatch (and vanished effect -> OutcomeUnknown, no rewrite); lost-response commit stays blocked over repeated publishes with one write; unconfirmed read-back and KeyboardInterrupt after dispatch record UNKNOWN; revoked authority blocks dispatch; summary redaction; reconcile makes no writes and no authority calls; CI readiness rejects moved head/base/repository/remote branch/PR base; CINotReady waits; native publication refused (client, candidate, receipt simulated=False) before any journal or client call; source-policy mismatch, profile mismatch, non-code task, failed verification, missing author refused; lazy worker verification import resolves from `loopn.engineering.verifier`.
- Commands: `python3 -m unittest -q tests.test_publish_commit_imports` Ran 22 OK; `tests.test_publish_github_imports tests.test_incremental_publication` Ran 27 OK; `tests.test_publish_collector_imports tests.test_collector` Ran 23 OK; `tests.test_simple_ci tests.test_ci tests.test_ci_policy_documents tests.test_publish_ci_imports` Ran 52 OK.
- Legacy fixtures: `discover -s tests -p test_publication.py` Ran 51, errors=20; `-p test_pipeline.py` Ran 27, errors=22 (same counts as the previous round; not repaired, no pre-change baseline run by me in this round). Full suite not run.
- Updated docs/04-LLD.md (package layout).
- Remaining gaps: `tools/m2_scope_a_recover.py` frozen manifest lists only engineering/publication.py (not executed or edited); PR #18 frozen v2 recovery ZIP and r3 source archive absent (not synthesized); native acceptance unperformed and native gate closed; no independent review by me.

## M2 domain task transitions (round 1)
- Added `loopn/domain/states.py` (`cancellation_target`, `is_cancel_noop`, `fake_completion_state`, `FAKE_OUTCOMES`; stdlib only), re-exported
  from `loopn/domain/__init__.py`. `Controller.cancel` and `finish_fake` now call them; signatures, exceptions/messages, validation order,
  transactions, authority query, persisted state strings and event emission are unchanged. Existing tests untouched.
- Added `tests/test_domain_states.py` (8 tests: every cancellation source, terminal idempotence, unsupported states, full completion
  matrix over outcome x kind x STOPPING x authorization, Controller-level no-event on repeated terminal cancel, unchanged state/events on unsupported cancel, unknown task).
- Commands: `python3 -m unittest -q tests.test_domain_states tests.test_domain` -> Ran 22, OK;
  `python3 -m unittest -q tests.test_store tests.test_controller_imports tests.test_store_imports tests.test_store_migrations` -> Ran 69, OK. Full suite not run.
- Updated docs/04-LLD.md section 2.
- Remaining gaps: other transition tables (phase/attempt/operation) remain in store/controller; no schema, native gate, installer, recovery or
  queued blocked-task change; PR #18 frozen v2 recovery ZIP and r3 source archive are absent from this harness (not synthesized). Status: ready_for_review (human review, not production acceptance).

## M2 merge observation (m2-observe-owner-merge, rounds 1-2)
- Added `loopn/publish/merge.py` (`MergeObserver`, `MergeProgress`), `GitHubClient.observe_pr` + `PRObservation` in `loopn/publish/github.py` (`pr()` unchanged),
  `m2_merges` table and `merge_subject`/`complete_merge`/`block_unmerged`/`merge_record` plus `UnresolvedWork` in `loopn/engineering/journal.py`, and an optional `merge_observer`
  argument (default built from the publisher) in `loopn/engineering/pipeline.py`, which observes before open-PR CI collection when the run is `REVIEW_READY`
  (COMPLETED / BLOCKED / RECONCILIATION_REQUIRED short-circuit; open or UNAVAILABLE falls through to the existing CI path). Updated docs/04-LLD.md 7.5.
- Added `tests/test_merge_observation.py`: 19 tests (real SQLite, recording GET-only simulated transport, independent of the incremental-publication fixture): open PR, matching tree, drift,
  repeats (no second event/read), 10 invalid-identity/changed-head subcases, 12 malformed-merge subcases, remote failure, unresolved op/job, closed-unmerged, wrong profile/envelope,
  expired/policy-changed, restart, no merge/force-push write, dependency+slot release with stale-base rejection by `Publisher.publish`, foreign slot, 4 pipeline dispatch tests.
- Results: `tests.test_merge_observation` Ran 19 OK; `tests.test_publish_github_imports tests.test_publish_commit_imports` Ran 33 OK; `tests.test_incremental_publication tests.test_simple_ci tests.test_ci_policy_documents` Ran 46 OK;
  `tests.test_store tests.test_store_migrations tests.test_domain_states` Ran 69 OK.
- Observed, not caused by this change (baseline not re-run by me): `discover -s tests -p test_publication.py` Ran 51, 20 errors (19 "published tree differs from verified source" from the fake GitHub vs incremental create_commit; 1 reopening a DB holding M2 tables fails the baseline migration structure check);
  `test_pipeline.py` Ran 27, 22 errors "runtime directory ownership or permissions are unsafe". Because of the reopen failure, the restart test models a restart by moving the attempt to an older generation and re-instantiating the journal (reconciliation marks the run RECONCILING).
- Fixture note: the lineage is built via journal APIs (`bind_publication`, `plan`, `remember`, `review_ready`); the pipeline test uses autospecced verifier/collector. No real network or GitHub.
- Round 2: (R1) merge observation is now also reachable from `WAITING_CI`/`ACTIVE` when a prior CI receipt exists (`merge_observable`), so a failed collection or a merge between observation and collection no longer strands the task; (R2) `MergeObserver.observe` requires explicit client provenance, calls `require_native_execution()` for non-simulated clients before any read, and `merge_subject`/`complete_merge`/`block_unmerged` take `simulated=` and reject mismatch with `m2_runs.simulated`. +6 tests (3 pipeline, 3 provenance/gate): `tests.test_merge_observation` Ran 25 OK; other three acceptance groups rerun: 33, 46, 69 OK.
- Gaps: no live GitHub validation; closed-unmerged keeps the slot (owner decision required); a repeat call after BLOCKED raises rather than returning BLOCKED; expired phase blocks completion until reconciled (fail-closed choice).
  PR #18's frozen v2 recovery ZIP and r3 source archive are absent from this harness (not synthesized). Status: ready_for_review for the checked portion only; not production acceptance.

## M2 journal schema reopen (m2-durable-journal-schema-reopen, round 1)
- Root cause: `EngineeringJournal.__init__` ran `executescript(SCHEMA)`, adding `m2_*` objects to a version-1 database; the next `Controller` open failed `migrations._prepare`'s exact baseline structure check.
- Changes: `loopn/migrations.py` now owns `M2_JOURNAL_SCHEMA` and `ensure_journal_schema()` (transactional, idempotent, `m2_journal_schema` settings marker, exact-match adoption of pre-marker databases, fail-closed on partial/malformed/extra/unsupported states); `_prepare` accepts a version-1 database equal to baseline or baseline+complete journal; `loopn/engineering/journal.py` calls it (`SCHEMA` kept as alias; migration errors surface as `BoundaryError`). `store/sqlite.py` unchanged. Baseline-only databases are untouched (no `m2_*` objects, no marker); injected `migrations=` unchanged. Existing tests unchanged. docs/04-LLD.md 2.2 documents ownership and compatibility.
- Tests: new `tests/test_journal_migrations.py`, 18 tests (checkout-owned temp dirs): public-constructor close/reopen regression, repeated reopen with record and publication identity preservation, adoption of old-implementation databases, baseline-only and injected migrations, 9 fail-closed cases, injected-failure rollback and idempotence, real close/reopen fencing + reconciliation of an interrupted simulated dispatch (state UNKNOWN/HELD, no redispatch, no new intent, no authority).
- Commands: `python3 -m unittest -q tests.test_journal_migrations` Ran 18 OK; `tests.test_store_migrations tests.test_store tests.test_store_imports tests.test_controller_imports` Ran 69 OK; `tests.test_merge_observation tests.test_publish_commit_imports` Ran 47 OK.
- Other observations (not caused by this change): `discover -s tests -p test_publication.py` Ran 51, errors 19 (was 20; the reopen error is gone); `tests.test_jobs`/`test_agent_integration` fail to import by dotted name (`test_publication`/`test_collector` bare imports); `tests.test_engineering` 1 error "unsafe system Git installation". Full suite not run.
- Remaining gaps: no schema version bump mechanism for future journal versions (marker only accepts `1`); PR #18 frozen v2 recovery ZIP and r3 source archive are absent from this harness (not synthesized); native gate closed, no recovery tool executed. Status: ready_for_review (checked portion only; not production acceptance).

### m2-durable-journal-schema-reopen — round 2 addendum
- Reviewer R1 fixed: `migrations._prepare` now calls `_check_journal_marker` inside the controller migration transaction, rejecting an unsupported `m2_journal_schema` marker or a marker whose journal objects are missing before Controller recovery/generation updates run.
- Added `PopulatedMarkerTests` (2 tests) using populated databases with a dispatched in-flight operation; full table dumps (including generation and attempt state) are asserted unchanged after rejection.
- Commands: `python3 -m unittest -q tests.test_journal_migrations` -> Ran 20, OK; `tests.test_store_migrations tests.test_store tests.test_store_imports tests.test_controller_imports` -> Ran 69, OK; `tests.test_merge_observation tests.test_publish_commit_imports` -> Ran 47, OK.
- Remaining gaps: PR #18 frozen v2 recovery ZIP and r3 source archive absent (not synthesized). Status: ready_for_review.

### m2-durable-journal-schema-reopen — round 3 addendum
- Reviewer R1 fixed: the unversioned-baseline adoption path in `migrations._prepare` now calls `_check_journal_marker` before inserting `schema_version`, so a marker-only or unsupported-marker (`2`) baseline database is rejected and left unchanged.
- Added 2 regressions in `PopulatedMarkerTests` (unversioned baseline with marker `1` but no journal objects; with marker `2`), asserting Conflict and identical full dumps.
- Commands: `python3 -m unittest -q tests.test_journal_migrations` -> Ran 22, OK; `tests.test_store_migrations tests.test_store tests.test_store_imports tests.test_controller_imports` -> Ran 69, OK; `tests.test_merge_observation tests.test_publish_commit_imports` -> Ran 47, OK.
- Remaining gaps: PR #18 frozen v2 recovery ZIP and r3 source archive absent (not synthesized). Status: ready_for_review.

## M2 extract journal package (m2-extract-journal-package, round 1)
- Status: ready_for_review (checked portion only; not native or production acceptance).
- Moved `EngineeringJournal`, `UnresolvedWork`, `decode_envelope`, `SCHEMA`, `KINDS` to `loopn/journal/runs.py` (new package `loopn/journal/__init__.py` re-exports them). Only import lines changed (relative `.contracts/.profile/.ci` -> `loopn.engineering.*`, including the two lazy imports). `loopn/engineering/journal.py` is an explicit re-export shim (one import, `__all__`, no definitions), so both paths expose identical objects and exception classes. Schema stays in `loopn/migrations.py`; no behavior, event schema or redaction change. Existing tests and callers unchanged.
- Added `tests/test_journal_imports.py` (4 tests): fresh-process import orders (all ordered subsets 1-3 of 5 modules incl. controller and publish.commit, plus full forward/reverse) with an audit hook asserting no network, process launch, write-mode/credential-path opens, and an unchanged empty cwd; identity of the 5 names and `__module__`; shim AST check (no defs/classes/star import); constants.
- Updated docs/04-LLD.md (package layout, schema ownership paragraph).
- Commands/results: `python3 -m unittest -q tests.test_journal_imports` Ran 4 OK; `tests.test_journal_migrations` Ran 22 OK; `tests.test_merge_observation tests.test_publish_commit_imports` Ran 47 OK; `tests.test_store_migrations tests.test_store tests.test_store_imports tests.test_controller_imports` Ran 69 OK. Full suite not run.
- Remaining gaps: `tools/m2_scope_a_recover.py` frozen manifest does not list `loopn/journal/` (not executed or edited); callers still import via the legacy path; `events.py` not created; PR #18 frozen v2 recovery ZIP and r3 source archive are absent from this harness (not synthesized); native gate closed; no independent review by me.

## M2 extract detached workspace into `loopn/sandbox/workspace.py` (round 1)
- Moved the implementation of `loopn/engineering/workspace.py` to `loopn/sandbox/workspace.py`; the only body change is `from .contracts import` -> `from loopn.engineering.contracts import`. Added `loopn/sandbox/__init__.py` (docstring only). `loopn/engineering/workspace.py` is now an explicit re-export (with `__all__`) of every module-level name, including private `_tree` and `_check_layout` used by `loopn/publish/github.py`. Callers unchanged. No sandbox backend chosen; source-policy propagation, verifier contracts, native authorization and custody checks untouched.
- Added `tests/test_sandbox_workspace_imports.py` (10 tests): both import orders in fresh `python3 -I` processes from a private cwd, inert package import, object identity of all 22 names, policy fingerprints/Git hash/tree identities, detached export/capture, stopped-generation enforcement, protected-path refusal, policy-bound binary snapshots. Temp dirs only. Existing tests unchanged.
- Commands/results: `python3 -m unittest -q tests.test_sandbox_workspace_imports` -> Ran 10, OK; `tests.test_source_policy tests.test_incremental_publication` -> Ran 42, OK; `tests.test_publish_github_imports tests.test_publish_commit_imports` -> Ran 33, OK; `tests.test_adapter_imports tests.test_journal_imports` -> Ran 6, OK.
- Extra: `python3 -m unittest -q tests.test_engineering` -> Ran 47, 1 error (`test_actual_git_plumbing_agrees_with_python_tree_and_ignores_ambient_config`: `unsafe system Git installation` raised in `gitstore.py`, an environment check not touched here; I did not verify it against the pre-change tree). Full suite not run.
- Remaining gaps: `class.__module__` of the moved objects is now `loopn.sandbox.workspace`; callers still import via the legacy path; PR #18 frozen v2 recovery ZIP and r3 source archive are absent from this harness (not synthesized); native gate closed; no native or production acceptance. Status: ready_for_review.

### Round 2 (review fixes)
- Legacy shim now also re-exports `BoundaryError`, `Envelope`, `StopObservation` (in `__all__`); identity checks for all 25 names run in both import orders in fresh processes.
- Test fixtures (temp dirs, subprocess cwd, exports) now live under checkout-owned `.test-fixtures/` (created 0700; empty dir persists, untracked). Note: a group-writable (0775) `.test-fixtures` made `tests.test_source_policy.WorkerPathTests` fail with "runtime directory ownership or permissions are unsafe", hence mode 0700.
- Commands/results (all OK): `tests.test_sandbox_workspace_imports` Ran 10; `tests.test_source_policy tests.test_incremental_publication` Ran 42; `tests.test_publish_github_imports tests.test_publish_commit_imports` Ran 33; `tests.test_adapter_imports tests.test_journal_imports` Ran 6.
- Remaining gaps unchanged; no native or production acceptance. Status: ready_for_review.

## M2 extract source intake into `loopn/sandbox/source.py` (m2-extract-sandbox-source, round 1)
- Status: ready_for_review (checked local portion only; not native or production acceptance).
- Moved `GitHubSourceReader` to `loopn/sandbox/source.py`; only import lines changed (`.contracts` -> `loopn.engineering.contracts`, including the lazy `object_id` import; `.workspace` -> `loopn.sandbox.workspace`). `loopn/engineering/source.py` is now an explicit re-export (with `__all__`) of `GitHubSourceReader` and the previously exposed `base64`, `time`, `BoundaryError`, `FrozenTree`, `SourceFile`, `safe_path`. Callers and existing tests unchanged.
- Added `tests/test_sandbox_source_imports.py` (13 tests): both import orders in fresh `python3 -I` processes from a private cwd inside `.test-fixtures/`; object identity; exact reconstruction via a recording fake client with an explicit binary-enabled `SourcePolicy` (tree sha, modes, bytes, call sequence/count); default policy refusing binary; policy/envelope mismatch (no client calls); moved base on first and final reread; truncated tree; invalid blob identity (bytes, sha, size, encoding, base64, malformed row sha); disallowed entries (symlink, submodule, bad mode, oversize, bad size, case collision, path escape); secret/protected paths; deadline exhaustion at three points; request count within bound. `socket.connect` is patched to fail; no network, privileges or archives.
- Commands/results: `python3 -m unittest -q tests.test_sandbox_source_imports` Ran 13 OK; `tests.test_sandbox_workspace_imports tests.test_source_policy` Ran 36 OK; `tests.test_publish_github_imports tests.test_incremental_publication` Ran 27 OK.
- Remaining gaps: `tests.test_native_boundaries` and `tests.test_agent_integration` (which import `GitHubSourceReader` via the legacy path) fail to load under `python3 -m unittest tests.X` with `ModuleNotFoundError: test_collector` (they use a top-level import; pre-existing, not run successfully, not changed). The request-count bound is only reachable through the clock/deadline in tests. Full suite not run. PR #18 frozen v2 recovery ZIP and r3 source archive are absent from this harness (not synthesized); `tools/m2_scope_a_recover.py` frozen manifest does not list `loopn/sandbox/source.py` (not executed or edited); native gate closed.

## M2 port cgroup custody into `loopn/sandbox/cgroup.py` (m2-extract-sandbox-cgroup, round 1)
- Status: ready_for_review (checked local portion only; no sandbox backend, security boundary, native or production acceptance is claimed).
- Moved the implementation of `loopn/engineering/cgroups.py` to `loopn/sandbox/cgroup.py`; only the three relative imports changed (`.codex`, `.contracts`, `.runtime` -> `loopn.engineering.*`). `loopn/engineering/cgroups.py` is now an explicit re-export (with `__all__`) of every module-level name, including private `_cgfs`, `_boot`, `_read`, `_write`, `_self_group` and the previously imported `BoundaryError`, `digest`, `opaque_id`, `require_native_execution`, `strict_json`, `encode`, `fingerprint`, `_directory`. Callers and existing tests unchanged.
- Added `tests/test_sandbox_cgroup_imports.py` (19 tests): both import orders in fresh `python3 -I` processes from a private cwd under `.test-fixtures/`; inert package import; identity of all 20 names; policy fingerprint (pinned value recorded from the pre-move code) and `parse_events` accept/reject cases; unsafe-root refusal; closed native gate refusing every `KernelCgroups` entry point with `_directory`/`_cgfs`/`os.mkdir` trapped (never called); typed-policy and relabelled-driver refusal; recorded (synthetic, in-memory sqlite) driver tests for reserve idempotence, single active scope, failed-create -> UNKNOWN, restart PREPARING -> UNKNOWN, plan/provenance mismatch, drain fencing + kill + receipt, post-fence launch/attach refusal, drain refusal while populated (stays SEALED), receipt mismatches. No real cgroups, workers, systemd, host temp dirs or publication fixtures.
- Updated docs/04-LLD.md (sandbox/cgroup.py marked implemented, with the remaining coupling stated).
- Commands/results: `python3 -m unittest -q tests.test_sandbox_cgroup_imports` Ran 19 OK; `tests.test_sandbox_workspace_imports tests.test_sandbox_source_imports` Ran 23 OK; `tests.test_journal_imports tests.test_journal_migrations` Ran 26 OK.
- Extra: `python3 -m unittest discover -s tests` before the change: Ran 906, failures=5, errors=154, skipped=5; after: Ran 925 (+19), identical failures=5, errors=154, skipped=5, and the sorted ERROR/FAIL name lists are identical (pre-existing; includes `test_native_boundaries.CgroupIntegrationTests`, which I did not diagnose; discover mode with top-level imports like `test_collector` is a known loader issue per earlier rounds).
- Remaining gaps: `sandbox/cgroup.py` still imports `loopn.engineering.codex.strict_json`, `contracts` (incl. native gate) and `runtime._directory`, and callers/ledger (`worker*`, `relay_runtime`, journal-backed `ledger.db`) still use the legacy path; it still assumes a systemd service with a `broker` leaf; `tools/m2_scope_a_recover.py` frozen manifest lists `engineering/cgroups.py` and not the new path (not executed or edited); PR #18 frozen v2 recovery ZIP and r3 source archive are absent from this harness (not synthesized); native gate closed.

## M2 sandbox Codex policy extraction (m2-extract-sandbox-codex-policy, round 1)
- Moved the body of `loopn/engineering/native_policy.py` verbatim to `loopn/sandbox/codex_policy.py`; only the relative imports
  (`.contracts`, `.runtime`, `.worker`, and the lazy `.codex`/`.runtime._directory`) became absolute `loopn.engineering.*` imports.
  `loopn.engineering.native_policy` is now an explicit re-export (with `__all__`) of every previously exposed module-level name
  (`dataclass`, `hashlib`, `json`, `os`, `Path`, `re`, `fingerprint`, `BoundaryError`, `digest`, `PINNED_CLI`, `WorkerBinding`,
  `WorkerIdentityPolicy`, `_toml`, `CodexClientPolicy`) with identical objects. No sandbox backend chosen; parser contract and native gate untouched.
- Added `tests/test_sandbox_codex_policy_imports.py` (19 tests): fresh `-I` processes in both import orders with socket/Popen/system/fork patched to fail and
  cwd/environ/listing checked unchanged; identity of all names; policy/settings/document/profile/envelope/argv/worker-identity fingerprints pinned to values computed
  from the pre-move code (`git show HEAD:...`); stdin, 71-element argv prefix/suffix, client environment, `_toml` cases; invalid digests/image ids; mismatched approved
  subjects; prompt bounds (65536 bytes ok, 65537 rejected); startup-override paths with Popen patched to fail; synthetic auth metadata in private `.test-fixtures` dirs (unsafe
  mode/size/symlink/hardlink/directory/override files rejected, `open` patched to fail); worker identity with mocked `getresuid/getresgid/getgroups` and `/proc/self/status`.
  Existing tests unchanged.
- Commands/results: `python3 -m unittest -q tests.test_sandbox_codex_policy_imports` -> Ran 19, OK; `tests.test_sandbox_cgroup_imports tests.test_sandbox_workspace_imports
  tests.test_sandbox_source_imports` -> Ran 42, OK; `tests.test_adapter_imports tests.test_adapters` -> Ran 11, OK.
- Limitation: `runtime._directory` rejects this VM's `/home` (owned by uid 65534), so the metadata tests patch only the non-private ancestor trust check in `runtime._trusted`
  (the final private-directory uid/mode check stays real); ancestor custody is therefore not tested here.
- Existing `test_native_boundaries` (29 tests, 13 errors) and `test_agent_integration` (27 tests, 22 errors) run via `discover -s tests -p <file>` fail only with
  "runtime directory ownership or permissions are unsafe" (the same `/home` ownership). I did not run a pre-change baseline, so this is attributed to the environment, not confirmed pre-existing. Full suite not run.
- Remaining legacy coupling: new module imports `loopn.engineering.contracts/runtime/worker/codex`; worker_process, worker_daemon, relay_*, client_boundary, installation and
  native_acceptance still import via the legacy path; `model_artifacts.ARTIFACTS` still names `native_policy.py` only (the relocated file is not in the staged artifact list).
- PR #18's frozen v2 recovery ZIP and r3 source archive are absent from this harness (not synthesized). No S7 validation or security boundary is proven; not production acceptance.

## M2 extract GitStore into loopn.verify (round 1)
- Added `loopn/verify/__init__.py` (inert) and `loopn/verify/gitstore.py` (`GitStore` moved verbatim; only the two relative imports became
  `loopn.engineering.contracts` / `loopn.sandbox.workspace`). `loopn/engineering/gitstore.py` is now an explicit re-export of the identical
  class and of the previously exposed `BoundaryError`, `FrozenTree`, `object_id`, `os`, `Path`, `shutil`, `subprocess` (with `__all__`).
  Custody checks, trusted Git selection, environment, hooks/protocol settings, 15 s timeout, 4096-byte output cap and blob/tree identity checks are unchanged.
- Added `tests/test_verify_gitstore_imports.py` (9 tests): both import orders in fresh `-I` interpreters, object identity/exports,
  mocked-subprocess init and blob/tree observations, mismatched blob/tree/malformed output, return-code/oversize/timeout/OSError rejection,
  constructor custody and untrusted-Git rejection. Git is never executed; `Path.stat` and `subprocess.run` are mocked. Existing tests unchanged.
- Updated the `verify/` entry of the module layout in docs/04-LLD.md.
- Commands: `python3 -m unittest -q tests.test_verify_gitstore_imports` -> Ran 9, OK;
  `python3 -m unittest -q tests.test_sandbox_workspace_imports tests.test_source_policy tests.test_incremental_publication` -> Ran 52, OK.
  The full suite was not run (an earlier note records a pre-existing environment failure on "unsafe system Git installation" in real-Git tests).
- Limitations: real Git behavior is not exercised by the new tests; `tools/m2_scope_a_recover.py` and `model_artifacts` still list the legacy path only (not touched);
  verification-contract extraction and sandbox backend are out of scope; PR #18's frozen v2 recovery ZIP and r3 source archive are absent from this harness (not synthesized);
  external acceptance remains unresolved and the native gate stays closed.

## M2 resource admission decision (m2-resource-admission-decision, round 1)
- Added `loopn/sandbox/admission.py`: frozen `AdmissionPolicy`/`MemoryObservation`/`AdmissionDecision`, pure `decide`, bounded parsers (meminfo, memory PSI, cgroup memory.current/max), `observe`/`decide_from_reader` with an injected reader. Stdlib-only; no writes, sleeps, subprocesses or backend selection. `claim_fake`, approval, attempts, native gates, existing tests and sandbox selection untouched.
- Semantics (equality admits): available >= request+reserve; available-request >= min_available; finite cgroup headroom >= request+reserve (current > max => 0 headroom); PSI avg10 <= threshold. Missing PSI file => MemAvailable-only fallback; other PSI/required failures => status `invalid`, reason `invalid_observation:<code>`.
- Added `tests/test_resource_admission.py` (17 tests; round 2 added strict validation of every PSI field and a validated, tuple-normalised AdmissionDecision). Updated docs/04-LLD.md 8.4 (implemented, not connected to claiming, not native-validated).
- Commands: `python3 -m unittest -q tests.test_resource_admission` -> Ran 17, OK; `python3 -m unittest -q tests.test_sandbox_cgroup_imports tests.test_sandbox_workspace_imports` -> Ran 29, OK; `python3 -m unittest -q tests.test_store tests.test_store_migrations` -> Ran 61, OK. Full suite not run.
- Gaps: not wired into claiming; no real /proc or cgroup reader supplied (reader is injected); no native-host validation; thresholds are not yet read from config; PR #18's frozen v2 recovery ZIP and r3 source archive are absent from this harness (not synthesized); native gate stays closed.

## M2 passive TOML configuration loader (round 1)
- Added `loopn/config.py` (`parse_config`, `load_config`, frozen dataclasses, `ConfigError`), `tests/test_config.py` (14 tests), and LLD section 11.1 (API, bounds, defaults, gaps). No existing file other than docs/04-LLD.md and this file was edited; existing tests unchanged.
- Passive: stdlib only, no I/O on import, no env/credential/path resolution, no db/adapter/process/network/exporter/sandbox. Unknown keys rejected at all levels, bool-as-int rejected, routing references checked, auto-merge enable requires `autonomous` level plus complete fields; level presets deliberately not applied.
- Commands: `python3 -m unittest -q tests.test_config` -> Ran 14, OK; `python3 -m unittest -q tests.test_resource_admission tests.test_adapters tests.test_domain` -> Ran 40, OK; `python3 -m unittest -q tests.test_store tests.test_store_migrations` -> Ran 61, OK. Full suite not run.
- Gaps: nothing consumes the config yet (no controller/router/admission/policy_hash wiring, no CLI/discovery); task-kind/label vocabularies and egress hosts unverified; the file-descriptor read has no concurrent-modification test; PR #18's frozen v2 recovery ZIP and r3 source archive remain absent (not synthesized); external native validation unperformed. Status: ready_for_review (human review, not production acceptance).

## M2 config-to-admission policy binding (m2-config-admission-policy-binding, round 1)
- Added `policy_from_config(config, reserve_bytes, max_request_bytes)` (and `MIB`) to `loopn/sandbox/admission.py`; `min_free_memory_mb` -> bytes at 1 MiB per unit, pressure preserved, reserve/max request explicit (no defaults). Failures raise `AdmissionError` (`invalid_value`/`invalid_bounds`), no clamping. Existing admission semantics, reservation paths, approval, native gate and tests untouched.
- Added `tests/test_config_admission.py` (7 tests): default/nondefault TOML, equality and one-past boundaries for memory, reserve, request size and pressure, invalid direct config values, overflow, no file/env/subprocess/socket/sqlite access (mocked). Updated docs/04-LLD.md 8.4.
- Commands: `python3 -m unittest -q tests.test_config_admission` -> Ran 7, OK; other acceptance commands are rerun below/by supervisor.
- Gaps: reservation wiring, claim/controller integration and native-host validation remain incomplete; PR #18's frozen v2 recovery ZIP and r3 source archive remain absent (not synthesized). Status: ready_for_review (human review, not production acceptance).

### Round 2
- Reviewer R1 fixed: `policy_from_config` now range-checks integer pressure (0..100) before delegating, so `10**1000`/`-10**1000` raise `AdmissionError` instead of `OverflowError`. Regression cases added to `test_invalid_direct_config` (still 7 tests).
- Commands: `python3 -m unittest -q tests.test_config_admission tests.test_config tests.test_resource_admission tests.test_store tests.test_store_migrations` -> Ran 99, OK. Gaps unchanged (reservation wiring, native validation, absent frozen v2 ZIP / r3 archive). Status: ready_for_review.

- Round 3: Reviewer R2 fixed: `policy_from_config` rejects `min_free_memory_mb` > 2**30 (the config parser's bound) with `AdmissionError('invalid_value')`; new test `test_min_free_memory_config_bound` (2**30 ok, 2**30+1 fails). `python3 -m unittest -q tests.test_config_admission tests.test_config tests.test_resource_admission tests.test_store tests.test_store_migrations` -> Ran 100, OK. Gaps unchanged (reservation wiring, native validation, absent frozen v2 ZIP / r3 archive). Status: ready_for_review.

## M2 config-to-simple-CI-policy binding (m2-config-ci-policy-binding, round 1)
- Added `loopn/publish/config.py` (`simple_ci_policy_from_config(project, trusted_app_ids, max_age_seconds)`) returning the existing `CIPolicy.simple`; added `tests/test_config_ci.py` (8 tests: TOML conversion, order, identity equivalence/changes, decode round trip, invalid mappings/checks/ages/projects, no-I/O and no-mutation via mocks); LLD section 11.2. Existing policies, decoders, publication authorization and native gate untouched; not wired into installation/acceptance.
- Commands: `python3 -m unittest -q tests.test_config_ci` -> Ran 8, OK; `python3 -m unittest -q tests.test_config tests.test_ci_policy_documents tests.test_simple_ci tests.test_publish_ci_imports` -> Ran 47, OK. Full suite not run.
- Gaps: no consumer; source of the trusted app-ID mapping undefined; PR #18's frozen v2 recovery ZIP and r3 source archive absent (not synthesized); external/native validation unperformed. Status: ready_for_review (human review, not production acceptance).

## M2 extract source secret scanner (m2-extract-source-secret-scanner, round 1)
- Moved `secret_candidate` verbatim into new `loopn/verify/scan.py`; `loopn/sandbox/workspace.py` imports it (so `SourceFile` uses it and `loopn.engineering.workspace` re-exports the identical object). Detection patterns/filename checks unchanged; no policy broadening, journal redaction, verification contract, existing tests, native gate or recovery tooling touched. Updated docs/04-LLD.md verify layout entry.
- Added `tests/test_verify_scan.py` (7 tests, synthetic secrets only, offline): case-folded filenames/suffixes, token length boundaries (15/16/17), private-key markers, benign content, binary bytes, identity of exports under both import orders, SourceFile rejection under default and binary-enabled policies.
- Commands: `python3 -m unittest -q tests.test_verify_scan` -> Ran 7, OK; `python3 -m unittest -q tests.test_sandbox_workspace_imports tests.test_sandbox_source_imports tests.test_source_policy` -> Ran 49, OK; `python3 -m unittest -q tests.test_incremental_publication` -> Ran 16, OK. Full suite not run.
- Gaps: the now-unused `import re` remains in sandbox/workspace.py; PR #18's frozen v2 recovery ZIP and r3 source archive remain absent (not synthesized); external/native validation unperformed. Status: ready_for_review (human review, not production acceptance).

## M2 extract publish checkout contract (m2-extract-publish-checkout, round 1)
- Moved `CheckoutContract` and `ReviewedCheckoutObserver` verbatim into `loopn/publish/checkout.py` (only import lines changed: `loopn.publish.ci`, `loopn.publish.collector`, `loopn.engineering.contracts/workspace`). `loopn/engineering/checkout.py` is now an exports-only shim with `__all__`; objects are identical. `loopn/publish/collector.py` is untouched: its lazy `from loopn.engineering.checkout import ReviewedCheckoutObserver` is pinned by the existing `test_publish_collector_imports` and resolves to the same class. Updated docs/04-LLD.md publish layout entry.
- Added `tests/test_publish_checkout_imports.py` (12 tests, offline): all ordered subsets (1-4) of four modules in fresh interpreters with identity/`__module__` checks and an audit hook plus network denial (no subprocess, network or file mutation on import); shim exports-only; workflow byte length/SHA-256 and contract identities pinned from the pre-move code for two contracts; `require_profile` mismatches; 16 invalid-contract rejections; fake-client observer: successful exact-head evidence, mismatched repo/head/event/workflow id/status/conclusion/workflow bytes, mismatched or malformed base contents (bytes, sha, size, path, type, encoding, bad base64, non-str, oversize, non-dict), missing/duplicated/failed/skipped/incomplete/unordered/unbounded steps, wrong job sets, tolerated runner steps; native client (`simulated=False`) rejected with zero remote reads.
- Commands/results: `python3 -m unittest -q tests.test_publish_checkout_imports` -> Ran 12, OK; `python3 -m unittest -q tests.test_publish_ci_imports tests.test_publish_collector_imports tests.test_publish_github_imports` -> Ran 19, OK; `python3 -m unittest -q tests.test_simple_ci tests.test_ci tests.test_ci_policy_documents tests.test_config_ci` -> Ran 57, OK; `python3 -m unittest discover -s tests -p 'test_collector.py'` -> Ran 18, OK.
- Not clean: `python3 -m unittest discover -s tests -p 'test_native_boundaries.py'` -> Ran 29, 13 errors, all `BoundaryError: runtime directory ownership or permissions are unsafe` (environment; none in `TrustedCheckoutTests`). I did not run a baseline comparison, so these are not confirmed pre-existing. `test_scope_a_recovery` errors because the frozen archive is absent (the recovery tool was not executed). `tests.test_native_boundaries`/`tests.test_collector` via dotted names fail to import bare `test_*` siblings unless tests/ is on sys.path (pre-existing style). Full suite not run.
- Gaps: PR #18's frozen v2 recovery ZIP and r3 source archive are absent (not synthesized); `tools/m2_scope_a_recover.py` still lists `loopn/engineering/checkout.py` in its pinned manifest (not touched or executed); no native or production acceptance claimed; callers not migrated. Status: ready_for_review (human review only).
- Round 2 (reviewer R1): the legacy shim now also re-exports every other name the pre-move module exposed (`base64`, `dataclass`, `re`, `shlex`, `fingerprint`, `CINotReady`, `CheckoutEvidence`, `BoundaryError`, `object_id`, `require_native_execution`, `git_hash`, `safe_path`) with identity preserved and listed in `__all__`; fresh-interpreter test extended to check identity of all 14 names. Re-ran `python3 -m unittest tests.test_publish_checkout_imports` -> Ran 12, OK; the other acceptance modules together -> Ran 76, OK. Frozen v2 recovery ZIP and r3 source archive remain absent (not synthesized); native gate closed; no native or production acceptance claimed.

## M2 config source-freezing policy (m2-config-source-freezing-policy, round 1)
- Added optional `projects.<name>.source` table (`SourceConfig`, `ProjectConfig.source`) in `loopn/config.py`; limits/defaults/ceilings come lazily from `loopn.sandbox.workspace` (`SourcePolicy`, `POLICY_CEILINGS`), not duplicated. Added `source_policy_from_config` in new `loopn/sandbox/config.py` returning the existing `SourcePolicy` (validated by `SourcePolicy` itself). LLD section 11.3 added. Existing tests unchanged.
- Added `tests/test_config_source.py` (10 tests): omitted/explicit-default identity, nondefault identity, >1024 files with binary, ceilings, invalid TOML, invalid direct values/types, immutability, mocked no-I/O.
- Commands: `python3 -m unittest -q tests.test_config_source` -> Ran 10, OK; `python3 -m unittest -q tests.test_config tests.test_config_admission tests.test_config_ci` -> Ran 30, OK; `python3 -m unittest -q tests.test_source_policy tests.test_sandbox_workspace_imports tests.test_sandbox_source_imports` -> Ran 49, OK. Full suite not run.
- Gaps: no lifecycle propagation or runtime consumption (belongs to the existing blocked agent source-policy propagation task); native gate remains closed; PR #18's frozen v2 recovery ZIP and r3 source archive remain absent (not synthesized); no native/production validation. Status: ready_for_review (human review only).

## M2 verifier advisory findings (round 1) - status: ready_for_review (checked portion only)
- Added `loopn/verify/advisory.py`: pure `analyze(baseline, candidate, limits)` over immutable `Mapping[str, bytes]` snapshots; Python only.
  Codes: `ADV-TEST-DELETED`, `ADV-TEST-SKIPPED`, `ADV-ASSERTION-REMOVED`, `ADV-TEST-ENV-BRANCH`, `ADV-BROAD-EXCEPT`; findings are (path, line, code), no source text.
  Baseline/candidate ASTs are compared (count/signature based), so unchanged suspicious code gives no finding. Syntax errors, binary/non-UTF-8 files, invalid
  paths/values and exhausted bounds (files, bytes, nodes, depth, findings) give explicit `ADV-INC-*` entries and `complete=False`.
- Added `tests/test_verify_advisory.py` and LLD section 6.1 (supported patterns, false positives/negatives, limits, pending integration). No existing code or tests modified.
- Commands: `python3 -m unittest -q tests.test_verify_advisory` -> Ran 33, OK; `python3 -m unittest -q tests.test_verify_scan tests.test_source_policy` -> Ran 33, OK;
  `python3 -m unittest -q tests.test_config tests.test_domain` -> Ran 28, OK. Full suite not run.
- Remaining gaps: component only - no verdict/publisher integration, `advisory_action`/`repair_threshold` policy, routing, repair, scope gates or native execution (gate stays closed);
  heuristic detection (see 6.1); purity test is a source-text check plus a non-import check, not a sandbox proof; PR #18's frozen v2 recovery ZIP and r3 source archive are
  absent from this harness (not synthesized). Not production acceptance; independent review pending.

### Round 2 (m2-verifier-advisory-findings) - status: ready_for_review (checked portion only)
- Reviewer R1 fixed: snapshot entry count (`Limits.max_entries`) and aggregate bytes of all entries (any type) enforced during iteration before copying/comparison; exhaustion abandons the snapshot with `ADV-INC-LIMIT-ENTRIES` / `ADV-INC-LIMIT-TOTAL-BYTES`.
- R2 fixed: skip markers compared by normalised AST per scope (changed `skipif`/`skipUnless` condition or marker type is a new `ADV-TEST-SKIPPED`; moves are not).
- R3 fixed: every `.py` file is validated even if unchanged (malformed/binary/oversized -> incomplete, no findings from unchanged code).
- Tests: `python3 -m unittest -q tests.test_verify_advisory` -> Ran 41, OK; `tests.test_verify_scan tests.test_source_policy tests.test_config tests.test_domain` plus advisory together -> Ran 102, OK.
- Remaining gaps unchanged: no verdict/publisher integration; PR #18 frozen v2 recovery ZIP and r3 source archive absent from this harness (not synthesized). Not production acceptance.

### Round 3 (m2-verifier-advisory-findings) - status: ready_for_review (checked portion only)
- Reviewer R1 fixed: `match` case patterns and guards are now inspected (in addition to the subject) for test-name/test-env branches; findings are located on the pattern/guard line and compared by normalized signature, so unchanged or moved cases give nothing. Test `test_match_case_pattern_and_guard` added.
- Tests: `python3 -m unittest -q tests.test_verify_advisory` -> Ran 42, OK; advisory + `tests.test_verify_scan tests.test_source_policy tests.test_config tests.test_domain` together -> Ran 103, OK.
- Gaps unchanged: component only, no verdict/publisher integration; PR #18 v2 recovery ZIP and r3 source archive remain absent (not synthesized); no production acceptance claimed.

## M2 advisory policy decisions (m2-advisory-policy-decisions, round 1) - status: ready_for_review (checked portion only)
- Added `loopn/verify/advisory_policy.py`: frozen `AdvisoryPolicy`, `policy_from_project`, `decide`/`decide_for_project`, frozen `AdvisoryDecision`. Outcomes `clean`, `annotate`, `review-required`, `policy-blocked`, `incomplete`; incomplete is never clean under any action; `repair_candidate = len(findings) > repair_threshold`. Malformed policies (incl. bool thresholds), results and decisions raise `PolicyError`. No publication authorization, review launch or repair start. LLD section 6.2 added. Existing code and tests unchanged.
- Added `tests/test_advisory_policy.py` (20 tests; round 2 added malformed-path rejection: absolute, backslash, empty/dot/dotdot components; empty allowed only for unattributed incomplete reasons): real analyzer output, default and nondefault TOML, all actions, threshold below/equal/above, incomplete, invalid inputs, mocked no-effects.
- Commands: `python3 -m unittest -q tests.test_advisory_policy` -> Ran 20, OK; `python3 -m unittest -q tests.test_verify_advisory tests.test_config` -> Ran 56, OK; `python3 -m unittest -q tests.test_verify_scan tests.test_source_policy tests.test_domain` -> Ran 47, OK. Full suite not run.
- Gaps: no review-agent, verdict, publisher or repair integration; native gate remains closed; PR #18 frozen v2 recovery ZIP and r3 source archive absent (not synthesized); purity tests are mocks plus a source-text check, not a sandbox proof. Not production acceptance.

## M2 repeated test outcome classification (m2-repeated-test-outcome-classification, round 1) - status: ready_for_review (checked portion only)
- Added `loopn/verify/run_tests.py` (frozen `RunSpec`, `RunObservation`, `RunOutcome`, pure `classify`, `RunOutcomeError`) and LLD section 6.3. Outcomes `passed`, `tests_failed`, `nondeterministic`, `incomplete`; missing, duplicate, extra, identity-mismatched or unfinished observations are `incomplete` with `RUN-INC-*` reasons and never succeed. Repetitions exact int 1..10; exit statuses exact int (bool rejected). No config defaults changed; nothing launched; no receipt or publication authorization.
- Added `tests/test_verify_run_tests.py` (17 tests). Existing tests unchanged.
- Commands: `python3 -m unittest -q tests.test_verify_run_tests` -> Ran 17, OK; `tests.test_advisory_policy tests.test_verify_advisory tests.test_verify_scan` -> Ran 69, OK; `tests.test_config tests.test_source_policy tests.test_domain` -> Ran 54, OK. Full suite not run.
- Gaps: no sandbox execution, durable verdict, publisher or config-to-verification binding; exit-status agreement cannot prove full test determinism; native gate remains closed; PR #18 frozen v2 recovery ZIP and r3 source archive absent (not synthesized). Not production acceptance.
- Round 2: reviewer R1 fixed. `classify` now groups observations per index; an index with several observations is ambiguous (`RUN-INC-DUPLICATE`, no status contributed, unfinished reasons collected across the whole group), so the result is order independent. Added `test_duplicates_order_independent` (permutations). `tests.test_verify_run_tests` -> Ran 18, OK; combined acceptance modules (run_tests, advisory_policy, verify_advisory, verify_scan, config, source_policy, domain) -> Ran 141, OK. Still absent: frozen v2 recovery ZIP and r3 source archive (not synthesized). Full suite not run.

## M2 descriptive publication PR titles (m2-descriptive-publication-pr-titles, round 1) - status: ready_for_review (checked portion only)
- Changed `loopn/publish/commit.py`: `derive_title`/`generic_title`/`MAX_TITLE`; new CREATE_PR titles come from the first nonblank line of the redacted summary (whitespace collapsed, Cc/Cf/Cs dropped, 200 code-point cap, generic fallback). `publish` reuses the title of an already journaled CREATE_PR whose other fields match, so legacy generic requests keep identity/idempotency key and replay creates no duplicate PR. LLD section added in `docs/04-LLD.md`. Existing tests unchanged.
- Added `tests/test_publication_titles.py` (13 tests, self-contained fake GitHub, no dependency on `test_publication`/`test_ci`): derivation edge cases, credential (including at the truncation boundary) absent from title and journal, title in fake request and durable intent, body marker/disclaimers intact, native gate refusal, replay of new confirmed and lost-response operations, legacy confirmed and ambiguous (UNKNOWN) replay. Mutation check: disabling the legacy-title reuse fails 3 legacy tests.
- Commands: `python3 -m unittest -q tests.test_publication_titles` -> Ran 13, OK; `python3 -m unittest -q tests.test_publication_titles tests.test_publish_commit_imports tests.test_incremental_publication tests.test_merge_observation tests.test_publish_github_imports` -> Ran 87, OK. Full suite not run; `tests.test_publication` cannot import here (needs `test_ci` on the path, the blocked fixture).
- Limitations: legacy ambiguous replay test stubs `journal.block` so the attempt stays authorized (after real blocking, publish refuses earlier); redaction is the existing heuristic `Redactor` (e.g. `Authorization: Bearer x` leaves `x`); no native/external validation; native gate stays closed. PR #18 frozen v2 recovery ZIP and r3 source archive remain absent (not synthesized). Not production acceptance.

- Round 2: reviewer R1 fixed. `derive_title` now redacts the normalized line again before truncating (removing U+200B/NUL etc. could reassemble a credential), and `Publisher.publish` also redacts the control/format-stripped view of the summary when it differs. Added `test_credential_reassembled_by_normalization_is_redacted` (interrupted tokens, also at the truncation boundary; asserted absent from the outgoing title and durable CREATE_PR request). `python3 -m unittest -q tests.test_publication_titles` -> Ran 14, OK; with `tests.test_publish_commit_imports tests.test_incremental_publication tests.test_merge_observation tests.test_publish_github_imports` -> Ran 88, OK. Full suite not run. Still absent: frozen v2 recovery ZIP and r3 source archive (not synthesized); no native/external validation. Status: ready_for_review.

## M2 verifier verdict composition (m2-verifier-verdict-composition, round 1)
- Added `loopn/verify/verdict.py` (pure `decide(VerdictSpec, VerdictInput) -> VerdictDecision`; verdicts `blocked` > `incomplete` > `pending-review` > `pass`;
  fixed six-gate vocabulary; exactly one revalidated `RunOutcome` per required command; stable sorted de-duplicated `VER-*` reason codes without supplied content;
  bounds: 1..32 commands, 64 outcomes, 64 gate results). Added `tests/test_verify_verdict.py` (22 tests) and LLD section 6.4.
  Existing run_tests, advisory, advisory_policy, receipts, publisher, native gates, migrations and legacy contracts are untouched.
- Commands: `python3 -m unittest -q tests.test_verify_verdict` -> Ran 22, OK; `... tests.test_verify_run_tests tests.test_advisory_policy tests.test_verify_advisory` -> Ran 80, OK;
  `... tests.test_verify_scan tests.test_source_policy tests.test_domain` -> Ran 47, OK. No skips. Full suite not run.
- Design choices: identity/policy mismatches and missing/duplicate/unexpected evidence yield `incomplete` (never pass); a duplicated gate containing a failure still blocks.
- Gaps: nothing produces gate results or the command set from real scope/secret/tree checks; no durable verdict row, `command_hash`/`policy_hash`; no review launch or result (`pending-review` stays pending);
  not wired to publisher; hidden tests not modelled; PR #18 v2 recovery ZIP and r3 archive absent (not synthesized). Not production acceptance; independent review pending.

### Round 2 (m2-verifier-verdict-composition)
- Fixed review findings: duplicate command groups now still classify each identity-matching outcome (failed/nondeterministic duplicates block, plus `VER-CMD-DUPLICATE`); `_revalidate` normalizes any exception from nested validators to a fixed `VerdictError`; `VerdictInput` snapshots outcomes/gates into tuples.
- Added 3 tests (25 total in `tests.test_verify_verdict`). Commands: `python3 -m unittest tests.test_verify_verdict` -> Ran 25, OK; combined acceptance modules (verdict, run_tests, advisory_policy, advisory, scan, source_policy, domain) -> Ran 152, OK.
- Gaps unchanged: no receipt/publisher/review integration; PR #18 frozen v2 recovery ZIP and r3 source archive absent (not synthesized). Not production acceptance.
- Round 3: reviewer R1 fixed. `_fields` and the gate/advisory/outcome rebuilds in `decide` now normalize structurally incomplete frozen objects (deleted attributes) into fixed-message `VerdictError`; `decide` also uses the revalidated copies. Added `test_structurally_incomplete_objects` (26 total). `python3 -m unittest tests.test_verify_verdict` -> Ran 26, OK; combined acceptance modules -> Ran 153, OK. Full suite not run. Not production acceptance.

## M2 durable verdict evidence (m2-durable-verdict-evidence, round 1) - status: ready_for_review (checked portion only)
- Added optional versioned extension `m2_verdicts` (`M2_VERDICT_SCHEMA`, marker `m2_verdict_schema`=1, `ensure_verdict_schema` in `loopn/migrations.py`; `SQLiteStore.activate_verdicts`/`verdicts_active`, `VerdictStore` protocol in `store/base.py`). Never created implicitly; baseline-v1 and legacy journal databases are byte-identical after open (tested). Existing extension is revalidated on every open; partial, marker-only, objects-without-marker, malformed/relaxed table, extra object, unsupported version, marker without journal marker all fail closed without repair.
- Added `loopn/verify/evidence.py` (`VerdictRecord`, `build_record`, `command_hash`, `verdict_from_reasons`) and `loopn/journal/verdicts.py` (`VerdictJournal.record/lookup/is_current`). Verdict is recomputed with `verdict.decide`; row + event commit in one transaction; identical write idempotent; conflicting evidence raises `VerdictConflict` and rolls back; lookup rejects altered base/tree/command/repetitions/profile/policy/candidate/generation/provenance; tampered rows fail closed; no raw content stored. LLD section 6.5 added. Existing tests unchanged.
- Tests: `tests.test_verdict_journal` 14 + `tests.test_verdict_schema` 17 = 31, OK. Commands: `python3 -m unittest -q tests.test_verdict_journal tests.test_verdict_schema` -> Ran 31, OK; `... tests.test_verify_verdict tests.test_verify_run_tests tests.test_advisory_policy tests.test_verify_advisory` -> Ran 106, OK; `... tests.test_store tests.test_store_migrations tests.test_journal_migrations` -> Ran 83, OK; extra `tests.test_store_imports tests.test_journal_imports tests.test_merge_observation` -> Ran 34, OK. No skips. Full suite not run; no unresolved regression errors seen.
- Gaps: verdict not wired to publisher/receipts; the record is not a VerificationReceipt and authorizes nothing; one verdict per attempt (no supersession); native gate closed; PR #18 frozen v2 recovery ZIP and r3 source archive absent (not synthesized). Not production acceptance.

### Round 2 (m2-durable-verdict-evidence) - status: ready_for_review (checked portion only)
- R1 fixed: `m2_verdicts` gains `advisory_hash` (digest of advisory action + repair threshold), part of the exact binding checked by `lookup`; test changes only action or threshold and expects `VerdictConflict`.
- R2 fixed: `_signature` now keeps quoted literals/identifiers verbatim (whitespace/case folding only outside quotes); `'PASS'` and `'p ass'` CHECK variants are rejected (tests).
- R3 fixed: `ensure_verdict_schema` rejects a base version above the supported latest before creating anything (database unchanged, tested with `999`).
- R4 fixed: `ensure_journal_schema` validates the verdict marker/objects before it may insert a missing journal marker (tested through that entry point).
- Commands: `python3 -m unittest -q tests.test_verdict_journal tests.test_verdict_schema` -> Ran 35, OK; `... tests.test_verify_verdict tests.test_verify_run_tests tests.test_advisory_policy tests.test_verify_advisory` -> Ran 106, OK; `... tests.test_store tests.test_store_migrations tests.test_journal_migrations` -> Ran 83, OK.
- R5 / unresolved regression errors: `python3 -m unittest -q tests.test_verify_verdict tests.test_verify_run_tests tests.test_advisory_policy tests.test_verify_advisory tests.test_verify_scan tests.test_source_policy tests.test_domain` -> Ran 153, FAILED (errors=3): `tests.test_source_policy.WorkerPathTests` setUp raises `BoundaryError: runtime directory ownership or permissions are unsafe` (WorkerLedger directory custody check vs. the test fixture's temp directory). Reproduced identically with my tracked changes stashed (`tests.test_source_policy` alone: Ran 26, errors=3), so it is not caused by verdict storage; left unresolved, custody checks not weakened.
- Gaps unchanged: not wired to publisher/receipts; PR #18 frozen v2 recovery ZIP and r3 source archive absent (not synthesized). Not production acceptance.

## Round 3 – supervisor-reported test_source_policy errors
- `python3 -m unittest -q tests.test_verify_verdict tests.test_verify_run_tests tests.test_advisory_policy tests.test_verify_advisory tests.test_verify_scan tests.test_source_policy tests.test_domain` -> Ran 153, errors=3 (WorkerPathTests setUp: BoundaryError "runtime directory ownership or permissions are unsafe").
- Reproduced with my changes stashed (`tests.test_source_policy` -> Ran 26, errors=3), so pre-existing/environmental (checkout/temp directory mode/ownership vs. runtime strictness); not caused by the verdict work. No test or check was weakened. These tests are not among the three acceptance commands.
- Acceptance sets here: verdict_journal+verdict_schema+store+store_migrations+journal_migrations -> Ran 118, OK.

## Round 4 – same test_source_policy errors
- Re-ran the 7-module command: Ran 153, errors=3 (WorkerPathTests setUp BoundaryError). Still reproduces with tracked changes stashed (`tests.test_source_policy` Ran 26, errors=3) and under `umask 022`; the checkout directory itself is mode 0775 (group-writable), which the runtime custody check rejects. Environmental, not caused by verdict work; no check weakened; no code changed this round. Acceptance sets: verdict_journal+verdict_schema+store+store_migrations+journal_migrations Ran 118 OK.

## m2-durable-verdict-evidence round 5: unresolved regression errors
- Supervisor's extra run (`tests.test_verify_verdict ... tests.test_verify_scan tests.test_source_policy tests.test_domain`) reports Ran 153, errors=3, all in `tests.test_source_policy.WorkerPathTests` (setUp -> `WorkerLedger` -> `runtime._trusted`: "runtime directory ownership or permissions are unsafe"). Reproduced locally (also with umask 022): same 3 errors, same Ran 153.
- Not caused by this task: `git diff` shows no change to `loopn/engineering/*`, `tests/test_source_policy.py` or `tests/test_worker.py`; the failure is the strict ancestor-ownership/permission check on this harness's directory chain (uid 65534 ancestors, group-writable parents) that the existing fixture only partially works around. Not repaired because that would mean weakening the runtime check or rewriting existing tests, both prohibited.
- The three listed acceptance commands pass: verdict journal+schema Ran 35 OK; verify/advisory set (without source_policy/domain) OK; store/store_migrations/journal_migrations Ran 83 OK.

## Round 6: unresolved pre-existing regression errors
- `python3 -m unittest -q tests.test_source_policy` gives 3 errors ("runtime directory ownership or permissions are unsafe", raised from `loopn/engineering/runtime.py` via `tests/test_worker.py` setUp). The same 3 errors occur with my tracked changes stashed, so they predate this task and come from the engineering runtime directory-trust check. I did not change or weaken that check.
- Acceptance commands this round: verdict journal+schema 35 tests OK; verify/advisory 4-module set OK; store/migrations 83 tests OK. The wider supervisor set (adds test_verify_scan, test_source_policy, test_domain): 153 tests, 3 errors, all in test_source_policy.

## Round 7: unresolved regression errors (environmental, pre-existing)
- `python3 -m unittest -q tests.test_verify_verdict tests.test_verify_run_tests tests.test_advisory_policy tests.test_verify_advisory tests.test_verify_scan tests.test_source_policy tests.test_domain` -> Ran 153, FAILED (errors=3). All 3 are `tests.test_source_policy.WorkerPathTests` setUp raising `BoundaryError: runtime directory ownership or permissions are unsafe` (engineering/runtime.py `_trusted`).
- With this task's changes stashed, `python3 -m unittest -q tests.test_source_policy` -> Ran 26, FAILED (errors=3), the same errors. They are unrelated to verdict storage and come from the VM temp-directory ownership/permission check. Not fixed: weakening that check is forbidden.
- Acceptance sets: `tests.test_verdict_journal tests.test_verdict_schema tests.test_store tests.test_store_migrations tests.test_journal_migrations` -> Ran 118, OK.

## Round 8 note (m2-durable-verdict-evidence)
- Supervisor's extra run (`test_verify_*`, `test_advisory_*`, `test_verify_scan`, `test_source_policy`, `test_domain`) shows 3 errors, all `tests.test_source_policy.WorkerPathTests` raising `BoundaryError: runtime directory ownership or permissions are unsafe` from `loopn/engineering/runtime.py::_trusted` during `WorkerLedger` setUp. These are in unrelated, previously delivered code/tests (unchanged by this task) and depend on harness directory ownership/mode of the checkout path; I did not weaken the runtime check or edit those tests. Unresolved regression/environment error, not caused by verdict storage.
- Acceptance commands rerun: verdict journal/schema + verify/advisory + store/migration modules together -> Ran 224, OK.

## Round 9 regression note
- Acceptance commands (verdict journal/schema 2 modules, verify/advisory set, store/migrations/journal-migrations) all pass here. Combined run with `tests.test_verify_scan tests.test_source_policy tests.test_domain`: Ran 271, errors=3.
- Unresolved, not caused by this task: 3 `tests.test_source_policy.WorkerPathTests` errors (`BoundaryError: runtime directory ownership or permissions are unsafe`) from `WorkerLedger` private-directory checks in this harness (unmapped uid 65534 ancestors / checkout permissions). They occur in setUp before any verdict code, touch no file in this task's scope, and match the existing worker-test environmental failures recorded earlier. Not weakened or edited.

## Round 10: unresolved regression errors (pre-existing, unrelated)
- `python3 -m unittest -q tests.test_verify_verdict tests.test_verify_run_tests tests.test_advisory_policy tests.test_verify_advisory tests.test_verify_scan tests.test_source_policy tests.test_domain`: 153 tests, 3 errors (all `tests.test_source_policy.WorkerPathTests`, `BoundaryError: runtime directory ownership or permissions are unsafe` in `loopn/engineering/runtime.py` `_trusted`).
- With my tracked changes stashed, `tests.test_source_policy` alone gives 26 tests, 3 errors, so the failures are independent of this task. They come from the checkout/temp-directory ownership or permissions on this VM. Not weakened or modified. These tests are outside the task's acceptance list.

## m2-repository-lease-store (round 1 continuation)
- Changes: `loopn/migrations.py` (lease schema adoption/validation), `loopn/store/leases.py` (new `LeaseMixin`: activate_leases, register_worker, claim, heartbeat, release), `loopn/store/{base,sqlite,__init__}.py`, `docs/04-LLD.md`, tests `tests/test_repository_leases.py` and `tests/test_m2_schema_migrations.py`. No existing tests were edited.
- `python3 -m unittest -q tests.test_repository_leases tests.test_m2_schema_migrations` -> Ran 30, OK.
- `python3 -m unittest -q tests.test_verdict_schema tests.test_store tests.test_store_migrations tests.test_journal_migrations` -> Ran 103, OK.
- Remaining gaps: worker ids are unauthenticated labels; no lease expiry reaping/takeover (an expired lease keeps its lock until reconciled); revised storage is not wired into the controller/worker runtime; frozen v2 recovery ZIP and r3 source archive are absent from this harness and were not synthesized. Independent review is still pending. The 3 `test_source_policy` environmental errors recorded earlier are unrelated.

## m2-repository-lease-store — round 2 review fixes
- R1: `claim` now refuses while a legacy `m2_slot` row or open `m2_jobs` row exists, or an unresolved operation belongs to a non-leased attempt.
- R2: `release` checks unresolved operations (not CONFIRMED/NOT_SENT) for any attempt state/generation; interrupted ownership keeps the lock.
- R3: `release(outcome="passed")` is rejected once the lease has expired (cleanup with failed/cancelled still allowed).
- R4: adoption treats `NOT_SENT` as resolved, like `CONFIRMED`.
- Tests: `tests.test_repository_leases tests.test_m2_schema_migrations` 34 tests OK; `tests.test_verdict_schema tests.test_store tests.test_store_migrations tests.test_journal_migrations` 103 tests OK.
- Remaining gaps: expired leases are never reclaimed automatically (lock stays until owner releases with failed/cancelled); legacy-retained state is checked globally, not per repository; worker ids are unauthenticated labels.

## m2-repository-lease-store — round 3 review fixes
- R5 fixed: `claim_fake` (controller.py) and `EngineeringJournal._reserve` (journal/runs.py) now refuse admission when a retained repository lock exists (`LeaseMixin.repository_locked`; no-op on non-activated databases). Test: `test_legacy_admission_respects_retained_repository_lock_after_restart` (claim_fake path; the journal path shares the helper but has no dedicated test).
- R6 fixed: `finish_fake` rejects leased attempts (`LeaseMixin.attempt_leased`); they finish only via `release`. Test: `test_legacy_finish_cannot_bypass_lease_expiration`.
- Counts: tests.test_repository_leases + tests.test_m2_schema_migrations = 36 OK; legacy acceptance set = 103 OK. Remaining gap: journal reserve lock check lacks a direct regression test.

## m2-fenced-run-journal-recovery (round 1)
- Changes: `loopn/migrations.py` (new optional lifecycle extension: schema, marker, exact-signature validation, `ensure_lifecycle_schema`; `_reference`/`_is_baseline_or_journal` recognise it), `loopn/store/leases.py` (`activate_lifecycle`, `authorize_lease`, `approved_deadline`, `expire_leases`, holds on expiry/restart/cancel, claim split into `_claim_tx`, heartbeat deadline cap, release hold guard), `loopn/store/{base,sqlite,__init__}.py`, `loopn/controller.py` (restart/cancel holds; legacy fake intent/observe refuse lifecycle attempts), `loopn/journal/lifecycle.py` (new: admission-gated claim, fenced stage advance, quiescence, owner-directed reconciliation and resolve), `loopn/journal/runs.py` (`bind_lease`, fenced `begin_dispatch`, live-lease check in `_authorized`), `loopn/journal/verdicts.py` (fenced `record(lease=)`), `docs/04-LLD.md`, new `tests/test_lease_lifecycle.py`, `tests/test_lease_recovery.py`. No existing test edited.
- `python3 -m unittest -q tests.test_lease_lifecycle tests.test_lease_recovery tests.test_repository_leases` -> Ran 55, OK (20 + 11 + 24).
- `python3 -m unittest -q tests.test_resource_admission tests.test_config_admission tests.test_store tests.test_journal_migrations` -> Ran 92, OK.
- Design notes: the runtime-limit heartbeat cap applies only once lifecycle is active (an existing lease test requires legacy heartbeat to extend past `runtime_seconds`). Lifecycle runs are always simulated; `resolve` refuses non-simulated runs.
- Remaining gaps: worker ids stay unauthenticated labels and the owner principal is checked against the granted approval's label only; controller-owned journal calls (`intent`, `plan`, `remember`) require live lease authority but not worker credentials; reservations are released only by `release` or `resolve` (no timeout); admission observations are caller-injected and not timestamped; no real cgroup/native quiescence exists, so native cleanup stays unreachable; automatic M4 recovery and native execution remain disabled; frozen v2 recovery ZIP and r3 source archive are absent from this harness and were not synthesized. Independent review is pending.

## m2-fenced-run-journal-recovery round 2 (review fixes)
- R1: `EngineeringJournal.intent/plan/remember/review_ready/wait_ci` take `lease=(worker, fence)`; for lifecycle attempts they sweep expiry, then require full `authorize_lease(wide=True)` in the mutating transaction (credential-less calls rejected; legacy attempts unchanged). Stage changes go through `LeaseMixin.lifecycle_stage`, which bumps `m2_lifecycle.version` and writes the bounded `m2_stage` event in the same transaction (also used by `advance`).
- R2: expiry sweep and restart hold now cover every ACTIVE lease regardless of attempt stage; `_hold` interrupts RUNNING/WAITING_CI/REVIEW_READY attempts and blocks ACTIVE/STOPPING/AWAITING_MERGE tasks.
- R3: `release` re-checks expiry/hold inside its writing transaction for every outcome; an expiry found there creates the hold durably and keeps lock and reservation.
- R4: first lifecycle activation is refused (MigrationError) while any ACTIVE lease or repository lock exists.
- Tests: new regressions in `tests/test_lease_recovery.py` (JournalFences, PreLifecycleLease); two existing call sites in my own new test files pass lease credentials to `intent`. Acceptance 1 (`test_lease_lifecycle test_lease_recovery test_repository_leases`): Ran 61, OK. Acceptance 2 (`test_resource_admission test_config_admission test_store test_journal_migrations`): Ran 92, OK.
- Remaining gaps: owner/reconciler paths (`block`, `complete_merge`, `block_unmerged`, `settle_simulated_cancel`) are not lease-fenced and require the legacy slot, so they don't apply to lifecycle attempts; release's second-transaction expiry race falls back to a rollback (lock retained, next sweep holds). Frozen v2 ZIP / r3 archive remain absent.

## m2-project-verification-policy (round 1)
- Added `loopn/verify/config.py` (`VerificationPolicy`, `TrustedVerificationInputs`, `verification_policy_from_project`), `loopn/verify/scope.py` (`ScopeRules`), `HardGateFailure` and optional `rules` on `gate_change`/`freeze_candidate`/`Candidate` in `loopn/sandbox/workspace.py`, `repetitions`/`test_config_digest` on `VerificationProfile` and `verification_policy_digest` on `RepositoryProfile` (all omitted from identities at defaults). Docs: LLD 18.2. Repetition default remains 1; proposed 2 documented, not adopted.
- Tests added: `tests.test_verification_config` (10) and `tests.test_verification_scope` (12). Commands (all OK): `python3 -m unittest -q tests.test_verification_config tests.test_verification_scope` -> Ran 22; `tests.test_config tests.test_config_source tests.test_config_ci tests.test_config_admission tests.test_advisory_policy` -> Ran 60; `tests.test_engineering.WorkspaceTests tests.test_verify_scan` -> Ran 32.
- Wider regression: `tests.test_engineering tests.test_source_policy tests.test_ci tests.test_simple_ci tests.test_publication tests.test_jobs` -> Ran 214, errors=19, all in `tests.test_publication.PublicationTests`; the identical 19 fail with my tracked changes stashed (before/after lists diffed identical), so pre-existing/environmental. Not repaired; no test weakened.
- Umask/custody limitation (verified earlier, see round 3-6 notes): the checkout directory is group-writable (0775) so runtime custody checks reject it regardless of umask; not changed.
- Gaps: no independent reviewer was run by me (Duo's reviewer owns that; my own claim is not evidence); reapplication callers (`verifier.py`, `jobs.py`, `publish/commit.py`) do not yet pass `candidate.rules` (fail closed for permitted test edits); policy digest not yet populated into worker enrolment; the "already-inspected historical candidate" is absent from this tree, so nothing was salvaged; PR #18 v2 recovery ZIP and r3 archive absent (not synthesized); native gate closed; not production acceptance.

## m2-project-verification-policy (round 2, review fixes)
- R1 fixed: `_test_edit` (workspace.py) rejects any path containing a config/security/CI component (`.github`, `AGENTS.md`, `pytest.ini`, `Makefile`, `conftest.py`, ...) before the test-name heuristic. Test in `tests.test_verification_scope` (tests/pytest.ini, Makefile, AGENTS.md, conftest.py, .github/workflows/test_ci.yml stay review-gated).
- R2 fixed: `**/` compiles to `(?:.*/)?` (zero or more directories); `src/**/critical.py` protects `src/critical.py` and deeper files. Test added.
- R3 fixed: `worker_daemon.decode_profile` preserves `repetitions`, `test_config_digest`, `verification_policy_digest` (legacy defaults/identities unchanged); round-trip test using `policy.profile()`.
- R4 fixed: `VerificationProfile.schedule` (each command repeated `repetitions` times) is the single schedule used by `OwnedJobs.prepare`, `WorkerService._validate`, `WorkerVerification.advance`, `_evidence` and `VerificationReceipt.require`.
- Tests: `tests.test_verification_config tests.test_verification_scope` Ran 27 OK; config/source/ci/admission/advisory set Ran 60 OK; `tests.test_engineering.WorkspaceTests tests.test_verify_scan` Ran 32 OK under `umask 022`, but 1 failure (`test_export_requires_private_canonical_parent`) under the session umask 0077: `mkdir(mode=0o755)` becomes 0700 so the "unsafe" parent is private. This is the verified umask limitation of an unmodified existing test; not weakened or edited. Run the acceptance command with umask 022.
- Remaining gaps: as round 1 (reapplication callers not yet passing `candidate.rules`; no integration test through the full DB-backed scheduling path beyond schedule/receipt unit tests; independent review owned by Duo).

## m2-project-verification-policy (round 3, review fixes)
- Supervisor failure `WorkspaceTests.test_export_requires_private_canonical_parent`: this is the verified umask limitation, not a code defect. The unmodified test creates its "unsafe" parent with `mkdir(mode=0o755)`; under the supervisor/session umask 0077 that parent becomes 0700, so `export` correctly accepts it. `FrozenTree.export` is unchanged from baseline and the test was not edited or weakened. Under `umask 022` the acceptance command passes (Ran 32 OK).
- R5 fixed: `RepositoryProfile.gate(candidate)` is now the single gate used by `verifier._evidence`, `OwnedJobs.prepare` and `Publisher.publish`. With no bound policy it is the legacy `gate_change` (and refuses candidates carrying rules); with `verification_policy_digest` it requires `candidate.rules.identity == scope_rules_digest` and applies the rules (protected-path, scope and executable-mode hard gates; permitted test edits).
- R6 fixed: bound profiles also carry `baseline_tree` and require `verification.test_config_digest`; `gate` fails closed when the candidate baseline tree or its test/build-config digest (`baseline_test_digest`, now in `profile.py`, re-exported by `verify.config`) differs. `VerificationPolicy.binding()` supplies the three fields. Legacy identities unchanged when unbound.
- R7 fixed: `decode_profile(raw, source=None)` takes the trusted `SourcePolicy`; its identity must equal the document's `source_policy` (or be default when absent), otherwise BoundaryError. Round-trips for `max_files=2000` and `allow_binary=True` added.
- Tests: `tests.test_verification_config tests.test_verification_scope` Ran 32 OK (umask 022); config/source/ci/admission/advisory + WorkspaceTests + verify_scan + ci_policy_documents Ran 96 OK. `tests.test_publication` (PYTHONPATH=tests) errors=19 identically on the baseline archive and on this tree (pre-existing, environmental).
- Remaining gaps: the verifier/jobs/publisher gate is unit-tested via `RepositoryProfile.gate`, not through the full DB-backed worker flow; the baseline manifest digest is covered via the tree sha only; `agent_controller.py` still uses the legacy gate (unbound profiles only); independent reviewer response still owed by Duo.

## Round 4 (implementation)
- R7 fixed: `decode_setup`/`load_setup` take trusted `sources` (SourcePolicy objects); each profile's `source_policy` identity selects its policy, otherwise default (fails closed). Added `SetupSourcePolicyTests` (max_files=2000, allow_binary=True round-trip; absent/wrong policy refused).
- R8 fixed: `Publisher.publish` keeps the legacy `gate_change` call (and its patch seam) for unbound profiles without candidate rules; `RepositoryProfile.gate` tolerates candidates lacking `rules`. Unchanged `tests.test_merge_observation` passes.
- Tests (umask 022, PYTHONPATH=tests): verification_config, verification_scope, native_boundaries, merge_observation, engineering, verify_scan, config*, advisory_policy: Ran 201 OK. Under session umask 0077 `WorkspaceTests.test_export_requires_private_canonical_parent` still fails: the known umask limitation (test's mkdir(mode=0o755) becomes 0700); not edited.

## 2026-11-06 — targeted product source correction for m2-project-verification-policy

Status: `ready_for_review` for this checked correction. Changes remain uncommitted on top of the preserved round-4 patch. This status requests human review; it is not supervisor approval, production acceptance or complete M2 acceptance. No historical checkpoint/receipt or harness-owned task/acceptance configuration was changed.

Changes made together:

- F01: replaced protected-glob regex translation/backtracking with deterministic component and character dynamic programming. `**` is a whole component matching zero or more directories; adjacent recursive components collapse. Grammar, 100-rule and 240-byte pattern limits are enforced. Each immutable rules object retains tokenized patterns; a bounded cache avoids repeated tokenization during canonical reconstruction. Matching performs no compilation. Regressions count component/character work against polynomial bounds, include negative depth 4096 and 100-rule cases, and forbid tokenization during repeated matching.
- F02: `allow_test_edits` stays available. Only a leaf named `test_NAME` or `NAME_test` with a supported Python/C/C++ source extension gets the exemption; a test directory or test-named parent grants none. Dependencies, test infrastructure/configuration, security/CI files, scripts and deletions stay gated. `.env` and secrets are still refused by source scanning. Revised verification constructs candidate code with immutable baseline test/build/security bytes restored, excludes candidate test additions from acceptance authority, and retains test edits in the proposed output for advisory review. Job plans, worker handoff/evidence and receipts bind that acceptance tree separately from the published candidate tree. Worker intake refuses a changed baseline-check digest before staging. The recorded-export unit test and mocked worker-intake test are fixtures, not evidence of actual command execution or worker enrollment.
- F03: `ScopeRules` is frozen/slotted; candidate construction, low-level gates and enrolled profile decoding require its exact type and reconstruct validated canonical state. Bound repository documents now carry canonical rules alongside the verification policy digest and recomputed rules-document digest. The gate compares candidate documents to this enrolled binding and invokes the enrolled rules, never a candidate's identity property or matching methods. Changing a consistent rules/document pair changes the repository identity and requires new enrollment. Negative cases cover fake identities/methods, subclasses and deliberately corrupted derived state. No-policy gates and default identities remain compatible.
- F08: allowed-token validation now runs in the dataclass constructor, manifest converter and canonical document decoder. Absolute, traversal, ambiguous, metadata and unsupported wildcard tokens are rejected; the approved manifest's existing terminal `/**` conversion remains supported.
- Other review items: original commit/tree IDs are explicitly unverified claims; no independent Git-object verification was performed. The unittest main guard is now below every class in `test_verification_config.py`. Default verification repetition remains one, and the existing single schedule still drives ordinals, worker checks, receipt length and publisher verification. Non-default source-policy decoder roundtrips remain fail-closed; `worker_daemon.main()` does not supply those trusted policies, so actual enrollment propagation remains unproven. Publisher descriptions distinguish the acceptance source from the proposed tree. GitHub publication remains required later M2 scope.

Files changed by this correction (the checkout already contained uncommitted round-4 changes):

- Product: `loopn/verify/scope.py`, `loopn/verify/config.py`, `loopn/sandbox/workspace.py`, `loopn/engineering/profile.py`, `loopn/engineering/verification.py`, `loopn/engineering/jobs.py`, `loopn/engineering/worker.py`, `loopn/engineering/worker_daemon.py`, `loopn/engineering/verifier.py`, `loopn/publish/commit.py`.
- Tests: new `tests/test_verification_regressions.py` with three mandatory groups; `tests/test_verification_scope.py` supplies canonical enrolled rules in its identity fixture; `tests/test_verification_config.py` clears the new binding when constructing a legacy fixture, labels original IDs as claims and moves the main guard. No assertion was removed or weakened.
- Documentation: `docs/04-LLD.md`, new `docs/M2_FINAL_ACCEPTANCE_PLAN.md`, and this appended findings section.

Tests actually run this session:

1. `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=tests python3 -m unittest -q tests.test_verification_scope tests.test_verification_config tests.test_verification_regressions` — **47 tests, OK**, 0.350 s. This preceded two additional regression tests and the publisher-description change.
2. `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=tests python3 -m unittest -q tests.test_verification_scope tests.test_verification_config tests.test_verification_regressions tests.test_sandbox_workspace_imports tests.test_ci_policy_documents tests.test_publish_commit_imports.DurabilityTests.test_publish_happy_path_and_intent_precedes_dispatch tests.test_publish_commit_imports.RefusalTests.test_native_publication_refused_before_external_effects tests.test_publish_commit_imports.RefusalTests.test_unverified_candidate_and_missing_author` — **66 tests, OK**, 0.686 s on the final product/test edits. This includes all 16 cases in the three new mandatory groups; no failures, errors or skips. The first 47 are included in these 66; these are 66 distinct cases and 113 total case executions, not two independent acceptance runs.
3. Post-fix, in-memory matcher measurement via `PYTHONDONTWRITEBYTECODE=1 python3 - <<'PY'` using `ScopeRules.is_protected`, five negative matches per case: reported repeated-`**/` depth-14 case median **0.016 ms**, max 0.027 ms; nonadjacent recursive depth-4096 case median **36.689 ms**, max 39.224 ms; 100-rule depth-512 case median **32.539 ms**, max 33.150 ms. These local timings are observations, not portable performance guarantees; deterministic work-bound tests enforce the algorithmic limit. No old backtracking matcher was executed this session.
4. `git diff --check` — clean. No broad baseline/candidate suites, historical Duo tests, old Scope A tests, acceptance runner or privileged/native tests were run.

Remaining independent review and final acceptance obligations:

- Independently review the matcher grammar/cost, narrowed source permission, canonical rule enrollment and acceptance-tree/receipt binding. All review so far in this correction is local self-review.
- `m2-verifier-publication-integration` must finish and test the durable DB-backed worker -> repeated verification -> receipt -> offline publisher path. This correction adds necessary safety hooks and focused regressions; it does not establish complete end-to-end acceptance. Integration must cover all repetitions/ordinals, exact source/policy bindings, restart/lost/duplicate outcomes, failed/partial receipts and blocked publication before reconciliation. Source-policy propagation through actual approved daemon enrollment also needs evidence.
- The planned single exact-revision runner in `docs/M2_FINAL_ACCEPTANCE_PLAN.md` must discover/inventory all existing relevant checks and all three mandatory groups, retain baseline checks independently of candidate test edits, and grow integration/fault coverage as later M2 features are implemented. Future obligations are not marked passing. Run full final acceptance only after the M2 slice is implemented and ready, against one immutable source/test manifest in an authorized custody environment. Current historical fixture/ancestor-permission limitations are not waived or repaired by changing permissions or checks.
- Required later GitHub publication and native/security evidence remain outstanding and need their own authorization; no real GitHub write, push, merge, service activation, authentication, permission change, native/privileged execution or new paid resource occurred here. Literal `/var/tmp`, directory custody, external package assumptions, helper pins, privilege isolation, single-attempt policy, closed native gate, source scanning, exact revisions, verified publishing, no automatic merge and 10 GiB headroom requirements were not changed or newly proven.
- Frozen PR #18 v2 recovery ZIP and r3 source archive remain absent from this harness; neither was synthesized. They do not block the checked source correction and are not counted as accepted recovery inputs.
