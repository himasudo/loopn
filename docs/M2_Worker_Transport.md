# M2 worker transport and source custody

This increment continues PR #11 and approved architecture v0.2. Native
execution, socket connection/serving and agent admission remain disabled by
`require_native_execution()`. Nothing starts a listener, creates an account,
changes permissions on the laptop, installs software or enrolls credentials.

## Implemented

`WorkerBinding` pins distinct non-root controller/worker UIDs and a pathname
Unix socket. Its digest is an optional repository-policy field: changes
invalidate prior phase authority; existing unenrolled profile hashes retain
their previous values. Native entry points check the process identity and
authenticate the connected peer with Linux `SO_PEERCRED`. Endpoint type/owner
checks supplement peer authentication. The future launcher must establish the
socket parent/group ACLs without exposing it or controller data to jobs.

Framing uses a four-byte length, strict JSON, a 12 MiB cap and one 30-second
deadline per exchange. One request uses one connection. There is no TCP,
HTTP, shell/argv RPC, ambient credential lookup or automatic retry. Requests
contain an opaque operation/job identity, frozen plan, original deadline,
optional exact container identity and source bytes only for HANDOFF. Replies
contain fixed observations, source receipts and hashes, never raw inspection,
process errors, environment variables or CLI logs.

The worker independently matches commands, local image ID, resource recipe,
runtime, source tree and repository/worker policy against local trusted
profiles. The controller remains the phase-approval authority; the worker
does not interpret an M1 principal string or a client report as authentication.
The worker ledger records dispatch before effects, deduplicates identical
requests, rejects a second create/start under another operation identity and
keeps interrupted mutations UNKNOWN. Fresh inspection can recover an exact
owned container without launching it. Generation fences are reread for each
request. Cleanup remains available after expiry, cancellation or source
tampering, using a freshly inspected full container ID.

`SourceStore` reconstructs bounded UTF-8 source packets, Git blob/tree IDs,
modes and manifests. It accepts no host source path or archive. No shared Git
metadata, symlink, hardlink, special file, credential candidate, traversal or
overwrite is allowed. All destination ancestry is checked through no-follow
directory descriptors; the root must already be worker-owned and private.
Files become 0400/0500 and directories 0500. Every byte is reread before the
durable receipt and again before create/start. Completed identical imports
can be observed again. Partial imports remain private and block reuse; they
require deliberate reconciliation, not recursive deletion of uncertain paths.

`OwnedJobs` now forwards its existing durable operation IDs and original
deadlines to `WorkerBackend`. Recorded Podman users retain their prior API
behavior. Worker transport cannot accept a caller-supplied Podman recipe or
promote a simulated receipt to native evidence.

## Evidence and remaining limits

Work tests perform real filesystem imports, SQLite recovery and local
socket-pair framing/peer-credential reads. Container effects and IPC service
dispatch are explicitly recorded fixtures. The socket-pair peers share the
Work UID; this does not prove different laptop identities, socket ACLs,
container containment, cgroup emptiness, authentication isolation or network
denial. A receipt proves observed source custody at that point, not future
kernel mounts or resistance to a compromised worker UID.

Native serving/connection are deliberately gated before I/O. No daemon
launcher, OS account setup or native descendant-stop enrollment is supplied.
The separate authenticated model-client boundary remains open. Native
verification and publication must not use these fixture results as enrollment.
P04/F03 and the earlier scoped C04 results retain their original credited
scope; no new laptop test is requested by this increment.

Protocol basis: [Linux Unix sockets and SO_PEERCRED](https://manpages.ubuntu.com/manpages/noble/man7/unix.7.html),
[Python directory-descriptor operations](https://docs.python.org/3.11/library/os.html),
and the existing [Podman 4.9.3 recipe](M2_Owned_Jobs.md). Directory permissions
are custody precautions; actual job containment still requires the approved
separate identity, mounts, namespaces and cgroups.
