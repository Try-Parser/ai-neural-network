"""`accept on` and `browser on` for a machine whose assistant is an OpenAI-compatible server (sections 22.7, 22.8)."""
from contextlib import redirect_stderr, redirect_stdout
import io
import unittest

import api_fixture as af
import peer_fixture as fixture
from peernode import browser, settings_page, setup
from peernode.crypto import PeerError

HOSTED, LOCAL = 'https://%s/v1' % af.HOST, 'http://127.0.0.1:11434/v1'
FIRST = 'Choose an assistant first: assistant claude or assistant api.'


def run(node, *argv):
    with redirect_stdout(io.StringIO()) as out, redirect_stderr(out):
        code = fixture.cli().main(['--folder', str(node.folder), *argv])
    return code, out.getvalue()


class AcceptTests(unittest.TestCase):
    def test_a_hosted_provider_shows_what_members_can_spend(self):
        node = af.light_node(self, assistant=af.entry(HOSTED))
        for daily, megabytes in (('20', 10), ('7', 4), ('1', 1), ('500', 250)):
            with self.subTest(daily=daily):
                code, text = run(node, 'accept', 'on', '--daily', daily)
                self.assertEqual(code, 0, text)
                self.assertEqual(text.split('\n')[1:3], [
                    "Members' prompts are paid with your key at %s: at most %s prompts a day, 4 requests each, up to 4,096 "
                    'output tokens a request and up to %d MB of input a day in all. One member can use all of it. Set a '
                    'spending limit on this key at your provider; this node cannot see your bill.'
                    % (af.HOST, daily, megabytes), 'Your provider receives every prompt a member sends you.'])
                self.assertNotIn('Warning', text)   # The two Claude warnings do not apply.
                self.assertEqual(fixture.config_of(node.folder)['accept'], {'on': True, 'daily': int(daily)})

    def test_a_model_on_this_computer_and_a_refused_confirm(self):
        node = af.light_node(self, assistant=af.entry(LOCAL))
        shown = []
        with self.assertRaises(PeerError):
            setup.accept(node.folder, True, 20, shown.extend)
        self.assertNotIn('accept', fixture.config_of(node.folder))
        self.assertEqual(shown[0], setup.LISTEN_NOTE)
        self.assertTrue(shown[1].startswith("Members' prompts run on this computer, or on the server maker's cloud if the "
                                            'model is a cloud model: at most 20 prompts a day, 4 requests each'), shown[1])
        self.assertNotIn('your key', ' '.join(shown))
        for daily in (0, 501, '5', True):
            with self.assertRaises(PeerError):
                setup.accept(node.folder, True, daily)

    def test_without_a_usable_assistant_both_switches_refuse(self):
        damaged = 'The stored provider is not valid; run assistant api again in the terminal.'
        for entry, told in (({'kind': 'none'}, FIRST), ({}, FIRST), ('claude', FIRST),
                            (af.entry('http://192.168.1.5/v1'), damaged), (af.entry(HOSTED, model='a b'), damaged),
                            (af.entry(HOSTED, effort='most'), damaged)):
            node = af.light_node(self, assistant=entry)
            with self.subTest(entry=entry):
                self.assertEqual(run(node, 'accept', 'on'), (2, 'peer: %s\n' % told))
                self.assertEqual(run(node, 'browser', 'on'), (2, 'peer: %s\n' % browser.NEED_CLAUDE))
                self.assertEqual(run(node, 'accept', 'off')[0], 0)
        self.assertEqual(settings_page.plain(FIRST), 'Choose an assistant under Who answers your chats and save it first.')

    def test_browser_steps_need_claude_code(self):
        node = af.light_node(self, assistant=af.entry(HOSTED))
        code, text = run(node, 'browser', 'on')
        self.assertEqual((code, 'browser steps need Claude Code' in text), (2, True))
        self.assertFalse(browser.is_on(fixture.config_of(node.folder)))
        self.assertEqual(settings_page.plain(browser.NEED_CLAUDE), 'Choose Claude Code under Who answers your chats and save it first.')
        self.assertEqual(run(node, 'browser', 'off')[0], 0)


if __name__ == '__main__':
    unittest.main()
