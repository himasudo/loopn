"""Offline checks for loopn.sandbox.cgroup and its loopn.engineering.cgroups re-export.

Private temp dirs only; fresh interpreters (-I) run from a private working directory.
The recorded driver below is synthetic: no cgroup filesystem, worker or systemd is touched.
"""
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from loopn.engineering import cgroups as legacy
from loopn.engineering.contracts import BoundaryError
from loopn.sandbox import cgroup as new

REPO = Path(__file__).resolve().parent.parent
FIXTURES = REPO / ".test-fixtures"
FIXTURES.mkdir(mode=0o700, exist_ok=True)
NAMES = ("CGROUP2_MAGIC", "SCHEMA", "CgroupPolicy", "parse_events", "_cgfs", "_boot", "_read",
         "_write", "_self_group", "KernelCgroups", "CleanupReceipt", "CgroupRegistry",
         "BoundaryError", "digest", "opaque_id", "require_native_execution", "strict_json",
         "encode", "fingerprint", "_directory")
ROOT = "/sys/fs/cgroup/system.slice/loopn-test.service/jobs"
BINDING = "a" * 64
JOB = "1" * 32
PLAN_ID = "b" * 64

CHECK = """
import sys; sys.path.insert(0, %r)
%s
names = %r
a = sys.modules['loopn.engineering.cgroups']
b = sys.modules['loopn.sandbox.cgroup']
assert all(getattr(a, n) is getattr(b, n) for n in names), 'identity'
assert b.CgroupPolicy.__module__ == 'loopn.sandbox.cgroup'
print('ok')
"""


class RecordedCgroups:
    """Synthetic driver; records calls instead of touching any kernel interface."""
    simulated = True

    def __init__(self, policy, populated=False, fail_create=False):
        self.policy, self.populated, self.fail_create, self.calls = policy, populated, fail_create, []

    def create(self, ident, plan):
        self.calls.append(("create", ident))
        if self.fail_create:
            raise BoundaryError("recorded create failure")
        return {"boot": "c" * 64, "device": 1, "inode": 2}

    def empty(self, ident, pin):
        self.calls.append(("empty", ident))
        return not self.populated

    def kill(self, ident, pin):
        self.calls.append(("kill", ident))
        self.populated = False

    def attach(self, ident, pin, process):
        self.calls.append(("attach", ident))


class StuckCgroups(RecordedCgroups):
    def kill(self, ident, pin):
        self.calls.append(("kill", ident))


def plan(simulated=True):
    return SimpleNamespace(identity=PLAN_ID, simulated=simulated,
                           worker_policy=SimpleNamespace(memory_bytes=1 << 20, pids=8, cpus=1))


class Ledger:
    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="loopn-sandbox-cg-", dir=FIXTURES)
        self.root = Path(self.temp.name)
        (self.root / "cwd").mkdir(mode=0o700)
        self.addCleanup(self.temp.cleanup)

    def fresh(self, imports):
        code = CHECK % (str(REPO), imports, NAMES)
        done = subprocess.run([sys.executable, "-I", "-c", code], cwd=self.root / "cwd",
                              env={"PYTHONPATH": str(REPO)}, capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "ok"), done.stderr)

    def test_legacy_first_in_fresh_process(self):
        self.fresh("import loopn.engineering.cgroups\nimport loopn.sandbox.cgroup")

    def test_sandbox_first_in_fresh_process(self):
        self.fresh("import loopn.sandbox.cgroup\nimport loopn.engineering.cgroups")

    def test_sandbox_package_import_is_inert(self):
        code = ("import sys; sys.path.insert(0, %r)\n" % str(REPO) +
                "import loopn.sandbox\n"
                "assert 'loopn.sandbox.cgroup' not in sys.modules\n"
                "assert 'loopn.engineering.cgroups' not in sys.modules\nprint('ok')")
        done = subprocess.run([sys.executable, "-I", "-c", code], cwd=self.root / "cwd",
                              env={"PYTHONPATH": str(REPO)}, capture_output=True, text=True, timeout=60)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "ok"), done.stderr)

    def test_identities_and_exports(self):
        for name in NAMES:
            self.assertIs(getattr(legacy, name), getattr(new, name), name)
        self.assertEqual(set(legacy.__all__), set(NAMES))

    def test_policy_fingerprint_and_event_parsing_unchanged(self):
        a, b = new.CgroupPolicy(ROOT, BINDING), legacy.CgroupPolicy(ROOT, BINDING)
        self.assertEqual(a.identity, b.identity)
        # Value recorded from the pre-relocation implementation.
        self.assertEqual(a.identity, "ab844476c644e8f2b5c8a22ac6684a1fba253c4c419df0e3edbca986449dcf32")
        self.assertEqual(a.path(JOB), ROOT + "/loopn-" + JOB)
        self.assertNotEqual(a.identity, new.CgroupPolicy(ROOT, "d" * 64).identity)
        self.assertIs(new.parse_events(b"populated 0\nfrozen 0\n"), True)
        self.assertIs(legacy.parse_events(b"populated 1\n"), False)
        for bad in (b"", b"frozen 0\n", b"populated 2\n", b"populated 0\npopulated 0\n",
                    b"populated\n", "populated 0", b"x" * 4097):
            with self.assertRaises(BoundaryError, msg=bad):
                new.parse_events(bad)

    def test_policy_rejects_unsafe_roots(self):
        for root in ("relative/jobs", "/sys/fs/cgroup/a/b/other", "/sys/fs/cgroup/a/../b/jobs",
                     "/tmp/x/y/z/w/jobs", "/sys/fs/cgroup/a b/c/d/jobs"):
            with self.assertRaises(BoundaryError, msg=root):
                new.CgroupPolicy(root, BINDING)


