"""Section 21 units: the switch and the own run's flags, the pinned table, the approve tool and the broker."""
import io
import json
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import peer_fixture as fixture
from peernode import approval, assistant, browser, node as nodes, settings_page, steps, tools
from peernode.crypto import PeerError

ROOT = Path(__file__).resolve().parents[1]
P = steps.PREFIX
CHAT_PORT = 41234
PORTS = steps.DEFAULT_PORTS | {CHAT_PORT}
ALL_22 = ('browser_batch computer file_upload find form_input get_page_text gif_creator javascript_tool '
          'list_connected_browsers navigate read_console_messages read_network_requests read_page resize_window '
          'select_browser shortcuts_execute shortcuts_list switch_browser tabs_close_mcp tabs_context_mcp '
          'tabs_create_mcp upload_image').split()
SHOWN = {'computer': {'action': 'left_click', 'coordinate': [10, 20], 'tabId': 1}, 'file_upload': {
    'paths': ['/tmp/a.txt'], 'ref': 'ref_1', 'tabId': 1}, 'find': {'query': 'search box', 'tabId': 1},
    'form_input': {'ref': 'ref_2', 'value': 'hello', 'tabId': 1}, 'get_page_text': {'tabId': 1},
    'javascript_tool': {'action': 'javascript_exec', 'text': 'document.title', 'tabId': 1},
    'list_connected_browsers': {}, 'navigate': {'url': 'https://example.com/a?b=1', 'tabId': 1},
    'read_console_messages': {'tabId': 1}, 'read_network_requests': {'tabId': 1}, 'read_page': {'tabId': 1},
    'resize_window': {'width': 800, 'height': 600, 'tabId': 1}, 'shortcuts_list': {}, 'tabs_close_mcp': {'tabId': 1},
    'tabs_context_mcp': {'createIfEmpty': True}, 'tabs_create_mcp': {}, 'upload_image': {'imageId': 'i1', 'tabId': 1}}


def mcp_config(argv):
    return json.loads(argv[argv.index('--mcp-config') + 1])['mcpServers']['peer-node']


