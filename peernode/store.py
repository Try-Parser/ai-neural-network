"""SQLite store: this member's own log, the cache of other members and the network chain.

One file, WAL, BEGIN IMMEDIATE, 5 s busy timeout. Own entries and cached entries share one table keyed by
(author, seq); every row keeps the fingerprint of the certificate that verified its batch.
"""
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
import time

FORMAT = 5   # 2 added entries.reason (why the screen hid a lesson); 3 added authors.common (fork point);
#              4 added prompt_usage, meta limited_until and the offer columns of peers (delegated prompts);
#              5 added statuses (members' signed live status, section 19).
ZERO = '0' * 64
OFFER_FRESH = 15 * 60
OFFER_MAX_AHEAD = 8 * 86400   # The weekly limit is the longest documented window.
MAX_BODIES = 5000
DAILY_NEW = 200
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS entries(author TEXT NOT NULL, seq INTEGER NOT NULL, hash TEXT NOT NULL, prev TEXT NOT NULL,
  kind TEXT NOT NULL, body TEXT, topic TEXT, sig TEXT, fp TEXT, batch_fp TEXT, hidden INTEGER NOT NULL DEFAULT 0,
  received_at REAL NOT NULL, reason TEXT, PRIMARY KEY(author, seq));
CREATE TABLE IF NOT EXISTS authors(author TEXT PRIMARY KEY, state TEXT NOT NULL DEFAULT 'ok', day TEXT,
  today INTEGER NOT NULL DEFAULT 0, total INTEGER NOT NULL DEFAULT 0, last_exchange REAL, common INTEGER);
CREATE TABLE IF NOT EXISTS certs(fp TEXT PRIMARY KEY, name TEXT NOT NULL, pem TEXT NOT NULL, pubkey TEXT NOT NULL,
  serial TEXT, not_before TEXT, checked_at REAL);
CREATE TABLE IF NOT EXISTS revocations(fp TEXT PRIMARY KEY, after_seq INTEGER NOT NULL, applied_at REAL);
CREATE TABLE IF NOT EXISTS outgoing(id INTEGER PRIMARY KEY, topic TEXT NOT NULL, text TEXT, state TEXT NOT NULL,
  created_at REAL NOT NULL, decided_at REAL);
CREATE TABLE IF NOT EXISTS decisions(hash TEXT PRIMARY KEY, choice TEXT NOT NULL, decided_at REAL);
CREATE TABLE IF NOT EXISTS peers(name TEXT PRIMARY KEY, last_have TEXT, last_ok REAL, last_try REAL,
  failures INTEGER NOT NULL DEFAULT 0, offer TEXT, offer_until INTEGER, offer_seen REAL);
CREATE TABLE IF NOT EXISTS prompt_usage(day TEXT NOT NULL, member TEXT NOT NULL, served INTEGER NOT NULL,
  PRIMARY KEY(day, member));
