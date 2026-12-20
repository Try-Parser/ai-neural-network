"""Delegated prompts end to end through the chat page: escaped sizes, a page closed mid-answer, serve stopping,
older members without an offer, stale offers refreshed by one exchange and the owner's way out of a stored limit.
Alice has no assistant of her own here, so every send is picked onto a member (section 18.5, rev 6.5)."""
from contextlib import closing, redirect_stdout
from http.client import HTTPConnection
import io
import json
import os
from pathlib import Path
import shutil
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import claude_fixture as fc
import peer_fixture as fixture
from peernode import assistant, chat, client, exchange, node as nodes, server, store
from test_assistant import alive

ROOT = Path(__file__).resolve().parents[1]


class DelegationTests(unittest.TestCase):
    def setUp(self):
        self.net = fixture.Network(self)
        self.hub, self.alice = self.net.member('hub'), self.net.member('alice')
        patcher = patch.object(assistant, 'command', lambda pinned: fc.FAKE_COMMAND)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.switch(on=True)
        self.listener = fixture.listen(self, self.hub, fixture.Screenless(), script=ROOT / 'peernode.py')
        with closing(self.hub.open()) as db:
            self.hub.append_own(db, 'address', {'host': '127.0.0.1', 'port': self.listener.port, 'mode': 'public'})
        fixture.deliver(self.hub, self.alice)
        with closing(self.alice.open()) as db:
            store.record_offer(db, 'hub', {'state': 'open', 'until': 0})
        self.page = chat.Server(self.alice.folder, 0, ROOT / 'peernode.py')
        threading.Thread(target=self.page.serve_forever, daemon=True).start()
        self.addCleanup(self.page.server_close)
        self.addCleanup(self.page.shutdown)

    def switch(self, on=True):
        config = nodes.read_config(self.hub.folder)
        config.update(assistant={'kind': 'claude', 'path': 'claude', 'version': '2.1.281'}, accept={'on': on, 'daily': 20})
        nodes.write_config(self.hub.folder, config)

    def plan(self, lines, **options):
        environ, record, _ = fc.plan(self, lines, **options)
        patcher = patch.dict(os.environ, FAKE_CLAUDE_PLAN=environ['FAKE_CLAUDE_PLAN'])
        patcher.start()
        self.addCleanup(patcher.stop)
        return record

    def headers(self, body=True):
        found = {'Host': '127.0.0.1:%d' % self.page.port, chat.KEY_HEADER: self.page.key}
        if body:
            found.update({'Origin': 'http://127.0.0.1:%d' % self.page.port, 'Content-Type': 'application/json'})
        return found

    def post(self, path, body):
        connection = HTTPConnection('127.0.0.1', self.page.port, timeout=60)
        data = json.dumps(body, ensure_ascii=False).encode('utf-8')   # As the page's JSON.stringify sends it.
        connection.request('POST', path, body=data, headers=self.headers())
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response.status, data

    def settle(self):
        """Wait until no slot of the host is busy (its store closed), as a stopped run ends within seconds."""
        started = time.monotonic()
        while self.listener.busy:
            self.assertLess(time.monotonic() - started, 20, 'the host kept a slot after the run ended')
            time.sleep(0.2)

    def stored(self):
        with closing(self.page.sessions.connect()) as db:
            return [dict(row) for row in db.execute('SELECT * FROM messages ORDER BY session, seq')]

    def test_escaped_sizes_a_long_e_acute_and_cjk_chat_reaches_the_host_and_a_cjk_answer_arrives_whole(self):
        answer = '中' * 20000 + 'é' * 3000
        deltas = [fc.text(answer[start:start + 1000]) for start in range(0, len(answer), 1000)]
        record = self.plan([fc.init_event()] + deltas + [fc.result('done')])
        sessions = self.page.sessions
        with closing(sessions.connect()) as db:
            session = sessions.start_send(db, None, 'é' * 7000, 'local')
            sessions.add(db, session, 'assistant', 'local', '漢字' * 3500, 'ok')
            sessions.add(db, session, 'user', 'hub', 'newest earlier turn ' + 'é' * 6000, None)
        status, data = self.post('/api/send', {'session': session, 'text': '日本語 ' * 1000})
        lines = [json.loads(line) for line in data.splitlines()]
        self.assertEqual((status, lines[-1]), (200, {'t': 'done', 'status': 'ok'}))
        self.assertEqual(lines[1], {'t': 'machine', 'name': 'hub'})
        self.assertEqual(''.join(line['d'] for line in lines if line['t'] == 'text'), answer)
        sent = json.loads(record.read_text(encoding='utf-8'))['stdin']
        self.assertLessEqual(chat.wire_size(sent), chat.MAX_WIRE)
        self.assertIn('newest earlier turn', sent)   # Newest kept first; the oldest turns did not fit.
        self.assertNotIn('漢字', sent)
        self.assertTrue(sent.endswith('New prompt:\n' + '日本語 ' * 1000))
        too_long = {'session': None, 'text': '😀' * 6000}   # 12 bytes each as escaped JSON: never leaves alice.
        with patch.object(client, 'prompt', side_effect=AssertionError('a too long prompt left the machine')):
            status, data = self.post('/api/send', too_long)
        self.assertEqual((status, json.loads(data.splitlines()[1])), (200, {'t': 'search'}))
        self.assertTrue(json.loads(data.splitlines()[2])['d'].startswith(
            'This message is too long to send to another machine. Here is what the network knows.'))

    def test_a_page_closed_during_a_delegated_answer_is_stored_as_stopped(self):
        self.plan([fc.init_event(), fc.text('first'), fc.text('x' * 40000), fc.text('y' * 20000), fc.result('z')],
                  pause=1.5)
        body = json.dumps({'session': None, 'text': 'tell me'}).encode()
        raw = socket.create_connection(('127.0.0.1', self.page.port), timeout=30)
        head = ''.join('%s: %s\r\n' % pair for pair in dict(self.headers(), **{'Content-Length': len(body)}).items())
        raw.sendall(('POST /api/send HTTP/1.1\r\n' + head + '\r\n').encode() + body)
        seen = b''
        while b'"t": "text"' not in seen:
            part = raw.recv(4096)
            self.assertTrue(part, 'the page got no answer text')
            seen += part
        raw.close()   # The page's Stop.
        for _ in range(300):
            answers = [row for row in self.stored() if row['role'] == 'assistant']
            if answers:
                break
            time.sleep(0.1)
        self.assertEqual([(row['target'], row['status']) for row in answers], [('hub', 'stopped')])
        self.settle()

    def test_serve_stopping_ends_a_delegated_run_and_its_children(self):
        pidfile = Path(tempfile.mkdtemp()) / 'grandchild.pid'
        self.addCleanup(shutil.rmtree, pidfile.parent, True)
        self.plan([fc.init_event(), fc.text('one')], hold=60, grandchild=str(pidfile))
        thread = threading.Thread(target=lambda: client.prompt(self.alice, 'hub', 'long', lambda chunk: None))
        thread.start()
        for _ in range(200):
            if pidfile.exists() and pidfile.read_text().strip():
                break
            time.sleep(0.1)
        pid = int(pidfile.read_text())
        self.listener.stop()   # Ctrl+C or a stop: serve_forever's finally runs.
        deadline = time.monotonic() + 10
        while alive(pid) and time.monotonic() < deadline:
            time.sleep(0.2)
        self.assertFalse(alive(pid), 'a grandchild of the CLI outlived serve')
        thread.join(30)
        self.settle()

    def test_an_older_member_without_an_offer_still_exchanges_and_nothing_is_recorded(self):
        old_request = {'v': 1, 'to': 'hub', 'have': {}, 'entries': [], 'certs': {}}
        old_answer = {'have': {}, 'entries': [], 'certs': {}}
        self.assertIsNotNone(exchange.parse_message(json.dumps(old_request).encode(), request=True))
        self.assertIsNotNone(exchange.parse_message(json.dumps(old_answer).encode(), request=False))
        for bad in ({'state': 'open'}, None, 'open'):
            self.assertIsNone(exchange.parse_message(json.dumps(dict(old_answer, offer=bad)).encode(), request=False))
        build, answer = client.request_for, server.respond

        def without_offer(line):   # An older member: no offer and no statuses (rev 7) on its lines.
            message = json.loads(line)
            del message['offer'], message['statuses']
            return json.dumps(message).encode() + b'\n'

        fixture.seeds(self.alice, self.listener)
        with closing(self.alice.open()) as db:   # The offer setUp recorded for the picks of the other tests.
            db.execute('UPDATE peers SET offer=NULL, offer_until=NULL, offer_seen=NULL')
        with patch.object(client, 'request_for', lambda node, name, own=None: without_offer(build(node, name, own))), \
                patch.object(server, 'respond', lambda *args: without_offer(answer(*args))):
            self.assertEqual(client.ask(self.alice, fixture.Screenless())['contacted'], ['hub'])
        for member, other in ((self.hub, 'alice'), (self.alice, 'hub')):
            with closing(member.open()) as db:
                row = db.execute('SELECT last_ok, offer FROM peers WHERE name=?', (other,)).fetchone()
                self.assertIsNotNone(row['last_ok'])
                self.assertIsNone(row['offer'])

    def test_stale_offers_trigger_one_exchange_and_an_off_member_leaves_the_search(self):
        self.plan([fc.init_event(), fc.text('fresh answer'), fc.result('fresh answer')])
        asks, real = [], client.ask

        def counted(*args, **kwargs):
            asks.append(args[0].name)
            return real(*args, **kwargs)

        def stale():
            with closing(self.alice.open()) as db:
                db.execute('UPDATE peers SET offer_seen=? WHERE name=?', (time.time() - 16 * 60, 'hub'))

        stale()
        with patch.object(client, 'ask', counted):
            status, data = self.post('/api/send', {'session': None, 'text': 'q'})
        lines = [json.loads(line) for line in data.splitlines()]
        self.assertEqual((asks, lines[1], lines[-1]['status']), (['alice'], {'t': 'machine', 'name': 'hub'}, 'ok'))
        with patch.object(client, 'ask', counted):   # Fresh now (the done line carried it): no second exchange.
            self.post('/api/send', {'session': None, 'text': 'q'})
        self.assertEqual(asks, ['alice'])
        self.switch(on=False)
        stale()
        with patch.object(client, 'ask', counted):   # One exchange, and the search after it reads the cache.
            status, data = self.post('/api/send', {'session': None, 'text': 'q'})
        self.assertEqual((asks, json.loads(data.splitlines()[1])), (['alice', 'alice'], {'t': 'search'}))
        with closing(self.alice.open()) as db:
            self.assertEqual(store.offers(db)['hub']['state'], 'off')

    def test_accept_on_clears_a_stored_limit(self):
        with closing(self.hub.open()) as db:
            store.mark_limited(db, time.time() + 3600)
            self.assertEqual(store.own_offer(db, nodes.read_config(self.hub.folder))['state'], 'limited')
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(fixture.cli().main(['--folder', str(self.hub.folder), 'accept', 'on']), 0)
        self.assertIn('stored usage limit is cleared', out.getvalue())
        with closing(self.hub.open()) as db:
            self.assertEqual(store.own_offer(db, nodes.read_config(self.hub.folder))['state'], 'open')
        self.plan([fc.init_event(), fc.text('back'), fc.result('back')])
        self.assertEqual(client.prompt(self.alice, 'hub', 'x', lambda chunk: None), 'ok')


if __name__ == '__main__':
    unittest.main()
