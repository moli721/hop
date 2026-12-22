// 自定义延迟任务: the list by task, the same bindings by machine, and the dialog of one task.
const taskAddress = ({ host, port, protocol }) => protocol === 'icmp' ? host : `${host.includes(':') ? `[${host}]` : host}:${port}`;
const isIpv6Task = t => t.family === 'ipv6';
function carrierRank({ name }) {
  const i = CN_CARRIERS.findIndex(car => name.includes(car));
  return i < 0 ? CN_CARRIERS.length : i;
}
function customTasks() {
  return ui.targets.filter(t => t.category === 'custom').sort((a, b) => a.sort_order - b.sort_order
    || isIpv6Task(a) - isIpv6Task(b) || carrierRank(a) - carrierRank(b) || a.id - b.id);
}
// A machine shows the tasks it has picked for the latency card of its public page, or all of its own when it has picked none.
const isOnOverview = (n, t) => t.node_ids.includes(n.id) && n.overview_latency.mode === 'custom'
  && (!n.overview_latency.target_ids.length || n.overview_latency.target_ids.includes(t.id));
function lacksIpv6(n) {
  const probe = n.management_probe?.ipv6?.status;
  if (n.ipv6_egress || probe === 'ok') return false;
  if (n.ipv6_egress === false || probe === 'failed') return true;
  const at = ui.nodeEndpoints.find(ep => ep.id === n.id);
  return Boolean(at?.ipv4 && !at.ipv6);
}

function renderCustomTasks() {
  const tasks = customTasks(), isByTask = ui.customTaskView === 'by-task';
  $('custom-task-count').textContent = tasks.length
    ? `共 ${tasks.length} 项自定义任务（已启用 ${tasks.filter(t => t.enabled).length}）· 按所选机器独立采集并绘制于公开页延迟图`
    : '添加自定义地区或机器的 TCP / ICMP 目标并勾选执行机器，实时曲线将绘制在对应机器的公开延迟图中。';
  $('custom-by-task-wrap').hidden = !isByTask;
  $('custom-by-node-wrap').hidden = isByTask;
  $('ct-auto-group-btn').hidden = !isByTask || tasks.length < 2;
  markPicked('ct-view', ui.customTaskView);
  showTaskTable(tasks);
  showTaskMachines(tasks);
}
const noTasks = hint => ui.targetsLoaded ? hint : '正在读取自定义延迟任务…';
function showTaskTable(tasks) {
  const grip = document.activeElement?.getAttribute('data-ct-drag-id');
  empty($('custom-task-empty'), tasks.length ? '' : noTasks('尚未创建自定义延迟任务。点击右上角「＋ 新增任务」可添加任意地区或机器 IP，并勾选需要测量的机器。'));
  $('custom-task-rows').replaceChildren(...tasks.map(taskRow));
  if (grip) $('custom-task-rows').querySelector(`[data-ct-drag-id="${grip}"]`)?.focus({ preventScroll: true });
}
function taskRow(t, i, tasks) {
  const names = t.node_ids.map(id => nodeById(id)?.name || `#${id}`), shownOn = ui.nodes.filter(n => isOnOverview(n, t));
  const key = 'ct-del-' + t.id;
  return h('tr', { 'data-ct-id': t.id },
    sortCell('ct', t, i, tasks.length),
    h('td', h('strong', t.name), !t.enabled ? h('span.cell-sub', ' · 已停用') : t.recent_samples > 0 && h('span.cell-sub', `24h 样本 ${t.recent_samples} 条`)),
    h('td.ct-method', h('span.ct-proto-tag.is-' + t.protocol, t.protocol.toUpperCase()), h('span.proto-tag' + (isIpv6Task(t) ? '.v6-on' : '.v4-on'), isIpv6Task(t) ? 'IPv6' : 'IPv4')),
    h('td', h('span.ct-target-code', taskAddress(t))),
    h('td', h('span', `${t.interval_sec} 秒`)),
    h('td', h('span.ct-node-count', `${names.length} 台`), h('span.ct-node-preview', names.join('、') || '未分配机器'),
      shownOn.length > 0 && h('span.ct-ov-tag', { title: '概览默认展示机器：' + shownOn.map(n => n.name).join('、') }, `★ 概览展示 · ${shownOn.length} 台`)),
    h('td', h('div.row-actions',
      h('button.btn.small', { click: () => openCustomTaskDialog(t) }, '编辑'),
      h('button.btn.small', { click: () => changeTask(t, { ...t, enabled: !t.enabled }, t.enabled ? '任务已停用。' : '任务已启用。') }, t.enabled ? '停用' : '启用'),
      h('button.btn.small.danger-link' + (isArmed(key) ? '.is-confirming' : ''), { click: () => armOrRun(key, renderCustomTasks, () => changeTask(t, null, '延迟任务已删除。')) },
        isArmed(key) ? '确认删除？历史数据会一起清除' : '删除'))));
}
// Shows the changed task, or its absence, before the server confirms it.
async function changeTask(t, changed, message) {
  const show = task => {
    ui.targets = ui.targets.filter(x => x.id !== t.id).concat(task || []);
    renderTargets();
    writeAdminSnap('targets', ui.targets);
  };
  show(changed);
  tell(message);
  try {
    await api(`/api/admin/targets/${t.id}/${changed ? 'edit' : 'delete'}`, { body: changed ? { enabled: changed.enabled } : {} });
    if (!changed) loadNodes().catch(() => {});
  } catch (err) {
    if (err.silent) return;
    show(t);
    tell(`没有保存成功，已恢复原状：${err.message}`, true);
  }
}

