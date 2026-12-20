#!/usr/bin/env python3
"""Peer node: share owner-approved learning between registered machines (docs/README.md).

Install:       install | remove [--purge-data]
Member:        init --name N [--rotate] | join N.crt network.crt --network-fingerprint F
               share --mode local|public --host H --port P [--allow RANGES] | share off
               serve | mcp | review | status [--web [--port N]]
Chat:          assistant claude|none | accept on [--daily N] | accept off | chat [--port N]
Network owner: network init [--on-listening-machine] | network register node.csr --name N [--replace F --after-seq S]
               network revoke <name|fingerprint> --after-seq S
"""
import argparse
from contextlib import closing
import getpass
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))   # -I drops the script folder from sys.path.

from peernode import (assistant, chat, client, identity, install, lock, node as nodes, server, status,  # noqa: E402
                      store, tools, web)
from peernode.crypto import PeerError, find_openssl, floor_check, normal_fingerprint  # noqa: E402
from peernode.review import review  # noqa: E402
from peernode.screen import Screen  # noqa: E402
from peernode.service import EXIT_KEY_MACHINE, LAUNCHD_FLAG, Service, allow_ranges  # noqa: E402

SCRIPT = Path(__file__).resolve()
PAID_CREDITS_WARNING = ('Warning: a plan with paid usage credits never reports a usage limit while the credits last, '
                        'so delegated prompts can spend your money up to your spend limit (R68).')
IDENTITY_WARNING = ('Warning: askers can learn this machine\'s assistant account e-mail address, its user name and its '
                    'home folder path from the answers (R70, R71).')


def mcp_lines(python=None):
    python = python or sys.executable
    spec = {'command': python, 'args': ['-I', '-B', str(SCRIPT), 'mcp']}
    return ('MCP server (no client setting is edited for you):\n'
            'Claude Code:  claude mcp add-json peer-node \'%s\'\n'
            'Codex (config.toml):\n[mcp_servers.peer-node]\ncommand = %s\nargs = %s\ntool_timeout_sec = 200\n'
            'Any other MCP client (stdio): "%s" -I -B "%s" mcp\n' % (
                json.dumps(spec), json.dumps(python), json.dumps(spec['args']), python, SCRIPT))


def passphrase(confirm=False):
    first = getpass.getpass('Network key passphrase: ')
    if confirm and getpass.getpass('Repeat the passphrase: ') != first:
        raise PeerError('The passphrases differ.')
    return first


def pinned(folder):
    config = nodes.read_config(folder)
    if not config.get('openssl'):
        path = find_openssl()
        config['openssl'] = {'path': path, **identity.OpenSSL(path, folder).versions()}
        nodes.write_config(folder, config)
    return identity.openssl_for(folder, config)


def cmd_network_init(args):
    sid = identity.prepare_folder(args.folder)
    tool = pinned(args.folder)
    config = nodes.read_config(args.folder)
    if args.on_listening_machine:
        print('Warning: the network key will sit on a machine that may listen; keep it offline if you can.')
    fingerprint = identity.network_init(args.folder, tool, passphrase(confirm=True), bool(config.get('share')),
                                        args.on_listening_machine)
    identity.confirm_private(args.folder, Path(args.folder) / identity.NETWORK_KEY, sid)
    config = nodes.read_config(args.folder)
    config['on_listening_machine'] = bool(args.on_listening_machine)
    nodes.write_config(args.folder, config)
    print('Network key created. Give members this fingerprint out of band:\n  ' + fingerprint)
    print('Back up network.key.PRIVATE (encrypted) and issued.json offline; losing them means re-keying the network.')


def push(member):
    if not member.joined:
        print('Not pushed now: this machine has not joined; the chain spreads when it exchanges.')
        return
    print('Pushed to %(contacted)s; offline: %(offline)s' % client.ask(member, Screen(member.config)))


