"""Finite, local supervised admission. No import/constructor enables native IO.

Only an explicit acceptance entry point may bind the root-owned, boot-bound
session and authenticate its live foreground supervisor. Production scheduling
has no admission path. Reports, environment variables and actor strings are
never authority. The root supervisor is part of the trusted installation.
"""
from dataclasses import dataclass
import hashlib
import math
import os
from pathlib import Path
import secrets
import socket
import stat
import struct
import threading
import time

from loopn.store import encode, fingerprint
from .codex import strict_json
from .contracts import BoundaryError, digest, opaque_id


ROOT = '/run/loopn-m2-supervision'
PERMIT = ROOT + '/permit.json'
SOCKET = ROOT + '/control.sock'
SCHEMA = 'loopn.supervised-session.v1'
EFFECTS = frozenset(('control', 'watch', 'agent', 'job_launch', 'cleanup', 'github_read', 'github_write', 'authenticate'))
STAGES = ('PREPARE', 'ISOLATION', 'RECOVERY', 'ENROLL', 'AUTH', 'REFRESH', 'PUBLISH', 'CLOSE')
_CURRENT = None
_LOCK = threading.Lock()


def boot_digest():
    with open('/proc/sys/kernel/random/boot_id','rb') as stream: raw = stream.read(65)
    import re
    if not re.fullmatch(rb'[0-9a-f-]{36}\n?',raw): raise BoundaryError('kernel boot identity unavailable')
    return hashlib.sha256(raw.strip()).hexdigest()


@dataclass(frozen=True)
class Subject:
    scenario: str
    envelope_digest: str
    profile_digest: str
    attempt_id: str
    task_id: str
    base_sha: str
    source_tree: str
    prompt_digest: str
    runtime_seconds: int

    def __post_init__(self):
        from .contracts import object_id
        if self.scenario not in ('isolation','recovery','enroll','auth','publish'): raise BoundaryError('fixed supervised scenario required')
        for value in (self.envelope_digest,self.profile_digest,self.prompt_digest): digest(value)
        opaque_id(self.attempt_id); opaque_id(self.task_id); object_id(self.base_sha); object_id(self.source_tree)
        if type(self.runtime_seconds) is not int or not 1 <= self.runtime_seconds <= 300:
            raise BoundaryError('supervised attempt exceeds its fixed budget')


@dataclass(frozen=True)
class SessionPermit:
    nonce: str
    boot: str
    source_digest: str
    catalogue_digest: str
    controller_uid: int
    worker_uid: int
    supervisor_pid: int
    created: float
    expires: float
    approved_actions: tuple[str, ...]
    subjects: tuple[Subject, ...]
    mode: str = 'initial'

    def __post_init__(self):
        for value in (self.nonce,self.boot,self.source_digest,self.catalogue_digest): digest(value)
        if (any(type(x) is not int or not 1 <= x < 2**31 for x in (self.controller_uid,self.worker_uid,self.supervisor_pid))
                or self.controller_uid == self.worker_uid
                or any(type(x) not in (int,float) or not math.isfinite(x) for x in (self.created,self.expires))
                or not 0 < self.expires-self.created <= 1800
                or not isinstance(self.approved_actions,tuple) or len(set(self.approved_actions)) != len(self.approved_actions)
                or set(self.approved_actions)-{'native','authenticate','github_read','github_write'}
                or self.mode not in ('initial','retained_auth') or 'native' not in self.approved_actions or not isinstance(self.subjects,tuple)
                or not 1 <= len(self.subjects) <= 5 or any(type(s) is not Subject for s in self.subjects)
                or len({s.scenario for s in self.subjects}) != len(self.subjects)
                or len({s.attempt_id for s in self.subjects}) != len(self.subjects)):
            raise BoundaryError('finite supervised-only session contract required')

    @property
    def document(self):
        return {'schema':SCHEMA,**self.__dict__,'subjects':[s.__dict__ for s in self.subjects]}
    @property
    def identity(self): return fingerprint(self.document)

    @classmethod
    def decode(cls,raw):
        if not isinstance(raw,bytes) or not 1 <= len(raw) <= 32768: raise BoundaryError('bounded supervised permit required')
        value = strict_json(raw)
        fields = set(cls.__dataclass_fields__) | {'schema'}
        if not isinstance(value,dict) or set(value) != fields or value.pop('schema') != SCHEMA:
            raise BoundaryError('exact supervised permit schema required')
        try:
            value['subjects'] = tuple(Subject(**s) for s in value['subjects'])
            value['approved_actions'] = tuple(value['approved_actions'])
            return cls(**value)
        except (TypeError,KeyError,AttributeError): raise BoundaryError('invalid supervised permit') from None


