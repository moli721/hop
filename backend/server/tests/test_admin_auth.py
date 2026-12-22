"""Unit & integration tests for username/password auth, account center, and CLI reset."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path

from hop import server
from hop.accounts import LOGIN_GLOBAL_MAX_ATTEMPTS, LOGIN_RATE_MAX_ATTEMPTS, verify_password


class AdminAuthAccountTests(unittest.TestCase):
    """Verify automatic admin initialization, login protection, account center, and CLI reset."""

    def test_auto_init_account_center_and_cli_reset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / 'auth.sqlite3'
            with server.HopServer(('127.0.0.1', 0), db, None, 'http://127.0.0.1', auto_seed_cn=False) as srv:
                url = f'http://127.0.0.1:{srv.server_port}'
                srv.public_url = url
                self.assertIsNotNone(srv.initial_credentials)
                init_user, init_pw = srv.initial_credentials  # type: ignore[misc]
                self.assertEqual(init_user, 'admin')
                self.assertEqual(len(init_pw), 16)
                self.assertTrue(any(c.isupper() for c in init_pw))
                self.assertTrue(any(c.islower() for c in init_pw))
                self.assertTrue(any(c.isdigit() for c in init_pw))
                self.assertFalse(any(c in '0O1lI' for c in init_pw))

                th = threading.Thread(target=srv.serve_forever, args=(0.01,), daemon=True)
                th.start()
                try:
                    def make_client():
                        jar = CookieJar()
                        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

                        def req(path: str, body=None, *, origin: str | None = url, headers: dict[str, str] | None = None):
                            h = dict(headers or {})
                            if body is not None:
                                h['Content-Type'] = 'application/json'
                                if origin:
                                    h['Origin'] = origin
                            request = urllib.request.Request(
                                url + path,
                                None if body is None else json.dumps(body).encode('utf-8'),
                                h,
                            )
                            try:
                                resp = opener.open(request, timeout=5)
                            except urllib.error.HTTPError as ex:
                                resp = ex
                            with resp as r:
                                return r.code, json.loads(r.read().decode('utf-8'))

                        return req

                    c1 = make_client()
                    c2 = make_client()

                    # Production mode (admin=None) must reject any Bearer admin key.
                    code, _ = c1('/api/admin/nodes', headers={'Authorization': 'Bearer ' + ('A' * 43)})
                    self.assertEqual(code, 401)

                    # Legacy key-only login body must fail.
                    code, _ = c1('/api/admin/session', {'key': init_pw})
                    self.assertEqual(code, 401)

                    # Valid login succeeds and marks must_change_password=True on first random password.
                    code, data = c1('/api/admin/session', {'username': 'admin', 'password': init_pw})
                    self.assertEqual(code, 200)
                    self.assertTrue(data['ok'])
                    self.assertEqual(data['account']['username'], 'admin')
                    self.assertTrue(data['account']['must_change_password'])

                    # Second browser session logs in too.
                    code, _ = c2('/api/admin/session', {'username': 'admin', 'password': init_pw})
                    self.assertEqual(code, 200)

                    code, acc_data = c1('/api/admin/account')
                    self.assertEqual(code, 200)
                    self.assertEqual(len(acc_data['sessions']), 2)
                    self.assertEqual(sum(1 for s in acc_data['sessions'] if s['is_current']), 1)
                    self.assertIn('reset-password', acc_data['reset_command'])

                    # Update display_name without password; update username requires current password.
                    code, prof = c1('/api/admin/account/profile', {'display_name': '库米站长'})
                    self.assertEqual(code, 200)
                    self.assertEqual(prof['account']['display_name'], '库米站长')

                    code, _ = c1('/api/admin/account/profile', {'username': 'ops_admin', 'current_password': 'wrong'})
                    self.assertEqual(code, 401)
                    code, prof = c1('/api/admin/account/profile', {'username': 'ops_admin', 'current_password': init_pw})
                    self.assertEqual(code, 200)
                    self.assertEqual(prof['account']['username'], 'ops_admin')

                    # Change password rotates c1 session, clears must_change_password, revokes c2.
                    new_pw = 'MyStrongPass#2026'
                    code, _ = c1('/api/admin/account/password', {'current_password': 'bad', 'new_password': new_pw})
                    self.assertEqual(code, 401)
                    code, pw_res = c1('/api/admin/account/password', {'current_password': init_pw, 'new_password': new_pw})
                    self.assertEqual(code, 200)
                    self.assertFalse(pw_res['account']['must_change_password'])
                    # c1 stays authenticated; c2 was revoked.
                    self.assertEqual(c1('/api/admin/session')[0], 200)
                    self.assertEqual(c2('/api/admin/session')[0], 401)

                    # One-click random password reset in account center.
                    code, rst = c1('/api/admin/account/reset-password', {'current_password': new_pw})
                    self.assertEqual(code, 200)
                    rand_pw = rst['new_password']
                    self.assertEqual(len(rand_pw), 16)
                    self.assertNotEqual(rand_pw, new_pw)
                    # c2 can log in with the new username + generated password, not the old password.
                    self.assertEqual(c2('/api/admin/session', {'username': 'ops_admin', 'password': new_pw})[0], 401)
                    self.assertEqual(c2('/api/admin/session', {'username': 'ops_admin', 'password': rand_pw})[0], 200)

                    # Revoke other sessions from c1 kicks out c2.
                    code, rev = c1('/api/admin/account/sessions/revoke-others', {})
                    self.assertEqual(code, 200)
                    self.assertEqual(rev['removed'], 1)
                    self.assertEqual(c2('/api/admin/session')[0], 401)
                    self.assertEqual(c1('/api/admin/session')[0], 200)

                    # Login rate limit triggers 429 after max failures.
                    c3 = make_client()
                    codes = []
                    for _ in range(LOGIN_RATE_MAX_ATTEMPTS + 1):
                        codes.append(c3('/api/admin/session', {'username': 'ops_admin', 'password': 'nope'})[0])
                    self.assertIn(429, codes)

                    # Distributed multi-IP brute-force hits global rate guard even when each IP tries < per-IP limit.
                    dist_codes = []
                    for idx in range(LOGIN_GLOBAL_MAX_ATTEMPTS):
                        fake_ip = f'198.51.100.{(idx % 200) + 1}'
                        dist_codes.append(
                            c3(
                                '/api/admin/session',
                                {'username': 'ops_admin', 'password': 'wrong'},
                                headers={'X-Real-IP': fake_ip},
                            )[0]
                        )
                    self.assertIn(429, dist_codes)

                    # Audit log captures login & sampled login_failed with target_name and source IP detail.
                    audit_code, audit_data = c1('/api/admin/audit')
                    self.assertEqual(audit_code, 200)
                    actions = [e['action'] for e in audit_data['events']]
                    self.assertIn('login', actions)
                    self.assertIn('login_failed', actions)
                    fail_ev = next(e for e in audit_data['events'] if e['action'] == 'login_failed')
                    self.assertEqual(fail_ev['target_name'], 'ops_admin')
                    self.assertIn('来源 IP', fail_ev['detail'])
                finally:
                    srv.shutdown()
                    th.join(5)

            # CLI reset-password resets to a fresh random password & revokes all sessions.
            proc = subprocess.run(
                [sys.executable, '-m', 'hop', 'reset-password', '--db', str(db), '--username', 'admin', '--json'],
                capture_output=True,
                text=True,
                timeout=15,
                check=True,
            )
            cli_out = json.loads(proc.stdout)
            self.assertEqual(cli_out['username'], 'admin')
            self.assertEqual(len(cli_out['password']), 16)

            # Restarting server must NOT overwrite existing admin account.
            with server.HopServer(('127.0.0.1', 0), db, None, 'http://127.0.0.1', auto_seed_cn=False) as srv2:
                self.assertIsNone(srv2.initial_credentials)
                with srv2.connection() as conn:
                    row = conn.execute('SELECT username, password_hash FROM admin_accounts WHERE id=1').fetchone()
                    self.assertEqual(row['username'], 'admin')
                    self.assertTrue(verify_password(cli_out['password'], row['password_hash']))
                    self.assertEqual(conn.execute('SELECT count(*) FROM admin_sessions').fetchone()[0], 0)


if __name__ == '__main__':
    unittest.main()
