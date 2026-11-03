import base64
import copy
import hashlib
import itertools
import os
import subprocess
import sys
import unittest
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
NAMES = ("CheckoutContract", "ReviewedCheckoutObserver")
LEGACY = NAMES + ("base64", "dataclass", "re", "shlex", "fingerprint", "CINotReady", "CheckoutEvidence",
                  "BoundaryError", "object_id", "require_native_execution", "git_hash", "safe_path")
MODULES = ["loopn", "loopn.publish.checkout", "loopn.engineering.checkout", "loopn.publish.collector"]

SCRIPT = r'''
import os, sys, socket, importlib
def deny(*a, **k):
    raise AssertionError("network use during import")
socket.socket.connect = deny
socket.create_connection = deny
socket.getaddrinfo = deny
events = []
def hook(event, args):
    if event == "open" and len(args) > 2:
        flags = args[2]
        if isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
            events.append(("write-open", args[0]))
    elif event in ("os.mkdir", "os.remove", "os.rename", "os.rmdir", "subprocess.Popen", "os.system",
                   "shutil.rmtree", "socket.connect"):
        events.append((event, args[0] if args else None))
sys.addaudithook(hook)
for name in sys.argv[1:]:
    importlib.import_module(name)
import loopn.publish.checkout as P, loopn.engineering.checkout as L
for n in %r:
    assert getattr(P, n) is getattr(L, n), n
    assert getattr(P, n).__module__ == "loopn.publish.checkout", n
for n in %r:
    assert getattr(P, n) is getattr(L, n), n
assert not [e for e in events if e[0] != "write-open" or "__pycache__" not in str(e[1])], events
print("ok")
''' % (NAMES, LEGACY)

# Values computed from the pre-move loopn/engineering/checkout.py (git HEAD).
ARGS = ('.github/workflows/verify.yml', 'd' * 40, 'ghcr.io/fixture/verifier@sha256:' + 'b' * 64, 'sha256:' + 'a' * 64)
ONE = (('/usr/bin/python3', '-m', 'unittest', 'discover', '-s', '/source/tests'),)
TWO = (('/usr/bin/python3', '-m', 'unittest'), ('/bin/sh', '-c', 'true'))
PINS = {
    ONE: ('5f7d208245188a00bcc645be22798cf63363b5d8ae7611f59ae8a13184f94190', 2116,
          'f1f1b7f8d24ff1bf976c84a57113b26eee6c166e1cf5078919d41d099fe442d5'),
    TWO: ('101b1cd0eab393ba58aed7771f435debd9db62d4500db1ae827916e86c322b37', 2822,
          'fd186de80bbf451be09309bfa100e10996da2453fb6604e46bc06bfa221f0930'),
}

from test_native_boundaries import ContractTransport  # noqa: E402
from loopn.engineering.contracts import BoundaryError  # noqa: E402
from loopn.publish.checkout import CheckoutContract, ReviewedCheckoutObserver  # noqa: E402
from loopn.publish.ci import CINotReady  # noqa: E402
from loopn.publish.collector import CheckoutEvidence  # noqa: E402
from loopn.publish.github import GitHubClient  # noqa: E402


class ImportTests(unittest.TestCase):
    def test_import_orders_in_fresh_processes(self):
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        for r in (1, 2, 3, 4):
            for order in itertools.permutations(MODULES, r):
                with self.subTest(order=order):
                    proc = subprocess.run([sys.executable, "-c", SCRIPT, *order], capture_output=True,
                                          text=True, env=env, cwd=str(ROOT), timeout=60)
                    self.assertEqual(proc.returncode, 0, f"{order}: {proc.stderr}")
                    self.assertEqual(proc.stdout.strip(), "ok")

    def test_legacy_module_is_exports_only(self):
        src = (ROOT / "loopn" / "engineering" / "checkout.py").read_text()
        self.assertNotIn("\nclass ", src)
        self.assertNotIn("\ndef ", src)
        self.assertIn("class CheckoutContract", (ROOT / "loopn" / "publish" / "checkout.py").read_text())
        import loopn.engineering.checkout as legacy
        self.assertEqual(sorted(legacy.__all__), sorted(LEGACY))