def cmd_register(args):
    folder = Path(args.folder)
    tool = pinned(folder)

    def confirm(fingerprint):
        print('Request fingerprint (compare with the member out of band):\n  ' + fingerprint)
        return input('Type yes to sign: ').strip().lower() == 'yes'

    if (args.replace is None) != (args.after_seq is None):
        raise PeerError('--replace and --after-seq go together.')
    secret = passphrase()
    output, row = identity.register(folder, tool, args.csr, args.name, secret, args.replace, confirm)
    print('Signed %s (fingerprint %s). Send it back with network.crt.' % (output, row['fingerprint']))
    if args.replace:
        revoke(folder, normal_fingerprint(args.replace), args.after_seq, secret)


def revoke(folder, fingerprint, after_seq, secret):
    member = nodes.Node(folder)
    with closing(member.open()) as db:
        known = store.revoked(db)
        if fingerprint in known:
            if known[fingerprint] != after_seq:
                raise PeerError('Already revoked with after_seq %d; a different value is refused.' % known[fingerprint])
            print('Already revoked; nothing appended.')
        else:
            entry = member.append_network(db, fingerprint, after_seq, secret)
            print('Revocation appended to the network chain (seq %d).' % entry['seq'])
    identity.mark_revoked(folder, fingerprint)
    push(member)


def cmd_revoke(args):
    folder = Path(args.folder)
    pinned(folder)
    rows = identity.issued(folder)
    match = [row for row in rows if args.target in (row['name'], row['fingerprint']) and row['state'] == 'active']
    if not match:
        raise PeerError('No active certificate with that name or fingerprint in issued.json.')
    with closing(nodes.Node(folder).open()) as db:
        print('Last known head of %s: %d' % (match[-1]['name'], store.head(db, match[-1]['name'])[0]))
    revoke(folder, match[-1]['fingerprint'], args.after_seq, passphrase())


def cmd_init(args):
    sid = identity.prepare_folder(args.folder)
    tool = pinned(args.folder)
    fingerprint = identity.member_init(args.folder, tool, args.name, args.rotate)
    key = Path(args.folder) / (identity.NODE_KEY + ('.next' if args.rotate else ''))
    identity.confirm_private(args.folder, key, sid)
    config = nodes.new_member_config(args.folder, args.name, tool.path)
    with closing(store.open_store(Path(args.folder) / nodes.STORE)) as db:
        head = store.head(db, args.name)[0]
    text = ('Send to the network owner:\n  %s\n  request fingerprint %s\n  this member\'s own head: %d\n\n'
            'Then on this machine:\n  join %s.crt network.crt --network-fingerprint <from the owner>\n'
            '  share --mode local|public --host <address> --port <port>   (optional, listeners only)\n\n%s'
            % (Path(args.folder) / identity.NODE_CSR, fingerprint, head, config['name'], mcp_lines()))
    (Path(args.folder) / 'setup.txt').write_text(text, encoding='utf-8')
    print(text)


def cmd_join(args):
    member = nodes.Node(args.folder)
    name = identity.join(args.folder, member.tool, args.crt, args.network_crt, args.network_fingerprint)
    if name != member.name:
        raise PeerError('The certificate names %s, not this member.' % name)
    member.config['network_fingerprint'] = normal_fingerprint(args.network_fingerprint)
    member.save_config()
    with closing(member.open()) as db:
        member.remember_own_cert(db)
    print('Joined as %s.\n%s' % (name, mcp_lines()))


def share_off(member, service):
    """Remove the service, append the withdrawal, then one exchange so the withdrawal spreads."""
    service.remove()
    with closing(member.open()) as db:
        member.append_own(db, 'address', {'host': '', 'port': 0, 'mode': 'off'})
    member.config['share'] = None
    member.save_config()
    summary = client.ask(member, Screen(member.config))
    print('Sharing off. Withdrawal sent to %s; offline: %s' % (summary['contacted'], summary['offline']))


