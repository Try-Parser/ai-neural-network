"""Assistant sessions on this machine that run the plain peer-node MCP server report themselves (section 19.1).

No process scan: every plain `mcp` process holds an exclusive lock on `<data>/sessions/<pid>.lock` from MCP
`initialize` until its stdin ends and writes `<pid>.json` with its folder (last component only; home as `~`, a root
or a name the own screen refuses as `-`), the client's `clientInfo.name` and its start. The status maker lists a row
only while the lock is held and deletes both files of a free lock older than 10 s (no pid probe, so no pid reuse).
"""
import json
import os
from pathlib import Path
import re
import time

from . import lock
from .exchange import CLIENT, MAX_SESSIONS, valid_session

FOLDER_NAME = re.compile(r'[A-Za-z0-9._-]{1,40}')
SESSIONS = 'sessions'
LOCK_NAME = re.compile(r'[0-9]{1,10}\.lock')
FREE_AFTER = 10.0
TRIES, PAUSE = 3, 0.1   # Retries after the first try, 100 ms apart (the status maker probes the same lock).


def folder_label(cwd, home=None, screen=None):
    """`~` for the home folder, `-` for a root or a name outside the pattern or refused by the own screen."""
    try:
        path, home = Path(os.path.abspath(cwd)), Path(os.path.abspath(home or Path.home()))
    except (OSError, TypeError, ValueError):
        return '-'
    if os.path.normcase(str(path)) == os.path.normcase(str(home)):
        return '~'
    name = path.name
    if not FOLDER_NAME.fullmatch(name) or name in ('.', '..'):
        return '-'
    if screen is not None and screen.reason('status', name) is not None:
        return '-'
    return name


def client_label(name):
    return name if isinstance(name, str) and CLIENT.fullmatch(name) and name != '-' else '-'


class Registration:
    """This process's session row; holds its lock until close()."""

    def __init__(self, folder, cwd, client, screen=None, now=None, home=None, tries=TRIES, pause=PAUSE):
        base = Path(folder) / SESSIONS
        base.mkdir(exist_ok=True)
        pid = os.getpid()
        self.lock_path, self.info_path, self.handle = base / ('%d.lock' % pid), base / ('%d.json' % pid), None
        for attempt in range(tries + 1):
            handle = open(self.lock_path, 'a+b')
            if lock._try_lock(handle):
                self.handle = handle
                break
            handle.close()
            if attempt < tries:
                time.sleep(pause)
        if self.handle is None:
            return   # Runs unlisted.
        os.utime(self.lock_path)   # A fresh lock is never older than 10 s, so it is never taken for a free one.
        row = {'folder': folder_label(cwd, home, screen), 'client': client_label(client),
               'since': int(time.time() if now is None else now)}
        temporary = self.info_path.with_suffix('.tmp')
        temporary.write_text(json.dumps(row), encoding='utf-8')
        os.replace(temporary, self.info_path)

    @property
    def listed(self):
        return self.handle is not None

    def close(self):
        if self.handle is None:
            return
        try:
            self.info_path.unlink()   # The row goes first, while the lock is still held.
        except OSError:
            pass
        self.handle.close()
        self.handle = None
        try:
            self.lock_path.unlink()
        except OSError:
            pass


def _row(info_path):
    try:
        row = json.loads(info_path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return row if valid_session(row) else None


def listed(folder, now=None):
    """The rows of the sessions whose lock is held (oldest first, at most 20); free locks older than 10 s and their
    rows are deleted, a failed delete is ignored."""
    now = time.time() if now is None else now
    base = Path(folder) / SESSIONS
    if not base.is_dir():
        return []
    rows = []
    for lock_path in base.iterdir():
        if not LOCK_NAME.fullmatch(lock_path.name):
            continue
        info_path = lock_path.with_suffix('.json')
        if lock.is_held(lock_path):
            row = _row(info_path)
            if row is not None:
                rows.append(row)
            continue
        try:
            age = now - lock_path.stat().st_mtime
        except OSError:
            continue
        if age > FREE_AFTER:
            for path in (info_path, lock_path):
                try:
                    path.unlink()
                except OSError:
                    pass
    rows.sort(key=lambda row: (row['since'], row['folder'], row['client']))
    return rows[:MAX_SESSIONS]

