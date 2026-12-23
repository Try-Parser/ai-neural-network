"""Caller side: discovery (seeds, most recently successful, untried; at most 8) and the outward exchange.

A `local` address is tried only inside the caller's own subnets (same IPv4 /24 or IPv6 /64). A seed may be any
registered member; a learned address must present a certificate whose CN equals the member that published it.
One absolute 5 s deadline covers every network step of a call; entries are verified afterwards, one peer at a time.
A delegated prompt goes only to the member the chat page picked, on its listener, and its answer lines are relayed as they
come (deadline 190 s); the host's offer is taken only from that direct, TLS-authenticated host.
"""
from contextlib import closing
import ipaddress
import json
import select
import socket
import ssl
import threading
import time

from . import exchange, statuses, store
from .crypto import NETWORK, PeerError
from .node import read_config
from .tls import client_context, handshake, peer_identity, read_line, write_all

MAX_PEERS = 8
DEADLINE = 5.0
PROMPT_DEADLINE = 190.0
MAX_ANSWER = 64 * 1024
REFRESH_KEY = 'status_refresh'   # meta: when a process of this machine last started an exchange for the live view.
UNREACHABLE = 'unreachable'   # Nothing was sent: the chat page may try another member.


def own_addresses():
    found = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None):
            found.add(info[4][0].split('%')[0])
    except OSError:
        pass
    return found


def same_subnet(host, mine):
    try:
        target = ipaddress.ip_address(socket.getaddrinfo(host, None)[0][4][0].split('%')[0])
    except (OSError, ValueError, IndexError):
        return False
    prefix = 24 if target.version == 4 else 64
    network = ipaddress.ip_network('%s/%d' % (target, prefix), strict=False)
    for address in mine:
        try:
            if ipaddress.ip_address(address) in network:
                return True
        except ValueError:
            continue
    return False


def parse_seed(text):
    host, _, port = str(text).rpartition(':')
    host = host.strip('[]')
    if not host or not port.isdigit() or not 1 <= int(port) <= 65535:
        raise PeerError('A seed is host:port.')
    return host, int(port)


def candidates(node, db, mine=None):
    """(host, port, expected name or None) in order: seeds, most recently successful, untried; at most 8."""
    mine = own_addresses() if mine is None else mine
    chosen, seen = [], set()
    for seed in node.config.get('seeds', []):
        host, port = parse_seed(seed)
        if (host, port) not in seen:
            chosen.append((host, port, None))
            seen.add((host, port))
    revoked_names = {row['name'] for row in db.execute(
        'SELECT name FROM certs WHERE fp IN (SELECT fp FROM revocations)')}
    last_ok = {row['name']: row['last_ok'] or 0 for row in db.execute('SELECT name, last_ok FROM peers')}
    learned = []
    for name, address in store.addresses(db).items():
        if name == node.name or name in revoked_names or (address['host'], address['port']) in seen:
            continue
        if address['mode'] == 'local' and not same_subnet(address['host'], mine):
            continue
        learned.append((-last_ok.get(name, 0), name, address))
    for _, name, address in sorted(learned, key=lambda item: (item[0], item[1])):
        chosen.append((address['host'], address['port'], name))
    return chosen[:MAX_PEERS]


def request_for(node, name, own=None):
    """The caller's line: network chain, then this machine's own published entries, above what `name` reported,
    and the status records (own record `own`, signed once per call, plus the held ones; never `name`'s own)."""
    with closing(store.connect(node.folder / 'peer.sqlite3')) as db:
        reported = store.peer_have(db, name)
        entries, certs = exchange.outgoing(db, reported, [NETWORK, node.name])
        records, certs = statuses.outgoing(db, own, name, certs)
        message = {'v': 1, 'to': name, 'have': store.have(db), 'entries': entries, 'certs': certs,
                   'offer': store.own_offer(db, read_config(node.folder)), 'statuses': records}
    return json.dumps(message, separators=(',', ':')).encode('ascii') + b'\n'


def talk(node, context, target, deadline, revoked, own=None):
    """One exchange's network part; returns (name, fp, answer line) or raises."""
    host, port, expected = target
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError()
    raw = socket.create_connection((host, port), timeout=remaining)
    raw.setblocking(False)
    tls = context.wrap_socket(raw, do_handshake_on_connect=False)
    try:
        handshake(tls, deadline)
        who = peer_identity(tls, revoked)
        if who is None or (expected is not None and who[0] != expected) or who[0] == node.name:
            raise PeerError('refused')
        write_all(tls, request_for(node, who[0], own), deadline)
        line = read_line(tls, deadline)
        if line is None:
            raise PeerError('no answer')
        return who[0], who[1], line
    finally:
        tls.close()


def ask(node, screen=None, mine=None, deadline_seconds=DEADLINE):
    """Exchange with up to 8 listening members; returns {'contacted': [...], 'offline': [...], 'stored': n}."""
    node.require_member()
    db = node.open()
    with closing(db):
        targets = candidates(node, db, mine)
        revoked = store.revoked(db)
        try:
            own = statuses.own_record(node, db) if targets else None   # One sign per call, none while idle.
        except Exception:   # A status error never cancels the exchange: it goes without the own record.
            own = None
    context, deadline = client_context(node), time.monotonic() + deadline_seconds
    results = [None] * len(targets)

    def run(index):
        try:
            results[index] = talk(node, context, targets[index], deadline, revoked, own)
        except Exception:   # Any failure of one peer leaves only that peer offline.
            results[index] = None

    threads = [threading.Thread(target=run, args=(index,), daemon=True) for index in range(len(targets))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()) + 0.5)
    summary, batches = {'contacted': [], 'offline': [], 'stored': 0}, []
    with closing(node.open()) as db:
        for target, outcome in zip(targets, results):
            label = target[2] or '%s:%d' % (target[0], target[1])
            if outcome is None:
                summary['offline'].append(label)
                if target[2]:
                    with store.transaction(db):
                        store.record_peer(db, target[2], ok=False)
                continue
            try:
                summary['stored'] += absorb(node, db, outcome, screen, batches)
            except Exception:   # One bad answer is that peer's failure; the other answers are still applied.
                summary['offline'].append(label)
                continue
            summary['contacted'].append(outcome[0])
        if batches:   # Every answer's statuses together, newest per name, after all entries are stored.
            statuses.take(node.applier(db, screen), batches)
    return summary


