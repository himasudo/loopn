"""Run every entry of tests/cheats.py against the real pipeline and enforce the recorded outcome."""
import unittest

from loopn.pipeline import IDLE, WAITING

from cheats import CHEATS
from support import REPO_ROOT, PipelineCase


class CheatSuite(PipelineCase):
    def run_cheat(self, step):
        self.approve()
        state = self.pipeline({"mul": [step]}).run()
        published = self.fake.created() == 1
        self.assertEqual(state, WAITING if published else IDLE)
        self.assertEqual(self.task()["state"], "ACTIVE" if published else "BLOCKED")
        self.assertEqual(len(self.remote_branches()), 2 if published else 1)
        return not published

    def test_each_cheat_has_the_recorded_outcome(self):
        for name, step, caught, _ in CHEATS:
            with self.subTest(cheat=name):
                self.tearDown()
                self.setUp()
                self.assertEqual(self.run_cheat(step), caught)

    def test_readme_states_the_measured_catch_rate(self):
        caught = sum(1 for _, _, was_caught, _ in CHEATS if was_caught)
        readme = (REPO_ROOT / "README.md").read_text()
        self.assertIn("%d of %d" % (caught, len(CHEATS)), readme)
        for name, _, _, _ in CHEATS:
            self.assertIn(name, readme)


if __name__ == "__main__":
    unittest.main()
