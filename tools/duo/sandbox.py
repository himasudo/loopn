"""Fail-closed bubblewrap launch construction.

Host / and ~/.local are never mounted. The root is either an operator-provisioned
immutable image (RUNTIME_ROOT, when present) or a curated view of system-owned
host trees (/usr plus an /etc allowlist) on a read-only tmpfs root. Agent CLIs
are bound individually at fixed paths. Readiness remains a prerequisite, not
independent containment acceptance. Access tokens use a bounded frame on owned
stdin, consumed only after Landlock is installed inside the sandbox. No
credential file or refresh token ever enters a sandbox.
"""
import base64
import json
import os
import shutil
import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from . import readiness

HOME = Path(os.path.expanduser('~'))
BWRAP = '/usr/bin/bwrap'
PYTHON = '/usr/bin/python3'
AGENT_PORTS = (443, 53)
BASE_PATH = '/usr/local/bin:/usr/bin:/bin'
RUNTIME_ROOT = Path('/opt/loopn-duo/runtime-v1')
# Host view: system trees bound read-only; merged-/usr links recreated as symlinks.
SYSTEM_TREES = ('/usr',)
SYSTEM_LINKS = ('/bin', '/sbin', '/lib', '/lib32', '/lib64', '/libx32')
# Only what the CLIs, Python, git and TLS/DNS need. Not /etc wholesale (ssl/private,
# environment proxies, sudoers.d, ...). Missing entries are skipped.
ETC_ENTRIES = ('alternatives', 'bash.bashrc', 'ca-certificates', 'ca-certificates.conf', 'gai.conf',
               'gitconfig', 'group', 'host.conf', 'hosts', 'inputrc', 'ld.so.cache', 'ld.so.conf',
               'ld.so.conf.d', 'localtime', 'mime.types', 'nsswitch.conf', 'passwd', 'profile',
               'protocols', 'resolv.conf', 'services', 'ssl/certs', 'ssl/openssl.cnf')
CLAUDE_SOURCE = HOME / '.local/bin/claude'
CODEX_SOURCE = HOME / '.local/share/loopn-codex/node_modules/@openai/codex-linux-x64/vendor/x86_64-unknown-linux-musl'
CODEX_HOME = '/run/duo-codex'           # sandbox tmpfs; the auth document never touches host disk
REVIEW_ROLE = 'readonly_reviewer'       # the generic 'reviewer' role stays refused


class SandboxError(RuntimeError):
    """The sandbox cannot be established; never fall back to a host launch."""

    def __init__(self, message, evidence=None):
        super().__init__(message)
        self.evidence = evidence


@dataclass(frozen=True)
class Launch:
    """Nonsecret launch description. Token acquisition belongs to run_process."""
    argv: tuple
    claude_auth: bool = False
    codex_auth: bool = False
    service_review: bool = False    # token goes to the dedicated reviewer service client, not bwrap


CLAUDE_RUNTIME = '/opt/duo/bin/claude'
CODEX_RUNTIME = '/opt/duo/codex/bin/codex'
# Executed only AFTER NETGATE, inside the private mount/PID view. Unbuffered
# reads preserve the following prompt for the CLI. EOF, oversize and bad bytes
# refuse execution; the frame cannot select a program or alter argv.
TOKEN_GATE = r'''
import os, sys
try:
    def exact(n):
        data = b''
        while len(data) < n:
            part = os.read(0, n - len(data))
            if not part:
                raise ValueError()
            data += part
        return data
    n = int.from_bytes(exact(2), 'big')
    if not 1 <= n <= 4096:
        raise ValueError()
    token = exact(n).decode('ascii')
    if any(ord(c) < 33 or ord(c) > 126 for c in token):
        raise ValueError()
    os.environ['CLAUDE_CODE_OAUTH_TOKEN'] = token
    del token
    os.execv(sys.argv[1], sys.argv[1:])
except Exception:
    os.write(2, b'duo-sandbox: credential handoff failed\n')
    os._exit(126)
'''

