/* 定向选机执行与定时预约 */
const TASK_KIND_META = {
  ipquality: {
    label: 'IP 质量检测',
    short: 'IP 质量',
    subtitle: '针对所选机器立即执行双栈 IP 质量检测，或预约在特定时间点自动执行一次。'
  },
  speedtest: {
    label: '单线程测速',
    short: '单线程测速',
    subtitle: '针对所选机器按当前已保存的测速点立即跑一次单线程测速，或预约在晚高峰等时间点执行。'
  },
  route: {
    label: '路由追踪',
    short: '路由追踪',
    subtitle: '针对所选机器按当前已保存的追踪省份与协议立即执行回程与去程路由追踪，或预约在指定时间点自动追踪。'
  },
  block: {
    label: 'IP 封锁检测',
    short: '封锁检测',
    subtitle: '针对所选机器立即对国内测试点执行双栈 ICMP + TCP 封锁探测，或预约在指定时间点自动检测。'
  }
};
const taskDialogState = { kind: 'speedtest', mode: 'now', selected: new Set(), search: '' };
function scopeSummary(opts) {
  const o = opts || {};
  const regions = Array.isArray(o.regions) && o.regions.length ? (o.regions.length > 4 ? `${o.regions.slice(0, 4).join('·')} 等 ${o.regions.length} 省` : o.regions.join('·')) : '已保存范围';
  const carriers = Array.isArray(o.carriers) && o.carriers.length ? o.carriers.join('/') : '三网';
  const proto = Array.isArray(o.protocols) && o.protocols.length === 1 ? ` · 仅 ${o.protocols[0].toUpperCase()}` : '';
  return (Array.isArray(o.regions) && o.regions.length) || (Array.isArray(o.carriers) && o.carriers.length) || proto
    ? `${regions} · ${carriers}${proto}`
    : '当前面板配置';
}

function pad2(n) { return String(n).padStart(2, '0'); }
function formatLocalDateInput(d) {
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
}
function formatLocalTimeInput(d) {
  return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}
