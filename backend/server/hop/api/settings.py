"""Admin: branding, alerts, backups and the operation log."""
from __future__ import annotations

import datetime
import json
import secrets
import shutil
import time
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from hop.api.request import Request
from hop.api.routes import route
from hop.audit import audit
from hop.backups import (
    backups_dir_for, create_local_backup, create_temp_snapshot, export_config_bundle, list_local_backups,
    load_backup_config, resolve_backup_file, save_backup_config, validate_backup_config,
)
from hop.errors import Problem
from hop.monitoring.alerts import (
    load_alert_config, query_alert_logs, redact_alert_config, save_alert_config, validate_alert_config,
)
from hop.nodes.agents import ONLINE_SECONDS
from hop.settings import (
    REPORT_INTERVAL_CHOICES, load_report_interval, load_site_branding, save_report_interval,
    save_site_branding, validate_site_branding,
)


class SettingsApi(Request):
    @route('GET', '/api/admin/alerts')
    def alert_settings(self):
        with self.server.connection() as c:
            cfg=load_alert_config(c)
            logs=query_alert_logs(c, limit=50)
        return self.reply(200,{'config':redact_alert_config(cfg),'logs':logs})

    @route('POST', '/api/admin/alerts')
    def save_alert_settings(self):
        body=self.body(32768)
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            cur_cfg=load_alert_config(c)
            try: next_cfg=validate_alert_config(body, cur_cfg, allow_loopback=self.server.public_url.startswith('http://'))
            except ValueError as e: raise Problem(400,str(e)) from None
            save_alert_config(c, next_cfg)
            audit(c,'alert_config_save')
        return self.reply(200,{'ok':True,'config':redact_alert_config(next_cfg)})

    @route('POST', '/api/admin/alerts/test')
    def test_alert(self):
        body=self.body(32768)
        with self.server.connection() as c:
            cur_cfg=load_alert_config(c)
            try:
                test_cfg=validate_alert_config(body, cur_cfg, allow_loopback=self.server.public_url.startswith('http://')) if body else cur_cfg
            except ValueError as e: raise Problem(400,str(e)) from None
            rows=c.execute('SELECT last_seen,agent_hash FROM nodes').fetchall()
            now_ts=int(time.time())
            online_cnt=sum(1 for r in rows if r['agent_hash'] and r['last_seen'] is not None and (now_ts-int(r['last_seen']))<ONLINE_SECONDS)
        res=self.server.alert_dispatcher.send_test_now(test_cfg, node_count=len(rows), online_count=online_cnt)
        with self.server.connection() as c:
            logs=query_alert_logs(c, limit=50)
        if not res['ok']:
            raise Problem(502, str(res.get('error') or '测试通知发送失败'))
        return self.reply(200,{'ok':True,'results':res['results'],'logs':logs})

    @route('GET', '/api/admin/report-interval')
    def report_interval(self):
        with self.server.connection() as c:
            return self.reply(200,{'interval':load_report_interval(c),'choices':list(REPORT_INTERVAL_CHOICES)})

    @route('POST', '/api/admin/report-interval')
    def change_report_interval(self):
        seconds=self.body(1024).get('interval')
        if type(seconds) is not int or seconds not in REPORT_INTERVAL_CHOICES: raise Problem(400,'上报间隔无效')
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            save_report_interval(c, seconds)
            audit(c,'report_interval_save',detail=f'{seconds} 秒')
        self.server.settings_changed()
        return self.reply(200,{'ok':True,'interval':seconds})

    @route('GET', '/api/admin/branding')
    def branding(self):
        with self.server.connection() as c:
            b_site=load_site_branding(c)
        return self.reply(200,{'branding':b_site})

    @route('POST', '/api/admin/branding')
    def save_branding(self):
        body=self.body(8192)
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            cur_site=load_site_branding(c)
            try: next_site=validate_site_branding(body, cur_site)
            except ValueError as e: raise Problem(400,str(e)) from None
            save_site_branding(c, next_site)
            audit(c,'branding_save',detail=str(next_site['site_name']))
        with self.server.live_lock:
            self.server.public_nodes_cache = None
        return self.reply(200,{'ok':True,'branding':next_site})

    @route('GET', '/api/admin/backups')
    def list_backups(self):
        with self.server.connection() as c:
            bcfg=load_backup_config(c)
        bdir=backups_dir_for(Path(self.server.db))
        return self.reply(200,{'config':bcfg,'backups':list_local_backups(bdir)})

    @route('POST', '/api/admin/backups/config')
    def save_backup_settings(self):
        body=self.body(8192)
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            cur_b=load_backup_config(c)
            try: next_b=validate_backup_config(body, cur_b)
            except ValueError as e: raise Problem(400,str(e)) from None
            save_backup_config(c, next_b)
            audit(c,'backup_config_save')
        return self.reply(200,{'ok':True,'config':next_b})

    @route('POST', '/api/admin/backups/create')
    def create_backup(self):
        self.body()
        with self.server.connection() as c:
            bcfg=load_backup_config(c)
        bdir=backups_dir_for(Path(self.server.db))
        try:
            created=create_local_backup(
                Path(self.server.db), bdir,
                compress=bool(bcfg.get('compress', True)),
                retention_count=int(bcfg.get('retention_count', 7)),
            )
        except OSError as exc:
            raise Problem(507, str(exc)) from None
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            c.execute("INSERT INTO app_settings(key,value) VALUES('last_auto_backup_at',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(str(int(time.time())),))
            audit(c,'backup_create',detail=str(created.get('name') or ''))
        return self.reply(200,{'ok':True,'created':created,'backups':list_local_backups(bdir)})

    @route('POST', '/api/admin/backups/delete')
    def delete_backup(self):
        body=self.body()
        bname=body.get('name')
        bdir=backups_dir_for(Path(self.server.db))
        target_file=resolve_backup_file(bdir, bname)
        if target_file is None: raise Problem(404,'备份文件不存在或名称无效')
        target_file.unlink(missing_ok=True)
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            audit(c,'backup_delete',detail=str(bname or ''))
        return self.reply(200,{'ok':True,'backups':list_local_backups(bdir)})

    @route('GET', '/api/admin/backups/export-db')
    def export_database(self):
        qs=parse_qs(urlsplit(self.path).query)
        compress=qs.get('format',['gzip'])[0]!='raw'
        try:
            snap_file, dl_name, _ = create_temp_snapshot(Path(self.server.db), compress=compress)
        except OSError as exc:
            raise Problem(507, str(exc)) from None
        try:
            with self.server.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                audit(c,'backup_export_db',detail=dl_name)
            ctype='application/gzip' if compress else 'application/x-sqlite3'
            return self.send_file_download(snap_file, dl_name, ctype)
        finally:
            shutil.rmtree(snap_file.parent, ignore_errors=True)

    @route('GET', '/api/admin/backups/export-config')
    def export_settings(self):
        with self.server.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            bundle=export_config_bundle(c, app_version=self.server.latest_agent_version)
            audit(c,'backup_export_config')
        stamp=datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime('%Y%m%d-%H%M%S')
        tmp_dir=Path(backups_dir_for(Path(self.server.db))).parent / f'.cfg-{secrets.token_hex(4)}'
        tmp_dir.mkdir(parents=True, exist_ok=True)
        try:
            out_file=tmp_dir / f'hop-config-{stamp}.json'
            out_file.write_text(json.dumps(bundle, ensure_ascii=False, indent=2), encoding='utf-8')
            return self.send_file_download(out_file, out_file.name, 'application/json; charset=utf-8')
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    @route('GET', '/api/admin/backups/download/([^/]+)')
    def download_backup(self, filename):
        fname=unquote(filename)
        bdir=backups_dir_for(Path(self.server.db))
        target_file=resolve_backup_file(bdir, fname)
        if target_file is None: raise Problem(404,'备份文件不存在或名称无效')
        ctype='application/gzip' if fname.endswith('.gz') else 'application/x-sqlite3'
        return self.send_file_download(target_file, target_file.name, ctype)

    @route('GET', '/api/admin/audit')
    def audit_log(self):
        with self.server.connection() as c:
            events=[dict(r) for r in c.execute('SELECT id,at,action,node_id,target_name,detail FROM audit_events ORDER BY id DESC LIMIT 200')]
        return self.reply(200,{'events':events})
