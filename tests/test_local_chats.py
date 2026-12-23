"""A chat written for a model on this computer never leaves it later either: the mark in chat.sqlite3, the refusal before
anything is stored or sent once another assistant is chosen, and the page's promise that a prompt stays here."""
from contextlib import closing
from http.client import HTTPConnection
import json
from pathlib import Path
import sqlite3
import threading
import time
import unittest
from unittest.mock import patch

import api_fixture as af
from peernode import chat, chat_store, client, node as nodes, pick, providers, tools

CLAUDE = {'kind': 'claude', 'path': 'claude', 'version': '2.1.281'}
HOSTED = af.entry('https://%s/v1' % af.HOST)
DAMAGED = af.entry(HOSTED['url'], model='a b')
OTHERS = (HOSTED, {'kind': 'none'}, CLAUDE)
WRITTEN_HERE = ('This chat was written for a model on this computer, so it is not sent to the new assistant. Start a new '
                'chat.')
PROMISED = 'The assistant was changed. This prompt was not sent; check the line under the box and send it again.'


class LocalChatCase(unittest.TestCase):
    def setUp(self):
        self.node = af.light_node(self)
        self.left = []   # Everything that would carry the chat, or its search, off this computer.
        for target, name, put in ((client, 'prompt', self.member), (pick, 'members', self.members),
                                  (client, 'ask', self.leaves('exchange')), (tools.Tools, 'ask_peers', self.leaves('search'))):
            patcher = patch.object(target, name, put)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = chat.Server(self.node.folder, 0, af.ROOT / 'peernode.py')
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def leaves(self, what):
        return lambda *args, **options: self.left.append(what) or ({}, None)

    def members(self, member):
        self.left.append('members')
        return ['bob'], False

    def member(self, node, name, text, on_text, **options):
        self.left.append(text)
        on_text('from bob')
        return 'ok'

    def choose(self, entry):
        config = nodes.read_config(self.node.folder)
        nodes.write_config(self.node.folder, dict(config, assistant=entry))

    def local(self, *answers):
        """A model server on this computer is the assistant; it answers these texts, one a run."""
        server = af.ModelServer(self, *[af.reply(body=af.words(text)) for text in answers])
        self.choose(af.entry(server.url))
        return server

    def request(self, path, body=None):
        connection = HTTPConnection('127.0.0.1', self.server.port, timeout=60)
        connection.request('GET' if body is None else 'POST', path, body=None if body is None else json.dumps(body), headers={
            'Origin': 'http://127.0.0.1:%d' % self.server.port, 'Content-Type': 'application/json',
            chat.KEY_HEADER: self.server.key})
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response.status, data

    def send(self, text, session=None, **more):
        """(chat, the lines after its number) of a send that was taken."""
        status, data = self.request('/api/send', {'session': session, 'text': text, **more})
        self.assertEqual(status, 200, data)
        lines = [json.loads(line) for line in data.splitlines()]
        return lines[0]['id'], lines[1:]

    def detail(self, session):
        return json.loads(self.request('/api/sessions/%d' % session)[1])

    def refused(self, text, session, reason, **more):
        """409 with the reason: no run, no request, no member, exchange or search, and nothing stored."""
        before, chats = session and self.detail(session), self.request('/api/sessions')[1]
        self.left.clear()
        with patch.object(providers, 'own_run', side_effect=AssertionError('a run started')):
            status, data = self.request('/api/send', {'session': session, 'text': text, **more})
        self.assertEqual((status, json.loads(data)), (409, {'error': reason}))
        self.assertEqual((self.left, self.request('/api/sessions')[1]), ([], chats))
        self.assertEqual(session and self.detail(session), before)


class LaterTests(LocalChatCase):
    def test_another_assistant_never_gets_a_chat_written_for_a_model_here(self):
        for then in OTHERS:
            with self.subTest(then=then):
                self.local('Hi.')
                session, lines = self.send('private words')
                self.assertEqual(lines[-1], {'t': 'done', 'status': 'ok'})
                self.choose(then)
                self.refused('more', session, WRITTEN_HERE)
                self.refused('more', session, WRITTEN_HERE, stays=True)   # A new chat is the way out, not a second try.
                self.refused('more', session, WRITTEN_HERE, stays=False)
                self.assertIs(self.detail(session)['local'], True)
        self.choose({'kind': 'none'})
        self.assertEqual(self.send('a new chat')[1][-1]['status'], 'ok')
        self.assertIn('members', self.left)

    def test_a_chat_that_turned_local_later_is_kept_too(self):
        self.choose({'kind': 'none'})
        session, _ = self.send('for anyone')
        self.assertTrue(self.left[-1].endswith('for anyone'))
        self.left.clear()
        self.send('for a member again', session)   # Not written for a model here: it goes on as before.
        self.assertIn('for anyone', self.left[-1])
        self.assertIs(self.detail(session)['local'], False)
        self.left.clear()
        self.local('Hi.')
        self.send('private words', session)
        self.assertEqual(self.left, [])
        for then in OTHERS:
            self.choose(then)
            self.refused('more', session, WRITTEN_HERE)

    def test_a_damaged_entry_marks_the_chat_and_keeps_one(self):
        for entry in (DAMAGED, af.entry('http://192.168.1.5/v1')):
            with self.subTest(entry=entry):
                self.choose(entry)
                session, lines = self.send('private words')
                self.assertEqual(lines, [{'t': 'note', 'd': providers.DAMAGED}, {'t': 'done', 'status': 'failed'}])
                self.choose(HOSTED)
                self.refused('more', session, WRITTEN_HERE)
        self.local('Hi.')
        session, _ = self.send('private words')
        self.choose(DAMAGED)
        self.assertEqual(self.send('more', session)[1][-1]['status'], 'failed')
        self.assertEqual(self.left, [])

    def test_another_model_on_this_computer_goes_on_with_the_chat(self):
        self.local('One.')
        session, _ = self.send('first words')
        server = self.local('Two.')
        self.assertEqual(self.send('second words', session)[1][-1]['status'], 'ok')
        self.assertIn('first words', server.bodies[0]['messages'][1]['content'])
        self.assertEqual(self.left, [])

    def test_a_chat_marked_while_another_send_reads_it_is_still_refused(self):
        self.choose({'kind': 'none'})
        session, _ = self.send('for anyone')
        real, self.left = chat.Sessions.messages, []

        def read(sessions, db, number):
            found = real(sessions, db, number)
            with closing(sessions.connect()) as other:   # Another tab's prompt for a model here lands in between.
                sessions.start_send(other, number, 'private words', 'auto', local=True)
            return found

        with patch.object(chat.Sessions, 'messages', read):
            status, data = self.request('/api/send', {'session': session, 'text': 'more'})
        self.assertEqual((status, json.loads(data)['error'], self.left), (409, WRITTEN_HERE, []))

    def test_the_note_of_a_change_while_the_prompt_waited(self):
        self.assertEqual(chat.CHANGED, 'The assistant was changed while this prompt waited. ' + WRITTEN_HERE)
        self.local('Hi.')
        real = chat.lock.try_hold

        def hold(*args, **options):
            self.choose({'kind': 'none'})
            return real(*args, **options)

        with patch.object(chat.lock, 'try_hold', hold):
            session, lines = self.send('private words')
        self.assertEqual(lines[0], {'t': 'note', 'd': chat.CHANGED})
        self.refused('private words', session, WRITTEN_HERE)   # Try again on the card cannot send it on either.


