'use strict';
/* Published inventory only. No measurements are inferred from the directory. */
const live$=id=>document.getElementById(id);
// The admin top bar links here with its own address after the route (#probe&hop-admin=…).
// Keep it for 管理 only when it is this site or one of its subdomains, then drop it from the address.
(()=>{
 const m=location.hash.match(/&hop-admin=([^&]*)/);
 if(m){
  history.replaceState(null,'',location.pathname+location.search+location.hash.replace(m[0],''));
  let u=null;try{u=new URL(decodeURIComponent(m[1]));}catch{}
  const host=location.hostname,parts=host.split('.');
  const base=/^[\d.]+$|^\[/.test(host)||parts.length<=2?host:parts.slice(1).join('.');
  if(u&&/^https?:$/.test(u.protocol)&&(u.hostname===host||u.hostname.endsWith('.'+base))){try{localStorage.setItem('hop.admin',u.origin);}catch{}}
 }
 let admin='';try{admin=localStorage.getItem('hop.admin')||'';}catch{}
 const link=document.querySelector('[data-live-admin]');
 if(link&&/^https?:\/\/[^/]+$/.test(admin)){link.href=admin+'/admin';link.hidden=false;}
})();
// A static keyframe effect keeps measured geometry off inline style attributes.
const liveGeometry=new WeakMap();
function positionLiveElement(el,geometry){
 const effect=liveGeometry.get(el);
 if(effect)effect.setKeyframes([geometry,geometry]);
 else liveGeometry.set(el,el.animate([geometry,geometry],{duration:0,fill:'both'}).effect);
}
const liveEsc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const liveText=v=>typeof v==='string'&&v.trim()?v.trim():'—';
const LIVE_CITIES=[
 ['香港','hk',114.17,22.32,['香港','hong kong','hkg','hk']],['台北','tw',121.57,25.03,['台北','taipei','tpe']],['东京','jp',139.69,35.68,['东京','東京','tokyo','nrt','tyo']],['大阪','jp',135.50,34.69,['大阪','osaka','kix']],['首尔','kr',126.98,37.56,['首尔','首爾','seoul','icn']],['新加坡','sg',103.85,1.29,['新加坡','singapore','sin','sg']],['吉隆坡','my',101.69,3.14,['吉隆坡','kuala lumpur','kul']],['曼谷','th',100.50,13.76,['曼谷','bangkok','bkk']],['雅加达','id',106.85,-6.21,['雅加达','jakarta','cgk']],['孟买','in',72.88,19.08,['孟买','mumbai','bom']],['迪拜','ae',55.27,25.20,['迪拜','dubai','dxb']],
 ['洛杉矶','us',-118.24,34.05,['洛杉矶','洛杉磯','los angeles','lax','el segundo','inglewood']],['圣何塞','us',-121.89,37.34,['圣何塞','聖荷西','san jose','sjc','fremont','santa clara']],['旧金山','us',-122.42,37.77,['旧金山','三藩市','san francisco','sfo']],['西雅图','us',-122.33,47.61,['西雅图','西雅圖','seattle','sea']],['波特兰','us',-122.68,45.52,['波特兰','portland','pdx','oregon']],['达拉斯','us',-96.80,32.78,['达拉斯','dallas','dfw']],['芝加哥','us',-87.63,41.88,['芝加哥','chicago','ord']],['纽约','us',-74.01,40.71,['纽约','紐約','new york','nyc','secaucus','newark','piscataway','buffalo']],['阿什本','us',-77.49,39.04,['阿什本','ashburn','iad','virginia']],['迈阿密','us',-80.19,25.76,['迈阿密','miami','mia']],['亚特兰大','us',-84.39,33.75,['亚特兰大','atlanta','atl']],['凤凰城','us',-112.07,33.45,['凤凰城','phoenix','phx']],['多伦多','ca',-79.38,43.65,['多伦多','toronto','yyz']],['蒙特利尔','ca',-73.57,45.50,['蒙特利尔','montreal','yul']],['温哥华','ca',-123.12,49.28,['温哥华','vancouver','yvr']],
 ['法兰克福','de',8.68,50.11,['法兰克福','法蘭克福','frankfurt','fra']],['柏林','de',13.40,52.52,['柏林','berlin','ber']],['纽伦堡','de',11.08,49.45,['纽伦堡','nuremberg','nürnberg','falkenstein']],['伦敦','gb',-.13,51.51,['伦敦','倫敦','london','lhr']],['巴黎','fr',2.35,48.86,['巴黎','paris','cdg']],['阿姆斯特丹','nl',4.90,52.37,['阿姆斯特丹','amsterdam','ams']],['都柏林','ie',-6.26,53.35,['都柏林','dublin','dub']],['苏黎世','ch',8.54,47.37,['苏黎世','zurich','zrh']],['米兰','it',9.19,45.46,['米兰','milan','milano','mxp']],['马德里','es',-3.70,40.42,['马德里','madrid','mad']],['斯德哥尔摩','se',18.07,59.33,['斯德哥尔摩','stockholm','arn']],['华沙','pl',21.01,52.23,['华沙','warsaw','waw']],['维也纳','at',16.37,48.21,['维也纳','vienna','vie']],['赫尔辛基','fi',24.94,60.17,['赫尔辛基','helsinki','hel']],
 ['悉尼','au',151.21,-33.87,['悉尼','sydney','syd']],['墨尔本','au',144.96,-37.81,['墨尔本','melbourne','mel']],['奥克兰','nz',174.76,-36.85,['奥克兰','auckland','akl']],['圣保罗','br',-46.63,-23.55,['圣保罗','sao paulo','são paulo','gru']],['开普敦','za',18.42,-33.92,['开普敦','cape town','cpt']],
 ['北京','cn',116.41,39.90,['北京','beijing','pek']],['上海','cn',121.47,31.23,['上海','shanghai','pvg']],['广州','cn',113.26,23.13,['广州','廣州','guangzhou','can']],['深圳','cn',114.06,22.54,['深圳','shenzhen','szx']]
];
const LIVE_COUNTRIES={us:['us','usa','美国','美國','united states'],jp:['jp','日本','japan'],de:['de','德国','德國','germany'],gb:['gb','uk','英国','英國','united kingdom'],cn:['cn','中国','中國','china'],kr:['kr','韩国','韓國','south korea'],tw:['tw','台湾','臺灣','taiwan'],mo:['mo','澳门','澳門','macau','macao'],fr:['fr','法国','法國','france'],nl:['nl','荷兰','荷蘭','netherlands'],au:['au','澳大利亚','澳洲','australia'],my:['my','马来西亚','馬來西亞','malaysia'],sg:['sg','新加坡','singapore'],hk:['hk','香港','hong kong'],ca:['ca','加拿大','canada'],mx:['mx','墨西哥','mexico'],ie:['ie','爱尔兰','ireland'],ch:['ch','瑞士','switzerland'],it:['it','意大利','italy'],es:['es','西班牙','spain'],pt:['pt','葡萄牙','portugal'],se:['se','瑞典','sweden'],no:['no','挪威','norway'],dk:['dk','丹麦','丹麥','denmark'],is:['is','冰岛','冰島','iceland'],be:['be','比利时','比利時','belgium'],lu:['lu','卢森堡','盧森堡','luxembourg'],cz:['cz','捷克','czech','czechia'],ro:['ro','罗马尼亚','羅馬尼亞','romania'],bg:['bg','保加利亚','保加利亞','bulgaria'],hu:['hu','匈牙利','hungary'],ee:['ee','爱沙尼亚','愛沙尼亞','estonia'],lt:['lt','立陶宛','lithuania'],ru:['ru','俄罗斯','俄羅斯','russia'],ua:['ua','乌克兰','烏克蘭','ukraine'],tr:['tr','土耳其','turkey','turkiye'],gr:['gr','希腊','希臘','greece'],nz:['nz','新西兰','new zealand'],il:['il','以色列','israel'],ae:['ae','阿联酋','united arab emirates'],za:['za','南非','south africa'],br:['br','巴西','brazil'],ar:['ar','阿根廷','argentina'],cl:['cl','智利','chile'],in:['in','印度','india'],vn:['vn','越南','vietnam'],th:['th','泰国','thailand'],ph:['ph','菲律宾','菲律賓','philippines'],id:['id','印度尼西亚','印尼','indonesia'],pl:['pl','波兰','poland'],fi:['fi','芬兰','finland'],at:['at','奥地利','austria']};
function cityMatch(location){const s=String(location??'').trim().toLowerCase();if(!s)return null;const matches=LIVE_CITIES.filter(c=>c[4].some(a=>s===a||new RegExp('(?:^|[\\s/,，()·-])'+a.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')+'(?:$|[\\s/,，()·-])','u').test(s)||(/^[\u3400-\u9fff]+$/.test(a)&&s.includes(a))));return matches.length===1?matches[0]:null;}
// Approximate country/region reference points are never treated as datacentres.
const REGION_PINS={us:['美国',-98.5,39.8],jp:['日本',138,37],de:['德国',10.4,51.2],gb:['英国',-2.6,54.2],cn:['中国',104,35],kr:['韩国',127.8,36.4],tw:['台湾',120.9,23.7],mo:['澳门',113.54,22.20],fr:['法国',2.4,46.6],nl:['荷兰',5.5,52.2],au:['澳大利亚',134,-25.7],my:['马来西亚',102.1,4.3],sg:['新加坡',103.85,1.29],hk:['香港',114.17,22.32],ca:['加拿大',-106.3,56.1],mx:['墨西哥',-102.5,23.6],ie:['爱尔兰',-8.2,53.4],ch:['瑞士',8.2,46.8],it:['意大利',12.6,41.9],es:['西班牙',-3.7,40.4],pt:['葡萄牙',-8.2,39.4],se:['瑞典',18.6,60.1],no:['挪威',8.5,60.5],dk:['丹麦',9.5,56.3],is:['冰岛',-19.0,64.9],be:['比利时',4.5,50.5],lu:['卢森堡',6.1,49.8],cz:['捷克',15.5,49.8],ro:['罗马尼亚',25.0,45.9],bg:['保加利亚',25.5,42.7],hu:['匈牙利',19.5,47.2],ee:['爱沙尼亚',25.0,58.6],lt:['立陶宛',23.9,55.2],ru:['俄罗斯',37.6,55.8],ua:['乌克兰',31.2,48.4],tr:['土耳其',35.2,39.0],gr:['希腊',21.8,39.1],nz:['新西兰',174.9,-40.9],il:['以色列',34.8,31.0],ae:['阿联酋',53.8,23.4],za:['南非',22.9,-30.6],br:['巴西',-51.9,-14.2],ar:['阿根廷',-63.6,-38.4],cl:['智利',-71.5,-35.7],in:['印度',78.9,20.6],vn:['越南',108.3,14.1],th:['泰国',100.9,15.9],ph:['菲律宾',121.8,12.9],id:['印尼',113.9,-0.8],pl:['波兰',19.1,51.9],fi:['芬兰',25.7,61.9],at:['奥地利',14.5,47.5]};
function countryMatch(location){const s=String(location??'').trim().toLowerCase();return Object.keys(LIVE_COUNTRIES).find(k=>LIVE_COUNTRIES[k].includes(s))||'';}
function region(location,geo){return cityMatch(location)?.[1]||countryMatch(location)||(geo?.country_code?geo.country_code.toLowerCase():'');}
function displayLocation(n){
 const raw=typeof n.location==='string'?n.location.trim():'';
 if(raw&&!countryMatch(raw))return raw;
 const g=n.geo;
 if(g){
  const manualCc=countryMatch(raw), geoCc=(g.country_code||'').toLowerCase();
  if(!manualCc||manualCc===geoCc){
   const matched=g.city?cityMatch(g.city):null;
   const cityName=matched?matched[0]:(g.city||g.region||'');
   if(cityName)return g.country_code?`${g.country_code} · ${cityName}`:cityName;
   if(g.country_code)return g.country_code;
  }
 }
 return raw||'—';
}
function liveFlagSvg(code,cls,width,height){
 if(typeof flagSvgs==='undefined'||!Object.hasOwn(flagSvgs,code))return '';
 return `<svg class="${cls}" viewBox="0 0 28 20" width="${width}" height="${height}" role="img" aria-label="${liveEsc(code.toUpperCase())}">${flagSvgs[code]}</svg>`;
}
function flag(n){
 const r=region(n.location,n.geo);
 return liveFlagSvg(r,'live-flag',23,16)||`<span class="live-flag-fallback" aria-label="地区">${liveEsc(r?r.toUpperCase():'⌖')}</span>`;
}
const DEFAULT_SITE_BRAND={site_name:'Hop',deck_enabled:true,deck_title:'实时脉冲',deck_tag1:'自建节点',deck_tag2:'网络探针',deck_bubble:'仅供参考'};
const state={nodes:[],loading:true,error:'',updated:null,siteBrand:{...DEFAULT_SITE_BRAND},cnDisplay:[],cnDisplayPairs:[],cnDisplayProvinces:[],intlEnabled:false,tempSite:'',q:'',location:'',group:'',status:'',sort:'default',sortDir:'asc',serverSort:{mode:'auto',by:'group_region',dir:'asc'},family:'IPv4',window:'全天',site:'',scope:'国内',compare:[],cmpOpen:false,cmpQ:'',cmpLoc:'',cmpGroup:'',origin:'',carrier:'',dest:'',destFamily:'IPv4',relays:[],relayFamily:{},routeMode:'顺序串联',view:'table',homeView:'probe',manual:[],manualSaved:false,drag:null,tab:'概览',detailPickerOpen:false,detailPickerQuery:'',openMenu:'',openKpi:''};
function parseCnDisplayItem(item){
 if(typeof item!=='string')return null;
 for(const car of ['电信','联通','移动']){
  if(item.endsWith(car)){
   const reg=item.slice(0,-car.length);
   if(reg)return {name:item,region:reg,carrier:car};
  }
 }
 return null;
}
function applyCnDisplay(raw){
 const arr=Array.isArray(raw)?raw.filter(x=>typeof x==='string'):[];
 const sig=arr.join(',');
 const prevSig=state.cnDisplay.join(',');
 state.cnDisplay=arr;
 const pairs=[];
 const provSet=new Set();
 for(const it of arr){
  const p=parseCnDisplayItem(it);
  if(p){
   pairs.push(p);
   provSet.add(p.region);
  }
 }
 state.cnDisplayPairs=pairs;
 state.cnDisplayProvinces=[...provSet];
 state.site=state.tempSite||state.cnDisplayProvinces[0]||'';
 window.LiveObs?.setCnDisplay(pairs);
 return sig!==prevSig;
}
function setHomeTempProvince(prov){
 const p=typeof prov==='string'&&provinces.includes(prov)?prov:'';
 state.tempSite=p;
 state.site=state.tempSite||state.cnDisplayProvinces[0]||'';
}
function applySiteBranding(raw){
 if(raw&&typeof raw==='object'){
  const clean=(v,fb,max)=>typeof v==='string'&&v.trim()?v.trim().slice(0,max):fb;
  state.siteBrand={
   site_name:clean(raw.site_name,DEFAULT_SITE_BRAND.site_name,24),
   deck_enabled:typeof raw.deck_enabled==='boolean'?raw.deck_enabled:DEFAULT_SITE_BRAND.deck_enabled,
   deck_title:clean(raw.deck_title,DEFAULT_SITE_BRAND.deck_title,16),
   deck_tag1:clean(raw.deck_tag1,DEFAULT_SITE_BRAND.deck_tag1,16),
   deck_tag2:clean(raw.deck_tag2,DEFAULT_SITE_BRAND.deck_tag2,16),
   deck_bubble:clean(raw.deck_bubble,DEFAULT_SITE_BRAND.deck_bubble,16)
  };
 }
 const name=state.siteBrand.site_name;
 const logo=document.querySelector('.topbar .logo'),logoName=logo?.querySelector('.logo-name');
 if(logo){logo.classList.toggle('is-custom',name!==DEFAULT_SITE_BRAND.site_name);if(logo.getAttribute('aria-label')!==name)logo.setAttribute('aria-label',name);}
 if(logoName&&logoName.textContent!==name)logoName.textContent=name;
 const footSpan=document.querySelector('.live-footer span:first-child');
 if(footSpan){const ft=`${name} · 已发布机器`;if(footSpan.textContent!==ft)footSpan.textContent=ft;}
 const wantTitle=`${name} · VPS 网络观测`;
 if(document.title!==wantTitle)document.title=wantTitle;
}
try{const a=JSON.parse(localStorage.getItem('pulse.live.order')||'[]');if(Array.isArray(a)&&a.length){state.manual=a.filter(x=>Number.isSafeInteger(x)&&x>0);state.manualSaved=state.manual.length>0;}}catch{}
const nodeById=id=>state.nodes.find(n=>n.id===Number(id));
const statusLabel=n=>({online:'在线',offline:'离线',pending:'等待心跳'}[n.status]||'状态未知');
const v6Label=n=>n.ipv6_egress===true?'公网 IPv6 可用':(n.ipv6_configured===true&&n.ipv6_egress===false)?'已配地址（公网不可达）':n.ipv6_configured===true?'系统已配置':n.ipv6_configured===false?'未检测到配置':'未采集';
function nodeHasAnyIpv6Sample(n){
 const cn=n?.network_summary?.cn;
 if(cn&&typeof cn==='object'){
  for(const cars of Object.values(cn)){
   if(!cars||typeof cars!=='object')continue;
   for(const fams of Object.values(cars)){
    const s6=fams?.ipv6;
    if(s6&&(typeof s6.all?.last_ms==='number'||typeof s6.all?.median_ms==='number'||typeof s6.all?.fail_rate==='number'||(Array.isArray(s6.pulses)&&s6.pulses.length)))return true;
   }
  }
 }
 const intl=n?.network_summary?.intl;
 if(intl&&typeof intl==='object'){
  for(const fams of Object.values(intl)){
   if(fams?.ipv6&&typeof fams.ipv6.median_ms==='number')return true;
  }
 }
 return false;
}
function nodeLacksIpv6(n){
 if(!n)return false;
 if(n.ipv6_egress===true)return false;
 if(n.ipv6_egress===false||n.ipv6_configured===false)return !nodeHasAnyIpv6Sample(n);
 return false;
}
const noIpv6Cell=()=>`<span class="uncollected is-nov6" title="该机器无可用公网 IPv6 出口（纯 IPv4 节点）">无 IPv6<small>纯 IPv4</small></span>`;
const stamp=v=>Number.isFinite(v)&&v>0&&v<8.64e12?v:null;
const dateLabel=v=>stamp(v)===null?'未采集':new Date(v*1000).toLocaleString('zh-CN',{hour12:false});
const seen=n=>stamp(n.last_seen)===null?'未收到':dateLabel(n.last_seen);
const nonnegative=v=>typeof v==='number'&&Number.isFinite(v)&&v>=0?v:null;
const metricKeys=['cpu_percent','cpu_iowait_percent','cpu_steal_percent','load_1','memory_used_bytes','memory_total_bytes','root_disk_used_bytes','root_disk_total_bytes','rx_bytes_per_second','tx_bytes_per_second'];
function cleanMetrics(value){if(!value||typeof value!=='object')return null;const data=Object.fromEntries(metricKeys.map(k=>[k,nonnegative(value[k])]));for(const k of ['cpu_percent','cpu_iowait_percent','cpu_steal_percent'])if(data[k]!==null&&data[k]>100)data[k]=null;return Object.values(data).some(x=>x!==null)?data:null;}
function cleanProbe(value){if(!value||typeof value!=='object')return null;return Object.fromEntries(['ipv4','ipv6'].map(k=>{const p=value[k];return [k,p&&['ok','failed','unavailable'].includes(p.status)?{status:p.status,rtt_ms:p.status==='ok'?nonnegative(p.rtt_ms):null}:null];}));}
function cleanHardware(value){if(!value||typeof value!=='object')return null;const h={};for(const k of ['cpu_model','arch'])if(typeof value[k]==='string'&&value[k].trim())h[k]=value[k].trim().slice(0,160);for(const k of ['vcpu','memory_bytes','root_disk_bytes']){const v=nonnegative(value[k]);if(v!==null)h[k]=v;}return Object.keys(h).length?h:null;}
function cleanGeo(value){if(!value||typeof value!=='object')return null;const lat=value.lat,lon=value.lon;if(typeof lat!=='number'||!Number.isFinite(lat)||lat<-90||lat>90||typeof lon!=='number'||!Number.isFinite(lon)||lon<-180||lon>180)return null;const cc=typeof value.country_code==='string'?value.country_code.trim().toUpperCase().slice(0,2):'';return {country_code:cc,country:typeof value.country==='string'?value.country.trim().slice(0,60):'',region:typeof value.region==='string'?value.region.trim().slice(0,60):'',city:typeof value.city==='string'?value.city.trim().slice(0,60):'',lat,lon};}
const BLOCK_VALID_KINDS=new Set(['ok','partial','tcp_blocked','ip_blocked','tcp_down','no_tool']);
function cleanOverviewLatency(raw){
 if(!raw||typeof raw!=='object')return {mode:'cn',target_ids:[]};
 const mode=raw.mode==='custom'?'custom':'cn';
 if(mode!=='custom')return {mode:'cn',target_ids:[]};
 const ids=Array.isArray(raw.target_ids)?raw.target_ids.filter(x=>Number.isSafeInteger(x)&&x>0).slice(0,6):[];
 return {mode:'custom',target_ids:ids};
}
function cleanTrafficQuota(raw){
 if(!raw||typeof raw!=='object')return null;
 const lim=nonnegative(raw.limit_bytes);
 if(!lim||lim<=0)return null;
 return {
  limit_bytes:lim,
  used_bytes:nonnegative(raw.used_bytes)??0,
  remaining_bytes:nonnegative(raw.remaining_bytes)??0,
  usage_pct:nonnegative(raw.usage_pct)??0,
  mode:typeof raw.mode==='string'?raw.mode:'sum',
  reset_mode:typeof raw.reset_mode==='string'?raw.reset_mode:'auto',
  days_left:Number.isInteger(raw.days_left)&&raw.days_left>=0?raw.days_left:null,
 };
}
function cleanBlockSummary(list){
 if(!Array.isArray(list))return null;
 const out=[];
 for(const s of list){
  if(!s||typeof s!=='object')continue;
  const fam=s.family===6?6:s.family===4?4:0;
  if(!fam||!BLOCK_VALID_KINDS.has(s.kind))continue;
  const targets=Array.isArray(s.targets)?s.targets.filter(t=>t&&typeof t==='object').map(t=>({
   name:typeof t.name==='string'?t.name.trim().slice(0,60):'',
   icmp_loss:typeof t.icmp_loss==='number'&&Number.isFinite(t.icmp_loss)?Math.max(0,Math.min(100,Math.round(t.icmp_loss))):null,
   tcp_ok:Number.isSafeInteger(t.tcp_ok)&&t.tcp_ok>=0?t.tcp_ok:0,
   tcp_total:Number.isSafeInteger(t.tcp_total)&&t.tcp_total>=0?t.tcp_total:0
  })).filter(t=>t.name):[];
  out.push({
   family:fam,
   kind:s.kind,
   label:typeof s.label==='string'?s.label.trim().slice(0,30):s.kind,
   note:typeof s.note==='string'?s.note.trim().slice(0,160):'',
   checked_at:stamp(s.checked_at),
   targets
  });
 }
 out.sort((a,b)=>a.family-b.family);
 return out.length?out:null;
}
function blockTone(kind){return kind==='ok'?'is-ok':kind==='partial'?'is-warn':(kind==='ip_blocked'||kind==='tcp_blocked'||kind==='tcp_down')?'is-bad':'is-muted';}
function blockShortLabel(s){
 if(s.kind==='ok')return '正常';
 if(s.kind==='partial')return '部分不通';
 if(s.kind==='tcp_blocked')return 'TCP 阻断';
 if(s.kind==='ip_blocked')return '疑似被墙';
 if(s.kind==='tcp_down')return 'TCP 不通';
 return s.label||'未测';
}
function blockPillsHtml(n,compact=true){
 const list=Array.isArray(n?.block_summary)?n.block_summary:[];
 if(!list.length)return '';
 return `<div class="live-blk-pills${compact?' is-compact':''}" aria-label="IP 封锁状态">${list.map(s=>`<button type="button" class="live-blk-pill ${blockTone(s.kind)}" data-jump-block="${n.id}" title="${liveEsc(`IPv${s.family} ${s.label}${s.note?' · '+s.note:''} · 点击查看封锁检测明细`)}"><i aria-hidden="true"></i><em>v${s.family}</em><span>${liveEsc(compact?blockShortLabel(s):s.label)}</span></button>`).join('')}</div>`;
}
function renderBlockCard(n){
 const list=Array.isArray(n?.block_summary)?n.block_summary:[];
 const latest=list.reduce((mx,s)=>Math.max(mx,s.checked_at||0),0);
 const metaRight=latest?`<span class="muted tiny">更新于 ${liveEsc(ipqTimeShort(latest))}</span>`:'<span class="muted tiny">等待定时检测</span>';
 if(!list.length){
  return `<section class="card live-card live-blk-card" id="live-block-card" data-block-node="${n.id}"><div class="card-h"><div><h3>IP 封锁检测</h3><div class="live-bgp-sub">双栈并发 ICMP + TCP 国内运营商连通性检测（测试点地址已脱敏）</div></div><div class="right">${metaRight}</div></div><div class="live-blk-empty">暂未采集此节点的 IP 封锁检测结果，等待探针定时自动更新。</div></section>`;
 }
 const boxes=list.map(s=>{
  const rows=s.targets.length?`<div class="live-scroll"><table class="live-blk-tbl"><thead><tr><th>测试点</th><th>ping 丢包</th><th>TCP 连上</th></tr></thead><tbody>${s.targets.map(t=>{
   const lossTxt=t.icmp_loss===null?'—':`${t.icmp_loss}%`;
   const lossCls=t.icmp_loss===null?'is-muted':t.icmp_loss===0?'is-ok':t.icmp_loss>=100?'is-bad':'is-warn';
   const tcpTxt=t.tcp_total>0?`${t.tcp_ok} / ${t.tcp_total}`:'—';
   const tcpCls=t.tcp_total<=0?'is-muted':t.tcp_ok===t.tcp_total?'is-ok':t.tcp_ok===0?'is-bad':'is-warn';
   return `<tr><td>${liveEsc(t.name)}</td><td class="blk-num ${lossCls}">${liveEsc(lossTxt)}</td><td class="blk-num ${tcpCls}">${liveEsc(tcpTxt)}</td></tr>`;
  }).join('')}</tbody></table></div>`:'<p class="muted tiny">暂无单点明细。</p>';
  return `<div class="live-blk-box"><div class="live-blk-head"><div class="live-blk-fam"><strong>IPv${s.family}</strong><span class="live-blk-pill is-static ${blockTone(s.kind)}"><i aria-hidden="true"></i><span>${liveEsc(s.label)}</span></span></div>${s.checked_at?`<span class="muted tiny">${liveEsc(ipqTimeShort(s.checked_at))}</span>`:''}</div>${s.note?`<p class="live-blk-note">${liveEsc(s.note)}</p>`:''}${rows}</div>`;
 }).join('');
 return `<section class="card live-card live-blk-card" id="live-block-card" data-block-node="${n.id}"><div class="card-h"><div><h3>IP 封锁检测</h3><div class="live-bgp-sub">每测试点并发 4 包 ICMP ping 与 4 次 TCP 连接（测试点地址及节点 IP 均已脱敏隐藏）</div></div><div class="right">${metaRight}</div></div><div class="live-blk-grid${list.length===1?' is-single':''}">${boxes}</div><p class="live-blk-tip">注：仅反映机器出向至国内运营商测试点的双栈连通性；单个特定端口被阻断需针对对应端口单独检测。</p></section>`;
}
const percent=v=>v===null||v===undefined?'未采集':`${v.toFixed(1)}%`;
function bytes(v,rate=false){if(v===null||v===undefined)return '未采集';let i=0;const units=['B','KiB','MiB','GiB','TiB','PiB','EiB'];while(v>=1024&&i<units.length-1){v/=1024;i++;}return `${i?v.toFixed(1):v.toFixed(0)} ${units[i]}${rate?'/s':''}`;}
const fraction=(used,total)=>used===null||used===undefined?(total===null||total===undefined?'未采集':'已用未采集 / '+bytes(total)):`${bytes(used)}${total===null||total===undefined?'':' / '+bytes(total)}`;
function ratio(m,used,total){const a=m?.[used],b=m?.[total];return a!==null&&a!==undefined&&b>0?100*a/b:null;}
const rtt=p=>!p?'未采集':p.status==='failed'?'测量失败':p.status==='unavailable'?'无样本':p.rtt_ms===null?'未采集':`${p.rtt_ms.toFixed(1)} ms`;
const rowSample=(at,n)=>stamp(at)?`${n.status==='online'?'采样':'最后采样'} ${dateLabel(at)}`:'暂无采样时间';
function compactMetrics(n){const m=n.metrics;return m?`<div class="live-reading" data-live-metrics><strong>CPU ${liveEsc(percent(m.cpu_percent))}</strong><small>内存 ${liveEsc(fraction(m.memory_used_bytes,m.memory_total_bytes))}</small><small>${liveEsc(rowSample(n.metrics_at,n))}</small></div>`:unknown();}
function compactProbe(n){const probe=n.management_probe;return probe&&(probe.ipv4||probe.ipv6)?`<div class="live-reading" data-live-management-probe><strong>IPv4 ${liveEsc(rtt(probe.ipv4))}</strong><small>IPv6 ${liveEsc(rtt(probe.ipv6))}</small><small>${liveEsc(rowSample(n.management_probe_at,n))}</small></div>`:unknown();}
const offlineLabel=n=>{if(n.status!=='offline')return '';const s=typeof n.last_seen==='number'?Date.now()/1000-n.last_seen:NaN;if(!Number.isFinite(s)||s<60)return '离线';const m=Math.floor(s/60);if(m<60)return `离线 ${m} 分钟`;const h=Math.floor(m/60);return h<48?`离线 ${h} 小时`:`离线 ${Math.floor(h/24)} 天`;};
const offlineTag=n=>n.status==='offline'?`<span class="live-off-tag">${liveEsc(offlineLabel(n))}</span>`:'';
const badge=n=>`<span class="status-tag ${['online','offline','pending'].includes(n.status)?n.status:'pending'}"><i></i>${statusLabel(n)}</span>`;
const seg=(key,values)=>`<div class="seg tight" role="group" aria-label="${key==='family'?'地址族':key==='window'?'时段':'测速点'}">${values.map(x=>`<button type="button" data-setting="${key}" data-value="${x}" class="${state[key]===x?'on':''}" aria-pressed="${state[key]===x}">${x}</button>`).join('')}</div>`;
const card=(title,body,right='',id='')=>`<section class="card live-card"${id?` id="${id}"`:''}><div class="card-h"><div><h3>${title}</h3></div><div class="right">${right}</div></div>${body}</section>`;
const DETAIL_TAB_TO_SLUG={概览:'',规格:'specs',延迟:'latency',测速:'speed',国际:'intl',路由:'routes',BGP:'bgp','IP 质量':'ipquality',性能:'perf'};
const DETAIL_SLUG_TO_TAB=Object.fromEntries(Object.entries(DETAIL_TAB_TO_SLUG).filter(([,s])=>s).map(([t,s])=>[s,t]));
const nodeHashForTab=(id,tab)=>{const slug=DETAIL_TAB_TO_SLUG[tab]||'';return '#node/'+id+(slug?'/'+slug:'');};
const nodeHref=n=>'#node/'+n.id;
const linkNode=n=>`<a class="lu-node-name" href="${nodeHref(n)}">${flag(n)}<span><b>${liveEsc(n.name)}</b><small>${liveEsc(liveText(n.provider))}</small></span></a>`;
const pick=n=>`<button type="button" class="btn sm lu-pick ${state.compare.includes(n.id)?'is-picked':''}" data-compare="${n.id}" aria-pressed="${state.compare.includes(n.id)}" ${!state.compare.includes(n.id)&&state.compare.length>=5?'disabled':''}>${state.compare.includes(n.id)?'✓ 已选':'＋ 对比'}</button>`;
const unknown=(note='未采集')=>`<span class="uncollected">—<small>${note}</small></span>`;
const routeFromHash=()=>{const h=location.hash.slice(1);const m=h.match(/^node\/([1-9]\d*)(?:\/([a-z0-9_-]+))?$/i);if(m){const slug=(m[2]||'').toLowerCase();return {view:'node',id:Number(m[1]),tab:slug?(DETAIL_SLUG_TO_TAB[slug]||'概览'):null};}if(!h)return {view:state.homeView==='monitor'?'monitor':'probe'};return {view:['probe','monitor','compare','network'].includes(h)?h:'probe'};};
const provinces=['北京','天津','河北','山西','内蒙古','辽宁','吉林','黑龙江','上海','江苏','浙江','安徽','福建','江西','山东','河南','湖北','湖南','广东','广西','海南','重庆','四川','贵州','云南','西藏','陕西','甘肃','青海','宁夏','新疆'];
const LIVE_PREFS_KEY='pulse.live.prefs.v2';
const ALLOWED_LIVE_SORTS=new Set(['default','best','ct','cu','cm','name','location','price','manual']);
function loadLivePrefs(){
 try{
  const p=JSON.parse(localStorage.getItem(LIVE_PREFS_KEY)||'null');
  if(!p||typeof p!=='object')return;
  if(p.view==='table'||p.view==='card')state.view=p.view;
  if(p.homeView==='monitor'||p.homeView==='probe')state.homeView=p.homeView;
  if(['国内','国际','自定义'].includes(p.scope))state.scope=p.scope;
  if(p.family==='IPv4'||p.family==='IPv6')state.family=p.family;
  if(p.window==='全天'||p.window==='晚高峰')state.window=p.window;
  if(ALLOWED_LIVE_SORTS.has(p.sort))state.sort=(p.sort==='manual'&&!state.manualSaved)?'default':p.sort;
  if(p.sortDir==='asc'||p.sortDir==='desc')state.sortDir=p.sortDir;
  if(Array.isArray(p.compare))state.compare=[...new Set(p.compare.filter(x=>Number.isSafeInteger(x)&&x>0))].slice(0,5);
 }catch{}
}
function saveLivePrefs(){
 try{
  localStorage.setItem(LIVE_PREFS_KEY,JSON.stringify({
   view:state.view,
   homeView:state.homeView,
   scope:state.scope,
   family:state.family,
   window:state.window,
   sort:state.sort,
   sortDir:state.sortDir,
   compare:state.compare,
  }));
 }catch{}
}
loadLivePrefs();
const regionSites=[['广东',113.27,23.13],['北京',116.40,39.90],['上海',121.47,31.23],['四川',104.07,30.67],['浙江',120.15,30.27],['江苏',118.8,32.06],['湖北',114.3,30.59],['山东',117.1,36.65],['福建',119.3,26.08],['河南',113.62,34.75],['河北',114.51,38.04],['湖南',112.94,28.23],['安徽',117.23,31.82],['江西',115.86,28.68],['广西',108.32,22.82],['云南',102.71,25.04],['陕西',108.94,34.34],['重庆',106.55,29.56],['辽宁',123.43,41.8],['吉林',125.32,43.82],['黑龙江',126.53,45.8],['山西',112.55,37.87],['贵州',106.63,26.65],['甘肃',103.83,36.06],['海南',110.35,20.02],['内蒙古',111.75,40.84],['宁夏',106.23,38.49],['青海',101.78,36.62],['新疆',87.62,43.83],['西藏',91.12,29.65],['天津',117.2,39.13]];
function renderMap(markers,interactive=false){const land=typeof worldLand==='string'?worldLand:'';const loc=(lon,lat)=>[(lon+180)*2.5,(82-lat)*2.5];return `<div class="live-map"><svg viewBox="0 0 900 365" role="img" aria-label="地理位置示意，未测量网络路线"><rect width="900" height="365" fill="#edf4f0"/><path d="${liveEsc(land)}" fill="#c2d9cd" stroke="#acc8ba" stroke-width=".65" fill-rule="evenodd"/>${markers.map(m=>{const [x,y]=loc(m.lon,m.lat);return `<g transform="translate(${x} ${y})" ${interactive?`role="button" tabindex="0" data-map-city="${liveEsc(m.label)}" aria-label="筛选 ${liveEsc(m.label)}"`:''}><title>${liveEsc(m.label+(m.count===undefined?'':' · '+m.count+' 台'))}</title><circle r="9" fill="#168163" opacity=".18"/><circle r="4" fill="#137c60" stroke="white" stroke-width="1.7"/>${interactive?'':`<text x="8" y="-8" font-size="12" fill="#145b46" paint-order="stroke" stroke="white" stroke-width="3">${liveEsc(m.label)}</text>`}</g>`;}).join('')}</svg><small>Natural Earth · 位置示意；非实际网络路径</small></div>`;}
function shortRate(v){if(v===null||v===undefined||!Number.isFinite(v))return '—';let i=0;const units=['B/s','KB/s','MB/s','GB/s','TB/s'];while(v>=1024&&i<units.length-1){v/=1024;i++;}return `${i?(v>=100?v.toFixed(0):v.toFixed(1)):v.toFixed(0)} ${units[i]}`;}
const globePose={zoom:1,panX:0,panY:0,targetZoom:1,targetPanX:0,targetPanY:0,drag:null,loopId:0,initialFit:false};
const mapW=900,mapH=430,mapPadY=22,mapMinZoom=1,mapMaxZoom=4.2;
let mapLand=null;
function mapProjectBase(lon,lat){
 const clampedLat=Math.max(-60,Math.min(82,lat));
 return [(lon+180)*2.5, mapPadY+(82-clampedLat)*2.62];
}
function mapClampPan(zoom,px,py){
 const maxX=Math.max(0,(zoom-1)*mapW*0.5+40);
 const maxY=Math.max(0,(zoom-1)*mapH*0.5+30);
 return [Math.max(-maxX,Math.min(maxX,px)), Math.max(-maxY,Math.min(maxY,py))];
}
function mapWorldToScreen(bx,by){
 const cx=mapW/2, cy=mapH/2;
 return [cx+(bx-cx)*globePose.zoom+globePose.panX, cy+(by-cy)*globePose.zoom+globePose.panY];
}
function globeMarkup(){
 return `<div class="dmap-stage"><div class="dmap-world"><canvas id="live-globe" width="${mapW}" height="${mapH}" tabindex="0" aria-label="节点分布地图，可拖动平移、滚轮缩放，点地名筛选下方列表"></canvas><svg class="dmap-leaders" aria-hidden="true"></svg><div class="dmap-markers" id="live-globe-markers"></div></div><div class="dmap-ctl" role="group" aria-label="地图缩放"><button type="button" id="live-globe-zoom-in" title="放大" aria-label="放大">＋</button><button type="button" id="live-globe-zoom-out" title="缩小" aria-label="缩小">－</button><button type="button" id="live-globe-reset" title="复位全局视野" aria-label="复位全局视野">复位</button></div></div>`;
}
function mapOrigin(){
 if(state.scope!=='国内')return null;
 const row=regionSites.find(r=>r[0]===state.site);
 if(!row)return null;
 const [x,y]=mapWorldToScreen(...mapProjectBase(row[1],row[2]));
 if(x<-20||x>mapW+20||y<-20||y>mapH+20)return null;
 let w=6;
 for(const ch of row[0])w+=/[⺀-￿]/.test(ch)?11:6.5;
 return {x,y,w,label:row[0]};
}
// px is the size of one screen pixel in map units, so the marker keeps its size on any screen.
function drawMapOrigin(ctx,o,px,c){
 if(!o)return;
 ctx.save();
 ctx.strokeStyle=c.ink;ctx.lineWidth=1.4*px;
 ctx.beginPath();ctx.arc(o.x,o.y,4.2*px,0,Math.PI*2);ctx.stroke();
 ctx.fillStyle=c.ink;
 ctx.beginPath();ctx.arc(o.x,o.y,1.3*px,0,Math.PI*2);ctx.fill();
 ctx.font=`500 ${(11*px).toFixed(2)}px "PingFang SC","Microsoft YaHei",system-ui,sans-serif`;
 ctx.fillStyle=c.mute;ctx.textAlign='right';ctx.textBaseline='middle';
 ctx.fillText(o.label,o.x-9*px,o.y+.5*px);
 ctx.restore();
}
// Label boxes are estimated so the per-frame layout pass never reads text size.
function mapTagSize(label,extra){
 let w=14;
 for(const ch of label)w+=/[⺀-￿]/.test(ch)?12:7;
 if(extra)w+=5+(/^\d+$/.test(extra)?extra.length*7.5:extra.length*12);
 return [w,20];
}
// Where a label can sit: beside its dot first, then further out on a leader line.
const MAP_TAG_SPOTS=['t','b','r','l'];
for(const d of [30,56])for(const k of [0,-1,1,-2,2])MAP_TAG_SPOTS.push(`R${d}:${k}`,`L${d}:${k}`);
function mapTagSpot(spot,x,y,w,h){
 if(spot==='t')return {rect:[x-w/2,y-14-h,w,h],ax:x,ay:y-14,tr:'translate(-50%,-100%)'};
 if(spot==='b')return {rect:[x-w/2,y+14,w,h],ax:x,ay:y+14,tr:'translate(-50%,0)'};
 if(spot==='r')return {rect:[x+13,y-h/2,w,h],ax:x+13,ay:y,tr:'translate(0,-50%)'};
 if(spot==='l')return {rect:[x-13-w,y-h/2,w,h],ax:x-13,ay:y,tr:'translate(-100%,-50%)'};
 const right=spot[0]==='R', [d,k]=spot.slice(1).split(':').map(Number), ay=y+k*(h+6);
 return right
  ?{rect:[x+d,ay-h/2,w,h],ax:x+d,ay,tr:'translate(0,-50%)',far:true}
  :{rect:[x-d-w,ay-h/2,w,h],ax:x-d,ay,tr:'translate(-100%,-50%)',far:true};
}
const mapRectsHit=(a,b)=>a[0]<b[0]+b[2]&&b[0]<a[0]+a[2]&&a[1]<b[1]+b[3]&&b[1]<a[1]+a[3];
const mapTagSpots=new Map();
function syncGlobeMarkers(markers,places,origin){
 const world=markers.parentElement, stage=world.parentElement;
 const wr=world.getBoundingClientRect(), sr=stage.getBoundingClientRect();
 if(!wr.width||!wr.height)return;
 // The part of the world box the stage shows, in world-box pixels.
 const vx0=sr.left-wr.left, vy0=sr.top-wr.top, vx1=vx0+sr.width, vy1=vy0+sr.height;
 const taken=[];
 for(const el of stage.querySelectorAll('.dmap-ctl')){
  const r=el.getBoundingClientRect();
  if(r.width)taken.push([r.left-wr.left,r.top-wr.top,r.width,r.height]);
 }
 const kx=wr.width/mapW, ky=wr.height/mapH;
 if(origin)taken.push([origin.x*kx-7,origin.y*ky-7,14,14],[origin.x*kx-9-origin.w,origin.y*ky-8,origin.w,16]);
 const pts=[];
 for(const p of places){
  const [bx,by]=mapProjectBase(p.lon,p.lat);
  const [mx,my]=mapWorldToScreen(bx,by);
  const x=mx*kx, y=my*ky;
  if(x<vx0-8||x>vx1+8||y<vy0-8||y>vy1+8)continue;
  pts.push({p,x,y,on:state.location===p.key,fast:p.key===probeFastPlace,off:p.online===0});
 }
 // The selected place, the fastest one and offline ones get their labels placed first.
 pts.sort((a,b)=>(b.on-a.on)||(b.fast-a.fast)||(b.off-a.off)||(b.p.count-a.p.count)||((b.p.online>0)-(a.p.online>0))||String(a.p.key).localeCompare(String(b.p.key)));
 // Places closer than a dot share one pin until the map is zoomed in far enough to split them.
 const merge=globePose.zoom<mapMaxZoom-0.01, groups=[];
 for(const pt of pts){
  const g=merge&&groups.find(g=>Math.hypot(g.x-pt.x,g.y-pt.y)<18);
  if(g)g.items.push(pt);else groups.push({x:pt.x,y:pt.y,items:[pt]});
 }
 for(const g of groups)taken.push([g.x-9,g.y-9,18,18]);
 for(const g of groups){
  const first=g.items[0].p, n=g.items.length;
  g.many=n>1;
  g.key=g.many?'group:'+g.items.map(i=>i.p.key).sort().join('|'):first.key;
  g.count=g.items.reduce((s,i)=>s+i.p.count,0);
  g.online=g.items.reduce((s,i)=>s+i.p.online,0);
  g.on=g.items.some(i=>i.on);
  g.name=!g.many?first.label:n===2?`${first.label} · ${g.items[1].p.label}`:`${first.label} 等 ${n} 地`;
  g.ms=Math.min(...g.items.map(i=>placeLatency.get(i.p.key)??Infinity));
  g.fast=g.items.some(i=>i.p.key===probeFastPlace);
  g.extra=g.online===0?'离线':Number.isFinite(g.ms)?String(Math.round(g.ms)):'';
  const [w,h]=mapTagSize(g.name,g.extra);
  const must=g.on||g.fast||g.online===0;
  let spot='', fallback='';
  for(const s of [mapTagSpots.get(g.key),...MAP_TAG_SPOTS]){
   if(!s)continue;
   const r=mapTagSpot(s,g.x,g.y,w,h).rect;
   if(r[0]<vx0+4||r[1]<vy0+4||r[0]+r[2]>vx1-4||r[1]+r[3]>vy1-4)continue;
   fallback||=s;
   const pad=[r[0]-3,r[1]-3,r[2]+6,r[3]+6];
   if(taken.some(o=>mapRectsHit(pad,o)))continue;
   spot=s;break;
  }
  g.spot=spot||fallback||'t';
  g.quiet=!spot&&!must;
  g.place=mapTagSpot(g.quiet?(fallback||'t'):g.spot,g.x,g.y,w,h);
  if(!g.quiet){
   // A label that must show but fits no spot is pushed back inside the visible map.
   const r=g.place.rect;
   const dx=Math.max(vx0+4-r[0],Math.min(0,vx1-4-(r[0]+r[2]))), dy=Math.max(vy0+4-r[1],Math.min(0,vy1-4-(r[1]+r[3])));
   if(dx||dy)g.place={...g.place,ax:g.place.ax+dx,ay:g.place.ay+dy,rect:[r[0]+dx,r[1]+dy,r[2],r[3]],far:true};
   taken.push(g.place.rect);
  }
  if(spot)mapTagSpots.set(g.key,spot);
 }
 const leaders=world.querySelector('.dmap-leaders');
 if(leaders){
  let d='';
  for(const g of groups){
   if(g.quiet||!g.place.far)continue;
   const dx=g.place.ax-g.x, dy=g.place.ay-g.y, len=Math.hypot(dx,dy)||1;
   d+=`M${(g.x+dx/len*6).toFixed(1)} ${(g.y+dy/len*6).toFixed(1)}L${(g.place.ax-dx/len*2).toFixed(1)} ${(g.place.ay-dy/len*2).toFixed(1)}`;
  }
  const vb=`0 0 ${wr.width.toFixed(1)} ${wr.height.toFixed(1)}`;
  if(leaders.getAttribute('viewBox')!==vb)leaders.setAttribute('viewBox',vb);
  const html=d?`<path d="${d}"/>`:'';
  if(leaders.dataset.sig!==html){leaders.dataset.sig=html;leaders.innerHTML=html;}
 }
 const existing=new Map();
 for(const el of markers.children)existing.set(el.dataset.mapKey,el);
 const seen=new Set();
 for(const g of groups){
  seen.add(g.key);
  let btn=existing.get(g.key);
  if(!btn){
   btn=document.createElement('button');
   btn.type='button';
   btn.dataset.mapKey=g.key;
   if(g.many)btn.dataset.mapGroup=g.items.map(i=>i.p.key).join('|');
   else btn.dataset.mapLocation=g.key;
   markers.appendChild(btn);
  }
  const reading=g.online===0?'全部离线':Number.isFinite(g.ms)?`最快 ${Math.round(g.ms)} ms`:'暂无测速';
  let title,aria;
  if(g.many){
   title=`${g.items.map(i=>i.p.label).join('、')} · 共 ${g.count} 台 · ${reading} · 点击放大`;
   aria=`放大查看 ${g.items.map(i=>i.p.label).join('、')}，共 ${g.count} 台，${reading}`;
  }else{
   const p=g.items[0].p;
   title=p.label+(p.level==='country'?' · 仅标注国家／地区，机房城市未填写':'')+' · '+p.count+' 台 · '+reading;
   aria='筛选 '+title;
  }
  if(btn.title!==title){btn.title=title;btn.setAttribute('aria-label',aria);}
  const cls=['dmap-pin'];
  if(g.many)cls.push('is-group');
  if(g.on)cls.push('on');
  if(g.online===0)cls.push('is-off');
  else if(g.fast)cls.push('is-fast');
  if(g.quiet)cls.push('is-quiet');
  const c=cls.join(' ');
  if(btn.className!==c)btn.className=c;
  const html=`<span class="dmap-tag">${liveEsc(g.name)}${g.extra?`<em>${g.extra}</em>`:''}</span><span class="dmap-dot" aria-hidden="true"></span>`;
  if(btn.dataset.sig!==html){btn.dataset.sig=html;btn.innerHTML=html;}
  positionLiveElement(btn,{left:(g.x/wr.width*100).toFixed(3)+'%',top:(g.y/wr.height*100).toFixed(3)+'%'});
  // The pin box is 14px square around the dot; the label is placed from that corner.
  positionLiveElement(btn.firstElementChild,{left:(g.place.ax-g.x+7).toFixed(1)+'px',top:(g.place.ay-g.y+7).toFixed(1)+'px',transform:g.place.tr});
 }
 for(const [k,el] of existing)if(!seen.has(k))el.remove();
}
// Bead-blasted grain for the graphite panel. Drawn on a canvas: the page policy allows no inline images.
function paintGlobe(){
 const canvas=live$('live-globe'),markers=live$('live-globe-markers');if(!canvas||!markers||!canvas.getContext)return;
 const ctx=canvas.getContext('2d');if(!ctx)return;
 const px=mapW/(canvas.clientWidth||mapW), k=(window.devicePixelRatio||1)/px;
 const pw=Math.round(mapW*k), ph=Math.round(mapH*k);
 if(canvas.width!==pw||canvas.height!==ph){canvas.width=pw;canvas.height=ph;}
 ctx.setTransform(k,0,0,k,0,0);
 ctx.clearRect(0,0,mapW,mapH);
 // Map colours come from the design tokens, so both themes paint from one place.
 const css=getComputedStyle(canvas), tok=(k,d)=>css.getPropertyValue(k).trim()||d;
 const c={land:tok('--map-land','#e8e8e6'),edge:tok('--map-edge','#dededb'),ink:tok('--map-ink','#131311'),mute:tok('--map-mute','#8e918c')};
 if(!mapLand&&typeof worldLand==='string')mapLand=new Path2D(worldLand);
 if(mapLand){
  // world-land.js uses y=(82-lat)*2.5; the map projection stretches that by 2.62/2.5 below a 22px pad.
  const z=globePose.zoom, cx=mapW/2, cy=mapH/2;
  ctx.save();
  ctx.transform(z,0,0,z*2.62/2.5,cx-cx*z+globePose.panX,(mapPadY-cy)*z+cy+globePose.panY);
  ctx.fillStyle=c.land;ctx.fill(mapLand,'evenodd');
  ctx.strokeStyle=c.edge;ctx.lineWidth=.7*px/z;ctx.stroke(mapLand);
  ctx.restore();
 }
 const origin=mapOrigin();
 drawMapOrigin(ctx,origin,px,c);
 syncGlobeMarkers(markers,publishedPlaces(),origin);
}
new MutationObserver(()=>scheduleGlobe()).observe(document.documentElement,{attributes:true,attributeFilter:['data-theme']});
function stopGlobeLoop(){
 if(globePose.loopId){cancelAnimationFrame(globePose.loopId);globePose.loopId=0;}
}
function globeStep(ts){
 globePose.loopId=0;
 const canvas=live$('live-globe');
 if(!canvas||!canvas.isConnected||document.hidden)return;
 const dz=globePose.targetZoom-globePose.zoom;
 const dx=globePose.targetPanX-globePose.panX;
 const dy=globePose.targetPanY-globePose.panY;
 const moving=Math.abs(dz)>0.002||Math.abs(dx)>0.3||Math.abs(dy)>0.3;
 if(!globePose.drag&&moving){
  globePose.zoom+=dz*0.22;
  globePose.panX+=dx*0.22;
  globePose.panY+=dy*0.22;
 }else if(!globePose.drag){
  globePose.zoom=globePose.targetZoom;
  globePose.panX=globePose.targetPanX;
  globePose.panY=globePose.targetPanY;
 }
 paintGlobe();
 if(moving||globePose.drag)globePose.loopId=requestAnimationFrame(globeStep);
}
function scheduleGlobe(){
 if(!live$('live-globe'))return;
 if(!globePose.loopId)globePose.loopId=requestAnimationFrame(globeStep);
}
function setMapView(zoom,panX,panY,immediate=false){
 const nz=Math.max(mapMinZoom,Math.min(mapMaxZoom,zoom));
 const [nx,ny]=mapClampPan(nz,panX,panY);
 globePose.targetZoom=nz;globePose.targetPanX=nx;globePose.targetPanY=ny;
 if(immediate){globePose.zoom=nz;globePose.panX=nx;globePose.panY=ny;}
 scheduleGlobe();
}
function resetMapView(){setMapView(1,0,0,false);}
function zoomToPlaces(keys){
 const pts=publishedPlaces().filter(p=>keys.includes(p.key)).map(p=>mapProjectBase(p.lon,p.lat));
 if(!pts.length)return;
 const cx=pts.reduce((s,q)=>s+q[0],0)/pts.length, cy=pts.reduce((s,q)=>s+q[1],0)/pts.length;
 let gap=Infinity;
 for(let i=0;i<pts.length;i++)for(let j=i+1;j<pts.length;j++)gap=Math.min(gap,Math.hypot(pts[i][0]-pts[j][0],pts[i][1]-pts[j][1]));
 const scale=(live$('live-globe')?.clientWidth||mapW)/mapW;
 const nz=Math.min(mapMaxZoom,Math.max(globePose.targetZoom*1.6,26/Math.max(0.5,gap*scale)));
 setMapView(nz,(mapW/2-cx)*nz,(mapH/2-cy)*nz,false);
}
function turnGlobe(lon,lat){
 const [bx,by]=mapProjectBase(lon,lat);
 const nz=Math.max(globePose.targetZoom,1.95);
 const px=(mapW/2-bx)*nz, py=(mapH/2-by)*nz;
 setMapView(nz,px,py,false);
}
function zoomMapAt(factor,clientX=null,clientY=null){
 const canvas=live$('live-globe');
 const nz=Math.max(mapMinZoom,Math.min(mapMaxZoom,globePose.targetZoom*factor));
 if(!canvas||clientX===null){
  const ratio=nz/globePose.targetZoom;
  setMapView(nz,globePose.targetPanX*ratio,globePose.targetPanY*ratio,false);
  return;
 }
 const rect=canvas.getBoundingClientRect();
 const sx=(clientX-rect.left)/Math.max(1,rect.width)*mapW;
 const sy=(clientY-rect.top)/Math.max(1,rect.height)*mapH;
 const cx=mapW/2, cy=mapH/2;
 const ratio=nz/globePose.zoom;
 const nx=(sx-cx)-(sx-cx-globePose.panX)*ratio;
 const ny=(sy-cy)-(sy-cy-globePose.panY)*ratio;
 setMapView(nz,nx,ny,true);
}
document.addEventListener('pointerdown',e=>{
 if(e.target.id!=='live-globe'||e.button!==0)return;
 e.target.setPointerCapture?.(e.pointerId);
 globePose.drag={id:e.pointerId,x:e.clientX,y:e.clientY,panX:globePose.panX,panY:globePose.panY};
 scheduleGlobe();
});
document.addEventListener('pointermove',e=>{
 const d=globePose.drag;
 if(!d||d.id!==e.pointerId)return;
 const canvas=live$('live-globe');
 if(!canvas)return;
 const rect=canvas.getBoundingClientRect();
 const scaleX=mapW/Math.max(1,rect.width), scaleY=mapH/Math.max(1,rect.height);
 const [nx,ny]=mapClampPan(globePose.zoom,d.panX+(e.clientX-d.x)*scaleX,d.panY+(e.clientY-d.y)*scaleY);
 globePose.panX=nx;globePose.panY=ny;globePose.targetPanX=nx;globePose.targetPanY=ny;
 scheduleGlobe();
});
for(const event of ['pointerup','pointercancel','lostpointercapture'])document.addEventListener(event,e=>{
 if(globePose.drag?.id===e.pointerId){globePose.drag=null;scheduleGlobe();}
});
document.addEventListener('wheel',e=>{
 if(!e.target?.closest?.('.dmap-stage'))return;
 e.preventDefault();
 zoomMapAt(e.deltaY<0?1.18:1/1.18,e.clientX,e.clientY);
},{passive:false});
document.addEventListener('visibilitychange',()=>{
 clearTimeout(publicHideTimer);
 if(routeFromHash().view==='compare')window.LiveCompare.refreshLatency();
 if(document.hidden){
  stopGlobeLoop();
  publicHideTimer=setTimeout(stopPublicStream,15000);
  return;
 }
 if(live$('live-globe'))scheduleGlobe();
 if(!publicStream){startPublicStream();refresh(true);return;}
 const age=state.updated?Date.now()-state.updated.getTime():Infinity;
 if(age>=25000)refresh(true);
 else if(age>=3000&&!sseActive)refreshLive();
});
document.addEventListener('keydown',e=>{
 if(e.target.id!=='live-globe')return;
 const step=48;
 const d={ArrowLeft:[step,0],ArrowRight:[-step,0],ArrowUp:[0,step],ArrowDown:[0,-step]}[e.key];
 if(d){e.preventDefault();setMapView(globePose.targetZoom,globePose.targetPanX+d[0],globePose.targetPanY+d[1],false);}
});
function mapKey(location){const city=cityMatch(location);if(city)return 'city:'+city[0];const code=countryMatch(location);return Object.hasOwn(REGION_PINS,code)?'country:'+code:'';}
function nodePlace(n){
 const raw=typeof n.location==='string'?n.location.trim():'';
 const c=cityMatch(raw);
 if(c)return {key:'city:'+c[0],label:c[0],lon:c[2],lat:c[3],level:'city'};
 const manualCc=countryMatch(raw);
 const g=n.geo;
 if(g){
  const geoCc=(g.country_code||'').toLowerCase();
  if(!manualCc||manualCc===geoCc){
   const mc=g.city?cityMatch(g.city):null;
   if(mc)return {key:'city:'+mc[0],label:mc[0],lon:g.lon,lat:g.lat,level:'city'};
   const cname=g.city||g.region||(Object.hasOwn(REGION_PINS,geoCc)?REGION_PINS[geoCc][0]:g.country_code);
   return {key:`geo:${geoCc}:${cname}`,label:cname,lon:g.lon,lat:g.lat,level:'city'};
  }
 }
 if(manualCc&&Object.hasOwn(REGION_PINS,manualCc)){
  const p=REGION_PINS[manualCc];
  return {key:'country:'+manualCc,label:p[0],lon:p[1],lat:p[2],level:'country'};
 }
 return null;
}
function nodeMapKey(n){return nodePlace(n)?.key||'';}
function publishedPlaces(){
 const byKey=new Map();
 for(const n of state.nodes){
  const p=nodePlace(n);if(!p)continue;
  let cur=byKey.get(p.key);
  if(!cur){
   cur={...p,count:0,online:0,tx:0,rx:0,hasNet:false};
   byKey.set(p.key,cur);
  }
  cur.count++;
  if(n.status==='online')cur.online++;
  const m=n.status==='online'?n.metrics:null;
  if(m&&(m.tx_bytes_per_second!==null||m.rx_bytes_per_second!==null)){
   cur.hasNet=true;
   if(m.tx_bytes_per_second!==null)cur.tx+=m.tx_bytes_per_second;
   if(m.rx_bytes_per_second!==null)cur.rx+=m.rx_bytes_per_second;
  }
 }
 return [...byKey.values()];
}
const isMapKey=value=>value.startsWith('city:')||value.startsWith('country:')||value.startsWith('geo:');
function centerPublished(){globePose.initialFit=true;setMapView(1,0,0,true);}
function nodeCountryCode(n){return region(n.location,n.geo);}
function nodeCountryLabel(n){const cc=nodeCountryCode(n);return cc?(Object.hasOwn(REGION_PINS,cc)?REGION_PINS[cc][0]:cc.toUpperCase()):'';}
function publishedCountries(){
 const byCc=new Map();
 for(const n of state.nodes){
  const cc=nodeCountryCode(n);if(!cc)continue;
  let cur=byCc.get(cc);
  if(!cur){
   const pin=Object.hasOwn(REGION_PINS,cc)?REGION_PINS[cc]:[cc.toUpperCase(),0,20];
   cur={code:cc,key:'country:'+cc,label:pin[0],lon:pin[1],lat:pin[2],count:0,sample:n};
   byCc.set(cc,cur);
  }
  cur.count++;
 }
 return [...byCc.values()].sort((a,b)=>b.count-a.count||a.label.localeCompare(b.label,'zh-CN'));
}
function publishedGroups(){
 const byG=new Map();
 for(const n of state.nodes){
  const g=typeof n.group_name==='string'?n.group_name.trim():'';
  if(!g)continue;
  byG.set(g,(byG.get(g)||0)+1);
 }
 return [...byG.entries()].map(([name,count])=>({name,count}));
}
function pickCnMs(slot,win){
 const d=slot?.[win];
 if(!d)return null;
 if(win==='all'&&typeof d.last_ms==='number'&&Number.isFinite(d.last_ms))return d.last_ms;
 return typeof d.median_ms==='number'&&Number.isFinite(d.median_ms)?d.median_ms:null;
}
function nodeCarrierRtt(n,carrier){
 const fam=state.family.toLowerCase(), win=state.window==='晚高峰'?'peak':'all';
 const v=pickCnMs(n.network_summary?.cn?.[state.site]?.[carrier]?.[fam],win);
 return v!==null?v:Infinity;
}
function nodeBestCnRtt(n){return Math.min(nodeCarrierRtt(n,'电信'),nodeCarrierRtt(n,'联通'),nodeCarrierRtt(n,'移动'));}
const LIVE_PRICE_RATES={'¥':1,'￥':1,'CN¥':1,RMB:1,CNY:1,'$':7.2,'＄':7.2,USD:7.2,'€':7.8,EUR:7.8,'£':9.1,GBP:9.1,'HK$':0.92,HKD:0.92,'NT$':0.22,TWD:0.22,'JP¥':0.048,JPY:0.048};
function livePriceMonthlyCny(raw){
 const s=typeof raw==='string'?raw.trim():'';
 if(!s)return null;
 if(/^(?:免费|free)$/i.test(s))return 0;
 const m=s.match(/^(HK\$|NT\$|JP¥|CN¥|RMB|CNY|USD|EUR|GBP|HKD|TWD|JPY|[¥￥$＄€£])?\s*([0-9]+(?:\.[0-9]+)?)\s*(.*)$/i);
 if(!m)return null;
 const cur=m[1]||'¥', amt=Number(m[2]);
 if(!Number.isFinite(amt))return null;
 const rate=LIVE_PRICE_RATES[cur.toUpperCase()]??LIVE_PRICE_RATES[cur]??1;
 const rest=(m[3]||'').trim().toLowerCase();
 let months=1;
 if(/(?:^|[\s/])(?:3\s*年|三年|3\s*yr|triennial)(?:$|\s)/.test(rest))months=36;
 else if(/(?:^|[\s/])(?:2\s*年|两年|二年|2\s*yr|biennial)(?:$|\s)/.test(rest))months=24;
 else if(/(?:^|[\s/])(?:半年|半年度|semiannual)(?:$|\s)/.test(rest))months=6;
 else if(/(?:^|[\s/])(?:季|季度|每季|quarter|quarterly)(?:$|\s)/.test(rest))months=3;
 else if(/(?:^|[\s/])(?:年|每年|yr|year|annual|yearly)(?:$|\s)/.test(rest))months=12;
 else if(/(?:一次性|永久|买断|once|lifetime)/.test(rest))months=12;
 return Number(((amt*rate)/months).toFixed(4));
}
function liveMatchLocation(n,loc){
 if(!loc)return true;
 if(loc.startsWith('country:'))return nodeCountryCode(n)===loc.slice(8).toLowerCase();
 if(isMapKey(loc))return nodeMapKey(n)===loc;
 return displayLocation(n)===loc||n.location===loc;
}
function liveCompareNatural(a,b){return String(a||'').localeCompare(String(b||''),'zh-CN',{numeric:true,sensitivity:'base'});}
function matchingNodes(query,location,group,status=''){
 const words=query.trim().toLowerCase().split(/\s+/).filter(Boolean);
 return state.nodes.filter(n=>{
  if(!liveMatchLocation(n,location))return false;
  if(group&&n.group_name!==group)return false;
  if(status&&n.status!==status)return false;
  if(!words.length)return true;
  const hay=[n.name,n.provider,n.group_name,nodeCountryLabel(n),nodeCountryCode(n),displayLocation(n),n.location,n.specs,n.price].join(' ').toLowerCase();
  return words.every(q=>hay.includes(q));
 });
}
function manualOrder(nodes){
 const idx=new Map(state.manual.map((id,i)=>[id,i]));
 return [...nodes].sort((a,b)=>(idx.get(a.id)??idx.size)-(idx.get(b.id)??idx.size));
}
function filtered(){
 const base=matchingNodes(state.q,state.location,state.group,state.status);
 if(state.sort==='default')return base;
 if(state.sort==='manual')return manualOrder(base);
 const sign=state.sortDir==='desc'?-1:1;
 const sortWithMissing=(getter,cmp)=>{
  const valid=[], missing=[];
  for(const n of base){const v=getter(n);if(v===null||v===undefined||v===Infinity||v==='')missing.push(n);else valid.push([v,n]);}
  valid.sort((a,b)=>sign*cmp(a[0],b[0])||liveCompareNatural(a[1].name,b[1].name)||a[1].id-b[1].id);
  return [...valid.map(x=>x[1]),...missing];
 };
 if(state.sort==='ct')return sortWithMissing(n=>nodeCarrierRtt(n,'电信'),(a,b)=>a-b);
 if(state.sort==='cu')return sortWithMissing(n=>nodeCarrierRtt(n,'联通'),(a,b)=>a-b);
 if(state.sort==='cm')return sortWithMissing(n=>nodeCarrierRtt(n,'移动'),(a,b)=>a-b);
 if(state.sort==='best')return sortWithMissing(n=>nodeBestCnRtt(n),(a,b)=>a-b);
 if(state.sort==='price')return sortWithMissing(n=>livePriceMonthlyCny(n.price),(a,b)=>a-b);
 if(state.sort==='expires')return sortWithMissing(n=>{const e=(n.expires_at||'').trim();return !e?'':e==='permanent'?'1:9999-12-31':'0:'+e;},(a,b)=>a.localeCompare(b));
 if(state.sort==='location')return sortWithMissing(n=>displayLocation(n)==='—'?'':displayLocation(n),(a,b)=>liveCompareNatural(a,b));
 if(state.sort==='seen')return [...base].sort((a,b)=>sign*((a.last_seen||0)-(b.last_seen||0))||liveCompareNatural(a.name,b.name));
 return [...base].sort((a,b)=>sign*liveCompareNatural(a.name,b.name)||a.id-b.id);
}
function empty(msg){return `<div class="lu-empty"><span>⌁</span><h3>${liveEsc(msg)}</h3><p>当前暂无符合条件的机器，或监测数据仍在采集中。</p></div>`;}
function routeToneClass(label){
 const s=String(label||'').trim();
 if(!s)return 'is-empty';
 if(/CN2\s*GIA|CTGGIA|CTG\s*GIA|CMIN2|9929|CUII|IPLC|IEPL/i.test(s))return 'is-premium';
 if(/CN2|CUG|CTG|BGP/i.test(s))return 'is-quality';
 return 'is-std';
}
function carrierCell(n,carrier){
 if(n.status==='offline')return unknown('');
 if(!n.cn_enabled)return `<span class="uncollected" title="该机器未在延迟任务中启用全国三网检测">未启用</span>`;
 const fam=state.family.toLowerCase(), win=state.window==='晚高峰'?'peak':'all';
 const slot=n.network_summary?.cn?.[state.site]?.[carrier]?.[fam];
 if(!slot)return fam==='ipv6'&&nodeLacksIpv6(n)?noIpv6Cell():unknown();
 const d=slot[win];
 const ms=pickCnMs(slot,win), fr=d?.fail_rate;
 const routeBtn=slot.route_label?`<button type="button" class="live-route-tag ${routeToneClass(slot.route_label)}" data-jump-route="${n.id}|${liveEsc(state.site)}|${liveEsc(carrier)}|${fam}" title="查看 ${liveEsc(state.site+carrier)} ${fam.toUpperCase()} 回程路由详情">${liveEsc(slot.route_label)}</button>`:'';
 if(ms===null||ms===undefined)return `<div class="live-tri">${fam==='ipv6'&&nodeLacksIpv6(n)?noIpv6Cell():unknown()}${routeBtn}</div>`;
 const loss=typeof fr==='number'&&fr>=1;
 return `<div class="live-tri"><strong class="${loss?'is-loss':''}">${ms.toFixed(1)} ms</strong>${loss?`<small class="loss-note">失败 ${fr.toFixed(1)}%</small>`:''}${routeBtn}</div>`;
}
function intlSummaryCell(n){
 if(!state.intlEnabled)return '';
 if(n.status==='offline')return unknown('');
 const fam=state.family.toLowerCase(), intl=n.network_summary?.intl;
 if(!intl)return fam==='ipv6'&&nodeLacksIpv6(n)?noIpv6Cell():unknown();
 const entries=Object.entries(intl).map(([reg,fams])=>[reg,fams?.[fam]]).filter(([,v])=>v&&typeof v.median_ms==='number');
 if(!entries.length)return fam==='ipv6'&&nodeLacksIpv6(n)?noIpv6Cell():unknown();
 return `<div class="live-reading">${entries.slice(0,3).map(([r,v])=>`<strong>${liveEsc(r)} ${v.median_ms.toFixed(1)} ms</strong>`).join('')}</div>`;
}
function nodeCustomList(n){
 return Array.isArray(n?.network_summary?.custom)?n.network_summary.custom:[];
}
function hasAnyCnActive(){
 return state.cnDisplayPairs.length>0&&state.nodes.some(n=>n.cn_enabled);
}
function hasAnyCustomTasks(){
 return state.nodes.some(n=>nodeCustomList(n).length>0);
}
function activeHomeScopes(){
 const opts=[];
 if(hasAnyCnActive())opts.push('国内');
 if(state.intlEnabled)opts.push('国际');
 if(hasAnyCustomTasks())opts.push('自定义');
 return opts;
}
function customTaskColorMap(){
 const map=new Map(), seen=[];
 for(const n of state.nodes){
  for(const c of nodeCustomList(n)){
   if(map.has(c.target_id))continue;
   const name=c.name||'';
   const carRank=name.includes('电信')?0:name.includes('联通')?1:name.includes('移动')?2:3;
   map.set(c.target_id,0);
   seen.push({id:c.target_id,ord:c.sort_order||0,famRank:c.family==='ipv6'?1:0,carRank});
  }
 }
 seen.sort((a,b)=>a.ord-b.ord||a.famRank-b.famRank||a.carRank-b.carRank||a.id-b.id);
 seen.forEach((x,i)=>map.set(x.id,i%10));
 return map;
}
function customSummaryCell(n,colorMap){
 if(n.status==='offline')return unknown('');
 const list=nodeCustomList(n);
 if(!list.length)return '<span class="muted tiny">未分配</span>';
 const cmap=colorMap||customTaskColorMap();
 return `<div class="home-custom-pills">${list.map((c,i)=>{
  const ci=cmap.has(c.target_id)?cmap.get(c.target_id):i%10;
  const ms=typeof c.last_ms==='number'?c.last_ms:c.median_ms;
  const hasFail=typeof c.fail_rate==='number';
  const loss=hasFail&&c.fail_rate>=1;
  const msTxt=typeof ms==='number'&&Number.isFinite(ms)?`${ms.toFixed(1)} ms`:(hasFail?'不可达':'待测');
  const lossTxt=loss?` <em>${c.fail_rate.toFixed(0)}%</em>`:'';
  return `<button type="button" class="home-custom-pill c${ci}${loss?' is-loss':''}" data-jump-custom="${n.id}" title="${liveEsc(`${c.name} · ${(c.protocol||'tcp').toUpperCase()} · ${(c.family||'ipv4').toUpperCase()} · 点击查看延迟曲线`)}"><i class="mon-sw sw-c${ci}" aria-hidden="true"></i><span>${liveEsc(c.name)}</span><b>${liveEsc(msTxt)}</b>${lossTxt}</button>`;
 }).join('')}</div>`;
}
const HOME_PROV_GROUPS=[
 ['华北',['北京','天津','河北','山西','内蒙古']],
 ['东北',['辽宁','吉林','黑龙江']],
 ['华东',['上海','江苏','浙江','安徽','福建','江西','山东']],
 ['华中',['河南','湖北','湖南']],
 ['华南',['广东','广西','海南']],
 ['西南',['重庆','四川','贵州','云南','西藏']],
 ['西北',['陕西','甘肃','青海','宁夏','新疆']],
];
function shortCpuSpec(n){
 const h=n.hardware;
 let model=h?.cpu_model?String(h.cpu_model):'';
 if(model){
  model=model
   .replace(/\(R\)|\(TM\)|CPU|Processor|@\s*[\d.]+\s*[GM]Hz|\b\d+-Core\b|\bIntel\b|\bAMD\b/gi,' ')
   .replace(/\s+/g,' ')
   .trim();
 }
 const cores=h?.vcpu?`${h.vcpu}C`:'';
 if(model&&cores)return `${model} · ${cores}`;
 if(model)return model;
 if(cores)return cores;
 const raw=typeof n.specs==='string'?n.specs.split('·')[0].trim():'';
 return raw||'—';
}
function shortCapBytes(val){
 if(val===null||val===undefined||!Number.isFinite(val)||val<=0)return '—';
 const gib=val/1073741824;
 if(gib>=1024)return `${(gib/1024).toFixed(1)} TiB`;
 return `${gib>=20?Math.round(gib):gib.toFixed(1)} GiB`;
}
function liveExpiryInfo(raw){
 const s=typeof raw==='string'?raw.trim():'';
 if(!s)return null;
 if(s==='permanent')return {label:'长期',cls:'is-perm',full:'长期 / 永久有效'};
 const m=s.match(/^(\d{4})-(\d{2})-(\d{2})$/);
 if(!m)return null;
 const target=new Date(Number(m[1]),Number(m[2])-1,Number(m[3]));
 const now=new Date(), today=new Date(now.getFullYear(),now.getMonth(),now.getDate());
 const days=Math.round((target.getTime()-today.getTime())/86400000);
 if(days<0)return {label:`已过期 ${Math.abs(days)} 天`,cls:'is-over',full:`${s}（已过期 ${Math.abs(days)} 天）`};
 if(days===0)return {label:'今日到期',cls:'is-soon',full:`${s}（今日到期）`};
 if(days<=7)return {label:`剩 ${days} 天`,cls:'is-soon',full:`${s}（剩 ${days} 天）`};
 return {label:`剩 ${days} 天`,cls:'',full:`${s}（剩 ${days} 天）`};
}
function expiryPillHtml(n){
 const exp=liveExpiryInfo(n.expires_at);
 return exp?`<span class="live-exp-pill ${exp.cls}" title="${liveEsc(exp.full)}">${liveEsc(exp.label)}</span>`:'';
}
function shortMemSpec(n){
 const b=n.hardware?.memory_bytes??n.metrics?.memory_total_bytes;
 if(b)return shortCapBytes(b);
 const m=typeof n.specs==='string'&&n.specs.match(/[\d.]+\s*[GM]i?B\s*RAM/i);
 return m?m[0].replace(/\s*RAM/i,''):'—';
}
function shortDiskSpec(n){
 const b=n.hardware?.root_disk_bytes??n.metrics?.root_disk_total_bytes;
 if(b)return shortCapBytes(b);
 const m=typeof n.specs==='string'&&n.specs.match(/[\d.]+\s*[GM]i?B\s*(?:root|SSD|NVMe|HDD)?/i);
 return m?m[0].replace(/\s*root/i,''):'—';
}
function sortTh(label,key){
 const on=state.sort===key;
 const arrow=on?(state.sortDir==='desc'?'↓':'↑'):'⇅';
 return `<th><button type="button" class="th-sort ${on?'on':''}" data-th-sort="${key}" title="点击排序（升序 / 降序 / 恢复默认）">${liveEsc(label)}<span aria-hidden="true">${arrow}</span></button></th>`;
}
function formatCardMs(ms){
 if(typeof ms!=='number'||!Number.isFinite(ms))return '—';
 return ms<10?ms.toFixed(1):String(Math.round(ms));
}
function formatCardLoss(fr){
 if(typeof fr!=='number'||!Number.isFinite(fr))return '';
 if(fr===0)return '0%';
 return fr<10?`${fr.toFixed(1)}%`:`${Math.round(fr)}%`;
}
function cardSparkSvg(points,isLoss){
 const vals=Array.isArray(points)?points.filter(v=>typeof v==='number'&&Number.isFinite(v)):[];
 const w=112, h=28;
 if(vals.length<2){
  return `<svg class="lc-spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-hidden="true"><path class="lc-spark-flat" d="M2 18 H${w-2}"/></svg>`;
 }
 const lo=Math.min(...vals), hi=Math.max(...vals), span=Math.max(4,hi-lo);
 const padY=4, innerH=h-padY*2;
 const pts=vals.map((v,i)=>{
  const x=(2+i/(vals.length-1)*(w-4)).toFixed(1);
  const y=(h-padY-(v-lo)/span*innerH).toFixed(1);
  return `${x},${y}`;
 });
 const firstX=pts[0].split(',')[0], lastX=pts[pts.length-1].split(',')[0];
 const areaPts=`${firstX},${h-1} ${pts.join(' ')} ${lastX},${h-1}`;
 const cls=isLoss?' is-loss':'';
 return `<svg class="lc-spark" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-hidden="true"><polygon class="lc-spark-area${cls}" points="${areaPts}"/><polyline class="lc-spark-line${cls}" points="${pts.join(' ')}"/></svg>`;
}
function formatCardPriceHtml(raw){
 const s=liveText(raw);
 if(s==='—'||/^(?:免费|free)$/i.test(s))return `<strong>${liveEsc(s)}</strong>`;
 const m=s.match(/^(.+?)\s*(\/\s*\S+|一次性|永久|买断|月付|年付|季付)$/);
 if(m)return `<strong>${liveEsc(m[1].trim())}</strong><small>${liveEsc(m[2].trim())}</small>`;
 return `<strong>${liveEsc(s)}</strong>`;
}
function cardCnBody(n){
 if(!n.cn_enabled)return `<div class="lc-empty-box">未启用全国三网检测</div>`;
 const fam=state.family.toLowerCase(), win=state.window==='晚高峰'?'peak':'all';
 const pairs=state.tempSite
  ?['电信','联通','移动'].map(c=>({name:`${state.tempSite}${c}`,region:state.tempSite,carrier:c}))
  :state.cnDisplayPairs.slice(0,3);
 if(!pairs.length)return '';
 if(fam==='ipv6'&&nodeLacksIpv6(n)){
  return `<div class="lc-empty-box is-nov6"><span>该节点无公网 IPv6（纯 IPv4）</span><button type="button" class="nov6-switch-btn" data-switch-global-v4>切回 IPv4</button></div>`;
 }
 const multiProv=new Set(pairs.map(p=>p.region)).size>1||(!state.tempSite&&state.cnDisplayPairs.length!==3);
 let anyLoss=false, hasSiteData=false;
 const boxes=pairs.map(pair=>{
  const pReg=pair.region, c=pair.carrier;
  const label=multiProv?`${pReg}${c}`:c;
  const slot=n.network_summary?.cn?.[pReg]?.[c]?.[fam];
  const d=slot?.[win];
  const ms=pickCnMs(slot,win);
  if(ms!==null)hasSiteData=true;
  const med=typeof d?.median_ms==='number'&&Number.isFinite(d.median_ms)?d.median_ms:null;
  const fr=typeof d?.fail_rate==='number'&&Number.isFinite(d.fail_rate)?d.fail_rate:null;
  const loss=fr!==null&&fr>=1;
  if(loss)anyLoss=true;
  const lossTxt=formatCardLoss(fr);
  const medExtra=(win==='all'&&med!==null&&ms!==null&&Math.abs(med-ms)>=0.1)?` · 24h中位 ${med.toFixed(1)} ms`:'';
  const titleTxt=ms!==null?`${pReg}${c} ${fam.toUpperCase()}：${ms.toFixed(1)} ms${medExtra}${lossTxt?` · 丢包 ${lossTxt}`:''}`:`${pReg}${c} 暂无采样`;
  const rLabel=slot?.route_label||'';
  const rHtml=rLabel
   ?`<button type="button" class="lc-route-pill ${routeToneClass(rLabel)}" data-jump-route="${n.id}|${liveEsc(pReg)}|${liveEsc(c)}|${fam}" title="查看 ${liveEsc(pReg+c)} ${fam.toUpperCase()} 回程路由">${liveEsc(rLabel)}</button>`
   :`<span class="lc-route-pill is-empty">待测</span>`;
  return `<div class="lc-tri-box${loss?' is-loss':''}" title="${liveEsc(titleTxt)}"><div class="lc-tri-top"><span>${liveEsc(label)}</span><em class="lc-tri-loss${loss?' is-loss':''}">${liveEsc(lossTxt||'—')}</em></div><div class="lc-tri-val${loss?' is-loss':''}${ms===null?' is-na':''}">${liveEsc(formatCardMs(ms))}</div>${cardSparkSvg(slot?.spark,loss)}<div class="lc-tri-route">${rHtml}</div></div>`;
 }).join('');
 const fastNote=(!state.tempSite&&hasSiteData&&Number(n.cn_probe_interval)>0&&Number(n.cn_probe_interval)<60)?` · ${n.cn_probe_interval}s 实时`:'';
 const siteLegend=state.tempSite||(!multiProv?pairs[0].region:'已选三网');
 const legend=`ms · ${siteLegend}${fastNote}${anyLoss?' · 标色 = 丢包 ≥ 1%':''}`;
 return `<div class="lc-tri-grid is-c${Math.min(3,pairs.length)}">${boxes}</div><div class="lc-tri-legend">${liveEsc(legend)}</div>`;
}
function cardIntlBody(n){
 const fam=state.family.toLowerCase(), intl=n.network_summary?.intl;
 const entries=intl?Object.entries(intl).map(([reg,fams])=>[reg,fams?.[fam]]).filter(([,v])=>v&&typeof v.median_ms==='number'):[];
 if(!entries.length){
  if(fam==='ipv6'&&nodeLacksIpv6(n))return `<div class="lc-empty-box is-nov6"><span>该节点无公网 IPv6（纯 IPv4）</span><button type="button" class="nov6-switch-btn" data-switch-global-v4>切回 IPv4</button></div>`;
  return `<div class="lc-empty-box">暂无 ${fam.toUpperCase()} 国际延迟样本</div>`;
 }
 let anyLoss=false;
 const boxes=entries.slice(0,3).map(([reg,v])=>{
  const fr=typeof v.fail_rate==='number'?v.fail_rate:null;
  const loss=fr!==null&&fr>=1;
  if(loss)anyLoss=true;
  return `<div class="lc-tri-box${loss?' is-loss':''}"><div class="lc-tri-top"><span>${liveEsc(reg)}</span><em class="lc-tri-loss${loss?' is-loss':''}">${liveEsc(formatCardLoss(fr)||'—')}</em></div><div class="lc-tri-val${loss?' is-loss':''}">${liveEsc(formatCardMs(v.median_ms))}</div><div class="lc-tri-route"><span class="lc-route-pill is-std">${fam.toUpperCase()}</span></div></div>`;
 }).join('');
 return `<div class="lc-tri-grid">${boxes}</div><div class="lc-tri-legend">ms · 国际${anyLoss?' · 标色 = 丢包 ≥ 1%':''}</div>`;
}
function cardCustomBody(n){
 const list=nodeCustomList(n);
 if(!list.length)return `<div class="lc-empty-box">暂未分配自定义延迟任务</div>`;
 let anyLoss=false;
 const boxes=list.slice(0,3).map(c=>{
  const ms=typeof c.last_ms==='number'?c.last_ms:(typeof c.median_ms==='number'?c.median_ms:null);
  const fr=typeof c.fail_rate==='number'?c.fail_rate:null;
  const loss=fr!==null&&fr>=1;
  if(loss)anyLoss=true;
  const valTxt=ms!==null?formatCardMs(ms):(fr!==null?'不可达':'—');
  return `<button type="button" class="lc-tri-box is-btn${loss?' is-loss':''}" data-jump-custom="${n.id}" title="${liveEsc(`${c.name} · ${(c.protocol||'tcp').toUpperCase()} · 点击查看曲线`)}"><div class="lc-tri-top"><span class="lc-ct-name">${liveEsc(c.name)}</span><em class="lc-tri-loss${loss?' is-loss':''}">${liveEsc(formatCardLoss(fr)||'—')}</em></div><div class="lc-tri-val${loss?' is-loss':''}${ms===null?' is-na':''}${ms===null&&fr!==null?' is-fail':''}">${liveEsc(valTxt)}</div>${cardSparkSvg(c.spark,loss)}<div class="lc-tri-route"><span class="lc-route-pill is-std">${liveEsc((c.protocol||'tcp').toUpperCase())}</span></div></button>`;
 }).join('');
 const moreNote=list.length>3?` · 共 ${list.length} 项`:'';
 return `<div class="lc-tri-grid is-c${Math.min(3,list.length)}">${boxes}</div><div class="lc-tri-legend">ms · 自定义任务${moreNote}${anyLoss?' · 标色 = 丢包 ≥ 1%':''}</div>`;
}
const cardBody=n=>n.status==='offline'?'<div class="lc-empty-box">恢复上报后显示延迟</div>':state.scope==='自定义'?cardCustomBody(n):state.scope==='国际'?cardIntlBody(n):cardCnBody(n);
function renderNodeCard(n,idx,total,gripHtml){
 const hwSpec=`${shortCpuSpec(n)} · ${shortMemSpec(n)} · ${shortDiskSpec(n)}`;
 const scopeOpts=activeHomeScopes();
 const bodyHtml=!scopeOpts.length?'':cardBody(n);
 const bodyWrap=bodyHtml?`<div class="lc-body">${bodyHtml}</div>`:'';
 const blkHtml=blockPillsHtml(n,true);
 const fallbackTag=n.group_name?`<span class="lc-meta-pill">${liveEsc(n.group_name)}</span>`:(n.provider?`<span class="lc-meta-pill">${liveEsc(n.provider)}</span>`:'');
 return `<article class="lu-node-card lc-card" data-row-id="${n.id}"><div class="lc-head"><a class="lc-title-link" href="${nodeHref(n)}"><i class="lc-st-dot is-${liveEsc(n.status)}" title="${liveEsc(statusLabel(n))}" aria-hidden="true"></i>${flag(n)}<strong class="lc-name">${liveEsc(n.name)}</strong><span class="lc-sep" aria-hidden="true">|</span><span class="lc-sub">${liveEsc(displayLocation(n))}</span></a>${offlineTag(n)}<div class="lc-head-ops">${gripHtml}${pick(n)}</div></div>${bodyWrap}<div class="lc-meta-block"><div class="lc-price-row"><div class="lc-price-main"><span class="lc-price">${formatCardPriceHtml(n.price)}</span></div></div><p class="lc-hw-line" title="${liveEsc(hwSpec)}">${liveEsc(hwSpec)}</p></div><div class="lc-foot"><div class="lc-foot-left">${blkHtml||fallbackTag}</div><a class="lc-detail-link" href="${nodeHref(n)}">详情 ›</a></div></article>`;
}
function listRows(rows){
 if(!rows.length)return empty(state.loading?'正在读取机器…':state.error?'节点读取未完成':state.nodes.length?'没有匹配的节点':'暂未发布机器');
 const grip=(n,idx,total)=>state.sort==='manual'?`<span class="live-sort-ctl"><button class="sort-grip" type="button" draggable="true" data-drag-id="${n.id}" aria-label="拖动排序 ${liveEsc(n.name)}；方向键也可移动" title="按住拖动">⠿</button><span class="live-mv-btns"><button type="button" class="live-mv-btn" data-live-move="up" data-live-move-id="${n.id}" ${idx===0?'disabled':''} aria-label="上移 ${liveEsc(n.name)}" title="上移">↑</button><button type="button" class="live-mv-btn" data-live-move="down" data-live-move-id="${n.id}" ${idx===total-1?'disabled':''} aria-label="下移 ${liveEsc(n.name)}" title="下移">↓</button></span></span>`:'';
 if(state.view==='card'){
  return `<div class="lu-card-grid lc-card-grid ${state.sort==='manual'?'sort-card-stack':''}">${rows.map((n,i)=>renderNodeCard(n,i,rows.length,grip(n,i,rows.length))).join('')}</div>`;
 }
 const scopeOpts=activeHomeScopes();
 const hasLatencyCols=scopeOpts.length>0;
 const showCnCols=hasLatencyCols&&state.scope==='国内'&&Boolean(state.site);
 const netHeads=!hasLatencyCols
  ?''
  :(state.scope==='国内'
   ?(showCnCols?`${sortTh('电信','ct')}${sortTh('联通','cu')}${sortTh('移动','cm')}`:'')
   :state.scope==='自定义'
   ?`<th>自定义延迟任务</th>`
   :`<th>国际延迟</th>`);
 return `<div class="lu-table"><div class="live-scroll scrollx"><table class="tbl live-table"><thead><tr>${sortTh('商家 / 机型','name')}${sortTh('地区','location')}${netHeads}${sortTh('价格','price')}<th>CPU</th><th>内存</th><th>硬盘</th><th>操作</th></tr></thead><tbody>${rows.map((n,i)=>{
  const latCells=!hasLatencyCols
   ?''
   :(state.scope==='国内'
    ?(showCnCols?`<td data-lat-cell="ct">${carrierCell(n,'电信')}</td><td data-lat-cell="cu">${carrierCell(n,'联通')}</td><td data-lat-cell="cm">${carrierCell(n,'移动')}</td>`:'')
    :state.scope==='自定义'
    ?`<td class="live-custom-td" data-lat-cell="custom">${customSummaryCell(n)}</td>`
    :`<td data-lat-cell="intl">${intlSummaryCell(n)}</td>`);
  return `<tr data-row-id="${n.id}"><td><div class="lu-node-cell">${linkNode(n)}${offlineTag(n)}${blockPillsHtml(n,true)}</div></td><td><span class="lu-place">${liveEsc(displayLocation(n))}</span></td>${latCells}<td class="lu-price"><div class="lu-price-cell"><span>${liveEsc(liveText(n.price))}</span></div></td><td class="live-hw-cpu">${liveEsc(shortCpuSpec(n))}</td><td class="live-hw-num">${liveEsc(shortMemSpec(n))}</td><td class="live-hw-num">${liveEsc(shortDiskSpec(n))}</td><td><div class="lu-row-actions">${grip(n,i,rows.length)}${pick(n)}</div></td></tr>`;
 }).join('')}</tbody></table></div></div>`;
}
function quickSites(){
 const qs=state.cnDisplayProvinces.slice(0,4);
 const active=state.site;
 const isExtra=Boolean(active)&&!qs.includes(active);
 const resetTop=state.tempSite
  ?`<div class="spd-pop-top"><button type="button" class="ov-pg-btn spd-all-btn" data-home-pick-prov="">${state.cnDisplayProvinces.length?'★ 恢复后台默认展示':'× 收起临时省份'}</button></div>`
  :'';
 const pop=state.openMenu==='prov'?`<div class="ov-prov-pop home-prov-pop" role="dialog" aria-label="选择观测省份">${resetTop}${HOME_PROV_GROUPS.map(([g,list])=>`<div class="ov-pg-title">${g}</div><div class="ov-pg-grid">${list.map(p=>`<button type="button" class="ov-pg-btn ${p===active?'on':''}" data-home-pick-prov="${p}">${p}</button>`).join('')}</div>`).join('')}</div>`:'';
 const moreLabel=isExtra?`📍 ${active}`:(qs.length?'全部省份':'📍 选择省份');
 return `<div class="seg tight home-prov-seg" role="group" aria-label="观测省份">${qs.map(p=>`<button type="button" data-quick-site="${p}" class="${active===p?'on':''}" aria-pressed="${active===p}">${p}</button>`).join('')}<div class="home-dd-wrap"><button type="button" class="home-prov-more ${isExtra?'on':''} ${state.openMenu==='prov'?'is-open':''}" data-toggle-menu="prov" aria-expanded="${state.openMenu==='prov'}">${liveEsc(moreLabel)} <span aria-hidden="true">▾</span></button>${pop}</div></div>`;
}
const LIVE_SORT_LABELS={default:'默认排序',best:'最低延迟',ct:'电信延迟',cu:'联通延迟',cm:'移动延迟',name:'名称',location:'地区',price:'价格',manual:'手动排序'};
const SERVER_SORT_BY_LABELS={group_region:'分组/地区',name:'名称',status:'在线状态',price:'价格',expires_at:'默认',created:'新增时间'};
function serverSortBadgeText(){
 const s=state.serverSort||{};
 if(s.mode==='manual')return '后台手动';
 return '后台·'+(SERVER_SORT_BY_LABELS[s.by]||'分组/地区');
}
function sortMenuHtml(){
 const cnActive=hasAnyCnActive();
 if(!cnActive&&['best','ct','cu','cm'].includes(state.sort))state.sort='default';
 const autoSorts=cnActive
  ?[['best','最低延迟'],['ct','电信'],['cu','联通'],['cm','移动'],['name','名称'],['location','地区'],['price','价格']]
  :[['name','名称'],['location','地区'],['price','价格']];
 const isDefault=state.sort==='default', isManual=state.sort==='manual', isAuto=!isDefault&&!isManual;
 const btnText=isDefault?'默认排序':isManual?'手动排序':`${LIVE_SORT_LABELS[state.sort]||'自动排序'} ${state.sortDir==='desc'?'↓':'↑'}`;
 const pop=state.openMenu==='sort'
  ?`<div class="home-pop sort-pop" role="dialog" aria-label="排序方式"><div class="hp-sec"><div class="hp-head"><span>同步后台默认</span><span class="hp-meta-tag">${liveEsc(serverSortBadgeText())}</span></div><button type="button" class="hp-row ${isDefault?'on':''}" data-pick-sort="default"><span>跟随默认顺序</span>${isDefault?'<b>✓</b>':''}</button></div><div class="hp-sec"><div class="hp-head"><span>自动排序</span><button type="button" class="hp-dir-btn" data-toggle-sort-dir title="切换升序 / 降序">${state.sortDir==='desc'?'↓ 降序':'↑ 升序'}</button></div><div class="hp-chips">${autoSorts.map(([k,l])=>`<button type="button" class="hp-chip ${state.sort===k?'on':''}" data-pick-sort="${k}">${l}</button>`).join('')}</div></div><div class="hp-sec"><div class="hp-head"><span>手动排序</span>${isManual?'<button type="button" class="hp-reset" data-reset-manual>恢复默认</button>':''}</div><button type="button" class="hp-row ${isManual?'on':''}" data-pick-sort="manual"><span>⠿ 手动拖拽排序（本机）</span>${isManual?'<b>✓</b>':''}</button></div></div>`:'';
 return `<div class="home-dd-wrap"><button type="button" class="home-ctl-btn ${!isDefault?'has-active':''} ${state.openMenu==='sort'?'is-open':''}" data-toggle-menu="sort" aria-expanded="${state.openMenu==='sort'}"><span aria-hidden="true">${isManual?'⠿':'⇅'}</span> ${liveEsc(btnText)} <span aria-hidden="true">▾</span></button>${pop}</div>`;
}
function filterMenuHtml(countries,groups,cities){
 const activeCount=(state.location?1:0)+(state.group?1:0);
 const pop=state.openMenu==='filter'
  ?`<div class="home-pop flt-pop" role="dialog" aria-label="按分组与国家筛选">${groups.length?`<div class="hp-sec"><div class="hp-head"><span>分组</span>${state.group?'<button type="button" class="hp-reset" data-pick-group="">重置</button>':''}</div><div class="hp-chips"><button type="button" class="hp-chip ${!state.group?'on':''}" data-pick-group="">全部分组</button>${groups.map(g=>`<button type="button" class="hp-chip ${state.group===g.name?'on':''}" data-pick-group="${liveEsc(g.name)}">${liveEsc(g.name)} <em>${g.count}</em></button>`).join('')}</div></div>`:''}<div class="hp-sec"><div class="hp-head"><span>国家 / 地区</span>${state.location?'<button type="button" class="hp-reset" data-pick-location="">重置</button>':''}</div><div class="hp-chips"><button type="button" class="hp-chip ${!state.location?'on':''}" data-pick-location="">全部国家</button>${countries.map(c=>`<button type="button" class="hp-chip ${state.location===c.key?'on':''}" data-pick-location="${liveEsc(c.key)}">${liveEsc(c.label)} <em>${c.count}</em></button>`).join('')}</div></div>${cities.length?`<div class="hp-sec"><div class="hp-head"><span>机房地点</span></div><div class="hp-chips">${cities.map(([k,l])=>`<button type="button" class="hp-chip ${state.location===k?'on':''}" data-pick-location="${liveEsc(k)}">${liveEsc(l)}</button>`).join('')}</div></div>`:''}</div>`:'';
 return `<div class="home-dd-wrap"><button type="button" class="home-ctl-btn ${activeCount?'has-active':''} ${state.openMenu==='filter'?'is-open':''}" data-toggle-menu="filter" aria-expanded="${state.openMenu==='filter'}"><span aria-hidden="true">⊞</span> 筛选${activeCount?` <em>${activeCount}</em>`:''}</button>${pop}</div>`;
}
function quickTaxonomyBar(countries,groups){
 if(!countries.length&&!groups.length)return '';
 const countryLabels=new Set(countries.map(c=>c.label));
 const extraGroups=groups.filter(g=>!countryLabels.has(g.name));
 const allActive=!state.location&&!state.group;
 return `<div class="live-quick-bar" aria-label="按国家与分组快速筛选"><button type="button" class="lqb-chip ${allActive?'on':''}" data-clear-tax><span>全部</span><small>${state.nodes.length}</small></button>${countries.map(c=>`<button type="button" class="lqb-chip ${state.location===c.key?'on':''}" data-pick-country="${liveEsc(c.key)}">${flag(c.sample)}<span>${liveEsc(c.label)}</span><small>${c.count}</small></button>`).join('')}${extraGroups.length?`<span class="lqb-sep" aria-hidden="true"></span>${extraGroups.map(g=>`<button type="button" class="lqb-chip is-grp ${state.group===g.name?'on':''}" data-pick-group="${liveEsc(g.name)}"><span>${liveEsc(g.name)}</span><small>${g.count}</small></button>`).join('')}`:''}</div>`;
}
function viewMenuHtml(){
 const pop=state.openMenu==='view'
  ?`<div class="home-pop view-pop" role="menu" aria-label="切换视图"><button type="button" class="hp-row ${state.view==='table'?'on':''}" data-pick-view="table"><span>▤ 表格视图</span>${state.view==='table'?'<b>✓</b>':''}</button><button type="button" class="hp-row ${state.view==='card'?'on':''}" data-pick-view="card"><span>◫ 卡片视图</span>${state.view==='card'?'<b>✓</b>':''}</button></div>`:'';
 return `<div class="home-dd-wrap"><button type="button" class="home-ctl-btn ${state.openMenu==='view'?'is-open':''}" data-toggle-menu="view" aria-expanded="${state.openMenu==='view'}"><span aria-hidden="true">${state.view==='table'?'▤':'◫'}</span> ${state.view==='table'?'表格':'卡片'} <span aria-hidden="true">▾</span></button>${pop}</div>`;
}
// Summary windows are available for domestic carriers only. For other routes
// use a live peak sample (20:00–01:00 UTC+8), never an all-day aggregate.
// The fastest sample for the chosen vantage point, with the carrier, region or task it came from.
function bestProbe(n){
 const fam=state.family.toLowerCase(), peak=state.window==='晚高峰';
 const summary=n.network_summary, live=n.last_live_latency;
 let best=Infinity, via='';
 function sample(slot,pulse,label){
  if(!slot&&!pulse)return;
  const hour=(Math.floor(pulse?.at/3600)+8)%24;
  const current=pulse&&(!peak||hour>=20||hour<1)&&(!slot?.last_at||pulse.at>=slot.last_at);
  const ms=current&&pulse.status&&pulse.status!=='ok'?null:
   (current?pulse.last_ms:null)??slot?.last_ms??slot?.median_ms;
  const rate=(current?pulse.loss:null)??slot?.fail_rate;
  if(Number.isFinite(ms)&&ms>=0&&rate!==100&&ms<best){best=ms;via=label;}
 }
 if(state.scope==='国内'){
  if(!n.cn_enabled||!state.site)return {ms:best,via};
  const site=summary?.cn?.[state.site], pulses=live?.cn?.[state.site];
  for(const carrier of ['电信','联通','移动']){
   const slot=site?.[carrier]?.[fam];
   if(peak)sample(slot?.peak,undefined,carrier);
   else sample(slot?.all,pulses?.[carrier]?.[fam],carrier);
  }
 }else if(state.scope==='国际'){
  const regions=new Set([...Object.keys(summary?.intl||{}),...Object.keys(live?.intl||{})]);
  for(const reg of regions)sample(peak?null:summary?.intl?.[reg]?.[fam],live?.intl?.[reg]?.[fam],reg);
 }else{
  for(const task of nodeCustomList(n))sample(peak?null:task,live?.custom?.[task.target_id],task.name||'自定义目标');
 }
 return {ms:best,via};
}
const bestProbeLatency=n=>bestProbe(n).ms;
function probeHead(){
 const b=state.siteBrand;
 return `<header class="probe-head"><div class="gr-head"${b.deck_enabled?'':' hidden'}><h1>${liveEsc(b.deck_title)}</h1><p>${liveEsc(brandLine(b))}</p></div><div class="probe-filters" id="probe-filters"></div></header>`;
}
function probePanel(){
 return `<section class="gr" aria-label="节点概况">
  <div class="gr-main">
   <div class="gr-top"><a class="gr-fast" id="probe-fastest"></a><dl class="gr-rate" id="gr-rate"></dl></div>
   <div class="gr-map">${globeMarkup()}</div>
   <p class="gr-foot" id="gr-count"></p>
  </div>
  <div class="gr-status" id="gr-state" aria-live="polite"></div>
 </section>`;
}
const brandLine=b=>[b.deck_tag1,b.deck_tag2,b.deck_bubble].filter(Boolean).join(' · ');
let probeFastPlace='';
const placeLatency=new Map();
function probeIssues(){
 const fam=state.family.toLowerCase(), win=state.window==='晚高峰'?'peak':'all', out=[];
 for(const n of state.nodes){
  if(n.status==='offline'){out.push({n,bad:true,text:offlineLabel(n)});continue;}
  if(n.status!=='online'){out.push({n,bad:false,text:statusLabel(n)});continue;}
  if(state.scope!=='国内'||!n.cn_enabled||!state.site)continue;
  let worst=0,via='';
  for(const c of ['电信','联通','移动']){
   const fr=n.network_summary?.cn?.[state.site]?.[c]?.[fam]?.[win]?.fail_rate;
   if(typeof fr==='number'&&fr>worst){worst=fr;via=c;}
  }
  if(worst>=2)out.push({n,bad:worst>=10,text:`${via}失败 ${Math.round(worst)}%`});
 }
 return out.sort((a,b)=>b.bad-a.bad);
}
function onlineRing(on,off,wait){
 // One ring per state, each arc ending in a round cap with a gap before the next.
 const total=on+off+wait, r=42, C=2*Math.PI*r, parts=[[on,'is-on'],[off,'is-off'],[wait,'is-wait']].filter(([v])=>v>0);
 let arcs='';
 if(parts.length===1)arcs=`<circle class="${parts[0][1]}" cx="50" cy="50" r="${r}"/>`;
 else{
  const gap=13;let at=0;
  for(const [v,cls] of parts){
   const len=Math.max(.01,C*v/total-gap);
   arcs+=`<circle class="${cls}" cx="50" cy="50" r="${r}" stroke-dasharray="${len.toFixed(2)} ${(C-len).toFixed(2)}" stroke-dashoffset="${(-at-gap/2).toFixed(2)}" transform="rotate(-90 50 50)"/>`;
   at+=C*v/total;
  }
 }
 return `<svg class="gr-ring" viewBox="0 0 100 100" aria-hidden="true"><circle class="is-track" cx="50" cy="50" r="${r}"/>${arcs}</svg>`;
}
function probeStateHtml(){
 const total=state.nodes.length, title='<h2 class="gr-title">在线状态</h2>';
 if(!total)return title+`<p class="gr-note">${state.error?'暂时读不到数据':state.loading?'正在读取…':'还没有发布的机器'}</p>`;
 const online=state.nodes.filter(n=>n.status==='online').length, off=state.nodes.filter(n=>n.status==='offline').length, wait=total-online-off;
 const legend=[['is-on','在线',online],['is-off','离线',off],...(wait?[['is-wait','等待',wait]]:[])]
  .map(([c,l,v])=>`<li class="${c}"><i></i><span>${l}</span><b>${v} 台</b></li>`).join('');
 const ring=`<div class="gr-ring-row"><div class="gr-donut">${onlineRing(online,off,wait)}<p class="gr-big"><b>${online}<i>/${total}</i></b><span>台在线</span></p></div><ul class="gr-legend">${legend}</ul></div>`;
 const issues=probeIssues();
 if(!issues.length)return title+ring+'<p class="gr-note is-ok"><i></i>一切正常</p>';
 const max=3, shown=issues.slice(0,issues.length>max?max-1:max), more=issues.length-shown.length;
 return title+ring+'<ul class="gr-list">'+shown.map(i=>`<li${i.bad?'':' class="is-warn"'}><a href="${nodeHref(i.n)}"><i></i><span>${liveEsc(i.n.name)}</span><em>${liveEsc(i.text)}</em></a></li>`).join('')+(more?`<li class="more">另有 ${more} 项需要留意</li>`:'')+'</ul>';
}
function clusterRates(){
 let tx=0,rx=0,has=false;
 for(const n of state.nodes){
  const m=n.status==='online'?n.metrics:null;
  if(!m)continue;
  if(Number.isFinite(m.tx_bytes_per_second)){tx+=m.tx_bytes_per_second;has=true;}
  if(Number.isFinite(m.rx_bytes_per_second)){rx+=m.rx_bytes_per_second;has=true;}
 }
 return has?{tx,rx}:null;
}
function patchProbePanel(){
 let fastest=null, best=Infinity, via='';
 // Same machines as the list below, so the line answers for what is on screen.
 for(const n of matchingNodes(state.q,state.location,state.group,state.status)){
  if(n.status!=='online')continue;
  const r=bestProbe(n);
  if(r.ms<best||(r.ms===best&&fastest&&n.id<fastest.id)){best=r.ms;via=r.via;fastest=n;}
 }
 placeLatency.clear();
 for(const n of state.nodes){
  if(n.status!=='online')continue;
  const key=nodeMapKey(n), ms=bestProbe(n).ms;
  if(key&&Number.isFinite(ms)&&!(placeLatency.get(key)<=ms))placeLatency.set(key,ms);
 }
 probeFastPlace=fastest?nodeMapKey(fastest):'';
 patchProbeFastest(fastest,best,via);
 const page=document.querySelector('.probe-page'), panel=page?.querySelector('.gr');
 if(!panel)return;
 function write(selector,text){
  const el=page.querySelector(selector);
  if(el&&el.textContent!==text)el.textContent=text;
 }
 function html(el,next){if(el&&el.dataset.sig!==next){el.dataset.sig=next;el.innerHTML=next;}}
 const b=state.siteBrand;
 page.querySelector('.gr-head').hidden=!b.deck_enabled;
 write('.gr-head h1',b.deck_title);
 write('.gr-head p',brandLine(b));
 panel.classList.toggle('is-stale',Boolean(state.error&&state.updated));
 html(live$('gr-state'),probeStateHtml());
 write('#gr-count',state.nodes.length?`${state.nodes.length} 台 · ${publishedCountries().length} 国 ${publishedPlaces().length} 地`:'');
 const r=clusterRates();
 html(live$('gr-rate'),r?`<div><dt>↑ 上行</dt><dd>${liveEsc(shortRate(r.tx))}</dd></div><div><dt>↓ 下行</dt><dd>${liveEsc(shortRate(r.rx))}</dd></div>`:'');
}
function patchProbeFastest(fastest,best,via){
 const link=live$('probe-fastest');
 if(!link)return;
 const lead=state.scope==='国内'?state.site+via:'到'+via;
 const html=fastest
  ?`<span>${liveEsc(lead)}最快</span><em>${Math.round(best)}<small> ms</small></em><b>${liveEsc(fastest.name)}</b>`
  :'<span>暂无测速数据</span>';
 if(link.dataset.sig!==html){link.dataset.sig=html;link.innerHTML=html;}
 if(fastest){
  if(link.hash!==nodeHref(fastest))link.href=nodeHref(fastest);
  link.removeAttribute('tabindex');
 }else{
  // Keep keyboard focus when the last measured node goes offline.
  if(document.activeElement===link)link.tabIndex=-1;
  link.removeAttribute('href');
 }
}

function renderProbePage(){
 // A membership change rebuilds only the directory; the panel and its map stay mounted.
 if(!live$('probe-directory')){
  live$('live-app').innerHTML=`<div class="lu-list-page probe-page">${probeHead()}${probePanel()}<div id="probe-directory"></div></div>`;
 }
 const cs=publishedPlaces(),countries=publishedCountries(),groups=publishedGroups(),rows=filtered();
 const cities=cs.filter(p=>p.level!=='country').map(p=>[p.key,p.label]);
 const scopeOpts=activeHomeScopes();
 if(scopeOpts.length&&!scopeOpts.includes(state.scope))state.scope=scopeOpts[0];
 // The measuring point drives the fastest readout, the map and the list, so it sits above all three.
 live$('probe-filters').innerHTML=scopeOpts.length?`<div class="lu-viewpoint"><span class="lu-small-label">测速点</span>${scopeOpts.length>1?seg('scope',scopeOpts):''}${state.scope==='国内'?quickSites():''}${state.scope!=='自定义'?`${seg('family',['IPv4','IPv6'])}${state.scope==='国内'?seg('window',['全天','晚高峰']):''}`:''}</div>`:'';
 live$('probe-directory').innerHTML=`<section class="card lu-directory"><div class="live-directory-head"><div class="lu-directory-heading"><div class="lu-dir-title"><h2>节点列表</h2><span id="live-count">显示 ${rows.length} 台</span><span class="muted tiny" id="live-updated">${state.updated?'更新于 '+liveEsc(state.updated.toLocaleTimeString()):'等待读取'}</span><button type="button" class="home-icon-btn" id="live-refresh" title="刷新列表" aria-label="刷新列表">↻</button></div><div class="home-head-ctls"><label class="lu-search"><span aria-hidden="true">⌕</span><input id="live-search" class="field" type="search" value="${liveEsc(state.q)}" placeholder="搜索商家、节点、国家、分组或规格" aria-label="搜索节点"></label>${sortMenuHtml()}${filterMenuHtml(countries,groups,cities)}${viewMenuHtml()}</div></div>${quickTaxonomyBar(countries,groups)}</div>${state.sort==='manual'?'<div class="live-drag-bar"><span>当前为个人手动排序（仅保存在本机）：拖动 <strong>⠿</strong> 或点击 <strong>↑ ↓</strong> 调整顺序。</span><button type="button" class="btn sm" data-reset-manual>恢复默认顺序</button></div>':''}<div id="live-list">${listRows(rows)}</div><div class="lu-list-foot">显示 ${rows.length} / ${state.nodes.length} 台已发布机器</div></section>${state.compare.length?`<div class="live-compare-dock"><b>已选 ${state.compare.length} / 5 台</b><button type="button" class="btn sm" id="clear-compare">清空</button><a class="btn pri" href="#compare">查看对比 →</a></div>`:''}`;
 patchProbePanel();
}
const tabs=['概览','规格','延迟','测速','国际','路由','BGP','IP 质量','性能'];
const kv=(k,v)=>`<div class="live-kv"><small>${k}</small><b>${liveEsc(v)}</b></div>`;
function metricsCard(n){const m=n.metrics||{};return card('资源监控',`<div class="live-kvs" data-live-metrics>${kv('CPU 使用率',percent(m.cpu_percent))}${kv('CPU steal',percent(m.cpu_steal_percent))}${kv('iowait',percent(m.cpu_iowait_percent))}${kv('内存',fraction(m.memory_used_bytes,m.memory_total_bytes))}${kv('根文件系统',fraction(m.root_disk_used_bytes,m.root_disk_total_bytes))}${kv('接收速率',bytes(m.rx_bytes_per_second,true))}${kv('发送速率',bytes(m.tx_bytes_per_second,true))}</div><p class="live-sample-note">${liveEsc(rowSample(n.metrics_at,n))}</p>`,'','live-metrics-card');}
function probeCard(n){return card('VPS → 管理站',`<div class="live-kvs" data-live-management-probe>${kv('IPv4 延迟',rtt(n.management_probe?.ipv4))}${kv('IPv6 延迟',rtt(n.management_probe?.ipv6))}</div><p class="live-sample-note">${liveEsc(rowSample(n.management_probe_at,n))}。测量方向仅为这台 VPS 到管理站；不计入三网、回程或组网。</p>`,'','live-probe-card');}
function inventoryCard(n){const h=n.hardware;return h?card('机器识别',`<div class="live-kvs">${kv('CPU 型号',liveText(h.cpu_model))}${kv('逻辑核心',h.vcpu??'未采集')}${kv('系统架构',liveText(h.arch))}${kv('内存总量',bytes(h.memory_bytes))}${kv('根文件系统容量',bytes(h.root_disk_bytes))}</div>`):card('机器识别',`<p class="muted">暂无 Agent 自动识别的机器规格。</p>`);}
const rangeDelta={live:3600,'4h':14400,'24h':86400,'7d':604800,'30d':2592000};
const historyStore=new Map();
let currentRange='live';
let loadChartModels=new Map();
let benchChartModels=new Map();
function fmtLoadAxis(ep,range){
 if(!Number.isFinite(ep))return '';
 const d=new Date(ep*1000), p=v=>String(v).padStart(2,'0');
 if(range==='7d'||range==='30d')return `${p(d.getMonth()+1)}/${p(d.getDate())}`;
 return `${p(d.getHours())}:${p(d.getMinutes())}`;
}
function fmtLoadTimeFull(ep){
 const d=new Date(ep*1000), p=v=>String(v).padStart(2,'0');
 return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}
function fmtCoverRange(start,end){
 const f=ep=>{const d=new Date(ep*1000),p=v=>String(v).padStart(2,'0');return `${p(d.getMonth()+1)}/${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;};
 return `${f(start)} - ${f(end)}`;
}
function buildLoadMiniCard(cfg,entry,range,node){
 const w=320,h=118,l=42,r=8,t=10,b=22,uw=w-l-r,uh=h-t-b;
 const end=entry?.end||Math.floor(Date.now()/1000), start=end-rangeDelta[range];
 const samples=Array.isArray(entry?.samples)?entry.samples:[];
 const fx=ep=>l+(ep-start)*uw/Math.max(1,end-start);
 const allPts=[];
 for(const ser of cfg.series){
  for(const p of samples){
   const v=nonnegative(ser.value(p)), at=p.metrics_at;
   if(v!==null&&at!==null&&at>=start&&at<=end)allPts.push(v);
  }
 }
 let lo=0, hi=100;
 if(cfg.unit==='%'){
  if(allPts.length){
   const mx=Math.max(...allPts), mn=Math.min(...allPts);
   if(cfg.tight&&mx-mn<15&&mx>10){
    const pad=Math.max(2,(mx-mn)*0.35);
    lo=Math.max(0,Math.floor(mn-pad)); hi=Math.min(100,Math.ceil(mx+pad));
   }else{
    hi=mx<=1?1:mx<=5?5:mx<=20?Math.ceil(mx*1.25/5)*5:mx<=50?Math.ceil(mx*1.2/10)*10:100;
   }
  }else hi=cfg.defaultHi||100;
 }else{
  const mx=allPts.length?Math.max(...allPts):1024;
  hi=Math.max(1024,mx*1.2);
 }
 const fy=v=>t+uh-(Math.max(lo,Math.min(hi,v))-lo)*uh/Math.max(1e-3,hi-lo);
 const gap=Math.max((entry?.step||300)*2.5,range==='live'?600:range==='4h'?900:1800);
 const defs=[], layers=[], modelSeries=[];
 cfg.series.forEach((ser,si)=>{
  const gid=`lg-${cfg.id}-${si}`;
  defs.push(`<linearGradient id="${gid}" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="${ser.color}" stop-opacity="0.22"/><stop offset="100%" stop-color="${ser.color}" stop-opacity="0.02"/></linearGradient>`);
  let run=[], lines=[], areas=[], dots=[], prev=null;
  const pts=[];
  const flush=()=>{
   if(run.length>1){
    const poly=run.map(q=>`${q[0].toFixed(1)},${q[1].toFixed(1)}`).join(' ');
    areas.push(`<polygon fill="url(#${gid})" points="${run[0][0].toFixed(1)},${(h-b).toFixed(1)} ${poly} ${run[run.length-1][0].toFixed(1)},${(h-b).toFixed(1)}"/>`);
    lines.push(`<polyline fill="none" stroke="${ser.color}" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round" points="${poly}"/>`);
   }else if(run.length===1){
    dots.push(`<circle cx="${run[0][0].toFixed(1)}" cy="${run[0][1].toFixed(1)}" r="2.6" fill="${ser.color}"/>`);
   }
   run=[];
  };
  for(const p of samples){
   const v=nonnegative(ser.value(p)), at=p.metrics_at;
   if(v===null||at===null||at<start||at>end){flush();prev=null;continue;}
   if(prev!==null&&(at-prev>gap||at<prev))flush();
   const x=fx(at), y=fy(v);
   run.push([x,y]); pts.push({at,v,x,y,raw:p}); prev=at;
  }
  flush();
  layers.push(areas.join('')+lines.join('')+dots.join(''));
  modelSeries.push({label:ser.label,color:ser.color,dotCls:ser.dotCls,unit:cfg.unit,fmt:ser.fmt,points:pts});
 });
 const fmtTick=v=>cfg.unit==='%'?`${hi<=2?v.toFixed(1):Math.round(v)}%`:(v<1?'0':v<1024?`${Math.round(v)}B`:v<1048576?`${Math.round(v/1024)}K`:`${(v/1048576).toFixed(1)}M`);
 const yTicks=[0,0.5,1].map(f=>{
  const v=lo+(hi-lo)*f, y=fy(v);
  return `<path class="load-grid-h" d="M${l} ${y.toFixed(1)}H${w-r}"/><text class="load-ax" x="${l-5}" y="${(y+3).toFixed(1)}" text-anchor="end">${liveEsc(fmtTick(v))}</text>`;
 }).join('');
 const xTicks=[0,0.33,0.67,1].map((f,i)=>{
  const ep=start+(end-start)*f, x=fx(ep), anc=i===0?'start':i===3?'end':'middle';
  return `<path class="load-grid-v" d="M${x.toFixed(1)} ${t}V${h-b}"/><text class="load-ax" x="${x.toFixed(1)}" y="${h-5}" text-anchor="${anc}">${liveEsc(fmtLoadAxis(ep,range))}</text>`;
 }).join('');
 loadChartModels.set(cfg.id,{id:cfg.id,w,h,l,r,t,b,start,end,series:modelSeries});
 const hdr=cfg.header(node,samples,allPts);
 const bodyHtml=!entry||entry.loading?'<p class="muted tiny load-empty">读取中…</p>'
  :entry.error?`<p class="live-error tiny load-empty">${liveEsc(entry.error)}</p>`
  :!allPts.length?`<div class="load-svg-wrap"><svg class="load-svg" data-load-card="${cfg.id}" viewBox="0 0 ${w} ${h}" role="img" aria-label="${liveEsc(cfg.title)} 趋势">${yTicks}${xTicks}</svg><span class="load-nodata">所选时段暂无样本</span></div>`
  :`<div class="load-svg-wrap" data-load-wrap="${cfg.id}"><svg class="load-svg" data-load-card="${cfg.id}" viewBox="0 0 ${w} ${h}" role="img" aria-label="${liveEsc(cfg.title)} 历史趋势"><defs>${defs.join('')}</defs>${yTicks}${xTicks}${layers.join('')}<line class="load-crosshair" data-load-ch="${cfg.id}" x1="0" y1="${t}" x2="0" y2="${h-b}"/><g data-load-dots="${cfg.id}"></g></svg><div class="load-tip" data-load-tip="${cfg.id}" role="status"></div></div>`;
 return `<article class="load-mini tone-${cfg.tone}"${cfg.domId?` id="${cfg.domId}"`:''}><div class="load-mini-head"><div class="load-mini-title"><i class="load-ico tone-${cfg.tone}"></i><b>${liveEsc(cfg.title)}</b></div><div class="load-mini-val"><strong>${liveEsc(hdr.main)}</strong><small>${liveEsc(hdr.sub)}</small></div></div>${bodyHtml}</article>`;
}
function loadGridMarkup(n,entry,range){
 loadChartModels=new Map();
 const liveSnap=(range==='live'&&entry?.samples?.length)?entry.samples[entry.samples.length-1]?.metrics:null;
 const curNode=liveSnap?{...n,metrics:liveSnap}:n;
 const statSummary=(vals)=>{
  if(!vals.length)return {main:'未采集',sub:'均值 / P95 / 峰值'};
  const s=[...vals].sort((a,b)=>a-b), avg=s.reduce((a,b)=>a+b,0)/s.length, p95=s[Math.min(s.length-1,Math.ceil(s.length*0.95)-1)], pk=s[s.length-1];
  return {main:`${avg.toFixed(1)}%`,sub:`P95 ${p95.toFixed(1)}% · 峰 ${pk.toFixed(1)}%`};
 };
 const cards=[
  {id:'cpu',title:'CPU',tone:'blue',unit:'%',defaultHi:100,
   series:[{label:'CPU',color:'#3b82f6',dotCls:'ld-blue',value:s=>s.metrics?.cpu_percent,fmt:v=>`${v.toFixed(2)}%`}],
   header:(nd)=>({main:percent(nd.metrics?.cpu_percent),sub:'使用率'})},
  {id:'mem',title:'内存',tone:'violet',unit:'%',defaultHi:100,
   series:[{label:'内存',color:'#8b5cf6',dotCls:'ld-violet',value:s=>ratio(s.metrics,'memory_used_bytes','memory_total_bytes'),fmt:(v,p)=>`${v.toFixed(1)}% (${bytes(p?.metrics?.memory_used_bytes)})`}],
   header:(nd)=>{const r=ratio(nd.metrics,'memory_used_bytes','memory_total_bytes');return {main:fraction(nd.metrics?.memory_used_bytes,nd.metrics?.memory_total_bytes),sub:r!==null?`已用 ${r.toFixed(1)}%`:'内存占用'};}},
  {id:'disk',title:'磁盘',tone:'orange',unit:'%',defaultHi:100,tight:true,
   series:[{label:'磁盘',color:'#f97316',dotCls:'ld-orange',value:s=>ratio(s.metrics,'root_disk_used_bytes','root_disk_total_bytes'),fmt:(v,p)=>`${v.toFixed(1)}% (${bytes(p?.metrics?.root_disk_used_bytes)})`}],
   header:(nd)=>({main:fraction(nd.metrics?.root_disk_used_bytes,nd.metrics?.root_disk_total_bytes),sub:'根文件系统'})},
  {id:'net',title:'网络',tone:'emerald',unit:'rate',
   series:[
    {label:'下行',color:'#10b981',dotCls:'ld-emerald',value:s=>s.metrics?.rx_bytes_per_second,fmt:v=>bytes(v,true)},
    {label:'上行',color:'#3b82f6',dotCls:'ld-blue',value:s=>s.metrics?.tx_bytes_per_second,fmt:v=>bytes(v,true)}
   ],
   header:(nd)=>({main:`↓ ${bytes(nd.metrics?.rx_bytes_per_second,true)}`,sub:`↑ ${bytes(nd.metrics?.tx_bytes_per_second,true)}`})},
  {id:'steal',domId:'live-perf-steal',title:'CPU steal',tone:'cyan',unit:'%',defaultHi:5,
   series:[{label:'steal',color:'#06b6d4',dotCls:'ld-cyan',value:s=>s.metrics?.cpu_steal_percent,fmt:v=>`${v.toFixed(2)}%`}],
   header:(_nd,_s,vals)=>statSummary(vals)},
  {id:'iowait',domId:'live-perf-iowait',title:'iowait',tone:'amber',unit:'%',defaultHi:5,
   series:[{label:'iowait',color:'#d97706',dotCls:'ld-amber',value:s=>s.metrics?.cpu_iowait_percent,fmt:v=>`${v.toFixed(2)}%`}],
   header:(_nd,_s,vals)=>statSummary(vals)},
 ];
 return `<div class="load-grid">${cards.map(c=>buildLoadMiniCard(c,entry,range,curNode)).join('')}</div>`;
}
function handleLoadHover(svgEl,clientX){
 const cid=svgEl.dataset.loadCard, m=loadChartModels.get(cid)||benchChartModels.get(cid);
 if(!m)return;
 const rect=svgEl.getBoundingClientRect();
 if(!rect.width)return;
 const sx=(clientX-rect.left)/rect.width*m.w;
 if(sx<m.l-6||sx>m.w-m.r+6){clearLoadHover();return;}
 let snapAt=null, snapX=null, bestD=Infinity;
 if(m.byPixel){
  for(const s of m.series){
   for(const p of s.points){const d=Math.abs(p.x-sx);if(d<bestD){bestD=d;snapAt=p.at;snapX=p.x;}}
  }
 }else{
  const targetAt=m.start+(sx-m.l)/(m.w-m.l-m.r)*(m.end-m.start);
  for(const s of m.series){
   for(const p of s.points){const d=Math.abs(p.at-targetAt);if(d<bestD){bestD=d;snapAt=p.at;snapX=p.x;}}
  }
 }
 if(snapAt===null){clearLoadHover();return;}
 clearLoadHover();
 const tol=m.byPixel?0.5:Math.max(600,(m.end-m.start)/28);
 const ch=document.querySelector(`[data-load-ch="${cid}"]`);
 const dotsEl=document.querySelector(`[data-load-dots="${cid}"]`);
 const tipEl=document.querySelector(`[data-load-tip="${cid}"]`);
 if(!ch||!dotsEl)return;
 const cx=typeof snapX==='number'&&Number.isFinite(snapX)?snapX:(m.l+(snapAt-m.start)*(m.w-m.l-m.r)/Math.max(1,m.end-m.start));
 ch.setAttribute('x1',cx.toFixed(1)); ch.setAttribute('x2',cx.toFixed(1));
 ch.classList.add('on');
 const dotHtml=[], rows=[];
 for(const s of m.series){
  let best=null, bd=Infinity;
  for(const p of s.points){const d=Math.abs(p.at-snapAt);if(d<bd){bd=d;best=p;}}
  if(best&&bd<=tol){
   dotHtml.push(`<circle cx="${best.x.toFixed(1)}" cy="${best.y.toFixed(1)}" r="4" class="load-cur-dot" stroke="${s.color}" stroke-width="2.2"/>`);
   rows.push(`<div class="load-tip-row"><span><i class="ld-dot ${s.dotCls||'ld-blue'}"></i>${liveEsc(s.label)}</span><b>${liveEsc(s.fmt(best.v,best.raw))}</b></div>`);
  }
 }
 dotsEl.innerHTML=dotHtml.join('');
 if(tipEl&&rows.length){
  const timeTxt=m.fmtTime?m.fmtTime(snapAt):fmtLoadTimeFull(snapAt);
  tipEl.innerHTML=`<div class="load-tip-time">${liveEsc(timeTxt)}</div>${rows.join('')}`;
  const wrap=document.querySelector(`[data-load-wrap="${cid}"]`);
  const wr=wrap?.getBoundingClientRect();
  if(wr){
   const px=clientX-wr.left;
   positionLiveElement(tipEl,{left:Math.max(6,Math.min(wr.width-168,px>wr.width*0.58?px-166:px+14))+'px'});
  }
  tipEl.classList.add('on');
 }
}
function clearLoadHover(){
 document.querySelectorAll('.load-crosshair.on').forEach(el=>el.classList.remove('on'));
 document.querySelectorAll('[data-load-dots]').forEach(el=>{el.innerHTML='';});
 document.querySelectorAll('.load-tip.on').forEach(el=>el.classList.remove('on'));
}
function perfLoadSection(n){
 const entry=historyStore.get(n.id+':'+currentRange);
 const count=entry?.samples?.length||0;
 const end=entry?.end||Math.floor(Date.now()/1000), start=end-rangeDelta[currentRange];
 const meta=`<span class="load-meta-txt">覆盖 ${liveEsc(fmtCoverRange(start,end))}</span><span class="load-meta-txt">采样 ${count} 个点</span>`;
 const switcher=`<div class="seg tight" role="group" aria-label="负载时段">${[['live','实时'],['4h','4h'],['24h','24h'],['7d','7d'],['30d','30d']].map(([k,l])=>`<button type="button" data-history-range-select="${k}" class="${k===currentRange?'on':''}" aria-pressed="${k===currentRange}">${l}</button>`).join('')}</div><button type="button" class="btn sm" id="live-history-refresh" aria-label="刷新负载">↻</button>`;
 return `<section class="card live-card load-panel"><div class="load-panel-head"><h3>负载图表</h3><div class="load-panel-right">${meta}${switcher}</div></div><div id="live-history-body" data-history-tab="性能" data-history-node="${n.id}" data-history-range="${currentRange}">${loadGridMarkup(n,entry,currentRange)}</div></section>`;
}
function updateHistoryViews(id,range,entry){
 const root=live$('live-history-body');
 if(root&&root.dataset.historyNode===String(id)&&root.dataset.historyRange===range){
  const n=nodeById(id);
  if(n)root.innerHTML=loadGridMarkup(n,entry,range);
  const meta=root.closest('.load-panel')?.querySelectorAll('.load-meta-txt');
  if(meta&&meta.length>=2&&entry?.end){
   meta[0].textContent='覆盖 '+fmtCoverRange(entry.end-rangeDelta[range],entry.end);
   meta[1].textContent=`采样 ${entry.samples?.length||0} 个点`;
  }
 }
}
async function requestHistory(id,range,force=false,silent=false){
 const key=id+':'+range,previous=historyStore.get(key);
 if(previous?.loading||(!force&&previous&&Date.now()-previous.requested<(range==='live'?3500:30000)))return;
 const requested=Date.now();
 if(silent&&previous&&Array.isArray(previous.samples)){historyStore.set(key,{...previous,loading:true,requested});}
 else{historyStore.set(key,{loading:true,requested});}
 try{
  const r=await fetch(`/api/nodes/${id}/metrics?range=${range}`,{credentials:'same-origin',cache:'no-store',redirect:'error'});if(!r.ok)throw Error(r.status===404?'当前节点暂无公开历史':'历史读取失败');
  const value=await r.json();if(!Array.isArray(value.samples))throw Error('历史响应格式异常');
  const end=Math.floor(Date.now()/1000),start=end-rangeDelta[range];
  const samples=[...new Map(value.samples.filter(p=>p&&stamp(p.seen_at)!==null&&p.seen_at>=start&&p.seen_at<=end).map(p=>[p.seen_at,{seen_at:p.seen_at,metrics_at:stamp(p.metrics_at),management_probe_at:stamp(p.management_probe_at),metrics:cleanMetrics(p.metrics),management_probe:cleanProbe(p.management_probe)}])).values()].sort((a,b)=>a.seen_at-b.seen_at);
  // A full 30-day response can contain 8,641 five-minute buckets.
  historyStore.set(key,{requested,end,samples:range==='30d'?samples:samples.slice(-3600),step:nonnegative(value.step_seconds)});
 }catch(e){
  if(silent&&previous&&Array.isArray(previous.samples)){historyStore.set(key,{...previous,loading:false,requested});return;}
  historyStore.set(key,{requested,error:e.message||'历史读取失败'});
 }
 if(historyStore.size>40)historyStore.delete(historyStore.keys().next().value);
 updateHistoryViews(id,range,historyStore.get(key));
}
const KNOWN_ASNS={174:['Cogent','tier1'],209:['CenturyLink','tier1'],701:['Verizon','tier1'],1299:['Arelion','tier1'],2914:['NTT','tier1'],3257:['GTT','tier1'],3320:['DTAG','tier1'],3356:['Lumen','tier1'],3491:['PCCW','tier1'],5511:['Orange','tier1'],6453:['TATA','tier1'],6461:['Zayo','tier1'],6762:['Sparkle','tier1'],6830:['Liberty','tier1'],7018:['AT&T','tier1'],12956:['Telxius','tier1'],6939:['HE','transit'],13335:['Cloudflare','transit'],15169:['Google','transit'],16509:['Amazon','transit'],8075:['Microsoft','transit'],4134:['ChinaTelecom','transit'],4809:['CN2','transit'],4837:['ChinaUnicom','transit'],9808:['ChinaMobile','transit'],58453:['CMI','transit'],23764:['CTGNet','transit'],9929:['CUII','transit']};
const isTier1=asn=>KNOWN_ASNS[asn]?.[1]==='tier1';
const reportState={nodeId:null,kind:null,family:'ipv4',ipqView:'terminal',items:[],bgpZoom:1,bgpPan:{x:0,y:0,drag:null},bgpGraph:null};
const benchState={nodeId:null,data:null,loading:false,tab:'sysbench',tabManual:false,diskBlock:'4k',diskMode:'throughput'};
const rpkiInfo=v=>v==='valid'?['RPKI 有效','valid']:v==='invalid_asn'||v==='invalid_length'?['RPKI 无效','invalid']:['RPKI 未知','unknown'];
function reportFamilyTabs(items,kind){
 const avail=new Set(items.filter(r=>r.kind===kind).map(r=>r.family));
 return `<div class="seg tight" role="group" aria-label="报告地址族">${['ipv4','ipv6'].map(f=>`<button type="button" data-report-family="${f}" class="${reportState.family===f?'on':''}" aria-pressed="${reportState.family===f}">${f.toUpperCase()}${avail.has(f)?'':' · 空'}</button>`).join('')}</div>`;
}
function buildBgpGraph(d){
 const origins=new Set((d.origins||[]).map(Number).filter(Boolean));
 const rawPaths=Array.isArray(d.paths)?d.paths:[];
 const total=rawPaths.length, nodeCounts=new Map(), edgeCounts=new Map(), adj=new Map(), directPeers=new Map();
 for(const a of origins)nodeCounts.set(a,0);
 const cleanPaths=[];
 for(const p of rawPaths){
  const rev=[...(p.as_path||[])].map(Number).filter(Boolean).reverse();
  const dedup=[];for(const a of rev)if(dedup[dedup.length-1]!==a)dedup.push(a);
  if(dedup.length)cleanPaths.push(dedup);
 }
 const hasAnyTier1=cleanPaths.some(seq=>seq.some(a=>!origins.has(a)&&isTier1(a)));
 for(const seq of cleanPaths){
  let keptSeq=seq;
  if(hasAnyTier1){
   const firstT1=seq.findIndex((a,idx)=>idx>0&&isTier1(a));
   if(firstT1===-1){
    if(seq.length>=2)directPeers.set(seq[1],(directPeers.get(seq[1])||0)+1);
    continue;
   }
   keptSeq=seq.slice(0,firstT1+1);
   if(firstT1+1<seq.length&&isTier1(seq[firstT1+1]))keptSeq.push(seq[firstT1+1]);
  }else{
   keptSeq=seq.slice(0,4);
  }
  for(const a of new Set(keptSeq))nodeCounts.set(a,(nodeCounts.get(a)||0)+1);
  for(let i=0;i<keptSeq.length-1;i++){
   const u=keptSeq[i],v=keptSeq[i+1],k=u+'|'+v;
   edgeCounts.set(k,(edgeCounts.get(k)||0)+1);
   if(!adj.has(u))adj.set(u,new Set());adj.get(u).add(v);
  }
 }
 const depth=new Map(), q=[];
 for(const a of origins){depth.set(a,0);q.push(a);}
 for(let i=0;i<q.length;i++){const u=q[i],du=depth.get(u);for(const v of adj.get(u)||[])if(!depth.has(v)){depth.set(v,Math.min(4,du+1));q.push(v);}}
 const ranked=[...nodeCounts.entries()].sort((a,b)=>(origins.has(b[0])?1:0)-(origins.has(a[0])?1:0)||b[1]-a[1]||a[0]-b[0]);
 const kept=new Set(ranked.slice(0,22).map(x=>x[0]));
 const cols=[[],[],[],[],[]];
 for(const a of kept){
  const known=KNOWN_ASNS[a], isSrc=origins.has(a);
  const col=isSrc?0:Math.min(4,Math.max(1,depth.get(a)||1));
  cols[col].push({asn:a,name:known?.[0]||(isSrc?'源网络':''),tier:isSrc?'source':isTier1(a)?'tier1':'transit',count:nodeCounts.get(a)||0});
 }
 const activeCols=cols.filter(c=>c.length);
 const colCount=Math.max(1,activeCols.length), maxRows=Math.max(1,...activeCols.map(c=>c.length));
 const colGap=232, rowGap=54, padX=92, padY=32;
 const width=Math.max(640,(colCount-1)*colGap+padX*2+152), height=Math.max(300,(maxRows-1)*rowGap+padY*2+42);
 const nodes=[], byAsn=new Map();
 activeCols.forEach((col,ci)=>{
  col.sort((a,b)=>b.count-a.count||a.asn-b.asn);
  const x=padX+76+ci*colGap;
  const colH=(col.length-1)*rowGap, startY=(height-colH)/2;
  col.forEach((n,ri)=>{const y=startY+ri*rowGap;const item={...n,x,y,col:ci};nodes.push(item);byAsn.set(n.asn,item);});
 });
 const edges=[...edgeCounts.entries()].map(([k,count])=>{const [u,v]=k.split('|').map(Number);return {from:u,to:v,count,peerT1:isTier1(u)&&isTier1(v)};}).filter(e=>byAsn.has(e.from)&&byAsn.has(e.to)&&byAsn.get(e.from).col<byAsn.get(e.to).col).sort((a,b)=>b.count-a.count).slice(0,56);
 const directPeerList=[...directPeers.entries()].sort((a,b)=>b[1]-a[1]).slice(0,16).map(([asn,count])=>({asn,count}));
 return {nodes,byAsn,edges,width,height,total,prunedTier1:hasAnyTier1,truncatedNodes:nodeCounts.size>kept.size,directPeerList};
}
function bgpAncestors(asn,edges,acc=new Set()){acc.add(asn);for(const e of edges)if(e.to===asn&&!acc.has(e.from))bgpAncestors(e.from,edges,acc);return acc;}
function bgpApplyTransform(){
 const c=live$('live-bgp-canvas');if(!c)return;
 c.setAttribute('transform',`translate(${reportState.bgpPan.x.toFixed(1)} ${reportState.bgpPan.y.toFixed(1)}) scale(${reportState.bgpZoom.toFixed(3)})`);
}
function bgpFitView(){
 const stage=live$('live-bgp-stage'), g=reportState.bgpGraph;if(!stage||!g)return;
 const sw=stage.clientWidth||900, sh=stage.clientHeight||560;
 const usableH=Math.max(200,sh-66), usableW=Math.max(260,sw-36);
 const fit=Math.min(usableW/g.width,usableH/g.height);
 reportState.bgpZoom=Math.max(.68,Math.min(1.15,fit));
 reportState.bgpPan.x=(sw-g.width*reportState.bgpZoom)/2;
 reportState.bgpPan.y=(usableH-g.height*reportState.bgpZoom)/2+8;
 bgpApplyTransform();
}
function bgpZoomAt(factor,cx,cy){
 const stage=live$('live-bgp-stage'), g=reportState.bgpGraph;if(!stage||!g)return;
 const prev=reportState.bgpZoom, next=Math.max(.45,Math.min(2.6,prev*factor));
 if(Math.abs(next-prev)<1e-4)return;
 const px=cx??stage.clientWidth/2, py=cy??stage.clientHeight/2;
 reportState.bgpPan.x=px-(px-reportState.bgpPan.x)*(next/prev);
 reportState.bgpPan.y=py-(py-reportState.bgpPan.y)*(next/prev);
 reportState.bgpZoom=next;
 bgpApplyTransform();
}
function renderBgpView(items){
 const current=items.find(r=>r.kind==='bgp'&&r.family===reportState.family);
 const switcher=reportFamilyTabs(items,'bgp');
 if(!current){
  reportState.bgpGraph=null;
  return card('全球 BGP 路径快照',`<div class="live-unavailable"><span>⌁</span><h3>${reportState.family.toUpperCase()} · 未采集</h3><p>暂未采集此节点的 ${reportState.family.toUpperCase()} 公开 BGP 快照，等待定时更新。</p></div>`,switcher);
 }
 const d=current.data||{}, graph=buildBgpGraph(d);
 reportState.bgpGraph=graph; reportState.bgpZoom=1; reportState.bgpPan={x:0,y:0,drag:null};
 const rpkiEntries=Object.entries(d.rpki||{});
 const rpkiSummary=rpkiEntries.length?(rpkiEntries.every(([,v])=>v==='valid')?rpkiInfo('valid'):rpkiEntries.some(([,v])=>v==='invalid_asn'||v==='invalid_length')?rpkiInfo('invalid'):rpkiInfo('unknown')):rpkiInfo('unknown');
 const edgesSvg=graph.edges.map(e=>{const a=graph.byAsn.get(e.from),b=graph.byAsn.get(e.to),x1=a.x+76,x2=b.x-79,mx=(x1+x2)/2;const cls=e.peerT1?'live-bgp-edge peer-t1':'live-bgp-edge';const mk=e.peerT1?'url(#bgp-arr-peer)':'url(#bgp-arr-up)';return `<path class="${cls}" data-bgp-edge="${e.from}|${e.to}" data-count="${e.count}" marker-end="${mk}" d="M${x1} ${a.y} C${mx} ${a.y} ${mx} ${b.y} ${x2} ${b.y}"/>`;}).join('');
 const nodesSvg=graph.nodes.map(n=>`<g class="live-bgp-node ${n.tier}" data-bgp-node="${n.asn}" data-name="${liveEsc(n.name)}" data-tier="${n.tier}" data-count="${n.count}" tabindex="0"><title>${liveEsc('AS'+n.asn+(n.name?' · '+n.name:''))}</title><rect x="${n.x-76}" y="${n.y-21}" width="152" height="42" rx="9"/><text class="bgp-as" x="${n.x}" y="${n.name?n.y-2:n.y+5}">AS${n.asn}</text>${n.name?`<text class="bgp-name" x="${n.x}" y="${n.y+13}">${liveEsc(n.name)}</text>`:''}</g>`).join('');
 const stage=graph.nodes.length?`<div class="live-bgp-stage" id="live-bgp-stage"><svg class="live-bgp-svg" role="img" aria-label="全球 BGP 路径拓扑图，支持拖动与滚轮缩放"><defs><marker id="bgp-arr-up" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto"><path d="M0 1 L7 4 L0 7 Z" fill="#b79c56"/></marker><marker id="bgp-arr-peer" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto"><path d="M0 1 L7 4 L0 7 Z" fill="#7aa6bd"/></marker></defs><g id="live-bgp-canvas">${edgesSvg}${nodesSvg}</g></svg><div class="live-bgp-ctl"><button type="button" data-bgp-ctl="in" aria-label="放大">＋</button><button type="button" data-bgp-ctl="out" aria-label="缩小">−</button><button type="button" data-bgp-ctl="reset" aria-label="复位">↺</button><button type="button" data-bgp-ctl="full" aria-label="全屏">⛶</button></div><div class="live-bgp-tip" id="live-bgp-tip" role="status" aria-live="polite"></div><div class="live-bgp-legend"><span><i class="lg-source"></i>源网络</span><span><i class="lg-transit"></i>中转网络</span><span><i class="lg-tier1"></i>Tier 1</span><span><i class="lg-edge"></i>观测传播路径</span><span><i class="lg-peer"></i>Tier 1 互联</span></div></div>`:'<p class="muted">暂无可绘制的起源或路径。</p>';
 const topChips=(d.top_asns||[]).slice(0,18).map(x=>`<span class="live-as-chip"><b>AS${liveEsc(x.asn)}</b>${KNOWN_ASNS[x.asn]?`<span>${liveEsc(KNOWN_ASNS[x.asn][0])}</span>`:''}<small>${liveEsc(x.path_count)}</small></span>`).join('');
 const directChips=graph.directPeerList.map(x=>`<span class="live-as-chip"><b>AS${liveEsc(x.asn)}</b>${KNOWN_ASNS[x.asn]?`<span>${liveEsc(KNOWN_ASNS[x.asn][0])}</span>`:''}<small>${liveEsc(x.count)}</small></span>`).join('');
 const meta=`<div class="live-bgp-sub">${current.family.toUpperCase()} · ${liveEsc(d.source||'RIPEstat / RIS')} · 观测时间 ${liveEsc(dateLabel(d.observed_at))} · ${graph.total} 条公开 AS 路径${graph.total?' · 可拖动／滚轮缩放，悬停节点或连线查看详情':''}</div>`;
 return `<section class="card live-card live-bgp-card"><div class="card-h"><div><h3>全球 BGP 路径快照</h3>${meta}</div><div class="right">${switcher}</div></div>${stage}${d.status==='partial'?'<p class="live-sample-note">仅返回部分公开数据：已核实前缀与起源 AS，暂无更多公开传播路径。</p>':''}${graph.prunedTier1?'<p class="live-sample-note">主图聚焦展示源网络 → 中转 → Tier 1 骨干传播结构，末梢采集网络与完整路径见下方折叠详情。</p>':''}<details class="live-acc"><summary>观测详情 <span class="live-acc-meta">${liveEsc(d.prefix??'隐藏单地址前缀')} · ${(d.collectors||[]).length} 采集器 · ${graph.total} 条路径${graph.directPeerList.length?' · '+graph.directPeerList.length+' 直连对等':''}</span><span class="live-rpki ${rpkiSummary[1]}">${rpkiSummary[0]}</span></summary><div class="live-acc-body"><dl class="live-kvs live-kvs-gap">${kv('数据来源',d.source||'RIPEstat / RIS')}${kv('宣告前缀',d.prefix??'隐藏单地址前缀')}${kv('起源 AS',(d.origins||[]).map(a=>'AS'+a).join(' / ')||'—')}${kv('RPKI 校验',rpkiEntries.map(([k,v])=>'AS'+k+' '+v).join(' · ')||'—')}${kv('观测时间',dateLabel(d.observed_at))}${kv('管理站获取时间',dateLabel(current.collected_at))}${kv('采集器',(d.collectors||[]).join(', ')||'—')}</dl>${directChips?`<p class="live-sample-note">未经过 Tier 1 的直连对等观测：</p><div class="live-as-chips">${directChips}</div>`:''}${topChips?`<p class="live-sample-note">高频出现 AS：</p><div class="live-as-chips">${topChips}</div>`:''}</div></details><details class="live-acc"><summary>公开 AS 路径列表 <span class="live-acc-meta">${graph.total} 条（顺序：观测对等端 → 起源 AS）</span></summary><div class="live-acc-body">${graph.total?`<ul class="live-bgp-list">${(d.paths||[]).map(p=>`<li>${liveEsc(p.collector)} · ${liveEsc((p.as_path||[]).map(a=>'AS'+a).join(' → '))}</li>`).join('')}</ul>`:'<p class="muted tiny">暂无公开观测路径。</p>'}</div></details></section>`;
}
function ipqNormalizeScore(s){if(!s||typeof s.value!=='number')return null;return Math.max(0,Math.min(100,s.value));}
function ipqScoreGrade(pct){if(pct<=10)return ['极低','good'];if(pct<=25)return ['低','good'];if(pct<=60)return ['中','warn'];return ['高','bad'];}
function ipqTypeZh(t){
 if(!t)return '';
 const s=String(t).trim().toLowerCase();
 if(/hosting|datacenter|data center|server|dch|cdn|cloud/.test(s))return '机房';
 if(/isp|residential|fixed line|broadband|consumer/.test(s))return '家宽';
 if(/business|commercial|corporate|enterprise|company/.test(s))return '商宽';
 if(/mobile|cellular|wireless/.test(s))return '移动';
 if(/education|edu|university/.test(s))return '教育';
 if(/government|gov/.test(s))return '政务';
 return String(t);
}
function ipqTypeTone(zh){
 if(zh==='家宽')return 'good';
 if(zh==='商宽')return 'warn';
 if(zh==='移动')return 'info';
 if(zh==='教育')return 'info';
 return 'neutral';
}
function ipqFlag(cc){
 const c=String(cc||'').trim().toLowerCase();
 if(!c)return '';
 return liveFlagSvg(c,'ipq-flag',18,12)||`<span class="ipq-flag-code">${liveEsc(c.toUpperCase())}</span>`;
}
function ipqMediaDisplay(st){
 const s=String(st||'').trim();
 const low=s.toLowerCase();
 if(!s)return ['未知','neutral'];
 if(/originalsonly|originals only|自制/.test(low))return ['仅自制','warn'];
 if(/nocaptcha|no captcha|无验证码/.test(low))return ['无验证码','good'];
 if(/captcha|验证码/.test(low))return ['需验证码','bad'];
 if(/block|ban|拦截|封锁/.test(low))return ['被拦截','bad'];
 if(/^yes$|unlock|native|ok|clean|支持|解锁|原生/.test(low))return ['解锁','good'];
 if(/^no$|fail|denied|不支持|失败|阻断/.test(low))return ['失败','bad'];
 return [s,'warn'];
}
function ipqMediaTypeZh(t){
 const s=String(t||'').trim();
 if(!s)return '';
 const low=s.toLowerCase();
 if(low==='native'||low==='origin'||low==='original')return '原生';
 if(low==='dns')return 'DNS';
 return s;
}
function ipqTimeShort(ts){
 if(!ts)return '—';
 const d=new Date(ts*1000), p=x=>String(x).padStart(2,'0');
 return `${p(d.getMonth()+1)}/${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}
function renderIpQualityView(items){
 const current=items.find(r=>r.kind==='ipquality'&&r.family===reportState.family);
 const viewTabs=`<div class="seg tight" role="group" aria-label="视图模式"><button type="button" data-ipq-view="terminal" class="${reportState.ipqView==='terminal'?'on':''}">报告视图</button><button type="button" data-ipq-view="card" class="${reportState.ipqView==='card'?'on':''}">卡片视图</button></div>`;
 const switcher=`<div class="ipq-head-ctrls">${viewTabs}${reportFamilyTabs(items,'ipquality')}</div>`;
 if(!current)return card('IP 质量',`<div class="live-unavailable"><span>⌁</span><h3>${reportState.family.toUpperCase()} · 未采集</h3><p>暂未采集此节点的 ${reportState.family.toUpperCase()} 质量检测报告，等待定时自动更新。</p></div>`,switcher);
 const d=current.data||{}, info=d.info||{}, extra=d.extra||{};
 const scores=Object.entries(d.scores||{}).filter(([,v])=>v!==null&&v!==undefined);
 const nums=scores.map(([,v])=>ipqNormalizeScore(v)).filter(x=>x!==null);
 const avgScore=nums.length?Math.round(nums.reduce((a,b)=>a+b,0)/nums.length):null;
 const maxScore=nums.length?Math.max(...nums):null;
 const verdict=maxScore===null?['低风险','low']:maxScore<=10?['极低风险','low']:maxScore<=25?['低风险','low']:maxScore<=60?['中等风险','mid']:['高风险','high'];
 const isNative=info.country&&info.registered_country?info.country===info.registered_country:null;
 const nativeTag=isNative===true?'<span class="ipq-pill good">原生 IP</span>':isNative===false?'<span class="ipq-pill warn">广播 IP</span>':'';
 const usageSummary=ipqTypeZh(info.ip_type||Object.values(d.usage_types||{})[0]||'');
 const metaRight=[usageSummary?`使用类型 ${usageSummary}`:'',info.registered_country?`注册国家 ${info.registered_country}`:(info.country?`定位国家 ${info.country}`:'')].filter(Boolean).join(' · ');
 const srcLabel=d.source==='PulseAgent'?'自动检测':'IPQuality 导入';
 const factorDefs=[['Proxy','代理'],['Tor','Tor'],['VPN','VPN'],['Server','数据中心'],['Abuser','滥用'],['Robot','机器人']];
 const factors=d.factors||{};
 const factorProviders=[...new Set([...Object.keys(factors.CountryCode||{}),...factorDefs.flatMap(([k])=>Object.keys(factors[k]||{}))])];
 const mediaOrder=[
  ['TikTok','TikTok'],['DisneyPlus','Disney+'],['Netflix','Netflix'],
  ['YouTube','YouTube'],['Youtube','YouTube'],['AmazonPrimeVideo','Prime Video'],
  ['Reddit','Reddit'],['ChatGPT','ChatGPT'],['Claude','Claude'],
  ['Gemini','Gemini'],['GoogleSearch','Google Search'],['Spotify','Spotify'],
 ];
 const seenMedia=new Set(), mediaRows=[];
 const rawMedia=d.media||{};
 for(const [k,label] of mediaOrder){
  if(seenMedia.has(label)||!rawMedia[k])continue;
  seenMedia.add(label);
  mediaRows.push([label,rawMedia[k]]);
 }
 for(const [k,v] of Object.entries(rawMedia)){
  if(!seenMedia.has(k)&&v&&!mediaOrder.some(([mk])=>mk===k)){mediaRows.push([k,v]);}
 }
 const localEntries=Object.entries(d.local_media||{}).filter(([,v])=>v&&v.status);
 const platOrder=[['YouTube','YouTube'],['iQIYI','iQIYI'],['Bing','Bing'],['Apple','Apple'],['GooglePlay','Google Play'],['Steam','Steam'],['NetflixCDN','Netflix CDN']];
 const platRaw=d.platform_regions||{};
 const platRows=platOrder.filter(([k])=>platRaw[k]).map(([k,label])=>[label,platRaw[k]]);
 const mailRaw=d.mail||{}, bl=d.dns_blacklist||{};
 const p25=mailRaw.Port25;
 const hasBl=bl.Total!==undefined&&bl.Total!==null;
 const blListed=Number(bl.Blacklisted||0);
 const blTotal=Number(bl.Total||0);
 const blClean=Number(bl.Clean||0);
 const typeProviders=[...new Set([...Object.keys(d.usage_types||{}),...Object.keys(d.company_types||{})])];
 const geoMap=Object.keys(d.geo_sources||{}).length?d.geo_sources:Object.fromEntries(Object.entries(factors.CountryCode||{}).map(([k,cc])=>[k,{country:cc,city:null}]));
 const geoEntries=Object.entries(geoMap).filter(([,v])=>v&&(v.country||v.city));
 const blHits=Array.isArray(extra.blacklist_hits)?extra.blacklist_hits:[];

 /* 暗色专业终端报告视图（默认，复刻参考图 1） */
 if(reportState.ipqView==='terminal'){
  const nf=rawMedia.Netflix;
  const nfBadge=nf?`${ipqFlag(nf.country||info.country)}<span class="ipqt-cc">[${liveEsc(nf.country||info.country||'—')}]</span> <span class="ipqt-badge ${ipqMediaDisplay(nf.status)[1]}">${liveEsc(ipqMediaDisplay(nf.status)[0])}</span>`:'<span class="ipqt-dim">—</span>';
  const nativeBadge=isNative===true?'<span class="ipqt-badge good">原生 IP</span>':isNative===false?'<span class="ipqt-badge bad">广播 IP</span>':'<span class="ipqt-dim">—</span>';
  const blPct=blTotal>0?Math.min(100,Math.round((blListed/blTotal)*100)):0;
  const blBarSvg=`<svg class="ipqt-bl-svg" viewBox="0 0 100 7" preserveAspectRatio="none" aria-hidden="true"><rect class="ipqt-bl-ok" width="100" height="7" rx="3.5"/>${blPct>0?`<rect class="ipqt-bl-hit" width="${Math.max(4,blPct)}" height="7" rx="3.5"/>`:''}</svg>`;
  const blTagsHtml=blHits.length?`<div class="ipqt-bl-tags">${blHits.map(h=>`<span class="ipqt-bl-chip ${h.listed?'hit':'clean'}">${liveEsc(h.name)}</span>`).join('')}</div>`:'';
  const tCell=val=>{const zh=ipqTypeZh(val);return zh?`<span class="ipqt-type-tag ${ipqTypeTone(zh)}">${liveEsc(zh)}</span>`:'<span class="ipqt-dim">—</span>';};
  const termTypeHtml=typeProviders.length?`<div class="ipqt-sec"><div class="ipqt-sec-h">三、IP 类型统计</div><div class="live-scroll"><table class="ipqt-tbl"><thead><tr><th>数据源</th>${typeProviders.map(p=>`<th>${liveEsc(p)}</th>`).join('')}</tr></thead><tbody><tr><td>使用类型</td>${typeProviders.map(p=>`<td>${tCell(d.usage_types?.[p])}</td>`).join('')}</tr><tr><td>公司类型</td>${typeProviders.map(p=>`<td>${tCell(d.company_types?.[p])}</td>`).join('')}</tr></tbody></table></div></div>`:'';
  const termScoresHtml=scores.length?`<div class="ipqt-sec"><div class="ipqt-sec-h">四、风控评分</div><div class="ipqt-score-list">${scores.map(([k,v])=>{
   const pct=ipqNormalizeScore(v)??0;
   const [gLabel,gTone]=ipqScoreGrade(pct);
   const barW=Math.max(2,Math.min(100,Math.round(pct)));
   const fgCls=pct>60?'high':pct>25?'mid':'low';
   return `<div class="ipqt-score-row"><span class="ipqt-score-k">${liveEsc(k)}</span><div class="ipq-bar ipqt-bar"><svg class="ipq-sbar" viewBox="0 0 100 7" preserveAspectRatio="none" aria-hidden="true"><rect class="ipqt-sbar-bg" width="100" height="7" rx="3.5"/><rect class="ipqt-sbar-fg ${fgCls}" width="${barW}" height="7" rx="3.5"/></svg></div><span class="ipqt-score-v ${gTone}">${liveEsc(String(v.value)+(v.unit||''))} <em>${gLabel}</em></span></div>`;
  }).join('')}</div></div>`:'';
  const termFactorHtml=factorProviders.length?`<div class="ipqt-sec"><div class="ipqt-sec-h">五、风控因子</div><div class="live-scroll"><table class="ipq-matrix ipqt-tbl"><thead><tr><th>库</th>${factorProviders.map(p=>`<th>${liveEsc(p)}</th>`).join('')}</tr></thead><tbody><tr><td>地区</td>${factorProviders.map(p=>{const cc=factors.CountryCode?.[p]||geoMap[p]?.country;return `<td>${cc?`<span class="ipqt-cc">[${liveEsc(cc)}]</span>`:'<span class="ipqt-dim">—</span>'}</td>`;}).join('')}</tr>${factorDefs.map(([k,label])=>`<tr><td>${label}</td>${factorProviders.map(p=>{const v=factors[k]?.[p];return `<td>${v===true?'<span class="ipqt-yes">是</span>':v===false?'<span class="ipqt-no">否</span>':'<span class="ipqt-dim">—</span>'}</td>`;}).join('')}</tr>`).join('')}</tbody></table></div></div>`:'';
  const termMediaHtml=(mediaRows.length||localEntries.length||platRows.length)?`<div class="ipqt-sec"><div class="ipqt-sec-h">六、流媒体解锁与平台地区识别</div><div class="ipqt-media-grid">${mediaRows.map(([label,v])=>{const [stText,tone]=ipqMediaDisplay(v?.status);const tp=ipqMediaTypeZh(v?.type);return `<div class="ipqt-kv"><span>${liveEsc(label)}</span><div><span class="ipqt-badge ${tone}">${liveEsc(stText)}</span>${v?.country?` <span class="ipqt-cc">${liveEsc(v.country)}</span>`:''}${tp?` <em class="ipqt-dim">${liveEsc(tp)}</em>`:''}</div></div>`;}).join('')}${localEntries.map(([k,v])=>{const [stText,tone]=ipqMediaDisplay(v.status);return `<div class="ipqt-kv"><span>${liveEsc(v.name||k)}</span><div><span class="ipqt-badge ${tone}">${liveEsc(stText)}</span>${v.country?` <span class="ipqt-cc">${liveEsc(v.country)}</span>`:''}</div></div>`;}).join('')}</div>${platRows.length?`<div class="ipqt-plat-row">${platRows.map(([label,val])=>`<span class="ipqt-plat-chip"><em>${liveEsc(label)}</em><b>${liveEsc(val)}</b></span>`).join('')}</div>`:''}</div>`:'';
  const termGeoHtml=geoEntries.length?`<div class="ipqt-sec"><div class="ipqt-sec-h">七、IP 地理归属</div><div class="ipqt-media-grid">${geoEntries.map(([prov,g])=>`<div class="ipqt-kv"><span>${liveEsc(prov)}</span><div class="ipqt-geo-v">${ipqFlag(g.country)}<strong>${liveEsc(g.city||g.country||'—')}</strong></div></div>`).join('')}</div></div>`:'';
  const topLeft=`<div class="ipqt-col"><div class="ipqt-sec-h">一、基础信息</div><div class="ipqt-kv"><span>自治系统号</span><strong class="ipqt-accent">${info.asn?'AS'+liveEsc(info.asn):'—'}</strong></div><div class="ipqt-kv"><span>组织</span><strong>${liveEsc(info.organization||'—')}</strong></div><div class="ipqt-kv"><span>定位地区</span><div class="ipqt-geo-v">${ipqFlag(info.country)}<strong>${liveEsc([info.country?`[${info.country}]`:'',info.city||''].filter(Boolean).join(' ')||'—')}</strong></div></div><div class="ipqt-kv"><span>注册国家</span><div class="ipqt-geo-v">${ipqFlag(info.registered_country)}<strong>${liveEsc(info.registered_country?`[${info.registered_country}]`:'—')}</strong></div></div><div class="ipqt-kv"><span>时区</span><strong>${liveEsc(extra.timezone||'—')}</strong></div><div class="ipqt-kv"><span>IP 类型</span><div>${nativeBadge}${usageSummary?` <span class="ipqt-type-tag ${ipqTypeTone(usageSummary)}">${liveEsc(usageSummary)}</span>`:''}</div></div><div class="ipqt-kv"><span>综合评估</span><div><span class="ipqt-badge ${verdict[1]==='low'?'good':verdict[1]==='mid'?'warn':'bad'}">${verdict[0]}</span>${nums.length?` <em class="ipqt-dim">${nums.length} 库均分 ${avgScore}</em>`:''}</div></div></div>`;
  const topRight=`<div class="ipqt-col"><div class="ipqt-sec-h">二、附加信息</div><div class="ipqt-kv"><span>Netflix 地区</span><div class="ipqt-geo-v">${nfBadge}</div></div><div class="ipqt-kv"><span>AS 域名</span><strong>${liveEsc(extra.as_domain||'—')}</strong></div><div class="ipqt-kv"><span>注册机构</span><strong>${liveEsc(extra.rir||'—')}</strong></div><div class="ipqt-kv"><span>Anycast</span><strong>${extra.anycast===true?'是':extra.anycast===false?'否':'—'}</strong></div><div class="ipqt-kv"><span>TCP 25 邮件</span><div>${p25===true?'<span class="ipqt-badge good">开放</span>':p25===false?'<span class="ipqt-badge neutral">阻断</span>':'<span class="ipqt-dim">未知</span>'}</div></div><div class="ipqt-kv"><span>黑名单状态</span><div class="ipqt-bl-stat">${hasBl?`${blBarSvg}<strong class="${blListed>0?'ipqt-yes':'ipqt-no'}">${blListed}/${blTotal}</strong>`:'<span class="ipqt-dim">未检测</span>'}</div></div>${extra.total_reports!==undefined?`<div class="ipqt-kv"><span>Abuse 举报数</span><strong>${liveEsc(extra.total_reports)}</strong></div>`:''}${blTagsHtml?`<div class="ipqt-bl-wrap"><span class="ipqt-dim">权威黑名单</span>${blTagsHtml}</div>`:''}</div>`;
  return `<section class="card live-card ipq-card ipq-term-wrap"><div class="card-h"><div><h3>IP 质量</h3><div class="live-bgp-sub">更新于 ${liveEsc(ipqTimeShort(d.measured_at||current.collected_at))} · ${srcLabel}</div></div><div class="right">${switcher}</div></div><div class="ipqt-shell"><div class="ipqt-topbar"><span class="ipqt-dots"><i class="d-r"></i><i class="d-y"></i><i class="d-g"></i></span><span class="ipqt-title">IP 质量体检报告 · ${info.asn?'AS'+liveEsc(info.asn):'NODE'} · ${current.family.toUpperCase()}</span><span class="ipqt-ver">${liveEsc(d.version||'PulseAgent')}</span></div><div class="ipqt-body"><div class="ipqt-top2">${topLeft}${topRight}</div>${termTypeHtml}${termScoresHtml}${termFactorHtml}${termMediaHtml}${termGeoHtml}<div class="ipqt-foot">报告时间：${liveEsc(ipqTimeShort(d.measured_at||current.collected_at))} · 节点公网 IP 已脱敏隐藏</div></div></div></section>`;
 }

 /* 浅色分节卡片视图 */
 const basicHtml=`<div class="ipq-sec"><div class="ipq-sec-t">基础信息</div><div class="ipq-kv2"><div class="ipq-kv-row"><span>ASN</span><strong>${info.asn?'AS'+liveEsc(info.asn):'—'}</strong></div><div class="ipq-kv-row"><span>组织</span><strong>${liveEsc(info.organization||'—')}</strong></div></div></div>`;
 const mediaHtml=mediaRows.length?`<div class="ipq-sec"><div class="ipq-sec-t">流媒体与 AI 解锁</div><div class="ipq-pair-grid">${mediaRows.map(([label,v])=>{
  const [stText,tone]=ipqMediaDisplay(v?.status);
  const cc=v?.country?`<span class="ipq-cc">${liveEsc(v.country)}</span>`:'';
  const tp=ipqMediaTypeZh(v?.type);
  const tpHtml=tp?`<span class="ipq-subnote">${liveEsc(tp)}</span>`:'';
  return `<div class="ipq-pair-row"><span class="ipq-pair-k">${liveEsc(label)}</span><span class="ipq-pair-v"><span class="ipq-pill ${tone}">${liveEsc(stText)}</span>${cc}${tpHtml}</span></div>`;
 }).join('')}</div></div>`:'';
 const localHtml=localEntries.length?`<div class="ipq-sec"><div class="ipq-sec-t">本地特色流媒体</div><div class="ipq-pair-grid">${localEntries.map(([k,v])=>{
  const [stText,tone]=ipqMediaDisplay(v.status);
  const cc=v.country?`<span class="ipq-cc">${liveEsc(v.country)}</span>`:'';
  return `<div class="ipq-pair-row"><span class="ipq-pair-k">${liveEsc(v.name||k)}</span><span class="ipq-pair-v"><span class="ipq-pill ${tone}">${liveEsc(stText)}</span>${cc}</span></div>`;
 }).join('')}</div></div>`:'';
 const scoresHtml=scores.length?`<div class="ipq-sec"><div class="ipq-sec-t">风控评分</div><div class="ipq-score-grid">${scores.map(([k,v])=>{
  const pct=ipqNormalizeScore(v)??0;
  const [gLabel,gTone]=ipqScoreGrade(pct);
  const barW=Math.max(2,Math.min(100,Math.round(pct)));
  const fgCls=pct>60?'high':pct>25?'mid':'low';
  return `<div class="ipq-score-row"><span class="ipq-score-name">${liveEsc(k)}</span><div class="ipq-bar"><svg class="ipq-sbar" viewBox="0 0 100 6" preserveAspectRatio="none" aria-hidden="true"><rect class="ipq-sbar-bg" width="100" height="6" rx="3"/><rect class="ipq-sbar-fg ${fgCls}" width="${barW}" height="6" rx="3"/></svg></div><span class="ipq-pill ${gTone}">${gLabel}</span><span class="ipq-score-val">${liveEsc(String(v.value)+(v.unit||''))}</span></div>`;
 }).join('')}</div></div>`:'';
 const matrixHtml=factorProviders.length?`<div class="ipq-sec"><div class="ipq-sec-t">风控因子</div><div class="live-scroll"><table class="ipq-matrix"><thead><tr><th></th>${factorProviders.map(p=>`<th>${liveEsc(p)}</th>`).join('')}</tr></thead><tbody>${factorDefs.map(([k,label])=>`<tr><td>${label}</td>${factorProviders.map(p=>{
  const v=factors[k]?.[p];
  return `<td>${v===true?'<span class="ipq-sq flag" title="已标记" aria-label="已标记"></span>':v===false?'<span class="ipq-sq safe" title="未标记" aria-label="未标记"></span>':'<span class="ipq-sq na" title="无数据" aria-label="无数据"></span>'}</td>`;
 }).join('')}</tr>`).join('')}</tbody></table></div><div class="ipq-legend"><span><i class="ipq-sq flag"></i>标记</span><span><i class="ipq-sq safe"></i>未标记</span><span><i class="ipq-sq na"></i>无数据</span></div></div>`:'';
 const platHtml=platRows.length?`<div class="ipq-sec"><div class="ipq-sec-t">平台地区识别</div><div class="ipq-pair-grid">${platRows.map(([label,val])=>`<div class="ipq-pair-row"><span class="ipq-pair-k">${liveEsc(label)}</span><span class="ipq-pair-v ipq-mono">${liveEsc(val)}</span></div>`).join('')}</div></div>`:'';
 const p25Html=p25===true?'<span class="ipq-pill good">开放</span>':p25===false?'<span class="ipq-pill neutral">阻断</span>':'<span class="ipq-subnote">未知</span>';
 const blHtml=hasBl?`<span class="ipq-pill ${blListed>0?'bad':'good'}">${blListed>0?`黑名单 ${blListed}`:'洁净 0'}</span><span class="ipq-subnote">总数 ${liveEsc(blTotal)} · 正常 ${liveEsc(blClean)}</span>`:'<span class="ipq-subnote">未检测</span>';
 const mailHtml=(p25!==undefined||hasBl)?`<div class="ipq-sec"><div class="ipq-sec-t">邮件能力</div><div class="ipq-pair-grid"><div class="ipq-pair-row"><span class="ipq-pair-k">TCP 25</span><span class="ipq-pair-v">${p25Html}</span></div><div class="ipq-pair-row"><span class="ipq-pair-k">DNSBL</span><span class="ipq-pair-v">${blHtml}</span></div></div></div>`:'';
 const typeCell=val=>{const zh=ipqTypeZh(val);return zh?`<span class="ipq-pill ${ipqTypeTone(zh)}">${liveEsc(zh)}</span>`:'<span class="ipq-subnote">—</span>';};
 const typeHtml=typeProviders.length?`<div class="ipq-sec"><div class="ipq-sec-t">IP 类型属性</div><div class="live-scroll"><table class="ipq-matrix"><thead><tr><th></th>${typeProviders.map(p=>`<th>${liveEsc(p)}</th>`).join('')}</tr></thead><tbody><tr><td>使用类型</td>${typeProviders.map(p=>`<td>${typeCell(d.usage_types?.[p])}</td>`).join('')}</tr><tr><td>公司类型</td>${typeProviders.map(p=>`<td>${typeCell(d.company_types?.[p])}</td>`).join('')}</tr></tbody></table></div></div>`:'';
 const geoHtml=geoEntries.length?`<div class="ipq-sec"><div class="ipq-sec-t">IP 地理归属</div><div class="ipq-pair-grid">${geoEntries.map(([prov,g])=>`<div class="ipq-pair-row"><span class="ipq-pair-k">${liveEsc(prov)}</span><span class="ipq-pair-v">${ipqFlag(g.country)}<span class="ipq-geo-txt">${liveEsc(g.city||g.country||'—')}</span></span></div>`).join('')}</div></div>`:'';
 const scoreSub=nums.length?`${nums.length} 家数据库 · 综合评分 ${avgScore}`:'多源安全巡检 · 暂无数值评分';
 return `<section class="card live-card ipq-card"><div class="card-h"><div><h3>IP 质量</h3><div class="live-bgp-sub">更新于 ${liveEsc(ipqTimeShort(d.measured_at||current.collected_at))} · ${srcLabel}</div></div><div class="right">${switcher}</div></div><div class="ipq-banner ${verdict[1]}"><div class="ipq-verdict ${verdict[1]}"><strong>${verdict[0]}</strong><span>${liveEsc(scoreSub)}</span></div><div class="ipq-banner-r"><div class="ipq-tags">${nativeTag}<span class="ipq-pill neutral">${current.family.toUpperCase()}</span></div>${metaRight?`<div class="ipq-banner-meta">${liveEsc(metaRight)}</div>`:''}</div></div>${basicHtml}${mediaHtml}${localHtml}${scoresHtml}${matrixHtml}${platHtml}${mailHtml}${typeHtml}${geoHtml}</section>`;
}
function benchFmtNum(v, dec=0){
 if(typeof v!=='number'||!Number.isFinite(v))return '—';
 return v.toLocaleString('en-US',{minimumFractionDigits:dec,maximumFractionDigits:dec});
}
function benchFmtAxis(v){
 if(v>=1000000)return (v/1000000).toFixed(1).replace(/\.0$/,'')+'M';
 if(v>=1000)return (v/1000).toFixed(1).replace(/\.0$/,'')+'K';
 return String(Math.round(v));
}
function buildBenchMiniCard(cfg, series, extraCtrl=''){
 const w=cfg.wide?960:470, h=148, l=44, r=14, t=12, b=22, cw=w-l-r, ch=h-t-b;
 const rows=series.filter(s=>cfg.pick(s));
 const days=rows.map(s=>s.day);
 const allVals=[];
 const rawSeries=cfg.series.map(s=>{
  const pts=[];
  rows.forEach((row,i)=>{
   const v=s.value(row);
   if(typeof v==='number'&&Number.isFinite(v)){pts.push({i,day:row.day,v});allVals.push(v);}
  });
  return {...s,rawPts:pts};
 });
 let hi=cfg.defaultHi||100;
 if(allVals.length){
  const mx=Math.max(...allVals,1);
  const base=Math.pow(10,Math.floor(Math.log10(mx)));
  hi=Math.ceil((mx*1.12)/(base*0.5))*(base*0.5);
 }
 const n=days.length;
 const xOf=i=>n<=1?l+cw/2:l+(i/(n-1))*cw;
 const yOf=v=>t+ch-(Math.max(0,v)/hi)*ch;
 const yTicks=[0,0.5,1].map(f=>{
  const v=hi*f, y=yOf(v).toFixed(1);
  return `<line class="load-grid-h" x1="${l}" y1="${y}" x2="${w-r}" y2="${y}"/><text class="load-ax" x="${l-6}" y="${(Number(y)+3).toFixed(1)}" text-anchor="end">${liveEsc(benchFmtAxis(v))}</text>`;
 }).join('');
 const xIdx=n<=1?(n===1?[0]:[]):n<=4?days.map((_,i)=>i):[0,Math.floor((n-1)/2),n-1];
 const xTicks=xIdx.map(i=>{
  const lbl=days[i].slice(5).replace('-','/');
  const x=xOf(i).toFixed(1);
  return `<line class="load-grid-v" x1="${x}" y1="${t}" x2="${x}" y2="${(t+ch).toFixed(1)}"/><text class="load-ax" x="${x}" y="${h-5}" text-anchor="middle">${liveEsc(lbl)}</text>`;
 }).join('');
 const defs=[], layers=[], modelSeries=[];
 rawSeries.forEach((s,idx)=>{
  const pts=s.rawPts.map(p=>({at:p.i,day:p.day,v:p.v,x:xOf(p.i),y:yOf(p.v)}));
  modelSeries.push({label:s.label,color:s.color,dotCls:s.dotCls,fmt:s.fmt,points:pts});
  if(!pts.length)return;
  const gid=`bgrad-${cfg.id}-${idx}`;
  defs.push(`<linearGradient id="${gid}" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="${s.color}" stop-opacity="0.22"/><stop offset="100%" stop-color="${s.color}" stop-opacity="0.01"/></linearGradient>`);
  if(pts.length>1){
   const linePts=pts.map(p=>`${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' ');
   const areaD=`M${pts[0].x.toFixed(1)},${(t+ch).toFixed(1)} L${pts.map(p=>`${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' L')} L${pts[pts.length-1].x.toFixed(1)},${(t+ch).toFixed(1)} Z`;
   layers.push(`<path d="${areaD}" fill="url(#${gid})"/><polyline fill="none" stroke="${s.color}" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round" points="${linePts}"/>`);
  }else{
   const p=pts[0];
   layers.push(`<line x1="${l}" y1="${p.y.toFixed(1)}" x2="${w-r}" y2="${p.y.toFixed(1)}" stroke="${s.color}" stroke-width="1.3" stroke-dasharray="3 3" opacity="0.45"/><circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="3.6" fill="#fff" stroke="${s.color}" stroke-width="2"/>`);
  }
 });
 if(allVals.length){
  benchChartModels.set(cfg.id,{w,h,l,r,t,b,start:0,end:Math.max(1,n-1),byPixel:true,series:modelSeries,fmtTime:idx=>days[Math.round(idx)]||days[0]||''});
 }
 const bodyHtml=!allVals.length
  ?`<div class="load-svg-wrap"><svg class="load-svg bench-svg" data-load-card="${cfg.id}" viewBox="0 0 ${w} ${h}" role="img" aria-label="${liveEsc(cfg.title)} 趋势">${yTicks}${xTicks}</svg><span class="load-nodata">${liveEsc(cfg.emptyText||'暂未采集')}</span></div>`
  :`<div class="load-svg-wrap" data-load-wrap="${cfg.id}"><svg class="load-svg bench-svg" data-load-card="${cfg.id}" viewBox="0 0 ${w} ${h}" role="img" aria-label="${liveEsc(cfg.title)} 30 天趋势"><defs>${defs.join('')}</defs>${yTicks}${xTicks}${layers.join('')}<line class="load-crosshair" data-load-ch="${cfg.id}" x1="0" y1="${t}" x2="0" y2="${h-b}"/><g data-load-dots="${cfg.id}"></g></svg><div class="load-tip" data-load-tip="${cfg.id}" role="status"></div></div>`;
 return `<article class="load-mini bench-mini ${cfg.wide?'bench-wide':''} tone-${cfg.tone}"><div class="load-mini-head"><div class="load-mini-title"><i class="load-ico tone-${cfg.tone}"></i><b>${liveEsc(cfg.title)}</b>${extraCtrl}</div><div class="load-mini-val"><strong>${liveEsc(cfg.main)}</strong><small>${liveEsc(cfg.sub)}</small></div></div>${bodyHtml}</article>`;
}
function renderBenchCard(nodeId){
 benchChartModels=new Map();
 const data=benchState.nodeId===nodeId?benchState.data:null;
 if(!data){
  return `<section class="card live-card load-panel bench-panel" id="live-bench-box" data-bench-node="${nodeId}"><div class="load-panel-head"><h3>基准测试</h3><div class="load-panel-right"><span class="load-meta-txt">硬件跑分与读写速度 · 最近 30 天趋势</span></div></div><p class="muted tiny">正在读取基准测试数据…</p></section>`;
 }
 const series=Array.isArray(data.series)?data.series:[];
 const L=data.latest||{};
 const gb5=L.geekbench5, gb6=L.geekbench6, sb=L.sysbench, mem=L.memory;
 const blks=['4k','64k','512k','1m'];
 const curBlk=benchState.diskBlock, isTp=benchState.diskMode==='throughput';
 const dk=L.disk?.[curBlk];
 const unit=isTp?'MB/s':'IOPS';
 const rk=isTp?'read_mbs':'read_iops', wk=isTp?'write_mbs':'write_iops', tk=isTp?'total_mbs':'total_iops';
 const dec=isTp?1:0;

 const diskCtrls=`<div class="bench-inline-ctrls"><div class="seg tight">${blks.map(b=>`<button type="button" class="${curBlk===b?'on':''}" data-bench-block="${b}">${b}</button>`).join('')}</div><div class="seg tight"><button type="button" class="${isTp?'on':''}" data-bench-dmode="throughput">吞吐</button><button type="button" class="${!isTp?'on':''}" data-bench-dmode="iops">IOPS</button></div></div>`;

 const hasGb5=!!(gb5||series.some(s=>s.geekbench5));
 const hasGb6=!!(gb6||series.some(s=>s.geekbench6));
 const gbWide=hasGb5!==hasGb6;
 const cardList=[];
 if(hasGb5){
  cardList.push(buildBenchMiniCard({
   id:'bench-gb5',title:'Geekbench 5',tone:'blue',wide:gbWide,defaultHi:1500,
   main:gb5?`多核 ${benchFmtNum(gb5.multi,0)}`:'未采集',
   sub:gb5?`单核 ${benchFmtNum(gb5.single,0)}`:'本机安装 geekbench5 后自动识别',
   emptyText:'暂未采集（安装 geekbench5 且内存余量充足时自动跑分）',
   pick:s=>!!s.geekbench5,
   series:[
    {label:'多核',color:'#d97706',dotCls:'ld-amber',value:s=>s.geekbench5?.multi,fmt:v=>benchFmtNum(v,0)},
    {label:'单核',color:'#3b82f6',dotCls:'ld-blue',value:s=>s.geekbench5?.single,fmt:v=>benchFmtNum(v,0)},
   ],
  },series));
 }
 if(hasGb6){
  cardList.push(buildBenchMiniCard({
   id:'bench-gb6',title:'Geekbench 6',tone:'cyan',wide:gbWide,defaultHi:2000,
   main:gb6?`多核 ${benchFmtNum(gb6.multi,0)}`:'未采集',
   sub:gb6?`单核 ${benchFmtNum(gb6.single,0)}`:'本机安装 geekbench6 后自动识别',
   emptyText:'暂未采集（安装 geekbench6 且内存余量充足时自动跑分）',
   pick:s=>!!s.geekbench6,
   series:[
    {label:'多核',color:'#d97706',dotCls:'ld-amber',value:s=>s.geekbench6?.multi,fmt:v=>benchFmtNum(v,0)},
    {label:'单核',color:'#06b6d4',dotCls:'ld-cyan',value:s=>s.geekbench6?.single,fmt:v=>benchFmtNum(v,0)},
   ],
  },series));
 }
 cardList.push(
  buildBenchMiniCard({
   id:'bench-sb',title:'Sysbench CPU',tone:'emerald',defaultHi:1000,
   main:sb?`${benchFmtNum(sb.multi,1)} /s`:'未采集',
   sub:sb?`单核 ${benchFmtNum(sb.single,1)} /s · 质数运算`:'单核 / 多核 CPU 算力',
   emptyText:'暂未采集，等待每日自动基准测试',
   pick:s=>!!s.sysbench,
   series:[
    {label:'多核',color:'#10b981',dotCls:'ld-emerald',value:s=>s.sysbench?.multi,fmt:v=>`${benchFmtNum(v,1)} /s`},
    {label:'单核',color:'#3b82f6',dotCls:'ld-blue',value:s=>s.sysbench?.single,fmt:v=>`${benchFmtNum(v,1)} /s`},
   ],
  },series),
  buildBenchMiniCard({
   id:'bench-mem',title:'内存带宽（读 / 写）',tone:'violet',defaultHi:20000,
   main:mem?`读 ${benchFmtNum(mem.read_mibs,0)} MiB/s`:'未采集',
   sub:mem?`写 ${benchFmtNum(mem.write_mibs,0)} MiB/s · 速度测试`:'内存顺序读写带宽',
   emptyText:'暂未采集，等待每日自动基准测试',
   pick:s=>!!s.memory,
   series:[
    {label:'读',color:'#8b5cf6',dotCls:'ld-violet',value:s=>s.memory?.read_mibs,fmt:v=>`${benchFmtNum(v,1)} MiB/s`},
    {label:'写',color:'#d97706',dotCls:'ld-amber',value:s=>s.memory?.write_mibs,fmt:v=>`${benchFmtNum(v,1)} MiB/s`},
   ],
  },series),
  buildBenchMiniCard({
   id:'bench-disk',title:'磁盘随机读写（IO 速度）',tone:'orange',wide:true,defaultHi:200,
   main:dk?`读写 ${benchFmtNum(dk[tk],dec)} ${unit}`:'未采集',
   sub:dk?`读 ${benchFmtNum(dk[rk],dec)} · 写 ${benchFmtNum(dk[wk],dec)} ${unit}`:`fio ${curBlk} 50% 混合随机读写`,
   emptyText:'暂未采集，等待每日自动基准测试',
   pick:s=>!!s.disk?.[curBlk],
   series:[
    {label:'读写',color:'#10b981',dotCls:'ld-emerald',value:s=>s.disk?.[curBlk]?.[tk],fmt:v=>`${benchFmtNum(v,dec)} ${unit}`},
    {label:'读',color:'#3b82f6',dotCls:'ld-blue',value:s=>s.disk?.[curBlk]?.[rk],fmt:v=>`${benchFmtNum(v,dec)} ${unit}`},
    {label:'写',color:'#f97316',dotCls:'ld-orange',value:s=>s.disk?.[curBlk]?.[wk],fmt:v=>`${benchFmtNum(v,dec)} ${unit}`},
   ],
  },series,diskCtrls)
 );
 const cards=cardList.join('');

 return `<section class="card live-card load-panel bench-panel" id="live-bench-box" data-bench-node="${nodeId}"><div class="load-panel-head"><h3>基准测试</h3><div class="load-panel-right"><span class="load-meta-txt">最近 30 天硬件跑分与读写速度趋势${data.latest_at?' · 更新于 '+liveEsc(ipqTimeShort(data.latest_at)):''}</span></div></div><div class="bench-grid">${cards}</div></section>`;
}
function paintBenchBox(){
 const box=live$('live-bench-box');if(!box)return;
 const nid=Number(box.dataset.benchNode);
 box.outerHTML=renderBenchCard(nid);
}
async function fillBenchmarks(nodeId){
 const box=live$('live-bench-box');if(!box)return;
 if(benchState.nodeId!==nodeId){benchState.nodeId=nodeId;benchState.data=null;}
 try{
  const r=await fetch(`/api/nodes/${nodeId}/benchmarks`,{cache:'no-store',redirect:'error'});
  if(!r.ok)throw Error();
  const d=await r.json();
  benchState.nodeId=nodeId; benchState.data=d;
  if(live$('live-bench-box')?.isConnected&&Number(live$('live-bench-box').dataset.benchNode)===nodeId)paintBenchBox();
 }catch{}
}
function paintReportsBox(){
 const box=live$('public-reports');if(!box)return;
 box.innerHTML=reportState.kind==='bgp'?renderBgpView(reportState.items):renderIpQualityView(reportState.items);
 if(reportState.kind==='bgp'&&reportState.bgpGraph)requestAnimationFrame(bgpFitView);
}
async function fillReports(){
 const box=live$('public-reports');if(!box)return;
 const node=Number(box.dataset.node), kind=box.dataset.kind;
 const cachedGraph=box.querySelector('#live-bgp-stage');
 if(cachedGraph)requestAnimationFrame(bgpFitView);
 reportState.nodeId=node; reportState.kind=kind;
 try{
  const r=await fetch(`/api/nodes/${node}/reports`,{cache:'no-store',redirect:'error'});if(!r.ok)throw Error();
  const d=await r.json();if(!Array.isArray(d.reports))throw Error();
  if(!box.isConnected)return;
  if(cachedGraph&&JSON.stringify(reportState.items)===JSON.stringify(d.reports))return;
  reportState.items=d.reports;
  const matched=d.reports.filter(x=>x.kind===kind);
  if(matched.length&&!matched.some(x=>x.family===reportState.family))reportState.family=matched[0].family;
  paintReportsBox();
 }catch{if(box.isConnected)box.textContent='读取报告失败。';}
}
function switchableNodes(){
 return state.sort==='manual'&&state.manual.length?manualOrder(state.nodes):state.nodes;
}
function detailNodeOptions(curNode,list){
 const q=state.detailPickerQuery.trim().toLowerCase();
 return list.filter(n=>!q||[n.name,displayLocation(n),n.provider,n.group_name].join(' ').toLowerCase().includes(q)).map(item=>{
  const selected=item.id===curNode.id;
  return `<button type="button" class="detail-pop-item${selected?' on':''}" role="option" aria-selected="${selected}" data-detail-pick-node="${item.id}">
   <i class="lc-st-dot is-${liveEsc(item.status)}" aria-hidden="true"></i>${flag(item)}
   <span class="detail-pop-main"><b>${liveEsc(item.name)}</b><small>${liveEsc(displayLocation(item))}${item.price?' · '+liveEsc(item.price):''}</small></span>
   ${selected?'<span class="detail-pop-chk" aria-hidden="true">✓</span>':''}
  </button>`;
 }).join('')||'<div class="detail-pop-empty muted tiny">没有匹配的机器</div>';
}
function renderDetailNodePopup(curNode,list){
 return `<div class="detail-node-pop">
  <div class="detail-pop-search-wrap"><input id="detail-node-search" class="detail-pop-search" type="search" value="${liveEsc(state.detailPickerQuery)}" placeholder="搜索机器、地区或商家…" autocomplete="off" aria-label="搜索要切换的机器" aria-controls="detail-node-pop-list"></div>
  <div id="detail-node-pop-list" class="detail-pop-list" role="listbox" aria-label="切换机器">${detailNodeOptions(curNode,list)}</div>
 </div>`;
}
function detailNodeSwitcher(n){
 const list=switchableNodes();
 if(list.length<2)return '';
 const curIdx=list.findIndex(item=>item.id===n.id);
 const step=(offset,label,arrow)=>{
  const target=list[(curIdx+offset+list.length)%list.length];
  const title=liveEsc(label+'：'+target.name);
  return `<button type="button" class="detail-sw-step" data-detail-pick-node="${target.id}" title="${title}" aria-label="${title}">${arrow}</button>`;
 };
 return `<div class="detail-node-sw">
  ${step(-1,'上一台','‹')}
  <div class="detail-sw-dd">
   <button type="button" class="detail-sw-btn${state.detailPickerOpen?' is-open':''}" data-detail-sw-toggle aria-expanded="${state.detailPickerOpen}" aria-haspopup="listbox">
    ${flag(n)}<span class="detail-sw-name">${liveEsc(n.name)}</span>
    <small class="detail-sw-pos">${curIdx+1}/${list.length}</small><span class="mon-caret" aria-hidden="true">▾</span>
   </button>
   ${state.detailPickerOpen?renderDetailNodePopup(n,list):''}
  </div>
  ${step(1,'下一台','›')}
 </div>`;
}
function setDetailPicker(open){
 state.detailPickerOpen=open;
 state.detailPickerQuery='';
}
function detailPage(n){
 const backHref=state.homeView==='monitor'?'#monitor':'#probe', backLbl=state.homeView==='monitor'?'← 返回监控':'← 返回探针';
 if(!n)return card('节点详情',empty(state.loading?'正在读取节点…':'该节点未发布或已下架'),`<a class="btn" href="${backHref}">${backLbl}</a>`);
 const visibleTabs=tabs.filter(t=>t!=='国际'||state.intlEnabled);
 if(!visibleTabs.includes(state.tab))state.tab='概览';
 const tab=state.tab;
 const facts=`<div class="live-kvs">${kv('机器名称',n.name)}${kv('商家',liveText(n.provider))}${kv('地区',displayLocation(n))}${kv('CPU',shortCpuSpec(n))}${kv('内存',shortMemSpec(n))}${kv('硬盘',shortDiskSpec(n))}${kv('价格',liveText(n.price))}</div>`;
 const missing=(title,desc)=>card(title,`<div class="live-unavailable"><span>⌁</span><h3>${title} · 未采集</h3><p>${liveEsc(desc)}</p></div>`);
 const tri=window.LiveObs?window.LiveObs.renderOverviewLatencyCard(n,state.site,state.family,state.window):'';
 const overview=()=>tri+card('节点概览',facts)+metricsCard(n);
 const reportPane=kind=>{
  const hasCache=reportState.nodeId===n.id&&Array.isArray(reportState.items)&&reportState.items.length;
  const inner=hasCache?(kind==='bgp'?renderBgpView(reportState.items):renderIpQualityView(reportState.items)):'<p>正在读取报告…</p>';
  return `<section id="public-reports" data-node="${n.id}" data-kind="${kind}">${inner}</section>`;
 };
 const obsPane=kind=>`<div id="live-obs-pane" data-obs-node="${n.id}" data-obs-kind="${kind}"><p class="muted">正在读取实测数据…</p></div>`;
 const contents={BGP:()=>reportPane('bgp'),'IP 质量':()=>renderBlockCard(n)+reportPane('ipquality'),概览:overview,规格:()=>card('套餐与规格',facts)+inventoryCard(n),延迟:()=>obsPane('latency'),测速:()=>obsPane('speed'),国际:()=>obsPane('intl'),路由:()=>obsPane('routes'),性能:()=>perfLoadSection(n)+renderBenchCard(n.id)};
 const descriptions={};
 return `<div class="nhead live-detail-head"><div class="detail-top-bar"><a href="${backHref}" class="muted detail-back-link">${backLbl}</a>${detailNodeSwitcher(n)}</div><div class="live-node-title">${flag(n)}<h1>${liveEsc(n.name)}</h1>${badge(n)}${blockPillsHtml(n,false)}</div><p>${liveEsc(liveText(n.provider))} · ${liveEsc(displayLocation(n))} · ${liveEsc(liveText(n.price))}</p><div class="flex">${pick(n)}<a href="#network" class="btn sm">组网计算器</a></div><div class="tabs live-tabs" role="tablist">${visibleTabs.map(t=>`<button class="${tab===t?'on':''}" type="button" role="tab" aria-selected="${tab===t}" data-detail-tab="${t}">${t}</button>`).join('')}</div></div>${contents[tab]?contents[tab]():missing(tab,descriptions[tab]||'此项未采集。')}`;
}
function networkCtx(){
 return {
  nodes:state.nodes,provinces,nodeById,flag,
  originCoord:p=>{const r=regionSites.find(x=>x[0]===p);return r?{label:r[0],lon:r[1],lat:r[2]}:null;},
  nodeCoord:n=>{const p=nodePlace(n);return p?{label:p.label,lon:p.lon,lat:p.lat}:null;}
 };
}
function monitorCtx(){
 return {
  state,
  flag,
  displayLocation,
  nodeCountryCode,
  nodeCountryLabel,
  nodeLacksIpv6,
  priceMonthlyCny:livePriceMonthlyCny,
  offlineLabel,
  provGroups:HOME_PROV_GROUPS,
 };
}
function monitorPage(){
 return window.LiveMonitor
  ?window.LiveMonitor.renderMonitorView(monitorCtx(),()=>{if(routeFromHash().view==='monitor')window.LiveMonitor.patchLive(monitorCtx());})
  :empty('监控看板模块未加载');
}
function networkPage(){return window.LiveObs?window.LiveObs.renderNetworkView(networkCtx()):empty('组网模块未加载');}
async function fillObsPane(force=false){
 const box=live$('live-obs-pane');if(!box||!window.LiveObs)return;
 const id=Number(box.dataset.obsNode), kind=box.dataset.obsKind;
 if(kind==='latency'){
  const n=nodeById(id), customCnt=nodeCustomList(n).length, hasCustom=customCnt>0;
  const mode=window.LiveObs.resolveLatencyMode(hasCustom,n);
  box.innerHTML=window.LiveObs.renderCnLatencyBox(id,hasCustom,customCnt,nodeLacksIpv6(n),n);
  window.LiveObs.syncSliderDom();
  clampOpenPopups();
  if(mode==='none')return;
  if(mode==='custom'){
   await window.LiveObs.fetchLatency(id,window.LiveObs.obs.latRange,'ipv4',false,false,'custom');
  }else{
   await Promise.all([window.LiveObs.ensureProvinceMap(),window.LiveObs.fetchLatency(id,window.LiveObs.obs.latRange,window.LiveObs.obs.latFamily,false,false,'cn')]);
  }
  if(box.isConnected&&Number(box.dataset.obsNode)===id&&box.dataset.obsKind===kind){
   const n2=nodeById(id), c2=nodeCustomList(n2).length;
   box.innerHTML=window.LiveObs.renderCnLatencyBox(id,c2>0,c2,nodeLacksIpv6(n2),n2);
   window.LiveObs.syncSliderDom();
   clampOpenPopups();
  }
 }else if(kind==='speed'){
  box.innerHTML=window.LiveObs.renderSpeedBox(id);
  clampOpenPopups();
  await window.LiveObs.fetchSpeedtests(id,window.LiveObs.obs.speedFamily,force);
  if(box.isConnected&&Number(box.dataset.obsNode)===id&&box.dataset.obsKind===kind){box.innerHTML=window.LiveObs.renderSpeedBox(id);clampOpenPopups();}
 }else if(kind==='intl'){
  box.innerHTML=window.LiveObs.renderIntlBox(id,nodeLacksIpv6(nodeById(id)));
  await window.LiveObs.fetchLatency(id,'24h',window.LiveObs.obs.intlFamily,false,false,'intl');
  if(box.isConnected&&Number(box.dataset.obsNode)===id&&box.dataset.obsKind===kind)box.innerHTML=window.LiveObs.renderIntlBox(id,nodeLacksIpv6(nodeById(id)));
 }else if(kind==='routes'){
  box.innerHTML=window.LiveObs.renderRoutesBox(id);
  clampOpenPopups();
  await window.LiveObs.fetchRoutes(id,force);
  if(box.isConnected&&Number(box.dataset.obsNode)===id&&box.dataset.obsKind===kind){box.innerHTML=window.LiveObs.renderRoutesBox(id);clampOpenPopups();}
 }
}
let draft=[];
function renderRelayPicker(){const root=live$('relay-items');if(!root)return;const q=live$('relay-search').value.trim().toLowerCase();const chain=window.LiveObs?.obs.chains.find(c=>c.id===window.LiveObs.obs.pickerChain);const destId=Number(chain?.dest||0);const items=state.nodes.filter(n=>n.id!==destId&&[n.name,n.location,n.provider].join(' ').toLowerCase().includes(q));root.innerHTML=items.length?items.map(n=>`<label class="relay-pick"><input type="checkbox" data-relay-id="${n.id}" ${draft.includes(n.id)?'checked':''}><span>${liveEsc(n.name)}<small>${liveEsc(n.location)} · ${statusLabel(n)}</small></span>${flag(n)}</label>`).join(''):'<p class="muted">没有匹配机器。</p>';live$('relay-count').textContent=`已选 ${draft.length} 台`;}
async function fillOverviewLatency(nodeId){
 const cardEl=live$('ov-lat-card');if(!cardEl||!window.LiveObs)return;
 const n0=nodeById(nodeId);
 const view=window.LiveObs.resolveOverviewView(n0);
 if(view.mode==='none')return;
 if(view.mode==='custom'){
  await window.LiveObs.fetchLatency(nodeId,'24h','ipv4',false,false,'custom');
 }else{
  const fam=state.family.toLowerCase();
  await window.LiveObs.fetchLatency(nodeId,'24h',fam,false,false,'cn');
 }
 const latest=live$('ov-lat-card'), n=nodeById(nodeId);
 if(latest&&latest.isConnected&&Number(latest.dataset.ovNode)===nodeId&&n){
  latest.outerHTML=window.LiveObs.renderOverviewLatencyCard(n,state.site,state.family,state.window);
  clampOpenPopups();
 }
}
const POPUP_CLAMP_SEL='.ov-prov-pop,.km-pop,.home-pop,.mtx-pop,.ov-custom-pop,.rt-proto-pop,.net-dd-prov,.cmp-pop,.cmp-prov-pop,.detail-node-pop';
const POPUP_ROW_SEL='.lu-directory-heading,.lu-viewpoint,.km-bar-top,.km-actions,.ov-lat-head,.mon-series-row,.intl-head,.rt-toolbar,.stop-origin-pick,.cmp-card-head,.cmp-scope-bar,.detail-top-bar,.detail-sw-dd';
function clampOpenPopups(){
 const pops=document.querySelectorAll(POPUP_CLAMP_SEL);
 if(!pops.length)return;
 const vw=document.documentElement.clientWidth||window.innerWidth||0;
 if(vw<=0)return;
 const pad=8;
 for(const pop of pops){
  pop.classList.remove('pop-flip-l','pop-flip-r','pop-span-full');
  const wrap=pop.parentElement;
  const row=pop.closest('.detail-top-bar')||pop.closest(POPUP_ROW_SEL)||wrap?.parentElement;
  wrap?.classList.remove('pop-span-parent');
  row?.classList.remove('pop-span-anchor');
  let r=pop.getBoundingClientRect();
  if(r.width<=0)continue;
  if(r.left<pad){
   pop.classList.add('pop-flip-l');
   r=pop.getBoundingClientRect();
   if(r.right>vw-pad&&wrap&&row){
    pop.classList.remove('pop-flip-l');
    wrap.classList.add('pop-span-parent');
    row.classList.add('pop-span-anchor');
    pop.classList.add('pop-span-full');
   }
  }else if(r.right>vw-pad){
   pop.classList.add('pop-flip-r');
   r=pop.getBoundingClientRect();
   if(r.left<pad&&wrap&&row){
    pop.classList.remove('pop-flip-r');
    wrap.classList.add('pop-span-parent');
    row.classList.add('pop-span-anchor');
    pop.classList.add('pop-span-full');
   }
  }
 }
}
function rerenderNetwork(){if(routeFromHash().view==='network'&&!window.LiveObs?.obs.netMenu&&!live$('relay-dialog')?.open){live$('live-app').innerHTML=networkPage();clampOpenPopups();}}
function render(){const r=routeFromHash();const navActive=r.view==='node'?(state.homeView==='monitor'?'monitor':'probe'):r.view;document.querySelectorAll('[data-live-nav]').forEach(a=>{const yes=a.dataset.liveNav===navActive;a.classList.toggle('on',yes);if(yes)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current');});
 if(r.view==='probe')renderProbePage();
 else live$('live-app').innerHTML=r.view==='node'?detailPage(nodeById(r.id)):r.view==='monitor'?monitorPage():r.view==='compare'?window.LiveCompare.render():networkPage();
 clampOpenPopups();const history=live$('live-history-body');if(history)requestHistory(r.id,currentRange);if(r.view==='probe'){patchProbePanel();scheduleGlobe();}else stopGlobeLoop();if(r.view!=='network')window.LiveObs?.stopPeerPoll();if(r.view==='node'){fillReports();fillObsPane();fillOverviewLatency(r.id);fillBenchmarks(r.id);}if(r.view==='network'&&window.LiveObs){window.LiveObs.syncPeerProbes(networkCtx(),rerenderNetwork);window.LiveObs.fetchMatrix().then(()=>{if(routeFromHash().view==='network'){rerenderNetwork();window.LiveObs.syncPeerProbes(networkCtx(),rerenderNetwork);}});}}
const isTypingField=()=>Boolean(document.activeElement?.matches?.('input,textarea,select,[contenteditable="true"]'));
function patchNodeDetailLive(id){
 const cur=nodeById(id);
 if(!cur)return false;
 const b=document.querySelector('.live-node-title .status-tag');
 if(b){const nh=badge(cur);if(b.outerHTML!==nh)b.outerHTML=nh;}
 const mc=live$('live-metrics-card');
 if(mc){const nh=metricsCard(cur);if(mc.outerHTML!==nh)mc.outerHTML=nh;}
 const pc=live$('live-probe-card');
 if(pc){const nh=probeCard(cur);if(pc.outerHTML!==nh)pc.outerHTML=nh;}
 return true;
}
function changeCompare(id){
 if(id===null)state.compare=[];
 else if(state.compare.includes(id))state.compare=state.compare.filter(x=>x!==id);
 else if(state.compare.length<5&&nodeById(id))state.compare.push(id);
 else return;
 saveLivePrefs();
 if(routeFromHash().view==='compare')window.LiveCompare.patchSelection();
 else render();
}
function rerenderList(){if(routeFromHash().view!=='probe')return;const rows=filtered();live$('live-count').textContent='显示 '+rows.length+' 台';live$('live-list').innerHTML=listRows(rows);patchProbePanel();const foot=document.querySelector('.lu-list-foot');if(foot){foot.firstChild.textContent=`显示 ${rows.length} / ${state.nodes.length} 台已发布机器 `;}scheduleGlobe();}
function applyLiveLatencyDelta(n,ll){
 if(!n||!ll||typeof ll!=='object')return false;
 if(!n.network_summary||typeof n.network_summary!=='object')n.network_summary={cn:{},intl:{},custom:[]};
 let changed=false;
 if(ll.cn&&typeof ll.cn==='object'){
  const cnBox=n.network_summary.cn||(n.network_summary.cn={});
  for(const [reg,cars] of Object.entries(ll.cn)){
   if(!cars||typeof cars!=='object')continue;
   const rBox=cnBox[reg]||(cnBox[reg]={});
   for(const [car,fams] of Object.entries(cars)){
    if(!fams||typeof fams!=='object')continue;
    const cBox=rBox[car]||(rBox[car]={});
    for(const [fam,info] of Object.entries(fams)){
     if(!info||typeof info!=='object')continue;
     const fBox=cBox[fam]||(cBox[fam]={all:{median_ms:null,fail_rate:null,samples:0},peak:{median_ms:null,fail_rate:null,samples:0},route_label:''});
     const allBox=fBox.all||(fBox.all={median_ms:null,fail_rate:null,samples:0});
     const nextAt=typeof info.at==='number'?info.at:0;
     const prevAt=typeof allBox.last_at==='number'?allBox.last_at:0;
     const prevPulseAt=typeof fBox._lastPulseAt==='number'?fBox._lastPulseAt:prevAt;
     if(nextAt>=prevAt&&typeof info.last_ms==='number'&&Number.isFinite(info.last_ms)){
      if(allBox.last_ms!==info.last_ms){allBox.last_ms=info.last_ms;changed=true;}
      allBox.last_at=nextAt;
      if(allBox.median_ms===null||allBox.median_ms===undefined)allBox.median_ms=info.last_ms;
     }
     if(nextAt>prevPulseAt&&nextAt>0){
      fBox._lastPulseAt=nextAt;
      const pMs=typeof info.pulse_ms==='number'&&Number.isFinite(info.pulse_ms)?Math.round(info.pulse_ms*10)/10:(info.status==='ok'&&typeof info.last_ms==='number'&&Number.isFinite(info.last_ms)?Math.round(info.last_ms*10)/10:null);
      const pLoss=typeof info.loss==='number'&&Number.isFinite(info.loss)?Math.round(info.loss):(pMs===null?100:0);
      if(Array.isArray(fBox.pulses)){
       fBox.pulses.push([pMs,pLoss]);
       if(fBox.pulses.length>32)fBox.pulses.splice(0,fBox.pulses.length-32);
      }
      window.LiveMonitor?.appendLiveRegionPulse(n.id,reg,car,fam,[pMs,pLoss]);
      changed=true;
     }
    }
   }
  }
 }
 if(ll.custom&&typeof ll.custom==='object'&&Array.isArray(n.network_summary.custom)){
  for(const item of n.network_summary.custom){
   const info=ll.custom[String(item.target_id)];
   if(!info||typeof info!=='object')continue;
   const nextAt=typeof info.at==='number'?info.at:0;
   const prevAt=typeof item.last_at==='number'?item.last_at:0;
   const prevPulseAt=typeof item._lastPulseAt==='number'?item._lastPulseAt:prevAt;
   if(nextAt>=prevAt){
    const nextMs=typeof info.last_ms==='number'&&Number.isFinite(info.last_ms)?info.last_ms:null;
    if(item.last_ms!==nextMs){item.last_ms=nextMs;changed=true;}
    item.last_at=nextAt;
   }
   if(nextAt>prevPulseAt&&nextAt>0){
    item._lastPulseAt=nextAt;
    const pMs=typeof info.pulse_ms==='number'&&Number.isFinite(info.pulse_ms)?Math.round(info.pulse_ms*10)/10:(info.status==='ok'&&typeof info.last_ms==='number'&&Number.isFinite(info.last_ms)?Math.round(info.last_ms*10)/10:null);
    const pLoss=typeof info.loss==='number'&&Number.isFinite(info.loss)?Math.round(info.loss):(pMs===null?100:0);
    if(Array.isArray(item.pulses)){
     item.pulses.push([pMs,pLoss]);
     if(item.pulses.length>32)item.pulses.splice(0,item.pulses.length-32);
    }
    changed=true;
   }
  }
 }
 return changed;
}
function patchProbeRowStatusDom(n){
 const row=document.querySelector(`${state.view==='card'?'.lc-card':'tr'}[data-row-id="${n.id}"]`);
 if(!row)return;
 const tag=row.querySelector('.status-tag');
 if(tag)tag.outerHTML=badge(n);
 const dot=row.querySelector('.lc-st-dot');
 if(dot){dot.className=`lc-st-dot is-${n.status}`;dot.title=statusLabel(n);}
 const off=row.querySelector('.live-off-tag'), nextOff=offlineTag(n);
 if(off?.outerHTML!==(nextOff||undefined)){
  off?.remove();
  if(nextOff)row.querySelector('.lc-title-link,.lu-node-name')?.insertAdjacentHTML('afterend',nextOff);
 }
 patchProbeRowLatencyDom(n);
}
function patchProbeRowLatencyDom(n){
 if(state.view==='card'){
  const bodyEl=document.querySelector(`.lc-card[data-row-id="${n.id}"] .lc-body`);
  if(!bodyEl)return;
  const nextHtml=cardBody(n);
  if(bodyEl.innerHTML!==nextHtml)bodyEl.innerHTML=nextHtml;
  return;
 }
 const tr=document.querySelector(`tr[data-row-id="${n.id}"]`);
 if(!tr)return;
 if(state.scope==='国内'){
  for(const [key,car] of [['ct','电信'],['cu','联通'],['cm','移动']]){
   const td=tr.querySelector(`[data-lat-cell="${key}"]`);
   if(td){const nh=carrierCell(n,car);if(td.innerHTML!==nh)td.innerHTML=nh;}
  }
 }else if(state.scope==='自定义'){
  const td=tr.querySelector('[data-lat-cell="custom"]');
  if(td){const nh=customSummaryCell(n);if(td.innerHTML!==nh)td.innerHTML=nh;}
 }else{
  const td=tr.querySelector('[data-lat-cell="intl"]');
  if(td){const nh=intlSummaryCell(n);if(td.innerHTML!==nh)td.innerHTML=nh;}
 }
}
function ingestNodes(data){if(!Array.isArray(data.nodes))throw Error('节点响应格式异常');if(data.site&&typeof data.site==='object')applySiteBranding(data.site);if('cn_display' in data)applyCnDisplay(data.cn_display);if('intl_enabled' in data)state.intlEnabled=Boolean(data.intl_enabled);if(data.node_sort&&typeof data.node_sort==='object')state.serverSort={mode:data.node_sort.mode==='manual'?'manual':'auto',by:typeof data.node_sort.by==='string'?data.node_sort.by:'group_region',dir:data.node_sort.dir==='desc'?'desc':'asc'};const prevById=new Map(state.nodes.map(n=>[n.id,n]));const ids=new Set();state.nodes=data.nodes.filter(n=>n&&Number.isSafeInteger(n.id)&&n.id>0&&typeof n.name==='string'&&typeof n.location==='string'&&!ids.has(n.id)&&ids.add(n.id)).map(n=>{const prev=prevById.get(n.id);let metrics=cleanMetrics(n.metrics),metricsAt=stamp(n.metrics_at),probe=cleanProbe(n.management_probe),probeAt=stamp(n.management_probe_at),lastSeen=typeof n.last_seen==='number'?n.last_seen:null,status=['online','offline','pending'].includes(n.status)?n.status:'pending',traffic=n.traffic_summary&&typeof n.traffic_summary==='object'?n.traffic_summary:null,uptime=nonnegative(n.uptime_seconds),quota=cleanTrafficQuota(n.traffic_quota);if(prev&&prev.metrics_at!==null&&(metricsAt===null||prev.metrics_at>metricsAt)){metrics=prev.metrics;metricsAt=prev.metrics_at;if(prev.last_seen!==null&&(lastSeen===null||prev.last_seen>lastSeen)){lastSeen=prev.last_seen;status=prev.status;if(prev.uptime_seconds!==null)uptime=prev.uptime_seconds;}if(prev.traffic_summary)traffic=prev.traffic_summary;if(prev.traffic_quota)quota=prev.traffic_quota;}if(prev&&prev.management_probe_at!==null&&(probeAt===null||prev.management_probe_at>probeAt)){probe=prev.management_probe;probeAt=prev.management_probe_at;}const cnOn='cn_enabled' in n?Boolean(n.cn_enabled):state.cnDisplayPairs.length>0;const built={id:n.id,name:n.name,provider:typeof n.provider==='string'?n.provider:'',group_name:typeof n.group_name==='string'?n.group_name.trim():'',sort_order:Number.isSafeInteger(n.sort_order)?n.sort_order:0,location:n.location,specs:typeof n.specs==='string'?n.specs:'',price:typeof n.price==='string'?n.price:'',os:typeof n.os==='string'?n.os.trim().slice(0,40):'',uptime_seconds:uptime,last_seen:lastSeen,ipv6_configured:typeof n.ipv6_configured==='boolean'?n.ipv6_configured:null,ipv6_egress:typeof n.ipv6_egress==='boolean'?n.ipv6_egress:null,status,metrics,metrics_at:metricsAt,management_probe:probe,management_probe_at:probeAt,hardware:cleanHardware(n.hardware),geo:cleanGeo(n.geo),reports_summary:n.reports_summary&&typeof n.reports_summary==='object'?n.reports_summary:null,network_summary:n.network_summary&&typeof n.network_summary==='object'?n.network_summary:null,traffic_summary:traffic,traffic_quota:quota,block_summary:cleanBlockSummary(n.block_summary),overview_latency:cleanOverviewLatency(n.overview_latency),cn_enabled:cnOn,cn_probe_interval:cnOn&&Number.isInteger(n.cn_probe_interval)&&n.cn_probe_interval>0?n.cn_probe_interval:60};if(prev?.last_live_latency)applyLiveLatencyDelta(built,prev.last_live_latency);built.last_live_latency=prev?.last_live_latency||null;return built;});const valid=new Set(state.nodes.map(n=>n.id));window.LiveObs?.pruneDeletedNodes(valid);state.manual=state.manualSaved?[...new Set([...state.manual.filter(id=>valid.has(id)),...valid])]:[...valid];const prevCmpLen=state.compare.length;state.compare=state.compare.filter(id=>valid.has(id));if(state.compare.length!==prevCmpLen)saveLivePrefs();state.relays=state.relays.filter(id=>valid.has(id));if(state.dest&&!valid.has(Number(state.dest)))state.dest='';if(state.cmpGroup&&!state.nodes.some(n=>n.group_name===state.cmpGroup))state.cmpGroup='';if(state.cmpLoc&&!state.nodes.some(n=>liveMatchLocation(n,state.cmpLoc)))state.cmpLoc='';if(state.group&&!state.nodes.some(n=>n.group_name===state.group))state.group='';if(state.location&&!state.nodes.some(n=>liveMatchLocation(n,state.location)))state.location='';if(!globePose.initialFit&&publishedPlaces().length)centerPublished();}
const NODES_SNAP_KEY='pulse.live.snap.v1';
function saveNodesSnap(data){try{localStorage.setItem(NODES_SNAP_KEY,JSON.stringify({t:Date.now(),d:data}));}catch{}}
function loadNodesSnap(){try{const s=JSON.parse(localStorage.getItem(NODES_SNAP_KEY)||'null');if(!s||typeof s.t!=='number'||!s.d||Date.now()-s.t>6*3600e3)return false;ingestNodes(s.d);if(!state.nodes.length)return false;state.updated=new Date(s.t);state.loading=false;return true;}catch{state.nodes=[];return false;}}
let loading=false, liveLoading=false, silentFailCount=0, retryTimer=0, nodesEtag='', liveEtag='';
let connFails=0,connLost=false;
function syncConnBanner(){
 document.body.classList.toggle('is-conn-lost',connLost);
 let bar=live$('live-conn-bar');
 if(!connLost){bar?.remove();return;}
 if(!bar){bar=document.createElement('div');bar.id='live-conn-bar';bar.className='live-conn-bar';bar.setAttribute('role','alert');bar.innerHTML='<span></span><button type="button" class="btn sm" id="live-conn-retry">立即重试</button>';document.querySelector('.topbar')?.append(bar);}
 const at=state.updated?state.updated.toLocaleTimeString('zh-CN',{hour12:false,hour:'2-digit',minute:'2-digit'}):'';
 bar.firstChild.textContent=at?`连不上服务器，下面是 ${at} 的数据，正在自动重试`:'连不上服务器，正在自动重试';
}
function markConnOk(){connFails=0;if(connLost){connLost=false;syncConnBanner();}}
function markConnFail(){connFails++;if(!connLost&&connFails>=2){connLost=true;syncConnBanner();}}
function friendlyFetchError(err){
 const msg=String(err?.message||'').trim();
 if(!msg||/failed to fetch|networkerror|load failed|fetch|aborted|network/i.test(msg))return '网络暂时连接不上';
 return msg;
}
async function refresh(silent=false){if(loading)return;loading=true;clearTimeout(retryTimer);retryTimer=0;const prevIds=state.nodes.map(n=>n.id).join(',');const hadNodes=state.nodes.length>0;const hadErr=Boolean(state.error);let suppressSilentErr=false,notModified=false;try{const reqHeaders=(hadNodes&&nodesEtag)?{'If-None-Match':nodesEtag}:{};const r=await fetch('/api/nodes',{credentials:'same-origin',cache:'no-store',redirect:'error',headers:reqHeaders});if(r.status===304&&hadNodes){notModified=true;state.updated=new Date();state.error='';silentFailCount=0;}else{if(!r.ok)throw Error('服务暂时不可用（HTTP '+r.status+'）');nodesEtag=r.headers.get('ETag')||'';const data=await r.json();ingestNodes(data);saveNodesSnap(data);state.updated=new Date();state.error='';silentFailCount=0;}markConnOk();}catch(e){markConnFail();const msg=friendlyFetchError(e);if(silent&&hadNodes&&silentFailCount<1){silentFailCount++;suppressSilentErr=true;retryTimer=setTimeout(()=>refresh(true),2500);}else{silentFailCount++;state.error=msg;live$('live-status').textContent=msg;}}finally{loading=false;state.loading=false;if(suppressSilentErr)return;const curIds=state.nodes.map(n=>n.id).join(',');const r=routeFromHash();if(r.view==='compare'&&live$('cmp-body')){if(notModified)window.LiveCompare.refreshDetails();else window.LiveCompare.patchSelection(true);return;}if(silent&&hadNodes){if(notModified&&!hadErr&&!state.error){const upEl=live$('live-updated');if(upEl&&state.updated)upEl.textContent='更新于 '+state.updated.toLocaleTimeString();}else if(r.view==='probe'&&prevIds===curIds){if(state.error&&!isTypingField())render();else if(state.openMenu){patchProbePanel();scheduleGlobe();const upEl=live$('live-updated');if(upEl&&state.updated)upEl.textContent='更新于 '+state.updated.toLocaleTimeString();}else{rerenderList();const upEl=live$('live-updated');if(upEl&&state.updated)upEl.textContent='更新于 '+state.updated.toLocaleTimeString();}}else if(r.view==='monitor'&&prevIds===curIds){if(!window.LiveMonitor?.patchLive(monitorCtx())&&!isTypingField())render();}else if(r.view==='node'){if(!patchNodeDetailLive(r.id)){if(!isTypingField())render();}else{const bc=live$('live-block-card');const cur=nodeById(r.id);if(bc&&cur)bc.outerHTML=renderBlockCard(cur);if(state.tab==='概览')fillOverviewLatency(r.id);}}else if(r.view==='network'){if(prevIds!==curIds&&!window.LiveObs?.obs.netMenu&&!isTypingField())render();}else if(prevIds!==curIds&&!isTypingField()){render();}}else{render();}}}
async function refreshLive(){
 if(sseActive||liveLoading||loading||document.hidden||state.loading||!state.nodes.length||state.drag!==null||globePose.drag||live$('relay-dialog')?.open)return;
 liveLoading=true;
 try{
  const reqHeaders=liveEtag?{'If-None-Match':liveEtag}:{};
  const r=await fetch('/api/nodes/live',{credentials:'same-origin',cache:'no-store',redirect:'error',headers:reqHeaders});
  if(r.status===304){
   markConnOk();
   state.updated=new Date();
   const upEl=live$('live-updated');
   if(upEl)upEl.textContent='更新于 '+state.updated.toLocaleTimeString();
   if(state.error)state.error='';
   return;
  }
  if(!r.ok){markConnFail();return;}
  liveEtag=r.headers.get('ETag')||'';
  const data=await r.json();
  markConnOk();
  if(!sseActive)applyLiveSnapshot(data);
 }catch{
  markConnFail();
 }finally{
  liveLoading=false;
 }
}
function appendLiveHistory(cur){
 if(!cur?.metrics_at)return;
 const entry=historyStore.get(cur.id+':live');
 if(!Array.isArray(entry?.samples))return;
 const {metrics_at,metrics,management_probe_at,management_probe}=cur;
 const sample={seen_at:metrics_at,metrics_at,metrics,management_probe_at,management_probe};
 const points=entry.samples;
 entry.end=Math.max(entry.end||0,metrics_at);
 const cutoff=entry.end-3600;
 if(metrics_at<cutoff)return;
 // Normally append at the tail. A second heartbeat in the same second replaces it.
 let i=points.length;
 while(i&&points[i-1].seen_at>=metrics_at)i--;
 points.splice(i,points[i]?.seen_at===metrics_at?1:0,sample);
 let drop=Math.max(0,points.length-3600);
 while(points[drop]?.seen_at<cutoff)drop++;
 if(drop)points.splice(0,drop);
 updateHistoryViews(cur.id,'live',entry);
}
function patchOverviewLatency(n){
 const card=live$('ov-lat-card'), obs=window.LiveObs;
 if(!card||!obs||Number(card.dataset.ovNode)!==n.id||obs.obs.ovProvMenuOpen||obs.obs.ovCustomMenuOpen)return;
 const tpl=document.createElement('template');
 tpl.innerHTML=obs.renderOverviewLatencyCard(n,state.site,state.family,state.window);
 const next=tpl.content.firstElementChild;
 if(!next){card.remove();return;}
 card.dataset.ovMode=next.dataset.ovMode;
 card.className=next.className;
 card.replaceChildren(...next.childNodes);
}
function applyLiveSnapshot(data){
  if(!Array.isArray(data?.nodes))return;
  const cnDispChanged=('cn_display' in data)&&applyCnDisplay(data.cn_display);
  let intlChanged=false;
  if('intl_enabled' in data&&Boolean(data.intl_enabled)!==state.intlEnabled){
   state.intlEnabled=Boolean(data.intl_enabled);
   intlChanged=true;
  }
  const byId=new Map(state.nodes.map(n=>[n.id,n]));
  if(data.nodes.length!==byId.size||data.nodes.some(x=>!byId.has(x?.id))){
   refresh(true);
   return;
  }
  let statusChanged=cnDispChanged||intlChanged;
  let latConfigChanged=cnDispChanged||intlChanged;
  const latChangedNodes=[];
  for(const u of data.nodes){
   const n=byId.get(u.id);
   if('cn_enabled' in u){
    const nextCnOn=Boolean(u.cn_enabled);
    if(nextCnOn!==n.cn_enabled){
     n.cn_enabled=nextCnOn;
     latConfigChanged=true;
     statusChanged=true;
    }
    const nextIv=nextCnOn&&Number.isInteger(u.cn_probe_interval)&&u.cn_probe_interval>0?u.cn_probe_interval:60;
    if(nextIv!==n.cn_probe_interval){
     n.cn_probe_interval=nextIv;
     latConfigChanged=true;
    }
   }
   if(typeof u.last_seen==='number'||u.last_seen===null)n.last_seen=u.last_seen;
   if(['online','offline','pending'].includes(u.status)&&u.status!==n.status){n.status=u.status;statusChanged=true;}
   if(typeof u.ipv6_configured==='boolean'||u.ipv6_configured===null)n.ipv6_configured=u.ipv6_configured;
   if(typeof u.ipv6_egress==='boolean'||u.ipv6_egress===null)n.ipv6_egress=u.ipv6_egress;
   if(typeof u.uptime_seconds==='number'||u.uptime_seconds===null)n.uptime_seconds=nonnegative(u.uptime_seconds);
   n.metrics=cleanMetrics(u.metrics);
   n.metrics_at=stamp(u.metrics_at);
   n.management_probe=cleanProbe(u.management_probe);
   n.management_probe_at=stamp(u.management_probe_at);
   if(u.traffic_summary&&typeof u.traffic_summary==='object')n.traffic_summary=u.traffic_summary;
   if('traffic_quota' in u)n.traffic_quota=cleanTrafficQuota(u.traffic_quota);
   if(u.live_latency&&typeof u.live_latency==='object'){
    n.last_live_latency=u.live_latency;
    if(applyLiveLatencyDelta(n,u.live_latency))latChangedNodes.push(n);
   }
  }
  state.updated=new Date();
  silentFailCount=0;
  if(state.error)state.error='';
  const rt=routeFromHash();
  if(latConfigChanged&&!isTypingField()&&!state.openMenu){
   render();
   return;
  }
  if(rt.view==='probe'){
   
   patchProbePanel();
   scheduleGlobe();
   const upEl=live$('live-updated');
   if(upEl)upEl.textContent='更新于 '+state.updated.toLocaleTimeString();
   if(statusChanged&&state.status&&!state.openMenu&&state.drag===null){
    rerenderList();
   }else{
    if(statusChanged)for(const n of state.nodes)patchProbeRowStatusDom(n);
    if(latChangedNodes.length&&!state.openMenu&&state.drag===null){
     for(const n of latChangedNodes)patchProbeRowLatencyDom(n);
    }
   }
  }else if(rt.view==='monitor'){
   window.LiveMonitor?.patchLive(monitorCtx());
  }else if(rt.view==='node'){
   patchNodeDetailLive(rt.id);
   if(state.tab==='性能'&&currentRange==='live'&&!document.querySelector('.load-tip.on'))appendLiveHistory(nodeById(rt.id));
   if(state.tab==='概览'){
    const n=latChangedNodes.find(n=>n.id===rt.id);
    if(n)patchOverviewLatency(n);
   }
  }else if(rt.view==='compare'){
   window.LiveCompare.patchLive();
  }
}
let publicStream=null, sseActive=false, publicHideTimer=0, invalidateTimer=0;
let invalidatedPane=null;
function schedulePublicRefresh({scope,node_id}){
 const rt=routeFromHash();
 if(rt.view==='node'&&rt.id===node_id){
  const report=live$('public-reports'), obs=live$('live-obs-pane');
  if(report&&(scope==='reports'||scope===report.dataset.kind))invalidatedPane=report;
  if(obs&&((scope==='route'&&obs.dataset.obsKind==='routes')||
           (scope==='speedtest'&&obs.dataset.obsKind==='speed')))invalidatedPane=obs;
  if(scope==='benchmark'&&live$('live-bench-box'))invalidatedPane=live$('live-bench-box');
 }
 clearTimeout(invalidateTimer);
 invalidateTimer=setTimeout(()=>{
  refresh(true);
  // A tab opened since the event has already requested its own data.
  const pane=invalidatedPane;
  invalidatedPane=null;
  if(!pane?.isConnected)return;
  if(pane.id==='public-reports')fillReports();
  else if(pane.id==='live-obs-pane')fillObsPane(true);
  else fillBenchmarks(Number(pane.dataset.benchNode));
 },250);
}
function setStreamActive(active){
 if(sseActive===active)return;
 sseActive=active;
 patchProbePanel();
}
function stopPublicStream(){
 publicStream?.close();
 publicStream=null;
 setStreamActive(false);
 clearTimeout(invalidateTimer);
 invalidatedPane=null;
}
function startPublicStream(){
 if(publicStream||document.hidden||!window.EventSource)return;
 const stream=publicStream=new EventSource('/api/nodes/stream');
 let requestedInitialNodes=false;
 stream.onopen=()=>{if(stream===publicStream){setStreamActive(true);markConnOk();}};
 stream.onerror=()=>{
  if(stream!==publicStream)return;
  markConnFail();
  setStreamActive(false);
  if(stream.readyState===EventSource.CLOSED)stopPublicStream();
 };
 const listen=(name,handler)=>stream.addEventListener(name,ev=>{
  if(stream!==publicStream)return;
  let data;
  try{data=JSON.parse(ev.data);}catch{return;}
  if(!data||typeof data!=='object')return;
  setStreamActive(true);
  markConnOk();
  handler(data);
 });
 listen('live',data=>{
  if(state.drag!==null||globePose.drag||live$('relay-dialog')?.open)return;
  if(state.loading||!state.nodes.length){
   if(!loading&&(!requestedInitialNodes||data.nodes?.length))refresh(true);
   requestedInitialNodes=true;
   return;
  }
  applyLiveSnapshot(data);
 });
 listen('latency',({node_id,live_latency})=>{
  const n=nodeById(node_id);
  if(!n||!live_latency)return;
  n.last_live_latency=live_latency;
  const changed=applyLiveLatencyDelta(n,live_latency);
  if(routeFromHash().view==='probe')patchProbePanel();
  if(!changed)return;
  state.updated=new Date();
  const rt=routeFromHash();
  if(rt.view==='monitor')window.LiveMonitor?.patchLive(monitorCtx());
  else if(rt.view==='compare')window.LiveCompare.patchLive(n.id);
  else if(rt.view==='probe'&&!state.openMenu&&state.drag===null){
   patchProbeRowLatencyDom(n);
   const updated=live$('live-updated');
   if(updated)updated.textContent='更新于 '+state.updated.toLocaleTimeString();
  }else if(rt.view==='node'&&rt.id===n.id&&state.tab==='概览')patchOverviewLatency(n);
 });
 listen('peer_probe',({src_id,results,at})=>{
  window.LiveObs?.ingestRealtimePeerProbes(src_id,results,at);
  rerenderNetwork();
 });
 listen('invalidate',schedulePublicRefresh);
}
function moveVisible(id,target,after){const visible=filtered().map(n=>n.id);if(!visible.includes(id)||!visible.includes(target)||id===target)return;const ordered=visible.filter(x=>x!==id);ordered.splice(ordered.indexOf(target)+(after?1:0),0,id);const set=new Set(visible);let i=0;state.manual=state.manual.map(x=>set.has(x)?ordered[i++]:x);state.manualSaved=true;try{localStorage.setItem('pulse.live.order',JSON.stringify(state.manual));}catch{}rerenderList();live$('live-status').textContent='排序已保存';}
function bgpClearFocus(){document.querySelectorAll('#live-bgp-canvas .dim,#live-bgp-canvas .on').forEach(el=>el.classList.remove('dim','on'));live$('live-bgp-tip')?.classList.remove('on');}
function bgpPositionTip(target,html){
 const tip=live$('live-bgp-tip'), stage=live$('live-bgp-stage');if(!tip||!stage)return;
 tip.innerHTML=html;
 const r=target.getBoundingClientRect(), s=stage.getBoundingClientRect();
 positionLiveElement(tip,{left:Math.max(8,Math.min(s.width-268,r.left-s.left+r.width/2-120))+'px',top:Math.max(8,Math.min(s.height-96,r.bottom-s.top+8))+'px'});
 tip.classList.add('on');
}
function bgpFocusNode(el){
 const g=reportState.bgpGraph;if(!g)return;
 const asn=Number(el.dataset.bgpNode), anc=bgpAncestors(asn,g.edges);
 const activeEdges=new Set(g.edges.filter(e=>(anc.has(e.from)&&anc.has(e.to))||e.from===asn||e.to===asn).map(e=>e.from+'|'+e.to));
 const activeNodes=new Set(anc);for(const e of g.edges)if(e.from===asn||e.to===asn){activeNodes.add(e.from);activeNodes.add(e.to);}
 document.querySelectorAll('#live-bgp-canvas .live-bgp-node').forEach(n=>{const id=Number(n.dataset.bgpNode);n.classList.toggle('dim',!activeNodes.has(id));n.classList.toggle('on',id===asn);});
 document.querySelectorAll('#live-bgp-canvas .live-bgp-edge').forEach(e=>{const hit=activeEdges.has(e.dataset.bgpEdge);e.classList.toggle('dim',!hit);e.classList.toggle('on',hit);});
 const role={source:'源网络',tier1:'Tier 1',transit:'中转网络'}[el.dataset.tier]||'自治系统';
 bgpPositionTip(el,`<b>AS${liveEsc(asn)}</b>${el.dataset.name?' · '+liveEsc(el.dataset.name):''}<small>${role} · 出现于 ${liveEsc(el.dataset.count)} / ${g.total} 条公开路径</small>`);
}
function bgpFocusEdge(el){
 const g=reportState.bgpGraph;if(!g)return;
 const [u,v]=el.dataset.bgpEdge.split('|').map(Number);
 document.querySelectorAll('#live-bgp-canvas .live-bgp-node').forEach(n=>{const id=Number(n.dataset.bgpNode);n.classList.toggle('dim',id!==u&&id!==v);n.classList.toggle('on',id===u||id===v);});
 document.querySelectorAll('#live-bgp-canvas .live-bgp-edge').forEach(e=>{const hit=e===el;e.classList.toggle('dim',!hit);e.classList.toggle('on',hit);});
 bgpPositionTip(el,`<b>AS${u} → AS${v}</b><small>观测路径 ${liveEsc(el.dataset.count)} / ${g.total} 条（源 → 对等方向）</small>`);
}
document.addEventListener('pointerover',e=>{
 const loadSvg=e.target.closest?.('.load-svg');
 if(loadSvg){handleLoadHover(loadSvg,e.clientX);return;}
 const rowEl=e.target.closest?.('[data-mon-row-key]');
 if(rowEl){window.LiveObs?.highlightSeries(rowEl.dataset.monRowKey);return;}
 const provEl=e.target.closest?.('[data-prov-tip]');
 if(provEl){const tip=live$('obs-cnmap-tip'),stage=live$('obs-cnmap-stage');if(tip&&stage){tip.textContent=provEl.dataset.provTip;const r=provEl.getBoundingClientRect(),s=stage.getBoundingClientRect();positionLiveElement(tip,{left:Math.max(8,Math.min(s.width-300,r.left-s.left+r.width/2-135))+'px',top:Math.max(8,Math.min(s.height-64,r.top-s.top-42))+'px'});tip.classList.add('on');}return;}
 const tipEl=e.target.closest?.('[data-net-tip]');
 if(tipEl){const tip=live$('net-map-tip'),stage=live$('net-map-stage');if(tip&&stage){tip.textContent=tipEl.dataset.netTip;const r=tipEl.getBoundingClientRect(),s=stage.getBoundingClientRect();positionLiveElement(tip,{left:Math.max(8,Math.min(s.width-260,r.left-s.left+r.width/2-120))+'px',top:Math.max(8,Math.min(s.height-56,r.bottom-s.top+8))+'px'});tip.classList.add('on');}return;}
 if(reportState.bgpPan.drag)return;const n=e.target.closest?.('.live-bgp-node');if(n){bgpFocusNode(n);return;}const edge=e.target.closest?.('.live-bgp-edge');if(edge)bgpFocusEdge(edge);
});
document.addEventListener('pointerout',e=>{
 if(e.target.closest?.('#cmp-chart-svg')&&!e.relatedTarget?.closest?.('#cmp-chart-svg'))window.LiveCompare.clearHover();
 if(e.target.closest?.('.load-svg')&&!e.relatedTarget?.closest?.('.load-svg')){clearLoadHover();return;}
 if(e.target.closest?.('[data-mon-row-key]')){window.LiveObs?.highlightSeries('');return;}
 if(e.target.closest?.('#mon-chart-svg')&&!e.relatedTarget?.closest?.('#mon-chart-svg')){window.LiveObs?.clearChartHover();return;}
 if(e.target.closest?.('[data-prov-tip]')){live$('obs-cnmap-tip')?.classList.remove('on');return;}
 if(e.target.closest?.('[data-net-tip]')){live$('net-map-tip')?.classList.remove('on');return;}
 if(e.target.closest?.('.live-bgp-node,.live-bgp-edge'))bgpClearFocus();
});
document.addEventListener('focusin',e=>{const n=e.target.closest?.('.live-bgp-node');if(n)bgpFocusNode(n);});
document.addEventListener('focusout',e=>{if(e.target.closest?.('.live-bgp-node'))bgpClearFocus();});
document.addEventListener('pointerdown',e=>{
 const slEl=e.target.closest?.('[data-mon-sl]');
 if(slEl&&e.button===0){
  const track=live$('mon-slider-track');
  if(track&&window.LiveObs){
   e.preventDefault();
   try{slEl.setPointerCapture?.(e.pointerId);}catch{}
   window.LiveObs.startSliderDrag(slEl.dataset.monSl,track,e.clientX);
  }
  return;
 }
 const stage=e.target.closest?.('#live-bgp-stage');if(!stage||e.button!==0||e.target.closest('.live-bgp-ctl'))return;
 stage.setPointerCapture?.(e.pointerId);
 reportState.bgpPan.drag={id:e.pointerId,x:e.clientX,y:e.clientY,px:reportState.bgpPan.x,py:reportState.bgpPan.y};
 stage.classList.add('is-panning');bgpClearFocus();
});
document.addEventListener('pointermove',e=>{
 if(window.LiveObs?.obs.sliderDrag){window.LiveObs.moveSliderDrag(e.clientX);return;}
 const loadSvg=e.target.closest?.('.load-svg');
 if(loadSvg){handleLoadHover(loadSvg,e.clientX);return;}
 if(e.target.closest?.('#cmp-chart-svg')){window.LiveCompare.hover(e.clientX);return;}
 const monSvg=e.target.closest?.('#mon-chart-svg');
 if(monSvg){window.LiveObs?.handleChartHover(monSvg,e.clientX,e.clientY);return;}
 const spdBox=e.target.closest?.('.spd-bar-box');
 if(spdBox){
  document.querySelectorAll('.spd-tip.on').forEach(el=>{if(el.parentElement!==spdBox)el.classList.remove('on');});
  window.LiveObs?.handleSpeedBarHover(spdBox,e.clientX);
  return;
 }
 document.querySelectorAll('.spd-tip.on').forEach(el=>el.classList.remove('on'));
 const d=reportState.bgpPan.drag;if(!d||d.id!==e.pointerId)return;
 reportState.bgpPan.x=d.px+(e.clientX-d.x);
 reportState.bgpPan.y=d.py+(e.clientY-d.y);
 bgpApplyTransform();
});
for(const ev of ['pointerup','pointercancel','lostpointercapture'])document.addEventListener(ev,e=>{
 if(window.LiveObs?.obs.sliderDrag){window.LiveObs.endSliderDrag();}
 if(reportState.bgpPan.drag?.id===e.pointerId){reportState.bgpPan.drag=null;live$('live-bgp-stage')?.classList.remove('is-panning');}
});
document.addEventListener('wheel',e=>{
 const monSvg=e.target.closest?.('#mon-chart-svg');
 if(monSvg&&window.LiveObs){window.LiveObs.handleChartWheel(monSvg,e);return;}
 const stage=e.target.closest?.('#live-bgp-stage');if(!stage||!reportState.bgpGraph)return;
 e.preventDefault();
 const r=stage.getBoundingClientRect();
 bgpZoomAt(e.deltaY<0?1.14:1/1.14,e.clientX-r.left,e.clientY-r.top);
},{passive:false});
window.addEventListener('resize',()=>{clampOpenPopups();scheduleGlobe();if(live$('live-bgp-stage')&&reportState.bgpGraph)bgpFitView();});
document.addEventListener('click',e=>{
if(window.LiveCompare.handleClick(e.target))return;
const pickerAction=e.target.closest('[data-detail-sw-toggle],[data-detail-pick-node]');
if(state.detailPickerOpen&&!pickerAction&&!e.target.closest('.detail-sw-dd')){setDetailPicker(false);render();}
if((window.LiveObs?.obs.pinMenuOpen||window.LiveObs?.obs.provMenuOpen||window.LiveObs?.obs.routeProvMenuOpen||window.LiveObs?.obs.routeProtoMenuOpen||window.LiveObs?.obs.speedProvMenuOpen)&&!e.target.closest('.mon-dd-box')){window.LiveObs.obs.pinMenuOpen=false;window.LiveObs.obs.provMenuOpen=false;window.LiveObs.obs.routeProvMenuOpen=false;window.LiveObs.obs.routeProtoMenuOpen=false;window.LiveObs.obs.speedProvMenuOpen=false;fillObsPane();}
if((window.LiveObs?.obs.ovProvMenuOpen||window.LiveObs?.obs.ovCustomMenuOpen)&&!e.target.closest('.mon-dd-box')){window.LiveObs.obs.ovProvMenuOpen=false;window.LiveObs.obs.ovCustomMenuOpen=false;if(!pickerAction)render();}
if(pickerAction){
 if(pickerAction.hasAttribute('data-detail-sw-toggle')){
  setDetailPicker(!state.detailPickerOpen);
  render();
  if(state.detailPickerOpen)requestAnimationFrame(()=>document.querySelector('.detail-pop-item.on')?.scrollIntoView({block:'nearest'}));
  return;
 }
 const targetId=Number(pickerAction.dataset.detailPickNode);
 setDetailPicker(false);
 if(targetId===routeFromHash().id||!nodeById(targetId)){render();return;}
 const nextHash=nodeHashForTab(targetId,state.tab);
 pendingHashTab=state.tab;
 location.hash=nextHash.slice(1);
 return;
}
if(window.LiveObs?.obs.netMenu&&!e.target.closest('.net-dd-box')){window.LiveObs.obs.netMenu='';render();}
if(state.openMenu&&!e.target.closest('.home-dd-wrap')){state.openMenu='';render();}
if(routeFromHash().view==='monitor'&&window.LiveMonitor?.handleClick(e,monitorCtx(),{rerender:render,setProvince:p=>{setHomeTempProvince(p);window.LiveObs?.syncFromSite(state.site,state.family,state.window);render();},setFamily:f=>{state.family=f;saveLivePrefs();window.LiveObs?.syncFromSite(state.site,state.family,state.window);render();}}))return;
const t=e.target.closest('button,a,[data-map-city],[data-obs-pick-prov],[data-select-chain]');if(!t)return;
if(t.hasAttribute('data-toggle-menu')){const m=t.dataset.toggleMenu;state.openMenu=state.openMenu===m?'':m;render();return;}
if(t.hasAttribute('data-home-pick-prov')){setHomeTempProvince(t.dataset.homePickProv);state.openMenu='';window.LiveObs?.syncFromSite(state.site,state.family,state.window);render();return;}
if(t.hasAttribute('data-pick-location')){state.location=t.dataset.pickLocation;state.openMenu='';if(state.location&&state.location.startsWith('country:')){const c=publishedCountries().find(x=>x.key===state.location);if(c)turnGlobe(c.lon,c.lat);}else if(!state.location)resetMapView();render();return;}
if(t.hasAttribute('data-pick-country')){
 const key=t.dataset.pickCountry;
 state.location=state.location===key?'':key;
 const country=publishedCountries().find(c=>c.key===state.location);
 if(country)turnGlobe(country.lon,country.lat);
 else centerPublished();
 render();
 return;
}
if(t.hasAttribute('data-pick-group')){const g=t.dataset.pickGroup;state.group=g&&state.group===g?'':g;state.openMenu='';render();return;}
if(t.hasAttribute('data-clear-tax')){state.location='';state.group='';centerPublished();render();return;}
if(t.hasAttribute('data-pick-sort')){const next=t.dataset.pickSort;if(next==='manual'&&!state.manualSaved){state.manual=state.nodes.map(n=>n.id);}state.sort=next;state.openMenu='';saveLivePrefs();render();return;}
if(t.hasAttribute('data-th-sort')){const key=t.dataset.thSort;if(state.sort!==key){state.sort=key;state.sortDir='asc';}else if(state.sortDir==='asc'){state.sortDir='desc';}else{state.sort='default';state.sortDir='asc';}state.openMenu='';saveLivePrefs();render();return;}
if(t.hasAttribute('data-toggle-sort-dir')){state.sortDir=state.sortDir==='asc'?'desc':'asc';if(state.sort==='default'||state.sort==='manual')state.sort='name';saveLivePrefs();render();return;}
if(t.hasAttribute('data-reset-manual')){state.manual=state.nodes.map(n=>n.id);state.manualSaved=false;state.sort='default';state.sortDir='asc';state.openMenu='';try{localStorage.removeItem('pulse.live.order');}catch{}saveLivePrefs();render();return;}
if(t.hasAttribute('data-live-move')){const id=+t.dataset.liveMoveId, dir=t.dataset.liveMove, rows=filtered(), idx=rows.findIndex(n=>n.id===id), dst=rows[idx+(dir==='down'?1:-1)];if(dst)moveVisible(id,dst.id,dir==='down');return;}
if(t.hasAttribute('data-pick-view')){state.view=t.dataset.pickView;state.openMenu='';saveLivePrefs();render();return;}
if(t.hasAttribute('data-ov-prov-toggle')){window.LiveObs.obs.ovProvMenuOpen=!window.LiveObs.obs.ovProvMenuOpen;window.LiveObs.obs.ovCustomMenuOpen=false;render();return;}
if(t.hasAttribute('data-ov-pick-prov')){window.LiveObs.setTempOverviewProv(t.dataset.ovPickProv);render();return;}
if(t.hasAttribute('data-ov-lat-mode')){const [nid,mode]=t.dataset.ovLatMode.split(':');window.LiveObs.setOverviewMode(nid,mode);render();return;}
if(t.hasAttribute('data-ov-custom-toggle')){window.LiveObs.obs.ovCustomMenuOpen=!window.LiveObs.obs.ovCustomMenuOpen;window.LiveObs.obs.ovProvMenuOpen=false;render();return;}
if(t.hasAttribute('data-ov-pick-custom')){const [nid,spec]=t.dataset.ovPickCustom.split(':');window.LiveObs.pickOverviewCustom(nid,spec);render();return;}
if(t.hasAttribute('data-ov-jump-detail')){const mode=t.dataset.ovJumpDetail;if(mode==='custom')window.LiveObs?.openCustomLatency();else if(window.LiveObs){window.LiveObs.obs.latSource='cn';window.LiveObs.setTempLatencyProv(window.LiveObs.obs.tempOvProv);window.LiveObs.syncFromSite(state.site,state.family,state.window);}state.tab='延迟';const r=routeFromHash();if(r.view==='node'){try{history.replaceState(null,'',nodeHashForTab(r.id,'延迟'));}catch{}}render();return;}
if(t.hasAttribute('data-quick-site')){setHomeTempProvince(state.tempSite===t.dataset.quickSite?'':t.dataset.quickSite);state.openMenu='';window.LiveObs?.syncFromSite(state.site,state.family,state.window);render();return;}
if(t.hasAttribute('data-jump-route')){const [nid,reg,car,fam]=t.dataset.jumpRoute.split('|');window.LiveObs?.openRouteFor(reg,car,fam);state.tab='路由';const targetHash=nodeHashForTab(nid,'路由');if(location.hash===targetHash){render();window.scrollTo(0,0);}else{pendingHashTab='路由';location.hash=targetHash.slice(1);}return;}
if(t.hasAttribute('data-jump-custom')){const nid=t.dataset.jumpCustom;window.LiveObs?.openCustomLatency();state.tab='延迟';const targetHash=nodeHashForTab(nid,'延迟');if(location.hash===targetHash){render();window.scrollTo(0,0);}else{pendingHashTab='延迟';location.hash=targetHash.slice(1);}return;}
if(t.hasAttribute('data-jump-block')){const nid=t.dataset.jumpBlock;state.tab='IP 质量';const targetHash=nodeHashForTab(nid,'IP 质量');if(location.hash===targetHash){render();live$('live-block-card')?.scrollIntoView({behavior:'smooth',block:'start'});}else{pendingHashTab='IP 质量';location.hash=targetHash.slice(1);}return;}
if(t.hasAttribute('data-obs-lat-source')){window.LiveObs.obs.latSource=t.dataset.obsLatSource;window.LiveObs.resetZoom();fillObsPane();return;}
if(t.hasAttribute('data-obs-cn-toggle')){window.LiveObs.toggleCnCheckedSeries(t.dataset.obsCnToggle);fillObsPane();return;}
if(t.hasAttribute('data-obs-custom-toggle')){window.LiveObs.toggleCustomSeries(t.dataset.obsCustomToggle);fillObsPane();return;}
if(t.hasAttribute('data-obs-custom-toggle-all')){const r=routeFromHash();if(r.view==='node'){window.LiveObs.setCustomAllVisible(r.id,t.dataset.obsCustomToggleAll==='show');fillObsPane();}return;}
if(t.hasAttribute('data-obs-lat-range')){window.LiveObs.obs.latRange=t.dataset.obsLatRange;window.LiveObs.resetZoom();fillObsPane();return;}
if(t.hasAttribute('data-switch-global-v4')){state.family='IPv4';saveLivePrefs();window.LiveObs?.syncFromSite(state.site,state.family,state.window);render();return;}
if(t.hasAttribute('data-obs-lat-family')){window.LiveObs.obs.latFamily=t.dataset.obsLatFamily;window.LiveObs.resetZoom();fillObsPane();return;}
if(t.hasAttribute('data-obs-quick-prov')){window.LiveObs.setTempLatencyProv(t.dataset.obsQuickProv);window.LiveObs.resetZoom();fillObsPane();return;}
if(t.hasAttribute('data-obs-prov-toggle')){window.LiveObs.obs.provMenuOpen=!window.LiveObs.obs.provMenuOpen;window.LiveObs.obs.pinMenuOpen=false;fillObsPane();return;}
if(t.hasAttribute('data-obs-select-prov')){window.LiveObs.setTempLatencyProv(t.dataset.obsSelectProv);window.LiveObs.resetZoom();fillObsPane();return;}
if(t.hasAttribute('data-obs-pin-toggle')){window.LiveObs.obs.pinMenuOpen=!window.LiveObs.obs.pinMenuOpen;window.LiveObs.obs.provMenuOpen=false;fillObsPane();return;}
if(t.hasAttribute('data-obs-pin-cell')){const [reg,car]=t.dataset.obsPinCell.split('|');window.LiveObs.togglePin(reg,car);fillObsPane();return;}
if(t.hasAttribute('data-obs-pin-add-all')){window.LiveObs.addPinAll(t.dataset.obsPinAddAll);fillObsPane();return;}
if(t.hasAttribute('data-obs-pin-remove')){window.LiveObs.removePin(+t.dataset.obsPinRemove);fillObsPane();return;}
if(t.hasAttribute('data-obs-ymode-cycle')){window.LiveObs.cycleYMode();fillObsPane();return;}
if(t.hasAttribute('data-obs-ymode-set')){window.LiveObs.obs.yMode=t.dataset.obsYmodeSet;fillObsPane();return;}
if(t.hasAttribute('data-obs-lat-metric')){const v=t.dataset.obsLatMetric;if(['latency','loss'].includes(v)){window.LiveObs.obs.latMetric=v;fillObsPane();}return;}
if(t.hasAttribute('data-obs-zoom-reset')){window.LiveObs.resetZoom();window.LiveObs.redrawZoomedChart();return;}
if(t.hasAttribute('data-obs-toggle-opt')){const k=t.dataset.obsToggleOpt;if(['smooth','connectGaps','showExtrema'].includes(k)){window.LiveObs.obs[k]=!window.LiveObs.obs[k];fillObsPane();}return;}
if(t.hasAttribute('data-obs-toggle-carrier')){const c=t.dataset.obsToggleCarrier,s=window.LiveObs.obs.latCarriers;if(s.has(c)&&(s.size+window.LiveObs.obs.pinned.length)>1)s.delete(c);else s.add(c);fillObsPane();return;}
if(t.hasAttribute('data-obs-map-carrier')){window.LiveObs.obs.mapCarrier=t.dataset.obsMapCarrier;fillObsPane();return;}
if(t.hasAttribute('data-obs-map-window')){window.LiveObs.obs.mapWindow=t.dataset.obsMapWindow;fillObsPane();return;}
if(t.hasAttribute('data-obs-pick-prov')){const p=t.dataset.obsPickProv;if(t.classList.contains('has-data')){window.LiveObs.setTempLatencyProv(p);fillObsPane();}return;}
if(t.hasAttribute('data-obs-speed-dir')){window.LiveObs.obs.speedDir=t.dataset.obsSpeedDir;fillObsPane();return;}
if(t.hasAttribute('data-obs-speed-prov-toggle')){window.LiveObs.obs.speedProvMenuOpen=!window.LiveObs.obs.speedProvMenuOpen;fillObsPane();return;}
if(t.hasAttribute('data-obs-speed-region')){window.LiveObs.obs.speedRegion=t.dataset.obsSpeedRegion;window.LiveObs.obs.speedProvMenuOpen=false;fillObsPane();return;}
if(t.hasAttribute('data-obs-speed-carrier')){window.LiveObs.obs.speedCarrier=t.dataset.obsSpeedCarrier;fillObsPane();return;}
if(t.hasAttribute('data-obs-speed-round')){const act=t.dataset.obsSpeedRound;if(act==='latest')window.LiveObs.obs.speedRoundOffset=0;else if(act==='prev')window.LiveObs.obs.speedRoundOffset++;else if(act==='next')window.LiveObs.obs.speedRoundOffset=Math.max(0,window.LiveObs.obs.speedRoundOffset-1);fillObsPane();return;}
if(t.hasAttribute('data-obs-intl-family')){window.LiveObs.obs.intlFamily=t.dataset.obsIntlFamily;window.LiveObs.obs.intlRoundOffset=0;fillObsPane();return;}
if(t.hasAttribute('data-obs-intl-group')){window.LiveObs.obs.intlGroup=t.dataset.obsIntlGroup;window.LiveObs.obs.intlRoundOffset=0;fillObsPane();return;}
if(t.hasAttribute('data-obs-intl-round')){const act=t.dataset.obsIntlRound;if(act==='latest')window.LiveObs.obs.intlRoundOffset=0;else if(act==='prev')window.LiveObs.obs.intlRoundOffset++;else if(act==='next')window.LiveObs.obs.intlRoundOffset=Math.max(0,window.LiveObs.obs.intlRoundOffset-1);fillObsPane();return;}
if(t.hasAttribute('data-obs-route-dir')){window.LiveObs.obs.routeDir=t.dataset.obsRouteDir;window.LiveObs.obs.routeProto='tcp';window.LiveObs.obs.routeFamily='ipv4';window.LiveObs.obs.routeProvMenuOpen=false;window.LiveObs.obs.routeProtoMenuOpen=false;fillObsPane();return;}
if(t.hasAttribute('data-obs-route-mode')){window.LiveObs.obs.routeMode=t.dataset.obsRouteMode;fillObsPane();return;}
if(t.hasAttribute('data-obs-route-proto-toggle')){window.LiveObs.obs.routeProtoMenuOpen=!window.LiveObs.obs.routeProtoMenuOpen;window.LiveObs.obs.routeProvMenuOpen=false;fillObsPane();return;}
if(t.hasAttribute('data-obs-route-combo')){const [pr,fm]=t.dataset.obsRouteCombo.split(':');window.LiveObs.obs.routeProto=pr;window.LiveObs.obs.routeFamily=fm;window.LiveObs.obs.routeProtoMenuOpen=false;fillObsPane();return;}
if(t.hasAttribute('data-obs-route-prov-toggle')){window.LiveObs.obs.routeProvMenuOpen=!window.LiveObs.obs.routeProvMenuOpen;window.LiveObs.obs.routeProtoMenuOpen=false;fillObsPane();return;}
if(t.hasAttribute('data-obs-route-prov')){window.LiveObs.obs.routeRegion=t.dataset.obsRouteProv;window.LiveObs.obs.routeCarrier='';window.LiveObs.obs.routeProvMenuOpen=false;fillObsPane();return;}
if(t.hasAttribute('data-obs-route-proto')){window.LiveObs.obs.routeProto=t.dataset.obsRouteProto;fillObsPane();return;}
if(t.hasAttribute('data-obs-route-family')){window.LiveObs.obs.routeFamily=t.dataset.obsRouteFamily;fillObsPane();return;}
if(t.hasAttribute('data-obs-route-carrier')){window.LiveObs.obs.routeCarrier=t.dataset.obsRouteCarrier;fillObsPane();return;}
if(t.hasAttribute('data-obs-rc-toggle')){window.LiveObs.obs.routeChangesExpanded=!window.LiveObs.obs.routeChangesExpanded;fillObsPane();return;}
if(t.hasAttribute('data-net-menu-toggle')){const m=t.dataset.netMenuToggle,cid=Number(m.split(':')[1]);window.LiveObs.obs.netMenu=window.LiveObs.obs.netMenu===m?'':m;if(cid){window.LiveObs.obs.activeChain=cid;window.LiveObs.saveChains();}render();return;}
if(t.hasAttribute('data-net-pick-origin')){const idx=t.dataset.netPickOrigin.indexOf(':'),cid=Number(t.dataset.netPickOrigin.slice(0,idx)),val=t.dataset.netPickOrigin.slice(idx+1);const c=window.LiveObs.obs.chains.find(x=>x.id===cid);if(c){c.origin=val;window.LiveObs.obs.activeChain=c.id;}window.LiveObs.obs.netMenu='';window.LiveObs.saveChains();render();return;}
if(t.hasAttribute('data-net-pick-carrier')){const idx=t.dataset.netPickCarrier.indexOf(':'),cid=Number(t.dataset.netPickCarrier.slice(0,idx)),val=t.dataset.netPickCarrier.slice(idx+1);const c=window.LiveObs.obs.chains.find(x=>x.id===cid);if(c){c.carrier=val;window.LiveObs.obs.activeChain=c.id;}window.LiveObs.obs.netMenu='';window.LiveObs.saveChains();render();return;}
if(t.hasAttribute('data-net-pick-dest')){const idx=t.dataset.netPickDest.indexOf(':'),cid=Number(t.dataset.netPickDest.slice(0,idx)),val=t.dataset.netPickDest.slice(idx+1);const c=window.LiveObs.obs.chains.find(x=>x.id===cid);if(c){c.dest=val;c.destFamily='ipv4';if(val)c.hops=c.hops.filter(id=>id!==Number(val));window.LiveObs.obs.activeChain=c.id;}window.LiveObs.obs.netMenu='';window.LiveObs.saveChains();render();return;}
if(t.id==='net-add-chain'){const O=window.LiveObs.obs;if(O.chains.length<3){const cur=O.chains.find(c=>c.id===O.activeChain)||O.chains[0];const nid=O.nextChainId++;O.chains.push({id:nid,origin:cur.origin,carrier:cur.carrier,hops:[],dest:cur.dest,destFamily:cur.destFamily,hopFamily:{}});O.activeChain=nid;O.netMenu='';window.LiveObs.saveChains();render();}return;}
if(t.hasAttribute('data-remove-chain')){const O=window.LiveObs.obs,cid=+t.dataset.removeChain;if(O.chains.length>1){O.chains=O.chains.filter(c=>c.id!==cid);if(O.activeChain===cid)O.activeChain=O.chains[0].id;O.netMenu='';window.LiveObs.saveChains();render();}return;}
if(t.hasAttribute('data-reprobe-chain')){window.LiveObs?.syncPeerProbes(networkCtx(),rerenderNetwork,+t.dataset.reprobeChain);return;}
if(t.hasAttribute('data-clear-chain')){const c=window.LiveObs.obs.chains.find(x=>x.id===+t.dataset.clearChain);if(c){Object.assign(c,{origin:'',carrier:'',hops:[],dest:'',destFamily:'ipv4',hopFamily:{}});window.LiveObs.obs.netMenu='';window.LiveObs.saveChains();render();}return;}
if(t.hasAttribute('data-chain-pick')){const cid=+t.dataset.chainPick,c=window.LiveObs.obs.chains.find(x=>x.id===cid);if(c){window.LiveObs.obs.pickerChain=cid;window.LiveObs.obs.activeChain=cid;draft=[...c.hops];live$('relay-search').value='';renderRelayPicker();live$('relay-dialog').showModal();live$('relay-search').focus();}return;}
if(t.hasAttribute('data-chain-fam')){const [cid,nid]=t.dataset.chainFam.split(':').map(Number),c=window.LiveObs.obs.chains.find(x=>x.id===cid);if(c){c.hopFamily[nid]=(c.hopFamily[nid]||'ipv4')==='ipv4'?'ipv6':'ipv4';window.LiveObs.saveChains();render();}return;}
if(t.hasAttribute('data-chain-dest-fam')){const c=window.LiveObs.obs.chains.find(x=>x.id===+t.dataset.chainDestFam);if(c){c.destFamily=c.destFamily==='ipv4'?'ipv6':'ipv4';window.LiveObs.saveChains();render();}return;}
if(t.hasAttribute('data-chain-clear-dest')){const c=window.LiveObs.obs.chains.find(x=>x.id===+t.dataset.chainClearDest);if(c){c.dest='';window.LiveObs.saveChains();render();}return;}
if(t.hasAttribute('data-chain-del')){const [cid,nid]=t.dataset.chainDel.split(':').map(Number),c=window.LiveObs.obs.chains.find(x=>x.id===cid);if(c){c.hops=c.hops.filter(x=>x!==nid);window.LiveObs.saveChains();render();}return;}
if(t.hasAttribute('data-chain-up')){const [cid,nid]=t.dataset.chainUp.split(':').map(Number),c=window.LiveObs.obs.chains.find(x=>x.id===cid);if(c){const i=c.hops.indexOf(nid);if(i>0)[c.hops[i-1],c.hops[i]]=[c.hops[i],c.hops[i-1]];window.LiveObs.saveChains();render();}return;}
if(t.hasAttribute('data-net-map')){const m=t.dataset.netMap;if(m==='full'){live$('net-map-stage')?.classList.toggle('is-full');return;}window.LiveObs.obs.mapOverview=!window.LiveObs.obs.mapOverview;window.LiveObs.saveChains();render();return;}
if(t.hasAttribute('data-select-chain')&&!e.target.closest('button,select')){const cid=+t.dataset.selectChain;if(window.LiveObs.obs.activeChain!==cid){window.LiveObs.obs.activeChain=cid;window.LiveObs.saveChains();render();}return;}
if(t.hasAttribute('data-report-family')){const f=t.dataset.reportFamily;if(['ipv4','ipv6'].includes(f)){reportState.family=f;paintReportsBox();}return;}
if(t.hasAttribute('data-ipq-view')){const v=t.dataset.ipqView;if(['terminal','card'].includes(v)){reportState.ipqView=v;paintReportsBox();}return;}
if(t.hasAttribute('data-bench-tab')){benchState.tab=t.dataset.benchTab;benchState.tabManual=true;paintBenchBox();return;}
if(t.hasAttribute('data-bench-block')){benchState.diskBlock=t.dataset.benchBlock;paintBenchBox();return;}
if(t.hasAttribute('data-bench-dmode')){benchState.diskMode=t.dataset.benchDmode;paintBenchBox();return;}if(t.hasAttribute('data-bgp-ctl')){const a=t.dataset.bgpCtl;if(a==='full'){live$('live-bgp-stage')?.classList.toggle('is-full');requestAnimationFrame(bgpFitView);return;}if(a==='reset'){bgpFitView();return;}bgpZoomAt(a==='in'?1.2:1/1.2);return;}if(t.hasAttribute('data-map-group')){zoomToPlaces(t.dataset.mapGroup.split('|'));return;}if(t.hasAttribute('data-map-location')){const v=t.dataset.mapLocation,place=publishedPlaces().find(p=>p.key===v);if(!place)return;const next=state.location===v?'':v;state.location=next;if(next)turnGlobe(place.lon,place.lat);else resetMapView();render();return;}if(t.hasAttribute('data-setting')){const k=t.dataset.setting,v=t.dataset.value;if(['family','window','scope'].includes(k)){state[k]=v;saveLivePrefs();window.LiveObs?.syncFromSite(state.site,state.family,state.window);}render();return;}if(t.hasAttribute('data-history-range-select')){if(Object.hasOwn(rangeDelta,t.dataset.historyRangeSelect)){currentRange=t.dataset.historyRangeSelect;render();document.querySelector('[data-history-range-select="'+currentRange+'"]')?.focus();}return;}if(t.id==='live-history-refresh'){const r=routeFromHash();if(r.view==='node'){requestHistory(r.id,currentRange,true);render();}return;}if(t.hasAttribute('data-detail-tab')){state.tab=t.dataset.detailTab;if(state.tab==='延迟')window.LiveObs?.syncFromSite(state.site,state.family,state.window);const r=routeFromHash();if(r.view==='node'){try{history.replaceState(null,'',nodeHashForTab(r.id,state.tab));}catch{}}render();return;}if(t.id==='live-globe-zoom-in'){zoomMapAt(1.35);return;}if(t.id==='live-globe-zoom-out'){zoomMapAt(1/1.35);return;}if(t.id==='live-globe-reset'){resetMapView();return;}if(t.id==='live-refresh'||t.id==='live-conn-retry')refresh();if(t.id==='relay-close')live$('relay-dialog').close();if(t.id==='relay-apply'){const c=window.LiveObs?.obs.chains.find(x=>x.id===window.LiveObs.obs.pickerChain);if(c){c.hops=draft.filter(id=>id!==Number(c.dest)&&nodeById(id));window.LiveObs.saveChains();}live$('relay-dialog').close();render();}});
document.addEventListener('input',e=>{
 if(e.target.id==='detail-node-search'){
  state.detailPickerQuery=e.target.value;
  const list=live$('detail-node-pop-list'), cur=nodeById(routeFromHash().id);
  if(list&&cur)list.innerHTML=detailNodeOptions(cur,switchableNodes());
  return;
 }
 if(window.LiveCompare.handleInput(e.target))return;
 if(window.LiveMonitor?.handleInput(e,monitorCtx()))return;if(e.target.id==='live-search'){state.q=e.target.value;rerenderList();}if(e.target.id==='relay-search')renderRelayPicker();});
document.addEventListener('change',e=>{const t=e.target;
if(t.id==='obs-lat-region'){window.LiveObs.obs.latRegion=t.value;fillObsPane();return;}
if(t.id==='obs-pin-region'){window.LiveObs.obs.pinDraftRegion=t.value;fillObsPane();return;}
if(t.id==='obs-route-region'){window.LiveObs.obs.routeRegion=t.value;window.LiveObs.obs.routeCarrier='';fillObsPane();return;}
if(t.hasAttribute('data-chain-origin')){const c=window.LiveObs.obs.chains.find(x=>x.id===+t.dataset.chainOrigin);if(c){c.origin=t.value;window.LiveObs.obs.activeChain=c.id;window.LiveObs.saveChains();render();}return;}
if(t.hasAttribute('data-chain-carrier')){const c=window.LiveObs.obs.chains.find(x=>x.id===+t.dataset.chainCarrier);if(c){c.carrier=t.value;window.LiveObs.obs.activeChain=c.id;window.LiveObs.saveChains();render();}return;}
if(t.hasAttribute('data-chain-dest')){const c=window.LiveObs.obs.chains.find(x=>x.id===+t.dataset.chainDest);if(c){c.dest=t.value;c.destFamily='ipv4';c.hops=c.hops.filter(id=>id!==Number(t.value));window.LiveObs.obs.activeChain=c.id;window.LiveObs.saveChains();render();}return;}
if(t.hasAttribute('data-relay-id')){const id=+t.dataset.relayId;if(t.checked&&!draft.includes(id))draft.push(id);if(!t.checked)draft=draft.filter(x=>x!==id);live$('relay-count').textContent=`已选 ${draft.length} 台`;return;}const key={'live-location':'location','live-state':'status','live-sort':'sort','live-site':'site','live-view':'view'}[t.id];if(key){state[key]=t.value;if(['sort','site','view'].includes(key))saveLivePrefs();if(key==='site')window.LiveObs?.syncFromSite(state.site,state.family,state.window);render();}});
document.addEventListener('keydown',e=>{
 if(e.key==='Escape'&&!e.isComposing&&state.detailPickerOpen){
  e.preventDefault();
  setDetailPicker(false);
  render();
  document.querySelector('[data-detail-sw-toggle]')?.focus({preventScroll:true});
  return;
 }
 if(e.key==='Escape'&&!e.isComposing&&window.LiveCompare.escape()){e.preventDefault();return;}
 if(e.key==='Escape'&&(state.openMenu||window.LiveMonitor?.state.openMenu||window.LiveObs?.obs.netMenu||window.LiveObs?.obs.pinMenuOpen||window.LiveObs?.obs.provMenuOpen||window.LiveObs?.obs.ovProvMenuOpen||window.LiveObs?.obs.ovCustomMenuOpen||window.LiveObs?.obs.routeProvMenuOpen||window.LiveObs?.obs.routeProtoMenuOpen||window.LiveObs?.obs.speedProvMenuOpen)){const wasKm=!!window.LiveMonitor?.closeMenus();const wasHome=!!state.openMenu;state.openMenu='';const wasOv=!!window.LiveObs?.obs.ovProvMenuOpen||!!window.LiveObs?.obs.ovCustomMenuOpen||!!window.LiveObs?.obs.netMenu;if(window.LiveObs){window.LiveObs.obs.pinMenuOpen=false;window.LiveObs.obs.provMenuOpen=false;window.LiveObs.obs.ovProvMenuOpen=false;window.LiveObs.obs.ovCustomMenuOpen=false;window.LiveObs.obs.routeProvMenuOpen=false;window.LiveObs.obs.routeProtoMenuOpen=false;window.LiveObs.obs.speedProvMenuOpen=false;window.LiveObs.obs.netMenu='';}if(wasHome||wasOv||wasKm)render();else if(window.LiveObs)fillObsPane();return;}const g=e.target.closest('[data-drag-id]');if(g&&['ArrowUp','ArrowDown'].includes(e.key)){e.preventDefault();const rows=filtered(),i=rows.findIndex(n=>n.id===+g.dataset.dragId),after=e.key==='ArrowDown',target=rows[i+(after?1:-1)];if(target){moveVisible(+g.dataset.dragId,target.id,after);document.querySelector(`[data-drag-id="${g.dataset.dragId}"]`)?.focus();}}const m=e.target.closest('[data-map-city]');if(m&&m.tagName.toLowerCase()==='g'&&['Enter',' '].includes(e.key)){e.preventDefault();const v='city:'+m.dataset.mapCity;state.location=state.location===v?'':v;render();}});
document.addEventListener('dragstart',e=>{const g=e.target.closest('[data-drag-id]');if(!g)return;state.drag=+g.dataset.dragId;e.dataTransfer.setData('text/plain',String(state.drag));e.dataTransfer.effectAllowed='move';g.closest('[data-row-id]').classList.add('sort-source');});
function clearDragStyles(){document.querySelectorAll('.sort-before,.sort-after').forEach(x=>x.classList.remove('sort-before','sort-after'));}
document.addEventListener('dragover',e=>{if(state.drag===null)return;const r=e.target.closest('[data-row-id]');if(!r)return;e.preventDefault();clearDragStyles();const b=r.getBoundingClientRect();r.classList.add(e.clientY>b.top+b.height/2?'sort-after':'sort-before');});
document.addEventListener('drop',e=>{if(state.drag===null)return;const r=e.target.closest('[data-row-id]');if(!r)return;e.preventDefault();const b=r.getBoundingClientRect();moveVisible(state.drag,+r.dataset.rowId,e.clientY>b.top+b.height/2);state.drag=null;clearDragStyles();});
document.addEventListener('dragend',()=>{state.drag=null;clearDragStyles();document.querySelectorAll('.sort-source').forEach(x=>x.classList.remove('sort-source'));});
let pendingHashTab='';
window.addEventListener('hashchange',()=>{setDetailPicker(false);window.LiveMonitor?.closeMenus();const rawH=location.hash.slice(1);if(rawH==='monitor'&&state.homeView!=='monitor'){state.homeView='monitor';saveLivePrefs();}else if(rawH==='probe'&&state.homeView!=='probe'){state.homeView='probe';saveLivePrefs();}const r=routeFromHash();if(r.view!=='compare')window.LiveCompare.leave();state.tab=pendingHashTab||r.tab||'概览';pendingHashTab='';render();window.scrollTo(0,0);});
window.LiveObs?.syncFromSite(state.site,state.family,state.window);
if(location.hash==='#monitor'&&state.homeView!=='monitor'){state.homeView='monitor';saveLivePrefs();}
else if(location.hash==='#probe'&&state.homeView!=='probe'){state.homeView='probe';saveLivePrefs();}
window.LiveCompare.init({
 state,liveEsc,liveText,nodeById,flag,liveFlagSvg,displayLocation,nodeCountryCode,nodeLacksIpv6,
 livePriceMonthlyCny,shortMemSpec,shortDiskSpec,KNOWN_ASNS,ipqNormalizeScore,ipqTypeZh,ipqMediaDisplay,
 ipqMediaTypeZh,blockShortLabel,blockTone,statusLabel,seen,bytes,shortRate,HOME_PROV_GROUPS,
 publishedCountries,publishedGroups,matchingNodes,bestProbeLatency,routeFromHash,changeCompare,
 positionLiveElement,clampOpenPopups
});
const bootRoute=routeFromHash();
if(bootRoute.view==='node'&&bootRoute.tab)state.tab=bootRoute.tab;
const bootFromSnap=loadNodesSnap();render();refresh(bootFromSnap);startPublicStream();
setInterval(refreshLive,5000);
setInterval(()=>{if(!document.hidden&&state.drag===null&&!globePose.drag&&!live$('relay-dialog')?.open)refresh(true);},30000);
setInterval(()=>{if(!sseActive&&!document.hidden&&!document.querySelector('.load-tip.on')){const r=routeFromHash();if(r.view==='node'&&state.tab==='性能'&&currentRange==='live')requestHistory(r.id,'live',true,true);}},5000);
let lastObsPollAt=0;
function isFastObsScope(n,scope){
 if(!n)return false;
 if(scope==='cn')return Number(n.cn_probe_interval)>0&&Number(n.cn_probe_interval)<30;
 if(scope==='custom')return nodeCustomList(n).some(c=>Number(c.interval_sec)>0&&Number(c.interval_sec)<30);
 return false;
}
setInterval(async()=>{if(document.hidden||!window.LiveObs)return;const r=routeFromHash();if(r.view!=='node')return;const curN=nodeById(r.id);if(!curN)return;const o=window.LiveObs.obs;let scope='intl';if(state.tab==='概览'){const view=window.LiveObs.resolveOverviewView(curN);scope=view.mode==='custom'?'custom':'cn';}else if(state.tab==='延迟'){const cCnt=nodeCustomList(curN).length;scope=window.LiveObs.resolveLatencyMode(cCnt>0,curN);}else if(state.tab!=='国际'){return;}const minGap=isFastObsScope(curN,scope)?4800:29000;if(Date.now()-lastObsPollAt<minGap)return;lastObsPollAt=Date.now();if(state.tab==='概览'&&!o.ovProvMenuOpen&&!o.ovCustomMenuOpen){const fam=scope==='custom'?'ipv4':(state.family||'IPv4').toLowerCase();await window.LiveObs.fetchLatency(r.id,'24h',fam,true,true,scope);const card=live$('ov-lat-card');if(card?.isConnected&&Number(card.dataset.ovNode)===r.id){const n2=nodeById(r.id);if(n2)card.outerHTML=window.LiveObs.renderOverviewLatencyCard(n2,state.site,state.family,state.window);}}else if(state.tab==='延迟'&&!o.provMenuOpen&&!o.pinMenuOpen&&!o.sliderDrag&&!document.querySelector('#mon-chart-tip.on')){const cCnt=nodeCustomList(curN).length, mode=window.LiveObs.resolveLatencyMode(cCnt>0,curN);await window.LiveObs.fetchLatency(r.id,o.latRange,mode==='custom'?'ipv4':o.latFamily,true,true,mode);const box=live$('live-obs-pane');if(box?.isConnected&&Number(box.dataset.obsNode)===r.id&&box.dataset.obsKind==='latency'){box.innerHTML=window.LiveObs.renderCnLatencyBox(r.id,cCnt>0,cCnt,nodeLacksIpv6(curN),curN);window.LiveObs.syncSliderDom();}}else if(state.tab==='国际'){await window.LiveObs.fetchLatency(r.id,'24h',o.intlFamily,true,true,'intl');const box=live$('live-obs-pane');if(box?.isConnected&&Number(box.dataset.obsNode)===r.id&&box.dataset.obsKind==='intl'){box.innerHTML=window.LiveObs.renderIntlBox(r.id);}}},5000);
