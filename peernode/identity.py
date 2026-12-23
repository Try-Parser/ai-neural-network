"""Membership: the peer folder, the owner-held network key, member keys, registration and join."""
from contextlib import contextmanager, suppress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import time

from .crypto import NETWORK, OpenSSL, PeerError, cert_fingerprint, csr_fingerprint, member_name, normal_fingerprint

NODE_KEY, NODE_CSR, NODE_CRT = 'node.key.PRIVATE', 'node.csr', 'node.crt'
NETWORK_KEY, NETWORK_CRT, ISSUED = 'network.key.PRIVATE', 'network.crt', 'issued.json'
CURVE = ('-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1')
MEMBER_EXTENSIONS = ('[v3]\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n'
                     'extendedKeyUsage=serverAuth,clientAuth\nsubjectKeyIdentifier=hash\n'
                     'authorityKeyIdentifier=keyid:always\n')
MIN_PASSPHRASE = 12


class NotInitialized(PeerError):
    """No OpenSSL pinned yet: init has not run on this machine."""


def default_folder():
    return Path.home() / '.peer-node'


class KeyMachine(PeerError):
    """share or serve on the machine that holds the network key (exit 78; 0 under launchd, so nothing restarts)."""


def refuse_on_key_machine(folder, config):
    if (Path(folder) / NETWORK_KEY).exists() and not config.get('on_listening_machine'):
        raise KeyMachine('This machine holds the network key; it does not listen (network init '
                         '--on-listening-machine would have allowed it).')


def inside_git_work_tree(path):
    path = Path(path).absolute()
    return any((candidate / '.git').exists() for candidate in (path, *path.parents))


def _sddl_sids(text):
    return re.findall(r'\(A;[^;()]*;[^;()]*;[^;()]*;[^;()]*;([^)]+)\)', text)


def user_sid(run=subprocess.run):
    done = run(['whoami', '/user', '/fo', 'csv', '/nh'], capture_output=True, timeout=20)
    match = re.search(rb'"(S-1-[0-9-]+)"', done.stdout or b'')
    if done.returncode or not match:
        raise PeerError('Could not read this user\'s Windows security identifier.')
    return match.group(1).decode('ascii')


def foreign_sids(folder, sid, run=subprocess.run):
    """Every ACL entry of the folder that is not this user's SID (Windows read-back through icacls /save)."""
    saved = Path(folder) / 'acl.tmp'
    done = run(['icacls', str(folder), '/save', str(saved), '/q'], capture_output=True, timeout=20)
    try:
        text = saved.read_bytes().decode('utf-16-le', 'replace') if saved.is_file() else ''
    finally:
        saved.unlink(missing_ok=True)
    sids = _sddl_sids(text)
    if done.returncode or not sids:
        return ['unreadable']
    return sorted({value for value in sids if value != sid})


def prepare_folder(folder, run=subprocess.run, windows=os.name == 'nt'):
    """Create the private folder before any key exists; refuse one inside a git work tree."""
    folder = Path(folder)
    if inside_git_work_tree(folder):
        raise PeerError('The peer folder must not be inside a git work tree.')
    folder.mkdir(parents=True, exist_ok=True)
    if windows:
        sid = user_sid(run)
        done = run(['icacls', str(folder), '/inheritance:r', '/grant:r', '*%s:(OI)(CI)F' % sid],
                   capture_output=True, timeout=20)
        if done.returncode:
            raise PeerError('Could not restrict the peer folder to this user.')
        return sid
    os.chmod(folder, 0o700)
    return None


def confirm_private(folder, key_path, sid, run=subprocess.run, windows=os.name == 'nt'):
    """After init: any other SID on the folder deletes the key and refuses."""
    if windows and foreign_sids(folder, sid, run):
        Path(key_path).unlink(missing_ok=True)
        raise PeerError('Another account can read the peer folder; the key was deleted.')
    if not windows:
        os.chmod(key_path, 0o600)


