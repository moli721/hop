"""IP block / GFW reachability detection (hop-forwarder-parity ICMP + TCP verdict engine)."""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict

from hop.monitoring.observations import validate_host

BLOCK_NONE = 'ok'
BLOCK_PARTIAL = 'partial'
BLOCK_TCP = 'tcp_blocked'
BLOCK_IP = 'ip_blocked'
BLOCK_TCP_UNKNOWN = 'tcp_down'
BLOCK_NO_TOOL = 'no_tool'

BLOCK_KINDS = frozenset((
    BLOCK_NONE, BLOCK_PARTIAL, BLOCK_TCP, BLOCK_IP, BLOCK_TCP_UNKNOWN, BLOCK_NO_TOOL,
))
BLOCKED_VERDICTS = frozenset((BLOCK_TCP, BLOCK_IP, BLOCK_TCP_UNKNOWN))
BLOCK_ALLOWED_INTERVALS = frozenset((0, 3600, 10800, 21600, 43200, 86400))
BLOCK_DEFAULT_INTERVAL = 21600
BLOCK_MAX_PER_FAMILY = 12
BLOCK_MAX_TARGETS_TOTAL = 40
BLOCK_PROBES = 4


def block_presets() -> list[dict]:
    """Return built-in China carrier test points matching hop-forwarder LatencyPresets."""
    carriers = (('电信', 'ct'), ('联通', 'cu'), ('移动', 'cm'))
    out: list[dict] = [
        # Chengdu over IPv4 and Sichuan over IPv6 are enabled by default and shown first.
        {
            'name': '成都电信', 'host': '118.123.218.132', 'host_v6': '',
            'port': 443, 'enabled': True, 'enabled_v6': False, 'preset': True,
        },
        {
            'name': '成都联通', 'host': '101.207.252.191', 'host_v6': '',
            'port': 443, 'enabled': True, 'enabled_v6': False, 'preset': True,
        },
        {
            'name': '成都移动', 'host': 'sc-chengdu-cm-v4.ip.zstaticcdn.com', 'host_v6': '',
            'port': 443, 'enabled': True, 'enabled_v6': False, 'preset': True,
        },
    ]
    for cname, kcode in carriers:
        out.append({
            'name': f'四川{cname}',
            'host': '',
            'host_v6': f'sc-{kcode}-v6.ip.zstaticcdn.com',
            'port': 80,
            'enabled': False,
            'enabled_v6': True,
            'preset': True,
        })
    for city, ccode in (('北京', 'bj'), ('上海', 'sh'), ('广东', 'gd')):
        for cname, kcode in carriers:
            out.append({
                'name': f'{city}{cname}',
                'host': f'{ccode}-{kcode}-v4.ip.zstaticcdn.com',
                'host_v6': f'{ccode}-{kcode}-v6.ip.zstaticcdn.com',
                'port': 80,
                'enabled': False,
                'enabled_v6': False,
                'preset': True,
            })
    return out


def default_block_config() -> dict:
    """Return default block-check schedule and preset target list."""
    return {
        'enabled': True,
        'interval': BLOCK_DEFAULT_INTERVAL,
        'targets': block_presets(),
    }


def _clean_label(raw, limit: int = 60, *, required: bool = False, field: str = '名称') -> str:
    if raw is None:
        raw = ''
    if not isinstance(raw, str) or len(raw) > limit or any(ord(ch) < 32 for ch in raw):
        raise ValueError(f'{field}格式错误，最多 {limit} 字符')
    out = raw.strip()
    if required and not out:
        raise ValueError(f'{field}不能为空')
    return out


