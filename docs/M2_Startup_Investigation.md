# Authenticated startup investigation

This records the r9/r10 investigation. The subsequent
[runtime-bundle increment](M2_Runtime_Bundle.md) adds checked binary custody.
The owner completed the r11 inventory: the normal installed sibling host is
present, while its lookup omitted the known parent-resource bwrap candidate.
r12 corrected that defect and its completed R01 passed, matching the earlier
helper digest. The combined metadata inventory is closed and actual binary
pins are prepared. No new local command is requested. The earlier recommendation against another
authenticated trial remains in effect; r9's ENOENT cause is still unconfirmed.

Updated 18 October 2026. This is an M2 compatibility investigation within the
approved architecture, not a replacement architecture or native enrollment.

## Actual r9 Ubuntu result

| Observation | Meaning |
| --- | --- |
| B00 PASS | One fixed model-free command completed over stdio through the pinned execution backend, with linuxSeccomp acknowledged and all eleven synthetic controls passing. |
| G01 MANUAL_REQUIRED | The later authenticated-stage CLI was invoked, but no command event was observed. Authentication is not_established. |
| Exit zero and completed turn | These do not establish successful authentication, command execution or containment. |
| One CLI diagnostic, two agent messages | The strict observer rejected the diagnostic. Model prose grants no acceptance. |
| ENOENT, cause_confirmed false | The old classifier pooled stderr and typed diagnostics; it cannot attribute this signal to a particular message, path or component. |
| NATIVE MANUAL_REQUIRED | Worker identity, controller isolation, native descendants, enrolled profile and M2 end-to-end acceptance remain separate. |

The [machine-readable evidence](M2_Startup_Evidence.json) records the source
artifact digests and safe observations. The B00 host-canary check occurred
before the authenticated stage. Its pass is retained within that scope; a
post-authenticated-stage canary verdict is not supplied by the failed turn.
P04/F03, earlier C04 subchecks, r6 direct and r8 profile passes remain credited.
No completed check needs repeating and no authenticated retry is requested.

## Findings supported by pinned 0.163.0 source

1. InstallContext::code_mode_host_program discovers codex-code-mode-host in
   package resources or beside the executable. It is distinct from both the
   main native executable and the bundled bwrap resource. The current fixture
   stages only those latter two components; it supplies no Code Mode host or
   package manifest. This omission is established in the probe, not evidence
   that the owner's original installation lacks the host.
2. requested_tool_mode uses ModelInfo.tool_mode before the CodeMode feature
   flags. effective_tool_mode falls back from CodeMode only under specific
   conditions; CodeModeOnly is not that fallback. Simply adding a false feature
   flag would not prove that the selected model uses direct tools.
3. The process-owned host provider checks availability separately and lazily
   creates sessions. CodeModeService emits a typed warning when unavailable.
   Exec JSONL maps warnings to item.type=error. Thus a missing optional tool
   runtime can be invisible to an otherwise successful direct Python sandbox
   test and still reject the higher-level trial.
4. Host connection startup creates its own Unix process group and scrubs a
   defined set of non-inheritable variables. It does not use the fixed
   Python command's sandbox profile at this spawn site. That alone neither
   establishes the host's complete execution boundary nor proves that the
   outer process-group cleanup owns every native descendant.

These findings explain why a complete runtime contract is required. They
**do not establish that Code Mode was selected, that an omitted host caused
the retained ENOENT, or that making it executable would complete C04**. The
discarded diagnostic cannot be reconstructed. Shell discovery, alias paths,
client bootstrap and actual tool dispatch remain possible distinct failure
points. No installation repair, HOME carveout, helper fallback, sandbox bypass,
new executable copy or model-catalog override follows from this investigation.

Web search found older upstream missing-host reports (including 0.144.0 on
macOS) and unrelated WSL alias failures. Those are leads, not evidence that the
same defect affects this Ubuntu 0.163.0 trial. The pinned code takes precedence
over importing another version's workaround.

## Diagnostic-only correction

r10 adds diagnostic_sources for stderr, typed protocol errors/turn failures,
and typed CLI diagnostic items. Each source contains fixed allowlisted signal,
operation, errno and configuration-key labels. No message, private path,
account/session identifier, environment value or model prose is retained.
The existing combined fields are a union for compatibility; their co-occurrence
is not a causal relationship. Configuration-key association is limited to
the same classified input: one typed diagnostic message or the bounded stderr
stream. The classifier does not parse arbitrary stderr into trusted records.

The new code recognizes the pinned unavailable-Code-Mode-host messages without
copying, starting or enabling that runtime. It changes no launch arguments,
profiles, trust/copy limits, credential access, timeouts, cleanup or pass rules.
A diagnostic still blocks even a completed fixed command. B00 remains separate
if a later turn fails, and no diagnostic can enable native execution.

Ten offline tests cover source attribution, cross-message/config isolation,
private-value discard, ignored model/tool/unknown-item content, typed failures,
known host messages, strict rejection and report-level preservation of B00.
These are Work simulations, not Ubuntu results. The
[verification manifest](M2_Diagnostic_Verification.json) records the full batch.

## Before another authenticated trial

Establish the selected tool mode through a reviewed, supported interface and
define the trusted dependency closure for that mode. If a separate Code Mode
host is needed, review its native process, environment, credential, network,
IPC and descendant-recovery boundaries before staging or running it. A fixture
that starts Python directly cannot certify those additional paths. An eventual
trial must remain one explicitly reviewed consolidated command and preserve
every existing pass; this revision requests no new laptop action.

Native execution, verification and runtime publishing stay disabled. No PR
merge, API fallback, paid resource, system-policy change, service exposure,
KVStore modification or EPYC testing is authorized by any result here.

## Primary sources

- [Pinned install and host discovery](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/install-context/src/lib.rs)
- [Pinned tool-mode selection](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/core/src/tools/mod.rs)
- [Pinned host availability and lazy sessions](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/code-mode/src/remote_session.rs)
- [Pinned host spawn and environment scrub](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/code-mode/src/remote_session/connection.rs)
- [Pinned unavailable-host warning](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/core/src/tools/code_mode/mod.rs)
- [Pinned warning-to-JSONL mapping](https://github.com/openai/codex/blob/rust-v0.163.0/codex-rs/exec/src/event_processor_with_jsonl_output.rs)
- [Historical missing-host report, different version/platform](https://github.com/openai/codex/issues/31863)
- [Current official noninteractive guidance](https://learn.chatgpt.com/docs/non-interactive-mode)

Source was read as data through the GitHub connector. The web reader could not
retrieve the pinned blob pages, so its issue results are not a substitute for
the fetched source. Blob identities are retained in the verification manifest.
