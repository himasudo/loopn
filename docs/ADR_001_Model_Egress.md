# ADR 001: enforce the native model network boundary

Status: **proposed; owner decision required**. This refines architecture v0.2's
execution/network contract; it does not replace the Python/SQLite/rootless
worker architecture. No relay, network namespace, authentication session,
service or new execution authority has been started or enabled.

## Decision to make

Approve **a credentialless, per-attempt local HTTPS relay**, reachable through
a private Unix socket, for the native Codex model client. The client container
has no ordinary network route. A small trusted bridge exposes the relay on
loopback inside that container only. Untrusted commands have their own private
network namespace and cannot read/open the bridge socket or authentication
paths. The host never exposes a TCP port for this feature.

This is recommended because the current stack has no model-routing enforcement.
A profile's `outer_network_digest` is only a binding. The existing scoped C04
observations establish pieces of the inner sandbox; they do not establish this
composed model/command/host boundary. Wiring a real worker login into a client
with unrestricted host/LAN routing would add an unreviewed assumption.

| Alternative | Consequence | Recommendation |
| --- | --- | --- |
| Restricted Unix-socket relay; client network disabled | Adds a small trusted routing component and image prerequisite. Denies ordinary client routes to host/LAN/tailnet/metadata destinations; commands must separately be unable to reach the relay. No firewall change or host TCP listener. | Approve as the native model transport, then implement behind the closed gate. |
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

After approval: implement the transport, native mutable workspace/output return
and adapter wiring in the next feature-branch increment; review and test them
in Work; then finalize the consolidated supervised harness and local setup
scope. Keep native admission closed until separately authorized acceptance.
No laptop test is requested while this decision and integration are open.
