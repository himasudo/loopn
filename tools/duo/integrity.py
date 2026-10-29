"""Content-based integrity fingerprints for locations the agents must never modify.

Fail-closed by design: anything that cannot be hashed completely and consistently raises
FingerprintError instead of producing a (possibly matching) digest.

What is hashed, per entry: type, relative path, st_mode, uid, gid, and
  * regular files: size and the SHA-256 of the file bytes,
  * symlinks: the link target string (links are never followed),
  * directories: mode/uid/gid and the sorted child names.
mtime/ctime/inode are deliberately NOT part of the digest: they carry no integrity
information (an attacker can restore them) and would cause false alarms on benign touches.

Each fingerprint() is two complete passes that must agree.  Traversal is done with directory file descriptors and O_NOFOLLOW so a path component swapped
for a symlink during the walk cannot redirect the hash outside the tree, and the root and every
subdirectory are re-bound to their path (device/inode) after being walked, so a directory swapped
out from under the walk is rejected rather than hashed as a detached original.  Unsupported objects
(FIFOs, sockets, devices), unreadable entries, files that change while being read, directories
that change while being listed, and trees that exceed the configured bounds all raise.

Git working trees (a `.git` directory at the root) are hashed completely, `.git` included
(hooks, config, refs, objects), except `.git/index`, whose bytes change whenever anything runs
`git status`.  The index is covered logically instead, by hashing `git ls-files -s`
(staged mode+blob+path), which is independent of stat caches.

Ignored by design: entries named `__pycache__` at any depth (interpreter caches).
"""
import hashlib
import os
import stat
import subprocess

MAX_ENTRIES = 200_000
MAX_BYTES = 2 << 30
MAX_DEPTH = 64
IGNORED_DIRS = frozenset({'__pycache__'})
_CHUNK = 1 << 20


class FingerprintError(Exception):
    """The location could not be fingerprinted completely and consistently."""


class _Budget:
    def __init__(self, max_entries, max_bytes):
        self.entries = 0
        self.bytes = 0
        self.max_entries, self.max_bytes = max_entries, max_bytes

    def entry(self, rel):
        self.entries += 1
        if self.entries > self.max_entries:
            raise FingerprintError(f'more than {self.max_entries} entries (at {rel}); refusing partial hash')

    def data(self, n, rel):
        self.bytes += n
        if self.bytes > self.max_bytes:
            raise FingerprintError(f'more than {self.max_bytes} bytes to hash (at {rel}); refusing partial hash')


def _rec(kind, rel, st, extra=''):
    return f'{kind}\0{rel}\0{st.st_mode:o}\0{st.st_uid}\0{st.st_gid}\0{extra}\n'.encode('utf-8', 'surrogateescape')


def _hash_file(dirfd, name, rel, st, bud, hook):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    try:
        fd = os.open(name, flags, dir_fd=dirfd)
    except OSError as exc:
        raise FingerprintError(f'cannot open {rel}: {exc.strerror}') from exc
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode) or (fst.st_ino, fst.st_dev) != (st.st_ino, st.st_dev):
            raise FingerprintError(f'{rel} was replaced while hashing')
        if hook:
            hook(rel)
        fh = hashlib.sha256()
        total = 0
        while True:
            try:
                chunk = os.read(fd, _CHUNK)
            except OSError as exc:
                raise FingerprintError(f'cannot read {rel}: {exc.strerror}') from exc
            if not chunk:
                break
            total += len(chunk)
            bud.data(len(chunk), rel)
            fh.update(chunk)
        after = os.fstat(fd)
        if (after.st_size, after.st_mtime_ns, after.st_ino) != (fst.st_size, fst.st_mtime_ns, fst.st_ino) \
                or total != fst.st_size:
            raise FingerprintError(f'{rel} changed while hashing')
        try:
            again = os.stat(name, dir_fd=dirfd, follow_symlinks=False)
        except FileNotFoundError as exc:
            raise FingerprintError(f'{rel} vanished while hashing') from exc
        if (again.st_ino, again.st_dev) != (fst.st_ino, fst.st_dev):
            raise FingerprintError(f'{rel} was replaced while hashing')
        return fst, f'{fst.st_size}:{fh.hexdigest()}'
    finally:
        os.close(fd)


