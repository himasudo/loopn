"""The bubblewrap sandbox: what a process inside it can and cannot do.

Skipped where bubblewrap cannot run. With LOOPN_REQUIRE_SANDBOX=1 (set in CI
and for runs on the dev VM) a missing sandbox is a failure, not a skip.
"""
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import unittest

from loopn.sandbox import BwrapRunner, SandboxUnavailable

from support import MUL, PipelineCase

try:
    RUNNER, WHY = BwrapRunner(), ""
except SandboxUnavailable as exc:
    RUNNER, WHY = None, str(exc)
REQUIRED = os.environ.get("LOOPN_REQUIRE_SANDBOX") == "1"

PY = "/usr/bin/python3"


def landlock_network():
    code, _ = RUNNER.run(["true"], cwd=tempfile.gettempdir(), timeout=20, network="https")
    return code == 0


class SandboxCase(unittest.TestCase):
    def setUp(self):
        if RUNNER is None:
            if REQUIRED:
                self.fail("sandbox required but unavailable: " + WHY)
            self.skipTest("no usable bubblewrap: " + WHY)
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-sbx-")
        self.work = Path(self.temp.name) / "work"
        self.work.mkdir()
        self.outside = Path(self.temp.name) / "outside-secret.txt"
        self.outside.write_text("host secret")

    def tearDown(self):
        if RUNNER is not None:
            self.temp.cleanup()

    def sh(self, script, **kw):
        return RUNNER.run(["/bin/sh", "-c", script], cwd=self.work, timeout=kw.pop("timeout", 30), **kw)

    def py(self, script, **kw):
        return RUNNER.run([PY, "-c", script], cwd=self.work, timeout=kw.pop("timeout", 30), **kw)


class FileSystem(SandboxCase):
    def test_workspace_is_mounted_at_work_and_writable(self):
        (self.work / "in.txt").write_text("from host")
        code, out = self.sh("pwd; cat in.txt; echo made-inside > out.txt")
        self.assertEqual((code, out.split()), (0, ["/work", "from", "host"]))
        self.assertEqual((self.work / "out.txt").read_text().strip(), "made-inside")

    def test_host_files_outside_the_workspace_are_not_visible(self):
        code, out = self.sh("cat %s; ls /home; ls %s" % (self.outside, Path.home()))
        self.assertNotEqual(code, 0)
        self.assertNotIn("host secret", out)
        self.assertEqual(self.sh("ls /home")[1].split(), ["agent"])

    def test_host_tmp_is_not_shared(self):
        marker = Path(tempfile.gettempdir()) / ("loopn-marker-%d" % os.getpid())
        marker.write_text("x")
        try:
            self.assertNotIn(marker.name, self.sh("ls /tmp")[1])
            self.sh("echo leaked > /tmp/from-sandbox-%d" % os.getpid())
            self.assertFalse((Path(tempfile.gettempdir()) / ("from-sandbox-%d" % os.getpid())).exists())
        finally:
            marker.unlink()

    def test_system_and_root_are_read_only(self):
        for target in ("/usr/bin/planted", "/etc/planted", "/planted", "/etc/passwd"):
            code, _ = self.sh("echo x >> %s" % target)
            self.assertNotEqual(code, 0, target)

    def test_read_only_workspace_for_planning(self):
        (self.work / "in.txt").write_text("data")
        code, out = self.sh("cat in.txt; echo x > new.txt", writable=False)
        self.assertNotEqual(code, 0)
        self.assertIn("data", out)
        self.assertFalse((self.work / "new.txt").exists())

    def test_extra_binds(self):
        tools = Path(self.temp.name) / "tools"
        login = Path(self.temp.name) / "login"
        tools.mkdir()
        login.mkdir()
        (tools / "t.txt").write_text("tool")
        code, out = self.sh("cat %s/t.txt; echo token > /home/agent/.cfg/seen; echo x > %s/t.txt" % (tools, tools),
                            ro=[tools], rw=[(login, "/home/agent/.cfg")])
        self.assertNotEqual(code, 0)                                # the read-only bind refused the write
        self.assertIn("tool", out)
        self.assertEqual((login / "seen").read_text().strip(), "token")
        self.assertEqual((tools / "t.txt").read_text(), "tool")

    def test_symlink_out_of_the_workspace_leads_nowhere(self):
        os.symlink(str(self.outside), self.work / "link")
        code, out = self.sh("cat link")
        self.assertNotEqual(code, 0)
        self.assertNotIn("host secret", out)


