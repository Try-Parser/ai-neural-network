"""The lines that connect an MCP client to this install, and Claude Code's hooks for the names of agents and workflows
(section 19.5); printed and shown to copy, never written into a client's settings."""
import json
from pathlib import Path
import sys

from . import identity
from .crypto import PeerError

SCRIPT = Path(__file__).resolve().parents[1] / 'peernode.py'
REMOVE = 'claude mcp remove --scope user peer-node'   # `claude mcp add` refuses a name that is there already.
# What the owner pastes into Claude Code; docs/README.md has the same sentence and block.
HOOKS_SENTENCE = 'Add these hooks to my user settings, keep every hook that is there, and show me the change first.'
HOOKS = '''{"hooks": {
  "SubagentStart": [{"hooks": [{"type": "mcp_tool", "server": "peer-node", "tool": "report_work", "timeout": 2,
    "input": {"event": "${hook_event_name}", "id": "${agent_id}", "name": "${agent_type}"}}]}],
  "SubagentStop": [{"hooks": [{"type": "mcp_tool", "server": "peer-node", "tool": "report_work", "timeout": 2,
    "input": {"event": "${hook_event_name}", "id": "${agent_id}", "name": "${agent_type}"}}]}],
  "Stop": [{"hooks": [{"type": "mcp_tool", "server": "peer-node", "tool": "report_work", "timeout": 2,
    "input": {"event": "${hook_event_name}", "id": "${agent_id}", "name": "${agent_type}", "tasks": "${background_tasks}"}}]}]
}}'''


def quoted(path):
    """The path in double quotes, which PowerShell, cmd, bash and zsh read alike once these characters are refused."""
    text = str(path)
    if any(char in text for char in '"$`!') or any(ord(char) < 32 for char in text):
        raise PeerError('A path of this install holds a quote, $, `, ! or a control character; type the command '
                        'yourself.')
    return '"%s"' % text


def _arguments(folder):
    """This data folder is named whenever it is not the default one: without it the client would start a server on
    another folder."""
    args = ['-I', '-B', str(SCRIPT)]
    if folder is not None and Path(folder).resolve() != identity.default_folder().resolve():
        args += ['--folder', str(Path(folder).resolve())]
    return args + ['mcp']


def _shell(python, args):
    return ' '.join(word if word in ('-I', '-B', '--folder', 'mcp') else quoted(word) for word in [python, *args])


def claude_line(folder=None, python=None):
    """The command that adds this server to Claude Code, for every project of this user."""
    return 'claude mcp add --scope user peer-node -- ' + _shell(python or sys.executable, _arguments(folder))


def mcp_lines(folder=None, python=None):
    """For every client the same command."""
    python, args = python or sys.executable, _arguments(folder)
    try:
        claude, other = claude_line(folder, python), _shell(python, args)
    except PeerError as error:   # The machine's own set-up goes on: only these two lines cannot be written safely.
        claude = other = str(error)
    return ('MCP server (no client setting is edited for you):\n'
            'Claude Code:  %s\n'
            'Codex (config.toml):\n[mcp_servers.peer-node]\ncommand = %s\nargs = %s\ntool_timeout_sec = 200\n'
            'Any other MCP client (stdio): %s\n' % (claude, json.dumps(python), json.dumps(args), other))
