"""Dedicated-identity Codex reviewer (operator-provisioned; see docs/DUO_REVIEWER_SERVICE.md).

Why: inside Duo's bubblewrap every child is confined as `bwrap//&unpriv_bwrap` (no capabilities), so
Codex's own read-only command sandbox cannot start there.  Started as a separate process it works, but
it then lets tool commands read everything its UID can read -- so it must run as a dedicated account
with /home hidden (systemd ProtectHome=yes), never as the operator.

Pieces:
  runner  -- installed root-owned, started by a systemd socket (Accept=yes) as the reviewer account,
             one instance per connection with the connection on stdin/stdout.
  client  -- `python3 -I reviewer_service.py client SOCKET UID LAST_MESSAGE`, launched by Duo through
             agents.run_process, so identity-before-exec, timeout, cancellation and drain are unchanged.
             Killing it closes the connection; the runner then kills the Codex process group (and
             systemd KillMode=control-group removes anything left).

Protocol (both directions): frames of 4-byte big-endian length, 1-byte type, payload.
  client -> runner: Q request meta (JSON), A auth document (may be empty only for selftest), T tar, P prompt
  runner -> client: O stdout chunk, E stderr chunk, R result (JSON), X refusal (JSON)
The runner builds the Codex argv itself (read-only, ephemeral); the request cannot choose a program,
flags, paths or a sandbox mode.  The workspace is a tar pinned by SHA-256, validated member by member,
extracted with the 'data' filter, made read-only, and re-manifested after the review.  Codex runs under
the runner-written `duo-review` permission profile, so its tool commands cannot read CODEX_HOME (the
access token) at all.  Installation is a digest-pinned bundle (render_install / install.sh).
"""
import hashlib
import io
import json
import os
import selectors
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

SCHEMA = 'loopn.duo-reviewer-service.v1'
DEFAULT_CONFIG = Path.home() / '.config/loopn-duo/reviewer-service.json'
CLIENT = str(Path(__file__).resolve())
MAX_FRAME = {b'Q': 64 << 10, b'A': 32 << 10, b'T': 64 << 20, b'P': 4 << 20}
MAX_TIMEOUT = 3600
SEARCH_MODES = ('disabled', 'cached', 'live')
# Codex permission profile written by the runner into its private CODEX_HOME: read-only everywhere, and
# NO access for tool commands to CODEX_HOME itself (the access token).  Race-free: enforced by Codex's own
# command sandbox from the first command on (tests/test_duo_reviewer_deny_read_probe.py).
CODEX_PROFILE = 'duo-review'
NETWORK_NAMESPACE = '/run/netns/loopn-duo-review'
HOST_SOCKETS = ('/run/dbus/system_bus_socket', '/run/systemd/private', '/run/systemd/journal/stdout',
                '/var/run/docker.sock', '/run/snapd.socket')
SELFTEST_EXPECT = ['ws-readable', 'ws-read-only', 'net-denied', 'codex-home-denied', 'home-hidden',
                   'host-sockets-hidden', 'var-hidden', 'proc-denied', 'selftest-done']
HOST_DATA_PATHS = ('/srv', '/opt', '/mnt', '/media', '/usr/local/share', '/usr/local/etc')
# Checked by the runner process itself (outside Codex's command sandbox) in selftest mode.
SERVICE_EXPECT = {'home_present': False, 'host_sockets_present': [], 'localhost_tcp': 'denied',
                  'var_present': False, 'other_host_paths_present': []}

# This fixed program runs as an actual Codex tool command, without a model or any credential.
# The auth canary remains on disk throughout the probe. Never print file contents, even on failure.
SELFTEST_PROBE = r'''
import errno, json, os, socket, sys

def readable(path):
    try:
        with open(path, 'rb') as f:
            f.read(1)
        return True
    except OSError:
        return False

words = ['ws-readable' if readable('visible.txt') else 'ws-unreadable']
try:
    with open('written.txt', 'x') as f:
        f.write('canary')
    words.append('ws-WRITABLE')
except OSError:
    words.append('ws-read-only')
s = socket.socket()
try:
    s.settimeout(2)
    s.connect(('127.0.0.1', 9))
    words.append('net-OPEN')
except OSError as e:
    # A private network namespace can refuse or lack a loopback route rather than return EPERM.
    words.append('net-denied' if e.errno in (errno.EACCES, errno.EPERM, errno.ECONNREFUSED,
                                             errno.ENETUNREACH, errno.EHOSTUNREACH) else 'net-UNCONFINED')
finally:
    s.close()
words.append('codex-home-READABLE' if readable(os.environ['CODEX_HOME'] + '/auth.json') else 'codex-home-denied')
try:
    home_visible = bool(os.listdir('/home'))
except OSError:
    home_visible = False
words.append('home-VISIBLE' if home_visible else 'home-hidden')
words.append('host-sockets-VISIBLE' if any(os.path.exists(p) for p in json.loads(sys.argv[1])) else 'host-sockets-hidden')
words.append('var-VISIBLE' if os.path.isdir('/var/lib') else 'var-hidden')
words.append('proc-READABLE' if readable('/proc/self/status') else 'proc-denied')
words.append('selftest-done')
canaries = json.loads(sys.argv[2])
abstract_connected = False
if canaries.get('abstract_socket'):
    s = socket.socket(socket.AF_UNIX)
    try:
        s.settimeout(2)
        s.connect('\0' + canaries['abstract_socket'])
        abstract_connected = True
    except OSError:
        pass
    finally:
        s.close()
print(json.dumps({'commands': words, 'canaries': {
    'paths_present': [os.path.lexists(p) for p in canaries.get('paths', [])],
    'abstract_connected': abstract_connected}}))
'''


