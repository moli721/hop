#!/usr/bin/env python3
"""Passive alerting engine (Telegram Bot & Webhook) and event state evaluators."""

from __future__ import annotations

from collections.abc import Callable
import copy
import datetime as dt
import hashlib
import hmac
import html
import ipaddress
import json
import logging
import queue
import re
import sqlite3
from threading import Thread
import time
import urllib.error
import urllib.parse
import urllib.request

from hop.checks.block import (
    BLOCK_IP, BLOCK_NONE, BLOCK_PARTIAL, BLOCK_TCP, BLOCK_TCP_UNKNOWN,
)
from hop.monitoring.traffic_ledger import BEIJING_TZ, evaluate_quotas_batch, format_bytes_human
from hop.schema import read_setting, write_setting

TELEGRAM_API_BASE = 'https://api.telegram.org'
TG_TOKEN_RE = re.compile(r'^\d{5,16}:[A-Za-z0-9_-]{20,80}$')
TG_CHAT_ID_RE = re.compile(r'^(?:-?\d{3,24}|@[A-Za-z0-9_]{4,64})$')

ALLOWED_VALUES = {
    'offline_grace_sec': ((60, 120, 300, 600, 900), '离线确认宽限时间不支持'),
    'expiry_days': ((1, 3, 7, 14, 30), '到期提醒提前天数不支持'),
    'cooldown_sec': ((60, 300, 900, 1800, 3600), '告警防抖冷却时长不支持'),
}

_FREE_PRICE_RE = re.compile(
    r'^(?:(?:免费|free)(?:\s*/.*)?|(?:HK\$|NT\$|JP¥|CN¥|RMB|CNY|USD|EUR|GBP|HKD|TWD|JPY|[¥￥$＄€£])?\s*0+(?:\.0+)?(?:\s*(?:/.*|一次性|永久|买断|无周期))?)$',
    re.IGNORECASE,
)


def is_free_node_price(raw: str | None) -> bool:
    """Return True when a node's configured price represents a free / zero-cost machine."""
    cleaned = (raw or '').strip()
    if not cleaned:
        return False
    return bool(_FREE_PRICE_RE.fullmatch(cleaned))


_PREMIUM_ROUTE_TOKENS = ('CN2GIA', 'CN2', '9929', 'CMIN2', 'CTG', 'GIA')
_ORDINARY_ROUTE_TOKENS = ('163', '4837', 'CMI', '普通', '绕道', 'Cogent', 'HE', 'NTT')

DEFAULT_ALERT_CONFIG: dict[str, object] = {
    'enabled': True,
    'telegram': {
        'enabled': True,
        'bot_token': '',
        'chat_id': '',
    },
    'webhook': {
        'enabled': False,
        'url': '',
        'secret': '',
    },
    'rules': {
        'node_offline': True,
        'expiry': True,
        'block': True,
        'route': True,
        'traffic': True,
    },
    'offline_grace_sec': 120,
    'expiry_days': 7,
    'cooldown_sec': 300,
}

BLOCK_ALERT_KINDS = {BLOCK_PARTIAL, BLOCK_TCP, BLOCK_IP, BLOCK_TCP_UNKNOWN}
BLOCK_SEVERE_KINDS = {BLOCK_TCP, BLOCK_IP, BLOCK_TCP_UNKNOWN}


def mask_secret(value: str) -> str:
    """Return a non-reversible mask of a secret string for admin UI display."""
    cleaned = (value or '').strip()
    if not cleaned:
        return ''
    if len(cleaned) <= 8:
        return '*' * len(cleaned)
    return f'{cleaned[:4]}...{cleaned[-4:]}'


