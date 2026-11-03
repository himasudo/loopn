"""Approved local setup's deterministic policy binder; never installs or runs agents.

Run AFTER separately approved identities/permissions/runtime/image staging.
Root enrollment is supplied by Work from actual GitHub observations. No guessed
helper hash, CI ID, secret, report or caller-provided enable flag is authority.
"""
import argparse
import hashlib
import os
from pathlib import Path
import pwd
import grp
import secrets
import subprocess
import sys
import time

from loopn.store import encode, fingerprint
from .codex import strict_json
from .contracts import BoundaryError,digest
from .podman import BackendError
from .installation import (CONTROLLER_UID,WORKER_UID,SOCKET_GID,CONTROLLER_HOME,WORKER_HOME,
    host_helper_pins,local_worker_components,build_policies,build_run_plan,prepare_dormant_controller,acceptance_envelopes,require_installed_units,require_installed_prerequisites)
from .supervisor import root_read,installed_release


ENROLLMENT='/etc/loopn-m2/enrollment.json'
PENDING='/etc/loopn-m2/pending.json'
DB=CONTROLLER_HOME+'/acceptance/controller.sqlite'
IMAGE_UNIT='loopn-m2-image-stage.service'


def image_id_matches(raw,pinned):
    # Podman 4.9.3's documented .Id is bare hex; policies use sha256:<hex>.
    # Do not substitute the manifest .Digest, shorten IDs or change the pin.
    if not isinstance(pinned,str) or not pinned.startswith('sha256:'):return False
    value=pinned[7:]
    return len(value)==64 and all(c in '0123456789abcdef' for c in value) and isinstance(raw,bytes) and raw.strip()==value.encode()


def image_unit_status():
    result=subprocess.run(('/usr/bin/systemctl','show',IMAGE_UNIT,'--property=LoadState,ActiveState,Transient,Description,User,DropInPaths','--no-pager'),
        stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
        env={'PATH':'/usr/bin:/bin','LANG':'C'},cwd='/',timeout=5,check=False)
    if len(result.stdout)>4096:raise BoundaryError('bounded image setup unit metadata required')
    rows=dict(row.split('=',1) for row in result.stdout.decode('utf-8','strict').splitlines() if '=' in row)
    if result.returncode and rows.get('LoadState')!='not-found':raise BoundaryError('image setup unit state unavailable')
    return rows


def image_stage_arguments(description):
    return ('/usr/bin/systemd-run','--unit='+IMAGE_UNIT,'--quiet','--wait','--pipe','--collect','--no-ask-password',
        '--expand-environment=no','--description='+description,'--property=Type=exec',
        '--property=User=loopn-worker','--property=Group=loopn-worker','--property=SupplementaryGroups=loopn-m2-ipc',
        '--property=WorkingDirectory='+WORKER_HOME,'--property=UMask=0077','--property=Restart=no',
        '--property=RuntimeMaxSec=220','--property=TimeoutStopSec=5','--property=KillMode=control-group',
        '--property=SendSIGKILL=yes','--property=Delegate=no','--property=TasksMax=512','--property=MemoryMax=1536M',
        '--property=CPUQuota=200%','--setenv=PATH=/usr/bin:/bin','--setenv=HOME='+WORKER_HOME,'--setenv=LANG=C.UTF-8',
        '/usr/bin/python3','-B','-I','-S','/opt/loopn/bin/loopn-m2-bind','--worker-image')


