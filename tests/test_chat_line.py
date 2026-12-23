"""The line under the message box: who answers a chat and whether another machine could get it, in every network state."""
from contextlib import closing
import json
import sqlite3
import unittest

import api_fixture as af
import peer_fixture as fixture
from settings_fixture import Page
from peernode import status, store

WEB = fixture.ROOT / 'peernode' / 'web'
NOTICE = "If this machine can't answer, other machines in your network may read this chat and answer."


def asset(name):
    return (WEB / name).read_text(encoding='utf-8')


class ReachTests(unittest.TestCase):
    """The page leaves its privacy notice out on this answer alone, so it is wrong only to the careful side."""

    def state(self, folder):
        status_code, body = Page(self, folder).request('/api/state')
        self.assertEqual(status_code, 200)
        return json.loads(body)

    def test_the_chat_page_knows_whether_another_machine_could_get_a_chat(self):
        net = fixture.Network(self)
        alice, bob = net.member('alice'), net.member('bob')
        waiting = net.member('waiting', join=False)
        self.assertEqual(self.state(net.base / 'fresh')['network'], 'none')
        self.assertEqual(self.state(waiting)['network'], 'none')   # Named, its request not signed yet.
        self.assertEqual(self.state(bob.folder)['network'], 'alone')
        fixture.lesson(alice, 'A short lesson.')
        fixture.deliver(alice, bob)
        self.assertEqual(self.state(bob.folder)['network'], 'members')
        with closing(bob.open()) as db, store.transaction(db):
            row = db.execute("SELECT fp FROM certs WHERE name='alice'").fetchone()
            store.apply_revocation(db, row['fp'], 1, 0)
        self.assertEqual(self.state(bob.folder)['network'], 'alone')   # No prompt goes to a revoked machine.

    def test_a_store_that_cannot_be_read_is_unknown_never_alone(self):
        net = fixture.Network(self)
        folder = net.member('alice').folder
        config = fixture.config_of(folder)
        (folder / 'peer.sqlite3').unlink()
        self.assertEqual(status.reach(folder, config), 'unknown')
        self.assertFalse((folder / 'peer.sqlite3').exists())   # Read only: the question creates nothing.
        with closing(sqlite3.connect(folder / 'peer.sqlite3')) as db:
            db.execute('CREATE TABLE other(x)')
        self.assertEqual(status.reach(folder, config), 'unknown')

    def test_the_assistant_is_named(self):
        for entry, words in (({'kind': 'claude', 'path': 'claude', 'version': '2.1.281'}, 'Claude Code'),
                             (af.entry('https://%s/v1' % af.HOST), 'test-model at ' + af.HOST), ({'kind': 'none'}, '')):
            with self.subTest(entry=entry):
                self.assertEqual(self.state(af.light_node(self, assistant=entry).folder)['assistantLabel'], words)

    def test_the_report_says_whether_the_machine_joined(self):
        net = fixture.Network(self)
        waiting = net.member('waiting', join=False)
        store.open_store(waiting / 'peer.sqlite3').close()
        self.assertIs(status.report(waiting)['machine']['joined'], False)
        self.assertIs(status.report(net.member('bob').folder)['machine']['joined'], True)


class ChatWordsTests(unittest.TestCase):
    def test_the_notice_goes_only_for_the_two_states_that_make_it_untrue(self):
        script = asset('chat.js')
        self.assertIn(NOTICE, ' '.join(asset('chat.html').split()))   # What the page says until it knows more.
        self.assertIn("const MAY_LEAVE = $('where').textContent;", script)
        self.assertIn("const leaves = state.network === 'none' ? '' : state.network === 'alone' ? LATER : MAY_LEAVE;", script)
        self.assertIn('One that appears later may read this chat and answer', script)   # True after a member appears.

    def test_the_line_names_the_assistant(self):
        self.assertIn("'Answers come from ' + state.assistantLabel + '. '", asset('chat.js'))
        self.assertIn('This machine has no assistant yet; choose one in Settings. ', asset('chat.js'))


if __name__ == '__main__':
    unittest.main()
