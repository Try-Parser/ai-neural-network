"""Shared helpers for tests of the api connector: a fake Chat Completions server (plain or TLS under a test CA) that
plays documented stream shapes, and a light node with a few shared lessons in its cache."""
from contextlib import closing
import json
import os
from pathlib import Path
import select
import socket
import ssl
import tempfile
import threading
import time
from unittest.mock import patch

import peer_fixture as fixture
from peernode import api_wire, node as nodes, store
from peernode.crypto import OpenSSL, find_openssl

HOST = 'models.example.test'   # The hosted name of the tests; it resolves to this computer only while patched.
OTHER = 'other.example.test'   # Resolves the same way; the server's certificate does not name it.
KEY = 'test-key-0123456789'
LEAF = ('[v3]\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\n'
        'subjectAltName=DNS:%s\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n' % HOST)
CURVE = ('-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1')


def delta(content=None, calls=None, finish=None, **extra):
    """One streamed chunk as documented: choices[0].delta with content or tool_calls, and finish_reason."""
    part = {**({} if content is None else {'content': content}), **({} if calls is None else {'tool_calls': calls})}
    return {'id': 'chunk', 'object': 'chat.completion.chunk', 'model': 'test-model',
            'choices': [{'index': 0, 'delta': part, 'finish_reason': finish}], **extra}


def call(name=None, arguments='', index=0, number='call_a', **extra):
    """One item of delta.tool_calls; None leaves a member out."""
    function = {**({} if name is None else {'name': name}), 'arguments': arguments}
    return {**({} if index is None else {'index': index}), **({} if number is None else {'id': number}),
            **({'type': 'function'} if name else {}), 'function': function, **extra}


def search(query='steps', **options):
    return delta(calls=[call('ask_peers', json.dumps({'query': query}), **options)])


def stream(*items, done=True):
    """The body of an event stream; a str item is a raw line."""
    lines = [item if isinstance(item, str) else 'data: ' + json.dumps(item) for item in items]
    return ('\n\n'.join(lines + (['data: [DONE]'] if done else [])) + '\n\n').encode('utf-8')


def words(text='Answer.'):
    return stream(delta(text), delta(finish='stop'))


def reply(status=200, body=b'', headers=(), kind='text/event-stream'):
    """A whole HTTP answer that ends by closing the connection."""
    head = ['HTTP/1.1 %d Test' % status, 'Content-Type: ' + kind, 'Connection: close', *headers]
    return ('\r\n'.join(head) + '\r\n\r\n').encode('ascii') + body


def refused(status, code=None, kind=None, headers=(), message='Incorrect key %s given.' % KEY):
    body = json.dumps({'error': {'message': message, 'type': kind, 'code': code}}).encode()
    return reply(status, body, headers, 'application/json')


HEAD = reply()   # The headers of a stream whose body follows, or never does.


class Hold:
    """After the bytes before it the server sends nothing more and waits for the client to close."""


def make_certificates(folder):
    """(CA file, chain file) of a throwaway CA and a server certificate for HOST."""
    folder = Path(folder)
    tool = OpenSSL(find_openssl(), folder)
    tool.run('req', '-x509', *CURVE, '-nodes', '-days', '30', '-subj', '/CN=test CA', '-addext',
             'basicConstraints=critical,CA:TRUE,pathlen:0', '-addext', 'keyUsage=critical,keyCertSign',
             '-keyout', folder / 'ca.key', '-out', folder / 'ca.crt')
    tool.run('req', '-new', *CURVE, '-nodes', '-subj', '/CN=' + HOST, '-keyout', folder / 'leaf.key',
             '-out', folder / 'leaf.csr')
    with tool.temp(LEAF) as extensions:
        tool.run('x509', '-req', '-in', folder / 'leaf.csr', '-CA', folder / 'ca.crt', '-CAkey', folder / 'ca.key',
                 '-days', '30', '-set_serial', '7', '-extfile', extensions, '-extensions', 'v3',
                 '-out', folder / 'leaf.crt')
    (folder / 'chain.pem').write_bytes((folder / 'leaf.key').read_bytes() + (folder / 'leaf.crt').read_bytes())
    return folder / 'ca.crt', folder / 'chain.pem'


