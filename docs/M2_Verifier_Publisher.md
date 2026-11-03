# M2 verifier, publisher and worker IO integration

This records the PR #13 increment. The later
[stack security review](M2_Stack_Security_Review.md) updates native cgroup,
launcher/configuration and checkout implementation status and records the
remaining authentication transport decision. Laptop acceptance is still open.

This continues the transport/source increment and architecture v0.2. Native
execution remains unconditionally unavailable. No constructor flag, JSON
report, M1 principal string or fixture result can enable it.

## Integrated product path

`EngineeringPipeline.advance()` connects a stopped/frozen candidate to
`WorkerVerification`, the durable `OwnedJobs`, `WorkerBackend`, source custody,
`Publisher`, the GitHub CI collector and the human merge wait. It performs no
agent launch or merge. It adds no public server, scheduler or M3/M4 UI.

The verifier imports the exact frozen tree, reads back the worker custody
receipt and journals it before container creation. Required controller-owned
commands run serially in separate offline jobs, with the same frozen tree and
the reviewed local image ID. A receipt is issued only when every required job
has a full container identity, observed create/start, successful exit and
closed owned cleanup. The command ordinal, job/recipe identity, source receipt,
attempt, envelope, tree, repository/worker policies and verification profile
are checked again when publishing. An agent's report or a standalone recorded
verification receipt is insufficient for a worker-bound repository profile.

Unknown dispatches, a created-but-unstarted job and restart fences require
reconciliation; a later tick never silently resumes them. A failed command
blocks later commands and publication. Running jobs return WAITING; bounded
polls do not create/start again. Once publication exists, later pipeline ticks
refresh only exact-revision CI. They recheck the candidate against the durable
publication plan, so CI cannot certify a substituted candidate. Missing,
pending, skipped, failed, incomplete, stale or unattested CI remains WAITING_CI.
The final state is AWAITING_MERGE, retaining the global slot for human control.

Original fixture-only profiles remain compatible. For a worker-bound profile,
the publisher additionally requires the exact durable independent-verifier
receipt, not only matching caller-supplied values. Publication still uses the
existing durable intents, full resource read-back and conservative unknown
outcome handling. No force push, blind retry, alternate PR or merge is added.

## Dormant native IO

`GitHubHTTP.prepare()` validates and serializes the supported blob/tree/commit,
task-branch and PR requests without reading credentials or performing I/O.
The request dispatcher now carries the correct HTTP method and JSON body for
the future enrolled writer. Writes remain gated before credentials or I/O.
Only `loopn/task-<opaque-id>` refs and the enrolled base are writable. Commit
author identity is reviewed policy, not ambient Git configuration. Body/route
schemas exclude merge, force, delete, administration, workflow dispatch and
configuration writes. The existing token supplier remains controller-local;
no token provider, credential export or native enrollment is bundled here.

`WorkerPodmanTransport` implements the separate worker's bounded CLI path,
also behind the closed gate at both native entry points. A locally reviewed
`PodmanProcessPolicy` pins `/usr/bin/podman` bytes, worker identity, private
HOME/runtime directories, fixed global flags and IO limits. Its optional
repository-policy digest invalidates prior phase authority when changed.
Unset policy documents keep their earlier identities. No laptop Podman binary
pin is invented or supplied by Work.

The transport validates private directory custody, a root-owned single-link
executable, its hash and stable metadata, then uses the checked descriptor.
It does not search PATH, invoke a shell, inherit credentials/proxy/remote-Podman
environment, accept an arbitrary command, or retry. The complete create recipe
is audited again before launch. Remote mode is explicitly false; events and
stderr are discarded. Stdout is capped at 64 KiB; CLI collection has a total
10-second budget and bounded best-effort process-group cleanup/reaping.
Blocking kernel/filesystem operations are not made interruptible by these
userspace deadlines. Killing a Podman CLI group does not prove that conmon or
container descendants stopped: ambiguous operations remain journaled UNKNOWN.

The native socket ancestry check permits the reviewed worker UID as an owner,
while rejecting unrelated owners, symlinks and group/world-writable ancestry.
Socket group/ACL provisioning is not performed. It is separate from peer UID
authentication and from the more restrictive source-custody directory walk.

## Acceptance boundary

The integrated Work fixture uses real source custody and SQLite, a recorded
Podman backend/HTTP service/checkout observer, and the actual CI collector and
evaluator. It reaches a reviewable fixture PR and exact CI readiness, then
holds for human merge. Native IO tests use real pipe descriptors with writer
threads and a recorded process object; no Podman binary or source command is
executed. Native HTTP tests prepare requests only; they request no credential.

These results do not establish owner-laptop containment or M2 exit acceptance.
The following remain explicit:

| Boundary | Current status |
| --- | --- |
| Typed worker transport, source custody, durable verifier/publisher pipeline | Implemented; Work fixtures pass; native gate closed. |
| Native Podman process IO and GitHub request serialization | Implemented and gated; real configuration/identity/credential enrollment is unverified. Podman configuration, OCI helpers and execution through the checked descriptor still need review/trial. |
| Separate OS accounts, socket ACLs and worker launcher | Not provisioned. No native listener/service is installed or started. |
| Native cgroup descendant-stop authority | Not enrolled or replaced by container absence/CLI exit. Native `OwnedJobs.cleanup()` still refuses closure/StopObservation. |
| Authenticated Codex model-client/command boundary | Open; previous scoped C04 evidence is preserved. No authenticated agent is run. |
| Native trusted checkout observer | Not supplied/enrolled. Native REST metadata alone remains unattested. |
| Supervised real task with actual PR and exact CI | Not performed; remains the M2 exit gate. |

No owner test command is requested. The remaining native containment/launcher,
authentication and checkout authority must be ready for a separately approved
consolidated trial before requesting laptop work. Existing P04/F03, scoped
C04 and r11/r12 inventory evidence is neither repeated nor promoted in scope.

Protocol references checked against official documentation:
[Podman 4.9.3 globals](https://docs.podman.io/en/v4.9.3/markdown/podman.1.html),
[GitHub Git references](https://docs.github.com/en/rest/git/refs?apiVersion=2026-03-10),
[GitHub API versions](https://docs.github.com/en/rest/about-the-rest-api/api-versions).
Repository-limited publication credential enrollment remains subject to review;
no private repository permission is a spending or workflow-execution grant.
