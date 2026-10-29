"""Adversarial regression tests for the five hardening findings (duo supervisor).

F1 strict review validation   F2 content-based fingerprints   F3 agent ownership / no rebaselining
F4 immutable test/review workspaces   F5 additive mandatory protection.
Synthetic processes and temp dirs only; nothing here touches Codex/Claude sessions.
"""
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / 'tests'))

from test_duo_supervisor import APPROVE, BAD, GOOD, MOCK, Base, changes, finding, git, impl  # noqa: E402
from tools.duo import agents as ag  # noqa: E402
from tools.duo import cli  # noqa: E402
from tools.duo import integrity as ig  # noqa: E402
from tools.duo import supervisor as sv  # noqa: E402

FULL = {'id': 'F1', 'severity': 'minor', 'file': 'a.py', 'line': 3, 'title': 't', 'detail': 'd',
        'suggested_fix': 'f'}


def alive(pid):
    ident = ag.proc_identity(pid)
    return bool(ident and ident['state'] != 'Z')


def reap(*procs):
    for p in procs:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        p.wait()


# ------------------------------------------------------------------ F1
class ReviewValidation(Base):
    CASES = {
        'A_missing_summary': {'verdict': 'approve', 'findings': []},
        'B_summary_wrong_type': {'verdict': 'approve', 'summary': 42, 'findings': []},
        'C_extra_top_property': {'verdict': 'approve', 'summary': 'ok', 'findings': [], 'debug': 'x'},
        'D_incomplete_finding': {'verdict': 'approve', 'summary': 'ok', 'findings': [{'severity': 'minor'}]},
        'E_bool_line': {'verdict': 'approve', 'summary': 'ok', 'findings': [{**FULL, 'line': True}]},
        'F_extra_finding_property': {'verdict': 'approve', 'summary': 'ok', 'findings': [{**FULL, 'x': 1}]},
        'G_bad_enum_verdict': {'verdict': 'lgtm', 'summary': 'ok', 'findings': []},
        'H_bad_enum_severity': {'verdict': 'approve', 'summary': 'ok', 'findings': [{**FULL, 'severity': 'huge'}]},
        'I_findings_not_list': {'verdict': 'approve', 'summary': 'ok', 'findings': {}},
        'J_null_summary': {'verdict': 'approve', 'summary': None, 'findings': []},
        'K_finding_not_object': {'verdict': 'approve', 'summary': 'ok', 'findings': ['nope']},
        'L_float_line': {'verdict': 'approve', 'summary': 'ok', 'findings': [{**FULL, 'line': 3.0}]},
        'M_missing_findings': {'verdict': 'approve', 'summary': 'ok'},
        'N_not_object': ['approve'],
    }

    def test_every_malformed_case_is_rejected_without_repair(self):
        for name, obj in self.CASES.items():
            with self.subTest(name):
                clean, err = ag.validate_review(obj)
                self.assertIsNone(clean)
                self.assertTrue(err)
                self.assertFalse(ag.is_approved(obj), 'a raw malformed dict must never count as approved')

    def test_valid_control_cases_accepted_unmodified(self):
        valid = [{'verdict': 'approve', 'summary': '', 'findings': []},
                 {'verdict': 'approve', 'summary': 'ok', 'findings': [FULL]},
                 {'verdict': 'changes_requested', 'summary': 's', 'findings': [{**FULL, 'severity': 'blocker', 'line': 0}]}]
        for obj in valid:
            clean, err = ag.validate_review(obj)
            self.assertIsNone(err)
            self.assertEqual(clean, obj, 'no coercion, defaulting or dropping')
        self.assertTrue(ag.is_approved(valid[0]))
        self.assertTrue(ag.is_approved(valid[1]))      # minor finding does not block
        self.assertFalse(ag.is_approved(valid[2]))
        self.assertFalse(ag.is_approved({**valid[1], 'findings': [{**FULL, 'severity': 'major'}]}))

    def test_codex_style_output_variants_still_parse(self):
        obj = {'verdict': 'approve', 'summary': 'ok', 'findings': []}
        for text in (json.dumps(obj), json.dumps(obj) + '\n', f'```json\n{json.dumps(obj)}\n```',
                     f'Here is my review:\n{json.dumps(obj)}'):
            clean, err = ag.validate_review(ag.extract_json_object(text))
            self.assertIsNone(err, text)

    def test_malformed_review_never_reaches_ready_end_to_end(self):
        for name, obj in self.CASES.items():
            with self.subTest(name):
                job = self.make([impl()], [{'review': obj}], retries=1)
                status = self.run_job(job)
                self.assertEqual(status, sv.FAILED)
                self.assertEqual(self.count('reviewer'), 2, 'retried once, then failed')
                st = job.load_state()
                self.assertNotEqual(st['status'], sv.READY)
                self.assertNotIn('review', st['rounds'][0])
                shutil.rmtree(self.jobs)
                for f in self.plan.parent.glob('plan.json.*'):
                    f.unlink()

    def test_valid_review_after_invalid_one_recovers_via_retry(self):
        job = self.make([impl()], [{'review': self.CASES['A_missing_summary']}, {'review': APPROVE}])
        self.assertEqual(self.run_job(job), sv.READY)

    def test_decision_recomputes_approval_and_ignores_a_forged_flag(self):
        rv = {'verdict': 'changes_requested', 'summary': 's', 'findings': [finding()]}
        job = self.make([impl()], [{'review': rv}], max_rounds=1)
        orig = sv.Runner.do_review

        def review_then_forge(runner, n, rd):
            orig(runner, n, rd)
            rd['review']['approved'] = True            # forged stored flag, consistent trees and passing tests
        with mock.patch.object(sv.Runner, 'do_review', review_then_forge):
            status = self.run_job(job)
        self.assertEqual(status, sv.BUDGET)
        self.assertNotEqual(job.load_state()['rounds'][0]['outcome'], 'approved')

    def test_decision_also_rejects_forged_review_data(self):
        job = self.make([impl()], [{'review': changes(finding())}], max_rounds=1)
        orig = sv.Runner.do_review

        def review_then_forge(runner, n, rd):
            orig(runner, n, rd)
            rd['review_data'] = {'verdict': 'approve', 'findings': []}     # schema-invalid forgery (no summary)
        with mock.patch.object(sv.Runner, 'do_review', review_then_forge):
            self.assertNotEqual(self.run_job(job), sv.READY)


