"""The setup commands' bodies, shared by the terminal (peernode.py) and the chat page's Settings view (section 20).

Each function takes values and pasted text, does what the command does and returns the lines to show; a refusal is a
PeerError with a fixed text that never repeats pasted text. A passphrase and a confirm are passed in: the terminal
reads them with getpass and input, and the page never calls a function that takes a passphrase (it shows the
terminal command instead). Pasted text goes to a private temporary file (OpenSSL.temp) so the path-taking identity
functions run unchanged.
"""
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import sys

from . import api_check, api_run, api_wire, assistant, client, identity, node as nodes, providers, server, store
from .crypto import PEM_CERT, PeerError, find_openssl, member_name, normal_fingerprint
from .screen import Screen
from .service import Service, allow_ranges

APP = Path(__file__).resolve().parents[1]
SCRIPT = APP / 'peernode.py'
REQUESTS = 'requests'
PAID_CREDITS_WARNING = ('Warning: a plan with paid usage credits never reports a usage limit while the credits last, '
                        'so delegated prompts can spend your money up to your spend limit (R68).')
IDENTITY_WARNING = ('Warning: askers can learn this machine\'s assistant account e-mail address, its user name and its '
                    'home folder path from the answers (R70, R71).')
COST_HOSTED = ("Members' prompts are paid with your key at %s: at most %d prompts a day, {0} requests each, up to {1:,} "
               'output tokens a request and up to %d MB of input a day in all. One member can use all of it. Set a '
               'spending limit on this key at your provider; this node cannot see your bill.')
COST_LOCAL = ("Members' prompts run on this computer, or on the server maker's cloud if the model is a cloud model: at most "
              '%d prompts a day, {0} requests each, up to {1:,} output tokens a request and up to %d MB of input a day in '
              'all. One member can use all of it.')
SEES_PROMPTS = 'Your provider receives every prompt a member sends you.'
NO_ASSISTANT = 'Choose an assistant first: assistant claude or assistant api.'
KEY_NEEDED = '--no-key is only for a server on this computer; any other provider needs a key.'
BAD_MODEL = 'The model name is 1 to 128 of letters, digits and . _ : / @ + -; --effort is none, low, medium or high.'
KEY_DELETED = 'The key stored before is deleted.'
KEY_HELD = ('The stored key could not be deleted: another program has its file open. Nothing was changed; close it and try '
            'again.')
KEY_COPY = 'A copy of the key could not be deleted: another program has its file open. It is not used.'
ACCEPT_ENDED = ('Prompts from members were turned off: they were allowed for another assistant and its cost. Turn them on '
                'again if you still want them.')
LOOPBACK_NOTE = ('This address is on this computer, but the server may pass a cloud model on to its maker (Ollama: '
                 'OLLAMA_NO_CLOUD=1 turns that off). Local servers often start with a short context (Ollama: 4096 tokens); '
                 'raise it, or long chats lose their beginning.')
TOOL_USED = 'The model used the search tool in the check.'
TOOL_NOT_USED = 'This model did not use the search tool in the check; answers will not include shared lessons.'
TOOL_NOT_KNOWN = 'The check ended before the model finished, so it is not known whether it uses the search tool.'
LISTEN_NOTE = 'Note: only a listening machine (share) can receive prompts; this one connects outward only.'
OVERRIDE_WARNING = 'Warning: the network key will sit on a machine that may listen; keep it offline if you can.'
PRIVATE_KEY_REFUSED = ('Refused: that box holds a private key. A private key never leaves its machine; paste only '
                       'certificates and requests. Nothing was saved.')
PEM_CSR = re.compile(r'-----BEGIN CERTIFICATE REQUEST-----\r?\n[A-Za-z0-9+/=\r\n]{100,4000}'
                     r'-----END CERTIFICATE REQUEST-----\r?\n?')
HOST = re.compile(r'[A-Za-z0-9.:%-]{1,253}')
MAX_SECRET, MAX_SEEDS, MAX_SEQ = 1024, 20, 10 ** 9


