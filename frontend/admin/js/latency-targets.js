// 全国三网延迟 and 国际节点延迟: which machines measure, and what they measure.
// Both save by themselves: quick clicks go out together, one save at a time so that they land in order, and a failure puts the last saved choice back.
function autoSaved({ path, label, read, apply, render }) {
  const blank = read();
  let saved = null, timer = 0, sending = Promise.resolve(), latest = 0, sent = 0;
  async function send(change) {
    try {
      if (!saved) throw new ApiError('原来的设置还没有读取出来，请刷新页面后再改。');
      if (ui.authenticated) saved = await api(path, { body: read() });
    } catch (err) {
      if (err.silent) return;
      apply(saved || blank);
      render();
      tell(`${label}未保存，已恢复：${err.message}`, true);
    } finally { sent = change; }
  }
  return {
    // A reply that was on its way during a change must not undo it.
    load(reply) { if (latest === sent) apply(saved = reply); },
    save(message) {
      const change = ++latest;
      render();
      if (message) tell(message);
      clearTimeout(timer);
      timer = setTimeout(() => { sending = sending.then(() => send(change)); }, 180);
    },
  };
}
const cnSettings = autoSaved({
  path: '/api/admin/latency/cn-display', label: '全国三网延迟配置',
  read: () => ({ items: [...ui.cnDisplaySelected], node_ids: [...ui.cnDisplayNodes], interval_sec: ui.cnDisplayInterval, default_province: ui.cnDefaultProvince }),
  apply({ items, node_ids, interval_sec, default_province }) {
    ui.cnDisplaySelected = new Set(items);
    ui.cnDisplayNodes = new Set(node_ids);
    ui.cnDisplayInterval = interval_sec;
    ui.cnDefaultProvince = default_province;
  },
  render() { showCnDisplay(); updateSidebarStats(); renderNodes(); },
});
const intlSettings = autoSaved({
  path: '/api/admin/latency/intl-config', label: '国际节点延迟',
  read: () => ({ node_ids: [...ui.intlNodes], interval_sec: ui.intlInterval }),
  apply({ node_ids, interval_sec }) {
    ui.intlNodes = new Set(node_ids);
    ui.intlInterval = interval_sec;
  },
  render() { showIntlLatency(); updateSidebarStats(); },
});
// Clearing takes effect at once; the notice offers to take it back.
function clearWithUndo(settings, key, cleared, unit) {
  const before = ui[key];
  ui[key] = new Set();
  settings.save();
  tell(cleared, false, { label: '撤销', onClick() {
    ui[key] = before;
    settings.save(`已恢复 ${before.size} ${unit}。`);
  } });
}
// The machine chips of one of the two cards; the picked ids live in ui[key].
function machinePicker({ kind, key, settings, what, stopped }) {
  onPick(kind + '-node-pick', which => {
    if (which === 'none') return clearWithUndo(settings, key, `已清空检测机器，${stopped}已停止`, '台检测机器');
    ui[key] = machineIds(which);
    settings.save(`${which === 'all' ? '已全选' : '已选择'} ${ui[key].size} 台${which === 'all' ? '' : '在线'}机器参与${what}。`);
  });
  return () => {
    if (ui.nodes.length) dropUnknown(ui[key], ui.nodes);
    showMachineChips(kind, ui[key], n => {
      flip(ui[key], n.id);
      settings.save(ui[key].has(n.id) ? `已将「${n.name}」加入${what}。` : `已停止「${n.name}」的${what}。`);
    }, kind === 'intl' ? { emptyText: '还没有机器，请先到「机器」页添加。' } : {});
  };
}
const showCnMachines = machinePicker({ kind: 'cn', key: 'cnDisplayNodes', settings: cnSettings, what: '全国三网检测', stopped: '三网检测' });
const showIntlMachines = machinePicker({ kind: 'intl', key: 'intlNodes', settings: intlSettings, what: '国际节点检测', stopped: '国际节点检测' });

