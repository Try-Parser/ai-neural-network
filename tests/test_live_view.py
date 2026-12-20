"""Live view (section 19.2): signed statuses on the exchange line, the receive check cheapest first, the cost bound,
revocations, rotated certificates, older members and the byte budget of the line."""
from contextlib import closing
import json
import shutil
import time
import types
import unittest
from unittest.mock import patch

import peer_fixture as fixture
from peernode import client, exchange, identity, lock, statuses, store
from peernode.crypto import OpenSSL, cert_fingerprint

GOOD, FORGED = 'A' * 88, 'B' * 88


def record(node, at=None, busy=False, sessions=(), name=None):
    status = {'v': 1, 'kind': 'status', 'name': name or node.name, 'at': int(time.time() if at is None else at),
              'busy': busy, 'sessions': list(sessions)}
    return statuses._sign(node, status)


def send(source, target, records, authors=None):
    """One message from source to target through the real line: entries (network chain first), the given status
    records and their certificates; applied as the caller applies an answer. Returns (entries stored, names stored)."""
    with closing(target.open()) as db:
        heads = store.have(db)
    with closing(source.open()) as db:
        entries, certs = exchange.outgoing(db, heads, authors or exchange.relay_authors(db, exclude={target.name}))
        for item in records:
            row = store.cert(db, item['fp'])
            if row is not None:
                certs.setdefault(item['fp'], row['pem'])
    line = json.dumps({'have': {}, 'entries': entries, 'certs': certs, 'offer': fixture.OFF,
                       'statuses': records}).encode()
    message = exchange.parse_message(line, request=False)
    assert message is not None
    with closing(target.open()) as db:
        app = target.applier(db, fixture.Screenless())
        groups = app.groups(message['entries'])
        app.apply_network(groups.pop(exchange.NETWORK, []))
        stored = app.apply_members(groups, message['certs'])
        return stored, statuses.take(app, [(source.name, message['statuses'], message['certs'])])


def wait_for(check, seconds=20):
    end = time.monotonic() + seconds
    while not check():
        if time.monotonic() > end:
            raise AssertionError('not reached in %d s' % seconds)
        time.sleep(0.1)


def held(member):
    with closing(member.open()) as db:
        return statuses.held(db)


class Counting:
    """Counts OpenSSL signature verifies (the costly step the receive check bounds)."""

    def __init__(self, test_case):
        self.calls, real = 0, OpenSSL.verify

        def counted(tool, *args):
            self.calls += 1
            return real(tool, *args)

        patcher = patch.object(OpenSSL, 'verify', counted)
        patcher.start()
        test_case.addCleanup(patcher.stop)


