"""The browser switch and what it adds to the owner's own run (section 21 items 1 and 2).

`browser: true|false` in config.json, off by default; the terminal (`browser on|off`) and the Settings page call the
same set_switch. The own run always names Chrome: off adds --no-chrome; on adds --chrome, a settings file whose ask
rule makes every Claude in Chrome call need approval (beating the owner's allow rules and auto mode), the peer-node
approve tool as the permission prompt tool, `mcp --approve` and the chat port in the peer-node entry's env. The
delegated run (assistant.Run) never gets any of it.
"""
import json
import os
from pathlib import Path

from . import node as nodes
from .crypto import PeerError

KEY = 'browser'
PROMPT_TOOL = 'mcp__peer-node__approve'
PORT_ENV = 'PEER_CHAT_PORT'
SETTINGS_FILE = 'browser-settings.json'
ASK_RULE = {'permissions': {'ask': ['mcp__claude-in-chrome__*']}}
ON_LINE = ('Browser: on. Your own chat may use your Chrome browser through Claude in Chrome; every step waits for your '
           'Approve on the chat page. It does not work while Claude Code is in dontAsk mode.')
OFF_LINE = 'Browser: off. Your own chat runs without the Chrome browser tools.'
NEED_CLAUDE = 'Run assistant claude first: your own chat is answered by this machine\'s Claude Code.'


def is_on(config):
    return config.get(KEY) is True


def set_switch(folder, on):
    """browser on|off; on needs Claude Code as this machine's assistant."""
    config = nodes.read_config(folder)
    if on and (config.get('assistant') or {}).get('kind') != 'claude':
        raise PeerError(NEED_CLAUDE)
    config[KEY] = bool(on)
    nodes.write_config(folder, config)
    return [ON_LINE if on else OFF_LINE]


def switch_off(folder):
    """The backstop's own write (item 7): browser off, nothing else changed; a failed write is left to the run stop."""
    try:
        config = nodes.read_config(folder)
        config[KEY] = False
        nodes.write_config(folder, config)
    except (OSError, ValueError, PeerError):
        pass


def settings_file(folder):
    """The run's private settings file (in the data folder, owner only); written fresh before each browser run."""
    path = Path(folder).resolve() / 'run' / SETTINGS_FILE   # Absolute: the run starts in the home folder.
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.tmp')
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as out:
        json.dump(ASK_RULE, out)
    os.replace(temporary, path)
    return path


def flags(chrome):
    """The Chrome flags of the own run: chrome is None (off) or {'settings': path, 'port': n} (on)."""
    if not chrome:
        return ['--no-chrome']
    return ['--chrome', '--settings', str(chrome['settings']), '--permission-prompt-tool', PROMPT_TOOL]


def mcp_entry(mcp_command, chrome):
    """The peer-node entry of --mcp-config: with browser on, `mcp --approve` and the chat port in its env."""
    entry = {'command': mcp_command[0], 'args': list(mcp_command[1:])}
    if chrome:
        entry['args'].append('--approve')
        entry['env'] = {PORT_ENV: str(int(chrome['port']))}
    return entry
