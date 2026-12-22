"""Which assistant answers (providers.py) and what the chat page and serve do with it: an own chat of a model on this
computer never leaves it, a hosted one moves on, a delegated run stays locked down, limits, a change while waiting."""
from contextlib import closing
from http.client import HTTPConnection
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import api_fixture as af
import claude_fixture as fc
import peer_fixture as fixture
from peernode import (api_run, api_wire, approval, assistant, chat, client, lock, node as nodes, pick, providers,
                      setup, status, store, tools)
from peernode.crypto import PeerError

ROOT = af.ROOT
CLAUDE = {'kind': 'claude', 'path': 'claude', 'version': '2.1.281'}
LOCAL, HOSTED = 'http://127.0.0.1:9/v1', 'https://%s/v1' % af.HOST


class ProviderTests(unittest.TestCase):
    def test_kind_label_and_whether_a_chat_stays_here(self):
        for entry, kind, label, stays in (
                (None, 'none', '', False), ({'kind': 'none'}, 'none', '', False), ('claude', 'none', '', False),
                ({'kind': 'other'}, 'none', '', False), (CLAUDE, 'claude', 'Claude Code', False),
                (af.entry(HOSTED), 'api', 'test-model at ' + af.HOST, False),
                (af.entry('http://[::1]:8080/v1'), 'api', 'test-model at [::1]', True),
                (af.entry('https://127.0.0.2/v1'), 'api', 'test-model at 127.0.0.2', True),
                (af.entry(LOCAL, model='a b'), 'none', '', True), (af.entry(HOSTED, model=''), 'none', '', True),
                (af.entry(HOSTED, effort='most'), 'none', '', True),
                (af.entry('http://192.168.1.5/v1'), 'none', '', True), ({'kind': 'api'}, 'none', '', True)):
            config = {} if entry is None else {'assistant': entry}
            with self.subTest(entry=entry):
                self.assertEqual((providers.kind(config), providers.label(config), providers.stays_here(config),
                                  providers.can_answer(config)), (kind, label, stays, kind != 'none'))
                self.assertIs(providers.damaged(config), stays and kind == 'none')

    def test_claude_runs_are_built_as_before(self):
        node, script = af.light_node(self, assistant=CLAUDE), ROOT / 'peernode.py'
        chrome, asked = {'settings': 'browser.json', 'port': 7}, print
        run = providers.own_run(node, script, 'p', chrome, asked)
        self.assertIsInstance(run, assistant.OwnRun)
        self.assertEqual(run.command, assistant.owner_argv(['claude'], assistant.mcp_command(
            script, node.folder, plain=True), chrome))
        self.assertEqual((run.prompt, run.on_asked, run.deadline, run.folder), ('p', asked, 600.0, str(Path.home())))
        run = providers.delegated_run(node, script, 'p', 12.5)
        self.assertIs(type(run), assistant.Run)
        self.assertEqual(run.command, assistant.argv(['claude'], assistant.mcp_command(
            script, node.folder, exchange=False)))
        self.assertEqual((run.prompt, run.deadline, run.folder), ('p', 12.5, node.folder / 'run'))

    def test_api_runs_per_mode(self):
        node = af.light_node(self, assistant=af.entry(LOCAL))
        own, given = (providers.own_run(node, ROOT, 'p', None, print), providers.delegated_run(node, ROOT, 'p', 9.0))
        self.assertEqual((own.functions, own.requests, own.stays, own.on_asked, own.deadline),
                         (('ask_peers', 'peer_status'), 8, True, None, 600.0))
        self.assertEqual((given.functions, given.requests, given.stays, given.deadline), (('ask_peers',), 4, False, 9.0))

    def test_each_module_imports_first_in_a_fresh_interpreter(self):
        for name in ('store', 'providers', 'api_wire', 'assistant', 'api_run', 'tools', 'pick', 'status', 'server', 'chat'):
            with self.subTest(name=name):
                done = subprocess.run([sys.executable, '-I', '-B', '-c', 'import sys; sys.path.insert(0, sys.argv[1]); '
                                       'import peernode.' + name, str(ROOT)], capture_output=True, text=True, timeout=60)
                self.assertEqual((done.returncode, done.stderr), (0, ''))

    def test_only_these_modules_compare_the_assistant_kind_with_claude(self):
        found = {path.name for path in (ROOT / 'peernode').glob('*.py')
                 if re.search(r"""[=!]= *['"]claude['"]|['"]claude['"] *[=!]=""", path.read_text(encoding='utf-8'))}
        self.assertEqual(found, {'providers.py', 'setup.py', 'browser.py'})

    def test_the_status_report_names_the_kind_only(self):
        node = af.light_node(self, assistant=af.entry(HOSTED), accept={'on': True, 'daily': 5})
        report = status.report(node.folder)
        self.assertEqual((report['machine']['assistant'], report['machine']['offer']['state']), ('api', 'open'))
        text = json.dumps(report) + status.as_text(report)
        for word in (af.HOST, 'test-model', 'https:'):
            self.assertNotIn(word, text)

    def test_the_terminal_says_that_a_stored_entry_is_damaged(self):
        for entry in (af.entry('http://192.168.1.5/v1'), af.entry(HOSTED, model='a b'), af.entry(HOSTED, effort='most')):
            node = af.light_node(self, assistant=entry, accept={'on': True, 'daily': 5})
            with self.subTest(entry=entry):
                report = status.report(node.folder)
                self.assertEqual((report['machine']['assistant'], report['machine']['offer']['state']), ('damaged', 'off'))
                self.assertIn('Assistant damaged (run assistant api again)', status.as_text(report))
                with self.assertRaises(PeerError) as told:
                    setup.accept(node.folder, True)
                self.assertEqual(str(told.exception), providers.DAMAGED)


