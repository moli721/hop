/* 统一折线自定义下拉组件（自动接管现有及未来新增的所有 <select>，与前台风格完全一致） */
const HopSelect = (() => {
  const controllers = new WeakMap();
  const selectProto = HTMLSelectElement.prototype;
  const valDesc = Object.getOwnPropertyDescriptor(selectProto, 'value');
  const idxDesc = Object.getOwnPropertyDescriptor(selectProto, 'selectedIndex');
  const disDesc = Object.getOwnPropertyDescriptor(selectProto, 'disabled');
  let active = null;
  let seq = 0;

  function labelFor(sel) {
    const aria = sel.getAttribute('aria-label');
    if (aria) return aria;
    const lbl = sel.closest('label');
    if (lbl) {
      const sp = lbl.querySelector(':scope > span');
      if (sp) return sp.textContent.trim();
      const first = [...lbl.childNodes].find(n => n.nodeType === Node.TEXT_NODE && n.textContent.trim());
      if (first) return first.textContent.trim();
    }
    return sel.name || sel.id || '选择';
  }

  function closeActive(restoreFocus = false) {
    if (!active) return;
    const cur = active;
    active = null;
    cur.wrap.classList.remove('is-open');
    cur.btn.setAttribute('aria-expanded', 'false');
    cur.pop.remove();
    cur.activeIdx = -1;
    if (restoreFocus && cur.btn.isConnected && !cur.btn.disabled) cur.btn.focus();
  }

  function positionActive() {
    if (!active) return;
    const { btn, pop } = active;
    const rect = btn.getBoundingClientRect();
    if (rect.width === 0 && rect.height === 0) { closeActive(false); return; }
    const vw = window.innerWidth, vh = window.innerHeight;
    const size = {
      minWidth: Math.max(Math.round(rect.width), 132) + 'px',
      maxWidth: Math.min(440, Math.max(180, vw - 16)) + 'px',
    };
    positionAdminElement(pop, size);
    pop.classList.remove('is-up');
    const pr = pop.getBoundingClientRect();
    const spaceBelow = vh - rect.bottom - 10;
    const spaceAbove = rect.top - 10;
    const openUp = spaceBelow < pr.height && spaceAbove > spaceBelow;
    const top = openUp
      ? Math.max(8, rect.top - pr.height - 6)
      : Math.max(8, Math.min(vh - pr.height - 8, rect.bottom + 6));
    let left = rect.left;
    if (left + pr.width > vw - 8) left = Math.max(8, Math.min(rect.right - pr.width, vw - pr.width - 8));
    if (left < 8) left = 8;
    pop.classList.toggle('is-up', openUp);
    positionAdminElement(pop, { ...size, top: Math.round(top) + 'px', left: Math.round(left) + 'px' });
  }

  function patchSelectProps(sel, onSync) {
    const define = (prop, desc) => {
      if (!desc || !desc.get || !desc.set) return;
      Object.defineProperty(sel, prop, {
        configurable: true,
        get() { return desc.get.call(this); },
        set(v) { desc.set.call(this, v); onSync(); }
      });
    };
    define('value', valDesc);
    define('selectedIndex', idxDesc);
    define('disabled', disDesc);
  }

  function upgrade(sel) {
    if (!(sel instanceof HTMLSelectElement) || sel.multiple || sel.size > 1) return null;
    if (sel.dataset.nativeSelect === 'true') return null;
    if (controllers.has(sel)) {
      const existing = controllers.get(sel);
      existing.sync();
      return existing;
    }
    const inline = sel.classList.contains('btn') || !!sel.closest('.head-actions');
    const wrap = document.createElement('div');
    wrap.className = 'psel' + (inline ? ' psel-inline' : '');
    if (sel.id) wrap.dataset.pselFor = sel.id;

    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'psel-btn';
    btn.setAttribute('aria-haspopup', 'listbox');
    btn.setAttribute('aria-expanded', 'false');
    btn.setAttribute('aria-label', labelFor(sel));
    const key = sel.id || sel.name || '';
    if (key) btn.dataset.pselBtn = key;

    const txt = document.createElement('span');
    txt.className = 'psel-txt';
    const caret = document.createElement('span');
    caret.className = 'psel-caret';
    caret.setAttribute('aria-hidden', 'true');
    btn.append(txt, caret);

    const pop = document.createElement('div');
    pop.className = 'psel-pop';
    pop.id = 'psel-pop-' + (++seq);
    pop.setAttribute('role', 'listbox');
    pop.setAttribute('aria-label', labelFor(sel));
    pop.tabIndex = -1;
    btn.setAttribute('aria-controls', pop.id);

    const parent = sel.parentNode;
    if (!parent) return null;
    parent.insertBefore(wrap, sel);
    wrap.append(btn, sel);
    sel.classList.add('psel-native');
    sel.tabIndex = -1;
    sel.setAttribute('aria-hidden', 'true');

    const ctrl = {
      sel, wrap, btn, txt, pop, optButtons: [], activeIdx: -1,
      sync() {
        const opts = [...sel.options];
        const cur = opts[sel.selectedIndex] || opts[0] || null;
        const label = cur ? cur.textContent.trim() : '暂无选项';
        txt.textContent = label || '请选择';
        txt.classList.toggle('is-placeholder', !cur || cur.value === '');
        const dis = !!sel.disabled || opts.length === 0;
        btn.disabled = dis;
        wrap.classList.toggle('is-disabled', dis);
        btn.setAttribute('aria-label', labelFor(sel));
        if (active === ctrl) {
          if (dis) closeActive(false);
          else { ctrl.renderMenu(); positionActive(); }
        }
      },
      renderMenu() {
        pop.replaceChildren();
        ctrl.optButtons = [];
        const addOption = (opt, globalIdx) => {
          const item = document.createElement('button');
          item.type = 'button';
          item.className = 'psel-opt' + (globalIdx === sel.selectedIndex ? ' on' : '');
          item.setAttribute('role', 'option');
          item.setAttribute('aria-selected', String(globalIdx === sel.selectedIndex));
          item.disabled = !!opt.disabled || !!(opt.parentElement?.tagName === 'OPTGROUP' && opt.parentElement.disabled);
          item.dataset.pselIdx = String(globalIdx);
          const span = document.createElement('span');
          span.className = 'psel-opt-txt';
          span.textContent = opt.textContent.trim();
          const chk = document.createElement('span');
          chk.className = 'psel-check';
          chk.setAttribute('aria-hidden', 'true');
          chk.textContent = '✓';
          item.append(span, chk);
          item.addEventListener('click', ev => {
            ev.preventDefault();
            ev.stopPropagation();
            if (item.disabled) return;
            ctrl.choose(globalIdx);
          });
          item.addEventListener('pointerenter', () => ctrl.setActive(globalIdx));
          pop.append(item);
          ctrl.optButtons[globalIdx] = item;
        };
        let idx = 0;
        for (const child of sel.children) {
          if (child.tagName === 'OPTGROUP') {
            const grp = document.createElement('div');
            grp.className = 'psel-group';
            grp.textContent = child.label || '';
            pop.append(grp);
            for (const opt of child.children) {
              if (opt.tagName === 'OPTION') addOption(opt, idx++);
            }
          } else if (child.tagName === 'OPTION') {
            addOption(child, idx++);
          }
        }
        if (idx === 0) {
          const emptyEl = document.createElement('div');
          emptyEl.className = 'psel-empty';
          emptyEl.textContent = '暂无可选项';
          pop.append(emptyEl);
        }
        ctrl.setActive(sel.selectedIndex >= 0 ? sel.selectedIndex : 0, false);
      },
      setActive(idx, scroll = true) {
        const list = ctrl.optButtons;
        if (!list.length) { ctrl.activeIdx = -1; return; }
        let target = idx;
        if (target < 0 || target >= list.length || !list[target] || list[target].disabled) {
          target = list.findIndex(b => b && !b.disabled);
        }
        ctrl.activeIdx = target;
        list.forEach((b, i) => { if (b) b.classList.toggle('is-active', i === target); });
        if (scroll && target >= 0 && list[target]) list[target].scrollIntoView({ block: 'nearest' });
      },
      moveActive(delta) {
        const list = ctrl.optButtons;
        if (!list.length) return;
        let i = ctrl.activeIdx;
        for (let step = 0; step < list.length; step++) {
          i = (i + delta + list.length) % list.length;
          if (list[i] && !list[i].disabled) { ctrl.setActive(i, true); return; }
        }
      },
      choose(idx) {
        const prevIdx = sel.selectedIndex;
        const prevVal = sel.value;
        sel.selectedIndex = idx;
        closeActive(true);
        ctrl.sync();
        if (sel.selectedIndex !== prevIdx || sel.value !== prevVal) {
          sel.dispatchEvent(new Event('input', { bubbles: true }));
          sel.dispatchEvent(new Event('change', { bubbles: true }));
        }
      },
      open() {
        if (btn.disabled) return;
        if (active === ctrl) { closeActive(false); return; }
        closeActive(false);
        NodeActionMenu.close(false);
        active = ctrl;
        ctrl.renderMenu();
        const host = wrap.closest('dialog[open]') || document.body;
        host.append(pop);
        wrap.classList.add('is-open');
        btn.setAttribute('aria-expanded', 'true');
        positionActive();
        const curBtn = ctrl.optButtons[sel.selectedIndex];
        if (curBtn) curBtn.scrollIntoView({ block: 'nearest' });
      }
    };

    btn.addEventListener('click', ev => {
      ev.preventDefault();
      ev.stopPropagation();
      ctrl.open();
    });
    btn.addEventListener('keydown', ev => {
      if (btn.disabled) return;
      if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
        ev.preventDefault();
        if (active !== ctrl) ctrl.open();
        else ctrl.moveActive(ev.key === 'ArrowDown' ? 1 : -1);
      } else if (ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault();
        if (active === ctrl && ctrl.activeIdx >= 0) ctrl.choose(ctrl.activeIdx);
        else ctrl.open();
      } else if (ev.key === 'Home' && active === ctrl) {
        ev.preventDefault(); ctrl.setActive(0, true);
      } else if (ev.key === 'End' && active === ctrl) {
        ev.preventDefault();
        for (let i = ctrl.optButtons.length - 1; i >= 0; i--) {
          if (ctrl.optButtons[i] && !ctrl.optButtons[i].disabled) { ctrl.setActive(i, true); break; }
        }
      }
    });

    sel.addEventListener('change', () => ctrl.sync());
    patchSelectProps(sel, () => ctrl.sync());
    const selObs = new MutationObserver(() => ctrl.sync());
    selObs.observe(sel, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ['disabled', 'selected', 'label', 'value'] });

    controllers.set(sel, ctrl);
    ctrl.sync();
    return ctrl;
  }

  function upgradeAll(root = document) {
    if (!root || typeof root.querySelectorAll !== 'function') return;
    if (root instanceof HTMLSelectElement) { upgrade(root); return; }
    root.querySelectorAll('select').forEach(upgrade);
  }

  function refresh(root = document) {
    if (!root) return;
    if (root instanceof HTMLSelectElement) { controllers.get(root)?.sync(); return; }
    if (typeof root.querySelectorAll === 'function') {
      root.querySelectorAll('select').forEach(s => {
        if (controllers.has(s)) controllers.get(s).sync();
        else upgrade(s);
      });
    }
  }

  document.addEventListener('pointerdown', ev => {
    if (!active) return;
    if (active.wrap.contains(ev.target) || active.pop.contains(ev.target)) return;
    closeActive(false);
  });
  window.addEventListener('keydown', ev => {
    if (!active) return;
    if (ev.key === 'Escape') {
      ev.preventDefault();
      ev.stopImmediatePropagation();
      closeActive(true);
    } else if (ev.key === 'Tab') {
      closeActive(false);
    }
  }, true);
  window.addEventListener('resize', () => positionActive());
  window.addEventListener('scroll', ev => {
    if (!active) return;
    if (ev.target && active.pop.contains(ev.target)) return;
    positionActive();
  }, true);
  document.addEventListener('reset', ev => {
    const form = ev.target;
    if (form instanceof HTMLFormElement) queueMicrotask(() => refresh(form));
  }, true);
  document.addEventListener('close', ev => {
    if (active && ev.target instanceof HTMLDialogElement && ev.target.contains(active.wrap)) closeActive(false);
  }, true);

  upgradeAll(document);
  const domObs = new MutationObserver(mutations => {
    for (const m of mutations) {
      for (const node of m.addedNodes) {
        if (node.nodeType !== Node.ELEMENT_NODE) continue;
        if (node.tagName === 'SELECT') upgrade(node);
        else if (node.querySelector && node.querySelector('select')) upgradeAll(node);
      }
    }
  });
  domObs.observe(document.body, { childList: true, subtree: true });

  return { upgrade, upgradeAll, refresh, close: () => closeActive(false) };
})();
window.HopSelect = HopSelect;
