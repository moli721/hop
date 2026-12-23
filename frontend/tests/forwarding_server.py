"""Hop with two machines that have forwarding, served on loopback with the built pages.

With HOP_FORWARDER_BIN it runs the real engine. Without, a scripted one that remembers what the
pages change; routes to 198.51.100.30 never come up, and one cleanup leaves something behind.
"""
import hashlib, hmac, json, os, pathlib, re, sys, threading, time
from urllib.parse import parse_qs

SERVER_DIR = pathlib.Path(__file__).resolve().parents[2] / 'backend' / 'server'
sys.path[:0] = [str(SERVER_DIR), str(SERVER_DIR / 'tests')]
from fake_engine import FakeEngine
from hop.forwarding.engine import engine_from_environment
from hop.monitoring.alerts import load_alert_config
from hop.nodes.enrollment import enrollment_preset, insert_node
from hop.server import HopServer

APPLY_SECONDS, DELETE_SECONDS, NODE_SECONDS = 0.7, 0.45, 0.4


def moment(seconds=0):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() + seconds))


SEEN = moment()
MACHINES = (
    {'id': 1, 'name': 'HK-Edge', 'host': '198.51.100.10', 'ipv6_address': '2001:db8:10::99', 'ipv6_capable': True, 'realm_version': '2.9.4'},
    {'id': 2, 'name': 'JP-Relay', 'host': '198.51.100.20', 'ipv6_address': '', 'ipv6_capable': False, 'realm_version': '2.9.4'},
)
CONNECTION = {'ssh_port': 22, 'ssh_user': 'root', 'auth_type': 'key', 'via_node_id': None, 'port_start': 10000, 'port_end': 65535,
              'arch': 'amd64', 'os_id': 'debian', 'init_system': 'systemd', 'udp_capable': True, 'skip_udp_probe': False,
              'ipv6_entry': '', 'host_key': '', 'status': 'online', 'last_seen': SEEN}


def proxy_node(uid, name, protocol='vless-reality', quota=0, used=0):
    return {'id': uid, 'node_id': 1, 'node_name': 'HK-Edge', 'name': name, 'protocol': protocol, 'port': 31000 + uid,
            'enabled': True, 'source': 'managed', 'status': 'running', 'service_name': 'sb', 'config_path': '',
            'base_quota_bytes': quota, 'top_up_bytes': 0, 'used_in': used // 5, 'used_out': used, 'period_days': 30,
            'period_started_at': '2026-12-01T00:00:00Z', 'period_ends_at': '2026-12-31T00:00:00Z', 'expires_at': '2099-01-10T00:00:00Z',
            'quota_paused_at': None, 'upload_limit_bps': 0, 'download_limit_bps': 0,
            'address_family': 'ipv4', 'public_host': '', 'public_port': 0}


