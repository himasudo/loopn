"""Exclusive, fail-closed SQLite implementation of the Store protocol.

The fake-attempt API exists exclusively for exercising persistence and recovery
semantics. This module is not an authenticated public server.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import sqlite3
import stat
import tempfile
import time

from ..domain import encode
from ..migrations import (BASELINE_SCHEMA, VERDICT_KEY, MigrationError, ensure_verdict_schema,
                          migrate)
from .base import BusyController, Conflict
from .leases import LEASE_TABLES, LIFECYCLE_TABLES, LeaseMixin

SCHEMA = BASELINE_SCHEMA  # frozen v1 baseline; see loopn.migrations


class SQLiteStore(LeaseMixin):
    """Exclusive, fail-closed SQLite implementation of Store.

    Owns the flock, file-permission checks, schema, integrity checks,
    transactions, the event journal, reads and verified backups.
    """
    def __init__(self, path, *, clock=time.time, migrations=None):
        self.path = Path(path).expanduser().absolute()
        self.clock = clock
        self.db = None
        self.lock_fd = None
        self.generation = 0
        if self.path.is_symlink():
            raise Conflict("database path must not be symlink")
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock_path = self.path.with_name(self.path.name + ".lock")
        self.lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
        try:
            info = os.fstat(self.lock_fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise Conflict("unsafe lock file")
            try:
                fcntl.flock(self.lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise BusyController("controller already running") from exc
            # Refuse pre-existing database files that are readable/writable
            # by other users, foreign-owned, or not regular files.
            try:
                db_info = os.stat(self.path, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                if (not stat.S_ISREG(db_info.st_mode)
                        or db_info.st_uid != os.getuid()
                        or db_info.st_mode & 0o077):
                    raise Conflict("unsafe database permissions or file type")
            # New files must not be group/world readable.
            old_umask = os.umask(0o077)
            try:
                self.db = sqlite3.connect(self.path, isolation_level=None, timeout=5)
            finally:
                os.umask(old_umask)
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA busy_timeout=5000")
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=FULL")
            try:
                migrate(self.db, migrations=migrations)
            except MigrationError as exc:
                raise Conflict(str(exc)) from exc
            if self.db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise Conflict("database integrity check failed")
            if self.db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise Conflict("database foreign key check failed")
            columns = {row[1] for row in self.db.execute("PRAGMA table_info(phases)")}
            if "authorized_until" not in columns:
                raise Conflict("incompatible local schema: migration required")
        except BaseException:
            self.close()
            raise

    def begin_generation(self, cursor):
        """Advance the fencing generation inside the caller's transaction."""
        cursor.execute("INSERT OR IGNORE INTO settings VALUES ('generation','0')")
        cursor.execute("UPDATE settings SET v=CAST(v AS INTEGER)+1 WHERE k='generation'")
        self.generation = int(cursor.execute("SELECT v FROM settings WHERE k='generation'").fetchone()[0])
        return self.generation

    def activate_verdicts(self):
        """Explicitly create or revalidate the versioned verdict extension (fail closed, no repair)."""
        if self.db is None:
            raise Conflict("closed controller")
        try:
            ensure_verdict_schema(self.db)
        except MigrationError as exc:
            raise Conflict(str(exc)) from exc

    def verdicts_active(self):
        if self.db is None:
            raise Conflict("closed controller")
        return self.db.execute("SELECT 1 FROM settings WHERE k=?", (VERDICT_KEY,)).fetchone() is not None

    def close(self):
        if self.db is not None:
            self.db.close()
            self.db = None
        if self.lock_fd is not None:
            os.close(self.lock_fd)
            self.lock_fd = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    @contextmanager
    def tx(self):
        if self.db is None:
            raise Conflict("closed controller")
        cursor = self.db.cursor()
        cursor.execute("BEGIN IMMEDIATE")
        try:
            yield cursor
            cursor.execute("COMMIT")
        except BaseException:
            cursor.execute("ROLLBACK")
            raise
        finally:
            cursor.close()

    def event(self, cursor, entity, ident, action, details):
        cursor.execute("INSERT INTO events(at,entity,entity_id,action,detail) VALUES(?,?,?,?,?)",
                       (self.clock(), entity, ident, action, encode(details)))

    def read(self, table):
        if table not in ("projects", "phases", "tasks", "approvals", "attempts", "operations", "outbox", "events") + LEASE_TABLES + LIFECYCLE_TABLES:
            raise ValueError("unsupported table")
        return [dict(row) for row in self.db.execute("SELECT * FROM " + table)]

    def backup(self, destination):
        """Publish a verified, consistent UNENCRYPTED SQLite snapshot atomically.

        No final-path file appears until backup, integrity check and file sync
        succeed. A crash may leave a hidden .partial fixture, not a complete
        snapshot. The operator must use an encrypted storage destination.
        """
        dest = Path(destination).expanduser().absolute()
        if dest == self.path or dest.exists() or dest.is_symlink():
            raise Conflict("backup destination exists or is source")
        # Exclusive temp file on the destination filesystem. Hard-link publish
        # below refuses to overwrite a destination created concurrently.
        fd, partial = tempfile.mkstemp(prefix="." + dest.name + ".",
                                      suffix=".partial", dir=dest.parent)
        published = False
        try:
            os.fchmod(fd, 0o600)
            os.close(fd)
            fd = -1
            target = sqlite3.connect(partial)
            try:
                self.db.backup(target)
                if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise Conflict("invalid backup snapshot")
                if target.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise Conflict("invalid backup relationships")
            finally:
                target.close()
            fd = os.open(partial, os.O_RDONLY | os.O_NOFOLLOW)
            os.fsync(fd)
            os.close(fd)
            fd = -1
            os.link(partial, dest, follow_symlinks=False)
            published = True
            os.unlink(partial)
            dir_fd = os.open(dest.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except BaseException:
            if published:
                os.unlink(dest)
            raise
        finally:
            if fd != -1:
                os.close(fd)
            try:
                os.unlink(partial)
            except FileNotFoundError:
                pass
