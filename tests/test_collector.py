"""Offline REST fixtures: collection provenance is not native checkout proof."""
import base64
import copy
from dataclasses import replace
import unittest
import urllib.parse

from loopn.engineering.ci import PRRevision, evaluate_ci
from loopn.engineering.collector import CheckoutEvidence, GitHubCICollector
from loopn.engineering.contracts import BoundaryError
from loopn.engineering.github import GitHubClient, RemoteError, Response
from loopn.engineering.workspace import git_hash
from test_publication import profile


class CITransport:
    simulated = True

    def __init__(self):
        p = profile()
        self.workflow = b'name: reviewed fixture\n'
        rule = replace(p.ci.required[0], workflow_blob_sha=git_hash('blob', self.workflow))
        self.profile = replace(p, ci=replace(p.ci, required=(rule,)))
        self.revision = PRRevision(p.repository_id, 7, '7' * 40, '6' * 40)
        self.branch = p.branch('a' * 32)
        self.calls, self.run_reads = [], 0
        self.mutate = None
        self.run = {'id': 20, 'run_number': 5, 'run_attempt': 1, 'workflow_id': rule.workflow_id,
                    'path': rule.workflow_path, 'head_sha': self.revision.head_sha, 'head_branch': self.branch,
                    'event': rule.event, 'check_suite_id': 30, 'status': 'completed', 'conclusion': 'success',
                    'repository': {'id': p.repository_id}, 'head_repository': {'id': p.repository_id},
                    'pull_requests': [{'number': 7, 'head': {'sha': self.revision.head_sha}, 'base': {'sha': self.revision.base_sha}}]}
        self.runs = [self.run]
        self.jobs = [{'id': 40, 'run_id': 20, 'name': 'tests', 'head_sha': self.revision.head_sha,
                      'status': 'completed', 'conclusion': 'success',
                      'check_run_url': 'https://api.github.com/repos/fixture/project/check-runs/50'}]
        self.check = {'id': 50, 'head_sha': self.revision.head_sha, 'app': {'id': rule.app_id},
                      'check_suite': {'id': 30}, 'status': 'completed', 'conclusion': 'success'}
        self.content = {'type': 'file', 'path': rule.workflow_path, 'sha': rule.workflow_blob_sha,
                        'size': len(self.workflow), 'encoding': 'base64', 'content': base64.b64encode(self.workflow).decode()}

    def request(self, method, path, body=None):
        if method != 'GET':
            raise AssertionError('collector attempted a write')
        self.calls.append(path)
        parsed = urllib.parse.urlsplit(path)
        suffix = parsed.path.removeprefix('/repos/fixture/project')
        query = urllib.parse.parse_qs(parsed.query)
        if suffix == '':
            result = {'id': self.profile.repository_id, 'full_name': self.profile.full_name}
        elif suffix.startswith('/git/ref/heads/'):
            branch = suffix.removeprefix('/git/ref/heads/')
            sha = self.revision.base_sha if branch == self.profile.base_ref else self.revision.head_sha
            result = {'ref': 'refs/heads/' + branch, 'object': {'sha': sha}}
        elif suffix == '/pulls/7':
            result = {'number': 7, 'state': 'open', 'merged': False, 'merged_at': None,
                      'head': {'ref': self.branch, 'sha': self.revision.head_sha, 'repo': {'id': self.profile.repository_id}},
                      'base': {'ref': self.profile.base_ref, 'sha': self.revision.base_sha, 'repo': {'id': self.profile.repository_id}}}
        elif suffix == '/actions/runs':
            self.run_reads += 1
            page = int(query['page'][0]); result = {'total_count': len(self.runs), 'workflow_runs': self.runs[(page-1)*100:page*100]}
        elif suffix == '/actions/runs/20':
            result = self.run
        elif suffix == '/actions/runs/20/attempts/1/jobs':
            page = int(query['page'][0]); result = {'total_count': len(self.jobs), 'jobs': self.jobs[(page-1)*100:page*100]}
        elif suffix == '/check-runs/50':
            result = self.check
        elif suffix.startswith('/contents/'):
            if query != {'ref': [self.revision.head_sha]}:
                raise AssertionError('mutable workflow lookup')
            result = self.content
        else:
            raise AssertionError('unexpected fixture read')
        result = copy.deepcopy(result)
        if self.mutate:
            result = self.mutate(suffix, query, result)
        return Response(200, result)


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.remote = CITransport()
        self.client = GitHubClient(self.remote.profile, self.remote)

    def observer(self, revision, raw, workflow, jobs):
        self.assertEqual(workflow, self.remote.workflow)
        self.assertEqual(jobs[0]['run_id'], raw['id'])
        return CheckoutEvidence(self.client.profile.identity, raw['id'], raw['run_attempt'],
                                git_hash('blob', workflow), revision.head_sha, (), True)

    def collect(self, *, observer=True, **kwargs):
        collector = GitHubCICollector(self.client, clock=lambda: 1000.,
            checkout_observer=self.observer if observer else None, **kwargs)
        return collector.collect(self.remote.revision, self.remote.branch)

    def test_complete_fixture_collection_passes_exact_ci_and_only_reads(self):
        snapshot = self.collect()
        receipt = evaluate_ci(snapshot.revision, self.client.profile.ci, snapshot, now=1000.)
        self.assertEqual(receipt.selections, ((20, 1, 40, 50),))
        self.assertTrue(snapshot.simulated)
        self.assertTrue(any('/attempts/1/jobs?' in call for call in self.remote.calls))

    def test_default_collector_does_not_invent_checkout_attestation(self):
        snapshot = self.collect(observer=False)
        self.assertFalse(snapshot.runs[0].checkout_attested)
        with self.assertRaises(BoundaryError):
            evaluate_ci(snapshot.revision, self.client.profile.ci, snapshot, now=1000.)

    def test_native_metadata_can_be_read_but_simulated_observer_cannot_enroll_it(self):
        self.remote.simulated = False
        self.assertFalse(self.collect(observer=False).simulated)
        with self.assertRaises(BoundaryError):
            self.collect()

    def test_workflow_bytes_and_type_are_verified_not_just_advertised_sha(self):
        for change in ({'content': base64.b64encode(b'changed').decode()}, {'type': 'symlink'},
                       {'size': True}, {'encoding': 'none'}, {'content': '%%%invalid'}, {'sha': 'b'*40}):
            with self.subTest(change=change), self.assertRaises(BoundaryError):
                original = self.remote.content; self.remote.content = {**original, **change}
                try:
                    self.collect()
                finally:
                    self.remote.content = original

    def test_unexpected_head_base_repository_or_pr_link_blocks_collection(self):
        for change in ({'head_sha': '8'*40}, {'repository': {'id': 102}}, {'head_repository': None},
                       {'pull_requests': []}, {'pull_requests': [{'number': 7, 'head': None, 'base': {}}]},
                       {'run_attempt': True}, {'event': 'pull_request_target'}):
            with self.subTest(change=change), self.assertRaises(BoundaryError):
                original = dict(self.remote.run); self.remote.run.update(change)
                try:
                    self.collect()
                finally:
                    self.remote.run.clear(); self.remote.run.update(original)

    def test_cross_origin_check_link_is_never_followed(self):
        self.remote.jobs[0]['check_run_url'] = 'https://other.invalid/repos/fixture/project/check-runs/50'
        with self.assertRaises(BoundaryError):
            self.collect()
        self.assertFalse(any('/check-runs/' in call for call in self.remote.calls))

    def test_wrong_job_run_attempt_or_head_cannot_borrow_a_check(self):
        for change in ({'run_id': 21}, {'run_attempt': 2}, {'head_sha': '8'*40}):
            with self.subTest(change=change), self.assertRaises(BoundaryError):
                original = self.remote.jobs[0]; self.remote.jobs[0] = {**original, **change}
                try:
                    self.collect()
                finally:
                    self.remote.jobs[0] = original

    def test_wrong_check_producer_or_suite_fails_evaluation(self):
        self.remote.check['app']['id'] = 500
        snapshot = self.collect()
        with self.assertRaises(BoundaryError):
            evaluate_ci(snapshot.revision, self.client.profile.ci, snapshot, now=1000.)

    def test_skipped_job_or_check_cannot_become_ready(self):
        self.remote.jobs[0]['conclusion'] = 'skipped'
        snapshot = self.collect()
        with self.assertRaises(BoundaryError):
            evaluate_ci(snapshot.revision, self.client.profile.ci, snapshot, now=1000.)

    def test_missing_and_duplicate_latest_workflow_block_collection(self):
        for rows in ([], [self.remote.run, {**self.remote.run, 'id': 21}]):
            self.remote.runs = rows
            with self.assertRaises(BoundaryError):
                self.collect()

    def test_run_search_cap_does_not_claim_complete(self):
        self.remote.mutate = lambda path, query, data: {**data, 'total_count': 1000} if path == '/actions/runs' else data
        with self.assertRaises(BoundaryError):
            self.collect()

    def test_short_page_or_boolean_count_does_not_claim_complete(self):
        for count in (2, True):
            self.remote.mutate = lambda path, query, data: {**data, 'total_count': count} if path == '/actions/runs' else data
            with self.assertRaises(BoundaryError):
                self.collect()

    def test_pagination_is_complete_and_duplicate_ids_across_pages_block(self):
        unrelated = [{**copy.deepcopy(self.remote.run), 'id': 100+i, 'workflow_id': 100+i} for i in range(100)]
        self.remote.runs = unrelated + [self.remote.run]
        self.collect()
        self.assertTrue(any('page=2' in path for path in self.remote.calls))
        self.remote.runs[-1] = copy.deepcopy(self.remote.runs[0])
        with self.assertRaises(BoundaryError):
            self.collect()

    def test_rerun_or_new_workflow_run_during_observation_requires_fresh_collection(self):
        def mutate(path, query, data):
            if path == '/actions/runs' and self.remote.run_reads > 1:
                data['workflow_runs'][0]['run_attempt'] = 2
            return data
        self.remote.mutate = mutate
        with self.assertRaises(BoundaryError):
            self.collect()

    def test_current_pr_base_is_reread_after_collection(self):
        count = [0]
        def mutate(path, query, data):
            if path == '/pulls/7':
                count[0] += 1
                if count[0] > 1:
                    data['base']['sha'] = '8'*40
            return data
        self.remote.mutate = mutate
        with self.assertRaises(BoundaryError):
            self.collect()

    def test_pending_run_and_api_failure_never_generate_green(self):
        self.remote.run.update(status='in_progress', conclusion=None)
        snapshot = self.collect()
        with self.assertRaises(BoundaryError):
            evaluate_ci(snapshot.revision, self.client.profile.ci, snapshot, now=1000.)
        def failed(*args):
            raise RemoteError(403)
        self.remote.request = failed
        with self.assertRaises(RemoteError):
            self.collect()

    def test_collection_deadline_is_monotonic_and_bounded(self):
        value = [0.]
        def clock():
            value[0] += 10
            return value[0]
        with self.assertRaises(BoundaryError):
            self.collect(monotonic=clock)
        self.assertLess(len(self.remote.calls), 10)

    def test_checkout_observation_must_bind_the_profile_run_attempt_and_workflow(self):
        for field, value in (('policy_digest', 'b'*64), ('run_id', 21), ('attempt', 2), ('workflow_blob_sha', 'b'*40), ('simulated', False)):
            def wrong(*args):
                return replace(self.observer(*args), **{field: value})
            collector = GitHubCICollector(self.client, clock=lambda: 1000., checkout_observer=wrong)
            with self.subTest(field=field), self.assertRaises(BoundaryError):
                collector.collect(self.remote.revision, self.remote.branch)


if __name__ == '__main__':
    unittest.main()