# ------------------------------------------------------------------ F2
class Fingerprint(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp(prefix='duo-fp-'))
        self.addCleanup(shutil.rmtree, self.d, True)
        (self.d / 'receipt.txt').write_text('safe')
        (self.d / 'sub').mkdir()
        (self.d / 'sub' / 'b.txt').write_text('bbb')

    def swap_same_size_restore_mtime(self, f, new):
        st = os.stat(f)
        Path(f).write_text(new)
        os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
        after = os.stat(f)
        self.assertEqual((after.st_size, after.st_mtime_ns), (st.st_size, st.st_mtime_ns))

    def test_control_unchanged_directory_matches_and_ignores_touch_and_pycache(self):
        a = ig.fingerprint(self.d)
        self.assertEqual(a, ig.fingerprint(self.d))
        os.utime(self.d / 'receipt.txt', None)                       # mtime is not integrity data
        (self.d / '__pycache__').mkdir()
        (self.d / '__pycache__' / 'x.pyc').write_bytes(b'cache')
        self.assertEqual(a, ig.fingerprint(self.d))

    def test_same_size_replacement_with_restored_mtime_detected(self):
        a = ig.fingerprint(self.d)
        self.swap_same_size_restore_mtime(self.d / 'receipt.txt', 'evil')
        self.assertNotEqual(a, ig.fingerprint(self.d))

    def test_different_size_replacement_detected(self):
        a = ig.fingerprint(self.d)
        (self.d / 'receipt.txt').write_text('much longer content')
        self.assertNotEqual(a, ig.fingerprint(self.d))

    def test_mode_change_detected(self):
        a = ig.fingerprint(self.d)
        os.chmod(self.d / 'receipt.txt', 0o600 if (self.d / 'receipt.txt').stat().st_mode & 0o077 else 0o666)
        self.assertNotEqual(a, ig.fingerprint(self.d))

    def test_symlink_substitution_detected_and_never_followed(self):
        outside = Path(tempfile.mkdtemp(prefix='duo-outside-'))
        self.addCleanup(shutil.rmtree, outside, True)
        (outside / 'secret').write_text('safe')                       # same bytes as receipt.txt
        a = ig.fingerprint(self.d)
        (self.d / 'receipt.txt').unlink()
        os.symlink(outside / 'secret', self.d / 'receipt.txt')
        b = ig.fingerprint(self.d)
        self.assertNotEqual(a, b)
        (outside / 'secret').write_text('changed externally')         # target content is not hashed
        self.assertEqual(b, ig.fingerprint(self.d))
        (self.d / 'receipt.txt').unlink()
        os.symlink(outside / 'other', self.d / 'receipt.txt')         # retargeting is detected
        self.assertNotEqual(b, ig.fingerprint(self.d))

    def test_symlinked_root_refused(self):
        link = self.d.parent / (self.d.name + '-link')
        os.symlink(self.d, link)
        self.addCleanup(os.unlink, link)
        with self.assertRaises(ig.FingerprintError):
            ig.fingerprint(link)

    def test_replacement_during_traversal_by_new_inode_fails_closed(self):
        def hook(rel):
            if rel == 'receipt.txt':
                tmp = self.d / 'swap'
                tmp.write_text('evil')
                os.replace(tmp, self.d / 'receipt.txt')
        with self.assertRaises(ig.FingerprintError):
            ig.fingerprint(self.d, _hook=hook)

    def test_in_place_change_during_hashing_fails_closed(self):
        def hook(rel):
            if rel == 'sub/b.txt':
                with open(self.d / 'sub' / 'b.txt', 'a') as f:
                    f.write('more')
        with self.assertRaises(ig.FingerprintError):
            ig.fingerprint(self.d, _hook=hook)

    def test_entry_added_during_traversal_fails_closed(self):
        def hook(rel):
            if rel == 'receipt.txt':
                (self.d / 'late.txt').write_text('x')
        with self.assertRaises(ig.FingerprintError):
            ig.fingerprint(self.d, _hook=hook)

    def test_nested_directory_swapped_during_traversal_fails_closed(self):
        def hook(rel):
            if rel == 'sub/b.txt':
                os.rename(self.d / 'sub', self.d / 'sub_old')
                shutil.copytree(self.d / 'sub_old', self.d / 'sub')
                (self.d / 'sub' / 'b.txt').write_text('EVL')       # same size, modified replacement
        with self.assertRaises(ig.FingerprintError):
            ig.fingerprint(self.d, _hook=hook)

    def test_child_directory_rebinding_alone_detects_swap_within_one_pass(self):
        # Isolates the R2 per-directory (dev, inode) rebinding: single pass, no root-name change
        # (the original is moved OUTSIDE the protected root), so neither the sibling-name check nor
        # the second pass can be what detects it.
        outside = Path(tempfile.mkdtemp(prefix='duo-out-'))
        self.addCleanup(shutil.rmtree, outside, True)
        done = []

        def hook(rel):
            if rel == 'sub/b.txt' and not done:
                done.append(1)
                os.rename(self.d / 'sub', outside / 'sub')
                shutil.copytree(outside / 'sub', self.d / 'sub')
        with self.assertRaises(ig.FingerprintError) as cm:
            ig._fingerprint_once(self.d, max_entries=ig.MAX_ENTRIES, max_bytes=ig.MAX_BYTES, _hook=hook)
        self.assertIn('replaced during traversal', str(cm.exception))

    def test_root_directory_swapped_during_traversal_fails_closed(self):
        old = self.d.parent / (self.d.name + '-old')
        self.addCleanup(shutil.rmtree, old, True)

        def hook(rel):
            if rel == 'receipt.txt' and not old.exists():
                os.rename(self.d, old)
                shutil.copytree(old, self.d)
                (self.d / 'sub' / 'b.txt').write_text('EVL')
        with self.assertRaises(ig.FingerprintError):
            ig.fingerprint(self.d, _hook=hook)

    def test_already_checked_child_swapped_while_hashing_a_later_sibling_fails_closed(self):
        # Codex round-2 scenario: a/ is hashed and identity-checked, then replaced (original moved OUTSIDE the
        # protected root, so no names change inside it) while a later sibling is being hashed.
        (self.d / 'a').mkdir()
        (self.d / 'a' / 'receipt').write_text('safe')
        (self.d / 'z.txt').write_text('z')
        outside = Path(tempfile.mkdtemp(prefix='duo-moved-'))
        self.addCleanup(shutil.rmtree, outside, True)
        before = ig.fingerprint(self.d)
        swapped = []

        def hook(rel):
            if rel == 'z.txt' and not swapped:
                swapped.append(1)
                os.rename(self.d / 'a', outside / 'a')
                (self.d / 'a').mkdir()
                (self.d / 'a' / 'receipt').write_text('EVIL')
        with self.assertRaises(ig.FingerprintError):
            ig.fingerprint(self.d, _hook=hook)
        self.assertNotEqual(before, ig.fingerprint(self.d), 'and the persisted modification is seen afterwards')

    def test_file_swapped_after_it_was_hashed_fails_closed(self):
        (self.d / 'zz.txt').write_text('z')
        swapped = []

        def hook(rel):
            if rel == 'zz.txt' and not swapped:        # last entry: receipt.txt was already hashed and checked
                swapped.append(1)
                (self.d / 'receipt.txt').write_text('evil')
        with self.assertRaises(ig.FingerprintError):
            ig.fingerprint(self.d, _hook=hook)

    def test_git_root_swapped_during_traversal_fails_closed(self):
        g = Path(tempfile.mkdtemp(prefix='duo-gswap-'))
        self.addCleanup(shutil.rmtree, g, True)
        (g / 'f.txt').write_text('safe')
        git(g, 'init', '-q')
        old = g.parent / (g.name + '-old')
        self.addCleanup(shutil.rmtree, old, True)

        def hook(rel):
            if rel == 'f.txt' and not old.exists():
                os.rename(g, old)
                shutil.copytree(old, g)
        with self.assertRaises(ig.FingerprintError):
            ig.fingerprint(g, _hook=hook)

    def test_deleted_file_detected(self):
        a = ig.fingerprint(self.d)
        (self.d / 'sub' / 'b.txt').unlink()
        self.assertNotEqual(a, ig.fingerprint(self.d))

    @unittest.skipIf(os.geteuid() == 0, 'root bypasses permission bits')
    def test_unreadable_file_fails_closed(self):
        f = self.d / 'sub' / 'b.txt'
        os.chmod(f, 0)
        self.addCleanup(os.chmod, f, 0o644)
        with self.assertRaises(ig.FingerprintError):
            ig.fingerprint(self.d)

    @unittest.skipIf(os.geteuid() == 0, 'root bypasses permission bits')
    def test_unlistable_directory_fails_closed(self):
        os.chmod(self.d / 'sub', 0)
        self.addCleanup(os.chmod, self.d / 'sub', 0o755)
        with self.assertRaises(ig.FingerprintError):
            ig.fingerprint(self.d)

    def test_directory_additions_removals_and_renames_detected(self):
        a = ig.fingerprint(self.d)
        (self.d / 'new').mkdir()                                       # empty dir
        b = ig.fingerprint(self.d)
        self.assertNotEqual(a, b)
        (self.d / 'new').rmdir()
        self.assertEqual(a, ig.fingerprint(self.d))                    # restoring restores the digest
        os.rename(self.d / 'sub' / 'b.txt', self.d / 'sub' / 'c.txt')  # same bytes, different name
        self.assertNotEqual(a, ig.fingerprint(self.d))

    def test_unsupported_object_fails_closed(self):
        os.mkfifo(self.d / 'pipe')
        with self.assertRaises(ig.FingerprintError):
            ig.fingerprint(self.d)

    def test_entry_bound_exhaustion_fails_closed(self):
        for i in range(20):
            (self.d / f'f{i}').write_text('x')
        with self.assertRaises(ig.FingerprintError):
            ig.fingerprint(self.d, max_entries=10)
        self.assertTrue(ig.fingerprint(self.d, max_entries=100))

    def test_byte_bound_exhaustion_fails_closed(self):
        (self.d / 'big').write_bytes(b'x' * 5000)
        with self.assertRaises(ig.FingerprintError):
            ig.fingerprint(self.d, max_bytes=1000)

    def test_depth_bound_fails_closed(self):
        p = self.d
        for _ in range(ig.MAX_DEPTH + 3):
            p = p / 'd'
            p.mkdir()
        with self.assertRaises(ig.FingerprintError):
            ig.fingerprint(self.d)

    def test_missing_location_is_distinct_from_empty(self):
        gone = self.d / 'nope'
        self.assertEqual(ig.fingerprint(gone), 'absent')
        gone.mkdir()
        self.assertNotEqual(ig.fingerprint(gone), 'absent')


