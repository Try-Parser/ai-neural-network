"""A malicious member or relay: stubs, one bad answer among many, forks shown only by signed history, reset."""
from contextlib import closing
import json
import os
import shutil
import subprocess
import tempfile
import time
import types
import unittest
from unittest.mock import patch

import peer_fixture as fixture
from peernode import client, exchange, node as nodes, review, server, store, verify
from peernode.crypto import OpenSSL, cert_fingerprint


def answer(entries, certs):
    return json.dumps({'have': {}, 'entries': entries, 'certs': certs, 'offer': fixture.OFF}).encode()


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

        def absorb(node, db, outcome, screen, batches=None):
            if outcome[0] == 'mallory':
                raise RuntimeError('a malformed answer')
            return real(node, db, outcome, screen, batches)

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

    def forked_copy(self, shared, ours, theirs):
        """alice and a thief holding her key: `shared` common lessons, then `ours` for alice, `theirs` for the thief."""
        for number in range(shared):
            fixture.lesson(self.alice, 'Shared lesson %d.' % number)
        shutil.copytree(self.alice.folder, self.net.base / 'thief')
        thief = nodes.Node(self.net.base / 'thief')
        for number in range(ours):
            fixture.lesson(self.alice, 'Lesson %d of the real history.' % number)
        for number in range(theirs):
            fixture.lesson(thief, 'Lesson %d of the other history.' % number)
        self.assertEqual(cert_fingerprint(thief.own_pem()), cert_fingerprint(self.alice.own_pem()))
        return thief

    def reset_by_review(self):
        answers = lambda prompt: 'y' if 'fetch again' in prompt else 's'
        done = review.review(self.bob, fixture.Screenless(), read=answers, write=lambda *a: None, terminal=True)
        self.assertEqual(done['reset'], 1)

    def test_a_fork_shown_only_by_the_link_at_the_head_resets_everything_and_refetches(self):
        thief = self.forked_copy(shared=2, ours=1, theirs=2)
        self.assertEqual(fixture.deliver(self.alice, self.bob), 3)
        self.assertEqual(fixture.deliver(thief, self.bob), 0)   # Only seq 4 is sent; its prev misses the head.
        self.assertEqual(state(self.bob, 'alice'), ('forked', 0))
        self.reset_by_review()
        self.assertEqual(fixture.rows(self.bob, 'alice'), [])
        self.assertEqual(state(self.bob, 'alice'), ('ok', None))
        self.assertEqual(fixture.deliver(self.alice, self.bob), 3)

    def test_a_split_deep_below_the_head_needs_one_reset_and_one_round(self):
        thief = self.forked_copy(shared=2, ours=4, theirs=3)   # The thief's history reached bob first.
        self.assertEqual(fixture.deliver(thief, self.bob), 5)
        self.assertEqual(fixture.deliver(self.alice, self.bob), 0)   # Only seq 6 is sent: the split depth is unknown.
        self.assertEqual(state(self.bob, 'alice'), ('forked', 0))
        self.reset_by_review()
        self.assertEqual(state(self.bob, 'alice'), ('ok', None))
        self.assertEqual(fixture.deliver(self.alice, self.bob), 6)
        self.assertEqual(state(self.bob, 'alice'), ('ok', None))
        with closing(self.alice.open()) as db:
            real = [row['hash'] for row in db.execute("SELECT hash FROM entries WHERE author='alice' ORDER BY seq")]
        self.assertEqual([row['hash'] for row in fixture.rows(self.bob, 'alice')], real)

    def test_a_batch_carrying_the_disagreeing_entry_keeps_the_exact_common_part(self):
        thief = self.forked_copy(shared=2, ours=1, theirs=2)
        self.assertEqual(fixture.deliver(self.alice, self.bob), 3)
        with closing(thief.open()) as db:
            rows = [dict(row) for row in store.rows_between(db, 'alice', 1, 4)]
            certs = {rows[-1]['fp']: store.cert(db, rows[-1]['fp'])['pem']}
        with closing(self.bob.open()) as db:
            app = self.bob.applier(db, fixture.Screenless())
            message = exchange.parse_message(answer([full(row) for row in rows], certs), request=False)
            self.assertEqual(app.apply_members(app.groups(message['entries']), message['certs']), 0)
        self.assertEqual(state(self.bob, 'alice'), ('forked', 2))
        self.reset_by_review()
        self.assertEqual([row['seq'] for row in fixture.rows(self.bob, 'alice')], [1, 2])
        self.assertEqual(fixture.deliver(self.alice, self.bob), 1)


class CertificateBudgetTests(unittest.TestCase):
    """One answer cannot make the caller check many failing new certificates on the entries path."""

    def test_the_entries_part_stops_checking_new_certificates_at_the_first_failure(self):
        net, work = fixture.Network(self), tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, work, True)
        alice, entries, certs = net.member('alice'), [], {}
        for index in range(3):   # Self-signed: the network's chain check fails for each.
            key, crt = os.path.join(work, 'k%d' % index), os.path.join(work, 'c%d.pem' % index)
            subprocess.run([net.openssl, 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256',
                            '-nodes', '-keyout', key, '-out', crt, '-days', '2', '-subj', '/CN=f%02d' % index],
                           check=True, capture_output=True)
            with open(crt, encoding='ascii') as handle:
                pem = handle.read()
            certs[cert_fingerprint(pem)] = pem
            entries.append({'entry': {'v': 1, 'node': 'f%02d' % index, 'seq': 1, 'prev': '0' * 64, 'kind': 'lesson',
                                      'topic': 'testing', 'text': 'x'}, 'sig': 'A' * 88, 'fp': cert_fingerprint(pem)})
        message = exchange.parse_message(answer(entries, certs), request=False)
        calls, real = [], OpenSSL.check_cert
        with patch.object(OpenSSL, 'check_cert', lambda tool, *args: calls.append(1) or real(tool, *args)):
            with closing(alice.open()) as db:
                app = alice.applier(db, fixture.Screenless())
                self.assertEqual(app.apply_members(app.groups(message['entries']), message['certs']), 0)
        self.assertEqual(len(calls), 1)

    def test_at_most_40_new_certificates_are_checked_per_message(self):
        calls = []
        tool = types.SimpleNamespace(check_cert=lambda network, pem: calls.append(pem) or {'name': pem},
                                     public_key=lambda pem: 'key')
        app = types.SimpleNamespace(db=types.SimpleNamespace(execute=lambda *args: []), tool=tool, network_pem='',
                                    clock=time.time)
        budget = {'left': exchange.MAX_NETWORK, 'stopped': False}
        with patch.object(verify, 'pem_fingerprint_ok', lambda fp, pem: True), \
                patch.object(store, 'cert', lambda db, fp: None), patch.object(store, 'revoked', lambda db: {}), \
                patch.object(store, 'save_cert', lambda *args: None):
            keys = [verify.known_key(app, 'm%02d' % index, 'fp%02d' % index, {'fp%02d' % index: 'm%02d' % index},
                                     budget) for index in range(exchange.MAX_NETWORK + 5)]
        self.assertEqual(len(calls), exchange.MAX_NETWORK)
        self.assertEqual(keys.count('key'), exchange.MAX_NETWORK)


if __name__ == '__main__':
    unittest.main()