# Codex equivalent, also run only AFTER NETGATE. argv: <codex home> <program...>,
# both fixed by wrap(). The frame is an auth.json document whose refresh token
# must be empty; it is written once (O_EXCL, no-follow, 0600) to a fresh dir on
# the sandbox's private /run tmpfs.
CODEX_GATE = r'''
import json, os, sys
try:
    def exact(n):
        data = b''
        while len(data) < n:
            part = os.read(0, n - len(data))
            if not part:
                raise ValueError()
            data += part
        return data
    n = int.from_bytes(exact(2), 'big')
    if not 1 <= n <= 32768:
        raise ValueError()
    raw = exact(n)
    if any(b < 32 or b > 126 for b in raw):
        raise ValueError()
    doc = json.loads(raw.decode('ascii'))
    if type(doc) is not dict or type(doc.get('tokens')) is not dict or doc['tokens'].get('refresh_token') != '':
        raise ValueError()
    home = sys.argv[1]
    if not os.path.isabs(home):
        raise ValueError()
    os.mkdir(home, 0o700)
    fd = os.open(os.path.join(home, 'auth.json'), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    view = memoryview(raw)
    while view:
        view = view[os.write(fd, view):]
    os.close(fd)
    del raw, doc, view
    os.environ['CODEX_HOME'] = home
    os.execv(sys.argv[2], sys.argv[2:])
except Exception:
    os.write(2, b'duo-sandbox: credential handoff failed\n')
    os._exit(126)
'''


# Applied inside the sandbox right before exec: Landlock TCP-connect allowlist (fail closed).
NETGATE = r'''
import ctypes, os, struct, sys
ports = [int(p) for p in sys.argv[1].split(',') if p]
libc = ctypes.CDLL(None, use_errno=True)
libc.syscall.restype = ctypes.c_long
def die(msg):
    sys.stderr.write('duo-sandbox: ' + msg + '\n'); os._exit(126)
abi = libc.syscall(444, None, 0, 1)
if abi < 4:
    die('Landlock network rules unavailable (ABI %d); refusing to run' % abi)
attr = ctypes.create_string_buffer(struct.pack('QQ', 0, 2))     # handled_access_net = CONNECT_TCP
fd = libc.syscall(444, attr, 16, 0)
if fd < 0:
    die('landlock_create_ruleset failed: ' + os.strerror(ctypes.get_errno()))
for p in ports:
    rule = ctypes.create_string_buffer(struct.pack('QQ', 2, p))  # allowed CONNECT_TCP on port p
    if libc.syscall(445, fd, 2, rule, 0) != 0:                    # LANDLOCK_RULE_NET_PORT
        die('landlock_add_rule failed: ' + os.strerror(ctypes.get_errno()))
if libc.prctl(38, 1, 0, 0, 0) != 0:                              # PR_SET_NO_NEW_PRIVS
    die('no_new_privs failed')
if libc.syscall(446, fd, 0) != 0:
    die('landlock_restrict_self failed: ' + os.strerror(ctypes.get_errno()))
os.close(fd)
try:
    os.execvp(sys.argv[2], sys.argv[2:])
except OSError as exc:
    die('exec failed: %s' % exc)
'''


def claude_access_token(path=None):
    """(token, seconds_valid) from the operator's Claude credentials, or (None, None).
    path: test hook for a dummy credentials file."""
    try:
        o = json.loads(Path(path or HOME / '.claude/.credentials.json').read_text())['claudeAiOauth']
        return o['accessToken'], o['expiresAt'] / 1000 - time.time()
    except (OSError, ValueError, KeyError, TypeError):
        return None, None


def codex_auth_document(path=None):
    """(auth.json bytes WITHOUT the refresh token, seconds_valid), or (None, None).

    Lifetime comes from the access token's unverified `exp` claim and only bounds
    the attempt. API-key mode is never forwarded (subscription-only operation).
    path: test hook for a dummy auth file.
    """
    try:
        data = json.loads(Path(path or HOME / '.codex/auth.json').read_text())
        if data.get('OPENAI_API_KEY'):
            return None, None
        t = data['tokens']
        access, ident, account = t['access_token'], t['id_token'], t.get('account_id')
        if type(access) is not str or type(ident) is not str or not access or not ident:
            return None, None
        if account is not None and type(account) is not str:
            return None, None
        part = access.split('.')[1]
        exp = json.loads(base64.urlsafe_b64decode(part + '=' * (-len(part) % 4)))['exp']
        if type(exp) not in (int, float):
            return None, None
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
        return None, None
    doc = {'OPENAI_API_KEY': None,
           'tokens': {'id_token': ident, 'access_token': access, 'refresh_token': '', 'account_id': account},
           'last_refresh': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
    return json.dumps(doc, separators=(',', ':')).encode('ascii'), exp - time.time()


def _not_replaceable(path):
    """Refuse a host source the worker UID (or any non-system account) could modify."""
    for p in (path, *path.parents):
        st = p.lstat()
        if not _system_owner(st.st_uid) or st.st_mode & 0o022:
            raise SandboxError('host system source is replaceable; launch refused')


def _system_owner(uid):
    return uid < 1000 and uid != os.getuid()


def _scan_tree(root, *, owner_ok, contain_links):
    """No special files, writable entries or (optionally) escaping links below root."""
    for parent, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            p = Path(parent) / name
            st = p.lstat()
            if stat.S_ISLNK(st.st_mode):
                if contain_links and not p.resolve().is_relative_to(root):
                    raise SandboxError('runtime symlink escapes its tree; launch refused')
                continue
            if not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):
                raise SandboxError('runtime contains a special file; launch refused')
            if st.st_mode & 0o022 or not owner_ok(st.st_uid):
                raise SandboxError('runtime content is replaceable; launch refused')


