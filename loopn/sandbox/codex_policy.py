"""Reviewed worker identity and strict Codex-client configuration, not enrollment.

No auth file is opened, copied or exported and no process is launched. The
legacy fixture Invocation is deliberately not accepted as a native policy.
"""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re

from loopn.store import fingerprint
from loopn.engineering.contracts import BoundaryError, digest
from loopn.engineering.runtime import PINNED_CLI
from loopn.engineering.worker import WorkerBinding


@dataclass(frozen=True)
class WorkerIdentityPolicy:
    binding: WorkerBinding
    primary_gid: int
    supplementary_gids: tuple[int, ...] = ()

    def __post_init__(self):
        groups = (self.primary_gid, *self.supplementary_gids) if isinstance(self.supplementary_gids, tuple) else ()
        if (not isinstance(self.binding, WorkerBinding) or not groups or len(groups) > 8
                or any(type(gid) is not int or not 1 <= gid < 2**31 for gid in groups)
                or len(set(self.supplementary_gids)) != len(self.supplementary_gids)):
            raise BoundaryError('explicit non-root worker group policy required')

    @property
    def identity(self):
        return fingerprint({'schema': 'loopn.worker-identity.v1', 'binding': self.binding.identity,
                            'primary_gid': self.primary_gid, 'supplementary_gids': sorted(self.supplementary_gids),
                            'effective_capabilities': 0})

    def require_current(self):
        # Kernel-only identity/status metadata; no account-name lookup/output.
        if (os.getresuid() != (self.binding.worker_uid,) * 3 or os.getresgid() != (self.primary_gid,) * 3
                or set(os.getgroups()) - {self.primary_gid} != set(self.supplementary_gids) - {self.primary_gid}):
            raise BoundaryError('worker process identity/groups differ from reviewed policy')
        with open('/proc/self/status', 'rb') as stream: raw = stream.read(65537)
        if len(raw) > 65536: raise BoundaryError('worker kernel identity metadata unavailable')
        for field in (b'CapEff', b'CapPrm', b'CapAmb'):
            matches = re.findall(rb'^' + field + rb':\s*([0-9a-f]+)$', raw, re.M)
            if len(matches) != 1 or int(matches[0], 16) != 0:
                raise BoundaryError('worker must have no ambient/permitted/effective capabilities')


def _toml(value):
    if isinstance(value, dict):
        return '{' + ','.join(json.dumps(k) + '=' + _toml(v) for k, v in value.items()) + '}'
    return json.dumps(value, ensure_ascii=True)


