/* 默认只展开自定义延迟任务、全国三网延迟与告警通知，其余面板按本机偏好恢复。 */
const panelCollapseDefaults = { custom_latency: false, cn_display: false, intl_targets: false, ipq: true, speed: true, route: true, sys_alert: false, forwarder_alert: true, forwarder_audit: true, sys_backup: true, sys_brand: true, acc_mcp: true };
let panelCollapseState = { ...panelCollapseDefaults };
try {
  const saved = JSON.parse(localStorage.getItem('hop.admin.collapsed') || 'null');
  if (saved && typeof saved === 'object') {
    for (const k of Object.keys(panelCollapseDefaults)) {
      if (typeof saved[k] === 'boolean') panelCollapseState[k] = saved[k];
    }
  }
} catch {}
function applyPanelCollapse(key) {
  const sec = document.querySelector(`[data-collapse-panel="${key}"]`);
  const body = $('panel-body-' + key);
  const btn = sec?.querySelector(`.panel-toggle-btn[data-panel-toggle="${key}"]`);
  if (!sec || !body) return;
  const collapsed = !!panelCollapseState[key];
  sec.classList.toggle('is-collapsed', collapsed);
  body.hidden = collapsed;
  if (btn) {
    btn.setAttribute('aria-expanded', String(!collapsed));
    const sp = btn.querySelector('span');
    if (sp) sp.textContent = collapsed ? '展开' : '收起';
  }
}
for (const k of Object.keys(panelCollapseDefaults)) applyPanelCollapse(k);
document.addEventListener('click', e => {
  const tog = e.target.closest('[data-panel-toggle]');
  if (!tog) return;
  const key = tog.dataset.panelToggle;
  if (!Object.prototype.hasOwnProperty.call(panelCollapseDefaults, key)) return;
  panelCollapseState[key] = !panelCollapseState[key];
  applyPanelCollapse(key);
  try { localStorage.setItem('hop.admin.collapsed', JSON.stringify(panelCollapseState)); } catch {}
});
$('node-search').addEventListener('input',renderNodes);
for (const id of ['group-filter','publication-filter']) $(id).addEventListener('change',renderNodes);
$('enroll-node-select').addEventListener('change', e => { $('generate-enrollment').disabled = !e.target.value; });
$('generate-enrollment').addEventListener('click', e => { const n = nodeById(Number($('enroll-node-select').value)); if (n) busy(e.currentTarget, () => enrollment(n)); });
function forwarderActionSummary(action, result) {
  if (action === 'forwarder-probe') {
    const { facts, udp } = result;
    const platform = [text(facts?.OSID), text(facts?.Arch)].filter(Boolean).join('/');
    const version = text(facts?.RealmVersion);
    const status = udp?.Supported === true ? 'UDP 通' : udp?.Supported === false ? 'UDP 不通' : 'UDP 未知/跳过';
    return [platform, version && 'Realm ' + version, status].filter(Boolean).join(' · ');
  }
  const version = text(result.realm?.realm_version);
  const connected = result.agent?.connected;
  const agent = connected === true ? '审计 Agent 已连接' : connected === false ? '审计 Agent 未连接' : '';
  return [version && 'Realm ' + version, agent].filter(Boolean).join(' · ') || text(result.message);
}
function runNodeAction(action, n, triggerBtn) {
  switch (action) {
    case 'forwarder-console': openForwarderConsole(n.forwarder?.forwarder_node_id); break;
    case 'forwarder-attach': openForwarderAttach(n); break;
    case 'forwarder-probe':
    case 'forwarder-repair':
      busy(triggerBtn, async () => {
        const label = action === 'forwarder-probe' ? '转发连通性探测' : '转发组件修复';
        tell(`「${n.name}」正在进行${label}…`);
        const result = await api(`/api/admin/nodes/${n.id}/${action}`, { body: {} });
        await loadNodes();
        const warning = result.forwarder_warning || result.warning || result.error || result.realm?.error || result.agent?.error
          || (result.ok === false ? text(result.message) || '请检查转发服务状态。' : '');
        tell(`「${n.name}」${label}${warning ? '未完成。' + warning : '完成。' + forwarderActionSummary(action, result)}`, !!warning);
      });
      break;
    case 'history': openHeartbeatHistory(n); break;
    case 'report': showReport(n); break;
    case 'speedtest': busy(triggerBtn, async () => { await api(`/api/admin/nodes/${n.id}/speedtest/trigger`,{body:{}}); tell('已下发单线程测速指令，Agent 将在 5 秒内按当前测速配置启动回程与去程测速。'); }); break;
    case 'ipquality': busy(triggerBtn, async () => { await api(`/api/admin/nodes/${n.id}/ipquality/trigger`,{body:{}}); tell('已下发 IP 质量检测指令，Agent 将在 5 秒内自动执行双栈检测并同步至前台。'); }); break;
    case 'benchmark': busy(triggerBtn, async () => { await api(`/api/admin/nodes/${n.id}/benchmark/trigger`,{body:{include_geekbench:true}}); tell('已下发硬件基准测试指令，Agent 将在 5 秒内执行 Sysbench / 内存 / 磁盘（及已安装的 Geekbench）并同步到性能页。'); }); break;
    case 'bgp': busy(triggerBtn, async () => { await api(`/api/admin/nodes/${n.id}/bgp/trigger`,{body:{}}); tell('已下发 BGP 自动刷新指令，Agent 将在 5 秒内自动检测本机双栈 BGP 路由拓扑与 RPKI 状态（不泄露主机 IP）。'); }); break;
    case 'block': busy(triggerBtn, () => triggerBlockNodes([n.id], triggerBtn, `「${n.name}」`)); break;
    case 'route': openTaskRunDialog('route', { preselectNodeId: n.id, mode: 'now' }); break;
    case 'schedule_task': openTaskRunDialog('speedtest', { preselectNodeId: n.id, mode: 'schedule' }); break;
    case 'edit': editNode(n); break;
    case 'upgrade': openUpgradeDialog([n]); break;
    case 'revoke': case 'delete': confirmNodeAction(n, action); break;
    case 'enrollment': busy(triggerBtn, () => enrollment(n)); break;
    case 'publish': busy(triggerBtn, async () => {
      const published = !n.published;
      await api(`/api/admin/nodes/${n.id}/publish`,{body:{published}});
      await loadNodes();
      if (published) tell('节点已发布。');
      else tellUnpublished([n.id]);
    }); break;
  }
}
// 下架 is reversible, so it runs at once and the notice offers to put the same machines back.
function tellUnpublished(ids) {
  tell(`已下架 ${ids.length} 台`, false, { label: '撤销', onClick: () => {
    api('/api/admin/nodes/batch', { body: { node_ids: ids, action: 'publish' } })
      .then(async () => { await loadNodes(); tell(`已恢复发布 ${ids.length} 台。`); })
      .catch(report);
  } });
}

