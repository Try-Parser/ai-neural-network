"""The chat page's Settings view (section 20): GET /api/settings and the POST actions under /api/settings/.

chat.py checks the page key, the exact Host, the Origin, JSON and the size cap before anything here runs. Each action
calls the same setup function the terminal command calls. No route takes a passphrase: the network key's commands
(init, register, revoke) are checked here and shown as one line to run in the terminal, never run by the page.
Join is refused once joined; a new key (init --rotate) and joining again are shown as commands to copy; review and
--on-listening-machine are not offered at all.
A model server's address, model and key are set in the terminal only (22.3): this page shows which one answers, saves
nothing when it stays chosen, and asks before another choice deletes the stored key.
"""
from pathlib import Path
import re
import sqlite3
import sys
import threading

from . import api_wire, browser, identity, node as nodes, providers, setup, status, store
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


def _key_warning(folder, config):
    """What choosing another assistant deletes, or '' while no key is stored. The key file is looked for, never opened."""
    if not (folder / api_wire.KEY_FILE).is_file():
        return ''
    provider = api_wire.provider(config.get('assistant'))
    return 'The stored key%s will be deleted. To use this provider again you type it again in the terminal.' % (
        ' for ' + api_wire.shown_host(provider['address']) if provider else '')


def _assistant(folder, body):
    """claude or none; api only as the choice already made, which changes nothing. While a key is stored the first call
    returns the warning to confirm, the second (confirm true) makes the change."""
    config, chosen = nodes.read_config(folder), body.get('kind')
    if chosen == 'api':
        if providers.kind(config) != 'api':
            raise PeerError('That model is no longer set on this machine; press Refresh.')
        return {'lines': [], 'text': 'Nothing was changed: this model already answers here.'}
    if chosen not in ('claude', 'none'):
        raise PeerError('Choose who answers prompts on this machine first.')
    warning = _key_warning(folder, config)
    if warning and body.get('confirm') is not True:
        return {'confirm': [warning]}
    return {'lines': setup.set_assistant(folder, chosen)}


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
    '/api/settings/assistant': ({'kind', 'confirm'}, _assistant),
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


ABOUT = {
    'claude': ('Claude Code answers your chats, with the files, commands and permissions you gave it on this computer. What '
               'you type goes to the service your Claude Code is signed in to.',
               'If it cannot answer, another machine in your network may read the chat and answer.',
               'Prompts from members, if you allow them, can only search shared lessons.'),
    'none': ('No assistant answers on this machine.',
             'Another machine in your network may read a chat you send and answer it. If none can, you get what the network '
             'has shared on the subject.'),
    'damaged': ('The saved model setting is damaged, so chats on this machine get no answer. Choose one below, or set the '
                'model again with the command.',),
    'hosted': ('Answers come from %(label)s. It can search shared lessons and see the network; it cannot use files, commands '
               'or your browser.',
               'Each chat goes to %(host)s, with what it looks up in your network, and that service may charge you for it. If '
               'it cannot answer, another machine in your network may read the chat and answer.',
               'Prompts from members, if you allow them, go to %(host)s too, at your cost. They can only search shared '
               'lessons.'),
    'local': ('Answers come from %(label)s, a model server on this computer. It can search shared lessons and see the '
              'network; it cannot use files, commands or your browser.',
              'With a model that runs on this computer, your own chats never leave it. If the model does not answer, the '
              'chat fails; it is not sent to another machine.',
              'Some model servers can also pass a chat on to an online model. This page cannot see that, so choose a model '
              'that runs here.',
              'Prompts from members, if you allow them, are answered here too. They can only search shared lessons.'),
}


def _answers(folder, config):
    """Who answers now, what it can do and where a chat goes, in words, and the command that sets a model server."""
    provider = api_wire.provider(config.get('assistant'))
    if provider:
        kind, about = 'api', ABOUT['local' if providers.stays_here(config) else 'hosted']
        about = [line % {'label': providers.label(config), 'host': api_wire.shown_host(provider['address'])}
                 for line in about]
        return {'assistant': kind, 'assistantLabel': providers.label(config), 'about': about, 'apiCommand': ''}
    kind = 'damaged' if providers.stays_here(config) else providers.kind(config)
    try:
        command = setup.command(folder, 'assistant', 'api', '--url', 'ADDRESS', '--model', 'MODEL')
    except PeerError:
        command = ''
    return {'assistant': kind, 'assistantLabel': '', 'about': list(ABOUT[kind]), 'apiCommand': command}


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
        **_answers(folder, config),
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
