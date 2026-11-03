import ast
import inspect
import math
import unittest

from loopn.sandbox import admission as a

GIB = 1 << 30
CG = '/sys/fs/cgroup/loopn/jobs'
MEM = b'MemTotal:  16000000 kB\nMemAvailable:    %d kB\nMemFree: 1 kB\n'
PSI = b'some avg10=%s avg60=0.10 avg300=0.00 total=123\nfull avg10=0.00 avg60=0.00 avg300=0.00 total=5\n'


def policy(**kw):
    d = dict(reserve_bytes=GIB, min_available_bytes=2 * GIB, max_pressure_avg10=10.0, max_request_bytes=8 * GIB)
    d.update(kw)
    return a.AdmissionPolicy(**d)


def obs(avail=100 * GIB, cur=0, mx=None, psi=0.0):
    return a.MemoryObservation(avail, cur, mx, psi)


class Reader:
    def __init__(self, files):
        self.files, self.calls = files, []

    def __call__(self, path):
        self.calls.append(path)
        v = self.files[path]
        if isinstance(v, Exception):
            raise v
        return v


def files(**over):
    f = {a.MEMINFO_PATH: MEM % (50 * 1024 * 1024), a.PRESSURE_PATH: PSI % b'0.50',
         CG + '/memory.current': b'1000\n', CG + '/memory.max': b'max\n'}
    f.update(over)
    return f


class Values(unittest.TestCase):
    def test_rejects_bad_numbers(self):
        for bad in (True, 1.5, -1, math.nan, None, '1'):
            with self.assertRaises(a.AdmissionError, msg=repr(bad)):
                policy(reserve_bytes=bad)
            with self.assertRaises(a.AdmissionError, msg=repr(bad)):
                obs(avail=bad)
        for bad in (True, math.nan, math.inf, -0.1, 100.1, '1'):
            with self.assertRaises(a.AdmissionError, msg=repr(bad)):
                policy(max_pressure_avg10=bad)
            with self.assertRaises(a.AdmissionError, msg=repr(bad)):
                obs(psi=bad)
        with self.assertRaises(a.AdmissionError):
            policy(max_request_bytes=0)
        with self.assertRaises(a.AdmissionError):
            policy(reserve_bytes=a.MAX_VALUE, max_request_bytes=1)
        with self.assertRaises(a.AdmissionError):
            obs(mx=True)

    def test_immutable(self):
        with self.assertRaises(Exception):
            policy().reserve_bytes = 0
        with self.assertRaises(Exception):
            obs().mem_available_bytes = 0
        with self.assertRaises(Exception):
            a.decide(policy(), GIB, obs()).status = 'x'


class DecisionValues(unittest.TestCase):
    def test_validation_and_immutability(self):
        for args in (('admit', [], 'x'), ('bogus', ('r',)), ('admit', ('r',)), ('defer', ()), ('invalid', ()),
                     ('defer', 'abc'), ('defer', (1,)), ('defer', ('',)), ('defer', None)):
            with self.assertRaises(a.AdmissionError):
                a.AdmissionDecision(*args)
        src = ['r']
        d = a.AdmissionDecision(a.DEFER, src)
        src.append('x')
        self.assertEqual(d.reasons, ('r',))
        self.assertIsInstance(d.reasons, tuple)
        self.assertTrue(a.AdmissionDecision(a.ADMIT, []).admitted)


