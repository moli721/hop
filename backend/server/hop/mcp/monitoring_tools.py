"""Tools that answer questions about the machines."""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
import time
from collections import defaultdict
from typing import Any, Iterable, Iterator

from hop.catalogs.speed import build_node_speedtests, load_speed_config
from hop.checks.benchmark import query_node_benchmarks
from hop.checks.block import query_block_summaries
from hop.checks.tasks import serialize_scheduled_task
from hop.forwarding.nodes import forwarder_admin_data
from hop.mcp.arguments import ToolError
from hop.monitoring.alerts import query_alert_logs
from hop.monitoring.observations import (
    build_compare_latency, build_node_latency_detail, build_node_route_changes, build_node_routes,
)
from hop.monitoring.traffic_ledger import (
    BEIJING_TZ, CN_PROVINCE_SET, evaluate_quotas_batch, format_bytes_human, query_daily_traffic_ledger,
)
from hop.nodes.agents import ONLINE_SECONDS
from hop.nodes.fields import telemetry_data
from hop.nodes.sorting import parse_price_monthly_cny
from hop.nodes.view import build_traffic_summaries, node_json, summarize_reports

TRAFFIC_TOTALS = ('today_rx_bytes', 'today_tx_bytes', 'total_rx_bytes', 'total_tx_bytes')
SEARCHED_FIELDS = ('name', 'provider', 'location', 'group_name', 'hostname', 'public_ipv4', 'public_ipv6')
PREMIUM_ROUTES = ('AS9929', 'CMIN2', 'CN2 GIA', 'CTGNet', 'CUG')
# How much each part of a machine's score counts for what it is wanted for.
SCORE_WEIGHTS = {
    'cn_relay': {'latency': 0.50, 'speed': 0.20, 'unlock': 0.15, 'cost': 0.15, 'route': 0.7},
    'streaming_ai': {'unlock': 0.50, 'latency': 0.25, 'speed': 0.15, 'cost': 0.10, 'route': 0.3},
    'transit_entry': {'latency': 0.50, 'speed': 0.25, 'cost': 0.15, 'route': 0.6, 'forwarder': 1.0},
    'cost_effective': {'cost': 0.45, 'latency': 0.30, 'speed': 0.15, 'unlock': 0.10, 'route': 0.3},
}


