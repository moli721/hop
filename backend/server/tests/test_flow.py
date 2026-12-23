from http.cookiejar import CookieJar
import concurrent.futures, json, os, secrets, sqlite3, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request
from pathlib import Path
from contextlib import closing
from hop.paths import AGENT_SCRIPT
from hop.accounts import digest
from hop.nodes.agents import ONLINE_SECONDS
from hop.server import HopServer

with tempfile.TemporaryDirectory() as tmp:
    db=Path(tmp)/'test.sqlite3'; admin=secrets.token_urlsafe(32)
    from hop.schema import SCHEMA
    with closing(sqlite3.connect(db)) as old, old:
        old.executescript(SCHEMA)
        old.execute("INSERT INTO nodes(name,provider,location,specs,price) VALUES ('旧节点','','旧机房','','')")
    with HopServer(('127.0.0.1',0),db,admin,'http://127.0.0.1') as server:
        url=f'http://127.0.0.1:{server.server_port}'; server.public_url=url
        t=threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True); t.start()
        try:
            def req(path,body=None,key=None,status=200):
                h={} if key is None else {'Authorization':'Bearer '+key}
                if body is not None: h['Content-Type']='application/json'
                request=urllib.request.Request(url+path,None if body is None else json.dumps(body).encode(),h)
                try: response=urllib.request.urlopen(request,timeout=5)
                except urllib.error.HTTPError as ex: response=ex
                with response as r:
                    payload=json.loads(r.read())
                    assert r.code==status,(path,r.code,payload)
                    return payload
            def cli(*args, input=None, ok=True):
                p=subprocess.run([sys.executable,str(AGENT_SCRIPT),*args],input=input,text=True,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=15)
                assert (p.returncode==0)==ok,(p.returncode,p.stdout,p.stderr)
            def rows(public=True): return req('/api/nodes' if public else '/api/admin/nodes',key=None if public else admin)['nodes']
            def admin_node(nid): return next(x for x in rows(False) if x['id']==nid)
            assert req('/healthz')['ok']; req('/api/admin/nodes',status=401)
            assert rows()==[]
            assert rows(False)[0]['name']=='旧节点' and rows(False)[0]['group_name']==''
            opener=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
            def web(path,body=None,origin=None,status=200):
                h={} if body is None else {'Content-Type':'application/json'}
                if origin: h['Origin']=origin
                try: resp=opener.open(urllib.request.Request(url+path,None if body is None else json.dumps(body).encode(),h),timeout=5)
                except urllib.error.HTTPError as ex: resp=ex
                with resp as r:
                    assert r.code==status,(path,r.code,r.read())
                    return json.loads(r.read()),r.headers
            web('/api/admin/session',status=401)
            web('/api/admin/session',{'username':'admin','password':admin},'https://other.invalid',403)
            web('/api/admin/session',{'key':admin},url,401)
            web('/api/admin/session',{'username':'admin','password':'wrong'},url,401)
            _,h=web('/api/admin/session',{'username':'admin','password':admin},url)
            assert 'HttpOnly' in h['Set-Cookie'] and 'SameSite=Strict' in h['Set-Cookie'] and admin not in h['Set-Cookie']
            ses_info=web('/api/admin/session')[0]
            assert ses_info['ok'] and ses_info['account']['username']=='admin'
            web('/api/admin/nodes',{'name':'禁跨站','location':'HK'},'https://other.invalid',403)
            i=web('/api/admin/nodes',{'name':'香港 <test>','location':'HK','provider':'测试商家','specs':'2G','price':'¥35','group_name':'亚太'},url,201)[0]['id']
            assert admin_node(i)['group_name']=='亚太'
            publish=f'/api/admin/nodes/{i}/publish'; register=f'/api/admin/nodes/{i}/enrollment'
            assert rows()==[]; req(publish,{'published':True},admin,409)
            token=req(register,{},admin)['token']; assert token!=admin
            state=Path(tmp)/'agent.json'
            cli('enroll','--url',url,'--state',str(state),'--token-stdin',input=token+'\n')
            agent=json.loads(state.read_text())['token']; assert agent!=token
            req('/api/agent/enroll',{'token':token},status=401)
            cli('run','--state',str(state),'--once'); assert admin_node(i)['status']=='online'
            cli('run','--state',str(state),'--once')
            samples=web(f'/api/admin/nodes/{i}/history')[0]['samples']
            assert 1<=len(samples)<=2 and samples[0]['seen_at']>0
            if os.name=='posix': assert state.stat().st_mode&0o777==0o600
            req(publish,{'published':True},admin)
            public=rows()[0]; assert public['name']=='香港 <test>' and public['status']=='online' and 'hostname' not in public
            with server.connection() as c: c.execute('UPDATE nodes SET last_seen=? WHERE id=?',(int(time.time())-ONLINE_SECONDS-1,i))
            assert rows()[0]['status']=='offline'
            req(f'/api/admin/nodes/{i}/revoke',{},admin); cli('run','--state',str(state),'--once',ok=False)
            req(publish,{'published':False},admin); assert rows()==[]
            req(f'/api/admin/nodes/{i}/edit',{'name':'东京','location':'JP'},admin); assert admin_node(i)['name']=='东京'
            token=req(register,{},admin)['token']
            with server.connection() as c: c.execute('UPDATE nodes SET enroll_expires=0 WHERE id=?',(i,))
            req('/api/agent/enroll',{'token':token},status=401)
            token=req(register,{},admin)['token']
            def enroll(_):
                try: req('/api/agent/enroll',{'token':token}); return True
                except AssertionError as e:
                    assert e.args[0][1]==401
                    return False
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                assert list(pool.map(enroll,range(4))).count(True)==1
            with server.connection() as c:
                r=c.execute('select enroll_hash,agent_hash from nodes where id=?',(i,)).fetchone()
                assert r[0] is None and len(r[1])==64 and r[1] not in (token,agent)
            with urllib.request.urlopen(url+'/enroll.sh') as r:
                sh_body=r.read().decode()
                assert '--reinstall' in sh_body and 'enroll.sh' in sh_body
            before=len(rows(False))
            quick=web('/api/admin/enrollments',{'name':'','provider':'自动商家'},url)[0]['token']
            assert len(rows(False))==before
            quick_state=Path(tmp)/'quick-agent.json'
            cli('enroll','--url',url,'--state',str(quick_state),'--token-stdin',input=quick+'\n')
            q=json.loads(quick_state.read_text()); quick_id,quick_agent=q['id'],q['token']
            req('/api/agent/enroll',{'token':quick},status=401)
            assert admin_node(quick_id)['name'] and admin_node(quick_id)['provider']=='自动商家' and not admin_node(quick_id)['published']
            cli('run','--state',str(quick_state),'--once')
            report=admin_node(quick_id)
            assert report['hardware']['vcpu']>0
            assert report['published'] and len(rows())==1 and rows()[0]['id']==quick_id
            if sys.platform=='linux':
                assert report['metrics']['memory_total_bytes']>0 and report['metrics']['root_disk_total_bytes']>0
                assert report['metrics']['cpu_percent'] is None and report['metrics']['rx_bytes_per_second'] is None
                assert report['management_probe']['ipv4']['status']=='ok' and report['management_probe']['ipv6']['status']=='unavailable'
            req('/api/agent/heartbeat',{'geo':{'country_code':'JP','country':'Japan','region':'Tokyo','city':'Tokyo','lat':35.68,'lon':139.69}},quick_agent)
            assert admin_node(quick_id)['group_name']=='日本'
            req(f'/api/admin/nodes/{quick_id}/edit',{'name':report['name'],'group_name':'自选主力'},admin)
            req('/api/agent/heartbeat',{'geo':{'country_code':'US','country':'United States','region':'CA','city':'LA','lat':34.05,'lon':-118.24}},quick_agent)
            assert admin_node(quick_id)['group_name']=='自选主力'
            req(f'/api/admin/nodes/{quick_id}/edit',{'name':report['name'],'group_name':''},admin)
            assert admin_node(quick_id)['group_name']=='美国'
            draft_tok=web('/api/admin/enrollments',{'auto_publish':True},url)[0]['token']
            web('/api/admin/enrollments/preset',{'token':draft_tok,'auto_publish':False,'name':'待审核机','provider':'Jcloud','price':'€8.17 / 月','expires_at':'2026-12-24','group_name':'西班牙'},url)
            draft_state=Path(tmp)/'draft-agent.json'
            cli('enroll','--url',url,'--state',str(draft_state),'--token-stdin',input=draft_tok+'\n')
            web('/api/admin/enrollments/preset',{'token':draft_tok,'name':'已消耗应404'},url,404)
            d_info=json.loads(draft_state.read_text())
            cli('run','--state',str(draft_state),'--once')
            d_node=next(x for x in rows(False) if x['id']==d_info['id'])
            assert (not d_node['published']) and d_node['name']=='待审核机' and d_node['provider']=='Jcloud' and d_node['price']=='€8.17 / 月' and d_node['expires_at']=='2026-12-24' and d_node['group_name']=='西班牙'
            web(f"/api/admin/nodes/{d_info['id']}/delete",{'confirm':True},url)
            req('/api/agent/heartbeat',{'hardware':{'vcpu':True}},quick_agent,400)
            hardware={'cpu_model':'Test CPU','vcpu':2,'memory_bytes':2**31,'root_disk_bytes':40*2**30,'arch':'x86_64'}
            req('/api/agent/heartbeat',{'hardware':hardware},quick_agent)
            req('/api/agent/heartbeat',{'hostname':'new-vps'},quick_agent)
            node=admin_node(quick_id); assert node['status']=='online' and node['specs']=='' and node['hardware']==hardware
            assert '40.0 GiB root' in rows()[0]['specs'] and rows()[0]['hardware']==hardware
            req(f'/api/admin/nodes/{quick_id}/edit',{'name':'my-vps','provider':'示例商家','specs':'手填规格'},admin)
            assert rows()[0]['name']=='my-vps' and rows()[0]['specs']=='手填规格'
            report_path=f'/api/nodes/{quick_id}/reports'
            report_upload=f'/api/admin/nodes/{quick_id}/ipquality'
            report_data={'Head':{'Time':'2026-01-15T09:31:25Z','IP':'8.8.*.*','Command':'PRIVATE_SENTINEL'},'Info':{'ASN':'3462','Region':{'Code':'TW'}},'Score':{'DBIP':'0'}}
            req(report_upload,{'family':'ipv4','report':report_data},admin)
            report=req(report_path)['reports'][0]
            assert report['data']['scores']['DBIP']['value']==0 and 'PRIVATE_SENTINEL' not in json.dumps(report)
            assert rows()[0]['reports_summary']['ipquality']['ipv4']['asn']==3462
            assert 'PRIVATE_SENTINEL' not in json.dumps(rows()[0])
            req(f'/api/admin/nodes/{quick_id}/bgp',{'address':'127.0.0.1'},admin,400)
            req('/api/nodes/1/reports',status=404)
            public_history=f'/api/nodes/{quick_id}/metrics'
            draft_history='/api/nodes/1/metrics'
            req(draft_history,status=404)
            req(public_history+'?range=bad',status=400)
            sample={'cpu_percent':0,'cpu_iowait_percent':0.2,'cpu_steal_percent':0,'memory_used_bytes':0,'memory_total_bytes':2**30,'root_disk_used_bytes':42,'root_disk_total_bytes':2**32,'rx_bytes_per_second':0,'tx_bytes_per_second':None}
            probe={'ipv4':{'status':'ok','rtt_ms':1.2},'ipv6':{'status':'unavailable','rtt_ms':None}}
            req('/api/agent/heartbeat',{'metrics':sample,'management_probe':probe},quick_agent)
            req('/api/agent/heartbeat',{'metrics':{'cpu_percent':True}},quick_agent,400)
            req('/api/agent/heartbeat',{'metrics':{'cpu_steal_percent':101}},quick_agent,400)
            req('/api/agent/heartbeat',{'metrics':{'cpu_iowait_percent':-1}},quick_agent,400)
            req('/api/agent/heartbeat',{'metrics':{'memory_used_bytes':90,'memory_total_bytes':80}},quick_agent,400)
            req('/api/agent/heartbeat',{'management_probe':{'ipv4':{'status':'failed','rtt_ms':0},'ipv6':probe['ipv6']}},quick_agent,400)
            req('/api/agent/heartbeat',{'hostname':'legacy'},quick_agent)
            assert rows()[0]['metrics']==sample and rows()[0]['management_probe']==probe and rows()[0]['metrics_at']
            assert req(public_history+'?range=live')['samples'][-1]['metrics']==sample
            # Where the agent can read the machine, its own reading is part of this average.
            kept=req(public_history+'?range=24h')['samples'][-1]['metrics']
            assert 'cpu_percent' in kept['peak'] and kept['root_disk_used_bytes']>=42
            assert req(public_history+'?range=7d')['samples'][-1]['management_probe']==probe
            req(f'/api/admin/nodes/{quick_id}/publish',{'published':False},admin)
            assert rows()==[]
            req(public_history,status=404)
            req(report_path,status=404)
            req('/api/agent/heartbeat',{'metrics':sample},quick_agent)
            req(f'/api/admin/nodes/{quick_id}/publish',{'published':True},admin)
            assert rows()[0]['metrics']==sample
            delete=f'/api/admin/nodes/{quick_id}/delete'
            pending_replacement=req(f'/api/admin/nodes/{quick_id}/enrollment',{},admin)['token']
            req(delete,{'confirm':True},status=403)
            req(delete,{},admin,400)
            assert rows()[0]['id']==quick_id
            web(delete,{'confirm':True},url)
            assert rows()==[] and all(n['id']!=quick_id for n in rows(False))
            req('/api/agent/heartbeat',{},quick_agent,401)
            req('/api/agent/enroll',{'token':pending_replacement},status=401)
            req(f'/api/admin/nodes/{quick_id}/history',key=admin,status=404)
            req(public_history,status=404)
            req(report_path,status=404)
            with server.connection() as c: assert not c.execute('SELECT 1 FROM heartbeats WHERE node_id=?',(quick_id,)).fetchone()
            fresh=req('/api/admin/nodes',{'name':'fresh','location':'JP'},admin,201)['id']
            assert fresh>quick_id
            events=web('/api/admin/audit')[0]['events']
            assert any(x['action']=='delete' and x['node_id']==quick_id for x in events)
            assert {'create','edit','publish','unpublish','revoke','agent_enrolled','login'}<={x['action'] for x in events}
            web('/api/admin/session/logout',{},url)
            web('/api/admin/session',status=401)
        finally:
            server.shutdown(); t.join(5)
    with closing(sqlite3.connect(db)) as c: assert c.execute('SELECT name,group_name FROM nodes WHERE id=?',(i,)).fetchone()==('东京','亚太')
print('PASS legacy and one-click enrollment, agent hardware, manual override, admin session, audit, publish, revocation, expiry, concurrent replay and persistence')
