"""Foreground root approval broker for one fixed M2 acceptance catalogue.

Not a service installer, scheduler or public API. No constructor creates a
listener. Root/TTY/installed-plan checks precede runtime files and systemctl.
All child workload IO goes through the ordinary separate worker and its gates.
"""
import argparse
import hashlib
import os
from pathlib import Path
import select
import signal
import socket
import stat
import struct
import subprocess
import sys
import threading
import time

from loopn.store import encode, fingerprint
from .codex import strict_json
from .contracts import BoundaryError, digest
from .supervision import ROOT, PERMIT, SOCKET, SCHEMA, STAGES, SessionPermit, SessionState, _frame, boot_digest


UNITS=('loopn-m2-worker.socket','loopn-m2-worker.service')
PLAN='/etc/loopn-m2/run-plan.json'
RELEASE='/opt/loopn/m2-release.json'


def root_read(path,limit=1024*1024):
    from .runtime import _directory, _identity
    parent=_directory(Path(path).parent)
    try:
        fd=os.open(Path(path).name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,dir_fd=parent)
        try:
            before=os.fstat(fd)
            if (not stat.S_ISREG(before.st_mode) or before.st_uid!=0 or before.st_nlink!=1
                    or before.st_mode&0o022 or not 1<=before.st_size<=limit):
                raise BoundaryError('root-approved installed artifact custody differs')
            raw=os.read(fd,limit+1)
            if len(raw)!=before.st_size or _identity(before)!=_identity(os.fstat(fd)):
                raise BoundaryError('installed artifact changed')
            return raw
        finally: os.close(fd)
    finally: os.close(parent)


def installed_release():
    """Verify every listed source/template pin; no credential directories read."""
    value=strict_json(root_read(RELEASE))
    if not isinstance(value,dict) or set(value)!={'schema','files'} or value['schema']!='loopn.installed-source.v1':
        raise BoundaryError('reviewed installed source receipt required')
    files=value['files']
    if not isinstance(files,dict) or not 40<=len(files)<=200: raise BoundaryError('complete installed source pins required')
    base=Path('/opt/loopn')
    if {p.name for p in base.iterdir()}!={'loopn','bin','ops','policy','m2-release.json'}:
        raise BoundaryError('installed release has unlisted top-level artifacts')
    actual=set()
    for directory in ('loopn','bin','ops','policy'):
        for path in (base/directory).rglob('*'):
            info=path.lstat()
            if stat.S_ISLNK(info.st_mode) or not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)):
                raise BoundaryError('installed source contains an unreviewed entry')
            if stat.S_ISREG(info.st_mode):actual.add(str(path.relative_to(base)))
    if actual!=set(files):raise BoundaryError('installed source file set differs from reviewed release')
    for name,expected in files.items():
        digest(expected)
        if not isinstance(name,str) or name.startswith('/') or '..' in Path(name).parts or not name.startswith(('loopn/','bin/','ops/','policy/')):
            raise BoundaryError('installed source pin escaped the release')
        if hashlib.sha256(root_read('/opt/loopn/'+name)).hexdigest()!=expected:
            raise BoundaryError('installed source differs from reviewed release')
    return fingerprint(value)


