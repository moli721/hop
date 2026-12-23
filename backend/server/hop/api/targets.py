"""Admin: latency targets."""
from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor

from hop.api.request import Request, valid_or_400
from hop.api.routes import route
from hop.audit import audit
from hop.catalogs.intl import builtin_intl_targets, sync_intl_targets
from hop.catalogs.zstatic import (
    ZSTATIC_BUILTIN_UPDATED_AT, builtin_zstatic_targets, fetch_zstatic_catalog, sync_zstatic_targets,
)
from hop.errors import Problem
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


TARGET_FIELDS = (
    'name', 'category', 'region', 'carrier', 'host', 'port', 'peer_node_id', 'trace_enabled', 'enabled',
    'protocol', 'interval_sec', 'sort_order',
)
COUNTRY_IN_NAME = re.compile(r'(?<![A-Za-z])(HK|TW|JP|SG|US|KR|DE|GB|FR|NL|CN|MO|AU|CA|ES|AT)(?![A-Za-z])')


def _node_country(row) -> str:
    """Country code of a machine: measured by its agent, else written in its location or name."""
    country = json.loads(row['geo_json']).get('country_code') if row['geo_json'] else None
    if country and re.fullmatch(r'[A-Z]{2}', country):
        return country
    found = COUNTRY_IN_NAME.search(row['location'].upper()) or COUNTRY_IN_NAME.search(row['name'].upper())
    return found.group(1) if found else ''


def _check_target_links(c, cfg) -> None:
    """The machine a target points at and the machines that measure it must exist."""
    if cfg['peer_node_id'] is not None and not c.execute('SELECT 1 FROM nodes WHERE id=?', (cfg['peer_node_id'],)).fetchone():
        raise Problem(400, '绑定的目标节点不存在')
    if cfg['category'] == 'custom' and cfg['node_ids']:
        known = {r[0] for r in c.execute('SELECT id FROM nodes')}
        if not known.issuperset(cfg['node_ids']):
            raise Problem(400, '关联机器列表中包含不存在的机器')


def _bind_target(c, target_id: int, node_ids: list[int]) -> None:
    c.executemany('INSERT OR IGNORE INTO target_nodes(target_id,node_id) VALUES(?,?)', [(target_id, nid) for nid in node_ids])


def _audit_target(c, action: str, cfg) -> None:
    detail = ' · '.join(x for x in (
        cfg['category'], cfg['region'] + cfg['carrier'], cfg['protocol'].upper(), f"{cfg['interval_sec']}s",
    ) if x)
    audit(c, action, None, target_name=f"端点「{cfg['name']}」", detail=detail)


