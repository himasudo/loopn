"""Read-only, role-local launch prerequisite checks; never an acceptance attestation.

The caller must execute this in the same UID, namespace, LSM and cgroup context as
Popen. No result may be cached across launches. No policy settings are changed.
"""
from dataclasses import asdict, dataclass
from enum import Enum
import json
import os
from pathlib import Path
import subprocess
import stat


class Status(str, Enum):
    READY = 'READY'
    POLICY_DENIED = 'POLICY_DENIED'
    NESTED_SANDBOX_DENIED = 'NESTED_SANDBOX_DENIED'
    NETWORK_NAMESPACE_UNAVAILABLE = 'NETWORK_NAMESPACE_UNAVAILABLE'
    LOOPBACK_UNAVAILABLE = 'LOOPBACK_UNAVAILABLE'
    CREDENTIAL_OR_HOST_MOUNT_DETECTED = 'CREDENTIAL_OR_HOST_MOUNT_DETECTED'
    PRIVILEGED_EXECUTION = 'PRIVILEGED_EXECUTION'
    UNSUPPORTED = 'UNSUPPORTED'
    PROBE_FAILED = 'PROBE_FAILED'
    CONTEXT_MISMATCH = 'CONTEXT_MISMATCH'


@dataclass(frozen=True)
class Result:
    status: Status
    role: str
    command: tuple
    exit_status: object
    stdout: str
    stderr: str
    context: dict

    def evidence(self):
        return asdict(self)


def context():
    """Missing observations remain explicit; they never imply permission."""
    paths = {'uid_map': '/proc/self/uid_map', 'gid_map': '/proc/self/gid_map',
             'process_status': '/proc/self/status', 'cgroup': '/proc/self/cgroup',
             'apparmor': '/proc/self/attr/current',
             'loopback_flags': '/sys/class/net/lo/flags',
             'max_user_namespaces': '/proc/sys/user/max_user_namespaces',
             'unprivileged_userns_clone': '/proc/sys/kernel/unprivileged_userns_clone',
             'apparmor_restrict_unprivileged_userns': '/proc/sys/kernel/apparmor_restrict_unprivileged_userns'}
    out = {'uid': os.getuid(), 'euid': os.geteuid(), 'gid': os.getgid(),
           'groups': os.getgroups(), 'nested_role': os.environ.get('LOOPN_DUO_SANDBOX', '')}
    for key, path in paths.items():
        try:
            out[key] = Path(path).read_text()
        except OSError as exc:
            out[key] = {'unavailable': str(exc)}
    try:
        st = os.stat('/usr/bin/bwrap', follow_symlinks=False)
        out['bwrap'] = {'uid': st.st_uid, 'mode': st.st_mode,
                        'file_caps': bool(os.getxattr('/usr/bin/bwrap', 'security.capability'))}
    except OSError as exc:
        # ENODATA means no file capabilities; other errors remain unsupported.
        import errno
        if exc.errno == errno.ENODATA:
            out['bwrap'] = {'uid': st.st_uid, 'mode': st.st_mode, 'file_caps': False}
        else:
            out['bwrap'] = {'unavailable': str(exc)}
    out['namespaces'] = {}
    for name in ('user', 'mnt', 'pid', 'ipc', 'uts', 'net'):
        try:
            out['namespaces'][name] = os.readlink('/proc/self/ns/' + name)
        except OSError as exc:
            out['namespaces'][name] = {'unavailable': str(exc)}
    return out


def classify(returncode, stderr, *, nested=False):
    """Classify only explicit diagnostics. Preserve raw text separately."""
    s = stderr.lower()
    if 'loopback_unavailable' in s:
        return Status.LOOPBACK_UNAVAILABLE
    if 'credential_or_host_mount_detected' in s:
        return Status.CREDENTIAL_OR_HOST_MOUNT_DETECTED
    if 'network namespace' in s or 'unshare net' in s:
        return Status.NETWORK_NAMESPACE_UNAVAILABLE
    if any(x in s for x in ('operation not permitted', 'permission denied', 'no permissions to create')):
        return Status.NESTED_SANDBOX_DENIED if nested else Status.POLICY_DENIED
    return Status.PROBE_FAILED if returncode else Status.READY


