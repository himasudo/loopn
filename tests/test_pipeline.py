"""Integrated worker/verifier/publication/CI fault fixtures; no native work.

Real SQLite and source custody, recorded Podman/HTTP/checkouts. No credentials,
external HTTP, containers, repository test commands, model calls or merge.
"""
import base64
import copy
from dataclasses import replace
import json
import os
from pathlib import Path
import unittest
from unittest import mock
import urllib.parse

from loopn.store import encode
from loopn.engineering.ci import PRRevision
from loopn.engineering.collector import CheckoutEvidence, GitHubCICollector
from loopn.engineering.contracts import BoundaryError
from loopn.engineering.github import GitHubClient, GitHubHTTP, RemoteError
from loopn.engineering.pipeline import EngineeringPipeline
from loopn.engineering.publication import OutcomeUnknown, Publisher
from loopn.engineering.verification import RecordedVerification
from loopn.engineering.verifier import WorkerVerification, require_worker_verification
from loopn.engineering.workspace import FrozenTree, SourceFile
from test_collector import CITransport
from test_publication import FakeGitHub, profile
from test_worker import WorkerFixture


class CombinedGitHub:
    simulated = True

    def __init__(self, policy, baseline, task):
        self.profile = policy
        self.publication, self.ci = FakeGitHub(policy, baseline), CITransport()
        self.ci.profile, self.ci.branch = policy, policy.branch(task)

    def request(self, method, path, body=None):
        suffix = urllib.parse.urlsplit(path).path.removeprefix('/repos/' + self.profile.full_name)
        if method == 'GET' and suffix.startswith(('/actions/', '/check-runs/', '/contents/')):
            pr = self.publication.prs[0]
            head = self.publication.refs[pr['head']['ref']]
            base = self.publication.refs[self.profile.base_ref]
            self.ci.revision = PRRevision(self.profile.repository_id, pr['number'], head, base)
            self.ci.run['head_sha'] = head; self.ci.run['head_branch'] = self.ci.branch
            self.ci.run['pull_requests'] = [{'number': pr['number'], 'head': {'sha': head}, 'base': {'sha': base}}]
            self.ci.jobs[0]['head_sha'] = head; self.ci.check['head_sha'] = head
            return self.ci.request(method, path, body)
        return self.publication.request(method, path, body)


class PipelineFixture(WorkerFixture):
    def setUp(self):
        reviewed_ci = CITransport().profile
        with mock.patch('test_worker.profile', return_value=reviewed_ci): super().setUp()
        self.verifier = WorkerVerification(self.jobs)
        self.github = CombinedGitHub(self.profile, self.baseline, self.task)
        self.client = GitHubClient(self.profile, self.github)
        self.publisher = Publisher(self.journal, self.profile, self.client)
        def checkout(revision, run, workflow, jobs):
            return CheckoutEvidence(self.profile.identity, run['id'], run['run_attempt'],
                                    self.profile.ci.required[0].workflow_blob_sha, revision.head_sha, (), True)
        self.collector = GitHubCICollector(self.client, clock=lambda: self.now[0], checkout_observer=checkout)
        self.pipeline = EngineeringPipeline(self.verifier, self.publisher, self.collector)
        self.remote.immediate_exit = True

    def advance(self):
        return self.pipeline.advance(self.candidate, self.policy, public_summary='Change a bounded source value.')

    def verified(self):
        for _ in range(4):
            progress = self.verifier.advance(self.candidate, self.profile, self.policy)
            if progress.receipt is not None: return progress.receipt
        self.fail('fixture verification did not finish')


