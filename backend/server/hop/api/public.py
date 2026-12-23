"""What the public pages read."""
from __future__ import annotations

import datetime
import json
import re
import time
from statistics import median
from urllib.parse import parse_qs, urlsplit

from hop.api.request import Request, encode_json
from hop.api.routes import route
from hop.catalogs.speed import build_node_speedtests, load_speed_config
from hop.checks.benchmark import query_node_benchmarks
from hop.checks.block import query_block_summaries
from hop.errors import Problem
from hop.heartbeats import BUCKET_SECONDS
from hop.monitoring.latency_settings import load_cn_latency_display, load_intl_latency_config
from hop.monitoring.load_history import per_minute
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
from hop.nodes.renewal import BEIJING_TZ
from hop.nodes.view import node_json, node_set_key, public_traffic_quota, summarize_reports
from hop.settings import load_site_branding


def _choice(args: dict[str, list[str]], key: str, default: str, allowed, error: str) -> str:
    """The value of a query argument that may be given once and only takes certain values."""
    values = args.get(key, [default])
    if len(values) != 1 or values[0] not in allowed:
        raise Problem(400, error)
    return values[0]


def _require_published(c, node_id: int) -> None:
    if not c.execute('SELECT 1 FROM nodes WHERE id=? AND published=1', (node_id,)).fetchone():
        raise Problem(404, '节点未发布或不存在')


def _published_ids(c) -> list[int]:
    return [r['id'] for r in c.execute('SELECT id FROM nodes WHERE published=1 ORDER BY id')]


