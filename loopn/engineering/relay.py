"""Credentialless CONNECT policy and bounded opaque TLS forwarding.

No listener, authentication, DNS or socket is opened by planning/parsing. Native
IO remains behind the closed execution gate. Recorded IO uses Unix socket pairs
only and is never evidence about the laptop or an authenticated Codex session.
"""
from dataclasses import dataclass
import ipaddress
import math
import selectors
import socket
import threading
import time

from loopn.store import fingerprint
from .contracts import BoundaryError, digest, require_native_execution


HOSTS = ('auth.openai.com', 'chatgpt.com')
MAX_HEADER = 4096
MAX_HELLO = 65536
OK = b'HTTP/1.1 200 Connection Established\r\n\r\n'
DENIED = b'HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n'
V4_DENY = tuple(ipaddress.ip_network(x) for x in (
    '0.0.0.0/8', '10.0.0.0/8', '100.64.0.0/10', '127.0.0.0/8', '169.254.0.0/16',
    '172.16.0.0/12', '192.0.0.0/24', '192.0.2.0/24', '192.88.99.0/24', '192.168.0.0/16',
    '198.18.0.0/15', '198.51.100.0/24', '203.0.113.0/24', '224.0.0.0/4', '240.0.0.0/4'))
V6_DENY = tuple(ipaddress.ip_network(x) for x in ('2001::/23', '2001:db8::/32', '2002::/16', '3ffe::/16', '3fff::/20'))


@dataclass(frozen=True)
class RelayPolicy:
    worker_binding_digest: str
    runtime_digest: str
    implementation_digest: str
    hosts: tuple[str, ...] = HOSTS
    connections: int = 4
    total_connections: int = 32
    bytes_limit: int = 32 * 1024 * 1024
    idle_seconds: int = 60

    def __post_init__(self):
        digest(self.worker_binding_digest); digest(self.runtime_digest); digest(self.implementation_digest)
        if (not isinstance(self.hosts, tuple) or not self.hosts or len(set(self.hosts)) != len(self.hosts)
                or any(host not in HOSTS for host in self.hosts)):
            raise BoundaryError('exact pinned ChatGPT model/refresh destinations required')
        for value, maximum in ((self.connections, 4), (self.total_connections, 32),
                               (self.bytes_limit, 32 * 1024 * 1024), (self.idle_seconds, 60)):
            if type(value) is not int or not 1 <= value <= maximum: raise BoundaryError('bounded relay resources required')
        if self.total_connections < self.connections: raise BoundaryError('relay connection budget conflicts')

    @property
    def document(self):
        return {'schema': 'loopn.model-relay.v1', **self.__dict__, 'port': 443,
                'tls': 'opaque-client-tls12-or-tls13-with-exact-visible-sni', 'ech': 'deny',
                'dns': 'all-answers-public-numeric-dial-peer-recheck', 'proxy_chaining': False,
                'client_network': 'none', 'credentials': 'none', 'unattended': False}

    @property
    def identity(self): return fingerprint(self.document)


def connect_header(raw, policy):
    """Parse one exact CONNECT header; never echo headers/destinations in errors."""
    if not isinstance(raw, bytes) or not 1 <= len(raw) <= MAX_HEADER or not raw.endswith(b'\r\n\r\n'):
        raise BoundaryError('bounded relay CONNECT header required')
    try:
        rows = raw[:-4].decode('ascii').split('\r\n')
        method, target, version = rows[0].split(' ')
        if method != 'CONNECT' or version != 'HTTP/1.1' or target not in tuple(h + ':443' for h in policy.hosts): raise ValueError()
        headers = {}
        for row in rows[1:]:
            key, value = row.split(':', 1); value = value.strip(' ')
            if (key != key.strip() or key.lower() not in ('host', 'proxy-connection', 'connection', 'user-agent')
                    or key.lower() in headers or not value or any(ord(c) < 32 or ord(c) == 127 for c in value)): raise ValueError()
            headers[key.lower()] = value
        if headers.get('host') != target: raise ValueError()
        return target[:-4]
    except (ValueError, UnicodeError): raise BoundaryError('relay destination or header not approved') from None


def public_address(raw):
    if not isinstance(raw, str) or '%' in raw: raise BoundaryError('invalid relay address')
    try: value = ipaddress.ip_address(raw)
    except ValueError: raise BoundaryError('invalid relay address') from None
    if not value.is_global or value.is_multicast or value.is_reserved:
        raise BoundaryError('non-public relay destination denied')
    if isinstance(value, ipaddress.IPv4Address):
        if any(value in network for network in V4_DENY): raise BoundaryError('special relay destination denied')
    elif (value not in ipaddress.ip_network('2000::/3') or any(value in network for network in V6_DENY)
          or value.ipv4_mapped or value.sixtofour or value.teredo):
        raise BoundaryError('special relay destination denied')
    return value