@dataclass(frozen=True)
class CodexClientPolicy:
    runtime_digest: str
    worker_binding_digest: str
    outer_network_digest: str
    image_id: str

    def __post_init__(self):
        for value in (self.runtime_digest, self.worker_binding_digest, self.outer_network_digest): digest(value)
        if not isinstance(self.image_id, str) or not re.fullmatch(r'sha256:[0-9a-f]{64}', self.image_id):
            raise BoundaryError('reviewed immutable Codex client image required')

    @property
    def settings(self):
        return {'approval_policy': 'never', 'forced_login_method': 'chatgpt', 'model_provider': 'openai',
            'cli_auth_credentials_store': 'file', 'web_search': 'disabled', 'analytics.enabled': False,
            'features.multi_agent': False, 'features.multi_agent_v2': False, 'features.apps': False,
            'features.plugins': False, 'features.shell_snapshot': False, 'allow_login_shell': False,
            'features.hooks': False, 'features.in_app_browser': False, 'features.browser_annotation_api': False,
            'features.shell_snapshot_v2': False, 'features.tool_suggest': False,
            'features.code_mode_host': {'enabled': True, 'disable_in_process_fallback': True},
            'features.code_mode_host_grpc': True, 'features.respect_system_proxy': False,
            'features.system_proxy_fallback': False,
            'features.use_legacy_landlock': False,
            'shell_environment_policy.inherit': 'none',
            'shell_environment_policy.set': {'PATH': '/usr/bin:/bin', 'HOME': '/workspace', 'TMPDIR': '/tmp', 'LANG': 'C.UTF-8'},
            'default_permissions': 'loopn_m2', 'permissions.loopn_m2.extends': ':read-only',
            'permissions.loopn_m2.filesystem': {':root': 'deny', ':minimal': 'read', '/workspace': 'write',
                '/workspace/.codex': 'deny', '/workspace/.agents': 'deny', '/workspace/.mcp.json': 'deny',
                '/client': 'deny', '/runtime': 'deny', '/host-runtime': 'deny', '/bridge': 'deny',
                '/policy': 'deny', '/m2_probe.py':'read', '/out': 'deny', '/tmp': 'write'},
            'permissions.loopn_m2.network.enabled': False}

    @property
    def document(self):
        return {'schema': 'loopn.codex-client.v1', **self.__dict__, 'cli_version': PINNED_CLI,
                'settings': self.settings, 'source_config': 'reject-before-start',
                'credential_source': 'separate-worker-login-only', 'unattended': False}

    @property
    def identity(self): return fingerprint(self.document)

    def invocation(self, envelope, profile, tree, *, prompt):
        if (profile.codex_policy_digest != self.identity or profile.runtime_bundle_digest != self.runtime_digest
                or profile.worker_binding_digest != self.worker_binding_digest
                or envelope.policy_digest != profile.identity or envelope.repository_id != profile.repository_id):
            raise BoundaryError('Codex client policy is not bound to the exact approved subject')
        if not isinstance(prompt, str) or not prompt.strip() or len(prompt.encode()) > 65536:
            raise BoundaryError('bounded engineering prompt required')
        # --ignore-user-config does not itself disable project config. Reject
        # startup-time project configuration/skills rather than silently loading
        # it or deleting it from the published baseline. Supporting such repos
        # requires a separately reviewed masked-source implementation.
        for file in tree.files:
            if any(part.casefold() in ('.codex', '.agents', '.mcp.json', '.env') for part in file.path.split('/')):
                raise BoundaryError('repository configuration needs explicit masked-source review')
        from loopn.engineering.codex import Invocation
        options = tuple(item for key, value in self.settings.items() for item in ('-c', key + '=' + _toml(value)))
        argv = ('/runtime/codex', 'exec', '--strict-config', '--ignore-user-config', '--ignore-rules',
                '--ephemeral', '--json', '--cd', '/workspace', '--skip-git-repo-check',
                '--output-schema', '/policy/report.schema.json', '--output-last-message', '/out/report.json', *options, '-')
        return Invocation(envelope.identity, PINNED_CLI, argv, prompt.encode())

    @property
    def client_environment(self):
        return {'PATH': '/runtime:/usr/bin:/bin', 'HOME': '/client', 'CODEX_HOME': '/client',
                'TMPDIR': '/tmp', 'LANG': 'C.UTF-8'}

    def require_auth_metadata(self, directory):
        # Explicitly reviewed dedicated worker directory only. Metadata checks
        # do not prove login validity or read-denial by authenticated commands.
        from loopn.engineering.runtime import _directory
        import stat
        fd = _directory(directory, private=True)
        try:
            for name in ('.env', 'config.toml', 'AGENTS.md', 'skills', 'agents', 'mcp.json',
                         'hooks.json', '.codex', '.agents', '.mcp.json', 'plugins'):
                try: os.stat(name, dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError: continue
                raise BoundaryError('dedicated auth directory contains an unreviewed startup override')
            info = os.stat('auth.json', dir_fd=fd, follow_symlinks=False)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                    or info.st_mode & 0o077 or not 0 < info.st_size <= 65536):
                raise BoundaryError('dedicated worker login metadata unavailable or unsafe')
        except OSError:
            raise BoundaryError('dedicated worker login metadata unavailable') from None
        finally: os.close(fd)
