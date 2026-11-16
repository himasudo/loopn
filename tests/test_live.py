"""The live view: what agents print becomes events in a file, while the agent is still running.

Display only: nothing here may change what a task does.
"""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from loopn import live
from loopn.adapters.claude import ClaudeAdapter
from loopn.adapters.codex import CodexAdapter
from loopn.sandbox import BwrapRunner, PlainRunner, SandboxUnavailable

from support import CLAUDE_NOT_LOGGED_IN

STUB_CLAUDE = Path(__file__).resolve().parent / "fake_claude" / "claude"
STUB_CODEX = Path(__file__).resolve().parent / "fake_codex" / "codex"
try:
    SANDBOX = BwrapRunner()
except SandboxUnavailable:
    SANDBOX = None
REQUIRED = os.environ.get("LOOPN_REQUIRE_SANDBOX") == "1"


def line(**fields):
    return json.dumps(fields)


def pairs(lines):
    state, found = {}, []
    for text in lines:
        found += [(e["k"], e["x"]) for e in live.normalize(text, state)]
    return found


class NormalizeClaude(unittest.TestCase):
    def test_a_turn_becomes_what_it_said_did_and_got_back(self):
        found = pairs([
            line(type="system", subtype="init", model="m1"),
            line(type="assistant", message={"content": [
                {"type": "text", "text": "Reading the module."},
                {"type": "tool_use", "name": "Read", "input": {"file_path": "/work/src/calc.py"}}]}),
            line(type="user", message={"content": [{"type": "tool_result", "content": "def add(a, b): ..."}]}),
            line(type="assistant", message={"content": [
                {"type": "tool_use", "name": "Bash", "input": {"command": "python3 -m unittest\necho second line"}}]}),
            line(type="user", message={"content": [
                {"type": "tool_result", "is_error": True, "content": [{"type": "text", "text": "boom"}]}]}),
            line(type="result", is_error=False, num_turns=4, duration_ms=41000)])
        self.assertEqual(found, [
            ("note", "claude started · m1"), ("say", "Reading the module."), ("tool", "read src/calc.py"),
            ("result", "def add(a, b): ..."), ("tool", "$ python3 -m unittest"), ("error", "boom"),
            ("done", "finished · 4 turns, 41 s")])

    def test_a_failed_run_and_an_api_retry(self):
        self.assertEqual(pairs([line(type="result", is_error=True, num_turns=1)]), [("error", "failed · 1 turns")])
        found = pairs([line(type="system", subtype="api_retry", attempt=2, error="overloaded")])
        self.assertEqual(found, [("note", "API retry 2: overloaded")])

    def test_what_a_signed_out_cli_printed(self):
        """Captured from claude 2.1.326: no tool use, the message is an API error and the result says failed."""
        found = pairs(CLAUDE_NOT_LOGGED_IN.splitlines())
        self.assertEqual(found, [("note", "claude started \u00b7 claude-opus-5-5"),
                                 ("say", "Not logged in \u00b7 Please run /login"), ("error", "failed \u00b7 1 turns, 0 s")])

    def test_long_text_is_cut(self):
        found = live.normalize(line(type="assistant", message={"content": [{"type": "text", "text": "x" * 5000}]}))
        self.assertEqual(len(found[0]["x"]), 1201)

    def test_unknown_and_empty_things_are_ignored(self):
        self.assertEqual(live.normalize(line(type="system", subtype="hook_started")), [])
        self.assertEqual(live.normalize(line(type="stream_event", event={})), [])
        self.assertEqual(live.normalize(line(type="assistant", message={"content": [{"type": "text", "text": "  "}]})), [])
        self.assertEqual(live.normalize(""), [])
        self.assertEqual(live.normalize("   \n"), [])
        self.assertEqual(live.normalize(line(foo=1)), [])

    def test_lines_that_are_not_events_are_kept_as_text(self):
        self.assertEqual(pairs(["some startup noise"]), [("raw", "some startup noise")])
        self.assertEqual(pairs(["{not json"]), [("raw", "{not json")])

    def test_odd_shapes_never_raise(self):
        for text in ('{"type":"assistant","message":null}', '{"type":"assistant","message":{"content":5}}',
                     '{"type":"assistant","message":{"content":[null,5,"x",{"type":"tool_use"}]}}',
                     '{"type":"user","message":{"content":[null,{"type":"tool_result"},{"type":"tool_result","content":[1,null]}]}}',
                     '{"type":"result","num_turns":"many","duration_ms":"slow"}',
                     '{"type":5}', '[1,2]', 'null', '"text"', '12', '{"type":"item.completed","item":"x"}',
                     '{"type":"item.completed","item":{"type":"file_change","changes":[1,{"path":5}]}}',
                     '{"type":"turn.completed","usage":[1]}', '{"type":"error"}', '{"type":"turn.failed","error":5}'):
            self.assertIsInstance(live.normalize(text), list, text)


