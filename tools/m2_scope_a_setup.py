"""Reviewed Scope A consolidator. Default is inert; never grants native admission.

Only --install/--deactivate plus root, a foreground TTY and an exact reviewed
plan can mutate fixed installation paths. No packages, auth, worker activation,
container execution, hosted CI, host-policy adjustment or arbitrary commands.
"""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import pwd
import grp
import select
import selectors
import stat
import subprocess
import sys
import tarfile
import time

sys.dont_write_bytecode=True
SCHEMA='loopn.scope-a-plan.v1'
CONTROLLER=61020
WORKER=61021
IPC=61022
FIRST=200000
LAST=265535
ETC=Path('/etc/loopn-m2')
RECEIPT=ETC/'scope-a-receipt.json'
SOURCE=Path('/opt/loopn')
UNITS=('loopn-m2-worker.service','loopn-m2-worker.socket')
IMAGE_UNIT='loopn-m2-image-stage.service'
UNIT_BASES=('/etc/systemd/system.control','/run/systemd/system.control','/run/systemd/transient',
    '/etc/systemd/system','/run/systemd/system','/etc/systemd/system.attached','/run/systemd/system.attached',
    '/usr/local/lib/systemd/system','/usr/lib/systemd/system','/lib/systemd/system',
    '/run/systemd/generator','/run/systemd/generator.early','/run/systemd/generator.late')
PROGRAMS=('/usr/sbin/groupadd','/usr/sbin/useradd','/usr/sbin/usermod','/usr/bin/getent','/usr/bin/systemctl',
    '/usr/bin/systemd-run','/usr/bin/dpkg-query','/usr/bin/passwd','/usr/bin/podman','/usr/bin/python3',
    '/usr/bin/conmon','/usr/bin/crun','/usr/bin/newuidmap','/usr/bin/newgidmap','/usr/sbin/nologin')
DIRECTORIES=(('/var/lib/loopn-controller',CONTROLLER,CONTROLLER,0o700),
    ('/var/lib/loopn-controller/acceptance',CONTROLLER,CONTROLLER,0o700),
    ('/var/lib/loopn-controller/credentials',CONTROLLER,CONTROLLER,0o700),
    ('/var/lib/loopn-worker',WORKER,WORKER,0o700),
    *((str(Path('/var/lib/loopn-worker')/name),WORKER,WORKER,0o700) for name in
       ('jobs','runtime','runtime/codex-resources','auth','relay','ledger','policy','.loopn-policy','.config','.local','.local/share','.local/share/containers')),
    ('/run/loopn-m2-worker',0,0,0o755),('/run/loopn-m2-worker/private',WORKER,WORKER,0o700))
ACCOUNT_COMMANDS=(('/usr/sbin/groupadd','--gid','61020','loopn-controller'),
    ('/usr/sbin/groupadd','--gid','61021','loopn-worker'),('/usr/sbin/groupadd','--gid','61022','loopn-m2-ipc'),
    *(('/usr/sbin/useradd','--system','--uid',str(uid),'--gid',str(uid),'--home-dir','/var/lib/'+name,
       '--no-create-home','--shell','/usr/sbin/nologin','--no-log-init',name)
      for uid,name in ((CONTROLLER,'loopn-controller'),(WORKER,'loopn-worker'))),
    ('/usr/sbin/usermod','--append','--groups','loopn-m2-ipc','loopn-controller'),
    ('/usr/sbin/usermod','--append','--groups','loopn-m2-ipc','loopn-worker'),
    ('/usr/sbin/usermod','--add-subuids','200000-265535','--add-subgids','200000-265535','loopn-worker'))


class Refused(Exception):pass


def canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False).encode()
def sha(raw):return hashlib.sha256(raw).hexdigest()
def unique(pairs):
    value={}
    for key,item in pairs:
        if key in value:raise Refused('DUPLICATE_JSON_FIELD')
        value[key]=item
    return value

def decode(raw):
    try:return json.loads(raw,object_pairs_hook=unique,parse_constant=lambda _:(_ for _ in ()).throw(Refused('INVALID_JSON')))
    except (ValueError,UnicodeError):raise Refused('INVALID_JSON') from None


def identity(info):return (info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns,info.st_ctime_ns,info.st_uid,info.st_gid,stat.S_IMODE(info.st_mode))


def ancestry(path,owners):
    for part in (Path(path),*Path(path).parents):
        info=part.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid not in owners or info.st_mode&0o022:
            raise Refused('UNSAFE_DIRECTORY_CUSTODY')


