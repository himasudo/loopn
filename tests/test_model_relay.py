"""Offline relay security/integration checks. No IP sockets or model session.

The TLS fixture uses an ephemeral local certificate and Unix socket pairs.
Its key is never printed, published or passed to the relay implementation.
"""
from dataclasses import replace
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

from loopn.engineering.contracts import BoundaryError
from loopn.engineering.cgroups import CgroupPolicy, CgroupRegistry
from loopn.engineering.relay import (RelayPolicy, RelayBudget, RecordedRelayIO, connect_header,
    public_address, checked_answers, client_hello_sni, handle_connection, OK)
from loopn.engineering.relay_io import NativeRelayIO
from loopn.engineering.relay_runtime import RelayRegistry, create_listener, serve_owned
from test_native_boundaries import RecordedCgroups
from test_worker import WorkerFixture


def policy(): return RelayPolicy('a' * 64, 'b' * 64, 'c' * 64)


def header(host='chatgpt.com'):
    return ('CONNECT ' + host + ':443 HTTP/1.1\r\nHost: ' + host + ':443\r\n\r\n').encode()


def hello(host='chatgpt.com'):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    stream = context.wrap_bio(incoming, outgoing, server_hostname=host)
    try: stream.do_handshake()
    except ssl.SSLWantReadError: pass
    return outgoing.read()


class RelayParsingTests(unittest.TestCase):
    def test_only_exact_approved_connect_targets_and_safe_headers_are_accepted(self):
        for name in ('chatgpt.com', 'auth.openai.com'):
            self.assertEqual(connect_header(header(name), policy()), name)
        variants = [header(n) for n in ('api.openai.com', 'chatgpt.com.evil.test', '127.0.0.1', 'chatgpt.com.', 'CHATGPT.COM')]
        variants += [header().replace(b'CONNECT', b'GET'), header().replace(b':443', b':80'),
            header().replace(b'\r\n\r\n', b'\r\nProxy-Authorization: synthetic\r\n\r\n'),
            header().replace(b'\r\n\r\n', b'\r\nHost: chatgpt.com:443\r\n\r\n'),
            header().replace(b'Host: chatgpt.com', b'Host: auth.openai.com'), header() + b'GET / HTTP/1.1\r\n\r\n',
            header().replace(b'\r\n\r\n', b'\r\nContent-Length: 1\r\n\r\n')]
        for value in variants:
            with self.subTest(value=value), self.assertRaises(BoundaryError): connect_header(value, policy())

    def test_public_dns_is_strict_for_all_answers_and_translation_aliases(self):
        self.assertEqual(str(public_address('8.8.8.8')), '8.8.8.8')
        self.assertEqual(str(public_address('2606:4700:4700::1111')), '2606:4700:4700::1111')
        denied = ['127.0.0.1', '10.2.3.4', '100.64.0.1', '169.254.169.254', '192.0.0.9', '192.168.1.1',
            '198.18.0.1', '192.0.2.1', '224.0.0.1', '240.0.0.1', '::1', 'fe80::1', 'fd00::1',
            '::ffff:8.8.8.8', '64:ff9b::808:808', '2002:0808:0808::1', '2001:db8::1', '3fff::1', '8.8.8.8%lo']
        for address in denied:
            with self.subTest(address=address), self.assertRaises(BoundaryError): public_address(address)
        self.assertEqual(checked_answers([[int(socket.AF_INET), '8.8.8.8']]), ((int(socket.AF_INET), '8.8.8.8'),))
        with self.assertRaises(BoundaryError): checked_answers([[int(socket.AF_INET), '8.8.8.8'], [int(socket.AF_INET), '127.0.0.1']])
        with self.assertRaises(BoundaryError): checked_answers([[int(socket.AF_INET6), '8.8.8.8']])
        with self.assertRaises(BoundaryError): replace(policy(), hosts=('api.openai.com',))

    def test_real_ssl_clienthello_and_fragmented_handshake_require_visible_exact_sni(self):
        raw = hello(); self.assertEqual(client_hello_sni(raw), 'chatgpt.com')
        self.assertIsNone(client_hello_sni(raw[:8]))
        body = raw[5:]; parts = (body[:45], body[45:])
        fragmented = b''.join(b'\x16\x03\x03' + len(p).to_bytes(2, 'big') + p for p in parts)
        self.assertEqual(client_hello_sni(fragmented), 'chatgpt.com')
        for value in (raw.replace(b'\x16', b'\x17', 1), raw + b'extra', b'GET / HTTP/1.1\r\n\r\n'):
            with self.assertRaises(BoundaryError): client_hello_sni(value)

    def test_encrypted_or_duplicate_server_name_extension_is_rejected(self):
        raw = bytearray(hello()); body = raw[5:]
        pos = 4 + 2 + 32; pos += 1 + body[pos]
        pos += 2 + int.from_bytes(body[pos:pos + 2], 'big'); pos += 1 + body[pos]
        extension_size = int.from_bytes(body[pos:pos + 2], 'big')
        body[pos:pos + 2] = (extension_size + 4).to_bytes(2, 'big')
        body += b'\xfe\x0d\x00\x00'; body[1:4] = (len(body) - 4).to_bytes(3, 'big')
        value = bytes(raw[:3]) + len(body).to_bytes(2, 'big') + bytes(body)
        with self.assertRaises(BoundaryError): client_hello_sni(value)

    def test_budget_is_shared_finite_and_cannot_be_reopened_or_extended(self):
        budget = RelayBudget(replace(policy(), connections=1, total_connections=1, bytes_limit=8), 10, clock=lambda: 100.)
        budget.begin()
        with self.assertRaises(BoundaryError): budget.begin()
        budget.charge(8)
        with self.assertRaises(BoundaryError): budget.charge(1)
        budget.finish()
        with self.assertRaises(BoundaryError): budget.begin()

    def test_native_dns_dial_and_listener_entries_are_closed_before_io_even_with_changed_marker(self):
        native = NativeRelayIO(); native.simulated = True
        with mock.patch('socket.socket', side_effect=AssertionError('no native socket')), \
             mock.patch('subprocess.Popen', side_effect=AssertionError('no resolver process')):
            for action in (lambda: native.connect('chatgpt.com', 1.),
                           lambda: handle_connection(None, native, None),
                           lambda: create_listener(None, None, None, None),
                           lambda: serve_owned(None, None, None, None, None, None, None)):
                with self.assertRaises(BoundaryError): action()


