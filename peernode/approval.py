"""Browser step approvals for the owner's own run (section 21 items 3-7): the broker in the chat server, its two
routes, and the client the peer-node `approve` prompt tool calls.

Flow: Claude Code asks the approve tool (`mcp --approve`, started only for the own run with the browser on) about a
call that needs approval; the tool posts {tool_name, input, tool_use_id} to POST /api/approval on the chat port. The
broker answers a non-browser tool at once with deny, allows one waiting approval per run, matches the request to the
complete assistant event's tool_use it read from this run's stdout (same id, name and input as parsed JSON, at most
5 s wait), shows one card per tool_use id ever (the stream's copy of the input, a 128-bit nonce on the open stream
only) and waits up to 10 minutes for POST /api/approve {id, nonce, yes} from the page. Allow is {"behavior":"allow"}
only (never updatedInput); 10 minutes with no answer stop the run (the browser switch stays on). The backstop: a
browser tool_result that is not an error with no card yes, or an init in bypassPermissions mode, stops the run (and
the first switches the browser off).
"""
import hmac
from http.client import HTTPConnection, HTTPException
import json
import secrets
import threading
import time

from . import steps

APPROVAL_PATH, APPROVE_PATH = '/api/approval', '/api/approve'
MAX_BODY = 64 * 1024
MATCH_WAIT, OWNER_WAIT, MAX_REFUSALS = 5.0, 600.0, 3
CLIENT_TIMEOUT = OWNER_WAIT + MATCH_WAIT + 55
ALLOW = {'behavior': 'allow'}
NOT_BROWSER = 'This needs approval in a terminal session; the chat page approves browser steps only.'
ONE_AT_A_TIME = 'One step at a time; ask again after the owner answers.'
NO_MATCH = 'The node did not see this exact step in the run, so the owner was not asked.'
SEEN = 'This step was already shown to the owner once; the owner is not asked again.'
REFUSED = 'The owner refused this step. Do not try it again or another way; say what you wanted to do and stop.'
NO_ANSWER = 'The owner did not answer; the step did not run.'
NOT_ANSWERED = 'You did not answer a browser step for 10 minutes, so the run was stopped.'
NO_RUN = 'No chat page run is waiting for approvals; the step did not run.'
UNAPPROVED = 'A browser step ran without your approval (one of your hooks or settings approved it).'
UNCHECKED = 'The run sent a line that could not be checked, so it was stopped and browser control was switched off.'
BYPASS = ('Claude Code started in bypass permissions mode, so browser steps could not wait for you; the run was '
          'stopped before its first turn.')
TOO_MANY = 'You refused 3 browser steps, so the run was stopped.'
ENDED = 'This step was already answered or has ended.'


def deny(message):
    return {'behavior': 'deny', 'message': message}


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True)


def _content(event):
    message = event.get('message')
    content = message.get('content') if isinstance(message, dict) else None
    return [item for item in content if isinstance(item, dict)] if isinstance(content, list) else []


