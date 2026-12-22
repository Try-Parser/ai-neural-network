"""The chat page's Settings view (section 20): GET /api/settings and the POST actions under /api/settings/.

chat.py checks the page key, the exact Host, the Origin, JSON and the size cap before anything here runs. Each action
calls the same setup function the terminal command calls. No route takes a passphrase: the network key's commands
(init, register, revoke) are checked here and shown as one line to run in the terminal, never run by the page.
Join is refused once joined; a new key (init --rotate) and joining again are shown as commands to copy; review and
--on-listening-machine are not offered at all.
"""
from pathlib import Path
import re
import sqlite3
import sys
import threading

from . import browser, identity, node as nodes, setup, status, store
from .crypto import PeerError, cert_fingerprint, csr_fingerprint, member_name
from .service import Service

PASSPHRASE_REFUSED = 'The passphrase is typed only in the terminal; no page field or route takes it. Nothing was changed.'
SECRET_WORDS = ('passphrase', 'password', 'secret')
FAILED = 'The change could not be finished (a file or the store could not be read or written); nothing more was done.'
WRITES = threading.Lock()   # One settings change at a time on this page (the terminal can still race it: R74).
READ_FAILED = 'Settings could not be read: a file in the peer folder or its store is unreadable.'
# The shared setup texts name design codes, flags and command names for the terminal; the page says it plainly.
PAGE_WORDS = (
    (re.compile(r' \((?:R\d+(?:, )?)+\)'), ''),
    (re.compile(r'only a listening machine \(share\)'), 'only a machine that listens'),
    (re.compile(r'^Run assistant claude first:.*'), 'Choose Claude Code above and press Save assistant.'),
    (re.compile(r'^Choose an assistant first:.*'), 'Choose an assistant above and press Save assistant.'),
    (re.compile(r' It does not work while Claude Code is in dontAsk mode\.'), ''),
    (re.compile(r'^--daily is 1 to 500\.'), 'The number of prompts a day is 1 to 500.'),
    (re.compile(r'^--after-seq is'), 'Keep its entries up to: enter'),
    (re.compile(r'; serve reads the switch at each prompt\.'), '; the listener reads this at each prompt.'),
    (re.compile(r'^Seeds: '), 'Machines to contact first: '),
    (re.compile(r'; it does not listen \(network init --on-listening-machine would have allowed it\)\.'),
     ', so it does not listen for other machines.'),
)


def plain(text):
    for pattern, replacement in PAGE_WORDS:
        text = pattern.sub(replacement, text)
    return text


def _connector():
    return setup.mcp_lines().rstrip('\n').split('\n')


def _init(folder, body):
    return {'lines': setup.first_init(folder, body.get('name')), 'connector': _connector()}


def _assistant(folder, body):
    return {'lines': setup.set_assistant(folder, body.get('kind'))}


def _accept(folder, body):
    """state off, or on with a daily cap: the first call returns the warnings to confirm, the second (confirm true)
    turns it on."""
    if body.get('state') == 'off':
        return {'lines': setup.accept(folder, False)}
    if body.get('state') != 'on':
        raise PeerError('state is on or off.')
    shown, agreed = [], body.get('confirm') is True

    def confirm(warnings):
        shown.extend(warnings)
        return agreed

    try:
        return {'lines': setup.accept(folder, True, body.get('daily', 20), confirm)}
    except PeerError:
        if shown and not agreed:
            return {'confirm': [plain(line) for line in shown]}
        raise


def _browser(folder, body):
    if body.get('state') not in ('on', 'off'):
        raise PeerError('state is on or off.')
    return {'lines': browser.set_switch(folder, body['state'] == 'on')}


def _join(folder, body):
    return {'lines': setup.join_pasted(folder, body.get('certificate'), body.get('networkCertificate'),
                                       body.get('fingerprint')), 'connector': _connector()}


def _seeds(folder, body):
    if body.get('action') not in ('add', 'remove'):
        raise PeerError('action is add or remove.')
    return {'lines': setup.seeds(folder, body['action'], body.get('seed'))}


def _share(folder, body):
    if body.get('state') == 'off':
        return {'lines': setup.share_off(nodes.Node(folder))}
    if body.get('state') != 'on':
        raise PeerError('state is on or off.')
    return {'lines': setup.share_on(folder, body.get('mode'), body.get('host'), body.get('port'),
                                    body.get('allow') or None)}


def _register(folder, body):
    return setup.register_preview(folder, body.get('request'), body.get('name'))


def _revoke(folder, body):
    return setup.revoke_preview(folder, body.get('name'), body.get('afterSeq'))


ROUTES = {
    '/api/settings/init': ({'name'}, _init),
    '/api/settings/assistant': ({'kind'}, _assistant),
    '/api/settings/accept': ({'state', 'daily', 'confirm'}, _accept),
    '/api/settings/browser': ({'state'}, _browser),
    '/api/settings/join': ({'certificate', 'networkCertificate', 'fingerprint'}, _join),
    '/api/settings/seeds': ({'action', 'seed'}, _seeds),
    '/api/settings/share': ({'state', 'mode', 'host', 'port', 'allow'}, _share),
    '/api/settings/register': ({'request', 'name'}, _register),
    '/api/settings/revoke': ({'name', 'afterSeq'}, _revoke),
}


