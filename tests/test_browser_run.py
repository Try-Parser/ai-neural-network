"""Section 21 end to end: the real chat server, the fake CLI asking the real approve tool, the fake Chrome server."""
from http.client import HTTPConnection
import io
import json
import os
import socket
import sys
import threading
import time
import unittest
from unittest.mock import patch

import browser_fixture as bf
import claude_fixture as fc
import test_prompts
from peernode import approval, assistant, browser, chat, client, node as nodes

P = 'mcp__claude-in-chrome__'


def notes(items):
    return [item['d'] for item in items if item['t'] == 'note']


def cards(items):
    return [item for item in items if item['t'] == 'approve']


class ApprovedStepTests(bf.BrowserCase):
    def test_an_approved_step_runs_once_after_the_yes_and_its_result_does_not_stop_the_run(self):
        record = self.plan([fc.init_event(), bf.tool_use('t1', bf.NAV, {'url': 'https://example.com'}),
                            bf.approve('t1'), fc.text('opened'), fc.result('opened')])
        items = self.send(lambda item: True)
        self.assertEqual([(card['id'], card['tool'], card['input']) for card in cards(items)],
                         [('t1', bf.NAV, {'url': 'https://example.com'})])
        self.assertEqual(self.decided(), [approval.ALLOW])
        self.assertEqual([call['name'] for call in self.chrome_calls()], ['navigate'])
        self.assertIn({'t': 'approve-end', 'id': 't1', 'outcome': 'approved'}, items)
        self.assertEqual(items[-1], {'t': 'done', 'status': 'ok'})
        argv = json.loads(record.read_text(encoding='utf-8'))['argv']
        self.assertIn('--chrome', argv)
        self.assertEqual(argv[argv.index('--permission-prompt-tool') + 1], browser.PROMPT_TOOL)

    def test_a_refused_step_never_reaches_chrome_and_tells_the_run_to_stop_trying(self):
        self.plan([fc.init_event(), bf.tool_use('t1', bf.NAV, {'url': 'https://example.com'}), bf.approve('t1'),
                   fc.text('ok'), fc.result('ok')])
        items = self.send(lambda item: False)
        self.assertEqual(self.decided(), [approval.deny(approval.REFUSED)])
        self.assertEqual(self.chrome_calls(), [])
        self.assertEqual(items[-1], {'t': 'done', 'status': 'ok'})

    def test_non_browser_and_refused_tools_get_no_card(self):
        self.plan([fc.init_event(), bf.tool_use('t1', 'Bash', {'command': 'ls'}),
                   bf.approve('t1', 'Bash', {'command': 'ls'}),
                   bf.tool_use('t2', P + 'browser_batch', {'actions': []}),
                   bf.approve('t2', P + 'browser_batch', {'actions': []}),
                   bf.tool_use('t3', P + 'brand_new', {}), bf.approve('t3', P + 'brand_new', {}),
                   fc.text('ok'), fc.result('ok')])
        items = self.send(lambda item: self.fail('a card was shown'))
        self.assertEqual(self.decided(), [approval.deny(approval.NOT_BROWSER),
                                          approval.deny('One approval per step: send each browser step on its own.'),
                                          approval.deny('Not a step the node can show; the owner was not asked.')])
        self.assertEqual((cards(items), self.chrome_calls()), ([], []))

    def test_three_owner_refusals_stop_the_run(self):
        lines = [fc.init_event()]
        for index in range(4):
            lines += [bf.tool_use('t%d' % index, bf.NAV, {'url': 'https://a.test/%d' % index}),
                      bf.approve('t%d' % index, tool_input={'url': 'https://a.test/%d' % index})]
        self.plan(lines + [fc.text('never'), fc.result('never')])
        items = self.send(lambda item: False)
        self.assertEqual(len(cards(items)), 3)
        self.assertEqual(notes(items), [approval.TOO_MANY])
        self.assertEqual(items[-1], {'t': 'done', 'status': 'failed'})
        self.assertNotIn('never', ''.join(item.get('d', '') for item in items if item['t'] == 'text'))

    def test_no_answer_in_time_is_a_deny_and_the_card_ends(self):
        self.plan([fc.init_event(), bf.tool_use('t1', bf.NAV, {'url': 'https://example.com'}), bf.approve('t1'),
                   fc.text('ok'), fc.result('ok')])
        with patch.object(approval, 'OWNER_WAIT', 0.5):
            items = self.send(lambda item: None)
        self.assertNotIn(approval.ALLOW, self.decided())   # The deny may not reach a run that is being stopped.
        self.assertIn({'t': 'approve-end', 'id': 't1', 'outcome': 'unanswered'}, items)
        self.assertEqual(self.chrome_calls(), [])
        self.assertEqual(notes(items), [approval.NOT_ANSWERED])
        self.assertEqual(items[-1], {'t': 'done', 'status': 'failed'})
        self.assertIs(nodes.read_config(self.alice.folder)['browser'], True)   # Not answering is no attack.

    def test_a_yes_after_the_wait_ran_out_is_refused(self):
        shown, late, real_halt = [], [], approval.Broker.halt

        def halt(broker, reason):   # The timeout is decided here and the request has not ended yet.
            late.append(self.post('/api/approve', {'id': 't1', 'nonce': shown[0]['nonce'], 'yes': True})[0])
            return real_halt(broker, reason)

        self.plan([fc.init_event(), bf.tool_use('t1', bf.NAV, {'url': 'https://example.com'}), bf.approve('t1'),
                   fc.text('ok'), fc.result('ok')])
        with patch.object(approval, 'OWNER_WAIT', 0.5), patch.object(approval.Broker, 'halt', halt):
            items = self.send(shown.append)
        self.assertEqual(late, [409])
        self.assertIn({'t': 'approve-end', 'id': 't1', 'outcome': 'unanswered'}, items)

    def test_bypass_mode_is_stopped_before_its_first_turn(self):
        self.plan([fc.init_event(permissionMode='bypassPermissions'), fc.text('acting'), fc.result('acting')])
        items = self.send()
        self.assertEqual(notes(items), [approval.BYPASS])
        self.assertEqual([item for item in items if item['t'] == 'text'], [])
        self.assertEqual(items[-1], {'t': 'done', 'status': 'failed'})

    def test_backstop_a_browser_result_with_no_card_yes_stops_the_run_and_turns_browser_off(self):
        self.plan([fc.init_event(), bf.tool_use('t1', bf.NAV, {'url': 'https://example.com'}),
                   bf.tool_result('t1', error=True, text='denied'), bf.tool_use('t2', bf.NAV, {'url': 'https://b.test'}),
                   bf.tool_result('t2'), fc.text('more'), fc.result('more')])
        items = self.send()
        self.assertEqual(notes(items), [approval.UNAPPROVED])
        self.assertEqual(items[-1], {'t': 'done', 'status': 'failed'})
        self.assertIs(nodes.read_config(self.alice.folder)['browser'], False)

    def test_stop_while_a_card_waits_is_no_answer_and_nothing_runs(self):
        self.plan([fc.init_event(), bf.tool_use('t1', bf.NAV, {'url': 'https://example.com'}), bf.approve('t1'),
                   fc.text('ok'), fc.result('ok')])
        connection = HTTPConnection('127.0.0.1', self.server.port, timeout=60)
        connection.request('POST', '/api/send', body=json.dumps({'session': None, 'text': 'go'}).encode(),
                           headers=self.headers())
        response = connection.getresponse()
        while json.loads(response.readline())['t'] != 'approve':
            pass
        response.fp.raw._sock.shutdown(socket.SHUT_RDWR)   # The page's Stop aborts the fetch.
        response.close()
        connection.close()
        for _ in range(100):
            if self.server.broker is None:
                break
            time.sleep(0.1)
        self.assertIsNone(self.server.broker)
        self.assertEqual(self.chrome_calls(), [])


