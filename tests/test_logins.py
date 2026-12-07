"""Signing a login in from the dashboard: the CLI's own sign-in, adding and removing an account in loopn.toml, and a
running controller taking the new agents on. The stand-in CLIs sign in the way the real ones do."""
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import tomllib
import types
import unittest
from unittest import mock

from loopn import Store, logins, settings
from loopn.adapters import MockAdapter
from loopn.adapters.base import AUTH_EXPIRED
from loopn.agents import Fleet
from loopn.cli import load_config
from loopn.limits import LimitWatch
from loopn.logins import LoginError, LoginRun, Logins
from loopn.settings import Refused, add_account, hot_apply, plan_account, remove_account

from test_server import TOKEN, ServerCase

HERE = Path(__file__).parent
CLAUDE, CODEX = HERE / "fake_claude" / "claude", HERE / "fake_codex" / "codex"

CONFIG = """\
# Loopn for acme/calc
[project]
name = "Calc"
repository = "acme/calc"

[agents.claude-plan]       # plans
kind = "claude"
model = "opus"
binary = "{claude}"

[agents.codex-plan]
kind = "codex"
model = "gpt-big"
effort = "high"
binary = "{codex}"

[agents.codex-work]
kind = "codex"
model = "gpt-small"
binary = "{codex}"

# Who implements, in order.
[routing]
order = ["codex-work", "claude-plan"]

[planner]
agents = ["claude-plan", "codex-plan"]

[tester]
agents = ["codex-work"]

[policy]
remote = "/nowhere/calc.git"
base = "main"
test_command = ["true"]
required_checks = ["ci"]
""".format(claude=CLAUDE, codex=CODEX)


def wait(check, seconds=20):
    deadline = time.time() + seconds
    while time.time() < deadline:
        value = check()
        if value:
            return value
        time.sleep(0.05)
    raise AssertionError("timed out")


class Folders(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-logins-")
        self.root = Path(self.temp.name)
        patcher = mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(self.root / "data")})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.temp.cleanup)

    def folder(self, name="codex-new"):
        return logins.logins_root() / name