class ContractTests(unittest.TestCase):
    def test_pinned_workflow_bytes_and_identities(self):
        for commands, (digest, size, identity) in PINS.items():
            c = CheckoutContract(*ARGS, commands)
            self.assertEqual(hashlib.sha256(c.workflow).hexdigest(), digest)
            self.assertEqual(len(c.workflow), size)
            self.assertEqual(c.identity, identity)
            self.assertEqual(c.steps[:3], ('Checkout exact head', 'Bind exact source', 'Prepare pinned image'))
            self.assertEqual(len(c.steps), 3 + len(commands))

    def test_profile_matching_and_mismatches(self):
        c = CheckoutContract(*ARGS, ONE)
        p = ContractTransport(c).profile
        c.require_profile(p)
        rule = p.ci.required[0]
        for bad in (replace(p, checkout_contract_digest='0' * 64),
                    replace(p, ci=replace(p.ci, required=(replace(rule, workflow_blob_sha='1' * 40),))),
                    replace(p, ci=replace(p.ci, required=(replace(rule, name='other'),))),
                    replace(p, verification=replace(p.verification, commands=TWO)),
                    replace(p, verification=replace(p.verification, image_digest='sha256:' + 'c' * 64))):
            with self.assertRaises(CINotReady):
                c.require_profile(bad)

    def test_invalid_contracts_rejected(self):
        wf, sha, ref, image = ARGS
        bad = [dict(workflow_path='.github/workflows/x.txt'), dict(workflow_path='../x.yml'),
               dict(checkout_action_sha='main'), dict(image_ref='ghcr.io/x:latest'), dict(image_ref=5),
               dict(image_id='sha256:abc'), dict(job_name='bad name'), dict(commands=()), dict(commands=[ONE[0]]),
               dict(commands=((),)), dict(commands=(('relative',),)), dict(commands=(('/usr/bin/../bin/x',),)),
               dict(commands=(('/usr/bin/x', '$' + '{SECRET}'),)), dict(commands=(('/usr/bin/x', 'a\nb'),)),
               dict(commands=(('/usr/bin/x', ''),)), dict(commands=(('/usr/bin/x',),) * 21)]
        for change in bad:
            kw = dict(workflow_path=wf, checkout_action_sha=sha, image_ref=ref, image_id=image, commands=ONE)
            kw.update(change)
            with self.subTest(change=change), self.assertRaises(BoundaryError):
                CheckoutContract(**kw)


