"""What the agents on the machines call."""
from __future__ import annotations

import json
import math
import re
import time

from hop.accounts import TOKEN_RE, digest, secret
from hop.api.request import Request
from hop.api.routes import route
from hop.audit import audit
from hop.catalogs.speed import prune_speed_rounds, validate_speed_batch
from hop.checks.benchmark import normalize_benchmark_payload, record_benchmark_sample
from hop.checks.bgp import normalize_bgp_report
from hop.checks.block import replace_node_block_checks, validate_block_report
from hop.checks.ipquality import normalize_ipquality
from hop.errors import Problem
from hop.forwarding.nodes import link_forwarder_node
from hop.heartbeats import OBS_BUCKET_SECONDS
from hop.monitoring.alerts import evaluate_block_alerts, evaluate_route_alerts
from hop.monitoring.latency_rollup import delete_node_samples
from hop.monitoring.latency_settings import load_cn_latency_display
from hop.monitoring.observations import record_route_trace, validate_observation_batch
from hop.monitoring.traffic_ledger import (
    serialize_tests_config, serialize_traffic_config, validate_tests_config, validate_traffic_config,
)
from hop.nodes.fields import geo_value, hardware_value, public_ips_value, telemetry_value, text
from hop.nodes.renewal import validate_auto_renew, validate_expires_at, validate_renew_cycle
from hop.nodes.sorting import next_node_sort_order
from hop.schema import next_node_id


