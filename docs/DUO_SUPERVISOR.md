# Claude Code + Codex duo development supervisor

Development-guest tooling. Extends the existing one-shot Codex runner idea (`~/dev_agent.py`,
`autonomous-supervisor-v1/v2`, which are untouched) into a bounded two-agent loop. Output is
**development evidence only**; `independent_validation` is always `false`.

Explicit trusted VM execution is available via `submit --execution-mode direct`; see
[Duo direct development](DUO_DIRECT_DEVELOPMENT.md) for unrestricted agent invocation,
non-root launch, resume semantics and automatic push/PR policy consent. The default is `sandboxed`.

## Commands

    bin/loopn-duo submit --task-file TASK.md --test-cmd "python3 -m unittest -q tests.test_x" [--detach]
    bin/loopn-duo status [JOB|latest] [--json]
    bin/loopn-duo resume [JOB|latest] [--add-rounds N --add-minutes M] [--detach]
    bin/loopn-duo report [JOB|latest] [--print]
    bin/loopn-duo list

Jobs live in `$LOOPN_DUO_JOBS` (default `~/loopn-development/duo-jobs/<job-id>/`). Defaults: 3 rounds,
45 active minutes (20 per implement step, 10 per review step, 600 s per test command), 1 retry per
agent call. `--source` defaults to this working copy and is only ever read.
Exit codes: 0 ready for human review, 1 usage, 3 budget/no-progress/failed, 4 blocked, 5 interrupted.

## Flow per round

1. **IMPLEMENT** – `claude -p` (Sonnet 5.5, `--permission-mode acceptEdits`, explicit allow/deny
   tool lists, no MCP, no session persistence) edits a private git snapshot (`impl/`) of the source
   (staged, unstaged and untracked content included). Round >1 receives the test failures and
   Codex findings, framed as untrusted data, and must fix justified ones / reject others with reasons.
2. **TEST** – the supervisor builds a *fresh* tree (`test/round-NN`, no `.git`) from the hash-checked
   `baseline.tar` + `changes.patch`, checks its git tree id equals the implementation tree, runs the
   configured commands there, then compares every file with a filesystem manifest taken at build time.
   Modified/deleted/replaced files, protected paths and unexpected new files fail verification
   (cache dirs, `*.pyc`, repo-ignored files and `--allow-generated` globs are tolerated and recorded).
3. **REVIEW** – a *separate* pristine tree (`review/round-NN`, rebuilt for every attempt) is given to
   `codex exec -s read-only --ephemeral --output-schema`; it is re-verified (manifest + tree id) after
   the review. The verdict must pass strict schema validation (no coercion). Claude's self-report is
   *not* shown to round-1 reviewers.
4. **DECIDE** – READY only if supervisor tests pass AND verdict is `approve` with no blocker/major
   finding. Otherwise next round, until the budget ends. An identical patch in consecutive failing
   rounds stops with `NO_PROGRESS`.

## Statuses

`READY_FOR_HUMAN_REVIEW`, `BUDGET_EXHAUSTED`, `NO_PROGRESS`, `FAILED` (agent failed after retries or
review output invalid), `BLOCKED_AUTH`, `BLOCKED_RESOURCE` (usage limit, low disk),
`BLOCKED_SECURITY` (protected path edited, escaping symlink, oversized patch, or a guarded external
location changed), `INTERRUPTED` (SIGTERM/SIGINT; a SIGKILLed job shows as stale `RUNNING`).
All but READY/SECURITY/NO_PROGRESS are resumable (SECURITY caused by protected-location drift only via `accept-guard-drift`); resume continues at the first incomplete step
(finished steps are never redone; an interrupted implement step is rolled back to its start commit).

## OS sandbox (default; `tools/duo/sandbox.py`)

The implementer (Claude Code) and every test command run under bubblewrap + Landlock. The kernel enforces:

- **Filesystem:** the root filesystem is read-only. Only the workspace and a per-attempt output dir are
  writable. `$HOME` is a job-private directory, so the real home is invisible: Loopn source, runs,
  supervisor v1/v2, autopilot worktree, `~/.codex`, and `~/.claude` settings, hooks, projects and memory.
  `/opt/loopn-autopilot-v2` and `/var/lib/loopn-dev-a` are masked. The private home is rebuilt for every
  launch, so nothing persists between attempts or rounds and the supervisor never acts on agent-planted
  files there. `~/.claude.json` is a minimal private copy. No credential **file** is visible. Claude gets
  only its short-lived **access token** via `CLAUDE_CODE_OAUTH_TOKEN`. The refresh token never enters the
  sandbox, so the agent cannot rotate or revoke the operator's stored login.
- **Host sockets:** `/run` is an empty tmpfs, with only `/run/systemd/resolve` re-exposed for DNS. The
  system D-Bus, snapd and journald sockets are therefore unreachable. No abstract-namespace listeners existed
  at audit time; the implementer shares the host network namespace, so abstract sockets created later
  would be reachable (Landlock abstract-socket scoping needs kernel 6.12+).
- **Privilege:** `no_new_privs` is set and all capabilities are dropped, so `sudo`/setuid cannot elevate
  whatever the sudoers policy says.
- **Processes:** private PID namespace plus `--die-with-parent`. Every process in the sandbox, including
  ones that `setsid`/double-fork, is killed when the sandbox leader exits or the supervisor dies.