class RelayStreamTests(unittest.TestCase):
    def test_mismatched_tls_name_never_reaches_dns_or_upstream(self):
        client, accepted = socket.socketpair(); upstream, other = socket.socketpair()
        io = RecordedRelayIO([upstream]); outcome = []
        thread = threading.Thread(target=lambda: outcome.append(handle_connection(accepted, io, RelayBudget(policy(), 3))))
        thread.start(); client.settimeout(2)
        try:
            client.sendall(header()); self.assertEqual(client.recv(4096), OK)
            client.sendall(hello('auth.openai.com')); self.assertEqual(client.recv(1), b'')
            thread.join(2); self.assertFalse(thread.is_alive()); self.assertEqual(outcome, ['DENIED_HELLO']); self.assertEqual(io.calls, [])
        finally: client.close(); upstream.close(); other.close(); thread.join(2)

    @unittest.skipUnless(shutil.which('openssl'), 'local TLS fixture needs system openssl; no install is attempted')
    def test_real_end_to_end_tls_over_opaque_unix_pair_relay(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); key, cert = root / 'synthetic-key.pem', root / 'synthetic-cert.pem'
            subprocess.run((shutil.which('openssl'), 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                '-keyout', str(key), '-out', str(cert), '-subj', '/CN=chatgpt.com', '-addext', 'subjectAltName=DNS:chatgpt.com'),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10, check=True)
            server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); server_context.load_cert_chain(cert, key)
            client_context = ssl.create_default_context(cafile=str(cert))
            client, accepted = socket.socketpair(); upstream, server = socket.socketpair()
            for stream in (client, server): stream.settimeout(3)
            io = RecordedRelayIO([upstream]); outcomes, response, server_errors = [], [], []
            relay = threading.Thread(target=lambda: outcomes.append(handle_connection(accepted, io, RelayBudget(policy(), 5))))
            def remote():
                try:
                    with server_context.wrap_socket(server, server_side=True) as secured:
                        response.append(secured.recv(1024)); secured.sendall(b'synthetic encrypted response')
                except ssl.SSLError: server_errors.append('LOCAL_TLS_FIXTURE_FAILED')
            remote_thread = threading.Thread(target=remote); relay.start(); remote_thread.start()
            try:
                client.sendall(header()); self.assertEqual(client.recv(4096), OK)
                try:
                    with client_context.wrap_socket(client, server_hostname='chatgpt.com') as secured:
                        secured.sendall(b'synthetic encrypted request'); self.assertEqual(secured.recv(1024), b'synthetic encrypted response')
                except ssl.SSLError:
                    relay.join(3); self.fail('local TLS fixture failed; relay status=' + repr(outcomes) + '; upstream calls=' + str(len(io.calls)))
                remote_thread.join(3); relay.join(3)
                self.assertFalse(remote_thread.is_alive()); self.assertFalse(relay.is_alive())
                self.assertEqual(server_errors, [])
                self.assertEqual(response, [b'synthetic encrypted request']); self.assertEqual(io.calls, ['chatgpt.com'])
            finally:
                client.close(); server.close(); upstream.close(); accepted.close()
                remote_thread.join(2); relay.join(2)