class GateTests(unittest.TestCase):
    """The closed native gate refuses before any kernel-facing helper runs."""

    def test_kernel_driver_refuses_before_kernel_effects(self):
        driver = new.KernelCgroups(new.CgroupPolicy(ROOT, BINDING))
        trap = mock.Mock(side_effect=AssertionError("kernel effect before gate"))
        with mock.patch.object(new, "_directory", trap), mock.patch.object(new, "_cgfs", trap), \
                mock.patch.object(new.os, "mkdir", trap):
            for call in (driver.prepare, lambda: driver.create(JOB, plan()),
                         lambda: driver.empty(JOB, {}), lambda: driver.kill(JOB, {}),
                         lambda: driver.attachment_file(JOB, {}),
                         lambda: driver.attach(JOB, {}, None),
                         lambda: driver.guard_files(JOB, {}),
                         lambda: driver.require_member(JOB, {})):
                with self.assertRaises(BoundaryError):
                    call()
        trap.assert_not_called()

    def test_kernel_driver_requires_typed_policy(self):
        with self.assertRaises(BoundaryError):
            new.KernelCgroups(SimpleNamespace(root=ROOT))

    def test_native_registry_refuses_before_driver_use(self):
        driver = new.KernelCgroups(new.CgroupPolicy(ROOT, BINDING))
        registry = new.CgroupRegistry(Ledger(), driver)
        with mock.patch.object(new, "_directory", side_effect=AssertionError("kernel effect")):
            with self.assertRaises(BoundaryError):
                registry.reserve(JOB, plan(simulated=False))
        self.assertIsNone(registry.ledger.db.execute("SELECT * FROM worker_scopes").fetchone())

    def test_registry_rejects_relabelled_native_fixture(self):
        fake = RecordedCgroups(new.CgroupPolicy(ROOT, BINDING))
        fake.simulated = False
        with self.assertRaises(BoundaryError):
            new.CgroupRegistry(Ledger(), fake)
        with self.assertRaises(BoundaryError):
            new.CgroupRegistry(Ledger(), SimpleNamespace(simulated=True, policy=None))