- **Network:** the implementer is limited to outgoing TCP 443/53 (Landlock; UDP DNS unaffected). Tests have
  no network at all (`--unshare-net`).
- **Environment:** cleared and rebuilt from an allowlist.

The supervisor never runs git through the agent-owned `impl/.git`. It uses `impl.git` (outside the
workspace, invisible in the sandbox), with no global/system git config, so agent-planted filters, hooks or
fsmonitor commands are never executed by the supervisor.

The sandboxed Codex reviewer uses the read-only reviewer wrapper and credential handoff, or the
operator-provisioned dedicated reviewer service when configured. Its nested Codex sandbox can be
blocked by the host AppArmor/namespace stack; these remain sandboxed-profile prerequisites and
diagnostics. Direct mode uses neither path and makes no credential-isolation claim.

**Loopn test compatibility (measured):** 23 non-duo Loopn test modules were run unsandboxed and inside the
test sandbox. 19 behave identically; several of those fail to import or fail unsandboxed as well, which
pre-dates this work. 4 differ:
- `test_engineering` (1 error): GitStore refuses because root-owned `/usr/bin/git` appears as uid 65534 in
  the user namespace.
- `test_runtime` (8): needs Loopn's own namespace sandbox, which cannot start under `no_new_privs`.
- `test_dev_scope_a_rehearsal` and `test_scope_a_recovery` (1 extra failure / skip each): privileged.

Run such suites as `--privileged-test-cmd` with `--authorize-privileged`.

The implementer also runs in a user namespace. When Claude runs those suites itself, it sees the same
ownership failures, and it must not "fix" them. A Landlock-only, ownership-faithful test sandbox was
prototyped and **withdrawn** after independent review (round 8). Without namespaces it could not stop a
test from killing its monitor, changing file metadata (chmod/utime/xattr), using UDP, or reading /run via
`/var/run`.

Grants (recorded in the report): `--sandbox-ro PATH` (e.g. a hidden test fixture) and `--sandbox-rw PATH`.
`--privileged-test-cmd CMD --authorize-privileged REASON` runs a command OUTSIDE the sandbox (sudo
available) on agent-written code; that is equivalent to giving that code root, and it is flagged in the
report. If bwrap or Landlock is unavailable, job creation and every segment start fail closed
(`BLOCKED_SECURITY`/`sandbox_unavailable`).

Claude token handling: the sandbox holds only the access token and so cannot refresh it. If it would
expire during an implementer attempt, the attempt is shortened to fit. Otherwise the supervisor waits for
expiry (within the job budget) and refreshes outside the sandbox. That refresh is a fixed, tool-less
request run under normal process ownership. The access token itself (valid up to about 8 h) is readable
by the agent and could be exfiltrated over HTTPS during that window.

## Safety properties and limits

- The baseline is pinned by commit id and by the hash of `baseline.tar` kept outside the implementer's
  workspace; the implementer-writable `duo-baseline` tag is never trusted.
- Protected-location fingerprints are SHA-256 content hashes (git internals included, `.git/index`
  excluded and covered via `git ls-files -s`), fail closed on anything unreadable, unsupported
  or oversized and on instability observed during hashing (two full content traversals must agree),
  and are **never rebaselined automatically**. This is not an atomic snapshot: a mutation after an
  entry's last observation, or a swap-and-restore around both observations, is not seen by that check.
  Checks run only after the agent/test process group was drained, so this residual window is usable
  only by a process outside the tracked group (see the containment limit). After drift the job is
  `BLOCKED_SECURITY`; the explicit recovery is `loopn-duo accept-guard-drift JOB` (shows the drift and a
  token) then `--confirm TOKEN --reason "..."`, which is recorded and flagged in the report.
- Every agent/test process is the leader of its own session with PDEATHSIG; its identity (boot id, pid,
  start time) is made durable before it is released; its process group is drained and proven empty on
  every exit path; `resume` refuses while a prior agent group is alive (see limits below).
- `--protect GLOB` is ADDED to the mandatory protection list (AGENTS.md, `.git` metadata, `.gitmodules`,
  `.gitattributes`, evidence/receipt paths); it can never replace or remove it. Gitlink entries are rejected.
- The source repo, `~/loopn-development/{source,runs,autonomous-supervisor-v1,-v2}` and
  `~/loopn-autopilot-v2` are fingerprinted (read-only) before and after each agent step.
- Protected patch paths: `AGENTS.md`, `dev-evidence/*`, `DEV_SCOPE_A_*` reports, etc. (`--protect`).
- No `--dangerously-*` flags, no sudo, no network, no commit/push; the patch is never applied.
- **Limit (containment):** with the OS sandbox, setsid/double-fork escapes die with the PID namespace. Without it
  (`sandbox=False`, tests only), process-group tracking applies. The reviewer runs outside the OS sandbox, under
  Codex's own sandbox, and is tracked by process group only.
- **Limit:** Claude permission rules and Codex's read-only sandbox are guard rails, not isolation;
  both run as `loopnagent`. Guards detect rather than prevent out-of-workspace writes.
- Auth is checked up front (`claude auth status`, `codex login status`) without printing identities.

## Web research policy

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

See DUO_PIPELINE.md ("Web research policy") for the `research-check` availability diagnostic.

## Tests

    python3 -m unittest tests.test_duo_supervisor -v

Uses `tests/fixtures/duo_mock_agent.py`, a scriptable stand-in for both agents.