class StatusTests(unittest.TestCase):
    def setUp(self):
        self.net = fixture.Network(self)
        self.alice, self.bob, self.carol = self.net.member('alice'), self.net.member('bob'), self.net.member('carol')

    def test_a_valid_status_is_stored_and_shown_with_its_sessions(self):
        rows = [{'folder': 'peer-node', 'client': 'claude-code', 'since': 1}]
        self.assertEqual(send(self.alice, self.bob, [record(self.alice, busy=True, sessions=rows)])[1], ['alice'])
        self.assertEqual(held(self.bob)['alice']['sessions'], rows)
        self.assertTrue(held(self.bob)['alice']['busy'])

    def test_a_status_forged_under_another_name_is_refused(self):
        forged = record(self.alice, name='carol')   # Alice's key and certificate, Carol's name.
        self.assertEqual(send(self.alice, self.bob, [forged])[1], [])
        self.assertNotIn('carol', held(self.bob))

    def test_the_first_failure_ends_the_status_part_and_keeps_the_entries(self):
        send(self.carol, self.alice, [record(self.carol)])   # Alice now holds Carol's certificate.
        fixture.lesson(self.alice, 'A lesson that travels beside the statuses.')
        now = int(time.time())
        forged = dict(record(self.alice, at=now), sig=record(self.alice, at=now - 100)['sig'])
        counting = Counting(self)
        stored, names = send(self.alice, self.bob, [forged, record(self.carol, at=now)])
        self.assertEqual((stored, names), (1, []))   # Carol's valid record after the failure is dropped.
        self.assertEqual(len(fixture.rows(self.bob, 'alice')), 1)
        self.assertEqual(counting.calls, 2)   # One for Alice's entries, one for the failing status; nothing after.

    def test_older_or_equal_records_are_skipped_without_any_openssl_call(self):
        now = int(time.time())
        send(self.alice, self.bob, [record(self.alice, at=now)])
        counting = Counting(self)
        for at in (now, now - 5):
            self.assertEqual(send(self.alice, self.bob, [record(self.alice, at=at)])[1], [])
        self.assertEqual(counting.calls, 0)

    def test_the_time_window_own_name_and_one_record_per_name(self):
        now = int(time.time())
        late, early = record(self.alice, at=now - 15 * 60 - 5), record(self.alice, at=now + 3 * 60)
        self.assertEqual(send(self.alice, self.bob, [late])[1], [])
        self.assertEqual(send(self.alice, self.bob, [early])[1], [])
        self.assertEqual(send(self.alice, self.bob, [record(self.bob)])[1], [])   # Never this machine's own.
        first, second = record(self.alice, at=now - 1), record(self.alice, at=now)
        self.assertEqual(send(self.alice, self.bob, [first, second])[1], ['alice'])
        self.assertEqual(held(self.bob)['alice']['at'], now - 1)   # The second record of a name is not read.

    def test_a_revoked_fingerprint_is_refused_and_its_row_deleted_by_the_revoke(self):
        keyholder = self.net.owner_member()
        send(self.alice, self.bob, [record(self.alice)])
        self.assertIn('alice', held(self.bob))
        old = cert_fingerprint(self.alice.own_pem())
        with closing(keyholder.open()) as db:
            keyholder.append_network(db, old, 10 ** 6, fixture.PASSPHRASE)   # Every seq still valid for entries.
        later = record(self.alice, at=int(time.time()) + 1)
        stored, names = send(keyholder, self.bob, [later], authors=[exchange.NETWORK])
        self.assertEqual(names, [])   # The revoke arrived first in the same message: row deleted, record refused.
        self.assertNotIn('alice', held(self.bob))
        with closing(self.bob.open()) as db:
            self.assertIn(old, store.revoked(db))

    def test_a_rotated_member_without_entries_is_checked_and_shown_through_certs(self):
        keyholder = self.net.owner_member()
        send(self.carol, self.bob, [record(self.carol)])
        old = cert_fingerprint(self.carol.own_pem())
        identity.member_init(self.carol.folder, self.carol.tool, 'carol', rotate=True)
        output, _ = identity.register(self.net.owner, self.net.owner_tool, self.carol.folder / identity.NODE_CSR,
                                      'carol', fixture.PASSPHRASE, replace=old)
        identity.join(self.carol.folder, self.carol.tool, output, self.net.owner / identity.NETWORK_CRT,
                      self.net.fingerprint)
        with closing(self.carol.open()) as db:
            self.carol.remember_own_cert(db)
        new = cert_fingerprint(self.carol.own_pem())
        rotated = record(self.carol, at=int(time.time()) + 1)
        self.assertEqual(rotated['fp'], new)
        self.assertEqual(send(self.carol, self.bob, [rotated])[1], [])   # Old certificate not revoked yet.
        with closing(keyholder.open()) as db:
            keyholder.append_network(db, old, 0, fixture.PASSPHRASE)
        fixture.deliver(keyholder, self.carol, authors=[exchange.NETWORK])
        self.assertEqual(send(self.carol, self.bob, [rotated])[1], ['carol'])   # Network chain first, then certs.
        with closing(self.bob.open()) as db:
            self.assertEqual(db.execute("SELECT fp FROM statuses WHERE name='carol'").fetchone()[0], new)

    def test_the_own_record_is_signed_again_only_on_change_or_after_60_seconds(self):
        signs, real = [], OpenSSL.sign

        def counted(tool, *args, **options):
            signs.append(1)
            return real(tool, *args, **options)

        now = time.time()
        with patch.object(OpenSSL, 'sign', counted), closing(self.alice.open()) as db:
            first = statuses.own_record(self.alice, db, now)
            self.assertEqual(statuses.own_record(self.alice, db, now + 30), first)
            self.assertEqual(len(signs), 1)   # Idle and unchanged: no sign.
            with lock.try_hold(self.alice.folder / statuses.RUN_LOCK) as taken:
                self.assertTrue(taken)
                busy = statuses.own_record(self.alice, db, now + 31)
            self.assertTrue(busy['status']['busy'])
            self.assertEqual(len(signs), 2)
            self.assertFalse(statuses.own_record(self.alice, db, now + 32)['status']['busy'])
            self.assertEqual(len(signs), 3)
            statuses.own_record(self.alice, db, now + 33)
            self.assertEqual(len(signs), 3)
            statuses.own_record(self.alice, db, now + 33 + 61)
            self.assertEqual(len(signs), 4)   # Older than 60 s.

    def test_the_receivers_own_record_is_never_sent_back_and_stale_records_are_not_relayed(self):
        send(self.alice, self.bob, [record(self.alice)])
        send(self.carol, self.bob, [record(self.carol, at=int(time.time()) - 14 * 60)])
        with closing(self.bob.open()) as db:
            own = statuses.own_record(self.bob, db)
            to_alice, _ = statuses.outgoing(db, own, 'alice', {})
            later, _ = statuses.outgoing(db, own, 'alice', {}, now=time.time() + 2 * 60)
        self.assertEqual([item['status']['name'] for item in to_alice], ['bob', 'carol'])
        self.assertEqual([item['status']['name'] for item in later], ['bob'])   # Carol's is over 15 minutes old.

    def test_a_member_without_entries_reaches_a_third_member_through_a_listener(self):
        hub = self.net.member('hub')
        listener = fixture.listen(self, hub, fixture.Screenless())
        for member in (self.carol, self.bob):
            fixture.seeds(member, listener)
        self.assertEqual(client.ask(self.carol, fixture.Screenless())['contacted'], ['hub'])
        wait_for(lambda: 'carol' in held(hub))   # The callee verifies the caller's record after answering.
        with closing(self.bob.open()) as db:
            self.assertIsNone(store.cert(db, cert_fingerprint(self.carol.own_pem())))
        self.assertEqual(client.ask(self.bob, fixture.Screenless())['contacted'], ['hub'])
        self.assertEqual(set(held(self.bob)), {'carol', 'hub'})   # Carol's certificate came in certs.

    def test_a_failing_own_status_never_cancels_the_entries_of_an_exchange(self):
        hub = self.net.member('hub')
        fixture.lesson(hub, 'A lesson the hub sends back.')
        listener = fixture.listen(self, hub, fixture.Screenless())
        fixture.seeds(self.carol, listener)
        with patch.object(statuses, '_sign', side_effect=RuntimeError('sign failed')):   # Caller and callee both.
            self.assertEqual(client.ask(self.carol, fixture.Screenless())['contacted'], ['hub'])
        with closing(self.carol.open()) as db:
            lessons = db.execute("SELECT COUNT(*) FROM entries WHERE author='hub' AND kind='lesson'").fetchone()[0]
        self.assertEqual(lessons, 1)
        self.assertEqual(held(self.carol), {})

    def test_forged_newer_records_of_one_sender_never_hide_another_senders_genuine_ones(self):
        send(self.bob, self.alice, [record(self.bob)])
        send(self.carol, self.alice, [record(self.carol)])
        mallory, now = self.net.member('mallory'), int(time.time())

        def fake(member):
            return dict(record(member, at=now + 100), sig=GOOD)   # Newer than the genuine one, signature junk.

        with closing(self.alice.open()) as db:
            app = self.alice.applier(db, fixture.Screenless())
            stored = statuses.receive(app, [(mallory.name, [fake(self.bob), fake(self.carol)], {}),
                                            ('bob', [record(self.bob, at=now + 10), record(self.carol, at=now + 10)],
                                             {})])
        self.assertEqual(sorted(stored), ['bob', 'carol'])
        self.assertEqual(held(self.alice)['bob']['at'], now + 10)