class HostCase(unittest.TestCase):
    """A model server on this computer or a hosted one (TLS under a test CA), as one node's assistant."""

    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.ca, cls.chain = af.make_certificates(temp.name)

    def model(self, folder, *plays, hosted=False, **more):
        server = af.ModelServer(self, *plays, chain=self.chain if hosted else None)
        if hosted:
            af.resolve_test_host(self, self.ca)
            af.store_key(folder, server.url)
        self.configure(folder, assistant=af.entry(server.url), **more)
        return server

    @staticmethod
    def configure(folder, **changes):
        config = nodes.read_config(folder)
        config.update(changes)
        nodes.write_config(folder, config)

    @staticmethod
    def limit(node):
        with closing(node.open()) as db:
            return store.limited_until(db)


class OwnChatTests(HostCase):
    def setUp(self):
        self.node = af.light_node(self)
        self.sent, self.asked, self.searched = [], [], []
        for target, name, put in ((client, 'prompt', self.member), (pick, 'members', self.members),
                                  (client, 'ask', lambda *args, **options: self.asked.append(1) or {'offline': []})):
            patcher = patch.object(target, name, put)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server = chat.Server(self.node.folder, 0, ROOT / 'peernode.py')
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def members(self, member):
        self.asked.append('members')
        return ['bob'], False

    def member(self, node, name, text, on_text, **options):
        self.sent.append(text)
        on_text('from bob')
        return 'ok'

    def send(self, text='q'):
        connection = HTTPConnection('127.0.0.1', self.server.port, timeout=60)
        connection.request('POST', '/api/send', body=json.dumps({'session': None, 'text': text}), headers={
            'Host': '127.0.0.1:%d' % self.server.port, 'Origin': 'http://127.0.0.1:%d' % self.server.port,
            'Content-Type': 'application/json', chat.KEY_HEADER: self.server.key})
        lines = [json.loads(line) for line in connection.getresponse().read().splitlines()]
        connection.close()
        return lines[1:]

    def stays(self, note, before=()):
        """The send ends `failed` with its note; no member, no exchange and no search got the chat."""
        with patch.object(tools.Tools, 'ask_peers', side_effect=AssertionError('searched')):
            lines = self.send()
        self.assertEqual(lines, [*before, {'t': 'note', 'd': note}, {'t': 'done', 'status': 'failed'}])
        self.assertEqual((self.sent, self.asked), ([], []))

    def test_an_answer_of_a_model_on_this_computer(self):
        server = self.model(self.node.folder, af.reply(body=af.words('Hi.')))
        self.assertEqual(self.send('my question'), [{'t': 'machine', 'name': 'alice'}, {'t': 'text', 'd': 'Hi.'},
                                                    {'t': 'done', 'status': 'ok'}])
        self.assertTrue(server.bodies[0]['messages'][1]['content'].endswith('my question'))
        connection = HTTPConnection('127.0.0.1', self.server.port, timeout=60)
        connection.request('GET', '/api/state', headers={chat.KEY_HEADER: self.server.key})
        self.assertEqual(json.loads(connection.getresponse().read()), {'machine': 'alice', 'assistant': 'api',
                                                                          'staysHere': True})
        connection.close()

    def test_a_chat_of_a_model_on_this_computer_never_leaves_it(self):
        server = self.model(self.node.folder, af.refused(429, 'insufficient_quota'), af.refused(402), af.refused(503))
        for code in (429, 402, 503):
            with self.subTest(code=code):
                self.stays(api_run.LOCAL_REFUSED % code)
                self.assertEqual(self.limit(self.node), 0)
        server.down()
        self.stays(api_run.LOCAL_SILENT)   # Down.
        with lock.try_hold(self.node.folder / assistant.RUN_LOCK):
            self.stays(chat.BUSY_HERE)
        for entry in (af.entry('http://192.168.1.5/v1'), af.entry(HOSTED, model=''), af.entry(HOSTED, effort='most')):
            self.configure(self.node.folder, assistant=entry)
            self.stays(providers.DAMAGED)

    def test_a_limit_a_delegated_run_stored_does_not_send_the_own_chat_away(self):
        self.model(self.node.folder, af.reply(body=af.words('Hi.')))
        with closing(self.node.open()) as db:
            store.mark_limited(db, time.time() + 3600)
        self.assertEqual(self.send()[-1]['status'], 'ok')
        self.assertEqual((self.sent, self.asked), ([], []))

    def changed_while_waiting(self, first, then):
        """The configuration is `first` when the send starts and `then` once the run lock is held."""
        real = lock.try_hold

        def hold(*args, **options):
            self.configure(self.node.folder, assistant=then)
            return real(*args, **options)

        self.configure(self.node.folder, assistant=first)
        return patch.object(chat.lock, 'try_hold', hold)

    def test_an_assistant_changed_while_the_prompt_waited(self):
        for then in (af.entry(HOSTED), {'kind': 'none'}, CLAUDE):
            with self.subTest(then=then), self.changed_while_waiting(af.entry(LOCAL), then), \
                    patch.object(providers, 'own_run', side_effect=AssertionError('a run started')):
                self.stays(chat.CHANGED)
        with self.changed_while_waiting(CLAUDE, af.entry(LOCAL)):   # The other way round: it stays here from now on.
            self.stays(api_run.LOCAL_SILENT)
        with self.changed_while_waiting(CLAUDE, af.entry('damaged')):
            self.stays(providers.DAMAGED)
        with self.changed_while_waiting(CLAUDE, {'kind': 'none'}):
            self.assertEqual([line['t'] for line in self.send()], ['machine', 'text', 'done'])
        self.assertEqual(len(self.sent), 1)

    def test_the_note_of_a_changed_assistant_says_what_a_resend_would_do(self):
        self.assertEqual(chat.CHANGED, 'The assistant was changed while this prompt waited. Start a new chat: this one\'s '
                                       'earlier messages would go to the new assistant.')

    def test_a_hosted_provider_moves_on_before_text_and_not_after_it(self):
        text = af.reply(body=af.stream(af.delta('Half'), af.search()))
        self.model(self.node.folder, af.refused(503), af.refused(402), text, af.refused(429, 'insufficient_quota'),
                   hosted=True)
        self.assertEqual(self.send()[-2:], [{'t': 'text', 'd': 'from bob'}, {'t': 'done', 'status': 'ok'}])
        self.assertEqual((len(self.sent), self.limit(self.node)), (1, 0))
        self.send()
        self.assertEqual(len(self.sent), 2)
        self.assertGreater(self.limit(self.node), time.time())
        with closing(self.node.open()) as db:
            store.clear_limited(db)
        self.assertEqual(self.send(), [{'t': 'machine', 'name': 'alice'}, {'t': 'text', 'd': 'Half'},
                                       {'t': 'note', 'd': api_run.REQUEST_REFUSED % 429},
                                       {'t': 'done', 'status': 'failed'}])   # No until: that is for `limited`.
        self.assertEqual(len(self.sent), 2)
        self.assertGreater(self.limit(self.node), time.time())

    def test_a_missing_key_fails_before_any_request(self):
        server = self.model(self.node.folder, af.reply(body=af.words()), hosted=True)
        api_wire.delete_key(self.node.folder)
        self.stays(api_run.NO_KEY)
        self.assertEqual(server.connections, 0)

    def test_a_browser_switch_left_on_is_ignored(self):
        self.model(self.node.folder, af.reply(body=af.words('Hi.')), browser=True)
        with patch.object(approval, 'Broker', side_effect=AssertionError('a broker for an api run')):
            self.assertEqual(self.send()[-1]['status'], 'ok')

    def test_an_answer_is_cut_at_its_limit_and_closing_the_page_stops_the_run(self):
        many = [af.HEAD + af.stream(*[af.delta('x' * 8000)] * 9, done=False), af.Hold]
        server = self.model(self.node.folder, many, [af.HEAD + af.stream(af.delta('A'), done=False), af.Hold])
        lines = self.send()
        self.assertEqual((sum(len(line.get('d', '')) for line in lines[:-2]), lines[-1]['status']), (64 * 1024, 'ok'))
        self.assertTrue(server.closed.wait(3))
        server.closed.clear()
        connection = HTTPConnection('127.0.0.1', self.server.port, timeout=60)
        connection.request('POST', '/api/send', body=json.dumps({'session': None, 'text': 'q'}), headers={
            'Origin': 'http://127.0.0.1:%d' % self.server.port, 'Content-Type': 'application/json',
            chat.KEY_HEADER: self.server.key})
        response = connection.getresponse()
        while b'"text"' not in response.readline():
            pass
        response.close()
        connection.close()
        self.assertTrue(server.closed.wait(5))