const NodeActionMenu = (() => {
  let active = null;
  function closeMenu(restoreFocus = false) {
    if (!active) return;
    const cur = active;
    active = null;
    cur.btn.classList.remove('is-open');
    cur.btn.setAttribute('aria-expanded', 'false');
    cur.pop.remove();
    if (restoreFocus && cur.btn.isConnected && !cur.btn.disabled) cur.btn.focus();
  }
  function position() {
    if (!active) return;
    const { btn, pop } = active;
    const rect = btn.getBoundingClientRect();
    if (rect.width === 0 && rect.height === 0) { closeMenu(false); return; }
    const vw = window.innerWidth, vh = window.innerHeight;
    pop.classList.remove('is-up');
    const pr = pop.getBoundingClientRect();
    const spaceBelow = vh - rect.bottom - 10;
    const spaceAbove = rect.top - 10;
    const openUp = spaceBelow < pr.height && spaceAbove > spaceBelow;
    const top = openUp
      ? Math.max(8, rect.top - pr.height - 6)
      : Math.max(8, Math.min(vh - pr.height - 8, rect.bottom + 6));
    let left = rect.right - pr.width;
    if (left < 8) left = Math.max(8, Math.min(rect.left, vw - pr.width - 8));
    if (left + pr.width > vw - 8) left = Math.max(8, vw - pr.width - 8);
    pop.classList.toggle('is-up', openUp);
    positionAdminElement(pop, { top: Math.round(top) + 'px', left: Math.round(left) + 'px' });
  }
  function openMenu(btn, n) {
    if (active && active.btn === btn) { closeMenu(false); return; }
    closeMenu(false);
    if (window.HopSelect) window.HopSelect.close();
    const pop = make('div', undefined, 'act-menu-pop');
    pop.setAttribute('role', 'menu');
    pop.dataset.nodeMenuPop = String(n.id);
    const sections = [
      {
        label: '立即探测',
        items: [
          { action: 'speedtest', text: '单线程测速', disabled: !n.connected, title: '接入 Agent 后可触发单线程测速' },
          { action: 'route', text: '路由追踪', disabled: !n.connected, title: '接入 Agent 后可触发国内三网回程与去程路由追踪' },
          { action: 'ipquality', text: 'IP 质量检测', disabled: !n.connected, title: '接入 Agent 后可触发 IP 质量双栈检测' },
          { action: 'block', text: 'IP 封锁检测', disabled: !n.connected, title: '接入 Agent 后可触发国内三网 ICMP + TCP 封锁检测' },
          { action: 'benchmark', text: '硬件基准跑分', disabled: !n.connected, title: '接入 Agent 后可触发硬件基准测试' },
          { action: 'bgp', text: '刷新 BGP 拓扑', disabled: !n.connected, title: '接入 Agent 后可自动刷新双栈 BGP 与 RPKI' },
          { action: 'schedule_task', text: '定时预约测试', disabled: !n.connected, title: '接入 Agent 后可为该机器预约指定时间点测试' }
        ]
      },
      {
        label: '维护与详情',
        items: [
          ...(ui.forwarderEnabled && n.forwarder?.linked ? [
            { action: 'forwarder-probe', text: '探测转发连通性' },
            { action: 'forwarder-repair', text: '修复转发组件' }
          ] : []),
          { action: 'history', text: '心跳详情' },
          { action: 'report', text: '观测导入' },
          { action: 'upgrade', text: '升级 Agent', disabled: !n.connected, title: '接入 Agent 后可生成原地升级指令' },
          { action: 'enrollment', text: '重装 / 替换命令' }
        ]
      },
      {
        sep: true,
        items: [
          { action: 'revoke', text: '撤销 Agent 凭据', danger: true, disabled: !n.connected && !n.enrollment_expires },
          { action: 'delete', text: '删除机器', danger: true }
        ]
      }
    ];
    for (const sec of sections) {
      if (sec.sep) pop.append(make('div', '', 'act-menu-sep'));
      if (sec.label) pop.append(make('div', sec.label, 'act-menu-label'));
      for (const it of sec.items) {
        const b = make('button', undefined, 'act-menu-item' + (it.danger ? ' is-danger' : ''));
        b.type = 'button';
        b.setAttribute('role', 'menuitem');
        b.dataset.nodeAction = it.action;
        b.dataset.nodeId = String(n.id);
        b.disabled = !!it.disabled;
        if (b.disabled && it.title) b.title = it.title;
        b.append(make('span', it.text));
        b.addEventListener('click', ev => {
          ev.preventDefault();
          ev.stopPropagation();
          if (b.disabled) return;
          const latest = nodeById(n.id);
          closeMenu(false);
          if (latest) runNodeAction(it.action, latest, btn);
        });
        pop.append(b);
      }
    }
    document.body.append(pop);
    btn.classList.add('is-open');
    btn.setAttribute('aria-expanded', 'true');
    active = { btn, pop, nodeId: n.id };
    position();
  }
  document.addEventListener('pointerdown', ev => {
    if (!active) return;
    if (active.btn.contains(ev.target) || active.pop.contains(ev.target)) return;
    closeMenu(false);
  });
  window.addEventListener('keydown', ev => {
    if (!active) return;
    if (ev.key === 'Escape') {
      ev.preventDefault();
      ev.stopImmediatePropagation();
      closeMenu(true);
    } else if (ev.key === 'Tab') {
      closeMenu(false);
    }
  }, true);
  window.addEventListener('resize', () => position());
  window.addEventListener('scroll', ev => {
    if (!active) return;
    if (ev.target && active.pop.contains(ev.target)) return;
    closeMenu(false);
  }, true);
  return { open: openMenu, close: closeMenu };
})();

