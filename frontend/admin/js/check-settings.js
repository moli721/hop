// 观测报告: a BGP lookup or an uploaded trace of one machine.
let reportNode = null;
const reportStatus = message => { $('report-status').textContent = message; };
async function showReport(n) {
  reportNode = n.id;
  $('report-form').reset();
  $('report-title').textContent = n.name + ' · 观测报告';
  reportStatus('');
  if (!ui.targets.length) await loadLatencyTargets().catch(() => {});
  const targets = ui.targets.filter(t => t.category === 'cn');
  $('trace-target').replaceChildren(option('', targets.length ? '请选择国内三网端点' : '请先到「观测端点」新增国内端点'),
    ...targets.map(t => option(t.id, `${t.name} (${t.region}·${t.carrier})`)));
  showReportKind();
  open('report-dialog');
}
function showReportKind() {
  const isTrace = $('report-kind').value === 'trace';
  $('bgp-input').hidden = isTrace;
  $('trace-input').hidden = !isTrace;
}
$('report-kind').addEventListener('change', showReportKind);
$('report-dialog').addEventListener('close', () => { reportNode = null; $('report-form').reset(); });
async function traceReport() {
  const target_id = Number($('trace-target').value), file = $('trace-file').files[0];
  if (!target_id) throw Error('请选择国内观测端点。');
  if (!file || file.size > 131072) throw Error('请选择不超过 128 KiB 的 MTR / 逐跳 JSON 文件。');
  const parsed = JSON.parse(await file.text());
  return { ...(Array.isArray(parsed) ? { hops: parsed } : parsed), target_id, protocol: $('trace-protocol').value, family: $('trace-family').value, route_label: val('trace-label') };
}
function bgpReport() {
  if (!val('report-address')) throw Error('填写此节点的公网 IP。');
  return { address: val('report-address') };
}
$('report-form').addEventListener('submit', e => {
  e.preventDefault();
  const id = reportNode, kind = $('report-kind').value, isShown = () => reportNode === id && $('report-dialog').open;
  busy($('report-submit'), async () => {
    try {
      const body = await (kind === 'bgp' ? bgpReport() : traceReport());
      reportStatus('正在读取或导入…');
      await api(`/api/admin/nodes/${id}/${kind}`, { body });
      if (isShown()) reportStatus('已保存；发布节点详情可直接查看。');
    } catch (err) { if (!err.silent && isShown()) reportStatus(err.message); }
  });
});

// The cards of 质量检测 load on their own and show as soon as each one has its reply.
async function loadTargets() {
  const jobs = [['speed/config', showSpeedConfig], ['ipquality/config', showIpqConfig], ['route/config', showRouteConfig], ['scheduled-tasks', showScheduledTasks]]
    .map(([path, show]) => api('/api/admin/' + path).then(show));
  if (!ui.loaded) jobs.push(loadNodes());
  const failed = (await Promise.allSettled(jobs)).find(job => job.status === 'rejected' && !job.reason.silent);
  if (failed) throw failed.reason;
}
// The two buttons of a card: 保存, and 保存并立即检测.
function onSaveOrRun(prefix, save) {
  for (const [id, run] of [['-save', false], ['-save-run', true]]) onClick(prefix + id, async () => { needSettings(prefix); await save(run); });
}

