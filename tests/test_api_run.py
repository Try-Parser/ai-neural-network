"""ApiRun against a fake Chat Completions server in this process: the request, the tool loop and its lockdown, every
refusal, Stop on a blocked read (plain and TLS) and the limits. Hosted cases use TLS under a test CA."""
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import api_fixture as af
from peernode import api_run, api_wire, assistant, client, tools

SENTENCES = ('You have hit your limit. 429 insufficient_quota {"error": {"code": 402}} data: [DONE] Retry-After: 9')
BODY_KEYS = ['model', 'messages', 'tools', 'stream', 'max_completion_tokens']


class RunCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.ca, cls.chain = af.make_certificates(temp.name)

    def setUp(self):
        self.node = af.light_node(self)
        self.exchanges = []
        patcher = patch.object(client, 'ask', lambda *args, **options: self.exchanges.append(args) or {'offline': []})
        patcher.start()
        self.addCleanup(patcher.stop)

    def serve(self, *plays, hosted=False):
        server = af.ModelServer(self, *plays, chain=self.chain if hosted else None)
        if hosted:
            af.resolve_test_host(self, self.ca)
            af.store_key(self.node.folder, server.url)
        return server

    def make(self, url, own=False, effort=None, **options):
        entry = af.entry(url, **({'effort': effort} if effort else {}))
        return api_run.ApiRun(self.node, api_wire.provider(entry), 'New prompt:\nq', own=own, **options)

    def play(self, *plays, own=False, hosted=False, **options):
        """(run, text, server) of one whole run over these plays."""
        server = self.serve(*plays, hosted=hosted)
        run = self.make(server.url, own=own, **options)
        return run, ''.join(run.events()), server


class RequestTests(RunCase):
    def test_the_request_holds_exactly_the_designed_keys(self):
        run, text, server = self.play(af.reply(body=af.words()))
        self.assertEqual((run.status, run.until, run.note, text), ('ok', None, None, 'Answer.'))
        line, headers, _ = server.requests[0]
        body = server.bodies[0]
        self.assertEqual((line, list(body)), ('POST /v1/chat/completions HTTP/1.1', BODY_KEYS))
        self.assertEqual((body['model'], body['stream'], body['max_completion_tokens']), ('test-model', True, 4096))
        self.assertEqual([item['role'] for item in body['messages']], ['system', 'user'])
        self.assertEqual(body['messages'][1]['content'], 'New prompt:\nq')
        self.assertEqual(body['tools'], [{'type': 'function', 'function': {
            'name': 'ask_peers', 'description': tools.TOOLS[0]['description'],
            'parameters': {'type': 'object', 'additionalProperties': False, 'required': ['query'], 'properties': {
                'query': {'type': 'string', 'minLength': 1, 'maxLength': 200}}}}}])
        self.assertNotIn('authorization', headers)   # No key is stored: a server on this computer is asked without.
        self.assertEqual(headers['content-type'], 'application/json')

    def test_an_own_run_sees_the_network_state_too_and_effort_is_sent_when_given(self):
        run, _, server = self.play(af.reply(body=af.words()), own=True, effort='none')
        self.assertEqual(([item['function']['name'] for item in server.bodies[0]['tools']], run.deadline),
                         (['ask_peers', 'peer_status'], 600.0))
        self.assertEqual((list(server.bodies[0]), server.bodies[0]['reasoning_effort']),
                         (BODY_KEYS + ['reasoning_effort'], 'none'))

    def test_the_key_goes_to_its_own_origin_over_verified_tls_only(self):
        run, text, server = self.play(af.reply(body=af.words()), hosted=True)
        self.assertEqual((run.status, text, server.requests[0][1]['authorization']),
                         ('ok', 'Answer.', 'Bearer ' + af.KEY))
        self.assertNotIn(af.KEY, repr(vars(run)) + str(server.requests[0][2]))
        other = self.serve(af.reply(body=af.words()), hosted=True)
        af.store_key(self.node.folder, server.url)   # The key of the first server, the address of the second.
        run = self.make(other.url, own=True)
        self.assertEqual((list(run.events()), run.status, run.note), ([], 'failed', api_run.NO_KEY))
        self.assertEqual(other.connections, 0)
        local = self.serve(af.reply(body=af.words()))
        list(self.make(local.url).events())
        self.assertNotIn('authorization', local.requests[0][1])

    def test_an_untrusted_certificate_gets_nothing(self):
        server = self.serve(af.reply(body=af.words()), hosted=True)
        with patch.dict(os.environ, SSL_CERT_FILE=str(self.chain.with_name('leaf.csr'))):
            run = self.make(server.url)
            self.assertEqual((list(run.events()), run.status, server.requests), ([], 'off', []))

    def test_a_trusted_certificate_of_another_host_gets_nothing(self):
        server = self.serve(af.reply(body=af.words()), hosted=True)
        url = server.url.replace(af.HOST, af.OTHER)
        af.store_key(self.node.folder, url)
        run = self.make(url)
        self.assertEqual((list(run.events()), run.status, server.connections, server.requests), ([], 'off', 1, []))

    def test_a_redirect_is_never_followed(self):
        other = self.serve(af.reply(body=af.words()))
        for status in (301, 302, 307, 308):
            with self.subTest(status=status):
                run, _, server = self.play(af.reply(status, headers=['Location: ' + other.url]), hosted=True, own=True)
                self.assertEqual((run.status, run.note, server.connections, other.connections),
                                 ('failed', api_run.REQUEST_REFUSED % status, 1, 0))


