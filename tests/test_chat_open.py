"""`chat` opens the printed address in the default browser once its socket listens; `--no-open` only prints it."""
from contextlib import redirect_stdout
import io
import os
import re
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

import peer_fixture as fixture
from peernode import assistant, chat

NO_WINDOW = "Could not open a browser here"


class ChatOpenTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        for patcher in (patch.object(assistant, 'exit_on_stop_signals', lambda: None),
                        patch.dict(os.environ, {'DISPLAY': ':0'})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_chat(self, *options):
        output = io.StringIO()
        with redirect_stdout(output):
            code = fixture.cli().main(['--folder', self.folder, 'chat', '--port', '0', *options])
        self.assertEqual(code, 0)
        text = output.getvalue()
        printed = re.findall(r'^Chat page: (\S+)$', text, re.MULTILINE)
        self.assertEqual(len(printed), 1, text)
        self.assertRegex(printed[0], r'^http://127\.0\.0\.1:\d+/#k=[A-Za-z0-9_-]{43}$')
        return printed[0], text

    def test_opens_exactly_the_printed_address_once_the_socket_listens(self):
        opened = []

        def browser(address):
            port = int(re.match(r'http://127\.0\.0\.1:(\d+)/', address).group(1))
            with socket.create_connection(('127.0.0.1', port), timeout=5):   # Refused unless already listening.
                pass
            opened.append(address)
            raise KeyboardInterrupt   # Stands in for Ctrl+C, so serve stops before its loop.

        with patch('webbrowser.open', side_effect=browser):
            printed, text = self.run_chat()
        self.assertEqual(opened, [printed])
        self.assertNotIn(NO_WINDOW, text)

    def test_no_open_prints_the_address_and_never_opens_a_browser(self):
        with patch('webbrowser.open') as browser, \
                patch.object(chat.Server, 'serve_forever', side_effect=KeyboardInterrupt):
            _, text = self.run_chat('--no-open')
        browser.assert_not_called()
        self.assertNotIn(NO_WINDOW, text)

    def test_a_browser_that_fails_leaves_one_line_and_no_second_copy_of_the_address(self):
        for failure in (dict(return_value=False), dict(side_effect=OSError('no browser'))):
            with self.subTest(failure=failure), patch('webbrowser.open', **failure) as browser, \
                    patch.object(chat.Server, 'serve_forever', side_effect=KeyboardInterrupt):
                printed, text = self.run_chat()
            browser.assert_called_once_with(printed)
            self.assertEqual(text.count(NO_WINDOW), 1)
            self.assertEqual(text.count(printed.split('#k=')[1]), 1)

    @unittest.skipIf(sys.platform in ('win32', 'darwin'), 'A window can always open there.')
    def test_no_display_opens_nothing_so_no_text_browser_takes_the_terminal(self):
        with patch.dict(os.environ, {}, clear=False), patch('webbrowser.open') as browser, \
                patch.object(chat.Server, 'serve_forever', side_effect=KeyboardInterrupt):
            os.environ.pop('DISPLAY', None)
            os.environ.pop('WAYLAND_DISPLAY', None)
            _, text = self.run_chat()
        browser.assert_not_called()
        self.assertEqual(text.count(NO_WINDOW), 1)


if __name__ == '__main__':
    unittest.main()
