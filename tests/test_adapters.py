import unittest

from loopn.adapters import (AdapterError, AdapterMalformedResult, AdapterRequest, AdapterTimeout,
                            AgentAdapter, MockAdapter, MockOutcome, codex_stream)

GOOD_STREAM, GOOD_REPORT = codex_stream()


def req(timeout=10, task="t1"):
    return AdapterRequest(task, "do it", timeout)


def outcome(stream=GOOD_STREAM, report=GOOD_REPORT, **kw):
    return MockOutcome(stream, report, **kw)


def report(**fields):
    base = dict(status="ready", summary="s", risks=[], tests_reported=[])
    base.update(fields)
    import json
    return json.dumps({k: v for k, v in base.items() if v is not None}).encode()


class AdapterTests(unittest.TestCase):
    def test_success_is_deterministic_and_advisory(self):
        outs = [MockOutcome(*codex_stream("ready", "ok", ["r"], ["t"]))]
        a, b = MockAdapter(outs), MockAdapter(outs)
        ra, rb = a.run(req()), b.run(req())
        self.assertEqual(ra, rb)
        self.assertEqual((ra.status, ra.summary, ra.risks, ra.tests_reported), ("ready", "ok", ("r",), ("t",)))
        self.assertEqual(ra.provenance, "agent_reported")
        self.assertIsInstance(a, AgentAdapter)
        self.assertEqual(a.requests[0].task_id, "t1")

    def test_default_script_succeeds_once_then_exhausts(self):
        a = MockAdapter()
        a.run(req())
        with self.assertRaises(AdapterError):
            a.run(req())

    def test_scripted_failure(self):
        with self.assertRaisesRegex(AdapterError, "boom"):
            MockAdapter([MockOutcome(error="boom")]).run(req())

    def test_agent_failed_status_is_reported_not_raised(self):
        r = MockAdapter([MockOutcome(*codex_stream("failed", "nope"))]).run(req())
        self.assertEqual(r.status, "failed")

    def test_timeout(self):
        with self.assertRaises(AdapterTimeout):
            MockAdapter([outcome(elapsed=11)]).run(req(10))
        MockAdapter([outcome(elapsed=10)]).run(req(10))  # boundary is inclusive

    def test_timeout_wins_over_scripted_error(self):
        with self.assertRaises(AdapterTimeout):
            MockAdapter([MockOutcome(error="x", elapsed=99)]).run(req(1))

    def test_malformed_results(self):
        cases = {
            "nonzero exit": outcome(exit_code=1),
            "empty stream": outcome(stream=b""),
            "not json": outcome(stream=b"garbage"),
            "no completion": outcome(stream=GOOD_STREAM.rsplit(b"\n", 1)[0]),
            "duplicate field": outcome(report=b'{"status":"ready","status":"failed","summary":"s","risks":[],"tests_reported":[]}'),
            "missing field": outcome(report=report(risks=None)),
            "bad status": outcome(report=report(status="great")),
            "empty summary": outcome(report=report(summary=" ")),
            "extra field": outcome(report=report(x=1)),
            "report not json": outcome(report=b"nope"),
            "error item": outcome(stream=GOOD_STREAM.replace(b"agent_message", b"error")),
            "unknown event": outcome(stream=GOOD_STREAM + b'\n{"type":"mystery"}'),
            "oversize report": outcome(report=b"x" * 70000),
        }
        for name, case in cases.items():
            with self.subTest(name), self.assertRaises(AdapterMalformedResult):
                MockAdapter([case]).run(req())

    def test_request_validation(self):
        for args in (("", "p", 1), ("t", 1, 1), ("t", "p", 0), ("t", "p", float("inf")), ("t", "p", "x")):
            with self.subTest(args), self.assertRaises(ValueError):
                AdapterRequest(*args)
        with self.assertRaises(TypeError):
            MockAdapter().run("not a request")

    def test_interface_is_abstract(self):
        with self.assertRaises(TypeError):
            AgentAdapter()


if __name__ == "__main__":
    unittest.main()