class Running(Folders):
    """One sign-in, from the CLI's first line to the login being there."""

    def begin(self, kind, folder=None, **kw):
        folder = folder or self.folder("%s-new" % kind)
        run = LoginRun(kind, CLAUDE if kind == "claude" else CODEX, folder, account="%s-new" % kind, purpose="add",
                       created=not folder.exists(), **kw)
        self.addCleanup(lambda: run.state == "waiting" and run.cancel())
        return run.start()

    def test_codex_shows_its_link_and_code_and_finishes_when_approved(self):
        done = []
        run = self.begin("codex", after=lambda run: done.append(run.id) or {"agents": ["x"]})
        wait(lambda: run.code)
        view = run.view()
        self.assertEqual((view["link"], view["code"], view["state"]), ("https://auth.openai.com/codex/device", "TEST-12345",
                                                                       "waiting"))
        self.assertFalse(view["can_paste"])
        self.assertEqual(oct(run.folder.stat().st_mode & 0o777), "0o700")
        (run.folder / "APPROVED").touch()
        wait(lambda: run.state == "done")
        self.assertEqual((run.view()["result"], done), ({"agents": ["x"]}, [run.id]))
        self.assertTrue((run.folder / "auth.json").exists())

    def test_a_denied_codex_sign_in_fails_with_what_the_cli_said_and_leaves_no_folder(self):
        run = self.begin("codex")
        wait(lambda: run.code)
        (run.folder / "DENIED").touch()
        wait(lambda: run.state == "failed")
        self.assertIn("denied", run.message)
        self.assertFalse(run.folder.exists())

    def test_claude_takes_the_pasted_code(self):
        run = self.begin("claude")
        wait(lambda: run.link)
        self.assertEqual(run.link, "https://claude.ai/oauth/authorize?z-test-link")
        self.assertTrue(run.view()["can_paste"])
        with self.assertRaises(LoginError):
            run.paste("two words")
        run.paste("  good-code#state\n")
        with self.assertRaisesRegex(LoginError, "given already|not waiting"):
            run.paste("good-code#state")
        wait(lambda: run.state == "done")
        self.assertTrue((run.folder / ".credentials.json").exists())

    def test_a_wrong_claude_code_fails_with_the_cli_s_words(self):
        run = self.begin("claude")
        wait(lambda: run.link)
        run.paste("expired-code")
        wait(lambda: run.state == "failed")
        self.assertTrue(run.message.startswith("Couldn't log in: That code wasn't accepted"), run.message)

    def test_claude_finishes_by_itself_when_the_browser_came_back_here(self):
        folder = self.folder("claude-auto")
        folder.mkdir(parents=True)
        (folder / "AUTO").touch()
        run = self.begin("claude", folder=folder)
        wait(lambda: run.state == "done")
        self.assertTrue(folder.exists())              # it was there before: it is never removed

    def test_a_cli_that_says_yes_but_leaves_no_login_fails(self):
        folder = self.folder("claude-none")
        folder.mkdir(parents=True)
        (folder / "NO-LOGIN").touch()
        run = self.begin("claude", folder=folder)
        wait(lambda: run.link)
        run.paste("good-code#state")
        wait(lambda: run.state == "failed")
        self.assertIn("says there is no login", run.message)

    def test_signed_in_but_the_next_step_failed_keeps_the_login(self):
        def after(run):
            raise RuntimeError("loopn.toml was not changed: no")
        run = self.begin("codex", after=after)
        wait(lambda: run.code)
        (run.folder / "APPROVED").touch()
        wait(lambda: run.state == "failed")
        self.assertEqual(run.message, "signed in, but loopn.toml was not changed: no")
        self.assertTrue((run.folder / "auth.json").exists())

    def test_cancel_and_expiry_stop_the_cli(self):
        run = self.begin("codex")
        wait(lambda: run.code)
        run.cancel()
        wait(lambda: run.state == "cancelled")
        self.assertIsNotNone(run.process.poll())
        self.assertFalse(run.folder.exists())
        with self.assertRaises(LoginError):
            run.cancel()
        late = self.begin("codex", folder=self.folder("codex-late"), timeout=1)
        wait(lambda: late.state == "expired")
        self.assertIn("not finished in time", late.message)

    def test_the_cli_gets_its_folder_and_no_browser(self):
        with mock.patch.dict(os.environ, {"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0", "GITHUB_TOKEN": "ghp_x",
                                          "LOOPN_SERVE_TOKEN": "t", "HTTPS_PROXY": "http://proxy:3128", "LANG": "C.UTF-8"}):
            env = logins.login_env("codex", "/x/y")
        self.assertEqual(env["CODEX_HOME"], "/x/y")
        for key in ("DISPLAY", "WAYLAND_DISPLAY", "GITHUB_TOKEN", "LOOPN_SERVE_TOKEN", "CLAUDE_CONFIG_DIR"):
            self.assertNotIn(key, env)
        self.assertEqual((env["HTTPS_PROXY"], env["LANG"], env["HOME"]), ("http://proxy:3128", "C.UTF-8", os.environ["HOME"]))
        self.assertTrue(env["BROWSER"].endswith("true"))
        self.assertEqual(logins.command("claude", "/bin/c"), ["/bin/c", "auth", "login", "--claudeai"])
        with self.assertRaises(LoginError):
            logins.command("mock", "/bin/m")

    def test_only_a_folder_loopn_made_is_ever_removed(self):
        mine, other = self.folder("codex-gone"), self.root / "elsewhere"
        mine.mkdir(parents=True)
        other.mkdir()
        logins.forget(mine)
        logins.forget(other)
        logins.forget(logins.logins_root())
        self.assertEqual((mine.exists(), other.exists(), logins.logins_root().exists()), (False, True, True))