// ── IP 质量 ──
const IPQ_QUOTAS = { abuseipdb: '免费 1,000 次/天', ip2location: '免费 30,000 次/月', ipapi_is: '免费 1,000 次/天' };
const ipqKeyNames = Object.keys(IPQ_QUOTAS);
function showIpqKeys() {
  for (const key of ipqKeyNames) {
    const isCleared = ui.ipqClearKeys.has(key), { configured, preview } = ui.ipqKeys[key] || {};
    $('ipq-st-' + key).textContent = isCleared ? '（保存后清除）' : configured ? `（已配置 ${preview}）` : `（未配置 · ${IPQ_QUOTAS[key]}）`;
    document.querySelector(`[data-clear-ipq-key="${key}"]`).textContent = isCleared ? '撤销' : '清除';
  }
}
function showIpqConfig({ config }) {
  ui.shownSettings.add('ipq-cfg');
  $('ipq-cfg-interval').value = config.interval;
  ui.ipqKeys = config.keys;
  ui.ipqClearKeys.clear();
  for (const key of ipqKeyNames) $('ipq-key-' + key).value = '';
  showIpqKeys();
}
onSaveOrRun('ipq-cfg', async trigger_all => {
  const keys = Object.fromEntries(ipqKeyNames.map(key => [key, val('ipq-key-' + key)]).filter(([, value]) => value));
  const saved = await api('/api/admin/ipquality/config', { body: { interval: Number($('ipq-cfg-interval').value), enabled: true, keys, clear_keys: [...ui.ipqClearKeys], trigger_all } });
  showIpqConfig(saved);
  tell(trigger_all ? `IP 质量配置已保存，并向 ${saved.triggered} 台节点下发立即检测。` : 'IP 质量检测配置已保存。');
});
// 清除 only marks the key; it is removed on the next save and can be taken back until then, also by typing a new one.
onPick('clear-ipq-key', key => {
  flip(ui.ipqClearKeys, key);
  if (ui.ipqClearKeys.has(key)) $('ipq-key-' + key).value = '';
  showIpqKeys();
});
for (const key of ipqKeyNames) $('ipq-key-' + key).addEventListener('input', () => {
  if (val('ipq-key-' + key) && ui.ipqClearKeys.delete(key)) showIpqKeys();
});

// ── 单线程测速 ──
const MAX_SPEED_TARGETS = 18;
function showSpeedConfig({ config }) {
  ui.shownSettings.add('speed-cfg');
  $('speed-cfg-interval').value = config.interval;
  ui.speedTargets = new Set(config.targets);
  showSpeedTargets();
}
function showSpeedTargets() {
  const picked = ui.speedTargets, room = MAX_SPEED_TARGETS - picked.size;
  $('speed-cfg-count').textContent = picked.size
    ? `已选 ${picked.size} / ${MAX_SPEED_TARGETS} 个测速点（定时自动串行测速）`
    : `当前未勾选测速点（默认不选，最多可选 ${MAX_SPEED_TARGETS} 个；勾选保存后按周期串行测速）`;
  showProvinces('speed-cfg-grid', picked, (prov, car) => prov + car, (keys, on, prov) => {
    if (on && keys.filter(key => !picked.has(key)).length > room) return tell(`最多选 ${MAX_SPEED_TARGETS} 个测速点，还能再选 ${room} 个。先取消一些再选${prov}。`, true);
    setAll(picked, keys, on);
    showSpeedTargets();
  }, key => ({ disabled: !room && !picked.has(key) }));
}
onPick('speed-preset', () => { ui.speedTargets.clear(); showSpeedTargets(); });
onSaveOrRun('speed-cfg', async trigger_all => {
  if (trigger_all && !ui.speedTargets.size) throw new ApiError('请先勾选至少 1 个要立即测速的省份运营商。');
  const saved = await api('/api/admin/speed/config', { body: { targets: [...ui.speedTargets], interval: Number($('speed-cfg-interval').value), enabled: true, trigger_all } });
  showSpeedConfig(saved);
  const count = ui.speedTargets.size;
  tell(!count ? '单线程测速配置已清空（当前不自动执行定时测速）。'
    : trigger_all ? `已保存 ${count} 个测速点，并向 ${saved.triggered} 台节点下发立即测速。` : `单线程测速配置已保存（共 ${count} 个测速点）。`);
});

