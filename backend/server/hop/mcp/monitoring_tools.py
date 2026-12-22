"""Tools that answer questions about the machines."""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
import time
from typing import Any

from hop.catalogs.speed import build_node_speedtests, load_speed_config
from hop.checks.benchmark import query_node_benchmarks
from hop.checks.block import query_block_summaries
from hop.checks.tasks import serialize_scheduled_task
from hop.forwarding.nodes import forwarder_admin_data
from hop.mcp.access import index_block_list
from hop.mcp.arguments import ToolError
from hop.monitoring.alerts import query_alert_logs
from hop.monitoring.observations import (
    CN_CARRIERS, RANGE_WINDOWS, build_compare_latency, build_node_latency_detail,
    build_node_route_changes, build_node_routes,
)
from hop.monitoring.traffic_ledger import (
    BEIJING_TZ, CN_PROVINCE_SET, evaluate_quotas_batch, format_bytes_human, query_daily_traffic_ledger,
)
from hop.nodes.agents import ONLINE_SECONDS
from hop.nodes.fields import telemetry_data
from hop.nodes.sorting import parse_price_monthly_cny
from hop.nodes.view import build_traffic_summaries, node_json, summarize_reports


class MonitoringTools:
    def _tool_cluster_overview(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:

        grp_filter = (args.get('group') or '').strip().lower()
        status_filter = args.get('status') or 'all'
        published_only = bool(args.get('published_only', False))
        keyword = (args.get('keyword') or '').strip().lower()
        include_forwarder = bool(args.get('include_forwarder', True))

        with self.server.connection() as c:
            rows, sort_cfg, traffic, quotas, _ = self.server._node_snapshot(c, admin=True, ordered=True)
            all_ids = [int(r['id']) for r in rows]
            blocks = query_block_summaries(c, all_ids, public=False) if all_ids else {}
            rep_summaries = (
                summarize_reports(
                    c.execute('SELECT node_id, kind, family, collected_at, payload FROM node_reports').fetchall()
                )
                if all_ids
                else {}
            )
            net_summaries = self.server.get_network_summaries(c, all_ids) if all_ids else {}
            fb_snap, p2f, _f2p, forwarder_by_id = (
                self._forwarder_inventory_maps(c)
                if (include_forwarder and self.server.forwarder_bridge.enabled)
                else ({'online': False, 'nodes': []}, {}, {}, {})
            )

        forwarder_enabled = bool(self.server.forwarder_bridge.enabled)
        kpi = {
            'total_nodes': len(rows),
            'online_nodes': 0,
            'offline_nodes': 0,
            'pending_nodes': 0,
            'published_nodes': 0,
            'quota_exhausted_nodes': 0,
            'quota_warning_nodes': 0,
            'today_rx_bytes': 0,
            'today_tx_bytes': 0,
            'total_rx_bytes': 0,
            'total_tx_bytes': 0,
            'estimated_monthly_cost_cny': 0.0,
        }
        nodes_out: list[dict[str, Any]] = []
        linked_fids = set(p2f.values())

        for row in rows:
            nid = int(row['id'])
            fid = p2f.get(nid)
            f_info = (
                {**forwarder_by_id.get(fid, {}), 'linked': True, 'forwarder_node_id': fid}
                if fid is not None
                else {'linked': False}
            )
            item = node_json(
                row,
                admin=True,
                traffic_summary=traffic.get(nid),
                block_summary=blocks.get(nid),
                latest_agent_version=self.server.latest_agent_version,
                traffic_quota=quotas.get(nid),
                forwarder_info=f_info if (include_forwarder and forwarder_enabled) else None,
            )
            if nid in rep_summaries:
                item['reports_summary'] = rep_summaries[nid]
            if nid in net_summaries:
                item['network_summary'] = net_summaries[nid]

            st = item.get('status')
            if st == 'online':
                kpi['online_nodes'] += 1
            elif st == 'offline':
                kpi['offline_nodes'] += 1
            else:
                kpi['pending_nodes'] += 1
            if item.get('published'):
                kpi['published_nodes'] += 1

            q = quotas.get(nid) or {}
            if q.get('exhausted'):
                kpi['quota_exhausted_nodes'] += 1
            elif q.get('warn_reached'):
                kpi['quota_warning_nodes'] += 1

            ts = traffic.get(nid) or {}
            kpi['today_rx_bytes'] += int(ts.get('today_rx_bytes') or 0)
            kpi['today_tx_bytes'] += int(ts.get('today_tx_bytes') or 0)
            kpi['total_rx_bytes'] += int(ts.get('total_rx_bytes') or 0)
            kpi['total_tx_bytes'] += int(ts.get('total_tx_bytes') or 0)

            mc = parse_price_monthly_cny(str(row['price'] or ''))
            if mc is not None:
                kpi['estimated_monthly_cost_cny'] = round(kpi['estimated_monthly_cost_cny'] + mc, 2)

            if published_only and not item.get('published'):
                continue
            if status_filter != 'all' and st != status_filter:
                continue
            if grp_filter and str(item.get('group_name') or '').strip().lower() != grp_filter:
                continue
            if keyword:
                hay = ' '.join([
                    str(item.get('name') or ''),
                    str(item.get('provider') or ''),
                    str(item.get('location') or ''),
                    str(item.get('group_name') or ''),
                    str(item.get('hostname') or ''),
                    str(item.get('public_ipv4') or ''),
                    str(item.get('public_ipv6') or ''),
                ]).lower()
                if keyword not in hay:
                    continue
            nodes_out.append(item)

        out: dict[str, Any] = {
            'ok': True,
            'generated_at': int(time.time()),
            'latest_agent_version': self.server.latest_agent_version,
            'node_sort': sort_cfg,
            'kpi': kpi,
            'matched_count': len(nodes_out),
            'nodes': nodes_out,
        }
        if include_forwarder:
            out['forwarder'] = {
                'enabled': forwarder_enabled,
                'online': bool(fb_snap.get('online')),
                'linked_count': len(p2f),
                'unlinked_forwarder_nodes': [n for fid, n in forwarder_by_id.items() if fid not in linked_fids],
            }
        return out

    def _tool_node_detail(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:

        history_hours = int(args.get('history_hours', 6))
        now = int(time.time())
        cutoff = now - history_hours * 3600

        with self.server.connection() as c:
            row = self._resolve_monitor_node(c, node_id=args.get('node_id'), name=args.get('name'))
            assert row is not None
            nid = int(row['id'])
            with self.server.live_lock:
                live_snap = {nid: list(self.server.live_telemetry.get(nid, ()))}
                pending = {
                    nid: {d: dict(v) for d, v in rt['pending_daily'].items()}
                    for rt in (self.server.node_runtime.get(nid),)
                    if rt and rt.get('pending_daily')
                }
            traffic = build_traffic_summaries(c, [nid], live_snap, pending_traffic=pending, now_ts=now)
            quotas = evaluate_quotas_batch(c, [row], now_ts=now, pending_traffic=pending)
            blocks = query_block_summaries(c, [nid], public=False)
            net_sum = self.server.get_network_summaries(c, [nid])
            _fb, p2f, _f2p, forwarder_by_id = self._forwarder_inventory_maps(c)

            rep_rows = c.execute(
                'SELECT kind, family, collected_at, payload FROM node_reports WHERE node_id=? ORDER BY kind, family',
                (nid,),
            ).fetchall()
            reports: dict[str, dict[str, Any]] = {}
            for rr in rep_rows:
                try:
                    reports.setdefault(str(rr['kind']), {})[str(rr['family'])] = {
                        'collected_at': int(rr['collected_at']),
                        'data': json.loads(rr['payload']),
                    }
                except ValueError:
                    continue

            bench = query_node_benchmarks(c, nid, days=30)
            custom_targets = [
                dict(tr, enabled=bool(tr['enabled']))
                for tr in c.execute(
                    'SELECT t.id, t.name, t.host, t.port, t.protocol, t.interval_sec, t.enabled '
                    'FROM observation_targets t JOIN target_nodes tn ON tn.target_id=t.id '
                    "WHERE tn.node_id=? AND t.category='custom' ORDER BY t.sort_order, t.id",
                    (nid,),
                ).fetchall()
            ]
            hist_rows = c.execute(
                'SELECT bucket, metrics_at, metrics_json, management_probe_json '
                'FROM telemetry_history WHERE node_id=? AND bucket>=? ORDER BY bucket DESC LIMIT 72',
                (nid, cutoff),
            ).fetchall()

        fid = p2f.get(nid)
        forwarder_info = (
            {**forwarder_by_id.get(fid, {}), 'linked': True, 'forwarder_node_id': fid}
            if fid is not None
            else {'linked': False}
        )
        node_obj = node_json(
            row,
            admin=True,
            traffic_summary=traffic.get(nid),
            block_summary=blocks.get(nid),
            latest_agent_version=self.server.latest_agent_version,
            traffic_quota=quotas.get(nid),
            forwarder_info=forwarder_info if self.server.forwarder_bridge.enabled else None,
        )
        node_obj['network_summary'] = net_sum.get(nid)

        history_samples = []
        for hr in reversed(hist_rows):
            td = telemetry_data(hr)
            history_samples.append({
                'at': int(hr['metrics_at'] or hr['bucket']),
                'metrics': td.get('metrics'),
                'management_probe': td.get('management_probe'),
            })

        return {
            'ok': True,
            'node': node_obj,
            'reports': reports,
            'benchmarks': bench,
            'custom_targets': custom_targets,
            'telemetry_history': {
                'hours': history_hours,
                'sample_count': len(history_samples),
                'samples': history_samples,
            },
        }

    def _tool_latency_query(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:
        mode = args.get('mode') or 'single'
        range_name = args.get('range') or '24h'
        family = args.get('family') or 'ipv4'
        scope = args.get('scope') or 'cn'
        region = (args.get('region') or '').strip()
        carrier = (args.get('carrier') or '').strip()
        include_points = bool(args.get('include_points', False))

        if range_name not in RANGE_WINDOWS:
            raise ToolError('观测范围无效', code='invalid_params')
        if region and mode == 'compare' and region not in CN_PROVINCE_SET:
            raise ToolError(f'不支持的国内观测省份：{region}', code='invalid_params')
        if carrier and carrier not in CN_CARRIERS:
            raise ToolError(f'运营商仅支持：{" / ".join(sorted(CN_CARRIERS))}', code='invalid_params')

        with self.server.connection() as c:
            if mode == 'matrix':
                req_ids = args.get('node_ids')
                if isinstance(req_ids, list) and req_ids:
                    nids = list(dict.fromkeys(int(x) for x in req_ids if int(x) > 0))
                else:
                    nids = [int(r['id']) for r in c.execute('SELECT id FROM nodes ORDER BY id').fetchall()]
                matrix = self.server.get_network_matrix(c, nids)
                if region:
                    orig = matrix.get('origin_to_node') or {}
                    matrix = {**matrix, 'origin_to_node': {region: orig.get(region, {})} if region in orig else {}}
                return {'ok': True, 'mode': 'matrix', **matrix}

            if mode == 'compare':
                raw_ids = args.get('node_ids') or []
                if not raw_ids:
                    raise ToolError('compare 模式需提供 node_ids（1–8 台机器 ID）', code='invalid_params')
                nids = list(dict.fromkeys(int(x) for x in raw_ids))
                if not region:
                    region = '上海'
                if region not in CN_PROVINCE_SET:
                    raise ToolError(f'不支持的国内观测省份：{region}', code='invalid_params')
                detail = build_compare_latency(c, nids, region, range_name, family)
                if carrier or not include_points:
                    filtered_nodes: dict[str, list[dict[str, Any]]] = {}
                    for nk, tlist in (detail.get('nodes') or {}).items():
                        items = []
                        for t in tlist:
                            if carrier and t.get('carrier') != carrier:
                                continue
                            entry = dict(t)
                            if not include_points:
                                entry.pop('points', None)
                            items.append(entry)
                        filtered_nodes[nk] = items
                    detail['nodes'] = filtered_nodes
                return {'ok': True, 'mode': 'compare', **detail}

            row = self._resolve_monitor_node(c, node_id=args.get('node_id'), name=args.get('name'))
            assert row is not None
            nid = int(row['id'])
            detail = build_node_latency_detail(
                c,
                nid,
                range_name,
                family,
                scope=scope,
                compact=True,
                include_points=include_points,
            )

        if region:
            detail['cn_targets'] = [t for t in detail.get('cn_targets', ()) if t.get('region') == region]
            pmap = detail.get('province_map') or {}
            detail['province_map'] = {region: pmap[region]} if region in pmap else {}
        if carrier:
            detail['cn_targets'] = [t for t in detail.get('cn_targets', ()) if t.get('carrier') == carrier]
            pmap = detail.get('province_map') or {}
            detail['province_map'] = {
                prov: {k: v for k, v in cmap.items() if k in ('综合', carrier)}
                for prov, cmap in pmap.items()
            }
        if not include_points:
            for t in detail.get('cn_targets', ()):
                t.pop('points', None)
            for t in detail.get('custom_targets', ()):
                t.pop('points', None)
            for items in (detail.get('intl_groups') or {}).values():
                for it in items:
                    it.pop('points', None)
                    it.pop('recent', None)

        return {
            'ok': True,
            'mode': 'single',
            'node_id': nid,
            'node_name': str(row['name']),
            **detail,
        }

    def _tool_speed_route_query(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:
        family = args.get('family') or 'all'
        include_speed = bool(args.get('include_speed', True))
        include_routes = bool(args.get('include_routes', True))
        include_hops = bool(args.get('include_hops', False))
        region = (args.get('region') or '').strip()
        carrier = (args.get('carrier') or '').strip()
        direction = args.get('direction') or 'all'
        changes_limit = int(args.get('changes_limit', 20))

        families = ('ipv4', 'ipv6') if family == 'all' else (family,)

        with self.server.connection() as c:
            row = self._resolve_monitor_node(c, node_id=args.get('node_id'), name=args.get('name'))
            assert row is not None
            nid = int(row['id'])

            out: dict[str, Any] = {
                'ok': True,
                'node_id': nid,
                'node_name': str(row['name']),
            }
            if include_speed:
                scfg = load_speed_config(c)
                speed_box: dict[str, Any] = {}
                for fam in families:
                    sp = build_node_speedtests(c, nid, fam, configured_targets=scfg['targets'])
                    rounds = sp.get('rounds') or []
                    latest_round = rounds[-1] if rounds else None
                    ret_items: list[dict[str, Any]] = []
                    out_items: list[dict[str, Any]] = []
                    if isinstance(latest_round, dict):
                        for d_key, dst_box in (('return', ret_items), ('outbound', out_items)):
                            if direction not in ('all', d_key):
                                continue
                            for x in (latest_round.get(d_key) or ()):
                                if not isinstance(x, dict):
                                    continue
                                if region and x.get('region') != region:
                                    continue
                                if carrier and x.get('carrier') != carrier:
                                    continue
                                dst_box.append({k: v for k, v in x.items() if k != 'per_sec'})
                    speed_box[fam] = {
                        'updated_at': sp.get('updated_at'),
                        'round_count': len(rounds),
                        'latest_round_at': latest_round.get('round_at') if isinstance(latest_round, dict) else None,
                        'return': ret_items,
                        'outbound': out_items,
                    }
                out['speedtests'] = speed_box

            if include_routes:
                routes = build_node_routes(c, nid)
                filtered_routes = []
                for rt in routes:
                    if family != 'all' and rt.get('family') != family:
                        continue
                    if direction != 'all' and rt.get('direction') != direction:
                        continue
                    if region and rt.get('region') != region:
                        continue
                    if carrier and rt.get('carrier') != carrier:
                        continue
                    hops = rt.get('hops') or []
                    entry = {k: v for k, v in rt.items() if k != 'hops'}
                    entry['hop_count'] = len(hops)
                    if include_hops:
                        entry['hops'] = hops
                    filtered_routes.append(entry)
                changes = build_node_route_changes(c, nid, limit=changes_limit) if changes_limit > 0 else []
                if region:
                    changes = [ch for ch in changes if ch.get('region') == region]
                if carrier:
                    changes = [ch for ch in changes if ch.get('carrier') == carrier]
                out['routes'] = filtered_routes
                out['route_changes'] = changes
        return out

    def _tool_ip_health_query(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:
        family_filter = args.get('family') or 'all'
        only_abnormal = bool(args.get('only_abnormal', False))
        has_single = args.get('node_id') is not None or bool((args.get('name') or '').strip())

        with self.server.connection() as c:
            if has_single:
                row = self._resolve_monitor_node(c, node_id=args.get('node_id'), name=args.get('name'))
                assert row is not None
                nid = int(row['id'])
                rep_rows = c.execute(
                    'SELECT kind, family, collected_at, payload FROM node_reports WHERE node_id=? ORDER BY kind, family',
                    (nid,),
                ).fetchall()
                ipq: dict[str, Any] = {}
                bgp: dict[str, Any] = {}
                for rr in rep_rows:
                    fam = str(rr['family'])
                    if family_filter != 'all' and fam != family_filter:
                        continue
                    try:
                        data = json.loads(rr['payload'])
                    except ValueError:
                        continue
                    if rr['kind'] == 'ipquality':
                        ipq[fam] = {'collected_at': int(rr['collected_at']), **data}
                    elif rr['kind'] == 'bgp':
                        bgp[fam] = {'collected_at': int(rr['collected_at']), **data}

                blk_rows = c.execute(
                    'SELECT family, kind, label, note, targets_json, checked_at FROM block_checks WHERE node_id=? ORDER BY family',
                    (nid,),
                ).fetchall()
                blocks_detail: dict[str, Any] = {}
                for br in blk_rows:
                    fam_key = 'ipv4' if int(br['family']) == 4 else 'ipv6'
                    if family_filter != 'all' and fam_key != family_filter:
                        continue
                    try:
                        targets = json.loads(br['targets_json'])
                    except ValueError:
                        targets = []
                    blocks_detail[fam_key] = {
                        'kind': str(br['kind']),
                        'label': str(br['label']),
                        'note': str(br['note'] or ''),
                        'checked_at': int(br['checked_at']),
                        'targets': targets,
                    }
                return {
                    'ok': True,
                    'mode': 'single',
                    'node_id': nid,
                    'node_name': str(row['name']),
                    'public_ipv4': row['public_ipv4'],
                    'public_ipv6': row['public_ipv6'],
                    'block_checks': blocks_detail,
                    'ipquality': ipq,
                    'bgp': bgp,
                }

            # Cluster-wide health sweep
            nodes = c.execute('SELECT id, name, location, group_name, public_ipv4, public_ipv6 FROM nodes ORDER BY id').fetchall()
            nids = [int(r['id']) for r in nodes]
            blocks_map = query_block_summaries(c, nids, public=False) if nids else {}
            rep_rows = c.execute('SELECT node_id, kind, family, collected_at, payload FROM node_reports').fetchall()

        rep_by_node: dict[int, dict[str, dict[str, Any]]] = {}
        for rr in rep_rows:
            fam = str(rr['family'])
            if family_filter != 'all' and fam != family_filter:
                continue
            try:
                data = json.loads(rr['payload'])
            except ValueError:
                continue
            rep_by_node.setdefault(int(rr['node_id']), {}).setdefault(str(rr['kind']), {})[fam] = data

        items: list[dict[str, Any]] = []
        abnormal_count = 0
        for nr in nodes:
            nid = int(nr['id'])
            blk = index_block_list(blocks_map.get(nid))
            n_reps = rep_by_node.get(nid) or {}
            issues: list[str] = []

            for fk in ('ipv4', 'ipv6'):
                if family_filter != 'all' and fk != family_filter:
                    continue
                b_entry = blk.get(fk)
                if isinstance(b_entry, dict) and b_entry.get('kind') not in (None, 'normal', 'idle'):
                    issues.append(f"{fk.upper()} 封锁异常: {b_entry.get('label') or b_entry.get('kind')}")

            ipq_summary: dict[str, Any] = {}
            for fk, d in (n_reps.get('ipquality') or {}).items():
                scores = d.get('scores') or {}
                numeric_scores = [float(v) for v in scores.values() if isinstance(v, (int, float))]
                max_risk = max(numeric_scores) if numeric_scores else None
                media = d.get('media') or []
                unlocked = [
                    str(m.get('name'))
                    for m in media
                    if isinstance(m, dict) and m.get('status') in ('yes', 'native', 'unlocked', 'ok')
                ]
                if max_risk is not None and max_risk >= 75:
                    issues.append(f'{fk.upper()} 风险分偏高({max_risk:.0f})')
                ipq_summary[fk] = {
                    'ip_type': (d.get('info') or {}).get('ip_type'),
                    'asn': (d.get('info') or {}).get('asn'),
                    'scores': scores,
                    'unlocked_services': unlocked,
                    'unlocked_count': len(unlocked),
                    'total_media_checked': len(media),
                }

            bgp_summary: dict[str, Any] = {}
            for fk, d in (n_reps.get('bgp') or {}).items():
                rpki = d.get('rpki') or {}
                st = str(rpki.get('state') or rpki.get('status') or '')
                if st.lower() == 'invalid':
                    issues.append(f'{fk.upper()} RPKI Invalid')
                bgp_summary[fk] = {
                    'prefix': d.get('prefix'),
                    'origins': d.get('origins') or [],
                    'rpki': rpki,
                }

            if issues:
                abnormal_count += 1
            if only_abnormal and not issues:
                continue
            items.append({
                'node_id': nid,
                'name': str(nr['name']),
                'location': str(nr['location'] or ''),
                'group_name': str(nr['group_name'] or ''),
                'issues': issues,
                'block_summary': blk,
                'ipquality': ipq_summary,
                'bgp': bgp_summary,
            })

        return {
            'ok': True,
            'mode': 'cluster',
            'total_checked': len(nodes),
            'abnormal_nodes': abnormal_count,
            'items': items,
        }

    def _tool_traffic_quota_report(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:

        days = int(args.get('days', 30))
        single_nid = args.get('node_id')
        expiring_days = int(args.get('expiring_within_days', 30))
        now = int(time.time())
        today_bj = dt.datetime.fromtimestamp(now, tz=BEIJING_TZ).date()

        with self.server.connection() as c:
            if single_nid is not None:
                self._resolve_monitor_node(c, node_id=int(single_nid))
            ledger = query_daily_traffic_ledger(c, days=days, node_id=single_nid, now_ts=now)
            rows = c.execute(
                'SELECT id, name, provider, location, group_name, price, expires_at, auto_renew, renew_cycle, traffic_config_json '
                'FROM nodes ORDER BY id'
            ).fetchall()
            quotas = evaluate_quotas_batch(c, rows, now_ts=now)

        quota_ranking: list[dict[str, Any]] = []
        billing_items: list[dict[str, Any]] = []
        expiring_soon: list[dict[str, Any]] = []
        total_monthly_cny = 0.0

        for r in rows:
            nid = int(r['id'])
            if single_nid is not None and nid != int(single_nid):
                continue
            q = quotas.get(nid)
            if q:
                quota_ranking.append({
                    'node_id': nid,
                    'name': str(r['name']),
                    'used_bytes': int(q['used_bytes']),
                    'limit_bytes': int(q['limit_bytes']),
                    'remaining_bytes': int(q['remaining_bytes']),
                    'used_human': format_bytes_human(int(q['used_bytes'])),
                    'limit_human': format_bytes_human(int(q['limit_bytes'])),
                    'usage_pct': float(q['usage_pct']),
                    'mode': q['mode'],
                    'next_reset': q['next_reset'],
                    'warn_reached': bool(q['warn_reached']),
                    'exhausted': bool(q['exhausted']),
                })

            exp = str(r['expires_at'] or '').strip()
            days_left: int | None = None
            if exp and exp != 'permanent':
                try:
                    days_left = (dt.date.fromisoformat(exp) - today_bj).days
                except ValueError:
                    days_left = None
            mc = parse_price_monthly_cny(str(r['price'] or ''))
            if mc is not None:
                total_monthly_cny = round(total_monthly_cny + mc, 2)
            b_entry = {
                'node_id': nid,
                'name': str(r['name']),
                'provider': str(r['provider'] or ''),
                'price': str(r['price'] or ''),
                'monthly_cny': mc,
                'expires_at': exp,
                'days_left': days_left,
                'auto_renew': bool(r['auto_renew']),
                'renew_cycle': str(r['renew_cycle'] or ''),
            }
            billing_items.append(b_entry)
            if days_left is not None and days_left <= expiring_days:
                expiring_soon.append(b_entry)

        quota_ranking.sort(key=lambda x: float(x['usage_pct']), reverse=True)
        expiring_soon.sort(key=lambda x: int(x['days_left'] or 0))

        return {
            'ok': True,
            'today': ledger['today'],
            'days': ledger['days'],
            'cluster_today_rx_bytes': ledger['today_rx_bytes'],
            'cluster_today_tx_bytes': ledger['today_tx_bytes'],
            'cluster_total_rx_bytes': ledger['total_rx_bytes'],
            'cluster_total_tx_bytes': ledger['total_tx_bytes'],
            'estimated_monthly_cost_cny': total_monthly_cny,
            'quota_ranking': quota_ranking,
            'expiring_soon': expiring_soon,
            'billing': billing_items,
            'daily_totals': ledger['daily_totals'][: min(60, len(ledger['daily_totals']))],
            'node_daily': ledger['node_daily'] if single_nid is not None else {},
        }

    def _tool_recommend_nodes(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:

        scenario = args.get('scenario') or 'cn_relay'
        target_prov = (args.get('target_province') or '').strip()
        carrier = (args.get('carrier') or '').strip()
        family = args.get('family') or 'ipv4'
        req_unlock = [str(u).strip().lower() for u in (args.get('require_unlock') or ()) if str(u).strip()]
        min_rem_gb = float(args.get('min_remaining_gb', 0.0))
        require_forwarder = bool(args.get('require_forwarder_ready', False))
        top_k = int(args.get('top_k', 5))

        if target_prov and target_prov not in CN_PROVINCE_SET:
            raise ToolError(f'不支持的目标省份：{target_prov}', code='invalid_params')
        if carrier and carrier not in CN_CARRIERS:
            raise ToolError(f'不支持的运营商：{carrier}', code='invalid_params')

        now = int(time.time())
        min_rem_bytes = int(min_rem_gb * (1024**3))

        with self.server.connection() as c:
            rows = c.execute('SELECT * FROM nodes ORDER BY id').fetchall()
            all_ids = [int(r['id']) for r in rows]
            quotas = evaluate_quotas_batch(c, rows, now_ts=now)
            blocks = query_block_summaries(c, all_ids, public=False) if all_ids else {}
            _fb, p2f, _f2p, forwarder_by_id = self._forwarder_inventory_maps(c)

            rep_rows = c.execute(
                'SELECT node_id, kind, family, payload FROM node_reports WHERE family=?',
                (family,),
            ).fetchall()
            ipq_by_nid: dict[int, dict[str, Any]] = {}
            for rr in rep_rows:
                if rr['kind'] == 'ipquality':
                    try:
                        ipq_by_nid[int(rr['node_id'])] = json.loads(rr['payload'])
                    except ValueError:
                        pass

            route_rows = c.execute(
                'SELECT r.node_id, r.route_label, t.region, t.carrier '
                'FROM route_traces r JOIN observation_targets t ON t.id=r.target_id '
                'WHERE r.family=?',
                (family,),
            ).fetchall()
            routes_by_nid: dict[int, list[sqlite3.Row]] = {}
            for rtr in route_rows:
                routes_by_nid.setdefault(int(rtr['node_id']), []).append(rtr)

            speed_rows = c.execute(
                'SELECT node_id, MAX(avg_mbps) AS best_avg, MAX(max_mbps) AS best_max '
                "FROM speed_samples WHERE family=? AND status='ok' AND measured_at>=? GROUP BY node_id",
                (family, now - 7 * 86400),
            ).fetchall()
            speed_by_nid = {
                int(sr['node_id']): (float(sr['best_avg'] or 0.0), float(sr['best_max'] or 0.0))
                for sr in speed_rows
            }

            lat_by_nid: dict[int, dict[str, Any]] = {}
            for r in rows:
                nid = int(r['id'])
                lat_by_nid[nid] = build_node_latency_detail(
                    c, nid, '24h', family, scope='cn', compact=True, include_points=False
                )

        candidates: list[dict[str, Any]] = []
        disqualified: list[dict[str, Any]] = []

        for r in rows:
            nid = int(r['id'])
            name = str(r['name'])
            probe_online = bool(r['agent_hash'] and r['last_seen'] and (now - int(r['last_seen'])) < ONLINE_SECONDS)
            fid = p2f.get(nid)
            fnode = forwarder_by_id.get(fid) if fid is not None else None
            forwarder_online = bool(
                fnode and (fnode.get('online') is True or fnode.get('status') in ('online', 'ready', 'ok'))
            )

            if not probe_online and not forwarder_online:
                disqualified.append({'node_id': nid, 'name': name, 'reason': '机器当前离线'})
                continue
            if require_forwarder and (fid is None or not forwarder_online):
                disqualified.append({'node_id': nid, 'name': name, 'reason': '未绑定在线的转发服务节点'})
                continue
            if family == 'ipv6' and not r['public_ipv6'] and not (fnode and fnode.get('ipv6_capable')):
                disqualified.append({'node_id': nid, 'name': name, 'reason': '无可用 IPv6 地址'})
                continue

            blk_fam = index_block_list(blocks.get(nid)).get(family)
            if isinstance(blk_fam, dict) and blk_fam.get('kind') not in (None, 'normal', 'idle'):
                disqualified.append({
                    'node_id': nid,
                    'name': name,
                    'reason': f"{family.upper()} 处于封锁异常（{blk_fam.get('label') or blk_fam.get('kind')}）",
                })
                continue

            q = quotas.get(nid)
            if q:
                if q.get('exhausted'):
                    disqualified.append({'node_id': nid, 'name': name, 'reason': '流量配额已耗尽'})
                    continue
                if min_rem_bytes > 0 and int(q.get('remaining_bytes') or 0) < min_rem_bytes:
                    disqualified.append({'node_id': nid, 'name': name, 'reason': '剩余流量不足'})
                    continue

            ipq = ipq_by_nid.get(nid) or {}
            media_items = [m for m in (ipq.get('media') or ()) if isinstance(m, dict)]
            unlocked_names = [
                str(m.get('name') or '')
                for m in media_items
                if m.get('status') in ('yes', 'native', 'unlocked', 'ok')
            ]
            if req_unlock:
                low_unlocked = [u.lower() for u in unlocked_names]
                missing_u = [
                    req_u for req_u in req_unlock
                    if not any(req_u in lu for lu in low_unlocked)
                ]
                if missing_u:
                    disqualified.append({
                        'node_id': nid,
                        'name': name,
                        'reason': f'未满足指定服务解锁要求：{", ".join(missing_u)}',
                    })
                    continue

            # Compute latency & peak metrics
            pmap = (lat_by_nid.get(nid) or {}).get('province_map') or {}
            med_list: list[float] = []
            peak_list: list[float] = []
            fail_list: list[float] = []
            target_provs = [target_prov] if (target_prov and target_prov in pmap) else list(pmap.keys())
            for pv in target_provs:
                cmap = pmap.get(pv) or {}
                if carrier:
                    cent = cmap.get(carrier)
                    if isinstance(cent, dict):
                        if cent.get('median_ms') is not None:
                            med_list.append(float(cent['median_ms']))
                        if cent.get('peak_median_ms') is not None:
                            peak_list.append(float(cent['peak_median_ms']))
                        if cent.get('fail_rate') is not None:
                            fail_list.append(float(cent['fail_rate']))
                else:
                    ov = cmap.get('综合') or {}
                    if ov.get('median_ms') is not None:
                        med_list.append(float(ov['median_ms']))
                    if ov.get('peak_median_ms') is not None:
                        peak_list.append(float(ov['peak_median_ms']))
                    for ck, cv in cmap.items():
                        if ck != '综合' and isinstance(cv, dict) and cv.get('fail_rate') is not None:
                            fail_list.append(float(cv['fail_rate']))

            avg_rtt = round(sum(med_list) / len(med_list), 2) if med_list else None
            avg_peak = round(sum(peak_list) / len(peak_list), 2) if peak_list else avg_rtt
            avg_loss = round(sum(fail_list) / len(fail_list) * 100.0, 2) if fail_list else 0.0

            # Scoring components (0..100)
            reasons: list[str] = []
            lat_score = 55.0
            if avg_rtt is not None:
                eff_ms = avg_peak if avg_peak is not None else avg_rtt
                lat_score = max(5.0, min(100.0, 105.0 - eff_ms * 0.35 - avg_loss * 2.5))
                if avg_peak is not None and avg_rtt > 0 and avg_peak <= avg_rtt * 1.15:
                    lat_score = min(100.0, lat_score + 6.0)
                    reasons.append(f'晚高峰稳定（平峰 {avg_rtt:.1f}ms / 晚高峰 {avg_peak:.1f}ms）')
                else:
                    reasons.append(f'延迟中位数 {avg_rtt:.1f}ms（丢包率 {avg_loss:.1f}%）')

            # Route premium labels
            premium_labels: set[str] = set()
            for rtr in routes_by_nid.get(nid, ()):
                if target_prov and rtr['region'] != target_prov:
                    continue
                if carrier and rtr['carrier'] != carrier:
                    continue
                lbl = str(rtr['route_label'] or '')
                for tag in ('CN2 GIA', 'CTGNet', 'AS9929', 'CMIN2', 'CUG'):
                    if tag in lbl:
                        premium_labels.add(tag)
            route_bonus = 15.0 if premium_labels else 0.0
            if premium_labels:
                reasons.append(f'精品回程线路（{"/".join(sorted(premium_labels))}）')

            best_avg_mbps, best_max_mbps = speed_by_nid.get(nid, (0.0, 0.0))
            speed_score = min(100.0, 40.0 + best_max_mbps * 0.12) if best_max_mbps > 0 else 50.0
            if best_max_mbps >= 200:
                reasons.append(f'单线程峰值测速 {best_max_mbps:.0f} Mbps')

            scores_dict = ipq.get('scores') or {}
            num_risks = [float(v) for v in scores_dict.values() if isinstance(v, (int, float))]
            avg_risk = (sum(num_risks) / len(num_risks)) if num_risks else 35.0
            unlock_score = min(100.0, 35.0 + len(unlocked_names) * 10.0 + max(0.0, (60.0 - avg_risk) * 0.35))
            if unlocked_names:
                reasons.append(f'已解锁 {len(unlocked_names)} 项流媒体/AI（{", ".join(unlocked_names[:4])}）')

            monthly_cny = parse_price_monthly_cny(str(r['price'] or ''))
            cost_score = (
                max(15.0, min(100.0, 100.0 - monthly_cny * 0.6))
                if monthly_cny is not None
                else 55.0
            )
            if monthly_cny is not None:
                reasons.append(f'折算月成本约 ¥{monthly_cny:.1f}/月')

            # Resource headroom penalty if overloaded
            load_penalty = 0.0
            td = telemetry_data(r).get('metrics')
            if isinstance(td, dict):
                cpu_p = td.get('cpu_percent')
                if isinstance(cpu_p, (int, float)) and cpu_p > 85:
                    load_penalty += 12.0

            if scenario == 'streaming_ai':
                raw_total = unlock_score * 0.50 + lat_score * 0.25 + speed_score * 0.15 + cost_score * 0.10 + route_bonus * 0.3
            elif scenario == 'transit_entry':
                forwarder_bonus = 12.0 if (fid is not None and forwarder_online) else 0.0
                raw_total = lat_score * 0.50 + speed_score * 0.25 + cost_score * 0.15 + route_bonus * 0.6 + forwarder_bonus
            elif scenario == 'cost_effective':
                raw_total = cost_score * 0.45 + lat_score * 0.30 + speed_score * 0.15 + unlock_score * 0.10 + route_bonus * 0.3
            else:  # cn_relay
                raw_total = lat_score * 0.50 + speed_score * 0.20 + unlock_score * 0.15 + cost_score * 0.15 + route_bonus * 0.7

            final_score = round(max(1.0, min(100.0, raw_total - load_penalty)), 1)
            if fid is not None and forwarder_online:
                reasons.append(f'转发服务已就绪（forwarder_node_id={fid}）')

            candidates.append({
                'node_id': nid,
                'forwarder_node_id': fid,
                'name': name,
                'location': str(r['location'] or ''),
                'group_name': str(r['group_name'] or ''),
                'score': final_score,
                'metrics': {
                    'median_rtt_ms': avg_rtt,
                    'peak_rtt_ms': avg_peak,
                    'loss_pct': avg_loss,
                    'peak_speed_mbps': round(best_max_mbps, 1) if best_max_mbps > 0 else None,
                    'premium_routes': sorted(premium_labels),
                    'unlocked_services': unlocked_names,
                    'monthly_cny': monthly_cny,
                    'remaining_bytes': int(q['remaining_bytes']) if q else None,
                },
                'reasons': reasons,
            })

        candidates.sort(key=lambda x: (-float(x['score']), int(x['node_id'])))
        return {
            'ok': True,
            'scenario': scenario,
            'target_province': target_prov or '全国综合',
            'carrier': carrier or '三网综合',
            'family': family,
            'recommended': candidates[:top_k],
            'total_qualified': len(candidates),
            'disqualified': disqualified[:20],
        }

    def _tool_audit_alerts_query(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:

        include_audit = bool(args.get('include_audit', True))
        include_alerts = bool(args.get('include_alerts', True))
        include_sched = bool(args.get('include_scheduled_tasks', True))
        include_forwarder_audit = bool(args.get('include_forwarder_audit', False))
        include_traffic_audit = bool(args.get('include_traffic_audit', False))
        action_filter = (args.get('action_filter') or '').strip()
        node_id = args.get('node_id')
        limit = int(args.get('limit', 50))
        now = int(time.time())

        out: dict[str, Any] = {'ok': True}
        with self.server.connection() as c:
            if include_audit:
                clauses: list[str] = []
                q_args: list[Any] = []
                if action_filter:
                    clauses.append('(action=? OR action LIKE ?)')
                    q_args.extend([action_filter, f'{action_filter}%'])
                if node_id is not None:
                    clauses.append('node_id=?')
                    q_args.append(int(node_id))
                where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ''
                q_args.append(limit)
                events = [
                    dict(r)
                    for r in c.execute(
                        f'SELECT id, at, action, node_id, target_name, detail FROM audit_events '
                        f'{where_sql} ORDER BY id DESC LIMIT ?',
                        tuple(q_args),
                    ).fetchall()
                ]
                out['audit_events'] = events

            if include_alerts:
                logs = query_alert_logs(c, limit=limit)
                if node_id is not None:
                    logs = [lg for lg in logs if lg.get('node_id') == int(node_id)]
                out['alert_logs'] = logs

            if include_sched:
                base_sql = (
                    'SELECT s.id,s.kind,s.node_id,s.run_at,s.status,s.created_at,s.dispatched_at,s.options_json,'
                    'n.name AS node_name,n.location AS node_location,n.group_name AS node_group,'
                    'n.geo_json,n.last_seen,n.agent_hash '
                    'FROM scheduled_tasks s LEFT JOIN nodes n ON n.id=s.node_id '
                )
                if node_id is not None:
                    srows = c.execute(
                        base_sql + 'WHERE s.node_id=? ORDER BY s.id DESC LIMIT ?',
                        (int(node_id), limit),
                    ).fetchall()
                else:
                    srows = c.execute(
                        base_sql + 'ORDER BY (s.status=\'pending\') DESC, s.run_at ASC, s.id DESC LIMIT ?',
                        (limit,),
                    ).fetchall()
                out['scheduled_tasks'] = [serialize_scheduled_task(r, now) for r in srows]

        if include_forwarder_audit and self.server.forwarder_bridge.enabled:
            raw_fa = self.server.forwarder_bridge.list_audit(limit=limit)
            out['forwarder_audit'] = [forwarder_admin_data(row) for row in raw_fa[:limit]]

        if include_traffic_audit and self.server.forwarder_bridge.enabled:
            with self._forwarder_session() as tok:
                tst, tdata = self._forwarder_loopback('GET', '/api/traffic-audit?page=1', session_token=tok)
                if tst == 200 and isinstance(tdata, dict):
                    items = (tdata.get('items') or [])[:limit]
                    out['traffic_audit'] = {**tdata, 'items': items}

        return out