CREATE TABLE IF NOT EXISTS statuses(name TEXT PRIMARY KEY, at INTEGER NOT NULL, fp TEXT NOT NULL,
  record TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS usage(hour INTEGER PRIMARY KEY, accepted INTEGER NOT NULL, refused INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS serve_state(id INTEGER PRIMARY KEY CHECK(id = 1), pid INTEGER, started REAL, written REAL,
  stopped REAL, connections INTEGER, peak_slots INTEGER);
"""


class StoreError(Exception):
    pass


def connect(path, readonly=False, busy=5.0):
    path = Path(path)
    if readonly:
        db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=busy, isolation_level=None)
    else:
        db = sqlite3.connect(path, timeout=busy, isolation_level=None)
        db.execute('PRAGMA journal_mode=WAL')
    db.row_factory = sqlite3.Row
    return db


def stored_format(db):
    """The format a store was written with (0 before the meta table existed); a newer one is refused."""
    found = 0
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='meta'").fetchone():
        row = db.execute("SELECT value FROM meta WHERE key='format'").fetchone()
        found = int(row[0]) if row else 0
    if found > FORMAT:
        raise StoreError('The peer store was written by format %d; this version reads format %d.' % (found, FORMAT))
    return found


def migrate(db):
    """Older stores are migrated in place, a newer one is refused; nothing is ever dropped."""
    stored_format(db)
    for statement in filter(str.strip, SCHEMA.split(';')):   # executescript would end the transaction.
        db.execute(statement)
    columns = {row[1] for row in db.execute('PRAGMA table_info(entries)')}
    if 'reason' not in columns:   # Format 1 -> 2.
        db.execute('ALTER TABLE entries ADD COLUMN reason TEXT')
    if 'common' not in {row[1] for row in db.execute('PRAGMA table_info(authors)')}:   # Format 2 -> 3.
        db.execute('ALTER TABLE authors ADD COLUMN common INTEGER')
    peer_columns = {row[1] for row in db.execute('PRAGMA table_info(peers)')}
    for column, kind in (('offer', 'TEXT'), ('offer_until', 'INTEGER'), ('offer_seen', 'REAL')):   # Format 3 -> 4.
        if column not in peer_columns:
            db.execute('ALTER TABLE peers ADD COLUMN %s %s' % (column, kind))
    db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('format', ?)", (str(FORMAT),))


def open_store(path):
    db = connect(path)
    try:
        with transaction(db):
            migrate(db)
    except BaseException:
        db.close()
        raise
    return db


@contextmanager
def transaction(db):
    db.execute('BEGIN IMMEDIATE')
    try:
        stored_format(db)   # A newer version may have rewritten the store while this process ran.
        yield db
        db.execute('COMMIT')
    except BaseException:
        if db.in_transaction:
            db.execute('ROLLBACK')
        raise


def head(db, author):
    row = db.execute('SELECT seq, hash FROM entries WHERE author=? ORDER BY seq DESC LIMIT 1', (author,)).fetchone()
    return (row['seq'], row['hash']) if row else (0, ZERO)


def have(db):
    return {row['author']: row['seq'] for row in db.execute('SELECT author, MAX(seq) AS seq FROM entries GROUP BY author')}


def rows_between(db, author, first, last):
    return db.execute('SELECT * FROM entries WHERE author=? AND seq BETWEEN ? AND ? ORDER BY seq',
                      (author, first, last)).fetchall()


def body_of(row):
    return json.loads(row['body']) if row['body'] is not None else None


def entry_of(row):
    """The canonical entry dict of a full row (None for a stub)."""
    body = body_of(row)
    if body is None:
        return None
    return {'v': 1, 'node': row['author'], 'seq': row['seq'], 'prev': row['prev'], 'kind': row['kind'], **body}


def insert(db, author, seq, digest, prev, kind, body, sig, fp, batch_fp, hidden, now, reason=None):
    topic = body.get('topic') if isinstance(body, dict) else None
    db.execute('INSERT OR IGNORE INTO entries(author, seq, hash, prev, kind, body, topic, sig, fp, batch_fp, hidden, '
               'received_at, reason) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
               (author, seq, digest, prev, kind, None if body is None else json.dumps(body, sort_keys=True),
                topic, sig, fp, batch_fp, 1 if hidden else 0, now, reason))


def day(now):
    return time.strftime('%Y-%m-%d', time.gmtime(now))


def author_row(db, author):
    row = db.execute('SELECT * FROM authors WHERE author=?', (author,)).fetchone()
    if row is None:
        db.execute('INSERT INTO authors(author) VALUES(?)', (author,))
        row = db.execute('SELECT * FROM authors WHERE author=?', (author,)).fetchone()
    return row


def new_today(db, author, now):
    row = author_row(db, author)
    return row['today'] if row['day'] == day(now) else 0


def daily_limit(db, author, now):
    """New entries allowed from one author today: MAX_BODIES while everything held from it arrived today (the first
    sync), else DAILY_NEW."""
    row = author_row(db, author)
    today = row['today'] if row['day'] == day(now) else 0
    return MAX_BODIES if row['total'] == today else DAILY_NEW


def set_state(db, author, state):
    author_row(db, author)
    db.execute('UPDATE authors SET state=? WHERE author=?', (state, author))


def mark_forked(db, author, common):
    """A shown fork; common keeps the lowest last shared seq seen, so a reset drops only entries above it."""
    author_row(db, author)
    db.execute("UPDATE authors SET state='forked', common=MIN(COALESCE(common, ?), ?) WHERE author=?",
               (common, common, author))


def reset_fork(db, author, now):
    """Drop the cached entries above the last common seq (all of them when it is unknown) and clear the fork.

    The day's counters restart at the entries kept, as if they all arrived today, so the refetch gets the first-sync
    allowance (MAX_BODIES) instead of DAILY_NEW. Only the owner resets, through `review`."""
    row = author_row(db, author)
    db.execute('DELETE FROM entries WHERE author=? AND seq>?', (author, row['common'] or 0))
    kept = db.execute('SELECT COUNT(*) FROM entries WHERE author=?', (author,)).fetchone()[0]
    db.execute("UPDATE authors SET state='ok', common=NULL, day=?, today=?, total=? WHERE author=?",
               (day(now), kept, kept, author))


def count_new(db, author, count, now):
    today = new_today(db, author, now) + count
    db.execute('UPDATE authors SET day=?, today=?, total=total+?, last_exchange=?, state=? WHERE author=?',
               (day(now), today, count, now, 'ok', author))


def cap_bodies(db, author, limit=MAX_BODIES):
    """Over the cap the OLDEST bodies (hidden included) are dropped; hashes stay so the chain still links."""
    kept = db.execute('SELECT COUNT(*) FROM entries WHERE author=? AND hidden<2', (author,)).fetchone()[0]
    if kept > limit:   # hidden: 0 shown, 1 hidden by the screen (text-less), 2 body dropped by the cap.
        db.execute('UPDATE entries SET body=NULL, topic=NULL, hidden=2 WHERE author=? AND seq IN (SELECT seq FROM '
                   'entries WHERE author=? AND hidden<2 ORDER BY seq LIMIT ?)', (author, author, kept - limit))


def revoked(db):
    return {row['fp']: row['after_seq'] for row in db.execute('SELECT fp, after_seq FROM revocations')}


def apply_revocation(db, fp, after_seq, now, own=None):
    """One rule by seq: drop only entries above after_seq whose batch the revoked certificate verified.

    A member's own log is never rewound: its own entries are re-accepted by peers under its next certificate."""
    if db.execute('SELECT 1 FROM revocations WHERE fp=?', (fp,)).fetchone():
        return False   # A repeated revoke is a no-op; the first after_seq stays.
    db.execute('INSERT INTO revocations(fp, after_seq, applied_at) VALUES(?,?,?)', (fp, after_seq, now))
    db.execute('DELETE FROM statuses WHERE fp=?', (fp,))   # A revoked member's status is never shown or relayed.
    for row in db.execute('SELECT DISTINCT author FROM entries WHERE batch_fp=? AND seq>? AND author IS NOT ?',
                          (fp, after_seq, own)).fetchall():
        db.execute('DELETE FROM entries WHERE author=? AND batch_fp=? AND seq>?', (row['author'], fp, after_seq))
        trim_gaps(db, row['author'])
    return True


def trim_gaps(db, author):
    """Keep only the contiguous chain from seq 1."""
    seqs = [row[0] for row in db.execute('SELECT seq FROM entries WHERE author=? ORDER BY seq', (author,))]
    top = 0
    for seq in seqs:
        if seq != top + 1:
            break
        top = seq
    db.execute('DELETE FROM entries WHERE author=? AND seq>?', (author, top))


def cert(db, fp):
    return db.execute('SELECT * FROM certs WHERE fp=?', (fp,)).fetchone()


def save_cert(db, fp, fields, pem, pubkey, now):
    db.execute('INSERT OR IGNORE INTO certs(fp, name, pem, pubkey, serial, not_before, checked_at) '
               'VALUES(?,?,?,?,?,?,?)', (fp, fields['name'], pem, pubkey, fields['serial'], fields['not_before'], now))


def addresses(db):
    """The newest address entry of every member (a withdrawal hides the member as a listener)."""
    result = {}
    for row in db.execute("SELECT author, body FROM entries WHERE kind='address' ORDER BY author, seq"):
        result[row['author']] = json.loads(row['body']) if row['body'] else None
    return {author: value for author, value in result.items() if value and value.get('mode') in ('local', 'public')}


def peer_have(db, name):
    row = db.execute('SELECT last_have FROM peers WHERE name=?', (name,)).fetchone()
    return json.loads(row['last_have']) if row and row['last_have'] else {}


def record_peer(db, name, reported=None, ok=True, now=None):
    now = time.time() if now is None else now
    db.execute('INSERT OR IGNORE INTO peers(name) VALUES(?)', (name,))
    if ok:
        db.execute('UPDATE peers SET last_have=COALESCE(?, last_have), last_ok=?, last_try=?, failures=0 WHERE name=?',
                   (None if reported is None else json.dumps(reported, sort_keys=True), now, now, name))
    else:
        db.execute('UPDATE peers SET last_try=?, failures=failures+1 WHERE name=?', (now, name))


def write_usage(path, counts, state, busy=0.2):
    """serve's counters: hour -> (accepted, refused) and its state row; a busy store skips this write."""
    try:
        with closing(connect(path, busy=busy)) as db, transaction(db):
            for hour, (accepted, refused) in counts.items():
                db.execute('INSERT INTO usage(hour, accepted, refused) VALUES(?,?,?) ON CONFLICT(hour) DO UPDATE SET '
                           'accepted=excluded.accepted, refused=excluded.refused', (hour, accepted, refused))
            db.execute('DELETE FROM usage WHERE hour < ?', (int(time.time() // 3600) - 48,))
            db.execute('INSERT OR REPLACE INTO serve_state(id, pid, started, written, stopped, connections, peak_slots) '
                       'VALUES(1,?,?,?,?,?,?)', (state['pid'], state['started'], time.time(), state.get('stopped'),
                                                state['connections'], state['peak_slots']))
        return True
    except sqlite3.OperationalError:
        return False


def clamp_until(until, now):
    """An offer's until as Unix seconds, never more than 8 days ahead."""
    return max(0, min(int(until), int(now) + OFFER_MAX_AHEAD))


def record_offer(db, name, offer, now=None):
    """The offer a direct, TLS-authenticated peer stated about itself (never relayed, never on a chain)."""
    now = time.time() if now is None else now
    with transaction(db):
        db.execute('INSERT OR IGNORE INTO peers(name) VALUES(?)', (name,))
        db.execute('UPDATE peers SET offer=?, offer_until=?, offer_seen=? WHERE name=?',
                   (offer['state'], clamp_until(offer['until'], now), now, name))


def offers(db, now=None):
    """name -> {'state': open|limited|off|unknown, 'until'}; older than 15 minutes reads unknown."""
    now = time.time() if now is None else now
    result = {}
    for row in db.execute('SELECT name, offer, offer_until, offer_seen FROM peers'):
        fresh = row['offer'] and row['offer_seen'] and now - row['offer_seen'] <= OFFER_FRESH
        result[row['name']] = {'state': row['offer'] if fresh else 'unknown', 'until': row['offer_until'] or 0}
    return result


def served_today(db, now=None):
    """member -> delegated prompts served today (UTC); counts only, never text."""
    today = day(time.time() if now is None else now)
    return {row['member']: row['served'] for row in db.execute('SELECT member, served FROM prompt_usage WHERE day=?',
                                                               (today,))}


def count_prompt(db, member, now=None):
    with transaction(db):
        db.execute('INSERT INTO prompt_usage(day, member, served) VALUES(?,?,1) ON CONFLICT(day, member) DO UPDATE '
                   'SET served=served+1', (day(time.time() if now is None else now), member))


def mark_limited(db, until):
    with transaction(db):
        db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('limited_until', ?)", (str(int(until)),))


def clear_limited(db):
    """The owner's way out of a stored limit (`accept on`); True when one was stored."""
    with transaction(db):
        return db.execute("DELETE FROM meta WHERE key='limited_until'").rowcount > 0


def limited_until(db):
    """The stored end of this machine's usage limit (a limit text of a run), 0 when none."""
    row = db.execute("SELECT value FROM meta WHERE key='limited_until'").fetchone()
    return int(row[0]) if row else 0


def own_offer(db, config, now=None):
    """off (accept off or no Claude), limited with until (a limit text, or the daily cap until UTC midnight), else
    open."""
    now = time.time() if now is None else now
    accept, kind = config.get('accept') or {}, (config.get('assistant') or {}).get('kind')
    if not accept.get('on') or kind != 'claude':
        return {'state': 'off', 'until': 0}
    until = limited_until(db)
    if until > now:
        return {'state': 'limited', 'until': until}
    if sum(served_today(db, now).values()) >= int(accept.get('daily', 20)):
        return {'state': 'limited', 'until': (int(now) // 86400 + 1) * 86400}
    return {'state': 'open', 'until': 0}
