"""The lines and hooks that connect a client (connector.py): what a real shell passes on, the data folder they name, and
where the owner finds them later."""
import base64
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import peer_fixture as fixture
from peernode import connector, identity
from peernode.crypto import PeerError
from settings_fixture import Page

ROOT = Path(__file__).resolve().parents[1]
ODD = "it's a folder"   # A space and an apostrophe, as in a user's name.


class ConnectorTests(unittest.TestCase):
    def arguments(self, line, shell):
        """What `shell` passes on when the printed line is pasted there: a script in place of claude prints its arguments."""
        self.assertTrue(line.startswith('claude '))
        with tempfile.TemporaryDirectory() as temp:
            script = Path(temp) / 'argv.py'
            script.write_text('import json, sys; print(json.dumps(sys.argv[1:]))')
            if shell == 'powershell':
                pasted = '& "%s" -I "%s" %s' % (sys.executable, script, line[7:])
                command = [shutil.which('powershell'), '-NoProfile', '-NonInteractive', '-EncodedCommand',
                           base64.b64encode(pasted.encode('utf-16-le')).decode()]
            else:
                command = ['sh', '-c', '"%s" -I "%s" %s' % (sys.executable, script, line[7:])]
            done = subprocess.run(command, capture_output=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def wanted(self, python, script, folder):
        return ['mcp', 'add', '--scope', 'user', 'peer-node', '--', python, '-I', '-B', str(script), '--folder',
                str(folder), 'mcp']

    def test_the_printed_claude_line_reaches_claude_whole_from_the_shell_it_is_pasted_in(self):
        base = Path(tempfile.gettempdir()).resolve() / ODD
        python, script, folder = str(base / 'python'), base / 'app' / 'peernode.py', base / 'data'
        with patch.object(connector, 'SCRIPT', script):
            line = re.search(r'^Claude Code:  (.+)$', connector.mcp_lines(folder, python), re.M)[1]
        shells = [name for name in ('powershell',) if sys.platform == 'win32' and shutil.which(name)]   # 5.1, not pwsh.
        shells += [] if sys.platform == 'win32' else ['sh']
        if not shells:
            self.skipTest('No shell of this system to paste into.')
        for shell in shells:
            with self.subTest(shell):
                self.assertEqual(self.arguments(line, shell), self.wanted(python, script, folder))

    def test_a_path_no_shell_line_can_hold_is_said_and_stops_nothing(self):
        for char in '"$`!\n':
            with self.subTest(char):
                text = connector.mcp_lines(Path('/a' + char + 'b'), '/usr/bin/python3')
                self.assertNotIn('claude mcp', text)
                self.assertIn('type the command yourself', text)
                self.assertIn('[mcp_servers.peer-node]', text)
                with self.assertRaises(PeerError):
                    connector.claude_line(Path('/a' + char + 'b'), '/usr/bin/python3')

    def test_the_settings_page_has_it_for_a_machine_set_up_long_ago(self):
        net = fixture.Network(self)
        member = net.member('alice')
        connect = Page(self, member.folder).state()['connect']
        self.assertEqual(connect['command'], connector.claude_line(member.folder))
        self.assertIn(connect['command'], '\n'.join(connect['lines']))
        self.assertIn(str(member.folder.resolve()), connect['command'])
        self.assertEqual((connect['sentence'], connect['hooks']), (connector.HOOKS_SENTENCE, connector.HOOKS))
        code, body = Page(self, member.folder).request('/api/settings', key=False)
        self.assertEqual(code, 401)
        self.assertNotIn(b'connect', body)

    def test_every_client_line_names_a_data_folder_that_is_not_the_default(self):
        folder = Path('elsewhere').resolve()
        lines = connector.mcp_lines(folder, 'python3')
        self.assertIn('claude mcp add --scope user peer-node -- "python3" -I -B "%s" --folder "%s" mcp\n'
                      % (connector.SCRIPT, folder), lines)
        self.assertEqual(json.loads(re.search(r'\nargs = (.*)\n', lines)[1]),
                         ['-I', '-B', str(connector.SCRIPT), '--folder', str(folder), 'mcp'])
        self.assertIn('--folder "%s" mcp\n' % folder, lines)
        for default in (None, identity.default_folder()):
            self.assertNotIn('--folder', connector.mcp_lines(default))

    def test_the_hooks_in_the_readme_are_the_ones_this_version_reads(self):
        text = (ROOT / 'docs/README.md').read_text(encoding='utf-8')
        self.assertIn('```json\n%s\n```' % connector.HOOKS, text)
        self.assertIn('paste: "%s"' % connector.HOOKS_SENTENCE, ' '.join(text.split()))
        self.assertIn('claude mcp add --scope user peer-node -- "<python>" -I -B "<app>/peernode.py" --folder "<folder>" mcp', text)
        block = json.loads(connector.HOOKS)['hooks']
        self.assertEqual(set(block), {'SubagentStart', 'SubagentStop', 'Stop'})
        for event, groups in block.items():
            hook, = groups[0]['hooks']
            wanted = {'event': '${hook_event_name}', 'id': '${agent_id}', 'name': '${agent_type}'}
            if event == 'Stop':
                wanted['tasks'] = '${background_tasks}'
            self.assertEqual(hook, {'type': 'mcp_tool', 'server': 'peer-node', 'tool': 'report_work', 'timeout': 2,
                                    'input': wanted})


if __name__ == '__main__':
    unittest.main()
