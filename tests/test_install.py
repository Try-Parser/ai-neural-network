"""install and remove: floor checks, in-place update, service stop/start, data folder untouched, safe deletes."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import peer_fixture  # noqa: F401  (puts the repository on sys.path)
from peernode import install, lock
from peernode.crypto import PeerError, find_openssl, floor_check, where_to_get

ROOT = Path(__file__).resolve().parents[1]


class FakeService:
    def __init__(self, events, running=False):
        self.events, self.is_running = events, running

    def running(self):
        return self.is_running

    def stop(self):
        self.events.append('stop')

    def start(self):
        self.events.append('start')

    def remove(self):
        self.events.append('remove service')


def snapshot(folder):
    result = {}
    for path in sorted(Path(folder).rglob('*')):
        if path.is_file():
            result[str(path.relative_to(folder))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def make_link(link, target):
    if os.name == 'nt':
        subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(target)], check=True, capture_output=True)
    else:
        os.symlink(target, link, target_is_directory=True)


class InstallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.data = self.base / 'data'
        self.data.mkdir()
        (self.data / 'peer.sqlite3').write_bytes(b'store')
        (self.data / 'config.json').write_text('{"name": "alice"}', encoding='utf-8')
        self.target = self.base / 'apps' / 'app'
        self.events = []

    def run_install(self, running=False):
        return install.install(ROOT, self.data, target=self.target, service=FakeService(self.events, running),
                               out=lambda *a, **k: None)

    def test_python_below_3_11_and_libressl_python_are_refused(self):
        with self.assertRaises(PeerError) as caught:
            floor_check((3, 10, 12), ('OpenSSL 3.0.2 15 Mar 2022', (3, 0, 2, 0, 15)))
        self.assertIn('3.10', str(caught.exception))
        with self.assertRaises(PeerError):
            floor_check((3, 12, 0), ('LibreSSL 3.3.6', (3, 3, 6, 0, 0)))
        with self.assertRaises(PeerError):
            floor_check((3, 12, 0), ('OpenSSL 1.1.0l', (1, 1, 0, 12, 15)))
        floor_check((3, 11, 0), ('OpenSSL 1.1.1w', (1, 1, 1, 23, 15)))

    def test_libressl_or_old_openssl_cli_refused_naming_it_and_nothing_copied(self):
        for version in ('LibreSSL 3.8.2', 'OpenSSL 1.1.1w  11 Sep 2023'):
            def fake(argv, **_):
                return subprocess.CompletedProcess(argv, 0, version.encode(), b'')
            with self.subTest(version=version):
                with self.assertRaises(PeerError) as caught:
                    install.install(ROOT, self.data, target=self.target, service=FakeService(self.events),
                                    finder=lambda: find_openssl([sys.executable], run=fake), out=lambda *a, **k: None)
                self.assertIn(version.split()[0] + ' ' + version.split()[1], str(caught.exception))
                self.assertIn('Install', str(caught.exception))   # Where to get it for this system.
                self.assertFalse(self.target.exists())

    def test_a_second_run_updates_in_place_and_leaves_the_data_folder_byte_identical(self):
        before = snapshot(self.data)
        self.run_install()
        self.assertTrue((self.target / 'peernode.py').is_file())
        self.assertTrue((self.target / 'peernode' / 'screen.py').is_file())
        self.assertTrue((self.target / 'docs' / 'README.md').is_file())
        self.assertFalse((self.target / 'tests').exists())
        self.assertFalse((self.target / 'demo').exists())
        (self.target / 'peernode' / 'stale.py').write_text('old', encoding='utf-8')
        self.run_install()
        self.assertFalse((self.target / 'peernode' / 'stale.py').exists())
        self.assertEqual(sorted(path.name for path in self.target.parent.iterdir()), ['app'])
        self.assertEqual(snapshot(self.data), before)

    def test_no_write_outside_the_app_folder(self):
        before = snapshot(self.base)
        self.run_install()
        after = snapshot(self.base)
        changed = {name for name in set(before) | set(after) if before.get(name) != after.get(name)}
        self.assertTrue(changed)
        self.assertTrue(all(Path(name).parts[:2] == ('apps', 'app') for name in changed), changed)

    def test_a_running_service_is_stopped_before_the_copy_and_restarted_after(self):
        real = install.copy_tree
        with patch.object(install, 'copy_tree', side_effect=lambda *a: (self.events.append('copy'), real(*a))):
            self.run_install(running=True)
        self.assertEqual(self.events, ['stop', 'copy', 'start'])

    def test_a_hand_started_serve_refuses_and_restarts_the_service(self):
        with lock.single_instance(self.data / 'serve.lock'):
            with self.assertRaises(PeerError):
                self.run_install(running=True)
        self.assertEqual(self.events, ['stop', 'start'])
        self.assertFalse(self.target.exists())

    def old_app(self):
        self.run_install()
        (self.target / 'peernode' / 'old_marker.txt').write_text('old', encoding='utf-8')
        self.events.clear()

    def assert_restarted_with_the_old_app(self, folder=None):
        self.assertEqual(self.events, ['stop', 'start'])
        self.assertTrue(((folder or self.target) / 'peernode' / 'old_marker.txt').is_file())

    def test_a_failed_delete_of_the_old_folder_restarts_the_service(self):
        self.old_app()
        real = install.safe_delete

        def refuse_old(path, marker):
            if Path(path).name == 'app.old':
                raise PeerError('refused')
            return real(path, marker)

        with patch.object(install, 'safe_delete', side_effect=refuse_old), self.assertRaises(PeerError):
            self.run_install(running=True)
        self.assert_restarted_with_the_old_app(self.target.with_name('app.old'))
        self.assertTrue((self.target / install.APP_MARKER).is_file())

    def test_a_leftover_new_folder_without_its_marker_restarts_the_service(self):
        self.old_app()
        (self.target.with_name('app.new') / 'peernode').mkdir(parents=True)
        with self.assertRaises(PeerError):
            self.run_install(running=True)
        self.assert_restarted_with_the_old_app()

    def test_a_copy_failing_halfway_restarts_the_service(self):
        self.old_app()
        real = install.copy_tree

        def half(source, target):
            real(source, target)
            (target / 'docs' / 'README.md').unlink()
            raise shutil.Error([('docs/README.md', str(target / 'docs'), 'disk full')])

        with patch.object(install, 'copy_tree', side_effect=half), self.assertRaises(PeerError):
            self.run_install(running=True)
        self.assert_restarted_with_the_old_app()
        self.assertFalse(self.target.with_name('app.new').exists())

    def test_a_failed_final_rename_restarts_the_service(self):
        self.old_app()
        real = os.replace

        def replace(source, target):
            if Path(source).name == 'app.new':
                raise PermissionError('in use')
            return real(source, target)

        with patch.object(install.os, 'replace', side_effect=replace), self.assertRaises(PeerError):
            self.run_install(running=True)
        self.assert_restarted_with_the_old_app()

    def test_an_existing_folder_without_the_marker_is_refused(self):
        self.target.mkdir(parents=True)
        (self.target / 'notes.txt').write_text('mine', encoding='utf-8')
        with self.assertRaises(PeerError):
            self.run_install()
        self.assertEqual(os.listdir(self.target), ['notes.txt'])

    def test_remove_keeps_the_data_unless_purge_and_yes(self):
        self.run_install()
        install.remove(self.target, self.data, service=FakeService(self.events), out=lambda *a: None)
        self.assertFalse(self.target.exists())
        self.assertTrue(self.data.is_dir())
        self.run_install()
        install.remove(self.target, self.data, service=FakeService(self.events), purge=True, read=lambda p: 'no',
                       out=lambda *a: None)
        self.assertTrue(self.data.is_dir())
        self.run_install()
        install.remove(self.target, self.data, service=FakeService(self.events), purge=True, read=lambda p: 'yes',
                       out=lambda *a: None)
        self.assertFalse(self.data.exists())

    def test_purge_refused_while_the_network_key_or_issued_list_is_there(self):
        for name in ('network.key.PRIVATE', 'issued.json'):
            path = self.data / name
            path.write_text('x', encoding='utf-8')
            with self.subTest(name=name), self.assertRaises(PeerError) as caught:
                install.remove(self.target, self.data, service=FakeService(self.events), purge=True,
                               read=lambda p: 'yes', out=lambda *a: None)
            self.assertIn('network.key.PRIVATE', str(caught.exception))
            self.assertIn('issued.json', str(caught.exception))
            path.unlink()
        self.assertTrue((self.data / 'peer.sqlite3').is_file())

    def test_delete_refused_for_links_and_folders_without_their_marker(self):
        real = self.base / 'real'
        real.mkdir()
        (real / 'peernode.py').write_text('x', encoding='utf-8')
        link = self.base / 'link'
        make_link(link, real)
        for path, marker in ((link, 'peernode.py'), (self.base / 'data', 'peernode.py'), (real, 'peer.sqlite3')):
            with self.subTest(path=path.name, marker=marker), self.assertRaises(PeerError):
                install.safe_delete(path, marker)
        self.assertTrue((real / 'peernode.py').is_file())
        os.rmdir(link) if os.name == 'nt' else os.unlink(link)

    def test_remove_while_sharing_runs_share_off_first_and_continues_when_it_fails(self):
        self.run_install()
        self.events.clear()

        def offline():
            self.events.append('share off')
            raise PeerError('no listener answered')

        lines = []
        install.remove(self.target, self.data, share_off=offline, service=FakeService(self.events), out=lines.append)
        self.assertEqual(self.events, ['share off', 'remove service'])
        self.assertFalse(self.target.exists())
        self.assertTrue(any('continuing' in line for line in lines))


class AppFolderTests(unittest.TestCase):
    def test_each_missing_piece_names_where_to_get_it_per_system(self):
        for platform in ('win32', 'darwin', 'linux'):
            for piece in ('python', 'openssl'):
                with self.subTest(platform=platform, piece=piece):
                    self.assertTrue(where_to_get(piece, platform))
        self.assertIn('Git for Windows', where_to_get('openssl', 'win32'))
        self.assertIn('Homebrew', where_to_get('openssl', 'darwin'))

    def test_per_os_app_folders(self):
        home = Path('/home/someone')
        self.assertEqual(install.app_folder('linux', home), home / '.local/share/peer-node/app')
        self.assertEqual(install.app_folder('darwin', home), home / 'Library/Application Support/peer-node/app')
        self.assertEqual(install.app_folder('win32', home, {'LOCALAPPDATA': 'C:/L'}), Path('C:/L/Programs/peer-node'))


if __name__ == '__main__':
    unittest.main()
