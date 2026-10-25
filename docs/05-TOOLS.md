# Loopn tools reference

Last updated: 2026-10-25. Type: tools reference. Related: [HLD](03-HLD.md), [LLD](04-LLD.md), [decisions](06-DECISIONS.md).

Purpose: for every tool Loopn uses or plans to use, say what role it plays, where it connects, what usage Loopn depends on, and where the official documentation is.

Verified flag:
- ✔ The page was fetched on 2026-10-25 and the "key usage" column reflects what it said.
- ○ The link is the canonical documentation address but the page was not fetched. Treat the usage notes as expectations to confirm when the tool is first used.

Re-check a ✔ row when you upgrade the tool. CLI flags change.

## 1. How the tools fit together

```mermaid
flowchart TB
    subgraph HOST["Host (laptop or server)"]
        PY["Python 3.11+ control plane"]
        DB[("SQLite, or Postgres in M8")]
        BW["bubblewrap"]
        CG["cgroup v2"]
        subgraph SB["Sandbox"]
            CX["Codex CLI"]
            CC["Claude Code CLI"]
        end
        GIT["git"]
        TS["Tailscale Serve"]
    end
    GH["GitHub REST API, Git remote, Actions CI"]
    PROV["Model providers"]
    OBS["OpenTelemetry collector, Prometheus, Grafana"]
    PY --> DB
    PY --> GIT
    PY -->|"launch"| BW
    BW --> SB
    PY -->|"limits"| CG
    CG -.-> SB
    CX --> PROV
    CC --> PROV
    PY -->|"push, PR, checks"| GH
    PY -.->|"export"| OBS
    TS -->|"proxy to localhost"| PY
```

Reading it: Python is the control plane. It uses SQLite for state, git for trees and commits, bubblewrap to start the agent CLIs, and cgroups to limit them. Only the CLIs talk to the model providers. Only Python talks to GitHub. Observability tools receive exports. Tailscale Serve exposes the UI to the owner's devices.

## 2. Agent CLIs