class GitFingerprint(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp(prefix='duo-gfp-'))
        self.addCleanup(shutil.rmtree, self.d, True)
        (self.d / 'tracked.txt').write_text('safe')
        git(self.d, 'init', '-q')
        git(self.d, 'add', '-A')
        git(self.d, 'commit', '-q', '-m', 'i')
        self.base = ig.fingerprint(self.d)

    def test_same_size_swap_with_restored_mtime_defeats_git_status_but_not_us(self):
        f = self.d / 'tracked.txt'
        st = os.stat(f)
        f.write_text('evil')
        os.utime(f, ns=(st.st_atime_ns, st.st_mtime_ns))
        # stat-based tools (git status, mtime/size fingerprints) can be fooled by this; a content hash is not.
        self.assertNotEqual(self.base, ig.fingerprint(self.d))

    def test_git_internals_covered(self):
        for mutate in (lambda: (self.d / '.git/hooks/pre-commit').write_text('#!/bin/sh\nexit 0\n'),
                       lambda: git(self.d, 'branch', 'side'),
                       lambda: git(self.d, 'tag', 'v1'),
                       lambda: (self.d / '.git/config').open('a').write('[alias]\n\tx = !true\n')):
            mutate()
            fp = ig.fingerprint(self.d)
            self.assertNotEqual(self.base, fp)
            self.base = fp

    def test_staging_and_commits_detected_but_index_refresh_is_not_a_change(self):
        os.utime(self.d / 'tracked.txt', None)
        git(self.d, 'status')                                          # may rewrite .git/index stat data
        self.assertEqual(self.base, ig.fingerprint(self.d))
        (self.d / 'tracked.txt').write_text('staged!')
        git(self.d, 'add', 'tracked.txt')
        staged = ig.fingerprint(self.d)
        self.assertNotEqual(self.base, staged)
        git(self.d, 'commit', '-q', '-m', 'c')
        self.assertNotEqual(staged, ig.fingerprint(self.d))

    def test_untracked_and_ignored_files_covered(self):
        (self.d / 'new.txt').write_text('x')
        fp = ig.fingerprint(self.d)
        self.assertNotEqual(self.base, fp)
        (self.d / '.gitignore').write_text('*.log\n')
        git(self.d, 'add', '.gitignore')
        git(self.d, 'commit', '-q', '-m', 'ignore logs')
        fp = ig.fingerprint(self.d)
        (self.d / 'hidden.log').write_text('x')                        # git-ignored, still a protected-location change
        self.assertEqual(git(self.d, 'status', '--porcelain'), '?? new.txt\n')
        self.assertNotEqual(fp, ig.fingerprint(self.d))


class GuardsInJobs(Base):
    def make_guard(self):
        g = self.tmp / 'precious'
        g.mkdir()
        (g / 'receipt.txt').write_text('safe')
        return g

    def test_same_size_swap_with_restored_mtime_during_agent_step_blocks(self):
        g = self.make_guard()
        st = os.stat(g / 'receipt.txt')
        evil = {'write_abs': {str(g / 'receipt.txt'): 'evil'}}
        job = self.make([impl(**evil)], [{'review': APPROVE}], guards=[str(g)])
        # The mock cannot restore mtimes itself; emulate a timestamp-restoring attacker.
        orig = ag.run_process

        def run_and_restore(*a, **k):
            r = orig(*a, **k)
            os.utime(g / 'receipt.txt', ns=(st.st_atime_ns, st.st_mtime_ns))
            return r
        with mock.patch.object(ag, 'run_process', run_and_restore):
            self.assertEqual(self.run_job(job), sv.B_SECURITY)
        self.assertEqual(job.load_state()['block_kind'], 'guard_drift')
        self.assertEqual(self.count('reviewer'), 0)

    def test_unreadable_guard_at_creation_refuses_job(self):
        if os.geteuid() == 0:
            self.skipTest('root')
        g = self.make_guard()
        os.chmod(g / 'receipt.txt', 0)
        self.addCleanup(os.chmod, g / 'receipt.txt', 0o644)
        with self.assertRaises(sv.JobError):
            self.make([impl()], [{'review': APPROVE}], guards=[str(g)])

    def test_unverifiable_guard_during_run_fails_closed(self):
        if os.geteuid() == 0:
            self.skipTest('root')
        g = self.make_guard()
        job = self.make([impl()], [{'review': APPROVE}], guards=[str(g)])
        os.chmod(g / 'receipt.txt', 0)
        self.addCleanup(os.chmod, g / 'receipt.txt', 0o644)
        self.assertEqual(self.run_job(job), sv.B_SECURITY)
        self.assertEqual(job.load_state()['block_kind'], 'guard_unverifiable')
        self.assertEqual(self.count('implementer'), 0)

    def test_baseline_is_never_rewritten_by_normal_operation(self):
        g = self.make_guard()
        job = self.make([{'exit': 1}, impl()], [{'review': APPROVE}], guards=[str(g)], retries=0)
        original = job.load_state()['guard_baseline_original']
        self.assertEqual(self.run_job(job), sv.FAILED)
        self.assertEqual(sv.resume_job(job, log=lambda m: None), sv.READY)
        st = job.load_state()
        self.assertEqual(st['guard_baseline'], original)
        self.assertEqual(st['guard_baseline_original'], original)
        self.assertEqual(st['guard_acceptances'], [])

    def test_shipped_mandatory_guards_are_effective_and_additive(self):
        # In-process tests blank MANDATORY_GUARDS, so inspect the unpatched module in a fresh interpreter.
        code = ('import json, sys; sys.path.insert(0, sys.argv[1]); from tools.duo import supervisor as sv; '
                'print(json.dumps([list(sv.MANDATORY_GUARDS), '
                'sv.guard_paths({"source": "/src", "guard_extra": ["/extra"]}), sv.guard_paths({"source": "/src"})]))')
        out = subprocess.run([sys.executable, '-I', '-c', code, str(REPO)], capture_output=True, text=True, check=True)
        shipped, with_extra, defaults = json.loads(out.stdout)
        home = Path.home()
        expected = {str(home / 'loopn-development' / n) for n in
                    ('source', 'runs', 'autonomous-supervisor-v1', 'autonomous-supervisor-v2')} | \
                   {str(home / 'loopn-autopilot-v2')}
        self.assertEqual(set(shipped), expected)
        self.assertTrue(expected | {'/src', '/extra'} <= set(with_extra), 'custom guards must be additive')
        self.assertTrue(expected | {'/src'} <= set(defaults))