class ForegroundSupervisor:
    def __init__(self,permit,tty, *, socket_gid):
        self.permit,self.tty,self.socket_gid=permit,tty,socket_gid
        self.state=SessionState(permit)
        self.listener,self.stop,self.thread=None,threading.Event(),None
        self.watchers,self.lock=[],threading.Lock()
        self.error=False
        from .kernel_observation import KernelObserver
        self.observer=KernelObserver(permit)

    def terminal_live(self):
        try: return os.isatty(self.tty) and os.tcgetpgrp(self.tty)==os.getpgrp()
        except OSError: return False

    def confirm(self,stage):
        # No secret is displayed. The root terminal is the approval channel;
        # actor names, uploaded reports and browser requests cannot approve it.
        code=self.permit.identity[:12]+' '+stage
        os.write(self.tty,('\nAuthorize '+stage+' for this finite session: type '+code+'\n> ').encode())
        ready,_,_=select.select([self.tty],[],[],60)
        if not ready: raise BoundaryError('supervised approval timed out')
        raw=os.read(self.tty,128)
        if raw.decode('ascii','strict').strip()!=code or not self.terminal_live():
            raise BoundaryError('supervised checkpoint not approved')

    def start(self):
        if os.getresuid()!=(0,0,0) or not self.terminal_live(): raise BoundaryError('foreground root supervisor required')
        # Never adopt a stale endpoint/permit. After a crash the installed
        # rollback procedure reconciles owned units before removing artifacts.
        os.mkdir(ROOT,0o750)
        os.chown(ROOT,0,self.socket_gid);os.chmod(ROOT,0o750)
        raw=encode(self.permit.document).encode()
        fd=os.open(PERMIT,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o440)
        try:
            os.fchown(fd,0,self.socket_gid);os.fchmod(fd,0o440)
            if os.write(fd,raw)!=len(raw): raise BoundaryError('permit write interrupted')
            os.fsync(fd)
        finally: os.close(fd)
        self.listener=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        self.listener.bind(SOCKET); os.chown(SOCKET,0,self.socket_gid); os.chmod(SOCKET,0o660)
        self.listener.listen(8); self.listener.settimeout(.1)
        self.observer.start()
        self.thread=threading.Thread(target=self._serve,daemon=True); self.thread.start()

    def _serve(self):
        last=time.monotonic()
        try:
            while not self.stop.is_set():
                if not self.state.live(self.terminal_live()): break
                try: connection,_=self.listener.accept()
                except socket.timeout: connection=None
                if connection is not None:
                    retained=False
                    try:
                        connection.settimeout(1)
                        pid,uid,_=struct.unpack('3i',connection.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,struct.calcsize('3i')))
                        request=_frame(connection)
                        if not isinstance(request,dict): raise BoundaryError('bounded supervision object required')
                        observed=None
                        if request.get('effect')=='observations':
                            if (set(request)!={'schema','permit','nonce','role','effect','subject','challenge'}
                                    or request['schema']!=SCHEMA or uid!=self.permit.controller_uid or request['role']!='controller'
                                    or request['permit']!=self.permit.identity or request['nonce']!=self.permit.nonce
                                    or self.state.stage not in ('AUTH','REFRESH') or not self.state.live(self.terminal_live())):
                                raise BoundaryError('kernel observation request differs')
                            from .contracts import opaque_id
                            opaque_id(request['challenge'])
                            observed=self.observer.observation(request['subject']);allowed=True
                        elif request.get('effect')=='watch_loss':
                            if (set(request)!={'schema','permit','nonce','role','effect','subject','challenge'}
                                    or request['schema']!=SCHEMA or request['role']!='controller' or uid!=self.permit.controller_uid
                                    or request['permit']!=self.permit.identity or request['nonce']!=self.permit.nonce
                                    or request['subject']!='RECOVERY' or self.state.stage!='RECOVERY' or not self.state.live(self.terminal_live())):
                                raise BoundaryError('fixed recovery fault not authorized')
                            from .contracts import opaque_id
                            opaque_id(request['challenge'])
                            self.state.consume(fingerprint({'fault':'watch_loss'}))
                            with self.lock:
                                for watcher in self.watchers: watcher.close()
                                self.watchers.clear()
                            allowed=True
                        elif request.get('effect')=='device_code':
                            import re
                            if (set(request)!={'schema','permit','nonce','role','effect','subject','challenge'}
                                    or request['schema']!=SCHEMA or request['role']!='worker' or uid!=self.permit.worker_uid
                                    or request['permit']!=self.permit.identity or request['nonce']!=self.permit.nonce
                                    or self.state.stage!='ENROLL' or not self.state.live(self.terminal_live())
                                    or 'authenticate' not in self.permit.approved_actions
                                    or not isinstance(request['subject'],str) or not re.fullmatch(r'[A-Z0-9-]{6,32}',request['subject'])):
                                raise BoundaryError('device prompt is outside approved authentication')
                            from .contracts import opaque_id
                            opaque_id(request['challenge'])
                            if getattr(self,'device_displayed',False): raise BoundaryError('device prompt already displayed')
                            os.write(self.tty,('\nDedicated device login: https://auth.openai.com/codex/device\nCode: '+request['subject']+'\n').encode())
                            self.device_displayed=True;allowed=True
                        elif request.get('effect')=='checkpoint':
                            retained=False
                            if (set(request)!={'schema','permit','nonce','role','effect','subject','challenge'}
                                    or request['schema']!=SCHEMA or not self.state.live(self.terminal_live())
                                    or uid!=self.permit.controller_uid or request.get('permit')!=self.permit.identity
                                    or request.get('nonce')!=self.permit.nonce or request.get('role')!='controller'):
                                raise BoundaryError('checkpoint peer differs')
                            # The root broker thread pauses granting effects
                            # while the foreground operator confirms the next
                            # stage. The driver only requests checkpoints after
                            # all earlier owned work is drained.
                            from .contracts import opaque_id
                            opaque_id(request['challenge'])
                            stage=request.get('subject')
                            if stage not in self.state.stages or self.state.stages.index(stage)!=self.state.stages.index(self.state.stage)+1:
                                raise BoundaryError('checkpoint order differs')
                            if stage=='PUBLISH':
                                subject=next(s for s in self.permit.subjects if s.scenario=='auth')
                                observation=self.observer.observation(subject.envelope_digest)
                                if observation!={'code_mode':True,'filesystem':True,'unsafe':False}:raise BoundaryError('native authenticated kernel evidence is incomplete')
                            self.confirm(stage); self.state.advance(stage)
                            allowed=True
                        else: allowed=self.state.authorize(request,uid,terminal_live=self.terminal_live())
                        reply={'schema':SCHEMA,'challenge':request['challenge'],'decision':'ALLOW' if allowed else 'DENY'}
                        if observed is not None: reply['observation']=observed
                        _frame(connection,reply)
                        if allowed and request['effect']=='watch':
                            connection.setblocking(False)
                            with self.lock:
                                if len(self.watchers)>=8: raise BoundaryError('supervisor watch bound exceeded')
                                self.watchers.append(connection); retained=True
                    except (BoundaryError,OSError,ValueError,KeyError,TypeError): pass
                    finally:
                        if not retained: connection.close()
                if time.monotonic()-last>=.2:
                    with self.lock:
                        for watcher in tuple(self.watchers):
                            try: watcher.sendall(b'P')
                            except OSError: watcher.close(); self.watchers.remove(watcher)
                    last=time.monotonic()
                if self.state.revoked: break
        except Exception: self.error=True
        finally:
            self.stop.set()
            with self.lock:
                for watcher in self.watchers: watcher.close()
                self.watchers.clear()

    def close(self):
        self.stop.set();self.observer.close()
        if self.listener is not None: self.listener.close()
        if self.thread is not None: self.thread.join(timeout=2)
        # Keep the permit after exit. Its dead peer cannot grant any effects;
        # setup rollback reconciles exact owned units before removing it.