class LoopTests(RunCase):
    def result(self, server, number=1):
        return [item['content'] for item in server.bodies[number]['messages'] if item['role'] == 'tool']

    def test_a_search_goes_round_and_unknown_members_go_back(self):
        extra = {'extra_content': {'google': {'thought_signature': 'abc=='}}}
        first = af.stream(af.delta('Let me look. '), af.delta(calls=[af.call('ask_peers', '{"query"', **extra)]),
                          af.delta(calls=[af.call(None, ': "steps"}', number=None)]), af.delta(finish='tool_calls'))
        run, text, server = self.play(af.reply(body=first), af.reply(body=af.words()))
        self.assertEqual((run.status, text, self.exchanges), ('ok', 'Let me look. Answer.', []))
        asked, answered = server.bodies[1]['messages'][2:]
        self.assertEqual(asked, {'role': 'assistant', 'content': 'Let me look. ', 'tool_calls': [
            {'id': 'call_a', 'type': 'function', **extra,
             'function': {'name': 'ask_peers', 'arguments': '{"query": "steps"}'}}]})
        self.assertEqual((answered['tool_call_id'], json.loads(answered['content'])['untrusted_peer_data'][0]['text']),
                         ('call_a', 'Take small steps.'))

    def test_a_delegated_run_reaches_the_cache_search_and_nothing_else(self):
        """Whatever name the model writes: no other function, no exchange, no child process."""
        names = ('ask_machine', 'peer_status', 'publish_entry', 'approve', 'Bash', 'ask_peers ', '__class__')
        first = af.stream(af.delta(calls=[
            af.call(name, '{"query": "x", "name": "bob", "prompt": "x"}', number, 'id%d' % number)
            for number, name in enumerate(names)] + [af.call('ask_peers', '{"query": "steps"}', 7, 'id7')]),
            af.delta(finish='tool_calls'))
        reached, real = [], tools.Tools.call

        def spy(found, params):
            reached.append((params['name'], found.exchange, [item['name'] for item in found.tools]))
            return real(found, params)

        with patch.object(tools.Tools, 'call', spy), patch.object(client, 'prompt') as sent, \
                patch('subprocess.Popen') as started:
            run, _, server = self.play(af.reply(body=first), af.reply(body=af.words()))
        self.assertEqual((run.status, reached), ('ok', [('ask_peers', False, ['ask_peers'])]))
        self.assertEqual(self.result(server)[:7], ['Unknown tool.'] * 7)
        self.assertEqual((self.exchanges, sent.called, started.called), ([], False, False))
        self.assertEqual([[item['function']['name'] for item in body['tools']] for body in server.bodies],
                         [['ask_peers']] * 2)

    def test_an_own_run_gets_no_tool_that_acts(self):
        first = af.stream(af.delta(calls=[
            af.call('ask_machine', '{"name": "bob", "prompt": "x"}', 0, 'a'), af.call('peer_status', '', 1, 'b'),
            af.call('publish_entry', '{"topic": "t", "text": "x"}', 2, 'c')]), af.delta(finish='tool_calls'))
        with patch.object(client, 'prompt') as sent:
            run, _, server = self.play(af.reply(body=first), af.reply(body=af.words()), own=True)
        results = self.result(server)
        self.assertEqual((run.status, results[0], results[2], sent.called),
                         ('ok', 'Unknown tool.', 'Unknown tool.', False))
        self.assertTrue(json.loads(results[1])['configured'])

    def test_only_the_first_search_of_an_own_run_exchanges(self):
        bad = af.stream(af.delta(calls=[af.call('ask_peers', '{"query": 7}')]), af.delta(finish='tool_calls'))
        twice = af.stream(af.delta(calls=[af.call('ask_peers', '{"query": "x"}', 0, 'a'),
                                          af.call('ask_peers', '{"query": "x"}', 1, 'b')]), af.delta(finish='stop'))
        run, _, _ = self.play(af.reply(body=bad), af.reply(body=twice), af.reply(body=af.stream(af.search())),
                              af.reply(body=af.words()), own=True)
        self.assertEqual((run.status, len(self.exchanges)), ('ok', 1))

    def test_arguments_that_do_not_fit_run_nothing(self):
        needs = 'ask_peers needs {"query": "text"}.'   # A model can use this line to call again.
        for arguments in ('{nope', '[]', '"x"', '{"query": ""}', '{"query": 7}', '{"topics": ["a"]}', '{}', '[' * 7000):
            with self.subTest(arguments=arguments[:20]), patch.object(tools.Tools, 'ask_peers') as searched:
                first = af.stream(af.delta(calls=[af.call('ask_peers', arguments)]), af.delta(finish='tool_calls'))
                run, _, server = self.play(af.reply(body=first), af.reply(body=af.words()))
                self.assertEqual((run.status, self.result(server), searched.called),
                                 ('ok', [needs], False))

    def test_what_small_models_really_send_still_runs(self):
        """Both argument objects are recorded from a small model on this computer."""
        first = af.stream(af.delta(calls=[
            af.call('peer_status', '{"type":"string","topics":["number of machines"]}', 0, 'a'),
            af.call('ask_peers', '{"topics":["docker","volumes","Windows"],"query":"What did other machines learn about '
                                 'small steps on Windows?"}', 1, 'b'),
            af.call('ask_peers', json.dumps({'query': 'steps ' * 60}), 2, 'c')]), af.delta(finish='tool_calls'))
        asked, real = [], tools.Tools.call

        def spy(found, params):
            asked.append(params)
            return real(found, params)

        with patch.object(tools.Tools, 'call', spy):
            run, _, server = self.play(af.reply(body=first), af.reply(body=af.words()), own=True)
        results = [json.loads(item) for item in self.result(server)]
        self.assertEqual((run.status, results[0]['configured']), ('ok', True))
        self.assertEqual([found['untrusted_peer_data'][0]['text'] for found in results[1:]], ['Take small steps.'] * 2)
        self.assertEqual(asked, [{'name': 'peer_status', 'arguments': {}}, {'name': 'ask_peers', 'arguments': {
            'query': 'What did other machines learn about small steps on Windows?'}},
            {'name': 'ask_peers', 'arguments': {'query': ('steps ' * 60)[:200]}}])

    def test_only_the_needed_arguments_are_offered(self):
        run, _, server = self.play(af.reply(body=af.words()), own=True)
        offered = {item['function']['name']: item['function']['parameters'] for item in server.bodies[0]['tools']}
        self.assertEqual({name: list(schema['properties']) for name, schema in offered.items()},
                         {'ask_peers': ['query'], 'peer_status': []})
        self.assertEqual(offered['ask_peers']['required'], ['query'])
        self.assertIn('topics', tools.TOOLS[0]['inputSchema']['properties'])   # Claude Code keeps the whole schema.

    def test_a_cut_or_withheld_turn_runs_no_call_and_says_so(self):
        for reason, line in api_run.UNFINISHED.items():
            with self.subTest(reason=reason):
                run, text, server = self.play(af.reply(body=af.stream(
                    af.delta('Half'), af.search(), af.delta(finish=reason))))
                self.assertEqual((run.status, text, server.connections), ('ok', 'Half' + line, 1))
                run, text, _ = self.play(af.reply(body=af.stream(af.search(), af.delta(finish=reason))))
                self.assertEqual((run.status, text), ('failed', line))

    def test_a_model_that_always_calls_stops_at_the_request_limit(self):
        for own, limit in ((False, 4), (True, 8)):
            with self.subTest(own=own):
                run, _, server = self.play(*[af.reply(body=af.stream(af.delta('T'), af.search()))] * 10,
                                           own=own)
                self.assertEqual((run.status, len(server.requests)), ('failed', limit))

    def test_the_body_never_passes_its_limit(self):
        self.node = af.light_node(self, ['steps ' + '\u00e9' * 394] * 40)   # Largest results: 20 long lessons each.
        full = af.stream(af.delta(calls=[af.call('ask_peers', '{"query": "steps"}', number, 'id%d' % number)
                                         for number in range(8)]))
        run, _, server = self.play(*[af.reply(body=full)] * 3, af.reply(body=af.words()))
        self.assertEqual(run.status, 'ok')
        self.assertLessEqual(max(len(body) for _, _, body in server.requests), 128 * 1024)
        self.assertGreater(len(server.requests[-1][2]), 100 * 1024)
        self.assertIn(api_run.NO_ROOM, self.result(server, 3))
        server = self.serve(af.reply(body=af.words()))
        run = api_run.ApiRun(self.node, api_wire.provider(af.entry(server.url)), 'x' * 128 * 1024)
        self.assertEqual((list(run.events()), run.status, server.connections), ([], 'failed', 0))


