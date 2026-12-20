"""Shared test fixture: a throwaway network (owner key) and registered members in temporary folders."""
from contextlib import closing
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from peernode import exchange, identity, node as nodes, server, store   # noqa: E402
from peernode.crypto import OpenSSL, find_openssl   # noqa: E402

PASSPHRASE = 'correct horse battery staple'
OFF = {'state': 'off', 'until': 0}
TERMS = 'examplecorp\nsecret-project-name\n'


class Screenless:
    """Accepts any lesson whose text does not contain 'refuse-me' (store and exchange tests)."""
    registry, terms = True, True

    def publish_ready(self):
        pass

    def reason(self, topic, text):
        return 'test refusal' if 'refuse-me' in text else None

    def clean(self, topic, text):
        return '' if 'refuse-me' in text else text


class Network:
    def __init__(self, test_case):
        temp = tempfile.TemporaryDirectory()
        test_case.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.openssl = find_openssl()
        self.owner = self.base / 'owner'
        identity.prepare_folder(self.owner)
        nodes.write_config(self.owner, {'openssl': {'path': self.openssl}})
        self.owner_tool = OpenSSL(self.openssl, self.owner)
        self.fingerprint = identity.network_init(self.owner, self.owner_tool, PASSPHRASE)
        self.network_pem = (self.owner / identity.NETWORK_CRT).read_text(encoding='ascii')
        self.terms = self.base / 'terms.txt'
        self.terms.write_text(TERMS, encoding='utf-8')

    def member(self, name, join=True):
        folder = self.base / name
        identity.prepare_folder(folder)
        nodes.new_member_config(folder, name, self.openssl)
        tool = OpenSSL(self.openssl, folder)
        identity.member_init(folder, tool, name)
        if not join:
            return folder
        output, _ = identity.register(self.owner, self.owner_tool, folder / identity.NODE_CSR, name, PASSPHRASE)
        identity.join(folder, tool, output, self.owner / identity.NETWORK_CRT, self.fingerprint)
        config = nodes.read_config(folder)
        config.update(network_fingerprint=self.fingerprint, forbidden_terms=str(self.terms))
        nodes.write_config(folder, config)
        member = nodes.Node(folder)
        with closing(member.open()) as db:
            member.remember_own_cert(db)
        return member

    def owner_member(self):
        """The key machine joined as a member that connects outward (it signs the network chain)."""
        identity.member_init(self.owner, self.owner_tool, 'keyholder')
        config = nodes.read_config(self.owner)
        config.update(name='keyholder', seeds=[], follow=[], share=None)
        nodes.write_config(self.owner, config)
        output, _ = identity.register(self.owner, self.owner_tool, self.owner / identity.NODE_CSR, 'keyholder',
                                      PASSPHRASE)
        identity.join(self.owner, self.owner_tool, output, self.owner / identity.NETWORK_CRT, self.fingerprint)
        member = nodes.Node(self.owner)
        with closing(member.open()) as db:
            member.remember_own_cert(db)
        return member


def deliver(source, target, screen=None, sender=None, authors=None):
    """In-process exchange half: what source would send above target's heads, applied on target (no TLS)."""
    with closing(target.open()) as db:
        heads = store.have(db)
    with closing(source.open()) as db:
        entries, certs = exchange.outgoing(db, heads, authors or exchange.relay_authors(db, exclude={target.name}))
    line = json.dumps({'have': {}, 'entries': entries, 'certs': certs, 'offer': OFF}).encode()
    message = exchange.parse_message(line, request=False)
    assert message is not None
    with closing(target.open()) as db:
        app = target.applier(db, screen or Screenless())
        groups = app.groups(message['entries'])
        app.apply_network(groups.pop(exchange.NETWORK, []))
        return app.apply_members(groups, message['certs'], sender)


def lesson(member, text, topic='testing'):
    with closing(member.open()) as db:
        return member.append_own(db, 'lesson', {'topic': topic, 'text': text})


def listen(test_case, member, screen=None, **options):
    """A running serve for member on 127.0.0.1 (an ephemeral port); stopped at cleanup."""
    listener = server.Server(member, '127.0.0.1', 0, (lambda: screen) if screen else None, **options)
    listener.bind()
    thread = threading.Thread(target=listener.serve_forever, daemon=True)
    thread.start()
    test_case.addCleanup(lambda: (listener.stop(), thread.join(5), idle(listener)))
    return listener


def idle(listener, seconds=30):
    """Wait for the slots still working after their answer (the callee verifies statuses after writing it), so the
    store is closed before the temporary folder is removed (Windows refuses to delete an open file)."""
    end = time.monotonic() + seconds
    while listener.busy and time.monotonic() < end:
        time.sleep(0.05)


def seeds(member, *listeners):
    member.config['seeds'] = ['127.0.0.1:%d' % listener.port for listener in listeners]
    member.save_config()


def rows(member, author):
    with closing(member.open()) as db:
        return [dict(row) for row in db.execute('SELECT * FROM entries WHERE author=? ORDER BY seq', (author,))]


def config_of(folder):
    return json.loads((Path(folder) / 'config.json').read_text(encoding='utf-8'))


def cli():
    """peernode.py loaded as a module (the CLI entry; the package keeps the name peernode)."""
    spec = importlib.util.spec_from_file_location('peernode_cli', ROOT / 'peernode.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


__all__ = ['Network', 'Screenless', 'PASSPHRASE', 'deliver', 'lesson', 'listen', 'seeds', 'rows', 'store', 'config_of']