class ObserverTests(unittest.TestCase):
    def setUp(self):
        self.contract = CheckoutContract(*ARGS, ONE)
        self.remote = ContractTransport(self.contract)
        self.client = GitHubClient(self.remote.profile, self.remote)
        self.observer = ReviewedCheckoutObserver(self.client, self.contract)

    def observe(self, run=None, workflow=None, jobs=None, revision=None):
        r = self.remote
        return self.observer(revision or r.revision, run or r.run,
                             self.contract.workflow if workflow is None else workflow,
                             r.jobs if jobs is None else jobs)

    def test_successful_exact_head_evidence(self):
        ev = self.observe()
        r = self.remote
        self.assertEqual(ev, CheckoutEvidence(r.profile.identity, 20, 1, r.profile.ci.required[0].workflow_blob_sha,
                                              r.revision.head_sha, (), True))
        self.assertEqual(len(r.calls), 1)
        self.assertIn('ref=' + r.revision.base_sha, r.calls[0])

    def test_constructor_requires_typed_matching_contract(self):
        with self.assertRaises(BoundaryError):
            ReviewedCheckoutObserver(self.client, object())
        with self.assertRaises(CINotReady):
            ReviewedCheckoutObserver(self.client, CheckoutContract(*ARGS, TWO))

    def test_mismatched_revision_run_workflow(self):
        r = self.remote
        cases = {
            'repo': dict(revision=replace(r.revision, repository_id=r.revision.repository_id + 1)),
            'head': dict(run={**r.run, 'head_sha': '5' * 40}),
            'event': dict(run={**r.run, 'event': 'push'}),
            'workflow_id': dict(run={**r.run, 'workflow_id': r.run['workflow_id'] + 1}),
            'status': dict(run={**r.run, 'status': 'in_progress'}),
            'conclusion': dict(run={**r.run, 'conclusion': 'failure'}),
            'workflow': dict(workflow=self.contract.workflow + b'#'),
        }
        for name, kw in cases.items():
            with self.subTest(name), self.assertRaises(CINotReady):
                self.observe(**kw)

    def test_mismatched_and_malformed_base_contents(self):
        good = copy.deepcopy(self.remote.base_content)
        raw = self.contract.workflow
        mutations = {
            'bytes': {'content': base64.b64encode(raw + b'x').decode()},
            'sha': {'sha': '2' * 40},
            'size': {'size': len(raw) + 1},
            'path': {'path': '.github/workflows/other.yml'},
            'type': {'type': 'symlink'},
            'encoding': {'encoding': 'utf-8'},
            'bad_base64': {'content': '!!!not base64!!!'},
            'non_str': {'content': 5},
            'oversize': {'content': 'A' * 100001},
        }
        for name, change in mutations.items():
            self.remote.base_content = {**good, **change}
            with self.subTest(name), self.assertRaises(CINotReady):
                self.observe()
        for name, data in (('list', []), ('none', None), ('str', 'x')):
            self.remote.base_content = data
            with self.subTest(name), self.assertRaises(CINotReady):
                self.observe()

    def steps(self):
        return copy.deepcopy(self.remote.jobs[0]['steps'])

    def jobs_with(self, steps):
        return [{**self.remote.jobs[0], 'steps': steps}]

    def test_step_failures(self):
        self.assertEqual(len(self.steps()), len(self.contract.steps))

        def variant(f):
            s = self.steps()
            f(s)
            return s
        cases = {
            'missing': variant(lambda s: s.pop(1)),
            'duplicated': variant(lambda s: s.insert(1, dict(s[1], number=99))),
            'failed': variant(lambda s: s[2].update(conclusion='failure')),
            'skipped': variant(lambda s: s[0].update(conclusion='skipped')),
            'incomplete': variant(lambda s: s[3].update(status='in_progress')),
            'unordered_names': variant(lambda s: s.reverse()),
            'unordered_numbers': variant(lambda s: (s[0].update(number=9), s[1].update(number=3))),
            'equal_numbers': variant(lambda s: s[1].update(number=s[0]['number'])),
            'bool_number': variant(lambda s: s[0].update(number=True)),
            'zero_number': variant(lambda s: s[0].update(number=0)),
            'unbounded': variant(lambda s: s.extend({'name': 'x%d' % i} for i in range(40))),
        }
        for name, steps in cases.items():
            with self.subTest(name), self.assertRaises(CINotReady):
                self.observe(jobs=self.jobs_with(steps))
        for jobs in ([], self.remote.jobs * 2, [{**self.remote.jobs[0], 'name': 'other'}],
                     [{**self.remote.jobs[0], 'steps': 'nope'}]):
            with self.assertRaises(CINotReady):
                self.observe(jobs=jobs)

    def test_runner_steps_may_surround_required_sequence(self):
        s = [{'name': 'Set up job', 'number': 1, 'status': 'completed', 'conclusion': 'success'}]
        s += [dict(x, number=x['number'] + 1) for x in self.steps()]
        s.append({'name': 'Complete job', 'number': 99, 'status': 'completed', 'conclusion': 'success'})
        self.assertIsInstance(self.observe(jobs=self.jobs_with(s)), CheckoutEvidence)

    def test_native_client_rejected_before_any_remote_read(self):
        self.remote.simulated = False
        self.assertIs(self.client.simulated, False)
        with self.assertRaises(BoundaryError):
            self.observe()
        self.assertEqual(self.remote.calls, [])


if __name__ == "__main__":
    unittest.main()