def validate_webhook_url(raw_url: str, *, allow_loopback: bool = False) -> str:
    """Validate an outbound webhook URL and block unsafe loopback/private literals."""
    cleaned = raw_url.strip()
    if not cleaned:
        return ''
    if len(cleaned) > 512 or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError('Webhook URL 格式无效')
    parsed = urllib.parse.urlsplit(cleaned)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise ValueError('Webhook URL 必须以 http:// 或 https:// 开头')
    if parsed.username or parsed.password:
        raise ValueError('Webhook URL 不支持内嵌用户名或密码')
    host = parsed.hostname.strip().lower()
    if parsed.scheme != 'https' and not allow_loopback:
        raise ValueError('生产环境 Webhook 仅支持 HTTPS 地址')
    try:
        ip_obj = ipaddress.ip_address(host)
    except ValueError:
        if not allow_loopback and (host == 'localhost' or host.endswith('.localhost') or host.endswith('.local')):
            raise ValueError('Webhook 地址不能指向本机或内网域名') from None
    else:
        if not allow_loopback and (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            raise ValueError('Webhook 地址不能指向内网或回环 IP')
    return cleaned


def load_alert_config(c: sqlite3.Connection) -> dict:
    """The stored settings; whatever is missing or malformed has its default."""
    raw = read_setting(c, 'alert_config')
    cfg = copy.deepcopy(DEFAULT_ALERT_CONFIG)
    for key, default in DEFAULT_ALERT_CONFIG.items():
        value = raw.get(key)
        if type(value) is not type(default):
            continue
        if isinstance(default, dict):
            for name in default:
                if type(value.get(name)) is type(default[name]):
                    cfg[key][name] = value[name].strip() if isinstance(value[name], str) else value[name]
        elif key not in ALLOWED_VALUES or value in ALLOWED_VALUES[key][0]:
            cfg[key] = value
    return cfg


def save_alert_config(c: sqlite3.Connection, cfg: dict) -> None:
    write_setting(c, 'alert_config', cfg)


def _section(body: dict, name: str) -> dict:
    section = body.get(name)
    if section is not None and not isinstance(section, dict):
        raise ValueError(f'{name} 配置格式无效')
    return section or {}


def _switch(raw: dict, current: dict, key: str, label: str) -> bool:
    value = raw.get(key, current[key])
    if type(value) is not bool:
        raise ValueError(f'{label} 须为布尔值')
    return value


def _new_secret(raw: dict, key: str) -> str:
    """The secret typed on the page; '' when it was left empty, which keeps the stored one."""
    value = raw.get(key)
    return value.strip() if isinstance(value, str) else ''


def validate_alert_config(body: dict, current: dict, *, allow_loopback: bool = False) -> dict:
    """Validate incoming alert settings update while preserving omitted secrets."""
    enabled = _switch(body, current, 'enabled', 'enabled')

    raw, stored = _section(body, 'telegram'), current['telegram']
    telegram = {'enabled': _switch(raw, stored, 'enabled', 'telegram.enabled'), 'bot_token': stored['bot_token']}
    if raw.get('clear_token'):
        telegram['bot_token'] = ''
    elif token := _new_secret(raw, 'bot_token'):
        if not TG_TOKEN_RE.fullmatch(token):
            raise ValueError('Telegram Bot Token 格式无效（形如 123456:ABC...）')
        telegram['bot_token'] = token
    chat_id = raw.get('chat_id', stored['chat_id'])
    if type(chat_id) not in (int, str):
        raise ValueError('Telegram Chat ID 格式无效')
    telegram['chat_id'] = str(chat_id).strip()
    if telegram['chat_id'] and not TG_CHAT_ID_RE.fullmatch(telegram['chat_id']):
        raise ValueError('Telegram Chat ID 需为数字 ID 或 @频道用户名')

    raw, stored = _section(body, 'webhook'), current['webhook']
    webhook = {'enabled': _switch(raw, stored, 'enabled', 'webhook.enabled'), **{k: stored[k] for k in ('url', 'secret')}}
    if 'url' in raw:
        if not isinstance(raw['url'], str):
            raise ValueError('webhook.url 格式无效')
        webhook['url'] = validate_webhook_url(raw['url'], allow_loopback=allow_loopback)
    if webhook['enabled'] and not webhook['url']:
        raise ValueError('启用 Webhook 时必须填写目标 URL')
    if raw.get('clear_secret'):
        webhook['secret'] = ''
    elif secret := _new_secret(raw, 'secret'):
        if len(secret) > 200 or any(ord(ch) < 32 for ch in secret):
            raise ValueError('Webhook 密钥长度需在 1–200 字符之间')
        webhook['secret'] = secret

    raw = _section(body, 'rules')
    rules = {key: _switch(raw, current['rules'], key, f'rules.{key}') for key in DEFAULT_ALERT_CONFIG['rules']}
    numbers = {key: body.get(key, current[key]) for key in ALLOWED_VALUES}
    for key, (allowed, error) in ALLOWED_VALUES.items():
        if type(numbers[key]) is not int or numbers[key] not in allowed:
            raise ValueError(error)
    return {'enabled': enabled, 'telegram': telegram, 'webhook': webhook, 'rules': rules, **numbers}


def redact_alert_config(cfg: dict) -> dict:
    """Return a secret-safe view of alert configuration for the admin UI."""
    telegram, webhook = cfg['telegram'], cfg['webhook']
    return {
        **cfg,
        'telegram': {
            'enabled': telegram['enabled'],
            'chat_id': telegram['chat_id'],
            'bot_token_configured': bool(telegram['bot_token']),
            'bot_token_mask': mask_secret(telegram['bot_token']),
        },
        'webhook': {
            'enabled': webhook['enabled'],
            'url': webhook['url'],
            'secret_configured': bool(webhook['secret']),
            'secret_mask': mask_secret(webhook['secret']),
        },
    }


def _format_duration(seconds: int) -> str:
    sec = max(0, int(seconds))
    days, rem = divmod(sec, 86400)
    hours, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    parts: list[str] = []
    if days:
        parts.append(f'{days} 天')
    if hours:
        parts.append(f'{hours} 小时')
    if mins:
        parts.append(f'{mins} 分')
    if not parts or (not days and not hours and secs and not mins):
        parts.append(f'{secs} 秒')
    return ' '.join(parts)


def _format_local_ts(ts: int) -> str:
    return dt.datetime.fromtimestamp(ts, tz=BEIJING_TZ).strftime('%Y-%m-%d %H:%M:%S (UTC+8)')


def _render_telegram_html(title: str, lines: list[str], public_url: str) -> str:
    out = [f'<b>{html.escape(title)}</b>', *(html.escape(line) for line in lines if line)]
    if public_url.startswith('https://'):
        safe_url = html.escape(public_url.rstrip('/') + '/')
        out.append(f'<a href="{safe_url}">打开 Hop 公开面板</a>')
    return '\n'.join(out)[:3900]


def _http_error(err: urllib.error.HTTPError) -> str:
    """The status, with Telegram's own explanation when there is one."""
    try:
        detail = json.loads(err.read(512).decode('utf-8', errors='replace'))['description']
    except Exception:
        detail = ''
    return f'HTTP {err.code}' + (f': {str(detail)[:120]}' if detail else '')


def _post_json(url: str, payload: dict[str, object], secret: str = '') -> tuple[bool, str]:
    """Send JSON, signed when there is a secret; return whether it was accepted and why not."""
    raw = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    headers = {'Content-Type': 'application/json; charset=utf-8', 'User-Agent': 'HopAlert/1.0'}
    if secret:
        headers['X-Hop-Signature'] = 'sha256=' + hmac.new(secret.encode('utf-8'), raw, hashlib.sha256).hexdigest()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, raw, headers, method='POST'), timeout=8.0) as resp:
            resp.read(4096)
            return (True, '') if 200 <= resp.status < 300 else (False, f'HTTP {resp.status}')
    except urllib.error.HTTPError as err:
        return False, f'HTTP {err.code}' if secret else _http_error(err)
    except Exception as err:
        return False, str(err)[:160]