def mcp_lines(python=None):
    python = python or sys.executable
    spec = {'command': python, 'args': ['-I', '-B', str(SCRIPT), 'mcp']}
    return ('MCP server (no client setting is edited for you):\n'
            'Claude Code:  claude mcp add-json peer-node \'%s\'\n'
            'Codex (config.toml):\n[mcp_servers.peer-node]\ncommand = %s\nargs = %s\ntool_timeout_sec = 200\n'
            'Any other MCP client (stdio): "%s" -I -B "%s" mcp\n' % (
                json.dumps(spec), json.dumps(python), json.dumps(spec['args']), python, SCRIPT))


def quoted(path):
    text = str(path)
    if any(char in text for char in '"$`!') or any(ord(char) < 32 for char in text):
        raise PeerError('A path of this install holds a quote, $, `, ! or a control character; type the command '
                        'yourself.')
    return '"%s"' % text


def command(folder, *words):
    """One terminal line for this install: Python, the app and the data folder as absolute paths, quoted as mcp_lines
    quotes them (PowerShell on Windows). Every word is fixed text or a value the caller checked."""
    line = ' '.join([quoted(sys.executable), '-I -B', quoted(SCRIPT), '--folder', quoted(Path(folder).resolve()),
                     *words])
    return '& ' + line if sys.platform == 'win32' else line   # PowerShell runs a quoted program only after &.


def check_secret(secret):
    """A passphrase goes to OpenSSL's stdin, which reads one line: a control character would cut it unseen."""
    if not isinstance(secret, str) or len(secret) > MAX_SECRET or any(ord(c) < 32 or ord(c) == 127 for c in secret):
        raise PeerError('A passphrase is at most 1,024 characters with no control characters (nothing was changed).')


def check_after_seq(value):
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= MAX_SEQ:
        raise PeerError('--after-seq is a whole number from 0 to 1,000,000,000.')
    return value


def pinned(folder):
    config = nodes.read_config(folder)
    if not config.get('openssl'):
        path = find_openssl()
        config['openssl'] = {'path': path, **identity.OpenSSL(path, folder).versions()}
        nodes.write_config(folder, config)
    return identity.openssl_for(folder, config)


# Network owner (terminal only: each takes the passphrase) -------------------------------------------------------
def network_init(folder, secret, override=False):
    check_secret(secret)
    sid = identity.prepare_folder(folder)
    tool = pinned(folder)
    config = nodes.read_config(folder)
    fingerprint = identity.network_init(folder, tool, secret, bool(config.get('share')), override)
    identity.confirm_private(folder, Path(folder) / identity.NETWORK_KEY, sid)
    config = nodes.read_config(folder)
    config['on_listening_machine'] = bool(override)
    nodes.write_config(folder, config)
    done = ['Your network is started. Its fingerprint (the network check code on the Settings page):', '  ' + fingerprint,
            'Back up network.key.PRIVATE (encrypted) and issued.json offline; losing them means re-keying the network.']
    return done + _join_own(Path(folder), config, fingerprint, secret, done)


def _join_own(folder, config, fingerprint, secret, done):
    """network init's last step: sign this folder's own request, which came from nowhere else, and join with it."""
    name = config.get('name')
    if not name:
        return ['This machine has no name yet, so it is not in the network. Name it on the Settings page (or run init '
                '--name NAME); the page then shows what is left to do.']
    if (folder / (identity.NODE_KEY + '.next')).exists():   # Nothing is replaced here.
        return ['This machine (%s) has a new key that is not signed yet, so it is not in the network. Press Refresh on the '
                'Settings page; it shows what is left to do.' % name]
    left = 'signed and joined'
    try:
        register(folder, folder / identity.NODE_CSR, name, secret)
        left = 'joined (it is signed already)'
        join(folder, folder / (name + '.crt'), folder / identity.NETWORK_CRT, fingerprint)
    except (PeerError, OSError, ValueError, sqlite3.Error, store.StoreError) as error:
        why = str(error) if isinstance(error, PeerError) else 'A file or the store could not be read or written.'
        raise PeerError('\n'.join(done + [
            'This machine is not in it yet: %s' % why, 'Left to do: %s must be %s. Do not run this command again; press '
            'Refresh on the Settings page, it shows that step.' % (name, left)])) from error
    return ['This machine (%s) is in it. Go back to the Settings page and press Refresh.' % name]


