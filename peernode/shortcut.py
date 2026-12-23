"""`chat --shortcut`: one file to double-click that runs this install's `chat` command in a terminal window.

Windows: a .cmd on the user's Desktop; macOS: a .command file there; Linux: an entry in the applications menu. It holds
the command only, never a page key (chat makes a new one per start). It is ours when it names this install's
peernode.py; a file with its name that is not ours is never overwritten or deleted.
"""
import os
from pathlib import Path
import sys
import uuid

from .crypto import PeerError
from .setup import quoted

if sys.platform == 'win32':   # Needed only there; a small Linux Python may lack it.
    import ctypes

NAMES = {'win32': 'Peer node chat.cmd', 'darwin': 'Peer node chat.command'}
MENU_NAME = 'peer-node-chat.desktop'
DESKTOP_ID = uuid.UUID('B4BFCC3A-DB2C-424C-B029-7FE99A87C641')   # Windows' name for the Desktop folder.
NOTE = 'Keep this window open: closing it stops the chat page.'
WAIT = "{ printf 'Press Enter to close this window. '; read -r answer; }"   # After a refusal, so it can be read.
# chcp: cmd reads the lines below it as UTF-8. Full path, then cd: Windows looks for a program named without a path in
# the current folder first, and a double-click starts in the Desktop folder, where any download may lie.
WINDOWS = ('@echo off\r\nsetlocal DisableDelayedExpansion\r\n"%SystemRoot%\\System32\\chcp.com" 65001 >nul\r\n'
           'cd /d "%SystemRoot%\\System32"\r\n'
           'title Peer node chat - closing this window stops the page\r\necho {note}\r\n{command}\r\n'
           'if not "%errorlevel%"=="0" pause\r\n')
MAC = '#!/bin/sh\necho \'{note}\'\n{command} || {wait}\n'
# Exec is unescaped twice (string, then quoting), so \\" is a " of the sh script and \\$ is its $.
LINUX = ('[Desktop Entry]\nType=Application\nName=Peer node chat\nComment={note}\nTerminal=true\nCategories=Network;\n'
         'Exec=/bin/sh -c "echo \'{note}\'; \\\\"\\\\$@\\\\" || {wait}" sh {command}\n')


def windows_desktop():
    """The real Desktop folder: Windows may have moved it (OneDrive)."""
    found = ctypes.c_wchar_p()
    code = ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.c_char_p(DESKTOP_ID.bytes_le), 0, None, ctypes.byref(found))
    try:
        if code != 0 or not found.value:
            raise PeerError('Windows did not name a Desktop folder; nothing was written.')
        return Path(found.value)
    finally:
        ctypes.windll.ole32.CoTaskMemFree(found)


def launcher_path(platform=sys.platform, home=None):
    if platform == 'win32':
        return windows_desktop() / NAMES[platform]
    home = Path(home) if home else Path.home()
    if platform == 'darwin':
        return home / 'Desktop' / NAMES[platform]
    return home / '.local' / 'share' / 'applications' / MENU_NAME


def word(path, platform):
    """One path in double quotes for the launcher: cmd and a desktop entry read % as their own sign, sh and a desktop
    entry read a backslash; what quoted() refuses would end the quotes or run a command."""
    text = quoted(path)
    if platform != 'win32' and '\\' in text:
        raise PeerError('A path of this install holds a backslash; type the command yourself.')
    return text if platform == 'darwin' else text.replace('%', '%%')


def content(script, folder, port, platform, python=None):
    command = ' '.join([word(python or sys.executable, platform), '-I -B', word(script, platform), '--folder',
                        word(folder, platform), 'chat --port %d' % port])
    text = WINDOWS if platform == 'win32' else MAC if platform == 'darwin' else LINUX
    try:
        return text.format(note=NOTE, wait=WAIT, command=command).encode('utf-8')
    except UnicodeEncodeError:
        raise PeerError('A path of this install is not plain text; type the command yourself.') from None


def is_ours(path, script, platform):
    if path.is_symlink() or not path.is_file():
        return False
    with open(path, 'rb') as file:
        return word(script, platform).encode('utf-8', 'replace') in file.read(65536)


def write(script, folder, port, path=None, platform=sys.platform):
    """Write the launcher (again, when it is ours) and return the lines to show."""
    if not 1 <= port <= 65535:
        raise PeerError('--port is a number from 1 to 65535.')
    folder = Path(folder).resolve()
    if not folder.is_dir():   # chat needs it, and a wrong --folder would show only at the double-click.
        raise PeerError('There is no data folder %s yet; run init or assistant first, or check --folder.' % folder)
    path = Path(path or launcher_path(platform))
    data = content(script, folder, port, platform)
    try:
        if os.path.lexists(path):
            if not is_ours(path, script, platform):
                raise PeerError('%s is there already and is not from this install; move or rename it first. Nothing was '
                                'changed.' % path)
            path.unlink()
        if platform not in NAMES:
            path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, 'xb') as file:   # x: never through a link or over a file made meanwhile.
            file.write(data)
        if platform == 'darwin':
            path.chmod(0o755)
    except OSError as error:
        raise PeerError('The shortcut %s could not be written (%s).' % (path, type(error).__name__)) from None
    where = ('Double-click it to open' if platform in NAMES else 'Choose Peer node chat in your applications menu to open')
    return ['Shortcut: %s' % path, '%s the chat page in your browser. %s' % (where, NOTE),
            'To remove the shortcut, delete that file.']


def remove(script, path=None, platform=sys.platform):
    """For `remove`: delete the launcher only when it is ours; nothing here may stop the rest of a remove."""
    try:
        path = Path(path or launcher_path(platform))
        if not is_ours(path, script, platform):
            return []
        path.unlink()
    except PeerError:   # No Desktop folder, or a path no launcher of ours can hold.
        return []
    except OSError:
        return ['The shortcut %s could not be deleted; delete it yourself.' % path]
    return ['Removed %s.' % path]
