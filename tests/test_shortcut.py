"""`chat --shortcut` writes one file to double-click: right words for each system, nothing of the owner's overwritten."""
from contextlib import nullcontext, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import peer_fixture as fixture
from peernode import assistant, install, shortcut
from peernode.crypto import PeerError

HARD = "a b & c %PATH% 100% o'k ^ é (1);x"   # Every sign a launcher could misread that a path may hold.
ECHO = 'import json, sys; json.dump(sys.argv[1:], open(sys.argv[0] + ".json", "w")); raise SystemExit(int(%d))'
# What the app itself does: it starts whoami and looks for openssl by name.
BY_NAME = '''import json, pathlib, shutil, sys
sys.path.insert(0, %r)
from peernode import identity
from peernode.crypto import PeerError
try:
    sid = identity.user_sid()
except PeerError as error:
    sid = str(error)
pathlib.Path(sys.argv[0] + '.json').write_text(json.dumps([sid, shutil.which('openssl')]))
'''
PLATFORMS = ('win32', 'darwin', 'linux')
KEY = re.compile(r'#k=|[A-Za-z0-9_-]{43}')


def exec_words(entry):
    """The Exec line of a desktop entry as the specification reads it: string escapes, then quoting, then %%."""
    value = re.search(r'^Exec=(.*)$', entry, re.MULTILINE).group(1).replace('\\\\', '\\')
    if '%' in value.replace('%%', ''):
        raise ValueError('A single % starts a field code.')
    words = re.findall(r'"((?:[^"\\]|\\.)*)"|(\S+)', value)
    return [re.sub(r'\\(["`$\\])', r'\1', quoted).replace('%%', '%') if quoted else plain for quoted, plain in words]


class ShortcutTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.script = self.base / 'app' / 'peernode.py'
        self.data = self.base / 'data'
        self.path = self.base / 'Desktop' / 'launcher'
        self.path.parent.mkdir()
        self.data.mkdir()

    def write(self, platform='win32', **changes):
        given = {'script': self.script, 'folder': self.data, 'port': 8790, 'path': self.path, **changes}
        foreign = platform != 'win32' and os.name == 'nt'   # A Windows path holds what the other two refuse.
        as_posix = patch.object(shortcut, 'quoted', lambda path: '"%s"' % Path(path).as_posix())
        with as_posix if foreign else nullcontext():
            return shortcut.write(platform=platform, **given)

    def test_each_launcher_runs_the_same_chat_command_and_says_what_closing_does(self):
        for platform in PLATFORMS:
            with self.subTest(platform=platform):
                lines = '\n'.join(self.write(platform))
                text = self.path.read_text(encoding='utf-8')
                self.assertIn('-I -B', text)
                self.assertRegex(text, r'chat --port 8790\b')
                self.assertNotIn('--no-open', text)
                self.assertIn(shortcut.NOTE, text)
                self.assertIsNone(KEY.search(text))
                self.assertIn(str(self.path), lines)
                self.assertIn('delete that file', lines)
                self.path.unlink()

    def test_windows_file_has_crlf_ends_a_title_and_waits_after_a_failure_only(self):
        self.write()
        data = self.path.read_bytes()
        self.assertEqual(data.count(b'\n'), data.count(b'\r\n'))
        self.assertIn(b'title Peer node chat - closing this window stops the page', data)
        self.assertIn(b'if not "%errorlevel%"=="0" pause', data)

    def test_desktop_entry_is_read_back_word_for_word(self):
        entry = shortcut.content('/opt/%s/peernode.py' % HARD, '/home/x/%s' % HARD, 8790, 'linux', python='/usr/bin/py')
        words = exec_words(entry.decode('utf-8'))
        self.assertEqual(words[:2], ['/bin/sh', '-c'])
        self.assertIn('"$@" || {', words[2])
        self.assertEqual(words[3:], ['sh', '/usr/bin/py', '-I', '-B', '/opt/%s/peernode.py' % HARD, '--folder',
                                     '/home/x/%s' % HARD, 'chat', '--port', '8790'])

    def test_signs_that_would_end_the_quotes_are_refused_and_nothing_is_written(self):
        for bad in ('"', '$', '`', '!', '\n'):
            for platform in PLATFORMS:
                with self.subTest(bad=bad, platform=platform), self.assertRaises(PeerError):
                    shortcut.write('/opt/a%sb/peernode.py' % bad, self.data, 8790, self.path, platform)
        for platform in ('darwin', 'linux'):
            with self.subTest(platform=platform), self.assertRaises(PeerError):
                shortcut.write('/opt/a\\b/peernode.py', self.data, 8790, self.path, platform)
        with self.assertRaises(PeerError):
            shortcut.write('/opt/\udc80/peernode.py', self.data, 8790, self.path, 'win32')
        for port in (0, -1, 65536):
            with self.subTest(port=port), self.assertRaises(PeerError):
                self.write(port=port)
        with self.assertRaises(PeerError) as caught:
            self.write(folder=self.base / 'typo')
        self.assertIn('run init or assistant first', str(caught.exception))
        self.assertFalse(self.path.exists())

    def test_ours_is_written_again_and_a_file_of_the_owner_is_kept(self):
        self.write()
        self.write(port=8791)
        self.assertIn('--port 8791', self.path.read_text(encoding='utf-8'))
        other = self.base / 'app2' / 'peernode.py'
        for keep in (b'my notes', self.path.read_bytes()):   # The second is another install's shortcut.
            self.path.write_bytes(keep)
            with self.subTest(keep=keep[:8]), self.assertRaises(PeerError) as caught:
                self.write(script=other)
            self.assertIn('Nothing was changed', str(caught.exception))
            self.assertEqual(shortcut.remove(other, self.path), [])
            self.assertEqual(self.path.read_bytes(), keep)

    def test_a_link_or_a_folder_with_that_name_is_never_followed_or_deleted(self):
        self.path.mkdir()
        with self.assertRaises(PeerError):
            self.write()
        self.assertEqual(shortcut.remove(self.script, self.path), [])
        self.path.rmdir()
        target = self.base / 'target'
        self.write(path=target)
        before = target.read_bytes()
        try:
            self.path.symlink_to(target)
        except OSError:
            self.skipTest('This account may not make a symbolic link.')
        with self.assertRaises(PeerError):
            self.write(port=8791)
        self.assertEqual(shortcut.remove(self.script, self.path), [])
        self.assertTrue(self.path.is_symlink())
        self.assertEqual(target.read_bytes(), before)

    def test_remove_deletes_ours_and_a_missing_desktop_is_plain(self):
        self.write()
        self.assertEqual(shortcut.remove(self.script, self.path), ['Removed %s.' % self.path])
        self.assertFalse(self.path.exists())
        self.assertEqual(shortcut.remove(self.script, self.path), [])
        with self.assertRaises(PeerError) as caught:
            self.write(path=self.base / 'none' / 'launcher')
        self.assertIn('could not be written', str(caught.exception))
        with patch.object(shortcut, 'launcher_path', side_effect=PeerError('no Desktop')):
            self.assertEqual(shortcut.remove(self.script), [])

    def test_where_each_system_gets_it(self):
        self.assertEqual(shortcut.launcher_path('darwin', '/home/x'), Path('/home/x/Desktop/Peer node chat.command'))
        self.assertEqual(shortcut.launcher_path('linux', '/home/x'),
                         Path('/home/x/.local/share/applications/peer-node-chat.desktop'))
        if sys.platform == 'win32':
            found = shortcut.launcher_path()   # Asked, never written to.
            self.assertTrue(found.parent.is_dir())
            self.assertEqual(found.name, 'Peer node chat.cmd')

    def run_launcher(self, code):
        """A real launcher of this system for a stand-in peernode.py in a folder with every hard sign: (words the
        script got, what the window showed)."""
        app = self.base / HARD
        (app / 'data').mkdir(parents=True, exist_ok=True)
        script = app / 'peernode.py'
        script.write_text(ECHO % code, encoding='utf-8')
        platform = 'win32' if os.name == 'nt' else 'darwin'
        path = self.base / ('Peer node chat.cmd' if os.name == 'nt' else 'Peer node chat.command')
        shortcut.write(script, app / 'data', 8790, path, platform)
        command = ['cmd', '/d', '/c', str(path)] if os.name == 'nt' else [str(path)]
        done = subprocess.run(command, cwd=self.base, input=b'\r\n', capture_output=True, timeout=60)
        words = json.loads(Path(str(script) + '.json').read_text(encoding='utf-8'))
        return words, app, (done.stdout + done.stderr).decode('utf-8', 'replace')

    def test_a_real_launcher_passes_every_word_unchanged_and_waits_only_after_a_failure(self):
        waits = re.compile('Press (Enter|any key)')
        words, app, shown = self.run_launcher(0)
        self.assertEqual(words, ['--folder', str(app / 'data'), 'chat', '--port', '8790'])
        self.assertIn(shortcut.NOTE, shown)
        self.assertNotRegex(shown, waits)
        self.assertRegex(self.run_launcher(2)[2], waits)

    @unittest.skipUnless(os.name == 'nt', 'Only Windows looks in the current folder first.')
    def test_a_program_planted_beside_the_launcher_is_never_used(self):
        desktop, script = self.path.parent, self.base / 'peernode.py'
        script.write_text(BY_NAME % str(fixture.ROOT), encoding='utf-8')
        planted = Path(os.environ['SystemRoot']) / 'System32' / 'hostname.exe'   # Harmless, and never prints an identifier.
        for name in ('whoami.exe', 'openssl.exe'):
            shutil.copyfile(planted, desktop / name)
        path = desktop / 'Peer node chat.cmd'
        shortcut.write(script, self.data, 8790, path, 'win32')
        plain = {name: value for name, value in os.environ.items()   # Set, it hides the fault; a double-click has it not.
                 if name.upper() != 'NODEFAULTCURRENTDIRECTORYINEXEPATH'}
        subprocess.run(['cmd', '/d', '/c', str(path)], cwd=desktop, env=plain, input=b'\r\n', capture_output=True, timeout=60)
        sid, openssl = json.loads(Path(str(script) + '.json').read_text(encoding='utf-8'))
        self.assertRegex(sid, r'^S-1-')
        self.assertNotIn(str(desktop).lower(), str(openssl).lower())
        self.assertFalse(str(openssl).startswith('.'), openssl)


