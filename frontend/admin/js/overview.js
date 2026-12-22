/* 概览大屏格式化与渲染（全真实数据，零内联样式） */
// Region shares step through one neutral ramp (admin.css .ov-tone-0 … .ov-tone-5), dark to light.
const OV_DONUT_TONES = 6;
// Empty overview cards say why and where to go: the group filter, or the first machine.
const ovNoNodesText = () => ui.nodes.length ? '这个分组没有机器，切回「全部」查看' : '还没有机器，点右上角「新增机器」添加第一台';
const ovEmpty = message => h('div.ov-chart-empty', message);
const fmtGb = bytes => bytes >= 1024 ** 4 ? `${(bytes / 1024 ** 4).toFixed(2)} TB` : `${(bytes / 1024 ** 3).toFixed(2)} GB`;
const clock = at => new Date(at * 1000).toLocaleTimeString('zh-CN', { hourCycle: 'h23' });
const cpuOf = n => Number.isFinite(n.metrics?.cpu_percent) ? n.metrics.cpu_percent : null;
function memoryOf(n) {
  const used = n.metrics?.memory_used_bytes, total = n.metrics?.memory_total_bytes;
  return Number.isFinite(used) && total > 0 ? { used, total, pct: Math.min(100, (used / total) * 100) } : null;
}
// What the online machines of a list move right now; known is false until one of them has reported a rate.
function liveRates(list) {
  const sum = { rx: 0, tx: 0, known: false };
  for (const n of list) {
    if (n.status !== 'online') continue;
    for (const [side, rate] of [['rx', n.metrics?.rx_bytes_per_second], ['tx', n.metrics?.tx_bytes_per_second]]) {
      if (Number.isFinite(rate)) { sum[side] += rate; sum.known = true; }
    }
  }
  return sum;
}
function trafficOf(list) {
  const sum = { todayRx: 0, todayTx: 0, totalRx: 0, totalTx: 0 };
  for (const { traffic_summary: t } of list) {
    if (!t) continue;
    sum.todayRx += t.today_rx_bytes;
    sum.todayTx += t.today_tx_bytes;
    sum.totalRx += t.total_rx_bytes;
    sum.totalTx += t.total_tx_bytes;
  }
  return { ...sum, today: sum.todayRx + sum.todayTx, total: sum.totalRx + sum.totalTx };
}
// Sized in percent of its own width, so the rounded ends stay round at any width.
function pctBar(cls, height, pct, fillClass) {
  const svg = svgEl('svg', { class: cls, 'aria-hidden': 'true' }, svgEl('rect', { class: cls + '-bg', x: 0, y: 0, width: '100%', height, rx: height / 2 }));
  if (pct > 0) svg.append(svgEl('rect', { class: fillClass, x: '0.0%', y: 0, width: Math.min(100, pct).toFixed(1) + '%', height, rx: height / 2 }));
  return svg;
}
const ovKpiIcons = {
  online: () => [svgEl('polyline', { points: '2 12 6 12 9 5 14 19 17 12 22 12' })],
  cpu: () => [
    svgEl('rect', { x: 6, y: 6, width: 12, height: 12, rx: 2 }), svgEl('rect', { x: 10, y: 10, width: 4, height: 4 }),
    svgEl('path', { d: 'M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4' }),
  ],
  mem: () => [svgEl('rect', { x: 3, y: 7, width: 18, height: 10, rx: 2 }), svgEl('path', { d: 'M7 11v2M11 11v2M15 11v2M19 11v2' })],
  net: () => [
    svgEl('rect', { x: 9, y: 3, width: 6, height: 5, rx: 1 }), svgEl('rect', { x: 3, y: 16, width: 6, height: 5, rx: 1 }), svgEl('rect', { x: 15, y: 16, width: 6, height: 5, rx: 1 }),
    svgEl('path', { d: 'M12 8v4M6 16v-2a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v2' }),
  ],
};
const lineIcon = { viewBox: '0 0 24 24', width: 16, height: 16, fill: 'none', stroke: 'currentColor', 'stroke-width': 2, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true' };
function overviewFilteredNodes() {
  if (ui.ovGroup === 'all') return ui.nodes;
  const name = ui.ovGroup === 'none' ? '' : ui.ovGroup.slice(6);
  return ui.nodes.filter(n => text(n.group_name) === name);
}
function renderOverviewGroupBar() {
  const counts = new Map();
  for (const n of ui.nodes) counts.set(text(n.group_name), (counts.get(text(n.group_name)) || 0) + 1);
  const ungrouped = counts.get('');
  counts.delete('');
  const chips = [['all', '全部', ui.nodes.length],
    ...[...counts].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], 'zh-CN')).map(([name, count]) => ['group:' + name, name, count])];
  if (ungrouped) chips.push(['none', '未分组', ungrouped]);
  if (!chips.some(([key]) => key === ui.ovGroup)) ui.ovGroup = 'all';
  $('ov-group-bar').replaceChildren(...chips.map(([key, label, count]) =>
    h('button.ov-gchip' + (ui.ovGroup === key ? '.on' : ''), { 'data-ov-group': key, 'aria-pressed': ui.ovGroup === key }, h('span', label), h('small', count))));
}
function renderOverviewKpis(list) {
  const online = list.filter(n => n.status === 'online');
  const cpus = online.map(cpuOf).filter(v => v !== null);
  const avgCpu = cpus.length ? cpus.reduce((a, b) => a + b) / cpus.length : null;
  const cores = list.reduce((sum, n) => sum + (integer(n.hardware?.vcpu) ? n.hardware.vcpu : 0), 0);
  const memories = online.map(memoryOf).filter(Boolean);
  const memUsed = memories.reduce((sum, m) => sum + m.used, 0), memTotal = memories.reduce((sum, m) => sum + m.total, 0);
  const memPct = memTotal ? (memUsed / memTotal) * 100 : null;
  const net = liveRates(list), traffic = trafficOf(list);
  const card = (dot, title, icon, value, bar, foot) => h('article.ov-kpi',
    h('div.ov-kpi-head', h('span.ov-kpi-title', h('i.ov-kpi-dot.' + dot), h('span', title)), h('span.ov-kpi-ico', svgEl('svg', lineIcon, ...ovKpiIcons[icon]()))),
    h('div.ov-kpi-val-row', value), bar, h('div.ov-kpi-foot', foot));
  const percent = v => h('div.ov-kpi-val', h('strong', v === null ? '—' : `${v.toFixed(1)}%`));
  $('ov-kpi-grid').replaceChildren(
    card('t-em', '在线机器', 'online', h('div.ov-kpi-val', h('strong', ui.loaded ? online.length : '—'), h('small', ui.loaded && `/ ${list.length}`)),
      pctBar('ov-kpi-bar', 6, list.length && Math.round((online.length / list.length) * 100), 'ov-kpi-bar-em'),
      ui.loaded && online.length < list.length && `${list.length - online.length} 台离线`),
    card('t-am', '平均 CPU', 'cpu', percent(avgCpu), pctBar('ov-kpi-bar', 6, avgCpu, 'ov-kpi-bar-am'), cores ? `共 ${cores} 核` : '等待硬件核数上报'),
    card('t-vi', '集群内存', 'mem', percent(memPct), pctBar('ov-kpi-bar', 6, memPct, 'ov-kpi-bar-vi'), memTotal ? `${fmtGb(memUsed)} / ${fmtGb(memTotal)}` : '等待内存数据上报'),
    card('t-em', '实时总吞吐', 'net',
      h('div.ov-kpi-net', net.known ? [h('span.ov-net-dn', '↓ ', h('strong', fmtShortRate(net.rx))), h('span.ov-net-up', '↑ ', h('strong', fmtShortRate(net.tx)))] : h('strong', '—')),
      null,
      traffic.today ? `今日累计 ${fmtBytes(traffic.today)}${traffic.total > traffic.today ? ` · 总量 ${fmtBytes(traffic.total)}` : ''}`
        : traffic.total ? `累计总量 ${fmtBytes(traffic.total)}` : '等待实时流量采样'));
}
// Keep measured popover geometry off the DOM's style attribute under strict CSP.
const adminGeometry = new WeakMap();
function positionAdminElement(el, geometry) {
  const effect = adminGeometry.get(el);
  if (effect) effect.setKeyframes([geometry, geometry]);
  else adminGeometry.set(el, el.animate([geometry, geometry], { duration: 0, fill: 'both' }).effect);
}

