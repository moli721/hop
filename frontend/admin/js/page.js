// What the cards, dialogs and password fields of admin.html have in common is put in here once.
for (const host of document.querySelectorAll('[data-fields]')) {
  const [form, name, label] = host.dataset.fields.split(':');
  host.insertAdjacentHTML('afterbegin', $(name + '-fields').innerHTML.replaceAll('{form}', form).replaceAll('{label}', label));
}
const eyeIcon = (name, ...shapes) => svgEl('svg', {
  class: name, viewBox: '0 0 24 24', width: 16, height: 16, fill: 'none', stroke: 'currentColor', 'stroke-width': 2,
  'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': true,
}, ...shapes);
for (const input of document.querySelectorAll('.has-toggle > input')) {
  const { eye = '显示密码', eyeTitle } = input.dataset;
  input.after(h('button.pw-eye', { 'data-toggle-pw': input.id, title: eyeTitle, 'aria-label': eye, 'aria-pressed': false },
    eyeIcon('eye-show', svgEl('path', { d: 'M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7Z' }), svgEl('circle', { cx: 12, cy: 12, r: 3 })),
    eyeIcon('eye-hide', svgEl('path', { d: 'M9.9 4.2A10.9 10.9 0 0 1 12 4c6.5 0 10 8 10 8a18.5 18.5 0 0 1-2.2 3.2M6.6 6.6C3.9 8.4 2 12 2 12s3.5 7 10 7a9.7 9.7 0 0 0 5.4-1.6M2 2l20 20' }))));
}
for (const dialog of document.querySelectorAll('dialog')) {
  const head = dialog.querySelector('.modal-head');
  (head.querySelector('.head-actions') || head).append(h('button.icon-btn', { 'data-close': dialog.id, 'aria-label': '关闭' }, '×'));
}

/* 默认只展开自定义延迟任务、全国三网延迟与告警通知，其余面板按本机偏好恢复。 */
const collapsedPanels = { custom_latency: false, cn_display: false, intl_targets: false, ipq: true, speed: true, route: true, sys_alert: false, forwarding_alert: true, forwarding_audit: true, sys_backup: true, sys_brand: true, acc_mcp: true };
const panelNames = Object.keys(collapsedPanels);
try { Object.assign(collapsedPanels, JSON.parse(localStorage.getItem('hop.admin.collapsed'))); } catch {}
function applyPanelCollapse(key) {
  const panel = document.querySelector(`[data-collapse-panel="${key}"]`), btn = panel.querySelector('.panel-toggle-btn'), collapsed = collapsedPanels[key];
  panel.classList.toggle('is-collapsed', collapsed);
  $('panel-body-' + key).hidden = collapsed;
  btn.setAttribute('aria-expanded', !collapsed);
  btn.firstChild.textContent = collapsed ? '展开' : '收起';
}
function collapsePanel(key, collapsed) {
  collapsedPanels[key] = collapsed;
  applyPanelCollapse(key);
  try { localStorage.setItem('hop.admin.collapsed', JSON.stringify(collapsedPanels)); } catch {}
}
for (const key of panelNames) {
  const panel = document.querySelector(`[data-collapse-panel="${key}"]`), head = panel.querySelector('.panel-head');
  panel.querySelector('.panel-body').id = 'panel-body-' + key;
  head.querySelector('.panel-head-title').dataset.panelToggle = key;
  if (!head.querySelector('.head-actions')) head.append(h('div.head-actions'));
  head.querySelector('.head-actions').append(h('button.btn.panel-toggle-btn', { 'data-panel-toggle': key, 'aria-controls': 'panel-body-' + key }, h('span'), h('i.panel-chevron', { 'aria-hidden': true })));
  applyPanelCollapse(key);
}
onPick('panel-toggle', key => collapsePanel(key, !collapsedPanels[key]));