// ── 按机器 ──
function showTaskMachines(tasks) {
  const isEmpty = !ui.nodes.length || !tasks.length;
  $('ct-node-toolbar').hidden = isEmpty;
  empty($('custom-node-empty'), !ui.nodes.length ? '还没有机器，先在「机器」页点「新增机器」。'
    : tasks.length ? '' : noTasks('先点击右上角「＋ 新增任务」创建自定义延迟目标，即可在此按机器快速分配。'));
  if (isEmpty) return $('custom-node-list').replaceChildren();
  const isBound = n => tasks.some(t => t.node_ids.includes(n.id));
  const filters = { all: () => true, bound: isBound, unbound: n => !isBound(n), ov: n => n.overview_latency.mode === 'custom' };
  for (const el of document.querySelectorAll('[data-ct-ncount]')) el.textContent = ui.nodes.filter(filters[el.dataset.ctNcount]).length;
  markPicked('ct-nfilter', ui.ctNodeFilter);
  const query = val('ct-node-search').toLowerCase();
  const nodes = ui.nodes.filter(n => filters[ui.ctNodeFilter](n) && [n.name, n.location, n.group_name, n.provider].join(' ').toLowerCase().includes(query));
  $('ct-node-shown').textContent = `显示 ${nodes.length} / ${ui.nodes.length} 台`;
  $('custom-node-list').replaceChildren(
    h('div.ct-nrow-cols', { 'aria-hidden': true }, h('span', '机器'), h('span', '已绑定任务'), h('span', '概览延迟卡默认'), h('span')),
    ...nodes.length ? nodes.map(n => taskMachineRow(n, tasks)) : [h('div.ct-node-none', '没有匹配的机器，换个关键词或筛选条件试试。')]);
}
const taskNames = tasks => tasks.map(t => t.name).join('、');
function taskMachineRow(n, tasks) {
  const isOpen = ui.ctNodeExpanded === n.id, bound = tasks.filter(t => t.node_ids.includes(n.id));
  const isCustom = n.overview_latency.mode === 'custom', pinned = n.overview_latency.target_ids.map(id => bound.find(t => t.id === id)).filter(Boolean);
  const shown = pinned.length ? taskNames(bound.filter(t => pinned.includes(t))) : `全部自定义 (${bound.length})`;
  const toggle = () => { ui.ctNodeExpanded = isOpen ? null : n.id; renderCustomTasks(); };
  return h('div.ct-nrow' + (isOpen ? '.is-open' : ''), { 'data-ct-node': n.id },
    h('div.ct-nrow-bar', { click: toggle },
      h('div.ct-nrow-meta', buildFlagElement(n), h('strong.ct-nrow-name', { title: n.name }, n.name), h('i.ct-nrow-dot.is-' + n.status, { title: statusNames.get(n.status) })),
      h('div.ct-nrow-tags', { title: bound.length ? taskNames(bound) : null },
        !bound.length && h('span.ct-nrow-none', '未绑定'),
        bound.slice(0, 3).map(t => h('span.ct-mini-tag' + (t.enabled ? '' : '.is-dim'), t.name)),
        bound.length > 3 && h('span.ct-mini-more', { title: taskNames(bound.slice(3)) }, `+${bound.length - 3}`)),
      h('div.ct-nrow-ov', isCustom ? h('span.ct-ov-sum.is-custom', { title: shown }, '★ ' + shown) : h('span.ct-ov-sum', '国内三网')),
      h('button.btn.small.ct-nrow-btn', { 'aria-expanded': isOpen }, isOpen ? '收起' : '配置', h('i.panel-chevron'))),
    isOpen && taskMachineDetail(n, tasks, bound, isCustom, pinned));
}
function taskMachineDetail(n, tasks, bound, isCustom, pinned) {
  const save = (path, body, message) => e => busy(e.currentTarget, async () => {
    await api(`/api/admin/nodes/${n.id}/${path}`, { body });
    await Promise.all([loadNodes(), loadLatencyTargets()]);
    tell(message);
  });
  const without = (list, t) => list.filter(x => x !== t);
  const ids = list => list.map(t => t.id);
  const bindChip = t => {
    const on = bound.includes(t);
    return h('button.ct-chip' + (on ? '.on' : '') + (t.enabled ? '' : '.is-dim'), {
      'aria-pressed': on, click: save('custom-targets', { target_ids: ids(on ? without(bound, t) : [...bound, t]) }, `已更新「${n.name}」的自定义延迟任务。`),
    }, h('span', t.name), h('small', ' ' + t.protocol.toUpperCase()));
  };
  const overviewChip = (label, on, attrs, mode, shown, name = taskNames(shown)) => h('button.ct-ov-chip' + (on ? '.on' : ''), {
    ...attrs, 'aria-pressed': on, click: save('overview-latency', { mode, target_ids: ids(shown) }, `已将「${n.name}」概览延迟卡默认展示设为：${name}。`),
  }, label);
  const cnChip = (label, on, attrs) => overviewChip(label, on, attrs, 'cn', [], '国内三网');
  const taskChip = t => {
    const on = isCustom && pinned.includes(t), attrs = { 'data-ct-ov-target': `${n.id}:${t.id}` }, label = (on ? '★ ' : '') + t.name;
    const next = on ? without(pinned, t) : isCustom ? [...pinned, t].slice(0, 6) : [t];
    return next.length ? overviewChip(label, on, attrs, 'custom', next, taskNames(bound.filter(x => next.includes(x)))) : cnChip(label, on, attrs);
  };
  return h('div.ct-node-right.ct-nrow-body',
    h('div.ct-node-sec', h('div.ct-node-sec-label', '探测目标（点击启用 / 取消）'),
      h('div.ct-node-tasks', tasks.filter(t => bound.includes(t) || !isIpv6Task(t) || !lacksIpv6(n)).map(bindChip))),
    h('div.ct-node-sec.ct-node-ov', h('div.ct-node-sec-label', '概览页延迟卡默认展示', h('small', '（对公开前台所有访客生效，支持多选最多 6 项）')),
      h('div.ct-node-tasks',
        cnChip('国内三网（默认）', !isCustom, { 'data-ct-ov-cn': n.id }),
        bound.length ? overviewChip(`全部已绑自定义 (${bound.length})`, isCustom && !pinned.length, { 'data-ct-ov-all': n.id }, 'custom', [], '全部已绑自定义任务')
          : h('span.muted.tiny', '先在上方勾选自定义目标，即可设为概览默认展示'),
        bound.map(taskChip))));
}
$('ct-node-search').addEventListener('input', renderCustomTasks);
onPick('ct-nfilter', filter => { ui.ctNodeFilter = filter; renderCustomTasks(); });
onPick('ct-view', view => {
  ui.customTaskView = view;
  if (collapsedPanels.custom_latency) collapsePanel('custom_latency', false);
  renderCustomTasks();
});

