"""serve: the only listener. Accept loop, 4 slots, mutual TLS 1.3, one JSON line each way.

Before TLS: 10 new connections per minute per source (IPv6 /64), 60 per minute in total, 4 slots; each slot runs
the handshake and the line read non-blocking against one absolute 5 s deadline from accept. No HTTP, no routes.
Counters are written once a minute after a connection and once on a clean stop; stranger addresses never.
A delegated prompt (section 18.5) holds at most one of the 4 slots; the host answers off, limited or busy at once,
else runs the Claude connector with the cache search only and streams JSON lines; it keeps no prompt or answer text.
"""
from collections import deque
from contextlib import closing
import ipaddress
import json
import os
import select
import socket
import ssl
import threading
import time

from . import assistant, exchange, lock, statuses, store
from .crypto import NETWORK, PeerError
from .node import read_config
from .tls import handshake, peer_identity, read_line, server_context, write_all

SLOTS = 4
DEADLINE = 5.0
PROMPT_DEADLINE = 180.0
WRITE_DEADLINE = 10.0
MAX_ANSWER = 64 * 1024
PER_SOURCE, GLOBAL = 10, 60


def listen_address(mode, host, port):
    """The address to bind after the listen check: private only for local; a specific address for public."""
    try:
        address = ipaddress.ip_address(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)[0][4][0])
    except (OSError, ValueError, IndexError):
        raise PeerError('The listen host does not resolve.') from None
    if address.is_unspecified:
        raise PeerError('Listen on a specific address, never 0.0.0.0 or ::.')
    if mode == 'local' and not (address.is_private and not address.is_loopback or address.is_link_local):
        raise PeerError('local mode listens on a private address only (RFC 1918, link-local, IPv6 ULA).')
    if mode not in ('local', 'public'):
        raise PeerError('mode is local or public.')
    return str(address)


def source_key(address):
    value = ipaddress.ip_address(address.split('%')[0])
    if value.version == 6:
        if value.ipv4_mapped is not None:
            return str(value.ipv4_mapped)
        return str(ipaddress.ip_network(str(value) + '/64', strict=False))
    return str(value)


class Limits:
    def __init__(self, clock=time.monotonic):
        self.clock, self.sources, self.all = clock, {}, deque()

    def allow(self, address):
        now, key = self.clock(), source_key(address)
        window = self.sources.setdefault(key, deque())
        for queue in (window, self.all):
            while queue and now - queue[0] > 60:
                queue.popleft()
        if len(window) >= PER_SOURCE or len(self.all) >= GLOBAL:
            return False
        window.append(now)
        self.all.append(now)
        for stale in [k for k, q in self.sources.items() if not q]:
            del self.sources[stale]
        return True


