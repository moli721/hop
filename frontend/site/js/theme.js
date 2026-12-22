'use strict';
(() => {
  const KEY = 'hop.theme';
  const system = matchMedia('(prefers-color-scheme: dark)');
  const systemTheme = () => (system.matches ? 'dark' : 'light');
  const theme = () => (pref === 'auto' ? systemTheme() : pref);
  const read = () => {
    try {
      const saved = localStorage.getItem(KEY);
      return saved === 'light' || saved === 'dark' ? saved : 'auto';
    } catch { return 'auto'; }
  };
  let pref = read();
  function markButtons() {
    for (const button of document.querySelectorAll('[data-theme-toggle]')) button.setAttribute('aria-pressed', String(theme() === 'dark'));
  }
  function apply() {
    document.documentElement.dataset.theme = theme();
    markButtons();
  }
  apply();
  system.addEventListener('change', apply);
  document.addEventListener('DOMContentLoaded', markButtons);
  document.addEventListener('click', e => {
    if (!e.target.closest('[data-theme-toggle]')) return;
    const next = theme() === 'dark' ? 'light' : 'dark';
    pref = next === systemTheme() ? 'auto' : next;
    try { localStorage.setItem(KEY, pref); } catch {}
    apply();
  });
  window.addEventListener('storage', e => { if (e.key === KEY) { pref = read(); apply(); } });
})();
