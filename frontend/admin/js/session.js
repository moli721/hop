function eraseRegistration() {
  clearTimeout(enrollmentExpiry); clearTimeout(enrollmentWatch); clearTimeout(enrollPresetTimer);
  enrollState.revision++;
  enrollState.combined = false;
  enrollState.existing = new Set();
  enrollState.onlineReady = false;
  enrollState.activeToken = '';
  enrollState.activeExpiresAt = 0;
  enrollState.presetDirty = false;
  enrollState.presetSyncing = null;
  if ($('enroll-preset-summary')) { $('enroll-preset-summary').textContent = ''; $('enroll-preset-summary').hidden = true; $('enroll-preset-summary').classList.remove('is-pending'); }
  enrollState.detectedName = '';
  $('enroll-token').value = ''; $('install-command').textContent = '';
  $('enroll-feedback').textContent = '在目标 Linux VPS 执行上方单行命令，完成后将自动归组并上线监控。';
  $('enroll-warning').textContent = ''; $('legacy-token').hidden = true;
  $('reinstall-command').textContent = ''; $('reinstall-warning').textContent = ''; $('reinstall-result').hidden = true;
  $('legacy-command').textContent = '';
  $('copy-command').disabled = true;
  $('enroll-live-dot')?.classList.remove('is-done', 'is-idle');
  if ($('refresh-enrollment')) $('refresh-enrollment').textContent = '已执行命令，刷新列表';
}
function clearPendingRefresh() {
  clearTimeout(pendingRefreshTimer);
  pendingRefreshTimer = 0;
  pendingRefreshCount = 0;
}
function schedulePendingRefresh() {
  clearTimeout(pendingRefreshTimer);
  pendingRefreshTimer = 0;
  if (!ui.authenticated || !ui.loaded || ui.sseConnected) { pendingRefreshCount = 0; return; }
  const hasWaiting = ui.nodes.some(n => n.connected && n.status === 'pending');
  if (!hasWaiting) { pendingRefreshCount = 0; return; }
  if (pendingRefreshCount >= 12) return;
  pendingRefreshTimer = setTimeout(async () => {
    if (!ui.authenticated || $('enroll-dialog')?.open) return;
    pendingRefreshCount++;
    try { await loadNodes(); } catch { /* 静默等待下次刷新 */ }
  }, 3000);
}
function showLogin(message = '') {
  ui.revision++;
  ui.historyRun++;
  ui.authenticated = false;
  setForwarderEnabled(false);
  close('forwarder-attach-dialog');
  stopAdminStream();
  clearPendingRefresh();
  stopOverviewPolling();
  clearBlockPollTimers();
  clearTimeout(armed.timer); armed.key = ''; armed.rerender = null;
  clearTimeout(ui.cnDisplaySaveTimer);
  ui.nodes = []; ui.targets = []; ui.targetsLoaded = false; ui.cnDisplaySelected = new Set(); ui.cnDisplayNodes = new Set(); ui.cnDisplayInterval = 60; ui.cnDisplayLoaded = false; ui.cnDisplaySaveTimer = 0; ui.cnDisplayPrev = null; ui.intlNodes = new Set(); ui.intlNodesSaved = new Set(); ui.scheduledTasks = []; ui.pendingCounts = { ipquality: 0, speedtest: 0, route: 0, block: 0 }; ui.editingTarget = null; ui.origin = ''; ui.loaded = false; ui.editing = null; ui.revoke = null; ui.overviewData = null; ui.ovGroup = 'all'; ui.ovBwModel = null; ui.blockOverview = null; ui.blockFilter = 'all'; ui.blockDraftTargets = []; ui.blockDetailNodeId = null; ui.nodeSort = { mode: 'auto', by: 'group_region', dir: 'asc' }; ui.nodeDragId = null; ui.latestAgentVersion = ''; ui.selectedNodes.clear(); ui.onlyOutdatedFilter = false; ui.upgradeNodeIds = []; ui.alertData = null; ui.backupData = null; ui.account = null; ui.accountSessions = []; ui.mcpData = null; ui.mcpNewScope = 'read'; ui.mcpTransport = 'http'; ui.mcpClient = 'antigravity'; ui.mcpCreatedPlainToken = ''; ui.mcpCreatedTokenId = null; ui.nodeStatus = 'all'; ui.ipqClearKeys.clear();
  NodeActionMenu.close(false);
  updateSidebarStats();
  updateAccountSidebar();
  routeCfgState.selectedTargets = new Set(allRouteTargetKeys());
  routeCfgState.selectedNodes = new Set();
  routeCfgState.loaded = false;
  for (const id of ['node-dialog','confirm-dialog','enroll-dialog','history-dialog','traffic-ledger-dialog','uninstall-dialog','report-dialog','target-dialog','task-run-dialog','custom-task-dialog','block-detail-dialog','block-targets-dialog','forgot-dialog','batch-group-dialog','agent-upgrade-dialog']) close(id);
  for (const id of ['node-rows','cn-display-grid','cn-display-node-chips','route-cfg-grid','route-cfg-node-chips','block-rows','audit-rows','history-body','ledger-summary-strip','ledger-nodes-list','ledger-daily-rows','enroll-node-select','group-options','sched-queue-list','task-dialog-queue','task-node-grid','ov-group-bar','ov-kpi-grid','ov-load-chart','ov-bw-chart','ov-traffic-list','ov-region-box','acc-sessions-list','acc-mcp-tokens-list','alert-logs-rows','backup-list-rows']) $(id)?.replaceChildren();
  if ($('sched-queue-panel')) $('sched-queue-panel').hidden = true;
  if ($('acc-reset-result')) $('acc-reset-result').hidden = true;
  if ($('acc-reset-output')) $('acc-reset-output').textContent = '';
  if ($('acc-mcp-secret-box')) $('acc-mcp-secret-box').hidden = true;
  if ($('acc-mcp-secret-output')) $('acc-mcp-secret-output').textContent = '';
  if ($('acc-mcp-cfg-code')) $('acc-mcp-cfg-code').textContent = '';
  if ($('acc-mcp-error')) { $('acc-mcp-error').hidden = true; $('acc-mcp-error').textContent = ''; }
  for (const fId of ['acc-profile-form','acc-password-form','acc-reset-form','acc-branding-form','acc-mcp-create-form']) $(fId)?.reset();
  $('node-form').reset(); $('history-info').textContent = ''; $('history-status').textContent = ''; $('confirm-text').textContent='';
  $('node-search').value = ''; $('group-filter').value = 'all'; $('publication-filter').value = 'all';
  eraseRegistration();
  clearAdminSnap();
  if ($('login-password')) $('login-password').value = '';
  if ($('login-error')) { $('login-error').textContent = ''; $('login-error').hidden = true; }
  $('boot').hidden = true; $('app-shell').hidden = true; $('login-view').hidden = false;
  tell(message, !!message);
  ($('login-username')?.value.trim() ? $('login-password') : $('login-username'))?.focus();
}
class ApiError extends Error { constructor(message, silent = false) { super(message); this.silent = silent; } }
async function api(path, options = {}) {
  const { body, sessionCheck = false, login = false } = options;
  const rev = ui.revision;
  let response;
  try {
    response = await fetch(path, { method: body === undefined ? 'GET' : 'POST', credentials: 'same-origin', redirect: 'error', cache: 'no-store', headers: body === undefined ? {Accept: 'application/json'} : {Accept: 'application/json', 'Content-Type': 'application/json'}, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch { throw new ApiError('连不上管理服务器，请检查网络后点「刷新」重试。'); }
  if (rev !== ui.revision) throw new ApiError('', true);
  let data;
  try { data = await response.json(); } catch { data = null; }
  if (rev !== ui.revision) throw new ApiError('', true);
  if (response.status === 401) {
    const errMsg = text(data?.error);
    if (options.inline401 && errMsg && !errMsg.includes('会话')) throw new ApiError(errMsg);
    const message = login ? (errMsg || '账号或密码错误。') : '会话已失效，请重新登录。';
    if (login) throw new ApiError(message);
    showLogin(sessionCheck ? '' : message);
    throw new ApiError(message, true);
  }
  if (!response.ok) throw new ApiError(text(data?.error) || text(data?.message) || (response.status >= 500
    ? `服务器出错（HTTP ${response.status}），请稍后重试。`
    : `请求被拒绝（HTTP ${response.status}），请刷新页面后重试。`));
  if (!data || typeof data !== 'object' || Array.isArray(data)) throw new ApiError('服务器返回了无法识别的数据，请刷新页面。');
  return data;
}
function badge(value) {
  const label = statusNames.get(value);
  return make('span', label || '未知', 'badge ' + (label ? value : 'neutral'));
}
const empty = (el, value) => { el.textContent = value; el.hidden = !value; };
const option = (value, label) => { const o = make('option', label); o.value = value; return o; };

// ── 后台本地快照：刷新后先秒显上次数据，再静默拉取最新 ──
const ADMIN_SNAP_KEY = 'hop.admin.snap.v1';
const ADMIN_SNAP_MAX_AGE = 6 * 3600 * 1000;
function readAdminSnap() {
  try {
    const s = JSON.parse(localStorage.getItem(ADMIN_SNAP_KEY) || 'null');
    return s && typeof s === 'object' && !Array.isArray(s) ? s : {};
  } catch { return {}; }
}
function writeAdminSnap(part, data) {
  try {
    const cur = readAdminSnap();
    // Keep SSH connection details out of persistent browser storage.
    if (part === 'nodes') data = data.map(({ forwarder, ...node }) => node);
    cur[part] = { at: Date.now(), data };
    localStorage.setItem(ADMIN_SNAP_KEY, JSON.stringify(cur));
  } catch { /* 快照写入失败不影响使用 */ }
}
function clearAdminSnap() {
  try { localStorage.removeItem(ADMIN_SNAP_KEY); } catch { /* ignore */ }
}
function snapPart(part) {
  const p = readAdminSnap()[part];
  if (!p || !Number.isFinite(p.at) || Date.now() - p.at > ADMIN_SNAP_MAX_AGE || !Array.isArray(p.data)) return null;
  return p.data;
}
function hydrateFromSnap() {
  const nodes = snapPart('nodes');
  if (nodes && !ui.loaded) { ui.nodes = nodes.filter(n => n && integer(n.id)); ui.loaded = true; }
  const rawSort = readAdminSnap().nodeSort;
  if (rawSort && Number.isFinite(rawSort.at) && Date.now() - rawSort.at <= ADMIN_SNAP_MAX_AGE && rawSort.data) {
    ui.nodeSort = normalizeNodeSort(rawSort.data);
  }
  const targets = snapPart('targets');
  if (targets && !ui.targetsLoaded) { ui.targets = targets.filter(t => t && integer(t.id)); ui.targetsLoaded = true; }
}

// ── 地址栏记录当前页面：刷新 / 前进 / 后退都停留在原页面 ──
function viewFromHash() {
  const h = (location.hash || '').replace(/^#\/?/, '');
  if (h === 'fl-settings') return 'system';
  return Object.prototype.hasOwnProperty.call(pageText, h) ? h : '';
}

function updateSidebarStats() {
  const badgeEl = $('nav-node-badge');
  const latBadgeEl = $('nav-latency-badge');
  const blkBadgeEl = $('nav-block-badge');
  if (latBadgeEl) {
    const enabledCustom = ui.targets.filter(t => t.category === 'custom' && t.enabled).length;
    const cnActive = (ui.cnDisplayNodes.size > 0 && ui.cnDisplaySelected.size > 0) ? ui.cnDisplaySelected.size : 0;
    const intlActive = ui.intlNodes.size > 0 ? 1 : 0;
    const activeCount = enabledCustom + cnActive + intlActive;
    latBadgeEl.textContent = String(activeCount);
    latBadgeEl.hidden = !ui.authenticated || activeCount === 0;
  }
  if (blkBadgeEl) {
    const blockedCount = ui.nodes.filter(n => nodeBlockStates(n).some(s => isBlockedVerdict(s.kind))).length;
    blkBadgeEl.textContent = String(blockedCount);
    blkBadgeEl.hidden = !ui.authenticated || blockedCount === 0;
  }
  if (!ui.loaded) {
    if (badgeEl) badgeEl.hidden = true;
    return;
  }
  // The machines badge stays a quiet count and turns red only when something is offline.
  const total = ui.nodes.length;
  const offline = ui.nodes.filter(n => n.status === 'offline').length;
  if (badgeEl) {
    badgeEl.textContent = offline ? `${offline} 离线` : String(total);
    badgeEl.classList.toggle('is-danger', offline > 0);
    badgeEl.hidden = total === 0;
  }
}
