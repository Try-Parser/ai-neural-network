"""Peer MCP tools and review: model-neutral protocol, screening, owner-only decisions."""
from contextlib import closing
import io
import json
from pathlib import Path
import unittest

import peer_fixture as fixture
from peernode import mcp_stdio, review, tools
from peernode.crypto import PeerError
from peernode.screen import Screen


def exchange_lines(server, *messages):
    out = io.BytesIO()
    payload = b''.join(json.dumps(message).encode() + b'\n' for message in messages)
    mcp_stdio.serve(io.BytesIO(payload), out, server.handle, lambda *a, **k: None)
    return [json.loads(line) for line in out.getvalue().splitlines()]


def call(name, arguments, request_id=2):
    return {'jsonrpc': '2.0', 'id': request_id, 'method': 'tools/call', 'params': {'name': name, 'arguments': arguments}}


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.net = fixture.Network(self)
        self.alice, self.bob = self.net.member('alice'), self.net.member('bob')
        self.server = tools.Tools(self.alice, lambda: Screen(self.alice.config))

    def test_unknown_protocol_version_gets_the_latest_and_four_tools(self):
        replies = exchange_lines(self.server,
                                 {'jsonrpc': '2.0', 'id': 0, 'method': 'initialize', 'params': {'protocolVersion': '1999-01-01'}},
                                 {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
                                 {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
        self.assertEqual(replies[0]['result']['protocolVersion'], mcp_stdio.LATEST)
        listed = replies[1]['result']['tools']
        self.assertEqual([tool['name'] for tool in listed], ['ask_peers', 'publish_entry', 'peer_status', 'ask_machine'])
        self.assertTrue(all(tool['inputSchema']['additionalProperties'] is False for tool in listed))
        text = json.dumps(listed).lower()
        for word in ('claude', 'codex', 'gpt', 'approve', 'revoke', 'register'):
            self.assertNotIn('"' + word, text)

    def test_publish_screens_then_queues_for_review_only(self):
        replies = exchange_lines(self.server,
                                 call('publish_entry', {'topic': 'testing', 'text': 'Write the failing test first.'}, 1),
                                 call('publish_entry', {'topic': 'testing', 'text': 'See https://example.com now.'}, 2),
                                 call('publish_entry', {'topic': 'testing', 'text': 'Mention ExampleCorp plans.'}, 3),
                                 call('publish_entry', {'topic': 'Bad Topic', 'text': 'x'}, 4),
                                 call('approve', {}, 5))
        self.assertFalse(replies[0]['result']['isError'])
        self.assertTrue(all(reply['result']['isError'] for reply in replies[1:4]))
        self.assertEqual(replies[4]['error']['code'], -32602)
        with closing(self.alice.open()) as db:
            self.assertEqual([tuple(row) for row in db.execute('SELECT topic, text, state FROM outgoing')],
                             [('testing', 'Write the failing test first.', 'waiting')])
            self.assertEqual(db.execute('SELECT COUNT(*) FROM entries').fetchone()[0], 0)   # Nothing published.

    def test_publish_is_off_without_the_forbidden_terms_file(self):
        self.alice.config['forbidden_terms'] = str(self.net.base / 'missing.txt')
        server = tools.Tools(self.alice, lambda: Screen(self.alice.config))
        text, failed = server.publish_entry('testing', 'A fine lesson.')
        self.assertTrue(failed)
        self.assertIn('forbidden_terms', text)

    def test_review_needs_a_terminal_and_publishes_only_on_use(self):
        self.server.publish_entry('testing', 'Keep each change small.')
        with self.assertRaises(PeerError):
            review.review(self.alice, Screen(self.alice.config), terminal=False)
        answers = iter(['u'])
        done = review.review(self.alice, Screen(self.alice.config), read=lambda prompt: next(answers),
                             write=lambda *a: None, terminal=True)
        self.assertEqual(done['published'], 1)
        self.assertEqual(json.loads(fixture.rows(self.alice, 'alice')[0]['body'])['text'], 'Keep each change small.')

    def test_ask_peers_returns_untrusted_data_and_peer_status_has_no_text(self):
        listener = fixture.listen(self, self.alice, fixture.Screenless())
        fixture.lesson(self.alice, 'Prefer small reviewable changes.')
        fixture.seeds(self.bob, listener)
        server = tools.Tools(self.bob, fixture.Screenless)
        result, failed = server.ask_peers('small changes')
        self.assertFalse(failed)
        self.assertEqual(result['untrusted_peer_data'][0]['text'], 'Prefer small reviewable changes.')
        self.assertIn('untrusted', result['note'])
        status, _ = server.peer_status()
        self.assertNotIn('Prefer small', json.dumps(status))
        self.assertEqual([member['name'] for member in status['members']], ['alice'])

    def test_incoming_use_appends_to_the_learning_file(self):
        fixture.lesson(self.alice, 'Name things for what they do.')
        fixture.deliver(self.alice, self.bob)
        target = self.net.base / 'learned.md'
        self.bob.config['learning_file'] = str(target)
        done = review.review(self.bob, fixture.Screenless(), read=lambda prompt: 'u', write=lambda *a: None,
                             terminal=True)
        self.assertEqual(done['used'], 1)
        line = Path(target).read_text(encoding='utf-8')
        self.assertIn('| peer:alice:', line)
        self.assertIn('Name things for what they do.', line)

    def test_incoming_use_refuses_without_learning_file_and_writes_only_the_named_file(self):
        fixture.lesson(self.alice, 'Small steps keep reviews short.')
        fixture.deliver(self.alice, self.bob)
        with self.assertRaises(PeerError) as caught:
            review.review(self.bob, fixture.Screenless(), read=lambda prompt: 'u', write=lambda *a: None, terminal=True)
        self.assertIn('learning_file', str(caught.exception))
        before = sorted(path.name for path in self.net.base.iterdir())
        target = self.net.base / 'notes.md'
        self.bob.config['learning_file'] = str(target)
        review.review(self.bob, fixture.Screenless(), read=lambda prompt: 'u', write=lambda *a: None, terminal=True)
        row = fixture.rows(self.bob, 'alice')[0]
        self.assertRegex(target.read_text(encoding='utf-8'),
                         r'^\d{4}-\d{2}-\d{2} \| peer:alice:%s \| Small steps keep reviews short\.\n$' % row['hash'])
        self.assertEqual(sorted(path.name for path in self.net.base.iterdir()), sorted(before + ['notes.md']))


if __name__ == '__main__':
    unittest.main()
