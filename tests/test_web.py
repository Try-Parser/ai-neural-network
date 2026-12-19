"""status --web: loopback only, exclusive bind, Host/Origin checks, headers, read-only, no text, no form."""
from http.client import HTTPConnection
import json
from pathlib import Path
import re
import socket
import threading
import unittest

import peer_fixture as fixture
from peernode import web

ROOT = Path(__file__).resolve().parents[1]


class WebTests(unittest.TestCase):
    def setUp(self):
        self.net = fixture.Network(self)
        self.alice, self.bob = self.net.member('alice'), self.net.member('bob')
        fixture.lesson(self.alice, 'A lesson whose text must never reach the page.')
        fixture.deliver(self.alice, self.bob)
        self.server = web.Server(self.bob.folder, 0)
        self.port = self.server.port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, path, method='GET', host=None, origin=None):
        connection = HTTPConnection('127.0.0.1', self.port, timeout=5)
        headers = {'Host': host or '127.0.0.1:%d' % self.port}
        if origin:
            headers['Origin'] = origin
        connection.putrequest(method, path, skip_host=True)
        for name, value in headers.items():
            connection.putheader(name, value)
        connection.endheaders()
        response = connection.getresponse()
        body = response.read()
        connection.close()
        return response.status, response.headers, body

    def test_binds_loopback_only(self):
        self.assertEqual(self.server.server_address[0], '127.0.0.1')
        self.assertEqual(web.HOST, '127.0.0.1')
        self.assertEqual(web.Server.__init__.__code__.co_varnames[:3], ('self', 'folder', 'port'))   # No bind option.

    def test_a_second_reuseaddr_bind_fails_while_the_page_runs(self):
        other = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.addCleanup(other.close)
        other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with self.assertRaises(OSError):
            other.bind(('127.0.0.1', self.port))
        with self.assertRaises(OSError):
            web.Server(self.bob.folder, self.port)

    def test_host_origin_method_and_path_checks(self):
        self.assertEqual(self.request('/api/status', host='evil.example:80')[0], 421)
        self.assertEqual(self.request('/api/status', host='127.0.0.1:1')[0], 421)
        self.assertEqual(self.request('/api/status', origin='http://evil.example')[0], 403)
        self.assertEqual(self.request('/api/status', method='POST')[0], 405)
        self.assertEqual(self.request('/nothing')[0], 404)
        self.assertEqual(self.request('/api/status', host='localhost:%d' % self.port,
                                      origin='http://localhost:%d' % self.port)[0], 200)

    def test_headers_on_every_answer(self):
        for path, method, host in (('/', 'GET', None), ('/status.js', 'GET', None), ('/api/status', 'GET', None),
                                   ('/x', 'GET', None), ('/api/status', 'POST', None), ('/', 'GET', 'evil:1'),
                                   ('/', 'HEAD', None)):
            with self.subTest(path=path, method=method, host=host):
                _, headers, _ = self.request(path, method, host)
                self.assertIn("default-src 'none'", headers['Content-Security-Policy'])
                self.assertIn("frame-ancestors 'none'", headers['Content-Security-Policy'])
                self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')
                self.assertEqual(headers['Cache-Control'], 'no-store')
                self.assertEqual(headers['Referrer-Policy'], 'no-referrer')

    def test_status_has_no_lesson_text_key_or_address_and_is_read_only(self):
        before = (self.bob.folder / 'peer.sqlite3').read_bytes()
        status, _, body = self.request('/api/status')
        self.assertEqual(status, 200)
        report = json.loads(body)
        self.assertEqual(report['machine']['name'], 'bob')
        self.assertEqual(report['members'][0]['name'], 'alice')
        self.assertNotIn(b'never reach the page', body)
        self.assertNotIn(b'PRIVATE', body)
        self.assertNotIn(b'127.0.0.1', body)
        self.assertEqual((self.bob.folder / 'peer.sqlite3').read_bytes(), before)
        self.assertIn("mode=ro", (ROOT / 'peernode' / 'status.py').read_text(encoding='utf-8'))

    def test_page_has_no_form_and_script_writes_text_only(self):
        page = (ROOT / 'peernode/web/status.html').read_text(encoding='utf-8')
        self.assertIsNone(re.search(r'<(form|input|textarea|select)\b', page, re.I))
        script = (ROOT / 'peernode/web/status.js').read_text(encoding='utf-8')
        for word in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'setInterval', 'setTimeout'):
            self.assertNotIn(word, script)
        self.assertIn('textContent', script)
        self.assertIn('fetch("/api/status"', script)


if __name__ == '__main__':
    unittest.main()