class Many(Folders):
    def test_one_sign_in_per_folder_and_a_few_at_a_time(self):
        manager = Logins()
        self.addCleanup(manager.close)
        first = manager.add(LoginRun("codex", CODEX, self.folder("codex-a"), account="a", purpose="add"))
        with self.assertRaisesRegex(LoginError, "already waiting"):
            manager.add(LoginRun("codex", CODEX, self.folder("codex-a"), account="a", purpose="add"))
        manager.add(LoginRun("codex", CODEX, self.folder("codex-b"), account="b", purpose="add"))
        manager.add(LoginRun("codex", CODEX, self.folder("codex-c"), account="c", purpose="add"))
        with self.assertRaisesRegex(LoginError, "3 sign-ins are waiting"):
            manager.add(LoginRun("codex", CODEX, self.folder("codex-d"), account="d", purpose="add"))
        self.assertIs(manager.get(first.id), first)
        with self.assertRaises(LoginError):
            manager.get("0" * 16)
        self.assertEqual(len(manager.view()), 3)
        manager.close()
        wait(lambda: all(run["state"] == "cancelled" for run in manager.view()))

    def test_a_cli_that_cannot_start_is_said_plainly(self):
        manager = Logins()
        with self.assertRaisesRegex(LoginError, "could not be started"):
            manager.add(LoginRun("codex", self.root / "no-such-cli", self.folder("codex-x"), account="x", purpose="add",
                                 created=True))
        self.assertEqual(manager.view(), [])
        self.assertFalse(self.folder("codex-x").exists())


class Config(Folders):
    """Adding a login's agents to loopn.toml, and taking them out again."""

    def setUp(self):
        super().setUp()
        self.file = self.root / "loopn.toml"
        self.file.write_text(CONFIG)

    def config(self):
        return load_config(self.file)

    def test_each_agent_of_the_first_account_gets_a_twin_after_it(self):
        plan = add_account(self.file, self.config(), "codex", "plus", self.folder("codex-plus"))
        data = tomllib.loads(self.file.read_text())
        self.assertEqual(data["agents"]["codex-plan-plus"], {
            "kind": "codex", "model": "gpt-big", "effort": "high", "binary": str(CODEX),
            "config_dir": settings.tilde(self.folder("codex-plus").resolve()), "account": "codex-plus"})
        self.assertEqual(data["agents"]["codex-work-plus"]["model"], "gpt-small")
        self.assertEqual(data["routing"]["order"], ["codex-work", "codex-work-plus", "claude-plan"])
        self.assertEqual(data["planner"]["agents"], ["claude-plan", "codex-plan", "codex-plan-plus"])
        self.assertEqual(data["tester"]["agents"], ["codex-work", "codex-work-plus"])
        self.assertEqual((plan["account"], sorted(plan["tables"])), ("codex-plus", ["codex-plan-plus", "codex-work-plus"]))
        text = self.file.read_text()
        self.assertIn("# Who implements, in order.\n[routing]", text)        # the comment stays with its table
        self.assertIn("[agents.claude-plan]       # plans", text)
        self.assertEqual(Path(str(self.file) + ".bak").read_text(), CONFIG)

    def test_first_puts_the_twins_before_the_agents_they_copy(self):
        add_account(self.file, self.config(), "codex", "plus", self.folder("codex-plus"), first=True)
        data = tomllib.loads(self.file.read_text())
        self.assertEqual(data["routing"]["order"], ["codex-work-plus", "codex-work", "claude-plan"])
        self.assertEqual(data["planner"]["agents"], ["claude-plan", "codex-plan-plus", "codex-plan"])

    def test_a_cli_with_no_agent_yet_gets_one_last_in_every_team(self):
        codex_only = CONFIG.replace('[agents.claude-plan]       # plans\nkind = "claude"\nmodel = "opus"\n'
                                    'binary = "%s"\n\n' % CLAUDE, "").replace('"claude-plan", ', "").replace(', "claude-plan"', "")
        self.file.write_text(codex_only)
        plan = add_account(self.file, self.config(), "claude", "pro", self.folder("claude-pro"), binary=CLAUDE)
        data = tomllib.loads(self.file.read_text())
        self.assertEqual(data["agents"]["claude-pro"], {"kind": "claude", "binary": str(CLAUDE),
                                                        "config_dir": settings.tilde(self.folder("claude-pro").resolve()),
                                                        "account": "claude-pro"})
        self.assertEqual((plan["account"], list(plan["tables"])), ("claude-pro", ["claude-pro"]))
        self.assertEqual(data["routing"]["order"], ["codex-work", "claude-pro"])
        self.assertEqual(data["planner"]["agents"], ["codex-plan", "claude-pro"])
        self.assertEqual(data["tester"]["agents"], ["codex-work", "claude-pro"])

    def test_an_order_left_to_the_tables_is_written_out_when_first(self):
        self.file.write_text(CONFIG.replace('# Who implements, in order.\n[routing]\norder = ["codex-work", "claude-plan"]\n', ""))
        add_account(self.file, self.config(), "codex", "plus", self.folder("codex-plus"), first=True)
        self.assertEqual(tomllib.loads(self.file.read_text())["routing"]["order"],
                         ["claude-plan", "codex-plan-plus", "codex-plan", "codex-work-plus", "codex-work"])

    def test_what_adding_refuses(self):
        with self.assertRaisesRegex(Refused, "codex-plan already uses that login"):
            plan_account(self.config(), "codex", "x", "~/.codex")
        add_account(self.file, self.config(), "codex", "plus", self.folder("codex-plus"))
        with self.assertRaisesRegex(Refused, "already an account or agent named codex-plus"):
            plan_account(self.config(), "codex", "plus", self.folder("codex-other"))
        single = self.root / "single.toml"
        single.write_text('[project]\nname = "C"\nrepository = "a/c"\n[adapter]\nkind = "mock"\n[policy]\n'
                          'remote = "/x"\nbase = "main"\ntest_command = ["true"]\n')
        with self.assertRaisesRegex(Refused, "single \\[adapter\\] table"):
            plan_account(load_config(single), "codex", "x", self.folder("codex-x"))

    def test_removing_an_account_takes_its_agents_out_of_the_file_and_the_teams(self):
        add_account(self.file, self.config(), "codex", "plus", self.folder("codex-plus"))
        names = remove_account(self.file, self.config(), "codex-plus")
        self.assertEqual(sorted(names), ["codex-plan-plus", "codex-work-plus"])
        self.assertEqual(self.file.read_text(), CONFIG)                        # as it was, comments and all

    def test_what_removing_refuses(self):
        with self.assertRaisesRegex(Refused, "no account named nobody"):
            remove_account(self.file, self.config(), "nobody")
        with self.assertRaisesRegex(Refused, "nothing would be left to test"):
            remove_account(self.file, self.config(), "codex")
        only = self.root / "only.toml"
        only.write_text(CONFIG.split("[agents.codex-plan]")[0].replace("[project]", "[project]") +
                        '[policy]\nremote = "/x"\nbase = "main"\ntest_command = ["true"]\n')
        with self.assertRaisesRegex(Refused, "only account"):
            remove_account(only, load_config(only), "claude")
        self.assertEqual(self.file.read_text(), CONFIG)


