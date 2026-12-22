"""client.prompt: 'unreachable' only while the prompt has not left this machine (connection, handshake, identity);
any failure once the request line is being written is 'failed', so the pick never sends the chat to a second member
after bytes left (section 18.5)."""
import ssl
import unittest
from unittest.mock import MagicMock, patch

import peer_fixture   # noqa: F401  (puts the project on sys.path)
from peernode import client


class ClassifyTests(unittest.TestCase):
    def prompt(self, handshake=None, identity=('bob', 'fp'), write=None):
        node = MagicMock()
        node.name = 'alice'
        address = {'bob': {'host': '127.0.0.1', 'port': 1, 'mode': 'public'}}
        with patch.object(client.store, 'addresses', return_value=address), \
                patch.object(client.store, 'revoked', return_value=set()), \
                patch.object(client.socket, 'create_connection', return_value=MagicMock()), \
                patch.object(client, 'client_context'), \
                patch.object(client, 'handshake', side_effect=handshake), \
                patch.object(client, 'peer_identity', return_value=identity), \
                patch.object(client, 'write_all', side_effect=write), \
                patch.object(client, '_relay', return_value='ok'):
            return client.prompt(node, 'bob', 'secret', lambda chunk: None)

    def test_before_the_request_is_written_the_member_was_not_reached(self):
        self.assertEqual(self.prompt(handshake=ssl.SSLError('handshake')), client.UNREACHABLE)
        self.assertEqual(self.prompt(identity=('mallory', 'fp')), client.UNREACHABLE)
        self.assertEqual(self.prompt(identity=None), client.UNREACHABLE)

    def test_a_failure_while_writing_the_request_is_failed_not_unreachable(self):
        self.assertEqual(self.prompt(write=OSError('reset')), 'failed')
        self.assertEqual(self.prompt(write=TimeoutError()), 'failed')
        self.assertEqual(self.prompt(), 'ok')


if __name__ == '__main__':
    unittest.main()
