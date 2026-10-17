# Loopn

Private, self-hosted engineering orchestration for an owner-operated Ubuntu machine.

## M1 — durable local core (in progress)

This branch introduces a **local data foundation**, not an agent runner or dashboard. It implements SQLite WAL and transactional events, project and policy identities, validated phase manifests, version-bound phase decisions, one active *fake* attempt globally, durable synthetic operation intents/outbox, cancellation states, restart reconciliation, and consistent SQLite snapshots.

**No Codex, GitHub API, shell command, HTTP listener, cloud service or real engineering job is invoked.** The M1 fake adapter does not provide owner authentication or an agent security boundary.

### Run all offline tests together

On Python 3.11+ from the repository root:

```bash
python3 -m unittest discover -s tests -v
```

No additional packages, tokens, sudo, network access, or model calls are required. The tests use temporary SQLite databases only. **Observed on Ubuntu (17 Oct 2026):** the initial 33 tests passed in 1.225 seconds, no failures/errors. **The expanded 40-test hardening suite has not yet been executed.** This is local-only fake-adapter evidence, not a release authorization.

See [M1 notes](docs/M1.md) for pending recovery and security gates.
