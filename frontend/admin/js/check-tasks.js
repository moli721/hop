/* 对选中的机器测一次，或预约一个时间 */
const TASK_KINDS = {
  ipquality: { label: 'IP 质量检测', short: 'IP 质量', subtitle: '针对所选机器立即执行双栈 IP 质量检测，或预约在特定时间点自动执行一次。' },
  speedtest: { label: '单线程测速', short: '单线程测速', subtitle: '针对所选机器按当前已保存的测速点立即跑一次单线程测速，或预约在晚高峰等时间点执行。' },
  route: { label: '路由追踪', short: '路由追踪', subtitle: '针对所选机器按当前已保存的追踪省份与协议立即执行回程与去程路由追踪，或预约在指定时间点自动追踪。' },
  block: { label: 'IP 封锁检测', short: '封锁检测', subtitle: '针对所选机器立即对国内测试点执行双栈 ICMP + TCP 封锁探测，或预约在指定时间点自动检测。' },
};
const nowSeconds = () => Math.floor(Date.now() / 1000);
function fromNow(seconds) {
  if (seconds <= 0) return '即将执行';
  if (seconds < 60) return '不到 1 分钟后';
  const minutes = Math.round(seconds / 60), hours = Math.floor(minutes / 60), days = Math.floor(hours / 24);
  if (!hours) return `约 ${minutes} 分钟后`;
  const [whole, rest] = days ? [`${days} 天`, hours % 24 && ` ${hours % 24} 小时`] : [`${hours} 小时`, minutes % 60 && ` ${minutes % 60} 分钟`];
  return `约 ${whole}${rest || ''}后`;
}
// The label of a scheduled task, its class, and the line under its time.
function taskState({ status, run_at, dispatched_at }) {
  const left = run_at - nowSeconds();
  if (status === 'pending') return left > 0 ? ['待执行', 'is-pending', fromNow(left)] : ['已到点 · 等待上线', 'is-waiting', '30 分钟内节点上线将自动补发'];
  if (status === 'dispatched') return ['已下发执行', 'is-dispatched', `已于 ${new Date(dispatched_at * 1000).toLocaleTimeString('zh-CN', { hour12: false })} 下发至 Agent`];
  return status === 'cancelled' ? ['已取消', 'is-cancelled', '管理员已取消'] : ['已过期', 'is-expired', '到点后 30 分钟内节点持续离线'];
}
// The range of a trace; a task made here follows the saved settings, one made through MCP can carry its own.
function traceRange({ regions = [], carriers = [], protocols = [] }) {
  if (!regions.length && !carriers.length && !protocols.length) return '当前面板配置';
  const provinces = regions.length > 4 ? `${regions.slice(0, 4).join('·')} 等 ${regions.length} 省` : regions.join('·') || '已保存范围';
  return `${provinces} · ${carriers.join('/') || '三网'}${protocols.length ? ` · 仅 ${protocols[0].toUpperCase()}` : ''}`;
}
function scheduledRow(t, showKind) {
  const isPending = t.status === 'pending', [label, tone, hint] = taskState(t), range = t.kind === 'route' && traceRange(t.options);
  const [action, verb, done] = isPending ? ['cancel', '取消', '已取消该预约任务。'] : ['delete', '移除', '已移除预约记录。'];
  return h('div.sched-row' + (isPending ? '' : '.is-dim'), { 'data-sched-task-id': t.id },
    h('div.sched-row-left',
      showKind && h('span.sched-kind-tag.is-' + t.kind, TASK_KINDS[t.kind].short),
      h('span.sched-node-chip', buildFlagElement({ location: t.node_location, group_name: t.node_group, geo: t.node_geo }), h('span.sched-node-name', t.node_name)),
      h('span.sched-time-col', h('strong', time(t.run_at)), h('span.sched-time-rel', hint)),
      range && h('span.sched-scope', { title: '追踪范围：' + range }, range)),
    h('div.sched-row-right', h('span.sched-st.' + tone, label),
      h('button.btn.small' + (isPending ? '.danger-link' : ''), { 'data-sched-action': action, 'data-sched-id': t.id, click: e => busy(e.currentTarget, async () => {
        await api(`/api/admin/scheduled-tasks/${t.id}/${action}`, { body: {} });
        await loadScheduledTasks();
        tell(done);
      }) }, verb)));
}
const pendingTasks = () => ui.scheduledTasks.filter(t => t.status === 'pending');
function showScheduledTasks({ tasks, pending_counts }) {
  ui.scheduledTasks = tasks;
  for (const [kind, count] of Object.entries(pending_counts)) {
    $('sched-badge-' + kind).textContent = count;
    $('sched-badge-' + kind).hidden = !count;
  }
  const pending = pendingTasks(), recent = tasks.filter(t => t.status !== 'pending').slice(0, 8);
  $('sched-queue-panel').hidden = !pending.length && !recent.length;
  $('sched-queue-list').replaceChildren(...[...pending, ...recent].map(t => scheduledRow(t, true)));
  $('sched-queue-summary').textContent = pending.length
    ? `当前 ${pending.length} 条待执行预约（近期记录 ${recent.length} 条）· 到点后目标节点 5 秒内自动触发。`
    : `近期共 ${recent.length} 条定向预约记录，当前无排队中的待执行任务。`;
  showDialogQueue();
}
const loadScheduledTasks = async () => showScheduledTasks(await api('/api/admin/scheduled-tasks'));