def checked_answers(rows):
    if not isinstance(rows, list) or not 1 <= len(rows) <= 16: raise BoundaryError('bounded DNS answers required')
    result = set()
    for row in rows:
        if (not isinstance(row, (list, tuple)) or len(row) != 2 or type(row[0]) is not int
                or row[0] not in (socket.AF_INET, socket.AF_INET6)):
            raise BoundaryError('DNS answer family differs')
        address = public_address(row[1])
        if (address.version == 4) != (row[0] == socket.AF_INET): raise BoundaryError('DNS answer family differs')
        result.add((row[0], str(address)))
    # Validate every answer, not merely the one eventually selected.
    return tuple(sorted(result))


def client_hello_sni(data):
    """Return SNI or None for incomplete framing. Reject ECH and ambiguous TLS.

    This inspects only a bounded plaintext ClientHello; it does not terminate
    TLS, inspect request paths, handle certificates or obtain session keys.
    """
    if not isinstance(data, bytes) or len(data) > MAX_HELLO: raise BoundaryError('TLS hello exceeds bound')
    offset, hello = 0, bytearray()
    while True:
        if len(data) - offset < 5: return None
        kind, major, minor = data[offset:offset + 3]
        length = int.from_bytes(data[offset + 3:offset + 5], 'big')
        if kind != 22 or major != 3 or minor not in (1, 2, 3) or not 1 <= length <= 16384:
            raise BoundaryError('relay requires TLS handshake records')
        if len(data) - offset < 5 + length: return None
        hello.extend(data[offset + 5:offset + 5 + length]); offset += 5 + length
        if len(hello) < 4: continue
        size = int.from_bytes(hello[1:4], 'big')
        if hello[0] != 1 or not 40 <= size <= MAX_HELLO - 16: raise BoundaryError('relay requires a ClientHello')
        if len(hello) < size + 4: continue
        if len(hello) != size + 4 or offset != len(data): raise BoundaryError('unexpected pipelined handshake data')
        body = bytes(hello[4:]); pos = 0
        def take(count):
            nonlocal pos
            if pos + count > len(body): raise BoundaryError('truncated TLS hello')
            value = body[pos:pos + count]; pos += count; return value
        def integer(): return int.from_bytes(take(2), 'big')
        if take(2) != b'\x03\x03': raise BoundaryError('TLS 1.2/1.3 client required')
        take(32); session = take(1)[0]
        if session > 32: raise BoundaryError('invalid TLS session framing')
        take(session); cipher_size = integer()
        if cipher_size < 2 or cipher_size % 2: raise BoundaryError('invalid TLS cipher framing')
        take(cipher_size)
        if take(1) != b'\x01' or take(1) != b'\x00': raise BoundaryError('TLS compression denied')
        extension_size = integer()
        if extension_size != len(body) - pos: raise BoundaryError('invalid TLS extensions')
        seen, name = set(), None
        while pos < len(body):
            code, length = integer(), integer()
            extension = take(length)
            if code in seen or code in (0xfe0d, 0xffce): raise BoundaryError('duplicate or encrypted TLS hello extension denied')
            seen.add(code)
            if code == 0:
                if (len(extension) < 6 or int.from_bytes(extension[:2], 'big') != len(extension) - 2
                        or extension[2] != 0 or int.from_bytes(extension[3:5], 'big') != len(extension) - 5):
                    raise BoundaryError('ambiguous TLS server name')
                try: name = extension[5:].decode('ascii')
                except UnicodeError: raise BoundaryError('invalid TLS server name') from None
        if name is None: raise BoundaryError('visible TLS server name required')
        return name


class RelayBudget:
    def __init__(self, policy, seconds, *, clock=time.monotonic):
        if type(seconds) not in (int, float) or not math.isfinite(seconds) or not 0 < seconds <= 3600:
            raise BoundaryError('bounded approved relay lifetime required')
        self.policy, self.clock, self.deadline = policy, clock, clock() + seconds
        self.lock, self.stop = threading.Lock(), threading.Event()
        self.opened = self.active = self.bytes = 0

    def remaining(self):
        remaining = self.deadline - self.clock()
        if self.stop.is_set() or remaining <= 0: raise BoundaryError('relay lifetime ended')
        return remaining

    def begin(self):
        with self.lock:
            self.remaining()
            if self.active >= self.policy.connections or self.opened >= self.policy.total_connections:
                raise BoundaryError('relay connection budget exhausted')
            self.active += 1; self.opened += 1

    def charge(self, size):
        with self.lock:
            self.remaining()
            if self.bytes + size > self.policy.bytes_limit:
                self.stop.set(); raise BoundaryError('relay byte budget exhausted')
            self.bytes += size

    def finish(self):
        with self.lock: self.active -= 1


class RecordedRelayIO:
    """Only preconnected anonymous Unix sockets; no DNS/dial implementation."""
    simulated = True

    def __init__(self, sockets, answers=None):
        if any(s.family != socket.AF_UNIX or s.getsockopt(socket.SOL_SOCKET, socket.SO_TYPE) != socket.SOCK_STREAM for s in sockets):
            raise BoundaryError('recorded relay may use Unix socket pairs only')
        self.sockets, self.calls = list(sockets), []
        self.answers = answers or [[int(socket.AF_INET), '8.8.8.8']]

    def connect(self, host, deadline):
        checked_answers(self.answers); self.calls.append(host)
        if not self.sockets: raise BoundaryError('recorded relay socket missing')
        return self.sockets.pop(0)