def image_child():
    """Scope A only: manager-bound lifetime for trusted rootless pull helpers."""
    if os.getresuid()!=(0,0,0):raise BoundaryError('approved root image setup authority required')
    if image_unit_status().get('LoadState')!='not-found':raise BoundaryError('existing image setup unit is not adopted')
    description='Loopn M2 Scope A image '+secrets.token_hex(16)
    try:
        result=subprocess.run(image_stage_arguments(description),stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,env={'PATH':'/usr/bin:/bin','LANG':'C'},cwd='/',close_fds=True,timeout=235,check=False)
        if result.returncode or len(result.stdout)>4096:raise BoundaryError('bounded image setup failed')
        state=image_unit_status()
        if state.get('LoadState')!='not-found' and state.get('ActiveState')!='inactive':
            raise BoundaryError('image setup manager stop is unconfirmed')
        if state.get('LoadState')!='not-found' and (state.get('Transient')!='yes' or state.get('Description')!=description
                or state.get('User')!='loopn-worker' or state.get('DropInPaths')):
            raise BoundaryError('image setup identity or overrides differ')
        return strict_json(result.stdout)
    finally:
        # Never stop a foreign/replaced unit by its name. RuntimeMaxSec is the
        # independent backstop if this caller dies before cleanup.
        state=image_unit_status()
        if state.get('LoadState')!='not-found' and state.get('ActiveState') not in ('inactive','failed'):
            if state.get('Transient')!='yes' or state.get('Description')!=description or state.get('User')!='loopn-worker' or state.get('DropInPaths'):
                raise BoundaryError('image setup ownership is unknown; retain state')
            stopped=subprocess.run(('/usr/bin/systemctl','stop',IMAGE_UNIT),stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,env={'PATH':'/usr/bin:/bin','LANG':'C'},cwd='/',timeout=12,check=False)
            if stopped.returncode:raise BoundaryError('owned image setup stop unconfirmed')
            state=image_unit_status()
            if state.get('LoadState')!='not-found' and state.get('ActiveState') not in ('inactive','failed'):
                raise BoundaryError('owned image setup still active after stop')


def private_write(path,data,uid,gid,mode, *, replace_root=False):
    """No overwrite/adoption of an unknown or started private artifact."""
    import stat
    from .runtime import _identity
    if not isinstance(data,bytes) or len(data)>2*1024*1024:raise BoundaryError('bounded setup artifact required')
    target=Path(path);parent=os.open(target.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
    try:
        info=os.fstat(parent)
        if info.st_uid not in (0,uid) or info.st_mode&0o022:raise BoundaryError('setup parent custody differs')
        try:old=os.open(target.name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC,dir_fd=parent)
        except FileNotFoundError:old=None
        if old is not None:
            try:
                info=os.fstat(old)
                if (not stat.S_ISREG(info.st_mode) or info.st_uid!=uid or info.st_gid!=gid or info.st_nlink!=1
                        or stat.S_IMODE(info.st_mode)!=mode or info.st_size>2*1024*1024):raise BoundaryError('existing setup artifact differs')
                existing=os.read(old,2*1024*1024+1)
                if _identity(info)!=_identity(os.fstat(old)):raise BoundaryError('setup artifact changed')
                if existing==data:return
                if not (replace_root and uid==0):raise BoundaryError('private policy already differs; no automatic upgrade')
            finally:os.close(old)
        temporary='.prepared-'+os.urandom(8).hex()
        fd=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600,dir_fd=parent)
        try:
            os.fchown(fd,uid,gid);os.fchmod(fd,mode)
            view=memoryview(data)
            while view:
                count=os.write(fd,view)
                if count<=0:raise BoundaryError('setup artifact write interrupted')
                view=view[count:]
            os.fsync(fd)
        finally:os.close(fd)
        if old is not None:
            if _identity(info)!=_identity(os.stat(target.name,dir_fd=parent,follow_symlinks=False)):
                raise BoundaryError('setup destination was replaced')
            os.replace(temporary,target.name,src_dir_fd=parent,dst_dir_fd=parent)
        else:
            # link is atomic and fails if someone raced to occupy the name.
            os.link(temporary,target.name,src_dir_fd=parent,dst_dir_fd=parent,follow_symlinks=False)
            os.unlink(temporary,dir_fd=parent)
        os.fsync(parent)
    finally:os.close(parent)


