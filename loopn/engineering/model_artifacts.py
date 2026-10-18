"""Hash only the fixed reviewed model-boundary source artifacts, never auth."""
import hashlib
import os
from pathlib import Path
import stat
import time

from loopn.store import fingerprint
from .contracts import BoundaryError
from .runtime import _directory, _identity


ARTIFACTS = ('relay.py', 'relay_io.py', 'relay_runtime.py', 'client_boundary.py', 'client_init.py',
             'agent.py', 'agent_process.py', 'agent_store.py', 'relay_entry.py', 'model_artifacts.py',
             'native_policy.py', 'worker_process.py', 'cgroups.py', 'agent_rpc.py', 'agent_controller.py',
             'worker.py', 'worker_daemon.py', 'podman.py', 'runtime.py', 'contracts.py', 'codex.py',
             'profile.py', 'handoff.py', 'supervision.py', 'supervisor.py', 'acceptance.py', 'installation.py', 'native_acceptance.py', 'credential.py', 'kernel_observation.py', 'code_mode_init.py', 'prepare_acceptance.py', 'install_runtime.py')


def read_artifact(parent, name, limit, deadline, *, mode=None):
    """Bounded no-follow read with an explicit mode for staged policy files."""
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=parent)
    try:
        before = os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_uid not in (0, os.getuid()) or before.st_nlink != 1
                or before.st_mode & 0o6022 or not 0 < before.st_size <= limit
                or mode is not None and stat.S_IMODE(before.st_mode) != mode):
            raise BoundaryError('trusted client artifact custody differs')
        chunks, size = [], 0
        while True:
            if time.monotonic() >= deadline: raise BoundaryError('trusted artifact read expired')
            block = os.read(fd, min(65536, limit + 1 - size))
            if not block: break
            size += len(block); chunks.append(block)
            if size > limit: raise BoundaryError('trusted artifact exceeds bound')
        if size != before.st_size or _identity(before) != _identity(os.fstat(fd)):
            raise BoundaryError('trusted artifact changed while reading')
        return b''.join(chunks)
    finally: os.close(fd)


def observe(root):
    fd = _directory(root)
    values, deadline = {}, time.monotonic() + 10
    try:
        for name in ARTIFACTS:
            child = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=fd)
            try:
                before = os.fstat(child)
                if (not stat.S_ISREG(before.st_mode) or before.st_uid not in (0, os.getuid()) or before.st_nlink != 1
                        or before.st_mode & 0o6022 or not 0 < before.st_size <= 1024 * 1024):
                    raise BoundaryError('model-boundary source custody differs')
                result, size = hashlib.sha256(), 0
                while True:
                    if time.monotonic() >= deadline: raise BoundaryError('model-boundary source hash deadline exceeded')
                    block = os.read(child, min(65536, 1024 * 1024 + 1 - size))
                    if not block: break
                    size += len(block); result.update(block)
                    if size > 1024 * 1024: raise BoundaryError('model-boundary source exceeds bound')
                if size != before.st_size or _identity(before) != _identity(os.fstat(child)):
                    raise BoundaryError('model-boundary source changed')
                values[name] = (result.hexdigest(), size)
            finally: os.close(child)
        return fingerprint({'schema': 'loopn.model-artifacts.v1', 'files': values})
    finally: os.close(fd)
