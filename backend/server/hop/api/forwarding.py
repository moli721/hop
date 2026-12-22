"""Admin: machines on the forwarding service."""
from __future__ import annotations

import logging
import re
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.cookies import CookieError, SimpleCookie

from hop.accounts import SESSION_SECONDS, digest, secret
from hop.api.request import Request
from hop.api.routes import route
from hop.audit import audit
from hop.checks.tasks import bump_node_trigger
from hop.errors import Problem
from hop.forwarding.bridge import ForwarderBridgeError, reconcile_forwarder_links
from hop.forwarding.nodes import (
    create_forwarder_asset, forwarder_admin_data, link_forwarder_node, validate_forwarder_enroll_config,
    validate_forwarder_node_update,
)
from hop.forwarding.orchestrator import ReservationTimeoutError
from hop.monitoring.alerts import TG_TOKEN_RE, load_alert_config
from hop.nodes.agents import ONLINE_SECONDS, REGISTER_SECONDS, parse_semver
from hop.nodes.enrollment import build_monitor_install_shell, enrollment_preset, store_enrollment
from hop.nodes.fields import text


class ForwardingApi(Request):
    def _need_forwarder(self) -> None:
        if not self.app.forwarder_bridge.enabled:
            raise Problem(400, '转发服务桥接未启用')

    def forwarder_session_cookie(self, token: str = '', age: int = 0) -> str:
        """Scope the HttpOnly panel session to both /fl/ and admin logout."""
        secure = '; Secure' if self.app.admin_url.startswith('https://') else ''
        return f'hop_forwarder_session={token}; Path=/; Max-Age={int(age) if token else 0}; HttpOnly; SameSite=Strict{secure}'

    def forwarder_cookie_token(self) -> str:
        """Read a single URL-safe session token from the current request."""
        cookies = SimpleCookie()
        try:
            cookies.load(self.headers.get('Cookie', ''))
        except CookieError:
            return ''
        item = cookies.get('hop_forwarder_session')
        return item.value if item and re.fullmatch(r'[A-Za-z0-9_-]{1,256}', item.value) else ''

    def _issue_forwarder_session(
        self,
        fallback_username: str = 'admin',
        fallback_password: str | None = None,
    ) -> tuple[dict, str]:
        """Validate bridge output before using any of it in an HTTP header."""
        sso = self.app.forwarder_bridge.issue_sso(
            fallback_username=fallback_username,
            fallback_password=fallback_password,
        )
        token = sso.get('token')
        age = sso.get('max_age') or SESSION_SECONDS
        if (not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,256}', token)
                or type(age) is not int or age <= 0):
            raise ForwarderBridgeError(502, '转发服务会话格式错误')
        return sso, self.forwarder_session_cookie(token, age)

    @route('POST', '/api/admin/forwarder/sso')
    def forwarder_sso(self) -> None:
        """Refresh only the embedded session, keeping the token out of JSON."""
        if not self.app.forwarder_bridge.enabled:
            return self.reply(200, {'ok': False, 'enabled': False})
        uname = 'admin'
        with self.server.connection() as c:
            row = c.execute('SELECT username FROM admin_accounts WHERE id=1').fetchone()
            if row and row['username']:
                uname = row['username']
        try:
            sso, cookie = self._issue_forwarder_session(fallback_username=uname)
        except ForwarderBridgeError as exc:
            return self.reply(200, {'ok': False, 'enabled': True, 'error': str(exc)})
        return self.reply(200, {'ok': True, 'enabled': True, 'username': sso.get('username', ''),
                                'expires_at': sso.get('expires_at')}, cookie)

    def _forwarder_ticket(self, name: str, cfg: dict, *, auto: bool = True) -> dict:
        bridge = self.app.forwarder_bridge
        issue = bridge.create_auto_enroll_ticket if auto else bridge.create_enroll_ticket
        try:
            ticket = issue({'name': name, **cfg})
        except ForwarderBridgeError as exc:
            if exc.status in (400, 409):
                reason = ('该机器名称已在转发服务中使用' if 'already exists' in exc.message
                          else f'转发接入参数无效：{exc.message}')
                raise Problem(exc.status, reason) from exc
            raise
        command, token = ticket.get('command'), ticket.get('token')
        if (not isinstance(command, str) or not command.strip() or len(command.splitlines()) != 1
                or not isinstance(token, str) or not token.strip()):
            raise Problem(502, '转发服务未返回有效的安装票据')
        return ticket

    @staticmethod
    def _unlinked_node(c: sqlite3.Connection, nid: int) -> sqlite3.Row:
        row = c.execute(
            'SELECT name,public_ipv4,public_ipv6,agent_hash,last_seen,agent_version FROM nodes WHERE id=?',
            (nid,),
        ).fetchone()
        if row is None:
            raise Problem(404, '机器不存在')
        if c.execute('SELECT 1 FROM forwarder_node_links WHERE monitor_node_id=?', (nid,)).fetchone():
            raise Problem(409, '该机器已接入转发服务')
        return row

    @route('POST', '/api/admin/nodes/{id}/forwarder-enroll')
    def forwarder_attach(self, node_id: str) -> None:
        """Issue a forwarding ticket and auto-dispatch to the online Hop Agent when available."""
        self._need_forwarder()
        nid, body = int(node_id), self.body()
        with self.app.connection() as c:
            row = self._unlinked_node(c, nid)
        config = body.get('forwarder_config') or {}
        if not isinstance(config, dict):
            raise Problem(400, '转发配置格式错误')
        if config.get('host') in (None, ''):
            config = {**config, 'host': row['public_ipv4'] or row['public_ipv6'] or ''}
        cfg = validate_forwarder_enroll_config(config, allow_auto=True)
        ticket = self._forwarder_ticket(text(body, 'name', 100) or row['name'], cfg)
        now = int(time.time())
        with self.app.forwarder_link_lock, self.app.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            row = self._unlinked_node(c, nid)
            c.execute('DELETE FROM forwarder_pending_tickets WHERE monitor_node_id=?', (nid,))
            c.execute('INSERT INTO forwarder_pending_tickets(ticket_key,forwarder_token,monitor_node_id,created_at) '
                      'VALUES (?,?,?,?)', (f"attach:{nid}:{ticket['token'][:16]}", ticket['token'], nid, now))
        auto_agent = body.get('auto_agent', True) is not False
        agent_online = bool(
            row['agent_hash'] and row['last_seen'] is not None and (now - int(row['last_seen'])) < ONLINE_SECONDS
        )
        auto_dispatched = False
        upgrading_agent = False
        panel_url = (self.app.forwarder_bridge.public_url or '').strip().rstrip('/')
        if auto_agent and agent_online and panel_url:
            rep_ver = row['agent_version'] or ''
            is_https = self.app.public_url.startswith('https://')
            needs_ota = bool(
                is_https
                and self.app.latest_agent_version
                and (not rep_ver or parse_semver(rep_ver) < (2, 13, 0))
            )
            with self.app.live_lock:
                if needs_ota:
                    bump_node_trigger(self.app.agent_upgrade_triggers, nid, now)
                    upgrading_agent = True
                trig_ts = max(now, int((self.app.forward_enroll_tasks.get(nid) or {}).get('trigger_at', 0)) + 1)
                self.app.forward_enroll_tasks[nid] = {
                    'panel_url': panel_url,
                    'token': ticket['token'],
                    'trigger_at': trig_ts,
                    'expires_at': now + 900,
                    'status': 'queued',
                    'detail': '',
                    'upgrading_agent': upgrading_agent,
                }
                auto_dispatched = True
            self.app.settings_changed()
        return self.reply(200, {
            'ok': True,
            'forwarder_ticket': ticket,
            'command': ticket['command'],
            'agent_online': agent_online,
            'auto_dispatched': auto_dispatched,
            'upgrading_agent': upgrading_agent,
        })

    @route('POST', '/api/admin/nodes/ssh-deploy')
    def forwarder_ssh_deploy(self) -> None:
        """Join the SSH result to the exact probe callback, never to a hostname or IP."""
        self._need_forwarder()
        body = self.body(65536)
        bridge = self.app.forwarder_bridge
        nid = body.get('node_id')
        cfg = body.get('forwarder_config', body)
        attach = 'node_id' in body
        preset = {} if attach else enrollment_preset(body)
        if attach:
            if type(nid) is not int or not 0 < nid < 2**63:
                raise Problem(400, '机器编号无效')
            with self.app.connection() as c:
                row = self._unlinked_node(c, nid)
            name = row['name']
            if isinstance(cfg, dict) and cfg.get('host') in (None, ''):
                cfg = {**cfg, 'host': row['public_ipv4'] or row['public_ipv6'] or ''}
        else:
            name = preset['name']
        ssh = validate_forwarder_node_update(cfg)
        if not ssh['secret'].strip():
            raise Problem(400, '请填写 SSH 密码或私钥')
        now = int(time.time())
        token = secret()
        key = digest(token)
        with self.app.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            if nid is not None:
                self._unlinked_node(c, nid)
                if c.execute('SELECT 1 FROM forwarder_ssh_deployments WHERE monitor_node_id=?', (nid,)).fetchone():
                    raise Problem(409, '该机器正在部署转发')
            else:
                store_enrollment(c, token, now, now + REGISTER_SECONDS, bool(body.get('auto_publish', True)), preset)
            c.execute('INSERT INTO forwarder_ssh_deployments(ticket_key,monitor_node_id,created_at) VALUES (?,?,?)',
                      (key, nid, now))
        try:
            res = bridge.create_node_ssh({
                'name': name or ssh['host'], **ssh, 'install_agent': bool(body.get('install_agent', True)),
                'monitor_command': '' if attach else build_monitor_install_shell(self.app.public_url, token),
            })
            node = res.get('node')
            if not isinstance(node, dict):
                raise ForwarderBridgeError(502, '转发服务未返回机器资料')
            fid = node.get('id')
            if type(fid) is not int or not 0 < fid < 2**63:
                raise ForwarderBridgeError(502, '转发服务未返回有效的机器编号')
        except ForwarderBridgeError as exc:
            with self.app.connection() as c:
                c.execute('DELETE FROM forwarder_ssh_deployments WHERE ticket_key=?', (key,))
                c.execute('DELETE FROM quick_enrollments WHERE hash=?', (key,))
            raise Problem(exc.status if exc.status in (400, 404, 409) else 502,
                          'SSH 部署失败：' + str(exc).replace(ssh['secret'], '[已隐藏]')) from exc

        with self.app.forwarder_link_lock, self.app.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            pending = c.execute('SELECT monitor_node_id FROM forwarder_ssh_deployments WHERE ticket_key=?', (key,)).fetchone()
            if not pending:
                raise Problem(409, '部署期间机器已删除或绑定已改变，请刷新机器列表')
            nid = pending[0]
            if nid is not None:
                self._unlinked_node(c, nid)
                link_forwarder_node(c, nid, fid)
                name = c.execute('SELECT name FROM nodes WHERE id=?', (nid,)).fetchone()[0]
            else:
                c.execute('UPDATE forwarder_ssh_deployments SET forwarder_node_id=? WHERE ticket_key=?', (fid, key))
                probe = res.get('probe')
                facts = probe.get('facts') if isinstance(probe, dict) else None
                if not name and isinstance(facts, dict) and isinstance(facts.get('Hostname'), str):
                    name = facts['Hostname'].strip()[:100]
            audit(c, 'forwarder_ssh_attach' if attach else 'forwarder_ssh_deploy', nid, target_name=name or ssh['host'])
        if not attach and name and name != node.get('name', preset['name'] or ssh['host']):
            self._sync_forwarder_name(fid, name)
        result = {'ok': True, 'node_id': nid, 'forwarder_node': forwarder_admin_data(node)}
        if not attach:
            result['monitor_installed'] = bool(nid or res.get('monitor_installed'))
            if not result['monitor_installed']:
                result['forwarder_warning'] = '转发已部署，探针尚未安装成功，请检查机器状态。'
        self.app.node_changed(nid)
        return self.reply(200, result)

    @route('POST', '/api/admin/nodes/{id}/forwarder-(probe|repair)')
    def forwarder_maintenance(self, node_id: str, action: str) -> None:
        self._need_forwarder()
        nid = int(node_id)
        with self.app.connection() as c:
            link = c.execute('SELECT forwarder_node_id FROM forwarder_node_links WHERE monitor_node_id=?', (nid,)).fetchone()
        if not link:
            raise Problem(404, '该机器尚未开启转发')
        bridge = self.app.forwarder_bridge
        if action == 'probe':
            result = bridge.probe_node(link[0])
        else:
            result = {'realm': bridge.install_realm(link[0]), 'agent': bridge.install_agent(link[0])}
        with self.app.connection() as c:
            audit(c, 'forwarder_' + action, nid)
        return self.reply(200, {'ok': True, **forwarder_admin_data(result)})

    @route('GET', '/api/admin/forwarder/audit')
    def forwarder_audit(self) -> None:
        self._need_forwarder()
        entries = self.app.forwarder_bridge.list_audit(200)
        return self.reply(200, {'entries': [forwarder_admin_data(entry) for entry in entries]})

    def _monitor_telegram(self) -> tuple[str, str, bool]:
        """The monitoring bot's token and chat, and whether forwarding can use them."""
        with self.app.connection() as c:
            tg = load_alert_config(c)['telegram']
        if not isinstance(tg, dict):
            raise Problem(500, '告警配置读取失败，请在「系统设置」重新保存一次')
        token, chat = tg['bot_token'], tg['chat_id']
        ready = bool(TG_TOKEN_RE.fullmatch(token) and re.fullmatch(r'-?[0-9]{1,19}', chat)
                     and 0 < abs(int(chat)) < 2**63)
        return token, chat, ready

    def _forwarder_alerts_changed(self, action: str, result: dict) -> None:
        with self.app.connection() as c:
            audit(c, action)
        return self.reply(200, forwarder_admin_data(result))

    @route('GET', '/api/admin/forwarder/alerts')
    def forwarder_alerts(self) -> None:
        self._need_forwarder()
        _, chat, ready = self._monitor_telegram()
        alerts = forwarder_admin_data(self.app.forwarder_bridge.get_alerts())
        return self.reply(200, {**alerts, 'monitor_telegram_ready': ready, 'monitor_chat_id': chat})

    @route('POST', '/api/admin/forwarder/alerts')
    def save_forwarder_alerts(self) -> None:
        self._need_forwarder()
        result = self.app.forwarder_bridge.save_alerts(self.body(65536))
        return self._forwarder_alerts_changed('forwarder_alert_config_save', result)

    @route('POST', '/api/admin/forwarder/alerts/test')
    def test_forwarder_alert(self) -> None:
        self._need_forwarder()
        self.app.forwarder_bridge.test_alert()
        return self.reply(200, {'ok': True})

    @route('POST', '/api/admin/forwarder/alerts/sync-telegram')
    def sync_forwarder_telegram(self) -> None:
        self._need_forwarder()
        token, chat, ready = self._monitor_telegram()
        if not ready:
            raise Problem(400, '请先在上方探针被动告警中保存 Bot Token 与纯数字 Chat ID')
        result = self.app.forwarder_bridge.sync_telegram(token, int(chat))
        return self._forwarder_alerts_changed('forwarder_telegram_sync', result)

    def _forwarder_pending(self) -> tuple[list, list]:
        """Look up tickets before taking either the link lock or a SQLite write lock."""
        with self.app.connection() as c:
            pending = c.execute('SELECT ticket_key,forwarder_token,monitor_node_id FROM forwarder_pending_tickets '
                                'WHERE created_at>=? AND monitor_node_id IS NOT NULL AND monitor_node_id '
                                'NOT IN (SELECT monitor_node_id FROM forwarder_node_links)',
                                (int(time.time()) - 86400,)).fetchall()
        used, expired = [], []
        for key, token, nid in pending:
            try:
                status = self.app.forwarder_bridge.get_enroll_ticket(token)
            except ForwarderBridgeError:
                # A transient failure must not release this node to IP-based matching.
                continue
            fid = status.get('node_id')
            if status.get('used') is True and type(fid) is int and 0 < fid < 2**63:
                used.append((key, token, nid, fid))
            elif status.get('expired') is True:
                expired.append((key, token))
        return used, expired

    def _sync_forwarder_name(self, fid: int, name: str) -> None:
        try:
            self.app.forwarder_bridge.rename_node(fid, name)
        except ForwarderBridgeError as exc:
            logging.warning('forwarder name sync failed for node %s (HTTP %s)', fid, exc.status)

    def _forwarder_inventory(self, *, manual: bool = False, pairs: list[tuple[int, int]] | None = None,
                        import_unlinked: bool = False) -> tuple[dict, dict[int, int], list[int]]:
        """Fetch before opening a write transaction and serialize link changes with deletes."""
        bridge = self.app.forwarder_bridge
        if not bridge.enabled:
            return {'online': False, 'nodes': [], 'public_url': ''}, {}, []
        imported, renames = [], []
        used, expired = self._forwarder_pending()
        with self.app.forwarder_link_lock:
            fb = bridge.list_nodes(force_refresh=manual or bool(used))
            if manual and not fb['online']:
                raise Problem(502, '转发服务暂不可用，无法同步机器')
            with self.app.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                cutoff = int(time.time()) - 86400
                c.execute('DELETE FROM forwarder_pending_tickets WHERE created_at<?', (cutoff,))
                c.execute('DELETE FROM forwarder_ssh_deployments WHERE created_at<?', (cutoff,))
                c.executemany('DELETE FROM forwarder_pending_tickets WHERE ticket_key=? AND forwarder_token=?', expired)
                try:
                    links = reconcile_forwarder_links(c, fb['nodes'], explicit_pairs=pairs, online=fb['online'])
                except ValueError as exc:
                    raise Problem(400, str(exc)) from exc

                # A consumed ticket can precede publication in /nodes. Apply it after
                # snapshot pruning so it wins over IP guesses even in that interval.
                names = {n['id']: n['name'] for n in fb['nodes']}
                manual_ids = {fid for _, fid in pairs or []}
                for key, token, nid, fid in used:
                    if nid in links or fid in manual_ids:
                        continue
                    # Recheck the token in case a refresh replaced it during the lookup.
                    row = c.execute('SELECT name FROM nodes JOIN forwarder_pending_tickets ON nodes.id=monitor_node_id '
                                    'WHERE ticket_key=? AND forwarder_token=? AND nodes.id=?', (key, token, nid)).fetchone()
                    if not row:
                        continue
                    link_forwarder_node(c, nid, fid)
                    if fid in names and names[fid] != row[0]:
                        renames.append((fid, row[0]))
                if used:
                    links = dict(c.execute('SELECT monitor_node_id,forwarder_node_id FROM forwarder_node_links'))
                if import_unlinked:
                    linked = set(links.values())
                    linked.update(row[0] for row in c.execute('SELECT forwarder_node_id FROM forwarder_ssh_deployments'))
                    for node in fb['nodes']:
                        if node['id'] in linked:
                            continue
                        nid = create_forwarder_asset(c, {'name': text(node, 'name', 100, True)})
                        c.execute('INSERT INTO forwarder_node_links(monitor_node_id,forwarder_node_id,linked_at) '
                                  'VALUES (?,?,?)', (nid, node['id'], int(time.time())))
                        links[nid] = node['id']
                        imported.append(nid)
                if manual:
                    audit(c, 'forwarder_reconcile', detail=f'显式绑定 {len(pairs or [])} 台，导入 {len(imported)} 台')
        if any(fid not in names for _, _, _, fid in used):
            # A cached pre-registration snapshot would immediately prune the new link.
            bridge.invalidate_cache()
        for fid, name in renames:
            self._sync_forwarder_name(fid, name)
        return fb, links, imported

    @route('POST', '/api/admin/forwarder/reconcile')
    def forwarder_reconcile(self) -> None:
        """Apply administrator pairings atomically, then optionally import leftover machines."""
        self._need_forwarder()
        body = self.body(65536)
        raw = body.get('explicit_pairs', [])
        do_import = body.get('import_unlinked', False)
        if not isinstance(raw, list) or type(do_import) is not bool:
            raise Problem(400, '机器对齐参数格式错误')
        pairs = []
        for item in raw:
            if not isinstance(item, dict) or any(type(item.get(key)) is not int or item[key] <= 0
                                                 for key in ('monitor_node_id', 'forwarder_node_id')):
                raise Problem(400, '请指定有效的探针和转发机器编号')
            pairs.append((item['monitor_node_id'], item['forwarder_node_id']))
        _, links, imported = self._forwarder_inventory(manual=True, pairs=pairs, import_unlinked=do_import)
        self.app.node_changed()
        return self.reply(200, {'ok': True, 'linked': len(links), 'imported': len(imported),
                                'imported_node_ids': imported})

    @route('POST', '/api/admin/nodes/{id}/forwarder-link')
    def forwarder_link(self, node_id: str) -> None:
        """Bind explicitly or remember the rejected pair across automatic refreshes."""
        self._need_forwarder()
        nid, body = int(node_id), self.body()
        fid = body.get('forwarder_node_id', False)
        if fid is None:
            with self.app.forwarder_link_lock, self.app.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                if not c.execute('SELECT 1 FROM nodes WHERE id=?', (nid,)).fetchone():
                    raise Problem(404, '机器不存在')
                c.execute('INSERT OR REPLACE INTO forwarder_manual_unlinks(monitor_node_id,forwarder_node_id) '
                          'SELECT monitor_node_id,forwarder_node_id FROM forwarder_node_links WHERE monitor_node_id=?', (nid,))
                c.execute('DELETE FROM forwarder_node_links WHERE monitor_node_id=?', (nid,))
                c.execute('DELETE FROM forwarder_pending_tickets WHERE monitor_node_id=?', (nid,))
                audit(c, 'forwarder_unlink', nid)
        elif type(fid) is int and fid > 0:
            self._forwarder_inventory(manual=True, pairs=[(nid, fid)])
        else:
            raise Problem(400, '转发机器编号无效')
        self.app.node_changed(nid)
        return self.reply(200, {'ok': True, 'forwarder_node_id': fid})

    @contextmanager
    def _forwarder_delete_guard(self, nid: int, body: dict) -> Iterator[None]:
        """Exclude automatic and manual rebinding until the local delete is committed."""
        with self.app.forwarder_link_lock:
            self._delete_forwarder_first(nid, body)
            yield

    def _delete_forwarder_first(self, nid: int, body: dict) -> None:
        """Hold the link lock, never the heartbeat or SQLite writer lock, during remote deletion."""
        if body.get('confirm') is not True:
            raise Problem(400, '需要确认删除')
        if body.get('also_delete_forwarder', True) is False:
            return
        with self.app.connection() as c:
            link = c.execute('SELECT forwarder_node_id FROM forwarder_node_links JOIN nodes ON id=monitor_node_id '
                             'WHERE monitor_node_id=?', (nid,)).fetchone()
        if link is None:
            return
        try:
            self.app.forwarder_orchestrator.wait_for_nodes(frozenset({int(link[0])}), timeout=35.0)
        except ReservationTimeoutError as exc:
            raise Problem(504, str(exc)) from exc
        try:
            result = self.app.forwarder_bridge.delete_node(link[0], force=bool(body.get('force_forwarder')),
                                                         auto_force_unreachable=True)
            if result.get('ok') is not True:
                raise Problem(502, '转发服务未确认删除，已保留本地机器')
        except ForwarderBridgeError as exc:
            if exc.status == 404 and exc.code == 'node_not_found':
                return
            if exc.status == 409 or exc.code in ('node_in_use', 'subscription_policy'):
                raise Problem(409, f'该机器在转发服务中仍挂载着链路或订阅，请先解除后再删除：{exc.message}') from exc
            raise Problem(502, f'转发服务删除失败，已保留本地机器：{exc.message}') from exc

