"""The api connector's wire rules (section 22): addresses, the key file, the stream reader, the call collector and the
table of refusals. No socket is opened here."""
import io
import itertools
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import api_fixture as af
from peernode import api_wire, identity
from peernode.crypto import PeerError

NOW = 1_800_000_000


class AddressTests(unittest.TestCase):
    def test_accepted_addresses_and_their_origin(self):
        for text, expected, path, local in (
                ('https://api.example.com/v1', 'https://api.example.com:443', '/v1', False),
                ('https://api.example.com/v1/', 'https://api.example.com:443', '/v1', False),
                ('HTTPS://API.example.com:8443', 'https://api.example.com:8443', '', False),
                ('https://203.0.113.7/v1', 'https://203.0.113.7:443', '/v1', False),
                ('http://127.0.0.1:11434/v1', 'http://127.0.0.1:11434', '/v1', True),
                ('http://localhost:11434/v1/', 'http://127.0.0.1:11434', '/v1', True),
                ('http://[::1]:8080', 'http://[::1]:8080', '', True),
                ('https://localhost', 'https://127.0.0.1:443', '', True),
                ('https://127.0.0.2/v1', 'https://127.0.0.2:443', '/v1', True),
                ('https://[::ffff:127.0.0.1]/v1', 'https://[::ffff:7f00:1]:443', '/v1', True),
                ('https://0.0.0.0/v1', 'https://0.0.0.0:443', '/v1', True),
                ('https://models.localhost/v1', 'https://models.localhost:443', '/v1', True),
                ('https://localhost.localdomain', 'https://localhost.localdomain:443', '', True),
                ('https://notlocalhost', 'https://notlocalhost:443', '', False),
                ('https://localhost.example.com', 'https://localhost.example.com:443', '', False)):
            with self.subTest(text=text):
                address = api_wire.parse_url(text)
                self.assertEqual((address.path, api_wire.loopback(address)), (path, local))
                self.assertEqual(api_wire.origin(address).replace('127.0.0.1]', '7f00:1]'), expected)

    def test_refused_addresses(self):
        for text in (
                None, '', 'api.example.com', 'ftp://api.example.com', 'http://192.168.1.5:11434/v1',
                'http://api.example.com/v1', 'http://127.0.0.2/v1', 'http://localhost.example.com/',
                'http://127.0.0.1@evil.example.com/', 'https://user:pw@api.example.com/', 'https://evil.example.com\\@h/',
                'https://api.example.com/v1?', 'https://api.example.com/v1?a=b', 'https://api.example.com/v1#',
                'https://api.example.com/v1#x', 'https://api.example.com/v 1', 'https://api.example.com/v1\n',
                'https://api.example.com/\tv1', 'https://ex\u00e4mple.com/', 'https://api.example.com/v1//',
                'https://api.example.com:0/', 'https://api.example.com:65536/', 'https://api.example.com:/',
                'https:///v1', 'https://127.1/', 'https://2130706433/', 'https://0x7f.0.0.1/', 'https://0x7f000001/',
                'https://0177.0.0.1/', 'https://127.0.0.1./', 'https://[::1', 'https://[fe80::1%25eth0]/',
                'https://%31%32%37.0.0.1/', 'https://api.example.com/' + 'a' * 300):
            with self.subTest(text=text), self.assertRaises(PeerError):
                api_wire.parse_url(text)

    def test_a_stored_entry_is_checked_whole(self):
        good = af.entry('https://api.example.com/v1', effort='low')
        self.assertEqual((api_wire.provider(good)['model'], api_wire.provider(good)['effort']), ('test-model', 'low'))
        for change in ({'kind': 'claude'}, {'url': 'http://api.example.com'}, {'url': 7}, {'model': ''},
                       {'model': 'a b'}, {'model': 'x' * 129}, {'model': None}, {'effort': 'most'}, {'effort': []}):
            with self.subTest(change=change):
                self.assertIsNone(api_wire.provider({**good, **change}))
        for damaged in (None, [], 'api', {'kind': 'api'}):
            self.assertIsNone(api_wire.provider(damaged))


class KeyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name) / 'data'   # tempfile gives its own folder more accounts on Windows.
        self.folder.mkdir()
        self.address = api_wire.parse_url('https://api.example.com/v1')

    def test_the_key_is_kept_for_one_origin_and_owner_only(self):
        sid = identity.prepare_folder(self.folder)
        api_wire.write_key(self.folder, self.address, af.KEY, sid)
        path = self.folder / api_wire.KEY_FILE
        self.assertEqual(json.loads(path.read_text()), {'origin': 'https://api.example.com:443', 'key': af.KEY})
        self.assertEqual([item.name for item in self.folder.iterdir()], [api_wire.KEY_FILE])
        if os.name != 'nt':
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(api_wire.read_key(self.folder, self.address), af.KEY)
        self.assertEqual(api_wire.read_key(self.folder, api_wire.parse_url('https://api.example.com/v2')), af.KEY)
        for other in ('https://api.example.com:8443/v1', 'https://api.example.org/v1', 'http://127.0.0.1:443/v1'):
            with self.subTest(other=other):
                self.assertIsNone(api_wire.read_key(self.folder, api_wire.parse_url(other)))
        api_wire.delete_key(self.folder)
        api_wire.delete_key(self.folder)   # Harmless when there is none.
        self.assertIsNone(api_wire.read_key(self.folder, self.address))

    def test_the_temporary_file_is_created_owner_only(self):
        modes, real = [], os.open
        with patch.object(api_wire.os, 'open', lambda *args: (modes.append(args), real(*args))[1]), \
                patch.object(identity, 'confirm_private'):
            api_wire.write_key(self.folder, self.address, af.KEY, None)
        self.assertEqual([(args[1] & os.O_EXCL, args[2]) for args in modes], [(os.O_EXCL, 0o600)])

    def test_a_failed_write_leaves_the_new_key_nowhere(self):
        with patch.object(identity, 'confirm_private'):
            api_wire.write_key(self.folder, self.address, 'the-older-key', None)
            with patch.object(api_wire.os, 'replace', side_effect=PermissionError('open in another program')), \
                    self.assertRaises(PermissionError):
                api_wire.write_key(self.folder, self.address, af.KEY, None)
        self.assertEqual([item.name for item in self.folder.iterdir()], [api_wire.KEY_FILE])
        self.assertNotIn(af.KEY, (self.folder / api_wire.KEY_FILE).read_text())

    def test_delete_also_removes_a_left_over_new_file(self):
        for name in (api_wire.KEY_FILE, api_wire.KEY_FILE + '.new'):
            (self.folder / name).write_text(af.KEY)
        api_wire.delete_key(self.folder)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_a_folder_another_account_can_read_keeps_no_key(self):
        def shared(folder, key_path, sid):
            real(folder, key_path, sid, windows=True)

        real = identity.confirm_private
        with patch.object(identity, 'foreign_sids', lambda *args: ['S-1-5-32-545']), \
                patch.object(identity, 'confirm_private', shared), self.assertRaises(PeerError):
            api_wire.write_key(self.folder, self.address, af.KEY, 'S-1-5-21-1')
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_the_key_is_proven_private_before_it_is_in_place(self):
        seen = []
        with patch.object(identity, 'confirm_private', lambda folder, path, sid: seen.append(
                (path.name, path.is_file(), (folder / api_wire.KEY_FILE).exists()))):
            api_wire.write_key(self.folder, self.address, af.KEY, None)
        self.assertEqual(seen, [(api_wire.KEY_FILE + '.new', True, False)])

    def test_a_key_that_is_no_header_value_is_refused_without_repeating_it(self):
        for key in ('', 'short', 'x' * 513, 'with space 123', 'line-break\r\nX: 1', 'k\u00e9y-0123456789', None):
            with self.subTest(key=key), self.assertRaises(PeerError) as caught:
                api_wire.write_key(self.folder, self.address, key, None)
            self.assertEqual(str(caught.exception), api_wire.BAD_KEY)
        self.assertEqual(list(self.folder.iterdir()), [])
        for text in ('', '[]', '{"origin": "https://api.example.com:443"}', '[' * 100000, '{"origin": '
                     '"https://api.example.com:443", "key": "a\\r\\nX: 12345"}'):
            (self.folder / api_wire.KEY_FILE).write_text(text)
            with self.subTest(text=text[:40]):
                self.assertIsNone(api_wire.read_key(self.folder, self.address))