def post(folder, path, body):
    """(HTTP status, JSON answer) for one action; a refusal's text is fixed and never repeats the pasted text."""
    allowed, run = ROUTES[path]
    if any(word in key.lower() for key in body for word in SECRET_WORDS):
        return 400, {'error': PASSPHRASE_REFUSED}
    if set(body) - allowed:
        return 400, {'error': 'The page sent a field this action does not take; reload the page.'}
    if not WRITES.acquire(blocking=False):
        return 409, {'error': 'Another settings change is still running; try again when it ends.'}
    try:
        answer = run(Path(folder), body)
        if 'lines' in answer:
            answer['lines'] = [plain(line) for line in answer['lines']]
        return 200, answer
    except identity.KeyMachine as error:
        return 409, {'error': plain(str(error))}
    except PeerError as error:
        return 400, {'error': plain(str(error))}
    except (OSError, ValueError, sqlite3.Error, store.StoreError):
        return 500, {'error': FAILED}
    finally:
        WRITES.release()


def _text(path):
    try:
        return path.read_text(encoding='ascii') if path.is_file() else ''
    except (OSError, ValueError):
        return ''


def _owner(folder):
    """The key machine's panel: the network certificate and the issued list with each certificate to copy."""
    network = _text(folder / identity.NETWORK_CRT)
    rows = []
    try:
        issued = identity.issued(folder)
    except (PeerError, OSError, ValueError):
        issued = []
    for row in issued:
        pem = _text(folder / (row['name'] + '.crt')) if member_name(row['name']) else ''
        try:
            same = bool(pem) and cert_fingerprint(pem) == row['fingerprint']
        except PeerError:
            same = False
        head = setup.last_head(folder, row['name']) if row['state'] == 'active' else 0
        rows.append(dict(row, certificate=pem if same else '', head=head))
    try:
        fingerprint = cert_fingerprint(network) if network else ''
    except PeerError:
        fingerprint = ''
    return {'networkCertificate': network, 'networkFingerprint': fingerprint, 'issued': rows}


def _members(folder):
    try:
        return status.report(folder, live='detail').get('members', [])
    except (OSError, sqlite3.Error, ValueError):
        return []


def view(folder):
    """(HTTP status, JSON answer) for GET /api/settings: an unreadable file is a plain error, never a dropped
    connection."""
    try:
        return 200, state(folder)
    except (PeerError, OSError, ValueError, sqlite3.Error, store.StoreError):
        return 500, {'error': READ_FAILED}


def _commands(folder, config, joined):
    """The terminal-only member steps as lines to copy: a new key (init --rotate) and joining with its new
    certificate. Built from the checked name and fingerprint only."""
    name, fingerprint = config.get('name') or '', config.get('network_fingerprint') or ''
    if not member_name(name):
        return '', ''
    try:
        rotate = setup.command(folder, 'init', '--name', name, '--rotate')
        rejoin = setup.command(folder, 'join', name + '.crt', setup.quoted(folder / identity.NETWORK_CRT),
                               '--network-fingerprint', fingerprint if re.fullmatch(r'[0-9a-f]{64}', fingerprint)
                               else 'FINGERPRINT') if joined or (folder / (identity.NODE_KEY + '.next')).exists() else ''
    except PeerError:
        return '', ''
    return rotate, rejoin


def state(folder):
    """Everything the Settings view shows; read only (the service state is asked of the service manager)."""
    folder = Path(folder)
    config = nodes.read_config(folder)
    share, accept = config.get('share'), config.get('accept') or {}
    joined = bool(config.get('name')) and (folder / identity.NODE_CRT).is_file()
    request = _text(folder / identity.NODE_CSR) if (folder / identity.NODE_KEY).exists() and not joined else ''
    try:
        request_fingerprint = csr_fingerprint(request) if request else ''
    except PeerError:
        request, request_fingerprint = '', ''
    machine = {
        'name': config.get('name') or '', 'hasKey': (folder / identity.NODE_KEY).exists(), 'joined': joined,
        'rejoinPending': (folder / (identity.NODE_KEY + '.next')).exists(), 'request': request,
        'requestFingerprint': request_fingerprint, 'networkFingerprint': config.get('network_fingerprint') or '',
        'assistant': (config.get('assistant') or {}).get('kind') or 'none',
        'accept': {'on': bool(accept.get('on')), 'daily': int(accept.get('daily', 20))},
        'browser': browser.is_on(config),
        'share': share, 'seeds': list(config.get('seeds') or []),
        'service': ('running' if Service(setup.APP).running() else 'not running') if share else '',
        'shell': 'PowerShell' if sys.platform == 'win32' else 'a terminal'}
    if machine['hasKey']:
        machine['rotate'], machine['rejoin'] = _commands(folder, config, joined)
    owner = (folder / identity.NETWORK_KEY).is_file()
    create = ''
    if not owner and not share:
        try:
            create = setup.create_command(folder)
        except PeerError:
            create = ''
    return {'machine': machine, 'owner': _owner(folder) if owner else None, 'create': create,
            'members': _members(folder)}
