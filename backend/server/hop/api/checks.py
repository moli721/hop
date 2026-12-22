"""Admin: checks, their settings and schedules."""
from __future__ import annotations

import json
import time
from urllib.parse import parse_qs, urlsplit

from hop.api.request import Request
from hop.api.routes import route
from hop.audit import audit
from hop.catalogs.speed import (
    MAX_SELECTED_SPEED_TARGETS, SPEED_CARRIERS, SPEED_PROVINCES, load_speed_config, save_speed_config,
    validate_speed_config,
)
from hop.checks.bgp import collect_bgp, public_address
from hop.checks.block import (
    block_presets, load_block_config, query_block_summaries, save_block_config, validate_block_config,
)
from hop.checks.ipquality import (
    load_ipq_config, mask_ipq_config, normalize_ipquality, save_ipq_config, validate_and_merge_ipq_config,
)
from hop.checks.route_settings import (
    ALL_ROUTE_TARGETS, ROUTE_CARRIERS, load_route_config, save_route_config, validate_route_config,
)
from hop.checks.tasks import (
    MAX_PENDING_SCHEDULED_TASKS, MAX_SCHEDULE_AHEAD_SECONDS, SCHEDULED_TASK_KINDS, bump_node_trigger,
    expire_and_prune_scheduled_tasks, parse_route_options, parse_target_node_ids, parse_task_kind,
    resolve_connected_node_ids, serialize_scheduled_task, trigger_map_for_kind,
)
from hop.errors import Problem
from hop.monitoring.observations import normalize_trace_payload, record_route_trace
from hop.monitoring.traffic_ledger import CN_PROVINCES


