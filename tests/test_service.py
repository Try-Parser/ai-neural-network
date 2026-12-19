"""share's service and firewall step: exact task, unit and plist text; share off removes; no firewall command runs."""
from contextlib import closing
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import peer_fixture as fixture
from peernode import store
from peernode.crypto import PeerError
from peernode.service import Service, allow_ranges

FIREWALL_WORDS = ('NetFirewallRule', 'netsh', 'ufw', 'firewall-cmd', 'iptables', 'nft', 'pfctl', 'socketfilterfw')


class Runner:
    def __init__(self, code=0):
        self.calls, self.code = [], code

    def __call__(self, argv):
        self.calls.append([str(part) for part in argv])
        return self.code

    def assert_no_firewall(self, test):
        for argv in self.calls:
            test.assertFalse(any(word in part for part in argv for word in FIREWALL_WORDS), argv)


class ServiceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.app = self.home / 'app'

    def service(self, platform, code=0):
        runner = Runner(code)
        return Service(self.app, python='/opt/py/bin/python3.11', home=self.home, platform=platform, run=runner,
                       uid=501), runner

    def test_linux_unit_is_exact_and_linger_is_printed(self):
        service, runner = self.service('linux')
        lines = service.install()
        unit = (self.home / '.config/systemd/user/peer-node-serve.service').read_text(encoding='utf-8')
        self.assertEqual(unit, '[Unit]\nDescription=Peer node listener\nAfter=network-online.target\n\n'
                               '[Service]\nExecStart="%s" -I -B "%s" serve\nRestart=on-failure\n'
                               'RestartSec=10\nRestartPreventExitStatus=78\n\n[Install]\nWantedBy=default.target\n'
                         % (Path('/opt/py/bin/python3.11'), self.app / 'peernode.py'))
        self.assertTrue(any(line.startswith('To keep it running without a login session: loginctl enable-linger ')
                            for line in lines))
        self.assertIn(['systemctl', '--user', 'enable', '--now', 'peer-node-serve.service'], runner.calls)
        service.remove()
        self.assertFalse((self.home / '.config/systemd/user/peer-node-serve.service').exists())
        runner.assert_no_firewall(self)

    def test_linux_without_user_systemd_still_writes_the_unit_and_says_so(self):
        service, _ = self.service('linux', code=1)
        lines = service.install()
        self.assertTrue(service.unit_path.is_file())
        self.assertIn('start serve yourself', lines[-1])

    def test_macos_plist_is_exact(self):
        service, runner = self.service('darwin')
        service.install()
        plist = (self.home / 'Library/LaunchAgents/peer-node.serve.plist').read_text(encoding='utf-8')
        for part in ('<string>peer-node.serve</string>', '<string>%s</string>' % Path('/opt/py/bin/python3.11'),
                     '<string>%s</string>' % (self.app / 'peernode.py'), '<string>serve</string>',
                     '<key>PEER_NODE_LAUNCHD</key>', '<key>RunAtLoad</key>\n  <true/>',
                     '<key>SuccessfulExit</key>\n    <false/>'):
            self.assertIn(part, plist)
        self.assertIn(['launchctl', 'bootstrap', 'gui/501', str(self.home / 'Library/LaunchAgents/peer-node.serve.plist')],
                      runner.calls)
        service.remove()
        self.assertFalse(service.plist_path.exists())
        runner.assert_no_firewall(self)

    def test_windows_task_is_current_user_at_logon_limited_with_absolute_pythonw(self):
        python = self.home / 'Python311' / 'python.exe'
        python.parent.mkdir()
        python.write_text('')
        (python.parent / 'pythonw.exe').write_text('')
        runner = Runner()
        service = Service(self.app, python=python, home=self.home, platform='win32', run=runner)
        service.install()
        script = runner.calls[0][-1]
        self.assertEqual(runner.calls[0][:4], ['powershell', '-NoProfile', '-NonInteractive', '-Command'])
        for part in ("-Execute '%s'" % (python.parent / 'pythonw.exe'), '-AtLogOn -User $env:USERNAME',
                     '-UserId $env:USERNAME -LogonType Interactive -RunLevel Limited',
                     "-Argument '-I -B \"%s\" serve'" % (self.app / 'peernode.py'), "-TaskName 'Peer Node Serve'"):
            self.assertIn(part, script)
        service.remove()
        self.assertIn('Unregister-ScheduledTask', runner.calls[-1][-1])
        runner.assert_no_firewall(self)

    def test_firewall_step_carries_port_and_ranges_and_is_only_printed(self):
        for platform in ('win32', 'linux', 'darwin'):
            service, runner = self.service(platform)
            text = '\n'.join(service.firewall_step('public', '192.0.2.5', 7700, allow_ranges('198.51.100.0/24,2001:db8::/48')))
            with self.subTest(platform=platform):
                self.assertIn('7700', text)
                self.assertIn('198.51.100.0/24', text)
                self.assertIn('2001:db8::/48', text)
                self.assertEqual(runner.calls, [])
        windows, _ = self.service('win32')
        self.assertIn('-RemoteAddress LocalSubnet', '\n'.join(windows.firewall_step('local', '10.0.0.5', 7700, [])))
        self.assertIn('-RemoteAddress Any', '\n'.join(windows.firewall_step('public', '192.0.2.5', 7700, [])))

    def test_an_invalid_range_is_refused(self):
        for text in ('300.1.1.1', '10.0.0.1/24', 'host.example', '10.0.0.0/8,nope'):
            with self.subTest(text=text), self.assertRaises(PeerError):
                allow_ranges(text)