def _forward(client, upstream, budget):
    sockets = (client, upstream)
    queues, reading = {s: bytearray() for s in sockets}, set(sockets)
    last = budget.clock()
    for s in sockets: s.setblocking(False)
    with selectors.DefaultSelector() as selector:
        while reading or any(queues.values()):
            for s in sockets:
                peer = upstream if s is client else client
                events = (selectors.EVENT_READ if s in reading and len(queues[peer]) < 65536 else 0)
                if queues[s]: events |= selectors.EVENT_WRITE
                try: selector.unregister(s)
                except KeyError: pass
                if events: selector.register(s, events)
            if not selector.get_map(): break
            timeout = min(.25, budget.remaining(), budget.policy.idle_seconds - (budget.clock() - last))
            if timeout <= 0: raise BoundaryError('relay idle deadline exceeded')
            for key, events in selector.select(timeout):
                s = key.fileobj; peer = upstream if s is client else client
                if events & selectors.EVENT_READ:
                    try: data = s.recv(min(16384, 65536 - len(queues[peer])))
                    except BlockingIOError: continue
                    if data:
                        budget.charge(len(data)); queues[peer].extend(data); last = budget.clock()
                    else:
                        reading.discard(s)
                        if not queues[peer]:
                            try: peer.shutdown(socket.SHUT_WR)
                            except OSError: pass
                if events & selectors.EVENT_WRITE and queues[s]:
                    try: count = s.send(queues[s])
                    except BlockingIOError: continue
                    if count <= 0: raise BoundaryError('relay stream interrupted')
                    del queues[s][:count]; last = budget.clock()
                    if not queues[s] and peer not in reading:
                        try: s.shutdown(socket.SHUT_WR)
                        except OSError: pass


def handle_connection(client, io, budget):
    from .relay_io import NativeRelayIO
    if type(io) not in (RecordedRelayIO, NativeRelayIO): raise BoundaryError('reviewed relay IO required')
    if type(io) is NativeRelayIO: require_native_execution()
    opened, established, upstream, stage = False, False, None, 'HEADER'
    try:
        budget.begin(); opened = True
        header_deadline = min(budget.deadline, budget.clock() + 3.)
        header = bytearray()
        # No overread: bytes following CONNECT remain on the opaque TLS stream.
        while not header.endswith(b'\r\n\r\n'):
            if len(header) >= MAX_HEADER: raise BoundaryError('relay header exceeds bound')
            remaining = min(header_deadline - budget.clock(), budget.remaining())
            if remaining <= 0: raise BoundaryError('relay header deadline exceeded')
            client.settimeout(remaining)
            data = client.recv(1)
            if not data: raise BoundaryError('relay header interrupted')
            header.extend(data)
        host = connect_header(bytes(header), budget.policy)
        client.sendall(OK); established = True
        stage = 'HELLO'
        hello = bytearray(); handshake_deadline = min(budget.deadline, budget.clock() + 3.)
        while True:
            if budget.clock() >= handshake_deadline: raise BoundaryError('TLS hello deadline exceeded')
            client.settimeout(min(handshake_deadline - budget.clock(), budget.remaining()))
            # Read precisely one TLS record before parsing; never consume
            # application data as part of a partial/ambiguous ClientHello.
            block = bytearray()
            while len(block) < 5:
                remaining = min(handshake_deadline - budget.clock(), budget.remaining())
                if remaining <= 0: raise BoundaryError('TLS hello deadline exceeded')
                client.settimeout(remaining)
                data = client.recv(5 - len(block))
                if not data: raise BoundaryError('TLS hello interrupted')
                block.extend(data)
            hello.extend(block)
            size = int.from_bytes(hello[-2:], 'big')
            if not 1 <= size <= 16384 or len(hello) + size > MAX_HELLO: raise BoundaryError('TLS record exceeds bound')
            end = len(hello) + size
            while len(hello) < end:
                remaining = min(handshake_deadline - budget.clock(), budget.remaining())
                if remaining <= 0: raise BoundaryError('TLS hello deadline exceeded')
                client.settimeout(remaining)
                data = client.recv(end - len(hello))
                if not data: raise BoundaryError('TLS hello interrupted')
                hello.extend(data)
            name = client_hello_sni(bytes(hello))
            if name is not None: break
        if name != host: raise BoundaryError('TLS name differs from approved destination')
        budget.charge(len(hello))
        stage = 'UPSTREAM'
        upstream = io.connect(host, min(budget.deadline, budget.clock() + 3.))
        upstream.settimeout(min(3., budget.remaining())); upstream.sendall(hello)
        stage = 'STREAM'
        _forward(client, upstream, budget)
        return 'CLOSED'
    except (BoundaryError, OSError, ValueError):
        if not established:
            try: client.settimeout(.1); client.sendall(DENIED)
            except OSError: pass
        return 'DENIED_' + stage
    finally:
        if upstream is not None: upstream.close()
        client.close()
        if opened: budget.finish()
