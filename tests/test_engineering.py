"""M2 offline contracts and real local snapshot/Git plumbing; no agent jobs."""
from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from loopn.engineering.codex import (
    MAX_EVENTS, MAX_LINE, MAX_STREAM, Redactor, parse_result, plan, strict_json,
)
from loopn.engineering.contracts import BoundaryError, Envelope, NativeCodexAdapter, StopObservation
from loopn.engineering.gitstore import GitStore
from loopn.engineering.verification import RecordedVerification, VerificationProfile
from loopn.engineering.workspace import (
    FrozenTree, PathPolicy, ReviewRequired, SourceFile, capture, freeze_candidate, safe_path,
)


def envelope():
    return Envelope("1" * 32, 101, "2" * 32, "3" * 32, "4" * 64,
                    "5" * 64, "6" * 40, 1, "code", 60,
                    ("src/", "tests/", "Makefile", ".github/", "AGENTS.md"))


def report(**changes):
    value = {"status": "ready", "summary": "Bounded fixture result.", "risks": [], "tests_reported": ["agent claim only"]}
    value.update(changes)
    return json.dumps(value).encode()


def events(*extra):
    rows = [{"type": "thread.started", "thread_id": "a" * 32}, {"type": "turn.started"},
            *extra, {"type": "turn.completed", "usage": {"input_tokens": 2}}]
    return b"\n".join(json.dumps(x).encode() for x in rows)


