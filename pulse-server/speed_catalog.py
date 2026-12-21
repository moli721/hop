"""Public single-thread speedtest catalog (31 provinces x 3 carriers), config and aggregation."""
from __future__ import annotations

import json
import math
import time
from collections import defaultdict

# All 31 mainland provinces with capital cities for CAICT (globalspeed) server matching
# ordered neutrally by standard administrative geographic regions (no default region bias).
SPEED_PROVINCES: tuple[tuple[str, str], ...] = (
    ('北京', '北京'),
    ('天津', '天津'),
    ('河北', '石家庄'),
    ('山西', '太原'),
    ('内蒙古', '呼和浩特'),
    ('辽宁', '沈阳'),
    ('吉林', '长春'),
    ('黑龙江', '哈尔滨'),
    ('上海', '上海'),
    ('江苏', '南京'),
    ('浙江', '杭州'),
    ('安徽', '合肥'),
    ('福建', '福州'),
    ('江西', '南昌'),
    ('山东', '济南'),
    ('河南', '郑州'),
    ('湖北', '武汉'),
    ('湖南', '长沙'),
    ('广东', '广州'),
    ('广西', '南宁'),
    ('海南', '海口'),
    ('重庆', '重庆'),
    ('四川', '成都'),
    ('贵州', '贵阳'),
    ('云南', '昆明'),
    ('西藏', '拉萨'),
    ('陕西', '西安'),
    ('甘肃', '兰州'),
    ('青海', '西宁'),
    ('宁夏', '银川'),
    ('新疆', '乌鲁木齐'),
)

SPEED_CARRIERS: tuple[str, ...] = ('电信', '联通', '移动')

ALL_SPEED_TARGETS: tuple[dict[str, str], ...] = tuple(
    {'name': f'{prov}{car}', 'region': prov, 'city': city, 'carrier': car}
    for prov, city in SPEED_PROVINCES
    for car in SPEED_CARRIERS
)

DEFAULT_SPEED_PROVINCES: tuple[str, ...] = ()

SPEED_TARGETS: tuple[dict[str, str], ...] = ()

SPEED_TARGET_MAP: dict[str, dict[str, str]] = {t['name']: t for t in ALL_SPEED_TARGETS}
SPEED_TARGET_ORDER: dict[str, int] = {t['name']: idx for idx, t in enumerate(ALL_SPEED_TARGETS)}

