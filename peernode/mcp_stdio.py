"""stdio MCP framing: newline-delimited JSON-RPC 2.0 over binary stdin/stdout, UTF-8 (no MCP SDK).

tools.py supplies handle(message) and log(event, **counts); this module only reads lines, parses, bounds and writes
replies. Protocol subset: initialize, ping, tools/list, tools/call; batches are refused.
"""
import json

MAX_LINE = 65536
MAX_ID = 200
MAX_INT_ID = 2 ** 53   # Beyond this a JavaScript client cannot hold the id exactly.
PROTOCOL_VERSIONS = frozenset(('2024-11-05', '2025-06-18', '2025-11-25'))
LATEST = '2025-11-25'


class RequestError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def valid_id(value):
    """Echo only a string of at most 200 characters or a true integer a JSON number holds exactly."""
    return (isinstance(value, str) and len(value) <= MAX_ID
            or isinstance(value, int) and not isinstance(value, bool) and abs(value) <= MAX_INT_ID)


def result(request_id, value):
    return {'jsonrpc': '2.0', 'id': request_id, 'result': value}


def error(request_id, code, message):
    return {'jsonrpc': '2.0', 'id': request_id, 'error': {'code': code, 'message': message}}


def negotiated_version(params, versions=PROTOCOL_VERSIONS, latest=LATEST):
    """The client's protocolVersion when known, else the latest this server speaks (a list or object is not one)."""
    asked = params.get('protocolVersion') if isinstance(params, dict) else None
    return asked if isinstance(asked, str) and asked in versions else latest


def _no_constants(name):
    raise ValueError('Not JSON: ' + name)


def parse(line):
    """A reply for an unreadable line, else the parsed message."""
    try:
        message = json.loads(line.decode('utf-8'), parse_constant=_no_constants)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None, error(None, -32700, 'Parse error.')
    if isinstance(message, list):
        return None, error(None, -32600, 'Batches are not supported.')
    return message, None


def serve(stdin, stdout, handle, log, max_line=MAX_LINE):
    """Read requests until end of input; every reply is one UTF-8 JSON line ending in a bare LF."""
    while True:
        line = stdin.readline(max_line + 1)
        if not line:
            return 0
        if len(line) > max_line:
            while line and not line.endswith(b'\n'):   # Skip the rest of the over-long line.
                line = stdin.readline(max_line + 1)
            reply = error(None, -32600, 'Request is too large.')
        elif not line.strip():
            continue
        else:
            message, reply = parse(line)
            if reply is None:
                try:
                    reply = handle(message)
                except Exception:   # Never die on one request; the reason stays out of the reply and the log.
                    log('request failed')
                    request_id = message.get('id') if isinstance(message, dict) else None
                    reply = error(request_id if valid_id(request_id) else None, -32603, 'Internal error.')
        if reply is not None:
            stdout.write(json.dumps(reply, ensure_ascii=True, separators=(',', ':')).encode('ascii') + b'\n')
            stdout.flush()
