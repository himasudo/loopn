"""Exact inert installation contract and local pin binding, not an installer.

Functions that inspect the installed host are called only by an explicitly
approved setup/supervisor. This module never creates accounts, changes cgroups,
installs packages, pulls images, enables services or repairs security policy.
"""
from dataclasses import replace
import hashlib
import os
from pathlib import Path
import stat
import subprocess
import sys
import time

from loopn.store import encode, fingerprint
from .acceptance import (SCHEMA, ACTIONS, MARKER, VERIFY_COMMAND, ISOLATION_COMMAND, RECOVERY_COMMAND,
    EMPTY_TREE, AUTH_TREE, AUTH_PROMPT, ENROLL_PROMPT, PUBLISH_PROMPT, catalogue_digest, checkout_contract, decode_run_plan)
from .contracts import BoundaryError, Envelope, digest, opaque_id


CONTROLLER_UID=61020
WORKER_UID=61021
SOCKET_GID=61022
SUBID_START=200000
SUBID_COUNT=65536
WORKER_HOME='/var/lib/loopn-worker'
CONTROLLER_HOME='/var/lib/loopn-controller'
SOCKET_PATH='/run/loopn-m2-worker/worker.sock'
CGROUP_ROOT='/sys/fs/cgroup/system.slice/loopn-m2-worker.service/jobs'
HELPERS=('/usr/bin/podman','/usr/bin/python3','/usr/bin/conmon','/usr/bin/crun','/usr/bin/newuidmap','/usr/bin/newgidmap')
UNIT_NAMES=('loopn-m2-worker.service','loopn-m2-worker.socket')


def require_installed_prerequisites():
    """Approved setup only; fixed metadata checks, never repair/install anything."""
    from .supervisor import root_read
    if sys.version_info[:2]!=(3,12) or os.uname().machine!='x86_64':
        raise BoundaryError('reviewed host interpreter or architecture unavailable')
    lines=root_read('/usr/lib/os-release',8192).decode('utf-8','strict').splitlines()
    values=dict(row.split('=',1) for row in lines if '=' in row and not row.startswith('#'))
    if values.get('ID','').strip('"')!='ubuntu' or values.get('VERSION_ID','').strip('"')!='24.04':
        raise BoundaryError('reviewed Ubuntu release differs')
    result=subprocess.run(('/usr/bin/systemctl','--version'),stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,env={'PATH':'/usr/bin:/bin','LANG':'C'},cwd='/',timeout=3,check=False)
    words=result.stdout.splitlines()[0].split() if result.stdout else []
    if result.returncode or len(result.stdout)>4096 or len(words)<2 or words[0]!=b'systemd' or not words[1].isdigit() or int(words[1])<255:
        raise BoundaryError('reviewed systemd delegation prerequisite unavailable')
    free=os.statvfs(WORKER_HOME)
    if free.f_bavail*free.f_frsize<10*1024**3:
        raise BoundaryError('reviewed worker storage reservation unavailable')


def source_receipt(root):
    """Hash tracked source/templates only; never enter a home or credential dir."""
    root=Path(root)
    files={}
    for directory in ('loopn','bin','ops','policy'):
        for path in sorted((root/directory).rglob('*')):
            if path.is_symlink(): raise BoundaryError('release contains a symlink')
            if '__pycache__' in path.parts: continue
            if path.is_file(): files[str(path.relative_to(root))]=hashlib.sha256(path.read_bytes()).hexdigest()
    if not 40<=len(files)<=200: raise BoundaryError('complete bounded release file set required')
    return {'schema':'loopn.installed-source.v1','files':files}