# Verified public CAICT (globalspeed) direct carrier endpoints (31 provinces x 3 carriers)
# used as automatic fallback when CAICT dispatch controllers rate-limit overseas IPs.
SPEED_FALLBACK_ENDPOINTS: dict[str, tuple[tuple[str, int], ...]] = {
    '四川电信': (('182.151.203.2', 65499), ('125.68.168.106', 65499)),
    '四川联通': (('119.6.195.146', 65499), ('113.204.250.254', 65499)),
    '四川移动': (('218.203.250.10', 65499), ('218.201.1.249', 65499)),
    '重庆电信': (('222.181.15.28', 65499), ('58.49.169.102', 65499)),
    '重庆联通': (('113.204.250.254', 65499), ('210.51.215.58', 65499)),
    '重庆移动': (('218.201.1.249', 65499), ('120.202.250.121', 65499)),
    '北京电信': (('219.141.150.166', 65499), ('219.150.86.250', 65499)),
    '北京联通': (('61.135.214.54', 65499), ('61.136.26.162', 65499)),
    '北京移动': (('111.13.60.33', 65499), ('111.31.13.134', 65499)),
    '上海电信': (('124.74.52.254', 65499), ('218.2.122.246', 65499)),
    '上海联通': (('210.51.57.10', 65499), ('58.240.44.42', 65499)),
    '上海移动': (('117.135.123.34', 65499), ('183.207.81.142', 65499)),
    '广东电信': (('61.144.6.18', 65499), ('113.108.72.2', 65499)),
    '广东联通': (('218.107.8.18', 65499), ('112.90.72.190', 65499)),
    '广东移动': (('183.235.59.38', 65499), ('120.240.25.146', 9443)),
    '天津电信': (('219.150.86.250', 65499), ('219.141.150.166', 65499)),
    '天津联通': (('61.136.26.162', 65499), ('61.135.214.54', 65499)),
    '天津移动': (('111.31.13.134', 65499), ('111.13.60.33', 65499)),
    '河北电信': (('222.223.188.18', 65499), ('219.141.150.166', 65499)),
    '河北联通': (('61.240.159.62', 65499), ('61.135.214.54', 65499)),
    '河北移动': (('111.11.26.126', 65499), ('111.13.60.33', 65499)),
    '山西电信': (('1.71.188.242', 65499), ('222.223.188.18', 65499)),
    '山西联通': (('221.204.5.246', 65499), ('61.240.159.62', 65499)),
    '山西移动': (('183.203.217.254', 65499), ('111.11.26.126', 65499)),
    '内蒙古电信': (('123.178.211.250', 65499), ('123.178.237.74', 65499)),
    '内蒙古联通': (('116.113.69.194', 65499), ('61.138.77.34', 65499)),
    '内蒙古移动': (('111.56.17.194', 65499), ('211.138.84.210', 65499)),
    '辽宁电信': (('59.44.39.110', 65499), ('59.47.25.166', 65499)),
    '辽宁联通': (('218.60.58.34', 65499), ('60.18.93.98', 65499)),
    '辽宁移动': (('211.137.3.218', 65499), ('223.100.110.106', 65499)),
    '吉林电信': (('175.30.87.57', 65499), ('222.168.119.56', 65499)),
    '吉林联通': (('221.9.126.14', 65499), ('61.138.175.186', 65499)),
    '吉林移动': (('111.26.16.67', 65499), ('111.26.16.83', 65499)),
    '黑龙江电信': (('112.100.116.86', 65499), ('112.100.18.218', 65499)),
    '黑龙江联通': (('1.62.182.214', 65499), ('60.11.77.194', 65499)),
    '黑龙江移动': (('218.203.2.162', 65499), ('218.203.2.194', 65499)),
    '江苏电信': (('218.2.122.246', 65499), ('124.74.52.254', 65499)),
    '江苏联通': (('58.240.44.42', 65499), ('210.51.57.10', 65499)),
    '江苏移动': (('183.207.81.142', 65499), ('223.68.74.170', 65499)),
    '浙江电信': (('122.224.131.202', 65499), ('60.190.96.182', 65499)),
    '浙江联通': (('61.241.69.126', 65499), ('221.12.86.118', 65499)),
    '浙江移动': (('39.172.212.2', 65499), ('112.11.124.130', 65499)),
    '安徽电信': (('60.168.111.2', 65499), ('60.172.56.210', 65499)),
    '安徽联通': (('58.242.193.30', 65499), ('58.242.125.90', 65499)),
    '安徽移动': (('120.210.91.18', 65499), ('211.141.236.78', 65499)),
    '福建电信': (('61.154.8.38', 65499), ('61.131.46.178', 65499)),
    '福建联通': (('58.22.104.28', 65499), ('61.241.69.126', 65499)),
    '福建移动': (('112.50.250.58', 65499), ('112.50.254.29', 65499)),
    '江西电信': (('59.52.20.90', 65499), ('117.40.209.34', 65499)),
    '江西联通': (('171.34.10.46', 65499), ('171.35.102.146', 65499)),
    '江西移动': (('183.216.16.146', 65499), ('120.203.83.246', 65499)),
    '山东电信': (('58.56.118.126', 65499), ('58.59.89.230', 65499)),
    '山东联通': (('123.129.205.78', 65499), ('61.156.222.230', 65499)),
    '山东移动': (('120.192.83.146', 65499), ('111.14.190.122', 65499)),
    '河南电信': (('171.8.150.138', 65499), ('222.223.188.18', 65499)),
    '河南联通': (('61.52.252.214', 65499), ('61.163.113.98', 65499)),
    '河南移动': (('211.142.193.117', 65499), ('120.194.106.14', 65499)),
    '湖北电信': (('58.49.169.102', 65499), ('58.51.189.154', 65499)),
    '湖北联通': (('210.51.215.58', 65499), ('113.204.250.254', 65499)),
    '湖北移动': (('120.202.250.121', 65499), ('218.201.1.249', 65499)),
    '湖南电信': (('222.247.30.246', 65499), ('218.77.8.182', 65499)),
    '湖南联通': (('110.53.162.203', 65499), ('110.52.230.249', 65499)),
    '湖南移动': (('111.8.9.149', 65499), ('111.8.9.181', 65499)),
    '广西电信': (('113.12.69.218', 65499), ('113.108.72.2', 65499)),
    '广西联通': (('221.7.135.254', 65499), ('112.90.72.190', 65499)),
    '广西移动': (('111.12.79.250', 65499), ('218.204.182.226', 65499)),
    '海南电信': (('202.100.215.94', 65499), ('113.108.72.2', 65499)),
    '海南联通': (('113.59.34.113', 65499), ('112.90.72.190', 65499)),
    '海南移动': (('221.182.128.198', 65499), ('218.204.182.226', 65499)),
    '贵州电信': (('202.101.65.38', 65499), ('222.181.15.28', 65499)),
    '贵州联通': (('221.13.22.18', 65499), ('113.204.250.254', 65499)),
    '贵州移动': (('211.139.1.6', 65499), ('218.201.1.249', 65499)),
    '云南电信': (('61.138.214.74', 65499), ('222.220.253.114', 65499)),
    '云南联通': (('221.213.40.106', 65499), ('221.213.135.10', 65499)),
    '云南移动': (('211.139.28.246', 65499), ('183.224.96.142', 65499)),
    '西藏电信': (('124.31.210.30', 65499), ('220.182.20.2', 65499)),
    '西藏联通': (('116.172.244.166', 65499), ('116.172.244.190', 65499)),
    '西藏移动': (('221.179.228.29', 65499), ('221.179.239.12', 65499)),
    '陕西电信': (('124.114.230.2', 65499), ('222.181.15.28', 65499)),
    '陕西联通': (('113.200.71.206', 65499), ('113.204.250.254', 65499)),
    '陕西移动': (('120.192.243.190', 65499), ('218.201.1.249', 65499)),
    '甘肃电信': (('61.178.53.70', 65499), ('61.134.94.130', 65499)),
    '甘肃联通': (('60.13.41.246', 65499), ('115.85.229.7', 65499)),
    '甘肃移动': (('117.157.96.118', 65499), ('117.156.191.42', 65499)),
    '青海电信': (('220.167.161.213', 65499), ('202.100.154.22', 65499)),
    '青海联通': (('221.207.62.186', 65499), ('116.177.41.73', 65499)),
    '青海移动': (('111.12.209.82', 65499), ('111.12.161.214', 65499)),
    '宁夏电信': (('222.75.162.202', 65499), ('61.178.53.70', 65499)),
    '宁夏联通': (('42.63.1.254', 65499), ('60.13.41.246', 65499)),
    '宁夏移动': (('211.138.62.126', 65499), ('117.157.96.118', 65499)),
    '新疆电信': (('222.83.20.90', 65499), ('61.178.53.70', 65499)),
    '新疆联通': (('60.13.133.150', 65499), ('60.13.41.246', 65499)),
    '新疆移动': (('117.191.14.118', 65499), ('117.157.96.118', 65499)),
}

