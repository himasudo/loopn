import os
import socket
import sqlite3
import subprocess
import unittest
from dataclasses import replace
from types import MappingProxyType
from unittest import mock

from loopn.config import parse_config
from loopn.engineering.contracts import BoundaryError
from loopn.publish.ci import CIPolicy, RequiredCheck, decode_ci_policy
from loopn.publish.config import simple_ci_policy_from_config as build

TOML = '[projects.p]\nrepository_id = 5\nrequired_checks = ["zeta", "alpha", "mid"]\n'
IDS = {"zeta": 3, "alpha": 1, "mid": 2}


def project(checks=("zeta", "alpha", "mid")):
    return replace(parse_config(TOML).projects["p"], required_checks=checks)


class BuilderTests(unittest.TestCase):
    def test_toml_to_policy_and_identity(self):
        cfg = parse_config(TOML).projects["p"]
        policy = build(cfg, IDS, 90)
        manual = CIPolicy.simple([RequiredCheck("zeta", 3), RequiredCheck("alpha", 1), RequiredCheck("mid", 2)], 90)
        self.assertEqual(policy, manual)
        self.assertEqual(policy.identity, manual.identity)
        self.assertEqual([c.name for c in policy.checks], ["zeta", "alpha", "mid"])
        self.assertEqual(policy.mode, "simple")
        self.assertEqual(decode_ci_policy(policy.document), policy)
        self.assertEqual(decode_ci_policy(policy.document).identity, policy.identity)

    def test_identity_changes(self):
        base = build(project(), IDS, 90).identity
        renamed = build(project(("zeta", "alpha", "mid2")), {"zeta": 3, "alpha": 1, "mid2": 2}, 90)
        self.assertNotEqual(base, renamed.identity)
        self.assertNotEqual(base, build(project(), dict(IDS, mid=9), 90).identity)
        self.assertNotEqual(base, build(project(), IDS, 91).identity)
        self.assertNotEqual(base, build(project(("alpha", "zeta", "mid")), IDS, 90).identity)

    def test_accepts_mapping_and_list_checks(self):
        self.assertEqual(build(project(["zeta", "alpha", "mid"]), MappingProxyType(IDS), 300).max_age_seconds, 300)
        self.assertEqual(build(project(("a",)), {"a": 1}, 1).max_age_seconds, 1)

    def test_invalid_app_id_mappings(self):
        bad = [{"zeta": 3, "alpha": 1}, dict(IDS, extra=4), {"zeta": 3, "alpha": 1, "other": 2}, {}, None,
               [("zeta", 1)], dict(IDS, mid=True), dict(IDS, mid=0), dict(IDS, mid=-1), dict(IDS, mid=1.0),
               dict(IDS, mid="2"), dict(IDS, mid=None), {"zeta": 3, "alpha": 1, 5: 2}, {"zeta": 3, "alpha": 1, "mid ": 2}]
        for ids in bad:
            with self.subTest(ids=ids), self.assertRaises(BoundaryError):
                build(project(), ids, 60)

    def test_invalid_checks(self):
        many = tuple(f"c{i}" for i in range(21))
        cases = [(), [], None, "abc", ("a", "a"), ("a", 1), (None,), ("",), ("  ",), ("a\nb",), ("x" * 121,),
                 many, ("a\x7f",)]
        for checks in cases:
            ids = {c: 1 for c in checks if isinstance(c, str)} if isinstance(checks, (tuple, list)) else {}
            with self.subTest(checks=checks), self.assertRaises(BoundaryError):
                build(project(checks), ids, 60)
        ok = tuple(f"c{i}" for i in range(20))
        self.assertEqual(len(build(project(ok), {c: 1 for c in ok}, 60).checks), 20)

    def test_invalid_ages(self):
        for age in (0, -1, 301, True, False, 1.5, 60.0, "60", None, 10**1000):
            with self.subTest(age=age), self.assertRaises(BoundaryError):
                build(project(), IDS, age)

    def test_invalid_project(self):
        for p in (None, {"required_checks": ("a",)}, object()):
            with self.assertRaises(BoundaryError):
                build(p, {"a": 1}, 60)

    def test_no_mutation_or_io(self):
        ids = dict(IDS)
        cfg = project()
        with mock.patch.object(os, "environ", {}), \
                mock.patch("builtins.open", side_effect=AssertionError("open")), \
                mock.patch.object(os, "stat", side_effect=AssertionError("stat")), \
                mock.patch.object(subprocess, "Popen", side_effect=AssertionError("proc")), \
                mock.patch.object(socket, "socket", side_effect=AssertionError("net")), \
                mock.patch.object(sqlite3, "connect", side_effect=AssertionError("db")):
            build(cfg, ids, 60)
        self.assertEqual(ids, IDS)
        self.assertEqual(cfg, project())


if __name__ == "__main__":
    unittest.main()
