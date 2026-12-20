"""Peer exchange: relay from seq 1, sender rule, network chain first, revocation by seq, certificates, addresses."""
from contextlib import closing
import json
import unittest

import peer_fixture as fixture
from peernode import exchange, identity, store
from peernode.crypto import PeerError, cert_fingerprint


def message_line(entries, certs, have=None, to=None):
    body = {'have': have or {}, 'entries': entries, 'certs': certs, 'offer': fixture.OFF}
    if to is not None:
        body.update(v=1, to=to)
    return json.dumps(body).encode()


class ExchangeTests(unittest.TestCase):
    def setUp(self):
        self.net = fixture.Network(self)
        self.alice, self.bob, self.hub = (self.net.member(name) for name in ('alice', 'bob', 'hub'))

    def test_the_sender_offer_is_checked_and_an_older_member_may_send_none(self):
        answer = {'have': {}, 'entries': [], 'certs': {}}
        self.assertIsNotNone(exchange.parse_message(json.dumps(answer).encode(), request=False))
        answer['offer'] = {'state': 'limited', 'until': 1}
        self.assertIsNotNone(exchange.parse_message(json.dumps(answer).encode(), request=False))
        request = dict(answer, v=1, to='hub', offer={'state': 'busy', 'until': 0})
        self.assertIsNone(exchange.parse_message(json.dumps(request).encode(), request=True))

    def test_unknown_authors_arrive_from_seq_one_through_a_relay(self):
        fixture.lesson(self.alice, 'Relayed lesson one.')
        fixture.lesson(self.alice, 'Relayed lesson two.')
        self.assertEqual(fixture.deliver(self.alice, self.hub), 2)
        self.assertEqual(fixture.deliver(self.hub, self.bob), 2)
        self.assertEqual([row['seq'] for row in fixture.rows(self.bob, 'alice')], [1, 2])

    def test_a_pushed_entry_of_another_member_is_refused(self):
        fixture.lesson(self.alice, 'Only alice may push this.')
        fixture.deliver(self.alice, self.bob)
        self.assertEqual(fixture.deliver(self.bob, self.hub, sender='bob'), 0)
        self.assertEqual(fixture.rows(self.hub, 'alice'), [])

    def keyholder_revokes(self, member, after_seq):
        keyholder = self.net.owner_member()
        with closing(keyholder.open()) as db:
            keyholder.append_network(db, cert_fingerprint(member.own_pem()), after_seq, fixture.PASSPHRASE)
        return keyholder

    def test_a_pushed_revoke_applies_before_member_entries(self):
        for number in range(3):
            fixture.lesson(self.alice, 'Alice lesson %d.' % number)
        keyholder = self.keyholder_revokes(self.alice, 1)
        fixture.deliver(keyholder, self.alice, authors=[exchange.NETWORK])
        with closing(self.alice.open()) as db:
            entries, certs = exchange.outgoing(db, {}, [exchange.NETWORK, 'alice'])
        self.assertEqual([item['entry']['node'] for item in entries[:1]], [exchange.NETWORK])
        message = exchange.parse_message(message_line(entries, certs), request=False)
        with closing(self.hub.open()) as db:
            app = self.hub.applier(db, fixture.Screenless())
            groups = app.groups(message['entries'])
            app.apply_network(groups.pop(exchange.NETWORK))
            self.assertEqual(app.apply_members(groups, message['certs']), 0)   # The head (seq 3) is above after_seq.
            self.assertIn(cert_fingerprint(self.alice.own_pem()), store.revoked(db))

    def test_a_forged_revoke_is_refused(self):
        with closing(self.alice.open()) as db, store.transaction(db):
            entry = {'v': 1, 'node': exchange.NETWORK, 'seq': 1, 'prev': store.ZERO, 'kind': 'revoke',
                     'fingerprint': cert_fingerprint(self.bob.own_pem()), 'after_seq': 0}
            sig = self.alice.tool.sign(self.alice.folder / identity.NODE_KEY, exchange.canonical(entry))
            store.insert(db, exchange.NETWORK, 1, exchange.digest(entry), store.ZERO, 'revoke',
                         {'fingerprint': entry['fingerprint'], 'after_seq': 0}, sig, cert_fingerprint(self.net.network_pem),
                         None, False, 0)
        fixture.deliver(self.alice, self.hub, authors=[exchange.NETWORK])
        with closing(self.hub.open()) as db:
            self.assertEqual(store.revoked(db), {})
            self.assertEqual(store.head(db, exchange.NETWORK)[0], 0)

    def test_revoke_drops_only_entries_above_after_seq_and_the_rest_still_verify(self):
        for number in range(4):
            fixture.lesson(self.alice, 'Alice lesson %d.' % number)
        fixture.deliver(self.alice, self.hub)
        keyholder = self.keyholder_revokes(self.alice, 2)
        fixture.deliver(keyholder, self.hub, authors=[exchange.NETWORK])
        self.assertEqual([row['seq'] for row in fixture.rows(self.hub, 'alice')], [1, 2])
        with closing(self.hub.open()) as db:
            entries, certs = exchange.outgoing(db, {}, exchange.relay_authors(db))
        self.assertIn(cert_fingerprint(self.alice.own_pem()), certs)   # The revoked certificate rides along.
        self.assertEqual(fixture.deliver(self.hub, self.bob), 2)
        self.assertEqual([row['seq'] for row in fixture.rows(self.bob, 'alice')], [1, 2])
        with closing(keyholder.open()) as db:   # Repeating the revoke is a no-op.
            self.assertFalse(store.apply_revocation(db, cert_fingerprint(self.alice.own_pem()), 0, 0))
            self.assertEqual(store.revoked(db)[cert_fingerprint(self.alice.own_pem())], 2)

    def test_a_network_chain_over_40_entries_is_refused(self):
        keyholder = self.net.owner_member()
        with closing(keyholder.open()) as db:
            for number in range(40):
                keyholder.append_network(db, '%064x' % (number + 1), 0, fixture.PASSPHRASE)
            with self.assertRaises(PeerError):
                keyholder.append_network(db, '%064x' % 99, 0, fixture.PASSPHRASE)
        fixture.deliver(keyholder, self.hub, authors=[exchange.NETWORK])
        self.assertEqual(len(fixture.rows(self.hub, exchange.NETWORK)), 40)
        with closing(self.hub.open()) as db:
            top, digest = store.head(db, exchange.NETWORK)
        extra = {'v': 1, 'node': exchange.NETWORK, 'seq': top + 1, 'prev': digest, 'kind': 'revoke',
                 'fingerprint': '%064x' % 77, 'after_seq': 0}
        sig = keyholder.tool.sign(self.net.owner / identity.NETWORK_KEY, exchange.canonical(extra), fixture.PASSPHRASE)
        line = message_line([{'entry': extra, 'sig': sig, 'fp': cert_fingerprint(self.net.network_pem)}], {})
        message = exchange.parse_message(line, request=False)
        with closing(self.hub.open()) as db:
            self.hub.applier(db).apply_network(message['entries'])
            self.assertEqual(store.head(db, exchange.NETWORK)[0], 40)

    def test_a_second_certificate_for_a_known_name_waits_for_the_revoke(self):
        fixture.lesson(self.alice, 'Before rotation.')
        fixture.deliver(self.alice, self.bob)
        old = cert_fingerprint(self.alice.own_pem())
        identity.member_init(self.alice.folder, self.alice.tool, 'alice', rotate=True)
        output, _ = identity.register(self.net.owner, self.net.owner_tool, self.alice.folder / identity.NODE_CSR,
                                      'alice', fixture.PASSPHRASE, replace=old)
        identity.join(self.alice.folder, self.alice.tool, output, self.net.owner / identity.NETWORK_CRT,
                      self.net.fingerprint)
        with closing(self.alice.open()) as db:
            self.alice.remember_own_cert(db)
        fixture.lesson(self.alice, 'After rotation.')
        self.assertEqual(fixture.deliver(self.alice, self.bob), 0)
        keyholder = self.net.owner_member()
        with closing(keyholder.open()) as db:
            keyholder.append_network(db, old, 1, fixture.PASSPHRASE)
        fixture.deliver(keyholder, self.bob, authors=[exchange.NETWORK])
        self.assertEqual(fixture.deliver(self.alice, self.bob), 1)

    def test_a_newer_address_entry_replaces_the_older_one(self):
        with closing(self.alice.open()) as db:
            self.alice.append_own(db, 'address', {'host': '10.0.0.5', 'port': 7000, 'mode': 'local'})
            self.alice.append_own(db, 'address', {'host': '10.0.0.6', 'port': 7001, 'mode': 'local'})
        fixture.deliver(self.alice, self.bob)
        with closing(self.bob.open()) as db:
            self.assertEqual(store.addresses(db), {'alice': {'host': '10.0.0.6', 'port': 7001, 'mode': 'local'}})
        with closing(self.alice.open()) as db:
            self.alice.append_own(db, 'address', {'host': '', 'port': 0, 'mode': 'off'})
        fixture.deliver(self.alice, self.bob)
        with closing(self.bob.open()) as db:
            self.assertEqual(store.addresses(db), {})

    def test_malformed_lines_are_refused(self):
        for line in (b'{', b'[]', message_line([{'entry': {'v': 2}}], {}), b'x' * (exchange.MAX_LINE + 1),
                     message_line([], {}, to='Bad Name')):
            with self.subTest(line=line[:30]):
                self.assertIsNone(exchange.parse_message(line, request=b'"to"' in line))

    def test_a_json_true_is_never_version_1(self):
        request = {'v': True, 'to': 'bob', 'have': {}, 'entries': [], 'certs': {}, 'offer': {'state': 'off', 'until': 0}}
        prompt = {'v': True, 'to': 'bob', 'kind': 'prompt', 'text': 'hello'}
        for message in (request, prompt):
            with self.subTest(kind=message.get('kind', 'exchange')):
                self.assertIsNone(exchange.parse_message(json.dumps(message).encode(), request=True))
                self.assertIsNotNone(exchange.parse_message(json.dumps(dict(message, v=1)).encode(), request=True))
        entry = {'v': 1, 'node': 'alice', 'seq': 1, 'prev': '0' * 64, 'kind': 'lesson', 'topic': 'a', 'text': 'b'}
        self.assertTrue(exchange.valid_entry(entry))
        self.assertFalse(exchange.valid_entry(dict(entry, v=True)))


if __name__ == '__main__':
    unittest.main()
