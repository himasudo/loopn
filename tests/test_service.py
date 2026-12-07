"""`loopn service`: the systemd user unit, with systemctl and gh stood in for."""
import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

from loopn import cli, service


class Systemd:
    """Records the commands the service code runs and answers like systemctl and gh would."""

    def __init__(self, active="active", gh_token=b"gho_fromgh\n", fail=()):
        self.calls, self.active, self.gh_token, self.fail = [], active, gh_token, set(fail)

    def __call__(self, argv, **kw):
        self.calls.append(list(argv))
        if argv[0].endswith("gh"):
            return types.SimpleNamespace(returncode=0 if self.gh_token else 1, stdout=self.gh_token, stderr=b"")
        verb = argv[2]
        if verb in self.fail:
            return types.SimpleNamespace(returncode=1, stdout=b"Failed to connect to bus", stderr=b"")
        if verb == "is-active":
            return types.SimpleNamespace(returncode=0, stdout=self.active.encode(), stderr=b"")
        return types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")


def which(found=("systemctl", "gh")):
    return lambda name: "/usr/bin/" + name if name in found else None


class Service(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-service-")
        self.root = Path(self.temp.name)
        patcher = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.root / "config"),
                                               "PATH": "/usr/local/bin:/usr/bin:/bin"})
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(service.TOKEN_ENV, None)
        os.environ.pop("GITHUB_TOKEN", None)
        self.config = {"project": {"name": "Calc App", "repository": "acme/calc"},
                       "path": self.root / "my project" / "loopn.toml"}

    def tearDown(self):
        self.temp.cleanup()

    def test_the_unit_is_named_after_the_project(self):
        files = service.paths(self.config)
        self.assertEqual(files["name"], "loopn-calc-app.service")
        self.assertEqual(files["unit"], self.root / "config" / "systemd" / "user" / "loopn-calc-app.service")
        self.assertEqual(files["env"], self.root / "config" / "loopn" / "loopn-calc-app.env")

    def test_install_writes_the_unit_and_a_private_env_file_then_starts_it(self):
        run = Systemd()
        said = service.install(self.config, port=8470, python="/opt/py/bin/python3", run=run, which=which())
        files = service.paths(self.config)
        unit = files["unit"].read_text()
        self.assertIn("WorkingDirectory=%s\n" % (self.root / "my project").resolve(), unit)
        self.assertIn('ExecStart=/bin/sh -c "export GITHUB_TOKEN=\\"$$(/usr/bin/gh auth token)\\" && exec \\"$$0\\" '
                      '\\"$$@\\"" /opt/py/bin/python3 -m loopn.cli --config', unit)
        self.assertIn("up --port 8470", unit)
        self.assertIn("Environment=PATH=/usr/local/bin:/usr/bin:/bin", unit)
        self.assertIn("Restart=on-failure", unit)
        self.assertIn("WantedBy=default.target", unit)
        self.assertNotIn("gho_fromgh", unit)
        env = service.read_env(files["env"])
        self.assertEqual(set(env), {service.TOKEN_ENV})                   # the GitHub token is not written anywhere
        self.assertGreaterEqual(len(env[service.TOKEN_ENV]), 24)
        self.assertEqual(files["env"].stat().st_mode & 0o777, 0o600)
        self.assertEqual([c for c in run.calls if c[0] == "systemctl"],
                         [["systemctl", "--user", "daemon-reload"],
                          ["systemctl", "--user", "enable", "--now", "loopn-calc-app.service"]])
        self.assertIn("dashboard: http://127.0.0.1:8470/#token=%s" % env[service.TOKEN_ENV], said)
        self.assertTrue(any("loginctl enable-linger" in line for line in said))

    def test_installing_again_keeps_the_dashboard_address(self):
        service.install(self.config, port=8470, run=Systemd(), which=which())
        first = service.read_env(service.paths(self.config)["env"])[service.TOKEN_ENV]
        service.install(self.config, port=8470, run=Systemd(), which=which())
        self.assertEqual(service.read_env(service.paths(self.config)["env"])[service.TOKEN_ENV], first)

    def test_save_token_writes_the_github_token_into_the_env_file_instead(self):
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "ghp_secret"}):
            service.install(self.config, port=9000, save_token=True, start=False, run=Systemd(), which=which(("systemctl",)))
        files = service.paths(self.config)
        self.assertEqual(service.read_env(files["env"])["GITHUB_TOKEN"], "ghp_secret")
        self.assertNotIn("auth token", files["unit"].read_text())
        self.assertNotIn("ghp_secret", files["unit"].read_text())

    def test_what_install_refuses(self):
        with self.assertRaisesRegex(service.ServiceError, "systemd is not available"):
            service.install(self.config, port=1, run=Systemd(), which=which(()))
        with self.assertRaisesRegex(service.ServiceError, "gh\\) .* not installed"):
            service.install(self.config, port=1, run=Systemd(), which=which(("systemctl",)))
        with self.assertRaisesRegex(service.ServiceError, "gives no token"):
            service.install(self.config, port=1, run=Systemd(gh_token=b""), which=which())
        with self.assertRaisesRegex(service.ServiceError, "it is not set"):
            service.install(self.config, port=1, save_token=True, run=Systemd(), which=which())
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "a\nEVIL=1"}):
            with self.assertRaisesRegex(service.ServiceError, "line break"):
                service.install(self.config, port=1, save_token=True, run=Systemd(), which=which())
        with self.assertRaisesRegex(service.ServiceError, "token_env"):
            service.install({**self.config, "github": {"token_env": "X; rm"}}, port=1, run=Systemd(), which=which())
        with self.assertRaisesRegex(service.ServiceError, "daemon-reload failed"):
            service.install(self.config, port=1, run=Systemd(fail={"daemon-reload"}), which=which())

    def test_status_and_uninstall(self):
        self.assertIn("is not installed", service.status(self.config, run=Systemd())[0])
        service.install(self.config, port=8471, run=Systemd(), which=which())
        token = service.read_env(service.paths(self.config)["env"])[service.TOKEN_ENV]
        said = service.status(self.config, run=Systemd(active="active"))
        self.assertEqual(said[0], "loopn-calc-app.service: active")
        self.assertIn("dashboard: http://127.0.0.1:8471/#token=%s" % token, said)
        run = Systemd()
        said = service.uninstall(self.config, run=run)
        self.assertIn(["systemctl", "--user", "disable", "--now", "loopn-calc-app.service"], run.calls)
        self.assertFalse(service.paths(self.config)["unit"].exists())
        self.assertFalse(service.paths(self.config)["env"].exists())
        self.assertEqual(len(said), 2)
        self.assertIn("is not installed", service.uninstall(self.config, run=Systemd())[0])

    def test_systemd_reads_the_command_as_it_was_meant(self):
        """$ and % mean something to systemd, so they are doubled; a path with spaces stays one argument."""
        self.assertEqual(service._quote("/a b/c"), '"/a b/c"')
        self.assertEqual(service._quote("50%"), "50%%")
        self.assertEqual(service._quote("$HOME"), "$$HOME")
        self.assertEqual(service._quote('say "hi"'), '"say \\"hi\\""')

    @unittest.skipUnless(Path("/usr/bin/systemd-analyze").exists(), "systemd-analyze is not installed")
    def test_systemd_accepts_the_unit(self):
        service.install(self.config, port=8470, start=False, run=Systemd(), which=which())
        unit = service.paths(self.config)["unit"]
        proc = subprocess.run(["systemd-analyze", "--user", "verify", str(unit)], stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True)
        problems = [line for line in proc.stdout.splitlines() if unit.name in line and "not executable" not in line
                    and "No such file" not in line]
        self.assertEqual(problems, [])



class InstallGuard(unittest.TestCase):
    """`loopn service install` will not start a second controller beside one that is running, but the last heartbeat
    of a controller that was killed outright does not stand in its way."""

    def install(self, controller):
        store = types.SimpleNamespace(controller=lambda: controller)
        args = types.SimpleNamespace(action="install", port=8470, save_token=False, no_start=True)
        with mock.patch.object(service, "install", return_value=["installed"]) as install, \
                contextlib.redirect_stdout(io.StringIO()):
            cli.cmd_service(store, {"serve": {}}, args)
        return install

    def test_a_running_controller_is_refused_a_stale_heartbeat_is_not(self):
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        with self.assertRaisesRegex(SystemExit, "a controller is running now \\(pid %d\\)" % other.pid):
            self.install({"owner": "x", "pid": other.pid, "at": time.time()})
        self.install({"owner": "x", "pid": other.pid, "at": time.time() - 60}).assert_called_once()
        other.kill()
        other.wait()
        self.install({"owner": "x", "pid": other.pid, "at": time.time()}).assert_called_once()
        self.install(None).assert_called_once()

if __name__ == "__main__":
    unittest.main()
