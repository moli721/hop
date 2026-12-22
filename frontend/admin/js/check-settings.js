async function showReport(n){
  reportNode=n.id;$('report-form').reset();$('report-title').textContent=n.name+' · 观测报告';reportStatus('');
  if(!ui.targets.length){try{await loadLatencyTargets();}catch{}}
  const cnList=ui.targets.filter(t=>t.category==='cn');
  $('trace-target').replaceChildren(option('',cnList.length?'请选择国内三网端点':'请先到「观测端点」新增国内端点'),...cnList.map(t=>option(String(t.id),`${t.name} (${t.region}·${t.carrier})`)));
  $('report-kind').dispatchEvent(new Event('change'));
  open('report-dialog');
}
$('report-kind').addEventListener('change',()=>{
  const k=$('report-kind').value;
  $('bgp-input').hidden=k!=='bgp';
  $('trace-input').hidden=k!=='trace';
});
$('report-dialog').addEventListener('close',()=>{reportNode=null;$('report-form').reset();});
$('report-form').addEventListener('submit',e=>{e.preventDefault();const id=reportNode,kind=$('report-kind').value;if(!integer(id)||!['bgp','trace'].includes(kind))return;
  return busy($('report-submit'),async()=>{
    try{
      let body;
      if(kind==='bgp'){const address=$('report-address').value.trim();if(!address)throw Error('填写此节点的公网 IP。');body={address};}
      else{const tid=Number($('trace-target').value),file=$('trace-file').files[0];if(!integer(tid))throw Error('请选择国内观测端点。');if(!file||file.size>131072)throw Error('请选择不超过 128 KiB 的 MTR / 逐跳 JSON 文件。');const parsed=JSON.parse(await file.text());body={...(Array.isArray(parsed)?{hops:parsed}:parsed),target_id:tid,protocol:$('trace-protocol').value,family:$('trace-family').value,route_label:$('trace-label').value.trim()};}
      reportStatus('正在读取或导入…');await api(`/api/admin/nodes/${id}/${kind}`,{body});if(reportNode===id&&$('report-dialog').open)reportStatus('已保存；发布节点详情可直接查看。');
    }catch(err){if(!err.silent&&reportNode===id&&$('report-dialog').open)reportStatus(err.message);}
  });
});

const IPQ_KEYS=['abuseipdb','ip2location','ipapi_is'];
const IPQ_QUOTAS={abuseipdb:'免费 1,000 次/天',ip2location:'免费 30,000 次/月',ipapi_is:'免费 1,000 次/天'};
function renderIpqKeyStatus(){
  for(const k of IPQ_KEYS){
    const info=ui.ipqKeyInfo?.[k]||{};
    const marked=ui.ipqClearKeys.has(k);
    const st=$('ipq-st-'+k);
    if(st)st.textContent=marked?'（保存后清除）':info.configured?`（已配置 ${info.preview}）`:`（未配置 · ${IPQ_QUOTAS[k]}）`;
    const btn=document.querySelector(`[data-clear-ipq-key="${k}"]`);
    if(btn)btn.textContent=marked?'撤销':'清除';
  }
}
function applyIpqConfigData(cfg){
  const sel=$('ipq-cfg-interval');
  if(sel&&typeof cfg.interval==='number')sel.value=String(cfg.interval);
  ui.ipqKeyInfo=cfg.keys||{};
  ui.ipqClearKeys.clear();
  for(const k of IPQ_KEYS){
    const inp=$('ipq-key-'+k);
    if(inp)inp.value='';
  }
  renderIpqKeyStatus();
}
async function saveIpqConfig(triggerAll, btn){
  await busy(btn,async()=>{
    const interval=Number($('ipq-cfg-interval')?.value??604800);
    const keys={};
    for(const k of IPQ_KEYS){
      const v=($('ipq-key-'+k)?.value||'').trim();
      if(v)keys[k]=v;
    }
    const clearKeys=[...ui.ipqClearKeys].filter(k=>!keys[k]);
    const res=await api('/api/admin/ipquality/config',{body:{interval,enabled:true,keys,clear_keys:clearKeys,trigger_all:triggerAll}});
    if(res.config)applyIpqConfigData(res.config);
    tell(triggerAll?`IP 质量配置已保存，并向 ${res.triggered||0} 台节点下发立即检测。`:'IP 质量检测配置已保存。');
  });
}
$('ipq-cfg-save')?.addEventListener('click',()=>saveIpqConfig(false,$('ipq-cfg-save')));
$('ipq-cfg-save-run')?.addEventListener('click',()=>saveIpqConfig(true,$('ipq-cfg-save-run')));
// 清除 only marks the key; it is removed on the next save and can be taken back until then.
document.querySelectorAll('[data-clear-ipq-key]').forEach(btn=>btn.addEventListener('click',()=>{
  const k=btn.dataset.clearIpqKey;
  if(!IPQ_KEYS.includes(k))return;
  if(ui.ipqClearKeys.has(k))ui.ipqClearKeys.delete(k);
  else{ui.ipqClearKeys.add(k);const inp=$('ipq-key-'+k);if(inp)inp.value='';}
  renderIpqKeyStatus();
}));
for(const k of IPQ_KEYS)$('ipq-key-'+k)?.addEventListener('input',e=>{
  if(e.target.value.trim()&&ui.ipqClearKeys.delete(k))renderIpqKeyStatus();
});