class RefusalTests(RunCase):
    def test_statuses_of_a_hosted_provider(self):
        for play, status, note, hours in (
                (af.refused(429, 'credit_balance_exhausted'), 'limited', None, 1),
                (af.refused(429, 'rate_limit_exceeded', headers=['Retry-After: 7200']), 'limited', None, 2),
                (af.refused(429, 'rate_limit_exceeded'), 'busy', None, None), (af.refused(503), 'busy', None, None),
                (af.refused(401, 'invalid_api_key'), 'failed', api_run.KEY_REFUSED, None),
                (af.refused(404), 'failed', api_run.NO_MODEL, None),
                (af.refused(400), 'failed', 'The provider refused the request (400).', None),
                (af.refused(500), 'failed', 'The provider refused the request (500).', None)):
            for own in (True, False):
                with self.subTest(play=play[:20], own=own):
                    run, text, server = self.play(play, own=own, hosted=True)
                    self.assertEqual((run.status, run.note, text), (status, note if own else None, ''))
                    self.assertEqual(None if run.until is None else round((run.until - time.time()) / 3600), hours)
                    self.assertEqual(server.connections, 1)   # No retry.

    def test_a_model_that_ends_with_nothing_is_not_told_as_silent(self):
        empty = af.reply(body=af.stream(   # Recorded from a small model on this computer.
            {'id': 'chatcmpl-1', 'object': 'chat.completion.chunk', 'created': 1797967237, 'model': 'small', 'choices': [
                {'index': 0, 'delta': {'role': 'assistant', 'content': ''}, 'finish_reason': None}]},
            {'id': 'chatcmpl-1', 'object': 'chat.completion.chunk', 'created': 1797967237, 'model': 'small', 'choices': [
                {'index': 0, 'delta': {}, 'finish_reason': 'stop'}]}))
        note = 'The model ended without an answer. Send it again, or try another model.'
        for plays in ([empty], [af.reply(body=af.stream(af.search())), empty]):
            for own, hosted in ((True, False), (True, True), (False, False)):
                with self.subTest(plays=len(plays), own=own, hosted=hosted):
                    run, text, server = self.play(*plays, own=own, hosted=hosted)
                    self.assertEqual((run.status, run.until, run.note, text, server.connections),
                                     ('failed', None, note if own else None, '', len(plays)))
        cut = af.reply(body=af.stream(af.delta(''), done=False))   # No proper end: the server went silent.
        self.assertEqual(self.play(cut, own=True)[0].note, api_run.LOCAL_SILENT)

    def test_a_run_cut_before_any_answer_is_not_told_as_silent(self):
        for reason, line in api_run.UNFINISHED.items():
            cut = af.reply(body=af.stream(af.delta(''), af.delta(finish=reason)))
            for plays in ([cut], [af.reply(body=af.stream(af.search())), cut]):
                for own, hosted in ((True, False), (True, True), (False, False)):
                    with self.subTest(reason=reason, plays=len(plays), own=own, hosted=hosted):
                        run, text, server = self.play(*plays, own=own, hosted=hosted)
                        self.assertEqual((run.status, run.until, run.note, text, server.connections),
                                         ('failed', None, None, line, len(plays)))

    def test_an_own_run_on_this_computer_only_fails(self):
        for play, note in ((af.refused(429, 'insufficient_quota'), api_run.LOCAL_REFUSED % 429),
                           (af.refused(402), api_run.LOCAL_REFUSED % 402), (af.refused(503), api_run.LOCAL_REFUSED % 503),
                           (af.refused(404), api_run.NO_MODEL), (b'', api_run.LOCAL_SILENT),
                           (af.reply(body=af.stream({'error': 'overloaded'})), api_run.LOCAL_SILENT)):
            with self.subTest(note=note):
                run, _, server = self.play(play, own=True)
                self.assertEqual((run.status, run.until, run.note), ('failed', None, note))
        server.down()   # The server is down: the same machine tells a member `off`.
        for own, status, note in ((True, 'failed', api_run.LOCAL_SILENT), (False, 'off', None)):
            run = self.make(server.url, own=own)
            self.assertEqual((list(run.events()), run.status, run.note), ([], status, note))

    def test_words_of_the_model_decide_nothing(self):
        run, text, _ = self.play(af.reply(body=af.words(SENTENCES)), hosted=True)
        self.assertEqual((run.status, run.until, text), ('ok', None, SENTENCES))
        first = af.stream(af.delta(calls=[af.call('ask_peers', json.dumps({'query': SENTENCES}))]),
                          af.delta(finish='tool_calls'))
        run, _, _ = self.play(af.reply(body=first), af.reply(body=af.words(SENTENCES)), hosted=True)
        self.assertEqual((run.status, run.until), ('ok', None))

    def test_an_error_inside_the_stream(self):
        chunk = {'id': 'x', 'error': {'code': 429, 'message': 'x'}, 'choices': [
            {'index': 0, 'delta': {'content': ''}, 'finish_reason': 'error'}]}
        run, _, _ = self.play(af.reply(body=af.stream(chunk)), hosted=True)
        self.assertEqual(run.status, 'busy')
        run, text, _ = self.play(af.reply(body=af.stream(af.delta('Half'), chunk)), hosted=True)
        self.assertEqual((run.status, run.until, text), ('failed', None, 'Half'))

    def test_a_refusal_after_text_is_a_failure_and_keeps_a_money_limit(self):
        first = af.reply(body=af.stream(af.delta('Text. '), af.search()))
        for second, limited in ((af.refused(429, 'insufficient_quota'), True), (af.refused(429), False),
                                (af.refused(503), False)):
            with self.subTest(second=second[:20], limited=limited):
                run, text, _ = self.play(first, second, hosted=True, own=True)
                self.assertEqual((run.status, run.until is not None, text), ('failed', limited, 'Text. '))