class WorkerVerificationTests(PipelineFixture):
    def test_all_commands_same_tree_produce_durable_receipt_after_owned_cleanup(self):
        receipt = self.verified()
        self.assertEqual(receipt.exit_codes, (0, 0)); self.assertTrue(receipt.simulated)
        receipt.require(self.candidate, self.profile.verification)
        require_worker_verification(self.journal, self.candidate, self.profile, receipt)
        rows = self.c.db.execute('SELECT * FROM m2_jobs ORDER BY ordinal').fetchall()
        self.assertEqual([row['state'] for row in rows], ['CLOSED', 'CLOSED'])
        self.assertEqual(len({row['container_id'] for row in rows}), 2)
        self.assertEqual(self.c.db.execute('SELECT COUNT(*) FROM m2_verifier_sources').fetchone()[0], 2)
        self.assertEqual(self.c.db.execute('SELECT COUNT(*) FROM m2_verifications').fetchone()[0], 1)
        calls = len(self.remote.calls)
        self.assertEqual(self.verifier.advance(self.candidate, self.profile, self.policy).receipt, receipt)
        self.assertEqual(len(self.remote.calls), calls)

    def test_failure_stops_later_commands_and_cannot_publish(self):
        self.remote.exit_code = 7
        result = self.verifier.advance(self.candidate, self.profile, self.policy)
        self.assertEqual(result.state, 'FAILED')
        self.assertEqual(self.c.db.execute('SELECT COUNT(*) FROM m2_jobs').fetchone()[0], 1)
        self.assertEqual(self.c.db.execute('SELECT COUNT(*) FROM m2_verifications').fetchone()[0], 0)
        forged = RecordedVerification((0, 0)).verify(self.candidate, self.profile.verification, self.root / 'forged')
        with self.assertRaises(BoundaryError): self.publisher.publish(self.candidate, forged, public_summary='Fixture')
        self.assertEqual(self.github.publication.writes, [])

    def test_running_job_waits_without_duplicate_create_or_start(self):
        self.remote.immediate_exit = False
        self.assertEqual(self.verifier.advance(self.candidate, self.profile, self.policy).state, 'WAITING')
        for _ in range(3):
            self.assertEqual(self.verifier.advance(self.candidate, self.profile, self.policy).state, 'WAITING')
        self.assertEqual(sum(c[1] == 'create' for c in self.remote.calls), 1)
        self.assertEqual(sum(c[1] == 'start' for c in self.remote.calls), 1)

    def test_running_job_expiry_stops_owned_container_without_success_receipt(self):
        self.remote.immediate_exit = False
        self.verifier.advance(self.candidate, self.profile, self.policy)
        self.now[0] += 61
        self.assertEqual(self.verifier.advance(self.candidate, self.profile, self.policy).state, 'FAILED')
        self.assertEqual(self.c.db.execute('SELECT COUNT(*) FROM m2_verifications').fetchone()[0], 0)
        self.assertEqual(sum(c[1] == 'kill' for c in self.remote.calls), 1)

    def test_lost_create_does_not_resume_or_start_on_another_tick(self):
        self.channel.lose_after = 'CREATE'
        with self.assertRaises(BoundaryError): self.verifier.advance(self.candidate, self.profile, self.policy)
        calls = len(self.remote.calls)
        self.assertEqual(self.verifier.advance(self.candidate, self.profile, self.policy).state, 'RECONCILIATION_REQUIRED')
        self.assertEqual(len(self.remote.calls), calls)
        self.assertFalse(any(c[1] == 'start' for c in self.remote.calls))

    def test_created_but_unstarted_job_cannot_become_automatic_resume(self):
        ident, _, _ = self.staged(); self.jobs.create(ident)
        self.assertEqual(self.verifier.advance(self.candidate, self.profile, self.policy).state, 'RECONCILIATION_REQUIRED')
        self.assertFalse(any(c[1] == 'start' for c in self.remote.calls))

    def test_recorded_receipt_alone_never_satisfies_worker_policy(self):
        receipt = RecordedVerification((0, 0)).verify(self.candidate, self.profile.verification, self.root / 'recorded')
        with self.assertRaises(BoundaryError): require_worker_verification(self.journal, self.candidate, self.profile, receipt)
        self.assertEqual(self.remote.calls, [])

    def test_corrupt_receipt_or_source_journal_blocks_publication_before_http(self):
        receipt = self.verified()
        self.c.db.execute("UPDATE m2_verifier_sources SET receipt_hash=?", ('e' * 64,))
        with self.assertRaises(BoundaryError): self.publisher.publish(self.candidate, receipt, public_summary='Fixture')
        self.assertEqual(self.github.publication.calls, [])

    def test_candidate_tree_image_command_and_attempt_substitutions_fail(self):
        receipt = self.verified()
        for change in ({'frozen': FrozenTree((SourceFile('src/main.py', b'other\n'),))},
                       {'simulated': False}, {'envelope': replace(self.env, attempt_id='e' * 32)}):
            with self.subTest(change=list(change)), self.assertRaises(BoundaryError):
                require_worker_verification(self.journal, replace(self.candidate, **change), self.profile, receipt)
        self.c.db.execute("UPDATE m2_jobs SET exit_code=1 WHERE ordinal=1")
        with self.assertRaises(BoundaryError): require_worker_verification(self.journal, self.candidate, self.profile, receipt)

    def test_missing_container_identity_and_clock_rollback_cannot_complete_receipt(self):
        receipt = self.verified()
        self.now[0] -= 1
        with self.assertRaises(BoundaryError): require_worker_verification(self.journal, self.candidate, self.profile, receipt)
        self.now[0] += 1
        self.c.db.execute('UPDATE m2_jobs SET container_id=NULL WHERE ordinal=1')
        with self.assertRaises(BoundaryError): require_worker_verification(self.journal, self.candidate, self.profile, receipt)

    def test_missing_stop_or_launch_observation_never_becomes_verified(self):
        self.verified()
        self.c.db.execute("UPDATE m2_job_operations SET state='UNKNOWN' WHERE kind='START'")
        with self.assertRaises(BoundaryError): self.verifier.advance(self.candidate, self.profile, self.policy)
        self.c.db.execute("UPDATE m2_jobs SET state='EXITED' WHERE ordinal=1")
        self.assertIsNone(self.verifier.advance(self.candidate, self.profile, self.policy).receipt)

    def test_completion_record_rollback_does_not_reexecute_commands(self):
        self.verifier.advance(self.candidate, self.profile, self.policy)
        self.verifier.advance(self.candidate, self.profile, self.policy)
        self.c.db.executescript("""CREATE TEMP TRIGGER fail_verifier BEFORE INSERT ON events
            WHEN NEW.action='m2_worker_verification_complete' BEGIN SELECT RAISE(ABORT,'fixture failure'); END;""")
        with self.assertRaises(Exception): self.verifier.advance(self.candidate, self.profile, self.policy)
        self.assertEqual(self.c.db.execute('SELECT COUNT(*) FROM m2_verifications').fetchone()[0], 0)
        calls = len(self.remote.calls); self.c.db.execute('DROP TRIGGER fail_verifier')
        self.assertEqual(self.verifier.advance(self.candidate, self.profile, self.policy).state, 'READY')
        self.assertEqual(len(self.remote.calls), calls)

    def test_policy_or_phase_revocation_blocks_completion_and_native_flags_never_execute(self):
        self.verified(); self.c.change_policy(self.project, {'changed': True})
        with self.assertRaises(BoundaryError): self.verifier.advance(self.candidate, self.profile, self.policy)
        with mock.patch('subprocess.Popen', side_effect=AssertionError('no native agent')):
            with self.assertRaises(BoundaryError): self.pipeline.advance(replace(self.candidate, simulated=False), self.policy, public_summary='Fixture')


