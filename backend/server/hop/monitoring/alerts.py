#!/usr/bin/env python3
"""Passive alerting engine (Telegram Bot & Webhook) and event state evaluators."""

from __future__ import annotations

from collections.abc import Callable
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

from block_source import (
    BLOCK_IP, BLOCK_NONE, BLOCK_PARTIAL, BLOCK_TCP, BLOCK_TCP_UNKNOWN,
)
from traffic_ledger import (
    evaluate_quotas_batch, format_bytes_human,
)

TELEGRAM_API_BASE = 'https://api.telegram.org'
TG_TOKEN_RE = re.compile(r'^\d{5,16}:[A-Za-z0-9_-]{20,80}$')
TG_CHAT_ID_RE = re.compile(r'^(?:-?\d{3,24}|@[A-Za-z0-9_]{4,64})$')

ALLOWED_OFFLINE_GRACE = (60, 120, 300, 600, 900)
ALLOWED_EXPIRY_DAYS = (1, 3, 7, 14, 30)
ALLOWED_COOLDOWN_SEC = (60, 300, 900, 1800, 3600)

_ALERT_TZ = dt.timezone(dt.timedelta(hours=8))
_EXPIRY_DATE_RE = re.compile(r'^(\d{4})-(\d{2})-(\d{2})$')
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


def load_alert_config(c: sqlite3.Connection) -> dict[str, object]:
    """Load persisted alert configuration merged cleanly over safe defaults."""
    cfg: dict[str, object] = {
        'enabled': bool(DEFAULT_ALERT_CONFIG['enabled']),
        'telegram': dict(DEFAULT_ALERT_CONFIG['telegram']),  # type: ignore[arg-type]
        'webhook': dict(DEFAULT_ALERT_CONFIG['webhook']),  # type: ignore[arg-type]
        'rules': dict(DEFAULT_ALERT_CONFIG['rules']),  # type: ignore[arg-type]
        'offline_grace_sec': int(DEFAULT_ALERT_CONFIG['offline_grace_sec']),  # type: ignore[arg-type]
        'expiry_days': int(DEFAULT_ALERT_CONFIG['expiry_days']),  # type: ignore[arg-type]
        'cooldown_sec': int(DEFAULT_ALERT_CONFIG['cooldown_sec']),  # type: ignore[arg-type]
    }
    row = c.execute("SELECT value FROM app_settings WHERE key='alert_config'").fetchone()
    if not row:
        return cfg
    try:
        raw = json.loads(row['value'])
    except (ValueError, TypeError):
        return cfg
    if not isinstance(raw, dict):
        return cfg
    if isinstance(raw.get('enabled'), bool):
        cfg['enabled'] = raw['enabled']

    tg = raw.get('telegram')
    if isinstance(tg, dict):
        t_dst = cfg['telegram']
        assert isinstance(t_dst, dict)
        if isinstance(tg.get('enabled'), bool):
            t_dst['enabled'] = tg['enabled']
        if isinstance(tg.get('bot_token'), str):
            t_dst['bot_token'] = tg['bot_token'].strip()
        if isinstance(tg.get('chat_id'), str):
            t_dst['chat_id'] = tg['chat_id'].strip()

    wh = raw.get('webhook')
    if isinstance(wh, dict):
        w_dst = cfg['webhook']
        assert isinstance(w_dst, dict)
        if isinstance(wh.get('enabled'), bool):
            w_dst['enabled'] = wh['enabled']
        if isinstance(wh.get('url'), str):
            w_dst['url'] = wh['url'].strip()
        if isinstance(wh.get('secret'), str):
            w_dst['secret'] = wh['secret'].strip()

    rules = raw.get('rules')
    if isinstance(rules, dict):
        r_dst = cfg['rules']
        assert isinstance(r_dst, dict)
        for key in ('node_offline', 'expiry', 'block', 'route', 'traffic'):
            if isinstance(rules.get(key), bool):
                r_dst[key] = rules[key]

    if type(raw.get('offline_grace_sec')) is int and raw['offline_grace_sec'] in ALLOWED_OFFLINE_GRACE:
        cfg['offline_grace_sec'] = raw['offline_grace_sec']
    if type(raw.get('expiry_days')) is int and raw['expiry_days'] in ALLOWED_EXPIRY_DAYS:
        cfg['expiry_days'] = raw['expiry_days']
    if type(raw.get('cooldown_sec')) is int and raw['cooldown_sec'] in ALLOWED_COOLDOWN_SEC:
        cfg['cooldown_sec'] = raw['cooldown_sec']
    return cfg


def save_alert_config(c: sqlite3.Connection, cfg: dict[str, object]) -> None:
    """Persist validated alert settings into app_settings."""
    c.execute(
        "INSERT INTO app_settings(key,value) VALUES('alert_config',?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (json.dumps(cfg, ensure_ascii=False, separators=(',', ':')),),
    )