// Measuring more often than once a minute is limited to this many provinces.
const MAX_FAST_PROVINCES = 8;
const cnKeys = prov => CN_CARRIERS.map(car => prov + car);
const isProvincePicked = prov => cnKeys(prov).some(key => ui.cnDisplaySelected.has(key));
const cnProvinceCount = () => CN_PROVINCES.filter(isProvincePicked).length;
function cnDisplaySummary() {
  const items = ui.cnDisplaySelected.size, machines = ui.cnDisplayNodes.size, provinces = cnProvinceCount(), every = ui.cnDisplayInterval;
  if (!ui.targetsLoaded) return '正在读取全国三网延迟配置…';
  if (!items && !machines) return '默认不检测、前台不展示。在下方勾选检测机器和省份后开始采集。';
  if (!machines) return `已勾选 ${provinces} 个省份（共 ${items} 项），但尚未勾选「检测机器」——请在下方勾选参与检测的机器（或点击「全选机器」）后开始采集与展示。`;
  if (!items) return `已勾选 ${machines} 台检测机器，但尚未勾选任何省份——请在下方勾选至少 1 项三网省份后开始采集与展示。`;
  return `运行中：${machines} 台机器每 ${every} 秒检测已勾选的 ${provinces} 省（${items} 项），并在前台展示。`;
}
function pickCnItems(prov, keys, on, name) {
  const every = ui.cnDisplayInterval;
  if (on && every < 60 && !isProvincePicked(prov) && cnProvinceCount() >= MAX_FAST_PROVINCES) {
    return tell(`每 ${every} 秒高频模式最多同时勾选 ${MAX_FAST_PROVINCES} 个重点省份；如需默认展示更多省份，请先将右上角频率切换为「每 60 秒」。`, true);
  }
  setAll(ui.cnDisplaySelected, keys, on);
  cnSettings.save(`已${on ? '勾选' : '取消'}${name}。`);
}
function cnProvinceBox(prov) {
  const keys = cnKeys(prov), picked = ui.cnDisplaySelected, count = keys.filter(key => picked.has(key)).length, allOn = count === keys.length;
  return h('div.speed-prov-box.tgt-prov-box',
    h('button.tgt-prov-toggle', {
      'data-cn-prov': prov, 'aria-pressed': allOn, title: `点击${allOn ? '取消' : '勾选'} ${prov} 全部三网（已选 ${count}/${keys.length}）`,
      click: () => pickCnItems(prov, keys, !allOn, `「${prov}」三网`),
    }, h('span.tbl-check' + (allOn ? '.is-checked' : count ? '.is-mixed' : '')), h('strong', prov)),
    h('div.speed-prov-btns', keys.map((key, i) => chip(CN_CARRIERS[i], picked.has(key), () => pickCnItems(prov, [key], !picked.has(key), `「${key}」`),
      { 'data-cn-item': key, title: `${key} · 点击${picked.has(key) ? '停止检测' : '开始检测并在前台展示'}` }))));
}
function showCnDisplay() {
  showCnMachines();
  $('cn-display-interval').value = ui.cnDisplayInterval;
  $('cn-display-count').textContent = cnDisplaySummary();
  $('cn-display-all').disabled = ui.cnDisplaySelected.size >= CN_PROVINCES.length * CN_CARRIERS.length;
  $('cn-display-clear').disabled = !ui.cnDisplaySelected.size;
  $('cn-display-grid').replaceChildren(...CN_PROVINCES.map(cnProvinceBox));
  // With one province there is nothing to choose.
  const provinces = CN_PROVINCES.filter(isProvincePicked), select = $('cn-default-province');
  $('cn-default-box').hidden = provinces.length < 2;
  select.replaceChildren(option('', '自动（排最前的三条）'), ...provinces.map(prov => option(prov, prov)));
  select.value = provinces.includes(ui.cnDefaultProvince) ? ui.cnDefaultProvince : '';
}
$('cn-default-province').addEventListener('change', e => {
  ui.cnDefaultProvince = e.target.value;
  cnSettings.save(e.target.value ? `前台默认显示「${e.target.value}」。` : '前台默认显示排最前的三条线路。');
});
$('cn-display-interval').addEventListener('change', e => {
  const every = Number(e.target.value), provinces = cnProvinceCount();
  if (every < 60 && provinces > MAX_FAST_PROVINCES) {
    e.target.value = ui.cnDisplayInterval;
    return tell(`秒级高频模式（5–30 秒）最多同时勾选 ${MAX_FAST_PROVINCES} 个重点省份（当前已勾选 ${provinces} 省）；请先精简至 ${MAX_FAST_PROVINCES} 个省以内再切换高频。`, true);
  }
  ui.cnDisplayInterval = every;
  cnSettings.save(`全国三网重点省份探测频率已设为每 ${every} 秒。`);
});
$('cn-display-all').addEventListener('click', () => {
  const wasFast = ui.cnDisplayInterval < 60;
  ui.cnDisplaySelected = new Set(CN_PROVINCES.flatMap(cnKeys));
  ui.cnDisplayInterval = 60;
  if (collapsedPanels.cn_display) collapsePanel('cn_display', false);
  cnSettings.save(`已全选全国 ${CN_PROVINCES.length} 省共 ${ui.cnDisplaySelected.size} 项${wasFast ? '三网，频率已自动设为每 60 秒标准模式' : '国内三网'}。`);
});
$('cn-display-clear').addEventListener('click', () => clearWithUndo(cnSettings, 'cnDisplaySelected', '已清空省份，前台不再显示三网卡片', '项省份'));

