"""What runs on each machine (section 19.5), end to end: hook calls to the unlisted report_work tool, the rows in the signed
status, the pages and terminal that show them, Refresh, and the lines that connect a client."""
from contextlib import closing
import hashlib
from http.client import HTTPConnection
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

import peer_fixture as fixture
from peernode import client, connector, exchange, identity, sessions, settings_page, status, statuses, store, tools, web
from peernode.screen import Screen
from settings_fixture import Page
from test_running_work import AGENT, FLOW, SHELL, listed
from test_sessions import initialize

ROOT = Path(__file__).resolve().parents[1]
BEFORE = ROOT / 'tests' / 'exchange_before_work.py'   # exchange.py as released before this change, unmodified.
BEFORE_SHA256 = '4bc89aca24e5e117b2989a9e6d148f12b7fc63d227ae184eda775122b50784c9'


class Base(unittest.TestCase):
    def setUp(self):
        self.net = fixture.Network(self)
        self.alice = self.net.member('alice')
        self.project = self.net.base / 'work' / 'my-project'
        self.project.mkdir(parents=True)

    def server(self, member=None):
        """A plain mcp server in the project folder, after initialize."""
        member, cwd = member or self.alice, os.getcwd()
        server = tools.Tools(member, lambda: Screen(member.config), register=True)
        os.chdir(self.project)
        try:
            server.start_session({'clientInfo': {'name': 'claude-code'}})
        finally:
            os.chdir(cwd)
        self.addCleanup(server.close)
        return server

    def hook(self, server, event, key='', name='', **more):
        answer = server.call({'name': 'report_work', 'arguments': {'event': event, 'id': key, 'name': name, **more}})
        self.assertEqual(answer, {'content': [{'type': 'text', 'text': '{}'}], 'isError': False})