class StreamTests(unittest.TestCase):
    def read(self, body):
        return list(api_wire.chunks(io.BytesIO(body).readline))

    def test_only_data_lines_count_and_nothing_after_done_is_read(self):
        body = (b': keep-alive\r\n\r\nevent: message\r\nid: 7\r\ndata: {"a": 1}\r\n\r\ndata:{"b": 2}\n\ndata:\n\n'
                b'data: [DONE]\n\ndata: {"c": 3}\n\n')
        source = io.BytesIO(body)
        self.assertEqual(list(api_wire.chunks(source.readline)), [{'a': 1}, {'b': 2}, api_wire.DONE])
        self.assertEqual(source.read(), b'\ndata: {"c": 3}\n\n')

    def test_a_long_line_or_bad_data_is_malformed(self):
        self.assertEqual(self.read(b': ' + b'x' * (api_wire.MAX_LINE - 3) + b'\n'), [])
        for body in (b': ' + b'x' * api_wire.MAX_LINE + b'\n', b'data: ' + b'x' * api_wire.MAX_LINE, b'data: {nope}\n',
                     b'data: [1]\n', b'data: "\xff"\n', b'data: ' + b'[' * 60000 + b'\n'):
            with self.subTest(body=body[:12]), self.assertRaises(api_wire.Malformed):
                self.read(body)


class CallTests(unittest.TestCase):
    def collect(self, *pieces, used=None, numbers=None):
        calls = api_wire.Calls()
        for piece in pieces:
            calls.add(piece)
        return calls.finish(set() if used is None else used, numbers or itertools.count(1))

    def short(self, *pieces, **options):
        return [(item['id'], item['function'].get('name'), item['function']['arguments'])
                for item in self.collect(*pieces, **options)]

    def refuse(self, *pieces):
        with self.assertRaises(api_wire.Malformed):
            self.collect(*pieces)

    def test_pieces_join_by_index_and_the_order_is_kept(self):
        self.assertEqual(self.short(
            af.call('ask_peers', '', 0, 'a'), af.call('peer_status', '{', 1, 'b'), af.call(None, '{"query"', 0, None),
            af.call(None, '}', 1, None), af.call(None, ': "x"}', 0, '')),
            [('a', 'ask_peers', '{"query": "x"}'), ('b', 'peer_status', '{}')])

    def test_ids_decide_where_a_piece_belongs(self):
        cases = {
            'a new id at a used index': ([af.call('one', '1', 0, 'a'), af.call('two', '2', 0, 'b'),
                                          af.call(None, '3', 0, None)], [('a', 'one', '1'), ('b', 'two', '23')]),
            'a new id with no index': ([af.call('one', '1', None, 'a'), af.call('two', '2', None, 'b'),
                                        af.call(None, '3', None, None)], [('a', 'one', '1'), ('b', 'two', '23')]),
            'the same id again': ([af.call('one', '1', 0, 'a'), af.call(None, '2', 0, 'a')], [('a', 'one', '12')]),
            'the id in the second piece': ([af.call('one', '1', 0, None), af.call(None, '2', 0, 'a')],
                                           [('a', 'one', '12')]),
            'no arguments at all': ([af.call('one', '', 0, 'a')], [('a', 'one', '{}')])}
        for name, (pieces, expected) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.short(*pieces), expected)

    def test_a_missing_id_is_numbered_over_the_run_past_used_ones(self):
        used, numbers = {'call_1'}, itertools.count(1)
        self.assertEqual(self.short(af.call('one', '', 0, None), af.call('two', '', 1, 'call_2'),
                                    af.call('three', '', 2, None), used=used, numbers=numbers),
                         [('call_3', 'one', '{}'), ('call_2', 'two', '{}'), ('call_4', 'three', '{}')])
        self.assertEqual(self.short(af.call('one', '', 0, None), used=used, numbers=numbers), [('call_5', 'one', '{}')])

    def test_unknown_members_go_back_unchanged_and_the_index_does_not(self):
        extra = {'extra_content': {'google': {'thought_signature': 'c2ln/+=='}}}
        piece = af.call('ask_peers', '{"query"', 3, 'a', **extra)
        piece['function']['strict'] = None
        self.assertEqual(self.collect(piece, af.call(None, ': "x"}', 3, None)), [
            {'id': 'a', 'type': 'function', **extra,
             'function': {'name': 'ask_peers', 'strict': None, 'arguments': '{"query": "x"}'}}])

    def test_limits_and_shapes(self):
        one = af.call('one', '', 0, 'a')
        self.refuse(one, af.call('two', '', 1, 'b'), af.call(None, 'x', 1, 'a'))   # Another call's id.
        self.refuse(af.call('one', '', None, 'a'), af.call('two', '', None, 'b'), af.call(None, 'x', None, 'a'))
        self.assertEqual(self.short(af.call('one', '', 0, 'i' * 256))[0][0], 'i' * 256)
        self.refuse(af.call('one', '', 0, 'i' * 257))
        self.refuse({**one, 'id': 7})
        for index in ('0', 0.5, True, -1):
            self.refuse({**one, 'index': index})
        self.refuse('one')
        self.refuse({**one, 'function': 'one'})
        self.refuse({**one, 'function': {'name': 'one', 'arguments': {'a': 1}}})
        eight = [af.call('one', '', number, 'id%d' % number) for number in range(8)]
        self.assertEqual(len(self.collect(*eight)), 8)
        self.refuse(*eight, af.call('one', '', 8, 'id8'))
        half = 'x' * (4 * 1024)
        self.assertEqual(len(self.collect(af.call('one', half), af.call(None, half))), 1)
        self.refuse(af.call('one', half), af.call(None, half), af.call(None, 'x'))
        self.refuse(af.call('one', '\u00e9' * 4097))   # Bytes, not characters.
        self.refuse({**one, 'signature': 's' * api_wire.MAX_KEPT})


