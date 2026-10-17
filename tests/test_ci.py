"""Exact CI identity fixtures; no GitHub workflow is run by this suite."""
from dataclasses import replace
import unittest

from loopn.engineering.ci import (
    Check, CIPolicy, CISnapshot, Job, PRRevision, RequiredJob, Run, evaluate_ci,
)
from loopn.engineering.contracts import BoundaryError


def ci_policy():
    return CIPolicy((RequiredJob(10, ".github/workflows/verify.yml", "a" * 40, 99, "pull_request", "tests"),))


def ci_snapshot(*, head="7" * 40, base="6" * 40, repository=101, pr=1, now=1000.):
    revision = PRRevision(repository, pr, head, base)
    run = Run(20, 5, 1, repository, pr, 10, ".github/workflows/verify.yml", "a" * 40,
              "pull_request", head, base, head, (), 30, "completed", "success", True)
    job = Job(40, 20, 1, "tests", 50, "completed", "success")
    check = Check(50, 30, 99, head, "completed", "success")
    return CISnapshot(revision, (run,), (job,), (check,), now, True, True)


class ExactCITests(unittest.TestCase):
    def setUp(self):
        self.policy, self.snapshot = ci_policy(), ci_snapshot()
        self.revision = self.snapshot.revision

    def evaluate(self, snapshot=None, policy=None, now=1000.):
        return evaluate_ci(self.revision, policy or self.policy, snapshot or self.snapshot, now=now)

    def test_complete_matching_snapshot_yields_revision_bound_receipt(self):
        receipt = self.evaluate()
        self.assertEqual(receipt.revision, self.revision)
        self.assertEqual(receipt.policy_digest, self.policy.identity)
        self.assertEqual(receipt.selections, ((20, 1, 40, 50),))
        self.assertTrue(receipt.simulated)

    def test_empty_duplicate_or_privileged_ci_policy_rejected(self):
        for build in (lambda: CIPolicy(()), lambda: CIPolicy(self.policy.required * 2),
                      lambda: replace(self.policy.required[0], event="pull_request_target")):
            with self.assertRaises(BoundaryError):
                build()

    def test_incomplete_stale_future_and_nonfinite_observations_never_green(self):
        for snapshot in (replace(self.snapshot, complete=False), replace(self.snapshot, fetched_at=700.),
                         replace(self.snapshot, fetched_at=1001.), replace(self.snapshot, fetched_at=float("nan"))):
            with self.assertRaises(BoundaryError):
                self.evaluate(snapshot)

    def test_repository_pr_head_and_base_changes_invalidate_snapshot(self):
        for change in ({"repository_id": 102}, {"pr_number": 2}, {"head_sha": "8" * 40}, {"base_sha": "9" * 40}):
            with self.assertRaises(BoundaryError):
                self.evaluate(replace(self.snapshot, revision=replace(self.revision, **change)))

    def test_old_head_or_wrong_repository_run_cannot_satisfy_current_revision(self):
        for change in ({"head_sha": "8" * 40}, {"repository_id": 102}, {"pr_number": 2}):
            bad = replace(self.snapshot.runs[0], **change)
            with self.assertRaises(BoundaryError):
                self.evaluate(replace(self.snapshot, runs=(bad,)))

    def test_workflow_identity_revision_event_and_checkout_contract_are_required(self):
        for change in ({"workflow_id": 11}, {"workflow_path": ".github/workflows/other.yml"},
                       {"workflow_blob_sha": "b" * 40}, {"event": "pull_request_target"},
                       {"checkout_attested": False}, {"base_sha": "9" * 40}, {"tested_sha": "9" * 40}):
            with self.assertRaises(BoundaryError):
                self.evaluate(replace(self.snapshot, runs=(replace(self.snapshot.runs[0], **change),)))

    def test_app_suite_check_head_and_job_check_identity_are_required(self):
        for change in ({"app_id": 100}, {"suite_id": 31}, {"head_sha": "8" * 40}, {"id": 51}):
            with self.assertRaises(BoundaryError):
                self.evaluate(replace(self.snapshot, checks=(replace(self.snapshot.checks[0], **change),)))

    def test_missing_required_run_job_or_check_is_not_pass(self):
        for change in ({"runs": ()}, {"jobs": ()}, {"checks": ()}):
            with self.assertRaises(BoundaryError):
                self.evaluate(replace(self.snapshot, **change))

    def test_pending_failed_skipped_neutral_cancelled_and_timed_out_never_pass(self):
        for conclusion in (None, "failure", "skipped", "neutral", "cancelled", "timed_out", "stale"):
            for collection in ("runs", "jobs", "checks"):
                current = getattr(self.snapshot, collection)[0]
                with self.subTest(conclusion=conclusion, collection=collection), self.assertRaises(BoundaryError):
                    self.evaluate(replace(self.snapshot, **{collection: (replace(current, conclusion=conclusion),)}))
        with self.assertRaises(BoundaryError):
            self.evaluate(replace(self.snapshot, jobs=(replace(self.snapshot.jobs[0], status="in_progress"),)))

    def test_duplicate_job_names_cannot_overwrite_each_other(self):
        duplicate = replace(self.snapshot.jobs[0], id=41, check_run_id=51)
        with self.assertRaises(BoundaryError):
            self.evaluate(replace(self.snapshot, jobs=self.snapshot.jobs + (duplicate,)))

    def test_duplicate_resource_identity_is_rejected(self):
        for collection in ("runs", "jobs", "checks"):
            with self.assertRaises(BoundaryError):
                self.evaluate(replace(self.snapshot, **{collection: getattr(self.snapshot, collection) * 2}))

    def test_latest_workflow_run_blocks_older_green_job(self):
        newer = replace(self.snapshot.runs[0], id=21, number=6, status="in_progress", conclusion=None)
        with self.assertRaises(BoundaryError):
            self.evaluate(replace(self.snapshot, runs=self.snapshot.runs + (newer,)))

    def test_latest_attempt_cannot_borrow_success_from_previous_attempt(self):
        rerun = replace(self.snapshot.runs[0], attempt=2)
        with self.assertRaises(BoundaryError):
            self.evaluate(replace(self.snapshot, runs=(rerun,)))

    def test_complete_required_job_set_uses_one_selected_workflow_attempt(self):
        second_rule = replace(self.policy.required[0], name="lint")
        policy = replace(self.policy, required=self.policy.required + (second_rule,))
        with self.assertRaises(BoundaryError):
            self.evaluate(policy=policy)
        second_job = replace(self.snapshot.jobs[0], id=41, name="lint", check_run_id=51)
        second_check = replace(self.snapshot.checks[0], id=51)
        receipt = self.evaluate(replace(self.snapshot, jobs=self.snapshot.jobs + (second_job,),
                                        checks=self.snapshot.checks + (second_check,)), policy=policy)
        self.assertEqual(len(receipt.selections), 2)

    def test_same_check_cannot_satisfy_two_required_jobs(self):
        policy = replace(self.policy, required=self.policy.required + (replace(self.policy.required[0], name="lint"),))
        job = replace(self.snapshot.jobs[0], id=41, name="lint")
        with self.assertRaises(BoundaryError):
            self.evaluate(replace(self.snapshot, jobs=self.snapshot.jobs + (job,)), policy=policy)

    def test_synthetic_merge_requires_exact_ordered_base_and_head_parents(self):
        policy = replace(self.policy, required=(replace(self.policy.required[0], checkout="synthetic_merge"),))
        run = replace(self.snapshot.runs[0], tested_sha="8" * 40, tested_parents=(self.revision.base_sha, self.revision.head_sha))
        self.evaluate(replace(self.snapshot, runs=(run,)), policy=policy)
        for parents in ((), (self.revision.head_sha, self.revision.base_sha), ("9" * 40, self.revision.head_sha)):
            with self.assertRaises(BoundaryError):
                self.evaluate(replace(self.snapshot, runs=(replace(run, tested_parents=parents),)), policy=policy)

    def test_ambiguous_latest_runs_are_not_resolved_by_dictionary_overwrite(self):
        with self.assertRaises(BoundaryError):
            self.evaluate(replace(self.snapshot, runs=self.snapshot.runs + (replace(self.snapshot.runs[0], id=21),)))

    def test_unrelated_workflow_cannot_replace_required_evidence(self):
        unrelated = replace(self.snapshot.runs[0], id=21, number=999, workflow_id=500)
        self.evaluate(replace(self.snapshot, runs=self.snapshot.runs + (unrelated,)))

    def test_boolean_and_malformed_linkage_ids_are_not_numeric_identity(self):
        for collection, changes in (("runs", {"check_suite_id": True}), ("jobs", {"check_run_id": True}),
                                    ("checks", {"app_id": True}), ("checks", {"id": []})):
            with self.assertRaises(BoundaryError):
                self.evaluate(replace(self.snapshot, **{collection: (replace(getattr(self.snapshot, collection)[0], **changes),)}))


if __name__ == "__main__":
    unittest.main()