def require_installed_units():
    """No foreign unit adoption or unreviewed overrides at start/stop."""
    from .supervisor import root_read
    for name in UNIT_NAMES:
        expected=root_read('/opt/loopn/ops/reviewed/'+name,65536)
        if root_read('/etc/systemd/system/'+name,65536)!=expected:
            raise BoundaryError('installed supervised unit differs from reviewed pin')
        # An override in any normal unit search location can change User,
        # ExecStart, delegation or restart semantics. No override is accepted.
        for base in ('/etc/systemd/system','/run/systemd/system','/usr/lib/systemd/system','/lib/systemd/system'):
            if os.path.lexists(base+'/'+name+'.d') or base!='/etc/systemd/system' and os.path.lexists(base+'/'+name):
                raise BoundaryError('supervised unit override or conflicting fragment exists')
    # Verify what the actual manager loaded, not merely the on-disk template.
    result=subprocess.run(('/usr/bin/systemctl','show',*UNIT_NAMES,'--property=FragmentPath,DropInPaths,UnitFileState','--no-pager'),
        stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
        env={'PATH':'/usr/bin:/bin','LANG':'C.UTF-8'},cwd='/',timeout=5,check=False)
    rows=result.stdout.splitlines()
    if (result.returncode!=0 or len(result.stdout)>4096 or sum(row==b'DropInPaths=' for row in rows)!=2
            or {r for r in rows if r.startswith(b'FragmentPath=')}!={('FragmentPath=/etc/systemd/system/'+n).encode() for n in UNIT_NAMES}
            or any(row.startswith(b'UnitFileState=') and row!=b'UnitFileState=static' for row in rows)):
        raise BoundaryError('systemd loaded unit custody is unconfirmed')


def host_helper_pins():
    """Approved setup only: descriptor hashes, package ownership, no execution.

    A hash of an installed executable is a local identity pin, not an upstream
    authenticity/compatibility claim. Package version strings are retained only
    in private enrollment, never the shareable acceptance report.
    """
    from .runtime import _directory, _identity, _elf
    values={};end=time.monotonic()+30
    for original in HELPERS:
        # Ubuntu's python3 is a reviewed root-owned symlink to its versioned
        # interpreter. Other helpers must be literal regular files.
        target=Path(original).resolve(strict=True)
        if original!='/usr/bin/python3' and target!=Path(original): raise BoundaryError('unexpected helper symlink')
        for parent in (Path(original).parent,target.parent,*target.parent.parents):
            info=parent.lstat()
            if info.st_uid!=0 or info.st_mode&0o022: raise BoundaryError('unsafe system helper ancestry')
        parent=_directory(target.parent)
        try: fd=os.open(target.name,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=parent)
        finally: os.close(parent)
        try:
            before=os.fstat(fd);mapping=original in ('/usr/bin/newuidmap','/usr/bin/newgidmap')
            if (not stat.S_ISREG(before.st_mode) or before.st_uid!=0 or before.st_nlink!=1 or before.st_mode&0o022
                    or not before.st_mode&0o111 or (before.st_mode&0o6000)!=(0o4000 if mapping else 0)
                    or not 64<=before.st_size<=128*1024*1024 or 'security.capability' in os.listxattr(fd)):
                raise BoundaryError('system helper metadata/privileges differ')
            value=hashlib.sha256();size=0;first=b''
            while True:
                if time.monotonic()>=end: raise BoundaryError('host helper enrollment exceeded its budget')
                block=os.read(fd,1024*1024)
                if not block: break
                if not first:first=block[:64]
                size+=len(block);value.update(block)
                if size>before.st_size: raise BoundaryError('system helper changed')
            if size!=before.st_size or not _elf(first,'x86_64') or _identity(before)!=_identity(os.fstat(fd)):
                raise BoundaryError('system helper descriptor/ABI changed')
            # Query package database only. Do not install/upgrade/execute helper.
            query=subprocess.run(('/usr/bin/dpkg-query','--search',str(target)),stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,env={'PATH':'/usr/bin:/bin','LANG':'C'},cwd='/',timeout=3,check=False)
            if query.returncode!=0 or not query.stdout or len(query.stdout)>4096: raise BoundaryError('system helper package ownership unconfirmed')
            values[original]=value.hexdigest()
        finally: os.close(fd)
    return values


def local_worker_components(host_pins):
    from .worker import WorkerBinding
    from .native_policy import WorkerIdentityPolicy
    from .podman import OfflineJobPolicy
    from .cgroups import CgroupPolicy
    from .worker_process import PodmanProcessPolicy
    if set(host_pins)!=set(HELPERS):raise BoundaryError('complete installed host pins required')
    binding=WorkerBinding(SOCKET_PATH,CONTROLLER_UID,WORKER_UID)
    identity=WorkerIdentityPolicy(binding,WORKER_UID,(SOCKET_GID,))
    jobs=OfflineJobPolicy(WORKER_HOME+'/jobs',memory_bytes=1024*1024*1024,pids=256)
    cgroups=CgroupPolicy(CGROUP_ROOT,binding.identity)
    process=PodmanProcessPolicy(binding,host_pins['/usr/bin/podman'],WORKER_HOME,'/run/loopn-m2-worker/private',
        cgroups.identity,host_pins['/usr/bin/python3'],identity.identity,tuple((p,host_pins[p]) for p in HELPERS[2:]))
    return binding,identity,jobs,cgroups,process


