"""`chat`: the chat page on 127.0.0.1 only until Ctrl+C, sessions in chat.sqlite3, answers streamed (section 18.2).

The status page's server rules (loopback, exclusive bind, exact Host check, CSP and headers, textContent only, no
polling), plus an owner key made at each start: printed in the URL fragment, sent by the page as X-Peer-Chat-Key on
every /api/ call and compared in constant time. POST also needs Origin equal to the page origin, JSON and at most
64 KiB. No cookie, no CORS header. At most 4 requests at once, because one streams for minutes, plus one reserved
lane each for a browser step approval and the page's answer to it (section 21, approval.py), plus 4 for the pages' own
files: /network and the way back from it load beside a streaming answer.
"""
from contextlib import closing
import errno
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

from . import (approval, assistant, browser, client, lock, pick, providers, settings_page, status, store, steps, tools,
               web)
from .crypto import PeerError
from .identity import NotInitialized
from .node import Node, read_config
from .screen import Screen
from .chat_store import (CHAT_STORE, MAX_SESSION_ID, Refused, Sessions, WRITTEN_HERE, immediate,  # noqa: F401
                         session_id)

KEY_HEADER = 'X-Peer-Chat-Key'
MAX_BODY, MAX_PROMPT, MAX_ANSWER, MAX_CONTEXT = 64 * 1024, 8000, 64 * 1024, 24000
INIT_FIRST = 'Run init first (Settings).'
MAX_WIRE = 60 * 1024   # A delegated chat as escaped JSON (é and CJK take 6 bytes), under the host's 64 KiB line.
CONCURRENT = 4
FILES = {'/': ('chat.html', 'text/html; charset=utf-8'), '/chat.js': ('chat.js', 'text/javascript; charset=utf-8'),
         '/chat-render.js': ('chat-render.js', 'text/javascript; charset=utf-8'),
         '/chat-md.js': ('chat-md.js', 'text/javascript; charset=utf-8'),
         '/settings.js': ('settings.js', 'text/javascript; charset=utf-8'),
         '/chat.css': ('chat.css', 'text/css; charset=utf-8'),   # The status page, here at /network on the same address:
         **{'/network' if path == '/' else path: entry for path, entry in web.FILES.items()}}
CUT_NOTE = '\n[The answer was cut at 64 KiB.]'
BUSY_HERE = 'This computer is busy with another prompt; try again when it ends.'
CHANGED = 'The assistant was changed while this prompt waited. ' + WRITTEN_HERE

PORT_TAKEN = ('The chat page was not started: port %d on this computer is in use or not allowed. If the chat page is '
              'already running, use its browser tab, or open the address its own window shows. If you closed it just now, '
              'wait a minute and try again; or give another --port.')


def whole(text):
    """The text with every lone half of a surrogate pair as `?`: the chat store and an assistant take valid text only."""
    return text.encode('utf-8', 'replace').decode('utf-8')


