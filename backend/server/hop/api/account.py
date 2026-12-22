"""Signing in, sessions and the account page."""
from __future__ import annotations

import hmac
import logging
import sqlite3
import time

from hop.accounts import (
    DUMMY_PASSWORD_HASH, LOGIN_ALERT_COOLDOWN, LOGIN_ALERT_GLOBAL_ATTEMPTS, LOGIN_ALERT_IP_ATTEMPTS,
    LOGIN_GLOBAL_MAX_ATTEMPTS, LOGIN_GLOBAL_WINDOW, LOGIN_RATE_MAX_ATTEMPTS, LOGIN_RATE_WINDOW,
    SESSION_SECONDS, digest, generate_admin_password, hash_password, secret, summarize_user_agent,
    validate_admin_password, validate_admin_username, verify_password,
)
from hop.api.request import Request
from hop.api.routes import route
from hop.audit import audit
from hop.errors import Problem
from hop.forwarding.bridge import ForwarderBridgeError
from hop.forwarding.proxy import is_public_only_host
from hop.nodes.fields import text
from hop.paths import RESET_PASSWORD_COMMAND


class AccountApi(Request):
    def _check_login_rate(self, ip: str) -> None:
        now_m = time.monotonic()
        with self.server.live_lock:
            hist = [ts for ts in self.server.login_failures.get(ip, []) if now_m - ts < LOGIN_RATE_WINDOW]
            self.server.login_failures[ip] = hist
            if len(hist) >= LOGIN_RATE_MAX_ATTEMPTS:
                wait_sec = max(1, int(LOGIN_RATE_WINDOW - (now_m - hist[0])))
                raise Problem(429, f'尝试次数过多，请 {wait_sec} 秒后再试')
            g_hist = [ts for ts in self.server.global_login_failures if now_m - ts < LOGIN_GLOBAL_WINDOW]
            self.server.global_login_failures = g_hist
            if len(g_hist) >= LOGIN_GLOBAL_MAX_ATTEMPTS:
                wait_sec = max(1, int(min(60, LOGIN_GLOBAL_WINDOW - (now_m - g_hist[0]))))
                raise Problem(429, f'系统登录保护已触发，请 {wait_sec} 秒后再试')

    def _record_login_failure(self, ip: str, username: str = '') -> None:
        now_m = time.monotonic()
        should_alert = False
        with self.server.live_lock:
            hist = [ts for ts in self.server.login_failures.get(ip, []) if now_m - ts < LOGIN_RATE_WINDOW]
            hist.append(now_m)
            self.server.login_failures[ip] = hist
            ip_cnt = len(hist)
            if len(self.server.login_failures) > 512:
                stale = [k for k, v in self.server.login_failures.items() if not v or now_m - v[-1] >= LOGIN_RATE_WINDOW]
                for k in stale:
                    self.server.login_failures.pop(k, None)
            g_hist = [ts for ts in self.server.global_login_failures if now_m - ts < LOGIN_GLOBAL_WINDOW]
            g_hist.append(now_m)
            self.server.global_login_failures = g_hist
            g_cnt = len(g_hist)
            if (ip_cnt >= LOGIN_ALERT_IP_ATTEMPTS or g_cnt >= LOGIN_ALERT_GLOBAL_ATTEMPTS) and (
                self.server.last_login_alert_at == 0.0 or now_m - self.server.last_login_alert_at >= LOGIN_ALERT_COOLDOWN
            ):
                self.server.last_login_alert_at = now_m
                should_alert = True
        safe_user = (username or '').strip()[:32]
        if ip_cnt in (1, LOGIN_ALERT_IP_ATTEMPTS, LOGIN_RATE_MAX_ATTEMPTS):
            try:
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    audit(
                        c,
                        'login_failed',
                        target_name=safe_user or 'admin',
                        detail=f'来源 IP {ip} · 近 5 分钟失败 {ip_cnt} 次',
                    )
            except sqlite3.Error:
                pass
        if should_alert:
            self.server.alert_dispatcher.enqueue(
                event_type='admin_login_bruteforce',
                rule_key='',
                node_id=None,
                node_name='',
                title='⚠️ 管理后台连续登录失败告警',
                lines=[
                    f'来源地址：{ip}',
                    f'尝试账号：{safe_user or "未填写"}',
                    f'失败统计：该 IP 近 5 分钟连续失败 {ip_cnt} 次（全局累计 {g_cnt} 次）',
                    '系统已自动启用限流防爆破保护。若非本人操作，请检查管理端口访问情况。',
                ],
                extra={'ip': ip, 'ip_failures': ip_cnt, 'global_failures': g_cnt},
            )

    def _clear_login_failures(self, ip: str) -> None:
        with self.server.live_lock:
            self.server.login_failures.pop(ip, None)

    def _account_summary(self, c: sqlite3.Connection) -> dict:
        row = c.execute(
            'SELECT username,display_name,must_change_password,created_at,updated_at,last_login_at,last_login_ip '
            'FROM admin_accounts WHERE id=1'
        ).fetchone()
        now = int(time.time())
        active_sessions = c.execute('SELECT count(*) FROM admin_sessions WHERE expires>?', (now,)).fetchone()[0]
        if not row:
            return {'username': 'admin', 'display_name': '管理员', 'must_change_password': False, 'active_sessions': active_sessions}
        return {
            'username': row['username'],
            'display_name': row['display_name'] or '管理员',
            'must_change_password': bool(row['must_change_password']),
            'created_at': row['created_at'],
            'updated_at': row['updated_at'],
            'last_login_at': row['last_login_at'],
            'last_login_ip': row['last_login_ip'] or '',
            'active_sessions': active_sessions,
        }

    def _list_sessions(self, c: sqlite3.Connection, current_hash: str | None) -> list[dict]:
        now = int(time.time())
        rows = c.execute(
            'SELECT hash,expires,created_at,ip,user_agent FROM admin_sessions WHERE expires>? ORDER BY created_at DESC, expires DESC',
            (now,),
        ).fetchall()
        out = []
        for idx, r in enumerate(rows, 1):
            out.append({
                'id': idx,
                'is_current': bool(current_hash and hmac.compare_digest(r['hash'], current_hash)),
                'created_at': r['created_at'] or max(0, r['expires'] - SESSION_SECONDS),
                'expires_at': r['expires'],
                'ip': r['ip'] or '—',
                'device': summarize_user_agent(r['user_agent'] or ''),
            })
        return out

    def _rotate_session(self, c: sqlite3.Connection, now: int, *, clear_all: bool = False) -> str:
        token = secret()
        ip = self.client_ip()
        ua = (self.headers.get('User-Agent') or '')[:240]
        if clear_all:
            c.execute('DELETE FROM admin_sessions')
        else:
            c.execute('DELETE FROM admin_sessions WHERE expires<=? OR hash=?', (now, self.session_hash()))
        c.execute(
            'INSERT INTO admin_sessions(hash,expires,created_at,ip,user_agent) VALUES (?,?,?,?,?)',
            (digest(token), now + SESSION_SECONDS, now, ip, ua),
        )
        c.execute('DELETE FROM admin_sessions WHERE rowid NOT IN (SELECT rowid FROM admin_sessions ORDER BY rowid DESC LIMIT 64)')
        return token

    @route('POST', '/api/admin/session', own_auth=True)
    def login(self):
        self.check_origin()
        ip = self.client_ip()
        self._check_login_rate(ip)
        payload = self.body()
        raw_user = payload.get('username')
        raw_pass = payload.get('password')
        if not isinstance(raw_user, str) or not isinstance(raw_pass, str):
            self._record_login_failure(ip)
            raise Problem(401, '请输入账号和密码')
        uname = raw_user.strip()
        now = int(time.time())
        with self.server.connection() as c:
            row = c.execute('SELECT username,password_hash FROM admin_accounts WHERE id=1').fetchone()
            matched = False
            if row and hmac.compare_digest(uname, row['username']):
                matched = verify_password(raw_pass, row['password_hash'])
            else:
                verify_password(raw_pass, DUMMY_PASSWORD_HASH)
            if not matched:
                self._record_login_failure(ip, uname)
                raise Problem(401, '账号或密码错误')
            self._clear_login_failures(ip)
            c.execute('BEGIN IMMEDIATE')
            token = self._rotate_session(c, now, clear_all=False)
            c.execute('UPDATE admin_accounts SET last_login_at=?, last_login_ip=? WHERE id=1', (now, ip))
            audit(c, 'login', target_name=row['username'], detail=f'来源 IP {ip}')
            summary = self._account_summary(c)
        cookies = [self.session_cookie(token, SESSION_SECONDS)]
        result = {'ok': True, 'account': summary}
        if self.app.forwarder_bridge.enabled:
            result['forwarder_enabled'] = True
            try:
                cookies.append(self._issue_forwarder_session(uname, raw_pass)[1])
            except ForwarderBridgeError as exc:
                logging.warning('forwarder login unavailable (HTTP %s)', exc.status)
        return self.reply(200, result, cookies)

    @route('GET', '/api/admin/session')
    def session(self):
        with self.server.connection() as c:
            summary = self._account_summary(c)
        return self.reply(200, {'ok': True, 'account': summary, 'forwarder_enabled': self.app.forwarder_bridge.enabled})

    @route('POST', '/api/admin/session/logout', own_auth=True)
    def logout(self):
        self.check_origin(); self.body(); token=self.session_hash()
        with self.server.connection() as c:
            if token and c.execute('DELETE FROM admin_sessions WHERE hash=?',(token,)).rowcount: audit(c,'logout')
        cookies = [self.session_cookie()]
        if self.app.forwarder_bridge.enabled:
            cookies.append(self.forwarder_session_cookie())
            forwarder_tok = self.forwarder_cookie_token()
            if forwarder_tok:
                try:
                    self.app.forwarder_bridge.revoke_sso(forwarder_tok)
                except ForwarderBridgeError as exc:
                    logging.warning('forwarder logout unavailable (HTTP %s)', exc.status)
        return self.reply(200, {'ok': True}, cookies)

    @route('*', '/api/admin/mcp', own_auth=True)
    @route('*', '/api/mcp')
    def mcp_messages(self):
        if is_public_only_host(self):
            raise Problem(404, '页面或接口不存在')
        return self.app.mcp_runtime.handle_http(self)

    @route('*', '/api/admin/mcp/stdio.py', own_auth=True)
    def mcp_stdio_script(self):
        if is_public_only_host(self):
            raise Problem(404, '页面或接口不存在')
        return self.app.mcp_runtime.handle_stdio_download(self)

    @route('*', '/api/admin/mcp/tokens(?:/.*)?', own_auth=True)
    def mcp_tokens(self):
        path = self.path.split('?', 1)[0]
        method = self.command
        if is_public_only_host(self):
            raise Problem(404, '页面或接口不存在')
        self.admin_auth()
        return self.app.mcp_runtime.handle_admin_tokens(self, path, method)

    @route('GET', '/api/admin/account')
    def account(self):
        cur_hash=self.session_hash()
        with self.server.connection() as c:
            summary=self._account_summary(c)
            sessions=self._list_sessions(c,cur_hash)
        return self.reply(200,{'account':summary,'sessions':sessions,'reset_command':RESET_PASSWORD_COMMAND})

    @route('POST', '/api/admin/account/profile')
    def save_profile(self):
        payload=self.body()
        now=int(time.time())
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute('SELECT username,display_name,password_hash FROM admin_accounts WHERE id=1').fetchone()
            if not row: raise Problem(500,'管理员账号未初始化')
            next_display=text(payload,'display_name',40) if 'display_name' in payload else row['display_name']
            if not next_display: next_display='管理员'
            next_user=row['username']
            if 'username' in payload:
                cand=validate_admin_username(payload.get('username'))
                if cand!=row['username']:
                    cur_pw=payload.get('current_password')
                    if not isinstance(cur_pw,str) or not verify_password(cur_pw,row['password_hash']):
                        raise Problem(401,'修改登录账号需要输入正确的当前密码')
                    next_user=cand
            c.execute('UPDATE admin_accounts SET username=?, display_name=?, updated_at=? WHERE id=1',(next_user,next_display,now))
            audit(c,'admin_profile_update')
            summary=self._account_summary(c)
        return self.reply(200,{'ok':True,'account':summary})

    @route('POST', '/api/admin/account/password')
    def change_password(self):
        payload=self.body()
        cur_pw=payload.get('current_password')
        new_pw=validate_admin_password(payload.get('new_password'),label='新密码')
        if not isinstance(cur_pw,str) or not cur_pw: raise Problem(400,'请输入当前密码')
        if new_pw==cur_pw: raise Problem(400,'新密码不能与当前密码相同')
        now=int(time.time())
        cookie=None
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute('SELECT password_hash FROM admin_accounts WHERE id=1').fetchone()
            if not row or not verify_password(cur_pw,row['password_hash']):
                raise Problem(401,'当前密码不正确')
            c.execute('UPDATE admin_accounts SET password_hash=?, must_change_password=0, updated_at=? WHERE id=1',(hash_password(new_pw),now))
            if self.session_hash():
                tok=self._rotate_session(c,now,clear_all=True)
                cookie=self.session_cookie(tok,SESSION_SECONDS)
            else:
                c.execute('DELETE FROM admin_sessions')
            audit(c,'admin_password_change')
            summary=self._account_summary(c)
        if self.app.forwarder_bridge.enabled:
            self.app.forwarder_bridge.sync_password(
                str(summary.get('username') or 'admin'),
                cur_pw,
                new_pw,
                session_token=self.forwarder_cookie_token(),
            )
        return self.reply(200,{'ok':True,'account':summary},cookie)

    @route('POST', '/api/admin/account/reset-password')
    def reset_password(self):
        payload=self.body()
        cur_pw=payload.get('current_password')
        if not isinstance(cur_pw,str) or not cur_pw: raise Problem(400,'请输入当前密码以确认重置')
        now=int(time.time())
        cookie=None
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute('SELECT username,password_hash FROM admin_accounts WHERE id=1').fetchone()
            if not row or not verify_password(cur_pw,row['password_hash']):
                raise Problem(401,'当前密码不正确')
            new_pw=generate_admin_password(16)
            c.execute('UPDATE admin_accounts SET password_hash=?, must_change_password=0, updated_at=? WHERE id=1',(hash_password(new_pw),now))
            if self.session_hash():
                tok=self._rotate_session(c,now,clear_all=True)
                cookie=self.session_cookie(tok,SESSION_SECONDS)
            else:
                c.execute('DELETE FROM admin_sessions')
            audit(c,'admin_password_reset')
            summary=self._account_summary(c)
            uname=row['username']
        return self.reply(200,{'ok':True,'username':uname,'new_password':new_pw,'account':summary},cookie)

    @route('POST', '/api/admin/account/sessions/revoke-others')
    def revoke_other_sessions(self):
        self.body()
        cur_hash=self.session_hash()
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            if cur_hash:
                removed=c.execute('DELETE FROM admin_sessions WHERE hash!=?',(cur_hash,)).rowcount
            else:
                removed=c.execute('DELETE FROM admin_sessions').rowcount
            if removed: audit(c,'admin_sessions_revoke')
            summary=self._account_summary(c)
            sessions=self._list_sessions(c,cur_hash)
        return self.reply(200,{'ok':True,'removed':removed,'account':summary,'sessions':sessions})