class RefusalTests(unittest.TestCase):
    def table(self, http, code=None, kind=None, after=None):
        found = api_wire.refusal(NOW, http, code, kind, after)
        return found.status, None if found.until is None else found.until - NOW

    def test_every_row_of_an_http_status(self):
        for args, expected in (
                ((429, 'credit_balance_exhausted'), ('limited', 3600)),
                ((429, 'organization_usage_limit_exceeded', None, 7), ('limited', 7)),
                ((429, None, 'insufficient_quota'), ('limited', 3600)),
                ((429, 'project_spend_limit_exceeded', None, 31536000), ('limited', 8 * 86400)),
                ((402,), ('limited', 3600)), ((402, None, None, 120), ('limited', 120)),
                ((429, 'rate_limit_exceeded', None, 61), ('limited', 61)),
                ((429, 'rate_limit_exceeded', None, 31536000), ('limited', 8 * 86400)),
                ((429, 'rate_limit_exceeded', None, 60), ('busy', None)), ((429,), ('busy', None)),
                ((503,), ('busy', None)), ((529,), ('busy', None)), ((503, None, None, 999), ('busy', None)),
                ((400,), ('failed', None)), ((401,), ('failed', None)), ((404,), ('failed', None)),
                ((403, 'insufficient_quota', 'insufficient_quota'), ('failed', None)), ((302,), ('failed', None)),
                ((500,), ('failed', None)), ((201,), ('failed', None))):
            with self.subTest(args=args):
                self.assertEqual(self.table(*args), expected)

    def test_an_error_inside_a_stream(self):
        for args, expected in (
                ((None, 429), ('busy', None)), ((None, 402), ('limited', 3600)), ((None, 503), ('busy', None)),
                ((None, 429, 'insufficient_quota'), ('limited', 3600)), ((None, 502), ('failed', None)),
                ((None, 'credit_balance_exhausted'), ('limited', 3600)), ((None, 'slow_down'), ('busy', None)),
                ((None, 'server_error'), ('failed', None)), ((None, None), ('failed', None)),
                ((None, True), ('failed', None)), ((None, 10 ** 30), ('failed', None))):
            with self.subTest(args=args):
                self.assertEqual(self.table(*args), expected)
        self.assertIsNone(api_wire.refusal(NOW, None, 10 ** 30).http)

    def test_retry_after_is_whole_seconds_only(self):
        self.assertEqual(api_wire.retry_after('120'), 120)
        for text in (None, '', '-5', '1.5', ' 5', 'Wed, 21 Oct 2026 07:28:00 GMT', '5, 6', '\u0665', '9' * 5000):
            with self.subTest(text=str(text)[:20]):
                self.assertIsNone(api_wire.retry_after(text))

    def test_error_fields_of_any_body(self):
        self.assertEqual(api_wire.error_fields(b'{"error": {"code": "slow_down", "type": "t"}}'), ('slow_down', 't'))
        for body in (b'', b'{"error": "text"}', b'[{"error": {"code": 429}}]', b'<html>', b'\xff', b'[' * 100000, {}):
            with self.subTest(body=body[:10] if body else body):
                self.assertEqual(api_wire.error_fields(body), (None, None))


if __name__ == '__main__':
    unittest.main()