def build_policies(pins,runtime_pins,host_pins, *, repository_id,full_name,base_ref,author,enrollment,helper_digest):
    """Pure frozen policies. Actual host/CI values must be supplied, not guessed."""
    from .worker import WorkerBinding
    from .native_policy import WorkerIdentityPolicy, CodexClientPolicy
    from .podman import OfflineJobPolicy
    from .cgroups import CgroupPolicy
    from .worker_process import PodmanProcessPolicy
    from .runtime import parse_runtime_pins,OUTPUTS
    from .relay import RelayPolicy
    from .client_boundary import ClientBoundary
    from .ci import CIPolicy,RequiredJob
    from .profile import RepositoryProfile,CommitAuthor
    from .workspace import PathPolicy,git_hash
    from .verification import VerificationProfile
    if set(host_pins)!=set(HELPERS): raise BoundaryError('all actual host helper pins required')
    for sha in host_pins.values(): digest(sha)
    if (not isinstance(enrollment,dict) or set(enrollment)!={'workflow_id','app_id','workflow_blob_sha','base_sha'}
            or any(type(enrollment[k]) is not int or enrollment[k]<=0 for k in ('workflow_id','app_id'))
            or enrollment['app_id']!=pins['ci']['actions_app_id']):
        raise BoundaryError('actual authorized workflow/check identities required')
    binding,identity,jobs,cgroups,process=local_worker_components(host_pins)
    manifest=parse_runtime_pins(runtime_pins,source_paths=OUTPUTS)
    relay=RelayPolicy(binding.identity,manifest.identity,helper_digest)
    client=CodexClientPolicy(manifest.identity,binding.identity,relay.identity,pins['image']['image_id'])
    boundary=ClientBoundary(binding,client,relay,jobs,cgroups.identity,process.identity,
        WORKER_HOME+'/runtime',WORKER_HOME+'/auth',WORKER_HOME+'/relay',helper_digest)
    contract=checkout_contract(pins)
    if enrollment['workflow_blob_sha']!=git_hash('blob',contract.workflow): raise BoundaryError('actual workflow blob differs from reviewed contract')
    rule=RequiredJob(enrollment['workflow_id'],contract.workflow_path,enrollment['workflow_blob_sha'],enrollment['app_id'],'pull_request',contract.job_name)
    profiles={}
    for scenario in ('isolation','recovery','enroll','auth','publish'):
        command={'isolation':ISOLATION_COMMAND,'recovery':RECOVERY_COMMAND}.get(scenario,VERIFY_COMMAND)
        paths=(MARKER,) if scenario=='publish' else ('m2_probe.py','marker.txt','m2-control.ppm')
        profiles[scenario]=RepositoryProfile(repository_id,full_name,base_ref,PathPolicy(paths),
            VerificationProfile((command,),pins['image']['image_id'],300),CIPolicy((rule,)),CommitAuthor(**author),
            manifest.identity,jobs.identity,binding.identity,process.identity,cgroups.identity,client.identity,
            contract.identity if scenario in ('publish','enroll','auth') else None,boundary.identity)
    # enroll/auth have identical repository policy, which is safe: subjects
    # still have distinct attempts, exact trees/prompts and disjoint stages.
    worker={'schema':'loopn.native-worker.v1','binding':binding.__dict__,
        'identity':{'primary_gid':identity.primary_gid,'supplementary_gids':list(identity.supplementary_gids)},
        'job_policy':jobs.__dict__,'cgroup_root':cgroups.root,
        'process':{k:v for k,v in process.__dict__.items() if k!='binding'},'generation':1,
        'repositories':list({p.identity: p.document for p in profiles.values()}.values())}
    client_doc={'schema':'loopn.native-client.v1','client':client.__dict__,'relay':relay.__dict__,
        'paths':{k:getattr(boundary,k) for k in ('runtime_root','auth_root','relay_root')},
        'helper_digest':helper_digest,'runtime_manifest':manifest.document}
    return profiles,boundary,process,worker,client_doc