def check_replace(replace, after_seq):
    """Before the passphrase is asked and before anything is signed."""
    if (replace is None) != (after_seq is None):
        raise PeerError('--replace and --after-seq go together.')
    if replace is not None:
        check_after_seq(after_seq)


def register(folder, csr_path, name, secret, replace=None, after_seq=None, confirm=lambda fingerprint: True):
    check_replace(replace, after_seq)
    check_secret(secret)
    folder = Path(folder)
    output, row = identity.register(folder, pinned(folder), csr_path, name, secret, replace, confirm)
    lines = ['Signed %s (fingerprint %s). Send it back with network.crt.' % (output, row['fingerprint'])]
    if replace:
        try:
            lines += revoke(folder, normal_fingerprint(replace), after_seq, secret)
        except PeerError as error:   # The new certificate is signed already: say so with the refusal.
            raise PeerError('%s\nThe old certificate was not revoked: %s' % (lines[0], error)) from None
        except (OSError, ValueError, sqlite3.Error, store.StoreError) as error:
            raise PeerError('%s\nThe old certificate was not revoked (a file or the store could not be read or '
                            'written); run network revoke for it.' % lines[0]) from error
    return lines


def last_head(folder, name):
    path = Path(folder) / nodes.STORE
    if not path.is_file():
        return 0
    with closing(store.open_store(path)) as db:
        return store.head(db, name)[0]


def revoke_target(folder, target):
    """The active issued row for a name or fingerprint, and that member's last known head."""
    rows = identity.issued(folder)
    match = [row for row in rows if target in (row['name'], row['fingerprint']) and row['state'] == 'active']
    if not match:
        raise PeerError('No active certificate with that name or fingerprint in issued.json.')
    return match[-1], last_head(folder, match[-1]['name'])


def push(member):
    if not member.joined:
        return ['Not pushed now: this machine has not joined; the chain spreads when it exchanges.']
    return ['Pushed to %(contacted)s; offline: %(offline)s' % client.ask(member, Screen(member.config))]


def revoke(folder, fingerprint, after_seq, secret):
    check_after_seq(after_seq)
    check_secret(secret)
    member, lines = nodes.Node(folder), []
    with closing(member.open()) as db:
        known = store.revoked(db)
        if fingerprint in known:
            if known[fingerprint] != after_seq:
                raise PeerError('Already revoked with after_seq %d; a different value is refused.' % known[fingerprint])
            lines.append('Already revoked; nothing appended.')
        else:
            entry = member.append_network(db, fingerprint, after_seq, secret)
            lines.append('Revocation appended to the network chain (seq %d).' % entry['seq'])
    identity.mark_revoked(folder, fingerprint)
    return lines + push(member)


# Network owner on the page: checks and the command to copy, never a signature ------------------------------------
def request_box(text):
    if not isinstance(text, str) or 'PRIVATE KEY' in text.upper():
        raise PeerError(PRIVATE_KEY_REFUSED)
    if text.count('-----BEGIN CERTIFICATE REQUEST-----') != 1 or not PEM_CSR.fullmatch(text.strip() + '\n'):
        raise PeerError('The request box takes exactly one certificate request (one BEGIN CERTIFICATE REQUEST block).')
    return text.strip() + '\n'


def register_preview(folder, text, name):
    """Check a pasted request as `network register` checks it, save it under a name the server chooses and return
    {name, fingerprint, path, command}. The terminal prints the fingerprint again before it signs."""
    folder = Path(folder)
    if not (folder / identity.NETWORK_KEY).is_file():
        raise PeerError('This machine does not hold the network key.')
    pem = request_box(text)
    if not member_name(name):
        raise PeerError('A member name is 1-40 of a-z, 0-9 and "-", and not peer-network.')
    if any(row['name'] == name for row in identity.issued(folder)):
        raise PeerError('That name was already issued; giving it a new certificate is done in a terminal.')
    tool = pinned(folder)
    with tool.temp(pem) as path:
        requested, fingerprint = identity.csr_name(tool, path)
    if requested != name:
        raise PeerError('The request names a different member.')
    (folder / REQUESTS).mkdir(exist_ok=True)
    saved = folder / REQUESTS / (name + '.csr')
    saved.write_text(pem, encoding='ascii', newline='\n')
    return {'name': name, 'fingerprint': fingerprint, 'path': str(saved),
            'command': command(folder, 'network', 'register', quoted(saved), '--name', name)}


