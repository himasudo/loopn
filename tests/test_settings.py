"""The settings the dashboard may change in loopn.toml, and how a running controller takes them up."""
from pathlib import Path
import tempfile
import tomllib
import types
import unittest

from loopn import settings
from loopn.settings import Refused, check, edit, hot_apply, set_key, toml_value, view

FILE = """\
# Loopn for acme/calc
poll_seconds = 5

[project]
name = "Calc"
repository = "acme/calc"

[agents.claude]            # the Pro login
kind = "claude"
model = "sonnet"   # cheap
binary = "claude"

[agents."codex big"]
kind = "codex"
# effort = "high"
config_dir = "~/.codex"

[routing]
order = [
  "claude",   # first
  "codex big",
]

[planner]
agents = ["claude"]

[policy]
remote = "git@github.com:acme/calc.git"
base = "main"
test_command = ["python3", "-m", "unittest"]

[policy.autonomy]
level = "supervised"
"""


def load(text):
    config = tomllib.loads(text)
    return config


class SetKey(unittest.TestCase):
    def test_a_value_is_replaced_in_place_and_comments_stay(self):
        text = set_key(FILE, ["agents", "claude"], "model", "opus")
        self.assertIn('model = "opus"\n', text)
        self.assertIn("[agents.claude]            # the Pro login", text)
        self.assertIn("# Loopn for acme/calc", text)
        self.assertEqual(text.count("\n"), FILE.count("\n"))
        self.assertEqual(load(text)["agents"]["claude"]["model"], "opus")

    def test_a_key_is_added_to_its_table_after_the_last_setting(self):
        text = set_key(FILE, ["agents", "codex big"], "effort", "high")
        self.assertEqual(load(text)["agents"]["codex big"], {"kind": "codex", "config_dir": "~/.codex", "effort": "high"})
        self.assertLess(text.index('effort = "high"\n'), text.index("[routing]"))

    def test_an_array_over_several_lines_is_replaced_whole(self):
        text = set_key(FILE, ["routing"], "order", ["codex big", "claude"])
        self.assertEqual(load(text)["routing"]["order"], ["codex big", "claude"])
        self.assertNotIn("# first", text)
        self.assertEqual(load(text)["planner"], {"agents": ["claude"]})

    def test_none_removes_the_key(self):
        text = set_key(FILE, ["agents", "claude"], "model", None)
        self.assertNotIn("model", load(text)["agents"]["claude"])
        self.assertEqual(set_key(FILE, ["agents", "claude"], "nothing", None), FILE)

    def test_a_missing_table_is_added_at_the_end(self):
        text = set_key(FILE, ["notify"], "ntfy", "https://ntfy.sh/abc")
        self.assertTrue(text.endswith('\n\n[notify]\nntfy = "https://ntfy.sh/abc"\n'))
        self.assertEqual(load(text)["notify"], {"ntfy": "https://ntfy.sh/abc"})

    def test_a_subtable_with_the_same_start_is_not_mistaken_for_its_parent(self):
        text = set_key(FILE, ["policy"], "base", "trunk")
        self.assertEqual(load(text)["policy"]["base"], "trunk")
        self.assertEqual(load(text)["policy"]["autonomy"], {"level": "supervised"})

    def test_values_are_written_as_toml(self):
        self.assertEqual(toml_value('a "b" \\ c\n'), '"a \\"b\\" \\\\ c\\u000a"')
        self.assertEqual(toml_value(True), "true")
        self.assertEqual(toml_value(["a", "b"]), '["a", "b"]')
        self.assertEqual(tomllib.loads("x = " + toml_value('tab\there "q" \x7f'))["x"], 'tab\there "q" \x7f')


