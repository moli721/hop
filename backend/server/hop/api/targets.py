"""Admin: latency targets."""
from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor

from hop.api.request import Request
from hop.api.routes import route
from hop.audit import audit
from hop.catalogs.intl import builtin_intl_targets, sync_intl_targets
from hop.catalogs.zstatic import (
    ZSTATIC_BUILTIN_UPDATED_AT, builtin_zstatic_targets, fetch_zstatic_catalog, sync_zstatic_targets,
)
from hop.errors import Problem
from hop.forwarding.bridge import ForwarderBridgeError
from hop.monitoring.custom_targets import (
    custom_target_rows, ordered_custom_targets, reorder_custom_targets, save_custom_order,
)
from hop.monitoring.latency_rollup import enqueue_latency_purge
from hop.monitoring.latency_settings import (
    CN_DISPLAY_CARRIERS, load_cn_latency_display, load_intl_latency_config, save_cn_latency_display,
    save_intl_latency_config, validate_cn_latency_display, validate_intl_latency_config,
)
from hop.monitoring.observations import MAX_TARGETS, infer_custom_target_family, validate_target
from hop.monitoring.target_geo import canonical_target_host, resolve_global_target_ip
from hop.monitoring.traffic_ledger import CN_PROVINCES, MAX_FAST_CN_PROVINCES
from hop.nodes.agents import ONLINE_SECONDS
from hop.nodes.overview import (
    apply_target_to_nodes_overview, prune_overview_latency_for_node, prune_overview_latency_for_target,
    remove_target_from_nodes_overview, save_overview_latency, validate_overview_latency_payload,
)
from hop.schema import next_target_id


