"""`status --web`: the status report as a page on 127.0.0.1 only, until Ctrl+C (no service, no token, no form).

One thread, 5 s socket timeout per request, GET and HEAD only, an exact Host check and an Origin check (DNS
rebinding and cross-site reads), a strict CSP; the store is opened read-only and the page never polls.
"""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import socket
import sys
import webbrowser

from . import status

ASSETS = Path(__file__).resolve().parent / 'web'
FILES = {'/': ('status.html', 'text/html; charset=utf-8'), '/status.js': ('status.js', 'text/javascript; charset=utf-8'),
         '/network-map.js': ('network-map.js', 'text/javascript; charset=utf-8'),
         '/status.css': ('status.css', 'text/css; charset=utf-8')}
HEADERS = {
    'Content-Security-Policy': ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
                                "img-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"),
    'X-Content-Type-Options': 'nosniff', 'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'}
HOST = '127.0.0.1'


class Server(HTTPServer):
    allow_reuse_address = False   # A port another socket holds fails; nothing else is tried.

    def __init__(self, folder, port):
        self.folder = Path(folder)
        super().__init__((HOST, port), Handler, bind_and_activate=False)
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):   # Windows: no other socket may bind this port while it runs.
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            self.server_bind()
            self.server_activate()
        except OSError:
            self.server_close()
            raise
        self.port = self.server_address[1]
        self.hosts = {'127.0.0.1:%d' % self.port, 'localhost:%d' % self.port}
        self.origins = {'http://' + host for host in self.hosts}


class Handler(BaseHTTPRequestHandler):
    timeout = 5
    server_version = 'peer-node'
    sys_version = ''

    def log_message(self, *args):
        pass   # Nothing about local callers is written anywhere.

    def answer(self, code, body=b'', kind='text/plain; charset=utf-8'):
        self.send_response(code)
        for name, value in HEADERS.items():
            self.send_header(name, value)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def allowed(self):
        if self.headers.get('Host') not in self.server.hosts:
            self.answer(421, b'Misdirected request')
            return False
        origin = self.headers.get('Origin')
        if origin is not None and origin not in self.server.origins:
            self.answer(403, b'Forbidden')
            return False
        return True

    def do_GET(self):
        if not self.allowed():
            return
        path = self.path.split('?', 1)[0]
        if path == '/api/status':
            report = status.report(self.server.folder)
            self.answer(200, json.dumps(report, ensure_ascii=True).encode('ascii'), 'application/json')
        elif path in FILES:
            name, kind = FILES[path]
            self.answer(200, (ASSETS / name).read_bytes(), kind)
        else:
            self.answer(404, b'Not found')

    do_HEAD = do_GET

    def refuse(self):
        if self.allowed():
            self.answer(405, b'Method not allowed')

    do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = refuse


def read_body(handler, limit, drop_up_to=1024 * 1024):
    """(body, refusal) read before any answer: a refusal sent while the body is unread makes Windows reset the
    connection, and the client loses the answer. refusal is 400 without a Content-Length and 413 over limit (a body
    up to drop_up_to bytes is read and dropped, a larger one closes the connection after the answer); (None, None)
    when the read failed and nothing should be answered."""
    try:
        length = int(handler.headers.get('Content-Length', ''))
    except ValueError:
        handler.close_connection = True
        return None, 400
    try:
        if 0 <= length <= limit:
            return handler.rfile.read(length), None
        if limit < length <= drop_up_to:
            while length > 0:
                chunk = handler.rfile.read(min(length, 65536))
                if not chunk:
                    break
                length -= len(chunk)
        else:
            handler.close_connection = True
    except OSError:
        handler.close_connection = True
        return None, None
    return None, 413


def serve(folder, port, out=print):
    server = Server(folder, port)
    out('Status page: http://127.0.0.1:%d/  (Ctrl+C stops it)' % server.port, flush=True)
    try:
        server.serve_forever(poll_interval=5)   # The stdlib loop wakes every 5 s to see a stop request.
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def open_in_browser(address, out):
    """Only where a window can open: on a Linux server or over SSH the stdlib would start a text browser in this
    terminal (lynx, w3m) and wait for it, so the page would never start."""
    shown = False
    if sys.platform in ('win32', 'darwin') or os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY'):
        try:
            shown = webbrowser.open(address)
        except Exception:   # No error text is printed: it could repeat the address.
            shown = False
    if not shown:
        out('Could not open a browser here: open the address above yourself.', flush=True)