class IntegratedPipelineTests(PipelineFixture):
    def complete(self):
        for _ in range(4):
            progress = self.advance()
            if progress.pr_number is not None: return progress
        self.fail('fixture pipeline did not reach publication')

    def test_integrated_source_worker_verifier_pr_and_exact_ci_wait_for_human_merge(self):
        result = self.complete()
        self.assertEqual(result.state, 'AWAITING_MERGE')
        self.assertEqual(self.c.read('tasks')[0]['state'], 'AWAITING_MERGE')
        published = self.github.publication.commits[result.head_sha]
        self.assertEqual(published['tree']['sha'], self.candidate.frozen.tree_sha)
        self.assertIn('recorded simulation only', self.github.publication.prs[0]['body'])
        self.assertEqual(self.c.db.execute('SELECT COUNT(*) FROM m2_slot').fetchone()[0], 1)
        self.assertIsNotNone(self.journal.current_readiness(self.env, self.profile))
        self.assertFalse(any('merge' in path for _, path, _ in self.github.publication.writes))

    def test_pending_ci_then_success_never_reexecutes_worker_or_republishes(self):
        self.github.ci.run['status'] = 'in_progress'; self.github.ci.run['conclusion'] = None
        self.assertEqual(self.complete().state, 'WAITING_CI')
        calls, writes = len(self.remote.calls), len(self.github.publication.writes)
        self.assertEqual(self.advance().state, 'WAITING_CI')
        self.github.ci.run['status'] = 'completed'; self.github.ci.run['conclusion'] = 'success'
        self.assertEqual(self.advance().state, 'AWAITING_MERGE')
        self.assertEqual(len(self.remote.calls), calls); self.assertEqual(len(self.github.publication.writes), writes)

    def test_repeated_review_tick_only_refreshes_ci_and_holds_global_slot(self):
        self.complete(); calls, writes = len(self.remote.calls), len(self.github.publication.writes)
        self.assertEqual(self.advance().state, 'AWAITING_MERGE')
        self.assertEqual(len(self.remote.calls), calls); self.assertEqual(len(self.github.publication.writes), writes)
        self.assertEqual(self.c.db.execute('SELECT COUNT(*) FROM m2_slot').fetchone()[0], 1)

    def test_ci_wait_cannot_certify_a_substituted_candidate(self):
        self.complete()
        changed = replace(self.candidate, frozen=FrozenTree((SourceFile('src/main.py', b'changed again\n'),)))
        with self.assertRaises(BoundaryError): self.pipeline.advance(changed, self.policy, public_summary='Fixture')

    def test_missing_checkout_evidence_is_ci_wait_not_green(self):
        self.collector.checkout_observer = None
        self.assertEqual(self.complete().state, 'WAITING_CI')
        self.assertIsNone(self.journal.current_readiness(self.env, self.profile))

    def test_wrong_check_producer_and_failed_required_job_never_ready(self):
        self.github.ci.check['app']['id'] += 1
        self.assertEqual(self.complete().state, 'WAITING_CI')
        self.assertIsNone(self.journal.current_readiness(self.env, self.profile))

    def test_source_verification_failure_blocks_without_any_github_write(self):
        self.remote.exit_code = 1
        self.assertEqual(self.advance().state, 'FAILED')
        self.assertEqual(self.github.publication.writes, [])
        self.assertEqual(self.c.read('tasks')[0]['state'], 'BLOCKED')

    def test_lost_publishing_response_stays_journaled_and_does_not_repeat_worker(self):
        self.github.publication.lose_after = 'CREATE_REF'
        self.advance(); self.advance()
        with self.assertRaises(RemoteError): self.advance()
        self.assertEqual(self.c.db.execute("SELECT COUNT(*) FROM operations WHERE state='UNKNOWN'").fetchone()[0], 1)
        calls, writes = len(self.remote.calls), len(self.github.publication.writes)
        self.publisher.reconcile(self.env)
        self.assertEqual(len(self.remote.calls), calls); self.assertEqual(len(self.github.publication.writes), writes)

    def test_untrusted_collector_client_cannot_be_swapped_into_pipeline(self):
        other = GitHubCICollector(GitHubClient(self.profile, self.github))
        with self.assertRaises(BoundaryError): EngineeringPipeline(self.verifier, self.publisher, other)