class ScriptedEngine(FakeEngine):
    def __init__(self, app):
        super().__init__()
        self.answers.update({'GET /api/events': self.events, 'POST /api/telegram/auth': self.telegram_login, 'X-Hop-Auto-Apply': 'queued'})
        self.app = app
        self.nodes = [{**CONNECTION, **machine, 'resolved_ipv4': machine['host'], 'resolved_ipv6': machine['ipv6_address']} for machine in MACHINES]
        self.routes, self.users, self.sessions, self.used = {}, {1: proxy_node(1, 'Seed-v4', quota=100 << 30, used=21 << 30)}, set(), set()
        self.syncing, self.deleting, self.errors, self.reports = set(), set(), {}, []
        self.commands = []
        self.alerts = {'events': dict.fromkeys(('route_down', 'quota', 'expiry', 'node_offline', 'daily'), True),
                       'daily_hour': 9, 'excluded_nodes': {'node_offline': []}, 'telegram_control': False}
        self.audit = [{'id': 1, 'ts': SEEN, 'actor': 'admin', 'action': 'route.apply', 'target': '香港直连', 'detail': ''}]
        self.save_route({'name': '香港直连', 'target': '198.51.100.40:443', 'protocol': 'tcp+udp', 'node_ids': [1], 'entry_port': 21000,
                         'enabled': True, 'listen_ipv6': False, 'quota_bytes': 500 << 30, 'quota_reset_day': 1})
        self.set_running(self.routes[1], True)

    def save_route(self, body, rid=None):
        rid = rid or max(self.routes, default=0) + 1
        entry = body.get('entry_port') or 21000 + rid
        hops = [{'route_id': rid, 'hop_order': i, 'node_id': nid, 'relay_port': entry, 'latency_ms': None, 'latency_at': None,
                 'running': None, 'checked_at': None, 'reachable': None, 'reach_at': None} for i, nid in enumerate(body['node_ids'])]
        self.routes[rid] = {'id': rid, 'slug': f'r{rid}', 'quota_paused_at': None, **body, 'entry_port': entry, 'hops': hops}
        return self.routes[rid]

    def set_running(self, route, running):
        for hop in route['hops']:
            hop.update(running=running, reachable=running, checked_at=moment(), reach_at=moment(), latency_ms=31.5 if running else None)

    def report(self, kind, rid, ok, message):
        self.reports.append({'seq': len(self.reports) + 1, 'kind': kind, 'route_id': rid, 'ok': ok, 'message': message})

    def apply_later(self, route):
        def run():
            ok = not route['target'].startswith('198.51.100.30:')
            self.set_running(route, ok)
            self.errors.pop(str(route['id']), None)
            if not ok: self.errors[str(route['id'])] = 'realm port bind failed'
            self.report('apply_done' if ok else 'apply_error', route['id'], ok, '' if ok else f'链路 {route["name"]} 下发失败：realm port bind failed')
            self.syncing.discard(route['id'])
        self.syncing.add(route['id'])
        threading.Timer(APPLY_SECONDS, run).start()

    def delete_later(self, rid):
        name = self.routes.pop(rid)['name']
        def run():
            if name == '香港直连': self.report('delete_leftovers', rid, True, f'链路 {name} 已删除，但 HK-Edge 上还有残留：连接超时')
            else: self.report('delete_done', rid, True, '')
            self.deleting.discard(rid)
        self.deleting.add(rid)
        threading.Timer(DELETE_SECONDS, run).start()

    def telegram(self):
        with self.app.connection() as c:
            config = load_alert_config(c)
        return config['telegram'] if config['enabled'] and config['telegram']['enabled'] else {'bot_token': '', 'chat_id': ''}

    def telegram_login(self, asked):
        """The check Telegram documents: the fields, signed with a key made from the bot's token."""
        fields = {key: values[0] for key, values in parse_qs(asked.body['init_data']).items()}
        signature = fields.pop('hash', '')
        secret = hmac.new(b'WebAppData', self.telegram()['bot_token'].encode(), hashlib.sha256).digest()
        expected = hmac.new(secret, '\n'.join(f'{key}={fields[key]}' for key in sorted(fields)).encode(), hashlib.sha256).hexdigest()
        fresh = 0 <= time.time() - int(fields.get('auth_date', 0)) <= 300
        if (not self.alerts['telegram_control'] or signature != expected or signature in self.used or not fresh
                or str(json.loads(fields['user'])['id']) != self.telegram()['chat_id']):
            return 401, {'error': 'Telegram 身份验证失败，请重新打开面板'}
        self.used.add(signature)
        self.sessions.add(signature[::-1])
        return {'token': signature[::-1], 'expires_at': moment(1800)}

    def otherwise(self, asked):
        path, body = asked.path.removeprefix('/api'), asked.body
        if path.startswith('/telegram/'):
            path = path.removeprefix('/telegram')
            if asked.headers.get('Authorization', '').removeprefix('Bearer ') not in self.sessions:
                return 401, {'error': '请从 Telegram 重新打开面板'}
        call = f'{asked.method} {path}'
        ids = [int(part) for part in re.findall(r'/(\d+)', call)]
        what = re.sub(r'/\d+', '/#', call)
        routes = [route for rid, route in self.routes.items() if rid not in self.deleting]
        traffic = {'bytes_in': 3 << 30, 'bytes_out': 41 << 30, 'updated_at': SEEN, 'hop_order': 0, 'from_entry': True}
        days = [f'2026-12-{day:02}' for day in range(10, 24)]
        lists = {
            'GET /nodes': self.nodes, 'GET /routes': routes, 'GET /singbox/users': list(self.users.values()),
            'GET /agents': {str(m['id']): {'node_id': m['id'], 'installed_at': SEEN, 'last_report_at': SEEN, 'online': True, 'version': 'test', 'upgrade_error': ''} for m in MACHINES},
            'GET /status': [{'route_id': r['id'], 'name': r['name'], 'hops': [{**hop, 'node_name': MACHINES[hop['node_id'] - 1]['name'], 'listen': hop['relay_port']} for hop in r['hops']]} for r in routes],
            'GET /traffic': {str(r['id']): traffic for r in routes},
            'GET /traffic/daily': [{'day': day, 'bytes_in': (i + 1) << 28, 'bytes_out': (i * 7 % 11 + 2) << 29, 'counted': True} for i, day in enumerate(days)],
            'GET /routes/#/traffic': [{'day': day, 'bytes_in': (i + 1) << 27, 'bytes_out': (i * 5 % 7 + 1) << 28} for i, day in enumerate(days)],
            'GET /quotas': [{'route_id': r['id'], 'period_start': '2026-12-01T00:00:00Z', 'used_bytes': 44 << 30, 'measured': True} for r in routes if r['quota_bytes']],
            'GET /metrics': {str(m['id']): {
                'node_id': m['id'], 'cpu_percent': 12.5, 'cores': 2, 'cpu_model': 'AMD EPYC', 'mem_total': 2 << 30, 'mem_used': 700 << 20, 'swap_total': 0, 'swap_used': 0,
                'disk_total': 40 << 30, 'disk_used': 9 << 30, 'load1': 0.1, 'load5': 0.1, 'load15': 0.1, 'uptime_sec': 864000, 'kernel': '6.1.0', 'net_rx_bytes': 1 << 40, 'net_tx_bytes': 1 << 40,
                'net_rx_rate': 120000, 'net_tx_rate': 340000, 'mem_source': 'host', 'container': '', 'source': 'agent', 'collected_at': SEEN} for m in MACHINES},
            'GET /online-ips': {'window_sec': 120, 'routes': {}, 'singbox': {}, 'clients': [], 'blind': []},
            'GET /traffic-audit': {'items': [{'id': 1, 'at': SEEN, 'node': 'sb-1', 'name': 'Seed-v4', 'machine': 'HK-Edge', 'port': 31001, 'protocol': 'tcp', 'target': 'example.com:443',
                                              'client_ip': '203.0.113.7', 'client_where': '香港', 'client_isp': 'Example ISP', 'count': 3}],
                                   'page': 1, 'page_size': 50, 'total': 1, 'capacity': 100000, 'machines': ['HK-Edge']},
            'GET /subscriptions': {'subscriptions': [{'id': 1, 'name': '自用', 'enabled': True, 'status': 'running', 'link_available': True, 'quota_bytes': 0, 'used_bytes': 0, 'expires_at': None,
                                                      'created_at': SEEN, 'members': [{'node_id': 1, 'protocol': 'vless-reality', 'user_id': 1}] if 1 in self.users else [], 'info_nodes': False}]},
            'GET /subscriptions/candidates': {'nodes': [{'user_id': u['id'], **{key: u[key] for key in ('node_id', 'name', 'node_name', 'protocol', 'port')}} for u in self.users.values()]},
            'GET /subscriptions/#/link': {'token': 'test-link'}, 'GET /console/commands': self.commands, 'GET /audit': self.audit,
            'GET /alerts/settings': {'settings': self.alerts, 'telegram_ready': bool(self.telegram()['bot_token'] and self.telegram()['chat_id'])},
            'GET /routes/state': {'seq': len(self.reports), 'syncing_ids': list(self.syncing), 'deleting_ids': list(self.deleting), 'route_errors': self.errors,
                                  'events': self.reports[int(parse_qs(asked.query).get('since', ['0'])[0]):]},
            'POST /nodes/#/probe': {'facts': {'Arch': 'amd64', 'OSID': 'debian', 'InitSystem': 'systemd', 'RealmVersion': '2.9.4', 'Hostname': 'edge'}, 'udp': {'Supported': True, 'Method': '', 'Detail': ''}},
        }
        if what in lists: return lists[what]
        if what in ('POST /routes', 'PUT /routes/#'):
            route = self.save_route(body, *ids)
            self.apply_later(route)
            return route
        if what == 'DELETE /routes/#':
            self.delete_later(ids[0])
            return {'ok': True, 'leftovers': None}
        if what.startswith('POST /singbox/'): time.sleep(NODE_SECONDS)
        if what == 'POST /singbox/users':
            uid = max(self.users, default=0) + 1
            self.users[uid] = {**proxy_node(uid, body['name'], body['protocol'], body['quota_bytes']), **{key: body[key] for key in ('address_family', 'public_host', 'public_port')}}
            return self.users[uid]
        if what == 'POST /singbox/batch':
            for uid in body['user_ids'] if body['action'] == 'delete' else (): del self.users[uid]
            return 200, {'succeeded_count': len(body['user_ids']), 'skipped_count': 0, 'failed_count': 0, 'skipped': [], 'failed': []}
        if what == 'PUT /alerts/settings': self.alerts = body
        return {'ok': True}


def add_machines(app):
    columns = {key: value for key, value in CONNECTION.items() if key != 'last_seen'}
    with app.connection() as c:
        for machine in MACHINES:
            insert_node(c, {**enrollment_preset({}), 'name': machine['name']}, False)
            row = {**columns, 'auth_secret': b'', 'last_seen': SEEN, 'created_at': SEEN, 'updated_at': SEEN,
                   **{key: value for key, value in machine.items() if key != 'name'}}
            c.execute(f'INSERT INTO forwarding_nodes({",".join(row)}) VALUES({",".join("?" * len(row))})', tuple(row.values()))


db = pathlib.Path(sys.argv[1])
with HopServer(('127.0.0.1', 0), db, admin_username='admin', admin_password=os.environ['HOP_TEST_KEY'], auto_seed_cn=False) as app:
    app.public_url = f'http://127.0.0.1:{app.server_port}'
    add_machines(app)
    app.engine = engine_from_environment(db, app.public_url) if os.environ.get('HOP_FORWARDER_BIN') else ScriptedEngine(app).engine
    app.engine.start()
    while not app.engine.online(): time.sleep(0.1)
    print(app.public_url, flush=True)
    try:
        app.serve_forever()
    finally:
        app.engine.stop()
