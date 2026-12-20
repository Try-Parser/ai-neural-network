"""Settings tests: a chat page server on one data folder, requests with or without the key, Host and Origin."""
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import threading
from unittest.mock import patch

from peernode import chat
from test_service import Runner

ROOT = Path(__file__).resolve().parents[1]


class Page:
    def __init__(self, test_case, folder):
        Path(folder).mkdir(parents=True, exist_ok=True)
        self.server = chat.Server(folder, 0, ROOT / 'peernode.py')
        self.port, self.key = self.server.port, self.server.key
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        test_case.addCleanup(self.server.server_close)
        test_case.addCleanup(self.server.shutdown)

    def request(self, path, body=None, key=True, host=None, origin=True, raw=None):
        connection = HTTPConnection('127.0.0.1', self.port, timeout=60)
        method = 'POST' if body is not None or raw is not None else 'GET'
        connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        connection.putheader('Host', host or '127.0.0.1:%d' % self.port)
        if key:
            connection.putheader(chat.KEY_HEADER, self.key if key is True else key)
        if method == 'POST':
            if origin:
                connection.putheader('Origin', 'http://127.0.0.1:%d' % self.port if origin is True else origin)
            data = raw if raw is not None else json.dumps(body).encode()
            connection.putheader('Content-Type', 'application/json')
            connection.putheader('Content-Length', str(len(data)))
            connection.endheaders(data)
        else:
            connection.endheaders()
        response = connection.getresponse()
        data = response.read()
        connection.close()
        return response.status, data

    def post(self, action, body):
        status, data = self.request('/api/settings/' + action, body)
        return status, json.loads(data.decode('ascii'))

    def state(self):
        status, data = self.request('/api/settings')
        assert status == 200, data
        return json.loads(data.decode('ascii'))


def no_service(test_case, base):
    """A recording runner for the service manager (no task, unit or agent is ever registered) and a scratch home."""
    runner = Runner()
    home = Path(base) / 'home'
    for patcher in (patch('peernode.service.run_command', runner),
                    patch.dict(os.environ, {'HOME': str(home), 'USERPROFILE': str(home)})):
        patcher.start()
        test_case.addCleanup(patcher.stop)
    return runner
