"""Settings in plain words: `network init` puts a named machine in its own network with the one passphrase just typed, says
what is done and left when a step fails, and the page offers that step; parts about a network show only in one."""
from contextlib import redirect_stderr, redirect_stdout
import io
import re
import unittest
from unittest.mock import patch

import peer_fixture as fixture
from settings_fixture import Page, no_service
from test_settings import run_copied
from peernode import identity, node as nodes, settings_page, setup
from peernode.crypto import PeerError

WEB = fixture.ROOT / 'peernode' / 'web'


def page_words(name):
    code = re.sub(r'//[^\n]*', '', (WEB / name).read_text(encoding='utf-8'))
    return '\n'.join(re.findall(r"'(?:\\.|[^'\\\n])*'", code))


class OwnNetworkTests(unittest.TestCase):
    def setUp(self):
        self.net = fixture.Network(self)
        no_service(self, self.net.base)
        self.cli = fixture.cli()

    def machine(self, name='home-pc'):
        folder = self.net.base / name
        page = Page(self, folder)
        self.assertEqual(page.post('init', {'name': name})[0], 200)
        return folder, page

    def test_the_one_copied_command_starts_the_network_and_joins_this_machine(self):
        folder, page = self.machine()
        request = page.state()['machine']['requestFingerprint']
        with patch('builtins.input', side_effect=AssertionError('asked')):
            code, printed = run_copied(self, self.cli, page.state()['create'])
        self.assertEqual(code, 0, printed)
        for words in ('Your network is started', 'home-pc) is in it', 'press Refresh', 'Back up network.key.PRIVATE'):
            self.assertIn(words, printed)
        self.assertNotIn(fixture.PASSPHRASE, printed)
        state, member = page.state(), nodes.Node(folder)
        self.assertTrue(state['machine']['joined'] and member.joined)
        self.assertEqual(state['machine']['networkFingerprint'], state['owner']['networkFingerprint'])
        self.assertIn(state['machine']['networkFingerprint'], printed)
        self.assertEqual((state['create'], state['owner']['finish'], state['members']), ('', '', []))
        self.assertEqual([(row['name'], row['state']) for row in identity.issued(folder)], [('home-pc', 'active')])
        self.assertEqual(identity.csr_name(member.tool, folder / identity.NODE_CSR), ('home-pc', request))
        self.assertEqual(page.post('share', {'state': 'on', 'mode': 'public', 'host': '127.0.0.1', 'port': 7791})[0], 409)

    def test_without_a_name_the_command_only_makes_the_key_and_says_what_is_missing(self):
        folder = self.net.base / 'nameless'
        code, printed = run_copied(self, self.cli, Page(self, folder).state()['create'])
        self.assertEqual(code, 0, printed)
        self.assertIn('no name yet', printed)
        self.assertEqual(identity.issued(folder), [])
        page = Page(self, folder)
        self.assertEqual(page.state()['owner']['finish'], '')
        self.assertEqual(page.post('init', {'name': 'late-pc'})[0], 200)
        code, printed = run_copied(self, self.cli, page.state()['owner']['finish'], ['yes'])   # The page's way on.
        self.assertEqual(code, 0, printed)
        self.assertIn(page.state()['machine']['requestFingerprint'], printed)
        self.assertEqual(page.state()['owner']['finish'], '')
        self.join_as_the_page_does(page)

    def join_as_the_page_does(self, page):
        owner, name = page.state()['owner'], page.state()['machine']['name']
        mine = [row for row in owner['issued'] if row['name'] == name][0]
        status, answer = page.post('join', {'certificate': mine['certificate'], 'fingerprint': owner['networkFingerprint'],
                                            'networkCertificate': owner['networkCertificate']})
        self.assertEqual(status, 200, answer)
        self.assertTrue(page.state()['machine']['joined'])

    def run_failing(self, folder, page, target, error):
        with redirect_stderr(io.StringIO()) as refused, patch.object(setup, target, side_effect=error):
            code, printed = run_copied(self, self.cli, page.state()['create'])
        self.assertEqual((code, printed), (2, ''))
        self.assertTrue((folder / identity.NETWORK_KEY).is_file())
        self.assertFalse(page.state()['machine']['joined'])
        text = refused.getvalue()
        for words in ('Your network is started', 'not in it yet', 'Do not run this command again', 'press Refresh',
                      page.state()['owner']['networkFingerprint']):
            self.assertIn(words, text)
        return text

    def test_a_stop_after_the_key_says_what_is_left_and_the_page_goes_on(self):
        folder, page = self.machine('stop-one')
        text = self.run_failing(folder, page, 'register', PeerError('No room.'))
        self.assertIn('No room.', text)
        self.assertIn('stop-one must be signed and joined', text)
        self.assertEqual(run_copied(self, self.cli, page.state()['owner']['finish'], ['yes'])[0], 0)
        self.join_as_the_page_does(page)
        folder, page = self.machine('stop-two')
        text = self.run_failing(folder, page, 'join', OSError('C:/secret/path'))
        self.assertIn('stop-two must be joined (it is signed already)', text)
        self.assertNotIn('secret/path', text)
        self.assertEqual(page.state()['owner']['finish'], '')   # Signed: only the page's one button is left.
        self.join_as_the_page_does(page)

    def test_a_machine_in_a_network_or_with_a_waiting_key_keeps_its_certificate(self):
        folder, _ = self.machine('spare')
        (folder / (identity.NODE_KEY + '.next')).write_text('waits')
        printed = setup.network_init(folder, fixture.PASSPHRASE)
        self.assertEqual((len(printed), identity.issued(folder)), (3, []))
        self.assertFalse((folder / identity.NODE_CRT).exists())
        joined = self.net.member('alice')
        before = (joined.folder / identity.NODE_CRT).read_bytes()
        setup.network_init(joined.folder, fixture.PASSPHRASE)
        self.assertEqual(((joined.folder / identity.NODE_CRT).read_bytes(), identity.issued(joined.folder)), (before, []))

    def test_a_second_machine_is_signed_only_after_the_owner_says_yes(self):
        folder, page = self.machine()
        self.assertEqual(run_copied(self, self.cli, page.state()['create'])[0], 0)
        other, other_page = self.machine('laptop')
        request = other_page.state()['machine']
        preview = page.post('register', {'request': request['request'], 'name': 'laptop'})[1]
        self.assertEqual(run_copied(self, self.cli, preview['command'], ['no'])[0], 2)
        self.assertEqual([row['name'] for row in identity.issued(folder)], ['home-pc'])
        code, printed = run_copied(self, self.cli, preview['command'], ['yes'])
        self.assertEqual(code, 0)
        self.assertIn(request['requestFingerprint'], printed)