class NormalizeCodex(unittest.TestCase):
    def test_a_turn_with_a_command_a_file_change_and_a_message(self):
        found = pairs([
            line(type="thread.started", thread_id="t"),
            line(type="turn.started"),
            line(type="item.started", item={"id": "i1", "type": "command_execution", "command": "/bin/sh -lc 'pytest -q'"}),
            line(type="item.completed", item={"id": "i1", "type": "command_execution", "command": "/bin/sh -lc 'pytest -q'",
                                              "aggregated_output": "2 passed", "exit_code": 0}),
            line(type="item.completed", item={"id": "i2", "type": "file_change",
                                              "changes": [{"path": "/work/src/calc.py", "kind": "update"}]}),
            line(type="item.completed", item={"id": "i3", "type": "agent_message", "text": "Done."}),
            line(type="turn.completed", usage={"input_tokens": 100, "output_tokens": 20})])
        self.assertEqual(found, [
            ("note", "codex started"), ("tool", "$ /bin/sh -lc 'pytest -q'"), ("result", "exit 0: 2 passed"),
            ("tool", "edit src/calc.py"), ("say", "Done."), ("done", "turn finished, 100 tokens in, 20 out")])

    def test_a_command_is_shown_once_even_without_its_start_event(self):
        found = pairs([line(type="item.completed", item={"id": "i1", "type": "command_execution", "command": "ls",
                                                         "aggregated_output": "", "exit_code": 2})])
        self.assertEqual(found, [("tool", "$ ls"), ("error", "exit 2")])

    def test_the_failure_a_signed_out_cli_prints(self):
        found = pairs([
            line(type="error", message="Reconnecting... 2/5 (unexpected status 401 Unauthorized: Missing bearer)"),
            line(type="turn.failed", error={"message": "unexpected status 401 Unauthorized: Missing bearer"})])
        self.assertEqual([kind for kind, _ in found], ["note", "error"])
        self.assertIn("401", found[1][1])


