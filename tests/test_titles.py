"""A pull request's title: the task id and the short title line the planner puts first in the task's acceptance."""
import types
import unittest

from loopn.pipeline import WAITING
from loopn.planner import AgentPlanner
from loopn.publish import TITLE_LENGTH, pr_title

from support import MUL, PipelineCase, manifest


def ctx(acceptance, local_id="scan"):
    return {"local_id": local_id, "acceptance": acceptance}


class Titles(unittest.TestCase):
    def test_the_first_line_is_the_title(self):
        self.assertEqual(pr_title(ctx("Scan folders into the index\n\n1. `scan` walks each root.")),
                         "scan: Scan folders into the index")

    def test_a_long_first_line_is_cut_at_a_word_with_an_ellipsis(self):
        line = ("Standard library only; no file outside the index is created, changed or deleted by scanning, "
                "and every folder is read once")
        title = pr_title(ctx(line))
        self.assertEqual(title, "scan: Standard library only; no file outside the index is created, changed…")
        self.assertLessEqual(len(title) - len("scan: "), TITLE_LENGTH)
        self.assertTrue(line.startswith(title[len("scan: "):-1]))

    def test_a_long_word_with_no_space_is_cut_where_it_must_be(self):
        title = pr_title(ctx("x" * 100))
        self.assertEqual(title, "scan: " + "x" * (TITLE_LENGTH - 1) + "…")

    def test_spacing_inside_the_line_is_made_single(self):
        self.assertEqual(pr_title(ctx("  Add   the\tsummary  \nmore")), "scan: Add the summary")


class ThePlannerIsAskedForATitle(unittest.TestCase):
    def test_the_prompt_asks_for_a_short_title_line_first(self):
        asked = []
        adapter = types.SimpleNamespace(name="stub", structured=lambda workspace, prompt, schema, **kwargs:
                                        asked.append(prompt) or manifest())
        policy = {"autonomy": {"max_tasks": 3, "paths": ["src/**"], "max_attempts": 2}, "protected": ["tests/**"]}
        AgentPlanner(adapter).plan("add multiplication", ".", policy=policy)
        self.assertIn("starts with a one-line title of at most 60 characters", asked[0])
        self.assertIn("becomes the pull request's title", asked[0])
        self.assertIn("a working\n  reference solution of at most 10 file edits", asked[0])   # so tasks stay small


class ThePullRequest(PipelineCase):
    plans = {}

    def test_the_pull_request_and_its_commit_are_titled_from_the_first_line(self):
        plan = manifest()
        plan["tasks"][0]["acceptance"] = "Add mul\n\n`mul(a, b)` returns a * b."
        self.revision += 1
        phase = self.store.phase(self.project, self.revision, plan)
        self.store.decide(self.store.request_approval(phase, "owner"), "owner", grant=True)
        self.assertEqual(self.pipeline({"mul": [{"files": {"src/calc.py": MUL}}]}).run(), WAITING)
        pull, = self.fake.pulls.values()
        self.assertEqual(pull["title"], "mul: Add mul")
        self.assertEqual(self.remote_git("log", "-1", "--format=%s", self.attempt()["commit_sha"]), "mul: Add mul")


if __name__ == "__main__":
    unittest.main()