class FlagTests(unittest.TestCase):
    def test_off_always_names_no_chrome_and_adds_nothing_else(self):
        argv = assistant.owner_argv(['claude'], ['py', 'mcp'])
        self.assertEqual(argv[-1], '--no-chrome')
        for flag in ('--chrome', '--permission-prompt-tool', '--settings'):
            self.assertNotIn(flag, argv)
        self.assertEqual(mcp_config(argv), {'command': 'py', 'args': ['mcp']})

    def test_on_adds_chrome_the_ask_rule_file_the_prompt_tool_and_the_port(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        path = browser.settings_file(folder)
        argv = assistant.owner_argv(['claude'], ['py', 'mcp'], {'settings': path, 'port': CHAT_PORT})
        self.assertEqual(argv[-5:], ['--chrome', '--settings', str(path), '--permission-prompt-tool',
                                     'mcp__peer-node__approve'])
        self.assertNotIn('--no-chrome', argv)
        self.assertTrue(path.is_absolute())
        self.assertEqual(json.loads(path.read_text(encoding='utf-8')),
                         {'permissions': {'ask': ['mcp__claude-in-chrome__*']}})
        self.assertEqual(mcp_config(argv), {'command': 'py', 'args': ['mcp', '--approve'],
                                            'env': {'PEER_CHAT_PORT': str(CHAT_PORT)}})
        self.assertNotIn('updatedInput', ' '.join(argv))

    def test_the_delegated_argument_list_never_gets_any_browser_flag(self):
        for exchange in (True, False):
            argv = assistant.argv(['claude'], assistant.mcp_command(ROOT / 'peernode.py', '/data', exchange=exchange))
            joined = ' '.join(argv)
            for flag in ('--chrome', '--no-chrome', '--permission-prompt-tool', browser.SETTINGS_FILE, '--approve',
                         'claude-in-chrome', browser.PORT_ENV):
                self.assertNotIn(flag, joined)
            self.assertIn('--strict-mcp-config', argv)
            self.assertEqual(argv[argv.index('--tools') + 1], '')

    def test_own_run_paths_are_absolute_since_the_run_starts_in_the_home_folder(self):
        command = assistant.mcp_command('peernode.py', 'data', plain=True)
        self.assertTrue(Path(command[3]).is_absolute() and Path(command[5]).is_absolute())


class SwitchTests(unittest.TestCase):
    def setUp(self):
        self.member = fixture.Network(self).member('alice')

    def set_kind(self, kind):
        config = nodes.read_config(self.member.folder)
        config['assistant'] = {'kind': kind, 'path': 'claude', 'version': '2.1.281'}
        nodes.write_config(self.member.folder, config)

    def test_default_is_off_and_on_needs_claude_code(self):
        self.assertFalse(browser.is_on(nodes.read_config(self.member.folder)))
        self.set_kind('none')
        with self.assertRaises(PeerError):
            browser.set_switch(self.member.folder, True)
        self.set_kind('claude')
        self.assertEqual(browser.set_switch(self.member.folder, True), [browser.ON_LINE])
        self.assertIs(nodes.read_config(self.member.folder)['browser'], True)
        self.assertEqual(browser.set_switch(self.member.folder, False), [browser.OFF_LINE])
        self.assertIs(nodes.read_config(self.member.folder)['browser'], False)

    def test_terminal_twin_and_settings_route_set_the_same_switch(self):
        self.set_kind('claude')
        done = subprocess.run([sys.executable, '-I', '-B', str(ROOT / 'peernode.py'), '--folder',
                               str(self.member.folder), 'browser', 'on'], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('Browser: on', done.stdout)
        self.assertTrue(settings_page.state(self.member.folder)['machine']['browser'])
        status, answer = settings_page.post(self.member.folder, '/api/settings/browser', {'state': 'off'})
        self.assertEqual((status, answer['lines']), (200, [browser.OFF_LINE]))
        self.assertFalse(settings_page.state(self.member.folder)['machine']['browser'])
        self.assertEqual(settings_page.post(self.member.folder, '/api/settings/browser', {'state': 'x'})[0], 400)


class TableTests(unittest.TestCase):
    def test_every_tool_of_the_pinned_list_is_shown_or_refused_and_nothing_else_is_shown(self):
        for name in ALL_22:
            refusal, card = steps.check(P + name, SHOWN.get(name, {}), PORTS)
            if name in steps.DENIED:
                self.assertEqual((refusal, card), (steps.DENIED[name], None), name)
            else:
                self.assertIsNone(refusal, name)
                self.assertTrue(card['title'], name)
        for name in (P + 'new_tool', P, 'mcp__other__navigate', 'Bash', 'navigate'):
            self.assertEqual(steps.check(name, {}, PORTS), (steps.UNKNOWN, None))

    def test_wording(self):
        card = steps.check(P + 'navigate', SHOWN['navigate'], PORTS)[1]
        self.assertEqual(card['title'], 'Open example.com /a?b=1')
        self.assertEqual(card['lines'][:2], [['Open', 'example.com'], ['Path', '/a?b=1']])
        self.assertEqual(steps.check(P + 'navigate', {'url': 'https://xn--bcher-kva.example/'}, PORTS)[1]['lines'][0],
                         ['Open', 'xn--bcher-kva.example'])
        self.assertEqual(steps.check(P + 'navigate', {'url': 'https://a.test', 'tabId': 7}, PORTS, {7: 'b.test'})[1][
            'tab'], 'tab 7, last seen at b.test, may have changed')
        script = steps.check(P + 'javascript_tool', SHOWN['javascript_tool'], PORTS)[1]
        self.assertEqual(script['warn'], 'Runs code in the page with your sign-ins.')
        upload = steps.check(P + 'file_upload', SHOWN['file_upload'], PORTS)[1]
        self.assertEqual((upload['warn'], upload['lines'][0]), ('Leaves this computer.', ['File', '/tmp/a.txt', True]))
        self.assertIn('does not change the page', steps.check(P + 'read_page', {'tabId': 1}, PORTS)[1]['title'])
        self.assertEqual(steps.check(P + 'computer', {'action': 'type', 'text': 'hi\nthere', 'tabId': 1}, PORTS)[1][
            'lines'][0], ['Text or keys', 'hi\nthere'])

    def test_a_url_to_a_node_port_on_any_loopback_form_is_refused(self):
        for host in ('127.0.0.1', '127.1', '0x7f000001', '2130706433', '0177.0.0.1', 'localhost', 'localhost.',
                     'LOCALHOST', 'a.localhost', '[::1]', '[::ffff:127.0.0.1]', '0.0.0.0', '127.0.0.1.'):
            for port in sorted(PORTS):
                refusal, card = steps.check(P + 'navigate', {'url': 'http://%s:%d/api/approve' % (host, port)}, PORTS)
                self.assertEqual((refusal, card), (steps.OWN_PORT, None), (host, port))
            self.assertIsNone(steps.check(P + 'navigate', {'url': 'http://%s:9/' % host}, PORTS)[0], host)
        self.assertEqual(steps.check(P + 'tabs_create_mcp', {'url': 'localhost:%d' % CHAT_PORT}, PORTS)[0],
                         steps.OWN_PORT)
        self.assertIsNone(steps.check(P + 'navigate', {'url': 'http://example.com:%d/' % CHAT_PORT}, PORTS)[0])
        self.assertEqual(steps.check(P + 'navigate', {'url': 'http://[::1'}, PORTS)[0], steps.BAD_URL)
        for host in ('127%2e0.0.1', '１２７.０.０.１'):   # Percent and non-ASCII hosts are refused before parsing.
            self.assertEqual(steps.check(P + 'navigate', {'url': 'http://%s:%d/' % (host, CHAT_PORT)}, PORTS)[0],
                             steps.BAD_URL)

    def test_urls_chrome_reads_differently_are_refused_before_parsing(self):
        for url in ('https://evil.example\\@bank.com/', 'evil.example\\@bank.com/',
                    'http://127.0.0.1:8788\\@example.com/', 'https://user@example.com:8788/', 'user@example.com/',
                    'http:user@evil.test/', 'https://fa\u00df.de/', 'https://\u03c2a.gr/', 'https://a%E2%80%8Db.test/',
                    'https://a%E2%80%8Cb.test/', 'https://a.test/x\ty', 'https://a.test/x\ny', 'https://a.test/\r',
                    'https://a.test/x\\y'):
            self.assertEqual(steps.check(P + 'navigate', {'url': url}, PORTS), (steps.BAD_URL, None), ascii(url))
        self.assertEqual(steps.check(P + 'tabs_create_mcp', {'url': 'evil.example\\@bank.com'}, PORTS)[0],
                         steps.BAD_URL)
        self.assertIn('hidden characters', steps.check(P + 'navigate', {'url': 'https://a\u200cb.test/'}, PORTS)[0])

    def test_the_host_shown_is_the_host_chrome_opens(self):
        # Expected hosts came from WHATWG URL (Node 22 `new URL(u).host` in node:22-bookworm-slim), not this code.
        for url, host in (
                ('https://example.com/a?b=1', 'example.com'),
                ('https://a.test', 'a.test'), ('https://example.com/@user', 'example.com'),
                ('https://EXAMPLE.com/', 'example.com'),
                ('http://example.com:41234/', 'example.com:41234'), ('http://127.0.0.1:9/', '127.0.0.1:9'),
                ('http://127.1:9/', '127.0.0.1:9'), ('http://0x7f000001:9/', '127.0.0.1:9'),
                ('http://2130706433:9/', '127.0.0.1:9'), ('http://0177.0.0.1:9/', '127.0.0.1:9'),
                ('http://localhost:9/', 'localhost:9'), ('http://localhost.:9/', 'localhost.:9'),
                ('http://LOCALHOST:9/', 'localhost:9'), ('http://a.localhost:9/', 'a.localhost:9'),
                ('http://[::1]:9/', '[::1]:9'), ('http://[::ffff:127.0.0.1]:9/', '[::ffff:7f00:1]:9'),
                ('http://0.0.0.0:9/', '0.0.0.0:9'), ('http://127.0.0.1.:9/', '127.0.0.1:9')):
            self.assertEqual(steps.check(P + 'navigate', {'url': url}, PORTS)[1]['lines'][0], ['Open', host], url)
        for url in ('https://bücher.example/', 'http://bank.com%2eevil.com/', 'http://127%2e0.0.1:9/',
                    'http://１２７.０.０.１:9/'):
            self.assertEqual(steps.check(P + 'navigate', {'url': url}, PORTS), (steps.BAD_URL, None), url)

    def test_the_host_comes_from_the_address_the_extension_opens(self):
        # The extension opens new URL(/^https?:\/\//i.test(u) ? u : 'https://' + u); expected hosts came from Node 22.
        for url in ('https:///good.com@evil.com/', 'good.com:443@evil.com/?x=://', 'http:///127.0.0.1:8788/',
                    'http:///localhost:8788/', 'http://127\u30020\u30020\u30021:8788/', 'http://a\u3002localhost:8788/',
                    'https://\u13a0.com/', 'https:// example.com/', 'https://exa mple.com/', ' example.com/',
                    'https://example.com /', 'http://', 'https://?x', 'https:///'):
            self.assertEqual(steps.check(P + 'navigate', {'url': url}, PORTS), (steps.BAD_URL, None), ascii(url))
        self.assertIn('xn--', steps.BAD_URL)
        for url, host, path in (('ftp://a.com/', 'ftp', '//a.com/'), ('data://good.com/,x', 'data', '//good.com/,x'),
                                ('example.com', 'example.com', '/'), ('https://a.test/path@x', 'a.test', '/path@x'),
                                ('https://xn--bcher-kva.example/', 'xn--bcher-kva.example', '/'),
                                ('https://a.test/caf\u00e9', 'a.test', '/caf\u00e9'),
                                ('HTTPS://Example.com/', 'example.com', '/')):
            lines = steps.check(P + 'navigate', {'url': url}, PORTS)[1]['lines']
            self.assertEqual(lines[:2], [['Open', host], ['Path', path]], ascii(url))
        self.assertEqual(steps.check(P + 'navigate', {'url': 'localhost:%d' % CHAT_PORT}, PORTS)[0], steps.OWN_PORT)

    def test_a_number_only_python_reads_is_shown_as_the_name_chrome_opens(self):   # Hosts came from Node 22.
        for host in ('127.0.0.1_0', '0x7f_000001', '+8', '0o127', '-1'):
            with self.subTest(host):
                lines = steps.check(P + 'navigate', {'url': 'https://%s/' % host}, PORTS)[1]['lines']
                self.assertEqual(lines[0], ['Open', host])

    def test_no_tool_row_and_the_scheme_only_when_not_https(self):
        secure = steps.check(P + 'navigate', {'url': 'https://example.com/'}, PORTS)[1]['lines']
        plain = steps.check(P + 'navigate', {'url': 'http://example.com/'}, PORTS)[1]['lines']
        self.assertEqual(secure, [['Open', 'example.com'], ['Path', '/']])
        self.assertEqual(plain, [['Open', 'example.com'], ['Path', '/'], ['Security', 'Not a secure connection']])
        render = (ROOT / 'peernode' / 'web' / 'chat-render.js').read_text(encoding='utf-8')
        self.assertNotIn("cardLine('Tool'", render)

    def test_a_card_never_focuses_a_button(self):   # The typing e2e (fix-round evidence) proves it in a browser.
        render = (ROOT / 'peernode' / 'web' / 'chat-render.js').read_text(encoding='utf-8')
        for focus in ('yes.focus(', 'no.focus('):
            self.assertNotIn(focus, render)
        self.assertIn("heading.focus({preventScroll: true})", render)

    def test_the_caption_says_it_waits_for_the_owner(self):
        render = (ROOT / 'peernode' / 'web' / 'chat-render.js').read_text(encoding='utf-8')
        self.assertIn("line.textContent = 'Waiting for your approval'", render)

    def test_settings_label_says_never_ask_in_plain_words(self):
        page = (ROOT / 'peernode' / 'web' / 'settings-cards.js').read_text(encoding='utf-8')
        self.assertIn('It does not work if Claude Code is set to never ask.', page)
        self.assertNotIn('dontAsk', page)

    def test_size_acting_field_and_hidden_characters(self):
        self.assertIsNone(steps.check(P + 'computer', {'action': 'type', 'text': 'x' * 4000, 'tabId': 1}, PORTS)[0])
        self.assertIn('over 4,000', steps.check(P + 'computer', {'action': 'type', 'text': 'x' * 4001}, PORTS)[0])
        self.assertIn('over 4,000', steps.check(P + 'javascript_tool', {'text': 'x' * 4001}, PORTS)[0])
        self.assertIn('over 4,000', steps.check(P + 'file_upload', {'paths': ['p' * 4001]}, PORTS)[0])
        self.assertIn('over 64 KiB', steps.check(P + 'read_page', {'filter': 'x' * (64 * 1024)}, PORTS)[0])
        for text in ('a‮b', 'a​b', 'a\U000e0041b', 'a b'):
            refusal = steps.check(P + 'computer', {'action': 'type', 'text': text}, PORTS)[0]
            self.assertIn('hidden characters', refusal)
            self.assertIn(json.dumps(text)[1:-1], refusal)
        self.assertIn('hidden characters', steps.check(P + 'find', {'q​': 'x'}, PORTS)[0])
        self.assertIsNone(steps.check(P + 'javascript_tool', {'text': 'a();\n\tb();\r\n'}, PORTS)[0])


class ApproveToolTests(unittest.TestCase):
    def setUp(self):
        self.member = fixture.Network(self).member('alice')

    def listed(self, **options):
        return [tool['name'] for tool in tools.Tools(self.member, lambda: None, **options).tools]

    def test_offered_only_by_mcp_approve_never_with_chat_or_plain(self):
        self.assertIn('approve', self.listed(approve=True))
        self.assertNotIn('approve', self.listed())
        self.assertNotIn('approve', self.listed(chat=True, approve=True))
        self.assertEqual(self.listed(chat=True, approve=True), ['ask_peers'])

    def call(self, arguments, port=None):
        server = tools.Tools(self.member, lambda: None, approve=True)
        with patch.dict('os.environ', {browser.PORT_ENV: port or ''}):
            answer = server.call({'name': 'approve', 'arguments': arguments, '_meta': {}})
        self.assertNotIn('isError', answer)
        return json.loads(answer['content'][0]['text'])

    def test_non_browser_tools_are_refused_at_once_without_asking_the_page(self):
        with patch.object(approval, 'HTTPConnection', side_effect=AssertionError('asked the page')):
            started = time.monotonic()
            self.assertEqual(self.call({'tool_name': 'Bash', 'input': {}, 'tool_use_id': 't'}, '1'),
                             approval.deny(approval.NOT_BROWSER))
            self.assertLess(time.monotonic() - started, 1)
            self.assertEqual(self.call('not a dict'), approval.deny(approval.NOT_BROWSER))

    def test_any_error_of_its_own_is_a_deny(self):
        arguments = {'tool_name': P + 'navigate', 'input': {'url': 'https://a.test'}, 'tool_use_id': 't'}
        for port in (None, 'x', '0', '70000'):
            self.assertEqual(self.call(arguments, port), approval.deny(approval.NO_RUN))
        with patch.object(approval, 'ask', side_effect=RuntimeError('boom')):
            self.assertEqual(self.call(arguments, '1'), approval.deny(approval.NO_RUN))


class BrokerTests(unittest.TestCase):
    """The broker alone, with a recording emit (the HTTP and run sides are in test_browser_run)."""

    def setUp(self):
        self.lines, self.stops, self.off = [], [], []
        self.broker = approval.Broker('folder', self.emit, PORTS, stop=lambda: self.stops.append(1),
                                      switch_off=lambda folder: self.off.append(folder))

    def emit(self, item):
        self.lines.append(item)
        return True

    def use(self, ident, name='navigate', tool_input=None):
        self.broker.observe({'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': ident,
                             'name': P + name, 'input': {'url': 'https://a.test'} if tool_input is None else tool_input}]}})

    def ask(self, ident, name='navigate', tool_input=None, answer=None):
        """Request in a thread; answer the card (True/False) when it shows. Returns the decision."""
        done = {}
        thread = threading.Thread(target=lambda: done.update(d=self.broker.request({
            'tool_name': P + name, 'input': {'url': 'https://a.test'} if tool_input is None else tool_input,
            'tool_use_id': ident})))
        thread.start()
        card = self.wait_card(ident) if answer is not None else None
        if card:
            self.assertTrue(self.broker.answer(ident, card['nonce'], answer))
        thread.join(10)
        return done.get('d')

    def wait_card(self, ident):
        for _ in range(200):
            found = [line for line in self.lines if line.get('t') == 'approve' and line['id'] == ident]
            if found:
                return found[-1]
            time.sleep(0.02)
        return None

    def test_mismatched_input_name_or_no_line_is_denied_without_a_card(self):
        self.use('t1')
        self.assertEqual(self.ask('t1', tool_input={'url': 'https://b.test'}), approval.deny(approval.NO_MATCH))
        self.use('t2')
        self.assertEqual(self.ask('t2', name='tabs_create_mcp'), approval.deny(approval.NO_MATCH))
        with patch.object(approval, 'MATCH_WAIT', 0.3):
            self.assertEqual(self.ask('t3'), approval.deny(approval.NO_MATCH))
        self.use('t4', tool_input={'url': 'https://a.test', 'tabId': 1})
        self.assertEqual(self.ask('t4', tool_input={'url': 'https://a.test', 'tabId': True}),
                         approval.deny(approval.NO_MATCH))   # Compared as JSON: true is not 1.
        self.assertFalse([line for line in self.lines if line.get('t') == 'approve'])

    def test_a_late_line_within_5_seconds_still_matches(self):
        threading.Timer(0.5, lambda: self.use('t1')).start()
        self.assertEqual(self.ask('t1', answer=True), approval.ALLOW)

    def test_one_card_per_id_ever_and_allow_never_carries_updated_input(self):
        self.use('t1')
        self.assertEqual(self.ask('t1', answer=True), {'behavior': 'allow'})
        self.assertEqual(self.ask('t1'), approval.deny(approval.SEEN))
        self.assertEqual(len([line for line in self.lines if line.get('t') == 'approve']), 1)

    def test_nonce_wrong_or_reused_is_refused(self):
        self.use('t1')
        done = {}
        thread = threading.Thread(target=lambda: done.update(d=self.broker.request({
            'tool_name': P + 'navigate', 'input': {'url': 'https://a.test'}, 'tool_use_id': 't1'})))
        thread.start()
        card = self.wait_card('t1')
        self.assertEqual(len(card['nonce']), 32)
        self.assertFalse(self.broker.answer('t1', 'f' * 32, True))
        self.assertFalse(self.broker.answer('t1', None, True))
        self.assertFalse(self.broker.answer('other', card['nonce'], True))
        self.assertTrue(self.broker.answer('t1', card['nonce'], False))
        self.assertFalse(self.broker.answer('t1', card['nonce'], True))   # First answer wins.
        thread.join(5)
        self.assertEqual(done['d'], approval.deny(approval.REFUSED))
        self.assertFalse(self.broker.answer('t1', card['nonce'], True))

    def test_one_at_a_time_is_checked_before_any_wait(self):
        self.addCleanup(self.broker.close)   # A regression fails here instead of hanging the suite.
        self.use('t1')
        first = threading.Thread(target=lambda: self.broker.request({
            'tool_name': P + 'navigate', 'input': {'url': 'https://a.test'}, 'tool_use_id': 't1'}), daemon=True)
        first.start()
        card = self.wait_card('t1')
        self.assertIsNotNone(card)
        second = {}
        probe = threading.Thread(target=lambda: second.update(d=self.broker.request({
            'tool_name': P + 'navigate', 'input': {}, 'tool_use_id': 'nope'})), daemon=True)
        started = time.monotonic()
        probe.start()
        probe.join(2)   # Its own timeout: a request that waits (5 s match, 10 min owner) fails the test.
        self.assertFalse(probe.is_alive(), 'the second request waited instead of being refused at once')
        self.assertEqual(second['d'], approval.deny(approval.ONE_AT_A_TIME))   # An id with no line: no 5 s wait.
        self.assertLess(time.monotonic() - started, 0.5)
        self.broker.answer('t1', card['nonce'], True)
        first.join(5)
        self.assertFalse(first.is_alive())

    def test_refusals_stop_the_run_at_three(self):
        for index in range(1, 4):
            self.use('t%d' % index)
            self.assertEqual(self.ask('t%d' % index, answer=False), approval.deny(approval.REFUSED))
            self.assertEqual(len(self.stops), 1 if index == 3 else 0)
        self.assertEqual(self.broker.reason, approval.TOO_MANY)
        self.assertIn({'t': 'note', 'd': approval.TOO_MANY}, self.lines)
        self.assertFalse(self.broker.observe({'type': 'assistant', 'message': {'content': []}}))

    def test_ten_minutes_with_no_answer_stop_the_run_and_leave_the_browser_on(self):
        clock = [0.0]   # The real OWNER_WAIT (600 s); each wait of the broker moves this clock instead of sleeping.
        broker = approval.Broker('folder', self.emit, PORTS, stop=lambda: self.stops.append(1),
                                 switch_off=lambda folder: self.off.append(folder), clock=lambda: clock[0])
        broker.lock.wait = lambda seconds=None: clock.__setitem__(0, clock[0] + (seconds or 0))
        self.broker = broker
        self.use('t1')
        self.assertEqual(broker.request({'tool_name': P + 'navigate', 'input': {'url': 'https://a.test'},
                                         'tool_use_id': 't1'}), approval.deny(approval.NO_ANSWER))
        self.assertGreaterEqual(clock[0], approval.OWNER_WAIT)
        self.assertIn({'t': 'approve-end', 'id': 't1', 'outcome': 'unanswered'}, self.lines)
        self.assertEqual((broker.reason, len(self.stops), self.off), (approval.NOT_ANSWERED, 1, []))
        self.assertEqual(self.lines[-1], {'t': 'note', 'd': approval.NOT_ANSWERED})
        self.assertEqual(approval.NOT_ANSWERED,
                         'You did not answer a browser step for 10 minutes, so the run was stopped.')
        self.use('t2')   # The run is stopped: no second card waits another 10 minutes.
        self.assertEqual(broker.request({'tool_name': P + 'navigate', 'input': {'url': 'https://a.test'},
                                         'tool_use_id': 't2'}), approval.deny(approval.NO_ANSWER))
        self.assertEqual(len([line for line in self.lines if line.get('t') == 'approve']), 1)

    def test_close_ends_a_waiting_card_unanswered(self):
        self.use('t1')
        done = {}
        thread = threading.Thread(target=lambda: done.update(d=self.broker.request({
            'tool_name': P + 'navigate', 'input': {'url': 'https://a.test'}, 'tool_use_id': 't1'})))
        thread.start()
        card = self.wait_card('t1')
        self.broker.close()
        thread.join(5)
        self.assertEqual(done['d'], approval.deny(approval.NO_ANSWER))
        self.assertFalse(self.broker.answer('t1', card['nonce'], True))
        self.assertIn({'t': 'approve-end', 'id': 't1', 'outcome': 'unanswered'}, self.lines)
        self.assertEqual((self.broker.reason, self.stops), (None, []))   # Closed by the run's end, not a timeout.

    def test_backstop(self):
        self.use('t1')
        self.assertTrue(self.broker.observe({'type': 'user', 'message': {'content': [
            {'type': 'tool_result', 'tool_use_id': 't1', 'is_error': True, 'content': 'refused'}]}}))
        self.use('t2')
        self.assertFalse(self.broker.observe({'type': 'user', 'message': {'content': [
            {'type': 'tool_result', 'tool_use_id': 't2', 'content': 'ran'}]}}))
        self.assertEqual((self.broker.reason, self.off), (approval.UNAPPROVED, ['folder']))
        broker = approval.Broker('folder', self.emit, PORTS)
        self.assertFalse(broker.observe({'type': 'system', 'subtype': 'init', 'permissionMode': 'bypassPermissions'}))
        self.assertEqual(broker.reason, approval.BYPASS)
        broker = approval.Broker('folder', self.emit, PORTS)
        self.assertTrue(broker.observe({'type': 'system', 'subtype': 'init', 'permissionMode': 'auto'}))
        broker.observe({'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': 'x', 'name': 'Bash',
                                                                      'input': {}}]}})
        self.assertTrue(broker.observe({'type': 'user', 'message': {'content': [
            {'type': 'tool_result', 'tool_use_id': 'x', 'content': 'ran'}]}}))   # Not a browser call.

    def test_an_approved_step_result_is_fine_and_a_false_is_error_counts_as_ran(self):
        self.use('t1')
        self.assertEqual(self.ask('t1', answer=True), approval.ALLOW)
        self.assertTrue(self.broker.observe({'type': 'user', 'message': {'content': [
            {'type': 'tool_result', 'tool_use_id': 't1', 'is_error': False, 'content': 'ran'}]}}))
        self.use('t2')
        self.assertFalse(self.broker.observe({'type': 'user', 'message': {'content': [
            {'type': 'tool_result', 'tool_use_id': 't2', 'is_error': False, 'content': 'ran'}]}}))

    def test_a_card_shows_the_streams_copy_and_a_refused_shape_gets_no_card(self):
        self.use('t1', 'browser_batch', {'actions': []})
        self.assertEqual(self.ask('t1', 'browser_batch', {'actions': []}),
                         approval.deny(steps.DENIED['browser_batch']))
        self.use('t2', tool_input={'url': 'http://127.1:%d/' % CHAT_PORT})
        self.assertEqual(self.ask('t2', tool_input={'url': 'http://127.1:%d/' % CHAT_PORT}),
                         approval.deny(steps.OWN_PORT))
        self.assertFalse([line for line in self.lines if line.get('t') == 'approve'])
        self.use('t3', 'tabs_close_mcp', {'tabId': 5})
        self.assertEqual(self.ask('t3', 'tabs_close_mcp', {'tabId': 5}, answer=True), approval.ALLOW)
        card = self.wait_card('t3')
        self.assertEqual((card['tool'], card['input'], card['card']['title']), (P + 'tabs_close_mcp', {'tabId': 5},
                                                                                'Close tab 5'))

    def test_subagent_tool_use_counts(self):
        self.broker.observe({'type': 'assistant', 'parent_tool_use_id': 'toolu_parent', 'message': {'content': [
            {'type': 'tool_use', 'id': 's1', 'name': P + 'navigate', 'input': {'url': 'https://a.test'}}]}})
        self.assertEqual(self.ask('s1', answer=True), approval.ALLOW)



class ReaderTests(unittest.TestCase):
    """The run's stdout reader: with the backstop on, a line it cannot read stops the run like an over-long one."""

    def read(self, data, observer):
        run = assistant.Run.__new__(assistant.Run)
        run.observer, events = observer, queue.Queue()
        run._read(io.BytesIO(data), events)
        found = []
        while not events.empty():
            item = events.get()
            found.append('OVERLONG' if item is assistant._OVERLONG else 'END' if item is assistant._END else 'event')
        return found

    def test_an_unreadable_line_stops_the_run_only_with_the_backstop_on(self):
        good = b'{"type":"system"}\n'
        for bad in (b'{"a":' + b'[' * 200000 + b']' * 200000 + b'}\n', b'{"a":"\xff"}\n', b'not json\n'):
            self.assertEqual(self.read(good + bad + good, lambda event: True), ['event', 'OVERLONG'], bad[:12])
            self.assertEqual(self.read(good + bad + good, None), ['event', 'event', 'END'], bad[:12])
        self.assertEqual(self.read(good + b'\n' + b'  \r\n' + good, lambda event: True), ['event', 'event', 'END'])


if __name__ == '__main__':
    unittest.main()
