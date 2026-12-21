"""A chat server with the browser switch on and the fake CLI: sends read line by line, cards answered by a policy."""
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

import claude_fixture as fc
import peer_fixture as fixture
from peernode import assistant, chat, node as nodes

ROOT = Path(__file__).resolve().parents[1]
CHROME = [sys.executable, '-I', '-B', str(Path(__file__).resolve().parent / 'fake_chrome.py')]
NAV = 'mcp__claude-in-chrome__navigate'


def tool_use(ident, name, tool_input, parent=None):
    """A complete assistant event holding one tool_use block (what the approval is matched to)."""
    return {'type': 'assistant', 'parent_tool_use_id': parent,
            'message': {'content': [{'type': 'tool_use', 'id': ident, 'name': name, 'input': tool_input}]}}


def tool_result(ident, error=None, text='done'):
    item = {'type': 'tool_result', 'tool_use_id': ident, 'content': text}
    if error is not None:
        item['is_error'] = error
    return {'type': 'user', 'message': {'content': [item]}}


def approve(ident, name=NAV, tool_input=None):
    return {'approve': {'tool_name': name, 'input': {'url': 'https://example.com'} if tool_input is None
                        else tool_input, 'tool_use_id': ident}}


class BrowserCase(unittest.TestCase):
    browser_on = True

    def setUp(self):
        self.net = fixture.Network(self)
        self.alice = self.net.member('alice')
        config = nodes.read_config(self.alice.folder)
        config['assistant'] = {'kind': 'claude', 'path': 'claude', 'version': '2.1.281'}
        config['browser'] = self.browser_on
        nodes.write_config(self.alice.folder, config)
        patcher = patch.object(assistant, 'command', lambda pinned: fc.FAKE_COMMAND)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.server = chat.Server(self.alice.folder, 0, ROOT / 'peernode.py')
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def plan(self, lines, **options):
        environ, record, folder = fc.plan(self, lines, **options)
        self.chrome_log, self.decisions = folder / 'chrome.log', folder / 'decisions.log'
        plan_path = Path(environ['FAKE_CLAUDE_PLAN'])
        data = json.loads(plan_path.read_text(encoding='utf-8'))
        data.update(chrome=CHROME, decisions=str(self.decisions))
        plan_path.write_text(json.dumps(data), encoding='utf-8')
        patcher = patch.dict(os.environ, FAKE_CLAUDE_PLAN=str(plan_path), FAKE_CHROME_LOG=str(self.chrome_log))
        patcher.start()
        self.addCleanup(patcher.stop)
        return record

    def headers(self, page=True):
        headers = {'Host': '127.0.0.1:%d' % self.server.port, 'Content-Type': 'application/json'}
        if page:
            headers.update({chat.KEY_HEADER: self.server.key, 'Origin': 'http://127.0.0.1:%d' % self.server.port})
        return headers

    def post(self, path, body, page=True, headers=None, timeout=60):
        connection = HTTPConnection('127.0.0.1', self.server.port, timeout=timeout)
        connection.request('POST', path, body=json.dumps(body).encode(), headers=headers or self.headers(page))
        response = connection.getresponse()
        answer = response.status, response.read()
        connection.close()
        return answer

    def send(self, policy=lambda item: True, text='open the page'):
        """Streams one send; each card is answered by policy(item) (True, False or None for no answer). Returns the
        stream items."""
        connection = HTTPConnection('127.0.0.1', self.server.port, timeout=120)
        connection.request('POST', '/api/send', body=json.dumps({'session': None, 'text': text}).encode(),
                           headers=self.headers())
        response = connection.getresponse()
        items = []
        while True:
            line = response.readline()
            if not line:
                break
            item = json.loads(line)
            items.append(item)
            if item['t'] == 'approve':
                choice = policy(item)
                if choice is not None:
                    threading.Thread(target=self.post, args=('/api/approve', {
                        'id': item['id'], 'nonce': item['nonce'], 'yes': choice})).start()
        connection.close()
        return items

    def chrome_calls(self):
        if not self.chrome_log.is_file():
            return []
        return [json.loads(line) for line in self.chrome_log.read_text(encoding='utf-8').splitlines() if line]

    def decided(self):
        if not self.decisions.is_file():
            return []
        return [json.loads(line) for line in self.decisions.read_text(encoding='utf-8').splitlines() if line]