SPEED_DIRECTIONS = frozenset(('return', 'outbound'))
SPEED_FAMILIES = frozenset(('ipv4', 'ipv6'))
SPEED_STATUSES = frozenset(('ok', 'failed'))
SPEED_MAX_ROUNDS = 24
SPEED_INTERVAL = 604800
SPEED_DURATION = 10
SPEED_RETENTION_SECONDS = 90 * 86400
MAX_SELECTED_SPEED_TARGETS = 18
SPEED_CONFIG_SETTING_KEY = 'speed.config'


def _with_fallback(target: dict[str, str]) -> dict:
    item = dict(target)
    eps = SPEED_FALLBACK_ENDPOINTS.get(target['name'])
    if eps:
        item['endpoints'] = [[ip, port] for ip, port in eps]
    return item


def speed_targets_payload(names: list[str] | tuple[str, ...] | None = None) -> list[dict]:
    """Return speedtest target definitions (with fallback endpoints) for the selected targets."""
    if not names:
        return []
    out: list[dict] = []
    seen: set[str] = set()
    for name in names:
        if name in SPEED_TARGET_MAP and name not in seen:
            seen.add(name)
            out.append(_with_fallback(SPEED_TARGET_MAP[name]))
    return out


def load_speed_config(conn) -> dict:
    """Load persisted single-thread speedtest configuration from app_settings (default unselected)."""
    default_cfg = {
        'enabled': True,
        'interval': SPEED_INTERVAL,
        'targets': [],
    }
    try:
        row = conn.execute(
            'SELECT value FROM app_settings WHERE key=?',
            (SPEED_CONFIG_SETTING_KEY,),
        ).fetchone()
    except Exception:
        return default_cfg
    if not row:
        return default_cfg
    try:
        raw = json.loads(row['value'])
    except ValueError:
        return default_cfg
    if not isinstance(raw, dict):
        return default_cfg
    seen: set[str] = set()
    names: list[str] = []
    for n in (raw.get('targets') or []):
        if isinstance(n, str) and n in SPEED_TARGET_MAP and n not in seen:
            seen.add(n)
            names.append(n)
    names.sort(key=lambda n: SPEED_TARGET_ORDER.get(n, 999))
    interval = raw.get('interval', SPEED_INTERVAL)
    if type(interval) is not int or not (interval == 0 or 1800 <= interval <= 604800):
        interval = SPEED_INTERVAL
    enabled = bool(raw.get('enabled', True))
    return {
        'enabled': enabled,
        'interval': interval,
        'targets': names[:MAX_SELECTED_SPEED_TARGETS],
    }