def cmd_share(args):
    member = nodes.Node(args.folder)
    member.require_member()
    service = Service(SCRIPT.parent)
    if args.state == 'off':
        return share_off(member, service)
    identity.refuse_on_key_machine(args.folder, member.config)
    ranges = allow_ranges(args.allow)
    host = server.listen_address(args.mode, args.host, args.port)
    with closing(member.open()) as db:
        member.append_own(db, 'address', {'host': args.host, 'port': args.port, 'mode': args.mode})
    member.config['share'] = {'mode': args.mode, 'host': args.host, 'port': args.port}
    member.save_config()
    print('Sharing %(mode)s at %(host)s:%(port)s.' % member.config['share'])
    print('\n'.join(service.install() + service.firewall_step(args.mode, host, args.port, ranges)))


def cmd_serve(args):
    member = nodes.Node(args.folder)
    member.require_member()
    identity.refuse_on_key_machine(args.folder, member.config)
    share = member.config.get('share')
    if not share:
        raise PeerError('Run share first: serve listens on the shared address.')
    assistant.exit_on_stop_signals()   # launchctl bootout and systemctl stop send SIGTERM: the run still stops.
    with lock.single_instance(Path(args.folder) / 'serve.lock'):
        with closing(member.open()):
            pass   # Migrates the store before the slots open it.
        listener = server.Server(member, server.listen_address(share['mode'], share['host'], share['port']),
                                 share['port'], lambda: Screen(member.config), script=SCRIPT)
        listener.bind()
        print('Serving %s on %s:%d' % (member.name, listener.host, listener.port), flush=True)
        try:
            listener.serve_forever()
        except KeyboardInterrupt:
            pass


def cmd_mcp(args):
    member = nodes.Node(args.folder)
    protocol, sys.stdout = sys.stdout.buffer, sys.stderr   # A stray print can never corrupt the protocol stream.
    return tools.main(member, lambda: Screen(member.config), stdout=protocol, chat=args.chat,
                      exchange=not args.no_exchange)


def cmd_assistant(args):
    config = nodes.read_config(args.folder)
    if args.kind == 'none':
        config['assistant'] = {'kind': 'none'}
        nodes.write_config(args.folder, config)
        print('Assistant: none. The chat page offers shared-knowledge search and members; no model runs here.')
        return
    try:
        config['assistant'] = assistant.pin()
    except assistant.AssistantError as error:
        raise PeerError(str(error)) from None
    nodes.write_config(args.folder, config)
    print('Assistant: Claude Code %(version)s at %(path)s' % config['assistant'])


def cmd_accept(args):
    config = nodes.read_config(args.folder)
    if args.state == 'off':
        config['accept'] = dict(config.get('accept') or {}, on=False)
        nodes.write_config(args.folder, config)
        print('Delegated prompts: off.')
        return
    if (config.get('assistant') or {}).get('kind') != 'claude':
        raise PeerError('Run assistant claude first: delegated prompts are answered by this machine\'s Claude Code.')
    if not 1 <= args.daily <= 500:
        raise PeerError('--daily is 1 to 500.')
    if not config.get('share'):
        print('Note: only a listening machine (share) can receive prompts; this one connects outward only.')
    print(PAID_CREDITS_WARNING)
    print(IDENTITY_WARNING)
    config['accept'] = {'on': True, 'daily': args.daily}
    nodes.write_config(args.folder, config)
    if (Path(args.folder) / nodes.STORE).is_file():
        with closing(store.open_store(Path(args.folder) / nodes.STORE)) as db:
            if store.clear_limited(db):
                print('The stored usage limit is cleared; a new limit text marks it again.')
    print('Delegated prompts: on, at most %d a day; serve reads the switch at each prompt.' % args.daily)


def cmd_chat(args):
    return chat.serve(args.folder, args.port, SCRIPT)


def cmd_review(args):
    member = nodes.Node(args.folder)
    print(review(member, Screen(member.config)))


