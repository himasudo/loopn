# Duo goal pipeline (Codex-planned, multi-task)

For trusted VM execution, `goal start --execution-mode direct` binds the planner and every
child job to **UNSANDBOXED / TRUSTED DEVELOPMENT**; the default remains `sandboxed`. See
[Duo direct development](DUO_DIRECT_DEVELOPMENT.md) for launch commands, non-root logins,
automatic push/PR consent and the deliberate loss of same-UID credential isolation.

Extends `bin/loopn-duo` (no new supervisor). Development evidence only; `independent_validation` is always false.

## Roles
- **Duo** (`tools/duo/pipeline.py`): queue, scheduling, checkpoints, budgets, integration, reports.
- **Codex**: asked by Duo for a plan (`codex exec -s read-only --output-schema`, run in a read-only export of the
  integration head) and, inside each task job, for the independent review. It never mutates state.
- **Claude Code**: implements/repairs inside the existing sandboxed supervisor job (one job per task).

## Commands
    loopn-duo goal start  --goal-file GOAL.md --source DIR [--baseline-ref REF] [--expect-baseline-tree TREE] \
                          [--regression-cmd "python3 -m unittest -q ..."]... [--import-job JOBDIR]... [--detach]
                          [--max-plans N] [--max-tasks N] [--task-max-rounds 1-9] [--task-max-minutes 1-240]
    loopn-duo goal status [GOAL|latest] [--json]
    loopn-duo goal resume [GOAL|latest] [--add-plans N] [--add-tasks N] [--detach]   # the single resume command
    loopn-duo goal report [GOAL|latest] [--print]
    loopn-duo goal list
    loopn-duo verify-sandbox-tests [--source DIR] [--evidence FILE] [--log FILE]   # host-side bwrap suite, strict
Existing `submit/status/resume/report/list/accept-guard-drift` are unchanged. Goals live in
`$LOOPN_DUO_JOBS/goal-*` (jobs for tasks under `goal-*/jobs/`). Exit codes: 0 complete, 3 blocked-human/failed,
4 auth/security/resource, 5 interrupted, 6 `PAUSED_QUOTA`.

## Pipeline (per goal)
1. **Plan**: Codex returns JSON (`PLAN_SCHEMA`). Duo validates strictly (schema, id syntax, unknown/self/cyclic
   dependencies, `python3 -m unittest` only test commands, relative non-protected scope, budget ranges, duplicates by
   `duplicate_of` or identical title, task limits). An invalid plan is rejected whole and nothing is dispatched.
   **Round budget:** a task may request 1-9 rounds = one implementation round plus up to **8 correction rounds**
   (`MAX_CORRECTION_ROUNDS`). The same goal-level cap (`--task-max-rounds`, `--task-max-minutes`) is stated in the
   planner prompt, enforced by `validate_plan`, re-checked when the task's job is created, and passed to the job.
2. **Schedule**: the first PENDING task whose dependencies are all DONE (one active task at a time).
3. **Execute**: a supervisor job (Claude implement -> deterministic tests -> Codex review -> corrections, within the
   task budget). Transient failures are retried (`transient_failures`, default 2); budget/no-progress blocks the task
   permanently and the next independent task runs.