class CodexContractTests(unittest.TestCase):
    def test_envelope_binds_each_subject_and_generation(self):
        original = envelope()
        for key, value in {"repository_id": 102, "base_sha": "a" * 40, "generation": 2,
                           "policy_digest": "a" * 64, "task_id": "a" * 32}.items():
            self.assertNotEqual(original.identity, replace(original, **{key: value}).identity)

    def test_approved_paths_are_in_the_envelope_identity_and_cannot_escape(self):
        self.assertNotEqual(envelope().identity, replace(envelope(), allowed_paths=("src/only/",)).identity)
        for paths in ((), ("../outside",), ["src/"]):
            with self.assertRaises(BoundaryError):
                replace(envelope(), allowed_paths=paths)

    def test_manual_external_and_unbounded_envelopes_rejected(self):
        for changes in ({"kind": "manual_external"}, {"runtime_seconds": 3601}, {"generation": 0},
                        {"repository_id": True}, {"base_sha": "short"}, {"policy_digest": "bad"}):
            with self.subTest(changes=changes), self.assertRaises(BoundaryError):
                replace(envelope(), **changes)

    def test_native_adapter_cannot_be_enabled_by_constructor_arguments_or_report(self):
        with mock.patch("subprocess.Popen", side_effect=AssertionError("no native command")):
            for args in ({}, {"approved": True}, {"m0_complete": True, "simulated": False}):
                with self.subTest(args=args), self.assertRaises(BoundaryError):
                    NativeCodexAdapter().execute(envelope(), **args)

    def test_plan_pins_version_and_has_no_paid_or_full_access_fallback(self):
        invocation = plan(envelope(), cli_version="0.163.0", prompt="synthetic bounded task")
        self.assertEqual(invocation.cli_version, "0.163.0")
        self.assertEqual(invocation.envelope_digest, envelope().identity)
        self.assertEqual(invocation.argv[-1], "-")
        for arg in ("--json", "--sandbox", "workspace-write", 'approval_policy="never"', "--ignore-user-config", "--ignore-rules"):
            self.assertIn(arg, invocation.argv)
        self.assertIn("sandbox_workspace_write.network_access=false", invocation.argv)
        for forbidden in ("danger-full-access", "--full-auto", "--last", "--approve-for-me", "OPENAI_API_KEY"):
            self.assertNotIn(forbidden, invocation.argv)
        self.assertNotIn("synthetic bounded task", repr(invocation))

    def test_isolation_options_belong_to_the_exec_parser_and_never_policy_is_explicit(self):
        args = plan(envelope(), cli_version="0.163.0", prompt="bounded fixture").argv
        self.assertEqual(args[:2], ("codex", "exec"))
        for flag in ("--ignore-user-config", "--ignore-rules", "--json"):
            self.assertGreater(args.index(flag), args.index("exec"))
        settings = [args[i+1] for i, value in enumerate(args) if value == "-c"]
        self.assertIn('approval_policy="never"', settings)
        self.assertNotIn("--ask-for-approval", args)

    def test_global_last_session_and_unverified_resume_are_unavailable(self):
        for session in ("--last", "a" * 32):
            with self.assertRaises(BoundaryError):
                plan(envelope(), cli_version="0.163.0", prompt="bounded", session_id=session)

    def test_empty_or_oversized_prompt_and_unpinned_version_rejected(self):
        for version, prompt in (("latest", "task"), ("0.163.0", ""), ("0.163.0", "x" * (MAX_LINE + 1))):
            with self.assertRaises(BoundaryError):
                plan(envelope(), cli_version=version, prompt=prompt)

    def test_agent_test_claim_is_never_observed_verification(self):
        value = parse_result(events(), report(), exit_code=0)
        self.assertEqual(value.provenance, "agent_reported")
        self.assertEqual(value.tests_reported, ("agent claim only",))
        self.assertFalse(hasattr(value, "verified"))

    def test_stream_command_output_reasoning_and_arbitrary_payloads_are_discarded(self):
        secret = "SYNTHETIC-CREDENTIAL-NEVER-STORE"
        value = parse_result(events({"type": "item.completed", "item": {
            "type": "command_execution", "command": secret, "aggregated_output": secret,
            "reasoning": secret, "account": secret}}), report(), exit_code=0)
        self.assertNotIn(secret, repr(value))

    def test_final_report_is_redacted_before_result_and_digest(self):
        secret = "SYNTHETIC-CREDENTIAL-NEVER-STORE"
        value = parse_result(events(), report(summary=secret, risks=[secret], tests_reported=[secret]),
                             exit_code=0, redactor=Redactor([secret]))
        self.assertNotIn(secret, repr(value))
        self.assertIn("[REDACTED]", value.summary)

    def test_secret_patterns_and_terminal_controls_filtered(self):
        clean = Redactor().text("ghp_" + "x" * 30 + " refresh_token=synthetic \x1b[31m")
        self.assertNotIn("ghp_", clean)
        self.assertNotIn("synthetic", clean)
        self.assertNotIn("\x1b", clean)

    def test_duplicate_fields_and_nonfinite_json_rejected(self):
        for raw in (b'{"type":"turn.completed","type":"turn.failed"}', b'{"value":NaN}', b'{"value":Infinity}'):
            with self.assertRaises(BoundaryError):
                strict_json(raw)

    def test_nonzero_exit_cannot_claim_success(self):
        with self.assertRaises(BoundaryError):
            parse_result(events(), report(), exit_code=1)

    def test_failure_event_and_unknown_semantics_block_progress(self):
        for row in ({"type": "error", "message": "private"}, {"type": "turn.failed"}, {"type": "new.unreviewed.event"}):
            with self.subTest(row=row), self.assertRaises(BoundaryError):
                parse_result(events(row), report(), exit_code=0)

    def test_diagnostic_items_block_reports_despite_zero_exit_and_completed_turn(self):
        for event_type in ("item.started", "item.updated", "item.completed"):
            for status in ("ready", "needs_decision", "failed"):
                row = {"type": event_type, "item": {
                    "type": "error", "id": "item_1", "message": "SYNTHETIC-PRIVATE-DIAGNOSTIC"}}
                with self.subTest(event=event_type, status=status):
                    with self.assertRaises(BoundaryError) as raised:
                        parse_result(events(row), report(status=status), exit_code=0)
                    self.assertEqual(str(raised.exception), "agent emitted a diagnostic item")

    def test_r7_shaped_diagnostic_cannot_be_overruled_by_agent_messages(self):
        # Shape from owner-supplied type counts, with synthetic messages only.
        rows = ({"type": "item.completed", "item": {"type": "agent_message", "text": "Starting."}},
                {"type": "item.completed", "item": {"type": "error", "message": "synthetic startup diagnostic"}},
                {"type": "item.completed", "item": {"type": "agent_message", "text": "Ready."}})
        with self.assertRaisesRegex(BoundaryError, "^agent emitted a diagnostic item$"):
            parse_result(events(*rows), report(), exit_code=0)

    def test_unknown_missing_or_malformed_item_types_fail_without_private_values(self):
        for event_type in ("item.started", "item.updated", "item.completed"):
            for item in ({}, {"type": None}, {"type": False}, {"type": 7},
                         {"type": []}, {"type": {}}, {"type": "SYNTHETIC-PRIVATE-UNREVIEWED-TYPE"}):
                with self.subTest(event=event_type, item=item):
                    with self.assertRaises(BoundaryError) as raised:
                        parse_result(events({"type": event_type, "item": item}), report(), exit_code=0)
                    self.assertEqual(str(raised.exception), "unsupported agent item contract")

    def test_pinned_item_labels_remain_advisory_and_discard_raw_payloads(self):
        secret = "SYNTHETIC-PRIVATE-ITEM-PAYLOAD"
        # Reviewed 0.163.0 labels. Acceptance does not validate a tool's payload,
        # success, permission or lifecycle; those remain separate boundaries.
        for item_kind in ("agent_message", "reasoning", "command_execution", "file_change",
                          "mcp_tool_call", "collab_tool_call", "web_search", "todo_list"):
            for event_type in ("item.started", "item.updated", "item.completed"):
                with self.subTest(item=item_kind, event=event_type):
                    value = parse_result(events({"type": event_type, "item": {
                        "type": item_kind, "text": secret, "payload": secret}}), report(), exit_code=0)
                    self.assertEqual(value.provenance, "agent_reported")
                    self.assertFalse(hasattr(value, "verified"))
                    self.assertNotIn(secret, repr(value))

    def test_missing_reordered_or_duplicate_terminal_semantics_rejected(self):
        cases = [b"", b'{"type":"turn.completed"}',
                 events() + b'\n{"type":"turn.completed"}',
                 events({"type": "turn.started"}),
                 b'\n'.join(events().splitlines()[:-1]),
                 events({"type": "thread.started", "thread_id": "b" * 32})]
        for raw in cases:
            with self.subTest(raw=raw[:50]), self.assertRaises(BoundaryError):
                parse_result(raw, report(), exit_code=0)

    def test_stream_line_event_and_final_report_bounds(self):
        for raw, final in ((b"x" * (MAX_STREAM + 1), report()),
                           (b"x" * (MAX_LINE + 1), report()),
                           (b"{}\n" * (MAX_EVENTS + 1), report()),
                           (events(), b"x" * (MAX_LINE + 1))):
            with self.assertRaises(BoundaryError):
                parse_result(raw, final, exit_code=0)

    def test_final_report_schema_cannot_add_authority_or_verification(self):
        for final in (report(approved=True), report(status="approved"), report(summary=""),
                      report(tests_reported="green"), report(risks=["x" * 1001])):
            with self.assertRaises(BoundaryError):
                parse_result(events(), final, exit_code=0)


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-m2-workspace-")
        self.root = Path(self.temp.name)
        self.base = FrozenTree((SourceFile("src/main.py", b"value = 1\n"), SourceFile("tests/test_guard.py", b"assert True\n")))
        self.work = self.base.export(self.root / "candidate")
        self.policy = PathPolicy(("src/", "tests/", "Makefile", ".github/", "AGENTS.md"))
        self.env = envelope()
        self.stop = StopObservation(self.env.attempt_id, self.env.generation, True)

    def tearDown(self):
        self.temp.cleanup()

    def candidate(self, **changes):
        args = {"envelope": self.env, "baseline": self.base, "policy": self.policy, "stopped": self.stop}
        args.update(changes)
        return freeze_candidate(self.work, **args)

    def change(self):
        (self.work / "src/main.py").write_bytes(b"value = 2\n")

    def test_exports_are_detached_and_preserve_exact_tree_and_modes(self):
        self.assertFalse((self.work / ".git").exists())
        self.assertEqual(capture(self.work).tree_sha, self.base.tree_sha)
        second = self.base.export(self.root / "other")
        self.assertNotEqual((second / "src/main.py").stat().st_ino, (self.work / "src/main.py").stat().st_ino)
        self.assertEqual(self.work.stat().st_mode & 0o777, 0o700)

    def test_source_export_never_overwrites_existing_paths(self):
        with self.assertRaises(FileExistsError):
            self.base.export(self.work)

    def test_export_requires_private_canonical_parent(self):
        parent = self.root / "unsafe"; parent.mkdir(mode=0o755)
        with self.assertRaises(BoundaryError):
            self.base.export(parent / "source")
        link = self.root / "alias"; link.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(BoundaryError):
            self.base.export(link / "source")

    def test_paths_cannot_escape_or_export_git_metadata(self):
        for path in ("../file", "/file", "a/../file", "a//file", "a\\file", "a\nfile", ".git/config", "a/.GIT/config", "a.", "a ", "a:b"):
            with self.subTest(path=path), self.assertRaises(BoundaryError):
                safe_path(path)

    def test_symlinks_hardlinks_and_special_files_are_rejected(self):
        original = self.work / "src/main.py"
        original.unlink(); original.symlink_to(self.root / "outside")
        with self.assertRaises(BoundaryError):
            capture(self.work)
        original.unlink(); original.write_bytes(b"safe")
        os.link(original, self.root / "linked")
        with self.assertRaises(BoundaryError):
            capture(self.work)
        (self.root / "linked").unlink(); original.unlink(); os.mkfifo(original)
        with self.assertRaises(BoundaryError):
            capture(self.work)

    def test_root_symlink_is_rejected(self):
        link = self.root / "alias"; link.symlink_to(self.work, target_is_directory=True)
        with self.assertRaises(BoundaryError):
            capture(link)

    def test_source_with_symlink_ancestor_is_rejected(self):
        alias = self.root / "alias"; alias.symlink_to(self.work, target_is_directory=True)
        with self.assertRaises(BoundaryError):
            capture(alias / "src")

    def test_source_root_made_accessible_to_other_users_is_rejected(self):
        self.work.chmod(0o755)
        with self.assertRaises(BoundaryError):
            capture(self.work)

    def test_mutable_verification_exit_codes_cannot_be_accepted(self):
        self.change(); candidate = self.candidate()
        profile = VerificationProfile((("test",),), "sha256:" + "a" * 64)
        receipt = RecordedVerification([0]).verify(candidate, profile, self.root / "verify")
        with self.assertRaises(BoundaryError):
            replace(receipt, exit_codes=[0]).require(candidate, profile)

    def test_case_collisions_and_file_directory_collisions_rejected(self):
        for files in ((SourceFile("A.py", b"a"), SourceFile("a.py", b"b")),
                      (SourceFile("src", b"a"), SourceFile("src/a", b"b"))):
            with self.assertRaises(BoundaryError):
                FrozenTree(files)

    def test_secrets_binary_large_files_and_unsupported_modes_rejected(self):
        for path, data, mode in ((".env", b"private", 0o100644), ("src/a", b"\0", 0o100644),
                                 ("src/a", b"\xff", 0o100644), ("src/a", b"x" * (1024 * 1024 + 1), 0o100644),
                                 ("src/a", b"safe", 0o120000), ("src/a", b"ghp_" + b"x" * 30, 0o100644)):
            with self.assertRaises(BoundaryError):
                SourceFile(path, data, mode)

    def test_live_or_wrong_generation_stop_cannot_freeze(self):
        self.change()
        for stop in (replace(self.stop, descendants_stopped=False), replace(self.stop, generation=2), replace(self.stop, attempt_id="a" * 32)):
            with self.assertRaises(BoundaryError):
                self.candidate(stopped=stop)

    def test_candidate_is_immutable_after_later_workspace_mutation(self):
        self.change(); value = self.candidate(); expected = value.frozen.tree_sha
        (self.work / "src/main.py").write_bytes(b"value = 999\n")
        self.assertEqual(value.frozen.tree_sha, expected)
        self.assertNotEqual(capture(self.work).tree_sha, expected)
        self.assertEqual(value.changed_paths, ("src/main.py",))

    def test_changes_outside_authorized_paths_and_diff_bounds_block(self):
        (self.work / "outside.py").write_bytes(b"outside")
        with self.assertRaises(BoundaryError):
            self.candidate()
        (self.work / "outside.py").unlink(); self.change()
        with self.assertRaises(BoundaryError):
            self.candidate(policy=PathPolicy(("src/",), max_changed_bytes=1),
                           envelope=replace(self.env, allowed_paths=("src/",)))

    def test_broad_workspace_policy_cannot_widen_a_narrow_task_envelope(self):
        self.change()
        with self.assertRaises(BoundaryError):
            self.candidate(envelope=replace(self.env, allowed_paths=("src/only/",)))

    def test_test_deletion_and_harness_changes_require_review(self):
        (self.work / "tests/test_guard.py").unlink()
        with self.assertRaises(ReviewRequired):
            self.candidate()

    def test_test_workflow_instruction_and_build_edits_cannot_be_ordinary_code(self):
        for path in ("tests/test_guard.py", "Makefile", ".github/workflows/ci.yml", "AGENTS.md"):
            file = self.work / path; file.parent.mkdir(parents=True, exist_ok=True)
            existed = file.exists(); before = file.read_bytes() if existed else None
            file.write_bytes(b"modified fixture\n")
            with self.subTest(path=path), self.assertRaises(ReviewRequired):
                self.candidate()
            file.write_bytes(before) if existed else file.unlink()

    def test_no_change_result_cannot_create_empty_pr(self):
        with self.assertRaises(ReviewRequired):
            self.candidate()

    def test_independent_verification_binds_exact_tree_profile_and_full_command_set(self):
        self.change(); candidate = self.candidate()
        profile = VerificationProfile((("python3", "-m", "unittest"), ("trusted-check",)), "sha256:" + "a" * 64)
        receipt = RecordedVerification([0, 0]).verify(candidate, profile, self.root / "verify")
        receipt.require(candidate, profile)
        self.assertTrue(receipt.simulated)
        for bad in (replace(receipt, tree_sha="a" * 40), replace(receipt, candidate_digest="b" * 64),
                    replace(receipt, exit_codes=(0,)), replace(receipt, exit_codes=(0, 1)), replace(receipt, simulated=False)):
            with self.assertRaises(BoundaryError):
                bad.require(candidate, profile)

    def test_recorded_verification_never_executes_repository_commands(self):
        self.change(); candidate = self.candidate()
        profile = VerificationProfile((("untrusted-repository-program",),), "sha256:" + "a" * 64)
        with mock.patch("subprocess.Popen", side_effect=AssertionError("must not execute source")):
            RecordedVerification([0]).verify(candidate, profile, self.root / "verify")

    def test_recorded_result_cannot_claim_native_verification(self):
        self.change(); candidate = replace(self.candidate(), simulated=False)
        profile = VerificationProfile((("test",),), "sha256:" + "a" * 64)
        with self.assertRaises(BoundaryError):
            RecordedVerification([0]).verify(candidate, profile, self.root / "verify")

    def test_failed_or_incomplete_recorded_verification_blocks(self):
        self.change(); candidate = self.candidate()
        profile = VerificationProfile((("test",),), "sha256:" + "a" * 64)
        for index, codes in enumerate(([], [1], [False])):
            with self.assertRaises(BoundaryError):
                RecordedVerification(codes).verify(candidate, profile, self.root / str(index))

    def test_mutable_or_unpinned_verification_profiles_rejected(self):
        for commands, image in (([["test"]], "sha256:" + "a" * 64), ((("test",),), "latest"), (((),), "sha256:" + "a" * 64)):
            with self.assertRaises(BoundaryError):
                VerificationProfile(commands, image)

    def test_actual_git_plumbing_agrees_with_python_tree_and_ignores_ambient_config(self):
        # Local system Git only. No network, repository build, Codex or Podman.
        frozen = FrozenTree((SourceFile("a/z.py", b"z\n"), SourceFile("a.c", b"a\n"), SourceFile("run.sh", b"#!/bin/sh\n", 0o100755)))
        with mock.patch.dict(os.environ, {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.hooksPath", "GIT_CONFIG_VALUE_0": "untrusted", "GH_TOKEN": "synthetic"}):
            store = GitStore(self.root / "git-store")
            self.assertEqual(store.store(frozen), frozen.tree_sha)
        self.assertNotIn("GH_TOKEN", store.env)
        self.assertNotIn("GIT_CONFIG_COUNT", store.env)
        self.assertEqual(store.env["GIT_CONFIG_GLOBAL"], "/dev/null")
        self.assertEqual(list(store.hooks.iterdir()), [])

    def test_git_store_never_adopts_an_existing_checkout(self):
        with self.assertRaises(FileExistsError):
            GitStore(self.work)


if __name__ == "__main__":
    unittest.main()