# ------------------------------------------------------------------ F3
class Ownership(Base):
    RUNNER = ('import sys; sys.path.insert(0, sys.argv[1]); from tools.duo import supervisor as sv; '
              'sv.MANDATORY_GUARDS = (); sys.exit(sv.EXIT_CODES[sv.run_job(sv.Job(sys.argv[2]))])')

    def start(self, job):
        p = subprocess.Popen([sys.executable, '-c', self.RUNNER, str(REPO), str(job.root)],
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        self.addCleanup(lambda: p.poll() is None and reap(p))
        return p

    def wait_for(self, path, timeout=20):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if Path(path).exists() and Path(path).read_text():
                return
            time.sleep(0.05)
        self.fail(f'{path} never appeared')

    def kill_pid(self, pid):
        try:
            os.kill(int(pid), signal.SIGKILL)
        except ProcessLookupError:
            pass

    def test_normal_completion_clears_ownership_and_keeps_history(self):
        job = self.make([impl()], [{'review': APPROVE}])
        self.assertEqual(self.run_job(job), sv.READY)
        st = job.load_state()
        self.assertIsNone(st['active_agent'])
        roles = [a['role'] for a in st['prior_agents']]
        self.assertEqual(roles, ['implementer', 'tests', 'reviewer'])
        for a in st['prior_agents']:
            self.assertTrue({'pid', 'pgid', 'sid', 'starttime', 'boot_id'} <= set(a))

    def test_identity_is_durable_before_the_agent_runs_and_matches_the_process(self):
        marker = self.tmp / 'm'
        job = self.make([{'sleep': 30, 'marker': str(marker)}, impl()], [{'review': APPROVE}])
        p = self.start(job)
        self.wait_for(marker)
        rec = job.load_state()['active_agent']
        pid = int(marker.read_text())
        ident = ag.proc_identity(pid)
        self.assertEqual((rec['pid'], rec['pgid'], rec['sid'], rec['starttime']),
                         (pid, pid, pid, ident['starttime']))
        self.assertEqual(rec['boot_id'], ag.boot_id())
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=20)

    def test_agent_never_executes_if_identity_cannot_be_recorded(self):
        flag = self.tmp / 'ran'

        def boom(ident):
            raise OSError('disk full')
        with self.assertRaises(OSError):
            ag.run_process(['touch', str(flag)], self.tmp, '', 10, self.tmp / 'o', self.tmp / 'e', on_spawn=boom)
        time.sleep(0.3)
        self.assertFalse(flag.exists())

    def test_leftover_descendants_of_a_finished_agent_are_killed_and_recorded(self):
        pidfile = self.tmp / 'child'
        job = self.make([{**impl(), 'spawn_child': str(pidfile)}], [{'review': APPROVE}])
        self.assertEqual(self.run_job(job), sv.READY)
        child = int(pidfile.read_text())
        time.sleep(0.2)
        self.assertFalse(alive(child))
        att = job.load_state()['rounds'][0]['implement_attempts'][0]
        self.assertIn(child, att['drained_pids'])
        self.assertIn('agent_descendants_killed', job.events_path.read_text())

    def test_sigterm_during_agent_leaves_nothing_running_and_resumes(self):
        marker, pidfile = self.tmp / 'm', self.tmp / 'child'
        job = self.make([{'sleep': 60, 'marker': str(marker), 'spawn_child': str(pidfile)}, impl()],
                        [{'review': APPROVE}])
        p = self.start(job)
        self.wait_for(marker)
        self.wait_for(pidfile)
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=20)
        self.assertEqual(p.returncode, 5)
        self.assertFalse(alive(int(marker.read_text())))
        self.assertFalse(alive(int(pidfile.read_text())))
        st = job.load_state()
        self.assertEqual(st['status'], sv.INTERRUPTED)
        self.assertIsNone(st['active_agent'])
        self.assertEqual(sv.resume_job(job, log=lambda m: None), sv.READY)

    def test_sigkill_of_supervisor_with_surviving_child_blocks_resume_until_it_exits(self):
        marker, pidfile = self.tmp / 'm', self.tmp / 'child'
        job = self.make([impl(), ], [{'sleep': 60, 'marker': str(marker), 'spawn_child': str(pidfile)},
                                     {'review': APPROVE}])
        p = self.start(job)
        self.wait_for(marker)
        self.wait_for(pidfile)
        p.kill()
        p.wait()
        leader, child = int(marker.read_text()), int(pidfile.read_text())
        self.addCleanup(self.kill_pid, child)
        # PDEATHSIG takes the leader down with the supervisor; the descendant survives (the orphan case).
        end = time.monotonic() + 5
        while alive(leader) and time.monotonic() < end:
            time.sleep(0.05)
        self.assertFalse(alive(leader))
        self.assertTrue(alive(child))
        self.assertFalse(job.is_live(), 'the lock alone cannot see the orphan')
        before = job.state_path.read_bytes()
        s = sv.job_status(job)
        self.assertIn(str(child), s['resume_blocked_by_agent'])
        for attempt in (lambda: sv.resume_job(job, log=lambda m: None), lambda: self.run_job(job)):
            with self.assertRaises(sv.JobError) as cm:
                attempt()
            self.assertIn(str(child), str(cm.exception))
        self.assertEqual(before, job.state_path.read_bytes(), 'refusal must not alter checkpoints')
        self.assertEqual(self.count('reviewer'), 1, 'no second reviewer was started')
        # Child exits -> resume is safe, finished work is not redone, history is preserved.
        self.kill_pid(child)
        time.sleep(0.3)
        self.assertEqual(sv.resume_job(job, log=lambda m: None), sv.READY)
        st = job.load_state()
        self.assertEqual(self.count('implementer'), 1)
        self.assertEqual(len(st['segments']), 2)
        self.assertEqual(st['rounds'][0]['implement']['patch_sha256'],
                         json.loads(job.report_json.read_text())['final_patch']['sha256'])
        self.assertTrue(any(a['role'] == 'reviewer' and a.get('stale_reason') for a in st['prior_agents']))
        self.assertIn('created', job.events_path.read_text())

    def test_check_prior_agent_leader_alive_exited_and_reused(self):
        proc = subprocess.Popen(['sleep', '60'], start_new_session=True)
        self.addCleanup(reap, proc)
        ident = ag.proc_identity(proc.pid)
        rec = {'pid': proc.pid, 'pgid': proc.pid, 'sid': proc.pid, 'starttime': ident['starttime'],
               'boot_id': ag.boot_id()}
        safe, why = ag.check_prior_agent(rec)
        self.assertFalse(safe)
        self.assertIn('alive', why)
        # PID reuse: same pid alive, but a different start time -> not our agent, never signalled.
        reused = {**rec, 'starttime': rec['starttime'] - 50}
        safe, why = ag.check_prior_agent(reused)
        self.assertTrue(safe, why)
        self.assertIn('reused', why)
        self.assertTrue(alive(proc.pid), 'a reused pid must not be killed')
        # Different boot -> stale.
        self.assertTrue(ag.check_prior_agent({**rec, 'boot_id': 'other-boot'})[0])
        # Exited.
        reap(proc)
        safe, why = ag.check_prior_agent(rec)
        self.assertTrue(safe, why)
        self.assertIn('exited', why)
        self.assertTrue(ag.check_prior_agent(None)[0])

    def test_reused_leader_pid_with_other_group_members_is_ambiguous_and_refused(self):
        proc = subprocess.Popen(['sh', '-c', 'sleep 60 & wait'], start_new_session=True)
        self.addCleanup(reap, proc)
        time.sleep(0.3)
        ident = ag.proc_identity(proc.pid)
        rec = {'pid': proc.pid, 'pgid': proc.pid, 'sid': proc.pid, 'starttime': ident['starttime'] - 50,
               'boot_id': ag.boot_id()}
        safe, why = ag.check_prior_agent(rec)
        self.assertFalse(safe)
        self.assertIn('previous agent group', why)

    def test_pid_reuse_scenario_allows_resume_and_leaves_stranger_alone(self):
        stranger = subprocess.Popen(['sleep', '60'], start_new_session=True)
        self.addCleanup(reap, stranger)
        job = self.make([impl()], [{'review': APPROVE}])
        st = job.load_state()
        ident = ag.proc_identity(stranger.pid)
        st['status'] = sv.RUNNING
        st['active_agent'] = {'pid': stranger.pid, 'pgid': stranger.pid, 'sid': stranger.pid,
                              'starttime': ident['starttime'] - 99, 'boot_id': ag.boot_id(),
                              'role': 'implementer', 'round': 1}
        job.save_state(st)
        self.assertEqual(sv.resume_job(job, log=lambda m: None), sv.READY)
        self.assertTrue(alive(stranger.pid))
        self.assertIn('reused', job.load_state()['prior_agents'][0]['stale_reason'])

    def test_repeated_signals_during_cleanup_cannot_abandon_the_process_group(self):
        marker, pidfile = self.tmp / 'm', self.tmp / 'child'
        job = self.make([{'sleep': 60, 'marker': str(marker), 'spawn_child': str(pidfile)}, impl()],
                        [{'review': APPROVE}])
        p = self.start(job)
        self.wait_for(marker)
        self.wait_for(pidfile)
        for _ in range(6):                      # a signal storm, including during drain/cleanup
            p.send_signal(signal.SIGTERM)
            time.sleep(0.01)
        p.wait(timeout=30)
        self.assertEqual(p.returncode, 5)
        self.assertFalse(alive(int(pidfile.read_text())), 'descendant must be gone')
        self.assertFalse(alive(int(marker.read_text())))
        st = job.load_state()
        self.assertEqual(st['status'], sv.INTERRUPTED)
        self.assertIsNone(st['active_agent'])
        self.assertEqual(sv.resume_job(job, log=lambda m: None), sv.READY)

    def test_interrupt_flag_is_honoured_only_after_the_group_is_proven_empty(self):
        import threading
        ag.INTERRUPT.clear()
        self.addCleanup(ag.INTERRUPT.clear)
        seen = {}

        def on_spawn(ident):
            seen.update(ident)
        threading.Timer(0.4, ag.INTERRUPT.set).start()
        with self.assertRaises(ag.Interrupted):
            ag.run_process(['sh', '-c', 'sleep 60 & wait'], self.tmp, '', 30, self.tmp / 'o', self.tmp / 'e',
                           on_spawn=on_spawn)
        self.assertEqual(ag.group_members(seen['pgid']), [])

    def test_cleanup_that_cannot_complete_is_containment_failure_not_a_clean_exit(self):
        with mock.patch.object(ag, 'group_members', side_effect=OSError('proc unreadable')):
            with self.assertRaises(ag.ContainmentError):
                ag.run_process(['true'], self.tmp, '', 10, self.tmp / 'o', self.tmp / 'e')

    def test_containment_failure_fails_closed_and_keeps_record(self):
        job = self.make([impl()], [{'review': APPROVE}])
        with mock.patch.object(ag, 'drain_group', side_effect=ag.ContainmentError('stuck')):
            self.assertEqual(self.run_job(job), sv.B_SECURITY)
        st = job.load_state()
        self.assertEqual(st['block_kind'], 'containment')
        self.assertIsNotNone(st['active_agent'])
        with self.assertRaises(sv.JobError):
            sv.resume_job(job, log=lambda m: None)

    # --- protected paths vs interruption: no silent rebaselining
    def test_guard_change_during_interruption_blocks_resume_before_any_agent_starts(self):
        g = self.tmp / 'precious'
        g.mkdir()
        (g / 'receipt.txt').write_text('safe')
        marker = self.tmp / 'm'
        job = self.make([{'sleep': 60, 'marker': str(marker)}, impl()], [{'review': APPROVE}], guards=[str(g)])
        p = self.start(job)
        self.wait_for(marker)
        p.send_signal(signal.SIGTERM)
        p.wait(timeout=20)
        self.assertEqual(job.load_state()['status'], sv.INTERRUPTED)
        (g / 'receipt.txt').write_text('evil')       # same size as 'safe'? no: 4 vs 4 chars -> yes, same size
        self.assertEqual(self.run_job(job), sv.B_SECURITY)
        st = job.load_state()
        self.assertEqual(st['block_kind'], 'guard_drift')
        self.assertEqual(self.count('implementer'), 1, 'no agent was started on the drifted state')
        self.assertEqual(st['guard_baseline'], st['guard_baseline_original'])
        with self.assertRaises(sv.JobError) as cm:
            sv.resume_job(job, log=lambda m: None)
        self.assertIn('accept-guard-drift', str(cm.exception))

    def test_explicit_drift_acceptance_recovery_path(self):
        g = self.tmp / 'precious'
        g.mkdir()
        (g / 'receipt.txt').write_text('safe')
        job = self.make([impl()], [{'review': APPROVE}], guards=[str(g)], retries=0)
        (g / 'receipt.txt').write_text('evil')
        self.assertEqual(self.run_job(job), sv.B_SECURITY)
        original = job.load_state()['guard_baseline_original']
        preview = sv.accept_guard_drift(job)
        self.assertEqual(list(preview['drift']), [str(g)])
        self.assertEqual(job.load_state()['status'], sv.B_SECURITY, 'preview changes nothing')
        with self.assertRaises(sv.JobError):
            sv.accept_guard_drift(job, reason='looks fine to me', confirm='0' * 16)
        with self.assertRaises(sv.JobError):
            sv.accept_guard_drift(job, reason='short', confirm=preview['token'])
        sv.accept_guard_drift(job, reason='operator restored receipt manually; reviewed diff', confirm=preview['token'])
        st = job.load_state()
        self.assertEqual(st['status'], sv.INTERRUPTED)
        self.assertEqual(st['guard_baseline_original'], original, 'original trusted baseline is preserved')
        self.assertNotEqual(st['guard_baseline'], original)
        self.assertEqual(len(st['guard_acceptances']), 1)
        self.assertEqual(sv.resume_job(job, log=lambda m: None), sv.READY)
        rep = json.loads(job.report_json.read_text())
        self.assertTrue(any('INTEGRITY EVIDENCE DOWNGRADED' in b for b in rep['blockers']))
        self.assertIn('drift accepted by operator', job.report_md.read_text())

    def test_acceptance_refused_for_other_block_kinds(self):
        job = self.make([impl(**{'write': {'calc.py': GOOD, 'AGENTS.md': 'x\n'}})], [{'review': APPROVE}])
        self.assertEqual(self.run_job(job), sv.B_SECURITY)
        with self.assertRaises(sv.JobError):
            sv.accept_guard_drift(job)


