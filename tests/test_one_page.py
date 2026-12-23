"""The monitoring page on the chat page's own server (/network): its report needs the page key, the key travels only in a
link's fragment, and both pages load beside streaming answers."""
from contextlib import closing, redirect_stderr, redirect_stdout
from http.client import HTTPConnection
import io
import json
from pathlib import Path
import re
import threading
import time
import unittest

import peer_fixture as fixture
from peernode import chat, status, store, web

ASSETS = Path(__file__).resolve().parents[1] / 'peernode' / 'web'
NETWORK_FILES = ('/network', '/status.js', '/network-map.js', '/status.css')


def asset(name):
    return (ASSETS / name).read_text(encoding='utf-8')


class OnePageTests(unittest.TestCase):
    def setUp(self):
        self.net = fixture.Network(self)
        self.alice, self.bob = self.net.member('alice'), self.net.member('bob')
        fixture.lesson(self.alice, 'A lesson whose text must never reach the page.')
        fixture.deliver(self.alice, self.bob)
        self.server = chat.Server(self.bob.folder, 0, 'peernode.py')
        self.key = self.server.key
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, path, method='GET', **headers):
        """Header names with _ for -; a value of None is not sent."""
        connection = HTTPConnection('127.0.0.1', self.server.port, timeout=10)
        connection.request(method, path, headers={name.replace('_', '-'): value for name, value in headers.items()
                                                  if value is not None})
        response = connection.getresponse()
        body = response.read()
        connection.close()
        return response.status, response.headers, body

    def report(self, path='/api/status', method='GET', key=True, **headers):
        return self.request(path, method, X_Peer_Chat_Key=self.key if key is True else key, **headers)

    def test_the_page_and_its_files_are_the_status_pages(self):
        for path, (name, kind) in web.FILES.items():
            with self.subTest(path):
                code, headers, body = self.request('/network' if path == '/' else path)
                self.assertEqual((code, headers['Content-Type'], body), (200, kind, (ASSETS / name).read_bytes()))
                for header, value in web.HEADERS.items():
                    self.assertEqual(headers[header], value)
        self.assertIn(b'<title>Peer chat</title>', self.request('/')[2])

    def test_the_report_needs_the_key_in_its_header_only(self):
        for key in (None, '', 'x' * 43, self.key[:-1]):
            with self.subTest(key=key and len(key)):
                code, _, body = self.report(key=key)
                self.assertEqual(code, 401)
                self.assertEqual(list(json.loads(body)), ['error'])
        for path in ('/api/status?k=', '/api/status?X-Peer-Chat-Key=', '/api/status?key='):
            self.assertEqual(self.report(path + self.key, key=None)[0], 401)
        self.assertEqual(self.report(key=None, Cookie='peer-chat-key=' + self.key)[0], 401)
        self.assertEqual(self.report()[0], 200)

    def test_the_report_adds_only_what_runs_to_the_status_pages_counts_and_changes_nothing(self):
        now = int(time.time())
        live = {'v': 1, 'kind': 'status', 'name': 'alice', 'at': now, 'busy': True,
                'sessions': [{'folder': 'named-folder', 'client': 'named-client', 'since': now},
                             {'folder': 'named-folder', 'client': 'agent.named-agent', 'since': now}]}
        with closing(self.bob.open()) as db, store.transaction(db):
            fingerprint = db.execute("SELECT fp FROM certs WHERE name='alice'").fetchone()['fp']
            db.execute('INSERT OR REPLACE INTO statuses(name, at, fp, record) VALUES(?,?,?,?)',
                       ('alice', now, fingerprint, json.dumps({'status': live})))
        before = (self.bob.folder / 'peer.sqlite3').read_bytes()
        body = self.report()[2]
        served, direct = json.loads(body), json.loads(json.dumps(status.report(self.bob.folder)))
        for each in (served, direct):   # The age of a live status moves with the clock.
            for member in each['members']:
                member['live'].pop('age')
        shown = served['members'][0]['live']
        self.assertEqual((shown.pop('sessions'), shown.pop('work'), shown.pop('full')), (
            [{'folder': 'named-folder', 'client': 'named-client', 'since': now}],
            [{'kind': 'agent', 'name': 'named-agent', 'folder': 'named-folder', 'since': now}], False))
        self.assertEqual(served.pop('here'), {'busy': False, 'sessionCount': 0, 'age': 0, 'sessions': [], 'work': [],
                                              'full': False})
        self.assertEqual(served, direct)   # Everything else is the report of `status --web`, which has no key.
        self.assertEqual(served['members'][0]['name'], 'alice')
        self.assertEqual(shown, {'busy': True, 'sessionCount': 1})
        for text in (b'never reach the page', b'PRIVATE'):
            self.assertNotIn(text, body)
        for text in ('named-folder', 'named-client', 'named-agent', '"sessions"', '"work"', '"here"'):
            self.assertNotIn(text, json.dumps(direct))
        self.assertEqual((self.bob.folder / 'peer.sqlite3').read_bytes(), before)

    def test_no_other_site_reads_it_even_with_the_key(self):
        port = self.server.port
        for origin in ('http://evil.example', 'null', 'http://127.0.0.1:%d' % (port + 1), 'https://127.0.0.1:%d' % port):
            with self.subTest(origin):
                code, headers, body = self.report(Origin=origin)
                self.assertEqual((code, body), (403, b'Forbidden'))
                self.assertFalse([name for name in headers if name.lower().startswith('access-control')])
        self.assertEqual(self.report(Host='evil.example:%d' % port)[0], 421)
        self.assertEqual(self.request('/network', Host='evil.example')[0], 421)
        code, headers, _ = self.report(Origin='http://127.0.0.1:%d' % port)
        self.assertEqual(code, 200)
        self.assertFalse([name for name in headers if name.lower().startswith('access-control')])
        self.assertIsNone(headers['Set-Cookie'])
        for method in ('HEAD', 'OPTIONS', 'PUT'):
            self.assertEqual(self.report(method=method)[0], 405)

    def test_the_key_is_in_no_answer_and_no_output(self):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            answers = [self.report(path) for path in (*NETWORK_FILES, '/', '/chat.js', '/api/status', '/api/state',
                                                      '/network?k=' + self.key, '/nothing?k=' + self.key)]
            answers += [self.report(key=None), self.report(Origin='http://evil.example'), self.report(method='PUT')]
        for code, headers, body in answers:
            self.assertNotIn(self.key, str(headers) + body.decode('utf-8'))
        self.assertEqual(output.getvalue(), '')

    def test_both_pages_load_with_every_chat_slot_taken_by_an_answer(self):
        lanes = self.server.lanes
        for _ in range(chat.CONCURRENT):
            self.assertTrue(lanes[None].acquire(blocking=False))
        self.addCleanup(lambda: [lanes[None].release() for _ in range(chat.CONCURRENT)])
        for path in (*NETWORK_FILES, '/', '/chat.css', '/chat-md.js', '/chat-render.js', '/chat.js', '/settings.js',
                     '/settings-cards.js'):
            with self.subTest(path):
                self.assertEqual(self.request(path)[0], 200)
        self.assertEqual(self.report()[0], 503)   # The report is a chat request like every other.
        self.assertEqual(self.server.slots._initial_value, sum(lane._initial_value for lane in lanes.values()))

    def test_no_page_asks_for_more_files_at_once_than_the_server_has_slots(self):
        for page in ('chat.html', 'status.html'):
            files = re.findall(r'<(?:script|link)\b[^>]*\b(?:src|href)="([^"]+)"', asset(page))
            with self.subTest(page):
                self.assertTrue(files)
                self.assertLessEqual(len(files), chat.CONCURRENT)
                for name in files:
                    self.assertIn('/' + name, chat.FILES)   # Relative names, so they load from / and from /network.