def cmd_status(args):
    if args.web:
        return web.serve(args.folder, args.port)
    print(status.as_text(status.report(args.folder, live='detail')))


def cmd_install(args):
    install.install(SCRIPT.parent, args.folder)


def cmd_remove(args):
    app = install.app_folder()
    config = nodes.read_config(args.folder) if (Path(args.folder) / nodes.CONFIG).is_file() else {}
    off = None
    if config.get('share'):
        member = nodes.Node(args.folder)
        off = lambda: share_off(member, Service(app))   # noqa: E731
    install.remove(app, args.folder, share_off=off, purge=args.purge_data)


def parser():
    top = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    top.add_argument('--folder', type=Path, default=identity.default_folder(), help='Data folder (default per user)')
    sub = top.add_subparsers(dest='command', required=True)
    network = sub.add_parser('network').add_subparsers(dest='action', required=True)
    item = network.add_parser('init')
    item.add_argument('--on-listening-machine', action='store_true')
    item.set_defaults(run=cmd_network_init)
    item = network.add_parser('register')
    item.add_argument('csr')
    item.add_argument('--name', required=True)
    item.add_argument('--replace')
    item.add_argument('--after-seq', type=int)
    item.set_defaults(run=cmd_register)
    item = network.add_parser('revoke')
    item.add_argument('target')
    item.add_argument('--after-seq', type=int, required=True)
    item.set_defaults(run=cmd_revoke)
    item = sub.add_parser('init')
    item.add_argument('--name', required=True)
    item.add_argument('--rotate', action='store_true')
    item.set_defaults(run=cmd_init)
    item = sub.add_parser('join')
    item.add_argument('crt')
    item.add_argument('network_crt')
    item.add_argument('--network-fingerprint', required=True)
    item.set_defaults(run=cmd_join)
    item = sub.add_parser('share')
    item.add_argument('state', nargs='?', choices=('on', 'off'), default='on')
    item.add_argument('--mode', choices=('local', 'public'))
    item.add_argument('--host')
    item.add_argument('--port', type=int)
    item.add_argument('--allow', help='Source ranges for the printed firewall command, comma separated')
    item.set_defaults(run=cmd_share)
    item = sub.add_parser('status')
    item.add_argument('--web', action='store_true')
    item.add_argument('--port', type=int, default=8787)
    item.set_defaults(run=cmd_status)
    item = sub.add_parser('assistant')
    item.add_argument('kind', choices=('claude', 'none'))
    item.set_defaults(run=cmd_assistant)
    item = sub.add_parser('accept')
    item.add_argument('state', choices=('on', 'off'))
    item.add_argument('--daily', type=int, default=20)
    item.set_defaults(run=cmd_accept)
    item = sub.add_parser('chat')
    item.add_argument('--port', type=int, default=8788)
    item.set_defaults(run=cmd_chat)
    item = sub.add_parser('mcp')
    item.add_argument('--chat', action='store_true', help=argparse.SUPPRESS)
    item.add_argument('--no-exchange', action='store_true', help=argparse.SUPPRESS)
    item.set_defaults(run=cmd_mcp)
    item = sub.add_parser('remove')
    item.add_argument('--purge-data', action='store_true')
    item.set_defaults(run=cmd_remove)
    for name, run in (('serve', cmd_serve), ('review', cmd_review), ('install', cmd_install)):
        sub.add_parser(name).set_defaults(run=run)
    return top


def main(argv=None):
    args = parser().parse_args(argv)
    if args.command == 'share' and args.state == 'on' and not (args.mode and args.host and args.port):
        parser().error('share needs --mode, --host and --port')
    try:
        floor_check()
        return args.run(args) or 0
    except identity.KeyMachine as error:
        print('peer: ' + str(error), file=sys.stderr)
        return 0 if os.environ.get(LAUNCHD_FLAG) else EXIT_KEY_MACHINE
    except (PeerError, store.StoreError) as error:
        print('peer: ' + str(error), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