class RecordedRegistryTests(unittest.TestCase):
    def setUp(self):
        self.policy = new.CgroupPolicy(ROOT, BINDING)

    def registry(self, **kw):
        self.driver = RecordedCgroups(self.policy, **kw)
        return new.CgroupRegistry(Ledger(), self.driver)

    def state(self, registry):
        return registry.ledger.db.execute("SELECT state FROM worker_scopes WHERE job_id=?", (JOB,)).fetchone()[0]

    def test_reserve_records_custody_and_is_idempotent(self):
        registry = self.registry()
        registry.reserve(JOB, plan())
        self.assertEqual(self.state(registry), "ACTIVE")
        registry.reserve(JOB, plan())
        self.assertEqual([c[0] for c in self.driver.calls], ["create", "empty"])
        registry.launchable(JOB, plan())
        registry.attach(JOB, plan(), object())
        self.assertEqual(self.driver.calls[-1], ("attach", JOB))

    def test_second_active_scope_refused(self):
        registry = self.registry()
        registry.reserve(JOB, plan())
        with self.assertRaises(sqlite3.IntegrityError):
            registry.reserve("2" * 32, plan())

    def test_failed_create_marks_unknown_and_blocks_reuse(self):
        registry = self.registry(fail_create=True)
        with self.assertRaises(BoundaryError):
            registry.reserve(JOB, plan())
        self.assertEqual(self.state(registry), "UNKNOWN")
        with self.assertRaises(BoundaryError):
            registry._row(JOB, plan())  # no pin was recorded
        with self.assertRaises(BoundaryError):
            registry.reserve(JOB, plan())
        with self.assertRaises(BoundaryError):
            registry.drain(JOB, plan())

    def test_preparing_rows_become_unknown_on_restart(self):
        registry = self.registry()
        registry.ledger.db.execute("INSERT INTO worker_scopes VALUES(?,?,NULL,'PREPARING')", (JOB, PLAN_ID))
        new.CgroupRegistry(registry.ledger, self.driver)
        self.assertEqual(self.state(registry), "UNKNOWN")

    def test_plan_mismatch_and_provenance_refused(self):
        registry = self.registry()
        registry.reserve(JOB, plan())
        other = plan(); other.identity = "e" * 64
        with self.assertRaises(BoundaryError):
            registry.launchable(JOB, other)
        with self.assertRaises(BoundaryError):
            registry.launchable(JOB, plan(simulated=False))
        with self.assertRaises(BoundaryError):
            registry.launchable("not-an-id", plan())

    def test_drain_fences_kills_and_issues_receipt(self):
        registry = self.registry(populated=True)
        registry.reserve(JOB, plan())
        receipt = registry.drain(JOB, plan())
        self.assertEqual(self.state(registry), "DRAINED")
        self.assertIn(("kill", JOB), self.driver.calls)
        self.assertIsInstance(receipt, new.CleanupReceipt)
        self.assertIs(receipt.empty, True)
        self.assertIs(receipt.simulated, True)
        self.assertEqual(receipt.policy_digest, self.policy.identity)
        receipt.require(JOB, plan(), self.policy.identity)

    def test_fenced_scope_cannot_launch_or_attach(self):
        registry = self.registry()
        registry.reserve(JOB, plan())
        registry.drain(JOB, plan())
        for call in (lambda: registry.launchable(JOB, plan()),
                     lambda: registry.attach(JOB, plan(), object()),
                     lambda: registry.attachment_file(JOB, plan()),
                     lambda: registry.reserve(JOB, plan())):
            with self.assertRaises(BoundaryError):
                call()

    def test_drain_refused_while_descendants_remain(self):
        self.driver = StuckCgroups(self.policy, populated=True)
        registry = new.CgroupRegistry(Ledger(), self.driver)
        registry.reserve(JOB, plan())
        with self.assertRaises(BoundaryError):
            registry.drain(JOB, plan())
        self.assertEqual(self.state(registry), "SEALED")  # fenced, not DRAINED
        with self.assertRaises(BoundaryError):
            registry.launchable(JOB, plan())

    def test_receipt_mismatches_refused(self):
        good = new.CleanupReceipt(JOB, PLAN_ID, "f" * 64, "9" * 64, True, True)
        good.require(JOB, plan())
        for bad in (new.CleanupReceipt(JOB, PLAN_ID, "f" * 64, "9" * 64, False, True),
                    new.CleanupReceipt(JOB, PLAN_ID, "f" * 64, "9" * 64, True, False),
                    new.CleanupReceipt("2" * 32, PLAN_ID, "f" * 64, "9" * 64, True, True),
                    new.CleanupReceipt(JOB, "e" * 64, "f" * 64, "9" * 64, True, True)):
            with self.assertRaises(BoundaryError):
                bad.require(JOB, plan())
        with self.assertRaises(BoundaryError):
            good.require(JOB, plan(), "8" * 64)


if __name__ == "__main__":
    unittest.main()
