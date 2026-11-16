"""Process runners for agents and test commands.

BwrapRunner is the security boundary: a bubblewrap sandbox with its own user,
PID, IPC and UTS namespaces, a read-only view of the system, a private /tmp
and /home, write access to one workspace directory, and either no network at
all or outbound TCP restricted to port 443 by Landlock.

PlainRunner only gives a clean environment and a timeout. It is not a security
boundary and exists for the mock adapter and for machines without bubblewrap.

Known limits of BwrapRunner, stated on purpose:
- Network mode "https" limits TCP by port, not by host, and does not limit UDP.
- Memory is not capped (that needs cgroups, which need a systemd user session).
"""
from __future__ import annotations

import os
from pathlib import Path
import resource
import shutil
import signal
import subprocess
import threading
import time

from . import live

WORK = "/work"
HOME = "/home/agent"


class SandboxUnavailable(RuntimeError):
    pass


def _communicate(proc, data, timeout, capture, sink=None):
    """Feed stdin, read the output while the command runs, and return (exit_code, output_tail).

    `sink`, when given, gets every chunk of output as it arrives (the live view). It is display only:
    if it fails, the run goes on without it. 124 means the command did not finish in time.
    """
    tail = bytearray()

    def pump():
        nonlocal sink
        while True:
            chunk = proc.stdout.read1(65536)
            if not chunk:
                return
            tail.extend(chunk)
            if len(tail) > 2 * capture:
                del tail[:len(tail) - capture]
            if sink is not None:
                try:
                    sink.write(chunk)
                except Exception:
                    sink = None

    def feed():
        try:
            proc.stdin.write(data)
        except OSError:
            pass
        try:
            proc.stdin.close()
        except OSError:
            pass

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    writer = None
    if data is not None:
        writer = threading.Thread(target=feed, daemon=True)
        writer.start()
    timed_out = False
    deadline = time.monotonic() + timeout
    try:
        reader.join(timeout)                       # the output ends when everything holding the pipe has gone
        if reader.is_alive():
            timed_out = True
        else:
            try:
                proc.wait(max(deadline - time.monotonic(), 0.001))
            except subprocess.TimeoutExpired:
                timed_out = True
    finally:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
        reader.join(5)
        if writer is not None:
            writer.join(5)
        if not reader.is_alive():                  # a process that left the group may still hold the pipe
            for stream in (proc.stdin, proc.stdout):
                if stream is not None and not stream.closed:
                    try:
                        stream.close()
                    except OSError:
                        pass
        if sink is not None:
            try:
                sink.close()
            except Exception:
                pass
    if timed_out:
        return 124, "timed out"
    return proc.returncode, bytes(tail).decode("utf-8", "replace")[-capture:]


