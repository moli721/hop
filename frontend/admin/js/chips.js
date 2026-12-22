// Chips that switch machines, provinces and test nodes on and off, shared by the latency, check and route cards.
const flip = (set, key) => { if (!set.delete(key)) set.add(key); };
const chip = (label, on, toggle, attrs) => h('button.speed-chip' + (on ? '.on' : ''), { 'aria-pressed': on, click: toggle, ...attrs }, label);
// The name in front of a row of chips switches the whole row.
const rowSwitch = (label, allOn, title, toggle) => h('strong.route-prov-toggle' + (allOn ? '.is-all' : ''), {
  tabindex: 0, role: 'button', title, click: toggle,
  keydown: e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(); } },
}, label);
// Every province with its three carriers. change(keys, on, province) gets one key, or all three from the name of the province.
function showProvinces(gridId, picked, keyOf, change, attrs = () => ({})) {
  $(gridId).replaceChildren(...CN_PROVINCES.map(prov => {
    const keys = CN_CARRIERS.map(car => keyOf(prov, car)), allOn = keys.every(key => picked.has(key));
    return h('div.speed-prov-box',
      rowSwitch(prov, allOn, `点击${allOn ? '取消' : '全选'}${prov}三网`, () => change(keys, !allOn, prov)),
      h('div.speed-prov-btns', keys.map((key, i) => chip(CN_CARRIERS[i], picked.has(key), () => change([key], !picked.has(key), prov), attrs(key)))));
  }));
}
const setAll = (set, keys, on) => keys.forEach(key => on ? set.add(key) : set.delete(key));

// The machines a card runs on: one chip per machine in <kind>-node-chips, plus 仅选在线 / 全选 / 清空 buttons marked data-<kind>-node-pick.
function showMachineChips(kind, picked, toggle, { nodes = ui.nodes, emptyText = '暂无已接入机器，请先前往「机器」页面添加机器。' } = {}) {
  const pool = $(kind + '-node-chips');
  pool.replaceChildren(...nodes.map(n => h('button.ct-chip' + (picked.has(n.id) ? '.on' : ''),
    { [`data-${kind}-node-id`]: n.id, 'aria-pressed': picked.has(n.id), click: () => toggle(n) },
    h('i.ct-dot' + (n.status === 'online' ? '.is-online' : ''), { 'aria-hidden': true }), h('span', n.name))));
  if (!nodes.length) pool.append(h('span.muted.tiny', ui.loaded ? emptyText : '正在读取机器列表…'));
  const isUseless = { none: !picked.size, all: picked.size >= nodes.length, online: !nodes.some(n => n.status === 'online') };
  for (const btn of pickButtons(kind + '-node-pick')) btn.disabled = isUseless[btn.getAttribute(`data-${kind}-node-pick`)];
}
const machineIds = (which, nodes = ui.nodes) => new Set(nodes.filter(n => which === 'all' || which === 'online' && n.status === 'online').map(n => n.id));
function dropUnknown(picked, nodes) {
  const known = machineIds('all', nodes);
  for (const id of picked) if (!known.has(id)) picked.delete(id);
}