class TargetsApi(Request):
    def _own_addresses(self) -> dict[str, dict[str, object]]:
        """Every known address of our machines -> which machine it is and where."""
        with self.server.connection() as c:
            rows = c.execute('SELECT id, name, location, geo_json, public_ipv4, public_ipv6 FROM nodes').fetchall()
            links = dict(c.execute('SELECT forwarder_node_id, monitor_node_id FROM forwarder_node_links').fetchall())
        machines = {
            r['id']: {'country_code': _node_country(r), 'node_id': r['id'], 'node_name': r['name']} for r in rows
        }
        addresses = [(r[key], machines[r['id']]) for r in rows for key in ('public_ipv4', 'public_ipv6')]
        if links and self.app.forwarder_bridge.enabled:
            for node in self.app.forwarder_bridge.list_nodes()['nodes']:
                machine = machines.get(links.get(node['id']))
                if machine:
                    addresses.extend((node.get(key), machine) for key in ('host', 'ipv6_entry', 'ipv6_address'))
        own: dict[str, dict[str, object]] = {}
        for address, machine in addresses:
            own.setdefault(canonical_target_host(address), machine)
        own.pop('', None)
        return own

    def _host_country(self, host: str) -> str:
        ip = resolve_global_target_ip(host)
        try:
            country = str(self.app.geo_lookup_fn(ip) or '').strip().upper() if ip else ''
        except Exception:
            country = ''
        return country if re.fullmatch(r'[A-Z]{2}', country) else ''

    def _host_countries(self, hosts: list[str]) -> dict[str, str]:
        """Country codes of hosts, looked up at most once a week (every 10 minutes while unknown)."""
        now, cache, countries = time.time(), self.app.target_geo_cache, {}
        with self.app.live_lock:
            for host in hosts:
                country, at = cache.get(host, ('', 0.0))
                if now - at < (7 * 86400 if country else 600):
                    countries[host] = country
        missing = [host for host in hosts if host not in countries]
        if missing:
            with ThreadPoolExecutor(max_workers=min(4, len(missing))) as pool:
                found = dict(zip(missing, pool.map(self._host_country, missing)))
            with self.app.live_lock:
                if len(cache) > 1024:
                    for host, _ in sorted(cache.items(), key=lambda kv: kv[1][1])[:128]:
                        del cache[host]
                cache.update({host: (country, now) for host, country in found.items()})
            countries.update(found)
        return countries

    @route('POST', '/api/admin/resolve-targets')
    def resolve_targets(self) -> None:
        """Resolve landing target hosts against all Hop nodes (including unlinked) and cached GeoIP."""
        hosts = self.body(16384).get('hosts')
        if not isinstance(hosts, list):
            raise Problem(400, 'hosts 须为数组')
        asked = {h.strip().lower(): canonical_target_host(h) for h in hosts[:64] if isinstance(h, str)}
        asked = {name: host for name, host in asked.items() if host}
        found = self._own_addresses() if asked else {}
        others = [host for host in dict.fromkeys(asked.values()) if host not in found]
        found.update((host, {'country_code': country}) for host, country in self._host_countries(others).items() if country)
        out = {}
        for name, host in asked.items():
            if host in found:
                out[name] = out[host] = found[host]
        return self.reply(200, {'ok': True, 'targets': out})

    @route('GET', '/api/admin/latency/cn-display')
    def cn_latency_settings(self):
        with self.server.connection() as c:
            cfg=load_cn_latency_display(c)
        return self.reply(200,{
            **cfg,
            'max_fast_provinces': MAX_FAST_CN_PROVINCES,
            'provinces': list(CN_PROVINCES),
            'carriers': list(CN_DISPLAY_CARRIERS),
        })

    @route('POST', '/api/admin/latency/cn-display')
    def save_cn_latency_settings(self):
        body=self.body()
        with self.transaction() as c:
            cfg=valid_or_400(validate_cn_latency_display, c, body, load_cn_latency_display(c))
            save_cn_latency_display(c,cfg)
            audit(c,'cn_latency_display_save')
        self.server.targets_changed()
        return self.reply(200,{'ok':True,**cfg})

    @route('GET', '/api/admin/latency/intl-config')
    def intl_latency_settings(self):
        with self.server.connection() as c:
            cfg=load_intl_latency_config(c)
            intl_cnt=c.execute("SELECT count(*) FROM observation_targets WHERE category='intl' AND enabled=1").fetchone()[0]
        return self.reply(200,{
            **cfg,
            'target_count': intl_cnt,
        })

    @route('POST', '/api/admin/latency/intl-config')
    def save_intl_latency_settings(self):
        body=self.body()
        with self.transaction() as c:
            cfg=valid_or_400(validate_intl_latency_config,c,body,load_intl_latency_config(c))
            save_intl_latency_config(c,cfg)
            audit(c,'intl_latency_config_save',detail=f"{len(cfg['node_ids'])} 台机器，每 {cfg['interval_sec']//60} 分钟" if cfg['node_ids'] else '关闭')
        self.server.targets_changed()
        return self.reply(200,{'ok':True,**cfg})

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
                online=nr['agent_hash'] and seen and now_ep-seen<ONLINE_SECONDS
                node_eps.append({
                    **{key:nr[key] for key in ('id','name','location')},
                    'status': 'online' if online else 'offline' if seen else 'pending',
                    'ipv4': nr['public_ipv4'] or '',
                    'ipv6': nr['public_ipv6'] or '',
                })
        def _target_out(r):
            v4,v6=(counts.get(r['id'],{}).get(family,0) for family in ('ipv4','ipv6'))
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
        body=self.body()
        cfg=valid_or_400(validate_target,body,allow_loopback=self.server.public_url.startswith('http://'))
        with self.transaction() as c:
            if c.execute('SELECT count(*) FROM observation_targets').fetchone()[0]>=MAX_TARGETS: raise Problem(400,f'观测端点最多支持 {MAX_TARGETS} 个，请先删除不用的自定义任务或测速点')
            _check_target_links(c,cfg)
            existing = custom_target_rows(c) if cfg['category']=='custom' and not cfg['sort_order'] else []
            tid=next_target_id(c)
            c.execute(
                f"INSERT INTO observation_targets(id,created_at,{','.join(TARGET_FIELDS)}) VALUES(?,?{',?'*len(TARGET_FIELDS)})",
                (tid,int(time.time()),*(cfg[key] for key in TARGET_FIELDS)),
            )
            if any(int(r['sort_order'] or 0) > 0 for r in existing):
                ordered = ordered_custom_targets(existing, self.server.target_sample_counts(c))
                ids = [t['id'] for t in ordered]
                pos = len(ids)
                if infer_custom_target_family(cfg['host'], cfg['name']) == 'ipv4':
                    pos = max((i for i, t in enumerate(ordered, 1) if t['family'] == 'ipv4'), default=0)
                ids.insert(pos, tid)
                save_custom_order(c, ids)
            if cfg['category']=='custom' and cfg['node_ids']:
                _bind_target(c,tid,cfg['node_ids'])
                if body.get('set_as_overview') is True:
                    apply_target_to_nodes_overview(c, tid, cfg['node_ids'])
            _audit_target(c,'target_create',cfg)
        self.server.targets_changed()
        return self.reply(201,{'id':tid})

    @route('POST', '/api/admin/targets/batch-toggle')
    def toggle_targets(self):
        body = self.body()
        chosen = [body[key] if body.get(key) is not None else [] for key in ('enable_ids', 'disable_ids')]
        if any(not isinstance(ids, list) or len(ids) > MAX_TARGETS or any(type(x) is not int or x < 1 for x in ids)
               for ids in chosen):
            raise Problem(400, '批量启停参数格式无效')
        enable, disable = set(chosen[0]), set(chosen[1]) - set(chosen[0])
        if not enable and not disable:
            return self.reply(200, {'ok': True, 'enabled': 0, 'disabled': 0})
        with self.transaction() as c:
            enabled, disabled = (
                c.execute(
                    "UPDATE observation_targets SET enabled=? WHERE category!='custom' AND enabled!=? "
                    f"AND id IN ({','.join('?' for _ in ids)})",
                    (value, value, *ids),
                ).rowcount
                for value, ids in ((1, enable), (0, disable))
            )
            if enabled or disabled:
                audit(c, 'target_edit', None, target_name='全球测速点批量启停', detail=f'启用 {enabled} · 停用 {disabled}')
        if enabled or disabled:
            self.server.targets_changed()
        return self.reply(200, {'ok': True, 'enabled': enabled, 'disabled': disabled})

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
        with self.transaction() as c:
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
        updated_at,fallback_reason=ZSTATIC_BUILTIN_UPDATED_AT,''
        if source=='online':
            try:
                targets, updated_at=fetch_zstatic_catalog(mode=mode)
            except (RuntimeError, ValueError) as exc:
                if not fallback:
                    raise Problem(502,str(exc)) from None
                source,fallback_reason='builtin',str(exc)
        if source=='builtin':
            targets=builtin_zstatic_targets(mode=mode)
        with self.transaction() as c:
            stats=valid_or_400(sync_zstatic_targets, c, targets)
            audit(c,'target_sync_zstatic')
        self.server.targets_changed()
        return self.reply(200,{'ok':True,'source':source,'mode':mode,'updated_at':updated_at,'fallback_reason':fallback_reason,**stats})

    @route('POST', '/api/admin/targets/sync-intl')
    def sync_intl_targets_now(self):
        body=self.body()
        groups=body.get('groups')
        if groups is not None and not (isinstance(groups,list) and all(isinstance(g,str) for g in groups)):
            raise Problem(400,'groups 参数格式无效')
        targets=builtin_intl_targets(groups)
        with self.transaction() as c:
            stats=valid_or_400(sync_intl_targets, c, targets)
            audit(c,'target_sync_intl')
        self.server.targets_changed()
        return self.reply(200,{'ok':True,**stats})

    @route('POST', '/api/admin/targets/{id}/(edit|delete)')
    def change_target(self, target_id, action):
        tid=int(target_id); body=self.body()
        with self.transaction() as c:
            existing=c.execute('SELECT * FROM observation_targets WHERE id=?',(tid,)).fetchone()
            if not existing: raise Problem(404,'观测端点不存在')
            if action=='delete':
                c.execute('DELETE FROM target_nodes WHERE target_id=?',(tid,))
                enqueue_latency_purge(c, 'target', tid)
                c.execute('DELETE FROM route_traces WHERE target_id=?',(tid,))
                c.execute('DELETE FROM route_changes WHERE target_id=?',(tid,))
                c.execute('DELETE FROM observation_targets WHERE id=?',(tid,))
                prune_overview_latency_for_target(c, tid, keep_node_ids=set())
                audit(c,'target_delete',None,target_name=f"端点「{existing['name']}」",detail=existing['category'])
            else:
                merged={**{key:existing[key] for key in TARGET_FIELDS},**body}
                cfg=valid_or_400(validate_target,merged,allow_loopback=self.server.public_url.startswith('http://'))
                _check_target_links(c,cfg)
                bound=cfg['node_ids'] if cfg['category']=='custom' else []
                if bound is not None:
                    c.execute('DELETE FROM target_nodes WHERE target_id=?',(tid,))
                    _bind_target(c,tid,bound)
                    prune_overview_latency_for_target(c, tid, keep_node_ids=set(bound))
                c.execute(
                    f"UPDATE observation_targets SET {','.join(f'{key}=?' for key in TARGET_FIELDS)} WHERE id=?",
                    (*(cfg[key] for key in TARGET_FIELDS),tid),
                )
                set_as_overview = body.get('set_as_overview')
                if cfg['category']=='custom' and isinstance(set_as_overview, bool):
                    if bound is None:
                        bound = [r[0] for r in c.execute('SELECT node_id FROM target_nodes WHERE target_id=?', (tid,))]
                    change = apply_target_to_nodes_overview if set_as_overview else remove_target_from_nodes_overview
                    change(c, tid, bound)
                _audit_target(c,'target_edit',cfg)
        if action == 'delete':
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
            known={r[0] for r in c.execute("SELECT id FROM observation_targets WHERE category='custom'")}
            if not known.issuperset(uniq_tids): raise Problem(400,'包含不存在或非自定义类别的任务')
            c.execute('DELETE FROM target_nodes WHERE node_id=?',(nid,))
            c.executemany('INSERT INTO target_nodes(target_id,node_id) VALUES(?,?)',[(tid,nid) for tid in uniq_tids])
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
