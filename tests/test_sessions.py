"""Sessions report themselves (section 19.1): lock plus row from MCP initialize until stdin ends, screened folder and
client names, killed processes dropped, lock races with the status maker, and `mcp --chat` never listed."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import peer_fixture as fixture
from peernode import lock, node as nodes, sessions, tools
from peernode.crypto import PeerError
from peernode.screen import Screen

ROOT = Path(__file__).resolve().parents[1]


def initialize(client='claude-code'):
    params = {'protocolVersion': '2025-11-25', 'clientInfo': {'name': client, 'version': '1'}}
    return json.dumps({'jsonrpc': '2.0', 'id': 0, 'method': 'initialize', 'params': params}).encode() + b'\n'


class LabelTests(unittest.TestCase):
    def test_folder_and_client_names_are_screened(self):
        home = Path(tempfile.gettempdir()) / 'someone'
        screen = Screen({'forbidden_terms': None})
        self.assertEqual(sessions.folder_label(home, home), '~')
        self.assertEqual(sessions.folder_label(Path(home.anchor), home), '-')   # A root.
        self.assertEqual(sessions.folder_label(home / 'peer-node', home, screen), 'peer-node')
        for name in ('my project', 'a b', 'a b', 'a‮b', 'x' * 41, 'café', 'a\tb'):
            self.assertEqual(sessions.folder_label(home / name, home, screen), '-', name)
        refused = Screen({'forbidden_terms': None})
        self.assertEqual(sessions.folder_label(home / 'a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7', home, refused), '-')
        self.assertEqual(sessions.client_label('claude-code'), 'claude-code')
        for client in (None, 'Claude Code', 'a‮b', 'x' * 41, '-', '', 5):
            self.assertEqual(sessions.client_label(client), '-', client)

    def test_a_folder_the_own_screen_refuses_is_sent_as_a_dash(self):
        net = fixture.Network(self)
        screen = Screen({'forbidden_terms': str(net.terms)})
        self.assertEqual(sessions.folder_label(net.base / 'examplecorp', net.base / 'home', screen), '-')
        self.assertEqual(sessions.folder_label(net.base / 'notes', net.base / 'home', screen), 'notes')


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        self.net = fixture.Network(self)
        self.alice = self.net.member('alice')
        self.work = self.net.base / 'work' / 'peer-node'
        self.work.mkdir(parents=True)

    def serve(self, stdin, chat=False):
        """tools.main as `mcp` runs it, from the work folder; returns what the status maker saw while it ran."""
        seen, cwd = [], os.getcwd()

        class Reader(io.BytesIO):
            def readline(inner, limit=-1):
                line = io.BytesIO.readline(inner, limit)
                if not line:
                    seen.append(sessions.listed(self.alice.folder))   # Before stdin ends.
                return line

        os.chdir(self.work)
        try:
            tools.main(self.alice, fixture.Screenless, stdin=Reader(stdin), stdout=io.BytesIO(), chat=chat)
        finally:
            os.chdir(cwd)
        return seen[0]

    def test_a_plain_mcp_lists_itself_from_initialize_until_stdin_ends(self):
        rows = self.serve(initialize())
        self.assertEqual([(row['folder'], row['client']) for row in rows], [('peer-node', 'claude-code')])
        self.assertEqual(sessions.listed(self.alice.folder), [])   # Stdin ended: the row and the lock are gone.
        self.assertEqual(list((self.alice.folder / sessions.SESSIONS).iterdir()), [])

    def test_mcp_chat_modes_never_register_and_no_initialize_means_no_row(self):
        self.assertEqual(self.serve(initialize(), chat=True), [])
        self.assertEqual(self.serve(b''), [])

    def test_a_held_lock_is_retried_three_times_then_the_session_runs_unlisted(self):
        folder = self.alice.folder / sessions.SESSIONS
        folder.mkdir()
        path = folder / ('%d.lock' % os.getpid())
        with lock.try_hold(path) as held:   # The status maker probing this very lock.
            self.assertTrue(held)
            started = time.monotonic()
            unlisted = sessions.Registration(self.alice.folder, self.work, 'claude-code')
            self.assertFalse(unlisted.listed)
            self.assertGreaterEqual(time.monotonic() - started, 0.29)   # Three pauses of 100 ms.
        probe = open(path, 'a+b')
        self.assertTrue(lock._try_lock(probe))
        threading.Timer(0.15, probe.close).start()   # A probe that lets go within the retries.
        listed = sessions.Registration(self.alice.folder, self.work, 'claude-code')
        self.addCleanup(listed.close)
        self.assertTrue(listed.listed)
        self.assertEqual([row['folder'] for row in sessions.listed(self.alice.folder)], ['peer-node'])

    def test_free_locks_are_deleted_only_when_older_than_10_seconds(self):
        folder = self.alice.folder / sessions.SESSIONS
        folder.mkdir()
        old, fresh = folder / '111.lock', folder / '222.lock'
        for path in (old, fresh):
            path.write_bytes(b'')
            path.with_suffix('.json').write_text(json.dumps({'folder': 'x', 'client': 'y', 'since': 1}))
        os.utime(old, (time.time() - 30, time.time() - 30))
        self.assertEqual(sessions.listed(self.alice.folder), [])
        self.assertFalse(old.exists() or old.with_suffix('.json').exists())
        self.assertTrue(fresh.exists() and fresh.with_suffix('.json').exists())   # A lock maybe being taken now.
        (folder / 'notes.lock').write_bytes(b'')
        sessions.listed(self.alice.folder, now=time.time() + 60)
        self.assertTrue((folder / 'notes.lock').exists())   # Only <pid>.lock names are ever touched.

    def test_a_reused_pid_file_is_refreshed_so_the_maker_keeps_it(self):
        folder = self.alice.folder / sessions.SESSIONS
        folder.mkdir()
        path = folder / ('%d.lock' % os.getpid())
        path.write_bytes(b'')
        os.utime(path, (time.time() - 3600, time.time() - 3600))   # Left by a dead process with this pid.
        registration = sessions.Registration(self.alice.folder, self.work, 'claude-code')
        self.addCleanup(registration.close)
        self.assertGreater(path.stat().st_mtime, time.time() - 10)
        self.assertEqual(len(sessions.listed(self.alice.folder)), 1)

    def test_a_killed_mcp_process_drops_out_and_both_files_are_deleted(self):
        process = subprocess.Popen([sys.executable, '-I', '-B', str(ROOT / 'peernode.py'), '--folder',
                                    str(self.alice.folder), 'mcp'], cwd=str(self.work), stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        process.stdin.write(initialize('codex-mcp-client'))
        process.stdin.flush()
        self.assertIn(b'"result"', process.stdout.readline())
        rows = sessions.listed(self.alice.folder)
        self.assertEqual([(row['folder'], row['client']) for row in rows], [('peer-node', 'codex-mcp-client')])
        if os.name == 'nt':
            subprocess.run(['taskkill', '/F', '/PID', str(process.pid)], capture_output=True)
        else:
            process.kill()   # SIGKILL: no clean exit, the files stay behind.
        process.wait(10)
        process.stdin.close()
        process.stdout.close()
        folder = self.alice.folder / sessions.SESSIONS
        self.assertTrue(list(folder.iterdir()))
        self.assertEqual(sessions.listed(self.alice.folder, now=time.time() + 11), [])
        self.assertEqual(list(folder.iterdir()), [])


    def test_a_lock_file_deleted_and_made_again_before_the_lock_is_taken_is_opened_again(self):
        folder = self.alice.folder / sessions.SESSIONS
        folder.mkdir()
        path, real, calls = folder / ('%d.lock' % os.getpid()), lock._try_lock, []

        def raced(handle):   # The status maker deletes the old file; another opener makes a new one meanwhile.
            calls.append(1)
            if len(calls) == 1:
                os.unlink(path)
                path.write_bytes(b'')
            return real(handle)

        if os.name == 'nt':
            self.skipTest('Windows refuses to delete an open file')
        with patch.object(lock, '_try_lock', raced):
            registration = sessions.Registration(self.alice.folder, self.work, 'claude-code')
        self.addCleanup(registration.close)
        self.assertEqual(len(calls), 2)
        self.assertTrue(registration.listed and lock.is_held(path))   # The lock is on the file that is there now.

    def test_the_row_replace_is_tried_again_and_a_failed_one_leaves_no_temporary_file(self):
        folder, real, calls = self.alice.folder / sessions.SESSIONS, os.replace, []

        def busy(source, target):   # A reader holding the row open on Windows.
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError('in use')
            return real(source, target)

        with patch.object(sessions.os, 'replace', busy):
            registration = sessions.Registration(self.alice.folder, self.work, 'claude-code')
        self.addCleanup(registration.close)
        self.assertEqual((len(calls), [row['folder'] for row in sessions.listed(self.alice.folder)]),
                         (3, ['peer-node']))
        registration.close()
        with patch.object(sessions.os, 'replace', side_effect=PermissionError('in use')):
            with self.assertRaises(OSError):
                sessions.Registration(self.alice.folder, self.work, 'claude-code')
        self.assertEqual(list(folder.iterdir()), [])   # No .tmp, no row, the lock let go.

    def test_a_config_write_outlasts_a_reader_that_holds_the_file(self):
        config, real, calls = self.alice.config, os.replace, []

        def busy(source, target):
            calls.append(1)
            if len(calls) < 3:
                raise PermissionError('in use')
            return real(source, target)

        with patch.object(os, 'replace', busy):
            nodes.write_config(self.alice.folder, dict(config, follow=['one']))
        self.assertEqual((len(calls), nodes.read_config(self.alice.folder)['follow']), (3, ['one']))
        with open(self.alice.folder / 'config.json', 'rb') as reader:   # For real: Windows refuses the replace while it is open.
            threading.Timer(0.15, reader.close).start()
            nodes.write_config(self.alice.folder, dict(config, follow=['two']))
        self.assertEqual(nodes.read_config(self.alice.folder)['follow'], ['two'])
        with patch.object(os, 'replace', side_effect=PermissionError('in use')), self.assertRaises(OSError):
            nodes.write_config(self.alice.folder, dict(config, follow=['three']))
        self.assertEqual(nodes.read_config(self.alice.folder)['follow'], ['two'])
        self.assertFalse((self.alice.folder / 'config.tmp').exists())

    def test_a_new_session_deletes_what_a_killed_one_left_in_the_data_folder(self):
        folder, now = self.alice.folder, time.time()
        names = {'tmp-abcd1234': 61, 'tmp-efgh5678': 30, 'tmp-notes.txt': 9999, 'tmp-of-the-owner': 9999}
        for name, age in names.items():
            (folder / name).write_bytes(b'x')
            os.utime(folder / name, (now - age, now - age))
        sessions.Registration(folder, self.work, 'claude-code').close()
        self.assertEqual(sorted(path.name for path in folder.glob('tmp-*')), sorted(set(names) - {'tmp-abcd1234'}))

    def test_temporary_rows_older_than_10_seconds_are_deleted(self):
        folder = self.alice.folder / sessions.SESSIONS
        folder.mkdir()
        old, fresh = folder / '111.tmp', folder / '222.tmp'
        for path in (old, fresh):
            path.write_text('{}')
        os.utime(old, (time.time() - 30, time.time() - 30))
        (folder / 'notes.tmp').write_text('{}')
        os.utime(folder / 'notes.tmp', (time.time() - 30, time.time() - 30))
        self.assertEqual(sessions.listed(self.alice.folder), [])
        self.assertEqual(sorted(path.name for path in folder.iterdir()), ['222.tmp', 'notes.tmp'])

    def test_without_a_forbidden_terms_file_the_session_is_listed_with_the_folder_as_a_dash(self):
        cwd = os.getcwd()
        os.chdir(str(self.work))
        self.addCleanup(os.chdir, cwd)

        def failing():
            raise PeerError('no screen')

        for factory in (lambda: Screen({'forbidden_terms': None}), failing):
            server = tools.Tools(self.alice, factory, register=True)
            server.start_session({'clientInfo': {'name': 'claude-code'}})
            self.assertEqual([(row['folder'], row['client']) for row in sessions.listed(self.alice.folder)],
                             [('-', 'claude-code')])
            server.close()


class LockTests(unittest.TestCase):
    def test_the_run_lock_tries_again_past_the_status_makers_probe(self):
        path = Path(tempfile.mkdtemp()) / 'run.lock'
        self.addCleanup(lambda: path.unlink() or path.parent.rmdir())
        for tries, probes, expected in ((3, 1, True), (3, 3, True), (3, 4, False), (0, 1, False)):
            with self.subTest(tries=tries, probes=probes):   # A probe holds the lock at each of the first `probes` tries.
                holder, waits = open(path, 'a+b'), []

                def pause(seconds):
                    waits.append(seconds)
                    if len(waits) == probes:
                        holder.close()

                self.assertTrue(lock._try_lock(holder))
                try:
                    with patch.object(lock.time, 'sleep', pause), lock.try_hold(path, tries=tries) as held:
                        self.assertEqual(held, expected)
                finally:
                    holder.close()
                self.assertEqual(waits, [0.1] * min(tries, probes))


if __name__ == '__main__':
    unittest.main()