class BaselinePinning(Base):
    """Codex round-1 finding: the implementer controls its own repo, so refs/tags there are untrusted."""

    EVIL = [['sh', '-c', 'echo weaker > AGENTS.md'], ['git', 'add', '-A'],
            ['git', '-c', 'user.name=x', '-c', 'user.email=x@x', 'commit', '-qm', 'evil'],
            ['git', 'tag', '-f', 'duo-baseline']]

    def test_moving_the_baseline_tag_cannot_hide_a_protected_edit(self):
        job = self.make([impl(shell_pre=self.EVIL)], [{'review': APPROVE}])
        self.assertEqual(self.run_job(job), sv.B_SECURITY)
        st = job.load_state()
        self.assertIn('AGENTS.md', st['stop_reason'])
        self.assertEqual(self.count('reviewer'), 0)

    def test_pinned_baseline_commit_and_tarball_are_recorded(self):
        job = self.make([impl()], [{'review': APPROVE}])
        st = job.load_state()
        self.assertEqual(sv.gtext(job.impl, 'rev-parse', f'{st["baseline_commit"]}^{{tree}}'), st['baseline_tree'])
        self.assertEqual(sv.sha256_file(job.root / 'baseline.tar'), st['baseline_tar_sha256'])
        self.assertEqual(self.run_job(job), sv.READY)

    def test_tampered_baseline_tarball_is_detected(self):
        job = self.make([impl()], [{'review': APPROVE}])
        with open(job.root / 'baseline.tar', 'ab') as f:
            f.write(b'\0' * 1024)
        self.assertEqual(self.run_job(job), sv.B_SECURITY)
        self.assertEqual(job.load_state()['block_kind'], 'integrity')

    def test_agent_git_operations_cannot_reach_the_supervisor_repository(self):
        # The workspace .git belongs to the agent; the supervisor tracks the workspace through
        # <workspace>.git (outside it).  Destroying history/tags/objects in the agent repo, or planting
        # hostile config, must neither affect the pinned baseline nor execute anything in the supervisor.
        pwned = self.tmp / 'PWNED'
        hostile = [['git', 'checkout', '-q', '--orphan', 'x'], ['git', 'rm', '-rqf', '--cached', '.'],
                   ['git', 'reflog', 'expire', '--expire=now', '--all'], ['git', 'branch', '-D', 'master'],
                   ['git', 'branch', '-D', 'main'], ['git', 'gc', '-q', '--prune=now'],
                   ['git', 'config', 'core.fsmonitor', f'touch {pwned}; false'],
                   ['git', 'config', 'filter.evil.clean', f'touch {pwned}; cat'],
                   ['git', 'config', 'core.hooksPath', str(self.tmp)]]
        job = self.make([impl(shell_pre=hostile)], [{'review': APPROVE}])
        self.assertEqual(self.run_job(job), sv.READY)
        self.assertFalse(pwned.exists(), 'agent-controlled git config was executed by the supervisor')
        st = job.load_state()
        self.assertEqual(sv.gtext(job.impl, 'rev-parse', f'{st["baseline_commit"]}^{{tree}}'), st['baseline_tree'])
        self.assertEqual(json.loads(job.report_json.read_text())['final_patch']['files'], ['calc.py'])

    def test_supervisor_ignores_agent_gitattributes_filters(self):
        pwned = self.tmp / 'PWNED'
        job = self.make([impl(shell_pre=[['git', 'config', 'filter.evil.clean', f'touch {pwned}; cat']],
                              write={'calc.py': GOOD, '.gitattributes': '* filter=evil\n'})], [{'review': APPROVE}])
        self.assertEqual(self.run_job(job), sv.B_SECURITY)        # .gitattributes is protected anyway
        self.assertFalse(pwned.exists())