def build_run_plan(source_digest,profiles,worker,client,baseline,envelopes,enrollment, *, mode='initial'):
    from .handoff import source_packet
    from .supervision import Subject
    subjects=[]
    for scenario in ('isolation','recovery','enroll','auth','publish'):
        env=envelopes[scenario]
        prompt={'enroll':ENROLL_PROMPT,'auth':AUTH_PROMPT,'publish':PUBLISH_PROMPT}.get(scenario,'')
        tree={'auth':AUTH_TREE,'publish':baseline}.get(scenario,EMPTY_TREE)
        subjects.append(Subject(scenario,env.identity,profiles[scenario].identity,env.attempt_id,env.task_id,env.base_sha,
            tree.tree_sha,hashlib.sha256(prompt.encode()).hexdigest(),env.runtime_seconds).__dict__)
    value={'schema':SCHEMA,'mode':mode,'source_digest':source_digest,'catalogue_digest':catalogue_digest(),
        'controller_uid':CONTROLLER_UID,'controller_gid':CONTROLLER_UID,'worker_uid':WORKER_UID,'socket_gid':SOCKET_GID,
        'approved_actions':list(ACTIONS),'subjects':subjects,'envelopes':{k:e.__dict__ for k,e in envelopes.items()},
        'worker_config_sha256':hashlib.sha256(encode(worker).encode()).hexdigest(),
        'client_config_sha256':hashlib.sha256(encode(client).encode()).hexdigest(),'profiles':{k:p.document for k,p in profiles.items()},
        'publish_baseline':source_packet(baseline),'ci_zero_spend_confirmed':True,'workflow_enrollment':enrollment,'generation':1}
    return decode_run_plan(encode(value).encode())


def owned_rollback_candidate(receipt,observed):
    """Pure decision: ambiguous/replaced artifacts are retained, never removed."""
    if (not isinstance(receipt,dict) or set(receipt)!={'path','dev','ino','uid','gid','mode','sha256','created'}
            or receipt['created'] is not True or observed!=receipt): return False
    return receipt['path'] in ('/opt/loopn','/etc/loopn-m2','/etc/systemd/system/loopn-m2-worker.service',
        '/etc/systemd/system/loopn-m2-worker.socket','/run/loopn-m2-supervision','/run/loopn-m2-worker')


def prepare_dormant_controller(path,profile, *, base_sha,mode='initial'):
    """Approved setup: seed one fresh controller DB, without an attempt/effect.

    The M1 principal is an audit label, never authentication authority. The
    actual phase is bound by the root-reviewed plan and live PUBLISH checkpoint.
    Reuse is allowed only for a seed that has NEVER opened a native attempt.
    """
    from loopn import Controller
    from .contracts import object_id
    from .acceptance import catalogue_digest
    import secrets
    import sqlite3
    object_id(base_sha)
    target=Path(path)
    if target.exists():
        db=sqlite3.connect('file:'+str(target)+'?mode=ro',uri=True)
        db.row_factory=sqlite3.Row
        try:
            if db.execute('SELECT COUNT(*) FROM attempts').fetchone()[0] or int(db.execute("SELECT v FROM settings WHERE k='generation'").fetchone()[0])!=0:
                raise BoundaryError('started journal cannot be reset or reused for another acceptance task')
            row=db.execute("SELECT t.id AS task,p.project_id,p.hash,p.policy_hash,p.state,p.authorized_until FROM tasks t JOIN phases p ON p.id=t.phase_id WHERE t.state='QUEUED'").fetchall()
            if len(row)!=1 or row[0]['policy_hash']!=profile.identity or row[0]['state']!='APPROVED' or row[0]['authorized_until']<=time.time():
                raise BoundaryError('dormant phase seed differs or expired')
            project,task,phase_hash=row[0]['project_id'],row[0]['task'],row[0]['hash']
        finally:db.close()
    else:
        c=Controller(target)
        try:
            project=c.project('Supervised M2 acceptance',profile.repository_id,profile.document)
            manifest=pristine_manifest()
            phase=c.phase(project,1,manifest)
            actor='root-reviewed-supervised-plan'
            c.decide(c.request_approval(phase,actor),actor,grant=True)
            row=c.db.execute('SELECT id FROM tasks WHERE phase_id=?',(phase,)).fetchone()
            task=row[0];phase_hash=fingerprint(manifest)
            if c.db.execute('SELECT COUNT(*) FROM attempts').fetchone()[0]!=0:raise BoundaryError('fresh seed unexpectedly contains attempts')
            # This fresh seed is not a resumed journal. Its first runtime open
            # must claim generation 1. Never change generation on a started DB.
            with c.tx() as cursor:cursor.execute("UPDATE settings SET v='0' WHERE k='generation'")
        finally:c.close()
    return project,task,phase_hash