def revoke_preview(folder, name, after_seq):
    check_after_seq(after_seq)
    if not member_name(name):
        raise PeerError('A member name is 1-40 of a-z, 0-9 and "-", and not peer-network.')
    row, head = revoke_target(folder, name)
    return {'name': row['name'], 'head': head,
            'command': command(folder, 'network', 'revoke', row['name'], '--after-seq', str(after_seq))}


def create_command(folder):
    return command(folder, 'network', 'init')


# Member -----------------------------------------------------------------------------------------------------------
def member_init(folder, name, rotate=False):
    sid = identity.prepare_folder(folder)
    tool = pinned(folder)
    fingerprint = identity.member_init(folder, tool, name, rotate)
    identity.confirm_private(folder, Path(folder) / (identity.NODE_KEY + ('.next' if rotate else '')), sid)
    config = nodes.new_member_config(folder, name, tool.path)
    with closing(store.open_store(Path(folder) / nodes.STORE)) as db:
        head = store.head(db, name)[0]
    text = ('Send to the network owner:\n  %s\n  request fingerprint %s\n  this member\'s own head: %d\n\n'
            'Then on this machine:\n  join %s.crt network.crt --network-fingerprint <from the owner>\n'
            '  share --mode local|public --host <address> --port <port>   (optional, listeners only)\n\n%s'
            % (Path(folder) / identity.NODE_CSR, fingerprint, head, config['name'], mcp_lines()))
    (Path(folder) / 'setup.txt').write_text(text, encoding='utf-8')
    return text.split('\n')


def first_init(folder, name):
    """The page's init: the first key only; a new key (rotate) stays a terminal command."""
    if not member_name(name):
        raise PeerError('A member name is 1-40 of a-z, 0-9 and "-", and not peer-network.')
    if (Path(folder) / identity.NODE_KEY).exists() or nodes.read_config(folder).get('name'):
        raise PeerError('This machine already has a name and key; a new key is made with the command under Network, '
                        'Advanced.')
    return member_init(folder, name)


def join(folder, crt_path, network_path, fingerprint):
    member = nodes.Node(folder)
    with identity.undo_first_join(folder):
        name = identity.join(folder, member.tool, crt_path, network_path, fingerprint)
        if name != member.name:
            raise PeerError('The certificate names %s, not this member.' % name)
        member.config['network_fingerprint'] = normal_fingerprint(fingerprint)
        member.save_config()
        with closing(member.open()) as db:
            member.remember_own_cert(db)
    return ['Joined as %s.' % name] + mcp_lines().split('\n')


def certificate_box(text, label):
    if not isinstance(text, str) or 'PRIVATE KEY' in text.upper():
        raise PeerError(PRIVATE_KEY_REFUSED)
    if text.count('-----BEGIN CERTIFICATE-----') != 1 or not PEM_CERT.fullmatch(text.strip() + '\n'):
        raise PeerError('The %s box takes exactly one certificate (one BEGIN CERTIFICATE block).' % label)
    return text.strip() + '\n'


def join_pasted(folder, certificate, network_certificate, fingerprint):
    """The page's join: refused once joined (re-join stays a terminal command), each box checked, then join()."""
    folder = Path(folder)
    if (folder / identity.NODE_CRT).is_file():   # A new key that waits before the first join joins like any other.
        raise PeerError('This machine has already joined; joining again is a terminal command.')
    member_pem = certificate_box(certificate, 'member certificate')
    network_pem = certificate_box(network_certificate, 'network certificate')
    if not isinstance(fingerprint, str) or 'PRIVATE KEY' in fingerprint.upper():
        raise PeerError(PRIVATE_KEY_REFUSED)
    expected = normal_fingerprint(fingerprint)
    tool = nodes.Node(folder).tool
    with tool.temp(member_pem) as crt_path, tool.temp(network_pem) as network_path:
        return join(folder, crt_path, network_path, expected)