class LineTests(unittest.TestCase):
    def test_older_lines_extra_keys_other_kinds_and_status_entries(self):
        old = {'have': {}, 'entries': [], 'certs': {}}
        self.assertEqual(exchange.parse_message(json.dumps(old).encode(), request=False)['statuses'], [])
        status = {'v': 1, 'kind': 'status', 'name': 'alice', 'at': 1, 'busy': False, 'sessions': []}
        good = {'status': status, 'sig': GOOD, 'fp': 'a' * 64}
        self.assertIsNotNone(exchange.parse_message(json.dumps(dict(old, statuses=[good])).encode(), request=False))
        for bad in (dict(good, extra=1), dict(good, status=dict(status, kind='lesson')),
                    dict(good, status=dict(status, note='hello')), dict(good, status=dict(status, busy=1)),
                    dict(good, status=dict(status, name='peer-network'))):
            self.assertIsNone(exchange.parse_message(json.dumps(dict(old, statuses=[bad])).encode(), request=False))
        twenty = [dict(good, status=dict(status, name='m%d' % index)) for index in range(20)]
        self.assertIsNone(exchange.parse_message(json.dumps(dict(old, statuses=twenty)).encode(), request=False))
        self.assertIsNotNone(exchange.parse_message(json.dumps(dict(old, statuses=twenty[:19])).encode(),
                                                    request=False))
        entry = {'v': 1, 'node': 'alice', 'seq': 1, 'prev': '0' * 64, 'kind': 'status', 'busy': False}
        self.assertFalse(exchange.valid_entry(entry))

    def test_session_rows_are_screened_by_the_regexes(self):
        base = {'folder': 'peer-node', 'client': 'claude-code', 'since': 1}
        self.assertTrue(exchange.valid_session(base))
        for folder in ('my folder', 'a\u2028b', 'a\u2029b', 'a\u202eb', 'x' * 41, 'C:\\x', '/x', '', 'caf\u00e9'):
            self.assertFalse(exchange.valid_session(dict(base, folder=folder)), folder)
        for client in ('claude code', 'a\u2028b', 'a\u202eb', 'x' * 41, '~', ''):
            self.assertFalse(exchange.valid_session(dict(base, client=client)), client)
        self.assertTrue(exchange.valid_session(dict(base, folder='~', client='-')))

    def test_a_full_line_with_19_records_of_3_kib_and_19_certificates_fits_256_kib(self):
        net = fixture.Network(self)
        alice, bob = net.member('alice'), net.member('bob')
        for index in range(200):
            fixture.lesson(alice, ('Lesson %03d ' % index) + 'x' * 380)
        pem = alice.own_pem()
        rows = [{'folder': 'f' * 40, 'client': 'c' * 40, 'since': 10 ** 10} for _ in range(20)]
        now = int(time.time())
        with closing(alice.open()) as db, store.transaction(db):
            for index in range(19):
                fp = '%064x' % (index + 1)
                status = {'v': 1, 'kind': 'status', 'name': 'm%02d' % index, 'at': now, 'busy': True, 'sessions': rows}
                item = {'status': status, 'sig': GOOD, 'fp': fp}
                while len(exchange.compact(item)) > exchange.MAX_RECORD:
                    status['sessions'] = status['sessions'][:-1]
                db.execute('INSERT INTO statuses(name, at, fp, record) VALUES(?,?,?,?)',
                           (status['name'], now, fp, exchange.compact(item)))
                db.execute('INSERT INTO certs(fp, name, pem, pubkey) VALUES(?,?,?,?)', (fp, status['name'], pem, ''))
        with closing(alice.open()) as db:
            entries, certs = exchange.outgoing(db, {}, [exchange.NETWORK, 'alice'])
            records, certs = statuses.outgoing(db, None, 'bob', certs)
        self.assertEqual(len(records), 19)
        self.assertTrue(all(len(exchange.compact(item)) > 2700 for item in records))
        line = json.dumps({'v': 1, 'to': 'bob', 'have': {}, 'entries': entries, 'certs': certs,
                           'offer': fixture.OFF, 'statuses': records}, separators=(',', ':')).encode()
        self.assertLessEqual(len(line) + 1, exchange.MAX_LINE)
        self.assertEqual(len(entries), 200)   # Every lesson fits beside the 19 records.
        self.assertIsNotNone(exchange.parse_message(line, request=True))
        self.assertIsNotNone(bob)


