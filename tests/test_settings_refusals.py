"""Settings view refusals: the key machine joins only its own network, paths with shell characters are never put in a
copied command, pasted ranges are never echoed, a re-key checks its numbers before signing and keeps the Signed line,
a send or a read on an unready folder answers plainly, one change at a time, the page's own plain words."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
import re
import unittest
from unittest.mock import patch

import peer_fixture as fixture
from settings_fixture import Page, no_service
from test_settings import run_copied
from peernode import chat, identity, node as nodes, settings_page, setup
from peernode.crypto import PeerError
from peernode.service import allow_ranges


def terminal(cli, *argv, answers=('yes',)):
    with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err, \
            patch('getpass.getpass', return_value=fixture.PASSPHRASE), \
            patch('builtins.input', side_effect=list(answers)):
        code = cli.main([str(part) for part in argv])
    return code, out.getvalue(), err.getvalue()


class SettingsRefusalTests(unittest.TestCase):
    def setUp(self):
        self.net = fixture.Network(self)
        self.runner = no_service(self, self.net.base)
        self.cli = fixture.cli()

    def keyholder_request(self):
        """The key machine with its own member key, and a certificate for that key signed by another network."""
        identity.member_init(self.net.owner, self.net.owner_tool, 'keyholder')
        config = nodes.read_config(self.net.owner)
        config.update(name='keyholder', seeds=[], follow=[], share=None)
        nodes.write_config(self.net.owner, config)
        other = fixture.Network(self)
        foreign, _ = identity.register(other.owner, other.owner_tool, self.net.owner / identity.NODE_CSR, 'keyholder',
                                       fixture.PASSPHRASE)
        return other, foreign

    def test_the_key_machine_never_joins_another_network_or_replaces_its_network_certificate(self):
        other, foreign = self.keyholder_request()
        anchor = (self.net.owner / identity.NETWORK_CRT).read_bytes()
        code, _, err = terminal(self.cli, '--folder', self.net.owner, 'join', foreign, other.owner / identity.NETWORK_CRT,
                                '--network-fingerprint', other.fingerprint)
        self.assertEqual(code, 2)
        self.assertIn('joins only that network', err)
        status, answer = Page(self, self.net.owner).post('join', {'certificate': foreign.read_text(),
                                                                  'networkCertificate': other.network_pem,
                                                                  'fingerprint': other.fingerprint})
        self.assertEqual(status, 400)
        self.assertIn('joins only that network', answer['error'])
        self.assertEqual((self.net.owner / identity.NETWORK_CRT).read_bytes(), anchor)
        self.assertFalse((self.net.owner / identity.NODE_CRT).exists())
        own, _ = identity.register(self.net.owner, self.net.owner_tool, self.net.owner / identity.NODE_CSR, 'keyholder',
                                   fixture.PASSPHRASE)
        status, answer = Page(self, self.net.owner).post('join', {'certificate': own.read_text(),
                                                                  'networkCertificate': self.net.network_pem,
                                                                  'fingerprint': self.net.fingerprint})
        self.assertEqual(status, 200, answer)   # Its own network, pasted from another copy: joined, anchor unchanged.
        self.assertEqual((self.net.owner / identity.NETWORK_CRT).read_bytes(), anchor)



if __name__ == '__main__':
    unittest.main()
