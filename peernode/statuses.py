"""Live view (section 19): this machine's signed status, the records it relays and the receive check.

A status is {v:1, kind:"status", name, at, busy, sessions}: busy = a run holds the run lock; sessions = the plain
peer-node MCP sessions that reported themselves, then the agents and workflows they run now, as rows of the same form
(sessions.py, work.py): an older member reads those as more sessions. Signed like entries, kept in `meta` and signed again only
when its content changed or it is older than 60 s. Never on the chain, never in the learning file.

Receive check, cheapest first: schema (exchange.valid_status_record); `at` within 15 minutes and at most 2 minutes
ahead; one record per name, never this machine's own; newer than the held record (no `openssl` call otherwise); the
certificate cached, or carried in certs and checked once; its CN equals `name` and it is not revoked at all; then one
signature verify. The first certificate or signature failure ends that sender's status part; its entries are kept.
"""
import json
import time

from . import identity, lock, sessions, store, work
from .assistant import RUN_LOCK
from .crypto import PeerError, cert_fingerprint
from .exchange import MAX_RECORD, MAX_STATUSES, STATUS_RESERVE, canonical, compact
from .verify import known_key

STALE = 15 * 60
AHEAD = 2 * 60
RESIGN = 60
MAX_ROWS = 20
OWN_KEY = 'own_status'


def content(node, now=None):
    """What this machine says about itself now (without `at`); session rows are dropped from the end until the
    signed wire record fits 3 KiB."""
    rows = sessions.listed(node.folder, now)
    return {'v': 1, 'kind': 'status', 'name': node.name, 'busy': lock.is_held(node.folder / RUN_LOCK),
            'sessions': rows}


def _sign(node, status):
    return {'status': status, 'sig': node.tool.sign(node.folder / identity.NODE_KEY, canonical(status)),
            'fp': cert_fingerprint(node.own_pem())}


def own_record(node, db, now=None):
    """This machine's wire record, signed again only when its content changed or it is older than 60 s; None when
    the machine has not joined. At most one sign per call."""
    if not node.joined:
        return None
    now = time.time() if now is None else now
    wanted = content(node, now)
    row = db.execute('SELECT value FROM meta WHERE key=?', (OWN_KEY,)).fetchone()
    kept = json.loads(row[0]) if row else None
    if kept is not None and kept['content'] == wanted and 0 <= now - kept['record']['status']['at'] < RESIGN:
        return kept['record']
    shown = wanted
    while True:
        record = _sign(node, dict(shown, at=int(now)))
        if len(compact(record)) <= MAX_RECORD or not shown['sessions']:
            break
        shown = dict(shown, sessions=shown['sessions'][:-1])
    with store.transaction(db):
        db.execute('INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)',
                   (OWN_KEY, json.dumps({'content': wanted, 'record': record})))
    return record


def held(db, now=None):
    """name -> status of every stored record younger than 15 minutes."""
    now = time.time() if now is None else now
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='statuses'").fetchone():
        return {}   # A store opened read-only before its migration to format 5.
    return {row['name']: json.loads(row['record'])['status'] for row in
            db.execute('SELECT name, record FROM statuses WHERE at>=?', (int(now) - STALE,))}


def outgoing(db, own, receiver, certs, now=None):
    """(records, certs): the own record first, then every held record younger than 15 minutes, never the
    receiver's, one per name, at most 19, within the 96 KiB reserve together with the certificates added only for
    them (added to the existing certs map)."""
    now = time.time() if now is None else now
    certs, chosen, names, size = dict(certs), [], set(), 0
    stored = [json.loads(row['record']) for row in db.execute(
        'SELECT record FROM statuses WHERE at>=? ORDER BY at DESC, name', (int(now) - STALE,))]
    for record in ([own] if own else []) + stored:
        name, fp = record['status']['name'], record['fp']
        if name == receiver or name in names or len(chosen) >= MAX_STATUSES:
            continue
        cost, pem = len(compact(record)) + 1, None
        if fp not in certs:
            row = store.cert(db, fp)
            if row is None:
                continue
            pem = row['pem']
            cost += len(compact({fp: pem}))
        if size + cost > STATUS_RESERVE:
            continue
        chosen.append(record)
        names.add(name)
        size += cost
        if pem is not None:
            certs[fp] = pem
    return chosen, certs