const speedCfgState={provinces:[],carriers:['电信','联通','移动'],selected:new Set(),max:18,interval:604800,enabled:true};
function applySpeedConfigData(res){
  speedCfgState.provinces=Array.isArray(res.provinces)?res.provinces:[];
  speedCfgState.carriers=Array.isArray(res.carriers)&&res.carriers.length?res.carriers:['电信','联通','移动'];
  speedCfgState.max=Number(res.max_targets)||18;
  speedCfgState.selected=new Set(Array.isArray(res.config?.targets)?res.config.targets:[]);
  speedCfgState.interval=typeof res.config?.interval==='number'?res.config.interval:604800;
  speedCfgState.enabled=res.config?.enabled!==false;
  const sel=$('speed-cfg-interval');
  if(sel)sel.value=String(speedCfgState.interval);
  renderSpeedCfgGrid();
}
function renderSpeedCfgGrid(){
  const grid=$('speed-cfg-grid'), cnt=$('speed-cfg-count');
  if(!grid||!cnt)return;
  const n=speedCfgState.selected.size, max=speedCfgState.max;
  cnt.textContent=n===0
    ?`当前未勾选测速点（默认不选，最多可选 ${max} 个；勾选保存后按周期串行测速）`
    :`已选 ${n} / ${max} 个测速点（定时自动串行测速）`;
  grid.replaceChildren();
  const frag=document.createDocumentFragment();
  for(const prov of speedCfgState.provinces){
    const box=make('div',undefined,'speed-prov-box');
    const keys=speedCfgState.carriers.map(car=>prov+car);
    const allOn=keys.every(k=>speedCfgState.selected.has(k));
    const name=make('strong',prov,'route-prov-toggle'+(allOn?' is-all':''));
    name.tabIndex=0;
    name.role='button';
    name.title=allOn?`点击取消${prov}三网`:`点击全选${prov}三网`;
    const toggleProv=()=>{
      if(keys.every(k=>speedCfgState.selected.has(k))){keys.forEach(k=>speedCfgState.selected.delete(k));renderSpeedCfgGrid();return;}
      const missing=keys.filter(k=>!speedCfgState.selected.has(k));
      if(speedCfgState.selected.size+missing.length>max){tell(`最多选 ${max} 个测速点，还能再选 ${max-speedCfgState.selected.size} 个。先取消一些再选${prov}。`,true);return;}
      missing.forEach(k=>speedCfgState.selected.add(k));
      renderSpeedCfgGrid();
    };
    name.addEventListener('click',toggleProv);
    name.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();toggleProv();}});
    const btns=make('div',undefined,'speed-prov-btns');
    for(const car of speedCfgState.carriers){
      const key=prov+car, on=speedCfgState.selected.has(key);
      const b=make('button',car,'speed-chip'+(on?' on':''));
      b.type='button';
      b.setAttribute('aria-pressed',String(on));
      b.disabled=!on&&n>=max;
      b.addEventListener('click',()=>{
        if(speedCfgState.selected.has(key))speedCfgState.selected.delete(key);
        else if(speedCfgState.selected.size<max)speedCfgState.selected.add(key);
        renderSpeedCfgGrid();
      });
      btns.append(b);
    }
    box.append(name,btns);
    frag.append(box);
  }
  grid.append(frag);
}
document.querySelectorAll('[data-speed-preset]').forEach(btn=>btn.addEventListener('click',()=>{
  speedCfgState.selected=new Set();
  renderSpeedCfgGrid();
}));
async function saveSpeedConfig(triggerAll, btn){
  if(triggerAll&&!speedCfgState.selected.size){tell('请先勾选至少 1 个要立即测速的省份运营商。',true);return;}
  await busy(btn,async()=>{
    const interval=Number($('speed-cfg-interval')?.value??604800);
    const res=await api('/api/admin/speed/config',{body:{targets:[...speedCfgState.selected],interval,enabled:true,trigger_all:triggerAll}});
    if(res.config)speedCfgState.selected=new Set(res.config.targets);
    renderSpeedCfgGrid();
    if(!speedCfgState.selected.size){
      tell('单线程测速配置已清空（当前不自动执行定时测速）。');
    }else{
      tell(triggerAll?`已保存 ${speedCfgState.selected.size} 个测速点，并向 ${res.triggered||0} 台节点下发立即测速。`:`单线程测速配置已保存（共 ${speedCfgState.selected.size} 个测速点）。`);
    }
  });
}
$('speed-cfg-save')?.addEventListener('click',()=>saveSpeedConfig(false,$('speed-cfg-save')));
$('speed-cfg-save-run')?.addEventListener('click',()=>saveSpeedConfig(true,$('speed-cfg-save-run')));