def read_regular(path,limit,owners, *, mode=None):
    path=Path(path);ancestry(path.parent,owners)
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC)
    try:
        before=os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink!=1 or before.st_uid not in owners or before.st_mode&0o022
                or before.st_size>limit or mode is not None and stat.S_IMODE(before.st_mode)!=mode):raise Refused('UNSAFE_FILE_CUSTODY')
        raw=os.read(fd,limit+1)
        if len(raw)!=before.st_size or identity(before)!=identity(os.fstat(fd)):raise Refused('FILE_CHANGED')
        return raw
    finally:os.close(fd)


def file_record(path, *, limit=2*1024*1024,runtime_pin=None,runtime_owner=None):
    path=Path(path);fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK|os.O_CLOEXEC)
    try:
        before=os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink!=1 or before.st_size>limit:raise Refused('INSTALLED_FILE_UNCONFIRMED')
        if runtime_pin is not None:
            # Match install_runtime.checked on this same read-only descriptor.
            # Preflight cannot import /opt/loopn before it has been installed.
            if (before.st_uid not in (0,runtime_owner) or before.st_mode&0o6022 or not before.st_mode&0o111
                    or before.st_size!=runtime_pin['size_bytes'] or 'security.capability' in os.listxattr(fd)):
                raise Refused('RUNTIME_SOURCE_METADATA_DIFFERS')
            header=os.read(fd,64)
            if (len(header)<64 or header[:7]!=b'\x7fELF\x02\x01\x01' or int.from_bytes(header[16:18],'little') not in (2,3)
                    or int.from_bytes(header[18:20],'little')!=62 or int.from_bytes(header[20:24],'little')!=1
                    or int.from_bytes(header[52:54],'little')!=64):raise Refused('REVIEWED_RUNTIME_ELF_REQUIRED')
            os.lseek(fd,0,0)
        digest=hashlib.sha256();count=0;end=time.monotonic()+30
        while True:
            if time.monotonic()>end:raise Refused('FILE_HASH_DEADLINE')
            block=os.read(fd,1024*1024)
            if not block:break
            count+=len(block);digest.update(block)
            if count>limit:raise Refused('INSTALLED_FILE_TOO_LARGE')
        if count!=before.st_size or identity(before)!=identity(os.fstat(fd)):raise Refused('INSTALLED_FILE_CHANGED')
        if runtime_pin is not None and digest.hexdigest()!=runtime_pin['sha256']:raise Refused('RUNTIME_SOURCE_DIGEST_DIFFERS')
        return {'path':str(path),'dev':before.st_dev,'ino':before.st_ino,'uid':before.st_uid,'gid':before.st_gid,
            'mode':stat.S_IMODE(before.st_mode),'sha256':digest.hexdigest(),'size':count}
    finally:os.close(fd)


def checked_archive(raw,plan):
    source=plan['source']
    if len(raw)>2*1024*1024 or sha(raw)!=source['archive_sha256']:raise Refused('SOURCE_ARCHIVE_DIGEST_DIFFERS')
    files={};total=0
    with tarfile.open(fileobj=io.BytesIO(raw),mode='r:gz') as archive:
        for member in archive:
            name=member.name;parts=PurePosixPath(name).parts
            if (not member.isfile() or member.issym() or member.islnk() or name in files or not parts
                    or name.startswith('/') or str(PurePosixPath(name))!=name or any(p in ('..','.') for p in parts)
                    or not (name=='m2-release.json' or len(parts)>1 and parts[0] in ('loopn','bin','ops','policy'))
                    or '__pycache__' in parts or any(name.startswith(prior+'/') or prior.startswith(name+'/') for prior in files)
                    or member.size>1024*1024 or len(files)>=201):raise Refused('UNSAFE_ARCHIVE_MEMBER')
            total+=member.size
            if total>4*1024*1024:raise Refused('ARCHIVE_SIZE_BOUND')
            content=archive.extractfile(member).read(member.size+1)
            if len(content)!=member.size:raise Refused('ARCHIVE_MEMBER_INCOMPLETE')
            files[name]=content
    manifest=decode(files.get('m2-release.json',b''))
    if (not isinstance(manifest,dict) or set(manifest)!={'schema','files'} or manifest['schema']!='loopn.installed-source.v1'
            or sha(files['m2-release.json'])!=source['manifest_sha256'] or sha(canonical(manifest))!=source['installed_source_digest']
            or not isinstance(manifest['files'],dict) or not 40<=len(manifest['files'])<=200
            or len(manifest['files'])!=source['operational_files'] or set(files)!=set(manifest['files'])|{'m2-release.json'}):
        raise Refused('RELEASE_CATALOGUE_DIFFERS')
    for name,expected in manifest['files'].items():
        if not isinstance(expected,str) or len(expected)!=64 or sha(files[name])!=expected:raise Refused('SOURCE_FILE_DIGEST_DIFFERS')
    return files


