'use strict';
/* Helpers shared by the page scripts, which are all loaded after this one. */
const live$=id=>document.getElementById(id);
// A static keyframe effect keeps measured geometry off inline style attributes.
const liveGeometry=new WeakMap();
function positionLiveElement(el,geometry){
 const effect=liveGeometry.get(el);
 if(effect)effect.setKeyframes([geometry,geometry]);
 else liveGeometry.set(el,el.animate([geometry,geometry],{duration:0,fill:'both'}).effect);
}
const liveEsc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const isNum=v=>typeof v==='number'&&Number.isFinite(v);

// Times come from the server as epoch seconds and are shown on the visitor's clock.
const pad2=n=>String(n).padStart(2,'0');
const dayText=sec=>{const d=new Date(sec*1000);return `${pad2(d.getMonth()+1)}/${pad2(d.getDate())}`;};
const clockText=sec=>{const d=new Date(sec*1000);return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;};
const secondsText=sec=>`${clockText(sec)}:${pad2(new Date(sec*1000).getSeconds())}`;
const dayClockText=sec=>isNum(sec)&&sec>0?`${dayText(sec)} ${clockText(sec)}`:'—';

const CARRIERS=['电信','联通','移动'];
const PROVINCE_GROUPS=[
 ['华北',['北京','天津','河北','山西','内蒙古']],
 ['东北',['辽宁','吉林','黑龙江']],
 ['华东',['上海','江苏','浙江','安徽','福建','江西','山东']],
 ['华中',['河南','湖北','湖南']],
 ['华南',['广东','广西','海南']],
 ['西南',['重庆','四川','贵州','云南','西藏']],
 ['西北',['陕西','甘肃','青海','宁夏','新疆']],
];
const PROVINCES=PROVINCE_GROUPS.flatMap(([,list])=>list);
/* Province picker, region by region; the click handler reads the name from `attr`. Provinces
   outside `available` are shown but cannot be picked. */
function provinceButtons(attr,current,{groups=PROVINCE_GROUPS,available=null,prefix=''}={}){
 const button=p=>`<button type="button" class="ov-pg-btn${p===current?' on':''}${available&&!available.has(p)?' is-dim':''}" ${attr}="${prefix}${p}"${available&&!available.has(p)?' disabled':''}>${p}</button>`;
 return groups.map(([group,list])=>{
  const html=`<div class="ov-pg-title">${group}</div><div class="ov-pg-grid">${list.map(button).join('')}</div>`;
  return available?`<div class="ov-pg-sec">${html}</div>`:html;
 }).join('');
}
function provincePopover(cls,label,attr,current,{reset='',top='',...options}={}){
 if(reset)top=`<div class="spd-pop-top"><button type="button" class="ov-pg-btn spd-all-btn" ${attr}="">${reset}</button></div>`;
 return `<div class="ov-prov-pop ${cls}" role="dialog" aria-label="${label}">${top}${provinceButtons(attr,current,options)}</div>`;
}

/* One-of-many switches. `items` are [value,text]; the click handler reads the value from `attr`. */
function segment(attr,items,current,label=''){
 return `<div class="seg tight"${label?` role="group" aria-label="${label}"`:''}>${items.map(([value,text])=>`<button type="button" ${attr}="${value}" class="${value===current?'on':''}" aria-pressed="${value===current}">${text}</button>`).join('')}</div>`;
}
function tabList(attr,items,current,cls,label=''){
 return `<div class="${cls}" role="tablist"${label?` aria-label="${label}"`:''}>${items.map(([value,text])=>`<button type="button" role="tab" aria-selected="${value===current}" ${attr}="${liveEsc(value)}" class="${value===current?'on':''}">${liveEsc(text)}</button>`).join('')}</div>`;
}
const FAMILY_ITEMS=[['ipv4','IPV4'],['ipv6','IPV6']];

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
