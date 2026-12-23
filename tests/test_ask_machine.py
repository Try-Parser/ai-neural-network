"""ask_machine, peer_status with members' statuses, the readers of the live view, the own run's plain server, and two
members over real TLS that see each other's status and ask each other (sections 13, 19.3)."""
import contextlib
from contextlib import closing
from http.client import HTTPConnection
import io
import json
import os
from pathlib import Path
import threading
import time
import unittest
from unittest.mock import patch

import claude_fixture as fc
import peer_fixture as fixture
from peernode import assistant, chat, client, connector, lock, node as nodes, sessions, status, statuses, store, tools, web
from test_live_view import record, send, wait_for

ROOT = Path(__file__).resolve().parents[1]
ASK = 'mcp__peer-node__ask_machine'


def tool_use(name, target):
    return {'type': 'assistant', 'message': {'content': [
        {'type': 'tool_use', 'id': 'toolu_1', 'name': name, 'input': {'name': target, 'prompt': 'ping'}}]}}


class Base(unittest.TestCase):
    def setUp(self):
        self.net = fixture.Network(self)
        self.hub, self.alice = self.net.member('hub'), self.net.member('alice')
        patcher = patch.object(assistant, 'command', lambda pinned: fc.FAKE_COMMAND)
        patcher.start()
        self.addCleanup(patcher.stop)
        config = nodes.read_config(self.hub.folder)
        config.update(assistant={'kind': 'claude', 'path': 'claude', 'version': '2.1.281'}, accept={'on': True, 'daily': 20})
        nodes.write_config(self.hub.folder, config)
        self.listener = fixture.listen(self, self.hub, fixture.Screenless(), script=ROOT / 'peernode.py')
        with closing(self.hub.open()) as db:
            self.hub.append_own(db, 'address', {'host': '127.0.0.1', 'port': self.listener.port, 'mode': 'public'})
        fixture.deliver(self.hub, self.alice)
        self.server = tools.Tools(self.alice, fixture.Screenless)

    def plan(self, lines, **options):
        environ, record_path, _ = fc.plan(self, lines, **options)
        patcher = patch.dict(os.environ, FAKE_CLAUDE_PLAN=environ['FAKE_CLAUDE_PLAN'])
        patcher.start()
        self.addCleanup(patcher.stop)
        return record_path

    def ask(self, name, prompt='What runs on your machine?'):
        result = self.server.call({'name': 'ask_machine', 'arguments': {'name': name, 'prompt': prompt}})
        text = result['content'][0]['text']
        return (json.loads(text) if not result['isError'] else text), result['isError']


class AskMachineTests(Base):
    def test_one_prompt_reaches_the_named_listening_member_and_its_answer_comes_back(self):
        recorded = self.plan(['fixture:claude-2.1.281-text.jsonl'])
        answer, failed = self.ask('hub')
        self.assertFalse(failed)
        self.assertEqual(answer, {'machine': 'hub', 'status': 'ok', 'untrusted_answer': 'ok'})
        seen = json.loads(recorded.read_text(encoding='utf-8'))
        self.assertEqual(seen['stdin'], 'What runs on your machine?')
        self.assertIn('--no-exchange', seen['argv'][seen['argv'].index('--mcp-config') + 1])   # Host locked down.

    def test_refusals_own_name_no_listening_address_and_over_8000_characters(self):
        self.net.member('bob')
        text, failed = self.ask('alice')
        self.assertTrue(failed and 'this machine' in text)
        text, failed = self.ask('bob')   # Joined, never shared an address.
        self.assertTrue(failed and 'no current listening address' in text)
        with patch.object(client, 'prompt', side_effect=AssertionError('sent')):
            text, failed = self.ask('hub', 'x' * 8001)
            self.assertTrue(failed and 'schema' in text)
            text, failed = self.ask('Hub')
            self.assertTrue(failed and 'schema' in text)
            text, failed = self.ask('hub', '\U0001F600' * 8000)   # 8,000 characters, about 96 KB escaped.
            self.assertTrue(failed and 'over 64 KiB' in text)

    def test_busy_limited_and_off_are_returned_after_one_send_never_another_member(self):
        carol = self.net.member('carol')
        with closing(carol.open()) as db:
            carol.append_own(db, 'address', {'host': '127.0.0.1', 'port': 1, 'mode': 'public'})
        fixture.deliver(carol, self.alice)
        for outcome in ('busy', 'limited', 'off'):
            calls = []
            with patch.object(client, 'prompt', lambda node, name, text, on_text, **kw: calls.append(name) or outcome):
                answer, failed = self.ask('hub')
            self.assertEqual((answer['status'], failed, calls), (outcome, False, ['hub']))
        with lock.try_hold(self.hub.folder / assistant.RUN_LOCK):
            answer, _ = self.ask('hub')   # The host's run lock applies: busy at once, nothing spent.
        self.assertEqual(answer['status'], 'busy')
        with closing(self.hub.open()) as db:
            self.assertEqual(store.served_today(db), {})

    def test_mcp_chat_lists_ask_peers_only_and_the_delegated_init_check_is_unchanged(self):
        line = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}).encode() + b'\n'
        for chat_mode, expected in ((True, ['ask_peers']), (False, ['ask_peers', 'publish_entry', 'peer_status',
                                                                    'ask_machine'])):
            out = io.BytesIO()
            tools.main(self.alice, fixture.Screenless, stdin=io.BytesIO(line), stdout=out, chat=chat_mode)
            self.assertEqual([item['name'] for item in json.loads(out.getvalue())['result']['tools']], expected)
        delegated = assistant.mcp_command(ROOT / 'peernode.py', self.hub.folder, exchange=False)
        self.assertEqual(delegated[-3:], ['mcp', '--chat', '--no-exchange'])
        self.assertEqual(assistant.mcp_command(ROOT / 'peernode.py', self.hub.folder, plain=True)[-1], 'mcp')
        self.assertFalse(assistant.init_ok(fc.init_event(tools=[assistant.TOOL, ASK])))
        self.assertIn('--allowedTools', assistant.argv(['claude'], ['m']))
        self.assertNotIn(ASK, ' '.join(assistant.argv(['claude'], ['m']) + assistant.owner_argv(['claude'], ['m'])))

    def test_the_codex_block_carries_a_200_second_tool_timeout(self):
        lines = connector.mcp_lines(None, '/usr/bin/python3')
        self.assertIn('[mcp_servers.peer-node]', lines)
        self.assertIn('\ntool_timeout_sec = 200\n', lines)