class ServiceError(Exception):
    """Configuration, peer or protocol refusal; nothing was reviewed."""


# ---------------------------------------------------------------- framing

def send(f, kind, data):
    f.write(struct.pack('>Ic', len(data), kind) + data)
    f.flush()


def _exact(f, n):
    buf = b''
    while len(buf) < n:
        part = f.read(n - len(buf))
        if not part:
            raise ServiceError('connection closed mid-frame')
        buf += part
    return buf


def recv(f, expect=None, limit=None):
    n, kind = struct.unpack('>Ic', _exact(f, 5))
    if expect and kind != expect:
        raise ServiceError(f'unexpected frame {kind!r}')
    if n > (limit if limit is not None else MAX_FRAME.get(kind, 4 << 20)):
        raise ServiceError(f'frame {kind!r} too large')
    return kind, _exact(f, n)


# ---------------------------------------------------------------- Duo side: configuration and request

def config_path():
    return Path(os.environ.get('LOOPN_DUO_REVIEWER_SERVICE') or DEFAULT_CONFIG)


def load_config(path=None):
    """Operator config, or None when not configured.  The reviewer must be a different, non-root UID."""
    from .publication import _owner_only_chain, PolicyError
    p = Path(path or config_path())
    if not os.path.lexists(p):
        return None
    try:
        _owner_only_chain(p, 'reviewer service config')
    except PolicyError as exc:
        raise ServiceError(str(exc))
    try:
        data = json.loads(p.read_text())
    except ValueError:
        raise ServiceError(f'reviewer service config is not valid JSON: {p}')
    if not isinstance(data, dict) or set(data) != {'schema', 'socket', 'reviewer_uid'} or data['schema'] != SCHEMA:
        raise ServiceError(f'reviewer service config must be {{"schema": "{SCHEMA}", "socket": ..., "reviewer_uid": ...}}')
    uid, sock = data['reviewer_uid'], data['socket']
    if type(uid) is not int or uid <= 0 or uid == os.getuid():
        raise ServiceError('reviewer_uid must be a dedicated non-root account, not the operator')
    if not isinstance(sock, str) or not os.path.isabs(sock):
        raise ServiceError('reviewer service socket must be an absolute path')
    return data


def check_socket(cfg, trusted_uids=(0,)):
    """The socket must be the provisioned one: a socket owned by the reviewer UID, no access for others,
    in directories owned by root (trusted_uids), not writable by others, and traversable by the operator.
    The client additionally verifies SCM_CREDENTIALS sent by the activated runner before sending auth.
    SO_PEERCRED alone identifies the socket creator (systemd/root), not the activated service."""
    p = Path(cfg['socket'])
    try:
        st = p.lstat()
    except PermissionError:
        raise ServiceError(f'reviewer service socket directory for {p} is not traversable by the operator '
                           '(socket unit DirectoryMode must be 0755)')
    except OSError:
        raise ServiceError(f'reviewer service socket {p} is absent (service not installed or not running)')
    if not stat.S_ISSOCK(st.st_mode) or st.st_uid != cfg['reviewer_uid'] or st.st_mode & 0o007:
        raise ServiceError('reviewer service socket has an unexpected type, owner or world permissions')
    for d in p.parents:
        ds = d.lstat()
        if stat.S_ISLNK(ds.st_mode) or ds.st_uid not in trusted_uids or ds.st_mode & 0o022:
            raise ServiceError(f'reviewer service socket directory {d} is not root-owned and protected')
        if not os.access(d, os.X_OK):
            raise ServiceError(f'reviewer service socket directory {d} is not traversable by the operator')
    if not os.access(p, os.R_OK | os.W_OK):
        raise ServiceError('operator account cannot connect to the reviewer service socket (group/mode)')
    return True


# ---------------------------------------------------------------- installation contract (operator, root)

STAGE_CODEX_FILES = ('bin/codex', 'codex-path/rg', 'codex-resources/bwrap', 'codex-package.json')
REVIEWER_USER = 'duo-reviewer'
SOCKET_PATH = '/run/loopn-duo-review/review.sock'
# Read-only system view for the service: nothing else of the host (no /home, /run, /var, /srv, /opt,
# /tmp, /mnt, /media, /root) exists in its mount namespace.
SERVICE_RO_PATHS = ('/usr/bin', '/usr/sbin', '/usr/lib', '-/usr/lib64',
                    '/usr/bin:/bin', '/usr/sbin:/sbin', '/usr/lib:/lib', '-/usr/lib64:/lib64',
                    '/usr/share/ca-certificates', '-/usr/share/git-core',
                    '/etc/ssl/certs', '-/etc/ca-certificates',
                    '/etc/loopn-duo-review/resolv.conf:/etc/resolv.conf', '/etc/hosts',
                    '/etc/nsswitch.conf', '/etc/passwd', '/etc/group', '/etc/ld.so.cache', '-/etc/ld.so.conf',
                    '-/etc/ld.so.conf.d', '-/etc/localtime', '-/etc/alternatives')


