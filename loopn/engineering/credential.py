"""Explicit controller-only credential supplier. No ambient auth or logging."""
import os
from pathlib import Path
import stat

from .contracts import BoundaryError, require_native_execution
from .runtime import _directory, _identity


TOKEN='/var/lib/loopn-controller/credentials/github.token'


class ControllerToken:
    def __init__(self,controller_uid): self.uid=controller_uid
    def __call__(self):
        require_native_execution('github_read')  # before any credential access
        if os.getresuid()!=(self.uid,)*3: raise BoundaryError('controller credential identity differs')
        parent=_directory(Path(TOKEN).parent,private=True)
        try:
            fd=os.open(Path(TOKEN).name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,dir_fd=parent)
            try:
                before=os.fstat(fd)
                if (not stat.S_ISREG(before.st_mode) or before.st_uid!=self.uid or before.st_nlink!=1
                        or before.st_mode&0o077 or not 1<=before.st_size<=10000): raise BoundaryError('private publisher credential custody differs')
                raw=os.read(fd,10001)
                if len(raw)!=before.st_size or _identity(before)!=_identity(os.fstat(fd)): raise BoundaryError('publisher credential changed')
                token=raw.rstrip(b'\n').decode('ascii','strict')
                if not token or any(not 33<=ord(c)<=126 for c in token): raise BoundaryError('publisher credential format unavailable')
                return token
            finally: os.close(fd)
        except (OSError,ValueError): raise BoundaryError('publisher credential unavailable') from None
        finally: os.close(parent)
