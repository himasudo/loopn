# M2 restricted model relay and native agent integration

Architecture v0.2 is retained. ADR 001 is approved for implementation only.
All native entry points remain behind the unchanged unconditional gate. This
increment connects dormant native code; it does not enroll an installation,
create an authentication session or claim M2 exit acceptance.

## Trust and network layout

```mermaid
flowchart TD
    C["Controller UID"] -->|"peer-authenticated Unix IPC"| W["Worker broker UID"]
    C --> P["GitHub publisher"]
    subgraph J["One owned attempt cgroup"]
        R["Trusted relay"] --> O["Exact ChatGPT model and auth hosts"]
        B["Client bridge and pinned Codex"] -->|"private Unix socket"| R
        B --> T["Shell and filesystem helpers"]
        B --> H["Isolated Code Mode host"]
    end
    W --> R
    W --> B
    W -->|"after aggregate cleanup"| V["Independent offline verifier"]
```

Only the relay has host network egress; it receives no auth directory, token or
GitHub credential in startup configuration. The Codex client has a network-none
outer namespace and a loopback-only bridge within it. Shell/filesystem helpers
and Code Mode have private mount/PID/network boundaries and cannot reach that
bridge or the mounted dedicated client auth directory. Code Mode's only parent
channel is gRPC stdio; nested tools still use Codex's ordinary permission gate.
The trusted worker owns the auth context, so its compromise remains outside the
tool-isolation guarantee. Controller/publisher credentials belong to another UID.

The relay's CONNECT/SNI/DNS/numeric-peer restrictions and compatibility limits
are specified in [ADR 001](ADR_001_Model_Egress.md). Proxy environment variables
route the trusted client but confer no isolation on an untrusted tool.

## Interfaces and policy

| Component | Contract |
| --- | --- |
| `RelayPolicy` | Exact allowed hosts, runtime/worker/implementation digests; bounded concurrency, total streams, bytes and idle time. No caller URL or upstream proxy. |
| `ClientBoundary` | Binds repository, worker process, cgroup, pinned runtime, reviewed image, generated Code Mode wrapper, auth/relay/source roots and report schema. Repositories explicitly enroll its digest. |
| `AgentPlan` | Frozen envelope/base tree, local generated recipe, prompt digest, deadline and provenance. Contains no prompt bytes in its durable document. |
| `AgentCoordinator` | Uses the existing exact GitHub blob/tree reader; admits one live prepare/start sequence under phase/policy/generation authority, then passes only a drained candidate to the existing pipeline. |
| `AgentService` / `WorkerRouter` | `loopn.agent-rpc.v1` shares existing framing, total RPC deadline and peer UID authentication with `loopn.worker.v1`. Worker recompiles its recipe from local enrolled policy. |
| `NativeAgentProcess` | Runtime/source/config/auth-metadata preflight, contained relay child, attached checked Podman process, volatile bounded JSONL and owned cleanup. Native gate precedes every effect. |
| `RelayRegistry` / `CgroupRegistry` | Same worker ledger, job plan, scope pin and deadline. Relay can close only on its own drained aggregate receipt. A socket inode or exited process is insufficient. |
| `AgentStore` | Mutable source under `jobs/agent-workspaces/attempt`; generated policy separately read-only. Immutable verifier custody under `jobs/attempt` is unchanged. No shared Git metadata. |

RPC operations are `PREPARE`, `START`, `FINISH`, `CANCEL`, `STATUS`.
PREPARE carries a bounded source packet, envelope, approved prompt and absolute
deadline. Other operations carry the opaque attempt identity only. No arbitrary
mount, executable, Podman flag, file path, route, credential or shell operation
is exposed. Request IDs and hashes are durable; PREPARE/START can dispatch once.
Lost responses never become permission to use a new ID and launch again.

Native startup has an optional private `--client-config` file in addition to
the existing worker policy. Its strict decoder binds the runtime manifest,
Codex/relay policies and private roots to the same worker/process/cgroup and
repository digests. It is not an enable flag. The root-owned entry point uses
reviewed source without loading stale bytecode. No installer or active service
is added, and the unchanged native gate returns before reading setup files.

## Lifecycle and recovery

```mermaid
stateDiagram-v2
    [*] --> PREPARING
    PREPARING --> PREPARED: source and scope custody
    PREPARED --> RUNNING: one live dispatch
    RUNNING --> CLEANING: result, expiry or cancellation
    CLEANING --> FROZEN: same-scope cleanup and valid result
    CLEANING --> CANCELLED: cleanup without publication
    CLEANING --> FAILED: cleanup but unusable result
    PREPARING --> UNKNOWN: interrupted effect
    PREPARED --> UNKNOWN: restart loses live prompt
    RUNNING --> UNKNOWN: interrupted effect
    UNKNOWN --> CLEANING: reconcile owned cleanup only
```

The worker's scope may drain in stages. A failed/incomplete cleanup remains
UNKNOWN and retains the controller task slot. A replaced scope, missing
ownership pin, old boot or uncertain socket cannot be adopted or deleted by
matching a name. Unknown prepared work is never resumed. The deadline guard
uses owned preopened kernel descriptors and remains outside the attempt group;
parent EOF, approved deadline and wall/boot-clock discontinuity kill that group.
Suspend time consumes the deadline through CLOCK_BOOTTIME; a short suspend
within the remaining budget is not promised to be an immediate stop signal.

Before source return: fence relay/launch authority, close relay control,
recursively drain the aggregate cgroup, validate cleanup against the same plan
and lease, confirm owned container removal, reap attached IO, unlink only the
recorded socket inode, then capture bounded regular source. Raw CLI output is
not stored as logs or a receipt. The last structured message is advisory and
cannot substitute for verifier exits, source or CI evidence.

On the controller, unknown prepare/start/finish results block further launch.
Cancellation can reconcile a worker that already froze or failed after valid
cleanup, including a lost final reply. Generation/phase/policy revocation
removes execution/publication authority while preserving the cleanup duty.
Independent verification rejects a candidate while its agent row is not READY.
The existing publisher and exact-CI collector still require the exact frozen
tree, complete trusted verification, current head/base/workflow/producer and
latest run attempt. The pipeline ends at the human merge wait.

## Validation and limits

The [Work verification manifest](M2_Relay_Verification.json) records the full
offline batch, source hashes and unchanged historical evidence. Coverage
includes strict CONNECT/TLS/DNS attacks, real encrypted forwarding over Unix
socket pairs, budget expiry, foreign cleanup receipts, durable single dispatch,
source/policy tampering, cancellation, generation changes, lost final replies
and the simulated agent-to-PR/CI/human-review path. All original 482 tests and
M1 behavior are preserved byte-for-byte.

The original actual Ubuntu P04/F03 and scoped C04/r6/r8/r9/runtime observations
remain credited. These new tests do not establish actual separate UID denial,
Podman/cgroup/kernel placement, nested bwrap under Ubuntu AppArmor, authenticated
Codex or Code Mode behavior, token refresh, sleep/reboot or live CI/publishing.

The [consolidated supervised procedure](M2_Ubuntu_Acceptance.md) covers those
remaining gates once the owner separately authorizes setup and execution.
There is no useful current command that enables it: reviewed image/helper/CI
pins, dedicated credentials and supervised admission are not installed or
enrolled. Do not patch out the gate, pass an enable environment variable,
reuse a historical probe or promote a recorded receipt to obtain acceptance.
No direct-network, paid API, host execution or security-policy fallback exists.
