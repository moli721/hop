"""Admin: machines."""
from __future__ import annotations

import json
import logging
import re
import time
from contextlib import nullcontext
from urllib.parse import parse_qs, urlsplit

from hop.accounts import TOKEN_RE, digest, secret
from hop.api.request import Request
from hop.api.routes import route
from hop.audit import audit
from hop.checks.block import query_block_summaries
from hop.checks.route_settings import load_route_config, save_route_config
from hop.checks.tasks import bump_node_trigger
from hop.errors import Problem
from hop.forwarding.bridge import ForwarderBridgeError, build_unified_install_command
from hop.forwarding.nodes import (
    create_forwarder_asset, forwarder_admin_data, validate_forwarder_enroll_config,
    validate_forwarder_node_update,
)
from hop.heartbeats import BUCKET_SECONDS, HISTORY_SECONDS
from hop.monitoring.latency_rollup import enqueue_latency_purge
from hop.monitoring.latency_settings import load_cn_latency_display, save_cn_latency_display
from hop.monitoring.traffic_ledger import (
    apply_cycle_used_target, parse_tests_config, parse_traffic_config, query_daily_traffic_ledger,
    serialize_tests_config, serialize_traffic_config, validate_tests_config, validate_traffic_config,
)
from hop.nodes.agents import REGISTER_SECONDS, parse_semver
from hop.nodes.enrollment import build_monitor_install_shell, enrollment_preset, store_enrollment
from hop.nodes.fields import auto_group_from_geo, node_fields, telemetry_data, text
from hop.nodes.overview import prune_overview_latency_for_target
from hop.nodes.renewal import validate_auto_renew, validate_expires_at, validate_renew_cycle
from hop.nodes.sorting import (
    load_node_sort_config, next_node_sort_order, save_node_sort_config, sort_node_rows,
    validate_node_sort_payload,
)
from hop.nodes.view import node_json
from hop.schema import next_node_id