def _cli_source(path, *, directory):
    """A vetted CLI install: operator- or root-owned, not group/world writable, no specials."""
    real = Path(os.path.realpath(path))
    try:
        st = real.lstat()
        ok_kind = stat.S_ISDIR(st.st_mode) if directory else stat.S_ISREG(st.st_mode)
        if not ok_kind or st.st_uid not in (0, os.getuid()) or st.st_mode & 0o022:
            raise SandboxError('agent CLI install is not a vetted runtime; launch refused')
        if any(real == base or real.is_relative_to(base) for base in (HOME / '.claude', HOME / '.codex')):
            raise SandboxError('agent CLI install overlaps credential storage; launch refused')
        if directory:
            _scan_tree(real, owner_ok=lambda uid: uid in (0, os.getuid()), contain_links=True)
    except OSError:
        raise SandboxError('agent CLI runtime missing: ' + str(path)) from None
    return real


def runtime_root():
    """The operator image if one is provisioned (validated strictly), else None.

    A present-but-invalid image refuses; it never falls back to the host view.
    Ownership checks prevent an agent from substituting its own tree, not
    operator mistakes; content review remains an operator prerequisite.
    """
    root = RUNTIME_ROOT
    if not os.path.lexists(root):
        return None
    try:
        for ancestor in (root, *root.parents):
            st = ancestor.lstat()
            if not stat.S_ISDIR(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o022:
                raise SandboxError('runtime root or ancestor is replaceable; launch refused')
        for parent, dirs, files in os.walk(root, followlinks=False):
            for name in dirs + files:
                p = Path(parent) / name
                st = p.lstat()
                if st.st_uid != 0 or (not stat.S_ISLNK(st.st_mode) and st.st_mode & 0o022):
                    raise SandboxError('runtime content is replaceable; launch refused')
                if stat.S_ISLNK(st.st_mode):
                    # Absolute links resolve inside the container, not on the host.
                    target = os.readlink(p)
                    dest = root / target.lstrip('/') if target.startswith('/') else p.parent / target
                    if not dest.resolve().is_relative_to(root):
                        raise SandboxError('runtime symlink escapes curated root; launch refused')
                elif not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):
                    raise SandboxError('runtime contains a special file; launch refused')
        for private in ('home', 'root', 'run', 'tmp'):
            directory = root / private
            if directory.is_symlink() or (directory.exists() and any(directory.iterdir())):
                raise SandboxError('runtime private directories must be empty')
        for required in ('usr/bin/python3', 'bin/bash', 'usr/bin/git', 'etc/resolv.conf',
                         'etc/ssl/certs'):
            if not (root / required).exists():
                raise SandboxError('runtime dependency missing: ' + required)
    except OSError:
        raise SandboxError('invalid operator runtime artifact: /opt/loopn-duo/runtime-v1') from None
    return root


