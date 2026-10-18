"""Real SQLite/frozen-source operations and a recorded Podman protocol model.

No Podman, container, repository command, Codex, authentication or network runs.
The model distinguishes accepted effects, delayed effects and lost responses.
"""
from dataclasses import replace
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from loopn import BusyController, Controller
from loopn.engineering.contracts import BoundaryError, StopObservation
from loopn.engineering.journal import EngineeringJournal
from loopn.engineering.jobs import OwnedJobs
from loopn.engineering.podman import (
    BackendError, JobPlan, NativePodmanTransport, OfflineJobPolicy, OwnershipError,
    PodmanBackend, Reply, MAX_RESPONSE, container_id, decode_plan, job_name,
)
from loopn.engineering.verification import VerificationProfile
from loopn.engineering.workspace import FrozenTree, SourceFile, freeze_candidate
from test_publication import profile


class RecordedPodman:
    simulated = True

    def __init__(self):
        self.containers, self.calls = {}, []
        self.fail_before = self.lose_after = self.before_effect = None
        self.exists_code = self.inspect_code = None
        self.inspect_bytes = None
        self.immediate_exit = False
        self.exit_code = 0
        self.counter = 0

    def find(self, target):
        return next((row for cid, row in self.containers.items()
                     if target == cid or target == row['Name']), None)

    def materialize(self, args):
        self.counter += 1
        cid = format(self.counter, '064x')
        labels = dict(arg[len('--label='):].split('=', 1) for arg in args if arg.startswith('--label='))
        name = next(arg.split('=', 1)[1] for arg in args if arg.startswith('--name='))
        image = next(arg for arg in args if arg.startswith('sha256:'))
        row = {'Id': cid, 'Name': name, 'Image': image[7:], 'Config': {
            'Labels': labels, 'Env': ['PRIVATE_SYNTHETIC_VALUE'], 'Unused': '/PRIVATE_SYNTHETIC_PATH'},
            'State': {'Status': 'created', 'Running': False, 'ExitCode': 0}}
        self.containers[cid] = row
        return cid

    def request(self, args):
        self.calls.append(args)
        assert args[0] == 'container'
        kind = args[1]
        if self.fail_before == kind:
            self.fail_before = None
            raise RuntimeError('PRIVATE_SYNTHETIC_BACKEND_ERROR')
        if kind in ('create', 'start', 'kill', 'rm') and self.before_effect:
            self.before_effect(kind)
        if kind == 'create':
            answer = Reply(0, (self.materialize(args) + '\n').encode())
        elif kind == 'exists':
            return Reply(self.exists_code if self.exists_code is not None else 0 if self.find(args[-1]) else 1)
        elif kind == 'inspect':
            if self.inspect_code is not None:
                return Reply(self.inspect_code, b'PRIVATE_SYNTHETIC_OUTPUT')
            return Reply(0, self.inspect_bytes if self.inspect_bytes is not None
                         else json.dumps([copy.deepcopy(self.find(args[-1]))]).encode())
        else:
            target = args[-1]
            assert len(target) == 64 and self.find(target) is not None
            row = self.find(target)
            if kind == 'start':
                row['State'] = {'Status': 'exited' if self.immediate_exit else 'running',
                                'Running': not self.immediate_exit, 'ExitCode': self.exit_code}
            elif kind == 'kill':
                assert args[2] == '--signal=KILL'
                row['State'] = {'Status': 'exited', 'Running': False, 'ExitCode': 137}
            elif kind == 'rm':
                assert row['State']['Running'] is False
                del self.containers[target]
            else:
                raise AssertionError('unsupported fixture command')
            answer = Reply(0, (target + '\n').encode())
        if self.lose_after == kind:
            self.lose_after = None
            raise RuntimeError('PRIVATE_SYNTHETIC_LOST_RESPONSE')
        return answer


class OwnedJobTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='loopn-owned-job-fixture-')
        self.root = Path(self.temp.name); self.now = [1000.]
        self.policy = OfflineJobPolicy(str(self.root / 'worker/jobs'))
        self.profile = replace(profile(), job_policy_digest=self.policy.identity,
            verification=VerificationProfile((('/usr/bin/python3', '-c', "print('first')"),
                                             ('/usr/bin/python3', '-c', "print('second')")), 'sha256:' + 'a' * 64))
        self.c = Controller(self.root / 'controller.sqlite', clock=lambda: self.now[0])
        self.journal = EngineeringJournal(self.c)
        self.project = self.c.project('Reusable fixture', self.profile.repository_id, self.profile.document)
        self.phase = self.c.phase(self.project, 1, {'scope': {'paths': ['src/**'], 'network': 'none'},
            'limits': {'max_attempts': 1, 'runtime_seconds': 60}, 'tasks': [
                {'id': 'change', 'kind': 'code', 'depends_on': [], 'acceptance': 'bounded fixture'}]})
        self.c.decide(self.c.request_approval(self.phase, 'owner'), 'owner', grant=True)
        self.task = self.c.read('tasks')[0]['id']
        self.env = self.journal.reserve_simulated(self.task, self.profile, base_sha='6' * 40)
        baseline = FrozenTree((SourceFile('src/main.py', b'value = 1\n'),))
        source = baseline.export(self.root / 'candidate')
        (source / 'src/main.py').write_bytes(b'value = 2\n')
        self.candidate = freeze_candidate(source, envelope=self.env, baseline=baseline,
            policy=self.profile.paths, stopped=StopObservation(self.env.attempt_id, self.env.generation, True))
        self.remote = RecordedPodman(); self.backend = PodmanBackend(self.remote)
        self.jobs = OwnedJobs(self.journal, self.backend)

    def tearDown(self):
        self.c.close(); self.temp.cleanup()

    def prepare(self, **kwargs):
        return self.jobs.prepare(kwargs.get('candidate', self.candidate), kwargs.get('profile', self.profile),
                                 kwargs.get('policy', self.policy), ordinal=kwargs.get('ordinal', 0))

    def calls(self, kind):
        return [call for call in self.remote.calls if call[1] == kind]

    def row(self, ident):
        return self.c.db.execute('SELECT * FROM m2_jobs WHERE id=?', (ident,)).fetchone()

    def plan(self, ident):
        return decode_plan(self.row(ident)['document'])

    def created(self):
        ident = self.prepare(); self.jobs.create(ident)
        return ident

    def running(self):
        ident = self.created(); self.jobs.start(ident)
        return ident

    def restart(self):
        self.c.close()
        self.c = Controller(self.root / 'controller.sqlite', clock=lambda: self.now[0])
        self.journal = EngineeringJournal(self.c)
        self.jobs = OwnedJobs(self.journal, self.backend)

    def test_reservation_replay_is_one_immutable_job_without_backend_calls(self):
        first = self.prepare(); self.assertEqual(first, self.prepare())
        self.assertEqual(self.remote.calls, [])
        self.assertEqual(self.c.db.execute('SELECT COUNT(*) FROM m2_jobs').fetchone()[0], 1)
        self.assertEqual(self.plan(first).tree_sha, self.candidate.frozen.tree_sha)
        self.assertEqual(self.plan(first).envelope, self.env)

    def test_create_and_start_intents_are_committed_before_external_effects(self):
        ident = self.prepare()
        def before(kind):
            row = self.c.db.execute('SELECT * FROM m2_job_operations WHERE job_id=? ORDER BY rowid DESC', (ident,)).fetchone()
            self.assertEqual(row['state'], 'DISPATCHING')
            self.assertEqual(row['kind'], kind.upper())
            self.assertFalse(self.c.db.in_transaction)
        self.remote.before_effect = before
        self.jobs.create(ident); self.jobs.start(ident)
        self.assertEqual(len(self.calls('create')), 1); self.assertEqual(len(self.calls('start')), 1)

    def test_live_generation_journal_reconstruction_does_not_fence_an_inflight_operation(self):
        ident = self.prepare(); operation, _, _ = self.jobs._begin(ident, 'CREATE')
        EngineeringJournal(self.c)
        self.assertEqual(self.c.db.execute('SELECT state FROM m2_job_operations WHERE id=?', (operation,)).fetchone()[0], 'DISPATCHING')

    def test_complete_zero_exit_command_is_removed_with_a_simulated_stop_observation(self):
        self.remote.immediate_exit = True
        ident = self.running()
        self.assertEqual(self.jobs.status(ident)['exit_code'], 0)
        proof = self.jobs.cleanup(ident); proof.require(self.env)
        self.assertTrue(proof.simulated); self.assertEqual(self.row(ident)['state'], 'CLOSED')
        self.assertEqual(self.remote.containers, {})
        self.assertEqual(self.c.read('tasks')[0]['state'], 'ACTIVE')
        self.assertIsNotNone(self.c.db.execute('SELECT 1 FROM m2_slot').fetchone())

    def test_start_requires_an_observed_container_without_implicit_creation(self):
        ident = self.prepare()
        with self.assertRaises(BoundaryError): self.jobs.start(ident)
        self.assertEqual(self.calls('create') + self.calls('start'), [])

    def test_cancel_keeps_the_task_slot_until_owned_job_cleanup_is_confirmed(self):
        ident = self.running(); self.c.cancel(self.task)
        with self.assertRaises(BoundaryError): self.journal.settle_simulated_cancel(self.env)
        proof = self.jobs.cleanup(ident); self.assertTrue(proof.simulated)
        self.journal.settle_simulated_cancel(self.env)
        self.assertEqual(self.c.read('tasks')[0]['state'], 'CANCELLED')
        self.assertIsNone(self.c.db.execute('SELECT 1 FROM m2_slot').fetchone())
        self.assertEqual(len(self.calls('kill')), 1); self.assertEqual(len(self.calls('rm')), 1)

    def test_unknown_create_and_missing_name_never_authorize_another_create_or_release(self):
        ident = self.prepare(); self.remote.fail_before = 'create'
        with self.assertRaises(BackendError): self.jobs.create(ident)
        self.assertEqual(self.jobs.reconcile(ident)['state'], 'UNKNOWN')
        with self.assertRaises(BoundaryError): self.jobs.create(ident)
        with self.assertRaises(BoundaryError): self.jobs.cleanup(ident)
        self.c.cancel(self.task)
        with self.assertRaises(BoundaryError): self.journal.settle_simulated_cancel(self.env)
        self.assertEqual(len(self.calls('create')), 1)

    def test_lost_create_response_adopts_only_matching_recorded_identity_and_never_starts(self):
        ident = self.prepare(); self.remote.lose_after = 'create'
        with self.assertRaises(BackendError): self.jobs.create(ident)
        self.assertIsNone(self.row(ident)['container_id'])
        self.assertEqual(self.jobs.reconcile(ident)['state'], 'CREATED')
        with self.assertRaises(BoundaryError): self.jobs.create(ident)
        self.assertEqual(len(self.calls('create')), 1); self.assertEqual(self.calls('start'), [])

    def test_late_create_after_an_absent_observation_is_still_reconciled(self):
        ident = self.prepare(); self.remote.fail_before = 'create'
        with self.assertRaises(BackendError): self.jobs.create(ident)
        self.assertEqual(self.jobs.reconcile(ident)['state'], 'UNKNOWN')
        # Model the previously dispatched request becoming observable later.
        self.remote.materialize(self.calls('create')[0])
        self.assertEqual(self.jobs.reconcile(ident)['state'], 'CREATED')
        self.jobs.cleanup(ident)
        self.assertEqual(len(self.calls('create')), 1); self.assertEqual(self.calls('start'), [])

    def test_lost_start_response_cannot_start_a_second_process(self):
        ident = self.created(); self.remote.lose_after = 'start'
        with self.assertRaises(BackendError): self.jobs.start(ident)
        self.assertEqual(self.jobs.reconcile(ident)['state'], 'RUNNING')
        with self.assertRaises(BoundaryError): self.jobs.start(ident)
        self.jobs.cleanup(ident)
        self.assertEqual(len(self.calls('start')), 1)

    def test_failed_before_effect_start_is_not_retried_even_when_still_created(self):
        ident = self.created(); self.remote.fail_before = 'start'
        with self.assertRaises(BackendError): self.jobs.start(ident)
        self.assertEqual(self.jobs.reconcile(ident)['state'], 'CREATED')
        with self.assertRaises(BoundaryError): self.jobs.start(ident)
        self.jobs.cleanup(ident)
        self.assertEqual(self.calls('kill'), []); self.assertIsNone(self.row(ident)['exit_code'])

    def test_lost_kill_response_is_reconciled_without_restarting(self):
        ident = self.running(); self.remote.lose_after = 'kill'
        with self.assertRaises(BackendError): self.jobs.cleanup(ident)
        self.assertEqual(self.jobs.reconcile(ident)['state'], 'EXITED')
        self.jobs.cleanup(ident)
        self.assertEqual(len(self.calls('kill')), 1); self.assertEqual(len(self.calls('start')), 1)

    def test_lost_remove_response_is_closed_from_the_recorded_full_id_absence(self):
        ident = self.created(); self.remote.lose_after = 'rm'
        with self.assertRaises(BackendError): self.jobs.cleanup(ident)
        self.assertEqual(self.jobs.reconcile(ident)['state'], 'REMOVED')
        self.jobs.cleanup(ident)
        self.assertEqual(len(self.calls('rm')), 1)

    def test_cleanup_retries_only_safe_full_id_operations_after_a_fresh_read(self):
        ident = self.running(); cid = self.row(ident)['container_id']
        self.remote.fail_before = 'kill'
        with self.assertRaises(BackendError): self.jobs.cleanup(ident)
        self.jobs.cleanup(ident)
        self.assertEqual(len(self.calls('kill')), 2)
        self.assertTrue(all(call[-1] == cid for call in self.calls('kill') + self.calls('rm')))
        self.assertFalse(any('--force' in arg or '--all' in arg or '--replace' in arg
                             for call in self.remote.calls for arg in call))

    def test_conflicting_labels_hold_the_slot_and_never_stop_the_foreign_container(self):
        ident = self.created(); cid = self.row(ident)['container_id']
        self.remote.containers[cid]['Config']['Labels']['io.loopn.plan'] = 'f' * 64
        with self.assertRaises(OwnershipError): self.jobs.reconcile(ident)
        self.assertEqual(self.row(ident)['state'], 'CONFLICT')
        with self.assertRaises(BoundaryError): self.jobs.cleanup(ident)
        self.assertEqual(self.calls('kill') + self.calls('rm'), [])
        self.c.cancel(self.task)
        with self.assertRaises(BoundaryError): self.journal.settle_simulated_cancel(self.env)

    def test_matching_labels_without_a_recorded_create_dispatch_are_not_adopted(self):
        ident = self.prepare(); self.remote.materialize(self.plan(ident).create_arguments(ident))
        with self.assertRaises(OwnershipError): self.jobs.reconcile(ident)
        self.assertEqual(self.row(ident)['state'], 'CONFLICT')
        self.assertEqual(self.calls('kill') + self.calls('rm'), [])

    def test_reused_container_name_is_never_used_as_a_cleanup_target(self):
        ident = self.created(); original = self.row(ident)['container_id']
        del self.remote.containers[original]
        replacement = self.remote.materialize(self.plan(ident).create_arguments(ident))
        self.jobs.cleanup(ident)
        self.assertIn(replacement, self.remote.containers)
        self.assertEqual(self.calls('kill') + self.calls('rm'), [])

    def test_backend_errors_and_bad_json_remain_unknown_not_false_absence(self):
        ident = self.created()
        self.remote.exists_code = 125
        with self.assertRaises(BackendError): self.jobs.reconcile(ident)
        self.assertEqual(self.row(ident)['state'], 'UNKNOWN')
        self.remote.exists_code = None; self.remote.inspect_bytes = b'not-json PRIVATE_SYNTHETIC_VALUE'
        with self.assertRaises(BackendError): self.jobs.reconcile(ident)
        self.assertEqual(self.row(ident)['state'], 'UNKNOWN')
        self.assertEqual(self.calls('rm'), [])

    def test_inspect_disappearance_after_exists_is_an_unknown_read_not_a_cleanup_pass(self):
        ident = self.created(); self.remote.inspect_code = 125
        with self.assertRaises(BackendError): self.jobs.reconcile(ident)
        self.assertEqual(self.row(ident)['state'], 'UNKNOWN')

    def test_invalid_inspection_shapes_types_and_duplicate_keys_are_rejected(self):
        ident = self.created(); plan = self.plan(ident); cid = self.row(ident)['container_id']
        row = copy.deepcopy(self.remote.containers[cid])
        variants = [b'[]', b'{}', b'[null]', json.dumps([row, row]).encode(),
                    json.dumps([{**row, 'State': {'Status': 'running', 'Running': False}}]).encode(),
                    json.dumps([{**row, 'State': {'Status': [], 'Running': False}}]).encode(),
                    json.dumps([{**row, 'State': {'Status': 'exited', 'Running': False, 'ExitCode': True}}]).encode(),
                    json.dumps([row]).encode().replace(b'"ExitCode": 0', b'"ExitCode": 0, "ExitCode": 0'),
                    b' ' * (MAX_RESPONSE + 1)]
        for raw in variants:
            self.remote.inspect_bytes = raw
            with self.subTest(length=len(raw)), self.assertRaises(BackendError):
                self.backend.inspect(ident, plan, cid)

    def test_name_image_and_full_id_identity_are_independently_bound(self):
        ident = self.created(); plan = self.plan(ident); cid = self.row(ident)['container_id']
        row = copy.deepcopy(self.remote.containers[cid])
        for change in ({'Name': 'foreign'}, {'Image': 'b' * 64}, {'Id': 'f' * 64}):
            self.remote.inspect_bytes = json.dumps([{**row, **change}]).encode()
            with self.subTest(field=list(change)), self.assertRaises(OwnershipError):
                self.backend.inspect(ident, plan, cid)

    def test_deadline_is_not_reset_and_new_start_is_blocked_after_time_jump(self):
        ident = self.created(); deadline = self.row(ident)['deadline']
        self.now[0] += 1000
        self.assertTrue(self.jobs.stop_required(ident))
        with self.assertRaises(BoundaryError): self.jobs.start(ident)
        self.assertEqual(self.calls('start'), [])
        self.jobs.cleanup(ident)
        self.assertEqual(self.row(ident)['deadline'], deadline)

    def test_clock_rollback_blocks_new_work_and_requests_cleanup(self):
        ident = self.prepare(); self.now[0] -= 1
        with self.assertRaises(BoundaryError): self.jobs.create(ident)
        self.assertTrue(self.jobs.stop_required(ident)); self.assertEqual(self.calls('create'), [])

    def test_elapsed_attempt_budget_cannot_be_restarted_by_late_job_preparation(self):
        self.now[0] += 61
        with self.assertRaises(BoundaryError): self.prepare()
        self.assertEqual(self.remote.calls, [])

    def test_restart_observes_old_job_but_never_restarts_or_renews_its_grant(self):
        ident = self.running(); self.restart()
        self.assertEqual(self.row(ident)['state'], 'RECONCILING')
        self.assertTrue(self.jobs.stop_required(ident))
        self.assertEqual(self.jobs.reconcile(ident)['state'], 'RUNNING')
        with self.assertRaises(BoundaryError): self.jobs.start(ident)
        self.jobs.cleanup(ident)
        self.assertEqual(len(self.calls('start')), 1)
        self.assertEqual(self.c.read('phases')[0]['state'], 'PAUSED_RECOVERY')
        self.assertEqual(self.c.read('tasks')[0]['state'], 'BLOCKED_RECONCILIATION')

    def test_hard_crash_boundary_after_create_dispatch_reconciles_only_the_same_container(self):
        ident = self.prepare(); _, plan, _ = self.jobs._begin(ident, 'CREATE')
        cid = self.backend.create(ident, plan)
        self.restart()
        self.assertEqual(self.c.db.execute('SELECT state FROM m2_job_operations WHERE job_id=?', (ident,)).fetchone()[0], 'UNKNOWN')
        self.assertEqual(self.jobs.reconcile(ident)['state'], 'CREATED')
        self.assertEqual(self.row(ident)['container_id'], cid)
        with self.assertRaises(BoundaryError): self.jobs.start(ident)
        self.jobs.cleanup(ident); self.assertEqual(self.calls('start'), [])

    def test_crash_before_external_effect_and_absence_does_not_clear_an_unknown_dispatch(self):
        ident = self.prepare(); self.jobs._begin(ident, 'CREATE'); self.restart()
        self.assertEqual(self.jobs.reconcile(ident)['state'], 'UNKNOWN')
        with self.assertRaises(BoundaryError): self.jobs.cleanup(ident)
        with self.assertRaises(BoundaryError): self.jobs.create(ident)
        self.assertEqual(self.calls('create'), [])

    def test_old_generation_unsubmitted_plan_is_not_discarded_from_a_stale_snapshot(self):
        ident = self.prepare(); self.restart()
        with self.assertRaises(BoundaryError): self.jobs.abandon_planned(ident)
        with self.assertRaises(BoundaryError): self.jobs.cleanup(ident)

    def test_live_never_dispatched_cancellation_needs_no_backend_mutation(self):
        ident = self.prepare(); self.c.cancel(self.task)
        self.jobs.cleanup(ident); self.journal.settle_simulated_cancel(self.env)
        self.assertEqual(self.calls('create') + self.calls('kill') + self.calls('rm'), [])

    def test_closed_job_replay_is_observation_only_and_never_reexecutes(self):
        ident = self.created(); self.jobs.cleanup(ident)
        calls = len(self.remote.calls)
        self.jobs.cleanup(ident); self.assertEqual(ident, self.prepare())
        self.assertEqual(len(self.remote.calls), calls)
        with self.assertRaises(BoundaryError): self.jobs.create(ident)

    def test_verification_commands_remain_serial_and_cannot_skip_a_required_command(self):
        with self.assertRaises(BoundaryError): self.prepare(ordinal=1)
        ident = self.prepare()
        with self.assertRaises(BusyController): self.prepare(ordinal=1)
        self.remote.immediate_exit = True
        self.jobs.create(ident); self.jobs.start(ident); self.jobs.cleanup(ident)
        second = self.prepare(ordinal=1)
        self.assertNotEqual(second, ident); self.assertEqual(self.plan(second).ordinal, 1)
        self.assertEqual(self.plan(second).tree_sha, self.plan(ident).tree_sha)

    def test_failed_or_unexecuted_command_cannot_release_the_next_required_command(self):
        self.remote.immediate_exit = True; self.remote.exit_code = 7
        ident = self.running(); self.jobs.cleanup(ident)
        self.assertEqual(self.row(ident)['exit_code'], 7)
        with self.assertRaises(BoundaryError): self.prepare(ordinal=1)

    def test_untracked_external_container_exit_cannot_become_a_successful_command(self):
        ident = self.created(); cid = self.row(ident)['container_id']
        self.remote.containers[cid]['State'] = {'Status': 'exited', 'Running': False, 'ExitCode': 0}
        self.jobs.cleanup(ident)
        self.assertIsNone(self.row(ident)['exit_code'])
        with self.assertRaises(BoundaryError): self.prepare(ordinal=1)

    def test_a_running_observation_clears_a_previous_exit_code(self):
        self.remote.immediate_exit = True
        ident = self.running(); cid = self.row(ident)['container_id']
        self.assertEqual(self.row(ident)['exit_code'], 0)
        self.remote.containers[cid]['State'] = {'Status': 'running', 'Running': True, 'ExitCode': 0}
        self.jobs.reconcile(ident)
        self.assertIsNone(self.row(ident)['exit_code'])
        self.jobs.cleanup(ident)
        self.assertEqual(self.row(ident)['exit_code'], 137)

    def test_policy_change_and_cancellation_block_new_launch_but_allow_owned_cleanup(self):
        ident = self.created()
        changed = replace(self.profile, job_policy_digest=replace(self.policy, cpus=2).identity)
        self.c.change_policy(self.project, changed.document)
        self.assertTrue(self.jobs.stop_required(ident))
        with self.assertRaises(BoundaryError): self.jobs.start(ident)
        self.jobs.cleanup(ident)

    def test_changed_subject_candidate_or_worker_policy_is_not_accepted_as_a_new_job(self):
        for changes in ({'candidate': replace(self.candidate, simulated=False)},
                        {'candidate': replace(self.candidate, changed_paths=())},
                        {'candidate': replace(self.candidate, envelope=replace(self.env, repository_id=102))},
                        {'policy': replace(self.policy, cpus=2)}, {'ordinal': True}):
            with self.subTest(changes=list(changes)), self.assertRaises(BoundaryError):
                self.prepare(**changes)
        self.assertEqual(self.remote.calls, [])

    def test_journal_transaction_failure_prevents_external_dispatch(self):
        ident = self.prepare()
        with mock.patch.object(self.c, 'event', side_effect=RuntimeError('fixture DB failure')):
            with self.assertRaises(RuntimeError): self.jobs.create(ident)
        self.assertEqual(self.row(ident)['state'], 'PLANNED'); self.assertEqual(self.calls('create'), [])
        self.jobs.create(ident); self.assertEqual(len(self.calls('create')), 1)

    def test_raw_inspection_error_environment_and_private_paths_never_reach_events_or_status(self):
        ident = self.created(); self.remote.fail_before = 'start'
        with self.assertRaises(BackendError) as error: self.jobs.start(ident)
        self.assertNotIn('PRIVATE_', str(error.exception))
        output = json.dumps(self.c.read('events')) + json.dumps(self.jobs.status(ident))
        self.assertNotIn('PRIVATE_', output); self.assertNotIn(str(self.root), output)

    def test_corrupt_plan_digest_is_refused_before_any_backend_access(self):
        ident = self.prepare()
        self.c.db.execute("UPDATE m2_jobs SET plan_hash=? WHERE id=?", ('f' * 64, ident))
        with self.assertRaises(BoundaryError): self.jobs.reconcile(ident)
        self.assertEqual(self.remote.calls, [])

    def test_default_native_transport_and_forged_provenance_never_start_a_process(self):
        native = mock.Mock(simulated=False)
        backend = PodmanBackend(native); ident = self.prepare(); plan = self.plan(ident)
        with mock.patch('subprocess.Popen', side_effect=AssertionError('no real job')):
            for action in (lambda: backend.create(ident, plan), lambda: backend.inspect(ident, plan),
                           lambda: backend.start('a' * 64), lambda: backend.stop('a' * 64),
                           lambda: backend.remove('a' * 64), lambda: NativePodmanTransport().request(('container', 'exists', 'a' * 64)),
                           lambda: OwnedJobs(self.journal).prepare(self.candidate, self.profile, self.policy)):
                with self.assertRaises(BoundaryError): action()
        native.request.assert_not_called()

    def test_generated_plan_has_fixed_network_mount_environment_image_and_resource_boundaries(self):
        ident = self.prepare(); plan = self.plan(ident); args = plan.create_arguments(ident)
        self.assertEqual(args[:2], ('container', 'create'))
        for flag in ('--network=none', '--pull=never', '--read-only', '--read-only-tmpfs=false',
                     '--cap-drop=all', '--security-opt=no-new-privileges', '--user=65532:65532',
                     '--userns=keep-id:uid=65532,gid=65532', '--cgroupns=private', '--pid=private',
                     '--ipc=none', '--log-driver=none', '--restart=no', '--image-volume=ignore',
                     '--unsetenv-all', '--http-proxy=false', '--entrypoint=/usr/bin/python3'):
            self.assertIn(flag, args)
        mounts = [arg for arg in args if arg.startswith('--mount=')]
        self.assertEqual(len(mounts), 1)
        self.assertTrue(mounts[0].endswith(',dst=/source,ro=true'))
        self.assertIn(self.env.attempt_id, mounts[0])
        self.assertEqual(args[-3:], (plan.image_id, '-c', "print('first')"))
        self.assertFalse(any(flag.startswith(('--privileged', '--volume=', '--env-host', '--publish', '--rm', '--replace')) for flag in args))
        self.assertEqual(decode_plan(json.dumps(plan.document)).identity, plan.identity)

    def test_worker_policy_bounds_paths_images_commands_and_optional_profile_binding(self):
        for root in ('/tmp/a/../b', 'relative', '/', '/a', '/tmp/a,b', '/tmp/a:b', '/tmp/a\nb'):
            with self.subTest(root=root), self.assertRaises(BoundaryError): OfflineJobPolicy(root)
        for change in ({'cpus': True}, {'cpus': 0}, {'pids': 100000}, {'scratch_bytes': 0}, {'memory_bytes': -1}):
            with self.subTest(change=change), self.assertRaises(BoundaryError): replace(self.policy, **change)
        ident = self.prepare(); plan = self.plan(ident)
        for change in ({'image_id': 'alpine:latest'}, {'command': ('python3',)}, {'runtime_seconds': 61},
                       {'ordinal': True}, {'command': ('/usr/bin/true', 'bad\nvalue')}, {'simulated': 1}):
            with self.subTest(change=list(change)), self.assertRaises(BoundaryError): replace(plan, **change)
        self.assertNotIn('job_policy_digest', profile().document)
        self.assertNotEqual(self.profile.identity, replace(self.profile, job_policy_digest='f' * 64).identity)
        for bad in ('short', 'a' * 63, 'A' * 64, '--all'):
            with self.assertRaises(BoundaryError): container_id(bad)

    def test_recipe_changes_invalidate_the_stored_plan_before_any_external_request(self):
        from loopn.engineering import podman
        ident = self.prepare(); original = self.policy.identity
        with mock.patch.object(podman, 'ARGUMENT_TEMPLATES', podman.ARGUMENT_TEMPLATES + ('--env=REVIEWED_CHANGE=1',)):
            self.assertNotEqual(original, self.policy.identity)
            with self.assertRaises(BoundaryError): self.jobs.reconcile(ident)
        self.assertEqual(self.remote.calls, [])

    def test_stored_plan_decoder_requires_typed_fields_and_bounded_input(self):
        ident = self.prepare(); document = self.plan(ident).document
        for change in ({'command': '/usr/bin/true'}, {'worker_policy': []},
                       {'worker_policy_digest': 'f' * 64}, {'native_execution_enabled': True},
                       {'envelope': {**self.env.__dict__, 'allowed_paths': 'src/'}}):
            with self.subTest(change=list(change)), self.assertRaises(BoundaryError):
                decode_plan(json.dumps({**document, **change}))
        for value in (None, ' ' * (MAX_RESPONSE + 1), b'NaN', b'[]'):
            with self.assertRaises(BoundaryError): decode_plan(value)

    def test_mutating_a_fixture_marker_does_not_enable_the_builtin_native_transport(self):
        backend = PodmanBackend(); backend.simulated = True
        ident = self.prepare(); plan = self.plan(ident)
        with mock.patch('subprocess.Popen', side_effect=AssertionError('no host fallback')):
            with self.assertRaises(BackendError): backend.create(ident, plan)
