"""SIGTERM (launchctl bootout, systemctl stop, kill) and SIGHUP (a closed terminal) to the chat page or serve: the
running CLI, which lives in its own session, and its grandchild end with the program (POSIX only)."""
from contextlib import closing
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

import claude_fixture as fc
import peer_fixture as fixture
from peernode import client, node as nodes
from test_assistant import alive

HERE = Path(__file__).resolve().parent
CHILD = """
import sys
sys.path[:0] = [sys.argv[1], sys.argv[2]]
import claude_fixture as fc
import peer_fixture as fixture
from peernode import assistant, chat
assistant.command = lambda pinned: fc.FAKE_COMMAND
if sys.argv[3] == 'chat':
    chat.serve(sys.argv[4], 0, fixture.ROOT / 'peernode.py')
else:
    raise SystemExit(fixture.cli().main(['--folder', sys.argv[4], 'serve']))
"""
ASSISTANT = {'kind': 'claude', 'path': 'claude', 'version': '2.1.281'}


@unittest.skipIf(sys.platform == 'win32', 'Windows has no SIGTERM or SIGHUP; Ctrl+C runs the same finally blocks.')
class StopSignalTests(unittest.TestCase):
    def setUp(self):
        self.net = fixture.Network(self)
        self.pids = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.pids, True)

    def start(self, mode, member, environ):
        """The real entry point in a child process; returns it and its first printed line."""
        log = open(self.pids / ('%s.log' % mode), 'w', encoding='utf-8')
        self.addCleanup(log.close)
        process = subprocess.Popen([sys.executable, '-I', '-B', '-c', CHILD, str(HERE), str(fixture.ROOT), mode,
                                    str(member.folder)], env=environ, stdout=subprocess.PIPE, stderr=log, text=True)
        self.addCleanup(self.reap, process)
        return process, process.stdout.readline()

    def reap(self, process):
        for pid in [process.pid] + [int(path.read_text()) for path in self.pids.glob('*.pid') if path.read_text()]:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.wait(10)
        process.stdout.close()

    def plan(self):
        return fc.plan(self, [fc.init_event(), fc.text('one')], hold=60, pid=str(self.pids / 'cli.pid'),
                       grandchild=str(self.pids / 'grandchild.pid'))[0]

    def running(self):
        """The CLI's and its grandchild's pids once both started."""
        for _ in range(300):
            found = [self.pids / name for name in ('cli.pid', 'grandchild.pid')]
            if all(path.exists() and path.read_text().strip() for path in found):
                return [int(path.read_text()) for path in found]
            time.sleep(0.1)
        self.fail('the fake CLI or its grandchild never started')

    def stop_and_check(self, process, number):
        pids = self.running()
        process.send_signal(number)
        code = process.wait(30)
        deadline = time.monotonic() + 10
        while any(alive(pid) for pid in pids) and time.monotonic() < deadline:
            time.sleep(0.2)
        self.assertEqual([pid for pid in pids if alive(pid)], [], 'the CLI or its grandchild outlived the program')
        self.assertEqual(code, 0, 'the program did not end through its finally blocks')

    def test_sigterm_and_sighup_to_the_chat_page_end_the_running_answer(self):
        alice = self.net.member('alice')
        config = nodes.read_config(alice.folder)
        config['assistant'] = ASSISTANT
        nodes.write_config(alice.folder, config)
        for number in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal=number):
                for path in self.pids.glob('*.pid'):
                    path.unlink()
                process, line = self.start('chat', alice, self.plan())
                found = re.search(r'127\.0\.0\.1:(\d+)/#k=([A-Za-z0-9_-]+)', line)
                self.assertIsNotNone(found, line)
                port, key = int(found[1]), found[2]

                def send():
                    connection = HTTPConnection('127.0.0.1', port, timeout=60)
                    try:
                        connection.request('POST', '/api/send', body=json.dumps(
                            {'session': None, 'text': 'long', 'target': 'local'}), headers={
                            'Host': '127.0.0.1:%d' % port, 'Origin': 'http://127.0.0.1:%d' % port,
                            'Content-Type': 'application/json', 'X-Peer-Chat-Key': key})
                        connection.getresponse().read()
                    except OSError:
                        pass   # The page went away mid-answer, as it should.
                    finally:
                        connection.close()

                thread = threading.Thread(target=send, daemon=True)
                thread.start()
                self.stop_and_check(process, number)
                thread.join(30)

    def test_sigterm_to_serve_ends_a_delegated_run(self):
        hub, alice = self.net.member('hub'), self.net.member('alice')
        config = nodes.read_config(hub.folder)
        config.update(assistant=ASSISTANT, accept={'on': True, 'daily': 20},
                      share={'mode': 'public', 'host': '127.0.0.1', 'port': 0})
        nodes.write_config(hub.folder, config)
        process, line = self.start('serve', hub, self.plan())
        found = re.search(r'Serving hub on 127\.0\.0\.1:(\d+)', line)
        self.assertIsNotNone(found, line)
        with closing(hub.open()) as db:
            hub.append_own(db, 'address', {'host': '127.0.0.1', 'port': int(found[1]), 'mode': 'public'})
        fixture.deliver(hub, alice)
        thread = threading.Thread(target=lambda: client.prompt(alice, 'hub', 'long', lambda chunk: None), daemon=True)
        thread.start()
        self.stop_and_check(process, signal.SIGTERM)
        thread.join(30)


if __name__ == '__main__':
    unittest.main()
