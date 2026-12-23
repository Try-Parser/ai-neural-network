#!/usr/bin/env python3
"""Peer node: share owner-approved learning between registered machines (docs/README.md).

Install:       install | remove [--purge-data]
Member:        init --name N [--rotate] | join N.crt network.crt --network-fingerprint F
               share --mode local|public --host H --port P [--allow RANGES] | share off
               seeds [add|remove HOST:PORT]
               serve | mcp | review | status [--web [--port N]]
Chat:          assistant claude|none
               assistant api --url URL --model NAME [--effort none|low|medium|high] [--no-key]
               accept on [--daily N] | accept off | browser on|off
               chat [--port N] [--shortcut]   (--shortcut writes a file to double-click)
Network owner: network init [--on-listening-machine] | network register node.csr --name N [--replace F --after-seq S]
               network revoke <name|fingerprint> --after-seq S
"""
import argparse
from contextlib import closing
import getpass
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))   # -I drops the script folder from sys.path.

from peernode import (api_wire, assistant, browser, chat, connector, identity, install, lock, node as nodes, server, setup, shortcut,  # noqa: E402
                      status, store, tools, web)
from peernode.crypto import PeerError, floor_check  # noqa: E402
from peernode.review import review  # noqa: E402
from peernode.screen import Screen  # noqa: E402
from peernode.service import EXIT_KEY_MACHINE, LAUNCHD_FLAG, Service  # noqa: E402

SCRIPT = Path(__file__).resolve()
mcp_lines = connector.mcp_lines


def show(lines):
    print('\n'.join(lines))


def passphrase(confirm=False):
    first = getpass.getpass('Network key passphrase: ')
    if confirm and getpass.getpass('Repeat the passphrase: ') != first:
        raise PeerError('The passphrases differ.')
    return first


def provider_key(origin):
    if not sys.stdin.isatty():
        raise PeerError('The key is typed at a terminal, and this is not one. Nothing was changed.')
    return getpass.getpass('API key for %s (not shown): ' % origin)


def cmd_network_init(args):
    if args.on_listening_machine:
        print(setup.OVERRIDE_WARNING)
    show(setup.network_init(args.folder, passphrase(confirm=True), args.on_listening_machine))


def cmd_register(args):
    def confirm(fingerprint):
        print('Request fingerprint (compare with the member out of band):\n  ' + fingerprint)
        return input('Type yes to sign: ').strip().lower() == 'yes'

    setup.check_replace(args.replace, args.after_seq)
    setup.pinned(args.folder)
    show(setup.register(args.folder, args.csr, args.name, passphrase(), args.replace, args.after_seq, confirm))


def cmd_revoke(args):
    setup.pinned(args.folder)
    row, head = setup.revoke_target(args.folder, args.target)
    print('Last known head of %s: %d' % (row['name'], head))
    show(setup.revoke(args.folder, row['fingerprint'], args.after_seq, passphrase()))


def cmd_init(args):
    show(setup.member_init(args.folder, args.name, args.rotate))


def cmd_join(args):
    show(setup.join(args.folder, args.crt, args.network_crt, args.network_fingerprint))


def cmd_share(args):
    if args.state == 'off':
        return show(setup.share_off(nodes.Node(args.folder), Service(SCRIPT.parent)))
    show(setup.share_on(args.folder, args.mode, args.host, args.port, args.allow, Service(SCRIPT.parent)))


def cmd_seeds(args):
    show(setup.seeds(args.folder, args.action or 'list', args.seed))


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
                      exchange=not args.no_exchange, approve=args.approve and not args.chat)


def cmd_assistant(args):
    show(setup.set_assistant(args.folder, args.kind, args.url, args.model, args.effort,
                             None if args.no_key else provider_key, lambda line: print(line, flush=True)))


def cmd_accept(args):
    show(setup.accept(args.folder, args.state == 'on', args.daily))


def cmd_browser(args):
    show(browser.set_switch(args.folder, args.state == 'on'))


def cmd_chat(args):
    if args.shortcut:
        return show(shortcut.write(SCRIPT, args.folder, args.port))
    return chat.serve(args.folder, args.port, SCRIPT, open_page=not args.no_open)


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
        off = lambda: show(setup.share_off(member, Service(app)))   # noqa: E731
    script = app.resolve() / SCRIPT.name   # As the launcher names it; resolved while the folder is still there.
    install.remove(app, args.folder, share_off=off, purge=args.purge_data)
    for line in shortcut.remove(script):
        print(line)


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
    item = sub.add_parser('seeds')
    item.add_argument('action', nargs='?', choices=('add', 'remove'))
    item.add_argument('seed', nargs='?', help='host:port of a listening member')
    item.set_defaults(run=cmd_seeds)
    item = sub.add_parser('status')
    item.add_argument('--web', action='store_true')
    item.add_argument('--port', type=int, default=8787)
    item.set_defaults(run=cmd_status)
    item = sub.add_parser('assistant')
    item.add_argument('kind', choices=('claude', 'api', 'none'))
    item.add_argument('--url', help='api: base address of an OpenAI-compatible server, e.g. http://127.0.0.1:11434/v1')
    item.add_argument('--model', help='api: the model name the server knows')
    item.add_argument('--effort', choices=api_wire.EFFORTS, help='api: sent as reasoning_effort')
    item.add_argument('--no-key', action='store_true', help='api: a server on this computer that takes no key')
    item.set_defaults(run=cmd_assistant)
    item = sub.add_parser('accept')
    item.add_argument('state', choices=('on', 'off'))
    item.add_argument('--daily', type=int, default=20)
    item.set_defaults(run=cmd_accept)
    item = sub.add_parser('browser', help='let your own chat use Chrome, every step approved on the chat page')
    item.add_argument('state', choices=('on', 'off'))
    item.set_defaults(run=cmd_browser)
    item = sub.add_parser('chat')
    item.add_argument('--port', type=int, default=8788)
    item.add_argument('--no-open', action='store_true', help='print the address only (servers, SSH)')
    item.add_argument('--shortcut', action='store_true', help='write a file to double-click that runs this, and exit')
    item.set_defaults(run=cmd_chat)
    item = sub.add_parser('mcp')
    item.add_argument('--chat', action='store_true', help=argparse.SUPPRESS)
    item.add_argument('--no-exchange', action='store_true', help=argparse.SUPPRESS)
    item.add_argument('--approve', action='store_true', help=argparse.SUPPRESS)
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
    if args.command == 'assistant':
        if args.kind == 'api' and not (args.url and args.model):
            parser().error('assistant api needs --url and --model')
        if args.kind != 'api' and (args.url or args.model or args.effort or args.no_key):
            parser().error('--url, --model, --effort and --no-key belong to assistant api')
    if args.command == 'chat' and args.shortcut and args.no_open:
        parser().error('--shortcut opens the page; it does not go with --no-open')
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
