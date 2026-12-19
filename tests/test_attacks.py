"""A malicious member or relay: network stubs, one bad answer among many."""
from contextlib import closing
import json
import time
import unittest
from unittest.mock import patch

import peer_fixture as fixture
from peernode import client, exchange, server, store


def answer(entries, certs):
    return json.dumps({'have': {}, 'entries': entries, 'certs': certs}).encode()


class AttackTests(unittest.TestCase):
    def setUp(self):
        self.net = fixture.Network(self)
        self.alice, self.bob = self.net.member('alice'), self.net.member('bob')

    def test_a_network_stub_is_malformed_and_an_honest_revoke_still_applies(self):
        keyholder = self.net.owner_member()
        with closing(keyholder.open()) as db:
            keyholder.append_network(db, 'a' * 64, 0, fixture.PASSPHRASE)
            keyholder.append_network(db, 'b' * 64, 0, fixture.PASSPHRASE)
            rows = [dict(row) for row in store.rows_between(db, exchange.NETWORK, 1, 2)]
        stub = {'stub': {'node': exchange.NETWORK, 'seq': 1, 'hash': rows[0]['hash'], 'prev': rows[0]['prev']}}
        self.assertIsNone(exchange.parse_wire(stub))
        line = answer([stub, {'entry': store.entry_of(rows[1]), 'sig': rows[1]['sig'], 'fp': rows[1]['fp']}], {})
        self.assertIsNone(exchange.parse_message(line, request=False))
        with closing(self.bob.open()) as db:
            self.assertEqual(client.absorb(self.bob, db, ('mallory', 'c' * 64, line), fixture.Screenless()), 0)
        fixture.deliver(keyholder, self.bob, authors=[exchange.NETWORK])
        with closing(self.bob.open()) as db:
            self.assertEqual(set(store.revoked(db)), {'a' * 64, 'b' * 64})

    def test_one_failing_answer_does_not_cancel_the_other_peers(self):
        keyholder = self.net.owner_member()
        with closing(keyholder.open()) as db:
            keyholder.append_network(db, 'd' * 64, 0, fixture.PASSPHRASE)
        hub, mallory = self.net.member('hub'), self.net.member('mallory')
        fixture.deliver(keyholder, hub, authors=[exchange.NETWORK])
        fixture.lesson(self.alice, 'A lesson the honest hub relays.')
        fixture.deliver(self.alice, hub)
        honest, bad = fixture.listen(self, hub, fixture.Screenless()), fixture.listen(self, mallory, fixture.Screenless())
        fixture.seeds(self.bob, bad, honest)
        real = client.absorb

        def absorb(node, db, outcome, screen):
            if outcome[0] == 'mallory':
                raise RuntimeError('a malformed answer')
            return real(node, db, outcome, screen)

        with patch.object(client, 'absorb', side_effect=absorb):
            summary = client.ask(self.bob, fixture.Screenless())
        self.assertEqual((summary['contacted'], summary['offline']), (['hub'], ['127.0.0.1:%d' % bad.port]))
        self.assertEqual(len(fixture.rows(self.bob, 'alice')), 1)
        with closing(self.bob.open()) as db:
            self.assertIn('d' * 64, store.revoked(db))

    def test_a_slot_survives_any_exception_and_serve_keeps_answering(self):
        listener = fixture.listen(self, self.alice, fixture.Screenless(), slots=1)
        fixture.lesson(self.alice, 'Served after a failed connection.')
        fixture.seeds(self.bob, listener)
        with patch.object(server, 'respond', side_effect=RuntimeError('a malformed request')), \
                patch('threading.excepthook') as escaped:
            self.assertEqual(client.ask(self.bob, fixture.Screenless())['contacted'], [])
            time.sleep(0.5)   # The slot thread ends after the socket closes.
        escaped.assert_not_called()
        self.assertEqual(client.ask(self.bob, fixture.Screenless())['contacted'], ['alice'])
        self.assertEqual(len(fixture.rows(self.bob, 'alice')), 1)


if __name__ == '__main__':
    unittest.main()