def _frame(connection,value=None):
    """A small bounded frame; never carries credentials, commands or paths."""
    if value is not None:
        data=encode(value).encode()
        if not 1 <= len(data) <= 32768: raise BoundaryError('supervision frame exceeds bounds')
        connection.sendall(struct.pack('!I',len(data))+data); return
    deadline=time.monotonic()+(connection.gettimeout() or 1)
    def read(count):
        output=bytearray()
        while len(output)<count:
            remaining=deadline-time.monotonic()
            if remaining<=0: raise BoundaryError('supervision frame deadline expired')
            connection.settimeout(remaining)
            data=connection.recv(count-len(output))
            if not data: raise BoundaryError('supervisor connection ended')
            output.extend(data)
        return bytes(output)
    size=struct.unpack('!I',read(4))[0]
    if not 1 <= size <= 32768: raise BoundaryError('supervision frame exceeds bounds')
    return strict_json(read(size))


def _root_directory():
    fd=os.open('/',os.O_RDONLY|os.O_DIRECTORY|os.O_CLOEXEC)
    try:
        for part in Path(ROOT).parts[1:]:
            child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=fd)
            os.close(fd); fd=child
            info=os.fstat(fd)
            if info.st_uid != 0 or info.st_mode & 0o022: raise BoundaryError('supervisor custody is not root-owned')
        return fd
    except BaseException: os.close(fd); raise


class KernelAdmission:
    """Created only after real root custody and live peer checks, not a DTO."""
    def __init__(self,*args,**kwargs): raise BoundaryError('use explicit supervised bootstrap')

    def check(self,effect='control', *, plan=None, envelope=None):
        if effect not in EFFECTS or os.getresuid() != (self.uid,)*3:
            raise BoundaryError('supervised role/effect changed')
        if time.monotonic() < self.monotonic or boot_digest() != self.permit.boot:
            raise BoundaryError('supervised boot/clock authority changed')
        subject=None
        if plan is not None:
            envelope=plan.envelope
        if envelope is not None:
            subject=next((s for s in self.permit.subjects if s.envelope_digest==envelope.identity),None)
            if subject is None or envelope.policy_digest != subject.profile_digest or envelope.attempt_id != subject.attempt_id:
                raise BoundaryError('native subject is outside the supervised catalogue')
            if (effect=='agent' or effect=='job_launch' and hasattr(plan,'base_tree')) and (plan is None or plan.base_tree != subject.source_tree or plan.prompt_digest != subject.prompt_digest):
                raise BoundaryError('native source/prompt differs from its supervised subject')
            if effect=='job_launch' and subject.scenario in ('isolation','recovery') and getattr(plan,'tree_sha',None)!=subject.source_tree:
                raise BoundaryError('fixed native control source changed')
            if envelope.runtime_seconds > subject.runtime_seconds: raise BoundaryError('native subject lifetime widened')
        if effect in ('agent','job_launch','github_write') and subject is None:
            raise BoundaryError('supervised effect needs its exact frozen subject')
        if effect in ('authenticate','github_read','github_write') and effect not in self.permit.approved_actions:
            raise BoundaryError('this sensitive action is not approved')
        # There is no cached positive grant. Every effect reauthenticates the
        # live root supervisor and current stage. A dead supervisor fails shut.
        self.exchange(effect,None if subject is None else subject.envelope_digest)

    def exchange(self,effect,subject=None, *, watch=False,observe=False):
        challenge=secrets.token_hex(16)
        connection=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        try:
            connection.settimeout(60 if effect=='checkpoint' else 1)
            connection.connect(SOCKET)
            pid,uid,_=struct.unpack('3i',connection.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,struct.calcsize('3i')))
            if uid != 0 or pid != self.permit.supervisor_pid: raise BoundaryError('supervisor peer differs')
            _frame(connection,{'schema':SCHEMA,'permit':self.permit.identity,'nonce':self.permit.nonce,
                'role':self.role,'effect':effect,'subject':subject,'challenge':challenge})
            response=_frame(connection)
            observed=response.pop('observation',None) if isinstance(response,dict) and observe else None
            if response != {'schema':SCHEMA,'challenge':challenge,'decision':'ALLOW'}:
                raise BoundaryError('supervised effect is not currently authorized')
            if observe:
                if (not isinstance(observed,dict) or set(observed)!={'code_mode','filesystem','unsafe'} or any(type(x) is not bool for x in observed.values())):raise BoundaryError('kernel observation receipt differs')
                return observed
            if watch: return connection.detach()
        finally: connection.close()


