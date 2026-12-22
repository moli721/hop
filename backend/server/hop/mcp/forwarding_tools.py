"""Tools for port forwarding, proxy nodes and subscriptions."""
from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager
from typing import Any, Iterator
from urllib.parse import quote as url_quote

from hop.forwarding.nodes import forwarder_admin_data, redact_forwarder_text
from hop.forwarding.orchestrator import (
    RESERVATION_WAIT_TIMEOUT, ReservationTimeoutError, extract_input_nodes, extract_name_key,
    extract_route_nodes, is_deployable_changed, is_old_route_unhealthy, sanitize_read_payload,
)
from hop.mcp.arguments import ToolError
from hop.monitoring.traffic_ledger import format_bytes_human


class ForwardingTools:
    def _forwarder_inventory_maps(
        self, c: sqlite3.Connection
    ) -> tuple[dict[str, Any], dict[int, int], dict[int, int], dict[int, dict[str, Any]]]:
        """Return (forwarder_snapshot, monitor_to_forwarder, forwarder_to_monitor, sanitized_forwarder_by_id)."""

        bridge = self.server.forwarder_bridge
        if not bridge.enabled:
            return {'online': False, 'nodes': [], 'public_url': ''}, {}, {}, {}
        snap = bridge.list_nodes()
        adj_nodes = self.server.forwarder_orchestrator.adjust_node_route_counts(snap.get('nodes') or [])
        by_fid = {
            int(n['id']): forwarder_admin_data(n)
            for n in adj_nodes
            if isinstance(n, dict) and type(n.get('id')) is int
        }
        p2f: dict[int, int] = {
            int(r['monitor_node_id']): int(r['forwarder_node_id'])
            for r in c.execute('SELECT monitor_node_id, forwarder_node_id FROM forwarder_node_links').fetchall()
        }
        f2p: dict[int, int] = {fid: pid for pid, fid in p2f.items()}
        return {**snap, 'nodes': adj_nodes}, p2f, f2p, by_fid

    @contextmanager
    def _forwarder_session(self) -> Iterator[str]:
        """Issue one temporary forwarder SSO token reused across all loopback calls in a single tool run."""
        bridge = self.server.forwarder_bridge
        if not bridge.enabled:
            raise ToolError('内置转发服务桥接未启用（HOP_FORWARDER_BRIDGE_SECRET 未配置）', code='forwarder_disabled')
        sso = bridge.issue_sso()
        tok = str(sso.get('token') or '')
        if not tok:
            raise ToolError('转发服务未能签发内部会话令牌', code='forwarder_sso_failed')
        try:
            yield tok
        finally:
            try:
                bridge.revoke_sso(tok)
            except Exception:
                pass

    def _forwarder_loopback(
        self,
        method: str,
        path: str,
        payload: Any = None,
        *,
        session_token: str,
        timeout: float = 15.0,
    ) -> tuple[int, Any]:
        return self.server.forwarder_orchestrator.loopback_json(
            method, path, payload, session_token=session_token, timeout=timeout
        )

    def _forwarder_expect_ok(
        self,
        status: int,
        data: Any,
        *,
        ok_codes: tuple[int, ...] = (200, 201),
        action_label: str = '转发服务请求',
    ) -> Any:

        if status in ok_codes:
            return data
        err_msg = ''
        if isinstance(data, dict):
            err_msg = str(data.get('error') or data.get('message') or '')
        err_msg = redact_forwarder_text(err_msg.strip()) or f'HTTP {status}'
        raise ToolError(f'{action_label}失败：{err_msg}', code=f'forwarder_http_{status}')

    def _subscription_base_url(self) -> str:
        pub_forwarder = (self.server.forwarder_bridge.public_url or '').strip().rstrip('/')
        if pub_forwarder.endswith('/fl'):
            pub_forwarder = pub_forwarder[:-3].rstrip('/')
        if pub_forwarder:
            return pub_forwarder
        return self.server.public_url.rstrip('/')

    def _tool_forwarder_routes_query(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:
        route_id = args.get('route_id')
        keyword = (args.get('keyword') or '').strip().lower()
        enabled_only = bool(args.get('enabled_only', False))
        include_traffic = bool(args.get('include_traffic', True))
        include_online_ips = bool(args.get('include_online_ips', False))

        orch = self.server.forwarder_orchestrator
        with self.server.connection() as c:
            _fb, _p2f, f2p, forwarder_by_id = self._forwarder_inventory_maps(c)

        # Snapshot tombstones BEFORE and AFTER loopback reads to close the TOCTOU window
        # where an async delete finishes between GET /api/routes and post-read sanitization.
        pre_del_ids, pre_sync_ids = orch.filter_snapshots()
        with self._forwarder_session() as tok:
            st_r, raw_routes = self._forwarder_loopback('GET', '/api/routes', session_token=tok)
            self._forwarder_expect_ok(st_r, raw_routes, ok_codes=(200,), action_label='查询转发链路')
            st_s, raw_status = self._forwarder_loopback('GET', '/api/status', session_token=tok)
            st_q, raw_quotas = self._forwarder_loopback('GET', '/api/quotas', session_token=tok)
            raw_traffic = {}
            if include_traffic:
                st_t, td = self._forwarder_loopback('GET', '/api/traffic', session_token=tok)
                if st_t == 200 and isinstance(td, dict):
                    raw_traffic = td
            raw_ips = {}
            if include_online_ips:
                st_ip, ipd = self._forwarder_loopback('GET', '/api/online-ips', session_token=tok)
                if st_ip == 200 and isinstance(ipd, dict):
                    raw_ips = ipd

        post_del_ids, post_sync_ids = orch.filter_snapshots()
        del_ids = pre_del_ids | post_del_ids
        sync_ids = (pre_sync_ids & post_sync_ids) | post_sync_ids
        routes_list = sanitize_read_payload(
            '/api/routes', raw_routes if isinstance(raw_routes, list) else [], del_ids, sync_ids
        )
        status_list = sanitize_read_payload(
            '/api/status', raw_status if (st_s == 200 and isinstance(raw_status, list)) else [], del_ids, sync_ids
        )
        quotas_list = sanitize_read_payload(
            '/api/quotas', raw_quotas if (st_q == 200 and isinstance(raw_quotas, list)) else [], del_ids, sync_ids
        )
        traffic_map = sanitize_read_payload('/api/traffic', raw_traffic, del_ids, sync_ids)
        ips_payload = sanitize_read_payload('/api/online-ips', raw_ips, del_ids, sync_ids) if include_online_ips else {}

        status_by_rid = {int(s['route_id']): s for s in status_list if isinstance(s, dict) and type(s.get('route_id')) is int}
        quota_by_rid = {int(q['route_id']): q for q in quotas_list if isinstance(q, dict) and type(q.get('route_id')) is int}
        orch_state = orch.get_state()
        route_errors = orch_state.get('route_errors') or {}
        route_ips_map = (ips_payload.get('routes') or {}) if isinstance(ips_payload, dict) else {}

        items: list[dict[str, Any]] = []
        for rt in routes_list:
            if not isinstance(rt, dict) or type(rt.get('id')) is not int:
                continue
            rid = int(rt['id'])
            if route_id is not None and rid != int(route_id):
                continue
            if enabled_only and not rt.get('enabled'):
                continue
            hops_enriched = []
            hop_names: list[str] = []
            for h in (rt.get('hops') or ()):
                if not isinstance(h, dict):
                    continue
                fnid = h.get('node_id')
                fn_meta = forwarder_by_id.get(int(fnid)) if type(fnid) is int else None
                nname = str((fn_meta or {}).get('name') or h.get('node_name') or f'#{fnid}')
                hop_names.append(nname)
                hops_enriched.append({
                    **h,
                    'node_name': nname,
                    'monitor_node_id': f2p.get(int(fnid)) if type(fnid) is int else None,
                })
            if keyword:
                hay = ' '.join([str(rt.get('name') or ''), str(rt.get('target') or ''), *hop_names]).lower()
                if keyword not in hay:
                    continue
            entry: dict[str, Any] = {
                **rt,
                'hops': hops_enriched,
                'syncing': rid in sync_ids,
                'apply_error': route_errors.get(str(rid), ''),
                'live_status': status_by_rid.get(rid),
                'quota_usage': quota_by_rid.get(rid),
            }
            if include_traffic:
                entry['traffic'] = traffic_map.get(str(rid))
            if include_online_ips:
                entry['online_ips'] = route_ips_map.get(str(rid))
            items.append(entry)

        if route_id is not None and not items:
            raise ToolError(f'转发链路不存在或正在删除中（route_id={route_id}）', code='route_not_found')

        return {
            'ok': True,
            'count': len(items),
            'orchestrator': {
                'syncing_ids': orch_state['syncing_ids'],
                'deleting_ids': orch_state['deleting_ids'],
                'route_errors': route_errors,
            },
            'routes': items,
        }

    def _tool_forwarder_singbox_query(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:
        user_id = args.get('user_id')
        monitor_nid = args.get('node_id')
        forwarder_nid = args.get('forwarder_node_id')
        include_export = bool(args.get('include_export', False))
        export_family = args.get('address_family') or 'ipv4'
        scan_unmanaged = bool(args.get('scan_unmanaged', False))

        with self.server.connection() as c:
            _fb, p2f, f2p, _by_id = self._forwarder_inventory_maps(c)
            if monitor_nid is not None and forwarder_nid is None:
                forwarder_nid = p2f.get(int(monitor_nid))
                if forwarder_nid is None:
                    raise ToolError(f'探针机器 #{monitor_nid} 尚未绑定转发服务节点', code='forwarder_unlinked')

        with self._forwarder_session() as tok:
            st, raw_users = self._forwarder_loopback('GET', '/api/singbox/users', session_token=tok)
            self._forwarder_expect_ok(st, raw_users, ok_codes=(200,), action_label='查询 sing-box 代理节点')
            users_list = raw_users if isinstance(raw_users, list) else []

            matched: list[dict[str, Any]] = []
            for u in users_list:
                if not isinstance(u, dict) or type(u.get('id')) is not int:
                    continue
                uid = int(u['id'])
                if user_id is not None and uid != int(user_id):
                    continue
                fnid = u.get('node_id')
                if forwarder_nid is not None and fnid != int(forwarder_nid):
                    continue
                item = {
                    **u,
                    'monitor_node_id': f2p.get(int(fnid)) if type(fnid) is int else None,
                }
                if include_export or user_id is not None:
                    est, exp_data = self._forwarder_loopback(
                        'GET',
                        f'/api/singbox/users/{uid}/export?address_family={url_quote(export_family)}',
                        session_token=tok,
                    )
                    if est == 200 and isinstance(exp_data, dict):
                        cleaned_exp = {
                            k: v for k, v in exp_data.items() if k not in ('qr_data_url', 'qrcode')
                        }
                        item['export'] = cleaned_exp
                matched.append(item)

            if user_id is not None and not matched:
                raise ToolError(f'代理节点不存在（user_id={user_id}）', code='user_not_found')

            scanned = None
            if scan_unmanaged:
                if forwarder_nid is None:
                    raise ToolError('扫描外部未纳管 sing-box 实例需指定 node_id 或 forwarder_node_id', code='invalid_params')
                sst, sdata = self._forwarder_loopback(
                    'GET', f'/api/nodes/{int(forwarder_nid)}/singbox/scan', session_token=tok, timeout=30.0
                )
                self._forwarder_expect_ok(sst, sdata, ok_codes=(200,), action_label='扫描节点 sing-box 实例')
                scanned = sdata if isinstance(sdata, list) else []

        out: dict[str, Any] = {'ok': True, 'count': len(matched), 'users': matched}
        if scanned is not None:
            out['scanned_external'] = scanned
        return out

    def _tool_forwarder_subscriptions_query(self, args: dict[str, Any], _tok: dict[str, Any]) -> dict[str, Any]:
        sub_id = args.get('subscription_id')
        include_candidates = bool(args.get('include_candidates', False))
        include_links = bool(args.get('include_links', True))
        preview_fmt = args.get('preview_format') or 'none'

        sub_origin = self._subscription_base_url()

        with self._forwarder_session() as tok:
            st, raw_subs = self._forwarder_loopback('GET', '/api/subscriptions', session_token=tok)
            self._forwarder_expect_ok(st, raw_subs, ok_codes=(200,), action_label='查询客户端订阅')
            subs_list = (raw_subs.get('subscriptions') if isinstance(raw_subs, dict) else None) or []

            items: list[dict[str, Any]] = []
            for s in subs_list:
                if not isinstance(s, dict) or type(s.get('id')) is not int:
                    continue
                sid = int(s['id'])
                if sub_id is not None and sid != int(sub_id):
                    continue
                entry = dict(s)
                if include_links and s.get('link_available'):
                    lst, ldata = self._forwarder_loopback('GET', f'/api/subscriptions/{sid}/link', session_token=tok)
                    if lst == 200 and isinstance(ldata, dict) and ldata.get('token'):
                        stok = str(ldata['token'])
                        entry['subscription_url'] = f'{sub_origin}/sub/{stok}'
                if preview_fmt != 'none' and (sub_id is not None or len(subs_list) <= 3):
                    pst, pdata = self._forwarder_loopback(
                        'GET',
                        f'/api/subscriptions/{sid}/preview?format={url_quote(preview_fmt)}',
                        session_token=tok,
                    )
                    if pst == 200 and isinstance(pdata, dict):
                        content_str = str(pdata.get('content') or '')
                        if len(content_str) > 32768:
                            pdata = {**pdata, 'content': content_str[:32768], 'truncated': True}
                        entry['preview'] = pdata
                items.append(entry)

            if sub_id is not None and not items:
                raise ToolError(f'订阅不存在（subscription_id={sub_id}）', code='subscription_not_found')

            candidates = None
            if include_candidates:
                cst, cdata = self._forwarder_loopback('GET', '/api/subscriptions/candidates', session_token=tok)
                if cst == 200 and isinstance(cdata, dict):
                    candidates = cdata.get('nodes') or []

        out: dict[str, Any] = {'ok': True, 'count': len(items), 'subscriptions': items}
        if candidates is not None:
            out['candidates'] = candidates
        return out

    def _resolve_forwarder_hop_ids(
        self,
        c: sqlite3.Connection,
        *,
        forwarder_node_ids: list[int] | None,
        monitor_node_ids: list[int] | None,
    ) -> list[int] | None:
        if forwarder_node_ids is not None:
            if not forwarder_node_ids:
                raise ToolError('forwarder_node_ids 不能为空列表', code='invalid_params')
            return [int(x) for x in forwarder_node_ids]
        if monitor_node_ids is not None:
            if not monitor_node_ids:
                raise ToolError('monitor_node_ids 不能为空列表', code='invalid_params')
            _fb, p2f, _f2p, _by_id = self._forwarder_inventory_maps(c)
            resolved: list[int] = []
            for pid in monitor_node_ids:
                fid = p2f.get(int(pid))
                if fid is None:
                    nrow = c.execute('SELECT name FROM nodes WHERE id=?', (int(pid),)).fetchone()
                    lbl = f"「{nrow['name']}」(#{pid})" if nrow else f'#{pid}'
                    raise ToolError(f'探针机器 {lbl} 尚未绑定转发服务，无法作为转发跳点', code='forwarder_unlinked')
                resolved.append(fid)
            return resolved
        return None

    def _wait_orchestrator_apply_outside_lock(self, route_id: int, timeout_sec: float = 30.0) -> dict[str, Any]:
        """Poll orchestrator state OUTSIDE any reserve() context until route_id finishes syncing."""
        orch = self.server.forwarder_orchestrator
        deadline = time.monotonic() + max(0.5, timeout_sec)
        while time.monotonic() < deadline:
            st = orch.get_state()
            if route_id not in st['syncing_ids']:
                return {
                    'settled': True,
                    'apply_error': (st.get('route_errors') or {}).get(str(route_id), ''),
                }
            time.sleep(0.1)
        st = orch.get_state()
        return {
            'settled': route_id not in st['syncing_ids'],
            'apply_error': (st.get('route_errors') or {}).get(str(route_id), ''),
        }

    def _tool_forwarder_route_manage(self, args: dict[str, Any], token_row: dict[str, Any]) -> dict[str, Any]:
        action = args['action']
        orch = self.server.forwarder_orchestrator
        wait_apply = bool(args.get('wait_apply', True))

        with self.server.connection() as c:
            hop_fids = self._resolve_forwarder_hop_ids(
                c,
                forwarder_node_ids=args.get('forwarder_node_ids'),
                monitor_node_ids=args.get('monitor_node_ids'),
            )

        with self._forwarder_session() as tok:
            if action == 'create':
                name = (args.get('name') or '').strip()
                target = (args.get('target') or '').strip()
                if not name or not target or not hop_fids:
                    raise ToolError(
                        '创建转发链路需提供 name、target（如 host:port）以及 monitor_node_ids 或 forwarder_node_ids',
                        code='invalid_params',
                    )
                quota_bytes: int | None = None
                if args.get('quota_gb') is not None:
                    quota_bytes = int(round(float(args['quota_gb']) * (1024**3)))
                elif args.get('quota_bytes') is not None:
                    quota_bytes = int(args['quota_bytes'])
                entry_port = args.get('entry_port')
                if entry_port == 0:
                    entry_port = None

                route_input: dict[str, Any] = {
                    'name': name,
                    'target': target,
                    'protocol': args.get('protocol') or 'tcp+udp',
                    'node_ids': hop_fids,
                    'entry_port': entry_port,
                    'enabled': bool(args.get('enabled', True)),
                    'listen_ipv6': bool(args.get('listen_ipv6', False)),
                    'quota_bytes': quota_bytes,
                    'quota_reset_day': int(args.get('quota_reset_day', 1)),
                }
                req_nodes = extract_input_nodes(route_input)
                req_name_key = extract_name_key(route_input)
                queued_apply = False

                with orch.reserve(req_nodes, name_key=req_name_key):
                    st, created = self._forwarder_loopback('POST', '/api/routes', route_input, session_token=tok)
                    self._forwarder_expect_ok(st, created, ok_codes=(200, 201), action_label='创建转发链路')
                    if not isinstance(created, dict) or type(created.get('id')) is not int:
                        raise ToolError('转发服务返回链路格式异常', code='forwarder_bad_response')
                    rid = int(created['id'])
                    if created.get('enabled') is True:
                        actual_nodes = extract_route_nodes(created) or req_nodes
                        orch.enqueue_auto_apply(rid, str(created.get('name') or name), actual_nodes, session_token='')
                        queued_apply = True

                # CRITICAL: wait_apply MUST run AFTER exiting orchestrator.reserve() to avoid self-deadlock
                apply_meta: dict[str, Any] = {'auto_apply': 'queued' if queued_apply else 'skipped'}
                latest_route = created
                if queued_apply and wait_apply:
                    apply_meta.update(self._wait_orchestrator_apply_outside_lock(rid, timeout_sec=30.0))
                    gst, gdata = self._forwarder_loopback('GET', f'/api/routes/{rid}', session_token=tok)
                    if gst == 200 and isinstance(gdata, dict):
                        latest_route = gdata

                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_route_manage',
                        node_id=None, target_name=name,
                        detail=f'创建转发链路 #{rid} → {target}（{len(hop_fids)} 跳）',
                    )
                return {'ok': True, 'action': 'create', 'route': latest_route, **apply_meta}

            rid_arg = args.get('route_id')
            if type(rid_arg) is not int:
                raise ToolError(f'{action} 操作需提供整数 route_id', code='invalid_params')
            rid = int(rid_arg)
            if orch.is_deleting(rid):
                raise ToolError(f'链路 #{rid} 正在异步删除中', code='route_not_found')

            pre_st, old_route = self._forwarder_loopback('GET', f'/api/routes/{rid}', session_token=tok)
            self._forwarder_expect_ok(pre_st, old_route, ok_codes=(200,), action_label='读取转发链路')
            assert isinstance(old_route, dict)
            old_name = str(old_route.get('name') or f'#{rid}')

            if action == 'update':
                old_hop_ids = [
                    int(h['node_id'])
                    for h in (old_route.get('hops') or ())
                    if isinstance(h, dict) and type(h.get('node_id')) is int
                ]
                next_quota = old_route.get('quota_bytes')
                if 'quota_gb' in args:
                    next_quota = (
                        int(round(float(args['quota_gb']) * (1024**3)))
                        if args['quota_gb'] is not None and float(args['quota_gb']) > 0
                        else None
                    )
                elif 'quota_bytes' in args:
                    next_quota = int(args['quota_bytes']) if args['quota_bytes'] else None

                next_entry_port = args.get('entry_port', old_route.get('entry_port'))
                if next_entry_port == 0:
                    next_entry_port = None

                route_input = {
                    'name': (args.get('name') or old_name).strip(),
                    'target': (args.get('target') or str(old_route.get('target') or '')).strip(),
                    'protocol': args.get('protocol') or str(old_route.get('protocol') or 'tcp+udp'),
                    'node_ids': hop_fids if hop_fids is not None else old_hop_ids,
                    'entry_port': next_entry_port,
                    'enabled': bool(args['enabled']) if 'enabled' in args else bool(old_route.get('enabled', True)),
                    'listen_ipv6': (
                        bool(args['listen_ipv6'])
                        if 'listen_ipv6' in args
                        else bool(old_route.get('listen_ipv6', False))
                    ),
                    'quota_bytes': next_quota,
                    'quota_reset_day': int(args.get('quota_reset_day', old_route.get('quota_reset_day') or 1)),
                }
                old_nodes = extract_route_nodes(old_route)
                new_req_nodes = extract_input_nodes(route_input)
                lock_nodes = old_nodes | new_req_nodes
                req_name_key = extract_name_key(route_input)
                queued_apply = False

                with orch.reserve(lock_nodes, name_key=req_name_key):
                    if orch.is_deleting(rid):
                        raise ToolError(f'链路 #{rid} 已删除', code='route_not_found')
                    ust, updated = self._forwarder_loopback('PUT', f'/api/routes/{rid}', route_input, session_token=tok)
                    self._forwarder_expect_ok(ust, updated, ok_codes=(200,), action_label='修改转发链路')
                    assert isinstance(updated, dict)
                    if updated.get('enabled') is True:
                        if is_deployable_changed(old_route, updated) or is_old_route_unhealthy(old_route):
                            actual_nodes = extract_route_nodes(updated) or new_req_nodes or old_nodes
                            orch.enqueue_auto_apply(
                                rid, str(updated.get('name') or route_input['name']), actual_nodes, session_token=''
                            )
                            queued_apply = True
                    else:
                        orch.cancel_pending_apply(rid, clear_error=True)

                # Wait outside reserve() lock
                apply_meta = {'auto_apply': 'queued' if queued_apply else 'skipped'}
                latest_route = updated
                if queued_apply and wait_apply:
                    apply_meta.update(self._wait_orchestrator_apply_outside_lock(rid, timeout_sec=30.0))
                    gst, gdata = self._forwarder_loopback('GET', f'/api/routes/{rid}', session_token=tok)
                    if gst == 200 and isinstance(gdata, dict):
                        latest_route = gdata

                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_route_manage',
                        node_id=None, target_name=str(route_input['name']),
                        detail=f"更新转发链路 #{rid} → {route_input['target']}",
                    )
                return {'ok': True, 'action': 'update', 'route': latest_route, **apply_meta}

            if action == 'delete':
                if args.get('confirm') is not True:
                    raise ToolError('删除转发链路必须显式传入 confirm=true', code='confirm_required')
                orch.schedule_async_delete(old_route, session_token='')
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_route_manage',
                        node_id=None, target_name=old_name, detail=f'异步秒删转发链路 #{rid}',
                    )
                return {'ok': True, 'action': 'delete', 'deleted_route_id': rid, 'async_scheduled': True}

            if action in ('apply', 'start', 'stop', 'verify'):
                if action == 'apply':
                    piggyback = orch.join_or_prepare_manual_apply(rid)
                    if piggyback is not None:
                        if not piggyback.done.wait(timeout=RESERVATION_WAIT_TIMEOUT):
                            raise ReservationTimeoutError('同节点前序转发任务仍在执行中，请稍后重试')
                        self._forwarder_expect_ok(
                            piggyback.status, piggyback.payload, ok_codes=(200, 207), action_label='下发转发链路'
                        )
                        return {'ok': True, 'action': 'apply', 'status': piggyback.status, 'result': piggyback.payload}
                elif action in ('stop', 'start'):
                    orch.cancel_pending_apply(rid, clear_error=(action == 'stop'))

                node_ids = extract_route_nodes(old_route)
                with orch.reserve(node_ids, all_nodes=not bool(node_ids)):
                    if orch.is_deleting(rid):
                        raise ToolError(f'链路 #{rid} 已删除', code='route_not_found')
                    ast_code, a_data = self._forwarder_loopback(
                        'POST', f'/api/routes/{rid}/{action}', {}, session_token=tok, timeout=90.0
                    )
                    if action in ('apply', 'start') and ast_code in (200, 207):
                        orch.record_manual_apply_outcome(rid, ast_code, a_data)
                    elif action == 'stop' and ast_code == 200:
                        orch.cancel_pending_apply(rid, clear_error=True)
                    self._forwarder_expect_ok(ast_code, a_data, ok_codes=(200, 207), action_label=f'链路 {action}')

                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_route_manage',
                        node_id=None, target_name=old_name, detail=f'执行链路动作 {action} (#{rid})',
                    )
                return {'ok': True, 'action': action, 'route_id': rid, 'status': ast_code, 'result': a_data}

        raise ToolError(f'不支持的操作：{action}', code='invalid_params')

    def _tool_forwarder_singbox_manage(self, args: dict[str, Any], token_row: dict[str, Any]) -> dict[str, Any]:
        action = args['action']

        with self.server.connection() as c:
            _fb, p2f, _f2p, _by_id = self._forwarder_inventory_maps(c)

        with self._forwarder_session() as tok:
            if action == 'create':
                forwarder_nid = args.get('forwarder_node_id')
                if forwarder_nid is None and args.get('node_id') is not None:
                    forwarder_nid = p2f.get(int(args['node_id']))
                    if forwarder_nid is None:
                        raise ToolError(f"探针机器 #{args['node_id']} 尚未绑定转发服务节点", code='forwarder_unlinked')
                if type(forwarder_nid) is not int:
                    raise ToolError('create 需提供 node_id 或 forwarder_node_id', code='invalid_params')
                name = (args.get('name') or '').strip()
                protocol = (args.get('protocol') or '').strip()
                if not name or not protocol:
                    raise ToolError('create 需提供 name 与 protocol', code='invalid_params')
                quota_bytes = (
                    int(round(float(args['quota_gb']) * (1024**3)))
                    if args.get('quota_gb') is not None
                    else int(args.get('quota_bytes', 0))
                )
                payload = {
                    'node_id': int(forwarder_nid),
                    'name': name,
                    'protocol': protocol,
                    'port': int(args.get('port', 0)),
                    'quota_bytes': quota_bytes,
                    'cipher': str(args.get('cipher', '')),
                    'access_days': int(args.get('access_days', 0)),
                    'expires_at': args.get('expires_at') or None,
                    'upload_limit_mbps': int(args.get('upload_limit_mbps', 0)),
                    'download_limit_mbps': int(args.get('download_limit_mbps', 0)),
                }
                st, created = self._forwarder_loopback('POST', '/api/singbox/users', payload, session_token=tok, timeout=60.0)
                self._forwarder_expect_ok(st, created, ok_codes=(200, 201), action_label='创建 sing-box 代理节点')
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_singbox_manage',
                        node_id=None, target_name=name, detail=f'部署 {protocol} 代理节点（机器 #{forwarder_nid}）',
                    )
                return {'ok': True, 'action': 'create', 'user': created}

            uid_arg = args.get('user_id')
            if type(uid_arg) is not int:
                raise ToolError(f'{action} 需提供整数 user_id', code='invalid_params')
            uid = int(uid_arg)

            if action == 'delete':
                if args.get('confirm') is not True:
                    raise ToolError('删除 sing-box 代理节点必须显式传入 confirm=true', code='confirm_required')
                st, res = self._forwarder_loopback('DELETE', f'/api/singbox/users/{uid}', session_token=tok, timeout=45.0)
                self._forwarder_expect_ok(st, res, ok_codes=(200, 204), action_label='删除代理节点')
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_singbox_manage',
                        node_id=None, target_name=f'代理节点 #{uid}', detail='删除 sing-box 节点',
                    )
                return {'ok': True, 'action': 'delete', 'deleted_user_id': uid}

            if action == 'update':
                lst, raw_users = self._forwarder_loopback('GET', '/api/singbox/users', session_token=tok)
                self._forwarder_expect_ok(lst, raw_users, ok_codes=(200,), action_label='读取代理节点列表')
                old_u = next(
                    (u for u in (raw_users or ()) if isinstance(u, dict) and u.get('id') == uid),
                    None,
                )
                if old_u is None:
                    raise ToolError(f'代理节点不存在（user_id={uid}）', code='user_not_found')
                next_quota = int(old_u.get('base_quota_bytes') or 0)
                if 'quota_gb' in args and args['quota_gb'] is not None:
                    next_quota = int(round(float(args['quota_gb']) * (1024**3)))
                elif 'quota_bytes' in args and args['quota_bytes'] is not None:
                    next_quota = int(args['quota_bytes'])

                old_up_mbps = int(round(int(old_u.get('upload_limit_bps') or 0) / 125000)) if old_u.get('upload_limit_bps') else 0
                old_down_mbps = int(round(int(old_u.get('download_limit_bps') or 0) / 125000)) if old_u.get('download_limit_bps') else 0
                upd_payload = {
                    'name': (args.get('name') or str(old_u.get('name') or '')).strip(),
                    'quota_bytes': next_quota,
                    'period_days': int(args.get('period_days') or old_u.get('period_days') or 30),
                    'expires_at': args.get('expires_at', old_u.get('expires_at') or ''),
                    'enabled': bool(args['enabled']) if 'enabled' in args else bool(old_u.get('enabled', True)),
                    'upload_limit_mbps': int(args.get('upload_limit_mbps', old_up_mbps)),
                    'download_limit_mbps': int(args.get('download_limit_mbps', old_down_mbps)),
                }
                st, res = self._forwarder_loopback('PUT', f'/api/singbox/users/{uid}', upd_payload, session_token=tok, timeout=45.0)
                self._forwarder_expect_ok(st, res, ok_codes=(200,), action_label='更新代理节点')
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_singbox_manage',
                        node_id=None, target_name=str(upd_payload['name']), detail=f'修改代理节点 #{uid}',
                    )
                return {'ok': True, 'action': 'update', 'user_id': uid, 'result': res}

            if action == 'change_port':
                port = args.get('port')
                if type(port) is not int or not (1 <= port <= 65535):
                    raise ToolError('change_port 需提供 1–65535 的整数 port', code='invalid_params')
                st, res = self._forwarder_loopback(
                    'PUT', f'/api/singbox/users/{uid}/port', {'port': port}, session_token=tok, timeout=45.0
                )
                self._forwarder_expect_ok(st, res, ok_codes=(200,), action_label='更换代理节点端口')
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_singbox_manage',
                        node_id=None, target_name=f'代理节点 #{uid}', detail=f'更换监听端口 → {port}',
                    )
                return {'ok': True, 'action': 'change_port', 'user_id': uid, 'result': res}

            if action in ('start', 'stop', 'reset_traffic'):
                ep = 'reset' if action == 'reset_traffic' else action
                st, res = self._forwarder_loopback(
                    'POST', f'/api/singbox/users/{uid}/{ep}', {}, session_token=tok, timeout=45.0
                )
                self._forwarder_expect_ok(st, res, ok_codes=(200,), action_label=f'代理节点 {action}')
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_singbox_manage',
                        node_id=None, target_name=f'代理节点 #{uid}', detail=f'执行 {action}',
                    )
                return {'ok': True, 'action': action, 'user_id': uid, 'result': res}

            if action == 'top_up':
                add_bytes = (
                    int(round(float(args['quota_gb']) * (1024**3)))
                    if args.get('quota_gb') is not None
                    else int(args.get('quota_bytes') or 0)
                )
                if add_bytes <= 0:
                    raise ToolError('top_up 需通过 quota_gb 或 quota_bytes 指定大于 0 的流量包大小', code='invalid_params')
                st, res = self._forwarder_loopback(
                    'POST', f'/api/singbox/users/{uid}/top-up', {'bytes': add_bytes}, session_token=tok
                )
                self._forwarder_expect_ok(st, res, ok_codes=(200,), action_label='代理节点流量加包')
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_singbox_manage',
                        node_id=None, target_name=f'代理节点 #{uid}',
                        detail=f'流量加包 +{format_bytes_human(add_bytes)}',
                    )
                return {'ok': True, 'action': 'top_up', 'user_id': uid, 'added_bytes': add_bytes}

            if action == 'set_expiry':
                exp = args.get('expires_at')
                if not isinstance(exp, str):
                    raise ToolError('set_expiry 需提供 expires_at（RFC3339 时间字符串或空串清除）', code='invalid_params')
                st, res = self._forwarder_loopback(
                    'POST', f'/api/singbox/users/{uid}/expiry', {'expires_at': exp}, session_token=tok
                )
                self._forwarder_expect_ok(st, res, ok_codes=(200,), action_label='设置代理节点到期时间')
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_singbox_manage',
                        node_id=None, target_name=f'代理节点 #{uid}', detail=f'设置到期时间 {exp or "不过期"}',
                    )
                return {'ok': True, 'action': 'set_expiry', 'user_id': uid, 'expires_at': exp}

        raise ToolError(f'不支持的操作：{action}', code='invalid_params')

    def _tool_forwarder_subscription_manage(self, args: dict[str, Any], token_row: dict[str, Any]) -> dict[str, Any]:
        action = args['action']
        sub_origin = self._subscription_base_url()

        with self._forwarder_session() as tok:
            if action == 'create':
                name = (args.get('name') or '').strip()
                user_ids = args.get('user_ids')
                if not name or not isinstance(user_ids, list) or not user_ids:
                    raise ToolError('创建订阅需提供 name 与非空 user_ids 数组', code='invalid_params')
                st, data = self._forwarder_loopback(
                    'POST', '/api/subscriptions', {'name': name, 'user_ids': user_ids}, session_token=tok
                )
                self._forwarder_expect_ok(st, data, ok_codes=(200, 201), action_label='创建客户端订阅')
                stok = str(data.get('token') or '') if isinstance(data, dict) else ''
                sub_url = f'{sub_origin}/sub/{stok}' if stok else ''
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_subscription_manage',
                        node_id=None, target_name=name, detail=f'创建订阅（含 {len(user_ids)} 个节点）',
                    )
                return {
                    'ok': True,
                    'action': 'create',
                    'subscription': data.get('subscription') if isinstance(data, dict) else data,
                    'subscription_url': sub_url,
                }

            sid_arg = args.get('subscription_id')
            if type(sid_arg) is not int:
                raise ToolError(f'{action} 需提供整数 subscription_id', code='invalid_params')
            sid = int(sid_arg)

            if action == 'update':
                patch: dict[str, Any] = {}
                if 'name' in args and args['name'] is not None:
                    patch['name'] = str(args['name']).strip()
                if 'user_ids' in args and args['user_ids'] is not None:
                    patch['user_ids'] = args['user_ids']
                if 'info_nodes' in args and args['info_nodes'] is not None:
                    patch['info_nodes'] = bool(args['info_nodes'])
                if not patch:
                    raise ToolError('update 至少需提供 name、user_ids 或 info_nodes 之一', code='invalid_params')
                st, data = self._forwarder_loopback('PATCH', f'/api/subscriptions/{sid}', patch, session_token=tok)
                self._forwarder_expect_ok(st, data, ok_codes=(200,), action_label='更新订阅')
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_subscription_manage',
                        node_id=None, target_name=str(patch.get('name') or f'订阅 #{sid}'),
                        detail=f'更新订阅 #{sid}',
                    )
                return {'ok': True, 'action': 'update', 'subscription': data}

            if action == 'reset_token':
                st, data = self._forwarder_loopback(
                    'POST', f'/api/subscriptions/{sid}/reset-token', {}, session_token=tok
                )
                self._forwarder_expect_ok(st, data, ok_codes=(200,), action_label='重置订阅链接令牌')
                stok = str(data.get('token') or '') if isinstance(data, dict) else ''
                sub_url = f'{sub_origin}/sub/{stok}' if stok else ''
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_subscription_manage',
                        node_id=None, target_name=f'订阅 #{sid}', detail='重置订阅分享短链 Token',
                    )
                return {'ok': True, 'action': 'reset_token', 'subscription_id': sid, 'subscription_url': sub_url}

            if action == 'delete':
                if args.get('confirm') is not True:
                    raise ToolError('删除订阅必须显式传入 confirm=true', code='confirm_required')
                st, data = self._forwarder_loopback('DELETE', f'/api/subscriptions/{sid}', session_token=tok)
                self._forwarder_expect_ok(st, data, ok_codes=(200, 204), action_label='删除客户端订阅')
                with self.server.connection() as c:
                    c.execute('BEGIN IMMEDIATE')
                    self._record_write_audit(
                        c, token_row=token_row, tool_name='hop_forwarder_subscription_manage',
                        node_id=None, target_name=f'订阅 #{sid}', detail='删除订阅',
                    )
                return {'ok': True, 'action': 'delete', 'deleted_subscription_id': sid}

        raise ToolError(f'不支持的操作：{action}', code='invalid_params')
