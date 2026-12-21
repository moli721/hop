'use strict';
(() => {
  const KEY = 'pulse.theme';
  const mq = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
  const read = () => {
    try {
      const v = localStorage.getItem(KEY);
      return v === 'light' || v === 'dark' || v === 'auto' ? v : 'auto';
    } catch { return 'auto'; }
  };
  const resolve = pref => (pref === 'auto' ? (mq && mq.matches ? 'dark' : 'light') : pref);
  let pref = read();
  function sync() {
    const dark = resolve(pref) === 'dark';
    for (const btn of document.querySelectorAll('[data-theme-toggle]')) btn.setAttribute('aria-pressed', String(dark));
  }
  function apply(next, persist) {
    pref = next === 'light' || next === 'dark' || next === 'auto' ? next : 'auto';
    if (persist) { try { localStorage.setItem(KEY, pref); } catch {} }
    document.documentElement.dataset.themePref = pref;
    document.documentElement.dataset.theme = resolve(pref);
    sync();
  }
  apply(pref, false);
  if (mq) {
    const onChange = () => { if (pref === 'auto') apply('auto', false); };
    if (mq.addEventListener) mq.addEventListener('change', onChange);
    else if (mq.addListener) mq.addListener(onChange);
  }
  document.addEventListener('DOMContentLoaded', sync);
  document.addEventListener('click', e => {
    if (!e.target.closest('[data-theme-toggle]')) return;
    const next = resolve(pref) === 'dark' ? 'light' : 'dark';
    apply(next === resolve('auto') ? 'auto' : next, true);
  });
  window.addEventListener('storage', e => { if (e.key === KEY) apply(read(), false); });
  window.PulseTheme = { apply, getPref: () => pref, getTheme: () => document.documentElement.dataset.theme || 'light', sync };
})();