class MonitoringTools:
    def _tool_cluster_overview(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:
        group = args.get('group', '').strip().lower()
        keyword = args.get('keyword', '').strip().lower()
        status = args.get('status', 'all')
        include_forwarder = args.get('include_forwarder', True)
        forwarder_enabled = self.server.forwarder_bridge.enabled
        snapshot, forwarder_of, machines = {}, {}, {}
        with self.server.connection() as c:
            rows, sort_cfg, traffic, quotas, _ = self.server._node_snapshot(c, admin=True, ordered=True)
            nids = [row['id'] for row in rows]
            blocks = query_block_summaries(c, nids, public=False)
            reports = summarize_reports(c.execute('SELECT node_id, kind, family, collected_at, payload FROM node_reports'))
            networks = self.server.get_network_summaries(c, nids)
            if include_forwarder and forwarder_enabled:
                snapshot, forwarder_of, _, machines = self._forwarder_inventory_maps(c)

        kpi = {
            'total_nodes': len(rows),
            'online_nodes': 0, 'offline_nodes': 0, 'pending_nodes': 0, 'published_nodes': 0,
            'quota_exhausted_nodes': 0, 'quota_warning_nodes': 0,
            **dict.fromkeys(TRAFFIC_TOTALS, 0),
            'estimated_monthly_cost_cny': 0.0,
        }
        nodes = []
        for row in rows:
            nid = row['id']
            item = node_json(
                row, admin=True, traffic_summary=traffic.get(nid), block_summary=blocks.get(nid),
                latest_agent_version=self.server.latest_agent_version, traffic_quota=quotas.get(nid),
                forwarder_info=_forwarder_link(forwarder_of.get(nid), machines)
                if include_forwarder and forwarder_enabled else None,
            )
            if nid in reports:
                item['reports_summary'] = reports[nid]
            if nid in networks:
                item['network_summary'] = networks[nid]

            kpi[f"{item['status']}_nodes"] += 1
            kpi['published_nodes'] += item['published']
            quota = quotas.get(nid) or {}
            if quota.get('exhausted'):
                kpi['quota_exhausted_nodes'] += 1
            elif quota.get('warn_reached'):
                kpi['quota_warning_nodes'] += 1
            for name in TRAFFIC_TOTALS:
                kpi[name] += (traffic.get(nid) or {}).get(name) or 0
            cost = parse_price_monthly_cny(row['price'] or '')
            kpi['estimated_monthly_cost_cny'] = round(kpi['estimated_monthly_cost_cny'] + (cost or 0), 2)

            if (
                (item['published'] or not args.get('published_only'))
                and status in ('all', item['status'])
                and (not group or (item['group_name'] or '').strip().lower() == group)
                and keyword in ' '.join(str(item.get(field) or '') for field in SEARCHED_FIELDS).lower()
            ):
                nodes.append(item)

        out = {
            'ok': True,
            'generated_at': int(time.time()),
            'latest_agent_version': self.server.latest_agent_version,
            'node_sort': sort_cfg,
            'kpi': kpi,
            'matched_count': len(nodes),
            'nodes': nodes,
        }
        if include_forwarder:
            linked = set(forwarder_of.values())
            out['forwarder'] = {
                'enabled': forwarder_enabled,
                'online': bool(snapshot.get('online')),
                'linked_count': len(forwarder_of),
                'unlinked_forwarder_nodes': [machine for fid, machine in machines.items() if fid not in linked],
            }
        return out

    def _tool_node_detail(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:
        hours = args.get('history_hours', 6)
        now = int(time.time())
        with self.server.connection() as c:
            row = self._need_node(c, args.get('node_id'), args.get('name'))
            nid = row['id']
            with self.server.live_lock:
                live = {nid: list(self.server.live_telemetry.get(nid, ()))}
                unsaved = (self.server.node_runtime.get(nid) or {}).get('pending_daily') or {}
                pending = {nid: {day: dict(totals) for day, totals in unsaved.items()}} if unsaved else {}
            _, forwarder_of, _, machines = self._forwarder_inventory_maps(c)
            node = node_json(
                row, admin=True,
                traffic_summary=build_traffic_summaries(c, [nid], live, pending_traffic=pending, now_ts=now).get(nid),
                block_summary=query_block_summaries(c, [nid], public=False).get(nid),
                latest_agent_version=self.server.latest_agent_version,
                traffic_quota=evaluate_quotas_batch(c, [row], now_ts=now, pending_traffic=pending).get(nid),
                forwarder_info=_forwarder_link(forwarder_of.get(nid), machines)
                if self.server.forwarder_bridge.enabled else None,
            )
            node['network_summary'] = self.server.get_network_summaries(c, [nid]).get(nid)
            reports: dict[str, dict[str, Any]] = {}
            for report, data in _reports(c, nid):
                reports.setdefault(report['kind'], {})[report['family']] = {
                    'collected_at': report['collected_at'], 'data': data,
                }
            benchmarks = query_node_benchmarks(c, nid, days=30)
            custom_targets = [
                dict(target, enabled=bool(target['enabled']))
                for target in c.execute(
                    'SELECT t.id, t.name, t.host, t.port, t.protocol, t.interval_sec, t.enabled '
                    'FROM observation_targets t JOIN target_nodes tn ON tn.target_id=t.id '
                    "WHERE tn.node_id=? AND t.category='custom' ORDER BY t.sort_order, t.id",
                    (nid,),
                )
            ]
            history = c.execute(
                'SELECT bucket, metrics_at, metrics_json, management_probe_json '
                'FROM telemetry_history WHERE node_id=? AND bucket>=? ORDER BY bucket DESC LIMIT 72',
                (nid, now - hours * 3600),
            ).fetchall()
        samples = [{'at': past['metrics_at'] or past['bucket'], **telemetry_data(past)} for past in reversed(history)]
        return {
            'ok': True,
            'node': node,
            'reports': reports,
            'benchmarks': benchmarks,
            'custom_targets': custom_targets,
            'telemetry_history': {'hours': hours, 'sample_count': len(samples), 'samples': samples},
        }

    def _tool_latency_query(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:
        mode = args.get('mode', 'single')
        range_name = args.get('range', '24h')
        family = args.get('family', 'ipv4')
        region = args.get('region', '').strip()
        carrier = args.get('carrier')
        include_points = args.get('include_points', False)
        nids = list(dict.fromkeys(args.get('node_ids', ())))
        if mode == 'compare':
            region = region or '上海'
            if region not in CN_PROVINCE_SET:
                raise ToolError(f'不支持的国内观测省份：{region}', code='invalid_params')
            if not nids:
                raise ToolError('compare 模式需提供 node_ids（1–8 台机器 ID）', code='invalid_params')

        with self.server.connection() as c:
            if mode == 'matrix':
                matrix = self.server.get_network_matrix(
                    c, nids or [row['id'] for row in c.execute('SELECT id FROM nodes ORDER BY id')])
                if region:
                    matrix = {**matrix, 'origin_to_node': _only_key(matrix['origin_to_node'], region)}
                return {'ok': True, 'mode': mode, **matrix}
            if mode == 'compare':
                detail = build_compare_latency(c, nids, region, range_name, family)
                hidden = () if include_points else ('points',)
                detail['nodes'] = {
                    nid: [_without(target, *hidden) for target in targets if carrier in (None, target['carrier'])]
                    for nid, targets in detail['nodes'].items()
                }
                return {'ok': True, 'mode': mode, **detail}
            row = self._need_node(c, args.get('node_id'), args.get('name'))
            detail = build_node_latency_detail(c, row['id'], range_name, family, scope=args.get('scope', 'cn'),
                                               compact=True, include_points=include_points)

        detail['cn_targets'] = [target for target in detail['cn_targets'] if _matches(target, region, carrier)]
        if region:
            detail['province_map'] = _only_key(detail['province_map'], region)
        if carrier:
            detail['province_map'] = {
                province: {name: stats for name, stats in carriers.items() if name in ('综合', carrier)}
                for province, carriers in detail['province_map'].items()
            }
        if not include_points:
            for targets in (detail['cn_targets'], detail.get('custom_targets', ()), *detail['intl_groups'].values()):
                for target in targets:
                    target.pop('points')
                    target.pop('recent', None)
        return {'ok': True, 'mode': mode, 'node_id': row['id'], 'node_name': row['name'], **detail}

    def _tool_speed_route_query(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:
        family = args.get('family', 'all')
        families = ('ipv4', 'ipv6') if family == 'all' else (family,)
        direction = args.get('direction', 'all')
        directions = ('return', 'outbound') if direction == 'all' else (direction,)
        region, carrier = args.get('region', '').strip(), args.get('carrier', '').strip()
        changes_limit = args.get('changes_limit', 20)

        with self.server.connection() as c:
            row = self._need_node(c, args.get('node_id'), args.get('name'))
            nid = row['id']
            out: dict[str, Any] = {'ok': True, 'node_id': nid, 'node_name': row['name']}
            if args.get('include_speed', True):
                targets = load_speed_config(c)['targets']
                out['speedtests'] = {}
                for fam in families:
                    tests = build_node_speedtests(c, nid, fam, configured_targets=targets)
                    latest = tests['rounds'][-1] if tests['rounds'] else {}
                    out['speedtests'][fam] = {
                        'updated_at': tests['updated_at'],
                        'round_count': len(tests['rounds']),
                        'latest_round_at': latest.get('round_at'),
                        **{way: [_without(test, 'per_sec') for test in latest.get(way, ())
                                 if way in directions and _matches(test, region, carrier)]
                           for way in ('return', 'outbound')},
                    }
            if args.get('include_routes', True):
                out['routes'] = [
                    {**_without(found, 'hops'), 'hop_count': len(found['hops'] or ()),
                     **({'hops': found['hops'] or []} if args.get('include_hops') else {})}
                    for found in build_node_routes(c, nid)
                    if found['family'] in families and found['direction'] in directions
                    and _matches(found, region, carrier)
                ]
                changes = build_node_route_changes(c, nid, limit=changes_limit) if changes_limit else []
                out['route_changes'] = [change for change in changes if _matches(change, region, carrier)]
        return out

    def _tool_ip_health_query(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:
        family = args.get('family', 'all')
        families = ('ipv4', 'ipv6') if family == 'all' else (family,)
        with self.server.connection() as c:
            if args.get('node_id') is not None or args.get('name', '').strip():
                return self._ip_health_of_node(c, self._need_node(c, args.get('node_id'), args.get('name')), families)
            nodes = c.execute('SELECT id, name, location, group_name FROM nodes ORDER BY id').fetchall()
            blocks = query_block_summaries(c, [node['id'] for node in nodes], public=False)
            reports: dict[tuple[int, str], dict[str, Any]] = defaultdict(dict)
            for report, data in _reports(c):
                if report['family'] in families:
                    reports[report['node_id'], report['kind']][report['family']] = data

        items = []
        abnormal = 0
        for node in nodes:
            nid = node['id']
            block_of = _by_family(blocks.get(nid))
            issues = [f'{fam.upper()} 封锁异常: {problem}' for fam in families if (problem := _blocked(block_of.get(fam)))]
            ipquality = {}
            for fam, report in reports[nid, 'ipquality'].items():
                risk = max(_risk_scores(report), default=0)
                if risk >= 75:
                    issues.append(f'{fam.upper()} 风险分偏高({risk:.0f})')
                info, unlocked = report.get('info') or {}, _unlocked_services(report)
                ipquality[fam] = {
                    'ip_type': info.get('ip_type'),
                    'asn': info.get('asn'),
                    'scores': report.get('scores') or {},
                    'unlocked_services': unlocked,
                    'unlocked_count': len(unlocked),
                    'total_media_checked': len(report.get('media') or ()),
                }
            bgp = {}
            for fam, report in reports[nid, 'bgp'].items():
                rpki = report.get('rpki') or {}
                if str(rpki.get('state') or rpki.get('status')).lower() == 'invalid':
                    issues.append(f'{fam.upper()} RPKI Invalid')
                bgp[fam] = {'prefix': report.get('prefix'), 'origins': report.get('origins') or [], 'rpki': rpki}
            abnormal += bool(issues)
            if issues or not args.get('only_abnormal'):
                items.append({
                    'node_id': nid,
                    'name': node['name'],
                    'location': node['location'] or '',
                    'group_name': node['group_name'] or '',
                    'issues': issues,
                    'block_summary': block_of,
                    'ipquality': ipquality,
                    'bgp': bgp,
                })
        return {
            'ok': True, 'mode': 'cluster', 'total_checked': len(nodes), 'abnormal_nodes': abnormal, 'items': items,
        }

    def _ip_health_of_node(self, c: sqlite3.Connection, node: sqlite3.Row, families: tuple[str, ...]) -> dict[str, Any]:
        found: dict[str, dict[str, Any]] = {'ipquality': {}, 'bgp': {}}
        for report, data in _reports(c, node['id']):
            if report['kind'] in found and report['family'] in families:
                found[report['kind']][report['family']] = {'collected_at': report['collected_at'], **data}
        blocks = {}
        for check in c.execute('SELECT * FROM block_checks WHERE node_id=? ORDER BY family', (node['id'],)):
            if f"ipv{check['family']}" in families:
                blocks[f"ipv{check['family']}"] = {
                    **{key: check[key] for key in ('kind', 'label', 'note', 'checked_at')},
                    'targets': json.loads(check['targets_json']),
                }
        return {
            'ok': True,
            'mode': 'single',
            'node_id': node['id'],
            'node_name': node['name'],
            'public_ipv4': node['public_ipv4'],
            'public_ipv6': node['public_ipv6'],
            'block_checks': blocks,
            **found,
        }

    def _tool_traffic_quota_report(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:
        only = args.get('node_id')
        now = int(time.time())
        today = dt.datetime.fromtimestamp(now, tz=BEIJING_TZ).date()
        with self.server.connection() as c:
            if only is not None:
                self._need_node(c, only)
            ledger = query_daily_traffic_ledger(c, days=args.get('days', 30), node_id=only, now_ts=now)
            rows = c.execute('SELECT * FROM nodes WHERE ? IS NULL OR id=? ORDER BY id', (only, only)).fetchall()
            quotas = evaluate_quotas_batch(c, rows, now_ts=now)

        usage, billing = [], []
        monthly_total = 0.0
        for row in rows:
            quota = quotas.get(row['id'])
            if quota:
                usage.append({
                    'node_id': row['id'],
                    'name': row['name'],
                    'used_bytes': quota['used_bytes'],
                    'limit_bytes': quota['limit_bytes'],
                    'remaining_bytes': quota['remaining_bytes'],
                    'used_human': format_bytes_human(quota['used_bytes']),
                    'limit_human': format_bytes_human(quota['limit_bytes']),
                    'usage_pct': float(quota['usage_pct']),
                    'mode': quota['mode'],
                    'next_reset': quota['next_reset'],
                    'warn_reached': bool(quota['warn_reached']),
                    'exhausted': bool(quota['exhausted']),
                })
            expires = (row['expires_at'] or '').strip()
            try:
                days_left = (dt.date.fromisoformat(expires) - today).days
            except ValueError:  # empty or permanent
                days_left = None
            monthly = parse_price_monthly_cny(row['price'] or '')
            monthly_total = round(monthly_total + (monthly or 0), 2)
            billing.append({
                'node_id': row['id'],
                'name': row['name'],
                'provider': row['provider'] or '',
                'price': row['price'] or '',
                'monthly_cny': monthly,
                'expires_at': expires,
                'days_left': days_left,
                'auto_renew': bool(row['auto_renew']),
                'renew_cycle': row['renew_cycle'] or '',
            })
        within = args.get('expiring_within_days', 30)
        expiring = [bill for bill in billing if bill['days_left'] is not None and bill['days_left'] <= within]
        return {
            'ok': True,
            'today': ledger['today'],
            'days': ledger['days'],
            **{f'cluster_{name}': ledger[name] for name in TRAFFIC_TOTALS},
            'estimated_monthly_cost_cny': monthly_total,
            'quota_ranking': sorted(usage, key=lambda quota: quota['usage_pct'], reverse=True),
            'expiring_soon': sorted(expiring, key=lambda bill: bill['days_left']),
            'billing': billing,
            'daily_totals': ledger['daily_totals'][:60],
            'node_daily': ledger['node_daily'] if only is not None else {},
        }

    def _tool_recommend_nodes(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:
        scenario = args.get('scenario', 'cn_relay')
        province = args.get('target_province', '').strip()
        carrier = args.get('carrier', '')
        family = args.get('family', 'ipv4')
        if province and province not in CN_PROVINCE_SET:
            raise ToolError(f'不支持的目标省份：{province}', code='invalid_params')

        now = int(time.time())
        with self.server.connection() as c:
            rows = c.execute('SELECT * FROM nodes ORDER BY id').fetchall()
            quotas = evaluate_quotas_batch(c, rows, now_ts=now)
            blocks = query_block_summaries(c, [row['id'] for row in rows], public=False)
            _, forwarder_of, _, machines = self._forwarder_inventory_maps(c)
            ip_reports = {
                report['node_id']: data for report, data in _reports(c)
                if report['kind'] == 'ipquality' and report['family'] == family
            }
            premium_routes: dict[int, set[str]] = defaultdict(set)
            for trace in c.execute(
                'SELECT r.node_id, r.route_label, t.region, t.carrier '
                'FROM route_traces r JOIN observation_targets t ON t.id=r.target_id WHERE r.family=?', (family,),
            ):
                if _matches(trace, province, carrier):
                    premium_routes[trace['node_id']].update(tag for tag in PREMIUM_ROUTES if tag in trace['route_label'])
            peak_speeds = dict(c.execute(
                'SELECT node_id, MAX(max_mbps) FROM speed_samples '
                "WHERE family=? AND status='ok' AND measured_at>=? GROUP BY node_id", (family, now - 7 * 86400),
            ).fetchall())
            latencies = {
                row['id']: build_node_latency_detail(c, row['id'], '24h', family, scope='cn', compact=True,
                                                     include_points=False)['province_map']
                for row in rows
            }

        candidates, disqualified = [], []
        for row in rows:
            nid = row['id']
            fid = forwarder_of.get(nid)
            machine = machines.get(fid) or {}
            forwarder_ready = machine.get('online') is True or machine.get('status') in ('online', 'ready', 'ok')
            quota = quotas.get(nid)
            ip_report = ip_reports.get(nid, {})
            unlocked = _unlocked_services(ip_report)
            unfit = _why_unfit(args, row, now, family, machine, forwarder_ready, _by_family(blocks.get(nid)).get(family),
                               quota, unlocked)
            if unfit:
                disqualified.append({'node_id': nid, 'name': row['name'], 'reason': unfit})
                continue

            median, peak, loss = _latency_to(latencies[nid], province, carrier)
            premium = sorted(premium_routes[nid])
            speed = peak_speeds.get(nid) or 0.0
            cost = parse_price_monthly_cny(row['price'] or '')
            scores, reasons = _score_parts(median, peak, loss, premium, speed, unlocked, _risk_scores(ip_report), cost)
            scores['forwarder'] = 12.0 if forwarder_ready else 0.0
            if forwarder_ready:
                reasons.append(f'转发服务已就绪（forwarder_node_id={fid}）')
            total = 0.0
            for part, weight in SCORE_WEIGHTS[scenario].items():
                total += scores[part] * weight
            if ((telemetry_data(row)['metrics'] or {}).get('cpu_percent') or 0) > 85:
                total -= 12.0
            candidates.append({
                'node_id': nid,
                'forwarder_node_id': fid,
                'name': row['name'],
                'location': row['location'] or '',
                'group_name': row['group_name'] or '',
                'score': round(_between(1.0, total, 100.0), 1),
                'metrics': {
                    'median_rtt_ms': median,
                    'peak_rtt_ms': peak,
                    'loss_pct': loss,
                    'peak_speed_mbps': round(speed, 1) if speed > 0 else None,
                    'premium_routes': premium,
                    'unlocked_services': unlocked,
                    'monthly_cny': cost,
                    'remaining_bytes': quota['remaining_bytes'] if quota else None,
                },
                'reasons': reasons,
            })
        candidates.sort(key=lambda node: (-node['score'], node['node_id']))
        return {
            'ok': True,
            'scenario': scenario,
            'target_province': province or '全国综合',
            'carrier': carrier or '三网综合',
            'family': family,
            'recommended': candidates[:args.get('top_k', 5)],
            'total_qualified': len(candidates),
            'disqualified': disqualified[:20],
        }

    def _tool_audit_alerts_query(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:
        action = args.get('action_filter', '').strip()
        nid = args.get('node_id')
        limit = args.get('limit', 50)
        out: dict[str, Any] = {'ok': True}
        with self.server.connection() as c:
            if args.get('include_audit', True):
                out['audit_events'] = [dict(event) for event in c.execute(
                    'SELECT id, at, action, node_id, target_name, detail FROM audit_events '
                    'WHERE (action=? OR action LIKE ?) AND (? IS NULL OR node_id=?) ORDER BY id DESC LIMIT ?',
                    (action, f'{action}%', nid, nid, limit),
                )]
            if args.get('include_alerts', True):
                out['alert_logs'] = [log for log in query_alert_logs(c, limit=limit) if nid in (None, log['node_id'])]
            if args.get('include_scheduled_tasks', True):
                order = "(s.status='pending') DESC, s.run_at, s.id DESC" if nid is None else 's.id DESC'
                tasks = c.execute(
                    'SELECT s.*, n.name AS node_name, n.location AS node_location, n.group_name AS node_group, '
                    'n.geo_json, n.last_seen, n.agent_hash '
                    'FROM scheduled_tasks s LEFT JOIN nodes n ON n.id=s.node_id '
                    f'WHERE ? IS NULL OR s.node_id=? ORDER BY {order} LIMIT ?',
                    (nid, nid, limit),
                )
                now = int(time.time())
                out['scheduled_tasks'] = [serialize_scheduled_task(task, now) for task in tasks]

        bridge = self.server.forwarder_bridge
        if args.get('include_forwarder_audit') and bridge.enabled:
            out['forwarder_audit'] = [forwarder_admin_data(entry) for entry in bridge.list_audit(limit=limit)[:limit]]
        if args.get('include_traffic_audit') and bridge.enabled:
            with self._forwarder_session() as engine:
                connections = engine.read('/api/traffic-audit?page=1', dict)
            if connections is not None:
                out['traffic_audit'] = {**connections, 'items': (connections.get('items') or [])[:limit]}
        return out


def _without(entry: dict[str, Any], *keys: str) -> dict[str, Any]:
    return {key: value for key, value in entry.items() if key not in keys}


def _only_key(entries: dict[str, Any], key: str) -> dict[str, Any]:
    return {key: entries[key]} if key in entries else {}


def _matches(entry: Any, region: str, carrier: str | None) -> bool:
    return region in ('', entry['region']) and (not carrier or entry['carrier'] == carrier)


def _forwarder_link(fid: int | None, machines: dict[int, dict[str, Any]]) -> dict[str, Any]:
    if fid is None:
        return {'linked': False}
    return {**machines.get(fid, {}), 'linked': True, 'forwarder_node_id': fid}


def _reports(c: sqlite3.Connection, nid: int | None = None) -> Iterator[tuple[sqlite3.Row, dict[str, Any]]]:
    """The latest check reports, of one machine or of all, with their content."""
    for report in c.execute(
        'SELECT * FROM node_reports WHERE ? IS NULL OR node_id=? ORDER BY node_id, kind, family', (nid, nid),
    ):
        try:
            yield report, json.loads(report['payload'])
        except ValueError:
            continue


def _by_family(blocks: list[dict[str, Any]] | None) -> dict[str, dict[str, Any]]:
    return {f"ipv{block['family']}": block for block in blocks or ()}


def _blocked(block: dict[str, Any] | None) -> str | None:
    """What a blocking check found wrong, if anything."""
    if block and block['kind'] not in ('normal', 'idle'):
        return block['label'] or block['kind']
    return None


def _risk_scores(ip_report: dict[str, Any]) -> list[float]:
    return [float(score) for score in (ip_report.get('scores') or {}).values() if isinstance(score, (int, float))]


def _unlocked_services(ip_report: dict[str, Any]) -> list[str]:
    return [
        str(service.get('name')) for service in ip_report.get('media') or ()
        if isinstance(service, dict) and service.get('status') in ('yes', 'native', 'unlocked', 'ok')
    ]


def _between(least: float, value: float, most: float) -> float:
    return max(least, min(most, value))


def _mean(entries: Iterable[dict[str, Any]], key: str) -> float | None:
    values = [entry[key] for entry in entries if entry.get(key) is not None]
    return sum(values) / len(values) if values else None


def _latency_to(provinces: dict[str, Any], province: str, carrier: str) -> tuple[float | None, float | None, float]:
    """Median and evening median in ms and loss in percent, averaged over the provinces that count."""
    chosen = [provinces[province]] if province in provinces else provinces.values()
    overall = [carriers[carrier or '综合'] for carriers in chosen if (carrier or '综合') in carriers]
    each = overall if carrier else [stats for carriers in chosen for name, stats in carriers.items() if name != '综合']
    median, peak, loss = _mean(overall, 'median_ms'), _mean(overall, 'peak_median_ms'), _mean(each, 'fail_rate')
    median = None if median is None else round(median, 2)
    return median, median if peak is None else round(peak, 2), round((loss or 0.0) * 100.0, 2)


def _why_unfit(
    args: dict[str, Any], row: sqlite3.Row, now: int, family: str, machine: dict[str, Any], forwarder_ready: bool,
    block: dict[str, Any] | None, quota: dict[str, Any] | None, unlocked: list[str],
) -> str | None:
    """Why a machine cannot be recommended at all."""
    online = row['agent_hash'] and row['last_seen'] and now - row['last_seen'] < ONLINE_SECONDS
    if not online and not forwarder_ready:
        return '机器当前离线'
    if args.get('require_forwarder_ready') and not forwarder_ready:
        return '未绑定在线的转发服务节点'
    if family == 'ipv6' and not row['public_ipv6'] and not machine.get('ipv6_capable'):
        return '无可用 IPv6 地址'
    if problem := _blocked(block):
        return f'{family.upper()} 处于封锁异常（{problem}）'
    if quota and quota['exhausted']:
        return '流量配额已耗尽'
    if quota and quota['remaining_bytes'] < int(args.get('min_remaining_gb', 0) * 1024**3):
        return '剩余流量不足'
    wanted = [name.strip().lower() for name in args.get('require_unlock', ())]
    missing = [name for name in wanted if name and not any(name in service.lower() for service in unlocked)]
    if missing:
        return f'未满足指定服务解锁要求：{", ".join(missing)}'
    return None


def _score_parts(
    median: float | None, peak: float | None, loss: float, premium: list[str], speed: float,
    unlocked: list[str], risks: list[float], cost: float | None,
) -> tuple[dict[str, float], list[str]]:
    """Rate each side of a machine from 0 to 100, and say what is worth mentioning."""
    scores = {'latency': 55.0, 'route': 0.0, 'speed': 50.0, 'cost': 55.0}
    reasons = []
    if median is not None:
        scores['latency'] = _between(5.0, 105.0 - peak * 0.35 - loss * 2.5, 100.0)
        if 0 < median and peak <= median * 1.15:
            scores['latency'] = min(100.0, scores['latency'] + 6.0)
            reasons.append(f'晚高峰稳定（平峰 {median:.1f}ms / 晚高峰 {peak:.1f}ms）')
        else:
            reasons.append(f'延迟中位数 {median:.1f}ms（丢包率 {loss:.1f}%）')
    if premium:
        scores['route'] = 15.0
        reasons.append(f'精品回程线路（{"/".join(premium)}）')
    if speed > 0:
        scores['speed'] = min(100.0, 40.0 + speed * 0.12)
    if speed >= 200:
        reasons.append(f'单线程峰值测速 {speed:.0f} Mbps')
    risk = sum(risks) / len(risks) if risks else 35.0
    scores['unlock'] = min(100.0, 35.0 + len(unlocked) * 10.0 + max(0.0, (60.0 - risk) * 0.35))
    if unlocked:
        reasons.append(f'已解锁 {len(unlocked)} 项流媒体/AI（{", ".join(unlocked[:4])}）')
    if cost is not None:
        scores['cost'] = _between(15.0, 100.0 - cost * 0.6, 100.0)
        reasons.append(f'折算月成本约 ¥{cost:.1f}/月')
    return scores, reasons
