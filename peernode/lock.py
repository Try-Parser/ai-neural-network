"""Locks in the peer folder: serve's single instance (retry once after 1 s, then exit naming the holder) and the
one assistant run per machine shared by the chat page and delegated prompts (busy after 3 tries 100 ms apart, which
outlast the status maker's brief probe of the same lock); and replacing a file that a reader may hold for a moment.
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


def replace_file(temporary, target, tries=3, pause=0.1):
    """os.replace, tried again after pause (a reader may hold the target open on Windows); the temporary file is
    removed when every try fails."""
    for attempt in range(tries + 1):
        try:
            os.replace(temporary, target)
            return
        except OSError:
            if attempt == tries:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
                raise
            time.sleep(pause)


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
def try_hold(path, tries=0, pause=0.1):
    """Yields True while this process holds the lock, False when another holder has it after `tries` more tries
    `pause` seconds apart (is_held probes take the lock for a moment)."""
    handle = open(path, 'a+b')
    try:
        held = _try_lock(handle)
        for _ in range(tries):
            if held:
                break
            time.sleep(pause)
            held = _try_lock(handle)
        yield held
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