def validate_speed_config(body: dict) -> dict:
    """Validate admin-submitted speedtest target & schedule configuration (0..MAX_SELECTED_SPEED_TARGETS)."""
    if not isinstance(body, dict):
        raise ValueError('测速配置格式无效')
    raw_targets = body.get('targets')
    if not isinstance(raw_targets, list) or not 0 <= len(raw_targets) <= MAX_SELECTED_SPEED_TARGETS:
        raise ValueError(f'测速点最多可选择 {MAX_SELECTED_SPEED_TARGETS} 个')
    cleaned: list[str] = []
    seen: set[str] = set()
    for name in raw_targets:
        if not isinstance(name, str) or name not in SPEED_TARGET_MAP:
            raise ValueError(f'不支持的测速点：{name}')
        if name not in seen:
            seen.add(name)
            cleaned.append(name)
    cleaned.sort(key=lambda n: SPEED_TARGET_ORDER.get(n, 999))
    interval = body.get('interval', SPEED_INTERVAL)
    if type(interval) is not int or not (interval == 0 or 1800 <= interval <= 604800):
        raise ValueError('定时测速周期无效（仅支持 0 手动或 1800–604800 秒）')
    enabled = bool(body.get('enabled', True))
    return {
        'enabled': enabled,
        'interval': interval,
        'targets': cleaned,
    }


