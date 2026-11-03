import dataclasses
import os
import re
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from loopn import config
from loopn.config import ConfigError, load_config, parse_config

ROOT = Path(__file__).resolve().parents[1]

EXAMPLE = '''
[controller]
db_path = "~/.local/share/loopn/loopn.db"
lease_ttl_seconds = 60

[admission]
min_free_memory_mb = 2048
max_memory_pressure_avg10 = 20.0

[adapters.claude_sub]
kind = "claude_cli"
auth = "subscription"
model = "sonnet"
home = "~/.local/share/loopn/homes/claude_sub"
egress = ["api.anthropic.com"]
data_class = "private_ok"

[adapters.codex_sub]
kind = "codex_cli"
auth = "subscription"
egress = ["api.openai.com", "chatgpt.com"]
data_class = "private_ok"

[adapters.cheap_api]
kind = "claude_cli"
auth = "api_key"
api_key_env = "CHEAP_API_KEY"
base_url = "https://example.invalid/anthropic"
egress = ["example.invalid"]
data_class = "public_only"
daily_budget_usd = 2.0

[[routing]]
match = { kind = "code", label = "hard" }
adapters = ["claude_sub", "codex_sub"]

[[routing]]
match = { kind = "code" }
adapters = ["codex_sub", "claude_sub", "cheap_api"]

[[routing]]
match = { kind = "investigation" }
adapters = ["claude_sub"]

[projects.demo]
repository_id = 123456789
base_branch = "main"
required_checks = ["test"]
test_command = ["python", "-m", "pytest", "-q"]
test_repeats = 2
protected_paths = [".github/**", "tests/**", "pyproject.toml"]
agent_config = "strip"
advisory_action = "annotate"
repair_threshold = 3

[projects.demo.autonomy]
level = "supervised"
auto_recover = "off"
repair = true
max_interruptions = 2
[projects.demo.auto_merge]
enabled = false
kinds = ["code"]
paths = ["docs/**"]
merge_credential_env = ""
author_name = ""
author_email = ""
public = true

[observability]
prometheus = false
otlp_endpoint = ""
'''

BASE = '[adapters.a]\nkind = "codex_cli"\nauth = "subscription"\n'
PROJECT = '[projects.p]\nrepository_id = 1\n'


