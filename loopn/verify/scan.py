"""Source secret scanner (moved verbatim from loopn.sandbox.workspace). Stdlib only, no I/O."""
from pathlib import PurePosixPath
import re


def secret_candidate(path, data):
    name = PurePosixPath(path).name.casefold()
    if name in (".env", "auth.json", "id_rsa", "id_ed25519") or name.endswith((".pem", ".key", ".p12")):
        return True
    return bool(re.search(rb"-----BEGIN [^-]*PRIVATE KEY-----|(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{16,}|sk-[A-Za-z0-9_-]{16,}", data))
