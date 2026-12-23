"""What a session runs (section 19.5): the list hook calls build, the names that may leave, and when they are sent."""
import json
import time
import unittest

import peer_fixture as fixture
from peernode import exchange, sessions, statuses, tools, work
from peernode.screen import Screen


def listed(*items):
    """background_tasks as Claude Code sends it: a JSON string."""
    return json.dumps([dict({'status': 'running', 'description': 'CANARY-description', 'command': 'CANARY-command'}, **item)
                       for item in items])


AGENT = {'id': 'a1', 'type': 'subagent', 'agent_type': 'frank'}
FLOW = {'id': 'w1', 'type': 'workflow', 'name': 'night-audit'}
SHELL = {'id': 's1', 'type': 'shell', 'name': 'shell-name'}


class ListTests(unittest.TestCase):
    def setUp(self):
        self.now = 100
        self.work = work.Work(fixture.Screenless(), lambda: self.now)

    def names(self):
        return [row['client'] for row in self.work.rows()]

    def test_an_agent_is_listed_from_its_start_to_its_stop(self):
        self.work.take('SubagentStart', 'a1', 'Explore')
        self.assertEqual(self.work.rows(), [{'client': 'agent.Explore', 'since': 100}])
        self.work.take('SubagentStop', 'a1', 'Explore')
        self.assertEqual(self.work.rows(), [])

    def test_the_list_at_stop_removes_what_ended_and_adds_what_runs(self):
        self.work.take('SubagentStart', 'gone', 'Explore')   # Interrupted: it sent no stop.
        self.work.take('Stop', '', '', listed(AGENT, SHELL, dict(AGENT, id='a2', status='completed')))
        self.assertEqual(self.names(), ['agent.frank'])
        self.work.take('SubagentStop', 'a1', 'frank')
        self.work.take('Stop', '', '', listed(AGENT))   # Still running after all, for example resumed.
        self.assertEqual(self.names(), ['agent.frank'])
        self.work.take('Stop', '', '', listed(FLOW))
        self.work.take('Stop', '', '', listed(AGENT))
        self.assertEqual(self.names(), ['agent.frank'])   # The workflow ended.
        self.work.take('Stop', '', '', '[]')
        self.assertEqual(self.names(), [])

    def test_a_workflows_own_agents_wait_for_their_own_stop(self):
        self.work.take('SubagentStart', 'inner', 'workflow-subagent')
        self.work.take('Stop', '', '', listed(FLOW))
        self.assertEqual(self.names(), ['agent.workflow-subagent', 'workflow.night-audit'])
        self.work.take('SubagentStop', 'inner', 'workflow-subagent')
        self.assertEqual(self.names(), ['workflow.night-audit'])

    def test_a_missing_or_unreadable_list_changes_nothing(self):
        self.work.take('SubagentStart', 'a1', 'Explore')
        for tasks in (None, '', '${background_tasks}', '[{"id"', '{}', 'null', 5, [AGENT], '[' * 100000):
            self.work.take('Stop', '', '', tasks)
            self.assertEqual(self.names(), ['agent.Explore'], str(tasks)[:20])
        self.work.take('Stop', '', '', json.dumps([5, None, {}, {'id': 7, 'type': 'subagent', 'status': 'running'},
                                                   {'id': 'x', 'type': ['subagent'], 'status': 'running'},
                                                   dict(AGENT, id='a2', status='running')]))
        self.assertEqual(self.names(), ['agent.frank'])   # Bad items are left out, the good one counts.

    def test_an_unknown_id_or_an_empty_type_adds_nothing(self):
        for call in (('SubagentStop', 'x', 'Explore'), ('SubagentStop', 'x', ''), ('SubagentStart', 'x', ''),
                     ('SubagentStart', '', 'Explore'), ('SubagentStart', 'x' * 201, 'Explore'), ('SubagentStart', None, None),
                     ('PreToolUse', 'x', 'Explore'), (None, None, None)):
            self.work.take(*call)
            self.assertEqual(self.names(), [], call)

    def test_three_starts_of_one_id_are_one_row_with_the_first_start(self):
        for self.now in (100, 200, 300):
            self.work.take('SubagentStart', 'a1', 'Explore')
        self.assertEqual(self.work.rows(), [{'client': 'agent.Explore', 'since': 100}])

    def test_the_newest_20_are_sent_and_the_others_come_back_when_those_end(self):
        for index in range(25):
            self.work.take('SubagentStart', 'a%d' % index, 'n%02d' % index)
        self.assertEqual(self.names(), ['agent.n%02d' % index for index in range(5, 25)])
        for index in range(10, 25):
            self.work.take('SubagentStop', 'a%d' % index, 'n%02d' % index)
        self.assertEqual(self.names(), ['agent.n%02d' % index for index in range(10)])
        self.work.take('Stop', '', '', listed(*(dict(AGENT, id='l%d' % index, agent_type='m%02d' % index) for index in range(25))))
        self.work.take('SubagentStop', 'l24', 'm24')
        self.assertEqual(self.names(), ['agent.m%02d' % index for index in range(4, 24)])

    def test_no_more_than_200_are_held_in_memory(self):
        for index in range(300):
            self.work.take('SubagentStart', 'a%d' % index, 'n%d' % index)
        self.assertEqual(list(self.work.items), ['a%d' % index for index in range(100, 300)])

    def test_work_without_a_name_reads_as_hidden_never_as_its_description(self):
        self.work.take('Stop', '', '', listed({'id': 'w1', 'type': 'workflow'}, {'id': 'a1', 'type': 'subagent'}))
        self.assertEqual(self.names(), ['workflow.-', 'agent.-'])