def save_speed_config(conn, cfg: dict) -> None:
    """Persist validated speedtest configuration into app_settings."""
    conn.execute(
        'INSERT INTO app_settings(key, value) VALUES(?, ?) '
        'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
        (SPEED_CONFIG_SETTING_KEY, json.dumps(cfg, ensure_ascii=False)),
    )


def _clean_float(value: object, upper: float) -> float | None:
    if value is None:
        return None
    if type(value) not in (int, float) or not math.isfinite(float(value)):
        raise ValueError('测速数值格式无效')
    num = float(value)
    if not 0.0 <= num <= upper:
        raise ValueError('测速数值超出有效范围')
    return round(num, 2)


def _clean_int(value: object, upper: int) -> int | None:
    if value is None:
        return None
    if type(value) is not int or not 0 <= value <= upper:
        raise ValueError('测速整数字段超出有效范围')
    return value


def validate_speed_batch(body: dict, now: int | None = None) -> tuple[int, str, list[dict]]:
    """Validate an agent-submitted single-thread speedtest round."""
    now = int(time.time()) if now is None else now
    if not isinstance(body, dict):
        raise ValueError('测速批次格式无效')
    family = body.get('family', 'ipv4')
    if family not in SPEED_FAMILIES:
        raise ValueError('测速地址族仅支持 ipv4 / ipv6')
    round_at = body.get('round_at', now)
    if type(round_at) is not int or abs(round_at - now) > 3600:
        round_at = now
    raw_items = body.get('items')
    if not isinstance(raw_items, list) or not 1 <= len(raw_items) <= 64:
        raise ValueError('测速记录条数无效（需为 1–64 条）')

    cleaned: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for item in raw_items:
        if not isinstance(item, dict):
            raise ValueError('单条测速记录格式错误')
        target_name = item.get('target')
        if not isinstance(target_name, str) or target_name not in SPEED_TARGET_MAP:
            continue
        direction = item.get('direction')
        if direction not in SPEED_DIRECTIONS:
            raise ValueError('测速方向仅支持 return / outbound')
        key = (target_name, direction)
        if key in seen:
            continue
        seen.add(key)
        status = item.get('status', 'ok')
        if status not in SPEED_STATUSES:
            raise ValueError('测速状态仅支持 ok / failed')

        raw_series = item.get('per_sec') or []
        if not isinstance(raw_series, list) or len(raw_series) > 20:
            raise ValueError('每秒速率序列格式无效')
        per_sec: list[float] = []
        for v in raw_series:
            parsed = _clean_float(v, 100000.0)
            if parsed is not None:
                per_sec.append(parsed)

        avg_mbps = _clean_float(item.get('avg_mbps'), 100000.0)
        max_mbps = _clean_float(item.get('max_mbps'), 100000.0)
        tcp_rtt_ms = _clean_float(item.get('tcp_rtt_ms'), 60000.0)
        retrans_pkt = _clean_int(item.get('retrans_pkt'), 100_000_000) if direction == 'return' else None

        if status == 'ok':
            if not per_sec and avg_mbps is None:
                raise ValueError('成功的测速记录缺少速率数据')
            if avg_mbps is None and per_sec:
                avg_mbps = round(sum(per_sec) / len(per_sec), 2)
            if max_mbps is None and per_sec:
                max_mbps = round(max(per_sec), 2)
            elif max_mbps is None:
                max_mbps = avg_mbps
        else:
            per_sec = []
            avg_mbps = None
            max_mbps = None
            retrans_pkt = None

        measured = item.get('measured_at', now)
        if type(measured) is not int or abs(measured - now) > 3600:
            measured = now

        meta = SPEED_TARGET_MAP[target_name]
        cleaned.append({
            'target_name': target_name,
            'region': meta['region'],
            'carrier': meta['carrier'],
            'direction': direction,
            'status': status,
            'avg_mbps': avg_mbps,
            'max_mbps': max_mbps,
            'tcp_rtt_ms': tcp_rtt_ms,
            'retrans_pkt': retrans_pkt,
            'per_sec': per_sec,
            'measured_at': measured,
        })

    if not cleaned:
        raise ValueError('测速批次中无有效目标记录')
    return round_at, family, cleaned