// 国际节点：AWS 按大洲分行，其余按网站 / CDN / Telegram 分行；点节点名单独开关，点行名整行开关。
const INTL_ORDER = ['AWS 亚洲', 'AWS 北美', 'AWS 欧洲', 'AWS 其他地区', '网站', 'CDN', 'Telegram'];
function intlRows() {
  const rows = new Map();
  for (const t of ui.targets) {
    if (t.category !== 'intl') continue;
    const label = t.carrier !== 'AWS' ? t.carrier || '其他' : 'AWS ' + (t.region === '大洋洲 · 中东 · 非洲 · 南美' ? '其他地区' : t.region);
    rows.set(label, [...rows.get(label) || [], t]);
  }
  const rank = label => INTL_ORDER.indexOf(label) + 1 || (label.startsWith('AWS ') ? 1 : 99);
  return [...rows].sort(([a], [b]) => rank(a) - rank(b));
}
async function switchIntlTargets(items, on) {
  const changed = items.filter(t => t.enabled !== on);
  const show = enabled => { changed.forEach(t => { t.enabled = enabled; }); showIntlTargets(); };
  show(on);
  try { await api('/api/admin/targets/batch-toggle', { body: { [on ? 'enable_ids' : 'disable_ids']: changed.map(t => t.id) } }); }
  catch (err) { show(!on); throw err; }
}
function intlRow([label, items]) {
  const allOn = items.every(t => t.enabled), run = (list, on) => switchIntlTargets(list, on).catch(report);
  return h('div.intl-row',
    rowSwitch(label, allOn, allOn ? `点击取消${label}全部节点` : `点击全选${label}`, () => {
      run(items, !allOn);
      if (allOn) tell(`已停测「${label}」${items.length} 个节点`, false, { label: '撤销', onClick: () => run(items, true) });
    }),
    h('div.intl-row-chips', items.map(t => chip(t.name, t.enabled, () => run([t], !t.enabled)))));
}
function showIntlTargets() {
  const rows = intlRows(), all = rows.flatMap(([, items]) => items);
  $('intl-target-count').textContent = all.length ? `已选 ${all.filter(t => t.enabled).length} / ${all.length} 个节点` : '';
  $('intl-target-grid').replaceChildren(...all.length ? rows.map(intlRow) : [h('p.muted', '还没有国际节点。刷新页面后仍为空，请重启服务端，它会自动补上内置节点。')]);
}
function showIntlLatency() {
  showIntlMachines();
  $('intl-interval').value = ui.intlInterval;
  const machines = ui.intlNodes.size;
  $('intl-latency-badge').classList.toggle('is-idle', !machines);
  $('intl-latency-badge').textContent = machines ? `运行中 · ${machines} 台机器` : '已关闭';
  showIntlTargets();
}
$('intl-interval').addEventListener('change', e => {
  ui.intlInterval = Number(e.target.value);
  intlSettings.save(`国际节点已改为每 ${ui.intlInterval / 60} 分钟检测一次。`);
});
function renderTargets() {
  showCnDisplay();
  showIntlLatency();
  renderCustomTasks();
  updateSidebarStats();
}
async function loadLatencyTargets() {
  const run = ++ui.targetRun;
  // The task list still shows when the settings of a card cannot be read.
  const [{ targets, node_endpoints }, cn, intl] = await Promise.all([
    api('/api/admin/targets'),
    api('/api/admin/latency/cn-display').catch(() => null),
    api('/api/admin/latency/intl-config').catch(() => null),
  ]);
  if (run !== ui.targetRun) return;
  ui.targets = targets;
  ui.nodeEndpoints = node_endpoints;
  ui.targetsLoaded = true;
  if (cn) cnSettings.load(cn);
  if (intl) intlSettings.load(intl);
  writeAdminSnap('targets', targets);
  renderTargets();
  renderNodes();
}
