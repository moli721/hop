"""Admin: machines."""
from __future__ import annotations

import json
import logging
import re
import time
from contextlib import nullcontext
from urllib.parse import parse_qs, urlsplit

from hop.accounts import TOKEN_RE, digest, secret
from hop.api.request import Request, valid_or_400
from hop.api.routes import route
from hop.audit import audit
from hop.checks.block import query_block_summaries
from hop.checks.tasks import bump_node_trigger
from hop.errors import Problem
from hop.forwarding.bridge import ForwarderBridgeError, build_unified_install_command
from hop.forwarding.nodes import (
    create_forwarder_asset, forwarder_admin_data, validate_forwarder_enroll_config,
    validate_forwarder_node_update,
)
from hop.heartbeats import BUCKET_SECONDS, HISTORY_SECONDS
from hop.monitoring.traffic_ledger import (
    apply_cycle_used_target, parse_tests_config, parse_traffic_config, query_daily_traffic_ledger,
    serialize_tests_config, serialize_traffic_config, validate_tests_config, validate_traffic_config,
)
from hop.nodes.agents import REGISTER_SECONDS, parse_semver
from hop.nodes.enrollment import (
    build_monitor_install_shell, enrollment_preset, new_node_settings, pack_preset, store_enrollment,
)
from hop.nodes.fields import auto_group_from_geo, node_fields, telemetry_data, text
from hop.nodes.removal import delete_node_records
from hop.nodes.renewal import expiry_fields
from hop.nodes.sorting import (
    load_node_sort_config, next_node_sort_order, save_node_sort_config, sort_node_rows,
    validate_node_sort_payload,
)
from hop.nodes.view import node_json
from hop.schema import next_node_id, write_setting


LIVE_WINDOW_SECONDS = 300
FALLBACK_WINDOW_SECONDS = 3600


def _bandwidth_point(at: int, metrics: dict) -> list | None:
    """[time, received, sent] in bytes per second; None when neither rate was measured."""
    rates = [metrics.get('rx_bytes_per_second'), metrics.get('tx_bytes_per_second')]
    return None if rates == [None, None] else [at, *(round(float(rate or 0), 1) for rate in rates)]


def _auto_group(row, location: str) -> str:
    return auto_group_from_geo(json.loads(row['geo_json']), location) if row['geo_json'] else ''