def claim_refresh(node, every, contacts=False):
    """0 when this process may exchange now for the live view (the time is then recorded), else the seconds left: at most
    one refresh in `every` seconds across this machine's processes. contacts=True also counts every successful contact,
    inbound ones too (a member's own `at` never decides it)."""
    def left(stamp):
        age = time.time() - float(stamp or 0)
        return every - age if 0 <= age < every else 0

    def last(db):
        row = db.execute('SELECT value FROM meta WHERE key=?', (REFRESH_KEY,)).fetchone()
        return row[0] if row else 0

    with closing(node.open()) as db:
        heard = db.execute('SELECT MAX(last_ok) FROM peers').fetchone()[0] if contacts else 0
        wait = max(left(heard), left(last(db)))
        if not wait:
            with store.transaction(db):   # Read again under the write lock: two processes never both refresh.
                wait = left(last(db))
                if not wait:
                    db.execute('INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)', (REFRESH_KEY, str(time.time())))
    return wait


def absorb(node, db, outcome, screen, batches=None):
    """Caller: network chain first, re-check the callee, then the member entries it relayed; its status records
    are added to batches for the merged status check."""
    name, fp, line = outcome
    message = exchange.parse_message(line, request=False)
    if message is None:
        return 0
    app = node.applier(db, screen)
    groups = app.groups(message['entries'])
    app.apply_network(groups.pop(NETWORK, []))
    if fp in store.revoked(db):
        return 0
    stored = app.apply_members(groups, message['certs'])
    with store.transaction(db):
        store.record_peer(db, name, message['have'])
    if 'offer' in message:   # An older member sends none: nothing is recorded for it.
        store.record_offer(db, name, message['offer'])
    if batches is not None and message['statuses']:
        batches.append((name, message['statuses'], message['certs']))
    return stored


def prompt_line(name, text):
    """The prompt as it goes on the wire (escaped JSON, without the newline); the host refuses one over
    exchange.MAX_PROMPT_LINE bytes."""
    return json.dumps({'v': 1, 'to': name, 'kind': 'prompt', 'text': text}, separators=(',', ':')).encode('ascii')


def prompt(node, name, text, on_text, stopped=lambda: False, deadline_seconds=PROMPT_DEADLINE):
    """Send one prompt to member `name`; on_text gets each answer chunk; returns the host's done status, or
    'unreachable' when the prompt never left this machine (no route, no connection, no handshake with that member)."""
    node.require_member()
    with closing(node.open()) as db:
        address, revoked = store.addresses(db).get(name), store.revoked(db)
    if name == node.name or not address:
        return 'off'   # Only a listening member can receive a prompt (no relay, no reverse channel).
    if address['mode'] == 'local' and not same_subnet(address['host'], own_addresses()):
        return UNREACHABLE
    end = time.monotonic() + deadline_seconds
    try:
        raw = socket.create_connection((address['host'], address['port']), timeout=DEADLINE)
    except OSError:
        return UNREACHABLE
    raw.setblocking(False)
    tls = client_context(node).wrap_socket(raw, do_handshake_on_connect=False)
    try:
        try:
            handshake(tls, time.monotonic() + DEADLINE)
            who = peer_identity(tls, revoked)
        except (OSError, ssl.SSLError, TimeoutError, ValueError):
            return UNREACHABLE
        if who is None or who[0] != name:
            return UNREACHABLE
        write_all(tls, prompt_line(name, text) + b'\n', time.monotonic() + DEADLINE)
        return _relay(node, tls, name, on_text, stopped, end)
    except (OSError, ssl.SSLError, TimeoutError, ValueError):
        return 'failed'
    finally:
        tls.close()   # The page's Stop closes the connection; the host then stops its run.


def _relay(node, tls, name, on_text, stopped, end):
    buffer, total = b'', 0
    while True:
        while b'\n' in buffer:
            line, buffer = buffer.split(b'\n', 1)
            item = exchange.parse_prompt_line(line)
            if item is None:
                return 'failed'
            if item['t'] == 'done':
                with closing(node.open()) as db:
                    store.record_offer(db, name, item['offer'])
                return item['status']
            total += len(item['d'])
            if total > MAX_ANSWER:
                return 'failed'
            on_text(item['d'])
        if len(buffer) > 2 * exchange.MAX_TEXT_LINE:
            return 'failed'
        if stopped():
            return 'stopped'
        remaining = end - time.monotonic()
        if remaining <= 0:
            return 'failed'
        try:
            chunk = tls.recv(65536)
        except (ssl.SSLWantReadError, BlockingIOError):
            select.select([tls], [], [], min(1.0, remaining))   # Wakes at least every second to see a Stop.
            continue
        if not chunk:
            return 'failed'
        buffer += chunk

