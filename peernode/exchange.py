"""The exchange: one JSON line each way, network chain first, head-only verification; and the prompt request.

Wire entry: {"entry": {v, node, seq, prev, kind, ...}, "sig": base64, "fp": sha256} (sig and fp wherever the sender
holds them; the receiver verifies only the batch head) or {"stub": {node, seq, hash, prev}} for a text-less entry.
Every request and answer carries the sender's own offer {state, until} (never relayed); a message from an older member
without one is still read, and no offer is recorded for it. A delegated prompt is a second request shape
{v, to, kind: "prompt", text} on its own connection; the host answers JSON lines (section 18.5).
Every request and answer also carries `statuses` (section 19): signed status records {status, sig, fp} of members,
at most 19, one per name; a line without them (an older member) is read and records nothing.
"""
import hashlib
import json
import re

from . import store
from .crypto import NAME, NETWORK, PeerError, cert_fingerprint

MAX_LINE = 256 * 1024
MAX_ENTRIES = 200
MAX_NETWORK = 40
HEX = re.compile(r'[0-9a-f]{64}')
HOST = re.compile(r'[A-Za-z0-9][A-Za-z0-9.:-]{0,252}')
SIG = re.compile(r'[A-Za-z0-9+/=]{40,200}')
TOPIC = re.compile(r'[a-z0-9-]{1,40}')
MAX_PROMPT_LINE = 64 * 1024
MAX_TEXT_LINE = 8 * 1024
OFFER_STATES = ('open', 'limited', 'off')
MAX_STATUSES = 19
MAX_SESSIONS = 20
MAX_RECORD = 3 * 1024   # One wire status record {status, sig, fp} as sent.
STATUS_RESERVE = 96 * 1024   # Of the line, for status records and the certificates added only for them.
MAX_CERTS = 40 + MAX_STATUSES
FOLDER = re.compile(r'~|-|[A-Za-z0-9._-]{1,40}')
CLIENT = re.compile(r'-|[A-Za-z0-9._-]{1,40}')
DONE_STATES = ('ok', 'stopped', 'failed', 'limited', 'busy', 'off')


def canonical(entry):
    return json.dumps(entry, sort_keys=True, separators=(',', ':'), ensure_ascii=True).encode('ascii')


def digest(entry):
    return hashlib.sha256(canonical(entry)).hexdigest()


def _author(value):
    return isinstance(value, str) and (value == NETWORK or NAME.fullmatch(value) is not None)


def _int(value, low, high):
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def _version_one(value):
    return _int(value, 1, 1)   # true == 1 in Python; a JSON true is not version 1.


def valid_entry(entry):
    """Strict schema; kinds lesson, address and revoke (revoke only on the network chain)."""
    if not isinstance(entry, dict) or not _version_one(entry.get('v')) or not _author(entry.get('node')):
        return False
    if not _int(entry.get('seq'), 1, 10 ** 9) or not isinstance(entry.get('prev'), str) or not HEX.fullmatch(entry['prev']):
        return False
    kind, fields = entry.get('kind'), set(entry) - {'v', 'node', 'seq', 'prev', 'kind'}
    if (entry['node'] == NETWORK) != (kind == 'revoke'):
        return False
    if kind == 'lesson':
        return (fields == {'topic', 'text'} and isinstance(entry['topic'], str) and TOPIC.fullmatch(entry['topic'])
                is not None and isinstance(entry['text'], str) and 0 < len(entry['text']) <= 400)
    if kind == 'address':
        if fields != {'host', 'port', 'mode'} or entry['mode'] not in ('local', 'public', 'off'):
            return False
        if entry['mode'] == 'off':
            return entry['host'] == '' and entry['port'] == 0
        return isinstance(entry['host'], str) and HOST.fullmatch(entry['host']) is not None and _int(entry['port'], 1, 65535)
    if kind == 'revoke':
        return (fields == {'fingerprint', 'after_seq'} and isinstance(entry['fingerprint'], str)
                and HEX.fullmatch(entry['fingerprint']) is not None and _int(entry['after_seq'], 0, 10 ** 9))
    return False