class NodesApi(Request):
    @route('GET', '/api/admin/nodes')
    def admin_nodes(self) -> None:
        """Join forwarder only to the admin projection, outside the public snapshot cache."""
        fb, links, _ = self._forwarder_inventory()
        adj_forwarder_nodes = self.app.forwarder_orchestrator.adjust_node_route_counts(fb['nodes'])
        enabled = self.app.forwarder_bridge.enabled
        by_id = {n['id']: forwarder_admin_data(n) for n in adj_forwarder_nodes}
        linked_ids = set(links.values())
        with self.app.connection() as c:
            rows, sort_cfg, traffic, quotas, _ = self.app._node_snapshot(c, admin=True, ordered=True)
            blocks = query_block_summaries(c, [r['id'] for r in rows], public=False) if rows else {}
        nodes = []
        for row in rows:
            nid = row['id']
            fid = links.get(nid)
            if fid:
                with self.app.live_lock:
                    self.app.forward_enroll_tasks.pop(nid, None)
                info = {**by_id.get(fid, {}), 'linked': True, 'forwarder_node_id': fid}
            else:
                info = {'linked': False}
                with self.app.live_lock:
                    ft = self.app.forward_enroll_tasks.get(nid)
                    if ft:
                        info['auto_attach'] = {
                            'status': ft.get('status', ''),
                            'detail': ft.get('detail', ''),
                            'trigger_at': ft.get('trigger_at', 0),
                            'upgrading_agent': bool(ft.get('upgrading_agent')),
                        }
            nodes.append(node_json(row, True, traffic_summary=traffic.get(nid), block_summary=blocks.get(nid),
                                   latest_agent_version=self.app.latest_agent_version,
                                   traffic_quota=quotas.get(nid), forwarder_info=info if enabled else None))
        return self.reply(200, {
            'nodes': nodes, 'node_sort': sort_cfg, 'public_url': self.app.public_url,
            'latest_agent_version': self.app.latest_agent_version, 'forwarder_enabled': enabled,
            'forwarder_online': fb['online'], 'forwarder_public_url': fb.get('public_url', ''),
            'forwarder_nodes': [{'id': n['id'], 'name': n['name'], 'status': n.get('status', '')}
                           for n in adj_forwarder_nodes],
            'forwarder_unlinked_nodes': [n for fid, n in by_id.items() if fid not in linked_ids],
        })

    @route('POST', '/api/admin/enrollments')
    def add_enrollment(self):
        ebody=self.body(); now=int(time.time()); token=secret(); deadline=now+REGISTER_SECONDS
        bridge = self.app.forwarder_bridge
        mode = ebody.get('access_mode') or ('full' if bridge.enabled else 'probe_only')
        if mode not in ('probe_only', 'full', 'forward_only'):
            raise Problem(400, '无效的接入模式')
        if mode != 'probe_only' and not self.app.forwarder_bridge.enabled:
            raise Problem(400, '转发服务桥接未启用')
        auto_pub=ebody.get('auto_publish', True)
        if type(auto_pub) is not bool: raise Problem(400,'auto_publish 格式错误')
        preset = enrollment_preset(ebody)
        ticket = warning = None
        if mode == 'forward_only':
            if not preset['name']:
                raise Problem(400, '请填写机器名称')
            cfg = validate_forwarder_enroll_config(ebody.get('forwarder_config'))
            ticket = self._forwarder_ticket(preset['name'], cfg, auto=False)
            with self.server.connection() as c:
                nid = create_forwarder_asset(c, preset)
            self.server.node_changed()
            return self.reply(200, {'access_mode': mode, 'node_id': nid, 'forwarder_ticket': ticket,
                                    'combined_command': ticket['command'], 'expires_at': deadline,
                                    'public_url': self.server.public_url})
        if mode == 'full':
            with self.server.connection() as c:
                if c.execute('SELECT count(*) FROM quick_enrollments WHERE expires>?', (now,)).fetchone()[0] >= 256:
                    raise Problem(429, '未使用的接入命令已达上限，旧命令 15 分钟后自动失效，请稍后再生成')
            cfg = validate_forwarder_enroll_config(ebody.get('forwarder_config'), allow_auto=True)
            try:
                ticket = self._forwarder_ticket(preset['name'], cfg)
            except ForwarderBridgeError as exc:
                if exc.status != 502 or cfg != validate_forwarder_enroll_config({}, allow_auto=True):
                    raise
                warning = str(exc)
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            store_enrollment(c, token, now, deadline, auto_pub, preset)
            if ticket:
                c.execute('INSERT INTO forwarder_pending_tickets(ticket_key,forwarder_token,monitor_node_id,created_at) '
                          'VALUES (?,?,NULL,?)', (digest(token), ticket['token'], now))
        result = {'token': token, 'expires_at': deadline, 'public_url': self.server.public_url,
                  'auto_publish': auto_pub, 'preset': preset}
        if warning:
            result.update(access_mode='probe_only', forwarder_warning=warning)
        if ticket is not None:
            monitor_cmd = build_monitor_install_shell(self.server.public_url, token)
            result.update(access_mode=mode, forwarder_ticket=ticket,
                          combined_command=build_unified_install_command(ticket['command'], monitor_cmd))
        return self.reply(200, result)

    @route('POST', '/api/admin/enrollments/preset')
    def change_enrollment_preset(self):
        ebody=self.body(); now=int(time.time()); token=ebody.get('token')
        if not isinstance(token,str) or not TOKEN_RE.fullmatch(token): raise Problem(400,'接入令牌格式无效')
        auto_pub=ebody.get('auto_publish', True)
        if type(auto_pub) is not bool: raise Problem(400,'auto_publish 格式错误')
        preset = enrollment_preset(ebody)
        preset_blob=json.dumps(preset,ensure_ascii=False) if any(preset.values()) else None
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            cur=c.execute('UPDATE quick_enrollments SET auto_publish=?, preset_json=? WHERE hash=? AND expires>?',(1 if auto_pub else 0,preset_blob,digest(token),now))
            if cur.rowcount==0: raise Problem(404,'接入令牌已使用或已过期，请重新生成命令')
            pending = c.execute('SELECT forwarder_token FROM forwarder_pending_tickets WHERE ticket_key=?',
                                (digest(token),)).fetchone()
            bridge = self.app.forwarder_bridge
            if pending and bridge.enabled:
                cfg = validate_forwarder_enroll_config(ebody.get('forwarder_config'), allow_auto=True)
        if pending and bridge.enabled:
            try:
                bridge.update_enroll_ticket(pending[0], {'name': preset['name'], **cfg})
            except ForwarderBridgeError as exc:
                if exc.status != 404:
                    raise
        return self.reply(200,{'ok':True,'auto_publish':auto_pub,'preset':preset})

    @route('GET', '/api/admin/nodes/{id}/history')
    def node_history(self, node_id):
        with self.server.connection() as c:
            i=int(node_id)
            if not c.execute('SELECT 1 FROM nodes WHERE id=?',(i,)).fetchone(): raise Problem(404,'机器不存在')
            samples=[dict(seen_at=r['seen_at'],uptime_seconds=r['uptime_seconds'],ipv6_configured=r['ipv6_configured'],**telemetry_data(r)) for r in c.execute('SELECT h.seen_at,h.uptime_seconds,h.ipv6_configured,t.metrics_json,t.management_probe_json FROM heartbeats h LEFT JOIN telemetry_history t ON h.node_id=t.node_id AND h.bucket=t.bucket WHERE h.node_id=? AND h.bucket>=? ORDER BY h.bucket DESC LIMIT 120',(i,int(time.time())-HISTORY_SECONDS))]
        for s in samples:
            if s['ipv6_configured'] is not None: s['ipv6_configured']=bool(s['ipv6_configured'])
        return self.reply(200,{'samples':samples})

    @route('GET', '/api/admin/traffic/daily')
    def daily_traffic(self):
        qs=parse_qs(urlsplit(self.path).query)
        raw_days=(qs.get('days') or ['180'])[0]
        try:
            days_val=int(raw_days)
        except ValueError:
            raise Problem(400,'days 参数需为整数') from None
        raw_nid=(qs.get('node_id') or [''])[0].strip()
        nid_val: int | None = None
        if raw_nid:
            if not re.fullmatch(r'[1-9]\d{0,14}', raw_nid):
                raise Problem(400,'node_id 参数格式无效')
            nid_val = int(raw_nid)
        with self.server.connection() as c:
            if nid_val is not None and not c.execute('SELECT 1 FROM nodes WHERE id=?', (nid_val,)).fetchone():
                raise Problem(404,'机器不存在')
            ledger=query_daily_traffic_ledger(c, days=days_val, node_id=nid_val)
        return self.reply(200, ledger)

    @route('GET', '/api/admin/overview')
    def admin_overview(self):
        now=int(time.time())
        window_sec=300
        cutoff=now-window_sec
        with self.server.connection() as c:
            node_ids=[r['id'] for r in c.execute('SELECT id FROM nodes ORDER BY id').fetchall()]
        bandwidth={}
        live_total_pts=0
        with self.server.live_lock:
            for nid in node_ids:
                pts=[]
                for p in self.server.live_telemetry.get(nid,()):
                    at=p.get('metrics_at') or p.get('seen_at') or 0
                    if at<cutoff:
                        continue
                    m=p.get('metrics')
                    if not isinstance(m,dict):
                        continue
                    rx=m.get('rx_bytes_per_second')
                    tx=m.get('tx_bytes_per_second')
                    if not (isinstance(rx,(int,float)) and rx>=0) and not (isinstance(tx,(int,float)) and tx>=0):
                        continue
                    pts.append([int(at),round(float(rx),1) if isinstance(rx,(int,float)) and rx>=0 else 0.0,round(float(tx),1) if isinstance(tx,(int,float)) and tx>=0 else 0.0])
                if pts:
                    bandwidth[str(nid)]=pts
                    live_total_pts+=len(pts)
        used_fallback=False
        if live_total_pts<2 and node_ids:
            fb_window=3600
            fb_cutoff=now-fb_window
            with self.server.connection() as c:
                placeholders=','.join('?' for _ in node_ids)
                hrows=c.execute(
                    f'SELECT node_id, bucket, metrics_at, metrics_json FROM telemetry_history '
                    f'WHERE node_id IN ({placeholders}) AND bucket >= ? AND metrics_json IS NOT NULL '
                    f'ORDER BY node_id, bucket',
                    (*node_ids, fb_cutoff),
                ).fetchall()
            fb_bw={}
            for r in hrows:
                try:
                    m=json.loads(r['metrics_json'])
                except ValueError:
                    continue
                if not isinstance(m,dict):
                    continue
                rx=m.get('rx_bytes_per_second')
                tx=m.get('tx_bytes_per_second')
                if not (isinstance(rx,(int,float)) and rx>=0) and not (isinstance(tx,(int,float)) and tx>=0):
                    continue
                at=int(r['metrics_at'] or r['bucket'])
                fb_bw.setdefault(str(r['node_id']),[]).append([at,round(float(rx),1) if isinstance(rx,(int,float)) and rx>=0 else 0.0,round(float(tx),1) if isinstance(tx,(int,float)) and tx>=0 else 0.0])
            if fb_bw:
                for k,v in fb_bw.items():
                    merged=sorted({pt[0]:pt for pt in (v+bandwidth.get(k,[]))}.values(),key=lambda x:x[0])
                    bandwidth[k]=merged
                window_sec=fb_window
                used_fallback=True
        return self.reply(200,{'now':now,'window_seconds':window_sec,'step_seconds':BUCKET_SECONDS if used_fallback else 5,'source':'history' if used_fallback else 'live','bandwidth':bandwidth})

    @route('POST', '/api/admin/nodes/sort')
    def sort_nodes(self):
        body=self.body(65536)
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            cur_cfg=load_node_sort_config(c)
            cfg, req_order=validate_node_sort_payload(body, cur_cfg)
            all_rows=c.execute('SELECT * FROM nodes ORDER BY id').fetchall()
            final_order: list[int] = []
            if cfg['mode']=='manual':
                baseline=sort_node_rows(all_rows, cur_cfg)
                existing={int(r['id']) for r in all_rows}
                if req_order is not None:
                    seen_ids: set[int] = set()
                    for nid in req_order:
                        if nid in existing and nid not in seen_ids:
                            seen_ids.add(nid)
                            final_order.append(nid)
                    for r in baseline:
                        nid=int(r['id'])
                        if nid not in seen_ids:
                            seen_ids.add(nid)
                            final_order.append(nid)
                    for idx, nid in enumerate(final_order, start=1):
                        c.execute('UPDATE nodes SET sort_order=? WHERE id=?', (idx, nid))
                else:
                    has_unassigned=any(int(r['sort_order'] or 0)<=0 for r in all_rows)
                    if has_unassigned:
                        final_order=[int(r['id']) for r in baseline]
                        for idx, nid in enumerate(final_order, start=1):
                            c.execute('UPDATE nodes SET sort_order=? WHERE id=?', (idx, nid))
                    else:
                        final_order=[int(r['id']) for r in sort_node_rows(all_rows, cfg)]
            else:
                final_order=[int(r['id']) for r in sort_node_rows(all_rows, cfg)]
            save_node_sort_config(c, cfg)
            audit(c, 'node_sort')
            forwarder_ids = []
            if self.app.forwarder_bridge.enabled:
                links = dict(c.execute('SELECT monitor_node_id,forwarder_node_id FROM forwarder_node_links'))
                forwarder_ids = [links[nid] for nid in final_order if nid in links]
        self.server.invalidate_public_nodes()
        self.server.node_changed()
        if forwarder_ids:
            try:
                self.app.forwarder_bridge.reorder_nodes(forwarder_ids)
            except ForwarderBridgeError as exc:
                logging.warning('forwarder reorder unavailable (HTTP %s)', exc.status)
        return self.reply(200, {'ok': True, 'node_sort': cfg, 'order': final_order})

    @route('POST', '/api/admin/nodes/upgrade-agent')
    def upgrade_agents(self):
        body=self.body(32768) if int(self.headers.get('Content-Length') or '0')>0 else {}
        raw_ids=body.get('node_ids')
        if raw_ids is not None:
            if not isinstance(raw_ids,list) or len(raw_ids)>500 or any(type(x) is not int or x<1 for x in raw_ids):
                raise Problem(400,'目标机器 ID 列表格式错误')
            req_ids=list(dict.fromkeys(raw_ids))
        else:
            req_ids=[]
        now_ts=int(time.time())
        latest_ver=self.server.latest_agent_version or ''
        latest_tup=parse_semver(latest_ver) if latest_ver else (0,0,0)
        with self.server.connection() as c:
            if req_ids:
                ph=','.join('?' for _ in req_ids)
                rows=c.execute(f'SELECT id,name,agent_hash,agent_version,last_seen FROM nodes WHERE id IN ({ph}) ORDER BY id',(*req_ids,)).fetchall()
            else:
                rows=c.execute('SELECT id,name,agent_hash,agent_version,last_seen FROM nodes WHERE agent_hash IS NOT NULL ORDER BY id').fetchall()
            queued_ids=[]
            ota_ready_ids=[]
            legacy_ids=[]
            already_latest_ids=[]
            for r in rows:
                if not r['agent_hash']:
                    continue
                av=r['agent_version'] or ''
                av_tup=parse_semver(av) if av else (0,0,0)
                if latest_tup>(0,0,0) and av_tup>=latest_tup:
                    already_latest_ids.append(int(r['id']))
                    continue
                nid=int(r['id'])
                queued_ids.append(nid)
                if av_tup>=(2,10,0):
                    ota_ready_ids.append(nid)
                else:
                    legacy_ids.append(nid)
            if queued_ids:
                c.execute('BEGIN IMMEDIATE')
                if not req_ids:
                    c.execute(
                        "INSERT INTO app_settings(key,value) VALUES('agent.ota_global_trigger',?) "
                        'ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                        (str(now_ts),),
                    )
                audit(c,'agent_upgrade_trigger',None,detail=f'远程升级 {len(queued_ids)} 台机器 → v{latest_ver}')
        if queued_ids:
            with self.server.live_lock:
                for nid in queued_ids:
                    bump_node_trigger(self.server.agent_upgrade_triggers, nid, now_ts)
                self.server.settings_version += 1
        return self.reply(200,{
            'ok': True,
            'latest_agent_version': latest_ver,
            'queued_ids': queued_ids,
            'ota_ready_ids': ota_ready_ids,
            'legacy_ids': legacy_ids,
            'already_latest_ids': already_latest_ids,
        })

    @route('POST', '/api/admin/nodes/batch')
    def change_nodes(self):
        body=self.body(32768)
        raw_ids=body.get('node_ids')
        if not isinstance(raw_ids,list) or not 1<=len(raw_ids)<=500 or any(type(x) is not int or x<1 for x in raw_ids):
            raise Problem(400,'请选择 1–500 台有效机器')
        nids=list(dict.fromkeys(raw_ids))
        b_action=body.get('action')
        if b_action not in ('publish','unpublish','group'):
            raise Problem(400,'不支持的批量操作类型')
        ph=','.join('?' for _ in nids)
        with self.server.node_mutation() as (c, prepare):
            prepare(*nids)
            found={r['id']:r for r in c.execute(f'SELECT id,agent_hash,last_seen,geo_json,location FROM nodes WHERE id IN ({ph})',(*nids,)).fetchall()}
            if not found: raise Problem(404,'选中的机器均不存在')
            updated=0; skipped=0
            if b_action=='publish':
                for nid in nids:
                    row=found.get(nid)
                    if not row: continue
                    if not (row['agent_hash'] and row['last_seen']):
                        skipped+=1
                        continue
                    c.execute('UPDATE nodes SET published=1,auto_publish=0 WHERE id=?',(nid,))
                    updated+=1
            elif b_action=='unpublish':
                for nid in nids:
                    if nid not in found: continue
                    c.execute('UPDATE nodes SET published=0,auto_publish=0 WHERE id=?',(nid,))
                    updated+=1
            elif b_action=='group':
                grp=text(body,'group_name',80)
                manual=1 if grp else 0
                for nid in nids:
                    row=found.get(nid)
                    if not row: continue
                    next_grp=grp
                    if not next_grp and row['geo_json']:
                        try: next_grp=auto_group_from_geo(json.loads(row['geo_json']), row['location'] or '')
                        except Exception: next_grp=''
                    c.execute('UPDATE nodes SET group_name=?,group_manual=? WHERE id=?',(next_grp,manual,nid))
                    updated+=1
            b_det = f'影响 {updated} 台机器'
            if b_action == 'group':
                b_det += f' · 分组「{grp}」' if grp else ' · 自动归组'
            elif skipped:
                b_det += f'（跳过 {skipped} 台）'
            audit(c, f'batch_{b_action}', detail=b_det)
        self.server.bump_obs_version(invalidate=True)
        self.server.node_changed()
        return self.reply(200,{'ok':True,'action':b_action,'updated':updated,'skipped':skipped})

    @route('POST', '/api/admin/nodes')
    def add_node(self):
        cbody=self.body()
        fields=node_fields(cbody)
        exp_val=validate_expires_at(cbody.get('expires_at',''))
        ar_val=validate_auto_renew(cbody.get('auto_renew',False))
        rc_val=validate_renew_cycle(cbody.get('renew_cycle',''))
        if not exp_val or exp_val=='permanent':
            ar_val=False; rc_val=''
        elif not ar_val:
            rc_val=''
        try:
            c_tr_cfg, c_target_used = validate_traffic_config(cbody.get('traffic_config'))
            c_ts_cfg = validate_tests_config(cbody.get('tests_config'))
        except ValueError as e:
            raise Problem(400, str(e)) from None
        if c_target_used is not None and int(c_tr_cfg['limit_bytes']) > 0:
            c_tr_cfg = apply_cycle_used_target(None, None, c_tr_cfg, exp_val, c_target_used)
        with self.server.connection() as c:
            i=next_node_id(c)
            next_ord=next_node_sort_order(c)
            c.execute('INSERT INTO nodes(id,name,provider,location,specs,price,expires_at,auto_renew,renew_cycle,group_name,group_manual,sort_order,traffic_config_json,tests_config_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(i,*fields[:5],exp_val,1 if ar_val else 0,rc_val,fields[5],1 if fields[5] else 0,next_ord,serialize_traffic_config(c_tr_cfg),serialize_tests_config(c_ts_cfg)))
            audit(c,'create',i,target_name=fields[0],detail=' · '.join(x for x in (fields[1],fields[2],fields[4]) if x))
        self.server.admin_event('node_changed', i)
        return self.reply(201,{'id':i})

    @route('POST', '/api/admin/nodes/{id}/(edit|publish|enrollment|revoke|delete)')
    def change_node(self, node_id, action):
        i, action=int(node_id),action; body=self.body(65536 if action == 'edit' else 8192)
        result={'ok':True}
        bridge = self.app.forwarder_bridge
        link = validated_forwarder = None
        guard = self._forwarder_delete_guard(i, body) if action == 'delete' and bridge.enabled else nullcontext()
        with guard, self.server.node_mutation() as (c, prepare):
            prepare(i)
            row=c.execute('SELECT * FROM nodes WHERE id=?',(i,)).fetchone()
            if row is None: raise Problem(404,'机器不存在')
            if action=='edit':
                if 'group_name' not in body:
                    body['group_name']=row['group_name']
                    manual_flag=row['group_manual']
                else:
                    manual_flag=1 if text(body,'group_name',80) else 0
                nf=node_fields(body)
                if bridge.enabled:
                    link = c.execute('SELECT forwarder_node_id,sync_name FROM forwarder_node_links '
                                     'WHERE monitor_node_id=?', (i,)).fetchone()
                    if link and 'forwarder_config' in body:
                        validated_forwarder = validate_forwarder_node_update(body['forwarder_config'])
                exp_val=validate_expires_at(body.get('expires_at')) if 'expires_at' in body else row['expires_at']
                ar_val=validate_auto_renew(body.get('auto_renew')) if 'auto_renew' in body else bool(row['auto_renew'])
                rc_val=validate_renew_cycle(body.get('renew_cycle')) if 'renew_cycle' in body else (row['renew_cycle'] or '')
                if not exp_val or exp_val=='permanent':
                    ar_val=False; rc_val=''
                elif not ar_val:
                    rc_val=''
                if not nf[5] and not manual_flag and row['geo_json']:
                    try:
                        auto_grp=auto_group_from_geo(json.loads(row['geo_json']), nf[2])
                    except Exception:
                        auto_grp=''
                    if auto_grp: nf[5]=auto_grp
                cur_tr_cfg = parse_traffic_config(row['traffic_config_json'])
                cur_ts_cfg = parse_tests_config(row['tests_config_json'])
                target_used_bytes: int | None = None
                try:
                    if 'traffic_config' in body:
                        next_tr_cfg, target_used_bytes = validate_traffic_config(body.get('traffic_config'), cur_tr_cfg)
                    else:
                        next_tr_cfg = cur_tr_cfg
                    if 'tests_config' in body:
                        next_ts_cfg = validate_tests_config(body.get('tests_config'), cur_ts_cfg)
                    else:
                        next_ts_cfg = cur_ts_cfg
                except ValueError as e:
                    raise Problem(400, str(e)) from None
                if target_used_bytes is not None:
                    next_tr_cfg = apply_cycle_used_target(c, i, next_tr_cfg, exp_val, target_used_bytes)
                if 'traffic_config' in body:
                    c.execute("DELETE FROM alert_states WHERE state_key=?", (f'traffic:{i}',))
                c.execute('UPDATE nodes SET name=?,provider=?,location=?,specs=?,price=?,expires_at=?,auto_renew=?,renew_cycle=?,group_name=?,group_manual=?,traffic_config_json=?,tests_config_json=? WHERE id=?',(*nf[:5],exp_val,1 if ar_val else 0,rc_val,nf[5],manual_flag,serialize_traffic_config(next_tr_cfg),serialize_tests_config(next_ts_cfg),i))
                with self.server.live_lock:
                    self.server.traffic_cache = None
                    self.server.admin_traffic_cache = None
            elif action=='publish':
                published=body.get('published')
                if type(published) is not bool: raise Problem(400,'published 格式错误')
                if published and not (row['agent_hash'] and row['last_seen']): raise Problem(409,'收到 Agent 首次心跳后才可发布')
                c.execute('UPDATE nodes SET published=?,auto_publish=0 WHERE id=?',(published,i))
            elif action=='enrollment':
                token=secret(); deadline=int(time.time())+REGISTER_SECONDS
                c.execute('UPDATE nodes SET enroll_hash=?,enroll_expires=? WHERE id=?',(digest(token),deadline,i))
                result.update(token=token,expires_at=deadline,public_url=self.server.public_url)
                if bridge.enabled:
                    link = c.execute('SELECT forwarder_node_id FROM forwarder_node_links WHERE monitor_node_id=?',
                                     (i,)).fetchone()
            elif action=='revoke':
                c.execute('UPDATE nodes SET agent_hash=NULL,enroll_hash=NULL,enroll_expires=NULL WHERE id=?',(i,))
                c.execute("DELETE FROM alert_states WHERE state_key=?",(f'node_online:{i}',))
            elif action=='delete':
                if body.get('confirm') is not True: raise Problem(400,'需要确认删除')
                c.execute('DELETE FROM heartbeats WHERE node_id=?',(i,))
                c.execute('DELETE FROM telemetry_history WHERE node_id=?',(i,))
                c.execute('DELETE FROM node_traffic_daily WHERE node_id=?',(i,))
                c.execute('DELETE FROM node_reports WHERE node_id=?',(i,))
                enqueue_latency_purge(c, 'node', i)
                c.execute('DELETE FROM route_traces WHERE node_id=?',(i,))
                c.execute('DELETE FROM route_changes WHERE node_id=?',(i,))
                c.execute('DELETE FROM speed_samples WHERE node_id=?',(i,))
                c.execute('DELETE FROM benchmark_samples WHERE node_id=?',(i,))
                c.execute('DELETE FROM scheduled_tasks WHERE node_id=?',(i,))
                c.execute('DELETE FROM block_checks WHERE node_id=?',(i,))
                c.execute('DELETE FROM target_nodes WHERE node_id=?',(i,))
                c.execute("DELETE FROM alert_states WHERE state_key IN (?,?,?,?) OR state_key LIKE ?",(f'node_online:{i}',f'expiry:{i}',f'route:{i}',f'traffic:{i}',f'block:{i}:%'))
                peer_tids = [int(r['id']) for r in c.execute('SELECT id FROM observation_targets WHERE peer_node_id=?',(i,)).fetchall()]
                if peer_tids:
                    peer_ph = ','.join('?' for _ in peer_tids)
                    for ptid in peer_tids:
                        enqueue_latency_purge(c, 'target', ptid)
                    c.execute(f'DELETE FROM route_traces WHERE target_id IN ({peer_ph})',(*peer_tids,))
                    c.execute(f'DELETE FROM route_changes WHERE target_id IN ({peer_ph})',(*peer_tids,))
                    c.execute(f'DELETE FROM observation_targets WHERE id IN ({peer_ph})',(*peer_tids,))
                    for ptid in peer_tids:
                        prune_overview_latency_for_target(c, ptid, keep_node_ids=set())
                c.execute('DELETE FROM forwarder_node_links WHERE monitor_node_id=?', (i,))
                c.execute('DELETE FROM forwarder_manual_unlinks WHERE monitor_node_id=?', (i,))
                c.execute('DELETE FROM forwarder_pending_tickets WHERE monitor_node_id=?', (i,))
                c.execute('DELETE FROM forwarder_ssh_deployments WHERE monitor_node_id=?', (i,))
                cn_cur = load_cn_latency_display(c)
                rt_cur = load_route_config(c)
                c.execute('DELETE FROM nodes WHERE id=?',(i,))
                if i in set(cn_cur['node_ids']):
                    cn_cur['node_ids'] = [x for x in cn_cur['node_ids'] if x != i]
                    save_cn_latency_display(c, cn_cur)
                if i in set(rt_cur['node_ids']):  # type: ignore[arg-type]
                    rt_cur['node_ids'] = [x for x in rt_cur['node_ids'] if x != i]  # type: ignore[union-attr]
                    save_route_config(c, rt_cur)
                with self.server.live_lock:
                    self.server.live_telemetry.pop(i,None)
                    self.server.live_latencies.pop(i,None)
                    self.server.speed_triggers.pop(i,None)
                    self.server.ipquality_triggers.pop(i,None)
                    self.server.benchmark_triggers.pop(i,None)
                    self.server.bgp_triggers.pop(i,None)
                    self.server.route_triggers.pop(i,None)
                    self.server.route_trigger_opts.pop(i,None)
                    self.server.block_triggers.pop(i,None)
                    self.server.agent_upgrade_triggers.pop(i,None)
                    self.server.forward_enroll_tasks.pop(i,None)
                    self.server.traffic_cache = None
                    self.server.admin_traffic_cache = None
                self.server.clear_node_peer_state(i)
                self.server.clear_node_task_runs(i)
            snap_name = nf[0] if action == 'edit' else row['name']
            snap_det = ''
            if action == 'edit':
                snap_det = ' · '.join(x for x in (nf[1], nf[2], nf[4], exp_val) if x)
            elif action == 'delete':
                snap_det = ' · '.join(x for x in (row['provider'], row['location']) if x)
            audit(c, ('unpublish' if action=='publish' and not body['published'] else action), i, target_name=snap_name, detail=snap_det)
        if action == 'delete':
            self.server.wake_latency_purge()
        if action in ('publish','delete','revoke'):
            self.server.bump_obs_version(invalidate=True)
        elif action=='edit':
            self.server.invalidate_public_nodes()
            if link:
                try:
                    if validated_forwarder:
                        bridge.update_node(link[0], {'name': nf[0], **validated_forwarder})
                    elif link['sync_name'] and nf[0] != row['name']:
                        bridge.rename_node(link[0], nf[0])
                except ForwarderBridgeError as exc:
                    warning = str(exc)
                    if validated_forwarder and validated_forwarder['secret']:
                        warning = warning.replace(validated_forwarder['secret'], '[已隐藏]')
                    result['forwarder_warning'] = warning
        elif action == 'enrollment' and link:
            try:
                ft = bridge.create_reenroll_ticket(link[0])
                command = ft.get('command')
                if not isinstance(command, str) or not command.strip() or len(command.splitlines()) != 1:
                    raise ForwarderBridgeError(502, '转发服务未返回有效的重装命令')
                monitor_cmd = build_monitor_install_shell(self.server.public_url, token) + ' --reinstall'
                result.update(forwarder_ticket=ft, combined_command=build_unified_install_command(command, monitor_cmd))
            except ForwarderBridgeError as exc:
                result['forwarder_warning'] = str(exc)
        if action != 'enrollment':
            self.server.node_changed(i)
        return self.reply(200,result)