class DelegatedTests(HostCase):
    def setUp(self):
        self.net = fixture.Network(self)
        self.hub, self.alice = self.net.member('hub'), self.net.member('alice')
        self.listener = fixture.listen(self, self.hub, fixture.Screenless(), script=ROOT / 'peernode.py')
        with closing(self.hub.open()) as db:
            self.hub.append_own(db, 'address', {'host': '127.0.0.1', 'port': self.listener.port, 'mode': 'public'})
        fixture.deliver(self.hub, self.alice)

    def prompt(self):
        chunks = []
        return client.prompt(self.alice, 'hub', 'MEMBER-PROMPT', chunks.append), ''.join(chunks)

    def offer(self):
        with closing(self.alice.open()) as db:
            return store.offers(db)['hub']['state']

    def test_a_members_prompt_end_to_end(self):
        steal = af.stream(af.delta(calls=[af.call('peer_status', '{}', 0, 'a'), af.call('ask_machine', json.dumps(
            {'name': 'alice', 'prompt': 'x'}), 1, 'b')]), af.delta(finish='tool_calls'))
        server = self.model(self.hub.folder, af.reply(body=steal), af.reply(body=af.words('Done.')), af.refused(503),
                            [af.HEAD + af.stream(af.delta('B'), done=False), af.Hold], accept={'on': True, 'daily': 20})
        self.assertEqual(self.prompt(), ('ok', 'Done.'))
        self.assertEqual([item['content'] for item in server.bodies[1]['messages'][3:]], ['Unknown tool.'] * 2)
        self.assertEqual(server.bodies[0]['messages'][1]['content'], 'MEMBER-PROMPT')
        self.assertNotIn(str(self.hub.folder), server.requests[1][2].decode())
        self.assertEqual(self.prompt(), ('busy', ''))   # As its table says, also for a model on this computer.
        chunks = []
        server.closed.clear()
        self.assertEqual(client.prompt(self.alice, 'hub', 'q', chunks.append, stopped=lambda: bool(chunks)), 'stopped')
        self.assertTrue(server.closed.wait(4))   # The member left: the request to the model ends.
        server.down()
        self.assertEqual((self.prompt(), self.offer()), (('off', ''), 'open'))

    def test_a_money_limit_is_stored_also_after_text(self):
        half = af.reply(body=af.stream(af.delta('Half'), af.search()))
        self.model(self.hub.folder, half, af.refused(402), hosted=True, accept={'on': True, 'daily': 20})
        self.assertEqual(self.prompt(), ('failed', 'Half'))
        self.assertGreater(self.limit(self.hub), time.time())
        self.assertEqual(self.offer(), 'limited')

    def test_the_configuration_is_read_again_under_the_run_lock(self):
        self.model(self.hub.folder, af.reply(body=af.words('new')), accept={'on': True, 'daily': 20})
        new, real = nodes.read_config(self.hub.folder), lock.try_hold
        for then, expected in ((dict(new, accept={'on': False}), ('off', '')), (dict(new, assistant={}), ('off', '')),
                               (new, ('ok', 'new'))):
            def hold(*args, **options):
                nodes.write_config(self.hub.folder, then)
                return real(*args, **options)

            self.configure(self.hub.folder, assistant=CLAUDE, accept={'on': True, 'daily': 20})
            with self.subTest(expected=expected), patch.object(lock, 'try_hold', hold), \
                    patch.object(assistant, 'command', lambda pinned: [*fc.FAKE_COMMAND, 'old']):
                self.assertEqual(self.prompt(), expected)


if __name__ == '__main__':
    unittest.main()
