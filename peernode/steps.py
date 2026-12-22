"""The pinned table of browser steps the chat page can show on an approval card (section 21 item 5).

check(tool_name, tool_input, ports, last_seen) returns (refusal, None) or (None, card). A card is the step in plain
words, built only from the tool input (which the model writes, R81); the page shows the exact input under it. Every
Claude in Chrome tool of Claude Code 2.1.281 is in the table, read-only ones included; a tool outside it, a batch, a
URL to one of this node's own ports on a loopback host, a URL Chrome's WHATWG parser could read differently from
urllib (a backslash, tab, CR or LF; a host part that is empty, holds a user part, a percent sign, a space or a non-ASCII
character), an input over 64 KiB, an acting field over 4,000 characters and text with hidden characters are refused, never shown.
"""
import ipaddress
import json
import re
import unicodedata
from urllib.parse import unquote, urlsplit

from .screen import collapse, hidden_character

PREFIX = 'mcp__claude-in-chrome__'
MAX_INPUT = 64 * 1024
MAX_ACTING = 4000
DEFAULT_PORTS = frozenset({8787, 8788})   # status --web and chat when started without --port.
UNKNOWN = 'Not a step the node can show; the owner was not asked.'
DENIED = {
    'browser_batch': 'One approval per step: send each browser step on its own.',
    'gif_creator': 'Recordings are not a step the node can show; the owner was not asked.',
    'shortcuts_execute': 'Shortcuts run steps the card cannot show; the owner was not asked.',
    'switch_browser': 'The browser is not switched from the chat page; the owner was not asked.',
    'select_browser': 'The browser is not switched from the chat page; the owner was not asked.',
}
ACTING = {'navigate': ('url',), 'tabs_create_mcp': ('url',), 'computer': ('text',), 'form_input': ('value',),
          'javascript_tool': ('text',), 'file_upload': ('paths',), 'upload_image': ('imageId', 'filename'),
          'find': ('query',)}
READS = {'get_page_text': 'the page text', 'read_page': 'the page structure', 'find': 'elements matching',
         'read_console_messages': 'the console messages', 'read_network_requests': 'the network requests',
         'tabs_context_mcp': 'the list of tabs in its group', 'list_connected_browsers': 'the connected browsers',
         'shortcuts_list': 'the list of shortcuts'}
OWN_PORT = 'This step reaches this node\'s own page on this computer; the node never approves that.'
BAD_URL = ('Not an address the node can show; give an international name in its xn-- form. The owner was not '
           'asked.')
DEFAULT_PORT = {'http': 80, 'ws': 80, 'https': 443, 'wss': 443}
SPLIT_MARKS = ('\\', '\t', '\r', '\n')   # Chrome reads a backslash as / and drops tab, CR, LF.
NOT_SECURE = 'Not a secure connection'


def is_browser(name):
    return isinstance(name, str) and name.startswith(PREFIX) and len(name) > len(PREFIX)


def _strings(value):
    """Every string in the input, keys included."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(key)
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _ipv4_number(host):
    """The address a browser reads from a numeric host (127.1, 0x7f000001, 2130706433, 0177.0.0.1), else None."""
    parts = host.split('.')
    if not 1 <= len(parts) <= 4:
        return None
    numbers = []
    for part in parts:
        if not re.fullmatch(r'0[xX][0-9a-fA-F]*|[0-9]+', part):   # int() also reads 1_0, +8, -1 and 0o127.
            return None
        try:
            if part[:2].lower() == '0x':
                numbers.append(int(part[2:] or '0', 16))
            elif len(part) > 1 and part.startswith('0'):
                numbers.append(int(part, 8))
            else:
                numbers.append(int(part, 10))
        except ValueError:
            return None
    if any(number > 255 for number in numbers[:-1]) or numbers[-1] >= 256 ** (5 - len(numbers)):
        return None
    value = numbers[-1]
    for index, number in enumerate(numbers[:-1]):
        value += number << (8 * (3 - index))
    return value


def loopback(host):
    """True for a host that reaches this computer: localhost, *.localhost, 127/8, 0/8, ::1, ::, mapped forms."""
    host = unicodedata.normalize('NFKC', unquote(host or '')).lower().rstrip('.')
    if host == 'localhost' or host.endswith('.localhost'):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        number = _ipv4_number(host) if host else None
        return number is not None and number >> 24 in (0, 127)
    if address.version == 6:
        address = address.ipv4_mapped or address
        if address.version == 6:
            return address.is_loopback or address.is_unspecified
    return address.is_loopback or address.is_unspecified


def _display_host(host):
    """The host as Chrome's WHATWG parser reads it: percent-decoded, a numeric IPv4 form as dotted, an IPv6 literal
    compressed in brackets, a name in punycode."""
    name = unicodedata.normalize('NFKC', unquote(host)).lower()
    if ':' in name:   # urlsplit gives an IPv6 literal without its brackets.
        try:
            address = ipaddress.IPv6Address(name)
        except ValueError:
            return json.dumps(host)[1:-1]
        mapped = address.ipv4_mapped   # Python 3.13+ writes these dotted; WHATWG writes two hex groups.
        return '[%s]' % ('::ffff:%x:%x' % (int(mapped) >> 16, int(mapped) & 0xffff) if mapped else address.compressed)
    number = _ipv4_number(name[:-1] if name.endswith('.') and len(name) > 1 else name)
    if number is not None:
        return str(ipaddress.IPv4Address(number))
    try:
        return name.encode('idna').decode('ascii')
    except UnicodeError:
        return json.dumps(host)[1:-1]


def _url_card(verb, url, ports):
    """(refusal, lines) for an address: host apart from the path, in punycode; an own-port loopback URL refused, and so
    is a URL the two parsers could read differently (denied before parsing). The address is first completed the way
    the extension completes it: https:// is added unless it starts with http:// or https://."""
    if url in ('back', 'forward'):
        return None, [['Go', url]]
    if any(mark in url for mark in SPLIT_MARKS):
        return BAD_URL, None
    target = url if re.match(r'https?://', url, re.I) else 'https://' + url
    authority = re.split(r'[/?#]', target.split('://', 1)[1], maxsplit=1)[0]
    if not authority or '@' in authority or '%' in authority or not authority.isascii() \
            or any(char <= ' ' or char == '\x7f' for char in authority):
        return BAD_URL, None
    try:
        parts = urlsplit(target)
        host, port = parts.hostname, parts.port
    except ValueError:
        return BAD_URL, None
    if not host:
        return BAD_URL, None
    port = port if port is not None else DEFAULT_PORT.get(parts.scheme.lower())
    if loopback(host) and port in ports:
        return OWN_PORT, None
    path = (parts.path or '/') + ('?' + parts.query if parts.query else '') + ('#' + parts.fragment if parts.fragment
                                                                                else '')
    shown = _display_host(host) + (':%d' % parts.port if parts.port is not None else '')
    lines = [[verb, shown], ['Path', path]]
    return None, lines + ([] if parts.scheme.lower() == 'https' else [['Security', NOT_SECURE]])