def intervals(raw):
    result=[]
    for line in raw.decode('utf-8','strict').splitlines():
        if not line or line.startswith('#'):continue
        fields=line.split(':')
        if len(fields)!=3 or not fields[0] or not fields[1].isdigit() or not fields[2].isdigit():raise Refused('SUBID_FORMAT_UNSUPPORTED')
        start,count=int(fields[1]),int(fields[2])
        if start<0 or count<=0 or start+count>2**32:raise Refused('SUBID_RANGE_UNSUPPORTED')
        result.append((fields[0],start,start+count-1))
    return result


def collision_checks(passwd,groups,subuid,subgid):
    users=[row.split(':') for row in passwd.decode().splitlines() if row]
    gids=[row.split(':') for row in groups.decode().splitlines() if row]
    if any(len(row)!=7 or not row[2].isdigit() or not row[3].isdigit() for row in users) or any(len(row)!=4 or not row[2].isdigit() for row in gids):raise Refused('ACCOUNT_METADATA_UNSUPPORTED')
    if any(row[0] in ('loopn-controller','loopn-worker','loopn-m2-ipc') or int(row[2]) in (CONTROLLER,WORKER,IPC) or FIRST<=int(row[2])<=LAST for row in users):raise Refused('UID_OR_NAME_COLLISION')
    if any(row[0] in ('loopn-controller','loopn-worker','loopn-m2-ipc') or int(row[2]) in (CONTROLLER,WORKER,IPC) or FIRST<=int(row[2])<=LAST for row in gids):raise Refused('GID_OR_NAME_COLLISION')
    if any(int(row[3]) in (CONTROLLER,WORKER,IPC) or FIRST<=int(row[3])<=LAST for row in users):raise Refused('PRIMARY_GID_COLLISION')
    for raw,roles in ((subuid,(CONTROLLER,WORKER)),(subgid,(CONTROLLER,WORKER,IPC))):
        for name,start,end in intervals(raw):
            if name in ('loopn-controller','loopn-worker','loopn-m2-ipc','61020','61021','61022') or start<=LAST and FIRST<=end or any(start<=n<=end for n in roles):raise Refused('SUBID_COLLISION')


def command(argv, *, timeout=10,env=None,limit=1024*1024,foreground=False):
    """Fixed internal argv only. No shell, ambient credentials or raw logs."""
    process=subprocess.Popen(tuple(argv),stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
        cwd='/',env={'PATH':'/usr/sbin:/usr/bin:/sbin:/bin','LANG':'C.UTF-8',**(env or {})},close_fds=True,start_new_session=not foreground)
    output=bytearray();end=time.monotonic()+timeout
    try:
        os.set_blocking(process.stdout.fileno(),False)
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout,selectors.EVENT_READ)
            while selector.get_map():
                if time.monotonic()>=end:raise Refused('SETUP_COMMAND_TIMEOUT')
                for key,_ in selector.select(.1):
                    raw=os.read(key.fd,65536)
                    if not raw:selector.unregister(key.fileobj)
                    output.extend(raw)
                    if len(output)>limit:raise Refused('SETUP_OUTPUT_BOUND')
        code=process.wait(timeout=max(.001,end-time.monotonic()))
        return code,bytes(output)
    finally:
        if process.poll() is None:
            import signal
            # The two root stagers require the operator's controlling TTY.
            # Never signal that shared foreground process group on timeout.
            try:
                if foreground:process.kill()
                else:os.killpg(process.pid,signal.SIGKILL)
            except ProcessLookupError:pass
            process.wait(timeout=2)
        process.stdout.close()


def unit_state(name):
    code,raw=command(('/usr/bin/systemctl','show',name,'--property=LoadState,ActiveState,FragmentPath,DropInPaths,UnitFileState','--no-pager'),limit=8192)
    rows=dict(line.split('=',1) for line in raw.decode().splitlines() if '=' in line)
    if code and rows.get('LoadState')!='not-found':raise Refused('UNIT_STATE_UNAVAILABLE')
    return rows


def require_absent_units():
    for name in (*UNITS,IMAGE_UNIT):
        stem,kind=name.rsplit('.',1)
        dropins=(name+'.d',kind+'.d',*( '-'.join(stem.split('-')[:i])+'-.'+kind+'.d' for i in range(1,len(stem.split('-')))))
        for base in UNIT_BASES:
            if os.path.lexists(base+'/'+name) or any(os.path.lexists(base+'/'+part) for part in dropins):raise Refused('UNIT_PATH_COLLISION')
            for suffix in ('*.wants','*.requires','*.upholds'):
                if any(os.path.lexists(path/name) for path in Path(base).glob(suffix)):raise Refused('EXISTING_UNIT_ACTIVATION_LINK')
        if unit_state(name).get('LoadState')!='not-found':raise Refused('UNIT_NAME_COLLISION')