class CostTests(unittest.TestCase):
    """The receive check's cost bound with a counted fake verify (records of 19 different names)."""

    def setUp(self):
        self.net = fixture.Network(self)
        self.bob = self.net.member('bob')
        self.db = self.bob.open()
        self.addCleanup(self.db.close)
        self.calls = []
        tool = types.SimpleNamespace(verify=lambda key, data, sig: self.calls.append(sig) or sig == GOOD)
        self.app = types.SimpleNamespace(db=self.db, tool=tool, own='bob', clock=time.time)
        patcher = patch.object(statuses, 'known_key', lambda app, name, fp, certs: 'key')
        patcher.start()
        self.addCleanup(patcher.stop)

    def records(self, count, sig=GOOD, prefix='m'):
        now = int(time.time())
        return [{'status': {'v': 1, 'kind': 'status', 'name': '%s%02d' % (prefix, index), 'at': now, 'busy': False,
                            'sessions': []}, 'sig': sig, 'fp': '%064x' % (index + 1)} for index in range(count)]

    def test_18_valid_and_1_forged_take_at_most_19_verifies_and_drop_the_rest(self):
        forged = self.records(1, FORGED, prefix='z')
        stored = statuses.receive(self.app, [('alice', self.records(18) + forged, {})])
        self.assertEqual((len(self.calls), len(stored)), (19, 18))
        self.calls.clear()
        stored = statuses.receive(self.app, [('carol', forged + self.records(18, prefix='n'), {})])
        self.assertEqual((len(self.calls), stored), (1, []))   # The forged one first: nothing after it.

    def test_merged_answers_store_at_most_19_and_one_failure_per_sender(self):
        batches = [('alice', self.records(15, prefix='a'), {}), ('carol', self.records(15, prefix='c'), {}),
                   ('dave', self.records(1, FORGED, prefix='d') + self.records(5, prefix='e'), {})]
        stored = statuses.receive(self.app, batches)
        self.assertEqual(len(stored), 19)
        self.assertLessEqual(len(self.calls), 19 + 1)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM statuses').fetchone()[0], 19)

    def test_a_failed_sender_falls_back_to_the_next_record_per_name_at_one_failure_per_batch(self):
        newer = self.records(19, FORGED)
        for item in newer:
            item['status']['at'] += 60
        stored = statuses.receive(self.app, [('mallory', newer, {}), ('alice', self.records(19), {}),
                                             ('carol', self.records(19, FORGED), {})])
        self.assertEqual(len(stored), 19)
        self.assertEqual(len(self.calls), 1 + 19)   # One failure of mallory, then every name from alice.

    def test_the_table_keeps_at_most_20_rows_and_drops_stale_ones(self):
        now = int(time.time())
        with store.transaction(self.db):
            self.db.execute("INSERT INTO statuses(name, at, fp, record) VALUES('old', ?, ?, '{}')",
                            (now - 16 * 60, 'f' * 64))
        statuses.receive(self.app, [('alice', self.records(19, prefix='a'), {})])
        statuses.receive(self.app, [('carol', self.records(19, prefix='c'), {})])
        names = [row[0] for row in self.db.execute('SELECT name FROM statuses')]
        self.assertEqual(len(names), 20)
        self.assertNotIn('old', names)

    def test_a_failing_status_check_never_raises_out_of_take(self):
        with patch.object(statuses, 'receive', side_effect=RuntimeError('boom')):
            self.assertEqual(statuses.take(self.app, [('alice', self.records(1), {})]), [])


if __name__ == '__main__':
    unittest.main()
