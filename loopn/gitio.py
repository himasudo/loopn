"""Git plumbing in a repository that only Loopn writes to.

The agent's workspace is read as plain files. Its `.git`, hooks, config and
attributes are never used: trees are built from file bytes with filters off.
"""
from __future__ import annotations

import base64
import os
from pathlib import Path
import stat
import subprocess
import tarfile
import tempfile
import threading

from .github import TokenRefused


NETWORK_TIMEOUT = 180  # seconds for fetch, ls-remote and push; a hung remote must not hang the controller

# What these commands say when the server answers 401: it does not accept the credentials it was sent, or it was
# sent none and asks for them (git cannot, with prompts off, and says so).
_NETWORK = ("fetch", "ls-remote", "push")
_REFUSED = ("authentication failed", "could not read username", "terminal prompts disabled",
            "invalid username or token", "invalid username or password", "returned error: 401")


class GitError(RuntimeError):
    pass


_LOCKS, _LOCKS_GUARD = {}, threading.Lock()


def _lock_for(path):
    """One lock per repository path, shared by every Repo object made for it in this process."""
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(str(Path(path).absolute()), threading.RLock())


class UnsafeWorkspace(RuntimeError):
    pass


def _env(extra=None):
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": "/nonexistent",
        "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_OPTIONAL_LOCKS": "0",
    }
    env.update(extra or {})
    return env


