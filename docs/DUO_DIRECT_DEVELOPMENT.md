# Duo direct development

`--execution-mode direct` selects **UNSANDBOXED / TRUSTED DEVELOPMENT** in the existing Duo
job/goal orchestrator. The default remains `sandboxed`. This profile is for the operator's
trusted development VM, running as the ordinary non-root `loopnagent` account.

## Start a direct goal

From the Duo checkout, using a clean committed source checkout and an existing goal file:

```sh
bin/loopn-duo goal start --execution-mode direct \
  --source /absolute/path/to/clean/repo --goal-file /absolute/path/to/GOAL.md \
  --regression-cmd "python3 -m unittest discover -s tests -v" --detach
bin/loopn-duo goal status latest
bin/loopn-duo goal report latest --print
```

For one task:

```sh
bin/loopn-duo submit --execution-mode direct \
  --source /absolute/path/to/clean/repo --task-file /absolute/path/to/TASK.md \
  --test-cmd "python3 -m unittest discover -s tests -v" --detach
```

CLI selection is durably recorded in both the spec (`job.json` / `goal.json`) and state, and
in the creation journal event. Detached runners reload that selection; planners and child jobs
inherit it. Resume does not accept an execution-mode override:

```sh
bin/loopn-duo goal resume GOAL_ID --detach
bin/loopn-duo resume JOB_ID --detach
```

Old receipts/specs are never migrated. In particular, an old `sandbox: false` job without an
explicit execution mode retains its historical restricted agent flags. Create a new direct job
or goal to choose this profile. A spec/state mode mismatch is refused. `--sandbox-ro`,
`--sandbox-rw` and privileged-test commands belong to the sandboxed profile; direct commands
already have the normal user's access and use ordinary `--test-cmd` / `--regression-cmd`.

## Execution and logins