function setTaskScheduleDateObj(d) {
  if ($('task-run-date')) $('task-run-date').value = formatLocalDateInput(d);
  if ($('task-run-time')) $('task-run-time').value = formatLocalTimeInput(d);
  updateTaskSchedulePreview();
}
function parseScheduledEpoch() {
  const ds = $('task-run-date')?.value || '';
  const ts = $('task-run-time')?.value || '';
  if (!/^\d{4}-\d{2}-\d{2}$/.test(ds) || !/^\d{2}:\d{2}/.test(ts)) return null;
  const [y, mo, da] = ds.split('-').map(Number);
  const [hh, mm] = ts.split(':').map(Number);
  const dt = new Date(y, mo - 1, da, hh, mm, 0, 0);
  if (!Number.isFinite(dt.getTime())) return null;
  return Math.floor(dt.getTime() / 1000);
}
function formatRelativeDelta(sec) {
  if (sec <= 0) return '即将执行';
  if (sec < 60) return '不到 1 分钟后';
  const mins = Math.round(sec / 60);
  if (mins < 60) return `约 ${mins} 分钟后`;
  const hrs = Math.floor(mins / 60);
  const remMin = mins % 60;
  if (hrs < 24) return remMin ? `约 ${hrs} 小时 ${remMin} 分钟后` : `约 ${hrs} 小时后`;
  const days = Math.floor(hrs / 24);
  const remHr = hrs % 24;
  return remHr ? `约 ${days} 天 ${remHr} 小时后` : `约 ${days} 天后`;
}
function taskStatusInfo(t) {
  const nowSec = Math.floor(Date.now() / 1000);
  if (t.status === 'pending') {
    if (t.run_at <= nowSec) return { label: '已到点 · 等待上线', cls: 'is-waiting', rel: '30 分钟内节点上线将自动补发' };
    return { label: '待执行', cls: 'is-pending', rel: formatRelativeDelta(t.run_at - nowSec) };
  }
  if (t.status === 'dispatched') {
    const dt = t.dispatched_at ? new Date(t.dispatched_at * 1000).toLocaleTimeString('zh-CN', { hour12: false }) : '';
    return { label: '已下发执行', cls: 'is-dispatched', rel: dt ? `已于 ${dt} 下发至 Agent` : '已由 Agent 签收执行' };
  }
  if (t.status === 'cancelled') return { label: '已取消', cls: 'is-cancelled', rel: '管理员已取消' };
  return { label: '已过期', cls: 'is-expired', rel: '到点后 30 分钟内节点持续离线' };
}
function buildScheduledRow(t, compact = false) {
  const row = make('div', undefined, 'sched-row' + (t.status !== 'pending' ? ' is-dim' : ''));
  row.dataset.schedTaskId = String(t.id);
  const left = make('div', undefined, 'sched-row-left');
  const meta = TASK_KIND_META[t.kind] || { short: t.kind, label: t.kind };
  if (!compact) {
    left.append(make('span', meta.short, 'sched-kind-tag is-' + t.kind));
  }
  const nodeChip = make('span', undefined, 'sched-node-chip');
  const liveNode = nodeById(t.node_id) || { name: t.node_name, location: t.node_location, group_name: t.node_group, geo: t.node_geo };
  nodeChip.append(buildFlagElement(liveNode), make('span', text(t.node_name) || `#${t.node_id}`, 'sched-node-name'));
  left.append(nodeChip);
  const st = taskStatusInfo(t);
  const timeCol = make('span', undefined, 'sched-time-col');
  timeCol.append(make('strong', time(t.run_at)), make('span', st.rel, 'sched-time-rel'));
  left.append(timeCol);
  if (t.kind === 'route') {
    const sc = make('span', scopeSummary(t.options), 'sched-scope');
    sc.title = '追踪范围：' + scopeSummary(t.options);
    left.append(sc);
  }

  const right = make('div', undefined, 'sched-row-right');
  right.append(make('span', st.label, 'sched-st ' + st.cls));
  const actBtn = make('button', t.status === 'pending' ? '取消' : '移除', 'btn small' + (t.status === 'pending' ? ' danger-link' : ''));
  actBtn.type = 'button';
  actBtn.dataset.schedAction = t.status === 'pending' ? 'cancel' : 'delete';
  actBtn.dataset.schedId = String(t.id);
  actBtn.addEventListener('click', () => busy(actBtn, async () => {
    const action = t.status === 'pending' ? 'cancel' : 'delete';
    await api(`/api/admin/scheduled-tasks/${t.id}/${action}`, { body: {} });
    await loadScheduledTasks();
    tell(action === 'cancel' ? '已取消该预约任务。' : '已移除预约记录。');
  }));
  right.append(actBtn);
  row.append(left, right);
  return row;
}
function applyScheduledTasksData(res) {
  ui.scheduledTasks = Array.isArray(res?.tasks) ? res.tasks : [];
  const counts = res?.pending_counts || {};
  ui.pendingCounts = {
    ipquality: Number(counts.ipquality) || 0,
    speedtest: Number(counts.speedtest) || 0,
    route: Number(counts.route) || 0,
    block: Number(counts.block) || 0
  };
  renderScheduledQueues();
}
function renderScheduledQueues() {
  for (const k of ['ipquality', 'speedtest', 'route', 'block']) {
    const badgeEl = $('sched-badge-' + k);
    const cnt = ui.pendingCounts[k] || 0;
    if (badgeEl) {
      badgeEl.textContent = String(cnt);
      badgeEl.hidden = cnt <= 0;
    }
  }
  const panel = $('sched-queue-panel');
  const listEl = $('sched-queue-list');
  const sumEl = $('sched-queue-summary');
  if (panel && listEl) {
    const pendingList = ui.scheduledTasks.filter(t => t.status === 'pending');
    const recentList = ui.scheduledTasks.filter(t => t.status !== 'pending').slice(0, 8);
    const combined = [...pendingList, ...recentList];
    panel.hidden = combined.length === 0;
    listEl.replaceChildren();
    if (combined.length) {
      const frag = document.createDocumentFragment();
      for (const t of combined) frag.append(buildScheduledRow(t, false));
      listEl.append(frag);
      if (sumEl) {
        sumEl.textContent = pendingList.length
          ? `当前 ${pendingList.length} 条待执行预约（近期记录 ${recentList.length} 条）· 到点后目标节点 5 秒内自动触发。`
          : `近期共 ${recentList.length} 条定向预约记录，当前无排队中的待执行任务。`;
      }
    }
  }
  renderTaskDialogQueue();
}
function renderTaskDialogQueue() {
  const sec = $('task-dialog-queue-sec');
  const box = $('task-dialog-queue');
  const cntEl = $('task-dialog-queue-count');
  if (!sec || !box) return;
  const items = ui.scheduledTasks.filter(t => t.status === 'pending' && t.kind === taskDialogState.kind);
  sec.hidden = items.length === 0;
  if (cntEl) cntEl.textContent = `${items.length} 条`;
  box.replaceChildren();
  if (!items.length) return;
  const frag = document.createDocumentFragment();
  for (const t of items) frag.append(buildScheduledRow(t, true));
  box.append(frag);
}
async function loadScheduledTasks() {
  const res = await api('/api/admin/scheduled-tasks');
  applyScheduledTasksData(res);
  return res;
}
function updateTaskSchedulePreview() {
  const preview = $('task-schedule-preview');
  const submit = $('task-run-submit');
  const selCount = taskDialogState.selected.size;
  const meta = TASK_KIND_META[taskDialogState.kind] || TASK_KIND_META.speedtest;
  const countEl = $('task-node-selected-count');
  const connectedTotal = ui.nodes.filter(n => n.connected).length;
  if (countEl) countEl.textContent = `已选 ${selCount} / ${connectedTotal} 台`;

  if (taskDialogState.mode === 'now') {
    if (submit) {
      submit.textContent = selCount ? `立即执行${meta.short}（${selCount} 台）` : `立即执行${meta.short}`;
      submit.disabled = selCount === 0;
    }
    if ($('task-foot-hint')) $('task-foot-hint').textContent = '仅向已选机器下发指令，不影响全局定时周期。';
    return;
  }
  const ep = parseScheduledEpoch();
  const nowSec = Math.floor(Date.now() / 1000);
  let valid = false;
  if (!preview) return;
  if (!ep) {
    preview.textContent = '请选择有效的计划执行日期与时间。';
    preview.classList.add('is-invalid');
  } else if (ep < nowSec - 30) {
    preview.textContent = '所选时间早于当前时间，请选择未来的时间点。';
    preview.classList.add('is-invalid');
  } else if (ep > nowSec + 30 * 86400) {
    preview.textContent = '定时预约最多支持未来 30 天内，请缩短预约跨度。';
    preview.classList.add('is-invalid');
  } else {
    valid = true;
    preview.classList.remove('is-invalid');
    const rel = formatRelativeDelta(ep - nowSec);
    const who = selCount === 1
      ? `「${nodeById([...taskDialogState.selected][0])?.name || '已选机器'}」`
      : (selCount > 1 ? `已选 ${selCount} 台机器` : '所选机器');
    preview.textContent = `将于 ${time(ep)}（${rel}）自动向 ${who} 下发${meta.label}。若届时节点短暂离线，30 分钟内上线仍会自动补跑。`;
  }
  if (submit) {
    submit.textContent = selCount ? `创建预约（${selCount} 台）` : '创建定时预约';
    submit.disabled = selCount === 0 || !valid;
  }
  if ($('task-foot-hint')) $('task-foot-hint').textContent = '预约持久化保存于管理站数据库，服务重启不丢失，随时可取消。';
}
function renderTaskNodeGrid() {
  const grid = $('task-node-grid');
  const emptyEl = $('task-node-empty');
  const searchWrap = $('task-node-search-wrap');
  if (!grid || !emptyEl) return;
  if (searchWrap) searchWrap.hidden = ui.nodes.length <= 4;
  const q = text(taskDialogState.search).toLowerCase();
  const sorted = [...ui.nodes].sort((a, b) => {
    const score = n => (n.status === 'online' ? 0 : n.connected ? 1 : 2);
    return score(a) - score(b) || b.id - a.id;
  });
  const filtered = sorted.filter(n => !q || [n.name, n.location, n.group_name, n.provider].join(' ').toLowerCase().includes(q));
  grid.replaceChildren();
  if (!filtered.length) {
    empty(emptyEl, ui.nodes.length ? '当前筛选词未匹配到节点。' : '尚未接入任何机器，请先新增节点。');
    updateTaskSchedulePreview();
    return;
  }
  empty(emptyEl, '');
  const frag = document.createDocumentFragment();
  for (const n of filtered) {
    const selected = taskDialogState.selected.has(n.id);
    const card = make('button', undefined, 'task-node-card' + (selected ? ' is-selected' : ''));
    card.type = 'button';
    card.dataset.taskNodeId = String(n.id);
    card.setAttribute('aria-pressed', String(selected));
    card.disabled = !n.connected;
    if (!n.connected) card.title = '该节点尚未接入 Agent，无法执行检测';
    const chk = make('span', '✓', 'task-node-check');
    chk.setAttribute('aria-hidden', 'true');
    const info = make('span', undefined, 'task-node-info');
    const top = make('span', undefined, 'task-node-top');
    const dotCls = n.status === 'online' ? '' : (n.status === 'offline' ? ' is-offline' : ' is-pending');
    top.append(make('span', n.name, 'task-node-title'), make('i', '', 'task-node-dot' + dotCls));
    const subParts = [
      statusNames.get(n.status) || '未接入',
      text(n.group_name) || resolveCountryCode(n),
      text(n.location)
    ].filter(Boolean);
    info.append(top, make('span', n.connected ? subParts.join(' · ') : '未接入 Agent', 'task-node-sub'));
    card.append(chk, buildFlagElement(n), info);
    card.addEventListener('click', () => {
      if (!n.connected) return;
      if (taskDialogState.selected.has(n.id)) taskDialogState.selected.delete(n.id);
      else taskDialogState.selected.add(n.id);
      renderTaskNodeGrid();
    });
    frag.append(card);
  }
  grid.append(frag);
  updateTaskSchedulePreview();
}
function applyTaskDialogView() {
  const meta = TASK_KIND_META[taskDialogState.kind] || TASK_KIND_META.speedtest;
  if ($('task-run-title')) $('task-run-title').textContent = `${meta.label} · 选机执行与定时预约`;
  if ($('task-run-subtitle')) $('task-run-subtitle').textContent = meta.subtitle;
  document.querySelectorAll('[data-task-kind]').forEach(btn => {
    const on = btn.dataset.taskKind === taskDialogState.kind;
    btn.classList.toggle('on', on);
    btn.setAttribute('aria-selected', String(on));
  });
  document.querySelectorAll('[data-task-mode]').forEach(btn => {
    const on = btn.dataset.taskMode === taskDialogState.mode;
    btn.classList.toggle('on', on);
    btn.setAttribute('aria-checked', String(on));
  });
  if ($('task-schedule-box')) $('task-schedule-box').hidden = taskDialogState.mode !== 'schedule';
  renderTaskDialogQueue();
  updateTaskSchedulePreview();
}
async function openTaskRunDialog(kind = 'speedtest', opts = {}) {
  const { preselectNodeId = null, mode = 'now' } = opts;
  if (!ui.loaded) {
    try { await loadNodes(); } catch (err) { report(err); return; }
  }
  if (kind === 'route' && !routeCfgState.loaded) {
    try {
      const rc = await api('/api/admin/route/config');
      if (rc && rc.config) applyRouteConfigData(rc);
    } catch { /* fallback defaults */ }
  }
  taskDialogState.kind = TASK_KIND_META[kind] ? kind : 'speedtest';
  taskDialogState.mode = mode === 'schedule' ? 'schedule' : 'now';
  taskDialogState.search = '';
  if ($('task-node-search')) $('task-node-search').value = '';
  taskDialogState.selected = new Set();
  const connected = ui.nodes.filter(n => n.connected);
  if (integer(preselectNodeId) && connected.some(n => n.id === preselectNodeId)) {
    taskDialogState.selected.add(preselectNodeId);
  } else if (connected.length === 1) {
    taskDialogState.selected.add(connected[0].id);
  }
  const defTime = new Date(Date.now() + 30 * 60 * 1000);
  defTime.setSeconds(0, 0);
  setTaskScheduleDateObj(defTime);
  empty($('task-run-error'), '');
  applyTaskDialogView();
  renderTaskNodeGrid();
  open('task-run-dialog');
  loadScheduledTasks().catch(() => {});
}