// ── 测一次 / 预约的弹窗 ──
const taskDialog = { kind: 'speedtest', mode: 'now', picked: new Set() };
function showDialogQueue() {
  const tasks = pendingTasks().filter(t => t.kind === taskDialog.kind);
  $('task-dialog-queue-sec').hidden = !tasks.length;
  $('task-dialog-queue-count').textContent = `${tasks.length} 条`;
  $('task-dialog-queue').replaceChildren(...tasks.map(t => scheduledRow(t, false)));
}
// Seconds, or NaN while the date or the time is not filled in.
const chosenTime = () => Date.parse(`${$('task-run-date').value}T${$('task-run-time').value}`) / 1000;
function chooseTime(date) {
  date.setSeconds(0, 0);
  $('task-run-date').value = localDate(date);
  $('task-run-time').value = date.toTimeString().slice(0, 5);
  showTaskSummary();
}
function timeProblem(at) {
  if (!at) return '请选择有效的计划执行日期与时间。';
  if (at < nowSeconds() - 30) return '所选时间早于当前时间，请选择未来的时间点。';
  return at > nowSeconds() + 30 * 86400 ? '定时预约最多支持未来 30 天内，请缩短预约跨度。' : '';
}
// The count of picked machines, the preview of the chosen time and the submit button.
function showTaskSummary() {
  const { kind, mode, picked } = taskDialog, { label, short } = TASK_KINDS[kind], count = picked.size, submit = $('task-run-submit');
  const at = chosenTime(), isNow = mode === 'now', problem = isNow ? '' : timeProblem(at);
  $('task-node-selected-count').textContent = `已选 ${count} / ${ui.nodes.filter(n => n.connected).length} 台`;
  submit.textContent = (isNow ? `立即执行${short}` : count ? '创建预约' : '创建定时预约') + (count ? `（${count} 台）` : '');
  submit.disabled = !count || Boolean(problem);
  $('task-foot-hint').textContent = isNow ? '仅向已选机器下发指令，不影响全局定时周期。' : '预约持久化保存于管理站数据库，服务重启不丢失，随时可取消。';
  if (isNow) return;
  const who = count === 1 ? `「${nodeById([...picked][0]).name}」` : count ? `已选 ${count} 台机器` : '所选机器';
  $('task-schedule-preview').classList.toggle('is-invalid', Boolean(problem));
  $('task-schedule-preview').textContent = problem || `将于 ${time(at)}（${fromNow(at - nowSeconds())}）自动向 ${who} 下发${label}。若届时节点短暂离线，30 分钟内上线仍会自动补跑。`;
}
function taskMachineCard(n) {
  const isPicked = taskDialog.picked.has(n.id), tone = { online: '', offline: '.is-offline', pending: '.is-pending' }[n.status];
  const about = [statusNames.get(n.status), n.group_name || resolveCountryCode(n), n.location].filter(Boolean).join(' · ');
  return h('button.task-node-card' + (isPicked ? '.is-selected' : ''), {
    'data-task-node-id': n.id, 'aria-pressed': isPicked, disabled: !n.connected, title: n.connected ? null : '该节点尚未接入 Agent，无法执行检测',
    click: () => { flip(taskDialog.picked, n.id); showTaskMachineCards(); },
  }, h('span.task-node-check', { 'aria-hidden': true }, '✓'), buildFlagElement(n),
  h('span.task-node-info', h('span.task-node-top', h('span.task-node-title', n.name), h('i.task-node-dot' + tone)), h('span.task-node-sub', n.connected ? about : '未接入 Agent')));
}
function showTaskMachineCards() {
  const query = val('task-node-search').toLowerCase(), rank = n => n.status === 'online' ? 0 : n.connected ? 1 : 2;
  const nodes = ui.nodes.filter(n => [n.name, n.location, n.group_name, n.provider].join(' ').toLowerCase().includes(query)).sort((a, b) => rank(a) - rank(b) || b.id - a.id);
  $('task-node-search-wrap').hidden = ui.nodes.length <= 4;
  empty($('task-node-empty'), nodes.length ? '' : ui.nodes.length ? '当前筛选词未匹配到节点。' : '尚未接入任何机器，请先新增节点。');
  $('task-node-grid').replaceChildren(...nodes.map(taskMachineCard));
  showTaskSummary();
}
function showTaskDialog(change) {
  const { kind, mode } = Object.assign(taskDialog, change);
  $('task-run-title').textContent = `${TASK_KINDS[kind].label} · 测一次 / 预约`;
  $('task-run-subtitle').textContent = TASK_KINDS[kind].subtitle;
  markPicked('task-kind', kind, 'aria-selected');
  markPicked('task-mode', mode, 'aria-checked');
  $('task-schedule-box').hidden = mode === 'now';
  empty($('task-run-error'), '');
  showDialogQueue();
  showTaskSummary();
}
async function openTaskDialog(kind, mode, node = null) {
  if (!ui.loaded) await loadNodes();
  const connected = ui.nodes.filter(n => n.connected);
  taskDialog.picked = new Set(node ? [node.id] : connected.length === 1 ? [connected[0].id] : []);
  $('task-node-search').value = '';
  chooseTime(new Date(Date.now() + 30 * 60000));
  showTaskDialog({ kind, mode });
  showTaskMachineCards();
  open('task-run-dialog');
  loadScheduledTasks().catch(() => {});
}
onPick('open-task-run', kind => openTaskDialog(kind, 'now').catch(report));
$('sched-queue-add').addEventListener('click', () => openTaskDialog('speedtest', 'schedule').catch(report));
onClick('sched-queue-refresh', async () => { await loadScheduledTasks(); tell('定时预约状态已刷新。'); });
onPick('task-kind', kind => showTaskDialog({ kind }));
onPick('task-mode', mode => showTaskDialog({ mode }));
onPick('task-pick', which => {
  taskDialog.picked = machineIds(which, ui.nodes.filter(n => n.connected));
  showTaskMachineCards();
});
$('task-node-search').addEventListener('input', showTaskMachineCards);
for (const id of ['task-run-date', 'task-run-time']) $(id).addEventListener('input', showTaskSummary);
// rel:30 is half an hour from now, clock:20:30 the next time it is half past eight.
onPick('task-preset', preset => {
  const [kind, ...numbers] = preset.split(':'), now = Date.now(), at = new Date(now);
  if (kind === 'rel') at.setMinutes(at.getMinutes() + Number(numbers[0]));
  else {
    at.setHours(...numbers, 0, 0);
    if (at <= now + 60000) at.setDate(at.getDate() + 1);
  }
  chooseTime(at);
});
async function submitTask() {
  const { kind, mode, picked } = taskDialog, node_ids = [...picked], { label } = TASK_KINDS[kind];
  if (kind === 'route') {
    if (!ui.shownSettings.has('route-cfg')) await api('/api/admin/route/config').then(showRouteConfig).catch(() => {});
    if (ui.shownSettings.has('route-cfg') && !ui.routeTargets.size) throw new ApiError('当前未勾选任何追踪省份运营商，请先在「回程与去程路由追踪配置」中勾选并保存。');
  }
  const names = node_ids.map(id => nodeById(id)?.name || `#${id}`), who = count => names.length <= 2 ? `「${names.join('、')}」` : `${count} 台机器`;
  if (mode === 'now') {
    const { triggered } = await api('/api/admin/tasks/run', { body: { kind, node_ids } });
    close('task-run-dialog');
    tell(`已向 ${who(triggered)} 下发立即${label}指令，Agent 将在 5 秒内开始执行。`);
    if (kind === 'block') pollBlockResults();
  } else {
    const run_at = chosenTime(), { created } = await api('/api/admin/scheduled-tasks', { body: { kind, node_ids, run_at } });
    await loadScheduledTasks();
    tell(`${created ? '已创建定时预约' : '已更新定时预约'}：将于 ${time(run_at)} 对 ${who(names.length)} 执行${label}。`);
  }
}
$('task-run-submit').addEventListener('click', async () => {
  await busy($('task-run-submit'), () => showFailureIn($('task-run-error'), submitTask));
  showTaskSummary();
});
