"""Peer serve: strangers refused before any read or subprocess, revoked members, deadlines, limits, lock."""
from contextlib import closing
import socket
import ssl
import subprocess
import threading
import time
import unittest
from unittest.mock import patch

import peer_fixture as fixture
from peernode import client, identity, lock, server, store
from peernode.crypto import OpenSSL, PeerError, cert_fingerprint


def counts(member):
    with closing(member.open()) as db:
        row = db.execute('SELECT SUM(accepted), SUM(refused) FROM usage').fetchone()
    return tuple(value or 0 for value in row)


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.net = fixture.Network(self)
        self.hub, self.alice = self.net.member('hub'), self.net.member('alice')

    def test_a_stranger_is_refused_in_the_handshake_before_any_read_or_subprocess(self):
        rogue = self.net.base / 'rogue'
        identity.prepare_folder(rogue)
        rogue_tool = OpenSSL(self.net.openssl, rogue)
        identity.network_init(rogue, rogue_tool, fixture.PASSPHRASE)
        stranger = self.net.member('stranger', join=False)
        output, _ = identity.register(rogue, rogue_tool, stranger / identity.NODE_CSR, 'stranger', fixture.PASSPHRASE)
        listener = fixture.listen(self, self.hub, fixture.Screenless())
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
        context.load_cert_chain(output, stranger / identity.NODE_KEY)
        calls = []
        real = subprocess.run
        with patch('peernode.crypto.subprocess.run', side_effect=lambda *a, **k: calls.append(a) or real(*a, **k)), \
                patch('peernode.server.read_line', side_effect=AssertionError('read after a failed handshake')) as reader:
            with socket.create_connection(('127.0.0.1', listener.port)) as raw:
                with self.assertRaises((ssl.SSLError, OSError)):
                    with context.wrap_socket(raw) as tls:
                        tls.sendall(b'{}\n')
                        tls.recv(10)
            time.sleep(0.3)
        self.assertEqual(calls, [])
        reader.assert_not_called()

    def test_a_revoked_member_is_refused_after_the_handshake(self):
        keyholder = self.net.owner_member()
        with closing(keyholder.open()) as db:
            keyholder.append_network(db, cert_fingerprint(self.alice.own_pem()), 0, fixture.PASSPHRASE)
        fixture.deliver(keyholder, self.hub, authors=['peer-network'])
        listener = fixture.listen(self, self.hub, fixture.Screenless())
        fixture.lesson(self.alice, 'Should not arrive.')
        fixture.seeds(self.alice, listener)
        with patch('peernode.server.respond', wraps=server.respond) as respond:
            self.assertEqual(client.ask(self.alice, fixture.Screenless())['contacted'], [])
            time.sleep(0.3)
        respond.assert_not_called()   # Refused by the TLS identity check, before any line is read.
        self.assertEqual(fixture.rows(self.hub, 'alice'), [])

    def test_a_caller_revoked_by_the_chain_it_pushes_gets_no_answer(self):
        keyholder = self.net.owner_member()
        with closing(keyholder.open()) as db:
            keyholder.append_network(db, cert_fingerprint(self.alice.own_pem()), 0, fixture.PASSPHRASE)
        fixture.deliver(keyholder, self.alice, authors=['peer-network'])
        bob = self.net.member('bob')
        fixture.lesson(bob, 'A lesson the hub would relay.')
        fixture.deliver(bob, self.hub)
        listener = fixture.listen(self, self.hub, fixture.Screenless())
        fixture.seeds(self.alice, listener)
        self.assertEqual(client.ask(self.alice, fixture.Screenless())['contacted'], [])
        self.assertEqual(fixture.rows(self.alice, 'bob'), [])
        with closing(self.hub.open()) as db:
            self.assertIn(cert_fingerprint(self.alice.own_pem()), store.revoked(db))

    def test_a_one_byte_per_second_client_loses_its_slot_at_the_deadline(self):
        listener = fixture.listen(self, self.hub, fixture.Screenless(), deadline=2.0)
        slow = socket.create_connection(('127.0.0.1', listener.port))
        started, closed = time.monotonic(), None
        trickle = iter(b'\x16\x03\x01\x02\x00' + b'\x01' * 10)   # A TLS record header, then one byte a second.
        try:
            while time.monotonic() - started < 6:
                try:
                    slow.sendall(bytes([next(trickle)]))
                    slow.settimeout(1.0)
                    if slow.recv(1) == b'':
                        closed = time.monotonic() - started
                        break
                except socket.timeout:
                    continue
                except OSError:
                    closed = time.monotonic() - started
                    break
        finally:
            slow.close()
        self.assertIsNotNone(closed)
        self.assertGreater(closed, 1.5)   # Held until the absolute deadline, then closed.
        self.assertLess(closed, 4.0)
        fixture.seeds(self.alice, listener)
        self.assertEqual(client.ask(self.alice, fixture.Screenless())['contacted'], ['hub'])   # The slot came back.

    def test_four_slots_then_refusal(self):
        listener = fixture.listen(self, self.hub, fixture.Screenless(), deadline=3.0)
        idle = [socket.create_connection(('127.0.0.1', listener.port)) for _ in range(4)]
        self.addCleanup(lambda: [sock.close() for sock in idle])
        time.sleep(0.3)
        fixture.seeds(self.alice, listener)
        self.assertEqual(client.ask(self.alice, fixture.Screenless(), deadline_seconds=1.0)['contacted'], [])
        self.assertEqual(listener.state['peak_slots'], 4)

    def test_rate_limits_per_source_and_in_total(self):
        now = [0.0]
        limits = server.Limits(clock=lambda: now[0])
        self.assertEqual([limits.allow('192.0.2.1') for _ in range(11)], [True] * 10 + [False])
        same_64 = [limits.allow('2001:db8::%x' % number) for number in range(1, 12)]   # One IPv6 /64 is one source.
        self.assertEqual(same_64, [True] * 10 + [False])
        self.assertTrue(all(limits.allow('198.51.100.%d' % number) for number in range(1, 41)))
        self.assertFalse(limits.allow('203.0.113.9'))   # 60 per minute in total.
        now[0] = 61.0
        self.assertTrue(limits.allow('192.0.2.1'))

    def test_listen_address_check(self):
        with self.assertRaises(PeerError):
            server.listen_address('public', '0.0.0.0', 9000)
        with self.assertRaises(PeerError):
            server.listen_address('local', '127.0.0.1', 9000)
        self.assertEqual(server.listen_address('local', '10.1.2.3', 9000), '10.1.2.3')
        self.assertEqual(server.listen_address('public', '127.0.0.1', 9000), '127.0.0.1')

    def test_single_instance_lock_retries_once_then_names_the_holder(self):
        path = self.net.base / 'serve.lock'
        held, release = threading.Event(), threading.Event()

        def holder():
            with lock.single_instance(path):
                held.set()
                release.wait(5)

        thread = threading.Thread(target=holder)
        thread.start()
        held.wait(5)
        started = time.monotonic()
        with self.assertRaises(PeerError) as caught:
            with lock.single_instance(path, retry_after=0.3):
                pass
        self.assertGreaterEqual(time.monotonic() - started, 0.3)
        self.assertIn('already running', str(caught.exception))
        threading.Timer(0.1, release.set).start()
        with lock.single_instance(path, retry_after=1.0):   # A restart racing the old process wins on the retry.
            pass
        thread.join(5)

    def test_counters_are_written_without_addresses(self):
        listener = fixture.listen(self, self.hub, fixture.Screenless())
        fixture.seeds(self.alice, listener)
        client.ask(self.alice, fixture.Screenless())
        listener.flush()
        accepted, _ = counts(self.hub)
        self.assertEqual(accepted, 1)
        with closing(self.hub.open()) as db:
            dump = '\n'.join(db.iterdump())
        self.assertNotIn('127.0.0.1', dump)


if __name__ == '__main__':
    unittest.main()