class PeerStatusTests(Base):
    def test_statuses_come_inside_untrusted_peer_data_and_not_in_the_members_list(self):
        rows = [{'folder': 'peer-node', 'client': 'claude-code', 'since': 1}]
        send(self.hub, self.alice, [record(self.hub, busy=True, sessions=rows)])
        with closing(self.alice.open()) as db, store.transaction(db):
            store.record_peer(db, 'hub')   # A fresh exchange: no refresh.
        with patch.object(client, 'ask', side_effect=AssertionError('exchanged')):
            report, failed = self.server.peer_status()
        self.assertFalse(failed)
        self.assertIn('untrusted', report['note'])
        live = report['untrusted_peer_data']
        self.assertEqual([(item['name'], item['busy'], item['sessions']) for item in live], [('hub', True, rows)])
        self.assertTrue(all('live' not in member for member in report['members']))

    def test_one_refresh_when_the_last_exchange_is_old_whatever_a_members_at_says(self):
        send(self.hub, self.alice, [record(self.hub)])   # A fresh member status, but no exchange recorded.
        calls = []
        with patch.object(client, 'ask', lambda node, screen: calls.append(1) or {}):
            self.server.peer_status()
            self.server.peer_status()
            self.assertEqual(len(calls), 1)   # At most one refresh in 2 minutes.
            with closing(self.alice.open()) as db, store.transaction(db):
                db.execute("UPDATE meta SET value=? WHERE key='status_refresh'", (str(time.time() - 121),))
            self.server.peer_status()
            self.assertEqual(len(calls), 2)
            with closing(self.alice.open()) as db, store.transaction(db):
                store.record_peer(db, 'hub')
                db.execute("UPDATE meta SET value=? WHERE key='status_refresh'", (str(time.time() - 121),))
            self.server.peer_status()
            self.assertEqual(len(calls), 2)   # The last exchange is fresh.

    def test_two_processes_that_both_find_the_refresh_due_refresh_once(self):
        send(self.hub, self.alice, [record(self.hub)])
        calls, real = [], store.transaction

        @contextlib.contextmanager
        def raced(db):   # Another process refreshed between this one's check and its write.
            if not calls:
                calls.append('other')
                with real(db):
                    db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('status_refresh', ?)",
                               (str(time.time()),))
            with real(db):
                yield db

        with patch.object(store, 'transaction', raced), \
                patch.object(client, 'ask', lambda node, screen: calls.append('ask') or {}):
            self.server.peer_status()
        self.assertEqual(calls, ['other'])

    def test_the_status_page_shows_busy_session_count_and_age_only(self):
        rows = [{'folder': 'hidden-folder-name', 'client': 'hidden-client-name', 'since': 1}]
        send(self.hub, self.alice, [record(self.hub, busy=True, sessions=rows)])
        page = web.Server(self.alice.folder, 0)
        threading.Thread(target=page.serve_forever, daemon=True).start()
        self.addCleanup(page.server_close)
        self.addCleanup(page.shutdown)
        connection = HTTPConnection('127.0.0.1', page.port, timeout=5)
        connection.request('GET', '/api/status', headers={'Host': '127.0.0.1:%d' % page.port})
        body = connection.getresponse().read().decode()
        connection.close()
        self.assertNotIn('hidden-folder-name', body)
        self.assertNotIn('hidden-client-name', body)
        member = next(item for item in json.loads(body)['members'] if item['name'] == 'hub')
        self.assertEqual(set(member['live']), {'busy', 'sessionCount', 'age'})
        self.assertEqual((member['live']['busy'], member['live']['sessionCount']), (True, 1))
        text = status.as_text(status.report(self.alice.folder, live='detail'))
        self.assertIn('busy, 1 session', text)
        self.assertIn('session hidden-folder-name (hidden-client-name)', text)   # The terminal shows them.


