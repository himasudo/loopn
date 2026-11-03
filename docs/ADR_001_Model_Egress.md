# ADR 001: enforce the native model network boundary

Status: **approved for implementation by the owner, 18 October 2026**. This refines architecture v0.2's
execution/network contract; it does not replace the Python/SQLite/rootless
worker architecture. No relay, network namespace, authentication session,
service or new execution authority has been started or enabled.

## Approved decision

Implement **a credentialless, per-attempt local HTTPS relay**, reachable through
a private Unix socket, for the native Codex model client. The client container
has no ordinary network route. A small trusted bridge exposes the relay on
loopback inside that container only. Untrusted commands have their own private
network namespace and cannot read/open the bridge socket or authentication
paths. The host never exposes a TCP port for this feature.

The relay is selected to supply model-routing enforcement.
A profile's `outer_network_digest` is only a binding. The existing scoped C04
observations establish pieces of the inner sandbox; they do not establish this
composed model/command/host boundary. Wiring a real worker login into a client
with unrestricted host/LAN routing would add an unreviewed assumption.

| Alternative | Consequence | Recommendation |
| --- | --- | --- |
| Restricted Unix-socket relay; client network disabled | Adds a trusted routing component and image prerequisite. Denies ordinary client routes to host/LAN/tailnet/metadata destinations; commands must separately be unable to reach the relay. No firewall change or host TCP listener. | Approved for implementation; native admission stays closed. |
| Direct rootless client networking; inner Codex sandbox isolates commands | Fewer components. The trusted client can reach destinations beyond ChatGPT, including network destinations visible through its rootless stack. Command safety depends more heavily on every tool path observing inner policy. Prior standalone checks do not establish the final composition. | Keep as an unaccepted alternative; do not silently choose it to unblock execution. |
| Host firewall or privileged network setup | Requires elevated host-network policy changes and additional recovery surface. | Excluded from automatic setup under the accepted constraints. |

The decision is about the additional trusted routing component. Dedicated
worker identity, read-denial of authentication, independent verification and
human merge control remain required with either viable transport. Approval of
this ADR authorizes implementing its transport, not a login, installation,
authenticated trial, unattended task or merge.

## Concrete implementation contract

- **Custody:** relay code and route policy are controller-reviewed, outside
  candidate mounts. Bind their digests, worker identity, runtime/client image,
  attempt and lifetime to the execution profile. No report or model output can
  change routes. Socket ancestry, ownership and peer UID are checked.
- **Host endpoint:** one private Unix socket for one attempt. No host TCP
  listener, public URL, Tailscale Serve/Funnel change, Podman socket or access
  to the controller API/database. Relay holds no GitHub, SSH, Codex or API key.
- **Routing:** HTTPS CONNECT only, literal reviewed ChatGPT model/auth hosts,
  port 443 only. Verify the necessary hosts against the pinned CLI before
  freezing policy. No wildcard suffix matching, arbitrary URL fetch, cleartext
  HTTP, proxy chaining or destination selected by repository text. Unsupported
  new endpoints fail closed and need reviewed policy; no paid API fallback.
- **Resolution:** resolve only reviewed hostnames; reject private, loopback,
  link-local, metadata, multicast, reserved and mapped/private-address aliases
  for every candidate address. Connect to the checked numeric address, not a
  second hostname lookup. Use bounded resolution/dialing; keep TLS end to end
  in Codex with normal certificate validation. Do not log CONNECT payloads,
  tokens, request headers, URLs or device addresses.
- **Client bridge:** trusted helper supplied by the reviewed client image,
  loopback inside the network-disabled outer client only, Unix socket outside
  `/workspace`. Nested commands cannot access that socket, helper control
  channel, `/client`, runtime/policy/output paths or the client network
  namespace. Proxy variables are client-only and are removed from command
  inheritance. No automatic binary download or package installation.
- **Authentication:** new interactive ChatGPT login in the dedicated worker
  context, separately authorized. Only the client mounts that private auth
  context; token refresh may write there. Commands and verifiers cannot read
  it. Never copy the owner's authentication directory, mount their HOME or
  export credentials into environment variables/reports.
- **Lifecycle:** total attempt deadline and connection/byte/concurrency bounds;
  close the relay and its sockets on cancellation, broker death or cleanup.
  Bind it to the same owned execution lifetime. A dead relay/model connection
  produces an interrupted/unknown attempt, never a second autonomous launch.
- **Source return:** after confirmed agent and relay cleanup, export only
  bounded regular source, apply the candidate gates, then pass the frozen
  tree through the existing serial verifier/publisher/exact-CI path. Raw
  model/command data is not a verification or cleanup receipt.

