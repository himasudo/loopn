"""Root supervisor's bounded, read-only observer of one approved auth scope.

No process signalling, ptrace, namespace entry, mount, credential content,
network call or repository code execution. Raw proc metadata is transient and
never returned. A missed/unstable process is unknown, not passing evidence.
"""
import errno
import os
from pathlib import Path
import stat
import threading
import time

from .contracts import BoundaryError


PROC_LIMIT=32768
MAX_SEEN=4096
MAX_AUTH_IDENTITIES=16
ROOT='/sys/fs/cgroup/system.slice/loopn-m2-worker.service/jobs'
RUNTIME='/var/lib/loopn-worker/runtime'
AUTH='/var/lib/loopn-worker/auth/auth.json'
FORBIDDEN=('/client/auth.json','/var/lib/loopn-controller/credentials/github.token')


def isolation_verdict(snapshot,reference):
    """Pure evidence rule; never native authority and never a fake PASS API."""
    required={'uid','caps_zero','nnp','namespaces','private_mounts','loopback_only','credential_fd_denied','socket_fd_denied'}
    if not isinstance(snapshot,dict) or set(snapshot)!=required or reference is None: return False
    ns=snapshot['namespaces']
    return (snapshot['uid']==reference['uid'] and snapshot['caps_zero'] is True and snapshot['nnp'] is True
        and isinstance(ns,tuple) and len(ns)==3 and all(type(x) is int and x>0 for x in ns)
        and all(a!=b for a,b in zip(ns,reference['namespaces']))
        and all(snapshot[k] is True for k in ('private_mounts','loopback_only','credential_fd_denied','socket_fd_denied')))


def _read(parent,name,limit=PROC_LIMIT):
    fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC|os.O_NONBLOCK,dir_fd=parent)
    try:
        raw=os.read(fd,limit+1)
        if len(raw)>limit: raise BoundaryError('bounded kernel metadata exceeded')
        return raw
    finally: os.close(fd)


def _start(raw):
    # comm may contain ')' or spaces. Field 22 follows the final ') '.
    try: return int(raw.rsplit(b') ',1)[1].split()[19])
    except (IndexError,ValueError): raise BoundaryError('kernel process birth identity unavailable') from None


def _missing(parent,name):
    try: info=os.stat(name,dir_fd=parent,follow_symlinks=True)
    except OSError as error:
        if error.errno in (errno.ENOENT,errno.ENOTDIR): return True
        raise
    return False


