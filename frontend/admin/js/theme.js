'use strict';

// ── 外观主题（右上角一个按钮切换浅色 / 深色；切到与系统一致时记为跟随系统；与前台共用 hop.theme 键） ─────────
{
  const KEY = 'hop.theme';
  const dark = window.matchMedia('(prefers-color-scheme: dark)');
  const systemTheme = () => dark.matches ? 'dark' : 'light';
  const read = () => {
    let saved;
    try { saved = localStorage.getItem(KEY); } catch {}
    return saved === 'light' || saved === 'dark' ? saved : 'auto';
  };
  let pref;
  const apply = next => {
    pref = next;
    const theme = pref === 'auto' ? systemTheme() : pref;
    document.documentElement.dataset.themePref = pref;
    document.documentElement.dataset.theme = theme;
    const button = document.querySelector('[data-theme-toggle]');
    button.setAttribute('aria-pressed', theme === 'dark');
    const frame = document.getElementById('forwarder-frame');
    if (frame.hasAttribute('src')) frame.contentWindow.postMessage({ type: 'hop:theme', theme }, window.location.origin);
  };
  apply(read());
  dark.addEventListener('change', () => { if (pref === 'auto') apply('auto'); });
  document.querySelector('[data-theme-toggle]').addEventListener('click', () => {
    const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
    apply(next === systemTheme() ? 'auto' : next);
    try { localStorage.setItem(KEY, pref); } catch {}
  });
  window.addEventListener('storage', e => { if (e.key === KEY) apply(read()); });
}
