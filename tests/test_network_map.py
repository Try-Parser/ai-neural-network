"""The network map (status page): the direct-exchange field of the report, and a script that draws text only."""
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
import re
import threading
import unittest

import peer_fixture as fixture
from peernode import status, store, web

WEB = Path(__file__).resolve().parents[1] / 'peernode' / 'web'
NOW = 1_800_000_000.0


class LastDirectTests(unittest.TestCase):
    def setUp(self):
        self.net = fixture.Network(self)
        self.hub, self.far = self.net.member('hub'), self.net.member('far')
        fixture.lesson(self.far, 'A lesson that reaches this machine through the hub.')
        fixture.deliver(self.far, self.hub)
        self.bob = self.net.member('bob')

    def members(self):
        return {member['name']: member for member in status.report(self.bob.folder, NOW)['members']}

    def test_direct_relayed_and_never(self):
        fixture.lesson(self.hub, 'The hub lesson.')
        fixture.deliver(self.hub, self.bob)   # Carries the entries and certificates of hub and far.
        quiet = self.net.member('quiet')
        with closing(quiet.open()) as db:
            row = db.execute("SELECT * FROM certs WHERE name='quiet'").fetchone()
        with closing(self.bob.open()) as db, store.transaction(db):
            store.record_peer(db, 'hub', {}, now=NOW - 60)
            store.save_cert(db, row['fp'], {'name': 'quiet', 'serial': row['serial'], 'not_before': row['not_before']},
                            row['pem'], row['pubkey'], NOW)
        members = self.members()
        self.assertEqual(members['hub']['lastDirect'], NOW - 60)
        self.assertIsNone(members['far']['lastDirect'])   # Heard of through the hub only.
        self.assertTrue(members['far']['lastExchange'])
        self.assertIsNone(members['quiet']['lastDirect'])
        self.assertIsNone(members['quiet']['lastExchange'])

    def test_a_failed_try_is_not_a_direct_exchange(self):
        fixture.deliver(self.far, self.bob)
        with closing(self.bob.open()) as db:
            store.record_peer(db, 'far', ok=False, now=NOW)
        self.assertIsNone(self.members()['far']['lastDirect'])
        self.assertEqual(self.members()['far']['state'], 'offline')


class MapScriptTests(unittest.TestCase):
    def setUp(self):
        self.text = (WEB / 'network-map.js').read_text(encoding='utf-8')

    def test_no_markup_timer_style_or_evaluation(self):
        for word in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write', 'eval(', 'Function(', 'DOMParser',
                     'setTimeout', 'setInterval', 'requestAnimationFrame', '.style', 'fetch(', 'Math.random', 'import('):
            with self.subTest(word=word):
                self.assertNotIn(word, self.text)

    def test_the_freshness_is_the_stores(self):
        minutes = re.search(r'const FRESH = (\d+) \* 60;', self.text)
        self.assertEqual(int(minutes.group(1)) * 60, store.OFFER_FRESH)
        self.assertIn('in the last %s minutes' % minutes.group(1), self.text)

    def test_every_line_starts_at_this_machine(self):
        self.assertEqual(self.text.count('"net-map-link net-map-link-"'), 2)   # The legend's samples and the map.
        self.assertEqual(re.findall(r'\broute\(([^)]*)\)', self.text), ['from, to, others',
                                                                       'place.centre, spots[index], spots'])
        self.assertIn('return "M" + text(from) + ', self.text)

    def test_a_machine_never_heard_from_gets_its_own_mark(self):
        self.assertIn('const unheard = link === "none" && member.state === "ok"', self.text)   # A failed try is known.
        self.assertIn('"Not heard from yet"', self.text)
        self.assertIn('.net-map-unheard{', (WEB / 'status.css').read_text(encoding='utf-8'))

    def test_a_window_too_narrow_for_the_machines_gets_words_instead(self):
        self.assertIn('"Too many machines to draw at this width; the table below lists them all."', self.text)

    def test_a_machine_only_ever_tried_is_offline_and_never_heard_from(self):
        quiet = fixture.Network(self).member('solo')
        with closing(quiet.open()) as db, store.transaction(db):
            store.save_cert(db, 'f' * 64, {'name': 'other', 'serial': '1', 'not_before': 'x'}, 'pem', 'key', NOW)
            store.record_peer(db, 'other', ok=False, now=NOW)
        member = status.report(quiet.folder, NOW)['members'][0]
        self.assertEqual((member['state'], member['lastExchange'], member['lastDirect'], member['head'], member['hidden']),
                         ('offline', None, None, 0, 0))

    def test_the_page_serves_the_script(self):
        server = web.Server(fixture.Network(self).member('solo').folder, 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        connection = HTTPConnection('127.0.0.1', server.port, timeout=5)
        connection.request('GET', '/network-map.js')
        response = connection.getresponse()
        self.assertEqual((response.status, response.read()), (200, (WEB / 'network-map.js').read_bytes()))
        connection.close()


if __name__ == '__main__':
    unittest.main()
