let adminStream = null, adminHideTimer = 0;
const adminRefreshTimers = new Map();
const liveNodeFields = [
  'status', 'last_seen', 'uptime_seconds', 'agent_version', 'agent_outdated', 'ota_capable',
  'published', 'connected', 'ipv6_configured', 'ipv6_egress', 'metrics', 'metrics_at',
  'management_probe', 'management_probe_at', 'traffic_summary', 'traffic_quota',
];

function updateStreamIndicator() {
  $('ov-live-dot').classList.remove('is-err');
  $('ov-live-dot').classList.toggle('is-paused', document.hidden);
  $('ov-live-label').textContent = ui.sseConnected ? '实时' : '每 5 秒刷新';
  $('ov-live-pill').setAttribute('title', ui.sseConnected ? '机器每次上报都会立即更新，最快每秒一次' : '实时连接已断开，每 5 秒自动刷新一次');
}
function stopAdminStream() {
  clearTimeout(adminHideTimer);
  for (const timer of adminRefreshTimers.values()) clearTimeout(timer);
  adminRefreshTimers.clear();
  adminStream?.close();
  adminStream = null;
  ui.sseConnected = false;
  updateStreamIndicator();
}
function startAdminStream() {
  if (!ui.authenticated || document.hidden || adminStream) return;
  const stream = adminStream = new EventSource('/api/admin/stream');
  function connected() {
    if (stream !== adminStream || ui.sseConnected) return;
    ui.sseConnected = true;
    clearPendingRefresh();
    updateStreamIndicator();
  }
  stream.onopen = connected;
  stream.onerror = () => {
    if (stream !== adminStream) return;
    ui.sseConnected = false;
    updateStreamIndicator();
    if (stream.readyState === EventSource.CLOSED) stopAdminStream();
    schedulePendingRefresh();
    // EventSource does not expose the HTTP status. Let api() handle an expired session.
    api('/api/admin/session').catch(() => { /* Network failures fall back to polling. */ });
  };
  for (const [name, handle] of [['admin_live', applyAdminLive], ['admin_event', handleAdminEvent]]) {
    stream.addEventListener(name, ev => {
      if (stream !== adminStream || !ui.authenticated) return;
      let data;
      try { data = JSON.parse(ev.data); } catch { return; }
      if (!data || typeof data !== 'object') return;
      connected();
      handle(data);
    });
  }
}
function scheduleAdminRefresh(load, delay, view) {
  const allowed = () => ui.authenticated && (!view || (
    ui.view === view && !document.querySelector('dialog[open]') &&
    !(view === 'latency' && document.activeElement?.matches('input, textarea, [contenteditable=true]'))
  ));
  if (!allowed()) return;
  clearTimeout(adminRefreshTimers.get(load));
  adminRefreshTimers.set(load, setTimeout(() => {
    adminRefreshTimers.delete(load);
    if (allowed()) load().catch(report);
  }, delay));
}
function handleAdminEvent({ kind }) {
  if (['agent_enrolled', 'node_changed', 'ota_updated', 'forwarder_attach_failed'].includes(kind)) scheduleAdminRefresh(loadNodes, 250);
  else if (kind === 'block_done') scheduleAdminRefresh(loadBlockOverview, 300, 'block');
  else if (kind === 'targets_changed' || kind === 'observations_done') scheduleAdminRefresh(loadLatencyTargets, 2000, 'latency');
  else if (['speedtest_done', 'ipquality_done', 'route_done'].includes(kind)) scheduleAdminRefresh(loadTargets, 1000, 'targets');
}
function applyAdminLive({ now, latest_agent_version, nodes }) {
  if (!Array.isArray(nodes) || !Number.isFinite(now)) return;
  if (latest_agent_version) ui.latestAgentVersion = latest_agent_version;
  const byId = new Map(ui.nodes.map(n => [n.id, n]));
  if (nodes.length !== byId.size || nodes.some(u => !byId.has(u?.id))) {
    scheduleAdminRefresh(loadNodes, 300);
    return;
  }
  const ov = ui.overviewData;
  const bandwidth = ov?.bandwidth && typeof ov.bandwidth === 'object' ? ov.bandwidth : null;
  if (bandwidth) Object.assign(ov, { now, source: 'live', step_seconds: 1, window_seconds: 300 });
  for (const u of nodes) {
    const n = byId.get(u.id);
    for (const key of liveNodeFields) if (Object.hasOwn(u, key)) n[key] = u[key];
    if (!bandwidth) continue;
    const id = String(u.id), point = u.bw_point;
    const points = Array.isArray(bandwidth[id]) ? bandwidth[id] : [];
    const next = points.filter(pt => pt[0] >= now - 300 && pt[0] !== point?.[0]);
    if (Array.isArray(point) && point[0] >= now - 300) next.push(point);
    bandwidth[id] = next;
  }
  renderNodesSummary();
  if (!document.hidden && !document.querySelector('dialog[open]')) {
    if (ui.view === 'overview' && !ui.ovHovering) renderOverviewDashboard();
    if (ui.view === 'nodes') patchAdminNodesLive();
  }
  if ($('agent-upgrade-dialog').open && ui.upgradeNodeIds.length) renderUpgradeDialog();
}
const stopOverviewPolling = () => clearInterval(ui.ovTimer);
function startOverviewPolling() {
  stopOverviewPolling();
  ui.ovTimer = setInterval(async () => {
    if (ui.sseConnected || document.hidden || ui.ovHovering || document.querySelector('dialog[open]')) return;
    try {
      await Promise.all([loadNodes(), loadOverview(true)]);
    } catch { /* 静默等待下一次心跳刷新 */ }
  }, 5000);
}
async function loadOverview(silent = false) {
  const run = ++ui.overviewRun;
  try {
    const data = await api('/api/admin/overview');
    if (run !== ui.overviewRun) return;
    ui.overviewData = data;
    updateStreamIndicator();
    renderOverviewDashboard();
  } catch (err) {
    if (run === ui.overviewRun) {
      if (!ui.sseConnected && !err.silent) $('ov-live-dot').classList.add('is-err');
    }
    if (!silent) throw err;
  }
}
