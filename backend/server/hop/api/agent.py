"""What the agents on the machines call."""
from __future__ import annotations

import json
import math
import re
import time

from hop.accounts import TOKEN_RE, digest, secret
from hop.api.request import Request, valid_or_400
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
from hop.monitoring.traffic_ledger import serialize_tests_config, serialize_traffic_config, validate_traffic_config
from hop.nodes.fields import geo_value, hardware_value, public_ips_value, telemetry_value, text
from hop.nodes.sorting import next_node_sort_order
from hop.nodes.view import save_node_report
from hop.schema import next_node_id


def _live_path(target: dict, family: str) -> tuple[str, ...]:
    """Where a reading belongs in a machine's live latencies; empty when the pages do not show it live."""
    category = target['category']
    if category == 'cn':
        return category, target['region'], target['carrier'], family
    if category == 'intl':
        return category, target['region'] or target['name'], family
    return (category, str(target['id'])) if category == 'custom' else ()


def _with_readings(live: dict, readings: list[tuple[dict, dict]]) -> dict:
    """A copy of a machine's live latencies with newer readings in place; the old one may be in use elsewhere."""
    live = dict(live)
    for target, item in readings:
        path = _live_path(target, item['family'])
        if not path:
            continue
        branch = live
        for key in path[:-1]:
            branch[key] = dict(branch.get(key) or {})
            branch = branch[key]
        previous = branch.get(path[-1]) or {}
        if item['measured_at'] < previous.get('at', 0):
            continue
        ms, loss = None, 100
        if item['status'] == 'ok' and item['rtt_ms'] < 1000:
            ms, loss = round(item['rtt_ms'], 2), round(item['lost'] * 100 / item['sent'])
        custom = path[0] == 'custom'
        branch[path[-1]] = {
            'last_ms': ms if ms is not None or custom else previous.get('last_ms'),
            'pulse_ms': ms, 'loss': loss, 'status': item['status'], 'at': item['measured_at'],
            **({'family': item['family']} if custom else {}),
        }
    return live