class RelayOwnershipTests(WorkerFixture):
    def setup_relay(self):
        ident, plan, deadline = self.staged()
        cg = CgroupPolicy('/sys/fs/cgroup/worker.service/jobs', self.binding.identity)
        driver = RecordedCgroups(cg); scopes = CgroupRegistry(self.ledger, driver); scopes.reserve(ident, plan)
        rp = replace(policy(), worker_binding_digest=self.binding.identity)
        registry = RelayRegistry(scopes, rp, clock=lambda: self.now[0])
        return ident, plan, driver, scopes, registry

    def test_relay_is_single_dispatch_and_cannot_close_before_same_owned_scope_is_empty(self):
        ident, plan, driver, scopes, relay = self.setup_relay()
        lease = relay.reserve(ident, plan); self.assertEqual(relay.reserve(ident, plan), lease)
        relay.dispatch(ident, plan); relay.observed(ident, plan)
        with self.assertRaises(BoundaryError): relay.dispatch(ident, plan)
        with self.assertRaises(BoundaryError): relay.reserve(ident, plan)
        relay.fence(ident, plan); driver.live[ident] = True
        stopped = scopes.drain(ident, plan)
        with self.assertRaises(BoundaryError): relay.closed(ident, plan, replace(stopped, scope_digest='f' * 64))
        relay.closed(ident, plan, stopped)
        self.assertEqual(self.ledger.db.execute('SELECT state FROM worker_relays').fetchone()[0], 'CLOSED')
        self.assertEqual(driver.kills, [ident])

    def test_restart_keeps_unknown_relay_and_expiry_cannot_create_a_fresh_lease(self):
        ident, plan, driver, scopes, relay = self.setup_relay()
        lease = relay.reserve(ident, plan); relay.dispatch(ident, plan)
        restarted = RelayRegistry(scopes, relay.policy, clock=lambda: self.now[0])
        with self.assertRaises(BoundaryError): restarted.dispatch(ident, plan)
        with self.assertRaises(BoundaryError): restarted.reserve(ident, plan)
        self.now[0] = lease.deadline
        with self.assertRaises(BoundaryError): restarted.reserve(ident, plan)


if __name__ == '__main__': unittest.main()
