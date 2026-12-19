"""Peer client: seeds then learned listeners, own-subnet rule for local entries, CN check, at most 8 per call."""
from contextlib import closing
import unittest

import peer_fixture as fixture
from peernode import client, store
from peernode.crypto import cert_fingerprint


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.net = fixture.Network(self)
        self.hub, self.alice, self.bob = (self.net.member(name) for name in ('hub', 'alice', 'bob'))

    def share(self, member, host, port, mode='public'):
        with closing(member.open()) as db:
            member.append_own(db, 'address', {'host': host, 'port': port, 'mode': mode})

    def test_a_seed_first_then_a_listener_learned_from_relayed_entries(self):
        hub = fixture.listen(self, self.hub, fixture.Screenless())
        alice = fixture.listen(self, self.alice, fixture.Screenless())
        self.share(self.alice, '127.0.0.1', alice.port)
        fixture.lesson(self.alice, 'Shared by alice.')
        fixture.seeds(self.alice, hub)
        client.ask(self.alice, fixture.Screenless())
        fixture.seeds(self.bob, hub)
        first = client.ask(self.bob, fixture.Screenless())
        self.assertEqual(first['contacted'], ['hub'])
        second = client.ask(self.bob, fixture.Screenless())
        self.assertEqual(sorted(second['contacted']), ['alice', 'hub'])
        with closing(self.bob.open()) as db:
            order = [target[2] for target in client.candidates(self.bob, db, set())]
        self.assertEqual(order, [None, 'alice'])   # Seeds first, then learned listeners.

    def test_local_entries_only_inside_the_callers_subnet(self):
        self.share(self.alice, '10.1.2.3', 7000, 'local')
        self.share(self.hub, 'fd00:1:2:3::9', 7000, 'local')
        fixture.deliver(self.alice, self.bob)
        fixture.deliver(self.hub, self.bob)
        with closing(self.bob.open()) as db:
            def names(mine):
                return sorted(target[2] for target in client.candidates(self.bob, db, mine))
            self.assertEqual(names({'10.1.2.40'}), ['alice'])
            self.assertEqual(names({'10.1.3.40'}), [])
            self.assertEqual(names({'fd00:1:2:3::1'}), ['hub'])
            self.assertEqual(names({'fd00:1:2:4::1'}), [])

    def test_the_certificate_must_name_the_member_the_address_claims(self):
        hub = fixture.listen(self, self.hub, fixture.Screenless())
        self.share(self.alice, '127.0.0.1', hub.port)   # Alice claims the hub's address.
        fixture.deliver(self.alice, self.bob)
        summary = client.ask(self.bob, fixture.Screenless())
        self.assertEqual(summary['contacted'], [])
        self.assertEqual(summary['offline'], ['alice'])

    def test_at_most_eight_listeners_per_call(self):
        self.bob.config['seeds'] = ['192.0.2.%d:7000' % number for number in range(1, 13)]
        self.bob.save_config()
        with closing(self.bob.open()) as db:
            self.assertEqual(len(client.candidates(self.bob, db, set())), client.MAX_PEERS)
        self.assertEqual(client.MAX_PEERS, 8)

    def test_a_callee_revoked_by_the_chain_it_answers_is_dropped(self):
        keyholder = self.net.owner_member()
        with closing(keyholder.open()) as db:
            keyholder.append_network(db, cert_fingerprint(self.hub.own_pem()), 0, fixture.PASSPHRASE)
        fixture.deliver(keyholder, self.hub, authors=['peer-network'])
        fixture.lesson(self.alice, 'A lesson the revoked hub relays.')
        fixture.deliver(self.alice, self.hub)
        hub = fixture.listen(self, self.hub, fixture.Screenless())
        fixture.seeds(self.bob, hub)
        self.assertEqual(client.ask(self.bob, fixture.Screenless())['stored'], 0)
        self.assertEqual(fixture.rows(self.bob, 'alice'), [])
        with closing(self.bob.open()) as db:
            self.assertIn(cert_fingerprint(self.hub.own_pem()), store.revoked(db))

    def test_a_revoked_member_is_not_contacted(self):
        self.share(self.alice, '127.0.0.1', 7999)
        fixture.deliver(self.alice, self.bob)
        keyholder = self.net.owner_member()
        with closing(keyholder.open()) as db:
            keyholder.append_network(db, cert_fingerprint(self.alice.own_pem()), 5, fixture.PASSPHRASE)
        fixture.deliver(keyholder, self.bob, authors=['peer-network'])
        with closing(self.bob.open()) as db:
            self.assertEqual(client.candidates(self.bob, db, set()), [])
            self.assertTrue(store.revoked(db))


if __name__ == '__main__':
    unittest.main()