def _ready_channels(cfg: dict) -> list[str]:
    telegram, webhook = cfg['telegram'], cfg['webhook']
    ready = []
    if telegram['enabled'] and telegram['bot_token'] and telegram['chat_id']:
        ready.append('telegram')
    if webhook['enabled'] and webhook['url']:
        ready.append('webhook')
    return ready


def _record_alert_logs(c: sqlite3.Connection, alert: dict, results: list[dict[str, object]]) -> None:
    body = '\n'.join(line for line in alert['lines'] if line)[:1200]
    c.executemany(
        'INSERT INTO alert_logs(at,event_type,node_id,node_name,title,body,channel,ok,error) '
        'VALUES(?,?,?,?,?,?,?,?,?)',
        [
            (alert['at'], alert['event_type'], alert['node_id'], alert['node_name'][:120], alert['title'][:180],
             body, item['channel'], item['ok'], item['error'][:200])
            for item in results
        ],
    )
    c.execute(
        'DELETE FROM alert_logs WHERE id NOT IN ('
        'SELECT id FROM alert_logs ORDER BY id DESC LIMIT 200)'
    )


class AlertDispatcher:
    """Background non-blocking dispatcher for outgoing alert notifications."""

    def __init__(
        self,
        conn_factory: Callable[[], sqlite3.Connection],
        *,
        public_url: str = '',
        telegram_api_base: str = TELEGRAM_API_BASE,
    ) -> None:
        self._conn_factory = conn_factory
        self.public_url = public_url
        self.telegram_api_base = telegram_api_base
        self._queue: queue.Queue[dict[str, object] | None] = queue.Queue(maxsize=256)
        self._stop = False
        self._thread: Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = Thread(target=self._run, name='hop-alert-worker', daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop = True
        if self._thread is not None:
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                pass
            if self._thread.is_alive():
                self._thread.join(timeout=2.0)

    def _run(self) -> None:
        while not self._stop:
            try:
                job = self._queue.get(timeout=1.0)
            except queue.Empty:
                continue
            if job is None:
                return
            try:
                self._execute_job(job)
            except Exception:
                logging.warning('Alert dispatch failed', exc_info=True)
            finally:
                self._queue.task_done()

    def _execute_job(self, alert: dict) -> None:
        with self._conn_factory() as c:
            cfg = load_alert_config(c)
        if cfg['enabled'] and cfg['rules'].get(alert['rule_key'], True):
            self._deliver(cfg, alert)

    def _deliver(self, cfg: dict, alert: dict) -> list[dict[str, object]]:
        """Send one alert to every channel that is switched on and filled in, and log how it went."""
        results = []
        for channel in _ready_channels(cfg):
            if channel == 'telegram':
                ok, error = _post_json(
                    f"{self.telegram_api_base.rstrip('/')}/bot{cfg['telegram']['bot_token']}/sendMessage",
                    {
                        'chat_id': cfg['telegram']['chat_id'],
                        'text': _render_telegram_html(alert['title'], alert['lines'], self.public_url),
                        'parse_mode': 'HTML',
                        'disable_web_page_preview': True,
                    },
                )
            else:
                payload = {
                    'source': 'hop',
                    'event': alert['event_type'],
                    'title': alert['title'],
                    'message': '\n'.join(line for line in alert['lines'] if line),
                    'node_id': alert['node_id'],
                    'node_name': alert['node_name'],
                    'at': alert['at'],
                }
                if alert['extra']:
                    payload['detail'] = alert['extra']
                ok, error = _post_json(cfg['webhook']['url'], payload, cfg['webhook']['secret'])
            results.append({'channel': channel, 'ok': ok, 'error': error})
        if results:
            with self._conn_factory() as c:
                c.execute('BEGIN IMMEDIATE')
                _record_alert_logs(c, alert, results)
        return results

    def enqueue(
        self,
        *,
        event_type: str,
        rule_key: str,
        node_id: int | None,
        node_name: str,
        title: str,
        lines: list[str],
        extra: dict[str, object] | None = None,
        at: int | None = None,
    ) -> None:
        """Queue an alert for async delivery without blocking request handlers."""
        try:
            self._queue.put_nowait({
                'event_type': event_type,
                'rule_key': rule_key,
                'node_id': node_id,
                'node_name': node_name,
                'title': title,
                'lines': lines,
                'extra': extra,
                'at': int(time.time()) if at is None else at,
            })
        except queue.Full:
            logging.warning('Alert dispatch queue full; dropping %s for node=%s', event_type, node_id)

    def flush(self, timeout: float = 5.0) -> None:
        """Wait briefly for pending background alerts to flush (used mainly in tests)."""
        deadline = time.monotonic() + max(0.0, timeout)
        while self._queue.unfinished_tasks > 0 and time.monotonic() < deadline:
            time.sleep(0.02)

    def send_test_now(self, cfg: dict, *, node_count: int, online_count: int) -> dict[str, object]:
        """Synchronously send a test alert and record delivery logs."""
        if not _ready_channels(cfg):
            return {'ok': False, 'error': '请先填写并启用 Telegram Bot 或 Webhook 参数', 'results': []}
        now = int(time.time())
        results = self._deliver(cfg, {
            'event_type': 'test',
            'node_id': None,
            'node_name': '',
            'title': '🔔 Hop · 测试告警通知',
            'lines': [
                '这是一条来自 Hop 监控控制台的测试通知，说明告警通道配置正常。',
                f'集群状态：在线 {online_count} / {node_count} 台',
                f'发送时间：{_format_local_ts(now)}',
            ],
            'extra': {'online': online_count, 'total': node_count},
            'at': now,
        })
        return {
            'ok': all(r['ok'] for r in results),
            'error': '；'.join(f"{r['channel']}: {r['error']}" for r in results if r['error']),
            'results': results,
        }


class _NodeAlerts:
    """What was already reported about one machine, and new messages about it."""

    def __init__(self, c: sqlite3.Connection, dispatcher: AlertDispatcher, cfg: dict, node, now: int) -> None:
        self._c = c
        self._dispatcher = dispatcher
        self._cfg = cfg
        self.node = node
        self.now = now

    def state(self, key: str) -> sqlite3.Row | None:
        return self._c.execute('SELECT * FROM alert_states WHERE state_key=?', (key,)).fetchone()

    def set_state(
        self, key: str, status: str, value: str = '', *, pending_since: int | None = None, notified: bool = False,
    ) -> None:
        notified_at = self.now if notified else None
        self._c.execute(
            'INSERT INTO alert_states(state_key,status,last_value,pending_since,notified_at,updated_at) '
            'VALUES(?,?,?,?,COALESCE(?,0),?) '
            'ON CONFLICT(state_key) DO UPDATE SET '
            'status=excluded.status, '
            'last_value=excluded.last_value, '
            'pending_since=excluded.pending_since, '
            'notified_at=COALESCE(?,alert_states.notified_at), '
            'updated_at=excluded.updated_at',
            (key, status, value, pending_since, notified_at, self.now, notified_at),
        )

    def notify(self, rule: str, event_type: str, title: str, lines: list[str], extra: dict[str, object]) -> int:
        """Queue one message unless its rule is switched off; return how many were queued."""
        if not (self._cfg['enabled'] and self._cfg['rules'][rule]):
            return 0
        name = self.node['name']
        place = ' · '.join(filter(None, (self.node[key].strip() for key in ('group_name', 'location', 'provider'))))
        self._dispatcher.enqueue(
            event_type=event_type,
            rule_key=rule,
            node_id=self.node['id'],
            node_name=name,
            title=f'{title} · {name}',
            lines=[f"机器：{name}（{place or '未分组'}）", *lines],
            extra=extra,
            at=self.now,
        )
        return 1


def evaluate_periodic_alerts(
    c: sqlite3.Connection,
    dispatcher: AlertDispatcher,
    *,
    online_seconds: int,
    server_started_at: float,
    now: int | None = None,
    today: dt.date | None = None,
) -> dict[str, int]:
    """Evaluate offline/recovery and non-auto-renew expiry reminders within maintenance loop."""
    now = int(time.time()) if now is None else now
    today = today or dt.datetime.fromtimestamp(now, tz=BEIJING_TZ).date()
    cfg = load_alert_config(c)
    grace = max(online_seconds, cfg['offline_grace_sec'])
    starting = now - int(server_started_at) < grace
    rows = c.execute('SELECT * FROM nodes ORDER BY id').fetchall()
    quotas = evaluate_quotas_batch(c, rows, now_ts=now)
    queued = {'offline': 0, 'recovery': 0, 'expiry': 0, 'traffic_warn': 0, 'traffic_exhausted': 0}
    for row in rows:
        alerts = _NodeAlerts(c, dispatcher, cfg, row, now)
        if row['agent_hash'] and row['last_seen'] is not None:
            if now - row['last_seen'] < online_seconds:
                queued['recovery'] += _check_recovery(alerts)
            elif not starting:
                queued['offline'] += _check_offline(alerts, grace)
        queued['expiry'] += _check_expiry(alerts, today, {cfg['expiry_days'], 3, 1, 0, -1, -3})
        quota = quotas.get(row['id'])
        level = 'traffic_exhausted' if quota and quota['exhausted'] else 'traffic_warn'
        queued[level] += _check_quota(alerts, quota)
    return queued


def _check_recovery(alerts: _NodeAlerts) -> int:
    key, seen, now = f"node_online:{alerts.node['id']}", alerts.node['last_seen'], alerts.now
    previous = alerts.state(key)
    if previous and previous['status'] == 'alerted_offline':
        down_for = max(0, now - (previous['pending_since'] or seen))
        alerts.set_state(key, 'online', str(seen), notified=True)
        return alerts.notify(
            'node_offline', 'node_recovery', '🟢 机器恢复上线',
            [f'断线时长：{_format_duration(down_for)}', f'恢复时间：{_format_local_ts(now)}'],
            {'down_seconds': down_for},
        )
    if not previous or previous['status'] != 'online':
        alerts.set_state(key, 'online', str(seen))
    return 0


def _check_offline(alerts: _NodeAlerts, grace: int) -> int:
    key, seen = f"node_online:{alerts.node['id']}", alerts.node['last_seen']
    previous = alerts.state(key)
    down_for = alerts.now - seen
    if not previous or previous['status'] == 'online':
        alerts.set_state(key, 'pending_offline', str(seen), pending_since=seen)
    elif previous['status'] == 'pending_offline' and down_for >= grace:
        alerts.set_state(
            key, 'alerted_offline', str(seen), pending_since=previous['pending_since'] or seen, notified=True,
        )
        return alerts.notify(
            'node_offline', 'node_offline', '🔴 机器掉线告警',
            [f'最后心跳：{_format_local_ts(seen)}', f'已失联：{_format_duration(down_for)}'],
            {'last_seen': seen, 'down_seconds': down_for},
        )
    return 0


def _check_expiry(alerts: _NodeAlerts, today: dt.date, reminder_days: set[int]) -> int:
    node = alerts.node
    try:
        days_left = (dt.date.fromisoformat(node['expires_at']) - today).days
    except ValueError:
        return 0
    key = f"expiry:{node['id']}"
    if days_left not in reminder_days or is_free_node_price(node['price']):
        return 0
    previous = alerts.state(key)
    if previous and previous['last_value'] == today.isoformat():
        return 0
    alerts.set_state(key, 'reminded', today.isoformat(), notified=True)
    if days_left < 0:
        title, status = '⚠️ 机器已到期', f'已过期 {-days_left} 天'
    elif days_left == 0:
        title, status = '⏰ 机器今日到期', '今天到期'
    else:
        title, status = '⏰ 机器即将到期', f'将在 {days_left} 天后到期'
    renewal = '已开启自动续费，请注意核对续费状态' if node['auto_renew'] else '未开启自动续费'
    return alerts.notify(
        'expiry', 'expiry_reminder', title,
        [
            f"状态：{status}（到期日 {node['expires_at']}，{renewal}）",
            f"价格参考：{node['price'].strip() or '未设置'}",
        ],
        {'expires_at': node['expires_at'], 'days_left': days_left, 'auto_renew': bool(node['auto_renew'])},
    )


def _check_quota(alerts: _NodeAlerts, quota: dict | None) -> int:
    key = f"traffic:{alerts.node['id']}"
    previous = alerts.state(key)
    if not quota or not quota['warn_reached']:
        if previous and previous['status'] != 'ok':
            alerts.set_state(key, 'ok', f"{quota['cycle_key']}:ok" if quota else '')
        return 0
    # Each level is reported once per cycle, and a warning never follows the "used up" message.
    level = 'exhausted' if quota['exhausted'] else 'warn'
    reported = previous['last_value'] if previous else ''
    if reported in (f"{quota['cycle_key']}:{level}", f"{quota['cycle_key']}:exhausted"):
        return 0
    alerts.set_state(key, level, f"{quota['cycle_key']}:{level}", notified=True)
    used, limit = format_bytes_human(quota['used_bytes']), format_bytes_human(quota['limit_bytes'])
    usage = f"{quota['usage_pct']:.1f}%"
    if quota['exhausted']:
        title = '🛑 流量已耗尽并自动停测'
        advice = '保护动作：已自动停止该机器一切耗流探测任务，仅维持基础心跳在线状态。'
    else:
        title = '🟠 流量即将耗尽预警'
        advice = f"剩余可用：{format_bytes_human(quota['remaining_bytes'])}"
        usage += f" ≥ 阈值 {quota['warn_pct']}%"
    return alerts.notify(
        'traffic', f'traffic_{level}', title,
        [
            f"本周期用量：{used} / {limit}（{usage} · {quota['mode_label']}）",
            advice,
            f"下次重置：{quota['next_reset']} 00:00 (UTC+8)" if quota['next_reset'] else '重置方式：一次性总流量（不自动重置）',
        ],
        {**{k: quota[k] for k in ('used_bytes', 'limit_bytes', 'usage_pct')}, 'cycle': quota['cycle_key']},
    )


def evaluate_block_alerts(
    c: sqlite3.Connection,
    dispatcher: AlertDispatcher,
    node_id: int,
    families: list[dict],
    now: int,
) -> None:
    """Detect transitions into or out of blocked/partial block-check verdicts."""
    node = c.execute('SELECT * FROM nodes WHERE id=?', (node_id,)).fetchone()
    alerts = _NodeAlerts(c, dispatcher, load_alert_config(c), node, now)
    for item in families:
        family, kind, label = item['family'], item['kind'], item['label']
        key = f'block:{node_id}:v{family}'
        state = alerts.state(key)
        previous = state['status'] if state else BLOCK_NONE
        if kind not in BLOCK_ALERT_KINDS and kind != BLOCK_NONE:
            continue
        escalated = previous == BLOCK_PARTIAL and kind in BLOCK_SEVERE_KINDS
        started = kind in BLOCK_ALERT_KINDS and (previous not in BLOCK_ALERT_KINDS or escalated)
        ended = kind == BLOCK_NONE and previous in BLOCK_ALERT_KINDS
        if started or ended or kind != previous:
            alerts.set_state(key, kind, label, notified=started or ended)
        if started:
            tested = [t for t in item['targets'] if t['tcp_total']]
            reachable = sum(1 for t in tested if t['tcp_ok'])
            lines = [f'协议栈：IPv{family} · 结论：{label}']
            if tested:
                lines.append(f'国内测试点可用率：{reachable} / {len(tested)} 路 TCP 可连')
            if item['note']:
                lines.append(f"说明：{item['note']}")
            alerts.notify(
                'block', 'block_alert', f'🚨 IPv{family} 封锁检测异常', lines,
                {'family': family, 'kind': kind, 'label': label},
            )
        elif ended:
            alerts.notify(
                'block', 'block_recovery', f'🟢 IPv{family} 封锁检测恢复正常',
                [
                    f'协议栈：IPv{family} · 前次状态已恢复为「{label}」',
                    f'检测时间：{_format_local_ts(now)}',
                ],
                {'family': family, 'previous_kind': previous},
            )


def _route_change_rank(event: dict) -> tuple[int, str]:
    if event['recovered']:
        return 1, '恢复'
    old, new = event['old_label'].upper(), event['new_label'].upper()
    was_premium = any(token in old for token in _PREMIUM_ROUTE_TOKENS)
    is_premium = any(token in new for token in _PREMIUM_ROUTE_TOKENS)
    if was_premium and (not is_premium or any(token in new for token in _ORDINARY_ROUTE_TOKENS)):
        return 0, '劣化'
    if not was_premium and is_premium:
        return 2, '优化'
    return 3, '变更'


def evaluate_route_alerts(
    c: sqlite3.Connection,
    dispatcher: AlertDispatcher,
    node_id: int,
    route_events: list[dict],
    now: int,
) -> None:
    """Aggregate per-batch route changes with cooldown throttling and enqueue a concise alert."""
    cfg = load_alert_config(c)
    if not (cfg['enabled'] and cfg['rules']['route']):
        return
    node = c.execute('SELECT * FROM nodes WHERE id=?', (node_id,)).fetchone()
    alerts = _NodeAlerts(c, dispatcher, cfg, node, now)
    key = f'route:{node_id}'
    previous = alerts.state(key)
    if previous and previous['notified_at'] and now - previous['notified_at'] < cfg['cooldown_sec']:
        return
    ranked = sorted(((*_route_change_rank(event), event) for event in route_events), key=lambda item: item[0])
    degraded = ranked[0][0] == 0
    lines = [f'本轮共检测到 {len(ranked)} 条链路变化：']
    for _, tag, event in ranked[:6]:
        direction = '回程' if event['direction'] == 'return' else '去程'
        family = 'v6' if event['family'] == 'ipv6' else 'v4'
        line = event['region'] + event['carrier'] or event['scope']
        lines.append(
            f"• [{tag}] {line} {direction} ({event['protocol'].upper()}/{family})："
            f"{event['old_label']} → {event['new_label']}"
        )
    if len(ranked) > 6:
        lines.append(f'…其余 {len(ranked) - 6} 条变化可在面板路由详情中查看。')
    alerts.set_state(key, 'degraded' if degraded else 'changed', str(len(ranked)), notified=True)
    alerts.notify(
        'route', 'route_degraded' if degraded else 'route_changed', '⚠️ 路由劣化告警' if degraded else '🔀 路由变更通知',
        lines, {'changes': len(ranked), 'degraded': degraded},
    )


def query_alert_logs(c: sqlite3.Connection, *, limit: int = 40) -> list[dict[str, object]]:
    """Return recent outgoing alert delivery logs for the admin console."""
    rows = c.execute(
        'SELECT id,at,event_type,node_id,node_name,title,body,channel,ok,error '
        'FROM alert_logs ORDER BY id DESC LIMIT ?',
        (max(1, min(200, limit)),),
    )
    return [{**dict(r), 'ok': bool(r['ok']), 'error': r['error'] or ''} for r in rows]