The relay is not a complete credential boundary by itself. A command able to
open the relay could send attacker-chosen traffic to permitted hosts, so socket
read/connection denial and the actual command namespace are mandatory gates.
Likewise, a prompt-injected client/tool path that bypasses named permissions is
a release blocker. Host-root/kernel and trusted-controller compromise remain
outside the containment guarantee; no claim of full protection against a
compromised client is made.

## Acceptance and cost

Extend the **one consolidated supervised procedure**, not the historical probe
series. Against the actual final client image, first establish source/runtime,
identity and cgroup custody. Then positively observe one authorized model turn
and real command/Code Mode execution, while synthetic credential, socket,
host/LAN/tailnet/metadata and unauthorized-destination attempts are denied.
Observe actual traffic routing, not only proxy environment/configuration.
Test DNS/address substitution and expired/dead relay recovery using controlled
fixtures before the authenticated trial. Keep reports to sanitized enums,
counts and digests. No real secrets need to be printed, copied or exfiltrated.

The relay runs on the existing laptop and has no monthly infrastructure cost.
It adds engineering and review work. Actual model access must use the existing
ChatGPT entitlement; route/auth failure stops the task. No purchased server,
new paid account, hosted service, API-key fallback or automatic provisioning.
Client image preparation and hosted CI still need their separate zero-spend
checks and explicit activation scope.

## Implemented routing and custody

`relay.py` accepts one strict HTTP/1.1 CONNECT to exactly `chatgpt.com:443`
or `auth.openai.com:443`. It requires matching Host and visible TLS SNI before
DNS or upstream dialing. Duplicate headers/extensions, bodies, other methods,
IP literals, suffix matches, ECH, cleartext and proxy credentials are rejected.
TLS 1.2/1.3 stays between Codex and the destination; no interception CA,
decryption, HTTP-path parsing or authentication loading is introduced.

Every resolver answer must be a public unicast address outside the explicit
special-address exclusions. Mixed public/private answers fail as a set.
The relay dials the checked numeric address and rechecks its peer; there is no
second hostname lookup or upstream proxy. A disposable contained resolver has
a bounded shared resolution/dial deadline. No addresses enter shared output.

An attempt permits at most 4 simultaneous connections, 32 total connections,
32 MiB in both directions combined, 64 KiB queues per direction, a 60-second
idle interval and the remaining approved attempt lifetime. Header and hello
deadlines are total deadlines. Limits may narrow under reviewed policy.
There is no retry with a different route, direct networking or an API key.

`ClientBoundary` compiles an outer `--network=none`, read-only, no-capability
container with a private PID namespace. `client_init.py` refuses a host process
before opening policy or sockets. Its loopback TCP bridge exists only inside
that container and reaches the per-attempt worker Unix socket. The client gets
an explicit empty-derived environment. Inner shell environments inherit none
of its HOME, proxy or auth settings. Filesystem and private network namespaces,
not proxy variables, deny tools access to `/client`, `/bridge`, `/runtime`,
`/policy`, `/out`, parent `/proc` aliases and ordinary external routes.

The installed Code Mode host is launched through a reviewed wrapper in a
separate bwrap mount/PID/network namespace with cleared environment, closed
extra descriptors and only gRPC stdio. It has no auth, bridge or workspace
mount. Nested tool calls return to Codex's normal permission enforcement.
The original pinned host binary remains separately staged and verified; the
generated wrapper has its own implementation digest. In-process fallback is
explicitly disabled. Hooks, browser integration, plugins, suggestions and shell
snapshots are disabled, so they cannot add an unreviewed subprocess path.

`WorkerAgent`, `RelayRegistry` and `NativeAgentProcess` share the existing
worker ledger and pinned kernel cgroup. Before exec the relay self-places and
waits for the parent's placement check. The existing external watchdog covers
relay, DNS helpers, Podman/conmon, client and all descendants. An attempt-bound
sealed memfd carries only route/identity/lease metadata. Cancellation fences
producers, closes the relay, drains the owned aggregate, confirms container
removal, and removes only the recorded socket inode before source return.
An uncertain bind/creation is retained for reconciliation, never adopted.

Agent mutable custody is separate from the unchanged immutable verifier source
directory. The controller obtains the exact GitHub base tree, the worker
recompiles launch policy, and only drained source crosses back into the existing
independent verifier/publisher/exact-CI pipeline. Prompt and raw JSONL remain
volatile; neither is a receipt. Restart recovery reconstructs cleanup authority
without a prompt and cannot restart the agent. Unknown effects retain the slot.

