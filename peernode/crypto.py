"""The one outside tool, the OpenSSL command line: fingerprints, certificate checks, signatures.

Rules: the absolute path is pinned at init; argument lists, never a shell; only exit 0 is success; data passes through
temporary files inside the private peer folder; each call has a 20 s limit; a passphrase only ever goes through stdin.
"""
import base64
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import shutil
import ssl
import subprocess
import sys
import tempfile

TIMEOUT = 20
NETWORK = 'peer-network'
NAME = re.compile(r'[a-z0-9-]{1,40}')
FINGERPRINT = re.compile(r'[0-9a-f]{64}')
PEM_CERT = re.compile(r'-----BEGIN CERTIFICATE-----\r?\n[A-Za-z0-9+/=\r\n]{100,4000}-----END CERTIFICATE-----\r?\n?')


class PeerError(Exception):
    """A fixed, user-facing refusal; never carries secrets or remote input."""


def member_name(value):
    """A valid member name, never the network's own name."""
    return isinstance(value, str) and NAME.fullmatch(value) is not None and value != NETWORK


def normal_fingerprint(text):
    value = re.sub(r'[\s:]', '', str(text)).lower()
    if not FINGERPRINT.fullmatch(value):
        raise PeerError('A fingerprint is 64 hexadecimal characters (sha256).')
    return value


def cert_fingerprint(pem):
    """sha256 of the certificate's DER bytes (stdlib, no subprocess)."""
    if not isinstance(pem, str) or not PEM_CERT.fullmatch(pem.strip() + '\n'):
        raise PeerError('Not a certificate.')
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem.strip() + '\n')).hexdigest()


def csr_fingerprint(pem):
    match = re.search(r'-----BEGIN CERTIFICATE REQUEST-----(.+?)-----END CERTIFICATE REQUEST-----', pem, re.S)
    if not match:
        raise PeerError('Not a certificate request.')
    return hashlib.sha256(base64.b64decode(''.join(match.group(1).split()))).hexdigest()


def floor_check(version=None, ssl_version=None):
    """Every command first: Python 3.11 or later whose ssl is OpenSSL 1.1.1 or later (TLS 1.3); else refuse."""
    version = sys.version_info if version is None else version
    ssl_info = ssl.OPENSSL_VERSION_INFO if ssl_version is None else ssl_version[1]
    ssl_name = ssl.OPENSSL_VERSION if ssl_version is None else ssl_version[0]
    if tuple(version[:2]) < (3, 11) or not ssl_name.startswith('OpenSSL ') or tuple(ssl_info[:3]) < (1, 1, 1):
        raise PeerError('Needs Python 3.11+ with ssl on OpenSSL 1.1.1+; found Python %d.%d with %s. %s'
                        % (version[0], version[1], ssl_name, where_to_get('python')))


def where_to_get(piece, platform=sys.platform):
    """Where to get a missing piece on this system (docs/README.md has the table)."""
    hints = {('python', 'win32'): 'Get it from python.org (per-user install, no admin).',
             ('python', 'darwin'): 'Get it from python.org (Apple\'s python3 is too old).',
             ('python', 'linux'): 'Install python3 (3.11 or later) from your distribution.',
             ('openssl', 'win32'): 'Install Git for Windows (it ships one) or put an OpenSSL 3 build on PATH.',
             ('openssl', 'darwin'): 'Install openssl@3 with Homebrew or MacPorts (Apple\'s openssl is refused).',
             ('openssl', 'linux'): 'Install the openssl package from your distribution.'}
    return hints[piece, platform if platform in ('win32', 'darwin') else 'linux']


def cli_version_ok(text):
    """OpenSSL 3.0 or later; LibreSSL is refused."""
    match = re.match(r'OpenSSL (\d+)\.(\d+)', text)
    return match is not None and int(match.group(1)) >= 3


def openssl_candidates(windows=os.name == 'nt', mac=sys.platform == 'darwin', which=shutil.which):
    """PATH first, then the per-OS places of section 6 (Git for Windows; Homebrew and MacPorts)."""
    found = [which('openssl')]
    git = which('git') if windows else None
    if git:
        base = Path(git).resolve().parents[1]
        found += [str(base / 'usr/bin/openssl.exe'), str(base / 'mingw64/bin/openssl.exe')]
    if mac:
        found += ['/opt/homebrew/opt/openssl@3/bin/openssl', '/usr/local/opt/openssl@3/bin/openssl',
                  '/opt/local/bin/openssl']
    return [path for path in found if path and Path(path).is_file()]


