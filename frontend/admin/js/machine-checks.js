// Which checks each machine does by itself. The ticks belong to the machine (tests_config) and are kept nowhere else,
// so the form of a machine and the cards of the checks always show the same ones.
const CHECK_NAMES = { cn: '三网延迟', route: '路由追踪', block: 'IP 封锁', ipquality: 'IP 质量', bgp: 'BGP', benchmark: '性能跑分', speedtest: '单线程测速', intl: '国际延迟' };
const CHECK_KEYS = Object.keys(CHECK_NAMES);
const testsOn = config => CHECK_KEYS.filter(key => config[key]);
const machinesWith = key => ui.nodes.filter(n => n.tests_config[key]);
const testsPresets = { all: () => true, nat: key => ['cn', 'route', 'block'].includes(key), online: () => false };
const isPreset = (name, config) => CHECK_KEYS.every(key => testsPresets[name](key) === config[key]);

// ── 各检测卡片里的「检测机器」 ──
const CARD_CHECKS = { cn: 'cn', intl: 'intl', route: 'route', speed: 'speedtest', ipq: 'ipquality', block: 'block' };
function showCheckMachines(kind) {
  const key = CARD_CHECKS[kind], ticked = machinesWith(key);
  $(kind + '-nodes-count').textContent = ui.loaded ? `（已选 ${ticked.length} / ${ui.nodes.length} 台）` : '';
  showMachineChips(kind, new Set(ticked.map(n => n.id)), n => {
    const on = !n.tests_config[key];
    tickMachines(key, new Map([[n.id, on]]), `${on ? '已给' : '已取消'}「${n.name}」${on ? '勾选' : '的'}${CHECK_NAMES[key]}。`);
  });
}
for (const [kind, key] of Object.entries(CARD_CHECKS)) onPick(kind + '-node-pick', which => {
  const name = CHECK_NAMES[key], wanted = machineIds(which), before = machinesWith(key).map(n => n.id);
  tickMachines(key, new Map(ui.nodes.map(n => [n.id, wanted.has(n.id)])),
    which === 'none' ? `已取消全部机器的${name}。` : which === 'all' ? `已给全部 ${wanted.size} 台机器勾选${name}。` : `${name}已改为只勾选 ${wanted.size} 台在线机器。`,
    { label: '撤销', onClick: () => tickMachines(key, new Map(ui.nodes.map(n => [n.id, before.includes(n.id)])), `已恢复 ${before.length} 台机器的${name}。`) });
});

// ── 保存 ──
// Every change shows at once and is sent shortly after, together with others made in between. Only what changed is
// sent, so a page that has been open for long does not take back what was ticked elsewhere.
let tickTimer = 0, ticksSent = Promise.resolve();
function tickMachines(key, wanted, message, action) {
  for (const n of ui.nodes) {
    const on = wanted.get(n.id), slot = `${n.id}:${key}`, last = ui.tickEdits.get(slot);
    if (on === undefined || on === n.tests_config[key]) continue;
    ui.tickEdits.set(slot, { slot, id: n.id, key, on, before: last && !last.savedAt ? last.before : !on, isSent: false, savedAt: 0 });
    n.tests_config[key] = on;
  }
  showTicks();
  tell(message, false, action);
  clearTimeout(tickTimer);
  tickTimer = setTimeout(saveTicks, 180);
}
// Also for what starts checks on the ticked machines and so needs the latest ticks to be saved first.
function saveTicks() {
  clearTimeout(tickTimer);
  return ticksSent = ticksSent.then(sendTicks);
}
async function sendTicks() {
  const edits = [...ui.tickEdits.values()].filter(edit => !edit.isSent);
  for (const edit of edits) edit.isSent = true;
  await Promise.all(CHECK_KEYS.map(key => sendCheckTicks(key, edits.filter(edit => edit.key === key))));
}
async function sendCheckTicks(key, edits) {
  if (!edits.length || !ui.authenticated) return;
  const ids = on => edits.filter(edit => edit.on === on).map(edit => edit.id);
  try {
    await api('/api/admin/nodes/tests', { body: { test: key, on: ids(true), off: ids(false) } });
    for (const edit of edits) {
      edit.savedAt = performance.now();
      ui.tickEdits.get(edit.slot).before = edit.on;  // the same edit, or a newer one that now starts from here
    }
  } catch (err) {
    if (err.silent) return;
    for (const { slot, id, before } of edits.filter(edit => ui.tickEdits.get(edit.slot) === edit)) {
      ui.tickEdits.delete(slot);
      if (nodeById(id)) nodeById(id).tests_config[key] = before;
    }
    showTicks();
    tell(`${CHECK_NAMES[key]}的检测机器没有保存，已恢复：${err.message}`, true);
  }
}
// A machine list that was asked for before a change was saved does not have it yet.
function keepTicks(nodes, askedAt) {
  for (const [slot, { id, key, on, savedAt }] of ui.tickEdits) {
    if (savedAt && savedAt < askedAt) ui.tickEdits.delete(slot);
    else for (const n of nodes) if (n.id === id) n.tests_config[key] = on;
  }
}
function showTicks() {
  renderNodes();
  showMachinesInView();
  updateSidebarStats();
}
function showMachinesInView() {
  if (ui.view === 'latency') renderTargets();
  if (ui.view === 'targets') showCheckCards();
  if (ui.view === 'block') renderBlockPage();
}
