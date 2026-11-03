import importlib
import sys
import unittest

from loopn.verify.scan import secret_candidate


class SecretScanTests(unittest.TestCase):
    def test_sensitive_names_case_folded(self):
        for name in (".env", ".ENV", "a/b/Auth.JSON", "id_rsa", "ID_ED25519", "x/k.PEM", "k.key", "a/b.P12"):
            self.assertTrue(secret_candidate(name, b"harmless"), name)
        for name in ("env", "auth.jsonl", "id_rsa.pub", "pem", "a.keys", "notes.txt"):
            self.assertFalse(secret_candidate(name, b"harmless"), name)

    def test_token_length_boundaries(self):
        for prefix in (b"ghp_", b"gho_", b"ghu_", b"ghs_", b"ghr_", b"github_pat_", b"sk-"):
            self.assertTrue(secret_candidate("a.txt", prefix + b"A" * 16), prefix)
            self.assertTrue(secret_candidate("a.txt", prefix + b"A" * 17), prefix)
            self.assertFalse(secret_candidate("a.txt", prefix + b"A" * 15), prefix)
        self.assertFalse(secret_candidate("a.txt", b"ghx_" + b"A" * 20))
        self.assertTrue(secret_candidate("a.txt", b"sk-" + b"a_-" * 6))

    def test_private_key_markers(self):
        for kind in (b"RSA ", b"EC ", b"OPENSSH ", b""):
            self.assertTrue(secret_candidate("a.txt", b"-----BEGIN " + kind + b"PRIVATE KEY-----"))
        self.assertFalse(secret_candidate("a.txt", b"-----BEGIN PUBLIC KEY-----"))
        self.assertFalse(secret_candidate("a.txt", b"-----BEGIN PRIVATE KEY"))

    def test_benign_content(self):
        self.assertFalse(secret_candidate("src/main.py", b"print('hello')\n"))
        self.assertFalse(secret_candidate("a.txt", b""))
        self.assertFalse(secret_candidate("a.txt", b"sk-short and ghp_tiny"))

    def test_binary_bytes_scanned(self):
        self.assertTrue(secret_candidate("a.bin", b"\x00\xff" + b"ghp_" + b"B" * 16 + b"\x00"))
        self.assertFalse(secret_candidate("a.bin", b"\x00\xff\xfe\x80 plain"))

    def test_compat_exports_identical_in_any_import_order(self):
        names = ("loopn.engineering.workspace", "loopn.sandbox.workspace", "loopn.verify.scan")
        for first in names[:2]:
            for name in names:
                sys.modules.pop(name, None)
            importlib.import_module(first)
            eng, sbx, new = (importlib.import_module(n) for n in names)
            self.assertIs(eng.secret_candidate, sbx.secret_candidate)
            self.assertIs(sbx.secret_candidate, new.secret_candidate)
            self.assertEqual(new.secret_candidate.__module__, "loopn.verify.scan")

    def test_source_file_rejects_secrets(self):
        from loopn.sandbox.workspace import SourceFile, SourcePolicy, DEFAULT_SOURCE_POLICY, BoundaryError
        token = b"sk-" + b"Z" * 20
        binary = SourcePolicy(allow_binary=True)
        for policy in (DEFAULT_SOURCE_POLICY, binary):
            with self.assertRaises(BoundaryError):
                SourceFile("a.txt", token, policy=policy)
            with self.assertRaises(BoundaryError):
                SourceFile(".env", b"x", policy=policy)
        with self.assertRaises(BoundaryError):
            SourceFile("a.bin", b"\x00" + token, policy=binary)
        self.assertEqual(SourceFile("a.bin", b"\x00\x01", policy=binary).content, b"\x00\x01")


if __name__ == "__main__":
    unittest.main()
