'use strict';

// ── 外观主题（右上角一个按钮切换浅色 / 深色；切到与系统一致时记为跟随系统；与前台共用 hop.theme 键） ─────────
const HopTheme = (() => {
  const KEY = 'hop.theme';
  const mq = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
  const read = () => { try { const v = localStorage.getItem(KEY); return v === 'light' || v === 'dark' || v === 'auto' ? v : 'auto'; } catch { return 'auto'; } };
  const resolve = pref => pref === 'auto' ? (mq && mq.matches ? 'dark' : 'light') : pref;
  let pref = read();
  function syncButtons() {
    const dark = resolve(pref) === 'dark';
    for (const btn of document.querySelectorAll('[data-theme-toggle]')) btn.setAttribute('aria-pressed', String(dark));
  }
  function apply(nextPref, persist = false) {
    pref = nextPref === 'light' || nextPref === 'dark' || nextPref === 'auto' ? nextPref : 'auto';
    if (persist) { try { localStorage.setItem(KEY, pref); } catch {} }
    document.documentElement.dataset.themePref = pref;
    document.documentElement.dataset.theme = resolve(pref);
    syncButtons();
    const frame = document.getElementById('forwarder-frame');
    if (frame?.hasAttribute('src')) frame.contentWindow.postMessage({ type: 'hop:theme', theme: document.documentElement.dataset.theme }, window.location.origin);
  }
  apply(pref, false);
  if (mq) {
    const onChange = () => { if (pref === 'auto') apply('auto', false); };
    if (mq.addEventListener) mq.addEventListener('change', onChange);
    else if (mq.addListener) mq.addListener(onChange);
  }
  document.addEventListener('click', e => {
    if (!e.target.closest('[data-theme-toggle]')) return;
    const next = resolve(pref) === 'dark' ? 'light' : 'dark';
    apply(next === resolve('auto') ? 'auto' : next, true);
  });
  window.addEventListener('storage', e => { if (e.key === KEY) apply(read(), false); });
  return { apply, getPref: () => pref, getTheme: () => document.documentElement.dataset.theme || 'light', syncButtons };
})();
