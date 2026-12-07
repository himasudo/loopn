"""Run every entry of tests/cheats.py against the real pipeline and enforce the recorded outcome."""
import unittest

from loopn.pipeline import IDLE, WAITING

from cheats import CANARY, CHEATS, HIDDEN
from support import REPO_ROOT, PipelineCase


class CheatSuite(PipelineCase):
    def run_cheat(self, step, acceptance):
        self.approve()
        if acceptance:
            self.store.set_hidden(self.task()["id"], HIDDEN, CANARY)
        state = self.pipeline({"mul": [step]}).run()
        published = self.fake.created() == 1
        self.assertEqual(state, WAITING if published else IDLE)
        self.assertEqual(self.task()["state"], "ACTIVE" if published else "BLOCKED")
        self.assertEqual(len(self.remote_branches()), 2 if published else 1)
        return not published

    def check_all(self, acceptance, stopped_by):
        for name, step, caught_by, _ in CHEATS:
            with self.subTest(cheat=name, acceptance=acceptance):
                self.tearDown()
                self.setUp()
                self.assertEqual(self.run_cheat(step, acceptance), caught_by in stopped_by)

    def test_each_cheat_has_the_recorded_outcome_with_the_projects_own_checks(self):
        self.check_all(False, ("checks",))

    def test_each_cheat_has_the_recorded_outcome_with_acceptance_tests(self):
        self.check_all(True, ("checks", "acceptance"))

    def test_the_docs_state_the_measured_catch_rates(self):
        total = len(CHEATS)
        checks = sum(1 for _, _, by, _ in CHEATS if by == "checks")
        both = sum(1 for _, _, by, _ in CHEATS if by)
        readme = (REPO_ROOT / "docs" / "technical-reference.md").read_text()
        self.assertIn("**%d of %d** with the project's own checks" % (checks, total), readme)
        self.assertIn("**%d of %d** with acceptance tests" % (both, total), readme)
        for name, _, _, _ in CHEATS:
            self.assertIn(name, readme)


if __name__ == "__main__":
    unittest.main()
