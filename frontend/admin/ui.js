'use strict';
const el=id=>document.getElementById(id), isAdmin=location.pathname==='/admin';
let adminKey='', editing=null, rows=[];
const form=el('machine'), fieldNames=['name','location','provider','specs','price'];
const message=(text,bad=false)=>{el('message').textContent=text;el('message').classList.toggle('error',bad)};
async function api(path,body){
 const headers={};if(path.startsWith('/api/admin/'))headers.Authorization='Bearer '+adminKey;
 if(body!==undefined)headers['Content-Type']='application/json';
 const r=await fetch(path,{method:body===undefined?'GET':'POST',headers,body:body===undefined?undefined:JSON.stringify(body),cache:'no-store',redirect:'error'});
 const data=await r.json();if(!r.ok)throw new Error(data.error||'请求失败');return data;
}
const action=(button,fn)=>{button.addEventListener('click',async()=>{if(button.disabled)return;button.disabled=true;try{await fn()}catch(e){message(e.message,true)}finally{button.disabled=false}})};
function make(tag,text,klass){const e=document.createElement(tag);if(text!==undefined)e.textContent=text;if(klass)e.className=klass;return e;}
const seen=n=>n.last_seen?new Date(n.last_seen*1000).toLocaleString():'—';
const status={pending:'等待心跳',online:'在线',offline:'离线'};
function clearRegistration(){el('registration').hidden=true;el('enroll-token').value='';el('install').textContent='';el('token-info').textContent='';}
function showRegistration(n,r){
 el('token-info').textContent=`${n.name} · 令牌到期：${new Date(r.expires_at*1000).toLocaleString()}`;
 const quote=s=>"'"+s.replaceAll("'","'\"'\"'")+"'";
 el('install').textContent=['umask 077','mkdir -p "$HOME/.pulse"',`(cd "$HOME/.pulse" && curl -fS ${quote(r.public_url+'/agent.py')} -o agent.py && python3 agent.py enroll --url ${quote(r.public_url)} --state agent.json && python3 agent.py run --state agent.json --once)`].join('\n');
 el('enroll-token').value=r.token;el('registration').hidden=false;el('registration').scrollIntoView({block:'nearest'});
}
function showEdit(n){editing=n.id;for(const k of fieldNames)form.elements.namedItem(k).value=n[k];el('form-title').textContent='编辑机器 #'+n.id;el('cancel-edit').hidden=false;form.scrollIntoView({block:'nearest'});form.elements.namedItem('name').focus({preventScroll:true});}
function resetEdit(){editing=null;form.reset();el('form-title').textContent='新增机器';el('cancel-edit').hidden=true;}
function render(){
 const root=el('nodes');root.replaceChildren();if(!rows.length){root.append(make('p',isAdmin?'暂无机器。先新增一台，再生成注册令牌。':'还没有已发布的机器。','muted'));return;}
 for(const n of rows){
  const c=make('article',undefined,'node'), title=make('div',undefined,'between'), h=make('h3',n.name), badge=make('span',status[n.status]||'未知','badge '+n.status);
  title.append(h,badge);c.append(title,make('p',[n.location,n.provider,n.specs,n.price].filter(Boolean).join(' · ')),make('p',`最近心跳：${seen(n)} · IPv6：${n.ipv6_configured===null?'未采集':n.ipv6_configured?'系统已配置':'未检测到配置'}`,'muted'));
  if(isAdmin){
   c.append(make('p',[n.published?'已发布':'未发布',n.connected?'Agent 已注册':'Agent 未注册',n.hostname,n.os,n.agent_version,n.uptime_seconds===null?'':`运行 ${n.uptime_seconds} 秒`].filter(Boolean).join(' · '),'muted'));
   const controls=make('div',undefined,'actions');
   const add=(label,fn,disabled=false)=>{const b=make('button',label,'secondary');b.type='button';b.disabled=disabled;action(b,fn);controls.append(b);};
   const run=(which,data)=>api(`/api/admin/nodes/${n.id}/${which}`,data);
   add('编辑',async()=>showEdit(n));
   add('生成注册命令',async()=>{clearRegistration();showRegistration(n,await run('enrollment',{}));message('令牌已生成，仅显示这一次。');});
   add(n.published?'下架':'发布',async()=>{await run('publish',{published:!n.published});await load();message(n.published?'已下架':'已发布');},!n.published&&(!n.connected||!n.last_seen));
   add('撤销凭据',async()=>{if(!confirm('撤销这台机器的 Agent 凭据和待用注册令牌？'))return;await run('revoke',{});clearRegistration();await load();message('已撤销。已发布节点会保留在前台，状态变为离线。');});
   c.append(controls);
  }else c.append(make('p','延迟 / 回程 / BGP：未采集','muted'));
  root.append(c);
 }
}
async function load(){if(isAdmin&&!adminKey)return;const r=await api(isAdmin?'/api/admin/nodes':'/api/nodes');rows=r.nodes;render();}
function logout(){adminKey='';rows=[];resetEdit();clearRegistration();el('key').value='';el('admin').hidden=true;el('auth').hidden=false;el('nodes').replaceChildren();}
if(isAdmin){
 el('title').textContent='机器管理';el('intro').textContent='录入机器，注册采集 Agent，收到心跳后发布。';el('table-title').textContent='机器清单';el('auth').hidden=false;
 el('login').addEventListener('submit',async e=>{e.preventDefault();const b=e.submitter;if(b)b.disabled=true;adminKey=el('key').value.trim();try{await load();el('key').value='';el('auth').hidden=true;el('admin').hidden=false;message('已登录');}catch(e){logout();message(e.message,true)}finally{if(b)b.disabled=false;}});
 form.addEventListener('submit',async e=>{e.preventDefault();el('save').disabled=true;try{const id=editing;await api(id?`/api/admin/nodes/${id}/edit`:'/api/admin/nodes',Object.fromEntries(new FormData(form)));resetEdit();await load();message(id?'已保存':'已新增。请在清单中生成注册命令。');}catch(e){message(e.message,true)}finally{el('save').disabled=false;}});
 el('logout').addEventListener('click',()=>{logout();message('已退出');});el('cancel-edit').addEventListener('click',resetEdit);el('hide-registration').addEventListener('click',clearRegistration);
 for(const [id,read] of [['copy-token',()=>el('enroll-token').value],['copy-install',()=>el('install').textContent]])action(el(id),async()=>{await navigator.clipboard.writeText(read());message('已复制');});
}else load().catch(e=>message(e.message,true));
action(el('refresh'),async()=>{await load();message('已刷新');});
setInterval(()=>load().catch(e=>message(e.message,true)),15000);