class KernelObserver:
    """No IO until start() in the root-owned foreground supervisor."""
    def __init__(self,permit):
        self.permit=permit;self.stop=threading.Event();self.thread=None
        self.lock=threading.Lock();self.values={};self.auth_inodes=set()
        self.subject=next((s for s in permit.subjects if s.scenario=='auth'),None)
        self.reference=None;self.pending={};self.seen=set();self.exe_pins={};self.scope_pin=None
        self.values={'code_mode':False,'filesystem':False,'unsafe':False}

    def start(self):
        if os.getresuid()!=(0,0,0) or self.subject is None: raise BoundaryError('root finite observer subject required')
        self.thread=threading.Thread(target=self._run,daemon=True);self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread is not None: self.thread.join(timeout=2)

    def observation(self,subject):
        if self.subject is None or subject!=self.subject.envelope_digest: raise BoundaryError('kernel observation subject differs')
        with self.lock: return dict(self.values)

    def _run(self):
        while not self.stop.is_set():
            try: self.scan()
            except (BoundaryError,OSError,ValueError,KeyError,IndexError): pass  # absence/error is never PASS
            self.stop.wait(.01)

    def _scope(self):
        path=ROOT+'/loopn-'+self.subject.attempt_id
        fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
        try:
            from .cgroups import _cgfs
            _cgfs(fd);info=os.fstat(fd)
            pin=(info.st_dev,info.st_ino)
            if info.st_uid!=self.permit.worker_uid: raise BoundaryError('observed scope owner differs')
            if self.scope_pin is None:self.scope_pin=pin
            if pin!=self.scope_pin: raise BoundaryError('observed scope was replaced')
            return fd
        except BaseException: os.close(fd);raise

    def scan(self):
        if self.subject is None or time.time()>=self.permit.expires: return
        # File identity only. Never open or hash auth content.
        try:
            info=os.stat(AUTH,follow_symlinks=False)
            if stat.S_ISREG(info.st_mode) and info.st_uid==self.permit.worker_uid:
                if len(self.auth_inodes)>=MAX_AUTH_IDENTITIES and (info.st_dev,info.st_ino) not in self.auth_inodes:
                    with self.lock:self.values['unsafe']=True
                    return
                self.auth_inodes.add((info.st_dev,info.st_ino))
        except FileNotFoundError: pass
        if not self.exe_pins:
            for role,name in (('filesystem','codex'),('code_mode','codex-code-mode-host')):
                info=os.stat(RUNTIME+'/'+name,follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode) or info.st_uid not in (0,self.permit.worker_uid): return
                self.exe_pins[(info.st_dev,info.st_ino)]=role
        scope=self._scope()
        try:
            # Bounded aggregate walk, never /proc-wide discovery or a caller path.
            pending=[(scope,0)];opened=[];pids=set();count=0
            try:
                while pending:
                    fd,depth=pending.pop();count+=1
                    if count>33 or depth>8: raise BoundaryError('owned observer scope exceeded bounds')
                    for raw in _read(fd,'cgroup.procs',8192).split():
                        pid=int(raw)
                        if pid<=0 or len(pids)>=512: raise BoundaryError('owned observer process bound exceeded')
                        pids.add(pid)
                    for name in os.listdir(fd):
                        info=os.stat(name,dir_fd=fd,follow_symlinks=False)
                        if stat.S_ISDIR(info.st_mode):
                            child=os.open(name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=fd)
                            opened.append(child);pending.append((child,depth+1))
                for pid in sorted(pids):
                    try: self._process(pid)
                    except (BoundaryError,OSError,ValueError,KeyError,IndexError): continue
            finally:
                for child in opened: os.close(child)
        finally: os.close(scope)

    def _process(self,pid):
        fd=os.open('/proc/'+str(pid),os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
        try:
            birth=_start(_read(fd,'stat',4096));key=(pid,birth)
            if key in self.seen:return
            if len(self.seen)>=MAX_SEEN:
                with self.lock:self.values['unsafe']=True
                return
            group=_read(fd,'cgroup',4096)
            prefix=b'0::'+(ROOT+'/loopn-'+self.subject.attempt_id).removeprefix('/sys/fs/cgroup').encode()
            if not any(line==prefix or line.startswith(prefix+b'/') for line in group.splitlines()): return
            argv=_read(fd,'cmdline',8192).split(b'\0')
            namespace=tuple(os.stat('ns/'+name,dir_fd=fd).st_ino for name in ('mnt','net','pid'))
            status={line.split(b':',1)[0]:line.split(b':',1)[1].strip() for line in _read(fd,'status').splitlines() if b':' in line}
            uid=tuple(int(x) for x in status[b'Uid'].split())
            if uid==(self.permit.worker_uid,)*4 and argv[:4]==[b'/usr/bin/python3',b'-I',b'-S',b'/policy/client_init.py']:
                root=os.open('root',os.O_RDONLY|os.O_DIRECTORY|os.O_CLOEXEC,dir_fd=fd)
                try:
                    # Positive reference requires the mounted dedicated auth
                    # file; absence in a broken client is not denial proof.
                    auth=os.stat('client/auth.json',dir_fd=root)
                    if (auth.st_dev,auth.st_ino) not in self.auth_inodes:return
                finally:os.close(root)
                if _start(_read(fd,'stat',4096))!=birth:return
                self.reference={'uid':self.permit.worker_uid,'namespaces':namespace};self.seen.add(key)
                for candidate,snapshot in tuple(self.pending.items()):self._record(candidate,snapshot)
                self.pending.clear();return
            exe=os.stat('exe',dir_fd=fd);role=self.exe_pins.get((exe.st_dev,exe.st_ino))
            if role=='filesystem' and b'--codex-run-as-fs-helper' not in argv:return
            if role=='code_mode' and argv[:3]!=[b'/host',b'--listen',b'grpc+stdio://']:return
            if role is None:return
            if uid!=(self.permit.worker_uid,)*4:
                if _start(_read(fd,'stat',4096))==birth and _read(fd,'cgroup',4096)==group:
                    with self.lock:self.values['unsafe']=True
                return
            root=os.open('root',os.O_RDONLY|os.O_DIRECTORY|os.O_CLOEXEC,dir_fd=fd)
            try:
                private=all(_missing(root,p.lstrip('/')) for p in (*FORBIDDEN,'/bridge/'+self.subject.attempt_id+'.sock'))
                net=_read(fd,'net/dev',8192).splitlines()[2:]
                interfaces=[line.split(b':',1)[0].strip() for line in net if b':' in line]
                loopback=interfaces==[b'lo']
                inherited=os.open('fd',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=fd)
                try:
                    names=os.listdir(inherited)
                    if len(names)>1024:return
                    credential_denied=True;socket_denied=True
                    for name in names:
                        if not name.isdigit():return
                        info=os.stat(name,dir_fd=inherited)
                        if stat.S_ISREG(info.st_mode) and (info.st_dev,info.st_ino) in self.auth_inodes: credential_denied=False
                        # Filesystem fs/open may use its reviewed SCM_RIGHTS
                        # control channel. Code Mode's only host channel is
                        # stdio; extra sockets are not accepted as proof.
                        if role=='code_mode' and int(name)>2 and stat.S_ISSOCK(info.st_mode):socket_denied=False
                finally:os.close(inherited)
            finally:os.close(root)
            snapshot={'uid':self.permit.worker_uid,'caps_zero':all(int(status[k],16)==0 for k in (b'CapEff',b'CapPrm',b'CapAmb')),
                'nnp':status[b'NoNewPrivs']==b'1','namespaces':namespace,'private_mounts':private,'loopback_only':loopback,
                'credential_fd_denied':credential_denied,'socket_fd_denied':socket_denied}
            if _start(_read(fd,'stat',4096))!=birth or _read(fd,'cgroup',4096)!=group:return
            self.seen.add(key)
            if self.reference is None:
                if len(self.pending)<512:self.pending[(role,key)]=snapshot
            else:self._record((role,key),snapshot)
        finally:os.close(fd)

    def _record(self,key,snapshot):
        role,_=key
        with self.lock:
            if isolation_verdict(snapshot,self.reference):self.values[role]=True
            else:self.values['unsafe']=True
