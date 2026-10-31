import json
import os
import tempfile
import unittest
from pathlib import Path

from tools.duo import status_api as sa
from tools.duo.pipeline import SCHEMA as GSCHEMA, goal_state_sha
from tools.duo.supervisor import SCHEMA as JSCHEMA

JID = 'duo-20260101T000000Z-aaaa'
GID = 'goal-20260101T000000Z-bbbb'


def goal_state(**kw):
    st = {'schema': GSCHEMA, 'goal_id': GID, 'status': 'RUNNING', 'created_at': '2026-01-01T00:00:00Z',
          'tasks': [{'status': 'DONE', 'prompt': 'SECRET'}, {'status': 'PENDING'}, {'status': 'DONE'}],
          'plans': [{}], 'max_plans': 3, 'max_tasks': 5, 'planner_says_complete': False,
          'resumes': 1, 'pauses': [], 'publication': {'status': 'PR_OPEN', 'url': 'SECRET'}}
    st.update(kw)
    st['_sha256'] = goal_state_sha(st)
    return st


def job_state(**kw):
    st = {'schema': JSCHEMA, 'job_id': JID, 'status': 'READY_FOR_HUMAN_REVIEW', 'stop_reason': 'SECRET',
          'created_at': '2026-01-01T00:00:00Z', 'budget': {'max_rounds': 3, 'max_minutes': 30},
          'rounds': [{'n': 1, 'outcome': 'approved', 'implement': {'x': 'SECRET'}}],
          'next': {'round': 2, 'step': 'implement'}, 'baseline_commit': 'SECRET'}
    st.update(kw)
    return st


class StatusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'jobs'
        self.root.mkdir()
        self.r = sa.StatusReader(self.root)

    def put(self, ident, name, data):
        d = self.root / ident
        d.mkdir(exist_ok=True)
        (d / name).write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())

    def snapshot(self):
        out = {}
        for p in sorted(self.root.rglob('*')):
            out[str(p)] = (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
        return out

    def test_job_projection_allowlist(self):
        self.put(JID, 'state.json', job_state())
        res = self.r.get_job(JID)
        self.assertEqual(res['outcome'], 'ok')
        rec = res['record']
        self.assertEqual(rec['status'], 'READY_FOR_HUMAN_REVIEW')
        self.assertEqual(rec['rounds_recorded'], 1)
        self.assertEqual(rec['round_outcomes'], {'approved': 1})
        self.assertEqual(rec['max_rounds'], 3)
        self.assertNotIn('SECRET', json.dumps(res))
        self.assertNotIn(str(self.root), json.dumps(res))

    def test_goal_projection_and_listing_order(self):
        self.put(GID, 'state.json', goal_state())
        g2 = 'goal-20250101T000000Z-cccc'
        self.put(g2, 'state.json', goal_state(goal_id=g2))
        res = self.r.get_goal(GID)
        self.assertEqual(res['record']['tasks_by_status'], {'DONE': 2, 'PENDING': 1})
        self.assertEqual(res['record']['checkpoint'], 'current')
        self.assertNotIn('SECRET', json.dumps(res))
        lst = self.r.list_goals()
        self.assertEqual([e['id'] for e in lst['entries']], [g2, GID])
        self.assertEqual(lst, self.r.list_goals())

    def test_missing_root_and_records(self):
        r = sa.StatusReader(self.root / 'nope')
        self.assertEqual(r.list_jobs()['entries'], [])
        self.assertEqual(r.list_jobs()['outcome'], 'not_found')
        self.assertEqual(r.get_job(JID)['outcome'], 'not_found')
        self.assertEqual(self.r.get_job(JID)['outcome'], 'not_found')
        (self.root / JID).mkdir()
        self.assertEqual(self.r.get_job(JID)['outcome'], 'missing_record')
        self.assertEqual(self.r.list_jobs()['entries'][0]['outcome'], 'missing_record')

    def test_bad_records_isolated_in_listing(self):
        self.put(JID, 'state.json', job_state())
        cases = {'duo-a1': b'\xff\xfe', 'duo-a2': b'{not json', 'duo-a3': b'[1]',
                 'duo-a4': json.dumps(job_state(job_id='duo-a4', rounds='x')).encode(),
                 'duo-a5': json.dumps(job_state(job_id='other')).encode()}
        for k, v in cases.items():
            self.put(k, 'state.json', v)
        got = {e['id']: e['outcome'] for e in self.r.list_jobs()['entries']}
        self.assertEqual(got, {JID: 'ok', 'duo-a1': 'invalid_encoding', 'duo-a2': 'malformed_json',
                               'duo-a3': 'invalid_shape', 'duo-a4': 'invalid_shape', 'duo-a5': 'invalid_shape'})

    def test_goal_checksum_and_previous(self):
        st = goal_state()
        bad = dict(st, status='FAILED')
        self.put(GID, 'state.json', bad)
        self.assertEqual(self.r.get_goal(GID)['outcome'], 'checksum_mismatch')
        self.put(GID, 'state.prev.json', goal_state(status='INTERRUPTED'))
        before = self.snapshot()
        res = self.r.get_goal(GID)
        self.assertEqual((res['outcome'], res['record']['checkpoint'], res['record']['status']),
                         ('ok', 'previous', 'INTERRUPTED'))
        self.r.list_goals()
        self.assertEqual(before, self.snapshot())
        self.assertEqual(sorted(os.listdir(self.root / GID)), ['state.json', 'state.prev.json'])

    def test_goal_wrong_types(self):
        self.put(GID, 'state.json', goal_state(tasks='x'))
        self.assertEqual(self.r.get_goal(GID)['outcome'], 'invalid_shape')
        self.put(GID, 'state.json', goal_state(tasks=[1, {'status': 5}], resumes='x', status='sk-secret'))
        self.assertEqual(self.r.get_goal(GID)['outcome'], 'invalid_shape')
        self.put(GID, 'state.json', {'schema': GSCHEMA, '_sha256': 5})
        self.assertEqual(self.r.get_goal(GID)['outcome'], 'checksum_mismatch')

    def test_unknown_values_never_serialized(self):
        secret = 'sk-secret-credential'
        self.put(JID, 'state.json', job_state(
            block_kind=secret, next={'round': 1, 'step': secret},
            rounds=[{'outcome': secret}, {'outcome': 'approved'}]))
        res = self.r.get_job(JID)
        self.assertEqual(res['outcome'], 'ok')
        rec = res['record']
        self.assertEqual((rec['stop_reason_kind'], rec['next_step']), ('other', 'other'))
        self.assertEqual(rec['round_outcomes'], {'approved': 1, 'other': 1})
        self.assertNotIn(secret, json.dumps(res))
        self.put(JID, 'state.json', job_state(status=secret))
        self.assertEqual(self.r.get_job(JID)['outcome'], 'invalid_shape')
        self.put(GID, 'state.json', goal_state(
            tasks=[{'status': secret}, {'status': 'DONE'}], publication={'status': secret}))
        res = self.r.get_goal(GID)
        self.assertEqual(res['record']['tasks_by_status'], {'DONE': 1, 'other': 1})
        self.assertEqual(res['record']['publication_status'], 'other')
        self.assertNotIn(secret, json.dumps(res))
        self.put(GID, 'state.json', goal_state(status=secret))
        self.assertEqual(self.r.get_goal(GID)['outcome'], 'invalid_shape')

    def test_identifiers(self):
        for bad in ('../x', 'duo-../x', 'goal-x', '/etc', JID + '/state.json', '', None, 5):
            self.assertEqual(self.r.get_job(bad)['outcome'], 'invalid_identifier')
        self.assertEqual(self.r.get_goal(JID)['outcome'], 'invalid_identifier')

    def test_symlinks_rejected(self):
        outside = Path(self.tmp.name) / 'outside'
        outside.mkdir()
        (outside / 'state.json').write_text(json.dumps(job_state()))
        os.symlink(outside, self.root / JID)
        self.assertEqual(self.r.get_job(JID)['outcome'], 'unsafe_record')
        self.assertEqual(self.r.list_jobs()['entries'][0]['outcome'], 'unsafe_record')
        os.unlink(self.root / JID)
        (self.root / JID).mkdir()
        os.symlink(outside / 'state.json', self.root / JID / 'state.json')
        self.assertEqual(self.r.get_job(JID)['outcome'], 'unsafe_record')
        # goal: symlinked current state must not fall back to leak external content
        (self.root / GID).mkdir()
        os.symlink(outside / 'state.json', self.root / GID / 'state.json')
        self.assertNotEqual(self.r.get_goal(GID)['outcome'], 'ok')

    def test_non_regular_and_oversized(self):
        (self.root / JID).mkdir()
        os.mkfifo(self.root / JID / 'state.json')
        self.assertEqual(self.r.get_job(JID)['outcome'], 'unsafe_record')
        (self.root / JID / 'state.json').unlink()
        self.put(JID, 'state.json', b'{"a":"' + b'x' * (sa.MAX_RECORD_BYTES + 1) + b'"}')
        self.assertEqual(self.r.get_job(JID)['outcome'], 'record_too_large')

    def test_non_matching_entries_ignored(self):
        (self.root / 'duo-x').write_text('file')
        (self.root / 'other').mkdir()
        self.assertEqual(self.r.list_jobs()['entries'][0]['outcome'], 'unsafe_record')
        self.assertEqual(len(self.r.list_jobs()['entries']), 1)


if __name__ == '__main__':
    unittest.main()