def validate_alert_config(
    body: dict[str, object],
    current: dict[str, object],
    *,
    allow_loopback: bool = False,
) -> dict[str, object]:
    """Validate incoming alert settings update while preserving omitted secrets."""
    enabled = body.get('enabled', current.get('enabled', True))
    if type(enabled) is not bool:
        raise ValueError('enabled 须为布尔值')

    cur_tg = current.get('telegram') if isinstance(current.get('telegram'), dict) else {}
    raw_tg = body.get('telegram')
    if raw_tg is None:
        raw_tg = {}
    if not isinstance(raw_tg, dict):
        raise ValueError('telegram 配置格式无效')
    tg_enabled = raw_tg.get('enabled', cur_tg.get('enabled', True))
    if type(tg_enabled) is not bool:
        raise ValueError('telegram.enabled 须为布尔值')
    clear_token = bool(raw_tg.get('clear_token', False))
    if clear_token:
        bot_token = ''
    elif 'bot_token' in raw_tg and isinstance(raw_tg['bot_token'], str) and raw_tg['bot_token'].strip():
        cand = raw_tg['bot_token'].strip()
        if not TG_TOKEN_RE.fullmatch(cand):
            raise ValueError('Telegram Bot Token 格式无效（形如 123456:ABC...）')
        bot_token = cand
    else:
        bot_token = str(cur_tg.get('bot_token') or '')

    if 'chat_id' in raw_tg:
        raw_chat = raw_tg.get('chat_id')
        if isinstance(raw_chat, int) and not isinstance(raw_chat, bool):
            chat_id = str(raw_chat)
        elif isinstance(raw_chat, str):
            chat_id = raw_chat.strip()
        else:
            raise ValueError('Telegram Chat ID 格式无效')
    else:
        chat_id = str(cur_tg.get('chat_id') or '')
    if chat_id and not TG_CHAT_ID_RE.fullmatch(chat_id):
        raise ValueError('Telegram Chat ID 需为数字 ID 或 @频道用户名')

    cur_wh = current.get('webhook') if isinstance(current.get('webhook'), dict) else {}
    raw_wh = body.get('webhook')
    if raw_wh is None:
        raw_wh = {}
    if not isinstance(raw_wh, dict):
        raise ValueError('webhook 配置格式无效')
    wh_enabled = raw_wh.get('enabled', cur_wh.get('enabled', False))
    if type(wh_enabled) is not bool:
        raise ValueError('webhook.enabled 须为布尔值')
    if 'url' in raw_wh:
        if not isinstance(raw_wh.get('url'), str):
            raise ValueError('webhook.url 格式无效')
        wh_url = validate_webhook_url(raw_wh['url'], allow_loopback=allow_loopback)
    else:
        wh_url = str(cur_wh.get('url') or '')
    if wh_enabled and not wh_url:
        raise ValueError('启用 Webhook 时必须填写目标 URL')
    clear_secret = bool(raw_wh.get('clear_secret', False))
    if clear_secret:
        wh_secret = ''
    elif 'secret' in raw_wh and isinstance(raw_wh['secret'], str) and raw_wh['secret'].strip():
        sec = raw_wh['secret'].strip()
        if len(sec) > 200 or any(ord(ch) < 32 for ch in sec):
            raise ValueError('Webhook 密钥长度需在 1–200 字符之间')
        wh_secret = sec
    else:
        wh_secret = str(cur_wh.get('secret') or '')

    cur_rules = current.get('rules') if isinstance(current.get('rules'), dict) else {}
    raw_rules = body.get('rules')
    if raw_rules is None:
        raw_rules = {}
    if not isinstance(raw_rules, dict):
        raise ValueError('rules 配置格式无效')
    rules_out: dict[str, bool] = {}
    for key in ('node_offline', 'expiry', 'block', 'route', 'traffic'):
        val = raw_rules.get(key, cur_rules.get(key, True))
        if type(val) is not bool:
            raise ValueError(f'rules.{key} 须为布尔值')
        rules_out[key] = val

    grace = body.get('offline_grace_sec', current.get('offline_grace_sec', 120))
    if type(grace) is not int or grace not in ALLOWED_OFFLINE_GRACE:
        raise ValueError('离线确认宽限时间不支持')
    expiry_days = body.get('expiry_days', current.get('expiry_days', 7))
    if type(expiry_days) is not int or expiry_days not in ALLOWED_EXPIRY_DAYS:
        raise ValueError('到期提醒提前天数不支持')
    cooldown = body.get('cooldown_sec', current.get('cooldown_sec', 300))
    if type(cooldown) is not int or cooldown not in ALLOWED_COOLDOWN_SEC:
        raise ValueError('告警防抖冷却时长不支持')

    return {
        'enabled': enabled,
        'telegram': {
            'enabled': tg_enabled,
            'bot_token': bot_token,
            'chat_id': chat_id,
        },
        'webhook': {
            'enabled': wh_enabled,
            'url': wh_url,
            'secret': wh_secret,
        },
        'rules': rules_out,
        'offline_grace_sec': grace,
        'expiry_days': expiry_days,
        'cooldown_sec': cooldown,
    }


