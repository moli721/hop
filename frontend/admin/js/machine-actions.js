/* 默认只展开自定义延迟任务、全国三网延迟与告警通知，其余面板按本机偏好恢复。 */
const collapsedPanels = { custom_latency: false, cn_display: false, intl_targets: false, ipq: true, speed: true, route: true, sys_alert: false, forwarder_alert: true, forwarder_audit: true, sys_backup: true, sys_brand: true, acc_mcp: true };
const panelNames = Object.keys(collapsedPanels);
try { Object.assign(collapsedPanels, JSON.parse(localStorage.getItem('hop.admin.collapsed'))); } catch {}
function applyPanelCollapse(key) {
  const collapsed = collapsedPanels[key], btn = document.querySelector(`.panel-toggle-btn[data-panel-toggle="${key}"]`);
  document.querySelector(`[data-collapse-panel="${key}"]`).classList.toggle('is-collapsed', collapsed);
  $('panel-body-' + key).hidden = collapsed;
  btn.setAttribute('aria-expanded', !collapsed);
  btn.querySelector('span').textContent = collapsed ? '展开' : '收起';
}
function collapsePanel(key, collapsed) {
  collapsedPanels[key] = collapsed;
  applyPanelCollapse(key);
  try { localStorage.setItem('hop.admin.collapsed', JSON.stringify(collapsedPanels)); } catch {}
}
panelNames.forEach(applyPanelCollapse);
onPick('panel-toggle', key => collapsePanel(key, !collapsedPanels[key]));

$('node-search').addEventListener('input', renderNodes);
for (const id of ['group-filter','publication-filter']) $(id).addEventListener('change', renderNodes);
$('enroll-node-select').addEventListener('change', e => { $('generate-enrollment').disabled = !e.target.value; });
onClick('generate-enrollment', () => enrollment(nodeById(Number($('enroll-node-select').value))));

function forwarderActionSummary(action, result) {
  if (action === 'forwarder-probe') {
    const { facts, udp } = result, version = text(facts?.RealmVersion);
    const status = udp?.Supported === true ? 'UDP 通' : udp?.Supported === false ? 'UDP 不通' : 'UDP 未知/跳过';
    return [[text(facts?.OSID), text(facts?.Arch)].filter(Boolean).join('/'), version && 'Realm ' + version, status].filter(Boolean).join(' · ');
  }
  const version = text(result.realm?.realm_version), connected = result.agent?.connected;
  const agent = connected === true ? '审计 Agent 已连接' : connected === false ? '审计 Agent 未连接' : '';
  return [version && 'Realm ' + version, agent].filter(Boolean).join(' · ') || text(result.message);
}
async function runForwarderAction(action, n) {
  const label = action === 'forwarder-probe' ? '转发连通性探测' : '转发组件修复';
  tell(`「${n.name}」正在进行${label}…`);
  const result = await api(`/api/admin/nodes/${n.id}/${action}`, { body: {} });
  await loadNodes();
  const warning = result.forwarder_warning || result.warning || result.error || result.realm?.error || result.agent?.error
    || (result.ok === false ? text(result.message) || '请检查转发服务状态。' : '');
  tell(`「${n.name}」${label}${warning ? '未完成。' + warning : '完成。' + forwarderActionSummary(action, result)}`, !!warning);
}
const triggerNode = (test, done, body = {}) => async n => {
  await api(`/api/admin/nodes/${n.id}/${test}/trigger`, { body });
  tell(done);
};
async function publishNode(n) {
  const published = !n.published;
  await api(`/api/admin/nodes/${n.id}/publish`, { body: { published } });
  await loadNodes();
  if (published) tell('节点已发布。');
  else tellUnpublished([n.id]);
}
// 下架 is reversible, so it runs at once and the notice offers to put the same machines back.
function tellUnpublished(ids) {
  tell(`已下架 ${ids.length} 台`, false, { label: '撤销', onClick: () => {
    api('/api/admin/nodes/batch', { body: { node_ids: ids, action: 'publish' } })
      .then(async () => { await loadNodes(); tell(`已恢复发布 ${ids.length} 台。`); })
      .catch(report);
  } });
}
const nodeActions = {
  'forwarder-console': n => openForwarderConsole(n.forwarder?.forwarder_node_id),
  'forwarder-attach': n => openForwarderAttach(n),
  'forwarder-probe': n => runForwarderAction('forwarder-probe', n),
  'forwarder-repair': n => runForwarderAction('forwarder-repair', n),
  history: n => { openHeartbeatHistory(n); },
  report: n => showReport(n),
  speedtest: triggerNode('speedtest', '已下发单线程测速指令，Agent 将在 5 秒内按当前测速配置启动回程与去程测速。'),
  ipquality: triggerNode('ipquality', '已下发 IP 质量检测指令，Agent 将在 5 秒内自动执行双栈检测并同步至前台。'),
  benchmark: triggerNode('benchmark', '已下发硬件基准测试指令，Agent 将在 5 秒内执行 Sysbench / 内存 / 磁盘（及已安装的 Geekbench）并同步到性能页。', { include_geekbench: true }),
  bgp: triggerNode('bgp', '已下发 BGP 自动刷新指令，Agent 将在 5 秒内自动检测本机双栈 BGP 路由拓扑与 RPKI 状态（不泄露主机 IP）。'),
  block: n => triggerBlockNodes([n.id], `「${n.name}」`),
  route: n => openTaskRunDialog('route', { preselectNodeId: n.id, mode: 'now' }),
  schedule_task: n => openTaskRunDialog('speedtest', { preselectNodeId: n.id, mode: 'schedule' }),
  edit: n => editNode(n),
  upgrade: n => openUpgradeDialog([n]),
  revoke: n => confirmNodeAction(n, 'revoke'),
  delete: n => confirmNodeAction(n, 'delete'),
  enrollment: n => enrollment(n),
  publish: publishNode,
};
const runNodeAction = (action, n, btn) => busy(btn, () => nodeActions[action](n));

