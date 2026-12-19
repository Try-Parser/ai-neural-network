"""`peernode.py install` and `remove`: a stdlib copy into the per-user app folder; no PATH, profile or registry edit.

Deleting a folder acts only on a real directory (never a link, junction or reparse point) holding its marker:
`peernode.py` for the app folder, `peer.sqlite3` for the data folder. The data folder is never touched by install.
"""
import os
from pathlib import Path
import shutil
import stat
import sys

from . import lock
from .crypto import PeerError, find_openssl, floor_check
from .identity import ISSUED, NETWORK_KEY
from .service import Service

APP_MARKER, DATA_MARKER = 'peernode.py', 'peer.sqlite3'


def app_folder(platform=sys.platform, home=None, environment=os.environ):
    home = Path(home) if home else Path.home()
    if platform == 'win32':
        return Path(environment.get('LOCALAPPDATA') or home / 'AppData' / 'Local') / 'Programs' / 'peer-node'
    if platform == 'darwin':
        return home / 'Library' / 'Application Support' / 'peer-node' / 'app'
    return home / '.local' / 'share' / 'peer-node' / 'app'


def is_link(path):
    """A symlink, junction or any other reparse point."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    attributes = getattr(info, 'st_file_attributes', 0)
    return bool(attributes & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400)) if os.name == 'nt' else False


def safe_delete(path, marker):
    path = Path(path)
    if is_link(path) or not path.is_dir() or not (path / marker).is_file() or is_link(path / marker):
        raise PeerError('Refused to delete %s: not a real folder holding %s.' % (path, marker))
    shutil.rmtree(path)


def copy_tree(source, target):
    target.mkdir(parents=True)
    shutil.copy2(source / 'peernode.py', target / 'peernode.py')
    shutil.copytree(source / 'peernode', target / 'peernode', ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    (target / 'docs').mkdir()
    shutil.copy2(source / 'docs' / 'README.md', target / 'docs' / 'README.md')


def install(source, data_folder, target=None, service=None, finder=find_openssl, out=print):
    floor_check()
    openssl = finder()
    source, target = Path(source).resolve(), Path(target or app_folder())
    service = service or Service(target)
    if target.exists() and (is_link(target) or not (target / APP_MARKER).is_file()):
        raise PeerError('%s exists but is not a peer-node app folder; nothing was changed.' % target)
    was_running = service.running()
    if was_running:
        service.stop()
    try:   # Every way out restarts a service that was running before.
        if lock.is_held(Path(data_folder) / 'serve.lock'):
            raise PeerError('serve is running by hand (lock in %s); stop it first. Nothing was copied.' % data_folder)
        fresh, old = target.with_name(target.name + '.new'), target.with_name(target.name + '.old')
        for leftover in (fresh, old):
            if leftover.exists():
                safe_delete(leftover, APP_MARKER)
        try:
            copy_tree(source, fresh)
            if target.exists():
                os.replace(target, old)
            try:
                os.replace(fresh, target)
            except OSError:
                if old.exists():
                    os.replace(old, target)
                raise
        except OSError as error:
            if fresh.exists() and not is_link(fresh):
                shutil.rmtree(fresh, ignore_errors=True)
            raise PeerError('Install failed (%s); the old app folder is unchanged.' % type(error).__name__) from None
        if old.exists():
            safe_delete(old, APP_MARKER)
    finally:
        if was_running:
            service.start()
    out('Installed into %s\nPython: %s\nOpenSSL: %s\n\nNext:\n  "%s" -I -B "%s" init --name <member-name>\n'
        'Restart open MCP sessions to load the new code.\nRemove: "%s" -I -B "%s" remove'
        % (target, sys.executable, openssl, sys.executable, target / APP_MARKER, sys.executable, target / APP_MARKER))
    return target


def remove(app, data_folder, share_off=None, service=None, purge=False, read=input, out=print):
    """share off first while sharing, then the service, the app folder and (with --purge-data and yes) the data."""
    app, data_folder = Path(app), Path(data_folder)
    if purge and ((data_folder / NETWORK_KEY).exists() or (data_folder / ISSUED).exists()):
        raise PeerError('Refused: %s and %s are in %s; move them to the offline backup first.'
                        % (NETWORK_KEY, ISSUED, data_folder))
    if share_off is not None:
        try:
            share_off()
        except PeerError as error:   # Offline: the address entry stays live until the owner revokes it.
            out('share off did not reach the network: %s (continuing).' % error)
    (service or Service(app)).remove()
    if app.exists():
        safe_delete(app, APP_MARKER)
        out('Removed %s.' % app)
    if purge:
        if read('Type yes to delete %s and every key and entry in it: ' % data_folder).strip().lower() != 'yes':
            out('Data folder kept.')
        else:
            safe_delete(data_folder, DATA_MARKER)
            out('Removed %s.' % data_folder)
    else:
        out('Data folder kept: %s' % data_folder)
    out('Remove the peer-node entry from your MCP clients by hand (claude mcp remove peer-node; the '
        '[mcp_servers.peer-node] block in Codex config.toml).')
