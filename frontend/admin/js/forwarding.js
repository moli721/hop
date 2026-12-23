// ── 转发：五个页面是一个独立模块，第一次打开时才下载，画进 #forwarding-host ──
let forwardingPages = null, forwardingLoading = false, forwardingLoadError = '', terminalNode = 0;
function setForwardingEnabled(enabled) {
  ui.forwardingEnabled = enabled;
  $('forwarding-alert-panel').hidden = $('forwarding-audit-panel').hidden = !enabled;
  const group = $('nav-forwarding-group');
  group.hidden = $('nav-forwarding-label').hidden = !enabled;
  if (enabled) {
    if (!group.childElementCount) group.append($('forwarding-nav-buttons').content.cloneNode(true));
    return;
  }
  group.replaceChildren();
  ui.forwardingOnline = null;
  ui.forwardingAuditRun++;
  ui.forwardingAuditEntries = [];
  $('forwarding-audit-rows').replaceChildren();
  $('forwarding-alert-settings').hidden = true;
  $('forwarding-alert-save-btn').disabled = $('forwarding-alert-test-btn').disabled = true;
  terminalNode = 0;
  forwardingPages?.destroy();
  forwardingPages = null;
}
async function loadForwardingPages() {
  if (forwardingLoading) return;
  forwardingLoading = true;
  const { revision } = ui;
  try {
    const { mount } = await import($('view-forwarding').dataset.module);
    if (revision === ui.revision) forwardingPages = mount($('forwarding-host'), {
      publicOrigin: () => ui.origin || location.origin,
      tell,
      openView: view => setView(view, true, true),
      onUnauthorized: () => showLogin('会话已失效，请重新登录。'),
    });
  } catch { forwardingLoadError = '转发页面没有加载出来，请检查网络后重试。'; }
  forwardingLoading = false;
  showForwardingView();
}
function showForwardingView() {
  if (!ui.authenticated) return;
  if (!ui.view.startsWith('fl-')) { forwardingPages?.show(null); return; }
  const problem = !ui.forwardingEnabled ? '这套 Hop 没有开启转发功能。' : ui.forwardingOnline === null ? '正在连接转发服务…'
    : !ui.forwardingOnline ? '转发服务暂时离线，请稍后重试。' : forwardingLoadError;
  $('forwarding-offline-text').textContent = problem;
  $('forwarding-offline-box').hidden = !problem;
  $('forwarding-host').hidden = !!problem;
  if (problem) return;
  if (!forwardingPages) { loadForwardingPages(); return; }
  forwardingPages.show(ui.view.slice(3), { node: terminalNode });
  terminalNode = 0;
}
function openForwardingConsole(id) {
  terminalNode = id;
  setView('fl-console', true, true);
}
$('forwarding-reconnect').addEventListener('click', e => busy(e.currentTarget, async () => {
  // A module that failed to load stays failed until the page is loaded again.
  if (forwardingLoadError) return location.reload();
  await loadNodes();
  showForwardingView();
}));