class EndTests(RunCase):
    def test_a_stream_must_end_properly(self):
        for body, status in ((af.stream(af.delta('A'), done=False), 'failed'),
                             (af.stream(af.delta('A'), af.delta(finish='stop'), done=False), 'ok'),
                             (af.stream(af.delta('A')), 'ok'), (af.stream(af.delta('A'), 'data: {bad'), 'failed'),
                             (af.stream(af.delta(finish='stop')), 'failed'), (b'{"choices": []}', 'failed'),
                             (af.stream(': ' + 'x' * 65536, af.delta('A')), 'failed'),
                             (af.stream({'choices': []}, {'choices': [None]}, af.delta('A', usage={})), 'ok')):
            with self.subTest(body=body[-60:]):
                self.assertEqual(self.play(af.reply(body=body))[0].status, status)

    def test_a_finished_answer_does_not_wait_for_an_open_connection(self):
        """After a finish_reason the end of the stream is awaited for a short time only, also while bytes drip in."""
        body = af.HEAD + af.stream(af.delta('A'), af.delta(finish='stop'), done=False)
        drip = [item for _ in range(200) for item in (b': x', 0.05)]   # Never a whole line.
        with patch.object(api_run, 'END_WAIT', 1.0):
            for rest in ([af.Hold], drip):
                started = time.monotonic()
                run, text, server = self.play([body, *rest], deadline=8.0)
                self.assertEqual((run.status, text), ('ok', 'A'))
                self.assertLess(time.monotonic() - started, 5)
                self.assertTrue(server.closed.wait(3))
        self.assertEqual(api_run.END_WAIT, 5.0)

    def test_a_chunked_answer_cut_short_fails(self):
        body = af.stream(af.delta('A'), done=False)
        head = b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n'
        piece = b'%x\r\n%s\r\n' % (len(body), body)
        self.assertEqual(self.play(head + piece)[0].status, 'failed')
        done = b'data: [DONE]\n\n'
        run, text, _ = self.play(head + piece + b'%x\r\n%s\r\n0\r\n\r\n' % (len(done), done))
        self.assertEqual((run.status, text), ('ok', 'A'))

    def test_an_endless_answer_or_error_body_stops_at_its_size(self):
        line = b'data: ' + json.dumps(af.delta('', usage={'x': 'x' * 50000})).encode() + b'\n\n'
        sent = []

        def play(first):
            return [first] + [line if first is af.HEAD else b'x' * 50000, lambda: sent.append(1)] * 400

        for first, most in ((af.HEAD, 130), (af.reply(500), 60)):
            sent.clear()
            started = time.monotonic()
            run, _, server = self.play(play(first))
            self.assertTrue(server.closed.wait(5))
            self.assertEqual(run.status, 'failed')
            self.assertLess(len(sent), most)
            self.assertLess(time.monotonic() - started, 10)

    def test_a_fault_ends_the_run_at_once_with_no_exception_text(self):
        secret = 'C:/secret-place'
        first = af.reply(body=af.stream(af.search()))
        with patch.object(tools.Tools, 'ask_peers', side_effect=RuntimeError(secret)):
            run, text, server = self.play(first, af.reply(body=af.words()))
        self.assertEqual((run.status, text), ('ok', 'Answer.'))
        self.assertEqual(server.bodies[1]['messages'][-1]['content'], 'The tool failed.')
        nested = b'data: {"choices": ' + b'[' * 60000 + b'\n\n'
        for faults in ([af.reply(body=nested)], None):
            started = time.monotonic()
            with patch.object(api_run.ApiRun, '_body', side_effect=RuntimeError(secret)) if faults is None \
                    else patch.dict({}, {}):
                run, text, _ = self.play(*(faults or [first]), own=True)
            self.assertEqual((run.status, text, run.note), ('failed', '', api_run.LOCAL_SILENT))
            self.assertLess(time.monotonic() - started, 5)

    def test_the_deadline_ends_the_run(self):
        started = time.monotonic()
        run, text, server = self.play([af.HEAD + af.stream(af.delta('A'), done=False), af.Hold], deadline=1.0)
        self.assertEqual((run.status, text), ('failed', 'A'))
        self.assertLess(time.monotonic() - started, 5)
        self.assertTrue(server.closed.wait(3))