class PromiseTests(LocalChatCase):
    def test_a_prompt_the_page_said_stays_here_is_not_sent_to_another_assistant(self):
        for then in OTHERS:
            with self.subTest(then=then):
                self.choose(then)
                self.refused('private words', None, PROMISED, stays=True)
        self.choose({'kind': 'none'})
        session, _ = self.send('for anyone', stays=False)
        self.refused('private words', session, PROMISED, stays=True)

    def test_a_kept_promise_and_an_older_page(self):
        self.local('One.', 'Two.', 'Three.')
        for more in ({'stays': True}, {'stays': False}, {}):
            self.assertEqual(self.send('q', **more)[1][-1]['status'], 'ok')
        for wrong in (None, 1, 0, 'true', []):
            with self.subTest(wrong=wrong):
                self.assertEqual(self.request('/api/send', {'session': None, 'text': 'q', 'stays': wrong})[0], 400)
        self.assertEqual(self.left, [])

    def test_the_page_sends_its_promise_and_gives_a_refused_prompt_back(self):
        script = (af.ROOT / 'peernode' / 'web' / 'chat.js').read_text(encoding='utf-8')
        for words in ("api('/api/send', {session: page.session, text, stays}", 'if (response.status === 409) {',
                      "'This chat was written for a model on this computer, so it is not sent to the assistant you have now. '",
                      '!staysHere() && page.local ? WRITTEN_HERE', '(staysHere() ? STAYS : leaves)',
                      "  if (page.controller) return;\n  notice('');\n  page.session = id;"):   # A notice is about one chat.
            self.assertIn(words, script)


class StoreTests(unittest.TestCase):
    OLD = ('CREATE TABLE sessions(id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, created REAL NOT NULL, '
           'updated REAL NOT NULL)')

    def old_store(self):
        node = af.light_node(self)
        with closing(sqlite3.connect(Path(node.folder) / chat_store.CHAT_STORE)) as db:
            db.execute(self.OLD)
            db.execute('INSERT INTO sessions(title, created, updated) VALUES(?,?,?)', ('old chat', time.time(), time.time()))
            db.commit()
        return chat_store.Sessions(node.folder)

    @staticmethod
    def columns(db):
        return [row['name'] for row in db.execute('PRAGMA table_info(sessions)')]

    def test_an_older_store_gets_the_column_in_place(self):
        sessions = self.old_store()
        for _ in range(2):
            with closing(sessions.connect()) as db:
                self.assertEqual(self.columns(db).count('local'), 1)
                self.assertEqual([row['title'] for row in sessions.listing(db)], ['old chat'])
                self.assertFalse(sessions.is_local(db, 1))
        with closing(sessions.connect()) as db:   # An older release still writes to the changed store.
            db.execute('INSERT INTO sessions(title, created, updated) VALUES(?,?,?)', ('from before', 1, 1))
            self.assertFalse(sessions.is_local(db, 2))

    def test_two_processes_open_an_older_store_at_once(self):
        sessions, real, first = self.old_store(), chat_store.immediate, []

        def late(db):   # The other process adds the column between this one's look and its write lock.
            if not first:
                first.append(1)
                sessions.connect().close()
            return real(db)

        with patch.object(chat_store, 'immediate', late), closing(sessions.connect()) as db:
            self.assertEqual(self.columns(db).count('local'), 1)
        self.assertEqual(first, [1])

    def test_a_refused_send_leaves_no_mark(self):
        node = af.light_node(self)
        sessions = chat_store.Sessions(node.folder)
        with closing(sessions.connect()) as db:
            session = sessions.start_send(db, None, 'q', 'auto')
            with patch.object(chat_store, 'MAX_MESSAGES', 1), self.assertRaises(chat_store.Full):
                sessions.start_send(db, session, 'q', 'auto', local=True)
            self.assertFalse(sessions.is_local(db, session))


if __name__ == '__main__':
    unittest.main()