def runtime_mounts(cli=None):
    """bwrap root-view arguments; validates every source first (fail closed).

    cli: None | 'claude' | 'codex' adds that CLI read-only at its fixed path.
    The view never contains host /, $HOME, ~/.local, /opt, /var, /srv or /mnt.
    """
    root = runtime_root()
    if root is not None:
        target = {'claude': CLAUDE_RUNTIME, 'codex': CODEX_RUNTIME}.get(cli)
        if target and not (root / target.lstrip('/')).is_file():
            raise SandboxError('missing runtime executable: ' + target)
        return ['--ro-bind', str(root), '/']
    args = []
    try:
        for tree in SYSTEM_TREES:
            _not_replaceable(Path(tree))
            args += ['--ro-bind', tree, tree]
        for link in SYSTEM_LINKS:
            if os.path.islink(link):
                target = os.readlink(link)
                if not os.path.realpath(link).startswith(tuple(t + '/' for t in SYSTEM_TREES)):
                    raise SandboxError('system link leaves the curated trees; launch refused')
                args += ['--symlink', target, link]
            elif os.path.isdir(link):
                _not_replaceable(Path(link))
                args += ['--ro-bind', link, link]
        args += ['--dir', '/etc']
        for name in ETC_ENTRIES:
            dest = '/etc/' + name
            if not os.path.exists(dest):
                continue
            real = Path(os.path.realpath(dest))
            _not_replaceable(real)
            if real.is_dir():
                _scan_tree(real, owner_ok=_system_owner, contain_links=False)
            elif not real.is_file():
                raise SandboxError('special file in curated /etc; launch refused')
            args += ['--ro-bind', str(real), dest]
    except OSError:
        raise SandboxError('host system view could not be verified; launch refused') from None
    if cli == 'claude':
        args += ['--ro-bind', str(_cli_source(CLAUDE_SOURCE, directory=False)), CLAUDE_RUNTIME]
    elif cli == 'codex':
        args += ['--ro-bind', str(_cli_source(CODEX_SOURCE, directory=True)), str(Path(CODEX_RUNTIME).parents[1])]
    elif cli is not None:
        raise SandboxError('unknown agent CLI runtime')
    return args


def metadata_env(env, *, role, cwd):
    """Validate values without ever echoing rejected keys or values into evidence."""
    if env is None:
        return {}
    if type(env) is not dict:
        raise SandboxError('environment must be a plain dictionary')
    allowed = {'DUO_ROLE', 'DUO_ROUND', 'DUO_WORKSPACE', 'DUO_LAST_MESSAGE',
               'DUO_MOCK_PLAN', 'PYTHONDONTWRITEBYTECODE'}
    if any(type(k) is not str or k not in allowed for k in env):
        raise SandboxError('environment name not allowed')
    for value in env.values():
        try:
            size = len(value.encode('utf-8')) if type(value) is str else 0
        except UnicodeError:
            raise SandboxError('invalid environment encoding') from None
        if type(value) is not str or not value or size > 4096 or any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise SandboxError('invalid environment value')
    metadata = allowed - {'PYTHONDONTWRITEBYTECODE', 'DUO_MOCK_PLAN'}
    # The read-only role serves both the job reviewer and the goal planner.
    duo_roles = {'implementer': ('implementer',), REVIEW_ROLE: ('reviewer', 'planner')}.get(role)
    if metadata.intersection(env) or 'DUO_MOCK_PLAN' in env:
        if not metadata.issubset(env) or duo_roles is None:
            raise SandboxError('incomplete or wrong-role agent metadata')
        if env['DUO_ROLE'] not in duo_roles or env['DUO_WORKSPACE'] != str(cwd):
            raise SandboxError('agent metadata context mismatch')
        if not re.fullmatch(r'[1-9][0-9]{0,8}', env['DUO_ROUND']):
            raise SandboxError('invalid round metadata')
        for key in ('DUO_WORKSPACE', 'DUO_LAST_MESSAGE', 'DUO_MOCK_PLAN'):
            if key not in env:
                continue
            value = env[key]
            if not value.startswith('/') or str(Path(value)) != value or '..' in Path(value).parts:
                raise SandboxError('noncanonical metadata path')
    if 'PYTHONDONTWRITEBYTECODE' in env and env['PYTHONDONTWRITEBYTECODE'] != '1':
        raise SandboxError('invalid bytecode policy')
    return dict(env)


def available():
    """Read-only prerequisites; actual role-local view is checked again in wrap."""
    try:
        view = runtime_mounts()
    except SandboxError as exc:
        return False, str(exc)
    for role in ('implementer', 'tests'):
        command = [BWRAP, '--die-with-parent', '--unshare-user', '--cap-drop', 'ALL',
                   '--unshare-pid', '--unshare-ipc', '--unshare-uts', '--new-session',
                   '--disable-userns', '--assert-userns-disabled',
                   *view, '--dev', '/dev', '--proc', '/proc',
                   '--tmpfs', str(HOME), '--tmpfs', '/tmp', '--tmpfs', '/run', '--remount-ro', '/',
                   '--clearenv', '--setenv', 'HOME', str(HOME),
                   '--setenv', 'LOOPN_DUO_SANDBOX', role]
        if role == 'tests':
            command += ['--unshare-net']
        command += ['--']
        if role == 'implementer':
            command += [PYTHON, '-I', '-c', NETGATE, ','.join(map(str, AGENT_PORTS))]
        command += [PYTHON, '-I', '-c', readiness.PROBE]
        result = readiness.check(command, role=role)
        if result.status != readiness.Status.READY:
            return False, json.dumps(result.evidence())
    return True, 'role prerequisites ready; independent containment acceptance still required'


