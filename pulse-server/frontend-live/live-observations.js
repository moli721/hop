'use strict';
/* Real observations UI: PickMyVPS-parity continuous monitor with regional latency matrix popover, cross-province pin compare (max 3), 3-mode Y-axis (全局/从0起/自适应), peak smoothing, draggable thumbnail range slider + wheel anchor zoom, pulse loss strips, 31-province China map + ranking, Intl quality bars, MTR return routes, and chained route calculator. */
(function(){
const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmtMs=v=>typeof v==='number'&&Number.isFinite(v)?`${v.toFixed(1)} ms`:'未采集';
const fmtShortMs=v=>typeof v==='number'&&Number.isFinite(v)?`${v.toFixed(1)}ms`:'—';
const fmtPct=v=>typeof v==='number'&&Number.isFinite(v)?`${v.toFixed(1)}%`:'—';
const fmtDate=v=>typeof v==='number'&&v>0?new Date(v*1000).toLocaleString('zh-CN',{hour12:false}):'未采集';
const fmtAxisTime=(v,winSec)=>{
  if(typeof v!=='number'||v<=0)return '';
  const d=new Date(v*1000);
  const pad=n=>String(n).padStart(2,'0');
  if(winSec>86400)return `${pad(d.getMonth()+1)}/${pad(d.getDate())}`;
  return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
};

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
const CUSTOM_PALETTE=[
  {color:'#e14b86',sw:'sw-c0',cls:'c0'},
  {color:'#e06c38',sw:'sw-c1',cls:'c1'},
  {color:'#c58812',sw:'sw-c2',cls:'c2'},
  {color:'#799f18',sw:'sw-c3',cls:'c3'},
  {color:'#10b981',sw:'sw-c4',cls:'c4'},
  {color:'#0ea5c6',sw:'sw-c5',cls:'c5'},
  {color:'#3b82f6',sw:'sw-c6',cls:'c6'},
  {color:'#7c3aed',sw:'sw-c7',cls:'c7'},
  {color:'#c026d3',sw:'sw-c8',cls:'c8'},
  {color:'#0f766e',sw:'sw-c9',cls:'c9'},
];
const REGION_GROUPS=[
  ['华北',['北京','天津','河北','山西','内蒙古']],
  ['东北',['辽宁','吉林','黑龙江']],
  ['华东',['上海','江苏','浙江','安徽','福建','江西','山东']],
  ['华中',['河南','湖北','湖南']],
  ['华南',['广东','广西','海南']],
  ['西南',['重庆','四川','贵州','云南','西藏']],
  ['西北',['陕西','甘肃','青海','宁夏','新疆']],
];
const Y_MODES=[
  {value:'global',label:'全局',tip:'锁定全部线路与完整时段的纵轴上限，从 0 起；隐藏线路或横向缩放都不跳轴'},
  {value:'zero',label:'从0起',tip:'从 0 ms 起，上限跟随当前可见线路与当前缩放区间动态调整'},
  {value:'auto',label:'自适应',tip:'上下界紧贴当前可见线路与缩放区间的实际波动范围，方便看细微抖动'},
];
const CARRIER_LIST=['电信','联通','移动','教育网'];
const LAT_RANGE_TABS = [['live','实时'],['4h','4h'],['24h','24h'],['7d','7d'],['30d','30d']];
const MAX_PINNED=3;
const MIN_ZOOM_SPAN=0.04;

const obs={
  latencyCache:new Map(),
  routeCache:new Map(),
  speedCache:new Map(),
  matrix:null,
  matrixAt:0,
  matrixEtag:'',
  latRange:'4h',
  latFamily:'ipv4',
  latSource:'auto',   // 'auto' | 'custom' | 'cn'
  customHidden:new Set(),
  cnDisplayPairs:[],  // [{name, region, carrier}] configured globally in admin
  cnHidden:new Set(),
  tempOvProv:'',      // visitor temporary province override on overview card
  tempLatProv:'',     // visitor temporary province override on latency tab
  latRegion:'',
  latCarriers:new Set(['电信','联通','移动']),
  pinned:[],          // [{region, carrier}] max 3
  provMenuOpen:false,
  ovProvMenuOpen:false, // overview card province grid popover
  ovCustomMenuOpen:false, // overview card custom target selector popover
  ovViewByNode:new Map(), // nodeId -> {mode:'custom'|'cn', targetId:null|number}
  pinMenuOpen:false,
  netMenu:'',           // active network chain dropdown ('origin:1' | 'carrier:1' | 'dest:1')
  yMode:'global',     // 'global' -> 'zero' -> 'auto' (default 'global', matching LuminaPlus v1.6.0)
  latMetric:'latency', // 'latency' | 'loss' (LuminaPlus 延迟 / 丢包率 tabs)
  smooth:false,       // 削峰平滑
  connectGaps:false,  // 断点连线
  showExtrema:true,   // 极值标记
  chartOptsOpen:false, // 图表选项 popover
  zoom:{start:0,end:1},
  sliderDrag:null,
  lastRenderCtx:null, // {nodeId, activeSeries, allScopeSeries, nowTs, winSec}
  hoverSeriesKey:'',
  chartModel:null,
  mapCarrier:'综合',
  mapWindow:'all',
  intlGroup:'AWS',
  intlFamily:'ipv4',
  intlRoundOffset:0,
  speedDir:'return',
  speedFamily:'ipv4',
  speedRoundOffset:0,
  speedRegion:'全部',
  speedCarrier:'全部',
  speedProvMenuOpen:false,
  routeDir:'return',
  routeMode:'hop',
  routeProto:'tcp',
  routeFamily:'ipv4',
  routeRegion:'',
  routeCarrier:'',
  routeProvMenuOpen:false,
  routeProtoMenuOpen:false,
  routeChangesExpanded:false,
  routeChangesNodeId:0,
  chains:[{id:1,origin:'',carrier:'',hops:[],dest:'',destFamily:'ipv4',hopFamily:{}}],
  activeChain:1,
  nextChainId:2,
  mapOverview:false,
  pickerChain:null,
  pickerDraft:[],
  peerProbes:new Map(),
  peerPollTimer:0,
  peerRenderCb:null,
};
const PEER_CACHE_MS=90000;
const PEER_ERR_COOLDOWN_MS=15000;
const CHAINS_STORAGE_KEY='pulse.live.chains.v1';

function sanitizeSavedChains(raw){
  if(!raw||typeof raw!=='object'||!Array.isArray(raw.chains)||!raw.chains.length)return null;
  const cleaned=[];
  let maxId=0;
  for(const item of raw.chains.slice(0,3)){
    if(!item||typeof item!=='object')continue;
    const id=Number.isSafeInteger(item.id)&&item.id>0?item.id:(maxId+1);
    if(cleaned.some(c=>c.id===id))continue;
    maxId=Math.max(maxId,id);
    const origin=typeof item.origin==='string'?item.origin.trim().slice(0,16):'';
    const carrier=typeof item.carrier==='string'&&CARRIER_LIST.includes(item.carrier)?item.carrier:'';
    const hops=Array.isArray(item.hops)?[...new Set(item.hops.filter(h=>Number.isSafeInteger(h)&&h>0))].slice(0,8):[];
    const destNum=Number(item.dest);
    const dest=item.dest!==''&&Number.isSafeInteger(destNum)&&destNum>0&&!hops.includes(destNum)?String(destNum):'';
    const destFamily=item.destFamily==='ipv6'?'ipv6':'ipv4';
    const hopFamily={};
    if(item.hopFamily&&typeof item.hopFamily==='object'){
      for(const h of hops){
        if(item.hopFamily[h]==='ipv6'||item.hopFamily[String(h)]==='ipv6')hopFamily[h]='ipv6';
        else if(item.hopFamily[h]==='ipv4'||item.hopFamily[String(h)]==='ipv4')hopFamily[h]='ipv4';
      }
    }
    cleaned.push({id,origin,carrier,hops,dest,destFamily,hopFamily});
  }
  if(!cleaned.length)return null;
  const activeChain=cleaned.some(c=>c.id===raw.activeChain)?raw.activeChain:cleaned[0].id;
  const nextChainId=Math.max(maxId+1,Number.isSafeInteger(raw.nextChainId)?raw.nextChainId:maxId+1);
  return {chains:cleaned,activeChain,nextChainId,mapOverview:Boolean(raw.mapOverview)};
}
function loadChains(){
  try{
    const parsed=sanitizeSavedChains(JSON.parse(localStorage.getItem(CHAINS_STORAGE_KEY)||'null'));
    if(!parsed)return;
    obs.chains=parsed.chains;
    obs.activeChain=parsed.activeChain;
    obs.nextChainId=parsed.nextChainId;
    obs.mapOverview=parsed.mapOverview;
  }catch{}
}
function saveChains(){
  try{
    localStorage.setItem(CHAINS_STORAGE_KEY,JSON.stringify({
      chains:obs.chains,
      activeChain:obs.activeChain,
      nextChainId:obs.nextChainId,
      mapOverview:obs.mapOverview,
    }));
  }catch{}
}
loadChains();
let provinceMapPromise=null;
function ensureProvinceMap(){
  if(typeof window.provinceShapes!=='undefined'&&Array.isArray(window.provinceShapes))return Promise.resolve(true);
  if(provinceMapPromise)return provinceMapPromise;
  const src=document.documentElement?.dataset?.provinceMap||'/assets/province-map.js';
  provinceMapPromise=new Promise(resolve=>{
    const el=document.createElement('script');
    el.src=src;
    el.async=true;
    el.onload=()=>resolve(true);
    el.onerror=()=>{provinceMapPromise=null;resolve(false);};
    document.head.appendChild(el);
  });
  return provinceMapPromise;
}

function rttLevelClass(ms){
  if(ms===null||ms===undefined||!Number.isFinite(ms))return 'cn-lv0';
  if(ms<=50)return 'cn-lv1';
  if(ms<=100)return 'cn-lv2';
  if(ms<=150)return 'cn-lv3';
  if(ms<=200)return 'cn-lv4';
  if(ms<=250)return 'cn-lv5';
  return 'cn-lv6';
}

function rttColor(ms){
  if(ms===null||ms===undefined||!Number.isFinite(ms))return '#eef4f1';
  if(ms<=50)return '#57b894';
  if(ms<=100)return '#8fd0a9';
  if(ms<=150)return '#d9e38a';
  if(ms<=200)return '#f2c36b';
  if(ms<=250)return '#eb8d5a';
  return '#d65b52';
}

function qualityCellClass(p){
  if(!p)return 'ib-na';
  if(p.status==='failed')return 'ib-fail';
  if(p.status!=='ok'||typeof p.rtt_ms!=='number')return 'ib-na';
  if(p.rtt_ms<=40)return 'ib-g1';
  if(p.rtt_ms<=100)return 'ib-g2';
  if(p.rtt_ms<=195)return 'ib-g3';
  if(p.rtt_ms<=245)return 'ib-g4';
  return 'ib-g5';
}
const fmtMdHm=v=>{
  if(typeof v!=='number'||v<=0)return '—';
  const d=new Date(v*1000), pad=n=>String(n).padStart(2,'0');
  return `${pad(d.getMonth()+1)}/${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
};
const INTL_FLAG_SVGS={
  CN:'<rect width="24" height="16" fill="#de2910"/><polygon points="4.8,2.4 5.5,4.5 7.7,4.5 5.9,5.8 6.6,7.9 4.8,6.6 3,7.9 3.7,5.8 1.9,4.5 4.1,4.5" fill="#ffde00"/><circle cx="9.6" cy="2.6" r="0.8" fill="#ffde00"/><circle cx="11.2" cy="4.4" r="0.8" fill="#ffde00"/><circle cx="11.2" cy="6.8" r="0.8" fill="#ffde00"/><circle cx="9.6" cy="8.4" r="0.8" fill="#ffde00"/>',
  TW:'<rect width="24" height="16" fill="#fe0000"/><rect width="12" height="8.5" fill="#000095"/><circle cx="6" cy="4.25" r="2.2" fill="#fff"/>',
  KR:'<rect width="24" height="16" fill="#fff"/><circle cx="12" cy="8" r="3.8" fill="#cd2e3a"/><path d="M8.2 8a3.8 3.8 0 0 0 7.6 0a1.9 1.9 0 0 1-3.8 0a1.9 1.9 0 0 0-3.8 0Z" fill="#0047a0"/><path d="M4 3.5l2.5 2M17.5 5.5l2.5-2M4 12.5l2.5-2M17.5 10.5l2.5 2" stroke="#111" stroke-width="1.3"/>',
  MY:'<rect width="24" height="16" fill="#fff"/><path d="M0 1h24M0 3.3h24M0 5.6h24M0 7.9h24M0 10.2h24M0 12.5h24M0 14.8h24" stroke="#cc0001" stroke-width="1.2"/><rect width="12" height="8.6" fill="#010066"/><circle cx="5.4" cy="4.3" r="2.5" fill="#ffcc00"/><circle cx="6.4" cy="4.3" r="2.1" fill="#010066"/><circle cx="8.6" cy="4.3" r="1.1" fill="#ffcc00"/>',
  FR:'<rect width="8" height="16" fill="#002395"/><rect x="8" width="8" height="16" fill="#fff"/><rect x="16" width="8" height="16" fill="#ed2939"/>',
  NL:'<rect width="24" height="5.3" fill="#ae1c28"/><rect y="5.3" width="24" height="5.4" fill="#fff"/><rect y="10.7" width="24" height="5.3" fill="#21468b"/>',
  AU:'<rect width="24" height="16" fill="#00008b"/><rect width="11" height="8" fill="#012169"/><path d="M0 0L11 8M11 0L0 8" stroke="#fff" stroke-width="1.5"/><path d="M5.5 0V8M0 4H11" stroke="#fff" stroke-width="2.4"/><path d="M5.5 0V8M0 4H11" stroke="#cf142b" stroke-width="1.2"/><circle cx="5.5" cy="12" r="1.4" fill="#fff"/><circle cx="18" cy="4.5" r="0.9" fill="#fff"/><circle cx="15.5" cy="8" r="0.9" fill="#fff"/><circle cx="20.5" cy="7.5" r="0.9" fill="#fff"/><circle cx="18" cy="12" r="1" fill="#fff"/>',
  SG:'<rect width="24" height="8" fill="#ef3340"/><rect y="8" width="24" height="8" fill="#fff"/><circle cx="6.2" cy="4" r="2.6" fill="#fff"/><circle cx="7.1" cy="4" r="2.1" fill="#ef3340"/>',
  HK:'<rect width="24" height="16" fill="#de2910"/><circle cx="12" cy="8" r="3.4" fill="#fff"/><circle cx="12" cy="8" r="1.3" fill="#de2910"/>',
  TH:'<rect width="24" height="16" fill="#a51931"/><rect y="2.7" width="24" height="10.6" fill="#fff"/><rect y="5.3" width="24" height="5.4" fill="#2d2a4a"/>',
  ID:'<rect width="24" height="8" fill="#ce1126"/><rect y="8" width="24" height="8" fill="#fff"/>',
  IN:'<rect width="24" height="5.3" fill="#ff9933"/><rect y="5.3" width="24" height="5.4" fill="#fff"/><rect y="10.7" width="24" height="5.3" fill="#138808"/><circle cx="12" cy="8" r="1.8" fill="none" stroke="#000080" stroke-width="0.9"/>',
  CA:'<rect width="6" height="16" fill="#d80621"/><rect x="6" width="12" height="16" fill="#fff"/><rect x="18" width="6" height="16" fill="#d80621"/><polygon points="12,4 13.4,7.5 16,7.2 14,9.5 14.8,12 12,10.6 9.2,12 10,9.5 8,7.2 10.6,7.5" fill="#d80621"/>',
  MX:'<rect width="8" height="16" fill="#006847"/><rect x="8" width="8" height="16" fill="#fff"/><rect x="16" width="8" height="16" fill="#ce1126"/><circle cx="12" cy="8" r="1.8" fill="#8b5a2b"/>',
  IE:'<rect width="8" height="16" fill="#169b62"/><rect x="8" width="8" height="16" fill="#fff"/><rect x="16" width="8" height="16" fill="#ff883e"/>',
  CH:'<rect width="24" height="16" fill="#d52b1e"/><rect x="10" y="3.5" width="4" height="9" fill="#fff"/><rect x="7.5" y="6" width="9" height="4" fill="#fff"/>',
  IT:'<rect width="8" height="16" fill="#009246"/><rect x="8" width="8" height="16" fill="#fff"/><rect x="16" width="8" height="16" fill="#ce2b37"/>',
  ES:'<rect width="24" height="4" fill="#aa151b"/><rect y="4" width="24" height="8" fill="#f1bf00"/><rect y="12" width="24" height="4" fill="#aa151b"/>',
  SE:'<rect width="24" height="16" fill="#006aa7"/><rect x="7" width="3.2" height="16" fill="#fecc00"/><rect y="6.4" width="24" height="3.2" fill="#fecc00"/>',
  NZ:'<rect width="24" height="16" fill="#00247d"/><rect width="11" height="8" fill="#012169"/><path d="M0 0L11 8M11 0L0 8" stroke="#fff" stroke-width="1.6"/><path d="M5.5 0V8M0 4H11" stroke="#fff" stroke-width="2.4"/><path d="M5.5 0V8M0 4H11" stroke="#cf142b" stroke-width="1.2"/><circle cx="18" cy="5" r="1" fill="#cc142b"/><circle cx="18" cy="11.5" r="1.1" fill="#cc142b"/><circle cx="15.5" cy="8" r="0.9" fill="#cc142b"/><circle cx="20.5" cy="7.5" r="0.9" fill="#cc142b"/>',
  IL:'<rect width="24" height="16" fill="#fff"/><rect y="2" width="24" height="2" fill="#0038b8"/><rect y="12" width="24" height="2" fill="#0038b8"/><polygon points="12,5 14.6,9.5 9.4,9.5" fill="none" stroke="#0038b8" stroke-width="1"/><polygon points="12,11 14.6,6.5 9.4,6.5" fill="none" stroke="#0038b8" stroke-width="1"/>',
  AE:'<rect width="24" height="5.3" fill="#00732f"/><rect y="5.3" width="24" height="5.4" fill="#fff"/><rect y="10.7" width="24" height="5.3" fill="#000"/><rect width="6.5" height="16" fill="#ff0000"/>',
  ZA:'<rect width="24" height="8" fill="#e03c31"/><rect y="8" width="24" height="8" fill="#001489"/><polygon points="0,0 11,8 0,16" fill="#007749"/><rect y="6.2" width="24" height="3.6" fill="#007749"/><polygon points="0,3 6.8,8 0,13" fill="#000"/>',
  BR:'<rect width="24" height="16" fill="#009c3b"/><polygon points="12,2.2 21.5,8 12,13.8 2.5,8" fill="#ffdf00"/><circle cx="12" cy="8" r="3.1" fill="#002776"/>',
  SI:'<rect width="24" height="5.3" fill="#fff"/><rect y="5.3" width="24" height="5.4" fill="#005da4"/><rect y="10.7" width="24" height="5.3" fill="#ed1c24"/>',
  LU:'<rect width="24" height="5.3" fill="#ea141d"/><rect y="5.3" width="24" height="5.4" fill="#fff"/><rect y="10.7" width="24" height="5.3" fill="#51adfb"/>',
};
function intlFlagHtml(cc){
  const code=String(cc||'').trim().toUpperCase();
  if(!code)return '';
  const svg=liveFlagSvg(code.toLowerCase(),'intl-flag',18,12);
  if(svg)return svg;
  if(Object.hasOwn(INTL_FLAG_SVGS,code)){
    return `<svg class="intl-flag" viewBox="0 0 24 16" width="18" height="12" aria-label="${esc(code)}">${INTL_FLAG_SVGS[code]}</svg>`;
  }
  return `<span class="intl-cc">${esc(code)}</span>`;
}
const AWS_CONTINENT_ORDER=['亚洲','北美','欧洲','大洋洲 · 中东 · 非洲 · 南美'];

const latInflight=new Map();
const latKey=(nodeId,range,family,scope)=>`${nodeId}:${range}:${family}:${scope||'cn'}`;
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
  if(data?.point_format!=='v2')return data;
  for(const t of data.cn_targets||[])t.points=unpackPoints(t.points);
  for(const t of data.custom_targets||[])t.points=unpackPoints(t.points);
  for(const items of Object.values(data.intl_groups||{}))for(const it of items){it.points=unpackPoints(it.points);it.recent=unpackPoints(it.recent);}
  return data;
}

async function fetchLatency(nodeId,range,family,force=false,silent=false,scope='cn'){
  const key=latKey(nodeId,range,family,scope);
  const prev=obs.latencyCache.get(key);
  // Re-entering a tab while a slow request is still in flight must await that same
  // request; returning the bare "loading" entry left the pane stuck on 读取中 forever.
  if(prev?.loading&&latInflight.has(key))return latInflight.get(key);
  if(!force&&prev&&!prev.loading&&!prev.error&&Date.now()-prev.at<30000)return prev;
  if(prev?.data){
    obs.latencyCache.set(key,{...prev,loading:true});
  }else{
    obs.latencyCache.set(key,{loading:true,at:Date.now()});
  }
  const job=(async()=>{
    try{
      const r=await fetch(`/api/nodes/${nodeId}/latency?range=${range}&family=${family}&scope=${scope}&fmt=v2`,{credentials:'same-origin',cache:'no-store',redirect:'error'});
      if(!r.ok)throw Error(r.status===404?'节点暂无公开延迟观测':'延迟观测读取失败');
      const data=unpackLatency(await r.json());
      obs.latencyCache.set(key,{loading:false,at:Date.now(),data});
    }catch(e){
      if(prev?.data){
        obs.latencyCache.set(key,{...prev,loading:false});
      }else{
        obs.latencyCache.set(key,{loading:false,at:Date.now(),error:'网络较慢，延迟数据未能完整加载，请稍后重试'});
      }
    }finally{
      latInflight.delete(key);
    }
    return obs.latencyCache.get(key);
  })();
  latInflight.set(key,job);
  return job;
}

const routeInflight=new Map();
async function fetchRoutes(nodeId,force=false){
  const prev=obs.routeCache.get(nodeId);
  if(prev?.loading&&routeInflight.has(nodeId))return routeInflight.get(nodeId);
  if(!force&&prev&&!prev.loading&&!prev.error&&Date.now()-prev.at<30000)return prev;
  obs.routeCache.set(nodeId,prev&&!prev.error&&!prev.loading?{...prev,loading:true}:{loading:true,at:Date.now()});
  const job=(async()=>{
    try{
      const reqHeaders=(prev?.routes&&prev?.etag)?{'If-None-Match':prev.etag}:{};
      const r=await fetch(`/api/nodes/${nodeId}/routes`,{credentials:'same-origin',cache:'no-store',redirect:'error',headers:reqHeaders});
      if(r.status===304&&prev?.routes){
        obs.routeCache.set(nodeId,{...prev,loading:false,at:Date.now()});
      }else{
        if(!r.ok)throw Error(r.status===404?'节点暂无公开回程数据':'回程路由读取失败');
        const etag=r.headers.get('ETag')||'';
        const data=await r.json();
        obs.routeCache.set(nodeId,{loading:false,at:Date.now(),etag,routes:Array.isArray(data.routes)?data.routes:[],changes:Array.isArray(data.changes)?data.changes:[]});
      }
    }catch(e){
      if(prev?.routes)obs.routeCache.set(nodeId,{...prev,loading:false});
      else obs.routeCache.set(nodeId,{loading:false,at:Date.now(),error:'网络较慢，路由数据未能完整加载，请稍后重试'});
    }finally{
      routeInflight.delete(nodeId);
    }
    return obs.routeCache.get(nodeId);
  })();
  routeInflight.set(nodeId,job);
  return job;
}

const speedInflight=new Map();
async function fetchSpeedtests(nodeId,family='ipv4',force=false){
  const key=`${nodeId}:${family}`;
  const prev=obs.speedCache.get(key);
  if(prev?.loading&&speedInflight.has(key))return speedInflight.get(key);
  if(!force&&prev&&!prev.loading&&!prev.error&&Date.now()-prev.at<20000)return prev;
  obs.speedCache.set(key,{loading:!prev?.data,at:Date.now(),data:prev?.data||null,error:''});
  const job=(async()=>{
    try{
      const r=await fetch(`/api/nodes/${nodeId}/speedtests?family=${encodeURIComponent(family)}`,{credentials:'same-origin',cache:'no-store',redirect:'error'});
      if(!r.ok)throw Error(r.status===404?'节点暂无公开测速数据':'测速数据读取失败');
      const data=await r.json();
      obs.speedCache.set(key,{loading:false,at:Date.now(),data,error:''});
    }catch(e){
      obs.speedCache.set(key,{loading:false,at:Date.now(),data:prev?.data||null,error:prev?.data?'':(e.message||'测速数据读取失败')});
    }finally{
      speedInflight.delete(key);
    }
    return obs.speedCache.get(key);
  })();
  speedInflight.set(key,job);
  return job;
}

async function fetchMatrix(force=false){
  if(!force&&obs.matrix&&Date.now()-obs.matrixAt<25000)return obs.matrix;
  try{
    const reqHeaders=(obs.matrix&&obs.matrixEtag)?{'If-None-Match':obs.matrixEtag}:{};
    const r=await fetch('/api/network/matrix',{credentials:'same-origin',cache:'no-store',redirect:'error',headers:reqHeaders});
    if(r.status===304&&obs.matrix){
      obs.matrixAt=Date.now();
      return obs.matrix;
    }
    if(!r.ok)return obs.matrix;
    obs.matrixEtag=r.headers.get('ETag')||'';
    obs.matrix=await r.json();
    obs.matrixAt=Date.now();
    const n2n=obs.matrix?.node_to_node||{};
    const now=Date.now();
    for(const [pairKey,fams] of Object.entries(n2n)){
      for(const [fam,rec] of Object.entries(fams||{})){
        if(!rec||rec.rtt_ms===null||rec.rtt_ms===undefined)continue;
        const pk=`${pairKey}:${fam}`;
        const cur=obs.peerProbes.get(pk);
        if(cur?.state==='probing')continue;
        const mAt=rec.last_at||Math.floor(now/1000);
        if(!cur||mAt>=(cur.measuredAt||0)){
          obs.peerProbes.set(pk,{
            state:'ready',
            rtt_ms:rec.rtt_ms,
            peak_ms:rec.peak_ms??null,
            loss_pct:rec.fail_rate??null,
            method:rec.method||'',
            measuredAt:mAt,
            fetchedAt:now,
            live:!!rec.live,
            reason:'',
          });
        }
      }
    }
  }catch{}
  return obs.matrix;
}

function peerKey(srcId,dstId,fam){return `${srcId}->${dstId}:${fam}`;}

// Probe times are server epoch seconds. Cache expiry uses local milliseconds.
function ingestRealtimePeerProbes(srcId,results,measuredAt){
  if(!Number.isSafeInteger(srcId)||!Array.isArray(results))return;
  const fetchedAt=Date.now(), at=measuredAt||Math.floor(fetchedAt/1000);
  for(const r of results){
    if(!Number.isSafeInteger(r?.dst_id)||!['ipv4','ipv6'].includes(r.family))continue;
    const key=peerKey(srcId,r.dst_id,r.family);
    if(obs.peerProbes.get(key)?.measuredAt>at)continue;
    obs.peerProbes.set(key,{
      state:r.status==='ok'&&typeof r.rtt_ms==='number'?'ready':'error',
      rtt_ms:r.rtt_ms??null,peak_ms:null,loss_pct:r.loss_pct??null,method:r.method||'',
      reason:r.error||'',measuredAt:at,fetchedAt,live:true,
    });
  }
  if(!collectPendingProbeKeys().length)stopPeerPoll();
}

function getPeerLeg(srcId,dstId,fam){
  const k=peerKey(srcId,dstId,fam);
  const local=obs.peerProbes.get(k);
  if(local){
    if(local.state==='probing')return local;
    if(local.state==='ready')return local;
    if(local.state==='error'&&Date.now()-(local.fetchedAt||0)<PEER_ERR_COOLDOWN_MS)return local;
  }
  const m=obs.matrix?.node_to_node?.[`${srcId}->${dstId}`]?.[fam];
  if(m&&m.rtt_ms!==null&&m.rtt_ms!==undefined){
    return {
      state:'ready',
      rtt_ms:m.rtt_ms,
      peak_ms:m.peak_ms??null,
      loss_pct:m.fail_rate??null,
      method:m.method||'',
      measuredAt:m.last_at||Math.floor(obs.matrixAt/1000),
      fetchedAt:obs.matrixAt,
      live:!!m.live,
      reason:'',
    };
  }
  return local&&local.state==='error'?local:{state:'idle',rtt_ms:null,peak_ms:null,loss_pct:null,method:'',reason:''};
}

function stopPeerPoll(){
  if(obs.peerPollTimer){clearTimeout(obs.peerPollTimer);obs.peerPollTimer=0;}
}

function applyPeerProbeMap(results){
  if(!results||typeof results!=='object')return false;
  const now=Date.now();
  let changed=false;
  for(const [k,rec] of Object.entries(results)){
    if(!rec||typeof rec!=='object')continue;
    const prev=obs.peerProbes.get(k);
    if(rec.state==='ready'&&typeof rec.rtt_ms==='number'){
      obs.peerProbes.set(k,{
        state:'ready',
        rtt_ms:rec.rtt_ms,
        peak_ms:null,
        loss_pct:typeof rec.loss_pct==='number'?rec.loss_pct:null,
        method:rec.method||'icmp',
        measuredAt:rec.measured_at||Math.floor(now/1000),
        fetchedAt:now,
        live:true,
        reason:'',
      });
      changed=true;
    }else if(rec.state==='probing'){
      if(prev?.state!=='probing'){
        obs.peerProbes.set(k,{state:'probing',rtt_ms:null,peak_ms:null,loss_pct:null,method:'',measuredAt:0,fetchedAt:now,reason:''});
        changed=true;
      }
    }else if(rec.state==='error'){
      obs.peerProbes.set(k,{
        state:'error',
        rtt_ms:null,
        peak_ms:null,
        loss_pct:null,
        method:'',
        measuredAt:rec.measured_at||0,
        fetchedAt:now,
        reason:rec.reason||'目标不可达',
      });
      changed=true;
    }else if(rec.state==='idle'&&prev?.state==='probing'){
      obs.peerProbes.delete(k);
      changed=true;
    }
  }
  return changed;
}

function collectPendingProbeKeys(){
  const keys=[];
  for(const [k,v] of obs.peerProbes.entries()){
    if(v?.state==='probing')keys.push(k);
  }
  return keys.slice(0,8);
}

function schedulePeerPoll(){
  if(obs.peerPollTimer)return;
  const keys=collectPendingProbeKeys();
  if(!keys.length)return;
  obs.peerPollTimer=setTimeout(async()=>{
    obs.peerPollTimer=0;
    const pending=collectPendingProbeKeys();
    if(!pending.length)return;
    const q=pending.map(k=>{
      const [pair,fam]=k.split(':');
      const [s,d]=pair.split('->');
      return `${s}-${d}-${fam}`;
    }).join(',');
    try{
      const r=await fetch(`/api/network/probe?pairs=${encodeURIComponent(q)}`,{credentials:'same-origin',cache:'no-store',redirect:'error'});
      if(r.ok){
        const data=await r.json();
        const changed=applyPeerProbeMap(data.results);
        if(changed&&typeof obs.peerRenderCb==='function')obs.peerRenderCb();
      }
    }catch{}
    if(collectPendingProbeKeys().length)schedulePeerPoll();
  },1000);
}

async function syncPeerProbes(ctx,onUpdate,forceChainId=0){
  if(typeof onUpdate==='function')obs.peerRenderCb=onUpdate;
  const now=Date.now();
  const toRequest=[];
  const seen=new Set();
  const targetChains=forceChainId?obs.chains.filter(c=>c.id===forceChainId):obs.chains;
  for(const chain of targetChains){
    const dest=ctx.nodeById(chain.dest);
    const hops=chain.hops.map(ctx.nodeById).filter(Boolean);
    const nodes=[...hops,...(dest?[dest]:[])];
    for(let i=0;i<nodes.length-1;i++){
      const a=nodes[i], b=nodes[i+1];
      if(!a||!b||a.id===b.id)continue;
      const bFam=(b.id===dest?.id?chain.destFamily:chain.hopFamily[b.id]||'ipv4').toLowerCase();
      const k=peerKey(a.id,b.id,bFam);
      if(seen.has(k))continue;
      seen.add(k);
      const cur=obs.peerProbes.get(k);
      if(cur?.state==='probing')continue;
      if(!forceChainId){
        if(cur?.state==='ready'){
          const age=now-(cur.measuredAt*1000||cur.fetchedAt||0);
          if(age<PEER_CACHE_MS)continue;
        }
        if(cur?.state==='error'&&now-(cur.fetchedAt||0)<PEER_ERR_COOLDOWN_MS)continue;
        const m=obs.matrix?.node_to_node?.[`${a.id}->${b.id}`]?.[bFam];
        if(m&&m.rtt_ms!==null&&m.rtt_ms!==undefined){
          const mAge=m.last_at?now-m.last_at*1000:0;
          if(!m.live||mAge<PEER_CACHE_MS)continue;
        }
      }
      toRequest.push({src_id:a.id,dst_id:b.id,family:bFam,key:k});
    }
  }
  if(!toRequest.length){
    if(collectPendingProbeKeys().length)schedulePeerPoll();
    return;
  }
  const batch=toRequest.slice(0,8);
  for(const it of batch){
    obs.peerProbes.set(it.key,{state:'probing',rtt_ms:null,peak_ms:null,loss_pct:null,method:'',measuredAt:0,fetchedAt:now,reason:''});
  }
  if(typeof obs.peerRenderCb==='function')obs.peerRenderCb();
  try{
    const r=await fetch('/api/network/probe',{
      method:'POST',
      credentials:'same-origin',
      cache:'no-store',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({
        pairs:batch.map(({src_id,dst_id,family})=>({src_id,dst_id,family})),
        force:Boolean(forceChainId),
      }),
    });
    if(r.ok){
      const data=await r.json();
      applyPeerProbeMap(data.results);
    }else{
      for(const it of batch){
        obs.peerProbes.set(it.key,{state:'error',rtt_ms:null,peak_ms:null,loss_pct:null,method:'',measuredAt:0,fetchedAt:Date.now(),reason:'探测请求失败'});
      }
    }
  }catch{
    for(const it of batch){
      obs.peerProbes.set(it.key,{state:'error',rtt_ms:null,peak_ms:null,loss_pct:null,method:'',measuredAt:0,fetchedAt:Date.now(),reason:'网络请求失败'});
    }
  }
  if(typeof obs.peerRenderCb==='function')obs.peerRenderCb();
  if(collectPendingProbeKeys().length)schedulePeerPoll();
}

/* ---------- Zoom window math (matching LuminaPlus chartZoom.ts) ---------- */
function clampZoom(win){
  let s=Math.max(0,Math.min(1-MIN_ZOOM_SPAN,Number(win?.start)||0));
  let e=Math.max(s+MIN_ZOOM_SPAN,Math.min(1,Number(win?.end??1)));
  if(e-s<MIN_ZOOM_SPAN){
    if(s+MIN_ZOOM_SPAN<=1)e=s+MIN_ZOOM_SPAN;
    else s=Math.max(0,e-MIN_ZOOM_SPAN);
  }
  if(s<=0.002&&e>=0.998)return {start:0,end:1};
  return {start:s,end:e};
}
function isFullZoom(win){return (win?.start??0)<=0.002&&(win?.end??1)>=0.998;}
function zoomAtAnchor(prev,anchor,scale){
  const curSpan=prev.end-prev.start;
  const nextSpan=Math.max(MIN_ZOOM_SPAN,Math.min(1,curSpan*scale));
  const a=Math.max(0,Math.min(1,anchor));
  const pivot=prev.start+curSpan*a;
  let s=pivot-nextSpan*a;
  let e=s+nextSpan;
  if(s<0){e-=s;s=0;}
  if(e>1){s-=e-1;e=1;}
  return clampZoom({start:s,end:e});
}
function resetZoom(){obs.zoom={start:0,end:1};}

/* ---------- Peak cutting & 3-mode Y-axis math (matching LuminaPlus v1.6.0) ---------- */
function quantile(sorted,q){
  if(!sorted.length)return 0;
  const pos=(sorted.length-1)*q;
  const lo=Math.floor(pos), hi=Math.ceil(pos);
  if(lo===hi)return sorted[lo];
  return sorted[lo]+(sorted[hi]-sorted[lo])*(pos-lo);
}

function cutPeakValues(pts,smooth=obs.smooth){
  if(!smooth||pts.length<3)return pts.map(p=>p.rtt);
  // Step 1: 5-point local median spike trimmer (suppresses isolated TCP retransmit spikes)
  const trimmed=pts.map((p,i)=>{
    const win=[];
    for(let j=Math.max(0,i-2);j<=Math.min(pts.length-1,i+2);j++)win.push(pts[j].rtt);
    win.sort((a,b)=>a-b);
    const localMed=win[Math.floor(win.length/2)];
    if(p.rtt>localMed*1.6&&p.rtt-localMed>35)return localMed;
    return p.rtt;
  });
  // Step 2: gentle 3-point weighted smooth (0.25, 0.5, 0.25)
  return trimmed.map((v,i)=>{
    if(i===0||i===trimmed.length-1)return v;
    return trimmed[i-1]*0.25+v*0.5+trimmed[i+1]*0.25;
  });
}

/* LuminaPlus PingChart parity: nice axis top, loss tiers, uPlot-like splits */
const NICE_AXIS_STEPS=[10,12,15,20,25,30,40,50,60,80,100];
function niceAxisTop(max){
  if(!Number.isFinite(max)||max<=0)return 20;
  const target=Math.max(max*1.04,20);
  const unit=10**Math.floor(Math.log10(target))/10;
  for(const s of NICE_AXIS_STEPS){const c=s*unit;if(c>=target)return c;}
  return 100*unit;
}
const LOSS_AXIS_TIERS=[5,10,25,50,100];
function lossAxisTop(max){
  if(!Number.isFinite(max))return 5;
  return LOSS_AXIS_TIERS.find(t=>max<=t)??100;
}
function axisSplits(lo,hi){
  const span=hi-lo;
  if(!(span>0))return [lo];
  const raw=span/5;
  const mag=10**Math.floor(Math.log10(raw));
  let step=mag*10;
  for(const k of [1,2,2.5,5,10]){if(k*mag>=raw-1e-9){step=k*mag;break;}}
  const out=[];
  for(let v=Math.ceil(lo/step-1e-9)*step;v<=hi+1e-9;v+=step)out.push(Math.round(v*1000)/1000);
  return out;
}
function lossOf(p){
  if(typeof p.loss==='number'&&Number.isFinite(p.loss))return Math.max(0,Math.min(100,p.loss));
  return p.status==='ok'?0:100;
}
function latTone(ms){
  if(typeof ms!=='number'||!Number.isFinite(ms))return 'lt-na';
  return ms<=60?'lt-1':ms<=100?'lt-2':ms<=160?'lt-3':ms<=200?'lt-4':'lt-5';
}
function lossTone(pct){
  if(typeof pct!=='number'||!Number.isFinite(pct))return 'lt-na';
  return pct<=1?'lt-1':pct<=3?'lt-2':pct<=5?'lt-3':pct<=10?'lt-4':'lt-5';
}

function computeSeriesDrawnMap(series,fullStart,fullEnd){
  const rawOk=series.points
    .filter(p=>p.at>=fullStart&&p.at<=fullEnd&&p.status==='ok'&&typeof p.rtt_ms==='number')
    .map(p=>({at:p.at,rtt:p.rtt_ms}));
  const drawn=cutPeakValues(rawOk);
  const map=new Map();
  rawOk.forEach((p,i)=>map.set(p.at,drawn[i]));
  return map;
}

function seriesValue(p,dm,metric){
  if(metric==='loss')return lossOf(p);
  if(p.status!=='ok'||typeof p.rtt_ms!=='number')return null;
  return dm?.get(p.at)??p.rtt_ms;
}

function computeYRange(metric,yMode,allScopeSeries,activeSeries,fullStart,fullEnd,viewStart,viewEnd,drawnMaps){
  const collect=(list,from,to)=>{
    const vals=[];
    for(const s of list){
      const dm=drawnMaps.get(s.key);
      for(const p of s.points){
        if(p.at<from||p.at>to)continue;
        const v=seriesValue(p,dm,metric);
        if(typeof v==='number'&&Number.isFinite(v))vals.push(v);
      }
    }
    return vals;
  };
  if(metric==='loss'){
    const vals=collect(allScopeSeries,fullStart,fullEnd);
    return {lo:0,hi:lossAxisTop(vals.length?Math.max(...vals):0)};
  }
  if(yMode==='global'){
    const vals=collect(allScopeSeries,fullStart,fullEnd);
    return {lo:0,hi:niceAxisTop(vals.length?Math.max(...vals):0)};
  }
  const vis=collect(activeSeries,viewStart,viewEnd);
  if(!vis.length)return {lo:0,hi:100};
  const mx=Math.max(...vis), mn=Math.min(...vis);
  if(yMode==='zero')return {lo:0,hi:Math.max(mx*1.04,1)};
  const pad=mn===mx?Math.max(5,mn*0.1):Math.max(5,(mx-mn)*0.12);
  return {lo:Math.max(0,mn-pad),hi:mx+pad};
}

function medianStep(times){
  if(times.length<2)return 60;
  const d=[];
  for(let i=1;i<times.length;i++){const x=times[i]-times[i-1];if(x>0)d.push(x);}
  if(!d.length)return 60;
  d.sort((a,b)=>a-b);
  return d[Math.floor(d.length/2)];
}

function buildMainChartSvg(activeSeries,allScopeSeries,nowTs,winSec,emptyMsg='这段时间没有数据。'){
  const metric=obs.latMetric==='loss'?'loss':'latency';
  const fullEnd=nowTs, fullStart=nowTs-winSec;
  const z=clampZoom(obs.zoom);
  const viewStart=fullStart+winSec*z.start;
  const viewEnd=fullStart+winSec*z.end;
  const viewSpan=Math.max(1,viewEnd-viewStart);

  const drawnMaps=new Map();
  for(const s of allScopeSeries)drawnMaps.set(s.key,computeSeriesDrawnMap(s,fullStart,fullEnd));
  for(const s of activeSeries)if(!drawnMaps.has(s.key))drawnMaps.set(s.key,computeSeriesDrawnMap(s,fullStart,fullEnd));

  const hasAny=activeSeries.some(s=>s.points.some(p=>p.at>=fullStart&&p.at<=fullEnd&&typeof seriesValue(p,null,metric)==='number'));
  if(!hasAny){
    obs.chartModel=null;
    if(typeof emptyMsg==='object'&&emptyMsg&&emptyMsg.html)return emptyMsg.html;
    return `<div class="mon-chart-empty">${esc(emptyMsg)}</div>`;
  }

  // Loss band (LuminaPlus default "色带"): one row per visible line above the plot.
  const n=activeSeries.length;
  const showBand=metric==='latency'&&n>0;
  const bandH=showBand?Math.min(84,12+n*5+(n-1)*3):0;
  const rowH=showBand?Math.max(2,Math.min(5,(84-12-(n-1)*3)/n)):0;
  const w=820,l=56,r=14,b=24,t=10+bandH,h=t+176+b,usableW=w-l-r,usableH=h-t-b;
  const {lo,hi}=computeYRange(metric,obs.yMode,allScopeSeries,activeSeries,fullStart,fullEnd,viewStart,viewEnd,drawnMaps);
  const fx=ep=>l+(ep-viewStart)*usableW/viewSpan;
  const fy=v=>{
    const c=Math.max(lo,Math.min(hi,v));
    return t+usableH-(c-lo)*usableH/Math.max(1e-6,hi-lo);
  };

  const allTimes=[];
  for(const s of activeSeries)for(const p of s.points)if(p.at>=viewStart&&p.at<=viewEnd)allTimes.push(p.at);
  allTimes.sort((a,b)=>a-b);
  const stepSec=medianStep(allTimes);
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
    xTicks.push(`<path class="mon-grid-v" d="M${x.toFixed(1)} ${t}V${h-b}"/><text class="mon-axis-x" x="${x.toFixed(1)}" y="${h-7}" text-anchor="${anchor}">${esc(fmtAxisTime(ep,viewSpan))}</text>`);
  }

  const defs=[], paths=[], extremaSvg=[], bandSvg=[], modelSeries=[];
  const showAllExtrema=metric==='latency'&&obs.showExtrema&&activeSeries.length<=10;
  const halfCell=Math.max(0.8,stepSec*usableW/viewSpan/2);

  activeSeries.forEach((s,idx)=>{
    const gid=`mon-grad-${idx}`;
    defs.push(`<linearGradient id="${gid}" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="${s.color}" stop-opacity="0.11"/><stop offset="100%" stop-color="${s.color}" stop-opacity="0"/></linearGradient>`);
    const dm=drawnMaps.get(s.key);
    let run=[], segs=[], gapBridges=[], areas=[], singleDots=[], prev=null, lastEndPt=null;
    const ptsInWin=[];
    const flush=()=>{
      if(run.length>1){
        const poly=run.map(q=>`${q[0].toFixed(1)},${q[1].toFixed(1)}`).join(' ');
        segs.push(`<polyline class="mon-line" fill="none" stroke="${s.color}" stroke-width="1.7" stroke-linejoin="round" stroke-linecap="round" points="${poly}"/>`);
        lastEndPt=run[run.length-1];
      }else if(run.length===1){
        singleDots.push(`<circle cx="${run[0][0].toFixed(1)}" cy="${run[0][1].toFixed(1)}" r="2.6" fill="${s.color}"/>`);
        lastEndPt=run[0];
      }
      run=[];
    };
    const bandTop=showBand?(t-6-(n-idx)*rowH-(n-1-idx)*3):0;
    const lossCells=[];
    for(const p of s.points){
      if(p.at<viewStart||p.at>viewEnd){flush();prev=null;continue;}
      const loss=lossOf(p);
      const x=fx(p.at);
      if(showBand&&loss>0){
        const op=(0.45+0.55*Math.min(1,loss/100)).toFixed(2);
        lossCells.push(`<rect x="${(x-halfCell).toFixed(1)}" y="${bandTop.toFixed(1)}" width="${Math.max(1.6,halfCell*2).toFixed(1)}" height="${rowH.toFixed(1)}" fill="#e5484d" fill-opacity="${op}"/>`);
      }
      const val=seriesValue(p,dm,metric);
      const raw=metric==='loss'?loss:(p.status==='ok'&&typeof p.rtt_ms==='number'?p.rtt_ms:null);
      if(val===null){
        ptsInWin.push({at:p.at,x,y:null,val:null,raw:null,loss});
        flush();prev=null;continue;
      }
      const y=fy(val);
      const broken=prev!==null&&(p.at-prev>gap||p.at<prev);
      if(broken||run.length===0){
        if(broken)flush();
        if(obs.connectGaps&&lastEndPt&&run.length===0){
          gapBridges.push(`<line class="mon-gap-line" x1="${lastEndPt[0].toFixed(1)}" y1="${lastEndPt[1].toFixed(1)}" x2="${x.toFixed(1)}" y2="${y.toFixed(1)}" stroke="${s.color}"/>`);
        }
      }
      run.push([x,y]);
      ptsInWin.push({at:p.at,x,y,val,raw,loss});
      prev=p.at;
    }
    flush();
    if(showBand){
      bandSvg.push(`<rect x="${l}" y="${bandTop.toFixed(1)}" width="${usableW}" height="${rowH.toFixed(1)}" rx="1" fill="${s.color}" fill-opacity="0.3"/>${lossCells.join('')}`);
    }

    const valid=ptsInWin.filter(p=>p.val!==null);
    if(showAllExtrema&&valid.length>=2){
      let maxP=valid[0], minP=valid[0];
      for(const p of valid){if(p.val>maxP.val)maxP=p;if(p.val<minP.val)minP=p;}
      const pin=(pt,isMax)=>{
        const lbl=Math.round(pt.raw)+'';
        const rad=lbl.length>=4?9.2:lbl.length===3?7.8:7.0;
        const px=Math.max(l+rad,Math.min(w-r-rad,pt.x));
        if(isMax){
          const cy=Math.max(t+rad,pt.y-rad-4);
          return `<g class="mon-ext-tag"><path d="M${px.toFixed(1)} ${(cy+rad+3.5).toFixed(1)} L${(px-rad*0.58).toFixed(1)} ${(cy+rad*0.42).toFixed(1)} A${rad} ${rad} 0 1 1 ${(px+rad*0.58).toFixed(1)} ${(cy+rad*0.42).toFixed(1)} Z" fill="${s.color}"/><text x="${px.toFixed(1)}" y="${(cy+2.6).toFixed(1)}" text-anchor="middle">${lbl}</text></g>`;
        }
        const cy=Math.min(h-b-rad,pt.y+rad+4);
        return `<g class="mon-ext-tag"><path d="M${px.toFixed(1)} ${(cy-rad-3.5).toFixed(1)} L${(px+rad*0.58).toFixed(1)} ${(cy-rad*0.42).toFixed(1)} A${rad} ${rad} 0 1 1 ${(px-rad*0.58).toFixed(1)} ${(cy-rad*0.42).toFixed(1)} Z" fill="${s.color}"/><text x="${px.toFixed(1)}" y="${(cy+2.6).toFixed(1)}" text-anchor="middle">${lbl}</text></g>`;
      };
      extremaSvg.push(pin(maxP,true));
      if(Math.abs(maxP.x-minP.x)>26||Math.abs(maxP.y-minP.y)>24)extremaSvg.push(pin(minP,false));
    }

    paths.push(`<g class="mon-series-g" data-series-key="${esc(s.key)}">${areas.join('')}${gapBridges.join('')}${segs.join('')}${singleDots.join('')}</g>`);
    modelSeries.push({key:s.key,label:s.label,color:s.color,sw:s.sw,loss:s.stats?.fail_rate,points:ptsInWin});
  });

  obs.chartModel={w,h,l,r,t,b,start:viewStart,end:viewEnd,windowSec:viewSpan,stepSec,metric,series:modelSeries};
  return `<svg class="mon-chart-svg" id="mon-chart-svg" viewBox="0 0 ${w} ${h}" role="img" aria-label="国内三网延迟持续监测折线图，支持滚轮缩放"><defs>${defs.join('')}</defs>${bandSvg.join('')}${yTicks.join('')}${xTicks.join('')}${paths.join('')}${extremaSvg.join('')}<line class="mon-crosshair" id="mon-crosshair" x1="0" y1="${t}" x2="0" y2="${h-b}"/><g id="mon-hover-dots"></g></svg><div class="mon-chart-tip" id="mon-chart-tip" role="status"></div>`;
}

function buildThumbnailSvg(activeSeries,nowTs,winSec){
  const fullEnd=nowTs, fullStart=nowTs-winSec;
  const vals=[];
  for(const s of activeSeries){
    const dm=computeSeriesDrawnMap(s,fullStart,fullEnd);
    for(const p of s.points){
      if(p.at>=fullStart&&p.at<=fullEnd&&p.status==='ok'&&typeof p.rtt_ms==='number')vals.push(dm.get(p.at)??p.rtt_ms);
    }
  }
  if(!vals.length)return '';
  const minV=Math.min(...vals), maxV=Math.max(...vals), span=Math.max(1,maxV-minV);
  const tw=600, th=30, pad=3;
  const lines=activeSeries.map(s=>{
    const dm=computeSeriesDrawnMap(s,fullStart,fullEnd);
    let run=[], segs=[];
    const flush=()=>{if(run.length>1)segs.push(`<polyline fill="none" stroke="${s.color}" stroke-width="1.1" stroke-opacity="0.55" points="${run.map(q=>`${q[0].toFixed(1)},${q[1].toFixed(1)}`).join(' ')}"/>`);run=[];};
    for(const p of s.points){
      if(p.at<fullStart||p.at>fullEnd||p.status!=='ok'||typeof p.rtt_ms!=='number'){flush();continue;}
      const v=dm.get(p.at)??p.rtt_ms;
      const x=(p.at-fullStart)/Math.max(1,winSec)*tw;
      const y=th-pad-(v-minV)/span*(th-pad*2);
      run.push([x,y]);
    }
    flush();
    return segs.join('');
  }).join('');
  return `<svg class="mon-thumb-svg" viewBox="0 0 ${tw} ${th}" preserveAspectRatio="none" aria-hidden="true">${lines}</svg>`;
}

function syncSliderDom(){
  const z=clampZoom(obs.zoom);
  const leftPct=(z.start*100).toFixed(4)+'%';
  const rightPct=((1-z.end)*100).toFixed(4)+'%';
  const widthPct=((z.end-z.start)*100).toFixed(4)+'%';
  const maskL=document.getElementById('mon-sl-mask-l');
  const maskR=document.getElementById('mon-sl-mask-r');
  const sel=document.getElementById('mon-sl-sel');
  const hL=document.getElementById('mon-sl-hl');
  const hR=document.getElementById('mon-sl-hr');
  const resetBtn=document.getElementById('mon-sl-reset');
  if(maskL)positionLiveElement(maskL,{width:leftPct});
  if(maskR)positionLiveElement(maskR,{width:rightPct});
  if(sel)positionLiveElement(sel,{left:leftPct,width:widthPct});
  if(hL)positionLiveElement(hL,{left:leftPct});
  if(hR)positionLiveElement(hR,{left:(z.end*100).toFixed(4)+'%'});
  if(resetBtn)resetBtn.disabled=isFullZoom(z);
}

function redrawZoomedChart(){
  const ctx=obs.lastRenderCtx;
  const wrap=document.getElementById('mon-chart-wrap');
  if(!ctx||!wrap)return;
  wrap.innerHTML=buildMainChartSvg(ctx.activeSeries,ctx.allScopeSeries,ctx.nowTs,ctx.winSec);
  syncSliderDom();
}

function startSliderDrag(kind,trackEl,clientX){
  const rect=trackEl.getBoundingClientRect();
  if(!rect.width)return;
  const ratio=Math.max(0,Math.min(1,(clientX-rect.left)/rect.width));
  obs.sliderDrag={
    kind,
    rect,
    grabOffset:ratio-obs.zoom.start,
    span:obs.zoom.end-obs.zoom.start,
  };
}

function moveSliderDrag(clientX){
  const d=obs.sliderDrag;
  if(!d||!d.rect.width)return;
  const ratio=Math.max(0,Math.min(1,(clientX-d.rect.left)/d.rect.width));
  if(d.kind==='start'){
    obs.zoom=clampZoom({start:Math.min(ratio,obs.zoom.end-MIN_ZOOM_SPAN),end:obs.zoom.end});
  }else if(d.kind==='end'){
    obs.zoom=clampZoom({start:obs.zoom.start,end:Math.max(ratio,obs.zoom.start+MIN_ZOOM_SPAN)});
  }else{
    let s=ratio-d.grabOffset;
    if(s<0)s=0;
    if(s+d.span>1)s=1-d.span;
    obs.zoom=clampZoom({start:s,end:s+d.span});
  }
  redrawZoomedChart();
}

function endSliderDrag(){
  obs.sliderDrag=null;
}

function handleChartWheel(svgEl,e){
  const m=obs.chartModel;
  if(!m)return;
  // Normalize wheel delta (deltaMode 1 = line, 0 = pixel)
  const px=e.deltaMode===1?e.deltaY*24:e.deltaY;
  if(Math.abs(px)<1)return;
  const clampedDelta=Math.max(-240,Math.min(240,px));
  const scale=Math.exp(clampedDelta*0.0018);
  // Allow page scroll when already at full zoom and zooming out
  if(scale>1&&isFullZoom(obs.zoom))return;
  e.preventDefault();
  const rect=svgEl.getBoundingClientRect();
  if(!rect.width)return;
  const plotLeft=rect.left+rect.width*(m.l/m.w);
  const plotWidth=rect.width*((m.w-m.l-m.r)/m.w);
  const anchor=Math.max(0,Math.min(1,(e.clientX-plotLeft)/Math.max(1,plotWidth)));
  obs.zoom=zoomAtAnchor(obs.zoom,anchor,scale);
  redrawZoomedChart();
}

function pulseStripSvg(points,now,windowSec){
  const slots=60, start=now-windowSec, step=Math.max(1,windowSec/slots);
  const buckets=Array.from({length:slots},()=>({ok:0,fail:0}));
  for(const p of points){
    if(p.at<start||p.at>now)continue;
    const i=Math.min(slots-1,Math.max(0,Math.floor((p.at-start)/step)));
    if(p.status==='unavailable')continue;
    const sent=typeof p.sent==='number'&&p.sent>0?p.sent:1;
    const lost=Math.round(lossOf(p)/100*sent);
    buckets[i].ok+=sent-lost;
    buckets[i].fail+=lost;
  }
  const bars=[];
  for(let i=0;i<slots;i++){
    const b=buckets[i], x=i*4;
    if(b.fail>0){
      const ratio=b.fail/(b.fail+b.ok);
      const bh=Math.max(5,Math.round(4+ratio*10));
      bars.push(`<rect x="${x}" y="${15-bh}" width="2.4" height="${bh}" rx="0.6" fill="#dc2626"/>`);
    }else if(b.ok>0){
      bars.push(`<rect x="${x}" y="13" width="4" height="2" fill="#22c55e"/>`);
    }else{
      bars.push(`<rect x="${x}" y="13.8" width="4" height="1" class="obs-bar-empty"/>`);
    }
  }
  return `<svg class="mon-pulse-svg" viewBox="0 0 ${slots*4} 16" preserveAspectRatio="none" aria-hidden="true">${bars.join('')}</svg>`;
}

function svgLocalX(svgEl,clientX,clientY){
  // getScreenCTM accounts for preserveAspectRatio letterboxing, so the cursor maps
  // to the exact viewBox x no matter how CSS max-height squeezes the svg box.
  const ctm=svgEl.getScreenCTM?.();
  if(ctm&&svgEl.createSVGPoint){
    const pt=svgEl.createSVGPoint();
    pt.x=clientX;pt.y=clientY||0;
    return pt.matrixTransform(ctm.inverse()).x;
  }
  const rect=svgEl.getBoundingClientRect();
  return rect.width?(clientX-rect.left)/rect.width*(obs.chartModel?.w||820):null;
}

function fmtTipTime(ep,span){
  const d=new Date(ep*1000);
  const p=n=>String(n).padStart(2,'0');
  const hms=`${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  return span>86400?`${p(d.getMonth()+1)}/${p(d.getDate())} ${hms}`:hms;
}

function handleChartHover(svgEl,clientX,clientY){
  const m=obs.chartModel;
  const wrap=document.getElementById('mon-chart-wrap');
  const tip=document.getElementById('mon-chart-tip');
  const line=document.getElementById('mon-crosshair');
  const dotsG=document.getElementById('mon-hover-dots');
  if(!m||!wrap||!tip||!line||!dotsG)return;
  const sx=svgLocalX(svgEl,clientX,clientY);
  if(sx===null||sx<m.l||sx>m.w-m.r){clearChartHover();return;}
  // Crosshair follows the pointer exactly (uPlot cursor behaviour); values snap per series.
  line.setAttribute('x1',sx.toFixed(2));
  line.setAttribute('x2',sx.toFixed(2));
  line.classList.add('on');
  const targetEpoch=m.start+(sx-m.l)/(m.w-m.l-m.r)*(m.end-m.start);
  const tol=Math.max(m.stepSec*1.5,30);
  const rows=[], dotHtml=[];
  let snapAt=null, snapD=Infinity;
  for(const s of m.series){
    let best=null, bd=Infinity;
    for(const p of s.points){
      const d=Math.abs(p.at-targetEpoch);
      if(d<bd){bd=d;best=p;}
    }
    if(!best||bd>tol)continue;
    if(bd<snapD){snapD=bd;snapAt=best.at;}
    if(best.y!==null)dotHtml.push(`<circle cx="${best.x.toFixed(1)}" cy="${best.y.toFixed(1)}" r="3.6" fill="#fff" stroke="${s.color}" stroke-width="2"/>`);
    rows.push({s,raw:best.raw,bucketLoss:best.loss});
  }
  dotsG.innerHTML=dotHtml.join('');
  if(!rows.length){tip.classList.remove('on');return;}
  // LuminaPlus order: highest value first, lost samples ("—") last.
  rows.sort((a,b)=>a.raw===null?(b.raw===null?0:1):b.raw===null?-1:b.raw-a.raw);
  const isLoss=m.metric==='loss';
  tip.innerHTML=`<div class="mon-tip-t">${esc(fmtTipTime(snapAt??targetEpoch,m.windowSec))}</div>${rows.map(({s,raw,bucketLoss})=>{
    const lossTxt=!isLoss&&typeof s.loss==='number'?`<em class="mon-tip-loss ${lossTone(s.loss)}">${s.loss.toFixed(1)}%</em>`:'';
    const val=raw===null?'—':isLoss?`${raw.toFixed(1)}%`:`${raw.toFixed(1)} ms`;
    const note=!isLoss&&raw!==null&&bucketLoss>0?`<small class="mon-tip-note">本格丢包 ${bucketLoss.toFixed(0)}%</small>`:'';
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
  document.getElementById('mon-crosshair')?.classList.remove('on');
  const d=document.getElementById('mon-hover-dots'); if(d)d.innerHTML='';
  document.getElementById('mon-chart-tip')?.classList.remove('on');
}

function highlightSeries(key){
  obs.hoverSeriesKey=key||'';
  document.querySelectorAll('.mon-series-g').forEach(g=>{
    const hit=!key||g.dataset.seriesKey===key;
    g.classList.toggle('is-dim',!hit);
    g.classList.toggle('is-hi',!!key&&g.dataset.seriesKey===key);
  });
}

function mapMetricVal(provRec,carrier,win){
  const rec=provRec?.[carrier];
  if(!rec)return null;
  const v=win==='peak'?rec.peak_median_ms:rec.median_ms;
  return typeof v==='number'&&Number.isFinite(v)?v:null;
}

function mapTipText(name,provRec,win){
  const label=win==='peak'?'晚高峰':'全天';
  const parts=['电信','联通','移动'].map(c=>{
    const rec=provRec?.[c];
    const ms=mapMetricVal(provRec,c,win);
    const fr=win==='peak'?rec?.peak_fail_rate:rec?.fail_rate;
    const frTxt=typeof fr==='number'&&fr>=1?` (失败 ${fr.toFixed(1)}%)`:'';
    return `${c} ${ms!==null?ms.toFixed(1)+'ms':'未采集'}${frTxt}`;
  });
  return `${name} · ${label}｜${parts.join(' · ')}`;
}

function chinaMapCard(provinceMap){
  const shapes=typeof provinceShapes!=='undefined'&&Array.isArray(provinceShapes)?provinceShapes:[];
  if(!shapes.length)return '';
  const carrier=obs.mapCarrier, win=obs.mapWindow;
  const carrierSw=`<div class="seg tight" role="group" aria-label="全国地图运营商">${['综合','电信','联通','移动'].map(c=>`<button type="button" data-obs-map-carrier="${c}" class="${carrier===c?'on':''}" aria-pressed="${carrier===c}">${c}</button>`).join('')}</div>`;
  const winSw=`<div class="seg tight" role="group" aria-label="全国地图时段">${[['all','全天'],['peak','晚高峰']].map(([k,l])=>`<button type="button" data-obs-map-window="${k}" class="${win===k?'on':''}" aria-pressed="${win===k}">${l}</button>`).join('')}</div>`;
  const ranked=[];
  const paths=shapes.map(([name,d])=>{
    const provRec=provinceMap?.[name]||null;
    const ms=mapMetricVal(provRec,carrier,win);
    const hasAny=!!(provRec&&(['电信','联通','移动','教育网'].some(c=>mapMetricVal(provRec,c,'all')!==null||mapMetricVal(provRec,c,'peak')!==null)));
    if(hasAny){
      ranked.push({
        name,
        sortMs:ms,
        ct:mapMetricVal(provRec,'电信',win),
        cu:mapMetricVal(provRec,'联通',win),
        cm:mapMetricVal(provRec,'移动',win),
      });
    }
    const fill=rttColor(ms);
    const lvCls=rttLevelClass(ms);
    const active=obs.latRegion===name?' is-sel':'';
    const tip=mapTipText(name,provRec,win);
    return `<path class="obs-prov ${lvCls}${hasAny?' has-data':''}${active}" d="${d}" fill="${fill}" data-obs-pick-prov="${esc(name)}" data-prov-tip="${esc(tip)}"><title>${esc(tip)}</title></path>`;
  }).join('');
  ranked.sort((a,b)=>(a.sortMs??1e9)-(b.sortMs??1e9)||a.name.localeCompare(b.name,'zh-CN'));
  const validVals=ranked.map(x=>x.sortMs).filter(v=>v!==null);
  const minItem=ranked.find(x=>x.sortMs!==null);
  const midVal=validVals.length?validVals[Math.floor(validVals.length/2)]:null;
  const summaryText=ranked.length
    ?`已覆盖 ${ranked.length} / 31 省${minItem?` · 最低 ${minItem.sortMs.toFixed(1)} ms（${minItem.name}）`:''}${midVal!==null?` · 全国中位 ${midVal.toFixed(1)} ms`:''}`
    :'';
  const rankRows=ranked.length
    ?ranked.map(r=>`<tr class="obs-rank-row ${obs.latRegion===r.name?'is-sel':''} has-data" data-obs-pick-prov="${esc(r.name)}"><td><b>${esc(r.name)}</b></td><td>${fmtShortMs(r.ct)}</td><td>${fmtShortMs(r.cu)}</td><td>${fmtShortMs(r.cm)}</td></tr>`).join('')
    :`<tr><td colspan="4" class="muted">${NO_DATA_YET}</td></tr>`;
  const legend=[['≤50ms','cn-l1'],['≤100ms','cn-l2'],['≤150ms','cn-l3'],['≤200ms','cn-l4'],['≤250ms','cn-l5'],['>250ms','cn-l6'],['未接入','cn-l7']].map(([t,cls])=>`<span><i class="${cls}"></i>${t}</span>`).join('');
  return `<section class="card live-card obs-cnmap-card"><div class="card-h"><div><h3>全国延迟地图</h3>${summaryText?`<div class="live-bgp-sub">${esc(summaryText)}</div>`:''}</div><div class="right flex">${carrierSw}${winSw}</div></div><div class="obs-cnmap-grid"><div class="obs-cnmap" id="obs-cnmap-stage"><svg viewBox="0 0 680 510" role="img" aria-label="全国各省实测延迟地图">${paths}</svg><div class="obs-cnmap-tip" id="obs-cnmap-tip" role="status"></div><div class="obs-cnmap-legend">${legend}</div></div><div class="obs-rank-wrap"><div class="obs-rank-head"><span>全国各省明细（${win==='peak'?'晚高峰':'全天'} · 点击切换省份）</span><span>${ranked.length} 省</span></div><div class="obs-rank-scroll"><table class="tbl live-table obs-rank-tbl"><thead><tr><th>省份</th><th>电信</th><th>联通</th><th>移动</th></tr></thead><tbody>${rankRows}</tbody></table></div></div></div></section>`;
}

function renderMatrixDropdown(mode,regions,cnList){
  const availSet=new Set(regions);
  const byProvCarrier=new Map();
  for(const t of cnList)byProvCarrier.set(`${t.region}|${t.carrier}`,t);
  const listed=new Set();
  const groups=[];
  for(const [gName,provs] of REGION_GROUPS){
    const valid=provs.filter(p=>availSet.has(p));
    if(valid.length){
      groups.push([gName,valid]);
      valid.forEach(p=>listed.add(p));
    }
  }
  const rest=regions.filter(p=>!listed.has(p));
  if(rest.length)groups.push(['其他',rest]);

  const sections=groups.map(([gName,provs])=>{
    const rows=provs.map(p=>{
      const isBase=p===obs.latRegion;
      const cells=['电信','联通','移动'].map(c=>{
        const t=byProvCarrier.get(`${p}|${c}`);
        const ms=t?.stats?.median_ms??t?.stats?.avg_ms??null;
        const txt=ms!==null&&Number.isFinite(ms)?`${ms.toFixed(1)}ms`:'—';
        if(mode==='base'){
          return `<span class="mtx-val ${isBase?'is-base':''}">${txt}</span>`;
        }
        const pinnedIdx=obs.pinned.findIndex(x=>x.region===p&&x.carrier===c);
        const isPinned=pinnedIdx!==-1;
        const disabled=!t||isBase||(obs.pinned.length>=MAX_PINNED&&!isPinned);
        if(isBase){
          return `<span class="mtx-val is-base">${txt}</span>`;
        }
        return `<button type="button" class="mtx-cell ${isPinned?'is-picked':''} ${ms===null?'is-na':''}" data-obs-pin-cell="${esc(p)}|${esc(c)}" ${disabled?'disabled':''}>${txt}${isPinned?' ✓':''}</button>`;
      }).join('');
      if(mode==='base'){
        return `<button type="button" class="mtx-row mtx-row-btn ${isBase?'is-base':''}" data-obs-select-prov="${esc(p)}"><span class="mtx-prov">${esc(p)}${isBase?' <em>基准</em>':''}</span>${cells}</button>`;
      }
      return `<div class="mtx-row ${isBase?'is-base':''}"><button type="button" class="mtx-prov-btn" data-obs-pin-add-all="${esc(p)}" ${isBase||obs.pinned.length>=MAX_PINNED?'disabled':''}>${esc(p)}${isBase?' <em>基准</em>':''}</button>${cells}</div>`;
    }).join('');
    return `<div class="mtx-group-title">${esc(gName)}</div>${rows}`;
  }).join('');

  const resetTop=mode==='base'&&obs.tempLatProv
    ?`<div class="spd-pop-top"><button type="button" class="ov-pg-btn spd-all-btn" data-obs-select-prov="">${obs.cnDisplayPairs.length?'恢复默认省份':'清除选择'}</button></div>`
    :'';
  return `<div class="mtx-pop ${mode==='pin'?'is-pin':''}" role="dialog" aria-label="${mode==='base'?'选择基准省份':'添加跨省对比'}">${resetTop}<div class="mtx-head"><span></span><span>电信</span><span>联通</span><span>移动</span></div><div class="mtx-body">${sections}</div></div>`;
}

function isNodeCnEnabled(node){
  if(!node)return obs.cnDisplayPairs.length>0;
  if('cn_enabled' in node)return Boolean(node.cn_enabled)&&obs.cnDisplayPairs.length>0;
  return obs.cnDisplayPairs.length>0;
}

function resolveLatencyMode(hasCustom,node=null){
  const cnEnabled=isNodeCnEnabled(node);
  if(!hasCustom&&!cnEnabled)return 'none';
  if(!hasCustom)return 'cn';
  if(!cnEnabled)return 'custom';
  if(obs.latSource==='cn')return 'cn';
  if(obs.latSource==='custom')return 'custom';
  const pinnedCustom=Boolean(node&&node.overview_latency?.mode==='custom');
  if(pinnedCustom||(!obs.cnDisplayPairs.length&&!obs.tempLatProv))return 'custom';
  return 'cn';
}

/* Metric switch stays in view; the four drawing options live in one popover (live.js toggles them,
   the open state is handled at the bottom of this file). */
function renderChartTools(){
  const metric=`<div class="seg tight mon-metric-seg" role="group" aria-label="指标">${[['latency','延迟'],['loss','丢包率']].map(([k,lb])=>`<button type="button" data-obs-lat-metric="${k}" class="${obs.latMetric===k?'on':''}" aria-pressed="${obs.latMetric===k}">${lb}</button>`).join('')}</div>`;
  const opt=(key,label)=>`<button type="button" class="rt-proto-opt mon-opt-row${obs[key]?' on':''}" data-obs-toggle-opt="${key}" aria-pressed="${obs[key]}"><span>${label}</span><b aria-hidden="true">${obs[key]?'✓':''}</b></button>`;
  const pop=obs.chartOptsOpen
    ?`<div class="rt-proto-pop mon-opts-pop" role="dialog" aria-label="图表选项">${opt('smooth','削峰平滑')}${opt('connectGaps','断点连线')}${opt('showExtrema','极值标记')}<div class="mon-opt-y"><span>纵轴</span><div class="seg tight" role="group" aria-label="纵轴">${Y_MODES.map(m=>`<button type="button" data-obs-ymode-set="${m.value}" class="${obs.yMode===m.value?'on':''}" aria-pressed="${obs.yMode===m.value}">${m.label}</button>`).join('')}</div></div></div>`
    :'';
  return `<div class="mon-tools" role="group" aria-label="图表设置">${metric}<div class="mon-dd-box mon-opts-box"><button type="button" class="mon-tool-btn${obs.chartOptsOpen?' is-open':''}" data-obs-chart-opts aria-expanded="${obs.chartOptsOpen}">图表选项 <span class="mon-caret" aria-hidden="true">▾</span></button>${pop}</div></div>`;
}

const NOT_ENABLED='这台机器没有开启这项检测。';
const NO_DATA_YET='还没有数据，首次采集完成后显示。';
const unavailable=(title,extra='')=>`<div class="live-unavailable"><h3>${esc(title)}</h3>${extra}</div>`;
const loadFailed=what=>`<div class="live-unavailable is-error"><h3>${esc(what)}没有加载出来</h3><button type="button" class="btn sm" data-obs-retry>重试</button></div>`;
const noIpv6=attr=>`<div class="live-unavailable is-nov6"><h3>这台机器没有公网 IPv6</h3><button type="button" class="nov6-switch-btn is-lg" ${attr}="ipv4">切换到 IPv4</button></div>`;

function renderCustomLatencyBox(nodeId,customCount,cnEnabled=false){
  const key=latKey(nodeId,obs.latRange,'ipv4','custom');
  const entry=obs.latencyCache.get(key);
  const srcTabs=cnEnabled
    ?`<div class="seg tight mon-src-seg" role="tablist" aria-label="延迟数据视角"><button type="button" role="tab" aria-selected="true" data-obs-lat-source="custom" class="on">自定义任务${customCount?` (${customCount})`:''}</button><button type="button" role="tab" aria-selected="false" data-obs-lat-source="cn">国内三网</button></div>`
    :'';
  const rangeBar=`<div class="mon-range-tabs" role="tablist" aria-label="监测时间窗口">${LAT_RANGE_TABS.map(([k,l])=>`<button type="button" role="tab" aria-selected="${obs.latRange===k}" data-obs-lat-range="${k}" class="${obs.latRange===k?'on':''}">${l}</button>`).join('')}</div>`;
  if(!entry||(entry.loading&&!entry.data))return `<section class="card live-card mon-card"><div class="mon-head"><div class="mon-head-l"><h3>持续监测</h3>${srcTabs}</div></div>${rangeBar}<p class="muted">正在读取…</p></section>`;
  if(entry.error)return `<section class="card live-card mon-card"><div class="mon-head"><div class="mon-head-l"><h3>持续监测</h3>${srcTabs}</div></div>${rangeBar}${loadFailed('延迟数据')}</section>`;
  const data=entry.data||{};
  const list=Array.isArray(data.custom_targets)?data.custom_targets:[];
  if(!list.length){
    return `<section class="card live-card mon-card"><div class="mon-head"><div class="mon-head-l"><h3>持续监测</h3>${srcTabs}</div></div>${rangeBar}${unavailable(NOT_ENABLED)}</section>`;
  }

  const allScopeSeries=[];
  const activeSeries=[];
  list.forEach((t,idx)=>{
    const pal=CUSTOM_PALETTE[idx%CUSTOM_PALETTE.length];
    const hidden=obs.customHidden.has(t.target_id);
    const sObj={
      id:t.target_id,
      key:`custom:${t.target_id}`,
      label:t.name,
      protocol:(t.protocol||'tcp').toUpperCase(),
      family:(t.family||'ipv4').toUpperCase(),
      intervalSec:t.interval_sec||60,
      color:pal.color,
      sw:pal.sw,
      cls:pal.cls,
      stats:t.stats||{},
      points:t.points||[],
      hidden,
    };
    allScopeSeries.push(sObj);
    if(!hidden)activeSeries.push(sObj);
  });

  const allHidden=activeSeries.length===0;
  const topCtl=`<div class="mon-top-ctl"><button type="button" class="mon-tool-btn" data-obs-custom-toggle-all="${allHidden?'show':'hide'}">${allHidden?'全部显示':'隐藏全部'}</button></div>`;
  const chartTools=renderChartTools();

  const chipsHtml=allScopeSeries.map(s=>{
    const tip=`${s.label} · ${s.protocol} · ${s.family} · 每 ${s.intervalSec} 秒`;
    return `<button type="button" class="mon-chip is-custom ${s.cls} ${s.hidden?'off':'on'}" data-obs-custom-toggle="${s.id}" aria-pressed="${!s.hidden}" title="${esc(tip)}"><i class="mon-sw ${s.sw}"></i><span>${esc(s.label)}</span></button>`;
  }).join('');

  const nowTs=data.now||Math.floor(Date.now()/1000);
  const winSec=data.window_seconds||({'1h':3600,live:7200,'4h':14400,'6h':21600,'24h':86400,'7d':604800,'30d':2592000}[obs.latRange]||14400);
  obs.lastRenderCtx={nodeId,activeSeries,allScopeSeries,nowTs,winSec};

  const emptyChartMsg=allHidden
    ?'已隐藏全部曲线，点上方名称或「全部显示」恢复。'
    :'这段时间没有数据。';
  const mainChartHtml=buildMainChartSvg(activeSeries,allScopeSeries,nowTs,winSec,emptyChartMsg);
  const thumbSvg=buildThumbnailSvg(activeSeries,nowTs,winSec);
  const sliderHtml=thumbSvg
    ?`<div class="mon-slider-row"><div class="mon-slider-track" id="mon-slider-track" aria-label="时间范围拖动缩放条">${thumbSvg}<div class="mon-slider-mask left" id="mon-sl-mask-l"></div><div class="mon-slider-mask right" id="mon-sl-mask-r"></div><div class="mon-slider-sel" id="mon-sl-sel" data-mon-sl="pan"></div><button type="button" class="mon-slider-handle left" id="mon-sl-hl" data-mon-sl="start" aria-label="拖动调整起始时间"><i></i></button><button type="button" class="mon-slider-handle right" id="mon-sl-hr" data-mon-sl="end" aria-label="拖动调整结束时间"><i></i></button></div><button type="button" class="mon-slider-reset" id="mon-sl-reset" data-obs-zoom-reset ${isFullZoom(obs.zoom)?'disabled':''}>恢复全部</button></div>`
    :'';

  const tableRows=(activeSeries.length?activeSeries:allScopeSeries).map(s=>{
    const st=s.stats||{};
    const failCls=typeof st.fail_rate==='number'&&st.fail_rate>=1?'obs-fail-high':'';
    const avgVal=st.avg_ms??st.median_ms;
    return `<tr class="mon-stat-row" data-mon-row-key="${esc(s.key)}"><td class="mon-td-name"><i class="mon-sw ${s.sw}"></i><span>${esc(s.label)}</span></td><td class="mon-td-pulse">${pulseStripSvg(s.points,nowTs,winSec)}</td><td class="mon-num">${fmtShortMs(avgVal)}</td><td class="mon-num">${fmtShortMs(st.jitter_ms)}</td><td class="mon-num ${failCls}">${fmtPct(st.fail_rate)}</td><td class="mon-num">${fmtShortMs(st.last_ms)}</td></tr>`;
  }).join('');

  return `<section class="card live-card mon-card mon-custom-card"><div class="mon-head"><div class="mon-head-l"><h3>持续监测</h3>${srcTabs}</div>${topCtl}</div>${rangeBar}<div class="mon-controls"><div class="mon-series-bar">${chartTools}</div><div class="mon-custom-chips">${chipsHtml}</div></div><div class="mon-chart-wrap" id="mon-chart-wrap">${mainChartHtml}</div>${sliderHtml}<div class="mon-tbl-wrap"><table class="mon-tbl"><thead><tr><th>目标</th><th>质量 / 丢包</th><th class="mon-num">平均</th><th class="mon-num">抖动</th><th class="mon-num">丢包</th><th class="mon-num">最新</th></tr></thead><tbody>${tableRows}</tbody></table></div></section>`;
}

function renderCnLatencyBox(nodeId,hasCustom=false,customCount=0,lacksIpv6=false,node=null){
  if(obs.latRange==='6h')obs.latRange='4h';
  const cnEnabled=isNodeCnEnabled(node);
  const mode=resolveLatencyMode(hasCustom,node);
  if(mode==='none'){
    return `<section class="card live-card mon-card"><div class="mon-head"><div class="mon-head-l"><h3>持续监测</h3></div></div>${unavailable(NOT_ENABLED)}</section>`;
  }
  if(mode==='custom'){
    return renderCustomLatencyBox(nodeId,customCount,cnEnabled);
  }
  const key=latKey(nodeId,obs.latRange,obs.latFamily,'cn');
  const entry=obs.latencyCache.get(key);
  const srcTabs=hasCustom?`<div class="seg tight mon-src-seg" role="tablist" aria-label="延迟数据视角"><button type="button" role="tab" aria-selected="false" data-obs-lat-source="custom">自定义任务${customCount?` (${customCount})`:''}</button><button type="button" role="tab" aria-selected="true" data-obs-lat-source="cn" class="on">国内三网</button></div>`:'';
  const topCtl=`<div class="mon-top-ctl"><div class="seg tight" role="group" aria-label="地址族">${['ipv4','ipv6'].map(f=>`<button type="button" data-obs-lat-family="${f}" class="${obs.latFamily===f?'on':''}" aria-pressed="${obs.latFamily===f}">${f.toUpperCase()}</button>`).join('')}</div></div>`;
  const rangeBar=`<div class="mon-range-tabs" role="tablist" aria-label="监测时间窗口">${LAT_RANGE_TABS.map(([k,l])=>`<button type="button" role="tab" aria-selected="${obs.latRange===k}" data-obs-lat-range="${k}" class="${obs.latRange===k?'on':''}">${l}</button>`).join('')}</div>`;
  if(!entry||(entry.loading&&!entry.data))return `<section class="card live-card mon-card"><div class="mon-head"><div class="mon-head-l"><h3>持续监测</h3>${srcTabs}</div>${topCtl}</div>${rangeBar}<p class="muted">正在读取…</p></section>`;
  if(entry.error)return `<section class="card live-card mon-card"><div class="mon-head"><div class="mon-head-l"><h3>持续监测</h3>${srcTabs}</div>${topCtl}</div>${rangeBar}${loadFailed('延迟数据')}</section>`;
  const data=entry.data||{};
  const cnList=Array.isArray(data.cn_targets)?data.cn_targets:[];
  const anyCnSample=cnList.some(t=>Array.isArray(t.points)&&t.points.some(p=>p.status==='ok'&&typeof p.rtt_ms==='number'));
  if(!cnList.length||(obs.latFamily==='ipv6'&&lacksIpv6&&!anyCnSample)){
    if(obs.latFamily==='ipv6'&&lacksIpv6){
      return `<section class="card live-card mon-card"><div class="mon-head"><div class="mon-head-l"><h3>持续监测</h3>${srcTabs}</div>${topCtl}</div>${rangeBar}${noIpv6('data-obs-lat-family')}</section>`;
    }
    return `<section class="card live-card mon-card"><div class="mon-head"><div class="mon-head-l"><h3>持续监测</h3>${srcTabs}</div>${topCtl}</div>${rangeBar}${unavailable(NO_DATA_YET)}</section>${chinaMapCard(data.province_map||{})}`;
  }
  const regions=[...new Set(cnList.map(t=>t.region).filter(Boolean))];
  const tempProv=obs.tempLatProv&&regions.includes(obs.tempLatProv)?obs.tempLatProv:'';
  const checkedPairs=obs.cnDisplayPairs.filter(p=>cnList.some(t=>t.region===p.region&&t.carrier===p.carrier));
  const checkedProvs=[...new Set(checkedPairs.map(p=>p.region))];
  const singleCheckedProv=!tempProv&&checkedProvs.length===1&&checkedPairs.length===3?checkedProvs[0]:'';

  // Case 1: Nothing checked in admin AND visitor hasn't picked a temporary province yet
  if(!tempProv&&!checkedPairs.length){
    obs.latRegion='';
    const provTrigger=`<div class="mon-dd-box"><button type="button" class="mon-prov-pill ${obs.provMenuOpen?'is-open':''}" data-obs-prov-toggle aria-expanded="${obs.provMenuOpen}"><span class="mon-pin-ico" aria-hidden="true">⌖</span><span>选择省份</span><span class="mon-caret" aria-hidden="true">▾</span></button>${obs.provMenuOpen?renderMatrixDropdown('base',regions,cnList):''}</div>`;
    return `<section class="card live-card mon-card"><div class="mon-head"><div class="mon-head-l"><h3>持续监测</h3>${srcTabs}</div>${topCtl}</div>${rangeBar}<div class="mon-controls"><div class="mon-series-bar"><div class="mon-series-row">${provTrigger}</div></div></div>${unavailable('选一个省份查看三网延迟')}</section>${chinaMapCard(data.province_map||{})}`;
  }

  // Case 2: Multi-item / custom-subset checked in admin (no visitor single-province temp override)
  if(!tempProv&&!singleCheckedProv){
    obs.latRegion=checkedProvs[0]||'';
    const ddLabel=checkedProvs.length===1?`${checkedProvs[0]} (${checkedPairs.length})`:`已选三网 (${checkedPairs.length})`;
    const provTrigger=`<div class="mon-dd-box"><button type="button" class="mon-prov-pill ${obs.provMenuOpen?'is-open':''}" data-obs-prov-toggle aria-expanded="${obs.provMenuOpen}"><span class="mon-pin-ico" aria-hidden="true">⌖</span><span>${esc(ddLabel)}</span><span class="mon-caret" aria-hidden="true">▾</span></button>${obs.provMenuOpen?renderMatrixDropdown('base',regions,cnList):''}</div>`;
    const checkedKeys=new Set(checkedPairs.map(p=>`${p.region}|${p.carrier}`));
    obs.pinned=obs.pinned.filter(p=>cnList.some(t=>t.region===p.region&&t.carrier===p.carrier)&&!checkedKeys.has(`${p.region}|${p.carrier}`)).slice(0,MAX_PINNED);

    const allScopeSeries=[];
    const activeSeries=[];
    checkedPairs.forEach((pair,idx)=>{
      const t=cnList.find(x=>x.region===pair.region&&x.carrier===pair.carrier);
      if(!t)return;
      const pal=CUSTOM_PALETTE[idx%CUSTOM_PALETTE.length];
      const skey=`${t.region}|${t.carrier}`;
      const hidden=obs.cnHidden.has(skey);
      const sObj={
        key:skey,
        label:`${t.region} ${t.carrier}`,
        color:pal.color,
        sw:pal.sw,
        cls:pal.cls,
        stats:t.stats||{},
        peakStats:t.peak_stats||{},
        points:t.points||[],
        hidden,
      };
      allScopeSeries.push(sObj);
      if(!hidden)activeSeries.push(sObj);
    });
    obs.pinned.forEach((p,i)=>{
      const t=cnList.find(x=>x.region===p.region&&x.carrier===p.carrier);
      if(!t)return;
      const pal=PIN_PALETTE[i%PIN_PALETTE.length];
      const sObj={
        key:`${t.region}|${t.carrier}`,
        label:`${t.region} ${t.carrier}`,
        color:pal.color,
        sw:pal.sw,
        stats:t.stats||{},
        peakStats:t.peak_stats||{},
        points:t.points||[],
      };
      allScopeSeries.push(sObj);
      activeSeries.push(sObj);
    });

    const carrierChips=allScopeSeries.filter(s=>checkedKeys.has(s.key)).map(s=>`<button type="button" class="mon-chip is-custom ${s.cls||''} ${s.hidden?'off':'on'}" data-obs-cn-toggle="${esc(s.key)}" aria-pressed="${!s.hidden}"><i class="mon-sw ${s.sw}"></i><span>${esc(s.label)}</span></button>`).join('');

    const atLimit=obs.pinned.length>=MAX_PINNED;
    const pinTrigger=`<div class="mon-dd-box"><button type="button" class="mon-pin-btn ${obs.pinMenuOpen?'is-open':''}" data-obs-pin-toggle ${atLimit?'disabled':''} aria-expanded="${obs.pinMenuOpen}">＋ 对比</button>${atLimit?'<span class="mon-pin-limit">最多钉 3 条，先移除一条</span>':''}${obs.pinMenuOpen&&!atLimit?renderMatrixDropdown('pin',regions,cnList):''}</div>`;
    const pinnedRow=obs.pinned.length
      ?`<div class="mon-pinned-row">${obs.pinned.map((p,i)=>{
        const pal=PIN_PALETTE[i%PIN_PALETTE.length];
        return `<button type="button" class="mon-chip on is-pinned" data-obs-pin-remove="${i}" aria-label="移除 ${esc(p.region)} ${esc(p.carrier)}"><i class="mon-sw ${pal.sw}"></i><span>${esc(p.region)} ${esc(p.carrier)}</span><em aria-hidden="true">×</em></button>`;
      }).join('')}</div>`
      :'';
    const chartTools=renderChartTools();

    const nowTs=data.now||Math.floor(Date.now()/1000);
    const winSec=data.window_seconds||({'1h':3600,live:7200,'4h':14400,'6h':21600,'24h':86400,'7d':604800,'30d':2592000}[obs.latRange]||14400);
    obs.lastRenderCtx={nodeId,activeSeries,allScopeSeries,nowTs,winSec};
    const cnEmptyMsg=(obs.latFamily==='ipv6'&&!anyCnSample)
      ?{html:`<div class="mon-chart-empty is-nov6"><p>这段时间没有 IPv6 数据。</p><button type="button" class="nov6-switch-btn" data-obs-lat-family="ipv4">切换到 IPv4</button></div>`}
      :(activeSeries.length===0?'已隐藏全部曲线，点上方名称恢复。':undefined);
    const mainChartHtml=buildMainChartSvg(activeSeries,allScopeSeries,nowTs,winSec,cnEmptyMsg);
    const thumbSvg=buildThumbnailSvg(activeSeries,nowTs,winSec);
    const sliderHtml=thumbSvg
      ?`<div class="mon-slider-row"><div class="mon-slider-track" id="mon-slider-track" aria-label="时间范围拖动缩放条">${thumbSvg}<div class="mon-slider-mask left" id="mon-sl-mask-l"></div><div class="mon-slider-mask right" id="mon-sl-mask-r"></div><div class="mon-slider-sel" id="mon-sl-sel" data-mon-sl="pan"></div><button type="button" class="mon-slider-handle left" id="mon-sl-hl" data-mon-sl="start" aria-label="拖动调整起始时间"><i></i></button><button type="button" class="mon-slider-handle right" id="mon-sl-hr" data-mon-sl="end" aria-label="拖动调整结束时间"><i></i></button></div><button type="button" class="mon-slider-reset" id="mon-sl-reset" data-obs-zoom-reset ${isFullZoom(obs.zoom)?'disabled':''}>恢复全部</button></div>`
      :'';
    const tableSource=activeSeries.length?activeSeries:allScopeSeries;
    const tableRows=tableSource.map(s=>{
      const st=s.stats||{};
      const failCls=typeof st.fail_rate==='number'&&st.fail_rate>=1?'obs-fail-high':'';
      const avgVal=st.avg_ms??st.median_ms;
      return `<tr class="mon-stat-row" data-mon-row-key="${esc(s.key)}"><td class="mon-td-name"><i class="mon-sw ${s.sw}"></i><span>${esc(s.label)}</span></td><td class="mon-td-pulse">${pulseStripSvg(s.points,nowTs,winSec)}</td><td class="mon-num">${fmtShortMs(avgVal)}</td><td class="mon-num">${fmtShortMs(st.jitter_ms)}</td><td class="mon-num ${failCls}">${fmtPct(st.fail_rate)}</td><td class="mon-num">${fmtShortMs(st.last_ms)}</td></tr>`;
    }).join('');
    return `<section class="card live-card mon-card"><div class="mon-head"><div class="mon-head-l"><h3>持续监测</h3>${srcTabs}</div>${topCtl}</div>${rangeBar}<div class="mon-controls"><div class="mon-series-bar"><div class="mon-series-row">${provTrigger}${pinTrigger}</div>${chartTools}</div><div class="mon-custom-chips">${carrierChips}</div>${pinnedRow}</div><div class="mon-chart-wrap" id="mon-chart-wrap">${mainChartHtml}</div>${sliderHtml}<div class="mon-tbl-wrap"><table class="mon-tbl"><thead><tr><th>目标</th><th>质量 / 丢包</th><th class="mon-num">平均</th><th class="mon-num">抖动</th><th class="mon-num">丢包</th><th class="mon-num">最新</th></tr></thead><tbody>${tableRows}</tbody></table></div></section>${chinaMapCard(data.province_map||{})}`;
  }

  // Case 3: Single province (either single province checked in admin like 江苏, or visitor temp-picked a province)
  obs.latRegion=tempProv||singleCheckedProv;
  obs.pinned=obs.pinned.filter(p=>cnList.some(t=>t.region===p.region&&t.carrier===p.carrier)&&!(p.region===obs.latRegion&&obs.latCarriers.has(p.carrier))).slice(0,MAX_PINNED);

  const curTargets=cnList.filter(t=>t.region===obs.latRegion);
  const provTrigger=`<div class="mon-dd-box"><button type="button" class="mon-prov-pill ${obs.provMenuOpen?'is-open':''}" data-obs-prov-toggle aria-expanded="${obs.provMenuOpen}"><span class="mon-pin-ico" aria-hidden="true">⌖</span><span>${esc(obs.latRegion)}</span><span class="mon-caret" aria-hidden="true">▾</span></button>${obs.provMenuOpen?renderMatrixDropdown('base',regions,cnList):''}</div>`;

  const carrierChips=CARRIER_LIST.filter(c=>c!=='教育网'||curTargets.some(t=>t.carrier===c)).map(c=>{
    const tgt=curTargets.find(t=>t.carrier===c);
    const has=!!tgt;
    const on=obs.latCarriers.has(c);
    const meta=CARRIER_META[c]||CARRIER_META['电信'];
    return `<button type="button" class="mon-chip ${on?'on':'off'}" data-obs-toggle-carrier="${c}" aria-pressed="${on}" ${has?'':'disabled'}><i class="mon-sw ${meta.sw}"></i><span>${c}</span></button>`;
  }).join('');

  const atLimit=obs.pinned.length>=MAX_PINNED;
  const pinTrigger=`<div class="mon-dd-box"><button type="button" class="mon-pin-btn ${obs.pinMenuOpen?'is-open':''}" data-obs-pin-toggle ${atLimit?'disabled':''} aria-expanded="${obs.pinMenuOpen}">＋ 对比</button>${atLimit?'<span class="mon-pin-limit">最多钉 3 条，先移除一条</span>':''}${obs.pinMenuOpen&&!atLimit?renderMatrixDropdown('pin',regions,cnList):''}</div>`;

  const pinnedRow=obs.pinned.length
    ?`<div class="mon-pinned-row">${obs.pinned.map((p,i)=>{
      const pal=PIN_PALETTE[i%PIN_PALETTE.length];
      return `<button type="button" class="mon-chip on is-pinned" data-obs-pin-remove="${i}" aria-label="移除 ${esc(p.region)} ${esc(p.carrier)}"><i class="mon-sw ${pal.sw}"></i><span>${esc(p.region)} ${esc(p.carrier)}</span><em aria-hidden="true">×</em></button>`;
    }).join('')}</div>`
    :'';

  const chartTools=renderChartTools();

  // All scope series (used by 'global' Y-axis: includes hidden carriers of current region + pinned)
  const allScopeSeries=[];
  const activeSeries=[];
  for(const c of CARRIER_LIST){
    const t=curTargets.find(x=>x.carrier===c);
    if(!t)continue;
    const meta=CARRIER_META[c]||CARRIER_META['电信'];
    const sObj={
      key:`${t.region}|${t.carrier}`,
      label:`${t.region} ${t.carrier}`,
      color:meta.color,
      sw:meta.sw,
      stats:t.stats||{},
      peakStats:t.peak_stats||{},
      points:t.points||[],
    };
    allScopeSeries.push(sObj);
    if(obs.latCarriers.has(c))activeSeries.push(sObj);
  }
  obs.pinned.forEach((p,i)=>{
    const t=cnList.find(x=>x.region===p.region&&x.carrier===p.carrier);
    if(!t)return;
    const pal=PIN_PALETTE[i%PIN_PALETTE.length];
    const sObj={
      key:`${t.region}|${t.carrier}`,
      label:`${t.region} ${t.carrier}`,
      color:pal.color,
      sw:pal.sw,
      stats:t.stats||{},
      peakStats:t.peak_stats||{},
      points:t.points||[],
    };
    allScopeSeries.push(sObj);
    activeSeries.push(sObj);
  });

  const nowTs=data.now||Math.floor(Date.now()/1000);
  const winSec=data.window_seconds||({'1h':3600,live:7200,'4h':14400,'6h':21600,'24h':86400,'7d':604800,'30d':2592000}[obs.latRange]||14400);
  obs.lastRenderCtx={nodeId,activeSeries,allScopeSeries,nowTs,winSec};

  const cnEmptyMsg=(obs.latFamily==='ipv6'&&!anyCnSample)
    ?{html:`<div class="mon-chart-empty is-nov6"><p>这段时间没有 IPv6 数据。</p><button type="button" class="nov6-switch-btn" data-obs-lat-family="ipv4">切换到 IPv4</button></div>`}
    :undefined;
  const mainChartHtml=buildMainChartSvg(activeSeries,allScopeSeries,nowTs,winSec,cnEmptyMsg);
  const thumbSvg=buildThumbnailSvg(activeSeries,nowTs,winSec);
  const sliderHtml=thumbSvg
    ?`<div class="mon-slider-row"><div class="mon-slider-track" id="mon-slider-track" aria-label="时间范围拖动缩放条">${thumbSvg}<div class="mon-slider-mask left" id="mon-sl-mask-l"></div><div class="mon-slider-mask right" id="mon-sl-mask-r"></div><div class="mon-slider-sel" id="mon-sl-sel" data-mon-sl="pan"></div><button type="button" class="mon-slider-handle left" id="mon-sl-hl" data-mon-sl="start" aria-label="拖动调整起始时间"><i></i></button><button type="button" class="mon-slider-handle right" id="mon-sl-hr" data-mon-sl="end" aria-label="拖动调整结束时间"><i></i></button></div><button type="button" class="mon-slider-reset" id="mon-sl-reset" data-obs-zoom-reset ${isFullZoom(obs.zoom)?'disabled':''}>恢复全部</button></div>`
    :'';

  const tableRows=activeSeries.map(s=>{
    const st=s.stats||{};
    const failCls=typeof st.fail_rate==='number'&&st.fail_rate>=1?'obs-fail-high':'';
    const avgVal=st.avg_ms??st.median_ms;
    return `<tr class="mon-stat-row" data-mon-row-key="${esc(s.key)}"><td class="mon-td-name"><i class="mon-sw ${s.sw}"></i><span>${esc(s.label)}</span></td><td class="mon-td-pulse">${pulseStripSvg(s.points,nowTs,winSec)}</td><td class="mon-num">${fmtShortMs(avgVal)}</td><td class="mon-num">${fmtShortMs(st.jitter_ms)}</td><td class="mon-num ${failCls}">${fmtPct(st.fail_rate)}</td><td class="mon-num">${fmtShortMs(st.last_ms)}</td></tr>`;
  }).join('');

  return `<section class="card live-card mon-card"><div class="mon-head"><div class="mon-head-l"><h3>持续监测</h3>${srcTabs}</div>${topCtl}</div>${rangeBar}<div class="mon-controls"><div class="mon-series-bar"><div class="mon-series-row">${provTrigger}${carrierChips}${pinTrigger}</div>${chartTools}</div>${pinnedRow}</div><div class="mon-chart-wrap" id="mon-chart-wrap">${mainChartHtml}</div>${sliderHtml}<div class="mon-tbl-wrap"><table class="mon-tbl"><thead><tr><th>目标</th><th>质量 / 丢包</th><th class="mon-num">平均</th><th class="mon-num">抖动</th><th class="mon-num">丢包</th><th class="mon-num">最新</th></tr></thead><tbody>${tableRows}</tbody></table></div></section>${chinaMapCard(data.province_map||{})}`;
}

function renderIntlBox(nodeId,lacksIpv6=false){
  const key=latKey(nodeId,'24h',obs.intlFamily,'intl');
  const entry=obs.latencyCache.get(key);
  const famCtl=`<div class="seg tight">${['ipv4','ipv6'].map(f=>`<button type="button" data-obs-intl-family="${f}" class="${obs.intlFamily===f?'on':''}">${f.toUpperCase()}</button>`).join('')}</div>`;
  if(!entry||(entry.loading&&!entry.data))return `<section class="card live-card intl-shell"><div class="intl-head"><div><h3>国际延迟</h3><div class="intl-updated">正在读取…</div></div><div class="right">${famCtl}</div></div></section>`;
  if(entry.error)return `<section class="card live-card intl-shell"><div class="intl-head"><div><h3>国际延迟</h3></div><div class="right">${famCtl}</div></div>${loadFailed('国际延迟')}</section>`;
  const groups=entry.data?.intl_groups||{};
  const groupKeys=Object.keys(groups);
  const orderedTabs=['AWS','网站','CDN','Telegram','IDC','运营商'].filter(g=>groupKeys.includes(g));
  for(const g of groupKeys)if(!orderedTabs.includes(g))orderedTabs.push(g);
  const anyIntlSample=Object.values(groups).some(arr=>Array.isArray(arr)&&arr.some(it=>(Array.isArray(it.points)&&it.points.some(p=>p.status==='ok'))||typeof it.stats?.median_ms==='number'));
  if(!orderedTabs.length||(obs.intlFamily==='ipv6'&&lacksIpv6&&!anyIntlSample)){
    if(obs.intlFamily==='ipv6'&&lacksIpv6){
      return `<section class="card live-card intl-shell"><div class="intl-head"><div><h3>国际延迟</h3></div><div class="right">${famCtl}</div></div>${noIpv6('data-obs-intl-family')}</section>`;
    }
    return `<section class="card live-card intl-shell"><div class="intl-head"><div><h3>国际延迟</h3></div><div class="right">${famCtl}</div></div>${unavailable(NO_DATA_YET)}</section>`;
  }
  if(!orderedTabs.includes(obs.intlGroup))obs.intlGroup=orderedTabs[0];
  const curItems=groups[obs.intlGroup]||[];

  // Compute pagination rounds (10 samples per round)
  let maxPts=0, latestAt=0;
  for(const item of curItems){
    const pts=Array.isArray(item.points)&&item.points.length?item.points:(item.recent||[]);
    if(pts.length>maxPts)maxPts=pts.length;
    const last=pts[pts.length-1]?.at||item.stats?.last_at||0;
    if(last>latestAt)latestAt=last;
  }
  const totalRounds=Math.max(1,Math.ceil(maxPts/10));
  if(obs.intlRoundOffset>=totalRounds)obs.intlRoundOffset=totalRounds-1;
  if(obs.intlRoundOffset<0)obs.intlRoundOffset=0;
  const offset=obs.intlRoundOffset;
  const curRound=totalRounds-offset;

  let roundTs=0;
  const sliceFor=item=>{
    const pts=Array.isArray(item.points)&&item.points.length?item.points:(item.recent||[]);
    const endIdx=Math.max(0,pts.length-offset*10);
    const startIdx=Math.max(0,endIdx-10);
    const sl=pts.slice(startIdx,endIdx);
    const tail=sl[sl.length-1]?.at||0;
    if(tail>roundTs)roundTs=tail;
    return sl;
  };

  // Group items by continent / sub-category
  const bucketMap=new Map();
  for(const item of curItems){
    const sub=item.continent||item.region||'';
    if(!bucketMap.has(sub))bucketMap.set(sub,[]);
    bucketMap.get(sub).push(item);
  }
  let subNames=[...bucketMap.keys()];
  if(obs.intlGroup==='AWS'){
    subNames.sort((a,b)=>{
      const ia=AWS_CONTINENT_ORDER.indexOf(a), ib=AWS_CONTINENT_ORDER.indexOf(b);
      return (ia===-1?99:ia)-(ib===-1?99:ib);
    });
  }
  const showSubTitle=obs.intlGroup==='AWS'||subNames.filter(Boolean).length>1;

  const sections=subNames.map(sub=>{
    const cards=(bucketMap.get(sub)||[]).map(item=>{
      const sl=sliceFor(item);
      const okVals=sl.filter(p=>p.status==='ok'&&typeof p.rtt_ms==='number').map(p=>p.rtt_ms).sort((a,b)=>a-b);
      const med=okVals.length
        ?(okVals.length%2?okVals[(okVals.length-1)/2]:(okVals[okVals.length/2-1]+okVals[okVals.length/2])/2)
        :(offset===0?item.stats?.median_ms??null:null);
      const allFail=sl.length>0&&okVals.length===0&&sl.some(p=>p.status==='failed');
      const cells=Array.from({length:10},(_,i)=>{
        const p=sl[sl.length-10+i];
        const cls=qualityCellClass(p);
        const title=p?`${fmtDate(p.at)} · ${p.status==='ok'?p.rtt_ms.toFixed(1)+' ms':p.status==='failed'?'连接失败':'无样本'}`:'暂无样本';
        return `<i class="intl-bar obs-qcell ${cls}" title="${esc(title)}"></i>`;
      }).join('');
      const msHtml=med!==null&&Number.isFinite(med)
        ?`<span class="intl-ms"><b>${med.toFixed(1)}</b><small>ms</small></span>`
        :allFail?`<span class="intl-ms is-fail"><b>失败</b></span>`
        :`<span class="intl-ms is-na"><b>—</b></span>`;
      const codeTip=item.region_code?` title="${esc(item.region_code)}"`:'';
      return `<article class="intl-item"${codeTip}><div class="intl-item-head"><span class="intl-item-name">${intlFlagHtml(item.country)}<b>${esc(item.name)}</b></span>${msHtml}</div><div class="intl-bars">${cells}</div></article>`;
    }).join('');
    return `<div class="intl-group">${showSubTitle&&sub?`<h4 class="intl-group-title">${esc(sub)}</h4>`:''}<div class="intl-grid">${cards}</div></div>`;
  }).join('');

  const tabsHtml=`<div class="intl-tabs" role="tablist">${orderedTabs.map(g=>`<button type="button" role="tab" aria-selected="${obs.intlGroup===g}" data-obs-intl-group="${esc(g)}" class="${obs.intlGroup===g?'on':''}">${esc(g)}</button>`).join('')}</div>`;
  const roundBar=`<div class="intl-round-bar"><button type="button" class="intl-round-latest ${offset===0?'on':''}" data-obs-intl-round="latest" ${offset===0?'disabled':''}>本轮</button><button type="button" class="intl-round-nav" data-obs-intl-round="prev" ${offset>=totalRounds-1?'disabled':''} aria-label="上一轮">‹</button><span class="intl-round-time">${esc(fmtMdHm(roundTs||latestAt))}</span><button type="button" class="intl-round-nav" data-obs-intl-round="next" ${offset<=0?'disabled':''} aria-label="下一轮">›</button><span class="intl-round-count">第 ${curRound} / ${totalRounds} 轮</span></div>`;
  const updatedText=latestAt?`更新于 ${fmtMdHm(latestAt)}`:NO_DATA_YET;
  return `<section class="card live-card intl-shell"><div class="intl-head"><div><h3>国际延迟</h3><div class="intl-updated">${esc(updatedText)}</div></div><div class="right">${famCtl}</div></div>${tabsHtml}${roundBar}${sections}</section>`;
}

function speedSqClass(carrier){
  if(carrier==='电信')return 'sq-ct';
  if(carrier==='联通')return 'sq-cu';
  if(carrier==='移动')return 'sq-cm';
  return 'sq-edu';
}

function speedBarColor(val,scaleMax){
  if(val<=0||scaleMax<=0)return '#d8ece2';
  const r=val/scaleMax;
  if(r>=0.82)return '#217a4b';
  if(r>=0.58)return '#3c9d66';
  if(r>=0.32)return '#64b885';
  return '#96d2ad';
}

function speedBarsSvg(perSec,scaleMax){
  const W=190, H=20;
  const slots=10;
  const arr=Array.isArray(perSec)?perSec.slice(0,slots):[];
  if(!arr.length){
    return `<svg class="spd-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" aria-hidden="true"><rect x="0" y="${H-2}" width="${W}" height="2" rx="1" fill="#e5ece8"/></svg>`;
  }
  const count=arr.length;
  const colW=W/slots;
  const maxRef=Math.max(scaleMax||1,1);
  const rects=arr.map((v,i)=>{
    const num=typeof v==='number'&&Number.isFinite(v)?Math.max(0,v):0;
    const h=Math.max(2,Math.min(H-2,Math.round((num/maxRef)*(H-2))));
    const x=(i*colW).toFixed(2);
    const w=(colW+(i<count-1?0.3:0)).toFixed(2);
    const fill=speedBarColor(num,maxRef);
    return `<rect x="${x}" y="${H-h}" width="${w}" height="${h}" fill="${fill}" data-sec-idx="${i}" data-sec-val="${num.toFixed(1)}"/>`;
  }).join('');
  return `<svg class="spd-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" aria-hidden="true">${rects}</svg>`;
}

function handleSpeedBarHover(boxEl,clientX){
  const tip=boxEl.querySelector('.spd-tip');
  if(!tip)return;
  const raw=boxEl.dataset.speedSeries||'';
  if(!raw)return;
  const vals=raw.split(',').map(Number).filter(v=>Number.isFinite(v));
  if(!vals.length)return;
  const rect=boxEl.getBoundingClientRect();
  const rel=Math.max(0,Math.min(0.999,(clientX-rect.left)/Math.max(1,rect.width)));
  const idx=Math.min(vals.length-1,Math.floor(rel*vals.length));
  const lo=Math.min(...vals), hi=Math.max(...vals);
  tip.textContent=`每秒速度 ${lo.toFixed(1)} – ${hi.toFixed(1)} Mbps · 第 ${idx+1}s ${vals[idx].toFixed(1)}`;
  tip.classList.add('on');
}

function clearSpeedBarHover(boxEl){
  const tip=boxEl?.querySelector('.spd-tip');
  if(tip)tip.classList.remove('on');
}

function renderSpeedProvPop(activeRegion,availRegions){
  const allBtn=`<div class="spd-pop-top"><button type="button" class="ov-pg-btn spd-all-btn${activeRegion==='全部'?' on':''}" data-obs-speed-region="全部">全部地区（已测 ${availRegions.size} 省）</button></div>`;
  const groups=REGION_GROUPS.map(([grp,provs])=>{
    const btns=provs.map(p=>{
      const has=availRegions.has(p);
      return `<button type="button" class="ov-pg-btn${p===activeRegion?' on':''}${has?'':' is-dim'}" data-obs-speed-region="${esc(p)}"${has?'':' disabled'}>${esc(p)}</button>`;
    }).join('');
    return `<div class="ov-pg-sec"><div class="ov-pg-title">${esc(grp)}</div><div class="ov-pg-grid">${btns}</div></div>`;
  }).join('');
  return `<div class="ov-prov-pop spd-prov-pop" role="dialog" aria-label="筛选测速地区">${allBtn}${groups}</div>`;
}

function renderSpeedBox(nodeId){
  const key=`${nodeId}:${obs.speedFamily}`;
  const entry=obs.speedCache.get(key);
  const dirTabs=`<div class="intl-tabs spd-tabs" role="tablist">${[['return','回程'],['outbound','去程']].map(([k,l])=>`<button type="button" role="tab" aria-selected="${obs.speedDir===k}" data-obs-speed-dir="${k}" class="${obs.speedDir===k?'on':''}">${l}</button>`).join('')}</div>`;
  if(!entry||(entry.loading&&!entry.data)){
    return `<section class="card live-card spd-shell"><div class="intl-head"><div><h3>单线程测速</h3><div class="intl-updated">正在读取…</div></div></div>${dirTabs}</section>`;
  }
  if(entry.error){
    return `<section class="card live-card spd-shell"><div class="intl-head"><div><h3>单线程测速</h3></div></div>${dirTabs}${loadFailed('测速数据')}</section>`;
  }
  const data=entry.data||{};
  const rounds=Array.isArray(data.rounds)?data.rounds:[];
  if(!rounds.length){
    return `<section class="card live-card spd-shell"><div class="intl-head"><div><h3>单线程测速</h3></div></div>${dirTabs}${unavailable(NOT_ENABLED)}</section>`;
  }
  const updatedText=data.updated_at?`更新于 ${fmtMdHm(data.updated_at)}`:'';
  const totalRounds=rounds.length;
  if(obs.speedRoundOffset>=totalRounds)obs.speedRoundOffset=totalRounds-1;
  if(obs.speedRoundOffset<0)obs.speedRoundOffset=0;
  const offset=obs.speedRoundOffset;
  const roundIdx=totalRounds-1-offset;
  const curRoundObj=rounds[roundIdx];
  const curRoundNo=roundIdx+1;
  const isReturn=obs.speedDir==='return';
  const rawList=Array.isArray(curRoundObj[obs.speedDir])?curRoundObj[obs.speedDir]:[];
  const byTarget=new Map(rawList.map(r=>[r.target,r]));
  const cfgTargets=Array.isArray(data.targets)&&data.targets.length?data.targets:[];
  const allTargets=[...cfgTargets];
  for(const r of rawList)if(!allTargets.includes(r.target))allTargets.push(r.target);

  const regionOfTarget=name=>{
    const hit=byTarget.get(name);
    if(hit?.region)return hit.region;
    for(const c of ['电信','联通','移动'])if(name.endsWith(c))return name.slice(0,-c.length);
    return '';
  };
  const carrierOfTarget=name=>{
    const hit=byTarget.get(name);
    if(hit?.carrier)return hit.carrier;
    for(const c of ['电信','联通','移动'])if(name.endsWith(c))return c;
    return '';
  };

  const availRegions=new Set(allTargets.map(regionOfTarget).filter(Boolean));
  if(obs.speedRegion!=='全部'&&!availRegions.has(obs.speedRegion))obs.speedRegion='全部';

  const visibleTargets=allTargets.filter(name=>{
    if(obs.speedRegion!=='全部'&&regionOfTarget(name)!==obs.speedRegion)return false;
    if(obs.speedCarrier!=='全部'&&carrierOfTarget(name)!==obs.speedCarrier)return false;
    return true;
  });

  let globalMax=0;
  for(const name of visibleTargets){
    const item=byTarget.get(name);
    if(!item)continue;
    if(typeof item.max_mbps==='number'&&item.max_mbps>globalMax)globalMax=item.max_mbps;
    for(const v of (item.per_sec||[]))if(typeof v==='number'&&v>globalMax)globalMax=v;
  }
  const scaleMax=Math.max(globalMax,10);

  const rowsHtml=visibleTargets.map(name=>{
    const item=byTarget.get(name);
    const carrier=carrierOfTarget(name);
    const sq=`<span class="spd-sq ${speedSqClass(carrier)}" aria-hidden="true"></span>`;
    if(!item){
      return `<tr><td class="spd-target">${sq}<span>${esc(name)}</span></td><td class="spd-bar-td"><div class="spd-bar-box is-empty">${speedBarsSvg([],scaleMax)}</div></td><td class="spd-num muted">—</td><td class="spd-num muted">—</td><td class="spd-num muted">—</td>${isReturn?'<td class="spd-num muted">—</td>':''}</tr>`;
    }
    const ok=item.status==='ok';
    const series=Array.isArray(item.per_sec)?item.per_sec:[];
    const seriesAttr=series.length?` data-speed-series="${series.map(v=>Number(v).toFixed(2)).join(',')}"`:'';
    const avgTxt=ok&&typeof item.avg_mbps==='number'?item.avg_mbps.toFixed(1):(item.status==='failed'?'失败':'—');
    const maxTxt=ok&&typeof item.max_mbps==='number'?item.max_mbps.toFixed(1):'—';
    const rttTxt=typeof item.tcp_rtt_ms==='number'?String(Math.round(item.tcp_rtt_ms)):'—';
    const retransTxt=typeof item.retrans_pkt==='number'?item.retrans_pkt.toLocaleString('en-US'):'—';
    return `<tr><td class="spd-target">${sq}<span>${esc(name)}</span></td><td class="spd-bar-td"><div class="spd-bar-box${series.length?'':' is-empty'}"${seriesAttr}>${speedBarsSvg(series,scaleMax)}<div class="spd-tip" aria-hidden="true"></div></div></td><td class="spd-num spd-avg${item.status==='failed'?' is-fail':''}">${esc(avgTxt)}</td><td class="spd-num">${esc(maxTxt)}</td><td class="spd-num">${esc(rttTxt)}</td>${isReturn?`<td class="spd-num">${esc(retransTxt)}</td>`:''}</tr>`;
  }).join('');

  const provBtnLabel=obs.speedRegion==='全部'?'全部地区':obs.speedRegion;
  const provDd=`<div class="mon-dd-box"><button type="button" class="ov-prov-btn rt-prov-btn${obs.speedProvMenuOpen?' is-open':''}" data-obs-speed-prov-toggle aria-expanded="${obs.speedProvMenuOpen}"><span class="mon-pin-ico" aria-hidden="true">⌖</span><span>${esc(provBtnLabel)}</span><span class="mon-caret" aria-hidden="true">▾</span></button>${obs.speedProvMenuOpen?renderSpeedProvPop(obs.speedRegion,availRegions):''}</div>`;
  const carSeg=`<div class="seg tight">${['全部','电信','联通','移动'].map(c=>`<button type="button" data-obs-speed-carrier="${c}" class="${obs.speedCarrier===c?'on':''}">${c}</button>`).join('')}</div>`;
  const headRight=`<div class="spd-head-ctl">${provDd}${carSeg}</div>`;

  const roundBar=`<div class="intl-round-bar"><button type="button" class="intl-round-latest ${offset===0?'on':''}" data-obs-speed-round="latest" ${offset===0?'disabled':''}>本轮测速</button><button type="button" class="intl-round-nav" data-obs-speed-round="prev" ${offset>=totalRounds-1?'disabled':''} aria-label="上一轮">‹</button><span class="intl-round-time">${esc(fmtMdHm(curRoundObj.round_at||curRoundObj.measured_at))}</span><button type="button" class="intl-round-nav" data-obs-speed-round="next" ${offset<=0?'disabled':''} aria-label="下一轮">›</button><span class="intl-round-count">第 ${curRoundNo} / ${totalRounds} 轮</span></div>`;
  const thead=isReturn
    ?`<thead><tr><th>目标</th><th>每秒速度</th><th class="spd-num">平均 Mbps</th><th class="spd-num">最大 Mbps</th><th class="spd-num">延迟 ms</th><th class="spd-num">重传包数</th></tr></thead>`
    :`<thead><tr><th>目标</th><th>每秒速度</th><th class="spd-num">平均 Mbps</th><th class="spd-num">最大 Mbps</th><th class="spd-num">延迟 ms</th></tr></thead>`;
  return `<section class="card live-card spd-shell"><div class="intl-head"><div><h3>单线程测速</h3>${updatedText?`<div class="intl-updated">${esc(updatedText)}</div>`:''}</div>${headRight}</div>${dirTabs}${roundBar}<div class="live-scroll"><table class="spd-tbl">${thead}<tbody>${rowsHtml}</tbody></table></div></section>`;
}

function foldHopsByAsn(hops){
  const out=[];
  for(const h of hops){
    const key=h.asn?`AS${h.asn}`:'*';
    const prev=out[out.length-1];
    if(prev&&prev._key===key){
      prev.count++;
      prev.hopRange=`${prev.firstHop}–${h.hop}`;
      if(typeof h.avg_ms==='number')prev.avgs.push(h.avg_ms);
      if(typeof h.best_ms==='number')prev.best_ms=prev.best_ms===null?h.best_ms:Math.min(prev.best_ms,h.best_ms);
      if(typeof h.wrst_ms==='number')prev.wrst_ms=prev.wrst_ms===null?h.wrst_ms:Math.max(prev.wrst_ms,h.wrst_ms);
      if(typeof h.last_ms==='number')prev.last_ms=h.last_ms;
      if(typeof h.loss_pct==='number')prev.losses.push(h.loss_pct);
      if(!prev.location&&h.location)prev.location=h.location;
      if(!prev.ip&&h.ip){prev.ip=h.ip;prev.hostname=h.hostname||'';}
      if(!prev.country_code&&h.country_code)prev.country_code=h.country_code;
    }else{
      out.push({
        _key:key,firstHop:h.hop,hopRange:String(h.hop),count:1,
        asn:h.asn,org:h.org,location:h.location,country_code:h.country_code||'',
        ip:h.ip||'',hostname:h.hostname||'',whois:h.whois||'',isp:h.isp||'',
        avgs:typeof h.avg_ms==='number'?[h.avg_ms]:[],
        losses:typeof h.loss_pct==='number'?[h.loss_pct]:[],
        best_ms:typeof h.best_ms==='number'?h.best_ms:null,
        wrst_ms:typeof h.wrst_ms==='number'?h.wrst_ms:null,
        last_ms:typeof h.last_ms==='number'?h.last_ms:null,
      });
    }
  }
  return out.map(x=>({
    hop:x.count>1?`${x.hopRange} ×${x.count}`:x.hopRange,
    asn:x.asn,org:x.org,location:x.location,country_code:x.country_code||'',
    ip:x.ip,hostname:x.hostname,whois:x.whois,isp:x.isp,
    loss_pct:x.losses.length?x.losses.reduce((a,b)=>a+b,0)/x.losses.length:null,
    last_ms:x.last_ms,
    avg_ms:x.avgs.length?x.avgs.reduce((a,b)=>a+b,0)/x.avgs.length:null,
    best_ms:x.best_ms,wrst_ms:x.wrst_ms,
  }));
}

function ipv4Int(ip){
  const m=/^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/.exec(String(ip||''));
  if(!m)return null;
  return (+m[1])*16777216+(+m[2])*65536+(+m[3])*256+(+m[4]);
}
function inV4Prefix(ip,base,bits){
  const n=ipv4Int(ip), b=ipv4Int(base);
  if(n===null||b===null)return false;
  const size=2**(32-bits);
  return Math.floor(n/size)===Math.floor(b/size);
}
const HOP_NET_BY_ASN={
  4809:['CN2','premium'],23764:['CTGNet','premium'],9929:['9929','premium'],58807:['CMIN2','premium'],
  10099:['CUG','quality'],58453:['CMI','ordinary'],4134:['163','ordinary'],4837:['4837','ordinary'],
  9808:['CMNET','ordinary'],4538:['CERNET','ordinary'],
  4811:['163','ordinary'],4812:['163','ordinary'],4813:['163','ordinary'],4816:['163','ordinary'],23650:['163','ordinary'],23724:['163','ordinary'],38283:['163','ordinary'],
  4808:['4837','ordinary'],17621:['4837','ordinary'],17622:['4837','ordinary'],17623:['4837','ordinary'],17816:['4837','ordinary'],
  24400:['CMNET','ordinary'],24445:['CMNET','ordinary'],56040:['CMNET','ordinary'],56041:['CMNET','ordinary'],56042:['CMNET','ordinary'],
  56044:['CMNET','ordinary'],56046:['CMNET','ordinary'],56047:['CMNET','ordinary'],56048:['CMNET','ordinary'],
};
const _TRANSIT_NAMES={174:'Cogent',2914:'NTT',3356:'Lumen',1299:'Arelion',3491:'PCCW',6453:'TATA',3257:'GTT',6939:'HE',4637:'Telstra',6461:'Zayo',7473:'SingTel',9304:'HGC',4766:'KT',2516:'KDDI',13335:'Cloudflare'};
function hopNetTag(h){
  if(!h)return null;
  const ip=h.ip||'';
  if(inV4Prefix(ip,'59.43.0.0',16))return {label:'CN2',tier:'premium'};
  if(inV4Prefix(ip,'202.97.0.0',16))return {label:'163',tier:'ordinary'};
  if(inV4Prefix(ip,'219.158.0.0',16))return {label:'4837',tier:'ordinary'};
  if(inV4Prefix(ip,'221.183.0.0',16)||inV4Prefix(ip,'111.24.0.0',14))return {label:'CMNET',tier:'ordinary'};
  const hit=HOP_NET_BY_ASN[h.asn];
  return hit?{label:hit[0],tier:hit[1]}:null;
}
function routeChainSummary(hops){
  const steps=[];
  for(const h of hops||[]){
    if(!h||!h.asn)continue;
    const net=hopNetTag(h);
    const label=net?net.label:(_TRANSIT_NAMES[h.asn]||`AS${h.asn}`);
    if(steps.length&&steps[steps.length-1].label===label)continue;
    steps.push({label,tier:net?net.tier:'transit'});
  }
  if(steps.length<2)return '';
  const shown=steps.length>8?[...steps.slice(0,4),{label:'…',tier:'gap'},...steps.slice(-3)]:steps;
  return `<div class="rt-chain"><span class="rt-chain-k">线路链</span>${shown.map((s,i)=>`${i?'<span class="rt-chain-arr" aria-hidden="true">→</span>':''}<span class="rt-chain-step is-${s.tier}">${esc(s.label)}</span>`).join('')}</div>`;
}

const ROUTE_TIER_RANK={
  'CN2 GIA':3,'CTGGIA':3,'CTGNet':3,'AS9929':3,'9929':3,'CMIN2':3,
  'CN2 GT':2,'CUG':2,'10099':2,
  '163':1,'AS4837':1,'4837':1,'CMI':1,'CMNET':1,'CERNET':1,
};

function fmtMd(ts){
  if(typeof ts!=='number'||ts<=0)return '';
  const d=new Date(ts*1000);
  const p=n=>String(n).padStart(2,'0');
  return `${p(d.getMonth()+1)}/${p(d.getDate())}`;
}

function hopLocationHtml(h){
  const loc=String(h.location||'').trim();
  let cc=String(h.country_code||'').trim().toUpperCase();
  if(!cc&&loc){
    if(/^(中国|北京|上海|广东|四川|浙江|江苏|福建|湖北|湖南|河南|河北|山东|陕西|重庆|天津|广西|云南|安徽|江西|辽宁|吉林|黑龙江|山西|贵州|甘肃|海南|内蒙古|宁夏|青海|新疆|西藏)/.test(loc))cc='CN';
    else if(loc.includes('香港'))cc='HK';
    else if(loc.includes('台湾'))cc='TW';
    else if(loc.includes('新加坡'))cc='SG';
    else if(loc.includes('日本'))cc='JP';
    else if(loc.includes('韩国')||loc==='ICN')cc='KR';
    else if(loc.includes('美国'))cc='US';
  }
  if(!cc&&!loc)return `<span class="muted">—</span>`;
  return `<span class="rt-loc">${cc?intlFlagHtml(cc):''}${loc?`<span>${esc(loc)}</span>`:''}</span>`;
}

function renderRouteProvGrid(activeProv,availSet){
  const groups=REGION_GROUPS.map(([grp,provs])=>{
    const btns=provs.map(p=>{
      const has=availSet.has(p);
      return `<button type="button" class="ov-pg-btn${p===activeProv?' on':''}${has?'':' is-dim'}" data-obs-route-prov="${esc(p)}"${has?'':' disabled'}>${esc(p)}</button>`;
    }).join('');
    return `<div class="ov-pg-sec"><div class="ov-pg-title">${esc(grp)}</div><div class="ov-pg-grid">${btns}</div></div>`;
  }).join('');
  return `<div class="ov-prov-pop rt-prov-pop" role="dialog" aria-label="选择路由省份">${groups}</div>`;
}

function renderRouteChangesCard(changes,nodeId){
  if(nodeId&&obs.routeChangesNodeId!==nodeId){
    obs.routeChangesNodeId=nodeId;
    obs.routeChangesExpanded=false;
  }
  if(!changes||!changes.length){
    return `<section class="card live-card rc-card"><div class="intl-head"><div><h3>线路变化记录</h3></div></div><p class="rc-empty">最近没有线路变化。</p></section>`;
  }
  const LIMIT=5;
  const total=changes.length;
  const expanded=!!obs.routeChangesExpanded;
  const visible=expanded||total<=LIMIT?changes:changes.slice(0,LIMIT);
  const rows=visible.map(ch=>{
    const md=fmtMd(ch.changed_at);
    const parts=[];
    if(ch.direction==='outbound')parts.push('去程');
    if(ch.carrier)parts.push(ch.carrier);
    if(ch.region)parts.push(ch.region);
    if(ch.protocol&&ch.direction!=='outbound')parts.push(ch.protocol.toUpperCase());
    if(ch.scope==='transit')parts.push('海外承运商');
    const title=parts.join(' · ');
    const oldRank=ROUTE_TIER_RANK[ch.old_label]||0;
    const newRank=ROUTE_TIER_RANK[ch.new_label]||0;
    const isDown=oldRank>0&&newRank>0&&newRank<oldRank;
    const isUp=newRank>oldRank&&newRank>=2;
    const pillTone=isDown?' is-down':(isUp?' is-up':'');
    const recHtml=ch.recovered_at?`<span class="rc-rec">${esc(fmtMd(ch.recovered_at))} 恢复</span>`:'';
    return `<div class="rc-row"><span class="rc-date">${esc(md)}</span><span class="rc-title">${esc(title)}</span><div class="rc-trans"><span class="rc-old">${esc(ch.old_label)}</span><span class="rc-arr" aria-hidden="true">→</span><span class="rc-pill${pillTone}">${esc(ch.new_label)}</span>${recHtml}</div></div>`;
  }).join('');
  const pathSet=new Set(changes.map(ch=>`${ch.direction||'return'}|${ch.carrier||''}|${ch.region||''}|${ch.protocol||''}|${ch.scope||''}`));
  const toggleBtn=total>LIMIT
    ?`<button type="button" class="rc-more-btn" data-obs-rc-toggle aria-expanded="${expanded}">${expanded?'收起':`展开全部 (${total})`}</button>`
    :'';
  const foot=`<div class="rc-foot">近 30 天 ${pathSet.size} 条路径有波动</div>`;
  return `<section class="card live-card rc-card"><div class="intl-head"><div><h3>线路变化记录</h3></div></div><div class="rc-list">${rows}</div>${toggleBtn}${foot}</section>`;
}

function renderRoutesBox(nodeId){
  const entry=obs.routeCache.get(nodeId);
  const dirLabel=obs.routeDir==='outbound'?'去程路由':'回程路由';
  const dirCtl=`<div class="seg tight">${[['return','回程'],['outbound','去程']].map(([k,l])=>`<button type="button" data-obs-route-dir="${k}" class="${obs.routeDir===k?'on':''}">${l}</button>`).join('')}</div>`;
  const modeTabs=`<div class="intl-tabs spd-tabs rt-mode-tabs" role="tablist">${[['hop','逐跳'],['asn','按 AS 折叠']].map(([k,l])=>`<button type="button" role="tab" aria-selected="${obs.routeMode===k}" data-obs-route-mode="${k}" class="${obs.routeMode===k?'on':''}">${l}</button>`).join('')}</div>`;
  if(!entry||(entry.loading&&!entry.routes))return `<section class="card live-card rt-shell"><div class="rt-head"><div class="rt-head-l"><h3>${dirLabel}</h3>${dirCtl}</div></div>${modeTabs}<p class="muted">正在读取…</p></section>`;
  if(entry.error)return `<section class="card live-card rt-shell"><div class="rt-head"><div class="rt-head-l"><h3>${dirLabel}</h3>${dirCtl}</div></div>${modeTabs}${loadFailed('路由数据')}</section>`;
  const all=entry.routes||[];
  const changes=entry.changes||[];
  const dirPool=all.filter(r=>(r.direction||'return')===obs.routeDir);
  if(!dirPool.length){
    return `<section class="card live-card rt-shell"><div class="rt-head"><div class="rt-head-l"><h3>${dirLabel}</h3>${dirCtl}</div></div>${modeTabs}${unavailable(NOT_ENABLED)}</section>${renderRouteChangesCard(changes,nodeId)}`;
  }

  // Combo selector: default to TCP · IPv4 for both return and outbound when available
  const combos=[['tcp','ipv4'],['icmp','ipv4'],['tcp','ipv6'],['icmp','ipv6']];
  const availCombos=new Set(dirPool.map(r=>`${r.protocol}:${r.family}`));
  let curCombo=`${obs.routeProto}:${obs.routeFamily}`;
  if(!availCombos.has(curCombo)){
    const pref=combos.find(([pr,fm])=>availCombos.has(`${pr}:${fm}`));
    if(pref){obs.routeProto=pref[0];obs.routeFamily=pref[1];}
    else{obs.routeProto=dirPool[0].protocol;obs.routeFamily=dirPool[0].family;}
    curCombo=`${obs.routeProto}:${obs.routeFamily}`;
  }
  // Include all regions available in the selected IP family across TCP/ICMP,
  // preferring the selected protocol per carrier and falling back to the alternate
  // protocol when a carrier/province only succeeded on ICMP or TCP.
  const famPool=dirPool.filter(r=>r.family===obs.routeFamily);
  const availRegions=new Set(famPool.map(r=>r.region).filter(Boolean));
  const regions=[...availRegions];
  if(!obs.routeRegion||!availRegions.has(obs.routeRegion)){
    const pref=[obs.tempLatProv,obs.tempOvProv,...obs.cnDisplayPairs.map(p=>p.region)].find(p=>p&&availRegions.has(p));
    obs.routeRegion=pref||(regions[0]||'');
  }
  const byCarrier=new Map();
  for(const r of famPool){
    if(r.region!==obs.routeRegion)continue;
    const prev=byCarrier.get(r.carrier);
    if(!prev||(r.protocol===obs.routeProto&&prev.protocol!==obs.routeProto)){
      byCarrier.set(r.carrier,r);
    }
  }
  const regRoutes=[...byCarrier.values()];
  const carrierOrder={'电信':0,'联通':1,'移动':2,'教育网':3};
  regRoutes.sort((a,b)=>(carrierOrder[a.carrier]??9)-(carrierOrder[b.carrier]??9));
  if(!obs.routeCarrier||!regRoutes.some(r=>r.carrier===obs.routeCarrier))obs.routeCarrier=regRoutes[0]?.carrier||'';
  const current=regRoutes.find(r=>r.carrier===obs.routeCarrier)||regRoutes[0];
  const fallbackNote=current&&current.protocol!==obs.routeProto?` · 本省没有 ${obs.routeProto.toUpperCase()} 结果，显示 ${current.protocol.toUpperCase()}`:'';

  const protoMenu=obs.routeProtoMenuOpen?`<div class="rt-proto-pop" role="menu">${combos.map(([pr,fm])=>{
    const key=`${pr}:${fm}`, has=availCombos.has(key);
    return `<button type="button" class="rt-proto-opt${key===curCombo?' on':''}${has?'':' is-dim'}" data-obs-route-combo="${key}"${has?'':' disabled'}>${pr.toUpperCase()} · ${fm.toUpperCase()}</button>`;
  }).join('')}</div>`:'';
  const protoDd=`<div class="mon-dd-box"><button type="button" class="rt-proto-btn${obs.routeProtoMenuOpen?' is-open':''}" data-obs-route-proto-toggle aria-expanded="${obs.routeProtoMenuOpen}"><span>${obs.routeProto.toUpperCase()} · ${obs.routeFamily.toUpperCase()}</span><span class="mon-caret" aria-hidden="true">▾</span></button>${protoMenu}</div>`;

  const provDd=`<div class="mon-dd-box"><button type="button" class="ov-prov-btn rt-prov-btn${obs.routeProvMenuOpen?' is-open':''}" data-obs-route-prov-toggle aria-expanded="${obs.routeProvMenuOpen}"><span class="mon-pin-ico" aria-hidden="true">⌖</span><span>${esc(obs.routeRegion||'全部')}</span><span class="mon-caret" aria-hidden="true">▾</span></button>${obs.routeProvMenuOpen?renderRouteProvGrid(obs.routeRegion,availRegions):''}</div>`;

  const pills=regRoutes.map(r=>{
    const isPrem=(ROUTE_TIER_RANK[r.route_label]||0)>=3;
    return `<button type="button" class="obs-route-pill${r.carrier===current.carrier?' on':''}${isPrem?' is-prem':''}" data-obs-route-carrier="${esc(r.carrier)}"><span>${esc(r.carrier)}</span>${r.route_label?`<b>${esc(r.route_label)}</b>`:''}</button>`;
  }).join('');

  const hops=obs.routeMode==='asn'?foldHopsByAsn(current.hops||[]):current.hops||[];
  const rows=hops.map((h,i)=>{
    const prevHop=i>0?hops[i-1].hop:null;
    const sameTtl=obs.routeMode!=='asn'&&prevHop!==null&&String(prevHop)===String(h.hop);
    const silent=!h.ip&&!h.asn&&!(typeof h.avg_ms==='number'&&h.avg_ms>0);
    const isFullLoss=typeof h.loss_pct==='number'&&h.loss_pct>=99.9&&!(typeof h.avg_ms==='number'&&h.avg_ms>0);
    const net=hopNetTag(h);
    const ipCell=h.ip
      ?`<span class="rt-ip">${esc(h.ip)}</span>${h.hostname?`<small class="rt-host" title="${esc(h.hostname)}">${esc(h.hostname)}</small>`:''}`
      :(silent||isFullLoss?'<span class="rt-star">*</span>':'<span class="rt-masked" title="本机所在网段或内网地址已遮蔽">已遮蔽</span>');
    const asnTop=h.asn?`<span class="rt-asn">AS${h.asn}</span>${net?`<span class="rt-net ${net.tier}">${esc(net.label)}</span>`:''}`:'';
    const asnSub=h.whois?`<small class="rt-whois">${esc(h.whois)}</small>`:'';
    const owner=String(h.org||h.isp||'').trim();
    const whereTop=silent?'':hopLocationHtml(h);
    const whereSub=!silent&&owner?`<small class="rt-owner" title="${esc(owner)}">${esc(owner)}</small>`:'';
    const lossCls=typeof h.loss_pct==='number'&&h.loss_pct>=20?'obs-fail-high':'muted';
    const ms=(!isFullLoss&&typeof h.avg_ms==='number'&&Number.isFinite(h.avg_ms))?h.avg_ms:null;
    const tip=ms!==null?[`Last ${typeof h.last_ms==='number'?h.last_ms.toFixed(1):'—'}`,`Best ${typeof h.best_ms==='number'?h.best_ms.toFixed(1):'—'}`,`Wrst ${typeof h.wrst_ms==='number'?h.wrst_ms.toFixed(1):'—'} ms`].join(' · '):'';
    const msCell=ms!==null?`<span class="rt-ms" title="${esc(tip)}">${ms.toFixed(1)} ms</span>`:'';
    const lossTxt=silent?'':(typeof h.loss_pct==='number'?fmtPct(h.loss_pct):'');
    return `<tr class="${silent?'rt-row-silent':''}${sameTtl?' rt-row-ecmp':''}"><td class="rt-ttl">${sameTtl?'':esc(h.hop)}</td><td class="rt-addr">${ipCell}</td><td class="rt-netcell"><div class="rt-netline">${asnTop}</div>${asnSub}</td><td class="rt-where">${whereTop}${whereSub}</td><td class="${lossCls} rt-loss">${lossTxt}</td><td class="rt-mscell">${msCell}</td></tr>`;
  }).join('');
  const chain=routeChainSummary(current.hops||[]);

  const srcNote=`测于 ${fmtMdHm(current.measured_at)}${fallbackNote}`;

  return `<section class="card live-card rt-shell"><div class="rt-head"><div class="rt-head-l"><h3>${dirLabel}</h3>${dirCtl}</div>${protoDd}</div>${modeTabs}<div class="obs-toolbar rt-toolbar">${provDd}<div class="obs-route-pills">${pills}</div></div>${chain}<div class="rt-meta">${esc(srcNote)}</div><div class="live-scroll"><table class="tbl live-table obs-mtr-tbl rt-hop-tbl"><thead><tr><th>跳</th><th>IP / 主机名</th><th>ASN · 网络</th><th>位置 · 运营商</th><th>丢包</th><th class="rt-mscell">延迟</th></tr></thead><tbody>${rows}</tbody></table></div></section>${renderRouteChangesCard(changes,nodeId)}`;
}

/* ---------- Chained Network Calculator (PickMyVPS style) ---------- */
function projectCoords(points,overview){
  if(!points.length)return {vx:0,vy:0,vw:900,vh:365,lonShift:0,toXY:(lon,lat)=>[(lon+180)*2.5,(82-lat)*2.5]};
  const lons=points.map(p=>p.lon);
  const directSpan=Math.max(...lons)-Math.min(...lons);
  const shiftedLons=lons.map(x=>x<0?x+360:x);
  const pacificSpan=Math.max(...shiftedLons)-Math.min(...shiftedLons);
  const usePacific=!overview&&pacificSpan<directSpan-15;
  const toXY=(lon,lat)=>{
    const adj=usePacific&&lon<0?lon+360:lon;
    return [(adj+180)*2.5,(82-lat)*2.5];
  };
  if(overview)return {vx:0,vy:0,vw:900,vh:365,usePacific:false,toXY};
  const coords=points.map(p=>toXY(p.lon,p.lat));
  let minX=Math.min(...coords.map(c=>c[0])), maxX=Math.max(...coords.map(c=>c[0]));
  let minY=Math.min(...coords.map(c=>c[1])), maxY=Math.max(...coords.map(c=>c[1]));
  const padX=Math.max(70,(maxX-minX)*0.32), padY=Math.max(46,(maxY-minY)*0.35);
  minX-=padX; maxX+=padX; minY=Math.max(0,minY-padY); maxY=Math.min(365,maxY+padY);
  let vw=Math.max(210,maxX-minX), vh=Math.max(130,maxY-minY);
  const targetRatio=1.72;
  if(vw/vh<targetRatio){const want=vh*targetRatio;minX-=(want-vw)/2;vw=want;}
  else{const want=vw/targetRatio;minY=Math.max(0,minY-(want-vh)/2);vh=want;}
  return {vx:minX,vy:minY,vw,vh,usePacific,toXY};
}

function evalChain(chain,ctx){
  const dest=ctx.nodeById(chain.dest);
  const hops=chain.hops.map(ctx.nodeById).filter(Boolean);
  const nodes=[...hops,...(dest?[dest]:[])];
  const segments=[];
  const matrix=obs.matrix||{origin_to_node:{},node_to_node:{}};
  let total=0, peakTotal=0, allMeasured=nodes.length>0&&!!(chain.origin&&chain.carrier), allPeak=allMeasured;
  let hasProbing=false;
  if(nodes.length){
    const first=nodes[0];
    const fam=(first.id===dest?.id?chain.destFamily:chain.hopFamily[first.id]||'ipv4').toLowerCase();
    if(chain.origin&&chain.carrier){
      const rec=matrix.origin_to_node?.[chain.origin]?.[chain.carrier]?.[String(first.id)]?.[fam]||null;
      const ms=rec?.rtt_ms??null, pk=rec?.peak_ms??null;
      if(ms===null)allMeasured=false; else total+=ms;
      if(pk===null)allPeak=false; else peakTotal+=pk;
      segments.push({isPeer:false,state:ms!==null?'ready':'idle',fromLabel:`${chain.origin}${chain.carrier}`,toLabel:first.name,fromCoord:ctx.originCoord(chain.origin),toCoord:ctx.nodeCoord(first),family:fam,rtt_ms:ms,peak_ms:pk,loss_pct:rec?.fail_rate??null,method:'',reason:''});
    }else{
      allMeasured=false;allPeak=false;
      segments.push(null);
    }
    for(let i=0;i<nodes.length-1;i++){
      const a=nodes[i],b=nodes[i+1];
      const bFam=(b.id===dest?.id?chain.destFamily:chain.hopFamily[b.id]||'ipv4').toLowerCase();
      const leg=getPeerLeg(a.id,b.id,bFam);
      const lms=leg.state==='ready'?leg.rtt_ms:null;
      const lpk=leg.state==='ready'?(leg.peak_ms??null):null;
      if(leg.state==='probing')hasProbing=true;
      if(lms===null)allMeasured=false; else total+=lms;
      if(lpk===null)allPeak=false; else peakTotal+=lpk;
      segments.push({
        isPeer:true,
        srcId:a.id,
        dstId:b.id,
        state:leg.state||'idle',
        fromLabel:a.name,
        toLabel:b.name,
        fromCoord:ctx.nodeCoord(a),
        toCoord:ctx.nodeCoord(b),
        family:bFam,
        rtt_ms:lms,
        peak_ms:lpk,
        loss_pct:leg.loss_pct??null,
        method:leg.method||'',
        reason:leg.reason||'',
      });
    }
  }else{
    allMeasured=false;allPeak=false;
  }
  return {dest,hops,nodes,segments,hasProbing,total:allMeasured?total:null,peakTotal:allPeak?peakTotal:null};
}

function shortErrPill(reason){
  const r=String(reason||'');
  if(r.includes('IPv6'))return '无IPv6';
  if(r.includes('升级'))return '需升级';
  if(r.includes('离线'))return '离线';
  if(r.includes('超时'))return '超时';
  if(r.includes('不可达')||r.includes('Ping'))return '不可达';
  return '未测';
}

function renderChainMap(evaluatedChains,ctx){
  const land=typeof worldLand==='string'?worldLand:'';
  const allPts=[];
  for(const item of evaluatedChains){
    for(const seg of item.ev.segments){
      if(!seg)continue;
      if(seg.fromCoord)allPts.push(seg.fromCoord);
      if(seg.toCoord)allPts.push(seg.toCoord);
    }
  }
  const proj=projectCoords(allPts,obs.mapOverview);
  const kScale=Math.max(0.18,Math.min(1.0,proj.vw/780));
  const landSvg=proj.usePacific?`<path class="net-land" d="${esc(land)}" fill="#e4ecef" stroke="#cfdce2" stroke-width="0.7" vector-effect="non-scaling-stroke" fill-rule="evenodd"/><path class="net-land" d="${esc(land)}" transform="translate(900 0)" fill="#e4ecef" stroke="#cfdce2" stroke-width="0.7" vector-effect="non-scaling-stroke" fill-rule="evenodd"/>`:`<path class="net-land" d="${esc(land)}" fill="#e4ecef" stroke="#cfdce2" stroke-width="0.7" vector-effect="non-scaling-stroke" fill-rule="evenodd"/>`;
  const linesSvg=[], pillsSvg=[], dotsMap=new Map(), probingNotes=[];
  evaluatedChains.forEach((item,ci)=>{
    const isAct=item.chain.id===obs.activeChain;
    const color=ci===0?'#0a6d65':ci===1?'#3b66b0':'#9a5c1c';
    item.ev.segments.forEach((seg,si)=>{
      if(!seg)return;
      if(seg.fromCoord){const k=seg.fromCoord.label+':'+(si===0&&!seg.isPeer?'o':'n');if(!dotsMap.has(k))dotsMap.set(k,{...seg.fromCoord,origin:si===0&&!seg.isPeer});}
      if(seg.toCoord){const k=seg.toCoord.label+':n';if(!dotsMap.has(k))dotsMap.set(k,{...seg.toCoord,origin:false});}
      if(seg.state==='probing'){
        probingNotes.push(`${evaluatedChains.length>1?`链 ${ci+1} · `:''}${seg.fromLabel} → ${seg.toLabel} · 测量中…`);
      }
      if(!seg.fromCoord||!seg.toCoord)return;
      const [x1,y1]=proj.toXY(seg.fromCoord.lon,seg.fromCoord.lat);
      const [x2,y2]=proj.toXY(seg.toCoord.lon,seg.toCoord.lat);
      const dist=Math.hypot(x2-x1,y2-y1);
      const measured=seg.rtt_ms!==null;
      const probing=seg.state==='probing';
      const isErr=seg.state==='error';
      const mTag=seg.method?` ${seg.method.toUpperCase()}`:'';
      const tipState=measured?`${seg.rtt_ms.toFixed(1)}ms${mTag}`:probing?'测量中…':isErr?(seg.reason||'不可达'):'未测';
      const tip=`链 ${ci+1} · ${seg.fromLabel} → ${seg.toLabel} · ${tipState} (${seg.family.toUpperCase()})`;
      let d,mx,my;
      if(dist<8*kScale){
        const rLoop=22*kScale;
        d=`M${x1} ${y1} C${x1-rLoop} ${y1-rLoop*1.4} ${x1+rLoop} ${y1-rLoop*1.4} ${x1} ${y1}`;
        mx=x1; my=y1-rLoop*1.2;
      }else{
        const offset=((ci-(evaluatedChains.length-1)/2)*16+(si%2===0?-8:8))*kScale;
        const nx=-(y2-y1)/dist, ny=(x2-x1)/dist;
        const cx=(x1+x2)/2+nx*offset, cy=(y1+y2)/2+ny*offset;
        d=`M${x1} ${y1} Q${cx} ${cy} ${x2} ${y2}`;
        mx=0.25*x1+0.5*cx+0.25*x2; my=0.25*y1+0.5*cy+0.25*y2;
      }
      const segCls=measured?'measured':probing?'probing':'unmeasured'+(isErr?' is-err':'');
      linesSvg.push(`<path class="net-seg ${segCls} is-c${ci%3} ${isAct?'on':''}" stroke="${isErr?'#b9655c':color}" vector-effect="non-scaling-stroke" d="${d}" data-net-tip="${esc(tip)}"/>`);
      const label=measured?`${seg.rtt_ms.toFixed(1)}ms`:probing?'测量中…':isErr?shortErrPill(seg.reason):'未测';
      const charW=label.match(/[\u4e00-\u9fff]/)?10.2:6.4;
      const ph=20*kScale, pw=Math.max(44,label.length*charW+16)*kScale, fs=10.5*kScale;
      const rectCls=probing?'net-pill-rect is-probing':isErr?'net-pill-rect is-err':`net-pill-rect is-c${ci%3}`;
      const txtCls=measured?'net-pill-txt is-ok':probing?'net-pill-txt is-probing':isErr?'net-pill-txt is-err':'net-pill-txt is-idle';
      const txtFill=measured?'#124e48':probing?'#0a6d65':isErr?'#a6453c':'#68827a';
      pillsSvg.push(`<g class="net-pill-g" transform="translate(${mx.toFixed(2)} ${my.toFixed(2)})" data-net-tip="${esc(tip)}"><rect class="${rectCls}" x="${(-pw/2).toFixed(2)}" y="${(-ph/2).toFixed(2)}" width="${pw.toFixed(2)}" height="${ph.toFixed(2)}" rx="${(ph/2).toFixed(2)}" fill="#fff" stroke="${isErr?'#d4837a':color}" stroke-width="1.25" vector-effect="non-scaling-stroke"/><text class="${txtCls}" y="${(fs*0.35).toFixed(2)}" text-anchor="middle" font-size="${fs.toFixed(2)}" font-weight="700" fill="${txtFill}">${esc(label)}</text></g>`);
    });
  });
  const dotsSvg=[...dotsMap.values()].map(p=>{
    const [x,y]=proj.toXY(p.lon,p.lat);
    const dr=4.2*kScale, tfs=11.5*kScale, dx=p.origin?-8*kScale:8*kScale, anchor=p.origin?'end':'start';
    return `<g transform="translate(${x.toFixed(2)} ${y.toFixed(2)})">${p.origin?`<circle class="net-dot-origin" r="${dr.toFixed(2)}" fill="#172723"/>`:`<circle class="net-dot-node" r="${dr.toFixed(2)}" fill="#fff" stroke="#22443c" stroke-width="1.8" vector-effect="non-scaling-stroke"/>`}<text class="net-dot-label" x="${dx.toFixed(2)}" y="${(tfs*0.35).toFixed(2)}" text-anchor="${anchor}" font-size="${tfs.toFixed(2)}" font-weight="600" fill="#1d3630" paint-order="stroke" stroke="#fff" stroke-width="${(3*kScale).toFixed(2)}">${esc(p.label)}</text></g>`;
  }).join('');
  const probeBanner=probingNotes.length?`<div class="net-probe-banner" role="status"><i class="probe-dot" aria-hidden="true"></i><span>${esc(probingNotes[0])}</span></div>`:'';
  return `<div class="net-map-stage" id="net-map-stage"><svg viewBox="${proj.vx.toFixed(1)} ${proj.vy.toFixed(1)} ${proj.vw.toFixed(1)} ${proj.vh.toFixed(1)}" role="img" aria-label="组网路线地图">${landSvg}${linesSvg.join('')}${dotsSvg}${pillsSvg.join('')}</svg><div class="net-map-ctl"><button type="button" data-net-map="mode">${obs.mapOverview?'聚焦路线':'世界全貌'}</button><button type="button" data-net-map="full" aria-label="全屏">⛶</button></div><div class="net-map-tip" id="net-map-tip" role="status"></div>${probeBanner}<div class="net-map-legend"><span><i class="nm-solid"></i>已测</span><span><i class="nm-dash"></i>测量中 / 未测</span><span><i class="nm-origin"></i>起点</span></div></div>`;
}

function renderNetworkView(ctx){
  const evaluated=obs.chains.map(chain=>({chain,ev:evalChain(chain,ctx)}));
  const cards=evaluated.map((item,idx)=>{
    const {chain,ev}=item, isAct=chain.id===obs.activeChain;
    const headVal=ev.total!==null
      ?`<strong>${ev.total.toFixed(1)}ms</strong>`
      :ev.hasProbing
        ?'<strong class="muted-ms is-probing">测量中…</strong>'
        :ev.nodes.length&&chain.origin&&chain.carrier
          ?'<strong class="muted-ms">尚缺分段</strong>'
          :'<strong class="muted-ms is-hint">选起点和终点后显示总延迟</strong>';
    const peakLine=ev.peakTotal!==null?`<div class="chain-peak">晚高峰 ${ev.peakTotal.toFixed(1)}ms</div>`:'';
    const availDest=ctx.nodes.filter(n=>!chain.hops.includes(n.id));
    const curDest=availDest.find(n=>String(n.id)===String(chain.dest))||ev.dest||null;
    const legHtml=(seg)=>{
      if(!seg)return '<div class="chain-leg"><i></i><span class="muted">等待起点</span></div>';
      const famTag=`<small class="muted">${seg.family.toUpperCase()}</small>`;
      if(seg.rtt_ms!==null){
        const mTag=seg.method?` <em class="chain-method">${esc(seg.method.toUpperCase())}</em>`:'';
        const lossTag=seg.isPeer&&typeof seg.loss_pct==='number'&&seg.loss_pct>0?` <em class="chain-loss">丢包 ${seg.loss_pct.toFixed(0)}%</em>`:'';
        const pkTag=seg.peak_ms!==null?` <em class="chain-peak">晚高峰 ${seg.peak_ms.toFixed(1)}ms</em>`:'';
        return `<div class="chain-leg"><i></i><span><b>${seg.rtt_ms.toFixed(1)}ms</b>${pkTag}${mTag}${lossTag} ${famTag}</span></div>`;
      }
      if(seg.state==='probing'){
        return `<div class="chain-leg is-probing"><i></i><span><span class="chain-probing"><b class="probe-dot" aria-hidden="true"></b>测量中…</span> ${famTag}</span></div>`;
      }
      if(seg.state==='error'){
        return `<div class="chain-leg"><i></i><span><span class="chain-err">${esc(seg.reason||'目标不可达')}</span> ${famTag}</span></div>`;
      }
      return `<div class="chain-leg"><i></i><span><span class="muted">未测分段</span> ${famTag}</span></div>`;
    };
    const hopRows=ev.hops.map((n,hi)=>{
      const fam=chain.hopFamily[n.id]||'ipv4';
      const seg=ev.segments[hi];
      return `${legHtml(seg)}<div class="chain-stop"><span class="stop-dot"></span><div class="stop-body"><div class="stop-title">${ctx.flag(n)}<b>${esc(n.location||'未标地区')}</b><small>${esc(n.name)}</small></div><div class="stop-actions"><button type="button" class="fam-chip" data-chain-fam="${chain.id}:${n.id}">${fam.toUpperCase()}</button><button type="button" class="mini-btn" data-chain-up="${chain.id}:${n.id}" ${hi===0?'disabled':''} aria-label="上移">↑</button><button type="button" class="mini-btn" data-chain-del="${chain.id}:${n.id}" aria-label="移除">×</button></div></div></div>`;
    }).join('');
    const destSeg=ev.dest?ev.segments[ev.hops.length]:null;
    const destBlock=ev.dest?`${legHtml(destSeg)}<div class="chain-stop is-dest"><span class="stop-dot"></span><div class="stop-body"><div class="stop-title">${ctx.flag(ev.dest)}<b>${esc(ev.dest.location||'未标地区')}</b><small>${esc(ev.dest.name)} · 终点</small></div><div class="stop-actions"><button type="button" class="fam-chip" data-chain-dest-fam="${chain.id}">${chain.destFamily.toUpperCase()}</button><button type="button" class="mini-btn" data-chain-clear-dest="${chain.id}" aria-label="移除终点">×</button></div></div></div>`:'';

    const openOrig=obs.netMenu===`origin:${chain.id}`;
    const openCar=obs.netMenu===`carrier:${chain.id}`;
    const openDest=obs.netMenu===`dest:${chain.id}`;
    const hasOpen=openOrig||openCar||openDest;

    const origPop=openOrig?`<div class="net-dd-pop net-dd-prov" role="dialog" aria-label="选择起点省份">${chain.origin?`<button type="button" class="net-dd-clear" data-net-pick-origin="${chain.id}:">清除省份选择</button>`:''}${REGION_GROUPS.map(([gName,provs])=>`<div class="ov-pg-title">${esc(gName)}</div><div class="ov-pg-grid">${provs.map(p=>`<button type="button" class="ov-pg-btn ${p===chain.origin?'on':''}" data-net-pick-origin="${chain.id}:${esc(p)}">${esc(p)}</button>`).join('')}</div>`).join('')}</div>`:'';
    const carPop=openCar?`<div class="net-dd-pop net-dd-list" role="listbox" aria-label="选择起点运营商">${CARRIER_LIST.map(c=>`<button type="button" class="net-dd-opt ${c===chain.carrier?'on':''}" data-net-pick-carrier="${chain.id}:${esc(c)}"><i class="sw ${CARRIER_META[c]?.sw||''}"></i><span>${esc(c)}</span></button>`).join('')}${chain.carrier?`<button type="button" class="net-dd-clear" data-net-pick-carrier="${chain.id}:">清除选择</button>`:''}</div>`:'';
    const destPop=openDest?`<div class="net-dd-pop net-dd-dest" role="listbox" aria-label="选择落地终点">${availDest.length?availDest.map(n=>`<button type="button" class="net-dd-node ${String(n.id)===String(chain.dest)?'on':''}" data-net-pick-dest="${chain.id}:${n.id}">${ctx.flag(n)}<span class="net-dd-node-name">${esc(n.name)}</span><small class="net-dd-node-loc">${esc(n.location||'未标地区')}</small></button>`).join(''):'<div class="net-dd-empty">暂无可选已发布机器</div>'}${chain.dest?`<button type="button" class="net-dd-clear" data-net-pick-dest="${chain.id}:">取消终点</button>`:''}</div>`:'';

    const origBtn=`<div class="net-dd-box"><button type="button" class="net-dd-btn ${chain.origin?'has-val':''} ${openOrig?'is-open':''}" data-net-menu-toggle="origin:${chain.id}" aria-expanded="${openOrig}" aria-label="起点省份"><span class="net-dd-txt">${chain.origin?`<span class="mon-pin-ico" aria-hidden="true">⌖</span> ${esc(chain.origin)}`:'选择起点省份'}</span><span class="net-dd-caret" aria-hidden="true">▾</span></button>${origPop}</div>`;
    const carBtn=`<div class="net-dd-box"><button type="button" class="net-dd-btn ${chain.carrier?'has-val':''} ${openCar?'is-open':''}" data-net-menu-toggle="carrier:${chain.id}" aria-expanded="${openCar}" aria-label="起点运营商"><span class="net-dd-txt">${chain.carrier?`<i class="sw ${CARRIER_META[chain.carrier]?.sw||''}"></i> ${esc(chain.carrier)}`:'运营商'}</span><span class="net-dd-caret" aria-hidden="true">▾</span></button>${carPop}</div>`;
    const destBtn=`<div class="net-dd-box net-dd-full"><button type="button" class="net-dd-btn net-dd-dest-btn ${curDest?'has-val':''} ${openDest?'is-open':''}" ${isAct?'id="net-dest"':''} data-net-menu-toggle="dest:${chain.id}" data-avail-count="${availDest.length}" aria-expanded="${openDest}" aria-label="选择落地终点"><span class="net-dd-txt">${curDest?`${ctx.flag(curDest)}<span>${esc(curDest.name)}</span><small class="muted">· ${esc(curDest.location||'未标地区')}</small>`:'＋ 选择终点（落地机）'}</span><span class="net-dd-caret" aria-hidden="true">▾</span></button>${destPop}</div>`;
    const reprobeBtn=ev.nodes.length>=2?`<button type="button" class="btn sm" data-reprobe-chain="${chain.id}" ${ev.hasProbing?'disabled':''} title="重新实时测量此链路的机器间延迟">${ev.hasProbing?'测量中…':'重测'}</button>`:'';

    return `<section class="card live-card chain-card ${isAct?'is-active':''} ${hasOpen?'has-menu':''}" data-select-chain="${chain.id}"><div class="chain-head"><div>${obs.chains.length>1?`<span class="chain-tag">链 ${idx+1}</span>`:''}${headVal}${peakLine}</div><div class="flex">${reprobeBtn}${obs.chains.length>1?`<button type="button" class="btn sm" data-remove-chain="${chain.id}">移除</button>`:''}${chain.origin||chain.carrier||chain.hops.length||chain.dest?`<button type="button" class="btn sm" data-clear-chain="${chain.id}">清空</button>`:''}</div></div><div class="chain-timeline"><div class="chain-stop is-origin"><span class="stop-dot origin"></span><div class="stop-origin-pick">${origBtn}${carBtn}</div></div>${hopRows}${destBlock}</div><div class="chain-foot"><button type="button" class="chain-add-btn" data-chain-pick="${chain.id}">⊕ 添加中转机器</button>${destBtn}</div></section>`;
  }).join('');
  return `<div class="nhead live-detail-head"><h1>中转组网计算器</h1><p class="muted">把几台机器串起来，算出整条线路的延迟。</p></div><div class="net-v2-grid"><div class="net-v2-left">${cards}${obs.chains.length<3?'<button type="button" class="chain-compare-add" id="net-add-chain">＋ 再算一条对比</button>':''}</div><div class="net-v2-right">${renderChainMap(evaluated,ctx)}</div></div><dialog class="live-dialog" id="relay-dialog"><div class="between"><h3>添加中转机器</h3><button class="btn sm" type="button" id="relay-close">关闭</button></div><input id="relay-search" class="field" placeholder="搜索机器或地区" aria-label="搜索中转机器"><div id="relay-items"></div><div class="between"><small class="muted" id="relay-count"></small><button type="button" class="btn pri" id="relay-apply">确认选择</button></div></dialog>`;
}

function pruneDeletedNodes(validIds){
  for(const k of [...obs.latencyCache.keys()])if(!validIds.has(Number(k.split(':')[0])))obs.latencyCache.delete(k);
  for(const k of [...obs.routeCache.keys()])if(!validIds.has(k))obs.routeCache.delete(k);
  for(const k of [...obs.speedCache.keys()])if(!validIds.has(Number(k.split(':')[0])))obs.speedCache.delete(k);
  for(const k of [...obs.ovViewByNode.keys()])if(!validIds.has(k))obs.ovViewByNode.delete(k);
  for(const k of [...obs.peerProbes.keys()]){
    const [pair]=k.split(':'), [s,d]=pair.split('->').map(Number);
    if(!validIds.has(s)||!validIds.has(d))obs.peerProbes.delete(k);
  }
  let changed=false;
  for(const c of obs.chains){
    const nextHops=c.hops.filter(id=>validIds.has(id));
    if(nextHops.length!==c.hops.length){c.hops=nextHops;changed=true;}
    if(c.dest&&!validIds.has(Number(c.dest))){c.dest='';changed=true;}
  }
  if(changed)saveChains();
}

function sparklineSvg(points,opts={}){
  const wide=!!opts.wide;
  const w=wide?540:180, h=wide?52:34;
  const color=opts.color||'var(--ds-data)';
  const ok=(points||[]).filter(p=>p.status==='ok'&&typeof p.rtt_ms==='number');
  if(ok.length<2){
    const yMid=(h*0.68).toFixed(1);
    return `<svg class="ov-spark${wide?' is-wide':''}" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-hidden="true"><path d="M2 ${yMid} H${w-2}" fill="none" stroke="#dce8e3" stroke-width="1.3" stroke-dasharray="3 3"/></svg>`;
  }
  const vals=ok.map(p=>p.rtt_ms);
  const lo=Math.min(...vals), hi=Math.max(...vals), span=Math.max(4,hi-lo);
  const t0=ok[0].at, t1=ok[ok.length-1].at, tSpan=Math.max(1,t1-t0);
  const padY=wide?6:4, innerH=h-padY*2;
  const pts=ok.map((p,i)=>{
    const x=tSpan>1?2+(p.at-t0)/tSpan*(w-4):2+i/(ok.length-1)*(w-4);
    const y=h-padY-(p.rtt_ms-lo)/span*innerH;
    return [x.toFixed(1),y.toFixed(1)];
  });
  const coords=pts.map(q=>`${q[0]},${q[1]}`).join(' ');
  const gid=opts.gid?`ovsp-${opts.gid}`:'';
  const fillLayer=wide&&gid
    ?`<defs><linearGradient id="${gid}" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="${color}" stop-opacity="0.18"/><stop offset="100%" stop-color="${color}" stop-opacity="0.01"/></linearGradient></defs><polygon fill="url(#${gid})" points="${pts[0][0]},${h-2} ${coords} ${pts[pts.length-1][0]},${h-2}"/>`
    :'';
  return `<svg class="ov-spark${wide?' is-wide':''}" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-hidden="true">${fillLayer}<polyline fill="none" stroke="${color}" stroke-width="${wide?'1.85':'1.65'}" stroke-linejoin="round" stroke-linecap="round" points="${coords}"/></svg>`;
}

function resolveOverviewView(node){
  const customList=Array.isArray(node?.network_summary?.custom)?node.network_summary.custom:[];
  const cnEnabled=isNodeCnEnabled(node);
  if(!customList.length&&!cnEnabled){
    return {mode:'none',hasCustom:false,cnEnabled:false,customList:[],picked:[],activeTargetId:null,isAll:false};
  }
  if(!customList.length){
    return {mode:'cn',hasCustom:false,cnEnabled:true,customList:[],picked:[],activeTargetId:null,isAll:false};
  }
  const byId=new Map(customList.map(c=>[c.target_id,c]));
  const ov=obs.ovViewByNode.get(node.id);
  const cfg=node?.overview_latency&&typeof node.overview_latency==='object'?node.overview_latency:{mode:'cn',target_ids:[]};
  const cfgMode=cfg.mode==='custom'?'custom':'cn';
  const cfgIds=Array.isArray(cfg.target_ids)?cfg.target_ids.filter(id=>byId.has(id)):[];

  if(!cnEnabled){
    if(ov?.targetId&&ov.targetId!=='all'&&byId.has(ov.targetId)){
      return {mode:'custom',hasCustom:true,cnEnabled:false,customList,picked:[byId.get(ov.targetId)],activeTargetId:ov.targetId,isAll:false};
    }
    if(ov?.targetId==='all'){
      return {mode:'custom',hasCustom:true,cnEnabled:false,customList,picked:customList.slice(0,6),activeTargetId:null,isAll:true};
    }
    const cfgSet=new Set(cfgIds);
    const defPicked=(cfgSet.size?customList.filter(c=>cfgSet.has(c.target_id)):customList).slice(0,6);
    return {mode:'custom',hasCustom:true,cnEnabled:false,customList,picked:defPicked,activeTargetId:defPicked.length===1?defPicked[0].target_id:null,isAll:!cfgIds.length};
  }

  if(ov){
    if(ov.mode==='cn'){
      return {mode:'cn',hasCustom:true,cnEnabled:true,customList,picked:[],activeTargetId:null,isAll:false};
    }
    if(ov.targetId&&byId.has(ov.targetId)){
      return {mode:'custom',hasCustom:true,cnEnabled:true,customList,picked:[byId.get(ov.targetId)],activeTargetId:ov.targetId,isAll:false};
    }
    if(ov.targetId==='all'){
      return {mode:'custom',hasCustom:true,cnEnabled:true,customList,picked:customList.slice(0,6),activeTargetId:null,isAll:true};
    }
  }
  if(ov||cfgMode==='custom'){
    const cfgSet=new Set(cfgIds);
    const defPicked=(cfgSet.size?customList.filter(c=>cfgSet.has(c.target_id)):customList).slice(0,6);
    return {mode:'custom',hasCustom:true,cnEnabled:true,customList,picked:defPicked,activeTargetId:defPicked.length===1?defPicked[0].target_id:null,isAll:!cfgIds.length};
  }
  return {mode:'cn',hasCustom:true,cnEnabled:true,customList,picked:[],activeTargetId:null,isAll:false};
}

function renderOverviewCustomMenu(node,view){
  const allOn=view.isAll&&view.picked.length===Math.min(6,view.customList.length)&&!view.activeTargetId;
  const rows=view.customList.map((c,idx)=>{
    const pal=CUSTOM_PALETTE[idx%CUSTOM_PALETTE.length];
    const on=view.activeTargetId===c.target_id;
    const ms=typeof c.last_ms==='number'?c.last_ms:c.median_ms;
    const msTxt=typeof ms==='number'&&Number.isFinite(ms)?`${Math.round(ms)} ms`:(typeof c.fail_rate==='number'?'不可达':'待测');
    const fam=(c.family||'ipv4').toUpperCase();
    return `<button type="button" class="ov-custom-opt${on?' on':''}" data-ov-pick-custom="${node.id}:${c.target_id}"><span class="ov-custom-opt-l"><i class="mon-sw ${pal.sw}" aria-hidden="true"></i><b>${esc(c.name)}</b>${fam==='IPV6'?'<em class="ov-lat-proto is-v6">IPv6</em>':''}</span><span class="ov-custom-opt-r">${esc(msTxt)}</span></button>`;
  }).join('');
  const allRow=view.customList.length>1
    ?`<button type="button" class="ov-custom-opt is-all${allOn?' on':''}" data-ov-pick-custom="${node.id}:all"><span class="ov-custom-opt-l"><b>全部自定义</b><small class="muted">最多展示 6 项</small></span><span class="ov-custom-opt-r">${view.customList.length} 项</span></button>`
    :'';
  return `<div class="ov-custom-pop" role="dialog" aria-label="选择自定义延迟目标">${allRow}${rows}</div>`;
}

function renderOverviewProvGrid(activeSite,availRegions){
  const avail=new Set(availRegions);
  const resetTop=obs.tempOvProv
    ?`<div class="spd-pop-top"><button type="button" class="ov-pg-btn spd-all-btn" data-ov-pick-prov="">${obs.cnDisplayPairs.length?'恢复默认省份':'清除选择'}</button></div>`
    :'';
  const groups=REGION_GROUPS.map(([gName,provs])=>{
    const items=provs.filter(p=>!avail.size||avail.has(p));
    if(!items.length)return '';
    return `<div class="ov-pg-title">${esc(gName)}</div><div class="ov-pg-grid">${items.map(p=>`<button type="button" class="ov-pg-btn ${p===activeSite?'on':''}" data-ov-pick-prov="${esc(p)}">${esc(p)}</button>`).join('')}</div>`;
  }).join('');
  return `<div class="ov-prov-pop" role="dialog" aria-label="选择延迟观测省份">${resetTop}${groups}</div>`;
}

function renderOverviewLatencyCard(node,site,family,win){
  const view=resolveOverviewView(node);
  if(view.mode==='none')return '';
  const modeSeg=(view.hasCustom&&view.cnEnabled)
    ?`<div class="seg tight ov-lat-seg" role="tablist" aria-label="概览延迟视角"><button type="button" role="tab" aria-selected="${view.mode==='custom'}" data-ov-lat-mode="${node.id}:custom" class="${view.mode==='custom'?'on':''}">自定义</button><button type="button" role="tab" aria-selected="${view.mode==='cn'}" data-ov-lat-mode="${node.id}:cn" class="${view.mode==='cn'?'on':''}">国内三网</button></div>`
    :'';

  if(view.mode==='custom'){
    const entry=obs.latencyCache.get(latKey(node.id,'24h','ipv4','custom'));
    const detailList=Array.isArray(entry?.data?.custom_targets)?entry.data.custom_targets:[];
    const detailById=new Map(detailList.map(t=>[t.target_id,t]));
    const idxById=new Map(view.customList.map((c,i)=>[c.target_id,i]));
    const wide=view.picked.length===1;
    const gridCls=wide?' is-c1':view.picked.length===2?' is-c2':' is-multi';
    const cols=view.picked.map(c=>{
      const ci=idxById.get(c.target_id)??0;
      const pal=CUSTOM_PALETTE[ci%CUSTOM_PALETTE.length];
      const det=detailById.get(c.target_id);
      const st=det?.stats||{};
      const ms=c.last_ms??st.last_ms??st.median_ms??c.median_ms??null;
      const fr=st.fail_rate??c.fail_rate??null;
      const avgMs=st.avg_ms??st.median_ms??c.median_ms??null;
      const jitMs=st.jitter_ms??null;
      const lossHigh=typeof fr==='number'&&fr>=1;
      const fam=(det?.family||c.family||'ipv4').toUpperCase();
      const extraMeta=wide&&(typeof avgMs==='number'||typeof jitMs==='number')
        ?`<span class="ov-lat-extra">${typeof avgMs==='number'?`24h 均 ${Math.round(avgMs)} ms`:''}${typeof avgMs==='number'&&typeof jitMs==='number'?' · ':''}${typeof jitMs==='number'?`抖动 ${jitMs.toFixed(1)} ms`:''}</span>`
        :'';
      const hasSamples=typeof fr==='number';
      const msHtml=ms!==null&&Number.isFinite(ms)
        ?`<div class="ov-lat-val ${lossHigh?'is-loss':''}"><b>${Math.round(ms)}</b><span>ms</span>${extraMeta}</div>`
        :(hasSamples
          ?`<div class="ov-lat-val is-loss is-fail"><b>×</b><span>不可达</span></div>`
          :`<div class="ov-lat-val is-na"><b>—</b></div>`);
      const lossHtml=typeof fr==='number'
        ?`<div class="ov-lat-loss ${lossHigh?'is-loss':''}">丢包 ${fr.toFixed(1)}%${wide?' · 最近 24 小时':''}</div>`
        :`<div class="ov-lat-loss">${entry?.loading?'正在读取…':'还没有数据'}</div>`;
      return `<div class="ov-lat-col is-custom"><div class="ov-lat-car"><i class="mon-sw ${pal.sw}" aria-hidden="true"></i><span class="ov-lat-cname">${esc(c.name)}</span>${fam==='IPV6'?'<span class="ov-lat-proto is-v6">IPv6</span>':''}</div>${msHtml}${sparklineSvg(det?.points||[],{color:pal.color,wide,gid:`${node.id}-${c.target_id}`})}${lossHtml}</div>`;
    }).join('');
    const ddLabel=view.picked.length===1?view.picked[0].name:(view.isAll?`全部自定义 (${view.picked.length})`:`已选 ${view.picked.length} 项`);
    const dd=`<div class="mon-dd-box"><button type="button" class="ov-prov-btn ${obs.ovCustomMenuOpen?'is-open':''}" data-ov-custom-toggle aria-expanded="${obs.ovCustomMenuOpen}"><span class="mon-pin-ico" aria-hidden="true">★</span><span>${esc(ddLabel)}</span><span class="mon-caret" aria-hidden="true">▾</span></button>${obs.ovCustomMenuOpen?renderOverviewCustomMenu(node,view):''}</div>`;
    return `<section class="card live-card ov-lat-card" id="ov-lat-card" data-ov-node="${node.id}" data-ov-mode="custom"><div class="ov-lat-head"><h3>延迟</h3><div class="ov-lat-right">${modeSeg}${dd}<button type="button" class="ov-more-btn" data-ov-jump-detail="custom" aria-label="查看完整自定义延迟监测">›</button></div></div><div class="ov-lat-grid${gridCls}">${cols}</div></section>`;
  }

  const fam=(family||'IPv4').toLowerCase();
  const isV6=fam==='ipv6';
  const famSeg=`<div class="seg tight ov-fam-seg" role="group" aria-label="国内三网协议族"><button type="button" data-setting="family" data-value="IPv4" aria-pressed="${!isV6}" class="${!isV6?'on':''}">v4</button><button type="button" data-setting="family" data-value="IPv6" aria-pressed="${isV6}" class="${isV6?'on':''}">v6</button></div>`;
  const winKey=win==='晚高峰'?'peak':'all';
  const entry=obs.latencyCache.get(latKey(node.id,'24h',fam,'cn'));
  const cnList=Array.isArray(entry?.data?.cn_targets)?entry.data.cn_targets:[];
  const availRegions=[...new Set([...cnList.map(t=>t.region).filter(Boolean),...Object.keys(node.network_summary?.cn||{})])];
  const summaryCn=node.network_summary?.cn||{};
  const tempP=obs.tempOvProv;
  const rawPairs=tempP
    ?['电信','联通','移动'].map(c=>({name:tempP+c,region:tempP,carrier:c}))
    :obs.cnDisplayPairs;
  const activePairs=rawPairs.slice(0,6);
  const checkedProvs=[...new Set(obs.cnDisplayPairs.map(x=>x.region))];
  const activeHighlightProv=tempP||(checkedProvs.length===1?checkedProvs[0]:'');
  const ddLabel=tempP
    ?tempP
    :(!obs.cnDisplayPairs.length
      ?'选择省份'
      :(checkedProvs.length===1&&obs.cnDisplayPairs.length===3
        ?checkedProvs[0]
        :`已选三网 (${activePairs.length}${obs.cnDisplayPairs.length>6?'/'+obs.cnDisplayPairs.length:''})`));
  const dd=`<div class="mon-dd-box"><button type="button" class="ov-prov-btn ${obs.ovProvMenuOpen?'is-open':''}" data-ov-prov-toggle aria-expanded="${obs.ovProvMenuOpen}"><span class="mon-pin-ico" aria-hidden="true">⌖</span><span>${esc(ddLabel)}</span><span class="mon-caret" aria-hidden="true">▾</span></button>${obs.ovProvMenuOpen?renderOverviewProvGrid(activeHighlightProv,availRegions):''}</div>`;

  if(!activePairs.length){
    return `<section class="card live-card ov-lat-card is-collapsed-empty" id="ov-lat-card" data-ov-node="${node.id}" data-ov-mode="cn"><div class="ov-lat-head"><h3>延迟</h3><div class="ov-lat-right">${modeSeg}${dd}<button type="button" class="ov-more-btn" data-ov-jump-detail="cn" aria-label="查看完整延迟监测">›</button></div></div></section>`;
  }

  const nodeNoV6=isV6&&(node?.ipv6_egress===false||node?.ipv6_configured===false)&&!cnList.some(t=>typeof t.stats?.median_ms==='number');
  if(nodeNoV6){
    return `<section class="card live-card ov-lat-card" id="ov-lat-card" data-ov-node="${node.id}" data-ov-mode="cn"><div class="ov-lat-head"><h3>延迟</h3><div class="ov-lat-right">${modeSeg}${famSeg}${dd}<button type="button" class="ov-more-btn" data-ov-jump-detail="cn" aria-label="查看完整延迟监测">›</button></div></div><div class="ov-nov6-banner"><span>这台机器没有公网 IPv6</span><button type="button" class="nov6-switch-btn" data-switch-global-v4>切换到 IPv4</button></div></section>`;
  }
  const wide=activePairs.length===1;
  const gridCls=wide?' is-c1':activePairs.length===2?' is-c2':activePairs.length>3?' is-multi':'';
  const multiProv=new Set(activePairs.map(x=>x.region)).size>1||(!tempP&&obs.cnDisplayPairs.length!==3);
  const cols=activePairs.map(pair=>{
    const pReg=pair.region, c=pair.carrier;
    const colTitle=multiProv?`${pReg}${c}`:c;
    const target=cnList.find(t=>t.region===pReg&&t.carrier===c);
    const slot=summaryCn?.[pReg]?.[c]?.[fam];
    const sumData=slot?.[winKey];
    const ms=sumData?.last_ms??sumData?.median_ms??target?.stats?.median_ms??null;
    const fr=sumData?.fail_rate??target?.stats?.fail_rate??null;
    const lossHigh=typeof fr==='number'&&fr>=1;
    const hasSamples=typeof fr==='number';
    const msHtml=ms!==null&&Number.isFinite(ms)
      ?`<div class="ov-lat-val ${lossHigh?'is-loss':''}"><b>${Math.round(ms)}</b><span>ms</span></div>`
      :(hasSamples
        ?`<div class="ov-lat-val is-loss is-fail"><b>×</b><span>不可达</span></div>`
        :`<div class="ov-lat-val is-na"><b>—</b></div>`);
    const lossHtml=typeof fr==='number'
      ?`<div class="ov-lat-loss ${lossHigh?'is-loss':''}">丢包 ${fr.toFixed(1)}%</div>`
      :`<div class="ov-lat-loss">还没有数据</div>`;
    return `<div class="ov-lat-col"><div class="ov-lat-car">${esc(colTitle)}${slot?.route_label?` <button type="button" class="ov-route-chip is-link" data-jump-route="${node.id}|${esc(pReg)}|${esc(c)}|${fam}" title="查看 ${esc(pReg+c)} 回程路由详情">${esc(slot.route_label)}</button>`:''}</div>${msHtml}${sparklineSvg(target?.points||[],{wide})}${lossHtml}</div>`;
  }).join('');
  return `<section class="card live-card ov-lat-card" id="ov-lat-card" data-ov-node="${node.id}" data-ov-mode="cn"><div class="ov-lat-head"><h3>延迟</h3><div class="ov-lat-right">${modeSeg}${famSeg}${dd}<button type="button" class="ov-more-btn" data-ov-jump-detail="cn" aria-label="查看完整延迟监测">›</button></div></div><div class="ov-lat-grid${gridCls}">${cols}</div></section>`;
}

/* Chart options popover: open state lives here because live.js only knows its own menus. This
   listener is added before live.js's, so a click on an option inside keeps the popover open. */
document.addEventListener('click',e=>{
  const t=e.target.closest?.('button');
  if(t?.hasAttribute('data-obs-chart-opts')){obs.chartOptsOpen=!obs.chartOptsOpen;window.fillObsPane?.();return;}
  if(obs.chartOptsOpen&&!e.target.closest?.('.mon-opts-box')){obs.chartOptsOpen=false;window.fillObsPane?.();}
  if(t?.hasAttribute('data-obs-retry')){window.fillObsPane?.(true);return;}
  const undoAttr=t&&Object.keys(CHAIN_UNDO).find(a=>t.hasAttribute(a));
  if(undoAttr&&typeof window.liveUndo==='function'){
    // live.js applies the change in this same click; offer the copy taken before it back.
    const before=JSON.stringify(obs.chains), active=obs.activeChain;
    setTimeout(()=>{
      if(JSON.stringify(obs.chains)===before)return;
      window.liveUndo(CHAIN_UNDO[undoAttr],()=>{
        obs.chains=JSON.parse(before);
        obs.activeChain=active;
        saveChains();
        window.render?.();
      });
    },0);
  }
});
document.addEventListener('keydown',e=>{
  if(e.key==='Escape'&&obs.chartOptsOpen){obs.chartOptsOpen=false;window.fillObsPane?.();}
});
const CHAIN_UNDO={
  'data-clear-chain':'已清空这条线路',
  'data-remove-chain':'已移除这条线路',
  'data-chain-del':'已移除中转机器',
  'data-chain-clear-dest':'已移除终点',
};

window.LiveObs={
  latKey,unpackPoints,cutPeakValues,niceAxisTop,lossAxisTop,lossOf,quantile,
  obs,fetchLatency,fetchRoutes,fetchSpeedtests,fetchMatrix,saveChains,
  ensureProvinceMap,syncPeerProbes,stopPeerPoll,ingestRealtimePeerProbes,
  resolveLatencyMode,resolveOverviewView,
  setOverviewMode(nodeId,mode){
    const id=Number(nodeId);
    if(!Number.isSafeInteger(id)||id<1)return;
    const prev=obs.ovViewByNode.get(id);
    if(mode==='cn'){
      obs.ovViewByNode.set(id,{mode:'cn',targetId:null});
    }else{
      obs.ovViewByNode.set(id,{mode:'custom',targetId:prev?.mode==='custom'?prev.targetId:null});
    }
    obs.ovProvMenuOpen=false;
    obs.ovCustomMenuOpen=false;
  },
  pickOverviewCustom(nodeId,targetSpec){
    const id=Number(nodeId);
    if(!Number.isSafeInteger(id)||id<1)return;
    const tid=targetSpec==='all'?'all':Number(targetSpec);
    obs.ovViewByNode.set(id,{mode:'custom',targetId:tid==='all'?'all':(Number.isSafeInteger(tid)&&tid>0?tid:null)});
    obs.ovCustomMenuOpen=false;
  },
  renderOverviewLatencyCard,
  renderCnLatencyBox,renderSpeedBox,renderIntlBox,renderRoutesBox,renderNetworkView,pruneDeletedNodes,
  setCnDisplay(pairs){
    obs.cnDisplayPairs=Array.isArray(pairs)?pairs:[];
    const validKeys=new Set(obs.cnDisplayPairs.map(p=>`${p.region}|${p.carrier}`));
    for(const k of [...obs.cnHidden]){
      if(!validKeys.has(k))obs.cnHidden.delete(k);
    }
  },
  setTempOverviewProv(prov){
    obs.tempOvProv=typeof prov==='string'?prov:'';
    obs.ovProvMenuOpen=false;
  },
  setTempLatencyProv(prov){
    obs.tempLatProv=typeof prov==='string'?prov:'';
    obs.latRegion=obs.tempLatProv;
    obs.provMenuOpen=false;
  },
  toggleCnCheckedSeries(seriesKey){
    if(!seriesKey)return;
    if(obs.cnHidden.has(seriesKey))obs.cnHidden.delete(seriesKey);
    else obs.cnHidden.add(seriesKey);
  },
  toggleCustomSeries(targetId){
    const id=Number(targetId);
    if(!Number.isSafeInteger(id)||id<1)return;
    if(obs.customHidden.has(id))obs.customHidden.delete(id);
    else obs.customHidden.add(id);
  },
  setCustomAllVisible(nodeId,show){
    const entry=obs.latencyCache.get(latKey(nodeId,obs.latRange,'ipv4','custom'));
    const list=Array.isArray(entry?.data?.custom_targets)?entry.data.custom_targets:[];
    if(show){
      for(const t of list)obs.customHidden.delete(t.target_id);
    }else{
      for(const t of list)obs.customHidden.add(t.target_id);
    }
  },
  openCustomLatency(){
    obs.latSource='custom';
    obs.zoom={start:0,end:1};
  },
  handleChartHover,clearChartHover,highlightSeries,
  handleSpeedBarHover,clearSpeedBarHover,
  syncSliderDom,startSliderDrag,moveSliderDrag,endSliderDrag,handleChartWheel,resetZoom,redrawZoomedChart,
  cycleYMode(){
    const idx=Y_MODES.findIndex(m=>m.value===obs.yMode);
    obs.yMode=Y_MODES[(idx+1)%Y_MODES.length].value;
  },
  togglePin(region,carrier){
    if(!region||!carrier)return;
    const idx=obs.pinned.findIndex(p=>p.region===region&&p.carrier===carrier);
    if(idx!==-1){obs.pinned.splice(idx,1);return;}
    if(obs.pinned.length>=MAX_PINNED)return;
    if(region===obs.latRegion&&obs.latCarriers.has(carrier))return;
    obs.pinned.push({region,carrier});
    if(obs.pinned.length>=MAX_PINNED)obs.pinMenuOpen=false;
  },
  addPinAll(region){
    if(!region)return;
    for(const c of ['电信','联通','移动']){
      if(obs.pinned.length>=MAX_PINNED)break;
      if(region===obs.latRegion&&obs.latCarriers.has(c))continue;
      if(!obs.pinned.some(p=>p.region===region&&p.carrier===c))obs.pinned.push({region,carrier:c});
    }
    obs.pinMenuOpen=false;
  },
  removePin(index){
    if(index>=0&&index<obs.pinned.length)obs.pinned.splice(index,1);
  },
  syncFromSite(site,family,win){
    if(site)obs.latRegion=site;
    if(family)obs.latFamily=family.toLowerCase();
    if(win)obs.mapWindow=win==='晚高峰'?'peak':'all';
  },
  openRouteFor(region,carrier,family){
    obs.routeDir='return';
    obs.routeProto='tcp';
    obs.routeRegion=region||'';
    obs.routeCarrier=carrier||'';
    obs.routeProvMenuOpen=false;
    obs.routeProtoMenuOpen=false;
    if(family)obs.routeFamily=family.toLowerCase();
  }
};
})();