class ModelServer:
    """Plays one item of `plays` per connection: bytes, or a list of bytes, Hold, seconds to wait and callables."""

    def __init__(self, test_case, *plays, chain=None):
        self.plays, self.requests, self.closed, self.connections = list(plays), [], threading.Event(), 0
        self.context = None
        if chain:
            self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            self.context.load_cert_chain(chain)
        self.listener = socket.create_server(('127.0.0.1', 0))
        self.port, self.url = self.listener.getsockname()[1], None
        self.url = 'https://%s:%d/v1' % (HOST, self.port) if chain else 'http://127.0.0.1:%d/v1' % self.port
        self.accepting = threading.Thread(target=self._accept, daemon=True)
        self.accepting.start()
        test_case.addCleanup(self.down)

    def down(self):
        """The server is gone when this returns. On Linux a close alone does not wake the blocked accept, which would
        still answer one more connection."""
        try:
            self.listener.shutdown(socket.SHUT_RDWR)
        except OSError:   # Windows refuses it for a listener, and there the close wakes the accept.
            pass
        self.listener.close()
        self.accepting.join(5)

    @property
    def bodies(self):
        return [json.loads(body) for _, _, body in self.requests]

    def _accept(self):
        while True:
            try:
                sock, _ = self.listener.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self._serve, args=(sock, self.connections - 1), daemon=True).start()

    def _serve(self, sock, number):
        try:
            sock.settimeout(30)
            if self.context:
                sock = self.context.wrap_socket(sock, server_side=True)
            data = b''
            while b'\r\n\r\n' not in data:
                piece = sock.recv(65536)
                if not piece:
                    return
                data += piece
            head, body = data.split(b'\r\n\r\n', 1)
            lines = head.decode('latin-1').split('\r\n')
            headers = {name.lower(): value for name, value in (line.split(': ', 1) for line in lines[1:])}
            while len(body) < int(headers.get('content-length', 0)):
                body += sock.recv(65536)
            self.requests.append((lines[0], headers, body))
            play = self.plays[number] if number < len(self.plays) else refused(500)
            for item in play if isinstance(play, list) else [play]:
                if item is Hold:
                    self._until_closed(sock)
                elif isinstance(item, (int, float)):
                    time.sleep(item)
                elif callable(item):
                    item()
                else:
                    sock.sendall(item)
        except OSError:
            pass
        finally:
            sock.close()
            self.closed.set()

    @staticmethod
    def _until_closed(sock):
        end = time.monotonic() + 30
        while time.monotonic() < end:
            if select.select([sock], [], [], 0.05)[0] and not sock.recv(1):
                return


def resolve_test_host(test_case, ca=None):
    """HOST and OTHER open 127.0.0.1 and the default TLS context also trusts the test CA; verification stays on."""
    real = socket.create_connection

    def connect(address, *args, **options):
        return real(('127.0.0.1', address[1]) if address[0] in (HOST, OTHER) else address, *args, **options)

    patchers = [patch.object(socket, 'create_connection', connect)]
    if ca:
        patchers.append(patch.dict(os.environ, SSL_CERT_FILE=str(ca)))
    for patcher in patchers:
        patcher.start()
        test_case.addCleanup(patcher.stop)


def light_node(test_case, lessons=('Take small steps.',), **config):
    """An initialised node that joined no network (no OpenSSL call), with lessons of another member in its cache."""
    temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    test_case.addCleanup(temp.cleanup)
    nodes.write_config(temp.name, {'openssl': {'path': 'openssl'}, 'name': 'alice', **config})
    node = nodes.Node(temp.name)
    with closing(node.open()) as db, store.transaction(db):
        for number, text in enumerate(lessons, 1):
            store.insert(db, 'bob', number, '%064d' % number, store.ZERO, 'lesson', {'topic': 'work', 'text': text},
                         'sig', 'fp', 'fp', False, time.time())
    return node


def entry(url, model='test-model', **more):
    return {'kind': 'api', 'url': url, 'model': model, **more}


def store_key(folder, url, key=KEY):
    """The key file as write_key leaves it, without the folder permission step (identity has its own tests)."""
    path = Path(folder) / api_wire.KEY_FILE
    path.write_text(json.dumps({'origin': api_wire.origin(api_wire.parse_url(url)), 'key': key}), encoding='ascii')


ROOT = fixture.ROOT