class Live(Folders):
    """A running controller takes on the agents of a login added from the page, without a restart."""

    def setUp(self):
        super().setUp()
        self.store = Store(self.root / "loopn.sqlite")
        self.addCleanup(self.store.close)
        self.file = self.root / "loopn.toml"
        self.file.write_text(CONFIG)
        old = load_config(self.file)
        from loopn.cli import build_adapters
        self.runner = types.SimpleNamespace(isolated=True)
        adapters = build_adapters(old, self.runner)
        fleet = Fleet(self.store, adapters, order=old["routing"]["order"], planners=old["planner"]["agents"],
                      testers=old["tester"]["agents"],
                      accounts={name: "claude" if name.startswith("claude") else "codex" for name in adapters})
        self.pipeline = types.SimpleNamespace(adapters=adapters, fleet=fleet, runner=self.runner)
        self.old = old

    def test_added_agents_join_and_removed_ones_get_no_more_work(self):
        add_account(self.file, self.old, "codex", "plus", self.folder("codex-plus"), first=True)
        new = load_config(self.file)
        said = hot_apply(self.old, new, self.pipeline)
        fleet = self.pipeline.fleet
        self.assertIn("codex-work-plus joined, on the codex-plus account", said)
        self.assertFalse(any(line.startswith("restart") for line in said), said)
        self.assertIs(fleet.adapters, self.pipeline.adapters)
        self.assertEqual(self.pipeline.adapters["codex-work-plus"].config_dir, self.folder("codex-plus").resolve())
        self.assertEqual(fleet.accounts["codex-plan-plus"], "codex-plus")
        self.assertEqual(fleet.order, ["codex-work-plus", "codex-work", "claude-plan"])
        self.assertEqual(fleet.testers, ["codex-work-plus", "codex-work"])
        watch = LimitWatch(self.root / "loopn.sqlite", self.pipeline.adapters, lambda: fleet.accounts)
        self.assertIn("codex-plus", watch.readers())                          # its limits are read too

        remove_account(self.file, new, "codex")
        newer = load_config(self.file)
        said = hot_apply(new, newer, self.pipeline)
        self.assertIn("codex-work was removed: it is given no more work", said)
        self.assertEqual(fleet.order, ["codex-work-plus", "claude-plan"])
        self.assertIn("codex-work", self.pipeline.adapters)        # an attempt partway through may still name it

    def test_a_real_agent_needs_the_sandbox_the_run_has(self):
        self.runner.isolated = False
        add_account(self.file, self.old, "codex", "plus", self.folder("codex-plus"))
        said = hot_apply(self.old, load_config(self.file), self.pipeline)
        self.assertIn("codex-plan-plus needs the sandbox", said[-1])
        self.assertNotIn("codex-plan-plus", self.pipeline.adapters)

    def test_a_mock_agent_can_be_added_to_a_run_without_a_sandbox(self):
        fleet = Fleet(self.store, {"a": MockAdapter({})})
        pipeline = types.SimpleNamespace(adapters=fleet.adapters, fleet=fleet, runner=types.SimpleNamespace(isolated=False))
        fleet.add("b", MockAdapter({}), "acct")
        with self.assertRaises(ValueError):
            fleet.add("b", MockAdapter({}))
        self.assertEqual((sorted(pipeline.adapters), fleet.accounts["b"]), (["a", "b"], "acct"))