class LiveFile(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-live-")
        self.dir = Path(self.temp.name)
        self.path = self.dir / "live" / ("attempt-" + "a" * 32 + ".jsonl")

    def tearDown(self):
        self.temp.cleanup()

    def kinds(self):
        return [event["k"] for event in live.read(self.path)["events"]]

    def test_output_may_arrive_in_any_pieces(self):
        data = ("\n".join([line(type="system", subtype="init"), line(type="assistant", message={"content": [
            {"type": "text", "text": "héllo"}]}), line(type="result", is_error=False)]) + "\n").encode()
        log = live.LiveLog(self.path, "claude")
        for start in range(0, len(data), 5):       # cuts a multi-byte character as well as lines
            log.write(data[start:start + 5])
        log.close()
        events = live.read(self.path)["events"]
        self.assertEqual([e["k"] for e in events], ["note", "note", "say", "done"])
        self.assertEqual(events[0]["x"], "claude started")
        self.assertEqual(events[2]["x"], "héllo")

    def test_a_last_line_without_a_newline_is_kept_when_the_run_ends(self):
        log = live.LiveLog(self.path)
        log.write(line(type="result", is_error=False).encode())
        self.assertEqual(self.kinds(), [])
        log.close()
        self.assertEqual(self.kinds(), ["done"])

    def test_a_flood_stops_at_a_cap_and_says_so(self):
        with mock.patch.object(live, "MAX_EVENTS", 5):
            log = live.LiveLog(self.path)
            for number in range(50):
                log.write((line(type="assistant", message={"content": [{"type": "text", "text": str(number)}]}) + "\n").encode())
            log.close()
        events = live.read(self.path)["events"]
        self.assertEqual([e["x"] for e in events], ["0", "1", "2", "3", "4", "output truncated"])

    def test_the_byte_cap_applies_too(self):
        with mock.patch.object(live, "MAX_BYTES", 300):
            log = live.LiveLog(self.path)
            for _ in range(20):
                log.write((line(type="assistant", message={"content": [{"type": "text", "text": "y" * 100}]}) + "\n").encode())
            log.close()
        self.assertEqual(self.kinds()[-1], "note")
        self.assertLess(os.path.getsize(self.path), 800)

    def test_a_line_that_never_ends_is_cut(self):
        with mock.patch.object(live, "MAX_LINE", 100):
            log = live.LiveLog(self.path)
            log.write(b"z" * 250)
            log.write(b"z" * 250)
            log.close()
        self.assertTrue(all(kind == "raw" for kind in self.kinds()))

    def test_tee_gives_a_sink_only_while_it_is_active(self):
        self.assertIsNone(live.sink())
        with live.tee(self.path, "agent"):
            sink = live.sink()
            self.assertIsInstance(sink, live.LiveLog)
            sink.close()
        self.assertIsNone(live.sink())
        self.assertEqual(self.kinds(), ["note"])

    def test_a_file_that_cannot_be_opened_just_means_no_live_view(self):
        blocked = self.dir / "blocked"
        blocked.write_text("a file where a directory should be")
        with live.tee(blocked / ("attempt-%s.jsonl" % ("b" * 32)), "agent"):
            self.assertIsNone(live.sink())

    def test_names_are_exactly_the_ones_the_pipeline_writes(self):
        for good in ("attempt-%s.jsonl" % ("a" * 32), "plan-0123abcd.jsonl", "tests-%s.jsonl" % ("f" * 64)):
            self.assertTrue(live.NAME.fullmatch(good), good)
        for bad in ("attempt-%s.jsonl\n" % ("a" * 32), "attempt-ABCDEF12.jsonl", "attempt-abc.jsonl", "attempt-%s.jsonl" % ("a" * 65),
                    "../attempt-%s.jsonl" % ("a" * 32), "other-%s.jsonl" % ("a" * 32), "attempt-%s.json" % ("a" * 32),
                    "attempt-%s.jsonl/x" % ("a" * 32)):
            self.assertFalse(live.NAME.fullmatch(bad), bad)


class Reading(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-live-")
        self.path = Path(self.temp.name) / ("attempt-%s.jsonl" % ("c" * 32))

    def tearDown(self):
        self.temp.cleanup()

    def put(self, *items, raw=None):
        with open(self.path, "ab") as handle:
            for kind, text in items:
                handle.write((json.dumps({"at": 1.0, "k": kind, "x": text}) + "\n").encode())
            if raw is not None:
                handle.write(raw)

    def test_no_file_is_nothing_yet(self):
        result = live.read(self.path, 7)
        self.assertEqual((result["events"], result["next"], result["age"], result["reset"], result["more"]), ([], 7, None, False, False))

    def test_a_reader_continues_where_it_stopped(self):
        self.put(("say", "one"), ("say", "two"))
        first = live.read(self.path)
        self.assertEqual([e["x"] for e in first["events"]], ["one", "two"])
        self.assertEqual(live.read(self.path, first["next"])["events"], [])
        self.put(("tool", "three"))
        later = live.read(self.path, first["next"])
        self.assertEqual([e["x"] for e in later["events"]], ["three"])
        self.assertLess(later["age"], 5)

    def test_a_line_still_being_written_waits_until_it_is_complete(self):
        self.put(("say", "one"), raw=b'{"at":1,"k":"say","x":"tw')
        first = live.read(self.path)
        self.assertEqual([e["x"] for e in first["events"]], ["one"])
        with open(self.path, "ab") as handle:
            handle.write(b'o"}\n')
        self.assertEqual([e["x"] for e in live.read(self.path, first["next"])["events"]], ["two"])

    def test_a_long_file_comes_in_pages(self):
        self.put(*[("say", str(n)) for n in range(25)])
        seen, offset, more = [], 0, True
        while more:
            page = live.read(self.path, offset, limit=10)
            self.assertLessEqual(len(page["events"]), 10)
            seen += [e["x"] for e in page["events"]]
            offset, more = page["next"], page["more"]
        self.assertEqual(seen, [str(n) for n in range(25)])

    def test_an_offset_past_the_end_starts_over(self):
        self.put(("say", "fresh"))
        result = live.read(self.path, 10_000)
        self.assertTrue(result["reset"])
        self.assertEqual([e["x"] for e in result["events"]], ["fresh"])
        self.assertTrue(live.read(self.path, -3)["reset"])

    def test_lines_that_are_not_events_are_skipped(self):
        self.put(("say", "good"), raw=b'not json\n[1]\n{"k": 5}\n{"x": "no kind"}\n')
        self.put(("say", "also good"))
        self.assertEqual([e["x"] for e in live.read(self.path)["events"]], ["good", "also good"])

    def test_one_line_longer_than_the_window_cannot_stall_the_reader(self):
        self.put(raw=b"x" * 300 + b"\n")
        self.put(("say", "after"))
        with mock.patch.object(live, "READ_BYTES", 64):
            seen, offset, more, rounds = [], 0, True, 0
            while more and rounds < 50:
                page = live.read(self.path, offset)
                seen += [e["x"] for e in page["events"]]
                offset, more, rounds = page["next"], page["more"], rounds + 1
        self.assertEqual(seen, ["after"])
        self.assertLess(rounds, 50)


class Pruning(unittest.TestCase):
    def test_the_newest_files_stay_and_other_files_are_left_alone(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            for number in range(5):
                path = directory / ("attempt-%032x.jsonl" % number)
                path.write_text("x")
                os.utime(path, (1000 + number, 1000 + number))
            (directory / "notes.txt").write_text("keep me")
            live.prune(directory, keep=2)
            self.assertEqual(sorted(p.name for p in directory.iterdir()),
                             ["attempt-%032x.jsonl" % 3, "attempt-%032x.jsonl" % 4, "notes.txt"])
            live.prune(directory / "missing", keep=1)      # no directory is no problem


SCRIPT = """
import json, os, time
print(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "first"}]}}), flush=True)
while not os.path.exists(GO):
    time.sleep(0.02)
print(json.dumps({"type": "result", "is_error": False}), flush=True)
"""


class Streaming(unittest.TestCase):
    """The events are in the file while the command is still running, not when it ends."""
    sandboxed = False

    def setUp(self):
        if self.sandboxed and SANDBOX is None:
            if REQUIRED:
                self.fail("sandbox required but unavailable")
            self.skipTest("no usable bubblewrap")
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-stream-")
        self.work = Path(self.temp.name) / "work"
        self.work.mkdir()
        self.path = Path(self.temp.name) / "live" / ("attempt-%s.jsonl" % ("d" * 32))

    def tearDown(self):
        if hasattr(self, "temp"):
            self.temp.cleanup()

    def run_in_thread(self, runner, argv, results, timeout=60):
        def target():
            with live.tee(self.path, "agent"):
                results.append(runner.run(argv, cwd=self.work, timeout=timeout))
        thread = threading.Thread(target=target)
        thread.start()
        return thread

    def wait_for(self, text, thread):
        deadline = time.time() + 30
        while time.time() < deadline:
            if text in [e["x"] for e in live.read(self.path)["events"]]:
                return True
            time.sleep(0.02)
        return False

    def test_output_is_visible_before_the_command_ends(self):
        runner = SANDBOX if self.sandboxed else PlainRunner()
        go = (Path("/work") if self.sandboxed else self.work) / "go"
        python = "/usr/bin/python3" if self.sandboxed else sys.executable
        results = []
        thread = self.run_in_thread(runner, [python, "-c", SCRIPT.replace("GO", repr(str(go)))], results)
        try:
            self.assertTrue(self.wait_for("first", thread), "the first event never reached the file")
            self.assertTrue(thread.is_alive())          # the command is still waiting for the go file
        finally:
            (self.work / "go").write_text("go")
            thread.join(60)
        code, output = results[0]
        self.assertEqual(code, 0)
        self.assertIn('"first"', output)                 # the caller still gets the output, as before
        self.assertEqual([e["k"] for e in live.read(self.path)["events"]], ["note", "say", "done"])

    def test_a_command_that_times_out_leaves_what_it_printed(self):
        runner = SANDBOX if self.sandboxed else PlainRunner()
        python = "/usr/bin/python3" if self.sandboxed else sys.executable
        script = SCRIPT.replace("GO", repr("/nonexistent/never"))
        with live.tee(self.path, "agent"):
            code, output = runner.run([python, "-c", script], cwd=self.work, timeout=2)
        self.assertEqual((code, output), (124, "timed out"))
        self.assertIn("first", [e["x"] for e in live.read(self.path)["events"]])

    def test_without_a_tee_nothing_is_written(self):
        runner = SANDBOX if self.sandboxed else PlainRunner()
        python = "/usr/bin/python3" if self.sandboxed else sys.executable
        (self.work / "go").write_text("go")
        go = Path("/work/go") if self.sandboxed else self.work / "go"
        code, _ = runner.run([python, "-c", SCRIPT.replace("GO", repr(str(go)))], cwd=self.work, timeout=30)
        self.assertEqual(code, 0)
        self.assertFalse(self.path.exists())

    def test_a_broken_sink_does_not_change_the_result(self):
        class FailsToWrite:
            def write(self, chunk):
                raise RuntimeError("disk full")

            def close(self):
                raise RuntimeError("still broken")

        class FailsToClose:
            def write(self, chunk):
                pass

            def close(self):
                raise RuntimeError("still broken")
        runner = SANDBOX if self.sandboxed else PlainRunner()
        python = "/usr/bin/python3" if self.sandboxed else sys.executable
        (self.work / "go").write_text("go")
        go = Path("/work/go") if self.sandboxed else self.work / "go"
        for sink in (FailsToWrite, FailsToClose):
            with mock.patch.object(live, "sink", lambda: sink()):
                code, output = runner.run([python, "-c", SCRIPT.replace("GO", repr(str(go)))], cwd=self.work, timeout=30)
            self.assertEqual(code, 0)
            self.assertIn('"first"', output)


class StreamingInSandbox(Streaming):
    sandboxed = True


class Agents(unittest.TestCase):
    """The adapters, run against the stand-in CLIs, put the agent's activity in the file."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-agent-live-")
        self.root = Path(self.temp.name)
        self.work, self.login = self.root / "work", self.root / "login"
        self.work.mkdir()
        self.login.mkdir()
        self.path = self.root / "live" / ("attempt-%s.jsonl" % ("e" * 32))

    def tearDown(self):
        self.temp.cleanup()

    def events(self):
        return [(e["k"], e["x"]) for e in live.read(self.path)["events"]]

    def test_claude_stream_events_reach_the_file_and_the_result_is_unchanged(self):
        adapter = ClaudeAdapter(PlainRunner(), binary=STUB_CLAUDE, config_dir=self.login, allow_unsandboxed=True)
        with live.tee(self.path, "claude"):
            result = adapter.run(self.work, task_id="mul", attempt=1, prompt="add mul", timeout=30, feedback=None)
        self.assertEqual(result.status, "ok")
        found = self.events()
        self.assertEqual(found[0], ("note", "claude started"))
        self.assertIn(("note", "claude started · fake-model"), found)
        self.assertIn(("say", "I will add mul to src/calc.py."), found)
        self.assertIn(("tool", "edit src/calc.py"), found)
        self.assertIn(("result", "The file src/calc.py has been updated."), found)
        self.assertEqual(found[-1][0], "done")

    def test_the_plain_json_mode_still_works_and_shows_less(self):
        adapter = ClaudeAdapter(PlainRunner(), binary=STUB_CLAUDE, config_dir=self.login, allow_unsandboxed=True, stream=False)
        with live.tee(self.path, "claude"):
            result = adapter.run(self.work, task_id="mul", attempt=1, prompt="add mul", timeout=30, feedback=None)
        self.assertEqual(result.status, "ok")
        self.assertEqual([kind for kind, _ in self.events() if kind in ("say", "tool", "result")], [])

    def test_a_failed_claude_run_ends_with_an_error_event(self):
        adapter = ClaudeAdapter(PlainRunner(), binary=STUB_CLAUDE, config_dir=self.login, allow_unsandboxed=True)
        with live.tee(self.path, "claude"):
            result = adapter.run(self.work, task_id="mul", attempt=1, prompt="QUOTA", timeout=30, feedback=None)
        self.assertEqual(result.status, "quota_exhausted")
        self.assertEqual(self.events()[-1][0], "error")

    def test_codex_events_reach_the_file(self):
        adapter = CodexAdapter(PlainRunner(), binary=STUB_CODEX, config_dir=self.login, allow_unsandboxed=True)
        with live.tee(self.path, "codex"):
            result = adapter.run(self.work, task_id="mul", attempt=1, prompt="add mul", timeout=30, feedback=None)
        self.assertEqual(result.status, "ok")
        found = self.events()
        self.assertIn(("note", "codex started"), found)
        self.assertIn(("say", "Looking at the repository."), found)
        self.assertIn(("tool", "$ ls"), found)
        self.assertEqual(found[-1][0], "done")

    def test_a_signed_out_codex_shows_why(self):
        adapter = CodexAdapter(PlainRunner(), binary=STUB_CODEX, config_dir=self.login, allow_unsandboxed=True)
        with live.tee(self.path, "codex"):
            result = adapter.run(self.work, task_id="mul", attempt=1, prompt="LOGIN", timeout=30, feedback=None)
        self.assertEqual(result.status, "auth_expired")
        self.assertEqual(self.events()[-1][0], "error")
        self.assertIn("401", self.events()[-1][1])


if __name__ == "__main__":
    unittest.main()
