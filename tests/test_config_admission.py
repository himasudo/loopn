import math
import os
import unittest
from unittest import mock

from loopn.config import AdmissionConfig, parse_config
from loopn.sandbox import admission as adm
from loopn.sandbox.admission import (AdmissionError, AdmissionPolicy, MemoryObservation,
                                     decide, policy_from_config)

MIB = 1 << 20
RES = 4096
MAXREQ = 1 << 30


def obs(avail, psi=0.0):
    return MemoryObservation(avail, 0, None, psi)


class ConversionTests(unittest.TestCase):
    def test_default_toml(self):
        cfg = parse_config('').admission
        p = policy_from_config(cfg, RES, MAXREQ)
        self.assertIsInstance(p, AdmissionPolicy)
        self.assertEqual((p.reserve_bytes, p.min_available_bytes, p.max_pressure_avg10, p.max_request_bytes),
                         (RES, 2048 * MIB, 20.0, MAXREQ))
        req = 1000
        need = req + 2048 * MIB
        self.assertTrue(decide(p, req, obs(need, 20.0)).admitted)
        self.assertIn(adm.R_BELOW_MIN_AVAILABLE, decide(p, req, obs(need - 1, 20.0)).reasons)
        self.assertEqual(decide(p, req, obs(need, 20.01)).reasons, (adm.R_PRESSURE,))

    def test_nondefault_toml_boundaries(self):
        text = '[admission]\nmin_free_memory_mb = 100\nmax_memory_pressure_avg10 = 7.5\n'
        cfg = parse_config(text).admission
        p = policy_from_config(cfg, RES, MAXREQ)
        self.assertEqual(p.min_available_bytes, 100 * MIB)
        self.assertEqual(p.max_pressure_avg10, 7.5)
        req = 1000
        need = req + 100 * MIB
        self.assertTrue(decide(p, req, obs(need, 7.5)).admitted)
        self.assertIn(adm.R_BELOW_MIN_AVAILABLE, decide(p, req, obs(need - 1, 7.5)).reasons)
        self.assertEqual(decide(p, req, obs(need, 7.51)).reasons, (adm.R_PRESSURE,))
        big = obs(MAXREQ + 200 * MIB)
        self.assertTrue(decide(p, MAXREQ, big).admitted)
        self.assertIn(adm.R_REQUEST_TOO_LARGE, decide(p, MAXREQ + 1, big).reasons)

    def test_reserve_boundary(self):
        p = policy_from_config(AdmissionConfig(0, 50.0), 500, 1000)
        self.assertTrue(decide(p, 100, obs(600)).admitted)
        self.assertEqual(decide(p, 100, obs(599)).reasons, (adm.R_INSUFFICIENT_AVAILABLE,))

    def test_explicit_args_required(self):
        cfg = AdmissionConfig()
        with self.assertRaises(TypeError):
            policy_from_config(cfg)
        with self.assertRaises(TypeError):
            policy_from_config(cfg, RES)
        for bad in (True, 1.0, '1', None, -1):
            with self.assertRaises(AdmissionError):
                policy_from_config(cfg, bad, MAXREQ)
        for bad in (True, 1.0, None, 0):
            with self.assertRaises(AdmissionError):
                policy_from_config(cfg, RES, bad)

    def test_min_free_memory_config_bound(self):
        p = policy_from_config(AdmissionConfig(1 << 30, 1.0), RES, MAXREQ)
        self.assertEqual(p.min_available_bytes, (1 << 30) * 1048576)
        with self.assertRaises(AdmissionError):
            policy_from_config(AdmissionConfig((1 << 30) + 1, 1.0), RES, MAXREQ)

    def test_invalid_direct_config(self):
        for mb in (True, 1.0, '5', None, -1, 1 << 60):
            with self.assertRaises(AdmissionError, msg=repr(mb)):
                policy_from_config(AdmissionConfig(mb, 1.0), RES, MAXREQ)
        for pr in (True, '1', None, math.nan, math.inf, -math.inf, -0.1, 100.1):
            with self.assertRaises(AdmissionError, msg=repr(pr)):
                policy_from_config(AdmissionConfig(1, pr), RES, MAXREQ)
        for pr in (10 ** 1000, -10 ** 1000, 101, -1):
            with self.assertRaises(AdmissionError, msg=repr(pr)):
                policy_from_config(AdmissionConfig(1, pr), RES, MAXREQ)
        with self.assertRaises(AdmissionError):
            policy_from_config(object(), RES, MAXREQ)
        with self.assertRaises(AdmissionError):
            policy_from_config({'min_free_memory_mb': 1}, RES, MAXREQ)

    def test_overflow_bounds(self):
        cfg = AdmissionConfig(1 << 30, 1.0)
        policy_from_config(cfg, RES, MAXREQ)
        with self.assertRaises(AdmissionError) as c:
            policy_from_config(cfg, adm.MAX_VALUE, MAXREQ)
        self.assertEqual(c.exception.code, 'invalid_bounds')
        with self.assertRaises(AdmissionError):
            policy_from_config(AdmissionConfig(1, 1.0), RES, adm.MAX_VALUE)

    def test_no_side_effects(self):
        cfg = AdmissionConfig(10, 5.0)
        boom = AssertionError('forbidden')
        with mock.patch('builtins.open', side_effect=boom), \
                mock.patch('os.open', side_effect=boom), \
                mock.patch('os.getenv', side_effect=boom), \
                mock.patch.object(os, 'environ', mock.MagicMock(side_effect=boom)), \
                mock.patch('subprocess.Popen', side_effect=boom), \
                mock.patch('socket.socket', side_effect=boom), \
                mock.patch('sqlite3.connect', side_effect=boom):
            p = policy_from_config(cfg, RES, MAXREQ)
        self.assertEqual(p.min_available_bytes, 10 * MIB)


if __name__ == '__main__':
    unittest.main()
