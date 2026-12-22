"""Command line: run the service, reset the password, issue install commands."""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
import sqlite3
import sys
import time
from contextlib import closing, contextmanager
from pathlib import Path
from threading import stack_size as thread_stack_size
from urllib.parse import urlsplit

from hop.accounts import ensure_admin_account, reset_admin_password_in_db, secret
from hop.audit import audit
from hop.errors import Problem
from hop.forwarding.bridge import (
    ForwarderBridgeClient, ensure_forwarder_bridge_schema, reconcile_forwarder_links,
)
from hop.nodes.agents import REGISTER_SECONDS, parse_semver, read_latest_agent_version
from hop.nodes.enrollment import build_monitor_install_shell, enrollment_preset, store_enrollment
from hop.paths import AGENT_SCRIPT, DATA_DIR, RESET_PASSWORD_COMMAND
from hop.schema import ADMIN_SCHEMA, SCHEMA
from hop.server import HopServer


def _resolve_cli_db(explicit_db: str | None) -> Path:
    """Resolve the SQLite path for CLI commands (flag -> HOP_DB -> systemd default -> local)."""
    if explicit_db:
        return Path(explicit_db)
    env_db = os.environ.get('HOP_DB', '').strip()
    if env_db:
        return Path(env_db)
    systemd_db = Path('/var/lib/hop/hop.sqlite3')
    if systemd_db.exists():
        return systemd_db
    return DATA_DIR / 'hop.sqlite3'


def _print_credentials_box(title: str, username: str, password: str, admin_url: str | None = None) -> None:
    """Print clearly formatted admin login credentials to stdout."""
    lines = [
        f'  {title}',
        '  ' + '-' * 54,
        f'  登录账号 : {username}',
        f'  登录密码 : {password}',
    ]
    if admin_url:
        lines.append(f'  后台地址 : {admin_url}')
    lines.extend([
        f'  重置命令 : {RESET_PASSWORD_COMMAND}',
        '  ' + '-' * 54,
        '  提示：请妥善保存密码，登录后可在「个人中心」随时修改。',
    ])
    print('\n' + '\n'.join(lines) + '\n', flush=True)


def _validate_origin_url(url: str, env_name: str) -> str:
    """Validate an HTTPS origin URL (or HTTP loopback for local tests)."""
    cleaned = url.strip().rstrip('/')
    raw = urlsplit(cleaned)
    if (
        not re.fullmatch(r'https?://[A-Za-z0-9.\-:\[\]]+', cleaned)
        or raw.username
        or raw.path
        or raw.query
        or raw.fragment
        or not raw.hostname
        or (raw.scheme != 'https' and raw.hostname not in ('127.0.0.1', 'localhost', '::1'))
    ):
        raise SystemExit(f'{env_name} must be an HTTPS origin (HTTP loopback for local tests).')
    return cleaned


def _parse_forwarder_pair(value: str) -> tuple[int, int]:
    if not re.fullmatch(r'[1-9][0-9]*:[1-9][0-9]*', value):
        raise argparse.ArgumentTypeError('请使用 MONITOR_ID:FORWARDER_ID 格式的正整数')
    monitor_id, forwarder_id = value.split(':')
    return int(monitor_id), int(forwarder_id)


@contextmanager
def _cli_transaction(db: Path):
    # Never create an empty database if the operator supplied the wrong path.
    with closing(sqlite3.connect(db.resolve().as_uri() + '?mode=rw', uri=True, timeout=15)) as c, c:
        c.row_factory = sqlite3.Row
        c.execute('BEGIN IMMEDIATE')
        yield c


def _issue_enrollment(ns: argparse.Namespace) -> dict:
    pub_url = _validate_origin_url(ns.public_url, 'HOP_PUBLIC_URL')
    disabled = {key.strip(): False for key in ns.disable_tests.split(',') if key.strip()}
    preset = enrollment_preset({'name': ns.name, 'provider': ns.provider, 'group_name': ns.group,
                                'tests_config': disabled})
    auto_pub = not ns.no_auto_publish
    with _cli_transaction(_resolve_cli_db(ns.db)) as c:
        now = int(time.time())
        deadline = now + REGISTER_SECONDS
        token = secret()
        store_enrollment(c, token, now, deadline, auto_pub, preset, detail='CLI 签发接入令牌')
    return {'ok': True, 'expires_at': deadline, 'auto_publish': auto_pub,
            'command': build_monitor_install_shell(pub_url, token)}