document.querySelectorAll('[data-open-task-run]').forEach(btn => btn.addEventListener('click', () => {
  openTaskRunDialog(btn.dataset.openTaskRun || 'speedtest', { mode: 'now' });
}));
$('sched-queue-add')?.addEventListener('click', () => openTaskRunDialog('speedtest', { mode: 'schedule' }));
$('sched-queue-refresh')?.addEventListener('click', e => busy(e.currentTarget, async () => {
  await loadScheduledTasks();
  tell('定时预约状态已刷新。');
}));
document.querySelectorAll('[data-task-kind]').forEach(btn => btn.addEventListener('click', () => {
  const k = btn.dataset.taskKind;
  if (!TASK_KIND_META[k]) return;
  taskDialogState.kind = k;
  empty($('task-run-error'), '');
  applyTaskDialogView();
  if (k === 'route' && !routeCfgState.loaded) {
    api('/api/admin/route/config').then(rc => { if (rc && rc.config) applyRouteConfigData(rc); }).catch(() => {});
  }
}));
document.querySelectorAll('[data-task-mode]').forEach(btn => btn.addEventListener('click', () => {
  taskDialogState.mode = btn.dataset.taskMode === 'schedule' ? 'schedule' : 'now';
  empty($('task-run-error'), '');
  applyTaskDialogView();
}));
document.querySelectorAll('[data-task-pick]').forEach(btn => btn.addEventListener('click', () => {
  const act = btn.dataset.taskPick;
  if (act === 'clear') {
    taskDialogState.selected.clear();
  } else if (act === 'online') {
    taskDialogState.selected = new Set(ui.nodes.filter(n => n.connected && n.status === 'online').map(n => n.id));
  } else if (act === 'all') {
    taskDialogState.selected = new Set(ui.nodes.filter(n => n.connected).map(n => n.id));
  }
  renderTaskNodeGrid();
}));
$('task-node-search')?.addEventListener('input', e => {
  taskDialogState.search = e.target.value || '';
  renderTaskNodeGrid();
});
$('task-run-date')?.addEventListener('change', updateTaskSchedulePreview);
$('task-run-time')?.addEventListener('change', updateTaskSchedulePreview);
$('task-run-date')?.addEventListener('input', updateTaskSchedulePreview);
$('task-run-time')?.addEventListener('input', updateTaskSchedulePreview);
document.querySelectorAll('[data-task-preset]').forEach(btn => btn.addEventListener('click', () => {
  const spec = btn.dataset.taskPreset || '';
  const now = new Date();
  if (spec.startsWith('rel:')) {
    const mins = Number(spec.slice(4));
    if (Number.isFinite(mins) && mins > 0) {
      const target = new Date(now.getTime() + mins * 60 * 1000);
      target.setSeconds(0, 0);
      setTaskScheduleDateObj(target);
    }
  } else if (spec.startsWith('clock:')) {
    const [hh, mm] = spec.slice(6).split(':').map(Number);
    if (Number.isFinite(hh) && Number.isFinite(mm)) {
      const target = new Date(now.getFullYear(), now.getMonth(), now.getDate(), hh, mm, 0, 0);
      if (target.getTime() <= now.getTime() + 60 * 1000) target.setDate(target.getDate() + 1);
      setTaskScheduleDateObj(target);
    }
  }
}));
$('task-run-submit')?.addEventListener('click', e => {
  const btn = e.currentTarget;
  busy(btn, async () => {
    empty($('task-run-error'), '');
    const nodeIds = [...taskDialogState.selected];
    if (!nodeIds.length) {
      empty($('task-run-error'), '请至少选择 1 台目标机器。');
      return;
    }
    const kind = taskDialogState.kind;
    if (kind === 'route' && routeCfgState.loaded && routeCfgState.selectedTargets.size === 0) {
      empty($('task-run-error'), '当前未勾选任何追踪省份运营商，请先在「回程与去程路由追踪配置」中勾选并保存。');
      return;
    }
    const meta = TASK_KIND_META[kind] || TASK_KIND_META.speedtest;
    try {
      if (taskDialogState.mode === 'now') {
        const reqBody = { kind, node_ids: nodeIds };
        const res = await api('/api/admin/tasks/run', { body: reqBody });
        close('task-run-dialog');
        const names = nodeIds.map(id => nodeById(id)?.name || `#${id}`);
        const who = names.length <= 2 ? `「${names.join('、')}」` : `${res.triggered || nodeIds.length} 台机器`;
        tell(`已向 ${who} 下发立即${meta.label}指令，Agent 将在 5 秒内开始执行。`);
        if (kind === 'block') scheduleBlockPostPoll();
      } else {
        const runAt = parseScheduledEpoch();
        if (!runAt) {
          empty($('task-run-error'), '请选择有效的计划执行日期与时间。');
          return;
        }
        const reqBody = { kind, node_ids: nodeIds, run_at: runAt };
        const res = await api('/api/admin/scheduled-tasks', { body: reqBody });
        await loadScheduledTasks();
        const names = nodeIds.map(id => nodeById(id)?.name || `#${id}`);
        const who = names.length <= 2 ? `「${names.join('、')}」` : `${nodeIds.length} 台机器`;
        const actionVerb = (res.updated && !res.created) ? '已更新定时预约' : '已创建定时预约';
        tell(`${actionVerb}：将于 ${time(runAt)} 对 ${who} 执行${meta.label}。`);
      }
    } catch (err) {
      if (!err.silent) {
        if ($('task-run-dialog').open) empty($('task-run-error'), err.message);
        else report(err);
      }
    }
  }).finally(() => updateTaskSchedulePreview());
});
