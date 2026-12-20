"""Locks in the peer folder: serve's single instance (retry once after 1 s, then exit naming the holder) and the
one assistant run per machine shared by the chat page and delegated prompts (never waits: busy at once).
"""
from contextlib import contextmanager
import os
import sys
import time

if sys.platform == 'win32':
    import msvcrt
else:
    import fcntl

from .crypto import PeerError


def _try_lock(handle):
    try:
        if sys.platform == 'win32':
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


@contextmanager
def single_instance(path, retry_after=1.0):
    handle = open(path, 'a+b')
    try:
        if not _try_lock(handle):
            time.sleep(retry_after)   # A restart racing the old process.
            if not _try_lock(handle):
                try:
                    handle.seek(0)
                    holder = handle.read(20).decode('ascii', 'replace').strip() or 'unknown'
                except OSError:
                    holder = 'unknown'
                raise PeerError('serve is already running (process %s).' % holder)
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()).encode('ascii'))
        handle.flush()
        yield
    finally:
        handle.close()


@contextmanager
def try_hold(path):
    """Yields True while this process holds the lock, False at once when another holder has it."""
    handle = open(path, 'a+b')
    try:
        yield _try_lock(handle)
    finally:
        handle.close()


def is_held(path):
    """True while another process holds the lock (install refuses to replace a running hand-started serve)."""
    if not os.path.isfile(path):
        return False   # Never create the file: install writes nothing into the data folder.
    try:
        handle = open(path, 'a+b')
    except OSError:
        return False
    try:
        if _try_lock(handle):
            if sys.platform == 'win32':
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            return False
        return True
    finally:
        handle.close()