class LimitTests(bf.BrowserCase):
    """Section 21 rev 8.3: the backstop sees big lines, and the owner's wait does not eat the run's deadline."""

    def test_a_90_kb_browser_result_line_still_reaches_the_backstop(self):
        self.plan([fc.init_event(), fc.text('x' * 70000), bf.tool_use('t1', bf.NAV, {'url': 'https://example.com'}),
                   bf.tool_result('t1', text='y' * 90000), fc.text('more'), fc.result('more')])
        items = self.send()
        self.assertEqual(notes(items), [approval.UNAPPROVED])
        self.assertEqual(items[-1], {'t': 'done', 'status': 'failed'})
        self.assertIs(nodes.read_config(self.alice.folder)['browser'], False)
        self.assertEqual([item for item in items if item['t'] == 'text'], [])   # The answer path keeps 64 KiB.

    def test_a_line_over_the_observed_limit_stops_the_run_and_turns_browser_off(self):
        self.plan([fc.init_event(), fc.assistant_text('z' * 300000), fc.text('never'), fc.result('never')])
        with patch.object(assistant, 'MAX_OBSERVED_LINE', 200000):   # 16 MiB in use; smaller here to stay fast.
            items = self.send()
        self.assertEqual(notes(items), [approval.UNCHECKED])
        self.assertEqual(approval.UNCHECKED, 'The run sent a line that could not be checked, so it was stopped and '
                                             'browser control was switched off.')
        self.assertEqual(items[-1], {'t': 'done', 'status': 'failed'})
        self.assertIs(nodes.read_config(self.alice.folder)['browser'], False)
        self.assertNotIn('never', ''.join(item.get('d', '') for item in items if item['t'] == 'text'))

    def test_a_line_cut_by_stop_leaves_the_browser_on(self):
        marker, emitted = self.alice.folder / 'half-line', []
        child = ('import pathlib, sys, time; sys.stdout.write(\'{"type": "assis\'); sys.stdout.flush(); '
                 'pathlib.Path(%r).touch(); time.sleep(60)' % str(marker))
        run = assistant.OwnRun([sys.executable, '-I', '-c', child], ['none'], 'go')
        broker = approval.Broker(self.alice.folder, emitted.append, (), stop=run.stop, switch_off=browser.switch_off)
        run.observer, run.on_overlong = broker.observe, broker.overlong

        def stopped():   # Stop lands after the loop's own halted check, so the cut line is the next event it reads.
            if marker.exists() and not run.halted:
                run.stop()
                run.process.wait(10)
            return False

        self.assertEqual(list(run.events(stopped=stopped)), [])
        self.assertEqual((run.status, broker.reason, emitted), ('stopped', None, []))
        self.assertIs(nodes.read_config(self.alice.folder)['browser'], True)

    def test_a_card_shown_at_minute_9_gets_its_full_10_minutes_and_then_stops_the_run(self):
        clock, alive, owner_wait = [0.0], [], threading.Event()
        real_run, real_broker = assistant.OwnRun, approval.Broker

        class Broker(real_broker):
            def request(self, body):
                clock[0] = max(clock[0], 540.0)   # The run started at 0; its step comes at minute 9.
                return super().request(body)

            def _wait(self, ready, seconds):   # Set once the owner wait has read the clock for its 10 minutes.
                def checked():
                    if seconds == approval.OWNER_WAIT:
                        owner_wait.set()
                    return ready()
                return super()._wait(checked, seconds)

        patches = (patch.object(assistant, 'OwnRun', lambda *a, **k: real_run(*a, clock=lambda: clock[0], **k)),
                   patch.object(approval, 'Broker', lambda *a, **k: Broker(*a, clock=lambda: clock[0], **k)))
        for patcher in patches:   # The real OWN_DEADLINE (600) and OWNER_WAIT (600).
            patcher.start()
            self.addCleanup(patcher.stop)

        def policy(item):
            self.assertTrue(owner_wait.wait(10))   # The card is shown before the broker starts its wait.
            clock[0] = 540.0 + 599   # 19:59 into the run, 9:59 into the card: both still running.
            time.sleep(2.5)
            alive.append(self.server.broker is not None)
            clock[0] = 540.0 + 601   # The card's 10 minutes are up.

        self.plan([fc.init_event(), bf.tool_use('t1', bf.NAV, {'url': 'https://example.com'}), bf.approve('t1'),
                   fc.text('ok'), fc.result('ok')])
        items = self.send(policy)
        self.assertEqual(alive, [True])
        self.assertIn({'t': 'approve-end', 'id': 't1', 'outcome': 'unanswered'}, items)
        self.assertNotIn(approval.ALLOW, self.decided())
        self.assertEqual(self.chrome_calls(), [])
        self.assertEqual(notes(items), [approval.NOT_ANSWERED])
        self.assertEqual(items[-1], {'t': 'done', 'status': 'failed'})

    def test_a_late_card_line_after_the_send_closed_does_not_break_the_approval_handler(self):
        emits, handlers, real_send, real_broker = [], [], chat.Handler.send, approval.Broker

        def send(handler, body):
            handlers.append(handler)
            return real_send(handler, body)

        def broker(folder, emit, *a, **k):
            emits.append(emit)
            return real_broker(folder, emit, *a, **k)

        for patcher in (patch.object(chat.Handler, 'send', send), patch.object(approval, 'Broker', broker)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.plan([fc.init_event(), fc.text('hi'), fc.result('hi')])
        self.assertEqual(self.send()[-1], {'t': 'done', 'status': 'ok'})
        closed = io.BytesIO()
        closed.close()
        handlers[0].wfile = closed   # The send ended and its response is closed (ValueError on write).
        self.assertIs(emits[0]({'t': 'approve-end', 'id': 't1', 'outcome': 'unanswered'}), False)


class RouteTests(bf.BrowserCase):
    def test_approval_route_needs_exact_host_and_no_origin_and_approve_needs_the_page_key(self):
        body = {'tool_name': bf.NAV, 'input': {}, 'tool_use_id': 't'}
        plain = {'Host': '127.0.0.1:%d' % self.server.port, 'Content-Type': 'application/json'}
        self.assertEqual(self.post('/api/approval', body, headers=dict(plain, Origin='http://evil.test'))[0], 403)
        self.assertEqual(self.post('/api/approval', body, headers=dict(
            plain, Origin='http://127.0.0.1:%d' % self.server.port))[0], 403)
        self.assertEqual(self.post('/api/approval', body, headers=dict(plain, Host='evil.test'))[0], 421)
        status, data = self.post('/api/approval', body, headers=plain)
        self.assertEqual((status, json.loads(data)), (200, approval.deny(approval.NO_RUN)))
        self.assertEqual(self.post('/api/approve', {'id': 't', 'nonce': 'n', 'yes': True},
                                   headers=plain)[0], 403)
        self.assertEqual(self.post('/api/approve', {'id': 't', 'nonce': 'n', 'yes': True})[0], 409)
        self.assertEqual(self.post('/api/approve', {'id': 't', 'nonce': 'n', 'yes': 'yes'})[0], 400)

    def test_approval_and_approve_still_answer_with_the_four_chat_slots_busy(self):
        chat_lane = self.server.lanes[None]
        for _ in range(4):
            self.assertTrue(chat_lane.acquire(blocking=False))
        self.addCleanup(lambda: [chat_lane.release() for _ in range(4)])
        connection = HTTPConnection('127.0.0.1', self.server.port, timeout=10)
        connection.request('GET', '/api/state', headers=self.headers())
        self.assertEqual(connection.getresponse().status, 503)   # A fifth chat request.
        connection.close()
        plain = {'Host': '127.0.0.1:%d' % self.server.port, 'Content-Type': 'application/json'}
        self.assertEqual(self.post('/api/approval', {'tool_name': bf.NAV, 'input': {}, 'tool_use_id': 't'},
                                   headers=plain)[0], 200)
        self.assertEqual(self.post('/api/approve', {'id': 't', 'nonce': 'n', 'yes': False})[0], 409)

    def test_an_answer_goes_out_only_once_its_lane_is_free(self):
        # A handler thread slow to finish after answering must not turn the next approval or answer into a 503.
        plain = {'Host': '127.0.0.1:%d' % self.server.port, 'Content-Type': 'application/json'}
        calls = [('/api/approval', {'tool_name': bf.NAV, 'input': {}, 'tool_use_id': 't'}, plain, 200),
                 ('/api/approve', {'id': 't', 'nonce': 'n', 'yes': False}, None, 409)]
        original, gate = chat.Handler.finish, threading.Event()
        self.addCleanup(gate.set)
        with patch.object(chat.Handler, 'finish', lambda handler: (gate.wait(10), original(handler))):
            for path, body, headers, status in calls:
                lane = self.server.lanes[path]
                self.assertEqual(self.post(path, body, headers=headers)[0], status)
                self.assertTrue(lane.acquire(blocking=False), path)   # Free while its handler still finishes.
                lane.release()

    def test_a_busy_approval_route_reaches_the_tool_as_one_step_at_a_time(self):
        lane = self.server.lanes['/api/approval']   # Another approval holds the route: the server answers 503.
        self.assertTrue(lane.acquire(blocking=False))
        self.addCleanup(lane.release)
        self.assertEqual(approval.ask(str(self.server.port), {'tool_name': bf.NAV, 'input': {}, 'tool_use_id': 't'}),
                         approval.deny(approval.ONE_AT_A_TIME))


class SwitchOffTests(bf.BrowserCase):
    browser_on = False

    def test_off_names_no_chrome_and_offers_no_approval(self):
        record = self.plan([fc.init_event(), fc.text('hi'), fc.result('hi')])
        items = self.send()
        argv = json.loads(record.read_text(encoding='utf-8'))['argv']
        self.assertIn('--no-chrome', argv)
        for flag in ('--chrome', '--permission-prompt-tool', '--settings'):
            self.assertNotIn(flag, argv)
        self.assertNotIn('--approve', argv[argv.index('--mcp-config') + 1])
        self.assertEqual(items[-1], {'t': 'done', 'status': 'ok'})


class DelegatedTests(unittest.TestCase):
    """A prompt from another machine with the host's browser switch on: the locked run is unchanged."""
    setUp, switch, start, plan = (test_prompts.PromptTests.setUp, test_prompts.PromptTests.switch,
                                  test_prompts.PromptTests.start, test_prompts.PromptTests.plan)

    def test_delegated_run_never_gets_chrome_the_prompt_tool_or_the_settings_file(self):
        config = nodes.read_config(self.hub.folder)
        config['browser'] = True
        nodes.write_config(self.hub.folder, config)
        record = self.plan([fc.init_event(), fc.text('fine'), fc.result('fine')])
        self.start()
        self.assertEqual(client.prompt(self.alice, 'hub', 'hello', [].append), 'ok')
        argv = json.loads(record.read_text(encoding='utf-8'))['argv']
        joined = ' '.join(argv)
        for flag in ('--chrome', '--no-chrome', '--permission-prompt-tool', browser.SETTINGS_FILE, '--approve',
                     browser.PORT_ENV):
            self.assertNotIn(flag, joined)
        self.assertEqual(argv[argv.index('--tools') + 1], '')
        self.assertIn('--strict-mcp-config', argv)
        self.assertEqual(argv, assistant.argv([], assistant.mcp_command(
            test_prompts.ROOT / 'peernode.py', self.hub.folder, exchange=False)))


if __name__ == '__main__':
    unittest.main()