def parse_wire(item):
    """(author, seq, hash, prev, entry-or-None, sig, fp) or None for anything malformed.

    The network chain is never sent as stubs (it holds no lessons), so a network stub is malformed."""
    if not isinstance(item, dict):
        return None
    if set(item) == {'stub'}:
        stub = item['stub']
        if (isinstance(stub, dict) and set(stub) == {'node', 'seq', 'hash', 'prev'} and _author(stub['node'])
                and stub['node'] != NETWORK and _int(stub['seq'], 1, 10 ** 9) and all(isinstance(stub[k], str) and HEX.fullmatch(stub[k])
                                                           for k in ('hash', 'prev'))):
            return stub['node'], stub['seq'], stub['hash'], stub['prev'], None, None, None
        return None
    if not set(item) <= {'entry', 'sig', 'fp'} or not valid_entry(item.get('entry')):
        return None
    sig, fp = item.get('sig'), item.get('fp')
    if (sig is None) != (fp is None) or (sig is not None and not (isinstance(sig, str) and SIG.fullmatch(sig)
                                                                  and isinstance(fp, str) and HEX.fullmatch(fp))):
        return None
    entry = item['entry']
    return entry['node'], entry['seq'], digest(entry), entry['prev'], entry, sig, fp


def compact(value):
    return json.dumps(value, separators=(',', ':'), ensure_ascii=True)


def valid_session(item):
    return (isinstance(item, dict) and set(item) == {'folder', 'client', 'since'} and isinstance(item['folder'], str)
            and FOLDER.fullmatch(item['folder']) is not None and isinstance(item['client'], str)
            and CLIENT.fullmatch(item['client']) is not None and _int(item['since'], 0, 10 ** 11))


def valid_status(status):
    """A member's status about itself: exact keys, kind status, screened session rows (no free text)."""
    return (isinstance(status, dict) and set(status) == {'v', 'kind', 'name', 'at', 'busy', 'sessions'}
            and _version_one(status['v']) and status['kind'] == 'status' and isinstance(status['name'], str)
            and status['name'] != NETWORK and NAME.fullmatch(status['name']) is not None
            and _int(status['at'], 0, 10 ** 11) and isinstance(status['busy'], bool)
            and isinstance(status['sessions'], list) and len(status['sessions']) <= MAX_SESSIONS
            and all(valid_session(item) for item in status['sessions']))


def valid_status_record(record):
    return (isinstance(record, dict) and set(record) == {'status', 'sig', 'fp'} and valid_status(record['status'])
            and isinstance(record['sig'], str) and SIG.fullmatch(record['sig']) is not None
            and isinstance(record['fp'], str) and HEX.fullmatch(record['fp']) is not None
            and len(compact(record)) <= MAX_RECORD)


def valid_offer(offer):
    """A sender's offer about itself only: {state, until}; it names no member, so it cannot speak for another."""
    return (isinstance(offer, dict) and set(offer) == {'state', 'until'} and offer['state'] in OFFER_STATES
            and _int(offer['until'], 0, 10 ** 11))


def _json(line, limit):
    if len(line) > limit:
        return None
    try:
        return json.loads(line.decode('utf-8'))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None


def parse_message(line, request):
    """The decoded message or None. request: {v, to, have, entries, certs, offer, statuses} or the prompt shape
    {v, to, kind, text} (at most 64 KiB); answer: {have, entries, certs, offer, statuses}. offer and statuses may be
    absent (older member); a missing statuses list reads as empty."""
    message = _json(line, MAX_LINE)
    if request and isinstance(message, dict) and message.get('kind') == 'prompt':
        if (len(line) > MAX_PROMPT_LINE or set(message) != {'v', 'to', 'kind', 'text'} or not _version_one(message['v'])
                or not _author(message['to']) or not isinstance(message['text'], str) or not message['text']):
            return None
        return message
    keys = {'v', 'to', 'have', 'entries', 'certs'} if request else {'have', 'entries', 'certs'}
    if not isinstance(message, dict) or set(message) - {'offer', 'statuses'} != keys or (
            request and (not _version_one(message['v']) or not _author(message['to']))):
        return None
    if 'offer' in message and not valid_offer(message['offer']):
        return None
    records = message.setdefault('statuses', [])
    if not isinstance(records, list) or len(records) > MAX_STATUSES or not all(map(valid_status_record, records)):
        return None
    have, entries, certs = message['have'], message['entries'], message['certs']
    if (not isinstance(have, dict) or len(have) > 64 or not all(_author(k) and _int(v, 0, 10 ** 9) for k, v in have.items())
            or not isinstance(entries, list) or len(entries) > MAX_ENTRIES
            or not isinstance(certs, dict) or len(certs) > MAX_CERTS):
        return None
    parsed = [parse_wire(item) for item in entries]
    if None in parsed or not all(HEX.fullmatch(fp) and isinstance(pem, str) and len(pem) < 4096
                                 for fp, pem in certs.items()):
        return None
    message['entries'] = parsed
    return message