// The load and bandwidth charts share one drawing size and one tooltip.
const CHART = { W: 540, H: 230, T: 14, plotHeight: 230 - 14 - 32 };
const chartText = (x, y, anchor, label) => svgEl('text', { class: 'ov-ax-txt', x, y, 'text-anchor': anchor }, label);
function chartFrame(left, right, attrs, ticks) {
  const svg = svgEl('svg', { class: 'ov-svg', viewBox: `0 0 ${CHART.W} ${CHART.H}`, role: 'img', ...attrs });
  ticks.forEach((label, i) => {
    const y = CHART.T + CHART.plotHeight * (1 - i / (ticks.length - 1));
    svg.append(svgEl('line', { class: 'ov-grid-h', x1: left, y1: y.toFixed(1), x2: CHART.W - right, y2: y.toFixed(1) }),
      chartText(left - 6, (y + 3.5).toFixed(1), 'end', label));
  });
  return svg;
}
function showChartTip(name, x, head, rows) {
  const tip = $(`ov-${name}-tip`);
  ui.ovHovering = true;
  tip.replaceChildren(h('div.ov-tip-head', head),
    ...rows.map(([label, value, dot]) => h('div.ov-tip-row', h('span', dot && h('i.ov-leg-dot.' + dot), label), h('b', value))));
  tip.hidden = false;
  const width = $(`ov-${name}-stage`).getBoundingClientRect().width;
  const left = x + 14 + tip.offsetWidth > width - 6 ? x - tip.offsetWidth - 14 : x + 14;
  positionAdminElement(tip, { left: `${Math.round(Math.max(6, left))}px` });
}
function hideChartTip(name) {
  ui.ovHovering = false;
  $(`ov-${name}-tip`).hidden = true;
}
function renderOverviewLoadChart(list) {
  $('ov-load-tip').hidden = true;
  const mode = ui.ovLoadMode;
  markPicked('ov-load-mode', mode);
  const score = ({ cpu, mem }) => mode === 'cpu' ? cpu : mode === 'mem' ? mem : cpu * 0.55 + mem * 0.45;
  const top = list.filter(n => n.status === 'online' && (cpuOf(n) !== null || memoryOf(n)))
    .map(n => ({ n, cpu: cpuOf(n) ?? 0, mem: memoryOf(n)?.pct ?? 0 }))
    .sort((a, b) => score(b) - score(a) || a.n.id - b.n.id).slice(0, 8);
  if (!top.length) {
    $('ov-load-chart').replaceChildren(ovEmpty(ui.loaded ? '当前分组暂无在线上报负载的机器' : '正在加载实时负载数据…'));
    return;
  }
  const L = 38, R = 14, { W, T, plotHeight } = CHART;
  const svg = chartFrame(L, R, { 'aria-label': '机器实时负载柱状图' }, ['0%', '25%', '50%', '75%', '100%']);
  const slot = (W - L - R) / top.length;
  const isDual = mode === 'combined';
  const barW = Math.min(isDual ? 18 : 28, Math.max(10, Math.floor((slot * 0.62) / (isDual ? 2 : 1))));
  const gap = Math.min(6, Math.max(3, Math.floor(barW * 0.25)));
  const hitW = Math.max(32, Math.min(slot - 6, 86));
  const maxChars = top.length <= 3 ? 12 : top.length <= 5 ? 9 : 7;
  top.forEach(({ n, cpu, mem }, idx) => {
    const cx = L + slot * (idx + 0.5);
    const bar = (x, value, cls) => {
      const height = value > 0 ? Math.max(3, (Math.min(100, value) / 100) * plotHeight) : 2;
      return svgEl('rect', { class: cls, x: x.toFixed(1), y: (T + plotHeight - height).toFixed(1), width: barW, height: height.toFixed(1), rx: 4 });
    };
    const bars = isDual ? [bar(cx - gap / 2 - barW, cpu, 'ov-bar-cpu'), bar(cx + gap / 2, mem, 'ov-bar-mem')]
      : [bar(cx - barW / 2, mode === 'cpu' ? cpu : mem, 'ov-bar-' + mode)];
    const g = svgEl('g', { class: 'ov-bar-group', tabindex: 0, role: 'button', 'aria-label': `${n.name} CPU ${cpu.toFixed(1)}% 内存 ${mem.toFixed(1)}%` },
      svgEl('rect', { class: 'ov-bar-hit', x: (cx - hitW / 2).toFixed(1), y: T, width: hitW.toFixed(1), height: plotHeight, rx: 6 }), ...bars,
      chartText(cx.toFixed(1), CHART.H - 10, 'middle', n.name.length > maxChars ? n.name.slice(0, maxChars - 1) + '…' : n.name));
    const showTip = ev => {
      const stage = $('ov-load-stage').getBoundingClientRect();
      const memory = memoryOf(n);
      showChartTip('load', ev.type === 'focus' ? (cx / W) * stage.width : ev.clientX - stage.left, h('span', n.name), [
        ['CPU', `${cpu.toFixed(1)}%${integer(n.hardware?.vcpu) ? ` (${n.hardware.vcpu}核)` : ''}`, 'is-cpu'],
        ['内存', `${mem.toFixed(1)}%${memory ? ` · ${fmtGb(memory.used)}` : ''}`, 'is-mem'],
      ]);
    };
    for (const type of ['pointerenter', 'pointermove', 'focus']) g.addEventListener(type, showTip);
    for (const type of ['pointerleave', 'blur']) g.addEventListener(type, () => hideChartTip('load'));
    g.addEventListener('click', () => openHeartbeatHistory(n));
    g.addEventListener('keydown', ev => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); openHeartbeatHistory(n); } });
    svg.append(g);
  });
  $('ov-load-chart').replaceChildren(svg);
}
// Adds the machines' samples up per time step; a machine counts once per step, with its latest sample.
function bandwidthSeries(list) {
  const { bandwidth = {}, step_seconds: step = 5 } = ui.overviewData || {};
  const totals = new Map();
  for (const n of list) {
    const latest = new Map((bandwidth[n.id] || []).map(([at, rx, tx]) => [Math.floor(at / step) * step, [rx, tx]]));
    for (const [at, [rx, tx]] of latest) {
      const sum = totals.get(at) || { at, rx: 0, tx: 0 };
      sum.rx += rx || 0;
      sum.tx += tx || 0;
      totals.set(at, sum);
    }
  }
  if (totals.size) return [...totals.values()].sort((a, b) => a.at - b.at);
  const now = liveRates(list);
  return now.known ? [{ at: Math.floor(Date.now() / 1000), rx: now.rx, tx: now.tx }] : [];
}
function niceCeiling(value) {
  const unit = value >= 1048576 ? 1048576 : value >= 1024 ? 1024 : 1;
  const scaledValue = value / unit;
  const step = scaledValue <= 2 ? 0.5 : scaledValue <= 10 ? 2 : scaledValue <= 50 ? 10 : scaledValue <= 200 ? 50 : 200;
  return Math.ceil(scaledValue / step) * step * unit;
}
function renderOverviewBwChart(list) {
  $('ov-bw-tip').hidden = true;
  ui.ovBwModel = null;
  const series = bandwidthSeries(list);
  if (!series.length) {
    $('ov-bw-chart').replaceChildren(ovEmpty(ui.loaded ? '等待在线机器上报实时网络速率…' : '正在加载实时集群带宽…'));
    return;
  }
  const L = 58, R = 16, { W, H, T, plotHeight } = CHART, middle = L + (W - L - R) / 2;
  const top = niceCeiling(Math.max(...series.flatMap(p => [p.rx, p.tx]), 1024) * 1.22);
  const start = series[0].at, end = series.at(-1).at, single = series.length === 1;
  const y = rate => (T + plotHeight * (1 - Math.max(0, rate) / top)).toFixed(1);
  const pts = series.map(p => ({ ...p, x: single ? middle : L + ((p.at - start) / (end - start)) * (W - L - R), yRx: y(p.rx), yTx: y(p.tx) }));
  const svg = chartFrame(L, R, { id: 'ov-bw-svg', 'aria-label': '实时集群带宽趋势图' }, [0, 1, 2, 3, 4].map(i => fmtRate((top / 4) * i)));
  const gradient = side => svgEl('linearGradient', { id: 'ov-grad-' + side, x1: 0, y1: 0, x2: 0, y2: 1 },
    svgEl('stop', { class: 'ov-bw-' + side, offset: '0%', 'stop-opacity': '0.20' }), svgEl('stop', { class: 'ov-bw-' + side, offset: '100%', 'stop-opacity': '0.01' }));
  svg.prepend(svgEl('defs', {}, gradient('rx'), gradient('tx')));
  const stops = single ? [[middle, start, 'middle']] : [[L, start, 'start'], [middle, Math.round((start + end) / 2), 'middle'], [W - R, end, 'end']];
  for (const [x, at, anchor] of stops) svg.append(chartText(x.toFixed(1), H - 10, anchor, clock(at)));
  const sides = [['ov-bw-rx', 'yRx', 'rx'], ['ov-bw-tx', 'yTx', 'tx']];
  const dots = p => sides.map(([cls, key]) => svgEl('circle', { cx: p.x.toFixed(1), cy: p[key], r: 4, class: 'ov-bw-dot ' + cls, 'stroke-width': 2.2 }));
  if (single) {
    for (const [cls, key] of sides) svg.append(svgEl('line', { class: cls, x1: L, y1: pts[0][key], x2: W - R, y2: pts[0][key], 'stroke-width': 1.5, 'stroke-dasharray': '4 3', opacity: 0.55 }));
    svg.append(...dots(pts[0]));
  } else {
    const line = key => pts.map(p => `${p.x.toFixed(1)},${p[key]}`).join(' ');
    const base = (T + plotHeight).toFixed(1);
    for (const [, key, side] of sides) svg.append(svgEl('polygon', { fill: `url(#ov-grad-${side})`, points: `${pts[0].x.toFixed(1)},${base} ${line(key)} ${pts.at(-1).x.toFixed(1)},${base}` }));
    for (const [cls, key] of sides) svg.append(svgEl('polyline', { class: cls, fill: 'none', 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round', points: line(key) }));
  }
  const hairline = svgEl('line', { class: 'ov-bw-ch', id: 'ov-bw-ch', x1: L, y1: T, x2: L, y2: T + plotHeight });
  const hoverDots = svgEl('g', { id: 'ov-bw-dots' });
  svg.append(hairline, hoverDots);
  ui.ovBwModel = { W, L, R, pts };

  const onLeave = () => {
    hairline.classList.remove('on');
    hoverDots.replaceChildren();
    hideChartTip('bw');
  };
  svg.addEventListener('pointermove', ev => {
    const rect = svg.getBoundingClientRect();
    const x = ((ev.clientX - rect.left) / rect.width) * W;
    if (x < L - 6 || x > W - R + 6) { onLeave(); return; }
    const best = pts.reduce((a, b) => Math.abs(b.x - x) < Math.abs(a.x - x) ? b : a);
    hairline.setAttribute('x1', best.x.toFixed(1));
    hairline.setAttribute('x2', best.x.toFixed(1));
    hairline.classList.add('on');
    hoverDots.replaceChildren(...dots(best));
    showChartTip('bw', ev.clientX - $('ov-bw-stage').getBoundingClientRect().left, clock(best.at),
      [['下行', fmtRate(best.rx), 'is-rx'], ['上行', fmtRate(best.tx), 'is-tx'], ['总计', fmtRate(best.rx + best.tx)]]);
  });
  svg.addEventListener('pointerleave', onLeave);
  $('ov-bw-chart').replaceChildren(svg);
}
function renderOverviewTrafficRank(list) {
  $('ov-traffic-expand').textContent = list.length ? `展开全部 (${list.length})` : '展开全部';
  const sum = trafficOf(list);
  if (!ui.ovTrafficManual) ui.ovTrafficWin = !sum.today && sum.total ? 'total' : 'today';
  const win = ui.ovTrafficWin;
  markPicked('ov-traffic-win', win);
  if (!list.length) {
    $('ov-traffic-list').replaceChildren(ovEmpty(ui.loaded ? ovNoNodesText() : '正在加载流量排行…'));
    return;
  }
  // Without any recorded traffic yet, rank by what the machines move right now.
  const useLive = !sum[win];
  const top = list.map(n => {
    const traffic = trafficOf([n]), live = liveRates([n]);
    return { n, traffic, value: useLive ? live.rx + live.tx : traffic[win] };
  }).sort((a, b) => b.value - a.value || a.n.id - b.n.id).slice(0, 6);
  const max = Math.max(...top.map(item => item.value), 1);
  $('ov-traffic-list').replaceChildren(...top.map(({ n, traffic, value }, idx) => h('button.ov-tr-item', {
    title: useLive ? `${n.name} · 实时吞吐 ${fmtRate(value)}`
      : `${n.name} · ${win === 'total' ? '历史总量' : '今日'} ↓ ${fmtBytes(traffic[win + 'Rx'])} · ↑ ${fmtBytes(traffic[win + 'Tx'])}`,
    click: () => openTrafficLedger(n.id),
  },
  h('div.ov-tr-top',
    h('div.ov-tr-left', h('span.ov-tr-rank', idx + 1), buildFlagElement(n), h('span.ov-tr-name', n.name), n.traffic_quota?.exhausted && h('span.quota-tag.is-exhausted', '已停测')),
    h('div.ov-tr-val', h('strong', useLive ? fmtRate(value) : fmtBytes(value)), useLive && h('small', '实时'))),
  pctBar('ov-tr-bar', 6, value && Math.max(4, (value / max) * 100), 'ov-tr-fill'))));
}
async function loadTrafficLedger() {
  const run = ++ui.ledgerRun;
  const data = await api(`/api/admin/traffic/daily?days=${ui.ledgerDays}`);
  if (run !== ui.ledgerRun) return;
  ui.ledgerData = data;
  if ($('traffic-ledger-dialog').open) renderTrafficLedger();
}
function openTrafficLedger(focusNodeId = 'all') {
  ui.ledgerSelected = focusNodeId;
  $('ledger-node-search').value = ui.ledgerQuery;
  open('traffic-ledger-dialog');
  renderTrafficLedger();
  loadTrafficLedger().catch(report);
}
function renderTrafficLedger() {
  markPicked('ledger-days', ui.ledgerDays);
  markPicked('ledger-sort', ui.ledgerSort);
  const sum = trafficOf(ui.nodes);
  // The ledger also counts machines that were deleted since.
  for (const [key, field] of [['todayRx', 'today_rx_bytes'], ['todayTx', 'today_tx_bytes'], ['totalRx', 'total_rx_bytes'], ['totalTx', 'total_tx_bytes']]) {
    sum[key] = Math.max(sum[key], ui.ledgerData?.[field] || 0);
  }
  sum.today = sum.todayRx + sum.todayTx;
  sum.total = sum.totalRx + sum.totalTx;
  const limited = ui.nodes.filter(n => n.traffic_quota?.enabled), exhausted = limited.filter(n => n.traffic_quota.exhausted).length;
  const card = (label, value, note) => h('div.ledger-sum-card', h('span', label), h('strong', value), h('small', note));
  $('ledger-summary-strip').replaceChildren(
    card('全站今日流量', fmtBytes(sum.today), `↓ 下行 ${fmtBytes(sum.todayRx)} · ↑ 上行 ${fmtBytes(sum.todayTx)}`),
    card('全站永久累计总量', fmtBytes(sum.total), `↓ 下行 ${fmtBytes(sum.totalRx)} · ↑ 上行 ${fmtBytes(sum.totalTx)}`),
    card('机器规模与配额保护', `${ui.nodes.length} 台机器`, limited.length ? `${limited.length} 台已设限额${exhausted ? ` · ${exhausted} 台已耗尽停测` : ' · 运行正常'}` : '暂未设置单机流量限额'));

  const selected = nodeById(ui.ledgerSelected);
  if (!selected) ui.ledgerSelected = 'all';
  const quotaText = q => `${fmtQuotaBytes(q.used_bytes)} / ${fmtQuotaBytes(q.limit_bytes)}`;
  const quotaPct = n => n.traffic_quota?.enabled ? n.traffic_quota.usage_pct || 0 : -1;
  const query = ui.ledgerQuery.trim().toLowerCase();
  const sortKey = item => ui.ledgerSort === 'quota' ? quotaPct(item.n) : item.traffic[ui.ledgerSort];
  const items = ui.nodes.filter(n => [n.name, n.provider, n.location, n.group_name].some(v => text(v).toLowerCase().includes(query)))
    .map(n => ({ n, traffic: trafficOf([n]) }))
    .sort((a, b) => sortKey(b) - sortKey(a) || b.traffic.total - a.traffic.total || a.n.id - b.n.id);
  const pickButton = (key, name, value, traffic, quota) => h('button.ledger-node-btn' + (ui.ledgerSelected === key ? '.on' : ''),
    { click: () => { ui.ledgerSelected = key; renderTrafficLedger(); } },
    h('div.ledger-node-top', h('div.ledger-node-name', name), h('span.ledger-node-val', value)),
    h('div.ledger-node-sub', h('span', `今日 ${fmtBytes(traffic.today)}`), h('span', `总量 ${fmtBytes(traffic.total)}`)),
    quota && h('div.ledger-node-sub', h('span.quota-tag' + (quota.exhausted ? '.is-exhausted' : quota.warn_reached ? '.is-warn' : ''),
      `${quota.exhausted ? '🛑 已停测 ' : ''}配额 ${quotaText(quota)} (${(quota.usage_pct || 0).toFixed(0)}%)`)));
  $('ledger-nodes-list').replaceChildren(
    pickButton('all', [h('span', '🌐'), h('span', `全站按日汇总（${ui.nodes.length} 台）`)], fmtBytes(ui.ledgerSort === 'total' ? sum.total : sum.today), sum),
    ...items.map(({ n, traffic }) => pickButton(n.id, [buildFlagElement(n), h('span', n.name)],
      ui.ledgerSort === 'quota' && quotaPct(n) >= 0 ? `${quotaPct(n).toFixed(1)}%` : fmtBytes(ui.ledgerSort === 'total' ? traffic.total : traffic.today),
      traffic, n.traffic_quota?.enabled && n.traffic_quota)));

  if (selected) {
    const traffic = trafficOf([selected]), quota = selected.traffic_quota;
    $('ledger-detail-title').textContent = `${selected.name} · 每日流量明细`;
    $('ledger-detail-meta').textContent = `今日 ${fmtBytes(traffic.today)} · 永久总量 ${fmtBytes(traffic.total)}（↓ ${fmtBytes(traffic.totalRx)} / ↑ ${fmtBytes(traffic.totalTx)}）`
      + (quota?.enabled ? ` · 本周期配额 ${quotaText(quota)} (${quotaPct(selected).toFixed(1)}%${quota.exhausted ? ' · 已停测' : ''})` : '');
  } else {
    $('ledger-detail-title').textContent = '全站按日流量汇总';
    $('ledger-detail-meta').textContent = `今日 ${fmtBytes(sum.today)} · 历史累计总量 ${fmtBytes(sum.total)}`;
  }
  $('ledger-col-extra').textContent = selected ? '当日峰值速率' : '当日上报机器数';
  $('ledger-open-history').hidden = $('ledger-open-edit').hidden = !selected;
  $('ledger-open-history').onclick = () => { close('traffic-ledger-dialog'); openHeartbeatHistory(selected); };
  $('ledger-open-edit').onclick = () => { close('traffic-ledger-dialog'); editNode(selected); };

  const days = (selected ? ui.ledgerData?.node_daily[selected.id] : ui.ledgerData?.daily_totals) || [];
  empty($('ledger-daily-empty'), !ui.ledgerData ? '正在读取每日流量账本…' : days.length ? ''
    : selected ? `「${selected.name}」暂未产生每日流量记录，收到心跳采样后会自动按日记入。` : '暂无每日流量记录。');
  const maxDay = Math.max(...days.map(d => d.total_bytes), 1);
  const peaks = d => [['↓', d.peak_rx_bps], ['↑', d.peak_tx_bps]].filter(([, rate]) => Number.isFinite(rate)).map(([arrow, rate]) => `${arrow} ${fmtShortRate(rate)}`).join(' · ') || '—';
  $('ledger-daily-rows').replaceChildren(...days.map(d => row(
    h('td.ledger-num', d.date === ui.ledgerData.today ? `${d.date}（今日）` : d.date),
    h('td', h('div.ledger-day-tot', h('strong', fmtBytes(d.total_bytes)), pctBar('ledger-day-bar', 5, d.total_bytes && Math.max(3, (d.total_bytes / maxDay) * 100), 'ledger-day-bar-fill'))),
    h('td.ledger-num.is-rx', `↓ ${fmtBytes(d.rx_bytes)}`),
    h('td.ledger-num.is-tx', `↑ ${fmtBytes(d.tx_bytes)}`),
    h('td.ledger-num.muted', selected ? peaks(d) : `${d.node_count} 台机器`))));
}
function jumpRegion({ code, label }) {
  const group = 'group:' + label;
  const hasGroup = [...$('group-filter').options].some(o => o.value === group);
  ui.nodeStatus = 'all';
  $('publication-filter').value = 'all';
  $('group-filter').value = hasGroup ? group : 'all';
  $('node-search').value = hasGroup || code === 'UN' ? '' : label;
  setView('nodes', true);
  renderNodes();
}
function renderOverviewRegions(list) {
  const box = $('ov-region-box');
  if (!list.length) {
    box.replaceChildren(ovEmpty(ui.loaded ? ovNoNodesText() : '正在加载地区分布…'));
    return;
  }
  const byCode = new Map();
  for (const n of list) {
    const code = resolveCountryCode(n) || 'UN';
    if (!byCode.has(code)) {
      const region = { code, label: code === 'UN' ? '未知地区' : (COUNTRY_LABELS[code] || code), total: 0, online: 0, node: n };
      byCode.set(code, { ...region, act: () => jumpRegion(region) });
    }
    byCode.get(code).total++;
    if (n.status === 'online') byCode.get(code).online++;
  }
  const regions = [...byCode.values()].sort((a, b) => b.total - a.total || b.online - a.online || a.code.localeCompare(b.code));
  // At most six slices, each its own tone: past six, the smaller regions share the last, lightest one.
  const slices = regions.length > OV_DONUT_TONES ? regions.slice(0, OV_DONUT_TONES - 1) : regions;
  const rest = regions.slice(slices.length);
  if (rest.length) slices.push({
    label: `其他 ${rest.length} 个地区`,
    total: rest.reduce((sum, r) => sum + r.total, 0),
    online: rest.reduce((sum, r) => sum + r.online, 0),
    act: () => { ui.ovRegionMore = !ui.ovRegionMore; renderOverviewRegions(list); },
  });
  const offline = s => s.total > s.online && `${s.total - s.online} 台离线`;

  const c = 94, r = 68, gap = 2.6;
  const at = deg => {
    const rad = (deg - 90) * Math.PI / 180;
    return `${(c + r * Math.cos(rad)).toFixed(2)} ${(c + r * Math.sin(rad)).toFixed(2)}`;
  };
  let from = 0;
  const arcs = slices.map((s, idx) => {
    const span = (s.total / list.length) * 360, start = from + gap / 2, end = from + span - gap / 2;
    from += span;
    if (end <= start) return null;
    const attrs = { class: 'ov-donut-arc ov-tone-' + idx, 'stroke-width': 22 };
    const arc = slices.length === 1 ? svgEl('circle', { ...attrs, cx: c, cy: c, r })
      : svgEl('path', { ...attrs, d: `M ${at(start)} A ${r} ${r} 0 ${end - start > 180 ? 1 : 0} 1 ${at(end)}` });
    arc.append(svgEl('title', {}, [s.label, `${s.total} 台`, offline(s)].filter(Boolean).join(' · ')));
    arc.addEventListener('click', s.act);
    return arc;
  });
  const regionRow = (s, tone) => h('button.ov-region-row' + (tone === undefined ? '.is-sub' : ''), { click: s.act, 'aria-expanded': s.node ? undefined : ui.ovRegionMore },
    h('span.ov-region-l',
      tone !== undefined && svgEl('svg', { class: 'ov-region-swatch', viewBox: '0 0 8 8', 'aria-hidden': 'true' }, svgEl('circle', { class: 'ov-tone-' + tone, cx: 4, cy: 4, r: 4 })),
      s.node && buildFlagElement(s.node), h('span.ov-region-name', s.label)),
    h('span.ov-region-r', offline(s) && h('small', offline(s)), h('strong', `${s.total} 台`), !s.node && h('span.ov-region-chev')));
  box.replaceChildren(
    h('div.ov-donut-wrap',
      svgEl('svg', { class: 'ov-donut-svg', viewBox: '0 0 188 188', role: 'img', 'aria-label': `共分布于 ${regions.length} 个地区` }, ...arcs.filter(Boolean)),
      h('div.ov-donut-center', h('strong', regions.length), h('span', '个地区'))),
    h('div.ov-region-list', slices.map((s, idx) => regionRow(s, idx)), ui.ovRegionMore && rest.map(s => regionRow(s))));
}
function renderOverviewDashboard() {
  renderOverviewGroupBar();
  const list = overviewFilteredNodes();
  renderOverviewKpis(list);
  renderOverviewLoadChart(list);
  renderOverviewBwChart(list);
  renderOverviewTrafficRank(list);
  renderOverviewRegions(list);
}
function renderNodesSummary() {
  for (const status of statusNames.keys()) {
    const count = ui.nodes.filter(n => n.status === status).length;
    $('stat-' + status).textContent = ui.loaded ? count : '—';
    $('stat-' + status).parentElement.classList.toggle('is-zero', ui.loaded && !count);
  }
  $('stat-total').textContent = ui.loaded ? ui.nodes.length : '—';
  for (const btn of document.querySelectorAll('#stats [data-open-status]')) btn.classList.toggle('is-active', btn.dataset.openStatus === ui.nodeStatus);
  updateSidebarStats();
}
function overview() {
  renderNodesSummary();
  renderOverviewDashboard();
}