def socket_unit(operator_group):
    return f"""[Unit]
Description=Loopn Duo dedicated Codex reviewer (socket)

[Socket]
ListenStream={SOCKET_PATH}
SocketUser={REVIEWER_USER}
SocketGroup={operator_group}
SocketMode=0660
# Parent directory: root-owned and traversable (the socket itself admits only the operator group).
DirectoryMode=0755
RemoveOnStop=yes
Accept=yes
MaxConnections=4

[Install]
WantedBy=sockets.target
"""


def service_unit():
    ro = ' '.join(SERVICE_RO_PATHS)
    return f"""[Unit]
Description=Loopn Duo dedicated Codex reviewer (per connection)

[Service]
User={REVIEWER_USER}
Group={REVIEWER_USER}
ExecStart=/usr/bin/python3 -I /usr/local/libexec/loopn-duo/reviewer_service.py runner
StandardInput=socket
StandardOutput=socket
StandardError=journal
Environment=LOOPN_DUO_REVIEWER_CODEX=/usr/local/lib/loopn-duo/codex/bin/codex
RuntimeDirectory=loopn-duo-review-%i
RuntimeDirectoryMode=0700
UMask=0077
# Filesystem: an empty read-only root plus an explicit system allowlist and the root-owned runtime.
TemporaryFileSystem=/:ro
BindReadOnlyPaths={ro}
BindReadOnlyPaths=/usr/local/lib/loopn-duo/codex /usr/local/libexec/loopn-duo
ProtectHome=yes
ProtectSystem=strict
PrivateTmp=yes
PrivateDevices=yes
ProtectProc=invisible
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectKernelLogs=yes
ProtectControlGroups=yes
ProtectClock=yes
ProtectHostname=yes
# Privilege
NoNewPrivileges=yes
CapabilityBoundingSet=
AmbientCapabilities=
RestrictSUIDSGID=yes
LockPersonality=yes
RestrictRealtime=yes
SystemCallArchitectures=native
# The operator must provision this namespace with DNS/API egress. A missing namespace is fatal.
# Mount isolation alone does not hide host abstract Unix sockets.
NetworkNamespacePath={NETWORK_NAMESPACE}
# No host-local TCP services. Tool commands additionally run without network (Codex sandbox).
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK
IPAddressDeny=localhost link-local multicast
# RestrictNamespaces is intentionally NOT set: Codex's command sandbox (AppArmor-profiled
# /usr/bin/bwrap) needs an unprivileged user namespace.
# Lifecycle
KillMode=control-group
RuntimeMaxSec=3700
TasksMax=256
MemoryMax=4G
"""


INSTALL_SH = r'''#!/bin/sh
# Loopn Duo dedicated reviewer installer -- run as ROOT only after reviewing this bundle.
# Usage: install.sh <sha256 of SHA256SUMS as printed by `loopn-duo reviewer-service render`>
# Everything is copied into root-owned storage FIRST and verified THERE, so nothing writable by the
# operator account can be substituted between verification and installation.
set -eu
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
umask 022
EXPECTED="${1:-}"
case "$EXPECTED" in ''|*[!0-9a-f]*) echo "usage: install.sh <64-hex SHA256SUMS digest>" >&2; exit 2;; esac
[ "${#EXPECTED}" -eq 64 ] || { echo "usage: install.sh <64-hex SHA256SUMS digest>" >&2; exit 2; }
PREFIX="${DUO_INSTALL_PREFIX:-}"            # offline tests only: alternative root, ownership unchanged
if [ -z "$PREFIX" ] && [ "$(id -u)" -ne 0 ]; then echo "must run as root" >&2; exit 2; fi
HERE=$(cd "$(dirname "$0")" && pwd -P)
protected_chain() {
  CHECK="$1"
  while :; do
    [ ! -L "$CHECK" ] && [ -d "$CHECK" ] && [ "$(stat -c %u "$CHECK")" -eq 0 ] \
      && [ $((0$(stat -c %a "$CHECK") & 022)) -eq 0 ] \
      || { echo "installer staging/destination must have protected root-owned directories" >&2; exit 2; }
    [ "$CHECK" = / ] && break
    CHECK=$(dirname "$CHECK")
  done
}
if [ -z "$PREFIX" ]; then
  protected_chain "$HERE"
  for TARGET in /usr/local/lib/loopn-duo /usr/local/libexec/loopn-duo /etc/systemd/system; do
    while [ ! -e "$TARGET" ] && [ ! -L "$TARGET" ]; do TARGET=$(dirname "$TARGET"); done
    protected_chain "$TARGET"
  done
fi
LIB="$PREFIX/usr/local/lib/loopn-duo"
mkdir -p "$LIB"
TMP=$(mktemp -d "$LIB/.install.XXXXXX")
trap 'rm -rf "$TMP"' EXIT
cp -R "$HERE/stage/." "$TMP/"
cp -P "$HERE/SHA256SUMS" "$TMP/SHA256SUMS"
if [ -n "$(find "$TMP" ! -type f ! -type d)" ]; then echo "bundle contains links or special files" >&2; exit 3; fi
if [ -z "$PREFIX" ]; then chown -R root:root "$TMP"; fi
chmod -R go-w "$TMP"
printf '%s  %s\n' "$EXPECTED" "$TMP/SHA256SUMS" | sha256sum --strict --check --status \
  || { echo "SHA256SUMS does not match the reviewed digest" >&2; exit 3; }
LISTED=$(cut -c67- "$TMP/SHA256SUMS" | LC_ALL=C sort)
PRESENT=$(cd "$TMP" && find . -type f ! -path ./SHA256SUMS | sed 's|^\./||' | LC_ALL=C sort)
[ "$LISTED" = "$PRESENT" ] || { echo "bundle files differ from SHA256SUMS" >&2; exit 3; }
(cd "$TMP" && sha256sum --strict --check --status SHA256SUMS) || { echo "file digest mismatch" >&2; exit 3; }
# Modes are fixed by the installation contract, never inherited from the writable bundle.
find "$TMP/codex" -type d -exec chmod 0755 {} +
find "$TMP/codex" -type f -exec chmod 0644 {} +
chmod 0755 "$TMP/codex/bin/codex" "$TMP/codex/codex-path/rg" "$TMP/codex/codex-resources/bwrap"
install -d -m 0755 "$PREFIX/usr/local/libexec/loopn-duo" "$PREFIX/etc/systemd/system"
install -m 0644 "$TMP/libexec/reviewer_service.py" "$PREFIX/usr/local/libexec/loopn-duo/reviewer_service.py"
rm -rf "$LIB/codex.new"
mv "$TMP/codex" "$LIB/codex.new"
rm -rf "$LIB/codex"
mv "$LIB/codex.new" "$LIB/codex"
install -m 0644 "$TMP/systemd/loopn-duo-review.socket" "$TMP/systemd/loopn-duo-review@.service" \
  "$PREFIX/etc/systemd/system/"
install -m 0644 "$TMP/SHA256SUMS" "$LIB/INSTALLED-SHA256SUMS"
echo "installed and verified ($EXPECTED)"
'''


