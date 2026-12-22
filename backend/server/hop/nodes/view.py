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


def save_node_report(c: sqlite3.Connection, node_id: int, kind: str, family: str, data: dict) -> None:
    c.execute(
        'INSERT INTO node_reports VALUES(?,?,?,?,?) '
        'ON CONFLICT(node_id,kind,family) DO UPDATE SET collected_at=excluded.collected_at,payload=excluded.payload',
        (node_id, kind, family, int(time.time()), json.dumps(data, ensure_ascii=False, allow_nan=False)),
    )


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
    for pat, canonical in _PUBLIC_DISTRO_PATTERNS:
        m = pat.search(head)
        if m:
            ver = (m.group(1) or '').strip() if m.lastindex else ''
            return f'{canonical} {ver}'.strip()[:28]
    if head.lower().startswith('linux'):
        return 'Linux'
    return re.sub(r'[^A-Za-z0-9 ._/-]', '', head).strip()[:24]


def public_traffic_quota(quota: dict[str, object] | None, today_bj: datetime.date) -> dict[str, object] | None:
    """Project an evaluated traffic quota into a redacted public summary (never exposes expires_at)."""
    if not quota or not quota['enabled'] or not quota['limit_bytes']:
        return None
    days_left = None
    if quota['next_reset']:
        days_left = max(0, (datetime.date.fromisoformat(quota['next_reset']) - today_bj).days)
    return {
        **{key: quota[key] for key in (
            'limit_bytes', 'used_bytes', 'remaining_bytes', 'usage_pct', 'mode', 'reset_mode',
        )},
        'days_left': days_left,
    }


def resolve_ipv6_egress(row) -> bool | None:
    """Return sanitized public IPv6 egress availability (never exposes any raw IP address)."""
    if row['public_ipv6']:
        return True
    if row['ipv6_configured'] == 0 or row['public_ip_at']:
        return False
    return None


def node_json(row, admin=False, report_summary=None, network_summary=None, traffic_summary=None, block_summary=None, latest_agent_version='', traffic_quota=None, forwarder_info=None, *, cn_enabled=False, cn_probe_interval=60, intl_enabled=False):
    keys = ['id','name','provider','location','specs','price','last_seen','ipv6_configured']
    obj = {k:row[k] for k in keys}
    obj['group_name'] = row['group_name'] or ''
    obj['sort_order'] = row['sort_order'] or 0
    seen = row['last_seen']
    obj['status'] = 'pending' if seen is None else ('online' if row['agent_hash'] and time.time()-seen < ONLINE_SECONDS else 'offline')
    if obj['ipv6_configured'] is not None:
        obj['ipv6_configured'] = bool(obj['ipv6_configured'])
    obj['ipv6_egress'] = resolve_ipv6_egress(row)
    obj.update(telemetry_data(row), metrics_at=row['metrics_at'], management_probe_at=row['management_probe_at'])
    hardware=json.loads(row['hardware_json']) if row['hardware_json'] else None
    geo=json.loads(row['geo_json']) if row['geo_json'] else None
    obj['overview_latency'] = parse_overview_latency(row['overview_latency_json'])
    if not admin:
        obj['hardware']=hardware
        obj['geo']=geo
        obj['os']=public_os_label(row['os'])
        obj['uptime_seconds']=row['uptime_seconds']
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
        av = row['agent_version'] or ''
        obj.update(
            hardware=hardware, geo=geo, published=bool(row['published']),
            connected=bool(row['agent_hash']), enrollment_expires=row['enroll_expires'],
            **{key: row[key] for key in (
                'expires_at', 'group_name', 'hostname', 'os', 'agent_version', 'uptime_seconds', 'last_auto_renew_at',
            )},
            auto_renew=bool(row['auto_renew']), renew_cycle=row['renew_cycle'] or '',
            renew_months=resolve_renew_months(row['renew_cycle'], row['price'] or ''),
            agent_outdated=bool(
                row['agent_hash'] and av and latest_agent_version
                and parse_semver(av) < parse_semver(latest_agent_version)
            ),
            ota_capable=bool(av and parse_semver(av) >= (2, 10, 0)),
            traffic_config=parse_traffic_config(row['traffic_config_json']), traffic_quota=traffic_quota,
            tests_config=parse_tests_config(row['tests_config_json']),
        )
    return obj
