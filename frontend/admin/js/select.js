// ── 自定义下拉：接管页面里的每个 <select>，原控件藏在后面继续保存值 ───────────
document.querySelectorAll('select').forEach((sel, n) => {
  const name = sel.getAttribute('aria-label') || sel.closest('label').querySelector(':scope > span').textContent.trim();
  const list = h('div.psel-pop', { id: 'psel-pop-' + (n + 1), role: 'listbox', 'aria-label': name, tabindex: -1 });
  const label = h('span.psel-txt');
  const button = h('button.psel-btn', { 'aria-haspopup': 'listbox', 'aria-expanded': false, 'aria-label': name, 'data-psel-btn': sel.id || sel.name, 'aria-controls': list.id },
    label, h('span.psel-caret', { 'aria-hidden': true }));
  const wrap = h('div.psel' + (sel.classList.contains('btn') || sel.closest('.head-actions') ? '.psel-inline' : ''), { 'data-psel-for': sel.id || null });
  sel.before(wrap);
  wrap.append(button, sel);
  sel.classList.add('psel-native');
  sel.tabIndex = -1;
  sel.setAttribute('aria-hidden', 'true');

  let current = -1;
  const isOpen = () => popup?.el === list;
  function setCurrent(i, scroll = true) {
    current = i;
    [...list.children].forEach((item, k) => item.classList.toggle('is-active', k === i));
    if (scroll) list.children[i].scrollIntoView({ block: 'nearest' });
  }
  function renderList() {
    list.replaceChildren(...[...sel.options].map((opt, i) => h('button.psel-opt' + (i === sel.selectedIndex ? '.on' : ''),
      { role: 'option', 'aria-selected': i === sel.selectedIndex, 'data-psel-idx': i, click: () => choose(i), pointerenter: () => setCurrent(i) },
      h('span.psel-opt-txt', opt.text), h('span.psel-check', { 'aria-hidden': true }, '✓'))));
    setCurrent(Math.max(0, sel.selectedIndex), false);
  }
  function choose(i) {
    const changed = i !== sel.selectedIndex;
    sel.selectedIndex = i;
    closePopup(true);
    if (changed) for (const type of ['input', 'change']) sel.dispatchEvent(new Event(type, { bubbles: true }));
  }
  function open() {
    renderList();
    openPopup(button, list, { owner: wrap });
    list.children[current].scrollIntoView({ block: 'nearest' });
  }
  function sync() {
    const shown = sel.selectedOptions[0] || sel.options[0];
    label.textContent = shown?.text || (shown ? '请选择' : '暂无选项');
    label.classList.toggle('is-placeholder', !shown?.value);
    button.disabled = sel.disabled || !shown;
    wrap.classList.toggle('is-disabled', button.disabled);
    if (!isOpen()) return;
    if (button.disabled) closePopup();
    else { renderList(); placePopup(); }
  }
  button.addEventListener('click', () => isOpen() ? closePopup() : open());
  button.addEventListener('keydown', e => {
    const last = sel.options.length - 1;
    const move = { ArrowDown: current < last ? current + 1 : 0, ArrowUp: current > 0 ? current - 1 : last, Home: 0, End: last }[e.key];
    if (isOpen() && move !== undefined) setCurrent(move);
    else if (isOpen() && (e.key === 'Enter' || e.key === ' ')) choose(current);
    else if (['ArrowDown', 'ArrowUp', 'Enter', ' '].includes(e.key)) open();
    else return;
    e.preventDefault();
  });

  // A script setting the select shows at once; new options and a form reset show right after.
  for (const prop of ['value', 'selectedIndex', 'disabled']) {
    const native = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, prop);
    Object.defineProperty(sel, prop, { get: native.get, set(value) { native.set.call(this, value); sync(); } });
  }
  sel.addEventListener('change', sync);
  sel.form?.addEventListener('reset', () => queueMicrotask(sync));
  new MutationObserver(sync).observe(sel, { childList: true, subtree: true, characterData: true, attributeFilter: ['disabled'] });
  sync();
});