// ── 排序 ──
async function whileSorting(run) {
  if (ui.ctSorting) return;
  ui.ctSorting = $('ct-auto-group-btn').disabled = true;
  try { await run(); } catch (err) {
    if (err.silent) return;
    await loadLatencyTargets().catch(report);
    report(err);
  } finally { ui.ctSorting = $('ct-auto-group-btn').disabled = false; }
}
const taskIds = () => customTasks().map(t => t.id);
function rankTasks(rank) {
  for (const t of ui.targets) if (rank.has(t.id)) t.sort_order = rank.get(t.id);
  renderCustomTasks();
}
const saveTaskOrder = ids => whileSorting(async () => {
  const before = new Map(customTasks().map(t => [t.id, t.sort_order]));
  const run = ++ui.targetRun; // Discard reads started before this optimistic update.
  rankTasks(new Map(ids.map((id, i) => [id, i + 1])));
  let order;
  try { ({ order } = await api('/api/admin/targets/reorder', { body: { target_ids: ids } })); }
  catch (err) { rankTasks(before); throw err; }
  if (run !== ui.targetRun || String(order) !== String(ids)) await loadLatencyTargets();
  else writeAdminSnap('targets', ui.targets);
  tell('延迟任务排序已保存并同步至前台。');
});
sortByHand('custom-task-rows', 'ct', (id, other, after) => {
  const ids = taskIds(), moved = movedBeside(ids, id, other, after);
  if (String(moved) !== String(ids)) saveTaskOrder(moved);
});
$('ct-auto-group-btn').addEventListener('click', () => whileSorting(async () => {
  const before = taskIds();
  await api('/api/admin/targets/reorder', { body: { mode: 'auto_group' } });
  await Promise.all([loadLatencyTargets(), loadNodes()]);
  tell('已按 IPv4 → IPv6 自动归组', false, { label: '撤销', onClick() {
    const live = taskIds();
    saveTaskOrder(before.filter(id => live.includes(id)));
  } });
}));

