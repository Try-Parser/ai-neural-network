"""Settings in plain words: `network init` puts a named machine in its own network with the one passphrase just typed, says
what is done and left when a step fails, and the page offers that step; parts about a network show only in one."""
from contextlib import redirect_stderr
import io
import re
import sqlite3
import unittest
from unittest.mock import patch

import peer_fixture as fixture
from settings_fixture import Page, no_service
from test_settings import run_copied
from peernode import identity, node as nodes, settings_page, setup, store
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

    def test_a_machine_in_a_network_starts_no_other_one_there(self):
        joined = self.net.member('alice')
        before = {path.name: path.read_bytes() for path in joined.folder.iterdir()}
        with self.assertRaises(PeerError) as caught:
            setup.network_init(joined.folder, fixture.PASSPHRASE)
        for words in ('already in a network', 'nothing was changed', '--folder'):
            self.assertIn(words, str(caught.exception))
        self.assertEqual({path.name: path.read_bytes() for path in joined.folder.iterdir()}, before)

    def rotated(self, name):
        folder, page = self.machine(name)
        setup.member_init(folder, name, rotate=True)
        self.assertTrue(page.state()['machine']['rejoinPending'])
        return folder, page

    def test_a_key_changed_before_joining_still_leads_into_the_own_network(self):
        folder, page = self.rotated('spare')
        printed = setup.network_init(folder, fixture.PASSPHRASE)
        self.assertEqual(len(printed), 4)
        self.assertRegex(printed[3], r'\(spare\) has a new key .* not in the network\. Press Refresh')
        self.assertFalse((folder / identity.NODE_CRT).exists())
        self.assertEqual(run_copied(self, self.cli, page.state()['owner']['finish'], ['yes'])[0], 0)
        self.join_as_the_page_does(page)
        self.assertFalse(page.state()['machine']['rejoinPending'])

    def test_a_key_changed_before_joining_still_leads_into_another_network(self):
        folder, page = self.rotated('guest')
        machine = page.state()['machine']
        self.assertEqual((machine.get('rotate', ''), machine.get('rejoin', '')), ('', ''))   # Offered once joined only.
        output, _ = identity.register(self.net.owner, self.net.owner_tool, folder / identity.NODE_CSR, 'guest',
                                      fixture.PASSPHRASE)
        pasted = {'certificate': output.read_text(), 'networkCertificate': self.net.network_pem,
                  'fingerprint': self.net.fingerprint}
        self.assertEqual(page.post('join', pasted)[0], 200)
        setup.member_init(folder, 'guest', rotate=True)   # In a network a new key joins by the command, as before.
        self.assertIn('already joined', page.post('join', pasted)[1]['error'])

    def test_a_first_join_that_stops_at_any_write_leaves_the_step_open(self):
        real = identity.Path.write_text

        def cut(path, text, **more):   # A full disk: the file is made, the text is not in it.
            real(path, text[:9] if path.name == identity.NODE_CRT else text, **more)
            if path.name == identity.NODE_CRT:
                raise OSError('full')

        for number, (target, stop) in enumerate((
                (patch.object(identity.Path, 'write_text', cut), OSError),
                (patch.object(nodes, 'write_config', side_effect=OSError('full')), OSError),
                (patch.object(nodes, 'write_config', side_effect=KeyboardInterrupt), KeyboardInterrupt),
                (patch.object(store, 'save_cert', side_effect=sqlite3.OperationalError('locked')), sqlite3.Error),
                (patch.object(store, 'save_cert', side_effect=KeyboardInterrupt), KeyboardInterrupt))):
            with self.subTest(number=number):
                folder, page = self.machine('try-%d' % number)
                with patch.object(setup, 'join', side_effect=PeerError('later')), self.assertRaises(PeerError):
                    setup.network_init(folder, fixture.PASSPHRASE)
                with target, self.assertRaises(stop):
                    setup.join(folder, folder / ('try-%d.crt' % number), folder / identity.NETWORK_CRT,
                               page.state()['owner']['networkFingerprint'])
                self.assertFalse((folder / identity.NODE_CRT).exists())
                self.assertFalse(page.state()['machine']['joined'])
                self.join_as_the_page_does(page)

    def test_the_start_command_reports_a_store_that_stops_and_the_page_goes_on(self):
        folder, page = self.machine('stop-three')
        with redirect_stderr(io.StringIO()) as refused, \
                patch.object(store, 'save_cert', side_effect=sqlite3.OperationalError('locked')):
            self.assertEqual(run_copied(self, self.cli, page.state()['create'])[0], 2)
        self.assertIn('stop-three must be joined (it is signed already)', refused.getvalue())
        self.join_as_the_page_does(page)

    def test_a_re_join_that_stops_keeps_a_certificate(self):
        alice = self.net.member('alice')
        with patch.object(store, 'save_cert', side_effect=sqlite3.OperationalError('locked')), \
                self.assertRaises(sqlite3.Error):
            setup.join(alice.folder, self.net.owner / 'alice.crt', self.net.owner / identity.NETWORK_CRT,
                       self.net.fingerprint)
        self.assertEqual((alice.folder / identity.NODE_CRT).read_bytes(), (self.net.owner / 'alice.crt').read_bytes())

    def test_a_start_that_stops_part_way_can_be_run_again(self):
        real_run, real_write = identity.OpenSSL.run, identity.Path.write_text

        def stopped(error):
            def run(tool, *args, **more):
                done = real_run(tool, *args, **more)
                if '-x509' in args:   # The key and the certificate are written by now.
                    raise error
                return done
            return patch.object(identity.OpenSSL, 'run', run)

        def cut(error):
            def write(path, text, **more):
                real_write(path, text, **more)
                if path.name == identity.ISSUED:
                    raise error
            return patch.object(identity.Path, 'write_text', write)

        made = (identity.NETWORK_KEY, identity.NETWORK_CRT, identity.ISSUED)
        for number, (target, stop) in enumerate((
                (stopped(PeerError('OpenSSL did not finish: req')), PeerError), (stopped(KeyboardInterrupt()), KeyboardInterrupt),
                (cut(OSError('full')), OSError), (cut(KeyboardInterrupt()), KeyboardInterrupt))):
            with self.subTest(number=number):
                folder, page = self.machine('again-%d' % number)
                own = (folder / identity.NODE_KEY).read_bytes()
                with target, self.assertRaises(stop):
                    setup.network_init(folder, fixture.PASSPHRASE)
                self.assertEqual([name for name in made if (folder / name).exists()], [])
                self.assertEqual((folder / identity.NODE_KEY).read_bytes(), own)
                self.assertEqual(run_copied(self, self.cli, page.state()['create'])[0], 0)
                self.assertTrue(page.state()['machine']['joined'])
        kept = {name: (self.net.owner / name).read_bytes() for name in made}
        with self.assertRaises(PeerError):   # A key that was there before is never touched.
            setup.network_init(self.net.owner, fixture.PASSPHRASE)
        self.assertEqual({name: (self.net.owner / name).read_bytes() for name in made}, kept)
        folder, _ = self.machine('kept')   # The key is kept elsewhere: its certificate and list are put back.
        for name in made[1:]:
            (folder / name).write_bytes(kept[name])
        with stopped(PeerError('stopped')), self.assertRaises(PeerError):
            setup.network_init(folder, fixture.PASSPHRASE)
        self.assertEqual([(folder / name).read_bytes() for name in made[1:]], [kept[name] for name in made[1:]])
        self.assertFalse((folder / made[0]).exists())

    def test_a_request_made_for_another_key_is_not_signed_here(self):
        folder, page = self.machine('swapped')
        other, _ = self.machine('other')
        setup.member_init(other, 'swapped')   # The same name, another machine's key.
        good, planted = (folder / identity.NODE_CSR).read_bytes(), (other / identity.NODE_CSR).read_bytes()
        (folder / identity.NODE_CSR).write_bytes(planted)
        with redirect_stderr(io.StringIO()) as refused:
            self.assertEqual(run_copied(self, self.cli, page.state()['create'])[0], 2)
            finish = page.state()['owner']['finish']
            self.assertEqual(run_copied(self, self.cli, finish, ['yes'])[0], 2)   # Nor by the page's own command.
        self.assertEqual(refused.getvalue().count("not made with this machine's own key"), 2)
        self.assertIn('First run init --name swapped: ', refused.getvalue())
        self.assertEqual((identity.issued(folder), (folder / 'swapped.crt').exists()), ([], False))
        setup.member_init(folder, 'swapped')   # The way on it names.
        self.assertNotIn((folder / identity.NODE_CSR).read_bytes(), (good, planted))
        self.assertEqual(run_copied(self, self.cli, page.state()['owner']['finish'], ['yes'])[0], 0)
        self.join_as_the_page_does(page)
        (folder / identity.NODE_CSR).write_bytes(planted)   # In use now: the way on never replaces the key at once.
        with self.assertRaises(PeerError) as caught:
            identity.register(folder, nodes.Node(folder).tool, folder / identity.NODE_CSR, 'swapped', fixture.PASSPHRASE,
                              replace=identity.issued(folder)[0]['fingerprint'])
        self.assertIn('init --name swapped --rotate', str(caught.exception))
        folder, page = self.rotated('waits')   # A waiting key is the one a request must fit, and the one made again.
        own = (folder / identity.NODE_CSR).read_bytes()
        setup.member_init(other, 'waits')
        (folder / identity.NODE_CSR).write_bytes((other / identity.NODE_CSR).read_bytes())
        setup.network_init(folder, fixture.PASSPHRASE)
        with redirect_stderr(io.StringIO()) as refused:
            self.assertEqual(run_copied(self, self.cli, page.state()['owner']['finish'], ['yes'])[0], 2)
        self.assertIn('init --name waits --rotate', refused.getvalue())
        (folder / identity.NODE_CSR).write_bytes(own)
        self.assertEqual(run_copied(self, self.cli, page.state()['owner']['finish'], ['yes'])[0], 0)

    def test_the_owner_page_reads_its_own_certificate_in_the_list_of_signed_ones(self):
        folder, page = self.machine()
        self.assertEqual(run_copied(self, self.cli, page.state()['create'])[0], 0)
        self.assertEqual(page.state()['owner']['own'], 'active')
        setup.revoke(folder, identity.issued(folder)[0]['fingerprint'], 0, fixture.PASSPHRASE)
        self.assertEqual(page.state()['owner']['own'], 'revoked')
        (folder / identity.ISSUED).write_text('[]\n', encoding='utf-8')   # A key beside a certificate it never signed.
        self.assertEqual((page.state()['owner']['own'], page.state()['machine']['joined']), ('', True))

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
        self.assertEqual(len(re.findall(r'[ .]reads[,)]', script)), 2)
        self.assertNotIn('open: true', script)
        self.assertIn('.sort((a, b) => own(a) - own(b))', script)   # The first one offered for removal is never this machine.

    def test_a_line_about_this_machine_is_shown_only_while_it_is_true(self):
        script = (WEB / 'settings-cards.js').read_text(encoding='utf-8')
        self.assertIn("(owner && !m.share\n      ? 'Others cannot connect to this machine, because it keeps", script)
        self.assertIn("(m.share ? '' : 'This machine keeps the network\\'s key, so others cannot connect to it. ')", script)
        self.assertIn("(!m.joined ? 'None can arrive now, because this machine is not in a network.' : m.share ? ''", script)
        self.assertIn('OWN[s.owner.own] || OWN.none', script)
        solo = script[script.index('function soloCard'):script.index('function machineList')]
        self.assertNotIn('newKeyFold', solo)   # A new key is offered once joined.
        self.assertNotIn('rejoinPending ? null', solo)   # A waiting key never takes a way into a network away.
        nobody = ' '.join(settings_page.CHOICES['none'])
        self.assertIn('another machine may read your chat and answer it', nobody)
        self.assertNotIn('only get', nobody)
        self.assertEqual(settings_page.READS['none'], '')   # The choice says it, in every state; not twice.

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