class Broker:
    """One own run's approvals; folder is the data folder (the backstop turns the switch off there)."""

    def __init__(self, folder, emit, ports, stop=lambda: None, switch_off=None, clock=time.monotonic):
        self.folder, self.emit, self.ports, self.stop, self.clock = folder, emit, frozenset(ports), stop, clock
        self.switch_off = switch_off
        self.lock = threading.Condition()
        self.uses, self.browser_ids, self.approved, self.carded = {}, set(), set(), set()
        self.pending, self.refusals, self.closed, self.reason, self.last_seen = None, 0, False, None, {}
        self.waited_before, self.wait_start = 0.0, None   # Seconds cards waited for the owner (the run's deadline).

    def halt(self, reason):
        """The first reason ends the run: told on the page, any waiting card ends unanswered."""
        with self.lock:
            if self.reason is not None:
                return
            self.reason, self.closed = reason, True
            self.lock.notify_all()
        self.emit({'t': 'note', 'd': reason})

    def observe(self, event):
        """Every event of the run's stdout, in order; False stops the run."""
        kind = event.get('type')
        if kind == 'system' and event.get('subtype') == 'init' and event.get('permissionMode') == 'bypassPermissions':
            self.halt(BYPASS)
            return False
        if kind == 'assistant':   # The complete event, never the partial deltas; subagent events count too.
            with self.lock:
                for item in _content(event):
                    if item.get('type') == 'tool_use' and isinstance(item.get('id'), str):
                        self.uses.setdefault(item['id'], (item.get('name'), item.get('input')))
                        if steps.is_browser(item.get('name')):
                            self.browser_ids.add(item['id'])
                self.lock.notify_all()
        elif kind == 'user':
            for item in _content(event):
                ident = item.get('tool_use_id')
                if item.get('type') == 'tool_result' and ident in self.browser_ids and item.get('is_error') is not True \
                        and ident not in self.approved:
                    if self.switch_off is not None:
                        self.switch_off(self.folder)
                    self.halt(UNAPPROVED)
                    return False
        return self.reason is None

    def overlong(self):
        """A stdout line the backstop cannot read (too long, or not JSON): it cannot see the step, so the run stops
        and the browser switch goes off."""
        if self.switch_off is not None:
            self.switch_off(self.folder)
        self.halt(UNCHECKED)

    def waited(self):
        """Seconds a card has waited for the owner in this run, the one waiting now included."""
        with self.lock:
            return self.waited_before + (self.clock() - self.wait_start if self.wait_start is not None else 0.0)

    def close(self):
        with self.lock:
            self.closed = True
            self.lock.notify_all()

    def _wait(self, ready, seconds):
        end = self.clock() + seconds
        while not ready() and not self.closed:
            left = end - self.clock()
            if left <= 0:
                break
            self.lock.wait(min(left, 1.0))
        return ready()

    def request(self, body):
        """The decision for one approve-tool request (a dict to return as the tool's text)."""
        name, given, ident = body.get('tool_name'), body.get('input'), body.get('tool_use_id')
        if not steps.is_browser(name):
            return deny(NOT_BROWSER)
        if not isinstance(ident, str) or not 0 < len(ident) <= 200 or not isinstance(given, dict):
            return deny(NO_MATCH)
        with self.lock:
            if self.closed:
                return deny(NO_ANSWER)
            if self.pending is not None:   # Before any wait: at most one approval waits per run.
                return deny(ONE_AT_A_TIME)
            self.pending = card = {'id': ident, 'nonce': None, 'answer': None}
        try:
            return self._decide(card, name, given, ident)
        finally:
            with self.lock:
                card['nonce'] = None   # The nonce never outlives its card.
                self.pending = None
                self.lock.notify_all()

    def _decide(self, card, name, given, ident):
        with self.lock:
            if not self._wait(lambda: ident in self.uses, MATCH_WAIT):
                return deny(NO_ANSWER if self.closed else NO_MATCH)
            seen_name, seen_input = self.uses[ident]
            if seen_name != name or canonical(seen_input) != canonical(given):
                return deny(NO_MATCH)
            if ident in self.carded:
                return deny(SEEN)
            self.carded.add(ident)
            refusal, shown = steps.check(name, seen_input, self.ports, dict(self.last_seen))
            if refusal:
                return deny(refusal)
            card['nonce'] = secrets.token_hex(16)
            self.wait_start = self.clock()
            item = {'t': 'approve', 'id': ident, 'nonce': card['nonce'], 'tool': name, 'input': seen_input,
                    'card': shown}
        try:
            if not self.emit(item):   # The page is gone: nobody can answer.
                return deny(NO_ANSWER)
            with self.lock:
                self._wait(lambda: card['answer'] is not None, OWNER_WAIT)
        finally:
            with self.lock:
                self.waited_before += self.clock() - self.wait_start
                self.wait_start = None
        with self.lock:
            answer = card['answer']
            timed_out = answer is None and not self.closed   # Closed means the run ended or stopped already.
            card['nonce'] = None   # Decided: a late click is refused, never told it answered.
            if answer == 'yes':
                self.approved.add(ident)
                self._remember(name, seen_input)
            elif answer == 'no':
                self.refusals += 1
        self.emit({'t': 'approve-end', 'id': ident, 'outcome': {'yes': 'approved', 'no': 'refused'}.get(
            answer, 'unanswered')})
        if answer == 'yes':
            return dict(ALLOW)
        if answer == 'no':
            if self.refusals >= MAX_REFUSALS:
                self.halt(TOO_MANY)
                self.stop()
            return deny(REFUSED)
        if timed_out:   # Otherwise a run asks again and again, each card adding 10 minutes to its deadline.
            self.halt(NOT_ANSWERED)
            self.stop()
        return deny(NO_ANSWER)

    def _remember(self, name, given):
        """The host an approved navigate named, shown later as "last seen at" for that tab (it may have changed)."""
        tab, url = given.get('tabId'), given.get('url')
        if name == steps.PREFIX + 'navigate' and isinstance(tab, (int, float)) and isinstance(url, str):
            refusal, lines = steps._url_card('Open', url, self.ports)
            if not refusal and lines and len(lines) > 1:
                self.last_seen[tab] = lines[0][1]

    def answer(self, ident, nonce, yes):
        """The page's answer; True when it decided the waiting card (single use, first answer wins)."""
        with self.lock:
            card = self.pending
            if card is None or card['nonce'] is None or card['answer'] is not None or card['id'] != ident or \
                    not isinstance(nonce, str) or not hmac.compare_digest(nonce.encode('ascii', 'replace'),
                                                                         card['nonce'].encode('ascii')):
                return False
            card['answer'] = 'yes' if yes is True else 'no'
            self.lock.notify_all()
            return True