class OwnRunTests(Base):
    def test_the_own_run_loads_the_plain_server_and_reports_each_ask_machine_call(self):
        config = nodes.read_config(self.alice.folder)
        config['assistant'] = {'kind': 'claude', 'path': 'claude', 'version': '2.1.281'}
        nodes.write_config(self.alice.folder, config)
        recorded = self.plan([fc.init_event(), tool_use(ASK, 'hub'), tool_use(ASK, 'Not A Name'),
                              tool_use('mcp__peer-node__ask_peers', 'x'), fc.text('asked'), fc.result('asked')])
        page = chat.Server(self.alice.folder, 0, ROOT / 'peernode.py')
        threading.Thread(target=page.serve_forever, daemon=True).start()
        self.addCleanup(page.server_close)
        self.addCleanup(page.shutdown)
        connection = HTTPConnection('127.0.0.1', page.port, timeout=60)
        connection.request('POST', '/api/send', body=json.dumps({'text': 'Ask the hub.'}), headers={
            'Host': '127.0.0.1:%d' % page.port, chat.KEY_HEADER: page.key, 'Content-Type': 'application/json',
            'Origin': 'http://127.0.0.1:%d' % page.port})
        lines = [json.loads(line) for line in connection.getresponse().read().splitlines()]
        connection.close()
        self.assertEqual([item['name'] for item in lines if item['t'] == 'asked'], ['hub', '-'])
        argv = json.loads(recorded.read_text(encoding='utf-8'))['argv']
        server = json.loads(argv[argv.index('--mcp-config') + 1])['mcpServers']['peer-node']
        self.assertEqual(server['args'][-1], 'mcp')   # The plain server, not mcp --chat.
        self.assertEqual(argv[argv.index('--allowedTools') + 1], assistant.OWN_ALLOWED)
        self.assertNotIn('ask_machine', ' '.join(argv))


class TwoMembersTests(Base):
    """Real TLS between two data folders: each sees the other's status (busy, sessions) in peer_status, and
    ask_machine from one returns the other's answer (fake CLI on the host)."""

    def test_two_members_see_each_others_status_and_ask_each_other(self):
        fixture.seeds(self.alice, self.listener)
        work = self.net.base / 'work'
        (work / 'alice-project').mkdir(parents=True)
        (work / 'hub-project').mkdir()
        for member, folder, name in ((self.alice, 'alice-project', 'claude-code'), (self.hub, 'hub-project', 'codex')):
            registration = sessions.Registration(member.folder, work / folder, name)
            self.addCleanup(registration.close)
        with lock.try_hold(self.hub.folder / assistant.RUN_LOCK) as taken:   # The hub is answering something.
            self.assertTrue(taken)
            self.assertEqual(client.ask(self.alice, fixture.Screenless())['contacted'], ['hub'])
        wait_for(lambda: self.seen(self.hub, 'alice'))
        hub_seen = self.seen(self.alice, 'hub')
        self.assertEqual((hub_seen['busy'], [(row['folder'], row['client']) for row in hub_seen['sessions']]),
                         (True, [('hub-project', 'codex')]))
        alice_seen = self.seen(self.hub, 'alice')
        self.assertEqual((alice_seen['busy'], [(row['folder'], row['client']) for row in alice_seen['sessions']]),
                         (False, [('alice-project', 'claude-code')]))
        self.plan(['fixture:claude-2.1.281-text.jsonl'])
        answer, failed = self.ask('hub', 'Say ok.')
        self.assertEqual((answer, failed), ({'machine': 'hub', 'status': 'ok', 'untrusted_answer': 'ok'}, False))

    def seen(self, member, other):
        report, _ = tools.Tools(member, fixture.Screenless).peer_status()
        return next((item for item in report.get('untrusted_peer_data', []) if item['name'] == other), None)


if __name__ == '__main__':
    unittest.main()
