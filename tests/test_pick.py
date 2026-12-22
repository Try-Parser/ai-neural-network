"""Who answers a send (section 18.5, rev 6.5): this machine first, else up to 3 open members in random order, members
answering busy, limited or off (or never reached) skipped, no retry after text, else the knowledge search."""
from contextlib import closing
from http.client import HTTPConnection
import json
from pathlib import Path
import threading
import time
import unittest
from unittest.mock import patch

import claude_fixture as fc
import peer_fixture as fixture
from peernode import assistant, chat, client, exchange, lock, node as nodes, pick, store

ROOT = Path(__file__).resolve().parents[1]
MEMBERS = ('bob', 'carol', 'dave', 'erin')


class PickTests(unittest.TestCase):
    def setUp(self):
        self.net = fixture.Network(self)
        self.alice = self.net.member('alice')
        self.configure(assistant={'kind': 'claude', 'path': 'claude', 'version': '2.1.281'})
        patcher = patch.object(assistant, 'command', lambda pinned: fc.FAKE_COMMAND)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in MEMBERS:
            other = self.net.member(name)
            with closing(other.open()) as db:
                other.append_own(db, 'address', {'host': '127.0.0.1', 'port': 7700, 'mode': 'public'})
            fixture.deliver(other, self.alice)
            self.offer(name, 'open')
        self.calls, self.plays, self.deadlines = [], [], []
        patcher = patch.object(client, 'prompt', self.fake_prompt)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.server = chat.Server(self.alice.folder, 0, ROOT / 'peernode.py')
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def configure(self, **changes):
        config = nodes.read_config(self.alice.folder)
        config.update(changes)
        nodes.write_config(self.alice.folder, config)

    def offer(self, name, state):
        with closing(self.alice.open()) as db:
            store.record_offer(db, name, {'state': state, 'until': 0})

    def fake_prompt(self, node, name, text, on_text, stopped=lambda: False, deadline_seconds=None):
        """Each call plays the next (chunks, status[, seconds it stalls first]) of self.plays, whichever member the
        pick chose."""
        self.calls.append(name)
        self.deadlines.append(deadline_seconds)
        chunks, status, *stall = self.plays[len(self.calls) - 1]
        time.sleep(stall[0] if stall else 0)
        for chunk in chunks:
            on_text(chunk)
        return status

    def send(self, text='q'):
        connection = HTTPConnection('127.0.0.1', self.server.port, timeout=60)
        connection.request('POST', '/api/send', body=json.dumps({'session': None, 'text': text}), headers={
            'Host': '127.0.0.1:%d' % self.server.port, 'Origin': 'http://127.0.0.1:%d' % self.server.port,
            'Content-Type': 'application/json', chat.KEY_HEADER: self.server.key})
        response = connection.getresponse()
        self.assertEqual(response.status, 200)
        lines = [json.loads(line) for line in response.read().splitlines()]
        connection.close()
        return lines

    def answer_row(self):
        with closing(self.server.sessions.connect()) as db:
            return dict(db.execute("SELECT role, target, text, status FROM messages WHERE role != 'user' "
                                   'ORDER BY created DESC, seq DESC LIMIT 1').fetchone())

    def test_this_machine_answers_first_when_free(self):
        self.plays = []
        environ, _, _ = fc.plan(self, [fc.init_event(), fc.text('here'), fc.result('here')])
        with patch.dict('os.environ', FAKE_CLAUDE_PLAN=environ['FAKE_CLAUDE_PLAN']):
            lines = self.send()
        self.assertEqual(lines[1:], [{'t': 'machine', 'name': 'alice'}, {'t': 'text', 'd': 'here'},
                                     {'t': 'done', 'status': 'ok'}])
        self.assertEqual((self.calls, self.answer_row()['target']), ([], 'local'))

    def test_a_limited_machine_goes_to_a_member(self):
        with closing(self.alice.open()) as db:
            store.mark_limited(db, time.time() + 3600)
        self.plays = [(['from a member'], 'ok')]
        with patch.object(assistant, 'OwnRun', side_effect=AssertionError('a limited machine started a run')):
            lines = self.send()
        self.assertEqual(lines[1], {'t': 'machine', 'name': self.calls[0]})
        self.assertEqual(self.answer_row(), {'role': 'assistant', 'target': self.calls[0], 'text': 'from a member',
                                             'status': 'ok'})

    def test_a_members_text_that_is_not_valid_unicode_is_stored_and_the_send_ends(self):
        self.configure(assistant={'kind': 'none'})
        line = json.dumps({'t': 'text', 'd': 'half \ud800 pair'}).encode()   # As it comes from the member.
        self.plays = [([exchange.parse_prompt_line(line)['d']], 'ok')]
        lines = self.send()
        self.assertEqual(lines[-2:], [{'t': 'text', 'd': 'half ? pair'}, {'t': 'done', 'status': 'ok'}])
        self.assertEqual((self.answer_row()['text'], self.answer_row()['status']), ('half ? pair', 'ok'))

    def test_a_busy_machine_goes_to_a_member(self):
        self.plays = [(['from a member'], 'ok')]
        with lock.try_hold(self.alice.folder / assistant.RUN_LOCK) as held:
            self.assertTrue(held)
            lines = self.send()
        self.assertEqual((len(self.calls), lines[1]['name'], lines[-1]['status']), (1, self.calls[0], 'ok'))

    def test_a_member_answering_busy_is_skipped_and_the_next_one_answers(self):
        self.configure(assistant={'kind': 'none'})
        self.plays = [([], 'busy'), (['second'], 'ok')]
        lines = self.send()
        self.assertEqual(len(set(self.calls)), 2)   # Both read the chat: both are named, in the order they were tried.
        self.assertEqual([line for line in lines if line['t'] in ('machine', 'text')],
                         [{'t': 'machine', 'name': self.calls[0]}, {'t': 'machine', 'name': self.calls[1]},
                          {'t': 'text', 'd': 'second'}])
        self.assertEqual(self.answer_row()['target'], self.calls[1])

    def test_three_members_skipped_then_the_search_and_a_fourth_is_never_tried(self):
        self.configure(assistant={'kind': 'none'})
        self.plays = [([], 'limited'), ([], 'off'), ([], client.UNREACHABLE), (['never'], 'ok')]
        lines = self.send()
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(len(set(self.calls)), 3)
        self.assertEqual([line['t'] for line in lines], ['session'] + ['machine'] * 3 + ['search', 'text', 'done'])
        self.assertEqual([line['name'] for line in lines[1:4]], self.calls)
        self.assertTrue(lines[5]['d'].startswith('No machine can answer right now. Here is what the network knows'))
        self.assertEqual(self.answer_row()['role'], 'search')

    def test_one_deadline_for_the_whole_send_and_no_member_after_it(self):
        self.configure(assistant={'kind': 'none'})
        self.plays = [([], 'busy', 0.5), (['late'], 'ok')]   # A member that holds the connection, then says busy.
        with patch.object(client, 'PROMPT_DEADLINE', 0.4):
            lines = self.send()
        self.assertEqual(len(self.calls), 1)
        self.assertLessEqual(self.deadlines[0], 0.4)
        self.assertEqual([line['t'] for line in lines], ['session', 'machine', 'done'])
        self.assertEqual((lines[-1]['status'], self.answer_row()['target']), ('failed', 'auto'))

    def test_later_members_get_only_what_is_left_of_the_deadline(self):
        self.configure(assistant={'kind': 'none'})
        self.plays = [([], 'busy', 0.3), (['second'], 'ok')]
        with patch.object(client, 'PROMPT_DEADLINE', 5.0):
            self.send()
        self.assertEqual(len(self.calls), 2)
        self.assertLessEqual(self.deadlines[1], self.deadlines[0] - 0.3)

    def test_a_row_no_machine_wrote_is_stored_as_auto(self):
        self.configure(assistant={'kind': 'none'})
        self.plays = [([], 'busy'), (['second'], 'ok')]
        with patch.object(chat.Handler, 'gone', lambda handler: len(self.calls) >= 1):   # Stop after a skipped one.
            self.send()   # The page counts as gone, so no done line is written; the row says stopped.
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.answer_row(), {'role': 'assistant', 'target': 'auto', 'text': '', 'status': 'stopped'})
        with patch.object(pick, 'members', side_effect=chat.sqlite3.OperationalError('locked')):
            self.assertEqual(self.send()[-1]['status'], 'failed')   # An error before any attempt.
        self.assertEqual(self.answer_row()['target'], 'auto')

    def test_a_failure_after_text_is_never_retried_elsewhere(self):
        self.configure(assistant={'kind': 'none'})
        self.plays = [(['half an '], 'failed'), (['duplicate'], 'ok')]
        lines = self.send()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(lines[-1], {'t': 'done', 'status': 'failed'})
        self.assertEqual(self.answer_row(), {'role': 'assistant', 'target': self.calls[0], 'text': 'half an ',
                                             'status': 'failed'})

    def test_a_limit_after_text_is_never_retried_elsewhere(self):
        self.configure(assistant={'kind': 'none'})
        self.plays = [(['partial '], 'limited'), (['duplicate'], 'ok')]
        lines = self.send()
        self.assertEqual((len(self.calls), lines[-1]['status']), (1, 'limited'))
        self.assertEqual(self.answer_row()['text'], 'partial ')

    def test_this_machine_limited_after_text_is_not_retried_on_a_member(self):
        self.plays = [(['duplicate'], 'ok')]
        environ, _, _ = fc.plan(self, [fc.init_event(), fc.text('started '),
                                       fc.result("You've hit your session limit · resets 3pm", error=True)])
        with patch.dict('os.environ', FAKE_CLAUDE_PLAN=environ['FAKE_CLAUDE_PLAN']):
            lines = self.send()
        self.assertEqual((self.calls, lines[-1]['status']), ([], 'limited'))
        self.assertEqual(lines[1], {'t': 'machine', 'name': 'alice'})

    def test_a_failure_before_text_is_not_retried_either(self):
        self.configure(assistant={'kind': 'none'})
        self.plays = [([], 'failed'), (['duplicate'], 'ok')]
        self.assertEqual((self.send()[-1]['status'], len(self.calls)), ('failed', 1))

    def test_only_open_listening_unrevoked_members_in_random_order_at_most_three(self):
        self.offer('erin', 'limited')
        quiet = self.net.member('frank')   # Never published an address: it can send prompts, never receive one.
        fixture.deliver(quiet, self.alice)
        self.offer('frank', 'open')
        firsts = set()
        for _ in range(40):
            found, exchanged = pick.members(self.alice)
            self.assertFalse(exchanged)
            self.assertEqual(sorted(found), ['bob', 'carol', 'dave'])
            firsts.add(found[0])
        self.assertGreater(len(firsts), 1)
        for name in ('bob', 'carol', 'dave', 'erin'):
            self.offer(name, 'open')
        self.assertEqual(len(pick.members(self.alice)[0]), pick.MAX_MEMBERS)

    def test_fresh_offers_need_no_exchange_and_stale_ones_get_exactly_one(self):
        asks = []
        with patch.object(client, 'ask', lambda member, screen=None: asks.append(member.name)):
            self.assertEqual(pick.members(self.alice)[1], False)
            self.assertEqual(asks, [])
            with closing(self.alice.open()) as db:
                db.execute('UPDATE peers SET offer_seen=?', (time.time() - 16 * 60,))
            self.assertEqual(pick.members(self.alice), ([], True))   # The fake exchange changed nothing.
            self.assertEqual(asks, ['alice'])


if __name__ == '__main__':
    unittest.main()