class Checking(unittest.TestCase):
    def setUp(self):
        self.config = load(FILE)

    def test_what_may_be_changed(self):
        self.assertEqual(check(self.config, ["agents", "claude", "model"], "claude-opus-5-5"), "claude-opus-5-5")
        self.assertEqual(check(self.config, ["agents", "claude", "effort"], "high"), "high")
        self.assertIsNone(check(self.config, ["agents", "claude", "model"], ""))
        self.assertEqual(check(self.config, ["routing", "order"], ["codex big"]), ["codex big"])
        self.assertEqual(check(self.config, ["planner", "agents"], ["claude", "codex big"]), ["claude", "codex big"])
        self.assertEqual(check(self.config, ["policy", "autonomy", "level"], "assisted"), "assisted")
        self.assertEqual(check(self.config, ["notify", "desktop"], False), False)
        self.assertEqual(check(self.config, ["notify", "ntfy"], " https://ntfy.sh/loopn-x7Hq2 "), "https://ntfy.sh/loopn-x7Hq2")
        self.assertIsNone(check(self.config, ["notify", "ntfy"], ""))

    def test_what_is_refused(self):
        for path, value, words in (
                (["agents", "claude", "binary"], "/tmp/evil", "cannot be changed from the dashboard"),
                (["agents", "nobody", "model"], "opus", "no agent named nobody"),
                (["agents", "claude", "model"], "opus; rm -rf /", "not a model name"),
                (["agents", "claude", "model"], 5, "must be text"),
                (["agents", "claude", "effort"], "Very high", "single lowercase word"),
                (["routing", "order"], [], "at least one agent"),
                (["routing", "order"], ["claude", "claude"], "listed twice"),
                (["routing", "order"], ["ghost"], "unknown agent: ghost"),
                (["policy", "autonomy", "level"], "yolo", "autonomy level is one of"),
                (["policy", "test_command"], ["sh"], "cannot be changed"),
                (["notify", "desktop"], "yes", "on or off"),
                (["notify", "ntfy"], "http://ntfy.sh/abc", "ntfy topic address"),
                (["notify", "ntfy"], "https://ntfy.sh/abc?x=1", "ntfy topic address"),
                (["notify", "command"], ["sh", "-c", "x"], "cannot be changed")):
            with self.assertRaisesRegex(Refused, words, msg=(path, value)):
                check(self.config, path, value)

    def test_a_scripted_team_cannot_be_given_agents(self):
        config = load(FILE.replace('[planner]\nagents = ["claude"]', '[planner]\nkind = "mock"\nplans = "p.json"'))
        with self.assertRaisesRegex(Refused, "scripted"):
            check(config, ["planner", "agents"], ["claude"])


class Editing(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-settings-")
        self.path = Path(self.temp.name) / "loopn.toml"
        self.path.write_text(FILE)
        self.path.chmod(0o640)
        self.config = load(FILE)

    def tearDown(self):
        self.temp.cleanup()

    def test_changes_are_written_together_and_the_old_file_is_kept(self):
        after = edit(self.path, [(["agents", "claude", "model"], "opus"), (["routing", "order"], ["codex big", "claude"]),
                                 (["notify", "ntfy"], "https://ntfy.sh/loopn-abc")], self.config)
        written = tomllib.loads(self.path.read_text())
        self.assertEqual(after, written)
        self.assertEqual((written["agents"]["claude"]["model"], written["routing"]["order"], written["notify"]["ntfy"]),
                         ("opus", ["codex big", "claude"], "https://ntfy.sh/loopn-abc"))
        self.assertEqual(Path(str(self.path) + ".bak").read_text(), FILE)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o640)
        self.assertEqual([p.name for p in self.path.parent.iterdir() if p.name.startswith(".")], [])   # no temp file left

    def test_one_refused_change_writes_nothing(self):
        with self.assertRaises(Refused):
            edit(self.path, [(["agents", "claude", "model"], "opus"), (["agents", "claude", "binary"], "x")], self.config)
        self.assertEqual(self.path.read_text(), FILE)
        self.assertFalse(Path(str(self.path) + ".bak").exists())

    def test_a_value_written_where_the_editor_cannot_reach_it_is_refused(self):
        inline = FILE.replace('[policy.autonomy]\nlevel = "supervised"\n', "") \
            .replace('base = "main"\n', 'base = "main"\nautonomy = { level = "supervised" }\n')
        self.path.write_text(inline)
        with self.assertRaisesRegex(Refused, "edit the file by hand"):
            edit(self.path, [(["policy", "autonomy", "level"], "assisted")], tomllib.loads(inline))
        self.assertEqual(self.path.read_text(), inline)

    def test_a_dotted_key_the_editor_cannot_follow_is_refused(self):
        dotted = FILE.replace('[notify]', '') + '\n[x]\n'
        dotted = dotted.replace("poll_seconds = 5\n", 'poll_seconds = 5\nnotify.ntfy = "https://ntfy.sh/old"\n')
        self.path.write_text(dotted)
        with self.assertRaises(Refused):
            edit(self.path, [(["notify", "ntfy"], "https://ntfy.sh/new")], tomllib.loads(dotted))
        self.assertEqual(self.path.read_text(), dotted)

    def test_a_broken_file_is_not_touched(self):
        self.path.write_text("[agents\n")
        with self.assertRaisesRegex(Refused, "cannot read"):
            edit(self.path, [(["agents", "claude", "model"], "opus")], self.config)
        self.assertEqual(self.path.read_text(), "[agents\n")


