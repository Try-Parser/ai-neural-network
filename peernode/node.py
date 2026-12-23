"""One member as the commands see it: its folder, config, store, pinned OpenSSL and its own signed log."""
import json
from pathlib import Path
import time

from . import identity, store
from .crypto import NETWORK, OpenSSL, PeerError, cert_fingerprint
from .exchange import canonical, digest, valid_entry
from .lock import replace_file
from .verify import Applier

CONFIG = 'config.json'
STORE = 'peer.sqlite3'


def read_config(folder):
    path = Path(folder) / CONFIG
    try:
        return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else {}
    except (OSError, ValueError):
        raise PeerError('config.json in the peer folder is unreadable.') from None


def write_config(folder, config):
    path = Path(folder) / CONFIG
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(config, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    replace_file(temporary, path)


class Node:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.config = read_config(self.folder)
        self.tool = identity.openssl_for(self.folder, self.config)
        self.name = self.config.get('name')

    @property
    def joined(self):
        return bool(self.name) and (self.folder / identity.NODE_CRT).is_file()

    def require_member(self):
        if not self.joined:
            raise PeerError('This machine has not joined a network yet (init, register, join).')

    def network_pem(self):
        path = self.folder / identity.NETWORK_CRT
        if not path.is_file():
            raise PeerError('network.crt is missing; run join first.')
        return path.read_text(encoding='ascii')

    def own_pem(self):
        return (self.folder / identity.NODE_CRT).read_text(encoding='ascii')

    def open(self):
        return store.open_store(self.folder / STORE)

    def applier(self, db, screen=None):
        return Applier(db, self.tool, self.network_pem(), self.name, screen)

    def save_config(self):
        write_config(self.folder, self.config)

    def remember_own_cert(self, db):
        pem = self.own_pem()
        fields = self.tool.cert_fields(pem)
        with store.transaction(db):
            store.save_cert(db, cert_fingerprint(pem), fields, pem, self.tool.public_key(pem), time.time())

    def _append(self, db, author, kind, body, key, passphrase, fp):
        with store.transaction(db):
            seq, prev = store.head(db, author)
            entry = {'v': 1, 'node': author, 'seq': seq + 1, 'prev': prev, 'kind': kind, **body}
            if not valid_entry(entry):
                raise PeerError('Refused: the entry does not match the schema.')
            sig = self.tool.sign(key, canonical(entry), passphrase)
            store.insert(db, author, entry['seq'], digest(entry), prev, kind, body, sig, fp, fp, False, time.time())
        return entry

    def append_own(self, db, kind, body):
        """A member entry signed with this machine's key; it always continues at its own head + 1."""
        self.require_member()
        fp = cert_fingerprint(self.own_pem())
        return self._append(db, self.name, kind, body, self.folder / identity.NODE_KEY, None, fp)

    def append_network(self, db, fingerprint, after_seq, passphrase):
        """A revoke entry on the network chain, signed with the passphrase-encrypted network key."""
        if not (self.folder / identity.NETWORK_KEY).is_file():
            raise PeerError('This machine does not hold the network key.')
        network_fp = cert_fingerprint((self.folder / identity.NETWORK_CRT).read_text(encoding='ascii'))
        if store.head(db, NETWORK)[0] >= 40:
            raise PeerError('The network chain is full (40 entries).')
        entry = self._append(db, NETWORK, 'revoke', {'fingerprint': fingerprint, 'after_seq': after_seq},
                             self.folder / identity.NETWORK_KEY, passphrase, network_fp)
        with store.transaction(db):
            store.apply_revocation(db, fingerprint, after_seq, time.time(), self.name)
        return entry


def new_member_config(folder, name, openssl_path):
    tool = OpenSSL(openssl_path, folder)
    config = read_config(folder)
    config.update({'name': name, 'openssl': {'path': openssl_path, **tool.versions()}})
    config.setdefault('seeds', [])
    config.setdefault('follow', [])
    config.setdefault('share', None)
    write_config(folder, config)
    return config