const CN_PROVINCE_ORDER = ['北京','天津','河北','山西','内蒙古','辽宁','吉林','黑龙江','上海','江苏','浙江','安徽','福建','江西','山东','河南','湖北','湖南','广东','广西','海南','重庆','四川','贵州','云南','西藏','陕西','甘肃','青海','宁夏','新疆'];
const ROUTE_CARRIER_ORDER = ['电信','联通','移动'];
function allRouteTargetKeys(provs = CN_PROVINCE_ORDER, cars = ROUTE_CARRIER_ORDER) {
  const out = [];
  for (const p of provs) for (const c of cars) out.push(`${p}:${c}`);
  return out;
}
const routeCfgState = {
  provinces: CN_PROVINCE_ORDER,
  carriers: ROUTE_CARRIER_ORDER,
  selectedTargets: new Set(allRouteTargetKeys()),
  selectedNodes: new Set(),
  loaded: false
};
function updateRouteSummaryText() {
  const sum = $('route-cfg-summary');
  if (!sum) return;
  const en = $('route-cfg-enabled') ? !!$('route-cfg-enabled').checked : true;
  const ob = $('route-cfg-outbound') ? !!$('route-cfg-outbound').checked : true;
  const delayVal = Number($('route-cfg-delay')?.value ?? 600);
  const ivVal = Number($('route-cfg-interval')?.value ?? 86400);
  const pVal = $('route-cfg-proto')?.value || 'both';
  const dTxt = delayVal === 0 ? '上线立即首跑' : `上线 ${Math.round(delayVal / 60)} 分钟首跑`;
  const iTxt = ivVal === 0 ? '仅手动周期' : `每 ${Math.round(ivVal / 3600)} 小时更新`;
  const pTxt = pVal === 'both' ? 'TCP+ICMP' : pVal.toUpperCase();
  const totalSlots = routeCfgState.provinces.length * routeCfgState.carriers.length;
  const tCnt = routeCfgState.selectedTargets.size;
  const provSet = new Set([...routeCfgState.selectedTargets].map(k => k.split(':')[0]).filter(Boolean));
  const sTxt = tCnt >= totalSlots ? '全国 31 省三网' : (tCnt === 0 ? '未勾选省份' : `已选 ${provSet.size} 省（${tCnt} 项）`);
  const nCnt = routeCfgState.selectedNodes.size;
  if (!en) {
    sum.textContent = '自动路由追踪已停用（仍支持点击右侧「选机 / 定时」或「保存并立即追踪」手动触发）。';
  } else if (nCnt === 0 || tCnt === 0) {
    sum.textContent = `当前未启用自动追踪（已选 ${nCnt} 台机器 · ${sTxt}）· 勾选机器与追踪省份并保存后按周期自动更新。`;
  } else {
    sum.textContent = `已选 ${nCnt} 台机器 · ${sTxt} · ${dTxt} · ${iTxt} · ${pTxt}${ob ? ' + 去程' : ''}（依赖节点安装 mtr，新版脚本已自动安装）。`;
  }
}
function renderRouteCfgPanel() {
  const nodePool = $('route-cfg-node-chips');
  const nodeCntEl = $('route-nodes-count');
  const grid = $('route-cfg-grid');
  const tgtCntEl = $('route-targets-count');
  const nodes = ui.nodes.filter(n => integer(n.id));
  if (nodes.length) {
    const validIds = new Set(nodes.map(n => n.id));
    for (const nid of [...routeCfgState.selectedNodes]) {
      if (!validIds.has(nid)) routeCfgState.selectedNodes.delete(nid);
    }
  }
  const pickedNodeCnt = routeCfgState.selectedNodes.size;
  if (nodeCntEl) {
    nodeCntEl.textContent = `（已选 ${pickedNodeCnt} / ${nodes.length} 台 · 新接入机器默认不勾选）`;
  }
  if (nodePool) {
    nodePool.replaceChildren();
    if (!nodes.length) {
      nodePool.append(make('span', !ui.loaded ? '正在读取机器列表…' : '暂无已接入机器，请先前往「机器」页面添加机器。', 'muted tiny'));
    } else {
      const nFrag = document.createDocumentFragment();
      for (const n of nodes) {
        const on = routeCfgState.selectedNodes.has(n.id);
        const btn = make('button', undefined, 'ct-chip' + (on ? ' on' : ''));
        btn.type = 'button';
        btn.dataset.routeNodeId = String(n.id);
        btn.setAttribute('aria-pressed', String(on));
        const dot = make('i', undefined, 'ct-dot' + (n.status === 'online' ? ' is-online' : ''));
        dot.setAttribute('aria-hidden', 'true');
        btn.append(dot, make('span', n.name || `#${n.id}`));
        btn.addEventListener('click', () => {
          if (routeCfgState.selectedNodes.has(n.id)) routeCfgState.selectedNodes.delete(n.id);
          else routeCfgState.selectedNodes.add(n.id);
          renderRouteCfgPanel();
        });
        nFrag.append(btn);
      }
      nodePool.append(nFrag);
    }
  }
  document.querySelectorAll('[data-route-node-pick]').forEach(btn => {
    const mode = btn.dataset.routeNodePick;
    if (mode === 'none') btn.disabled = pickedNodeCnt === 0;
    else if (mode === 'all') btn.disabled = nodes.length === 0 || pickedNodeCnt >= nodes.length;
    else if (mode === 'online') btn.disabled = nodes.filter(n => n.status === 'online').length === 0;
  });
  const provs = routeCfgState.provinces;
  const cars = routeCfgState.carriers;
  const totalSlots = provs.length * cars.length;
  const selCnt = routeCfgState.selectedTargets.size;
  if (tgtCntEl) {
    tgtCntEl.textContent = selCnt >= totalSlots
      ? `（已全选全国 31 省三网 ${selCnt} / ${totalSlots} 个端点 · 点击省名可整省切换）`
      : selCnt === 0
        ? `（当前未勾选追踪省份 0 / ${totalSlots} · 请点选省份或点击右侧「全选全国三网」）`
        : `（已选 ${selCnt} / ${totalSlots} 个端点 · 点击省名可整省切换）`;
  }
  document.querySelectorAll('[data-route-preset]').forEach(btn => {
    const p = btn.dataset.routePreset;
    if (p === 'all') btn.disabled = selCnt >= totalSlots;
    else if (p === 'clear') btn.disabled = selCnt === 0;
  });
  if (grid) {
    grid.replaceChildren();
    const frag = document.createDocumentFragment();
    for (const prov of provs) {
      const box = make('div', undefined, 'speed-prov-box');
      const allProvOn = cars.every(c => routeCfgState.selectedTargets.has(`${prov}:${c}`));
      const name = make('strong', prov, 'route-prov-toggle' + (allProvOn ? ' is-all' : ''));
      name.tabIndex = 0;
      name.role = 'button';
      name.title = allProvOn ? `点击取消${prov}三网` : `点击全选${prov}三网`;
      const toggleProv = () => {
        const curAll = cars.every(c => routeCfgState.selectedTargets.has(`${prov}:${c}`));
        for (const c of cars) {
          const k = `${prov}:${c}`;
          if (curAll) routeCfgState.selectedTargets.delete(k);
          else routeCfgState.selectedTargets.add(k);
        }
        renderRouteCfgPanel();
      };
      name.addEventListener('click', toggleProv);
      name.addEventListener('keydown', e => {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggleProv(); }
      });
      const btns = make('div', undefined, 'speed-prov-btns');
      for (const car of cars) {
        const key = `${prov}:${car}`, on = routeCfgState.selectedTargets.has(key);
        const b = make('button', car, 'speed-chip' + (on ? ' on' : ''));
        b.type = 'button';
        b.dataset.routeTarget = key;
        b.setAttribute('aria-pressed', String(on));
        b.addEventListener('click', () => {
          if (routeCfgState.selectedTargets.has(key)) routeCfgState.selectedTargets.delete(key);
          else routeCfgState.selectedTargets.add(key);
          renderRouteCfgPanel();
        });
        btns.append(b);
      }
      box.append(name, btns);
      frag.append(box);
    }
    grid.append(frag);
  }
  updateRouteSummaryText();
}
document.querySelectorAll('[data-route-node-pick]').forEach(btn => btn.addEventListener('click', () => {
  const mode = btn.dataset.routeNodePick;
  if (mode === 'none') routeCfgState.selectedNodes.clear();
  else if (mode === 'all') routeCfgState.selectedNodes = new Set(ui.nodes.filter(n => integer(n.id)).map(n => n.id));
  else if (mode === 'online') routeCfgState.selectedNodes = new Set(ui.nodes.filter(n => integer(n.id) && n.status === 'online').map(n => n.id));
  renderRouteCfgPanel();
}));
document.querySelectorAll('[data-route-preset]').forEach(btn => btn.addEventListener('click', () => {
  const mode = btn.dataset.routePreset;
  if (mode === 'clear') routeCfgState.selectedTargets.clear();
  else routeCfgState.selectedTargets = new Set(allRouteTargetKeys(routeCfgState.provinces, routeCfgState.carriers));
  renderRouteCfgPanel();
}));
for (const id of ['route-cfg-interval', 'route-cfg-delay', 'route-cfg-proto', 'route-cfg-enabled', 'route-cfg-outbound']) {
  $(id)?.addEventListener('change', updateRouteSummaryText);
}
function applyRouteConfigData(raw){
  const cfg = (raw && raw.config && typeof raw.config === 'object') ? raw.config : (raw || {});
  if (Array.isArray(raw?.provinces) && raw.provinces.length) routeCfgState.provinces = raw.provinces;
  if (Array.isArray(raw?.carriers) && raw.carriers.length) routeCfgState.carriers = raw.carriers;
  const iv=$('route-cfg-interval'), dl=$('route-cfg-delay'), pr=$('route-cfg-proto');
  const en=$('route-cfg-enabled'), ob=$('route-cfg-outbound');
  if(iv&&typeof cfg.interval==='number')iv.value=String(cfg.interval);
  if(dl&&typeof cfg.initial_delay==='number')dl.value=String(cfg.initial_delay);
  const protos=Array.isArray(cfg.protocols)?cfg.protocols:['tcp','icmp'];
  const pVal=(protos.includes('tcp')&&protos.includes('icmp'))?'both':(protos[0]||'tcp');
  if(pr)pr.value=pVal;
  if(en)en.checked=cfg.enabled!==false;
  if(ob)ob.checked=cfg.include_outbound!==false;
  if (Array.isArray(cfg.targets)) {
    routeCfgState.selectedTargets = new Set(cfg.targets);
  } else {
    routeCfgState.selectedTargets = new Set(allRouteTargetKeys(routeCfgState.provinces, routeCfgState.carriers));
  }
  if (Array.isArray(cfg.node_ids)) {
    routeCfgState.selectedNodes = new Set(cfg.node_ids.filter(integer));
  }
  routeCfgState.loaded = true;
  window.HopSelect?.refresh();
  renderRouteCfgPanel();
}
async function saveRouteConfig(triggerAll, btn){
  if (triggerAll && !routeCfgState.selectedNodes.size) {
    tell('请先勾选至少 1 台要执行路由追踪的检测机器。', true);
    return;
  }
  if (triggerAll && !routeCfgState.selectedTargets.size) {
    tell('请先勾选至少 1 个要追踪的省份运营商。', true);
    return;
  }
  await busy(btn,async()=>{
    const interval=Number($('route-cfg-interval')?.value??86400);
    const initial_delay=Number($('route-cfg-delay')?.value??600);
    const pVal=$('route-cfg-proto')?.value||'both';
    const protocols=pVal==='both'?['tcp','icmp']:[pVal];
    const enabled=$('route-cfg-enabled')?!!$('route-cfg-enabled').checked:true;
    const include_outbound=$('route-cfg-outbound')?!!$('route-cfg-outbound').checked:true;
    const targets=[...routeCfgState.selectedTargets];
    const node_ids=[...routeCfgState.selectedNodes];
    const res=await api('/api/admin/route/config',{body:{enabled,interval,initial_delay,protocols,include_outbound,targets,node_ids,trigger_all:triggerAll}});
    if(res.config)applyRouteConfigData(res);
    if (!targets.length || !node_ids.length) {
      tell('路由追踪配置已保存（当前未同时勾选机器与省份，暂不自动执行定时追踪）。');
    } else {
      tell(triggerAll?`路由配置已保存，并向 ${res.triggered||0} 台已选机器下发立即路由追踪。`:`回程与去程路由追踪配置已保存（${node_ids.length} 台机器 · ${targets.length} 个端点）。`);
    }
  });
}
$('route-cfg-save')?.addEventListener('click',()=>saveRouteConfig(false,$('route-cfg-save')));
$('route-cfg-save-run')?.addEventListener('click',()=>saveRouteConfig(true,$('route-cfg-save-run')));