class AgentApi(Request):
    @route('POST', '/api/agent/enroll')
    def agent_enroll(self):
        body=self.body(); token=body.get('token')
        if not isinstance(token,str) or not TOKEN_RE.fullmatch(token): raise Problem(401,'注册令牌无效或已过期')
        now=int(time.time()); new=secret()
        with self.server.node_mutation() as (c, prepare):
            old=c.execute('SELECT id FROM nodes WHERE enroll_hash=? AND enroll_expires>?',(digest(token),now)).fetchone()
            if old:
                node_id=old['id']
                prepare(node_id)
                c.execute('UPDATE nodes SET agent_hash=?,enroll_hash=NULL,enroll_expires=NULL,last_seen=NULL,hostname=NULL,os=NULL,agent_version=NULL,uptime_seconds=NULL,ipv6_configured=NULL,hardware_json=NULL,geo_json=NULL,metrics_json=NULL,metrics_at=NULL,management_probe_json=NULL,management_probe_at=NULL,public_ipv4=NULL,public_ipv6=NULL,public_ip_at=NULL,net_rx_cursor=NULL,net_tx_cursor=NULL,net_cursor_at=NULL WHERE id=?',(digest(new),node_id))
            else:
                qrow=c.execute('SELECT auto_publish,preset_json FROM quick_enrollments WHERE hash=? AND expires>?',(digest(token),now)).fetchone()
                if not qrow: raise Problem(401,'注册令牌无效或已过期')
                c.execute('DELETE FROM quick_enrollments WHERE hash=?',(digest(token),))
                hostname=text(body,'hostname',253)
                preset={}
                if qrow['preset_json']:
                    try:
                        raw_p=json.loads(qrow['preset_json'])
                        if isinstance(raw_p,dict): preset=raw_p
                    except Exception:
                        preset={}
                p_name=(preset.get('name') or '').strip()[:100]
                p_provider=(preset.get('provider') or '').strip()[:100]
                p_location=(preset.get('location') or '').strip()[:100]
                p_price=(preset.get('price') or '').strip()[:70]
                p_group=(preset.get('group_name') or '').strip()[:80]
                try:
                    p_expires=validate_expires_at(preset.get('expires_at', ''))
                except Problem:
                    p_expires=''
                try:
                    p_auto_renew=validate_auto_renew(preset.get('auto_renew', False)) if (p_expires and p_expires!='permanent') else False
                except Problem:
                    p_auto_renew=False
                try:
                    p_renew_cycle=validate_renew_cycle(preset.get('renew_cycle', '')) if p_auto_renew else ''
                except Problem:
                    p_renew_cycle=''
                try:
                    p_tr_cfg, _ = validate_traffic_config(preset.get('traffic_config'))
                except ValueError:
                    p_tr_cfg = None
                try:
                    p_ts_cfg = validate_tests_config(preset.get('tests_config'))
                except ValueError:
                    p_ts_cfg = None
                node_id=next_node_id(c)
                next_ord=next_node_sort_order(c)
                c.execute(
                    "INSERT INTO nodes(id,name,provider,location,specs,price,expires_at,auto_renew,renew_cycle,group_name,group_manual,auto_publish,agent_hash,hostname,sort_order,traffic_config_json,tests_config_json) VALUES (?,?,?,?,'',?,?,?,?,?,?,?,?,?,?,?,?)",
                    (node_id, p_name or hostname[:100] or '新接入节点', p_provider, p_location, p_price, p_expires, 1 if p_auto_renew else 0, p_renew_cycle, p_group, 1 if p_group else 0, 1 if qrow['auto_publish'] else 0, digest(new), hostname or None, next_ord, serialize_traffic_config(p_tr_cfg), serialize_tests_config(p_ts_cfg))
                )
                key = digest(token)
                c.execute('UPDATE forwarder_pending_tickets SET monitor_node_id=? WHERE ticket_key=?', (node_id, key))
                c.execute('UPDATE forwarder_ssh_deployments SET monitor_node_id=? WHERE ticket_key=?', (node_id, key))
                deployment = c.execute('SELECT forwarder_node_id FROM forwarder_ssh_deployments WHERE ticket_key=?',
                                       (key,)).fetchone()
                if deployment and deployment[0]:
                    link_forwarder_node(c, node_id, deployment[0])
            if old:
                c.execute('DELETE FROM telemetry_history WHERE node_id=?',(node_id,))
                c.execute('DELETE FROM node_reports WHERE node_id=?',(node_id,))
                delete_node_samples(c, node_id)
                c.execute('DELETE FROM route_traces WHERE node_id=?',(node_id,))
                c.execute('DELETE FROM route_changes WHERE node_id=?',(node_id,))
                c.execute('DELETE FROM speed_samples WHERE node_id=?',(node_id,))
                c.execute('DELETE FROM benchmark_samples WHERE node_id=?',(node_id,))
                c.execute('DELETE FROM scheduled_tasks WHERE node_id=?',(node_id,))
                c.execute("DELETE FROM alert_states WHERE state_key IN (?,?,?) OR state_key LIKE ?",(f'node_online:{node_id}',f'expiry:{node_id}',f'route:{node_id}',f'block:{node_id}:%'))
                with self.server.live_lock:
                    self.server.live_telemetry.pop(node_id,None)
                    self.server.live_latencies.pop(node_id,None)
                    self.server.speed_triggers.pop(node_id,None)
                    self.server.ipquality_triggers.pop(node_id,None)
                    self.server.benchmark_triggers.pop(node_id,None)
                    self.server.bgp_triggers.pop(node_id,None)
                    self.server.route_triggers.pop(node_id,None)
                    self.server.route_trigger_opts.pop(node_id,None)
                    self.server.agent_upgrade_triggers.pop(node_id,None)
                    self.server.forward_enroll_tasks.pop(node_id,None)
                self.server.clear_node_peer_state(node_id)
                self.server.clear_node_task_runs(node_id)
                self.server.invalidate_public_nodes(clear_reports=True, clear_routes=node_id)
            audit(c,'agent_enrolled',node_id,detail='重装替换凭据' if old else '首次一键接入')
        self.server.admin_event('agent_enrolled', node_id)
        if old:
            self.server.invalidate_event('nodes', node_id)
        return self.reply(200,{'id':node_id,'token':new})

    @route('POST', '/api/agent/heartbeat')
    def agent_heartbeat(self):
        agent=self.bearer(); body=self.body()
        uptime=body.get('uptime_seconds'); ipv6=body.get('ipv6_configured')
        if uptime is not None and (type(uptime) is not int or not 0<=uptime<=10**12): raise Problem(400,'uptime_seconds 格式错误')
        if ipv6 is not None and type(ipv6) is not bool: raise Problem(400,'ipv6_configured 格式错误')
        hw=hardware_value(body); geo=geo_value(body); metrics,probe=telemetry_value(body)
        public_ips = public_ips_value(body, allow_loopback=self.server.public_url.startswith('http://'))
        host_val = text(body, 'hostname', 253) if 'hostname' in body else None
        os_val = text(body, 'os', 150) if 'os' in body else None
        ver_val = text(body, 'agent_version', 32) if 'agent_version' in body else None
        fields = (host_val, os_val, ver_val, uptime, ipv6)
        return self.reply(200, self.server.heartbeat(agent, body, fields, hw, geo, metrics, probe, public_ips))

    @route('POST', '/api/agent/block-check')
    def agent_block_check(self):
        agent=self.bearer(); body=self.body(65536)
        try: families=validate_block_report(body)
        except ValueError as e: raise Problem(400,str(e)) from None
        now=int(time.time())
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute('SELECT id FROM nodes WHERE agent_hash=?',(agent,)).fetchone()
            if not row: raise Problem(401,'此机器的凭据无效或已撤销')
            replace_node_block_checks(c, row['id'], families, now)
            evaluate_block_alerts(c, self.server.alert_dispatcher, row['id'], families, now)
        self.server.record_task_run('block', row['id'], now)
        self.server.invalidate_public_nodes()
        return self.reply(200,{'ok':True,'families':[{'family':f['family'],'kind':f['kind'],'label':f['label']} for f in families]})

    @route('POST', '/api/agent/forward-enroll')
    def agent_forward_enroll(self):
        agent=self.bearer(); body=self.body(32768)
        with self.server.connection() as c:
            row=c.execute('SELECT id, name FROM nodes WHERE agent_hash=?',(agent,)).fetchone()
            if not row: raise Problem(401,'此机器的凭据无效或已撤销')
        nid=int(row['id'])
        tok=str(body.get('token') or '').strip()[:160]
        ok_flag=body.get('ok') is True
        exit_code=body.get('exit_code') if type(body.get('exit_code')) is int else -1
        raw_detail=str(body.get('detail') or '').strip()[:400]
        with self.server.live_lock:
            cur_ft=self.server.forward_enroll_tasks.get(nid)
            if cur_ft and (not tok or cur_ft.get('token') == tok):
                if ok_flag:
                    cur_ft['status'] = 'completed'
                    cur_ft['detail'] = raw_detail
                else:
                    cur_ft['status'] = 'failed'
                    cur_ft['detail'] = raw_detail or f'转发安装脚本返回退出码 {exit_code}'
        self.server.settings_changed()
        linked_now = False
        if ok_flag and self.server.forwarder_bridge.enabled:
            _, links_after, _ = self._forwarder_inventory()
            linked_now = nid in links_after
            if linked_now:
                with self.server.live_lock:
                    self.server.forward_enroll_tasks.pop(nid, None)
            self.server.node_changed(nid)
        else:
            self.server.admin_event('forwarder_attach_failed', nid)
        return self.reply(200,{'ok':True,'linked':linked_now})

    @route('POST', '/api/agent/peer-probe')
    def agent_peer_probe(self):
        method = self.command
        agent=self.bearer(); body=self.body(32768)
        raw_items=body.get('results')
        if not isinstance(raw_items,list) or not raw_items or len(raw_items)>16:
            raise Problem(400,'peer probe results 格式错误')
        now_epoch=int(time.time())
        with self.server.connection() as c:
            row=c.execute('SELECT id FROM nodes WHERE agent_hash=?',(agent,)).fetchone()
            if not row: raise Problem(401,'此机器的凭据无效或已撤销')
            pub_ids={r['id'] for r in c.execute('SELECT id FROM nodes WHERE published=1').fetchall()}
        cleaned=[]
        for it in raw_items:
            if not isinstance(it,dict):
                raise Problem(400,'单条 peer probe 结果格式错误')
            dst_id=it.get('dst_id')
            fam=it.get('family')
            st=it.get('status')
            if type(dst_id) is not int or dst_id<1 or dst_id==row['id'] or dst_id not in pub_ids:
                continue
            if fam not in ('ipv4','ipv6') or st not in ('ok','failed'):
                raise Problem(400,'peer probe 参数无效')
            rtt=it.get('rtt_ms')
            if st=='ok':
                if type(rtt) not in (int,float) or not math.isfinite(rtt) or not 0<=rtt<=10000:
                    raise Problem(400,'rtt_ms 无效')
                rtt=round(float(rtt),2)
            else:
                rtt=None
            loss=it.get('loss_pct')
            if loss is not None:
                if type(loss) not in (int,float) or not math.isfinite(loss) or not 0<=loss<=100:
                    loss=None
                else:
                    loss=round(float(loss),1)
            mth=it.get('method','')
            if mth not in ('','icmp','tcp'):
                mth=''
            err=it.get('error','')
            err=err.strip()[:80] if isinstance(err,str) else ''
            pid=it.get('probe_id','')
            pid=pid[:32] if isinstance(pid,str) else ''
            cleaned.append({'probe_id':pid,'dst_id':dst_id,'family':fam,'status':st,'rtt_ms':rtt,'loss_pct':loss,'method':mth,'error':err})
        accepted=self.server.record_peer_probe_results(row['id'], cleaned, now_epoch)
        if accepted and row['id'] in pub_ids:
            public_results = []
            for item in cleaned:
                # Agent error strings can contain either address family or a hostname.
                error = item['error'] if item['error'] in ('', 'timeout', '目标地址无效', '地址族不匹配', '连接超时') else '测量失败'
                pid = item['probe_id'] if re.fullmatch(r'[\w-]{1,32}', item['probe_id']) else ''
                public_results.append(dict(item, error=error, probe_id=pid))
            self.server.sse.emit('public', 'peer_probe', {
                'src_id': row['id'], 'at': now_epoch, 'results': public_results,
            })
        return self.reply(200,{'ok':True,'accepted':accepted})

    @route('POST', '/api/agent/bgp')
    def agent_bgp(self):
        agent=self.bearer(); body=self.body(262144)
        family=body.get('family')
        try: data=normalize_bgp_report(body.get('report'),family)
        except (ValueError,OverflowError,RecursionError) as e: raise Problem(400,str(e)[:140]) from None
        now=int(time.time())
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute('SELECT id FROM nodes WHERE agent_hash=?',(agent,)).fetchone()
            if not row: raise Problem(401,'此机器的凭据无效或已撤销')
            c.execute(
                'INSERT INTO node_reports VALUES(?,?,?,?,?) '
                'ON CONFLICT(node_id,kind,family) DO UPDATE SET collected_at=excluded.collected_at,payload=excluded.payload',
                (row['id'],'bgp',family,now,json.dumps(data,ensure_ascii=False,allow_nan=False)),
            )
        self.server.record_task_run('bgp', row['id'], now)
        self.server.invalidate_public_nodes(clear_reports=True)
        return self.reply(200,{'ok':True,'family':family,'origins':len(data['origins']),'paths':len(data['paths'])})

    @route('POST', '/api/agent/benchmarks')
    def agent_benchmarks(self):
        agent=self.bearer(); body=self.body(65536)
        now=int(time.time())
        try: measured_at, payload = normalize_benchmark_payload(body, now)
        except ValueError as e: raise Problem(400, str(e)) from None
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute('SELECT id FROM nodes WHERE agent_hash=?',(agent,)).fetchone()
            if not row: raise Problem(401,'此机器的凭据无效或已撤销')
            day, _ = record_benchmark_sample(c, row['id'], measured_at, payload, now)
        self.server.record_task_run('benchmark', row['id'], measured_at)
        return self.reply(200,{'ok':True,'day':day,'measured_at':measured_at})

    @route('POST', '/api/agent/ipquality')
    def agent_ipquality(self):
        agent=self.bearer(); body=self.body(140000)
        family=body.get('family')
        try: data=normalize_ipquality(body.get('report'),family)
        except (ValueError,OverflowError,RecursionError) as e: raise Problem(400,str(e)[:140]) from None
        now=int(time.time())
        if data['measured_at']>now+300: raise Problem(400,'检测时间超出当前时间')
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute('SELECT id FROM nodes WHERE agent_hash=?',(agent,)).fetchone()
            if not row: raise Problem(401,'此机器的凭据无效或已撤销')
            c.execute(
                'INSERT INTO node_reports VALUES(?,?,?,?,?) '
                'ON CONFLICT(node_id,kind,family) DO UPDATE SET collected_at=excluded.collected_at,payload=excluded.payload',
                (row['id'],'ipquality',family,now,json.dumps(data,ensure_ascii=False,allow_nan=False)),
            )
        self.server.record_task_run('ipquality', row['id'], now)
        self.server.invalidate_public_nodes(clear_reports=True)
        return self.reply(200,{'ok':True,'family':family,'measured_at':data['measured_at']})

    @route('POST', '/api/agent/speedtests')
    def agent_speedtests(self):
        agent=self.bearer(); body=self.body(262144)
        now=int(time.time())
        try: round_at, family, items = validate_speed_batch(body, now)
        except ValueError as e: raise Problem(400, str(e)) from None
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute('SELECT id FROM nodes WHERE agent_hash=?',(agent,)).fetchone()
            if not row: raise Problem(401,'此机器的凭据无效或已撤销')
            for it in items:
                c.execute(
                    'INSERT INTO speed_samples(node_id,round_at,family,target_name,region,carrier,direction,status,avg_mbps,max_mbps,tcp_rtt_ms,retrans_pkt,per_sec_json,measured_at) '
                    'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) '
                    'ON CONFLICT(node_id,round_at,family,target_name,direction) DO UPDATE SET '
                    'status=excluded.status,avg_mbps=excluded.avg_mbps,max_mbps=excluded.max_mbps,'
                    'tcp_rtt_ms=excluded.tcp_rtt_ms,retrans_pkt=excluded.retrans_pkt,'
                    'per_sec_json=excluded.per_sec_json,measured_at=excluded.measured_at',
                    (
                        row['id'], round_at, family, it['target_name'], it['region'], it['carrier'],
                        it['direction'], it['status'], it['avg_mbps'], it['max_mbps'],
                        it['tcp_rtt_ms'], it['retrans_pkt'],
                        json.dumps(it['per_sec'], ensure_ascii=False, allow_nan=False),
                        it['measured_at'],
                    ),
                )
            prune_speed_rounds(c, row['id'], family, now)
        self.server.record_task_run('speedtest', row['id'], round_at)
        return self.reply(200,{'ok':True,'accepted':len(items),'round_at':round_at})

    @route('POST', '/api/agent/observations')
    def agent_observations(self):
        agent=self.bearer(); body=self.body(262144)
        now=int(time.time()); bucket=now//OBS_BUCKET_SECONDS*OBS_BUCKET_SECONDS
        live_updates=[]
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute('SELECT id,published,tests_config_json FROM nodes WHERE agent_hash=?',(agent,)).fetchone()
            if not row: raise Problem(401,'此机器的凭据无效或已撤销')
            cn_cfg=load_cn_latency_display(c)
            cn_fast_iv=int(cn_cfg['interval_sec'])
            cn_fast_active=bool(cn_cfg['items']) and (int(row['id']) in set(cn_cfg['node_ids'])) and cn_fast_iv<60
            cn_fast_items=set(cn_cfg['items']) if cn_fast_active else set()
            valid={r['id']:dict(r) for r in c.execute(
                'SELECT t.id,t.name,t.category,t.region,t.carrier,t.trace_enabled,t.protocol,t.interval_sec '
                'FROM observation_targets t WHERE t.enabled=1 '
                'AND (t.peer_node_id IS NULL OR t.peer_node_id!=?) '
                "AND (t.category!='custom' OR EXISTS(SELECT 1 FROM target_nodes tn WHERE tn.target_id=t.id AND tn.node_id=?))",
                (row['id'], row['id']),
            )}
            try: latencies,traces=validate_observation_batch(body,valid,now)
            except ValueError as e: raise Problem(400,str(e)) from None
            stored_samples=0
            for item in latencies:
                if item['status']=='unavailable':
                    continue
                tgt=valid[item['target_id']]
                cat=tgt['category']
                if cat=='custom':
                    eff_iv=int(tgt.get('interval_sec') or 60)
                elif cat=='cn':
                    eff_iv=cn_fast_iv if (cn_fast_active and f"{tgt.get('region') or ''}{tgt.get('carrier') or ''}" in cn_fast_items) else 60
                else:
                    eff_iv=60
                if eff_iv<=5:
                    step=5
                elif eff_iv<=10:
                    step=10
                elif eff_iv<=15:
                    step=15
                elif eff_iv<=30:
                    step=30
                else:
                    step=OBS_BUCKET_SECONDS
                b=item['measured_at']//step*step
                c.execute('INSERT INTO latency_samples(node_id,target_id,family,bucket,measured_at,status,rtt_ms,sent,lost) VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(node_id,target_id,family,bucket) DO UPDATE SET measured_at=excluded.measured_at,status=excluded.status,rtt_ms=excluded.rtt_ms,sent=excluded.sent,lost=excluded.lost',(row['id'],item['target_id'],item['family'],b,item['measured_at'],item['status'],item['rtt_ms'],item['sent'],item['lost']))
                stored_samples+=1
                live_updates.append((tgt, item))
            route_events=[]
            for tr in traces:
                route_events.extend(record_route_trace(c, row['id'], valid[tr['target_id']], tr))
            if route_events:
                evaluate_route_alerts(c, self.server.alert_dispatcher, row['id'], route_events, now)
        if traces:
            self.server.record_task_run('route', row['id'], now)
        if stored_samples:
            with self.server.live_lock:
                for ck in [k for k in self.server.latency_cache if k[0]==row['id']]:
                    self.server.latency_cache.pop(ck, None)
                node_live=dict(self.server.live_latencies.get(row['id']) or {})
                cn_live=dict(node_live.get('cn') or {})
                ct_live=dict(node_live.get('custom') or {})
                in_live=dict(node_live.get('intl') or {})
                for tgt, item in live_updates:
                    cat=tgt['category']
                    fam=item['family']
                    at=int(item['measured_at'])
                    s_cnt=item['sent'] if type(item.get('sent')) is int and item['sent']>=1 else 1
                    ok=(item['status']=='ok' and item['rtt_ms'] is not None and float(item['rtt_ms'])<1000.0)
                    if ok:
                        ms_val=round(float(item['rtt_ms']), 2)
                        l_cnt=item['lost'] if type(item.get('lost')) is int and 0<=item['lost']<=s_cnt else 0
                        loss_val=int(round(l_cnt*100/s_cnt))
                        if loss_val>=100:
                            ok=False
                            ms_val=None
                            loss_val=100
                    else:
                        ms_val=None
                        loss_val=100
                    if cat=='cn':
                        reg=tgt['region']
                        car=tgt['carrier']
                        r_map=dict(cn_live.get(reg) or {})
                        c_map=dict(r_map.get(car) or {})
                        prev=c_map.get(fam)
                        if not prev or at>=int(prev.get('at', 0)):
                            c_map[fam]={
                                'last_ms': ms_val if ok else (prev.get('last_ms') if prev else None),
                                'pulse_ms': ms_val,
                                'loss': loss_val,
                                'status': item['status'],
                                'at': at,
                            }
                            r_map[car]=c_map
                            cn_live[reg]=r_map
                    elif cat=='custom':
                        tid_k=str(tgt['id'])
                        prev=ct_live.get(tid_k)
                        if not prev or at>=int(prev.get('at', 0)):
                            ct_live[tid_k]={
                                'last_ms': ms_val if ok else None,
                                'pulse_ms': ms_val,
                                'loss': loss_val,
                                'status': item['status'],
                                'family': fam,
                                'at': at,
                            }
                    elif cat=='intl':
                        ikey=tgt['region'] or tgt.get('name') or ''
                        if ikey:
                            i_map=dict(in_live.get(ikey) or {})
                            prev=i_map.get(fam)
                            if not prev or at>=int(prev.get('at', 0)):
                                i_map[fam]={
                                    'last_ms': ms_val if ok else (prev.get('last_ms') if prev else None),
                                    'pulse_ms': ms_val,
                                    'loss': loss_val,
                                    'status': item['status'],
                                    'at': at,
                                }
                                in_live[ikey]=i_map
                next_snap={}
                if cn_live: next_snap['cn']=cn_live
                if ct_live: next_snap['custom']=ct_live
                if in_live: next_snap['intl']=in_live
                if next_snap:
                    self.server.live_latencies[row['id']]=next_snap
                cached_sum = self.server.network_summary_cache
                node_sum = (cached_sum[3][0].get(row['id']) or {}) if cached_sum else None
                need_immediate = bool(
                    node_sum is not None and (
                        (cn_live and not node_sum.get('cn'))
                        or (in_live and not node_sum.get('intl'))
                        or (ct_live and not node_sum.get('custom'))
                    )
                )
        if stored_samples or traces:
            self.server.bump_obs_version(invalidate=bool(stored_samples and need_immediate))
            if stored_samples and row['published']:
                self.server.sse.emit('public', 'latency', {
                    'node_id': row['id'], 'at': now, 'live_latency': next_snap,
                })
            self.server.admin_event('observations_done', row['id'])
        return self.reply(200,{'ok':True,'accepted_latencies':len(latencies),'accepted_traces':len(traces)})