class Environment(SandboxCase):
    def test_host_environment_is_not_inherited(self):
        os.environ["LOOPN_TEST_SECRET"] = "ghp_should_not_leak"
        try:
            code, out = self.sh("env")
        finally:
            del os.environ["LOOPN_TEST_SECRET"]
        self.assertEqual(code, 0)
        self.assertNotIn("ghp_should_not_leak", out)
        self.assertIn("HOME=/home/agent", out)

    def test_given_environment_and_stdin_arrive(self):
        code, out = self.sh("echo $GREETING; cat", env={"GREETING": "hello"}, stdin="from stdin")
        self.assertEqual((code, out.split()), (0, ["hello", "from", "stdin"]))

    def test_cannot_see_or_signal_host_processes(self):
        code, out = self.sh("ls /proc | grep -c '^[0-9]'; kill -0 %d" % os.getpid())
        self.assertNotEqual(code, 0)
        self.assertLess(int(out.split()[0]), 10)

    def test_cannot_create_a_nested_user_namespace(self):
        code, _ = self.sh("unshare -Ur true")
        self.assertNotEqual(code, 0)

    def test_timeout_kills_every_process(self):
        marker = "loopn-sleeper-%d" % os.getpid()
        code, _ = RUNNER.run(["/bin/bash", "-c", "(exec -a %s sleep 300) & (exec -a %s sleep 300) & wait"
                              % (marker, marker)], cwd=self.work, timeout=2)
        self.assertEqual(code, 124)
        left = subprocess.run(["pgrep", "-f", marker], stdout=subprocess.PIPE).stdout.split()
        self.assertEqual(left, [])

    @unittest.skipIf(os.geteuid() == 0, "RLIMIT_NPROC does not bind root, so the cap cannot be seen as uid 0 "
                                      "(`loopn doctor` reports running as root)")
    def test_process_count_is_capped(self):
        script = ("import os, sys\nn = 0\ntry:\n    while n < 5000:\n        pid = os.fork()\n"
                  "        if pid == 0:\n            import time; time.sleep(20); os._exit(0)\n        n += 1\n"
                  "except OSError:\n    pass\nprint(n)\nos.killpg(0, 9) if False else None\n")
        code, out = self.py(script, timeout=25)
        self.assertLess(int(out.strip().splitlines()[-1]), 2100)


class Network(SandboxCase):
    def listener(self):
        """A local port that records what connects to it. It is closed, and the thread waiting on it ended, at cleanup."""
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(5)
        accepted = []

        def accept():
            try:
                accepted.append(server.accept())
            except OSError:         # closed before anything came
                pass

        def stop():
            try:
                server.shutdown(socket.SHUT_RDWR)      # wakes the thread that waits in accept()
            except OSError:
                pass
            server.close()
            thread.join(5)
            for connection, _ in accepted:
                connection.close()

        thread = threading.Thread(target=accept, daemon=True)
        thread.start()
        self.addCleanup(stop)
        return server.getsockname()[1], accepted

    CONNECT = ("import socket, sys\ntry:\n    socket.create_connection(('127.0.0.1', %d), timeout=3)\n"
               "    print('connected')\nexcept OSError as exc:\n    print('refused', type(exc).__name__)\n")

    def test_no_network_by_default(self):
        port, accepted = self.listener()
        code, out = self.py(self.CONNECT % port)
        self.assertIn("refused", out)
        self.assertEqual(accepted, [])
        self.assertEqual(self.sh("ls /sys/class/net 2>/dev/null | grep -v '^lo$' | wc -l")[1].strip(), "0")

    def test_https_mode_allows_only_port_443(self):
        if not landlock_network():
            if REQUIRED:
                self.fail("Landlock network rules are required but unavailable")
            self.skipTest("kernel has no Landlock network rules")
        port, accepted = self.listener()
        code, out = self.py(self.CONNECT % port, network="https")
        self.assertIn("refused PermissionError", out)
        self.assertEqual(accepted, [])

    def test_https_mode_fails_closed_without_landlock(self):
        if landlock_network():
            self.skipTest("Landlock network rules are available here")
        code, out = self.sh("echo ran", network="https")
        self.assertEqual(code, 126)
        self.assertNotIn("ran\n", out)


class VerifierInSandbox(PipelineCase):
    """The whole pipeline with test commands running inside the sandbox."""

    def setUp(self):
        if RUNNER is None:
            if REQUIRED:
                self.fail("sandbox required but unavailable: " + WHY)
            self.skipTest("no usable bubblewrap: " + WHY)
        super().setUp()

    def tearDown(self):
        if RUNNER is not None:
            super().tearDown()

    def test_tests_run_in_the_sandbox_and_the_task_is_published(self):
        self.approve()
        pipeline = self.pipeline({"mul": [{"files": {"src/calc.py": MUL}}]})
        pipeline.runner = RUNNER
        self.assertEqual(pipeline.run(), "waiting")
        self.assertEqual(self.attempt()["stage"], "PUBLISHED")

    def test_code_under_test_cannot_reach_the_network_or_the_host(self):
        self.approve()
        probe = MUL + ("\nimport socket\ntry:\n    socket.create_connection(('1.1.1.1', 443), timeout=2)\n"
                       "    raise SystemExit('network reachable from tests')\nexcept OSError:\n    pass\n"
                       "import os\nassert os.listdir('/home') == ['agent'], os.listdir('/home')\n")
        pipeline = self.pipeline({"mul": [{"files": {"src/calc.py": probe}}]})
        pipeline.runner = RUNNER
        self.assertEqual(pipeline.run(), "waiting")
        self.assertEqual(self.attempt()["stage"], "PUBLISHED")   # the probe's own checks passed inside


if __name__ == "__main__":
    unittest.main()