class Server:
    def __init__(self, node, host, port, screen_factory=None, deadline=DEADLINE, slots=SLOTS, script=None,
                 prompt_deadline=PROMPT_DEADLINE):
        self.node, self.host, self.port, self.deadline = node, host, port, deadline
        self.script, self.prompt_deadline, self.prompt_slot = script, prompt_deadline, threading.Lock()
        self.context, self.limits = server_context(node), Limits()
        self.free = threading.BoundedSemaphore(slots)
        self.screen_factory, self.screen = screen_factory, None
        self.lock, self.stopping, self.busy = threading.Lock(), False, 0
        self.counts, self.state = {}, {'pid': os.getpid(), 'started': time.time(), 'connections': 0, 'peak_slots': 0}
        self.last_write, self.listener = 0.0, None
        self.run = None   # The delegated run going now (at most one), ended when serve stops.

    def count(self, accepted):
        with self.lock:
            hour = int(time.time() // 3600)
            done = self.counts.setdefault(hour, [0, 0])
            done[0 if accepted else 1] += 1
            self.state['connections'] += 1
            due = time.monotonic() - self.last_write >= 60
            if due:
                self.last_write = time.monotonic()
        if due:
            self.flush()

    def flush(self, stopped=False):
        with self.lock:
            counts = {hour: tuple(pair) for hour, pair in self.counts.items()}
            state = dict(self.state, stopped=time.time() if stopped else None)
        store.write_usage(self.node.folder / 'peer.sqlite3', counts, state)

    def bind(self):
        family = socket.AF_INET6 if ':' in self.host else socket.AF_INET
        self.listener = socket.socket(family, socket.SOCK_STREAM)
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        self.listener.bind((self.host, self.port))
        self.listener.listen(16)
        self.port = self.listener.getsockname()[1]
        return self.port

    def serve_forever(self):
        if self.listener is None:
            self.bind()
        self.flush()
        try:
            while not self.stopping:
                try:
                    sock, address = self.listener.accept()   # Blocks: no timers, no work while idle.
                except OSError:
                    break
                if self.stopping:
                    sock.close()
                    break
                accepted_at = time.monotonic()
                try:
                    admitted = self.limits.allow(address[0])
                except ValueError:
                    admitted = False
                if not admitted or not self.free.acquire(blocking=False):
                    sock.close()
                    self.count(False)
                    continue
                with self.lock:
                    self.busy += 1
                    self.state['peak_slots'] = max(self.state['peak_slots'], self.busy)
                threading.Thread(target=self.slot, args=(sock, accepted_at), daemon=True).start()
        finally:
            self.stop_run()   # Ctrl+C or stop: the CLI and its MCP server end with serve, never left behind.
            self.flush(stopped=True)

    def stop_run(self):
        run = self.run
        if run is not None:
            run.stop()

    def stop(self):
        self.stopping = True
        try:
            with socket.create_connection((self.host, self.port), timeout=1):
                pass   # Wakes the blocking accept.
        except OSError:
            pass
        self.listener.close()

    def slot(self, sock, accepted_at):
        accepted, counted = False, []

        def accept():   # Counted before the answer is written: the asker may read the count once it has the answer.
            if not counted:
                counted.append(True)
                self.count(True)

        try:
            accepted = self.exchange(sock, accepted_at + self.deadline, accept)
        except Exception:   # Whatever one connection sends, the slot is freed and serve keeps running.
            accepted = False
        finally:
            try:
                sock.close()
            except OSError:
                pass
            try:
                if not counted:
                    self.count(accepted)   # Before the slot reads free, so a waiter on busy sees the count.
            finally:
                with self.lock:
                    self.busy -= 1
                self.free.release()

    def exchange(self, sock, deadline, accept):
        sock.setblocking(False)
        tls = self.context.wrap_socket(sock, server_side=True, do_handshake_on_connect=False)
        try:
            handshake(tls, deadline)
            with closing(store.connect(self.node.folder / 'peer.sqlite3')) as db:
                who = peer_identity(tls, store.revoked(db))
                if who is None:
                    return False
                line = read_line(tls, deadline)
                message = exchange.parse_message(line, request=True) if line is not None else None
                if message is None or message['to'] != self.node.name:
                    return False
                if message.get('kind') == 'prompt':
                    accept()
                    return self.answer_prompt(tls, who[0], message['text'], deadline - self.deadline)
                if self.screen is None and self.screen_factory:
                    self.screen = self.screen_factory()
                answer = respond(self.node, db, message, who, self.screen)
                if answer is None:
                    return False
                accept()
                write_all(tls, answer, time.monotonic() + self.deadline)
                if message['statuses']:   # Verified after the answer is written (section 7 step 0).
                    statuses.take(self.node.applier(db, self.screen), [(who[0], message['statuses'],
                                                                        message['certs'])])
                return True
        finally:
            tls.close()


    def answer_prompt(self, tls, member, text, accepted_at):
        """One delegated prompt: done at once when off, limited or busy; else count it, run, stream, done."""
        path, end = self.node.folder / 'peer.sqlite3', accepted_at + self.prompt_deadline
        config = read_config(self.node.folder)   # A switch needs no restart.

        def send(item):
            data = json.dumps(item, separators=(',', ':')).encode('ascii') + b'\n'
            write_all(tls, data, min(time.monotonic() + WRITE_DEADLINE, end))

        def done(status):
            with closing(store.connect(path)) as db:
                send({'t': 'done', 'status': status, 'offer': store.own_offer(db, config)})
            return True

        with closing(store.connect(path)) as db:
            state = store.own_offer(db, config)['state']
        if state != 'open' or self.script is None:
            return done(state if state != 'open' else 'off')
        if not self.prompt_slot.acquire(blocking=False):
            return done('busy')   # At most one of the 4 slots is ever a prompt.
        try:
            with lock.try_hold(self.node.folder / assistant.RUN_LOCK, tries=3) as held:
                if not held:
                    return done('busy')
                with closing(store.connect(path)) as db:
                    state = store.own_offer(db, config)['state']
                    if state != 'open':
                        return done(state)
                    store.count_prompt(db, member)
                run = assistant.Run(assistant.command(config['assistant']),
                                    assistant.mcp_command(self.script, self.node.folder, exchange=False),
                                    self.node.folder / assistant.RUN_FOLDER, text,
                                    deadline=max(0.0, end - time.monotonic()))
                sent, status, self.run = 0, None, run
                try:
                    with closing(run.events(stopped=lambda: caller_gone(tls))) as chunks:
                        for chunk in chunks:
                            piece = chunk[:MAX_ANSWER - sent]
                            for part in exchange.text_pieces(piece):
                                send({'t': 'text', 'd': part})
                            sent += len(piece)
                            if sent >= MAX_ANSWER:
                                status = 'ok'   # The answer is cut at 64 KiB; the run is stopped.
                                break
                finally:
                    self.run = None
                if run.status == 'limited':
                    with closing(store.connect(path)) as db:
                        store.mark_limited(db, run.until)
                return done(status or run.status)
        finally:
            self.prompt_slot.release()


def caller_gone(tls):
    """True when the caller closed or broke its connection (the page's Stop); polled about once a second."""
    try:
        if not select.select([tls], [], [], 0)[0]:
            return False
        return tls.recv(1) == b''
    except (ssl.SSLWantReadError, ssl.SSLWantWriteError, BlockingIOError):
        return False
    except (OSError, ValueError):
        return True


def respond(node, db, message, who, screen):
    """Callee: network chain first, re-check the caller, store its own entries, answer everything newer."""
    name, fp = who
    app = node.applier(db, screen)
    groups = app.groups(message['entries'])
    app.apply_network(groups.pop(NETWORK, []))
    if fp in store.revoked(db):
        return None   # Revoked by the chain it just pushed: no answer, its member entries dropped.
    app.apply_members(groups, message['certs'], sender=name)
    with store.transaction(db):
        store.record_peer(db, name, message['have'])
    if 'offer' in message:   # An older member sends none: nothing is recorded for it.
        store.record_offer(db, name, message['offer'])   # Only the direct, TLS-authenticated caller's own offer.
    entries, certs = exchange.outgoing(db, message['have'], exchange.relay_authors(db, exclude={name}))
    try:
        own = statuses.own_record(node, db)   # One sign at most.
    except Exception:   # A status error never cancels the entries: the held records go without the own one.
        own = None
    records, certs = statuses.outgoing(db, own, name, certs)
    answer = {'have': store.have(db), 'entries': entries, 'certs': certs,
              'offer': store.own_offer(db, read_config(node.folder)), 'statuses': records}
    return json.dumps(answer, separators=(',', ':')).encode('ascii') + b'\n'