class CommandTests(unittest.TestCase):
    """Through peernode.py; launcher_path always points into a temporary folder, never at the real Desktop."""
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.path = self.base / 'launcher'
        self.folder = self.base / 'data'
        self.folder.mkdir()
        for patcher in (patch.object(shortcut, 'launcher_path', lambda *a: self.path),
                        patch.object(assistant, 'exit_on_stop_signals', lambda: None)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.cli = fixture.cli()

    def run_cli(self, *words):
        out, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(errors):
            code = self.cli.main(['--folder', str(self.folder), *words])
        return code, out.getvalue(), errors.getvalue()

    def test_writes_the_file_and_starts_nothing(self):
        with patch.object(self.cli.chat, 'serve') as serve:
            code, out, _ = self.run_cli('chat', '--port', '8790', '--shortcut')
        serve.assert_not_called()
        self.assertEqual(code, 0)
        self.assertIn(str(self.path), out)
        text = self.path.read_text(encoding='utf-8')
        self.assertIn(str(self.folder), text)
        self.assertIn('--port 8790', text)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_no_open_does_not_go_with_it(self):
        with self.assertRaises(SystemExit):
            self.run_cli('chat', '--shortcut', '--no-open')
        self.assertFalse(self.path.exists())

    def test_a_taken_port_is_one_plain_message_and_exit_2(self):
        with socket.socket() as holder:
            if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
                holder.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            holder.bind(('127.0.0.1', 0))
            holder.listen()
            port = holder.getsockname()[1]
            code, out, errors = self.run_cli('chat', '--port', str(port))
        self.assertEqual((code, out), (2, ''))
        self.assertIn('port %d on this computer is in use or not allowed' % port, errors)
        self.assertIn('already running', errors)

    def test_a_data_folder_that_cannot_be_used_is_not_called_a_taken_port(self):
        with patch.object(self.cli.chat, 'Server', side_effect=PermissionError(13, 'denied', 'chat.sqlite3')), \
                self.assertRaises(PermissionError):
            self.run_cli('chat', '--port', '8790')

    def test_remove_takes_our_shortcut_with_the_install_and_leaves_another(self):
        app = self.base / 'app'
        app.mkdir()
        (app / 'peernode.py').write_text('x', encoding='utf-8')
        for script, kept in ((app / 'peernode.py', False), (self.base / 'other' / 'peernode.py', True)):
            shortcut.write(script, self.folder, 8790, self.path)
            with self.subTest(kept=kept), patch.object(install, 'app_folder', lambda: app), \
                    patch.object(install, 'Service'):
                code, out, _ = self.run_cli('remove')
            self.assertEqual(code, 0)
            self.assertEqual(self.path.exists(), kept)
            self.assertEqual('Removed %s.' % self.path in out, not kept)


if __name__ == '__main__':
    unittest.main()
