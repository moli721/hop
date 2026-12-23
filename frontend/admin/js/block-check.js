/* IP 封锁检测（6 级双栈判定、明细弹窗与测试点管理） */
const isBlockedVerdict = kind => ['ip_blocked', 'tcp_blocked', 'tcp_down'].includes(kind);
const blockTone = kind => kind === 'ok' ? 'is-ok' : kind === 'partial' ? 'is-warn' : isBlockedVerdict(kind) ? 'is-bad' : 'is-muted';
const nodeBlockStates = n => ui.blockOverview?.blocks[n.id] || n.block_summary || [];
const checkedAt = states => Math.max(0, ...states.map(s => s.checked_at));
// Worst first, which is also the order of the table; a machine without an Agent comes last.
const BLOCK_RANKS = ['blocked', 'partial', 'untested', 'ok', 'offline'];
function blockVerdict(n) {
  if (!n.connected) return 'offline';
  const kinds = nodeBlockStates(n).map(s => s.kind);
  if (!kinds.length) return 'untested';
  return kinds.some(isBlockedVerdict) ? 'blocked' : kinds.some(kind => kind === 'partial' || kind === 'no_tool') ? 'partial' : 'ok';
}
const blockFilters = {
  all: () => true, ok: n => blockVerdict(n) === 'ok', blocked: n => blockVerdict(n) === 'blocked', partial: n => ['partial', 'untested'].includes(blockVerdict(n)),
};
function clearBlockPollTimers() {
  ui.blockPollTimers.forEach(clearTimeout);
  ui.blockPollTimers = [];
}
// The results come in some seconds after a check was asked for.
function pollBlockResults() {
  clearBlockPollTimers();
  ui.blockPollTimers = [8000, 18000].map(delay => setTimeout(async () => {
    if (!ui.authenticated) return;
    try {
      await loadNodes();
      if (ui.view === 'block' || $('block-detail-dialog').open) await loadBlockOverview();
    } catch { /* 静默等待下一次刷新 */ }
  }, delay));
}
function renderBlockPage() {
  showCheckMachines('block');
  const config = ui.blockOverview?.config, connected = ui.nodes.filter(n => n.connected), count = filter => connected.filter(blockFilters[filter]).length;
  if (config) $('block-cfg-interval').value = config.enabled ? config.interval : 0;
  const stats = { total: connected.length, ok: count('ok'), blocked: count('blocked'), other: count('partial') };
  for (const [name, value] of Object.entries(stats)) $('blk-stat-' + name).textContent = ui.loaded ? value : '—';
  $('blk-stat-tested').textContent = ui.loaded ? `已测 ${connected.filter(n => nodeBlockStates(n).length).length} / ${connected.length} 台` : '检测覆盖统计';
  for (const btn of pickButtons('block-filter')) btn.classList.toggle('is-active', btn.dataset.blockFilter === ui.blockFilter);

  const latest = checkedAt(connected.flatMap(nodeBlockStates));
  const points = config ? `已启用 ${config.targets.filter(t => t.enabled && t.host).length} 个 IPv4 / ${config.targets.filter(t => t.enabled_v6 && t.host_v6).length} 个 IPv6 测试点` : '默认川渝双栈测试点';
  $('block-summary').textContent = `${blockIntervalName()}自动检测 · ${points} · ${latest ? `最近检测 ${time(latest)}` : '尚无检测结果'}`;

  const rank = n => BLOCK_RANKS.indexOf(blockVerdict(n));
  const nodes = ui.nodes.filter(blockFilters[ui.blockFilter]).sort((a, b) => rank(a) - rank(b) || a.id - b.id);
  const filterName = document.querySelector(`[data-block-filter="${ui.blockFilter}"] .stat-label`).textContent;
  empty($('block-empty'), nodes.length ? '' : !ui.loaded ? '正在读取机器列表…'
    : !ui.nodes.length ? '还没有机器，先在「机器」页点「新增机器」。'
    : ui.blockFilter === 'blocked' ? '没有疑似被封锁的机器。'
    : `没有「${filterName}」的机器，点「已接入机器」查看全部。`);
  $('block-rows').replaceChildren(...nodes.map(blockRow));
  updateSidebarStats();
  const shown = $('block-detail-dialog').open && nodeById(ui.blockDetailNodeId);
  if (shown) showBlockDetail(shown);
}
const blockIntervalName = () => $('block-cfg-interval').selectedOptions[0].textContent;
const mutedPill = label => h('span.blk-pill.is-muted', label);
function blockRow(n) {
  const states = nodeBlockStates(n), latest = checkedAt(states), showDetail = () => openBlockDetailDialog(n);
  return h('tr', { 'data-block-node-id': n.id },
    h('td.profile-cell', h('div.node-profile-wrap', buildFlagElement(n), h('div.node-profile-info',
      h('div.node-title-row', h('span.node-name', n.name), buildProtoTags(n)),
      h('span.node-meta-line', [n.location || resolveCountryCode(n), n.provider, statusNames.get(n.status)].filter(Boolean).join(' · '))))),
    h('td', h('div.blk-pills', !n.connected ? mutedPill('未接入 Agent') : !states.length ? mutedPill(n.tests_config.block ? '等待检测（需 Agent 2.8+）' : '没有勾选检测')
      : states.map(s => h('button.blk-pill.' + blockTone(s.kind), { title: `${s.note || s.label}（点击查看测试点明细）`, click: showDetail }, h('i'), h('em', `v${s.family}`), h('span', s.label))))),
    h('td', h('span.blk-time', time(latest || null)), latest > 0 && h('span.blk-time-sub', `双栈共 ${states.flatMap(s => s.targets).length} 个测试点`)),
    h('td.cell-ops', h('div.row-actions',
      h('button.btn.small', { disabled: !n.connected, title: n.connected ? null : '接入 Agent 后可触发封锁检测', click: e => busy(e.currentTarget, () => runBlockCheck(n)) }, '重测'),
      h('button.btn.small', { disabled: !states.length, click: showDetail }, '明细'))));
}
async function loadBlockOverview() {
  const run = ++ui.blockRun;
  const [overview, tasks] = await Promise.all([api('/api/admin/block/overview'), api('/api/admin/scheduled-tasks').catch(() => null)]);
  if (run !== ui.blockRun) return;
  ui.blockOverview = overview;
  ui.shownSettings.add('block-targets');
  if (tasks) showScheduledTasks(tasks);
  renderBlockPage();
  renderNodes();
}