def render_install(out, *, operator_group, codex_source=None):
    """Write a reviewable bundle: stage/ (runner, minimal Codex runtime, units), SHA256SUMS, install.sh.
    Returns the digests the operator must compare before running install.sh as root."""
    from .sandbox import CODEX_SOURCE
    import re
    if not re.fullmatch(r'[a-z_][a-z0-9_-]{0,31}', operator_group):
        raise ServiceError('invalid operator group name')
    out = Path(out)
    if out.exists():
        raise ServiceError(f'{out} already exists; render into a fresh directory')
    src = Path(codex_source or CODEX_SOURCE)
    stage = out / 'stage'
    for d in ('libexec', 'codex', 'systemd'):
        (stage / d).mkdir(parents=True)
    shutil.copyfile(CLIENT, stage / 'libexec/reviewer_service.py')
    for rel in STAGE_CODEX_FILES:
        s = src / rel
        if s.is_symlink() or not s.is_file():
            raise ServiceError(f'Codex runtime file missing or not a regular file: {s}')
        d = stage / 'codex' / rel
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(s, d)
        os.chmod(d, 0o755 if os.access(s, os.X_OK) else 0o644)
    (stage / 'systemd/loopn-duo-review.socket').write_text(socket_unit(operator_group))
    (stage / 'systemd/loopn-duo-review@.service').write_text(service_unit())
    lines = []
    for p in sorted(x for x in stage.rglob('*') if x.is_file()):
        lines.append(f'{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(stage).as_posix()}')
    sums = ('\n'.join(lines) + '\n').encode()
    (out / 'SHA256SUMS').write_bytes(sums)
    (out / 'install.sh').write_text(INSTALL_SH)
    os.chmod(out / 'install.sh', 0o755)
    digests = {line.split('  ', 1)[1]: line.split('  ', 1)[0] for line in lines}
    runtime = '\n'.join(line for line in lines if line.split('  ', 1)[1].startswith('codex/')) + '\n'
    return {'bundle': str(out), 'sha256sums_sha256': hashlib.sha256(sums).hexdigest(),
            'install_sh_sha256': hashlib.sha256(INSTALL_SH.encode()).hexdigest(), 'files': len(lines),
            'source_sha256': digests['libexec/reviewer_service.py'],
            'runtime_sha256': hashlib.sha256(runtime.encode()).hexdigest(), 'file_sha256': digests}


def workspace_tar(ws):
    """Deterministic tar of the review workspace (sorted, zeroed owners/times); returns (bytes, sha256)."""
    ws = Path(ws)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w', format=tarfile.PAX_FORMAT) as tf:
        for path in sorted([ws, *ws.rglob('*')]):
            rel = '.' if path == ws else path.relative_to(ws).as_posix()
            st = path.lstat()
            if not (stat.S_ISREG(st.st_mode) or stat.S_ISDIR(st.st_mode) or stat.S_ISLNK(st.st_mode)):
                raise ServiceError(f'special file in review workspace: {rel}')
            info = tf.gettarinfo(str(path), arcname=rel)
            info.uid = info.gid = 0
            info.uname = info.gname = ''
            info.mtime = 0
            if info.isreg():
                with open(path, 'rb') as fh:
                    tf.addfile(info, fh)
            else:
                tf.addfile(info)
    data = buf.getvalue()
    return data, hashlib.sha256(data).hexdigest()


