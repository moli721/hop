let reportNode=null;
const reportStatus=t=>{$('report-status').textContent=t;};
const targetCategories={cn:'国内三网',intl:'国际目标',mesh:'机器互测'};
const cnCarriers=['电信','联通','移动','教育网'];
const intlGroups=['AWS','网站','CDN','Telegram','IDC','运营商'];
function syncTargetFormFields(){
  const cat=$('target-category').value, carrierEl=$('target-carrier'), peerEl=$('target-peer');
  $('tf-region').hidden=cat==='mesh';
  $('tf-carrier').hidden=cat==='mesh';
  $('tf-peer').hidden=cat!=='mesh';
  $('tf-trace').hidden=cat!=='cn';
  if(cat==='cn'||cat==='intl'){
    const opts=cat==='cn'?cnCarriers:intlGroups, prev=carrierEl.value;
    carrierEl.replaceChildren(...opts.map(v=>option(v,v)));
    if(opts.includes(prev))carrierEl.value=prev;
  }
  if(cat==='mesh'){
    const prev=peerEl.value;
    peerEl.replaceChildren(option('','请选择目标节点'),...ui.nodes.map(n=>option(String(n.id),`${n.name} · ${n.location} (#${n.id})`)));
    if([...peerEl.options].some(o=>o.value===prev))peerEl.value=prev;
  }
}
function targetFamilyCap(t){
  const h=text(t.host).toLowerCase();
  if(/^\d{1,3}(?:\.\d{1,3}){3}$/.test(h))return 'ipv4';
  if(h.includes(':'))return 'ipv6';
  if(/-v4\./.test(h))return 'ipv4';
  if(/-v6\./.test(h))return 'ipv6';
  return 'dual';
}
function targetFamilyCounts(t){
  const v4=Number.isFinite(t.recent_v4)?t.recent_v4:null;
  const v6=Number.isFinite(t.recent_v6)?t.recent_v6:null;
  return {v4,v6,total:Number(t.recent_samples)||0};
}
const TGT_CN_PROVINCES=['北京','天津','河北','山西','内蒙古','辽宁','吉林','黑龙江','上海','江苏','浙江','安徽','福建','江西','山东','河南','湖北','湖南','广东','广西','海南','重庆','四川','贵州','云南','西藏','陕西','甘肃','青海','宁夏','新疆'];
const TGT_CN_CARRIERS=['电信','联通','移动'];
function setCheckVisual(el, enabledCount, totalCount){
  el.classList.toggle('is-checked',totalCount>0&&enabledCount===totalCount);
  el.classList.toggle('is-mixed',enabledCount>0&&enabledCount<totalCount);
}
function countSelectedCnProvinces(itemsSet=ui.cnDisplaySelected){
  const provs=ui.cnDisplayProvinces.length?ui.cnDisplayProvinces:TGT_CN_PROVINCES;
  const cars=ui.cnDisplayCarriers.length?ui.cnDisplayCarriers:TGT_CN_CARRIERS;
  let cnt=0;
  for(const prov of provs){
    if(cars.some(c=>itemsSet.has(prov+c)))cnt++;
  }
  return cnt;
}
function cnAvailableNodes(){
  if(ui.nodes.length)return [...ui.nodes];
  if(ui.nodeEndpoints.length)return [...ui.nodeEndpoints];
  return [];
}
function queueCnDisplaySave(toastMsg='', immediate=false){
  renderCnDisplayGrid();
  updateSidebarStats();
  if(ui.loaded)renderNodes();
  if(toastMsg)tell(toastMsg);
  clearTimeout(ui.cnDisplaySaveTimer);
  if(immediate){
    void flushCnDisplaySave();
  }else{
    ui.cnDisplaySaveTimer=setTimeout(()=>void flushCnDisplaySave(),180);
  }
}
async function flushCnDisplaySave(){
  clearTimeout(ui.cnDisplaySaveTimer);
  ui.cnDisplaySaveTimer=0;
  // One save at a time: two quick clicks sent together could land out of order and leave the older choice saved.
  if(ui.cnDisplaySaving){ui.cnDisplaySaveAgain=true;return;}
  ui.cnDisplaySaving=true;
  try{await sendCnDisplaySave();}
  finally{
    ui.cnDisplaySaving=false;
    if(ui.cnDisplaySaveAgain){ui.cnDisplaySaveAgain=false;void flushCnDisplaySave();}
  }
}
async function sendCnDisplaySave(){
  const items=[...ui.cnDisplaySelected];
  const node_ids=[...ui.cnDisplayNodes];
  const interval_sec=Number(ui.cnDisplayInterval||60);
  const prev=ui.cnDisplayPrev;
  try{
    const res=await api('/api/admin/latency/cn-display',{body:{items,node_ids,interval_sec}});
    ui.cnDisplayPrev={
      items:Array.isArray(res?.items)?res.items:items,
      node_ids:Array.isArray(res?.node_ids)?res.node_ids:node_ids,
      interval_sec:Number(res?.interval_sec||interval_sec),
    };
  }catch(err){
    if(err?.silent)return;
    if(prev){
      ui.cnDisplaySelected=new Set(prev.items||[]);
      ui.cnDisplayNodes=new Set(prev.node_ids||[]);
      ui.cnDisplayInterval=Number(prev.interval_sec||60);
      renderCnDisplayGrid();
      updateSidebarStats();
      if(ui.loaded)renderNodes();
    }
    tell(`全国三网延迟配置未保存，已恢复：${err?.message||'网络异常'}`,true);
  }
}
function renderCnDisplayGrid(){
  const host=$('cn-display-grid');
  const countEl=$('cn-display-count');
  const ivSel=$('cn-display-interval');
  const nodePool=$('cn-display-node-chips');
  const provs=ui.cnDisplayProvinces.length?ui.cnDisplayProvinces:TGT_CN_PROVINCES;
  const cars=ui.cnDisplayCarriers.length?ui.cnDisplayCarriers:TGT_CN_CARRIERS;
  const totalSlots=provs.length*cars.length;
  const selCount=ui.cnDisplaySelected.size;
  const selProvCount=countSelectedCnProvinces();
  const nodes=cnAvailableNodes();
  if(nodes.length){
    const validSet=new Set(nodes.map(n=>n.id));
    for(const nid of [...ui.cnDisplayNodes]){
      if(!validSet.has(nid))ui.cnDisplayNodes.delete(nid);
    }
  }
  const pickedNodeCnt=ui.cnDisplayNodes.size;
  if(ivSel){
    const wantVal=String(ui.cnDisplayInterval||60);
    if(ivSel.value!==wantVal){
      ivSel.value=wantVal;
      window.HopSelect?.refresh();
    }
  }
  if(nodePool){
    nodePool.replaceChildren();
    if(!nodes.length){
      nodePool.append(make('span',!ui.loaded&&!ui.targetsLoaded?'正在读取机器列表…':'暂无已接入机器，请先前往「机器」页面添加机器。','muted tiny'));
    }else{
      const nFrag=document.createDocumentFragment();
      for(const n of nodes){
        const on=ui.cnDisplayNodes.has(n.id);
        const btn=make('button',undefined,'ct-chip'+(on?' on':''));
        btn.type='button';
        btn.dataset.cnNodeId=String(n.id);
        btn.setAttribute('aria-pressed',String(on));
        const dot=make('i',undefined,'ct-dot'+(n.status==='online'?' is-online':''));
        dot.setAttribute('aria-hidden','true');
        btn.append(dot,make('span',n.name||`#${n.id}`));
        btn.addEventListener('click',()=>{
          if(on)ui.cnDisplayNodes.delete(n.id);
          else ui.cnDisplayNodes.add(n.id);
          queueCnDisplaySave(!on?`已将「${n.name}」加入全国三网检测。`:`已停止「${n.name}」的全国三网检测。`);
        });
        nFrag.append(btn);
      }
      nodePool.append(nFrag);
    }
  }
  document.querySelectorAll('[data-cn-node-pick]').forEach(btn=>{
    const mode=btn.dataset.cnNodePick;
    if(mode==='none')btn.disabled=pickedNodeCnt===0;
    else if(mode==='all')btn.disabled=nodes.length===0||pickedNodeCnt>=nodes.length;
    else if(mode==='online')btn.disabled=nodes.filter(n=>n.status==='online').length===0;
  });
  if(countEl){
    if(!ui.cnDisplayLoaded&&!ui.targetsLoaded){
      countEl.textContent='正在读取全国三网延迟配置…';
    }else if(selCount===0&&pickedNodeCnt===0){
      countEl.textContent='默认不检测、前台不展示。同时勾选下方「检测机器」与「展示省份」后开始采集：已勾选省份支持最快 5 秒高频采集并在前台默认展示，其余全国省份由后台每 60 秒静默采集（前台临时切换任意省份均有数据，不会显示未采集）。';
    }else if(selCount>0&&pickedNodeCnt===0){
      countEl.textContent=`已勾选 ${selProvCount} 个省份（共 ${selCount} 项），但尚未勾选「检测机器」——请在下方勾选参与检测的机器（或点击「全选机器」）后开始采集与展示。`;
    }else if(selCount===0&&pickedNodeCnt>0){
      countEl.textContent=`已勾选 ${pickedNodeCnt} 台检测机器，但尚未勾选任何省份——请在下方勾选至少 1 项三网省份后开始采集与展示。`;
    }else if(ui.cnDisplayInterval<60){
      const restProvs=Math.max(0,provs.length-selProvCount);
      countEl.textContent=`运行中：${pickedNodeCnt} 台机器正在采集 · 已勾选 ${selProvCount} 省（${selCount} 项）按每 ${ui.cnDisplayInterval} 秒高频检测并在前台默认展示，其余 ${restProvs} 省后台每 60 秒自动静默检测（前台临时切省秒出曲线，无未采集）。`;
    }else{
      countEl.textContent=`运行中：${pickedNodeCnt} 台机器正在采集（每 60 秒）· 前台默认展示已勾选 ${selProvCount} 省（${selCount} 项，概览卡最多展示前 ${Math.min(6,selCount)} 组），其余全国省份后台同步静默检测。`;
    }
  }
  const allBtn=$('cn-display-all'), clrBtn=$('cn-display-clear');
  if(allBtn)allBtn.disabled=selCount>=totalSlots;
  if(clrBtn)clrBtn.disabled=selCount===0;
  if(!host)return;
  host.replaceChildren();
  const frag=document.createDocumentFragment();
  const maxFast=ui.cnDisplayMaxFastProvs||8;
  for(const prov of provs){
    const box=make('div',undefined,'speed-prov-box tgt-prov-box');
    const provKeys=cars.map(c=>prov+c);
    const provEn=provKeys.filter(k=>ui.cnDisplaySelected.has(k)).length;
    const pBtn=make('button',undefined,'tgt-prov-toggle');
    pBtn.type='button';
    pBtn.dataset.cnProv=prov;
    pBtn.title=`点击${provEn<cars.length?'勾选':'取消'} ${prov} 全部三网（已选 ${provEn}/${cars.length}）`;
    pBtn.setAttribute('aria-pressed',String(provEn===cars.length));
    const chk=make('span',undefined,'tbl-check');
    setCheckVisual(chk,provEn,cars.length);
    pBtn.append(chk,make('strong',prov));
    pBtn.addEventListener('click',()=>{
      const want=provEn<cars.length;
      if(want&&provEn===0&&ui.cnDisplayInterval<60&&selProvCount>=maxFast){
        tell(`每 ${ui.cnDisplayInterval} 秒高频模式最多同时勾选 ${maxFast} 个重点省份（其余全国省份后台已自动每 60 秒静默采集）；如需默认展示更多省份，请先将右上角频率切换为「每 60 秒」。`,true);
        return;
      }
      for(const k of provKeys){
        if(want)ui.cnDisplaySelected.add(k);
        else ui.cnDisplaySelected.delete(k);
      }
      queueCnDisplaySave(want?`已勾选「${prov}」三网。`:`已取消「${prov}」三网。`);
    });
    const btns=make('div',undefined,'speed-prov-btns');
    for(const car of cars){
      const key=prov+car;
      const on=ui.cnDisplaySelected.has(key);
      const b=make('button',car,'speed-chip'+(on?' on':''));
      b.type='button';
      b.dataset.cnItem=key;
      b.setAttribute('aria-pressed',String(on));
      b.title=`${key} · 点击${on?'取消检测与默认展示':'加入重点检测与默认展示'}`;
      b.addEventListener('click',()=>{
        if(!on&&provEn===0&&ui.cnDisplayInterval<60&&selProvCount>=maxFast){
          tell(`每 ${ui.cnDisplayInterval} 秒高频模式最多同时勾选 ${maxFast} 个重点省份（其余全国省份后台已自动每 60 秒静默采集）；如需默认展示更多省份，请先将右上角频率切换为「每 60 秒」。`,true);
          return;
        }
        if(on)ui.cnDisplaySelected.delete(key);
        else ui.cnDisplaySelected.add(key);
        queueCnDisplaySave(!on?`已勾选「${key}」。`:`已取消「${key}」。`);
      });
      btns.append(b);
    }
    box.append(pBtn,btns);
    frag.append(box);
  }
  host.append(frag);
}
// 国际节点：AWS 按大洲分行，其余按网站 / CDN / Telegram 分行；点节点名单独开关，点行名整行开关。
const INTL_ORDER=['AWS','网站','CDN','Telegram'];
const AWS_CONTINENTS=['亚洲','北美','欧洲','大洋洲 · 中东 · 非洲 · 南美'];
function intlTargetRows(){
  const rows=new Map();
  for(const t of ui.targets){
    if(t.category!=='intl')continue;
    const aws=t.carrier==='AWS';
    const key=aws?'AWS|'+t.region:(t.carrier||'其他');
    if(!rows.has(key))rows.set(key,{
      label:aws?'AWS '+(AWS_CONTINENTS.indexOf(t.region)===3?'其他地区':t.region):(t.carrier||'其他'),
      rank:(INTL_ORDER.indexOf(t.carrier)+1||99)*10+(aws?Math.max(0,AWS_CONTINENTS.indexOf(t.region)):0),
      items:[]
    });
    rows.get(key).items.push(t);
  }
  return [...rows.values()].sort((a,b)=>a.rank-b.rank);
}
async function setIntlTargets(items,on){
  const changed=items.filter(t=>!!t.enabled!==on);
  if(!changed.length)return;
  changed.forEach(t=>{t.enabled=on?1:0;});
  renderIntlTargets();
  const ids=changed.map(t=>t.id);
  try{
    await api('/api/admin/targets/batch-toggle',{body:on?{enable_ids:ids}:{disable_ids:ids}});
  }catch(err){
    changed.forEach(t=>{t.enabled=on?0:1;});
    renderIntlTargets();
    if(!err.silent)tell(err.message,true);
  }
}
function renderIntlTargets(){
  const host=$('intl-target-grid'), cnt=$('intl-target-count');
  if(!host)return;
  const rows=intlTargetRows();
  const all=rows.flatMap(r=>r.items), on=all.filter(t=>t.enabled).length;
  if(cnt)cnt.textContent=all.length?`已选 ${on} / ${all.length} 个节点`:'';
  host.replaceChildren();
  if(!all.length){host.append(make('p','还没有国际节点。刷新页面后仍为空，请重启服务端，它会自动补上内置节点。','muted'));return;}
  const frag=document.createDocumentFragment();
  for(const row of rows){
    const box=make('div',undefined,'intl-row');
    const allOn=row.items.every(t=>t.enabled);
    const name=make('strong',row.label,'route-prov-toggle'+(allOn?' is-all':''));
    name.tabIndex=0;
    name.role='button';
    name.title=allOn?`点击取消${row.label}全部节点`:`点击全选${row.label}`;
    const toggleRow=()=>{
      if(row.items.every(t=>t.enabled)){
        const before=row.items.filter(t=>t.enabled);
        setIntlTargets(row.items,false);
        tell(`已停测「${row.label}」${before.length} 个节点`,false,{label:'撤销',onClick:()=>setIntlTargets(before,true)});
      }else setIntlTargets(row.items,true);
    };
    name.addEventListener('click',toggleRow);
    name.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();toggleRow();}});
    const chips=make('div',undefined,'intl-row-chips');
    for(const t of row.items){
      const b=make('button',t.name,'speed-chip'+(t.enabled?' on':''));
      b.type='button';
      b.setAttribute('aria-pressed',String(!!t.enabled));
      b.addEventListener('click',()=>setIntlTargets([t],!t.enabled));
      chips.append(b);
    }
    box.append(name,chips);
    frag.append(box);
  }
  host.append(frag);
}
function renderIntlLatencyPanel(){
  const badgeEl=$('intl-latency-badge');
  const pool=$('intl-node-chips');
  const nodes=cnAvailableNodes();
  if(nodes.length){
    const valid=new Set(nodes.map(n=>n.id));
    for(const id of [...ui.intlNodes])if(!valid.has(id))ui.intlNodes.delete(id);
  }
  const picked=ui.intlNodes.size;
  if(badgeEl){
    badgeEl.className='tests-count-pill'+(picked?'':' is-idle');
    badgeEl.textContent=picked?`运行中 · ${picked} 台机器`:'已关闭';
  }
  if(pool){
    pool.replaceChildren();
    if(!nodes.length)pool.append(make('span',!ui.loaded?'正在读取机器列表…':'还没有机器，请先到「机器」页添加。','muted tiny'));
    for(const n of nodes){
      const on=ui.intlNodes.has(n.id);
      const btn=make('button',undefined,'ct-chip'+(on?' on':''));
      btn.type='button';
      btn.dataset.intlNodeId=String(n.id);
      btn.setAttribute('aria-pressed',String(on));
      const dot=make('i',undefined,'ct-dot'+(n.status==='online'?' is-online':''));
      dot.setAttribute('aria-hidden','true');
      btn.append(dot,make('span',n.name||`#${n.id}`));
      btn.addEventListener('click',()=>{
        if(on)ui.intlNodes.delete(n.id);else ui.intlNodes.add(n.id);
        saveIntlNodes(on?`已停止「${n.name}」的国际节点检测。`:`已将「${n.name}」加入国际节点检测。`);
      });
      pool.append(btn);
    }
  }
  document.querySelectorAll('[data-intl-node-pick]').forEach(btn=>{
    const mode=btn.dataset.intlNodePick;
    if(mode==='none')btn.disabled=picked===0;
    else if(mode==='all')btn.disabled=!nodes.length||picked>=nodes.length;
    else btn.disabled=!nodes.some(n=>n.status==='online');
  });
  renderIntlTargets();
}
// Saves run one after another so quick clicks land in order; a failure puts back the last saved choice.
let intlSaveChain=Promise.resolve();
function saveIntlNodes(message=''){
  renderIntlLatencyPanel();
  updateSidebarStats();
  intlSaveChain=intlSaveChain.then(async()=>{
    try{
      const res=await api('/api/admin/latency/intl-config',{body:{node_ids:[...ui.intlNodes]}});
      ui.intlNodesSaved=new Set(Array.isArray(res?.node_ids)?res.node_ids:[]);
      if(message)tell(message);
    }catch(err){
      ui.intlNodes=new Set(ui.intlNodesSaved);
      renderIntlLatencyPanel();
      updateSidebarStats();
      if(!err?.silent)tell(`国际节点延迟未保存，已恢复：${err?.message||'网络异常'}`,true);
    }
  });
}
