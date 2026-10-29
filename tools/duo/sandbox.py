"""OS-enforced sandbox for duo agent and test processes (bubblewrap + Landlock).

Every implementer, reviewer and test process is started as

    bwrap <view> -- python3 -I -c NETGATE <ports> -- <argv>

The view (kernel-enforced, unprivileged user namespace):
  * the whole filesystem is mounted READ-ONLY; nothing outside the explicit rw binds is writable;
  * $HOME is a job-private directory, rebuilt for every launch, so the real home (Loopn source,
    historical runs and receipts, supervisor v1/v2 state, ~/.codex, ~/.claude settings/hooks/memory,
    other jobs' state) is not visible at all.  The implementer gets no credential FILE: only the
    short-lived Claude access token, via the environment;
  * /run is an empty tmpfs (only the DNS resolver dir is re-exposed), so host Unix sockets such as
    the system D-Bus, snapd or journald are not reachable;
  * /tmp, /dev, /proc and IPC are private; the PID namespace means that when the sandbox's leader
    exits or the supervisor dies (--die-with-parent) the kernel kills EVERY process inside it,
    including ones that called setsid()/setpgid() or double-forked;
  * bwrap sets no_new_privs and drops all capabilities, so setuid programs (sudo, su, pkexec)
    cannot elevate: `sudo` fails inside the sandbox regardless of the sudoers policy;
  * the environment is cleared and rebuilt from an allowlist;
  * network: tests get no network namespace connectivity at all (--unshare-net); agents keep
    the host network but a Landlock ruleset (ABI >= 4) only permits outgoing TCP to the listed
    ports (443 for the Claude/OpenAI APIs, 53 for DNS over TCP).  UDP (DNS) is not restricted by
    Landlock.

Fail closed: if bwrap or Landlock is unavailable the sandboxed launch is refused; there is no
silent fallback to an unsandboxed run.
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

HOME = Path(os.path.expanduser('~'))
BWRAP = '/usr/bin/bwrap'
PYTHON = '/usr/bin/python3'
AGENT_PORTS = (443, 53)
# Host paths hidden from every sandbox even though they are outside $HOME (read-only anyway;
# masked for confidentiality of receipts and frozen inputs).
MASKS = ('/opt/loopn-autopilot-v2', '/var/lib/loopn-dev-a', '/var/lib/loopn-dev-supervisor-v1')
BASE_PATH = f'{HOME}/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'


class SandboxError(RuntimeError):
    """The sandbox cannot be established; the caller must not run the process unsandboxed."""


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


def claude_access_token():
    """(token, seconds_valid) from the operator's Claude credentials, or (None, None)."""
    import time
    try:
        o = json.loads((HOME / '.claude/.credentials.json').read_text())['claudeAiOauth']
        return o['accessToken'], o['expiresAt'] / 1000 - time.time()
    except (OSError, ValueError, KeyError, TypeError):
        return None, None


def available():
    """(ok, reason).  Probes the real facilities rather than trusting version numbers."""
    if not os.access(BWRAP, os.X_OK):
        return False, f'{BWRAP} not found'
    try:
        r = subprocess.run([BWRAP, '--die-with-parent', '--unshare-pid', '--ro-bind', '/', '/', '--dev', '/dev',
                            '--proc', '/proc', '--', PYTHON, '-I', '-c', NETGATE, '443', 'true'],
                           capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f'bwrap probe failed: {exc}'
    if r.returncode != 0:
        return False, f'bwrap/landlock probe failed: {(r.stderr or r.stdout).strip()[:300]}'
    return True, 'ok'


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
        # No credentials file at all: the supervisor passes only the short-lived ACCESS token
        # (CLAUDE_CODE_OAUTH_TOKEN, see claude_access_token()); the refresh token never enters the
        # sandbox, so the agent cannot rotate or revoke the operator's stored login with it.
    elif role == 'reviewer':
        cx = home / '.codex'
        cx.mkdir(exist_ok=True, mode=0o700)
        real = HOME / '.codex/auth.json'
        if real.is_file():
            _placeholder(cx / 'auth.json')
            # Writable FILE bind so an in-place token refresh reaches the real file.  The reviewer's
            # tool commands run inside Codex's own read-only sandbox in addition to this one.
            args += ['--bind', str(real), str(HOME / '.codex/auth.json')]
    return home, args


def wrap(argv, *, role, cwd, sandbox_root, rw=(), ro=(), env=None, network=None):
    """Return the bwrap argv that runs `argv` sandboxed.

    role: 'implementer' | 'reviewer' | 'tests'.  rw: paths writable inside (the workspace and the
    agent's output dir).  ro: extra read-only paths (e.g. a test fixture).  network: None = role
    default (agents: TCP 443/53 only; tests: none).
    """
    if role not in ('implementer', 'reviewer', 'tests'):
        raise SandboxError(f'unknown sandbox role {role!r}')
    if network is None:
        network = role != 'tests'
    home, home_args = prepare_home(sandbox_root, role)
    a = [BWRAP, '--die-with-parent', '--unshare-pid', '--unshare-ipc', '--unshare-uts', '--new-session',
         '--ro-bind', '/', '/', '--dev', '/dev', '--proc', '/proc', '--tmpfs', '/tmp',
         '--bind', str(home), str(HOME)]
    # Host runtime sockets (system D-Bus, snapd, journald, user buses, ...) are not reachable: a
    # read-only mount does not stop connect() on a Unix socket, so /run is replaced by an empty
    # tmpfs and only the resolver directory that /etc/resolv.conf points into is re-exposed.
    a += ['--tmpfs', '/run']
    if os.path.isdir('/run/systemd/resolve'):
        a += ['--ro-bind', '/run/systemd/resolve', '/run/systemd/resolve']
    for m in MASKS:
        if os.path.isdir(m):
            a += ['--tmpfs', m]
    local = HOME / '.local'
    if local.is_dir():
        a += ['--ro-bind', str(local), str(local)]          # agent CLIs, read-only
        a += ['--tmpfs', str(local / 'state')]              # CLI lock files
    a += home_args
    for p in ro:
        a += ['--ro-bind', str(p), str(p)]
    for p in rw:
        a += ['--bind', str(p), str(p)]
    if not network:
        a += ['--unshare-net']
    base_env = {'PATH': BASE_PATH, 'HOME': str(HOME), 'USER': os.environ.get('USER', 'loopnagent'),
                'LOGNAME': os.environ.get('LOGNAME', 'loopnagent'), 'LANG': os.environ.get('LANG', 'C.UTF-8'),
                'TERM': 'dumb', 'SHELL': '/bin/bash', 'TMPDIR': '/tmp', 'LOOPN_DUO_SANDBOX': role,
                'DISABLE_AUTOUPDATER': '1', 'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC': '1'}
    base_env.update(env or {})
    a += ['--clearenv']
    for k, v in sorted(base_env.items()):
        a += ['--setenv', k, str(v)]
    a += ['--chdir', str(cwd)]
    ports = ','.join(str(p) for p in AGENT_PORTS) if network else ''
    if network:
        a += ['--', PYTHON, '-I', '-c', NETGATE, ports, *argv]
    else:
        a += ['--', *argv]
    return a