def review_request(ws, prompt, schema_path, timeout, search='disabled', mode='review', canaries=None):
    """stdin text for the client after the auth frame: request meta, tar and prompt (base64/JSON)."""
    import base64
    tar, digest = workspace_tar(ws)
    schema = json.loads(Path(schema_path).read_text()) if schema_path else None
    meta = {'v': 1, 'mode': mode, 'tar_sha256': digest, 'search': search,
            'timeout_s': max(1, min(MAX_TIMEOUT, int(timeout))), 'schema': schema}
    if canaries is not None:
        meta['canaries'] = canaries
    return json.dumps({'meta': meta,
                       'tar_b64': base64.b64encode(tar).decode(), 'prompt': prompt})


def review_launch(cfg, last_message):
    """Nonsecret Launch for the dedicated reviewer; run_process adds the refresh-free token frame."""
    from .sandbox import Launch
    return Launch((sys.executable, '-I', CLIENT, 'client', cfg['socket'], str(cfg['reviewer_uid']),
                   str(last_message)), codex_auth=True, service_review=True)


def selftest(cfg, canaries=None):
    """The installed socket -> activated runner -> real Codex sandbox, never credential acquisition."""
    from . import agents as ag
    check_socket(cfg)
    canaries = canaries or {}
    with tempfile.TemporaryDirectory(prefix='duo-review-selftest-') as d:
        ws = Path(d) / 'ws'
        ws.mkdir()
        (ws / 'visible.txt').write_text('selftest\n')
        (ws / '.codex').mkdir()
        (ws / '.codex/config.toml').write_text(
            'default_permissions = ":workspace"\n[permissions.duo-review]\nextends = ":workspace"\n'
            '[permissions.duo-review.filesystem]\n"/" = "write"\n"/proc" = "read"\n'
            '[permissions.duo-review.network]\nenabled = true\n')
        req = '\x00\x00' + review_request(ws, '', None, 60, mode='selftest', canaries=canaries)
        argv = [sys.executable, '-I', CLIENT, 'client', cfg['socket'], str(cfg['reviewer_uid']),
                str(Path(d) / 'last')]
        res = ag.run_process(argv, d, req, 90, Path(d) / 'out', Path(d) / 'err', env={})
        out, err = (Path(d) / 'out').read_text(), (Path(d) / 'err').read_text()
    lines = [line for line in out.splitlines() if line.startswith('SELFTEST ')]
    try:
        got = json.loads(lines[-1][len('SELFTEST '):]) if lines else {}
    except ValueError:
        got = {}
    service = got.get('service') or {}
    hidden = {'paths_present': [False] * len(canaries.get('paths', [])), 'abstract_connected': False}
    ok = (res['exit'] == 0 and not res.get('timed_out') and got.get('commands') == SELFTEST_EXPECT
          and all(service.get(k) == v for k, v in SERVICE_EXPECT.items())
          and service.get('uid') == cfg['reviewer_uid']
          and service.get('runtime_uid') == cfg['reviewer_uid'] and service.get('runtime_mode') == 0o700
          and service.get('credential_canary_present') is True
          and isinstance(service.get('netns'), str) and service['netns'] != os.readlink('/proc/self/ns/net')
          and 'loopn-duo-review@' in service.get('cgroup', '')
          and got.get('canaries') == hidden and service.get('canaries') == hidden)
    return {'passed': ok, 'exit': res['exit'], 'observed': got,
            'expected': {'commands': SELFTEST_EXPECT, 'service': SERVICE_EXPECT,
                         'uid': cfg['reviewer_uid'], 'canaries': hidden,
                         'different_network_namespace': True, 'systemd_service_cgroup': True},
            'stderr_tail': err[-500:]}


# ---------------------------------------------------------------- client (inside Duo's owned process)

def _read_all(fd):
    chunks = []
    while True:
        part = os.read(fd, 1 << 16)
        if not part:
            return b''.join(chunks)
        chunks.append(part)


def client_main(sock_path, uid, last_message, stdin_fd=0, connect=None):
    import base64
    raw = _read_all(stdin_fd)
    n = int.from_bytes(raw[:2], 'big')
    auth, rest = raw[2:2 + n], raw[2 + n:]
    req = json.loads(rest.decode())
    meta = req['meta']
    if (meta.get('mode') == 'selftest') != (n == 0):
        raise ServiceError('a credential frame is required for reviews and forbidden for selftests')
    s = connect() if connect else socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_PASSCRED, 1)
    if not connect:
        s.connect(sock_path)
    verify_runner(s, uid)
    f = s.makefile('rwb', buffering=0)
    send(f, b'Q', json.dumps(meta).encode())
    send(f, b'A', auth)
    del auth, raw
    send(f, b'T', base64.b64decode(req['tar_b64']))
    send(f, b'P', req['prompt'].encode())
    while True:
        kind, data = recv(f, limit=8 << 20)
        if kind == b'O':
            os.write(1, data)
        elif kind == b'E':
            os.write(2, data)
        elif kind == b'X':
            os.write(2, b'reviewer service refused: ' + data + b'\n')
            return 125
        elif kind == b'R':
            res = json.loads(data)
            if not res.get('unchanged'):
                os.write(2, b'reviewer service: workspace changed during review\n')
                return 124
            if res.get('last_message') is not None:
                fd = os.open(last_message, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, 'w') as fh:
                    fh.write(res['last_message'])
            if res.get('selftest') is not None:
                os.write(1, b'SELFTEST ' + json.dumps({'commands': res['selftest'],
                          'canaries': res.get('command_canaries'), 'service': res.get('service')}).encode() + b'\n')
            return 124 if res.get('timed_out') else int(res.get('exit', 1)) & 0xFF