def systemctl(action):
    if action not in ('start','stop'): raise BoundaryError('unsupported supervised unit operation')
    if os.geteuid()!=0: raise BoundaryError('root setup authority required')
    from .installation import require_installed_units
    require_installed_units()
    result=subprocess.run(('/usr/bin/systemctl',action,*UNITS),stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,env={'PATH':'/usr/bin:/bin','LANG':'C.UTF-8'},cwd='/',timeout=15,check=False)
    if result.returncode!=0: raise BoundaryError('owned supervised unit transition unconfirmed')


def main(argv=None):
    parser=argparse.ArgumentParser(description='Finite M2 supervisor; never installs or enables production execution.')
    parser.add_argument('--reviewed-plan',required=True,help='SHA-256 of the reviewed installed run plan')
    args=parser.parse_args(argv)
    tty=broker=child=None
    unit_start_dispatched=False;cleanup_failed=False
    try:
        if os.getresuid()!=(0,0,0): raise BoundaryError('explicit root approval is required')
        tty=os.open('/dev/tty',os.O_RDWR|os.O_NOCTTY|os.O_CLOEXEC)
        if not os.isatty(tty) or os.tcgetpgrp(tty)!=os.getpgrp(): raise BoundaryError('foreground terminal required')
        digest(args.reviewed_plan)
        release=installed_release()
        raw=root_read(PLAN,2*1024*1024)
        if hashlib.sha256(raw).hexdigest()!=args.reviewed_plan: raise BoundaryError('run plan differs from reviewed digest')
        from .acceptance import decode_run_plan, catalogue_digest
        from .native_acceptance import require_preparation_ready
        require_preparation_ready()  # before permits, units, auth or native IO
        plan=decode_run_plan(raw)
        if plan['source_digest']!=release or plan['catalogue_digest']!=catalogue_digest():
            raise BoundaryError('installed catalogue/source differs')
        from .supervision import Subject
        now=time.time()
        permit=SessionPermit(os.urandom(32).hex(),boot_digest(),release,catalogue_digest(),plan['controller_uid'],plan['worker_uid'],
            os.getpid(),now,now+1800,tuple(plan['approved_actions']),tuple(Subject(**s) for s in plan['subjects']),plan['mode'])
        broker=ForegroundSupervisor(permit,tty,socket_gid=plan['socket_gid'])
        broker.confirm('PREPARE'); broker.start()
        unit_start_dispatched=True
        systemctl('start')
        # No shell, login environment, arbitrary command or owner credentials.
        child=subprocess.Popen(('/usr/bin/python3','-I','-S','/opt/loopn/bin/loopn-m2-acceptance','--run'),
            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,close_fds=True,
            user=permit.controller_uid,group=plan['controller_gid'],extra_groups=(plan['socket_gid'],),
            env={'PATH':'/usr/bin:/bin','HOME':'/var/lib/loopn-controller','LANG':'C.UTF-8'},cwd='/var/lib/loopn-controller',start_new_session=True)
        until=time.monotonic()+1800
        while child.poll() is None and not broker.stop.is_set() and time.monotonic()<until: broker.stop.wait(.2)
        return child.returncode if child.returncode in (0,3) and not broker.error else 2
    except (BoundaryError,OSError,ValueError,subprocess.TimeoutExpired):
        print('Supervised acceptance is unavailable or stopped; native admission remains closed outside a live approved session.',file=sys.stderr)
        return 2
    finally:
        if child is not None and child.poll() is None:
            child.kill()
            try: child.wait(timeout=2)
            except subprocess.TimeoutExpired: pass
        if broker is not None:broker.close()
        if unit_start_dispatched:
            stopped=False;sealed=False
            try: systemctl('stop');stopped=True
            except Exception:
                print('Owned unit stop is unconfirmed; retain private state and use the reviewed rollback procedure.',file=sys.stderr)
            try: finish_report(broker.permit,stopped);sealed=True
            except Exception:
                print('Final report sealing is unconfirmed; no session completion is asserted.',file=sys.stderr)
            if not stopped or not sealed:cleanup_failed=True
            if stopped and sealed:
                print('Sanitized report.json and summary.txt sealed for session '+broker.permit.identity[:16]+'. Native production admission remains closed.',file=sys.stderr)
        if tty is not None: os.close(tty)
        if cleanup_failed:return 2
        # Leave permit/socket after uncertain shutdown; installation rollback
        # uses exact ownership/inode receipts and never blanket-rm's /run.