Claude implementer launches directly with `--permission-mode bypassPermissions`, without Duo
allowedTools/disallowedTools lists or MCP/tool restrictions. Codex reviewer and planner launch
directly with `codex exec -s danger-full-access -c 'approval_policy="never"'`. Duo does not pass
`--ask-for-approval` to `exec`. These flags were checked with Claude Code 2.1.314 and Codex
0.163.0; see the [official Codex CLI reference](https://learn.chatgpt.com/docs/developer-commands?surface=cli).

No Duo bubblewrap wrapper, nested reviewer namespace or dedicated reviewer service is used for
direct runs. Duo does not install or change systemd, AppArmor or host security configuration.
Agents and tests share the normal user's filesystem, shell, home and network access. They use
their own already-authenticated subscription logins, including each CLI's normal refresh flow.
Duo continues stripping paid API-key/provider environment overrides so subscription quota pauses
cannot silently switch to API billing. Claude tools are unrestricted in direct mode; the
`--claude-web-*` flags can add the research notice but do not impose a tool allowlist. Codex's
built-in search feature retains the explicit `--codex-search disabled|cached|live` selection;
shell network access is unrestricted.

Launch from a normal SSH or console login as `loopnagent`, without sudo:

```sh
ssh loopnagent@VM
~/.local/bin/claude auth login
~/.local/share/loopn-codex/node_modules/.bin/codex login
```

The Codex executable need not be on PATH: Duo uses its existing configured absolute path.
Run these login commands only if the corresponding CLI is not already authenticated. Root is
refused at creation and resume. If Claude rejects bypass mode because of root/sudo detection,
Duo stops with `BLOCKED_AUTH`, records UID/EUID, the **presence** of SUDO environment markers,
and ancestor process names/UIDs (no environment values or ancestor arguments). Inspect that
diagnosis and open a fresh normal non-root login, authenticate there, then resume. Merely using
`sudo -u loopnagent` can retain sudo markers/ancestry. Duo never silently retries with acceptEdits.
No live inference is required to run the regression suite; CLI flag parsing and Codex's real
local command executor are probed without credentials or model calls.

## Automatic push and PR: explicit operator policy

The existing publisher is active for direct jobs and goals. It requires an operator-created
policy entry for the exact source/repository with **`allow_direct_development: true`**, which
defaults to false. Use `auto: true` for automatic binding, or `--publish OWNER/REPO` when `auto`
is false. `--publish` alone cannot grant direct consent. Duo never creates this policy silently.
Configure the policy and token **before starting** work you want published: an unbound job or
goal cannot acquire publishing consent retroactively.

Example policy, written by the operator to `~/.config/loopn-duo/publish-policy.json` (or the path
in `LOOPN_DUO_PUBLISH_POLICY`):

```json
{
  "schema": "loopn.duo-publish-policy.v1",
  "repositories": [
    {
      "repo": "OWNER/REPO",
      "base": "main",
      "source": "/absolute/path/to/clean/repo",
      "token_file": "/home/loopnagent/.config/loopn-duo/github-token",
      "auto": true,
      "allow_direct_development": true
    }
  ]
}
```

The one-time GitHub auth prerequisite is a **short-lived, repository-scoped fine-grained token**
for that repository, with Contents read/write and Pull requests read/write permissions (and
organization approval/SSO authorization if required), saved in `token_file`. Enter it using a
secure editor or password-manager export; never put its value in a shell command, Git remote,
Git config, source, log or receipt. Use an operator-owned directory mode 700 and token/policy
files mode 600; the token and policy must remain outside source snapshots and job directories.
An existing `gh auth login` alone does not provision this publisher's token file. Validate
configuration without sending a GitHub request:

```sh
bin/loopn-duo publish-policy
```

**Direct mode deliberately loses isolation of same-UID credentials. Agents can read or alter
the publishing token, policy, subscription credentials, and Duo state under that UID.** File
permissions and keeping the token outside the checkout prevent accidental copying and access
by other users; they do not prevent access by direct agents. Policy digests and verification
checks detect drift, but cannot defend against a malicious process with the operator's UID.
This is neither credential-isolated execution nor security certification.

Consent (including policy digest, execution mode and direct opt-in) is bound at creation and
rechecked on every publication attempt, including recovery of an already-open PR. Publication
still requires a clean committed baseline, matching original source commit/tree, passing
supervisor tests, actual independently approved review JSON/hash for the exact final tree,
and a matching remote base. Goals recheck each child's review/test evidence before publishing
the integrated tree. Same-model implementer/reviewer claims, malformed approvals, failed tests
and `--allow-no-tests` cannot authorize publication. Scripted test agents require the separate
`allow_scripted_agents` test policy opt-in; normal Claude/Codex jobs do not.
Custom agent executables also require that test opt-in; a `kind: codex` label alone cannot
make a script count as an independent model reviewer.

The publisher creates a non-force branch push and one PR; it never merges. Transport failures
retain durable recovery state. Retry with `bin/loopn-duo publish JOB_ID` or
`bin/loopn-duo goal resume GOAL_ID`; branch/PR creation is reconciled with remote state to avoid
duplicates. Policy changes require new work under that policy. Remote-base drift requires
fresh validation/review. Goal child jobs do not publish individual PRs; the goal publishes the
combined, exactly integrated chain. Publication cannot combine with baseline-ref overrides,
imported jobs or clean-apply overrides.

## Verification and limits

Multiple rounds, separate Claude/Codex workspaces and review, pinned baselines/patches/trees,
protected paths, journals, deterministic regression tests, cancellation and quota/crash resume
remain active. The supervisor still rejects review-tree mutation and false approvals. Direct
logs, Markdown/JSON reports and PR notes carry **UNSANDBOXED / TRUSTED DEVELOPMENT**. All results
remain development evidence: `independent_validation` stays false until separate VM acceptance.

Each child is launched in an owned process group with durable identity, PDEATHSIG and cleanup;
resume refuses a recorded live group. As already documented for host execution, descendants
that deliberately leave the session/group can escape this tracking. Direct mode adds no
cgroup, service or namespace boundary. Reviewers/planners have command capability but must
preserve the source; orchestration checks are detection, not an access restriction.

Run the focused and full suites on the development VM, with skips and failures visible:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest -v tests.test_duo_direct
LOOPN_DUO_REQUIRE_SANDBOX=1 PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
```

The direct tests use disposable repositories and fake GitHub transport for automatic PR
creation/recovery. The installed Codex probe executes shell/file/network operations via its
direct permission profile with an empty temporary HOME/CODEX_HOME, without credentials,
external network or model inference. Existing sandboxed security suites remain unchanged.

The existing `RealCodexSelftest.test_selftest_runs_codex_read_only_sandbox_outside_duo_bwrap`
reviewer-service regression fails on this VM with `PermissionError: [Errno 1] Operation not
permitted` at socket creation. The identical failure was reproduced from checkpoint `e36e092`
in a disposable checkout. It is retained and reported, with no service or host-policy changes;
direct runs do not use that service. Installed-service acceptance still requires separate
operator provisioning and is not claimed for this change.

Development verification on 2026-10-31: the focused direct/readiness/publication/execution run
passed 102 tests (exit 0). The full run with sandbox availability required ran 551 tests:
549 passed, the above existing service test failed, and installed-service acceptance was
skipped because operator provisioning was not requested (exit 1; no errors). No live GitHub
push/PR or independent validation-VM acceptance was performed.

## Monitoring over HTTP

`loopn-duo serve --jobs-root DIR` (default `127.0.0.1:8765`) serves read-only JSON status for jobs and goals,
including direct ones. It performs no lifecycle or publishing action and does not expose the execution
environment or credentials. See `docs/DUO_STATUS_API.md`.