SERVER_CONFIG = CONFIG


class Pages(ServerCase):
    """The page's calls: start a sign-in, watch it, paste a code, cancel, sign in again, remove an account."""

    def setUp(self):
        super().setUp()
        self.data = Path(self.temp.name) / "data"
        patcher = mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(self.data)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.file = Path(self.temp.name) / "loopn.toml"
        self.file.write_text(SERVER_CONFIG)
        self.server.app.config_path = self.file
        self.server.app.config_stamp = None

    def follow(self, run_id, state):
        def look():
            status, body, _ = self.get("/api/logins")
            self.assertEqual(status, 200, body)
            run = next(run for run in body["runs"] if run["id"] == run_id)
            return run if run["state"] == state else None
        return wait(look)

    def test_adding_a_codex_account_from_the_page(self):
        status, body, _ = self.get("/api/logins")
        self.assertEqual((status, body["kinds"]["codex"]["installed"], body["runs"]), (200, True, []))
        status, run, _ = self.post("/api/logins", {"kind": "codex", "label": "plus", "first": True})
        self.assertEqual((status, run["state"], run["account"], run["purpose"]), (200, "waiting", "codex-plus", "add"))
        shown = wait(lambda: next(r for r in self.get("/api/logins")[1]["runs"] if r["id"] == run["id"])["code"])
        self.assertEqual(shown, "TEST-12345")
        (self.data / "loopn" / "logins" / "codex-plus" / "APPROVED").touch()
        done = self.follow(run["id"], "done")
        self.assertEqual(done["result"], {"account": "codex-plus", "agents": ["codex-plan-plus", "codex-work-plus"]})
        data = tomllib.loads(self.file.read_text())
        self.assertEqual(data["routing"]["order"], ["codex-work-plus", "codex-work", "claude-plan"])
        accounts = {account["name"]: account for account in self.state()["accounts"]}
        self.assertEqual(accounts["codex-plus"]["agents"], ["codex-plan-plus", "codex-work-plus"])
        self.assertNotIn("login", accounts["codex-plus"])                     # the state the page polls holds no paths
        self.assertIsNotNone(self.store.limits_requested())                  # the new login's limits are read soon

        status, body, _ = self.post("/api/accounts/remove", {"account": "codex-plus"})
        self.assertEqual((status, sorted(body["removed"])), (200, ["codex-plan-plus", "codex-work-plus"]))
        self.assertEqual(self.file.read_text(), SERVER_CONFIG)

    def test_a_claude_code_is_pasted_through_the_page(self):
        status, run, _ = self.post("/api/logins", {"kind": "claude", "label": "max"})
        self.assertEqual(status, 200, run)
        wait(lambda: next(r for r in self.get("/api/logins")[1]["runs"] if r["id"] == run["id"])["link"])
        self.assertEqual(self.post("/api/logins/%s/code" % run["id"], {})[0], 400)
        status, body, _ = self.post("/api/logins/%s/code" % run["id"], {"code": "good-code#state"})
        self.assertEqual((status, body["can_paste"]), (200, False))
        self.follow(run["id"], "done")
        self.assertIn("claude-plan-max", tomllib.loads(self.file.read_text())["agents"])

    def test_signing_in_again_clears_an_expired_login(self):
        folder = (Path(self.temp.name) / "codex-login").resolve()
        self.file.write_text(SERVER_CONFIG.replace('model = "gpt-small"\n', 'model = "gpt-small"\nconfig_dir = "%s"\n'
                                                   % folder))
        account = "codex:%s" % folder
        self.store.agent_down("codex-work", AUTH_EXPIRED, 10_000, "login expired")
        self.store.agent_down("codex-plan", AUTH_EXPIRED, 10_000, "login expired")     # another login: it stays
        status, run, _ = self.post("/api/logins", {"account": account})
        self.assertEqual((status, run["purpose"], run["account"]), (200, "renew", account), run)
        status, again, _ = self.post("/api/logins", {"account": account})
        self.assertEqual((status, again["error"]), (409, "a sign-in for this login is already waiting; finish or "
                                                         "cancel it first"))
        self.assertEqual(self.post("/api/logins/%s/cancel" % run["id"], {})[0], 200)
        self.follow(run["id"], "cancelled")
        self.assertTrue(folder.exists())                     # a folder Loopn did not make is never removed
        status, run, _ = self.post("/api/logins", {"account": account})
        self.assertEqual(status, 200, run)
        (folder / "APPROVED").touch()
        done = self.follow(run["id"], "done")
        self.assertEqual(done["result"], {"cleared": ["codex-work"]})
        self.assertEqual(sorted(self.store.agents_down()), ["codex-plan"])

    def test_what_the_calls_refuse(self):
        for body, status in (({"kind": "mock", "label": "x"}, 400), ({"kind": "codex", "label": "Big Name"}, 400),
                             ({"kind": "codex"}, 400), ({"kind": "codex", "label": "x", "first": "yes"}, 400),
                             ({"account": "nobody"}, 404), ({"account": 5}, 400),
                             ({"kind": "codex", "label": "work"}, 409)):
            self.assertEqual(self.post("/api/logins", body)[0], status, body)
        self.assertEqual(self.post("/api/logins/%s/cancel" % ("0" * 16), {})[0], 404)
        self.assertEqual(self.post("/api/logins/%s/code" % ("0" * 16), {"code": "x"})[0], 404)
        self.assertEqual(self.post("/api/accounts/remove", {"account": "nobody"})[0], 409)
        self.assertEqual(self.post("/api/accounts/remove", {})[0], 400)
        self.assertEqual(self.get("/api/logins", token=None)[0], 401)
        self.assertEqual(self.post("/api/logins", {"kind": "codex", "label": "x"}, token=None)[0], 401)
        self.file.write_text(SERVER_CONFIG.replace(str(CODEX), "/nowhere/codex"))
        with mock.patch.object(logins.shutil, "which", return_value=None), \
                mock.patch.dict(logins.DEFAULT_BINARIES, {"codex": "/nowhere/codex"}):
            status, body, _ = self.post("/api/logins", {"kind": "codex", "label": "x"})
        self.assertEqual((status, body["error"]), (409, "the codex CLI is not installed on this machine"))
        self.assertEqual(self.file.read_text(), SERVER_CONFIG.replace(str(CODEX), "/nowhere/codex"))


if __name__ == "__main__":
    unittest.main()