// ── 路由追踪 ──
function showRouteConfig({ config }) {
  ui.shownSettings.add('route-cfg');
  $('route-cfg-interval').value = config.interval;
  $('route-cfg-delay').value = config.initial_delay;
  $('route-cfg-proto').value = config.protocols.length > 1 ? 'both' : config.protocols[0];
  $('route-cfg-enabled').checked = config.enabled;
  $('route-cfg-outbound').checked = config.include_outbound;
  ui.routeTargets = new Set(config.targets);
  ui.routeNodes = new Set(config.node_ids);
  showRouteSettings();
}
function showRouteSummary() {
  const total = CN_PROVINCES.length * CN_CARRIERS.length, count = ui.routeTargets.size, machines = ui.routeNodes.size;
  const provinces = new Set([...ui.routeTargets].map(key => key.split(':')[0])).size;
  const range = count >= total ? '全国 31 省三网' : count ? `已选 ${provinces} 省（${count} 项）` : '未勾选省份';
  const delay = Number($('route-cfg-delay').value), interval = Number($('route-cfg-interval').value), protocol = $('route-cfg-proto').value;
  $('route-cfg-summary').textContent = !$('route-cfg-enabled').checked ? '自动路由追踪已停用（仍支持点击右侧「选机 / 定时」或「保存并立即追踪」手动触发）。'
    : !machines || !count ? `当前未启用自动追踪（已选 ${machines} 台机器 · ${range}）· 勾选机器与追踪省份并保存后按周期自动更新。`
    : `已选 ${machines} 台机器 · ${range} · ${delay ? `上线 ${delay / 60} 分钟首跑` : '上线立即首跑'} · ${interval ? `每 ${interval / 3600} 小时更新` : '仅手动周期'}`
      + ` · ${protocol === 'both' ? 'TCP+ICMP' : protocol.toUpperCase()}${$('route-cfg-outbound').checked ? ' + 去程' : ''}（依赖节点安装 mtr，新版脚本已自动安装）。`;
}
$('route-nodes-count').textContent = '（已选 0 / 0 台 · 新接入机器默认不勾选）';
function showRouteSettings() {
  const total = CN_PROVINCES.length * CN_CARRIERS.length, targets = ui.routeTargets, count = targets.size;
  if (ui.nodes.length) dropUnknown(ui.routeNodes, ui.nodes);
  $('route-nodes-count').textContent = `（已选 ${ui.routeNodes.size} / ${ui.nodes.length} 台 · 新接入机器默认不勾选）`;
  showMachineChips('route', ui.routeNodes, n => { flip(ui.routeNodes, n.id); showRouteSettings(); });
  $('route-targets-count').textContent = count >= total ? `（已全选全国 31 省三网 ${count} / ${total} 个端点 · 点击省名可整省切换）`
    : count ? `（已选 ${count} / ${total} 个端点 · 点击省名可整省切换）`
    : `（当前未勾选追踪省份 0 / ${total} · 请点选省份或点击右侧「全选全国三网」）`;
  for (const btn of pickButtons('route-preset')) btn.disabled = btn.dataset.routePreset === 'all' ? count >= total : !count;
  showProvinces('route-cfg-grid', targets, (prov, car) => `${prov}:${car}`, (keys, on) => { setAll(targets, keys, on); showRouteSettings(); });
  showRouteSummary();
}
onPick('route-node-pick', which => { ui.routeNodes = machineIds(which); showRouteSettings(); });
onPick('route-preset', which => { ui.routeTargets = which === 'all' ? allRouteTargets() : new Set(); showRouteSettings(); });
for (const id of ['interval', 'delay', 'proto', 'enabled', 'outbound']) $('route-cfg-' + id).addEventListener('change', showRouteSummary);
onSaveOrRun('route-cfg', async trigger_all => {
  const targets = [...ui.routeTargets], node_ids = [...ui.routeNodes], protocol = $('route-cfg-proto').value;
  if (trigger_all && !node_ids.length) throw new ApiError('请先勾选至少 1 台要执行路由追踪的检测机器。');
  if (trigger_all && !targets.length) throw new ApiError('请先勾选至少 1 个要追踪的省份运营商。');
  const saved = await api('/api/admin/route/config', { body: {
    enabled: $('route-cfg-enabled').checked, interval: Number($('route-cfg-interval').value), initial_delay: Number($('route-cfg-delay').value),
    protocols: protocol === 'both' ? ['tcp', 'icmp'] : [protocol], include_outbound: $('route-cfg-outbound').checked, targets, node_ids, trigger_all,
  } });
  showRouteConfig(saved);
  tell(!targets.length || !node_ids.length ? '路由追踪配置已保存（当前未同时勾选机器与省份，暂不自动执行定时追踪）。'
    : trigger_all ? `路由配置已保存，并向 ${saved.triggered} 台已选机器下发立即路由追踪。`
    : `回程与去程路由追踪配置已保存（${node_ids.length} 台机器 · ${targets.length} 个端点）。`);
});
