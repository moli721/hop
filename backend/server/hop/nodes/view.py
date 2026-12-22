"""A machine as the pages and the API show it."""
from __future__ import annotations

import datetime
import json
import re
import sqlite3
import time

from hop.monitoring.traffic_ledger import (
    build_ledger_traffic_summaries, parse_tests_config, parse_traffic_config,
)
from hop.nodes.agents import ONLINE_SECONDS, parse_semver
from hop.nodes.fields import geo_summary, hardware_summary, telemetry_data
from hop.nodes.overview import parse_overview_latency
from hop.nodes.renewal import resolve_renew_months


def node_set_key(node_ids) -> tuple[int, ...]:
    """Return an order-independent cache key for a collection of node IDs."""
    return tuple(sorted(int(x) for x in node_ids))


def summarize_reports(rows):
    out={}
    for r in rows:
        nid,kind,fam=r['node_id'],r['kind'],r['family']
        try: data=json.loads(r['payload'])
        except ValueError: continue
        if not isinstance(data,dict): continue
        entry=out.setdefault(nid,{})
        if kind=='bgp':
            entry.setdefault('bgp',{})[fam]={'origins':data.get('origins') or [],'prefix':data.get('prefix'),'rpki':data.get('rpki') or {},'path_count':len(data.get('paths') or []),'collector_count':len(data.get('collectors') or []),'collected_at':r['collected_at']}
        elif kind=='ipquality':
            info=data.get('info') or {}
            scores=data.get('scores') or {}
            entry.setdefault('ipquality',{})[fam]={'asn':info.get('asn'),'country':info.get('country'),'registered_country':info.get('registered_country'),'ip_type':info.get('ip_type'),'source':data.get('source'),'score_count':sum(1 for v in scores.values() if v is not None),'measured_at':data.get('measured_at'),'collected_at':r['collected_at']}
    return out


def build_traffic_summaries(
    c: sqlite3.Connection,
    pub_ids: list[int],
    live_telemetry: dict[int, list[dict]],
    *, pending_traffic: dict[int, dict[str, dict]] | None = None, now_ts: int | None = None,
) -> dict[int, dict[str, int | float | None]]:
    """Aggregate today and permanent all-time traffic totals + Beijing-day peaks from node_traffic_daily."""
    return build_ledger_traffic_summaries(c, pub_ids, live_telemetry, now_ts, pending_traffic=pending_traffic)


_PUBLIC_DISTRO_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r'\bdebian\b[^0-9]*([0-9]+(?:\.[0-9]+)?)?', re.I), 'Debian'),
    (re.compile(r'\bubuntu\b[^0-9]*([0-9]{2}\.[0-9]{2})?', re.I), 'Ubuntu'),
    (re.compile(r'\balpine\b[^0-9]*([0-9]+(?:\.[0-9]+)?)?', re.I), 'Alpine'),
    (re.compile(r'\brocky\b[^0-9]*([0-9]+(?:\.[0-9]+)?)?', re.I), 'Rocky'),
    (re.compile(r'\balmalinux\b[^0-9]*([0-9]+(?:\.[0-9]+)?)?', re.I), 'AlmaLinux'),
    (re.compile(r'\bcentos\b[^0-9]*([0-9]+)?', re.I), 'CentOS'),
    (re.compile(r'\bfedora\b[^0-9]*([0-9]+)?', re.I), 'Fedora'),
    (re.compile(r'\barch\b', re.I), 'Arch Linux'),
    (re.compile(r'\bopensuse\b[^0-9]*([0-9]+(?:\.[0-9]+)?)?', re.I), 'openSUSE'),
    (re.compile(r'\boracle\b[^0-9]*([0-9]+(?:\.[0-9]+)?)?', re.I), 'Oracle Linux'),
    (re.compile(r'\bamazon\b[^0-9]*([0-9]+)?', re.I), 'Amazon Linux'),
    (re.compile(r'\bfreebsd\b[^0-9]*([0-9]+(?:\.[0-9]+)?)?', re.I), 'FreeBSD'),
)


def public_os_label(raw_os: str | None) -> str:
    """Return a clean, kernel-redacted OS distribution label safe for public views (e.g. 'Debian 13')."""
    if not isinstance(raw_os, str) or not raw_os.strip():
        return ''
    head = raw_os.split('(', 1)[0].strip()
    if not head:
        return ''
    for pat, canonical in _PUBLIC_DISTRO_PATTERNS:
        m = pat.search(head)
        if m:
            ver = (m.group(1) or '').strip() if m.lastindex else ''
            return f'{canonical} {ver}'.strip()[:28]
    if head.lower().startswith('linux'):
        return 'Linux'
    cleaned = re.sub(r'[^A-Za-z0-9 ._/-]', '', head).strip()
    return cleaned[:24] if cleaned else ''


def public_traffic_quota(quota: dict[str, object] | None, today_bj: datetime.date) -> dict[str, object] | None:
    """Project an evaluated traffic quota into a redacted public summary (never exposes expires_at)."""
    if not isinstance(quota, dict) or not quota.get('enabled'):
        return None
    lim = int(quota.get('limit_bytes') or 0)
    if lim <= 0:
        return None
    days_left: int | None = None
    next_reset = quota.get('next_reset')
    if isinstance(next_reset, str) and len(next_reset) == 10:
        try:
            days_left = max(0, (datetime.date.fromisoformat(next_reset) - today_bj).days)
        except ValueError:
            days_left = None
    return {
        'limit_bytes': lim,
        'used_bytes': int(quota.get('used_bytes') or 0),
        'remaining_bytes': int(quota.get('remaining_bytes') or 0),
        'usage_pct': float(quota.get('usage_pct') or 0.0),
        'mode': str(quota.get('mode') or 'sum'),
        'reset_mode': str(quota.get('reset_mode') or 'auto'),
        'days_left': days_left,
    }


