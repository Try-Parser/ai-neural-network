"""The chat page's store: the owner's chats on this machine only, in chat.sqlite3 (section 18.2)."""
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import time

CHAT_STORE = 'chat.sqlite3'
MAX_MESSAGES, MAX_SESSIONS, MAX_FILE = 200, 500, 50 * 1024 * 1024
SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions(id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
  created REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS messages(session INTEGER NOT NULL, seq INTEGER NOT NULL, role TEXT NOT NULL,
  target TEXT NOT NULL, text TEXT NOT NULL, status TEXT, created REAL NOT NULL, PRIMARY KEY(session, seq));
"""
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