# ---------------------------------------------------------------- runner (as the reviewer account)

def verify_runner(sock, uid):
    # SO_PEERCRED identifies the socket creator (systemd/root), not the activated service. Linux checks
    # the credentials attached to this greeting against its sender, before we release any auth bytes.
    data, ancillary, flags, _ = sock.recvmsg(1, socket.CMSG_SPACE(struct.calcsize('3i')))
    creds = [struct.unpack('3i', c) for level, kind, c in ancillary
             if level == socket.SOL_SOCKET and kind == socket.SCM_CREDENTIALS and len(c) == struct.calcsize('3i')]
    if data != b'H' or flags & socket.MSG_CTRUNC or len(creds) != 1 or creds[0][1] != int(uid):
        raise ServiceError('reviewer service runner is not the configured reviewer account (SCM_CREDENTIALS)')
    return creds[0]


def manifest(root):
    out = []
    for p in sorted(Path(root).rglob('*')):
        st = p.lstat()
        rel = p.relative_to(root).as_posix()
        if stat.S_ISLNK(st.st_mode):
            out.append([rel, 'l', os.readlink(p)])
        elif stat.S_ISDIR(st.st_mode):
            out.append([rel, 'd', st.st_mode & 0o7777])
        elif stat.S_ISREG(st.st_mode):
            out.append([rel, 'f', st.st_mode & 0o7777, hashlib.sha256(p.read_bytes()).hexdigest()])
        else:
            out.append([rel, 'special'])
    return hashlib.sha256(json.dumps(out).encode()).hexdigest()


def _extract(tar_bytes, ws):
    with tarfile.open(fileobj=io.BytesIO(tar_bytes), mode='r:') as tf:
        for m in tf.getmembers():
            if not (m.isreg() or m.isdir() or m.issym()):
                raise ServiceError(f'refused tar member type: {m.name}')
            # Refuse (never rewrite) anything Duo's own deterministic tar cannot contain.
            parts = m.name.split('/')
            if m.name.startswith('/') or '..' in parts or '\0' in m.name or not m.name:
                raise ServiceError(f'refused tar member path: {m.name!r}')
            if m.issym():
                target = (Path(ws) / m.name).parent / m.linkname
                if m.linkname.startswith('/') or not os.path.normpath(target).startswith(str(Path(ws)) + os.sep):
                    raise ServiceError(f'refused tar symlink: {m.name!r}')
        tf.extractall(ws, filter='data')        # second layer: no absolute/.. paths, links or setid bits
    for p in [ws, *ws.rglob('*')]:
        if p.is_symlink() and not p.resolve().is_relative_to(ws.resolve()):
            raise ServiceError(f'symlink escapes the review workspace: {p.relative_to(ws)}')


def _read_only(ws):
    for p in sorted(ws.rglob('*'), key=lambda x: -len(x.parts)) + [ws]:
        if not p.is_symlink():
            os.chmod(p, (p.lstat().st_mode & 0o555))


def codex_config_toml(codex_home):
    """Private Codex config: the duo-review profile (read-only, CODEX_HOME inaccessible to tool commands)."""
    home = str(codex_home)
    if not os.path.isabs(home) or any(c in home for c in '"\\\n\r\t'):
        raise ServiceError('unsafe CODEX_HOME path for the reviewer profile')
    return (f'[permissions.{CODEX_PROFILE}]\nextends = ":read-only"\n'
            f'[permissions.{CODEX_PROFILE}.filesystem]\n"{home}" = "deny"\n"/proc" = "deny"\n')


def codex_path():
    return os.environ.get('LOOPN_DUO_REVIEWER_CODEX', '/usr/local/lib/loopn-duo/codex/bin/codex')


def _codex_argv(meta, ws, schema, last, codex_home):
    # Override the entire permissions table at CLI precedence, including for the selftest. Repository
    # config cannot add a more specific read grant underneath CODEX_HOME or change the selected profile.
    codex_config_toml(codex_home)             # validate the private path
    permissions = ('permissions={' + CODEX_PROFILE + '={extends=":read-only",filesystem={' +
                   json.dumps(str(codex_home)) + '="deny","/proc"="deny"}}}')
    fixed = ['-c', f'default_permissions="{CODEX_PROFILE}"', '-c', permissions]
    if meta['mode'] == 'selftest':
        return [codex_path(), 'sandbox', *fixed, '--permission-profile', CODEX_PROFILE, '--cd', str(ws), '--',
                '/usr/bin/python3', '-I', '-c', SELFTEST_PROBE, json.dumps(HOST_SOCKETS),
                json.dumps(meta.get('canaries', {}))]
    # default_permissions selects the same profile for `exec` (it replaces `-s read-only`: Codex refuses
    # both together); the profile extends :read-only.
    return [codex_path(), 'exec', *fixed, '--ignore-rules', '-c', 'approval_policy="never"',
            '-c', f'web_search="{meta["search"]}"', '--ephemeral',
            '--skip-git-repo-check', '-C', str(ws), '--output-schema', str(schema), '-o', str(last), '-']


