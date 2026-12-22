"""Exercise the private bridge wire format without a network connection."""

from __future__ import annotations

import io
import json
import unittest
from unittest.mock import patch

from hop.forwarding.bridge import ForwarderBridgeClient, ForwarderBridgeError


class ForwarderClientTests(unittest.TestCase):
    def setUp(self) -> None:
        self.origin = 'https://forward.example.test'
        self.client = ForwarderBridgeClient('http://localhost', 'test-secret', self.origin)

    def test_wire_contract_and_cache_invalidation(self) -> None:
        payload = {'name': '机器'}
        external = {'base_url': self.origin, **payload}
        settings = {'events': {'daily': True}}
        telegram = {'bot_token': 'test-token', 'chat_id': -100123}
        cases = [
            (self.client.create_auto_enroll_ticket, (payload,), 'POST', '/enroll/ticket',
             {'auto_detect': True, **external}, 5),
            (self.client.update_enroll_ticket, ('a/b', payload), 'PUT', '/enroll/ticket/a%2Fb', external, 5),
            (self.client.get_enroll_ticket, ('a/b',), 'GET', '/enroll/ticket/a%2Fb', None, 3),
            (self.client.create_node_ssh, (payload,), 'POST', '/nodes', external, 110),
            (self.client.update_node, (12, payload), 'PUT', '/nodes/12', payload, 10),
            (self.client.probe_node, (12,), 'POST', '/nodes/12/probe', None, 45),
            (self.client.install_realm, (12,), 'POST', '/nodes/12/install-realm', None, 45),
            (self.client.get_alerts, (), 'GET', '/alerts', None, 3),
            (self.client.save_alerts, (settings,), 'PUT', '/alerts', settings, 3),
            (self.client.test_alert, (), 'POST', '/alerts/test', None, 15),
            (self.client.sync_telegram, ('test-token', -100123), 'POST', '/alerts/sync-telegram', telegram, 15),
            (self.client.list_audit, (), 'GET', '/audit?limit=200', None, 3),
            (self.client.list_audit, (7,), 'GET', '/audit?limit=7', None, 3),
        ]
        for call, args, method, path, body, timeout in cases:
            with self.subTest(method=method, path=path), patch.object(self.client._opener, 'open') as send:
                self.client.invalidate_cache()
                expected = [{'action': 'route.apply'}] if path.startswith('/audit') else {'ok': True}
                send.side_effect = [io.BytesIO(b'{"nodes":[]}'), io.BytesIO(json.dumps(expected).encode()),
                                    io.BytesIO(b'{"nodes":[]}')]
                self.assertTrue(self.client.list_nodes()['online'])
                self.assertEqual(call(*args), expected)
                request = send.call_args.args[0]
                self.assertEqual((request.method, request.selector), (method, '/api/internal' + path))
                self.assertEqual(json.loads(request.data) if request.data is not None else None, body)
                self.assertEqual(send.call_args.kwargs['timeout'], timeout)
                self.assertTrue(self.client.list_nodes()['online'])
                self.assertEqual(send.call_count, 2 if method == 'GET' else 3)
        self.assertEqual(payload, {'name': '机器'})

    def test_invalid_shapes_and_failed_mutation(self) -> None:
        with patch.object(self.client._opener, 'open') as send:
            send.side_effect = [io.BytesIO(b'{}'), io.BytesIO(b'[null]'), io.BytesIO(b'[]'),
                                io.BytesIO(b'{"nodes":[]}'), TimeoutError(), io.BytesIO(b'{"nodes":[]}')]
            for call in (self.client.list_audit, self.client.list_audit, self.client.get_alerts):
                with self.assertRaises(ForwarderBridgeError) as error:
                    call()
                self.assertEqual(error.exception.status, 502)
            self.assertTrue(self.client.list_nodes()['online'])
            with self.assertRaises(ForwarderBridgeError):
                self.client.probe_node(12)
            self.assertTrue(self.client.list_nodes()['online'])
            self.assertEqual(send.call_count, 6)

    def test_no_configured_origin(self) -> None:
        client = ForwarderBridgeClient('http://localhost', 'test-secret', '')
        with patch.object(client._opener, 'open', return_value=io.BytesIO(b'{}')) as send:
            client.create_auto_enroll_ticket({'name': ''})
            self.assertEqual(json.loads(send.call_args.args[0].data), {'auto_detect': True, 'name': ''})
