"""What the public pages read."""
from __future__ import annotations

import datetime
import gzip
import json
import re
import time
from statistics import median
from urllib.parse import parse_qs, urlsplit

from hop.api.request import Request, weak_etag
from hop.api.routes import route
from hop.catalogs.speed import build_node_speedtests, load_speed_config
from hop.checks.benchmark import query_node_benchmarks
from hop.checks.block import query_block_summaries
from hop.errors import Problem
from hop.heartbeats import BUCKET_SECONDS, LIVE_TELEMETRY_LIMIT
from hop.monitoring.latency_settings import load_cn_latency_display, load_intl_latency_config
from hop.monitoring.observations import (
    RANGE_WINDOWS, build_compare_latency, build_node_latency_detail, build_node_route_changes,
    build_node_routes, build_region_pulses,
)
from hop.monitoring.peer_probes import (
    PEER_PROBE_CACHE_SECONDS, parse_probe_pairs_post, parse_probe_pairs_query,
)
from hop.monitoring.traffic_ledger import CN_PROVINCES
from hop.nodes.agents import ONLINE_SECONDS
from hop.nodes.fields import telemetry_data
from hop.nodes.view import node_json, node_set_key, public_traffic_quota, summarize_reports
from hop.settings import load_site_branding


class PublicApi(Request):
    @route('GET', '/api/nodes/stream')
    @route('GET', '/api/admin/stream', own_auth=True)
    def live_stream(self):
        path = self.path.split('?', 1)[0]
        admin = path == '/api/admin/stream'
        if admin:
            self.admin_auth()
        return self.server.sse.attach(self, 'admin' if admin else 'public')

    @route(('GET', 'HEAD'), '/healthz')
    def health(self):
        with self.server.connection() as c:
            c.execute('SELECT 1 FROM nodes LIMIT 1').fetchone()
        return self.reply(200, {'ok': True})

    @route(('GET', 'HEAD'), '/api/nodes')
    def public_nodes(self):
        with self.server.connection() as c:
            now_epoch=int(time.time())
            is_prod=self.server.public_url.startswith('https://')
            if is_prod:
                with self.server.live_lock:
                    pnc=self.server.public_nodes_cache
                if pnc and now_epoch<pnc[0]:
                    return self.send_blob(200,pnc[1],'application/json; charset=utf-8',precompressed_gzip=pnc[2],etag=pnc[3])
            rows, sort_cfg, traffic_summaries, quotas_raw, _ = self.server._node_snapshot(c, ordered=True)
            pub_ids=[r['id'] for r in rows]
            t_key=node_set_key(pub_ids)
            if not rows:
                summaries={}
            else:
                rep_sig=tuple(c.execute('SELECT count(*), coalesce(max(collected_at),0) FROM node_reports').fetchone())
                with self.server.live_lock:
                    rc=self.server.report_summary_cache
                if rc and rc[0]==(t_key,rep_sig):
                    summaries=rc[1]
                else:
                    summaries=summarize_reports(c.execute('SELECT r.node_id,r.kind,r.family,r.collected_at,r.payload FROM node_reports r JOIN nodes n ON n.id=r.node_id WHERE n.published=1').fetchall())
                    with self.server.live_lock:
                        self.server.report_summary_cache=((t_key,rep_sig),summaries)
            net_summaries=self.server.get_network_summaries(c,pub_ids) if rows else {}
            block_summaries=query_block_summaries(c,pub_ids,public=True) if rows else {}
            site_cfg=load_site_branding(c)
            cn_cfg=load_cn_latency_display(c)
            intl_cfg=load_intl_latency_config(c)
        cn_disp=cn_cfg['items']
        cn_node_set=set(cn_cfg['node_ids'])
        cn_iv_val=int(cn_cfg['interval_sec'])
        intl_set=set(intl_cfg['node_ids'])
        today_bj=datetime.datetime.fromtimestamp(now_epoch, datetime.timezone(datetime.timedelta(hours=8))).date()
        payload={
            'nodes':[
                node_json(
                    r,
                    report_summary=summaries.get(r['id']),
                    network_summary=net_summaries.get(r['id']),
                    traffic_summary=traffic_summaries.get(r['id']),
                    block_summary=block_summaries.get(r['id']),
                    traffic_quota=public_traffic_quota(quotas_raw.get(r['id']),today_bj),
                    cn_enabled=bool(cn_disp) and (r['id'] in cn_node_set),
                    cn_probe_interval=cn_iv_val,
                    intl_enabled=r['id'] in intl_set,
                )
                for r in rows
            ],
            'node_sort':sort_cfg,
            'site':site_cfg,
            'cn_display':cn_disp,
            'intl_enabled':any(r['id'] in intl_set for r in rows),
        }
        raw_bytes=json.dumps(payload,ensure_ascii=False,separators=(',',':')).encode('utf-8')
        gz_bytes=gzip.compress(raw_bytes,compresslevel=5) if len(raw_bytes)>1400 else None
        etag=weak_etag(raw_bytes)
        if is_prod:
            next_off=min((int(r['last_seen'])+ONLINE_SECONDS for r in rows if r['agent_hash'] and r['last_seen'] and now_epoch-r['last_seen']<ONLINE_SECONDS),default=now_epoch+60)
            with self.server.live_lock:
                self.server.public_nodes_cache=(min(next_off,now_epoch+1),raw_bytes,gz_bytes,etag)
        return self.send_blob(200,raw_bytes,'application/json; charset=utf-8',precompressed_gzip=gz_bytes,etag=etag)

    @route('GET', '/api/nodes/live')
    def public_live(self):
        now_epoch=int(time.time())
        is_prod=self.server.public_url.startswith('https://')
        if is_prod:
            with self.server.live_lock:
                plc=self.server.public_live_cache
            if plc and now_epoch<plc[0]:
                return self.send_blob(200,plc[1],'application/json; charset=utf-8',precompressed_gzip=plc[2],etag=plc[3])
        payload = self.server.live_payload('public')
        raw_bytes=json.dumps(payload,ensure_ascii=False,separators=(',',':')).encode('utf-8')
        gz_bytes=gzip.compress(raw_bytes,compresslevel=5) if len(raw_bytes)>1400 else None
        etag=weak_etag(raw_bytes)
        if is_prod:
            with self.server.live_lock:
                self.server.public_live_cache=(now_epoch+1,raw_bytes,gz_bytes,etag)
        return self.send_blob(200,raw_bytes,'application/json; charset=utf-8',precompressed_gzip=gz_bytes,etag=etag)

    @route('GET', '/api/nodes/pulses')
    def public_pulses(self):
        qs=parse_qs(urlsplit(self.path).query)
        region=(qs.get('region') or [''])[0].strip()
        family=(qs.get('family') or ['ipv4'])[0].strip().lower()
        if region not in CN_PROVINCES:
            raise Problem(400,'不支持的观测省份')
        if family not in ('ipv4','ipv6'):
            raise Problem(400,'地址族仅支持 ipv4 或 ipv6')
        now_mono=time.monotonic()
        is_prod=self.server.public_url.startswith('https://')
        with self.server.connection() as c:
            pub_ids=[r['id'] for r in c.execute('SELECT id FROM nodes WHERE published=1 ORDER BY id').fetchall()]
            t_key=node_set_key(pub_ids)
            with self.server.live_lock:
                cur_ver=self.server.obs_version
                ckey=(t_key,region,family)
                p_cached=self.server.pulses_cache.get(ckey)
            if p_cached and ((not is_prod and p_cached[0]==cur_ver) or (is_prod and now_mono<p_cached[1])):
                return self.send_blob(200,p_cached[2],'application/json; charset=utf-8',precompressed_gzip=p_cached[3],etag=p_cached[4])
            pulses=build_region_pulses(c,pub_ids,region,family)
        raw_bytes=json.dumps({'region':region,'family':family,'pulses':pulses},ensure_ascii=False,separators=(',',':')).encode('utf-8')
        gz_bytes=gzip.compress(raw_bytes,compresslevel=5) if len(raw_bytes)>1400 else None
        etag=weak_etag(raw_bytes)
        with self.server.live_lock:
            if len(self.server.pulses_cache)>128:
                self.server.pulses_cache.clear()
            self.server.pulses_cache[(t_key,region,family)]=(cur_ver,now_mono+5.0,raw_bytes,gz_bytes,etag)
        return self.send_blob(200,raw_bytes,'application/json; charset=utf-8',precompressed_gzip=gz_bytes,etag=etag)

    @route('GET', '/api/network/matrix')
    def network_matrix(self):
        with self.server.connection() as c:
            pub_ids=[r['id'] for r in c.execute('SELECT id FROM nodes WHERE published=1 ORDER BY id').fetchall()]
            matrix=self.server.get_network_matrix(c,pub_ids)
        raw_bytes=json.dumps(matrix,ensure_ascii=False,separators=(',',':')).encode('utf-8')
        gz_bytes=gzip.compress(raw_bytes,compresslevel=5) if len(raw_bytes)>1400 else None
        return self.send_blob(200,raw_bytes,'application/json; charset=utf-8',precompressed_gzip=gz_bytes,etag=weak_etag(raw_bytes))

    @route(('GET', 'POST'), '/api/network/probe')
    def network_probe(self):
        method = self.command
        if method=='POST':
            pairs, force = parse_probe_pairs_post(self.body(8192))
            with self.server.connection() as c:
                res = self.server.request_peer_probes(c, pairs, force=force, enqueue=True)
            return self.reply(200, {'results': res, 'cache_seconds': PEER_PROBE_CACHE_SECONDS})
        pairs = parse_probe_pairs_query(self.path.partition('?')[2])
        with self.server.connection() as c:
            res = self.server.request_peer_probes(c, pairs, force=False, enqueue=False)
        return self.reply(200, {'results': res, 'cache_seconds': PEER_PROBE_CACHE_SECONDS})

    @route('GET', '/api/nodes/{id}/latency')
    def node_latency(self, node_id):
        try: args=parse_qs(self.path.partition('?')[2],keep_blank_values=True,max_num_fields=8)
        except ValueError: raise Problem(400,'观测参数过多')
        req_range=args.get('range',['24h'])
        req_family=args.get('family',['ipv4'])
        req_scope=args.get('scope',['all'])
        req_fmt=args.get('fmt',['v1'])
        req_points=args.get('points',['1'])
        if req_points not in (['0'],['1']): raise Problem(400,'points 仅支持 0 或 1')
        if req_range not in (['1h'],['live'],['4h'],['6h'],['24h'],['7d'],['30d']) or req_family not in (['ipv4'],['ipv6']) or req_scope not in (['all'],['cn'],['intl'],['custom']) or req_fmt not in (['v1'],['v2']): raise Problem(400,'观测范围或地址族无效')
        i=int(node_id)
        ckey=(i,req_range[0],req_family[0],req_scope[0],req_fmt[0],req_points[0])
        with self.server.live_lock:
            hit=self.server.latency_cache.get(ckey)
        if hit and time.monotonic()-hit[0]<20:
            return self.reply(200,hit[1])
        with self.server.connection() as c:
            if not c.execute('SELECT 1 FROM nodes WHERE id=? AND published=1',(i,)).fetchone(): raise Problem(404,'节点未发布或不存在')
            detail=build_node_latency_detail(c,i,req_range[0],req_family[0],scope=req_scope[0],
                                             compact=req_fmt[0]=='v2',include_points=req_points[0]!='0')
        with self.server.live_lock:
            if len(self.server.latency_cache)>64: self.server.latency_cache.clear()
            self.server.latency_cache[ckey]=(time.monotonic(),detail)
        return self.reply(200,detail)

    @route('GET', '/api/nodes/{id}/routes')
    def node_routes(self, node_id):
        i=int(node_id)
        with self.server.connection() as c:
            if not c.execute('SELECT 1 FROM nodes WHERE id=? AND published=1',(i,)).fetchone(): raise Problem(404,'节点未发布或不存在')
            rt_sig=tuple(c.execute('SELECT count(*), coalesce(max(measured_at),0) FROM route_traces WHERE node_id=?',(i,)).fetchone())
            with self.server.live_lock:
                cache_sig=(self.server.obs_version,rt_sig)
                hit=self.server.route_detail_cache.get(i)
            if hit and hit[0]==cache_sig:
                return self.send_blob(200,hit[1],'application/json; charset=utf-8',precompressed_gzip=hit[2],etag=hit[3])
            routes=build_node_routes(c,i)
            changes=build_node_route_changes(c,i)
        raw_bytes=json.dumps({'routes':routes,'changes':changes},ensure_ascii=False,separators=(',',':')).encode('utf-8')
        gz_bytes=gzip.compress(raw_bytes,compresslevel=5) if len(raw_bytes)>1400 else None
        etag=weak_etag(raw_bytes)
        with self.server.live_lock:
            if len(self.server.route_detail_cache)>=16:
                oldest_key=next(iter(self.server.route_detail_cache),None)
                if oldest_key is not None:
                    self.server.route_detail_cache.pop(oldest_key,None)
            self.server.route_detail_cache[i]=(cache_sig,raw_bytes,gz_bytes,etag)
        return self.send_blob(200,raw_bytes,'application/json; charset=utf-8',precompressed_gzip=gz_bytes,etag=etag)

    @route('GET', '/api/nodes/{id}/speedtests')
    def node_speedtests(self, node_id):
        try: args=parse_qs(self.path.partition('?')[2],keep_blank_values=True,max_num_fields=8)
        except ValueError: raise Problem(400,'观测参数过多')
        req_family=args.get('family',['ipv4'])
        if req_family not in (['ipv4'],['ipv6']): raise Problem(400,'测速地址族无效')
        with self.server.connection() as c:
            i=int(node_id)
            if not c.execute('SELECT 1 FROM nodes WHERE id=? AND published=1',(i,)).fetchone(): raise Problem(404,'节点未发布或不存在')
            scfg=load_speed_config(c)
            detail=build_node_speedtests(c,i,req_family[0],configured_targets=scfg['targets'])
        return self.reply(200,detail)

    @route('GET', '/api/nodes/{id}/reports')
    def public_node_reports(self, node_id):
        return self.node_reports(int(node_id),public=True)

    @route('GET', '/api/nodes/{id}/benchmarks')
    def node_benchmarks(self, node_id):
        with self.server.connection() as c:
            i=int(node_id)
            if not c.execute('SELECT 1 FROM nodes WHERE id=? AND published=1',(i,)).fetchone(): raise Problem(404,'节点未发布或不存在')
            detail=query_node_benchmarks(c,i,days=30)
        return self.reply(200,detail)

    @route('GET', '/api/nodes/{id}/metrics')
    def node_metrics(self, node_id):
        try: args=parse_qs(self.path.partition('?')[2],keep_blank_values=True,max_num_fields=8)
        except ValueError: raise Problem(400,'观测参数过多')
        requested=args.get('range',['24h'])
        if requested not in (['live'],['1h'],['4h'],['24h'],['7d'],['30d']): raise Problem(400,'观测范围无效')
        req_name=requested[0]
        now=int(time.time())
        window={'live':3600,'1h':3600,'4h':14400,'24h':86400,'7d':7*86400,'30d':30*86400}[req_name]
        with self.server.connection() as c:
            c.execute('BEGIN')
            i=int(node_id); published=c.execute('SELECT 1 FROM nodes WHERE id=? AND published=1',(i,)).fetchone()
            if not published: raise Problem(404,'节点未发布或不存在')
            samples=[dict(seen_at=r['metrics_at'] or r['management_probe_at'],metrics_at=r['metrics_at'],management_probe_at=r['management_probe_at'],**telemetry_data(r)) for r in c.execute('SELECT metrics_json,management_probe_json,metrics_at,management_probe_at FROM telemetry_history WHERE node_id=? AND bucket>=? ORDER BY bucket LIMIT 8641',(i,now-window))]
        if req_name=='live':
            cutoff=now-window
            with self.server.live_lock:
                live_pts=[p for p in self.server.live_telemetry.get(i,[]) if p['seen_at']>=cutoff]
            if live_pts:
                merged={p['seen_at']:p for p in samples if p['seen_at'] is not None and p['seen_at']>=cutoff}
                for p in live_pts: merged[p['seen_at']]=p
                samples=[merged[k] for k in sorted(merged)][-LIVE_TELEMETRY_LIMIT:]
            gaps = [b['seen_at'] - a['seen_at'] for a, b in zip(samples, samples[1:])]
            step = 1 if gaps and median(gaps) <= 2 else 5
            return self.reply(200,{'samples':samples,'step_seconds':step})
        return self.reply(200,{'samples':samples,'step_seconds':BUCKET_SECONDS})

    @route('GET', '/api/compare/latency')
    def compare_latency(self):
        try:
            args = parse_qs(urlsplit(self.path).query, keep_blank_values=True, max_num_fields=8)
        except ValueError:
            raise Problem(400, '观测参数过多')
        if any(len(values) != 1 for values in args.values()):
            raise Problem(400, '观测参数重复')
        region = args.get('region', [''])[0]
        family = args.get('family', ['ipv4'])[0]
        req_range = args.get('range', ['24h'])[0]
        if region not in CN_PROVINCES:
            raise Problem(400, '不支持的观测省份')
        if family not in ('ipv4', 'ipv6'):
            raise Problem(400, '地址族仅支持 ipv4 或 ipv6')
        if req_range not in RANGE_WINDOWS:
            raise Problem(400, '观测范围无效')
        parts = args.get('nodes', [''])[0].split(',')
        if not all(re.fullmatch(r'[1-9][0-9]{0,14}', part) for part in parts):
            raise Problem(400, '节点 ID 必须为正整数')
        requested = list(dict.fromkeys(map(int, parts)))
        if len(requested) > 5:
            raise Problem(400, '最多选择 5 个节点')

        cache = self.server.compare_latency_cache
        with self.server.connection() as c:
            # Check publication before every cache lookup, including hits.
            placeholders = ','.join('?' for _ in requested)
            published = {r['id'] for r in c.execute(
                f'SELECT id FROM nodes WHERE published=1 AND id IN ({placeholders})', requested,
            )}
            node_ids = [nid for nid in requested if nid in published]
            key = (tuple(node_ids), region, req_range, family)
            with self.server.live_lock:
                version = self.server.obs_version
                hit = cache.get(key)
            if hit and time.monotonic() < hit[0]:
                return self.send_blob(200, hit[1], 'application/json; charset=utf-8',
                                      precompressed_gzip=hit[2], etag=hit[3])
            detail = build_compare_latency(c, node_ids, region, req_range, family)
        raw = json.dumps(detail, ensure_ascii=False, separators=(',', ':')).encode()
        gz = gzip.compress(raw, compresslevel=5) if len(raw) > 1400 else None
        etag = weak_etag(raw)
        with self.server.live_lock:
            # A sample may have arrived while the query was running.
            if version == self.server.obs_version:
                if len(cache) >= 128 and key not in cache:
                    cache.pop(next(iter(cache)))
                cache[key] = (time.monotonic() + 5, raw, gz, etag)
        return self.send_blob(200, raw, 'application/json; charset=utf-8', precompressed_gzip=gz, etag=etag)

    def node_reports(self,i,public):
        with self.server.connection() as c:
            c.execute('BEGIN')
            row=c.execute('SELECT published FROM nodes WHERE id=?',(i,)).fetchone()
            if not row or (public and not row['published']): raise Problem(404,'节点未发布或不存在')
            rows=c.execute('SELECT kind,family,collected_at,payload FROM node_reports WHERE node_id=? ORDER BY kind,family',(i,)).fetchall()
        return self.reply(200,{'reports':[dict(kind=r['kind'],family=r['family'],collected_at=r['collected_at'],data=json.loads(r['payload'])) for r in rows]})
