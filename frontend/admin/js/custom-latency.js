function renderTargets(){
  renderCnDisplayGrid();
  renderIntlLatencyPanel();
  renderCustomTasks();
  updateSidebarStats();
}
async function mutateTargetOptimistic(t, action, doneText){
  const idx=ui.targets.findIndex(x=>x.id===t.id);
  if(idx<0)return;
  const prev=ui.targets[idx];
  if(action==='delete')ui.targets.splice(idx,1);
  else ui.targets[idx]={...prev,enabled:!prev.enabled};
  renderTargets();
  writeAdminSnap('targets',ui.targets);
  tell(doneText);
  try{
    if(action==='delete')await api(`/api/admin/targets/${t.id}/delete`,{body:{}});
    else await api(`/api/admin/targets/${t.id}/edit`,{body:{enabled:!prev.enabled}});
    if(action==='delete'&&prev.category==='custom')loadNodes().catch(()=>{});
  }catch(err){
    if(err?.silent)return;
    const cur=ui.targets.findIndex(x=>x.id===t.id);
    if(action==='delete'){if(cur<0)ui.targets.splice(Math.min(idx,ui.targets.length),0,prev);}
    else if(cur>=0)ui.targets[cur]=prev;
    renderTargets();
    writeAdminSnap('targets',ui.targets);
    tell(`没有保存成功，已恢复原状：${err?.message||'网络异常'}`,true);
  }
}
function formatCustomTargetAddr(t){
  const host=text(t.host);
  if((t.protocol||'tcp')==='icmp')return host;
  const port=t.port||80;
  return host.includes(':')?`[${host}]:${port}`:`${host}:${port}`;
}
function isTaskPinnedOnNodeOverview(n,taskId,boundNodeIds=null){
  const ov=n?.overview_latency;
  if(!ov||ov.mode!=='custom')return false;
  if(boundNodeIds&&!boundNodeIds.includes(n.id))return false;
  return !Array.isArray(ov.target_ids)||!ov.target_ids.length||ov.target_ids.includes(taskId);
}
const customTaskV6Marker=/(?:^|[-_.\s\u4e00-\u9fff])(?:ipv6|v6)(?:$|[-_.\s])/i;
function inferCustomTaskFamily(t){
  if(t.family==='ipv4'||t.family==='ipv6')return t.family;
  const host=text(t.host);
  if(host.includes(':'))return 'ipv6';
  if(/^\d{1,3}(?:\.\d{1,3}){3}$/.test(host))return 'ipv4';
  const {v4,v6}=targetFamilyCounts(t);
  if((v4>0)!==(v6>0))return v6>0?'ipv6':'ipv4';
  return customTaskV6Marker.test(host+' '+text(t.name))?'ipv6':'ipv4';
}
function nodeLacksPublicIpv6(n){
  if(!n)return true;
  if(n.ipv6_egress===true||Boolean(n.public_ipv6)||n.management_probe?.ipv6?.status==='ok')return false;
  if(n.ipv6_egress===false||n.ipv6_configured===false)return true;
  if(n.management_probe?.ipv6?.status==='failed')return true;
  const ep=Array.isArray(ui.nodeEndpoints)?ui.nodeEndpoints.find(x=>x.id===n.id):null;
  if(ep&&ep.ipv4&&!ep.ipv6)return true;
  return false;
}
function detectCustomTaskDialogFamily(){
  const raw=text($('ct-target')?.value);
  if(!raw)return 'ipv4';
  if(raw.startsWith('[')||(raw.match(/:/g)||[]).length>=2)return 'ipv6';
  const host=raw.replace(/:\d+$/,'');
  if(/^\d{1,3}(?:\.\d{1,3}){3}$/.test(host)||/(?:^|[-_.])(?:ipv4|v4)(?:$|[-_.])/i.test(host))return 'ipv4';
  if(customTaskV6Marker.test(host)||customTaskV6Marker.test(text($('ct-name')?.value)))return 'ipv6';
  if(ui.editingCustomTask){
    const orig=ui.targets.find(x=>x.id===ui.editingCustomTask);
    if(orig&&host.toLowerCase()===String(orig.host||'').toLowerCase()&&inferCustomTaskFamily(orig)==='ipv6')return 'ipv6';
  }
  return 'ipv4';
}
function eligibleCustomTaskNodes(fam=detectCustomTaskDialogFamily()){
  const all=[...ui.nodes];
  return fam==='ipv6'?all.filter(n=>!nodeLacksPublicIpv6(n)):all;
}
function customCarrierRank(name){
  const s=text(name);
  return s.includes('电信')?0:s.includes('联通')?1:s.includes('移动')?2:3;
}
function compareCustomTasks(a,b){
  return (a.sort_order||0)-(b.sort_order||0)
    ||Number(inferCustomTaskFamily(a)==='ipv6')-Number(inferCustomTaskFamily(b)==='ipv6')
    ||customCarrierRank(a.name)-customCarrierRank(b.name)||a.id-b.id;
}
function customTaskSortCell(t,idx,count){
  const cell=make('td',undefined,'cell-sort');
  const ctrl=make('div',undefined,'node-sort-ctrl');
  const grip=make('button','⠿','node-drag-grip');
  grip.type='button';
  grip.draggable=true;
  grip.dataset.ctDragId=String(t.id);
  grip.title='按住拖动调整顺序；聚焦后也可用 ↑↓ 键';
  grip.setAttribute('aria-label',`拖动排序 ${t.name}`);
  const moves=make('div',undefined,'node-move-btns');
  for(const [dir,arrow,label,disabled] of [['up','↑','上移',idx===0],['down','↓','下移',idx===count-1]]){
    const btn=make('button',arrow,'node-mv-btn');
    btn.type='button';
    btn.dataset.ctMove=dir;
    btn.dataset.ctId=String(t.id);
    btn.disabled=disabled;
    btn.title=label+'一位';
    btn.setAttribute('aria-label',label+' '+t.name);
    moves.append(btn);
  }
  ctrl.append(grip,moves);
  cell.append(ctrl);
  return cell;
}
function renderCustomTasks(){
  const tasks=ui.targets.filter(t=>t.category==='custom').sort(compareCustomTasks);
  const enabledCount=tasks.filter(t=>t.enabled).length;
  const countEl=$('custom-task-count');
  if(countEl){
    countEl.textContent=tasks.length
      ?`共 ${tasks.length} 项自定义任务（已启用 ${enabledCount}）· 按所选机器独立采集并绘制于公开页延迟图`
      :'添加自定义地区或机器的 TCP / ICMP 目标并勾选执行机器，实时曲线将绘制在对应机器的公开延迟图中。';
  }
  const byTaskWrap=$('custom-by-task-wrap'), byNodeWrap=$('custom-by-node-wrap');
  if(byTaskWrap)byTaskWrap.hidden=ui.customTaskView!=='by-task';
  if(byNodeWrap)byNodeWrap.hidden=ui.customTaskView!=='by-node';
  $('ct-auto-group-btn').hidden=ui.customTaskView!=='by-task'||tasks.length<2;
  for(const btn of document.querySelectorAll('[data-ct-view]')){
    const on=btn.dataset.ctView===ui.customTaskView;
    btn.classList.toggle('on',on);
    btn.setAttribute('aria-pressed',String(on));
  }
  const tbody=$('custom-task-rows');
  if(tbody){
    const focusedGrip=document.activeElement?.dataset?.ctDragId;
    if(ctDragRow)finishCustomDrag();
    tbody.replaceChildren();
    empty($('custom-task-empty'),tasks.length?'':!ui.targetsLoaded?'正在读取自定义延迟任务…':'尚未创建自定义延迟任务。点击右上角「＋ 新增任务」可添加任意地区或机器 IP，并勾选需要测量的机器。');
    const frag=document.createDocumentFragment();
    for(const [idx,t] of tasks.entries()){
      const row=make('tr');
      row.dataset.ctId=String(t.id);
      row.append(customTaskSortCell(t,idx,tasks.length));
      const proto=(t.protocol||'tcp').toLowerCase()==='icmp'?'icmp':'tcp';
      const ids=Array.isArray(t.node_ids)?t.node_ids:[];
      const names=ids.map(id=>nodeById(id)?.name||`#${id}`);
      const nameTd=make('td');
      nameTd.append(make('strong',t.name));
      if(!t.enabled)nameTd.append(make('span',' · 已停用','cell-sub'));
      else if(t.recent_samples>0)nameTd.append(make('span',`24h 样本 ${t.recent_samples} 条`,'cell-sub'));
      const protoTd=make('td',undefined,'ct-method');
      const v6=inferCustomTaskFamily(t)==='ipv6';
      protoTd.append(make('span',proto.toUpperCase(),'ct-proto-tag is-'+proto));
      protoTd.append(make('span',v6?'IPv6':'IPv4','proto-tag '+(v6?'v6-on':'v4-on')));
      const addrTd=make('td');
      addrTd.append(make('span',formatCustomTargetAddr(t),'ct-target-code'));
      const intTd=make('td');
      intTd.append(make('span',`${t.interval_sec||60} 秒`));
      const nodeTd=make('td');
      nodeTd.append(make('span',`${ids.length} 台`,'ct-node-count'));
      if(names.length)nodeTd.append(make('span',names.join('、'),'ct-node-preview'));
      else nodeTd.append(make('span','未分配机器','ct-node-preview'));
      const ovNodes=ui.nodes.filter(n=>isTaskPinnedOnNodeOverview(n,t.id,ids));
      if(ovNodes.length){
        const ovTag=make('span',`★ 概览展示 · ${ovNodes.length} 台`,'ct-ov-tag');
        ovTag.title='概览默认展示机器：'+ovNodes.map(n=>n.name).join('、');
        nodeTd.append(ovTag);
      }
      const actTd=make('td');
      const grp=make('div',undefined,'row-actions');
      const editBtn=make('button','编辑','btn small'); editBtn.type='button'; editBtn.addEventListener('click',()=>openCustomTaskDialog(t));
      const togBtn=make('button',t.enabled?'停用':'启用','btn small'); togBtn.type='button';
      togBtn.addEventListener('click',()=>mutateTargetOptimistic(t,'toggle',t.enabled?'任务已停用。':'任务已启用。'));
      const delKey=`ct-del-${t.id}`;
      const delBtn=make('button',isArmed(delKey)?'确认删除？历史数据会一起清除':'删除','btn small danger-link'+(isArmed(delKey)?' is-confirming':'')); delBtn.type='button';
      delBtn.addEventListener('click',()=>armOrRun(delKey,renderCustomTasks,()=>mutateTargetOptimistic(t,'delete','延迟任务已删除。')));
      grp.append(editBtn,togBtn,delBtn); actTd.append(grp);
      row.append(nameTd,protoTd,addrTd,intTd,nodeTd,actTd);
      frag.append(row);
    }
    tbody.append(frag);
    if(focusedGrip)tbody.querySelector(`[data-ct-drag-id="${focusedGrip}"]`)?.focus({preventScroll:true});
  }
  const nodeList=$('custom-node-list');
  if(nodeList){
    nodeList.replaceChildren();
    const allNodes=[...ui.nodes];
    const toolbar=$('ct-node-toolbar');
    if(toolbar)toolbar.hidden=!(allNodes.length&&tasks.length);
    empty($('custom-node-empty'),allNodes.length?(tasks.length?'':!ui.targetsLoaded?'正在读取自定义延迟任务…':'先点击右上角「＋ 新增任务」创建自定义延迟目标，即可在此按机器快速分配。'):'还没有机器，先在「机器」页点「新增机器」。');
    if(allNodes.length&&tasks.length){
      const boundOf=new Map(allNodes.map(n=>[n.id,new Set(tasks.filter(t=>Array.isArray(t.node_ids)&&t.node_ids.includes(n.id)).map(t=>t.id))]));
      const isOv=n=>n.overview_latency?.mode==='custom';
      const counts={all:allNodes.length,bound:0,unbound:0,ov:0};
      for(const n of allNodes){if(boundOf.get(n.id).size)counts.bound++;else counts.unbound++;if(isOv(n))counts.ov++;}
      for(const el of document.querySelectorAll('[data-ct-ncount]'))el.textContent=String(counts[el.dataset.ctNcount]??0);
      const flt=ui.ctNodeFilter||'all';
      for(const btn of document.querySelectorAll('[data-ct-nfilter]')){const on=btn.dataset.ctNfilter===flt;btn.classList.toggle('on',on);btn.setAttribute('aria-pressed',String(on));}
      const q=(ui.ctNodeQuery||'').trim().toLowerCase();
      const nodes=allNodes.filter(n=>{
        if(q&&!`${n.name||''} ${n.location||''} ${n.group_name||''} ${n.provider||''}`.toLowerCase().includes(q))return false;
        const size=boundOf.get(n.id).size;
        if(flt==='bound')return size>0;
        if(flt==='unbound')return size===0;
        if(flt==='ov')return isOv(n);
        return true;
      });
      const shown=$('ct-node-shown');
      if(shown)shown.textContent=`显示 ${nodes.length} / ${allNodes.length} 台`;
      const head=make('div',undefined,'ct-nrow-cols');
      head.setAttribute('aria-hidden','true');
      head.append(make('span','机器'),make('span','已绑定任务'),make('span','概览延迟卡默认'),make('span',''));
      nodeList.append(head);
      if(!nodes.length)nodeList.append(make('div','没有匹配的机器，换个关键词或筛选条件试试。','ct-node-none'));
      const frag=document.createDocumentFragment();
      for(const n of nodes){
        const boundIds=boundOf.get(n.id);
        const open=ui.ctNodeExpanded===n.id;
        const row=make('div',undefined,'ct-nrow'+(open?' is-open':''));
        row.dataset.ctNode=String(n.id);
        const bar=make('div',undefined,'ct-nrow-bar');
        const meta=make('div',undefined,'ct-nrow-meta');
        meta.append(buildFlagElement(n));
        const nm=make('strong',n.name,'ct-nrow-name');
        nm.title=n.name;
        meta.append(nm,make('i','', 'ct-nrow-dot is-'+(n.status||'pending')));
        meta.lastChild.title=statusNames.get(n.status)||n.status||'';
        const sum=make('div',undefined,'ct-nrow-tags');
        const boundTasks=tasks.filter(t=>boundIds.has(t.id));
        if(!boundTasks.length)sum.append(make('span','未绑定','ct-nrow-none'));
        else{
          for(const t of boundTasks.slice(0,3))sum.append(make('span',t.name,'ct-mini-tag'+(t.enabled?'':' is-dim')));
          if(boundTasks.length>3){const more=make('span',`+${boundTasks.length-3}`,'ct-mini-more');more.title=boundTasks.slice(3).map(t=>t.name).join('、');sum.append(more);}
          sum.title=boundTasks.map(t=>t.name).join('、');
        }
        const ovc=n.overview_latency||{mode:'cn',target_ids:[]};
        const ovCell=make('div',undefined,'ct-nrow-ov');
        if(ovc.mode==='custom'){
          const ids=(ovc.target_ids||[]).filter(id=>boundIds.has(id));
          const label=ids.length?boundTasks.filter(t=>ids.includes(t.id)).map(t=>t.name).join('、'):`全部自定义 (${boundTasks.length})`;
          const tag=make('span','★ '+label,'ct-ov-sum is-custom');tag.title=label;ovCell.append(tag);
        }else ovCell.append(make('span','国内三网','ct-ov-sum'));
        const tgl=make('button',open?'收起':'配置','btn small ct-nrow-btn');
        tgl.type='button';
        tgl.setAttribute('aria-expanded',String(open));
        tgl.append(make('i','', 'panel-chevron'));
        const toggle=()=>{ui.ctNodeExpanded=open?null:n.id;renderCustomTasks();};
        tgl.addEventListener('click',e=>{e.stopPropagation();toggle();});
        bar.addEventListener('click',toggle);
        bar.append(meta,sum,ovCell,tgl);
        row.append(bar);
        if(open){
          const rightCol=make('div',undefined,'ct-node-right');
          const bindSec=make('div',undefined,'ct-node-sec');
          bindSec.append(make('div','探测目标（点击启用 / 取消）','ct-node-sec-label'));
          const chips=make('div',undefined,'ct-node-tasks');
          const lacksV6=nodeLacksPublicIpv6(n);
          for(const t of tasks){
            const active=boundIds.has(t.id);
            if(lacksV6&&!active&&inferCustomTaskFamily(t)==='ipv6')continue;
            const chip=make('button',undefined,'ct-chip'+(active?' on':'')+(t.enabled?'':' is-dim'));
            chip.type='button';
            chip.setAttribute('aria-pressed',String(active));
            chip.append(make('span',t.name),make('small',` ${(t.protocol||'tcp').toUpperCase()}`));
            chip.addEventListener('click',()=>busy(chip,async()=>{
              const next=new Set(boundIds);
              if(next.has(t.id))next.delete(t.id); else next.add(t.id);
              await api(`/api/admin/nodes/${n.id}/custom-targets`,{body:{target_ids:[...next]}});
              await Promise.all([loadNodes(),loadLatencyTargets()]);
              tell(`已更新「${n.name}」的自定义延迟任务。`);
            }));
            chips.append(chip);
          }
          bindSec.append(chips);

          const ovSec=make('div',undefined,'ct-node-sec ct-node-ov');
          const ovLbl=make('div',undefined,'ct-node-sec-label');
          ovLbl.append('概览页延迟卡默认展示',make('small','（对公开前台所有访客生效，支持多选最多 6 项）'));
          ovSec.append(ovLbl);
          const ovChips=make('div',undefined,'ct-node-tasks');
          const ovCfg=n.overview_latency||{mode:'cn',target_ids:[]};
          const ovMode=ovCfg.mode==='custom'?'custom':'cn';
          const ovIds=Array.isArray(ovCfg.target_ids)?ovCfg.target_ids.filter(id=>boundIds.has(id)):[];
          const boundTasks=tasks.filter(t=>boundIds.has(t.id));
          const saveOv=async(btn,mode,tids,desc)=>{
            await busy(btn,async()=>{
              await api(`/api/admin/nodes/${n.id}/overview-latency`,{body:{mode,target_ids:tids}});
              await loadNodes();
              renderCustomTasks();
              tell(`已将「${n.name}」概览延迟卡默认展示设为：${desc}。`);
            });
          };
          const cnBtn=make('button','国内三网（默认）','ct-ov-chip'+(ovMode==='cn'?' on':''));
          cnBtn.type='button';
          cnBtn.dataset.ctOvCn=String(n.id);
          cnBtn.setAttribute('aria-pressed',String(ovMode==='cn'));
          cnBtn.addEventListener('click',()=>saveOv(cnBtn,'cn',[],'国内三网'));
          ovChips.append(cnBtn);

          if(boundTasks.length){
            const allCustomOn=ovMode==='custom'&&ovIds.length===0;
            const allBtn=make('button',`全部已绑自定义 (${boundTasks.length})`,'ct-ov-chip'+(allCustomOn?' on':''));
            allBtn.type='button';
            allBtn.dataset.ctOvAll=String(n.id);
            allBtn.setAttribute('aria-pressed',String(allCustomOn));
            allBtn.addEventListener('click',()=>saveOv(allBtn,'custom',[],'全部已绑自定义任务'));
            ovChips.append(allBtn);
            for(const t of boundTasks){
              const picked=ovMode==='custom'&&ovIds.includes(t.id);
              const tBtn=make('button',(picked?'★ ':'')+t.name,'ct-ov-chip'+(picked?' on':''));
              tBtn.type='button';
              tBtn.dataset.ctOvTarget=`${n.id}:${t.id}`;
              tBtn.setAttribute('aria-pressed',String(picked));
              tBtn.addEventListener('click',()=>{
                let nextIds;
                if(ovMode!=='custom'||ovIds.length===0){
                  nextIds=[t.id];
                }else if(picked){
                  nextIds=ovIds.filter(id=>id!==t.id);
                }else{
                  nextIds=[...ovIds,t.id].slice(0,6);
                }
                if(!nextIds.length){
                  return saveOv(tBtn,'cn',[],'国内三网');
                }
                const pickedNames=boundTasks.filter(x=>nextIds.includes(x.id)).map(x=>x.name).join('、');
                return saveOv(tBtn,'custom',nextIds,pickedNames);
              });
              ovChips.append(tBtn);
            }
          }else{
            ovChips.append(make('span','先在上方勾选自定义目标，即可设为概览默认展示','muted tiny'));
          }
          ovSec.append(ovChips);
          rightCol.append(bindSec,ovSec);
          rightCol.classList.add('ct-nrow-body');
          row.append(rightCol);
        }
        frag.append(row);
      }
      nodeList.append(frag);
    }
  }
}
function syncCustomTaskSelection(fam,nodes){
  if(fam==='ipv6'){
    const eligibleIds=new Set(nodes.map(n=>n.id));
    for(const id of ui.customTaskSelectedNodes){
      if(!eligibleIds.has(id))ui.customTaskSelectedNodes.delete(id);
    }
  }
}
function renderCustomTaskNodeChips(){
  const pool=$('ct-node-chips');
  if(!pool)return;
  const fam=detectCustomTaskDialogFamily();
  const nodes=eligibleCustomTaskNodes(fam);
  const hiddenCount=ui.nodes.length-nodes.length;
  syncCustomTaskSelection(fam,nodes);
  pool.replaceChildren();
  if(!nodes.length){
    pool.append(make('span',hiddenCount?'暂无具备公网 IPv6 出口的机器。':'还没有机器，先在「机器」页点「新增机器」。','muted tiny'));
  }else{
    for(const n of nodes){
      const on=ui.customTaskSelectedNodes.has(n.id);
      const btn=make('button',undefined,'ct-chip'+(on?' on':''));
      btn.type='button';
      btn.dataset.ctNodeId=String(n.id);
      btn.setAttribute('aria-pressed',String(on));
      const dot=make('i',undefined,'ct-dot'+(n.status==='online'?' is-online':''));
      dot.setAttribute('aria-hidden','true');
      btn.append(dot,make('span',n.name));
      btn.addEventListener('click',()=>{
        ui.ctNodesTouched=true;
        if(ui.customTaskSelectedNodes.has(n.id))ui.customTaskSelectedNodes.delete(n.id);
        else ui.customTaskSelectedNodes.add(n.id);
        renderCustomTaskNodeChips();
      });
      pool.append(btn);
    }
  }
  const cnt=$('ct-nodes-count');
  const hidden=hiddenCount>0?` · 已自动隐藏 ${hiddenCount} 台无 IPv6 机器`:'';
  if(cnt)cnt.textContent=`（已选 ${ui.customTaskSelectedNodes.size} / ${nodes.length}${hidden}）`;
}
function syncCustomTaskProtocolHint(){
  const proto=$('ct-protocol')?.value||'tcp';
  const hint=$('ct-target-hint'), inp=$('ct-target');
  if(proto==='icmp'){
    if(hint)hint.textContent='直接填写公网 IPv4、IPv6 或域名，无需填写端口（如 2404:3881:100:1::1 或 1.1.1.1），测机器间延迟推荐 ICMP。';
    if(inp)inp.placeholder='如 2404:3881:100:1::1 或 1.1.1.1';
  }else{
    if(hint)hint.textContent='请填目标实际开放的端口，如 192.0.2.1:22 或 [2404::1]:443（端口未开放会 100% 丢包；测机器间延迟建议改用 ICMP）。';
    if(inp)inp.placeholder='如 1.1.1.1:443 或 sc-chengdu-cm-v4.ip.zstaticcdn.com:443';
  }
}
function populateCustomQuickNodes(){
  const selV4=$('ct-node-quick-v4'), selV6=$('ct-node-quick-v6');
  if(!selV4||!selV6)return;
  const eps=ui.nodeEndpoints.length?[...ui.nodeEndpoints]:ui.nodes.map(n=>({
    id:n.id,name:n.name,ipv4:n.ipv4||n.public_ipv4,ipv6:n.ipv6||n.public_ipv6
  }));
  if(ui.nodes.length){
    const order=new Map(ui.nodes.map((n,i)=>[n.id,i]));
    eps.sort((a,b)=>(order.get(a.id)??order.size)-(order.get(b.id)??order.size));
  }
  for(const [sel,fam] of [[selV4,'v4'],[selV6,'v6']]){
    const opts=[];
    for(const ep of eps){
      const ip=ep['ip'+fam];
      if(ip)opts.push(option(`${fam}|${ep.name}|${ip}`,`${ep.name} (${ip})`));
    }
    const label=opts.length?`从已接入机器填入 IP${fam}（${opts.length} 台）…`:`暂无已上报 IP${fam} 的机器`;
    sel.replaceChildren(option('',label),...opts);
    sel.disabled=opts.length===0;
    sel.value='';
  }
}
function openCustomTaskDialog(t=null){
  ui.editingCustomTask=t?t.id:null;
  $('custom-task-dialog-title').textContent=t?`编辑延迟任务 · ${t.name}`:'新增延迟任务';
  const f=$('custom-task-form'); f.reset(); empty($('custom-task-error'),'');
  ui.ctNodesTouched=false;
  populateCustomQuickNodes();
  if(t){
    $('ct-name').value=text(t.name);
    $('ct-protocol').value=(t.protocol||'tcp').toLowerCase()==='icmp'?'icmp':'tcp';
    $('ct-target').value=formatCustomTargetAddr(t);
    $('ct-interval').value=String(t.interval_sec||60);
    $('ct-enabled').checked=t.enabled!==false;
    ui.customTaskSelectedNodes=new Set(Array.isArray(t.node_ids)?t.node_ids:[]);
  }else{
    $('ct-protocol').value='tcp';
    $('ct-interval').value='60';
    $('ct-enabled').checked=true;
    ui.customTaskSelectedNodes=new Set();
  }
  syncCustomTaskProtocolHint();
  renderCustomTaskNodeChips();
  const ids=[...ui.customTaskSelectedNodes];
  const ovCount=t?ui.nodes.filter(n=>isTaskPinnedOnNodeOverview(n,t.id,ids)).length:0;
  ui.ctOverviewInitial=ovCount===0?'none':ovCount===ids.length?'all':'partial';
  ui.ctOverviewTouched=false;
  const ovEl=$('ct-set-overview'), note=$('ct-set-overview-note');
  if(ovEl){
    ovEl.checked=ui.ctOverviewInitial==='all';
    ovEl.indeterminate=ui.ctOverviewInitial==='partial';
  }
  if(note){
    note.hidden=ui.ctOverviewInitial!=='partial';
    note.textContent=note.hidden?'':`（当前已在 ${ovCount} / ${ids.length} 台机器启用，不改动则保持原状）`;
  }
  open('custom-task-dialog');
}
async function loadLatencyTargets(){
  const run=++ui.targetRun;
  const [data,cnDisp,intlCfg]=await Promise.all([
    api('/api/admin/targets'),
    api('/api/admin/latency/cn-display').catch(()=>null),
    api('/api/admin/latency/intl-config').catch(()=>null),
  ]);
  if(run!==ui.targetRun)return;
  ui.targets=Array.isArray(data.targets)?data.targets:[];
  ui.nodeEndpoints=Array.isArray(data.node_endpoints)?data.node_endpoints:[];
  ui.targetsLoaded=true;
  if(cnDisp&&typeof cnDisp==='object'){
    if(Array.isArray(cnDisp.provinces)&&cnDisp.provinces.length)ui.cnDisplayProvinces=cnDisp.provinces;
    if(Array.isArray(cnDisp.carriers)&&cnDisp.carriers.length)ui.cnDisplayCarriers=cnDisp.carriers;
    if(Number(cnDisp.max_fast_provinces)>0)ui.cnDisplayMaxFastProvs=Number(cnDisp.max_fast_provinces);
    if(!ui.cnDisplaySaveTimer){
      const items=Array.isArray(cnDisp.items)?cnDisp.items:[];
      const nids=Array.isArray(cnDisp.node_ids)?cnDisp.node_ids:[];
      const iv=[5,10,15,30,60].includes(Number(cnDisp.interval_sec))?Number(cnDisp.interval_sec):60;
      ui.cnDisplaySelected=new Set(items);
      ui.cnDisplayNodes=new Set(nids);
      ui.cnDisplayInterval=iv;
      ui.cnDisplayPrev={items:[...items],node_ids:[...nids],interval_sec:iv};
    }
    ui.cnDisplayLoaded=true;
  }
  if(intlCfg&&typeof intlCfg==='object'){
    ui.intlNodes=new Set(Array.isArray(intlCfg.node_ids)?intlCfg.node_ids:[]);
    ui.intlNodesSaved=new Set(ui.intlNodes);
  }
  writeAdminSnap('targets',ui.targets);
  renderTargets();
  if(ui.loaded)renderNodes();
}
async function loadTargets(){
  // 各配置面板独立请求、各自渲染，互不等待
  const jobs=[
    api('/api/admin/speed/config').then(r=>{if(r&&r.config)applySpeedConfigData(r);}),
    api('/api/admin/ipquality/config').then(r=>{if(r&&r.config)applyIpqConfigData(r.config);}),
    api('/api/admin/route/config').then(r=>{if(r&&r.config)applyRouteConfigData(r);}),
    api('/api/admin/scheduled-tasks').then(r=>{if(r&&Array.isArray(r.tasks))applyScheduledTasksData(r);}),
  ];
  if(!ui.loaded)jobs.push(loadNodes());
  const results=await Promise.allSettled(jobs);
  const failed=results.find(r=>r.status==='rejected'&&!r.reason?.silent);
  if(failed)throw failed.reason;
}
function openTargetDialog(t=null){
  ui.editingTarget=t?t.id:null;
  $('target-dialog-title').textContent=t?`编辑测速点 · #${t.id}`:'新增测速点';
  const f=$('target-form'); f.reset(); empty($('target-form-error'),'');
  f.elements.namedItem('category').value=t?t.category:'cn';
  syncTargetFormFields();
  if(t){
    f.elements.namedItem('name').value=text(t.name);
    f.elements.namedItem('region').value=text(t.region);
    if(t.carrier)f.elements.namedItem('carrier').value=t.carrier;
    if(t.peer_node_id)f.elements.namedItem('peer_node_id').value=String(t.peer_node_id);
    f.elements.namedItem('host').value=text(t.host);
    f.elements.namedItem('port').value=String(t.port||443);
    f.elements.namedItem('trace_enabled').value=t.trace_enabled?'1':'0';
    f.elements.namedItem('enabled').value=t.enabled?'1':'0';
  }
  open('target-dialog');
}
$('target-category')?.addEventListener('change',syncTargetFormFields);
$('cn-display-interval')?.addEventListener('change',e=>{
  const nextIv=Number(e.target.value||60);
  const maxFast=ui.cnDisplayMaxFastProvs||8;
  const selProvCount=countSelectedCnProvinces();
  if(nextIv<60&&selProvCount>maxFast){
    e.target.value=String(ui.cnDisplayInterval||60);
    window.HopSelect?.refresh();
    tell(`秒级高频模式（5–30 秒）最多同时勾选 ${maxFast} 个重点省份（当前已勾选 ${selProvCount} 省）；请先精简至 ${maxFast} 个省以内再切换高频。`,true);
    return;
  }
  ui.cnDisplayInterval=[5,10,15,30,60].includes(nextIv)?nextIv:60;
  queueCnDisplaySave(`全国三网重点省份探测频率已设为每 ${ui.cnDisplayInterval} 秒。`,true);
});
for(const btn of document.querySelectorAll('[data-cn-node-pick]')){
  btn.addEventListener('click',()=>{
    const mode=btn.dataset.cnNodePick;
    const nodes=cnAvailableNodes();
    if(mode==='all'){
      ui.cnDisplayNodes=new Set(nodes.map(n=>n.id));
      queueCnDisplaySave(`已全选 ${ui.cnDisplayNodes.size} 台机器参与全国三网检测。`,true);
    }else if(mode==='online'){
      ui.cnDisplayNodes=new Set(nodes.filter(n=>n.status==='online').map(n=>n.id));
      queueCnDisplaySave(`已选择 ${ui.cnDisplayNodes.size} 台在线机器参与全国三网检测。`,true);
    }else{
      if(!ui.cnDisplayNodes.size)return;
      const before=new Set(ui.cnDisplayNodes);
      ui.cnDisplayNodes=new Set();
      queueCnDisplaySave('',true);
      tell('已清空检测机器，三网检测已停止',false,{label:'撤销',onClick:()=>{
        ui.cnDisplayNodes=before;
        queueCnDisplaySave(`已恢复 ${before.size} 台检测机器。`,true);
      }});
    }
  });
}
$('cn-display-all')?.addEventListener('click',()=>{
  const provs=ui.cnDisplayProvinces.length?ui.cnDisplayProvinces:TGT_CN_PROVINCES;
  const cars=ui.cnDisplayCarriers.length?ui.cnDisplayCarriers:TGT_CN_CARRIERS;
  ui.cnDisplaySelected=new Set(provs.flatMap(p=>cars.map(c=>p+c)));
  let downgraded=false;
  if(ui.cnDisplayInterval<60){
    ui.cnDisplayInterval=60;
    downgraded=true;
  }
  const latPanel=document.querySelector('[data-collapse-panel="cn_display"]');
  if(latPanel&&latPanel.classList.contains('is-collapsed')){
    document.querySelector('.panel-toggle-btn[data-panel-toggle="cn_display"]')?.click();
  }
  queueCnDisplaySave(
    downgraded
      ?`已全选全国 ${provs.length} 省共 ${ui.cnDisplaySelected.size} 项三网，频率已自动设为每 60 秒标准模式。`
      :`已全选全国 ${provs.length} 省共 ${ui.cnDisplaySelected.size} 项国内三网。`,
    true
  );
});
$('cn-display-clear')?.addEventListener('click',()=>{
  if(!ui.cnDisplaySelected.size)return;
  const before=new Set(ui.cnDisplaySelected);
  ui.cnDisplaySelected=new Set();
  queueCnDisplaySave('',true);
  tell('已清空省份，前台不再显示三网卡片',false,{label:'撤销',onClick:()=>{
    ui.cnDisplaySelected=before;
    queueCnDisplaySave(`已恢复 ${before.size} 项省份。`,true);
  }});
});
for(const btn of document.querySelectorAll('[data-intl-node-pick]')){
  btn.addEventListener('click',()=>{
    const mode=btn.dataset.intlNodePick;
    const nodes=cnAvailableNodes();
    if(mode==='all'){
      ui.intlNodes=new Set(nodes.map(n=>n.id));
      saveIntlNodes(`已全选 ${ui.intlNodes.size} 台机器参与国际节点检测。`);
    }else if(mode==='online'){
      ui.intlNodes=new Set(nodes.filter(n=>n.status==='online').map(n=>n.id));
      saveIntlNodes(`已选择 ${ui.intlNodes.size} 台在线机器参与国际节点检测。`);
    }else{
      if(!ui.intlNodes.size)return;
      const before=new Set(ui.intlNodes);
      ui.intlNodes=new Set();
      saveIntlNodes();
      tell('已清空检测机器，国际节点检测已停止',false,{label:'撤销',onClick:()=>{
        ui.intlNodes=before;
        saveIntlNodes(`已恢复 ${before.size} 台检测机器。`);
      }});
    }
  });
}
$('new-custom-task')?.addEventListener('click',()=>openCustomTaskDialog());
const ctRows=$('custom-task-rows');
const ctGroupBtn=$('ct-auto-group-btn');
function applyCustomTaskOrder(ranks){
  for(const t of ui.targets){
    if(t.category==='custom'&&ranks.has(t.id))t.sort_order=ranks.get(t.id);
  }
  renderCustomTasks();
}
async function persistCustomTaskOrder(ids){
  if(ui.ctSorting)return;
  ui.ctSorting=true;
  ctGroupBtn.disabled=true;
  const previous=new Map(ui.targets.filter(t=>t.category==='custom').map(t=>[t.id,t.sort_order]));
  try{
    if(ids){
      const run=++ui.targetRun; // Discard reads started before this optimistic update.
      applyCustomTaskOrder(new Map(ids.map((id,i)=>[id,i+1])));
      const result=await api('/api/admin/targets/reorder',{body:{target_ids:ids}});
      if(run!==ui.targetRun||result.order.length!==ids.length||result.order.some((id,i)=>id!==ids[i]))await loadLatencyTargets();
      else writeAdminSnap('targets',ui.targets);
      tell('延迟任务排序已保存并同步至前台。');
    }else{
      const before=ui.targets.filter(t=>t.category==='custom').sort(compareCustomTasks).map(t=>t.id);
      await api('/api/admin/targets/reorder',{body:{mode:'auto_group'}});
      await Promise.all([loadLatencyTargets(),loadNodes()]);
      renderCustomTasks();
      tell('已按 IPv4 → IPv6 自动归组',false,{label:'撤销',onClick:()=>{
        const live=new Set(ui.targets.filter(t=>t.category==='custom').map(t=>t.id));
        persistCustomTaskOrder(before.filter(id=>live.has(id)));
      }});
    }
  }catch(err){
    if(err?.silent)return;
    if(ids)applyCustomTaskOrder(previous);
    try{await loadLatencyTargets();}catch(refreshErr){report(refreshErr);}
    tell(err.message,true);
  }finally{
    ui.ctSorting=false;
    ctGroupBtn.disabled=false;
  }
}
function moveCustomTask(id,down,destination=null){
  if(ui.ctSorting)return;
  const ids=ui.targets.filter(t=>t.category==='custom').sort(compareCustomTasks).map(t=>t.id);
  const from=ids.indexOf(id);
  if(from<0||destination===id)return;
  ids.splice(from,1);
  let to=from+(down?1:-1);
  if(destination!==null){
    const idx=ids.indexOf(destination);
    if(idx<0)return;
    to=idx+(down?1:0);
  }
  if(to<0||to>ids.length||from===to)return;
  ids.splice(to,0,id);
  persistCustomTaskOrder(ids);
}
ctGroupBtn.addEventListener('click',()=>persistCustomTaskOrder(null));
ctRows.addEventListener('click',e=>{
  const btn=e.target.closest('[data-ct-move]');
  if(btn)moveCustomTask(Number(btn.dataset.ctId),btn.dataset.ctMove==='down');
});
ctRows.addEventListener('keydown',e=>{
  const grip=e.target.closest('[data-ct-drag-id]');
  if(!grip||!['ArrowUp','ArrowDown'].includes(e.key))return;
  e.preventDefault();
  moveCustomTask(Number(grip.dataset.ctDragId),e.key==='ArrowDown');
});
let ctDragRow=null;
function clearCustomDropMarks(){
  for(const row of ctRows.querySelectorAll('.is-drop-before,.is-drop-after')){
    row.classList.remove('is-drop-before','is-drop-after');
  }
}
function finishCustomDrag(){
  ctDragRow?.classList.remove('is-dragging');
  ctDragRow=null;
  clearCustomDropMarks();
}
function dropAfter(row,e){
  const box=row.getBoundingClientRect();
  return e.clientY>box.top+box.height/2;
}
ctRows.addEventListener('dragstart',e=>{
  const grip=e.target.closest('[data-ct-drag-id]');
  if(!grip)return;
  if(ui.ctSorting){e.preventDefault();return;}
  ctDragRow=grip.closest('tr');
  e.dataTransfer.setData('text/plain',grip.dataset.ctDragId);
  e.dataTransfer.effectAllowed='move';
  ctDragRow.classList.add('is-dragging');
});
ctRows.addEventListener('dragover',e=>{
  if(!ctDragRow)return;
  const row=e.target.closest('tr[data-ct-id]');
  clearCustomDropMarks();
  if(!row||row===ctDragRow)return;
  e.preventDefault();
  e.dataTransfer.dropEffect='move';
  row.classList.add(dropAfter(row,e)?'is-drop-after':'is-drop-before');
});
ctRows.addEventListener('dragleave',e=>{
  if(ctDragRow&&!ctRows.contains(e.relatedTarget))clearCustomDropMarks();
});
ctRows.addEventListener('drop',e=>{
  if(!ctDragRow)return;
  e.preventDefault();
  const id=Number(ctDragRow.dataset.ctId);
  const row=e.target.closest('tr[data-ct-id]');
  finishCustomDrag();
  if(row)moveCustomTask(id,dropAfter(row,e),Number(row.dataset.ctId));
});
ctRows.addEventListener('dragend',finishCustomDrag);
$('ct-node-search')?.addEventListener('input',e=>{ui.ctNodeQuery=e.target.value;renderCustomTasks();});
for(const btn of document.querySelectorAll('[data-ct-nfilter]'))btn.addEventListener('click',()=>{ui.ctNodeFilter=btn.dataset.ctNfilter;renderCustomTasks();});
for(const btn of document.querySelectorAll('[data-ct-view]')){
  btn.addEventListener('click',()=>{
    ui.customTaskView=btn.dataset.ctView;
    if(panelCollapseState.custom_latency){
      panelCollapseState.custom_latency=false;
      applyPanelCollapse('custom_latency');
      try{localStorage.setItem('hop.admin.collapsed',JSON.stringify(panelCollapseState));}catch{}
    }
    renderCustomTasks();
  });
}
$('ct-protocol')?.addEventListener('change',syncCustomTaskProtocolHint);
$('ct-set-overview')?.addEventListener('change',e=>{
  e.target.indeterminate=false;
  ui.ctOverviewTouched=true;
  const note=$('ct-set-overview-note');
  if(note)note.hidden=true;
});
function onCustomQuickNodeChange(e){
  const raw=e.target.value;
  if(!raw)return;
  const [fam,name,ip]=raw.split('|');
  const protoEl=$('ct-protocol');
  if(protoEl){
    protoEl.value='icmp';
    syncCustomTaskProtocolHint();
  }
  $('ct-target').value=ip;
  const hint=$('ct-target-hint');
  if(hint)hint.textContent=fam==='v6'
    ?`已自动选用 ICMP（Ping）测机器间 IPv6 延迟（免配端口）；如需测指定业务端口，可切换为 TCP 并填 [${ip}]:端口。`
    :'已自动选用 ICMP（Ping）测机器间延迟（免配端口）；如需测指定业务端口，可切换为 TCP 并补充 :端口。';
  if(!$('ct-name').value.trim()&&name)$('ct-name').value=fam==='v6'?`${name}-v6`:name;
  e.target.value='';
  renderCustomTaskNodeChips();
  $('ct-target').focus();
}
$('ct-target')?.addEventListener('input',renderCustomTaskNodeChips);
$('ct-name')?.addEventListener('input',renderCustomTaskNodeChips);
$('ct-node-quick-v4')?.addEventListener('change',onCustomQuickNodeChange);
$('ct-node-quick-v6')?.addEventListener('change',onCustomQuickNodeChange);
for(const btn of document.querySelectorAll('[data-ct-pick]')){
  btn.addEventListener('click',()=>{
    const mode=btn.dataset.ctPick;
    const poolNodes=eligibleCustomTaskNodes();
    ui.ctNodesTouched=true;
    if(mode==='all')ui.customTaskSelectedNodes=new Set(poolNodes.map(n=>n.id));
    else if(mode==='online')ui.customTaskSelectedNodes=new Set(poolNodes.filter(n=>n.status==='online').map(n=>n.id));
    else ui.customTaskSelectedNodes=new Set();
    renderCustomTaskNodeChips();
  });
}
$('custom-task-form')?.addEventListener('submit',e=>{
  e.preventDefault();
  const btn=$('save-custom-task'); if(btn.disabled)return;
  btn.disabled=true; empty($('custom-task-error'),'');
  (async()=>{
    const proto=$('ct-protocol').value||'tcp';
    const fam=detectCustomTaskDialogFamily();
    syncCustomTaskSelection(fam,eligibleCustomTaskNodes(fam));
    const body={
      name:text($('ct-name').value),
      category:'custom',
      protocol:proto,
      target:text($('ct-target').value),
      interval_sec:Number($('ct-interval').value)||60,
      node_ids:[...ui.customTaskSelectedNodes],
      enabled:!!$('ct-enabled').checked,
    };
    const {editingCustomTask,ctOverviewInitial,ctOverviewTouched}=ui;
    const ovEl=$('ct-set-overview');
    if(!editingCustomTask||!ovEl?.indeterminate)body.set_as_overview=!!ovEl?.checked;
    const path=editingCustomTask?`/api/admin/targets/${editingCustomTask}/edit`:'/api/admin/targets';
    await api(path,{body});
    close('custom-task-dialog');
    await Promise.all([loadNodes(),loadLatencyTargets()]);
    renderCustomTasks();
    let ovNote='';
    if(body.set_as_overview===true&&(!editingCustomTask||ctOverviewTouched||ctOverviewInitial!=='all')){
      ovNote='，并已设为所选机器概览页默认展示';
    }else if(editingCustomTask&&body.set_as_overview===false&&ctOverviewInitial!=='none'){
      ovNote='，并已取消所选机器概览页默认展示';
    }
    tell(editingCustomTask?`自定义延迟任务已更新${ovNote}。`:`自定义延迟任务已新增${ovNote}，选中机器将在 5 秒内开始探测。`);
  })().catch(err=>{if(!err.silent)empty($('custom-task-error'),err.message);}).finally(()=>{btn.disabled=false;});
});
$('target-form').addEventListener('submit',e=>{
  e.preventDefault();
  const btn=$('save-target'); if(btn.disabled)return;
  btn.disabled=true; empty($('target-form-error'),'');
  (async()=>{
    const fd=new FormData(e.target), cat=fd.get('category');
    const body={
      name:text(fd.get('name')), category:cat,
      region:cat==='mesh'?'':text(fd.get('region')),
      carrier:cat==='mesh'?'':text(fd.get('carrier')),
      peer_node_id:cat==='mesh'?Number(fd.get('peer_node_id'))||null:null,
      host:text(fd.get('host')), port:Number(fd.get('port')),
      trace_enabled:cat==='cn'&&fd.get('trace_enabled')==='1',
      enabled:fd.get('enabled')==='1'
    };
    const path=ui.editingTarget?`/api/admin/targets/${ui.editingTarget}/edit`:'/api/admin/targets';
    await api(path,{body});
    close('target-dialog'); await loadLatencyTargets(); tell(ui.editingTarget?'观测端点已更新。':'观测端点已新增。');
  })().catch(err=>{if(!err.silent)empty($('target-form-error'),err.message);}).finally(()=>{btn.disabled=false;});
});