def _placeholder(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.touch(mode=0o600)


def _wipe(path):
    """Remove path without following symlinks, coping with permissions the agent may have changed."""
    def onexc(func, p, exc):
        try:
            os.chmod(os.path.dirname(p) or '.', 0o700)
            if not os.path.islink(p) and os.path.isdir(p):
                os.chmod(p, 0o700)
            func(p)
        except OSError:
            pass
    if os.path.islink(path) or os.path.isfile(path):
        os.unlink(path)
    elif os.path.isdir(path):
        shutil.rmtree(path, onexc=onexc)
    if os.path.lexists(path):
        raise SandboxError(f'could not reset private home {path}')


def prepare_home(sandbox_root, role):
    """(Re)create the private $HOME for a role, FRESH for every launch.  Returns (home_dir, bwrap args).

    The private home is writable by the sandboxed process.  Rebuilding it on every launch means the
    supervisor never touches anything a previous sandboxed process left there (planted symlinks,
    odd permissions) and it cannot carry state from one attempt or round to the next.
    """
    if role not in ('implementer', 'tests', REVIEW_ROLE):
        raise SandboxError('unsupported private-home role; launch refused')
    root = Path(sandbox_root)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    home = root / f'home-{role}'
    _wipe(home)
    home.mkdir(mode=0o700)
    args = []
    if role == 'implementer':
        cl = home / '.claude'
        cl.mkdir(exist_ok=True, mode=0o700)
        cfg = home / '.claude.json'
        if not cfg.exists():
            # Minimal private config: no operator project list, MCP servers or per-project tool grants.
            cfg.write_text(json.dumps({'hasCompletedOnboarding': True, 'bypassPermissionsModeAccepted': False}))
        # No credentials file; only the owned access-token frame enters the CLI.
    return home, args


def validate_grants(paths):
    """Caller grants are explicit data directories, never broad runtime escapes."""
    for raw in paths:
        p = Path(raw)
        if not p.is_absolute() or p.is_symlink() or p.resolve() != p or p in (Path('/'), HOME) or p in HOME.parents:
            raise SandboxError('unsafe sandbox grant')
        forbidden = [HOME / name for name in ('.local', '.claude', '.codex', '.ssh', '.aws', '.gnupg')]
        forbidden += [Path(name) for name in ('/etc', '/run', '/proc', '/sys', '/dev', '/usr', '/bin', '/sbin', '/lib', '/lib64', '/root', '/opt/duo')]
        if p == Path('/tmp') or any(p == base or p.is_relative_to(base) for base in forbidden):
            raise SandboxError('forbidden host runtime or credential grant')
        # A read-only socket still accepts connect(). Reject special files and
        # links outside the granted data tree before constructing a mount.
        candidates = [p]
        if p.is_dir():
            candidates += list(p.rglob('*'))
        for entry in candidates:
            st = entry.lstat()
            if stat.S_ISLNK(st.st_mode):
                if not entry.resolve().is_relative_to(p):
                    raise SandboxError('sandbox grant symlink escapes data tree')
            elif not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode)):
                raise SandboxError('special file in sandbox grant')


