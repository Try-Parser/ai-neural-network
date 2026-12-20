"""Chat page: owner key, Host/Origin checks, no CORS or cookie, loopback, sessions, streamed answers, the picker."""
from contextlib import closing
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import socket
import threading
import time
import unittest
from unittest.mock import patch

import claude_fixture as fc
import peer_fixture as fixture
from peernode import assistant, chat, lock, node as nodes, store

ROOT = Path(__file__).resolve().parents[1]


class ChatTests(unittest.TestCase):
    def setUp(self):
        self.net = fixture.Network(self)
        self.alice = self.net.member('alice')
        self.configure(assistant={'kind': 'claude', 'path': 'claude', 'version': '2.1.281'})
        patcher = patch.object(assistant, 'command', lambda pinned: fc.FAKE_COMMAND)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.server = chat.Server(self.alice.folder, 0, ROOT / 'peernode.py')
        self.port, self.key = self.server.port, self.server.key
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def configure(self, **changes):
        config = nodes.read_config(self.alice.folder)
        config.update(changes)
        nodes.write_config(self.alice.folder, config)

    def request(self, path, body=None, key=True, host=None, origin=True, kind='application/json', raw=None):
        connection = HTTPConnection('127.0.0.1', self.port, timeout=30)
        method = 'POST' if body is not None or raw is not None else 'GET'
        connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        connection.putheader('Host', host or '127.0.0.1:%d' % self.port)
        if key:
            connection.putheader(chat.KEY_HEADER, self.key if key is True else key)
        if method == 'POST':
            if origin:
                connection.putheader('Origin', 'http://127.0.0.1:%d' % self.port if origin is True else origin)
            data = raw if raw is not None else json.dumps(body).encode()
            connection.putheader('Content-Type', kind)
            connection.putheader('Content-Length', str(len(data)))
            connection.endheaders(data)
        else:
            connection.endheaders()
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response.status, response.headers, data

    def send(self, text, target, session=None):
        status, _, data = self.request('/api/send', {'session': session, 'text': text, 'target': target})
        self.assertEqual(status, 200, data)
        return [json.loads(line) for line in data.splitlines()]

    def test_owner_key_host_origin_and_body_checks(self):
        self.assertEqual(self.request('/api/state', key=False)[0], 401)
        self.assertEqual(self.request('/api/state', key='x' * 43)[0], 401)
        self.assertEqual(self.request('/api/state')[0], 200)
        self.assertEqual(self.request('/', key=False)[0], 200)
        self.assertEqual(self.request('/api/state', host='evil.example:80')[0], 421)
        self.assertEqual(self.request('/api/refresh', {}, origin=False)[0], 403)
        self.assertEqual(self.request('/api/refresh', {}, origin='http://evil.example')[0], 403)
        self.assertEqual(self.request('/api/refresh', {}, key=False)[0], 401)
        self.assertEqual(self.request('/api/refresh', {}, kind='text/plain')[0], 400)
        self.assertEqual(self.request('/api/refresh', raw=b'{not json')[0], 400)
        self.assertEqual(self.request('/api/refresh', raw=b'"' + b'a' * 70000 + b'"')[0], 413)
        self.assertEqual(self.request('/api/nothing')[0], 404)

    def test_no_cors_no_cookie_and_the_status_page_headers(self):
        for path, body in (('/', None), ('/api/state', None), ('/api/state', {}), ('/api/refresh', {})):
            status, headers, _ = self.request(path, body)
            with self.subTest(path=path, status=status):
                self.assertFalse([name for name in headers if name.lower().startswith('access-control')])
                self.assertIsNone(headers.get('Set-Cookie'))
                self.assertIn("frame-ancestors 'none'", headers.get('Content-Security-Policy', ''))
        connection = HTTPConnection('127.0.0.1', self.port, timeout=5)
        connection.request('OPTIONS', '/api/send', headers={'Origin': 'http://evil.example',
                                                            'Access-Control-Request-Method': 'POST'})
        response = connection.getresponse()
        self.assertIn(response.status, (403, 405))   # Refused either way: wrong Origin or method.
        self.assertIsNone(response.getheader('Access-Control-Allow-Origin'))
        connection.close()

    def test_binds_loopback_only_and_refuses_a_second_bind(self):
        self.assertEqual(self.server.server_address[0], '127.0.0.1')
        other = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.addCleanup(other.close)
        other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with self.assertRaises(OSError):
            other.bind(('127.0.0.1', self.port))
        with self.assertRaises(OSError):
            chat.Server(self.alice.folder, self.port, ROOT / 'peernode.py')

    def test_page_script_uses_textcontent_only_and_removes_the_key_from_the_address(self):
        script = (ROOT / 'peernode' / 'web' / 'chat.js').read_text(encoding='utf-8')
        self.assertNotIn('innerHTML', script)
        self.assertNotIn('outerHTML', script)
        self.assertIn('history.replaceState', script)
        self.assertIn('sessionStorage', script)
        self.assertIn("'X-Peer-Chat-Key'", script)

    def test_page_script_starts_a_new_chat_after_a_delete_elsewhere_and_fails_a_stream_without_done(self):
        script = (ROOT / 'peernode' / 'web' / 'chat.js').read_text(encoding='utf-8')
        deleted = script.index("response.status === 404 && page.session !== null")
        branch = script[deleted:script.index('if (!response.ok)', deleted)]
        for part in ('page.session = null;', "history.pushState({s: null}, '', '/');",
                     "'This chat was deleted in another tab. Try again starts a new chat.'"):
            self.assertIn(part, branch)
        loop_end = script.index("answer.status = answer.status || 'failed';   // A stream")
        self.assertLess(script.index('if (done) break;'), loop_end)
        self.assertLess(loop_end, script.index('} catch (error) {', loop_end))
        self.assertLess(len(script.splitlines()), 500)

    def test_sessions_search_answers_and_delete(self):
        fixture.lesson(self.net.member('bob'), 'Write the failing test first, then the change.')
        fixture.deliver(nodes.Node(self.net.base / 'bob'), self.alice)
        lines = self.send('how to write a failing test', 'search')
        self.assertEqual([line['t'] for line in lines], ['session', 'text', 'done'])
        self.assertEqual(lines[-1]['status'], 'ok')
        self.assertIn('untrusted', lines[1]['d'])
        session = lines[0]['id']
        listing = json.loads(self.request('/api/sessions')[2])['sessions']
        self.assertEqual([item['title'] for item in listing], ['how to write a failing test'])
        detail = json.loads(self.request('/api/sessions/%d' % session)[2])
        self.assertEqual([message['role'] for message in detail['messages']], ['user', 'search'])
        with closing(self.server.sessions.connect()) as db:
            self.assertEqual(db.execute('PRAGMA secure_delete').fetchone()[0], 1)
        self.assertEqual(self.request('/api/delete', {'session': session})[0], 200)
        self.assertEqual(json.loads(self.request('/api/sessions')[2])['sessions'], [])
        self.assertEqual(self.request('/api/sessions/%d' % session)[0], 404)

    def test_local_answer_streams_in_order_is_stored_and_carries_the_chat(self):
        environ, record, _ = fc.plan(self, [fc.init_event(), fc.text('Hello'), fc.text(', world'),
                                            fc.result('Hello, world')])
        with patch.dict(os.environ, FAKE_CLAUDE_PLAN=environ['FAKE_CLAUDE_PLAN']):
            first = self.send('first prompt', 'local')
            self.assertEqual([line.get('d') for line in first if line['t'] == 'text'], ['Hello', ', world'])
            self.assertEqual(first[-1], {'t': 'done', 'status': 'ok'})
            self.send('second prompt', 'local', session=first[0]['id'])
        carried = json.loads(record.read_text(encoding='utf-8'))['stdin']
        self.assertIn('Owner: first prompt', carried)
        self.assertIn('Answer from alice: Hello, world', carried)
        self.assertTrue(carried.endswith('New prompt:\nsecond prompt'))
        detail = json.loads(self.request('/api/sessions/%d' % first[0]['id'])[2])
        self.assertEqual(detail['messages'][1]['text'], 'Hello, world')

    def test_busy_limited_off_and_caps(self):
        with lock.try_hold(self.alice.folder / assistant.RUN_LOCK) as held:
            self.assertTrue(held)
            self.assertEqual(self.send('x', 'local')[-1]['status'], 'busy')
        environ, _, _ = fc.plan(self, [fc.init_event(), fc.result("You've hit your session limit · resets 3pm",
                                                                  error=True)])
        with patch.dict(os.environ, FAKE_CLAUDE_PLAN=environ['FAKE_CLAUDE_PLAN']):
            done = self.send('y', 'local')[-1]
        self.assertEqual(done['status'], 'limited')
        with closing(self.alice.open()) as db:
            limited = int(db.execute("SELECT value FROM meta WHERE key='limited_until'").fetchone()[0])
        self.assertEqual(done['until'], limited)
        self.configure(assistant={'kind': 'none'})
        self.assertEqual(self.send('z', 'local')[-1]['status'], 'off')
        with patch.object(chat, 'MAX_FILE', 0):
            self.assertEqual(self.request('/api/send', {'session': None, 'text': 'q', 'target': 'search'})[0], 409)
        self.assertEqual(self.request('/api/send', {'session': None, 'text': 'q' * 8001, 'target': 'search'})[0], 400)

    def test_picker_defaults_and_never_preselects_a_member(self):
        bob = self.net.member('bob')
        with closing(bob.open()) as db:
            bob.append_own(db, 'address', {'host': '127.0.0.1', 'port': 7700, 'mode': 'public'})
        fixture.deliver(bob, self.alice)
        with closing(self.alice.open()) as db:
            store.record_offer(db, 'bob', {'state': 'open', 'until': 0})
        for path, body in (('/api/state', None), ('/api/refresh', {})):
            state = json.loads(self.request(path, body)[2])
            self.assertEqual(state['default'], 'local')
            self.assertEqual([item['value'] for item in state['targets']], ['local', 'search', 'bob'])
            self.assertEqual(state['targets'][2]['state'], 'open')
        self.configure(assistant={'kind': 'none'})
        state = json.loads(self.request('/api/state')[2])
        self.assertEqual(state['default'], 'search')
        self.assertNotIn('local', [item['value'] for item in state['targets']])
        self.assertIn('select.value = page.state.default', (ROOT / 'peernode/web/chat.js').read_text(encoding='utf-8'))

    def test_a_member_that_does_not_listen_is_off_and_offers_go_stale(self):
        carol = self.net.member('carol')
        fixture.lesson(carol, 'Keep each change small.')
        fixture.deliver(carol, self.alice)
        with closing(self.alice.open()) as db:
            store.record_offer(db, 'carol', {'state': 'open', 'until': 0})
            self.assertEqual(store.offers(db, time.time() + 16 * 60)['carol']['state'], 'unknown')
        state = json.loads(self.request('/api/state')[2])
        self.assertEqual({item['value']: item['state'] for item in state['targets']}['carol'], 'off')


if __name__ == '__main__':
    unittest.main()
