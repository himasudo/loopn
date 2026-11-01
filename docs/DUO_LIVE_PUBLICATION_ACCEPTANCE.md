# Duo live publication acceptance: exact-revision PR and idempotent recovery

This document tells an operator how to check that Duo publishes exactly the
reviewed revision to GitHub as one branch and one pull request, and that
re-running publication is safe. It never merges.

**How to read it.** Section 1 is the only section that reports observations.
It lists what was run and seen while writing this document. Everything from
section 2 on is an **instruction**: a procedure for the operator to run and
then record the results of. Instructions are not results. No live GitHub run
has been performed for this document.

## 1. Observed results (offline, at authoring time)

| Item | Observation |
| --- | --- |
| Command | `python3 -m unittest tests.test_duo_publication tests.test_duo_publisher tests.test_duo_github_transport` |
| Result | `Ran 138 tests ... OK` |
| Transport used | In-memory/fake transports and fixtures. This is not live GitHub. |
| Live GitHub, real token, real repository | **Not observed.** |
| Branch pushed, PR opened, recovery run against GitHub | **Not observed.** |

Offline passing tests show the code paths behave as designed against a fake
transport. They are not evidence that live publication works. Sections 2-7
are how to collect that evidence.

## 2. What the code is designed to guarantee (from `tools/duo/publication.py` and `publisher.py`)

These are design claims taken from reading the code. Verify each live in the
procedure below.

- **Authority is the operator policy file only.** The default is
  `~/.config/loopn-duo/publish-policy.json`, or `$LOOPN_DUO_PUBLISH_POLICY`.
  It must be owner-only, with no symlinks and no replaceable parent
  directories. The token file must be mode `0600`-style (no group/other bits).
  Any `merge` key in the policy is rejected.
- **Binding at creation.** The job/goal records the policy sha256 and the clean
  committed source HEAD. At publish time the policy bytes must be unchanged.
- **Exact tree.** Publication requires passing tests plus independent approval,
  both recorded for the same tree. The candidate commit is built by applying
  the accepted diff onto the freshly fetched remote base. If the resulting tree
  differs from the reviewed tree, `MissingEvidence` is raised (`NEEDS_HUMAN`)
  rather than publishing.
- **Authorization is narrow.** It covers exactly (repo, base, branch,
  candidate commit), with push and PR allowed and merge disabled.
- **Branch name is deterministic:** `duo/<kind>/<title-slug>-<first 12 chars of tree>`.
- **Recovery is idempotent.** State is stored in `<job>/publish/state.json`
  with phases `prepared`, `pushed` and `pr_open`. A retry of an unfinished
  publication (phase `prepared` or `pushed`) re-reads remote state. An
  existing branch at the candidate commit is reused. An existing matching PR
  is reused. A remote branch at a different commit, or a PR that does not
  match, is a `ConflictError`, and nothing is overwritten. Duplicate PRs are
  a `ConflictError`.
- **Fast path after success.** When the stored phase is `pr_open` and the
  tree is unchanged, `publish` only looks up the PR by head branch and
  recorded candidate SHA (`_find_pr` in `tools/duo/publication.py`). If it
  matches, it returns `PR_OPEN` without reading the remote branch. Branch
  tampering after completion is therefore not guaranteed to be detected by
  Duo. Verify the remote branch independently on every retry.

## 3. Prerequisites (instructions)

1. A disposable or test GitHub repository you own, with a base branch such as
   `main`. Do not use a production repository for first acceptance.
2. A fine-scoped token for that repository only. It needs contents-write and
   pull-requests-write. Store it in an owner-only file, mode `0600`. Never
   paste the token into logs, commands or this document.
3. A policy file outside every path the job or agents can reach (not inside the
   source checkout or the jobs root):

   ```json
   {"schema": "loopn.duo-publish-policy.v1",
    "repositories": [{"repo": "OWNER/NAME", "base": "main",
                      "source": "/abs/clean/checkout",
                      "token_file": "/abs/owner-only-token", "auto": false}]}
   ```

4. A clean committed checkout at `source`: `git status --porcelain` must be
   empty. The remote base must match that checkout's content lineage.
5. Validate the policy. This prints no secrets:
   `bin/loopn-duo publish-policy [--policy PATH]`.
   Record the printed sha256 and the `token file ok` line.

## 4. Verify exact-revision publication (instructions)

1. Create and complete a job with `--publish OWNER/NAME` against the source.
   It must reach `READY` with real (non-scripted) implementer and reviewer
   agents, unless the policy sets `allow_scripted_agents`. Scripted agents are
   acceptable only for a fixture drill, and the result must be labelled as such.