class LinkTests(unittest.TestCase):
    def test_the_sidebar_entry_is_a_real_link_that_opens_a_tab_of_its_own(self):
        tag = re.search(r'<a id="open-network"[^>]*>', asset('chat.html')).group(0)
        for part in ('href="/network"', 'target="_blank"', 'rel="noopener noreferrer"'):
            self.assertIn(part, tag)
        self.assertIn('(opens in a new tab)', asset('chat.html'))

    def test_the_key_goes_only_after_the_hash(self):
        self.assertIn("$('open-network').href = '/network#k=' + page.key;", asset('chat.js'))
        script = asset('status.js')
        self.assertIn('"/#k=" + key', script)
        for name in ('chat.js', 'status.js'):
            self.assertNotRegex(asset(name), r'[?&](k|key)=["\']')

    def test_the_network_page_takes_the_key_as_the_chat_page_does(self):
        script, chat_script = asset('status.js'), asset('chat.js')
        pattern = r'const KEY_IN_HASH = (.+);'
        self.assertEqual(re.search(pattern, script).group(1), re.search(pattern, chat_script).group(1))
        self.assertIn('const KEY_NAME = "peer-chat-key";', script)
        self.assertIn("const KEY_NAME = 'peer-chat-key';", chat_script)
        self.assertIn('history.replaceState(history.state, "", location.pathname);', script)
        self.assertNotIn('localStorage', script)
        self.assertNotIn('cookie', script)

    def test_what_the_page_says_is_true_on_both_servers(self):
        page = asset('status.html')
        self.assertNotIn('Setup and review decisions stay in the terminal', page)   # Settings does some setup.
        self.assertRegex(page, r'<section id="net-locked"[^>]* hidden>')
        self.assertRegex(page, r'<a id="net-back"[^>]* href="/" hidden>')


if __name__ == '__main__':
    unittest.main()
