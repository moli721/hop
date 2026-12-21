const assert=require('node:assert/strict');
const fs=require('node:fs'),os=require('node:os'),path=require('node:path');
const {randomBytes}=require('node:crypto'),{spawn,execFileSync}=require('node:child_process'),{once}=require('node:events');
const key=randomBytes(32).toString('base64url');
const dir=fs.mkdtempSync(path.join(os.tmpdir(),'pulse-browser-'));
const python=process.env.PYTHON||'python';
const browser=process.env.PULSE_TEST_BROWSER||'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe';
function wait(ms){return new Promise(r=>setTimeout(r,ms))}
async function until(fn){const end=Date.now()+20000;while(Date.now()<end){const result=await fn();if(result)return result;await wait(80)}throw Error('Browser condition did not become true: '+fn.toString())}
async function main(){
 let server,fluxTestSrv,edge,ws;
 try{
  server=spawn(python,[path.join(__dirname,'test_frontend_server.py'),path.join(dir,'test.sqlite3')],{env:{...process.env,PULSE_TEST_KEY:key},stdio:['ignore','pipe','inherit']});
  const first=await Promise.race([once(server.stdout,'data').then(x=>x[0].toString().trim()),once(server,'exit').then(()=>{throw Error('Backend exited')}),wait(7500).then(()=>{throw Error('Backend did not start')})]);
  const origin=first;
  const api=async(p,body,token=key)=>{const r=await fetch(origin+p,{method:body===undefined?'GET':'POST',headers:{'Authorization':'Bearer '+token,'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)});assert(r.ok,p+' returned '+r.status);return r.json()};
  const one=await api('/api/admin/enrollments',{auto_publish:false}), state=path.join(dir,'agent.json');
  const agent=path.join(__dirname,'agent.py');
  execFileSync(python,[agent,'enroll','--url',origin,'--state',state,'--token-stdin'],{input:one.token+'\n',encoding:'utf8'});
  execFileSync(python,[agent,'run','--state',state,'--once'],{encoding:'utf8'});
  const {id,token}=JSON.parse(fs.readFileSync(state,'utf8')), node=`/api/admin/nodes/${id}`;
  await api(node+'/edit',{name:'现场测试 VPS',location:'US'});
  // Keep the dual-stack fixture independent of the browser host's network adapters.
  await api('/api/agent/heartbeat',{ipv6_configured:true,public_ips:{ipv4:'127.0.0.1',ipv6:'::1'},metrics:{cpu_percent:18.5,cpu_steal_percent:0.2,cpu_iowait_percent:0.4,memory_used_bytes:512*1024*1024,memory_total_bytes:1024*1024*1024,rx_bytes_per_second:40960,tx_bytes_per_second:24576}},token);
  const ovRes=await api('/api/admin/overview');
  assert(ovRes && ovRes.bandwidth && Array.isArray(ovRes.bandwidth[String(id)]) && ovRes.bandwidth[String(id)].length>=1);
  const profile=path.join(dir,'edge');
  edge=spawn(browser,['--headless=new','--disable-gpu','--disable-dev-shm-usage','--no-sandbox','--no-first-run','--remote-debugging-port=0',`--user-data-dir=${profile}`,'about:blank'],{stdio:'ignore'});
  const port=await until(()=>{try{return fs.readFileSync(path.join(profile,'DevToolsActivePort'),'utf8').split(/\r?\n/)[0]}catch{return null}});
  const target=await until(async()=>{try{return (await(await fetch(`http://127.0.0.1:${port}/json`)).json()).find(x=>x.type==='page')}catch{return null}});
  ws=new WebSocket(target.webSocketDebuggerUrl);await Promise.race([once(ws,'open'),wait(5000).then(()=>{throw Error('CDP did not open')})]);
  let seq=0;const pending=new Map(),errors=[];
  const requests=[],streamEvents=[],pausedRequests=[];
  ws.addEventListener('message',e=>{
   const m=JSON.parse(e.data);
   if(m.id){const p=pending.get(m.id);pending.delete(m.id);if(p)(m.error?p.reject:p.resolve)(m.error||m.result)}
   if(m.method==='Runtime.exceptionThrown')errors.push(m.params.exceptionDetails.exception?.description||m.params.exceptionDetails.text);
   if(m.method==='Runtime.consoleAPICalled'&&m.params.type==='error')errors.push(m.params.args.map(a=>a.value||a.description).join(' '));
   if(m.method==='Log.entryAdded'&&m.params.entry.source==='security'&&m.params.entry.level==='error')errors.push(m.params.entry.text);
   if(m.method==='Network.requestWillBeSent')requests.push(m.params.request.url.slice(origin.length));
   if(m.method==='Fetch.requestPaused')pausedRequests.push(m.params);
   if(m.method==='Network.eventSourceMessageReceived')streamEvents.push(m.params.eventName);
  });
  const call=(method,params={},sessionId)=>new Promise((resolve,reject)=>{const id=++seq;pending.set(id,{resolve,reject});ws.send(JSON.stringify({id,method,params,sessionId}));});
  const ev=async(expression,sessionId)=>{const ret=await call('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true},sessionId);if(ret.exceptionDetails)throw Error(ret.exceptionDetails.exception?.description||ret.exceptionDetails.text);return ret.result.value;};
  const navigate=async p=>call('Page.navigate',{url:origin+p});
  const checkBrand=async title=>{
   assert.equal(await ev('document.title'),title);
   assert(await ev("!document.title.includes('库米') && !document.body.textContent.includes('库米') && !document.title.includes('折线')"));
   for(const file of ['favicon.svg','favicon.ico']){
    const href='/'+file+'?v=hop1';
    assert(await ev(`!!document.querySelector('link[rel="icon"][href="${href}"]')`),href);
    const response=await fetch(origin+href);
    assert.equal(response.status,200,href);
    assert(Buffer.from(await response.arrayBuffer()).equals(fs.readFileSync(path.join(__dirname,file))),href+' bytes');
   }
  };
  await Promise.all([call('Runtime.enable'),call('Network.enable'),call('Log.enable')]);
  const publicStreamOpen="typeof publicStream!=='undefined' && sseActive && publicStream?.readyState===EventSource.OPEN && new URL(publicStream.url).pathname==='/api/nodes/stream'";
  const checkLive=async(label,post,condition,events)=>{
   const reqStart=requests.length, eventStart=streamEvents.length, start=Date.now();
   await post();
   while(Date.now()-start<=1500){
    if(await ev(condition)){
     const elapsed=Date.now()-start;
     assert(elapsed<=1500,label+' exceeded 1.5s');
     for(const name of events)assert(streamEvents.slice(eventStart).includes(name),label+' missing SSE '+name);
     const polls=requests.slice(reqStart).filter(p=>['/api/admin/nodes','/api/admin/overview','/api/nodes','/api/nodes/live'].includes(p)||p.includes('/metrics?range=live'));
     assert.deepEqual(polls,[],label+' must not use HTTP refresh');
     console.log('PASS '+label+' ('+elapsed+'ms)');
     return;
    }
    await wait(25);
   }
   throw Error(label+' did not patch within 1.5s. Events '+streamEvents.slice(eventStart).join(', ')+' '+errors.join('\n'));
  };
  await navigate('/');
  await until(()=>ev("document.querySelector('#live-app')?.textContent.includes('还没有公开的机器')"));
  await navigate('/admin');
  await until(()=>ev("document.querySelector('#login-view')?.hidden===false && document.querySelector('#login-username')?.value==='admin' && !document.querySelector('#admin-key')"));
  assert(await ev("!document.querySelector('[data-set-theme]') && document.querySelectorAll('[data-theme-toggle]').length===1 && !!document.querySelector('.page-head .head-actions > [data-theme-toggle]:last-child')"));
  await ev("document.querySelector('#open-forgot-dialog').click()");
  await until(()=>ev("document.querySelector('#forgot-dialog').open && document.querySelector('#forgot-cmd-text')?.textContent.includes('reset-password')"));
  await ev("document.querySelector('#forgot-dialog [data-close=forgot-dialog]').click()");
  await ev("document.querySelector('[data-toggle-pw=login-password]').click()");
  assert(await ev("document.querySelector('#login-password').type==='text'"));
  await ev("document.querySelector('[data-toggle-pw=login-password]').click()");
  await ev(`document.querySelector('#login-password').value='wrong-pass-123';document.querySelector('#login-form').requestSubmit()`);
  await until(()=>ev("!document.querySelector('#login-error').hidden && document.querySelector('#login-error').textContent.includes('错误')"));
  await ev(`document.querySelector('#login-username').value='admin';document.querySelector('#login-password').value=${JSON.stringify(key)};document.querySelector('#login-form').requestSubmit()`);
  await until(()=>ev("document.querySelector('#app-shell')?.hidden===false && document.querySelector('#side-user-name')?.textContent==='admin'"));
  await checkBrand('Hop · 机器管理');
  // The admin wears the public top bar: same logo, and the logo goes back to the public pages on this site.
  assert(await ev(`!!document.querySelector('#boot .brand-icon svg') && !!document.querySelector('.side-logo .logo-mark') && !document.querySelector('.topbar') &&
   document.querySelector('.side-logo').getAttribute('aria-label').startsWith('Hop') &&
   document.querySelector('.side-logo').getAttribute('href')==='/'`));
  await until(()=>ev("document.querySelectorAll('#ov-kpi-grid .ov-kpi').length===4 && !!document.querySelector('#ov-load-chart svg') && !!document.querySelector('#ov-bw-chart svg') && !!document.querySelector('#ov-traffic-list .ov-tr-item') && !!document.querySelector('#ov-region-box svg') && document.querySelectorAll('#view-overview [style]').length===0"));
  await until(()=>ev("ui.sseConnected===true && adminStream?.readyState===EventSource.OPEN && new URL(adminStream.url).pathname==='/api/admin/stream' && document.querySelector('#ov-live-label').textContent==='实时' && document.querySelector('#ov-live-pill').tagName==='SPAN'"));
  await checkLive('admin overview SSE',()=>api('/api/agent/heartbeat',{metrics:{
   cpu_percent:37.6,memory_used_bytes:512,memory_total_bytes:1024,rx_bytes_per_second:131072,tx_bytes_per_second:98304
  }},token),`ui.overviewData?.source==='live' && ui.overviewData.step_seconds===1 && ui.overviewData.window_seconds===300 &&
    ui.overviewData.bandwidth[${id}].at(-1)?.[1]===131072 && ui.ovBwModel?.pts.at(-1)?.tx===98304 &&
    ui.ovBwModel?.pts.at(-1)?.rx===131072 && document.querySelector('#ov-kpi-grid').textContent.includes('↓ 128K/s') && document.querySelector('#ov-kpi-grid').textContent.includes('37.6%')`,['admin_live']);
  assert(await ev("document.querySelectorAll('#view-overview [style]').length===0 && !document.querySelector('#ov-live-dot.is-err,#ov-live-dot.is-paused')"));
  await ev("document.querySelector('[data-ov-load-mode=cpu]').click()");
  await until(()=>ev("document.querySelector('[data-ov-load-mode=cpu]').classList.contains('on')"));
  await ev("document.querySelector('[data-ov-traffic-win=total]').click()");
  await until(()=>ev("document.querySelector('[data-ov-traffic-win=total]').classList.contains('on') && !document.querySelector('#view-overview').textContent.includes('近 7 天') && !document.querySelector('#view-overview').textContent.includes('近7天')"));
  await ev("document.querySelector('#ov-traffic-expand').click()");
  await until(()=>ev("document.querySelector('#traffic-ledger-dialog').open && document.querySelectorAll('#ledger-nodes-list .ledger-node-btn').length>=2 && document.querySelectorAll('#traffic-ledger-dialog [style]').length===0"));
  await ev("document.querySelectorAll('#ledger-nodes-list .ledger-node-btn')[1].click()");
  await until(()=>ev("document.querySelector('#ledger-detail-title').textContent.includes('现场测试 VPS') && document.querySelectorAll('#ledger-daily-rows tr').length>=1"));
  await ev("document.querySelector('#traffic-ledger-dialog [data-close=traffic-ledger-dialog]').click()");
  await ev("document.querySelector('[data-view=nodes]').click()");
  await until(()=>ev("!!document.querySelector('[data-node-action=publish]:not([disabled])')"));
  assert(await ev("!$('nodes-table').querySelector('.col-pub,.cell-pub') && $('node-rows').querySelector('.node-title-row .node-unpub-tag')?.textContent==='未公开'"));
  assert.deepEqual(await ev(`['published','hidden','all'].map(value=>{
   const filter=$('publication-filter');
   filter.value=value; filter.dispatchEvent(new Event('change'));
   return $('node-rows').rows.length;
  })`),[0,1,1]);
  assert(await ev("document.querySelectorAll('.navigation [data-view]').length===7 && document.querySelector('[data-view=nodes]').textContent.includes('机器') && document.querySelector('[data-view=latency]').textContent.includes('延迟任务') && document.querySelector('[data-view=block]').textContent.includes('IP 封锁') && document.querySelector('[data-view=system]').textContent.includes('系统设置') && !document.querySelector('.navigation [data-view=account]') && document.querySelector('#side-user-card')?.title==='个人中心' && !document.querySelector('#side-pulse') && !!document.querySelector('#view-nodes #stats') && !document.querySelector('#view-nodes #recent-nodes') && document.querySelectorAll('.navigation svg').length>=7 && document.querySelector('#nav-node-badge')?.textContent==='1' && !document.querySelector('#nav-node-badge').classList.contains('is-danger')"));
  // Admin multi-select batch grouping & Agent upgrade dialog
  await ev("document.querySelector('#node-select-all').click()");
  await until(()=>ev("!document.querySelector('#node-batch-bar').hidden && document.querySelector('#node-batch-count').textContent==='1'"));
  await until(()=>ev("Date.now()/1000>=ui.nodes[0].last_seen+1"));
  await ev("window.__adminRow=document.querySelector('#node-rows tr');window.__pick=__adminRow.querySelector('.tbl-check');__adminRow.querySelector('[data-node-menu]').click();window.__menu=document.querySelector('.act-menu-pop')");
  await checkLive('admin node row SSE',()=>api('/api/agent/heartbeat',{metrics:{cpu_percent:39.8}},token),
   `ui.nodes[0].metrics?.cpu_percent===39.8 && __adminRow.querySelector('.hb-time').textContent===time(ui.nodes[0].last_seen)`,['admin_live']);
  assert.deepEqual(await ev(`[true,false,false].map(published=>{
   applyAdminLive({now:Math.floor(Date.now()/1000),nodes:[{id:${id},published}]});
   return __adminRow.querySelectorAll('.node-title-row .node-unpub-tag').length;
  })`),[0,1,1]);
  assert(await ev("__adminRow.isConnected && __pick.isConnected && __pick.classList.contains('is-checked') && __menu.isConnected && !__menu.hasAttribute('style')"));
  await ev("__adminRow.querySelector('[data-node-menu]').click()");
  await ev("document.querySelector('#batch-group-btn').click()");
  await until(()=>ev("document.querySelector('#batch-group-dialog').open"));
  await ev("document.querySelector('#batch-group-input').value='批量分组Test';document.querySelector('#batch-group-form').requestSubmit()");
  await until(()=>ev("!document.querySelector('#batch-group-dialog').open && document.querySelector('#node-rows').textContent.includes('批量分组Test')"));
  await ev("document.querySelector('#node-select-all').click()");
  await until(()=>ev("!document.querySelector('#node-batch-bar').hidden"));
  await ev("document.querySelector('#batch-upgrade-btn').click()");
  await until(()=>ev("document.querySelector('#agent-upgrade-dialog').open && document.querySelector('#upgrade-cmd-code').textContent.includes('/update-agent.sh')"));
  await ev("document.querySelector('[data-upgrade-tab=ssh]').click()");
  await until(()=>ev("!document.querySelector('#upgrade-ssh-opts').hidden && document.querySelector('#upgrade-cmd-code').textContent.includes('for host in')"));
  await ev("document.querySelector('#agent-upgrade-dialog [data-close=agent-upgrade-dialog]').click()");
  await ev("document.querySelector('#node-batch-clear').click()");
  // Admin Alerts & Backups view (system)
  await ev("document.querySelector('[data-view=system]').click()");
  await until(()=>ev("!document.querySelector('#view-system').hidden && location.hash==='#system' && document.querySelectorAll('#view-system [style]').length===0"));
  assert(await ev("document.querySelectorAll('select:not(.psel-native)').length===0"));
  await ev("document.querySelector('#alert-tg-token').value='123456789:TestBotTokenabcdefghijklmnop';document.querySelector('#alert-tg-chat').value='100010001';document.querySelector('#alert-save-btn').click()");
  await until(()=>ev("document.querySelector('#alert-tg-status')?.textContent==='已配置启用' && document.querySelector('#alert-tg-token').value===''"));
  assert(await ev("document.querySelectorAll('#view-system .panel-collapsible').length===4 && !$('panel-body-sys_alert').hidden && $('panel-body-sys_backup').hidden && $('panel-body-sys_brand').hidden && !$('alert-advanced').open && $('flux-alert-panel').hidden && $('flux-audit-panel').hidden && !!document.querySelector('#view-audit #flux-audit-panel') && !!document.querySelector('#view-system #acc-branding-form') && document.querySelector('#page-title').textContent==='系统设置'"));
  await ev("document.querySelector('.panel-toggle-btn[data-panel-toggle=sys_backup]').click()");
  assert(await ev("!$('panel-body-sys_backup').hidden"));
  await ev("document.querySelector('#backup-create-now').click()");
  await until(()=>ev("document.querySelectorAll('#backup-list-rows tr').length===1 && document.querySelector('#backup-list-rows').textContent.includes('.sqlite3.gz')"));
  await ev("document.querySelector('#backup-list-rows tr button:last-child').click()");
  assert(await ev("document.querySelectorAll('#backup-list-rows tr').length===1 && document.querySelector('#backup-list-rows tr button:last-child').textContent==='确认删除？无法恢复'"));
  await ev("document.querySelector('#backup-list-rows tr button:last-child').click()");
  await until(()=>ev("document.querySelectorAll('#backup-list-rows tr').length===0"));
  // Admin Audit Log view: category filter, keyword search, target_name & detail summary, zero inline style
  await ev("document.querySelector('[data-view=audit]').click()");
  await until(()=>ev("!document.querySelector('#view-audit').hidden && document.querySelectorAll('#audit-rows tr').length>=4 && document.querySelector('#audit-rows').textContent.includes('批量分组Test') && document.querySelector('#audit-rows').textContent.includes('.sqlite3.gz') && document.querySelectorAll('#view-audit [style]').length===0"));
  await ev("{const s=document.querySelector('#audit-category-filter'); s.value='system'; s.dispatchEvent(new Event('change',{bubbles:true}))}");
  await until(()=>ev("document.querySelector('#audit-rows').textContent.includes('快照') && !document.querySelector('#audit-rows').textContent.includes('批量分组Test')"));
  await ev("{const s=document.querySelector('#audit-category-filter'); s.value='all'; s.dispatchEvent(new Event('change',{bubbles:true}))}");
  await until(()=>ev("document.querySelector('#audit-rows').textContent.includes('批量分组Test')"));
  await ev("document.querySelector('[data-view=nodes]').click()");
  await until(()=>ev("!document.querySelector('#view-nodes').hidden"));
  // Admin auto & manual node sort controls
  assert(await ev("document.querySelector('[data-node-sort-mode=auto]').classList.contains('on') && !document.querySelector('#node-sort-auto-wrap').hidden && document.querySelector('#col-node-sort').hidden && document.querySelector('#node-manual-hint').hidden"));
  await ev("document.querySelector('#node-sort-dir').click()");
  await until(()=>ev("document.querySelector('#node-sort-dir').textContent.includes('降序') && ui.nodeSort.dir==='desc'"));
  await ev("document.querySelector('[data-node-sort-mode=manual]').click()");
  await until(()=>ev("document.querySelector('[data-node-sort-mode=manual]').classList.contains('on') && document.querySelector('#node-sort-auto-wrap').hidden && !document.querySelector('#col-node-sort').hidden && !document.querySelector('#node-manual-hint').hidden && !!document.querySelector('#node-rows .node-drag-grip')"));
  await ev("document.querySelector('[data-node-sort-mode=auto]').click()");
  await until(()=>ev("document.querySelector('[data-node-sort-mode=auto]').classList.contains('on') && document.querySelector('#col-node-sort').hidden"));
  await ev("document.querySelector('#node-sort-dir').click()");
  await until(()=>ev("document.querySelector('#node-sort-dir').textContent.includes('升序') && ui.nodeSort.dir==='asc'"));
  assert(await ev("(()=>{const r=document.querySelector('#node-rows tr');if(!r)return false;const flagOk=!!r.querySelector('.profile-cell .flag-badge[data-country-code=\"US\"] svg');const tags=[...r.querySelectorAll('.profile-cell .proto-tag')].map(e=>e.textContent.trim());const agentTxt=r.querySelector('.cell-agent')?.textContent||'';const host=ui.nodes[0]?.hostname||'';const opsBtns=r.querySelectorAll('.cell-ops button').length;const va=getComputedStyle(r.querySelector('td')).verticalAlign;return flagOk&&tags.includes('IPv4')&&tags.includes('IPv6')&&!agentTxt.includes('IPv6')&&(!host||!agentTxt.includes(host))&&opsBtns===3&&va==='middle';})()"));
  await ev("document.querySelector('#node-rows [data-node-menu]').click()");
  await until(()=>ev("!!document.querySelector('.act-menu-pop [data-node-action=history]') && !!document.querySelector('.act-menu-pop [data-node-action=route]') && !!document.querySelector('.act-menu-pop [data-node-action=delete]')"));
  await ev("document.querySelector('.act-menu-pop [data-node-action=history]').click()");
  await until(()=>ev("document.querySelector('#history-dialog').open && !document.querySelector('.act-menu-pop')"));
  await ev("document.querySelector('#history-dialog [data-close=history-dialog]').click()");
  assert(await ev("document.querySelectorAll('select').length>=20 && document.querySelectorAll('select:not(.psel-native)').length===0 && document.querySelectorAll('.psel .psel-btn').length===document.querySelectorAll('select').length"));
  await ev("document.querySelector('#new-node').click()");
  await until(()=>ev("document.querySelector('#enroll-dialog').open && document.querySelector('#install-command').textContent.includes('/enroll.sh | sh -s --')"));
  assert(await ev("!document.querySelector('#install-command').textContent.includes('\\n') && document.querySelector('#preset-auto-publish').checked===true && document.querySelector('#refresh-enrollment').textContent.includes('已执行命令') && getComputedStyle(document.querySelector('#enroll-dialog')).overflow==='hidden'"));
  await ev("document.querySelector('#enroll-preset-box').open=true; document.querySelector('#preset-price-amount').value='12.5'");
  const origEnrollCmd = await ev("document.querySelector('#install-command').textContent");
  await ev("document.querySelector('#preset-name').value='Jcloud-ES'; document.querySelector('#preset-provider').value='Jcloud'; document.querySelector('#preset-name').dispatchEvent(new Event('input',{bubbles:true}));");
  await ev("document.querySelector('[data-psel-btn=\"preset-price-currency\"]').click()");
  await until(()=>ev("!!document.querySelector('#enroll-dialog .psel-pop .psel-opt')"));
  await ev("Array.from(document.querySelectorAll('#enroll-dialog .psel-pop .psel-opt')).find(b=>b.textContent.includes('美元')).click()");
  await ev("document.querySelector('[data-psel-btn=\"preset-price-period\"]').click()");
  await until(()=>ev("!!document.querySelector('#enroll-dialog .psel-pop .psel-opt')"));
  await ev("Array.from(document.querySelectorAll('#enroll-dialog .psel-pop .psel-opt')).find(b=>b.textContent.includes('/ 年')).click()");
  assert(await ev("readPriceCombo('preset')==='$12.5 / 年'"));
  await ev("document.querySelector('[data-expiry-bump=\"preset:12\"]').click()");
  await until(()=>ev("!document.querySelector('#preset-auto-renew').disabled"));
  await ev("document.querySelector('#preset-auto-renew').click()");
  await until(()=>ev("document.querySelector('#preset-renew-hint').textContent.includes('1 年')"));
  await ev("document.querySelector('#preset-traffic-limit').value='200'; document.querySelector('#preset-traffic-limit').dispatchEvent(new Event('input',{bubbles:true})); document.querySelector('[data-tests-preset=\"preset:nat\"]').click()");
  assert(await ev("!document.querySelector('#preset-cn-fast-box') && document.querySelectorAll('input[data-test-chk=\"preset\"]').length===4 && !document.querySelector('#preset-traffic-used').disabled && document.querySelector('[data-tests-preset=\"preset:nat\"]').classList.contains('on') && !document.querySelector('[data-tests-preset=\"preset:all\"]').classList.contains('on') && document.querySelector('#preset-tests-count').classList.contains('is-partial')"));
  await ev("document.querySelector('#apply-preset').click()");
  await until(()=>ev("!document.querySelector('#enroll-preset-summary').hidden && !document.querySelector('#enroll-preset-summary').classList.contains('is-pending') && document.querySelector('#enroll-preset-summary').textContent.includes('Jcloud-ES') && document.querySelector('#enroll-preset-summary').textContent.includes('$12.5 / 年') && document.querySelector('#enroll-preset-summary').textContent.includes('自动续费·按年') && document.querySelector('#enroll-preset-summary').textContent.includes('限流 200 GB') && document.querySelector('#enroll-preset-summary').textContent.includes('1/4 项')"));
  assert.equal(await ev("document.querySelector('#install-command').textContent"), origEnrollCmd, 'In-place preset sync must keep the same install command token');
  await ev("document.querySelector('[data-psel-btn=\"preset-price-currency\"]').click()");
  await until(()=>ev("!!document.querySelector('#enroll-dialog .psel-pop .psel-opt')"));
  await ev("Array.from(document.querySelectorAll('#enroll-dialog .psel-pop .psel-opt')).find(b=>b.textContent.includes('免费')).click()");
  assert(await ev("document.querySelector('#preset-price-amount').disabled===true && readPriceCombo('preset')==='免费'"));
  assert(await ev("!document.querySelector('[data-enroll-tab=reinstall]') && document.querySelector('#enroll-tabs').hidden && document.querySelector('#enroll-title').textContent==='一键添加机器'"));
  // Wait for the dialog's close event: it clears the pending command, so the next one must start after it.
  await ev("new Promise(r=>{const d=document.querySelector('#enroll-dialog');d.addEventListener('close',()=>setTimeout(r,0),{once:true});d.querySelector('[data-close=enroll-dialog]').click();})");
  await ev("document.querySelector('#node-rows [data-node-menu]').click()");
  await until(()=>ev("!!document.querySelector('.act-menu-pop [data-node-action=enrollment]') && !document.querySelector('.act-menu-pop .act-menu-hint')"));
  await ev("document.querySelector('.act-menu-pop [data-node-action=enrollment]').click()");
  await until(()=>ev("document.querySelector('#enroll-dialog').open && !document.querySelector('#enroll-pane-reinstall').hidden && document.querySelector('#enroll-pane-new').hidden && document.querySelector('#enroll-tabs').hidden && document.querySelector('#enroll-title').textContent.includes('重装') && document.querySelector('#reinstall-command').textContent.includes('--reinstall') && document.querySelector('#reinstall-warning').textContent.includes('仅可使用一次')"));
  await ev("document.querySelector('#reinstall-command').textContent=''; document.querySelector('[data-psel-btn=\"enroll-node-select\"]').click()");
  await until(()=>ev("!!document.querySelector('#enroll-dialog .psel-pop .psel-opt')"));
  await ev("Array.from(document.querySelectorAll('#enroll-dialog .psel-pop .psel-opt')).find(b=>b.textContent.includes('现场测试 VPS')).click()");
  await until(()=>ev("!document.querySelector('#generate-enrollment').disabled"));
  await ev("document.querySelector('#generate-enrollment').click()");
  await until(()=>ev("!document.querySelector('#reinstall-result').hidden && document.querySelector('#reinstall-command').textContent.includes('--reinstall')"));
  await ev("document.querySelector('#enroll-dialog [data-close=enroll-dialog]').click()");
  await ev("document.querySelector('#node-rows [data-node-action=edit]').click()");
  await until(()=>ev("document.querySelector('#node-dialog').open"));
  assert(await ev("!document.querySelector('#edit-more').open"));
  await ev("document.querySelector('#edit-more summary').click()");
  assert(await ev("document.querySelector('#edit-more').open && !document.querySelector('#edit-cn-fast-box') && document.querySelectorAll('input[data-test-chk=\"edit\"]').length===4 && Array.from(document.querySelectorAll('input[data-test-chk=\"edit\"]')).every(b=>{const r=b.getBoundingClientRect();return Math.round(r.width)===16 && Math.round(r.height)===16}) && document.querySelector('#edit-auto-renew').getBoundingClientRect().height<=18 && document.querySelector('[data-tests-preset=\"edit:all\"]').classList.contains('on') && document.querySelector('#edit-tests-count').textContent==='全部启用 4 / 4'"));
  await ev("document.querySelector('#edit-price-amount').value='9.9'");
  await ev("document.querySelector('[data-psel-btn=\"edit-price-currency\"]').click()");
  await until(()=>ev("!!document.querySelector('#node-dialog .psel-pop .psel-opt')"));
  await ev("Array.from(document.querySelectorAll('#node-dialog .psel-pop .psel-opt')).find(b=>b.textContent.includes('欧元')).click()");
  await ev("document.querySelector('[data-expiry-bump=\"edit:1\"]').click()");
  await until(()=>ev("document.querySelector('#edit-expiry-mode').value==='date' && /^\\d{4}-\\d{2}-\\d{2}$/.test(document.querySelector('#edit-expiry-date').value) && !document.querySelector('#edit-auto-renew').disabled"));
  await ev("document.querySelector('#edit-auto-renew').click()");
  await until(()=>ev("document.querySelector('#edit-renew-hint').textContent.includes('跟随价格周期') && document.querySelector('#edit-renew-hint').textContent.includes('1 个月')"));
  await ev("document.querySelector('#edit-traffic-limit').value='500'; document.querySelector('#edit-traffic-limit').dispatchEvent(new Event('input',{bubbles:true})); document.querySelector('#edit-traffic-used').value='61.01'; document.querySelector('#edit-traffic-used').dispatchEvent(new Event('input',{bubbles:true})); document.querySelector('[data-tests-preset=\"edit:nat\"]').click()");
  await ev("document.querySelector('#node-form').requestSubmit()");
  await until(()=>ev("!document.querySelector('#node-dialog').open && document.querySelector('#node-rows').textContent.includes('€9.9 / 月') && !!document.querySelector('#node-rows .exp-tag.is-renew') && document.querySelector('#node-rows .exp-tag').textContent.includes('↻') && !!document.querySelector('#node-rows .quota-tag') && document.querySelector('#node-rows').textContent.includes('探针 1/4')"));
  await ev("document.querySelector('#node-rows [data-node-action=edit]').click()");
  await until(()=>ev("document.querySelector('#node-dialog').open && document.querySelector('#edit-price-amount').value==='9.9' && document.querySelector('#edit-price-currency').value==='€' && document.querySelector('#edit-price-period').value==='/ 月' && document.querySelector('#edit-expiry-mode').value==='date' && document.querySelector('#edit-auto-renew').checked===true && document.querySelector('#edit-renew-cycle').value==='auto' && document.querySelector('#edit-more').open && document.querySelector('#edit-traffic-limit').value==='500' && document.querySelector('#edit-traffic-used').value==='' && document.querySelector('#edit-traffic-used-unit').value==='GB' && !document.querySelector('#edit-traffic-quota-box').hidden && document.querySelector('#edit-traffic-quota-text').textContent.includes('61.01 GB / 500 GB') && document.querySelector('[data-tests-preset=\"edit:nat\"]').classList.contains('on')"));
  await ev("document.querySelector('[data-psel-btn=\"edit-traffic-used-unit\"]').click()");
  await until(()=>ev("!!document.querySelector('#node-dialog .psel-pop .psel-opt')"));
  await ev("Array.from(document.querySelectorAll('#node-dialog .psel-pop .psel-opt')).find(b=>b.textContent.includes('MB')).click()");
  await ev("document.querySelector('#edit-traffic-used').value='381.11'; document.querySelector('#edit-traffic-used').dispatchEvent(new Event('input',{bubbles:true})); document.querySelector('[data-tests-preset=\"edit:all\"]').click(); document.querySelector('#node-form').requestSubmit()");
  await until(()=>ev("!document.querySelector('#node-dialog').open && !document.querySelector('#node-rows').textContent.includes('探针 1/4') && document.querySelector('#node-rows').textContent.includes('381.11 MB/500 GB')"));
  assert(await ev("!document.querySelector('#status-filter') && document.querySelectorAll('#view-nodes .filters > .field').length===3"));
  await ev("document.querySelector('#stats [data-open-status=offline]').click()");
  await until(()=>ev("ui.nodeStatus==='offline' && document.querySelector('#stats [data-open-status=offline]').classList.contains('is-active') && $('node-rows').rows.length===0"));
  await ev("document.querySelector('#stats [data-open-status=online]').click()");
  await until(()=>ev("ui.nodeStatus==='online' && $('node-rows').rows.length===1"));
  await ev("document.querySelector('#stats [data-open-status=all]').click()");
  await until(()=>ev("ui.nodeStatus==='all' && document.querySelector('#stats [data-open-status=all]').classList.contains('is-active')"));
  await ev("document.querySelector('[data-view=targets]').click()");
  await until(()=>ev("!!document.querySelector('[data-psel-btn=\"ipq-cfg-interval\"]')"));
  assert.deepEqual(await ev("[document.querySelector('[data-view=targets] .nav-text')?.textContent.trim(), document.querySelector('#page-title')?.textContent.trim(), document.querySelector('[data-collapse-panel=ipq] h2')?.textContent.trim()]"), ['质量检测', '质量检测', 'IP 质量检测']);
  assert(await ev("document.querySelector('#panel-body-ipq').hidden && document.querySelector('#panel-body-speed').hidden && document.querySelector('#panel-body-route').hidden && !document.querySelector('#view-targets #target-rows')"));
  assert(await ev("document.querySelectorAll('[data-open-task-run]').length===4 && !!document.querySelector('[data-open-task-run=ipquality]') && !!document.querySelector('[data-open-task-run=speedtest]') && !!document.querySelector('[data-open-task-run=route]') && !!document.querySelector('[data-open-task-run=block]')"));
  await ev("document.querySelector('[data-open-task-run=speedtest]').click()");
  await until(()=>ev("document.querySelector('#task-run-dialog').open && document.querySelector('[data-task-kind=speedtest].on') && document.querySelectorAll('#task-node-grid .task-node-card.is-selected').length===1"));
  await ev("document.querySelector('#task-run-submit').click()");
  await until(()=>ev("!document.querySelector('#task-run-dialog').open && document.querySelector('#notice').textContent.includes('单线程测速')"));
  await ev("document.querySelector('[data-open-task-run=route]').click()");
  await until(()=>ev("document.querySelector('#task-run-dialog').open && document.querySelector('[data-task-kind=route].on') && !document.querySelector('#task-route-scope')"));
  await ev("document.querySelector('[data-task-mode=schedule]').click()");
  await until(()=>ev("!document.querySelector('#task-schedule-box').hidden"));
  await ev("document.querySelector('[data-task-preset=\"rel:30\"]').click()");
  await until(()=>ev("!document.querySelector('#task-run-submit').disabled && document.querySelector('#task-schedule-preview').textContent.includes('自动向')"));
  await ev("document.querySelector('#task-run-submit').click()");
  await until(()=>ev("document.querySelectorAll('#task-dialog-queue .sched-row').length===1 && document.querySelector('#sched-badge-route').textContent==='1' && !document.querySelector('#sched-queue-panel').hidden"));
  await ev("document.querySelector('#task-run-dialog [data-close=task-run-dialog]').click()");
  await until(()=>ev("!document.querySelector('#task-run-dialog').open && document.querySelectorAll('#sched-queue-list .sched-row').length===1"));
  await ev("document.querySelector('#sched-queue-list [data-sched-action=cancel]').click()");
  await until(()=>ev("document.querySelector('#sched-badge-route').hidden && document.querySelector('#sched-queue-list .sched-st.is-cancelled')!==null"));
  await ev("document.querySelector('#sched-queue-list [data-sched-action=delete]').click()");
  await until(()=>ev("document.querySelector('#sched-queue-panel').hidden"));
  await ev("document.querySelector('.panel-toggle-btn[data-panel-toggle=speed]').click()");
  await until(()=>ev("!document.querySelector('#panel-body-speed').hidden"));
  assert.deepEqual(await ev("[document.querySelectorAll('[data-speed-preset]').length, document.querySelector('[data-speed-preset]')?.dataset.speedPreset, document.querySelector('#speed-cfg-count')?.textContent.includes('未勾选'), document.querySelector('#speed-cfg-grid .speed-prov-box strong')?.textContent]"), [1, 'clear', true, '北京']);
  await ev("document.querySelector('#speed-cfg-save').click()");
  await until(()=>ev("document.querySelector('#notice')?.textContent.includes('已清空')"));
  await ev("document.querySelector('.panel-toggle-btn[data-panel-toggle=route]').click()");
  await until(()=>ev("!document.querySelector('#panel-body-route').hidden && !document.querySelector('#route-cfg-scope') && document.querySelector('#route-cfg-delay').value==='600' && document.querySelectorAll('#route-cfg-grid .speed-prov-box').length===31 && document.querySelectorAll('#route-cfg-grid .speed-chip.on').length===93 && document.querySelectorAll('#route-cfg-node-chips .ct-chip').length===1"));
  await ev("document.querySelector('[data-route-preset=clear]').click()");
  await until(()=>ev("document.querySelectorAll('#route-cfg-grid .speed-chip.on').length===0"));
  await ev("Array.from(document.querySelectorAll('#route-cfg-grid .route-prov-toggle')).find(el=>el.textContent==='江苏').click()");
  await ev("document.querySelector('[data-route-node-pick=all]').click()");
  await until(()=>ev("document.querySelectorAll('#route-cfg-grid .speed-chip.on').length===3 && document.querySelectorAll('#route-cfg-node-chips .ct-chip.on').length===1"));
  assert(await ev("!document.querySelector('#route-cfg-advanced').open && document.querySelector('#route-cfg-advanced').contains($('route-cfg-outbound'))"));
  await ev("document.querySelector('#route-cfg-advanced summary').click()");
  await ev("document.querySelector('[data-psel-btn=\"route-cfg-delay\"]').click()");
  await until(()=>ev("!!document.querySelector('.psel-pop .psel-opt')"));
  await ev("Array.from(document.querySelectorAll('.psel-pop .psel-opt')).find(b=>b.textContent.includes('5 分钟')).click()");
  await until(()=>ev("document.querySelector('#route-cfg-delay').value==='300'"));
  await ev("document.querySelector('#route-cfg-save').click()");
  await until(()=>ev("document.querySelector('#route-cfg-summary').textContent.includes('上线 5 分钟首跑') && document.querySelector('#route-cfg-summary').textContent.includes('已选 1 台机器') && document.querySelector('#route-cfg-summary').textContent.includes('已选 1 省（3 项）')"));
  await ev("document.querySelector('[data-psel-btn=\"ipq-cfg-interval\"]').click()");
  await until(()=>ev("!!document.querySelector('.psel-pop .psel-opt')"));
  await ev("Array.from(document.querySelectorAll('.psel-pop .psel-opt')).find(b=>b.textContent.includes('每 12 小时')).click()");
  await until(()=>ev("document.querySelector('#ipq-cfg-interval').value==='43200' && document.querySelector('[data-psel-btn=\"ipq-cfg-interval\"]').textContent.includes('每 12 小时')"));
  await ev("document.querySelector('[data-view=latency]').click()");
  await until(()=>ev("!document.querySelector('#view-latency').hidden && document.querySelector('#cn-display-count')?.textContent.includes('默认不检测') && document.querySelector('#intl-latency-badge')?.textContent.includes('已关闭') && document.querySelector('#panel-body-cn_display')?.hidden===false && document.querySelectorAll('#cn-display-grid .tgt-prov-box').length===31 && document.querySelectorAll('#cn-display-node-chips .ct-chip').length===1"));
  if(!await ev("!!document.querySelector('script[src^=\"/admin.js?v=\"]') && !!document.querySelector('link[href^=\"/admin.css?v=\"]')"))throw Error('admin assets are not fingerprinted');
  assert.deepEqual(await ev("[location.hash, document.querySelector('#new-node').hidden, document.querySelector('#nav-latency-badge').hidden, !!document.querySelector('#new-target'), !!document.querySelector('#target-more'), document.querySelector('#cn-display-grid .tgt-prov-box strong')?.textContent]"), ['#latency', true, true, false, false, '北京']);
  await call('Page.reload');
  await until(()=>ev("document.querySelector('#app-shell')?.hidden===false && !document.querySelector('#view-latency').hidden && location.hash==='#latency' && document.querySelector('[data-view=latency]').getAttribute('aria-current')==='page' && document.querySelector('#new-node').hidden===true"));
  await until(()=>ev("document.querySelector('#cn-display-count')?.textContent.includes('默认不检测') && document.querySelectorAll('#cn-display-grid .tgt-prov-box').length===31"));
  // Create a custom latency task in admin UI: verify new dialog defaults to 0 pre-selected nodes until manually picked
  await ev("document.querySelector('#new-custom-task').click()");
  await until(()=>ev("document.querySelector('#custom-task-dialog').open && !!document.querySelector('#custom-task-dialog [data-psel-btn=\"ct-protocol\"]') && document.querySelectorAll('#ct-node-chips .ct-chip').length>=1"));
  assert.equal(await ev("ui.customTaskSelectedNodes.size"), 0);
  await ev("document.querySelector('[data-ct-pick=\"online\"]').click()");
  assert.equal(await ev("ui.customTaskSelectedNodes.size"), 1);
  assert.equal(await ev("!!$('ct-node-quick')"),false);
  for(const [width,columns] of [[681,2],[680,1],[390,1]]){
   await call('Emulation.setDeviceMetricsOverride',{width,height:844,deviceScaleFactor:1,mobile:false});
   assert.equal(await ev("getComputedStyle(document.querySelector('.ct-quick-row')).gridTemplateColumns.split(' ').length"),columns);
  }
  await call('Emulation.clearDeviceMetricsOverride');
  for(const [fam,ip,name,hint] of [['v4','127.0.0.1','现场测试 VPS','补充 :端口'],['v6','::1','现场测试 VPS-v6','填 [::1]:端口']]){
   const quick='ct-node-quick-'+fam;
   const button=`document.querySelector('#custom-task-dialog [data-psel-btn="${quick}"]')`;
   const placeholder=`从已接入机器填入 IP${fam}（1 台）…`;
   assert(await ev(`!!${button} && !${button}.disabled`),quick+' PulseSelect');
   assert.deepEqual(await ev(`[...$('${quick}').options].map(o=>[o.value,o.textContent])`),
    [['',placeholder],[`${fam}|现场测试 VPS|${ip}`,`现场测试 VPS (${ip})`]]);
   await ev(`${button}.click(); document.querySelector('#custom-task-dialog .psel-pop [data-psel-idx="1"]').click()`);
   assert.deepEqual(await ev(`[$('ct-target').value,$('ct-protocol').value,$('ct-name').value,$('${quick}').value,
    ${button}.textContent,document.activeElement.id,$('ct-target-hint').textContent.includes('${hint}')]`),
    [ip,'icmp',name,'',placeholder,'ct-target',true]);
   await ev("$('ct-name').value=''; $('ct-target').value=''; $('ct-protocol').value='tcp'; $('ct-protocol').dispatchEvent(new Event('change'))");
  }
  await ev(`document.querySelector('#ct-name').value='FAC-TW'; document.querySelector('#ct-target').value='127.0.0.1:${Number(new URL(origin).port)}'; document.querySelector('#ct-interval').value='60'; document.querySelector('#custom-task-form').requestSubmit();`);
  await until(()=>ev("!document.querySelector('#custom-task-dialog').open && document.querySelector('#custom-task-rows')?.textContent.includes('FAC-TW') && document.querySelector('#custom-task-rows')?.textContent.includes('1 台')"));
  assert(await ev("$('ct-auto-group-btn').hidden"));
  // Optimistic delete: row disappears synchronously on click, server confirms afterwards
  const tmpTask=await api('/api/admin/targets',{name:'TMP-DEL',category:'custom',protocol:'tcp',target:'127.0.0.1:9',interval_sec:60,node_ids:[id],enabled:true});
  await ev("loadLatencyTargets()");
  await until(()=>ev("document.querySelector('#custom-task-rows')?.textContent.includes('TMP-DEL')"));
  assert(await ev("(()=>{const row=[...document.querySelectorAll('#custom-task-rows tr')].find(r=>r.textContent.includes('TMP-DEL'));row.querySelector('.danger-link').click();const armedRow=[...document.querySelectorAll('#custom-task-rows tr')].find(r=>r.textContent.includes('TMP-DEL'));if(armedRow?.querySelector('.danger-link')?.textContent!=='确认删除？历史数据会一起清除')return false;armedRow.querySelector('.danger-link').click();return !document.querySelector('#custom-task-rows').textContent.includes('TMP-DEL') && document.querySelector('#custom-task-rows').textContent.includes('FAC-TW');})()"));
  await until(async()=>!(await api('/api/admin/targets')).targets.some(t=>t.id===tmpTask.id));
  await ev("document.querySelector('[data-ct-view=by-node]').click()");
  await until(()=>ev("!document.querySelector('#custom-by-node-wrap').hidden && !document.querySelector('#ct-node-toolbar').hidden && document.querySelector('#custom-node-list .ct-nrow .ct-mini-tag')?.textContent.includes('FAC-TW') && !document.querySelector('#custom-node-list [data-ct-ov-target]') && document.querySelector('[data-ct-ncount=bound]')?.textContent==='1'"));
  await ev("{const s=document.querySelector('#ct-node-search'); s.value='zz-no-such-node'; s.dispatchEvent(new Event('input',{bubbles:true}))}");
  await until(()=>ev("!!document.querySelector('#custom-node-list .ct-node-none') && !document.querySelector('#custom-node-list .ct-nrow')"));
  await ev("{const s=document.querySelector('#ct-node-search'); s.value=''; s.dispatchEvent(new Event('input',{bubbles:true})); document.querySelector('[data-ct-nfilter=bound]').click()}");
  await until(()=>ev("document.querySelectorAll('#custom-node-list .ct-nrow').length===1 && document.querySelector('[data-ct-nfilter=bound]').classList.contains('on')"));
  await ev("document.querySelector('#custom-node-list .ct-nrow .ct-nrow-btn').click()");
  await until(()=>ev("!!document.querySelector('#custom-node-list .ct-nrow.is-open [data-ct-ov-target]')"));
  await ev("document.querySelector('#custom-node-list [data-ct-ov-target]').click()");
  await until(()=>ev("document.querySelector('#custom-node-list [data-ct-ov-target]')?.classList.contains('on') && document.querySelector('#custom-node-list .ct-ov-sum.is-custom')?.textContent.includes('FAC-TW')"));
  await ev("document.querySelector('[data-ct-nfilter=all]').click()");
  assert(await ev("!document.querySelector('#custom-node-list .ct-nrow').classList.contains('is-open') ? true : (document.querySelector('#custom-node-list .ct-nrow .ct-nrow-btn').click(), true)"));
  assert(await ev("!document.querySelector('#custom-node-list .ct-nrow').classList.contains('is-open') && getComputedStyle(document.querySelector('#custom-node-list .ct-nrow .ct-nrow-btn .panel-chevron')).transform !== getComputedStyle(document.querySelector('.panel-toggle-btn[data-panel-toggle=custom_latency] .panel-chevron')).transform"));
  await ev("document.querySelector('.panel-toggle-btn[data-panel-toggle=custom_latency]').click()");
  assert.deepEqual(await ev("[$('custom-latency-panel').classList.contains('is-collapsed'), $('panel-body-custom_latency').hidden, document.querySelector('.panel-toggle-btn[data-panel-toggle=custom_latency]').getAttribute('aria-expanded'), document.querySelector('.panel-toggle-btn[data-panel-toggle=custom_latency] span').textContent, JSON.parse(localStorage.getItem('pulse.admin.collapsed')).custom_latency]"), [true, true, 'false', '展开', true]);
  await ev("document.querySelector('[data-ct-view=by-task]').click()");
  assert.deepEqual(await ev("[$('custom-latency-panel').classList.contains('is-collapsed'), $('panel-body-custom_latency').hidden, document.querySelector('.panel-toggle-btn[data-panel-toggle=custom_latency] span').textContent, JSON.parse(localStorage.getItem('pulse.admin.collapsed')).custom_latency]"), [false, false, '收起', false]);
  await until(()=>ev("document.querySelector('#custom-task-rows')?.textContent.includes('概览展示')"));
  const facRow="[...document.querySelectorAll('#custom-task-rows tr')].find(r=>r.querySelector('strong')?.textContent==='FAC-TW')";
  const editFac=async checked=>{
   await ev(`[...${facRow}.querySelectorAll('button')].find(b=>b.textContent==='编辑').click()`);
   assert.deepEqual(await ev("[$('custom-task-dialog').open,$('ct-set-overview').checked,$('ct-set-overview').indeterminate,$('ct-set-overview-note').hidden]"),[true,checked,false,true]);
  };
  const toggleFacOverview=async pinned=>{
   await ev("$('ct-set-overview').click(); $('custom-task-form').requestSubmit()");
   await until(()=>ev(`!$('custom-task-dialog').open && !$('save-custom-task').disabled && ${facRow}?.textContent.includes('概览展示')===${pinned}`));
   assert.equal(await ev("$('notice').textContent"),`自定义延迟任务已更新，并已${pinned?'设为':'取消'}所选机器概览页默认展示。`);
  };
  await editFac(true);
  await ev("document.querySelector('[data-close=custom-task-dialog]').click()");
  await editFac(true);
  await toggleFacOverview(false);
  await editFac(false);
  await toggleFacOverview(true);
  assert.equal(await ev("document.querySelector('[data-collapse-panel=cn_display] h2')?.textContent.trim()"), '全国三网延迟');
  assert(await ev("document.querySelectorAll('#view-latency [style]').length===0 && document.querySelectorAll('select:not(.psel-native)').length===0 && document.querySelector('#nav-latency-badge')?.textContent==='1'"));
  // Check node + 5s high-freq + Jiangsu province in unified CN latency panel, plus Intl master toggle
  await ev("document.querySelector('[data-cn-node-pick=\"all\"]').click()");
  await ev("document.querySelector('[data-psel-btn=\"cn-display-interval\"]').click()");
  await until(()=>ev("!!document.querySelector('.psel-pop .psel-opt')"));
  await ev("Array.from(document.querySelectorAll('.psel-pop .psel-opt')).find(b=>b.textContent.includes('每 5 秒')).click()");
  await ev("document.querySelector('[data-cn-prov=\"江苏\"]').click()");
  await until(()=>ev("document.querySelector('#cn-display-count')?.textContent.includes('运行中') && document.querySelector('#cn-display-count')?.textContent.includes('每 5 秒高频检测') && document.querySelector('#nav-latency-badge')?.textContent==='4'"));
  await until(async()=>{const r=await api('/api/admin/latency/cn-display'); return r.items.join(',')==='江苏电信,江苏联通,江苏移动' && r.node_ids.join(',')===String(id) && r.interval_sec===5;});
  // International latency runs on the machines picked here; clearing them stops it (with undo).
  await ev(`document.querySelector('#intl-node-chips [data-intl-node-id="${id}"]').click()`);
  await until(()=>ev("document.querySelector('#intl-latency-badge')?.textContent==='运行中 · 1 台机器' && document.querySelector('#nav-latency-badge')?.textContent==='5'"));
  await until(async()=>(await api('/api/admin/latency/intl-config')).node_ids.join(',')===String(id));
  await ev("document.querySelector('[data-intl-node-pick=none]').click()");
  await until(()=>ev("document.querySelector('#intl-latency-badge')?.textContent==='已关闭' && document.querySelector('#nav-latency-badge')?.textContent==='4'"));
  await until(async()=>(await api('/api/admin/latency/intl-config')).node_ids.length===0);
  // International nodes are listed by group: one chip toggles one node, the row name toggles the row (with undo).
  await api('/api/admin/targets/sync-intl',{groups:['Telegram']});
  await ev("loadLatencyTargets()");
  await until(()=>ev("document.querySelectorAll('#intl-target-grid .intl-row').length===1 && document.querySelectorAll('#intl-target-grid .speed-chip.on').length===5 && document.querySelector('#intl-target-count').textContent==='已选 5 / 5 个节点'"));
  await ev("document.querySelector('#intl-target-grid .speed-chip').click()");
  await until(async()=>{const r=await api('/api/admin/targets'); const tg=(r.targets||r).filter(x=>x.category==='intl'); return tg.filter(x=>!x.enabled).length===1;});
  assert(await ev("document.querySelector('#intl-target-count').textContent==='已选 4 / 5 个节点' && !document.querySelector('#intl-target-grid .route-prov-toggle').classList.contains('is-all')"));
  await ev("document.querySelector('#intl-target-grid .route-prov-toggle').click()");
  await until(async()=>{const r=await api('/api/admin/targets'); return (r.targets||r).filter(x=>x.category==='intl').every(x=>x.enabled);});
  await ev("document.querySelector('#intl-target-grid .route-prov-toggle').click()");
  await until(()=>ev("document.querySelectorAll('#intl-target-grid .speed-chip.on').length===0 && document.querySelector('#notice .notice-act')?.textContent==='撤销'"));
  await ev("document.querySelector('#notice .notice-act').click()");
  await until(async()=>{const r=await api('/api/admin/targets'); return (r.targets||r).filter(x=>x.category==='intl').every(x=>x.enabled);});
  await ev("document.querySelector('#cn-display-clear').click(); document.querySelector('[data-cn-node-pick=\"none\"]').click()");
  await until(()=>ev("document.querySelector('#cn-display-count')?.textContent.includes('默认不检测') && document.querySelector('#nav-latency-badge')?.textContent==='1'"));
  await until(async()=>{const r=await api('/api/admin/latency/cn-display'); return r.items.length===0 && r.node_ids.length===0;});
  await ev("document.querySelector('.panel-toggle-btn[data-panel-toggle=cn_display]').click()");
  await until(()=>ev("document.querySelector('#panel-body-cn_display')?.hidden===true && document.querySelector('.panel-toggle-btn[data-panel-toggle=cn_display]')?.textContent.includes('展开')"));
  await ev("document.querySelector('.panel-toggle-btn[data-panel-toggle=cn_display]').click()");
  await until(()=>ev("document.querySelector('#panel-body-cn_display')?.hidden===false && document.querySelector('.panel-toggle-btn[data-panel-toggle=cn_display]')?.textContent.includes('收起')"));
  await ev("(()=>{const s=document.createElement('select');s.id='dyn-test-sel';s.innerHTML='<option value=\"a\">甲</option><option value=\"b\">乙</option>';document.body.append(s);})()");
  await until(()=>ev("document.querySelector('#dyn-test-sel')?.classList.contains('psel-native') && document.querySelector('[data-psel-btn=\"dyn-test-sel\"]')?.textContent.includes('甲')"));
  await ev("document.querySelector('[data-psel-for=\"dyn-test-sel\"]')?.remove()");
  // Report dual-stack block check (v4 tcp_blocked + v6 ok) and verify admin IP 封锁 view & dialogs
  await api('/api/agent/block-check',{families:[{family:4,targets:[{name:'成都电信',ip:'198.51.100.88',port:44321,icmp_loss:0,tcp_ok:0,tcp_total:4},{name:'成都联通',ip:'198.51.100.89',port:44321,icmp_loss:0,tcp_ok:0,tcp_total:4}]},{family:6,targets:[{name:'四川电信',ip:'2001:db8::66',port:80,icmp_loss:0,tcp_ok:4,tcp_total:4}]}]},token);
  await ev("document.querySelector('[data-view=block]').click()");
  await until(()=>ev("!document.querySelector('#view-block').hidden && document.querySelector('#block-rows')?.textContent.includes('TCP 阻断') && document.querySelector('#block-rows')?.textContent.includes('正常') && document.querySelector('#nav-block-badge')?.textContent==='1'"));
  await ev("document.querySelector('#block-rows .blk-pill.is-bad').click()");
  await until(()=>ev("document.querySelector('#block-detail-dialog').open && document.querySelector('#block-detail-body')?.textContent.includes('198.51.100.88:44321') && document.querySelector('#block-detail-body')?.textContent.includes('0 / 4')"));
  await ev("document.querySelector('#block-detail-dialog [data-close=block-detail-dialog]').click()");
  await ev("document.querySelector('#block-open-targets').click()");
  await until(()=>ev("document.querySelector('#block-targets-dialog').open && document.querySelectorAll('#block-targets-list .blk-target-row').length>=12"));
  await ev("document.querySelector('#block-targets-dialog [data-close=block-targets-dialog]').click()");
  // Verify 个人中心: profile update, MCP 智能接入 multi-token & client config snippets, password change, one-click random password reset & re-login
  await ev("document.querySelector('#side-user-card').click()");
  await until(()=>ev("!document.querySelector('#view-account').hidden && document.querySelector('#acc-hero-user')?.textContent==='@admin' && document.querySelectorAll('#acc-sessions-list .acc-sess-item.is-current').length===1"));
  // One button at the top right flips light/dark for the whole admin.
  const themeWas=await ev("document.documentElement.dataset.theme");
  await ev("document.querySelector('.page-head [data-theme-toggle]').click()");
  assert(await ev(`document.documentElement.dataset.theme!==${JSON.stringify(themeWas)} && document.querySelector('.page-head [data-theme-toggle]').getAttribute('aria-pressed')===String(document.documentElement.dataset.theme==='dark') && !!localStorage.getItem('pulse.theme')`));
  assert(await ev("document.querySelector('#panel-body-acc_mcp').hidden && document.querySelector('#acc-mcp-panel').classList.contains('is-collapsed') && !document.querySelector('#acc-logout-btn') && !document.querySelector('#acc-cli-box')"));
  await ev("document.querySelector('.panel-toggle-btn[data-panel-toggle=acc_mcp]').click()");
  await until(()=>ev("!document.querySelector('#panel-body-acc_mcp').hidden && document.querySelector('#acc-mcp-http-url')?.textContent.endsWith('/api/admin/mcp') && !!document.querySelector('#acc-mcp-tokens-list .empty') && document.querySelector('#acc-mcp-cfg-code')?.textContent.includes('<YOUR_PMCP_TOKEN>') && !document.querySelector('#acc-mcp-ssh-unavail').hidden && document.querySelectorAll('#view-account [style]').length===0 && document.querySelectorAll('select:not(.psel-native)').length===0"));
  assert(await ev("['mcp_token_create','mcp_token_update','mcp_token_revoke','mcp_auth_failed','mcp_ssh_exec','mcp_ssh_blocked'].every(a=>actionNames.has(a)&&auditCategoryOf(a)==='security') && actionNames.has('mcp_tool_write') && auditCategoryOf('mcp_tool_write')==='system' && auditToneOf('mcp_token_create')==='good' && ['mcp_token_revoke','mcp_auth_failed','mcp_ssh_blocked'].every(a=>auditToneOf(a)==='warn')"));
  assert(await ev("!document.querySelector('#acc-mcp-panel').classList.contains('is-collapsed') && JSON.parse(localStorage.getItem('pulse.admin.collapsed')).acc_mcp===false"));
  await ev("document.querySelector('#acc-mcp-name').value='Claude 主力运维'; document.querySelector('#acc-mcp-create-form').requestSubmit()");
  await until(()=>ev("!document.querySelector('#acc-mcp-secret-box').hidden && /^pmcp_[A-Za-z0-9_-]{43}$/.test(document.querySelector('#acc-mcp-secret-output')?.textContent||'') && document.querySelectorAll('#acc-mcp-tokens-list .acc-mcp-item').length===1"));
  const plainMcpTok=await ev("document.querySelector('#acc-mcp-secret-output').textContent.trim()");
  assert(await ev(`document.querySelector('#acc-mcp-stat-enabled')?.textContent==='1' && document.querySelector('#acc-mcp-stat-total')?.textContent==='1' && document.querySelector('#acc-mcp-stat-ssh')?.textContent==='0' && document.querySelector('[data-mcp-act=toggle-scope]')?.textContent==='只读监控' && document.querySelector('[data-mcp-act=toggle-ssh]')?.textContent==='禁止 SSH' && document.querySelector('[data-mcp-act=toggle-enabled]')?.textContent==='已启用' && document.querySelector('#acc-mcp-cfg-code').textContent.includes('serverUrl') && document.querySelector('#acc-mcp-cfg-code').textContent.includes(${JSON.stringify(plainMcpTok)}) && document.querySelector('#acc-mcp-stdio-bar').hidden`));
  await ev("document.querySelector('[data-mcp-client=claude]').click()");
  assert(await ev(`document.querySelector('#acc-mcp-cfg-code').textContent.includes('claude mcp add --transport http pulse-observatory') && document.querySelector('#acc-mcp-cfg-code').textContent.includes(${JSON.stringify(plainMcpTok)})`));
  await ev("document.querySelector('[data-mcp-client=codex]').click()");
  assert(await ev(`document.querySelector('#acc-mcp-cfg-code').textContent.includes('[mcp_servers.pulse-observatory]') && document.querySelector('#acc-mcp-cfg-code').textContent.includes('http_headers') && document.querySelector('#acc-mcp-cfg-code').textContent.includes(${JSON.stringify(plainMcpTok)})`));
  await ev("document.querySelector('[data-mcp-client=cursor]').click()");
  assert(await ev(`document.querySelector('#acc-mcp-cfg-code').textContent.includes('"url":') && !document.querySelector('#acc-mcp-cfg-code').textContent.includes('serverUrl') && document.querySelector('#acc-mcp-cfg-code').textContent.includes(${JSON.stringify(plainMcpTok)})`));
  await ev("document.querySelector('[data-mcp-transport=stdio]').click()");
  assert(await ev(`!document.querySelector('#acc-mcp-stdio-bar').hidden && document.querySelector('#acc-mcp-cfg-code').textContent.includes('pulse_mcp_stdio.py') && document.querySelector('#acc-mcp-cfg-code').textContent.includes('PULSE_MCP_TOKEN') && document.querySelector('#acc-mcp-cfg-code').textContent.includes(${JSON.stringify(plainMcpTok)})`));
  assert(await ev("(async()=>{const r=await fetch('/api/admin/mcp/stdio.py',{credentials:'same-origin'}); const t=await r.text(); return r.status===200 && t.includes('PULSE_MCP_URL') && (r.headers.get('content-disposition')||'').includes('pulse_mcp_stdio.py');})()"));
  await ev("document.querySelector('[data-mcp-transport=http]').click(); document.querySelector('[data-mcp-client=antigravity]').click()");
  await ev("document.querySelector('[data-mcp-act=toggle-scope]').click()");
  await until(()=>ev("document.querySelector('[data-mcp-act=toggle-scope]')?.textContent==='读写编排' && document.querySelector('[data-mcp-act=toggle-scope]').classList.contains('is-write')"));
  await ev("document.querySelector('[data-mcp-act=toggle-ssh]').click()");
  await until(()=>ev("document.querySelector('[data-mcp-act=toggle-ssh]')?.textContent==='允许 SSH' && document.querySelector('#acc-mcp-stat-ssh')?.textContent==='1'"));
  await ev("document.querySelector('[data-mcp-act=toggle-enabled]').click()");
  await until(()=>ev("document.querySelector('[data-mcp-act=toggle-enabled]')?.textContent==='已停用' && document.querySelector('#acc-mcp-stat-enabled')?.textContent==='0' && document.querySelector('#acc-mcp-tokens-list .acc-mcp-item')?.classList.contains('is-disabled')"));
  await ev("document.querySelector('[data-mcp-act=toggle-enabled]').click()");
  await until(()=>ev("document.querySelector('[data-mcp-act=toggle-enabled]')?.textContent==='已启用' && document.querySelector('#acc-mcp-stat-enabled')?.textContent==='1'"));
  await ev("document.querySelector('#acc-mcp-secret-hide').click()");
  assert(await ev(`document.querySelector('#acc-mcp-secret-box').hidden && document.querySelector('#acc-mcp-cfg-code').textContent.includes('<YOUR_PMCP_TOKEN>') && !document.querySelector('#acc-mcp-cfg-code').textContent.includes(${JSON.stringify(plainMcpTok)})`));
  await ev("document.querySelector('[data-mcp-act=revoke]').click()");
  assert(await ev("document.querySelector('[data-mcp-act=revoke]')?.textContent==='确认吊销？客户端将立即断开' && document.querySelector('[data-mcp-act=revoke]').classList.contains('is-confirming')"));
  await ev("document.querySelector('[data-mcp-act=revoke]').click()");
  await until(()=>ev("!!document.querySelector('#acc-mcp-tokens-list .empty') && document.querySelector('#acc-mcp-stat-total')?.textContent==='0' && document.querySelectorAll('#view-account [style]').length===0"));
  await ev("document.querySelector('#acc-display-name').value='运维主号'; document.querySelector('#acc-profile-form').requestSubmit()");
  await until(()=>ev("document.querySelector('#acc-hero-display')?.textContent==='运维主号' && document.querySelector('#side-user-role')?.textContent==='运维主号'"));
  const changedPw='PulseAdmin#2026!';
  await ev(`document.querySelector('#acc-cur-pw').value=${JSON.stringify(key)}; document.querySelector('#acc-new-pw').value=${JSON.stringify(changedPw)}; document.querySelector('#acc-new-pw').dispatchEvent(new Event('input',{bubbles:true})); document.querySelector('#acc-confirm-pw').value=${JSON.stringify(changedPw)};`);
  assert(await ev("document.querySelector('#acc-pw-meter').classList.contains('is-strong')"));
  await ev("document.querySelector('#acc-password-form').requestSubmit()");
  await until(()=>ev("document.querySelector('#notice')?.textContent.includes('已修改') && document.querySelector('#acc-cur-pw').value===''"));
  await ev(`document.querySelector('#acc-reset-cur-pw').value=${JSON.stringify(changedPw)}; document.querySelector('#acc-reset-form').requestSubmit()`);
  await until(()=>ev("!document.querySelector('#acc-reset-result').hidden && document.querySelector('#acc-reset-output')?.textContent.length>=16"));
  const resetPw=await ev("document.querySelector('#acc-reset-output').textContent.trim()");
  // Logging out lands on the public probe page; the admin then asks for the password again.
  await ev("document.querySelector('#logout').click()");
  await until(async()=>{try{return await ev("location.pathname==='/' && !!document.querySelector('#live-app')")}catch{return false}});
  await navigate('/admin');
  await until(async()=>{try{return await ev("document.querySelector('#login-view')?.hidden===false && !ui.authenticated")}catch{return false}});
  await ev(`document.querySelector('#login-username').value='admin'; document.querySelector('#login-password').value=${JSON.stringify(resetPw)}; document.querySelector('#login-form').requestSubmit()`);
  await until(()=>ev("document.querySelector('#app-shell')?.hidden===false"));
  await ev("document.querySelector('[data-view=nodes]').click()");
  await until(()=>ev("!!document.querySelector('[data-node-action=publish]:not([disabled])') && !!document.querySelector('#node-rows .node-blk-flag')"));
  await ev("document.querySelector('[data-node-action=publish]').click()");
  await until(async()=>(await api('/api/nodes')).nodes.length===1);
  await until(()=>ev("$('node-rows').querySelector('[data-node-action=publish]')?.textContent==='下架' && !$('node-rows').querySelector('.node-unpub-tag')"));
  const current=(await api('/api/nodes')).nodes[0];assert.equal(current.id,id);assert.equal(current.status,'online');
  // Exercise enabled-bridge DOM flows without running an installer or contacting Telegram.
  await ev(`(async () => {
    const original = window.fetch;
    window.__bridge = {original, linked:false, offline:false, channel:{telegram_bound:false}};
    window.fetch = async (url, opts) => {
      const mock = window.__bridge;
      if (url === '/api/admin/nodes') {
        const data = await (await original(url, opts)).json();
        Object.assign(data.nodes[0], {public_ipv4:'192.0.2.8', flux:mock.linked
          ? {linked:true, flux_node_id:42, host:'edge.test', ssh_port:2222, auth_type:'password'}
          : {linked:false}});
        return Response.json({...data, flux_enabled:true, flux_online:true, flux_nodes:[{id:42,name:'edge'}]});
      }
      if (url === '/api/admin/enrollments') return Response.json({public_url:location.origin,
        token:'a'.repeat(43), expires_at:Math.floor(Date.now()/1000)+900, combined_command:'forward && probe'});
      if (url === '/api/admin/enrollments/preset') {
        mock.preset = JSON.parse(opts.body);
        return Response.json({ok:true});
      }
      if (url.endsWith('/flux-enroll')) return Response.json({command:'forward only'});
      if (url.endsWith('/flux-probe')) return Response.json({ok:true,
        facts:{OSID:'debian', Arch:'amd64', InitSystem:'systemd', RealmVersion:'2.9.4'}, udp:{Supported:true}});
      if (url.endsWith('/flux-repair')) return Response.json({ok:true, realm:{realm_version:'2.9.4'}, agent:{connected:true}});
      if (url === '/api/admin/nodes/ssh-deploy') {
        mock.ssh = JSON.parse(opts.body);
        mock.linked = true;
        return Response.json({ok:true, node_id:mock.ssh.node_id});
      }
      if (url.endsWith('/edit')) {
        mock.edit = JSON.parse(opts.body);
        return Response.json({ok:true});
      }
      if (url.startsWith('/api/admin/flux/') && mock.offline) return Response.json({error:'offline'}, {status:502});
      if (url === '/api/admin/flux/audit') return Response.json({entries:[
        {action:'nodes.reorder', ts:'2026-12-16T02:30:00Z', at:'2025-01-01T00:00:00Z'},
        {action:'routes.reorder'}, {action:'console.unlock_failed'},
        {action:'route.apply', target:'edge'}, {action:'singbox.create',ok:false}]});
      if (url === '/api/admin/flux/alerts/sync-telegram') {
        mock.channel = {telegram_bound:true, bot_username:'pulse_bot', bound_username:'@owner', bound_user_id:100010001};
        return Response.json(mock.channel);
      }
      if (url === '/api/admin/flux/alerts') {
        if (opts.body) mock.alerts = JSON.parse(opts.body);
        return Response.json({...mock.channel, pulse_telegram_ready:true, pulse_chat_id:'100010001',
          settings:{events:{quota:true},daily_hour:0,excluded_nodes:{node_offline:[42]}}});
      }
      return original(url, opts);
    };
    await loadNodes();
  })()`);
  assert(await ev("document.querySelectorAll('#nav-flux-group [data-view]').length===5 && !document.querySelector('[data-view=fl-settings],#flux-settings-bar,#enroll-mode-bar')"));
  await ev("$('new-node').click()");
  await until(()=>ev("$('enroll-dialog').open && $('install-command').textContent==='forward && probe'"));
  await ev("{$('enroll-flux-box').open=true;const f=$('enroll-flux-form').elements; f.port_start.value=20001; f.port_end.value=20020; f.ssh_port.value=20011; $('enroll-nat-preset').click()}");
  await until(()=>ev("__bridge.preset?.flux_config.skip_udp_probe && __bridge.preset.flux_config.ssh_port===20011 && $('enroll-preset-summary').textContent.includes('20001–20020') && !$('enroll-preset-summary').classList.contains('is-pending')"));
  await ev("document.querySelector('[data-enroll-tab=ssh]').click()");
  assert(await ev("!$('enroll-pane-ssh').hidden && $('enroll-ssh-form').elements.ssh_port.value==='22'"));
  await ev("$('enroll-dialog').close();document.querySelector('.flux-open-attach-btn').click()");
  await until(()=>ev("$('flux-attach-dialog').open && $('flux-attach-command').textContent==='forward only'"));
  await ev("document.querySelector('[data-attach-tab=ssh]').click()");
  assert(await ev("$('flux-attach-ssh-form').elements.host.value==='192.0.2.8'"));
  await ev("$('flux-attach-ssh-form').elements.password.value='test';$('flux-attach-ssh-form').requestSubmit()");
  await until(()=>ev("!$('flux-attach-dialog').open && ui.nodes[0].flux?.linked && __bridge.ssh.node_id===ui.nodes[0].id"));
  await call('Emulation.setDeviceMetricsOverride',{width:1280,height:900,deviceScaleFactor:1,mobile:false});
  assert.deepEqual(await ev(`(()=>{
   const sort=ui.nodeSort;
   ui.nodeSort={...sort,mode:'manual'};
   renderNodes();
   const table=$('nodes-table'), wrap=table.parentElement, row=$('node-rows').rows[0];
   const layout={
    sidebar:document.querySelector('.sidebar').offsetWidth>0,
    manual:!!row.querySelector('.node-drag-grip'),
    buttons:[...row.querySelectorAll('.cell-ops button')].map(b=>b.textContent),
    overflow:wrap.scrollWidth>wrap.clientWidth,
    visible:row.querySelector('[data-node-menu]').getBoundingClientRect().right<=Math.min(wrap.getBoundingClientRect().right,innerWidth)
   };
   ui.nodeSort=sort;
   renderNodes();
   return layout;
  })()`),{sidebar:true,manual:true,buttons:['终端','编辑','下架','更多'],overflow:false,visible:true});
  await call('Emulation.clearDeviceMetricsOverride');
  await ev("editNode(ui.nodes[0])");
  assert(await ev("$('edit-flux-fields').elements.password.disabled && $('edit-flux-fields').elements.private_key.disabled"));
  await ev("$('edit-flux-fields').elements.port_end.value=30000;$('node-form').requestSubmit()");
  await until(()=>ev("__bridge.edit?.flux_config.secret==='' && __bridge.edit.flux_config.auth_type==='password' && __bridge.edit.flux_config.port_end===30000 && !$('node-dialog').open && !$('save-node').disabled"));
  await ev("runNodeAction('flux-probe', ui.nodes[0], document.createElement('button'))");
  await until(()=>ev("$('notice').textContent.endsWith('debian/amd64 · Realm 2.9.4 · UDP 通')"));
  assert.equal(await ev("fluxActionSummary('flux-probe', {udp:{Supported:false}})"), 'UDP 不通');
  assert.equal(await ev("fluxActionSummary('flux-probe', {udp:{Supported:null}})"), 'UDP 未知/跳过');
  assert.equal(await ev("fluxActionSummary('flux-probe', {udp:null})"), 'UDP 未知/跳过');
  await ev("runNodeAction('flux-repair', ui.nodes[0], document.createElement('button'))");
  await until(()=>ev("$('notice').textContent.endsWith('Realm 2.9.4 · 审计 Agent 已连接')"));
  await ev("location.hash='fl-settings'");
  await until(()=>ev("location.hash==='#system' && !$('flux-alert-panel').hidden && !$('flux-alert-settings').hidden"));
  await ev("document.querySelector('.panel-toggle-btn[data-panel-toggle=flux_alert]').click()");
  await ev("location.hash='audit'");
  await until(()=>ev("!$('view-audit').hidden && !$('flux-audit-panel').hidden && $('flux-audit-rows').textContent.includes('下发链路') && document.querySelectorAll('#view-audit [style]').length===0"));
  await ev("document.querySelector('.panel-toggle-btn[data-panel-toggle=flux_audit]').click()");
  assert(await ev("!$('panel-body-flux_alert').hidden && !$('panel-body-flux_audit').hidden && $('flux-alert-daily-hour').options.length===24 && !$('flux-alert-sync-btn').hidden"));
  assert(await ev("$('flux-audit-rows').rows[0].cells[0].textContent===time('2026-12-16T02:30:00Z')"));
  assert(await ev("!$('flux-alert-save-btn').disabled && $('flux-alert-test-btn').disabled"));
  await ev("$('flux-alert-sync-btn').click()");
  await until(()=>ev("!$('flux-alert-test-btn').disabled && $('flux-alert-bot').textContent==='@pulse_bot · @owner · Chat 100010001'"));
  await ev("__bridge.channel={telegram_bound:true,bot_username:'@pulse_bot',bound_username:'owner',bound_user_id:-123};loadFluxAlerts()");
  assert(await ev("!$('flux-alert-test-btn').disabled && $('flux-alert-bot').textContent==='@pulse_bot · @owner · Chat -123'"));
  await ev("__bridge.channel={telegram_bound:false};loadFluxAlerts({channelOnly:true})");
  assert(await ev("$('flux-alert-test-btn').disabled && !$('flux-alert-save-btn').disabled"));
  for (const [category, label] of [['machine','调整机器顺序'], ['route','调整链路顺序']]) {
    await ev(`$('flux-audit-cat').value='${category}';$('flux-audit-cat').dispatchEvent(new Event('change'))`);
    assert(await ev(`$('flux-audit-rows').textContent.includes('${label}')`));
  }
  await ev("$('flux-alert-save-btn').click();$('flux-audit-cat').value='failed';$('flux-audit-cat').dispatchEvent(new Event('change'))");
  await until(()=>ev("__bridge.alerts?.daily_hour===0 && __bridge.alerts.excluded_nodes.node_offline[0]===42 && $('flux-audit-rows').rows.length===2 && $('flux-audit-rows').textContent.includes('创建节点')"));
  assert.equal(await ev("$('flux-audit-rows').rows[0].cells[1].textContent"), '解锁终端失败');
  await ev("__bridge.offline=true;Promise.all([loadSystemView(),loadFluxAudit()])");
  assert(await ev("$('flux-alert-status').textContent.includes('暂不可用') && $('flux-audit-caption').textContent.includes('暂不可用') && $('alert-tg-status').textContent==='已配置启用' && !$('panel-body-sys_backup').hidden"));
  await ev("window.dispatchEvent(new MessageEvent('message',{origin:location.origin,source:$('flux-frame').contentWindow,data:{type:'pulse:open-nodes'}}))");
  await until(()=>ev("location.hash==='#nodes'"));
  await ev("window.fetch=__bridge.original;loadNodes()");
  await api('/api/agent/heartbeat',{metrics:{cpu_percent:0,cpu_steal_percent:0.4,cpu_iowait_percent:1.2,memory_used_bytes:0,memory_total_bytes:2000},management_probe:current.management_probe},token);
  const portNum=Number(new URL(origin).port);
  const cnTarget=await api('/api/admin/targets',{name:'四川电信测试',category:'cn',region:'四川',carrier:'电信',host:'127.0.0.1',port:portNum,trace_enabled:true});
  const cuTarget=await api('/api/admin/targets',{name:'四川联通实时测试',category:'cn',region:'四川',carrier:'联通',host:'127.0.0.1',port:portNum});
  const intlTarget=await api('/api/admin/targets',{name:'AWS 东京',category:'intl',region:'亚洲',carrier:'AWS',host:'127.0.0.1',port:portNum});
  const allTargets=(await api('/api/admin/targets')).targets;
  const customTask=allTargets.find(t=>t.category==='custom'&&t.name==='FAC-TW');
  assert(customTask,'Expected custom task FAC-TW');
  const obsNow=Math.floor(Date.now()/1000);
  await api('/api/agent/observations',{latencies:[{target_id:cnTarget.id,family:'ipv4',status:'ok',rtt_ms:18.4,measured_at:obsNow},{target_id:intlTarget.id,family:'ipv4',status:'ok',rtt_ms:42.5,measured_at:obsNow},{target_id:customTask.id,family:'ipv4',status:'ok',rtt_ms:28.5,sent:3,lost:0,measured_at:obsNow-120},{target_id:customTask.id,family:'ipv4',status:'ok',rtt_ms:29.1,sent:3,lost:0,measured_at:obsNow}],traces:[{target_id:cnTarget.id,protocol:'tcp',family:'ipv4',hops:[{hop:1,ip:'59.43.1.1',hostname:'core1.cn2.example.net',whois:'CN2-GIA',asn:4809,org:'中国电信 CN2',location:'广州',loss_pct:0,last_ms:18.4,avg_ms:18.4,best_ms:18.0,wrst_ms:19.1},{hop:2,asn:4809,org:'中国电信 CN2',location:'上海',loss_pct:0,last_ms:21.2,avg_ms:21.2,best_ms:20.8,wrst_ms:21.9}]}]},token);
  await navigate('/');
  await ev("location.hash='probe'");
  await until(()=>ev("document.querySelector('[data-row-id]')?.textContent.includes('现场测试 VPS')"));
  // Verify zero-CN & zero-Intl default when only custom task is bound: home auto-selects Custom scope, hides CN/Intl scopes & hides Intl tab on node detail
  assert.deepEqual(await ev("[state.scope, !!document.querySelector('[data-setting=scope]'), document.querySelector('.home-custom-pill')?.textContent.includes('FAC-TW')]"), ['自定义', false, true]);
  await ev("document.querySelector('.lu-node-name').click()");
  await until(()=>ev("!!document.querySelector('#ov-lat-card')"));
  assert.deepEqual(await ev("[!!document.querySelector('[data-detail-tab=国际]'), !!document.querySelector('[data-ov-lat-mode$=\":cn\"]'), document.querySelector('#ov-lat-card')?.dataset.ovMode]"), [false, false, 'custom']);
  // Test >6 checked CN items on node: overview card caps at 6 columns while latency tab displays all checked items
  await api('/api/admin/latency/cn-display',{items:['北京电信','北京联通','北京移动','上海电信','上海联通','上海移动','四川电信'],node_ids:[id],interval_sec:60});
  await ev("refresh()");
  await until(()=>ev("state.cnDisplay.length===7 && !!document.querySelector('[data-ov-lat-mode$=\":cn\"]')"));
  await ev("document.querySelector('[data-ov-lat-mode$=\":cn\"]').click()");
  await until(()=>ev("document.querySelector('#ov-lat-card')?.dataset.ovMode==='cn' && document.querySelectorAll('#ov-lat-card .ov-lat-col').length===6 && document.querySelector('#ov-lat-card')?.textContent.includes('6/7')"));
  // Now enable Sichuan 3-carrier @ 5s high-freq + international latency on this machine so subsequent home/overview/compare E2E assertions verify live dual-track CN & Intl display
  await api('/api/admin/latency/cn-display',{items:['四川电信','四川联通','四川移动'],node_ids:[id],interval_sec:5});
  await api('/api/admin/latency/intl-config',{node_ids:[id]});
  await navigate('/');
  await ev("location.hash='probe'");
  await until(()=>ev("document.querySelector('[data-row-id]')?.textContent.includes('现场测试 VPS') && state.cnDisplay.length===3 && state.intlEnabled===true"));
  await ev("if(state.scope!=='国内')document.querySelector('[data-setting=scope][data-value=国内]')?.click()");
  await until(()=>ev("document.querySelector('[data-row-id]')?.textContent.includes('18.4 ms') && document.querySelectorAll('[data-lat-cell]').length===3"));
  // Visitor temporary province dropdown switch on home page & restore default
  await ev("document.querySelector('[data-toggle-menu=prov]').click()");
  await until(()=>ev("!!document.querySelector('.home-prov-pop [data-home-pick-prov=\"北京\"]')"));
  await ev("document.querySelector('.home-prov-pop [data-home-pick-prov=\"北京\"]').click()");
  await until(()=>ev("state.tempSite==='北京'"));
  await ev("document.querySelector('[data-toggle-menu=prov]').click()");
  await until(()=>ev("!!document.querySelector('.home-prov-pop [data-home-pick-prov=\"\"]')"));
  await ev("document.querySelector('.home-prov-pop [data-home-pick-prov=\"\"]').click()");
  await until(()=>ev("state.tempSite==='' && document.querySelector('[data-row-id]')?.textContent.includes('18.4 ms')"));
  assert(await ev("document.documentElement.dataset.theme==='dark' && document.querySelector('[data-theme-toggle]').getAttribute('aria-pressed')==='true'"));
  await ev("document.querySelector('[data-theme-toggle]').click()");
  assert(await ev("document.documentElement.dataset.theme==='light' && document.querySelector('[data-theme-toggle]').getAttribute('aria-pressed')==='false'"));
  await ev("document.querySelector('[data-theme-toggle]').click()");
  assert(await ev("document.documentElement.dataset.theme==='dark' && localStorage.getItem('pulse.theme')===(matchMedia('(prefers-color-scheme: dark)').matches?'auto':'dark')"));
  await ev("document.querySelector('[data-theme-toggle]').click()");
  assert(await ev("document.documentElement.dataset.theme==='light'"));
  await checkBrand('Hop · VPS 网络观测');
  assert(await ev("!!document.querySelector('.logo svg.logo-mark') && !!document.querySelector('.logo svg.logo-word') && document.querySelector('.logo').getAttribute('aria-label')==='Hop' && !document.querySelector('.live-footer') && !document.body.textContent.includes('折线')"));
  assert(await ev("[...document.querySelectorAll('a[href*=\"/admin\"]')].map(a=>a.getAttribute('href')).join()==='/admin' && document.querySelector('.topright [data-live-admin]')?.getAttribute('aria-label')==='管理后台' && !document.body.textContent.includes('真实观测') && !document.body.textContent.includes('线上目录') && !document.body.textContent.includes('前往后台管理') && !document.body.textContent.includes('机器管理')"));
  // Verify home custom latency scope pill & jump into node detail custom Ping chart
  assert(await ev("!!document.querySelector('[data-setting=scope][data-value=自定义]')"));
  await ev("document.querySelector('[data-setting=scope][data-value=自定义]').click()");
  await until(()=>ev("document.querySelector('.home-custom-pill')?.textContent.includes('FAC-TW') && document.querySelector('.home-custom-pill')?.textContent.includes('29.1 ms') && !document.body.textContent.includes('127.0.0.1')"));
  await ev("document.querySelector('.home-custom-pill').click()");
  await until(()=>ev("location.hash.startsWith('#node/') && state.tab==='延迟' && document.querySelector('#live-obs-pane .mon-custom-card')!==null && document.querySelector('#mon-chart-svg')!==null && document.querySelector('#live-obs-pane').textContent.includes('FAC-TW') && document.querySelector('#live-obs-pane [data-obs-lat-source=cn]')!==null"));
  const checkLatency30d=async scope=>{
   assert.equal(await ev("document.querySelectorAll('.mon-range-tabs [data-obs-lat-range]').length"),5,scope+' latency tab count');
   assert(await ev(`!document.querySelector('[data-obs-lat-range="6h"]')`),scope+' must not offer 6h');
   assert.deepEqual(await ev("[...document.querySelectorAll('.mon-range-tabs button')].map(b=>b.textContent)"),['实时','4h','24h','7d','30d']);
   assert(await ev("new Set([...document.querySelectorAll('.mon-range-tabs button')].map(b=>Math.round(b.getBoundingClientRect().top))).size===1"),scope+' latency tabs must fit on one row');
   await ev("document.querySelector('[data-obs-lat-range=\"30d\"]').click()");
   await until(()=>ev(`document.querySelector('[data-obs-lat-range="30d"].on')?.getAttribute('aria-selected')==='true' &&
     LiveObs.obs.latencyCache.get('${id}:30d:ipv4:${scope}')?.data?.window_seconds===2592000 && !!document.querySelector('#mon-chart-svg')`));
   assert(await ev("document.querySelectorAll('#live-app [style]').length===0 && !document.querySelector('#live-obs-pane .live-error')"));
   await ev("document.querySelector('[data-obs-lat-range=live]').click()");
  };
  await checkLatency30d('custom');
  await ev("document.querySelector('[data-obs-lat-source=cn]').click()");
  await until(()=>ev("document.querySelector('#live-obs-pane')?.textContent.includes('18.4ms') && !!document.querySelector('#obs-cnmap-stage')"));
  await checkLatency30d('cn');
  await navigate('/');
  await ev("location.hash='probe'");
  await until(()=>ev("!!document.querySelector('[data-setting=scope][data-value=国内]')"));
  await ev("document.querySelector('[data-setting=scope][data-value=国内]').click()");
  await until(()=>ev("document.querySelector('[data-row-id]')?.textContent.includes('18.4 ms')"));
  assert(await ev("Object.keys(flagAssets).length>=50 && flag({location:'ES',geo:{country_code:'ES'}}).includes('class=\"live-flag\"') && !flag({location:'ES',geo:{country_code:'ES'}}).includes('live-flag-fallback')"));
  assert(await ev("document.querySelector('[data-row-id]').textContent.includes('18.4 ms') && document.querySelector('[data-row-id]').textContent.includes('CN2 GIA') && document.querySelector('[data-row-id]').textContent.includes('€9.9 / 月') && !document.querySelector('[data-row-id] .live-exp-pill') && !document.body.textContent.includes('到期时间') && !document.body.textContent.includes('近7天') && !!document.querySelector('[data-row-id] .live-blk-pill.is-bad') && document.querySelector('[data-row-id]').textContent.includes('TCP 阻断') && !document.body.textContent.includes('198.51.100.88') && !document.body.textContent.includes('44321')"));
  await ev("document.querySelector('[data-row-id] [data-jump-block]').click()");
  await until(()=>ev("location.hash.startsWith('#node/') && state.tab==='IP 质量' && !!document.querySelector('#live-block-card') && document.querySelector('#live-block-card').textContent.includes('TCP 阻断') && document.querySelector('#live-block-card').textContent.includes('成都电信') && document.querySelector('#live-block-card').textContent.includes('0 / 4')"));
  assert(await ev("document.querySelectorAll('#live-block-card [style]').length===0 && !document.querySelector('#live-block-card').textContent.includes('198.51.100.88') && !document.querySelector('#live-block-card').textContent.includes('44321') && !document.querySelector('#live-block-card').textContent.includes('2001:db8::66')"));
  await navigate('/');
  await ev("location.hash='probe'");
  await until(()=>ev("document.querySelector('[data-row-id]')?.textContent.includes('18.4 ms')"));
  assert(await ev("!document.querySelector('#live-kpi-strip,.kpi-card,.probe-deck') && !!document.querySelector('.gr #gr-state') && document.querySelectorAll('.gr [style]').length===0"),'Probe page shows the summary panel instead of the overview cards');
  await ev("location.hash='probe'");
  await until(()=>ev(publicStreamOpen+" && !loading && location.hash==='#probe' && !!document.querySelector('tr [data-lat-cell=cu]')"));
  const checkProbeLayout=async width=>{
   // The map re-places its labels on the next frames after a resize.
   await ev("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>setTimeout(r,120))))");
   const layout=await ev(`(()=>{
    const panel=document.querySelector('.gr');
    const main=panel.querySelector('.gr-main').getBoundingClientRect(),side=panel.querySelector('.gr-status').getBoundingClientRect();
    const stage=panel.querySelector('.dmap-stage').getBoundingClientRect();
    const clipped=[...panel.querySelectorAll('.dmap-pin:not(.is-quiet) .dmap-tag')].filter(el=>{
     const rect=el.getBoundingClientRect();
     return rect.left<stage.left-1 || rect.right>stage.right+1 || rect.top<stage.top-1 || rect.bottom>stage.bottom+1;
    }).map(el=>el.textContent);
    return {
     viewport:innerWidth,overflow:document.documentElement.scrollWidth>innerWidth || panel.scrollWidth>panel.clientWidth,
     clipped,aligned:innerWidth>900?main.right<=side.left+1:main.bottom<=side.top+1,
     styles:document.querySelectorAll('#live-app [style],.lu-directory [style]').length,
     forbidden:/折线|真实观测|线上目录|前往后台管理|机器管理|到期时间|近7天/.test(document.body.textContent) ||
      !!document.querySelector('#live-app a[href*="/admin"]')
    };
   })()`);
   assert.deepEqual(layout,{viewport:width,overflow:false,clipped:[],aligned:true,styles:0,forbidden:false});
  };
  for(const width of [320,375,430,640,641,768,900,901,1280,1920,1440]){
   await call('Emulation.setDeviceMetricsOverride',{width,height:900,deviceScaleFactor:1,mobile:false});
   await checkProbeLayout(width);
  }
  assert(await ev(`(()=>{
   const panel=document.querySelector('.gr');
   return ['实时脉冲','自建节点','网络探针','仅供参考'].every(label=>document.querySelector('.probe-head').textContent.includes(label)) &&
    !panel.querySelector('[data-pick-country]') && document.querySelector('#gr-count').textContent==='1 国 1 地' &&
    document.querySelector('#gr-state .gr-big b')?.textContent==='1/1' &&
    document.querySelector('#gr-state .gr-note')?.textContent.includes('一切正常') &&
    !document.querySelector('.gr .lu-viewpoint') && !!document.querySelector('.lu-directory .live-directory-head .lu-viewpoint [data-setting=family]') &&
    Math.round(placeLatency.get(probeFastPlace))===18;
  })()`),'Probe panel heading, live counts, fastest place and the measuring point inside the list');
  assert(await ev(`(()=>{
   const state=document.querySelector('#gr-state'),count=document.querySelector('#gr-count');
   try{setStreamActive(false);}finally{setStreamActive(true);}
   return state===document.querySelector('#gr-state') && count===document.querySelector('#gr-count') && count.textContent==='1 国 1 地';
  })()`),'Stream fallback and recovery keep the panel in place');
  assert(await ev(`(()=>{
   const saved={nodes:state.nodes,scope:state.scope,site:state.site,family:state.family,window:state.window};
   const fast=()=>probeFastPlace&&Math.round(placeLatency.get(probeFastPlace))+' ms';
   const node=(id,ms)=>({id,name:'N'+id,status:'online',location:'US',cn_enabled:true,
    network_summary:{cn:{四川:{电信:{ipv4:{all:{last_ms:ms},peak:{median_ms:201}}}}},
     intl:{EU:{ipv6:{median_ms:121}}},custom:[{target_id:5,last_ms:32}]}});
   try{
    Object.assign(state,{nodes:[node(1,43.2),node(2,112.8)],scope:'国内',site:'四川',family:'IPv4',window:'全天'});
    patchProbePanel();
    if(fast()!=='43 ms'||document.querySelector('#gr-state .gr-big i')?.textContent!=='/2')return false;
    state.nodes[0].status='offline';patchProbePanel();
    if(fast()!=='113 ms')return false;
    state.window='晚高峰';patchProbePanel();
    if(fast()!=='201 ms')return false;
    state.window='全天';state.family='IPv6';patchProbePanel();
    if(probeFastPlace!=='')return false;
    state.scope='国际';patchProbePanel();
    if(fast()!=='121 ms')return false;
    state.nodes[1].last_live_latency={intl:{EU:{ipv6:{last_ms:62,loss:3}}}};
    patchProbePanel();
    if(fast()!=='62 ms')return false;
    state.scope='自定义';patchProbePanel();
    return fast()==='32 ms';
   }finally{Object.assign(state,saved);patchProbePanel();}
  })()`),'Map marks the fastest online place for the measuring point, sample window and family');

  await ev(`window.__deckRef=document.querySelector('.gr .dmap-ctl button');
   window.__sizeRef=document.querySelector('#gr-count');
   window.__probeRow=document.querySelector('tr[data-row-id]');
   window.__deckRef.focus({preventScroll:true});
   publicStream.dispatchEvent(new MessageEvent('live',{data:JSON.stringify({nodes:[{id:${id},status:'offline'}]})}))`);
  await until(()=>ev("probeFastPlace===''"));
  await checkLive('probe latency SSE',()=>Promise.all([
   api('/api/agent/heartbeat',{metrics:{cpu_percent:42.5,cpu_steal_percent:0.4,cpu_iowait_percent:1.2,memory_used_bytes:500,memory_total_bytes:2000,rx_bytes_per_second:512000,tx_bytes_per_second:256000}},token),
   api('/api/agent/observations',{latencies:[{target_id:cuTarget.id,family:'ipv4',status:'ok',rtt_ms:12.7,measured_at:Math.floor(Date.now()/1000)}]},token)
  ]),`document.querySelector('[data-lat-cell=cu]')?.textContent.includes('12.7 ms') &&
   Math.round(placeLatency.get(probeFastPlace))===13`,['live','latency']);
  assert(await ev(`__deckRef===document.querySelector('.gr .dmap-ctl button') &&
   __sizeRef===document.querySelector('#gr-count') && __sizeRef.textContent==='1 国 1 地' &&
   __probeRow===document.querySelector('tr[data-row-id]') && document.activeElement===__deckRef`),'SSE must preserve the map controls, focus, count and row');
  await checkProbeLayout(1440);
  // Mobile touch viewport (390x844): panel stacks above the map without overflow
  await call('Emulation.setDeviceMetricsOverride',{width:390,height:844,deviceScaleFactor:3,mobile:true});
  await call('Emulation.setTouchEmulationEnabled',{enabled:true});
  await checkProbeLayout(390);
  assert(await ev("(()=>{const r=document.querySelector('.gr-map').getBoundingClientRect();return r.top>=0 && r.top<innerHeight/2;})()"),'Mobile map must start on the first screen');
  await call('Emulation.setTouchEmulationEnabled',{enabled:false});
  await call('Emulation.clearDeviceMetricsOverride');
  assert(await ev("!!document.querySelector('#live-globe') && !document.querySelector('[href*=\"/demo\"]') && !document.querySelector('.live-table thead').textContent.includes('最近心跳') && !document.querySelector('.live-table thead').textContent.includes('IPv6 配置') && document.querySelectorAll('.lu-directory select').length===0 && state.sort==='default' && !!document.querySelector('.live-quick-bar [data-pick-country=\"country:us\"]')"));
  // Public sort menu: default -> manual -> reset default, plus table header asc/desc/default cycle & country quick filter
  await ev("document.querySelector('[data-toggle-menu=sort]').click()");
  await until(()=>ev("!!document.querySelector('.sort-pop [data-pick-sort=default]') && !!document.querySelector('.sort-pop [data-pick-sort=manual]') && !!document.querySelector('.sort-pop [data-toggle-sort-dir]')"));
  await ev("document.querySelector('.sort-pop [data-pick-sort=manual]').click()");
  await until(()=>ev("state.sort==='manual' && !!document.querySelector('.live-drag-bar') && !!document.querySelector('.lu-directory .sort-grip')"));
  await ev("document.querySelector('.live-drag-bar [data-reset-manual]').click()");
  await until(()=>ev("state.sort==='default' && !document.querySelector('.live-drag-bar')"));
  await ev("document.querySelector('[data-th-sort=price]').click()");
  await until(()=>ev("state.sort==='price' && state.sortDir==='asc'"));
  await ev("document.querySelector('[data-th-sort=price]').click()");
  await until(()=>ev("state.sort==='price' && state.sortDir==='desc'"));
  await ev("document.querySelector('[data-th-sort=price]').click()");
  await until(()=>ev("state.sort==='default'"));
  await ev("document.querySelector('.live-quick-bar [data-pick-country=\"country:us\"]').click()");
  await until(()=>ev("state.location==='country:us' && document.querySelector('.live-quick-bar [data-pick-country=\"country:us\"]').classList.contains('on') && document.querySelectorAll('[data-row-id]').length===1 && globePose.targetZoom>1"));
  await ev("document.querySelector('.live-quick-bar [data-clear-tax]').click()");
  await until(()=>ev("state.location==='' && globePose.targetZoom===1 && document.querySelector('.live-quick-bar [data-clear-tax]').classList.contains('on')"));
  // Verify redesigned card view (tri-carrier boxes, sparklines, route pills, zero inline styles)
  await ev("document.querySelector('[data-toggle-menu=view]').click()");
  await until(()=>ev("!!document.querySelector('[data-pick-view=card]')"));
  await ev("document.querySelector('[data-pick-view=card]').click()");
  await until(()=>ev("state.view==='card' && !!document.querySelector('.lc-card .lc-tri-grid') && !!document.querySelector('.lc-card .lc-spark') && !!document.querySelector('.lc-card .lc-route-pill.is-premium') && !document.querySelector('.lc-card .live-exp-pill') && document.querySelector('.lc-card .lc-price').textContent.includes('€9.9') && document.querySelectorAll('.lc-card [style]').length===0"));
  await call('Page.reload');
  await until(()=>ev("typeof state!=='undefined' && state.view==='card' && !!document.querySelector('.lc-card .lc-tri-grid')"));
  await ev("document.querySelector('[data-toggle-menu=view]').click()");
  await until(()=>ev("!!document.querySelector('[data-pick-view=table]')"));
  await ev("document.querySelector('[data-pick-view=table]').click()");
  await until(()=>ev("state.view==='table' && !!document.querySelector('.live-table')"));
  await ev("document.querySelector('[data-row-id] [data-jump-route]').click()");
  await until(()=>ev("location.hash.endsWith('/routes') && state.tab==='路由' && document.getElementById('live-obs-pane')?.textContent.includes('AS4809') && document.getElementById('live-obs-pane')?.textContent.includes('59.43.1.1')"));
  await call('Page.reload');
  await until(()=>ev("typeof state!=='undefined' && location.hash.endsWith('/routes') && state.tab==='路由' && document.getElementById('live-obs-pane')?.textContent.includes('AS4809')"));
  await navigate('/');
  await ev("location.hash='probe'");
  await until(()=>ev("document.querySelector('[data-row-id]')?.textContent.includes('现场测试 VPS')"));
  const pin="document.querySelector('#live-globe-markers [data-map-location=\"country:us\"]')";
  await until(()=>ev(`!!${pin}`));
  assert(await ev(`${pin}.title.includes('美国')&&${pin}.title.includes('机房城市未填写')`));
  assert(await ev("mapKey('US')==='country:us' && mapKey('美国')==='country:us' && mapKey('US / Los Angeles')==='city:洛杉矶' && mapKey('未知机房')===''"));
  await ev(`${pin}.click()`);
  await until(()=>ev("state.location==='country:us' && document.querySelectorAll('[data-row-id]').length===1"));
  await ev("document.querySelector('.lu-node-name').click()");
  await until(()=>ev("!!document.querySelector('[data-detail-tab=性能]') && document.querySelector('[data-live-metrics]')?.textContent.includes('42.5%') && document.querySelector('#ov-lat-card')?.dataset.ovMode==='custom' && document.querySelector('#ov-lat-card')?.textContent.includes('FAC-TW') && document.querySelector('#ov-lat-card')?.textContent.includes('29')"));
  await api('/api/agent/heartbeat',{metrics:{cpu_percent:0,cpu_steal_percent:0.4,cpu_iowait_percent:1.2,memory_used_bytes:0,memory_total_bytes:2000}},token);
  await until(()=>ev("document.querySelector('#live-metrics-card [data-live-metrics]')?.textContent.includes('0.0%')"));
  assert(await ev("document.querySelectorAll('#ov-lat-card [style]').length===0 && !document.querySelector('#ov-lat-card').textContent.includes('127.0.0.1') && !!document.querySelector('#ov-lat-card .ov-spark.is-wide')"));
  const v6Task=await api('/api/admin/targets',{name:'FAC-TW-v6',category:'custom',protocol:'icmp',target:'::1',interval_sec:60,node_ids:[id],enabled:true});
  const reversePins=[v6Task.id,customTask.id];
  const pins=await api(node+'/overview-latency',{mode:'custom',target_ids:reversePins});
  assert.deepEqual(pins.overview_latency.target_ids,reversePins);
  const overviewNames="[...document.querySelectorAll('#ov-lat-card .ov-lat-cname')].map(el=>el.textContent)";
  await until(()=>ev(`${publicStreamOpen} && !loading && ${overviewNames}.length===2`));
  assert.deepEqual(await ev(overviewNames),['FAC-TW','FAC-TW-v6']);
  await ev("document.querySelector('[data-ov-lat-mode$=\":cn\"]').click()");
  await until(()=>ev("document.querySelector('#ov-lat-card')?.dataset.ovMode==='cn' && document.querySelector('#ov-lat-card')?.textContent.includes('电信') && document.querySelector('#ov-lat-card')?.textContent.includes('18')"));
  await ev("document.querySelector('[data-ov-lat-mode$=\":custom\"]').click()");
  await until(()=>ev("document.querySelector('#ov-lat-card')?.dataset.ovMode==='custom' && document.querySelector('#ov-lat-card')?.textContent.includes('FAC-TW')"));
  assert.deepEqual(await ev(overviewNames),['FAC-TW','FAC-TW-v6']);
  // Keep the public card open while the authenticated admin changes order in a second tab.
  const {targetId}=await call('Target.createTarget',{url:'about:blank',background:true});
  try{
   const {sessionId}=await call('Target.attachToTarget',{targetId,flatten:true});
   const adminEval=expr=>ev(expr,sessionId);
   await call('Runtime.enable',{},sessionId);
   await call('Page.navigate',{url:origin+'/admin#latency'},sessionId);
   await until(()=>adminEval("document.querySelectorAll('#custom-task-rows tr[data-ct-id]').length===2"));
   assert.deepEqual(await adminEval(`[...$('custom-task-rows').rows].map(row=>[
    Number(row.querySelector('button[draggable=true][data-ct-drag-id]').dataset.ctDragId),
    row.querySelector('[data-ct-move=up]').disabled,row.querySelector('[data-ct-move=down]').disabled,
    row.querySelector('.proto-tag.v4-on,.proto-tag.v6-on').textContent])`),
    [[customTask.id,true,false,'IPv4'],[v6Task.id,false,true,'IPv6']]);
   assert(await adminEval("!$('ct-auto-group-btn').hidden"));
   await adminEval("document.querySelector('[data-ct-view=by-node]').click()");
   assert(await adminEval("$('ct-auto-group-btn').hidden"));
   await adminEval("document.querySelector('[data-ct-view=by-task]').click()");
   const changeOrder=async(action,expected)=>{
    const start=streamEvents.length;
    await adminEval(action);
    await until(()=>ev(`!loading && ${overviewNames}.join(',')===${JSON.stringify(expected.join(','))}`));
    assert(streamEvents.slice(start).includes('invalidate'),'Task reorder must refresh the open overview via SSE');
    await until(()=>adminEval('!ui.ctSorting'));
    assert.deepEqual(await adminEval("[...$('custom-task-rows').rows].map(row=>row.querySelector('strong').textContent)"),expected);
    assert.deepEqual(await ev(`nodeById(${id}).overview_latency.target_ids`),reversePins);
   };
   const reversed=['FAC-TW-v6','FAC-TW'],grouped=['FAC-TW','FAC-TW-v6'];
   await changeOrder("document.querySelector('#custom-task-rows tr:first-child [data-ct-move=down]').click()",reversed);
   await changeOrder(`{
    const grip=document.querySelector('#custom-task-rows tr:last-child [data-ct-drag-id]');
    grip.focus();
    grip.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowUp',bubbles:true,cancelable:true}));
   }`,grouped);
   await changeOrder(`{
    const grip=document.querySelector('#custom-task-rows tr:last-child [data-ct-drag-id]');
    const row=$('custom-task-rows').rows[0];
    const init={dataTransfer:new DataTransfer(),bubbles:true,cancelable:true,clientY:row.getBoundingClientRect().top+1};
    grip.dispatchEvent(new DragEvent('dragstart',init));
    row.dispatchEvent(new DragEvent('dragover',init));
    row.dispatchEvent(new DragEvent('drop',init));
   }`,reversed);
   await changeOrder("$('ct-auto-group-btn').click()",grouped);
   console.log('PASS custom latency pin order, move, keyboard, drag and auto-group via SSE');
  }finally{await call('Target.closeTarget',{targetId});}
  await api(node+'/ipquality',{family:'ipv4',report:{Head:{Source:'PulseAgent',Time:'2026-01-15T09:31:25Z',Version:'PulseAgent-1.8.0',Command:'PRIVATE_SENTINEL'},Info:{ASN:'3462',Organization:'HiNet',Region:{Code:'TW'},RegisteredRegion:{Code:'TW'},Type:'ISP'},Type:{Usage:{IPinfo:'ISP'},Company:{IPinfo:'ISP'}},Score:{DBIP:'0',SCAMALYTICS:'3'},Factor:{Proxy:{DBIP:false,IPinfo:false},Server:{DBIP:true,IPinfo:false}},Geo:{IPinfo:{Country:'TW',City:'Taipei'},DBIP:{Country:'TW',City:'Taipei'}},Media:{Netflix:{Status:'Unlock',Region:'TW',Type:'Native'},GoogleSearch:{Status:'NoCaptcha'}},LocalMedia:{Bahamut:{Name:'巴哈姆特动画疯',Status:'Yes',Region:'TW'}},Platform:{Apple:'TW',Steam:'TWD',NetflixCDN:'台北 TPE'},Mail:{Port25:false,DNSBlacklist:{Total:100,Clean:100,Marked:0,Blacklisted:0}}}});
  const bgpSample=JSON.stringify({source:'RIPEstat / RIS',family:'ipv4',status:'ok',prefix:'203.0.113.0/24',prefix_length:24,origins:[906],paths:[{as_path:[65001,2914,13335,906],collector:'rrc00',observed_at:1768469400},{as_path:[1299,3356,906],collector:'rrc01',observed_at:1768469400}],rpki:{'906':'valid'},observed_at:1768469400,collectors:['rrc00','rrc01'],truncated:false,warnings:[],top_asns:[{asn:906,path_count:2},{asn:2914,path_count:1},{asn:3356,path_count:1}],fetched_at:1768469400});
  execFileSync(python,['-c','import sqlite3,sys,time;c=sqlite3.connect(sys.argv[1]);c.execute("INSERT OR REPLACE INTO node_reports VALUES(?,?,?,?,?)",(int(sys.argv[2]),"bgp","ipv4",int(time.time()),sys.argv[3]));c.commit();c.close()',path.join(dir,'test.sqlite3'),String(id),bgpSample]);
  await ev("Array.from(document.querySelectorAll('[data-detail-tab]')).find(t=>t.dataset.detailTab==='IP 质量').click()");
  await until(()=>ev("document.getElementById('public-reports')?.textContent.includes('DBIP')"));
  assert(await ev("!!document.querySelector('#public-reports .ipqt-shell') && !!document.querySelector('#public-reports .ipq-matrix') && !!document.querySelector('#public-reports .ipq-bar svg') && document.querySelectorAll('#public-reports [style]').length===0 && document.getElementById('public-reports').textContent.includes('原生 IP') && document.getElementById('public-reports').textContent.includes('Netflix') && document.getElementById('public-reports').textContent.includes('巴哈姆特动画疯') && document.getElementById('public-reports').textContent.includes('Taipei')"));
  await ev("document.querySelector('[data-ipq-view=card]').click()");
  await until(()=>ev("!!document.querySelector('#public-reports .ipq-banner') && document.getElementById('public-reports').textContent.includes('平台地区识别')"));
  assert(await ev("!document.getElementById('public-reports').textContent.includes('PRIVATE_SENTINEL')"));
  await ev("Array.from(document.querySelectorAll('[data-detail-tab]')).find(t=>t.dataset.detailTab==='BGP').click()");
  await until(()=>ev("!!document.querySelector('#live-bgp-stage svg .live-bgp-node')"));
  await ev("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))");
  assert(await ev("document.querySelector('#live-bgp-stage')?.textContent.includes('AS906') && document.querySelector('#live-bgp-stage')?.textContent.includes('NTT') && !document.querySelector('#live-bgp-stage')?.textContent.includes('AS65001')"));
  assert(await ev("document.querySelectorAll('#live-app [style]').length===0"), 'No inline style attributes allowed under strict CSP');
  assert(await ev("reportState.bgpZoom>=0.68"));
  await ev("(()=>{const s=document.querySelector('#live-bgp-stage');const x0=reportState.bgpPan.x;s.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,button:0,pointerId:1,clientX:200,clientY:200}));document.dispatchEvent(new PointerEvent('pointermove',{bubbles:true,pointerId:1,clientX:260,clientY:230}));document.dispatchEvent(new PointerEvent('pointerup',{bubbles:true,pointerId:1,clientX:260,clientY:230}));if(reportState.bgpPan.x<=x0+40)throw Error('BGP pan did not move');})()");
  const zBefore = await ev("reportState.bgpZoom");
  await ev("document.querySelector('[data-bgp-ctl=in]').click()");
  assert(await ev(`reportState.bgpZoom>${zBefore}`));
  await ev("document.querySelector('[data-bgp-node=\"2914\"]').dispatchEvent(new PointerEvent('pointerover',{bubbles:true}))");
  await until(()=>ev("document.querySelector('#live-bgp-tip.on')?.textContent.includes('AS2914')"));
  const nowSec = Math.floor(Date.now()/1000);
  execFileSync(python,['-c',`import sqlite3,sys,json
c=sqlite3.connect(sys.argv[1]);nid=int(sys.argv[2]);ra=int(sys.argv[3])
for d,avg,mx,rtt,rt,ps in [("return",27.9,35.4,56.0,3342,[22,25,29,31,35.4,28,26,27,28,27.6]),("outbound",87.9,157.4,48.0,None,[120,82,65,91,157.4,110,94,76,42,41.6])]:
 c.execute("INSERT OR REPLACE INTO speed_samples(node_id,round_at,family,target_name,region,carrier,direction,status,avg_mbps,max_mbps,tcp_rtt_ms,retrans_pkt,per_sec_json,measured_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",(nid,ra,"ipv4","上海电信","上海","电信",d,"ok",avg,mx,rtt,rt,json.dumps(ps),ra+15))
c.commit();c.close()`,path.join(dir,'test.sqlite3'),String(id),String(nowSec)]);
  await ev("document.querySelector('[data-detail-tab=延迟]').click()");
  await until(()=>ev("document.getElementById('live-obs-pane')?.textContent.includes('FAC-TW') && !!document.querySelector('[data-obs-lat-source=cn]')"));
  await ev("document.querySelector('[data-obs-lat-source=cn]').click()");
  await until(()=>ev("document.querySelector('#live-obs-pane .mon-tbl')?.textContent.includes('18.4ms') && !!document.querySelector('.obs-cnmap svg .obs-prov.has-data')"));
  await ev("document.querySelector('[data-detail-tab=测速]').click()");
  await until(()=>ev("document.getElementById('live-obs-pane')?.textContent.includes('单线程测速') && document.getElementById('live-obs-pane')?.textContent.includes('27.9') && document.getElementById('live-obs-pane')?.textContent.includes('3,342') && document.querySelectorAll('.spd-svg rect').length>=10"));
  await ev("document.querySelector('[data-obs-speed-dir=outbound]').click()");
  await until(()=>ev("document.getElementById('live-obs-pane')?.textContent.includes('87.9') && !document.querySelector('.spd-tbl thead').textContent.includes('重传')"));
  await ev("document.querySelector('[data-detail-tab=国际]').click()");
  await until(()=>ev("document.getElementById('live-obs-pane')?.textContent.includes('AWS 东京') && document.querySelectorAll('.obs-qcell').length>=10"));
  await ev("document.querySelector('[data-detail-tab=路由]').click()");
  await until(()=>ev("document.getElementById('live-obs-pane')?.textContent.includes('AS4809') && document.getElementById('live-obs-pane')?.textContent.includes('CN2 GIA') && document.getElementById('live-obs-pane')?.textContent.includes('线路变化记录') && document.getElementById('live-obs-pane')?.textContent.includes('59.43.1.1') && !!document.querySelector('.rt-hop-tbl .rt-net.premium') && !!document.querySelector('.rt-hop-tbl .rt-host')"));
  assert(await ev("document.querySelectorAll('#live-obs-pane select').length===0 && !!document.querySelector('[data-obs-route-prov-toggle]') && !!document.querySelector('[data-obs-route-dir=outbound]')"));
  await ev("document.querySelector('[data-obs-route-mode=asn]').click()");
  await until(()=>ev("document.getElementById('live-obs-pane')?.textContent.includes('×2')"));
  execFileSync(python,['-c',`import sqlite3,sys,json,datetime
c=sqlite3.connect(sys.argv[1]);nid=int(sys.argv[2]);now=int(sys.argv[3])
day=datetime.datetime.fromtimestamp(now,datetime.timezone(datetime.timedelta(hours=8))).strftime('%Y-%m-%d')
payload={'geekbench5':{'single':561,'multi':1104},'geekbench6':{'single':720,'multi':1450},'sysbench':{'single':914.8,'multi':1834.7,'tool':'sysbench'},'memory':{'read_mibs':19662,'write_mibs':16274.7,'tool':'sysbench'},'disk':{'tool':'fio','4k':{'read_mbs':78,'write_mbs':78,'total_mbs':156,'read_iops':20000,'write_iops':20000,'total_iops':40000}}}
c.execute("INSERT OR REPLACE INTO benchmark_samples(node_id,day_bucket,measured_at,payload_json) VALUES(?,?,?,?)",(nid,day,now,json.dumps(payload)))
c.commit();c.close()`,path.join(dir,'test.sqlite3'),String(id),String(nowSec)]);
  await ev("document.querySelector('[data-detail-tab=性能]').click()");
  await until(()=>ev("!!document.querySelector('#live-history-body svg') && !!document.querySelector('#live-perf-steal svg') && !!document.querySelector('#live-perf-iowait svg') && document.querySelectorAll('#live-bench-box .bench-mini').length===5"));
  assert(await ev("document.querySelector('#live-bench-box').textContent.includes('1,104') && document.querySelector('#live-bench-box').textContent.includes('1,450') && document.querySelector('#live-bench-box').textContent.includes('156') && document.querySelectorAll('#live-bench-box [style]').length===0"));
  await ev("document.querySelector('[data-bench-dmode=iops]').click()");
  await until(()=>ev("document.querySelector('#live-bench-box')?.textContent.includes('40,000')"));
  assert(await ev("document.querySelector('#live-perf-steal').textContent.includes('0.4%') && document.querySelector('#live-perf-iowait').textContent.includes('1.2%')"));
  await until(()=>ev(publicStreamOpen));
  await checkLive('six live performance charts SSE',()=>api('/api/agent/heartbeat',{metrics:{
   cpu_percent:51.7,cpu_steal_percent:0.4,cpu_iowait_percent:1.2,memory_used_bytes:512,memory_total_bytes:1024
  }},token),`historyStore.get('${id}:live')?.samples.at(-1)?.metrics?.cpu_percent===51.7 &&
   document.querySelectorAll('#live-history-body svg.load-svg').length===6 && document.querySelector('#live-history-body .load-mini-val').textContent.includes('51.7%')`,['live']);
  await ev("document.querySelector('[data-history-range-select=\"30d\"]').click()");
  await until(()=>ev(`document.querySelector('[data-history-range-select="30d"].on')?.getAttribute('aria-pressed')==='true' &&
    Array.isArray(historyStore.get('${id}:30d')?.samples) && document.querySelectorAll('#live-history-body[data-history-range="30d"] svg.load-svg').length===6`));
  assert(await ev("document.querySelectorAll('#live-app [style]').length===0"));
  // Verify versioned assets & deferred province-map lazy loading on home page
  await navigate('/');
  await until(()=>ev("!!document.querySelector('#km-monitor-root') && document.querySelectorAll('[data-km-node]').length>0"));
  assert(await ev("!document.querySelector('script[src*=\"province-map.js\"]') && !!document.documentElement.dataset.provinceMap && document.querySelector('script[src*=\"live.js?v=\"]')!==null"), 'Expected versioned assets & lazy province-map');
  await ev("location.hash='probe'");
  await until(()=>ev("document.querySelector('[data-compare]')!==null"));
  await ev("document.querySelector('[data-compare]').click();location.hash='compare'");
  await until(()=>ev("document.querySelector('#live-app')?.textContent.includes('AS906') && document.querySelector('#live-app')?.textContent.includes('AS3462') && document.querySelector('#live-app')?.textContent.includes('18.4 ms') && document.querySelector('#live-app')?.textContent.includes('€9.9 / 月') && !document.querySelector('#live-app')?.textContent.includes('到期时间')"));

  // Enroll a second node (2.6.0) & give both nodes loopback public IPv4 to test live on-demand peer probing
  const en2=await api('/api/admin/enrollments',{});
  const reg2=await api('/api/agent/enroll',{token:en2.token,hostname:'sg-peer-2'});
  const id2=reg2.id, tok2=reg2.token;
  await api(`/api/admin/nodes/${id2}/edit`,{name:'SG-Landing',provider:'RackNerd.com',location:'SG',specs:'c6g.medium · 1 vCPU',price:'$2/月'});
  await api('/api/agent/heartbeat',{hostname:'sg-peer-2',os:'Linux 6.6',agent_version:'2.6.0',ipv6_configured:false,public_ips:{ipv4:'127.0.0.1'}},tok2);
  await api(`/api/admin/nodes/${id2}/publish`,{published:true});
  await api('/api/admin/latency/cn-display',{items:['四川电信','四川联通','四川移动'],node_ids:[id,id2],interval_sec:5});
  // Update node 1 to 2.6.0 with public IPv4 as well
  const st1=JSON.parse(fs.readFileSync(path.join(dir,'agent.json'),'utf8'));
  await api('/api/agent/heartbeat',{hostname:'test-node-1',os:'Linux 6.6',agent_version:'2.6.0',ipv6_configured:false,public_ips:{ipv4:'127.0.0.1'}},st1.token);

  await ev("location.hash='network'");
  await until(()=>ev(`Number(document.querySelector('#net-dest')?.dataset.availCount)>=2 && document.querySelectorAll('#live-app select').length===0`));
  await ev("document.querySelector('[data-net-menu-toggle^=\"origin:\"]').click()");
  await until(()=>ev("!!document.querySelector('[data-net-pick-origin$=\":四川\"]')"));
  await ev("document.querySelector('[data-net-pick-origin$=\":四川\"]').click()");
  await ev("document.querySelector('[data-net-menu-toggle^=\"carrier:\"]').click()");
  await until(()=>ev("!!document.querySelector('[data-net-pick-carrier$=\":电信\"]')"));
  await ev("document.querySelector('[data-net-pick-carrier$=\":电信\"]').click()");
  // Select node1 as relay and node2 as landing destination -> triggers on-demand peer probe!
  await ev("document.querySelector('[data-chain-pick]').click()");
  await until(()=>ev(`!!document.querySelector('input[data-relay-id="${id}"]')`));
  await ev(`document.querySelector('input[data-relay-id="${id}"]').click();document.getElementById('relay-apply').click()`);
  await until(()=>ev("document.querySelectorAll('.chain-stop').length>=2"));
  await ev("document.querySelector('#net-dest').click()");
  await until(()=>ev(`!!document.querySelector('[data-net-pick-dest$=":${id2}"]')`));
  await ev(`document.querySelector('[data-net-pick-dest$=":${id2}"]').click()`);
  await until(()=>ev("document.querySelector('.net-seg.probing')!==null && document.querySelector('#live-app')?.textContent.includes('测量中')"));
  // Node 1 heartbeats to pull the queued peer probe and reports 30.3ms ICMP
  const hbPull=await api('/api/agent/heartbeat',{hostname:'test-node-1',os:'Linux 6.6',agent_version:'2.6.0',ipv6_configured:false,public_ips:{ipv4:'127.0.0.1'}},st1.token);
  assert(Array.isArray(hbPull.peer_probes)&&hbPull.peer_probes.length===1,'Expected 1 queued peer probe');
  await checkLive('network peer probe SSE',()=>api('/api/agent/peer-probe',{results:[{
   probe_id:hbPull.peer_probes[0].probe_id,dst_id:id2,family:'ipv4',status:'ok',rtt_ms:30.3,loss_pct:0,method:'icmp',error:''
  }]},st1.token),`document.querySelector('.chain-head')?.textContent.includes('48.7ms') &&
   document.querySelector('#live-app')?.textContent.includes('30.3ms') && document.querySelector('#live-app')?.textContent.includes('ICMP') &&
   document.querySelectorAll('.net-seg.measured').length>=2 && LiveObs.obs.peerProbes.get('${id}->${id2}:ipv4')?.state==='ready'`,['peer_probe']);
  assert(await ev("document.querySelector('[data-reprobe-chain]')!==null"));
  await ev("document.querySelector('#net-add-chain').click()");
  await until(()=>ev("document.querySelectorAll('.chain-card').length===2"));
  // Give both series common timestamps, distinct medians and a partial loss sample.
  const cdnTarget=await api('/api/admin/targets',{name:'CDN 样本',category:'intl',region:'亚洲',carrier:'CDN',host:'127.0.0.1',port:portNum});
  const jsTarget=await api('/api/admin/targets',{name:'江苏移动测试',category:'cn',region:'江苏',carrier:'移动',host:'127.0.0.1',port:portNum});
  await api('/api/agent/heartbeat',{ipv6_configured:true,public_ips:{ipv4:'127.0.0.1',ipv6:'::1'}},st1.token);
  const cmpNow=Math.floor(Date.now()/1000);
  for(const [agentToken,rtt] of [[st1.token,18.4],[tok2,38.4]]){
   const samples=(target,family,ms)=>[480,360,240,120,0].map(age=>({
    target_id:target.id,family,status:'ok',rtt_ms:ms,sent:4,lost:agentToken===tok2?1:0,measured_at:cmpNow-age
   }));
   const latencies=[...samples(cnTarget,'ipv4',rtt),...samples(jsTarget,'ipv4',rtt+44)];
   if(agentToken===st1.token)latencies.push(...samples(cnTarget,'ipv6',27.8),...samples(jsTarget,'ipv6',73.9));
   latencies.push({target_id:cdnTarget.id,family:'ipv4',status:'ok',rtt_ms:rtt+34.1,measured_at:cmpNow});
   await api('/api/agent/observations',{latencies},agentToken);
  }
  await call('Page.reload');
  await until(()=>ev("location.hash==='#network' && document.querySelectorAll('.chain-card').length===2 && document.querySelector('#live-app')?.textContent.includes('四川')"));

  // Detail navigation must include every published node, even with an active home search.
  await until(()=>ev(publicStreamOpen+" && !loading && state.nodes.length===2"));
  const detailClick=selector=>ev(`document.querySelector(${JSON.stringify(selector)}).click()`);
  const detailOrder=await ev("state.nodes.map(n=>n.id)");
  const detailPosition=nid=>`document.querySelector('.detail-node-sw [data-detail-sw-toggle] .detail-sw-pos')?.textContent==='${detailOrder.indexOf(nid)+1}/2'`;
  await ev(`state.q='现场测试';location.hash='node/${id}'`);
  await until(()=>ev(`${detailPosition(id)} && !!document.querySelector('[data-ov-lat-mode$=":cn"]')`));
  assert.deepEqual(await ev("[...document.querySelectorAll('.detail-sw-step')].map(b=>Number(b.dataset.detailPickNode))"),[id2,id2]);
  const ovStart=requests.length;
  await detailClick('[data-ov-lat-mode$=":cn"]');
  assert.deepEqual(await ev("[...document.querySelectorAll('.ov-fam-seg button')].map(b=>b.textContent)"),['v4','v6']);
  const pickFamily=async family=>{
   await detailClick(`.ov-fam-seg [data-setting=family][data-value=${family}]`);
   assert(await ev(`state.family==='${family}' && !!document.querySelector('.ov-fam-seg .on[data-value=${family}][aria-pressed=true]')`));
  };
  await pickFamily('IPv6');
  await until(()=>ev("!!document.querySelector('.ov-lat-col .ov-spark polyline')"));
  await pickFamily('IPv4');
  await until(()=>ev("!!document.querySelector('.ov-lat-col .ov-spark polyline')"));
  for(const family of ['ipv4','ipv6']){
   assert(requests.slice(ovStart).some(p=>{
    const u=new URL(p,origin);
    return u.pathname===`/api/nodes/${id}/latency` && u.searchParams.get('range')==='24h' &&
     u.searchParams.get('family')===family && u.searchParams.get('scope')==='cn';
   }),'Expected a 24h domestic latency request for '+family);
  }
  const openDetailPicker=async()=>{
   await detailClick('[data-detail-sw-toggle]');
   await ev("new Promise(resolve=>requestAnimationFrame(()=>resolve(true)))");
   assert(await ev(`!!document.querySelector('.detail-node-pop #detail-node-search') && document.activeElement.id!=='detail-node-search' &&
    document.querySelectorAll('#detail-node-pop-list .detail-pop-item').length===2 && !document.querySelector('#live-app [style]')`),
    'Opening the node picker must not focus search or introduce inline styles');
  };
  for(const width of [375,390]){
   await call('Emulation.setDeviceMetricsOverride',{width,height:812,deviceScaleFactor:3,mobile:true});
   await openDetailPicker();
   assert(await ev(`(()=>{
    const card=document.querySelector('#ov-lat-card').getBoundingClientRect();
    const controls=document.querySelectorAll('.ov-lat-head button');
    return controls.length===6 && [...controls].every(b=>{
     const r=b.getBoundingClientRect();
     return r.width>0 && r.left>=card.left && r.right<=card.right;
    }) && [...document.querySelectorAll('.detail-node-pop,.detail-node-sw button,.ov-lat-head,#ov-lat-card')].every(el=>{
     const r=el.getBoundingClientRect();
     return r.width>0 && r.left>=8 && r.right<=${width}-8;
    }) && document.documentElement.scrollWidth<=${width};
   })()`),'Node picker and domestic latency controls must fit '+width+'px');
   await detailClick('.live-node-title');
   assert(await ev("!document.querySelector('.detail-node-pop')"));
  }
  await call('Emulation.clearDeviceMetricsOverride');
  await detailClick('[data-detail-tab=规格]');
  await openDetailPicker();
  await call('Input.dispatchKeyEvent',{type:'keyDown',key:'Escape',code:'Escape'});
  await call('Input.dispatchKeyEvent',{type:'keyUp',key:'Escape',code:'Escape'});
  await until(()=>ev("!document.querySelector('.detail-node-pop') && document.activeElement.matches('[data-detail-sw-toggle]')"));
  await openDetailPicker();
  assert(await ev(`(()=>{
   const input=document.querySelector('#detail-node-search'), list=document.querySelector('#detail-node-pop-list');
   input.focus();input.value='racknerd';input.dispatchEvent(new Event('input',{bubbles:true}));
   return document.activeElement===input && list.isConnected && list.querySelectorAll('.detail-pop-item').length===1 &&
    list.querySelector('.detail-pop-item').textContent.includes('SG-Landing');
  })()`),'Search by provider must update only the list and preserve the input');
  await detailClick(`.detail-pop-item[data-detail-pick-node="${id2}"]`);
  await until(()=>ev(`location.hash==='#node/${id2}/specs' && state.tab==='规格' && ${detailPosition(id2)} &&
   !!document.querySelector('[data-detail-tab=规格].on') && !document.querySelector('.detail-node-pop')`));
  await detailClick('.detail-sw-step:last-child');
  await until(()=>ev(`location.hash==='#node/${id}/specs' && ${detailPosition(id)}`));
  await detailClick('.detail-sw-step:first-child');
  await until(()=>ev(`location.hash==='#node/${id2}/specs' && ${detailPosition(id2)}`));
  await detailClick('[data-detail-tab=概览]');
  await pickFamily('IPv6');
  assert(await ev("!!document.querySelector('.ov-nov6-banner')"),'IPv4-only nodes must retain the family switch above the banner');
  await pickFamily('IPv4');
  await ev("state.q=''");

  // Revisit compare with both published nodes and the first selection restored from preferences.
  const cmpStart=requests.length;
  const cmpRequests=(start,region,range,family='ipv4')=>requests.slice(start).map(p=>new URL(p,origin))
   .filter(u=>u.pathname==='/api/compare/latency' && u.searchParams.get('region')===region &&
    u.searchParams.get('range')===range && u.searchParams.get('family')===family)
   .map(u=>u.searchParams.get('nodes'));
  const cmpSeries='#cmp-chart-svg polyline';
  const cmpStats=()=>ev(`[...document.querySelectorAll('.cmp-stat-tbl tbody tr')].map(row=>
   [...row.querySelectorAll('td')].map(cell=>cell.textContent.trim()))`);
  const expectedStats=(ms,loss)=>[ms,ms,ms,'0.0 ms',loss,ms];
  await ev("location.hash='compare'");
  await until(()=>ev(publicStreamOpen+" && !loading && state.nodes.length===2 && !!document.querySelector('#clear-compare')"));
  const cmpClick=selector=>ev(`document.querySelector(${JSON.stringify(selector)}).click()`);
  const cmpOpen=`location.hash==='#compare' && !!document.querySelector('.cmp-pop[role=dialog]') &&
   document.querySelector('#cmp-add-toggle').getAttribute('aria-expanded')==='true'`;
  const cmpClosed="location.hash==='#compare' && !document.querySelector('.cmp-pop') && document.querySelector('#cmp-add-toggle').getAttribute('aria-expanded')==='false'";
  const samePicker=`${cmpOpen} && __cmpPop===document.querySelector('.cmp-pop') && __cmpSearch===document.querySelector('#cmp-search')`;
  const unfocusedPicker=`${samePicker} && document.activeElement!==__cmpSearch`;
  const openPicker=async selector=>{
   await cmpClick(selector);
   await ev("window.__cmpSearch=document.querySelector('#cmp-search');window.__cmpPop=document.querySelector('.cmp-pop')");
   assert(await ev(`!!__cmpSearch && ${unfocusedPicker}`),selector+' must open the picker without focusing search');
  };
  await openPicker('#cmp-add-toggle');
  await cmpClick('#clear-compare');
  assert(await ev(unfocusedPicker));
  await cmpClick('[data-cmp-close]');
  assert(await ev(`state.compare.length===0 && document.querySelector('#cmp-body').textContent.includes('选择最多 5 台机器并排对比') &&
   !document.querySelector('#cmp-body').textContent.includes('当前暂无符合条件的机器') && !document.querySelector('#clear-compare')`));
  await openPicker('#cmp-add-toggle');
  await cmpClick('#cmp-add-toggle');
  assert(await ev(cmpClosed));
  await openPicker('#cmp-body [data-cmp-open]');
  const sgOnly=`document.querySelectorAll('#cmp-pop-list [data-cmp-pick]').length===1 &&
   document.querySelector('#cmp-pop-list [data-cmp-pick]').textContent.includes('SG-Landing')`;
  const allOptions="document.querySelectorAll('#cmp-pop-list [data-cmp-pick]').length===2";
  await cmpClick('[data-cmp-loc="country:sg"]');
  assert(await ev(`${unfocusedPicker} && ${sgOnly}`),'Country filter must narrow the list in place');
  await cmpClick('[data-cmp-filter]');
  assert(await ev(`${unfocusedPicker} && ${allOptions}`),'All nodes must return without focusing search');
  await cmpClick(`[data-cmp-pick="${id}"]`);
  assert(await ev(`${unfocusedPicker} && !!document.querySelector('#clear-compare') && !!document.querySelector('.cmp-picked-bar [data-cmp-open]')`));
  await cmpClick(`[data-cmp-pick="${id2}"]`);
  assert(await ev(`${unfocusedPicker} && state.compare.length===2 && document.querySelectorAll('.cmp-picked-bar .cmp-chip').length===2 &&
   document.querySelectorAll('#cmp-pop-list [aria-selected=true]').length===2 && document.querySelectorAll('.cmp-matrix-tbl thead th').length===3 &&
   document.querySelector('.cmp-matrix-tbl thead').textContent.includes('现场测试 VPS') && document.querySelector('.cmp-matrix-tbl thead').textContent.includes('SG-Landing') &&
   document.querySelector('#cmp-pop-stat').textContent.includes('2 / 5') && !document.querySelector('.cmp-count-badge') &&
   !document.querySelector('#cmp-add-toggle').textContent.includes('2') && !document.querySelector('#live-app').textContent.includes('到期')`),'Both columns must appear immediately with the picker still open');
  assert(await ev(`['.cmp-deck-card','.cmp-stat-card','.cmp-chart-card','.cmp-matrix-card',
   '[data-cmp-family=ipv4][aria-pressed=true]','[data-cmp-range="24h"][aria-pressed=true]',
   '[data-cmp-prov-toggle]','[data-cmp-carrier=电信][aria-pressed=true]'].every(s=>document.querySelector(s))`));
  assert.deepEqual(await ev("[...document.querySelectorAll('[data-cmp-range]')].map(b=>b.dataset.cmpRange)"),['live','4h','24h','7d','30d']);
  await until(()=>ev(`document.querySelector('.cmp-verdict')?.textContent.includes('中位延迟最低') &&
   document.querySelector('.cmp-matrix-tbl')?.textContent.includes('1,450') &&
   document.querySelectorAll('.cmp-spd-svg').length>=2 && document.querySelector('[data-cmp-fold=aws]') &&
   document.querySelector('.cmp-matrix-tbl').textContent.includes('52.5 ms')`));
  assert.equal(await ev(`document.querySelectorAll('${cmpSeries}').length`),2);
  assert.deepEqual(await cmpStats(),[expectedStats('18.4 ms','0.0%'),expectedStats('38.4 ms','25.0%')]);
  assert.deepEqual(cmpRequests(cmpStart,'四川','24h').flatMap(ids=>ids.split(',')).sort(),[String(id),String(id2)].sort(),
   'Initial selection and re-selection must share fresh or pending provincial data');
  // Only machines chosen for international latency fetch it (node id is chosen, id2 is not).
  for(const [nid,chosen] of [[id,true],[id2,false]]){
   assert.equal(requests.slice(cmpStart).some(p=>{
    const u=new URL(p,origin);
    return u.pathname==='/api/nodes/'+nid+'/latency' &&
     ['range=24h','family=ipv4','scope=intl','fmt=v2','points=0'].every(kv=>u.searchParams.has(...kv.split('=')));
   }),chosen,'International statistics requested only for chosen machines (node '+nid+')');
  }
  assert(await ev(samePicker),'Detail hydration must preserve the open picker and focused search');
  assert(await ev(`['RackNerd.com','c6g.medium'].every(label=>
   document.querySelector('.cmp-matrix-tbl tbody').textContent.includes(label))`),'Dotted provider and instance labels must remain visible');
  assert(await ev(`[...document.querySelectorAll('.cmp-spd-svg')].every(svg=>
   svg.matches('.cmp-spd-cell[title] > .cmp-spd-val + svg[aria-hidden=true]') &&
   svg.querySelectorAll('.cmp-spd-bg[height="18"] + .cmp-spd-fg').length===10 &&
   getComputedStyle(svg.querySelector('.cmp-spd-bg')).fill!==getComputedStyle(svg.querySelector('.cmp-spd-fg')).fill)`),
   'Each speed reading must have ten distinct tracks and bars');
  assert(await ev(`document.querySelector('.cmp-verdict').textContent.includes('现场测试 VPS') &&
   document.querySelector('.cmp-verdict').textContent.includes('20.0 ms') &&
   !document.querySelector('.cmp-win-badge') &&
   document.querySelector('.cmp-stat-tbl .is-loss').textContent.includes('25')`),'Expected a 20 ms lead and a 25% loss warning');
  assert(await ev(`(()=>{
   const matrix=document.querySelector('.cmp-matrix-tbl'),rows=[...matrix.rows];
   const has=(name,value)=>rows.some(r=>r.cells[0].textContent.includes(name)&&r.textContent.includes(value));
   return matrix.querySelectorAll('.cmp-sec-row').length>=8 && matrix.querySelector('.cmp-win-dot') &&
    ['40,000','27.9','87.9','AS906','AS3462','巴哈姆特动画疯'].every(t=>matrix.textContent.includes(t)) &&
    has('Netflix','解锁') && has('AWS 东京','42.5 ms') && has('CDN 样本','52.5 ms') &&
    !['到期','expires_at','127.0.0.1','59.43.1.1','198.51.100.88','sg-peer-2','test-node-1','core1.cn2.example.net','PRIVATE_SENTINEL']
     .some(t=>document.querySelector('#live-app').innerHTML.includes(t));
  })()`),'Expected complete, redacted comparison matrix');
  await ev('__cmpSearch.focus()');
  await call('Input.insertText',{text:'SG-Landing'});
  assert(await ev(`${samePicker} && document.activeElement===__cmpSearch && __cmpSearch.selectionStart===10 && ${sgOnly}`),'Filtering must retain the search input and caret');
  await ev("window.__cmpOption=document.querySelector('#cmp-pop-list [data-cmp-pick]')");
  await checkLive('compare CPU SSE with picker open',()=>api('/api/agent/heartbeat',{metrics:{cpu_percent:63.4}},st1.token),
   `${samePicker} && document.activeElement===__cmpSearch && __cmpSearch.value==='SG-Landing' && __cmpOption.isConnected &&
    document.querySelector('.cmp-matrix-tbl tbody')?.textContent.includes('63.4%')`,['live']);
  await ev('__cmpSearch.blur()');
  await cmpClick('[data-cmp-clear-q]');
  assert(await ev(`${unfocusedPicker} && __cmpSearch.value==='' && ${allOptions}`),'Clearing a blurred search must not reopen the keyboard');
  await cmpClick('[data-cmp-close]');
  assert(await ev(cmpClosed));
  await openPicker('.cmp-picked-bar [data-cmp-open]');
  await call('Input.dispatchKeyEvent',{type:'keyDown',key:'Escape',code:'Escape'});
  await call('Input.dispatchKeyEvent',{type:'keyUp',key:'Escape',code:'Escape'});
  assert(await ev(cmpClosed),'Escape must dismiss the picker');
  await openPicker('#cmp-add-toggle');
  await cmpClick('#live-app h1');
  assert(await ev(cmpClosed),'Outside click must dismiss the picker');
  const cmpPressed=async selector=>{
   await cmpClick(selector);
   assert(await ev(`document.querySelector(${JSON.stringify(selector)})?.getAttribute('aria-pressed')==='true'`),selector+' must be selected');
  };
  // Hold a cold request across a second hydration and make the first attempt fail.
  const pauseRange=range=>call('Fetch.enable',{patterns:[{urlPattern:origin+'/api/compare/latency*range='+range+'*'}]});
  await pauseRange('4h');
  const fourStart=requests.length;
  await cmpPressed('[data-cmp-range="4h"]');
  const cold=await until(()=>pausedRequests.shift());
  await ev('LiveCompare.patchSelection()');
  assert(await ev(`document.querySelector('#cmp-chart-svg').textContent.includes('正在加载延迟趋势…') &&
   !document.querySelector('#cmp-chart-svg').textContent.includes('当前范围暂无样本')`));
  for(const cells of await cmpStats())assert.deepEqual([cells[0],cells[2],cells[3]],['…','…','…']);
  await call('Fetch.fulfillRequest',{requestId:cold.requestId,responseCode:503,body:''});
  await call('Fetch.disable');
  await until(()=>ev(`document.querySelector('#cmp-chart-svg').textContent.includes('延迟趋势加载失败') &&
   !!document.querySelector('[data-cmp-retry]') && !document.querySelector('#live-app [style]')`));
  assert.deepEqual(cmpRequests(fourStart,'四川','4h'),[`${id},${id2}`]);
  await cmpClick('[data-cmp-retry]');
  await until(()=>ev(`document.querySelectorAll('${cmpSeries}').length===2 &&
   [...document.querySelectorAll('${cmpSeries}')].every(p=>p.points.length>=5) && !document.querySelector('[data-cmp-retry]')`));
  assert.deepEqual(cmpRequests(fourStart,'四川','4h'),[`${id},${id2}`,`${id},${id2}`]);
  await ev(`(()=>{
   const svg=document.querySelector('#cmp-chart-svg'),points=svg.querySelector('polyline').points;
   svg.scrollIntoView({block:'center',behavior:'instant'});
   const point=points.getItem(points.length-1).matrixTransform(svg.getScreenCTM());
   svg.dispatchEvent(new PointerEvent('pointermove',{bubbles:true,clientX:point.x,clientY:point.y}));
   window.__cmpChart=svg;
   window.__cmpTip=document.querySelector('#cmp-chart-tip');
   window.__cmpY=scrollY;
  })()`);
  const cmpHover=`__cmpChart===document.querySelector('#cmp-chart-svg') && __cmpTip===document.querySelector('#cmp-chart-tip') &&
   !__cmpTip.hidden && __cmpTip.getBoundingClientRect().width>0 && __cmpTip.textContent.includes('现场测试 VPS') &&
   __cmpTip.textContent.includes('SG-Landing') && !!document.querySelector('#cmp-crosshair') &&
   document.querySelectorAll('#cmp-hover-dots circle').length===2 && !document.querySelector('#live-app [style]')`;
  await until(()=>ev(cmpHover));
  assert(await ev(`__cmpTip.textContent.includes('18.4') && __cmpTip.textContent.includes('38.4') &&
   __cmpTip.textContent.indexOf('现场测试 VPS')<__cmpTip.textContent.indexOf('SG-Landing')`),'Hover values must be sorted by raw RTT');
  await checkLive('compare latency SSE while hovering',()=>api('/api/agent/observations',{latencies:[{
   target_id:cnTarget.id,family:'ipv4',status:'ok',rtt_ms:22.6,measured_at:Math.floor(Date.now()/1000)
  }]},st1.token),`${cmpHover} && scrollY===__cmpY && document.querySelector('[data-cmp-live="lat-last:${id}"]')?.textContent.includes('22.6')`,['latency']);
  await cmpClick(`[data-cmp-series-toggle="${id2}"]`);
  assert(await ev(`state.compare.length===2 && document.querySelectorAll('${cmpSeries}').length===1`),'Hiding a series must retain the node');
  await cmpClick(`[data-cmp-series-toggle="${id2}"]`);
  await cmpPressed('[data-cmp-metric=loss]');
  const smoothBefore=await ev("document.querySelector('[data-cmp-smooth]').getAttribute('aria-pressed')");
  await cmpClick('[data-cmp-smooth]');
  assert.equal(await ev("document.querySelector('[data-cmp-smooth]').getAttribute('aria-pressed')"),String(smoothBefore!=='true'));
  await cmpPressed('[data-cmp-metric=latency]');
  const carrierStart=requests.length;
  await cmpPressed('[data-cmp-carrier=联通]');
  assert(await ev("document.querySelector('.cmp-stat-tbl').textContent.includes('12.7')"));
  await cmpPressed('[data-cmp-carrier=移动]');
  assert(await ev("document.querySelector('#cmp-chart-svg').textContent.includes('当前范围暂无样本')"));
  assert.deepEqual(cmpRequests(carrierStart,'四川','4h'),[],'Switching carrier must only read cached targets');
  await cmpClick('[data-cmp-prov-toggle]');
  assert.equal(await ev("new Set([...document.querySelectorAll('.cmp-prov-pop [data-cmp-pick-prov]')].map(b=>b.dataset.cmpPickProv)).size"),31);
  await cmpClick('[data-cmp-pick-prov=江苏]');
  assert(await ev("!document.querySelector('.cmp-prov-pop') && document.querySelector('.cmp-stat-card').textContent.includes('江苏')"));
  await until(()=>ev(`document.querySelectorAll('${cmpSeries}').length===2`));
  assert.deepEqual(cmpRequests(carrierStart,'江苏','4h'),[`${id},${id2}`]);
  assert.deepEqual(await cmpStats(),[expectedStats('62.4 ms','0.0%'),expectedStats('82.4 ms','25.0%')]);
  await cmpClick('[data-cmp-prov=四川]');
  await cmpPressed('[data-cmp-carrier=电信]');
  await cmpPressed('[data-cmp-sec=bench]');
  assert(await ev("document.querySelector('.cmp-matrix-tbl').textContent.includes('40,000') && !document.querySelector('.cmp-matrix-tbl').textContent.includes('Netflix')"));
  await cmpPressed('[data-cmp-sec=global]');
  await cmpClick('[data-cmp-intl-group=CDN]');
  await cmpClick('[data-cmp-fold=aws]');
  assert(await ev("!document.querySelector('.cmp-matrix-tbl').innerText.includes('AWS 东京') && document.querySelector('.cmp-matrix-tbl').innerText.includes('CDN 样本')"));
  await cmpClick('[data-cmp-fold=aws]');
  await cmpPressed('[data-cmp-sec=all]');
  await cmpPressed('[data-cmp-family=ipv6]');
  await until(()=>ev(`document.querySelector('.cmp-stat-card')?.textContent.includes('无公网 IPv6') &&
   document.querySelectorAll('${cmpSeries}').length===1 && document.querySelector('${cmpSeries}').points.length>=5`));
  assert.deepEqual(cmpRequests(cmpStart,'四川','4h','ipv6'),[`${id},${id2}`]);
  assert.deepEqual(await cmpStats(),[expectedStats('27.8 ms','0.0%'),['无公网 IPv6']]);
  await ev('render()');
  assert(await ev(`state.family==='IPv4' && !!document.querySelector('[data-cmp-family=ipv6][aria-pressed=true]') &&
   document.querySelectorAll('${cmpSeries}').length===1`),'Rendering must preserve the local IPv6 choice');
  await cmpPressed('[data-cmp-family=ipv4]');
  await until(()=>ev("document.querySelectorAll('#cmp-chart-svg polyline').length===2 && document.querySelector('.cmp-matrix-tbl')?.textContent.includes('42.5 ms')"));
  // A late live response must not replace the final cached 24h chart or its matrix.
  await pauseRange('live');
  const cmpReqStart=requests.length;
  await ev(`document.querySelector('[data-cmp-range=live]').click();
   document.querySelector('[data-cmp-range="4h"]').click();
   document.querySelector('[data-cmp-range="24h"]').click()`);
  const delayed=await until(()=>pausedRequests.shift());
  await until(()=>ev(`document.querySelectorAll('${cmpSeries}').length===2`));
  await ev(`
   window.__cmpCachedChart=document.querySelector('#cmp-chart-svg');
   window.__cmpCachedMatrix=document.querySelector('.cmp-matrix-tbl');void 0`);
  await call('Fetch.continueRequest',{requestId:delayed.requestId});
  await call('Fetch.disable');
  await until(()=>ev(`performance.getEntriesByName(${JSON.stringify(delayed.request.url)}).length>0`));
  await ev("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))");
  assert(await ev(`__cmpCachedChart===document.querySelector('#cmp-chart-svg') &&
   __cmpCachedMatrix===document.querySelector('.cmp-matrix-tbl') &&
   document.querySelector('.cmp-stat-card').textContent.includes('24h') &&
   __cmpCachedChart.querySelectorAll('polyline').length===2`),'Late live results must leave the cached 24h view mounted');
  assert.deepEqual(cmpRequests(cmpReqStart,'四川','live'),[`${id},${id2}`]);
  assert(!requests.slice(cmpReqStart).some(p=>/\/api\/nodes\/\d+\/(reports|benchmarks|speedtests|latency)(?:\?|$)/.test(p)),
   'Changing range must not fetch matrix data');
  await ev("window.scrollTo({top:0,behavior:'instant'})");
  await call('Emulation.setTouchEmulationEnabled',{enabled:true});
  for(const width of [320,375,390,768]){
   await call('Emulation.setDeviceMetricsOverride',{width,height:812,deviceScaleFactor:3,mobile:true});
   await until(()=>ev(`document.querySelector('#cmp-chart-svg').viewBox.baseVal.width===${width<=680?560:860}`));
   assert(await ev(`(()=>{
    const svg=document.querySelector('#cmp-chart-svg'),ctm=svg.getScreenCTM();
    const point=svg.querySelector('polyline').points.getItem(0).matrixTransform(ctm);
    svg.dispatchEvent(new PointerEvent('pointermove',{bubbles:true,clientX:point.x,clientY:point.y}));
    const line=svg.querySelector('#cmp-crosshair'),tip=document.querySelector('#cmp-chart-tip');
    const wrap=svg.parentElement.getBoundingClientRect(),rect=tip.getBoundingClientRect();
    const aligned=Math.abs(line.getBoundingClientRect().left-point.x)<1;
    LiveCompare.clearHover();
    return Math.abs(ctm.a-ctm.d)<0.001 && !svg.querySelector('text[transform]') && aligned &&
     rect.width>0 && rect.left>=wrap.left-1 && rect.right<=wrap.right+1;
   })()`),'Chart scale, crosshair and tooltip must stay aligned at '+width+'px');
   assert(await ev(`state.compare.length===2 && document.querySelectorAll('.cmp-matrix-tbl thead th').length===3 &&
    getComputedStyle(document.querySelector('.cmp-matrix-tbl thead th')).position==='sticky' &&
    document.documentElement.scrollWidth<=${width} && !document.querySelector('#live-app [style]')`),'Two-column matrix must fit '+width+'px');
   await cmpClick('[data-cmp-prov-toggle]');
   assert(await ev(`(()=>{const r=document.querySelector('.cmp-prov-pop').getBoundingClientRect();
    return r.width>0 && r.left>=8 && r.right<=${width}-8 && document.documentElement.scrollWidth<=${width} &&
     !document.querySelector('#live-app [style]');})()`),'Compare province dropdown must fit '+width+'px');
   await cmpClick('[data-cmp-prov-toggle]');
   await openPicker('#cmp-add-toggle');
   assert(await ev(`matchMedia('(pointer: coarse)').matches && getComputedStyle(__cmpSearch).fontSize==='16px' &&
    getComputedStyle(__cmpSearch).appearance==='none'`),'Touch search must use 16px text and no native decoration at '+width+'px');
   assert(await ev(`${cmpOpen} && (()=>{const r=document.querySelector('.cmp-pop').getBoundingClientRect();
    return r.width>0 && r.left>=8 && r.right<=${width}-8 && document.documentElement.scrollWidth<=${width} &&
     document.querySelectorAll('#live-app [style]').length===0;})()`),'Compare picker must fit '+width+'px without inline styles');
   const pickSecond=`[data-cmp-pick="${id2}"]`;
   await cmpClick(pickSecond);
   assert(await ev(`${unfocusedPicker} && state.compare.length===1 && !state.compare.includes(${id2})`),'Deselect at '+width+'px');
   await cmpClick(pickSecond);
   assert(await ev(`${unfocusedPicker} && state.compare.length===2 && state.compare.includes(${id2})`),'Reselect at '+width+'px');
   await cmpClick('[data-cmp-close]');
   if(width===320){
    await ev("window.__cmpScroll=document.querySelector('.cmp-matrix-scroll');__cmpScroll.scrollLeft=72");
    assert.equal(await ev("__cmpScroll.scrollLeft"),72,'Narrow screens require horizontal matrix scrolling');
    await checkLive('compare scrolled matrix SSE',()=>api('/api/agent/heartbeat',{metrics:{cpu_percent:41.9}},st1.token),
     `__cmpScroll===document.querySelector('.cmp-matrix-scroll') && __cmpScroll.scrollLeft===72 &&
      __cmpScroll.querySelector('[data-cmp-live="cpu:${id}"]')?.textContent.includes('41.9%')`,['live']);
   }
  }
  await call('Emulation.setTouchEmulationEnabled',{enabled:false});
  await call('Emulation.clearDeviceMetricsOverride');
  await cmpClick(`.cmp-chip [data-compare="${id2}"]`);
  assert(await ev("state.compare.length===1 && document.querySelectorAll('.cmp-matrix-tbl thead th').length===2"));
  await openPicker('#cmp-add-toggle');
  await cmpClick('[data-cmp-clear]');
  assert(await ev(`${unfocusedPicker} && !state.compare.length && !!document.querySelector('#cmp-body [data-cmp-open]') && !document.querySelector('#clear-compare')`));
  await cmpClick('[data-cmp-close]');
  assert(!requests.slice(cmpStart).some(p=>/\/api\/nodes\/\d+\/routes(?:\?|$)/.test(p)),'Compare must use public route labels');

  // Komari multi-layout Monitor view (#monitor): 4 layouts, redacted OS icons, quota bar, 32-slot pulses, on-demand province pulses, zero expiry leak & zero inline styles
  const monNow=Math.floor(Date.now()/1000);
  await api('/api/agent/heartbeat',{hostname:'secret-host-1',os:'Debian 13 (6.12.113+deb13-amd64)',agent_version:'2.11.0',uptime_seconds:14*86400,ipv6_configured:true,metrics:{cpu_percent:23.4,load_1:0.48,memory_used_bytes:512*1024*1024,memory_total_bytes:1024*1024*1024,root_disk_used_bytes:8*1024**3,root_disk_total_bytes:20*1024**3,rx_bytes_per_second:65536,tx_bytes_per_second:32768}},st1.token);
  await api('/api/agent/heartbeat',{hostname:'secret-host-2',os:'Ubuntu 24.04.1 LTS (6.8.0-generic)',agent_version:'2.11.0',uptime_seconds:6*3600,ipv6_configured:false,metrics:{cpu_percent:6.2,load_1:0.11,memory_used_bytes:256*1024*1024,memory_total_bytes:1024*1024*1024,root_disk_used_bytes:3*1024**3,root_disk_total_bytes:20*1024**3,rx_bytes_per_second:8192,tx_bytes_per_second:4096}},tok2);
  await api('/api/agent/observations',{latencies:[{target_id:jsTarget.id,family:'ipv4',status:'ok',rtt_ms:62.4,sent:4,lost:1,measured_at:monNow}]},st1.token);
  // OS labels come from the directory. Creating the Jiangsu target now invalidates it before compare.
  await until(()=>ev('!loading'));
  await ev('refresh(true)');
  await until(()=>ev(publicStreamOpen+" && !loading && state.nodes.some(n=>n.os.includes('Debian 13')) && state.nodes.some(n=>n.os.includes('Ubuntu 24.04'))"));
  await ev("document.querySelector('[data-live-nav=monitor]').click()");
  await until(()=>ev("location.hash==='#monitor' && document.querySelectorAll('#km-top-summary .km-top-card').length===4 && document.querySelectorAll('[data-km-node]').length===2"));
  assert.deepEqual(await ev(`[...document.querySelectorAll('[data-km-node="${id}"] .km-pline-name')].map(el=>el.textContent)`),['FAC-TW','FAC-TW-v6']);
  assert(await ev("document.querySelector('[data-km-top=online]').textContent.includes('2/ 2') && document.querySelector('[data-km-top=asset]').textContent.includes('¥') && document.querySelector('#km-board-body').textContent.includes('0.48') && document.querySelector('#km-board-body').textContent.includes('500 GB') && document.querySelector('#km-board-body').textContent.includes('不限流量') && document.querySelector('#km-board-body').textContent.includes('14天') && document.querySelectorAll('.km-card.is-detail .km-pulses .km-pbar').length>=64 && document.querySelectorAll('#live-app [style]').length===0"));
  assert(await ev("!document.querySelector('#live-app').textContent.includes('6.12.113') && !document.querySelector('#live-app').textContent.includes('secret-host') && !document.querySelector('#live-app').textContent.includes('到期')"));
  // 累计流量 and 每月费用 open their own pages; rows lead to the machine, the back link returns to 监控.
  assert.deepEqual(await ev("[...document.querySelectorAll('#km-top-summary a.km-top-card')].map(a=>a.getAttribute('href'))"),['#monitor/traffic','#monitor/cost']);
  await ev("document.querySelector('[data-km-top=traffic]').click()");
  await until(()=>ev("location.hash==='#monitor/traffic' && document.querySelector('[data-live-nav=monitor]').getAttribute('aria-current')==='page' && document.querySelectorAll('#km-sub-root .kmd-row').length===2 && document.querySelector('#km-sub-root').textContent.includes('今日峰值')"));
  await ev("document.querySelector('.detail-back-link').click()");
  await until(()=>ev("location.hash==='#monitor' && !!document.querySelector('#km-monitor-root')"));
  await ev("document.querySelector('[data-km-top=asset]').click()");
  await until(()=>ev("location.hash==='#monitor/cost' && document.querySelectorAll('#km-sub-root .kmd-row').length===2 && document.querySelector('#km-sub-root').textContent.includes('每月费用') && !document.querySelector('#live-app').textContent.includes('到期') && document.querySelectorAll('#live-app [style]').length===0"));
  await ev(`document.querySelector('#km-sub-root .kmd-row[data-kmd-href="#node/${id}"] .kmd-num').click()`);
  await until(()=>ev(`location.hash==='#node/${id}' && document.querySelector('.live-detail-head a.muted')?.getAttribute('href')==='#monitor'`));
  await ev("location.hash='monitor'");
  await until(()=>ev("document.querySelectorAll('[data-km-node]').length===2"));
  // Switch across all 4 layouts: standard -> mini -> list -> detail
  // Layouts sit in the toolbar; which latency the cards show is in the 延迟 menu.
  const pickMonitorView=async attr=>{
   if(attr.startsWith('data-km-layout')){
    await ev(`document.querySelector('.km-layout-seg [${attr}]').click()`);
    await until(()=>ev(`document.querySelector('.km-layout-seg [${attr}]')?.getAttribute('aria-pressed')==='true'`));
    return;
   }
   await ev("document.querySelector('[data-km-menu=lat]').click()");
   await until(()=>ev(`!!document.querySelector('.km-lat-pop [${attr}]')`));
   await ev(`document.querySelector('.km-lat-pop [${attr}]').click()`);
   await until(()=>ev("!document.querySelector('.km-lat-pop')"));
  };
  await pickMonitorView('data-km-layout=standard');
  await until(()=>ev("document.querySelectorAll('.km-card.is-standard').length===2 && document.querySelectorAll('#live-app [style]').length===0"));
  await pickMonitorView('data-km-layout=mini');
  await until(()=>ev("document.querySelectorAll('.km-card.is-mini').length===2 && document.querySelector('.km-card.is-mini .km-mini-pulses')?.textContent.includes('延迟') && document.querySelector('.km-card.is-mini .km-mini-pulses')?.textContent.includes('丢包') && document.querySelectorAll('#live-app [style]').length===0"));
  await pickMonitorView('data-km-layout=list');
  await until(()=>ev("document.querySelectorAll('.km-table tbody tr.km-trow').length===2 && !!document.querySelector('.km-os-ico.is-debian') && !!document.querySelector('.km-os-ico.is-ubuntu') && document.querySelector('.km-table').textContent.includes('Debian 13') && document.querySelector('.km-table').textContent.includes('Ubuntu 24.04') && !document.querySelector('.km-table').textContent.includes('到期') && document.querySelectorAll('#live-app [style]').length===0"));
  await pickMonitorView('data-km-layout=detail');
  await until(()=>ev("document.querySelectorAll('.km-card.is-detail').length===2"));
  // Force CN pulses mode & switch to non-inline province '江苏' to verify on-demand /api/nodes/pulses fetch
  await pickMonitorView('data-km-custom-mode=cn');
  await until(()=>ev("window.LiveMonitor.state.customMode==='cn'"));
  await ev("document.querySelector('[data-km-menu=prov]').click()");
  await until(()=>ev("!!document.querySelector('[data-km-pick-prov=江苏]')"));
  await ev("document.querySelector('[data-km-pick-prov=江苏]').click()");
  await until(()=>ev("document.querySelector('#km-board-body')?.textContent.includes('江苏移动') && document.querySelector('#km-board-body')?.textContent.includes('62') && !!window.LiveMonitor.state.regionPulses.get('江苏|ipv4')"));
  await until(()=>ev(publicStreamOpen+" && !loading"));
  await ev(`window.__monitorCard=document.querySelector('[data-km-node="${id}"]')`);
  await checkLive('monitor bandwidth + latency SSE',()=>Promise.all([
   api('/api/agent/heartbeat',{metrics:{cpu_percent:22.3,rx_bytes_per_second:393216,tx_bytes_per_second:196608}},st1.token),
   api('/api/agent/observations',{latencies:[{target_id:jsTarget.id,family:'ipv4',status:'ok',rtt_ms:84.2,sent:4,lost:0,measured_at:Math.floor(Date.now()/1000)}]},st1.token)
  ]),`window.__monitorCard.isConnected && window.__monitorCard.querySelector('[data-km-slot=net]').textContent.includes('384KB/s') &&
    window.__monitorCard.querySelector('[data-km-slot=pulses] .km-pline[title*="84.2 ms"] .km-pline-ms')?.textContent.includes('84ms')`,['live','latency']);
  assert(await ev("document.querySelectorAll('#live-app [style]').length===0"));
  // Region filter pill + jump to node detail & smart '← 返回监控' link + remembered homeView on bare '/'
  await ev("document.querySelector('[data-km-region=SG]').click()");
  await until(()=>ev("document.querySelectorAll('[data-km-node]').length===1 && document.querySelector('#km-board-body').textContent.includes('SG-Landing')"));
  await ev("document.querySelector('[data-km-region=\"\"]').click()");
  await until(()=>ev("document.querySelectorAll('[data-km-node]').length===2"));
  await ev("document.querySelector('.km-ctitle').click()");
  await until(()=>ev("location.hash.startsWith('#node/') && document.querySelector('.live-detail-head a.muted')?.textContent.includes('返回监控') && document.querySelector('.live-detail-head a.muted')?.getAttribute('href')==='#monitor'"));
  await ev("document.querySelector('.live-detail-head a.muted').click()");
  await until(()=>ev("location.hash==='#monitor' && !!document.querySelector('#km-monitor-root')"));
  await navigate('/');
  await until(()=>ev("!!document.querySelector('#km-monitor-root') && state.homeView==='monitor'"));
  // Mobile 390x844 & Tablet 768x1024 responsive check on #monitor & #probe popups (must never clip left/right viewport edges)
  await call('Emulation.setDeviceMetricsOverride',{width:390,height:844,deviceScaleFactor:3,mobile:true});
  assert(await ev("(()=>{const cards=[...document.querySelectorAll('#km-top-summary .km-top-card')];return cards.length===4 && Math.abs(cards[0].getBoundingClientRect().top-cards[1].getBoundingClientRect().top)<2 && cards[2].getBoundingClientRect().top>cards[0].getBoundingClientRect().bottom && document.querySelectorAll('#live-app [style]').length===0;})()"), 'Mobile monitor summary must render 2x2 grid without inline styles');
  await ev("document.querySelector('[data-km-menu=prov]').click()");
  await until(()=>ev("!!document.querySelector('.km-prov-pop')"));
  assert(await ev("(()=>{const pop=document.querySelector('.km-prov-pop'), r=pop.getBoundingClientRect(), b1=[...pop.querySelectorAll('.ov-pg-btn')].find(x=>x.textContent.trim()==='四川').getBoundingClientRect(); return r.left>=8 && r.right<=390-8 && b1.left>=r.left && b1.right<=r.right && document.querySelectorAll('#live-app [style]').length===0;})()"), 'Mobile #monitor province dropdown must fit 100% inside viewport without left clipping');
  await ev("document.querySelector('[data-km-menu=sort]').click()");
  await until(()=>ev("!!document.querySelector('.km-sort-pop')"));
  assert(await ev("(()=>{const r=document.querySelector('.km-sort-pop').getBoundingClientRect(); return r.left>=8 && r.right<=390-8 && document.querySelectorAll('#live-app [style]').length===0;})()"), 'Mobile #monitor sort dropdown must fit inside viewport');
  await ev("document.querySelector('#km-top-summary').click()");
  await until(()=>ev("!document.querySelector('.km-sort-pop')"));
  // Tablet 768px wrapped toolbar check (above 680px breakpoint, exercises clampOpenPopups)
  await call('Emulation.setDeviceMetricsOverride',{width:768,height:1024,deviceScaleFactor:2,mobile:true});
  await ev("document.querySelector('[data-km-menu=prov]').click()");
  await until(()=>ev("!!document.querySelector('.km-prov-pop')"));
  assert(await ev("(()=>{const r=document.querySelector('.km-prov-pop').getBoundingClientRect(); return r.left>=8 && r.right<=768-8 && document.querySelectorAll('#live-app [style]').length===0;})()"), 'Tablet 768px #monitor province dropdown must never overflow viewport');
  await ev("document.querySelector('[data-km-menu=prov]').click()");
  // Mobile 375x812 #probe dropdowns (province, sort, filter, view) & Card mode right-edge non-clipping check
  await call('Emulation.setDeviceMetricsOverride',{width:375,height:812,deviceScaleFactor:3,mobile:true});
  await ev("document.querySelector('[data-live-nav=probe]').click()");
  await until(()=>ev("location.hash==='#probe' && state.homeView==='probe' && !!document.querySelector('#live-globe')"));
  await ev("document.querySelector('[data-toggle-menu=prov]').click()");
  await until(()=>ev("!!document.querySelector('.home-prov-pop')"));
  assert(await ev("(()=>{const r=document.querySelector('.home-prov-pop').getBoundingClientRect(); return r.left>=8 && r.right<=375-8 && document.querySelectorAll('.lu-directory [style]').length===0;})()"), 'Mobile #probe province dropdown must fit inside viewport');
  await ev("document.querySelector('[data-toggle-menu=sort]').click()");
  await until(()=>ev("!!document.querySelector('.sort-pop')"));
  assert(await ev("(()=>{const r=document.querySelector('.sort-pop').getBoundingClientRect(); return r.left>=8 && r.right<=375-8;})()"), 'Mobile #probe sort dropdown must fit inside viewport');
  await ev("document.querySelector('[data-toggle-menu=filter]').click()");
  await until(()=>ev("!!document.querySelector('.flt-pop')"));
  assert(await ev("(()=>{const pop=document.querySelector('.flt-pop'), r=pop.getBoundingClientRect(), c1=pop.querySelector('.hp-chip').getBoundingClientRect(); return r.left>=8 && r.right<=375-8 && c1.left>=r.left && c1.right<=r.right;})()"), 'Mobile #probe filter dropdown & first chip must fit 100% inside viewport without left clipping');
  await ev("document.querySelector('[data-toggle-menu=view]').click()");
  await until(()=>ev("!!document.querySelector('.view-pop')"));
  assert(await ev("(()=>{const r=document.querySelector('.view-pop').getBoundingClientRect(); return r.left>=8 && r.right<=375-8;})()"), 'Mobile #probe view menu must fit inside viewport');
  await ev("document.querySelector('[data-pick-view=card]').click()");
  await until(()=>ev("document.querySelectorAll('.lu-node-card.lc-card').length>=2"));
  assert(await ev("(()=>{const vw=375, docOk=document.documentElement.scrollWidth<=vw; const cards=[...document.querySelectorAll('.lu-node-card.lc-card')]; const cardsOk=cards.every(card=>{const cr=card.getBoundingClientRect(); if(cr.left<8||cr.right>vw-8)return false; const subEls=card.querySelectorAll('.lc-head-ops,.lc-tri-box,.lc-tri-legend,.lc-res-brief,.lc-hw-line,.lc-detail-link'); return [...subEls].every(el=>{const er=el.getBoundingClientRect(); return er.left>=cr.left-0.5 && er.right<=cr.right+0.5 && er.right<=vw-8;});}); return docOk && cardsOk && document.querySelectorAll('.lu-directory [style]').length===0;})()"), 'Mobile 375px #probe card mode must never overflow or clip right edge');
  await ev("document.querySelector('[data-toggle-menu=view]').click()");
  await until(()=>ev("!!document.querySelector('.view-pop')"));
  await ev("document.querySelector('[data-pick-view=table]').click()");
  await until(()=>ev("!!document.querySelector('.lu-table')"));
  await call('Emulation.clearDeviceMetricsOverride');
  await until(()=>ev(publicStreamOpen+" && !loading && document.querySelector('#gr-state .gr-big i')?.textContent==='/2'"));
  await ev("window.__sizeRef=document.querySelector('#gr-count');window.__deckRef=document.querySelector('.gr .dmap-ctl button');__deckRef.focus({preventScroll:true})");
  await api(`/api/admin/nodes/${id2}/publish`,{published:false});
  await until(()=>ev("document.querySelector('#gr-state .gr-big i')?.textContent==='/1'"));
  assert(await ev("__sizeRef.isConnected && document.activeElement===__deckRef"),'Membership changes must preserve the panel elements and focus');
  await api(node+'/publish',{published:false});
  await navigate('/');
  await until(()=>ev("document.querySelector('#live-app')?.textContent.includes('还没有公开的机器')"));
  await ev("location.hash='network'");
  await until(()=>ev("Number(document.querySelector('#net-dest')?.dataset.availCount)===0"));

  // Exercise both directions of custom task assignment with two online nodes.
  await api('/api/agent/heartbeat',{ipv6_configured:true,public_ips:{ipv4:'127.0.0.1',ipv6:'::1'}},st1.token);
  await api('/api/agent/heartbeat',{ipv6_configured:false,public_ips:{ipv4:'127.0.0.1'}},tok2);
  await api(`/api/admin/nodes/${id2}/custom-targets`,{target_ids:[v6Task.id]});
  await navigate('/admin#latency');
  await until(()=>ev(`document.querySelector('#custom-task-rows tr[data-ct-id="${v6Task.id}"] .ct-node-count')?.textContent==='2 台' && ui.nodes.length===2`));
  const inputTask=(field,value)=>ev(`{const el=$('ct-${field}');el.focus();el.value=${JSON.stringify(value)};el.dispatchEvent(new Event('input',{bubbles:true}))}`);
  const quickTask=fam=>ev(`{const el=$('ct-node-quick-${fam}');el.selectedIndex=1;el.dispatchEvent(new Event('change'))}`);
  const pickNodes=mode=>ev(`document.querySelector('[data-ct-pick="${mode}"]').click()`);
  const checkPool=async(visible,selected)=>{
   assert.deepEqual(await ev(`[...$('ct-node-chips').querySelectorAll('.ct-chip')].map(b=>Number(b.dataset.ctNodeId)).sort((a,b)=>a-b)`),visible);
   assert.deepEqual(await ev('[...ui.customTaskSelectedNodes].sort((a,b)=>a-b)'),selected);
  };
  const both=[id,id2];
  await ev("$('new-custom-task').click()");
  assert.equal(await ev("$('ct-target').value"),'');
  await checkPool(both,[]);
  await pickNodes('online');
  await checkPool(both,both);
  await quickTask('v6');
  await checkPool([id],[id]);
  await quickTask('v4');
  await checkPool(both,[id]);
  await pickNodes('online');
  await checkPool(both,both);
  await inputTask('name','V6VPS-HK-NAT');
  await inputTask('target','probe.example.com');
  await checkPool(both,both);
  await inputTask('name','成都电信V6');
  await checkPool([id],[id]);
  await inputTask('target','sc-ct-v4.ip.zstaticcdn.com:443');
  await checkPool(both,[id]);
  await pickNodes('online');
  await checkPool(both,both);
  await inputTask('name','V6VPS-HK-NAT');
  await inputTask('target','sc-ct-v6.ip.zstaticcdn.com:443');
  await checkPool([id],[id]);
  assert.deepEqual(await ev("[document.activeElement.id,$('ct-nodes-count').textContent]"),['ct-target','（已选 1 / 1 · 已自动隐藏 1 台无 IPv6 机器）']);
  await pickNodes('none');
  await checkPool([id],[]);
  await pickNodes('online');
  await checkPool([id],[id]);
  await ev("$('ct-node-chips').querySelector('.ct-chip').click()");
  await checkPool([id],[]);
  await pickNodes('all');
  await checkPool([id],[id]);
  await inputTask('target','127.0.0.1:80');
  await checkPool(both,[id]);
  await pickNodes('all');
  await inputTask('target','[::1]:443');
  await checkPool([id],[id]);
  await ev("$('ct-protocol').value='tcp'; $('custom-task-form').requestSubmit()");
  await until(()=>ev("!$('custom-task-dialog').open && $('custom-task-rows').textContent.includes('V6VPS-HK-NAT')"));
  assert.deepEqual((await api('/api/admin/targets')).targets.find(t=>t.name==='V6VPS-HK-NAT').node_ids,[id]);

  // A stale binding is excluded from edits but remains removable by node.
  await ev(`document.querySelector('#custom-task-rows tr[data-ct-id="${v6Task.id}"] .row-actions button').click()`);
  await checkPool([id],[id]);
  assert.deepEqual(await ev("[$('ct-set-overview').checked,$('ct-set-overview').indeterminate]"),[true,false]);
  await ev("document.querySelector('[data-close=custom-task-dialog]').click();document.querySelector('[data-ct-view=by-node]').click()");
  await ev(`document.querySelector('[data-ct-node="${id2}"] .ct-nrow-btn').click()`);
  const bindings=`document.querySelector('[data-ct-node="${id2}"] .ct-node-tasks')`;
  assert.deepEqual(await ev(`[...${bindings}.querySelectorAll('.ct-chip span')].map(s=>s.textContent).sort()`),['FAC-TW','FAC-TW-v6']);
  await ev(`${bindings}.querySelector('.ct-chip.on').click()`);
  await until(()=>ev(`${bindings}?.querySelectorAll('.ct-chip').length===1 && !${bindings}.textContent.includes('FAC-TW-v6')`));
  console.log('PASS custom latency IPv6 node filtering, saved bindings and legacy unbinding');

  // Embedded /fl/ forwarding route orchestration E2E: HTML hook injection, save-auto-apply, 4-state buttons (card & list), <0.15s instant delete with dual-tombstone anti-resurrection, postMessage notices & strict zero-inline CSP.
  const fluxHarnessPy=path.join(dir,'flux_e2e_harness.py');
  fs.writeFileSync(fluxHarnessPy,[
   'import json, os, sys, threading, time',
   'from urllib.parse import urlsplit',
   'sys.path.insert(0, sys.argv[1])',
   'import server, test_flux_orchestrator as tfo',
   'from flux_bridge import FluxBridgeClient',
   'MOCK_JS = r"""',
   '(function(){',
   '  window.__viewMode = "card";',
   '  window.__bannerMsg = "";',
   '  const LABELS = { ok: "运行中", down: "转发异常", unknown: "状态未知", off: "已停用" };',
   '  function computeHealth(r, statuses) {',
   '    if (!r.enabled) return "off";',
   '    const st = (statuses || []).find(s => s.route_id === r.id);',
   '    const hops = st && Array.isArray(st.hops) ? st.hops : (r.hops || []);',
   '    if (!hops.length) return "unknown";',
   '    if (hops.some(h => h.running === false)) return "down";',
   '    if (hops.some(h => h.running !== true)) return "unknown";',
   '    return "ok";',
   '  }',
   '  function esc(s) { return String(s ?? "").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;").replace(/\'/g,"&#39;"); }',
   '  window.__renderRoutes = function(routes, statuses) {',
   '    window.__lastRoutes = routes || [];',
   '    window.__lastStatuses = statuses || [];',
   '    const root = document.getElementById("root");',
   '    let html = "<div class=\'management-page routes-management\'>";',
   '    if (window.__bannerMsg) {',
   '      html += "<div class=\'banner ok\'><div class=\'banner-body\'>" + esc(window.__bannerMsg) + "</div></div>";',
   '    }',
   '    if (window.__viewMode === "list") {',
   '      html += "<div class=\'lane-list route-lanes\' role=\'list\'>";',
   '      for (const r of window.__lastRoutes) {',
   '        const h = computeHealth(r, window.__lastStatuses);',
   '        const t = "节点上的标识：" + r.slug + "\\n服务：fluxlite-relay@" + r.slug;',
   '        html += "<div role=\'listitem\' class=\'lane-row\' data-test-rid=\'" + r.id + "\'>" +',
   '          "<div class=\'lane-ident\'><span class=\'route-dot " + h + "\'></span>" +',
   '          "<div class=\'lane-title\'><strong class=\'has-detail\' title=\'" + esc(t) + "\'>" + esc(r.name) + "</strong>" +',
   '          "<span class=\'lane-sub\'>" + esc(r.protocol) + "</span></div></div>" +',
   '          "<div class=\'route-actions\'><div class=\'route-actions-main\'>" +',
   '          "<button type=\'button\' class=\'btn sm primary\' data-act-apply=\'" + r.id + "\'" + (!r.enabled ? " disabled" : "") + ">下发</button>" +',
   '          "</div></div></div>";',
   '      }',
   '      html += "</div>";',
   '    } else {',
   '      html += "<div class=\'route-grid\'>";',
   '      for (const r of window.__lastRoutes) {',
   '        const h = computeHealth(r, window.__lastStatuses);',
   '        const t = "节点上的标识：" + r.slug + "\\n服务：fluxlite-relay@" + r.slug;',
   '        html += "<div class=\'card route-card route-ticket health-" + h + "\' data-test-rid=\'" + r.id + "\'>" +',
   '          "<div class=\'ticket-body\'><div class=\'ticket-main\'>" +',
   '          "<div class=\'route-head\'><h2 class=\'route-name has-detail\' title=\'" + esc(t) + "\'>" + esc(r.name) + "</h2></div>" +',
   '          "<div class=\'route-actions\'><div class=\'route-actions-main\'>" +',
   '          "<button type=\'button\' class=\'btn sm primary\' data-act-apply=\'" + r.id + "\'" + (!r.enabled ? " disabled" : "") + ">下发</button>" +',
   '          "</div></div></div>" +',
   '          "<aside class=\'ticket-stub\'><span class=\'ticket-state " + h + "\'><span class=\'route-dot " + h + "\'></span>" + LABELS[h] + "</span></aside>" +',
   '          "</div></div>";',
   '      }',
   '      html += "</div>";',
   '    }',
   '    html += "</div>";',
   '    root.innerHTML = html;',
   '    for (const btn of root.querySelectorAll("[data-act-apply]")) {',
   '      btn.addEventListener("click", () => {',
   '        const rid = Number(btn.getAttribute("data-act-apply"));',
   '        window.__manualApplyClicks = (window.__manualApplyClicks || 0) + 1;',
   '        fetch("/fl/api/routes/" + rid + "/apply", { method: "POST" }).then(() => window.__pollNow());',
   '      });',
   '    }',
   '  };',
   '  window.__pollNow = async function() {',
   '    const [rRes, sRes] = await Promise.all([fetch("/fl/api/routes"), fetch("/fl/api/status")]);',
   '    if (rRes.status === 401 || sRes.status === 401) {',
   '      if (window.parent !== window) window.parent.postMessage({ type: "pulse:flux-need-sso" }, window.location.origin);',
   '      return;',
   '    }',
   '    if (!rRes.ok || !sRes.ok) return;',
   '    const [routes, statuses] = await Promise.all([rRes.json(), sRes.json()]);',
   '    window.__renderRoutes(routes, statuses);',
   '  };',
   '  window.addEventListener("message", (e) => {',
   '    if (e.origin === window.location.origin && e.data && e.data.type === "pulse:sso-ready") {',
   '      if (new URLSearchParams(window.location.search).get("tab") === "singbox") void window.__pollSb();',
   '      else void window.__pollNow();',
   '    }',
   '  });',
   '  window.__setView = function(mode) {',
   '    window.__viewMode = mode;',
   '    window.__renderRoutes(window.__lastRoutes || [], window.__lastStatuses || []);',
   '  };',
   '  window.__createRoute = async function(input) {',
   '    const res = await fetch("/fl/api/routes", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(input) });',
   '    const created = await res.json();',
   '    window.__bannerMsg = "链路 " + input.name + " 已创建，请执行下发";',
   '    await window.__pollNow();',
   '    return { status: res.status, autoHdr: res.headers.get("x-pulse-auto-apply"), id: created.id };',
   '  };',
   '  window.__startStaleRoutesPoll = function() {',
   '    window.__staleResolved = false;',
   '    fetch("/fl/api/routes?stale_probe=1").then(r => r.json()).then(routes => {',
   '      window.__renderRoutes(routes, window.__lastStatuses || []);',
   '      window.__staleResolved = true;',
   '    });',
   '  };',
   '  window.__deleteRoute = async function(id) {',
   '    const t0 = performance.now();',
   '    const res = await fetch("/fl/api/routes/" + id, { method: "DELETE" });',
   '    const elapsed = performance.now() - t0;',
   '    await window.__pollNow();',
   '    return { status: res.status, elapsed };',
   '  };',
   '  window.__sbCreateOpen = false;',
   '  window.__renderSingBox = function(users, nodes) {',
   '    window.__sbUsers = users || [];',
   '    window.__sbNodes = nodes || [];',
   '    const root = document.getElementById("root");',
   '    let html = "<div class=\'management-page singbox-management\'>" +',
   '      "<div class=\'page-head\'><h1>节点</h1><button type=\'button\' class=\'btn primary\' id=\'sb-open-create\'>创建节点</button></div>" +',
   '      "<section class=\'sb-section\'><header class=\'sb-section-head\'><h2>面板创建<b>" + window.__sbUsers.length + "</b></h2>" +',
   '      "<button type=\'button\' class=\'icon-btn\' aria-label=\'刷新\'>↻</button></header>" +',
   '      "<div class=\'sb-grid\'>";',
   '    for (const u of window.__sbUsers) {',
   '      html += "<article class=\'sb-card\' data-test-sb=\'" + u.id + "\'><header class=\'sb-card-head\'>" +',
   '        "<div class=\'sb-card-title\'><h3>" + esc(u.name) + "</h3>" +',
   '        "<span class=\'sb-where\'>" + esc(u.node_name || "Node") + " · <code>:" + u.port + "</code> · VLESS</span></div></header></article>";',
   '    }',
   '    html += "</div></section>";',
   '    if (window.__sbCreateOpen) {',
   '      const activeId = window.__sbPickNode || (window.__sbNodes[0] && window.__sbNodes[0].id) || 10;',
   '      html += "<div class=\'modal-backdrop\'><div class=\'modal\' role=\'dialog\'><h2>创建节点</h2>" +',
   '        "<form class=\'dialog-form\' id=\'sb-create-form\'>" +',
   '        "<label>节点名称<input id=\'sb-in-name\' value=\'HK-v6-A\'></label>" +',
   '        "<div class=\'field\'><span class=\'field-label\'>部署到哪台机器</span><div class=\'choice-grid machines\'>";',
   '      for (const n of window.__sbNodes) {',
   '        html += "<button type=\'button\' data-nid=\'" + n.id + "\' class=\'" + (n.id === activeId ? "active" : "") + "\'><span class=\'choice-name\'>" + esc(n.name) + "</span></button>";',
   '      }',
   '      html += "</div></div><div class=\'modal-actions\'><button class=\'btn primary\' type=\'submit\'>创建并部署</button></div></form></div></div>";',
   '    }',
   '    html += "</div>";',
   '    root.innerHTML = html;',
   '    root.querySelector("#sb-open-create")?.addEventListener("click", () => { window.__sbCreateOpen = true; window.__renderSingBox(window.__sbUsers, window.__sbNodes); });',
   '    root.querySelector("button[aria-label=\'刷新\']")?.addEventListener("click", () => { void window.__pollSb(); });',
   '    for (const b of root.querySelectorAll(".choice-grid.machines button")) {',
   '      b.addEventListener("click", () => { window.__sbPickNode = Number(b.getAttribute("data-nid")); window.__renderSingBox(window.__sbUsers, window.__sbNodes); });',
   '    }',
   '    root.querySelector("#sb-create-form")?.addEventListener("submit", async (ev) => {',
   '      ev.preventDefault();',
   '      const nm = root.querySelector("#sb-in-name").value;',
   '      const nid = window.__sbPickNode || (window.__sbNodes[0] && window.__sbNodes[0].id) || 10;',
   '      await fetch("/fl/api/singbox/users", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ node_id: nid, name: nm, protocol: "vless-reality", port: 0, quota_bytes: 107374182400 }) });',
   '      window.__sbCreateOpen = false;',
   '      await window.__pollSb();',
   '    });',
   '  };',
   '  window.__pollSb = async function() {',
   '    const [uRes, nRes] = await Promise.all([fetch("/fl/api/singbox/users"), fetch("/fl/api/nodes")]);',
   '    if (uRes.status === 401 || nRes.status === 401) {',
   '      if (window.parent !== window) window.parent.postMessage({ type: "pulse:flux-need-sso" }, window.location.origin);',
   '      return;',
   '    }',
   '    if (!uRes.ok || !nRes.ok) return;',
   '    const [users, nodes] = await Promise.all([uRes.json(), nRes.json()]);',
   '    window.__renderSingBox(users, nodes);',
   '  };',
   '  const isSbTab = () => new URLSearchParams(window.location.search).get("tab") === "singbox";',
   '  if (isSbTab()) {',
   '    void window.__pollSb();',
   '  } else {',
   '    window.setInterval(() => { void window.__pollNow(); }, 10000);',
   '    void window.__pollNow();',
   '  }',
   '})();',
   '""".strip().encode("utf-8")',
   'class E2EForwarderHandler(tfo.StatefulMockForwarderHandler):',
   '    def _reply(self, code, payload, *, content_type="application/json"):',
   '        raw = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")',
   '        self.send_response(code)',
   '        self.send_header("Content-Type", content_type)',
   '        self.send_header("Content-Length", str(len(raw)))',
   '        self.send_header("Content-Security-Policy", "default-src \'self\'; script-src \'self\'; style-src \'self\' \'unsafe-inline\'; img-src \'self\' data:; connect-src \'self\'; frame-ancestors \'self\'")',
   '        self.end_headers()',
   '        if self.command != "HEAD": self.wfile.write(raw)',
   '    def handle_all(self):',
   '        u = urlsplit(self.path)',
   '        if u.path == "/assets/mock-routes.js":',
   '            return self._reply(200, MOCK_JS, content_type="text/javascript; charset=utf-8")',
   '        if u.path == "/api/routes" and "stale_probe=1" in u.query:',
   '            with self.server.lock:',
   '                snap = [json.loads(json.dumps(self.server.routes[rid])) for rid in self.server.route_order if rid in self.server.routes]',
   '            self.server.stale_captured.set()',
   '            self.server.stale_release.wait(timeout=5.0)',
   '            return self._reply(200, snap)',
   '        if u.path == "/api/control" and self.command == "POST":',
   '            ln = int(self.headers.get("Content-Length") or "0")',
   '            cfg = json.loads(self.rfile.read(ln).decode("utf-8") or "{}")',
   '            if "wait_stale_captured" in cfg: self.server.stale_captured.wait(timeout=4.0)',
   '            if "release_stale" in cfg: self.server.stale_release.set()',
   '            if "next_apply_error" in cfg:',
   '                self.server.apply_errors[int(cfg["route_id"])] = str(cfg["next_apply_error"])',
   '            return self._reply(200, {"apply_calls": len(self.server.apply_calls), "captured": self.server.stale_captured.is_set()})',
   '        if u.path == "/api/nodes" and self.command == "GET":',
   '            return self._reply(200, [{"id": 10, "name": "HK-Edge", "host": "198.51.100.10", "ipv6_address": "2001:db8:10::99", "ipv6_entry": "", "status": "online"}])',
   '        if u.path == "/api/singbox/users":',
   '            if self.command == "GET":',
   '                return self._reply(200, list(self.server.sb_users.values()))',
   '            if self.command == "POST":',
   '                ln = int(self.headers.get("Content-Length") or "0")',
   '                body = json.loads(self.rfile.read(ln).decode("utf-8") or "{}")',
   '                self.server.sb_seq += 1',
   '                uid = self.server.sb_seq',
   '                rec = {"id": uid, "node_id": int(body.get("node_id") or 10), "node_name": "HK-Edge", "name": body["name"], "protocol": body.get("protocol", "vless-reality"), "port": 31000 + uid, "enabled": True, "source": "managed", "status": "running", "base_quota_bytes": int(body.get("quota_bytes") or 0), "top_up_bytes": 0, "used_in": 0, "used_out": 0, "period_days": 30, "expires_at": "2027-01-15T00:00:00Z"}',
   '                self.server.sb_users[uid] = rec',
   '                return self._reply(201, rec)',
   '        if u.path.startswith("/api/singbox/users/"):',
   '            parts = u.path[len("/api/singbox/users/"):].split("/")',
   '            uid = int(parts[0])',
   '            act = parts[1] if len(parts) > 1 else ""',
   '            rec = self.server.sb_users.get(uid)',
   '            if not rec: return self._reply(404, {"error": "not found"})',
   '            ln = int(self.headers.get("Content-Length") or "0")',
   '            raw = self.rfile.read(ln) if ln > 0 else b"{}"',
   '            if self.command == "DELETE" and not act:',
   '                del self.server.sb_users[uid]',
   '                return self._reply(200, {"ok": True})',
   '            if self.command == "POST" and act == "expiry":',
   '                rec["expires_at"] = json.loads(raw.decode("utf-8"))["expires_at"]',
   '                return self._reply(200, {"ok": True})',
   '            if self.command == "POST" and act == "top-up":',
   '                rec["top_up_bytes"] += int(json.loads(raw.decode("utf-8"))["bytes"])',
   '                return self._reply(200, {"ok": True})',
   '        if not u.path.startswith("/api/") and not u.path.startswith("/sub/"):',
   '            html = b"<!doctype html><html><head><meta charset=\\"utf-8\\"><title>FluxLite</title></head><body><div id=\\"root\\"></div><script src=\\"/fl/assets/mock-routes.js\\"></script></body></html>"',
   '            return self._reply(200, html, content_type="text/html; charset=utf-8")',
   '        return super().handle_all()',
   '    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = handle_all',
   'fwd = tfo.StatefulMockForwarder()',
   'fwd.RequestHandlerClass = E2EForwarderHandler',
   'fwd.nodes[10]["ipv6_address"] = "2001:db8:10::99"',
   'fwd.sb_seq = 1',
   'fwd.sb_users = {1: {"id": 1, "node_id": 10, "node_name": "HK-Edge", "name": "Seed-v4", "protocol": "vless-reality", "port": 31001, "enabled": True, "source": "managed", "status": "running", "base_quota_bytes": 107374182400, "top_up_bytes": 0, "used_in": 0, "used_out": 0, "period_days": 30, "expires_at": "2027-01-10T00:00:00Z"}}',
   'fwd.stale_captured = threading.Event()',
   'fwd.stale_release = threading.Event()',
   'fwd.apply_delay_sec = 0.70',
   'fwd.delete_delay_sec = 0.45',
   'r1 = fwd.seed_route("香港直连", [10], entry_port=21000, running=True)',
   'fwd.delete_leftovers[r1["id"]] = [{"node_id": 10, "node_name": "HK-Edge", "reason": "dial tcp timeout"}]',
   'threading.Thread(target=fwd.serve_forever, daemon=True).start()',
   'bridge = FluxBridgeClient(base_url=f"http://127.0.0.1:{fwd.server_port}", secret=tfo.TEST_BRIDGE_SECRET, public_url="http://127.0.0.1/fl")',
   'with server.PulseServer(("127.0.0.1", 0), sys.argv[2], None, "http://127.0.0.1", auto_seed_cn=False, admin_username="admin", admin_password=os.environ["PULSE_TEST_KEY"], flux_bridge=bridge) as app:',
   '    app.public_url = f"http://127.0.0.1:{app.server_port}"',
   '    print(json.dumps({"pulse": app.public_url, "fwd": f"http://127.0.0.1:{fwd.server_port}"}), flush=True)',
   '    app.serve_forever()',
  ].join('\n'),'utf8');
  fluxTestSrv=spawn(python,[fluxHarnessPy,__dirname,path.join(dir,'flux-e2e.sqlite3')],{env:{...process.env,PULSE_TEST_KEY:key},stdio:['ignore','pipe','inherit']});
  const fluxUrls=JSON.parse(await Promise.race([once(fluxTestSrv.stdout,'data').then(x=>x[0].toString().trim()),once(fluxTestSrv,'exit').then(()=>{throw Error('Flux E2E backend exited')}),wait(7500).then(()=>{throw Error('Flux E2E backend timeout')})]));
  await call('Page.navigate',{url:fluxUrls.pulse+'/admin'});
  await until(()=>ev("document.querySelector('#login-view')?.hidden===false && !!document.querySelector('#login-password')"));
  await ev(`document.querySelector('#login-username').value='admin';document.querySelector('#login-password').value=${JSON.stringify(key)};document.querySelector('#login-form').requestSubmit()`);
  await until(()=>ev("document.querySelector('#app-shell')?.hidden===false && ui.fluxEnabled===true && ui.fluxOnline===true"));
  await ev("document.querySelector('[data-view=\"fl-routes\"]').click()");
  await until(()=>ev("(()=>{const doc=document.querySelector('#flux-frame')?.contentDocument;return !!doc?.querySelector('.routes-management .route-card[data-test-rid=\"1\"] button[data-pulse-apply-state=\"synced\"]');})()"));
  // 1. Verify <link> + <script> head injection, 4-state synced demotion ("重下发") across card & list views, and zero inline styles
  assert(await ev(`(()=>{
   const frame=document.querySelector('#flux-frame'),doc=frame.contentDocument,win=frame.contentWindow;
   const hasCss=!!doc.head.querySelector('link[rel="stylesheet"][href^="/fl/pulse-embed-hook.css?v="]');
   const hasJs=!!doc.head.querySelector('script[src^="/fl/pulse-embed-hook.js?v="]');
   const btnCard=doc.querySelector('.route-card[data-test-rid="1"] button[data-act-apply="1"]');
   const cardAfter=win.getComputedStyle(btnCard,'::after').content;
   win.__setView('list');
   return hasCss && hasJs && doc.title==='心率跳动 · 控制台' && win.__pulseFluxEmbedHookInstalled===true &&
    btnCard.dataset.pulseApplyState==='synced' && btnCard.dataset.pulseLabel==='重下发' && cardAfter.includes('重下发') &&
    doc.querySelectorAll('[style]').length===0 && document.querySelectorAll('[style]').length===0;
  })()`),'Embedded /fl/ must inject hook assets and render quiet secondary 重下发 state without inline styles');
  await until(()=>ev("(()=>{const doc=document.querySelector('#flux-frame').contentDocument;const b=doc.querySelector('.lane-row[data-test-rid=\"1\"] button[data-act-apply=\"1\"]');return b?.dataset.pulseApplyState==='synced' && b?.dataset.pulseLabel==='重下发';})()"));
  await ev("document.querySelector('#flux-frame').contentWindow.__setView('card')");
  await until(()=>ev("!!document.querySelector('#flux-frame').contentDocument.querySelector('.route-card[data-test-rid=\"1\"]')"));

  // 2. Save-auto-apply: immediate syncing spinner & banner override -> <2.5s automatic refresh to green running + 重下发
  const createdRes=await ev(`document.querySelector('#flux-frame').contentWindow.__createRoute({
   name:'东京专线',target:'198.51.100.20:443',protocol:'tcp',node_ids:[10],entry_port:22100,enabled:true,listen_ipv6:false
  })`);
  assert.equal(createdRes.status,201);
  assert.equal(createdRes.autoHdr,'queued');
  await until(()=>ev(`(()=>{
   const doc=document.querySelector('#flux-frame').contentDocument;
   const card=doc.querySelector('.route-card[data-test-rid="${createdRes.id}"]');
   const btn=card?.querySelector('button[data-act-apply="${createdRes.id}"]');
   const bannerBody=doc.querySelector('.routes-management > .banner > .banner-body');
   if(btn)btn.click();
   return card?.dataset.pulseSync==='applying' && btn?.dataset.pulseApplyState==='syncing' &&
    btn?.dataset.pulseLabel==='同步中…' && (bannerBody?.dataset.pulseBodyText||'').includes('正在自动同步下发转发规则');
  })()`));
  const autoStart=Date.now();
  await until(()=>ev(`(()=>{
   const doc=document.querySelector('#flux-frame').contentDocument;
   const card=doc.querySelector('.route-card[data-test-rid="${createdRes.id}"]');
   const btn=card?.querySelector('button[data-act-apply="${createdRes.id}"]');
   const dot=card?.querySelector('.route-dot.ok');
   const bannerBody=doc.querySelector('.routes-management > .banner > .banner-body');
   return !!dot && !card?.dataset.pulseSync && btn?.dataset.pulseApplyState==='synced' &&
    btn?.dataset.pulseLabel==='重下发' && (bannerBody?.dataset.pulseBodyText||'').includes('已自动下发并生效') &&
    (document.querySelector('#flux-frame').contentWindow.__manualApplyClicks||0)===0;
  })()`));
  assert(Date.now()-autoStart<4000,'Auto-apply completion must refresh React state immediately without waiting 10s');

  // 3. <0.15s instant delete + offline leftovers postMessage to parent #notice + client tombstone anti-resurrection after server tombstone clears
  await ev("document.querySelector('#flux-frame').contentWindow.__startStaleRoutesPoll()");
  const capRes=await (await fetch(fluxUrls.fwd+'/api/control',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({wait_stale_captured:true})})).json();
  assert.equal(capRes.captured,true);
  const delRes=await ev("document.querySelector('#flux-frame').contentWindow.__deleteRoute(1)");
  assert.equal(delRes.status,200);
  assert(delRes.elapsed<180,`Expected instant DELETE <180ms, got ${delRes.elapsed}ms`);
  assert(await ev("!document.querySelector('#flux-frame').contentDocument.querySelector('[data-test-rid=\"1\"]')"),'Deleted route card must vanish immediately via server tombstone');
  await until(()=>ev("!document.querySelector('#notice').hidden && document.querySelector('#notice').textContent.includes('HK-Edge')"));
  // Upstream DELETE has now finished (server tombstone cleared); release the pre-DELETE stale GET to prove client-side 120s tombstone blocks resurrection
  await fetch(fluxUrls.fwd+'/api/control',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({release_stale:true})});
  await until(()=>ev("document.querySelector('#flux-frame').contentWindow.__staleResolved===true"));
  assert(await ev(`(()=>{
   const doc=document.querySelector('#flux-frame').contentDocument;
   return !doc.querySelector('[data-test-rid="1"]') && !!doc.querySelector('[data-test-rid="${createdRes.id}"]');
  })()`),'Client-side tombstone must prevent late in-flight GET from resurrecting deleted card');

  // 4. Auto-apply hop error surfaces "重新同步" attention CTA & parent #notice alert
  await fetch(fluxUrls.fwd+'/api/control',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({route_id:3,next_apply_error:'realm port bind failed'})});
  const errRoute=await ev(`document.querySelector('#flux-frame').contentWindow.__createRoute({
   name:'异常告警链路',target:'198.51.100.30:443',protocol:'tcp',node_ids:[20],entry_port:23100,enabled:true,listen_ipv6:false
  })`);
  await until(()=>ev(`(()=>{
   const doc=document.querySelector('#flux-frame').contentDocument;
   const btn=doc.querySelector('.route-card[data-test-rid="${errRoute.id}"] button[data-act-apply="${errRoute.id}"]');
   return btn?.dataset.pulseApplyState==='attention' && btn?.dataset.pulseHasError==='1' &&
    btn?.dataset.pulseLabel==='重新同步' && document.querySelector('#notice').textContent.includes('realm port bind failed') &&
    doc.querySelectorAll('[style]').length===0 && document.querySelectorAll('[style]').length===0;
  })()`));

  // 5. Stripped ?embed=1 inside iframe self-heals from parent hash, sing-box IPv6 creation & batch portal work without inline styles, and top-level /fl/ bounces back
  await ev("document.querySelector('[data-view=\"fl-singbox\"]').click();document.querySelector('#flux-frame').src='/fl/'");
  await until(()=>ev(`(()=>{
   const win=document.querySelector('#flux-frame')?.contentWindow;
   const doc=document.querySelector('#flux-frame')?.contentDocument;
   if(!win||!win.__pulseFluxEmbedHookInstalled||!doc)return false;
   const sp=new URLSearchParams(win.location.search);
   return sp.get('embed')==='1' && sp.get('tab')==='singbox' && !!sp.get('brand') && !!doc.querySelector('.singbox-management .sb-card[data-pulse-sb-id="1"]');
  })()`));
  // Open create dialog, pick IPv6 + NAT external port 46088, submit, and verify IPv6 badge
  await ev("document.querySelector('#flux-frame').contentDocument.querySelector('#sb-open-create').click()");
  await until(()=>ev("!!document.querySelector('#flux-frame').contentDocument.querySelector('.pulse-sb-family-box .pulse-sb-fam-btn[data-fam=\"ipv6\"]')"));
  await ev(`(()=>{
   const doc=document.querySelector('#flux-frame').contentDocument;
   doc.querySelector('.pulse-sb-fam-btn[data-fam="ipv6"]').click();
   const portIn=doc.querySelector('.pulse-sb-pubport-in');
   portIn.value='46088';
   portIn.dispatchEvent(new Event('input',{bubbles:true}));
   doc.querySelector('#sb-create-form').requestSubmit();
  })()`);
  await until(()=>ev(`(()=>{
   const doc=document.querySelector('#flux-frame').contentDocument;
   const h3=doc.querySelector('.sb-card[data-pulse-sb-id="2"] h3');
   return h3?.dataset.pulseSbBadge==='IPv6 · 外:46088' && doc.querySelectorAll('[style]').length===0;
  })()`));
  // Toggle batch selection mode (now styled as primary CTA matching Create Node), select all 2 nodes, batch extend +30d, then batch delete all
  assert(await ev("document.querySelector('#flux-frame').contentDocument.querySelector('.pulse-sb-mode-toggle.btn.primary svg')!==null && document.querySelector('#flux-frame').contentDocument.querySelector('.pulse-sb-mode-toggle .pulse-sb-mode-lbl')?.textContent==='批量选择'"));
  await ev("document.querySelector('#flux-frame').contentDocument.querySelector('.pulse-sb-mode-toggle').click()");
  await until(()=>ev("!!document.querySelector('#flux-frame').contentDocument.querySelector('#pulse-sb-portal .pulse-sb-batch-bar')"));
  await ev("document.querySelector('#flux-frame').contentDocument.querySelector('#pulse-sb-portal .pulse-sb-bar-left button').click()");
  await until(()=>ev("document.querySelector('#flux-frame').contentDocument.querySelector('.pulse-sb-bar-count')?.textContent.includes('已选 2 个节点')"));
  await ev("Array.from(document.querySelector('#flux-frame').contentDocument.querySelectorAll('#pulse-sb-portal .pulse-sb-bar-actions button')).find(b=>b.textContent==='批量延期').click()");
  await until(()=>ev("!!document.querySelector('#flux-frame').contentDocument.querySelector('#pulse-sb-portal .pulse-sb-modal')"));
  await ev("document.querySelector('#flux-frame').contentDocument.querySelector('#pulse-sb-portal .pulse-sb-modal-actions .primary').click()");
  await until(()=>ev("!document.querySelector('#flux-frame').contentDocument.querySelector('#pulse-sb-portal .pulse-sb-modal') && document.querySelector('#notice').textContent.includes('批量顺延 30 天完成：成功 2 个')"));
  await ev("Array.from(document.querySelector('#flux-frame').contentDocument.querySelectorAll('#pulse-sb-portal .pulse-sb-bar-actions button')).find(b=>b.textContent==='一键删除').click()");
  await until(()=>ev("!!document.querySelector('#flux-frame').contentDocument.querySelector('#pulse-sb-portal .pulse-sb-modal')"));
  assert(await ev("document.querySelector('#flux-frame').contentDocument.querySelectorAll('[style]').length===0"), 'Zero inline styles in singbox batch modal');
  await ev("document.querySelector('#flux-frame').contentDocument.querySelector('#pulse-sb-portal .pulse-sb-modal-actions .pulse-sb-danger-btn').click()");
  await until(()=>ev("document.querySelector('#flux-frame').contentDocument.querySelectorAll('.sb-card').length===0 && document.querySelector('#notice').textContent.includes('批量删除节点完成：成功 2 个')"));
  await call('Page.navigate',{url:fluxUrls.pulse+'/fl/?tab=singbox'});
  await until(()=>ev("location.pathname==='/admin' && location.hash==='#fl-singbox' && document.querySelector('#app-shell')?.hidden===false && ui.view==='fl-singbox'"));
  console.log('PASS embedded /fl/ instant delete, dual-tombstone anti-resurrection, save-auto-apply, 4-state UX & top-level /fl/ guard');
  assert.equal(errors.length,0,errors.join('\n'));
  console.log('PASS Agent → admin publish → public home → history → route picker → unpublish');
 }finally{ws?.close();for(const p of [edge,server,fluxTestSrv])if(p?.exitCode===null){p.kill();await Promise.race([once(p,'exit'),wait(1500)]);}try{if(fs.realpathSync(dir)===dir)fs.rmSync(dir,{recursive:true,force:true});}catch{}}
}
main().catch(e=>{console.error(e);process.exitCode=1});