class StopTests(RunCase):
    PLAYS = {'nothing': [af.Hold], 'headers': [af.HEAD, af.Hold],
             'text': [af.HEAD + af.stream(af.delta('A'), done=False), af.Hold]}

    def test_stop_ends_a_blocked_read_plain_and_tls(self):
        """The caller's run ends within 1.5 s and the worker closes its socket within 2 s of Stop."""
        for hosted in (False, True):
            for name, play in self.PLAYS.items():
                for asked in (True, False):   # The page's Stop (the stopped callback) and stop() from outside.
                    with self.subTest(hosted=hosted, name=name, asked=asked):
                        server = self.serve(play, hosted=hosted)
                        run, pressed = self.make(server.url, own=True), []

                        def press():
                            while not server.requests:
                                time.sleep(0.02)
                            time.sleep(0.3)   # The worker waits inside its read by now.
                            pressed.append(time.monotonic())
                            None if asked else run.stop()

                        threading.Thread(target=press, daemon=True).start()
                        list(run.events(stopped=lambda: bool(asked and pressed)))
                        self.assertLess(time.monotonic() - pressed[0], 1.5)
                        self.assertEqual((run.status, run.until, run.note), ('stopped', None, None))
                        self.assertTrue(server.closed.wait(max(0.1, pressed[0] + 2.2 - time.monotonic())))

    def test_a_stop_between_connect_and_send_sends_no_request(self):
        server = self.serve(af.reply(body=af.words()))
        run, real = self.make(server.url), api_run.ApiRun._connect

        def connect(found):
            connection = real(found)
            found.stop()
            return connection

        with patch.object(api_run.ApiRun, '_connect', connect):
            self.assertEqual((list(run.events()), run.status), ([], 'stopped'))
        self.assertTrue(server.closed.wait(3))
        self.assertEqual((server.connections, server.requests), (1, []))

    def test_a_run_stopped_before_it_starts_opens_nothing(self):
        server = self.serve(af.reply(body=af.words()))
        run = self.make(server.url)
        run.stop()
        self.assertEqual((list(run.events()), run.status, server.connections), ([], 'stopped', 0))

    def test_a_caller_that_leaves_stops_the_worker_and_sets_no_limit(self):
        server = self.serve([af.HEAD + af.stream(af.delta('A'), done=False), af.Hold])
        run = self.make(server.url)
        chunks = run.events()
        self.assertEqual(next(chunks), 'A')
        chunks.close()   # The 64 KiB cut of chat.py and server.py closes the run like this.
        self.assertTrue(server.closed.wait(2.2))
        self.assertEqual((run.halted, run.until), (True, None))

    def test_a_limit_that_arrives_with_a_stop_is_not_taken_over(self):
        run, ended = self.make('http://127.0.0.1:9/v1'), threading.Event()

        def work():
            run.queue.put(api_run.Outcome('limited', 7, 'x'))
            ended.set()

        run._work = work   # The Stop is seen only after the limit left the queue.
        self.assertEqual(list(run.events(stopped=lambda: ended.is_set() and run.queue.empty())), [])
        self.assertEqual((run.status, run.until, run.note), ('stopped', None, None))

    def test_no_worker_starts_a_tool_after_a_stop(self):
        run = self.make(self.serve().url)
        run.end = time.monotonic() + 9
        run.stop()
        with patch.object(tools.Tools, 'call') as called, self.assertRaises(api_run._Halted):
            run._answer([], '', [{'id': 'a', 'function': {'name': 'ask_peers', 'arguments': '{"query": "x"}'}}])
        self.assertFalse(called.called)


class FaceTests(unittest.TestCase):
    def test_the_run_has_the_face_chat_and_server_use(self):
        node = af.light_node(self)
        run = api_run.ApiRun(node, api_wire.provider(af.entry('http://127.0.0.1:9/v1')), 'x')
        other = assistant.Run(['claude'], ['m'], Path('run'), 'x')
        self.assertEqual((run.status, run.until, run.on_asked, run.deadline),
                         (other.status, other.until, other.on_asked, other.deadline))


if __name__ == '__main__':
    unittest.main()
