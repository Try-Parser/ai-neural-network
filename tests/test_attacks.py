"""A malicious member or relay: stubs, one bad answer among many, forks shown only by signed history, reset."""
from contextlib import closing
import json
import shutil
import time
import unittest
from unittest.mock import patch

import peer_fixture as fixture
from peernode import client, exchange, node as nodes, review, server, store
from peernode.crypto import cert_fingerprint


def answer(entries, certs):
    return json.dumps({'have': {}, 'entries': entries, 'certs': certs}).encode()


def state(member, author):
    with closing(member.open()) as db:
        row = db.execute('SELECT state, common FROM authors WHERE author=?', (author,)).fetchone()
    return tuple(row) if row else None


def full(row):
    return {'entry': store.entry_of(row), 'sig': row['sig'], 'fp': row['fp']}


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

    def test_a_stub_with_a_forged_prev_refuses_the_batch_and_marks_no_fork(self):
        for text in ('one lesson here', 'two lesson here', 'three lesson here'):
            fixture.lesson(self.alice, text)
        with closing(self.alice.open()) as db:
            rows = [dict(row) for row in store.rows_between(db, 'alice', 1, 3)]
            certs = {rows[2]['fp']: store.cert(db, rows[2]['fp'])['pem']}
        with closing(self.bob.open()) as db:
            app = self.bob.applier(db, fixture.Screenless())
            first = exchange.parse_message(answer([full(rows[0])], certs), request=False)
            self.assertEqual(app.apply_members(app.groups(first['entries']), first['certs']), 1)
            forged = [{'stub': {'node': 'alice', 'seq': 2, 'hash': rows[1]['hash'], 'prev': 'f' * 64}}, full(rows[2])]
            message = exchange.parse_message(answer(forged, certs), request=False)
            self.assertEqual(app.apply_members(app.groups(message['entries']), message['certs']), 0)
        self.assertEqual(state(self.bob, 'alice'), ('ok', None))
        self.assertEqual([row['seq'] for row in fixture.rows(self.bob, 'alice')], [1])

    def test_a_signed_second_history_marks_a_fork_and_reset_keeps_the_common_part(self):
        for text in ('First shared lesson.', 'Second shared lesson.'):
            fixture.lesson(self.alice, text)
        shutil.copytree(self.alice.folder, self.net.base / 'thief')
        thief = nodes.Node(self.net.base / 'thief')
        fixture.lesson(self.alice, 'Third lesson of the real history.')
        fixture.lesson(thief, 'Third lesson of the other history.')
        fixture.lesson(thief, 'Fourth lesson of the other history.')
        self.assertEqual(fixture.deliver(self.alice, self.bob), 3)
        self.assertEqual(fixture.deliver(thief, self.bob), 0)
        self.assertEqual(state(self.bob, 'alice'), ('forked', 2))
        self.assertEqual(cert_fingerprint(thief.own_pem()), cert_fingerprint(self.alice.own_pem()))
        answers = lambda prompt: 'y' if 'fetch again' in prompt else 's'
        done = review.review(self.bob, fixture.Screenless(), read=answers, write=lambda *a: None, terminal=True)
        self.assertEqual(done['reset'], 1)
        self.assertEqual([row['seq'] for row in fixture.rows(self.bob, 'alice')], [1, 2])
        self.assertEqual(state(self.bob, 'alice'), ('ok', None))
        self.assertEqual(fixture.deliver(self.alice, self.bob), 1)


if __name__ == '__main__':
    unittest.main()