class Decide(unittest.TestCase):
    def test_admit_and_equality_boundaries(self):
        p = policy(min_available_bytes=0)
        req = 4 * GIB
        need = req + GIB  # request + reserve; min-free is exercised separately via p2
        self.assertTrue(a.decide(p, req, obs(avail=need)).admitted)
        d = a.decide(p, req, obs(avail=need - 1))
        self.assertEqual((d.status, d.reasons), (a.DEFER, (a.R_INSUFFICIENT_AVAILABLE,)))
        p2 = policy(reserve_bytes=0, min_available_bytes=3 * GIB)
        self.assertTrue(a.decide(p2, req, obs(avail=req + 3 * GIB)).admitted)
        self.assertEqual(a.decide(p2, req, obs(avail=req + 3 * GIB - 1)).reasons, (a.R_BELOW_MIN_AVAILABLE,))
        self.assertTrue(a.decide(p, req, obs(psi=10.0)).admitted)
        self.assertEqual(a.decide(p, req, obs(psi=10.01)).reasons, (a.R_PRESSURE,))
        self.assertTrue(a.decide(p, req, obs(cur=GIB, mx=GIB + need)).admitted)
        self.assertEqual(a.decide(p, req, obs(cur=GIB, mx=GIB + need - 1)).reasons, (a.R_INSUFFICIENT_CGROUP,))
        self.assertTrue(a.decide(p, 8 * GIB, obs()).admitted)
        self.assertEqual(a.decide(p, 8 * GIB + 1, obs()).reasons, (a.R_REQUEST_TOO_LARGE,))

    def test_current_exceeds_limit_and_unlimited(self):
        d = a.decide(policy(), GIB, obs(cur=10, mx=5))
        self.assertEqual(d.reasons, (a.R_INSUFFICIENT_CGROUP,))
        self.assertEqual(obs(cur=10, mx=5).cgroup_headroom_bytes, 0)
        self.assertIsNone(obs().cgroup_headroom_bytes)
        self.assertTrue(a.decide(policy(), GIB, obs(cur=10 ** 15, mx=None)).admitted)

    def test_multiple_reasons_stable_order(self):
        d = a.decide(policy(), 9 * GIB, obs(avail=GIB, psi=50, cur=0, mx=GIB))
        self.assertEqual(d.reasons, (a.R_REQUEST_TOO_LARGE, a.R_INSUFFICIENT_AVAILABLE, a.R_BELOW_MIN_AVAILABLE,
                                     a.R_INSUFFICIENT_CGROUP, a.R_PRESSURE))

    def test_psi_unavailable_fallback(self):
        d = a.decide(policy(), GIB, obs(psi=None))
        self.assertTrue(d.admitted and d.psi_fallback)
        self.assertFalse(a.decide(policy(), GIB, obs()).psi_fallback)
        self.assertEqual(a.decide(policy(), GIB, obs(psi=None, avail=0)).reasons[0], a.R_INSUFFICIENT_AVAILABLE)

    def test_invalid_inputs(self):
        for req in (0, -1, True, 1.0, None):
            self.assertEqual(a.decide(policy(), req, obs()).status, a.INVALID)
        self.assertEqual(a.decide(None, GIB, obs()).status, a.INVALID)
        self.assertEqual(a.decide(policy(), GIB, None).status, a.INVALID)


class Parsers(unittest.TestCase):
    def check(self, fn, value, code):
        with self.assertRaises(a.AdmissionError, msg=repr(value)) as cm:
            fn(value)
        self.assertEqual(cm.exception.code, code, repr(value))

    def test_meminfo(self):
        self.assertEqual(a.parse_meminfo_available(MEM % 7), 7 * 1024)
        f = a.parse_meminfo_available
        self.check(f, b'MemTotal: 1 kB\n', 'missing')
        self.check(f, b'MemAvailable: 1 kB\nMemAvailable: 2 kB\n', 'duplicate')
        self.check(f, b'#' * (a.MAX_PROC_BYTES + 1), 'oversized')
        self.check(f, b'', 'empty')
        self.check(f, 'text', 'unreadable')
        for v in (b'MemAvailable: 1 MB\n', b'MemAvailable: x kB\n', b'MemAvailable: -1 kB\n', b'MemAvailable: 1\n',
                  b'MemAvailable: 1 kB extra\n', b'\xff\n', b'MemAvailable: ' + b'9' * 20 + b' kB\n'):
            self.check(f, v, 'malformed')

    def test_pressure(self):
        f = a.parse_memory_pressure_avg10
        self.assertEqual(f(PSI % b'12.34'), 12.34)
        self.assertEqual(f(b'some avg10=0.00 avg60=0.00 avg300=0.00 total=0\n'), 0.0)
        self.check(f, b'full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n', 'missing')
        self.check(f, (PSI % b'1.00') + b'some avg10=1.00 avg60=0.00 avg300=0.00 total=0\n', 'duplicate')
        self.check(f, b'x' * (a.MAX_PROC_BYTES + 1), 'oversized')
        for v in (b'some avg10=nan avg60=0.00 avg300=0.00 total=0\n', b'some avg10=101.00 avg60=0 avg300=0 total=0\n',
                  b'some avg10=-1 avg60=0 avg300=0 total=0\n', b'garbage\n', b'some avg10=1.0 avg60=0.00 avg300=0.00\n'):
            self.check(f, v, 'malformed')

    def test_pressure_all_fields_validated(self):
        f = a.parse_memory_pressure_avg10
        some = b'some avg10=1.00 avg60=0.00 avg300=0.00 total=0\n'
        for v in (b'some avg10=1.00 avg60=... avg300=0.00 total=0\n',
                  b'some avg10=1.00 avg60=0.00 avg300=999999 total=0\n',
                  b'some avg10=1.00 avg60=100.01 avg300=0.00 total=0\n',
                  some + b'full avg10=999 avg60=0.00 avg300=0.00 total=0\n',
                  some + b'full avg10=0.00 avg60=1..0 avg300=0.00 total=0\n',
                  b'some avg10=1.00 avg60=0.00 avg300=0.00 total=' + b'9' * 20 + b'\n'):
            self.check(f, v, 'malformed')
            d = a.decide_from_reader(policy(), GIB, Reader(files() | {a.PRESSURE_PATH: v}), CG)
            self.assertEqual(d.status, a.INVALID)

    def test_cgroup(self):
        self.assertEqual(a.parse_cgroup_memory_current(b'123\n'), 123)
        self.assertEqual(a.parse_cgroup_memory_max(b'456\n'), 456)
        self.assertIsNone(a.parse_cgroup_memory_max(b'max\n'))
        for v in (b'max\n', b'1', b'1\n2\n', b'-1\n', b'1.5\n', b' 1\n', b'0x10\n', b'\xff\n', b'9' * 20 + b'\n'):
            self.check(a.parse_cgroup_memory_current, v, 'malformed')
        self.check(a.parse_cgroup_memory_current, b'', 'empty')
        for v in (b'MAX\n', b'max', b'maxx\n'):
            self.check(a.parse_cgroup_memory_max, v, 'malformed')
        self.check(a.parse_cgroup_memory_max, b'1' * 200, 'oversized')