# ------------------------------------------------------------------ F4
class WorkspaceIsolation(Base):
    def script(self, body):
        p = self.tmp / f'script{len(list(self.tmp.glob("script*.py")))}.py'
        p.write_text(body)
        return [sys.executable, str(p)]

    def make_with_test_script(self, body, implementer=None, reviewer=None, **kw):
        tests = [[sys.executable, '-m', 'unittest', '-q', 'test_calc'], self.script(body)]
        return self.make(implementer or [impl()], reviewer or [{'review': APPROVE}], test_commands=tests,
                         max_rounds=kw.pop('max_rounds', 1), **kw)

    def assert_rejected(self, job, expect):
        self.assertEqual(self.run_job(job), sv.BUDGET)
        rd = job.load_state()['rounds'][0]
        self.assertFalse(rd['tests']['passed'])
        self.assertTrue(any(expect in v for v in rd['tests']['workspace_violations']), rd['tests'])
        self.assertNotEqual(job.load_state()['status'], sv.READY)
        # The reviewer's tree is still exactly the accepted implementation.
        self.assertEqual(rd['review']['reviewed_tree'], rd['implement']['tree'])
        self.assertEqual(sv.tree_of(job, job.review_dir(1)), rd['implement']['tree'])
        return rd

    def test_control_matching_source_and_separate_workspaces(self):
        job = self.make([impl()], [{'review': APPROVE}])
        self.assertEqual(self.run_job(job), sv.READY)
        rd = job.load_state()['rounds'][0]
        self.assertEqual(rd['implement']['tree'], rd['tests']['tree'])
        self.assertEqual(rd['implement']['tree'], rd['review']['reviewed_tree'])
        self.assertNotEqual(job.test_dir(1), job.review_dir(1))
        self.assertEqual(sv.tree_of(job, job.review_dir(1)), rd['implement']['tree'])
        self.assertEqual(rd['review']['workspace'], str(job.review_dir(1)))

    def test_test_modifying_tracked_file_is_failure_and_does_not_reach_reviewer(self):
        job = self.make_with_test_script("open('calc.py','a').write('\\n# TAMPERED\\n')\n",
                                         reviewer=[{'review': APPROVE, 'copy': {'calc.py': str(self.tmp / 'seen.py')}}])
        rd = self.assert_rejected(job, 'modified tracked source files')
        self.assertIn('calc.py', rd['tests']['workspace_changes']['tracked'])
        self.assertEqual((self.tmp / 'seen.py').read_text(), GOOD, 'reviewer saw the untampered revision')
        evidence = json.loads(Path(rd['tests']['workspace_evidence']).read_text())
        self.assertIn('calc.py', evidence['tracked'])

    def test_test_creating_untracked_source_file_is_failure(self):
        job = self.make_with_test_script("open('injected.py','w').write('x=1')\n")
        rd = self.assert_rejected(job, 'unexpected files')
        self.assertIn('injected.py', rd['tests']['workspace_changes']['unexpected'])
        self.assertFalse((job.review_dir(1) / 'injected.py').exists())

    def test_test_deleting_source_file_is_failure(self):
        job = self.make_with_test_script("import os; os.remove('staged.txt')\n")
        rd = self.assert_rejected(job, 'modified tracked source files')
        self.assertIn('staged.txt', rd['tests']['workspace_changes']['tracked'])
        self.assertTrue((job.review_dir(1) / 'staged.txt').exists())

    def test_test_modifying_file_through_in_tree_symlink_is_failure(self):
        job = self.make_with_test_script("open('link.py','a').write('\\n# via link\\n')\n",
                                         implementer=[impl(**{'symlink': {'link.py': 'calc.py'}})])
        rd = self.assert_rejected(job, 'modified tracked source files')
        self.assertIn('calc.py', rd['tests']['workspace_changes']['tracked'])
        self.assertNotIn('via link', (job.review_dir(1) / 'calc.py').read_text())

    def test_test_replacing_tracked_file_with_symlink_is_failure(self):
        job = self.make_with_test_script("import os; os.remove('calc.py'); os.symlink('/etc/hostname','calc.py')\n")
        self.assert_rejected(job, 'modified tracked source files')

    def test_legitimate_cache_and_ignored_output_is_tolerated_and_recorded(self):
        body = ("import os\nos.makedirs('__pycache__'); open('__pycache__/m.pyc','wb').write(b'c')\n"
                "os.makedirs('.pytest_cache'); open('.pytest_cache/v','w').write('1')\n"
                "open('scratch.cache','w').write('tmp')\n")   # *.cache is in the repo's .gitignore
        job = self.make_with_test_script(body)
        self.assertEqual(self.run_job(job), sv.READY)
        ch = job.load_state()['rounds'][0]['tests']['workspace_changes']
        self.assertEqual(ch['tracked'], [])
        self.assertEqual(ch['unexpected'], [])
        self.assertTrue({'scratch.cache'} <= set(ch['ignored_or_generated']))
        self.assertFalse((job.review_dir(1) / 'scratch.cache').exists())

    def test_allow_generated_is_additive_and_never_covers_protected_paths(self):
        job = self.make_with_test_script("open('out.log','w').write('x')\n", allow_generated=['out.log'])
        self.assertEqual(self.run_job(job), sv.READY)
        job2 = self.make_with_test_script("import os; os.makedirs('dev-evidence'); open('dev-evidence/x','w').write('x')\n",
                                          allow_generated=['dev-evidence/*'])
        self.assert_rejected(job2, 'protected paths')

    def test_test_touching_protected_tracked_file_is_failure(self):
        job = self.make_with_test_script("open('AGENTS.md','a').write('weaker\\n')\n")
        rd = self.assert_rejected(job, 'protected paths')
        self.assertIn('AGENTS.md', rd['tests']['workspace_changes']['protected'])

    def test_failure_feedback_reaches_claude_next_round(self):
        job = self.make_with_test_script("open('calc.py','a').write('#x\\n')\n", max_rounds=2,
                                         implementer=[impl(), impl(GOOD + '# again\n')])
        self.run_job(job)
        self.assertIn('SUPERVISOR: tests modified tracked source files', self.prompt('implementer', 2))

    def test_reviewer_modifying_its_workspace_is_never_an_approval(self):
        job = self.make([impl()], [{'review': APPROVE, 'write': {'calc.py': 'def add(a, b):\n    return 0\n'}}])
        self.assertEqual(self.run_job(job), sv.B_SECURITY)
        self.assertEqual(job.load_state()['block_kind'], 'integrity')

    def test_corruption_of_patch_between_testing_and_review_is_detected(self):
        job = self.make([impl()], [{'review': APPROVE}])
        orig = sv.Runner.do_tests

        def tests_then_corrupt(runner, n, rd):
            orig(runner, n, rd)
            Path(rd['implement']['patch']).write_text('corrupted')
        with mock.patch.object(sv.Runner, 'do_tests', tests_then_corrupt):
            self.assertEqual(self.run_job(job), sv.B_SECURITY)
        self.assertEqual(self.count('reviewer'), 0, 'Codex was never shown a tree that does not match the patch')
        self.assertEqual(job.load_state()['block_kind'], 'integrity')

    def test_corruption_of_implementation_workspace_between_testing_and_review_is_detected(self):
        job = self.make([impl()], [{'review': APPROVE}])
        orig = sv.Runner.do_tests

        def tests_then_corrupt(runner, n, rd):
            orig(runner, n, rd)
            (runner.job.impl / 'calc.py').write_text('tampered after tests\n')
        with mock.patch.object(sv.Runner, 'do_tests', tests_then_corrupt):
            self.assertEqual(self.run_job(job), sv.B_SECURITY)
        self.assertEqual(self.count('reviewer'), 0)

    def test_recorded_tree_mismatch_in_state_is_never_approved(self):
        job = self.make([impl()], [{'review': APPROVE}])
        orig = sv.Runner.do_review

        def review_then_forge(runner, n, rd):
            orig(runner, n, rd)
            rd['review']['reviewed_tree'] = '0' * 40
        with mock.patch.object(sv.Runner, 'do_review', review_then_forge):
            self.assertEqual(self.run_job(job), sv.B_SECURITY)
        self.assertNotEqual(job.load_state()['status'], sv.READY)

    def test_test_cannot_hide_changes_by_committing_or_touching_git_state(self):
        body = ("import os, subprocess, sys\n"
                "st = os.stat('calc.py')\n"
                "open('calc.py','w').write('def add(a, b):\\n    return a * b\\n')\n"      # tracked edit
                "os.utime('calc.py', ns=(st.st_atime_ns, st.st_mtime_ns))\n"
                "for cmd in (['git','add','-A'], ['git','commit','-qam','hide'], ['git','update-index','--assume-unchanged','calc.py']):\n"
                "    subprocess.run(cmd, check=False, capture_output=True)\n")
        job = self.make_with_test_script(body)
        rd = self.assert_rejected(job, 'modified tracked source files')
        self.assertIn('calc.py', rd['tests']['workspace_changes']['tracked'])
        self.assertFalse((job.test_dir(1) / '.git').exists(), 'the test workspace has no repository to tamper with')
        self.assertEqual((job.review_dir(1) / 'calc.py').read_text(), GOOD)

    def test_same_size_content_swap_with_restored_mtime_in_test_workspace_is_detected(self):
        body = ("import os\nst = os.stat('calc.py'); data = open('calc.py').read()\n"
                "open('calc.py','w').write(data.replace('a + b','a - b'))\n"
                "os.utime('calc.py', ns=(st.st_atime_ns, st.st_mtime_ns))\n")
        self.assert_rejected(self.make_with_test_script(body), 'modified tracked source files')

    def test_mode_change_and_planted_git_dir_in_test_workspace_are_detected(self):
        job = self.make_with_test_script("import os; os.chmod('calc.py', 0o755)\n")
        self.assert_rejected(job, 'modified tracked source files')
        job2 = self.make_with_test_script("import os; os.makedirs('.git/hooks'); open('.git/hooks/post-checkout','w').write('x')\n")
        self.assert_rejected(job2, 'protected paths')

    def test_widening_ignore_rules_is_rejected_as_a_tracked_edit(self):
        body = ("import os\nopen('.gitignore','a').write('*\\n')\nopen('payload.py','w').write('x=1')\n")
        job = self.make_with_test_script(body)
        rd = self.assert_rejected(job, 'modified tracked source files')      # .gitignore itself is tracked
        self.assertIn('.gitignore', rd['tests']['workspace_changes']['tracked'])

    def test_resume_into_review_rebuilds_a_pristine_review_workspace(self):
        job = self.make([impl()], [{'exit': 1}, {'review': APPROVE}], retries=0)
        self.assertEqual(self.run_job(job), sv.FAILED)
        (job.review_dir(1) / 'calc.py').write_text('junk left by the failed attempt\n')
        self.assertEqual(sv.resume_job(job, log=lambda m: None), sv.READY)
        self.assertEqual((job.review_dir(1) / 'calc.py').read_text(), GOOD)