def bind_supervised(role):
    """Explicit service/harness entry only; never called by a scheduler/import."""
    global _CURRENT
    if role not in ('controller','worker') or _CURRENT is not None or os.geteuid()==0:
        raise BoundaryError('one non-root supervised role binding required')
    parent=_root_directory()
    try:
        fd=os.open('permit.json',os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,dir_fd=parent)
        try:
            before=os.fstat(fd)
            if (not stat.S_ISREG(before.st_mode) or before.st_uid != 0 or before.st_nlink != 1
                    or before.st_mode & 0o022 or not 1 <= before.st_size <= 32768):
                raise BoundaryError('unsafe root-owned supervisor permit')
            raw=os.read(fd,32769); after=os.fstat(fd)
            if (before.st_dev,before.st_ino,before.st_size,before.st_mtime_ns,before.st_ctime_ns)!=(after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns,after.st_ctime_ns):
                raise BoundaryError('supervisor permit changed while reading')
        finally: os.close(fd)
        info=os.stat('control.sock',dir_fd=parent,follow_symlinks=False)
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode)!=0o660:
            raise BoundaryError('unsafe supervisor endpoint')
        permit=SessionPermit.decode(raw)
        uid=getattr(permit,role+'_uid')
        if os.getresuid()!=(uid,)*3 or boot_digest()!=permit.boot or not permit.created<=time.time()<permit.expires:
            raise BoundaryError('supervisor identity, boot or expiry differs')
        from .supervisor import installed_release
        from .acceptance import catalogue_digest
        if installed_release()!=permit.source_digest or catalogue_digest()!=permit.catalogue_digest:
            raise BoundaryError('supervised loaded source/catalogue differs')
        result=object.__new__(KernelAdmission)
        result.role,result.uid,result.permit,result.monotonic=role,uid,permit,time.monotonic()
        result.check()
        with _LOCK:
            if _CURRENT is not None: raise BoundaryError('supervision cannot be rebound')
            _CURRENT=result
        return result
    finally: os.close(parent)


def require_current(effect='control', *, plan=None, envelope=None):
    if type(_CURRENT) is not KernelAdmission:
        raise BoundaryError('native gate closed: no kernel-authenticated supervised session')
    _CURRENT.check(effect,plan=plan,envelope=envelope)


def supervisor_watch():
    require_current()
    return _CURRENT.exchange('watch',watch=True)


def checkpoint(stage):
    require_current()
    if _CURRENT.role!='controller' or stage not in STAGES: raise BoundaryError('controller checkpoint required')
    _CURRENT.exchange('checkpoint',stage)


def supervised_phase_deadline(envelope):
    """Fresh finite publishing-stage grant, never an M1 historical approval."""
    require_current('job_launch',envelope=envelope)
    subject=next((s for s in _CURRENT.permit.subjects if s.envelope_digest==envelope.identity and s.scenario=='publish'),None)
    if _CURRENT.role!='controller' or subject is None:raise BoundaryError('exact supervised publishing phase required')
    return _CURRENT.permit.expires


def require_publication(profile, *, method=None, path=None, body=None):
    require_current()
    subject=next((s for s in _CURRENT.permit.subjects if s.scenario=='publish' and s.profile_digest==profile.identity),None)
    if _CURRENT.role!='controller' or subject is None or 'github_write' not in _CURRENT.permit.approved_actions:
        raise BoundaryError('no supervised publication subject')
    branch=profile.branch(subject.task_id)
    if body is not None:
        if ('head' in body and body['head']!=branch or 'ref' in body and body['ref']!='refs/heads/'+branch
                or 'parents' in body and body['parents']!=[subject.base_sha]
                or path is not None and '/git/refs/heads/' in path and not path.endswith('/git/refs/heads/'+branch)):
            raise BoundaryError('publication is outside the one supervised task branch')
    _CURRENT.exchange('github_write',subject.envelope_digest)