2. Record the reviewed tree: in the job state, `rounds[-1].implement.tree`.
   It must equal `rounds[-1].tests.tree` and `rounds[-1].review.reviewed_tree`.
3. Check the publication outcome: `bin/loopn-duo publish JOB` prints a JSON
   record. Expected: `status: PR_OPEN` and exit code `0`. Record `branch`,
   `candidate`, `tree`, `base_sha` and `pr_number`.
   (`REFUSED` exits `4`. `RETRYABLE` and `NEEDS_HUMAN` exit `7`.)
4. Verify on GitHub, independently of Duo's own output, for example with
   `gh api repos/OWNER/NAME/...`:
   - The branch `duo/<kind>/<slug>-<tree[:12]>` exists and its head SHA equals
     `candidate`.
   - `git rev-parse <candidate>^{tree}` on the fetched branch equals the
     reviewed tree. The expected exception is when the remote base moved. In
     that case Duo refuses, and nothing was pushed.
   - The candidate's parent equals `base_sha`.
   - Exactly one open PR exists for that head branch, with base `main`, head
     SHA equal to `candidate`, and a head repo equal to the base repo.
   - The PR is not merged and auto-merge is not enabled. The commit message
     and PR body carry no tokens and no AI attribution lines.
5. Check the event log for `publication_authorized`. It should show `merge:
   false`, with the repo, base, branch and commit that match step 4.

## 5. Verify idempotent recovery (instructions)

Run each scenario and record the observed outcome. In every scenario the final
GitHub state must be exactly one branch and one PR, and the PR number and
candidate SHA must be unchanged.

| Scenario | How to induce | Expected |
| --- | --- | --- |
| Re-run after success | `bin/loopn-duo publish JOB` again | `PR_OPEN`, same `pr_number`, no new branch or PR. |
| Crash before push | Interrupt after `state.json` shows `prepared` (for example, kill during the push) | Re-run pushes the same candidate and opens one PR. |
| Push succeeded, PR missing | Delete or never create the PR with the branch left intact (use a throwaway repo), then re-run | Re-run finds the branch at `candidate` and creates one PR. |
| Transport failure | Use a revoked or wrong token, or block the network | `RETRYABLE` (blocked: auth/quota/transport). Fix the cause and re-run to `PR_OPEN`. State is kept. |
| Branch tampered before completion | With phase `prepared` or `pushed` (publication not yet `PR_OPEN`), push a different commit to the Duo branch name, then re-run | `NEEDS_HUMAN` (`ConflictError`). The branch is not force-overwritten. Restore it and re-run. |
| Branch tampered after `PR_OPEN` | Move the branch after success, then re-run | Not guaranteed to be detected. If the PR still reports the recorded head SHA, the fast path returns `PR_OPEN` without reading the branch. Check the branch independently (section 4, step 4). Record a missed detection as an implementation limitation, not as a pass. |
| PR closed unmerged | Close the PR, then re-run | Closed PRs are ignored by the matching logic. Record what happens. Do not assume a new PR is wanted. |
| Base moved | Push a new commit to the base before first push | Candidate is rebuilt on the new base. If the base moves after publication began, expect `StaleBaseline` (`RETRYABLE`). |
| Policy edited | Change one byte of the policy file, then re-run | `REFUSED`: policy changed since creation. Do not edit the policy to "fix" this. Recreate the job. |

For goals, recovery is `goal resume` (see `DUO_PIPELINE.md`), not `publish`.

## 6. Safety checks that must hold (instructions)

- No merge occurred: the PR state is open, and the policy has no `merge` key.
- The token appears in no log, state file, event, PR body or commit message.
  Search `state.json`, the event log and the report for the token's prefix.
- Policy and token file were not modified. Compare `sha256sum` before and
  after.
- Direct development mode has no same-UID credential isolation. A direct-mode
  acceptance proves function only and must not be reported as a security boundary.

## 7. Evidence record template (operator fills in)

Report results using this layout, and label each row as `observed` only if you
ran it live:

```
repo / base / base_sha:
policy sha256:
job id / mode (sandboxed|direct) / agents (real|scripted):
reviewed tree == candidate tree:      yes/no
branch, candidate sha, pr_number:
remote branch head == candidate:      yes/no  (command + output)
open PRs for head branch:             N       (expected 1)
merged / auto-merge:                  no/no
recovery scenarios run + result:      per table in section 5
unrun scenarios:                      list them explicitly
```

Anything not run must be listed as not run. Do not infer live results from the
offline tests in section 1.