// ── 新增 / 编辑任务 ──
const ipv6Marker = /(?:^|[-_.\s\u4e00-\u9fff])(?:ipv6|v6)(?:$|[-_.\s])/i;
// What the form measures over, as far as the address and the name tell; a domain without a hint keeps the family it was measured with.
function dialogNeedsIpv6() {
  const target = val('ct-target'), host = target.replace(/:\d+$/, '');
  if (!target) return false;
  if (target.startsWith('[') || target.split(':').length > 2) return true;
  if (/^\d{1,3}(?:\.\d{1,3}){3}$/.test(host) || /(?:^|[-_.])(?:ipv4|v4)(?:$|[-_.])/i.test(host)) return false;
  const edited = ui.targets.find(t => t.id === ui.editingCustomTask);
  return ipv6Marker.test(host) || ipv6Marker.test(val('ct-name')) || Boolean(edited && isIpv6Task(edited) && host.toLowerCase() === edited.host.toLowerCase());
}
const taskMachines = () => dialogNeedsIpv6() ? ui.nodes.filter(n => !lacksIpv6(n)) : ui.nodes;
function showTaskMachineChips() {
  const nodes = taskMachines(), picked = ui.customTaskSelectedNodes, hidden = ui.nodes.length - nodes.length;
  if (dialogNeedsIpv6()) dropUnknown(picked, nodes);
  showMachineChips('ct-node-chips', 'ct', picked, n => { flip(picked, n.id); showTaskMachineChips(); },
    { nodes, emptyText: hidden ? '暂无具备公网 IPv6 出口的机器。' : '还没有机器，先在「机器」页点「新增机器」。' });
  $('ct-nodes-count').textContent = `（已选 ${picked.size} / ${nodes.length}${hidden ? ` · 已自动隐藏 ${hidden} 台无 IPv6 机器` : ''}）`;
}
onPick('ct-pick', which => {
  ui.customTaskSelectedNodes = machineIds(which, taskMachines());
  showTaskMachineChips();
});
function showProtocolHint() {
  const isPing = $('ct-protocol').value === 'icmp';
  $('ct-target-hint').textContent = isPing
    ? '直接填写公网 IPv4、IPv6 或域名，无需填写端口（如 2404:3881:100:1::1 或 1.1.1.1），测机器间延迟推荐 ICMP。'
    : '请填目标实际开放的端口，如 192.0.2.1:22 或 [2404::1]:443（端口未开放会 100% 丢包；测机器间延迟建议改用 ICMP）。';
  $('ct-target').placeholder = isPing ? '如 2404:3881:100:1::1 或 1.1.1.1' : '如 1.1.1.1:443 或 sc-chengdu-cm-v4.ip.zstaticcdn.com:443';
}
$('ct-protocol').addEventListener('change', showProtocolHint);
$('ct-target').addEventListener('input', showTaskMachineChips);
$('ct-name').addEventListener('input', showTaskMachineChips);
// The two lists that fill in the address of a machine.
for (const fam of ['v4', 'v6']) $('ct-node-quick-' + fam).addEventListener('change', e => {
  if (!e.target.value) return;
  const [, name, ip] = e.target.value.split('|');
  $('ct-protocol').value = 'icmp';
  showProtocolHint();
  $('ct-target').value = ip;
  $('ct-target-hint').textContent = fam === 'v6'
    ? `已自动选用 ICMP（Ping）测机器间 IPv6 延迟（免配端口）；如需测指定业务端口，可切换为 TCP 并填 [${ip}]:端口。`
    : '已自动选用 ICMP（Ping）测机器间延迟（免配端口）；如需测指定业务端口，可切换为 TCP 并补充 :端口。';
  if (!val('ct-name')) $('ct-name').value = fam === 'v6' ? `${name}-v6` : name;
  e.target.value = '';
  showTaskMachineChips();
  $('ct-target').focus();
});
function fillQuickMachines() {
  const endpoints = new Map(ui.nodeEndpoints.map(ep => [ep.id, ep]));
  for (const fam of ['v4', 'v6']) {
    const select = $('ct-node-quick-' + fam);
    const options = ui.nodes.map(n => ({ name: n.name, ip: endpoints.get(n.id)?.['ip' + fam] })).filter(({ ip }) => ip)
      .map(({ name, ip }) => option(`${fam}|${name}|${ip}`, `${name} (${ip})`));
    select.replaceChildren(option('', options.length ? `从已接入机器填入 IP${fam}（${options.length} 台）…` : `暂无已上报 IP${fam} 的机器`), ...options);
    select.disabled = !options.length;
  }
}
function openCustomTaskDialog(t = null) {
  ui.editingCustomTask = t && t.id;
  ui.customTaskSelectedNodes = new Set(t ? t.node_ids : []);
  $('custom-task-dialog-title').textContent = t ? `编辑延迟任务 · ${t.name}` : '新增延迟任务';
  $('custom-task-form').reset();
  empty($('custom-task-error'), '');
  fillQuickMachines();
  if (t) {
    $('ct-name').value = t.name;
    $('ct-protocol').value = t.protocol;
    $('ct-target').value = taskAddress(t);
    $('ct-interval').value = t.interval_sec;
    $('ct-enabled').checked = t.enabled;
  }
  showProtocolHint();
  showTaskMachineChips();
  // Counted among the machines that are left, as an IPv6 task drops those without IPv6.
  const picked = ui.customTaskSelectedNodes, shown = ui.nodes.filter(n => picked.has(n.id) && isOnOverview(n, t)).length;
  ui.ctOverviewInitial = !shown ? 'none' : shown === picked.size ? 'all' : 'partial';
  ui.ctOverviewTouched = false;
  $('ct-set-overview').checked = ui.ctOverviewInitial === 'all';
  $('ct-set-overview').indeterminate = ui.ctOverviewInitial === 'partial';
  empty($('ct-set-overview-note'), ui.ctOverviewInitial === 'partial' ? `（当前已在 ${shown} / ${picked.size} 台机器启用，不改动则保持原状）` : '');
  open('custom-task-dialog');
}
$('new-custom-task').addEventListener('click', () => openCustomTaskDialog());
$('ct-set-overview').addEventListener('change', () => {
  ui.ctOverviewTouched = true;
  $('ct-set-overview-note').hidden = true;
});
onSubmit('custom-task-form', 'custom-task-error', async () => {
  const { editingCustomTask: id, ctOverviewInitial: before, ctOverviewTouched: isTouched } = ui;
  const { checked, indeterminate } = $('ct-set-overview'), set_as_overview = indeterminate ? undefined : checked;
  await api(id ? `/api/admin/targets/${id}/edit` : '/api/admin/targets', { body: {
    name: val('ct-name'), category: 'custom', protocol: $('ct-protocol').value, target: val('ct-target'), interval_sec: Number($('ct-interval').value),
    node_ids: [...ui.customTaskSelectedNodes], enabled: $('ct-enabled').checked, set_as_overview,
  } });
  close('custom-task-dialog');
  await Promise.all([loadNodes(), loadLatencyTargets()]);
  const note = set_as_overview && (isTouched || before !== 'all') ? '，并已设为所选机器概览页默认展示'
    : set_as_overview === false && before !== 'none' ? '，并已取消所选机器概览页默认展示' : '';
  tell(id ? `自定义延迟任务已更新${note}。` : `自定义延迟任务已新增${note}，选中机器将在 5 秒内开始探测。`);
});
