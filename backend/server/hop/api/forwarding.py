"""Admin: forwarding on the machines, its log and its notifications."""
from __future__ import annotations

import logging
import sqlite3
import time
from shlex import quote

from hop.accounts import digest, secret
from hop.api.request import Request
from hop.api.routes import route
from hop.audit import audit
from hop.errors import Problem
from hop.forwarding.engine import EngineError, hide_bot_tokens
from hop.forwarding.nodes import SSH_DEPLOY_SECONDS, check_jump_host, validate_connection, validate_ssh_connection
from hop.nodes.agents import REGISTER_SECONDS
from hop.nodes.enrollment import build_monitor_install_shell, enrollment_preset, insert_node
from hop.nodes.removal import delete_node_records


def without_secret(message: str, secret: str) -> str:
    return message.replace(secret, '[已隐藏]') if secret else message


class ForwardingApi(Request):
    def _need_forwarding(self) -> None:
        if not self.app.engine.enabled:
            raise Problem(400, '没有开启转发功能')

    def ask_engine(self, method: str, path: str, payload: dict | None = None, *, timeout: float = 10.0):
        return self.app.engine.call(method, path, payload, actor=self.admin_name(), ip=self.client_ip(), timeout=timeout)

    @staticmethod
    def _node_without_forwarding(c: sqlite3.Connection, nid: int) -> sqlite3.Row:
        row = c.execute('SELECT name,public_ipv4,public_ipv6 FROM nodes WHERE id=?', (nid,)).fetchone()
        if row is None:
            raise Problem(404, '机器不存在')
        if c.execute('SELECT 1 FROM forwarding_nodes WHERE id=?', (nid,)).fetchone():
            raise Problem(409, '这台机器已经开启转发')
        return row

    @route('POST', '/api/admin/nodes/{id}/forwarding/enroll')
    def forwarding_enroll(self, node_id: str) -> None:
        """One command that turns forwarding on, for a machine that is being monitored already."""
        self._need_forwarding()
        nid = int(node_id)
        config = validate_connection(self.body().get('forwarding_config'), allow_auto=True)
        with self.server.connection() as c:
            self._node_without_forwarding(c, nid)
            check_jump_host(c, config)
        ticket = self.ask_engine('POST', '/enroll/tickets', {'node_id': nid, **config})
        url = self.app.public_url
        return self.reply(200, {
            'command': f"curl -fsSL {quote(url + '/forwarding.sh')} | sh -s -- {quote(url)} {quote(ticket['token'])}",
            'expires_at': ticket['expires_at'],
        })

    @route('POST', '/api/admin/nodes/ssh-deploy')
    def ssh_deploy(self) -> None:
        """Set a machine up over SSH: forwarding, and the probe as well when Hop does not know the machine yet."""
        self._need_forwarding()
        body = self.body(65536)
        config, nid, new = body.get('forwarding_config'), body.get('node_id'), 'node_id' not in body
        preset = enrollment_preset(body) if new else {}
        publish = body.get('auto_publish', True)
        if type(publish) is not bool:
            raise Problem(400, 'auto_publish 格式错误')
        if not new:
            if type(nid) is not int or not 0 < nid < 2**63:
                raise Problem(400, '机器编号无效')
            with self.server.connection() as c:
                row = self._node_without_forwarding(c, nid)
            if isinstance(config, dict) and not config.get('host'):
                config = {**config, 'host': row['public_ipv4'] or row['public_ipv6'] or ''}
        ssh = validate_ssh_connection(config)
        if not ssh['secret'].strip():
            raise Problem(400, '请填写 SSH 密码或私钥')
        token = secret()
        with self.transaction() as c:
            check_jump_host(c, ssh)
            if new:
                nid = insert_node(c, {**preset, 'name': preset['name'] or ssh['host'][:100]}, publish,
                                  enroll_hash=digest(token), enroll_expires=int(time.time()) + REGISTER_SECONDS)
        with self.app.live_lock:
            if nid in self.app.ssh_deployments:
                raise Problem(409, '这台机器正在部署')
            self.app.ssh_deployments.add(nid)
        try:
            answer = self.ask_engine('POST', '/nodes', {
                'id': nid, **ssh, 'install_agent': True,
                'probe_command': build_monitor_install_shell(self.app.public_url, token) if new else '',
            }, timeout=SSH_DEPLOY_SECONDS)
        except EngineError as exc:
            if new:
                self._forget_failed_deployment(nid)
            raise EngineError(exc.status, 'SSH 部署失败：' + without_secret(exc.message, ssh['secret']), exc.code) from exc
        finally:
            with self.app.live_lock:
                self.app.ssh_deployments.discard(nid)
        facts = (answer.get('probe') or {}).get('facts') or {}
        with self.transaction() as c:
            if new and not preset['name'] and facts.get('Hostname'):
                c.execute('UPDATE nodes SET name=? WHERE id=?', (str(facts['Hostname']).strip()[:100], nid))
            name = c.execute('SELECT name FROM nodes WHERE id=?', (nid,)).fetchone()
            audit(c, 'forwarding_ssh_deploy' if new else 'forwarding_ssh_attach', nid, target_name=name[0] if name else '')
        self.app.invalidate_public_nodes()
        self.app.node_changed(nid)
        warning = without_secret(answer.get('warning') or '', ssh['secret'])
        return self.reply(200, {
            'ok': True, 'node_id': nid, 'probe_installed': bool(answer.get('probe_installed')),
            **({'warning': warning} if warning else {}),
        })

    def _forget_failed_deployment(self, nid: int) -> None:
        with self.app.node_mutation() as (c, prepare):
            prepare(nid)
            # When the probe did get installed, the machine is worth keeping.
            if c.execute('SELECT 1 FROM nodes WHERE id=? AND agent_hash IS NULL', (nid,)).fetchone():
                delete_node_records(c, nid)
                self.app.forget_node(nid)
        self.app.node_changed(nid)

    def forward_token(self, nid: int, config: dict) -> str | None:
        """A ticket for a machine that is just registering, so that the same command turns forwarding on."""
        try:
            return self.app.engine.call('POST', '/enroll/tickets', {'node_id': nid, **config}, actor='hop',
                                        ip=self.client_ip())['token']
        except EngineError as exc:
            logging.warning('Machine %s was registered without forwarding: %s', nid, exc)
            return None

    @route('POST', '/api/admin/nodes/{id}/forwarding/(probe|repair)')
    def forwarding_maintenance(self, node_id: str, action: str) -> None:
        self._need_forwarding()
        nid = int(node_id)
        with self.server.connection() as c:
            if not c.execute('SELECT 1 FROM forwarding_nodes WHERE id=?', (nid,)).fetchone():
                raise Problem(404, '这台机器还没有开启转发')
        if action == 'probe':
            result = self.ask_engine('POST', f'/nodes/{nid}/probe', {}, timeout=45.0)
        else:
            result = {part: self.ask_engine('POST', f'/nodes/{nid}/{part}', {}, timeout=45.0) for part in ('realm', 'agent')}
        with self.server.connection() as c:
            audit(c, f'forwarding_{action}', nid)
        return self.reply(200, {'ok': True, **result})

    @route('GET', '/api/admin/forwarding-audit')
    def forwarding_audit(self) -> None:
        self._need_forwarding()
        entries = self.ask_engine('GET', '/audit?limit=200') or []
        return self.reply(200, {'entries': [{**entry, 'detail': hide_bot_tokens(entry['detail'])} for entry in entries]})

    @route('GET', '/api/admin/forwarding-alerts')
    def forwarding_alerts(self) -> None:
        self._need_forwarding()
        return self.reply(200, self.ask_engine('GET', '/alerts/settings'))

    @route('POST', '/api/admin/forwarding-alerts')
    def save_forwarding_alerts(self) -> None:
        self._need_forwarding()
        self.ask_engine('PUT', '/alerts/settings', self.body(65536))
        with self.server.connection() as c:
            audit(c, 'forwarding_alert_config_save')
        return self.forwarding_alerts()

    @route('POST', '/api/admin/forwarding-alerts/test')
    def test_forwarding_alert(self) -> None:
        self._need_forwarding()
        self.body()
        self.ask_engine('POST', '/alerts/test', {}, timeout=15.0)
        return self.reply(200, {'ok': True})