function openNodeMenu(btn, n) {
  if (popup?.button === btn) { closePopup(); return; }
  const item = (action, label, attrs) => h('button.act-menu-item', { role: 'menuitem', 'data-node-action': action, 'data-node-id': n.id, ...attrs }, h('span', label));
  const agentItem = (action, label, purpose) => item(action, label, n.connected ? {} : { disabled: true, title: '接入 Agent 后可' + purpose });
  const menu = h('div.act-menu-pop', { role: 'menu', 'data-node-menu-pop': n.id },
    h('div.act-menu-label', '立即探测'),
    agentItem('speedtest', '单线程测速', '触发单线程测速'),
    agentItem('route', '路由追踪', '触发国内三网回程与去程路由追踪'),
    agentItem('ipquality', 'IP 质量检测', '触发 IP 质量双栈检测'),
    agentItem('block', 'IP 封锁检测', '触发国内三网 ICMP + TCP 封锁检测'),
    agentItem('benchmark', '硬件基准跑分', '触发硬件基准测试'),
    agentItem('bgp', '刷新 BGP 拓扑', '自动刷新双栈 BGP 与 RPKI'),
    agentItem('schedule_task', '定时预约测试', '为该机器预约指定时间点测试'),
    h('div.act-menu-label', '维护与详情'),
    ui.forwarderEnabled && n.forwarder?.linked && [item('forwarder-probe', '探测转发连通性'), item('forwarder-repair', '修复转发组件')],
    item('history', '心跳详情'),
    item('report', '观测导入'),
    agentItem('upgrade', '升级 Agent', '生成原地升级指令'),
    item('enrollment', '重装 / 替换命令'),
    h('div.act-menu-sep'),
    item('revoke', '撤销 Agent 凭据', { class: 'act-menu-item is-danger', disabled: !n.connected && !n.enrollment_expires }),
    item('delete', '删除机器', { class: 'act-menu-item is-danger' }));
  openPopup(btn, menu, { alignRight: true, closeOnScroll: true });
}

// What a click on a button does, by the data attribute the button carries.
const buttonClicks = {
  view: view => setView(view, true, true),
  ovGroup: group => { ui.ovGroup = group; renderOverviewDashboard(); },
  ovLoadMode: mode => { ui.ovLoadMode = mode; renderOverviewLoadChart(overviewFilteredNodes()); },
  ovTrafficWin: win => { ui.ovTrafficWin = win; ui.ovTrafficManual = true; renderOverviewTrafficRank(overviewFilteredNodes()); },
  ledgerDays: days => { ui.ledgerDays = Number(days); renderTrafficLedger(); return loadTrafficLedger(); },
  ledgerSort: sort => { ui.ledgerSort = sort; renderTrafficLedger(); },
  openStatus: status => {
    $('node-search').value = '';
    $('group-filter').value = $('publication-filter').value = 'all';
    ui.nodeStatus = status;
    if (ui.view !== 'nodes') setView('nodes', true);
    renderNodesSummary();
    renderNodes();
  },
  nodeMenu: (id, btn) => openNodeMenu(btn, nodeById(Number(id))),
  nodePick: id => {
    if (!ui.selectedNodes.delete(Number(id))) ui.selectedNodes.add(Number(id));
    renderNodes();
  },
  nodeUpgrade: id => openUpgradeDialog([nodeById(Number(id))]),
  nodeAction: (action, btn) => {
    const n = nodeById(Number(btn.dataset.nodeId)), from = popup?.el.contains(btn) ? popup.button : btn;
    closePopup();
    if (n) return runNodeAction(action, n, from);
  },
};
document.addEventListener('click', e => {
  const btn = e.target.closest('button');
  if (!btn || btn.disabled) return;
  if (btn.dataset.close) { close(btn.dataset.close); return; }
  const name = ui.authenticated && Object.keys(buttonClicks).find(key => key in btn.dataset);
  if (name) Promise.resolve(buttonClicks[name](btn.dataset[name], btn)).catch(report);
});

(async () => {
  try {
    const data = await api('/api/admin/session', {sessionCheck:true});
    if (!data.ok) { showLogin(); return; }
    ui.account = data.account;
    setForwarderEnabled(data.forwarder_enabled);
    hydrateFromSnap();
    showApp();
    await loadNodes();
  } catch (err) {
    if (ui.authenticated) report(err);
    else if (!err.silent) showLogin(err.message);
  }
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