def share_on(folder, mode, host, port, allow=None, service=None):
    member = nodes.Node(folder)
    member.require_member()
    identity.refuse_on_key_machine(folder, member.config)
    if mode not in ('local', 'public'):
        raise PeerError('mode is local or public.')
    if not isinstance(host, str) or not HOST.fullmatch(host):
        raise PeerError('The listen host is an address or a host name.')
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise PeerError('The port is a number from 1 to 65535.')
    if allow is not None and not isinstance(allow, str):
        raise PeerError('Allowed ranges are addresses or ranges, comma separated.')
    service = service or Service(APP)
    ranges = allow_ranges(allow)
    address = server.listen_address(mode, host, port)
    with closing(member.open()) as db:
        member.append_own(db, 'address', {'host': host, 'port': port, 'mode': mode})
    member.config['share'] = {'mode': mode, 'host': host, 'port': port}
    member.save_config()
    return (['Sharing %(mode)s at %(host)s:%(port)s.' % member.config['share']] + service.install()
            + service.firewall_step(mode, address, port, ranges))


def share_off(member, service=None):
    """Remove the service, append the withdrawal, then one exchange so the withdrawal spreads."""
    member.require_member()
    (service or Service(APP)).remove()
    with closing(member.open()) as db:
        member.append_own(db, 'address', {'host': '', 'port': 0, 'mode': 'off'})
    member.config['share'] = None
    member.save_config()
    summary = client.ask(member, Screen(member.config))
    return ['Sharing off. Withdrawal sent to %s; offline: %s' % (summary['contacted'], summary['offline'])]


def seeds(folder, action='list', seed=None):
    """List, add or remove one listening member (host:port) this machine contacts first."""
    config = nodes.read_config(folder)
    if not config.get('name'):
        raise PeerError('Run init first.')
    current = list(config.get('seeds') or [])
    if action in ('add', 'remove'):
        if not isinstance(seed, str):
            raise PeerError('A seed is host:port.')
        host, port = client.parse_seed(seed.strip())
        if not HOST.fullmatch(host):
            raise PeerError('A seed is host:port.')
        text = ('[%s]:%d' if ':' in host else '%s:%d') % (host, port)
        if action == 'add' and text not in current:
            if len(current) >= MAX_SEEDS:
                raise PeerError('At most 20 seeds; remove one first.')
            current.append(text)
        elif action == 'remove':
            if text not in current:
                raise PeerError('That seed is not in the list.')
            current.remove(text)
        config['seeds'] = current
        nodes.write_config(folder, config)
    elif action != 'list':
        raise PeerError('seeds takes add or remove.')
    return ['Seeds: ' + (', '.join(current) if current else 'none')]


def _clear_limit(folder):
    path = Path(folder) / nodes.STORE
    if path.is_file():
        with closing(store.open_store(path)) as db:
            if store.clear_limited(db):
                return ['The stored usage limit is cleared; a new limit text marks it again.']
    return []


def _choice(entry):
    """What `accept` was turned on for: the kind, and for a server its address and model."""
    provider = api_wire.provider(entry)
    if provider is not None:
        return provider['address'], provider['model']
    return entry.get('kind') if isinstance(entry, dict) else None


def _delete_key(folder):
    """True when a key was stored; PeerError when a key file cannot be deleted."""
    stored = (Path(folder) / api_wire.KEY_FILE).exists()
    try:
        api_wire.delete_key(folder)
    except OSError:
        raise PeerError(KEY_HELD) from None
    return stored


def _switch(folder, entry):
    """Save this assistant and return the lines. The old key goes before the configuration is written, so a stop at any
    point never leaves a key beside the address of another server."""
    config = nodes.read_config(folder)
    lines = [KEY_DELETED] if _delete_key(folder) else []
    lines += _clear_limit(folder)
    if (config.get('accept') or {}).get('on') and _choice(config.get('assistant')) != _choice(entry):
        config['accept'] = dict(config['accept'], on=False)
        lines.append(ACCEPT_ENDED)
    config['assistant'] = entry
    nodes.write_config(folder, config)
    return lines


