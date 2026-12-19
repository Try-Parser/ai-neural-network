"""Peer identity: network key, registration, join, strict certificate check, private folder (DESIGN section 4)."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import peer_fixture as fixture
from peernode import identity
from peernode.crypto import OpenSSL, PeerError, find_openssl, floor_check


class Recorder:
    """Wraps subprocess.run and keeps every argument list."""

    def __init__(self):
        self.calls, self.real = [], subprocess.run

    def __call__(self, argv, *args, **kwargs):
        self.calls.append([str(part) for part in argv])
        return self.real(argv, *args, **kwargs)


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.net = fixture.Network(self)

    def test_network_init_refuses_on_a_sharing_machine_without_the_override(self):
        folder = self.net.base / 'listener'
        identity.prepare_folder(folder)
        tool = OpenSSL(self.net.openssl, folder)
        with self.assertRaises(PeerError):
            identity.network_init(folder, tool, fixture.PASSPHRASE, sharing=True)
        self.assertFalse((folder / identity.NETWORK_KEY).exists())
        identity.network_init(folder, tool, fixture.PASSPHRASE, sharing=True, override=True)
        self.assertTrue((folder / identity.NETWORK_KEY).exists())

    def test_passphrase_required_and_never_on_a_command_line(self):
        folder = self.net.base / 'second'
        identity.prepare_folder(folder)
        tool = OpenSSL(self.net.openssl, folder)
        with self.assertRaises(PeerError):
            identity.network_init(folder, tool, 'short')
        recorder = Recorder()
        with patch('peernode.crypto.subprocess.run', recorder):
            identity.network_init(folder, tool, fixture.PASSPHRASE)
            member = self.net.member('alice', join=False)
            identity.register(folder, tool, member / identity.NODE_CSR, 'alice', fixture.PASSPHRASE)
            tool.sign(folder / identity.NETWORK_KEY, b'data', fixture.PASSPHRASE)
        self.assertTrue(recorder.calls)
        for argv in recorder.calls:
            self.assertFalse(any(fixture.PASSPHRASE in part or part.startswith(('pass:', 'env:')) for part in argv), argv)
        self.assertIn('BEGIN ENCRYPTED PRIVATE KEY', (folder / identity.NETWORK_KEY).read_text())

    def test_register_refuses_taken_bad_and_network_names(self):
        self.net.member('alice')
        csr = self.net.member('carol', join=False) / identity.NODE_CSR
        for name in ('alice', 'Bad_Name', 'peer-network', 'x' * 41):
            with self.subTest(name=name), self.assertRaises(PeerError):
                identity.register(self.net.owner, self.net.owner_tool, csr, name, fixture.PASSPHRASE)

    def test_member_certificate_is_not_a_certificate_authority(self):
        member = self.net.member('alice')
        text = member.tool.run('x509', '-in', member.folder / identity.NODE_CRT, '-noout', '-text').decode()
        self.assertIn('CA:FALSE', text)
        self.assertIn('TLS Web Client Authentication', text)
        self.assertNotIn('CA:TRUE', text)

    def test_join_refuses_a_wrong_network_fingerprint_or_another_key(self):
        folder = self.net.member('carol', join=False)
        tool = OpenSSL(self.net.openssl, folder)
        output, _ = identity.register(self.net.owner, self.net.owner_tool, folder / identity.NODE_CSR, 'carol',
                                      fixture.PASSPHRASE)
        network = self.net.owner / identity.NETWORK_CRT
        with self.assertRaises(PeerError):
            identity.join(folder, tool, output, network, '0' * 64)
        dave = self.net.member('dave', join=False)
        with self.assertRaises(PeerError):
            identity.join(dave, OpenSSL(self.net.openssl, dave), output, network, self.net.fingerprint)
        self.assertEqual(identity.join(folder, tool, output, network, self.net.fingerprint), 'carol')

    def test_strict_verify_refuses_a_foreign_issuer_even_in_the_system_store(self):
        rogue = self.net.base / 'rogue'
        identity.prepare_folder(rogue)
        rogue_tool = OpenSSL(self.net.openssl, rogue)
        identity.network_init(rogue, rogue_tool, fixture.PASSPHRASE)
        folder = self.net.member('mallory', join=False)
        output, _ = identity.register(rogue, rogue_tool, folder / identity.NODE_CSR, 'mallory', fixture.PASSPHRASE)
        with patch.dict(os.environ, {'SSL_CERT_FILE': str(rogue / identity.NETWORK_CRT), 'SSL_CERT_DIR': str(rogue)}):
            with self.assertRaises(PeerError):
                self.net.owner_tool.check_cert(self.net.network_pem, output.read_text())

    def test_init_refuses_a_folder_inside_a_git_work_tree(self):
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / '.git').mkdir()
            with self.assertRaises(PeerError):
                identity.prepare_folder(Path(temp) / 'nested' / 'peer')
            self.assertFalse((Path(temp) / 'nested').exists())

    def test_acl_read_back_with_another_sid_deletes_the_key_and_refuses(self):
        folder = self.net.base / 'windows'
        folder.mkdir()
        key = folder / identity.NODE_KEY
        key.write_text('key')
        mine, other = 'S-1-5-21-1-2-3-1001', 'S-1-5-21-1-2-3-1002'

        def icacls(argv, **_):
            if '/save' in argv:
                Path(argv[3]).write_bytes(('windows\r\nD:PAI(A;OICI;FA;;;%s)(A;OICI;FA;;;%s)' % (mine, other))
                                          .encode('utf-16-le'))
            return subprocess.CompletedProcess(argv, 0, b'', b'')

        with self.assertRaises(PeerError):
            identity.confirm_private(folder, key, mine, run=icacls, windows=True)
        self.assertFalse(key.exists())
        self.assertEqual(identity.foreign_sids(folder, mine, run=icacls), [other])

    def test_rotation_keeps_the_old_key_until_join_accepts_the_new_certificate(self):
        member = self.net.member('alice')
        old = (member.folder / identity.NODE_KEY).read_bytes()
        identity.member_init(member.folder, member.tool, 'alice', rotate=True)
        self.assertEqual((member.folder / identity.NODE_KEY).read_bytes(), old)
        old_fp = identity.issued(self.net.owner)[0]['fingerprint']
        output, row = identity.register(self.net.owner, self.net.owner_tool, member.folder / identity.NODE_CSR,
                                        'alice', fixture.PASSPHRASE, replace=old_fp)
        identity.join(member.folder, member.tool, output, self.net.owner / identity.NETWORK_CRT, self.net.fingerprint)
        self.assertNotEqual((member.folder / identity.NODE_KEY).read_bytes(), old)
        self.assertFalse((member.folder / (identity.NODE_KEY + '.next')).exists())
        self.assertEqual(len(identity.issued(self.net.owner)), 2)

    def test_init_refuses_libressl_or_pre_3_openssl_and_every_command_refuses_old_python(self):
        for version in ('LibreSSL 3.8.2', 'OpenSSL 1.1.1w  11 Sep 2023'):
            fake = lambda argv, **_: subprocess.CompletedProcess(argv, 0, version.encode(), b'')   # noqa: E731
            with self.subTest(version=version), self.assertRaises(PeerError) as caught:
                find_openssl(['openssl-fake'], run=fake)
            self.assertIn(version.split()[1], str(caught.exception))
        good = lambda argv, **_: subprocess.CompletedProcess(argv, 0, b'OpenSSL 3.0.13 30 Jan 2024', b'')   # noqa: E731
        self.assertTrue(find_openssl([self.net.openssl], run=good))
        with self.assertRaises(PeerError):
            floor_check((3, 9, 18), ('OpenSSL 3.0.13', (3, 0, 13, 0, 15)))
        cli = fixture.cli()
        with patch.object(cli, 'floor_check', side_effect=PeerError('Needs Python 3.11+')):
            self.assertEqual(cli.main(['--folder', str(self.net.base / 'x'), 'status']), 2)

    def test_the_default_data_folder_is_per_user(self):
        self.assertEqual(identity.default_folder(), Path.home() / '.peer-node')


if __name__ == '__main__':
    unittest.main()
