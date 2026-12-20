"""Claude run connector: exact argument list, environment, the init check, streaming, limits, deadline and Stop."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import claude_fixture as fc
import peer_fixture   # noqa: F401  (puts the project on sys.path)
from peernode import assistant

SESSION = "You've hit your session limit · resets "


def alive(pid):
    if sys.platform == 'win32':
        out = subprocess.run(['tasklist', '/FI', 'PID eq %d' % pid, '/NH'], capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:   # A zombie left for its parent is not running.
        return open('/proc/%d/stat' % pid).read().split(')')[-1].split()[0] != 'Z'
    except OSError:
        return True


class ConnectorTests(unittest.TestCase):
    def run_plan(self, lines, prompt='hello', stopped=lambda: False, deadline=assistant.DEADLINE, **options):
        environ, record, folder = fc.plan(self, lines, **options)
        run = assistant.Run(fc.FAKE_COMMAND, ['mcp-cmd', '--chat'], folder / 'run', prompt, deadline=deadline,
                            environ=environ)
        chunks = list(run.events(stopped=stopped))
        return run, chunks, record

    def test_exact_argument_list_no_shell_and_prompt_only_on_stdin(self):
        expected = ['claude', '-p', '--output-format', 'stream-json', '--verbose', '--include-partial-messages',
                    '--no-session-persistence', '--strict-mcp-config', '--mcp-config',
                    '{"mcpServers": {"peer-node": {"command": "py", "args": ["-I", "mcp", "--chat"]}}}', '--tools', '',
                    '--allowedTools', 'mcp__peer-node__ask_peers', '--permission-mode', 'dontAsk',
                    '--permission-prompts', 'none', '--disable-slash-commands', '--restricted', '--settings',
                    '{"disableAllHooks": true, "claudeMdExcludes": ["**"], "autoMemoryEnabled": false, '
                    '"includeGitInstructions": false}',
                    '--system-prompt', assistant.SYSTEM_PROMPT, '--max-turns', '6']
        self.assertEqual(assistant.argv(['claude'], ['py', '-I', 'mcp', '--chat']), expected)
        run, chunks, record = self.run_plan(['fixture:claude-2.1.281-text.jsonl'], prompt='SECRET-PROMPT-TEXT')
        seen = json.loads(record.read_text(encoding='utf-8'))
        self.assertEqual(seen['stdin'], 'SECRET-PROMPT-TEXT')
        self.assertNotIn('SECRET-PROMPT-TEXT', ' '.join(seen['argv']))
        self.assertTrue(seen['cwd'].endswith('run'))
        self.assertEqual((run.status, chunks), ('ok', ['ok']))

    def test_child_environment_drops_the_retry_watchdog_and_sets_the_switches(self):
        parent = {'PATH': 'x', 'CLAUDE_CODE_RETRY_WATCHDOG': '1', 'CLAUDE_CODE_RETRY_WATCHDOG_MAX_MS': '9'}
        env = assistant.child_env(parent)
        self.assertFalse([name for name in env if name.startswith('CLAUDE_CODE_RETRY_WATCHDOG')])
        self.assertEqual((env['CLAUDE_CODE_DISABLE_CLAUDE_MDS'], env['CLAUDE_CODE_DISABLE_AUTO_MEMORY'],
                          env['ENABLE_CLAUDEAI_MCP_SERVERS'], env['PATH']), ('1', '1', 'false', 'x'))
        environ, record, folder = fc.plan(self, ['fixture:claude-2.1.281-text.jsonl'])
        environ['CLAUDE_CODE_RETRY_WATCHDOG'] = '1'
        list(assistant.Run(fc.FAKE_COMMAND, ['m'], folder / 'run', 'p', environ=environ).events())
        seen = json.loads(record.read_text(encoding='utf-8'))['env']
        self.assertNotIn('CLAUDE_CODE_RETRY_WATCHDOG', seen)
        self.assertEqual(seen['CLAUDE_CODE_DISABLE_CLAUDE_MDS'], '1')

    def test_git_context_is_switched_off_and_git_stops_at_the_data_folder(self):
        self.assertIs(assistant.SETTINGS['includeGitInstructions'], False)
        environ, record, folder = fc.plan(self, ['fixture:claude-2.1.281-text.jsonl'])
        environ.update(GIT_DIR='/elsewhere/.git', GIT_WORK_TREE='/elsewhere')
        list(assistant.Run(fc.FAKE_COMMAND, ['m'], folder / 'run', 'p', environ=environ).events())
        seen = json.loads(record.read_text(encoding='utf-8'))['env']
        self.assertEqual(seen['CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS'], '1')
        self.assertEqual(Path(seen['GIT_CEILING_DIRECTORIES']).resolve(), folder.resolve())
        self.assertFalse({'GIT_DIR', 'GIT_WORK_TREE'} & set(seen))

    def test_recorded_tool_run_streams_text_deltas_in_order(self):
        events = fc.recorded('claude-2.1.281-tool.jsonl')
        expected = [e['event']['delta']['text'] for e in events if e.get('type') == 'stream_event'
                    and e['event'].get('delta', {}).get('type') == 'text_delta']
        run, chunks, _ = self.run_plan(['fixture:claude-2.1.281-tool.jsonl'])
        self.assertEqual((run.status, chunks), ('ok', expected))

    def test_init_check_stops_before_any_output(self):
        bad = {'tools': {'tools': ['mcp__peer-node__ask_peers', 'Read']},
               'missing': {'tools': []},
               'plugin': {'plugins': fc.init_event()['plugins'] + [{'name': 'x', 'path': '/p', 'source': 'x@shop'}]},
               'server': {'mcp_servers': [{'name': 'peer-node'}, {'name': 'other'}]},
               'skill': {'skills': ['deploy']}, 'command': {'slash_commands': ['/deploy']},
               'no skills field': {'skills': None}}
        for name, change in bad.items():
            with self.subTest(name):
                run, chunks, _ = self.run_plan([fc.init_event(**change), fc.text('leak'), fc.result('leak')])
                self.assertEqual((run.status, chunks), ('failed', []))
        run, chunks, _ = self.run_plan([fc.text('early'), fc.init_event(), fc.result('x')])
        self.assertEqual((run.status, chunks), ('failed', []))
        ending = fc.init_event(tools=['mcp__peer-node__ask_peers', 'EndConversation'])
        run, chunks, _ = self.run_plan([ending, fc.text('fine'), fc.result('fine')])
        self.assertEqual((run.status, chunks), ('ok', ['fine']))
        self.assertEqual(len(fc.init_event()['plugins']), 3)   # The three built-ins seen at 2.1.281 pass.

    def test_every_demo_plan_passes_the_init_check(self):   # A demo plan that fails it ends every demo run failed.
        plans = sorted((peer_fixture.ROOT / 'demo' / 'plans').glob('*.json'))
        self.assertTrue(plans)
        for path in plans:
            with self.subTest(path.name):
                lines = json.loads(path.read_text(encoding='utf-8'))['lines']
                inits = [line for line in lines if line.get('type') == 'system' and line.get('subtype') == 'init']
                self.assertEqual(len(inits), 1)
                self.assertTrue(assistant.init_ok(inits[0]))

    def test_limit_texts_and_reset_times(self):
        now = fc.at(2026, 12, 20, 10)   # A Sunday, local time.
        for kind in ('session', 'weekly', 'Opus', 'Sonnet'):
            with self.subTest(kind):
                text = "You've hit your %s limit · resets 3:45pm" % kind
                self.assertEqual(assistant.limit_until(text, now), fc.at(2026, 12, 20, 15, 45))
        self.assertEqual(assistant.limit_until(SESSION + '9am', now), fc.at(2026, 12, 21, 9))
        self.assertEqual(assistant.limit_until(SESSION + 'Mon 12:00am', now), fc.at(2026, 12, 21, 0))
        self.assertEqual(assistant.limit_until(SESSION + 'Sun 9:00am', now), fc.at(2026, 12, 27, 9))
        self.assertEqual(assistant.limit_until('API Error: ' + SESSION + '3:45pm', now), fc.at(2026, 12, 20, 15, 45))
        self.assertEqual(assistant.limit_until(SESSION + 'soon', now), int(now) + 3600)
        for what in assistant.SPEND_LIMITS:
            with self.subTest(what):
                text = "You've hit your " + what
                self.assertEqual(assistant.limit_until(text, now), int(now) + 3600)
                self.assertEqual(assistant.limit_until(text + ' · your monthly limit resets 3:45pm', now),
                                 fc.at(2026, 12, 20, 15, 45))
        for other in ('Server is temporarily limiting requests', 'API Error: 500 something', 'you\'ve hit your session '
                      'limit · resets 3pm', 'Answer: ' + SESSION + '3pm'):
            with self.subTest(other):
                self.assertIsNone(assistant.limit_until(other, now))

    def test_a_limit_is_read_only_from_an_error_result_never_from_the_model(self):
        limit = SESSION + '3:45pm'
        cases = {'success with limit text': ([fc.text(limit), fc.result(limit)], 'ok'),
                 'turn limit, model-written limit text': ([fc.assistant_text(limit), fc.result(
                     None, error=True, subtype='error_max_turns')], 'failed'),
                 'turn limit with the text in result': ([fc.result(limit, True, 'error_max_turns')], 'failed'),
                 'error result, nothing streamed': ([fc.result(limit, error=True)], 'limited'),
                 'error result, the line was streamed': ([fc.text('Sure: ' + limit + '\n'), fc.result(
                     limit, error=True)], 'failed'),
                 'error result with no text, model wrote it': ([fc.assistant_text(limit), fc.result(
                     None, error=True)], 'failed'),
                 'error result, the model wrote the line in its turn only': ([fc.assistant_text(
                     'Sure: ' + limit), fc.result(limit, error=True)], 'failed')}
        for name, (lines, expected) in cases.items():
            with self.subTest(name):
                run, _, _ = self.run_plan([fc.init_event()] + lines)
                self.assertEqual(run.status, expected)
                self.assertEqual(run.until is not None, expected == 'limited')

    def test_a_null_line_is_ignored_and_a_cli_that_cannot_start_fails(self):
        run, chunks, _ = self.run_plan([fc.init_event(), None, fc.text('after'), fc.result('after')])
        self.assertEqual((run.status, chunks), ('ok', ['after']))
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        run = assistant.Run([str(folder / 'no-such-claude')], ['m'], folder / 'run', 'p')
        self.assertEqual((list(run.events()), run.status), ([], 'failed'))
        run.stop()   # Nothing started: harmless.

    def test_run_outcomes_limited_failed_and_retries(self):
        retry = {'type': 'system', 'subtype': 'api_retry', 'attempt': 1, 'error': 'rate_limit'}
        run, _, _ = self.run_plan([fc.init_event(), retry, retry, fc.text('a'), fc.result('a')])
        self.assertEqual(run.status, 'ok')   # api_retry, rate_limit included, is never a limit.
        run, _, _ = self.run_plan([fc.init_event(), fc.result(SESSION + '3:45pm', error=True)])
        self.assertEqual(run.status, 'limited')
        self.assertGreater(run.until, time.time())
        run, _, _ = self.run_plan([fc.init_event(), fc.result('Server is temporarily limiting requests', True)])
        self.assertEqual(run.status, 'failed')
        run, _, _ = self.run_plan([fc.init_event(), fc.result('unknown failure', error=True)])
        self.assertEqual(run.status, 'failed')
        run, _, _ = self.run_plan([fc.init_event(), fc.text('cut')])
        self.assertEqual(run.status, 'failed')   # No result event.

    def test_deadline_and_stop_end_the_whole_process_tree(self):
        started = time.monotonic()
        run, chunks, _ = self.run_plan([fc.init_event(), fc.text('slow')], hold=60, deadline=2)
        self.assertEqual((run.status, chunks), ('failed', ['slow']))
        self.assertLess(time.monotonic() - started, 30)
        self.assertIsNotNone(run.process.poll())
        pidfile = Path(tempfile.mkdtemp()) / 'grandchild.pid'
        self.addCleanup(shutil.rmtree, pidfile.parent, True)
        environ, _, folder = fc.plan(self, [fc.init_event(), fc.text('one')], hold=60, grandchild=str(pidfile))
        run = assistant.Run(fc.FAKE_COMMAND, ['m'], folder / 'run', 'p', environ=environ)
        seen = []
        for chunk in run.events(stopped=lambda: bool(seen) and pidfile.exists() and pidfile.read_text().strip() != ''):
            seen.append(chunk)
        self.assertEqual((run.status, seen), ('stopped', ['one']))
        pid = int(pidfile.read_text())
        deadline = time.monotonic() + 10
        while alive(pid) and time.monotonic() < deadline:
            time.sleep(0.2)
        self.assertFalse(alive(pid), 'a grandchild of the CLI outlived Stop')

    def test_a_stop_before_or_while_the_cli_starts_halts_the_run(self):
        environ, _, folder = fc.plan(self, [fc.init_event(), fc.text('never')], hold=60)
        run = assistant.Run(fc.FAKE_COMMAND, ['m'], folder / 'run', 'p', deadline=5, environ=environ)
        run.stop()   # The page closed before events() started the CLI: it never starts.
        self.assertEqual((list(run.events()), run.status, run.process), ([], 'stopped', None))
        run = assistant.Run(fc.FAKE_COMMAND, ['m'], folder / 'run', 'p', deadline=5, environ=environ)
        real, calls = subprocess.Popen, []

        def popen(*args, **options):   # The stop lands between the halted check and Popen (the start race).
            if not calls:
                calls.append(run.stop())
            return real(*args, **options)

        started = time.monotonic()
        with patch.object(assistant.subprocess, 'Popen', popen):
            chunks = list(run.events())
        self.assertEqual((chunks, run.status), ([], 'stopped'))
        self.assertIsNotNone(run.process.poll())
        self.assertLess(time.monotonic() - started, 4)

    def test_windows_stop_runs_taskkill_with_the_exact_argument_list(self):
        process, runner = Mock(pid=4321), Mock()
        process.poll.return_value = None
        with patch.object(assistant.sys, 'platform', 'win32'):
            assistant.kill_tree(process, run=runner)
        self.assertEqual(runner.call_args[0][0], ['taskkill', '/T', '/F', '/PID', '4321'])

    def test_pin_refuses_an_older_cli_and_records_path_and_version(self):
        old = Mock(return_value=Mock(stdout='2.1.200 (Claude Code)\n'))
        with self.assertRaises(assistant.AssistantError) as caught:
            assistant.pin(find=lambda name: '/opt/claude', run=old, platform='linux')
        self.assertIn('2.1.200', str(caught.exception))
        self.assertIn('2.1.281', str(caught.exception))
        current = Mock(return_value=Mock(stdout='2.1.281 (Claude Code)'))
        good = assistant.pin(find=lambda name: '/opt/claude', run=current, platform='linux')
        self.assertEqual((good['kind'], good['version']), ('claude', '2.1.281'))
        self.assertTrue(os.path.isabs(good['path']))
        with self.assertRaises(assistant.AssistantError):
            assistant.pin(find=lambda name: None)

    def test_windows_pin_takes_only_the_native_exe_and_never_the_current_folder(self):
        current = Mock(return_value=Mock(stdout='2.1.281 (Claude Code)'))
        for wrapper in ('claude.cmd', 'claude.bat', 'claude.ps1', 'claude'):
            with self.subTest(wrapper), self.assertRaises(assistant.AssistantError) as caught:
                assistant.pin(find=lambda name: os.path.join(tempfile.gettempdir(), wrapper), run=current,
                              platform='win32')
            self.assertIn('install the native build', str(caught.exception))
        found = assistant.pin(find=lambda name: os.path.join(tempfile.gettempdir(), 'claude.exe'), run=current,
                              platform='win32')
        self.assertTrue(found['path'].endswith('claude.exe'))
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        (folder / 'claude.exe').write_text('x')
        (folder / 'claude').write_text('x')
        (folder / 'claude').chmod(0o755)
        empty = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, empty, True)
        before = os.getcwd()
        os.chdir(folder)   # A claude in the current folder (where Windows' own lookup looks first) is never taken.
        try:
            for path in ('', '.', 'relative' + os.sep + 'bin', str(empty)):
                for platform in ('win32', 'linux'):
                    with self.subTest(path=path, platform=platform):
                        self.assertIsNone(assistant.find_claude(environ={'PATH': path}, platform=platform))
        finally:
            os.chdir(before)
        self.assertEqual(assistant.find_claude(environ={'PATH': str(folder)}, platform='win32'),
                         str(folder / 'claude.exe'))



LOCKED_ONLY = ('--restricted', '--strict-mcp-config', '--tools', '--allowedTools', '--permission-mode',
               '--permission-prompts', '--disable-slash-commands', '--settings', '--system-prompt', '--max-turns')


class OwnRunTests(unittest.TestCase):
    """The owner's own prompts (section 18.3a): his Claude Code as he runs it; delegated prompts keep Run."""

    def own_plan(self, lines, environ_changes=None, **options):
        environ, record, folder = fc.plan(self, lines, **options)
        environ.update(environ_changes or {})
        home = folder / 'home'
        home.mkdir()
        run = assistant.OwnRun(fc.FAKE_COMMAND, ['mcp-cmd', '--chat'], 'PROMPT', environ=environ, home=home)
        chunks = list(run.events())
        return run, chunks, record, home

    def test_own_argument_list_is_the_owners_claude_code_plus_the_peer_node_search(self):
        expected = ['claude', '-p', '--output-format', 'stream-json', '--verbose', '--include-partial-messages',
                    '--no-session-persistence', '--mcp-config',
                    '{"mcpServers": {"peer-node": {"command": "py", "args": ["-I", "mcp"]}}}',
                    '--allowedTools', 'mcp__peer-node__ask_peers,mcp__peer-node__peer_status',
                    '--append-system-prompt', assistant.OWN_SYSTEM_PROMPT]
        self.assertEqual(assistant.owner_argv(['claude'], ['py', '-I', 'mcp']), expected)
        self.assertNotIn('ask_machine', ' '.join(expected))   # Never pre-allowed (section 19.3).
        self.assertFalse((set(LOCKED_ONLY) - {'--allowedTools'}) & set(expected))
        self.assertTrue(set(LOCKED_ONLY) <= set(assistant.argv(['claude'], ['py'])))   # The locked list is unchanged.

    def test_own_run_uses_the_home_folder_the_long_deadline_and_the_owners_environment(self):
        default = assistant.OwnRun(['claude'], ['m'], 'p')
        self.assertEqual((default.folder, default.deadline), (str(Path.home()), 600.0))
        self.assertEqual(assistant.OWN_DEADLINE, 600.0)
        self.assertEqual(assistant.Run(['claude'], ['m'], 'x', 'p').deadline, 180.0)
        run, chunks, record, home = self.own_plan(
            ['fixture:claude-2.1.281-text.jsonl'],
            {'CLAUDE_CODE_RETRY_WATCHDOG': '1', 'CLAUDE_CODE_RETRY_WATCHDOG_MAX_MS': '9', 'GIT_DIR': '/repo/.git'})
        seen = json.loads(record.read_text(encoding='utf-8'))
        self.assertEqual((run.status, chunks, seen['stdin']), ('ok', ['ok'], 'PROMPT'))
        self.assertEqual(Path(seen['cwd']).resolve(), home.resolve())
        self.assertFalse((set(LOCKED_ONLY) - {'--allowedTools'}) & set(seen['argv']))
        self.assertEqual(seen['argv'][seen['argv'].index('--allowedTools') + 1], assistant.OWN_ALLOWED)
        self.assertFalse([name for name in seen['env'] if name.startswith('CLAUDE_CODE_RETRY_WATCHDOG')])
        self.assertFalse(set(assistant.RUN_ENV) & set(seen['env']))
        self.assertEqual(seen['env']['GIT_DIR'], '/repo/.git')
        self.assertNotIn('GIT_CEILING_DIRECTORIES', seen['env'])

    def test_own_run_streams_whatever_tools_plugins_and_servers_the_owner_has(self):
        owners = fc.init_event(tools=['Bash', 'Read', 'mcp__peer-node__ask_peers', 'mcp__other__x'],
                               plugins=[{'name': 'x', 'path': '/p', 'source': 'x@shop'}],
                               mcp_servers=[{'name': 'peer-node'}, {'name': 'other'}],
                               skills=['deploy'], slash_commands=['/deploy'])
        self.assertFalse(assistant.init_ok(owners))   # The locked run would stop here.
        run, chunks, _, _ = self.own_plan([owners, fc.text('one '), fc.text('two'), fc.result('one two')])
        self.assertEqual((run.status, chunks), ('ok', ['one ', 'two']))
        run, chunks, _, _ = self.own_plan([fc.text('no init event'), fc.result('no init event')])
        self.assertEqual((run.status, chunks), ('ok', ['no init event']))

    def test_own_run_limits_and_failures_are_read_as_for_a_locked_run(self):
        run, chunks, _, _ = self.own_plan([fc.init_event(), fc.result(SESSION + '3pm', error=True)])
        self.assertEqual((run.status, chunks), ('limited', []))
        self.assertIsNotNone(run.until)
        run, _, _, _ = self.own_plan([fc.init_event(), fc.text(SESSION + '3pm'), fc.result(SESSION + '3pm',
                                                                                         error=True)])
        self.assertEqual(run.status, 'failed')   # The model's own words are never a limit.
        run, _, _, _ = self.own_plan([fc.init_event(), fc.text('partial')])
        self.assertEqual(run.status, 'failed')   # No result event.

if __name__ == '__main__':
    unittest.main()