class PlainRunner:
    isolated = False

    def run(self, argv, *, cwd, timeout, network=False, ro=(), rw=(), env=None, stdin=None,
            capture=4000, writable=True):
        """Run a command and return (exit_code, combined_output_tail). 124 means timeout."""
        full = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(cwd), "LC_ALL": "C",
                "PYTHONDONTWRITEBYTECODE": "1", **(env or {})}
        proc = subprocess.Popen(argv, cwd=str(cwd), env=full,
                                stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        return _communicate(proc, stdin.encode() if stdin is not None else None, timeout, capture, live.sink())


# Runs inside the sandbox just before the real command: allow outbound TCP only to the listed ports.
# Fails closed: if Landlock network rules are unavailable the command is not started.
NETGATE = r'''
import ctypes, os, struct, sys
def die(msg):
    os.write(2, ("loopn-sandbox: " + msg + "\n").encode()); os._exit(126)
libc = ctypes.CDLL(None, use_errno=True)
libc.syscall.restype = ctypes.c_long
abi = libc.syscall(444, None, 0, 1)                      # landlock_create_ruleset(version query)
if abi < 4:
    die("Landlock network rules unavailable (ABI %d); refusing to run with network access" % abi)
attr = ctypes.create_string_buffer(struct.pack("QQ", 0, 2))   # handled_access_net = CONNECT_TCP
fd = libc.syscall(444, attr, 16, 0)
if fd < 0:
    die("landlock_create_ruleset failed: " + os.strerror(ctypes.get_errno()))
for port in sys.argv[1].split(","):
    rule = ctypes.create_string_buffer(struct.pack("QQ", 2, int(port)))
    if libc.syscall(445, fd, 2, rule, 0) != 0:           # landlock_add_rule(NET_PORT)
        die("landlock_add_rule failed: " + os.strerror(ctypes.get_errno()))
if libc.prctl(38, 1, 0, 0, 0) != 0:                      # PR_SET_NO_NEW_PRIVS
    die("no_new_privs failed")
if libc.syscall(446, fd, 0) != 0:                        # landlock_restrict_self
    die("landlock_restrict_self failed: " + os.strerror(ctypes.get_errno()))
os.close(fd)
os.execvp(sys.argv[2], sys.argv[2:])
'''

_ETC = ("hosts", "nsswitch.conf", "passwd", "group", "ssl", "ca-certificates", "alternatives",
        "ld.so.cache", "ld.so.conf", "ld.so.conf.d", "localtime", "pki")


def _limits():
    # Inside a new user namespace the process count starts at zero, so this caps the sandbox only.
    resource.setrlimit(resource.RLIMIT_NPROC, (2048, 2048))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    resource.setrlimit(resource.RLIMIT_FSIZE, (2 << 30, 2 << 30))


class BwrapRunner:
    isolated = True

    def __init__(self, bwrap="bwrap", python="/usr/bin/python3"):
        self.bwrap = shutil.which(bwrap)
        self.python = python
        if not self.bwrap:
            raise SandboxUnavailable("bubblewrap is not installed")
        probe = subprocess.run([self.bwrap, "--unshare-user", "--unshare-pid", "--ro-bind", "/", "/", "true"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        if probe.returncode != 0:
            raise SandboxUnavailable("bubblewrap cannot create a sandbox here: "
                                     + probe.stderr.decode("utf-8", "replace").strip()[-200:])

    def command(self, argv, *, cwd, network=False, ro=(), rw=(), env=None, writable=True):
        """The full bubblewrap command line. `rw` items are (host_path, path_in_sandbox)."""
        args = [self.bwrap, "--die-with-parent", "--new-session", "--unshare-user", "--unshare-pid",
                "--unshare-ipc", "--unshare-uts", "--cap-drop", "ALL",
                "--disable-userns", "--assert-userns-disabled", "--ro-bind", "/usr", "/usr"]
        for link in ("/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32"):
            if os.path.islink(link):
                args += ["--symlink", os.readlink(link), link]
            elif os.path.isdir(link):
                args += ["--ro-bind", link, link]
        args += ["--dir", "/etc"]
        for name in _ETC:
            if os.path.exists("/etc/" + name):
                args += ["--ro-bind", "/etc/" + name, "/etc/" + name]
        if os.path.exists("/etc/resolv.conf"):   # often a symlink into /run, which the sandbox replaces
            args += ["--ro-bind", os.path.realpath("/etc/resolv.conf"), "/etc/resolv.conf"]
        args += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/run",
                 "--tmpfs", "/home", "--dir", HOME]
        for path in ro:
            args += ["--ro-bind", str(path), str(path)]
        for source, target in rw:
            args += ["--bind", str(source), str(target)]
        args += ["--bind" if writable else "--ro-bind", str(cwd), WORK, "--remount-ro", "/", "--chdir", WORK]
        if network in (False, None, "none"):
            args += ["--unshare-net"]
        elif network != "https":
            raise ValueError("network must be False or 'https'")
        full = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "HOME": HOME,
                "LC_ALL": "C.UTF-8", "PYTHONDONTWRITEBYTECODE": "1", "TMPDIR": "/tmp", **(env or {})}
        args += ["--clearenv"]
        for key, value in full.items():
            args += ["--setenv", key, str(value)]
        args += ["--"]
        if network == "https":
            args += [self.python, "-I", "-c", NETGATE, "443"]
        return args + [str(part) for part in argv]

    def run(self, argv, *, cwd, timeout, network=False, ro=(), rw=(), env=None, stdin=None,
            capture=4000, writable=True):
        """Run a command in the sandbox with `cwd` mounted at /work. Returns (exit_code, output_tail)."""
        cwd = Path(cwd).resolve()
        command = self.command(argv, cwd=cwd, network=network, ro=ro, rw=rw, env=env, writable=writable)
        proc = subprocess.Popen(command, cwd="/", env={"PATH": "/usr/bin:/bin"},
                                stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                start_new_session=True, preexec_fn=_limits)
        return _communicate(proc, stdin.encode() if stdin is not None else None, timeout, capture, live.sink())


def best_runner():
    """The sandbox if this machine can run one, otherwise the plain runner."""
    try:
        return BwrapRunner()
    except SandboxUnavailable:
        return PlainRunner()