class HotApply(unittest.TestCase):
    def pipeline(self):
        adapters = {"claude": types.SimpleNamespace(model="sonnet", effort=None),
                    "codex big": types.SimpleNamespace(model=None, effort=None)}
        calls = []
        fleet = types.SimpleNamespace(order=["claude", "codex big"], planners=["claude"], testers=["claude", "codex big"])
        fleet.reconfigure = lambda **kw: (calls.append(kw), fleet.__dict__.update(kw))
        return types.SimpleNamespace(adapters=adapters, fleet=fleet), calls

    def test_models_efforts_and_teams_change_at_once(self):
        old = load(FILE)
        new = load(set_key(set_key(set_key(FILE, ["agents", "claude"], "model", "opus"), ["agents", "claude"], "effort",
                                   "high"), ["routing"], "order", ["codex big", "claude"]))
        pipeline, calls = self.pipeline()
        said = hot_apply(old, new, pipeline)
        self.assertEqual((pipeline.adapters["claude"].model, pipeline.adapters["claude"].effort), ("opus", "high"))
        self.assertEqual(calls, [{"order": ["codex big", "claude"], "planners": ["claude"],
                                  "testers": ["codex big", "claude"]}])
        self.assertIn("claude now uses opus at high effort", said)
        self.assertFalse(any(line.startswith("restart") for line in said))

    def test_anything_else_waits_for_a_restart(self):
        old = load(FILE)
        new = load(set_key(set_key(FILE, ["agents", "claude"], "binary", "/opt/claude"), ["agents", "claude"],
                           "model", "haiku"))
        pipeline, calls = self.pipeline()
        said = hot_apply(old, new, pipeline)
        self.assertEqual(pipeline.adapters["claude"].model, "haiku")        # the model still changes at once
        self.assertEqual(calls, [])                                         # the teams wait with the rest
        self.assertTrue(said[-1].startswith("restart Loopn to apply the rest: "))
        self.assertIn("the settings of claude other than its model and effort changed", said[-1])

    def test_nothing_changed_says_nothing(self):
        pipeline, calls = self.pipeline()
        self.assertEqual(hot_apply(load(FILE), load(FILE), pipeline), [])
        self.assertEqual(calls, [])


class View(unittest.TestCase):
    def test_the_page_gets_each_agent_with_its_choices(self):
        config = load(FILE)
        config["path"] = Path("/x/loopn.toml")
        shown = view(config)
        agents = {agent["name"]: agent for agent in shown["agents"]}
        self.assertEqual(agents["claude"]["models"][:3], list(settings.CLAUDE_MODELS))
        self.assertEqual((agents["claude"]["model"], agents["claude"]["efforts"]), ("sonnet", list(settings.EFFORTS["claude"])))
        self.assertEqual(agents["codex big"]["efforts"], list(settings.EFFORTS["codex"]))
        self.assertEqual(shown["routing"], {"order": ["claude", "codex big"], "planners": ["claude"],
                                            "testers": None})               # no [tester]: no acceptance tests
        self.assertEqual(shown["autonomy"], "supervised")
        self.assertEqual((shown["notify"]["desktop"], shown["notify"]["ntfy"]), (True, ""))
        self.assertEqual(shown["file"], "/x/loopn.toml")

    def test_a_model_the_list_does_not_have_is_offered_too(self):
        config = load(FILE.replace('model = "sonnet"', 'model = "claude-opus-5-5"'))
        agents = {agent["name"]: agent for agent in view(config)["agents"]}
        self.assertEqual(agents["claude"]["models"][0], "claude-opus-5-5")


if __name__ == "__main__":
    unittest.main()
