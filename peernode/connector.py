"""The lines that connect an MCP client to this install; printed and shown to copy, never written into a client's settings."""
import json
from pathlib import Path
import sys

from . import identity

SCRIPT = Path(__file__).resolve().parents[1] / 'peernode.py'


def mcp_lines(folder=None, python=None):
    """For every client the same command, with this data folder named whenever it is not the default one: without it the
    client would start a server on another folder. Claude Code gets it for every project of this user."""
    python = python or sys.executable
    args = ['-I', '-B', str(SCRIPT)]
    if folder is not None and Path(folder).resolve() != identity.default_folder().resolve():
        args += ['--folder', str(Path(folder).resolve())]
    args.append('mcp')
    return ('MCP server (no client setting is edited for you):\n'
            'Claude Code:  claude mcp add-json --scope user peer-node \'%s\'\n'
            'Codex (config.toml):\n[mcp_servers.peer-node]\ncommand = %s\nargs = %s\ntool_timeout_sec = 200\n'
            'Any other MCP client (stdio): %s\n' % (
                json.dumps({'command': python, 'args': args}), json.dumps(python), json.dumps(args),
                ' '.join(word if word in ('-I', '-B', '--folder', 'mcp') else '"%s"' % word for word in [python, *args])))
