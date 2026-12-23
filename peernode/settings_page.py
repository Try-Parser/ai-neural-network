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

from . import api_wire, browser, client, connector, identity, node as nodes, providers, setup, status, store
from .crypto import PeerError, cert_fingerprint, csr_fingerprint, member_name
from .screen import Screen
from .service import Service

PASSPHRASE_REFUSED = 'The passphrase is typed only in the terminal; no page field or route takes it. Nothing was changed.'
SECRET_WORDS = ('passphrase', 'password', 'secret')
FAILED = 'The change could not be finished (a file or the store could not be read or written); nothing more was done.'
PRESSED = 15   # Seconds: a press of Refresh this soon after this machine's last refresh sends nothing again.
WRITES = threading.Lock()   # One settings change at a time on this page (the terminal can still race it: R74).
READ_FAILED = 'Settings could not be read: a file in the peer folder or its store is unreadable.'
# The shared setup texts name design codes, flags and command names for the terminal; the page says it plainly.
PAGE_WORDS = (
    (re.compile(r' \((?:R\d+(?:, )?)+\)'), ''),
    (re.compile(r'only a listening machine \(share\) can receive prompts; this one connects outward only\.'),
     'only a machine that accepts connections can receive prompts; this one does not now.'),
    (re.compile(r'^Run assistant claude first:.*'), 'Choose Claude Code under Who answers your chats and save it first.'),
    (re.compile(r'^Choose an assistant first:.*'), 'Choose an assistant under Who answers your chats and save it first.'),
    (re.compile(r' It does not work while Claude Code is in dontAsk mode\.'), ''),
    (re.compile(r'^--daily is 1 to 500\.'), 'The number of prompts a day is 1 to 500.'),
    (re.compile(r'^--after-seq is'), 'Keep its entries up to: enter'),
    (re.compile(r'; serve reads the switch at each prompt\.'), '; the listener reads this at each prompt.'),
    (re.compile(r'^Seeds: '), 'Addresses this machine tries first: '),
    (re.compile(r'^A seed is host:port\.'), 'Type the address and port, for example 203.0.113.7:7700.'),
    (re.compile(r'^At most 20 seeds;'), 'At most 20 addresses;'),
    (re.compile(r'^That seed is'), 'That address is'),
    (re.compile(r'^A member name is'), 'A machine name is'),
    (re.compile(r'^The request names a different member\.'), 'That request code belongs to a machine with another name.'),
    (re.compile(r'^The member certificate box'), 'The Machine code box'),
    (re.compile(r'^The network certificate box'), 'The Network code box'),
    (re.compile(r'^The request box'), 'The Request code box'),
    (re.compile(r'^network\.crt does not match the fingerprint.*'),
     'The Network code and the network check code do not match. Ask for the check code again, by phone or in person.'),
    (re.compile(r"^The certificate does not belong to this machine's key\."),
     'That Machine code was made for another machine or key.'),
    (re.compile(r'^A fingerprint is 64 hexadecimal characters.*'), 'A check code is 64 characters: digits and the letters a to f.'),
    (re.compile(r'^Assistant: none\..*'), 'No assistant answers here now.'),
    (re.compile(r'^The listen host is an address or a host name\.'), 'Type the address of this machine.'),
    (re.compile(r'^The listen host does not resolve\.'), 'The address of this machine was not found; check the typing.'),
    (re.compile(r'^Listen on a specific address, never'), 'Type one specific address, never'),
    (re.compile(r'^local mode listens on a private address only.*'),
     'For the same local network, type the private address of this machine, for example 192.168.1.20.'),
    (re.compile(r"Members' prompts"), 'Prompts from other machines'),
    (re.compile(r'One member can'), 'One machine can'),
    (re.compile(r'every prompt a member sends you'), 'every prompt another machine sends you'),
    (re.compile(r'^Prompts from members were'), 'Prompts from other machines were'),
    (re.compile(r'; it does not listen \(network init --on-listening-machine would have allowed it\)\.'),
     ', so other machines cannot connect to it.'),
)


def plain(text):
    for pattern, replacement in PAGE_WORDS:
        text = pattern.sub(replacement, text)
    return text


def _connector(folder):
    return connector.mcp_lines(folder).rstrip('\n').split('\n')


def _connect(folder):
    """What connects an assistant that is on this computer already, at any time: Claude Code's command, the hooks that
    name its agents and workflows, and the lines for every other client."""
    try:
        command = connector.claude_line(folder)
    except PeerError:
        command = ''
    return {'command': command, 'remove': connector.REMOVE, 'sentence': connector.HOOKS_SENTENCE,
            'hooks': connector.HOOKS, 'lines': _connector(folder)}


def _init(folder, body):
    return {'lines': setup.first_init(folder, body.get('name')), 'connector': _connector(folder)}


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
                                       body.get('fingerprint')), 'connector': _connector(folder)}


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


def _refresh(folder, body):
    """Refresh on the monitoring page: one exchange, then the page reads the report. {contacted, offline}, with recent when
    this machine itself refreshed under 15 s ago; {} in no network, where there is no one to ask."""
    try:
        member = nodes.Node(folder)
        if not member.joined:
            return {}
        if client.claim_refresh(member, PRESSED):
            return {'contacted': [], 'offline': [], 'recent': True}
        answer = client.ask(member, Screen(member.config))
    except identity.NotInitialized:
        return {}
    except (PeerError, OSError, ValueError, sqlite3.Error, store.StoreError):
        return {'contacted': [], 'offline': []}
    return {'contacted': answer['contacted'], 'offline': answer['offline']}


