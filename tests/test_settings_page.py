"""Settings view (section 20): the page key, Host and Origin on every action, no passphrase on any route, Join refused
once joined, pasted text checked and never echoed, the copied commands exact, Create and the owner panel shown only
where the design allows, the network key never on a listening machine through the page."""
import json
import re
import sys
import unittest
from unittest.mock import patch

import peer_fixture as fixture
from settings_fixture import Page, no_service
from peernode import chat, identity, node as nodes, settings_page, setup
from peernode.setup import SCRIPT

KEY_TEXT = '-----BEGIN PRIVATE KEY-----\nMIGHAgEAMBMGByqGSM49AgEGCCqGSM49AwEHBG0wawIBAQQgunique-marker-7f3a\n-----END PRIVATE KEY-----\n'


def expected(folder, *words):
    line = '"%s" -I -B "%s" --folder "%s" %s' % (sys.executable, SCRIPT, folder.resolve(), ' '.join(words))
    return '& ' + line if sys.platform == 'win32' else line


class SettingsPageTests(unittest.TestCase):
    def setUp(self):
        self.net = fixture.Network(self)
        self.runner = no_service(self, self.net.base)

    def test_every_action_needs_the_key_the_exact_host_and_the_page_origin(self):
        alice = self.net.member('alice')
        page = Page(self, alice.folder)
        before = fixture.config_of(alice.folder)
        self.assertEqual(page.request('/api/settings', key=False)[0], 401)
        self.assertEqual(page.request('/api/settings', host='evil.example:80')[0], 421)
        for path in settings_page.ROUTES:
            with self.subTest(path=path):
                self.assertEqual(page.request(path, {'kind': 'none'}, key=False)[0], 401)
                self.assertEqual(page.request(path, {'kind': 'none'}, key='x' * 43)[0], 401)
                self.assertEqual(page.request(path, {'kind': 'none'}, origin=False)[0], 403)
                self.assertEqual(page.request(path, {'kind': 'none'}, origin='http://evil.example')[0], 403)
                self.assertEqual(page.request(path, {'kind': 'none'}, host='localhost.evil:80')[0], 421)
        self.assertEqual(fixture.config_of(alice.folder), before)
        self.assertEqual(self.runner.calls, [])

    def test_no_route_takes_a_passphrase_and_the_page_never_signs_or_revokes(self):
        self.net.member('alice')
        page = Page(self, self.net.owner)
        issued = identity.issued(self.net.owner)
        request = (self.net.base / 'alice' / identity.NODE_CSR).read_text(encoding='ascii')
        for path in settings_page.ROUTES:
            for word in ('passphrase', 'Passphrase', 'networkPassphrase', 'password', 'secret'):
                with self.subTest(path=path, word=word):
                    status, data = page.request(path, {word: fixture.PASSPHRASE, 'request': request, 'name': 'bob'})
                    self.assertEqual(status, 400)
                    self.assertEqual(json.loads(data)['error'], settings_page.PASSPHRASE_REFUSED)
                    self.assertNotIn(fixture.PASSPHRASE.encode(), data)
        with patch.object(setup, 'register', side_effect=AssertionError('signed')), \
                patch.object(setup, 'revoke', side_effect=AssertionError('revoked')), \
                patch.object(setup, 'network_init', side_effect=AssertionError('created')):
            self.assertEqual(page.post('register', {'request': request, 'name': 'alice'})[0], 400)   # Issued already.
            self.assertEqual(page.post('revoke', {'name': 'alice', 'afterSeq': 0})[0], 200)
        self.assertEqual(identity.issued(self.net.owner), issued)
        for name in ('settings.js', 'settings-cards.js', 'chat.html'):   # No password field to type a passphrase into.
            self.assertNotIn('password', (fixture.ROOT / 'peernode' / 'web' / name).read_text(encoding='utf-8').lower())

    def test_join_is_refused_once_joined_and_never_re_pins_the_network(self):
        alice = self.net.member('alice')
        page = Page(self, alice.folder)
        other = fixture.Network(self)
        bob = other.member('bob', join=False)
        cert, _ = identity.register(other.owner, other.owner_tool, bob / identity.NODE_CSR, 'bob', fixture.PASSPHRASE)
        anchor = (alice.folder / identity.NETWORK_CRT).read_bytes()
        status, answer = page.post('join', {'certificate': cert.read_text(), 'networkCertificate': other.network_pem,
                                            'fingerprint': other.fingerprint})
        self.assertEqual(status, 400)
        self.assertIn('already joined', answer['error'])
        self.assertEqual((alice.folder / identity.NETWORK_CRT).read_bytes(), anchor)
        self.assertNotIn('networkCertificate', json.dumps(page.state()['machine']))

    def test_certificate_boxes_take_exactly_one_block_and_a_private_key_is_refused_unechoed(self):
        folder = self.net.member('carol', join=False)
        page = Page(self, folder)
        cert, _ = identity.register(self.net.owner, self.net.owner_tool, folder / identity.NODE_CSR, 'carol',
                                    fixture.PASSPHRASE)
        good = cert.read_text()
        cases = {'zero': ('', self.net.network_pem), 'two': (good + good, self.net.network_pem),
                 'network-two': (good, self.net.network_pem * 2), 'junk': ('hello', self.net.network_pem)}
        for label, (member, network) in cases.items():
            with self.subTest(label=label):
                status, answer = page.post('join', {'certificate': member, 'networkCertificate': network,
                                                    'fingerprint': self.net.fingerprint})
                self.assertEqual(status, 400)
                self.assertIn('exactly one certificate', answer['error'])
        for boxes in ({'certificate': good + KEY_TEXT}, {'networkCertificate': KEY_TEXT}, {'fingerprint': KEY_TEXT}):
            body = dict({'certificate': good, 'networkCertificate': self.net.network_pem,
                         'fingerprint': self.net.fingerprint}, **boxes)
            status, data = page.request('/api/settings/join', body)
            self.assertEqual(status, 400)
            self.assertEqual(json.loads(data)['error'], setup.PRIVATE_KEY_REFUSED)
            self.assertNotIn(b'unique-marker', data)
        self.assertFalse((folder / identity.NODE_CRT).exists())
        self.assertEqual([path.name for path in folder.iterdir() if path.name.startswith('tmp-')], [])
        self.assertEqual(page.post('join', {'certificate': good, 'networkCertificate': self.net.network_pem,
                                            'fingerprint': self.net.fingerprint})[0], 200)
        self.assertTrue(nodes.Node(folder).joined)

    def test_register_checks_the_request_and_copies_the_exact_terminal_command(self):
        dave = self.net.member('dave', join=False)
        page = Page(self, self.net.owner)
        request = (dave / identity.NODE_CSR).read_text(encoding='ascii')
        for text, words in (('', 'exactly one certificate request'), (request + request, 'exactly one'),
                            (request + KEY_TEXT, 'private key')):
            status, answer = page.post('register', {'request': text, 'name': 'dave'})
            self.assertEqual(status, 400)
            self.assertIn(words, answer['error'])
        for name in ('dave; rm -rf ~', 'Dave', '"dave"', 'peer-network', 'x' * 41, 7):
            self.assertEqual(page.post('register', {'request': request, 'name': name})[0], 400)
        self.assertEqual(page.post('register', {'request': request, 'name': 'erin'})[1]['error'],
                         'That request code belongs to a machine with another name.')
        status, preview = page.post('register', {'request': request, 'name': 'dave'})
        self.assertEqual(status, 200)
        saved = self.net.owner / setup.REQUESTS / 'dave.csr'
        self.assertEqual(preview['path'], str(saved))
        self.assertEqual(preview['fingerprint'], identity.csr_name(self.net.owner_tool, saved)[1])
        self.assertEqual(preview['command'], expected(self.net.owner, 'network', 'register', '"%s"' % saved,
                                                      '--name', 'dave'))
        self.assertEqual(identity.issued(self.net.owner), [])

    def test_revoke_and_create_commands_are_exact_and_built_only_from_checked_values(self):
        self.net.member('alice')
        page = Page(self, self.net.owner)
        status, preview = page.post('revoke', {'name': 'alice', 'afterSeq': 3})
        self.assertEqual((status, preview['head'], preview['name']), (200, 0, 'alice'))
        self.assertEqual(preview['command'], expected(self.net.owner, 'network', 'revoke', 'alice', '--after-seq', '3'))
        for body in ({'name': 'alice', 'afterSeq': '3; rm -rf ~'}, {'name': 'alice', 'afterSeq': -1},
                     {'name': 'alice', 'afterSeq': True}, {'name': 'mallory', 'afterSeq': 1},
                     {'name': 'alice --after-seq 9', 'afterSeq': 1}):
            with self.subTest(body=body):
                self.assertEqual(page.post('revoke', body)[0], 400)
        fresh = self.net.base / 'fresh'
        self.assertEqual(Page(self, fresh).state()['create'], expected(fresh, 'network', 'init'))
        self.assertNotIn('listening', Page(self, fresh).state()['create'])

    def test_create_and_the_owner_panel_show_only_where_allowed(self):
        alice = self.net.member('alice')
        state = Page(self, self.net.owner).state()
        self.assertEqual(state['create'], '')
        self.assertEqual(state['owner']['networkFingerprint'], self.net.fingerprint)
        self.assertIsNone(Page(self, alice.folder).state()['owner'])
        self.assertTrue(Page(self, alice.folder).state()['create'])
        alice.config['share'] = {'mode': 'public', 'host': '127.0.0.1', 'port': 7790}
        alice.save_config()
        listening = Page(self, alice.folder).state()
        self.assertEqual((listening['create'], listening['owner']), ('', None))
        self.assertIn(listening['machine']['service'], ('running', 'not running'))   # Read only: nothing registered.

    def test_the_key_machine_never_listens_through_the_page(self):
        keyholder = self.net.owner_member()
        page = Page(self, keyholder.folder)
        status, answer = page.post('share', {'state': 'on', 'mode': 'public', 'host': '127.0.0.1', 'port': 7791})
        self.assertEqual(status, 409)
        self.assertIn('holds the network key', answer['error'])
        self.assertIsNone(fixture.config_of(keyholder.folder)['share'])
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(page.post('share', {'state': 'on', 'mode': 'public', 'host': '127.0.0.1', 'port': 7791,
                                             'onListeningMachine': True})[0], 400)

    def test_init_from_the_page_makes_the_first_key_only(self):
        folder = self.net.base / 'frank'
        page = Page(self, folder)
        self.assertEqual(page.post('init', {'name': 'Frank!'})[0], 400)
        self.assertFalse((folder / identity.NODE_KEY).exists())
        status, answer = page.post('init', {'name': 'frank'})
        self.assertEqual(status, 200, answer)
        state = page.state()['machine']
        self.assertEqual((state['name'], state['hasKey'], state['joined']), ('frank', True, False))
        self.assertIn('BEGIN CERTIFICATE REQUEST', state['request'])
        self.assertEqual(state['requestFingerprint'], identity.csr_name(
            identity.OpenSSL(self.net.openssl, folder), folder / identity.NODE_CSR)[1])
        key = (folder / identity.NODE_KEY).read_bytes()
        self.assertIn('command under Network, Advanced', page.post('init', {'name': 'frank'})[1]['error'])
        self.assertIn('command under Network, Advanced', page.post('init', {'name': 'other'})[1]['error'])
        self.assertEqual((folder / identity.NODE_KEY).read_bytes(), key)
        self.assertEqual(page.request('/api/state')[0], 200)

    def test_accept_on_shows_the_shared_warnings_and_changes_nothing_until_confirmed(self):
        alice = self.net.member('alice')
        page = Page(self, alice.folder)
        self.assertIn('Choose an assistant', page.post('accept', {'state': 'on', 'daily': 5})[1]['error'])
        alice.config['assistant'] = {'kind': 'claude', 'path': 'claude', 'version': '2.1.281'}
        alice.save_config()
        status, answer = page.post('accept', {'state': 'on', 'daily': 5})
        self.assertEqual(status, 200)
        warnings = [settings_page.plain(line) for line in (setup.LISTEN_NOTE, setup.PAID_CREDITS_WARNING,
                                                             setup.IDENTITY_WARNING)]
        self.assertEqual(answer['confirm'], warnings)
        self.assertNotIn('accept', fixture.config_of(alice.folder))
        for daily in (0, 501, '5', True):
            self.assertEqual(page.post('accept', {'state': 'on', 'daily': daily, 'confirm': True})[0], 400)
        status, answer = page.post('accept', {'state': 'on', 'daily': 5, 'confirm': True})
        self.assertEqual(status, 200)
        self.assertEqual(fixture.config_of(alice.folder)['accept'], {'on': True, 'daily': 5})
        self.assertEqual(answer['lines'][:3], warnings)

    def test_the_page_asks_for_at_most_four_files_at_once_on_load(self):
        html = (fixture.ROOT / 'peernode' / 'web' / 'chat.html').read_text(encoding='utf-8')
        loads = len(re.findall(r'<script src=|<link rel="stylesheet"', html))
        self.assertLessEqual(loads, chat.CONCURRENT)   # A fifth file at once is answered 503 (no queue).
        self.assertNotRegex(html, r'src="settings')   # Loaded at the first Settings click.

    def test_a_passphrase_with_a_control_character_is_refused_before_openssl(self):
        for secret in ('a' * 20 + '\nrest', 'tab\there' * 3, 'x' * 1025):
            with self.subTest(secret=secret[:8]), self.assertRaises(setup.PeerError):
                setup.network_init(self.net.base / 'never', secret)
        self.assertFalse((self.net.base / 'never').exists())


if __name__ == '__main__':
    unittest.main()