def child(mode,uid, *, timeout=45):
    if mode=='--worker-image':
        if uid!=WORKER_UID:raise BoundaryError('fixed image setup identity required')
        return image_child()
    args=('/usr/bin/python3','-I','-S','/opt/loopn/bin/loopn-m2-bind',mode)
    completed=subprocess.run(args,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
        user=uid,group=uid,extra_groups=(SOCKET_GID,),close_fds=True,
        cwd=CONTROLLER_HOME if uid==CONTROLLER_UID else WORKER_HOME,
        env={'PATH':'/usr/bin:/bin','LANG':'C.UTF-8','HOME':CONTROLLER_HOME if uid==CONTROLLER_UID else WORKER_HOME},timeout=timeout,check=False)
    if completed.returncode or len(completed.stdout)>4096:raise BoundaryError('dedicated setup metadata/seed operation unconfirmed')
    return strict_json(completed.stdout)


def main(argv=None):
    parser=argparse.ArgumentParser(description='Bind an already installed, separately approved M2 acceptance environment. Never activates worker units or agents; image staging uses a bounded temporary setup unit.')
    parser.add_argument('--reviewed-enrollment')
    parser.add_argument('--mode',choices=('initial','retained_auth'),default='initial')
    parser.add_argument('--stage-image',action='store_true',help='Approved setup only: freeze helper/config pins and download the exact public image; no container execution')
    parser.add_argument('--worker-image',action='store_true',help=argparse.SUPPRESS)
    parser.add_argument('--seed-controller',action='store_true',help=argparse.SUPPRESS)
    parser.add_argument('--worker-metadata',action='store_true',help=argparse.SUPPRESS)
    args=parser.parse_args(argv)
    try:
        if args.worker_image:
            if os.getresuid()!=(WORKER_UID,)*3:raise BoundaryError('dedicated worker image identity required')
            from .worker_process import PodmanProcessPolicy
            from .worker import WorkerBinding
            d=strict_json(root_read('/etc/loopn-m2/image-process.json',32768))
            raw=dict(d['process']);raw['binding']=WorkerBinding(**raw['binding']);raw['helper_pins']=tuple(tuple(v) for v in raw['helper_pins'])
            process=PodmanProcessPolicy(**raw)
            process.require_configuration();process.require_helpers(time.monotonic()+10)
            pins=strict_json(root_read('/opt/loopn/policy/acceptance/m2.pins.json',32768))
            import selectors,signal
            command=('/usr/bin/podman','--remote=false','--log-level=error','--events-backend=none','pull','--platform=linux/amd64',pins['image']['reference'])
            proc=subprocess.Popen(command,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                cwd=process.home,env=process.environment,close_fds=True,start_new_session=True)
            count=0;until=time.monotonic()+180
            try:
                os.set_blocking(proc.stdout.fileno(),False)
                with selectors.DefaultSelector() as selector:
                    selector.register(proc.stdout,selectors.EVENT_READ)
                    while selector.get_map():
                        if time.monotonic()>=until:raise BoundaryError('approved image download timed out')
                        for key,_ in selector.select(.1):
                            block=os.read(key.fd,65536)
                            if not block:selector.unregister(key.fileobj)
                            count+=len(block)
                            if count>65536:raise BoundaryError('image metadata output exceeded bounds')
                if proc.wait(timeout=max(.001,until-time.monotonic())):raise BoundaryError('approved image download failed')
            except BaseException:
                from .worker_process import _stop_cli
                _stop_cli(proc);raise
            finally:proc.stdout.close()
            from .worker_process import _collect
            inspect=subprocess.Popen(('/usr/bin/podman','--remote=false','--log-level=error','--events-backend=none',
                'image','inspect','--format','{{.Id}}',pins['image']['reference']),stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,cwd=process.home,env=process.environment,close_fds=True,start_new_session=True)
            observed=_collect(inspect)
            if observed.code or not image_id_matches(observed.output,pins['image']['image_id']):
                raise BoundaryError('downloaded image identity differs from reviewed pin')
            print(encode({'download_completed':True,'image_identity_checked':True,'container_executed':False}));return 0
        if args.seed_controller:
            if os.getresuid()!=(CONTROLLER_UID,)*3:raise BoundaryError('dedicated controller seed identity required')
            d=strict_json(root_read(PENDING,2*1024*1024))
            from .worker_daemon import decode_profile
            p=decode_profile(d['profile'])
            project,task,phase=prepare_dormant_controller(DB,p,base_sha=d['base_sha'])
            print(encode({'project':project,'task':task,'phase':phase}));return 0
        if args.worker_metadata:
            if os.getresuid()!=(WORKER_UID,)*3:raise BoundaryError('dedicated worker metadata identity required')
            from .worker_daemon import load_setup,decode_client_setup
            from .handoff import _read
            from .runtime import _directory
            from .agent_store import runtime_receipt
            binding,identity,jobs,cgroups,process,profiles,generation=load_setup(WORKER_HOME+'/policy/worker.json')
            identity.require_current();process.require_configuration();process.require_helpers(time.monotonic()+10)
            parent=_directory(WORKER_HOME+'/policy',private=True)
            try:raw=_read(parent,'client.json',32768,time.monotonic()+10)
            finally:os.close(parent)
            boundary,manifest=decode_client_setup(raw,binding,jobs,cgroups,process,profiles)
            from .contracts import Envelope
            env=Envelope('a'*32,profiles[0].repository_id,'b'*32,'c'*32,'d'*64,profiles[0].identity,'e'*40,1,'investigation',20,profiles[0].paths.allowed)
            runtime_receipt(boundary.runtime_root,manifest,profiles[0],env)
            from .worker_process import _collect
            def observe(arguments):
                proc=subprocess.Popen(('/usr/bin/podman',*arguments),stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
                    env=process.environment,cwd=process.home,close_fds=True,start_new_session=True)
                value=_collect(proc)
                if value.code:raise BoundaryError('trusted setup metadata operation failed')
                return value.output.strip()
            if observe(('--version',))!=b'podman version 4.9.3':raise BoundaryError('installed Podman version differs')
            pins=strict_json(root_read('/opt/loopn/policy/acceptance/m2.pins.json',32768))
            if not image_id_matches(observe(('image','inspect','--format','{{.Id}}',pins['image']['reference'])),pins['image']['image_id']):
                raise BoundaryError('local image does not match published identity')
            print(encode({'custody_checked':True,'native_compatibility':False}));return 0
        if os.getresuid()!=(0,0,0):raise BoundaryError('explicit root setup approval required')
        tty=os.open('/dev/tty',os.O_RDONLY|os.O_NOCTTY|os.O_CLOEXEC)
        try:
            if not os.isatty(tty) or os.tcgetpgrp(tty)!=os.getpgrp():raise BoundaryError('foreground setup terminal required')
        finally:os.close(tty)
        release=installed_release();require_installed_units();require_installed_prerequisites()
        for uid,name,home in ((CONTROLLER_UID,'loopn-controller',CONTROLLER_HOME),(WORKER_UID,'loopn-worker',WORKER_HOME)):
            identity=pwd.getpwuid(uid)
            if (identity.pw_name!=name or identity.pw_gid!=uid or identity.pw_dir!=home or identity.pw_shell!='/usr/sbin/nologin'
                    or grp.getgrgid(uid).gr_name!=name):raise BoundaryError('installed role allocation differs')
        if grp.getgrgid(SOCKET_GID).gr_name!='loopn-m2-ipc':raise BoundaryError('installed IPC allocation differs')
        if args.stage_image:
            pins=host_helper_pins()
            binding,identity,jobs,cgroups,process=local_worker_components(pins)
            for name,data in process.configuration.items():private_write(WORKER_HOME+'/.loopn-policy/'+name,data,WORKER_UID,WORKER_UID,0o600)
            private_write('/etc/loopn-m2/host-helpers.json',encode(pins).encode(),0,SOCKET_GID,0o440)
            document={'schema':'loopn.approved-image-stage.v1','process':{**process.__dict__,'binding':binding.__dict__}}
            private_write('/etc/loopn-m2/image-process.json',encode(document).encode(),0,SOCKET_GID,0o440)
            if child('--worker-image',WORKER_UID)!={'download_completed':True,'image_identity_checked':True,'container_executed':False}:raise BoundaryError('image download unconfirmed')
            print(encode({'image_downloaded':True,'image_identity_checked':True,'container_executed':False,'authentication_started':False}));return 0
        digest(args.reviewed_enrollment)
        raw=root_read(ENROLLMENT,2*1024*1024)
        if hashlib.sha256(raw).hexdigest()!=args.reviewed_enrollment:raise BoundaryError('enrollment changed since review')
        value=strict_json(raw)
        expected={'schema','repository_id','full_name','base_ref','author','workflow_enrollment','baseline','ci_zero_spend_confirmed'}
        if (not isinstance(value,dict) or set(value)!=expected or value['schema']!='loopn.acceptance-enrollment.v1'
                or value['full_name']!='himasudo/loopn' or value['ci_zero_spend_confirmed'] is not True):
            raise BoundaryError('reviewed Loopn-only enrollment and zero-spend confirmation required')
        pins=strict_json(root_read('/opt/loopn/policy/acceptance/m2.pins.json',32768))
        runtime=root_read('/opt/loopn/policy/runtime/codex-0.163.0-linux-x86_64.pins.json',4096)
        from .model_artifacts import observe
        helpers=host_helper_pins()
        if helpers!=strict_json(root_read('/etc/loopn-m2/host-helpers.json',32768)):raise BoundaryError('host helpers changed after approved staging')
        profiles,boundary,process,worker,client=build_policies(pins,runtime,helpers,
            repository_id=value['repository_id'],full_name=value['full_name'],base_ref=value['base_ref'],author=value['author'],
            enrollment=value['workflow_enrollment'],helper_digest=observe(Path(__file__).resolve().parent))
        for name,data in process.configuration.items():private_write(WORKER_HOME+'/.loopn-policy/'+name,data,WORKER_UID,WORKER_UID,0o600)
        private_write(WORKER_HOME+'/policy/worker.json',encode(worker).encode(),WORKER_UID,WORKER_UID,0o600)
        private_write(WORKER_HOME+'/policy/client.json',encode(client).encode(),WORKER_UID,WORKER_UID,0o600)
        private_write('/etc/loopn-m2/client.json',encode(client).encode(),0,SOCKET_GID,0o440)
        pending={'schema':'loopn.dormant-controller-seed.v1','profile':profiles['publish'].document,'base_sha':value['workflow_enrollment']['base_sha']}
        private_write(PENDING,encode(pending).encode(),0,SOCKET_GID,0o440,replace_root=True)
        seeded=child('--seed-controller',CONTROLLER_UID)
        if set(seeded)!={'project','task','phase'}:raise BoundaryError('controller seed reply differs')
        envelopes=acceptance_envelopes(profiles,project_id=seeded['project'],task_id=seeded['task'],phase_digest=seeded['phase'],base_sha=pending['base_sha'])
        from .handoff import decode_source
        plan=build_run_plan(release,profiles,worker,client,decode_source(value['baseline']),envelopes,value['workflow_enrollment'],mode=args.mode)
        if child('--worker-metadata',WORKER_UID)!={'custody_checked':True,'native_compatibility':False}:raise BoundaryError('worker metadata did not complete')
        final=encode(plan).encode()
        private_write('/etc/loopn-m2/run-plan.json',final,0,SOCKET_GID,0o440,replace_root=True)
        print(encode({'prepared':True,'plan_sha256':hashlib.sha256(final).hexdigest(),'source_digest':release,
            'mode':args.mode,'native_started':False,'unattended_enabled':False}));return 0
    except (BoundaryError,BackendError,OSError,ValueError,TypeError,KeyError,subprocess.TimeoutExpired):
        print('Acceptance binding unavailable; no worker, login or agent was started. Retain setup state for review.',file=sys.stderr);return 2


if __name__=='__main__':raise SystemExit(main())