@contextmanager
def _all_or_nothing(*paths):
    """A stop part way (also Ctrl+C) deletes the files made here and puts back what was there, so it can run again."""
    before = {path: path.read_bytes() if path.exists() else None for path in paths}
    try:
        yield
    except BaseException:
        for path, data in before.items():
            with suppress(OSError):   # A file held open stays; the first error is the one to show.
                path.unlink(missing_ok=True) if data is None else path.write_bytes(data)
        raise


@contextmanager
def undo_first_join(folder):
    """A first join that stops part way (also Ctrl+C) leaves no node.crt; a re-join never loses the certificate."""
    certificate = Path(folder) / NODE_CRT
    first = not certificate.exists()
    try:
        yield
    except BaseException:
        if first:
            with suppress(OSError):
                certificate.unlink(missing_ok=True)
        raise


def network_init(folder, tool, passphrase, sharing=False, override=False):
    folder = Path(folder)
    if sharing and not override:
        raise PeerError('This machine shares a listener; keep the network key elsewhere (or --on-listening-machine).')
    if not isinstance(passphrase, str) or len(passphrase) < MIN_PASSPHRASE:
        raise PeerError('The passphrase needs at least %d characters.' % MIN_PASSPHRASE)
    if (folder / NETWORK_KEY).exists():
        raise PeerError('A network key already exists in this folder.')
    if (folder / NODE_CRT).exists():   # Its network.crt is that network's anchor: a new one would cut it off.
        raise PeerError('This machine is already in a network, so nothing was changed. Another network needs its own '
                        'data folder: give a new one with --folder.')
    with _all_or_nothing(folder / NETWORK_KEY, folder / NETWORK_CRT, folder / ISSUED):
        tool.run('req', '-x509', *CURVE, '-days', '36500', '-subj', '/CN=' + NETWORK,
                 '-addext', 'basicConstraints=critical,CA:TRUE,pathlen:0', '-addext', 'keyUsage=critical,keyCertSign',
                 '-keyout', folder / NETWORK_KEY, '-out', folder / NETWORK_CRT, '-passout', 'stdin',
                 stdin=passphrase.encode() + b'\n')
        (folder / ISSUED).write_text('[]\n', encoding='utf-8')
    return cert_fingerprint((folder / NETWORK_CRT).read_text(encoding='ascii'))


def member_init(folder, tool, name, rotate=False):
    """A new member key and request. With rotate the new key waits beside the old one until join accepts it."""
    if not member_name(name):
        raise PeerError('A member name is 1-40 of a-z, 0-9 and "-", and not ' + NETWORK + '.')
    folder = Path(folder)
    target = NODE_KEY + ('.next' if rotate else '')
    tool.run('req', '-new', *CURVE, '-nodes', '-subj', '/CN=' + name, '-keyout', folder / (target + '.new'),
             '-out', folder / NODE_CSR)
    os.replace(folder / (target + '.new'), folder / target)
    return csr_fingerprint((folder / NODE_CSR).read_text(encoding='ascii'))


def issued(folder):
    path = Path(folder) / ISSUED
    if not path.is_file():
        raise PeerError('This machine does not hold the network key.')
    return json.loads(path.read_text(encoding='utf-8'))


def _save_issued(folder, rows):
    path = Path(folder) / ISSUED
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(rows, indent=1) + '\n', encoding='utf-8')
    os.replace(temporary, path)


def csr_name(tool, csr_path):
    with open(csr_path, encoding='ascii') as stream:
        pem = stream.read()
    tool.run('req', '-in', csr_path, '-verify', '-noout')
    subject = tool.run('req', '-in', csr_path, '-noout', '-subject', '-nameopt', 'RFC2253').decode().strip()
    name = subject.split('=', 1)[1][3:] if subject.startswith('subject=CN=') else ''
    return name, csr_fingerprint(pem)


def _member_key(folder):
    """The key a request or a new certificate belongs to: the waiting one of a rotation, else the one in use."""
    waiting = folder / (NODE_KEY + '.next')
    return waiting if waiting.exists() else folder / NODE_KEY