def prune_speed_rounds(conn, node_id: int, family: str, now: int | None = None) -> None:
    """Keep at most SPEED_MAX_ROUNDS recent rounds per node and address family."""
    now = int(time.time()) if now is None else now
    conn.execute(
        'DELETE FROM speed_samples WHERE node_id=? AND family=? AND round_at<?',
        (node_id, family, now - SPEED_RETENTION_SECONDS),
    )
    rounds = [
        r[0]
        for r in conn.execute(
            'SELECT DISTINCT round_at FROM speed_samples WHERE node_id=? AND family=? ORDER BY round_at DESC',
            (node_id, family),
        )
    ]
    if len(rounds) > SPEED_MAX_ROUNDS:
        cutoff = rounds[SPEED_MAX_ROUNDS - 1]
        conn.execute(
            'DELETE FROM speed_samples WHERE node_id=? AND family=? AND round_at<?',
            (node_id, family, cutoff),
        )


def build_node_speedtests(conn, node_id: int, family: str = 'ipv4', configured_targets: list[str] | None = None) -> dict:
    """Aggregate stored speedtest rounds for public display (Sichuan first, then configured order)."""
    rows = conn.execute(
        'SELECT round_at, target_name, region, carrier, direction, status, '
        'avg_mbps, max_mbps, tcp_rtt_ms, retrans_pkt, per_sec_json, measured_at '
        'FROM speed_samples WHERE node_id=? AND family=? ORDER BY round_at ASC, id ASC',
        (node_id, family),
    ).fetchall()

    by_round: dict[int, dict[str, dict[str, dict]]] = defaultdict(lambda: {'return': {}, 'outbound': {}})
    round_measured: dict[int, int] = {}
    latest_measured: int | None = None
    observed_names: set[str] = set()

    for r in rows:
        ra = int(r['round_at'])
        ma = int(r['measured_at'])
        if ra not in round_measured or ma > round_measured[ra]:
            round_measured[ra] = ma
        if latest_measured is None or ma > latest_measured:
            latest_measured = ma
        try:
            per_sec = json.loads(r['per_sec_json'])
            if not isinstance(per_sec, list):
                per_sec = []
        except ValueError:
            per_sec = []
        observed_names.add(r['target_name'])
        by_round[ra][r['direction']][r['target_name']] = {
            'target': r['target_name'],
            'region': r['region'],
            'carrier': r['carrier'],
            'status': r['status'],
            'avg_mbps': r['avg_mbps'],
            'max_mbps': r['max_mbps'],
            'tcp_rtt_ms': r['tcp_rtt_ms'],
            'retrans_pkt': r['retrans_pkt'],
            'per_sec': per_sec,
            'measured_at': ma,
        }

    cfg_names = list(configured_targets) if configured_targets else [t['name'] for t in SPEED_TARGETS]
    all_names_set = set(cfg_names) | observed_names
    ordered_names = sorted(all_names_set, key=lambda n: SPEED_TARGET_ORDER.get(n, 999))

    ordered_rounds = sorted(by_round.keys())[-SPEED_MAX_ROUNDS:]
    rounds_out: list[dict] = []
    for ra in ordered_rounds:
        bucket = by_round[ra]
        ret_list = [bucket['return'][n] for n in ordered_names if n in bucket['return']]
        out_list = [bucket['outbound'][n] for n in ordered_names if n in bucket['outbound']]
        rounds_out.append({
            'round_at': ra,
            'measured_at': round_measured.get(ra, ra),
            'return': ret_list,
            'outbound': out_list,
        })

    return {
        'family': family,
        'updated_at': latest_measured,
        'targets': cfg_names,
        'rounds': rounds_out,
    }
