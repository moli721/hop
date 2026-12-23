"""Carries the data of older versions over, once.

Up to 3.1 the machines of three checks were lists in the settings of those
checks, four other checks were ticked on the machine, and speed tests ran
everywhere. Now every check is ticked on the machine.

The rest is about the two databases of Hop 2.1, which became a single one.

In 2.1 port forwarding ran as a service of its own: it had its own list of
machines, with ids of its own, in forwarder/forwarder.db, and Hop kept a table
of which machine was which. Now a machine has one id everywhere.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from hop.backups import backups_dir_for, ensure_backup_disk_space, online_sqlite_copy
from hop.errors import Problem
from hop.forwarding.engine import forwarding_data_dir
from hop.monitoring.traffic_ledger import serialize_tests_config
from hop.schema import COUNTERS, SCHEMA, SCHEMA_VERSION, read_setting, stored_dict, write_setting

FORWARDER_VERSION = 103
# What the last step of 2.1 left behind; without all of them the database is older.
MARKERS = (
    'traffic_daily_backfilled_v1', 'migrated_24h_speed_route_v1', 'migrated_route_nodes_v1',
)
# The first start with built-in targets set this one, so it can be missing.
OTHER_MARKERS = ('migrated_auto_builtin_targets_v1',)
# old table, new table, columns that hold the id of a machine
FORWARDER_TABLES = (
    ('nodes', 'forwarding_nodes', ('id', 'via_node_id')),
    ('node_agents', 'forwarding_agents', ('node_id',)),
    ('routes', 'routes', ()),
    ('route_hops', 'route_hops', ('node_id',)),
    ('route_traffic', 'route_traffic', ()),
    ('route_traffic_daily', 'route_traffic_daily', ()),
    ('audit_logs', 'forwarding_audit', ()),
    ('console_commands', 'console_commands', ()),
    ('singbox_users', 'singbox_users', ('node_id',)),
    ('subscriptions', 'subscriptions', ()),
    ('subscription_members', 'subscription_members', ('node_id',)),
)
# These log entries name a machine by its old id.
AUDIT_BY_ID = (
    'node.install_agent', 'node.remove_agent', 'node.install_realm', 'node.delete', 'node.probe', 'node.rename',
    'enroll.reinstall_ticket', 'singbox.scan',
)


class UpgradeRefused(Problem):
    """The data cannot be used as it is. Nothing was changed."""

    def __init__(self, message: str) -> None:
        super().__init__(500, message)


def upgrade_from_3_1(c: sqlite3.Connection) -> None:
    c.execute('BEGIN IMMEDIATE')
    try:
        _tick_checks_on_machines(c)
        c.execute(f'PRAGMA user_version={SCHEMA_VERSION}')
        c.execute('COMMIT')
    except BaseException:
        c.execute('ROLLBACK')
        raise


def _tick_checks_on_machines(c: sqlite3.Connection) -> None:
    chosen = {}
    for check, setting in (('cn', 'cn_latency_display'), ('intl', 'intl_latency_config'), ('route', 'route_config')):
        value = read_setting(c, setting)
        chosen[check] = value.get('node_ids') or ()
        if 'node_ids' in value:
            del value['node_ids']
            write_setting(c, setting, value)
    for nid, raw in c.execute('SELECT id,tests_config_json FROM nodes').fetchall():
        old = stored_dict(raw)
        ticks = {key: old.get(key) is not False for key in ('ipquality', 'bgp', 'block', 'benchmark')}
        # A machine that was set to save traffic was still tested for speed, as nothing could be ticked for that.
        ticks['speedtest'] = ticks['ipquality'] or ticks['bgp'] or ticks['benchmark']
        ticks.update((check, nid in machines) for check, machines in chosen.items())
        c.execute('UPDATE nodes SET tests_config_json=? WHERE id=?', (serialize_tests_config(ticks), nid))


def upgrade_from_2_1(db: Path, c: sqlite3.Connection) -> None:
    """Bring `db`, open as `c`, up to 3.0 in one transaction. A failure leaves everything as it was."""
    _check_main_database(c)
    old = Path(os.environ.get('HOP_FORWARDER_DB', '').strip() or forwarding_data_dir(db) / 'forwarder.db')
    if old.is_file():
        _check_forwarder_database(old)
        _keep_master_key(old, forwarding_data_dir(db) / 'master.key')
    elif c.execute('SELECT 1 FROM forwarder_node_links').fetchone():
        raise UpgradeRefused(f'找不到转发服务的数据（{old}）。请把它放回原处再启动，否则链路和代理节点会丢失。')
    else:
        old = None

    logging.warning('Upgrading the data of Hop 2.1 to 3.0')
    backups = backups_dir_for(db)
    backups.mkdir(mode=0o700, parents=True, exist_ok=True)
    for source, name in ((db, 'hop'), (old, 'hop-forwarder')):
        if source:
            _snapshot(source, backups / f'{name}-before-3.0.sqlite3')

    # Other databases cannot be attached inside a transaction.
    if old:
        c.execute('ATTACH ? AS forwarder', (str(old),))
    try:
        # Leaves the transaction open: everything up to the COMMIT below is one step.
        c.executescript(f'BEGIN IMMEDIATE;{SCHEMA}{COUNTERS}')
        c.execute('ALTER TABLE admin_sessions ADD COLUMN console_unlocked INTEGER NOT NULL DEFAULT 0')
        if old:
            _import_forwarder(c)
        _drop_leftovers(c)
        _tick_checks_on_machines(c)
        broken = [table for _, table, _ in FORWARDER_TABLES if c.execute(f'PRAGMA main.foreign_key_check({table})').fetchone()]
        if broken:
            raise UpgradeRefused(f'转发服务的数据前后对不上（{"、".join(broken)}），没有升级，数据保持原样。')
        c.execute(f'PRAGMA user_version={SCHEMA_VERSION}')
        c.execute('COMMIT')
    except BaseException:
        if c.in_transaction:
            c.execute('ROLLBACK')
        raise
    if old:
        try:
            c.execute('DETACH forwarder')
            for file in old.parent.glob(f'{old.name}*'):
                file.replace(backups / file.name)
            # What the two programs of 2.1 knew each other by.
            (forwarding_data_dir(db) / 'bridge.secret').unlink(missing_ok=True)
        except (OSError, sqlite3.Error) as exc:
            logging.warning('%s is not used any more but could not be moved to %s: %s', old, backups, exc)
    logging.warning('Upgraded to 3.0. The data from before is in %s', backups)


def _columns(c: sqlite3.Connection, table: str, schema: str = 'main') -> list[str]:
    return [row[1] for row in c.execute(f'PRAGMA {schema}.table_info({table})')]


def _check_main_database(c: sqlite3.Connection) -> None:
    """Refuse every structure but the one of 2.1."""
    with closing(sqlite3.connect(':memory:')) as new:
        new.executescript(SCHEMA)
        tables = [row[0] for row in new.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        wanted = {table: set(_columns(new, table)) for table in tables}
    for _, table, _ in FORWARDER_TABLES:
        del wanted[table]
    del wanted['enroll_tokens']
    wanted['admin_sessions'].remove('console_unlocked')
    wanted['forwarder_node_links'] = {'monitor_node_id', 'forwarder_node_id'}
    wanted['singbox_user_profiles'] = {'forwarder_user_id', 'address_family', 'public_host', 'public_port'}
    complete = all(columns <= set(_columns(c, table)) for table, columns in wanted.items())
    if complete:
        done = {row[0] for row in c.execute('SELECT key FROM app_settings')}
        complete = done.issuperset(MARKERS)
    if not complete:
        raise UpgradeRefused('这份数据来自 2.1.0 以前的版本。请先升级到 2.2.0 并启动一次，再升级到 3.0。')


def _check_forwarder_database(old: Path) -> None:
    try:
        with closing(sqlite3.connect(old, timeout=25)) as c:
            version = c.execute('SELECT version FROM schema_version').fetchone()
    except sqlite3.DatabaseError as exc:
        raise UpgradeRefused(f'转发服务的数据读不出来（{old}）：{exc}') from exc
    if version != (FORWARDER_VERSION,):
        raise UpgradeRefused('转发服务的数据来自 2.1.0 以前的版本。请先升级到 2.2.0 并启动一次，再升级到 3.0。')


def _keep_master_key(old: Path, file: Path) -> None:
    """Put a master key that came from the environment where the engine looks for it now."""
    if file.is_file():
        return
    other = os.environ.get('HOP_FORWARDER_MASTER_KEY_FILE', '').strip()
    key = Path(other).read_text() if other and Path(other).is_file() else os.environ.get('HOP_FORWARDER_MASTER_KEY', '')
    if key.strip():
        file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with open(os.open(file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w') as target:
            target.write(key.strip() + '\n')
        return
    with closing(sqlite3.connect(old, timeout=25)) as c:
        if c.execute('SELECT 1 FROM nodes').fetchone():
            raise UpgradeRefused(f'找不到转发服务的主密钥（{file}），没有它就解不开机器的登录信息。请把它放回原处再启动。')


def _snapshot(source: Path, target: Path) -> None:
    """A checked copy. A start that failed leaves one behind, which the next attempt replaces."""
    draft = target.with_name(f'.{target.name}.tmp')
    draft.unlink(missing_ok=True)
    try:
        ensure_backup_disk_space(target.parent, source, compress=False)
        online_sqlite_copy(source, draft)
    except (OSError, RuntimeError, sqlite3.Error) as exc:
        draft.unlink(missing_ok=True)
        raise UpgradeRefused(f'升级前没能备份数据，所以没有升级：{exc}') from exc
    draft.chmod(0o600)
    draft.replace(target)


def _import_forwarder(c: sqlite3.Connection) -> None:
    _match_machines(c)
    for source, target, node_columns in FORWARDER_TABLES:
        there = _columns(c, source, 'forwarder')
        columns = [name for name in _columns(c, target) if name in there]
        # The id of a machine that is not there becomes negative, for foreign_key_check to find.
        values = [
            f'COALESCE((SELECT new FROM machine_ids WHERE old=t.{name}),-t.{name})' if name in node_columns else name
            for name in columns
        ]
        c.execute(f'INSERT INTO main.{target}({",".join(columns)}) SELECT {",".join(values)} FROM forwarder.{source} t')
        # An id that was in use once is not handed out again.
        sequence = c.execute('SELECT seq FROM forwarder.sqlite_sequence WHERE name=?', (source,)).fetchone()
        if sequence and source != 'nodes':
            c.execute('DELETE FROM main.sqlite_sequence WHERE name=?', (target,))
            c.execute('INSERT INTO main.sqlite_sequence(name,seq) VALUES(?,?)', (target, sequence[0]))
    c.execute(
        'UPDATE forwarding_audit SET target=(SELECT new FROM machine_ids WHERE old=target) '
        f'WHERE action IN ({",".join("?" * len(AUDIT_BY_ID))}) AND target IN (SELECT CAST(old AS TEXT) FROM machine_ids)',
        AUDIT_BY_ID)
    c.execute(
        'UPDATE singbox_users SET address_family=p.address_family, public_host=p.public_host, public_port=p.public_port '
        'FROM singbox_user_profiles p WHERE p.forwarder_user_id=singbox_users.id')
    _import_alerts(c)
    # The program on these machines talks to an address that is gone. The engine installs it again.
    agents = [row[0] for row in c.execute('SELECT node_id FROM forwarding_agents ORDER BY node_id')]
    if agents:
        write_setting(c, 'forwarding_reinstall_agents', json.dumps(agents))


def _match_machines(c: sqlite3.Connection) -> None:
    """Fill machine_ids; a machine only the forwarding service knew becomes an unpublished one of Hop."""
    c.execute('CREATE TEMP TABLE machine_ids(old INTEGER PRIMARY KEY, new INTEGER NOT NULL UNIQUE)')
    c.execute('INSERT INTO machine_ids SELECT f.id,h.id FROM forwarder_node_links '
              'JOIN forwarder.nodes f ON f.id=forwarder_node_id JOIN main.nodes h ON h.id=monitor_node_id')
    unknown = c.execute('SELECT id,name FROM forwarder.nodes WHERE id NOT IN (SELECT old FROM machine_ids) '
                        'ORDER BY sort_order,id').fetchall()
    for old, name in unknown:
        new = c.execute('UPDATE node_id_counter SET last_id=max(last_id,COALESCE((SELECT max(id) FROM main.nodes),0))+1 '
                        'RETURNING last_id').fetchone()[0]
        c.execute("INSERT INTO main.nodes(id,name,provider,location,specs,price,sort_order) "
                  "SELECT ?,?,'','','','',COALESCE(max(sort_order),0)+1 FROM main.nodes", (new, name))
        c.execute('INSERT INTO machine_ids VALUES(?,?)', (old, new))


def _import_alerts(c: sqlite3.Connection) -> None:
    """Keep the choices of who had bound the bot; nobody else starts getting messages because of the upgrade."""
    settings = dict(c.execute('SELECT key,value FROM forwarder.settings').fetchall())
    saved = stored_dict(settings.get('alerts'))
    last = c.execute("SELECT action FROM forwarder.audit_logs WHERE action IN ('telegram.unbind','telegram.configure',"
                     "'telegram.bridge_sync','telegram.bind_requested') ORDER BY id DESC").fetchone()
    bound = bool(c.execute('SELECT 1 FROM forwarder.telegram_integration').fetchone()
                 ) and not (last and last[0] == 'telegram.unbind')
    events = stored_dict(saved.get('events'))
    excluded = saved.get('excluded_nodes')
    muted = excluded.get('node_offline') if isinstance(excluded, dict) else saved.get('muted_nodes')
    ids = dict(c.execute('SELECT old,new FROM machine_ids').fetchall())
    write_setting(c, 'forwarding_alerts', {
        'events': {name: bound and events.get(name) is not False
                   for name in ('node_offline', 'route_down', 'quota', 'expiry', 'daily')},
        'daily_hour': saved.get('daily_hour', 9),
        'excluded_nodes': {'node_offline': [ids[old] for old in muted or () if old in ids]},
        'telegram_control': bound,
    })
    if 'alerts.daily_sent' in settings:
        write_setting(c, 'forwarding_alerts_daily_sent', settings['alerts.daily_sent'])


def _drop_leftovers(c: sqlite3.Connection) -> None:
    for (table,) in c.execute("SELECT name FROM main.sqlite_master WHERE type='table' AND "
                              "(name LIKE 'forwarder\\_%' ESCAPE '\\' OR name='singbox_user_profiles')").fetchall():
        c.execute(f'DROP TABLE main.{table}')
    c.execute("UPDATE audit_events SET action='forwarding_'||substr(action,11) WHERE action LIKE 'forwarder\\_%' ESCAPE '\\'")
    markers = MARKERS + OTHER_MARKERS
    c.execute(f'DELETE FROM app_settings WHERE key IN ({",".join("?" * len(markers))})', markers)
