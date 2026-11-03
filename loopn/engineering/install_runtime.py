"""Approved setup only: copy three already inventoried, exactly pinned ELFs.

No CLI execution, software download, auth lookup, recursive home search or
credential copy. Standard trusted install locations only; unsupported layouts
stop for an explicit path review instead of executing a launcher.
"""
import hashlib
import os
from pathlib import Path
import pwd
import stat
import sys
import time

from .codex import strict_json
from .contracts import BoundaryError
from .installation import WORKER_UID,WORKER_HOME
from .runtime import _elf,_identity,OUTPUTS
from .supervisor import installed_release,root_read


def trusted(path,roots,owner):
    if not any(path.is_relative_to(r) for r in roots):raise BoundaryError('runtime candidate outside approved install roots')
    target=path.resolve(strict=True)
    if not any(target.is_relative_to(r.resolve()) for r in roots):raise BoundaryError('runtime symlink escaped approved install roots')
    for part in (path,*path.parents,target,*target.parents):
        info=part.stat()
        if info.st_uid not in (0,owner) or info.st_mode&0o022:raise BoundaryError('runtime source custody differs')
    return target


def checked(path,item,owner):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC)
    try:
        before=os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_uid not in (0,owner) or before.st_nlink!=1
                or before.st_mode&0o6022 or not before.st_mode&0o111 or before.st_size!=item['size_bytes']
                or 'security.capability' in os.listxattr(fd)):raise BoundaryError('runtime source metadata differs')
        header=os.read(fd,64)
        if not _elf(header,'x86_64'):raise BoundaryError('reviewed x86_64 ELF required')
        value=hashlib.sha256(header);end=time.monotonic()+30
        while True:
            if time.monotonic()>=end:raise BoundaryError('runtime custody check timed out')
            block=os.read(fd,1024*1024)
            if not block:break
            value.update(block)
        if value.hexdigest()!=item['sha256'] or _identity(before)!=_identity(os.fstat(fd)):
            raise BoundaryError('runtime bytes differ from existing reviewed evidence')
        os.lseek(fd,0,0);return fd,before
    except BaseException:os.close(fd);raise


def companion_candidates(cli):
    # Preserve the already observed r12 parent-resource layout. No PATH,
    # package-tree search, new trust root or system-bwrap fallback is added.
    return (('bwrap',(cli.parent/'codex-resources/bwrap',cli.parent.parent/'codex-resources/bwrap',cli.parent/'bwrap')),
        ('code_mode_host',(cli.parent/'codex-resources/codex-code-mode-host',cli.parent/'codex-code-mode-host')))


def discover_runtime(task_owner_home,owner,pins):
    roots=(Path('/usr/bin'),Path('/usr/local/bin'),task_owner_home/'.local/bin',task_owner_home/'.codex/packages/standalone')
    items={item['role']:item for item in pins['artifacts']}
    for launcher in (Path('/usr/bin/codex'),Path('/usr/local/bin/codex'),task_owner_home/'.local/bin/codex',task_owner_home/'.codex/packages/standalone/codex'):
        try:
            cli=trusted(launcher,roots,owner)
            if cli.name!='codex':continue
            fd,_=checked(cli,items['codex'],owner);os.close(fd)
            selected={'codex':cli}
            for role,candidates in companion_candidates(cli):
                for candidate in candidates:
                    try:
                        candidate=trusted(candidate,roots,owner)
                        fd,_=checked(candidate,items[role],owner);os.close(fd);selected[role]=candidate;break
                    except (BoundaryError,OSError):continue
            if len(selected)==3:return selected
        except (BoundaryError,OSError):continue
    raise BoundaryError('existing trusted runtime layout requires explicit path review')


def main():
    opened=[];created=[]
    try:
        if os.getresuid()!=(0,0,0):raise BoundaryError('explicit root setup approval required')
        tty=os.open('/dev/tty',os.O_RDONLY|os.O_NOCTTY|os.O_CLOEXEC)
        try:
            if not os.isatty(tty) or os.tcgetpgrp(tty)!=os.getpgrp():raise BoundaryError('foreground setup terminal required')
        finally:os.close(tty)
        installed_release()
        uid=int(os.environ.get('SUDO_UID','0'))
        if uid<=0 or uid==WORKER_UID:raise BoundaryError('reviewed owner install identity required')
        task_owner_home=Path(pwd.getpwuid(uid).pw_dir)
        pins=strict_json(root_read('/opt/loopn/policy/runtime/codex-0.163.0-linux-x86_64.pins.json',4096))
        items={item['role']:item for item in pins['artifacts']}
        sources=discover_runtime(task_owner_home,uid,pins)
        # Check all sources before creating destinations. Never overwrite a
        # previous bundle or adopt an interrupted copy as successful staging.
        for role,path in sources.items():opened.append((role,*checked(path,items[role],uid)))
        root=Path(WORKER_HOME+'/runtime')
        for directory in (root,root/'codex-resources'):
            info=directory.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid!=WORKER_UID or stat.S_IMODE(info.st_mode)!=0o700:
                raise BoundaryError('dedicated runtime destination custody differs')
        if set(os.listdir(root))!={'codex-resources'} or os.listdir(root/'codex-resources'):
            raise BoundaryError('runtime destination is not a fresh private bundle')
        for role,fd,before in opened:
            target=root/OUTPUTS[role];out=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
            pin=os.fstat(out);created.append((target,pin.st_dev,pin.st_ino));value=hashlib.sha256();count=0;end=time.monotonic()+30
            try:
                while True:
                    if time.monotonic()>=end:raise BoundaryError('runtime copy timed out')
                    block=os.read(fd,1024*1024)
                    if not block:break
                    count+=len(block);value.update(block)
                    if count>items[role]['size_bytes']:raise BoundaryError('runtime source changed')
                    view=memoryview(block)
                    while view:
                        n=os.write(out,view)
                        if n<=0:raise BoundaryError('runtime copy interrupted')
                        view=view[n:]
                if count!=before.st_size or value.hexdigest()!=items[role]['sha256'] or _identity(before)!=_identity(os.fstat(fd)):
                    raise BoundaryError('runtime source changed during copy')
                os.fchown(out,WORKER_UID,WORKER_UID);os.fchmod(out,0o500);os.fsync(out)
            finally:os.close(out)
        print('Three reviewed runtime components staged. No CLI, authentication or model was started.');return 0
    except (BoundaryError,OSError,ValueError,KeyError,TypeError):
        for path,dev,ino in created:
            try:
                info=path.lstat()
                if (info.st_dev,info.st_ino)==(dev,ino) and stat.S_ISREG(info.st_mode):path.unlink()
            except OSError:pass
        print('Runtime staging unavailable; no CLI or authentication was started. Uncertain staging requires review.',file=sys.stderr);return 2
    finally:
        for role,fd,before in opened:os.close(fd)


if __name__=='__main__':raise SystemExit(main())