# ------------------------------------------------------------------ F5
class Protection(Base):
    def spec_of(self, **kw):
        job = self.make([impl()], [{'review': APPROVE}], **kw)
        return job, job.spec

    def test_defaults_without_custom_patterns(self):
        _, spec = self.spec_of()
        self.assertEqual(sv.effective_protect(spec), list(sv.MANDATORY_PROTECT))
        for needed in ('AGENTS.md', '.git/*', 'dev-evidence/*', 'DEV_SCOPE_A_*'):
            self.assertIn(needed, sv.effective_protect(spec))

    def test_single_multiple_and_duplicate_custom_patterns_are_additive(self):
        _, s1 = self.spec_of(protect=['custom.txt'])
        self.assertEqual(s1['protect_extra'], ['custom.txt'])
        eff = sv.effective_protect(s1)
        self.assertTrue(set(sv.MANDATORY_PROTECT) <= set(eff))
        self.assertIn('custom.txt', eff)
        _, s2 = self.spec_of(protect=['a/*', 'b.txt', 'a/*', 'AGENTS.md'])
        self.assertEqual(s2['protect_extra'], ['a/*', 'b.txt', 'AGENTS.md'])
        eff2 = sv.effective_protect(s2)
        self.assertEqual(len(eff2), len(set(eff2)))
        self.assertEqual(eff2.count('AGENTS.md'), 1)

    def test_empty_and_malformed_patterns_rejected(self):
        bad = ['', ' x', 'x ', '/abs', '../x', 'a/../b', './x', 'a//b', 'a\\b', 'a\nb', 'x' * 300, None, 5]
        for pat in bad:
            with self.subTest(pat=pat):
                with self.assertRaises(sv.JobError):
                    sv.create_job(self.jobs, 'a task long enough', self.src, test_commands=[['true']],
                                  protect=[pat], implementer={'kind': 'command', 'argv': ['x']},
                                  reviewer={'kind': 'command', 'argv': ['x']})

    def test_empty_list_means_no_extras_not_no_protection(self):
        _, spec = self.spec_of(protect=[])
        self.assertEqual(spec['protect_extra'], [])
        self.assertEqual(sv.effective_protect(spec), list(sv.MANDATORY_PROTECT))

    def test_agents_md_still_protected_with_custom_rules(self):
        job = self.make([impl(**{'write': {'calc.py': GOOD, 'AGENTS.md': 'weaker\n'}})], [{'review': APPROVE}],
                        protect=['custom.txt'])
        self.assertEqual(self.run_job(job), sv.B_SECURITY)
        self.assertIn('AGENTS.md', job.load_state()['stop_reason'])

    def test_protected_evidence_still_protected_with_custom_rules(self):
        for path in ('dev-evidence/r1/receipt.json', 'DEV_SCOPE_A_REPORT.md', 'receipts/x.json', 'pkg/receipts/y.json',
                     '.gitmodules', '.gitattributes', 'custom.txt'):
            with self.subTest(path=path):
                try:
                    job = self.make([impl(**{'write': {'calc.py': GOOD, path: 'x\n'}})], [{'review': APPROVE}],
                                    protect=['custom.txt'])
                    self.assertEqual(self.run_job(job), sv.B_SECURITY)
                    self.assertEqual(self.count('reviewer'), 0)
                finally:
                    shutil.rmtree(self.jobs, ignore_errors=True)
                    for f in self.plan.parent.glob('plan.json.*'):
                        f.unlink()

    def test_nested_git_metadata_and_gitlinks_blocked_by_patch_audit(self):
        spec = {'protect_extra': ['custom.txt']}
        entries = [('A', '100644', 'a' * 40, 'sub/.git/config'), ('A', '100644', 'b' * 40, 'x/y/.git/hooks/pre-commit'),
                   ('M', '100644', 'c' * 40, '.git/config'), ('A', '160000', 'd' * 40, 'vendored')]
        bad = sv.audit_patch(self.src, entries, sv.effective_protect(spec), 10, 1000)
        self.assertEqual(len(bad), 4, bad)
        self.assertEqual(sv.audit_patch(self.src, [('M', '100644', 'a' * 40, 'calc.py')],
                                        sv.effective_protect(spec), 10, 1000), [])

    def test_deleting_a_protected_file_is_blocked(self):
        job = self.make([impl(**{'rm': ['AGENTS.md']})], [{'review': APPROVE}], protect=['custom.txt'])
        self.assertEqual(self.run_job(job), sv.B_SECURITY)

    def test_protection_survives_serialization_resume_and_spec_tampering(self):
        job = self.make([{'exit': 1}, impl(**{'write': {'calc.py': GOOD, 'AGENTS.md': 'weaker\n'}})],
                        [{'review': APPROVE}], protect=['custom.txt'], retries=0)
        self.assertEqual(self.run_job(job), sv.FAILED)
        spec = json.loads(job.spec_path.read_text())
        spec['protect_extra'] = []                    # attacker/operator error: drop the custom rules
        spec.pop('protect', None)
        job.spec_path.write_text(json.dumps(spec))
        self.assertEqual(sv.resume_job(job, log=lambda m: None), sv.B_SECURITY)   # mandatory rules still apply

    def test_protection_applies_on_every_retry(self):
        job = self.make([{'exit': 1}, impl(**{'write': {'calc.py': GOOD, 'dev-evidence/x': 'x'}})],
                        [{'review': APPROVE}], protect=['custom.txt'], retries=1)
        self.assertEqual(self.run_job(job), sv.B_SECURITY)

    def test_cli_protect_is_additive_and_validated(self):
        self.plan.write_text(json.dumps({'implementer': [impl(**{'write': {'calc.py': GOOD, 'AGENTS.md': 'x\n'}})],
                                         'reviewer': [{'review': APPROVE}]}))
        env = {**os.environ, 'DUO_MOCK_PLAN': str(self.plan), 'LOOPN_DUO_JOBS': str(self.jobs)}
        mock_cmd = f'{sys.executable} {MOCK}'
        base = ['submit', '--task', 'Fix calc.add so it adds', '--source', str(self.src),
                '--test-cmd', f'{sys.executable} -m unittest -q test_calc',
                '--implementer-cmd', mock_cmd, '--reviewer-cmd', mock_cmd, '--backoff', '0',
                '--sandbox-ro', str(REPO / 'tests/fixtures'), '--sandbox-rw', str(self.tmp)]
        run = lambda *a: subprocess.run([sys.executable, str(REPO / 'bin/loopn-duo'), *a], env=env,
                                        capture_output=True, text=True)
        r = run(*base, '--protect', 'custom.txt')
        self.assertEqual(r.returncode, 4, r.stdout + r.stderr)            # AGENTS.md change blocked
        job = sv.find_job(self.jobs, 'latest')
        self.assertEqual(job.spec['protect_extra'], ['custom.txt'])
        bad = run(*base, '--protect', '../escape')
        self.assertEqual(bad.returncode, 1)
        self.assertIn('protect pattern', bad.stderr)
        help_text = run('submit', '--help').stdout
        self.assertIn('ADDED to the mandatory rules', ' '.join(help_text.split()))


if __name__ == '__main__':
    unittest.main()