class NameTests(unittest.TestCase):
    def test_only_a_name_that_passes_whole_is_cut(self):
        screen = Screen({'forbidden_terms': None})
        screen.terms = ['examplecorp', 'corp.secret']
        for name, shown in (('frank-coder', 'frank-coder'), ('plugin:reviewer', 'plugin.reviewer'), ('n' * 60, 'n' * 27),
                            ('two words', '-'), ('a\u202eb', '-'), ('caf\u00e9', '-'), ('', '-'), (None, '-'), (5, '-'),
                            ('examplecorp-audit', '-'), ('corp:secret', '-'),
                            ('a-prefix-of-27-characters-x-examplecorp', '-'), ('proj-' + 'a1B2' * 8, '-'), ('x' * 500, '-')):
            with self.subTest(name=name):
                self.assertEqual(work.label(name, screen), shown)
        self.assertEqual(work.label('frank-coder', sessions.UNSCREENED), '-')   # No readable forbidden-terms file.

    def test_every_form_fits_the_wire_and_a_client_cannot_look_like_work(self):
        for kind in ('agent', 'workflow'):
            self.assertIsNotNone(exchange.CLIENT.fullmatch('%s.%s' % (kind, 'n' * work.MAX_NAME)))
        for name in ('agent.x', 'workflow.x', 'agent.'):
            self.assertEqual(sessions.client_label(name), '-')
        self.assertEqual(sessions.client_label('agentic.app'), 'agentic.app')

    def test_a_split_reads_a_members_rows(self):
        rows = [{'folder': 'p', 'client': name, 'since': 1} for name in ('claude-code', 'agent.a.b', 'workflow.', 'agent-x')]
        found, running = work.split(rows)
        self.assertEqual([row['client'] for row in found], ['claude-code', 'agent-x'])
        self.assertEqual([(item['kind'], item['name']) for item in running], [('agent', 'a.b'), ('workflow', '-')])


class SenderTests(unittest.TestCase):
    def sender(self, waits=(), running=(), again=60):
        """Its claim answers `waits` first and then 0; `running` answers in turn and then False."""
        waits, running, self.sent = list(waits), list(running), []
        return work.Sender(lambda: waits.pop(0) if waits else 0, lambda: self.sent.append(time.monotonic()),
                           lambda: running.pop(0) if running else False, again)

    def finish(self, sender):
        end = time.monotonic() + 10
        while sender.thread is not None and time.monotonic() < end:
            time.sleep(0.01)
        self.assertIsNone(sender.thread)   # Nothing runs: no thread, so no timer.

    def test_no_call_no_thread(self):
        sender = self.sender()
        time.sleep(0.05)
        self.assertEqual((sender.thread, self.sent), (None, []))

    def test_calls_inside_the_limit_go_with_one_exchange_after_it(self):
        sender, started = self.sender(waits=[0.4]), time.monotonic()
        for _ in range(10):
            sender.mark()
        self.assertLess(time.monotonic() - started, 0.3)   # No call waits.
        self.finish(sender)
        self.assertEqual(len(self.sent), 1)
        self.assertGreaterEqual(self.sent[0] - started, 0.35)

    def test_running_work_is_sent_again_and_the_thread_ends_after_it(self):
        sender = self.sender(running=[True, True], again=0.1)
        sender.mark()
        self.finish(sender)
        self.assertEqual(len(self.sent), 3)

    def test_a_change_while_work_runs_does_not_wait_for_the_next_round(self):
        sender = self.sender(running=[True], again=60)
        sender.mark()
        while not self.sent:
            time.sleep(0.01)
        time.sleep(0.05)
        sender.mark()
        self.finish(sender)
        self.assertEqual(len(self.sent), 2)

    def test_a_failed_exchange_or_claim_never_leaves_a_dead_thread_behind(self):
        sender, tries = self.sender(running=[True], again=0.05), []

        def failing():
            tries.append(1)
            raise OSError('no route')

        sender.exchange = failing
        sender.mark()
        self.finish(sender)
        self.assertEqual(len(tries), 2)
        sender.claim = lambda: 1 / 0
        sender.mark()
        self.finish(sender)

    def test_work_that_goes_on_is_sent_again_before_its_last_status_is_too_old(self):
        self.assertLess(work.AGAIN + tools.REFRESH_AFTER, statuses.STALE)

    def test_close_ends_a_waiting_thread_and_a_late_call_starts_none(self):
        sender = self.sender(waits=[60, 60])
        sender.mark()
        thread = sender.thread
        self.assertTrue(thread.daemon)   # A killed or finished server never waits for it.
        sender.close()
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.sent, [])
        late = self.sender()
        late.close()
        late.mark()
        self.assertIsNone(late.thread)

    def test_a_close_while_the_thread_claims_ends_it_and_sends_nothing(self):
        sender = self.sender(running=[True], again=60)
        sender.claim = lambda: sender.close() or 0
        sender.mark()
        thread = sender.thread
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.sent, [])


if __name__ == '__main__':
    unittest.main()