class AgentApi(Request):
    def _agent_node(self, c, agent, columns='id'):
        row=c.execute(f'SELECT {columns} FROM nodes WHERE agent_hash=?',(agent,)).fetchone()
        if not row: raise Problem(401,'此机器的凭据无效或已撤销')
        return row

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
                preset=json.loads(qrow['preset_json'] or '{}')
                traffic, _ = validate_traffic_config(preset.get('traffic_config'))
                node_id=next_node_id(c)
                c.execute(
                    "INSERT INTO nodes(id,name,provider,location,specs,price,expires_at,auto_renew,renew_cycle,group_name,group_manual,auto_publish,agent_hash,hostname,sort_order,traffic_config_json,tests_config_json) VALUES (?,?,?,?,'',?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        node_id, preset.get('name') or hostname[:100] or '新接入节点',
                        *(preset.get(key, '') for key in ('provider', 'location', 'price', 'expires_at')),
                        preset.get('auto_renew', False), preset.get('renew_cycle', ''),
                        preset.get('group_name', ''), bool(preset.get('group_name')),
                        qrow['auto_publish'], digest(new), hostname or None, next_node_sort_order(c),
                        serialize_traffic_config(traffic), serialize_tests_config(preset.get('tests_config')),
                    ),
                )
                key = digest(token)
                c.execute('UPDATE forwarder_pending_tickets SET monitor_node_id=? WHERE ticket_key=?', (node_id, key))
                c.execute('UPDATE forwarder_ssh_deployments SET monitor_node_id=? WHERE ticket_key=?', (node_id, key))
                deployment = c.execute('SELECT forwarder_node_id FROM forwarder_ssh_deployments WHERE ticket_key=?',
                                       (key,)).fetchone()
                if deployment and deployment[0]:
                    link_forwarder_node(c, node_id, deployment[0])
            if old:
                for table in (
                    'telemetry_history', 'node_reports', 'route_traces', 'route_changes',
                    'speed_samples', 'benchmark_samples', 'scheduled_tasks',
                ):
                    c.execute(f'DELETE FROM {table} WHERE node_id=?',(node_id,))
                delete_node_samples(c, node_id)
                c.execute("DELETE FROM alert_states WHERE state_key IN (?,?,?) OR state_key LIKE ?",(f'node_online:{node_id}',f'expiry:{node_id}',f'route:{node_id}',f'block:{node_id}:%'))
                self.server.forget_node(node_id)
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
        families=valid_or_400(validate_block_report,body)
        now=int(time.time())
        with self.transaction() as c:
            nid=self._agent_node(c,agent)['id']
            replace_node_block_checks(c, nid, families, now)
            evaluate_block_alerts(c, self.server.alert_dispatcher, nid, families, now)
        self.server.record_task_run('block', nid, now)
        self.server.invalidate_public_nodes()
        return self.reply(200,{'ok':True,'families':[{'family':f['family'],'kind':f['kind'],'label':f['label']} for f in families]})

    @route('POST', '/api/agent/forward-enroll')
    def agent_forward_enroll(self):
        agent=self.bearer(); body=self.body(32768)
        with self.server.connection() as c:
            nid=self._agent_node(c,agent)['id']
        tok=str(body.get('token') or '').strip()[:160]
        ok_flag=body.get('ok') is True
        exit_code=body.get('exit_code') if type(body.get('exit_code')) is int else -1
        detail=str(body.get('detail') or '').strip()[:400]
        with self.server.live_lock:
            task=self.server.forward_enroll_tasks.get(nid)
            if task and (not tok or task.get('token') == tok):
                task['status']='completed' if ok_flag else 'failed'
                task['detail']=detail if ok_flag else detail or f'转发安装脚本返回退出码 {exit_code}'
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
        agent=self.bearer(); body=self.body(32768)
        raw_items=body.get('results')
        if not isinstance(raw_items,list) or not raw_items or len(raw_items)>16:
            raise Problem(400,'peer probe results 格式错误')
        now_epoch=int(time.time())
        with self.server.connection() as c:
            nid=self._agent_node(c,agent)['id']
            pub_ids={r['id'] for r in c.execute('SELECT id FROM nodes WHERE published=1').fetchall()}
        cleaned=[]
        for it in raw_items:
            if not isinstance(it,dict):
                raise Problem(400,'单条 peer probe 结果格式错误')
            dst_id=it.get('dst_id')
            fam=it.get('family')
            st=it.get('status')
            if type(dst_id) is not int or dst_id==nid or dst_id not in pub_ids:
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
            method,error,probe_id=(v if isinstance(v,str) else '' for v in map(it.get,('method','error','probe_id')))
            cleaned.append({
                'probe_id':probe_id[:32],'dst_id':dst_id,'family':fam,'status':st,'rtt_ms':rtt,'loss_pct':loss,
                'method':method if method in ('icmp','tcp') else '','error':error.strip()[:80],
            })
        accepted=self.server.record_peer_probe_results(nid, cleaned, now_epoch)
        if accepted and nid in pub_ids:
            public_results = []
            for item in cleaned:
                # Agent error strings can contain either address family or a hostname.
                error = item['error'] if item['error'] in ('', 'timeout', '目标地址无效', '地址族不匹配', '连接超时') else '测量失败'
                pid = item['probe_id'] if re.fullmatch(r'[\w-]{1,32}', item['probe_id']) else ''
                public_results.append(dict(item, error=error, probe_id=pid))
            self.server.sse.emit('public', 'peer_probe', {
                'src_id': nid, 'at': now_epoch, 'results': public_results,
            })
        return self.reply(200,{'ok':True,'accepted':accepted})

    @route('POST', '/api/agent/bgp')
    def agent_bgp(self):
        agent=self.bearer(); body=self.body(262144)
        family=body.get('family')
        data=valid_or_400(normalize_bgp_report,body.get('report'),family)
        now=int(time.time())
        with self.transaction() as c:
            nid=self._agent_node(c,agent)['id']
            save_node_report(c,nid,'bgp',family,data)
        self.server.record_task_run('bgp', nid, now)
        self.server.invalidate_public_nodes(clear_reports=True)
        return self.reply(200,{'ok':True,'family':family,'origins':len(data['origins']),'paths':len(data['paths'])})

    @route('POST', '/api/agent/benchmarks')
    def agent_benchmarks(self):
        agent=self.bearer(); body=self.body(65536)
        now=int(time.time())
        measured_at, payload = valid_or_400(normalize_benchmark_payload, body, now)
        with self.transaction() as c:
            nid=self._agent_node(c,agent)['id']
            day, _ = record_benchmark_sample(c, nid, measured_at, payload, now)
        self.server.record_task_run('benchmark', nid, measured_at)
        return self.reply(200,{'ok':True,'day':day,'measured_at':measured_at})

    @route('POST', '/api/agent/ipquality')
    def agent_ipquality(self):
        agent=self.bearer(); body=self.body(140000)
        family=body.get('family')
        data=valid_or_400(normalize_ipquality,body.get('report'),family)
        now=int(time.time())
        if data['measured_at']>now+300: raise Problem(400,'检测时间超出当前时间')
        with self.transaction() as c:
            nid=self._agent_node(c,agent)['id']
            save_node_report(c,nid,'ipquality',family,data)
        self.server.record_task_run('ipquality', nid, now)
        self.server.invalidate_public_nodes(clear_reports=True)
        return self.reply(200,{'ok':True,'family':family,'measured_at':data['measured_at']})

    @route('POST', '/api/agent/speedtests')
    def agent_speedtests(self):
        agent=self.bearer(); body=self.body(262144)
        now=int(time.time())
        round_at, family, items = valid_or_400(validate_speed_batch, body, now)
        with self.transaction() as c:
            nid=self._agent_node(c,agent)['id']
            for it in items:
                c.execute(
                    'INSERT INTO speed_samples(node_id,round_at,family,target_name,region,carrier,direction,status,avg_mbps,max_mbps,tcp_rtt_ms,retrans_pkt,per_sec_json,measured_at) '
                    'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) '
                    'ON CONFLICT(node_id,round_at,family,target_name,direction) DO UPDATE SET '
                    'status=excluded.status,avg_mbps=excluded.avg_mbps,max_mbps=excluded.max_mbps,'
                    'tcp_rtt_ms=excluded.tcp_rtt_ms,retrans_pkt=excluded.retrans_pkt,'
                    'per_sec_json=excluded.per_sec_json,measured_at=excluded.measured_at',
                    (
                        nid, round_at, family, it['target_name'], it['region'], it['carrier'],
                        it['direction'], it['status'], it['avg_mbps'], it['max_mbps'],
                        it['tcp_rtt_ms'], it['retrans_pkt'],
                        json.dumps(it['per_sec'], ensure_ascii=False, allow_nan=False),
                        it['measured_at'],
                    ),
                )
            prune_speed_rounds(c, nid, family, now)
        self.server.record_task_run('speedtest', nid, round_at)
        return self.reply(200,{'ok':True,'accepted':len(items),'round_at':round_at})

    @route('POST', '/api/agent/observations')
    def agent_observations(self):
        agent=self.bearer(); body=self.body(262144)
        now=int(time.time())
        with self.transaction() as c:
            node=self._agent_node(c,agent,'id,published')
            nid=node['id']
            valid={r['id']:dict(r) for r in c.execute(
                'SELECT t.id,t.name,t.category,t.region,t.carrier,t.trace_enabled,t.protocol,t.interval_sec '
                'FROM observation_targets t WHERE t.enabled=1 '
                'AND (t.peer_node_id IS NULL OR t.peer_node_id!=?) '
                "AND (t.category!='custom' OR EXISTS(SELECT 1 FROM target_nodes tn WHERE tn.target_id=t.id AND tn.node_id=?))",
                (nid, nid),
            )}
            latencies,traces=valid_or_400(validate_observation_batch,body,valid,now)
            readings=[(valid[item['target_id']],item) for item in latencies if item['status']!='unavailable']
            cn=load_cn_latency_display(c)
            fast_lines=cn['items'] if nid in cn['node_ids'] else ()
            for target,item in readings:
                interval=60
                if target['category']=='custom':
                    interval=target['interval_sec'] or 60
                elif target['category']=='cn' and target['region']+target['carrier'] in fast_lines:
                    interval=cn['interval_sec']
                step=next((s for s in (5,10,15,30) if interval<=s),OBS_BUCKET_SECONDS)
                c.execute(
                    'INSERT INTO latency_samples(node_id,target_id,family,bucket,measured_at,status,rtt_ms,sent,lost) '
                    'VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(node_id,target_id,family,bucket) DO UPDATE SET '
                    'measured_at=excluded.measured_at,status=excluded.status,rtt_ms=excluded.rtt_ms,'
                    'sent=excluded.sent,lost=excluded.lost',
                    (nid, item['target_id'], item['family'], item['measured_at']//step*step,
                     *(item[key] for key in ('measured_at','status','rtt_ms','sent','lost'))),
                )
            route_events=[]
            for tr in traces:
                route_events.extend(record_route_trace(c, nid, valid[tr['target_id']], tr))
            if route_events:
                evaluate_route_alerts(c, self.server.alert_dispatcher, nid, route_events, now)
        if traces:
            self.server.record_task_run('route', nid, now)
        first_of_kind=False
        if readings:
            with self.server.live_lock:
                for key in [k for k in self.server.latency_cache if k[0]==nid]:
                    del self.server.latency_cache[key]
                live=_with_readings(self.server.live_latencies.get(nid) or {}, readings)
                if live:
                    self.server.live_latencies[nid]=live
                cached=self.server.network_summary_cache
                if cached:
                    # A line the pages have not shown yet must not wait for the cached summaries to expire.
                    summary=cached[3][0].get(nid) or {}
                    first_of_kind=any(live.get(kind) and not summary.get(kind) for kind in ('cn','intl','custom'))
        if readings or traces:
            self.server.bump_obs_version(invalidate=first_of_kind)
            if readings and node['published']:
                self.server.sse.emit('public', 'latency', {'node_id': nid, 'at': now, 'live_latency': live})
            self.server.admin_event('observations_done', nid)
        return self.reply(200,{'ok':True,'accepted_latencies':len(latencies),'accepted_traces':len(traces)})