def pristine_manifest():
    return {'scope':{'paths':[MARKER],'network':'none'},'limits':{'max_attempts':1,'runtime_seconds':300},
        'tasks':[{'id':'supervised-marker','kind':'code','depends_on':[],
            'acceptance':'Create only the fixed supervised acceptance marker; independent verification and human merge hold.'}]}


def authorize_pristine_seed(controller,envelope,profile):
    """Fresh root approval of the never-started seed after M1 startup fencing.

    M1's restart behavior is unchanged. This is not recovery of an old grant:
    only its first runtime open, exactly one known phase/task, zero attempts and
    the live root PUBLISH checkpoint can obtain a new bounded authorization.
    A failed/reopened/interrupted controller cannot take this path.
    """
    from .supervision import supervised_phase_deadline
    expires=supervised_phase_deadline(envelope)
    if controller.generation!=1 or envelope.generation!=1 or envelope.policy_digest!=profile.identity:
        raise BoundaryError('pristine first-open supervised seed required')
    expected=pristine_manifest();now=controller.clock()
    deadline=min(expires,now+envelope.runtime_seconds)
    if deadline<=now:raise BoundaryError('fresh supervised phase grant expired')
    with controller.tx() as cursor:
        if (cursor.execute('SELECT COUNT(*) FROM attempts').fetchone()[0]!=0
                or any(cursor.execute('SELECT COUNT(*) FROM '+table).fetchone()[0]!=1 for table in ('projects','phases','tasks'))):
            raise BoundaryError('used or non-exclusive seed cannot be reauthorized')
        row=cursor.execute('''SELECT t.*,p.id AS phase_id,p.project_id,p.revision,p.hash,p.manifest,
            p.policy_hash,p.state AS phase_state,p.version,pr.policy_hash AS current_policy,pr.repository_id
            FROM tasks t JOIN phases p ON t.phase_id=p.id JOIN projects pr ON p.project_id=pr.id
            WHERE t.id=?''',(envelope.task_id,)).fetchone()
        if (row is None or row['project_id']!=envelope.project_id or row['repository_id']!=envelope.repository_id
                or row['repository_id']!=profile.repository_id or row['policy_hash']!=profile.identity or row['current_policy']!=profile.identity
                or row['hash']!=fingerprint(expected) or row['hash']!=envelope.phase_digest or row['manifest']!=encode(expected)
                or row['revision']!=1 or row['phase_state']!='PAUSED_RECOVERY' or row['version']!=3
                or row['state']!='BLOCKED_RECONCILIATION' or row['local_id']!='supervised-marker'
                or row['kind']!='code' or row['dependencies']!='[]' or envelope.kind!='code'
                or envelope.runtime_seconds!=300 or envelope.allowed_paths!=(MARKER,)):
            raise BoundaryError('fenced seed differs from its newly approved exact subject')
        cursor.execute("UPDATE phases SET state='APPROVED',version=version+1,authorized_until=? WHERE id=?",(deadline,row['phase_id']))
        cursor.execute("UPDATE tasks SET state='QUEUED' WHERE id=?",(envelope.task_id,))
        controller.event(cursor,'phase',row['phase_id'],'m2_pristine_supervised_grant',
            {'envelope':envelope.identity,'authorized_until':deadline})


def acceptance_envelopes(profiles, *, project_id,task_id,phase_digest,base_sha):
    import secrets
    from .acceptance import catalogue_digest
    result={}
    for scenario,profile in profiles.items():
        result[scenario]=Envelope(project_id,profile.repository_id,task_id if scenario=='publish' else secrets.token_hex(16),
            secrets.token_hex(16),phase_digest if scenario=='publish' else catalogue_digest(),profile.identity,base_sha,1,
            'code' if scenario=='publish' else 'investigation',20 if scenario=='isolation' else 30 if scenario=='recovery' else 300,profile.paths.allowed)
    return result
