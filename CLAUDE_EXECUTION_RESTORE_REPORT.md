# Claude/Codex execution restoration — CANDIDATE, VM acceptance pending

Date: 2026-10-30. HEAD unchanged (`d7fed9e`). No commits, pushes, PRs, merges,
sudo, credential reads by the operator session, or VM operations were performed.

## Root causes fixed

1. **Mandatory root-owned runtime image** (`/opt/loopn-duo/runtime-v1`) could not be
   provisioned without sudo, so every sandboxed launch was refused.
   → `sandbox.runtime_mounts()`: the operator image is still used (strictly validated) when
   present. Otherwise a curated host view: `/usr` read-only, merged-usr symlinks, an
   explicit `/etc` allowlist (no `/etc` wholesale, no `ssl/private`), and agent CLIs
   bound individually at `/opt/duo/...`. All on a tmpfs root that is `--remount-ro /` after
   all mounts. Every source must be system-owned and not group/world writable. Allowlisted
   `/etc` dirs are scanned for special files. CLI installs must be owned by root or the
   operator, contain no specials or escaping links, and not overlap `~/.claude`/`~/.codex`.
   Host `/`, `$HOME`, `~/.local`, `/opt`, `/var`, `/srv`, `/mnt` are never mounted.
2. **All sandboxed reviewers refused** (incl. scripted `command` reviewers used by every
   `SandboxedJobs` acceptance test). → New `readonly_reviewer` role: workspace and schema
   read-only, only the agent output dir writable, private home/tmp/run, and network off
   for scripted reviewers. The generic `reviewer` role and the Claude-as-reviewer path
   are still refused, and their tests are unchanged.
3. **Codex reviewer had no credential contract.** → `codex_auth_document()` forwards
   `id_token`/`access_token`/`account_id` with `refresh_token: ""`. API-key mode is
   refused. Lifetime comes from the access token's `exp`. `CODEX_GATE` runs after
   NETGATE, reads the bounded stdin frame and refuses any nonempty refresh token. It
   writes `auth.json` once (O_EXCL/O_NOFOLLOW/0600) to `/run/duo-codex` on the
   sandbox tmpfs, then execs the static musl Codex binary (no Node shim). The Codex
   reviewer alone omits `--disable-userns`, so Codex's bundled bwrap can apply its own
   `-s read-only` command sandbox.
4. **`DUO_MOCK_PLAN` no longer reached scripted agents.** → Passed only for `command`
   agents, only together with complete agent metadata, only as a canonical absolute path,
   and never alongside a credential handoff.
5. **Host-side Claude refresh removed**, which broke the unchanged
   `ClaudeTokenHandling` acceptance tests. → Restored the original bounded, tool-less,
   MCP-less refresh in an empty private directory. `ensure_codex_token` shortens or stops
   with B_AUTH (no automatic Codex refresh).
6. Env validation in `wrap` moved after the credential-free probe so denial evidence
   is preserved (caller values still never enter the probe or errors).

## Files changed this pass
`tools/duo/sandbox.py`, `tools/duo/agents.py`, `tools/duo/supervisor.py`,
`tools/duo/readiness.py` (adds `readonly_reviewer`), `tests/test_duo_agent_execution.py`,
`tests/test_duo_release_hardening.py`. Publishing sources untouched; hashes match
`PRIOR_REPAIR_MANIFEST.json`. `validation/operator/controller.py` untouched.

Test edits (disclosed): two prior-pass tests assumed "runtime always missing".
`test_missing_runtime_refuses_...` became `test_unsafe_runtime_refuses_...`, which
checks the same no-home/probe/credential assertions under three unsafe conditions.
`test_claude_supervisor_blocks_before_credentials_or_process` now injects an unsafe
runtime. All of its assertions are unchanged. No test in `tests/test_duo_sandbox.py`
was modified.

## Tests (offline, `PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest ...`)
| Modules | Result |
|---|---|
| agent_execution, readiness, release_hardening | 45 pass, 0 fail, 0 skip |
| supervisor, hardening, research | 169 pass, 0 fail, 0 skip (previous: 2 fail, 1 skip) |
| github_transport, publisher, pipeline | 195 pass, 0 fail, 0 skip |
| `git diff --check` | clean |

The supervisor CLI end-to-end test ran a real sandboxed job locally: real bwrap
implementer, tests with no network, and the reviewer in `readonly_reviewer`, reaching
READY_FOR_HUMAN_REVIEW. The previously skipped `OfflineIsolation` test now runs.
Logs were not captured to files: this session's permissions deny shell redirection.

## Not verified / blockers
* **VM acceptance not run:** SSH to the test VM is denied by this session's permission
  mode. `tests/test_duo_sandbox.py` was not run locally (it writes canaries into the real
  home; VM-only per instructions).
* Not executed: the real Claude binary in the view, Codex inside our bwrap (nested
  userns under AppArmor, and whether Codex accepts an empty refresh token), and
  live-token smoke tests. Real-install validation by `runtime_mounts('claude'|'codex')`
  was also not run (ad-hoc python denied).
* Known acceptance conflict: `test_claude_agents_get_only_the_access_token` expects the
  token in `wrap(env=...)` and a custom `/bin/false` binary. Both are now refused by
  design, because the argv-leak fix keeps the token out of `env`. It skips on
  credential-free hosts (the VM).
* Accepted risks: access tokens are visible to the CLI and its tool processes. UDP is not
  restricted by Landlock. `/usr` is checked at top level only, not walked.

## Next action
On the test VM, in a disposable clone of this tree:
`LOOPN_DUO_REQUIRE_SANDBOX=1 PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest tests.test_duo_sandbox -v`,
then the full offline suite. Require zero unexpected skips.
