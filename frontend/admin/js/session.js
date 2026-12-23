let pendingRefreshTimer = 0, pendingRefreshCount = 0;
function clearPendingRefresh() {
  clearTimeout(pendingRefreshTimer);
  pendingRefreshCount = 0;
}
function schedulePendingRefresh() {
  clearTimeout(pendingRefreshTimer);
  if (!ui.authenticated || !ui.loaded || ui.sseConnected || !ui.nodes.some(n => n.connected && n.status === 'pending')) { pendingRefreshCount = 0; return; }
  if (pendingRefreshCount >= 12) return;
  pendingRefreshTimer = setTimeout(async () => {
    if (!ui.authenticated || $('enroll-dialog').open) return;
    pendingRefreshCount++;
    try { await loadNodes(); } catch { /* 静默等待下次刷新 */ }
  }, 3000);
}
function showLogin(message = '') {
  ui.revision++;
  ui.historyRun++;
  ui.authenticated = false;
  setForwarderEnabled(false);
  stopAdminStream();
  clearPendingRefresh();
  stopOverviewPolling();
  clearBlockPollTimers();
  armed.rerender = null;
  disarm();
  Object.assign(ui, sessionState());
  closePopup();
  updateSidebarStats();
  updateAccountSidebar();
  // Nothing of the last session stays in the page.
  for (const dialog of document.querySelectorAll('dialog[open]')) dialog.close();
  for (const id of ['node-rows','cn-display-grid','cn-node-chips','route-cfg-grid','route-node-chips','block-rows','audit-rows','history-body','ledger-summary-strip','ledger-nodes-list','ledger-daily-rows','enroll-node-select','group-options','sched-queue-list','task-dialog-queue','task-node-grid','ov-group-bar','ov-kpi-grid','ov-load-chart','ov-bw-chart','ov-traffic-list','ov-region-box','acc-sessions-list','acc-mcp-tokens-list','alert-logs-rows','backup-list-rows',
    'acc-reset-output','acc-mcp-secret-output','acc-mcp-cfg-code','history-info','history-status','confirm-text']) $(id).replaceChildren();
  for (const id of ['sched-queue-panel','acc-reset-result','acc-mcp-secret-box','boot','app-shell']) $(id).hidden = true;
  for (const id of ['acc-profile-form','acc-password-form','acc-reset-form','acc-branding-form','acc-mcp-create-form','node-form']) $(id).reset();
  empty($('acc-mcp-error'), '');
  empty($('login-error'), '');
  $('node-search').value = $('login-password').value = '';
  $('group-filter').value = $('publication-filter').value = 'all';
  eraseRegistration();
  clearAdminSnap();
  $('login-view').hidden = false;
  tell(message, !!message);
  $(val('login-username') ? 'login-password' : 'login-username').focus();
}
class ApiError extends Error { constructor(message, silent = false) { super(message); this.silent = silent; } }
// A card sends everything it shows, so one whose settings never arrived would save its blank fields over them.
function needSettings(card) {
  if (!ui.shownSettings.has(card)) throw new ApiError('这些设置还没有读取出来，请刷新页面后再保存。');
}
async function api(path, options = {}) {
  const { body, sessionCheck, login, inline401 } = options;
  const rev = ui.revision;
  let response;
  try {
    response = await fetch(path, {
      credentials: 'same-origin', redirect: 'error', cache: 'no-store',
      ...(body ? { method: 'POST', headers: { Accept: 'application/json', 'Content-Type': 'application/json' }, body: JSON.stringify(body) }
        : { headers: { Accept: 'application/json' } }),
    });
  } catch { throw new ApiError('连不上管理服务器，请检查网络后点「刷新」重试。'); }
  if (rev !== ui.revision) throw new ApiError('', true);
  let data;
  try { data = await response.json(); } catch { data = null; }
  if (rev !== ui.revision) throw new ApiError('', true);
  if (response.status === 401) {
    const errMsg = text(data?.error);
    if (inline401 && errMsg && !errMsg.includes('会话')) throw new ApiError(errMsg);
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
// The list a reply promises; anything else is reported instead of drawn.
const listIn = (value, name) => {
  if (!Array.isArray(value)) throw new ApiError(name + '格式有误。');
  return value;
};
const badge = status => h('span.badge.' + status, statusNames.get(status));
const empty = (el, value) => { el.textContent = value; el.hidden = !value; };
const option = (value, label) => h('option', { value }, label);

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
  // Keep SSH connection details out of persistent browser storage.
  if (part === 'nodes') data = data.map(({ forwarder, ...node }) => node);
  try {
    localStorage.setItem(ADMIN_SNAP_KEY, JSON.stringify({ ...readAdminSnap(), [part]: { at: Date.now(), data } }));
  } catch { /* 快照写入失败不影响使用 */ }
}
function clearAdminSnap() {
  try { localStorage.removeItem(ADMIN_SNAP_KEY); } catch { /* ignore */ }
}
function hydrateFromSnap() {
  const snap = readAdminSnap();
  const fresh = part => Date.now() - snap[part]?.at <= ADMIN_SNAP_MAX_AGE ? snap[part].data : null;
  const nodes = fresh('nodes'), targets = fresh('targets'), sort = fresh('nodeSort');
  if (nodes && !ui.loaded) { ui.nodes = nodes; ui.loaded = true; }
  if (sort) ui.nodeSort = sort;
  if (targets && !ui.targetsLoaded) { ui.targets = targets; ui.targetsLoaded = true; }
}

// ── 地址栏记录当前页面：刷新 / 前进 / 后退都停留在原页面 ──
function viewFromHash() {
  const h = (location.hash || '').replace(/^#\/?/, '');
  if (h === 'fl-settings') return 'system';
  return Object.hasOwn(pageText, h) ? h : '';
}

function updateSidebarStats() {
  const show = (id, count, label = count) => {
    $(id).textContent = label;
    $(id).hidden = !ui.authenticated || !count;
  };
  const cnActive = ui.cnDisplayNodes.size ? ui.cnDisplaySelected.size : 0;
  show('nav-latency-badge', ui.targets.filter(t => t.category === 'custom' && t.enabled).length + cnActive + (ui.intlNodes.size ? 1 : 0));
  show('nav-block-badge', ui.nodes.filter(n => nodeBlockStates(n).some(s => isBlockedVerdict(s.kind))).length);
  // The machines badge stays a quiet count and turns red only when something is offline.
  const offline = ui.nodes.filter(n => n.status === 'offline').length;
  if (ui.loaded) show('nav-node-badge', ui.nodes.length, offline ? `${offline} 离线` : ui.nodes.length);
  else $('nav-node-badge').hidden = true;
  $('nav-node-badge').classList.toggle('is-danger', offline > 0);
}
