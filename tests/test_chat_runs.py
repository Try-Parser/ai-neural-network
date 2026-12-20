"""Chat page runs: a deleted chat stays deleted, a closing page ends its run, statuses, the 64 KiB cut, seq, methods."""
from contextlib import closing
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import claude_fixture as fc
import peer_fixture as fixture
from peernode import assistant, chat, node as nodes
from peernode.crypto import PeerError
from test_assistant import alive

ROOT = Path(__file__).resolve().parents[1]


class ChatRunTests(unittest.TestCase):
    def setUp(self):
        self.net = fixture.Network(self)
        self.alice = self.net.member('alice')
        config = nodes.read_config(self.alice.folder)
        config['assistant'] = {'kind': 'claude', 'path': 'claude', 'version': '2.1.281'}
        nodes.write_config(self.alice.folder, config)
        patcher = patch.object(assistant, 'command', lambda pinned: fc.FAKE_COMMAND)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.server = chat.Server(self.alice.folder, 0, ROOT / 'peernode.py')
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def plan(self, lines, **options):
        environ, record, _ = fc.plan(self, lines, **options)
        patcher = patch.dict(os.environ, FAKE_CLAUDE_PLAN=environ['FAKE_CLAUDE_PLAN'])
        patcher.start()
        self.addCleanup(patcher.stop)
        return record

    def call(self, method, path, body=None):
        connection = HTTPConnection('127.0.0.1', self.server.port, timeout=60)
        headers = {'Host': '127.0.0.1:%d' % self.server.port, chat.KEY_HEADER: self.server.key}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers.update({'Origin': 'http://127.0.0.1:%d' % self.server.port, 'Content-Type': 'application/json'})
        connection.request(method, path, body=data, headers=headers)
        response = connection.getresponse()
        answer = response.status, response.headers, response.read()
        connection.close()
        return answer

    def send(self, text, target, session=None):
        status, _, data = self.call('POST', '/api/send', {'session': session, 'text': text, 'target': target})
        self.assertEqual(status, 200, data)
        return [json.loads(line) for line in data.splitlines()]

    def rows(self):
        with closing(self.server.sessions.connect()) as db:
            return [dict(row) for row in db.execute('SELECT * FROM messages ORDER BY session, seq')]

    def test_an_answer_finishing_after_delete_is_dropped_and_never_joins_a_new_chat(self):
        self.plan([fc.init_event(), fc.text('late '), fc.text('answer'), fc.result('late answer')], pause=0.7)
        done = {}
        thread = threading.Thread(target=lambda: done.update(lines=self.send('to be deleted', 'local')))
        thread.start()
        for _ in range(100):
            listing = json.loads(self.call('GET', '/api/sessions')[2])['sessions']
            if listing:
                break
            time.sleep(0.05)
        old = listing[0]['id']
        self.assertEqual(self.call('POST', '/api/delete', {'session': old})[0], 200)
        thread.join(60)
        self.assertEqual(done['lines'][-1]['t'], 'done')
        fresh = self.send('a new chat', 'search')[0]['id']
        self.assertNotEqual(fresh, old)   # A deleted id is never handed out again.
        with closing(self.server.sessions.connect()) as db:
            orphans = db.execute('SELECT COUNT(*) FROM messages WHERE session NOT IN (SELECT id FROM sessions)')
            self.assertEqual(orphans.fetchone()[0], 0)
        self.assertEqual([(row['session'], row['role']) for row in self.rows()], [(fresh, 'user'), (fresh, 'search')])

    def test_closing_the_page_server_ends_a_running_answer_and_its_children(self):
        pidfile = Path(tempfile.mkdtemp()) / 'grandchild.pid'
        self.addCleanup(shutil.rmtree, pidfile.parent, True)
        self.plan([fc.init_event(), fc.text('one')], hold=60, grandchild=str(pidfile))
        thread = threading.Thread(target=lambda: self.call('POST', '/api/send', {'session': None, 'text': 'long',
                                                                                 'target': 'local'}))
        thread.start()
        for _ in range(200):
            if pidfile.exists() and pidfile.read_text().strip():
                break
            time.sleep(0.1)
        pid = int(pidfile.read_text())
        self.server.shutdown()       # Ctrl+C ends serve_forever, then serve's finally closes the server.
        self.server.server_close()
        deadline = time.monotonic() + 10
        while alive(pid) and time.monotonic() < deadline:
            time.sleep(0.2)
        self.assertFalse(alive(pid), 'a grandchild of the CLI outlived the chat page')
        thread.join(30)

    def test_failures_end_with_a_done_line_and_an_answer_row(self):
        missing = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, missing, True)
        with patch.object(assistant, 'command', lambda pinned: [str(missing / 'no-such-claude')]):
            self.assertEqual(self.send('cannot start', 'local')[-1], {'t': 'done', 'status': 'failed'})
        with patch.object(chat.client, 'prompt', side_effect=PeerError('not a member yet')):
            self.assertEqual(self.send('to bob', 'bob')[-1]['status'], 'failed')
        with patch.object(chat.tools, 'Tools', side_effect=sqlite3.OperationalError('database is locked')):
            self.assertEqual(self.send('search it', 'search')[-1]['status'], 'failed')
        answers = [row for row in self.rows() if row['role'] != 'user']
        self.assertEqual([(row['target'], row['status']) for row in answers],
                         [('local', 'failed'), ('bob', 'failed'), ('search', 'failed')])

    def test_a_local_answer_over_64_kib_is_cut_like_a_hosts_and_stored_as_cut(self):
        self.plan([fc.init_event(), fc.text('a' * 40000), fc.text('b' * 40000), fc.result('long')])
        lines = self.send('write a lot', 'local')
        streamed = ''.join(line['d'] for line in lines if line['t'] == 'text')
        self.assertEqual((lines[-2], lines[-1]), ({'t': 'text', 'd': chat.CUT_NOTE}, {'t': 'done', 'status': 'ok'}))
        self.assertEqual(streamed, 'a' * 40000 + 'b' * (chat.MAX_ANSWER - 40000) + chat.CUT_NOTE)   # Live = stored.
        stored = self.rows()[-1]
        self.assertEqual((stored['status'], stored['text']), ('ok', streamed))

    def test_session_ids_outside_1_to_2_63_are_404_and_a_store_error_is_503(self):
        for path in ('/api/sessions/0', '/api/sessions/%d' % (2 ** 63), '/api/sessions/' + '9' * 30,
                     '/api/sessions/%d' % (2 ** 63 - 1)):
            with self.subTest(path):
                self.assertEqual(self.call('GET', path)[0], 404)
        for session in (0, -1, 2 ** 63, 2 ** 70, 2 ** 63 - 1):
            with self.subTest(session):
                self.assertEqual(self.call('POST', '/api/send', {'session': session, 'text': 'x',
                                                                 'target': 'search'})[0], 404)
                deleted = self.call('POST', '/api/delete', {'session': session})[0]
                self.assertEqual(deleted, 200 if session == 2 ** 63 - 1 else 404)   # The largest id is in range.
        with patch.object(chat.Sessions, 'start_send', side_effect=sqlite3.OperationalError('database is locked')):
            status, headers, data = self.call('POST', '/api/send', {'session': None, 'text': 'x', 'target': 'search'})
        self.assertEqual((status, headers.get('Content-Type')), (503, 'application/json'))
        self.assertIn('try again', json.loads(data)['error'])
        self.assertEqual(self.rows(), [])

    def test_two_writers_never_share_a_seq(self):
        sessions = chat.Sessions(self.alice.folder)
        with closing(sessions.connect()) as db:
            session = sessions.start_send(db, None, 'first', 'search')
        start, errors = threading.Barrier(2), []

        def writer(name):
            try:
                with closing(sessions.connect()) as db:
                    start.wait()
                    for number in range(40):
                        sessions.add(db, session, 'search', name, str(number), 'ok')
            except Exception as error:   # Collected: the test fails on any writer error.
                errors.append(error)

        threads = [threading.Thread(target=writer, args=(name,)) for name in ('a', 'b')]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        self.assertEqual(errors, [])
        self.assertEqual([row['seq'] for row in self.rows()], list(range(1, 82)))

    def test_head_and_unknown_methods_are_405_with_the_page_headers(self):
        for method in ('HEAD', 'FOO', 'TRACE'):
            with self.subTest(method):
                status, headers, _ = self.call(method, '/')
                self.assertEqual(status, 405)
                self.assertIn("default-src 'none'", headers.get('Content-Security-Policy', ''))
                self.assertEqual((headers.get('Cache-Control'), headers.get('X-Content-Type-Options')),
                                 ('no-store', 'nosniff'))
        with closing(socket.create_connection(('127.0.0.1', self.server.port), timeout=10)) as raw:
            raw.sendall(b'GET /api/sessions/\xb2 HTTP/1.0\r\nHost: 127.0.0.1:%d\r\n%s: %s\r\n\r\n' % (
                self.server.port, chat.KEY_HEADER.encode(), self.server.key.encode()))
            answer = b''
            while True:
                part = raw.recv(4096)
                if not part:
                    break
                answer += part
        self.assertTrue(answer.startswith(b'HTTP/1.0 404'), answer[:40])   # '²' is a digit to str.isdigit only.


if __name__ == '__main__':
    unittest.main()