def resolve_ipv6_egress(row) -> bool | None:
    """Return sanitized public IPv6 egress availability (never exposes any raw IP address)."""
    keys = row.keys()
    pub_v6 = row['public_ipv6'] if 'public_ipv6' in keys else None
    if isinstance(pub_v6, str) and pub_v6.strip():
        return True
    v6_cfg = row['ipv6_configured'] if 'ipv6_configured' in keys else None
    if v6_cfg is not None and int(v6_cfg) == 0:
        return False
    pub_at = row['public_ip_at'] if 'public_ip_at' in keys else None
    if pub_at is not None and int(pub_at) > 0:
        return False
    return None


def node_json(row, admin=False, report_summary=None, network_summary=None, traffic_summary=None, block_summary=None, latest_agent_version='', traffic_quota=None, forwarder_info=None, *, cn_enabled=False, cn_probe_interval=60, intl_enabled=False):
    keys = ['id','name','provider','location','specs','price','last_seen','ipv6_configured']
    obj = {k:row[k] for k in keys}
    row_keys = row.keys()
    obj['group_name'] = (row['group_name'] or '') if 'group_name' in row_keys else ''
    obj['sort_order'] = int(row['sort_order'] or 0) if 'sort_order' in row_keys else 0
    seen = row['last_seen']
    obj['status'] = 'pending' if seen is None else ('online' if row['agent_hash'] and time.time()-seen < ONLINE_SECONDS else 'offline')
    if obj['ipv6_configured'] is not None:
        obj['ipv6_configured'] = bool(obj['ipv6_configured'])
    obj['ipv6_egress'] = resolve_ipv6_egress(row)
    obj.update(telemetry_data(row), metrics_at=row['metrics_at'], management_probe_at=row['management_probe_at'])
    hardware=json.loads(row['hardware_json']) if row['hardware_json'] else None
    geo=json.loads(row['geo_json']) if row['geo_json'] else None
    try:
        ov_lat_raw = row['overview_latency_json']
    except (IndexError, KeyError):
        ov_lat_raw = None
    obj['overview_latency'] = parse_overview_latency(ov_lat_raw)
    ts_cfg = parse_tests_config(row['tests_config_json'] if 'tests_config_json' in row_keys else None)
    if not admin:
        obj['hardware']=hardware
        obj['geo']=geo
        obj['os']=public_os_label(row['os']) if 'os' in row_keys else ''
        obj['uptime_seconds']=int(row['uptime_seconds']) if ('uptime_seconds' in row_keys and row['uptime_seconds'] is not None) else None
        if not obj['specs'] and hardware: obj['specs']=hardware_summary(hardware)
        if not obj['location'] and geo: obj['location']=geo_summary(geo)
        if report_summary: obj['reports_summary']=report_summary
        if network_summary: obj['network_summary']=network_summary
        if traffic_quota: obj['traffic_quota']=traffic_quota
        obj['cn_enabled']=bool(cn_enabled)
        if cn_enabled and cn_probe_interval < 60: obj['cn_probe_interval']=int(cn_probe_interval)
        obj['intl_enabled']=bool(intl_enabled)
    if traffic_summary: obj['traffic_summary']=traffic_summary
    if block_summary: obj['block_summary']=block_summary
    if admin:
        if forwarder_info is not None:
            obj['forwarder'] = forwarder_info
            obj.update(public_ipv4=row['public_ipv4'], public_ipv6=row['public_ipv6'])
        rc = (row['renew_cycle'] or '') if 'renew_cycle' in row_keys else ''
        ar = bool(row['auto_renew']) if 'auto_renew' in row_keys else False
        lar = row['last_auto_renew_at'] if 'last_auto_renew_at' in row_keys else None
        tr_cfg = parse_traffic_config(row['traffic_config_json'] if 'traffic_config_json' in row_keys else None)
        av = row['agent_version'] or ''
        outdated = bool(
            row['agent_hash']
            and av
            and latest_agent_version
            and parse_semver(av) < parse_semver(latest_agent_version)
        )
        obj.update(
            expires_at=row['expires_at'] if 'expires_at' in row_keys else '',
            hardware=hardware, geo=geo, group_name=row['group_name'], published=bool(row['published']),
            connected=bool(row['agent_hash']), enrollment_expires=row['enroll_expires'], hostname=row['hostname'],
            os=row['os'], agent_version=row['agent_version'], uptime_seconds=row['uptime_seconds'],
            auto_renew=ar, renew_cycle=rc, renew_months=resolve_renew_months(rc, row['price'] or ''),
            last_auto_renew_at=lar, agent_outdated=outdated,
            ota_capable=bool(av and parse_semver(av) >= (2, 10, 0)),
            traffic_config=tr_cfg, traffic_quota=traffic_quota, tests_config=ts_cfg,
        )
    return obj