def _walk(dirfd, rel, depth, h, bud, git_root, hook):
    if depth > MAX_DEPTH:
        raise FingerprintError(f'directory nesting deeper than {MAX_DEPTH} at {rel}')
    before = os.fstat(dirfd)
    try:
        names = sorted(n for n in os.listdir(dirfd) if n not in IGNORED_DIRS)
    except OSError as exc:
        raise FingerprintError(f'cannot list {rel or "."}: {exc.strerror}') from exc
    h.update(_rec('d', rel, before, '\0'.join(names)))
    for name in names:
        crel = f'{rel}/{name}' if rel else name
        bud.entry(crel)
        try:
            st = os.stat(name, dir_fd=dirfd, follow_symlinks=False)
        except FileNotFoundError as exc:
            raise FingerprintError(f'{crel} vanished during traversal') from exc
        except OSError as exc:
            raise FingerprintError(f'cannot stat {crel}: {exc.strerror}') from exc
        mode = st.st_mode
        if stat.S_ISDIR(mode):
            try:
                cfd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dirfd)
            except OSError as exc:
                raise FingerprintError(f'cannot open directory {crel}: {exc.strerror}') from exc
            try:
                cst = os.fstat(cfd)
                if (cst.st_ino, cst.st_dev) != (st.st_ino, st.st_dev):
                    raise FingerprintError(f'{crel} was replaced during traversal')
                _walk(cfd, crel, depth + 1, h, bud, git_root, hook)
                try:
                    again = os.stat(name, dir_fd=dirfd, follow_symlinks=False)
                except OSError as exc:
                    raise FingerprintError(f'{crel} vanished during traversal') from exc
                if (again.st_ino, again.st_dev) != (cst.st_ino, cst.st_dev):
                    raise FingerprintError(f'{crel} was replaced during traversal')
            finally:
                os.close(cfd)
        elif stat.S_ISLNK(mode):
            try:
                target = os.readlink(name, dir_fd=dirfd)
            except OSError as exc:
                raise FingerprintError(f'cannot read link {crel}: {exc.strerror}') from exc
            h.update(_rec('l', crel, st, target))
        elif stat.S_ISREG(mode):
            if git_root and crel == '.git/index':
                continue
            fst, content = _hash_file(dirfd, name, crel, st, bud, hook)
            h.update(_rec('f', crel, fst, content))
        else:
            raise FingerprintError(f'unsupported filesystem object at {crel} (mode {mode:o})')
    after = os.fstat(dirfd)
    try:
        names2 = sorted(n for n in os.listdir(dirfd) if n not in IGNORED_DIRS)
    except OSError as exc:
        raise FingerprintError(f'cannot re-list {rel or "."}: {exc.strerror}') from exc
    if names2 != names:
        raise FingerprintError(f'directory {rel or "."} changed during traversal')


def _staged_state(path):
    r = subprocess.run(['git', '-c', 'safe.directory=*', 'ls-files', '-s', '-z'], cwd=path,
                       capture_output=True, env={**os.environ, 'GIT_OPTIONAL_LOCKS': '0'})
    if r.returncode != 0:
        raise FingerprintError(f'git ls-files failed in {path}: {r.stderr.decode(errors="replace")[:200]}')
    return hashlib.sha256(r.stdout).hexdigest()


