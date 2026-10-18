"""Trusted standalone client-container supervisor, copied by the worker.

No import-time IO. It refuses execution outside the exact private, read-only,
non-root PID-1 container; the worker's native launch gate remains authoritative.
It never opens an auth file, terminates TLS or creates an external IP socket.
"""
import json
import math
import os
import selectors
import signal
import socket
import stat
import struct
import subprocess
import threading
import time


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result: raise ValueError()
        result[key] = value
    return result


def require_container():
    if os.getpid() != 1 or os.getresuid() != (65532,) * 3 or os.getresgid() != (65532,) * 3: raise ValueError()
    if not os.statvfs('/').f_flag & os.ST_RDONLY: raise ValueError()
    if os.listdir('/sys/class/net') != ['lo']: raise ValueError()
    with open('/proc/self/status', 'r') as source:
        metadata = dict(line.split(':', 1) for line in source.read(65537).splitlines() if ':' in line)
    if any(int(metadata[key].strip(), 16) != 0 for key in ('CapEff', 'CapPrm', 'CapAmb')): raise ValueError()
    with open('/proc/net/route', 'r') as source:
        if len(source.read(4097).strip().splitlines()) > 1: raise ValueError()


def decode(raw):
    if not isinstance(raw, bytes) or not 1 <= len(raw) <= 32768: raise ValueError()
    value = json.loads(raw, object_pairs_hook=_unique, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    if (not isinstance(value, dict) or set(value)-{'audit_nonce'} != {'schema', 'argv', 'env', 'relay_name', 'deadline'}
            or value['schema'] != 'loopn.client-init.v1' or not isinstance(value['argv'], list)
            or not 7 <= len(value['argv']) <= 160
            or any(not isinstance(a, str) or not a or len(a) > 8192 or '\0' in a for a in value['argv'])
            or not isinstance(value['env'], dict)
            or set(value['env']) != {'PATH', 'HOME', 'CODEX_HOME', 'TMPDIR', 'LANG'}
            or value['env'] != {'PATH': '/runtime:/usr/bin:/bin', 'HOME': '/client', 'CODEX_HOME': '/client',
                               'TMPDIR': '/tmp', 'LANG': 'C.UTF-8'}
            or not isinstance(value['relay_name'], str) or len(value['relay_name']) != 37
            or value['relay_name'][-5:] != '.sock' or any(c not in '0123456789abcdef' for c in value['relay_name'][:32])
            or type(value['deadline']) not in (int, float) or not math.isfinite(value['deadline'])): raise ValueError()
    if 'audit_nonce' in value and (not isinstance(value['audit_nonce'],str) or len(value['audit_nonce'])!=64 or any(c not in '0123456789abcdef' for c in value['audit_nonce'])):raise ValueError()
    login=['/runtime/codex','-c','forced_login_method=\"chatgpt\"','-c','cli_auth_credentials_store=\"file\"','login','--device-auth']
    if value['argv']!=login:
        if value['argv'][:2]!=['/runtime/codex','exec'] or value['argv'][-1]!='-': raise ValueError()
        for flag in ('--strict-config', '--ignore-user-config', '--ignore-rules', '--ephemeral', '--json'):
            if flag not in value['argv']: raise ValueError()
    return value


def forward(client, destination, deadline, stop):
    streams = (client, destination); queues = {s: bytearray() for s in streams}; reading = set(streams)
    for stream in streams: stream.setblocking(False)
    with selectors.DefaultSelector() as selector:
        while reading or any(queues.values()):
            if stop.is_set() or time.time() >= deadline: return
            for stream in streams:
                other = destination if stream is client else client
                events = selectors.EVENT_READ if stream in reading and len(queues[other]) < 65536 else 0
                if queues[stream]: events |= selectors.EVENT_WRITE
                try: selector.unregister(stream)
                except KeyError: pass
                if events: selector.register(stream, events)
            if not selector.get_map(): return
            for key, events in selector.select(.1):
                stream = key.fileobj; other = destination if stream is client else client
                if events & selectors.EVENT_READ:
                    try: data = stream.recv(min(16384, 65536 - len(queues[other])))
                    except BlockingIOError: continue
                    if data: queues[other].extend(data)
                    else:
                        reading.discard(stream)
                        if not queues[other]:
                            try: other.shutdown(socket.SHUT_WR)
                            except OSError: pass
                if events & selectors.EVENT_WRITE and queues[stream]:
                    try: count = stream.send(queues[stream])
                    except BlockingIOError: continue
                    if count <= 0: return
                    del queues[stream][:count]
                    if not queues[stream] and other not in reading:
                        try: stream.shutdown(socket.SHUT_WR)
                        except OSError: pass


def main():
    listener = process = audit_listener = None
    audit_result=[False];audit_thread=None
    stop, connections, threads = threading.Event(), set(), []
    lock = threading.Lock()
    try:
        require_container()  # before policy, socket, process or authentication
        with open('/policy/client.json', 'rb') as source: spec = decode(source.read(32769))
        if 'audit_nonce' not in spec: raise ValueError()
        remaining = spec['deadline'] - time.time()
        if not 0 < remaining <= 3600: raise ValueError()
        started_boot = time.clock_gettime(time.CLOCK_BOOTTIME); started_wall = time.time()
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(('127.0.0.1', 3128)); listener.listen(1); listener.settimeout(.1)
        def bridge(client):
            upstream = None
            try:
                upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM); upstream.settimeout(2)
                upstream.connect('/bridge/' + spec['relay_name'])
                _, uid, _ = struct.unpack('3i', upstream.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize('3i')))
                if uid != os.getuid(): raise ValueError()
                forward(client, upstream, spec['deadline'], stop)
            except (OSError, ValueError): stop.set()
            finally:
                client.close()
                if upstream is not None: upstream.close()
                with lock: connections.discard(client)
        # Private local control socket; it carries one boolean completion
        # witness, never source/output/auth. Tool namespaces deny /out.
        audit_listener=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        audit_listener.bind('/out/code-mode.audit');os.chmod('/out/code-mode.audit',0o600)
        audit_listener.listen(4);audit_listener.settimeout(.1)
        def audit_server():
            while not stop.is_set():
                try: peer,_=audit_listener.accept()
                except socket.timeout: continue
                except OSError:return
                try:
                    peer.settimeout(.5)
                    _,uid,_=struct.unpack('3i',peer.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,struct.calcsize('3i')))
                    if uid!=os.getuid():continue
                    def read(size):
                        raw=bytearray();until=time.monotonic()+.5
                        while len(raw)<size:
                            if time.monotonic()>=until:raise ValueError()
                            data=peer.recv(size-len(raw))
                            if not data:raise ValueError()
                            raw.extend(data)
                        return bytes(raw)
                    size=struct.unpack('!I',read(4))[0]
                    if not 1<=size<=1024:continue
                    value=json.loads(read(size),object_pairs_hook=_unique)
                    if value=={'schema':'loopn.code-mode-witness.v1','nonce':spec['audit_nonce'],'completed':True}:audit_result[0]=True
                except (OSError,ValueError,TypeError):pass
                finally:peer.close()
        audit_thread=threading.Thread(target=audit_server,daemon=True);audit_thread.start()
        env = dict(spec['env'])
        for key in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy'):
            env[key] = 'http://127.0.0.1:3128'
        env.update(NO_PROXY='', no_proxy='')
        process = subprocess.Popen(spec['argv'], stdin=0, stdout=1, stderr=1 if spec['argv'][-1]=='--device-auth' else subprocess.DEVNULL,
            cwd='/workspace', env=env, close_fds=True, start_new_session=True)
        while process.poll() is None:
            elapsed = time.clock_gettime(time.CLOCK_BOOTTIME) - started_boot
            if (stop.is_set() or elapsed >= remaining or time.time() >= spec['deadline']
                    or abs((time.time() - started_wall) - elapsed) > 5): raise ValueError()
            threads = [thread for thread in threads if thread.is_alive()]
            try: client, _ = listener.accept()
            except socket.timeout: continue
            if len(threads) >= 4: client.close(); continue
            with lock: connections.add(client)
            thread = threading.Thread(target=bridge, args=(client,), daemon=True); threads.append(thread); thread.start()
        code=process.returncode if 0 <= process.returncode <= 255 else 125
        stop.set();audit_listener.close();audit_thread.join(timeout=1)
        if spec['argv'][-1]!='--device-auth':
            print(json.dumps({'type':'loopn.control','nonce':spec['audit_nonce'],'code_mode_completed':audit_result[0]},separators=(',',':')),flush=True)
        return code
    except (OSError, ValueError, KeyError, TypeError, RecursionError): return 125
    finally:
        stop.set()
        if listener is not None: listener.close()
        if audit_listener is not None:audit_listener.close()
        if audit_thread is not None:audit_thread.join(timeout=1)
        with lock:
            for client in connections:
                try: client.shutdown(socket.SHUT_RDWR)
                except OSError: pass
        if process is not None and process.poll() is None:
            try: os.killpg(process.pid, signal.SIGKILL)
            except OSError: pass
            try: process.wait(timeout=1)
            except subprocess.TimeoutExpired: pass
        # A process exit is not aggregate descendant-stop evidence; the worker
        # must close the real owned cgroup before exporting source/results.


if __name__ == '__main__': raise SystemExit(main())
