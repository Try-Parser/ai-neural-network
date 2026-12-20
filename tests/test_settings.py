"""Settings view (section 20): each page action and its terminal command call the same setup function and leave the
same files and config; the commands the page copies for the network key's steps run as printed."""
from contextlib import closing, redirect_stdout
import io
import re
import sys
import unittest
from unittest.mock import patch

import peer_fixture as fixture
from settings_fixture import Page, no_service
from peernode import assistant, identity, node as nodes, settings_page, store
from peernode.setup import SCRIPT

PINNED = {'kind': 'claude', 'path': '/opt/claude', 'version': '2.1.281'}


def quiet(cli, *argv):
    with redirect_stdout(io.StringIO()) as out:
        code = cli.main([str(part) for part in argv])
    return code, out.getvalue()


def run_copied(test_case, cli, line, answers=()):
    """A command copied from the page, run as the owner would: its program and app must be this install's."""
    line = line[2:] if line.startswith('& ') else line
    words = [quoted or bare for quoted, bare in re.findall(r'"([^"]*)"|(\S+)', line)]
    test_case.assertEqual(words[:4], [sys.executable, '-I', '-B', str(SCRIPT)])
    with patch('getpass.getpass', return_value=fixture.PASSPHRASE), patch('builtins.input', side_effect=list(answers)):
        return quiet(cli, *words[4:])


def entry_bodies(member):
    return [row['body'] for row in fixture.rows(member, member.name)]