class Observe(unittest.TestCase):
    def test_observe_ok_and_limit_max(self):
        r = Reader(files())
        o = a.observe(r, CG)
        self.assertEqual((o.mem_available_bytes, o.cgroup_current_bytes, o.cgroup_max_bytes, o.pressure_avg10),
                         (50 * 1024 ** 3, 1000, None, 0.5))
        self.assertEqual(sorted(r.calls),
                         sorted([a.MEMINFO_PATH, a.PRESSURE_PATH, CG + '/memory.current', CG + '/memory.max']))
        self.assertTrue(a.decide_from_reader(policy(), GIB, Reader(files()), CG).admitted)

    def test_current_over_limit(self):
        f = files(**{}) | {CG + '/memory.current': b'900\n', CG + '/memory.max': b'100\n'}
        d = a.decide_from_reader(policy(), GIB, Reader(f), CG)
        self.assertEqual(d.reasons, (a.R_INSUFFICIENT_CGROUP,))

    def test_psi_missing_is_fallback_but_other_failures_invalid(self):
        d = a.decide_from_reader(policy(), GIB, Reader(files() | {a.PRESSURE_PATH: FileNotFoundError()}), CG)
        self.assertTrue(d.admitted and d.psi_fallback)
        for bad, code in ((PermissionError(), 'unreadable'), (b'junk\n', 'malformed'), (b'', 'empty'),
                          (b'x' * (a.MAX_PROC_BYTES + 1), 'oversized')):
            d = a.decide_from_reader(policy(), GIB, Reader(files() | {a.PRESSURE_PATH: bad}), CG)
            self.assertEqual((d.status, d.reasons), (a.INVALID, ('invalid_observation:' + code,)), repr(bad))
            self.assertFalse(d.psi_fallback)

    def test_required_failures_invalid(self):
        cases = ((a.MEMINFO_PATH, FileNotFoundError(), 'missing'), (a.MEMINFO_PATH, OSError(5, 'io'), 'unreadable'),
                 (a.MEMINFO_PATH, b'MemTotal: 1 kB\n', 'missing'),
                 (CG + '/memory.max', FileNotFoundError(), 'missing'),
                 (CG + '/memory.current', PermissionError(), 'unreadable'),
                 (CG + '/memory.current', b'abc\n', 'malformed'))
        for path, val, code in cases:
            d = a.decide_from_reader(policy(), GIB, Reader(files() | {path: val}), CG)
            self.assertEqual((d.status, d.reasons), (a.INVALID, ('invalid_observation:' + code,)), (path, val))
            self.assertFalse(d.admitted)

    def test_module_imports_no_io_or_process_apis(self):
        tree = ast.parse(inspect.getsource(a))
        imported = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.Import):
                imported |= {x.name.split('.')[0] for x in n.names}
            elif isinstance(n, ast.ImportFrom):
                imported.add(n.module.split('.')[0])
        self.assertLessEqual(imported, {'dataclasses', 'math', 're', 'typing'})
        calls = {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
        self.assertFalse(calls & {'open', 'exec', 'eval', '__import__'})


if __name__ == '__main__':
    unittest.main()
