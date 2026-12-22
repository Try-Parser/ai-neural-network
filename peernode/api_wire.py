"""The wire of an OpenAI-compatible Chat Completions server (section 22): address and key checks, the event-stream
reader, the tool call collector and the table of refusals. Nothing here opens a connection.

An address is https, or http only to this computer itself. It is refused on its raw text before anything parses it.
The key lives in its own owner-only file together with the origin it was typed for and is handed out for that origin
only. A refusal is read from the HTTP status, its headers and a top-level `error` object, never from answer text.
"""
from collections import namedtuple
import ipaddress
import json
import os
from pathlib import Path
import re

from . import identity
from .crypto import PeerError

KEY_FILE = 'api.key.PRIVATE'
EFFORTS = ('none', 'low', 'medium', 'high')
MAX_URL, MAX_LINE = 300, 64 * 1024
MAX_CALLS, MAX_ARGUMENTS, MAX_KEPT, MAX_ID = 8, 8 * 1024, 16 * 1024, 256
NO_TIME, MAX_AHEAD = 3600, 8 * 86400
MONEY_CODES = frozenset({'credit_balance_exhausted', 'organization_spend_limit_exceeded',
                         'project_spend_limit_exceeded', 'api_key_spend_limit_exceeded',
                         'organization_usage_limit_exceeded', 'insufficient_quota'})
THROTTLE_CODES = frozenset({'rate_limit_exceeded', 'slow_down'})
DONE = object()   # The `data: [DONE]` line.
BAD_URL = ('The URL is https://host/path, or http:// only for 127.0.0.1, [::1] or localhost; no user, query, '
           'fragment, backslash or space, at most %d characters.' % MAX_URL)
BAD_KEY = 'The key is 8 to 512 printable ASCII characters with no space.'
_REFUSED_IN_URL = re.compile(r'[^!-~]|[?#\\@]')
_URL = re.compile(r'(https?)://(\[[0-9a-f:.]+\]|[a-z0-9_-]+(?:\.[a-z0-9_-]+)*)(?::([0-9]{1,5}))?(/.*)?', re.I)
_MODEL = re.compile(r'[A-Za-z0-9._:/@+-]{1,128}')
_KEY = re.compile(r'[!-~]{8,512}')
Address = namedtuple('Address', 'scheme host port path')   # host without brackets; path without a last slash.


class Malformed(Exception):
    """The stream does not follow the documented shape or passes a limit."""


class Refused(Exception):
    """The server did not answer: a run status of the table, the end of a limit and the HTTP status (or None)."""

    def __init__(self, status, until=None, http=None):
        super().__init__(status)
        self.status, self.until, self.http = status, until, http


def parse_url(text):
    """The Address of a base URL, or PeerError. One trailing `/` is removed and localhost becomes 127.0.0.1."""
    if not isinstance(text, str) or len(text) > MAX_URL or _REFUSED_IN_URL.search(text):
        raise PeerError(BAD_URL)
    found = _URL.fullmatch(text)
    if found is None:
        raise PeerError(BAD_URL)
    scheme, host, path = found[1].lower(), found[2].lower().strip('[]'), found[4] or ''
    path = path[:-1] if path.endswith('/') else path
    port = int(found[3]) if found[3] else {'http': 80, 'https': 443}[scheme]
    host = '127.0.0.1' if host == 'localhost' else host
    if found[2].startswith('[') or re.fullmatch(r'[0-9]+|0x[0-9a-f]*', host.rpartition('.')[2]):
        try:   # A numeric host is a plain address or nothing: no short, octal or hexadecimal spelling of one.
            host = str(ipaddress.ip_address(host))
        except ValueError:
            raise PeerError(BAD_URL) from None
    if path.endswith('/') or not 1 <= port <= 65535 or (scheme == 'http' and host not in ('127.0.0.1', '::1')):
        raise PeerError(BAD_URL)
    return Address(scheme, host, port, path)


def shown_host(address):
    return '[%s]' % address.host if ':' in address.host else address.host


def origin(address):
    """scheme, host and port, the port always written."""
    return '%s://%s:%d' % (address.scheme, shown_host(address), address.port)


def loopback(address):
    """The server listens on this computer: any spelling of a loopback address or name, also over https."""
    if address.host.endswith('.localhost') or address.host == 'localhost.localdomain':
        return True
    try:
        host = ipaddress.ip_address(address.host)
    except ValueError:
        return False
    host = getattr(host, 'ipv4_mapped', None) or host
    return host.is_loopback or host.is_unspecified


def provider(entry):
    """{'address', 'model', 'effort'} of a stored `api` assistant entry, or None when it fails its check."""
    if not isinstance(entry, dict) or entry.get('kind') != 'api':
        return None
    model, effort = entry.get('model'), entry.get('effort')
    try:
        address = parse_url(entry.get('url'))
    except PeerError:
        return None
    if not isinstance(model, str) or not _MODEL.fullmatch(model) or (effort is not None and effort not in EFFORTS):
        return None
    return {'address': address, 'model': model, 'effort': effort}


def check_key(key):
    """Checked before any use: http.client would put a refused header value into its exception text."""
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        raise PeerError(BAD_KEY)
    return key


def write_key(folder, address, key, sid):
    """Store the key for this address's origin, owner-only from the first byte; `sid` is what
    identity.prepare_folder returned. Another account able to read the folder deletes the key and refuses."""
    check_key(key)
    path = Path(folder) / KEY_FILE
    temporary = path.with_name(path.name + '.new')
    temporary.unlink(missing_ok=True)   # A left-over file would keep its own permissions.
    try:
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'w', encoding='ascii', newline='\n') as out:
            json.dump({'origin': origin(address), 'key': key}, out)
        identity.confirm_private(folder, temporary, sid)   # Before the move: no key is in place unproven.
        os.replace(temporary, path)
    finally:   # On Windows the move fails while another program has the old file open.
        temporary.unlink(missing_ok=True)


