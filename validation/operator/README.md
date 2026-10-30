# Operator controller candidate — NOT READY

`controller.py` is an offline plan/pin/preflight candidate, not an acceptance
runner. It never executes candidate code or performs privileged operations.
`--execute` always refuses. A valid plan exits 2 and says NOT_READY. Inventory
assertions and hashes are review inputs, not independent observations or proof.
Do not adopt from this output. Review/copy the controller into operator-owned
immutable storage outside candidate write access before trusting it.

Example interface (operator preparation only):

```
python3 validation/operator/controller.py --source /verified/source --inventory /operator/inventory.json
```

Inventory requires lowercase SHA256 digests named `independent_review_digest`,
`vm_image_digest`, `kernel_digest`, `runtime_digest`, `policy_digest`,
`controller_digest`, `test_oracle_digest`; empty lists `nics`, `host_shares`,
`forwarded_sockets`, `guest_agents`; and literal true `credential_free` and
`hypervisor_network_disabled_before_candidate`. Digests must be verified by the
future trusted backend, not merely compared with candidate-supplied strings.
Pin Python/bwrap bytes, ownership, modes, file capabilities, CLI versions,
LSM/seccomp/sysctl/namespace/cgroup policy and test-oracle contents in those
operator manifests. Keep baseline commit/tree pins from the parent design.
The source manifest includes every entry, including bytecode, symlinks and modes.
Use an immutable staged source; external logging must not write into that tree.
The current scanner does not provide race-free FD traversal: staging and an
independent no-mutation check are mandatory before a trusted backend can use it.

Proposed independently reviewed topology and sequence:

1. The hypervisor starts a disposable credential-free KVM guest with **zero
   virtual NICs**, no virtiofs/9p/shared folders, serial or guest-agent host command
   services, forwarded Unix sockets, SSH/GPG agents, host credentials, metadata,
   passthrough devices or secondary NICs. Boot and logging channels must be
   narrowly reviewed. Disable networking before loading/executing candidate code;
   do not rely on candidate guest inspection or a firewall alone. The operator
   independently inspects domain XML, device inventory and actual VM process FDs.
2. Use this VM as the outer boundary. Do not stack outer `unshare --net` by
   default. A reviewed trusted setup initializes guest lo and proves IPv4/IPv6
   local bind/connect works and all external TCP/UDP fails. Each inner tests
   namespace must independently block all network. Never remove its unshare-net
   assertion to fix nested bwrap. Agent Landlock only limits TCP connect ports
   443/53: UDP is unrestricted; provider APIs require those ports in production,
   but zero guest NICs prevent external APIs during offline acceptance.
3. Operator root setup handles only fixed trusted executables, mounts, identity,
   policy and a root-owned bounded cgroup/watchdog. Never execute/import candidate
   Python as root. Drop groups/caps, use nonzero real/effective/saved IDs and NNP.
   Independently review any restricted VM AppArmor profile and child transitions;
   no generic unconfined profile or host-wide AppArmor/sysctl weakening.
4. A future independent backend must verify all pins immediately before entry,
   probe from actual nonroot worker and nested contexts, execute every listed
   negative gate, and stream bounded stdout/stderr and exact credential-free argv,
   counts, exit/signal and policy/identity evidence to external operator-owned
   append-only logs. Candidate writable reports are not trusted test oracles.
   Reject lost/truncated logs, missing tests, unexpected skips (allowed: zero),
   any failure, timeout, mutation or topology mismatch. Check controller death,
   worker SIGKILL, double-fork/setsid and cgroup.kill -> populated=0 independently.
5. Run the unchanged supervisor/CLI, sandbox, snapshot/tree identity, adoption,
   GitHub fake transport/publisher tests, then full discovery. Use independent
   unchanged test copies and strict sandbox env. Synthetic credentials only.
   The old access-token test must still execute; this fail-closed patch cannot
   pass successful Claude launch acceptance until secure transport is implemented.
6. Recheck source/runtime/policy/topology hashes, cgroup emptiness and external
   evidence. Independent review alone can approve an acceptance backend. A
   readiness READY or a controller plan never grants release/adoption approval.

Missing backend, verified runtime image/policy, independent tests/canaries,
external log collector and cgroup watchdog are explicit release blockers.
No controller execution shortcut is supplied. No full acceptance was run here.