def find_openssl(candidates=None, run=subprocess.run):
    """Absolute path of the first OpenSSL 3.0+ command line; LibreSSL and older builds are refused by name."""
    seen = []
    for path in openssl_candidates() if candidates is None else candidates:
        try:
            done = run([str(path), 'version'], capture_output=True, timeout=TIMEOUT)
            text = done.stdout.decode('ascii', 'replace').strip()[:120]
        except (OSError, subprocess.TimeoutExpired):
            continue
        if done.returncode == 0 and cli_version_ok(text):
            return str(Path(path).resolve())
        seen.append(text or 'unreadable')
    if seen:
        raise PeerError('The OpenSSL command line found is %s; version 3.0 or later is needed (not LibreSSL). %s'
                        % (seen[0], where_to_get('openssl')))
    raise PeerError('The OpenSSL command line (3.0 or later) was not found. ' + where_to_get('openssl'))


class OpenSSL:
    def __init__(self, path, workdir):
        self.path, self.workdir = str(path), Path(workdir)

    def run(self, *args, stdin=None):
        """stdout of one OpenSSL call; a non-zero exit or a timeout raises PeerError naming the operation only."""
        argv = [self.path, *(str(arg) for arg in args)]
        try:
            done = subprocess.run(argv, input=stdin, capture_output=True, timeout=TIMEOUT)
        except (OSError, subprocess.TimeoutExpired):
            raise PeerError('OpenSSL did not finish: ' + str(args[0])) from None
        if done.returncode != 0:
            raise PeerError('OpenSSL refused: ' + str(args[0]))
        return done.stdout

    def versions(self):
        return {'cli': self.run('version').decode('ascii', 'replace').strip()[:120], 'python': ssl.OPENSSL_VERSION}

    @contextmanager
    def temp(self, data=b''):
        """A private temporary file holding data, removed afterwards."""
        handle, name = tempfile.mkstemp(dir=self.workdir, prefix='tmp-')
        try:
            with os.fdopen(handle, 'wb') as stream:
                stream.write(data.encode() if isinstance(data, str) else data)
            yield name
        finally:
            try:
                os.unlink(name)
            except OSError:
                pass

    def cert_fields(self, pem):
        """subject CN, issuer, serial and notBefore of one certificate."""
        with self.temp(pem) as path:
            out = self.run('x509', '-in', path, '-noout', '-subject', '-issuer', '-serial', '-startdate',
                           '-nameopt', 'RFC2253').decode('utf-8', 'replace')
        fields = dict(line.split('=', 1) for line in out.splitlines() if '=' in line)
        subject = fields.get('subject', '').strip()
        return {'name': subject[3:] if subject.startswith('CN=') and ',' not in subject else '',
                'issuer': fields.get('issuer', '').strip(), 'serial': fields.get('serial', '').strip()[:64],
                'not_before': fields.get('notBefore', '').strip()[:40]}

    def check_cert(self, network_pem, pem):
        """Fields of a member certificate issued by network.crt itself (strict verify, no CApath, no system store)."""
        with self.temp(network_pem) as anchor, self.temp(pem) as path:
            self.run('verify', '-CAfile', anchor, '-no-CApath', '-no-CAstore', '-x509_strict', path)
        fields, network = self.cert_fields(pem), self.cert_fields(network_pem)
        if fields['issuer'] != 'CN=' + NETWORK or network['name'] != NETWORK or not member_name(fields['name']):
            raise PeerError('The certificate was not issued by this network.')
        return fields

    def public_key(self, pem):
        with self.temp(pem) as path:
            return self.run('x509', '-in', path, '-noout', '-pubkey').decode('ascii')

    def key_public(self, key_path):
        return self.run('pkey', '-in', key_path, '-pubout').decode('ascii')

    def sign(self, key_path, data, passphrase=None):
        """Base64 ECDSA-SHA256 signature; an encrypted key's passphrase goes through stdin."""
        with self.temp(data) as path:
            if passphrase is None:
                raw = self.run('dgst', '-sha256', '-sign', key_path, path)
            else:
                raw = self.run('dgst', '-sha256', '-sign', key_path, '-passin', 'stdin', path,
                               stdin=passphrase.encode() + b'\n')
        return base64.b64encode(raw).decode('ascii')

    def verify(self, public_pem, data, signature):
        try:
            raw = base64.b64decode(signature, validate=True)
        except (ValueError, TypeError):
            return False
        with self.temp(public_pem) as key, self.temp(data) as path, self.temp(raw) as sig:
            try:
                self.run('dgst', '-sha256', '-verify', key, '-signature', sig, path)
            except PeerError:
                return False
        return True