def confirm(plan_sha,action):
    if os.getresuid()!=(0,0,0):raise Refused('EXPLICIT_ROOT_APPROVAL_REQUIRED')
    fd=os.open('/dev/tty',os.O_RDWR|os.O_NOCTTY|os.O_CLOEXEC)
    try:
        if not os.isatty(fd) or os.tcgetpgrp(fd)!=os.getpgrp():raise Refused('FOREGROUND_LOCAL_TERMINAL_REQUIRED')
        text=plan_sha[:12]+' '+action
        os.write(fd,('For the reviewed Scope A plan only, type '+text+'\n> ').encode())
        if not select.select([fd],[],[],60)[0] or os.read(fd,128).decode('ascii','strict').strip()!=text:raise Refused('SCOPE_A_NOT_CONFIRMED')
    finally:os.close(fd)


class Setup:
    def __init__(self,plan,plan_sha,files,owner,package):
        self.plan,self.plan_sha,self.files,self.owner,self.package=plan,plan_sha,files,owner,package
        self.data=None
    def persist(self):
        raw=canonical(self.data)+b'\n';temporary=ETC/('.scope-a-'+os.urandom(8).hex())
        fd=os.open(temporary,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
        try:
            write_all(fd,raw);os.fchmod(fd,0o600);os.fsync(fd)
        finally:os.close(fd)
        os.replace(temporary,RECEIPT)
        directory=os.open(ETC,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
        try:os.fsync(directory)
        finally:os.close(directory)
    def action(self,name,perform):
        entry={'operation':name,'state':'INTENT'};self.data['actions'].append(entry);self.persist()
        perform();entry['state']='OBSERVED';self.persist()
    def record(self,path, *, limit=2*1024*1024):
        self.data['files'].append(file_record(path,limit=limit));self.persist()
    def mkdir(self,path,uid,gid,mode):
        def create():
            os.mkdir(path,mode);os.chown(path,uid,gid);os.chmod(path,mode)
            info=os.lstat(path);self.data['directories'].append({'path':str(path),'dev':info.st_dev,'ino':info.st_ino,'uid':uid,'gid':gid,'mode':mode})
        self.action('mkdir:'+str(path),create)
    def install_file(self,path,raw,uid=0,gid=0,mode=0o644):
        def create():
            fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
            try:write_all(fd,raw);os.fchown(fd,uid,gid);os.fchmod(fd,mode);os.fsync(fd)
            finally:os.close(fd)
            self.data['files'].append(file_record(path))
        self.action('write:'+str(path),create)
    def call(self,name,argv, *, timeout=10,env=None,foreground=False):
        def invoke():
            code,raw=command(argv,timeout=timeout,env=env,foreground=foreground)
            if code:raise Refused('FIXED_SETUP_COMMAND_FAILED')
            return raw
        self.action(name,invoke)
    def preflight_runtime(self):
        """Read-only parity with the installed copier; no source is executed.

        Use only already verified archive pins and the original caller's home.
        Keep the four roots, launchers and companion order identical to
        install_runtime.discover_runtime; tests cover their shared boundaries.
        """
        home=Path(pwd.getpwuid(self.owner).pw_dir)
        pins=decode(self.files['policy/runtime/codex-0.163.0-linux-x86_64.pins.json'])
        items={item['role']:item for item in pins['artifacts']}
        roots=(Path('/usr/bin'),Path('/usr/local/bin'),home/'.local/bin',home/'.codex/packages/standalone')
        def checked(path,role):
            if not any(path.is_relative_to(r) for r in roots):raise Refused('RUNTIME_SOURCE_OUTSIDE_TRUST_ROOTS')
            target=path.resolve(strict=True)
            if not any(target.is_relative_to(r.resolve()) for r in roots):raise Refused('RUNTIME_SOURCE_OUTSIDE_TRUST_ROOTS')
            for part in (path,*path.parents,target,*target.parents):
                info=part.stat()
                if info.st_uid not in (0,self.owner) or info.st_mode&0o022:raise Refused('RUNTIME_SOURCE_CUSTODY_DIFFERS')
            if role=='codex' and target.name!='codex':raise Refused('RUNTIME_LAUNCHER_NAME_DIFFERS')
            file_record(target,limit=items[role]['size_bytes'],runtime_pin=items[role],runtime_owner=self.owner)
            return target
        for launcher in (Path('/usr/bin/codex'),Path('/usr/local/bin/codex'),home/'.local/bin/codex',home/'.codex/packages/standalone/codex'):
            try:
                cli=checked(launcher,'codex')
                if cli.name!='codex':continue
                selected={'codex':cli}
                for role,candidates in (
                        ('bwrap',(cli.parent/'codex-resources/bwrap',cli.parent.parent/'codex-resources/bwrap',cli.parent/'bwrap')),
                        ('code_mode_host',(cli.parent/'codex-resources/codex-code-mode-host',cli.parent/'codex-code-mode-host'))):
                    for candidate in candidates:
                        try:selected[role]=checked(candidate,role);break
                        except (Refused,OSError):continue
                if len(selected)==3:return selected
            except (Refused,OSError):continue
        raise Refused('RUNTIME_PREFLIGHT_UNAVAILABLE')
    def preflight(self):
        if sys.version_info[:2]!=(3,12) or os.uname().machine!='x86_64':raise Refused('HOST_VERSION_UNSUPPORTED')
        release=read_regular('/usr/lib/os-release',8192,{0}).decode()
        values=dict(line.split('=',1) for line in release.splitlines() if '=' in line and not line.startswith('#'))
        if values.get('ID','').strip('"')!='ubuntu' or values.get('VERSION_ID','').strip('"')!='24.04':raise Refused('UBUNTU_2404_REQUIRED')
        self.preflight_runtime()
        for path in PROGRAMS:
            target=Path(path).resolve(strict=True);ancestry(target.parent,{0});info=target.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid!=0 or info.st_mode&0o022 or not info.st_mode&0o111:raise Refused('MISSING_OR_UNSAFE_PREREQUISITE')
        code,raw=command(('/usr/bin/systemctl','--version'))
        words=raw.splitlines()[0].split() if raw else []
        if code or len(words)<2 or words[0]!=b'systemd' or not words[1].isdigit() or int(words[1])<255:raise Refused('SYSTEMD_255_REQUIRED')
        if not Path('/sys/fs/cgroup/cgroup.controllers').is_file():raise Refused('UNIFIED_CGROUP_REQUIRED')
        nss=read_regular('/etc/nsswitch.conf',65536,{0}).decode()
        for line in nss.splitlines():
            text=line.split('#',1)[0].strip()
            if ':' not in text:continue
            name,providers=text.split(':',1)
            allowed={'files','systemd'} if name in ('passwd','group','initgroups') else {'files'}
            if name in ('passwd','group','initgroups','subid') and any(p not in allowed for p in providers.split()):raise Refused('EXTERNAL_ACCOUNT_OR_SUBID_PROVIDER_REQUIRES_REVIEW')
        records=[]
        for database in ('passwd','group'):
            code,raw=command(('/usr/bin/getent',database))
            if code:raise Refused('ACCOUNT_LOOKUP_UNAVAILABLE')
            records.append(raw)
        collision_checks(*records,read_regular('/etc/subuid',1024*1024,{0}),read_regular('/etc/subgid',1024*1024,{0}))
        for path in (ETC,SOURCE,Path('/var/lib/loopn-controller'),Path('/var/lib/loopn-worker'),Path('/run/loopn-m2-worker'),Path('/run/loopn-m2-supervision')):
            ancestry(path.parent,{0})
            if os.path.lexists(path):raise Refused('INSTALLATION_PATH_ALREADY_EXISTS')
        require_absent_units()
        for path in ('/opt','/var/lib','/var/tmp','/run','/etc/systemd/system'):
            free=os.statvfs(path)
            required=64*1024**2 if path in ('/run','/etc/systemd/system') else 10*1024**3
            if free.f_bavail*free.f_frsize<required:raise Refused('INSUFFICIENT_SETUP_STORAGE')
        for process in Path('/proc').iterdir():
            if not process.name.isdigit():continue
            try:
                with (process/'status').open('rb') as stream:lines=stream.read(65536).splitlines()
            except (FileNotFoundError,ProcessLookupError):continue
            for line in lines:
                if line.startswith((b'Uid:',b'Gid:',b'Groups:')):
                    ids=[int(v) for v in line.split(b':',1)[1].split()]
                    if any(n in (CONTROLLER,WORKER,IPC) or FIRST<=n<=LAST for n in ids):raise Refused('PROCESS_ID_RANGE_ALREADY_IN_USE')
    def install(self):
        self.preflight()
        # Bootstrap is exclusive. A crash before this first receipt is unknown;
        # any pre-existing directory is refused rather than silently adopted.
        os.mkdir(ETC,0o700);os.chmod(ETC,0o700)
        info=ETC.lstat()
        self.data={'schema':'loopn.scope-a-receipt.v1','plan_sha256':self.plan_sha,'status':'INSTALLING',
            'source_digest':self.plan['source']['installed_source_digest'],'actions':[],
            'files':[],'directories':[{'path':str(ETC),'dev':info.st_dev,'ino':info.st_ino,'uid':0,'gid':0,'mode':0o700}]}
        self.persist()
        for i,argv in enumerate(ACCOUNT_COMMANDS):self.call('account_step_'+str(i+1),argv)
        def share_plans():
            os.chown(ETC,0,IPC);os.chmod(ETC,0o750);self.data['directories'][0].update(gid=IPC,mode=0o750)
        self.action('set_nonsecret_plan_directory_permissions',share_plans)
        for path,uid,gid,mode in DIRECTORIES:self.mkdir(path,uid,gid,mode)
        self.mkdir(SOURCE,0,0,0o755)
        names=set()
        for name in self.files:
            for parent in PurePosixPath(name).parents:
                if str(parent)!='.':names.add(str(parent))
        for name in sorted(names,key=lambda n:(n.count('/'),n)):self.mkdir(SOURCE/name,0,0,0o755)
        for name,raw in sorted(self.files.items()):self.install_file(SOURCE/name,raw,mode=0o444 if name=='m2-release.json' else 0o644)
        for name in UNITS:self.install_file(Path('/etc/systemd/system')/name,self.files['ops/reviewed/'+name])
        self.call('daemon_reload',('/usr/bin/systemctl','daemon-reload'))
        self.call('stage_exact_existing_runtime',('/usr/bin/python3','-B','-I','-S','/opt/loopn/bin/loopn-m2-stage-runtime'),
            timeout=240,env={'SUDO_UID':str(self.owner)},foreground=True)
        pins=decode(self.files['policy/runtime/codex-0.163.0-linux-x86_64.pins.json'])
        runtime={'codex':'codex','bwrap':'codex-resources/bwrap','code_mode_host':'codex-code-mode-host'}
        for item in pins['artifacts']:
            path=Path('/var/lib/loopn-worker/runtime')/runtime[item['role']]
            observed=file_record(path,limit=320*1024**2)
            if (observed['sha256']!=item['sha256'] or observed['size']!=item['size_bytes'] or observed['mode']!=0o500
                    or observed['uid']!=WORKER or observed['gid']!=WORKER):raise Refused('STAGED_RUNTIME_DIFFERS')
            self.data['files'].append(observed);self.persist()
        self.call('stage_pinned_image_in_bounded_temporary_unit',('/usr/bin/python3','-B','-I','-S','/opt/loopn/bin/loopn-m2-bind','--stage-image'),timeout=270,foreground=True)
        for path in ('/etc/loopn-m2/host-helpers.json','/etc/loopn-m2/image-process.json',
                '/var/lib/loopn-worker/.loopn-policy/containers.conf','/var/lib/loopn-worker/.loopn-policy/storage.conf'):self.record(path)
        self.postflight()
        self.data['status']='INSTALLED_NATIVE_DISABLED';self.persist()
    def postflight(self):
        for item in self.data['directories']:
            info=Path(item['path']).lstat()
            if (not stat.S_ISDIR(info.st_mode) or (info.st_dev,info.st_ino,info.st_uid,info.st_gid,stat.S_IMODE(info.st_mode))
                    !=(item['dev'],item['ino'],item['uid'],item['gid'],item['mode'])):raise Refused('INSTALLED_DIRECTORY_RECEIPT_DIFFERS')
        for item in self.data['files']:
            if file_record(item['path'],limit=320*1024**2)!=item:raise Refused('INSTALLED_FILE_RECEIPT_DIFFERS')
        for name in UNITS:
            row=unit_state(name)
            if (row.get('ActiveState')!='inactive' or row.get('UnitFileState')!='static' or row.get('DropInPaths')
                    or row.get('FragmentPath')!='/etc/systemd/system/'+name):raise Refused('WORKER_UNIT_NOT_DORMANT')
        row=unit_state(IMAGE_UNIT)
        if row.get('LoadState')!='not-found' and row.get('ActiveState')!='inactive':raise Refused('TEMPORARY_SETUP_STOP_UNCONFIRMED')
        for path in ('/run/loopn-m2-supervision','/run/loopn-m2-worker/worker.sock','/etc/loopn-m2/enrollment.json',
                '/etc/loopn-m2/run-plan.json','/var/lib/loopn-controller/acceptance/controller.sqlite'):
            if os.path.lexists(path):raise Refused('LATER_SCOPE_OR_NATIVE_STATE_PRESENT')
        for path in ('/var/lib/loopn-worker/auth','/var/lib/loopn-controller/credentials'):
            if os.listdir(path):raise Refused('AUTH_OR_CREDENTIAL_STATE_PRESENT')
        for name,uid in (('loopn-controller',CONTROLLER),('loopn-worker',WORKER)):
            user=pwd.getpwnam(name)
            if user.pw_uid!=uid or user.pw_gid!=uid or user.pw_dir!='/var/lib/'+name or user.pw_shell!='/usr/sbin/nologin':raise Refused('ROLE_METADATA_DIFFERS')
            code,raw=command(('/usr/bin/passwd','--status',name),limit=4096)
            if code or len(raw.split())<2 or raw.split()[1]!=b'L':raise Refused('ROLE_PASSWORD_NOT_LOCKED')
        if set(grp.getgrnam('loopn-m2-ipc').gr_mem)!={'loopn-controller','loopn-worker'}:raise Refused('IPC_MEMBERSHIP_DIFFERS')
        for path in ('/etc/subuid','/etc/subgid'):
            rows=intervals(read_regular(path,1024*1024,{0}))
            if [r for r in rows if r[0]=='loopn-worker']!=[('loopn-worker',FIRST,LAST)]:raise Refused('WORKER_MAPPING_DIFFERS')
    def deactivate(self):
        self.data=decode(read_regular(RECEIPT,256*1024,{0},mode=0o600))
        if (not isinstance(self.data,dict) or self.data.get('schema')!='loopn.scope-a-receipt.v1' or self.data.get('plan_sha256')!=self.plan_sha
                or self.data.get('status') not in ('INSTALLED_NATIVE_DISABLED','PARTIAL')):raise Refused('OWNED_RECEIPT_REQUIRED')
        # Never turn later-stage recovery into a Scope A uninstall.
        for path in ('/run/loopn-m2-supervision','/etc/loopn-m2/enrollment.json','/etc/loopn-m2/run-plan.json',
                '/var/lib/loopn-controller/acceptance/controller.sqlite'):
            if os.path.lexists(path):raise Refused('LATER_SCOPE_REQUIRES_SEPARATE_RECOVERY')
        removable=[]
        for item in self.data['files']:
            path=Path(item['path'])
            if not (path.is_relative_to(SOURCE) or str(path) in ('/etc/systemd/system/'+n for n in UNITS)):continue
            if file_record(path)!=item:raise Refused('REPLACED_FILE_RETAINED')
            removable.append(item)
        for name in UNITS:
            row=unit_state(name)
            expected='/etc/systemd/system/'+name
            recorded=any(item['path']==expected for item in removable)
            if (row.get('DropInPaths') or recorded and (row.get('ActiveState') not in ('inactive','failed') or row.get('FragmentPath')!=expected)
                    or not recorded and row.get('LoadState')!='not-found'):raise Refused('ACTIVE_OR_OVERRIDDEN_UNIT_RETAINED')
        row=unit_state(IMAGE_UNIT)
        if row.get('LoadState')!='not-found' and row.get('ActiveState') not in ('inactive','failed'):raise Refused('SETUP_UNIT_STILL_ACTIVE')
        for item in removable:self.action('remove_owned:'+item['path'],lambda p=item['path']:os.unlink(p))
        self.call('daemon_reload_after_deactivation',('/usr/bin/systemctl','daemon-reload'))
        for item in sorted(self.data['directories'],key=lambda x:len(Path(x['path']).parts),reverse=True):
            path=Path(item['path'])
            if not path.is_relative_to(SOURCE):continue
            info=path.lstat()
            if (info.st_dev,info.st_ino,info.st_uid,info.st_gid,stat.S_IMODE(info.st_mode))!=(item['dev'],item['ino'],item['uid'],item['gid'],item['mode']):raise Refused('REPLACED_DIRECTORY_RETAINED')
            self.action('rmdir_owned:'+str(path),lambda p=path:os.rmdir(p))
        self.data['status']='DEACTIVATED_PRIVATE_STATE_RETAINED';self.persist()


def write_all(fd,raw):
    view=memoryview(raw)
    while view:
        count=os.write(fd,view)
        if count<=0:raise Refused('WRITE_INTERRUPTED')
        view=view[count:]


def result_directory(package,action):return package/('Loopn_M2_Scope_A_Result' if action=='install' else 'Loopn_M2_Scope_A_Deactivation_Result')


def shared_report(package,owner,plan_sha,status,reason, *, action,changes):
    name=result_directory(package,action).name;parent=os.open(package,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC)
    value={'schema':'loopn.scope-a-result.v1','scope':'A','plan_sha256':plan_sha,'status':status,'reason':reason,
        'action':action,'installation_completed':status=='INSTALLED_NATIVE_DISABLED','system_changes_may_exist':changes,
        'native_execution_enabled':False,'authentication_started':False,
        'hosted_ci_executed':False,'billing_reinvestigated':False,'additional_spend':0,'native_acceptance_established':False}
    try:
        # Keep the new directory root-owned until both files are complete. Use
        # descriptors so a renamed package path cannot redirect root writes.
        os.mkdir(name,0o700,dir_fd=parent)
        target=os.open(name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=parent)
        try:
            gid=pwd.getpwuid(owner).pw_gid
            for filename,raw in (('report.json',canonical(value)+b'\n'),('summary.txt',(status+': '+reason+'\nNative execution remains disabled. Share report.json and summary.txt only.\n').encode())):
                fd=os.open(filename,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600,dir_fd=target)
                try:write_all(fd,raw);os.fchown(fd,owner,gid);os.fchmod(fd,0o600);os.fsync(fd)
                finally:os.close(fd)
            os.fchmod(target,0o700);os.fchown(target,owner,gid);os.fsync(target);os.fsync(parent)
        finally:os.close(target)
    finally:os.close(parent)


def load_reviewed(package,expected,owner):
    raw=read_regular(package/'Loopn_M2_Scope_A_Plan.json',65536,{0,owner})
    if sha(raw)!=expected:raise Refused('REVIEWED_PLAN_DIGEST_DIFFERS')
    plan=decode(raw)
    if (not isinstance(plan,dict) or set(plan)!={'schema','baseline','source','script_sha256','additional_spend','billing_evidence','approved_scope'}
            or plan['schema']!=SCHEMA or plan['approved_scope']!='A_ONLY' or type(plan['additional_spend']) is not int or plan['additional_spend']!=0
            or plan['baseline']!={'pr':16,'commit':'fe94af7de2528d70da943e0d142577355a6602b2','tree':'f4c64bf7b08317bba7a462d3a602fe545f9add0e'}):raise Refused('EXACT_SCOPE_A_PLAN_REQUIRED')
    script=read_regular(Path(__file__).resolve(),1024*1024,{0,owner})
    if sha(script)!=plan['script_sha256']:raise Refused('SETUP_SCRIPT_DIFFERS')
    archive=read_regular(package/'Loopn_M2_Scope_A_Source.tar.gz',2*1024*1024,{0,owner})
    return plan,checked_archive(archive,plan)


def main(argv=None):
    parser=argparse.ArgumentParser(description='Scope A review tool. Default is inert. No installation is currently authorized.')
    mode=parser.add_mutually_exclusive_group();mode.add_argument('--install',action='store_true');mode.add_argument('--deactivate',action='store_true')
    parser.add_argument('--reviewed-plan')
    args=parser.parse_args(argv)
    if not args.install and not args.deactivate:
        print(json.dumps({'schema':'loopn.scope-a-description.v1','status':'REVIEW_ONLY','actions':['identities','private_files','static_units','three_pinned_runtime_copies','bounded_public_image_download'],
            'installation_started':False,'authentication_started':False,'native_execution_enabled':False,'hosted_ci_executed':False},sort_keys=True));return 0
    setup=None;owner=0;package=Path(__file__).resolve().parent;expected=args.reviewed_plan
    action='install' if args.install else 'deactivate'
    try:
        if not isinstance(expected,str) or len(expected)!=64 or any(c not in '0123456789abcdef' for c in expected):raise Refused('EXACT_REVIEWED_PLAN_SHA_REQUIRED')
        confirm(expected,'INSTALL_SCOPE_A' if args.install else 'DEACTIVATE_SCOPE_A')
        owner=int(os.environ.get('SUDO_UID','0'))
        if owner<=0 or owner in (CONTROLLER,WORKER):raise Refused('ORIGINAL_LOCAL_OPERATOR_REQUIRED')
        plan,files=load_reviewed(package,expected,owner)
        if os.path.lexists(result_directory(package,action)):raise Refused('PRIOR_RESULT_REQUIRES_REVIEW_NO_AUTOMATIC_RETRY')
        setup=Setup(plan,expected,files,owner,package)
        if args.install:setup.install()
        else:setup.deactivate()
        status=setup.data['status'];shared_report(package,owner,expected,status,'EXACT_SCOPE_A_OPERATIONS_COMPLETED',action=action,changes=True)
        print('Scope A completed. Review report.json and summary.txt. Native execution remains disabled.');return 0
    except (Refused,OSError,ValueError,KeyError,TypeError,tarfile.TarError,subprocess.TimeoutExpired,KeyboardInterrupt) as error:
        reason=(str(error) if isinstance(error,Refused) else 'OPERATOR_INTERRUPTED_PRESERVE_PRIVATE_STATE' if isinstance(error,KeyboardInterrupt)
            else 'SETUP_STOPPED_PRESERVE_PRIVATE_RECEIPT_NO_AUTOMATIC_RETRY')
        if setup is not None and setup.data is not None:
            setup.data['status']='PARTIAL'
            try:setup.persist()
            except (OSError,ValueError):pass
        if owner>0:
            try:shared_report(package,owner,expected or '', 'MANUAL_REQUIRED',reason,action=action,
                changes=setup is not None and setup.data is not None or os.path.lexists(ETC))
            except OSError:pass
        print('Scope A stopped: '+reason+'. Retain private state; share only the sanitized pair if created. No automatic retry.',file=sys.stderr);return 2


if __name__=='__main__':raise SystemExit(main())
