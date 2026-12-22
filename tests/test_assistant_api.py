"""`assistant api` (section 22.3): the checks before the key is asked, the one check request, the order of the writes and
where the key may be. Only fake servers on this computer and a patched getpass; no real provider, key or CLI."""
from contextlib import closing, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import api_fixture as af
import peer_fixture as fixture
from peernode import api_check, api_run, api_wire, assistant, identity, node as nodes, setup, store
from peernode.crypto import PeerError

PINNED = {'kind': 'claude', 'path': '/opt/claude', 'version': '2.1.281'}
NEW_KEY = 'typed-key-9876543210'
USED = af.reply(body=af.stream(af.search(), af.delta(finish='tool_calls')))
UNUSED = af.reply(body=af.words('Hello.'))


class Stop(BaseException):
    """The process ends here."""


class CommandCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.ca, cls.chain = af.make_certificates(temp.name)

    def setUp(self):
        restored = patch.dict(os.environ)   # One test's leak never hides in the next one's comparison.
        restored.start()
        self.addCleanup(restored.stop)
        self.cli = fixture.cli()
        first = af.light_node(self)
        self.folder = first.folder / 'data'   # tempfile gives its own folder more accounts on Windows.
        identity.prepare_folder(self.folder)
        nodes.write_config(self.folder, first.config)
        (self.folder / identity.NODE_KEY).write_text('member key', encoding='ascii')
        self.asked = []

    def hosted(self, *plays):
        af.resolve_test_host(self, self.ca)
        return af.ModelServer(self, *plays, chain=self.chain)

    def run_cli(self, *argv, key=NEW_KEY, tty=True):
        """(exit code, stdout + stderr) of one assistant command; the prompts of getpass are kept in asked."""
        def typed(prompt):
            self.asked.append(prompt)
            return key

        with redirect_stdout(io.StringIO()) as out, redirect_stderr(out), patch('getpass.getpass', typed), \
                patch.object(sys, 'stdin', io.StringIO()) as stdin:
            stdin.isatty = lambda: tty
            code = self.cli.main(['--folder', str(self.folder), 'assistant', *argv])
        return code, out.getvalue()

    def api(self, server, *more, **options):
        return self.run_cli('api', '--url', getattr(server, 'url', server), '--model', 'test-model', *more, **options)

    def configure(self, **config):
        nodes.write_config(self.folder, {**self.config(), **config})

    def config(self):
        return fixture.config_of(self.folder)

    def limit(self, until=None):
        with closing(store.open_store(self.folder / nodes.STORE)) as db:
            if until is not None:
                store.mark_limited(db, until)
            return store.limited_until(db)

    def files(self):
        return {path.name: path.read_bytes() for path in self.folder.iterdir()
                if path.is_file() and 'sqlite3' not in path.name}