def parse_prompt_line(line):
    """One line of a host's prompt answer: {t: text, d} (at most 8 KiB) or {t: done, status, offer}; else None."""
    item = _json(line, MAX_TEXT_LINE * 2)
    if not isinstance(item, dict):
        return None
    if set(item) == {'t', 'd'} and item['t'] == 'text' and isinstance(item['d'], str) and len(item['d']) <= MAX_TEXT_LINE:
        return item
    if set(item) == {'t', 'status', 'offer'} and item['t'] == 'done' and item['status'] in DONE_STATES \
            and valid_offer(item['offer']):
        return item
    return None


def text_pieces(text, limit=MAX_TEXT_LINE):
    """The text in pieces of at most `limit` bytes as escaped JSON (é and CJK take 6, an emoji 12), so every
    {"t":"text","d"} line stays under the caller's line limit whatever the script."""
    pieces, start, size = [], 0, 0
    for index, char in enumerate(text):
        cost = 1 if ' ' <= char <= '~' and char not in '"\\' else len(json.dumps(char)) - 2
        if size + cost > limit:
            pieces.append(text[start:index])
            start, size = index, 0
        size += cost
    if start < len(text):
        pieces.append(text[start:])
    return pieces


def wire(row, signed):
    entry = store.entry_of(row)
    if entry is None or row['hidden']:
        return {'stub': {'node': row['author'], 'seq': row['seq'], 'hash': row['hash'], 'prev': row['prev']}}
    item = {'entry': entry}
    if signed:
        item.update(sig=row['sig'], fp=row['fp'])
    return item


def _slice(db, author, above, room):
    """Entries above `above` ending at a signed entry (head-only verification), at most `room` of them."""
    top, _ = store.head(db, author)
    if top <= above or room <= 0:
        return [], None
    rows = store.rows_between(db, author, above + 1, min(top, above + room))
    while rows and (not rows[-1]['sig'] or rows[-1]['hidden'] or rows[-1]['body'] is None):
        rows.pop()
    if not rows:
        return [], None
    return [wire(row, bool(row['sig'])) for row in rows], rows[-1]['fp']


def outgoing(db, peer_have, authors, own_name=None):
    """Wire entries for the given authors (network chain first) above peer_have, capped by count and size."""
    items, certs = [], {}
    for author in authors:
        part, fp = _slice(db, author, peer_have.get(author, 0), MAX_ENTRIES - len(items))
        if not part:
            continue
        if author != NETWORK and fp:
            row = store.cert(db, fp)
            if row is None:
                continue
            certs[fp] = row['pem']
        trial = items + part
        if len(json.dumps({'entries': trial, 'certs': certs})) > MAX_LINE - 8192 - STATUS_RESERVE:
            certs.pop(fp, None)
            break
        items = trial
    return items, certs


def relay_authors(db, exclude=()):
    forked = {row[0] for row in db.execute("SELECT author FROM authors WHERE state='forked'")}
    names = sorted(name for name in store.have(db) if name not in exclude and name not in forked and name != NETWORK)
    return [NETWORK] + names


def pem_fingerprint_ok(fp, pem):
    try:
        return cert_fingerprint(pem) == fp
    except PeerError:
        return False