def _remember(cache: dict, key, value, limit: int) -> None:
    """Store a cache entry, dropping the oldest one when the cache is full (caller holds live_lock)."""
    if key not in cache and len(cache) >= limit:
        cache.pop(next(iter(cache)))
    cache[key] = value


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
        now=int(time.time())
        is_prod=self.server.public_url.startswith('https://')
        with self.server.live_lock:
            cached=self.server.public_nodes_cache
        if is_prod and cached and now<cached[0]:
            return self.reply_encoded(cached[1])
        with self.server.connection() as c:
            rows, sort_cfg, traffic, quotas, _ = self.server._node_snapshot(c, ordered=True)
            pub_ids=[r['id'] for r in rows]
            reports=self._report_summaries(c,pub_ids)
            network=self.server.get_network_summaries(c,pub_ids)
            blocks=query_block_summaries(c,pub_ids,public=True)
            site=load_site_branding(c)
            cn_cfg=load_cn_latency_display(c)
            intl_nodes=set(load_intl_latency_config(c)['node_ids'])
        today=datetime.datetime.fromtimestamp(now, BEIJING_TZ).date()
        answer=encode_json({
            'nodes':[
                node_json(
                    r,
                    report_summary=reports.get(r['id']),
                    network_summary=network.get(r['id']),
                    traffic_summary=traffic.get(r['id']),
                    block_summary=blocks.get(r['id']),
                    traffic_quota=public_traffic_quota(quotas.get(r['id']),today),
                    cn_enabled=bool(cn_cfg['items']) and r['id'] in cn_cfg['node_ids'],
                    cn_probe_interval=cn_cfg['interval_sec'],
                    intl_enabled=r['id'] in intl_nodes,
                )
                for r in rows
            ],
            'node_sort':sort_cfg,
            'site':site,
            'cn_display':cn_cfg['items'],
            'intl_enabled':not intl_nodes.isdisjoint(pub_ids),
        })
        if is_prod:
            goes_offline=[r['last_seen']+ONLINE_SECONDS for r in rows if r['agent_hash'] and r['last_seen']]
            expires=min((at for at in goes_offline if at>now),default=now+60)
            with self.server.live_lock:
                self.server.public_nodes_cache=(min(expires,now+1),answer)
        return self.reply_encoded(answer)

    def _report_summaries(self, c, pub_ids):
        key=(node_set_key(pub_ids),*c.execute('SELECT count(*), max(collected_at) FROM node_reports').fetchone())
        with self.server.live_lock:
            cached=self.server.report_summary_cache
        if cached and cached[0]==key:
            return cached[1]
        summaries=summarize_reports(c.execute('SELECT r.node_id,r.kind,r.family,r.collected_at,r.payload FROM node_reports r JOIN nodes n ON n.id=r.node_id WHERE n.published=1').fetchall())
        with self.server.live_lock:
            self.server.report_summary_cache=(key,summaries)
        return summaries

    @route('GET', '/api/nodes/live')
    def public_live(self):
        now=int(time.time())
        is_prod=self.server.public_url.startswith('https://')
        with self.server.live_lock:
            cached=self.server.public_live_cache
        if is_prod and cached and now<cached[0]:
            return self.reply_encoded(cached[1])
        answer=encode_json(self.server.live_payload('public'))
        if is_prod:
            with self.server.live_lock:
                self.server.public_live_cache=(now+1,answer)
        return self.reply_encoded(answer)

    @route('GET', '/api/nodes/pulses')
    def public_pulses(self):
        qs=parse_qs(urlsplit(self.path).query)
        region=(qs.get('region') or [''])[0].strip()
        family=(qs.get('family') or ['ipv4'])[0].strip().lower()
        if region not in CN_PROVINCES:
            raise Problem(400,'不支持的观测省份')
        if family not in ('ipv4','ipv6'):
            raise Problem(400,'地址族仅支持 ipv4 或 ipv6')
        now=time.monotonic()
        with self.server.connection() as c:
            pub_ids=_published_ids(c)
            key=(node_set_key(pub_ids),region,family)
            with self.server.live_lock:
                version=self.server.obs_version
                cached=self.server.pulses_cache.get(key)
            if cached and (now<cached[1] if self.server.public_url.startswith('https://') else cached[0]==version):
                return self.reply_encoded(cached[2])
            pulses=build_region_pulses(c,pub_ids,region,family)
        answer=encode_json({'region':region,'family':family,'pulses':pulses})
        with self.server.live_lock:
            _remember(self.server.pulses_cache,key,(version,now+5.0,answer),128)
        return self.reply_encoded(answer)

    @route('GET', '/api/network/matrix')
    def network_matrix(self):
        with self.server.connection() as c:
            matrix=self.server.get_network_matrix(c,_published_ids(c))
        return self.reply_encoded(encode_json(matrix))

    @route(('GET', 'POST'), '/api/network/probe')
    def network_probe(self):
        start=self.command=='POST'
        pairs, force = parse_probe_pairs_post(self.body(8192)) if start else (parse_probe_pairs_query(self.path.partition('?')[2]), False)
        with self.server.connection() as c:
            res = self.server.request_peer_probes(c, pairs, force=force, enqueue=start)
        return self.reply(200, {'results': res, 'cache_seconds': PEER_PROBE_CACHE_SECONDS})

    @route('GET', '/api/nodes/{id}/latency')
    def node_latency(self, node_id):
        args=self.query_args()
        points=_choice(args,'points','1',('0','1'),'points 仅支持 0 或 1')
        window,family,scope,fmt=(_choice(args,key,default,allowed,'观测范围或地址族无效') for key,default,allowed in (
            ('range','24h',RANGE_WINDOWS),('family','ipv4',('ipv4','ipv6')),
            ('scope','all',('all','cn','intl','custom')),('fmt','v1',('v1','v2')),
        ))
        i=int(node_id)
        key=(i,window,family,scope,fmt,points)
        with self.server.live_lock:
            hit=self.server.latency_cache.get(key)
        if hit and time.monotonic()-hit[0]<20:
            return self.reply_encoded(hit[1])
        with self.server.connection() as c:
            _require_published(c,i)
            detail=build_node_latency_detail(c,i,window,family,scope=scope,compact=fmt=='v2',include_points=points=='1')
        answer=encode_json(detail)._replace(etag=None)
        with self.server.live_lock:
            _remember(self.server.latency_cache,key,(time.monotonic(),answer),64)
        return self.reply_encoded(answer)

    @route('GET', '/api/nodes/{id}/routes')
    def node_routes(self, node_id):
        i=int(node_id)
        with self.server.connection() as c:
            _require_published(c,i)
            traces=tuple(c.execute('SELECT count(*), max(measured_at) FROM route_traces WHERE node_id=?',(i,)).fetchone())
            with self.server.live_lock:
                version=(self.server.obs_version,traces)
                hit=self.server.route_detail_cache.get(i)
            if hit and hit[0]==version:
                return self.reply_encoded(hit[1])
            answer=encode_json({'routes':build_node_routes(c,i),'changes':build_node_route_changes(c,i)})
        with self.server.live_lock:
            _remember(self.server.route_detail_cache,i,(version,answer),16)
        return self.reply_encoded(answer)

    @route('GET', '/api/nodes/{id}/speedtests')
    def node_speedtests(self, node_id):
        family=_choice(self.query_args(),'family','ipv4',('ipv4','ipv6'),'测速地址族无效')
        i=int(node_id)
        with self.server.connection() as c:
            _require_published(c,i)
            detail=build_node_speedtests(c,i,family,configured_targets=load_speed_config(c)['targets'])
        return self.reply(200,detail)

    @route('GET', '/api/nodes/{id}/reports')
    def public_node_reports(self, node_id):
        return self.node_reports(int(node_id),public=True)

    @route('GET', '/api/nodes/{id}/benchmarks')
    def node_benchmarks(self, node_id):
        i=int(node_id)
        with self.server.connection() as c:
            _require_published(c,i)
            detail=query_node_benchmarks(c,i,days=30)
        return self.reply(200,detail)

    @route('GET', '/api/nodes/{id}/metrics')
    def node_metrics(self, node_id):
        windows={'live':600,'1h':3600,'4h':14400,'24h':86400,'7d':7*86400,'30d':30*86400}
        req_name=_choice(self.query_args(),'range','24h',windows,'观测范围无效')
        now=int(time.time())
        window=windows[req_name]
        i=int(node_id)
        with self.server.connection() as c:
            c.execute('BEGIN')
            _require_published(c,i)
            samples=[dict(seen_at=r['metrics_at'] or r['management_probe_at'],metrics_at=r['metrics_at'],management_probe_at=r['management_probe_at'],**telemetry_data(r)) for r in c.execute('SELECT metrics_json,management_probe_json,metrics_at,management_probe_at FROM telemetry_history WHERE node_id=? AND bucket>=? ORDER BY bucket LIMIT 8641',(i,now-window))]
        if req_name in ('live','1h'):
            with self.server.live_lock:
                live_pts=[p for p in self.server.live_telemetry.get(i,[]) if p['seen_at']>=now-window]
        if req_name=='1h':
            minutes=per_minute(live_pts)
            # What is in memory starts anew with the server; the stored history covers the time before.
            since=minutes[0]['seen_at'] if minutes else now
            return self.reply(200,{'samples':[p for p in samples if now-window<=(p['seen_at'] or 0)<since]+minutes,'step_seconds':60})
        if req_name=='live':
            samples=live_pts
            gaps = [b['seen_at'] - a['seen_at'] for a, b in zip(samples, samples[1:])]
            step = 1 if gaps and median(gaps) <= 2 else 5
            return self.reply(200,{'samples':samples,'step_seconds':step})
        return self.reply(200,{'samples':samples,'step_seconds':BUCKET_SECONDS})

    @route('GET', '/api/compare/latency')
    def compare_latency(self):
        args = self.query_args()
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
                return self.reply_encoded(hit[1])
            answer = encode_json(build_compare_latency(c, node_ids, region, req_range, family))
        with self.server.live_lock:
            # A sample may have arrived while the query was running.
            if version == self.server.obs_version:
                _remember(cache, key, (time.monotonic() + 5, answer), 128)
        return self.reply_encoded(answer)

    def node_reports(self,i,public):
        with self.server.connection() as c:
            c.execute('BEGIN')
            row=c.execute('SELECT published FROM nodes WHERE id=?',(i,)).fetchone()
            if not row or (public and not row['published']): raise Problem(404,'节点未发布或不存在')
            rows=c.execute('SELECT kind,family,collected_at,payload FROM node_reports WHERE node_id=? ORDER BY kind,family',(i,)).fetchall()
        return self.reply(200,{'reports':[dict(kind=r['kind'],family=r['family'],collected_at=r['collected_at'],data=json.loads(r['payload'])) for r in rows]})