class SetUpTests(CommandCase):
    def test_a_hosted_provider_is_checked_and_saved(self):
        server = self.hosted(USED)
        self.limit(time.time() + 900)
        if os.name != 'nt':
            self.folder.chmod(0o755)   # Opened up since init: closed again before the key is written.
        with patch.object(subprocess, 'run', wraps=subprocess.run) as ran:
            code, text = self.api(server, '--effort', 'none')
        self.assertEqual(code, 0, text)
        self.assertEqual(self.config()['assistant'],
                         {'kind': 'api', 'url': server.url, 'model': 'test-model', 'effort': 'none'})
        origin = 'https://%s:%d' % (af.HOST, server.port)
        self.assertEqual(json.loads(self.files()[api_wire.KEY_FILE]), {'origin': origin, 'key': NEW_KEY})
        if os.name != 'nt':
            self.assertEqual((self.folder / api_wire.KEY_FILE).stat().st_mode & 0o777, 0o600)
            self.assertEqual(self.folder.stat().st_mode & 0o777, 0o700)
        line, headers, _ = server.requests[0]
        body = server.bodies[0]
        self.assertEqual((line, headers['authorization'], len(server.requests)),
                         ('POST /v1/chat/completions HTTP/1.1', 'Bearer ' + NEW_KEY, 1))
        self.assertEqual(set(body), {'model', 'messages', 'tools', 'stream', 'max_completion_tokens',
                                     'reasoning_effort'})
        self.assertEqual((body['max_completion_tokens'], [tool['function']['name'] for tool in body['tools']]),
                         (1024, ['ask_peers']))
        self.assertIn('Assistant: test-model at %s' % af.HOST, text)
        self.assertIn(setup.TOOL_USED, text)
        self.assertNotIn(setup.LOOPBACK_NOTE, text)
        self.assertEqual((len(self.asked), self.limit()), (1, 0))
        self.assertIn(origin, self.asked[0])
        for place in (text, repr(self.asked), repr(ran.mock_calls), json.dumps(self.config())):   # Only its own file.
            self.assertNotIn(NEW_KEY, place)
        self.assertNotIn(NEW_KEY, os.environ.values())

    def test_a_server_on_this_computer_without_a_key(self):
        server = af.ModelServer(self, UNUSED)
        url = 'http://localhost:%d/v1/' % server.port
        af.store_key(self.folder, server.url)   # Typed earlier for this very server: neither sent nor kept.
        code, text = self.api(url, '--no-key')
        self.assertEqual((code, self.asked), (0, []), text)
        self.assertNotIn('authorization', server.requests[0][1])
        self.assertEqual(self.config()['assistant'], {'kind': 'api', 'url': server.url, 'model': 'test-model'})
        self.assertNotIn(api_wire.KEY_FILE, self.files())
        self.assertIn(setup.LOOPBACK_NOTE, text)
        self.assertIn(setup.TOOL_NOT_USED, text)
        server = af.ModelServer(self, UNUSED, af.reply(body=af.words('Hi.')))
        self.assertEqual(self.api(server, '--no-key')[0], 0)
        node = nodes.Node(self.folder)
        run = api_run.ApiRun(node, api_wire.provider(node.config['assistant']), 'q', own=True)
        self.assertEqual(''.join(run.events()), 'Hi.')
        self.assertNotIn('authorization', server.requests[1][1])

    def test_a_check_cut_before_the_model_finished_says_so(self):
        cut = af.delta(finish='length')
        for play, line in ((af.reply(body=af.stream(cut)), setup.TOOL_NOT_KNOWN),
                           (af.reply(body=af.stream(af.delta('I think'), cut)), setup.TOOL_NOT_KNOWN),
                           (af.reply(body=af.stream(af.search(), cut)), setup.TOOL_USED)):   # It did call it.
            with self.subTest(line=line):
                code, text = self.api(af.ModelServer(self, play), '--no-key')
                self.assertEqual(code, 0, text)
                self.assertEqual([said for said in (setup.TOOL_USED, setup.TOOL_NOT_USED, setup.TOOL_NOT_KNOWN)
                                  if said in text], [line])
        self.assertEqual(setup.TOOL_NOT_KNOWN, 'The check ended before the model finished, so it is not known whether it '
                                               'uses the search tool.')

    def test_the_check_sends_only_the_key_just_typed(self):
        server = self.hosted(USED)
        af.store_key(self.folder, server.url, 'stored-key-000000')
        self.assertEqual(self.api(server)[0], 0)
        self.assertEqual(server.requests[0][1]['authorization'], 'Bearer ' + NEW_KEY)

    def test_refused_before_the_key_is_asked(self):
        before = self.files()
        for words, expected in (
                (('api', '--url', 'https://user:marker@%s/v1' % af.HOST, '--model', 'm'), api_wire.BAD_URL),
                (('api', '--url', 'http://192.168.1.5/v1', '--model', 'm'), api_wire.BAD_URL),
                (('api', '--url', 'https://%s/%s' % (af.HOST, 'a' * (299 - len(af.HOST) - 9)), '--model', 'm'),
                 api_wire.BAD_URL),   # Within the limit as typed, over it with its port written.
                (('api', '--url', 'https://%s/v1' % af.HOST, '--model', 'marker one'), setup.BAD_MODEL),
                (('api', '--url', 'https://%s/v1' % af.HOST, '--model', 'm', '--no-key'), setup.KEY_NEEDED)):
            with self.subTest(words=words):
                code, text = self.run_cli(*words)
                self.assertEqual((code, text), (2, 'peer: %s\n' % expected))
        for words in (('api',), ('api', '--url', 'https://a/v1'), ('claude', '--url', 'https://a/v1'),
                      ('none', '--no-key'), ('api', '--url', 'https://a/v1', '--model', 'm', '--key', 'x')):
            with self.subTest(words=words), self.assertRaises(SystemExit):
                self.run_cli(*words)
        code, text = self.api('https://%s/v1' % af.HOST, tty=False)
        self.assertEqual((code, 'terminal' in text), (2, True))
        with self.assertRaises(PeerError):
            setup.set_assistant(self.folder, 'api')   # What a page could send: no address, nothing happens.
        self.assertEqual((self.asked, self.files()), ([], before))
        (self.folder / identity.NODE_KEY).unlink()
        self.assertEqual(self.api('https://%s/v1' % af.HOST), (2, 'peer: Run init first.\n'))
        self.assertEqual(self.asked, [])

    def test_a_key_that_is_no_header_value_is_used_nowhere(self):
        server, before = self.hosted(USED), self.files()
        for key in ('first-line\r\nX-Injected: marker', 'has a space', 'short', 'k\u00e9y-not-ascii', 'x' * 513):
            with self.subTest(key=key[:12]):
                self.assertEqual(self.api(server, key=key), (2, 'peer: %s\n' % api_wire.BAD_KEY))
        self.assertEqual((server.connections, self.files()), (0, before))