class ChecksApi(Request):
    @route('POST', '/api/admin/nodes/{id}/(bgp|ipquality)')
    def collect_report(self, node_id, kind):
        i=int(node_id)
        body=self.body(140000 if kind=='ipquality' else 8192)
        with self.server.connection() as c:
            node=c.execute('SELECT agent_hash FROM nodes WHERE id=?',(i,)).fetchone()
            if not node: raise Problem(404,'节点不存在')
        if kind=='bgp':
            try: addr=public_address(body.get('address'))
            except ValueError: raise Problem(400,'请输入节点的公网单播 IP') from None
            family='ipv'+str(addr.version)
            if not self.server.bgp_slot.acquire(blocking=False): raise Problem(429,'另一个 BGP 查询正在进行，请几秒后重试')
            try:
                with self.server.connection() as c:
                    previous=c.execute('SELECT collected_at FROM node_reports WHERE node_id=? AND kind=? AND family=?',(i,kind,family)).fetchone()
                    if previous and time.time()-previous[0]<60: raise Problem(429,'该地址 1 分钟内已查询过，请稍后再试')
                data=collect_bgp(str(addr))
                if not data.get('origins'): raise Problem(502,'RIPE 未返回匹配前缀与起源 AS；已有结果保持不变')
            finally: self.server.bgp_slot.release()
        else:
            family=body.get('family')
            try: data=normalize_ipquality(body.get('report'),family)
            except (ValueError,OverflowError,RecursionError) as e: raise Problem(400,str(e)[:140]) from None
            if data['measured_at']>time.time()+300: raise Problem(400,'检测时间超出当前时间')
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            latest=c.execute('SELECT agent_hash FROM nodes WHERE id=?',(i,)).fetchone()
            if not latest or latest['agent_hash']!=node['agent_hash']: raise Problem(409,'节点接入身份已变化，请刷新')
            c.execute('INSERT INTO node_reports VALUES(?,?,?,?,?) ON CONFLICT(node_id,kind,family) DO UPDATE SET collected_at=excluded.collected_at,payload=excluded.payload',(i,kind,family,int(time.time()),json.dumps(data,ensure_ascii=False,allow_nan=False)))
            audit(c,'report_'+kind,i)
        self.server.invalidate_public_nodes(clear_reports=True)
        self.server.admin_event(f'{kind}_done', i)
        self.server.invalidate_event('reports', i)
        return self.reply(200,{'ok':True})

    @route('POST', '/api/admin/nodes/{id}/trace')
    def import_trace(self, node_id):
        i=int(node_id)
        body=self.body(131072)
        tid=body.get('target_id')
        if type(tid) is not int or tid<1: raise Problem(400,'请选择有效的国内观测端点')
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            if not c.execute('SELECT 1 FROM nodes WHERE id=?',(i,)).fetchone(): raise Problem(404,'节点不存在')
            target=c.execute('SELECT id,category,region,carrier FROM observation_targets WHERE id=?',(tid,)).fetchone()
            if not target: raise Problem(404,'观测端点不存在')
            try: norm=normalize_trace_payload(body,carrier=target['carrier'])
            except ValueError as e: raise Problem(400,str(e)) from None
            record_route_trace(c, i, dict(target), norm)
            audit(c,'report_trace',i)
        self.server.bump_obs_version()
        self.server.admin_event('route_done', i)
        self.server.invalidate_event('route', i)
        return self.reply(200,{'ok':True,'route_label':norm['route_label'],'hop_count':len(norm['hops'])})

    @route('GET', '/api/admin/nodes/{id}/reports')
    def admin_node_reports(self, node_id):
        return self.node_reports(int(node_id),public=False)

    @route('POST', '/api/admin/nodes/{id}/speedtest/trigger')
    def trigger_speedtest(self, node_id):
        self.body()
        nid=int(node_id)
        now=int(time.time())
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            resolve_connected_node_ids(c, [nid], now_ts=now, enforce_quota=True)
            audit(c,'speedtest_trigger',nid)
        with self.server.live_lock:
            trig_ts=bump_node_trigger(self.server.speed_triggers, nid, now)
        self.server.settings_changed()
        return self.reply(200,{'ok':True,'trigger_at':trig_ts})

    @route('POST', '/api/admin/nodes/{id}/ipquality/trigger')
    def trigger_ipquality(self, node_id):
        self.body()
        nid=int(node_id)
        now=int(time.time())
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            resolve_connected_node_ids(c, [nid], now_ts=now, enforce_quota=True)
            audit(c,'ipquality_trigger',nid)
        with self.server.live_lock:
            trig_ts=bump_node_trigger(self.server.ipquality_triggers, nid, now)
        self.server.settings_changed()
        return self.reply(200,{'ok':True,'trigger_at':trig_ts})

    @route('POST', '/api/admin/nodes/{id}/benchmark/trigger')
    def trigger_benchmark(self, node_id):
        body=self.body()
        nid=int(node_id)
        now=int(time.time())
        inc_gb=bool(body.get('include_geekbench',False))
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            resolve_connected_node_ids(c, [nid], now_ts=now, enforce_quota=True)
            audit(c,'benchmark_trigger',nid)
        with self.server.live_lock:
            last = self.server.benchmark_triggers.get(nid, {}).get('trigger_at', 0)
            now = max(now, last + 1)
            self.server.benchmark_triggers[nid]={'trigger_at':now,'include_geekbench':inc_gb}
        self.server.settings_changed()
        return self.reply(200,{'ok':True,'trigger_at':now})

    @route('POST', '/api/admin/nodes/{id}/bgp/trigger')
    def trigger_bgp(self, node_id):
        self.body()
        nid=int(node_id)
        now=int(time.time())
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            resolve_connected_node_ids(c, [nid], now_ts=now, enforce_quota=True)
            audit(c,'bgp_trigger',nid)
        with self.server.live_lock:
            now = bump_node_trigger(self.server.bgp_triggers, nid, now)
        self.server.settings_changed()
        return self.reply(200,{'ok':True,'trigger_at':now})

    @route('POST', '/api/admin/nodes/{id}/route/trigger')
    def trigger_route(self, node_id):
        rbody=self.body()
        route_opts=parse_route_options(rbody.get('options'))
        nid=int(node_id)
        now=int(time.time())
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            resolve_connected_node_ids(c, [nid], now_ts=now, enforce_quota=True)
            audit(c,'route_trigger',nid)
        with self.server.live_lock:
            trig_ts=bump_node_trigger(self.server.route_triggers, nid, now)
            self.server.route_trigger_opts[nid]=route_opts
        self.server.settings_changed()
        return self.reply(200,{'ok':True,'trigger_at':trig_ts})

    @route('POST', '/api/admin/tasks/run')
    def run_task(self):
        body=self.body()
        kind=parse_task_kind(body.get('kind'))
        req_ids=parse_target_node_ids(body.get('node_ids'))
        task_opts=parse_route_options(body.get('options')) if kind=='route' else {}
        now=int(time.time())
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            valid_ids=resolve_connected_node_ids(c, req_ids, now_ts=now, enforce_quota=True)
            for nid in valid_ids:
                audit(c, f'{kind}_trigger', nid)
        tmap=trigger_map_for_kind(self.server, kind)
        trig_ts=now
        with self.server.live_lock:
            for nid in valid_ids:
                trig_ts=bump_node_trigger(tmap, nid, now)
                if kind=='route':
                    self.server.route_trigger_opts[nid]=task_opts
        self.server.settings_changed()
        return self.reply(200,{'ok':True,'kind':kind,'triggered':len(valid_ids),'node_ids':valid_ids,'trigger_at':trig_ts,'options':task_opts})

    @route('GET', '/api/admin/scheduled-tasks')
    def list_scheduled_tasks(self):
        qs=parse_qs(urlsplit(self.path).query)
        raw_kind=(qs.get('kind') or [''])[0].strip()
        if raw_kind and raw_kind not in SCHEDULED_TASK_KINDS:
            raise Problem(400,'任务类型筛选参数无效')
        now=int(time.time())
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            expire_and_prune_scheduled_tasks(c, now)
            counts={k:0 for k in SCHEDULED_TASK_KINDS}
            for cr in c.execute("SELECT kind, count(*) AS cnt FROM scheduled_tasks WHERE status='pending' GROUP BY kind").fetchall():
                if cr['kind'] in counts:
                    counts[cr['kind']]=cr['cnt']
            base_sql=(
                "SELECT s.id,s.kind,s.node_id,s.run_at,s.status,s.created_at,s.dispatched_at,s.options_json,"
                "n.name AS node_name,n.location AS node_location,n.group_name AS node_group,"
                "n.geo_json,n.last_seen,n.agent_hash "
                "FROM scheduled_tasks s LEFT JOIN nodes n ON n.id=s.node_id "
            )
            if raw_kind:
                p_rows=c.execute(base_sql+"WHERE s.status='pending' AND s.kind=? ORDER BY s.run_at ASC,s.id ASC LIMIT 200",(raw_kind,)).fetchall()
                h_rows=c.execute(base_sql+"WHERE s.status!='pending' AND s.kind=? ORDER BY COALESCE(s.dispatched_at,s.run_at) DESC,s.id DESC LIMIT 30",(raw_kind,)).fetchall()
            else:
                p_rows=c.execute(base_sql+"WHERE s.status='pending' ORDER BY s.run_at ASC,s.id ASC LIMIT 200").fetchall()
                h_rows=c.execute(base_sql+"WHERE s.status!='pending' ORDER BY COALESCE(s.dispatched_at,s.run_at) DESC,s.id DESC LIMIT 40").fetchall()
        tasks=[serialize_scheduled_task(r, now) for r in (*p_rows, *h_rows)]
        return self.reply(200,{'tasks':tasks,'pending_counts':counts,'server_time':now})

    @route('POST', '/api/admin/scheduled-tasks')
    def add_scheduled_task(self):
        body=self.body()
        kind=parse_task_kind(body.get('kind'))
        req_ids=parse_target_node_ids(body.get('node_ids'), limit=100)
        sched_opts=parse_route_options(body.get('options')) if kind=='route' else {}
        sched_opts_json=json.dumps(sched_opts,ensure_ascii=False,separators=(',',':')) if sched_opts else None
        run_at=body.get('run_at')
        now=int(time.time())
        if type(run_at) is not int:
            raise Problem(400,'计划执行时间格式无效')
        if run_at < now - 60:
            raise Problem(400,'请选择未来的执行时间')
        if run_at > now + MAX_SCHEDULE_AHEAD_SECONDS:
            raise Problem(400,'定时预约最多支持未来 30 天内')
        created_ids: list[int]=[]
        updated_ids: list[int]=[]
        with self.server.node_mutation() as (c, prepare):
            prepare(*req_ids)
            expire_and_prune_scheduled_tasks(c, now)
            valid_ids=resolve_connected_node_ids(c, req_ids, now_ts=now, enforce_quota=True)
            pending_total=c.execute("SELECT count(*) FROM scheduled_tasks WHERE status='pending'").fetchone()[0]
            if pending_total + len(valid_ids) > MAX_PENDING_SCHEDULED_TASKS:
                raise Problem(429,f'待执行预约任务已达上限（{MAX_PENDING_SCHEDULED_TASKS} 条），请先取消不需要的任务')
            for nid in valid_ids:
                dup=c.execute(
                    "SELECT id FROM scheduled_tasks WHERE kind=? AND node_id=? AND status='pending' AND abs(run_at-?)<60 AND COALESCE(options_json,'')=COALESCE(?,'') LIMIT 1",
                    (kind, nid, run_at, sched_opts_json),
                ).fetchone()
                if dup:
                    c.execute('UPDATE scheduled_tasks SET run_at=? WHERE id=?',(run_at, dup['id']))
                    updated_ids.append(dup['id'])
                else:
                    tid=c.execute(
                        "INSERT INTO scheduled_tasks(kind,node_id,run_at,status,created_at,options_json) VALUES(?,?,?,'pending',?,?)",
                        (kind, nid, run_at, now, sched_opts_json),
                    ).lastrowid
                    created_ids.append(tid)
                audit(c,'task_schedule',nid)
        return self.reply(201,{'ok':True,'kind':kind,'run_at':run_at,'created':len(created_ids),'updated':len(updated_ids),'task_ids':created_ids+updated_ids})

    @route('POST', '/api/admin/scheduled-tasks/{id}/(cancel|delete)')
    def change_scheduled_task(self, task_id, action):
        self.body()
        tid, st_action=int(task_id), action
        with self.server.node_mutation() as (c, prepare):
            row=c.execute('SELECT id,node_id,status FROM scheduled_tasks WHERE id=?',(tid,)).fetchone()
            if not row: raise Problem(404,'预约任务不存在')
            prepare(row['node_id'])
            if st_action=='cancel':
                if row['status']!='pending':
                    raise Problem(409,'该预约任务已执行或已取消')
                c.execute("UPDATE scheduled_tasks SET status='cancelled' WHERE id=?",(tid,))
                audit(c,'task_cancel',row['node_id'])
            else:
                c.execute('DELETE FROM scheduled_tasks WHERE id=?',(tid,))
                if row['status']=='pending':
                    audit(c,'task_cancel',row['node_id'])
        return self.reply(200,{'ok':True})

    @route('GET', '/api/admin/block/overview')
    def block_overview(self):
        with self.server.connection() as c:
            bcfg=load_block_config(c)
            states=query_block_summaries(c,public=False)
        return self.reply(200,{'config':bcfg,'presets':block_presets(),'blocks':{str(k):v for k,v in states.items()}})

    @route('GET', '/api/admin/block/config')
    def block_settings(self):
        with self.server.connection() as c:
            bcfg=load_block_config(c)
        return self.reply(200,{'config':bcfg,'presets':block_presets()})

    @route('POST', '/api/admin/block/config')
    def save_block_settings(self):
        body=self.body(65536)
        allow_lb=self.server.public_url.startswith('http://')
        trigger_all=bool(body.get('trigger_all',False))
        raw_nids=body.get('node_ids')
        target_nids=parse_target_node_ids(raw_nids) if raw_nids is not None else None
        now=int(time.time())
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            existing=load_block_config(c)
            try: cfg=validate_block_config(body,allow_loopback=allow_lb,existing=existing)
            except ValueError as e: raise Problem(400,str(e)) from None
            save_block_config(c,cfg)
            audit(c,'block_config_save')
            if target_nids is not None:
                node_ids=resolve_connected_node_ids(c,target_nids)
            elif trigger_all:
                node_ids=[r['id'] for r in c.execute('SELECT id FROM nodes WHERE agent_hash IS NOT NULL')]
            else:
                node_ids=[]
        if node_ids:
            with self.server.live_lock:
                for nid in node_ids:
                    bump_node_trigger(self.server.block_triggers, nid, now)
        self.server.settings_changed()
        return self.reply(200,{'ok':True,'config':cfg,'triggered':len(node_ids)})

    @route('POST', '/api/admin/block/trigger')
    def trigger_block_checks(self):
        body=self.body()
        raw_nids=body.get('node_ids')
        target_nids=parse_target_node_ids(raw_nids) if raw_nids is not None else None
        now=int(time.time())
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            if target_nids is not None:
                node_ids=resolve_connected_node_ids(c,target_nids)
            else:
                node_ids=[r['id'] for r in c.execute('SELECT id FROM nodes WHERE agent_hash IS NOT NULL')]
            audit(c,'block_trigger')
        if node_ids:
            with self.server.live_lock:
                for nid in node_ids:
                    bump_node_trigger(self.server.block_triggers, nid, now)
        self.server.settings_changed()
        return self.reply(200,{'ok':True,'triggered':len(node_ids)})

    @route('POST', '/api/admin/nodes/{id}/block/trigger')
    def trigger_node_block_check(self, node_id):
        self.body()
        nid=int(node_id); now=int(time.time())
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            node=c.execute('SELECT agent_hash FROM nodes WHERE id=?',(nid,)).fetchone()
            if not node: raise Problem(404,'机器不存在')
            if not node['agent_hash']: raise Problem(409,'该机器尚未接入 Agent，请先在 VPS 执行接入命令')
            audit(c,'block_trigger',nid)
        with self.server.live_lock:
            trig_ts=bump_node_trigger(self.server.block_triggers, nid, now)
        self.server.settings_changed()
        return self.reply(200,{'ok':True,'trigger_at':trig_ts})

    @route('GET', '/api/admin/route/config')
    def route_settings(self):
        with self.server.connection() as c:
            rcfg=load_route_config(c)
        return self.reply(200,{
            'config': rcfg,
            'provinces': list(CN_PROVINCES),
            'carriers': list(ROUTE_CARRIERS),
            'total_targets': len(ALL_ROUTE_TARGETS),
        })

    @route('POST', '/api/admin/route/config')
    def save_route_settings(self):
        body=self.body()
        trigger_all=bool(body.get('trigger_all',False))
        legacy_direct_trigger = ('targets' not in body and 'node_ids' in body and 'trigger_all' not in body)
        raw_trig_nids=body.get('trigger_node_ids')
        explicit_trig_nids=parse_target_node_ids(raw_trig_nids) if raw_trig_nids is not None else None
        now=int(time.time())
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            existing_rcfg=load_route_config(c)
            try: cfg=validate_route_config(body, c=c, existing=existing_rcfg)
            except ValueError as e: raise Problem(400,str(e)) from None
            save_route_config(c,cfg)
            audit(c,'route_config_save')
            if not cfg['targets']:
                node_ids=[]
            elif explicit_trig_nids is not None:
                node_ids=resolve_connected_node_ids(c, explicit_trig_nids)
            elif legacy_direct_trigger and cfg['node_ids']:
                node_ids=resolve_connected_node_ids(c, list(cfg['node_ids']))  # type: ignore[arg-type]
            elif trigger_all:
                if cfg['node_ids']:
                    ph=','.join('?' for _ in cfg['node_ids'])  # type: ignore[union-attr]
                    node_ids=[r['id'] for r in c.execute(f'SELECT id FROM nodes WHERE agent_hash IS NOT NULL AND id IN ({ph})', tuple(cfg['node_ids']))]  # type: ignore[arg-type]
                else:
                    node_ids=[]
            else:
                node_ids=[]
        if node_ids:
            with self.server.live_lock:
                for nid in node_ids:
                    bump_node_trigger(self.server.route_triggers, nid, now)
                    self.server.route_trigger_opts[nid]={}
        self.server.settings_changed()
        return self.reply(200,{'ok':True,'config':cfg,'triggered':len(node_ids)})

    @route('GET', '/api/admin/ipquality/config')
    def ipquality_settings(self):
        with self.server.connection() as c:
            icfg=load_ipq_config(c)
        return self.reply(200,{'config':mask_ipq_config(icfg)})

    @route('POST', '/api/admin/ipquality/config')
    def save_ipquality_settings(self):
        body=self.body()
        trigger_all=bool(body.get('trigger_all',False))
        raw_nids=body.get('node_ids')
        target_nids=parse_target_node_ids(raw_nids) if raw_nids is not None else None
        now=int(time.time())
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            existing=load_ipq_config(c)
            try: cfg=validate_and_merge_ipq_config(body,existing)
            except ValueError as e: raise Problem(400,str(e)) from None
            save_ipq_config(c,cfg)
            audit(c,'ipquality_config_save')
            if target_nids is not None:
                node_ids=resolve_connected_node_ids(c, target_nids)
            elif trigger_all:
                node_ids=[r['id'] for r in c.execute('SELECT id FROM nodes WHERE agent_hash IS NOT NULL')]
            else:
                node_ids=[]
        if node_ids:
            with self.server.live_lock:
                for nid in node_ids:
                    bump_node_trigger(self.server.ipquality_triggers, nid, now)
        self.server.settings_changed()
        return self.reply(200,{'ok':True,'config':mask_ipq_config(cfg),'triggered':len(node_ids)})

    @route('GET', '/api/admin/speed/config')
    def speed_settings(self):
        with self.server.connection() as c:
            scfg=load_speed_config(c)
        return self.reply(200,{
            'config': scfg,
            'provinces': [p for p, _ in SPEED_PROVINCES],
            'carriers': list(SPEED_CARRIERS),
            'max_targets': MAX_SELECTED_SPEED_TARGETS,
        })

    @route('POST', '/api/admin/speed/config')
    def save_speed_settings(self):
        body=self.body()
        try: cfg=validate_speed_config(body)
        except ValueError as e: raise Problem(400,str(e)) from None
        trigger_all=bool(body.get('trigger_all',False))
        raw_nids=body.get('node_ids')
        target_nids=parse_target_node_ids(raw_nids) if raw_nids is not None else None
        now=int(time.time())
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            save_speed_config(c,cfg)
            audit(c,'speed_config_save')
            if not cfg['targets']:
                node_ids=[]
            elif target_nids is not None:
                node_ids=resolve_connected_node_ids(c, target_nids)
            elif trigger_all:
                node_ids=[r['id'] for r in c.execute('SELECT id FROM nodes WHERE agent_hash IS NOT NULL')]
            else:
                node_ids=[]
        if node_ids:
            with self.server.live_lock:
                for nid in node_ids:
                    bump_node_trigger(self.server.speed_triggers, nid, now)
        self.server.settings_changed()
        return self.reply(200,{'ok':True,'config':cfg,'triggered':len(node_ids)})