def wrap(argv, *, role, cwd, sandbox_root, rw=(), ro=(), env=None, network=None, claude_auth=False,
         codex_auth=False):
    """Return bwrap argv, or a nonsecret Launch for an authenticated Claude/Codex CLI.

    role: 'implementer' | 'tests' | 'readonly_reviewer'. The generic 'reviewer'
    role is explicitly unsupported.  rw: paths writable inside (the workspace and
    the agent's output dir).  ro: extra read-only paths (e.g. a test fixture or the
    reviewed workspace).  network: None = role default (agents: TCP 443/53 only;
    tests: none). Independent containment acceptance remains a separate gate.
    """
    if type(claude_auth) is not bool or (claude_auth and (role != 'implementer' or not argv or argv[0] != CLAUDE_RUNTIME)):
        raise SandboxError('invalid Claude handoff target')
    if type(codex_auth) is not bool or (codex_auth and (role != REVIEW_ROLE or not argv or argv[0] != CODEX_RUNTIME)):
        raise SandboxError('invalid Codex handoff target')
    if (claude_auth or codex_auth) and network is False:
        raise SandboxError('credential handoff requires network gate')
    if role == 'reviewer':
        raise SandboxError('generic reviewer has no credential-free sandbox contract; launch refused')
    if role not in ('implementer', 'tests', REVIEW_ROLE):
        raise SandboxError(f'unknown sandbox role {role!r}')
    if role == 'tests' and network:
        raise SandboxError('tests require a private network namespace')
    if network is None:
        network = role != 'tests'
    if (claude_auth or codex_auth) and isinstance(env, dict) and 'DUO_MOCK_PLAN' in env:
        raise SandboxError('fixture settings never accompany a credential handoff')
    validate_grants([*ro, *rw])
    view = runtime_mounts('claude' if claude_auth else 'codex' if codex_auth else None)
    home, home_args = prepare_home(sandbox_root, role)
    # Codex's own read-only command sandbox needs one nested user namespace; that
    # is the sole exception and applies only to the authenticated Codex reviewer.
    userns = [] if codex_auth else ['--disable-userns', '--assert-userns-disabled']
    a = [BWRAP, '--die-with-parent', '--unshare-user', '--cap-drop', 'ALL', '--unshare-pid', '--unshare-ipc',
         '--unshare-uts', '--new-session', *userns,
         *view, '--dev', '/dev', '--proc', '/proc', '--tmpfs', '/tmp',
         '--bind', str(home), str(HOME)]
    a += ['--tmpfs', '/run']
    a += home_args
    for p in ro:
        a += ['--ro-bind', str(p), str(p)]
    for p in rw:
        a += ['--bind', str(p), str(p)]
    a += ['--remount-ro', '/']          # the root tmpfs (incl. curated /etc) is never writable
    if not network:
        a += ['--unshare-net']
    base_env = {'PATH': BASE_PATH, 'HOME': str(HOME), 'USER': 'loopnagent',
                'LOGNAME': 'loopnagent', 'LANG': 'C.UTF-8',
                'TERM': 'dumb', 'SHELL': '/bin/bash', 'TMPDIR': '/tmp', 'LOOPN_DUO_SANDBOX': role,
                'DISABLE_AUTOUPDATER': '1', 'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1'}
    if codex_auth:
        base_env['PATH'] = str(Path(CODEX_RUNTIME).parents[1] / 'codex-path') + ':' + BASE_PATH
    a += ['--clearenv']
    a += ['--chdir', str(cwd)]
    # Probe the SAME assembled view, role, UID and policy immediately before returning
    # the launch command. Drop caller environment from evidence and the inert probe.
    probe = a[:a.index('--clearenv')] + ['--clearenv']
    for k, v in sorted(base_env.items()):
        probe += ['--setenv', k, str(v)]
    probe += ['--chdir', str(cwd), '--']
    payload = [PYTHON, '-I', '-c', readiness.PROBE]
    if network:
        probe += [PYTHON, '-I', '-c', NETGATE, ','.join(map(str, AGENT_PORTS)), *payload]
    else:
        probe += payload
    check = readiness.check(probe, role=role)
    if check.status != readiness.Status.READY:
        raise SandboxError(f'{role}: {check.status.value}: {check.stderr}', check.evidence())
    # Validated only after the credential-free probe so denial evidence is preserved;
    # caller values never enter the probe and rejected values are never echoed.
    caller_env = metadata_env(env, role=role, cwd=cwd)
    base_env.update(caller_env)
    for k, v in sorted(base_env.items()):
        a += ['--setenv', k, str(v)]
    ports = ','.join(str(p) for p in AGENT_PORTS) if network else ''
    if claude_auth:
        argv = [PYTHON, '-I', '-c', TOKEN_GATE, *argv]
    elif codex_auth:
        argv = [PYTHON, '-I', '-c', CODEX_GATE, CODEX_HOME, *argv]
    if network:
        a += ['--', PYTHON, '-I', '-c', NETGATE, ports, *argv]
    else:
        a += ['--', *argv]
    if claude_auth or codex_auth:
        return Launch(tuple(a), claude_auth=claude_auth, codex_auth=codex_auth)
    return a
