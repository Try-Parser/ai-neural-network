"""Delegated prompts and offers: refusals at once, one prompt slot, Stop, deadline, no text kept, accept switch."""
from contextlib import closing, redirect_stdout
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
from peernode import assistant, client, exchange, lock, mcp_stdio, node as nodes, status, store, tools

ROOT = Path(__file__).resolve().parents[1]
SECRET = 'PROMPT-TEXT-THAT-MUST-NOT-BE-KEPT'


class PromptTests(unittest.TestCase):
    def setUp(self):
        self.net = fixture.Network(self)
        self.hub, self.alice = self.net.member('hub'), self.net.member('alice')
        patcher = patch.object(assistant, 'command', lambda pinned: fc.FAKE_COMMAND)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.switch(on=True)

    def switch(self, on=True, daily=20, kind='claude'):
        config = nodes.read_config(self.hub.folder)
        config.update(assistant={'kind': kind, 'path': 'claude', 'version': '2.1.281'},
                      accept={'on': on, 'daily': daily})
        nodes.write_config(self.hub.folder, config)

    def start(self, **options):
        self.listener = fixture.listen(self, self.hub, fixture.Screenless(), script=ROOT / 'peernode.py', **options)
        with closing(self.hub.open()) as db:
            self.hub.append_own(db, 'address', {'host': '127.0.0.1', 'port': self.listener.port, 'mode': 'public'})
        fixture.deliver(self.hub, self.alice)

    def plan(self, lines, **options):
        environ, record, _ = fc.plan(self, lines, **options)
        patcher = patch.dict(os.environ, FAKE_CLAUDE_PLAN=environ['FAKE_CLAUDE_PLAN'])
        patcher.start()
        self.addCleanup(patcher.stop)
        return record

    def prompt(self, text=SECRET, stopped=lambda: False):
        chunks = []
        status = client.prompt(self.alice, 'hub', text, chunks.append, stopped=stopped)
        return status, chunks

    def test_answer_streams_in_order_and_the_host_offer_is_recorded(self):
        record = self.plan([fc.init_event(), fc.text('Use '), fc.text('small steps.'), fc.result('Use small steps.')])
        self.start()
        with patch.object(assistant, 'OwnRun', side_effect=AssertionError('a delegated prompt got the open run')):
            self.assertEqual(self.prompt(), ('ok', ['Use ', 'small steps.']))
        seen = json.loads(record.read_text(encoding='utf-8'))
        self.assertEqual(seen['stdin'], SECRET)
        self.assertEqual(seen['argv'][seen['argv'].index('--mcp-config') + 1].count('--no-exchange'), 1)
        self.assertEqual(seen['argv'], assistant.argv(
            [], assistant.mcp_command(ROOT / 'peernode.py', self.hub.folder, exchange=False)))   # The locked list.
        self.assertEqual((seen['env']['CLAUDE_CODE_DISABLE_CLAUDE_MDS'], seen['env']['ENABLE_CLAUDEAI_MCP_SERVERS']),
                         ('1', 'false'))
        self.assertTrue(seen['cwd'].endswith(assistant.RUN_FOLDER))
        with closing(self.alice.open()) as db:
            self.assertEqual(store.offers(db)['hub']['state'], 'open')
        with closing(self.hub.open()) as db:
            self.assertEqual(store.served_today(db), {'alice': 1})
        machine = status.report(self.hub.folder)['machine']
        self.assertEqual((machine['assistant'], machine['accept'], machine['dailyCap'], machine['offer']['state'],
                          machine['servedToday'], machine['servedByMember']),
                         ('claude', True, 20, 'open', 1, {'alice': 1}))
        self.assertIn('served today: 1', status.as_text(status.report(self.hub.folder)))
        self.assertNotIn(SECRET, json.dumps(status.report(self.hub.folder)))

    def test_off_limited_over_cap_and_busy_answer_at_once_without_a_run(self):
        record = self.plan([fc.init_event(), fc.result('x')])
        self.start()
        self.switch(on=False)
        self.assertEqual(self.prompt(), ('off', []))
        self.switch(on=True, kind='none')
        self.assertEqual(self.prompt(), ('off', []))
        self.switch(on=True)
        with closing(self.hub.open()) as db:
            store.mark_limited(db, time.time() + 3600)
        self.assertEqual(self.prompt(), ('limited', []))
        with closing(self.hub.open()) as db:
            store.mark_limited(db, 0)
            store.count_prompt(db, 'bob')
        self.switch(on=True, daily=1)
        self.assertEqual(self.prompt(), ('limited', []))
        with closing(self.alice.open()) as db:
            self.assertEqual(store.offers(db)['hub']['state'], 'limited')
        self.switch(on=True, daily=20)
        with lock.try_hold(self.hub.folder / assistant.RUN_LOCK) as held:
            self.assertTrue(held)
            self.assertEqual(self.prompt(), ('busy', []))
        self.assertTrue(self.listener.prompt_slot.acquire(blocking=False))   # Another prompt holds the one slot.
        try:
            self.assertEqual(self.prompt(), ('busy', []))
        finally:
            self.listener.prompt_slot.release()
        self.assertFalse(record.exists())

    def test_one_prompt_slot_a_second_is_busy_and_exchanges_keep_working(self):
        record = self.plan([fc.init_event(), fc.text('working')], hold=60)
        self.start()
        first, done = {}, threading.Event()

        def run():
            first['result'] = self.prompt(stopped=done.is_set)

        thread = threading.Thread(target=run)
        thread.start()
        for _ in range(100):
            if record.exists():
                break
            time.sleep(0.1)
        self.assertTrue(record.exists())
        self.assertEqual(self.prompt(), ('busy', []))
        bob = self.net.member('bob')
        fixture.seeds(bob, self.listener)
        self.assertEqual(client.ask(bob, fixture.Screenless())['contacted'], ['hub'])
        started = time.monotonic()
        done.set()   # The page's Stop closes the connection: the host stops its run and frees the slot.
        thread.join(30)
        self.assertEqual(first['result'][0], 'stopped')
        while not self.listener.prompt_slot.acquire(blocking=False):
            self.assertLess(time.monotonic() - started, 20, 'the host kept running after the caller closed')
            time.sleep(0.2)
        self.listener.prompt_slot.release()

    def test_the_host_deadline_ends_the_run(self):
        self.plan([fc.init_event(), fc.text('slow')], hold=60)
        self.start(prompt_deadline=3)
        started = time.monotonic()
        self.assertEqual(self.prompt(), ('failed', ['slow']))
        self.assertLess(time.monotonic() - started, 30)

    def test_the_host_keeps_no_prompt_text_only_counts(self):
        self.plan([fc.init_event(), fc.text(SECRET), fc.result(SECRET)])
        self.start()
        self.assertEqual(self.prompt()[0], 'ok')
        with closing(self.hub.open()) as db:
            columns = [row[1] for row in db.execute('PRAGMA table_info(prompt_usage)')]
            self.assertEqual(columns, ['day', 'member', 'served'])
        self.assertNotIn(SECRET.encode(), (self.hub.folder / 'peer.sqlite3').read_bytes())
        for path in self.hub.folder.rglob('*'):
            if path.is_file():
                self.assertNotIn(SECRET.encode(), path.read_bytes(), path.name)

    def test_offers_only_from_the_direct_peer_clamped_and_stale_after_15_minutes(self):
        self.switch(on=True)
        self.start()
        fixture.seeds(self.alice, self.listener)
        self.assertEqual(client.ask(self.alice, fixture.Screenless())['contacted'], ['hub'])
        with closing(self.alice.open()) as db:
            self.assertEqual(store.offers(db)['hub']['state'], 'open')
            self.assertEqual(store.offers(db, time.time() + 15 * 60 + 5)['hub']['state'], 'unknown')
            now = time.time()
            store.record_offer(db, 'hub', {'state': 'limited', 'until': int(now) + 30 * 86400}, now)
            self.assertEqual(store.offers(db, now)['hub']['until'], int(now) + 8 * 86400)
        with closing(self.hub.open()) as db:
            self.assertEqual(store.offers(db)['alice']['state'], 'off')   # The caller's own offer, from its request.
        line = {'have': {}, 'entries': [], 'certs': {}, 'offer': {'state': 'open', 'until': 0, 'member': 'bob'}}
        self.assertIsNone(exchange.parse_message(json.dumps(line).encode(), request=False))
        del line['offer']['member']
        line['offer']['until'] = True   # A JSON true is not a number of seconds.
        self.assertIsNone(exchange.parse_message(json.dumps(line).encode(), request=False))
        too_long = {'v': 1, 'to': 'hub', 'kind': 'prompt', 'text': 'x' * (64 * 1024)}
        self.assertIsNone(exchange.parse_message(json.dumps(too_long).encode(), request=True))

    def test_mcp_chat_lists_only_ask_peers_and_no_exchange_searches_the_cache(self):
        def listed(**modes):
            out = io.BytesIO()
            line = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}).encode() + b'\n'
            tools.main(self.alice, fixture.Screenless, stdin=io.BytesIO(line), stdout=out, **modes)
            return [tool['name'] for tool in json.loads(out.getvalue())['result']['tools']]

        self.assertEqual(listed(chat=True), ['ask_peers'])
        self.assertEqual(listed(), ['ask_peers', 'publish_entry', 'peer_status', 'ask_machine'])
        quiet = tools.Tools(self.alice, fixture.Screenless, chat=True, exchange=False)
        with patch.object(client, 'ask', side_effect=AssertionError('exchanged')):
            self.assertIn('untrusted_peer_data', quiet.ask_peers('anything')[0])
        with self.assertRaises(mcp_stdio.RequestError):
            quiet.call({'name': 'publish_entry', 'arguments': {'topic': 'a', 'text': 'b'}})

    def test_accept_switch_refusals_and_warnings(self):
        cli, folder = fixture.cli(), str(self.alice.folder)
        config = nodes.read_config(folder)
        config['assistant'] = {'kind': 'none'}
        nodes.write_config(folder, config)
        with redirect_stdout(io.StringIO()), patch('sys.stderr', io.StringIO()) as errors:
            self.assertEqual(cli.main(['--folder', folder, 'accept', 'on']), 2)
        self.assertIn('assistant claude', errors.getvalue())
        config['assistant'] = {'kind': 'claude', 'path': 'claude', 'version': '2.1.281'}
        nodes.write_config(folder, config)
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(['--folder', folder, 'accept', 'on', '--daily', '5']), 0)
        text = out.getvalue()
        self.assertIn('only a listening machine', text)
        self.assertIn('paid usage credits', text)
        self.assertIn('e-mail address, its user name and its home folder path', text)
        self.assertEqual(nodes.read_config(folder)['accept'], {'on': True, 'daily': 5})
        with redirect_stdout(io.StringIO()), patch('sys.stderr', io.StringIO()):
            self.assertEqual(cli.main(['--folder', folder, 'accept', 'on', '--daily', '501']), 2)


if __name__ == '__main__':
    unittest.main()
