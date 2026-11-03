"""Fresh controller-owned Git object stores; no candidate config or hooks.

Only local Git plumbing is exposed. Network fetching/pushing, checkouts,
worktree links, signing, credential helpers and shell execution are absent.
"""
import os
from pathlib import Path
import shutil
import subprocess

from loopn.engineering.contracts import BoundaryError, object_id
from loopn.sandbox.workspace import FrozenTree


class GitStore:
    def __init__(self, directory):
        root = Path(directory)
        if not root.is_absolute() or root.parent.resolve() != root.parent:
            raise BoundaryError("Git store needs a canonical trusted parent")
        info = root.parent.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise BoundaryError("Git store parent must be owner-only")
        self.root = root
        # A fresh store cannot inherit a repository's config, hooks, alternates,
        # common directory, replacements or filter programs.
        root.mkdir(mode=0o700)
        self.home = root / "home"; self.home.mkdir(mode=0o700)
        self.hooks = root / "empty-hooks"; self.hooks.mkdir(mode=0o700)
        self.objects = root / "repository.git"
        found = shutil.which("git", path="/usr/bin:/bin")
        if found is None:
            raise BoundaryError("trusted system Git is unavailable")
        self.git = str(Path(found).resolve())
        for entry in (Path(self.git), *Path(self.git).parents):
            status = entry.stat()
            if status.st_uid != 0 or status.st_mode & 0o022:
                raise BoundaryError("unsafe system Git installation")
        self.env = {"PATH": "/usr/bin:/bin", "HOME": str(self.home),
                    "LANG": "C", "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_ATTR_NOSYSTEM": "1",
                    "GIT_TERMINAL_PROMPT": "0", "GIT_NO_REPLACE_OBJECTS": "1"}
        self._run("init", "--bare", "--object-format=sha1", str(self.objects))

    def _run(self, *args, data=None):
        try:
            completed = subprocess.run(
                [self.git, "-c", "core.hooksPath=" + str(self.hooks),
                 "-c", "core.fsmonitor=false", "-c", "core.attributesFile=/dev/null",
                 "-c", "protocol.allow=never", "--git-dir=" + str(self.objects), *args],
                cwd=self.root, env=self.env, input=data, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, timeout=15, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise BoundaryError("trusted Git plumbing unavailable or timed out") from None
        # Only init/hash-object/mktree/rev-parse are called; their output size
        # is independent of repository content, unlike logs/diffs/cat-file.
        if completed.returncode or len(completed.stdout) > 4096:
            raise BoundaryError("trusted Git plumbing failed")
        return completed.stdout.strip().decode("ascii", "strict")

    def store(self, frozen: FrozenTree):
        nodes = {}
        for file in frozen.files:
            written = self._run("hash-object", "--no-filters", "-w", "--stdin", data=file.content)
            if written != file.blob_sha:
                raise BoundaryError("Git blob differs from frozen source")
            current = nodes
            parts = file.path.split("/")
            for part in parts[:-1]:
                current = current.setdefault(part, {})
            current[parts[-1]] = file

        def tree(node):
            entries = []
            for name, value in node.items():
                if isinstance(value, dict):
                    entries.append(b"040000 tree " + tree(value).encode() + b"\t" + name.encode() + b"\0")
                else:
                    entries.append(format(value.mode, "o").encode() + b" blob " + value.blob_sha.encode() + b"\t" + name.encode() + b"\0")
            return object_id(self._run("mktree", "-z", data=b"".join(entries)))
        written = tree(nodes)
        if written != frozen.tree_sha:
            raise BoundaryError("Git tree differs from frozen source")
        return written