## Pinned compatibility evidence

Primary source inspected at Codex tag `rust-v0.163.0`, resolved commit
`83086188ae0614bd882818ff1aa23f3194962012`. The runtime pins from the owner's
completed inventory remain unchanged. Source inspection establishes intended
interfaces; it does not prove the installed binaries' authenticated behavior.

| Path | Verified source behavior | Loopn contract / remaining acceptance |
| --- | --- | --- |
| ChatGPT models | [Provider](https://github.com/openai/codex/blob/83086188ae0614bd882818ff1aa23f3194962012/codex-rs/model-provider-info/src/lib.rs) selects `https://chatgpt.com/backend-api/codex` for ChatGPT auth | Force ChatGPT/file auth; admit exact `chatgpt.com:443`; exclude `api.openai.com` and API-key environments. Actual model turn remains unperformed. |
| Refresh | [Auth manager](https://github.com/openai/codex/blob/83086188ae0614bd882818ff1aa23f3194962012/codex-rs/login/src/auth/manager.rs), [OAuth client](https://github.com/openai/codex/blob/83086188ae0614bd882818ff1aa23f3194962012/codex-rs/login/src/oauth/client.rs) and [route configuration](https://github.com/openai/codex/blob/83086188ae0614bd882818ff1aa23f3194962012/codex-rs/login/src/outbound_proxy.rs) use `https://auth.openai.com/oauth/token` and the routed HTTP client | Admit exact auth host. Mount a dedicated auth **directory** writable for atomic replacement, not a read-only file. No token contents are read by Loopn. A successful model turn alone cannot establish refresh acceptance. |
| HTTPS and WebSocket | [HTTP proxy](https://github.com/openai/codex/blob/83086188ae0614bd882818ff1aa23f3194962012/codex-rs/http-client/src/outbound_proxy.rs) and [WebSocket default dialer](https://github.com/openai/codex/blob/83086188ae0614bd882818ff1aa23f3194962012/codex-rs/websocket-client/src/dialer.rs) consume standard proxy variables; the latter documents its proxy-enabled dependency | Only the trusted client receives the internal bridge variables; NO_PROXY is empty. Direct/system-proxy fallback cannot escape the outer network namespace. Both live transport paths still need final-image acceptance. |
| Code Mode | [Host connection](https://github.com/openai/codex/blob/83086188ae0614bd882818ff1aa23f3194962012/codex-rs/core/src/code_mode_host.rs) spawns the host with gRPC stdio; [selection](https://github.com/openai/codex/blob/83086188ae0614bd882818ff1aa23f3194962012/codex-rs/core/src/thread_manager.rs) and [feature configuration](https://github.com/openai/codex/blob/83086188ae0614bd882818ff1aa23f3194962012/codex-rs/features/src/feature_configs.rs) expose separate-process selection and fallback control | Add the real namespace wrapper and require no in-process fallback. A host subprocess alone does not establish credential isolation. Authenticated Code Mode and nested tools remain acceptance gates. |
| Other execution paths | [Features](https://github.com/openai/codex/blob/83086188ae0614bd882818ff1aa23f3194962012/codex-rs/features/src/lib.rs) enables lifecycle hooks and browser integration by default; [hook runner](https://github.com/openai/codex/blob/83086188ae0614bd882818ff1aa23f3194962012/codex-rs/hooks/src/engine/command_runner.rs) is a separate launch path | Disable those paths explicitly and reject startup overrides. Builtin filesystem helpers, direct exec, unified exec, Code Mode nested calls and failed escalation must all be exercised in supervised acceptance. |

## Risks and deliberately unsupported behavior

- The relay sees host/SNI/address metadata, not encrypted HTTP authority or
  paths. It cannot enforce `/backend-api/codex` or `/oauth/token` inside TLS,
  attest server internals or prevent domain fronting by a compromised trusted
  client. The Codex client and image remain trusted; untrusted tools must be
  unable to reach either the socket or client namespace. This is not TLS MITM.
- ECH (including a GREASE ECH extension), absent/mismatched SNI, new required
  hosts, unusual CONNECT framing, redirects outside the two hosts, or an
  incompatible proxy dependency fail closed. No live compatibility success is
  claimed from source inspection or the local TLS fixture. Review the pinned
  runtime's real behavior before enabling it; do not widen the allowlist to
  turn a failed trial green.
- The final image must already contain compatible Python, glibc/loader layout
  and CA certificates. The Code Mode wrapper assumes a reviewed usr-merged
  image and working unprivileged nested namespaces/bwrap under the actual
  Ubuntu AppArmor policy. Missing support is a blocker, not permission to
  disable AppArmor, use a privileged container or run tools on the host.
- The trusted worker/relay OS identity owns the dedicated auth directory.
  Removing auth paths from relay startup data does not make a compromised
  worker unable to read its own files. Separate UID/private controller and
  publisher custody must protect GitHub/controller credentials. Root/kernel,
  trusted image/worker compromise and malicious approved kernel helpers are
  outside this guarantee.
- Aggregate CPU/memory/PID/time and relay stream limits are enforced by the
  planned native path; host workspace filesystem capacity is shared. The
  bounded source exporter is not a disk quota. Installation review must assess
  disk exhaustion and retention; no host quota/security setting is changed.
- Token refresh may need a later supervised checkpoint when the dedicated
  session actually requires refresh. Do not print/copy tokens, edit auth bytes,
  fake a refresh verdict, or treat a synthetic unauthorized request as proof.
  Missing real refresh evidence remains `MANUAL_REQUIRED`.

Work's tests exercise real local TLS over anonymous Unix sockets using an
ephemeral test certificate, plus recorded native effects and durable fault
recovery. They do not open an external model connection. Native admission is
closed by default; the finite supervised acceptance mechanism below is separate.
Implementation approval authorizes no installer,
login, service activation, host policy change, paid service, native trial,
unattended task or merge. The consolidated Ubuntu procedure is the next review
boundary; no additional standalone laptop probe is requested.

## Supervised preparation: implementation-specific findings

The preparation increment adds a distinct installed root/TTY admission broker,
not production enrollment. Its boot/nonce/source/UID/attempt catalogue permits
only ordered, bounded, explicitly confirmed acceptance stages. The normal
NativeCodexAdapter remains unavailable even in that session. Static units have
no restart or boot enablement. Reports, M1 actor labels and environment flags
cannot open the gate. Installation/authentication/execution/CI actions still
need their separate owner approvals.

Pinned `exec --json` does not expose all tool activity, so model completion
cannot certify Code Mode or filesystem denial. A trusted stdio proxy inside the
isolated Code Mode namespace observes one successful matching gRPC cell and
forwards bytes unchanged. It is non-dumpable, retains its private audit FD and
closes extra descriptors to the host child. A root observer separately samples
only the approved auth cgroup, checks pinned executable/PID-birth identity,
actual namespace/credential/socket metadata and retains booleans. A missed
short-lived helper or unsupported protocol/tool remains MANUAL_REQUIRED.
These observers add trusted code; neither is exhaustive tool-path attestation.

The Code Mode witness uses the protocol at pinned commit
`83086188ae0614bd882818ff1aa23f3194962012`, not the model's JSON summary. The
readonly public shell probe is mounted as `/m2_probe.py`, outside denied
`/policy`; otherwise a nested read grant would recreate the earlier mask
conflict. Directory denial uses a real directory read attempt. Live auth paths
are tested with metadata-only O_PATH, never credential reads. A public ASCII
PPM keeps source intake's existing UTF-8 restriction; actual image-tool/codec
availability is unaccepted and cannot be inferred from source inspection.

Device authentication is a separate exact pinned `login --device-auth` recipe
through the same relay, with no owner auth adoption. Only its bounded one-time
code reaches the local root terminal, never shared files. Refresh evidence is
an explicitly source-attributed inference from allowed auth/model connections,
atomic dedicated-auth identity replacement and successful model completion.
Opaque TLS cannot prove the HTTP refresh path/status. A fresh login may not
refresh within a bounded session; do not force token edits or widen routes.
Explicit retained-auth mode can later collect fresh witnesses without another
login, old layout tests, background execution or replay of an unknown attempt.

The reviewed public image/action pins and actual-host enrollment are in
`policy/acceptance/m2.pins.json`. Published image metadata is not executable
compatibility evidence. `/usr/bin/python3`, CA/loader paths, nested bwrap and
kernel visibility need the approved final-layout session. Actual host hashes
and actual target workflow ID are deliberately not invented. No workflow is
active in this increment. Account quota and enforceable paid-usage blocking
must be confirmed before GitHub-hosted CI activation.

See [the full integration review](M2_Stack_Integration_Review.md),
[install/rollback plan](M2_Ubuntu_Install_Rollback.md) and
[one consolidated acceptance procedure](M2_Ubuntu_Acceptance.md). The owner is
reviewing those scopes; no installation, login, native session, host-policy
change, paid service, PR merge or unattended authority is implied.