class ToolTests(Base):
    def test_a_hook_call_shows_in_this_machines_rows_until_the_session_ends(self):
        with patch.object(client, 'ask', lambda node, screen: {}):
            server = self.server()
            self.hook(server, 'SubagentStart', 'a1', 'frank-coder')
            self.assertEqual([(row['folder'], row['client']) for row in sessions.listed(self.alice.folder)],
                             [('my-project', 'claude-code'), ('my-project', 'agent.frank-coder')])
            self.hook(server, 'SubagentStop', 'a1', 'frank-coder')
            self.assertEqual(len(sessions.listed(self.alice.folder)), 1)
            self.hook(server, 'Stop', tasks=listed(FLOW))
            server.close()
        self.assertEqual(sessions.listed(self.alice.folder), [])

    def test_the_tool_is_not_listed_and_a_chat_run_has_none(self):
        calls = [{'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'},
                 {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {'name': 'report_work', 'arguments': {}}}]
        stdin = b''.join(json.dumps(call).encode() + b'\n' for call in calls)
        for chat_mode in (False, True):
            with self.subTest(chat=chat_mode):
                out = io.BytesIO()
                tools.main(self.alice, fixture.Screenless, stdin=io.BytesIO(stdin), stdout=out, chat=chat_mode)
                tool_list, answer = map(json.loads, out.getvalue().splitlines())
                self.assertNotIn('report_work', json.dumps(tool_list))
                self.assertEqual('error' in answer, chat_mode)

    def test_no_call_ever_fails(self):
        with patch.object(client, 'ask', lambda node, screen: {}):
            server = self.server()
            for arguments in (None, 5, [], {}, {'event': []}, {'event': 'SubagentStart', 'id': {}, 'name': []},
                              {'event': 'Stop', 'tasks': {'a': 1}, 'more': 1}):
                self.assertEqual(server.call({'name': 'report_work', 'arguments': arguments})['isError'], False)
            with patch.object(sessions.os, 'replace', side_effect=PermissionError('in use')):
                self.hook(server, 'SubagentStart', 'a1', 'frank-coder')   # A reader holds the file open.
            self.assertEqual(len(sessions.listed(self.alice.folder)), 1)
            self.hook(server, 'Stop', tasks='unreadable')
            self.assertEqual(len(sessions.listed(self.alice.folder)), 2)   # The next call made it good.
            with patch.object(server.work, 'take', side_effect=RuntimeError('a defect')):
                self.hook(server, 'Stop')
        bare = tools.Tools(self.alice, fixture.Screenless, register=True)   # A call before initialize.
        self.hook(bare, 'SubagentStart', 'a1', 'frank-coder')

    def test_the_answer_does_not_wait_for_the_exchange_and_ten_calls_make_one(self):
        started, go, calls = threading.Event(), threading.Event(), []

        def slow(node, screen):
            calls.append(1)
            started.set()
            go.wait(20)
            return {}

        with patch.object(client, 'ask', slow):
            server, begun = self.server(), time.monotonic()
            self.assertIsNone(server.sender.thread)   # An open assistant alone starts nothing.
            for index in range(10):
                self.hook(server, 'SubagentStart', 'a%d' % index, 'n%d' % index)
            self.assertTrue(started.wait(10))
            self.assertLess(time.monotonic() - begun, 10)   # Every call was answered while the exchange still runs.
            self.assertFalse(go.is_set())
            go.set()
            time.sleep(0.3)
            self.assertEqual(calls, [1])   # The next one may go in 2 minutes.
            server.close()

    def test_a_machine_in_no_network_exchanges_nothing(self):
        folder = self.net.member('solo', join=False)
        with patch.object(client, 'claim_refresh', side_effect=AssertionError('claimed')):
            server = self.server(fixture.nodes.Node(folder))
            self.hook(server, 'SubagentStart', 'a1', 'frank-coder')
            self.assertIsNone(server.sender.thread)
        self.assertEqual([item['name'] for item in status.report(folder, live='detail')['here']['work']], ['-'])

    def test_nothing_but_names_and_times_is_kept_or_logged(self):
        home = self.net.base / 'home'
        home.mkdir()
        environment = dict(os.environ, HOME=str(home), USERPROFILE=str(home))
        process = subprocess.Popen([sys.executable, '-I', '-B', str(ROOT / 'peernode.py'), '--folder',
                                    str(self.alice.folder), 'mcp'], cwd=str(self.project), stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environment)
        self.addCleanup(lambda: process.poll() is None and process.kill())

        def send(line):
            process.stdin.write(line)
            process.stdin.flush()
            return process.stdout.readline()

        answers = send(initialize())
        for arguments in ({'event': 'SubagentStart', 'id': 'CANARY-id', 'name': 'frank-coder'},
                          {'event': 'Stop', 'id': '', 'name': '', 'tasks': listed(dict(AGENT, id='CANARY-id'),
                                                                                  dict(SHELL, name='CANARY-shell'), FLOW)}):
            answers += send(json.dumps({'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {
                'name': 'report_work', 'arguments': arguments}}).encode() + b'\n')
        with closing(self.alice.open()) as db:
            signed = json.dumps(statuses.own_record(self.alice, db))
        page = json.dumps(status.report(self.alice.folder, live='detail'))
        files = b''.join(path.read_bytes() for path in self.alice.folder.rglob('*')
                         if path.is_file() and path.suffix != '.lock')
        process.stdin.close()
        log = process.stderr.read()
        process.wait(20)
        process.stdout.close()
        process.stderr.close()
        for text in (signed, page, files.decode('latin-1')):
            self.assertIn('frank-coder', text)
            self.assertIn('night-audit', text)
        for text in (answers.decode(), log.decode(), signed, page, files.decode('latin-1')):
            self.assertNotIn('CANARY', text)
            self.assertNotIn(str(self.project), text)
        self.assertEqual(list(home.iterdir()), [])   # Nothing under ~/.claude or anywhere else at home.