def validate_block_config(body: dict, *, allow_loopback: bool = False, existing: dict | None = None) -> dict:
    """Validate and normalize block-check config payload (interval, enabled, targets)."""
    base = existing if isinstance(existing, dict) else default_block_config()
    enabled = bool(body.get('enabled', base.get('enabled', True)))
    interval = body.get('interval', base.get('interval', BLOCK_DEFAULT_INTERVAL))
    if type(interval) is not int or interval not in BLOCK_ALLOWED_INTERVALS:
        raise ValueError('检测周期仅支持每 1/3/6/12/24 小时或仅手动触发')
    if not enabled:
        interval = 0

    raw_targets = body.get('targets')
    if raw_targets is None:
        targets = list(base.get('targets') or block_presets())
    else:
        if not isinstance(raw_targets, list) or len(raw_targets) > BLOCK_MAX_TARGETS_TOTAL:
            raise ValueError(f'测试点数量超出限制（最多 {BLOCK_MAX_TARGETS_TOTAL} 个）')
        preset_map = {p['name']: p for p in block_presets()}
        seen_names: set[str] = set()
        targets = []
        en4 = en6 = 0
        for item in raw_targets:
            if not isinstance(item, dict):
                raise ValueError('测试点项格式无效')
            name = _clean_label(item.get('name'), 60, required=True, field='测试点名称')
            if name in seen_names:
                raise ValueError(f'测试点名称重复：{name}')
            seen_names.add(name)
            p_def = preset_map.get(name)
            if p_def is not None:
                host = p_def['host']
                host_v6 = p_def['host_v6']
                port = p_def['port']
                is_preset = True
            else:
                raw_h4 = _clean_label(item.get('host'), 253, field='IPv4 地址')
                raw_h6 = _clean_label(item.get('host_v6'), 253, field='IPv6 地址')
                if not raw_h4 and not raw_h6:
                    raise ValueError(f'测试点「{name}」需至少填写 IPv4 或 IPv6 地址')
                host = validate_host(raw_h4, allow_loopback=allow_loopback) if raw_h4 else ''
                host_v6 = validate_host(raw_h6, allow_loopback=allow_loopback) if raw_h6 else ''
                port = item.get('port', 80)
                if type(port) is not int or not 1 <= port <= 65535:
                    raise ValueError(f'测试点「{name}」端口必须为 1–65535 的整数')
                is_preset = False
            e4 = bool(item.get('enabled', False)) and bool(host)
            e6 = bool(item.get('enabled_v6', False)) and bool(host_v6)
            if e4:
                en4 += 1
            if e6:
                en6 += 1
            targets.append({
                'name': name,
                'host': host,
                'host_v6': host_v6,
                'port': port,
                'enabled': e4,
                'enabled_v6': e6,
                'preset': is_preset,
            })
        if en4 > BLOCK_MAX_PER_FAMILY or en6 > BLOCK_MAX_PER_FAMILY:
            raise ValueError(f'IPv4 与 IPv6 各自最多启用 {BLOCK_MAX_PER_FAMILY} 个测试点')

    return {
        'enabled': enabled,
        'interval': interval,
        'targets': targets,
    }


def load_block_config(c: sqlite3.Connection) -> dict:
    """Load block-check config from app_settings, merging preset defaults cleanly."""
    presets = block_presets()
    preset_map = {p['name']: p for p in presets}
    row = c.execute("SELECT value FROM app_settings WHERE key='block_config'").fetchone()
    if not row:
        return default_block_config()
    try:
        saved = json.loads(row['value'])
    except (ValueError, TypeError):
        return default_block_config()
    if not isinstance(saved, dict):
        return default_block_config()
    interval = saved.get('interval', BLOCK_DEFAULT_INTERVAL)
    if type(interval) is not int or interval not in BLOCK_ALLOWED_INTERVALS:
        interval = BLOCK_DEFAULT_INTERVAL
    enabled = bool(saved.get('enabled', True))
    raw_targets = saved.get('targets')
    if not isinstance(raw_targets, list) or not raw_targets:
        return {'enabled': enabled, 'interval': interval, 'targets': presets}

    by_name = {
        t['name']: t for t in raw_targets
        if isinstance(t, dict) and isinstance(t.get('name'), str) and t['name'].strip()
    }
    merged: list[dict] = []
    for p in presets:
        s = by_name.get(p['name'])
        if s is not None:
            merged.append({
                **p,
                'enabled': bool(s.get('enabled', False)) and bool(p['host']),
                'enabled_v6': bool(s.get('enabled_v6', False)) and bool(p['host_v6']),
            })
        else:
            merged.append({**p, 'enabled': False, 'enabled_v6': False})
    for t in raw_targets:
        if not isinstance(t, dict):
            continue
        name = t.get('name', '').strip() if isinstance(t.get('name'), str) else ''
        if not name or name in preset_map:
            continue
        host = t.get('host', '') if isinstance(t.get('host'), str) else ''
        host_v6 = t.get('host_v6', '') if isinstance(t.get('host_v6'), str) else ''
        port = t.get('port', 80)
        if not (host or host_v6) or type(port) is not int or not 1 <= port <= 65535:
            continue
        merged.append({
            'name': name,
            'host': host,
            'host_v6': host_v6,
            'port': port,
            'enabled': bool(t.get('enabled', False)) and bool(host),
            'enabled_v6': bool(t.get('enabled_v6', False)) and bool(host_v6),
            'preset': False,
        })
    return {'enabled': enabled, 'interval': interval, 'targets': merged}