class PlainPageTests(unittest.TestCase):
    def test_the_visible_words_name_no_design_term(self):
        words = page_words('settings-cards.js') + (WEB / 'chat.html').read_text(encoding='utf-8')
        for term in (r'\bpins?\b', r"\bseeds?\b(?!')", r'hexadecimal', r'listening machine', r'\bmembers?\b', r'--\w'):
            with self.subTest(term=term):
                self.assertIsNone(re.search(term, words))

    def test_what_means_nothing_before_joining_is_drawn_only_after(self):
        script = (WEB / 'settings-cards.js').read_text(encoding='utf-8')
        self.assertIn('if (m.joined) cards.push(networkCard(s), connectionsCard(m, Boolean(s.owner)), promptsCard(m));', script)
        self.assertIn('...(m.accept.on ? [promptsCard(m)] : [])', script)
        self.assertEqual(script.count('text: m.reads'), 2)   # Who may read a chat is said before joining too.
        self.assertEqual(script.count(' reads, ...waiting'), 2)
        self.assertNotIn('open: true', script)
        self.assertIn('.sort((a, b) => own(a) - own(b))', script)   # The first one offered for removal is never this machine.

    def test_page_refusals_mark_their_field_in_plain_words(self):
        fields = (WEB / 'settings.js').read_text(encoding='utf-8')
        fields = fields[fields.index('const FIELDS'):fields.index('const STATES')]
        self.assertIn('/^Type the address and port|^At most 20/', fields)
        self.assertEqual(settings_page.plain('A seed is host:port.'), 'Type the address and port, for example 203.0.113.7:7700.')
        for line in ('The listen host is an address or a host name.', 'The listen host does not resolve.',
                     'Listen on a specific address, never 0.0.0.0 or ::.',
                     'local mode listens on a private address only (RFC 1918, link-local, IPv6 ULA).'):
            self.assertRegex(settings_page.plain(line), r'(?i)address')
            self.assertNotRegex(settings_page.plain(line), r'(?i)listen|RFC|range')


if __name__ == '__main__':
    unittest.main()
