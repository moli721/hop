"""Admin: machines."""
from __future__ import annotations

import json
import re
import time
from urllib.parse import parse_qs, urlsplit

from hop.accounts import TOKEN_RE, digest, secret
from hop.api.forwarding import without_secret
from hop.api.request import Request, valid_or_400
from hop.api.routes import route
from hop.audit import audit
from hop.checks.block import query_block_summaries
from hop.checks.tasks import bump_node_trigger
from hop.errors import Problem
from hop.forwarding.engine import EngineError
from hop.forwarding.nodes import (
    check_jump_host, forwarding_details, remove_forwarding, validate_connection, validate_ssh_connection,
)
from hop.heartbeats import BUCKET_SECONDS, HISTORY_SECONDS
from hop.monitoring.traffic_ledger import (
    TEST_KEYS, TEST_NAMES, apply_cycle_used_target, nodes_running, parse_tests_config, parse_traffic_config,
    query_daily_traffic_ledger, serialize_tests_config, serialize_traffic_config, validate_tests_config, validate_traffic_config,
)
from hop.nodes.agents import REGISTER_SECONDS, parse_semver
from hop.nodes.enrollment import (
    build_monitor_install_shell, enrollment_preset, insert_node, new_node_settings, pack_preset, store_enrollment,
)
from hop.nodes.fields import auto_group_from_geo, node_fields, telemetry_data, text
from hop.nodes.removal import delete_node_records
from hop.nodes.renewal import expiry_fields
from hop.nodes.sorting import (
    load_node_sort_config, save_node_sort_config, sort_node_rows, validate_node_sort_payload,
)
from hop.nodes.view import node_json
from hop.schema import stored_dict, write_setting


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
        engine = self.app.engine
        with self.app.connection() as c:
            rows, sort_cfg, traffic, quotas, _ = self.app._node_snapshot(c, admin=True, ordered=True)
            blocks = query_block_summaries(c, [r['id'] for r in rows], public=False)
            forwarding = forwarding_details(c) if engine.enabled else {}
        return self.reply(200, {
            'nodes': [node_json(
                row, True, traffic_summary=traffic.get(row['id']), block_summary=blocks.get(row['id']),
                latest_agent_version=self.app.latest_agent_version, traffic_quota=quotas.get(row['id']),
                forwarding=forwarding.get(row['id']), show_addresses=self.app.engine.enabled,
            ) for row in rows],
            'node_sort': sort_cfg, 'public_url': self.app.public_url,
            'latest_agent_version': self.app.latest_agent_version,
            'forwarding_enabled': engine.enabled, 'forwarding_online': engine.online(),
        })

    def _enrollment_preset(self, body: dict, mode: str) -> dict:
        """The settings a new machine starts with; with forwarding_config it also gets forwarding."""
        if mode not in ('probe_only', 'full'):
            raise Problem(400, '无效的接入模式')
        preset = enrollment_preset(body)
        if mode == 'full':
            self._need_forwarding()
            preset['forwarding_config'] = validate_connection(body.get('forwarding_config'), allow_auto=True)
        return preset

    @route('POST', '/api/admin/enrollments')
    def add_enrollment(self):
        ebody=self.body(); now=int(time.time()); token=secret(); deadline=now+REGISTER_SECONDS
        mode = ebody.get('access_mode') or ('full' if self.app.engine.enabled else 'probe_only')
        auto_pub=ebody.get('auto_publish', True)
        if type(auto_pub) is not bool: raise Problem(400,'auto_publish 格式错误')
        preset = self._enrollment_preset(ebody, mode)
        with self.transaction() as c:
            if mode == 'full': check_jump_host(c, preset['forwarding_config'])
            store_enrollment(c, token, now, deadline, auto_pub, preset)
        return self.reply(200, {
            'token': token, 'expires_at': deadline, 'public_url': self.server.public_url, 'auto_publish': auto_pub,
            'preset': preset, 'access_mode': mode, 'command': build_monitor_install_shell(self.server.public_url, token),
        })

    @route('POST', '/api/admin/enrollments/preset')
    def change_enrollment_preset(self):
        """Change what a command that was already handed out will do."""
        ebody=self.body(); now=int(time.time()); token=ebody.get('token')
        if not isinstance(token,str) or not TOKEN_RE.fullmatch(token): raise Problem(400,'接入令牌格式无效')
        auto_pub=ebody.get('auto_publish', True)
        if type(auto_pub) is not bool: raise Problem(400,'auto_publish 格式错误')
        with self.transaction() as c:
            row=c.execute('SELECT preset_json FROM quick_enrollments WHERE hash=? AND expires>?',(digest(token),now)).fetchone()
            if row is None: raise Problem(404,'接入令牌已使用或已过期，请重新生成命令')
            mode = ebody.get('access_mode') or ('full' if stored_dict(row['preset_json']).get('forwarding_config') else 'probe_only')
            preset = self._enrollment_preset(ebody, mode)
            if mode == 'full': check_jump_host(c, preset['forwarding_config'])
            c.execute('UPDATE quick_enrollments SET auto_publish=?, preset_json=? WHERE hash=?',(auto_pub,pack_preset(preset),digest(token)))
        return self.reply(200,{'ok':True,'auto_publish':auto_pub,'preset':preset,'access_mode':mode})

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
            # An automatic order is stored too: the forwarding pages list machines by it.
            c.executemany('UPDATE nodes SET sort_order=? WHERE id=?', enumerate(final_order, start=1))
            save_node_sort_config(c, cfg)
            audit(c, 'node_sort')
        self.server.invalidate_public_nodes()
        self.server.node_changed()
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

    @route('POST', '/api/admin/nodes/tests')
    def switch_test(self):
        """Tick one check on some machines and untick it on others; what is not named stays as it is."""
        body=self.body(65536)
        key=body.get('test')
        if key not in TEST_KEYS: raise Problem(400,'检测项目无效')
        wanted={nid:name=='on' for name in ('off','on') for nid in _chosen_ids(body.get(name,[]),'机器列表格式错误')}
        with self.server.node_mutation() as (c, prepare):
            prepare(*wanted)
            for nid,raw in c.execute('SELECT id,tests_config_json FROM nodes').fetchall():
                if nid in wanted:
                    c.execute('UPDATE nodes SET tests_config_json=? WHERE id=?',
                              (serialize_tests_config({**parse_tests_config(raw),key:wanted[nid]}),nid))
            running=nodes_running(c,key)
            audit(c,'node_tests_save',detail=f'{TEST_NAMES[key]}：{len(running)} 台机器')
        self.server.tests_changed()
        return self.reply(200,{'ok':True,'node_ids':running})

    @route('POST', '/api/admin/nodes')
    def add_node(self):
        cbody=self.body()
        fields=node_fields(cbody)
        settings=new_node_settings(cbody)
        with self.server.connection() as c:
            i=insert_node(c, {**dict(zip(('name','provider','location','specs','price','group_name'), fields)), **settings})
            audit(c,'create',i,target_name=fields[0],detail=' · '.join(x for x in (fields[1],fields[2],fields[4]) if x))
        self.server.admin_event('node_changed', i)
        return self.reply(201,{'id':i})

    @route('POST', '/api/admin/nodes/{id}/(edit|publish|enrollment|revoke|delete)')
    def change_node(self, node_id, action):
        i=int(node_id); body=self.body(65536 if action == 'edit' else 8192)
        result={'ok':True}
        connection = None
        if action == 'delete':
            if body.get('confirm') is not True: raise Problem(400,'需要确认删除')
            remove_forwarding(self.app, i, actor=self.admin_name(), ip=self.client_ip(),
                              records_only=body.get('force_forwarding') is True or body.get('cleanup_forwarding') is False)
        with self.server.node_mutation() as (c, prepare):
            prepare(i)
            row=c.execute('SELECT * FROM nodes WHERE id=?',(i,)).fetchone()
            if row is None: raise Problem(404,'机器不存在')
            if action=='edit':
                nf=node_fields({'group_name':row['group_name'],**body})
                manual_flag=bool(nf[5]) if 'group_name' in body else row['group_manual']
                if 'forwarding_config' in body and self.app.engine.enabled and forwarding_details(c, i):
                    connection = validate_ssh_connection(body['forwarding_config'])
                    check_jump_host(c, connection)
                expiry=expiry_fields(body,row['expires_at'],row['auto_renew'],row['renew_cycle'])
                if not nf[5] and not manual_flag:
                    nf[5]=_auto_group(row,nf[2])
                next_tr_cfg,target_used_bytes=valid_or_400(
                    validate_traffic_config,body.get('traffic_config'),parse_traffic_config(row['traffic_config_json']))
                tests=parse_tests_config(row['tests_config_json'])
                next_tests=valid_or_400(validate_tests_config,body.get('tests_config'),tests)
                if target_used_bytes is not None:
                    next_tr_cfg = apply_cycle_used_target(c, i, next_tr_cfg, expiry[0], target_used_bytes)
                if 'traffic_config' in body:
                    c.execute("DELETE FROM alert_states WHERE state_key=?", (f'traffic:{i}',))
                c.execute('UPDATE nodes SET name=?,provider=?,location=?,specs=?,price=?,expires_at=?,auto_renew=?,renew_cycle=?,group_name=?,group_manual=?,traffic_config_json=?,tests_config_json=? WHERE id=?',(*nf[:5],*expiry,nf[5],manual_flag,serialize_traffic_config(next_tr_cfg),serialize_tests_config(next_tests),i))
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
                result.update(token=token,expires_at=deadline,public_url=self.server.public_url,
                              command=build_monitor_install_shell(self.server.public_url, token) + ' --reinstall')
            elif action=='revoke':
                c.execute('UPDATE nodes SET agent_hash=NULL,enroll_hash=NULL,enroll_expires=NULL WHERE id=?',(i,))
                c.execute("DELETE FROM alert_states WHERE state_key=?",(f'node_online:{i}',))
            elif action=='delete':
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
            if connection:
                try:
                    self.ask_engine('PUT', f'/nodes/{i}', connection)
                except EngineError as exc:
                    result['forwarding_warning'] = without_secret(exc.message, connection['secret'])
        if action == 'edit' and next_tests != tests:
            self.server.tests_changed(i)
        elif action != 'enrollment':
            self.server.node_changed(i)
        return self.reply(200,result)