def set_assistant(folder, kind, url=None, model=None, effort=None, ask_key=None, tell=lambda line: None):
    """assistant claude|none|api. api takes an address, a model and ask_key(origin), which returns the typed key (None:
    the server takes no key); tell shows a line at once. claude and none delete a stored key; the page asks first."""
    if kind == 'api':
        return _set_api(Path(folder), url, model, effort, ask_key, tell)
    if kind not in ('claude', 'none'):
        raise PeerError('The assistant is claude, api or none.')
    try:
        entry = assistant.pin() if kind == 'claude' else {'kind': 'none'}
    except assistant.AssistantError as error:
        raise PeerError(str(error)) from None
    return _switch(folder, entry) + [
        'Assistant: Claude Code %(version)s at %(path)s' % entry if kind == 'claude' else
        'Assistant: none. The chat page offers shared-knowledge search and members; no model runs here.']


def _set_api(folder, url, model, effort, ask_key, tell):
    """Everything is checked before the key is asked, and the server answers one request before anything is saved."""
    if not (folder / identity.NODE_KEY).is_file():   # Only an initialised data folder is known to be private.
        raise PeerError('Run init first.')
    address = api_wire.parse_url(url)
    origin = api_wire.origin(address)
    api_wire.parse_url(origin + address.path)   # Saved with its port written, which may pass the length limit.
    entry = {'kind': 'api', 'url': origin + address.path, 'model': model, **({'effort': effort} if effort else {})}
    provider = api_wire.provider(entry)
    if provider is None:
        raise PeerError(BAD_MODEL)
    if ask_key is None and not api_wire.loopback(address):
        raise PeerError(KEY_NEEDED)
    key = None if ask_key is None else api_wire.check_key(ask_key(origin))
    tell('Asking %s one short question to check it ...' % origin)
    used = api_check.uses_search(provider, key)
    sid = identity.prepare_folder(folder)
    lines = _switch(folder, entry)
    if key is not None:
        try:
            api_wire.write_key(folder, address, key, sid)
        except Exception as error:   # Not stored, or not proven private. The assistant is changed: say both.
            why = str(error) if isinstance(error, PeerError) else 'the key file could not be written or checked.'
            lines.append('The assistant was changed, but no key is stored for it: ' + why)
            try:
                _delete_key(folder)
            except PeerError:
                lines.append(KEY_COPY)
            raise PeerError('\n'.join(lines + ['Run assistant api again.'])) from None
        lines.append('The key is stored in %s, for this server only.' % (folder / api_wire.KEY_FILE))
    return lines + [{True: TOOL_USED, False: TOOL_NOT_USED, None: TOOL_NOT_KNOWN}[used]] + (
        [LOOPBACK_NOTE] if api_wire.loopback(address) else []) + [
        'Assistant: %s' % providers.label({'assistant': entry})]


def _costs(config, daily):
    """What members' prompts cost and show with this machine's assistant: R68, R70 and R71 are Claude Code's own."""
    if providers.kind(config) == 'claude':
        return [PAID_CREDITS_WARNING, IDENTITY_WARNING]
    address = api_wire.provider(config['assistant'])['address']
    megabytes = -(-daily * api_run.DELEGATED_REQUESTS * api_run.MAX_BODY // 2 ** 20)
    text, words = (COST_LOCAL, ()) if api_wire.loopback(address) else (COST_HOSTED, (api_wire.shown_host(address),))
    return [text.format(api_run.DELEGATED_REQUESTS, api_run.OUTPUT_TOKENS) % (*words, daily, megabytes), SEES_PROMPTS]


def accept(folder, on, daily=20, confirm=lambda warnings: True):
    """accept on|off. Turning it on returns the warnings of this assistant and needs confirm(warnings) to be true."""
    config = nodes.read_config(folder)
    if not on:
        config['accept'] = dict(config.get('accept') or {}, on=False)
        nodes.write_config(folder, config)
        return ['Delegated prompts: off.']
    if not providers.can_answer(config):
        raise PeerError(providers.DAMAGED if providers.damaged(config) else NO_ASSISTANT)
    if not isinstance(daily, int) or isinstance(daily, bool) or not 1 <= daily <= 500:
        raise PeerError('--daily is 1 to 500.')
    warnings = ([] if config.get('share') else [LISTEN_NOTE]) + _costs(config, daily)
    if not confirm(warnings):
        raise PeerError('Not turned on: nothing was changed.')
    config['accept'] = {'on': True, 'daily': daily}
    nodes.write_config(folder, config)
    return warnings + _clear_limit(folder) + [
        'Delegated prompts: on, at most %d a day; serve reads the switch at each prompt.' % daily]
