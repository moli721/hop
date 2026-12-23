"""The address a request is recorded under."""
import unittest
from email.message import Message
from types import SimpleNamespace

from hop.client_address import client_ip


class ClientAddressTest(unittest.TestCase):
    def test_proxy_headers_count_only_from_a_proxy(self):
        for peer, headers, expected in (
            ('172.26.0.1', {'X-Real-IP': '203.0.113.9'}, '203.0.113.9'),
            ('127.0.0.1', {'X-Forwarded-For': '203.0.113.9, 10.0.0.2'}, '203.0.113.9'),
            ('172.26.0.1', {'X-Real-IP': 'nonsense', 'X-Forwarded-For': '2001:db8::1'}, '2001:db8::1'),
            # The proxy adds the address it saw; what comes before that was made up by the visitor.
            ('172.26.0.1', {'X-Forwarded-For': '198.51.100.1, 203.0.113.9'}, '203.0.113.9'),
            ('172.26.0.1', {'X-Forwarded-For': '8.8.8.8, 203.0.113.9, 172.18.0.1'}, '203.0.113.9'),
            ('172.26.0.1', {}, '172.26.0.1'),
            ('8.8.8.8', {'X-Real-IP': '203.0.113.9'}, '8.8.8.8'),
        ):
            with self.subTest(peer=peer, headers=headers):
                sent = Message()
                for name, value in headers.items():
                    sent[name] = value
                handler = SimpleNamespace(client_address=(peer, 40000), headers=sent)
                self.assertEqual(client_ip(handler), expected)


if __name__ == '__main__':
    unittest.main()