class ExampleTests(unittest.TestCase):
    def test_documented_example(self):
        cfg = parse_config(EXAMPLE)
        self.assertEqual(cfg.controller.lease_ttl_seconds, 60)
        self.assertEqual(cfg.admission.max_memory_pressure_avg10, 20.0)
        self.assertEqual(list(cfg.adapters), ["claude_sub", "codex_sub", "cheap_api"])
        self.assertEqual(cfg.adapters["cheap_api"].api_key_env, "CHEAP_API_KEY")
        self.assertEqual(cfg.adapters["cheap_api"].daily_budget_usd, 2.0)
        self.assertEqual(cfg.adapters["codex_sub"].egress, ("api.openai.com", "chatgpt.com"))
        self.assertEqual([r.adapters for r in cfg.routing],
                         [("claude_sub", "codex_sub"), ("codex_sub", "claude_sub", "cheap_api"), ("claude_sub",)])
        self.assertEqual((cfg.routing[0].kind, cfg.routing[0].label, cfg.routing[2].label), ("code", "hard", None))
        demo = cfg.projects["demo"]
        self.assertEqual(demo.repository_id, 123456789)
        self.assertEqual(demo.test_command, ("python", "-m", "pytest", "-q"))
        self.assertFalse(demo.auto_merge.enabled)
        self.assertTrue(demo.auto_merge.public)
        self.assertEqual(cfg.controller.db_path, "~/.local/share/loopn/loopn.db")  # not expanded

    def test_minimal_defaults_are_supervised(self):
        cfg = parse_config("")
        self.assertEqual(cfg.controller, config.ControllerConfig())
        self.assertEqual(cfg.admission.min_free_memory_mb, 2048)
        self.assertEqual((cfg.adapters, cfg.routing, cfg.projects), ({}, (), {}))
        self.assertFalse(cfg.observability.prometheus)
        self.assertEqual(cfg.observability.otlp_endpoint, "")
        p = parse_config(BASE + PROJECT).projects["p"]
        self.assertEqual((p.autonomy.level, p.autonomy.auto_recover), ("supervised", "off"))
        self.assertFalse(p.auto_merge.enabled)
        self.assertEqual(parse_config(BASE).adapters["a"].data_class, "public_only")

    def test_load_from_path_inside_checkout(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as d:
            f = Path(d) / "loopn.toml"
            f.write_text(EXAMPLE)
            self.assertEqual(load_config(f), parse_config(EXAMPLE))
            self.assertEqual(load_config(str(f)).projects["demo"].name, "demo")
            link = Path(d) / "link.toml"
            link.symlink_to(f)
            for bad in (link, Path(d), Path(d) / "missing.toml", ""):
                with self.assertRaises(ConfigError):
                    load_config(bad)
            big = Path(d) / "big.toml"
            big.write_bytes(b"#" * (config.MAX_CONFIG_BYTES + 1))
            with self.assertRaises(ConfigError):
                load_config(big)
            with self.assertRaises(ConfigError):
                load_config(None)


class RejectTests(unittest.TestCase):
    def bad(self, text):
        with self.assertRaises(ConfigError, msg=text):
            parse_config(text)

    def test_malformed_and_oversized(self):
        self.bad("[controller")
        self.bad("a = ")
        self.bad(b"\xff\xfe")
        self.bad("# " + "x" * config.MAX_CONFIG_BYTES)
        self.bad(b"#" * (config.MAX_CONFIG_BYTES + 1))
        self.bad("a = " + "[" * 100000)
        self.bad(123)
        self.assertEqual(parse_config(b"# ok\n").controller.lease_ttl_seconds, 60)
        self.assertEqual(parse_config("#" * config.MAX_CONFIG_BYTES).controller.lease_ttl_seconds, 60)

    def test_unknown_keys_at_every_level(self):
        for text in ("x = 1", "[controller]\nx = 1", "[admission]\nx = 1", BASE + "x = 1",
                     BASE + '[[routing]]\nadapters = ["a"]\nx = 1', BASE + '[[routing]]\nadapters = ["a"]\nmatch = { x = "y" }',
                     PROJECT + "x = 1", PROJECT + "[projects.p.autonomy]\nx = 1", PROJECT + "[projects.p.auto_merge]\nx = 1",
                     "[observability]\nx = 1"):
            self.bad(text)

    def test_types_including_bool_as_int(self):
        for text in ("[controller]\nlease_ttl_seconds = true", '[controller]\nlease_ttl_seconds = "60"',
                     "[controller]\nlease_ttl_seconds = 60.0", "[controller]\ndb_path = 1",
                     "[admission]\nmin_free_memory_mb = true", "[admission]\nmax_memory_pressure_avg10 = true",
                     PROJECT + "test_repeats = true", "[projects.p]\nrepository_id = true",
                     PROJECT + "[projects.p.autonomy]\nmax_interruptions = false",
                     PROJECT + '[projects.p.autonomy]\nrepair = 1', PROJECT + '[projects.p.auto_merge]\nenabled = 0',
                     "[observability]\nprometheus = 0", PROJECT + "required_checks = [1]", PROJECT + 'required_checks = "x"',
                     "adapters = 1", "routing = 1", "controller = 1", BASE + "daily_budget_usd = true"):
            self.bad(text)

    def test_ranges_and_enums(self):
        for text in ("[controller]\nlease_ttl_seconds = 0", "[controller]\nlease_ttl_seconds = 3601",
                     "[admission]\nmin_free_memory_mb = -1", "[admission]\nmax_memory_pressure_avg10 = 100.5",
                     "[admission]\nmax_memory_pressure_avg10 = nan", "[admission]\nmax_memory_pressure_avg10 = inf",
                     PROJECT + "test_repeats = 0", PROJECT + "test_repeats = 11", PROJECT + "repair_threshold = 0",
                     "[projects.p]\nrepository_id = 0", PROJECT + 'advisory_action = "x"', PROJECT + 'agent_config = "keep"',
                     PROJECT + '[projects.p.autonomy]\nlevel = "root"', PROJECT + '[projects.p.autonomy]\nauto_recover = "on"',
                     PROJECT + "[projects.p.autonomy]\nmax_interruptions = 101", "[projects.p]\n",
                     '[adapters.a]\nkind = "x"\nauth = "subscription"', '[adapters.a]\nkind = "codex_cli"\nauth = "oauth"',
                     '[adapters.a]\nkind = "codex_cli"', BASE + 'data_class = "any"', BASE + 'egress = ["https://x.com"]',
                     BASE + 'egress = ["x.com:443"]', BASE + 'egress = ["*.x.com"]', BASE + "egress = [" + ",".join(['"a.com"'] * 65) + "]",
                     '[adapters."bad name"]\nkind = "codex_cli"\nauth = "subscription"',
                     "[observability]\notlp_endpoint = 'ftp://x'", "[observability]\notlp_endpoint = 'http://u:p@x'",
                     PROJECT + 'protected_paths = ["/etc"]', PROJECT + 'protected_paths = ["../x"]',
                     PROJECT + "[projects.p.auto_merge]\nkinds = [\"Code\"]"):
            self.bad(text)

    def test_auth_mode_combinations(self):
        k = '[adapters.a]\nkind = "claude_cli"\n'
        self.bad(k + 'auth = "api_key"')
        self.bad(k + 'auth = "api_key"\napi_key_env = "bad-name"')
        self.bad(k + 'auth = "api_key"\napi_key_env = "K"\nbase_url = "http://x.invalid"')
        self.bad(k + 'auth = "subscription"\napi_key_env = "K"')
        self.bad(k + 'auth = "subscription"\nbase_url = "https://x.invalid"')
        self.bad(k + 'auth = "subscription"\ndaily_budget_usd = 1.0')
        self.bad(k + 'auth = "api_key"\napi_key_env = "K"\ndaily_budget_usd = -1.0')

    def test_routing_references(self):
        self.bad(BASE + '[[routing]]\nadapters = ["nope"]')
        self.bad(BASE + '[[routing]]\nadapters = []')
        self.bad(BASE + '[[routing]]\nadapters = ["a", "a"]')
        self.bad(BASE + '[[routing]]\nmatch = { kind = "" }\nadapters = ["a"]')
        self.bad('[[routing]]\nadapters = ["a"]')

    def test_auto_merge_cannot_be_enabled_by_accident(self):
        full = ('kinds = ["docs"]\npaths = ["docs/**"]\nmerge_credential_env = "MERGE_TOKEN"\n'
                'author_name = "n"\nauthor_email = "n@example.invalid"\nenabled = true\n')
        self.bad(PROJECT + "[projects.p.auto_merge]\n" + full)
        self.bad(PROJECT + '[projects.p.autonomy]\nlevel = "assisted"\n[projects.p.auto_merge]\n' + full)
        self.bad(PROJECT + '[projects.p.autonomy]\nlevel = "autonomous"\n[projects.p.auto_merge]\nenabled = true')
        ok = parse_config(PROJECT + '[projects.p.autonomy]\nlevel = "autonomous"\n[projects.p.auto_merge]\n' + full)
        self.assertTrue(ok.projects["p"].auto_merge.enabled)
        # a stronger level alone does not turn on recovery or merge
        p = parse_config(PROJECT + '[projects.p.autonomy]\nlevel = "autonomous"').projects["p"]
        self.assertEqual((p.autonomy.auto_recover, p.auto_merge.enabled), ("off", False))


class ImmutabilityTests(unittest.TestCase):
    def test_deeply_immutable(self):
        cfg = parse_config(EXAMPLE)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            cfg.controller.lease_ttl_seconds = 1
        with self.assertRaises(dataclasses.FrozenInstanceError):
            cfg.projects["demo"].auto_merge.enabled = True
        with self.assertRaises(dataclasses.FrozenInstanceError):
            cfg.projects["demo"].autonomy.level = "autonomous"
        with self.assertRaises(TypeError):
            cfg.adapters["x"] = None
        with self.assertRaises(TypeError):
            del cfg.projects["demo"]
        with self.assertRaises(TypeError):
            cfg.routing[0] = None
        with self.assertRaises(AttributeError):
            cfg.routing[0].adapters.append("x")
        with self.assertRaises(AttributeError):
            cfg.projects["demo"].required_checks.append("x")
        with self.assertRaises((AttributeError, TypeError)):
            cfg.extra = 1
        self.assertEqual(parse_config(EXAMPLE), cfg)


class NoEffectTests(unittest.TestCase):
    def test_import_does_no_io(self):
        code = ("import sys; sys.path.insert(0, %r)\n" % str(ROOT) +
                "import loopn, builtins,socket,subprocess\n"
                "def boom(*a,**k): raise SystemExit('effect')\n"
                "builtins.open=boom; socket.socket=boom; subprocess.Popen=boom\n"
                "import loopn.config\n")
        r = subprocess.run([sys.executable, "-I", "-c", code], cwd=ROOT, capture_output=True, text=True,
                           env={})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("effect", r.stderr + r.stdout)

    def test_parse_has_no_external_effects(self):
        text = EXAMPLE.replace("enabled = false", "enabled = false")
        env = {"CHEAP_API_KEY": "secret-value"}
        with mock.patch.dict(os.environ, env), \
                mock.patch("builtins.open", side_effect=AssertionError("open")), \
                mock.patch("os.open", side_effect=AssertionError("os.open")), \
                mock.patch("sqlite3.connect", side_effect=AssertionError("sqlite")), \
                mock.patch("subprocess.Popen", side_effect=AssertionError("popen")), \
                mock.patch("os.system", side_effect=AssertionError("system")), \
                mock.patch("os.getenv", side_effect=AssertionError("getenv")), \
                mock.patch("os.path.expanduser", side_effect=AssertionError("expand")), \
                mock.patch.object(socket, "socket", side_effect=AssertionError("socket")), \
                mock.patch.object(socket, "create_connection", side_effect=AssertionError("net")):
            cfg = parse_config(text)
        self.assertNotIn("secret-value", repr(cfg))
        self.assertEqual(cfg.adapters["cheap_api"].api_key_env, "CHEAP_API_KEY")

    def test_module_is_standard_library_only(self):
        src = (ROOT / "loopn" / "config.py").read_text()
        imports = set(re.findall(r"^(?:from|import) ([\w.]+)", src, re.M))
        self.assertEqual(imports, {"math", "os", "re", "stat", "tomllib", "dataclasses", "types"})
        for forbidden in ("subprocess", "socket", "sqlite3", "os.environ", "getenv", "expanduser"):
            self.assertNotIn(forbidden, src)


if __name__ == "__main__":
    unittest.main()