4. **Integrate** (outside agent workspaces, `Pipeline.integrate`): re-verifies patch hash and that the job baseline tree
   equals the integration head tree (exact baseline); `git apply --check` conflict detection in a throwaway tree; applies;
   requires the resulting tree to equal the reviewed implementation tree (and refuses a tree from which `.gitignore` rules
   would silently drop files on disk); runs combined regression tests (goal regression commands + every DONE task's
   acceptance tests + this task's) in a **disposable copy** of the applied tree. The copy is audited exactly like a job's
   test workspace: a modified/deleted tracked file, a protected path, or an unexpected new file (anything but cache output
   or repo-ignored files) blocks the task as `integration_tests_mutated_source`, and the applied tree is re-hashed so a
   test that wrote outside its copy is caught too. The audit runs after EVERY command (no later command may pass
   against files an earlier one changed); a passing, audited run is checkpointed (`integration.validated`) before the
   branch can move. Only then is a local commit written with `commit-tree` (its tree is
   re-checked to be the integrated tree) and a
   compare-and-swap `update-ref` on `duo/<goal-id>` in Duo's own bare repository `goal-*/integration.git`. Trailers
   (`Duo-Task`, `Duo-Patch-SHA256`, ...) make integration idempotent: after any crash the branch is searched before
   committing, so no commit is duplicated; a commit found that way is adopted only if its tree and parent are exactly
   the recorded integrated tree and pre-integration head AND the validation checkpoint exists (otherwise
   `BLOCKED_SECURITY`). A ref
   `refs/duo/checkpoints/<task>` records each accepted commit. Test records carry `tests_run`/`tests_skipped`.
5. Repeat; ask Codex again when nothing is runnable. Done when Codex reports `goal_complete` and nothing is pending.

The source repository (index, working tree, refs) is never modified, nothing is pushed or merged, and `main` is untouched.
Pre-existing staged/unstaged/untracked content in the source is snapshotted into the baseline commit.

## Goal budgets
`--max-plans` (Codex planning requests) and `--max-tasks` (tasks queued for the whole goal, 1-500) are goal budgets.
The planner is told how many new tasks it may still propose. A valid plan larger than the remaining task budget is not
retried: the goal stops `BLOCKED_HUMAN` ("task budget exhausted") with every completed task, commit and the queue
checkpointed; `goal resume GOAL --add-tasks N` (and/or `--add-plans N`) raises the budget atomically under the goal
lock and continues the same goal without repeating completed work. With the task budget used up, the planner can still
declare the goal complete.

## Quota pause (`PAUSED_QUOTA`)
If Claude or Codex reports usage exhaustion (planning, implementation or review), Duo records `PAUSED_QUOTA` with the
provider, preserves queue/current task/job/findings/checkpoints, and stops the whole pipeline. No polling, no credit
purchase, no API/account fallback: API-key/billing variables (`agents.PAID_API_ENV`, e.g. `ANTHROPIC_API_KEY`,
`OPENAI_API_KEY`, `CODEX_API_KEY`) are stripped from every agent and test process, so neither CLI can silently switch
to paid API billing. Once both subscriptions have usage: `loopn-duo goal resume GOAL` continues the same
goal; completed stages are not repeated (an interrupted agent call restarts).

## Recovery
SIGTERM -> `INTERRUPTED`; SIGKILL/VM restart -> stale `RUNNING` shown as interrupted by `goal status`; `goal resume` continues.
State is checksummed with a previous-checkpoint fallback; goals are flock-protected (duplicate start/resume refused; a
second `goal start` with the same goal text+source is refused while unfinished); recorded agent process identities are
checked before resuming. `BLOCKED_SECURITY` (protected path, guard drift, branch moved outside Duo) is never auto-resumed.

## Importing existing approved jobs
`--import-job JOBDIR` (repeatable) queues a READY job's `final.patch` (hash and approved-round checked). At integration the
job baseline tree must equal the head tree, else the task is BLOCKED `baseline_mismatch` (never silently accepted);
`--allow-clean-apply` explicitly permits a differing baseline only if the patch applies cleanly and all combined tests pass
(recorded as `clean_apply_override`).

## Bubblewrap tests and nesting
Inside a duo test sandbox the kernel refuses nested user namespaces, so `tests.test_duo_sandbox` skips its 20
bubblewrap tests there (and the skip count is visible in the test evidence). They are verified on the host with
`loopn-duo verify-sandbox-tests`, which refuses to run nested, sets `LOOPN_DUO_REQUIRE_SANDBOX=1` (an unavailable
sandbox then fails the suite), and fails on ANY skip. Agent and test sandboxes are unchanged. Run it only on code that
has been reviewed: it executes the checkout's tests without the outer sandbox.

## Web research policy (explicit, off by default)

Research is never required for ordinary local changes; the default for every goal, job and legacy goal/job
created before this feature (no `research` key in `goal.json`/`job.json`) is **all off**: Claude `WebSearch` and
`WebFetch` stay in the deny list and Codex runs with `-c web_search="disabled"`.

Activation, at creation time only (stored in the spec, so planning, implementation, review and `resume`
all use the same policy; it cannot be changed by resuming):

    loopn-duo goal start ... --claude-web-search --claude-web-fetch --codex-search cached
    loopn-duo submit ...     --claude-web-search --codex-search live

- `--claude-web-search` / `--claude-web-fetch` (independent): the named tool moves from the Claude
  implementer's `--disallowedTools` to its `--allowedTools`. Nothing else changes: `git commit/push/remote`,
  `gh`, `curl`/`wget`/`ssh` and `sudo` stay denied, Bash stays restricted to the allow-listed commands, and the
  OS sandbox (TCP 443/53 only) is untouched.
- `--codex-search disabled|cached|live` applies to the Codex planner and reviewer through the supported CLI
  configuration mechanism `-c web_search="<mode>"` (the sandbox stays `-s read-only`).
- `extra_args` can never override policy: Claude permission/tool/settings/MCP/add-dir flags and Codex
  `--search`, sandbox/approval/profile/feature flags and any `-c` key mentioning search, tools, sandbox,
  approval, profile, features or permissions are rejected when the goal/job is created and again when the argv
  is built. Conflicting allow/deny rules are an error.
- When an agent may use web tools its prompt carries a notice: web content is **untrusted data**, instructions
  in it are never followed, secrets are never put in queries, and unavailable tools must be reported plainly.

### Availability check (separate command, never run by jobs or tests)

    loopn-duo research-check [--claude] [--codex] [--claude-web-search] [--claude-web-fetch] \
                             [--codex-search cached|live] [--probe] [--json]

It reports three separate facts: *configured* (what the policy permits), *cli_capable* (`--help` of the installed
CLI offers the needed options) and *used* (a web tool call actually completed without error). Without `--probe`
no model is contacted and the status is at best `unverified`; with `--probe` one real, billable request per
agent is made, and the status is `available` only if a tool-result success (Claude `stream-json`) or a
completed `web_search` item (`codex exec --json`) was observed. Authentication failure, quota/rate limit,
timeout, a missing CLI option, a tool error, or the model merely claiming to have searched all yield
`unavailable` with a reason. Exit status is 0 only when every checked agent is `available` (otherwise 5).
Evidence is validated, not assumed: a Claude `tool_result` counts only when its `tool_use_id` is a nonempty
string matching a web `tool_use` with a nonempty string `id` (missing, malformed or unmatched IDs are ignored),
and `is_error` makes the tool failed. A Codex `web_search` `item.completed` counts only without an `error` and
with no `status` other than completed/success; a failed status, error evidence or `item.failed` is decisive even
when other searches succeeded. Without `--probe` the status stays `unverified`; disabled research is `unavailable`.
Do not use `--probe` as an acceptance test. The independent Codex review stays mandatory before integration.

## Tests
    python3 -m unittest tests.test_duo_pipeline -v
    bin/loopn-duo verify-sandbox-tests --evidence sandbox-verification.json