class FailedCheckTests(CommandCase):
    def test_a_failed_check_saves_nothing_and_repeats_no_text_of_the_server(self):
        other = af.ModelServer(self, UNUSED)
        said = 'Incorrect key %s given.' % NEW_KEY
        plays = (
            (af.refused(401, 'invalid_api_key', 'invalid_request_error', message=said),
             'HTTP 401 (code invalid_api_key, type invalid_request_error).'),
            (af.refused(400, 'Marker text', 'unsupported_parameter', message=said),
             'HTTP 400 (type unsupported_parameter).'),
            (af.refused(404, 'x' * 61, message=said), 'HTTP 404.'),
            (af.refused(429, 17, ['x'], message=said), 'HTTP 429.'),
            (af.reply(302, headers=['Location: %s/chat/completions' % other.url]), 'HTTP 302.'),
            (af.reply(500, b'\xff' * 70000), 'HTTP 500.'),
            (af.reply(body=af.stream({'error': {'message': said, 'code': 402}})), api_check.ERROR),
            (af.reply(body=af.stream(af.delta('Half'), done=False)), api_check.SHAPE),
            (af.reply(body=b'<html>' + said.encode()), api_check.SHAPE), (b'', api_check.SHAPE),
            (af.reply(body=b'data: ' + b'x' * 70000), api_check.SHAPE))
        server = self.hosted(*(play for play, _ in plays))
        self.configure(assistant=af.entry(af.ModelServer(self).url), accept={'on': True, 'daily': 3})
        af.store_key(self.folder, self.config()['assistant']['url'])
        self.limit(4000000000)
        before = self.files()
        for _, expected in plays:
            with self.subTest(expected=expected):
                code, text = self.api(server)
                self.assertEqual(code, 2)
                self.assertIn(expected, text)
                self.assertIn(api_check.NOTHING_SAVED, text)
                self.assertEqual('--effort none' in text, 'HTTP 400' in expected)
                for word in (NEW_KEY, 'Incorrect', 'Marker', 'html', 'Traceback'):
                    self.assertNotIn(word, text)
        self.assertEqual((server.connections, other.connections), (len(plays), 0))
        server.down()
        code, text = self.api(server)
        self.assertEqual((code, api_check.SILENT in text), (2, True))
        self.assertEqual((self.files(), self.limit()), (before, 4000000000))

    def test_a_code_that_repeats_the_key_is_not_shown(self):
        key = 'SK_0123456789-Abcdefgh'
        words = (key.lower().replace('-', '_'), 'bad_01234567', 'abcdefgh', '0123456_abcdefg')   # The last: 7 in a row.
        server = self.hosted(*[af.refused(401, word, 'server_error') for word in words])
        for word in words:
            with self.subTest(word=word):
                code, text = self.api(server, key=key)
                shown = 'code %s, ' % word if word == words[-1] else ''
                self.assertEqual((code, 'HTTP 401 (%stype server_error).' % shown in text), (2, True), text)

    def test_an_exception_text_that_holds_the_key_is_never_shown(self):
        before = self.files()
        for fault in (ValueError('Invalid header value ' + NEW_KEY), RecursionError(NEW_KEY)):
            with self.subTest(fault=type(fault)), patch.object(api_run.ApiRun, '_turn', side_effect=fault):
                code, text = self.api('https://%s/v1' % af.HOST)
                self.assertEqual((code, NEW_KEY in text, api_check.SHAPE in text), (2, False, True))
        self.assertEqual(self.files(), before)

    def test_a_server_that_never_ends_is_left_at_the_deadline(self):
        server = self.hosted([af.HEAD + af.stream(af.delta('Half'), done=False), af.Hold])
        with patch.object(assistant, 'DEADLINE', 1.0):
            started = time.monotonic()
            code, text = self.api(server)
        self.assertEqual((code, api_check.SHAPE in text), (2, True))
        self.assertLess(time.monotonic() - started, 10)


