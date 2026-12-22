const timestamp = x => typeof x === 'number' ? x : (Date.parse(x) || 0)/1000;
// Replaces the options of a select and keeps the choice while it is still offered.
function setOptions(sel, options, fallback) {
  const before = sel.value;
  sel.replaceChildren(...options);
  sel.value = options.some(o => o.value === before) ? before : fallback;
}
function renderFilters() {
  const names = groups(), picker = $('enroll-node-select'), origin = ui.origin;
  setOptions($('group-filter'), [option('all','全部分组'), option('none','未分组'), ...names.map(g => option('group:' + g, g))], 'all');
  $('group-options').replaceChildren(...names.map(g => option(g,g)));
  setOptions(picker, [option('', ui.nodes.length ? '请选择节点' : '暂无节点，请先新增'), ...ui.nodes.map(n => option(n.id, `${n.name} · ${n.location} (#${n.id})`))], '');
  picker.disabled = !ui.nodes.length;
  $('generate-enrollment').disabled = !picker.value;
  $('service-command').textContent = origin ? [
    'install -d -m 0700 "$HOME/.config/systemd/user"',
    `curl -fsS ${quote(origin + '/hop-agent.service')} -o "$HOME/.config/systemd/user/hop-agent.service" &&`,
    '  systemctl --user daemon-reload &&',
    '  systemctl --user enable --now hop-agent',
    'sudo loginctl enable-linger "$USER"',
    'systemctl --user status hop-agent --no-pager'
  ].join('\n') : '等待服务端返回 HTTPS 地址。';
}
// The saved list shows before the server names the latest version.
const latestVersion = (prefix, fallback) => ui.latestAgentVersion ? prefix + ' v' + ui.latestAgentVersion : fallback;
function renderUpgradeBanner() {
  const outdated = ui.nodes.filter(isNodeOutdated).length, only = $('agent-upgrade-filter');
  $('agent-upgrade-banner').hidden = !ui.loaded || !outdated;
  if (!outdated) ui.onlyOutdatedFilter = false;
  $('agent-upgrade-text').textContent = `检测到 ${outdated} 台机器的 Agent 版本低于${latestVersion('最新', '最新版本')}，建议原地升级以获得完整探测与稳定性修复。`;
  only.classList.toggle('on', ui.onlyOutdatedFilter);
  only.setAttribute('aria-pressed', ui.onlyOutdatedFilter);
  only.textContent = ui.onlyOutdatedFilter ? '查看全部机器' : `只看待升级 (${outdated})`;
}
function syncBatchBar(items) {
  for (const id of ui.selectedNodes) if (!nodeById(id)) ui.selectedNodes.delete(id);
  const shown = items.filter(n => ui.selectedNodes.has(n.id)).length, all = shown > 0 && shown === items.length;
  const selectAll = $('node-select-all');
  selectAll.classList.toggle('is-checked', all);
  selectAll.classList.toggle('is-mixed', shown > 0 && !all);
  selectAll.setAttribute('aria-checked', all || (shown > 0 && 'mixed'));
  selectAll.disabled = !items.length;
  $('node-batch-bar').hidden = !ui.selectedNodes.size;
  $('node-batch-count').textContent = ui.selectedNodes.size;
  const picked = ui.nodes.filter(n => ui.selectedNodes.has(n.id));
  $('batch-publish-btn').disabled = !picked.some(n => !n.published && n.connected && n.last_seen);
  $('batch-unpublish-btn').disabled = !picked.some(n => n.published);
  $('batch-upgrade-btn').disabled = !picked.some(n => n.connected);
}
function filteredNodeItems() {
  const q = $('node-search').value.trim().toLocaleLowerCase(), g = $('group-filter').value, s = ui.nodeStatus, p = $('publication-filter').value;
  return ui.nodes.filter(n => {
    const group = text(n.group_name);
    return (!ui.onlyOutdatedFilter || isNodeOutdated(n)) && (g === 'all' || (g === 'none' ? !group : g === 'group:' + group))
      && (s === 'all' || n.status === s) && (p === 'all' || n.published === (p === 'published'))
      && (!q || [n.name,n.location,n.provider,n.hostname,n.group_name,specsFor(n)].map(text).join(' ').toLocaleLowerCase().includes(q));
  });
}
const nodeButton = (spec, label, action, n, attrs = {}) => h('button.' + spec, { 'data-node-action': action, 'data-node-id': n.id, ...attrs }, label);
function blockFlag(n) {
  const states = nodeBlockStates(n), bad = states.find(s => isBlockedVerdict(s.kind)) || states.find(s => s.kind === 'partial');
  return bad && h('button.node-blk-flag' + (bad.kind === 'partial' ? '.is-warn' : ''),
    { title: `${bad.note || bad.label}（点击查看封锁明细）`, click: () => openBlockDetailDialog(n, states) }, `v${bad.family} ${bad.label}`);
}
function quotaTag({ id, traffic_quota: quota }) {
  if (!quota) return null;
  const usage = `${fmtQuotaBytes(quota.used_bytes)}/${fmtQuotaBytes(quota.limit_bytes)}`;
  return h('button.quota-tag' + (quota.exhausted ? '.is-exhausted' : quota.warn_reached ? '.is-warn' : ''), {
    title: `${TRAFFIC_MODE_SHORT[quota.mode]}计费${quota.next_reset ? ` · 下次重置 ${quota.next_reset}` : ''}（点击查看该机器每日流量账单）`,
    click: () => openTrafficLedger(id),
  }, quota.exhausted ? `🛑 流量耗尽已停测 (${usage})` : `流量 ${Math.min(999, Math.round(quota.usage_pct))}% · ${usage}`);
}
function forwarderTag(n) {
  const f = n.forwarder;
  if (!ui.forwarderEnabled || !f) return null;
  if (!f.linked) return nodeButton('btn.small.forwarder-open-attach-btn', '＋ 开启转发', 'forwarder-attach', n);
  return h('span.badge.forwarder-badge',
    { title: ui.forwarderOnline ? `SSH ${f.ssh_port} · 端口池 ${f.port_start}–${f.port_end} · Realm ${f.realm_version || '未知'}` : '转发服务暂时离线' },
    f.route_count || f.singbox_count ? `转发 · ${f.route_count || 0}链路/${f.singbox_count || 0}节点` : '转发已接入');
}
function testsTag({ tests_config }) {
  const on = testsOn(tests_config), all = ALL_TEST_KEYS.length;
  return on < all && h('span.tests-tag', { title: on ? `已启用 ${on} / ${all} 项单机探针测试` : '已关闭全部单机探针测试，仅维持心跳在线' }, on ? `探针 ${on}/${all}` : '仅保持在线');
}
function nodeRow(n, i, items) {
  const isPicked = ui.selectedNodes.has(n.id), summary = compactNodeSummary(n), expiry = expiryInfo(n), group = text(n.group_name);
  const version = text(n.agent_version) && 'v' + n.agent_version.replace(/^v/, ''), canPublish = n.published || (n.connected && n.last_seen);
  return h('tr' + (isPicked ? '.is-picked' : ''), { 'data-node-id': n.id },
    h('td.cell-check', h('button.tbl-check' + (isPicked ? '.is-checked' : ''), { 'data-node-pick': n.id, role: 'checkbox', 'aria-checked': isPicked, 'aria-label': `选择 ${n.name}` })),
    ui.nodeSort.mode === 'manual' && sortCell('node', n, i, items.length),
    h('td.profile-cell', h('div.node-profile-wrap', buildFlagElement(n), h('div.node-profile-info',
      h('div.node-title-row', nodeButton('node-name', n.name, 'history', n), buildProtoTags(n), !n.published && h('span.proto-tag.is-off.node-unpub-tag', '未公开'), blockFlag(n)),
      h('div.node-meta-row',
        h('span.node-meta-line', { title: summary.full }, summary.display),
        expiry && h('span.exp-tag' + (expiry.cls && '.' + expiry.cls), { title: expiry.title }, expiry.label),
        quotaTag(n), forwarderTag(n), testsTag(n),
        ui.cnDisplaySelected.size > 0 && ui.cnDisplayNodes.has(n.id) && h('span.tests-tag.is-fast',
          { title: `已加入全国三网延迟检测（重点省份每 ${ui.cnDisplayInterval} 秒采集，其余全国省份每 60 秒静默采集）` }, `三网已启用 · ${ui.cnDisplayInterval}s`))))),
    h('td.cell-group', h('span.group-pill' + (group ? '' : '.is-empty'), group || '未分组')),
    h('td.cell-hb', h('div.hb-stack', badge(n.status), h('span.hb-time', n.connected && n.status === 'pending' ? '等待首次上报（约 5–15 秒）' : time(n.last_seen)))),
    h('td.cell-agent',
      h('div.agent-head', h('i.agent-dot' + (n.connected ? '' : '.is-off')), h('span', n.connected ? '已注册' : '未注册'),
        timestamp(n.enrollment_expires) * 1000 > Date.now() && h('span.agent-tok-chip', { title: '令牌到期：' + time(n.enrollment_expires) }, '待接入令牌'),
        isNodeOutdated(n) && h('button.agent-up-chip', { 'data-node-upgrade': n.id, title: `当前 ${version || '旧版'}，点击生成升级命令` }, latestVersion('↑ 可升', '↑ 可升级'))),
      h('span.agent-sub', { title: [text(n.os), text(n.agent_version)].filter(Boolean).join(' · ') }, [compactOs(n.os), version].filter(Boolean).join(' · ') || '—')),
    h('td.cell-ops', h('div.row-actions',
      ui.forwarderEnabled && n.forwarder?.linked && nodeButton('btn.small', '终端', 'forwarder-console', n),
      nodeButton('btn.small', '编辑', 'edit', n),
      nodeButton('btn.small', n.published ? '下架' : '发布', 'publish', n, { disabled: !canPublish, title: canPublish ? null : '收到首次心跳后发布' }),
      h('button.btn.small.act-more-btn', { 'data-node-menu': n.id, 'aria-haspopup': 'menu', 'aria-expanded': false }, h('span', '更多'), h('i.act-more-caret')))));
}
// A live reading swaps only the parts that changed, so the open menu, the focus and a running button stay.
function patchAdminNodesLive() {
  const items = filteredNodeItems();
  for (const shown of $('node-rows').rows) {
    const n = nodeById(Number(shown.dataset.nodeId)), fresh = nodeRow(n, items.indexOf(n), items);
    for (const part of ['.node-title-row', '.node-meta-row', '.hb-stack', '.agent-head', '.agent-sub']) {
      const before = shown.querySelector(part), now = fresh.querySelector(part);
      if (!before.isEqualNode(now)) before.replaceWith(now);
    }
    const publish = shown.querySelector('[data-node-action=publish]'), now = fresh.querySelector('[data-node-action=publish]');
    publish.textContent = now.textContent;
    if (publish.title && !now.disabled) {
      publish.disabled = false;
      publish.removeAttribute('title');
    }
  }
  renderUpgradeBanner();
}
function renderNodes() {
  if ($('node-rows').contains(popup?.owner)) closePopup();
  syncNodeSortControls();
  renderUpgradeBanner();
  const items = filteredNodeItems();
  syncBatchBar(items);
  $('node-count').textContent = ui.loaded ? `显示 ${items.length} / ${ui.nodes.length} 台` : '正在读取机器…';
  empty($('node-empty'), items.length ? '' : !ui.loaded ? '等待服务端返回机器。' : ui.nodes.length ? '没有匹配的机器，可调整搜索词或筛选。' : '还没有机器。点击「新增机器」生成命令，在目标 VPS 执行后会出现。');
  $('node-rows').replaceChildren(...items.map(nodeRow));
}
async function loadNodes() {
  const run = ++ui.listRun;
  const data = await api('/api/admin/nodes');
  if (run !== ui.listRun) return;
  const wasOnline = ui.forwarderOnline;
  setForwarderEnabled(data.forwarder_enabled);
  ui.forwarderOnline = data.forwarder_online;
  ui.forwarderNodes = data.forwarder_nodes;
  if (ui.view === 'system' && ui.forwarderAlertSettings) renderForwarderExclusions();
  if (wasOnline !== ui.forwarderOnline) showForwarderView();
  ui.nodeSort = data.node_sort;
  ui.latestAgentVersion = data.latest_agent_version;
  ui.nodes = data.nodes;
  writeAdminSnap('nodes', ui.nodes);
  writeAdminSnap('nodeSort', ui.nodeSort);
  ui.origin = safeOrigin(data.public_url);
  // The first stream snapshot can arrive before the initial inventory request.
  if (!ui.loaded) {
    clearTimeout(adminRefreshTimers.get(loadNodes));
    adminRefreshTimers.delete(loadNodes);
  }
  ui.loaded = true;
  renderFilters();
  overview();
  renderNodes();
  if (ui.view === 'latency') { renderCnDisplayGrid(); renderIntlLatencyPanel(); }
  if (ui.view === 'targets') renderRouteCfgPanel();
  if (ui.view === 'block') renderBlockPage();
  syncOpenForwarderAttachDialog();
  if ($('agent-upgrade-dialog').open && ui.upgradeNodeIds.length) renderUpgradeDialog();
  schedulePendingRefresh();
}