def save_block_config(c: sqlite3.Connection, cfg: dict) -> None:
    """Persist block-check config to app_settings."""
    blob = json.dumps(cfg, ensure_ascii=False, separators=(',', ':'))
    c.execute(
        "INSERT INTO app_settings(key,value) VALUES('block_config',?) "
        'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
        (blob,),
    )


def block_targets_for_agent(cfg: dict) -> tuple[list[dict], list[dict]]:
    """Build active IPv4 & IPv6 target lists for Agent execution (with preset fallback)."""
    targets = cfg.get('targets') or block_presets()
    v4: list[dict] = []
    v6: list[dict] = []
    for t in targets:
        if t.get('enabled') and t.get('host'):
            v4.append({'name': t['name'], 'host': t['host'], 'port': int(t.get('port', 80))})
        if t.get('enabled_v6') and t.get('host_v6'):
            v6.append({'name': t['name'], 'host': t['host_v6'], 'port': int(t.get('port', 80))})
    if not v4:
        for p in block_presets():
            if p['enabled'] and p['host']:
                v4.append({'name': p['name'], 'host': p['host'], 'port': p['port']})
    if not v6:
        for p in block_presets():
            if p['enabled_v6'] and p['host_v6']:
                v6.append({'name': p['name'], 'host': p['host_v6'], 'port': p['port']})
    return v4[:BLOCK_MAX_PER_FAMILY], v6[:BLOCK_MAX_PER_FAMILY]


def judge_block_family(family: int, targets: list[dict]) -> dict:
    """Classify one address family's China reachability into hop-forwarder's 6 verdicts."""
    dead: list[str] = []
    tested = 0
    ping_known = False
    ping_reached = False
    for t in targets:
        loss = t.get('icmp_loss')
        if loss is not None:
            ping_known = True
            if loss < 100:
                ping_reached = True
        tcp_total = int(t.get('tcp_total') or 0)
        if tcp_total <= 0:
            continue
        tested += 1
        if int(t.get('tcp_ok') or 0) == 0:
            dead.append(str(t.get('name') or ''))

    note = ''
    if tested == 0:
        kind, label = BLOCK_NO_TOOL, '无法检测'
        note = '机器上没有可用的 TCP 探测目标或工具'
    elif not dead:
        kind, label = BLOCK_NONE, '正常'
        if ping_known and not ping_reached:
            note = 'TCP 都能连上；测试点不回应 ping，不影响结论'
    elif len(dead) < tested:
        kind, label = BLOCK_PARTIAL, '部分线路不通'
        note = '、'.join(dead) + ' 连不上，其余正常；多半是线路问题，不是被封'
    elif ping_reached:
        kind, label = BLOCK_TCP, 'TCP 阻断'
        note = 'ping 得通国内，TCP 一个都连不上：地址没被封，TCP 被阻断'
    elif ping_known:
        kind, label = BLOCK_IP, '疑似 IP 被墙'
        note = 'ping 和 TCP 都到不了国内，而境外能正常连上这台机器'
    else:
        kind, label = BLOCK_TCP_UNKNOWN, '国内 TCP 不通'
        note = '机器上没有 ping，分不出是 IP 被墙还是 TCP 阻断'

    return {
        'family': family,
        'kind': kind,
        'label': label,
        'note': note,
        'targets': targets,
    }