class WireTests(Base):
    def rows(self, count, client_name='claude-code', running=0):
        return ([{'folder': 'f%02d' % index, 'client': client_name, 'since': index} for index in range(count)]
                + [{'folder': 'p', 'client': 'agent.n%02d' % index, 'since': 1000 + index} for index in range(running)])

    def before(self):
        self.assertEqual(hashlib.sha256(BEFORE.read_bytes().replace(b'\r\n', b'\n')).hexdigest(), BEFORE_SHA256)
        spec = importlib.util.spec_from_file_location('peernode.exchange_before_work', BEFORE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def message(self, record):
        return json.dumps({'have': {}, 'entries': [], 'certs': {}, 'offer': fixture.OFF, 'statuses': [record]}).encode()

    def test_a_member_from_before_this_change_accepts_the_message(self):
        before = self.before()
        with patch.object(client, 'ask', lambda node, screen: {}):
            server = self.server()
            self.hook(server, 'SubagentStart', 'a1', 'plugin:' + 'n' * 60)
            self.hook(server, 'SubagentStart', 'a2', 'two words')
            self.hook(server, 'Stop', tasks=listed(FLOW, dict(FLOW, id='w2', name='two words')))
            with closing(self.alice.open()) as db:
                record = statuses.own_record(self.alice, db)
        self.assertEqual(sorted(row['client'] for row in record['status']['sessions']),
                         ['agent.-', 'agent.plugin.' + 'n' * 20, 'claude-code', 'workflow.-', 'workflow.night-audit'])
        parsed = before.parse_message(self.message(record), request=False)
        self.assertEqual(parsed['statuses'], [record])
        record['status']['work'] = []   # Why no new field: that parser refuses the whole message.
        self.assertIsNone(before.parse_message(self.message(record), request=False))

    def test_sessions_come_first_then_the_newest_work_at_most_20_and_3_kib(self):
        long = 'x' * 40
        base = self.alice.folder / sessions.SESSIONS
        base.mkdir()
        for number in range(3):
            (base / ('%d.lock' % number)).write_bytes(b'')
            (base / ('%d.json' % number)).write_text(json.dumps({'folder': long, 'client': 'c' * 40, 'since': number, 'work': [
                {'client': 'workflow.' + ('%02d' % index) + 'n' * 25, 'since': 10 ** 9 + index} for index in range(20)]}))
        with patch.object(sessions.lock, 'is_held', lambda path: True):
            rows = sessions.listed(self.alice.folder)
            with closing(self.alice.open()) as db:
                record = statuses.own_record(self.alice, db)
        self.assertEqual([row['since'] for row in rows[:3]], [0, 1, 2])
        self.assertEqual([row['since'] - 10 ** 9 for row in rows[3:6]], [19, 19, 19])
        self.assertEqual(len(rows), 20)
        self.assertEqual(record['status']['sessions'], rows)   # Nothing had to be dropped to fit.
        self.assertLessEqual(len(exchange.compact(record)), exchange.MAX_RECORD)

    def test_a_damaged_work_list_never_hides_the_session(self):
        base = self.alice.folder / sessions.SESSIONS
        base.mkdir()
        (base / '1.lock').write_bytes(b'')
        good = {'client': 'agent.good', 'since': 5}
        with patch.object(sessions.lock, 'is_held', lambda path: True):
            for items, names in ((5, []), ([5, good, {'client': 'agent.two words', 'since': 5}, {'client': 'other', 'since': 5},
                                            dict(good, id='x')], ['agent.good'])):
                (base / '1.json').write_text(json.dumps({'folder': 'p', 'client': 'c', 'since': 1, 'work': items}))
                self.assertEqual([row['client'] for row in sessions.listed(self.alice.folder)], ['c'] + names)

    def test_another_machine_sees_it_over_the_network(self):
        hub = self.net.member('hub')
        listener = fixture.listen(self, hub)
        fixture.seeds(self.alice, listener)
        server = self.server()
        self.hook(server, 'SubagentStart', 'a1', 'frank-coder')   # Its own thread makes the exchange.
        end = time.monotonic() + 30
        while time.monotonic() < end:
            with closing(hub.open()) as db:
                found = statuses.shown(db)
            if found:
                break
            time.sleep(0.1)
        self.assertEqual([(item['kind'], item['name'], item['folder']) for item in found[0]['work']],
                         [('agent', 'frank-coder', 'my-project')])
        self.assertEqual([row['client'] for row in found[0]['sessions']], ['claude-code'])   # peer_status: both apart.
        server.close()
        report = status.report(hub.folder)
        self.assertEqual(report['members'][0]['live']['sessionCount'], 1)
        self.assertIn('running agent frank-coder in my-project', status.as_text(status.report(hub.folder, live='detail')))


class PageTests(Base):
    def setUp(self):
        super().setUp()
        with patch.object(client, 'ask', lambda node, screen: {}):
            self.mcp = self.server()
            self.hook(self.mcp, 'SubagentStart', 'a1', 'frank-coder')
            self.mcp.sender.close()
            self.mcp.sender.thread and self.mcp.sender.thread.join(5)
        self.page = Page(self, self.alice.folder)
        self.calls = []

    def ask(self, node, screen):
        self.calls.append(node.name)
        return {'contacted': ['hub'], 'offline': ['bob'], 'stored': 0}

    def stamp(self, age):
        with closing(self.alice.open()) as db, store.transaction(db):
            db.execute('INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)', (client.REFRESH_KEY, str(time.time() - age)))

    def test_names_need_the_key_and_the_keyless_page_has_none(self):
        body = self.page.request('/api/status')[1].decode()
        self.assertIn('frank-coder', body)
        self.assertIn('my-project', body)
        self.assertEqual(self.page.request('/api/status', key=False)[0], 401)
        open_page = web.Server(self.alice.folder, 0)
        threading.Thread(target=open_page.serve_forever, daemon=True).start()
        self.addCleanup(open_page.server_close)
        self.addCleanup(open_page.shutdown)
        connection = HTTPConnection('127.0.0.1', open_page.port, timeout=10)
        connection.request('GET', '/api/status')
        keyless = connection.getresponse().read().decode()
        connection.close()
        self.assertIn('"alice"', keyless)
        for text in ('frank-coder', 'my-project', 'claude-code', '"here"'):
            self.assertNotIn(text, keyless)

    def test_opening_the_page_asks_no_one_and_refresh_asks_once(self):
        self.stamp(16)   # Over the 15 seconds a press waits, under the 2 minutes a hook call does.
        with patch.object(client, 'ask', self.ask):
            for path in ('/network', '/api/status', '/status.js'):
                self.assertEqual(self.page.request(path)[0], 200)
            self.assertEqual(self.calls, [])
            self.assertEqual(self.page.post('refresh', {}), (200, {'contacted': ['hub'], 'offline': ['bob']}))
            self.assertEqual(self.page.post('refresh', {})[1]['recent'], True)
            self.assertEqual(self.calls, ['alice'])
            self.stamp(16)
            self.assertEqual(self.page.request('/api/settings/refresh', {}, key=False)[0], 401)
            self.assertEqual(self.page.request('/api/settings/refresh', {}, origin='http://evil.example')[0], 403)
            self.assertEqual(self.page.post('refresh', {'name': 'x'})[0], 400)
            self.assertEqual(self.calls, ['alice'])

    def test_a_contact_from_another_machine_does_not_count_as_this_machines_refresh(self):
        self.stamp(16)
        with closing(self.alice.open()) as db, store.transaction(db):
            store.record_peer(db, 'hub')
        with patch.object(client, 'ask', self.ask):
            self.assertNotIn('recent', self.page.post('refresh', {})[1])
        self.assertEqual(self.calls, ['alice'])

    def test_refresh_works_while_a_settings_change_runs(self):
        self.stamp(16)
        with settings_page.WRITES, patch.object(client, 'ask', self.ask):
            self.assertEqual(self.page.post('refresh', {})[0], 200)
            self.assertEqual(self.page.post('accept', {'state': 'off'})[0], 409)

    def test_a_failed_refresh_and_a_machine_in_no_network(self):
        self.stamp(16)
        with patch.object(client, 'ask', side_effect=OSError('no route')):
            self.assertEqual(self.page.post('refresh', {}), (200, {'contacted': [], 'offline': []}))
        for folder in (self.net.member('solo', join=False), self.net.base / 'empty'):
            page = Page(self, folder)
            with patch.object(client, 'ask', self.ask):
                self.assertEqual(page.post('refresh', {}), (200, {}))
        self.assertEqual(self.calls, [])


class ScriptTests(unittest.TestCase):
    def setUp(self):
        self.script = (ROOT / 'peernode/web/status.js').read_text(encoding='utf-8')
        self.html = (ROOT / 'peernode/web/status.html').read_text(encoding='utf-8')

    def test_names_are_text_and_nothing_is_polled(self):
        for word in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write', 'setTimeout', 'setInterval',
                     'requestAnimationFrame', 'EventSource', 'WebSocket'):
            self.assertNotIn(word, self.script)

    def test_only_a_press_with_the_key_asks_the_other_machines(self):
        self.assertIn('const note = key && event ? await ask(headers) : "";', self.script)
        self.assertIn('$("net-refresh").addEventListener("click", load);', self.script)
        self.assertEqual(self.script.count('/api/settings/refresh'), 1)
        for call in re.findall(r'\bload\([^)]*\)', self.script):
            self.assertIn(call, ('load()', 'load(event)'))

    def test_one_block_a_name_without_revoked_machines(self):
        self.assertIn('if (member.state === "revoked" || seen.has(member.name)) continue;', self.script)
        self.assertIn('if (!HOSTED) return;', self.script)

    def test_the_page_says_no_more_than_it_knows(self):
        text = self.script + self.html
        for words in ('" when last heard, "', 'No news in the last 15 minutes.', 'No agent or workflow reported.',
                      'Checked now.', 'Checked a moment ago.', 'this is what was last heard.',
                      'Open this page from the chat page to see names.', 'What each machine says it is doing'):
            self.assertIn(words, text)
        for words in ('Finished', 'Succeeded', 'Ended', 'Failed'):
            self.assertNotIn(words, text)