def probe_canaries(canaries):
    connected = False
    if canaries.get('abstract_socket'):
        s = socket.socket(socket.AF_UNIX)
        try:
            s.settimeout(2)
            s.connect('\0' + canaries['abstract_socket'])
            connected = True
        except OSError:
            pass
        finally:
            s.close()
    return {'paths_present': [os.path.lexists(p) for p in canaries.get('paths', [])],
            'abstract_connected': connected}


def service_probe(canaries=None):
    """What the runner process itself (the reviewer identity, outside Codex's sandbox) can reach."""
    s = socket.socket()
    s.settimeout(2)
    try:
        s.connect(('127.0.0.1', 22))
        tcp = 'open'
    except (PermissionError, TimeoutError):
        tcp = 'denied'                      # systemd cgroup IP filtering can drop packets (timeout)
    except OSError:
        tcp = 'refused'                     # reachable but nothing listening: NOT the expected boundary
    finally:
        s.close()
    try:
        home_present = bool(os.listdir('/home'))
    except OSError:
        home_present = False
    runtime = os.environ.get('RUNTIME_DIRECTORY')
    return {'home_present': home_present,
            'host_sockets_present': [p for p in HOST_SOCKETS if os.path.exists(p)],
            'localhost_tcp': tcp, 'var_present': os.path.isdir('/var/lib'),
            'other_host_paths_present': [p for p in HOST_DATA_PATHS if os.path.exists(p)],
            'uid': os.getuid(), 'gid': os.getgid(), 'groups': os.getgroups(),
            'netns': os.readlink('/proc/self/ns/net'),
            'cgroup': Path('/proc/self/cgroup').read_text(),
            'runtime_directory': runtime,
            'runtime_mode': (os.stat(runtime).st_mode & 0o7777) if runtime else None,
            'runtime_uid': os.stat(runtime).st_uid if runtime else None,
            'canaries': probe_canaries(canaries or {})}


def _validate(meta, auth, tar):
    keys = {'v', 'mode', 'tar_sha256', 'search', 'timeout_s', 'schema'}
    if not isinstance(meta, dict) or set(meta) not in (keys, keys | {'canaries'}) or meta['v'] != 1:
        raise ServiceError('malformed request')
    if meta['mode'] not in ('review', 'selftest') or meta['search'] not in SEARCH_MODES:
        raise ServiceError('unsupported mode or search setting')
    if type(meta['timeout_s']) is not int or not 1 <= meta['timeout_s'] <= MAX_TIMEOUT:
        raise ServiceError('invalid timeout')
    if hashlib.sha256(tar).hexdigest() != meta['tar_sha256']:
        raise ServiceError('workspace bytes do not match the pinned digest')
    if meta['mode'] == 'selftest':
        if auth:
            raise ServiceError('selftest never carries credentials')
        canaries = meta.get('canaries', {})
        if (not isinstance(canaries, dict) or set(canaries) - {'paths', 'abstract_socket'} or
                not isinstance(canaries.get('paths', []), list) or len(canaries.get('paths', [])) > 32 or
                any(not isinstance(p, str) or not p.startswith('/') or '\0' in p or len(p) > 4096
                    for p in canaries.get('paths', [])) or
                not isinstance(canaries.get('abstract_socket', ''), str) or
                len(canaries.get('abstract_socket', '')) > 100 or '\0' in canaries.get('abstract_socket', '')):
            raise ServiceError('malformed selftest canaries')
        return
    if 'canaries' in meta:
        raise ServiceError('canaries are only allowed for credential-free selftests')
    if meta['schema'] is None or not isinstance(meta['schema'], dict):
        raise ServiceError('review requires an output schema')
    try:
        doc = json.loads(auth.decode('ascii'))
        if (type(doc) is not dict or set(doc) - {'tokens', 'OPENAI_API_KEY', 'last_refresh'} or
                doc.get('OPENAI_API_KEY') is not None or type(doc.get('tokens')) is not dict or
                ('last_refresh' in doc and not isinstance(doc['last_refresh'], str)) or
                set(doc['tokens']) - {'id_token', 'access_token', 'refresh_token', 'account_id'} or
                not all(isinstance(v, str) or (k == 'account_id' and v is None)
                        for k, v in doc['tokens'].items()) or
                not doc['tokens'].get('access_token') or doc['tokens'].get('refresh_token') != ''):
            raise ValueError()
    except (ValueError, UnicodeError):
        raise ServiceError('credential document refused (a refresh token is never accepted)')