def validate_block_report(body: dict) -> list[dict]:
    """Validate Agent block-check payload and compute authoritative server-side verdicts."""
    raw_fams = body.get('families')
    if not isinstance(raw_fams, list) or not raw_fams or len(raw_fams) > 2:
        raise ValueError('families 参数必须为 1–2 个地址族')
    seen_fams: set[int] = set()
    judged: list[dict] = []
    for fobj in raw_fams:
        if not isinstance(fobj, dict):
            raise ValueError('地址族检测结果格式无效')
        fam = fobj.get('family')
        if fam not in (4, 6) or fam in seen_fams:
            raise ValueError('family 仅支持 4 或 6 且不可重复')
        seen_fams.add(fam)
        raw_t = fobj.get('targets')
        if not isinstance(raw_t, list) or not 1 <= len(raw_t) <= BLOCK_MAX_PER_FAMILY:
            raise ValueError(f'每个地址族需包含 1–{BLOCK_MAX_PER_FAMILY} 个测试点结果')
        clean_targets: list[dict] = []
        for item in raw_t:
            if not isinstance(item, dict):
                raise ValueError('单条测试点结果格式无效')
            name = _clean_label(item.get('name'), 60, required=True, field='测试点名称')
            ip_str = _clean_label(item.get('ip', ''), 64, field='测试点地址')
            port = item.get('port', 80)
            if type(port) is not int or not 0 <= port <= 65535:
                raise ValueError('测试点端口无效')
            icmp_loss = item.get('icmp_loss')
            if icmp_loss is not None:
                if type(icmp_loss) not in (int, float) or not 0 <= icmp_loss <= 100:
                    raise ValueError('icmp_loss 需为 0–100 或 null')
                icmp_loss = int(round(float(icmp_loss)))
            tcp_total = item.get('tcp_total', 0)
            tcp_ok = item.get('tcp_ok', 0)
            if (
                type(tcp_total) is not int or not 0 <= tcp_total <= 10
                or type(tcp_ok) is not int or not 0 <= tcp_ok <= tcp_total
            ):
                raise ValueError('tcp_ok / tcp_total 数值无效')
            clean_targets.append({
                'name': name,
                'ip': ip_str,
                'port': port,
                'icmp_loss': icmp_loss,
                'tcp_ok': tcp_ok,
                'tcp_total': tcp_total,
            })
        judged.append(judge_block_family(fam, clean_targets))
    judged.sort(key=lambda x: x['family'])
    return judged


def replace_node_block_checks(c: sqlite3.Connection, node_id: int, families: list[dict], checked_at: int) -> None:
    """Atomically replace a node's block-check results across families."""
    c.execute('DELETE FROM block_checks WHERE node_id=?', (node_id,))
    for fam in families:
        c.execute(
            'INSERT INTO block_checks(node_id,family,kind,label,note,targets_json,checked_at) '
            'VALUES(?,?,?,?,?,?,?)',
            (
                node_id,
                int(fam['family']),
                fam['kind'],
                fam['label'],
                fam.get('note', ''),
                json.dumps(fam['targets'], ensure_ascii=False, separators=(',', ':')),
                checked_at,
            ),
        )


def query_block_summaries(
    c: sqlite3.Connection,
    node_ids: list[int] | None = None,
    *,
    public: bool = True,
) -> dict[int, list[dict]]:
    """Query latest block-check states grouped by node_id; strips target IPs/ports for public API."""
    if node_ids is not None:
        if not node_ids:
            return {}
        ph = ','.join('?' for _ in node_ids)
        rows = c.execute(
            f'SELECT node_id,family,kind,label,note,targets_json,checked_at '
            f'FROM block_checks WHERE node_id IN ({ph}) ORDER BY node_id, family',
            (*node_ids,),
        ).fetchall()
    else:
        rows = c.execute(
            'SELECT node_id,family,kind,label,note,targets_json,checked_at '
            'FROM block_checks ORDER BY node_id, family'
        ).fetchall()

    grouped: dict[int, list[dict]] = defaultdict(list)
    for r in rows:
        try:
            raw_targets = json.loads(r['targets_json']) if r['targets_json'] else []
        except (ValueError, TypeError):
            raw_targets = []
        if public:
            targets_out = [
                {
                    'name': t.get('name', ''),
                    'icmp_loss': t.get('icmp_loss'),
                    'tcp_ok': int(t.get('tcp_ok') or 0),
                    'tcp_total': int(t.get('tcp_total') or 0),
                }
                for t in raw_targets if isinstance(t, dict)
            ]
        else:
            targets_out = [
                {
                    'name': t.get('name', ''),
                    'ip': t.get('ip', ''),
                    'port': int(t.get('port') or 0),
                    'icmp_loss': t.get('icmp_loss'),
                    'tcp_ok': int(t.get('tcp_ok') or 0),
                    'tcp_total': int(t.get('tcp_total') or 0),
                }
                for t in raw_targets if isinstance(t, dict)
            ]
        grouped[r['node_id']].append({
            'family': int(r['family']),
            'kind': r['kind'],
            'label': r['label'],
            'note': r['note'] or '',
            'checked_at': int(r['checked_at']),
            'targets': targets_out,
        })
    return dict(grouped)
