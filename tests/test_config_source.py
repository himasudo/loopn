import dataclasses
import os
import socket
import sqlite3
import subprocess
import unittest
from unittest import mock

from loopn.config import ConfigError, ProjectConfig, SourceConfig, parse_config
from loopn.engineering.contracts import BoundaryError
from loopn.sandbox.config import source_policy_from_config
from loopn.sandbox.workspace import DEFAULT_SOURCE_POLICY, POLICY_CEILINGS, SourcePolicy

BASE = '[projects.p]\nrepository_id = 1\n'


def src(body=None):
    text = BASE + ('' if body is None else '[projects.p.source]\n' + body)
    return parse_config(text).projects["p"].source


class ParseTests(unittest.TestCase):
    def test_omitted_equals_default(self):
        p = source_policy_from_config(src())
        self.assertEqual(p, DEFAULT_SOURCE_POLICY)
        self.assertEqual(p.identity, DEFAULT_SOURCE_POLICY.identity)
        self.assertTrue(p.is_default)
        self.assertIs(type(p), SourcePolicy)

    def test_explicit_defaults_same_identity(self):
        d = DEFAULT_SOURCE_POLICY
        body = "\n".join(f"{k} = {getattr(d, k)}" for k in
                         ("max_files", "max_file_bytes", "max_total_bytes",
                          "max_directory_entries", "max_directories")) + "\nallow_binary = false\n"
        self.assertEqual(src(body), src())
        self.assertEqual(source_policy_from_config(src(body)).identity, d.identity)

    def test_nondefault_identity_and_large_binary(self):
        body = "max_files=2000\nmax_directory_entries=2000\nmax_directories=2000\nallow_binary=true\n"
        p = source_policy_from_config(src(body))
        self.assertGreater(p.max_files, 1024)
        self.assertTrue(p.allow_binary)
        self.assertNotEqual(p.identity, DEFAULT_SOURCE_POLICY.identity)
        self.assertFalse(p.is_default)
        for body in ("allow_binary=true\n", "max_files=1025\n"):
            one = source_policy_from_config(src(body))
            self.assertNotEqual(one.identity, DEFAULT_SOURCE_POLICY.identity)

    def test_ceilings_accepted_and_exceeded(self):
        total = POLICY_CEILINGS["max_total_bytes"]
        ok = src(f"max_total_bytes={total}\nmax_file_bytes={POLICY_CEILINGS['max_file_bytes']}\n")
        self.assertEqual(ok.max_total_bytes, total)
        for key, ceil in POLICY_CEILINGS.items():
            with self.subTest(key=key), self.assertRaises(ConfigError):
                src(f"{key}={ceil + 1}\n")

    def test_invalid_toml_values(self):
        bad = ["bogus=1\n", "max_files=true\n", "max_files=0\n", "max_files=-1\n", "max_files=1.0\n",
               'max_files="1"\n', "allow_binary=1\n", 'allow_binary="true"\n', "max_file_bytes=0\n",
               "max_file_bytes=9000000\n", "max_total_bytes=1000\n", "max_directories=false\n",
               "max_directory_entries=0\n"]
        for body in bad:
            with self.subTest(body=body), self.assertRaises(ConfigError):
                src(body)
        with self.assertRaises(ConfigError):
            parse_config(BASE + "source = 3\n")

    def test_file_bytes_equal_total_ok(self):
        self.assertEqual(src("max_file_bytes=100\nmax_total_bytes=100\n").max_file_bytes, 100)


class DirectTests(unittest.TestCase):
    def test_invalid_direct_values(self):
        cases = ({"max_files": True}, {"max_files": 0}, {"max_files": 1.0}, {"max_files": 65537},
                 {"max_directories": -1}, {"max_directory_entries": "1"}, {"allow_binary": 1},
                 {"allow_binary": None}, {"max_file_bytes": 9 * 1024 * 1024}, {"max_total_bytes": 10**30})
        for kw in cases:
            with self.subTest(kw=kw), self.assertRaises(BoundaryError):
                source_policy_from_config(dataclasses.replace(src(), **kw))

    def test_wrong_types(self):
        for bad in (None, {}, DEFAULT_SOURCE_POLICY, object(), parse_config(BASE).projects["p"]):
            with self.subTest(bad=bad), self.assertRaises(BoundaryError):
                source_policy_from_config(bad)

    def test_immutable(self):
        cfg = src()
        with self.assertRaises(dataclasses.FrozenInstanceError):
            cfg.max_files = 5
        project = parse_config(BASE).projects["p"]
        with self.assertRaises(dataclasses.FrozenInstanceError):
            project.source = cfg
        self.assertIsInstance(project, ProjectConfig)
        self.assertIsInstance(cfg, SourceConfig)

    def test_no_side_effects(self):
        cfg = src("allow_binary=true\n")
        before = dataclasses.astuple(cfg)
        with mock.patch("builtins.open", side_effect=AssertionError), \
                mock.patch("os.open", side_effect=AssertionError), \
                mock.patch("os.stat", side_effect=AssertionError), \
                mock.patch("os.getenv", side_effect=AssertionError), \
                mock.patch.object(subprocess, "Popen", side_effect=AssertionError), \
                mock.patch.object(socket, "socket", side_effect=AssertionError), \
                mock.patch.object(sqlite3, "connect", side_effect=AssertionError):
            policy = source_policy_from_config(cfg)
        self.assertTrue(policy.allow_binary)
        self.assertEqual(dataclasses.astuple(cfg), before)


if __name__ == "__main__":
    unittest.main()
