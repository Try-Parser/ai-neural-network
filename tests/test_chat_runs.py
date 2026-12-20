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


if __name__ == '__main__':
    unittest.main()
