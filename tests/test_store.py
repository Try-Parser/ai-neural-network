"""Peer store: caps, flooding, format version, rotation after theft, batch fingerprints, receiver-side follow."""
import calendar
from contextlib import closing
import json
import shutil
import sqlite3
import time
import unittest

import peer_fixture as fixture
from peernode import client, exchange, identity, node as nodes, review, store
from peernode.tools import Tools
from peernode.crypto import cert_fingerprint


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.net = fixture.Network(self)

    def test_over_the_cap_the_oldest_bodies_go_and_the_chain_still_links(self):
        self.assertEqual(store.MAX_BODIES, 5000)
        alice, bob, carol = self.net.member('alice'), self.net.member('bob'), self.net.member('carol')
        for number in range(8):
            fixture.lesson(alice, 'Lesson number %d about tests.' % number)
        fixture.lesson(alice, 'refuse-me hidden lesson')
        fixture.lesson(alice, 'The newest lesson.')
        self.assertEqual(fixture.deliver(alice, bob), 10)
        with closing(bob.open()) as db, store.transaction(db):
            store.cap_bodies(db, 'alice', limit=4)
        kept = fixture.rows(bob, 'alice')
        self.assertEqual([row['hidden'] for row in kept], [2] * 6 + [0, 0, 1, 0])
        self.assertTrue(all(row['body'] is None for row in kept[:6]))
        self.assertEqual(fixture.deliver(bob, carol), 10)   # Stubs carry the dropped and hidden entries; links verify.
        self.assertEqual([row['hash'] for row in fixture.rows(carol, 'alice')], [row['hash'] for row in kept])

    def test_more_than_200_new_in_a_day_stores_nothing_and_marks_flooding(self):
        alice, bob = self.net.member('alice'), self.net.member('bob')
        for number in range(150):
            fixture.lesson(alice, 'Bulk lesson %d.' % number)
        self.assertEqual(fixture.deliver(alice, bob), 150)
        for number in range(51):
            fixture.lesson(alice, 'Second bulk lesson %d.' % number)
        self.assertEqual(fixture.deliver(alice, bob), 51)   # First sync: everything held arrived today.
        with closing(bob.open()) as db, store.transaction(db):
            db.execute("UPDATE authors SET day='2000-01-01' WHERE author='alice'")   # The first sync was another day.
        for number in range(201):
            fixture.lesson(alice, 'Later bulk lesson %d.' % number)
        self.assertEqual(fixture.deliver(alice, bob), 200)
        self.assertEqual(fixture.deliver(alice, bob), 0)
        self.assertEqual(len(fixture.rows(bob, 'alice')), 401)
        with closing(bob.open()) as db:
            self.assertEqual(db.execute("SELECT state FROM authors WHERE author='alice'").fetchone()[0], 'flooding')

    def test_after_a_full_fork_reset_a_1000_entry_history_is_accepted_in_one_day(self):
        alice, bob = self.net.member('alice'), self.net.member('bob')
        for number in range(2):
            fixture.lesson(alice, 'Early lesson %d.' % number)
        self.assertEqual(fixture.deliver(alice, bob), 2)
        with closing(bob.open()) as db, store.transaction(db):
            db.execute("UPDATE authors SET day='2000-01-01' WHERE author='alice'")   # The first sync was another day.
            store.mark_forked(db, 'alice', 0)
        answers = lambda prompt: 'y' if 'fetch again' in prompt else 's'
        done = review.review(bob, fixture.Screenless(), read=answers, write=lambda *a: None, terminal=True)
        self.assertEqual((done['reset'], fixture.rows(bob, 'alice')), (1, []))
        for number in range(998):
            fixture.lesson(alice, 'Refetched lesson %d.' % number)
        stored = sum(fixture.deliver(alice, bob) for _ in range(5))   # At most 200 entries per exchange.
        self.assertEqual(stored, 1000)
        with closing(bob.open()) as db:
            self.assertEqual(db.execute("SELECT state FROM authors WHERE author='alice'").fetchone()[0], 'ok')

    def test_format_version_older_migrates_newer_refuses_nothing_lost(self):
        alice = self.net.member('alice')
        fixture.lesson(alice, 'Kept across versions.')
        path = alice.folder / nodes.STORE
        with closing(sqlite3.connect(path)) as db:
            db.execute("DELETE FROM meta WHERE key='format'")
            db.commit()
        with closing(alice.open()) as db:
            self.assertEqual(db.execute("SELECT value FROM meta WHERE key='format'").fetchone()[0], str(store.FORMAT))
            self.assertEqual(db.execute('SELECT COUNT(*) FROM entries').fetchone()[0], 1)
        with closing(sqlite3.connect(path)) as db:
            db.execute("UPDATE meta SET value='99' WHERE key='format'")
            db.commit()
        with self.assertRaises(store.StoreError) as caught:
            alice.open()
        self.assertIn('99', str(caught.exception))
        self.assertIn(str(store.FORMAT), str(caught.exception))
        with closing(sqlite3.connect(path)) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM entries').fetchone()[0], 1)

    def test_a_format_1_store_gains_the_reason_column_and_keeps_its_entries(self):
        alice = self.net.member('alice')
        fixture.lesson(alice, 'Kept across the format 1 to 2 migration.')
        path = alice.folder / nodes.STORE
        with closing(sqlite3.connect(path)) as db:
            db.execute('ALTER TABLE entries DROP COLUMN reason')
            db.execute('ALTER TABLE authors DROP COLUMN common')
            db.execute("UPDATE meta SET value='1' WHERE key='format'")
            db.commit()
        with closing(alice.open()) as db:
            self.assertIn('reason', {row[1] for row in db.execute('PRAGMA table_info(entries)')})
            self.assertIn('common', {row[1] for row in db.execute('PRAGMA table_info(authors)')})
            self.assertEqual(db.execute("SELECT value FROM meta WHERE key='format'").fetchone()[0], str(store.FORMAT))
            self.assertEqual(db.execute('SELECT COUNT(*) FROM entries').fetchone()[0], 1)

    def test_a_newer_format_is_refused_inside_a_write_transaction(self):
        alice = self.net.member('alice')
        with closing(alice.open()) as db:
            with closing(sqlite3.connect(alice.folder / nodes.STORE)) as other:
                other.execute("UPDATE meta SET value=? WHERE key='format'", (str(store.FORMAT + 1),))
                other.commit()
            with self.assertRaises(store.StoreError):
                with store.transaction(db):
                    db.execute("INSERT INTO meta(key, value) VALUES('written', 'yes')")
            self.assertFalse(db.in_transaction)
            self.assertIsNone(db.execute("SELECT value FROM meta WHERE key='written'").fetchone())

    def test_a_revoke_drops_only_entries_its_certificate_verified(self):
        bob = self.net.member('bob')
        old, new = 'a' * 64, 'b' * 64
        with closing(bob.open()) as db, store.transaction(db):
            prev = store.ZERO
            for seq, batch_fp in ((1, new), (2, new), (3, old), (4, old)):
                digest = '%064x' % seq
                store.insert(db, 'alice', seq, digest, prev, 'lesson', {'topic': 'testing', 'text': 'x'}, None,
                             batch_fp, batch_fp, False, time.time())
                prev = digest
            store.apply_revocation(db, old, 1, time.time())
        self.assertEqual([(row['seq'], row['batch_fp']) for row in fixture.rows(bob, 'alice')], [(1, new), (2, new)])

    def test_rotation_after_theft_continues_at_own_head_and_drops_the_thief(self):
        keyholder = self.net.owner_member()
        alice, bob = self.net.member('alice'), self.net.member('bob')
        old = cert_fingerprint(alice.own_pem())
        fixture.lesson(alice, 'First good lesson.')
        fixture.lesson(alice, 'Second good lesson.')
        shutil.copytree(alice.folder, self.net.base / 'thief')
        thief = nodes.Node(self.net.base / 'thief')
        fixture.lesson(alice, 'Third good lesson, signed before the theft was known.')
        fixture.lesson(thief, 'Third forged lesson from the stolen key.')
        self.assertEqual(fixture.deliver(thief, bob), 3)
        with closing(bob.open()) as db:
            self.assertEqual({row['batch_fp'] for row in db.execute("SELECT batch_fp FROM entries WHERE author='alice'")},
                             {old})
        with closing(keyholder.open()) as db:
            keyholder.append_network(db, old, 2, fixture.PASSPHRASE)
        fixture.deliver(keyholder, bob, authors=[exchange.NETWORK])
        self.assertEqual([row['seq'] for row in fixture.rows(bob, 'alice')], [1, 2])
        identity.member_init(alice.folder, alice.tool, 'alice', rotate=True)
        output, _ = identity.register(self.net.owner, self.net.owner_tool, alice.folder / identity.NODE_CSR, 'alice',
                                      fixture.PASSPHRASE, replace=old)
        identity.join(alice.folder, alice.tool, output, self.net.owner / identity.NETWORK_CRT, self.net.fingerprint)
        with closing(alice.open()) as db:
            alice.remember_own_cert(db)
        entry = fixture.lesson(alice, 'Fourth lesson with the new key.')
        self.assertEqual(entry['seq'], 4)
        self.assertEqual(fixture.deliver(alice, bob), 2)
        real = [row['hash'] for row in fixture.rows(alice, 'alice')]
        stored = fixture.rows(bob, 'alice')
        self.assertEqual([row['hash'] for row in stored], real)
        new = cert_fingerprint(alice.own_pem())
        self.assertEqual([row['batch_fp'] for row in stored], [old, old, new, new])

    def test_follow_is_applied_by_the_receiver_only(self):
        alice, bob = self.net.member('alice'), self.net.member('bob')
        bob.config['follow'] = ['testing']
        bob.save_config()
        listener = fixture.listen(self, alice, fixture.Screenless())
        fixture.lesson(alice, 'A testing lesson.', topic='testing')
        fixture.lesson(alice, 'A review lesson.', topic='review')
        request = client.request_for(bob, 'alice')
        self.assertNotIn(b'follow', request)
        fixture.seeds(bob, listener)
        self.assertEqual(client.ask(bob, fixture.Screenless())['stored'], 2)
        result, _ = Tools(nodes.Node(bob.folder), fixture.Screenless).ask_peers('lesson')
        self.assertEqual([item['topic'] for item in result['untrusted_peer_data']], ['testing'])

    def test_a_format_3_store_gains_the_offer_columns_and_prompt_counts_and_keeps_its_peers(self):
        alice = self.net.member('alice')
        path = alice.folder / nodes.STORE
        with closing(alice.open()) as db:
            store.record_peer(db, 'bob', {'bob': 3})
        with closing(sqlite3.connect(path)) as db:
            for column in ('offer', 'offer_until', 'offer_seen'):
                db.execute('ALTER TABLE peers DROP COLUMN %s' % column)
            db.execute('DROP TABLE prompt_usage')
            db.execute("UPDATE meta SET value='3' WHERE key='format'")
            db.commit()
        with closing(alice.open()) as db:
            columns = {row[1] for row in db.execute('PRAGMA table_info(peers)')}
            self.assertTrue({'offer', 'offer_until', 'offer_seen'} <= columns)
            self.assertEqual(db.execute("SELECT value FROM meta WHERE key='format'").fetchone()[0], str(store.FORMAT))
            self.assertEqual(store.peer_have(db, 'bob'), {'bob': 3})
            self.assertEqual(store.offers(db)['bob']['state'], 'unknown')
            store.count_prompt(db, 'bob')
            self.assertEqual(store.served_today(db), {'bob': 1})

    def test_the_daily_cap_is_limited_until_the_next_utc_midnight(self):
        alice = self.net.member('alice')
        config = {'assistant': {'kind': 'claude'}, 'accept': {'on': True, 'daily': 2}}
        now = calendar.timegm((2026, 12, 20, 23, 59, 30))
        with closing(alice.open()) as db:
            store.count_prompt(db, 'bob', now)
            self.assertEqual(store.own_offer(db, config, now), {'state': 'open', 'until': 0})
            store.count_prompt(db, 'carol', now)
            self.assertEqual(store.own_offer(db, config, now),
                             {'state': 'limited', 'until': calendar.timegm((2026, 12, 21, 0, 0, 0))})
            self.assertEqual(store.own_offer(db, config, now + 31)['state'], 'open')   # A new UTC day.


if __name__ == '__main__':
    unittest.main()