class Repo:
    def __init__(self, path, token=None, label="the token"):
        self.path = Path(path)
        self.token = token   # callable returning a GitHub token, used only for HTTPS remotes
        self.label = label   # what the token is called when the remote refuses it
        self._lock = _lock_for(self.path)   # threads of one controller share a repository; see fetch
        with self._lock:
            if not (self.path / "HEAD").exists():
                self.path.mkdir(parents=True, exist_ok=True)
                self._run(["git", "init", "--bare", "-q", str(self.path)], cwd=None)
                self.git("config", "core.hooksPath", os.devnull)
                self.git("config", "gc.auto", "0")

    def _run(self, argv, *, cwd, data=None, env=None, check=True, timeout=None):
        try:
            proc = subprocess.run(argv, cwd=cwd, input=data, env=_env(env), timeout=timeout,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except subprocess.TimeoutExpired:
            raise GitError("%s timed out after %ss" % (" ".join(argv[:2]), timeout)) from None
        if check and proc.returncode != 0:
            said = proc.stderr.decode("utf-8", "replace").strip()
            if argv[1:2] and argv[1] in _NETWORK and any(phrase in said.lower() for phrase in _REFUSED):
                raise TokenRefused(self.label, said.splitlines()[-1], sent="GIT_CONFIG_COUNT" in (env or {}))
            raise GitError("%s failed: %s" % (" ".join(argv[:3]), said[-500:]))
        return proc

    def git(self, *args, data=None, env=None, cwd=None, check=True, timeout=None):
        full = {"GIT_DIR": str(self.path), **(env or {})}
        return self._run(["git", *args], cwd=cwd, data=data, env=full, check=check, timeout=timeout).stdout

    def text(self, *args, **kw):
        return self.git(*args, **kw).decode("utf-8", "replace").strip()

    def _auth(self, remote):
        """Environment that authenticates one HTTPS remote. The token never appears in argv or in a file."""
        token = self.token() if self.token and str(remote).startswith("https://") else ""
        if not token:
            return {}
        host = str(remote).split("/")[2]
        basic = base64.b64encode(("x-access-token:" + token).encode()).decode()
        return {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.https://%s/.extraheader" % host,
                "GIT_CONFIG_VALUE_0": "Authorization: Basic " + basic}

    # ---- remote ------------------------------------------------------------------------

    def fetch(self, remote, branch):
        """Fetch one branch and return its commit SHA."""
        ref = "refs/loopn/base/" + branch
        with self._lock:   # every fetch of a branch writes the same ref, so two at once would fight over it
            self.git("fetch", "-q", "--no-tags", remote, "+refs/heads/%s:%s" % (branch, ref), env=self._auth(remote),
                     timeout=NETWORK_TIMEOUT)
            return self.text("rev-parse", "--verify", ref + "^{commit}")

    def remote_head(self, remote, branch):
        out = self.text("ls-remote", remote, "refs/heads/" + branch, env=self._auth(remote), timeout=NETWORK_TIMEOUT)
        return out.split()[0] if out else None

    def push(self, remote, sha, branch, dry_run=False):
        """Non-force push of exactly one commit to one branch. A dry run asks the remote and creates nothing."""
        self.git("push", "-q", *(["--dry-run"] if dry_run else []), remote, "%s:refs/heads/%s" % (sha, branch),
                 env=self._auth(remote), timeout=NETWORK_TIMEOUT)

    # ---- trees -------------------------------------------------------------------------

    def export(self, treeish, dest):
        """Write the files of a commit or tree into a new directory. No `.git` is created."""
        dest = Path(dest)
        dest.mkdir(parents=True, exist_ok=False)
        with tempfile.TemporaryFile() as tar:
            proc = subprocess.run(["git", "archive", "--format=tar", treeish], stdout=tar,
                                  stderr=subprocess.PIPE, env=_env({"GIT_DIR": str(self.path)}))
            if proc.returncode != 0:
                raise GitError("git archive failed: " + proc.stderr.decode("utf-8", "replace")[-300:])
            tar.seek(0)
            with tarfile.open(fileobj=tar, mode="r:") as archive:
                archive.extractall(dest, filter="tar")

    def capture(self, directory):
        """Build a tree object from the files in a directory and return its SHA.

        Reads files as data. Skips every `.git` entry. Refuses anything that is
        not a regular file, a directory or a symlink.
        """
        root = Path(directory)
        files, links = [], []

        def walk(path, prefix):
            with os.scandir(path) as entries:
                for entry in sorted(entries, key=lambda e: e.name):
                    if entry.name == ".git":
                        continue
                    rel = prefix + entry.name
                    if any(ord(ch) < 32 for ch in rel) or '"' in rel or "\\" in rel:
                        raise UnsafeWorkspace("unsupported character in path")
                    info = entry.stat(follow_symlinks=False)
                    if stat.S_ISDIR(info.st_mode):
                        walk(entry.path, rel + "/")
                    elif stat.S_ISLNK(info.st_mode):
                        links.append((rel, os.readlink(entry.path)))
                    elif stat.S_ISREG(info.st_mode):
                        files.append((rel, "100755" if info.st_mode & 0o111 else "100644"))
                    else:
                        raise UnsafeWorkspace("unsupported file type: " + rel)

        walk(root, "")
        lines = []
        if files:
            names = "\n".join(rel for rel, _ in files) + "\n"
            shas = self.git("hash-object", "-w", "--no-filters", "--stdin-paths",
                            data=names.encode("utf-8"), cwd=str(root)).decode().split()
            if len(shas) != len(files):
                raise GitError("hash-object returned an unexpected number of objects")
            lines += ["%s %s\t%s" % (mode, sha, rel) for (rel, mode), sha in zip(files, shas)]
        for rel, target in links:
            sha = self.git("hash-object", "-w", "--stdin", data=os.fsencode(target)).decode().strip()
            lines.append("120000 %s\t%s" % (sha, rel))
        with tempfile.TemporaryDirectory() as tmp:
            index = {"GIT_INDEX_FILE": os.path.join(tmp, "index")}
            if lines:
                self.git("update-index", "--add", "--index-info",
                         data=("\n".join(lines) + "\n").encode("utf-8"), env=index)
            else:
                self.git("read-tree", "--empty", env=index)
            return self.git("write-tree", env=index).decode().strip()

    def with_files(self, tree, files):
        """A tree like `tree` with these files (path -> text) added or replaced. Nothing is read from disk."""
        lines = []
        for rel, text in sorted(files.items()):
            sha = self.git("hash-object", "-w", "--no-filters", "--stdin", data=text.encode("utf-8")).decode().strip()
            lines.append("100644 %s\t%s" % (sha, rel))
        with tempfile.TemporaryDirectory() as tmp:
            index = {"GIT_INDEX_FILE": os.path.join(tmp, "index")}
            self.git("read-tree", tree, env=index)
            self.git("update-index", "--add", "--replace", "--index-info",
                     data=("\n".join(lines) + "\n").encode("utf-8"), env=index)
            return self.git("write-tree", env=index).decode().strip()

    def merge(self, base, tree, tip):
        """Apply what `tree` changed since the commit `base` to the commit `tip`, as a three-way merge.

        Returns (merged tree, []) or (None, [conflicted paths]). Nothing is checked out and no ref moves.
        """
        mine = self.commit(tree, base, "merge input", name="loopn", email="", when=0)
        proc = self._run(["git", "merge-tree", "--write-tree", "--name-only", "--merge-base=" + base, tip, mine],
                         cwd=None, env={"GIT_DIR": str(self.path)}, check=False, timeout=NETWORK_TIMEOUT)
        if proc.returncode == 129:   # Git's usage error: this Git has no `merge-tree --write-tree`
            found = self._run(["git", "--version"], cwd=None, check=False).stdout.decode().strip()
            raise GitError("putting work on a moved branch needs Git 2.38 or newer (this is %s)" % (found or "unknown"))
        lines = proc.stdout.decode("utf-8", "surrogateescape").split("\n")
        if proc.returncode not in (0, 1) or len(lines[0]) not in (40, 64):
            raise GitError("git merge-tree failed: " + proc.stderr.decode("utf-8", "replace").strip()[-300:])
        if proc.returncode == 0:
            return lines[0], []
        names = []
        for line in lines[1:]:
            if not line:
                break
            names.append(line)
        return None, names or ["(unknown)"]

    def tree_of(self, commit):
        return self.text("rev-parse", "--verify", commit + "^{tree}")

    def changes(self, base, tree):
        """[(status, path)] between two trees. Renames are reported as delete plus add."""
        out = self.git("diff-tree", "-r", "--no-renames", "--name-status", "-z", base, tree)
        parts = out.decode("utf-8", "surrogateescape").split("\0")
        return [(parts[i], parts[i + 1]) for i in range(0, len(parts) - 1, 2)]

    def diff(self, base, tree, limit=30_000):
        """Unified diff between two trees, cut at `limit` characters."""
        text = self.git("diff", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames", base, tree)
        text = text.decode("utf-8", "replace")
        return text if len(text) <= limit else text[:limit] + "\n[diff cut]\n"

    def entries(self, tree):
        """{path: (mode, sha, size)} for every blob in a tree."""
        out = self.git("ls-tree", "-r", "-l", "-z", tree).decode("utf-8", "surrogateescape")
        result = {}
        for record in filter(None, out.split("\0")):
            meta, path = record.split("\t", 1)
            mode, _kind, sha, size = meta.split()
            result[path] = (mode, sha, int(size) if size != "-" else 0)
        return result

    def blob(self, sha):
        return self.git("cat-file", "blob", sha)

    def commit(self, tree, parent, message, *, name, email, when):
        """Create a commit whose SHA depends only on its inputs, so a retry yields the same SHA."""
        stamp = "@%d +0000" % int(when)
        ident = {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email, "GIT_AUTHOR_DATE": stamp,
                 "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": email, "GIT_COMMITTER_DATE": stamp}
        return self.git("commit-tree", tree, "-p", parent, data=message.encode("utf-8"), env=ident).decode().strip()
