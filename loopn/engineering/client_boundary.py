"""Exact network-disabled client mount contract and isolated Code Mode shim.

This compiles controller-owned arguments only; it never installs an image,
loads credentials, starts a container or enables native execution.
"""
from dataclasses import dataclass
import hashlib
from pathlib import Path

from loopn.store import fingerprint
from .codex import REPORT_SCHEMA
from .contracts import BoundaryError, digest
from .native_policy import CodexClientPolicy
from .podman import OfflineJobPolicy, job_name
from .relay import RelayPolicy
from .worker import WorkerBinding


CODE_MODE_WRAPPER = '''#!/usr/bin/python3 -I
import json,os,socket,sys
if sys.argv[1:]!=['--listen','grpc+stdio://']: raise SystemExit(125)
os.closerange(3,min(os.sysconf('SC_OPEN_MAX'),1048576))
with open('/policy/client.json','rb') as source: spec=json.loads(source.read(32769))
nonce=spec.get('audit_nonce')
if not isinstance(nonce,str) or len(nonce)!=64 or any(c not in '0123456789abcdef' for c in nonce): raise SystemExit(125)
audit=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);audit.settimeout(1);audit.connect('/out/code-mode.audit')
if audit.fileno()!=3: raise SystemExit(125)
os.set_inheritable(3,True)
args=['/runtime/codex-resources/bwrap','--unshare-all','--die-with-parent','--new-session','--clearenv',
 '--preserve-fds','1','--cap-drop','ALL','--ro-bind','/usr','/usr','--symlink','usr/bin','/bin',
 '--symlink','usr/lib','/lib','--symlink','usr/lib64','/lib64',
 '--ro-bind','/host-runtime/code-mode-host','/host','--proc','/proc','--dev','/dev','--tmpfs','/tmp',
 '--ro-bind','/policy/code_mode_init.py','/init.py','--chdir','/tmp','--setenv','HOME','/tmp',
 '--setenv','PATH','/usr/bin:/bin','--setenv','LANG','C.UTF-8',
 '--','/usr/bin/python3','-I','-S','/init.py',nonce]
os.execve(args[0],args,{'PATH':'/usr/bin:/bin','LANG':'C.UTF-8'})
'''



def private_path(value):
    path = Path(value) if isinstance(value, str) else None
    if (path is None or not path.is_absolute() or str(path) != value or len(path.parts) < 3
            or '..' in path.parts or any(c in value for c in ',:\\\n\r\0')
            or any(ord(c) < 33 or ord(c) == 127 for c in value)):
        raise BoundaryError('canonical private client custody path required')
    return path