class TargetsApi(Request):
    @route('POST', '/api/admin/resolve-targets')
    def resolve_targets(self) -> None:
        """Resolve landing target hosts against all Hop nodes (including unlinked) and cached GeoIP."""
        body = self.body(16384)
        if not isinstance(body.get('hosts'), list):
            raise Problem(400, 'hosts 须为数组')
        raw_hosts = [h for h in body['hosts'][:64] if isinstance(h, str) and h.strip()]
        if not raw_hosts:
            return self.reply(200, {'ok': True, 'targets': {}})

        local_map: dict[str, dict[str, object]] = {}
        with self.server.connection() as c:
            nrows = c.execute(
                'SELECT id, name, location, group_name, geo_json, public_ipv4, public_ipv6 FROM nodes'
            ).fetchall()
            links = (
                {int(r['forwarder_node_id']): int(r['monitor_node_id'])
                 for r in c.execute('SELECT monitor_node_id, forwarder_node_id FROM forwarder_node_links').fetchall()}
                if self.app.forwarder_bridge.enabled else {}
            )

        by_nid: dict[int, dict[str, object]] = {}
        for r in nrows:
            cc = ''
            if r['geo_json']:
                try:
                    cc = str((json.loads(r['geo_json']) or {}).get('country_code') or '').strip().upper()
                except (ValueError, TypeError):
                    cc = ''
            if not re.fullmatch(r'[A-Z]{2}', cc):
                for txt_cand in (r['location'] or '', r['name'] or ''):
                    m = re.search(r'(?<![A-Za-z])(HK|TW|JP|SG|US|KR|DE|GB|FR|NL|CN|MO|AU|CA|ES|AT)(?![A-Za-z])', str(txt_cand).upper())
                    if m:
                        cc = m.group(1)
                        break
                    else:
                        cc = ''
            meta: dict[str, object] = {'country_code': cc, 'node_id': int(r['id']), 'node_name': str(r['name'] or '')}
            by_nid[int(r['id'])] = meta
            for addr_val in (r['public_ipv4'], r['public_ipv6']):
                k = canonical_target_host(addr_val)
                if k and k not in local_map:
                    local_map[k] = meta

        if links and self.app.forwarder_bridge.enabled:
            try:
                snap = self.app.forwarder_bridge.list_nodes()
                fnodes = snap.get('nodes') if isinstance(snap, dict) else []
            except ForwarderBridgeError:
                fnodes = []
            for fn in (fnodes or ()):
                if not isinstance(fn, dict):
                    continue
                fid = fn.get('id')
                p_nid = links.get(int(fid)) if isinstance(fid, int) else None
                meta_hit = by_nid.get(p_nid) if p_nid is not None else None
                if not meta_hit:
                    continue
                for fk in ('host', 'ipv6_entry', 'ipv6_address'):
                    k = canonical_target_host(fn.get(fk))
                    if k and k not in local_map:
                        local_map[k] = meta_hit

        now = time.time()
        out: dict[str, dict[str, object]] = {}
        to_lookup: list[str] = []
        req_pairs: list[tuple[str, str]] = []
        for rh in raw_hosts:
            orig_k = rh.strip().lower()
            canon_k = canonical_target_host(rh)
            if not canon_k:
                continue
            req_pairs.append((orig_k, canon_k))
            if canon_k in local_map:
                out[orig_k] = local_map[canon_k]
                out[canon_k] = local_map[canon_k]
                continue
            with self.app.live_lock:
                cached = self.app.target_geo_cache.get(canon_k)
            if cached is not None:
                c_cc, c_at = cached
                ttl = 7 * 86400.0 if c_cc else 600.0
                if now - c_at < ttl:
                    if c_cc:
                        out[orig_k] = {'country_code': c_cc}
                        out[canon_k] = {'country_code': c_cc}
                    continue
            if canon_k not in to_lookup:
                to_lookup.append(canon_k)

        if to_lookup:
            def _lookup_host(ck: str) -> tuple[str, str]:
                ip_s = resolve_global_target_ip(ck)
                if not ip_s:
                    return ck, ''
                try:
                    res_cc = str(self.app.geo_lookup_fn(ip_s) or '').strip().upper()
                except Exception:
                    res_cc = ''
                return ck, (res_cc if re.fullmatch(r'[A-Z]{2}', res_cc) else '')

            with ThreadPoolExecutor(max_workers=min(4, len(to_lookup))) as pool:
                fetched = list(pool.map(_lookup_host, to_lookup))

            fetched_map: dict[str, str] = {}
            with self.app.live_lock:
                if len(self.app.target_geo_cache) > 1024:
                    oldest = sorted(self.app.target_geo_cache.items(), key=lambda kv: kv[1][1])[:128]
                    for ok, _ in oldest:
                        self.app.target_geo_cache.pop(ok, None)
                for ck, c_cc in fetched:
                    self.app.target_geo_cache[ck] = (c_cc, now)
                    fetched_map[ck] = c_cc

            for orig_k, canon_k in req_pairs:
                c_cc = fetched_map.get(canon_k, '')
                if c_cc and orig_k not in out:
                    out[orig_k] = {'country_code': c_cc}
                    out[canon_k] = {'country_code': c_cc}

        return self.reply(200, {'ok': True, 'targets': out})

    @route('GET', '/api/admin/latency/cn-display')
    def cn_latency_settings(self):
        with self.server.connection() as c:
            cfg=load_cn_latency_display(c)
        return self.reply(200,{
            'items': cfg['items'],
            'node_ids': cfg['node_ids'],
            'interval_sec': cfg['interval_sec'],
            'max_fast_provinces': MAX_FAST_CN_PROVINCES,
            'provinces': list(CN_PROVINCES),
            'carriers': list(CN_DISPLAY_CARRIERS),
        })

    @route('POST', '/api/admin/latency/cn-display')
    def save_cn_latency_settings(self):
        body=self.body()
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            existing_cfg=load_cn_latency_display(c)
            try: cfg=validate_cn_latency_display(c, body, existing=existing_cfg)
            except ValueError as e: raise Problem(400,str(e)) from None
            save_cn_latency_display(c,cfg)
            audit(c,'cn_latency_display_save')
        self.server.targets_changed()
        return self.reply(200,{
            'ok': True,
            'items': cfg['items'],
            'node_ids': cfg['node_ids'],
            'interval_sec': cfg['interval_sec'],
        })

    @route('GET', '/api/admin/latency/intl-config')
    def intl_latency_settings(self):
        with self.server.connection() as c:
            cfg=load_intl_latency_config(c)
            intl_cnt=c.execute("SELECT count(*) FROM observation_targets WHERE category='intl' AND enabled=1").fetchone()[0]
        return self.reply(200,{
            'node_ids': cfg['node_ids'],
            'target_count': int(intl_cnt),
        })

    @route('POST', '/api/admin/latency/intl-config')
    def save_intl_latency_settings(self):
        body=self.body()
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            try: cfg=validate_intl_latency_config(c,body)
            except ValueError as e: raise Problem(400,str(e)) from None
            save_intl_latency_config(c,cfg)
            audit(c,'intl_latency_config_save',detail=f"{len(cfg['node_ids'])} 台机器" if cfg['node_ids'] else '关闭')
        self.server.targets_changed()
        return self.reply(200,{'ok':True,'node_ids':cfg['node_ids']})

    @route('GET', '/api/admin/targets')
    def list_targets(self):
        with self.server.connection() as c:
            rows=c.execute('SELECT * FROM observation_targets ORDER BY category,sort_order,region,id').fetchall()
            counts=self.server.target_sample_counts(c)
            tn_map={}
            for tn in c.execute('SELECT target_id,node_id FROM target_nodes ORDER BY node_id').fetchall():
                tn_map.setdefault(tn['target_id'],[]).append(tn['node_id'])
            node_eps=[]
            now_ep=int(time.time())
            for nr in c.execute('SELECT id,name,location,last_seen,agent_hash,public_ipv4,public_ipv6 FROM nodes ORDER BY sort_order ASC, id ASC').fetchall():
                seen=nr['last_seen']
                st='online' if (nr['agent_hash'] and seen and now_ep-seen<ONLINE_SECONDS) else ('offline' if seen else 'pending')
                node_eps.append({
                    'id': nr['id'],
                    'name': nr['name'],
                    'location': nr['location'],
                    'status': st,
                    'ipv4': nr['public_ipv4'] or '',
                    'ipv6': nr['public_ipv6'] or '',
                })
        def _target_out(r):
            cnt=counts.get(r['id']) or {}
            v4=int(cnt.get('ipv4',0)); v6=int(cnt.get('ipv6',0))
            out=dict(r,trace_enabled=bool(r['trace_enabled']),enabled=bool(r['enabled']),node_ids=tn_map.get(r['id'],[]),recent_samples=v4+v6,recent_v4=v4,recent_v6=v6)
            if r['category']=='custom':
                out['family']=infer_custom_target_family(r['host'],r['name'],has_v4=v4>0,has_v6=v6>0)
            return out
        return self.reply(200,{
            'targets':[_target_out(r) for r in rows],
            'node_endpoints':node_eps,
        })

    @route('POST', '/api/admin/targets')
    def add_target(self):
        body=self.body(); allow_lb=self.server.public_url.startswith('http://')
        try: cfg=validate_target(body,allow_loopback=allow_lb)
        except ValueError as e: raise Problem(400,str(e)) from None
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            if c.execute('SELECT count(*) FROM observation_targets').fetchone()[0]>=MAX_TARGETS: raise Problem(400,f'观测端点最多支持 {MAX_TARGETS} 个，请先删除不用的自定义任务或测速点')
            if cfg['peer_node_id'] is not None and not c.execute('SELECT 1 FROM nodes WHERE id=?',(cfg['peer_node_id'],)).fetchone(): raise Problem(400,'绑定的目标节点不存在')
            bind_ids=cfg['node_ids'] or []
            if cfg['category']=='custom' and bind_ids:
                ph=','.join('?' for _ in bind_ids)
                found={r[0] for r in c.execute(f'SELECT id FROM nodes WHERE id IN ({ph})',(*bind_ids,)).fetchall()}
                if len(found)!=len(bind_ids): raise Problem(400,'关联机器列表中包含不存在的机器')
            existing = custom_target_rows(c) if cfg['category']=='custom' and not cfg['sort_order'] else []
            tid=next_target_id(c)
            c.execute(
                'INSERT INTO observation_targets(id,name,category,region,carrier,host,port,peer_node_id,trace_enabled,enabled,protocol,interval_sec,sort_order,created_at) '
                'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (tid,cfg['name'],cfg['category'],cfg['region'],cfg['carrier'],cfg['host'],cfg['port'],cfg['peer_node_id'],cfg['trace_enabled'],cfg['enabled'],cfg['protocol'],cfg['interval_sec'],cfg['sort_order'],int(time.time())),
            )
            if any(int(r['sort_order'] or 0) > 0 for r in existing):
                ordered = ordered_custom_targets(existing, self.server.target_sample_counts(c))
                ids = [t['id'] for t in ordered]
                pos = len(ids)
                if infer_custom_target_family(cfg['host'], cfg['name']) == 'ipv4':
                    pos = max((i for i, t in enumerate(ordered, 1) if t['family'] == 'ipv4'), default=0)
                ids.insert(pos, tid)
                save_custom_order(c, ids)
            if cfg['category']=='custom' and bind_ids:
                c.executemany('INSERT OR IGNORE INTO target_nodes(target_id,node_id) VALUES(?,?)',[(tid,nid) for nid in bind_ids])
                if body.get('set_as_overview') is True:
                    apply_target_to_nodes_overview(c, tid, bind_ids)
            t_det=' · '.join(x for x in (cfg['category'], cfg['region']+cfg['carrier'], cfg['protocol'].upper(), f"{cfg['interval_sec']}s") if x)
            audit(c,'target_create',None,target_name=f"端点「{cfg['name']}」",detail=t_det)
        self.server.targets_changed()
        return self.reply(201,{'id':tid})

    @route('POST', '/api/admin/targets/batch-toggle')
    def toggle_targets(self):
        body = self.body()
        raw_en = body.get('enable_ids') if body.get('enable_ids') is not None else []
        raw_dis = body.get('disable_ids') if body.get('disable_ids') is not None else []
        if (not isinstance(raw_en, list) or not isinstance(raw_dis, list)
                or len(raw_en) > MAX_TARGETS or len(raw_dis) > MAX_TARGETS
                or any(type(x) is not int or x < 1 for x in raw_en)
                or any(type(x) is not int or x < 1 for x in raw_dis)):
            raise Problem(400, '批量启停参数格式无效')
        en_set = set(raw_en)
        dis_set = set(raw_dis) - en_set
        if not en_set and not dis_set:
            return self.reply(200, {'ok': True, 'enabled': 0, 'disabled': 0})
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            en_cnt = dis_cnt = 0
            if en_set:
                ph = ','.join('?' for _ in en_set)
                en_cnt = c.execute(
                    f"UPDATE observation_targets SET enabled=1 WHERE category!='custom' AND enabled=0 AND id IN ({ph})",
                    (*sorted(en_set),),
                ).rowcount
            if dis_set:
                ph = ','.join('?' for _ in dis_set)
                dis_cnt = c.execute(
                    f"UPDATE observation_targets SET enabled=0 WHERE category!='custom' AND enabled=1 AND id IN ({ph})",
                    (*sorted(dis_set),),
                ).rowcount
            if en_cnt or dis_cnt:
                audit(c, 'target_edit', None, target_name='全球测速点批量启停', detail=f'启用 {en_cnt} · 停用 {dis_cnt}')
        if en_cnt or dis_cnt:
            self.server.targets_changed()
        return self.reply(200, {'ok': True, 'enabled': en_cnt, 'disabled': dis_cnt})

    @route('POST', '/api/admin/targets/reorder')
    def reorder_targets(self):
        body = self.body()
        mode = body.get('mode', 'manual')
        target_ids = None
        if mode != 'auto_group':
            target_ids = body.get('target_ids')
            if (mode != 'manual' or not isinstance(target_ids, list) or not 1 <= len(target_ids) <= MAX_TARGETS
                    or any(type(x) is not int or x < 1 for x in target_ids)):
                raise Problem(400, '自定义任务排序列表无效')
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            final_ids = reorder_custom_targets(c, self.server.target_sample_counts(c), target_ids)
        self.server.targets_changed()
        return self.reply(200, {'ok': True, 'order': final_ids})

    @route('POST', '/api/admin/targets/sync-zstatic')
    def sync_cn_targets(self):
        body=self.body()
        mode=body.get('mode','dualstack')
        source=body.get('source','online')
        fallback=bool(body.get('fallback_builtin',True))
        if mode not in ('dualstack','ipv4','ipv6') or source not in ('online','builtin'):
            raise Problem(400,'同步参数无效，仅支持 dualstack / ipv4 / ipv6')
        used_source=source
        updated_at=ZSTATIC_BUILTIN_UPDATED_AT
        fallback_reason=''
        if source=='online':
            try:
                targets, updated_at=fetch_zstatic_catalog(mode=mode)
            except (RuntimeError, ValueError) as exc:
                if not fallback:
                    raise Problem(502,str(exc)) from None
                targets=builtin_zstatic_targets(mode=mode)
                used_source='builtin'
                updated_at=ZSTATIC_BUILTIN_UPDATED_AT
                fallback_reason=str(exc)
        else:
            targets=builtin_zstatic_targets(mode=mode)
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            try: stats=sync_zstatic_targets(c, targets)
            except ValueError as exc: raise Problem(400,str(exc)) from None
            audit(c,'target_sync_zstatic')
        self.server.targets_changed()
        return self.reply(200,{'ok':True,'source':used_source,'mode':mode,'updated_at':updated_at,'fallback_reason':fallback_reason,**stats})

    @route('POST', '/api/admin/targets/sync-intl')
    def sync_intl_targets_now(self):
        body=self.body()
        raw_groups=body.get('groups')
        groups=None
        if raw_groups is not None:
            if not isinstance(raw_groups,list) or not all(isinstance(g,str) for g in raw_groups):
                raise Problem(400,'groups 参数格式无效')
            groups=tuple(raw_groups)
        targets=builtin_intl_targets(groups)
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            try: stats=sync_intl_targets(c, targets)
            except ValueError as exc: raise Problem(400,str(exc)) from None
            audit(c,'target_sync_intl')
        self.server.targets_changed()
        return self.reply(200,{'ok':True,**stats})

    @route('POST', '/api/admin/targets/{id}/(edit|delete)')
    def change_target(self, target_id, action):
        tid, taction=int(target_id), action; body=self.body()
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            existing=c.execute('SELECT * FROM observation_targets WHERE id=?',(tid,)).fetchone()
            if not existing: raise Problem(404,'观测端点不存在')
            if taction=='delete':
                c.execute('DELETE FROM target_nodes WHERE target_id=?',(tid,))
                enqueue_latency_purge(c, 'target', tid)
                c.execute('DELETE FROM route_traces WHERE target_id=?',(tid,))
                c.execute('DELETE FROM route_changes WHERE target_id=?',(tid,))
                c.execute('DELETE FROM observation_targets WHERE id=?',(tid,))
                prune_overview_latency_for_target(c, tid, keep_node_ids=set())
                audit(c,'target_delete',None,target_name=f"端点「{existing['name']}」",detail=existing['category'])
            else:
                merged={k:body.get(k,existing[k]) for k in ('name','category','region','carrier','host','port','peer_node_id','trace_enabled','enabled','protocol','interval_sec','sort_order')}
                if 'target' in body: merged['target']=body['target']
                if 'node_ids' in body: merged['node_ids']=body['node_ids']
                try: cfg=validate_target(merged,allow_loopback=self.server.public_url.startswith('http://'))
                except ValueError as e: raise Problem(400,str(e)) from None
                if cfg['peer_node_id'] is not None and not c.execute('SELECT 1 FROM nodes WHERE id=?',(cfg['peer_node_id'],)).fetchone(): raise Problem(400,'绑定的目标节点不存在')
                if cfg['category']=='custom' and cfg['node_ids'] is not None:
                    bind_ids=cfg['node_ids']
                    if bind_ids:
                        ph=','.join('?' for _ in bind_ids)
                        found={r[0] for r in c.execute(f'SELECT id FROM nodes WHERE id IN ({ph})',(*bind_ids,)).fetchall()}
                        if len(found)!=len(bind_ids): raise Problem(400,'关联机器列表中包含不存在的机器')
                    c.execute('DELETE FROM target_nodes WHERE target_id=?',(tid,))
                    if bind_ids:
                        c.executemany('INSERT OR IGNORE INTO target_nodes(target_id,node_id) VALUES(?,?)',[(tid,nid) for nid in bind_ids])
                    prune_overview_latency_for_target(c, tid, keep_node_ids=set(bind_ids))
                elif cfg['category']!='custom':
                    c.execute('DELETE FROM target_nodes WHERE target_id=?',(tid,))
                    prune_overview_latency_for_target(c, tid, keep_node_ids=set())
                c.execute(
                    'UPDATE observation_targets SET name=?,category=?,region=?,carrier=?,host=?,port=?,peer_node_id=?,trace_enabled=?,enabled=?,protocol=?,interval_sec=?,sort_order=? WHERE id=?',
                    (cfg['name'],cfg['category'],cfg['region'],cfg['carrier'],cfg['host'],cfg['port'],cfg['peer_node_id'],cfg['trace_enabled'],cfg['enabled'],cfg['protocol'],cfg['interval_sec'],cfg['sort_order'],tid),
                )
                set_as_overview = body.get('set_as_overview')
                if cfg['category']=='custom' and isinstance(set_as_overview, bool):
                    active_nids = cfg['node_ids'] if cfg['node_ids'] is not None else [
                        r['node_id'] for r in c.execute('SELECT node_id FROM target_nodes WHERE target_id=?', (tid,)).fetchall()
                    ]
                    if set_as_overview:
                        apply_target_to_nodes_overview(c, tid, active_nids)
                    else:
                        remove_target_from_nodes_overview(c, tid, active_nids)
                t_det=' · '.join(x for x in (cfg['category'], cfg['region']+cfg['carrier'], cfg['protocol'].upper(), f"{cfg['interval_sec']}s") if x)
                audit(c,'target_edit',None,target_name=f"端点「{cfg['name']}」",detail=t_det)
        if taction == 'delete':
            self.server.wake_latency_purge()
        self.server.targets_changed()
        return self.reply(200,{'ok':True})

    @route('POST', '/api/admin/nodes/{id}/custom-targets')
    def save_node_custom_targets(self, node_id):
        nid=int(node_id); body=self.body()
        raw_tids=body.get('target_ids')
        if not isinstance(raw_tids,list) or len(raw_tids)>MAX_TARGETS or any(type(x) is not int or x<1 for x in raw_tids):
            raise Problem(400,'自定义任务 ID 列表格式无效')
        uniq_tids=list(dict.fromkeys(raw_tids))
        with self.server.node_mutation() as (c, prepare):
            prepare(nid)
            if not c.execute('SELECT 1 FROM nodes WHERE id=?',(nid,)).fetchone(): raise Problem(404,'机器不存在')
            if uniq_tids:
                ph=','.join('?' for _ in uniq_tids)
                found={r[0] for r in c.execute(f"SELECT id FROM observation_targets WHERE category='custom' AND id IN ({ph})",(*uniq_tids,)).fetchall()}
                if len(found)!=len(uniq_tids): raise Problem(400,'包含不存在或非自定义类别的任务')
            c.execute('DELETE FROM target_nodes WHERE node_id=?',(nid,))
            if uniq_tids:
                c.executemany('INSERT OR IGNORE INTO target_nodes(target_id,node_id) VALUES(?,?)',[(tid,nid) for tid in uniq_tids])
            prune_overview_latency_for_node(c, nid, set(uniq_tids))
            audit(c,'node_custom_targets',nid)
        self.server.targets_changed(nid)
        self.server.node_changed(nid)
        return self.reply(200,{'ok':True,'target_ids':uniq_tids})

    @route('POST', '/api/admin/nodes/{id}/overview-latency')
    def save_node_overview_targets(self, node_id):
        nid=int(node_id); body=self.body()
        with self.server.node_mutation() as (c, prepare):
            prepare(nid)
            if not c.execute('SELECT 1 FROM nodes WHERE id=?',(nid,)).fetchone(): raise Problem(404,'机器不存在')
            cfg=validate_overview_latency_payload(c, nid, body)
            save_overview_latency(c, nid, cfg)
            audit(c,'node_overview_latency',nid)
        self.server.invalidate_public_nodes()
        self.server.node_changed(nid)
        return self.reply(200,{'ok':True,'overview_latency':cfg})
