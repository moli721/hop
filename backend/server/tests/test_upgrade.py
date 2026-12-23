"""Data of older versions is carried over, or stays exactly as it is."""
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from hop import upgrade
from hop.database import prepare_database
from hop.schema import SCHEMA_VERSION
from hop.server import HopServer
from hop.upgrade import UpgradeRefused

DATA = Path(__file__).parent / 'data'
AT = '2026-12-01 03:04:05.6 +0000 UTC'
# Hop's machine 1 is the forwarding service's machine 2 and the other way round; only the
# forwarding service knows its machine 3.
HK, TOKYO, WATCHED, NAT = 1, 2, 3, 6


def dump(file: Path) -> list[str]:
    with closing(sqlite3.connect(file)) as c:
        return list(c.iterdump())


def insert(c: sqlite3.Connection, table: str, **columns) -> None:
    c.execute(f'INSERT INTO {table}({",".join(columns)}) VALUES({",".join("?" * len(columns))})', tuple(columns.values()))


class UpgradeTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.db, self.old = self.dir / 'hop.sqlite3', self.dir / 'forwarder' / 'forwarder.db'
        self.old.parent.mkdir()
        (self.old.parent / 'master.key').write_text('ab' * 32)
        (self.old.parent / 'bridge.secret').write_text('cd' * 32)
        with closing(sqlite3.connect(self.db)) as c, c:
            c.executescript((DATA / 'hop-2.1.sql').read_text())
            self.fill_hop(c)
        with closing(sqlite3.connect(self.old)) as c, c:
            c.executescript((DATA / 'forwarder-2.1.sql').read_text())
            self.fill_forwarder(c)
        quiet = self.assertLogs(level='WARNING')
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)
        upgrade.logging.warning('test')

    def fill_hop(self, c: sqlite3.Connection) -> None:
        for nid, name in ((HK, '香港'), (TOKYO, '东京'), (WATCHED, '只监控')):
            insert(c, 'nodes', id=nid, name=name, provider='', location='', specs='', price='$5/月', published=1,
                   sort_order=nid, public_ipv4=f'203.0.113.{nid}', agent_hash=f'a{nid}')
        c.execute('UPDATE node_id_counter SET last_id=5')  # two machines were deleted
        c.executemany('INSERT INTO forwarder_node_links VALUES(?,?,1,1)', [(HK, 2), (TOKYO, 1)])
        c.execute("INSERT INTO forwarder_pending_tickets VALUES('k','t',3,1)")
        insert(c, 'singbox_user_profiles', forwarder_user_id=11, address_family='ipv6', public_host='nat.example.test',
               public_port=30443, updated_at=1)
        insert(c, 'node_traffic_daily', node_id=HK, day_date='2026-12-01', rx_bytes=5, tx_bytes=6, peak_rx_bps=0,
               peak_rx_at=0, peak_tx_bps=0, peak_tx_at=0, updated_at=1)
        insert(c, 'latency_samples', node_id=HK, target_id=1, family='ipv4', bucket=60, measured_at=60, status='ok', rtt_ms=9.5)
        c.execute("INSERT INTO admin_sessions(hash,expires) VALUES('s',4102444800)")
        c.executemany('INSERT INTO audit_events(id,at,action) VALUES(?,1,?)', [(1, 'forwarder_ssh_deploy'), (2, 'edit')])
        c.execute("INSERT INTO app_settings VALUES('alert_config','{\"telegram\":{}}')")
        c.execute("INSERT INTO target_nodes(target_id,node_id) VALUES(77,88)")  # left over from long ago

    def fill_forwarder(self, c: sqlite3.Connection) -> None:
        for nid, name, via, order in ((1, '东京', None, 2), (2, '香港', None, 1), (3, 'NAT 入口', 2, 3)):
            insert(c, 'nodes', id=nid, name=name, host=f'198.51.100.{nid}', ssh_port=2200 + nid, ssh_user='root', auth_type='key',
                   auth_secret=f'sealed{nid}'.encode(), via_node_id=via, port_start=10000, port_end=20000, status='online',
                   last_seen=AT, created_at=AT, updated_at=AT, sort_order=order, skip_udp_probe=int(nid == 3),
                   ipv6_entry='2001:db8::3' if nid == 3 else '')
        c.executemany('INSERT INTO node_agents VALUES(?,?,?,?)', [(1, 'h1', AT, AT), (3, 'h3', AT, None)])
        insert(c, 'routes', id=4, name='单跳', target='192.0.2.1:443', protocol='tcp', created_at=AT, updated_at=AT, slug='r4', sort_order=2)
        insert(c, 'routes', id=5, name='三跳', target='192.0.2.2:443', protocol='tcp+udp', created_at=AT, updated_at=AT, slug='r5',
               quota_bytes=10**9, sort_order=1)
        c.executemany('INSERT INTO route_hops(route_id,hop_order,node_id,relay_port) VALUES(?,?,?,?)',
                      [(4, 0, 1, 10001), (5, 0, 3, 10002), (5, 1, 2, 10002), (5, 2, 1, 10002)])
        c.execute('INSERT INTO route_traffic VALUES(4,0,111,222,1,2,?)', (AT,))
        c.execute("INSERT INTO route_traffic_daily VALUES(4,'2026-12-01',11,22)")
        for uid, nid, source in ((10, 1, 'managed'), (11, 3, 'managed'), (12, 2, 'external')):
            insert(c, 'singbox_users', id=uid, node_id=nid, name=f'u{uid}', protocol='vless-reality', port=20000 + uid,
                   source=source, config_blob=b'sealed', base_quota_bytes=100, period_started_at=AT, period_ends_at=AT,
                   created_at=AT, updated_at=AT, upload_limit_bps=50_000_000, used_in=7)
        insert(c, 'subscriptions', id=2, name='订阅', enabled=1, status='active', quota_bytes=0, created_at=AT,
               token_hash=b'h' * 32, token_secret=b'sealed', mode='collection')
        c.executemany('INSERT INTO subscription_members VALUES(2,?,?,?,0,0)', [(10, 1, 'vless-reality'), (11, 3, 'vless-reality')])
        c.execute("INSERT INTO console_commands VALUES(1,'看日志','journalctl',?)", (AT,))
        for i, (action, target) in enumerate((('node.probe', '1'), ('route.apply', '1'), ('node.probe', '99'),
                                              ('node.rename', '2'), ('telegram.configure', '')), 1):
            insert(c, 'audit_logs', id=i, ts=AT, actor='admin', action=action, target=target)
        c.execute("INSERT INTO telegram_integration VALUES(1,x'00')")
        c.executemany('INSERT INTO settings VALUES(?,?)', [
            ('alerts', json.dumps({'events': {'node_offline': True, 'route_down': True, 'quota': False, 'expiry': True, 'daily': False},
                                   'daily_hour': 7, 'excluded_nodes': {'node_offline': [1, 99]}})),
            ('alerts.daily_sent', '2026-12-22')])
        insert(c, 'enroll_tokens', token='t', name='x', host='', ssh_port=22, ssh_user='root', port_start=1, port_end=2,
               private_key=b'k', authorized_key='k', expires_at=AT, created_at=AT)
        c.execute("UPDATE sqlite_sequence SET seq=9 WHERE name='routes'")

    def edit(self, file: Path, sql: str) -> None:
        with closing(sqlite3.connect(file)) as c, c:
            c.executescript(sql)

    def rows(self, sql: str) -> list[tuple]:
        with closing(sqlite3.connect(self.db)) as c:
            return c.execute(sql).fetchall()

    def setting(self, key: str) -> object:
        found = self.rows(f"SELECT value FROM app_settings WHERE key='{key}'")
        return json.loads(found[0][0]) if found else None

    def test_everything_is_carried_over(self) -> None:
        before = dump(self.db), dump(self.old)
        prepare_database(self.db)
        self.assertEqual(self.rows('PRAGMA user_version'), [(SCHEMA_VERSION,)])

        # Machines
        self.assertEqual(self.rows('SELECT id,name,published,price FROM nodes ORDER BY sort_order'), [
            (HK, '香港', 1, '$5/月'), (TOKYO, '东京', 1, '$5/月'), (WATCHED, '只监控', 1, '$5/月'), (NAT, 'NAT 入口', 0, '')])
        self.assertEqual({key for raw, in self.rows('SELECT tests_config_json FROM nodes') for key, on in json.loads(raw).items() if on},
                         {'block', 'ipquality', 'bgp', 'benchmark', 'speedtest'})
        self.assertEqual(self.rows('SELECT id,host,ssh_port,CAST(auth_secret AS TEXT),via_node_id,skip_udp_probe,ipv6_entry,last_seen '
                                   'FROM forwarding_nodes ORDER BY id'), [
            (HK, '198.51.100.2', 2202, 'sealed2', None, 0, '', AT), (TOKYO, '198.51.100.1', 2201, 'sealed1', None, 0, '', AT),
            (NAT, '198.51.100.3', 2203, 'sealed3', HK, 1, '2001:db8::3', AT)])
        self.assertEqual(self.rows('SELECT node_id,token_hash FROM forwarding_agents ORDER BY node_id'), [(TOKYO, 'h1'), (NAT, 'h3')])
        self.assertEqual(self.rows('SELECT last_id FROM node_id_counter'), [(NAT,)])

        # Routes and what went through them
        self.assertEqual(self.rows('SELECT id,name,slug,quota_bytes FROM routes ORDER BY sort_order'),
                         [(5, '三跳', 'r5', 10**9), (4, '单跳', 'r4', None)])
        self.assertEqual(self.rows('SELECT route_id,node_id,relay_port FROM route_hops ORDER BY route_id,hop_order'),
                         [(4, TOKYO, 10001), (5, NAT, 10002), (5, HK, 10002), (5, TOKYO, 10002)])
        self.assertEqual(self.rows('SELECT bytes_in,bytes_out,raw_in,raw_out FROM route_traffic'), [(111, 222, 1, 2)])
        self.assertEqual(self.rows('SELECT * FROM route_traffic_daily'), [(4, '2026-12-01', 11, 22)])

        # Proxy nodes and subscriptions
        self.assertEqual(self.rows('SELECT id,node_id,source,used_in,upload_limit_bps,address_family,public_host,public_port '
                                   'FROM singbox_users ORDER BY id'), [
            (10, TOKYO, 'managed', 7, 50_000_000, '', '', 0), (11, NAT, 'managed', 7, 50_000_000, 'ipv6', 'nat.example.test', 30443),
            (12, HK, 'external', 7, 50_000_000, '', '', 0)])
        self.assertEqual(self.rows('SELECT id,name,CAST(token_hash AS TEXT) FROM subscriptions'), [(2, '订阅', 'h' * 32)])
        self.assertEqual(self.rows('SELECT user_id,node_id FROM subscription_members ORDER BY user_id'), [(10, TOKYO), (11, NAT)])

        # The rest
        self.assertEqual(self.rows('SELECT action,target FROM forwarding_audit ORDER BY id'), [
            ('node.probe', str(TOKYO)), ('route.apply', '1'), ('node.probe', '99'), ('node.rename', str(HK)), ('telegram.configure', '')])
        self.assertEqual(self.rows('SELECT name,command FROM console_commands'), [('看日志', 'journalctl')])
        self.assertEqual(self.rows('SELECT count(*) FROM enroll_tokens'), [(0,)])
        self.assertEqual(self.rows('SELECT action FROM audit_events ORDER BY id'), [('forwarding_ssh_deploy',), ('edit',)])
        self.assertEqual(self.rows('SELECT hash,console_unlocked FROM admin_sessions'), [('s', 0)])
        self.assertEqual(self.rows('SELECT rtt_ms FROM latency_samples'), [(9.5,)])
        self.assertEqual(self.rows('SELECT rx_bytes FROM node_traffic_daily'), [(5,)])
        self.assertEqual(self.setting('forwarding_reinstall_agents'), [TOKYO, NAT])
        self.assertEqual(self.setting('forwarding_alerts'), {
            'events': {'node_offline': True, 'route_down': True, 'quota': False, 'expiry': True, 'daily': False},
            'daily_hour': 7, 'excluded_nodes': {'node_offline': [TOKYO]}, 'telegram_control': True})
        self.assertEqual(self.rows("SELECT value FROM app_settings WHERE key='forwarding_alerts_daily_sent'"), [('2026-12-22',)])
        self.assertEqual(self.rows("SELECT count(*) FROM app_settings WHERE key LIKE 'migrated%' OR key LIKE '%backfilled%'"), [(0,)])
        self.assertEqual(self.rows("SELECT name FROM sqlite_master WHERE name LIKE 'forwarder%' OR name LIKE '%profiles'"), [])

        # Ids that were in use once are not handed out again.
        self.edit(self.db, "INSERT INTO routes(name,target,protocol,created_at,updated_at,slug) VALUES('new','a:1','tcp','','','new')")
        self.assertEqual(self.rows("SELECT id FROM routes WHERE name='new'"), [(10,)])

        # The structure is the one of a new installation.
        new = self.dir / 'new.sqlite3'
        prepare_database(new)
        with closing(sqlite3.connect(new)) as c, closing(sqlite3.connect(self.db)) as mine:
            for (table,) in c.execute("SELECT name FROM sqlite_master WHERE type='table'"):
                columns = [{(row[1], row[2], row[3], row[4]) for row in d.execute(f'PRAGMA table_info({table})')} for d in (c, mine)]
                self.assertEqual(*columns, table)
            indexes = [{row[0] for row in d.execute("SELECT name FROM sqlite_master WHERE type='index'")} for d in (c, mine)]
            self.assertEqual(indexes[0] - indexes[1], set())

        # Both databases are kept as they were.
        self.assertEqual(sorted(p.name for p in self.old.parent.iterdir()), ['master.key'])
        backups = self.dir / 'backups'
        self.assertEqual(dump(backups / 'hop-before-3.0.sqlite3'), before[0])
        self.assertEqual(dump(backups / 'hop-forwarder-before-3.0.sqlite3'), before[1])
        self.assertEqual(dump(backups / 'forwarder.db'), before[1])

        # Starting again changes nothing, and the admin shows the machines with their forwarding.
        after = dump(self.db)
        prepare_database(self.db)
        self.assertEqual(dump(self.db), after)
        with HopServer(('127.0.0.1', 0), self.db, 'k' * 43, auto_seed_cn=False) as app, app.connection() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM forwarding_nodes').fetchone()[0], 3)

    def test_a_failure_changes_nothing_and_can_be_repeated(self) -> None:
        before = dump(self.db), dump(self.old)
        for step in ('_import_alerts', '_drop_leftovers'):
            with self.subTest(step=step), patch.object(upgrade, step, side_effect=sqlite3.OperationalError('disk full')):
                self.assertRaises(sqlite3.OperationalError, prepare_database, self.db)
            self.assertEqual((dump(self.db), dump(self.old)), before)
        self.edit(self.old, 'INSERT INTO route_hops(route_id,hop_order,node_id,relay_port) VALUES(4,1,44,9)')
        with self.assertRaisesRegex(UpgradeRefused, 'route_hops'):
            prepare_database(self.db)
        self.assertEqual(dump(self.db), before[0])
        self.edit(self.old, 'DELETE FROM route_hops WHERE node_id=44')
        prepare_database(self.db)
        self.assertEqual(self.rows('SELECT count(*) FROM route_hops'), [(4,)])
        self.assertEqual(sorted(p.name for p in (self.dir / 'backups').iterdir()),
                         ['forwarder.db', 'hop-before-3.0.sqlite3', 'hop-forwarder-before-3.0.sqlite3'])

    def test_other_versions_are_refused_untouched(self) -> None:
        def refused(message: str) -> None:
            before = dump(self.db)
            with self.assertRaisesRegex(UpgradeRefused, message):
                prepare_database(self.db)
            self.assertEqual(dump(self.db), before)
            self.assertFalse((self.dir / 'backups').exists())

        for file, broken, mended in (
            (self.db, "DELETE FROM app_settings WHERE key='migrated_route_nodes_v1'",
             "INSERT INTO app_settings VALUES('migrated_route_nodes_v1','1')"),
            (self.db, 'ALTER TABLE nodes RENAME COLUMN tests_config_json TO t', 'ALTER TABLE nodes RENAME COLUMN t TO tests_config_json'),
            (self.db, 'ALTER TABLE forwarder_node_links RENAME TO flux_node_links', 'ALTER TABLE flux_node_links RENAME TO forwarder_node_links'),
            (self.old, 'UPDATE schema_version SET version=102', 'UPDATE schema_version SET version=103'),
        ):
            with self.subTest(broken=broken):
                self.edit(file, broken)
                refused('先升级到 2.2.0')
                self.edit(file, mended)
        self.edit(self.db, f'PRAGMA user_version={SCHEMA_VERSION + 1}')
        refused('更新的 Hop 版本')
        self.edit(self.db, 'PRAGMA user_version=0')
        key = self.old.parent / 'master.key'
        key.rename(self.dir / 'elsewhere')
        refused('主密钥')
        self.old.rename(self.dir / 'elsewhere.db')
        refused('找不到转发服务的数据')

        one = self.dir / 'one'
        one.mkdir()
        (one / 'pulse.sqlite3').touch()
        with self.assertRaisesRegex(UpgradeRefused, '1.x'):
            prepare_database(one / 'hop.sqlite3')

    def test_nobody_starts_getting_messages_because_of_the_upgrade(self) -> None:
        self.edit(self.old, "INSERT INTO audit_logs(ts,actor,action) VALUES('','admin','telegram.unbind')")
        prepare_database(self.db)
        alerts = self.setting('forwarding_alerts')
        self.assertEqual((set(alerts['events'].values()), alerts['telegram_control']), ({False}, False))

    def test_without_forwarding(self) -> None:
        self.old.unlink()
        self.edit(self.db, 'DELETE FROM forwarder_node_links; DELETE FROM singbox_user_profiles')
        prepare_database(self.db)
        self.assertEqual(self.rows('SELECT count(*) FROM nodes'), [(3,)])
        self.assertEqual(self.rows('SELECT count(*) FROM forwarding_nodes'), [(0,)])
        self.assertIsNone(self.setting('forwarding_reinstall_agents'))

    def test_files_that_were_kept_elsewhere(self) -> None:
        moved = self.dir / 'other.db'
        self.old.rename(moved)
        (self.old.parent / 'master.key').unlink()
        with patch.dict(os.environ, {'HOP_FORWARDER_DB': str(moved), 'HOP_FORWARDER_MASTER_KEY': 'cd' * 32}):
            prepare_database(self.db)
        key = self.old.parent / 'master.key'
        self.assertEqual((key.read_text(), key.stat().st_mode & 0o777), ('cd' * 32 + '\n', 0o600))
        self.assertFalse(moved.exists())
        self.assertEqual(self.rows('SELECT count(*) FROM forwarding_nodes'), [(3,)])


if __name__ == '__main__':
    unittest.main()