document.addEventListener('click', e => {
  const t = e.target.closest('button'); if (!t || t.disabled) return;
  if (t.dataset.close) { close(t.dataset.close); return; }
  if (!ui.authenticated) return;
  if (Object.prototype.hasOwnProperty.call(pageText,t.dataset.view)) { Promise.resolve(setView(t.dataset.view,true,true)).catch(report); return; }
  if (t.dataset.ovGroup) {
    ui.ovGroup = t.dataset.ovGroup;
    renderOverviewDashboard();
    return;
  }
  if (t.dataset.ovLoadMode) {
    ui.ovLoadMode = t.dataset.ovLoadMode;
    renderOverviewLoadChart(overviewFilteredNodes());
    return;
  }
  if (t.dataset.ovTrafficWin) {
    ui.ovTrafficWin = t.dataset.ovTrafficWin;
    ui.ovTrafficManual = true;
    renderOverviewTrafficRank(overviewFilteredNodes());
    return;
  }
  if (t.dataset.ledgerDays) {
    ui.ledgerDays = Number(t.dataset.ledgerDays) || 90;
    renderTrafficLedger();
    loadTrafficLedger().catch(report);
    return;
  }
  if (t.dataset.ledgerSort) {
    ui.ledgerSort = t.dataset.ledgerSort;
    renderTrafficLedger();
    return;
  }
  if (t.dataset.openStatus) {
    $('node-search').value=''; $('group-filter').value='all'; $('publication-filter').value='all'; ui.nodeStatus=t.dataset.openStatus;
    if (ui.view !== 'nodes') setView('nodes', true);
    renderNodes();
    return;
  }
  if (t.dataset.nodeMenu) {
    const n = nodeById(Number(t.dataset.nodeMenu));
    if (n) NodeActionMenu.open(t, n);
    return;
  }
  if (t.dataset.nodePick) {
    const pid = Number(t.dataset.nodePick);
    if (integer(pid)) {
      if (ui.selectedNodes.has(pid)) ui.selectedNodes.delete(pid);
      else ui.selectedNodes.add(pid);
      renderNodes();
    }
    return;
  }
  if (t.dataset.nodeUpgrade) {
    const uid = Number(t.dataset.nodeUpgrade);
    if (integer(uid)) openUpgradeDialog([nodeById(uid)]);
    return;
  }
  const n = nodeById(Number(t.dataset.nodeId)); if (!n) return;
  runNodeAction(t.dataset.nodeAction, n, t);
});
(async () => {
  try {
    const data = await api('/api/admin/session', {sessionCheck:true});
    if (data.ok !== true) { showLogin(); return; }
    if (data.account) ui.account = data.account;
    setForwarderEnabled(!!data.forwarder_enabled);
    hydrateFromSnap();
    showApp(); await loadNodes();
  } catch (err) { if (!err.silent) { if (ui.authenticated) report(err); else showLogin(err.message); } }
})();
document.addEventListener('visibilitychange', () => {
  clearTimeout(adminHideTimer);
  updateStreamIndicator();
  if (!ui.authenticated) return;
  if (document.hidden) {
    adminHideTimer = setTimeout(stopAdminStream, 15000);
    return;
  }
  const reconnect = !adminStream;
  if (reconnect) startAdminStream();
  if (ui.view === 'overview') Promise.all([loadNodes(), loadOverview(true)]).catch(report);
  else if (reconnect) loadNodes().catch(report);
  else if (ui.view === 'nodes' && !document.querySelector('dialog[open]')) patchAdminNodesLive();
});
