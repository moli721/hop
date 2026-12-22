function setNavOpen(open) {
  document.querySelector('.sidebar').classList.toggle('is-open', open);
  $('nav-toggle').setAttribute('aria-expanded', String(open));
}
$('nav-toggle').addEventListener('click', () => setNavOpen($('nav-toggle').getAttribute('aria-expanded') !== 'true'));
document.querySelector('.sidebar').addEventListener('click', e => { if (e.target === e.currentTarget) setNavOpen(false); });
document.querySelector('.sidebar').addEventListener('keydown', e => {
  if (e.key !== 'Escape' || $('nav-toggle').getAttribute('aria-expanded') !== 'true') return;
  setNavOpen(false);
  $('nav-toggle').focus();
});
function setView(v, focus = false, push = false) {
  NodeActionMenu.close(false);
  setNavOpen(false);
  ui.view = v;
  if (location.hash !== '#' + v) {
    try { window.history[push ? 'pushState' : 'replaceState'](null, '', '#' + v); } catch { /* ignore */ }
  }
  const newNodeBtn = $('new-node');
  if (newNodeBtn) newNodeBtn.hidden = !(v === 'overview' || v === 'nodes');
  const isForwarder = v.startsWith('fl-');
  if (v !== 'fl-console') pendingConsoleForwarderNodeId = null;
  $('workspace').classList.toggle('is-forwarder-workspace', isForwarder);
  for (const view of document.querySelectorAll('#workspace > .view')) view.hidden = view.id !== (isForwarder ? 'view-forwarder-embed' : 'view-' + v);
  for (const b of document.querySelectorAll('.navigation [data-view]')) { if (b.dataset.view === v) b.setAttribute('aria-current','page'); else b.removeAttribute('aria-current'); }
  $('side-user-card')?.classList.toggle('is-active', v === 'account');
  if (v === 'account') $('side-user-card')?.setAttribute('aria-current', 'page'); else $('side-user-card')?.removeAttribute('aria-current');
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
  $('boot').hidden = true; $('login-view').hidden = true; $('app-shell').hidden = false;
  tell(''); Promise.resolve(setView(viewFromHash() || 'overview')).catch(report); overview(); renderNodes();
}
window.addEventListener('popstate', () => {
  if (!ui.authenticated) return;
  const v = viewFromHash();
  if (v && (v !== ui.view || location.hash !== '#' + v)) Promise.resolve(setView(v)).catch(report);
});
function report(error) { if (!error?.silent) tell(error?.message || '出现未知错误，请刷新页面后重试。', true); }
async function busy(button, fn) {
  if (button.disabled) return;
  button.disabled = true;
  try { await fn(); } catch (error) { report(error); } finally { button.disabled = false; }
}
