# Duo status HTTP API (read-only)

A standard-library HTTP service over the read-only status adapter (`tools/duo/status_api.py`). It reports
`duo-*` jobs and `goal-*` goals from the jobs root. It never writes, repairs, locks, resumes, publishes or
serves files.

## Start

```
bin/loopn-duo serve [--jobs-root DIR] [--host 127.0.0.1] [--port 8765]
```

- `--jobs-root` follows the other commands: the flag, else `$LOOPN_DUO_JOBS`, else `~/loopn-development/duo-jobs`.
- Default host `127.0.0.1` (loopback only). Default port `8765`. `--port 0` picks an ephemeral port; the real
  one is printed on the first line: `serving read-only status on http://127.0.0.1:PORT/ (jobs root ...)`.
- SIGINT/SIGTERM stop the server cleanly (exit 0). A bind failure exits 1; a bad port exits 2.

```
curl -s http://127.0.0.1:8765/jobs
curl -s http://127.0.0.1:8765/jobs/duo-20260101T000000Z-aaaa
curl -s http://127.0.0.1:8765/goals
curl -s http://127.0.0.1:8765/goals/goal-20260101T000000Z-bbbb
curl -sI http://127.0.0.1:8765/goals        # HEAD
```

## Responses

Every response is `application/json; charset=utf-8` with `Cache-Control: no-store`. Success is
`{"ok": true, "data": ...}`; failure is `{"ok": false, "error": {"code", "message", "record_outcome"?}}`.
Messages are fixed strings; paths, raw record text and exception text are never included.

- `GET /jobs/{id}` → `data`: `kind`, `id`, `status`, `stop_reason_kind`, `created_at`, `updated_at`,
  `active_seconds`, `rounds_recorded`, `round_outcomes`, `max_rounds`, `max_minutes`, `next_round`, `next_step`.
- `GET /goals/{id}` → `data`: `kind`, `id`, `status`, `checkpoint` (`current` or `previous`), `stop_reason_kind`,
  `created_at`, `updated_at`, `tasks_total`, `tasks_by_status`, `plans_recorded`, `max_plans`, `max_tasks`,
  `planner_says_complete`, `resumes`, `pauses`, `publication_status`.
- `GET /jobs`, `GET /goals` → `data`: `kind` (`job_list`/`goal_list`), `count`, `truncated` (more than 1000
  entries), `entries`: one per directory, each `{"id", "outcome": "ok", "record": {...}}` or
  `{"id", "outcome": "<corruption outcome>"}`. A corrupt entry never fails the list.

Fields are an allowlist; absent or out-of-range values are `null`. Prompts, specs, errors and free text are never emitted.

## Status codes

| Status | Meaning |
| --- | --- |
| 200 | OK (also HEAD) |
| 400 | `invalid_route` (malformed or traversal path) or `invalid_identifier` (id is not `duo-…`/`goal-…`) |
| 404 | `not_found` (no such record) or `route_not_found` |
| 405 | `method_not_allowed`, with `Allow: GET, HEAD` |
| 500 | `corrupt_record`; `record_outcome` is one of `missing_record`, `unsafe_record`, `record_too_large`, `invalid_encoding`, `malformed_json`, `invalid_shape`, `checksum_mismatch`, `unreadable` |
| 503 | `root_unavailable` (list requested but the jobs root cannot be read) |

## Corruption behavior

A damaged record yields a controlled error for that id (or an entry marker in a list); the server keeps
running. Goal checkpoints are checksum-verified; if `state.json` is invalid but `state.prev.json` is valid, that
one is served with `"checkpoint": "previous"`. It is only read, never restored. Symlinks are never followed,
only regular files up to 4 MiB are read.

## Methods and routes

- `GET` and `HEAD` only. `HEAD` returns the headers (status, `Content-Length`) of the equivalent GET and no body.
- Every other method (POST, PUT, DELETE, PATCH, OPTIONS, TRACE, ...) gets 405 without reading the body and
  without calling any Duo lifecycle or publishing code.
- Paths must be exactly `/jobs`, `/jobs/{id}`, `/goals` or `/goals/{id}`. Any `%` (so encoded separators and
  dots), backslash, `//`, `.`/`..` segment, trailing slash, non-ASCII/control character or target over 512
  bytes is rejected with 400. Query strings are ignored. No route maps to a file.

## Exposure and limits

- The API is unauthenticated and has no TLS. Binding to a non-loopback `--host` (e.g. `0.0.0.0`) exposes job
  and goal status to every reachable client and prints a warning. Prefer loopback plus an authenticated
  reverse proxy or SSH tunnel.
- Status only: no submit, resume, publish or any other action; no logs, reports, diffs or file contents.
- Reads are per request with no cache, so values can lag a running job's last checkpoint. Request handling is
  threaded with a 10 s socket timeout; the service writes no access log.

## Verification

`tests/test_duo_status_security.py` drives the real HTTP server against realistic records (checksum-valid
goals, fallback checkpoints, secrets in unexposed specs, prompts, errors and nested publication data). It
asserts that no sentinel or external file content reaches a response body, header or stdout/stderr, that
record bytes, modes, mtimes and directory entries are identical after repeated GET/HEAD, malformed and
mutation requests, and that no lifecycle, publication, recovery or subprocess function is called. An
unexpected error while projecting one list entry is reported as that entry's `unreadable` outcome and never
fails the list; socket-level handler errors are swallowed instead of printing tracebacks.
