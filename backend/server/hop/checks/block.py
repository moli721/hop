"""IP block / GFW reachability detection (ICMP + TCP verdict engine)."""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict

from hop.monitoring.observations import validate_host
from hop.schema import read_setting, write_setting

BLOCK_NONE = 'ok'
BLOCK_PARTIAL = 'partial'
BLOCK_TCP = 'tcp_blocked'
BLOCK_IP = 'ip_blocked'
BLOCK_TCP_UNKNOWN = 'tcp_down'
BLOCK_NO_TOOL = 'no_tool'

BLOCK_ALLOWED_INTERVALS = frozenset((0, 3600, 10800, 21600, 43200, 86400))
BLOCK_DEFAULT_INTERVAL = 21600
BLOCK_MAX_PER_FAMILY = 12
BLOCK_MAX_TARGETS_TOTAL = 40


def _test_point(name, host, host_v6, port, enabled=False, enabled_v6=False, preset=False) -> dict:
    """One test point; it cannot be switched on for a family it has no address for."""
    return {
        'name': name, 'host': host, 'host_v6': host_v6, 'port': port,
        'enabled': bool(enabled and host), 'enabled_v6': bool(enabled_v6 and host_v6), 'preset': preset,
    }


def block_presets() -> list[dict]:
    """Return built-in China carrier test points matching the forwarder's LatencyPresets."""
    carriers = (('电信', 'ct'), ('联通', 'cu'), ('移动', 'cm'))
    # Chengdu over IPv4 and Sichuan over IPv6 are enabled by default and shown first.
    return [
        _test_point('成都电信', '118.123.218.132', '', 443, enabled=True, preset=True),
        _test_point('成都联通', '101.207.252.191', '', 443, enabled=True, preset=True),
        _test_point('成都移动', 'sc-chengdu-cm-v4.ip.zstaticcdn.com', '', 443, enabled=True, preset=True),
        *(
            _test_point(f'四川{carrier}', '', f'sc-{code}-v6.ip.zstaticcdn.com', 80, enabled_v6=True, preset=True)
            for carrier, code in carriers
        ),
        *(
            _test_point(
                f'{city}{carrier}', f'{area}-{code}-v4.ip.zstaticcdn.com', f'{area}-{code}-v6.ip.zstaticcdn.com', 80,
                preset=True,
            )
            for city, area in (('北京', 'bj'), ('上海', 'sh'), ('广东', 'gd'))
            for carrier, code in carriers
        ),
    ]


def _clean_label(raw, limit: int = 60, *, required: bool = False, field: str = '名称') -> str:
    if raw is None:
        raw = ''
    if not isinstance(raw, str) or len(raw) > limit or any(ord(ch) < 32 for ch in raw):
        raise ValueError(f'{field}格式错误，最多 {limit} 字符')
    out = raw.strip()
    if required and not out:
        raise ValueError(f'{field}不能为空')
    return out


def validate_block_config(body: dict, *, existing: dict, allow_loopback: bool = False) -> dict:
    """Validate and normalize block-check config payload (interval, enabled, targets)."""
    enabled = bool(body.get('enabled', existing['enabled']))
    interval = body.get('interval', existing['interval'])
    if type(interval) is not int or interval not in BLOCK_ALLOWED_INTERVALS:
        raise ValueError('检测周期仅支持每 1/3/6/12/24 小时或仅手动触发')
    raw_targets = body.get('targets')
    if raw_targets is None:
        targets = existing['targets']
    else:
        if not isinstance(raw_targets, list) or len(raw_targets) > BLOCK_MAX_TARGETS_TOTAL:
            raise ValueError(f'测试点数量超出限制（最多 {BLOCK_MAX_TARGETS_TOTAL} 个）')
        presets = {p['name']: p for p in block_presets()}
        by_name: dict[str, dict] = {}
        for item in raw_targets:
            if not isinstance(item, dict):
                raise ValueError('测试点项格式无效')
            name = _clean_label(item.get('name'), 60, required=True, field='测试点名称')
            if name in by_name:
                raise ValueError(f'测试点名称重复：{name}')
            on = item.get('enabled'), item.get('enabled_v6')
            if name in presets:
                preset = presets[name]
                by_name[name] = _test_point(name, preset['host'], preset['host_v6'], preset['port'], *on, preset=True)
                continue
            host = _clean_label(item.get('host'), 253, field='IPv4 地址')
            host_v6 = _clean_label(item.get('host_v6'), 253, field='IPv6 地址')
            if not host and not host_v6:
                raise ValueError(f'测试点「{name}」需至少填写 IPv4 或 IPv6 地址')
            host, host_v6 = (h and validate_host(h, allow_loopback=allow_loopback) for h in (host, host_v6))
            port = item.get('port', 80)
            if type(port) is not int or not 1 <= port <= 65535:
                raise ValueError(f'测试点「{name}」端口必须为 1–65535 的整数')
            by_name[name] = _test_point(name, host, host_v6, port, *on)
        targets = list(by_name.values())
        if max(sum(t[key] for t in targets) for key in ('enabled', 'enabled_v6')) > BLOCK_MAX_PER_FAMILY:
            raise ValueError(f'IPv4 与 IPv6 各自最多启用 {BLOCK_MAX_PER_FAMILY} 个测试点')
    return {'enabled': enabled, 'interval': interval if enabled else 0, 'targets': targets}


