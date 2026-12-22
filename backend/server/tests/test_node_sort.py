"""Unit and HTTP integration tests for persisted auto & manual node sorting."""

from __future__ import annotations

import http.cookiejar
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

from hop import server
from hop.accounts import digest
from hop.nodes.sorting import parse_price_monthly_cny
from hop.schema import next_node_id


class NodeSortTests(unittest.TestCase):
    """Verify auto/manual sorting, persistence, public sync, and validation."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, 'sort.sqlite3')
        self.admin_pw = 'SortPass#2026!'
        self.srv = server.HopServer(
            ('127.0.0.1', 0),
            self.db_path,
            None,
            'http://127.0.0.1',
            admin_password=self.admin_pw,
            auto_seed_cn=False,
        )
        self.base = f'http://127.0.0.1:{self.srv.server_address[1]}'
        self.srv.public_url = self.base
        self.thread = threading.Thread(target=self.srv.serve_forever, args=(0.01,), daemon=True)
        self.thread.start()
        self.cj = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cj))
        status, _ = self.req('POST', '/api/admin/session', {'username': 'admin', 'password': self.admin_pw})
        self.assertEqual(status, 200)

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self.tmpdir.cleanup()

    def req(
        self,
        method: str,
        path: str,
        body: dict[str, object] | None = None,
    ) -> tuple[int, dict[str, object]]:
        data = None if body is None else json.dumps(body).encode('utf-8')
        headers: dict[str, str] = {}
        if data is not None:
            headers['Content-Type'] = 'application/json'
            headers['Origin'] = self.base
        r = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with self.opener.open(r, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode('utf-8'))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode('utf-8'))

    def _seed_nodes(self) -> dict[str, int]:
        """Insert 4 published nodes with varied groups, prices, expiry dates, and statuses."""
        specs = [
            ('us2', '喵喵2', '喵喵', 'US', '美国', '免费', '', True),
            ('es1', 'Jcloud-ES', 'Jcloud', 'ES', '西班牙', '€8.17 / 月', '2026-12-24', True),
            ('de1', 'ShanDun-DE', 'ShanDun', 'DE', '德国', '$3 / 月', '2027-01-07', False),
            ('us1', '喵喵', '喵喵', 'US', '美国', '¥120 / 年', 'permanent', True),
        ]
        ids: dict[str, int] = {}
        now = int(time.time())
        with self.srv.connection() as c:
            for key, name, provider, loc, grp, price, exp, online in specs:
                nid = next_node_id(c)
                last_seen = now if online else now - 600
                c.execute(
                    'INSERT INTO nodes(id,name,provider,location,specs,price,expires_at,'
                    'group_name,group_manual,published,agent_hash,last_seen) '
                    'VALUES (?,?,?,?,?,?,?,?,?,1,?,?)',
                    (nid, name, provider, loc, '1C/1G', price, exp, grp, 1, digest(f'tok-{nid}'), last_seen),
                )
                ids[key] = nid
        return ids

    def test_price_parser_normalizes_currencies_and_periods(self) -> None:
        self.assertEqual(parse_price_monthly_cny('免费'), 0.0)
        self.assertEqual(parse_price_monthly_cny('free'), 0.0)
        self.assertIsNone(parse_price_monthly_cny(''))
        # ¥120 / 年 = ¥10 / 月 < $3 / 月 (~¥21.6) < €8.17 / 月 (~¥63.7)
        p_yr = parse_price_monthly_cny('¥120 / 年')
        p_usd = parse_price_monthly_cny('$3 / 月')
        p_eur = parse_price_monthly_cny('€8.17 / 月')
        assert p_yr is not None and p_usd is not None and p_eur is not None
        self.assertLess(p_yr, p_usd)
        self.assertLess(p_usd, p_eur)

    def test_auto_sort_modes_and_public_sync(self) -> None:
        ids = self._seed_nodes()

        # Default config: auto / group_region / asc; 喵喵 sorts before 喵喵2 via natural key
        st, admin_res = self.req('GET', '/api/admin/nodes')
        self.assertEqual(st, 200)
        self.assertEqual(admin_res['node_sort'], {'mode': 'auto', 'by': 'group_region', 'dir': 'asc'})
        st_pub, pub_res = self.req('GET', '/api/nodes')
        self.assertEqual(st_pub, 200)
        self.assertEqual([n['id'] for n in pub_res['nodes']], [n['id'] for n in admin_res['nodes']])
        # Public API exposes group_name for filtering, without leaking private admin fields
        for n in pub_res['nodes']:
            self.assertIn('group_name', n)
            self.assertNotIn('auto_renew', n)
            self.assertNotIn('hostname', n)
        # Within 美国 group, 喵喵 comes before 喵喵2
        us_order = [n['id'] for n in pub_res['nodes'] if n['group_name'] == '美国']
        self.assertEqual(us_order, [ids['us1'], ids['us2']])

        # Price ascending: 免费 (us2) -> ¥120/年 (us1) -> $3/月 (de1) -> €8.17/月 (es1)
        st, res = self.req('POST', '/api/admin/nodes/sort', {'mode': 'auto', 'by': 'price', 'dir': 'asc'})
        self.assertEqual(st, 200)
        self.assertEqual(res['order'], [ids['us2'], ids['us1'], ids['de1'], ids['es1']])
        _, pub_res = self.req('GET', '/api/nodes')
        self.assertEqual([n['id'] for n in pub_res['nodes']], [ids['us2'], ids['us1'], ids['de1'], ids['es1']])

        # Expiry ascending: earliest date (es1) -> later date (de1) -> permanent (us1) -> empty (us2)
        st, res = self.req('POST', '/api/admin/nodes/sort', {'mode': 'auto', 'by': 'expires_at', 'dir': 'asc'})
        self.assertEqual(st, 200)
        self.assertEqual(res['order'], [ids['es1'], ids['de1'], ids['us1'], ids['us2']])

        # Expiry descending: permanent (us1) -> latest date (de1) -> earliest date (es1) -> empty still last (us2)
        st, res = self.req('POST', '/api/admin/nodes/sort', {'mode': 'auto', 'by': 'expires_at', 'dir': 'desc'})
        self.assertEqual(st, 200)
        self.assertEqual(res['order'], [ids['us1'], ids['de1'], ids['es1'], ids['us2']])

        # Status ascending: online first (sorted naturally by name), offline last (de1)
        st, res = self.req('POST', '/api/admin/nodes/sort', {'mode': 'auto', 'by': 'status', 'dir': 'asc'})
        self.assertEqual(st, 200)
        self.assertEqual(res['order'][-1], ids['de1'])

    def test_manual_sort_snapshot_reorder_and_new_node_append(self) -> None:
        ids = self._seed_nodes()
        # Start from auto name asc
        self.req('POST', '/api/admin/nodes/sort', {'mode': 'auto', 'by': 'name', 'dir': 'asc'})
        _, before = self.req('GET', '/api/admin/nodes')
        before_ids = [n['id'] for n in before['nodes']]

        # Switching to manual without explicit order freezes current visual order
        st, switched = self.req('POST', '/api/admin/nodes/sort', {'mode': 'manual'})
        self.assertEqual(st, 200)
        self.assertEqual(switched['order'], before_ids)

        # Explicitly reorder to custom sequence and verify both admin and public match
        custom = [ids['es1'], ids['us1'], ids['de1'], ids['us2']]
        st, saved = self.req('POST', '/api/admin/nodes/sort', {'mode': 'manual', 'order': custom})
        self.assertEqual(st, 200)
        self.assertEqual(saved['order'], custom)
        _, pub_res = self.req('GET', '/api/nodes')
        self.assertEqual([n['id'] for n in pub_res['nodes']], custom)

        # Partial order array appends remaining nodes without dropping them
        st, partial = self.req('POST', '/api/admin/nodes/sort', {'mode': 'manual', 'order': [ids['de1'], ids['us2']]})
        self.assertEqual(st, 200)
        self.assertEqual(partial['order'], [ids['de1'], ids['us2'], ids['es1'], ids['us1']])

        # Newly created node appends at the tail of manual order instead of jumping to index 0
        st, created = self.req('POST', '/api/admin/nodes', {'name': 'New-JP', 'location': 'JP', 'provider': 'Vultr'})
        self.assertEqual(st, 201)
        _, after_create = self.req('GET', '/api/admin/nodes')
        self.assertEqual([n['id'] for n in after_create['nodes']], [ids['de1'], ids['us2'], ids['es1'], ids['us1'], created['id']])

    def test_validation_rejects_bad_payloads(self) -> None:
        st, _ = self.req('POST', '/api/admin/nodes/sort', {'mode': 'bogus'})
        self.assertEqual(st, 400)
        st, _ = self.req('POST', '/api/admin/nodes/sort', {'mode': 'auto', 'by': 'hack'})
        self.assertEqual(st, 400)
        st, _ = self.req('POST', '/api/admin/nodes/sort', {'mode': 'manual', 'order': ['1']})
        self.assertEqual(st, 400)


if __name__ == '__main__':
    unittest.main()