// ── 明细 ──
function openBlockDetailDialog(n) {
  ui.blockDetailNodeId = n.id;
  showBlockDetail(n);
  open('block-detail-dialog');
}
function showBlockDetail(n) {
  const states = nodeBlockStates(n), latest = checkedAt(states);
  $('block-detail-title').textContent = `封锁检测 · ${n.name}`;
  $('block-detail-meta').textContent = latest ? `最后检测 ${time(latest)} · 每测试点 4 包 ICMP + 4 次 TCP 并发探测`
    : '该机器尚无封锁检测结果（升级 Agent 2.8.0+ 后自动采集，或点击右下角立即重测）';
  $('block-detail-retest').disabled = !n.connected;
  $('block-detail-body').replaceChildren(...states.length ? states.map(blockSection) : [h('p.empty', '暂无检测明细。')]);
}
const blockSection = s => h('section.blk-detail-sec',
  h('div.blk-detail-head',
    h('div.blk-detail-fam', h('span', `IPv${s.family}`), h('span.blk-pill.is-static.' + blockTone(s.kind), h('i'), h('span', s.label))),
    h('span.muted', time(s.checked_at))),
  s.note && h('p.blk-detail-note', s.note),
  s.targets.length > 0 && h('div.table-wrap', h('table.blk-detail-tbl',
    h('thead', h('tr', ['测试点', '地址（仅后台可见）', 'ping 丢包', 'TCP 连上'].map(name => h('th', name)))),
    h('tbody', s.targets.map(blockTargetResult)))));
