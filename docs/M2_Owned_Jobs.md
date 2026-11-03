# Owned offline-container lifecycle

This increment implements durable job orchestration inside the approved M2
architecture. No laptop command is requested. It is not native worker
enrollment: the built-in transport and NativeCodexAdapter remain disabled.

## Implemented application code

OwnedJobs uses the existing exclusive Controller/EngineeringJournal connection.
New m2_jobs and m2_job_operations tables hold the immutable plan, opaque job
identity, full container identity, original deadline and dispatched operations.
A unique partial index permits only one unclosed job globally. The existing
task slot remains occupied until normal task/PR completion; job cleanup does
not mark a task successful, release dependencies or approve a merge.

prepare binds the admitted envelope, repository policy, frozen candidate tree,
verification command ordinal, local image ID and OfflineJobPolicy. The policy
digest covers resource/path values and all fixed Podman argument templates.
The optional RepositoryProfile.job_policy_digest is absent when unset, so
existing policy documents/identities are unchanged. Adopting another policy or
recipe invalidates an earlier phase grant. Stored plans are decoded strictly
and rehashed before backend access; changed recipes require reconciliation
with the previous reviewed implementation, not silent adoption on upgrade.

No job can skip an earlier required command or proceed after a failed or
unexecuted one. Only a recorded START dispatch can contribute an exit result;
untracked external execution does not become a successful verification. A new
running observation clears stale exit-code data. This component does not yet
issue a verification receipt or attest mounted source bytes.

## External operations and recovery

Each mutation commits its operation record and dispatch state before calling
the backend. Backend calls occur outside SQLite transactions. Rollback before
dispatch prevents the call. A crash/error/interruption after dispatch leaves
an unknown outcome, and create/start cannot be submitted again for that job.

| Situation | Implemented behavior |
| --- | --- |
| Replayed preparation | Return the matching immutable job; reject a changed plan. |
| Lost create, matching container found | Bind the full ID only after exact job name, job/plan/envelope labels and local image ID match a recorded create dispatch. Do not start it during reconciliation. |
| Lost create, name absent | Retain UNKNOWN: the dispatched create may become observable later. Do not create another job or release its slot. |
| Lost start | Inspect the recorded full ID. Never resubmit START, even if the container still appears created. |
| Stop/remove retry | Freshly inspect ownership, then target only the full recorded ID. No force, prune, all, replace, prefix-ID or name-based cleanup fallback. |
| Known ID absent after cleanup | Record container absence separately from native descendant-stop proof. A reused name is not adopted or removed. |
| Name/labels/image/ID conflict | Hold CONFLICT and the job slot; never signal/remove the conflicting resource. |
| Backend error/malformed or oversized JSON | Retain unknown observation. A command error is not absence or an unsafe-host verdict. |
| Controller restart | Fence old dispatches and mark unclosed old-generation jobs for reconciliation. Observation/owned cleanup remain possible; start and automatic grant renewal do not. |
| Cancellation | Keep the task slot until all owned jobs are closed and publication outcomes reconciled. A never-dispatched plan can be abandoned only in its live generation. |
| Expiry, clock rollback or sleep-like time jump | Block new create/start and report stop_required without resetting the original attempt budget. |

Jobs that remain ambiguous deliberately hold scheduling. Clearing an unknown
create or discarding an old restored plan needs additional trusted recovery
evidence; an empty name lookup is insufficient. No automatic discard/resubmit
button or backup-replay shortcut is added.

## Podman protocol

PodmanBackend implements structured command construction and bounded response
admission for create, exists, inspect, start, kill and remove. Existence uses
the documented separate success/absence/error exit statuses; inspect consumes
one JSON-array entry with full IDs. Only fixed identity/state/exit fields are
retained. Raw inspect environment, host paths, network fields and messages do
not enter events or status responses. Private plan paths/argv remain inside
the existing private controller database, not user-facing events.

The proposed plan is specifically an offline verification-oriented job:

- An explicit local image ID with pull=never; this is Podman's Image field,
  not a claim that an OCI registry manifest digest is interchangeable.
- No network; private PID/cgroup/UTS namespaces, no shared IPC, fixed nonroot
  container UID and keep-id mapping, dropped capabilities and no-new-privileges.
- A read-only root and one read-only detached source mount at /source; writable
  scratch is bounded tmpfs at /work and /tmp. Image volumes, image healthchecks,
  automatic restarts, raw container logging and ambient proxy/default environment
  inheritance are suppressed in the plan.
- Explicit CPU, memory/swap, PID, file-descriptor/core and container timeout
  requests. Controller deadline checks remain separate from conmon's timeout.
- An absolute reviewed executable overriding the image entrypoint, with literal
  argv from the verification profile. No shell wrapper or agent-selected flags.

These are compiled policy requests, not proof that the target kernel/runtime
enforces them. A container UID mapping is not a separate host identity. Rootless
resource enforcement and all runtime/configuration behavior still require the
final enrolled worker, not another M0 inventory. The broker must materialize
and verify the exact source tree under its private job root before creating a
container; this module does not claim the mounted bytes have been checked.

The 64 KiB response check is a parser admission bound. The eventual native
transport must enforce bounded acquisition/timeouts while reading, use the
reviewed worker identity/context and avoid ambient client/OCI-hook configuration.
It must not accumulate an unbounded response before invoking this parser.

## Native boundary and remaining work

NativePodmanTransport contains no subprocess/socket implementation and always
refuses. PodmanBackend also gates native calls before a transport request.
Changing a simulation marker cannot enable the built-in native transport.
Injected recorded transports are trusted test code, not a containment boundary
against arbitrary Python executing inside the controller.

Only a simulated admitted attempt with a recorded transport can currently close
cleanup and return a simulated StopObservation. An absent container or exited
leader is not enrolled native cgroup-empty evidence. The native job slot must
remain held until the separately reviewed worker supplies that proof. No report,
flag or constructor parameter grants it here.

The next implementation work is the separate worker-identity/IPC transport,
source materialization and actual cgroup observation, followed by verifier/
publisher integration. Authenticated Codex/model-client isolation remains a
separate unresolved boundary. No agent, container, model session, service,
software installation or target-machine configuration was started in Work.
Completed P04/F03 and C04/r6/r8/r9/r11/r12 evidence remains credited within scope.

## Verification

The full offline Work batch passes 383 tests, including all 338 previous cases
and the unchanged 40 M1 tests. Forty-five new tests use real SQLite transactions,
close/reopen recovery and frozen source files with a recorded Podman protocol.
They model accepted effects, delayed creates, response loss and dispatch/crash
boundaries; they do not run Podman, a container, Codex or repository commands.
One initial batch exposed a new fixture using project creation instead of the
existing change_policy API; the fixture was corrected without changing M1.

Source-bound details are in M2_Owned_Job_Verification.json. The laptop probe and
completed owner metadata are unchanged. No new script or laptop test is requested.

Primary Podman references, pinned to 4.9.3:

- [Create and explicit policy options](https://docs.podman.io/en/v4.9.3/markdown/podman-create.1.html)
- [Container existence exit statuses](https://docs.podman.io/en/v4.9.3/markdown/podman-container-exists.1.html)
- [Container inspection JSON and identity fields](https://docs.podman.io/en/v4.9.3/markdown/podman-container-inspect.1.html)
- [Kill](https://docs.podman.io/en/v4.9.3/markdown/podman-kill.1.html)
- [Remove](https://docs.podman.io/en/v4.9.3/markdown/podman-rm.1.html)