class GatedHTTPWriterTests(unittest.TestCase):
    def setUp(self):
        self.profile = profile(); self.provider = mock.Mock(return_value='SYNTHETIC-TEST-CREDENTIAL')
        self.http = GitHubHTTP(self.profile, self.provider)
        self.prefix = '/repos/' + self.profile.full_name
        self.branch = self.profile.branch('a' * 32)

    def prepare(self, method, suffix, body):
        return self.http.prepare(method, self.prefix + suffix, body)

    def test_pure_writer_serializes_exact_api_methods_without_credentials_or_network(self):
        requests = [('POST', '/git/blobs', {'content': base64.b64encode(b'fixture').decode(), 'encoding': 'base64'}),
            ('POST', '/git/trees', {'tree': [{'path': 'src/a', 'mode': '100644', 'type': 'blob', 'sha': 'b' * 40}]}),
            ('POST', '/git/commits', {'tree': 'b' * 40, 'parents': ['c' * 40], 'message': 'Change a source value.', 'author': self.profile.author.__dict__}),
            ('POST', '/git/refs', {'ref': 'refs/heads/' + self.branch, 'sha': 'b' * 40}),
            ('PATCH', '/git/refs/heads/' + self.branch, {'sha': 'b' * 40, 'force': False}),
            ('POST', '/pulls', {'head': self.branch, 'base': self.profile.base_ref, 'title': 'Bounded change', 'body': 'Review required', 'draft': False})]
        with mock.patch('urllib.request.OpenerDirector.open', side_effect=AssertionError('no HTTP')):
            for method, suffix, body in requests:
                request = self.prepare(method, suffix, body)
                self.assertEqual(request.get_method(), method)
                self.assertEqual(json.loads(request.data), body)
                self.assertNotIn('Authorization', request.headers)
        self.provider.assert_not_called()

    def test_dispatch_remains_closed_even_for_a_valid_prepared_request(self):
        body = {'ref': 'refs/heads/' + self.branch, 'sha': 'b' * 40}
        self.prepare('POST', '/git/refs', body)
        with mock.patch.object(self.http.opener, 'open', side_effect=AssertionError('no network')):
            with self.assertRaises(BoundaryError): self.http.request('POST', self.prefix + '/git/refs', body)
        self.provider.assert_not_called()

    def test_merge_force_admin_other_refs_and_cross_repository_are_rejected(self):
        invalid = [('PUT', '/pulls/1/merge', {}), ('DELETE', '/git/refs/heads/' + self.branch, {}),
            ('PATCH', '/git/refs/heads/' + self.branch, {'sha': 'b' * 40, 'force': True}),
            ('POST', '/git/refs', {'ref': 'refs/heads/trunk', 'sha': 'b' * 40}),
            ('PATCH', '/git/refs/heads/trunk', {'sha': 'b' * 40, 'force': False}),
            ('POST', '/actions/workflows/verify.yml/dispatches', {'ref': 'trunk'}),
            ('POST', '/git/refs?unexpected=1', {'ref': 'refs/heads/' + self.branch, 'sha': 'b' * 40})]
        for method, suffix, body in invalid:
            with self.subTest(suffix=suffix), self.assertRaises(BoundaryError): self.prepare(method, suffix, body)
        with self.assertRaises(BoundaryError): self.http.prepare('POST', '/repos/other/project/git/refs', {})
        self.provider.assert_not_called()

    def test_unsafe_tree_blob_author_base_and_unknown_fields_fail_before_token(self):
        cases = [('/git/trees', {'tree': [{'path': '../outside', 'mode': '100644', 'type': 'blob', 'sha': 'b' * 40}]}),
                 ('/git/trees', {'tree': [{'path': 'src/a', 'mode': '120000', 'type': 'blob', 'sha': 'b' * 40}]}),
                 ('/git/trees', {'tree': [], 'base_tree': 'b' * 40}),
                 ('/git/blobs', {'content': '!!!!', 'encoding': 'base64'}),
                 ('/git/commits', {'tree': 'b' * 40, 'parents': ['c' * 40], 'message': 'x', 'author': {'name': 'ambient', 'email': 'ambient@invalid'}}),
                 ('/pulls', {'head': self.branch, 'base': 'other', 'title': 'x', 'body': 'x', 'draft': False})]
        for suffix, body in cases:
            with self.subTest(suffix=suffix), self.assertRaises(BoundaryError): self.prepare('POST', suffix, body)
        self.provider.assert_not_called()

    def test_encoded_and_double_slash_repository_paths_are_not_accepted(self):
        for path in (self.prefix + '/%2e%2e/other/pulls', self.prefix + '//pulls',
                     self.prefix + '/git/refs/heads/loopn%2ftask-' + 'a' * 32):
            with self.assertRaises(BoundaryError): self.http.prepare('GET', path)
        self.provider.assert_not_called()


if __name__ == '__main__': unittest.main()
