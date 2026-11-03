"""Legacy input is advisory, atomic and never execution/merge authority."""
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from loopn import Controller
from loopn.engineering.contracts import BoundaryError
from loopn.engineering.history import HistoryImporter, parse_registry
from test_publication import profile


def registry(**change):
    row = {'task_id': 'bounded-change', 'title': 'Bounded change', 'status': 'pr_ready_for_review',
           'last_stage': 'ready_for_review', 'published': True, 'task_sha256': 'a'*64,
           'commit_sha': 'b'*40, 'pr_url': 'https://github.com/fixture/project/pull/7',
           'run_dir': '/private/ignored/local/path', **change}
    return json.dumps({'version': 2, 'tasks': {'bounded-change': row}}).encode()


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='loopn-history-')
        self.c = Controller(Path(self.temp.name) / 'controller.sqlite')
        self.profile = profile()
        self.project = self.c.project('Reusable', self.profile.repository_id, self.profile.document)
        self.importer = HistoryImporter(self.c)

    def tearDown(self):
        self.c.close(); self.temp.cleanup()

    def test_import_is_advisory_idempotent_and_retains_no_local_path(self):
        batch = self.importer.import_registry(self.project, self.profile, registry())
        self.assertEqual(self.importer.import_registry(self.project, self.profile, registry()), batch)
        rows = self.importer.records(batch)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['pr_number'], 7)
        self.assertEqual(rows[0]['authority'], 'none')
        self.assertEqual(rows[0]['verification'], 'not_reconciled')
        self.assertNotIn('/private/', repr(rows))
        self.assertEqual(len([x for x in self.c.read('events') if x['action'] == 'm2_advisory_history_imported']), 1)

    def test_merged_historical_claim_does_not_create_or_complete_tasks(self):
        self.importer.import_registry(self.project, self.profile, registry(status='merged_historical'))
        for table in ('phases', 'tasks', 'approvals', 'attempts', 'operations', 'outbox'):
            self.assertEqual(self.c.read(table), [])

    def test_running_or_failed_history_does_not_reserve_a_slot_or_resume(self):
        for status in ('running', 'failed'):
            self.importer.import_registry(self.project, self.profile, registry(status=status))
        self.assertEqual(self.c.read('attempts'), [])
        self.assertEqual(self.c.read('tasks'), [])

    def test_legacy_hardcoded_history_shape_without_task_hash_or_commit_is_supported(self):
        data = {'version': 2, 'tasks': {'legacy-change': {'title': 'Earlier merged work', 'status': 'merged_historical',
                 'published': True, 'pr_url': 'https://github.com/fixture/project/pull/1'}}}
        records = parse_registry(json.dumps(data).encode(), self.profile)
        self.assertIsNone(records[0].task_digest)
        self.assertIsNone(records[0].commit_sha)

    def test_input_is_bounded_strict_json_not_python_or_duplicate_fields(self):
        for value in (b'{}', b'__import__("os")', b'{"version":2,"version":2,"tasks":{}}', b'x' * (512*1024+1)):
            with self.assertRaises(BoundaryError):
                parse_registry(value, self.profile)

    def test_invalid_identity_status_hash_or_boolean_claim_is_rejected(self):
        for change in ({'task_id': 'other'}, {'status': 'APPROVED'}, {'published': 'true'}, {'task_sha256': False},
                       {'commit_sha': []}, {'commit_sha': 'short'}, {'last_stage': 'merge'}, {'title': 'x'*111}):
            with self.subTest(change=change), self.assertRaises(BoundaryError):
                parse_registry(registry(**change), self.profile)

    def test_foreign_or_ambiguous_pr_reference_is_not_imported(self):
        for url in ('https://github.com/other/project/pull/7', 'http://github.com/fixture/project/pull/7',
                    'https://github.com/fixture/project/pull/7?x=y', 'https://github.com/fixture/project/pull/07',
                    'https://github.com/fixture/project/pull/7/merge'):
            with self.subTest(url=url), self.assertRaises(BoundaryError):
                parse_registry(registry(pr_url=url), self.profile)

    def test_unknown_free_text_and_recognizable_credentials_are_not_retained(self):
        secret = 'ghp_' + 'x'*30
        batch = self.importer.import_registry(self.project, self.profile, registry(title='Change ' + secret, error=secret))
        self.assertNotIn(secret, repr(self.importer.records(batch)))
        self.assertNotIn(secret, repr(self.c.read('events')))

    def test_malformed_later_record_prevents_partial_import(self):
        data = json.loads(registry())
        data['tasks']['second-change'] = {'title': 'Bad', 'status': 'APPROVED'}
        with self.assertRaises(BoundaryError):
            self.importer.import_registry(self.project, self.profile, json.dumps(data).encode())
        self.assertEqual(self.c.db.execute('SELECT COUNT(*) FROM m2_history_batches').fetchone()[0], 0)

    def test_transaction_failure_rolls_back_records_and_import_event(self):
        self.c.db.executescript("""CREATE TEMP TRIGGER fail_history BEFORE INSERT ON events
            WHEN NEW.action='m2_advisory_history_imported' BEGIN SELECT RAISE(ABORT,'fixture failure'); END;""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.importer.import_registry(self.project, self.profile, registry())
        self.assertEqual(self.c.db.execute('SELECT COUNT(*) FROM m2_history_batches').fetchone()[0], 0)
        self.assertEqual(self.c.db.execute('SELECT COUNT(*) FROM m2_history_records').fetchone()[0], 0)

    def test_import_is_bound_to_current_project_numeric_repository_and_policy(self):
        for policy in (replace(self.profile, repository_id=202), replace(self.profile, base_ref='other')):
            with self.assertRaises(BoundaryError):
                self.importer.import_registry(self.project, policy, registry())

    def test_same_legacy_name_in_two_projects_has_separate_advisory_identity(self):
        other = replace(self.profile, repository_id=202, full_name='other/project')
        project = self.c.project('Other', other.repository_id, other.document)
        one = self.importer.import_registry(self.project, self.profile, registry(pr_url=''))
        two = self.importer.import_registry(project, other, registry(pr_url=''))
        self.assertNotEqual(one, two)
        self.assertEqual(self.importer.records(one)[0]['legacy_id'], self.importer.records(two)[0]['legacy_id'])


if __name__ == '__main__':
    unittest.main()