def _candidates(app, batches, now):
    """Cheap checks only (no openssl): per name, every record newer than the held one, newest first (one per name per
    message). A forged newer record of one sender must not hide another sender's genuine one."""
    found = {}
    for index, (_, records, _) in enumerate(batches):
        seen = set()
        for position, record in enumerate(records):
            status = record['status']
            name, at = status['name'], status['at']
            if name in seen:
                continue   # At most one record per name per message.
            seen.add(name)
            if name == app.own or not now - STALE <= at <= now + AHEAD:
                continue
            found.setdefault(name, []).append((at, index, position, record))
    stored = {row['name']: row['at'] for row in app.db.execute('SELECT name, at FROM statuses')}
    result = {}
    for name, items in found.items():
        newer = [item for item in items if item[0] > stored.get(name, -1)]
        newer.sort(key=lambda item: (-item[0], item[1], item[2]))
        if newer:
            result[name] = newer
    return result


def _next(candidates, failed):
    """(name, (at, index, position, record)) of the record to check next: for each name its newest candidate from a
    batch that has not failed, taken in message order; None when nothing is left."""
    best = None
    for name, items in candidates.items():
        item = next((item for item in items if item[1] not in failed), None)
        if item is not None and (best is None or item[1:3] < best[1][1:3]):
            best = (name, item)
    return best


def receive(app, batches, now=None):
    """Verify and store status records; batches are (sender, records, certs) of one message, or of every answer
    of one call (merged). Per name the newest record is checked first; a certificate or signature failure drops that
    sender's other records and its names fall back to their next newest record from another sender. At most 19
    records are stored and at most one failure per batch is paid per call; returns the names stored."""
    now = int(app.clock() if now is None else now)
    revoked, failed, stored = store.revoked(app.db), set(), []
    candidates = _candidates(app, batches, now)
    while len(stored) < MAX_STATUSES:
        chosen = _next(candidates, failed)
        if chosen is None:
            break
        name, (_, index, _, record) = chosen
        status, fp = record['status'], record['fp']
        certs = batches[index][2]
        try:
            key = None if fp in revoked else known_key(app, status['name'], fp, certs)
            good = key is not None and app.tool.verify(key, canonical(status), record['sig'])
        except PeerError:
            good = False
        if not good:
            failed.add(index)   # Ends the status part of that message; its names try their next record.
            continue
        del candidates[name]
        with store.transaction(app.db):
            app.db.execute('INSERT OR REPLACE INTO statuses(name, at, fp, record) VALUES(?,?,?,?)',
                           (status['name'], status['at'], fp, compact(record)))
            app.db.execute('DELETE FROM statuses WHERE at<?', (now - STALE,))
            extra = app.db.execute('SELECT COUNT(*) FROM statuses').fetchone()[0] - MAX_ROWS
            if extra > 0:
                app.db.execute('DELETE FROM statuses WHERE name IN (SELECT name FROM statuses ORDER BY at LIMIT ?)',
                               (extra,))
        stored.append(status['name'])
    return stored


def take(app, batches):
    """receive() for one exchange; a status error never cancels the exchange's entries."""
    try:
        return receive(app, batches)
    except Exception:   # Statuses are handled after the entries are stored; any failure here is statuses only.
        return []


def shown(db, now=None):
    """The members' statuses as the readers show them (age clamped at 0), newest first; untrusted claims."""
    now = time.time() if now is None else now
    found = []
    for status in held(db, now).values():
        rows, running = work.split(status['sessions'])
        found.append(dict(status, sessions=rows, work=running, age=max(0, int(now) - status['at'])))
    return sorted(found, key=lambda item: (item['age'], item['name']))
