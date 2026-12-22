'use strict';
/* Real observations UI: PickMyVPS-parity continuous monitor with regional latency matrix popover, cross-province pin compare (max 3), 3-mode Y-axis (全局/从0起/自适应), peak smoothing, draggable thumbnail range slider + wheel anchor zoom, pulse loss strips, 31-province China map + ranking, Intl quality bars, MTR return routes, and chained route calculator. */
(function(){
const esc=liveEsc;
const fmtShortMs=v=>isNum(v)?`${v.toFixed(1)}ms`:'—';
const fmtPct=v=>isNum(v)?`${v.toFixed(1)}%`:'—';

const CARRIER_META={
  电信:{color:'#2563eb',sw:'sw-ct'},
  联通:{color:'#b7791f',sw:'sw-cu'},
  移动:{color:'#15803d',sw:'sw-cm'},
  教育网:{color:'#7e52a0',sw:'sw-edu'},
};
const PIN_PALETTE=[
  {color:'#0e94a8',sw:'sw-pin0'},
  {color:'#7c3aed',sw:'sw-pin1'},
  {color:'#e14b86',sw:'sw-pin2'},
];
const CUSTOM_COLORS=['#e14b86','#e06c38','#c58812','#799f18','#10b981','#0ea5c6','#3b82f6','#7c3aed','#c026d3','#0f766e'];
const customColor=i=>({color:CUSTOM_COLORS[i%10],sw:`sw-c${i%10}`,cls:`c${i%10}`});
const Y_MODES=[['global','全局'],['zero','从0起'],['auto','自适应']];
const CARRIER_LIST=[...CARRIERS,'教育网'];
const LAT_RANGE_TABS=[['live','实时'],['4h','4h'],['24h','24h'],['7d','7d'],['30d','30d']];
const MAX_PINNED=3;
const MIN_ZOOM_SPAN=0.04;

const obs={
  latencyCache:new Map(),
  routeCache:new Map(),
  speedCache:new Map(),
  matrixCache:new Map(),
  menu:'',            // open popover: 'prov' | 'pin' | 'speedProv' | 'routeProv' | 'routeProto' | 'ovProv' | 'ovCustom'
  chartOptsOpen:false, // 图表选项 popover, may stay open beside the others
  latRange:'4h',
  latFamily:'ipv4',
  latSource:'auto',   // 'auto' | 'custom' | 'cn'
  customHidden:new Set(),
  cnDisplayPairs:[],  // [{name, region, carrier}] configured globally in admin
  cnHidden:new Set(),
  tempOvProv:'',      // visitor temporary province override on overview card
  tempLatProv:'',     // visitor temporary province override on latency tab
  latRegion:'',
  latCarriers:new Set(CARRIERS),
  pinned:[],          // [{region, carrier}] max 3
  ovViewByNode:new Map(), // nodeId -> {mode:'custom'|'cn', targetId:null|number|'all'}
  netMenu:'',           // active network chain dropdown ('origin:1' | 'carrier:1' | 'dest:1')
  yMode:'global',
  latMetric:'latency', // 'latency' | 'loss' (LuminaPlus 延迟 / 丢包率 tabs)
  smooth:false,       // 削峰平滑
  connectGaps:false,  // 断点连线
  showExtrema:true,   // 极值标记
  zoom:{start:0,end:1},
  sliderDrag:null,
  lastRenderCtx:null, // {activeSeries, allScopeSeries, nowTs, winSec}
  chartModel:null,
  mapCarrier:'综合',
  mapWindow:'all',
  intlGroup:'AWS',
  intlFamily:'ipv4',
  intlRoundOffset:0,
  speedDir:'return',
  speedRoundOffset:0,
  speedRegion:'全部',
  speedCarrier:'全部',
  routeDir:'return',
  routeMode:'hop',
  routeProto:'tcp',
  routeFamily:'ipv4',
  routeRegion:'',
  routeCarrier:'',
  routeChangesExpanded:false,
  routeChangesNodeId:0,
  chains:[{id:1,origin:'',carrier:'',hops:[],dest:'',destFamily:'ipv4',hopFamily:{}}],
  activeChain:1,
  nextChainId:2,
  mapOverview:false,
  pickerChain:null,
  peerProbes:new Map(),
  peerPollTimer:0,
};
const PEER_CACHE_MS=90000;
const PEER_ERR_COOLDOWN_MS=15000;
const CHAINS_STORAGE_KEY='hop.live.chains.v1';

function sanitizeSavedChains(raw){
  if(!Array.isArray(raw?.chains))return null;
  const chains=[];
  let maxId=0;
  for(const item of raw.chains.slice(0,3)){
    if(!item||typeof item!=='object')continue;
    const id=Number.isSafeInteger(item.id)&&item.id>0?item.id:maxId+1;
    if(chains.some(c=>c.id===id))continue;
    maxId=Math.max(maxId,id);
    const hops=Array.isArray(item.hops)?[...new Set(item.hops.filter(h=>Number.isSafeInteger(h)&&h>0))].slice(0,8):[];
    const dest=Number(item.dest);
    chains.push({
      id,
      origin:typeof item.origin==='string'?item.origin.trim().slice(0,16):'',
      carrier:CARRIER_LIST.includes(item.carrier)?item.carrier:'',
      hops,
      dest:Number.isSafeInteger(dest)&&dest>0&&!hops.includes(dest)?String(dest):'',
      destFamily:item.destFamily==='ipv6'?'ipv6':'ipv4',
      hopFamily:Object.fromEntries(hops.map(h=>[h,item.hopFamily?.[h]]).filter(([,f])=>f==='ipv4'||f==='ipv6')),
    });
  }
  if(!chains.length)return null;
  return {
    chains,
    activeChain:chains.some(c=>c.id===raw.activeChain)?raw.activeChain:chains[0].id,
    nextChainId:Math.max(maxId+1,Number.isSafeInteger(raw.nextChainId)?raw.nextChainId:0),
    mapOverview:Boolean(raw.mapOverview),
  };
}
function saveChains(){
  const {chains,activeChain,nextChainId,mapOverview}=obs;
  try{localStorage.setItem(CHAINS_STORAGE_KEY,JSON.stringify({chains,activeChain,nextChainId,mapOverview}));}catch{}
}
try{Object.assign(obs,sanitizeSavedChains(JSON.parse(localStorage.getItem(CHAINS_STORAGE_KEY)||'null')));}catch{}

let provinceMapPromise=null;
function ensureProvinceMap(){
  provinceMapPromise??=new Promise(resolve=>{
    const el=document.createElement('script');
    el.src=document.documentElement.dataset.provinceMap;
    el.onload=resolve;
    el.onerror=()=>{provinceMapPromise=null;resolve();};
    document.head.appendChild(el);
  });
  return provinceMapPromise;
}

function rttLevelClass(ms){
  return ms===null?'cn-lv0':ms<=50?'cn-lv1':ms<=100?'cn-lv2':ms<=150?'cn-lv3':ms<=200?'cn-lv4':ms<=250?'cn-lv5':'cn-lv6';
}
function rttColor(ms){
  return ms===null?'#eef4f1':ms<=50?'#57b894':ms<=100?'#8fd0a9':ms<=150?'#d9e38a':ms<=200?'#f2c36b':ms<=250?'#eb8d5a':'#d65b52';
}
function qualityCellClass(p){
  if(p?.status==='failed')return 'ib-fail';
  if(p?.status!=='ok'||!isNum(p.rtt_ms))return 'ib-na';
  return p.rtt_ms<=40?'ib-g1':p.rtt_ms<=100?'ib-g2':p.rtt_ms<=195?'ib-g3':p.rtt_ms<=245?'ib-g4':'ib-g5';
}
function intlFlagHtml(cc){
  const code=String(cc||'').trim().toUpperCase();
  // Slovenia is the one place in the target list that flag-assets.js has no flag for.
  if(code==='SI')return '<svg class="intl-flag" viewBox="0 0 24 16" width="18" height="12" aria-label="SI"><rect width="24" height="5.3" fill="#fff"/><rect y="5.3" width="24" height="5.4" fill="#005da4"/><rect y="10.7" width="24" height="5.3" fill="#ed1c24"/></svg>';
  return code&&(liveFlagSvg(code.toLowerCase(),'intl-flag',18,12)||`<span class="intl-cc">${esc(code)}</span>`);
}
const AWS_CONTINENT_ORDER=['亚洲','北美','欧洲','大洋洲 · 中东 · 非洲 · 南美'];

/* ---------- Fetching ---------- */
/* One request per address at a time: a pane reopened while its request is still running waits for
   that request. A failed refresh keeps the last good answer. */
const inflight=new Map();
async function cachedFetch(cache,key,url,ttl,force,unpack=data=>data){
  if(inflight.has(url))return inflight.get(url);
  const prev=cache.get(key);
  if(!force&&prev&&!prev.error&&Date.now()-prev.at<ttl)return prev;
  const good=prev?.data?prev:null;
  cache.set(key,{at:Date.now(),...good,loading:true});
  const job=(async()=>{
    try{
      const r=await fetch(url,{credentials:'same-origin',cache:'no-store',redirect:'error',headers:good?.etag?{'If-None-Match':good.etag}:{}});
      if(r.status===304&&good)cache.set(key,{...good,at:Date.now()});
      else if(!r.ok)throw Error(`HTTP ${r.status}`);
      else cache.set(key,{at:Date.now(),etag:r.headers.get('ETag')||'',data:unpack(await r.json())});
    }catch{
      cache.set(key,good||{at:Date.now(),error:true});
    }finally{
      inflight.delete(url);
    }
    return cache.get(key);
  })();
  inflight.set(url,job);
  return job;
}

const latKey=(nodeId,range,family,scope)=>`${nodeId}:${range}:${family}:${scope}`;
function unpackPoints(arr){
  if(!Array.isArray(arr))return [];
  return arr.map(p=>{
    if(!Array.isArray(p))return p;
    const [at,rtt,sent,lost]=p;
    const ok=typeof rtt==='number';
    return {at,status:ok?'ok':'failed',rtt_ms:ok?rtt:null,sent,lost,loss:sent?lost/sent*100:0};
  });
}
function unpackLatency(data){
  for(const t of [...data.cn_targets||[],...data.custom_targets||[]])t.points=unpackPoints(t.points);
  for(const it of Object.values(data.intl_groups||{}).flat()){it.points=unpackPoints(it.points);it.recent=unpackPoints(it.recent);}
  return data;
}
const fetchLatency=(nodeId,range,family,scope,force=false)=>cachedFetch(obs.latencyCache,latKey(nodeId,range,family,scope),`/api/nodes/${nodeId}/latency?range=${range}&family=${family}&scope=${scope}&fmt=v2`,30000,force,unpackLatency);
const fetchRoutes=(nodeId,force)=>cachedFetch(obs.routeCache,String(nodeId),`/api/nodes/${nodeId}/routes`,30000,force);
const fetchSpeedtests=(nodeId,family='ipv4',force=false)=>cachedFetch(obs.speedCache,`${nodeId}:${family}`,`/api/nodes/${nodeId}/speedtests?family=${family}`,20000,force);
const fetchMatrix=(force=false)=>cachedFetch(obs.matrixCache,'all','/api/network/matrix',25000,force,learnMatrixLegs);

/* ---------- Machine-to-machine legs ---------- */
const peerKey=(srcId,dstId,fam)=>`${srcId}->${dstId}:${fam}`;
// Probe times are server epoch seconds. Cache expiry uses local milliseconds.
const peerLeg=(legState,fields={})=>({state:legState,rtt_ms:null,peak_ms:null,loss_pct:null,method:'',reason:'',measuredAt:0,fetchedAt:Date.now(),...fields});
const matrixLeg=(rec,at)=>peerLeg('ready',{rtt_ms:rec.rtt_ms,peak_ms:rec.peak_ms??null,loss_pct:rec.fail_rate??null,method:rec.method||'',measuredAt:rec.last_at||Math.floor(at/1000),fetchedAt:at});

function learnMatrixLegs(matrix){
  for(const [pair,families] of Object.entries(matrix.node_to_node||{})){
    for(const [fam,rec] of Object.entries(families||{})){
      if(!isNum(rec?.rtt_ms))continue;
      const key=`${pair}:${fam}`, cur=obs.peerProbes.get(key), leg=matrixLeg(rec,Date.now());
      if(cur?.state!=='probing'&&!(cur?.measuredAt>leg.measuredAt))obs.peerProbes.set(key,leg);
    }
  }
  return matrix;
}

function ingestRealtimePeerProbes(srcId,results,measuredAt){
  if(!Number.isSafeInteger(srcId)||!Array.isArray(results))return;
  const at=measuredAt||Math.floor(Date.now()/1000);
  for(const r of results){
    if(!Number.isSafeInteger(r?.dst_id)||!['ipv4','ipv6'].includes(r.family))continue;
    const key=peerKey(srcId,r.dst_id,r.family);
    if(obs.peerProbes.get(key)?.measuredAt>at)continue;
    obs.peerProbes.set(key,peerLeg(r.status==='ok'&&isNum(r.rtt_ms)?'ready':'error',{rtt_ms:r.rtt_ms??null,loss_pct:r.loss_pct??null,method:r.method||'',reason:r.error||'',measuredAt:at}));
  }
  if(!pendingProbeKeys().length)stopPeerPoll();
}

function getPeerLeg(srcId,dstId,fam){
  const local=obs.peerProbes.get(peerKey(srcId,dstId,fam));
  if(local&&(local.state!=='error'||Date.now()-local.fetchedAt<PEER_ERR_COOLDOWN_MS))return local;
  const matrix=obs.matrixCache.get('all');
  const rec=matrix?.data?.node_to_node?.[`${srcId}->${dstId}`]?.[fam];
  return isNum(rec?.rtt_ms)?matrixLeg(rec,matrix.at):local||peerLeg('idle');
}

function stopPeerPoll(){
  clearTimeout(obs.peerPollTimer);
  obs.peerPollTimer=0;
}

/* Returns whether any leg changed. */
function applyPeerProbeMap(results){
  let changed=false;
  for(const [key,rec] of Object.entries(results||{})){
    const probing=obs.peerProbes.get(key)?.state==='probing';
    if(rec?.state==='ready'&&isNum(rec.rtt_ms)){
      obs.peerProbes.set(key,peerLeg('ready',{rtt_ms:rec.rtt_ms,loss_pct:rec.loss_pct??null,method:rec.method||'icmp',measuredAt:rec.measured_at||Math.floor(Date.now()/1000)}));
    }else if(rec?.state==='probing'&&!probing){
      obs.peerProbes.set(key,peerLeg('probing'));
    }else if(rec?.state==='error'){
      obs.peerProbes.set(key,peerLeg('error',{measuredAt:rec.measured_at||0,reason:rec.reason||'目标不可达'}));
    }else if(rec?.state==='idle'&&probing){
      obs.peerProbes.delete(key);
    }else continue;
    changed=true;
  }
  return changed;
}

const pendingProbeKeys=()=>[...obs.peerProbes].filter(([,leg])=>leg.state==='probing').map(([key])=>key).slice(0,8);

function schedulePeerPoll(){
  if(obs.peerPollTimer||!pendingProbeKeys().length)return;
  obs.peerPollTimer=setTimeout(async()=>{
    obs.peerPollTimer=0;
    const pairs=pendingProbeKeys().map(key=>key.replace('->','-').replace(':','-')).join(',');
    if(!pairs)return;
    try{
      const r=await fetch(`/api/network/probe?pairs=${encodeURIComponent(pairs)}`,{credentials:'same-origin',cache:'no-store',redirect:'error'});
      if(r.ok&&applyPeerProbeMap((await r.json()).results))rerenderNetwork();
    }catch{}
    schedulePeerPoll();
  },1000);
}

/* The machines a chain runs through, in order, and the address family of the leg into each. */
const chainNodes=chain=>[...chain.hops,chain.dest].map(nodeById).filter(Boolean);
const legFamily=(chain,n)=>n.id===Number(chain.dest)?chain.destFamily:chain.hopFamily[n.id]||'ipv4';

function needsProbe(srcId,dstId,fam){
  const cur=obs.peerProbes.get(peerKey(srcId,dstId,fam)), now=Date.now();
  if(cur?.state==='ready'&&now-(cur.measuredAt*1000||cur.fetchedAt)<PEER_CACHE_MS)return false;
  if(cur?.state==='error'&&now-cur.fetchedAt<PEER_ERR_COOLDOWN_MS)return false;
  const rec=obs.matrixCache.get('all')?.data?.node_to_node?.[`${srcId}->${dstId}`]?.[fam];
  return !isNum(rec?.rtt_ms)||Boolean(rec.live&&rec.last_at&&now-rec.last_at*1000>=PEER_CACHE_MS);
}

/* Measure the legs that have no recent result; with `forceChainId`, every leg of that chain again. */
async function syncPeerProbes(forceChainId=0){
  const batch=new Map();
  for(const chain of obs.chains){
    if(forceChainId&&chain.id!==forceChainId)continue;
    const nodes=chainNodes(chain);
    for(let i=1;i<nodes.length;i++){
      const src_id=nodes[i-1].id, dst_id=nodes[i].id, family=legFamily(chain,nodes[i]), key=peerKey(src_id,dst_id,family);
      if(obs.peerProbes.get(key)?.state==='probing'||batch.size>=8)continue;
      if(forceChainId||needsProbe(src_id,dst_id,family))batch.set(key,{src_id,dst_id,family});
    }
  }
  if(batch.size){
    const markAll=(legState,fields)=>{for(const key of batch.keys())obs.peerProbes.set(key,peerLeg(legState,fields));};
    markAll('probing');
    rerenderNetwork();
    try{
      const r=await fetch('/api/network/probe',{
        method:'POST',
        credentials:'same-origin',
        cache:'no-store',
        headers:{'Content-Type':'application/json'},
        body:JSON.stringify({pairs:[...batch.values()],force:Boolean(forceChainId)}),
      });
      if(r.ok)applyPeerProbeMap((await r.json()).results);
      else markAll('error',{reason:'探测请求失败'});
    }catch{
      markAll('error',{reason:'网络请求失败'});
    }
    rerenderNetwork();
  }
  schedulePeerPoll();
}

/* ---------- Zoom window math (matching LuminaPlus chartZoom.ts) ---------- */
const clamp=(v,lo,hi)=>Math.max(lo,Math.min(hi,v));
function clampZoom({start,end}){
  const s=clamp(start,0,1-MIN_ZOOM_SPAN), e=clamp(end,s+MIN_ZOOM_SPAN,1);
  return s<=0.002&&e>=0.998?{start:0,end:1}:{start:s,end:e};
}
const isFullZoom=()=>obs.zoom.start===0&&obs.zoom.end===1;
function zoomAtAnchor(prev,anchor,scale){
  const curSpan=prev.end-prev.start;
  const nextSpan=clamp(curSpan*scale,MIN_ZOOM_SPAN,1);
  const pivot=prev.start+curSpan*anchor;
  let s=pivot-nextSpan*anchor;
  let e=s+nextSpan;
  if(s<0){e-=s;s=0;}
  if(e>1){s-=e-1;e=1;}
  return clampZoom({start:s,end:e});
}
function resetZoom(){obs.zoom={start:0,end:1};}

/* ---------- Peak cutting & 3-mode Y-axis math (matching LuminaPlus v1.6.0) ---------- */
function cutPeakValues(pts,smooth=obs.smooth){
  if(!smooth||pts.length<3)return pts.map(p=>p.rtt);
  // Step 1: 5-point local median spike trimmer (suppresses isolated TCP retransmit spikes)
  const trimmed=pts.map((p,i)=>{
    const win=pts.slice(Math.max(0,i-2),i+3).map(q=>q.rtt).sort((a,b)=>a-b);
    const localMed=win[Math.floor(win.length/2)];
    return p.rtt>localMed*1.6&&p.rtt-localMed>35?localMed:p.rtt;
  });
  // Step 2: gentle 3-point weighted smooth (0.25, 0.5, 0.25)
  return trimmed.map((v,i)=>i===0||i===trimmed.length-1?v:trimmed[i-1]*0.25+v*0.5+trimmed[i+1]*0.25);
}

/* LuminaPlus PingChart parity: nice axis top, loss tiers, uPlot-like splits */
const NICE_AXIS_STEPS=[10,12,15,20,25,30,40,50,60,80,100];
function niceAxisTop(max){
  const target=Math.max(max*1.04,20);
  const unit=10**Math.floor(Math.log10(target))/10;
  return NICE_AXIS_STEPS.find(s=>s*unit>=target)*unit;
}
const lossAxisTop=max=>[5,10,25,50].find(t=>max<=t)??100;
function axisSplits(lo,hi){
  const raw=(hi-lo)/5;
  const mag=10**Math.floor(Math.log10(raw));
  const step=[1,2,2.5,5,10].find(k=>k*mag>=raw-1e-9)*mag;
  const out=[];
  for(let v=Math.ceil(lo/step-1e-9)*step;v<=hi+1e-9;v+=step)out.push(Math.round(v*1000)/1000);
  return out;
}
const lossOf=p=>isNum(p.loss)?clamp(p.loss,0,100):p.status==='ok'?0:100;
const lossTone=pct=>pct<=1?'lt-1':pct<=3?'lt-2':pct<=5?'lt-3':pct<=10?'lt-4':'lt-5';
const isOkPoint=p=>p.status==='ok'&&typeof p.rtt_ms==='number';

/* The latency drawn at each time, after optional peak cutting. */
function computeSeriesDrawnMap(series,fullStart,fullEnd){
  const rawOk=series.points.filter(p=>p.at>=fullStart&&p.at<=fullEnd&&isOkPoint(p)).map(p=>({at:p.at,rtt:p.rtt_ms}));
  const drawn=cutPeakValues(rawOk);
  return new Map(rawOk.map((p,i)=>[p.at,drawn[i]]));
}

function seriesValue(p,dm,metric){
  if(metric==='loss')return lossOf(p);
  return isOkPoint(p)?dm.get(p.at)??p.rtt_ms:null;
}

function medianStep(times){
  const d=times.slice(1).map((t,i)=>t-times[i]).filter(x=>x>0).sort((a,b)=>a-b);
  return d.length?d[Math.floor(d.length/2)]:60;
}

const inRange=(p,from,to)=>p.at>=from&&p.at<=to;
function buildMainChartSvg(activeSeries,allScopeSeries,nowTs,winSec,emptyMsg='这段时间没有数据。'){
  const metric=obs.latMetric;
  const fullEnd=nowTs, fullStart=nowTs-winSec;
  const viewStart=fullStart+winSec*obs.zoom.start;
  const viewEnd=fullStart+winSec*obs.zoom.end;
  const viewSpan=Math.max(1,viewEnd-viewStart);

  if(!activeSeries.some(s=>s.points.some(p=>inRange(p,fullStart,fullEnd)&&(metric==='loss'||isOkPoint(p))))){
    obs.chartModel=null;
    return emptyMsg.html||`<div class="mon-chart-empty">${esc(emptyMsg)}</div>`;
  }
  const drawnMaps=new Map(allScopeSeries.map(s=>[s.key,computeSeriesDrawnMap(s,fullStart,fullEnd)]));

  // Loss band (LuminaPlus default "色带"): one row per visible line above the plot.
  const n=activeSeries.length;
  const showBand=metric==='latency';
  const bandH=showBand?Math.min(84,12+n*5+(n-1)*3):0;
  const rowH=showBand?clamp((84-12-(n-1)*3)/n,2,5):0;
  const w=820,l=56,r=14,b=24,t=10+bandH,h=t+176+b,usableW=w-l-r,usableH=h-t-b;

  const valuesOf=(list,from,to)=>list.flatMap(s=>s.points.filter(p=>inRange(p,from,to)).map(p=>seriesValue(p,drawnMaps.get(s.key),metric)).filter(v=>v!==null));
  let lo=0, hi=100;
  if(metric==='loss'||obs.yMode==='global'){
    const top=Math.max(0,...valuesOf(allScopeSeries,fullStart,fullEnd));
    hi=metric==='loss'?lossAxisTop(top):niceAxisTop(top);
  }else{
    const vals=valuesOf(activeSeries,viewStart,viewEnd);
    if(vals.length){
      const mx=Math.max(...vals), mn=Math.min(...vals);
      const pad=mn===mx?Math.max(5,mn*0.1):Math.max(5,(mx-mn)*0.12);
      lo=obs.yMode==='zero'?0:Math.max(0,mn-pad);
      hi=obs.yMode==='zero'?Math.max(mx*1.04,1):mx+pad;
    }
  }
  const fx=ep=>l+(ep-viewStart)*usableW/viewSpan;
  const fy=v=>t+usableH-(clamp(v,lo,hi)-lo)*usableH/Math.max(1e-6,hi-lo);

  const viewTimes=activeSeries.flatMap(s=>s.points.filter(p=>inRange(p,viewStart,viewEnd)).map(p=>p.at)).sort((a,b)=>a-b);
  const stepSec=medianStep(viewTimes);
  // Historical rows may be 5-minute cadence (pre-v2.8); only break on real gaps beyond that.
  const gap=Math.max(stepSec*2.5,winSec<=21600?330:winSec<=86400?900:3600);

  const yTicks=axisSplits(lo,hi).map(v=>{
    const y=fy(v);
    const lbl=metric==='loss'?`${Number(v.toFixed(1))}%`:(v===0&&obs.yMode==='auto'?'':`${Math.round(v)} ms`);
    return `<path class="mon-grid-h" d="M${l} ${y.toFixed(1)}H${w-r}"/>${lbl?`<text class="mon-axis-y" x="${l-8}" y="${(y+3.5).toFixed(1)}" text-anchor="end">${lbl}</text>`:''}`;
  });
  const xTicks=[];
  const xCount=6;
  for(let i=0;i<=xCount;i++){
    const ep=viewStart+viewSpan*i/xCount;
    const x=fx(ep);
    const anchor=i===0?'start':i===xCount?'end':'middle';
    xTicks.push(`<path class="mon-grid-v" d="M${x.toFixed(1)} ${t}V${h-b}"/><text class="mon-axis-x" x="${x.toFixed(1)}" y="${h-7}" text-anchor="${anchor}">${viewSpan>86400?dayText(ep):clockText(ep)}</text>`);
  }

  const paths=[], extremaSvg=[], bandSvg=[], modelSeries=[];
  const showExtrema=metric==='latency'&&obs.showExtrema&&n<=10;
  const halfCell=Math.max(0.8,stepSec*usableW/viewSpan/2);

  activeSeries.forEach((s,idx)=>{
    const dm=drawnMaps.get(s.key);
    const lines=[], dots=[], gapBridges=[], lossCells=[], points=[];
    let run=[], prev=null, lastEndPt=null;
    const flush=()=>{
      if(run.length>1)lines.push(`<polyline class="mon-line" fill="none" stroke="${s.color}" stroke-width="1.7" stroke-linejoin="round" stroke-linecap="round" points="${run.map(q=>`${q[0].toFixed(1)},${q[1].toFixed(1)}`).join(' ')}"/>`);
      else if(run.length)dots.push(`<circle cx="${run[0][0].toFixed(1)}" cy="${run[0][1].toFixed(1)}" r="2.6" fill="${s.color}"/>`);
      lastEndPt=run.at(-1)||lastEndPt;
      run=[];
    };
    const bandTop=t-6-(n-idx)*rowH-(n-1-idx)*3;
    for(const p of s.points){
      if(!inRange(p,viewStart,viewEnd)){flush();prev=null;continue;}
      const loss=lossOf(p);
      const x=fx(p.at);
      if(showBand&&loss>0){
        const op=(0.45+0.55*Math.min(1,loss/100)).toFixed(2);
        lossCells.push(`<rect x="${(x-halfCell).toFixed(1)}" y="${bandTop.toFixed(1)}" width="${Math.max(1.6,halfCell*2).toFixed(1)}" height="${rowH.toFixed(1)}" fill="#e5484d" fill-opacity="${op}"/>`);
      }
      const val=seriesValue(p,dm,metric);
      if(val===null){
        points.push({at:p.at,x,y:null,val:null,raw:null,loss});
        flush();prev=null;continue;
      }
      const y=fy(val);
      if(prev!==null&&(p.at-prev>gap||p.at<prev))flush();
      if(obs.connectGaps&&lastEndPt&&!run.length){
        gapBridges.push(`<line class="mon-gap-line" x1="${lastEndPt[0].toFixed(1)}" y1="${lastEndPt[1].toFixed(1)}" x2="${x.toFixed(1)}" y2="${y.toFixed(1)}" stroke="${s.color}"/>`);
      }
      run.push([x,y]);
      points.push({at:p.at,x,y,val,raw:metric==='loss'?loss:p.rtt_ms,loss});
      prev=p.at;
    }
    flush();
    if(showBand)bandSvg.push(`<rect x="${l}" y="${bandTop.toFixed(1)}" width="${usableW}" height="${rowH.toFixed(1)}" rx="1" fill="${s.color}" fill-opacity="0.3"/>${lossCells.join('')}`);

    const valid=points.filter(p=>p.val!==null);
    if(showExtrema&&valid.length>=2){
      const maxP=valid.reduce((a,p)=>p.val>a.val?p:a), minP=valid.reduce((a,p)=>p.val<a.val?p:a);
      // A drop-shaped pin; `up` is 1 above the point and -1 below it.
      const pin=(pt,up)=>{
        const lbl=String(Math.round(pt.raw));
        const rad=lbl.length>=4?9.2:lbl.length===3?7.8:7.0;
        const px=clamp(pt.x,l+rad,w-r-rad);
        const cy=up>0?Math.max(t+rad,pt.y-rad-4):Math.min(h-b-rad,pt.y+rad+4);
        return `<g class="mon-ext-tag"><path d="M${px.toFixed(1)} ${(cy+up*(rad+3.5)).toFixed(1)} L${(px-up*rad*0.58).toFixed(1)} ${(cy+up*rad*0.42).toFixed(1)} A${rad} ${rad} 0 1 1 ${(px+up*rad*0.58).toFixed(1)} ${(cy+up*rad*0.42).toFixed(1)} Z" fill="${s.color}"/><text x="${px.toFixed(1)}" y="${(cy+2.6).toFixed(1)}" text-anchor="middle">${lbl}</text></g>`;
      };
      extremaSvg.push(pin(maxP,1));
      if(Math.abs(maxP.x-minP.x)>26||Math.abs(maxP.y-minP.y)>24)extremaSvg.push(pin(minP,-1));
    }

    paths.push(`<g class="mon-series-g" data-series-key="${esc(s.key)}">${gapBridges.join('')}${lines.join('')}${dots.join('')}</g>`);
    modelSeries.push({label:s.label,color:s.color,sw:s.sw,loss:s.stats.fail_rate,points});
  });

  obs.chartModel={w,l,r,start:viewStart,end:viewEnd,windowSec:viewSpan,stepSec,metric,series:modelSeries};
  return `<svg class="mon-chart-svg" id="mon-chart-svg" viewBox="0 0 ${w} ${h}" role="img" aria-label="国内三网延迟持续监测折线图，支持滚轮缩放">${bandSvg.join('')}${yTicks.join('')}${xTicks.join('')}${paths.join('')}${extremaSvg.join('')}<line class="mon-crosshair" id="mon-crosshair" x1="0" y1="${t}" x2="0" y2="${h-b}"/><g id="mon-hover-dots"></g></svg><div class="mon-chart-tip" id="mon-chart-tip" role="status"></div>`;
}

function buildThumbnailSvg(activeSeries,nowTs,winSec){
  const tw=600, th=30, pad=3, start=nowTs-winSec;
  const drawn=activeSeries.map(s=>computeSeriesDrawnMap(s,start,nowTs));
  const vals=drawn.flatMap(dm=>[...dm.values()]);
  if(!vals.length)return '';
  const minV=Math.min(...vals), span=Math.max(1,Math.max(...vals)-minV);
  const lines=activeSeries.map((s,i)=>{
    const runs=[[]];
    for(const p of s.points){
      if(!isOkPoint(p)||!drawn[i].has(p.at)){runs.push([]);continue;}
      const x=(p.at-start)/winSec*tw;
      const y=th-pad-(drawn[i].get(p.at)-minV)/span*(th-pad*2);
      runs.at(-1).push(`${x.toFixed(1)},${y.toFixed(1)}`);
    }
    return runs.filter(run=>run.length>1).map(run=>`<polyline fill="none" stroke="${s.color}" stroke-width="1.1" stroke-opacity="0.55" points="${run.join(' ')}"/>`).join('');
  }).join('');
  return `<svg class="mon-thumb-svg" viewBox="0 0 ${tw} ${th}" preserveAspectRatio="none" aria-hidden="true">${lines}</svg>`;
}

function syncSliderDom(){
  if(!live$('mon-slider-track'))return;
  const pct=v=>(v*100).toFixed(4)+'%', {start,end}=obs.zoom;
  positionLiveElement(live$('mon-sl-mask-l'),{width:pct(start)});
  positionLiveElement(live$('mon-sl-mask-r'),{width:pct(1-end)});
  positionLiveElement(live$('mon-sl-sel'),{left:pct(start),width:pct(end-start)});
  positionLiveElement(live$('mon-sl-hl'),{left:pct(start)});
  positionLiveElement(live$('mon-sl-hr'),{left:pct(end)});
  live$('mon-sl-reset').disabled=isFullZoom();
}

function redrawZoomedChart(){
  const ctx=obs.lastRenderCtx;
  const wrap=live$('mon-chart-wrap');
  if(!ctx||!wrap)return;
  wrap.innerHTML=buildMainChartSvg(ctx.activeSeries,ctx.allScopeSeries,ctx.nowTs,ctx.winSec);
  syncSliderDom();
}

const sliderRatio=(rect,clientX)=>clamp((clientX-rect.left)/rect.width,0,1);
function startSliderDrag(kind,trackEl,clientX){
  const rect=trackEl.getBoundingClientRect();
  if(rect.width)obs.sliderDrag={kind,rect,grabOffset:sliderRatio(rect,clientX)-obs.zoom.start,span:obs.zoom.end-obs.zoom.start};
}
function moveSliderDrag(clientX){
  const {kind,rect,grabOffset,span}=obs.sliderDrag, {start,end}=obs.zoom;
  const ratio=sliderRatio(rect,clientX), panned=clamp(ratio-grabOffset,0,1-span);
  obs.zoom=clampZoom(kind==='start'?{start:Math.min(ratio,end-MIN_ZOOM_SPAN),end}
    :kind==='end'?{start,end:Math.max(ratio,start+MIN_ZOOM_SPAN)}
    :{start:panned,end:panned+span});
  redrawZoomedChart();
}

function handleChartWheel(svgEl,e){
  const m=obs.chartModel;
  if(!m)return;
  // Normalize wheel delta (deltaMode 1 = line, 0 = pixel)
  const px=e.deltaMode===1?e.deltaY*24:e.deltaY;
  if(Math.abs(px)<1)return;
  const scale=Math.exp(clamp(px,-240,240)*0.0018);
  // Allow page scroll when already at full zoom and zooming out
  if(scale>1&&isFullZoom())return;
  e.preventDefault();
  const rect=svgEl.getBoundingClientRect();
  if(!rect.width)return;
  const plotLeft=rect.left+rect.width*(m.l/m.w);
  const plotWidth=rect.width*((m.w-m.l-m.r)/m.w);
  obs.zoom=zoomAtAnchor(obs.zoom,clamp((e.clientX-plotLeft)/Math.max(1,plotWidth),0,1),scale);
  redrawZoomedChart();
}

function pulseStripSvg(points,now,windowSec){
  const slots=60, start=now-windowSec, step=windowSec/slots;
  const buckets=Array.from({length:slots},()=>({ok:0,fail:0}));
  for(const p of points){
    if(!inRange(p,start,now))continue;
    const bucket=buckets[Math.min(slots-1,Math.floor((p.at-start)/step))];
    const sent=p.sent>0?p.sent:1;
    const lost=Math.round(lossOf(p)/100*sent);
    bucket.ok+=sent-lost;
    bucket.fail+=lost;
  }
  const bars=buckets.map((b,i)=>{
    const x=i*4;
    if(b.fail>0){
      const bh=Math.max(5,Math.round(4+b.fail/(b.fail+b.ok)*10));
      return `<rect x="${x}" y="${15-bh}" width="2.4" height="${bh}" rx="0.6" fill="#dc2626"/>`;
    }
    return b.ok>0?`<rect x="${x}" y="13" width="4" height="2" fill="#22c55e"/>`:`<rect x="${x}" y="13.8" width="4" height="1" class="obs-bar-empty"/>`;
  });
  return `<svg class="mon-pulse-svg" viewBox="0 0 ${slots*4} 16" preserveAspectRatio="none" aria-hidden="true">${bars.join('')}</svg>`;
}

function svgLocalX(svgEl,clientX,clientY){
  // getScreenCTM accounts for preserveAspectRatio letterboxing, so the cursor maps
  // to the exact viewBox x no matter how CSS max-height squeezes the svg box.
  const ctm=svgEl.getScreenCTM();
  return ctm?new DOMPoint(clientX,clientY).matrixTransform(ctm.inverse()).x:null;
}

function handleChartHover(svgEl,clientX,clientY){
  const m=obs.chartModel;
  const wrap=live$('mon-chart-wrap'), tip=live$('mon-chart-tip'), line=live$('mon-crosshair'), dotsG=live$('mon-hover-dots');
  if(!m||!wrap||!tip||!line||!dotsG)return;
  const sx=svgLocalX(svgEl,clientX,clientY);
  if(sx===null||sx<m.l||sx>m.w-m.r){clearChartHover();return;}
  // Crosshair follows the pointer exactly (uPlot cursor behaviour); values snap per series.
  line.setAttribute('x1',sx.toFixed(2));
  line.setAttribute('x2',sx.toFixed(2));
  line.classList.add('on');
  const targetEpoch=m.start+(sx-m.l)/(m.w-m.l-m.r)*(m.end-m.start);
  const tol=Math.max(m.stepSec*1.5,30);
  const distance=p=>Math.abs(p.at-targetEpoch);
  const nearest=list=>list.reduce((a,p)=>a&&distance(a)<=distance(p)?a:p,null);
  const rows=m.series.map(s=>({s,p:nearest(s.points)})).filter(({p})=>p&&distance(p)<=tol);
  dotsG.innerHTML=rows.filter(({p})=>p.y!==null).map(({s,p})=>`<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="3.6" fill="#fff" stroke="${s.color}" stroke-width="2"/>`).join('');
  if(!rows.length){tip.classList.remove('on');return;}
  const snapAt=nearest(rows.map(row=>row.p)).at;
  // LuminaPlus order: highest value first, lost samples ("—") last.
  rows.sort((a,b)=>(b.p.raw??-1)-(a.p.raw??-1));
  const isLoss=m.metric==='loss';
  tip.innerHTML=`<div class="mon-tip-t">${m.windowSec>86400?dayText(snapAt)+' ':''}${secondsText(snapAt)}</div>${rows.map(({s,p})=>{
    const lossTxt=!isLoss&&isNum(s.loss)?`<em class="mon-tip-loss ${lossTone(s.loss)}">${s.loss.toFixed(1)}%</em>`:'';
    const val=p.raw===null?'—':isLoss?`${p.raw.toFixed(1)}%`:`${p.raw.toFixed(1)} ms`;
    const note=!isLoss&&p.raw!==null&&p.loss>0?`<small class="mon-tip-note">本格丢包 ${p.loss.toFixed(0)}%</small>`:'';
    return `<div class="mon-tip-row"><span><i class="mon-sw ${s.sw}"></i>${esc(s.label)}${lossTxt}</span><b>${val}</b>${note}</div>`;
  }).join('')}`;
  const wrapRect=wrap.getBoundingClientRect();
  const px=clientX-wrapRect.left;
  const tw=tip.offsetWidth||220;
  const left=px+16+tw>wrapRect.width-6?px-16-tw:px+16;
  positionLiveElement(tip,{left:Math.max(6,Math.min(wrapRect.width-tw-6,left))+'px'});
  tip.classList.add('on');
}

function clearChartHover(){
  live$('mon-crosshair')?.classList.remove('on');
  live$('mon-hover-dots')?.replaceChildren();
  live$('mon-chart-tip')?.classList.remove('on');
}

function highlightSeries(key){
  document.querySelectorAll('.mon-series-g').forEach(g=>{
    g.classList.toggle('is-dim',!!key&&g.dataset.seriesKey!==key);
    g.classList.toggle('is-hi',g.dataset.seriesKey===key);
  });
}

const NOT_ENABLED='这台机器没有开启这项检测。';
const NO_DATA_YET='还没有数据，首次采集完成后显示。';
const unavailable=title=>`<div class="live-unavailable"><h3>${esc(title)}</h3></div>`;
const loadFailed=what=>`<div class="live-unavailable is-error"><h3>${esc(what)}没有加载出来</h3><button type="button" class="btn sm" data-obs-retry>重试</button></div>`;
const noIpv6=attr=>`<div class="live-unavailable is-nov6"><h3>这台机器没有公网 IPv6</h3><button type="button" class="nov6-switch-btn is-lg" ${attr}="ipv4">切换到 IPv4</button></div>`;
const isWaiting=entry=>!entry||(entry.loading&&!entry.data);

/* A button and the popover it opens; `menu` is the obs.menu value while it is open. */
function dropdown(menu,cls,label,popover,icon='⌖'){
  const open=obs.menu===menu;
  return `<div class="mon-dd-box"><button type="button" class="${cls}${open?' is-open':''}" data-obs-menu="${menu}" aria-expanded="${open}">${icon?`<span class="mon-pin-ico" aria-hidden="true">${icon}</span>`:''}<span>${esc(label)}</span><span class="mon-caret" aria-hidden="true">▾</span></button>${open?popover():''}</div>`;
}
/* Steps through past measurement rounds; `offset` counts back from the newest. */
function roundBar(attr,latest,offset,total,at){
  return `<div class="intl-round-bar"><button type="button" class="intl-round-latest${offset===0?' on':''}" ${attr}="latest"${offset===0?' disabled':''}>${latest}</button><button type="button" class="intl-round-nav" ${attr}="prev"${offset>=total-1?' disabled':''} aria-label="上一轮">‹</button><span class="intl-round-time">${dayClockText(at)}</span><button type="button" class="intl-round-nav" ${attr}="next"${offset<=0?' disabled':''} aria-label="下一轮">›</button><span class="intl-round-count">第 ${total-offset} / ${total} 轮</span></div>`;
}

/* ---------- Latency tab ---------- */
function mapMetricVal(provRec,carrier,win){
  return provRec?.[carrier]?.[win==='peak'?'peak_median_ms':'median_ms']??null;
}

function mapTipText(name,provRec,win){
  const parts=CARRIERS.map(c=>{
    const ms=mapMetricVal(provRec,c,win);
    const fr=provRec?.[c]?.[win==='peak'?'peak_fail_rate':'fail_rate'];
    return `${c} ${ms!==null?ms.toFixed(1)+'ms':'未采集'}${fr>=1?` (失败 ${fr.toFixed(1)}%)`:''}`;
  });
  return `${name} · ${win==='peak'?'晚高峰':'全天'}｜${parts.join(' · ')}`;
}

function chinaMapCard(provinceMap={}){
  if(typeof provinceShapes==='undefined')return '';
  const carrier=obs.mapCarrier, win=obs.mapWindow;
  const ranked=[];
  const paths=provinceShapes.map(([name,d])=>{
    const provRec=provinceMap[name];
    const ms=mapMetricVal(provRec,carrier,win);
    const hasAny=CARRIER_LIST.some(c=>mapMetricVal(provRec,c,'all')!==null||mapMetricVal(provRec,c,'peak')!==null);
    if(hasAny)ranked.push({name,ms,cells:CARRIERS.map(c=>fmtShortMs(mapMetricVal(provRec,c,win)))});
    const tip=esc(mapTipText(name,provRec,win));
    return `<path class="obs-prov ${rttLevelClass(ms)}${hasAny?' has-data':''}${obs.latRegion===name?' is-sel':''}" d="${d}" fill="${rttColor(ms)}" data-obs-pick-prov="${esc(name)}" data-prov-tip="${tip}"><title>${tip}</title></path>`;
  }).join('');
  ranked.sort((a,b)=>(a.ms??1e9)-(b.ms??1e9)||a.name.localeCompare(b.name,'zh-CN'));
  const measured=ranked.filter(x=>x.ms!==null);
  const summary=measured.length?` · 最低 ${measured[0].ms.toFixed(1)} ms（${measured[0].name}） · 全国中位 ${measured[Math.floor(measured.length/2)].ms.toFixed(1)} ms`:'';
  const rankRows=ranked.map(r=>`<tr class="obs-rank-row${obs.latRegion===r.name?' is-sel':''} has-data" data-obs-pick-prov="${esc(r.name)}"><td><b>${esc(r.name)}</b></td>${r.cells.map(v=>`<td>${v}</td>`).join('')}</tr>`).join('')
    ||`<tr><td colspan="4" class="muted">${NO_DATA_YET}</td></tr>`;
  const legend=['≤50ms','≤100ms','≤150ms','≤200ms','≤250ms','>250ms','未接入'].map((t,i)=>`<span><i class="cn-l${i+1}"></i>${t}</span>`).join('');
  return `<section class="card live-card obs-cnmap-card"><div class="card-h"><div><h3>全国延迟地图</h3>${ranked.length?`<div class="live-bgp-sub">已覆盖 ${ranked.length} / 31 省${summary}</div>`:''}</div><div class="right flex">${segment('data-obs-map-carrier',['综合',...CARRIERS].map(c=>[c,c]),carrier,'全国地图运营商')}${segment('data-obs-map-window',[['all','全天'],['peak','晚高峰']],win,'全国地图时段')}</div></div><div class="obs-cnmap-grid"><div class="obs-cnmap" id="obs-cnmap-stage"><svg viewBox="0 0 680 510" role="img" aria-label="全国各省实测延迟地图">${paths}</svg><div class="obs-cnmap-tip" id="obs-cnmap-tip" role="status"></div><div class="obs-cnmap-legend">${legend}</div></div><div class="obs-rank-wrap"><div class="obs-rank-head"><span>全国各省明细（${win==='peak'?'晚高峰':'全天'} · 点击切换省份）</span><span>${ranked.length} 省</span></div><div class="obs-rank-scroll"><table class="tbl live-table obs-rank-tbl"><thead><tr><th>省份</th><th>电信</th><th>联通</th><th>移动</th></tr></thead><tbody>${rankRows}</tbody></table></div></div></div></section>`;
}

/* Every province with its three latencies: pick the base province, or pin single lines to compare. */
function renderMatrixDropdown(mode,cnList){
  const base=mode==='base', atLimit=obs.pinned.length>=MAX_PINNED;
  const byLine=new Map(cnList.map(t=>[`${t.region}|${t.carrier}`,t]));
  const regions=[...new Set(cnList.map(t=>t.region).filter(Boolean))];
  const groups=PROVINCE_GROUPS.map(([name,provs])=>[name,provs.filter(p=>regions.includes(p))]);
  groups.push(['其他',regions.filter(p=>!PROVINCES.includes(p))]);
  const row=p=>{
    const isBase=p===obs.latRegion;
    const name=`${esc(p)}${isBase?' <em>基准</em>':''}`;
    const cells=CARRIERS.map(c=>{
      const t=byLine.get(`${p}|${c}`), ms=t?.stats?.median_ms??t?.stats?.avg_ms??null;
      const txt=ms===null?'—':fmtShortMs(ms);
      if(base||isBase)return `<span class="mtx-val${isBase?' is-base':''}">${txt}</span>`;
      const picked=obs.pinned.some(x=>x.region===p&&x.carrier===c);
      return `<button type="button" class="mtx-cell${picked?' is-picked':''}${ms===null?' is-na':''}" data-obs-pin-cell="${esc(p)}|${c}"${!t||(atLimit&&!picked)?' disabled':''}>${txt}${picked?' ✓':''}</button>`;
    }).join('');
    return base
      ?`<button type="button" class="mtx-row mtx-row-btn${isBase?' is-base':''}" data-obs-select-prov="${esc(p)}"><span class="mtx-prov">${name}</span>${cells}</button>`
      :`<div class="mtx-row${isBase?' is-base':''}"><button type="button" class="mtx-prov-btn" data-obs-pin-add-all="${esc(p)}"${isBase||atLimit?' disabled':''}>${name}</button>${cells}</div>`;
  };
  const sections=groups.filter(([,provs])=>provs.length).map(([name,provs])=>`<div class="mtx-group-title">${name}</div>${provs.map(row).join('')}`).join('');
  const resetTop=base&&obs.tempLatProv
    ?`<div class="spd-pop-top"><button type="button" class="ov-pg-btn spd-all-btn" data-obs-select-prov="">${obs.cnDisplayPairs.length?'恢复默认省份':'清除选择'}</button></div>`
    :'';
  return `<div class="mtx-pop${base?'':' is-pin'}" role="dialog" aria-label="${base?'选择基准省份':'添加跨省对比'}">${resetTop}<div class="mtx-head"><span></span><span>电信</span><span>联通</span><span>移动</span></div><div class="mtx-body">${sections}</div></div>`;
}

const isNodeCnEnabled=node=>Boolean(node.cn_enabled)&&obs.cnDisplayPairs.length>0;

/* Which latency the tab shows: 'custom' | 'cn' | 'none'. */
function resolveLatencyMode(node){
  const hasCustom=nodeCustomList(node).length>0;
  if(!isNodeCnEnabled(node))return hasCustom?'custom':'none';
  if(!hasCustom)return 'cn';
  if(obs.latSource!=='auto')return obs.latSource;
  return node.overview_latency?.mode==='custom'?'custom':'cn';
}

/* Metric switch stays in view; the four drawing options live in one popover. */
function renderChartTools(){
  const opt=(key,label)=>`<button type="button" class="rt-proto-opt mon-opt-row${obs[key]?' on':''}" data-obs-toggle-opt="${key}" aria-pressed="${obs[key]}"><span>${label}</span><b aria-hidden="true">${obs[key]?'✓':''}</b></button>`;
  const pop=obs.chartOptsOpen
    ?`<div class="rt-proto-pop mon-opts-pop" role="dialog" aria-label="图表选项">${opt('smooth','削峰平滑')}${opt('connectGaps','断点连线')}${opt('showExtrema','极值标记')}<div class="mon-opt-y"><span>纵轴</span>${segment('data-obs-ymode-set',Y_MODES,obs.yMode,'纵轴')}</div></div>`
    :'';
  return `<div class="mon-tools" role="group" aria-label="图表设置">${segment('data-obs-lat-metric',[['latency','延迟'],['loss','丢包率']],obs.latMetric,'指标')}<div class="mon-dd-box mon-opts-box"><button type="button" class="mon-tool-btn${obs.chartOptsOpen?' is-open':''}" data-obs-chart-opts aria-expanded="${obs.chartOptsOpen}">图表选项 <span class="mon-caret" aria-hidden="true">▾</span></button>${pop}</div></div>`;
}

const lineKey=t=>`${t.region}|${t.carrier}`;
/* One line of the chart. A hidden one still counts towards the fixed vertical axis. */
const chartSeries=(t,palette,extra={})=>({key:lineKey(t),label:`${t.region} ${t.carrier}`,...palette,stats:t.stats||{},points:t.points||[],hidden:false,...extra});

/* Controls, chart, zoom slider and figures. `whenHidden` is said once every line is switched off;
   the table then lists them all. */
function monitorBody(data,series,{row='',below='',noData='',whenHidden=''}){
  const active=series.filter(s=>!s.hidden), allOff=whenHidden&&!active.length;
  const nowTs=data.now, winSec=data.window_seconds;
  obs.lastRenderCtx={activeSeries:active,allScopeSeries:series,nowTs,winSec};
  const chart=buildMainChartSvg(active,series,nowTs,winSec,noData||(allOff?whenHidden:undefined));
  const thumb=buildThumbnailSvg(active,nowTs,winSec);
  const slider=thumb
    ?`<div class="mon-slider-row"><div class="mon-slider-track" id="mon-slider-track" aria-label="时间范围拖动缩放条">${thumb}<div class="mon-slider-mask left" id="mon-sl-mask-l"></div><div class="mon-slider-mask right" id="mon-sl-mask-r"></div><div class="mon-slider-sel" id="mon-sl-sel" data-mon-sl="pan"></div><button type="button" class="mon-slider-handle left" id="mon-sl-hl" data-mon-sl="start" aria-label="拖动调整起始时间"><i></i></button><button type="button" class="mon-slider-handle right" id="mon-sl-hr" data-mon-sl="end" aria-label="拖动调整结束时间"><i></i></button></div><button type="button" class="mon-slider-reset" id="mon-sl-reset" data-obs-zoom-reset${isFullZoom()?' disabled':''}>恢复全部</button></div>`
    :'';
  const rows=(allOff?series:active).map(s=>{
    const st=s.stats;
    return `<tr class="mon-stat-row" data-mon-row-key="${esc(s.key)}"><td class="mon-td-name"><i class="mon-sw ${s.sw}"></i><span>${esc(s.label)}</span></td><td class="mon-td-pulse">${pulseStripSvg(s.points,nowTs,winSec)}</td><td class="mon-num">${fmtShortMs(st.avg_ms??st.median_ms)}</td><td class="mon-num">${fmtShortMs(st.jitter_ms)}</td><td class="mon-num${st.fail_rate>=1?' obs-fail-high':''}">${fmtPct(st.fail_rate)}</td><td class="mon-num">${fmtShortMs(st.last_ms)}</td></tr>`;
  }).join('');
  return `<div class="mon-controls"><div class="mon-series-bar">${row&&`<div class="mon-series-row">${row}</div>`}${renderChartTools()}</div>${below}</div><div class="mon-chart-wrap" id="mon-chart-wrap">${chart}</div>${slider}<div class="mon-tbl-wrap"><table class="mon-tbl"><thead><tr><th>目标</th><th>质量 / 丢包</th><th class="mon-num">平均</th><th class="mon-num">抖动</th><th class="mon-num">丢包</th><th class="mon-num">最新</th></tr></thead><tbody>${rows}</tbody></table></div>`;
}

const seriesChip=(s,attr,title='')=>`<button type="button" class="mon-chip is-custom ${s.cls} ${s.hidden?'off':'on'}" ${attr} aria-pressed="${!s.hidden}"${title?` title="${esc(title)}"`:''}><i class="mon-sw ${s.sw}"></i><span>${esc(s.label)}</span></button>`;

function renderLatencyBox(node){
  const mode=resolveLatencyMode(node), customCount=nodeCustomList(node).length;
  const card=(ctl,...body)=>`<section class="card live-card mon-card"><div class="mon-head"><div class="mon-head-l"><h3>持续监测</h3>${srcTabs}</div>${ctl&&`<div class="mon-top-ctl">${ctl}</div>`}</div>${body.join('')}</section>`;
  const srcTabs=customCount&&isNodeCnEnabled(node)?tabList('data-obs-lat-source',[['custom',`自定义任务 (${customCount})`],['cn','国内三网']],mode,'seg tight mon-src-seg','延迟数据视角'):'';
  if(mode==='none')return card('',unavailable(NOT_ENABLED));
  const custom=mode==='custom', family=custom?'ipv4':obs.latFamily;
  const rangeBar=tabList('data-obs-lat-range',LAT_RANGE_TABS,obs.latRange,'mon-range-tabs','监测时间窗口');
  const famCtl=custom?'':segment('data-obs-lat-family',FAMILY_ITEMS,obs.latFamily,'地址族');
  const entry=obs.latencyCache.get(latKey(node.id,obs.latRange,family,mode));
  if(isWaiting(entry))return card(famCtl,rangeBar,'<p class="muted">正在读取…</p>');
  if(entry.error)return card(famCtl,rangeBar,loadFailed('延迟数据'));
  const {data}=entry;

  if(custom){
    const series=(data.custom_targets||[]).map((t,i)=>chartSeries(t,customColor(i),{key:`custom:${t.target_id}`,label:t.name,id:t.target_id,hidden:obs.customHidden.has(t.target_id),about:`${(t.protocol||'tcp').toUpperCase()} · ${(t.family||'ipv4').toUpperCase()} · 每 ${t.interval_sec||60} 秒`}));
    if(!series.length)return card('',rangeBar,unavailable(NOT_ENABLED));
    const allHidden=series.every(s=>s.hidden);
    const chips=series.map(s=>seriesChip(s,`data-obs-custom-toggle="${s.id}"`,`${s.label} · ${s.about}`)).join('');
    return card(`<button type="button" class="mon-tool-btn" data-obs-custom-toggle-all="${allHidden?'show':'hide'}">${allHidden?'全部显示':'隐藏全部'}</button>`,rangeBar,
      monitorBody(data,series,{below:`<div class="mon-custom-chips">${chips}</div>`,whenHidden:'已隐藏全部曲线，点上方名称或「全部显示」恢复。'}));
  }

  const cnList=data.cn_targets||[];
  const withMap=(...body)=>card(famCtl,rangeBar,...body)+chinaMapCard(data.province_map);
  const anySample=cnList.some(t=>t.points.some(isOkPoint));
  if(obs.latFamily==='ipv6'&&!anySample&&nodeLacksIpv6(node))return card(famCtl,rangeBar,noIpv6('data-obs-lat-family'));
  if(!cnList.length)return withMap(unavailable(NO_DATA_YET));

  const find=line=>cnList.find(t=>t.region===line.region&&t.carrier===line.carrier);
  const checked=obs.cnDisplayPairs.filter(find);
  const checkedProvs=[...new Set(checked.map(p=>p.region))];
  // A single province: the visitor's pick, or the only one checked in the admin with all three carriers.
  const prov=cnList.some(t=>t.region===obs.tempLatProv)?obs.tempLatProv:checkedProvs.length===1&&checked.length===3?checkedProvs[0]:'';
  obs.latRegion=prov||checkedProvs[0]||'';
  const provPicker=label=>dropdown('prov','mon-prov-pill',label,()=>renderMatrixDropdown('base',cnList));
  if(!obs.latRegion)return withMap(`<div class="mon-controls"><div class="mon-series-bar"><div class="mon-series-row">${provPicker('选择省份')}</div></div></div>`,unavailable('选一个省份查看三网延迟'));

  const own=prov
    ?CARRIER_LIST.map(carrier=>find({region:prov,carrier})).filter(Boolean).map(t=>chartSeries(t,CARRIER_META[t.carrier],{hidden:!obs.latCarriers.has(t.carrier)}))
    :checked.map((p,i)=>chartSeries(find(p),customColor(i),{hidden:obs.cnHidden.has(lineKey(p))}));
  const taken=own.filter(s=>!prov||!s.hidden).map(s=>s.key);
  obs.pinned=obs.pinned.filter(p=>find(p)&&!taken.includes(lineKey(p))).slice(0,MAX_PINNED);
  const pins=obs.pinned.map((p,i)=>chartSeries(find(p),PIN_PALETTE[i]));
  const atLimit=pins.length>=MAX_PINNED, pinOpen=obs.menu==='pin';
  const pinPicker=`<div class="mon-dd-box"><button type="button" class="mon-pin-btn${pinOpen?' is-open':''}" data-obs-menu="pin"${atLimit?' disabled':''} aria-expanded="${pinOpen}">＋ 对比</button>${atLimit?'<span class="mon-pin-limit">最多钉 3 条，先移除一条</span>':''}${pinOpen&&!atLimit?renderMatrixDropdown('pin',cnList):''}</div>`;
  const pinnedRow=pins.length?`<div class="mon-pinned-row">${pins.map((s,i)=>`<button type="button" class="mon-chip on is-pinned" data-obs-pin-remove="${i}" aria-label="移除 ${esc(s.label)}"><i class="mon-sw ${s.sw}"></i><span>${esc(s.label)}</span><em aria-hidden="true">×</em></button>`).join('')}</div>`:'';
  const noData=obs.latFamily==='ipv6'&&!anySample?{html:'<div class="mon-chart-empty is-nov6"><p>这段时间没有 IPv6 数据。</p><button type="button" class="nov6-switch-btn" data-obs-lat-family="ipv4">切换到 IPv4</button></div>'}:'';
  if(prov){
    const chips=CARRIER_LIST.filter(c=>c!=='教育网'||find({region:prov,carrier:c})).map(c=>{
      const on=obs.latCarriers.has(c);
      return `<button type="button" class="mon-chip ${on?'on':'off'}" data-obs-toggle-carrier="${c}" aria-pressed="${on}"${find({region:prov,carrier:c})?'':' disabled'}><i class="mon-sw ${CARRIER_META[c].sw}"></i><span>${c}</span></button>`;
    }).join('');
    return withMap(monitorBody(data,[...own,...pins],{row:provPicker(prov)+chips+pinPicker,below:pinnedRow,noData}));
  }
  const label=`${checkedProvs.length===1?checkedProvs[0]:'已选三网'} (${checked.length})`;
  const chips=own.map(s=>seriesChip(s,`data-obs-cn-toggle="${esc(s.key)}"`)).join('');
  return withMap(monitorBody(data,[...own,...pins],{row:provPicker(label)+pinPicker,below:`<div class="mon-custom-chips">${chips}</div>${pinnedRow}`,noData,whenHidden:'已隐藏全部曲线，点上方名称恢复。'}));
}

/* ---------- 国际 ---------- */
function renderIntlBox(node){
  const entry=obs.latencyCache.get(latKey(node.id,'24h',obs.intlFamily,'intl'));
  const shell=(updated,...body)=>`<section class="card live-card intl-shell"><div class="intl-head"><div><h3>国际延迟</h3>${updated&&`<div class="intl-updated">${updated}</div>`}</div><div class="right">${segment('data-obs-intl-family',FAMILY_ITEMS,obs.intlFamily)}</div></div>${body.join('')}</section>`;
  if(isWaiting(entry))return shell('正在读取…');
  if(entry.error)return shell('',loadFailed('国际延迟'));
  const groups=entry.data.intl_groups||{};
  const names=[...new Set([...['AWS','网站','CDN','Telegram','IDC','运营商'].filter(g=>groups[g]),...Object.keys(groups)])];
  const anySample=Object.values(groups).flat().some(it=>it.points.some(p=>p.status==='ok')||isNum(it.stats?.median_ms));
  if(obs.intlFamily==='ipv6'&&!anySample&&nodeLacksIpv6(node))return shell('',noIpv6('data-obs-intl-family'));
  if(!names.length)return shell('',unavailable(NO_DATA_YET));
  if(!names.includes(obs.intlGroup))obs.intlGroup=names[0];

  // Ten samples make one round.
  const items=groups[obs.intlGroup].map(item=>({...item,samples:item.points.length?item.points:item.recent}));
  const total=Math.max(1,Math.ceil(Math.max(0,...items.map(it=>it.samples.length))/10));
  const latestAt=Math.max(0,...items.map(it=>it.samples.at(-1)?.at||it.stats?.last_at||0));
  const offset=obs.intlRoundOffset=clamp(obs.intlRoundOffset,0,total-1);
  let roundTs=0;
  const itemHtml=item=>{
    const end=Math.max(0,item.samples.length-offset*10);
    const round=item.samples.slice(Math.max(0,end-10),end);
    roundTs=Math.max(roundTs,round.at(-1)?.at||0);
    const ok=round.filter(isOkPoint).map(p=>p.rtt_ms).sort((a,b)=>a-b), mid=ok.length>>1;
    const med=ok.length?(ok.length%2?ok[mid]:(ok[mid-1]+ok[mid])/2):offset===0?item.stats?.median_ms??null:null;
    const cells=Array.from({length:10},(_,i)=>{
      const p=round[round.length-10+i];
      const title=p?`${dateLabel(p.at)} · ${p.status==='ok'?p.rtt_ms.toFixed(1)+' ms':'连接失败'}`:'暂无样本';
      return `<i class="intl-bar obs-qcell ${qualityCellClass(p)}" title="${esc(title)}"></i>`;
    }).join('');
    const msHtml=med!==null
      ?`<span class="intl-ms"><b>${med.toFixed(1)}</b><small>ms</small></span>`
      :round.length?'<span class="intl-ms is-fail"><b>失败</b></span>'
      :'<span class="intl-ms is-na"><b>—</b></span>';
    return `<article class="intl-item"${item.region_code?` title="${esc(item.region_code)}"`:''}><div class="intl-item-head"><span class="intl-item-name">${intlFlagHtml(item.country)}<b>${esc(item.name)}</b></span>${msHtml}</div><div class="intl-bars">${cells}</div></article>`;
  };

  // Group items by continent / sub-category
  const subOf=item=>item.continent||item.region||'';
  const subs=[...new Set(items.map(subOf))];
  const isAws=obs.intlGroup==='AWS', awsRank=s=>AWS_CONTINENT_ORDER.includes(s)?AWS_CONTINENT_ORDER.indexOf(s):99;
  if(isAws)subs.sort((a,b)=>awsRank(a)-awsRank(b));
  const titled=isAws||subs.filter(Boolean).length>1;
  const sections=subs.map(sub=>`<div class="intl-group">${titled&&sub?`<h4 class="intl-group-title">${esc(sub)}</h4>`:''}<div class="intl-grid">${items.filter(it=>subOf(it)===sub).map(itemHtml).join('')}</div></div>`).join('');
  return shell(latestAt?`更新于 ${dayClockText(latestAt)}`:NO_DATA_YET,tabList('data-obs-intl-group',names.map(g=>[g,g]),obs.intlGroup,'intl-tabs'),roundBar('data-obs-intl-round','本轮',offset,total,roundTs||latestAt),sections);
}

/* ---------- 测速 ---------- */
const SPEED_SQUARES={电信:'sq-ct',联通:'sq-cu',移动:'sq-cm'};

function speedBarsSvg(perSec,scaleMax){
  const W=190, H=20, colW=W/10, vals=perSec.slice(0,10).map(v=>isNum(v)?Math.max(0,v):0);
  const rects=vals.map((v,i)=>{
    const r=v/scaleMax, h=clamp(Math.round(r*(H-2)),2,H-2);
    const fill=v<=0?'#d8ece2':r>=0.82?'#217a4b':r>=0.58?'#3c9d66':r>=0.32?'#64b885':'#96d2ad';
    return `<rect x="${(i*colW).toFixed(2)}" y="${H-h}" width="${(colW+(i<vals.length-1?0.3:0)).toFixed(2)}" height="${h}" fill="${fill}"/>`;
  }).join('')||`<rect x="0" y="${H-2}" width="${W}" height="2" rx="1" fill="#e5ece8"/>`;
  return `<svg class="spd-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" aria-hidden="true">${rects}</svg>`;
}

function handleSpeedBarHover(boxEl,clientX){
  const tip=boxEl.querySelector('.spd-tip');
  if(!tip||!boxEl.dataset.speedSeries)return;
  const vals=boxEl.dataset.speedSeries.split(',').map(Number);
  const rect=boxEl.getBoundingClientRect();
  const idx=Math.floor(clamp((clientX-rect.left)/Math.max(1,rect.width),0,0.999)*vals.length);
  tip.textContent=`每秒速度 ${Math.min(...vals).toFixed(1)} – ${Math.max(...vals).toFixed(1)} Mbps · 第 ${idx+1}s ${vals[idx].toFixed(1)}`;
  tip.classList.add('on');
}

function renderSpeedBox(node){
  const entry=obs.speedCache.get(`${node.id}:ipv4`);
  const dirTabs=tabList('data-obs-speed-dir',[['return','回程'],['outbound','去程']],obs.speedDir,'intl-tabs spd-tabs');
  const shell=(updated,ctl,...body)=>`<section class="card live-card spd-shell"><div class="intl-head"><div><h3>单线程测速</h3>${updated&&`<div class="intl-updated">${updated}</div>`}</div>${ctl}</div>${dirTabs}${body.join('')}</section>`;
  if(isWaiting(entry))return shell('正在读取…','');
  if(entry.error)return shell('','',loadFailed('测速数据'));
  const {rounds=[],targets=[],updated_at}=entry.data;
  if(!rounds.length)return shell('','',unavailable(NOT_ENABLED));
  const total=rounds.length;
  const offset=obs.speedRoundOffset=clamp(obs.speedRoundOffset,0,total-1);
  const round=rounds[total-1-offset], isReturn=obs.speedDir==='return';
  const byTarget=new Map((round[obs.speedDir]||[]).map(r=>[r.target,r]));
  const lines=[...new Set([...targets,...byTarget.keys()])].map(name=>{
    const item=byTarget.get(name), suffix=CARRIERS.find(c=>name.endsWith(c));
    return {name,item,carrier:item?.carrier||suffix||'',region:item?.region||(suffix?name.slice(0,-suffix.length):'')};
  });
  const regions=new Set(lines.map(x=>x.region).filter(Boolean));
  if(!regions.has(obs.speedRegion))obs.speedRegion='全部';
  const visible=lines.filter(x=>['全部',x.region].includes(obs.speedRegion)&&['全部',x.carrier].includes(obs.speedCarrier));
  const scaleMax=Math.max(10,...visible.flatMap(({item})=>item?[item.max_mbps,...item.per_sec||[]].filter(isNum):[]));

  const rows=visible.map(({name,item,carrier})=>{
    const series=item?.per_sec||[], ok=item?.status==='ok', failed=item?.status==='failed';
    const num=(text,cls='')=>`<td class="spd-num${item?cls:' muted'}">${text}</td>`;
    return `<tr><td class="spd-target"><span class="spd-sq ${SPEED_SQUARES[carrier]||'sq-edu'}" aria-hidden="true"></span><span>${esc(name)}</span></td><td class="spd-bar-td"><div class="spd-bar-box${series.length?'':' is-empty'}"${series.length?` data-speed-series="${series.map(v=>Number(v).toFixed(2)).join(',')}"`:''}>${speedBarsSvg(series,scaleMax)}${item?'<div class="spd-tip" aria-hidden="true"></div>':''}</div></td>${num(ok&&isNum(item.avg_mbps)?item.avg_mbps.toFixed(1):failed?'失败':'—',` spd-avg${failed?' is-fail':''}`)}${num(ok&&isNum(item.max_mbps)?item.max_mbps.toFixed(1):'—')}${num(isNum(item?.tcp_rtt_ms)?Math.round(item.tcp_rtt_ms):'—')}${isReturn?num(isNum(item?.retrans_pkt)?item.retrans_pkt.toLocaleString('en-US'):'—'):''}</tr>`;
  }).join('');
  const all=obs.speedRegion==='全部';
  const provPicker=dropdown('speedProv','ov-prov-btn rt-prov-btn',all?'全部地区':obs.speedRegion,()=>provincePopover('spd-prov-pop','筛选测速地区','data-obs-speed-region',obs.speedRegion,{available:regions,top:`<div class="spd-pop-top"><button type="button" class="ov-pg-btn spd-all-btn${all?' on':''}" data-obs-speed-region="全部">全部地区（已测 ${regions.size} 省）</button></div>`}));
  const ctl=`<div class="spd-head-ctl">${provPicker}${segment('data-obs-speed-carrier',['全部',...CARRIERS].map(c=>[c,c]),obs.speedCarrier)}</div>`;
  return shell(updated_at?`更新于 ${dayClockText(updated_at)}`:'',ctl,roundBar('data-obs-speed-round','本轮测速',offset,total,round.round_at||round.measured_at),
    `<div class="live-scroll"><table class="spd-tbl"><thead><tr><th>目标</th><th>每秒速度</th><th class="spd-num">平均 Mbps</th><th class="spd-num">最大 Mbps</th><th class="spd-num">延迟 ms</th>${isReturn?'<th class="spd-num">重传包数</th>':''}</tr></thead><tbody>${rows}</tbody></table></div>`);
}

/* ---------- 路由 ---------- */
/* Merge neighbouring hops of the same network into one row. */
function foldHopsByAsn(hops){
  const groups=[];
  for(const h of hops){
    const last=groups.at(-1);
    if(last&&(last[0].asn||0)===(h.asn||0))last.push(h);
    else groups.push([h]);
  }
  return groups.map(g=>{
    const first=g[0], firstOf=key=>g.find(h=>h[key])?.[key]||'';
    const nums=key=>g.map(h=>h[key]).filter(v=>typeof v==='number');
    const mean=list=>list.length?list.reduce((a,b)=>a+b,0)/list.length:null;
    const named=g.find(h=>h.ip)||first, best=nums('best_ms'), worst=nums('wrst_ms');
    return {
      hop:g.length>1?`${first.hop}–${g.at(-1).hop} ×${g.length}`:String(first.hop),
      asn:first.asn,org:first.org,whois:first.whois,isp:first.isp,
      location:firstOf('location'),country_code:firstOf('country_code'),
      ip:named.ip,hostname:named.hostname,
      loss_pct:mean(nums('loss_pct')),
      last_ms:nums('last_ms').at(-1)??null,
      avg_ms:mean(nums('avg_ms')),
      best_ms:best.length?Math.min(...best):null,
      wrst_ms:worst.length?Math.max(...worst):null,
    };
  });
}

// China's carrier networks: name and grade by address prefix, then by AS number.
const HOP_NET_BY_PREFIX=[['59.43.','CN2','premium'],['202.97.','163','ordinary'],['219.158.','4837','ordinary'],['221.183.','CMNET','ordinary'],['111.24.','CMNET','ordinary'],['111.25.','CMNET','ordinary'],['111.26.','CMNET','ordinary'],['111.27.','CMNET','ordinary']];
const HOP_NETS=[
  ['CN2','premium',[4809]],['CTGNet','premium',[23764]],['9929','premium',[9929]],['CMIN2','premium',[58807]],
  ['CUG','quality',[10099]],['CMI','ordinary',[58453]],['CERNET','ordinary',[4538]],
  ['163','ordinary',[4134,4811,4812,4813,4816,23650,23724,38283]],
  ['4837','ordinary',[4837,4808,17621,17622,17623,17816]],
  ['CMNET','ordinary',[9808,24400,24445,56040,56041,56042,56044,56046,56047,56048]],
];
const TRANSIT_NAMES={174:'Cogent',2914:'NTT',3356:'Lumen',1299:'Arelion',3491:'PCCW',6453:'TATA',3257:'GTT',6939:'HE',4637:'Telstra',6461:'Zayo',7473:'SingTel',9304:'HGC',4766:'KT',2516:'KDDI',13335:'Cloudflare'};
function hopNetTag(h){
  const hit=HOP_NET_BY_PREFIX.find(([prefix])=>h.ip?.startsWith(prefix))?.slice(1)||HOP_NETS.find(([,,asns])=>asns.includes(h.asn));
  return hit?{label:hit[0],tier:hit[1]}:null;
}
function routeChainSummary(hops){
  const steps=[];
  for(const h of hops){
    if(!h.asn)continue;
    const step=hopNetTag(h)||{label:TRANSIT_NAMES[h.asn]||`AS${h.asn}`,tier:'transit'};
    if(steps.at(-1)?.label!==step.label)steps.push(step);
  }
  if(steps.length<2)return '';
  if(steps.length>8)steps.splice(4,steps.length-7,{label:'…',tier:'gap'});
  return `<div class="rt-chain"><span class="rt-chain-k">线路链</span>${steps.map(s=>`<span class="rt-chain-step is-${s.tier}">${esc(s.label)}</span>`).join('<span class="rt-chain-arr" aria-hidden="true">→</span>')}</div>`;
}

const ROUTE_TIER_RANK={
  'CN2 GIA':3,'CTGGIA':3,'CTGNet':3,'AS9929':3,'9929':3,'CMIN2':3,
  'CN2 GT':2,'CUG':2,'10099':2,
  '163':1,'AS4837':1,'4837':1,'CMI':1,'CMNET':1,'CERNET':1,
};

function hopLocationHtml(h){
  const loc=String(h.location||'').trim();
  let cc=String(h.country_code||'').trim();
  if(!cc&&(loc.startsWith('中国')||PROVINCES.some(p=>loc.startsWith(p))))cc='CN';
  if(!cc)cc=[['香港','HK'],['台湾','TW'],['新加坡','SG'],['日本','JP'],['韩国','KR'],['美国','US']].find(([name])=>loc.includes(name))?.[1]||(loc==='ICN'?'KR':'');
  if(!cc&&!loc)return '<span class="muted">—</span>';
  return `<span class="rt-loc">${intlFlagHtml(cc)}${loc?`<span>${esc(loc)}</span>`:''}</span>`;
}

function renderRouteChangesCard(changes,nodeId){
  const card=body=>`<section class="card live-card rc-card"><div class="intl-head"><div><h3>线路变化记录</h3></div></div>${body}</section>`;
  if(obs.routeChangesNodeId!==nodeId){
    obs.routeChangesNodeId=nodeId;
    obs.routeChangesExpanded=false;
  }
  if(!changes.length)return card('<p class="rc-empty">最近没有线路变化。</p>');
  const LIMIT=5, expanded=obs.routeChangesExpanded;
  const rows=(expanded?changes:changes.slice(0,LIMIT)).map(ch=>{
    const outbound=ch.direction==='outbound';
    const title=[outbound&&'去程',ch.carrier,ch.region,!outbound&&ch.protocol?.toUpperCase(),ch.scope==='transit'&&'海外承运商'].filter(Boolean).join(' · ');
    const oldRank=ROUTE_TIER_RANK[ch.old_label]||0, newRank=ROUTE_TIER_RANK[ch.new_label]||0;
    const tone=newRank>0&&newRank<oldRank?' is-down':newRank>oldRank&&newRank>=2?' is-up':'';
    return `<div class="rc-row"><span class="rc-date">${dayText(ch.changed_at)}</span><span class="rc-title">${esc(title)}</span><div class="rc-trans"><span class="rc-old">${esc(ch.old_label)}</span><span class="rc-arr" aria-hidden="true">→</span><span class="rc-pill${tone}">${esc(ch.new_label)}</span>${ch.recovered_at?`<span class="rc-rec">${dayText(ch.recovered_at)} 恢复</span>`:''}</div></div>`;
  }).join('');
  const paths=new Set(changes.map(ch=>[ch.direction||'return',ch.carrier,ch.region,ch.protocol,ch.scope].join('|')));
  const toggle=changes.length>LIMIT?`<button type="button" class="rc-more-btn" data-obs-rc-toggle aria-expanded="${expanded}">${expanded?'收起':`展开全部 (${changes.length})`}</button>`:'';
  return card(`<div class="rc-list">${rows}</div>${toggle}<div class="rc-foot">近 30 天 ${paths.size} 条路径有波动</div>`);
}

const ROUTE_COMBOS=['tcp:ipv4','icmp:ipv4','tcp:ipv6','icmp:ipv6'];
const comboLabel=combo=>combo.split(':').map(x=>x.toUpperCase()).join(' · ');

function hopRow(h,sameTtl){
  const ms=h.avg_ms>0||(isNum(h.avg_ms)&&!(h.loss_pct>=99.9))?h.avg_ms:null;
  const silent=!h.ip&&!h.asn&&!(h.avg_ms>0);
  const ipCell=h.ip
    ?`<span class="rt-ip">${esc(h.ip)}</span>${h.hostname?`<small class="rt-host" title="${esc(h.hostname)}">${esc(h.hostname)}</small>`:''}`
    :silent||(h.loss_pct>=99.9&&!(h.avg_ms>0))?'<span class="rt-star">*</span>':'<span class="rt-masked" title="本机所在网段或内网地址已遮蔽">已遮蔽</span>';
  const net=hopNetTag(h), owner=String(h.org||h.isp||'').trim();
  const asnTop=h.asn?`<span class="rt-asn">AS${h.asn}</span>${net?`<span class="rt-net ${net.tier}">${esc(net.label)}</span>`:''}`:'';
  const fixed=v=>isNum(v)?v.toFixed(1):'—';
  const msCell=ms!==null?`<span class="rt-ms" title="Last ${fixed(h.last_ms)} · Best ${fixed(h.best_ms)} · Wrst ${fixed(h.wrst_ms)} ms">${ms.toFixed(1)} ms</span>`:'';
  return `<tr class="${silent?'rt-row-silent':''}${sameTtl?' rt-row-ecmp':''}"><td class="rt-ttl">${sameTtl?'':esc(h.hop)}</td><td class="rt-addr">${ipCell}</td><td class="rt-netcell"><div class="rt-netline">${asnTop}</div>${h.whois?`<small class="rt-whois">${esc(h.whois)}</small>`:''}</td><td class="rt-where">${silent?'':hopLocationHtml(h)}${!silent&&owner?`<small class="rt-owner" title="${esc(owner)}">${esc(owner)}</small>`:''}</td><td class="${h.loss_pct>=20?'obs-fail-high':'muted'} rt-loss">${silent||!isNum(h.loss_pct)?'':fmtPct(h.loss_pct)}</td><td class="rt-mscell">${msCell}</td></tr>`;
}

function renderRoutesBox(node){
  const entry=obs.routeCache.get(String(node.id));
  const head=(right='')=>`<div class="rt-head"><div class="rt-head-l"><h3>${obs.routeDir==='outbound'?'去程路由':'回程路由'}</h3>${segment('data-obs-route-dir',[['return','回程'],['outbound','去程']],obs.routeDir)}</div>${right}</div>${tabList('data-obs-route-mode',[['hop','逐跳'],['asn','按 AS 折叠']],obs.routeMode,'intl-tabs spd-tabs rt-mode-tabs')}`;
  const card=body=>`<section class="card live-card rt-shell">${body}</section>`;
  if(isWaiting(entry))return card(head()+'<p class="muted">正在读取…</p>');
  if(entry.error)return card(head()+loadFailed('路由数据'));
  const changesCard=renderRouteChangesCard(entry.data.changes||[],node.id);
  const pool=(entry.data.routes||[]).filter(r=>(r.direction||'return')===obs.routeDir);
  if(!pool.length)return card(head()+unavailable(NOT_ENABLED))+changesCard;

  // Combo selector: default to TCP · IPv4 for both return and outbound when available
  const combos=new Set(pool.map(r=>`${r.protocol}:${r.family}`));
  let combo=`${obs.routeProto}:${obs.routeFamily}`;
  if(!combos.has(combo)){
    combo=ROUTE_COMBOS.find(c=>combos.has(c))||[...combos][0];
    [obs.routeProto,obs.routeFamily]=combo.split(':');
  }
  // Include all regions available in the selected IP family across TCP/ICMP,
  // preferring the selected protocol per carrier and falling back to the alternate
  // protocol when a carrier/province only succeeded on ICMP or TCP.
  const famPool=pool.filter(r=>r.family===obs.routeFamily);
  const regions=new Set(famPool.map(r=>r.region).filter(Boolean));
  if(!regions.has(obs.routeRegion)){
    obs.routeRegion=[obs.tempLatProv,obs.tempOvProv,...obs.cnDisplayPairs.map(p=>p.region),...regions].find(p=>regions.has(p))||'';
  }
  const inRegion=famPool.filter(r=>r.region===obs.routeRegion);
  const routes=CARRIER_LIST.map(c=>inRegion.find(r=>r.carrier===c&&r.protocol===obs.routeProto)||inRegion.find(r=>r.carrier===c)).filter(Boolean);
  const current=routes.find(r=>r.carrier===obs.routeCarrier)||routes[0];
  obs.routeCarrier=current.carrier;
  const fallbackNote=current.protocol!==obs.routeProto?` · 本省没有 ${obs.routeProto.toUpperCase()} 结果，显示 ${current.protocol.toUpperCase()}`:'';

  const protoPicker=dropdown('routeProto','rt-proto-btn',comboLabel(combo),()=>`<div class="rt-proto-pop" role="menu">${ROUTE_COMBOS.map(c=>`<button type="button" class="rt-proto-opt${c===combo?' on':''}${combos.has(c)?'':' is-dim'}" data-obs-route-combo="${c}"${combos.has(c)?'':' disabled'}>${comboLabel(c)}</button>`).join('')}</div>`,'');
  const provPicker=dropdown('routeProv','ov-prov-btn rt-prov-btn',obs.routeRegion||'全部',()=>provincePopover('rt-prov-pop','选择路由省份','data-obs-route-prov',obs.routeRegion,{available:regions}));
  const pills=routes.map(r=>`<button type="button" class="obs-route-pill${r===current?' on':''}${ROUTE_TIER_RANK[r.route_label]===3?' is-prem':''}" data-obs-route-carrier="${esc(r.carrier)}"><span>${esc(r.carrier)}</span>${r.route_label?`<b>${esc(r.route_label)}</b>`:''}</button>`).join('');
  const byAsn=obs.routeMode==='asn', allHops=current.hops||[], hops=byAsn?foldHopsByAsn(allHops):allHops;
  const rows=hops.map((h,i)=>hopRow(h,!byAsn&&i>0&&hops[i-1].hop===h.hop)).join('');
  return card(`${head(protoPicker)}<div class="obs-toolbar rt-toolbar">${provPicker}<div class="obs-route-pills">${pills}</div></div>${routeChainSummary(allHops)}<div class="rt-meta">测于 ${dayClockText(current.measured_at)}${fallbackNote}</div><div class="live-scroll"><table class="tbl live-table obs-mtr-tbl rt-hop-tbl"><thead><tr><th>跳</th><th>IP / 主机名</th><th>ASN · 网络</th><th>位置 · 运营商</th><th>丢包</th><th class="rt-mscell">延迟</th></tr></thead><tbody>${rows}</tbody></table></div>`)+changesCard;
}

/* ---------- Chained Network Calculator (PickMyVPS style) ---------- */
const originCoord=prov=>{const r=regionSites.find(x=>x[0]===prov);return r?{label:r[0],lon:r[1],lat:r[2]}:null;};

/* Fit the map to the points; a chain across the Pacific is drawn with the date line in the middle. */
function projectCoords(points){
  const span=list=>Math.max(...list)-Math.min(...list);
  const wide=obs.mapOverview||!points.length;
  const usePacific=!wide&&span(points.map(p=>p.lon<0?p.lon+360:p.lon))<span(points.map(p=>p.lon))-15;
  const toXY=(lon,lat)=>[((usePacific&&lon<0?lon+360:lon)+180)*2.5,(82-lat)*2.5];
  if(wide)return {vx:0,vy:0,vw:900,vh:365,usePacific,toXY};
  const coords=points.map(p=>toXY(p.lon,p.lat)), xs=coords.map(c=>c[0]), ys=coords.map(c=>c[1]);
  const padX=Math.max(70,span(xs)*0.32), padY=Math.max(46,span(ys)*0.35);
  let vx=Math.min(...xs)-padX, vy=Math.max(0,Math.min(...ys)-padY);
  let vw=Math.max(210,Math.max(...xs)+padX-vx), vh=Math.max(130,Math.min(365,Math.max(...ys)+padY)-vy);
  const ratio=1.72;
  if(vw/vh<ratio){vx-=(vh*ratio-vw)/2;vw=vh*ratio;}
  else{vy=Math.max(0,vy-(vw/ratio-vh)/2);vh=vw/ratio;}
  return {vx,vy,vw,vh,usePacific,toXY};
}

function evalChain(chain){
  const nodes=chainNodes(chain), dest=nodeById(chain.dest);
  const segments=nodes.map((n,i)=>{
    const family=legFamily(chain,n), ends={toLabel:n.name,toCoord:nodePlace(n),family};
    if(i)return {...getPeerLeg(nodes[i-1].id,n.id,family),isPeer:true,fromLabel:nodes[i-1].name,fromCoord:nodePlace(nodes[i-1]),...ends};
    if(!chain.origin||!chain.carrier)return null;
    const rec=obs.matrixCache.get('all')?.data?.origin_to_node?.[chain.origin]?.[chain.carrier]?.[n.id]?.[family];
    return {...peerLeg(isNum(rec?.rtt_ms)?'ready':'idle',{rtt_ms:rec?.rtt_ms??null,peak_ms:rec?.peak_ms??null}),isPeer:false,fromLabel:chain.origin+chain.carrier,fromCoord:originCoord(chain.origin),...ends};
  });
  const sum=key=>nodes.length&&segments.every(s=>isNum(s?.[key]))?segments.reduce((total,s)=>total+s[key],0):null;
  return {chain,dest,nodes,segments,hasProbing:segments.some(s=>s?.state==='probing'),total:sum('rtt_ms'),peakTotal:sum('peak_ms')};
}

function shortErrPill(reason){
  return [['IPv6','无IPv6'],['升级','需升级'],['离线','离线'],['超时','超时'],['不可达','不可达'],['Ping','不可达']].find(([word])=>reason.includes(word))?.[1]||'未测';
}

function renderChainMap(evaluated){
  const drawn=evaluated.flatMap(ev=>ev.segments).filter(Boolean);
  const proj=projectCoords(drawn.flatMap(s=>[s.fromCoord,s.toCoord]).filter(Boolean));
  const k=clamp(proj.vw/780,0.18,1);
  const land=shift=>`<path class="net-land" d="${esc(worldLand)}"${shift} fill="#e4ecef" stroke="#cfdce2" stroke-width="0.7" vector-effect="non-scaling-stroke" fill-rule="evenodd"/>`;
  const lines=[], pills=[], dots=new Map(), probing=[];
  const addDot=(p,origin)=>{const key=`${p?.label}:${origin}`;if(p&&!dots.has(key))dots.set(key,{...p,origin});};
  evaluated.forEach((ev,ci)=>ev.segments.forEach((seg,si)=>{
    if(!seg)return;
    addDot(seg.fromCoord,!seg.isPeer);
    addDot(seg.toCoord,false);
    const state=seg.rtt_ms!==null&&seg.state==='ready'?'measured':seg.state;
    const measured=state==='measured', isProbing=state==='probing', isErr=state==='error';
    if(isProbing)probing.push(`${evaluated.length>1?`链 ${ci+1} · `:''}${seg.fromLabel} → ${seg.toLabel} · 测量中…`);
    if(!seg.fromCoord||!seg.toCoord)return;
    const [x1,y1]=proj.toXY(seg.fromCoord.lon,seg.fromCoord.lat), [x2,y2]=proj.toXY(seg.toCoord.lon,seg.toCoord.lat);
    const dist=Math.hypot(x2-x1,y2-y1);
    let d,mx,my;
    if(dist<8*k){
      const loop=22*k;
      d=`M${x1} ${y1} C${x1-loop} ${y1-loop*1.4} ${x1+loop} ${y1-loop*1.4} ${x1} ${y1}`;
      mx=x1; my=y1-loop*1.2;
    }else{
      const offset=((ci-(evaluated.length-1)/2)*16+(si%2===0?-8:8))*k;
      const cx=(x1+x2)/2-(y2-y1)/dist*offset, cy=(y1+y2)/2+(x2-x1)/dist*offset;
      d=`M${x1} ${y1} Q${cx} ${cy} ${x2} ${y2}`;
      mx=0.25*x1+0.5*cx+0.25*x2; my=0.25*y1+0.5*cy+0.25*y2;
    }
    const color=['#0a6d65','#3b66b0','#9a5c1c'][ci];
    const label=measured?`${seg.rtt_ms.toFixed(1)}ms`:isProbing?'测量中…':isErr?shortErrPill(seg.reason):'未测';
    const tipState=measured?label+(seg.method&&` ${seg.method.toUpperCase()}`):isErr?seg.reason||'不可达':label;
    const tip=esc(`链 ${ci+1} · ${seg.fromLabel} → ${seg.toLabel} · ${tipState} (${seg.family.toUpperCase()})`);
    lines.push(`<path class="net-seg ${measured||isProbing?state:'unmeasured'}${isErr?' is-err':''} is-c${ci}${ev.chain.id===obs.activeChain?' on':''}" stroke="${isErr?'#b9655c':color}" vector-effect="non-scaling-stroke" d="${d}" data-net-tip="${tip}"/>`);
    const ph=20*k, pw=Math.max(44,label.length*(/[\u4e00-\u9fff]/.test(label)?10.2:6.4)+16)*k, fs=10.5*k;
    const [txtCls,txtFill]=measured?['is-ok','#124e48']:isProbing?['is-probing','#0a6d65']:isErr?['is-err','#a6453c']:['is-idle','#68827a'];
    pills.push(`<g class="net-pill-g" transform="translate(${mx.toFixed(2)} ${my.toFixed(2)})" data-net-tip="${tip}"><rect class="net-pill-rect ${isProbing||isErr?txtCls:`is-c${ci}`}" x="${(-pw/2).toFixed(2)}" y="${(-ph/2).toFixed(2)}" width="${pw.toFixed(2)}" height="${ph.toFixed(2)}" rx="${(ph/2).toFixed(2)}" fill="#fff" stroke="${isErr?'#d4837a':color}" stroke-width="1.25" vector-effect="non-scaling-stroke"/><text class="net-pill-txt ${txtCls}" y="${(fs*0.35).toFixed(2)}" text-anchor="middle" font-size="${fs.toFixed(2)}" font-weight="700" fill="${txtFill}">${esc(label)}</text></g>`);
  }));
  const dotsSvg=[...dots.values()].map(p=>{
    const [x,y]=proj.toXY(p.lon,p.lat);
    const r=(4.2*k).toFixed(2), fs=11.5*k;
    const dot=p.origin?`<circle class="net-dot-origin" r="${r}" fill="#172723"/>`:`<circle class="net-dot-node" r="${r}" fill="#fff" stroke="#22443c" stroke-width="1.8" vector-effect="non-scaling-stroke"/>`;
    return `<g transform="translate(${x.toFixed(2)} ${y.toFixed(2)})">${dot}<text class="net-dot-label" x="${((p.origin?-8:8)*k).toFixed(2)}" y="${(fs*0.35).toFixed(2)}" text-anchor="${p.origin?'end':'start'}" font-size="${fs.toFixed(2)}" font-weight="600" fill="#1d3630" paint-order="stroke" stroke="#fff" stroke-width="${(3*k).toFixed(2)}">${esc(p.label)}</text></g>`;
  }).join('');
  const banner=probing.length?`<div class="net-probe-banner" role="status"><i class="probe-dot" aria-hidden="true"></i><span>${esc(probing[0])}</span></div>`:'';
  return `<div class="net-map-stage" id="net-map-stage"><svg viewBox="${[proj.vx,proj.vy,proj.vw,proj.vh].map(v=>v.toFixed(1)).join(' ')}" role="img" aria-label="组网路线地图">${land('')}${proj.usePacific?land(' transform="translate(900 0)"'):''}${lines.join('')}${dotsSvg}${pills.join('')}</svg><div class="net-map-ctl"><button type="button" data-net-map="mode">${obs.mapOverview?'聚焦路线':'世界全貌'}</button><button type="button" data-net-map="full" aria-label="全屏">⛶</button></div><div class="net-map-tip" id="net-map-tip" role="status"></div>${banner}<div class="net-map-legend"><span><i class="nm-solid"></i>已测</span><span><i class="nm-dash"></i>测量中 / 未测</span><span><i class="nm-origin"></i>起点</span></div></div>`;
}

function chainLegHtml(seg){
  if(!seg)return '<div class="chain-leg"><i></i><span class="muted">等待起点</span></div>';
  const probing=seg.state==='probing';
  let text='<span class="muted">未测分段</span>';
  if(probing)text='<span class="chain-probing"><b class="probe-dot" aria-hidden="true"></b>测量中…</span>';
  else if(seg.state==='error')text=`<span class="chain-err">${esc(seg.reason||'目标不可达')}</span>`;
  else if(seg.rtt_ms!==null){
    text=`<b>${seg.rtt_ms.toFixed(1)}ms</b>${seg.peak_ms!==null?` <em class="chain-peak">晚高峰 ${seg.peak_ms.toFixed(1)}ms</em>`:''}${seg.method?` <em class="chain-method">${esc(seg.method.toUpperCase())}</em>`:''}${seg.loss_pct>0?` <em class="chain-loss">丢包 ${seg.loss_pct.toFixed(0)}%</em>`:''}`;
  }
  return `<div class="chain-leg${probing?' is-probing':''}"><i></i><span>${text} <small class="muted">${seg.family.toUpperCase()}</small></span></div>`;
}

/* One of a chain's three pickers: origin province, origin carrier, destination. */
function chainPicker(name,chain,label,text,popover,{box='',btn='',id=''}={}){
  const key=`${name}:${chain.id}`, open=obs.netMenu===key;
  return `<div class="net-dd-box${box}"><button type="button" class="net-dd-btn${btn}${chain[name]?' has-val':''}${open?' is-open':''}"${id} data-net-menu-toggle="${key}" aria-expanded="${open}" aria-label="${label}"><span class="net-dd-txt">${text}</span><span class="net-dd-caret" aria-hidden="true">▾</span></button>${open?popover():''}</div>`;
}

function chainCard(ev,idx){
  const {chain,dest,nodes,segments}=ev, id=chain.id, many=obs.chains.length>1;
  const total=ev.total!==null?`<strong>${ev.total.toFixed(1)}ms</strong>`
    :ev.hasProbing?'<strong class="muted-ms is-probing">测量中…</strong>'
    :nodes.length&&chain.origin&&chain.carrier?'<strong class="muted-ms">尚缺分段</strong>'
    :'<strong class="muted-ms is-hint">选起点和终点后显示总延迟</strong>';
  const stops=nodes.map((n,i)=>{
    const isDest=n===dest;
    const actions=isDest
      ?`<button type="button" class="fam-chip" data-chain-dest-fam="${id}">${chain.destFamily.toUpperCase()}</button><button type="button" class="mini-btn" data-chain-clear-dest="${id}" aria-label="移除终点">×</button>`
      :`<button type="button" class="fam-chip" data-chain-fam="${id}:${n.id}">${legFamily(chain,n).toUpperCase()}</button><button type="button" class="mini-btn" data-chain-up="${id}:${n.id}"${i===0?' disabled':''} aria-label="上移">↑</button><button type="button" class="mini-btn" data-chain-del="${id}:${n.id}" aria-label="移除">×</button>`;
    return `${chainLegHtml(segments[i])}<div class="chain-stop"><span class="stop-dot"></span><div class="stop-body"><div class="stop-title">${flag(n)}<b>${esc(n.location||'未标地区')}</b><small>${esc(n.name)}${isDest?' · 终点':''}</small></div><div class="stop-actions">${actions}</div></div></div>`;
  }).join('');

  const clear=(name,text)=>chain[name]?`<button type="button" class="net-dd-clear" data-net-pick-${name}="${id}:">${text}</button>`:'';
  const origin=chainPicker('origin',chain,'起点省份',chain.origin?`<span class="mon-pin-ico" aria-hidden="true">⌖</span> ${esc(chain.origin)}`:'选择起点省份',
    ()=>`<div class="net-dd-pop net-dd-prov" role="dialog" aria-label="选择起点省份">${clear('origin','清除省份选择')}${provinceButtons('data-net-pick-origin',chain.origin,{prefix:`${id}:`})}</div>`);
  const carrier=chainPicker('carrier',chain,'起点运营商',chain.carrier?`<i class="sw ${CARRIER_META[chain.carrier].sw}"></i> ${chain.carrier}`:'运营商',
    ()=>`<div class="net-dd-pop net-dd-list" role="listbox" aria-label="选择起点运营商">${CARRIER_LIST.map(c=>`<button type="button" class="net-dd-opt${c===chain.carrier?' on':''}" data-net-pick-carrier="${id}:${c}"><i class="sw ${CARRIER_META[c].sw}"></i><span>${c}</span></button>`).join('')}${clear('carrier','清除选择')}</div>`);
  const candidates=state.nodes.filter(n=>!chain.hops.includes(n.id));
  const destPicker=chainPicker('dest',chain,'选择落地终点',dest?`${flag(dest)}<span>${esc(dest.name)}</span><small class="muted">· ${esc(dest.location||'未标地区')}</small>`:'＋ 选择终点（落地机）',
    ()=>`<div class="net-dd-pop net-dd-dest" role="listbox" aria-label="选择落地终点">${candidates.map(n=>`<button type="button" class="net-dd-node${n===dest?' on':''}" data-net-pick-dest="${id}:${n.id}">${flag(n)}<span class="net-dd-node-name">${esc(n.name)}</span><small class="net-dd-node-loc">${esc(n.location||'未标地区')}</small></button>`).join('')||'<div class="net-dd-empty">暂无可选已发布机器</div>'}${clear('dest','取消终点')}</div>`,
    {box:' net-dd-full',id:id===obs.activeChain?' id="net-dest"':''});
  const reprobe=nodes.length>=2?`<button type="button" class="btn sm" data-reprobe-chain="${id}"${ev.hasProbing?' disabled':''} title="重新实时测量此链路的机器间延迟">${ev.hasProbing?'测量中…':'重测'}</button>`:'';
  const remove=many?`<button type="button" class="btn sm" data-remove-chain="${id}">移除</button>`:'';
  const empty=!(chain.origin||chain.carrier||chain.hops.length||chain.dest);

  return `<section class="card live-card chain-card${id===obs.activeChain?' is-active':''}${obs.netMenu.endsWith(`:${id}`)?' has-menu':''}" data-select-chain="${id}"><div class="chain-head"><div>${many?`<span class="chain-tag">链 ${idx+1}</span>`:''}${total}${ev.peakTotal!==null?`<div class="chain-peak">晚高峰 ${ev.peakTotal.toFixed(1)}ms</div>`:''}</div><div class="flex">${reprobe}${remove}${empty?'':`<button type="button" class="btn sm" data-clear-chain="${id}">清空</button>`}</div></div><div class="chain-timeline"><div class="chain-stop"><span class="stop-dot origin"></span><div class="stop-origin-pick">${origin}${carrier}</div></div>${stops}</div><div class="chain-foot"><button type="button" class="chain-add-btn" data-chain-pick="${id}">⊕ 添加中转机器</button>${destPicker}</div></section>`;
}

function renderNetworkView(){
  const evaluated=obs.chains.map(evalChain);
  return `<div class="nhead live-detail-head"><h1>中转组网计算器</h1><p class="muted">把几台机器串起来，算出整条线路的延迟。</p></div><div class="net-v2-grid"><div class="net-v2-left">${evaluated.map(chainCard).join('')}${obs.chains.length<3?'<button type="button" class="chain-compare-add" id="net-add-chain">＋ 再算一条对比</button>':''}</div><div class="net-v2-right">${renderChainMap(evaluated)}</div></div><dialog class="live-dialog" id="relay-dialog"><div class="between"><h3>添加中转机器</h3><button class="btn sm" type="button" id="relay-close">关闭</button></div><input id="relay-search" class="field" placeholder="搜索机器或地区" aria-label="搜索中转机器"><div id="relay-items"></div><div class="between"><small class="muted" id="relay-count"></small><button type="button" class="btn pri" id="relay-apply">确认选择</button></div></dialog>`;
}

/* Forget everything kept about machines that are no longer published. */
function pruneDeletedNodes(validIds){
  for(const cache of [obs.latencyCache,obs.routeCache,obs.speedCache,obs.ovViewByNode]){
    for(const key of cache.keys())if(!validIds.has(Number(String(key).split(':')[0])))cache.delete(key);
  }
  for(const key of obs.peerProbes.keys()){
    if(!key.split(':')[0].split('->').every(id=>validIds.has(Number(id))))obs.peerProbes.delete(key);
  }
  const before=JSON.stringify(obs.chains);
  for(const c of obs.chains){
    c.hops=c.hops.filter(id=>validIds.has(id));
    if(!validIds.has(Number(c.dest)))c.dest='';
  }
  if(JSON.stringify(obs.chains)!==before)saveChains();
}

/* ---------- Latency card on the overview tab ---------- */
function sparklineSvg(points,wide,color='var(--ds-data)',gradientId=''){
  const w=wide?540:180, h=wide?52:34;
  const svg=body=>`<svg class="ov-spark${wide?' is-wide':''}" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-hidden="true">${body}</svg>`;
  const ok=points.filter(isOkPoint);
  if(ok.length<2)return svg(`<path d="M2 ${(h*0.68).toFixed(1)} H${w-2}" fill="none" stroke="#dce8e3" stroke-width="1.3" stroke-dasharray="3 3"/>`);
  const vals=ok.map(p=>p.rtt_ms), lo=Math.min(...vals), span=Math.max(4,Math.max(...vals)-lo);
  const t0=ok[0].at, tSpan=Math.max(1,ok.at(-1).at-t0), padY=wide?6:4;
  const x=p=>(2+(p.at-t0)/tSpan*(w-4)).toFixed(1);
  const coords=ok.map(p=>`${x(p)},${(h-padY-(p.rtt_ms-lo)/span*(h-padY*2)).toFixed(1)}`).join(' ');
  const fill=wide&&gradientId
    ?`<defs><linearGradient id="${gradientId}" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="${color}" stop-opacity="0.18"/><stop offset="100%" stop-color="${color}" stop-opacity="0.01"/></linearGradient></defs><polygon fill="url(#${gradientId})" points="${x(ok[0])},${h-2} ${coords} ${x(ok.at(-1))},${h-2}"/>`
    :'';
  return svg(`${fill}<polyline fill="none" stroke="${color}" stroke-width="${wide?1.85:1.65}" stroke-linejoin="round" stroke-linecap="round" points="${coords}"/>`);
}

/* What the card shows: the visitor's choice for this machine, else what the admin pinned. */
function resolveOverviewView(node){
  const customList=nodeCustomList(node), cnEnabled=isNodeCnEnabled(node);
  const view={mode:'cn',both:customList.length>0&&cnEnabled,customList,picked:[],activeTargetId:null,isAll:false};
  if(!customList.length)return cnEnabled?view:{...view,mode:'none'};
  const chosen=obs.ovViewByNode.get(node.id), pinned=node.overview_latency;
  if(cnEnabled&&(chosen||pinned)?.mode!=='custom')return view;
  view.mode='custom';
  const one=customList.filter(c=>c.target_id===chosen?.targetId);
  if(one.length)return {...view,picked:one,activeTargetId:one[0].target_id};
  if(chosen?.targetId==='all')return {...view,picked:customList.slice(0,6),isAll:true};
  const kept=customList.filter(c=>pinned?.target_ids.includes(c.target_id));
  const picked=(kept.length?kept:customList).slice(0,6);
  return {...view,picked,activeTargetId:picked.length===1?picked[0].target_id:null,isAll:!kept.length};
}

function renderOverviewCustomMenu(node,view){
  const rows=view.customList.map((c,i)=>{
    const ms=c.last_ms??c.median_ms;
    const msTxt=isNum(ms)?`${Math.round(ms)} ms`:isNum(c.fail_rate)?'不可达':'待测';
    return `<button type="button" class="ov-custom-opt${view.activeTargetId===c.target_id?' on':''}" data-ov-pick-custom="${node.id}:${c.target_id}"><span class="ov-custom-opt-l"><i class="mon-sw ${customColor(i).sw}" aria-hidden="true"></i><b>${esc(c.name)}</b>${c.family==='ipv6'?'<em class="ov-lat-proto is-v6">IPv6</em>':''}</span><span class="ov-custom-opt-r">${msTxt}</span></button>`;
  }).join('');
  const allRow=view.customList.length>1
    ?`<button type="button" class="ov-custom-opt is-all${view.isAll?' on':''}" data-ov-pick-custom="${node.id}:all"><span class="ov-custom-opt-l"><b>全部自定义</b><small class="muted">最多展示 6 项</small></span><span class="ov-custom-opt-r">${view.customList.length} 项</span></button>`
    :'';
  return `<div class="ov-custom-pop" role="dialog" aria-label="选择自定义延迟目标">${allRow}${rows}</div>`;
}

/* One column: title, latest latency, trend, loss. */
function overviewColumn(cls,title,ms,failRate,spark,{extra='',note='',idle='还没有数据'}={}){
  const lossy=failRate>=1?' is-loss':'';
  const value=isNum(ms)?`<div class="ov-lat-val${lossy}"><b>${Math.round(ms)}</b><span>ms</span>${extra}</div>`
    :isNum(failRate)?'<div class="ov-lat-val is-loss is-fail"><b>×</b><span>不可达</span></div>'
    :'<div class="ov-lat-val is-na"><b>—</b></div>';
  const loss=isNum(failRate)?`<div class="ov-lat-loss${lossy}">丢包 ${failRate.toFixed(1)}%${note}</div>`:`<div class="ov-lat-loss">${idle}</div>`;
  return `<div class="ov-lat-col${cls}"><div class="ov-lat-car">${title}</div>${value}${spark}${loss}</div>`;
}

function renderOverviewLatencyCard(node){
  const view=resolveOverviewView(node);
  if(view.mode==='none')return '';
  const custom=view.mode==='custom';
  const modeSeg=view.both?tabList('data-ov-lat-mode',[[`${node.id}:custom`,'自定义'],[`${node.id}:cn`,'国内三网']],`${node.id}:${view.mode}`,'seg tight ov-lat-seg','概览延迟视角'):'';
  const card=(ctl,body,cls='')=>`<section class="card live-card ov-lat-card${cls}" id="ov-lat-card" data-ov-node="${node.id}" data-ov-mode="${view.mode}"><div class="ov-lat-head"><h3>延迟</h3><div class="ov-lat-right">${modeSeg}${ctl}<button type="button" class="ov-more-btn" data-ov-jump-detail="${view.mode}" aria-label="查看完整${custom?'自定义':''}延迟监测">›</button></div></div>${body}</section>`;
  const grid=(cols,many)=>`<div class="ov-lat-grid${cols.length<3?` is-c${cols.length}`:many?' is-multi':''}">${cols.join('')}</div>`;

  if(custom){
    const entry=obs.latencyCache.get(latKey(node.id,'24h','ipv4','custom'));
    const wide=view.picked.length===1;
    const cols=view.picked.map(c=>{
      const color=customColor(view.customList.indexOf(c));
      const detail=entry?.data?.custom_targets?.find(t=>t.target_id===c.target_id), st=detail?.stats||{};
      const avg=st.avg_ms??st.median_ms??c.median_ms;
      const figures=[isNum(avg)&&`24h 均 ${Math.round(avg)} ms`,isNum(st.jitter_ms)&&`抖动 ${st.jitter_ms.toFixed(1)} ms`].filter(Boolean).join(' · ');
      const title=`<i class="mon-sw ${color.sw}" aria-hidden="true"></i><span class="ov-lat-cname">${esc(c.name)}</span>${(detail?.family||c.family)==='ipv6'?'<span class="ov-lat-proto is-v6">IPv6</span>':''}`;
      return overviewColumn(' is-custom',title,c.last_ms??st.last_ms??st.median_ms??c.median_ms,st.fail_rate??c.fail_rate,
        sparklineSvg(detail?.points||[],wide,color.color,`ovsp-${node.id}-${c.target_id}`),
        {extra:wide&&figures?`<span class="ov-lat-extra">${figures}</span>`:'',note:wide?' · 最近 24 小时':'',idle:entry?.loading?'正在读取…':undefined});
    });
    const label=wide?view.picked[0].name:view.isAll?`全部自定义 (${cols.length})`:`已选 ${cols.length} 项`;
    return card(dropdown('ovCustom','ov-prov-btn',label,()=>renderOverviewCustomMenu(node,view),'★'),grid(cols,true));
  }

  const fam=state.family.toLowerCase(), summary=node.network_summary?.cn||{};
  const cnList=obs.latencyCache.get(latKey(node.id,'24h',fam,'cn'))?.data?.cn_targets||[];
  const picked=obs.tempOvProv, checked=obs.cnDisplayPairs;
  const pairs=picked?CARRIERS.map(carrier=>({region:picked,carrier})):checked.slice(0,6);
  const checkedProvs=[...new Set(checked.map(x=>x.region))];
  const onlyProv=checkedProvs.length===1?checkedProvs[0]:'';
  const label=picked||(onlyProv&&checked.length===3?onlyProv:`已选三网 (${pairs.length}${checked.length>6?'/'+checked.length:''})`);
  const provPicker=dropdown('ovProv','ov-prov-btn',label,()=>{
    const measured=new Set([...cnList.map(t=>t.region),...Object.keys(summary)]);
    const groups=PROVINCE_GROUPS.map(([name,list])=>[name,list.filter(p=>!measured.size||measured.has(p))]).filter(([,list])=>list.length);
    return provincePopover('','选择延迟观测省份','data-ov-pick-prov',picked||onlyProv,{groups,reset:picked&&'恢复默认省份'});
  });
  const famSeg=`<div class="seg tight ov-fam-seg" role="group" aria-label="国内三网协议族">${['IPv4','IPv6'].map(f=>`<button type="button" data-setting="family" data-value="${f}" aria-pressed="${state.family===f}" class="${state.family===f?'on':''}">${f.slice(2)}</button>`).join('')}</div>`;
  if(fam==='ipv6'&&(node.ipv6_egress===false||node.ipv6_configured===false)&&!cnList.some(t=>isNum(t.stats?.median_ms))){
    return card(famSeg+provPicker,'<div class="ov-nov6-banner"><span>这台机器没有公网 IPv6</span><button type="button" class="nov6-switch-btn" data-switch-global-v4>切换到 IPv4</button></div>');
  }
  const wide=pairs.length===1;
  const named=new Set(pairs.map(x=>x.region)).size>1||(!picked&&checked.length!==3);
  return card(famSeg+provPicker,grid(pairs.map(({region,carrier})=>{
    const target=cnList.find(t=>t.region===region&&t.carrier===carrier);
    const slot=summary[region]?.[carrier]?.[fam], sum=slot?.[state.window==='晚高峰'?'peak':'all'];
    const place=esc(region+carrier);
    const route=slot?.route_label?` <button type="button" class="ov-route-chip is-link" data-jump-route="${node.id}|${esc(region)}|${carrier}|${fam}" title="查看 ${place} 回程路由详情">${esc(slot.route_label)}</button>`:'';
    return overviewColumn('',(named?place:carrier)+route,sum?.last_ms??sum?.median_ms??target?.stats?.median_ms,sum?.fail_rate??target?.stats?.fail_rate,sparklineSvg(target?.points||[],wide));
  }),pairs.length>3));
}

/* What each tab of the machine page shows and what it has to read first. */
const panes={
  latency:{
    render:renderLatencyBox,
    load(node,force){
      const mode=resolveLatencyMode(node);
      if(mode==='none')return null;
      const read=fetchLatency(node.id,obs.latRange,mode==='custom'?'ipv4':obs.latFamily,mode,force);
      return mode==='cn'?Promise.all([ensureProvinceMap(),read]):read;
    },
  },
  intl:{render:renderIntlBox,load:(node,force)=>fetchLatency(node.id,'24h',obs.intlFamily,'intl',force)},
  speed:{render:renderSpeedBox,load:(node,force)=>fetchSpeedtests(node.id,'ipv4',force)},
  routes:{render:renderRoutesBox,load:(node,force)=>fetchRoutes(node.id,force)},
};
function loadOverview(node,force){
  const {mode}=resolveOverviewView(node);
  return mode==='none'?null:fetchLatency(node.id,'24h',mode==='custom'?'ipv4':state.family.toLowerCase(),mode,force);
}

window.LiveObs={
  obs,panes,loadOverview,renderOverviewLatencyCard,renderNetworkView,
  unpackPoints,cutPeakValues,niceAxisTop,lossAxisTop,lossOf,
  fetchSpeedtests,fetchMatrix,saveChains,syncPeerProbes,stopPeerPoll,ingestRealtimePeerProbes,pruneDeletedNodes,
  resolveLatencyMode,resolveOverviewView,
  handleChartHover,clearChartHover,highlightSeries,handleSpeedBarHover,
  syncSliderDom,startSliderDrag,moveSliderDrag,handleChartWheel,resetZoom,redrawZoomedChart,
  setOverviewMode(nodeId,mode){
    const prev=obs.ovViewByNode.get(nodeId);
    obs.ovViewByNode.set(nodeId,{mode,targetId:mode==='custom'&&prev?.mode==='custom'?prev.targetId:null});
    obs.menu='';
  },
  pickOverviewCustom(nodeId,target){
    obs.ovViewByNode.set(nodeId,{mode:'custom',targetId:target==='all'?target:Number(target)});
    obs.menu='';
  },
  setCnDisplay(pairs){
    obs.cnDisplayPairs=pairs;
    const shown=new Set(pairs.map(lineKey));
    for(const key of obs.cnHidden)if(!shown.has(key))obs.cnHidden.delete(key);
  },
  setTempLatencyProv(prov){
    obs.tempLatProv=prov;
    obs.latRegion=prov;
    obs.menu='';
  },
  setCustomAllVisible(nodeId,show){
    const targets=obs.latencyCache.get(latKey(nodeId,obs.latRange,'ipv4','custom'))?.data?.custom_targets||[];
    for(const t of targets)obs.customHidden[show?'delete':'add'](t.target_id);
  },
  openCustomLatency(){
    obs.latSource='custom';
    resetZoom();
  },
  togglePin(region,carrier){
    const at=obs.pinned.findIndex(p=>p.region===region&&p.carrier===carrier);
    if(at>=0)obs.pinned.splice(at,1);
    else if(obs.pinned.length<MAX_PINNED&&!(region===obs.latRegion&&obs.latCarriers.has(carrier)))obs.pinned.push({region,carrier});
    if(at<0&&obs.pinned.length>=MAX_PINNED)obs.menu='';
  },
  addPinAll(region){
    for(const carrier of CARRIERS){
      if(obs.pinned.length>=MAX_PINNED)break;
      if(region===obs.latRegion&&obs.latCarriers.has(carrier))continue;
      if(!obs.pinned.some(p=>p.region===region&&p.carrier===carrier))obs.pinned.push({region,carrier});
    }
    obs.menu='';
  },
  /* Follow the site-wide province, address family and time window. */
  syncFromSite(){
    if(state.site)obs.latRegion=state.site;
    obs.latFamily=state.family.toLowerCase();
    obs.mapWindow=state.window==='晚高峰'?'peak':'all';
  },
  openRouteFor(region,carrier,family){
    Object.assign(obs,{routeDir:'return',routeProto:'tcp',routeFamily:family,routeRegion:region,routeCarrier:carrier,menu:''});
  },
};
})();