def _forwarder_reconcile(ns: argparse.Namespace) -> dict:
    bridge = ForwarderBridgeClient()
    if not bridge.enabled:
        raise SystemExit('转发服务桥接未启用')
    fb = bridge.list_nodes(force_refresh=True)
    if not fb['online']:
        raise SystemExit('转发服务离线，未变更绑定')
    with _cli_transaction(_resolve_cli_db(ns.db)) as c:
        ensure_forwarder_bridge_schema(c)
        links = reconcile_forwarder_links(c, fb['nodes'], explicit_pairs=ns.pair, online=True)
        audit(c, 'forwarder_reconcile', detail=f'CLI 对齐 {len(links)} 台机器')
    linked = set(links.values())
    return {'ok': True, 'forwarder_total': len(fb['nodes']), 'linked_count': len(links),
            'unlinked_forwarder_ids': [n['id'] for n in fb['nodes'] if n['id'] not in linked],
            'links': [{'hop_id': k, 'forwarder_id': v} for k, v in sorted(links.items())]}


def main(argv: list[str] | None = None):
    os.umask(0o077)
    args_list = list(sys.argv[1:] if argv is None else argv)
    cmd = args_list[0] if args_list and not args_list[0].startswith('-') else 'serve'
    rest = args_list[1:] if args_list and args_list[0] == cmd else args_list
    if cmd in ('reset-password', 'init-admin'):
        parser = argparse.ArgumentParser(prog=f'python3 -m hop {cmd}')
        parser.add_argument('--db', help='SQLite 数据库路径（默认读 HOP_DB 或 /var/lib/hop/hop.sqlite3）')
        parser.add_argument('--username', help='管理员账号（默认 admin 或保持当前账号）')
        parser.add_argument('--password', help='指定新密码（留空则自动生成 16 位随机密码）')
        parser.add_argument('--json', action='store_true', dest='as_json', help='以 JSON 格式输出')
        ns = parser.parse_args(rest)
        db = _resolve_cli_db(ns.db)
        if cmd == 'init-admin':
            db.parent.mkdir(parents=True, exist_ok=True)
            c = sqlite3.connect(str(db), timeout=15)
            c.row_factory = sqlite3.Row
            try:
                c.execute('PRAGMA journal_mode=WAL')
                c.executescript(SCHEMA + ADMIN_SCHEMA)
                c.execute('BEGIN IMMEDIATE')
                uname, plain = ensure_admin_account(c, ns.username or 'admin', ns.password)
                if plain is not None:
                    audit(c, 'admin_init')
                c.commit()
            except Problem as e:
                raise SystemExit(e.message)
            finally:
                c.close()
            if ns.as_json:
                print(json.dumps({'username': uname, 'password': plain, 'created': plain is not None}, ensure_ascii=False))
            elif plain is not None:
                _print_credentials_box('Hop · 首次安装已自动创建管理员账号', uname, plain)
            else:
                print(f'管理员账号已存在（{uname}），未修改密码。如需重置请运行：{RESET_PASSWORD_COMMAND}')
            return
        try:
            uname, plain, created = reset_admin_password_in_db(db, username=ns.username, password=ns.password, must_change=False)
        except Problem as e:
            raise SystemExit(e.message)
        if ns.as_json:
            print(json.dumps({'username': uname, 'password': plain, 'created': created}, ensure_ascii=False))
        else:
            title = 'Hop · 已创建管理员账号' if created else 'Hop · 管理员密码已重置（所有旧会话已注销）'
            _print_credentials_box(title, uname, plain)
        return
    if cmd in ('issue-enrollment', 'forwarder-reconcile'):
        parser = argparse.ArgumentParser(prog=f'python3 -m hop {cmd}')
        parser.add_argument('--db', help='SQLite 数据库路径（默认读 HOP_DB）')
        if cmd == 'issue-enrollment':
            parser.add_argument('--public-url', default=os.environ.get('HOP_PUBLIC_URL', ''))
            parser.add_argument('--name', default='')
            parser.add_argument('--provider', default='')
            parser.add_argument('--group', default='')
            parser.add_argument('--no-auto-publish', action='store_true', help='接入后保持隐藏')
            parser.add_argument('--disable-tests', default='', help='以逗号分隔的测试开关名称')
        else:
            parser.add_argument('--pair', action='append', default=[], type=_parse_forwarder_pair,
                                metavar='MONITOR_ID:FORWARDER_ID', help='指定一对绑定，可重复传入')
        ns = parser.parse_args(rest)
        try:
            result = _issue_enrollment(ns) if cmd == 'issue-enrollment' else _forwarder_reconcile(ns)
        except Problem as exc:
            raise SystemExit(exc.message) from None
        except (ValueError, sqlite3.Error) as exc:
            raise SystemExit(str(exc)) from None
        print(json.dumps(result, ensure_ascii=False))
        return
    if cmd == 'upgrade-agents':
        parser = argparse.ArgumentParser(prog='python3 -m hop upgrade-agents')
        parser.add_argument('--db', help='SQLite 数据库路径（默认读 HOP_DB 或 /var/lib/hop/hop.sqlite3）')
        ns = parser.parse_args(rest)
        db = _resolve_cli_db(ns.db)
        latest_ver = read_latest_agent_version(AGENT_SCRIPT)
        latest_tup = parse_semver(latest_ver) if latest_ver else (0, 0, 0)
        if latest_tup <= (0, 0, 0):
            raise SystemExit('无法解析内置 agent.py 版本号')
        now_ts = int(time.time())
        c = sqlite3.connect(str(db), timeout=15)
        c.row_factory = sqlite3.Row
        try:
            c.execute('BEGIN IMMEDIATE')
            rows = c.execute('SELECT id, agent_version FROM nodes WHERE agent_hash IS NOT NULL').fetchall()
            outdated = [int(r['id']) for r in rows if parse_semver(r['agent_version'] or '') < latest_tup]
            c.execute(
                "INSERT INTO app_settings(key,value) VALUES('agent.ota_global_trigger',?) "
                'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                (str(now_ts),),
            )
            if outdated:
                audit(c, 'agent_upgrade_trigger', None, detail=f'CLI 远程升级 {len(outdated)} 台机器 → v{latest_ver}')
            c.commit()
        finally:
            c.close()
        print(json.dumps({'ok': True, 'latest_agent_version': latest_ver, 'queued_count': len(outdated), 'trigger_at': now_ts}, ensure_ascii=False))
        return
    if cmd != 'serve':
        raise SystemExit(f'Unknown command: {cmd}. Supported commands: serve, init-admin, reset-password, upgrade-agents, issue-enrollment, forwarder-reconcile')
    url=_validate_origin_url(os.environ.get('HOP_PUBLIC_URL','http://127.0.0.1:8080'),'HOP_PUBLIC_URL')
    raw_admin_url=os.environ.get('HOP_ADMIN_URL','').strip()
    admin_url=_validate_origin_url(raw_admin_url,'HOP_ADMIN_URL') if raw_admin_url else None
    db=Path(os.environ.get('HOP_DB',DATA_DIR / 'hop.sqlite3')); db.parent.mkdir(parents=True,exist_ok=True)
    host=os.environ.get('HOP_BIND','127.0.0.1'); port=int(os.environ.get('HOP_PORT','8080'))
    init_user=os.environ.get('HOP_ADMIN_USER','admin').strip() or 'admin'
    init_pass=os.environ.get('HOP_ADMIN_PASSWORD','').strip() or None
    try:
        thread_stack_size(524288)
    except (ValueError, RuntimeError):
        pass
    with HopServer((host,port), db, None, url, admin_url=admin_url, admin_username=init_user, admin_password=init_pass) as server:
        if server.initial_credentials:
            u, p = server.initial_credentials
            _print_credentials_box('Hop · 首次启动已自动生成管理员账号', u, p, server.admin_url + ('/' if server._admin_url else '/admin'))
        server.start_warmup()
        server.start_maintenance()
        print(f'Hop listening on {host}:{server.server_port}',flush=True)
        # Let the context manager drain buffered heartbeats on a normal service restart.
        def terminate(signum, frame):
            raise SystemExit(0)

        signal.signal(signal.SIGTERM, terminate)
        server.serve_forever()