def _chosen_ids(ids: object, error: str) -> list[int]:
    if not isinstance(ids, list) or len(ids) > 500 or any(type(x) is not int or x < 1 for x in ids):
        raise Problem(400, error)
    return list(dict.fromkeys(ids))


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
            blocks = query_block_summaries(c, [r['id'] for r in rows], public=False)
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
        with self.transaction() as c:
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
        with self.transaction() as c:
            cur=c.execute('UPDATE quick_enrollments SET auto_publish=?, preset_json=? WHERE hash=? AND expires>?',(auto_pub,pack_preset(preset),digest(token),now))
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
        window,step,source=LIVE_WINDOW_SECONDS,5,'live'
        with self.server.connection() as c:
            node_ids=[r['id'] for r in c.execute('SELECT id FROM nodes ORDER BY id')]
        with self.server.live_lock:
            readings=[
                (nid,p.get('metrics_at') or p.get('seen_at') or 0,p.get('metrics') or {})
                for nid in node_ids for p in self.server.live_telemetry.get(nid,())
            ]
        points=[(nid,_bandwidth_point(at,metrics)) for nid,at,metrics in readings if at>=now-window]
        points=[(nid,point) for nid,point in points if point]
        if len(points)<2:
            with self.server.connection() as c:
                rows=c.execute(
                    'SELECT node_id, bucket, metrics_at, metrics_json FROM telemetry_history '
                    'WHERE node_id IN (SELECT id FROM nodes) AND bucket >= ? AND metrics_json IS NOT NULL '
                    'ORDER BY node_id, bucket',
                    (now-FALLBACK_WINDOW_SECONDS,),
                ).fetchall()
            history=[(r['node_id'],_bandwidth_point(r['metrics_at'] or r['bucket'],json.loads(r['metrics_json']))) for r in rows]
            history=[(nid,point) for nid,point in history if point]
            if history:
                # The one live reading may also be the newest stored one.
                merged={(nid,point[0]):point for nid,point in history+points}
                points=[(nid,point) for (nid,_),point in sorted(merged.items())]
                window,step,source=FALLBACK_WINDOW_SECONDS,BUCKET_SECONDS,'history'
        bandwidth={}
        for nid,point in points:
            bandwidth.setdefault(str(nid),[]).append(point)
        return self.reply(200,{
            'now':now,'window_seconds':window,'step_seconds':step,'source':source,'bandwidth':bandwidth,
        })

    @route('POST', '/api/admin/nodes/sort')
    def sort_nodes(self):
        body=self.body(65536)
        with self.transaction() as c:
            cur_cfg=load_node_sort_config(c)
            cfg, req_order=validate_node_sort_payload(body, cur_cfg)
            rows=c.execute('SELECT * FROM nodes ORDER BY id').fetchall()
            final_order=[r['id'] for r in sort_node_rows(rows, cfg)]
            if cfg['mode']=='manual' and (req_order is not None or any(not r['sort_order'] for r in rows)):
                # Machines the page did not name keep their present order, after the named ones.
                current=[r['id'] for r in sort_node_rows(rows, cur_cfg)]
                final_order=[nid for nid in dict.fromkeys((*(req_order or ()), *current)) if nid in current]
                c.executemany('UPDATE nodes SET sort_order=? WHERE id=?', enumerate(final_order, start=1))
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
        req_ids=[] if body.get('node_ids') is None else _chosen_ids(body['node_ids'],'目标机器 ID 列表格式错误')
        now_ts=int(time.time())
        latest_ver=self.server.latest_agent_version or ''
        latest=parse_semver(latest_ver)
        queued_ids,ota_ready_ids,legacy_ids,already_latest_ids=[],[],[],[]
        with self.transaction() as c:
            for r in c.execute('SELECT id,agent_version FROM nodes WHERE agent_hash IS NOT NULL ORDER BY id'):
                if req_ids and r['id'] not in req_ids:
                    continue
                version=parse_semver(r['agent_version'] or '')
                if (0,0,0)<latest<=version:
                    already_latest_ids.append(r['id'])
                    continue
                queued_ids.append(r['id'])
                (ota_ready_ids if version>=(2,10,0) else legacy_ids).append(r['id'])
            if queued_ids:
                if not req_ids:
                    write_setting(c,'agent.ota_global_trigger',str(now_ts))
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
        nids=_chosen_ids(body.get('node_ids') or None,'请选择 1–500 台有效机器')
        b_action=body.get('action')
        if b_action not in ('publish','unpublish','group'):
            raise Problem(400,'不支持的批量操作类型')
        with self.server.node_mutation() as (c, prepare):
            prepare(*nids)
            found={r['id']:r for r in c.execute('SELECT id,agent_hash,last_seen,geo_json,location FROM nodes')}
            rows=[found[nid] for nid in nids if nid in found]
            if not rows: raise Problem(404,'选中的机器均不存在')
            skipped=0
            if b_action=='group':
                grp=text(body,'group_name',80)
                c.executemany(
                    'UPDATE nodes SET group_name=?,group_manual=? WHERE id=?',
                    [(grp or _auto_group(r,r['location']),bool(grp),r['id']) for r in rows],
                )
                note=f' · 分组「{grp}」' if grp else ' · 自动归组'
            else:
                if b_action=='publish':
                    skipped=len(rows)
                    rows=[r for r in rows if r['agent_hash'] and r['last_seen']]
                    skipped-=len(rows)
                c.executemany(
                    'UPDATE nodes SET published=?,auto_publish=0 WHERE id=?',
                    [(b_action=='publish',r['id']) for r in rows],
                )
                note=f'（跳过 {skipped} 台）' if skipped else ''
            audit(c, f'batch_{b_action}', detail=f'影响 {len(rows)} 台机器{note}')
        self.server.bump_obs_version(invalidate=True)
        self.server.node_changed()
        return self.reply(200,{'ok':True,'action':b_action,'updated':len(rows),'skipped':skipped})

    @route('POST', '/api/admin/nodes')
    def add_node(self):
        cbody=self.body()
        fields=node_fields(cbody)
        settings=new_node_settings(cbody)
        with self.server.connection() as c:
            i=next_node_id(c)
            c.execute(
                'INSERT INTO nodes(id,name,provider,location,specs,price,group_name,group_manual,expires_at,auto_renew,renew_cycle,sort_order,traffic_config_json,tests_config_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (i,*fields,bool(fields[5]),*(settings[key] for key in ('expires_at','auto_renew','renew_cycle')),
                 next_node_sort_order(c),serialize_traffic_config(settings['traffic_config']),serialize_tests_config(settings['tests_config'])),
            )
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
                nf=node_fields({'group_name':row['group_name'],**body})
                manual_flag=bool(nf[5]) if 'group_name' in body else row['group_manual']
                if bridge.enabled:
                    link = c.execute('SELECT forwarder_node_id,sync_name FROM forwarder_node_links '
                                     'WHERE monitor_node_id=?', (i,)).fetchone()
                    if link and 'forwarder_config' in body:
                        validated_forwarder = validate_forwarder_node_update(body['forwarder_config'])
                expiry=expiry_fields(body,row['expires_at'],row['auto_renew'],row['renew_cycle'])
                if not nf[5] and not manual_flag:
                    nf[5]=_auto_group(row,nf[2])
                next_tr_cfg,target_used_bytes=valid_or_400(
                    validate_traffic_config,body.get('traffic_config'),parse_traffic_config(row['traffic_config_json']))
                next_ts_cfg=valid_or_400(validate_tests_config,body.get('tests_config'),parse_tests_config(row['tests_config_json']))
                if target_used_bytes is not None:
                    next_tr_cfg = apply_cycle_used_target(c, i, next_tr_cfg, expiry[0], target_used_bytes)
                if 'traffic_config' in body:
                    c.execute("DELETE FROM alert_states WHERE state_key=?", (f'traffic:{i}',))
                c.execute('UPDATE nodes SET name=?,provider=?,location=?,specs=?,price=?,expires_at=?,auto_renew=?,renew_cycle=?,group_name=?,group_manual=?,traffic_config_json=?,tests_config_json=? WHERE id=?',(*nf[:5],*expiry,nf[5],manual_flag,serialize_traffic_config(next_tr_cfg),serialize_tests_config(next_ts_cfg),i))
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
                delete_node_records(c, i)
                self.server.forget_node(i)
            name, details = row['name'], ()
            if action == 'edit':
                name, details = nf[0], (nf[1], nf[2], nf[4], expiry[0])
            elif action == 'delete':
                details = (row['provider'], row['location'])
            audit(c, 'unpublish' if action=='publish' and not body['published'] else action, i, target_name=name,
                  detail=' · '.join(x for x in details if x))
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