def wire_size(text):
    """Bytes the text takes inside a JSON line written with ensure_ascii (the prompt request line)."""
    return len(json.dumps(text)) - 2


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
        self.sessions, self.slots = Sessions(folder), threading.BoundedSemaphore(2 * CONCURRENT + 2)
        self.lanes = {approval.APPROVAL_PATH: threading.BoundedSemaphore(1),   # Outside the 4 chat slots.
                      approval.APPROVE_PATH: threading.BoundedSemaphore(1), None: threading.BoundedSemaphore(CONCURRENT),
                      'files': threading.BoundedSemaphore(CONCURRENT)}
        self.run = None   # The local run going now (one per machine), ended when this server closes.
        self.broker = None   # Its browser step approvals, when the browser switch is on.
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
        if not self.slots.acquire(blocking=False):   # One connection too many: 503, never queued.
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

    def parse_request(self):
        """Each request takes its lane: the two approval routes their own, a page file one of the 4 for files,
        everything else one of the 4 chat slots (a fifth at once is 503, never queued)."""
        self.lane = None
        if not super().parse_request():
            return False
        path = self.path.split('?', 1)[0]
        name = path if self.command == 'POST' else 'files' if path in FILES else None
        lane = self.server.lanes.get(name) or self.server.lanes[None]
        if not lane.acquire(blocking=False):
            self.close_connection = True
            self.answer(503, b'Busy')
            return False
        self.lane = lane
        return True

    def finish(self):
        try:
            super().finish()
        finally:
            self.free_lane()

    def free_lane(self):
        if getattr(self, 'lane', None) is not None:
            self.lane.release()
            self.lane = None

    def answer(self, code, body=b'', kind='text/plain; charset=utf-8'):
        self.free_lane()   # Free before the caller can read the answer: its next request (one approval) finds it free.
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
        if path == '/api/status':   # The report of `status --web`, for /network: counts only, read-only.
            return self.json(200, status.report(self.server.folder))
        if path == '/api/settings':   # The Settings view (section 20); its actions are POSTs below.
            return self.json(*settings_page.view(self.server.folder))
        with closing(sessions.connect()) as db:
            if path == '/api/sessions':
                return self.json(200, {'sessions': sessions.listing(db)})
            number = session_id(path[len('/api/sessions/'):]) if path.startswith('/api/sessions/') else None
            if number is not None and sessions.exists(db, number):
                row = db.execute('SELECT id, title, local FROM sessions WHERE id=?', (number,)).fetchone()
                machine = Node(self.server.folder).name or 'this machine'
                messages = [dict(item, label=label(item, machine)) for item in sessions.messages(db, number)]
                return self.json(200, {'id': row['id'], 'title': row['title'], 'local': bool(row['local']),
                                       'messages': messages})
        self.answer(404, b'Not found')

    def do_POST(self):
        raw, refused = web.read_body(self, MAX_BODY)   # Before any answer, refusals included.
        if raw is None and refused is None:
            return
        path = self.path.split('?', 1)[0]
        if path == approval.APPROVAL_PATH:   # The approve tool's request: no page key, no Origin (approval.py).
            return approval.route_approval(self, raw, refused)
        if not self.checked(post=True) or not self.owner():
            return
        if path not in ('/api/send', '/api/delete', approval.APPROVE_PATH) and path not in settings_page.ROUTES:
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
        if path == approval.APPROVE_PATH:
            return approval.route_approve(self, body)
        return self.send(body)

    def refuse(self):
        if self.checked():
            self.answer(405, b'Method not allowed')

    do_HEAD = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = refuse

    def state(self):
        """The machine's name and assistant, whether its own chats never leave this computer and whether other machines
        could get one; who answers a send is picked per send (pick.py), never by the page."""
        config = read_config(self.server.folder)   # A folder with no key yet still opens the page (Settings names it).
        return {'machine': config.get('name') or '', 'assistant': providers.kind(config),
                'assistantLabel': providers.label(config), 'staysHere': providers.stays_here(config),
                'network': status.reach(self.server.folder, config)}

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
                'session', 'text', 'stays'} or not isinstance(text, str) or not text.strip() or len(text) > MAX_PROMPT:
            return self.json(400, {'error': 'A prompt is 1 to 8,000 characters.'})
        if not isinstance(body.get('stays', False), bool):   # What the line under the box said of this prompt.
            return self.json(400, {'error': 'stays is true or false.'})
        text = whole(text)
        try:
            member, sessions = Node(self.server.folder), self.server.sessions
        except PeerError as error:   # No key yet, or an unreadable config.json: nothing is stored or sent.
            return self.json(400, {'error': INIT_FIRST if isinstance(error, NotInitialized) else str(error)})
        if session is not None and session_id(session) is None:
            return self.answer(404, b'Not found')
        keep = providers.stays_here(member.config)   # A model on this computer: the chat goes nowhere else, ever.
        try:
            with closing(sessions.connect()) as db:
                if session is not None and not sessions.exists(db, session):
                    return self.answer(404, b'Not found')
                earlier = sessions.messages(db, session) if session is not None else []
                session = sessions.start_send(db, session, text, 'auto', keep, body.get('stays', False))
        except Refused as error:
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
        parts, gone, writing = [], [], threading.Lock()

        def emit(item):   # Also called by the approval thread (cards), so one line at a time; False once gone.
            with writing:
                if gone:
                    return False
                try:
                    self.wfile.write(json.dumps(item, ensure_ascii=True).encode('ascii') + b'\n')
                    self.wfile.flush()
                except (OSError, ValueError):   # ValueError: the send already ended and closed its response.
                    gone.append(True)   # The page went away (its Stop aborts the fetch): the run is stopped.
                return not gone

        def on_text(chunk):
            chunk = whole(chunk)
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
            if keep or pick.local_ready(member):
                status, until = self.local(member, context(earlier, text, machine), attempt('local'), stopped,
                                           lambda name: emit({'t': 'asked', 'name': name}), emit, keep)
                if keep and status in pick.SKIPPED:
                    status, until = 'failed', None
                done = keep or bool(parts) or status not in pick.SKIPPED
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

    def local(self, member, prompt, on_text, stopped, on_asked=None, emit=lambda item: None, keep=False):
        """This machine's own assistant (sections 18.3a and 22.4), one run at a time per machine (shared with delegated
        prompts, which stay locked down in server.py). The configuration is read again under the run lock. With
        `keep` the chat was typed for a model on this computer: a run that is not one any more never starts."""
        def failed(note):
            emit({'t': 'note', 'd': note})
            return 'failed', None

        with lock.try_hold(member.folder / assistant.RUN_LOCK, tries=3) as held:
            if not held:
                return failed(BUSY_HERE) if keep else ('busy', None)
            member = Node(member.folder)
            stays = providers.stays_here(member.config)
            if keep and not stays:
                return failed(CHANGED)
            if not providers.can_answer(member.config):
                return failed(providers.DAMAGED) if stays else ('off', None)
            broker, chrome = self.browser(member, emit)
            run = providers.own_run(member, self.server.script, prompt, chrome, on_asked)
            if broker is not None:
                run.observer, run.on_overlong, run.waited = broker.observe, broker.overlong, broker.waited
                broker.stop = run.stop
            self.server.run, self.server.broker, sent = run, broker, 0
            try:
                with closing(run.events(stopped=stopped)) as chunks:
                    for chunk in chunks:
                        piece = chunk[:MAX_ANSWER - sent]
                        on_text(piece)
                        sent += len(piece)
                        if sent >= MAX_ANSWER:
                            return 'ok', None   # Cut at 64 KiB like a host's answer; closing the run stops it.
            finally:
                self.server.run = self.server.broker = None
                if broker is not None:
                    broker.close()   # A card still waiting ends unanswered: the step did not run.
            if run.until is not None and (member.folder / 'peer.sqlite3').is_file():
                with closing(member.open()) as db:
                    store.mark_limited(db, run.until)
            if broker is not None and broker.reason:   # Stopped by the browser rules, not by the owner's Stop.
                return 'failed', None
            if run.status == 'failed' and getattr(run, 'note', None):   # Only an api run says why.
                return failed(run.note)
            return run.status, run.until if run.status == 'limited' else None

    def browser(self, member, emit):
        """(broker, chrome options) for this run: (None, None) while the browser switch is off (--no-chrome) and for an
        api run, which has no browser tools."""
        if not browser.is_on(member.config) or providers.kind(member.config) == 'api':
            return None, None
        share = member.config.get('share') or {}
        ports = set(steps.DEFAULT_PORTS) | {self.server.port} | ({share['port']} if isinstance(
            share.get('port'), int) else set())
        broker = approval.Broker(member.folder, emit, ports, switch_off=browser.switch_off)
        return broker, {'settings': browser.settings_file(member.folder), 'port': self.server.port}


def serve(folder, port, script, out=print, open_page=False):
    assistant.exit_on_stop_signals()   # A closed terminal (SIGHUP) or kill (SIGTERM) still runs the finally below.
    try:
        server = Server(folder, port, script)
    except OSError as error:
        if error.filename is not None or error.errno not in (errno.EADDRINUSE, errno.EACCES):
            raise
        raise PeerError(PORT_TAKEN % port) from None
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