def finish_report(permit,stopped):
    """Seal only sanitized driver output, adding manager stop disposition.

    This is not a new cgroup-empty receipt. Those belong to individual kernel
    job scopes. Missing/changed output is retained, never adopted as evidence.
    """
    from .runtime import _identity
    base=os.open('/',os.O_RDONLY|os.O_DIRECTORY|os.O_CLOEXEC)
    try:
        for part in ('var','lib','loopn-controller','acceptance','session-'+permit.identity[:16]):
            child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=base)
            os.close(base);base=child
            info=os.fstat(base)
            if info.st_uid not in (0,permit.controller_uid) or info.st_mode&0o022:raise BoundaryError('report directory custody differs')
        fd=os.open('report.json',os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,dir_fd=base)
        try:
            before=os.fstat(fd)
            if (not stat.S_ISREG(before.st_mode) or before.st_uid!=permit.controller_uid or before.st_nlink!=1
                    or stat.S_IMODE(before.st_mode)!=0o600 or before.st_size>65536):raise BoundaryError('final report custody differs')
            raw=os.read(fd,65537)
            if _identity(before)!=_identity(os.fstat(fd)):raise BoundaryError('final report changed')
        finally:os.close(fd)
        value=strict_json(raw)
        if (not isinstance(value,dict) or value.get('schema')!='loopn.m2-acceptance-report.v1'
                or value.get('source_digest')!=permit.source_digest or value.get('catalogue_digest')!=permit.catalogue_digest
                or value.get('simulated') is not False or value.get('native_enrollment') is not False
                or value.get('unattended_enabled') is not False or not isinstance(value.get('results'),list) or len(value['results'])>40):
            raise BoundaryError('driver report differs from supervised source')
        from .acceptance import Report
        report=Report(source_digest=permit.source_digest)
        for row in value['results']:
            if not isinstance(row,dict):raise BoundaryError('typed final result required')
            known={k:v for k,v in row.items() if k not in ('gate','status','reason')}
            report.add(row['gate'],row['status'],row['reason'],**known)
        report.add('SESSION_TEARDOWN','PASS' if stopped else 'FAIL',
            'owned_unit_stop_confirmed_by_manager' if stopped else 'owned_unit_stop_unconfirmed_private_state_retained')
        output={'report.json':(encode(report.document)+'\n').encode(),'summary.txt':(''.join(
            r['status']+' '+r['gate']+': '+r['reason']+'\n' for r in report.document['results'])+
            'Share this pair only. Reports do not enable native or unattended execution.\n').encode()}
        for name,data in output.items():
            temporary='.sealed-'+os.urandom(8).hex()
            fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600,dir_fd=base)
            try:
                os.fchown(fd,permit.controller_uid,permit.controller_uid)
                if os.write(fd,data)!=len(data):raise BoundaryError('final report write interrupted')
                os.fsync(fd)
            finally:os.close(fd)
            os.replace(temporary,name,src_dir_fd=base,dst_dir_fd=base)
        os.fsync(base)
    finally:os.close(base)


if __name__=='__main__': raise SystemExit(main())
