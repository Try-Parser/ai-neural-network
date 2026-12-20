"""`chat`: the chat page on 127.0.0.1 only until Ctrl+C, sessions in chat.sqlite3, answers streamed (section 18.2).

The status page's server rules (loopback, exclusive bind, exact Host check, CSP and headers, textContent only, no
polling), plus an owner key made at each start: printed in the URL fragment, sent by the page as X-Peer-Chat-Key on
every /api/ call and compared in constant time. POST also needs Origin equal to the page origin, JSON and at most
64 KiB. No cookie, no CORS header. At most 4 requests at once, because one streams for minutes.
"""
from contextlib import closing, contextmanager
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import select
import socket
import sqlite3
import threading
import time

from . import assistant, client, lock, pick, settings_page, store, tools, web
from .crypto import PeerError
from .identity import NotInitialized
from .node import Node, read_config
from .screen import Screen

CHAT_STORE = 'chat.sqlite3'
KEY_HEADER = 'X-Peer-Chat-Key'
MAX_BODY, MAX_PROMPT, MAX_ANSWER, MAX_CONTEXT = 64 * 1024, 8000, 64 * 1024, 24000
INIT_FIRST = 'Run init first (Settings).'
MAX_WIRE = 60 * 1024   # A delegated chat as escaped JSON (é and CJK take 6 bytes), under the host's 64 KiB line.
MAX_MESSAGES, MAX_SESSIONS, MAX_FILE = 200, 500, 50 * 1024 * 1024
CONCURRENT = 4
FILES = {'/': ('chat.html', 'text/html; charset=utf-8'), '/chat.js': ('chat.js', 'text/javascript; charset=utf-8'),
         '/chat-render.js': ('chat-render.js', 'text/javascript; charset=utf-8'),
         '/chat-md.js': ('chat-md.js', 'text/javascript; charset=utf-8'),
         '/settings.js': ('settings.js', 'text/javascript; charset=utf-8'),
         '/chat.css': ('chat.css', 'text/css; charset=utf-8')}
SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions(id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
  created REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS messages(session INTEGER NOT NULL, seq INTEGER NOT NULL, role TEXT NOT NULL,
  target TEXT NOT NULL, text TEXT NOT NULL, status TEXT, created REAL NOT NULL, PRIMARY KEY(session, seq));
"""
CUT_NOTE = '\n[The answer was cut at 64 KiB.]'
MAX_SESSION_ID = 2 ** 63 - 1   # The largest SQLite integer; an id outside 1..this is 404, never an overflow.


class Full(Exception):
    pass


@contextmanager
def immediate(db):
    """One write transaction taken at once (a second writer waits for the busy timeout, never reads stale rows)."""
    db.execute('BEGIN IMMEDIATE')
    try:
        yield db
        db.execute('COMMIT')
    except BaseException:
        if db.in_transaction:
            db.execute('ROLLBACK')
        raise


def wire_size(text):
    """Bytes the text takes inside a JSON line written with ensure_ascii (the prompt request line)."""
    return len(json.dumps(text)) - 2


class Sessions:
    """The owner's chats on this machine only: WAL, secure_delete on, caps checked before every send."""

    def __init__(self, folder):
        self.path = Path(folder) / CHAT_STORE

    def connect(self):
        db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA secure_delete=ON')
        for statement in filter(str.strip, SCHEMA.split(';')):
            db.execute(statement)
        return db

    def size(self):
        return sum(path.stat().st_size for path in (self.path, Path(str(self.path) + '-wal')) if path.exists())

    def listing(self, db):
        return [dict(row) for row in db.execute(
            'SELECT id, title, updated FROM sessions ORDER BY updated DESC, id DESC')]

    def messages(self, db, session):
        return [dict(row) for row in db.execute('SELECT seq, role, target, text, status, created FROM messages '
                                                'WHERE session=? ORDER BY seq', (session,))]

    def exists(self, db, session):
        return db.execute('SELECT 1 FROM sessions WHERE id=?', (session,)).fetchone() is not None

    def start_send(self, db, session, text, target):
        """Check the caps, create the session when new, store the prompt; returns the session id, or None when the
        session was deleted meanwhile."""
        if self.size() > MAX_FILE:
            raise Full('The chat store passed 50 MB; delete old chats to send again (nothing is deleted for you).')
        with immediate(db):
            now = time.time()
            if session is None:
                if db.execute('SELECT COUNT(*) FROM sessions').fetchone()[0] >= MAX_SESSIONS:
                    raise Full('There are 500 chats; delete old chats to start a new one.')
                session = db.execute('INSERT INTO sessions(title, created, updated) VALUES(?,?,?)',
                                     (' '.join(text.split())[:60], now, now)).lastrowid
            elif db.execute('SELECT COUNT(*) FROM messages WHERE session=?',
                            (session,)).fetchone()[0] + 2 > MAX_MESSAGES:
                raise Full('This chat holds 200 messages; start a new chat.')
            return session if self._add(db, session, 'user', target, text, None) else None

    def add(self, db, session, role, target, text, status):
        """Store one message; nothing when the session was deleted (an answer finishing after Delete is dropped)."""
        with immediate(db):
            return self._add(db, session, role, target, text, status)

    def _add(self, db, session, role, target, text, status):
        now = time.time()   # The next seq and the row in one statement, and only while the session exists.
        inserted = db.execute(
            'INSERT INTO messages(session, seq, role, target, text, status, created) SELECT id, (SELECT '
            'COALESCE(MAX(seq), 0) + 1 FROM messages WHERE session=?), ?, ?, ?, ?, ? FROM sessions WHERE id=?',
            (session, role, target, text, status, now, session)).rowcount
        if inserted:
            db.execute('UPDATE sessions SET updated=? WHERE id=?', (now, session))
        return inserted == 1

    def delete(self, db, session):
        with immediate(db):
            db.execute('DELETE FROM messages WHERE session=?', (session,))
            db.execute('DELETE FROM sessions WHERE id=?', (session,))


def session_id(value):
    """A session id from JSON or the address: an int (never a bool) in 1..MAX_SESSION_ID, else None."""
    if isinstance(value, str):
        value = int(value) if value.isascii() and value.isdigit() and len(value) <= 19 else None
    return value if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= MAX_SESSION_ID else None


def label(message, machine):
    if message['role'] == 'user':
        return 'Owner'
    if message['role'] == 'search':
        return 'Shared lessons found (untrusted data)'
    if message['target'] == 'auto':
        return 'No answer'
    return 'Answer from %s' % (machine if message['target'] == 'local' else message['target'])


def context(messages, prompt, machine, wire=False):
    """The new prompt plus earlier turns, newest kept first, at most 24,000 characters, answers labelled; for a member
    (wire) also at most MAX_WIRE bytes as escaped JSON."""
    tail = 'New prompt:\n' + prompt
    head = 'Earlier in this chat (oldest first; each answer names the machine that wrote it):\n'
    room, kept = MAX_CONTEXT - len(tail) - len(head) - 2, []
    wire_room = MAX_WIRE - wire_size(tail) - wire_size(head) - 2
    for message in reversed(messages):
        part = '%s: %s\n' % (label(message, machine), message['text'])
        cost = wire_size(part) if wire else 0
        if len(part) > room or cost > wire_room:
            break
        kept.append(part)
        room, wire_room = room - len(part), wire_room - cost
    return (head + ''.join(reversed(kept)) + '\n' + tail) if kept else tail


class Server(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True

    def __init__(self, folder, port, script):
        self.folder, self.script, self.key = Path(folder), script, secrets.token_urlsafe(32)
        self.sessions, self.slots = Sessions(folder), threading.BoundedSemaphore(CONCURRENT)
        self.run = None   # The local run going now (one per machine), ended when this server closes.
        super().__init__((web.HOST, port), Handler, bind_and_activate=False)
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            self.server_bind()
            self.server_activate()
        except OSError:
            self.server_close()
            raise
        self.port = self.server_address[1]
        self.hosts = {'127.0.0.1:%d' % self.port, 'localhost:%d' % self.port}
        with closing(self.sessions.connect()):
            pass

    def server_close(self):
        """Ctrl+C or a stop: the running assistant (CLI and MCP server) ends with the page, never left behind."""
        run = self.run
        if run is not None:
            run.stop()
        super().server_close()

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):   # A fifth request at once: 503, never queued.
            head = ['HTTP/1.0 503 Service Unavailable', 'Content-Length: 0', 'Connection: close']
            head += ['%s: %s' % pair for pair in web.HEADERS.items()]
            try:
                request.sendall(('\r\n'.join(head) + '\r\n\r\n').encode('ascii'))
            except OSError:
                pass
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    timeout = 5
    server_version = 'peer-node'
    sys_version = ''

    def log_message(self, *args):
        pass   # Nothing about local callers is written anywhere.

    def answer(self, code, body=b'', kind='text/plain; charset=utf-8'):
        self.send_response(code)
        for name, value in web.HEADERS.items():
            self.send_header(name, value)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def send_error(self, code, message=None, explain=None):
        """The stdlib's own error answers get the page headers too; an unknown method (HEAD included) is 405."""
        self.close_connection = True
        if code == 501:
            return self.refuse()
        self.answer(code, ('%d %s' % (code, message or '')).strip().encode('ascii', 'replace'))

    def json(self, code, value):
        self.answer(code, json.dumps(value, ensure_ascii=True).encode('ascii'), 'application/json')

    def checked(self, post=False):
        host = self.headers.get('Host')
        if host not in self.server.hosts:
            self.answer(421, b'Misdirected request')
            return False
        origin = self.headers.get('Origin')
        if (post and origin is None) or (origin is not None and origin != 'http://' + host):
            self.answer(403, b'Forbidden')
            return False
        return True

    def owner(self):
        given = self.headers.get(KEY_HEADER, '')
        if not hmac.compare_digest(given.encode('ascii', 'replace'), self.server.key.encode('ascii')):
            self.json(401, {'error': 'Start chat again and open the new address it prints.'})
            return False
        return True

    def do_GET(self):
        if not self.checked():
            return
        path = self.path.split('?', 1)[0]
        if path in FILES:
            name, kind = FILES[path]
            return self.answer(200, (web.ASSETS / name).read_bytes(), kind)
        if not path.startswith('/api/'):
            return self.answer(404, b'Not found')
        if not self.owner():
            return
        sessions = self.server.sessions
        if path == '/api/state':
            return self.json(200, self.state())
        if path == '/api/settings':   # The Settings view (section 20); its actions are POSTs below.
            return self.json(200, settings_page.state(self.server.folder))
        with closing(sessions.connect()) as db:
            if path == '/api/sessions':
                return self.json(200, {'sessions': sessions.listing(db)})
            number = session_id(path[len('/api/sessions/'):]) if path.startswith('/api/sessions/') else None
            if number is not None and sessions.exists(db, number):
                row = db.execute('SELECT id, title FROM sessions WHERE id=?', (number,)).fetchone()
                machine = Node(self.server.folder).name or 'this machine'
                messages = [dict(item, label=label(item, machine)) for item in sessions.messages(db, number)]
                return self.json(200, {'id': row['id'], 'title': row['title'], 'messages': messages})
        self.answer(404, b'Not found')

    def do_POST(self):
        raw, refused = web.read_body(self, MAX_BODY)   # Before any answer, refusals included.
        if raw is None and refused is None:
            return
        if not self.checked(post=True) or not self.owner():
            return
        path = self.path.split('?', 1)[0]
        if path not in ('/api/send', '/api/delete') and path not in settings_page.ROUTES:
            return self.answer(404, b'Not found')
        if self.headers.get('Content-Type', '').split(';')[0].strip().lower() != 'application/json':
            return self.json(400, {'error': 'JSON only.'})
        if refused is not None:
            return self.json(refused, {'error': 'Content-Length is required.' if refused == 400 else 'At most 64 KiB.'})
        try:
            body = json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, ValueError, RecursionError):
            return self.json(400, {'error': 'Not JSON.'})
        if not isinstance(body, dict):
            return self.json(400, {'error': 'Not a JSON object.'})
        if path in settings_page.ROUTES:
            return self.json(*settings_page.post(self.server.folder, path, body))
        if path == '/api/delete':
            return self.delete(body)
        return self.send(body)

    def refuse(self):
        if self.checked():
            self.answer(405, b'Method not allowed')

    do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = refuse

    def state(self):
        """The machine's name and assistant; who answers a send is picked per send (pick.py), never by the page."""
        config = read_config(self.server.folder)   # A folder with no key yet still opens the page (Settings names it).
        return {'machine': config.get('name') or '', 'assistant': (config.get('assistant') or {}).get('kind') or 'none'}

    def delete(self, body):
        session = body.get('session')
        if not isinstance(session, int) or isinstance(session, bool):
            return self.json(400, {'error': 'session is a number.'})
        if session_id(session) is None:
            return self.answer(404, b'Not found')
        with closing(self.server.sessions.connect()) as db:
            self.server.sessions.delete(db, session)
        self.json(200, {'deleted': session})

    def gone(self):
        """The 1 s readability check: the page's Stop aborts the fetch, which closes this socket."""
        try:
            if not select.select([self.connection], [], [], 0)[0]:
                return False
            return self.connection.recv(1, socket.MSG_PEEK) == b''
        except (OSError, ValueError):
            return True

    def send(self, body):
        session, text = body.get('session'), body.get('text')
        if 'target' in body:   # An older page: the machine that answers is picked here, never named by the page.
            return self.json(400, {'error': 'The machine that answers is picked for you; reload the page.'})
        if (session is not None and (not isinstance(session, int) or isinstance(session, bool))) or set(body) - {
                'session', 'text'} or not isinstance(text, str) or not text.strip() or len(text) > MAX_PROMPT:
            return self.json(400, {'error': 'A prompt is 1 to 8,000 characters.'})
        try:
            member, sessions = Node(self.server.folder), self.server.sessions
        except PeerError as error:   # No key yet, or an unreadable config.json: nothing is stored or sent.
            return self.json(400, {'error': INIT_FIRST if isinstance(error, NotInitialized) else str(error)})
        if session is not None and session_id(session) is None:
            return self.answer(404, b'Not found')
        try:
            with closing(sessions.connect()) as db:
                if session is not None and not sessions.exists(db, session):
                    return self.answer(404, b'Not found')
                earlier = sessions.messages(db, session) if session is not None else []
                session = sessions.start_send(db, session, text, 'auto')
        except Full as error:
            return self.json(409, {'error': str(error)})
        except sqlite3.Error:
            return self.json(503, {'error': 'The chat store is busy or unreadable; try again in a moment.'})
        if session is None:
            return self.answer(404, b'Not found')
        self.send_response(200)
        for name, value in web.HEADERS.items():
            self.send_header(name, value)
        self.send_header('Content-Type', 'application/x-ndjson')
        self.end_headers()
        parts, gone = [], []

        def emit(item):
            if gone:
                return
            try:
                self.wfile.write(json.dumps(item, ensure_ascii=True).encode('ascii') + b'\n')
                self.wfile.flush()
            except OSError:
                gone.append(True)   # The page went away (its Stop aborts the fetch): the run is stopped.

        def on_text(chunk):
            parts.append(chunk)
            emit({'t': 'text', 'd': chunk})

        def stopped():
            if not gone and self.gone():
                gone.append(True)
            return bool(gone)

        answered = []   # The target of the attempt that wrote the first text; a row with no text stays 'auto'.

        def attempt(target, member_line=False):   # A member's machine line went out before its attempt began.
            def on(chunk):
                if chunk and not parts:
                    answered.append(target)
                    if not member_line:
                        emit({'t': 'machine', 'name': machine})
                if chunk:
                    on_text(chunk)
            return on

        status, until, role, target, machine = 'failed', None, 'assistant', 'auto', member.name or 'this machine'
        end = time.monotonic() + client.PROMPT_DEADLINE   # One deadline for the whole send, not one per member.
        try:
            emit({'t': 'session', 'id': session})
            done, exchanged, wired = False, False, wire_size(context([], text, '')) <= MAX_WIRE
            if pick.local_ready(member):
                status, until = self.local(member, context(earlier, text, machine), attempt('local'), stopped,
                                           lambda name: emit({'t': 'asked', 'name': name}))
                done = bool(parts) or status not in pick.SKIPPED
            if not done and not stopped() and wired:
                found, exchanged = pick.members(member)
                for name in found:
                    left, until = end - time.monotonic(), None
                    if left <= 0:   # The send's deadline passed: no other member is tried, no search either.
                        status, done = 'failed', True
                        break
                    emit({'t': 'machine', 'name': name})   # Named before it reads the chat, even if it answers busy.
                    status = client.prompt(member, name, context(earlier, text, machine, wire=True),
                                           attempt(name, True), stopped=stopped, deadline_seconds=left)
                    done = bool(parts) or status not in pick.SKIPPED
                    if done or stopped():
                        break
            if not done and not stopped():   # No machine answered: what the network knows instead.
                role, status, until = 'search', 'ok', None
                answered[:] = ['search']
                emit({'t': 'search'})
                found = tools.Tools(member, lambda: Screen(member.config), exchange=not exchanged).ask_peers(
                    text[:200])[0]
                on_text((pick.NO_MACHINE if wired else pick.TOO_LONG) + pick.search_text(found))
            elif status == 'limited' and answered and answered[0] != 'local':
                with closing(member.open()) as db:
                    until = store.offers(db).get(answered[0], {}).get('until') or None
        except (OSError, PeerError, sqlite3.Error, store.StoreError):
            status = 'failed'   # The stream still ends with a done line and the answer row.
        if gone:
            status = 'stopped'
        target = answered[0] if answered else target
        answer = ''.join(parts)
        if len(answer) >= MAX_ANSWER:
            emit({'t': 'text', 'd': CUT_NOTE})   # The page shows the note live, as the stored answer has it.
            answer = answer[:MAX_ANSWER] + CUT_NOTE
        try:
            with closing(sessions.connect()) as db:
                sessions.add(db, session, role, target, answer, status)
        except sqlite3.Error:
            pass
        emit({'t': 'done', 'status': status, **({'until': until} if until else {})})

    def local(self, member, prompt, on_text, stopped, on_asked=None):
        """This machine's Claude Code as the owner runs it himself (section 18.3a), one run at a time per machine (shared
        with delegated prompts, which stay locked down in server.py)."""
        found = member.config.get('assistant') or {}
        if found.get('kind') != 'claude':
            return 'off', None
        with lock.try_hold(member.folder / assistant.RUN_LOCK, tries=3) as held:
            if not held:
                return 'busy', None
            run = assistant.OwnRun(assistant.command(found), assistant.mcp_command(
                self.server.script, member.folder, plain=True), prompt, on_asked=on_asked)
            self.server.run, sent = run, 0
            try:
                with closing(run.events(stopped=stopped)) as chunks:
                    for chunk in chunks:
                        piece = chunk[:MAX_ANSWER - sent]
                        on_text(piece)
                        sent += len(piece)
                        if sent >= MAX_ANSWER:
                            return 'ok', None   # Cut at 64 KiB like a host's answer; closing the run stops it.
            finally:
                self.server.run = None
            if run.status == 'limited' and (member.folder / 'peer.sqlite3').is_file():
                with closing(member.open()) as db:
                    store.mark_limited(db, run.until)
            return run.status, run.until


def serve(folder, port, script, out=print, open_page=False):
    assistant.exit_on_stop_signals()   # A closed terminal (SIGHUP) or kill (SIGTERM) still runs the finally below.
    server = Server(folder, port, script)
    address = 'http://127.0.0.1:%d/#k=%s' % (server.port, server.key)
    out('Chat page: %s\n(Ctrl+C stops it; close the tab when it stops.)' % address, flush=True)
    try:
        if open_page:   # The socket already listens; the key goes only to the browser, never to a file or log.
            web.open_in_browser(address, out)
        server.serve_forever(poll_interval=5)   # The stdlib loop wakes every 5 s to see a stop request.
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
