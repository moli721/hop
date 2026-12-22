let pendingConsoleForwarderNodeId = null, forwarderSSOPending = false, forwarderSSOError = '';
function setForwarderEnabled(enabled) {
  ui.forwarderEnabled = enabled;
  $('forwarder-alert-panel').hidden = $('forwarder-audit-panel').hidden = !enabled;
  const group = $('nav-forwarder-group');
  group.hidden = $('nav-forwarder-label').hidden = !enabled;
  if (enabled) {
    if (!group.childElementCount) group.append($('forwarder-nav-buttons').content.cloneNode(true));
    return;
  }
  group.replaceChildren();
  ui.forwarderOnline = null;
  ui.forwarderNodes = [];
  ui.forwarderAlertRun++;
  ui.forwarderAuditRun++;
  ui.forwarderAlertSettings = null;
  ui.forwarderAuditEntries = [];
  $('forwarder-audit-rows').replaceChildren();
  $('forwarder-alert-excluded').replaceChildren();
  $('forwarder-alert-settings').hidden = true;
  pendingConsoleForwarderNodeId = null;
  forwarderSSOError = '';
  if ($('forwarder-frame').hasAttribute('src')) $('forwarder-frame').removeAttribute('src');
}
function postForwarder(message) {
  const frame = $('forwarder-frame');
  if (frame.hasAttribute('src')) frame.contentWindow.postMessage(message, window.location.origin);
}
function showForwarderView() {
  if (!ui.view.startsWith('fl-')) return;
  const frame = $('forwarder-frame');
  const error = !ui.forwarderEnabled ? '转发服务桥接未启用。' : ui.forwarderOnline === null ? '正在连接转发服务…'
    : !ui.forwarderOnline ? '转发服务暂时离线，请稍后重试。' : forwarderSSOError;
  $('forwarder-offline-text').textContent = error;
  $('forwarder-offline-box').hidden = !error;
  frame.hidden = !!error;
  if (error) return;
  const tab = ui.view.slice(3);
  const nodeId = tab === 'console' ? pendingConsoleForwarderNodeId : null;
  if (!frame.hasAttribute('src')) {
    frame.src = '/fl/?embed=1&brand=' + encodeURIComponent('Hop · CONTROL PANEL') + '&theme=' + encodeURIComponent(document.documentElement.dataset.theme) + '&tab=' + encodeURIComponent(tab) + (nodeId ? '&node=' + nodeId : '');
  } else {
    postForwarder({ type: 'hop:navigate', tab, nodeId: nodeId || undefined });
  }
}
function openForwarderConsole(id) {
  if (!integer(id)) return;
  pendingConsoleForwarderNodeId = id;
  setView('fl-console', true, true);
}
$('forwarder-frame').addEventListener('load', () => {
  if (!$('forwarder-frame').hasAttribute('src')) return;
  // Navigation or a theme change can arrive before the child installs its listeners.
  postForwarder({ type: 'hop:theme', theme: document.documentElement.dataset.theme });
  showForwarderView();
});
async function renewForwarderSSO() {
  if (forwarderSSOPending || !ui.authenticated || !ui.forwarderEnabled) return;
  forwarderSSOPending = true;
  try {
    const res = await api('/api/admin/forwarder/sso', { body: {} });
    if (!res.ok) throw new ApiError(res.error || '暂时无法登录转发服务。');
    forwarderSSOError = '';
    postForwarder({ type: 'hop:sso-ready' });
  } catch (err) {
    if (!err.silent) forwarderSSOError = err.message;
  } finally {
    forwarderSSOPending = false;
    if (ui.authenticated) showForwarderView();
  }
}
window.addEventListener('message', e => {
  if (e.origin !== window.location.origin || e.source !== $('forwarder-frame').contentWindow) return;
  if (e.data?.type === 'hop:open-nodes' && ui.authenticated && ui.forwarderEnabled) setView('nodes', true, true);
  if (e.data?.type === 'hop:forwarder-need-sso') renewForwarderSSO();
  if (e.data?.type === 'hop:forwarder-notice' && ui.authenticated && ui.forwarderEnabled) {
    const msg = text(e.data.message);
    if (msg) tell(msg, e.data.level === 'error' || e.data.level === 'warn');
  }
});
$('forwarder-reconnect').addEventListener('click', e => busy(e.currentTarget, async () => {
  await loadNodes();
  if (ui.forwarderOnline && forwarderSSOError) await renewForwarderSSO();
  else showForwarderView();
}));