class WriteTests(CommandCase):
    """The old choice is a hosted provider with a stored key; the new one is another server."""

    def setUp(self):
        super().setUp()
        self.old = 'https://old.example.test/v1'
        self.start()

    def start(self):
        self.configure(assistant=af.entry(self.old), accept={'on': True, 'daily': 7})
        af.store_key(self.folder, self.old)

    def usable(self):
        """The key a run started now would send."""
        provider = api_wire.provider(self.config()['assistant'])
        return api_wire.read_key(self.folder, provider['address']) if provider else None

    def test_a_stop_at_any_write_leaves_no_usable_key(self):
        server = self.hosted(*[USED] * 6)
        for number, (owner, name) in enumerate(((nodes, 'write_config'), (api_wire, 'write_key'), (os, 'open'),
                                                (os, 'fdopen'), (identity, 'confirm_private'),
                                                (os, 'replace'))):
            self.start()
            real, seen = getattr(owner, name), []

            def stop(*args, **options):
                if owner is os and name != 'fdopen' and api_wire.KEY_FILE not in str(args[0]):
                    return real(*args, **options)
                seen.append(sorted(self.files()))
                if name == 'fdopen':
                    os.close(args[0])
                raise Stop()

            with self.subTest(stopped_at=name), patch.object(owner, name, stop), self.assertRaises(Stop):
                self.api(server)
            self.assertEqual(len(seen), 1)
            self.assertIsNone(self.usable())
            self.assertNotIn(api_wire.KEY_FILE, self.files())
            changed = number > 0
            self.assertEqual(self.config()['assistant']['url'], server.url if changed else self.old)
            self.assertEqual(self.config()['accept'], {'on': not changed, 'daily': 7})
        self.assertNotIn(af.KEY.encode(), b''.join(self.files().values()))

    def test_the_assistant_and_accept_change_in_one_write(self):
        server, written, real = self.hosted(USED), [], nodes.write_config
        with patch.object(nodes, 'write_config', lambda folder, config: (written.append(json.loads(json.dumps(config))),
                                                                         real(folder, config))):
            code, text = self.api(server)
        self.assertEqual((code, len(written)), (0, 1), text)
        self.assertEqual((written[0]['assistant']['url'], written[0]['accept']), (server.url, {'on': False, 'daily': 7}))
        self.assertIn(setup.ACCEPT_ENDED, text)
        self.assertEqual(self.usable(), NEW_KEY)

    def test_what_turns_accept_off(self):
        server = self.hosted(*[USED] * 5)
        host = 'https://%s:%d' % (af.HOST, server.port)
        same = af.entry(server.url)
        for old, words, kept in ((same, (server.url, 'test-model'), True), (same, (server.url + '/', 'test-model'), True),
                                 (same, (server.url, 'test-model', '--effort', 'low'), True),
                                 (same, (server.url, 'other-model'), False), (same, (host + '/v2', 'test-model'), False)):
            with self.subTest(words=words):
                self.configure(assistant=old, accept={'on': True, 'daily': 7})
                self.limit(4000000000)
                code, text = self.run_cli('api', '--url', words[0], '--model', *words[1:])
                self.assertEqual((code, self.config()['accept']['on'], self.limit()), (0, kept, 0), text)
                self.assertEqual(setup.ACCEPT_ENDED in text, not kept)
        for old, new, kept in ((same, 'claude', False), (PINNED, 'none', False), (PINNED, 'claude', True),
                               ({'kind': 'api'}, 'none', False)):
            with self.subTest(old=old, new=new), patch.object(assistant, 'pin', return_value=dict(PINNED, path='/new')):
                self.configure(assistant=old, accept={'on': True, 'daily': 7})
                self.limit(4000000000)
                code, text = self.run_cli(new)
                self.assertEqual((code, self.config()['accept']['on'], self.limit()), (0, kept, 0), text)
                self.assertEqual(setup.ACCEPT_ENDED in text, not kept)

    def test_claude_and_none_delete_the_key(self):
        for kind in ('claude', 'none'):
            self.start()
            (self.folder / (api_wire.KEY_FILE + '.new')).write_text(af.KEY, encoding='ascii')   # A stopped write's.
            with self.subTest(kind=kind), patch.object(assistant, 'pin', return_value=dict(PINNED)):
                code, text = self.run_cli(kind)
                self.assertEqual((code, setup.KEY_DELETED in text), (0, True))
                self.assertNotIn(af.KEY.encode(), b''.join(self.files().values()))
                self.assertNotIn(setup.KEY_DELETED, self.run_cli(kind)[1])
        self.start()
        before = self.files()
        with patch.object(assistant, 'pin', side_effect=assistant.AssistantError('no CLI')):
            self.assertEqual(self.run_cli('claude'), (2, 'peer: no CLI\n'))
        self.assertEqual(self.files(), before)

    def held(self, *names):
        """Another program has these key files open: on Windows they cannot be deleted then."""
        real = Path.unlink

        def unlink(path, *args, **options):
            if path.name in names and path.exists():
                raise PermissionError(NEW_KEY)
            return real(path, *args, **options)

        return patch.object(Path, 'unlink', unlink)

    def test_a_key_file_that_is_held_open_stops_the_change_before_it_starts(self):
        server = self.hosted(USED)
        self.limit(4000000000)
        before = self.files()
        for words in (('none',), ('claude',), ('api', '--url', server.url, '--model', 'test-model')):
            with self.subTest(words=words), self.held(api_wire.KEY_FILE), \
                    patch.object(assistant, 'pin', return_value=dict(PINNED)):
                code, text = self.run_cli(*words)
                self.assertEqual((code, text.splitlines()[-1]), (2, 'peer: ' + setup.KEY_HELD))
                self.assertEqual((self.files(), self.limit()), (before, 4000000000))

    def test_a_copy_that_cannot_be_deleted_is_told_with_the_change(self):
        server, held = self.hosted(USED), self.held(api_wire.KEY_FILE, api_wire.KEY_FILE + '.new')

        def opened(*args):   # The other program opens the file just after it was written.
            held.start()
            self.addCleanup(held.stop)
            raise PermissionError(NEW_KEY)

        with patch.object(identity, 'confirm_private', opened):
            code, text = self.api(server)
        self.assertEqual((code, self.usable()), (2, None))
        for line in (setup.ACCEPT_ENDED, setup.KEY_COPY, 'Run assistant api again.'):
            self.assertIn(line, text)
        self.assertNotIn(NEW_KEY, text)

    def test_a_key_that_cannot_be_kept_private_is_gone_and_the_change_is_told(self):
        server = self.hosted(*[USED] * 4)
        real, replace = identity.confirm_private, os.replace

        def readable(folder, path, sid):
            with patch.object(identity, 'foreign_sids', return_value=['S-1-1-0']):
                real(folder, path, sid, windows=True)

        def locked(source, target):
            if str(target).endswith(api_wire.KEY_FILE):
                raise PermissionError(NEW_KEY)
            replace(source, target)

        def broken(descriptor, *args, **options):
            os.close(descriptor)
            raise PermissionError(NEW_KEY)

        for patcher in (patch.object(identity, 'confirm_private', readable), patch.object(os, 'replace', locked),
                        patch.object(identity, 'confirm_private', side_effect=subprocess.TimeoutExpired('x', 20)),
                        patch.object(os, 'fdopen', broken)):
            self.start()
            with self.subTest(), patcher:
                code, text = self.api(server)
                self.assertEqual((code, self.usable()), (2, None))
                self.assertIn(setup.ACCEPT_ENDED, text)
                self.assertIn('no key is stored', text)
                self.assertNotIn(NEW_KEY, text)
                self.assertNotIn(NEW_KEY.encode(), b''.join(self.files().values()))


if __name__ == '__main__':
    unittest.main()