class SameFunctionTests(unittest.TestCase):
    def setUp(self):
        self.net = fixture.Network(self)
        self.runner = no_service(self, self.net.base)
        self.cli = fixture.cli()

    def test_init(self):
        terminal, web = self.net.base / 'carol', self.net.base / 'dave'
        self.assertEqual(quiet(self.cli, '--folder', terminal, 'init', '--name', 'carol')[0], 0)
        self.assertEqual(Page(self, web).post('init', {'name': 'dave'})[0], 200)
        for folder in (terminal, web):
            for name in (identity.NODE_KEY, identity.NODE_CSR, 'setup.txt', nodes.STORE):
                self.assertTrue((folder / name).is_file(), (folder, name))
        one, two = fixture.config_of(terminal), fixture.config_of(web)
        self.assertEqual((one.pop('name'), two.pop('name')), ('carol', 'dave'))
        self.assertEqual(one, two)
        text = (web / 'setup.txt').read_text(encoding='utf-8').replace(str(web), str(terminal)).replace('dave', 'carol')
        same = re.sub(r'fingerprint [0-9a-f]{64}', '', text)
        self.assertEqual(same, re.sub(r'fingerprint [0-9a-f]{64}', '', (terminal / 'setup.txt').read_text(encoding='utf-8')))

    def test_join(self):
        folders = {name: self.net.member(name, join=False) for name in ('erin', 'fred')}
        certs = {name: identity.register(self.net.owner, self.net.owner_tool, folder / identity.NODE_CSR, name,
                                         fixture.PASSPHRASE)[0] for name, folder in folders.items()}
        code, _ = quiet(self.cli, '--folder', folders['erin'], 'join', certs['erin'],
                        self.net.owner / identity.NETWORK_CRT, '--network-fingerprint', self.net.fingerprint)
        self.assertEqual(code, 0)
        status, answer = Page(self, folders['fred']).post('join', {
            'certificate': certs['fred'].read_text(), 'networkCertificate': self.net.network_pem,
            'fingerprint': self.net.fingerprint.upper()})
        self.assertEqual(status, 200, answer)
        for name, folder in folders.items():
            member = nodes.Node(folder)
            self.assertTrue(member.joined)
            self.assertEqual(member.config['network_fingerprint'], self.net.fingerprint)
            self.assertEqual((folder / identity.NETWORK_CRT).read_text(encoding='ascii'), self.net.network_pem)
            self.assertEqual((folder / identity.NODE_CRT).read_text(encoding='ascii'), certs[name].read_text())
            with closing(member.open()) as db:
                self.assertEqual([row[0] for row in db.execute('SELECT name FROM certs')], [name])

    def test_share_on_and_off(self):
        hub, gina, hank = self.net.member('hub'), self.net.member('gina'), self.net.member('hank')
        listener = fixture.listen(self, hub, fixture.Screenless())
        fixture.seeds(gina, listener)
        fixture.seeds(hank, listener)
        code, printed = quiet(self.cli, '--folder', gina.folder, 'share', '--mode', 'public', '--host', '127.0.0.1',
                              '--port', '7800', '--allow', '198.51.100.0/24')
        self.assertEqual(code, 0)
        calls = len(self.runner.calls)
        status, answer = Page(self, hank.folder).post('share', {'state': 'on', 'mode': 'public', 'host': '127.0.0.1',
                                                                'port': 7800, 'allow': '198.51.100.0/24'})
        self.assertEqual(status, 200, answer)
        self.assertEqual(printed.rstrip('\n').split('\n'), answer['lines'])
        self.assertEqual(self.runner.calls[calls:], self.runner.calls[:calls])
        self.assertEqual(fixture.config_of(gina.folder)['share'], fixture.config_of(hank.folder)['share'])
        self.assertEqual(entry_bodies(nodes.Node(gina.folder)), entry_bodies(nodes.Node(hank.folder)))
        self.assertEqual(quiet(self.cli, '--folder', gina.folder, 'share', 'off')[0], 0)
        self.assertEqual(Page(self, hank.folder).post('share', {'state': 'off'})[0], 200)
        self.assertIsNone(fixture.config_of(hank.folder)['share'])
        self.assertEqual(entry_bodies(nodes.Node(gina.folder)), entry_bodies(nodes.Node(hank.folder)))
        self.runner.assert_no_firewall(self)

    def test_seeds(self):
        ivy, jack = self.net.member('ivy'), self.net.member('jack')
        page = Page(self, jack.folder)
        for seed in ('203.0.113.7:7700', '[2001:db8::5]:7701'):
            self.assertEqual(quiet(self.cli, '--folder', ivy.folder, 'seeds', 'add', seed)[0], 0)
            self.assertEqual(page.post('seeds', {'action': 'add', 'seed': seed})[0], 200)
        self.assertEqual(fixture.config_of(ivy.folder)['seeds'], ['203.0.113.7:7700', '[2001:db8::5]:7701'])
        self.assertEqual(quiet(self.cli, '--folder', ivy.folder, 'seeds', 'remove', '203.0.113.7:7700')[0], 0)
        self.assertEqual(page.post('seeds', {'action': 'remove', 'seed': '203.0.113.7:7700'})[0], 200)
        self.assertEqual(fixture.config_of(ivy.folder)['seeds'], fixture.config_of(jack.folder)['seeds'])
        for seed in ('nohost', '1.2.3.4:0', 'a b:77', '1.2.3.4:77\nx', 5):
            self.assertEqual(page.post('seeds', {'action': 'add', 'seed': seed})[0], 400)
        self.assertEqual(page.state()['machine']['seeds'], ['[2001:db8::5]:7701'])

    def test_assistant_and_accept(self):
        kate, liam = self.net.member('kate'), self.net.member('liam')
        page = Page(self, liam.folder)
        with patch.object(assistant, 'pin', return_value=dict(PINNED)):
            self.assertEqual(quiet(self.cli, '--folder', kate.folder, 'assistant', 'claude')[0], 0)
            self.assertEqual(page.post('assistant', {'kind': 'claude'})[0], 200)
        self.assertEqual(fixture.config_of(liam.folder)['assistant'], PINNED)
        code, printed = quiet(self.cli, '--folder', kate.folder, 'accept', 'on', '--daily', '7')
        status, answer = page.post('accept', {'state': 'on', 'daily': 7, 'confirm': True})
        self.assertEqual((code, status), (0, 200))
        self.assertEqual([settings_page.plain(line) for line in printed.rstrip('\n').split('\n')], answer['lines'])
        self.assertEqual(fixture.config_of(kate.folder)['accept'], fixture.config_of(liam.folder)['accept'])
        quiet(self.cli, '--folder', kate.folder, 'accept', 'off')
        page.post('accept', {'state': 'off'})
        quiet(self.cli, '--folder', kate.folder, 'assistant', 'none')
        page.post('assistant', {'kind': 'none'})
        one, two = fixture.config_of(kate.folder), fixture.config_of(liam.folder)
        self.assertEqual((one['accept'], one['assistant']), (two['accept'], two['assistant']))
        self.assertEqual(page.post('assistant', {'kind': 'codex'})[0], 400)

    def test_copied_create_register_and_revoke_commands_run_in_the_terminal(self):
        key = self.net.base / 'key'
        page = Page(self, key)
        code, printed = run_copied(self, self.cli, page.state()['create'])
        self.assertEqual(code, 0, printed)
        self.assertTrue((key / identity.NETWORK_KEY).is_file())
        self.assertTrue(Page(self, key).state()['owner']['networkFingerprint'])
        mona = self.net.member('mona', join=False)
        preview = Page(self, key).post('register', {'request': (mona / identity.NODE_CSR).read_text(), 'name': 'mona'})[1]
        code, printed = run_copied(self, self.cli, preview['command'], ['no'])
        self.assertEqual(code, 2)   # The owner answered no to the fingerprint the terminal printed: nothing signed.
        self.assertEqual(identity.issued(key), [])
        code, printed = run_copied(self, self.cli, preview['command'], ['yes'])
        self.assertEqual(code, 0, printed)
        self.assertIn(preview['fingerprint'], printed)   # The terminal's own fingerprint line equals the page's.
        rows = identity.issued(key)
        self.assertEqual([(row['name'], row['state']) for row in rows], [('mona', 'active')])
        state = Page(self, key).state()['owner']['issued'][0]
        self.assertEqual(state['certificate'], (key / 'mona.crt').read_text(encoding='ascii'))
        revoke = Page(self, key).post('revoke', {'name': 'mona', 'afterSeq': 0})[1]
        code, printed = run_copied(self, self.cli, revoke['command'])
        self.assertEqual(code, 0, printed)
        self.assertEqual(identity.issued(key)[0]['state'], 'revoked')
        with closing(store.open_store(key / nodes.STORE)) as db:
            self.assertEqual(store.revoked(db), {rows[0]['fingerprint']: 0})


if __name__ == '__main__':
    unittest.main()