function blockTargetResult({ name, ip, port, icmp_loss: loss, tcp_ok: ok, tcp_total: total }) {
  const cell = (label, tone) => h('td', h('span.blk-num-' + tone, label));
  return row(name, h('td.blk-detail-addr', ip ? `${ip.includes(':') ? `[${ip}]` : ip}:${port}` : '解析失败'),
    loss === null ? cell('—', 'muted') : cell(`${loss}%`, loss === 0 ? 'ok' : loss >= 100 ? 'bad' : 'warn'),
    total ? cell(`${ok} / ${total}`, ok === total ? 'ok' : ok ? 'warn' : 'bad') : cell('—', 'muted'));
}
// Checks one machine, or every one that is ticked.
async function runBlockCheck(n = null) {
  await saveTicks();
  if (!n && !machinesWith('block').length) throw new ApiError('请先勾选至少 1 台检测机器。');
  const { triggered } = await api(n ? `/api/admin/nodes/${n.id}/block/trigger` : '/api/admin/block/trigger', { body: {} });
  pollBlockResults();
  tell(n ? `已向 「${n.name}」 下发 IP 封锁检测指令，约 8～15 秒内更新结果。` : `已向 ${triggered} 台机器下发 IP 封锁检测指令，约 10～20 秒内陆续更新结果。`);
}
onClick('block-run-all', () => runBlockCheck());
onClick('block-detail-retest', () => runBlockCheck(nodeById(ui.blockDetailNodeId)));
onPick('block-filter', filter => { ui.blockFilter = filter; renderBlockPage(); });
async function saveBlockConfig(change) {
  needSettings('block-targets');
  const interval = Number($('block-cfg-interval').value);
  const saved = await api('/api/admin/block/config', { body: { enabled: interval > 0, interval, ...change } });
  if (ui.blockOverview) ui.blockOverview.config = saved.config;
  return saved;
}
$('block-cfg-interval').addEventListener('change', async () => {
  try {
    const { config } = await saveBlockConfig();
    renderBlockPage();
    tell(config.interval ? `已更新 IP 封锁自动检测周期为 ${blockIntervalName()}。` : '已切换为仅手动触发 IP 封锁检测。');
  } catch (err) { report(err); }
});

