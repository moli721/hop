// Live readings and clicks redraw parts of the page with new elements, and a button is off while its work runs. Either
// way the browser drops the keyboard focus to the top of the page. This gives it back: to the element that took the old
// one's place, or to the button once it is on again. Used by the public pages and the admin.
(() => {
  // What tells an element apart from others, whatever it shows at the moment.
  const marksOf = el => el.id ? [el.getAttributeNode('id')] : [...el.attributes].filter(a => /^(name|href|data-.+)$/.test(a.name));
  const exactly = el => el.localName + (marksOf(el).map(a => `[${a.name}="${CSS.escape(a.value)}"]`).join('')
    || (el.classList.length ? '.' + CSS.escape(el.classList[0]) : ''));
  const ofItsKind = el => el.localName + marksOf(el).map(a => `[${a.name}]`).join('') + ':not(:disabled)';
  const pageOf = () => location.hash.split('/')[0];

  // Where to look for an element later, best first. A loose place holds a similar element, which only counts on the same page.
  function placesOf(el) {
    let box = el.parentElement;
    while (box && !marksOf(box).length) box = box.parentElement;
    const isMarked = marksOf(el).length > 0, inBox = box ? exactly(box) + ' ' : '';
    // An item of a menu that closes leaves the focus to the button that opened the menu.
    const toggle = el.closest(':has(> [aria-expanded="true"])')?.querySelector(':scope > [aria-expanded="true"]');
    return [
      box && [inBox + exactly(el), !isMarked],
      ...toggle && toggle !== el ? [[exactly(toggle), false]] : [],
      isMarked && [exactly(el), false],
      isMarked && box && [inBox + ofItsKind(el), true],
      isMarked && [ofItsKind(el), true],
    ].filter(Boolean).map(([selector, isLoose]) => ({ selector, isLoose, index: [...document.querySelectorAll(selector)].indexOf(el), page: pageOf() }));
  }
  function focusOneOf(places) {
    for (const { selector, isLoose, index, page } of places) {
      if (isLoose && page !== pageOf()) continue;
      const found = document.querySelectorAll(selector), el = found[index] || found[found.length - 1];
      el?.focus({ preventScroll: true });
      if (el && document.activeElement === el) return;
    }
  }

  let last = null, places = [];
  const openers = new WeakMap(); // by dialog: the places of what had the focus before
  document.addEventListener('focusin', ({ target }) => {
    const dialog = target.closest('dialog');
    if (dialog && last?.closest('dialog') !== dialog) openers.set(dialog, places);
    last = target;
    places = placesOf(target);
  });
  // A click elsewhere takes the focus away on purpose.
  document.addEventListener('pointerdown', e => {
    if (last?.contains(e.target)) return;
    last = null;
    places = [];
  }, true);
  document.addEventListener('close', ({ target }) => {
    const now = document.activeElement;
    if (now === document.body || target.contains(now)) focusOneOf(openers.get(target) || []);
  }, true);
  new MutationObserver(changes => {
    if (!last || document.activeElement !== document.body) return;
    if (!last.isConnected) focusOneOf(places);
    else if (changes.some(change => change.type === 'attributes' && change.target === last)) last.focus({ preventScroll: true });
  }).observe(document, { childList: true, subtree: true, attributeFilter: ['disabled'] });
})();