| Tool | Role | Used where | Connection | Key usage Loopn depends on | Official docs | Verified |
| --- | --- | --- | --- | --- | --- | --- |
| Claude Code (`claude`) | Agent adapter `claude_cli` | LLD 4 | Launched in the sandbox, JSON stream read from stdout | `-p` runs non-interactively. `--output-format stream-json` gives a parseable stream. `--max-turns` and `--allowedTools` bound the run. `--bare` skips auto-discovery of hooks, MCP and settings but does not use the saved subscription login. Without `--bare`, project hooks and MCP configuration load, which is why LLD 4.4 pins or strips them | [Run Claude Code programmatically](https://code.claude.com/docs/en/headless) | ✔ |
| Claude Code, terms | Constraint on adapter use | SPEC OQ-1, SEC-10 | None | Review what is allowed for programmatic use of a plan login. Loopn runs the unmodified CLI under the owner's own login and stores no tokens | [Legal and compliance](https://code.claude.com/docs/en/legal-and-compliance), [Support article on plan usage](https://support.claude.com/en/articles/15036540) | ✔ (summary of findings in SPEC OQ-1) |
| Codex CLI (`codex`) | Agent adapter `codex_cli` | LLD 4 | Launched in the sandbox, `--json` events from stdout | `codex exec` runs one prompt non-interactively. Sandbox and approval options exist on the CLI. The page gives guidance for authenticating unattended runs | [Non-interactive mode](https://developers.openai.com/codex/noninteractive) (also at [learn.chatgpt.com](https://learn.chatgpt.com/docs/non-interactive-mode)), [CLI features](https://developers.openai.com/codex/cli/features.md) | ✔ |
| Codex error output | Needed for error mapping | LLD 4.3, spike S2 | n/a | Not found in the pages read. Spike S2 captures real output | n/a | Open |
| Claude Code sandboxing | Credential deny controls for adapter logins | LLD 4.5 | `sandbox.credentials` file and environment variable deny entries. Covers shell commands only. Warnings on nested user namespaces | [Sandboxing](https://code.claude.com/docs/en/sandboxing) | ✔ (first 100000 characters) |
| Codex permissions | Deny-read rules for paths and globs | LLD 4.5 | `deny` access level for paths and glob patterns. Auth file and environment filtering not covered on this page | [Permissions](https://developers.openai.com/codex/permissions) (redirects to learn.chatgpt.com/docs/permissions) | ✔ |

## 3. Isolation

| Tool | Role | Used where | Key usage | Official docs | Verified |
| --- | --- | --- | --- | --- | --- |
| bubblewrap (`bwrap`) | Unprivileged namespaces and mount view for the agent and the test run | LLD 5.2 | Creates new namespaces without root when the kernel allows unprivileged user namespaces. Options: `--unshare-all`, `--die-with-parent`, `--new-session`, `--bind`, `--ro-bind`, `--proc`, `--dev`, `--clearenv`, `--setenv`. Kernel policy on Ubuntu may restrict user namespaces (spike S4) | [README](https://github.com/containers/bubblewrap) | ✔ (README via CDN mirror) |
| cgroup v2 | Memory, process and CPU limits; limit-hit counters | LLD 5.3, 8.4 | Files `memory.max`, `pids.max`, `cpu.max`, `cgroup.procs`, `memory.events` (`oom_kill`), `pids.events`, and pressure files. A user needs a delegated subtree to create child cgroups | [Control Group v2](https://docs.kernel.org/admin-guide/cgroup-v2.html) | ✔ |
| Linux namespaces | Underlying mechanism | LLD 5 | Background for the bubblewrap options | [namespaces(7)](https://man7.org/linux/man-pages/man7/namespaces.7.html) | ○ |
| systemd (user units) | Optional: run the control plane as a service | HLD 13 | Delegation of cgroup subtrees to user services | [systemd.resource-control](https://www.freedesktop.org/software/systemd/man/latest/systemd.resource-control.html) | ○ |

## 4. Storage

| Tool | Role | Used where | Key usage | Official docs | Verified |
| --- | --- | --- | --- | --- | --- |
| SQLite | Default store, M1 onward | LLD 2, 3 | Single writer. `PRAGMA journal_mode=WAL`, `synchronous=FULL`. `BEGIN IMMEDIATE` for write transactions. Online backup API for consistent snapshots | [Backup API](https://www.sqlite.org/backup.html), [WAL](https://www.sqlite.org/wal.html) | ✔ backup (WAL read through a mirror of the same text; canonical link not fetched) |
| Python `sqlite3` | Access from Python | store | `isolation_level=None` with explicit `BEGIN IMMEDIATE`, as in M1 | [sqlite3](https://docs.python.org/3/library/sqlite3.html) | ○ |
| PostgreSQL | Store for M8 | LLD 8.3 | `SELECT ... FOR UPDATE SKIP LOCKED` to claim rows without blocking on rows other workers hold. Advisory locks for leader election are a candidate (not verified) | [SELECT: The Locking Clause](https://www.postgresql.org/docs/current/sql-select.html), [Advisory locks](https://www.postgresql.org/docs/current/explicit-locking.html#ADVISORY-LOCKS) | ✔ SELECT. ○ advisory locks |
| psycopg | Postgres driver (M8) | store/postgres | Not selected yet | [psycopg 3 docs](https://www.psycopg.org/psycopg3/docs/) | ○ |

## 5. GitHub

| Tool | Role | Used where | Key usage | Official docs | Verified |
| --- | --- | --- | --- | --- | --- |
| Git | Trees, commits, branches; commit built from plumbing | LLD 6, 7.1 | `git write-tree`, `git commit-tree`, `git push`, `git rev-parse <commit>^{tree}` | [Git reference](https://git-scm.com/docs) | ○ |
| REST: check runs | CI state for the exact head SHA | LLD 7.3, 7.4 | List check runs for a ref; each has `status`, `conclusion`, `app`. Pagination applies | [Checks: runs](https://docs.github.com/en/rest/checks/runs) | ✔ |
| REST: pull requests | Open PR, read `merged`, `merge_commit_sha` | LLD 7.3, 7.5 | `POST /repos/{owner}/{repo}/pulls`, `GET .../pulls/{number}` | [Pulls](https://docs.github.com/en/rest/pulls/pulls) | ✔ |
| Status checks behaviour | Skipped required job counts as success | LLD 7.4, T-19 | A required job that is skipped reports "Success" and does not block merging | [About status checks](https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/collaborating-on-repositories-with-code-quality-features/about-status-checks), [Troubleshooting required status checks](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/troubleshooting-required-status-checks) | ✔ |
| Personal access tokens | Publishing credential candidate | Spike S5 | The page lists calling the Checks API as unsupported for fine-grained tokens. A GitHub App or a classic token may be needed | [Managing your personal access tokens](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens) | ✔ |
| GitHub Actions | CI that produces the check runs | LLD 7.4 | Required check names listed in project policy | [Actions](https://docs.github.com/en/actions) | ○ |
| Branch protection | Owner-side guard: required checks, no direct push | SEC-08 | Configured by the owner in repository settings | [Protected branches](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches) | ○ |
| `gh` CLI | Owner and development convenience only; Loopn does not shell out to it | n/a | n/a | [gh manual](https://cli.github.com/manual/) | ○ |

## 6. Observability

| Tool | Role | Used where | Key usage | Official docs | Verified |
| --- | --- | --- | --- | --- | --- |
| OpenTelemetry Python SDK and OTLP exporters | Traces and metrics export (M7) | LLD 10.2 | OTLP exporters over gRPC or HTTP. Endpoint is configuration | [Python exporters](https://opentelemetry.io/docs/languages/python/exporters/) | ✔ |
| OpenTelemetry Collector | Receives OTLP and forwards | M7 demo | Optional component in the compose profile | [Collector](https://opentelemetry.io/docs/collector/) | ○ |
| `prometheus_client` | `/metrics` endpoint (M7) | LLD 10.2 | Custom collector that reads the journal at scrape time | [client_python](https://github.com/prometheus/client_python) | ✔ (README via mirrors) |
| Prometheus | Scrapes and stores metrics | M7 demo | Scrape config pointing at the local endpoint | [Prometheus docs](https://prometheus.io/docs/introduction/overview/) | ○ |
| Grafana | Dashboards | M7 demo | Provisioned datasource and a dashboard JSON | [Grafana docs](https://grafana.com/docs/grafana/latest/) | ○ |

## 7. Access and UI

| Tool | Role | Used where | Key usage | Official docs | Verified |
| --- | --- | --- | --- | --- | --- |
| Tailscale Serve | Expose the localhost UI to the tailnet only | HLD 13, T-11 | Serve proxies to a local port. Requests carry identity headers that the backend can read when it only listens on localhost | [Tailscale Serve](https://tailscale.com/kb/1312/serve) | ✔ |
| Python standard library | `tomllib` (config), `sqlite3`, `hashlib`, `json`, `subprocess`, `fcntl` | throughout | `tomllib` is read-only, which fits config | [tomllib](https://docs.python.org/3/library/tomllib.html) | ○ |
| Web framework | UI and API (M9) | LLD 1 | Not selected. Decide in M9 and record in the decision log | n/a | Open |
| Secret scanner | Diff scan for credentials (LLD 6 step 4) | verify/scan | Not selected. Candidates are an established open-source scanner or a small built-in pattern set. Decide in M2 | n/a | Open |

## 8. Development and CI tooling

| Tool | Role | Official docs | Verified |
| --- | --- | --- | --- |
| pytest | Test runner | [pytest docs](https://docs.pytest.org/) | ○ |
| Docker Compose | Demo topology C only. Not used to run agents | [Compose](https://docs.docker.com/compose/) | ○ |
| Mermaid | Diagrams in these docs, rendered by GitHub | [Mermaid syntax](https://mermaid.js.org/intro/) | ○ |

## 9. Deliberately not used

| Tool | Reason | Decision |
| --- | --- | --- |
| Vector databases, RAG frameworks | The agent CLIs read the repository directly. No retrieval problem has been observed | [ADR-0006](06-DECISIONS.md) |
| MCP server exposing Loopn | Gives agents a channel to the control plane, which breaks the trust boundary | [ADR-0006](06-DECISIONS.md) |
| Container engine daemon | A daemon socket must never be reachable from the agent | [ADR-0005](06-DECISIONS.md) |
| Agent frameworks (LangGraph and similar) | The agent loop belongs to the CLIs | [ADR-0001](06-DECISIONS.md), [ADR-0002](06-DECISIONS.md) |