class SessionState:
    """Pure policy used by the root supervisor; cannot install native context."""
    def __init__(self,permit, *, now=time.time, monotonic=time.monotonic, boottime=None):
        if type(permit) is not SessionPermit: raise BoundaryError('typed finite supervised permit required')
        self.permit,self.now,self.clock=permit,now,monotonic
        self.boottime=boottime or (lambda:time.clock_gettime(time.CLOCK_BOOTTIME))
        self.wall,self.mono,self.boot=self.now(),self.clock(),self.boottime()
        self.stage,self.revoked,self.used='PREPARE',False,set()
        self.stages=STAGES if permit.mode=='initial' else ('PREPARE','AUTH','REFRESH','PUBLISH','CLOSE')

    def live(self,terminal_live):
        now=self.now(); elapsed=self.boottime()-self.boot; steady=self.clock()-self.mono
        if (not terminal_live or now<self.wall or now>=self.permit.expires or self.clock()<self.mono
                or abs((now-self.wall)-elapsed)>5 or elapsed-steady>1): self.revoked=True
        return not self.revoked

    def authorize(self,request,peer_uid, *, terminal_live):
        if (not isinstance(request,dict) or set(request)!={'schema','permit','nonce','role','effect','subject','challenge'}
                or request['schema']!=SCHEMA or request['permit']!=self.permit.identity or request['nonce']!=self.permit.nonce
                or request['role'] not in ('controller','worker') or peer_uid!=getattr(self.permit,request['role']+'_uid')
                or request['effect'] not in EFFECTS): return False
        try: opaque_id(request['challenge'])
        except BoundaryError: return False
        effect=request['effect']
        if not self.live(terminal_live): return False
        subject=next((s for s in self.permit.subjects if s.envelope_digest==request['subject']),None)
        if request['subject'] is not None and subject is None: return False
        if effect=='control': return True
        if effect=='watch': return request['role']=='worker'
        if effect=='cleanup': return True
        if subject is None and effect not in ('authenticate','github_read'): return False
        if effect in ('github_read','github_write','authenticate') and effect not in self.permit.approved_actions: return False
        if effect=='github_write': return request['role']=='controller' and self.stage=='PUBLISH' and subject.scenario=='publish'
        if effect=='authenticate': return request['role']=='worker' and self.stage=='ENROLL'
        if effect=='github_read': return self.stage in ('PREPARE','PUBLISH')
        permitted={'isolation':('ISOLATION',),'recovery':('RECOVERY',),'enroll':('ENROLL',),'auth':('AUTH','REFRESH'),'publish':('PUBLISH',)}
        return self.stage in permitted[subject.scenario]

    def advance(self,stage):
        if stage not in self.stages or self.stages.index(stage)!=self.stages.index(self.stage)+1 or self.revoked:
            raise BoundaryError('supervised checkpoints cannot skip, replay or resume')
        self.stage=stage

    def consume(self,key):
        digest(key)
        if key in self.used: raise BoundaryError('supervised dispatch cannot repeat')
        self.used.add(key)


_DEVICE_SENT=False
def device_code(raw):
    """Only a fixed device code may reach the local root terminal, once.

    No raw login output, URL, token or error goes to a log/report/socket.
    """
    global _DEVICE_SENT
    if _DEVICE_SENT: return
    require_current('authenticate')
    import re
    if not isinstance(raw,bytes) or len(raw)>65536: raise BoundaryError('bounded device prompt required')
    # Strip bounded ANSI colour sequences before matching the public prompt.
    clean=re.sub(rb'\x1b\[[0-9;]*m',b'',raw)
    codes=re.findall(rb'2\. Enter this one-time code[^\n]*\n[ \t]*([A-Z0-9-]{6,32})[ \t]*\n',clean)
    if len(set(codes))==1:
        _CURRENT.exchange('device_code',codes[0].decode('ascii'))
        _DEVICE_SENT=True


def inject_watch_loss():
    """One catalogue fault under the live root RECOVERY checkpoint only."""
    require_current()
    if _CURRENT.role!='controller': raise BoundaryError('controller fault injection only')
    _CURRENT.exchange('watch_loss','RECOVERY')


def kernel_observations(envelope):
    require_current()
    if _CURRENT.role!='controller':raise BoundaryError('controller observation only')
    subject=next((s for s in _CURRENT.permit.subjects if s.scenario=='auth' and s.envelope_digest==envelope.identity),None)
    if subject is None:raise BoundaryError('kernel observation subject differs')
    return _CURRENT.exchange('observations',subject.envelope_digest,observe=True)
