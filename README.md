# Loopn

Loopn runs approved tasks for a GitHub repository through a coding agent, checks the result itself, and opens a pull request tied to the exact commit it verified. The owner approves tasks and merges pull requests.

It does not trust the agent. The agent gets a copy of the code and nothing else: no Git history it can rewrite, no GitHub token, no say in whether its work passed.

## How one task runs

```
approve -> claim -> workspace -> agent -> verify -> publish -> CI on the pushed SHA -> owner merges
```

| Stage | What Loopn does |
| --- | --- |
| Approve | The owner approves the exact hash of a task manifest. A changed manifest or policy invalidates the approval. |
| Claim | One attempt per repository, held by a lease with a fence number. A dead controller's lease expires, the next one takes over with a higher fence, and the old fence can no longer write. |
| Workspace | A plain export of the base commit. No `.git` directory. |
| Agent | An adapter runs the agent in the workspace. Only the mock adapter exists so far. |
| Verify | Loopn builds a tree from the files (ignoring any `.git` the agent created), diffs it against the base, and refuses changes outside the task's scope, changes to protected paths, symlinks, oversized files and likely secrets. Tests run on a fresh export with the command from project policy. |
| Publish | Loopn creates the commit itself, pushes one branch and opens one pull request. It refuses any tree without a passing verdict for that exact base, tree, test command and policy. |
| CI | Only check runs on the pushed commit count. A skipped required check is a failure. |
| Merge | The owner merges on GitHub. Loopn records the merge and releases dependent tasks. |

Every stage change is one SQLite transaction. After a kill, the attempt resumes from the recorded stage. The commit is deterministic and the remote is inspected before anything is sent, so a retry never creates a second branch or pull request.

## Status

Works today, covered by tests that run in CI:

- Approval to merged pull request against a local Git remote and a fake GitHub server
- Dependent tasks starting from the merged result of the task before them
- Refusal of failing tests, edited or deleted tests, CI configuration changes, out-of-scope files, secrets, symlinks
- Recovery from a lost GitHub response, from a controller that died mid-run, and from a real `SIGKILL` between push and pull request creation

Not built yet:

- Real agent adapters (Claude Code, Codex) and the bubblewrap sandbox they run in. Until then `PlainRunner` runs test commands with a clean environment and a timeout; it is not a security boundary.
- Routing between adapters, repair attempts that receive the failure output, status page, optional auto-merge, planner

## Run the tests

Python 3.11 or newer and Git. No other dependencies.

```bash
python3 -m unittest discover -s tests -v
```

## Try it with the mock agent

```bash
python3 -m loopn.cli --config loopn.toml project add
python3 -m loopn.cli --config loopn.toml propose manifest.json   # prints the phase id and manifest hash
python3 -m loopn.cli --config loopn.toml approve <phase> <hash>
python3 -m loopn.cli --config loopn.toml run
python3 -m loopn.cli --config loopn.toml status
```

`loopn.toml`:

```toml
[project]
name = "Calc"
repository = "owner/calc"

[policy]
remote = "/path/or/url/of/the/repository.git"
base = "main"
test_command = ["python3", "-m", "unittest", "discover", "-s", "tests", "-q"]
protected = [".github/**", "tests/**"]
required_checks = ["tests"]

[adapter]
kind = "mock"
script = "mock.json"
```

## Layout

| File | Purpose |
| --- | --- |
| `loopn/store.py` | SQLite state: approvals, leases and fences, stages, operations, verdicts |
| `loopn/pipeline.py` | The stages and restart recovery |
| `loopn/gitio.py` | Git plumbing in a repository only Loopn writes to |
| `loopn/verify.py` | Change-set checks and the test run |
| `loopn/publish.py` | Deterministic commit, push, pull request |
| `loopn/github.py`, `loopn/ci.py` | REST client and check evaluation |
| `loopn/adapters/` | Adapter result type and the mock adapter |
| `loopn/fakegithub.py` | Fake GitHub server used by the tests |