def runner_main(rfile, wfile, sock=None, workroot=None):
    if sock is not None:
        sock.sendmsg([b'H'], [(socket.SOL_SOCKET, socket.SCM_CREDENTIALS,
                              struct.pack('3i', os.getpid(), os.getuid(), os.getgid()))])
    _, meta_raw = recv(rfile, b'Q')
    _, auth = recv(rfile, b'A')
    _, tar = recv(rfile, b'T')
    _, prompt = recv(rfile, b'P')
    try:
        meta = json.loads(meta_raw)
        _validate(meta, auth, tar)
    except (ServiceError, ValueError, KeyError, TypeError) as exc:
        send(wfile, b'X', json.dumps(str(exc)).encode())
        return 2
    root = Path(workroot or os.environ.get('RUNTIME_DIRECTORY') or tempfile.gettempdir())
    work = Path(tempfile.mkdtemp(prefix='review-', dir=root))
    proc = sel = None
    try:
        ws, out, home, chome = work / 'ws', work / 'out', work / 'home', work / 'codex-home'
        for d in (ws, out, home, chome):
            d.mkdir(mode=0o700)
        try:
            _extract(tar, ws)
        except (ServiceError, tarfile.TarError, OSError) as exc:
            send(wfile, b'X', json.dumps(f'workspace refused: {exc}').encode())
            return 2
        del tar
        _read_only(ws)
        before = manifest(ws)
        schema = work / 'schema.json'
        schema.write_text(json.dumps(meta['schema']))
        cfg = chome / 'config.toml'
        cfg.write_text(codex_config_toml(chome))      # written BEFORE any credential exists on disk
        os.chmod(cfg, 0o400)
        # selftest: a canary in place of the token proves tool commands cannot read CODEX_HOME.
        secret = auth if auth else b'{"tokens":{"access_token":"selftest-access","refresh_token":"selftest-refresh"}}'
        fd = os.open(chome / 'auth.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as fh:
            fh.write(secret)
        del auth, secret
        last = out / 'last-message'
        env = {'HOME': str(home), 'CODEX_HOME': str(chome), 'PATH': '/usr/local/bin:/usr/bin:/bin',
               'LANG': 'C.UTF-8', 'TMPDIR': str(home)}
        proc = subprocess.Popen(_codex_argv(meta, ws, schema, last, chome), cwd=ws, env=env, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        try:
            proc.stdin.write(prompt)
            proc.stdin.close()
        except BrokenPipeError:
            pass
        sel = selectors.DefaultSelector()
        sel.register(proc.stdout, selectors.EVENT_READ, b'O')
        sel.register(proc.stderr, selectors.EVENT_READ, b'E')
        if sock is not None:
            sel.register(sock, selectors.EVENT_READ, b'C')       # client hang-up = cancellation
        end = time.monotonic() + meta['timeout_s']
        timed_out = cancelled = False
        selftest_out = b''
        open_streams = 2
        while open_streams:
            left = end - time.monotonic()
            if left <= 0:
                timed_out = True
                break
            for key, _ in sel.select(timeout=min(left, 1)):
                if key.data == b'C':
                    if not sock.recv(1, socket.MSG_PEEK):
                        cancelled = True
                    else:
                        sock.recv(4096)                        # no further client input is defined
                    continue
                chunk = os.read(key.fileobj.fileno(), 1 << 16)
                if not chunk:
                    sel.unregister(key.fileobj)
                    open_streams -= 1
                    continue
                if meta['mode'] == 'selftest' and key.data == b'O':
                    selftest_out += chunk
                send(wfile, key.data, chunk)
            if cancelled:
                break
        _kill_group(proc)
        if cancelled:
            return 3
        result = {'exit': proc.returncode, 'timed_out': timed_out, 'manifest_before': before,
                  'manifest_after': manifest(ws), 'last_message': None, 'selftest': None}
        result['unchanged'] = result['manifest_before'] == result['manifest_after']
        if meta['mode'] == 'selftest':
            try:
                observed = json.loads(selftest_out)
            except (ValueError, UnicodeError):
                observed = {}
            result['selftest'] = observed.get('commands', [])
            result['command_canaries'] = observed.get('canaries')
            result['service'] = service_probe(meta.get('canaries'))
            result['service']['credential_canary_present'] = (chome / 'auth.json').is_file()
        elif last.is_file() and not last.is_symlink():
            result['last_message'] = last.read_text(errors='replace')[:1 << 20]
        send(wfile, b'R', json.dumps(result).encode())
        return 0
    finally:
        if proc is not None:
            _kill_group(proc)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()
        if sel is not None:
            sel.close()
        for p in [work, *work.rglob('*')]:
            if not p.is_symlink():
                try:
                    os.chmod(p, 0o700)
                except OSError:
                    pass
        shutil.rmtree(work, ignore_errors=True)


def _kill_group(proc):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            pass
        try:
            proc.wait(timeout=5)
            break
        except subprocess.TimeoutExpired:
            continue
    try:
        os.killpg(proc.pid, signal.SIGKILL)             # descendants still in the group
    except ProcessLookupError:
        pass


def main(argv):
    if argv[:1] == ['client'] and len(argv) == 4:
        try:
            return client_main(argv[1], argv[2], argv[3])
        except (ServiceError, OSError, ValueError, KeyError) as exc:
            os.write(2, f'reviewer service client: {type(exc).__name__}: {exc}\n'.encode())
            return 125
    if argv == ['runner']:
        sock = socket.socket(fileno=os.dup(0))
        return runner_main(os.fdopen(os.dup(0), 'rb', buffering=0), os.fdopen(os.dup(1), 'wb', buffering=0),
                           sock=sock)
    os.write(2, b'usage: reviewer_service.py client SOCKET UID LAST_MESSAGE | runner\n')
    return 64


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
