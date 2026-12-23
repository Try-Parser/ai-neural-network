"""Chat page: owner key, Host/Origin checks, no CORS or cookie, loopback, sessions, streamed answers, no picker."""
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
from peernode import assistant, chat, chat_store, lock, node as nodes, store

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

    def send(self, text, session=None):
        status, _, data = self.request('/api/send', {'session': session, 'text': text})
        self.assertEqual(status, 200, data)
        return [json.loads(line) for line in data.splitlines()]

    def test_owner_key_host_origin_and_body_checks(self):
        self.assertEqual(self.request('/api/state', key=False)[0], 401)
        self.assertEqual(self.request('/api/state', key='x' * 43)[0], 401)
        self.assertEqual(self.request('/api/state')[0], 200)
        self.assertEqual(self.request('/', key=False)[0], 200)
        self.assertEqual(self.request('/api/state', host='evil.example:80')[0], 421)
        self.assertEqual(self.request('/api/delete', {}, origin=False)[0], 403)
        self.assertEqual(self.request('/api/delete', {}, origin='http://evil.example')[0], 403)
        self.assertEqual(self.request('/api/delete', {}, key=False)[0], 401)
        self.assertEqual(self.request('/api/delete', raw=b'"' + b'a' * 60000 + b'"', key=False)[0], 401)
        self.assertEqual(self.request('/api/delete', {}, kind='text/plain')[0], 400)
        self.assertEqual(self.request('/api/delete', raw=b'{not json')[0], 400)
        self.assertEqual(self.request('/api/delete', raw=b'"' + b'a' * 70000 + b'"')[0], 413)
        self.assertEqual(self.request('/api/nothing')[0], 404)
        self.assertEqual(self.request('/api/refresh', {})[0], 404)   # Who answers is picked per send.

    def test_no_cors_no_cookie_and_the_status_page_headers(self):
        for path, body in (('/', None), ('/api/state', None), ('/api/state', {}), ('/api/delete', {'session': 1})):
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
        for name in ('chat.js', 'chat-render.js', 'settings.js', 'settings-cards.js'):
            with self.subTest(name):
                text = (ROOT / 'peernode' / 'web' / name).read_text(encoding='utf-8')
                for markup in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write'):
                    self.assertNotIn(markup, text)
                self.assertLess(len(text.splitlines()), 500)
                status, headers, body = self.request('/' + name, key=False)
                self.assertEqual((status, headers.get('Content-Type'), body),
                                 (200, 'text/javascript; charset=utf-8', text.encode('utf-8')))
        script = (ROOT / 'peernode' / 'web' / 'chat.js').read_text(encoding='utf-8')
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
        self.configure(assistant={'kind': 'none'})   # No machine can answer: the knowledge search instead.
        lines = self.send('how to write a failing test')
        self.assertEqual([line['t'] for line in lines], ['session', 'search', 'text', 'done'])
        self.assertEqual(lines[-1]['status'], 'ok')
        self.assertTrue(lines[2]['d'].startswith('No machine can answer right now. Here is what the network knows'))
        self.assertIn('untrusted', lines[2]['d'])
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
        runs, real = [], assistant.OwnRun

        def own_run(*args, **options):
            runs.append(real(*args, **options))
            return runs[-1]

        with patch.dict(os.environ, FAKE_CLAUDE_PLAN=environ['FAKE_CLAUDE_PLAN']), \
                patch.object(chat.assistant, 'OwnRun', own_run), \
                patch.object(chat.assistant, 'Run', side_effect=AssertionError('an own prompt got the locked run')):
            first = self.send('first prompt')
            self.assertEqual([line['t'] for line in first], ['session', 'machine', 'text', 'text', 'done'])
            self.assertEqual(first[1], {'t': 'machine', 'name': 'alice'})
            self.assertEqual([line.get('d') for line in first if line['t'] == 'text'], ['Hello', ', world'])
            self.assertEqual(first[-1], {'t': 'done', 'status': 'ok'})
            self.send('second prompt', session=first[0]['id'])
        seen = json.loads(record.read_text(encoding='utf-8'))
        carried = seen['stdin']
        self.assertEqual([(run.deadline, run.folder) for run in runs], [(600.0, str(Path.home()))] * 2)
        self.assertEqual(Path(seen['cwd']).resolve(), Path.home().resolve())   # The owner's own Claude Code:
        self.assertIn('--append-system-prompt', seen['argv'])
        self.assertFalse({'--restricted', '--strict-mcp-config', '--tools', '--settings'} & set(seen['argv']))
        self.assertIn('Owner: first prompt', carried)
        self.assertIn('Answer from alice: Hello, world', carried)
        self.assertTrue(carried.endswith('New prompt:\nsecond prompt'))
        detail = json.loads(self.request('/api/sessions/%d' % first[0]['id'])[2])
        self.assertEqual(detail['messages'][1]['text'], 'Hello, world')

    def test_this_machine_busy_limited_or_off_falls_back_to_the_search_when_no_member_answers(self):
        with lock.try_hold(self.alice.folder / assistant.RUN_LOCK) as held:
            self.assertTrue(held)
            lines = self.send('x')
        self.assertEqual(([line['t'] for line in lines][1], lines[-1]['status']), ('search', 'ok'))
        environ, _, _ = fc.plan(self, [fc.init_event(), fc.result("You've hit your session limit · resets 3pm",
                                                                  error=True)])
        with patch.dict(os.environ, FAKE_CLAUDE_PLAN=environ['FAKE_CLAUDE_PLAN']):
            lines = self.send('y')   # The limit came before any text: the pick moves on.
        self.assertEqual((lines[1]['t'], lines[-1]['status']), ('search', 'ok'))
        with closing(self.alice.open()) as db:
            limited = int(db.execute("SELECT value FROM meta WHERE key='limited_until'").fetchone()[0])
        self.assertGreater(limited, time.time())
        with patch.object(chat.assistant, 'OwnRun', side_effect=AssertionError('a limited machine started a run')):
            self.assertEqual(self.send('z')[1]['t'], 'search')
        with closing(self.alice.open()) as db:
            store.clear_limited(db)
        self.configure(assistant={'kind': 'none'})
        self.assertEqual(self.send('z')[1]['t'], 'search')
        with patch.object(chat_store, 'MAX_FILE', 0):
            self.assertEqual(self.request('/api/send', {'session': None, 'text': 'q'})[0], 409)
        self.assertEqual(self.request('/api/send', {'session': None, 'text': 'q' * 8001})[0], 400)

    def test_a_prompt_that_is_not_valid_unicode_is_stored_and_answered(self):
        environ, record, _ = fc.plan(self, [fc.init_event(), fc.text('Hi.'), fc.result('Hi.')])
        with patch.dict(os.environ, FAKE_CLAUDE_PLAN=environ['FAKE_CLAUDE_PLAN']):
            lines = self.send('half \ud800 pair')   # A page may cut an escaped character in two.
        self.assertEqual(lines[-1]['status'], 'ok')
        self.assertIn('half ? pair', json.loads(record.read_text(encoding='utf-8'))['stdin'])
        detail = json.loads(self.request('/api/sessions/%d' % lines[0]['id'])[2])
        self.assertEqual((detail['title'], detail['messages'][0]['text']), ('half ? pair', 'half ? pair'))
        self.assertEqual(detail['messages'][1]['status'], 'ok')

    def test_the_page_never_names_who_answers(self):
        state = json.loads(self.request('/api/state')[2])
        self.assertEqual(state, {'machine': 'alice', 'assistant': 'claude', 'assistantLabel': 'Claude Code',
                                 'staysHere': False, 'network': 'alone'})
        for target in ('local', 'search', 'bob', None):
            with self.subTest(target=target):
                status, _, data = self.request('/api/send', {'session': None, 'text': 'q', 'target': target})
                self.assertEqual(status, 400)
                self.assertIn('picked for you', json.loads(data)['error'])
        self.assertEqual(self.request('/api/send', {'session': None, 'text': 'q', 'other': 1})[0], 400)
        with closing(self.server.sessions.connect()) as db:
            self.assertEqual(self.server.sessions.listing(db), [])
        script = (ROOT / 'peernode/web/chat.js').read_text(encoding='utf-8')
        self.assertNotIn('target:', script)
        self.assertNotIn('/api/refresh', script)
        page = (ROOT / 'peernode/web/chat.html').read_text(encoding='utf-8')
        self.assertNotIn('<select', page)

if __name__ == '__main__':
    unittest.main()
