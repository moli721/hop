"""Unit and HTTP integration tests for node auto-renew with 24h grace period."""
from __future__ import annotations

import datetime
import json
import secrets
import sqlite3
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from contextlib import closing
from http.cookiejar import CookieJar
from pathlib import Path

from hop.errors import Problem
from hop.nodes.renewal import (
    BEIJING_TZ, add_months_date, compute_auto_renew_date, infer_price_months, resolve_renew_months,
    validate_auto_renew, validate_renew_cycle,
)
from hop.schema import SCHEMA
from hop.server import HopServer


def bj_ts(year: int, month: int, day: int, hour: int = 0, minute: int = 0, second: int = 0) -> int:
    """Build a Unix timestamp from Beijing time (UTC+8)."""
    return int(datetime.datetime(year, month, day, hour, minute, second, tzinfo=BEIJING_TZ).timestamp())


class AutoRenewPureTests(unittest.TestCase):
    """Pure function tests for billing-cycle parsing, month math, and grace window."""

    def test_infer_price_months(self) -> None:
        self.assertEqual(infer_price_months('€8.17 / 月'), 1)
        self.assertEqual(infer_price_months('$5/mo'), 1)
        self.assertEqual(infer_price_months('¥99 / 季'), 3)
        self.assertEqual(infer_price_months('¥180 / 半年'), 6)
        self.assertEqual(infer_price_months('$35 / 年'), 12)
        self.assertEqual(infer_price_months('$60 / 2年'), 24)
        self.assertEqual(infer_price_months('$88 / 3年'), 36)
        self.assertIsNone(infer_price_months('免费'))
        self.assertIsNone(infer_price_months('¥500 一次性'))
        self.assertIsNone(infer_price_months(''))

    def test_resolve_renew_months(self) -> None:
        self.assertEqual(resolve_renew_months('', '$35 / 年'), 12)
        self.assertEqual(resolve_renew_months('quarterly', '$35 / 年'), 3)
        self.assertEqual(resolve_renew_months('', ''), 1)
        self.assertEqual(resolve_renew_months('', '免费'), 1)
        self.assertEqual(resolve_renew_months('biennial', '¥10 / 月'), 24)

    def test_validate_helpers(self) -> None:
        self.assertFalse(validate_auto_renew(None))
        self.assertTrue(validate_auto_renew(True))
        with self.assertRaises(Problem):
            validate_auto_renew('yes')
        self.assertEqual(validate_renew_cycle(None), '')
        self.assertEqual(validate_renew_cycle('auto'), '')
        self.assertEqual(validate_renew_cycle('ANNUAL'), 'annual')
        with self.assertRaises(Problem):
            validate_renew_cycle('weekly')

    def test_add_months_date_end_of_month(self) -> None:
        self.assertEqual(add_months_date(datetime.date(2026, 12, 24), 1), datetime.date(2027, 1, 24))
        self.assertEqual(add_months_date(datetime.date(2026, 1, 31), 1), datetime.date(2026, 2, 28))
        self.assertEqual(add_months_date(datetime.date(2028, 1, 31), 1), datetime.date(2028, 2, 29))
        self.assertEqual(add_months_date(datetime.date(2026, 1, 31), 2), datetime.date(2026, 3, 31))

    def test_compute_auto_renew_grace_boundaries(self) -> None:
        exp = '2026-12-24'
        # Expiry day itself (up to 23:59:59 CST): must NOT renew
        self.assertIsNone(compute_auto_renew_date(exp, True, '', '€8.17 / 月', bj_ts(2026, 12, 24, 23, 59, 59)))
        # Grace window start & end (2026-12-25 00:00:00 ~ 23:59:59 CST): must NOT renew
        self.assertIsNone(compute_auto_renew_date(exp, True, '', '€8.17 / 月', bj_ts(2026, 12, 25, 0, 0, 0)))
        self.assertIsNone(compute_auto_renew_date(exp, True, '', '€8.17 / 月', bj_ts(2026, 12, 25, 23, 59, 59)))
        # Immediately after 24h grace (2026-12-26 00:00:00 CST): triggers renewal!
        self.assertEqual(
            compute_auto_renew_date(exp, True, '', '€8.17 / 月', bj_ts(2026, 12, 26, 0, 0, 0)),
            '2027-01-24',
        )
        # Explicit annual cycle overrides monthly price
        self.assertEqual(
            compute_auto_renew_date(exp, True, 'annual', '€8.17 / 月', bj_ts(2026, 12, 26, 8, 0, 0)),
            '2027-12-24',
        )
        # Multi-cycle catch-up preserves original billing day (31st)
        self.assertEqual(
            compute_auto_renew_date('2026-01-31', True, 'monthly', '', bj_ts(2026, 3, 20, 12, 0, 0)),
            '2026-03-31',
        )
        # Disabled / permanent / empty never trigger
        self.assertIsNone(compute_auto_renew_date(exp, False, 'monthly', '', bj_ts(2026, 12, 30, 0, 0, 0)))
        self.assertIsNone(compute_auto_renew_date('permanent', True, 'monthly', '', bj_ts(2026, 12, 30, 0, 0, 0)))
        self.assertIsNone(compute_auto_renew_date('', True, 'monthly', '', bj_ts(2026, 12, 30, 0, 0, 0)))