def _json_body(handler, raw, refused):
    if handler.headers.get('Content-Type', '').split(';')[0].strip().lower() != 'application/json':
        handler.json(400, {'error': 'JSON only.'})
        return None
    if refused is not None:
        handler.json(refused, {'error': 'At most 64 KiB.'})
        return None
    try:
        body = json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, ValueError, RecursionError):
        handler.json(400, {'error': 'Not JSON.'})
        return None
    if not isinstance(body, dict):
        handler.json(400, {'error': 'Not a JSON object.'})
        return None
    return body


def route_approval(handler, raw, refused):
    """POST /api/approval from the approve tool: exact Host, no Origin (a page never sends this), JSON, 64 KiB."""
    if handler.headers.get('Host') not in handler.server.hosts:
        return handler.answer(421, b'Misdirected request')
    if handler.headers.get('Origin') is not None:
        return handler.answer(403, b'Forbidden')
    body = _json_body(handler, raw, refused)
    if body is None:
        return None
    broker = handler.server.broker
    decision = broker.request(body) if broker is not None else deny(NO_RUN)
    try:
        handler.json(200, decision)
    except OSError:   # The run ended (its approve tool went) while the owner was asked: nothing to tell.
        handler.close_connection = True


def route_approve(handler, body):
    """POST /api/approve from the page (page key, Origin and Host already checked): {id, nonce, yes}."""
    ident, nonce, yes = body.get('id'), body.get('nonce'), body.get('yes')
    if set(body) != {'id', 'nonce', 'yes'} or not isinstance(ident, str) or not isinstance(yes, bool):
        return handler.json(400, {'error': 'id, nonce and yes are required.'})
    broker = handler.server.broker
    if broker is None or not broker.answer(ident, nonce, yes):
        return handler.json(409, {'error': ENDED})
    handler.json(200, {'answered': ident})


def ask(port_text, arguments):
    """The approve tool's decision: a non-browser tool is refused at once; else the chat page decides. Any error of
    its own is a deny."""
    if not isinstance(arguments, dict) or not steps.is_browser(arguments.get('tool_name')):
        return deny(NOT_BROWSER)
    try:
        port = int(port_text or '')
        if not 0 < port < 65536:
            raise ValueError(port_text)
        body = json.dumps({key: arguments.get(key) for key in ('tool_name', 'input', 'tool_use_id')},
                          ensure_ascii=True).encode('ascii')
        if len(body) > MAX_BODY:
            return deny('The step\'s input is over 64 KiB; the owner was not asked.')
        connection = HTTPConnection('127.0.0.1', port, timeout=CLIENT_TIMEOUT)
        try:
            connection.request('POST', APPROVAL_PATH, body=body, headers={
                'Host': '127.0.0.1:%d' % port, 'Content-Type': 'application/json'})
            response = connection.getresponse()
            data = response.read(MAX_BODY + 1)
        finally:
            connection.close()
        if response.status == 503:   # The route is busy: another approval of this run is waiting.
            return deny(ONE_AT_A_TIME)
        decision = json.loads(data.decode('utf-8')) if response.status == 200 and len(data) <= MAX_BODY else None
    except (OSError, ValueError, HTTPException, UnicodeDecodeError, RecursionError):
        return deny(NO_RUN)
    if decision == ALLOW:
        return dict(ALLOW)
    if isinstance(decision, dict) and decision.get('behavior') == 'deny' and isinstance(decision.get('message'), str):
        return deny(decision['message'])
    return deny(NO_RUN)