@dataclass(frozen=True)
class ClientBoundary:
    binding: WorkerBinding
    client: CodexClientPolicy
    relay: RelayPolicy
    jobs: OfflineJobPolicy
    cgroup_policy_digest: str
    worker_process_digest: str
    runtime_root: str
    auth_root: str
    relay_root: str
    helper_digest: str

    def __post_init__(self):
        for value in (self.cgroup_policy_digest, self.worker_process_digest, self.helper_digest): digest(value)
        roots = tuple(private_path(value) for value in (self.runtime_root, self.auth_root, self.relay_root, self.jobs.jobs_root))
        if (not isinstance(self.binding, WorkerBinding) or not isinstance(self.client, CodexClientPolicy)
                or not isinstance(self.relay, RelayPolicy) or not isinstance(self.jobs, OfflineJobPolicy)
                or self.client.worker_binding_digest != self.binding.identity
                or self.relay.worker_binding_digest != self.binding.identity
                or self.client.runtime_digest != self.relay.runtime_digest
                or self.client.outer_network_digest != self.relay.identity
                or self.relay.implementation_digest != self.helper_digest
                or any(a == b or a in b.parents or b in a.parents for n, a in enumerate(roots) for b in roots[n + 1:])):
            raise BoundaryError('client/relay/runtime credentials and source custody overlap or differ')
        if len(str(roots[2]).encode()) + 1 + 32 + 5 > 100:
            raise BoundaryError('private relay path exceeds Unix socket bound')

    @property
    def document(self):
        return {'schema': 'loopn.client-boundary.v1', 'binding': self.binding.identity,
            'client': self.client.identity, 'relay': self.relay.identity, 'jobs': self.jobs.identity,
            'cgroup': self.cgroup_policy_digest, 'process': self.worker_process_digest,
            'runtime_root': self.runtime_root, 'auth_root': self.auth_root, 'relay_root': self.relay_root,
            'helper_digest': self.helper_digest, 'code_mode_wrapper': hashlib.sha256(CODE_MODE_WRAPPER.encode()).hexdigest(),
            'report_schema': fingerprint(REPORT_SCHEMA), 'image': self.client.image_id,
            'network': 'none', 'auth': 'dedicated-worker-directory-rw-for-atomic-refresh',
            'code_mode': 'separate-bwrap-mount-pid-network-namespace-no-in-process-fallback',
            'workspace_layout': 'agent-workspaces/attempt/{workspace,policy}; verifier custody remains separate',
            'unattended': False}

    @property
    def identity(self): return fingerprint(self.document)

    def require(self, profile, envelope):
        profile.task_paths(envelope.allowed_paths)
        if (profile.native_client_digest != self.identity or profile.codex_policy_digest != self.client.identity
                or profile.worker_binding_digest != self.binding.identity
                or profile.worker_process_digest != self.worker_process_digest
                or profile.cgroup_policy_digest != self.cgroup_policy_digest
                or profile.job_policy_digest != self.jobs.identity
                or profile.runtime_bundle_digest != self.client.runtime_digest
                or envelope.policy_digest != profile.identity or envelope.repository_id != profile.repository_id):
            raise BoundaryError('native client boundary differs from approved repository/attempt')

    def paths(self, envelope):
        root = Path(self.jobs.jobs_root) / 'agent-workspaces' / envelope.attempt_id
        return {'root': str(root), 'workspace': str(root / 'workspace'), 'policy': str(root / 'policy'),
                'relay': str(Path(self.relay_root) / (envelope.attempt_id + '.sock'))}

    def enrollment_arguments(self,envelope,profile):
        from .acceptance import EMPTY_TREE,ENROLL_PROMPT
        from .codex import Invocation
        args,_=self.arguments(envelope.attempt_id,envelope,profile,EMPTY_TREE,prompt=ENROLL_PROMPT)
        argv=('/runtime/codex','-c','forced_login_method=\"chatgpt\"','-c','cli_auth_credentials_store=\"file\"','login','--device-auth')
        return args,Invocation(envelope.identity,'0.163.0',argv,ENROLL_PROMPT.encode())

    def arguments(self, ident, envelope, profile, tree, *, prompt):
        if ident != envelope.attempt_id: raise BoundaryError('agent job identity must be its attempt identity')
        self.require(profile, envelope)
        invocation = self.client.invocation(envelope, profile, tree, prompt=prompt)
        paths = self.paths(envelope)
        arguments = ['container', 'create', '--name=' + job_name(ident), '--interactive',
            '--pull=never', '--network=none', '--read-only', '--read-only-tmpfs=false', '--cap-drop=all',
            '--security-opt=no-new-privileges', '--cgroups=enabled', '--cgroupns=private', '--pid=private',
            '--ipc=private', '--uts=private', '--user=65532:65532', '--userns=keep-id:uid=65532,gid=65532',
            '--memory=' + str(self.jobs.memory_bytes), '--memory-swap=' + str(self.jobs.memory_bytes),
            '--pids-limit=' + str(self.jobs.pids), '--cpus=' + str(self.jobs.cpus), '--ulimit=nofile=1024:1024',
            '--ulimit=core=0:0', '--restart=no', '--log-driver=none', '--health-cmd=none', '--image-volume=ignore',
            '--http-proxy=false', '--unsetenv-all', '--workdir=/workspace', '--timeout=' + str(envelope.runtime_seconds),
            '--stop-timeout=2', '--entrypoint=/usr/bin/python3']
        for source, target, readonly in ((paths['workspace'], '/workspace', False),
                (paths['policy'], '/policy', True), (paths['policy']+'/m2_probe.py','/m2_probe.py',True), (self.runtime_root, '/runtime', True),
                (self.auth_root, '/client', False), (self.relay_root, '/bridge', True),
                (self.runtime_root + '/codex-code-mode-host', '/host-runtime/code-mode-host', True),
                (paths['policy'] + '/code-mode-wrapper', '/runtime/codex-code-mode-host', True)):
            arguments.append('--mount=type=bind,src=' + source + ',dst=' + target + ',ro=' + str(readonly).lower())
        for target in ('/tmp', '/out'):
            arguments.append('--tmpfs=' + target + ':rw,noexec,nosuid,nodev,size=16777216,uid=65532,gid=65532,mode=700')
        for key, value in sorted(self.client.client_environment.items()): arguments.append('--env=' + key + '=' + value)
        # Only the fixed trusted supervisor gets the argv, prompt and endpoint.
        arguments.extend((self.client.image_id, '-I', '-S', '/policy/client_init.py'))
        return tuple(arguments), invocation