class AutoRenewIntegrationTests(unittest.TestCase):
    """HTTP + SQLite integration tests for preset, edit, heartbeat auto-renew, and public isolation."""

    def test_end_to_end_auto_renew_and_public_privacy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'renew.sqlite3'
            admin_pw = 'RenewTestPass123!'
            # Verify migration from legacy schema without auto_renew columns
            with closing(sqlite3.connect(db)) as old, old:
                old.executescript(SCHEMA)

            with HopServer(('127.0.0.1', 0), db, None, 'http://127.0.0.1', admin_password=admin_pw) as srv:
                base = f'http://127.0.0.1:{srv.server_port}'
                srv.public_url = base
                t = threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True)
                t.start()
                try:
                    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))

                    def req(path: str, body: dict | None = None, bearer: str | None = None, status: int = 200) -> dict:
                        headers = {'Origin': base} if body is not None and bearer is None else {}
                        if bearer is not None:
                            headers['Authorization'] = 'Bearer ' + bearer
                        if body is not None:
                            headers['Content-Type'] = 'application/json'
                        r = urllib.request.Request(base + path, None if body is None else json.dumps(body).encode(), headers)
                        try:
                            resp = opener.open(r, timeout=5)
                        except urllib.error.HTTPError as ex:
                            resp = ex
                        with resp as fh:
                            data = json.loads(fh.read())
                            self.assertEqual(fh.code, status, (path, fh.code, data))
                            return data

                    req('/api/admin/session', {'username': 'admin', 'password': admin_pw})

                    bj_today = datetime.datetime.now(BEIJING_TZ).date()
                    yesterday = (bj_today - datetime.timedelta(days=1)).isoformat()
                    two_days_ago = (bj_today - datetime.timedelta(days=2)).isoformat()
                    expected_next = add_months_date(bj_today - datetime.timedelta(days=2), 1).isoformat()

                    # 1. One-click enrollment preset carries auto_renew & renew_cycle
                    en = req('/api/admin/enrollments', {'auto_publish': True})
                    tok = en['token']
                    req('/api/admin/enrollments/preset', {
                        'token': tok,
                        'auto_publish': True,
                        'name': 'GraceNode',
                        'provider': 'TestHost',
                        'price': '€8.17 / 月',
                        'expires_at': yesterday,
                        'auto_renew': True,
                        'renew_cycle': '',
                    })
                    reg = req('/api/agent/enroll', {'token': tok, 'hostname': 'grace-vps'})
                    nid1, atok1 = reg['id'], reg['token']

                    # Heartbeat during 24h grace window (yesterday) must NOT roll forward
                    req('/api/agent/heartbeat', {'hostname': 'grace-vps', 'os': 'Linux', 'agent_version': '2.8.0'}, atok1)
                    admin_nodes = {n['id']: n for n in req('/api/admin/nodes')['nodes']}
                    n1 = admin_nodes[nid1]
                    self.assertEqual(n1['expires_at'], yesterday)
                    self.assertTrue(n1['auto_renew'])
                    self.assertEqual(n1['renew_cycle'], '')
                    self.assertEqual(n1['renew_months'], 1)
                    self.assertIsNone(n1['last_auto_renew_at'])

                    # Public API must NOT expose expiry or auto_renew fields
                    pub_nodes = {n['id']: n for n in req('/api/nodes')['nodes']}
                    self.assertIn(nid1, pub_nodes)
                    for secret_key in ('expires_at', 'auto_renew', 'renew_cycle', 'renew_months', 'last_auto_renew_at'):
                        self.assertNotIn(secret_key, pub_nodes[nid1])

                    # 2. Past 24h grace window (2 days ago) + online heartbeat -> auto-renews!
                    req(f'/api/admin/nodes/{nid1}/edit', {
                        'name': 'GraceNode',
                        'price': '€8.17 / 月',
                        'expires_at': two_days_ago,
                        'auto_renew': True,
                        'renew_cycle': '',
                    })
                    req('/api/agent/heartbeat', {'hostname': 'grace-vps', 'os': 'Linux', 'agent_version': '2.8.0'}, atok1)
                    n1_after = next(n for n in req('/api/admin/nodes')['nodes'] if n['id'] == nid1)
                    self.assertEqual(n1_after['expires_at'], expected_next)
                    self.assertIsNotNone(n1_after['last_auto_renew_at'])
                    pub_after = next(n for n in req('/api/nodes')['nodes'] if n['id'] == nid1)
                    self.assertNotIn('expires_at', pub_after)
                    events = req('/api/admin/audit')['events']
                    self.assertTrue(any(e['action'] == 'auto_renew' and e['node_id'] == nid1 for e in events))

                    # 3. Node with auto_renew=False past grace must NOT renew on heartbeat
                    req(f'/api/admin/nodes/{nid1}/edit', {
                        'name': 'GraceNode',
                        'price': '€8.17 / 月',
                        'expires_at': two_days_ago,
                        'auto_renew': False,
                        'renew_cycle': '',
                    })
                    req('/api/agent/heartbeat', {'hostname': 'grace-vps', 'os': 'Linux', 'agent_version': '2.8.0'}, atok1)
                    n1_no = next(n for n in req('/api/admin/nodes')['nodes'] if n['id'] == nid1)
                    self.assertEqual(n1_no['expires_at'], two_days_ago)
                    self.assertFalse(n1_no['auto_renew'])

                    # 4. Switching expires_at to permanent automatically clears auto_renew
                    req(f'/api/admin/nodes/{nid1}/edit', {
                        'name': 'GraceNode',
                        'expires_at': 'permanent',
                        'auto_renew': True,
                        'renew_cycle': 'annual',
                    })
                    n1_perm = next(n for n in req('/api/admin/nodes')['nodes'] if n['id'] == nid1)
                    self.assertEqual(n1_perm['expires_at'], 'permanent')
                    self.assertFalse(n1_perm['auto_renew'])
                    self.assertEqual(n1_perm['renew_cycle'], '')
                finally:
                    srv.shutdown()
                    t.join(5)


if __name__ == '__main__':
    unittest.main()