def read_key(folder, address):
    """The stored key when it was typed for exactly this origin, else None."""
    try:
        stored = json.loads((Path(folder) / KEY_FILE).read_text(encoding='ascii'))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(stored, dict) or stored.get('origin') != origin(address):
        return None
    key = stored.get('key')
    return key if isinstance(key, str) and _KEY.fullmatch(key) else None


def delete_key(folder):
    for name in (KEY_FILE + '.new', KEY_FILE):   # A write that was cut short may have left the first.
        (Path(folder) / name).unlink(missing_ok=True)


def chunks(readline):
    """The JSON objects of a stream's `data:` lines, then DONE when the server wrote it; every other line is
    skipped. A line over 64 KiB or data that is not a JSON object is Malformed."""
    while True:
        line = readline(MAX_LINE + 1)
        if not line:
            return
        if len(line) > MAX_LINE:
            raise Malformed('line')
        if not line.startswith(b'data:'):
            continue
        data = line[5:].strip()
        if data == b'[DONE]':
            yield DONE
            return
        if not data:
            continue
        try:
            item = json.loads(data.decode('utf-8'))
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise Malformed('data') from None
        if not isinstance(item, dict):
            raise Malformed('data')
        yield item


class Calls:
    """The tool calls of one turn, joined from their streamed pieces (section 22.4)."""

    def __init__(self):
        self.calls, self.by_index = [], {}

    def add(self, piece):
        """One item of delta.tool_calls. It belongs to the newest call at its index (with no index: to the last
        call), unless it brings another id, which starts a new call that then owns that index."""
        if not isinstance(piece, dict):
            raise Malformed('call')
        index, given, function = piece.get('index'), piece.get('id'), piece.get('function')
        if index is not None and (not isinstance(index, int) or isinstance(index, bool) or index < 0):
            raise Malformed('index')
        if (given is not None and not isinstance(given, str)) or len(given or '') > MAX_ID:
            raise Malformed('id')
        if function is not None and not isinstance(function, dict):
            raise Malformed('function')
        arguments = (function or {}).get('arguments')
        if arguments is not None and not isinstance(arguments, str):
            raise Malformed('arguments')
        call = self.by_index.get(index) if index is not None else (self.calls[-1] if self.calls else None)
        if given and any(other['id'] == given for other in self.calls if other is not call):
            raise Malformed('id')
        if call is None or (given and call['id'] and given != call['id']):
            call = self._start(piece, index)
        call['id'] = call['id'] or given or ''
        call['size'] += len((arguments or '').encode('utf-8', 'replace'))
        if call['size'] > MAX_ARGUMENTS:
            raise Malformed('arguments')
        call['parts'].append(arguments or '')

    def _start(self, piece, index):
        if len(self.calls) >= MAX_CALLS:
            raise Malformed('calls')
        kept = {name: value for name, value in piece.items() if name != 'index'}
        kept['function'] = {name: value for name, value in (piece.get('function') or {}).items() if name != 'arguments'}
        if len(json.dumps(kept)) > MAX_KEPT:
            raise Malformed('kept')
        call = {'id': '', 'kept': kept, 'parts': [], 'size': 0}
        self.calls.append(call)
        if index is not None:
            self.by_index[index] = call
        return call

    def finish(self, used, numbers):
        """The calls as they go back to the server: the first piece whole (unknown members included) with the joined
        arguments. One without an id gets call_<n>; `used` holds every id of the run, `numbers` counts over it."""
        used.update(call['id'] for call in self.calls)
        for call in self.calls:
            while not call['id']:
                name = 'call_%d' % next(numbers)
                if name not in used:
                    used.add(name)
                    call['id'] = name
        return [{**{'type': 'function'}, **call['kept'], 'id': call['id'],
                 'function': {**call['kept']['function'], 'arguments': ''.join(call['parts']) or '{}'}}
                for call in self.calls]


def retry_after(text):
    """Whole seconds of a Retry-After header; anything else (an HTTP date) is absent."""
    return int(text) if isinstance(text, str) and re.fullmatch(r'[0-9]{1,18}', text) else None


def error_fields(body):
    """(code, type) of the top-level `error` object of an error body or a stream item; absent ones are None."""
    if isinstance(body, bytes):
        try:
            body = json.loads(body.decode('utf-8'))
        except (UnicodeDecodeError, ValueError, RecursionError):
            return None, None
    found = body.get('error') if isinstance(body, dict) else None
    return (found.get('code'), found.get('type')) if isinstance(found, dict) else (None, None)


def refusal(now, http, code=None, kind=None, after=None):
    """The table of section 22.6 before any text went out. `http` is the status, or None for an error inside a
    stream, whose number is read as the status and whose word as the code."""
    if http is None and isinstance(code, int) and not isinstance(code, bool):
        http = code if 100 <= code <= 599 else None
    money = 'insufficient_quota' == kind or (isinstance(code, str) and code in MONEY_CODES)
    if http == 402 or (http in (None, 429) and money):
        return Refused('limited', int(now) + min(NO_TIME if after is None else after, MAX_AHEAD), http)
    if http == 429 and after is not None and after > 60:
        return Refused('limited', int(now) + min(after, MAX_AHEAD), http)
    if http in (429, 503, 529) or (http is None and isinstance(code, str) and code in THROTTLE_CODES):
        return Refused('busy', None, http)
    return Refused('failed', None, http)
