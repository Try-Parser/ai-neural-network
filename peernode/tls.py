"""Mutual TLS 1.3 for both sides, and non-blocking line I/O against one absolute deadline.

Contexts trust only the pinned network.crt (cadata only; never the system store or create_default_context).
"""
import hashlib
import select
import ssl
import time

from . import exchange
from .crypto import member_name


def server_context(node):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_cert_chain(node.folder / 'node.crt', node.folder / 'node.key.PRIVATE')
    context.load_verify_locations(cadata=node.network_pem())
    return context


def client_context(node):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.check_hostname = False   # The CN is checked against the member name instead.
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_cert_chain(node.folder / 'node.crt', node.folder / 'node.key.PRIVATE')
    context.load_verify_locations(cadata=node.network_pem())
    return context


def peer_identity(tls, revoked):
    """(name, fingerprint) of a TLS-authenticated member, or None (the accept rule after the handshake)."""
    der = tls.getpeercert(binary_form=True)
    if not der:
        return None
    subject = dict(pair for rdn in tls.getpeercert().get('subject', ()) for pair in rdn)
    name, fp = subject.get('commonName', ''), hashlib.sha256(der).hexdigest()
    if not member_name(name) or fp in revoked:
        return None
    return name, fp


def wait_io(tls, deadline, write=False):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError()
    ready = select.select([] if write else [tls], [tls] if write else [], [], remaining)
    if not ready[0] and not ready[1]:
        raise TimeoutError()


def handshake(tls, deadline):
    while True:
        try:
            tls.do_handshake()
            return
        except ssl.SSLWantReadError:
            wait_io(tls, deadline)
        except ssl.SSLWantWriteError:
            wait_io(tls, deadline, write=True)


def read_line(tls, deadline, limit=exchange.MAX_LINE):
    data = b''
    while b'\n' not in data:
        if len(data) > limit:
            return None
        try:
            chunk = tls.recv(65536)
        except ssl.SSLWantReadError:
            wait_io(tls, deadline)
            continue
        except ssl.SSLWantWriteError:
            wait_io(tls, deadline, write=True)
            continue
        if not chunk:
            return None
        data += chunk
    line = data.split(b'\n', 1)[0]
    return line if len(line) <= limit else None


def write_all(tls, data, deadline):
    view = memoryview(data)
    while view:
        try:
            sent = tls.send(view)
            view = view[sent:]
        except (ssl.SSLWantWriteError, BlockingIOError):
            wait_io(tls, deadline, write=True)
        except ssl.SSLWantReadError:
            wait_io(tls, deadline)
