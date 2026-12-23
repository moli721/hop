'use strict';
/* Published inventory only. No measurements are inferred from the directory. */
const obs=LiveObs.obs;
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
const DEFAULT_SITE_NAME='Hop';
const state={nodes:[],loading:true,error:'',updated:null,cnDisplay:[],cnDefault:'',cnDisplayPairs:[],cnDisplayProvinces:[],intlEnabled:false,tempSite:'',family:'IPv4',site:'',compare:[],cmpOpen:false,cmpQ:'',cmpLoc:'',cmpGroup:'',tab:'概览',detailPickerOpen:false,detailPickerQuery:''};
/* The mainland lines picked in the admin, those of the default province first. Every province choice
   on the pages comes from them, so one that is no longer picked cannot stay chosen. */
function applyCnDisplay({cn_display:raw,cn_default:preferred=''}){
 const shown=Array.isArray(raw)?raw.filter(x=>typeof x==='string'):[];
 const changed=shown.join()!==state.cnDisplay.join()||preferred!==state.cnDefault;
 state.cnDisplay=shown;
 state.cnDefault=preferred;
 state.cnDisplayPairs=shown.map(name=>{
  const carrier=CARRIERS.find(c=>name.endsWith(c)&&name!==c);
  return carrier&&{name,region:name.slice(0,-carrier.length),carrier};
 }).filter(Boolean);
 state.cnDisplayProvinces=[...new Set(state.cnDisplayPairs.map(p=>p.region))];
 setHomeTempProvince(state.tempSite);
 LiveObs.setCnDisplay(state.cnDisplayPairs,state.cnDefault);
 return changed;
}
function setHomeTempProvince(prov){
 state.tempSite=state.cnDisplayProvinces.includes(prov)?prov:'';
 state.site=state.tempSite||state.cnDisplayProvinces[0]||'';
}
function applySiteBranding(raw){
 const name=typeof raw?.site_name==='string'&&raw.site_name.trim().slice(0,24)||DEFAULT_SITE_NAME;
 const logo=document.querySelector('.topbar .logo'),logoName=logo?.querySelector('.logo-name');
 if(logo){logo.classList.toggle('is-custom',name!==DEFAULT_SITE_NAME);if(logo.getAttribute('aria-label')!==name)logo.setAttribute('aria-label',name);}
 if(logoName&&logoName.textContent!==name)logoName.textContent=name;
 const wantTitle=`${name} · VPS 网络观测`;
 if(document.title!==wantTitle)document.title=wantTitle;
}
const nodeById=id=>state.nodes.find(n=>n.id===Number(id));
const statusLabel=n=>({online:'在线',offline:'离线',pending:'等待心跳'}[n.status]||'状态未知');
function nodeHasAnyIpv6Sample(n){
 const {cn,intl}=n.network_summary||{};
 const measured=slot=>[slot?.all?.last_ms,slot?.all?.median_ms,slot?.all?.fail_rate].some(isNum)||slot?.pulses?.length>0;
 return Object.values(cn||{}).some(cars=>Object.values(cars||{}).some(fams=>measured(fams?.ipv6)))
  ||Object.values(intl||{}).some(fams=>isNum(fams?.ipv6?.median_ms));
}
function nodeLacksIpv6(n){
 return n.ipv6_egress!==true&&(n.ipv6_egress===false||n.ipv6_configured===false)&&!nodeHasAnyIpv6Sample(n);
}
const stamp=v=>Number.isFinite(v)&&v>0&&v<8.64e12?v:null;
const dateLabel=v=>stamp(v)===null?'未采集':new Date(v*1000).toLocaleString('zh-CN',{hour12:false});
const seen=n=>stamp(n.last_seen)===null?'未收到':dateLabel(n.last_seen);
const nonnegative=v=>typeof v==='number'&&Number.isFinite(v)&&v>=0?v:null;
const metricKeys=['cpu_percent','cpu_iowait_percent','cpu_steal_percent','load_1','memory_used_bytes','memory_total_bytes','root_disk_used_bytes','root_disk_total_bytes','rx_bytes_per_second','tx_bytes_per_second'];
function cleanMetrics(value){if(!value||typeof value!=='object')return null;const data=Object.fromEntries(metricKeys.map(k=>[k,nonnegative(value[k])]));if(value.peak&&typeof value.peak==='object')data.peak=Object.fromEntries(metricKeys.map(k=>[k,nonnegative(value.peak[k])]));for(const k of ['cpu_percent','cpu_iowait_percent','cpu_steal_percent'])if(data[k]!==null&&data[k]>100)data[k]=null;return Object.values(data).some(x=>x!==null)?data:null;}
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
 if(!nonnegative(raw.limit_bytes))return null;
 return {
  limit_bytes:raw.limit_bytes,
  used_bytes:nonnegative(raw.used_bytes)??0,
  remaining_bytes:nonnegative(raw.remaining_bytes)??0,
  usage_pct:nonnegative(raw.usage_pct)??0,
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
/* The cards of the board show only what is wrong; the machine page shows every result. */
function blockPillsHtml(n,onlyTrouble=false){
 const list=(n.block_summary||[]).filter(s=>!onlyTrouble||['is-warn','is-bad'].includes(blockTone(s.kind)));
 if(!list.length)return '';
 return `<div class="live-blk-pills" aria-label="IP 封锁状态">${list.map(s=>`<button type="button" class="live-blk-pill ${blockTone(s.kind)}" data-jump-block="${n.id}" title="${liveEsc(`IPv${s.family} ${s.label}${s.note?' · '+s.note:''} · 点击查看封锁检测明细`)}"><i aria-hidden="true"></i><em>v${s.family}</em><span>${liveEsc(onlyTrouble?blockShortLabel(s):s.label)}</span></button>`).join('')}</div>`;
}
function renderBlockCard(n){
 const list=n.block_summary||[], latest=Math.max(0,...list.map(s=>s.checked_at||0));
 const row=t=>{
  const loss=t.icmp_loss, tcp=t.tcp_total>0;
  return `<tr><td>${liveEsc(t.name)}</td><td class="blk-num ${loss===null?'is-muted':loss===0?'is-ok':loss>=100?'is-bad':'is-warn'}">${loss===null?'—':`${loss}%`}</td><td class="blk-num ${!tcp?'is-muted':t.tcp_ok===t.tcp_total?'is-ok':t.tcp_ok===0?'is-bad':'is-warn'}">${tcp?`${t.tcp_ok} / ${t.tcp_total}`:'—'}</td></tr>`;
 };
 const box=s=>`<div class="live-blk-box"><div class="live-blk-head"><div class="live-blk-fam"><strong>IPv${s.family}</strong><span class="live-blk-pill is-static ${blockTone(s.kind)}"><i aria-hidden="true"></i><span>${liveEsc(s.label)}</span></span></div>${s.checked_at?`<span class="muted tiny">${dayClockText(s.checked_at)}</span>`:''}</div>${s.note?`<p class="live-blk-note">${liveEsc(s.note)}</p>`:''}${s.targets.length?`<div class="live-scroll"><table class="live-blk-tbl"><thead><tr><th>测试点</th><th>ping 丢包</th><th>TCP 连上</th></tr></thead><tbody>${s.targets.map(row).join('')}</tbody></table></div>`:'<p class="muted tiny">暂无单点明细。</p>'}</div>`;
 const [sub,body]=list.length
  ?['每测试点并发 4 包 ICMP ping 与 4 次 TCP 连接（测试点地址及节点 IP 均已脱敏隐藏）',`<div class="live-blk-grid${list.length===1?' is-single':''}">${list.map(box).join('')}</div><p class="live-blk-tip">注：仅反映机器出向至国内运营商测试点的双栈连通性；单个特定端口被阻断需针对对应端口单独检测。</p>`]
  :['双栈并发 ICMP + TCP 国内运营商连通性检测（测试点地址已脱敏）','<div class="live-blk-empty">暂未采集此节点的 IP 封锁检测结果，等待探针定时自动更新。</div>'];
 return `<section class="card live-card live-blk-card" id="live-block-card"><div class="card-h"><div><h3>IP 封锁检测</h3><div class="live-bgp-sub">${sub}</div></div><div class="right"><span class="muted tiny">${latest?`更新于 ${dayClockText(latest)}`:'等待定时检测'}</span></div></div>${body}</section>`;
}
const percent=v=>v===null||v===undefined?'未采集':`${v.toFixed(1)}%`;
function bytes(v,rate=false){if(v===null||v===undefined)return '未采集';let i=0;const units=['B','KiB','MiB','GiB','TiB','PiB','EiB'];while(v>=1024&&i<units.length-1){v/=1024;i++;}return `${i?v.toFixed(1):v.toFixed(0)} ${units[i]}${rate?'/s':''}`;}
const fraction=(used,total)=>used===null||used===undefined?(total===null||total===undefined?'未采集':'已用未采集 / '+bytes(total)):`${bytes(used)}${total===null||total===undefined?'':' / '+bytes(total)}`;
function ratio(m,used,total){const a=m?.[used],b=m?.[total];return a!==null&&a!==undefined&&b>0?100*a/b:null;}
const rowSample=(at,n)=>stamp(at)?`${n.status==='online'?'采样':'最后采样'} ${dateLabel(at)}`:'暂无采样时间';
const offlineLabel=n=>{if(n.status!=='offline')return '';const s=typeof n.last_seen==='number'?Date.now()/1000-n.last_seen:NaN;if(!Number.isFinite(s)||s<60)return '离线';const m=Math.floor(s/60);if(m<60)return `离线 ${m} 分钟`;const h=Math.floor(m/60);return h<48?`离线 ${h} 小时`:`离线 ${Math.floor(h/24)} 天`;};
const offlineTag=n=>n.status==='offline'?`<span class="live-off-tag">${liveEsc(offlineLabel(n))}</span>`:'';
const badge=n=>`<span class="status-tag ${['online','offline','pending'].includes(n.status)?n.status:'pending'}"><i></i>${statusLabel(n)}</span>`;
const seg=(key,values)=>`<div class="seg tight" role="group" aria-label="${key==='family'?'地址族':key==='window'?'时段':'测速点'}">${values.map(x=>`<button type="button" data-setting="${key}" data-value="${x}" class="${state[key]===x?'on':''}" aria-pressed="${state[key]===x}">${x}</button>`).join('')}</div>`;
const card=(title,body,right='',id='')=>`<section class="card live-card"${id?` id="${id}"`:''}><div class="card-h"><div><h3>${title}</h3></div><div class="right">${right}</div></div>${body}</section>`;
const DETAIL_TAB_TO_SLUG={概览:'',规格:'specs',延迟:'latency',测速:'speed',国际:'intl',路由:'routes',BGP:'bgp','IP 质量':'ipquality',性能:'perf'};
const DETAIL_SLUG_TO_TAB=Object.fromEntries(Object.entries(DETAIL_TAB_TO_SLUG).filter(([,s])=>s).map(([t,s])=>[s,t]));
const nodeHashForTab=(id,tab)=>{const slug=DETAIL_TAB_TO_SLUG[tab]||'';return '#node/'+id+(slug?'/'+slug:'');};
const pick=n=>`<button type="button" class="btn sm lu-pick ${state.compare.includes(n.id)?'is-picked':''}" data-compare="${n.id}" aria-pressed="${state.compare.includes(n.id)}" ${!state.compare.includes(n.id)&&state.compare.length>=5?'disabled':''}>${state.compare.includes(n.id)?'✓ 已选':'＋ 对比'}</button>`;
const unknown=(note='未采集')=>`<span class="uncollected">—<small>${note}</small></span>`;
const routeFromHash=()=>{const h=location.hash.slice(1);const m=h.match(/^node\/([1-9]\d*)(?:\/([a-z0-9_-]+))?$/i);if(m){const slug=(m[2]||'').toLowerCase();return {view:'node',id:Number(m[1]),tab:slug?(DETAIL_SLUG_TO_TAB[slug]||'概览'):null};}if(h==='monitor/traffic'||h==='monitor/cost')return {view:'monitor',sub:h.slice(8)};return {view:['compare','network'].includes(h)?h:'monitor'};};
const LIVE_PREFS_KEY='hop.live.prefs.v2';
function loadLivePrefs(){
 try{
  const p=JSON.parse(localStorage.getItem(LIVE_PREFS_KEY)||'null');
  if(!p||typeof p!=='object')return;
  if(['IPv4','IPv6'].includes(p.family))state.family=p.family;
  if(Array.isArray(p.compare))state.compare=[...new Set(p.compare.filter(x=>Number.isSafeInteger(x)&&x>0))].slice(0,5);
 }catch{}
}
function saveLivePrefs(){
 try{localStorage.setItem(LIVE_PREFS_KEY,JSON.stringify({family:state.family,compare:state.compare}));}catch{}
}
loadLivePrefs();
const regionSites=[['广东',113.27,23.13],['北京',116.40,39.90],['上海',121.47,31.23],['四川',104.07,30.67],['浙江',120.15,30.27],['江苏',118.8,32.06],['湖北',114.3,30.59],['山东',117.1,36.65],['福建',119.3,26.08],['河南',113.62,34.75],['河北',114.51,38.04],['湖南',112.94,28.23],['安徽',117.23,31.82],['江西',115.86,28.68],['广西',108.32,22.82],['云南',102.71,25.04],['陕西',108.94,34.34],['重庆',106.55,29.56],['辽宁',123.43,41.8],['吉林',125.32,43.82],['黑龙江',126.53,45.8],['山西',112.55,37.87],['贵州',106.63,26.65],['甘肃',103.83,36.06],['海南',110.35,20.02],['内蒙古',111.75,40.84],['宁夏',106.23,38.49],['青海',101.78,36.62],['新疆',87.62,43.83],['西藏',91.12,29.65],['天津',117.2,39.13]];
function shortRate(v){if(v===null||v===undefined||!Number.isFinite(v))return '—';let i=0;const units=['B/s','KB/s','MB/s','GB/s','TB/s'];while(v>=1024&&i<units.length-1){v/=1024;i++;}return `${i?(v>=100?v.toFixed(0):v.toFixed(1)):v.toFixed(0)} ${units[i]}`;}
document.addEventListener('visibilitychange',()=>{
 clearTimeout(publicHideTimer);
 if(routeFromHash().view==='compare')LiveCompare.refreshLatency();
 if(document.hidden){
  publicHideTimer=setTimeout(stopPublicStream,15000);
  return;
 }
 if(!publicStream){startPublicStream();refresh(true);return;}
 const age=state.updated?Date.now()-state.updated.getTime():Infinity;
 if(age>=25000)refresh(true);
 else if(age>=3000&&!sseActive)refreshLive();
});
function nodePlace(n){
 const raw=typeof n.location==='string'?n.location.trim():'';
 const c=cityMatch(raw);
 if(c)return {label:c[0],lon:c[2],lat:c[3]};
 const manualCc=countryMatch(raw);
 const g=n.geo;
 if(g){
  const geoCc=(g.country_code||'').toLowerCase();
  if(!manualCc||manualCc===geoCc){
   const mc=g.city?cityMatch(g.city):null;
   return {label:mc?.[0]||g.city||g.region||(Object.hasOwn(REGION_PINS,geoCc)?REGION_PINS[geoCc][0]:g.country_code),lon:g.lon,lat:g.lat};
  }
 }
 if(manualCc&&Object.hasOwn(REGION_PINS,manualCc)){
  const p=REGION_PINS[manualCc];
  return {label:p[0],lon:p[1],lat:p[2]};
 }
 return null;
}
function nodeCountryCode(n){return region(n.location,n.geo);}
function nodeCountryLabel(n){const cc=nodeCountryCode(n);return cc?(Object.hasOwn(REGION_PINS,cc)?REGION_PINS[cc][0]:cc.toUpperCase()):'';}
function publishedCountries(){
 const byCc=new Map();
 for(const n of state.nodes){
  const cc=nodeCountryCode(n);if(!cc)continue;
  if(!byCc.has(cc))byCc.set(cc,{code:cc,label:nodeCountryLabel(n),count:0,sample:n});
  byCc.get(cc).count++;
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
const PRICE_RATES={USD:7.2,EUR:7.8,GBP:9.1,HKD:0.92,TWD:0.22,JPY:0.048};
const PRICE_SIGNS={'$':'USD','＄':'USD','€':'EUR','£':'GBP','HK$':'HKD','NT$':'TWD','JP¥':'JPY'};
const PRICE_PATTERN=/^(HK\$|NT\$|JP¥|CN¥|RMB|CNY|USD|EUR|GBP|HKD|TWD|JPY|[¥￥$＄€£])?\s*([0-9]+(?:\.[0-9]+)?)\s*(.*)$/i;
const PRICE_MONTHS=[
 [36,/(?:^|[\s/])(?:3\s*年|三年|3\s*yr|triennial)(?:$|\s)/],
 [24,/(?:^|[\s/])(?:2\s*年|两年|二年|2\s*yr|biennial)(?:$|\s)/],
 [6,/(?:^|[\s/])(?:半年|半年度|semiannual)(?:$|\s)/],
 [3,/(?:^|[\s/])(?:季|季度|每季|quarter|quarterly)(?:$|\s)/],
 [12,/(?:^|[\s/])(?:年|每年|yr|year|annual|yearly)(?:$|\s)|一次性|永久|买断|once|lifetime/],
];
const priceParts=raw=>typeof raw==='string'?raw.trim().match(PRICE_PATTERN):null;
/* The currency a price is written in and its rate to CNY; null for prices already in CNY. */
function livePriceCurrency(raw){
 const sign=priceParts(raw)?.[1]?.toUpperCase(), code=PRICE_SIGNS[sign]||sign;
 return Object.hasOwn(PRICE_RATES,code||'')?{code,rate:PRICE_RATES[code]}:null;
}
function livePriceMonthlyCny(raw){
 if(typeof raw==='string'&&/^(?:免费|free)$/i.test(raw.trim()))return 0;
 const parts=priceParts(raw);
 if(!parts)return null;
 const term=parts[3].trim().toLowerCase(), months=PRICE_MONTHS.find(([,pattern])=>pattern.test(term))?.[0]||1;
 return Number((Number(parts[2])*(livePriceCurrency(raw)?.rate??1)/months).toFixed(4));
}
function matchingNodes(query,country,group){
 const words=query.trim().toLowerCase().split(/\s+/).filter(Boolean);
 return state.nodes.filter(n=>{
  if(country&&nodeCountryCode(n)!==country)return false;
  if(group&&n.group_name!==group)return false;
  if(!words.length)return true;
  const hay=[n.name,n.provider,n.group_name,nodeCountryLabel(n),nodeCountryCode(n),displayLocation(n),n.location,n.specs,n.price].join(' ').toLowerCase();
  return words.every(q=>hay.includes(q));
 });
}
function empty(title,hint='',action=''){return `<div class="lu-empty"><h3>${liveEsc(title)}</h3>${hint?`<p>${liveEsc(hint)}</p>`:''}${action}</div>`;}
let undoTimer=0;
function liveUndo(msg,restore){
 let el=document.getElementById('live-undo');
 if(!el){el=document.createElement('div');el.id='live-undo';el.className='live-undo';el.setAttribute('role','status');document.body.append(el);}
 clearTimeout(undoTimer);
 el.innerHTML=`<span>${liveEsc(msg)}</span><button type="button">撤销</button>`;
 el.hidden=false;
 el.querySelector('button').onclick=()=>{clearTimeout(undoTimer);el.hidden=true;restore();};
 undoTimer=setTimeout(()=>{el.hidden=true;},8000);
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
const tabs=['概览','规格','延迟','测速','国际','路由','BGP','IP 质量','性能'];
const kv=(k,v)=>`<div class="live-kv"><small>${k}</small><b>${liveEsc(v)}</b></div>`;
function metricsCard(n){const m=n.metrics||{};return card('资源监控',`<div class="live-kvs" data-live-metrics>${kv('CPU 使用率',percent(m.cpu_percent))}${kv('CPU steal',percent(m.cpu_steal_percent))}${kv('iowait',percent(m.cpu_iowait_percent))}${kv('内存',fraction(m.memory_used_bytes,m.memory_total_bytes))}${kv('根文件系统',fraction(m.root_disk_used_bytes,m.root_disk_total_bytes))}${kv('接收速率',bytes(m.rx_bytes_per_second,true))}${kv('发送速率',bytes(m.tx_bytes_per_second,true))}</div><p class="live-sample-note">${liveEsc(rowSample(n.metrics_at,n))}</p>`,'','live-metrics-card');}
function inventoryCard(n){const h=n.hardware;return h?card('机器识别',`<div class="live-kvs">${kv('CPU 型号',liveText(h.cpu_model))}${kv('逻辑核心',h.vcpu??'未采集')}${kv('系统架构',liveText(h.arch))}${kv('内存总量',bytes(h.memory_bytes))}${kv('根文件系统容量',bytes(h.root_disk_bytes))}</div>`):card('机器识别',`<p class="muted">暂无 Agent 自动识别的机器规格。</p>`);}
const rangeDelta={live:600,'1h':3600,'4h':14400,'24h':86400,'7d':604800,'30d':2592000};
const historyStore=new Map();
/* Over a week or a month the five-minute readings merge into a solid block, so those charts draw the
   average of each hour, or of each four hours, and keep the highest reading in `peak`. */
const drawnStep={'7d':3600,'30d':14400};
function averaged(samples,step,start){
 const spans=new Map();
 for(const p of samples){
  if(p.metrics_at===null||p.metrics_at<start||!p.metrics)continue;
  const at=Math.floor(p.metrics_at/step)*step;
  if(!spans.has(at))spans.set(at,[]);
  spans.get(at).push(p.metrics);
 }
 return [...spans].map(([at,list])=>{
  const metrics={peak:{}};
  for(const k of metricKeys){
   const read=list.map(m=>m[k]).filter(v=>v!==null);
   metrics[k]=read.length?read.reduce((a,b)=>a+b,0)/read.length:null;
   metrics.peak[k]=read.length?Math.max(...list.map(m=>m.peak?.[k]??m[k]??0)):null;
  }
  return {metrics_at:Math.max(at,start),metrics};
 });
}
const drawnSamples=entry=>entry?.drawn||entry?.samples||[];
let currentRange='1h';
const CHART_COLORS={blue:'#3b82f6',violet:'#8b5cf6',orange:'#f97316',emerald:'#10b981',cyan:'#06b6d4',amber:'#d97706'};
/* What the pointer can read off each small chart on the page, by chart id. */
const chartModels=new Map();
/* Figures above a chart: [label, value, unit, tone]. A tone gives the figure the colour of its line. */
const figures=list=>`<div class="figs">${list.map(([label,value,unit='',tone=''])=>`<div class="fig"><span>${tone?`<i class="tone-${tone}"></i>`:''}${liveEsc(label)}</span><b>${liveEsc(value)}</b>${unit?`<small>${liveEsc(unit)}</small>`:''}</div>`).join('')}</div>`;
/* Charts are drawn at the size they are shown, so their text stays readable on a phone. */
const isNarrow=()=>innerWidth<=760;
const chartWidth=()=>isNarrow()?Math.max(280,innerWidth-56):Math.min(1160,innerWidth-100);
/* `x` and `y` are [position,label] ticks, `layers` the drawn series; `note` replaces the chart,
   `nodata` is written over an empty one. */
function chartPlot(c,{w,h,l,r,t,b},{x,y,defs='',layers='',note='',nodata='',span=''}){
 const grid=y.map(([pos,label])=>`<path class="load-grid-h" d="M${l} ${pos.toFixed(1)}H${w-r}"/><text class="load-ax" x="${l-8}" y="${(pos+3.5).toFixed(1)}" text-anchor="end">${liveEsc(label)}</text>`).join('')
  +x.map(([pos,label,anchor='middle'])=>`<path class="load-grid-v" d="M${pos.toFixed(1)} ${t}V${h-b}"/><text class="load-ax" x="${pos.toFixed(1)}" y="${h-5}" text-anchor="${anchor}">${liveEsc(label)}</text>`).join('');
 const svg=(aria,body)=>`<svg class="load-svg" data-load-card="${c.id}" viewBox="0 0 ${w} ${h}" role="img" aria-label="${liveEsc(c.title)} ${aria}">${body}</svg>`;
 return note||(nodata
  ?`<div class="load-svg-wrap">${svg('趋势',grid)}<span class="load-nodata">${liveEsc(nodata)}</span></div>`
  :`<div class="load-svg-wrap">${svg(span,`<defs>${defs}</defs>${grid}${layers}<line class="load-crosshair" x1="0" y1="${t}" x2="0" y2="${h-b}"/><g class="load-dots"></g>`)}<div class="load-tip" role="status"></div></div>`);
}
const fadeDef=(id,color,end)=>`<linearGradient id="${id}" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="${color}" stop-opacity="0.22"/><stop offset="100%" stop-color="${color}" stop-opacity="${end}"/></linearGradient>`;
/* One unbroken run of points: the line, and the fading area from it down to `base`. */
function chartRun(points,color,width,fade,base){
 const line=points.map(p=>`${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' '), bottom=base.toFixed(1);
 return {
  area:`<polygon fill="url(#${fade})" points="${points[0].x.toFixed(1)},${bottom} ${line} ${points.at(-1).x.toFixed(1)},${bottom}"/>`,
  line:`<polyline fill="none" stroke="${color}" stroke-width="${width}" stroke-linejoin="round" stroke-linecap="round" points="${line}"/>`,
 };
}
/* The range an averaged line hides: a pale band up to the highest reading behind each point. */
function peakBand(points,color,fy,base){
 const top=points.map(p=>`${p.x.toFixed(1)},${fy(p.top??p.v).toFixed(1)}`).join(' ');
 return `<polygon fill="${color}" fill-opacity="0.15" points="${points[0].x.toFixed(1)},${base.toFixed(1)} ${top} ${points.at(-1).x.toFixed(1)},${base.toFixed(1)}"/>`;
}
/* The value axis of a load chart: percentages zoom in on low readings, rates start at 1 KiB/s. */
function loadAxis(cfg,values){
 const max=Math.max(...values), min=Math.min(...values);
 if(cfg.unit!=='%')return [0,Math.max(1024,max*1.2)];
 if(!values.length)return [0,cfg.defaultHi];
 if(cfg.tight&&max-min<15&&max>10){
  const pad=Math.max(2,(max-min)*0.35);
  return [Math.max(0,Math.floor(min-pad)),Math.min(100,Math.ceil(max+pad))];
 }
 return [0,max<=1?1:max<=5?5:max<=20?Math.ceil(max*1.25/5)*5:max<=50?Math.ceil(max*1.2/10)*10:100];
}
function loadChart(cfg,entry,range,node){
 const full=chartWidth(), box=cfg.wide?{w:full,h:isNarrow()?190:250,l:46,r:10,t:12,b:26}:{w:isNarrow()?full:Math.floor((full-36)/2),h:160,l:46,r:10,t:10,b:26}, {w,h,l,r,t,b}=box, plotH=h-t-b;
 const end=entry?.end||Math.floor(Date.now()/1000), start=end-rangeDelta[range], samples=drawnSamples(entry);
 const inRange=at=>at!==null&&at>=start&&at<=end;
 const read=list=>cfg.series.flatMap(ser=>list.filter(p=>inRange(p.metrics_at)).map(p=>nonnegative(ser.value(p))).filter(v=>v!==null));
 const values=read(samples);
 const highest=cfg.wide?cfg.series.flatMap(ser=>samples.filter(p=>inRange(p.metrics_at)).map(p=>nonnegative(ser.top?.(p)))).filter(v=>v!==null):[];
 const [lo,hi]=loadAxis(cfg,[...values,...highest]);
 const fx=at=>l+(at-start)*(w-l-r)/(end-start), fy=v=>t+plotH-(Math.max(lo,Math.min(hi,v))-lo)*plotH/(hi-lo);
 const gap=drawnStep[range]*1.5||Math.max((entry?.step||300)*2.5,{live:180,'1h':600,'4h':900}[range]||1800);
 const drawn=cfg.series.map((ser,i)=>{
  const color=CHART_COLORS[ser.tone], fade=`lg-${cfg.id}-${i}`, points=[], runs=[];
  let run=null;
  for(const p of samples){
   const v=nonnegative(ser.value(p)), at=p.metrics_at;
   if(v===null||!inRange(at)){run=null;continue;}
   if(run&&(at-run.at(-1).at>gap||at<run.at(-1).at))run=null;
   const point={at,v,x:fx(at),y:fy(v),raw:p,top:nonnegative(ser.top?.(p))};
   if(run)run.push(point);else runs.push(run=[point]);
   points.push(point);
  }
  const lines=runs.filter(q=>q.length>1).map(q=>({...chartRun(q,color,1.6,fade,h-b),...cfg.wide&&{area:peakBand(q,color,fy,h-b)}}));
  const dots=runs.filter(q=>q.length===1).map(([q])=>`<circle cx="${q.x.toFixed(1)}" cy="${q.y.toFixed(1)}" r="2.6" fill="${color}"/>`);
  return {def:fadeDef(fade,color,0.02),svg:lines.map(q=>q.area).join('')+lines.map(q=>q.line).join('')+dots.join(''),series:{...ser,points}};
 });
 chartModels.set(cfg.id,{...box,tolerance:Math.max(600,(end-start)/28),timeText:drawnStep[range]?dayClockText:secondsText,series:drawn.map(d=>d.series)});
 const tick=v=>cfg.unit==='%'?`${+v.toFixed(1)}%`:v<1?'0':v<1024?`${Math.round(v)}B`:v<1048576?`${Math.round(v/1024)}K`:`${(v/1048576).toFixed(1)}M`;
 const axisText=range==='7d'||range==='30d'?dayText:clockText;
 const steps=cfg.wide?5:2, columns=cfg.wide&&!isNarrow()?range==='7d'?7:6:3;
 const plot=chartPlot(cfg,box,{
  y:Array.from({length:steps+1},(_,i)=>lo+(hi-lo)*i/steps).map(v=>[fy(v),tick(v)]),
  x:Array.from({length:columns+1},(_,i)=>[fx(start+(end-start)*i/columns),axisText(start+(end-start)*i/columns),i===0?'start':i===columns?'end':'middle']),
  defs:drawn.map(d=>d.def).join(''),layers:drawn.map(d=>d.svg).join(''),
  note:!entry||entry.loading?'<p class="muted tiny load-empty">读取中…</p>':entry.error?`<p class="live-error tiny load-empty">${liveEsc(entry.error)}</p>`:'',
  nodata:values.length?'':'所选时段暂无样本',span:'历史趋势',
 });
 const head=figures(cfg.figures(node,read(entry?.samples||[]),drawn.flatMap(d=>d.series.points).map(p=>p.top??p.v)));
 return cfg.wide
  ?`<section class="sheet-sec" id="${cfg.domId}"><h4>${cfg.title}</h4><p class="sheet-note">${cfg.note}</p>${head}${plot}</section>`
  :`<article class="load-mini"><h4>${cfg.title}</h4>${head}${plot}</article>`;
}
function loadGridMarkup(n,entry,range){
 const liveSnap=range==='live'?entry?.samples?.at(-1)?.metrics:null;
 const curNode=liveSnap?{...n,metrics:liveSnap}:n;
 const spread=(vals,peaks)=>{
  if(!vals.length)return [['均值','—'],['P95','—'],['峰值','—']];
  const s=[...vals].sort((a,b)=>a-b), avg=s.reduce((a,b)=>a+b,0)/s.length, p95=s[Math.min(s.length-1,Math.ceil(s.length*0.95)-1)];
  return [['均值',avg.toFixed(1),'%'],['P95',p95.toFixed(1),'%'],['峰值',Math.max(...peaks).toFixed(1),'%']];
 };
 // A point that stands for several readings is their average; `top` is the highest of them.
 const jumpy=(key,fmt)=>({value:s=>s.metrics?.[key],top:s=>s.metrics?.peak?.[key],fmt});
 const used=key=>(v,p)=>`${v.toFixed(1)}% (${bytes(p.metrics[key])})`;
 const share=(m,used,total)=>{const r=ratio(m,used,total);return r===null?'—':`${r.toFixed(1)}%`;};
 const cards=[
  {id:'cpu',title:'CPU',unit:'%',defaultHi:100,
   series:[{label:'CPU',tone:'blue',...jumpy('cpu_percent',v=>`${v.toFixed(2)}%`)}],
   figures:({metrics:m})=>[['使用率',percent(m?.cpu_percent)]]},
  {id:'mem',title:'内存',unit:'%',defaultHi:100,
   series:[{label:'内存',tone:'violet',value:s=>ratio(s.metrics,'memory_used_bytes','memory_total_bytes'),fmt:used('memory_used_bytes')}],
   figures:({metrics:m})=>[['占用',share(m,'memory_used_bytes','memory_total_bytes')],['已用',fraction(m?.memory_used_bytes,m?.memory_total_bytes)]]},
  {id:'disk',title:'磁盘',unit:'%',defaultHi:100,tight:true,
   series:[{label:'磁盘',tone:'orange',value:s=>ratio(s.metrics,'root_disk_used_bytes','root_disk_total_bytes'),fmt:used('root_disk_used_bytes')}],
   figures:({metrics:m})=>[['占用',share(m,'root_disk_used_bytes','root_disk_total_bytes')],['已用',fraction(m?.root_disk_used_bytes,m?.root_disk_total_bytes)]]},
  {id:'net',title:'网络',unit:'rate',
   series:[
    {label:'下行',tone:'emerald',...jumpy('rx_bytes_per_second',v=>bytes(v,true))},
    {label:'上行',tone:'blue',...jumpy('tx_bytes_per_second',v=>bytes(v,true))}
   ],
   figures:({metrics:m})=>[['下行',bytes(m?.rx_bytes_per_second,true),'','emerald'],['上行',bytes(m?.tx_bytes_per_second,true),'','blue']]},
  {id:'steal',domId:'live-perf-steal',wide:true,title:'CPU steal',note:'机器要用 CPU 时，被宿主机占走的时间比例',unit:'%',defaultHi:5,
   series:[{label:'steal',tone:'blue',...jumpy('cpu_steal_percent',v=>`${v.toFixed(2)}%`)}],
   figures:(_node,values,peaks)=>spread(values,peaks)},
  {id:'iowait',domId:'live-perf-iowait',wide:true,title:'iowait',note:'CPU 空闲着等磁盘读写完成的时间比例',unit:'%',defaultHi:5,
   series:[{label:'iowait',tone:'blue',...jumpy('cpu_iowait_percent',v=>`${v.toFixed(2)}%`)}],
   figures:(_node,values,peaks)=>spread(values,peaks)},
 ];
 const draw=c=>loadChart(c,entry,range,curNode);
 return `<div class="sheet-sec load-grid">${cards.filter(c=>!c.wide).map(draw).join('')}</div>${cards.filter(c=>c.wide).map(draw).join('')}`;
}
/* Snap the crosshair to the sample nearest the pointer and list what each series read there. */
function handleLoadHover(svg,clientX){
 clearLoadHover();
 const m=chartModels.get(svg.dataset.loadCard), rect=svg.getBoundingClientRect(), wrap=svg.parentElement, tip=wrap.querySelector('.load-tip');
 if(!tip||!rect.width)return;
 const px=(clientX-rect.left)/rect.width*m.w;
 if(px<m.l-6||px>m.w-m.r+6)return;
 const nearest=(points,distance)=>points.reduce((best,p)=>best&&distance(best)<=distance(p)?best:p,null);
 const snap=nearest(m.series.flatMap(s=>s.points),p=>Math.abs(p.x-px));
 const read=m.series.map(s=>({s,p:nearest(s.points,p=>Math.abs(p.at-snap.at))})).filter(({p})=>p&&Math.abs(p.at-snap.at)<=m.tolerance);
 const line=wrap.querySelector('.load-crosshair');
 line.setAttribute('x1',snap.x.toFixed(1));line.setAttribute('x2',snap.x.toFixed(1));
 line.classList.add('on');
 wrap.querySelector('.load-dots').innerHTML=read.map(({s,p})=>`<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="4" class="load-cur-dot" stroke="${CHART_COLORS[s.tone]}" stroke-width="2.2"/>`).join('');
 tip.innerHTML=`<div class="load-tip-time">${liveEsc(m.timeText(snap.at))}</div>${read.map(({s,p})=>`<div class="load-tip-row"><span><i class="ld-dot ld-${s.tone}"></i>${liveEsc(s.label)}</span><b>${liveEsc(s.fmt(p.v,p.raw))}${p.top>p.v?`<small>峰 ${liveEsc(s.fmt(p.top,p.raw))}</small>`:''}</b></div>`).join('')}`;
 const box=wrap.getBoundingClientRect(), left=clientX-box.left;
 const width=tip.offsetWidth;
 positionLiveElement(tip,{left:Math.max(6,Math.min(box.width-width,left>box.width*0.58?left-width-14:left+14))+'px'});
 tip.classList.add('on');
}
function clearLoadHover(){
 document.querySelectorAll('.load-crosshair.on,.load-tip.on').forEach(el=>el.classList.remove('on'));
 document.querySelectorAll('.load-dots').forEach(el=>{el.innerHTML='';});
}
/* A card made of a head and sections that run edge to edge, split by hairlines. */
const sheet=({title,note,right='',attrs=''},body)=>`<section class="card live-card sheet"${attrs}><header class="sheet-head"><div><h3>${title}</h3><p class="sheet-note">${note}</p></div>${right}</header>${body}</section>`;
function loadCoverage(entry,range){
 const end=entry?.end||Math.floor(Date.now()/1000);
 return `${dayClockText(end-rangeDelta[range])} – ${dayClockText(end)} · ${drawnSamples(entry).length} 个采样点`;
}
function perfLoadSection(n){
 const entry=historyStore.get(n.id+':'+currentRange);
 const switcher=`<div class="sheet-ctl">${segment('data-history-range-select',[['live','实时'],['1h','1h'],['4h','4h'],['24h','24h'],['7d','7d'],['30d','30d']],currentRange,'负载时段')}<button type="button" class="btn sm" id="live-history-refresh" aria-label="刷新负载">↻</button></div>`;
 return sheet({title:'负载图表',note:`<span id="live-history-cover">${loadCoverage(entry,currentRange)}</span>`,right:switcher},
  `<div id="live-history-body" data-history-node="${n.id}" data-history-range="${currentRange}">${loadGridMarkup(n,entry,currentRange)}</div>`);
}
function updateHistoryViews(id,range,entry){
 const root=live$('live-history-body');
 if(root&&root.dataset.historyNode===String(id)&&root.dataset.historyRange===range){
  const n=nodeById(id);
  if(n)root.innerHTML=loadGridMarkup(n,entry,range);
  live$('live-history-cover').textContent=loadCoverage(entry,range);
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
  const samples=[...new Map(value.samples.filter(p=>p&&stamp(p.seen_at)!==null&&p.seen_at>=start&&p.seen_at<=end).map(p=>[p.seen_at,{seen_at:p.seen_at,metrics_at:stamp(p.metrics_at),metrics:cleanMetrics(p.metrics)}])).values()].sort((a,b)=>a.seen_at-b.seen_at);
  // A full 30-day response can contain 8,641 five-minute buckets.
  historyStore.set(key,{requested,end,samples:range==='30d'?samples:samples.slice(-3600),step:nonnegative(value.step_seconds),
   drawn:drawnStep[range]&&averaged(samples,drawnStep[range],start)});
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
const benchState={nodeId:null,data:null,error:false,tab:'',diskBlock:'4k',diskMode:'throughput'};
function reportFamilyTabs(items,kind){
 const avail=new Set(items.filter(r=>r.kind===kind).map(r=>r.family));
 return segment('data-report-family',FAMILY_ITEMS.map(([f,label])=>[f,label+(avail.has(f)?'':' · 空')]),reportState.family,'报告地址族');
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
 return {nodes,byAsn,edges,width,height,total,prunedTier1:hasAnyTier1,directPeers:[...directPeers].sort((a,b)=>b[1]-a[1]).slice(0,16)};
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
  return card('全球 BGP 路径快照',`<div class="live-unavailable"><span>⌁</span><h3>还没有 ${reportFamLabel()} 路径快照</h3><p>首次采集完成后显示。</p></div>`,switcher);
 }
 const d=current.data||{}, graph=buildBgpGraph(d);
 reportState.bgpGraph=graph; reportState.bgpZoom=1; reportState.bgpPan={x:0,y:0,drag:null};
 const rpki=Object.entries(d.rpki||{}), states=rpki.map(([,v])=>v);
 const [rpkiText,rpkiTone]=states.length&&states.every(v=>v==='valid')?['RPKI 有效','valid']:['RPKI 未知','unknown'];
 const edgesSvg=graph.edges.map(e=>{const a=graph.byAsn.get(e.from),b=graph.byAsn.get(e.to),x1=a.x+76,x2=b.x-79,mx=(x1+x2)/2;const cls=e.peerT1?'live-bgp-edge peer-t1':'live-bgp-edge';const mk=e.peerT1?'url(#bgp-arr-peer)':'url(#bgp-arr-up)';return `<path class="${cls}" data-bgp-edge="${e.from}|${e.to}" data-count="${e.count}" marker-end="${mk}" d="M${x1} ${a.y} C${mx} ${a.y} ${mx} ${b.y} ${x2} ${b.y}"/>`;}).join('');
 const nodesSvg=graph.nodes.map(n=>`<g class="live-bgp-node ${n.tier}" data-bgp-node="${n.asn}" data-name="${liveEsc(n.name)}" data-tier="${n.tier}" data-count="${n.count}" tabindex="0"><title>${liveEsc('AS'+n.asn+(n.name?' · '+n.name:''))}</title><rect x="${n.x-76}" y="${n.y-21}" width="152" height="42" rx="9"/><text class="bgp-as" x="${n.x}" y="${n.name?n.y-2:n.y+5}">AS${n.asn}</text>${n.name?`<text class="bgp-name" x="${n.x}" y="${n.y+13}">${liveEsc(n.name)}</text>`:''}</g>`).join('');
 const stage=graph.nodes.length?`<div class="live-bgp-stage" id="live-bgp-stage"><svg class="live-bgp-svg" role="img" aria-label="全球 BGP 路径拓扑图，支持拖动与滚轮缩放"><defs><marker id="bgp-arr-up" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto"><path d="M0 1 L7 4 L0 7 Z" fill="#b79c56"/></marker><marker id="bgp-arr-peer" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto"><path d="M0 1 L7 4 L0 7 Z" fill="#7aa6bd"/></marker></defs><g id="live-bgp-canvas">${edgesSvg}${nodesSvg}</g></svg><div class="live-bgp-ctl"><button type="button" data-bgp-ctl="in" aria-label="放大">＋</button><button type="button" data-bgp-ctl="out" aria-label="缩小">−</button><button type="button" data-bgp-ctl="reset" aria-label="复位">↺</button><button type="button" data-bgp-ctl="full" aria-label="全屏">⛶</button></div><div class="live-bgp-tip" id="live-bgp-tip" role="status" aria-live="polite"></div><div class="live-bgp-legend"><span><i class="lg-source"></i>源网络</span><span><i class="lg-transit"></i>中转网络</span><span><i class="lg-tier1"></i>Tier 1</span><span><i class="lg-edge"></i>观测传播路径</span><span><i class="lg-peer"></i>Tier 1 互联</span></div></div>`:'<p class="muted">暂无可绘制的起源或路径。</p>';
 const chips=(note,list)=>list.length?`<p class="live-sample-note">${note}：</p><div class="live-as-chips">${list.map(([asn,count])=>`<span class="live-as-chip"><b>AS${liveEsc(asn)}</b>${KNOWN_ASNS[asn]?`<span>${KNOWN_ASNS[asn][0]}</span>`:''}<small>${liveEsc(count)}</small></span>`).join('')}</div>`:'';
 const meta=`<div class="live-bgp-sub">${current.family.toUpperCase()} · ${liveEsc(d.source||'RIPEstat / RIS')} · 观测时间 ${liveEsc(dateLabel(d.observed_at))} · ${graph.total} 条公开 AS 路径${graph.total?' · 可拖动／滚轮缩放，悬停节点或连线查看详情':''}</div>`;
 return `<section class="card live-card live-bgp-card"><div class="card-h"><div><h3>全球 BGP 路径快照</h3>${meta}</div><div class="right">${switcher}</div></div>${stage}${d.status==='partial'?'<p class="live-sample-note">仅返回部分公开数据：已核实前缀与起源 AS，暂无更多公开传播路径。</p>':''}${graph.prunedTier1?'<p class="live-sample-note">主图聚焦展示源网络 → 中转 → Tier 1 骨干传播结构，末梢采集网络与完整路径见下方折叠详情。</p>':''}<details class="live-acc"><summary>观测详情 <span class="live-acc-meta">${liveEsc(d.prefix??'隐藏单地址前缀')} · ${(d.collectors||[]).length} 采集器 · ${graph.total} 条路径${graph.directPeers.length?` · ${graph.directPeers.length} 直连对等`:''}</span><span class="live-rpki ${rpkiTone}">${rpkiText}</span></summary><div class="live-acc-body"><dl class="live-kvs live-kvs-gap">${kv('数据来源',d.source||'RIPEstat / RIS')}${kv('宣告前缀',d.prefix??'隐藏单地址前缀')}${kv('起源 AS',(d.origins||[]).map(a=>'AS'+a).join(' / ')||'—')}${kv('RPKI 校验',rpki.map(([k,v])=>'AS'+k+' '+v).join(' · ')||'—')}${kv('观测时间',dateLabel(d.observed_at))}${kv('管理站获取时间',dateLabel(current.collected_at))}${kv('采集器',(d.collectors||[]).join(', ')||'—')}</dl>${chips('未经过 Tier 1 的直连对等观测',graph.directPeers)}${chips('高频出现 AS',(d.top_asns||[]).slice(0,18).map(x=>[x.asn,x.path_count]))}</div></details><details class="live-acc"><summary>公开 AS 路径列表 <span class="live-acc-meta">${graph.total} 条（顺序：观测对等端 → 起源 AS）</span></summary><div class="live-acc-body">${graph.total?`<ul class="live-bgp-list">${(d.paths||[]).map(p=>`<li>${liveEsc(p.collector)} · ${liveEsc((p.as_path||[]).map(a=>'AS'+a).join(' → '))}</li>`).join('')}</ul>`:'<p class="muted tiny">暂无公开观测路径。</p>'}</div></details></section>`;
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
const IPQ_FACTORS=[['Proxy','代理'],['Tor','Tor'],['VPN','VPN'],['Server','数据中心'],['Abuser','滥用'],['Robot','机器人']];
const IPQ_MARKS={flag:'已标记',safe:'未标记',na:'无数据'};
const IPQ_MEDIA={TikTok:'TikTok',DisneyPlus:'Disney+',Netflix:'Netflix',YouTube:'YouTube',Youtube:'YouTube',AmazonPrimeVideo:'Prime Video',Reddit:'Reddit',ChatGPT:'ChatGPT',Claude:'Claude',Gemini:'Gemini',GoogleSearch:'Google Search',Spotify:'Spotify'};
const IPQ_PLATFORMS={YouTube:'YouTube',iQIYI:'iQIYI',Bing:'Bing',Apple:'Apple',GooglePlay:'Google Play',Steam:'Steam',NetflixCDN:'Netflix CDN'};
/* One report in two dresses: the dark terminal sheet (ipqt-) and the light cards (ipq-). Both are
   put together from the same tags, rows, tables and sections. */
function renderIpQualityView(items){
 const current=items.find(r=>r.kind==='ipquality'&&r.family===reportState.family), term=reportState.ipqView==='terminal';
 const switcher=`<div class="ipq-head-ctrls">${segment('data-ipq-view',[['terminal','报告视图'],['card','卡片视图']],reportState.ipqView,'视图模式')}${reportFamilyTabs(items,'ipquality')}</div>`;
 if(!current)return card('IP 质量',`<div class="live-unavailable"><span>⌁</span><h3>还没有 ${reportFamLabel()} 质量报告</h3><p>首次检测完成后显示。</p></div>`,switcher);
 const d=current.data||{}, info=d.info||{}, extra=d.extra||{}, factors=d.factors||{}, rawMedia=d.media||{}, blacklist=d.dns_blacklist||{}, port25=d.mail?.Port25;
 const scores=Object.entries(d.scores||{}).filter(([,v])=>v!==null&&v!==undefined);
 const nums=scores.map(([,v])=>ipqNormalizeScore(v)).filter(x=>x!==null), worst=Math.max(...nums);
 const average=nums.length&&Math.round(nums.reduce((a,b)=>a+b,0)/nums.length);
 const [verdict,risk]=!nums.length?['暂无评分','none']:worst<=10?['极低风险','low']:worst<=25?['低风险','low']:worst<=60?['中等风险','mid']:['高风险','high'];
 const usage=ipqTypeZh(info.ip_type||Object.values(d.usage_types||{})[0]||'');
 const listed=Number(blacklist.Blacklisted||0), checked=Number(blacklist.Total||0), hasBlacklist=blacklist.Total!==undefined&&blacklist.Total!==null;
 const time=dayClockText(d.measured_at||current.collected_at), asn=info.asn?'AS'+liveEsc(info.asn):'';

 const p=term?'ipqt':'ipq';
 const dim=text=>`<span class="${term?'ipqt-dim':'ipq-subnote'}">${text}</span>`;
 const tag=(text,tone)=>`<span class="${term?'ipqt-badge':'ipq-pill'} ${tone}">${liveEsc(text)}</span>`;
 const typeTag=zh=>term?`<span class="ipqt-type-tag ${ipqTypeTone(zh)}">${liveEsc(zh)}</span>`:tag(zh,ipqTypeTone(zh));
 const section=(title,body)=>`<div class="${p}-sec"><div class="${p}-sec-${term?'h':'t'}">${title}</div>${body}</div>`;
 const row=(name,value,cls='')=>term?`<div class="ipqt-kv"><span>${liveEsc(name)}</span>${value}</div>`:`<div class="ipq-pair-row"><span class="ipq-pair-k">${liveEsc(name)}</span><span class="ipq-pair-v${cls}">${value}</span></div>`;
 const grid=rows=>`<div class="${term?'ipqt-media-grid':'ipq-pair-grid'}">${rows.join('')}</div>`;
 const strong=text=>`<strong>${liveEsc(text||'—')}</strong>`;
 const place=(country,text)=>term?`<div class="ipqt-geo-v">${ipqFlag(country)}${strong(text)}</div>`:`${ipqFlag(country)}<span class="ipq-geo-txt">${liveEsc(text||'—')}</span>`;
 // Rows are [name, cell(column)].
 const table=(cls,corner,columns,rows)=>`<div class="live-scroll"><table class="${cls}"><thead><tr><th>${term?corner:''}</th>${columns.map(c=>`<th>${liveEsc(c)}</th>`).join('')}</tr></thead><tbody>${rows.map(([name,cell])=>`<tr><td>${name}</td>${columns.map(c=>`<td>${cell(c)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;

 const native=!info.country||!info.registered_country?'':info.country===info.registered_country?tag('原生 IP','good'):tag('广播 IP',term?'bad':'warn');
 const mail=port25===true?tag('开放','good'):port25===false?tag('阻断','neutral'):dim('未知');
 const typeProviders=[...new Set([d.usage_types,d.company_types].flatMap(t=>Object.keys(t||{})))];
 const typeCell=types=>c=>{const zh=ipqTypeZh(types?.[c]);return zh?typeTag(zh):dim('—');};
 const types=typeProviders.length?section(term?'三、IP 类型统计':'IP 类型属性',table(term?'ipqt-tbl':'ipq-matrix','数据源',typeProviders,[['使用类型',typeCell(d.usage_types)],['公司类型',typeCell(d.company_types)]])):'';
 const score=([name,v])=>{
  const pct=ipqNormalizeScore(v)??0, [grade,tone]=ipqScoreGrade(pct), value=liveEsc(`${v.value}${v.unit||''}`);
  return `<div class="${p}-score-row"><span class="${p}-score-${term?'k':'name'}">${liveEsc(name)}</span><div class="ipq-bar${term?' ipqt-bar':''}"><svg class="ipq-sbar" aria-hidden="true"><rect class="${p}-sbar-bg" width="100%" height="6" rx="3"/><rect class="${p}-sbar-fg ${pct>60?'high':pct>25?'mid':'low'}" width="${Math.max(2,Math.round(pct))}%" height="6" rx="3"/></svg></div>${term?`<span class="ipqt-score-v ${tone}">${value} <em>${grade}</em></span>`:`${tag(grade,tone)}<span class="ipq-score-val">${value}</span>`}</div>`;
 };
 const scoreList=scores.length?section(term?'四、风控评分':'风控评分',`<div class="${term?'ipqt-score-list':'ipq-score-grid'}">${scores.map(score).join('')}</div>`):'';
 const factorProviders=[...new Set(['CountryCode',...IPQ_FACTORS.map(([k])=>k)].flatMap(k=>Object.keys(factors[k]||{})))];
 const geoSources=Object.keys(d.geo_sources||{}).length?d.geo_sources:Object.fromEntries(Object.entries(factors.CountryCode||{}).map(([k,country])=>[k,{country}]));
 const mark=cls=>`<span class="ipq-sq ${cls}" title="${IPQ_MARKS[cls]}" aria-label="${IPQ_MARKS[cls]}"></span>`;
 const factorCell=v=>term?(v===true?'<span class="ipqt-yes">是</span>':v===false?'<span class="ipqt-no">否</span>':dim('—')):mark(v===true?'flag':v===false?'safe':'na');
 const factorRows=IPQ_FACTORS.map(([k,label])=>[label,c=>factorCell(factors[k]?.[c])]);
 if(term)factorRows.unshift(['地区',c=>{const cc=factors.CountryCode?.[c]||geoSources[c]?.country;return cc?`<span class="ipqt-cc">[${liveEsc(cc)}]</span>`:dim('—');}]);
 const legend=term?'':'<div class="ipq-legend"><span><i class="ipq-sq flag"></i>标记</span><span><i class="ipq-sq safe"></i>未标记</span><span><i class="ipq-sq na"></i>无数据</span></div>';
 const factorTable=factorProviders.length?section(term?'五、风控因子':'风控因子',table(term?'ipq-matrix ipqt-tbl':'ipq-matrix','库',factorProviders,factorRows)+legend):'';
 const mediaRow=([name,{status,country,type}])=>{
  const kind=liveEsc(ipqMediaTypeZh(type)), cc=liveEsc(country||''), state=tag(...ipqMediaDisplay(status));
  return row(name,term
   ?`<div>${state}${cc?` <span class="ipqt-cc">${cc}</span>`:''}${kind?` <em class="ipqt-dim">${kind}</em>`:''}</div>`
   :`${state}${cc?`<span class="ipq-cc">${cc}</span>`:''}${kind?dim(kind):''}`);
 };
 const media=new Map();
 for(const k of [...Object.keys(IPQ_MEDIA),...Object.keys(rawMedia)]){const name=IPQ_MEDIA[k]||k;if(rawMedia[k]&&!media.has(name))media.set(name,rawMedia[k]);}
 const mediaRows=[...media].map(mediaRow);
 const localRows=Object.entries(d.local_media||{}).filter(([,v])=>v?.status).map(([k,{name,status,country}])=>mediaRow([name||k,{status,country}]));
 const platforms=Object.entries(IPQ_PLATFORMS).map(([k,name])=>[name,d.platform_regions?.[k]]).filter(([,v])=>v);
 const geoRows=Object.entries(geoSources).filter(([,v])=>v?.country||v?.city).map(([name,g])=>row(name,place(g.country,g.city||g.country)));
 const geo=geoRows.length?section(term?'七、IP 地理归属':'IP 地理归属',grid(geoRows)):'';
 const sheet=(cls,body)=>`<section class="card live-card ipq-card${cls}"><div class="card-h"><div><h3>IP 质量</h3><div class="live-bgp-sub">更新于 ${time} · ${/Agent$/.test(d.source||'')?'自动检测':'IPQuality 导入'}</div></div><div class="right">${switcher}</div></div>${body}</section>`;

 if(!term){
  const about=[usage&&`使用类型 ${usage}`,info.registered_country?`注册国家 ${info.registered_country}`:info.country&&`定位国家 ${info.country}`].filter(Boolean).join(' · ');
  const list=(title,rows)=>rows.length?section(title,grid(rows)):'';
  const dnsbl=hasBlacklist?tag(listed>0?`黑名单 ${listed}`:'洁净 0',listed>0?'bad':'good')+dim(`总数 ${checked} · 正常 ${Number(blacklist.Clean||0)}`):dim('未检测');
  return sheet('',`<div class="ipq-banner ${risk}"><div class="ipq-verdict ${risk}"><strong>${verdict}</strong><span>${nums.length?`${nums.length} 家数据库 · 综合评分 ${average}`:'多源安全巡检 · 暂无数值评分'}</span></div><div class="ipq-banner-r"><div class="ipq-tags">${native}${tag(current.family.toUpperCase(),'neutral')}</div>${about?`<div class="ipq-banner-meta">${liveEsc(about)}</div>`:''}</div></div>`
   +section('基础信息',`<div class="ipq-kv2"><div class="ipq-kv-row"><span>ASN</span><strong>${asn||'—'}</strong></div><div class="ipq-kv-row"><span>组织</span>${strong(info.organization)}</div></div>`)
   +list('流媒体与 AI 解锁',mediaRows)+list('本地特色流媒体',localRows)+scoreList+factorTable
   +list('平台地区识别',platforms.map(([name,v])=>row(name,liveEsc(v),' ipq-mono')))
   +(port25!==undefined||hasBlacklist?section('邮件能力',grid([row('TCP 25',mail),row('DNSBL',dnsbl)])):'')+types+geo);
 }

 const netflix=rawMedia.Netflix, hits=Array.isArray(extra.blacklist_hits)?extra.blacklist_hits:[];
 const share=checked>0?Math.min(100,Math.round(listed/checked*100)):0;
 const basics=[
  row('自治系统号',`<strong class="ipqt-accent">${asn||'—'}</strong>`),
  row('组织',strong(info.organization)),
  row('定位地区',place(info.country,[info.country&&`[${info.country}]`,info.city].filter(Boolean).join(' '))),
  row('注册国家',place(info.registered_country,info.registered_country&&`[${info.registered_country}]`)),
  row('时区',strong(extra.timezone)),
  row('IP 类型',`<div>${native||dim('—')}${usage?` ${typeTag(usage)}`:''}</div>`),
  row('综合评估',`<div>${tag(verdict,{none:'neutral',low:'good',mid:'warn',high:'bad'}[risk])}${nums.length?` <em class="ipqt-dim">${nums.length} 库均分 ${average}</em>`:''}</div>`),
 ];
 const extras=[
  row('Netflix 地区',`<div class="ipqt-geo-v">${netflix?`${ipqFlag(netflix.country||info.country)}<span class="ipqt-cc">[${liveEsc(netflix.country||info.country||'—')}]</span> ${tag(...ipqMediaDisplay(netflix.status))}`:dim('—')}</div>`),
  row('AS 域名',strong(extra.as_domain)),
  row('注册机构',strong(extra.rir)),
  row('Anycast',strong(extra.anycast===true?'是':extra.anycast===false?'否':'')),
  row('TCP 25 邮件',`<div>${mail}</div>`),
  row('黑名单状态',`<div class="ipqt-bl-stat">${hasBlacklist?`<svg class="ipqt-bl-svg" aria-hidden="true"><rect class="ipqt-bl-ok" width="100%" height="7" rx="3.5"/>${share>0?`<rect class="ipqt-bl-hit" width="${Math.max(4,share)}%" height="7" rx="3.5"/>`:''}</svg><strong class="${listed>0?'ipqt-yes':'ipqt-no'}">${listed}/${checked}</strong>`:dim('未检测')}</div>`),
 ];
 if(extra.total_reports!==undefined)extras.push(row('Abuse 举报数',strong(String(extra.total_reports))));
 if(hits.length)extras.push(`<div class="ipqt-bl-wrap">${dim('权威黑名单')}<div class="ipqt-bl-tags">${hits.map(h=>`<span class="ipqt-bl-chip ${h.listed?'hit':'clean'}">${liveEsc(h.name)}</span>`).join('')}</div></div>`);
 const column=(title,rows)=>`<div class="ipqt-col"><div class="ipqt-sec-h">${title}</div>${rows.join('')}</div>`;
 const chips=platforms.length?`<div class="ipqt-plat-row">${platforms.map(([name,v])=>`<span class="ipqt-plat-chip"><em>${name}</em><b>${liveEsc(v)}</b></span>`).join('')}</div>`:'';
 const unlocks=mediaRows.length||localRows.length||chips?section('六、流媒体解锁与平台地区识别',grid([...mediaRows,...localRows])+chips):'';
 return sheet(' ipq-term-wrap',`<div class="ipqt-shell"><div class="ipqt-topbar"><span class="ipqt-dots"><i class="d-r"></i><i class="d-y"></i><i class="d-g"></i></span><span class="ipqt-title">IP 质量体检报告 · ${asn||'NODE'} · ${current.family.toUpperCase()}</span><span class="ipqt-ver">${liveEsc(d.version||'HopAgent')}</span></div><div class="ipqt-body"><div class="ipqt-top2">${column('一、基础信息',basics)}${column('二、附加信息',extras)}</div>${types}${scoreList}${factorTable}${unlocks}${geo}<div class="ipqt-foot">报告时间：${time} · 节点公网 IP 已脱敏隐藏</div></div></div>`);
}
function benchFmtNum(v, dec=0){
 if(typeof v!=='number'||!Number.isFinite(v))return '—';
 return v.toLocaleString('en-US',{minimumFractionDigits:dec,maximumFractionDigits:dec});
}
function benchFmtAxis(v){
 if(v>=1000000)return (v/1000000).toFixed(1).replace(/\.0$/,'')+'M';
 if(v>=1000)return (v/1000).toFixed(1).replace(/\.0$/,'')+'K';
 return String(+v.toFixed(2));
}
/* Ticks from 0 to just above `max`, about `parts` of them, on round numbers. */
function roundTicks(max,parts){
 const rough=max*1.05/parts, unit=10**Math.floor(Math.log10(rough));
 const step=[1,2,2.5,5,10].find(k=>k*unit>=rough)*unit;
 return Array.from({length:Math.ceil(max*1.05/step)+1},(_,i)=>i*step);
}
const DAY=86400, dayNumber=day=>Date.parse(`${day}T00:00:00Z`)/1000/DAY;
/* Thirty days on the axis whether or not every day has a run, so one run reads as one run. */
function benchChart(cfg,days){
 const narrow=isNarrow(), box={w:chartWidth(),h:narrow?200:280,l:46,r:14,t:14,b:26}, {w,h,l,r,t,b}=box;
 const rows=days.filter(day=>cfg.pick(day)), values=cfg.series.flatMap(s=>rows.map(s.value).filter(isNum));
 const end=Math.max(Math.floor((Date.now()/1000+8*3600)/DAY),...rows.map(row=>dayNumber(row.day))), start=end-30;
 const ticks=roundTicks(Math.max(...values,1),narrow?3:4), hi=ticks.at(-1);
 const fx=at=>l+(at-start)/30*(w-l-r), fy=v=>h-b-Math.max(0,v)/hi*(h-t-b);
 const drawn=cfg.series.map(s=>{
  const color=CHART_COLORS[s.tone];
  const points=rows.map(row=>({at:dayNumber(row.day),v:s.value(row)})).filter(p=>isNum(p.v)).map(p=>({...p,x:fx(p.at),y:fy(p.v)}));
  const line=points.length>1?`<polyline fill="none" stroke="${color}" stroke-width="2" stroke-linejoin="round" points="${points.map(p=>`${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' ')}"/>`
   :points.length?`<path d="M${l} ${points[0].y.toFixed(1)}H${w-r}" stroke="${color}" stroke-width="1.3" stroke-dasharray="3 4" opacity="0.45"/>`:'';
  return {svg:line+points.map(p=>`<circle cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="${points.length>1?3:4.5}" fill="${color}"/>`).join(''),series:{...s,points}};
 });
 const label=at=>dayText(at*DAY+DAY/2);
 chartModels.set(cfg.id,{...box,tolerance:0.5,timeText:label,series:drawn.map(d=>d.series)});
 return chartPlot(cfg,box,{
  y:ticks.map(v=>[fy(v),benchFmtAxis(v)]),
  x:Array.from({length:narrow?5:11},(_,i)=>end-i*(narrow?7:3)).map(at=>[fx(at),label(at)]),
  layers:drawn.map(d=>d.svg).join(''),nodata:values.length?'':'还没有跑分结果',span:'30 天趋势',
 });
}
function renderBenchCard(nodeId){
 const data=benchState.nodeId===nodeId?benchState.data:null;
 const panel=(note,body,right='')=>sheet({title:'性能跑分',note,right,attrs:` id="live-bench-box" data-bench-node="${nodeId}"`},body);
 if(!data)return panel('最近 30 天',`<div class="sheet-sec">${benchState.error
  ?empty('读不到跑分结果','网络或服务器暂时出了问题。',`<button type="button" class="btn sm" data-retry-bench="${nodeId}">重试</button>`)
  :'<p class="muted tiny">正在读取跑分结果…</p>'}</div>`);
 const days=Array.isArray(data.series)?data.series:[], latest=data.latest||{};
 const {diskBlock:block,diskMode}=benchState, [unit,suffix,dec]=diskMode==='throughput'?['MB/s','mbs',1]:['IOPS','iops',0];
 // One view: what to read from a day's results, and its lines as [label, tone, field].
 const view=(id,title,pick,lines,unit='',dec=0)=>({id,title,pick,unit,dec,lines});
 const cores=[['单核','blue','single'],['多核','amber','multi']];
 // A machine shows the Geekbench versions it has results for, and Sysbench by name only where it was the tool.
 const views=[
  ...[5,6].filter(v=>days.some(day=>day[`geekbench${v}`])).map(v=>view(`gb${v}`,`Geekbench ${v}`,day=>day[`geekbench${v}`],cores)),
  view('cpu',latest.sysbench?.tool==='sysbench'?'Sysbench':'CPU',day=>day.sysbench,cores,'/s',1),
  view('memory','内存',day=>day.memory,[['读','blue','read_mibs'],['写','amber','write_mibs']],'MiB/s',1),
  view('disk','磁盘',day=>day.disk?.[block],[['读','blue',`read_${suffix}`],['写','amber',`write_${suffix}`],['读写','emerald',`total_${suffix}`]],unit,dec),
 ];
 const shown=views.find(v=>v.id===benchState.tab)||views[0], now=shown.pick(latest);
 const controls=shown.id==='disk'?`<div class="sheet-ctl">${segment('data-bench-block',['4k','64k','512k','1m'].map(b=>[b,b]),block,'读写块大小')}${segment('data-bench-dmode',[['throughput','吞吐'],['iops','IOPS']],diskMode,'磁盘指标')}</div>`:'';
 const chart=benchChart({id:'bench',title:`${shown.title}跑分`,pick:shown.pick,series:shown.lines.map(([label,tone,key])=>({label,tone,value:day=>shown.pick(day)[key],fmt:v=>`${benchFmtNum(v,shown.dec)} ${shown.unit}`.trim()}))},days);
 return panel(`最近 30 天${data.latest_at?` · 更新于 ${dayClockText(data.latest_at)}`:''}`,
  `<div class="sheet-lead">${controls}${figures(shown.lines.map(([label,tone,key])=>[label,benchFmtNum(now?.[key],shown.dec),now?shown.unit:'',tone]))}</div><div class="sheet-sec">${chart}</div>`,
  segment('data-bench-tab',views.map(v=>[v.id,v.title]),shown.id,'跑分项目'));
}
function paintBenchBox(){
 const box=live$('live-bench-box');if(!box)return;
 const nid=Number(box.dataset.benchNode);
 box.outerHTML=renderBenchCard(nid);
}
async function fillBenchmarks(nodeId){
 const box=live$('live-bench-box');if(!box)return;
 if(benchState.nodeId!==nodeId){benchState.nodeId=nodeId;benchState.data=null;benchState.error=false;}
 try{
  const r=await fetch(`/api/nodes/${nodeId}/benchmarks`,{cache:'no-store',redirect:'error'});
  if(!r.ok)throw Error();
  const d=await r.json();
  benchState.nodeId=nodeId; benchState.data=d; benchState.error=false;
  if(live$('live-bench-box')?.isConnected&&Number(live$('live-bench-box').dataset.benchNode)===nodeId)paintBenchBox();
 }catch{if(benchState.nodeId===nodeId&&!benchState.data){benchState.error=true;if(live$('live-bench-box')?.isConnected)paintBenchBox();}}
}
const reportFamLabel=()=>String(reportState.family||'').replace(/^ipv/i,'IPv');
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
 }catch{if(box.isConnected)box.innerHTML=empty('读不到检测报告','网络或服务器暂时出了问题。','<button type="button" class="btn sm" data-retry-reports>重试</button>');}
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
 const list=state.nodes;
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
 if(!n)return card('节点详情',(state.loading?empty('正在读取机器…'):empty('找不到这台机器','它可能已经下架，返回列表看看其他机器。')),'<a class="btn" href="#monitor">← 返回监控</a>');
 const visibleTabs=tabs.filter(t=>t!=='国际'||n.intl_enabled);
 if(!visibleTabs.includes(state.tab))state.tab='概览';
 const tab=state.tab;
 const facts=`<div class="live-kvs">${kv('商家',liveText(n.provider))}${kv('地区',displayLocation(n))}${kv('CPU',shortCpuSpec(n))}${kv('内存',shortMemSpec(n))}${kv('硬盘',shortDiskSpec(n))}${kv('价格',liveText(n.price))}</div>`;
 const tri=LiveObs.renderOverviewLatencyCard(n);
 const overview=()=>tri+metricsCard(n);
 const reportPane=kind=>{
  const hasCache=reportState.nodeId===n.id&&Array.isArray(reportState.items)&&reportState.items.length;
  const inner=hasCache?(kind==='bgp'?renderBgpView(reportState.items):renderIpQualityView(reportState.items)):'<p>正在读取报告…</p>';
  return `<section id="public-reports" data-node="${n.id}" data-kind="${kind}">${inner}</section>`;
 };
 const obsPane=kind=>`<div id="live-obs-pane" data-obs-node="${n.id}" data-obs-kind="${kind}"><p class="muted">正在读取实测数据…</p></div>`;
 const contents={BGP:()=>reportPane('bgp'),'IP 质量':()=>renderBlockCard(n)+reportPane('ipquality'),概览:overview,规格:()=>card('套餐与规格',facts)+inventoryCard(n),延迟:()=>obsPane('latency'),测速:()=>obsPane('speed'),国际:()=>obsPane('intl'),路由:()=>obsPane('routes'),性能:()=>renderBenchCard(n.id)+perfLoadSection(n)};
 return `<div class="nhead live-detail-head"><div class="detail-top-bar"><a href="#monitor" class="muted detail-back-link">← 返回监控</a>${detailNodeSwitcher(n)}</div><div class="live-node-title">${flag(n)}<h1>${liveEsc(n.name)}</h1>${badge(n)}${blockPillsHtml(n)}</div><p>${liveEsc(liveText(n.provider))} · ${liveEsc(displayLocation(n))} · ${liveEsc(liveText(n.price))}</p><div class="flex">${pick(n)}</div><div class="tabs live-tabs" role="tablist">${visibleTabs.map(t=>`<button class="${tab===t?'on':''}" type="button" role="tab" aria-selected="${tab===t}" data-detail-tab="${t}">${t}</button>`).join('')}</div></div>${contents[tab]()}`;
}
/* Show what is already known, read what is missing, then show the result. A background refresh keeps
   the pane as it is until the answer is there. */
async function fillObsPane(force=false,paintFirst=true){
 const box=live$('live-obs-pane');if(!box)return;
 const id=Number(box.dataset.obsNode), pane=LiveObs.panes[box.dataset.obsKind];
 const paint=()=>{
  const n=nodeById(id);if(!n||!box.isConnected)return;
  box.innerHTML=pane.render(n);
  LiveObs.syncSliderDom();
  clampOpenPopups();
 };
 if(paintFirst)paint();
 await pane.load(nodeById(id),force);
 paint();
}
let draft=[];
function renderRelayPicker(){const root=live$('relay-items');if(!root)return;const q=live$('relay-search').value.trim().toLowerCase();const destId=Number(obs.chains.find(c=>c.id===obs.pickerChain)?.dest||0);const items=state.nodes.filter(n=>n.id!==destId&&[n.name,n.location,n.provider].join(' ').toLowerCase().includes(q));root.innerHTML=items.length?items.map(n=>`<label class="relay-pick"><input type="checkbox" data-relay-id="${n.id}" ${draft.includes(n.id)?'checked':''}><span>${liveEsc(n.name)}<small>${liveEsc(n.location)} · ${statusLabel(n)}</small></span>${flag(n)}</label>`).join(''):'<p class="muted">没有匹配机器。</p>';live$('relay-count').textContent=`已选 ${draft.length} 台`;}
function paintOverviewLatency(n){
 const card=live$('ov-lat-card');
 if(!n||Number(card?.dataset.ovNode)!==n.id)return;
 card.outerHTML=LiveObs.renderOverviewLatencyCard(n);
 clampOpenPopups();
}
async function fillOverviewLatency(id,force=false){
 if(!live$('ov-lat-card'))return;
 await LiveObs.loadOverview(nodeById(id),force);
 paintOverviewLatency(nodeById(id));
}
const POPUP_CLAMP_SEL='.ov-prov-pop,.km-pop,.mtx-pop,.ov-custom-pop,.rt-proto-pop,.net-dd-prov,.cmp-pop,.cmp-prov-pop,.detail-node-pop';
const POPUP_ROW_SEL='.km-bar-top,.km-actions,.ov-lat-head,.mon-series-row,.intl-head,.rt-toolbar,.stop-origin-pick,.cmp-card-head,.cmp-scope-bar,.detail-top-bar,.detail-sw-dd';
/* Keep open menus on screen: flip to the other side, or span the whole row where neither side fits. */
function clampOpenPopups(){
 const edge=8, width=document.documentElement.clientWidth;
 for(const pop of document.querySelectorAll(POPUP_CLAMP_SEL)){
  const wrap=pop.parentElement, row=pop.closest('.detail-top-bar')||pop.closest(POPUP_ROW_SEL)||wrap.parentElement;
  pop.classList.remove('pop-flip-l','pop-flip-r','pop-span-full');
  wrap.classList.remove('pop-span-parent');
  row.classList.remove('pop-span-anchor');
  let r=pop.getBoundingClientRect();
  const offLeft=()=>r.left<edge, offRight=()=>r.right>width-edge;
  if(r.width<=0||!(offLeft()||offRight()))continue;
  const [flip,offOther]=offLeft()?['pop-flip-l',offRight]:['pop-flip-r',offLeft];
  pop.classList.add(flip);
  r=pop.getBoundingClientRect();
  if(!offOther())continue;
  pop.classList.replace(flip,'pop-span-full');
  wrap.classList.add('pop-span-parent');
  row.classList.add('pop-span-anchor');
 }
}
function rerenderNetwork(){if(routeFromHash().view==='network'&&!obs.netMenu&&!live$('relay-dialog')?.open){live$('live-app').innerHTML=LiveObs.renderNetworkView();clampOpenPopups();}}
function render(){const r=routeFromHash(), navActive=r.view==='node'?'monitor':r.view;document.querySelectorAll('[data-live-nav]').forEach(a=>{const yes=a.dataset.liveNav===navActive;a.classList.toggle('on',yes);if(yes)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current');});
 live$('live-app').innerHTML=r.view==='node'?detailPage(nodeById(r.id)):r.view==='monitor'?LiveMonitor.render():r.view==='compare'?LiveCompare.render():LiveObs.renderNetworkView();
 clampOpenPopups();const history=live$('live-history-body');if(history)requestHistory(r.id,currentRange);if(r.view!=='network')LiveObs.stopPeerPoll();if(r.view==='node'){fillReports();fillObsPane();fillOverviewLatency(r.id);fillBenchmarks(r.id);}if(r.view==='network'){LiveObs.syncPeerProbes();LiveObs.fetchMatrix().then(()=>{if(routeFromHash().view==='network'){rerenderNetwork();LiveObs.syncPeerProbes();}});}}
const isTypingField=()=>Boolean(document.activeElement?.matches?.('input,textarea,select,[contenteditable="true"]'));
function patchNodeDetailLive(id){
 const cur=nodeById(id);
 if(!cur)return false;
 const b=document.querySelector('.live-node-title .status-tag');
 if(b){const nh=badge(cur);if(b.outerHTML!==nh)b.outerHTML=nh;}
 const mc=live$('live-metrics-card');
 if(mc){const nh=metricsCard(cur);if(mc.outerHTML!==nh)mc.outerHTML=nh;}
 return true;
}
function changeCompare(id){
 if(id===null){
  const prev=[...state.compare];
  if(!prev.length)return;
  state.compare=[];
  liveUndo(`已清空 ${prev.length} 台对比`,()=>{state.compare=prev.filter(x=>nodeById(x));saveLivePrefs();if(routeFromHash().view==='compare')LiveCompare.patchSelection();else render();});
 }
 else if(state.compare.includes(id))state.compare=state.compare.filter(x=>x!==id);
 else if(state.compare.length<5&&nodeById(id))state.compare.push(id);
 else return;
 saveLivePrefs();
 if(routeFromHash().view==='compare')LiveCompare.patchSelection();
 else render();
}
/* Add a live reading newer than the last one to a slot's pulse bar. Returns whether there was one. */
function pushPulse(slot,info,lastAt){
 if(!(info.at>0&&info.at>(slot._lastPulseAt??lastAt)))return false;
 slot._lastPulseAt=info.at;
 const ms=isNum(info.pulse_ms)?info.pulse_ms:info.status==='ok'&&isNum(info.last_ms)?info.last_ms:null;
 const pulse=[ms===null?null:Math.round(ms*10)/10,isNum(info.loss)?Math.round(info.loss):ms===null?100:0];
 (slot.pulses??=[]).push(pulse);
 slot.pulses.splice(0,slot.pulses.length-32);
 return true;
}
/* Fold a live reading into the summaries the lists show. Returns whether anything changed. */
function applyLiveLatencyDelta(n,ll){
 const summary=n.network_summary??={cn:{},intl:{},custom:[]};
 const blank=()=>({median_ms:null,fail_rate:null,samples:0});
 let changed=false;
 for(const [reg,cars] of Object.entries(ll.cn||{}))for(const [car,fams] of Object.entries(cars||{}))for(const [fam,info] of Object.entries(fams||{})){
  if(!info)continue;
  const slot=((((summary.cn??={})[reg]??={})[car]??={})[fam]??={all:blank(),peak:blank(),route_label:''});
  const all=slot.all??=blank(), lastAt=all.last_at||0;
  if(info.at>=lastAt&&isNum(info.last_ms)){
   if(all.last_ms!==info.last_ms){all.last_ms=info.last_ms;changed=true;}
   all.last_at=info.at;
   all.median_ms??=info.last_ms;
  }
  if(pushPulse(slot,info,lastAt))changed=true;
 }
 for(const item of nodeCustomList(n)){
  const info=ll.custom?.[item.target_id], lastAt=item.last_at||0;
  if(!info)continue;
  if(info.at>=lastAt){
   const ms=isNum(info.last_ms)?info.last_ms:null;
   if(item.last_ms!==ms){item.last_ms=ms;changed=true;}
   item.last_at=info.at;
  }
  if(pushPulse(item,info,lastAt))changed=true;
 }
 return changed;
}
function ingestNodes(data){if(!Array.isArray(data.nodes))throw Error('节点响应格式异常');if(data.site&&typeof data.site==='object')applySiteBranding(data.site);if('cn_display' in data)applyCnDisplay(data);if('intl_enabled' in data)state.intlEnabled=Boolean(data.intl_enabled);const prevById=new Map(state.nodes.map(n=>[n.id,n]));const ids=new Set();state.nodes=data.nodes.filter(n=>n&&Number.isSafeInteger(n.id)&&n.id>0&&typeof n.name==='string'&&typeof n.location==='string'&&!ids.has(n.id)&&ids.add(n.id)).map(n=>{const prev=prevById.get(n.id);let metrics=cleanMetrics(n.metrics),metricsAt=stamp(n.metrics_at),lastSeen=typeof n.last_seen==='number'?n.last_seen:null,status=['online','offline','pending'].includes(n.status)?n.status:'pending',traffic=n.traffic_summary&&typeof n.traffic_summary==='object'?n.traffic_summary:null,uptime=nonnegative(n.uptime_seconds),quota=cleanTrafficQuota(n.traffic_quota);if(prev&&prev.metrics_at!==null&&(metricsAt===null||prev.metrics_at>metricsAt)){metrics=prev.metrics;metricsAt=prev.metrics_at;if(prev.last_seen!==null&&(lastSeen===null||prev.last_seen>lastSeen)){lastSeen=prev.last_seen;status=prev.status;if(prev.uptime_seconds!==null)uptime=prev.uptime_seconds;}if(prev.traffic_summary)traffic=prev.traffic_summary;if(prev.traffic_quota)quota=prev.traffic_quota;}const cnOn='cn_enabled' in n?Boolean(n.cn_enabled):state.cnDisplayPairs.length>0;const built={id:n.id,intl_enabled:Boolean(n.intl_enabled),name:n.name,provider:typeof n.provider==='string'?n.provider:'',group_name:typeof n.group_name==='string'?n.group_name.trim():'',location:n.location,specs:typeof n.specs==='string'?n.specs:'',price:typeof n.price==='string'?n.price:'',os:typeof n.os==='string'?n.os.trim().slice(0,40):'',uptime_seconds:uptime,last_seen:lastSeen,ipv6_configured:typeof n.ipv6_configured==='boolean'?n.ipv6_configured:null,ipv6_egress:typeof n.ipv6_egress==='boolean'?n.ipv6_egress:null,status,metrics,metrics_at:metricsAt,hardware:cleanHardware(n.hardware),geo:cleanGeo(n.geo),reports_summary:n.reports_summary&&typeof n.reports_summary==='object'?n.reports_summary:null,network_summary:n.network_summary&&typeof n.network_summary==='object'?n.network_summary:null,traffic_summary:traffic,traffic_quota:quota,block_summary:cleanBlockSummary(n.block_summary),overview_latency:cleanOverviewLatency(n.overview_latency),cn_enabled:cnOn,cn_probe_interval:cnOn&&Number.isInteger(n.cn_probe_interval)&&n.cn_probe_interval>0?n.cn_probe_interval:60};if(prev?.last_live_latency)applyLiveLatencyDelta(built,prev.last_live_latency);built.last_live_latency=prev?.last_live_latency||null;return built;});const valid=new Set(state.nodes.map(n=>n.id));LiveObs.pruneDeletedNodes(valid);const prevCmpLen=state.compare.length;state.compare=state.compare.filter(id=>valid.has(id));if(state.compare.length!==prevCmpLen)saveLivePrefs();if(state.cmpGroup&&!state.nodes.some(n=>n.group_name===state.cmpGroup))state.cmpGroup='';if(state.cmpLoc&&!state.nodes.some(n=>nodeCountryCode(n)===state.cmpLoc))state.cmpLoc='';}
const NODES_SNAP_KEY='hop.live.snap.v1';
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
/* What is measured where. The page is drawn anew when this changes, not only its numbers. */
const latencySetup=()=>JSON.stringify([state.cnDisplay,state.cnDefault,state.intlEnabled,state.nodes.map(n=>[n.id,n.cn_enabled,n.cn_probe_interval,n.intl_enabled])]);
async function refresh(silent=false){if(loading)return;loading=true;clearTimeout(retryTimer);retryTimer=0;const prevIds=state.nodes.map(n=>n.id).join(',');const prevSetup=latencySetup();const hadNodes=state.nodes.length>0;const hadErr=Boolean(state.error);let suppressSilentErr=false,notModified=false;try{const reqHeaders=(hadNodes&&nodesEtag)?{'If-None-Match':nodesEtag}:{};const r=await fetch('/api/nodes',{credentials:'same-origin',cache:'no-store',redirect:'error',headers:reqHeaders});if(r.status===304&&hadNodes){notModified=true;state.updated=new Date();state.error='';silentFailCount=0;}else{if(!r.ok)throw Error('服务暂时不可用（HTTP '+r.status+'）');nodesEtag=r.headers.get('ETag')||'';const data=await r.json();ingestNodes(data);saveNodesSnap(data);state.updated=new Date();state.error='';silentFailCount=0;}markConnOk();}catch(e){markConnFail();const msg=friendlyFetchError(e);if(silent&&hadNodes&&silentFailCount<1){silentFailCount++;suppressSilentErr=true;retryTimer=setTimeout(()=>refresh(true),2500);}else{silentFailCount++;state.error=msg;live$('live-status').textContent=msg;}}finally{loading=false;state.loading=false;if(suppressSilentErr)return;const curIds=state.nodes.map(n=>n.id).join(',');if(silent&&hadNodes&&latencySetup()!==prevSetup&&!isTypingField()){render();return;}const r=routeFromHash();if(r.view==='compare'&&live$('cmp-body')){if(notModified)LiveCompare.refreshDetails();else LiveCompare.patchSelection(true);return;}if(silent&&hadNodes){if(notModified&&!hadErr&&!state.error)return;if(r.view==='monitor'&&prevIds===curIds){if(!LiveMonitor.patchLive()&&!isTypingField())render();}else if(r.view==='node'){if(!patchNodeDetailLive(r.id)){if(!isTypingField())render();}else{const bc=live$('live-block-card');const cur=nodeById(r.id);if(bc&&cur)bc.outerHTML=renderBlockCard(cur);if(state.tab==='概览')fillOverviewLatency(r.id);}}else if(r.view==='network'){if(prevIds!==curIds&&!obs.netMenu&&!isTypingField())render();}else if(prevIds!==curIds&&!isTypingField()){render();}}else{render();}}}
async function refreshLive(){
 if(sseActive||liveLoading||loading||document.hidden||state.loading||!state.nodes.length||live$('relay-dialog')?.open)return;
 liveLoading=true;
 try{
  const reqHeaders=liveEtag?{'If-None-Match':liveEtag}:{};
  const r=await fetch('/api/nodes/live',{credentials:'same-origin',cache:'no-store',redirect:'error',headers:reqHeaders});
  if(r.status===304){
   markConnOk();
   state.updated=new Date();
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
 const {metrics_at,metrics}=cur, sample={seen_at:metrics_at,metrics_at,metrics};
 const points=entry.samples;
 entry.end=Math.max(entry.end||0,metrics_at);
 const cutoff=entry.end-rangeDelta.live;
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
function applyLiveSnapshot(data){
  if(!Array.isArray(data?.nodes))return;
  const cnDispChanged=('cn_display' in data)&&applyCnDisplay(data);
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
  let latConfigChanged=cnDispChanged||intlChanged;
  const latChangedNodes=[];
  for(const u of data.nodes){
   const n=byId.get(u.id);
   if('intl_enabled' in u&&Boolean(u.intl_enabled)!==Boolean(n.intl_enabled)){
    n.intl_enabled=Boolean(u.intl_enabled);
    latConfigChanged=true;
   }
   if('cn_enabled' in u){
    const nextCnOn=Boolean(u.cn_enabled);
    if(nextCnOn!==n.cn_enabled){
     n.cn_enabled=nextCnOn;
     latConfigChanged=true;
    }
    const nextIv=nextCnOn&&Number.isInteger(u.cn_probe_interval)&&u.cn_probe_interval>0?u.cn_probe_interval:60;
    if(nextIv!==n.cn_probe_interval){
     n.cn_probe_interval=nextIv;
     latConfigChanged=true;
    }
   }
   if(typeof u.last_seen==='number'||u.last_seen===null)n.last_seen=u.last_seen;
   if(['online','offline','pending'].includes(u.status))n.status=u.status;
   if(typeof u.ipv6_configured==='boolean'||u.ipv6_configured===null)n.ipv6_configured=u.ipv6_configured;
   if(typeof u.ipv6_egress==='boolean'||u.ipv6_egress===null)n.ipv6_egress=u.ipv6_egress;
   if(typeof u.uptime_seconds==='number'||u.uptime_seconds===null)n.uptime_seconds=nonnegative(u.uptime_seconds);
   n.metrics=cleanMetrics(u.metrics);
   n.metrics_at=stamp(u.metrics_at);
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
  if(latConfigChanged&&!isTypingField()){
   render();
   return;
  }
  if(rt.view==='monitor'){
   LiveMonitor.patchLive();
  }else if(rt.view==='node'){
   patchNodeDetailLive(rt.id);
   if(state.tab==='性能'&&currentRange==='live'&&!document.querySelector('.load-tip.on'))appendLiveHistory(nodeById(rt.id));
   if(state.tab==='概览'){
    const n=latChangedNodes.find(n=>n.id===rt.id);
    if(n&&!obs.menu)paintOverviewLatency(n);
   }
  }else if(rt.view==='compare'){
   LiveCompare.patchLive();
  }
}
let publicStream=null, sseActive=false, publicHideTimer=0, invalidateTimer=0;
let invalidatedPane=null;
function schedulePublicRefresh({scope,node_id}){
 const rt=routeFromHash();
 if(rt.view==='node'&&rt.id===node_id){
  const report=live$('public-reports'), pane=live$('live-obs-pane');
  if(report&&(scope==='reports'||scope===report.dataset.kind))invalidatedPane=report;
  if(pane&&pane.dataset.obsKind==={route:'routes',speedtest:'speed'}[scope])invalidatedPane=pane;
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
  if(live$('relay-dialog')?.open)return;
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
  if(!applyLiveLatencyDelta(n,live_latency))return;
  state.updated=new Date();
  const rt=routeFromHash();
  if(rt.view==='monitor')LiveMonitor.patchLive();
  else if(rt.view==='compare')LiveCompare.patchLive(n.id);
  else if(rt.view==='node'&&rt.id===n.id&&state.tab==='概览'&&!obs.menu)paintOverviewLatency(n);
 });
 listen('peer_probe',({src_id,results,at})=>{
  LiveObs.ingestRealtimePeerProbes(src_id,results,at);
  rerenderNetwork();
 });
 listen('invalidate',schedulePublicRefresh);
}
/* Show a tip beside `target`, kept inside the stage that holds it. */
function showTip(id,target,html,{width,height,offset=120,above=false}){
 const tip=live$(id), s=tip.parentElement.getBoundingClientRect(), r=target.getBoundingClientRect();
 tip.innerHTML=html;
 positionLiveElement(tip,{
  left:Math.max(8,Math.min(s.width-width,r.left-s.left+r.width/2-offset))+'px',
  top:Math.max(8,Math.min(s.height-height,above?r.top-s.top-42:r.bottom-s.top+8))+'px',
 });
 tip.classList.add('on');
}
const hideTip=id=>live$(id)?.classList.remove('on');
function bgpClearFocus(){
 document.querySelectorAll('#live-bgp-canvas .dim,#live-bgp-canvas .on').forEach(el=>el.classList.remove('dim','on'));
 hideTip('live-bgp-tip');
}
/* Dim everything but `nodes` and `edges`, and mark the ones in focus. */
function bgpHighlight(el,nodes,focused,edges,html){
 const mark=(item,lit,on)=>{item.classList.toggle('dim',!lit);item.classList.toggle('on',on);};
 document.querySelectorAll('#live-bgp-canvas .live-bgp-node').forEach(n=>{const asn=Number(n.dataset.bgpNode);mark(n,nodes.has(asn),focused.has(asn));});
 document.querySelectorAll('#live-bgp-canvas .live-bgp-edge').forEach(e=>{const lit=edges.has(e.dataset.bgpEdge);mark(e,lit,lit);});
 showTip('live-bgp-tip',el,html,{width:268,height:96});
}
function bgpFocusNode(el){
 const g=reportState.bgpGraph;if(!g)return;
 const asn=Number(el.dataset.bgpNode), nodes=bgpAncestors(asn,g.edges);
 const upstream=new Set(nodes), edges=new Set();
 for(const e of g.edges){
  const own=e.from===asn||e.to===asn;
  if(own){nodes.add(e.from);nodes.add(e.to);}
  if(own||(upstream.has(e.from)&&upstream.has(e.to)))edges.add(e.from+'|'+e.to);
 }
 const role={source:'源网络',tier1:'Tier 1',transit:'中转网络'}[el.dataset.tier]||'自治系统';
 bgpHighlight(el,nodes,new Set([asn]),edges,`<b>AS${asn}</b>${el.dataset.name?' · '+liveEsc(el.dataset.name):''}<small>${role} · 出现于 ${liveEsc(el.dataset.count)} / ${g.total} 条公开路径</small>`);
}
function bgpFocusEdge(el){
 const g=reportState.bgpGraph;if(!g)return;
 const [u,v]=el.dataset.bgpEdge.split('|').map(Number), ends=new Set([u,v]);
 bgpHighlight(el,ends,ends,new Set([el.dataset.bgpEdge]),`<b>AS${u} → AS${v}</b><small>观测路径 ${liveEsc(el.dataset.count)} / ${g.total} 条（源 → 对等方向）</small>`);
}
document.addEventListener('pointerover',e=>{
 const over=sel=>e.target.closest?.(sel);
 let el;
 if(el=over('.load-svg'))handleLoadHover(el,e.clientX);
 else if(el=over('[data-mon-row-key]'))LiveObs.highlightSeries(el.dataset.monRowKey);
 else if(el=over('[data-prov-tip]'))showTip('obs-cnmap-tip',el,liveEsc(el.dataset.provTip),{width:300,height:64,offset:135,above:true});
 else if(el=over('[data-net-tip]'))showTip('net-map-tip',el,liveEsc(el.dataset.netTip),{width:260,height:56});
 else if(reportState.bgpPan.drag)return;
 else if(el=over('.live-bgp-node'))bgpFocusNode(el);
 else if(el=over('.live-bgp-edge'))bgpFocusEdge(el);
});
document.addEventListener('pointerout',e=>{
 const left=sel=>e.target.closest?.(sel)&&!e.relatedTarget?.closest?.(sel);
 if(left('#cmp-chart-svg'))LiveCompare.clearHover();
 else if(left('.load-svg'))clearLoadHover();
 else if(left('#mon-chart-svg'))LiveObs.clearChartHover();
 else if(e.target.closest?.('[data-mon-row-key]'))LiveObs.highlightSeries('');
 else if(e.target.closest?.('[data-prov-tip]'))hideTip('obs-cnmap-tip');
 else if(e.target.closest?.('[data-net-tip]'))hideTip('net-map-tip');
 else if(e.target.closest?.('.live-bgp-node,.live-bgp-edge'))bgpClearFocus();
});
document.addEventListener('focusin',e=>{const n=e.target.closest?.('.live-bgp-node');if(n)bgpFocusNode(n);});
document.addEventListener('focusout',e=>{if(e.target.closest?.('.live-bgp-node'))bgpClearFocus();});
document.addEventListener('pointerdown',e=>{
 if(e.button!==0)return;
 const handle=e.target.closest?.('[data-mon-sl]');
 if(handle){
  e.preventDefault();
  try{handle.setPointerCapture(e.pointerId);}catch{}
  LiveObs.startSliderDrag(handle.dataset.monSl,live$('mon-slider-track'),e.clientX);
  return;
 }
 const stage=e.target.closest?.('#live-bgp-stage'), pan=reportState.bgpPan;
 if(!stage||e.target.closest('.live-bgp-ctl'))return;
 stage.setPointerCapture?.(e.pointerId);
 pan.drag={id:e.pointerId,x:e.clientX,y:e.clientY,px:pan.x,py:pan.y};
 stage.classList.add('is-panning');bgpClearFocus();
});
document.addEventListener('pointermove',e=>{
 if(obs.sliderDrag){LiveObs.moveSliderDrag(e.clientX);return;}
 const loadSvg=e.target.closest?.('.load-svg');
 if(loadSvg){handleLoadHover(loadSvg,e.clientX);return;}
 if(e.target.closest?.('#cmp-chart-svg')){LiveCompare.hover(e.clientX);return;}
 const monSvg=e.target.closest?.('#mon-chart-svg');
 if(monSvg){LiveObs.handleChartHover(monSvg,e.clientX,e.clientY);return;}
 const speedBar=e.target.closest?.('.spd-bar-box');
 document.querySelectorAll('.spd-tip.on').forEach(el=>{if(el.parentElement!==speedBar)el.classList.remove('on');});
 if(speedBar){LiveObs.handleSpeedBarHover(speedBar,e.clientX);return;}
 const pan=reportState.bgpPan, d=pan.drag;if(d?.id!==e.pointerId)return;
 pan.x=d.px+(e.clientX-d.x);
 pan.y=d.py+(e.clientY-d.y);
 bgpApplyTransform();
});
for(const ev of ['pointerup','pointercancel','lostpointercapture'])document.addEventListener(ev,e=>{
 obs.sliderDrag=null;
 if(reportState.bgpPan.drag?.id===e.pointerId){reportState.bgpPan.drag=null;live$('live-bgp-stage')?.classList.remove('is-panning');}
});
document.addEventListener('wheel',e=>{
 const monSvg=e.target.closest?.('#mon-chart-svg');
 if(monSvg){LiveObs.handleChartWheel(monSvg,e);return;}
 const stage=e.target.closest?.('#live-bgp-stage');if(!stage||!reportState.bgpGraph)return;
 e.preventDefault();
 const r=stage.getBoundingClientRect();
 bgpZoomAt(e.deltaY<0?1.14:1/1.14,e.clientX-r.left,e.clientY-r.top);
},{passive:false});
window.addEventListener('resize',()=>{clampOpenPopups();if(live$('live-bgp-stage')&&reportState.bgpGraph)bgpFitView();});

/* ---------- Clicks ---------- */
function chooseProvince(prov){setHomeTempProvince(prov);LiveObs.syncFromSite();}
function chooseSetting(key,value){state[key]=value;saveLivePrefs();LiveObs.syncFromSite();}
/* Change tab on the machine page that is open; the address follows. */
function showTab(tab){
 state.tab=tab;
 const r=routeFromHash();
 if(r.view==='node')try{history.replaceState(null,'',nodeHashForTab(r.id,tab));}catch{}
 render();
}
/* Open a machine at one of its tabs, from wherever the visitor is. */
let pendingHashTab='';
function openNodeTab(id,tab,settle=()=>window.scrollTo(0,0)){
 state.tab=tab;
 const hash=nodeHashForTab(id,tab);
 if(location.hash===hash){render();settle();return;}
 pendingHashTab=tab;
 location.hash=hash;
}
/* Rounds are counted back from the newest one; the pane caps the offset at the oldest. */
function stepRound(key,step){obs[key]=step==='latest'?0:Math.max(0,obs[key]+(step==='prev'?1:-1));}
const toggleIn=(set,value)=>set.has(value)?set.delete(value):set.add(value);
/* Change one route chain. With `undo`, offer the chains back as they were. */
function editChain(id,change,undo=''){
 const chain=obs.chains.find(c=>c.id===Number(id));if(!chain)return;
 const before=JSON.stringify(obs.chains), {activeChain}=obs;
 change(chain);
 obs.netMenu='';
 LiveObs.saveChains();render();
 if(undo&&JSON.stringify(obs.chains)!==before)liveUndo(undo,()=>{Object.assign(obs,{chains:JSON.parse(before),activeChain});LiveObs.saveChains();render();});
}
const pickInChain=apply=>v=>{const [id,value]=v.split(':');editChain(id,c=>{apply(c,value);obs.activeChain=c.id;});};
const editHop=(apply,undo)=>v=>{const [id,hop]=v.split(':').map(Number);editChain(id,c=>apply(c,hop),undo);};
const otherFamily=family=>family==='ipv6'?'ipv4':'ipv6';

/* What a control does, by its data attribute (data-obs-lat-range is obsLatRange). These repaint the
   open pane of the machine page afterwards, unless they return false. */
const paneClicks={
 obsRetry(){fillObsPane(true);return false;},
 obsChartOpts(){obs.chartOptsOpen=!obs.chartOptsOpen;},
 obsLatSource(v){obs.latSource=v;LiveObs.resetZoom();},
 obsLatRange(v){obs.latRange=v;LiveObs.resetZoom();},
 obsLatFamily(v){obs.latFamily=v;LiveObs.resetZoom();},
 obsSelectProv(v){LiveObs.setTempLatencyProv(v);LiveObs.resetZoom();},
 obsPickProv(v,el){if(!el.classList.contains('has-data'))return false;LiveObs.setTempLatencyProv(v);},
 obsCnToggle(v){toggleIn(obs.cnHidden,v);},
 obsCustomToggle(v){toggleIn(obs.customHidden,Number(v));},
 obsCustomToggleAll(v){LiveObs.setCustomAllVisible(routeFromHash().id,v==='show');},
 obsToggleCarrier(v){if(obs.latCarriers.size+obs.pinned.length>1||!obs.latCarriers.has(v))toggleIn(obs.latCarriers,v);},
 obsPinCell(v){LiveObs.togglePin(...v.split('|'));},
 obsPinAddAll(v){LiveObs.addPinAll(v);},
 obsPinRemove(v){obs.pinned.splice(Number(v),1);},
 obsYmodeSet(v){obs.yMode=v;},
 obsLatMetric(v){obs.latMetric=v;},
 obsToggleOpt(v){obs[v]=!obs[v];},
 obsMapCarrier(v){obs.mapCarrier=v;},
 obsMapWindow(v){obs.mapWindow=v;},
 obsSpeedDir(v){obs.speedDir=v;},
 obsSpeedRegion(v){obs.speedRegion=v;obs.menu='';},
 obsSpeedCarrier(v){obs.speedCarrier=v;},
 obsSpeedRound(v){stepRound('speedRoundOffset',v);},
 obsIntlFamily(v){obs.intlFamily=v;obs.intlRoundOffset=0;},
 obsIntlGroup(v){obs.intlGroup=v;obs.intlRoundOffset=0;},
 obsIntlRound(v){stepRound('intlRoundOffset',v);},
 obsRouteDir(v){Object.assign(obs,{routeDir:v,routeProto:'tcp',routeFamily:'ipv4',menu:''});},
 obsRouteMode(v){obs.routeMode=v;},
 obsRouteCombo(v){[obs.routeProto,obs.routeFamily]=v.split(':');obs.menu='';},
 obsRouteProv(v){Object.assign(obs,{routeRegion:v,routeCarrier:'',menu:''});},
 obsRouteCarrier(v){obs.routeCarrier=v;},
 obsRcToggle(){obs.routeChangesExpanded=!obs.routeChangesExpanded;},
};
/* These redraw the whole page afterwards. */
const pageClicks={
 ...window.LiveMonitor?.clicks,
 setting(v,el){chooseSetting(v,el.dataset.value);},
 switchGlobalV4(){chooseSetting('family','IPv4');},
 ovPickProv(v){obs.tempOvProv=v;obs.menu='';},
 ovLatMode(v){const [id,mode]=v.split(':');LiveObs.setOverviewMode(Number(id),mode);},
 ovPickCustom(v){const [id,target]=v.split(':');LiveObs.pickOverviewCustom(Number(id),target);},
 netMenuToggle(v){obs.netMenu=obs.netMenu===v?'':v;obs.activeChain=Number(v.split(':')[1]);LiveObs.saveChains();},
};
/* These redraw what they touch themselves. */
const otherClicks={
 kmdHref(v){location.hash=v;},
 obsMenu(v){obs.menu=obs.menu===v?'':v;if(v.startsWith('ov'))render();else fillObsPane();},
 obsZoomReset(){LiveObs.resetZoom();LiveObs.redrawZoomedChart();},
 detailTab(v){if(v==='延迟')LiveObs.syncFromSite();showTab(v);},
 ovJumpDetail(v){
  if(v==='custom')LiveObs.openCustomLatency();
  else{obs.latSource='cn';LiveObs.setTempLatencyProv(obs.tempOvProv);LiveObs.syncFromSite();}
  showTab('延迟');
 },
 jumpRoute(v){const [id,region,carrier,family]=v.split('|');LiveObs.openRouteFor(region,carrier,family);openNodeTab(id,'路由');},
 jumpCustom(v){LiveObs.openCustomLatency();openNodeTab(v,'延迟');},
 jumpBlock(v){openNodeTab(v,'IP 质量',()=>live$('live-block-card')?.scrollIntoView({behavior:'smooth',block:'start'}));},
 historyRangeSelect(v){currentRange=v;render();},
 retryReports(){live$('public-reports').innerHTML='<p>正在读取报告…</p>';fillReports();},
 retryBench(v){benchState.error=false;paintBenchBox();fillBenchmarks(Number(v));},
 reportFamily(v){reportState.family=v;paintReportsBox();},
 ipqView(v){reportState.ipqView=v;paintReportsBox();},
 benchTab(v){benchState.tab=v;paintBenchBox();},
 benchBlock(v){benchState.diskBlock=v;paintBenchBox();},
 benchDmode(v){benchState.diskMode=v;paintBenchBox();},
 bgpCtl(v){
  if(v==='full'){live$('live-bgp-stage').classList.toggle('is-full');requestAnimationFrame(bgpFitView);}
  else if(v==='reset')bgpFitView();
  else bgpZoomAt(v==='in'?1.2:1/1.2);
 },
 netPickOrigin:pickInChain((c,v)=>{
  c.origin=v;
  const carriers=state.cnDisplayPairs.filter(p=>p.region===v).map(p=>p.carrier);
  if(v&&c.carrier&&!carriers.includes(c.carrier))c.carrier=carriers[0];
 }),
 netPickCarrier:pickInChain((c,v)=>{c.carrier=v;}),
 netPickDest:pickInChain((c,v)=>{c.dest=v;c.destFamily='ipv4';c.hops=c.hops.filter(id=>id!==Number(v));}),
 clearChain(v){editChain(v,c=>Object.assign(c,{origin:'',carrier:'',hops:[],dest:'',destFamily:'ipv4',hopFamily:{}}),'已清空这条线路');},
 removeChain(v){
  editChain(v,c=>{
   obs.chains=obs.chains.filter(x=>x!==c);
   if(obs.activeChain===c.id)obs.activeChain=obs.chains[0].id;
  },'已移除这条线路');
 },
 chainFam:editHop((c,hop)=>{c.hopFamily[hop]=otherFamily(c.hopFamily[hop]);}),
 chainDestFam(v){editChain(v,c=>{c.destFamily=otherFamily(c.destFamily);});},
 chainClearDest(v){editChain(v,c=>{c.dest='';},'已移除终点');},
 chainDel:editHop((c,hop)=>{c.hops=c.hops.filter(id=>id!==hop);},'已移除中转机器'),
 chainUp:editHop((c,hop)=>{const i=c.hops.indexOf(hop);if(i>0)c.hops.splice(i-1,2,hop,c.hops[i-1]);}),
 selectChain(v){if(obs.activeChain!==Number(v))editChain(v,c=>{obs.activeChain=c.id;});},
 reprobeChain(v){LiveObs.syncPeerProbes(Number(v));},
 netMap(v){
  if(v==='full'){live$('net-map-stage').classList.toggle('is-full');return;}
  obs.mapOverview=!obs.mapOverview;LiveObs.saveChains();render();
 },
 chainPick(v){
  obs.pickerChain=obs.activeChain=Number(v);
  draft=[...obs.chains.find(c=>c.id===obs.pickerChain).hops];
  live$('relay-search').value='';renderRelayPicker();
  live$('relay-dialog').showModal();live$('relay-search').focus();
 },
 detailSwToggle(){
  setDetailPicker(!state.detailPickerOpen);render();
  if(state.detailPickerOpen)requestAnimationFrame(()=>document.querySelector('.detail-pop-item.on')?.scrollIntoView({block:'nearest'}));
 },
 detailPickNode(v){
  setDetailPicker(false);
  if(Number(v)===routeFromHash().id||!nodeById(v))render();
  else openNodeTab(v,state.tab);
 },
};
const buttonClicks={
 'live-conn-retry'(){refresh();},
 'live-history-refresh'(){requestHistory(routeFromHash().id,currentRange,true);render();},
 'net-add-chain'(){
  const from=obs.chains.find(c=>c.id===obs.activeChain)||obs.chains[0], id=obs.nextChainId++;
  obs.chains.push({...from,id,hops:[],hopFamily:{}});
  obs.activeChain=id;LiveObs.saveChains();render();
 },
 'relay-close'(){live$('relay-dialog').close();},
 'relay-apply'(){
  live$('relay-dialog').close();
  editChain(obs.pickerChain,c=>{c.hops=draft.filter(id=>id!==Number(c.dest)&&nodeById(id));});
 },
};
document.addEventListener('click',e=>{
 const outside=sel=>!e.target.closest(sel);
 if(obs.chartOptsOpen&&outside('.mon-opts-box')){obs.chartOptsOpen=false;fillObsPane();}
 if(LiveCompare.handleClick(e.target))return;
 const switching=e.target.closest('[data-detail-sw-toggle],[data-detail-pick-node]');
 if(state.detailPickerOpen&&!switching&&outside('.detail-sw-dd')){setDetailPicker(false);render();}
 if(obs.menu&&outside('.mon-dd-box')){
  const onOverview=obs.menu.startsWith('ov');
  obs.menu='';
  if(!onOverview)fillObsPane();
  else if(!switching)render();
 }
 if(obs.netMenu&&outside('.net-dd-box')){obs.netMenu='';render();}
 if(LiveMonitor.closeOutside(e.target))return;
 const t=e.target.closest('button,a,[data-obs-pick-prov],[data-select-chain],[data-kmd-href]');if(!t)return;
 if(Object.hasOwn(buttonClicks,t.id)){buttonClicks[t.id]();return;}
 for(const [name,value] of Object.entries(t.dataset)){
  if(Object.hasOwn(paneClicks,name)){if(paneClicks[name](value,t)!==false)fillObsPane();}
  else if(Object.hasOwn(pageClicks,name)){if(pageClicks[name](value,t)!==false)render();}
  else if(Object.hasOwn(otherClicks,name))otherClicks[name](value,t);
 }
});
document.addEventListener('input',e=>{
 if(e.target.id==='detail-node-search'){
  state.detailPickerQuery=e.target.value;
  live$('detail-node-pop-list').innerHTML=detailNodeOptions(nodeById(routeFromHash().id),state.nodes);
  return;
 }
 if(LiveCompare.handleInput(e.target)||LiveMonitor.handleInput(e.target))return;
 if(e.target.id==='relay-search')renderRelayPicker();
});
document.addEventListener('change',e=>{
 if(!e.target.hasAttribute('data-relay-id'))return;
 const id=Number(e.target.dataset.relayId);
 draft=draft.filter(x=>x!==id);
 if(e.target.checked)draft.push(id);
 live$('relay-count').textContent=`已选 ${draft.length} 台`;
});
document.addEventListener('keydown',e=>{
 if(e.key==='Escape'){
  if(e.isComposing)return;
  if(state.detailPickerOpen){
   e.preventDefault();
   setDetailPicker(false);render();
   document.querySelector('[data-detail-sw-toggle]')?.focus({preventScroll:true});
   return;
  }
  if(LiveCompare.escape()){e.preventDefault();return;}
  const onPage=LiveMonitor.closeMenus()||obs.netMenu||obs.menu.startsWith('ov'), inPane=obs.menu||obs.chartOptsOpen;
  Object.assign(obs,{menu:'',netMenu:'',chartOptsOpen:false});
  if(onPage)render();
  else if(inPane)fillObsPane();
 }
});
window.addEventListener('hashchange',()=>{
 setDetailPicker(false);
 LiveMonitor.closeMenus();
 const r=routeFromHash();
 if(r.view!=='compare')LiveCompare.leave();
 state.tab=pendingHashTab||r.tab||'概览';
 pendingHashTab='';
 render();window.scrollTo(0,0);
});
/* Keep the open tab's measurements current: every 5 s when the machine is probed more often than
   every 30 s, otherwise every 30 s. Never under an open menu or a chart being read. */
let lastObsPollAt=0;
function isFastObsScope(n,scope){
 const intervals=scope==='cn'?[n.cn_probe_interval]:scope==='custom'?nodeCustomList(n).map(c=>c.interval_sec):[];
 return intervals.some(sec=>Number(sec)>0&&Number(sec)<30);
}
function pollObservations(){
 const r=routeFromHash(), n=r.view==='node'&&nodeById(r.id);
 if(document.hidden||!n||!['概览','延迟','国际'].includes(state.tab))return;
 const scope=state.tab==='概览'?LiveObs.resolveOverviewView(n).mode:state.tab==='延迟'?LiveObs.resolveLatencyMode(n):'intl';
 if(Date.now()-lastObsPollAt<(isFastObsScope(n,scope)?4800:29000))return;
 lastObsPollAt=Date.now();
 if(state.tab==='概览'){if(!obs.menu)fillOverviewLatency(n.id,true);}
 else if(state.tab==='国际'||!(obs.menu||obs.sliderDrag||document.querySelector('#mon-chart-tip.on')))fillObsPane(true,false);
}
function boot(){
 LiveObs.syncFromSite();
 LiveCompare.init();
 const route=routeFromHash();
 if(route.view==='node'&&route.tab)state.tab=route.tab;
 const fromSnap=loadNodesSnap();
 render();refresh(fromSnap);startPublicStream();
 setInterval(refreshLive,5000);
 setInterval(()=>{if(!document.hidden&&!live$('relay-dialog')?.open)refresh(true);},30000);
 setInterval(()=>{if((currentRange==='1h'||currentRange==='live'&&!sseActive)&&!document.hidden&&!document.querySelector('.load-tip.on')){const r=routeFromHash();if(r.view==='node'&&state.tab==='性能')requestHistory(r.id,currentRange,false,true);}},5000);
 setInterval(pollObservations,5000);
}
if(window.LiveObs&&window.LiveMonitor&&window.LiveCompare)boot();
else live$('live-app').innerHTML=empty('页面没有加载完整','请刷新页面重试。');