def _tab(tool_input, last_seen):
    tab = tool_input.get('tabId')
    if not isinstance(tab, (int, float)) or isinstance(tab, bool):
        return ''
    seen = last_seen.get(tab)
    return 'tab %s, last seen at %s, may have changed' % (tab, seen) if seen else 'tab %s' % tab


def _words(short, tool_input, ports, last_seen):
    """(refusal, title, lines, warning)."""
    if short in ('navigate', 'tabs_create_mcp'):
        url = tool_input.get('url')
        if url is None and short == 'tabs_create_mcp':
            return None, 'Open a new empty tab', [], ''
        if not isinstance(url, str):
            return BAD_URL, '', [], ''
        refusal, lines = _url_card('Open', url, ports)
        title = 'Open ' + (lines[0][1] + ' ' + lines[1][1] if lines and len(lines) > 1 else url) if lines else ''
        return refusal, title, lines or [], ''
    if short == 'computer':
        action = str(tool_input.get('action', ''))
        where = tool_input.get('coordinate') if tool_input.get('coordinate') is not None else tool_input.get('ref')
        title = action.replace('_', ' ').capitalize() + (' at %s' % json.dumps(where) if where is not None else '')
        lines = [[label, tool_input[key]] for key, label in (('text', 'Text or keys'), ('modifiers', 'Modifiers'),
                                                              ('action_summary', 'Said by the assistant'))
                 if isinstance(tool_input.get(key), str)]
        return None, title, lines, ''
    if short == 'form_input':
        return None, 'Set field %s to %s' % (tool_input.get('ref'), json.dumps(tool_input.get('value'))), [
            ['Value', json.dumps(tool_input.get('value'))]], ''
    if short == 'javascript_tool':
        return None, 'Run code in the page', [['Script', str(tool_input.get('text', ''))]], \
            'Runs code in the page with your sign-ins.'
    if short == 'file_upload':
        paths = tool_input.get('paths') if isinstance(tool_input.get('paths'), list) else []
        return None, 'Upload files', [['File', str(path), True] for path in paths], 'Leaves this computer.'
    if short == 'upload_image':
        return None, 'Upload a screenshot', [['Image', str(tool_input.get(key)), True] for key in ('imageId', 'filename')
                                             if key in tool_input], 'Leaves this computer.'
    if short in READS:
        what = READS[short] + (' "%s"' % tool_input.get('query') if short == 'find' else '')
        extra = ' and opens a new tab group if none exists' if short == 'tabs_context_mcp' and tool_input.get(
            'createIfEmpty') else ''
        return None, 'Read %s (does not change the page)%s' % (what, extra), [], ''
    if short == 'resize_window':
        return None, 'Resize the window to %s x %s' % (tool_input.get('width'), tool_input.get('height')), [], ''
    if short == 'tabs_close_mcp':
        return None, 'Close tab %s' % tool_input.get('tabId'), [], ''
    return UNKNOWN, '', [], ''


def check(tool_name, tool_input, ports, last_seen=None):
    """(refusal, None) or (None, {'title', 'lines', 'warn', 'tab'}) for one browser call."""
    if not is_browser(tool_name) or not isinstance(tool_input, dict):
        return UNKNOWN, None
    short = tool_name[len(PREFIX):]
    if short in DENIED:
        return DENIED[short], None
    if len(json.dumps(tool_input, ensure_ascii=False).encode('utf-8')) > MAX_INPUT:
        return 'The step\'s input is over 64 KiB; the owner was not asked.', None
    for text in _strings(tool_input):
        if hidden_character(collapse(text)):
            return 'The step holds hidden characters, so the card cannot show it: %s' % json.dumps(text)[:300], None
    for key in ACTING.get(short, ()):
        value = tool_input.get(key)
        for item in (value if isinstance(value, list) else [value]):
            if isinstance(item, str) and len(item) > MAX_ACTING:
                return 'The step\'s %s is over 4,000 characters; the owner was not asked.' % key, None
    refusal, title, lines, warn = _words(short, tool_input, ports, last_seen or {})
    if refusal:
        return refusal, None
    tab = '' if short in ('tabs_create_mcp', 'tabs_close_mcp') else _tab(tool_input, last_seen or {})
    return None, {'title': title, 'lines': [[str(part) if index < 2 else part for index, part in enumerate(line)]
                                            for line in lines], 'warn': warn, 'tab': tab}
