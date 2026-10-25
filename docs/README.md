# Loopn documentation

Last updated: 2026-10-25.

Loopn is a self-hosted control plane that runs coding-agent CLIs (Codex CLI, Claude Code) on tasks you approve, verifies the result itself, opens pull requests, and recovers safely from crashes, expired logins and exhausted quotas.

## Reading order

| Order | File | Read it to learn |
| --- | --- | --- |
| 1 | [00-PLAN.md](00-PLAN.md) | What exists now, the milestones M0 to M9, spikes, demo plan |
| 2 | [03-HLD.md](03-HLD.md) | The architecture: components, diagrams, one task end to end |
| 3 | [05-TOOLS.md](05-TOOLS.md) | Every tool used, how it connects, official links |
| 4 | [01-SPEC.md](01-SPEC.md) | Requirements with IDs and acceptance criteria |
| 5 | [02-THREAT-MODEL.md](02-THREAT-MODEL.md) | Trust zones, threats, mitigations |
| 6 | [04-LLD.md](04-LLD.md) | Modules, tables, state transitions, algorithms, config |
| 7 | [06-DECISIONS.md](06-DECISIONS.md) | Why each major choice was made |
| 8 | [07-M1.5-REVIEW.md](07-M1.5-REVIEW.md) | Review of the open PR chain #2 to #18: facts, keep or drop per PR, migration to M2 |
| Reference | [M1.md](M1.md) | Notes on the implemented milestone M1 |

If you read only two files, read the HLD and the tools reference.

## Status words

| Word | Meaning |
| --- | --- |
| Implemented | In `main` and covered by tests |
| Open PR | In an unmerged pull request, not reviewed for these docs |
| Designed | Specified here, no code |
| Spike | Open question needing a time-boxed experiment |

Verified flags in the tools reference: ✔ page fetched on 2026-10-25, ○ canonical link not fetched.

## Update rule

A change that alters behaviour updates its doc section in the same change ([ADR-0010](06-DECISIONS.md)). Each task adds a note of at most five lines to LLD section 19. Real choices go into the decision log.

## Known gaps (2026-10-25)

- Open PRs #2 to #18 were reviewed from their descriptions, test runs and a line-by-line read of the portable core, publisher, CI, journal, Podman protocol and cgroup modules; the worker, relay, supervisor, installer and probe modules were read at purpose level only ([07-M1.5-REVIEW.md](07-M1.5-REVIEW.md) section 12). Their tests were not run on the target Ubuntu.
- Open spikes: egress design (S1), CLI error output including the Codex taxonomy (S2), observable quota (S3), unprivileged user namespaces on the target Ubuntu (S4), GitHub credentials for check runs and for merging (S5), current provider terms (S6), CLI credential-deny controls inside the sandbox (S7).
- The GitHub merge endpoint's parameters and required token permissions were not read (OQ-9). Check-run listing and PR creation permissions were confirmed on 2026-10-25.
- Data handling of cheap and free endpoints (OQ-7) and which open PRs are reused (OQ-8, M1.5) are open.
- Rows marked ○ in the tools reference link to pages that were not fetched.
- All Mermaid diagrams were parsed and rendered with the Mermaid CLI on 2026-10-25.