// ── 测试点 ──
const MAX_BLOCK_TARGETS = 12;
function showBlockTargetCount() {
  const count = (enabled, host) => ui.blockDraftTargets.filter(t => t[enabled] && t[host]).length;
  const v4 = count('enabled', 'host'), v6 = count('enabled_v6', 'host_v6'), isOver = Math.max(v4, v6) > MAX_BLOCK_TARGETS;
  $('block-targets-count').textContent = `已启用 IPv4 ${v4} / ${MAX_BLOCK_TARGETS} · IPv6 ${v6} / ${MAX_BLOCK_TARGETS}${isOver ? `（超出上限 ${MAX_BLOCK_TARGETS}）` : ''}`;
  $('block-targets-count').classList.toggle('blk-count-over', isOver);
  $('block-targets-save').disabled = $('block-targets-save-run').disabled = isOver;
}
// The switch of one address family; it needs an address, and filling one in turns it on.
function familySwitch(t, label, enabled, host) {
  const box = h('input', { type: 'checkbox', checked: t[enabled] && !!t[host], disabled: !t[host], change: () => { t[enabled] = box.checked; showBlockTargetCount(); } });
  const setHost = value => {
    t[host] = value.trim();
    box.disabled = !t[host];
    t[enabled] = box.checked = !!t[host];
    showBlockTargetCount();
  };
  return [h('label.blk-sw', box, h('span', label)), setHost];
}
function blockTargetRow(t) {
  const [switchV4, setV4] = familySwitch(t, 'IPv4', 'enabled', 'host'), [switchV6, setV6] = familySwitch(t, 'IPv6', 'enabled_v6', 'host_v6');
  const switches = h('div.blk-target-toggles', switchV4, switchV6);
  if (t.preset) return h('div.blk-target-row',
    h('div.blk-target-info', h('div.blk-target-title', h('span', t.name), h('span.blk-target-tag', '预设')),
      h('div.blk-target-addrs', t.host && h('span', `v4: ${t.host}:${t.port}`), t.host_v6 && h('span', `v6: ${t.host_v6}:${t.port}`))),
    switches);
  const field = (placeholder, value, limits, set) => h('input', { placeholder, value, ...limits, input: e => set(e.target.value) });
  return h('div.blk-target-row.is-custom',
    h('div.blk-custom-grid',
      field('名称（如 杭州电信）', t.name, { maxlength: 60 }, value => { t.name = value; }),
      field('IPv4 地址或域名（选填）', t.host, { maxlength: 253 }, setV4),
      field('IPv6 地址或域名（选填）', t.host_v6, { maxlength: 253 }, setV6),
      field('端口', t.port, { type: 'number', min: 1, max: 65535 }, value => { t.port = Number(value) || 80; })),
    h('div.blk-custom-foot', switches, h('button.btn.small.danger-link', { click: () => {
      ui.blockDraftTargets = ui.blockDraftTargets.filter(x => x !== t);
      showBlockTargets();
    } }, '删除')));
}
function showBlockTargets() {
  $('block-targets-list').replaceChildren(...ui.blockDraftTargets.map(blockTargetRow));
  showBlockTargetCount();
}
$('block-open-targets').addEventListener('click', async () => {
  try { if (!ui.blockOverview) await loadBlockOverview(); } catch (err) { return report(err); }
  ui.blockDraftTargets = ui.blockOverview.config.targets.map(t => ({ ...t }));
  empty($('block-targets-error'), '');
  showBlockTargets();
  open('block-targets-dialog');
});
$('block-add-target').addEventListener('click', () => {
  ui.blockDraftTargets.push({ name: '', host: '', host_v6: '', port: 443, enabled: false, enabled_v6: false, preset: false });
  showBlockTargets();
  const name = $('block-targets-list').lastElementChild.querySelector('input');
  name.scrollIntoView({ block: 'nearest' });
  name.focus();
});
// Which presets measure over IPv4 and which over IPv6, by the start of their names.
const blockPresets = { default: [/^成都/, /^四川/], bsg: [/^(北京|上海|广东)/, /^(北京|上海|广东)/], 'all-presets': [/^/, /^/] };
onPick('block-preset', name => {
  const [v4, v6] = blockPresets[name];
  for (const t of ui.blockDraftTargets.filter(t => t.preset)) {
    t.enabled = v4.test(t.name) && !!t.host;
    t.enabled_v6 = v6.test(t.name) && !!t.host_v6;
  }
  showBlockTargets();
});
onSaveOrRun('block-targets', async trigger_all => {
  await showFailureIn($('block-targets-error'), async () => {
    const targets = ui.blockDraftTargets.map(t => ({ ...t, name: t.name.trim(), port: Math.trunc(t.port) }));
    const { triggered } = await saveBlockConfig({ targets, trigger_all });
    close('block-targets-dialog');
    renderBlockPage();
    if (trigger_all) pollBlockResults();
    tell(trigger_all ? `测试点配置已保存，并向 ${triggered} 台已接入机器下发立即检测。` : 'IP 封锁检测测试点配置已保存。');
  });
});
$('block-detail-dialog').addEventListener('close', () => { if (!$('block-detail-dialog').open) ui.blockDetailNodeId = null; });