def load_block_config(c: sqlite3.Connection) -> dict:
    """Load block-check config from app_settings, merging preset defaults cleanly."""
    saved = read_setting(c, 'block_config')
    interval = saved.get('interval')
    if type(interval) is not int or interval not in BLOCK_ALLOWED_INTERVALS:
        interval = BLOCK_DEFAULT_INTERVAL
    targets = block_presets()
    if isinstance(saved.get('targets'), list) and saved['targets']:
        points = [t for t in saved['targets'] if isinstance(t, dict) and isinstance(t.get('name'), str)]
        by_name = {t['name']: t for t in points}
        for preset in targets:
            choice = by_name.get(preset['name'], {})
            preset['enabled'] = bool(choice.get('enabled') and preset['host'])
            preset['enabled_v6'] = bool(choice.get('enabled_v6') and preset['host_v6'])
        preset_names = {'', *(p['name'] for p in targets)}
        for t in points:
            name = t['name'].strip()
            host, host_v6 = (t[key] if isinstance(t.get(key), str) else '' for key in ('host', 'host_v6'))
            port = t.get('port', 80)
            if name not in preset_names and (host or host_v6) and type(port) is int and 1 <= port <= 65535:
                targets.append(_test_point(name, host, host_v6, port, t.get('enabled'), t.get('enabled_v6')))
    return {'enabled': bool(saved.get('enabled', True)), 'interval': interval, 'targets': targets}


def save_block_config(c: sqlite3.Connection, cfg: dict) -> None:
    write_setting(c, 'block_config', cfg)


def block_targets_for_agent(cfg: dict) -> tuple[list[dict], list[dict]]:
    """Build active IPv4 & IPv6 target lists for Agent execution (with preset fallback)."""
    def switched_on(targets, enabled, host):
        return [{'name': t['name'], 'host': t[host], 'port': t['port']} for t in targets if t[enabled]][:BLOCK_MAX_PER_FAMILY]
    v4, v6 = (
        switched_on(cfg['targets'], *keys) or switched_on(block_presets(), *keys)
        for keys in (('enabled', 'host'), ('enabled_v6', 'host_v6'))
    )
    return v4, v6


def judge_block_family(family: int, targets: list[dict]) -> dict:
    """Classify one address family's China reachability into one of 6 verdicts."""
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
    c.executemany(
        'INSERT INTO block_checks(node_id,family,kind,label,note,targets_json,checked_at) VALUES(?,?,?,?,?,?,?)',
        [
            (
                node_id, fam['family'], fam['kind'], fam['label'], fam['note'],
                json.dumps(fam['targets'], ensure_ascii=False, separators=(',', ':')), checked_at,
            )
            for fam in families
        ],
    )


def query_block_summaries(
    c: sqlite3.Connection,
    node_ids: list[int] | None = None,
    *,
    public: bool = True,
) -> dict[int, list[dict]]:
    """Query latest block-check states grouped by node_id; strips target IPs/ports for public API."""
    where = '' if node_ids is None else f"WHERE node_id IN ({','.join('?' for _ in node_ids)})"
    rows = c.execute(
        'SELECT node_id,family,kind,label,note,targets_json,checked_at '
        f'FROM block_checks {where} ORDER BY node_id, family',
        node_ids or (),
    ).fetchall()
    grouped: dict[int, list[dict]] = defaultdict(list)
    for r in rows:
        try:
            targets = json.loads(r['targets_json'] or '[]')
        except ValueError:
            targets = []
        grouped[r['node_id']].append({
            **{key: r[key] for key in ('family', 'kind', 'label', 'note', 'checked_at')},
            'targets': [
                {
                    'name': t.get('name', ''),
                    'icmp_loss': t.get('icmp_loss'),
                    'tcp_ok': int(t.get('tcp_ok') or 0),
                    'tcp_total': int(t.get('tcp_total') or 0),
                    **({} if public else {'ip': t.get('ip', ''), 'port': int(t.get('port') or 0)}),
                }
                for t in targets if isinstance(t, dict)
            ],
        })
    return dict(grouped)