def fingerprint(path, *, max_entries=MAX_ENTRIES, max_bytes=MAX_BYTES, _hook=None):
    """Digest of path from two consecutive full passes that must agree (see _fingerprint_once).

    A single pass is not a snapshot: something already hashed can be swapped for different content
    (e.g. a subdirectory renamed away and a modified copy installed) before the walk ends.  Requiring
    two complete passes to produce the same digest detects any such mutation that persists across the
    interval; a change made after the second pass is indistinguishable from one made after this call
    returns and is caught by the next check.
    """
    first = _fingerprint_once(path, max_entries=max_entries, max_bytes=max_bytes, _hook=_hook)
    second = _fingerprint_once(path, max_entries=max_entries, max_bytes=max_bytes, _hook=_hook)
    if first != second:
        raise FingerprintError(f"{os.fspath(path)} changed between consecutive hashing passes")
    return first


def _fingerprint_once(path, *, max_entries, max_bytes, _hook):
    """Return a hex digest of the content/structure under path, 'absent' if it does not exist.

    Raises FingerprintError if a complete, consistent hash cannot be produced.
    """
    path = os.fspath(path)
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return 'absent'
    except OSError as exc:
        raise FingerprintError(f'cannot stat {path}: {exc.strerror}') from exc
    if stat.S_ISLNK(st.st_mode):
        raise FingerprintError(f'{path} is a symlink; protect the real directory instead')
    h = hashlib.sha256()
    bud = _Budget(max_entries, max_bytes)
    if stat.S_ISREG(st.st_mode):
        parent = os.open(os.path.dirname(os.path.abspath(path)), os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            fst, content = _hash_file(parent, os.path.basename(path), '.', st, bud, _hook)
        finally:
            os.close(parent)
        h.update(_rec('f', '.', fst, content))
        return h.hexdigest()
    if not stat.S_ISDIR(st.st_mode):
        raise FingerprintError(f'{path} is neither a regular file nor a directory')
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as exc:
        raise FingerprintError(f'cannot open {path}: {exc.strerror}') from exc
    try:
        git_root = os.path.isdir(os.path.join(path, '.git'))
        _walk(fd, '', 0, h, bud, git_root, _hook)
        if git_root:
            h.update(b'staged\0' + _staged_state(path).encode())
        try:
            again = os.lstat(path)
        except OSError as exc:
            raise FingerprintError(f'{path} vanished during traversal') from exc
        if (again.st_ino, again.st_dev) != (st.st_ino, st.st_dev):
            raise FingerprintError(f'{path} was replaced during traversal')
    finally:
        os.close(fd)
    return h.hexdigest()


def fingerprints(paths, **kw):
    return {str(p): fingerprint(p, **kw) for p in paths}


def manifest(path, skip=()):
    """{relative path: descriptor} for every non-directory entry under path, from the filesystem
    only (no git state).  Descriptor: 'f:<mode>:<sha256>' | 'l:<target>'.  Top-level names in `skip`
    (e.g. our own '.git') are omitted.  Raises FingerprintError on anything unreadable/unsupported;
    never follows symlinks.  Used on quiescent disposable workspaces after their processes were drained.
    """
    root = os.fspath(path)
    out = {}
    stack = [('', root)]
    while stack:
        rel, d = stack.pop()
        try:
            names = sorted(os.listdir(d))
        except OSError as exc:
            raise FingerprintError(f'cannot list {d}: {exc.strerror}') from exc
        for name in names:
            crel = f'{rel}/{name}' if rel else name
            if not rel and name in skip:
                continue
            full = os.path.join(d, name)
            st = os.lstat(full)
            if stat.S_ISDIR(st.st_mode):
                stack.append((crel, full))
            elif stat.S_ISLNK(st.st_mode):
                out[crel] = f'l:{os.readlink(full)}'
            elif stat.S_ISREG(st.st_mode):
                h = hashlib.sha256()
                try:
                    fd = os.open(full, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
                except OSError as exc:
                    raise FingerprintError(f'cannot open {crel}: {exc.strerror}') from exc
                with os.fdopen(fd, 'rb') as f:
                    for chunk in iter(lambda: f.read(_CHUNK), b''):
                        h.update(chunk)
                out[crel] = f'f:{st.st_mode & 0o7777:o}:{h.hexdigest()}'
            else:
                raise FingerprintError(f'unsupported filesystem object at {crel}')
    return out