class ShareCommandTests(unittest.TestCase):
    """The CLI share path through peernode.py with a recording runner (no service manager, no firewall)."""

    def setUp(self):
        self.net = fixture.Network(self)
        self.runner = Runner()
        home = self.net.base / 'home'   # Unit and plist files land here, never in the real home folder.
        for patcher in (patch('peernode.service.run_command', self.runner),
                        patch.dict('os.environ', {'HOME': str(home), 'USERPROFILE': str(home)})):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.cli = fixture.cli()

    def test_share_with_an_invalid_range_changes_nothing(self):
        alice = self.net.member('alice')
        code = self.cli.main(['--folder', str(alice.folder), 'share', '--mode', 'public', '--host', '127.0.0.1',
                              '--port', '7701', '--allow', 'not-a-range'])
        self.assertEqual(code, 2)
        self.assertEqual(fixture.rows(alice, 'alice'), [])
        self.assertIsNone(fixture.config_of(alice.folder)['share'])
        self.assertEqual(self.runner.calls, [])

    def test_share_off_removes_the_service_appends_the_withdrawal_and_exchanges_once(self):
        hub, alice = self.net.member('hub'), self.net.member('alice')
        listener = fixture.listen(self, hub, fixture.Screenless())
        fixture.seeds(alice, listener)
        self.assertEqual(self.cli.main(['--folder', str(alice.folder), 'share', '--mode', 'public', '--host',
                                        '127.0.0.1', '--port', '7702']), 0)
        self.assertEqual(self.cli.main(['--folder', str(alice.folder), 'share', 'off']), 0)
        self.assertTrue(any('disable' in argv or 'Unregister-ScheduledTask' in ' '.join(argv) or 'bootout' in argv
                            for argv in self.runner.calls))
        with closing(hub.open()) as db:
            self.assertEqual(store.addresses(db), {})
            self.assertEqual(db.execute("SELECT body FROM entries WHERE author='alice' ORDER BY seq DESC").fetchone()[0],
                             '{"host": "", "mode": "off", "port": 0}')
        self.runner.assert_no_firewall(self)

    def test_share_and_serve_refuse_on_the_key_machine(self):
        keyholder = self.net.owner_member()
        args = ['--folder', str(keyholder.folder), 'share', '--mode', 'public', '--host', '127.0.0.1', '--port', '7703']
        self.assertEqual(self.cli.main(args), 78)
        with patch.dict('os.environ', {'PEER_NODE_LAUNCHD': '1'}):
            self.assertEqual(self.cli.main(args), 0)   # Under launchd a refusal must not be restarted.
        self.assertEqual(self.cli.main(['--folder', str(keyholder.folder), 'serve']), 78)
        self.assertEqual(self.runner.calls, [])
        config = fixture.config_of(keyholder.folder)
        config['on_listening_machine'] = True
        (keyholder.folder / 'config.json').write_text(json.dumps(config), encoding='utf-8')
        self.assertEqual(self.cli.main(args), 0)


if __name__ == '__main__':
    unittest.main()