REFRESH = '/api/settings/refresh'
ROUTES = {
    REFRESH: (set(), _refresh),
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
    if path == REFRESH:   # Changes no setting, and an exchange can take seconds: it never holds up a settings change.
        return 200, run(Path(folder), body)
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


def _code(pem):
    try:
        return cert_fingerprint(pem) if pem else ''
    except PeerError:
        return ''


def _owner(folder, name, request):
    """The key machine's panel: the network certificate, the issued list with each certificate to copy, and the command
    that signs this machine's own request while it is not in its network yet."""
    network = _text(folder / identity.NETWORK_CRT)
    rows = []
    try:
        issued = identity.issued(folder)
    except (PeerError, OSError, ValueError):
        issued = []
    own = _code(_text(folder / identity.NODE_CRT))
    for row in issued:
        pem = _text(folder / (row['name'] + '.crt')) if member_name(row['name']) else ''
        same = _code(pem) == row['fingerprint']
        head = setup.last_head(folder, row['name']) if row['state'] == 'active' else 0
        rows.append(dict(row, certificate=pem if same else '', head=head))
    finish = ''
    if request and member_name(name) and not any(row['name'] == name for row in rows):
        try:
            finish = setup.command(folder, 'network', 'register', setup.quoted(folder / identity.NODE_CSR), '--name', name)
        except PeerError:
            pass
    return {'networkCertificate': network, 'networkFingerprint': _code(network), 'issued': rows, 'finish': finish,
            'own': next((row['state'] for row in rows if row['fingerprint'] == own), '')}   # This machine's certificate.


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


def _commands(folder, config):
    """A joined machine's terminal-only steps as lines to copy: a new key (init --rotate) and joining with its new
    certificate. Built from the checked name and fingerprint only."""
    name, fingerprint = config.get('name') or '', config.get('network_fingerprint') or ''
    if not member_name(name):
        return '', ''
    try:
        rotate = setup.command(folder, 'init', '--name', name, '--rotate')
        rejoin = setup.command(folder, 'join', name + '.crt', setup.quoted(folder / identity.NETWORK_CRT),
                               '--network-fingerprint', fingerprint if re.fullmatch(r'[0-9a-f]{64}', fingerprint)
                               else 'FINGERPRINT')
    except PeerError:
        return '', ''
    return rotate, rejoin


# What each choice does and where a chat goes: ABOUT beside the choice. READS (who else may read a chat) and ASKED
# (prompts from other machines) are about a network: the page shows READS before joining too, as what joining means.
CHOICES = {
    'claude': ['Uses the files, commands and permissions you gave it on this computer. What you type goes to the service '
               'your Claude Code is signed in to.'],
    'none': ['No assistant answers here. In a network, another machine may read your chat and answer it; if none can, you get '
             'what the network has shared.'],
}
ABOUT = {
    'damaged': ('The saved model setting is damaged, so chats on this machine get no answer. Choose one below, or set the '
                'model again with the command.',),
    'hosted': ('It can search shared lessons and see the network; it cannot use files, commands or your browser.',
               'Each chat goes to %(host)s, with what it looks up in your network, and that service may charge you for it.'),
    'local': ('A model server on this computer. It can search shared lessons and see the network; it cannot use files, '
              'commands or your browser.',
              'With a model that runs on this computer, your own chats never leave it. If the model does not answer, the '
              'chat fails; it is not sent to another machine.',
              'Some model servers can also pass a chat on to an online model. This page cannot see that, so choose a model '
              'that runs here.'),
}
MAY_READ = 'In a network, another machine may read a chat that this one cannot answer, and answer it.'
READS = {'claude': MAY_READ, 'hosted': MAY_READ, 'local': '', 'damaged': '',
         'none': ''}   # Its choice says it, in every state.
ASKED = {'claude': 'They can only search shared lessons here.', 'none': '', 'damaged': '',
         'hosted': 'They go to %(host)s too, at your cost. They can only search shared lessons.',
         'local': 'They are answered on this computer too. They can only search shared lessons.'}


def _answers(folder, config):
    """Who answers now, what each choice does and where a chat goes, in words, and the command that sets a model."""
    provider, choices = api_wire.provider(config.get('assistant')), dict(CHOICES)
    if provider:
        case, command = 'local' if providers.stays_here(config) else 'hosted', ''
        words = {'host': api_wire.shown_host(provider['address'])}
        choices['api'] = [line % words for line in ABOUT[case]]
    else:
        case, words = 'damaged' if providers.damaged(config) else providers.kind(config), {}
        try:
            command = setup.command(folder, 'assistant', 'api', '--url', 'ADDRESS', '--model', 'MODEL')
        except PeerError:
            command = ''
    return {'assistant': 'api' if provider else case, 'assistantLabel': providers.label(config) if provider else '',
            'choices': choices, 'damaged': ABOUT['damaged'][0] if case == 'damaged' else '', 'apiCommand': command,
            'reads': READS[case] % words, 'asked': ASKED[case] % words}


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
    if joined:
        machine['rotate'], machine['rejoin'] = _commands(folder, config)
    owner = (folder / identity.NETWORK_KEY).is_file()
    create = ''
    if not owner and not share:
        try:
            create = setup.create_command(folder)
        except PeerError:
            create = ''
    return {'machine': machine, 'owner': _owner(folder, machine['name'], request) if owner else None, 'create': create,
            'members': _members(folder), 'connect': _connect(folder)}