class ConnectorTests(unittest.TestCase):
    def test_every_client_line_names_a_data_folder_that_is_not_the_default(self):
        folder = Path('elsewhere').resolve()
        lines = connector.mcp_lines(folder, 'python3')
        spec = json.loads(re.search(r"--scope user peer-node '(.*)'\n", lines)[1])
        self.assertEqual(spec['args'][-3:], ['--folder', str(folder), 'mcp'])
        self.assertEqual(json.loads(re.search(r'\nargs = (.*)\n', lines)[1]), spec['args'])
        self.assertIn('--folder "%s" mcp\n' % folder, lines)
        for default in (None, identity.default_folder()):
            self.assertNotIn('--folder', connector.mcp_lines(default))
        self.assertIn(str(folder), '\n'.join(settings_page._connector(folder)))

    def test_the_hooks_in_the_readme_are_the_ones_this_version_reads(self):
        text = (ROOT / 'docs/README.md').read_text(encoding='utf-8')
        block = json.loads(re.search(r'```json\n(\{\s*"hooks".*?)```', text, re.S)[1])['hooks']
        self.assertEqual(set(block), {'SubagentStart', 'SubagentStop', 'Stop'})
        for event, groups in block.items():
            hook, = groups[0]['hooks']
            wanted = {'event': '${hook_event_name}', 'id': '${agent_id}', 'name': '${agent_type}'}
            if event == 'Stop':
                wanted['tasks'] = '${background_tasks}'
            self.assertEqual(hook, {'type': 'mcp_tool', 'server': 'peer-node', 'tool': 'report_work', 'timeout': 2,
                                    'input': wanted})


if __name__ == '__main__':
    unittest.main()
