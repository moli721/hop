'use strict';
window.LiveCompare=(()=>{
const $=id=>document.getElementById(id);
const obs=window.LiveObs;
let ctx,state,latGen=0,matGen=0,matrixPending=false,latTimer=0,chartModel=null;
const ui={
 family:'ipv4',range:'24h',prov:'',carrier:'电信',manualScope:false,
 metric:'latency',smooth:false,hidden:new Set(),
 sec:'all',intlGroup:'all',awsFilter:'all',folded:new Set()
};
const ranges={live:'实时','4h':'4h','24h':'24h','7d':'7d','30d':'30d'};
const families={ipv4:'IPv4',ipv6:'IPv6'};
const ms=v=>Number.isFinite(v)?v.toFixed(1)+' ms':'—';
const pct=v=>Number.isFinite(v)?v.toFixed(1)+'%':'—';
const flag=cc=>ctx.liveFlagSvg(String(cc||'').toLowerCase(),'live-flag',23,16);
const swatch=i=>`<i class="cmp-sw cmp-sw-${i}" aria-hidden="true"></i>`;

// Only display public labels. A user-defined label may itself contain an address.
function esc(value){
 const text=String(value??'');
 const privateLabel=/到期|expires_at|真实观测|线上目录|前往后台管理|机器管理|近\s*7\s*天|库米|折线|\/admin|PRIVATE_SENTINEL/i;
 const ipv4=/(?:^|[^\w.])(?:\d{1,3}\.){3}\d{1,3}(?:$|[^\w.])/;
 // IPv6 has eight groups or a compressed run (::). Ordinary clock times have neither.
 const ipv6=/(?:^|[^\w:])(?:(?:[\da-f]{1,4}:){7}[\da-f]{1,4}|[\da-f:]*::[\da-f:]*)(?:$|[^\w:])/i;
 return ctx.liveEsc(privateLabel.test(text)||ipv4.test(text)||ipv6.test(text)?'—':text);
}

function init(context){
 ctx=context;
 state=ctx.state;
 ui.family=(state.family||'ipv4').toLowerCase();
 compactChart.addEventListener('change',()=>{
  if($('cmp-chart-svg'))patchChart(compareNodes().map(stats));
 });
}
function leave(){
 latGen++;
 matGen++;
 matrixPending=false;
 clearTimeout(latTimer);
 latTimer=0;
 chartModel=null;
 state.cmpOpen=false;
 ui.manualScope=false;
}

// A batch can overlap another selection. Share each node's pending request and
// keep the original scope on its keys even if the user switches before it lands.
const cnRegionCache=new Map(),cnInflight=new Map(),cnError=new Set();
const cnKey=id=>`${id}:${ui.prov}:${ui.range}:${ui.family}`;
const fresh=entry=>entry&&Date.now()-entry.at<30000;
const active=slot=>ctx.routeFromHash().view==='compare'&&$(slot);
const requestOptions={credentials:'same-origin',cache:'no-store',redirect:'error'};
function fetchRegion(missing){
 const {prov,range,family}=ui;
 const ids=missing.map(m=>m.id).join(',');
 const url=`/api/compare/latency?nodes=${ids}&region=${encodeURIComponent(prov)}&family=${family}&range=${range}`;
 const job=fetch(url,requestOptions).then(r=>{
  if(!r.ok)throw Error(`HTTP ${r.status}`);
  return r.json();
 }).then(({nodes,now,window_seconds})=>{
  const at=Date.now();
  for(const {id,key} of missing){
   if(!Array.isArray(nodes[id])){cnError.add(key);continue;}
   const targets=nodes[id];
   for(const t of targets)t.points=obs.unpackPoints(t.points);
   cnRegionCache.delete(key);
   cnRegionCache.set(key,{targets,now,window_seconds,at});
  }
  while(cnRegionCache.size>128)cnRegionCache.delete(cnRegionCache.keys().next().value);
 }).catch(()=>{
  for(const {key} of missing)cnError.add(key);
 }).finally(()=>{
  for(const {key} of missing)cnInflight.delete(key);
 });
 for(const {key} of missing){
  cnError.delete(key);
  cnInflight.set(key,job);
 }
 return job;
}

function refreshLatency(){
 clearTimeout(latTimer);
 latTimer=0;
 if(!document.hidden&&active('cmp-body'))hydrateLatency(compareNodes(),true);
}
async function hydrateLatency(ns=compareNodes(),force=false){
 const token=++latGen;
 clearTimeout(latTimer);
 latTimer=0;
 if(!ns.length)return;
 const pending=new Set(),missing=[];
 for(const {id} of ns){
  const key=cnKey(id);
  if(cnInflight.has(key))pending.add(cnInflight.get(key));
  else if(force||!fresh(cnRegionCache.get(key)))missing.push({id,key});
 }
 const redraw=()=>{
  if(token===latGen&&active('cmp-chart-slot'))patchStatsAndChart(compareNodes());
 };
 if(missing.length){
  const retry=missing.some(({key})=>cnError.has(key));
  pending.add(fetchRegion(missing));
  if(retry)redraw();
 }
 if(!document.hidden){
  // Directory refreshes can hit the cache just before its timer fires.
  // Keep the original deadline instead of postponing polling another period.
  const interval=ui.range==='live'?10000:30000;
  const since=pending.size?Date.now():Math.min(...ns.map(n=>cnRegionCache.get(cnKey(n.id)).at));
  latTimer=setTimeout(refreshLatency,Math.max(0,since+interval-Date.now()));
 }
 // Repaint each completed batch independently, even when another selection
 // started it. A fresh cache hit also invalidates older render callbacks.
 if(pending.size)await Promise.all([...pending].map(job=>job.then(redraw)));
 else redraw();
 if(token===latGen&&matrixPending&&active('cmp-matrix-slot')){
  matrixPending=false;
  hydrateMatrix(compareNodes());
 }
}

const reportsCache=new Map(),benchmarksCache=new Map(),intlStatsCache=new Map();
async function fetchDetail(key,url,cache){
 const entry=cache.get(key)||{};
 if(entry.pending)return entry.pending;
 if(entry.data&&fresh(entry))return;
 cache.set(key,entry);
 entry.pending=fetch(url,requestOptions)
  .then(r=>{
   if(!r.ok)throw Error(`HTTP ${r.status}`);
   return r.json();
  })
  .then(data=>{entry.data=data;entry.at=Date.now();})
  .finally(()=>{delete entry.pending;});
 return entry.pending;
}
function details({id}){
 const key=`${id}:${ui.family}`;
 return {
  intl:intlStatsCache.get(key)?.data,
  speedtests:obs.obs.speedCache.get(key)?.data,
  reports:reportsCache.get(id)?.data,
  benchmarks:benchmarksCache.get(id)?.data
 };
}
async function hydrateMatrix(ns=compareNodes()){
 const token=matGen,family=ui.family,jobs=[];
 for(const {id} of ns){
  const base=`/api/nodes/${id}`;
  if(state.intlEnabled){
   jobs.push(fetchDetail(`${id}:${family}`,`${base}/latency?range=24h&family=${family}&scope=intl&fmt=v2&points=0`,intlStatsCache));
  }
  jobs.push(obs.fetchSpeedtests(id,family),fetchDetail(id,`${base}/reports`,reportsCache),
   fetchDetail(id,`${base}/benchmarks`,benchmarksCache));
 }
 await Promise.allSettled(jobs);
 if(token===matGen&&active('cmp-matrix-slot'))patchMatrix(compareNodes());
}
function hydrate(ns=compareNodes()){
 matGen++;
 // A range/province switch may supersede Stage 1 while Stage 2 is still due.
 matrixPending=ns.length>0;
 return hydrateLatency(ns);
}



function compareFilters(){
 const countries=ctx.publishedCountries(),groups=ctx.publishedGroups();
 if(countries.length<2&&!groups.length)return '';
 const labels=new Set(countries.flatMap(c=>[c.label.toLowerCase(),c.code]));
 const chip=(attr,value,active,content)=>`<button type="button" class="cmp-filter ${active?'is-active':''}" data-cmp-${attr}="${esc(value)}" aria-pressed="${active}">${content}</button>`;
 return chip('filter','',!state.cmpLoc&&!state.cmpGroup,'全部')+
  countries.map(c=>chip('loc',c.key,state.cmpLoc===c.key,`${ctx.flag(c.sample)}<span>${esc(c.label)}</span><small>${c.count}</small>`)).join('')+
  groups.filter(g=>!labels.has(g.name.toLowerCase())).map(g=>chip('group',g.name,state.cmpGroup===g.name,`<span>${esc(g.name)}</span><small>${g.count}</small>`)).join('');
}
function compareOptions(){
 const nodes=ctx.matchingNodes(state.cmpQ,state.cmpLoc,state.cmpGroup);
 return nodes.map(n=>{
  const picked=state.compare.includes(n.id),atLimit=!picked&&state.compare.length>=5;
  const place=ctx.displayLocation(n),info=[n.provider,place].filter(x=>x&&x!=='—').join(' · ')||place;
  const bestMs=ctx.bestProbeLatency(n);
  return `<button type="button" class="cmp-opt ${picked?'is-picked':''} ${atLimit?'is-disabled':''}" role="option" aria-selected="${picked}" data-cmp-pick="${n.id}" ${atLimit?'disabled':''}>
   <span class="cmp-chk" aria-hidden="true">${picked?'✓':''}</span><i class="lc-st-dot is-${esc(n.status)}" aria-hidden="true"></i>${ctx.flag(n)}
   <span class="cmp-opt-info"><b>${esc(n.name)}</b><small>${esc(info)}</small></span>
   <span class="cmp-opt-meta">${Number.isFinite(bestMs)?`<em class="cmp-opt-ms">${Math.round(bestMs)}ms</em>`:''}${n.price?`<span class="cmp-opt-price">${esc(ctx.liveText(n.price))}</span>`:''}</span>
  </button>`;
 }).join('')||'<div class="cmp-pop-empty">没有匹配的节点</div>';
}
function compareFooter(){
 const count=state.compare.length;
 return `<span class="cmp-pop-stat" id="cmp-pop-stat" aria-live="polite">已选 ${count} / 5 台${count>=5?'（已满）':''}</span>
  ${count?'<button type="button" class="hp-reset" data-cmp-clear>清空已选</button>':''}
  <button type="button" class="btn sm pri" data-cmp-close>完成</button>`;
}
function comparePopover(){
 return `<div class="cmp-pop" role="dialog" aria-label="选择对比节点">
  <div class="cmp-pop-search-wrap">
   <label class="cmp-search"><span aria-hidden="true">⌕</span><input id="cmp-search" class="field" type="search" value="${esc(state.cmpQ)}" placeholder="搜索节点、商家、地区或分组" aria-label="搜索对比节点" autocomplete="off"></label>
   <button type="button" data-cmp-clear-q aria-label="清空搜索" ${state.cmpQ?'':'hidden'}>×</button>
  </div>
  <div class="cmp-pop-filters">${compareFilters()}</div>
  <div id="cmp-pop-list" class="cmp-pop-list" role="listbox" aria-label="对比节点" aria-multiselectable="true">${compareOptions()}</div>
  <div class="cmp-pop-foot">${compareFooter()}</div>
 </div>`;
}
function compareLabel(count){
 return `${count>=5?'管理已选':'＋ 添加节点'}${count?` (${count}/5)`:''} <span class="cmp-caret" aria-hidden="true">▾</span>`;
}
const compareClear='<button type="button" class="btn" id="clear-compare">清空</button>';
const compareNodes=()=>state.compare.map(ctx.nodeById).filter(Boolean);
function setCompareOpen(open){
 const toggle=$('cmp-add-toggle');
 if(!toggle)return;
 state.cmpOpen=open;
 toggle.classList.toggle('is-open',open);
 toggle.setAttribute('aria-expanded',String(open));
 if(!open){
  toggle.parentElement.querySelector('.cmp-pop')?.remove();
  toggle.parentElement.classList.remove('pop-span-parent');
  toggle.closest('.cmp-card-head').classList.remove('pop-span-anchor');
  return;
 }
 if(!$('cmp-search'))toggle.insertAdjacentHTML('afterend',comparePopover());
 ctx.clampOpenPopups();
}
function updateCompareSearch(input){
 state.cmpQ=input.value;
 document.querySelector('[data-cmp-clear-q]').hidden=!state.cmpQ;
 patchCompareOptions(true);
}
function patchCompareOptions(resetScroll){
 const list=$('cmp-pop-list');
 if(!list)return;
 const top=resetScroll?0:list.scrollTop;
 const focused=list.contains(document.activeElement)?document.activeElement.dataset.cmpPick:null;
 list.innerHTML=compareOptions();
 list.scrollTop=top;
 if(focused)list.querySelector(`[data-cmp-pick="${focused}"]`)?.focus({preventScroll:true});
}


function option(attr,key,label,on){
 return `<button type="button" data-cmp-${attr}="${esc(key)}" class="${on?'on':''}" aria-pressed="${on}">${esc(label)}</button>`;
}
function segment(attr,title,labels){
 return `<div class="seg tight cmp-seg" role="group" aria-label="${title}">${Object.entries(labels).map(([key,label])=>option(attr,key,label,ui[attr]===key)).join('')}</div>`;
}
function carriers(ns){
 const list=['电信','联通','移动'];
 if(ns.some(n=>Object.values(n.network_summary?.cn||{}).some(r=>r['教育网'])))list.push('教育网');
 return list;
}
function selectScope(ns){
 if(!carriers(ns).includes(ui.carrier))ui.carrier='电信';
 if(ui.manualScope)return;
 const prefProvs=[...(state.cnDisplayProvinces||[]),...(state.site?[state.site]:[])];
 const provinces=[...new Set([...prefProvs,...ns.flatMap(n=>Object.keys(n.network_summary?.cn||{}))])].filter(Boolean);
 const available=(prov,car)=>ns.some(n=>{
  const s=n.network_summary?.cn?.[prov]?.[car]?.[ui.family]?.all;
  return s?.samples>0||Number.isFinite(s?.median_ms)||Number.isFinite(s?.last_ms);
 });
 const list=carriers(ns);
 ui.prov=provinces.find(p=>list.some(c=>available(p,c)))||prefProvs[0]||provinces[0]||'';
 ui.carrier=list.find(c=>available(ui.prov,c))||'电信';
}
function scopeBar(ns){
 const quick=(state.cnDisplayProvinces||[]).slice(0,4),extra=!quick.includes(ui.prov);
 return `<div class="cmp-scope-bar">
  <div class="cmp-scope-group"><b>测试点</b><div class="seg tight cmp-seg" role="group" aria-label="测试点">
   ${quick.map(p=>option('prov',p,p,p===ui.prov)).join('')}
   <div class="cmp-prov-wrap"><button type="button" data-cmp-prov-toggle aria-expanded="false" aria-haspopup="dialog" class="${extra&&ui.prov?'on':''}">${extra?(ui.prov?esc(ui.prov):'选择省份'):'更多省份'} ▾</button></div>
  </div></div>
  <div class="cmp-scope-group"><b>运营商</b>${segment('carrier','运营商',Object.fromEntries(carriers(ns).map(c=>[c,c])))}</div>
 </div>`;
}
function provinceOpen(open){
 const btn=document.querySelector('[data-cmp-prov-toggle]');
 if(!btn)return;
 btn.setAttribute('aria-expanded',String(open));
 const wrap=btn.parentElement;
 if(!open){
  wrap.querySelector('.cmp-prov-pop')?.remove();
  wrap.classList.remove('pop-span-parent');
  btn.closest('.cmp-scope-bar').classList.remove('pop-span-anchor');
  return;
 }
 const groups=ctx.HOME_PROV_GROUPS.map(([name,provs])=>`<div class="ov-pg-title">${esc(name)}</div>
  <div class="ov-pg-grid">${provs.map(p=>`<button type="button" class="ov-pg-btn ${p===ui.prov?'on':''}" data-cmp-pick-prov="${esc(p)}">${esc(p)}</button>`).join('')}</div>`);
 wrap.insertAdjacentHTML('beforeend',`<div class="ov-prov-pop cmp-prov-pop" role="dialog" aria-label="选择省份">${groups.join('')}</div>`);
 ctx.clampOpenPopups();
}
function anyCompareCn(ns){
 return (state.cnDisplayPairs||[]).length>0&&ns.some(n=>n.cn_enabled);
}
function deckBody(ns){
 if(!ns.length){
  if(!state.nodes.length)return `<div class="cmp-empty"><h3>${state.loading?'正在加载机器…':'暂未发布机器'}</h3></div>`;
  return `<div class="cmp-empty"><span class="cmp-empty-icon" aria-hidden="true">⇄</span><h3>选择最多 5 台机器并排对比</h3>
   <p>从 ${state.nodes.length} 台可选机器中，比较配置、实时负载、线路质量与延迟。</p>
   <button type="button" class="btn pri" data-cmp-open>＋ 选择对比节点</button></div>`;
 }
 return `<div class="cmp-picked-bar">
  ${ns.map((n,i)=>`<span class="cmp-chip cmp-slot-${i}">${swatch(i)}${live(n,'dot')}${ctx.flag(n)}
   <span class="cmp-chip-info"><a class="cmp-chip-name" href="#node/${n.id}">${esc(n.name)}</a><small>${esc(ctx.displayLocation(n))}${n.price?' · '+esc(ctx.liveText(n.price)):''}</small></span>
   <button type="button" class="cmp-chip-x" data-compare="${n.id}" aria-label="移除 ${esc(n.name)}">×</button></span>`).join('')}
  ${ns.length<5?`<button type="button" class="cmp-chip-add" data-cmp-open>＋ 继续添加 (${5-ns.length})</button>`:''}
 </div>${anyCompareCn(ns)?scopeBar(ns):''}`;
}
function render(){
 const ns=compareNodes(),count=ns.length,hasCn=anyCompareCn(ns);
 selectScope(ns);
 queueMicrotask(()=>{if(active('cmp-body'))hydrate();});
 const rows=hasCn?ns.map(stats):[];
 return `<div class="nhead live-detail-head"><a href="#probe" class="muted">← 返回探针</a><h1>节点对比</h1></div>
 <div class="cmp-page">
  <section class="card live-card cmp-card cmp-deck-card">
   <div class="card-h cmp-card-head">
    <div class="cmp-head-title"><h3>对比节点</h3><span class="cmp-count-badge">${count} / 5</span><small>同一测速点、运营商与时间窗口下的真实横向评测</small></div>
    <div class="cmp-head-actions">
     ${hasCn?`${segment('family','地址族',families)}${segment('range','时间窗口',ranges)}`:''}
     <div class="cmp-dd-wrap">
      <button type="button" class="btn cmp-picker-btn ${state.cmpOpen?'is-open':''}" id="cmp-add-toggle" data-cmp-toggle aria-expanded="${state.cmpOpen}" aria-haspopup="dialog">${compareLabel(count)}</button>
      ${state.cmpOpen?comparePopover():''}
     </div>${count?compareClear:''}
    </div>
   </div>
   <div id="cmp-body">${deckBody(ns)}</div>
  </section>
  <div id="cmp-stat-slot">${count&&hasCn?statCard(rows):''}</div>
  <div id="cmp-chart-slot">${count&&hasCn?chartCard(rows):''}</div>
  <div id="cmp-matrix-slot">${count?matrix(ns):''}</div>
 </div>`;
}

function patchSlot(id,html){
 const slot=$(id),scroll=slot.querySelector('.cmp-matrix-scroll,.cmp-stat-scroll');
 const left=scroll?.scrollLeft,top=scroll?.scrollTop;
 slot.innerHTML=html;
 const next=slot.querySelector('.cmp-matrix-scroll,.cmp-stat-scroll');
 if(next&&scroll){next.scrollLeft=left;next.scrollTop=top;}
}
function patchMatrix(ns){
 patchSlot('cmp-matrix-slot',ns.length?matrix(ns):'');
}
function patchChart(rows){
 const hovered=chartModel?.clientX;
 $('cmp-chart-slot').innerHTML=rows.length?chartCard(rows):'';
 if(Number.isFinite(hovered)&&rows.length)hover(hovered);
}
function patchStatsAndChart(ns){
 const hasCn=anyCompareCn(ns);
 const rows=hasCn?ns.map(stats):[];
 patchSlot('cmp-stat-slot',ns.length&&hasCn?statCard(rows):'');
 patchChart(rows);
}
function patchSelection(refreshDirectory=false){
 const ns=compareNodes(),count=ns.length,toggle=$('cmp-add-toggle');
 if(refreshDirectory){
  const ids=new Set(state.nodes.map(n=>n.id));
  for(const cache of [reportsCache,benchmarksCache])for(const id of cache.keys())if(!ids.has(id))cache.delete(id);
  for(const cache of [cnRegionCache,cnError,intlStatsCache]){
   for(const key of cache.keys())if(!ids.has(Number(key.split(':')[0])))cache.delete(key);
  }
 }
 for(const id of ui.hidden)if(!state.compare.includes(id))ui.hidden.delete(id);
 if(!count)ui.manualScope=false;
 selectScope(ns);
 document.querySelector('.cmp-count-badge').textContent=`${count} / 5`;
 toggle.classList.toggle('pri',!count);
 toggle.innerHTML=compareLabel(count);
 const clear=$('clear-compare');
 if(!count)clear?.remove();
 else if(!clear)toggle.parentElement.insertAdjacentHTML('afterend',compareClear);
 if(state.cmpOpen){
  if(refreshDirectory)document.querySelector('.cmp-pop-filters').innerHTML=compareFilters();
  patchCompareOptions(false);
  document.querySelector('.cmp-pop-foot').innerHTML=compareFooter();
 }
 const wasOpen=!!document.querySelector('.cmp-prov-pop');
 $('cmp-body').innerHTML=deckBody(ns);
 if(wasOpen)provinceOpen(true);
 ctx.clampOpenPopups();
 patchStatsAndChart(ns);
 patchMatrix(ns);
 hydrate(ns);
}



function summary(n){
 return n.network_summary?.cn?.[ui.prov]?.[ui.carrier]?.[ui.family]?.all;
}
function cnTarget(id){
 return cnRegionCache.get(cnKey(id))?.targets.find(t=>t.carrier===ui.carrier);
}
function liveValue(n,key){
 const m=n.metrics||{},quota=n.traffic_quota,traffic=n.traffic_summary;
 switch(key){
  case 'dot':return '';
  case 'status':{
   const minutes=Math.floor(n.uptime_seconds/60);
   const uptime=n.uptime_seconds==null?ctx.seen(n):`${Math.floor(minutes/1440)}天 ${Math.floor(minutes/60)%24}时 ${minutes%60}分`;
   return `${ctx.statusLabel(n)} · ${n.status==='online'?uptime:ctx.seen(n)}`;
  }
  case 'cpu':return `CPU ${pct(m.cpu_percent)} · steal ${pct(m.cpu_steal_percent)} · iowait ${pct(m.cpu_iowait_percent)}`;
  case 'mem':{
   const used=m.memory_used_bytes,total=m.memory_total_bytes??n.hardware?.memory_bytes;
   return `${ctx.bytes(used)} / ${ctx.bytes(total)}${total&&Number.isFinite(used)?' ('+pct(100*used/total)+')':''}`;
  }
  case 'bw':return `↓ ${ctx.shortRate(m.rx_bytes_per_second)} · ↑ ${ctx.shortRate(m.tx_bytes_per_second)}`;
  case 'traffic':{
   const today=traffic?ctx.bytes((traffic.today_rx_bytes||0)+(traffic.today_tx_bytes||0)):'—';
   return `今日 ${today}${quota?' · '+ctx.bytes(quota.used_bytes)+' / '+ctx.bytes(quota.limit_bytes)+' ('+pct(quota.usage_pct)+')':''}`;
  }
  case 'lat-last':{
   const pulse=summary(n),sample=cnTarget(n.id)?.stats;
   if(Number.isFinite(pulse?.last_ms)&&(pulse.last_at??0)>=(sample?.last_at??0))return ms(pulse.last_ms);
   return ms(sample?.last_ms??pulse?.last_ms);
  }
 }
}
function liveClass(n,key){
 if(key==='dot')return 'lc-st-dot is-'+n.status;
 if(key==='status')return 'cmp-status is-'+n.status;
 return '';
}
function live(n,key){
 return `<span data-cmp-live="${key}:${n.id}" class="${liveClass(n,key)}">${ctx.liveEsc(liveValue(n,key))}</span>`;
}

// Neither event path may replace a row, a picker option or the chart.
function patchLive(latencyId){
 const ns=compareNodes();
 if(latencyId&&!state.compare.includes(latencyId))return;
 const selector=latencyId?`[data-cmp-live="lat-last:${latencyId}"]`:'[data-cmp-live]';
 for(const el of document.querySelectorAll(selector)){
  const [key,id]=el.dataset.cmpLive.split(':');
  if(key==='steal')continue;
  const n=ns.find(x=>x.id===Number(id));
  if(!n)continue;
  const text=liveValue(n,key),cls=liveClass(n,key);
  if(el.textContent!==text)el.textContent=text;
  if(el.className!==cls)el.className=cls;
 }
 if(!latencyId)matrixPatchSteal(ns);
}

function stats(n,i){
 const key=cnKey(n.id),data=cnRegionCache.get(key),error=cnError.has(key);
 const t=cnTarget(n.id),s=t?.stats||{},points=t?.points||[];
 // A cache miss is already pending during the first render, before hydration.
 const loading=!data&&!error;
 return {n,i,data,loading,error,points,avg:s.avg_ms,median:s.median_ms,p95:s.p95_ms,jitter:s.jitter_ms,loss:s.fail_rate,
  noV6:!loading&&ui.family==='ipv6'&&ctx.nodeLacksIpv6(n)&&!points.length};
}
function statCard(rows){
 const ranked=rows.filter(r=>Number.isFinite(r.median)).sort((a,b)=>a.median-b.median);
 const [first,second]=ranked;
 const winner=second&&first.median<second.median?first:null;
 let verdict='';
 if(first){
  const lead=winner?`，比 ${esc(second.n.name)} 快 <b>${ms(second.median-first.median)}</b>`:'';
  const label=winner?'中位延迟最低':second?'并列最低中位延迟':'中位延迟';
  const names=ranked.filter(r=>r.median===first.median).map(r=>esc(r.n.name)).join('、');
  const zeroLoss=(!second||winner)&&first.loss===0;
  verdict=`<div class="cmp-verdict">✓ <b>${names}</b> ${label}（<b>${ms(first.median)}</b>）${lead}${zeroLoss?' · 零丢包':''}</div>`;
 }
 return `<section class="card live-card cmp-stat-card">
  <div class="cmp-section-head"><div><h3>延迟对比</h3><small>${esc(ui.prov)} · ${esc(ui.carrier)} · ${ui.family.toUpperCase()} · ${ranges[ui.range]}</small></div></div>
  ${verdict}
  <div class="cmp-stat-scroll"><table class="cmp-stat-tbl">
   <thead><tr>${['节点','平均','中位','P95','抖动','丢包','最新'].map(label=>`<th scope="col">${label}</th>`).join('')}</tr></thead>
   <tbody>${rows.map(r=>`<tr><th scope="row">${swatch(r.i)}${esc(r.n.name)}${r===winner?'<span class="cmp-win-badge">最低延迟</span>':''}</th>
    ${r.loading?'<td>…</td>'.repeat(6):r.noV6?'<td colspan="6" class="cmp-muted">无公网 IPv6</td>':`<td>${ms(r.avg)}</td><td>${ms(r.median)}</td><td>${ms(r.p95)}</td><td>${ms(r.jitter)}</td>
    <td class="${r.loss>=1?'is-loss':''}">${pct(r.loss)}</td><td>${live(r.n,'lat-last')}</td>`}</tr>`).join('')}</tbody>
  </table></div>
 </section>`;
}



const compactChart=matchMedia('(max-width: 680px)');
function timeLabel(at,span){
 const d=new Date(at*1000);
 const pad=x=>String(x).padStart(2,'0');
 const date=`${pad(d.getMonth()+1)}/${pad(d.getDate())}`;
 const time=`${pad(d.getHours())}:${pad(d.getMinutes())}`;
 return span>86400?date:span?time:`${date} ${time}:${pad(d.getSeconds())}`;
}
function chartCard(rows){
 const narrow=compactChart.matches;
 const width=narrow?560:860,height=narrow?220:240;
 const left=narrow?60:78,right=width-24,top=36,bottom=height-31;
 const loss=ui.metric==='loss';
 const sources=rows.map(r=>r.data);
 const end=Math.max(...sources.map(s=>s?.now||0))||Math.floor(Date.now()/1000);
 const span=sources.find(s=>s?.window_seconds)?.window_seconds||({live:7200,'4h':14400,'24h':86400,'7d':604800,'30d':2592000})[ui.range];
 const start=end-span;
 const x=at=>left+(at-start)/span*(right-left);
 const series=rows.filter(r=>!ui.hidden.has(r.n.id)).map(({i,n,points})=>{
  const samples=points.filter(p=>p.at>=start&&p.at<=end);
  const raw=samples.filter(p=>loss||Number.isFinite(p.rtt_ms)).map(p=>({at:p.at,rtt:loss?obs.lossOf(p):p.rtt_ms}));
  const drawn=obs.cutPeakValues(raw,ui.smooth);
  return {i,n,samples,raw,drawn};
 });
 const max=series.reduce((m,s)=>s.drawn.reduce((v,d)=>Math.max(v,d),m),0);
 const limit=loss?obs.lossAxisTop(max):obs.niceAxisTop(max);
 const y=v=>bottom-v/limit*(bottom-top);
 chartModel={series,start,span,x,y,loss,left,right,width};
 const svg=[];
 const steps=narrow?3:6;
 const label=(px,py,anchor,text)=>`<text class="cmp-axis" x="${px}" y="${py}" text-anchor="${anchor}" font-size="${narrow?13:11}">${text}</text>`;
 for(let j=0;j<=4;j++){
  const v=j*limit/4,py=y(v);
  svg.push(`<line class="cmp-grid" x1="${left}" x2="${right}" y1="${py}" y2="${py}"/>`);
  svg.push(label(left-8,py+4,'end',Number(v.toFixed(2))+(loss?'%':'')));
 }
 for(let j=0;j<=steps;j++){
  const at=start+span*j/steps;
  svg.push(label(x(at),height-9,j===0?'start':j===steps?'end':'middle',timeLabel(at,span)));
 }
 for(const [index,{i,samples,raw,drawn}] of series.entries()){
  const strip=5+index*6;
  const losses=samples.filter(p=>obs.lossOf(p)>0).map(p=>`M${x(p.at).toFixed(2)},${strip}v4`).join('');
  svg.push(`<g class="cmp-slot-${i}">
   <line x1="${left}" x2="${right}" y1="${strip+2}" y2="${strip+2}" stroke="currentColor" stroke-width="3" opacity=".15"/>
   <path d="${losses}" stroke="#ef4444" stroke-width="2"/>
  </g>`);
  if(!raw.length)continue;
  const coords=raw.map((p,k)=>`${x(p.at).toFixed(2)},${y(drawn[k]).toFixed(2)}`).join(' ');
  svg.push(`<defs><linearGradient id="cmp-fill-${i}" class="cmp-slot-${i}" x1="0" y1="0" x2="0" y2="1">
   <stop offset="0" stop-color="currentColor" stop-opacity=".17"/><stop offset="1" stop-color="currentColor" stop-opacity=".01"/>
   </linearGradient></defs><g class="cmp-slot-${i}">
   <polygon points="${x(raw[0].at)},${bottom} ${coords} ${x(raw.at(-1).at)},${bottom}" fill="url(#cmp-fill-${i})"/>
   <polyline points="${coords}" fill="none" stroke="currentColor" stroke-width="2"/>
   <circle cx="${x(raw.at(-1).at)}" cy="${y(drawn.at(-1))}" r="3" fill="currentColor"/></g>`);
 }
 const failed=rows.some(r=>r.error);
 if(!series.some(s=>s.raw.length)){
  const message=!series.length?'点击图例显示曲线':rows.some(r=>r.loading)?'正在加载延迟趋势…':
   failed?'延迟趋势加载失败':rows.every(r=>r.noV6)?'所选节点均无公网 IPv6':'当前范围暂无样本';
  svg.push(`<text class="cmp-chart-message" x="${(left+right)/2}" y="${(top+bottom)/2}" text-anchor="middle">${message}</text>`);
 }
 return `<section class="card live-card cmp-chart-card">
  <div class="cmp-section-head"><div><h3>延迟趋势</h3><small>${esc(ui.prov)}${esc(ui.carrier)} · 多节点同轴叠加对比（悬停查看同一时刻读数）</small></div>
   <div class="cmp-tools">${failed?'<button type="button" class="btn sm" data-cmp-retry>重新加载</button>':''}
    ${segment('metric','趋势指标',{latency:'延迟',loss:'丢包率'})}
    <button type="button" class="btn sm ${ui.smooth?'on':''}" data-cmp-smooth aria-pressed="${ui.smooth}">削峰平滑</button>
   </div>
  </div>
  <div class="cmp-chart-wrap">
   <svg id="cmp-chart-svg" viewBox="0 0 ${width} ${height}" role="img" aria-label="${loss?'丢包率 (%)':'延迟 (ms)'}趋势，顶部红色标记表示丢包">
    ${svg.join('')}<line id="cmp-crosshair" visibility="hidden" y1="2" y2="${bottom}"/><g id="cmp-hover-dots"></g>
   </svg>
   <div class="cmp-chart-tip" id="cmp-chart-tip" hidden></div>
  </div>
  <div class="cmp-legend">${rows.map(({n,i})=>`<button type="button" data-cmp-series-toggle="${n.id}" aria-pressed="${!ui.hidden.has(n.id)}" class="cmp-slot-${i}">${swatch(i)}${esc(n.name)}</button>`).join('')}</div>
 </section>`;
}

function nearestIndex(raw,at){
 let lo=0,hi=raw.length;
 while(lo<hi){
  const mid=(lo+hi)>>1;
  if(raw[mid].at<at)lo=mid+1;
  else hi=mid;
 }
 if(lo&&(lo===raw.length||at-raw[lo-1].at<raw[lo].at-at))lo--;
 return lo;
}
function hover(clientX){
 const svg=$('cmp-chart-svg'),tip=$('cmp-chart-tip');
 if(!svg||!chartModel)return;
 const {series,start,span,x,y,loss,left,right,width}=chartModel;
 const box=svg.getBoundingClientRect();
 if(!box.width||!series.length)return;
 chartModel.clientX=clientX;
 const ctm=svg.getScreenCTM?.();
 const point=ctm&&svg.createSVGPoint?.();
 if(point)point.x=clientX;
 const localX=point?point.matrixTransform(ctm.inverse()).x:(clientX-box.left)*width/box.width;
 const px=Math.max(left,Math.min(right,localX));
 const at=start+(px-left)/(right-left)*span;
 const dots=[],readings=[];
 for(const s of series){
  const index=nearestIndex(s.raw,at),p=s.raw[index];
  // Do not present a distant sample as a measurement at the cursor.
  const close=p&&Math.abs(p.at-at)<=Math.max(60,s.n.cn_probe_interval,span/120);
  if(close)dots.push(`<circle class="cmp-slot-${s.i}" cx="${x(p.at)}" cy="${y(s.drawn[index])}" r="4" stroke="white" stroke-width="1.5" fill="currentColor"/>`);
  readings.push({s,value:close?p.rtt:null});
 }
 const line=$('cmp-crosshair');
 line.setAttribute('x1',px);
 line.setAttribute('x2',px);
 line.setAttribute('visibility','visible');
 $('cmp-hover-dots').innerHTML=dots.join('');
 readings.sort((a,b)=>(a.value??Infinity)-(b.value??Infinity));
 tip.innerHTML=`<b>${timeLabel(at)}</b>`+readings.map(({s,value})=>`<div>${swatch(s.i)}<span>${esc(s.n.name)}</span><strong>${loss?pct(value):ms(value)}</strong></div>`).join('');
 tip.hidden=false;
 const wrap=svg.parentElement.getBoundingClientRect(),w=tip.offsetWidth;
 if(point)point.x=px;
 const pos=(point?point.matrixTransform(ctm).x:box.left+px*box.width/width)-wrap.left;
 const tipLeft=Math.max(0,Math.min(wrap.width-w,pos+w+14>wrap.width?pos-w-12:pos+12));
 ctx.positionLiveElement(tip,{left:tipLeft+'px',top:'8px'});
}
function clearHover(){
 if(chartModel)delete chartModel.clientX;
 if($('cmp-chart-tip'))$('cmp-chart-tip').hidden=true;
 $('cmp-crosshair')?.setAttribute('visibility','hidden');
 $('cmp-hover-dots')?.replaceChildren();
}


function matrixBest(values, direction) {
  const valid = values.filter(Number.isFinite);
  if (valid.length < 2 || Math.min(...valid) === Math.max(...valid)) return null;
  return direction === 'min' ? Math.min(...valid) : Math.max(...valid);
}

function matrixStealText(n) {
  return `${pct(n.metrics?.cpu_steal_percent)} / ${pct(n.metrics?.cpu_iowait_percent)}`;
}

function matrixPatchSteal(ns) {
  const targets = document.querySelectorAll('#cmp-matrix-slot [data-cmp-live^="steal:"]');
  if (!targets.length) return;
  const best = matrixBest(ns.map(n => n.metrics?.cpu_steal_percent), 'min');
  for (const el of targets) {
    const n = ns.find(node => el.dataset.cmpLive === `steal:${node.id}`);
    if (!n) continue;
    const wins = best !== null && n.metrics?.cpu_steal_percent === best;
    const value = el.querySelector('strong'), next = matrixStealText(n);
    if (value.textContent !== next) value.textContent = next;
    value.classList.toggle('cmp-val-best', wins);
    el.querySelector('i').classList.toggle('cmp-win-dot', wins);
  }
}

function matrix(ns) {
  const {family, prov, carrier, sec} = ui;
  const columns = ns.length + 1;
  const data = ns.map(n => details(n));
  const rows = [];
  const missing = '<span class="cmp-muted">—</span>';
  const pill = (label, tone = 'is-muted') => `<span class="cmp-pill ${tone}">${esc(label)}</span>`;
  const fmt = (v, digits = 0) => Number.isFinite(v)
    ? v.toLocaleString('en-US', {minimumFractionDigits: digits, maximumFractionDigits: digits}) : '—';
  const section = label => rows.push(`<tr class="cmp-sec-row"><th colspan="${columns}"><span>${esc(label)}</span></th></tr>`);
  const empty = label => rows.push(`<tr><td class="cmp-muted" colspan="${columns}">${esc(label)}</td></tr>`);

  // Row labels and cell contents can include flags and pills. Escape text at its source.
  function row(label, render, direction, score) {
    const scores = direction ? ns.map(score) : [];
    const best = matrixBest(scores, direction);
    const cells = ns.map((n, i) => {
      const html = render(n, i) || missing;
      const winner = best !== null && scores[i] === best;
      return `<td>${winner ? `<i class="cmp-win-dot" aria-hidden="true"></i><strong class="cmp-val-best">${html}</strong>` : html}</td>`;
    });
    rows.push(`<tr><th scope="row">${label}</th>${cells.join('')}</tr>`);
  }

  function specs() {
    const cores = n => n.hardware?.vcpu ?? Number(n.specs?.match(/(\d+)\s*(?:v?cpu|核|c\b)/i)?.[1]);
    section('基本配置与实时遥测');
    row('商家 / 分组', n => [esc(n.provider), n.group_name && pill(n.group_name)].filter(Boolean).join(' '));
    row('地区', n => esc(ctx.displayLocation(n)));
    row('账单价格', n => esc(ctx.liveText(n.price)), 'min', n => ctx.livePriceMonthlyCny(n.price));
    row('系统环境', n => esc(n.os || '未采集'));
    row('处理器型号', n => esc(n.hardware?.cpu_model || n.specs?.split('·')[0].trim() || '未采集'));
    row('CPU 核心', n => cores(n) ? `${fmt(cores(n))} vCPU` : '', 'max', cores);
    row('内存容量', n => esc(ctx.shortMemSpec(n)), 'max', n => n.hardware?.memory_bytes ?? n.metrics?.memory_total_bytes);
    row('存储容量', n => esc(ctx.shortDiskSpec(n)), 'max', n => n.hardware?.root_disk_bytes ?? n.metrics?.root_disk_total_bytes);
    row('网络协议栈', n => {
      if (ctx.nodeLacksIpv6(n)) return pill('纯 IPv4');
      const dual = n.ipv6_egress === true || Object.values(n.network_summary?.cn || {}).some(cars =>
        Object.values(cars).some(c => Number.isFinite(c.ipv6?.all?.median_ms)));
      return dual ? `${pill('IPv4', 'is-ok')} ${pill('IPv6', 'is-ok')} 公网双栈` : `${pill('IPv4')} ${pill('IPv6 未确认')}`;
    });
    for (const [label, key] of [['在线状态','status'],['实时 CPU / 争抢','cpu'],['实时内存占用','mem'],['实时网络吞吐','bw'],['流量统计','traffic']]) {
      row(label, n => live(n, key));
    }
  }

  function report(kind, i) {
    const summaries = ns[i].reports_summary?.[kind];
    const entries = data[i].reports?.reports?.filter(r => r.kind === kind) || [];
    const find = f => entries.find(r => r.family === f)?.data || summaries?.[f];
    const match = find(family);
    if (match || kind !== 'ipquality') return match || {};
    const fallback = family === 'ipv6' ? 'ipv4' : 'ipv6';
    const other = find(fallback);
    return other ? {...other, fallback} : {};
  }

  function network() {
    section('线路与网络连通');
    for (const car of ['电信', '联通', '移动']) {
      const routes = ns.map(n => {
        const label = n.network_summary?.cn?.[prov]?.[car]?.[family]?.route_label;
        const rank = /CN2\s*GIA|CTGGIA|CTGNet|9929|CMIN2|CUII/i.test(label) ? 3
          : /CUG|CN2\s*GT/i.test(label) ? 2 : /163|4837|CMI|CMNET/i.test(label) ? 1 : null;
        return {label, rank};
      });
      row(`${esc(prov)} ${car}回程`, (_, i) => {
        const {label, rank} = routes[i];
        return label && pill(label, ['is-muted','is-standard','is-quality','is-premium'][rank || 0]);
      }, 'max', (_, i) => routes[i].rank);
    }
    const bgp = ns.map((_, i) => report('bgp', i));
    row('BGP 自治系统', (_, i) => {
      const b = bgp[i], states = Object.values(b.rpki || {});
      const rpki = !states.length ? '' : states.every(v => v === 'valid') ? pill('RPKI 有效', 'is-ok')
        : states.some(v => /^invalid/.test(v)) ? pill('RPKI 无效', 'is-bad') : pill('RPKI 未知');
      const count = b.paths?.length ?? b.path_count;
      return [(b.origins || []).map(a => `AS${esc(a)}`).join(' / '), rpki, Number.isFinite(count) && `${count} 条公开路径`].filter(Boolean).join(' ');
    });
    row('主要上游 / 骨干', (_, i) => {
      const b = bgp[i];
      const transit = new Set([...(b.top_asns || []).map(x => x.asn), ...(b.paths || []).flatMap(p => p.as_path || [])]);
      const names = [...transit].filter(a => Number.isInteger(a) && !b.origins?.includes(a))
        .map(a => ctx.KNOWN_ASNS[a]?.[0]).filter(Boolean);
      return names.slice(0, 5).map(esc).join(' · ');
    });
    row('IP 封锁检测', n => n.block_summary?.map(s => pill(`v${s.family} ${ctx.blockShortLabel(s)}`, ctx.blockTone(s.kind))).join(' '));
  }

  function speeds(direction) {
    const upload = direction === 'return';
    section(upload ? '回程测速 · 单线程上传 (Mbps)' : '去程测速 · 单线程下载 (Mbps)');
    const targets = new Set();
    const samples = data.map(({speedtests}) => {
      for (const t of speedtests?.targets || []) targets.add(t);
      const items = speedtests?.rounds?.findLast(round => round[direction]?.length)?.[direction] || [];
      for (const item of items) targets.add(item.target);
      return new Map(items.map(item => [item.target, item]));
    });
    if (!samples.some(m => m.size)) return empty(`暂无单线程${upload ? '回程' : '去程'}测速样本`);
    for (const name of targets) {
      const hits = samples.map(m => m.get(name));
      const max = Math.max(1, ...hits.flatMap(s => [s?.max_mbps, s?.avg_mbps, ...(s?.per_sec || [])]).filter(Number.isFinite));
      row(esc(name), (_, i) => {
        const s = hits[i];
        if (s?.status === 'failed') return pill('失败', 'is-bad');
        if (!Number.isFinite(s?.avg_mbps)) return '';
        const title = `峰值 ${fmt(s.max_mbps, 1)} Mbps · TCP RTT ${fmt(s.tcp_rtt_ms, 1)} ms · 重传 ${fmt(s.retrans_pkt)} 次`;
        const bars = Array.from({length: 10}, (_, j) => {
          const value = s.per_sec?.[j];
          const h = Number.isFinite(value) && value > 0 ? Math.max(1, Math.round(value / max * 18)) : 0;
          return `<rect class="cmp-spd-bg" x="${j * 11}" y="0" width="9" height="18" rx="1.5"/>
            <rect class="cmp-spd-fg" x="${j * 11}" y="${18 - h}" width="9" height="${h}" rx="1.5"/>`;
        });
        return `<span class="cmp-spd-cell" title="${title}"><span class="cmp-spd-val">${fmt(s.avg_mbps, 1)} <small>Mbps</small></span>
          <svg class="cmp-spd-svg" viewBox="0 0 110 18" aria-hidden="true">${bars.join('')}</svg></span>`;
      }, 'max', (_, i) => hits[i]?.status === 'ok' ? hits[i].avg_mbps : null);
    }
  }

  function benchmarks() {
    section('性能基准跑分');
    const latest = data.map(d => d.benchmarks?.latest || {});
    for (const [key, name] of [['geekbench6','Geekbench 6'],['geekbench5','Geekbench 5'],['sysbench','Sysbench CPU']]) {
      if (key !== 'sysbench' && !latest.some(l => l[key])) continue;
      const dec = key === 'sysbench' ? 1 : 0;
      row(`${name} (单核 / 多核)`, (_, i) => {
        const b = latest[i][key];
        return b && `${fmt(b.single, dec)} / ${fmt(b.multi, dec)}`;
      }, 'max', (_, i) => latest[i][key]?.multi ?? latest[i][key]?.single);
    }
    row('内存带宽 (读 / 写)', (_, i) => {
      const m = latest[i].memory;
      return m && `读 ${fmt(m.read_mibs)} / 写 ${fmt(m.write_mibs)} MiB/s`;
    }, 'max', (_, i) => {
      const m = latest[i].memory;
      return Number.isFinite(m?.read_mibs) && Number.isFinite(m.write_mibs) ? m.read_mibs + m.write_mibs : null;
    });
    for (const [label, unit, key, dec] of [['IOPS','IOPS','iops',0],['吞吐','MB/s','mbs',1]]) {
      row(`磁盘 4K 随机${label === 'IOPS' ? ' ' : ''}${label}`, (_, i) => {
        const d = latest[i].disk?.['4k'];
        return d && `读 ${fmt(d[`read_${key}`], dec)} / 写 ${fmt(d[`write_${key}`], dec)} ${unit} · 总 ${fmt(d[`total_${key}`], dec)} ${unit}`;
      }, 'max', (_, i) => latest[i].disk?.['4k']?.[`total_${key}`]);
    }
    const best = matrixBest(ns.map(n => n.metrics?.cpu_steal_percent), 'min');
    row('CPU Steal / iowait', n => {
      const wins = best !== null && n.metrics?.cpu_steal_percent === best;
      return `<span data-cmp-live="steal:${n.id}"><i class="${wins ? 'cmp-win-dot' : ''}" aria-hidden="true"></i><strong class="${wins ? 'cmp-val-best' : ''}">${matrixStealText(n)}</strong></span>`;
    });
  }

  function quality() {
    section('IP 质量与流媒体解锁');
    const reports = ns.map((_, i) => report('ipquality', i));
    row('IP 类型与归属', (_, i) => {
      const d = reports[i], info = d.info || d;
      const native = info.country && info.registered_country && (
        info.country === info.registered_country ? pill('原生 IP', 'is-ok') : pill('广播 IP', 'is-warn'));
      const type = ctx.ipqTypeZh(info.ip_type || Object.values(d.usage_types || {})[0]);
      return [native, type && pill(type), info.asn && `AS${esc(info.asn)}`, esc(info.country),
        d.fallback && pill(d.fallback.toUpperCase())].filter(Boolean).join(' ');
    });
    const risk = reports.map(d => {
      const scores = Object.values(d.scores || {}).map(ctx.ipqNormalizeScore).filter(Number.isFinite);
      if (!scores.length) return null;
      const high = Math.max(...scores);
      const badge = high <= 10 ? pill('极低风险', 'is-ok') : high <= 25 ? pill('低风险', 'is-ok')
        : high <= 60 ? pill('中等风险', 'is-warn') : pill('高风险', 'is-bad');
      return {badge, mean: scores.reduce((a, b) => a + b, 0) / scores.length};
    });
    row('风控综合评估', (_, i) => risk[i] && `${risk[i].badge} 均分 ${fmt(risk[i].mean, 1)}`, 'min', (_, i) => risk[i]?.mean);
    row('DNSBL 黑名单', (_, i) => {
      const b = reports[i].dns_blacklist;
      if (!Number.isFinite(b?.Blacklisted)) return '';
      return pill(`${b.Blacklisted ? '命中' : '洁净'} ${b.Blacklisted} / ${fmt(b.Total)}`, b.Blacklisted ? 'is-bad' : 'is-ok');
    }, 'min', (_, i) => reports[i].dns_blacklist?.Blacklisted);
    row('TCP 25 邮局端口', (_, i) => {
      const open = reports[i].mail?.Port25;
      return typeof open === 'boolean' && (open ? pill('开放', 'is-ok') : pill('阻断', 'is-bad'));
    });
    const services = [
      ['TikTok'], ['DisneyPlus', 'Disney+'], ['Netflix'], ['YouTube'], ['AmazonPrimeVideo', 'Prime Video'],
      ['Spotify'], ['Reddit'], ['ChatGPT'], ['Claude'], ['Gemini'], ['GoogleSearch', 'Google Search'],
    ];
    const local = new Map();
    for (const d of reports) {
      for (const [key, item] of Object.entries(d.local_media || {})) local.set(key, item.name || key);
    }
    function unlock(v) {
      if (!v?.status) return '';
      const [label, tone] = ctx.ipqMediaDisplay(v.status);
      const badge = pill(label, {good:'is-ok', warn:'is-warn', bad:'is-bad'}[tone]);
      return [badge, v.country && `[${esc(v.country)}]`, esc(ctx.ipqMediaTypeZh(v.type))].filter(Boolean).join(' ');
    }
    for (const [key, label = key] of services) {
      row(label, (_, i) => {
        const media = reports[i].media;
        return unlock(media?.[key] || (key === 'YouTube' && media?.Youtube));
      });
    }
    for (const [key, label] of local) row(esc(label), (_, i) => unlock(reports[i].local_media?.[key]));
  }

  function latencyRow(label, stats, allowLast = false) {
    const values = stats.map(s => s?.median_ms ?? (allowLast ? s?.last_ms : null));
    row(label, (_, i) => {
      const loss = stats[i]?.fail_rate;
      const ms = Number.isFinite(values[i]) ? `${values[i].toFixed(1)} ms` : '';
      return loss >= 1 ? `${ms} ${pill(`丢包 ${fmt(loss, 1)}%`, 'is-bad')}` : ms;
    }, 'min', (_, i) => values[i]);
  }

  function domestic() {
    section('国内主要地区延迟');
    const cn = ns.map(n => n.network_summary?.cn || {});
    const regions = new Set([...(prov ? [prov] : []), ...(state.cnDisplayProvinces || []), ...cn.flatMap(Object.keys)]);
    let count = 0;
    for (const region of regions) {
      const statsFor = car => cn.map(node => node[region]?.[car]?.[family]?.all);
      const carriers = [...new Set([carrier, '电信', '联通', '移动', '教育网'])];
      const choices = carriers.map(car => {
        const stats = statsFor(car);
        return {car, stats, size: stats.filter(s => Number.isFinite(s?.median_ms ?? s?.last_ms ?? s?.fail_rate)).length};
      }).filter(c => c.size);
      if (!choices.length) continue;
      // Never compare different carriers across nodes within a single row.
      const selected = choices.find(c => c.car === carrier) || choices.sort((a, b) => b.size - a.size)[0];
      latencyRow(`${flag('CN')} ${esc(region)} (${esc(selected.car)})`, selected.stats, true);
      if (++count === 10) break;
    }
    if (!count) empty('暂无国内延迟样本');
  }

  function international(key) {
    const aws = key === 'aws';
    const label = aws ? 'AWS 全球区域延迟' : '国际服务与网站延迟';
    const open = !ui.folded.has(key);
    const fold = `<button type="button" class="cmp-fold" data-cmp-fold="${key}" aria-expanded="${open}">${label} ${open ? '▾' : '▸'}</button>`;
    const filters = new Set(['all']), targets = new Map();
    if (open) data.forEach(({intl}, i) => {
      for (const [group, items] of Object.entries(intl?.intl_groups || {})) {
        if ((group === 'AWS') !== aws) continue;
        for (const item of items) {
          const filter = aws ? item.country : group;
          if (filter) filters.add(filter);
          const id = item.target_id ?? `${group}/${item.name}`;
          if (!targets.has(id)) targets.set(id, {item, filter, stats: []});
          targets.get(id).stats[i] = item.stats;
        }
      }
    });
    const selected = aws ? ui.awsFilter : ui.intlGroup;
    const current = filters.has(selected) ? selected : 'all';
    const attr = aws ? 'data-cmp-aws-filter' : 'data-cmp-intl-group';
    const chips = [...filters].map(value => {
      const text = value === 'all' ? '全部' : `${aws ? flag(value) : ''}${esc(value)}`;
      return `<button type="button" ${attr}="${esc(value)}" class="${current === value ? 'on' : ''}" aria-pressed="${current === value}">${text}</button>`;
    });
    rows.push(`<tr class="cmp-sub-row"><th colspan="${columns}">${fold}${open ? `<div class="cmp-filters">${chips.join('')}</div>` : ''}</th></tr>`);
    if (!open) return;
    if (!targets.size) return empty('暂无延迟样本');
    for (const {item, filter, stats} of targets.values()) {
      if (current !== 'all' && current !== filter) continue;
      latencyRow(`${item.country ? flag(item.country) : ''} ${esc(item.name)}`, stats);
    }
  }

  const hasCn = anyCompareCn(ns);
  const hasGlobal = hasCn || Boolean(state.intlEnabled);
  if (!hasGlobal && ui.sec === 'global') {
    ui.sec = 'all';
    sec = 'all';
  }
  if (sec === 'all' || sec === 'specs') specs();
  if (sec === 'all' || sec === 'net') {
    network();
    speeds('return');
    speeds('outbound');
  }
  if (sec === 'all' || sec === 'bench') benchmarks();
  if (sec === 'all' || sec === 'ipq') quality();
  if (hasGlobal && (sec === 'all' || sec === 'global')) {
    if (hasCn) domestic();
    if (state.intlEnabled) {
      section('国际延迟与全球云区域');
      international('intl');
      international('aws');
    }
  }

  const tabs = hasGlobal
    ? {all:'全部', specs:'规格与实时', net:'线路与测速', bench:'跑分', ipq:'解锁与质量', global:'全球延迟'}
    : {all:'全部', specs:'规格与实时', net:'线路与测速', bench:'跑分', ipq:'解锁与质量'};
  const buttons = Object.entries(tabs).map(([key, label]) =>
    `<button type="button" data-cmp-sec="${key}" class="${sec === key ? 'on' : ''}" aria-pressed="${sec === key}">${label}</button>`);
  const headings = ns.map((n, i) => `<th scope="col" class="cmp-col-head cmp-slot-${i}">
    <div class="cmp-col-title">${flag(ctx.nodeCountryCode(n))}<a href="#node/${n.id}">${esc(n.name)} <span aria-hidden="true">›</span></a>
    <button type="button" class="cmp-chip-x" data-compare="${n.id}" aria-label="移除 ${esc(n.name)}">×</button></div>
    <small>${esc([n.provider, ctx.displayLocation(n)].filter(Boolean).join(' · '))}</small></th>`);
  return `<section class="card live-card cmp-matrix-card">
    <header class="cmp-section-head"><div><h3>详细对比</h3><small>青绿圆点（<span class="cmp-accent">●</span>）代表该项量化对比中表现更优</small></div>
    <div class="cmp-tools cmp-tabs">${buttons.join('')}</div></header>
    <div class="cmp-matrix-scroll"><table class="cmp-matrix-tbl">
    <thead><tr><th scope="col">对照项目</th>${headings.join('')}</tr></thead><tbody>${rows.join('')}</tbody>
    </table></div></section>`;
}


function handleInput(target){
 if(target.id!=='cmp-search')return false;
 updateCompareSearch(target);
 return true;
}
function toggle(set,value){
 if(set.has(value))set.delete(value);
 else set.add(value);
}
function handleClick(target){
 const t=target.closest('button');
 if(state.cmpOpen&&!target.closest('.cmp-dd-wrap,[data-cmp-open],#clear-compare'))setCompareOpen(false);
 if(document.querySelector('.cmp-prov-pop')&&!target.closest('.cmp-prov-wrap'))provinceOpen(false);
 if(!t)return false;
 const d=t.dataset;
 if(t.id==='clear-compare'||d.compare!==undefined){
  ctx.changeCompare(t.id==='clear-compare'?null:Number(d.compare));
  return true;
 }
 if(!t.closest('.cmp-page'))return false;
 if(d.cmpToggle!==undefined)setCompareOpen(!state.cmpOpen);
 else if(d.cmpOpen!==undefined)setCompareOpen(true);
 else if(d.cmpClose!==undefined){
  setCompareOpen(false);
  $('cmp-add-toggle').focus({preventScroll:true});
 }else if(t.closest('.cmp-pop')){
  if(d.cmpClearQ!==undefined){
   const input=$('cmp-search');
   input.value='';
   updateCompareSearch(input);
  }else if(t.matches('[data-cmp-filter],[data-cmp-loc],[data-cmp-group]')){
   state.cmpLoc=d.cmpLoc||'';
   state.cmpGroup=d.cmpGroup||'';
   for(const chip of t.parentElement.children){
    chip.classList.toggle('is-active',chip===t);
    chip.setAttribute('aria-pressed',String(chip===t));
   }
   patchCompareOptions(true);
  }else if(d.cmpPick)ctx.changeCompare(Number(d.cmpPick));
  else if(d.cmpClear!==undefined)ctx.changeCompare(null);
 }else if(d.cmpProvToggle!==undefined)provinceOpen(t.getAttribute('aria-expanded')!=='true');
 else if(d.cmpRange||d.cmpFamily){
  if(d.cmpRange)ui.range=d.cmpRange;
  else ui.family=d.cmpFamily;
  for(const btn of t.parentElement.children){
   btn.classList.toggle('on',btn===t);
   btn.setAttribute('aria-pressed',String(btn===t));
  }
  const ns=compareNodes();
  patchStatsAndChart(ns);
  if(d.cmpRange)hydrateLatency(ns);
  else{
   patchMatrix(ns);
   hydrate(ns);
  }
 }else if(d.cmpProv||d.cmpPickProv||d.cmpCarrier){
  ui.manualScope=true;
  if(d.cmpCarrier)ui.carrier=d.cmpCarrier;
  else ui.prov=d.cmpProv||d.cmpPickProv;
  const ns=compareNodes();
  document.querySelector('.cmp-scope-bar').outerHTML=scopeBar(ns);
  patchStatsAndChart(ns);
  patchMatrix(ns);
  if(!d.cmpCarrier||ns.some(n=>!fresh(cnRegionCache.get(cnKey(n.id)))))hydrateLatency(ns);
 }else if(d.cmpRetry!==undefined){
  hydrateLatency(compareNodes(),true);
 }else if(t.closest('.cmp-chart-card')){
  if(d.cmpSeriesToggle)toggle(ui.hidden,Number(d.cmpSeriesToggle));
  else if(d.cmpMetric)ui.metric=d.cmpMetric;
  else if(d.cmpSmooth!==undefined)ui.smooth=!ui.smooth;
  clearHover();
  patchChart(compareNodes().map(stats));
 }else if(t.closest('.cmp-matrix-card')){
  if(d.cmpSec)ui.sec=d.cmpSec;
  else if(d.cmpFold)toggle(ui.folded,d.cmpFold);
  else if(d.cmpIntlGroup)ui.intlGroup=d.cmpIntlGroup;
  else if(d.cmpAwsFilter)ui.awsFilter=d.cmpAwsFilter;
  patchMatrix(compareNodes());
 }else return false;
 return true;
}
function escape(){
 if(state.cmpOpen){
  setCompareOpen(false);
  $('cmp-add-toggle')?.focus({preventScroll:true});
 }else if(document.querySelector('.cmp-prov-pop')){
  provinceOpen(false);
  document.querySelector('[data-cmp-prov-toggle]').focus({preventScroll:true});
 }else if($('cmp-chart-tip')&&!$('cmp-chart-tip').hidden)clearHover();
 else return false;
 return true;
}
return {init,leave,render,refreshDetails:hydrate,refreshLatency,handleClick,handleInput,escape,hover,clearHover,patchSelection,patchLive};
})();
