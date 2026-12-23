"""Settings view refusals: the key machine joins only its own network, paths with shell characters are never put in a
copied command, pasted ranges are never echoed, a re-key checks its numbers before signing and keeps the Signed line,
a send or a read on an unready folder answers plainly, one change at a time, the page's own plain words."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
import re
import unittest
from unittest.mock import patch

import peer_fixture as fixture
from settings_fixture import Page, no_service
from test_settings import run_copied
from peernode import chat, identity, node as nodes, settings_page, setup
from peernode.crypto import PeerError
from peernode.service import allow_ranges


def terminal(cli, *argv, answers=('yes',)):
    with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err, \
            patch('getpass.getpass', return_value=fixture.PASSPHRASE), \
            patch('builtins.input', side_effect=list(answers)):
        code = cli.main([str(part) for part in argv])
    return code, out.getvalue(), err.getvalue()


class SettingsRefusalTests(unittest.TestCase):
    def setUp(self):
        self.net = fixture.Network(self)
        self.runner = no_service(self, self.net.base)
        self.cli = fixture.cli()

    def keyholder_request(self):
        """The key machine with its own member key, and a certificate for that key signed by another network."""
        identity.member_init(self.net.owner, self.net.owner_tool, 'keyholder')
        config = nodes.read_config(self.net.owner)
        config.update(name='keyholder', seeds=[], follow=[], share=None)
        nodes.write_config(self.net.owner, config)
        other = fixture.Network(self)
        foreign, _ = identity.register(other.owner, other.owner_tool, self.net.owner / identity.NODE_CSR, 'keyholder',
                                       fixture.PASSPHRASE)
        return other, foreign

    def test_the_key_machine_never_joins_another_network_or_replaces_its_network_certificate(self):
        other, foreign = self.keyholder_request()
        anchor = (self.net.owner / identity.NETWORK_CRT).read_bytes()
        code, _, err = terminal(self.cli, '--folder', self.net.owner, 'join', foreign, other.owner / identity.NETWORK_CRT,
                                '--network-fingerprint', other.fingerprint)
        self.assertEqual(code, 2)
        self.assertIn('joins only that network', err)
        status, answer = Page(self, self.net.owner).post('join', {'certificate': foreign.read_text(),
                                                                  'networkCertificate': other.network_pem,
                                                                  'fingerprint': other.fingerprint})
        self.assertEqual(status, 400)
        self.assertIn('joins only that network', answer['error'])
        self.assertEqual((self.net.owner / identity.NETWORK_CRT).read_bytes(), anchor)
        self.assertFalse((self.net.owner / identity.NODE_CRT).exists())
        own, _ = identity.register(self.net.owner, self.net.owner_tool, self.net.owner / identity.NODE_CSR, 'keyholder',
                                   fixture.PASSPHRASE)
        status, answer = Page(self, self.net.owner).post('join', {'certificate': own.read_text(),
                                                                  'networkCertificate': self.net.network_pem,
                                                                  'fingerprint': self.net.fingerprint})
        self.assertEqual(status, 200, answer)   # Its own network, pasted from another copy: joined, anchor unchanged.
        self.assertEqual((self.net.owner / identity.NETWORK_CRT).read_bytes(), anchor)

    def test_a_path_with_shell_characters_is_never_put_in_a_copied_command(self):
        for name in ('k$(x)y', 'k`x`y', 'k!x'):
            with self.subTest(name=name):
                folder = self.net.base / name
                with self.assertRaises(PeerError) as caught:
                    setup.command(folder, 'network', 'init')
                self.assertNotIn(name, str(caught.exception))
                self.assertEqual(Page(self, folder).state()['create'], '')

    def test_a_pasted_range_is_refused_without_repeating_it(self):
        with self.assertRaises(PeerError) as caught:
            allow_ranges('198.51.100.0/24, marker-<b>-91')
        self.assertNotIn('marker', str(caught.exception))
        alice = self.net.member('alice')
        status, data = Page(self, alice.folder).request('/api/settings/share', {
            'state': 'on', 'mode': 'public', 'host': '127.0.0.1', 'port': 7810, 'allow': 'marker-<b>-91'})
        self.assertEqual(status, 400)
        self.assertNotIn(b'marker', data)
        self.assertIsNone(fixture.config_of(alice.folder)['share'])

    def test_a_re_key_checks_its_number_before_the_passphrase_and_before_signing(self):
        self.net.member('alice')
        old = identity.issued(self.net.owner)[0]
        crt = (self.net.owner / 'alice.crt').read_bytes()
        csr = self.net.base / 'alice' / identity.NODE_CSR
        with patch('getpass.getpass', side_effect=AssertionError('passphrase asked')):
            code, _, err = terminal(self.cli, '--folder', self.net.owner, 'network', 'register', csr, '--name', 'alice',
                                    '--replace', old['fingerprint'], '--after-seq', str(10 ** 10))
        self.assertEqual(code, 2)
        self.assertIn('--after-seq is a whole number', err)
        self.assertEqual((self.net.owner / 'alice.crt').read_bytes(), crt)
        self.assertEqual(identity.issued(self.net.owner), [old])

    def test_a_signed_re_key_keeps_its_signed_line_when_the_revocation_is_refused(self):
        self.net.member('alice')
        old = identity.issued(self.net.owner)[0]
        setup.revoke(self.net.owner, old['fingerprint'], 0, fixture.PASSPHRASE)
        csr = self.net.base / 'alice' / identity.NODE_CSR
        code, out, err = terminal(self.cli, '--folder', self.net.owner, 'network', 'register', csr, '--name', 'alice',
                                  '--replace', old['fingerprint'], '--after-seq', '5')
        self.assertEqual(code, 2)
        new = identity.issued(self.net.owner)[-1]
        self.assertIn('Signed %s (fingerprint %s)' % (self.net.owner / 'alice.crt', new['fingerprint']), out + err)
        self.assertIn('Already revoked with after_seq 0', err)

    def test_a_send_on_a_machine_with_no_key_answers_run_init_first(self):
        page = Page(self, self.net.base / 'fresh')
        status, data = page.request('/api/send', {'text': 'hello'})
        self.assertEqual((status, json.loads(data)['error']), (400, chat.INIT_FIRST))
        self.assertEqual(json.loads(page.request('/api/sessions')[1])['sessions'], [])

    def test_an_unreadable_file_answers_a_plain_error_on_read(self):
        bad_config = self.net.base / 'bad-config'
        bad_config.mkdir()
        (bad_config / nodes.CONFIG).write_text('{not json', encoding='utf-8')
        bad_request = self.net.member('carol', join=False)
        (bad_request / identity.NODE_CSR).write_text(
            '-----BEGIN CERTIFICATE REQUEST-----\nabc\n-----END CERTIFICATE REQUEST-----\n', encoding='ascii')
        self.net.member('dave')
        (self.net.owner / nodes.STORE).write_bytes(b'not a database ' * 64)
        for folder in (bad_config, bad_request, self.net.owner):
            with self.subTest(folder=folder.name):
                status, data = Page(self, folder).request('/api/settings')
                self.assertEqual((status, json.loads(data)), (500, {'error': settings_page.READ_FAILED}))

    def test_one_change_at_a_time(self):
        folder = self.net.member('erin').folder
        page = Page(self, folder)
        self.assertTrue(settings_page.WRITES.acquire(blocking=False))
        try:
            status, answer = page.post('seeds', {'action': 'add', 'seed': '203.0.113.7:7700'})
        finally:
            settings_page.WRITES.release()
        self.assertEqual(status, 409)
        self.assertIn('still running', answer['error'])
        self.assertEqual(fixture.config_of(folder)['seeds'], [])
        self.assertEqual(page.post('seeds', {'action': 'add', 'seed': '203.0.113.7:7700'})[0], 200)

    def test_the_page_says_it_plainly_and_the_terminal_keeps_its_words(self):
        web = fixture.ROOT / 'peernode' / 'web'
        code = re.sub(r'//[^\n]*', '', ''.join((web / name).read_text(encoding='utf-8')
                                               for name in ('settings.js', 'settings-cards.js')))
        script = '\n'.join(re.findall(r"'(?:\\.|[^'\\\n])*'", code))   # The page's words: its string literals.
        for phrase in (r'\(R\d', r'\(share\)', 'init --rotate', 're-join', 'after-seq', r' head\b', r'\bhead ',
                       'Seeds', 'Listener service'):
            with self.subTest(phrase=phrase):
                self.assertIsNone(re.search(phrase, script))
        for state in ('ok', 'offline', 'active', 'revoked'):
            self.assertRegex(code, r'\b%s: \'' % state)   # Each raw state has a plain label.
        self.assertIn('text: STATES[row.state] || row.state', code)
        for line in (setup.PAID_CREDITS_WARNING, setup.IDENTITY_WARNING, setup.LISTEN_NOTE):
            self.assertIsNone(re.search(r'\(R\d|\(share\)', settings_page.plain(line)))
        self.assertIn('(R68)', setup.PAID_CREDITS_WARNING)   # The terminal text is unchanged.
        alice = self.net.member('alice')
        status, answer = Page(self, alice.folder).post('accept', {'state': 'on', 'daily': 5})
        self.assertEqual((status, answer['error']), (400, 'Choose an assistant under Who answers your chats and save it '
                                                          'first.'))
        with self.assertRaises(PeerError) as caught:
            setup.accept(alice.folder, True, 5)
        self.assertIn('Choose an assistant first', str(caught.exception))
        status, answer = Page(self, alice.folder).post('accept', {'state': 'off'})
        self.assertEqual(status, 200)

    def test_the_new_key_and_join_again_commands_are_copied_and_run(self):
        alice = self.net.member('alice')
        machine = Page(self, alice.folder).state()['machine']
        quoted = '"%s"' % (alice.folder / identity.NETWORK_CRT).resolve()
        self.assertEqual(machine['rotate'], setup.command(alice.folder, 'init', '--name', 'alice', '--rotate'))
        self.assertEqual(machine['rejoin'], setup.command(alice.folder, 'join', 'alice.crt', quoted,
                                                          '--network-fingerprint', self.net.fingerprint))
        old = identity.issued(self.net.owner)[0]['fingerprint']
        self.assertEqual(run_copied(self, self.cli, machine['rotate'])[0], 0)
        self.assertTrue((alice.folder / (identity.NODE_KEY + '.next')).is_file())
        output, _ = identity.register(self.net.owner, self.net.owner_tool, alice.folder / identity.NODE_CSR, 'alice',
                                      fixture.PASSPHRASE, replace=old)
        work = self.net.base / 'downloads'
        work.mkdir()
        (work / 'alice.crt').write_bytes(output.read_bytes())
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(work)
        state = Page(self, alice.folder).state()['machine']
        self.assertTrue(state['rejoinPending'])
        code, printed = run_copied(self, self.cli, state['rejoin'])
        self.assertEqual(code, 0, printed)
        self.assertEqual((alice.folder / identity.NODE_CRT).read_bytes(), output.read_bytes())
        self.assertEqual((alice.folder / identity.NETWORK_CRT).read_text(encoding='ascii'), self.net.network_pem)
        fresh = Page(self, self.net.base / 'nokey').state()['machine']
        self.assertNotIn('rotate', fresh)


if __name__ == '__main__':
    unittest.main()