# Reads only. No socket connects, files written, interfaces configured or policy changed.
PROBE = r'''
import json, os, pathlib, sys
s = dict(line.split(':', 1) for line in pathlib.Path('/proc/self/status').read_text().splitlines() if ':' in line)
if os.geteuid() == 0 or s.get('NoNewPrivs', '').strip() != '1' or any(int(s.get(k, '0').strip(), 16) for k in ('CapEff', 'CapPrm', 'CapAmb')):
    sys.exit('privileged_execution')
home = pathlib.Path.home()
if any((home / p).exists() for p in ('.claude/.credentials.json', '.codex/auth.json')):
    sys.exit('credential_or_host_mount_detected')
print(json.dumps({'uid': os.getuid(), 'gid': os.getgid(), 'role': os.environ.get('LOOPN_DUO_SANDBOX'), 'namespaces': {k: os.readlink('/proc/self/ns/' + k) for k in ('user', 'mnt', 'pid', 'ipc', 'uts', 'net')}, 'uid_map': pathlib.Path('/proc/self/uid_map').read_text(), 'gid_map': pathlib.Path('/proc/self/gid_map').read_text(), 'status': s}))
'''


def check(command, *, role, runner=subprocess.run, observe=context, require_loopback=False):
    """Probe an already assembled bwrap view with an inert payload.

    `command` must be the exact prospective view and policy, excluding its payload.
    Sensitive environment values must not enter this command. READY means only
    launch prerequisites observed here; security acceptance remains separate.
    """
    before = observe()
    cmd = tuple(command)
    child = None
    def result(status, code=None, out='', err=''):
        return Result(status, role, cmd, code, out, err, {**before, 'probe': child})
    if before['euid'] == 0 or before['uid'] == 0:
        return result(Status.PRIVILEGED_EXECUTION)
    binary = before.get('bwrap', {})
    mode = binary.get('mode', 0)
    if not stat.S_ISREG(mode) or binary.get('uid') != 0 or mode & 0o6022 or binary.get('file_caps', True):
        return result(Status.UNSUPPORTED, err='bwrap must be root-owned, regular, immutable to worker, without setid or file capabilities')
    if require_loopback:
        try:
            up = int(before['loopback_flags'].strip(), 16) & 1
        except (KeyError, ValueError, AttributeError):
            up = False
        if not up:
            return result(Status.LOOPBACK_UNAVAILABLE, err='outer loopback not observed UP; no changes made')
    if role not in ('tests', 'implementer', 'readonly_reviewer'):
        return result(Status.UNSUPPORTED, err='role has no credential-free readiness contract')
    try:
        r = runner(cmd, capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired as exc:
        def decoded(value):
            return value.decode(errors='replace') if isinstance(value, bytes) else (value or '')
        return result(Status.PROBE_FAILED, out=decoded(exc.stdout), err=decoded(exc.stderr) + '\n' + str(exc))
    except (OSError, subprocess.SubprocessError) as exc:
        return result(Status.UNSUPPORTED, err=str(exc))
    status = classify(r.returncode, r.stderr, nested=bool(before['nested_role']))
    if 'privileged_execution' in r.stderr:
        status = Status.PRIVILEGED_EXECUTION
    if status == Status.READY:
        try:
            child = json.loads(r.stdout)
            if child['uid'] != before['uid'] or child['gid'] != before['gid'] or child['role'] != role:
                status = Status.CONTEXT_MISMATCH
            required = ['user', 'mnt', 'pid', 'ipc', 'uts'] + (['net'] if role == 'tests' else [])
            if any(not isinstance(before['namespaces'].get(k), str) or child['namespaces'][k] == before['namespaces'][k] for k in required):
                status = Status.CONTEXT_MISMATCH
        except (ValueError, KeyError, TypeError):
            status = Status.PROBE_FAILED
    after = observe()
    stable = ('uid', 'euid', 'gid', 'groups', 'nested_role', 'namespaces', 'uid_map', 'gid_map', 'cgroup', 'apparmor')
    if any(after.get(k) != before.get(k) for k in stable):
        status = Status.CONTEXT_MISMATCH
    return result(status, r.returncode, r.stdout, r.stderr)