def _check_own_request(folder, tool, name):
    """This folder's node.csr is signed only for this folder's key: join would refuse the certificate otherwise."""
    key = _member_key(folder)
    asked = tool.run('req', '-in', folder / NODE_CSR, '-noout', '-pubkey').decode('ascii')
    if not key.exists() or asked.strip() != tool.key_public(key).strip():
        rotate = ' --rotate' if key != folder / NODE_KEY or (folder / NODE_CRT).exists() else ''   # Never over one in use.
        raise PeerError('node.csr was not made with this machine\'s own key, so it was not signed. First run init '
                        '--name %s%s: it makes a new key and request.' % (name, rotate))


def register(folder, tool, csr_path, name, passphrase, replace=None, confirm=lambda fingerprint: True):
    """Sign a member certificate; returns (path, row). replace = fingerprint of the certificate it supersedes."""
    folder = Path(folder)
    rows = issued(folder)
    if not member_name(name):
        raise PeerError('Refused: a member name is 1-40 of a-z, 0-9 and "-", and not ' + NETWORK + '.')
    requested, fingerprint = csr_name(tool, csr_path)
    if requested != name:
        raise PeerError('The request names a different member.')
    holders = [row for row in rows if row['name'] == name]
    if holders and (replace is None or normal_fingerprint(replace) not in {row['fingerprint'] for row in holders}):
        raise PeerError('That name was already issued; use --replace <old fingerprint> to re-key it.')
    if Path(csr_path).resolve() == (folder / NODE_CSR).resolve():
        _check_own_request(folder, tool, name)
    if not confirm(fingerprint):
        raise PeerError('Not signed.')
    serial = '0x' + secrets.token_hex(16)
    output = folder / (name + '.crt')
    with tool.temp(MEMBER_EXTENSIONS) as extensions:
        tool.run('x509', '-req', '-in', csr_path, '-CA', folder / NETWORK_CRT, '-CAkey', folder / NETWORK_KEY,
                 '-passin', 'stdin', '-days', '36500', '-set_serial', serial, '-extfile', extensions,
                 '-extensions', 'v3', '-out', output, stdin=passphrase.encode() + b'\n')
    pem = output.read_text(encoding='ascii')
    row = {'name': name, 'fingerprint': cert_fingerprint(pem), 'serial': serial,
           'date': time.strftime('%Y-%m-%d'), 'state': 'active'}
    _save_issued(folder, rows + [row])
    return output, row


def mark_revoked(folder, fingerprint):
    rows = issued(folder)
    for row in rows:
        if row['fingerprint'] == fingerprint:
            row['state'] = 'revoked'
    _save_issued(folder, rows)


def join(folder, tool, crt_path, network_path, expected):
    """Pin network.crt as the only anchor after the out-of-band fingerprint and key checks; returns the name."""
    folder = Path(folder)
    network_pem = Path(network_path).read_text(encoding='ascii')
    if cert_fingerprint(network_pem) != normal_fingerprint(expected):
        raise PeerError('network.crt does not match the fingerprint the network owner gave.')
    owner = (folder / NETWORK_KEY).exists()
    if owner and (not (folder / NETWORK_CRT).is_file()
                  or cert_fingerprint((folder / NETWORK_CRT).read_text(encoding='ascii')) != cert_fingerprint(network_pem)):
        raise PeerError('This machine holds a network key: it joins only that network (its own network.crt).')
    pem = Path(crt_path).read_text(encoding='ascii')
    fields = tool.check_cert(network_pem, pem)
    key = _member_key(folder)
    if tool.public_key(pem).strip() != tool.key_public(key).strip():
        raise PeerError('The certificate does not belong to this machine\'s key.')
    if key != folder / NODE_KEY:
        os.replace(key, folder / NODE_KEY)
    if not owner and Path(network_path).resolve() != (folder / NETWORK_CRT).resolve():   # Never over its own.
        shutil.copyfile(network_path, folder / NETWORK_CRT)
    (folder / NODE_CRT).write_text(pem, encoding='ascii')
    return fields['name']


def openssl_for(folder, config):
    pinned = config.get('openssl', {}).get('path')
    if not pinned:
        raise NotInitialized('Run init first.')
    return OpenSSL(pinned, folder)
