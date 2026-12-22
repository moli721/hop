"""Admin: checks, their settings and schedules."""
from __future__ import annotations

import json
import sqlite3
import time
from urllib.parse import parse_qs, urlsplit

from hop.api.request import Request, valid_or_400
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


def _connected_nodes(c: sqlite3.Connection) -> list[int]:
    return [r['id'] for r in c.execute('SELECT id FROM nodes WHERE agent_hash IS NOT NULL')]


def _chosen_nodes(body: dict, key: str = 'node_ids') -> list[int] | None:
    return None if body.get(key) is None else parse_target_node_ids(body[key])


def _nodes_to_check(c: sqlite3.Connection, chosen: list[int] | None, everywhere: object) -> list[int]:
    if chosen is not None:
        return resolve_connected_node_ids(c, chosen)
    return _connected_nodes(c) if everywhere else []


class ChecksApi(Request):
    def _start_check(self, kind: str, node_ids: list[int], options: dict | None = None) -> int:
        """Have the agents of these machines run a check at their next heartbeat."""
        now = trigger_at = int(time.time())
        triggers = trigger_map_for_kind(self.server, kind)
        with self.server.live_lock:
            for nid in node_ids:
                trigger_at = bump_node_trigger(triggers, nid, now)
                if kind == 'route':
                    self.server.route_trigger_opts[nid] = options or {}
        self.server.settings_changed()
        return trigger_at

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
        with self.transaction() as c:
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
        with self.transaction() as c:
            if not c.execute('SELECT 1 FROM nodes WHERE id=?',(i,)).fetchone(): raise Problem(404,'节点不存在')
            target=c.execute('SELECT id,category,region,carrier FROM observation_targets WHERE id=?',(tid,)).fetchone()
            if not target: raise Problem(404,'观测端点不存在')
            norm=valid_or_400(normalize_trace_payload,body)
            record_route_trace(c, i, dict(target), norm)
            audit(c,'report_trace',i)
        self.server.bump_obs_version()
        self.server.admin_event('route_done', i)
        self.server.invalidate_event('route', i)
        return self.reply(200,{'ok':True,'route_label':norm['route_label'],'hop_count':len(norm['hops'])})

    @route('GET', '/api/admin/nodes/{id}/reports')
    def admin_node_reports(self, node_id):
        return self.node_reports(int(node_id),public=False)

    @route('POST', '/api/admin/nodes/{id}/(speedtest|ipquality|benchmark|bgp|route)/trigger')
    def trigger_check(self, node_id, kind):
        body=self.body()
        options=parse_route_options(body.get('options')) if kind=='route' else {}
        nid=int(node_id)
        now=int(time.time())
        with self.transaction() as c:
            resolve_connected_node_ids(c, [nid], now_ts=now, enforce_quota=True)
            audit(c,f'{kind}_trigger',nid)
        if kind=='benchmark':
            with self.server.live_lock:
                last=self.server.benchmark_triggers.get(nid, {}).get('trigger_at', 0)
                trigger_at=max(now, last+1)
                self.server.benchmark_triggers[nid]={'trigger_at':trigger_at,'include_geekbench':bool(body.get('include_geekbench'))}
            self.server.settings_changed()
        else:
            trigger_at=self._start_check(kind, [nid], options)
        return self.reply(200,{'ok':True,'trigger_at':trigger_at})

    @route('POST', '/api/admin/tasks/run')
    def run_task(self):
        body=self.body()
        kind=parse_task_kind(body.get('kind'))
        req_ids=parse_target_node_ids(body.get('node_ids'))
        task_opts=parse_route_options(body.get('options')) if kind=='route' else {}
        now=int(time.time())
        with self.transaction() as c:
            valid_ids=resolve_connected_node_ids(c, req_ids, now_ts=now, enforce_quota=True)
            for nid in valid_ids:
                audit(c, f'{kind}_trigger', nid)
        trigger_at=self._start_check(kind, valid_ids, task_opts)
        return self.reply(200,{'ok':True,'kind':kind,'triggered':len(valid_ids),'node_ids':valid_ids,'trigger_at':trigger_at,'options':task_opts})

    @route('GET', '/api/admin/scheduled-tasks')
    def list_scheduled_tasks(self):
        qs=parse_qs(urlsplit(self.path).query)
        raw_kind=(qs.get('kind') or [''])[0].strip()
        if raw_kind and raw_kind not in SCHEDULED_TASK_KINDS:
            raise Problem(400,'任务类型筛选参数无效')
        now=int(time.time())
        with self.transaction() as c:
            expire_and_prune_scheduled_tasks(c, now)
            counts=dict.fromkeys(SCHEDULED_TASK_KINDS, 0)
            counts.update(c.execute("SELECT kind, count(*) FROM scheduled_tasks WHERE status='pending' GROUP BY kind").fetchall())
            wanted,args=("AND s.kind=?",(raw_kind,)) if raw_kind else ('',())
            p_rows,h_rows=(
                c.execute(
                    "SELECT s.id,s.kind,s.node_id,s.run_at,s.status,s.created_at,s.dispatched_at,s.options_json,"
                    "n.name AS node_name,n.location AS node_location,n.group_name AS node_group,"
                    "n.geo_json,n.last_seen,n.agent_hash "
                    "FROM scheduled_tasks s LEFT JOIN nodes n ON n.id=s.node_id "
                    f"WHERE s.status{which} {wanted} ORDER BY {order} LIMIT {limit}",
                    args,
                ).fetchall()
                for which,order,limit in (
                    ("='pending'",'s.run_at ASC,s.id ASC',200),
                    ("!='pending'",'COALESCE(s.dispatched_at,s.run_at) DESC,s.id DESC',30 if raw_kind else 40),
                )
            )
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
        tid=int(task_id)
        with self.server.node_mutation() as (c, prepare):
            row=c.execute('SELECT id,node_id,status FROM scheduled_tasks WHERE id=?',(tid,)).fetchone()
            if not row: raise Problem(404,'预约任务不存在')
            prepare(row['node_id'])
            if action=='cancel':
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
        chosen=_chosen_nodes(body)
        with self.transaction() as c:
            cfg=valid_or_400(
                validate_block_config, body, existing=load_block_config(c),
                allow_loopback=self.server.public_url.startswith('http://'),
            )
            save_block_config(c,cfg)
            audit(c,'block_config_save')
            node_ids=_nodes_to_check(c,chosen,body.get('trigger_all'))
        self._start_check('block',node_ids)
        return self.reply(200,{'ok':True,'config':cfg,'triggered':len(node_ids)})

    @route('POST', '/api/admin/block/trigger')
    def trigger_block_checks(self):
        chosen=_chosen_nodes(self.body())
        with self.transaction() as c:
            node_ids=_nodes_to_check(c,chosen,everywhere=True)
            audit(c,'block_trigger')
        self._start_check('block',node_ids)
        return self.reply(200,{'ok':True,'triggered':len(node_ids)})

    @route('POST', '/api/admin/nodes/{id}/block/trigger')
    def trigger_node_block_check(self, node_id):
        self.body()
        nid=int(node_id)
        with self.transaction() as c:
            node=c.execute('SELECT agent_hash FROM nodes WHERE id=?',(nid,)).fetchone()
            if not node: raise Problem(404,'机器不存在')
            if not node['agent_hash']: raise Problem(409,'该机器尚未接入 Agent，请先在 VPS 执行接入命令')
            audit(c,'block_trigger',nid)
        return self.reply(200,{'ok':True,'trigger_at':self._start_check('block',[nid])})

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
        chosen=_chosen_nodes(body,'trigger_node_ids')
        with self.transaction() as c:
            cfg=valid_or_400(validate_route_config,body,c=c,existing=load_route_config(c))
            save_route_config(c,cfg)
            audit(c,'route_config_save')
            if chosen is None and 'node_ids' in body and not {'targets','trigger_all'} & body.keys():
                chosen=cfg['node_ids'] or None  # older pages sent only the machines and meant "start now"
            node_ids=_nodes_to_check(c,chosen,body.get('trigger_all')) if cfg['targets'] else []
            if chosen is None:
                node_ids=[nid for nid in node_ids if nid in cfg['node_ids']]
        self._start_check('route',node_ids)
        return self.reply(200,{'ok':True,'config':cfg,'triggered':len(node_ids)})

    @route('GET', '/api/admin/ipquality/config')
    def ipquality_settings(self):
        with self.server.connection() as c:
            icfg=load_ipq_config(c)
        return self.reply(200,{'config':mask_ipq_config(icfg)})

    @route('POST', '/api/admin/ipquality/config')
    def save_ipquality_settings(self):
        body=self.body()
        chosen=_chosen_nodes(body)
        with self.transaction() as c:
            cfg=valid_or_400(validate_and_merge_ipq_config,body,load_ipq_config(c))
            save_ipq_config(c,cfg)
            audit(c,'ipquality_config_save')
            node_ids=_nodes_to_check(c,chosen,body.get('trigger_all'))
        self._start_check('ipquality',node_ids)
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
        cfg=valid_or_400(validate_speed_config,body)
        chosen=_chosen_nodes(body)
        with self.transaction() as c:
            save_speed_config(c,cfg)
            audit(c,'speed_config_save')
            node_ids=_nodes_to_check(c,chosen,body.get('trigger_all')) if cfg['targets'] else []
        self._start_check('speedtest',node_ids)
        return self.reply(200,{'ok':True,'config':cfg,'triggered':len(node_ids)})