def redact_alert_config(cfg: dict[str, object]) -> dict[str, object]:
    """Return a secret-safe view of alert configuration for the admin UI."""
    tg = cfg.get('telegram') if isinstance(cfg.get('telegram'), dict) else {}
    wh = cfg.get('webhook') if isinstance(cfg.get('webhook'), dict) else {}
    rules = cfg.get('rules') if isinstance(cfg.get('rules'), dict) else {}
    tok = str(tg.get('bot_token') or '')
    sec = str(wh.get('secret') or '')
    return {
        'enabled': bool(cfg.get('enabled', True)),
        'telegram': {
            'enabled': bool(tg.get('enabled', True)),
            'chat_id': str(tg.get('chat_id') or ''),
            'bot_token_configured': bool(tok),
            'bot_token_mask': mask_secret(tok),
        },
        'webhook': {
            'enabled': bool(wh.get('enabled', False)),
            'url': str(wh.get('url') or ''),
            'secret_configured': bool(sec),
            'secret_mask': mask_secret(sec),
        },
        'rules': {
            'node_offline': bool(rules.get('node_offline', True)),
            'expiry': bool(rules.get('expiry', True)),
            'block': bool(rules.get('block', True)),
            'route': bool(rules.get('route', True)),
            'traffic': bool(rules.get('traffic', True)),
        },
        'offline_grace_sec': int(cfg.get('offline_grace_sec', 120)),  # type: ignore[arg-type]
        'expiry_days': int(cfg.get('expiry_days', 7)),  # type: ignore[arg-type]
        'cooldown_sec': int(cfg.get('cooldown_sec', 300)),  # type: ignore[arg-type]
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


def _format_local_ts(ts: int | None) -> str:
    if not ts or ts <= 0:
        return '—'
    return dt.datetime.fromtimestamp(int(ts), tz=_ALERT_TZ).strftime('%Y-%m-%d %H:%M:%S (UTC+8)')


def _render_telegram_html(title: str, lines: list[str], *, public_url: str = '') -> str:
    out = [f'<b>{html.escape(title)}</b>']
    for line in lines:
        if line:
            out.append(html.escape(line))
    if public_url.startswith('https://'):
        safe_url = html.escape(public_url.rstrip('/') + '/')
        out.append(f'<a href="{safe_url}">打开 Hop 公开面板</a>')
    return '\n'.join(out)[:3900]


def _post_json(
    url: str,
    payload: dict[str, object],
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 8.0,
) -> tuple[bool, str]:
    raw = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    req_headers = {'Content-Type': 'application/json; charset=utf-8', 'User-Agent': 'PulseAlert/1.0'}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=raw, headers=req_headers, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read(4096)
            if 200 <= resp.status < 300:
                return True, ''
            return False, f'HTTP {resp.status}'
    except urllib.error.HTTPError as err:
        detail = ''
        try:
            body_txt = err.read(512).decode('utf-8', errors='replace')
            parsed = json.loads(body_txt)
            if isinstance(parsed, dict) and parsed.get('description'):
                detail = str(parsed['description'])[:120]
        except Exception:
            detail = ''
        return False, f'HTTP {err.code}' + (f': {detail}' if detail else '')
    except Exception as err:
        return False, str(err)[:160]


def deliver_to_channels(
    cfg: dict[str, object],
    *,
    event_type: str,
    node_id: int | None,
    node_name: str,
    title: str,
    lines: list[str],
    public_url: str = '',
    telegram_api_base: str = TELEGRAM_API_BASE,
    extra: dict[str, object] | None = None,
    now: int | None = None,
) -> list[dict[str, object]]:
    """Send one alert to all enabled & configured channels synchronously and return per-channel status."""
    ts = int(time.time()) if now is None else int(now)
    tg = cfg.get('telegram') if isinstance(cfg.get('telegram'), dict) else {}
    wh = cfg.get('webhook') if isinstance(cfg.get('webhook'), dict) else {}
    results: list[dict[str, object]] = []

    if tg.get('enabled') and tg.get('bot_token') and tg.get('chat_id'):
        token = str(tg['bot_token'])
        chat_id = str(tg['chat_id'])
        api_base = (telegram_api_base or TELEGRAM_API_BASE).rstrip('/')
        tg_url = f'{api_base}/bot{token}/sendMessage'
        msg_html = _render_telegram_html(title, lines, public_url=public_url)
        ok, err = _post_json(
            tg_url,
            {
                'chat_id': chat_id,
                'text': msg_html,
                'parse_mode': 'HTML',
                'disable_web_page_preview': True,
            },
        )
        results.append({'channel': 'telegram', 'ok': ok, 'error': err})

    if wh.get('enabled') and wh.get('url'):
        wh_url = str(wh['url'])
        wh_secret = str(wh.get('secret') or '')
        wh_payload: dict[str, object] = {
            'source': 'pulse-observatory',
            'event': event_type,
            'title': title,
            'message': '\n'.join(line for line in lines if line),
            'node_id': node_id,
            'node_name': node_name,
            'at': ts,
        }
        if extra:
            wh_payload['detail'] = extra
        headers: dict[str, str] = {}
        if wh_secret:
            body_bytes = json.dumps(wh_payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            sig = hmac.new(wh_secret.encode('utf-8'), body_bytes, hashlib.sha256).hexdigest()
            headers['X-Pulse-Signature'] = f'sha256={sig}'
            req = urllib.request.Request(
                wh_url,
                data=body_bytes,
                headers={**headers, 'Content-Type': 'application/json; charset=utf-8', 'User-Agent': 'PulseAlert/1.0'},
                method='POST',
            )
            try:
                with urllib.request.urlopen(req, timeout=8.0) as resp:
                    resp.read(2048)
                    ok, err = (200 <= resp.status < 300), ('' if 200 <= resp.status < 300 else f'HTTP {resp.status}')
            except urllib.error.HTTPError as herr:
                ok, err = False, f'HTTP {herr.code}'
            except Exception as uerr:
                ok, err = False, str(uerr)[:160]
        else:
            ok, err = _post_json(wh_url, wh_payload, headers=headers)
        results.append({'channel': 'webhook', 'ok': ok, 'error': err})

    return results


def _record_alert_logs(
    conn: sqlite3.Connection,
    *,
    at: int,
    event_type: str,
    node_id: int | None,
    node_name: str,
    title: str,
    lines: list[str],
    results: list[dict[str, object]],
) -> None:
    body = '\n'.join(line for line in lines if line)[:1200]
    for item in results:
        conn.execute(
            'INSERT INTO alert_logs(at,event_type,node_id,node_name,title,body,channel,ok,error) '
            'VALUES(?,?,?,?,?,?,?,?,?)',
            (
                at,
                event_type,
                node_id,
                node_name[:120],
                title[:180],
                body,
                str(item.get('channel') or ''),
                1 if item.get('ok') else 0,
                str(item.get('error') or '')[:200],
            ),
        )
    conn.execute(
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
        self._thread = Thread(target=self._run, name='pulse-alert-worker', daemon=True)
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

    def _execute_job(self, job: dict[str, object]) -> None:
        with self._conn_factory() as c:
            cfg = load_alert_config(c)
        if not cfg.get('enabled'):
            return
        rules = cfg.get('rules') if isinstance(cfg.get('rules'), dict) else {}
        rule_key = str(job.get('rule_key') or '')
        if rule_key and not rules.get(rule_key, True):
            return
        now_ts = int(job.get('at') or time.time())
        results = deliver_to_channels(
            cfg,
            event_type=str(job['event_type']),
            node_id=job.get('node_id'),  # type: ignore[arg-type]
            node_name=str(job.get('node_name') or ''),
            title=str(job['title']),
            lines=list(job.get('lines') or []),  # type: ignore[arg-type]
            public_url=self.public_url,
            telegram_api_base=self.telegram_api_base,
            extra=job.get('extra'),  # type: ignore[arg-type]
            now=now_ts,
        )
        if results:
            with self._conn_factory() as c:
                c.execute('BEGIN IMMEDIATE')
                _record_alert_logs(
                    c,
                    at=now_ts,
                    event_type=str(job['event_type']),
                    node_id=job.get('node_id'),  # type: ignore[arg-type]
                    node_name=str(job.get('node_name') or ''),
                    title=str(job['title']),
                    lines=list(job.get('lines') or []),  # type: ignore[arg-type]
                    results=results,
                )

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
    ) -> bool:
        """Queue an alert for async delivery without blocking request handlers."""
        job: dict[str, object] = {
            'event_type': event_type,
            'rule_key': rule_key,
            'node_id': node_id,
            'node_name': node_name,
            'title': title,
            'lines': lines,
            'extra': extra,
            'at': int(time.time()) if at is None else int(at),
        }
        try:
            self._queue.put_nowait(job)
            return True
        except queue.Full:
            logging.warning('Alert dispatch queue full; dropping %s for node=%s', event_type, node_id)
            return False

    def flush(self, timeout: float = 5.0) -> None:
        """Wait briefly for pending background alerts to flush (used mainly in tests)."""
        deadline = time.monotonic() + max(0.0, timeout)
        while self._queue.unfinished_tasks > 0 and time.monotonic() < deadline:
            time.sleep(0.02)

    def send_test_now(
        self,
        cfg: dict[str, object],
        *,
        node_count: int = 0,
        online_count: int = 0,
        now: int | None = None,
    ) -> dict[str, object]:
        """Synchronously send a test alert and record delivery logs."""
        ts = int(time.time()) if now is None else int(now)
        tg = cfg.get('telegram') if isinstance(cfg.get('telegram'), dict) else {}
        wh = cfg.get('webhook') if isinstance(cfg.get('webhook'), dict) else {}
        has_tg = bool(tg.get('enabled') and tg.get('bot_token') and tg.get('chat_id'))
        has_wh = bool(wh.get('enabled') and wh.get('url'))
        if not has_tg and not has_wh:
            return {'ok': False, 'error': '请先填写并启用 Telegram Bot 或 Webhook 参数', 'results': []}
        title = '🔔 Hop · 测试告警通知'
        lines = [
            '这是一条来自 Hop 监控控制台的测试通知，说明告警通道配置正常。',
            f'集群状态：在线 {online_count} / {node_count} 台',
            f'发送时间：{_format_local_ts(ts)}',
        ]
        results = deliver_to_channels(
            cfg,
            event_type='test',
            node_id=None,
            node_name='',
            title=title,
            lines=lines,
            public_url=self.public_url,
            telegram_api_base=self.telegram_api_base,
            extra={'online': online_count, 'total': node_count},
            now=ts,
        )
        with self._conn_factory() as c:
            c.execute('BEGIN IMMEDIATE')
            _record_alert_logs(
                c,
                at=ts,
                event_type='test',
                node_id=None,
                node_name='',
                title=title,
                lines=lines,
                results=results,
            )
        any_ok = bool(results) and all(bool(r.get('ok')) for r in results)
        errs = [f"{r['channel']}: {r['error']}" for r in results if not r.get('ok') and r.get('error')]
        return {'ok': any_ok, 'error': '；'.join(errs), 'results': results}


def _node_meta_line(row: sqlite3.Row | dict[str, object]) -> str:
    parts = [
        str(row['group_name'] or '').strip() if row['group_name'] else '',
        str(row['location'] or '').strip() if row['location'] else '',
        str(row['provider'] or '').strip() if row['provider'] else '',
    ]
    return ' · '.join(p for p in parts if p) or '未分组'


def _upsert_state(
    c: sqlite3.Connection,
    state_key: str,
    status: str,
    *,
    last_value: str = '',
    pending_since: int | None = None,
    notified_at: int | None = None,
    now: int = 0,
) -> None:
    c.execute(
        'INSERT INTO alert_states(state_key,status,last_value,pending_since,notified_at,updated_at) '
        'VALUES(?,?,?,?,?,?) '
        'ON CONFLICT(state_key) DO UPDATE SET '
        'status=excluded.status, '
        'last_value=excluded.last_value, '
        'pending_since=excluded.pending_since, '
        'notified_at=COALESCE(?,alert_states.notified_at), '
        'updated_at=excluded.updated_at',
        (
            state_key,
            status,
            last_value,
            pending_since,
            notified_at or 0,
            now,
            notified_at,
        ),
    )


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
    now_ts = int(time.time()) if now is None else int(now)
    cur_date = today or dt.datetime.fromtimestamp(now_ts, tz=_ALERT_TZ).date()
    today_str = cur_date.isoformat()
    cfg = load_alert_config(c)
    rules = cfg.get('rules') if isinstance(cfg.get('rules'), dict) else {}
    enabled = bool(cfg.get('enabled', True))
    offline_enabled = enabled and bool(rules.get('node_offline', True))
    expiry_enabled = enabled and bool(rules.get('expiry', True))
    traffic_enabled = enabled and bool(rules.get('traffic', True))
    offline_grace = max(int(online_seconds), int(cfg.get('offline_grace_sec', 120)))
    expiry_days = int(cfg.get('expiry_days', 7))
    in_startup_grace = (now_ts - int(server_started_at)) < max(int(online_seconds), offline_grace)

    rows = c.execute(
        'SELECT id,name,provider,location,group_name,price,expires_at,auto_renew,agent_hash,last_seen,traffic_config_json '
        'FROM nodes ORDER BY id'
    ).fetchall()
    quota_map = evaluate_quotas_batch(c, rows, now_ts=now_ts)
    existing_states = {
        r['state_key']: dict(r)
        for r in c.execute('SELECT state_key,status,last_value,pending_since,notified_at FROM alert_states').fetchall()
    }

    queued = {'offline': 0, 'recovery': 0, 'expiry': 0, 'traffic_warn': 0, 'traffic_exhausted': 0}
    reminder_days = {expiry_days, 3, 1, 0, -1, -3}

    for row in rows:
        nid = int(row['id'])
        name = str(row['name'] or f'#{nid}')
        meta = _node_meta_line(row)
        seen = row['last_seen']
        has_agent = bool(row['agent_hash']) and seen is not None

        if has_agent:
            skey = f'node_online:{nid}'
            prev = existing_states.get(skey)
            prev_status = prev['status'] if prev else ''
            is_online = (now_ts - int(seen)) < online_seconds
            if is_online:
                if prev_status == 'alerted_offline':
                    down_since = int(prev.get('pending_since') or seen or now_ts) if prev else now_ts
                    _upsert_state(c, skey, 'online', last_value=str(seen), pending_since=None, notified_at=now_ts, now=now_ts)
                    if offline_enabled:
                        dispatcher.enqueue(
                            event_type='node_recovery',
                            rule_key='node_offline',
                            node_id=nid,
                            node_name=name,
                            title=f'🟢 机器恢复上线 · {name}',
                            lines=[
                                f'机器：{name}（{meta}）',
                                f'断线时长：{_format_duration(now_ts - down_since)}',
                                f'恢复时间：{_format_local_ts(now_ts)}',
                            ],
                            extra={'down_seconds': max(0, now_ts - down_since)},
                            at=now_ts,
                        )
                        queued['recovery'] += 1
                elif prev_status != 'online':
                    _upsert_state(c, skey, 'online', last_value=str(seen), pending_since=None, now=now_ts)
            elif not in_startup_grace:
                down_for = now_ts - int(seen)
                if prev_status in ('', 'online'):
                    _upsert_state(c, skey, 'pending_offline', last_value=str(seen), pending_since=int(seen), now=now_ts)
                elif prev_status == 'pending_offline' and down_for >= offline_grace:
                    _upsert_state(
                        c,
                        skey,
                        'alerted_offline',
                        last_value=str(seen),
                        pending_since=int(prev.get('pending_since') or seen),
                        notified_at=now_ts,
                        now=now_ts,
                    )
                    if offline_enabled:
                        dispatcher.enqueue(
                            event_type='node_offline',
                            rule_key='node_offline',
                            node_id=nid,
                            node_name=name,
                            title=f'🔴 机器掉线告警 · {name}',
                            lines=[
                                f'机器：{name}（{meta}）',
                                f'最后心跳：{_format_local_ts(int(seen))}',
                                f'已失联：{_format_duration(down_for)}',
                            ],
                            extra={'last_seen': int(seen), 'down_seconds': down_for},
                            at=now_ts,
                        )
                        queued['offline'] += 1

        exp_raw = str(row['expires_at'] or '').strip()
        m_exp = _EXPIRY_DATE_RE.fullmatch(exp_raw)
        if m_exp and not is_free_node_price(row['price']):
            try:
                exp_date = dt.date(int(m_exp[1]), int(m_exp[2]), int(m_exp[3]))
            except ValueError:
                exp_date = None
            if exp_date is not None:
                days_left = (exp_date - cur_date).days
                ekey = f'expiry:{nid}'
                prev_exp = existing_states.get(ekey)
                if days_left in reminder_days and (not prev_exp or prev_exp.get('last_value') != today_str):
                    _upsert_state(
                        c,
                        ekey,
                        'reminded',
                        last_value=today_str,
                        pending_since=None,
                        notified_at=now_ts,
                        now=now_ts,
                    )
                    if expiry_enabled:
                        if days_left < 0:
                            status_txt = f'已过期 {-days_left} 天'
                            prefix = '⚠️ 机器已到期'
                        elif days_left == 0:
                            status_txt = '今天到期'
                            prefix = '⏰ 机器今日到期'
                        else:
                            status_txt = f'将在 {days_left} 天后到期'
                            prefix = '⏰ 机器即将到期'
                        renew_txt = '已开启自动续费，请注意核对续费状态' if bool(row['auto_renew']) else '未开启自动续费'
                        price_txt = str(row['price'] or '').strip() or '未设置'
                        dispatcher.enqueue(
                            event_type='expiry_reminder',
                            rule_key='expiry',
                            node_id=nid,
                            node_name=name,
                            title=f'{prefix} · {name}',
                            lines=[
                                f'机器：{name}（{meta}）',
                                f'状态：{status_txt}（到期日 {exp_raw}，{renew_txt}）',
                                f'价格参考：{price_txt}',
                            ],
                            extra={'expires_at': exp_raw, 'days_left': days_left, 'auto_renew': bool(row['auto_renew'])},
                            at=now_ts,
                        )
                        queued['expiry'] += 1

        qinfo = quota_map.get(nid)
        tkey = f'traffic:{nid}'
        prev_tr = existing_states.get(tkey)
        if qinfo:
            cyc_key = str(qinfo.get('cycle_key') or 'never')
            used_b = int(qinfo.get('used_bytes') or 0)
            lim_b = int(qinfo.get('limit_bytes') or 0)
            rem_b = int(qinfo.get('remaining_bytes') or 0)
            pct = float(qinfo.get('usage_pct') or 0.0)
            wpct = int(qinfo.get('warn_pct') or 85)
            mode_lbl = str(qinfo.get('mode_label') or '')
            next_rst = str(qinfo.get('next_reset') or '')
            rst_txt = f'下次重置：{next_rst} 00:00 (UTC+8)' if next_rst else '重置方式：一次性总流量（不自动重置）'
            prev_val = str(prev_tr.get('last_value') or '') if prev_tr else ''
            exh_token = f'{cyc_key}:exhausted'
            warn_token = f'{cyc_key}:warn'
            if bool(qinfo.get('exhausted')):
                if prev_val != exh_token:
                    _upsert_state(c, tkey, 'exhausted', last_value=exh_token, pending_since=None, notified_at=now_ts, now=now_ts)
                    if traffic_enabled:
                        dispatcher.enqueue(
                            event_type='traffic_exhausted',
                            rule_key='traffic',
                            node_id=nid,
                            node_name=name,
                            title=f'🛑 流量已耗尽并自动停测 · {name}',
                            lines=[
                                f'机器：{name}（{meta}）',
                                f'本周期用量：{format_bytes_human(used_b)} / {format_bytes_human(lim_b)}（{pct:.1f}% · {mode_lbl}）',
                                '保护动作：已自动停止该机器一切耗流探测任务，仅维持基础心跳在线状态。',
                                rst_txt,
                            ],
                            extra={'used_bytes': used_b, 'limit_bytes': lim_b, 'usage_pct': pct, 'cycle': cyc_key},
                            at=now_ts,
                        )
                        queued['traffic_exhausted'] += 1
            elif bool(qinfo.get('warn_reached')):
                if prev_val not in (warn_token, exh_token):
                    _upsert_state(c, tkey, 'warn', last_value=warn_token, pending_since=None, notified_at=now_ts, now=now_ts)
                    if traffic_enabled:
                        dispatcher.enqueue(
                            event_type='traffic_warn',
                            rule_key='traffic',
                            node_id=nid,
                            node_name=name,
                            title=f'🟠 流量即将耗尽预警 · {name}',
                            lines=[
                                f'机器：{name}（{meta}）',
                                f'本周期用量：{format_bytes_human(used_b)} / {format_bytes_human(lim_b)}（{pct:.1f}% ≥ 阈值 {wpct}% · {mode_lbl}）',
                                f'剩余可用：{format_bytes_human(rem_b)}',
                                rst_txt,
                            ],
                            extra={'used_bytes': used_b, 'limit_bytes': lim_b, 'usage_pct': pct, 'cycle': cyc_key},
                            at=now_ts,
                        )
                        queued['traffic_warn'] += 1
            elif prev_tr and prev_tr.get('status') != 'ok':
                _upsert_state(c, tkey, 'ok', last_value=f'{cyc_key}:ok', pending_since=None, now=now_ts)
        elif prev_tr and prev_tr.get('status') != 'ok':
            _upsert_state(c, tkey, 'ok', last_value='', pending_since=None, now=now_ts)

    return queued


def evaluate_block_alerts(
    c: sqlite3.Connection,
    dispatcher: AlertDispatcher,
    node_id: int,
    families: list[dict[str, object]],
    now: int,
) -> int:
    """Detect transitions into or out of blocked/partial block-check verdicts."""
    node = c.execute(
        'SELECT id,name,provider,location,group_name FROM nodes WHERE id=?',
        (node_id,),
    ).fetchone()
    if not node:
        return 0
    cfg = load_alert_config(c)
    rules = cfg.get('rules') if isinstance(cfg.get('rules'), dict) else {}
    block_enabled = bool(cfg.get('enabled', True)) and bool(rules.get('block', True))
    name = str(node['name'] or f'#{node_id}')
    meta = _node_meta_line(node)
    sent = 0

    for fam in families:
        f_num = int(fam['family'])  # type: ignore[arg-type]
        kind = str(fam.get('kind') or '')
        label = str(fam.get('label') or kind)
        note = str(fam.get('note') or '')
        skey = f'block:{node_id}:v{f_num}'
        prev = c.execute('SELECT status FROM alert_states WHERE state_key=?', (skey,)).fetchone()
        prev_kind = str(prev['status']) if prev else BLOCK_NONE

        if kind in BLOCK_ALERT_KINDS:
            prev_bad = prev_kind in BLOCK_ALERT_KINDS
            escalated = prev_kind == BLOCK_PARTIAL and kind in BLOCK_SEVERE_KINDS
            if not prev_bad or escalated:
                _upsert_state(c, skey, kind, last_value=label, notified_at=now, now=now)
                if block_enabled:
                    targets = fam.get('targets') if isinstance(fam.get('targets'), list) else []
                    ok_pts = sum(
                        1
                        for t in targets
                        if isinstance(t, dict) and int(t.get('tcp_total') or 0) > 0 and int(t.get('tcp_ok') or 0) > 0
                    )
                    total_pts = sum(1 for t in targets if isinstance(t, dict) and int(t.get('tcp_total') or 0) > 0)
                    lines = [
                        f'机器：{name}（{meta}）',
                        f'协议栈：IPv{f_num} · 结论：{label}',
                    ]
                    if total_pts:
                        lines.append(f'国内测试点可用率：{ok_pts} / {total_pts} 路 TCP 可连')
                    if note:
                        lines.append(f'说明：{note}')
                    dispatcher.enqueue(
                        event_type='block_alert',
                        rule_key='block',
                        node_id=node_id,
                        node_name=name,
                        title=f'🚨 IPv{f_num} 封锁检测异常 · {name}',
                        lines=lines,
                        extra={'family': f_num, 'kind': kind, 'label': label},
                        at=now,
                    )
                    sent += 1
            elif prev_kind != kind:
                _upsert_state(c, skey, kind, last_value=label, now=now)
        elif kind == BLOCK_NONE:
            if prev_kind in BLOCK_ALERT_KINDS:
                _upsert_state(c, skey, BLOCK_NONE, last_value=label, notified_at=now, now=now)
                if block_enabled:
                    dispatcher.enqueue(
                        event_type='block_recovery',
                        rule_key='block',
                        node_id=node_id,
                        node_name=name,
                        title=f'🟢 IPv{f_num} 封锁检测恢复正常 · {name}',
                        lines=[
                            f'机器：{name}（{meta}）',
                            f'协议栈：IPv{f_num} · 前次状态已恢复为「{label}」',
                            f'检测时间：{_format_local_ts(now)}',
                        ],
                        extra={'family': f_num, 'previous_kind': prev_kind},
                        at=now,
                    )
                    sent += 1
            elif prev_kind != BLOCK_NONE:
                _upsert_state(c, skey, BLOCK_NONE, last_value=label, now=now)
    return sent


def _route_change_rank(ev: dict[str, object]) -> tuple[int, str]:
    old_val = str(ev.get('old_label') or '').upper()
    new_val = str(ev.get('new_label') or '').upper()
    if ev.get('recovered'):
        return (1, '恢复')
    old_prem = any(tok in old_val for tok in _PREMIUM_ROUTE_TOKENS)
    new_prem = any(tok in new_val for tok in _PREMIUM_ROUTE_TOKENS)
    new_ord = any(tok in new_val for tok in _ORDINARY_ROUTE_TOKENS)
    if old_prem and (not new_prem or new_ord):
        return (0, '劣化')
    if not old_prem and new_prem:
        return (2, '优化')
    return (3, '变更')


def evaluate_route_alerts(
    c: sqlite3.Connection,
    dispatcher: AlertDispatcher,
    node_id: int,
    route_events: list[dict[str, object]],
    now: int,
) -> int:
    """Aggregate per-batch route changes with cooldown throttling and enqueue a concise alert."""
    if not route_events:
        return 0
    cfg = load_alert_config(c)
    rules = cfg.get('rules') if isinstance(cfg.get('rules'), dict) else {}
    if not (bool(cfg.get('enabled', True)) and bool(rules.get('route', True))):
        return 0
    cooldown = int(cfg.get('cooldown_sec', 300))
    skey = f'route:{node_id}'
    prev = c.execute('SELECT notified_at FROM alert_states WHERE state_key=?', (skey,)).fetchone()
    if prev and prev['notified_at'] and (now - int(prev['notified_at'])) < cooldown:
        return 0
    node = c.execute('SELECT id,name,provider,location,group_name FROM nodes WHERE id=?', (node_id,)).fetchone()
    if not node:
        return 0
    name = str(node['name'] or f'#{node_id}')
    meta = _node_meta_line(node)

    ranked = sorted(route_events, key=lambda e: _route_change_rank(e)[0])
    has_degrade = any(_route_change_rank(e)[0] == 0 for e in ranked)
    title = (
        f'⚠️ 路由劣化告警 · {name}'
        if has_degrade
        else f'🔀 路由变更通知 · {name}'
    )
    lines = [
        f'机器：{name}（{meta}）',
        f'本轮共检测到 {len(ranked)} 条链路变化：',
    ]
    for ev in ranked[:6]:
        _, tag = _route_change_rank(ev)
        dir_txt = '回程' if ev.get('direction', 'return') == 'return' else '去程'
        region = str(ev.get('region') or '').strip()
        carrier = str(ev.get('carrier') or '').strip()
        scope_txt = f'{region}{carrier}' if (region or carrier) else str(ev.get('scope') or '')
        fam = 'v6' if ev.get('family') == 'ipv6' else 'v4'
        proto = str(ev.get('protocol') or 'tcp').upper()
        lines.append(
            f'• [{tag}] {scope_txt} {dir_txt} ({proto}/{fam})：{ev.get("old_label")} → {ev.get("new_label")}'
        )
    if len(ranked) > 6:
        lines.append(f'…其余 {len(ranked) - 6} 条变化可在面板路由详情中查看。')
    _upsert_state(
        c,
        skey,
        'degraded' if has_degrade else 'changed',
        last_value=f'{len(ranked)}',
        notified_at=now,
        now=now,
    )
    dispatcher.enqueue(
        event_type='route_degraded' if has_degrade else 'route_changed',
        rule_key='route',
        node_id=node_id,
        node_name=name,
        title=title,
        lines=lines,
        extra={'changes': len(ranked), 'degraded': has_degrade},
        at=now,
    )
    return 1


def query_alert_logs(c: sqlite3.Connection, *, limit: int = 40) -> list[dict[str, object]]:
    """Return recent outgoing alert delivery logs for the admin console."""
    cap = max(1, min(200, int(limit)))
    rows = c.execute(
        'SELECT id,at,event_type,node_id,node_name,title,body,channel,ok,error '
        'FROM alert_logs ORDER BY id DESC LIMIT ?',
        (cap,),
    ).fetchall()
    return [
        {
            'id': int(r['id']),
            'at': int(r['at']),
            'event_type': r['event_type'],
            'node_id': r['node_id'],
            'node_name': r['node_name'],
            'title': r['title'],
            'body': r['body'],
            'channel': r['channel'],
            'ok': bool(r['ok']),
            'error': r['error'] or '',
        }
        for r in rows
    ]
