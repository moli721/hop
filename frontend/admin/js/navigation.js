const sidebar = document.querySelector('.sidebar');
function setNavOpen(open) {
  sidebar.classList.toggle('is-open', open);
  $('nav-toggle').setAttribute('aria-expanded', open);
}
const isNavOpen = () => sidebar.classList.contains('is-open');
$('nav-toggle').addEventListener('click', () => setNavOpen(!isNavOpen()));
sidebar.addEventListener('click', e => { if (e.target === sidebar) setNavOpen(false); });
sidebar.addEventListener('keydown', e => {
  if (e.key !== 'Escape' || !isNavOpen()) return;
  setNavOpen(false);
  $('nav-toggle').focus();
});
function setView(v, focus = false, push = false) {
  NodeActionMenu.close(false);
  setNavOpen(false);
  ui.view = v;
  if (location.hash !== '#' + v) {
    window.history[push ? 'pushState' : 'replaceState'](null, '', '#' + v);
  }
  $('new-node').hidden = v !== 'overview' && v !== 'nodes';
  const isForwarder = v.startsWith('fl-');
  if (v !== 'fl-console') pendingConsoleForwarderNodeId = null;
  $('workspace').classList.toggle('is-forwarder-workspace', isForwarder);
  for (const view of document.querySelectorAll('#workspace > .view')) view.hidden = view.id !== (isForwarder ? 'view-forwarder-embed' : 'view-' + v);
  const markCurrent = (btn, on) => on ? btn.setAttribute('aria-current', 'page') : btn.removeAttribute('aria-current');
  for (const btn of document.querySelectorAll('.navigation [data-view]')) markCurrent(btn, btn.dataset.view === v);
  markCurrent($('side-user-card'), v === 'account');
  $('side-user-card').classList.toggle('is-active', v === 'account');
  $('page-title').textContent = pageText[v];
  if (focus) $('page-title').focus({preventScroll: true});
  if (v === 'overview') {
    renderOverviewDashboard();
    startOverviewPolling();
    return loadOverview(true);
  }
  stopOverviewPolling();
  if (isForwarder) return showForwarderView();
  if (v === 'nodes') renderNodes();
  if (v === 'audit') return loadAuditView();
  if (v === 'latency') { renderTargets(); return loadLatencyTargets(); }
  if (v === 'targets') return loadTargets();
  if (v === 'block') return loadBlockOverview();
  if (v === 'system') return loadSystemView();
  if (v === 'account') return loadAccount();
}
function showApp() {
  ui.authenticated = true;
  startAdminStream();
  updateAccountSidebar();
  $('boot').hidden = $('login-view').hidden = true;
  $('app-shell').hidden = false;
  tell('');
  Promise.resolve(setView(viewFromHash() || 'overview')).catch(report);
  overview();
  renderNodes();
}
window.addEventListener('popstate', () => {
  if (!ui.authenticated) return;
  const v = viewFromHash();
  if (v) Promise.resolve(setView(v)).catch(report);
});
function report(error) { if (!error?.silent) tell(error?.message || '出现未知错误，请刷新页面后重试。', true); }
async function busy(button, fn) {
  if (button.disabled) return;
  button.disabled = true;
  try { await fn(); } catch (error) { report(error); } finally { button.disabled = false; }
}
