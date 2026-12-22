'use strict';
const el=id=>document.getElementById(id);
const message=(text,bad=false)=>{el('message').textContent=text;el('message').classList.toggle('error',bad)};
function make(tag,text,klass){const e=document.createElement(tag);if(text!==undefined)e.textContent=text;if(klass)e.className=klass;return e;}
const seen=n=>n.last_seen?new Date(n.last_seen*1000).toLocaleString():'—';
const status={pending:'等待心跳',online:'在线',offline:'离线'};
function render(rows){
 const root=el('nodes');root.replaceChildren();if(!rows.length){root.append(make('p','还没有已发布的机器。','muted'));return;}
 for(const n of rows){
  const c=make('article',undefined,'node'), title=make('div',undefined,'between');
  title.append(make('h3',n.name),make('span',status[n.status]||'未知','badge '+n.status));
  c.append(title,make('p',[n.location,n.provider,n.specs,n.price].filter(Boolean).join(' · ')),make('p',`最近心跳：${seen(n)} · IPv6：${n.ipv6_configured===null?'未采集':n.ipv6_configured?'系统已配置':'未检测到配置'}`,'muted'),make('p','延迟 / 回程 / BGP：未采集','muted'));
  root.append(c);
 }
}
async function load(){
 const r=await fetch('/api/nodes',{cache:'no-store',redirect:'error'});
 const data=await r.json();if(!r.ok)throw new Error(data.error||'请求失败');
 render(data.nodes);
}
el('refresh').addEventListener('click',async()=>{
 el('refresh').disabled=true;
 try{await load();message('已刷新')}catch(e){message(e.message,true)}finally{el('refresh').disabled=false}
});
load().catch(e=>message(e.message,true));
setInterval(()=>load().catch(e=>message(e.message,true)),15000);
