/* 概览大屏格式化与渲染（全真实数据，零内联样式） */
// Region shares step through one neutral ramp (admin.css .ov-tone-0 … .ov-tone-5), dark to light.
const OV_DONUT_TONES = 6;
const ovTone = idx => 'ov-tone-' + (idx % OV_DONUT_TONES);
// Empty overview cards say why and where to go: the group filter, or the first machine.
const ovNoNodesText = () => ui.nodes.length ? '这个分组没有机器，切回「全部」查看' : '还没有机器，点右上角「新增机器」添加第一台';
function ovFmtBytes(v) {
  if (!Number.isFinite(v) || v <= 0) return '0 B';
  const u = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
  let i = 0, n = v;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n >= 100 ? Math.round(n) : n >= 10 ? n.toFixed(1) : n.toFixed(2)} ${u[i]}`;
}
function ovFmtRate(v) {
  if (!Number.isFinite(v) || v <= 0) return '0 B/s';
  const u = ['B/s', 'KB/s', 'MB/s', 'GB/s'];
  let i = 0, n = v;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n >= 100 ? Math.round(n) : n >= 10 ? n.toFixed(1) : n.toFixed(1)} ${u[i]}`;
}
function ovFmtShortRate(v) {
  if (!Number.isFinite(v) || v <= 0) return '0 B/s';
  const u = ['B/s', 'K/s', 'M/s', 'G/s'];
  let i = 0, n = v;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n >= 100 ? Math.round(n) : n.toFixed(1)}${u[i]}`;
}
function ovFmtGb(b) {
  if (!Number.isFinite(b) || b < 0) return '0 GB';
  const g = b / 1073741824;
  return g >= 1024 ? `${(g / 1024).toFixed(2)} TB` : `${g.toFixed(2)} GB`;
}
function ovClock(ep) {
  if (!Number.isFinite(ep) || ep <= 0) return '';
  const d = new Date(ep * 1000);
  const p = n => String(n).padStart(2, '0');
  return `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}
function ovNodeMemPct(n) {
  const u = n?.metrics?.memory_used_bytes, t = n?.metrics?.memory_total_bytes;
  return Number.isFinite(u) && Number.isFinite(t) && t > 0 ? Math.min(100, Math.max(0, (u / t) * 100)) : null;
}
// Bars are sized in percent of their own width, so the rounded ends stay round at any width.
function pctBar(cls, h, fills) {
  const svg = svgEl('svg', { class: cls, 'aria-hidden': 'true' });
  svg.append(svgEl('rect', { class: cls + '-bg', x: 0, y: 0, width: '100%', height: h, rx: h / 2 }));
  for (const [x, w, fill] of fills) {
    if (w > 0) svg.append(svgEl('rect', { class: fill, x: x.toFixed(1) + '%', y: 0, width: w.toFixed(1) + '%', height: h, rx: h / 2 }));
  }
  return svg;
}
function ovProgressSvg(pct, fillClass) {
  const w = Math.max(0, Math.min(100, Number.isFinite(pct) ? pct : 0));
  return pctBar('ov-kpi-bar', 6, [[0, w, fillClass]]);
}
function ovKpiIcon(kind) {
  const svg = svgEl('svg', { viewBox: '0 0 24 24', width: 16, height: 16, fill: 'none', stroke: 'currentColor', 'stroke-width': 2, 'stroke-linecap': 'round', 'stroke-linejoin': 'round', 'aria-hidden': 'true' });
  if (kind === 'online') {
    svg.append(svgEl('polyline', { points: '2 12 6 12 9 5 14 19 17 12 22 12' }));
  } else if (kind === 'cpu') {
    svg.append(svgEl('rect', { x: 6, y: 6, width: 12, height: 12, rx: 2 }));
    svg.append(svgEl('rect', { x: 10, y: 10, width: 4, height: 4 }));
    svg.append(svgEl('path', { d: 'M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4' }));
  } else if (kind === 'mem') {
    svg.append(svgEl('rect', { x: 3, y: 7, width: 18, height: 10, rx: 2 }));
    svg.append(svgEl('path', { d: 'M7 11v2M11 11v2M15 11v2M19 11v2' }));
  } else {
    svg.append(svgEl('rect', { x: 9, y: 3, width: 6, height: 5, rx: 1 }));
    svg.append(svgEl('rect', { x: 3, y: 16, width: 6, height: 5, rx: 1 }));
    svg.append(svgEl('rect', { x: 15, y: 16, width: 6, height: 5, rx: 1 }));
    svg.append(svgEl('path', { d: 'M12 8v4M6 16v-2a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v2' }));
  }
  const wrap = make('span', undefined, 'ov-kpi-ico');
  wrap.append(svg);
  return wrap;
}
function overviewFilteredNodes() {
  const g = ui.ovGroup;
  if (g === 'all') return ui.nodes;
  if (g === 'none') return ui.nodes.filter(n => !text(n.group_name));
  if (g.startsWith('group:')) {
    const name = g.slice(6);
    return ui.nodes.filter(n => text(n.group_name) === name);
  }
  return ui.nodes;
}
function renderOverviewGroupBar() {
  const bar = $('ov-group-bar');
  if (!bar) return;
  const counts = new Map();
  let ungrouped = 0;
  for (const n of ui.nodes) {
    const gn = text(n.group_name);
    if (gn) counts.set(gn, (counts.get(gn) || 0) + 1);
    else ungrouped++;
  }
  const keys = ['all', ...[...counts.keys()].sort((a, b) => (counts.get(b) - counts.get(a)) || a.localeCompare(b, 'zh-CN')).map(k => 'group:' + k)];
  if (ungrouped > 0) keys.push('none');
  if (!keys.includes(ui.ovGroup)) ui.ovGroup = 'all';
  bar.replaceChildren();
  const frag = document.createDocumentFragment();
  for (const key of keys) {
    const label = key === 'all' ? '全部' : key === 'none' ? '未分组' : key.slice(6);
    const cnt = key === 'all' ? ui.nodes.length : key === 'none' ? ungrouped : counts.get(label);
    const btn = make('button', undefined, 'ov-gchip' + (ui.ovGroup === key ? ' on' : ''));
    btn.type = 'button';
    btn.dataset.ovGroup = key;
    btn.setAttribute('aria-pressed', String(ui.ovGroup === key));
    btn.append(make('span', label), make('small', String(cnt)));
    frag.append(btn);
  }
  bar.append(frag);
}
function renderOverviewKpis(list) {
  const grid = $('ov-kpi-grid');
  if (!grid) return;
  const total = list.length;
  const onlineNodes = list.filter(n => n.status === 'online');
  const onlineCount = onlineNodes.length;
  const offlineCount = total - onlineCount;
  const onlinePct = total ? Math.round((onlineCount / total) * 100) : 0;

  const cpuNodes = onlineNodes.filter(n => n.metrics && Number.isFinite(n.metrics.cpu_percent));
  const avgCpu = cpuNodes.length ? cpuNodes.reduce((s, n) => s + n.metrics.cpu_percent, 0) / cpuNodes.length : null;
  const totalCores = list.reduce((s, n) => s + (integer(n.hardware?.vcpu) ? n.hardware.vcpu : 0), 0);

  const memNodes = onlineNodes.filter(n => n.metrics && Number.isFinite(n.metrics.memory_used_bytes) && Number.isFinite(n.metrics.memory_total_bytes) && n.metrics.memory_total_bytes > 0);
  const memUsed = memNodes.reduce((s, n) => s + n.metrics.memory_used_bytes, 0);
  const memTotal = memNodes.reduce((s, n) => s + n.metrics.memory_total_bytes, 0);
  const memPct = memTotal > 0 ? (memUsed / memTotal) * 100 : null;

  let sumRx = 0, sumTx = 0, hasNet = false, todayTot = 0, grandTot = 0;
  for (const n of list) {
    if (n.status === 'online' && n.metrics) {
      if (Number.isFinite(n.metrics.rx_bytes_per_second)) { sumRx += n.metrics.rx_bytes_per_second; hasNet = true; }
      if (Number.isFinite(n.metrics.tx_bytes_per_second)) { sumTx += n.metrics.tx_bytes_per_second; hasNet = true; }
    }
    const ts = n.traffic_summary;
    if (ts) {
      todayTot += (Number(ts.today_rx_bytes) || 0) + (Number(ts.today_tx_bytes) || 0);
      const nAllRx = Number.isFinite(ts.total_rx_bytes) ? Number(ts.total_rx_bytes) : (Number(ts.period_rx_bytes) || 0);
      const nAllTx = Number.isFinite(ts.total_tx_bytes) ? Number(ts.total_tx_bytes) : (Number(ts.period_tx_bytes) || 0);
      grandTot += nAllRx + nAllTx;
    }
  }
  const netFoot = todayTot > 0
    ? `今日累计 ${ovFmtBytes(todayTot)}${grandTot > todayTot ? ` · 总量 ${ovFmtBytes(grandTot)}` : ''}`
    : (grandTot > 0 ? `累计总量 ${ovFmtBytes(grandTot)}` : '等待实时流量采样');

  const mkCard = (dotCls, title, icoKind, valNode, barNode, footText) => {
    const card = make('article', undefined, 'ov-kpi');
    const head = make('div', undefined, 'ov-kpi-head');
    const lbl = make('span', undefined, 'ov-kpi-title');
    lbl.append(make('i', '', 'ov-kpi-dot ' + dotCls), make('span', title));
    head.append(lbl, ovKpiIcon(icoKind));
    card.append(head, valNode);
    if (barNode) card.append(barNode);
    card.append(make('div', footText, 'ov-kpi-foot'));
    return card;
  };

  const onlineRow = make('div', undefined, 'ov-kpi-val-row');
  const onlineVal = make('div', undefined, 'ov-kpi-val');
  onlineVal.append(make('strong', ui.loaded ? String(onlineCount) : '—'), make('small', ui.loaded ? `/ ${total}` : ''));
  onlineRow.append(onlineVal);

  const cpuRow = make('div', undefined, 'ov-kpi-val-row');
  const cpuVal = make('div', undefined, 'ov-kpi-val');
  cpuVal.append(make('strong', avgCpu !== null ? `${avgCpu.toFixed(1)}%` : '—'));
  cpuRow.append(cpuVal);

  const memRow = make('div', undefined, 'ov-kpi-val-row');
  const memVal = make('div', undefined, 'ov-kpi-val');
  memVal.append(make('strong', memPct !== null ? `${memPct.toFixed(1)}%` : '—'));
  memRow.append(memVal);

  const netRow = make('div', undefined, 'ov-kpi-val-row');
  const netVal = make('div', undefined, 'ov-kpi-net');
  if (hasNet) {
    const dn = make('span', undefined, 'ov-net-dn');
    dn.append('↓ ', make('strong', ovFmtShortRate(sumRx)));
    const up = make('span', undefined, 'ov-net-up');
    up.append('↑ ', make('strong', ovFmtShortRate(sumTx)));
    netVal.append(dn, up);
  } else {
    netVal.append(make('strong', '—'));
  }
  netRow.append(netVal);

  grid.replaceChildren(
    mkCard('t-em', '在线机器', 'online', onlineRow, ovProgressSvg(onlinePct, 'ov-kpi-bar-em'), ui.loaded && offlineCount > 0 ? `${offlineCount} 台离线` : ''),
    mkCard('t-am', '平均 CPU', 'cpu', cpuRow, ovProgressSvg(avgCpu ?? 0, 'ov-kpi-bar-am'), totalCores > 0 ? `共 ${totalCores} 核` : '等待硬件核数上报'),
    mkCard('t-vi', '集群内存', 'mem', memRow, ovProgressSvg(memPct ?? 0, 'ov-kpi-bar-vi'), memTotal > 0 ? `${ovFmtGb(memUsed)} / ${ovFmtGb(memTotal)}` : '等待内存数据上报'),
    mkCard('t-em', '实时总吞吐', 'net', netRow, null, netFoot)
  );
}
// Keep measured popover geometry off the DOM's style attribute under strict CSP.
const adminGeometry = new WeakMap();
function positionAdminElement(el, geometry) {
  const effect = adminGeometry.get(el);
  if (effect) effect.setKeyframes([geometry, geometry]);
  else adminGeometry.set(el, el.animate([geometry, geometry], { duration: 0, fill: 'both' }).effect);
}
function renderOverviewLoadChart(list) {
  const box = $('ov-load-chart');
  const tip = $('ov-load-tip');
  if (!box) return;
  if (tip) tip.hidden = true;
  const mode = ui.ovLoadMode;
  document.querySelectorAll('[data-ov-load-mode]').forEach(btn => {
    const on = btn.dataset.ovLoadMode === mode;
    btn.classList.toggle('on', on);
    btn.setAttribute('aria-pressed', String(on));
  });
  const candidates = list.filter(n => n.status === 'online' && n.metrics && (Number.isFinite(n.metrics.cpu_percent) || ovNodeMemPct(n) !== null));
  const score = n => {
    const c = Number.isFinite(n.metrics?.cpu_percent) ? n.metrics.cpu_percent : 0;
    const m = ovNodeMemPct(n) ?? 0;
    if (mode === 'cpu') return c;
    if (mode === 'mem') return m;
    return c * 0.55 + m * 0.45;
  };
  const top = [...candidates].sort((a, b) => score(b) - score(a) || a.id - b.id).slice(0, 8);
  box.replaceChildren();
  if (!top.length) {
    box.append(make('div', ui.loaded ? '当前分组暂无在线上报负载的机器' : '正在加载实时负载数据…', 'ov-chart-empty'));
    return;
  }
  const W = 540, H = 230, L = 38, R = 14, T = 14, B = 32;
  const uw = W - L - R, uh = H - T - B;
  const svg = svgEl('svg', { class: 'ov-svg', viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': '机器实时负载柱状图' });
  for (const pct of [0, 25, 50, 75, 100]) {
    const y = T + uh - (pct / 100) * uh;
    svg.append(svgEl('line', { class: 'ov-grid-h', x1: L, y1: y.toFixed(1), x2: W - R, y2: y.toFixed(1) }));
    const lbl = svgEl('text', { class: 'ov-ax-txt', x: L - 6, y: (y + 3.5).toFixed(1), 'text-anchor': 'end' });
    lbl.textContent = `${pct}%`;
    svg.append(lbl);
  }
  const slotW = uw / top.length;
  const isDual = mode === 'combined';
  const barW = Math.min(isDual ? 18 : 28, Math.max(10, Math.floor((slotW * 0.62) / (isDual ? 2 : 1))));
  const barGap = isDual ? Math.min(6, Math.max(3, Math.floor(barW * 0.25))) : 0;
  top.forEach((n, idx) => {
    const cpu = Number.isFinite(n.metrics?.cpu_percent) ? Math.min(100, Math.max(0, n.metrics.cpu_percent)) : 0;
    const mem = ovNodeMemPct(n) ?? 0;
    const cx = L + slotW * idx + slotW / 2;
    const g = svgEl('g', { class: 'ov-bar-group', tabindex: 0, role: 'button', 'aria-label': `${n.name} CPU ${cpu.toFixed(1)}% 内存 ${mem.toFixed(1)}%` });
    const hitW = Math.max(32, Math.min(slotW - 6, 86));
    g.append(svgEl('rect', { class: 'ov-bar-hit', x: (cx - hitW / 2).toFixed(1), y: T, width: hitW.toFixed(1), height: uh, rx: 6 }));
    const drawBar = (x, val, cls) => {
      const h = val > 0 ? Math.max(3, (val / 100) * uh) : 2;
      const y = T + uh - h;
      g.append(svgEl('rect', { class: cls, x: x.toFixed(1), y: y.toFixed(1), width: barW, height: h.toFixed(1), rx: 4 }));
    };
    if (isDual) {
      drawBar(cx - barGap / 2 - barW, cpu, 'ov-bar-cpu');
      drawBar(cx + barGap / 2, mem, 'ov-bar-mem');
    } else if (mode === 'cpu') {
      drawBar(cx - barW / 2, cpu, 'ov-bar-cpu');
    } else {
      drawBar(cx - barW / 2, mem, 'ov-bar-mem');
    }
    const maxChars = top.length <= 3 ? 12 : top.length <= 5 ? 9 : 7;
    const shortName = n.name.length > maxChars ? n.name.slice(0, maxChars - 1) + '…' : n.name;
    const tx = svgEl('text', { class: 'ov-ax-txt', x: cx.toFixed(1), y: H - 10, 'text-anchor': 'middle' });
    tx.textContent = shortName;
    g.append(tx);
    const showTip = ev => {
      if (!tip) return;
      ui.ovHovering = true;
      tip.replaceChildren();
      const head = make('div', undefined, 'ov-tip-head');
      head.append(make('span', n.name));
      tip.append(head);
      const r1 = make('div', undefined, 'ov-tip-row');
      const l1 = make('span'); l1.append(make('i', '', 'ov-leg-dot is-cpu'), 'CPU');
      r1.append(l1, make('b', `${cpu.toFixed(1)}%${integer(n.hardware?.vcpu) ? ` (${n.hardware.vcpu}核)` : ''}`));
      const r2 = make('div', undefined, 'ov-tip-row');
      const l2 = make('span'); l2.append(make('i', '', 'ov-leg-dot is-mem'), '内存');
      const memSub = (Number.isFinite(n.metrics?.memory_used_bytes) && Number.isFinite(n.metrics?.memory_total_bytes)) ? ` · ${ovFmtGb(n.metrics.memory_used_bytes)}` : '';
      r2.append(l2, make('b', `${mem.toFixed(1)}%${memSub}`));
      tip.append(r1, r2);
      tip.hidden = false;
      const stage = $('ov-load-stage');
      if (stage) {
        const sr = stage.getBoundingClientRect();
        const px = ev ? (ev.clientX - sr.left) : (cx / W) * sr.width;
        const tw = tip.offsetWidth || 180;
        const left = px + 14 + tw > sr.width - 6 ? Math.max(6, px - tw - 14) : Math.max(6, px + 14);
        positionAdminElement(tip, { left: `${Math.round(left)}px` });
      }
    };
    g.addEventListener('pointerenter', showTip);
    g.addEventListener('pointermove', showTip);
    g.addEventListener('pointerleave', () => { ui.ovHovering = false; if (tip) tip.hidden = true; });
    g.addEventListener('focus', () => showTip(null));
    g.addEventListener('blur', () => { ui.ovHovering = false; if (tip) tip.hidden = true; });
    g.addEventListener('click', () => openHeartbeatHistory(n));
    g.addEventListener('keydown', ev => { if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); openHeartbeatHistory(n); } });
    svg.append(g);
  });
  box.append(svg);
}
function renderOverviewBwChart(list) {
  const box = $('ov-bw-chart');
  const tip = $('ov-bw-tip');
  if (!box) return;
  if (tip) tip.hidden = true;
  ui.ovBwModel = null;

  let curRx = 0, curTx = 0, hasCur = false;
  for (const n of list) {
    if (n.status === 'online' && n.metrics) {
      if (Number.isFinite(n.metrics.rx_bytes_per_second)) { curRx += n.metrics.rx_bytes_per_second; hasCur = true; }
      if (Number.isFinite(n.metrics.tx_bytes_per_second)) { curTx += n.metrics.tx_bytes_per_second; hasCur = true; }
    }
  }

  const ov = ui.overviewData;
  const step = Math.max(1, Number(ov?.step_seconds) || 5);
  const winSec = Number(ov?.window_seconds) || 300;

  const allowedIds = new Set(list.map(n => String(n.id)));
  const bwMap = ov?.bandwidth && typeof ov.bandwidth === 'object' ? ov.bandwidth : {};
  const bucketMap = new Map();
  for (const [nid, pts] of Object.entries(bwMap)) {
    if (!allowedIds.has(nid) || !Array.isArray(pts)) continue;
    const perNodeBucket = new Map();
    for (const pt of pts) {
      if (!Array.isArray(pt) || pt.length < 3) continue;
      const b = Math.floor(Number(pt[0]) / step) * step;
      if (!Number.isFinite(b) || b <= 0) continue;
      perNodeBucket.set(b, [Number(pt[1]) || 0, Number(pt[2]) || 0]);
    }
    for (const [b, [r, t]] of perNodeBucket.entries()) {
      const agg = bucketMap.get(b) || [0, 0];
      agg[0] += r;
      agg[1] += t;
      bucketMap.set(b, agg);
    }
  }
  const series = [...bucketMap.entries()].sort((a, b) => a[0] - b[0]).map(([at, [rx, tx]]) => ({ at, rx, tx }));
  if (!series.length && hasCur) {
    series.push({ at: Math.floor(Date.now() / 1000), rx: curRx, tx: curTx });
  }
  box.replaceChildren();
  if (!series.length) {
    box.append(make('div', ui.loaded ? '等待在线机器上报实时网络速率…' : '正在加载实时集群带宽…', 'ov-chart-empty'));
    return;
  }
  const W = 540, H = 230, L = 58, R = 16, T = 14, B = 32;
  const uw = W - L - R, uh = H - T - B;
  const maxVal = Math.max(...series.flatMap(p => [p.rx, p.tx]), 1024);
  const niceHi = (() => {
    const raw = maxVal * 1.22;
    const unit = raw >= 1048576 ? 1048576 : raw >= 1024 ? 1024 : 1;
    const scaled = raw / unit;
    const stepNice = scaled <= 2 ? 0.5 : scaled <= 10 ? 2 : scaled <= 50 ? 10 : scaled <= 200 ? 50 : 200;
    return Math.ceil(scaled / stepNice) * stepNice * unit;
  })();
  const tStart = series.length > 1 ? series[0].at : series[0].at - 60;
  const tEnd = series.length > 1 ? series[series.length - 1].at : series[0].at;
  const tSpan = Math.max(1, tEnd - tStart);
  const fx = at => series.length === 1 ? L + uw / 2 : L + ((at - tStart) / tSpan) * uw;
  const fy = v => T + uh - (Math.max(0, Math.min(niceHi, v)) / niceHi) * uh;

  const svg = svgEl('svg', { class: 'ov-svg', id: 'ov-bw-svg', viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': '实时集群带宽趋势图' });
  const defs = svgEl('defs');
  const mkGrad = (id, cls) => {
    const g = svgEl('linearGradient', { id, x1: 0, y1: 0, x2: 0, y2: 1 });
    g.append(svgEl('stop', { class: cls, offset: '0%', 'stop-opacity': '0.20' }));
    g.append(svgEl('stop', { class: cls, offset: '100%', 'stop-opacity': '0.01' }));
    return g;
  };
  defs.append(mkGrad('ov-grad-rx', 'ov-bw-rx'), mkGrad('ov-grad-tx', 'ov-bw-tx'));
  svg.append(defs);

  for (let i = 0; i <= 4; i++) {
    const v = (niceHi / 4) * i;
    const y = fy(v);
    svg.append(svgEl('line', { class: 'ov-grid-h', x1: L, y1: y.toFixed(1), x2: W - R, y2: y.toFixed(1) }));
    const lbl = svgEl('text', { class: 'ov-ax-txt', x: L - 6, y: (y + 3.5).toFixed(1), 'text-anchor': 'end' });
    lbl.textContent = v === 0 ? '0 B/s' : ovFmtRate(v);
    svg.append(lbl);
  }
  const xStops = series.length === 1 ? [[L + uw / 2, series[0].at, 'middle']] : [[L, tStart, 'start'], [L + uw / 2, Math.round((tStart + tEnd) / 2), 'middle'], [W - R, tEnd, 'end']];
  for (const [x, ep, anc] of xStops) {
    const lbl = svgEl('text', { class: 'ov-ax-txt', x: x.toFixed(1), y: H - 10, 'text-anchor': anc });
    lbl.textContent = ovClock(ep);
    svg.append(lbl);
  }
  const pts = series.map(p => ({ at: p.at, rx: p.rx, tx: p.tx, x: fx(p.at), yRx: fy(p.rx), yTx: fy(p.tx) }));
  if (pts.length > 1) {
    const rxPoly = pts.map(p => `${p.x.toFixed(1)},${p.yRx.toFixed(1)}`).join(' ');
    const txPoly = pts.map(p => `${p.x.toFixed(1)},${p.yTx.toFixed(1)}`).join(' ');
    const base = (T + uh).toFixed(1);
    svg.append(svgEl('polygon', { fill: 'url(#ov-grad-rx)', points: `${pts[0].x.toFixed(1)},${base} ${rxPoly} ${pts[pts.length - 1].x.toFixed(1)},${base}` }));
    svg.append(svgEl('polygon', { fill: 'url(#ov-grad-tx)', points: `${pts[0].x.toFixed(1)},${base} ${txPoly} ${pts[pts.length - 1].x.toFixed(1)},${base}` }));
    svg.append(svgEl('polyline', { class: 'ov-bw-rx', fill: 'none', 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round', points: rxPoly }));
    svg.append(svgEl('polyline', { class: 'ov-bw-tx', fill: 'none', 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round', points: txPoly }));
  } else {
    const p = pts[0];
    svg.append(svgEl('line', { class: 'ov-bw-rx', x1: L, y1: p.yRx.toFixed(1), x2: W - R, y2: p.yRx.toFixed(1), 'stroke-width': 1.5, 'stroke-dasharray': '4 3', opacity: 0.55 }));
    svg.append(svgEl('line', { class: 'ov-bw-tx', x1: L, y1: p.yTx.toFixed(1), x2: W - R, y2: p.yTx.toFixed(1), 'stroke-width': 1.5, 'stroke-dasharray': '4 3', opacity: 0.55 }));
    svg.append(svgEl('circle', { cx: p.x.toFixed(1), cy: p.yRx.toFixed(1), r: 4, class: 'ov-bw-dot ov-bw-rx', 'stroke-width': 2.2 }));
    svg.append(svgEl('circle', { cx: p.x.toFixed(1), cy: p.yTx.toFixed(1), r: 4, class: 'ov-bw-dot ov-bw-tx', 'stroke-width': 2.2 }));
  }
  const ch = svgEl('line', { class: 'ov-bw-ch', id: 'ov-bw-ch', x1: L, y1: T, x2: L, y2: T + uh });
  const dotsG = svgEl('g', { id: 'ov-bw-dots' });
  svg.append(ch, dotsG);
  ui.ovBwModel = { W, L, R, pts };

  const onMove = ev => {
    if (!ui.ovBwModel || !tip) return;
    const rect = svg.getBoundingClientRect();
    if (!rect.width) return;
    const sx = ((ev.clientX - rect.left) / rect.width) * W;
    if (sx < L - 6 || sx > W - R + 6) { onLeave(); return; }
    let best = pts[0], bestD = Infinity;
    for (const p of pts) {
      const d = Math.abs(p.x - sx);
      if (d < bestD) { bestD = d; best = p; }
    }
    ui.ovHovering = true;
    ch.setAttribute('x1', best.x.toFixed(1));
    ch.setAttribute('x2', best.x.toFixed(1));
    ch.classList.add('on');
    dotsG.replaceChildren(
      svgEl('circle', { cx: best.x.toFixed(1), cy: best.yRx.toFixed(1), r: 4, class: 'ov-bw-dot ov-bw-rx', 'stroke-width': 2.2 }),
      svgEl('circle', { cx: best.x.toFixed(1), cy: best.yTx.toFixed(1), r: 4, class: 'ov-bw-dot ov-bw-tx', 'stroke-width': 2.2 })
    );
    tip.replaceChildren();
    const hd = make('div', ovClock(best.at), 'ov-tip-head');
    const r1 = make('div', undefined, 'ov-tip-row');
    const l1 = make('span'); l1.append(make('i', '', 'ov-leg-dot is-rx'), '下行');
    r1.append(l1, make('b', ovFmtRate(best.rx)));
    const r2 = make('div', undefined, 'ov-tip-row');
    const l2 = make('span'); l2.append(make('i', '', 'ov-leg-dot is-tx'), '上行');
    r2.append(l2, make('b', ovFmtRate(best.tx)));
    const r3 = make('div', undefined, 'ov-tip-row');
    r3.append(make('span', '总计'), make('b', ovFmtRate(best.rx + best.tx)));
    tip.append(hd, r1, r2, r3);
    tip.hidden = false;
    const stage = $('ov-bw-stage');
    if (stage) {
      const sr = stage.getBoundingClientRect();
      const px = ev.clientX - sr.left;
      const tw = tip.offsetWidth || 175;
      const left = px + 14 + tw > sr.width - 6 ? Math.max(6, px - tw - 14) : Math.max(6, px + 14);
      positionAdminElement(tip, { left: `${Math.round(left)}px` });
    }
  };
  const onLeave = () => {
    ui.ovHovering = false;
    ch.classList.remove('on');
    dotsG.replaceChildren();
    if (tip) tip.hidden = true;
  };
  svg.addEventListener('pointermove', onMove);
  svg.addEventListener('pointerleave', onLeave);
  box.append(svg);
}
function nodeTotalTrafficPair(ts) {
  if (!ts) return [0, 0];
  const rx = Number.isFinite(ts.total_rx_bytes) ? Number(ts.total_rx_bytes) : (Number(ts.period_rx_bytes) || 0);
  const tx = Number.isFinite(ts.total_tx_bytes) ? Number(ts.total_tx_bytes) : (Number(ts.period_tx_bytes) || 0);
  return [rx, tx];
}
function renderOverviewTrafficRank(list) {
  const box = $('ov-traffic-list');
  const expBtn = $('ov-traffic-expand');
  if (!box) return;
  if (expBtn) expBtn.textContent = list.length ? `展开全部 (${list.length})` : '展开全部';
  if (!ui.ovTrafficManual) {
    const anyToday = list.some(n => ((n.traffic_summary?.today_rx_bytes || 0) + (n.traffic_summary?.today_tx_bytes || 0)) > 0);
    const anyTotal = list.some(n => { const [r, t] = nodeTotalTrafficPair(n.traffic_summary); return (r + t) > 0; });
    ui.ovTrafficWin = (!anyToday && anyTotal) ? 'total' : 'today';
  }
  if (ui.ovTrafficWin !== 'today' && ui.ovTrafficWin !== 'total') ui.ovTrafficWin = 'today';
  const win = ui.ovTrafficWin;
  document.querySelectorAll('[data-ov-traffic-win]').forEach(btn => {
    const on = btn.dataset.ovTrafficWin === win;
    btn.classList.toggle('on', on);
    btn.setAttribute('aria-pressed', String(on));
  });
  const winTxt = win === 'total' ? '历史总量' : '今日';

  const items = list.map(n => {
    const ts = n.traffic_summary || {};
    const [totRx, totTx] = nodeTotalTrafficPair(ts);
    const rx = win === 'total' ? totRx : (Number(ts.today_rx_bytes) || 0);
    const tx = win === 'total' ? totTx : (Number(ts.today_tx_bytes) || 0);
    const liveRate = (n.status === 'online' && n.metrics) ? ((Number(n.metrics.rx_bytes_per_second) || 0) + (Number(n.metrics.tx_bytes_per_second) || 0)) : 0;
    return { node: n, rx, tx, total: rx + tx, liveRate };
  });
  const sumAll = items.reduce((s, x) => s + x.total, 0);
  const useLive = sumAll <= 0;
  items.sort((a, b) => (useLive ? (b.liveRate - a.liveRate) : (b.total - a.total)) || a.node.id - b.node.id);
  const top = items.slice(0, 6);
  const maxRef = Math.max(...top.map(x => useLive ? x.liveRate : x.total), 1);

  box.replaceChildren();
  if (!top.length) {
    box.append(make('div', ui.loaded ? ovNoNodesText() : '正在加载流量排行…', 'ov-chart-empty'));
    return;
  }
  const frag = document.createDocumentFragment();
  top.forEach((it, idx) => {
    const val = useLive ? it.liveRate : it.total;
    const barPct = val > 0 ? Math.max(4, Math.min(100, (val / maxRef) * 100)) : 0;
    const row = make('button', undefined, 'ov-tr-item');
    row.type = 'button';
    row.title = useLive
      ? `${it.node.name} · 实时吞吐 ${ovFmtRate(it.liveRate)}`
      : `${it.node.name} · ${winTxt} ↓ ${ovFmtBytes(it.rx)} · ↑ ${ovFmtBytes(it.tx)}`;
    const topLine = make('div', undefined, 'ov-tr-top');
    const left = make('div', undefined, 'ov-tr-left');
    left.append(make('span', String(idx + 1), 'ov-tr-rank'), buildFlagElement(it.node), make('span', it.node.name, 'ov-tr-name'));
    if (it.node.traffic_quota?.exhausted) {
      left.append(make('span', '已停测', 'quota-tag is-exhausted'));
    }
    const right = make('div', undefined, 'ov-tr-val');
    if (useLive) {
      right.append(make('strong', val > 0 ? ovFmtRate(val) : '0 B/s'), make('small', '实时'));
    } else {
      right.append(make('strong', ovFmtBytes(it.total)));
    }
    topLine.append(left, right);
    row.append(topLine, pctBar('ov-tr-bar', 6, [[0, barPct, 'ov-tr-fill']]));
    row.addEventListener('click', () => openTrafficLedger(it.node.id));
    frag.append(row);
  });
  box.append(frag);
}
async function loadTrafficLedger() {
  const run = ++ui.ledgerRun;
  const data = await api(`/api/admin/traffic/daily?days=${ui.ledgerDays}`);
  if (run !== ui.ledgerRun) return;
  ui.ledgerData = data;
  if ($('traffic-ledger-dialog')?.open) renderTrafficLedger();
}
function openTrafficLedger(focusNodeId = 'all') {
  ui.ledgerSelected = integer(focusNodeId) ? focusNodeId : 'all';
  if ($('ledger-node-search')) $('ledger-node-search').value = ui.ledgerQuery;
  open('traffic-ledger-dialog');
  renderTrafficLedger();
  loadTrafficLedger().catch(report);
}
function renderTrafficLedger() {
  const strip = $('ledger-summary-strip');
  const listEl = $('ledger-nodes-list');
  const tbody = $('ledger-daily-rows');
  const emptyEl = $('ledger-daily-empty');
  if (!strip || !listEl || !tbody) return;

  document.querySelectorAll('[data-ledger-days]').forEach(btn => {
    const on = Number(btn.dataset.ledgerDays) === ui.ledgerDays;
    btn.classList.toggle('on', on);
    btn.setAttribute('aria-pressed', String(on));
  });
  document.querySelectorAll('[data-ledger-sort]').forEach(btn => {
    const on = btn.dataset.ledgerSort === ui.ledgerSort;
    btn.classList.toggle('on', on);
    btn.setAttribute('aria-pressed', String(on));
  });

  const nodes = [...ui.nodes];
  let sumTodayRx = 0, sumTodayTx = 0, sumAllRx = 0, sumAllTx = 0, exhaustedCnt = 0, quotaCnt = 0;
  for (const n of nodes) {
    const ts = n.traffic_summary || {};
    sumTodayRx += Number(ts.today_rx_bytes) || 0;
    sumTodayTx += Number(ts.today_tx_bytes) || 0;
    const [ar, at] = nodeTotalTrafficPair(ts);
    sumAllRx += ar;
    sumAllTx += at;
    if (n.traffic_quota?.enabled) {
      quotaCnt++;
      if (n.traffic_quota.exhausted) exhaustedCnt++;
    }
  }
  if (ui.ledgerData) {
    sumTodayRx = Math.max(sumTodayRx, Number(ui.ledgerData.today_rx_bytes) || 0);
    sumTodayTx = Math.max(sumTodayTx, Number(ui.ledgerData.today_tx_bytes) || 0);
    sumAllRx = Math.max(sumAllRx, Number(ui.ledgerData.total_rx_bytes) || 0);
    sumAllTx = Math.max(sumAllTx, Number(ui.ledgerData.total_tx_bytes) || 0);
  }
  const mkSumCard = (label, val, sub) => {
    const c = make('div', undefined, 'ledger-sum-card');
    c.append(make('span', label), make('strong', val), make('small', sub));
    return c;
  };
  strip.replaceChildren(
    mkSumCard('全站今日流量', ovFmtBytes(sumTodayRx + sumTodayTx), `↓ 下行 ${ovFmtBytes(sumTodayRx)} · ↑ 上行 ${ovFmtBytes(sumTodayTx)}`),
    mkSumCard('全站永久累计总量', ovFmtBytes(sumAllRx + sumAllTx), `↓ 下行 ${ovFmtBytes(sumAllRx)} · ↑ 上行 ${ovFmtBytes(sumAllTx)}`),
    mkSumCard('机器规模与配额保护', `${nodes.length} 台机器`, quotaCnt > 0 ? `${quotaCnt} 台已设限额${exhaustedCnt > 0 ? ` · ${exhaustedCnt} 台已耗尽停测` : ' · 运行正常'}` : '暂未设置单机流量限额')
  );

  const q = ui.ledgerQuery.trim().toLowerCase();
  const filtered = nodes.filter(n => !q || [n.name, n.provider, n.location, n.group_name].some(v => text(v).toLowerCase().includes(q)));
  filtered.sort((a, b) => {
    const tsa = a.traffic_summary || {}, tsb = b.traffic_summary || {};
    if (ui.ledgerSort === 'quota') {
      const pa = a.traffic_quota?.enabled ? Number(a.traffic_quota.usage_pct || 0) : -1;
      const pb = b.traffic_quota?.enabled ? Number(b.traffic_quota.usage_pct || 0) : -1;
      if (pb !== pa) return pb - pa;
    } else if (ui.ledgerSort === 'total') {
      const [ar, at] = nodeTotalTrafficPair(tsa);
      const [br, bt] = nodeTotalTrafficPair(tsb);
      if ((br + bt) !== (ar + at)) return (br + bt) - (ar + at);
    } else {
      const da = (Number(tsa.today_rx_bytes) || 0) + (Number(tsa.today_tx_bytes) || 0);
      const db = (Number(tsb.today_rx_bytes) || 0) + (Number(tsb.today_tx_bytes) || 0);
      if (db !== da) return db - da;
    }
    const [ar, at] = nodeTotalTrafficPair(tsa);
    const [br, bt] = nodeTotalTrafficPair(tsb);
    return (br + bt) - (ar + at) || a.id - b.id;
  });

  if (ui.ledgerSelected !== 'all' && !nodes.some(n => n.id === ui.ledgerSelected)) {
    ui.ledgerSelected = 'all';
  }

  listEl.replaceChildren();
  const nFrag = document.createDocumentFragment();
  const allBtn = make('button', undefined, 'ledger-node-btn' + (ui.ledgerSelected === 'all' ? ' on' : ''));
  allBtn.type = 'button';
  const allTop = make('div', undefined, 'ledger-node-top');
  const allName = make('div', undefined, 'ledger-node-name');
  allName.append(make('span', '🌐'), make('span', `全站按日汇总（${nodes.length} 台）`));
  allTop.append(allName, make('span', ovFmtBytes(ui.ledgerSort === 'total' ? (sumAllRx + sumAllTx) : (sumTodayRx + sumTodayTx)), 'ledger-node-val'));
  const allSub = make('div', undefined, 'ledger-node-sub');
  allSub.append(make('span', `今日 ${ovFmtBytes(sumTodayRx + sumTodayTx)}`), make('span', `总量 ${ovFmtBytes(sumAllRx + sumAllTx)}`));
  allBtn.append(allTop, allSub);
  allBtn.addEventListener('click', () => { ui.ledgerSelected = 'all'; renderTrafficLedger(); });
  nFrag.append(allBtn);

  for (const n of filtered) {
    const ts = n.traffic_summary || {};
    const dTot = (Number(ts.today_rx_bytes) || 0) + (Number(ts.today_tx_bytes) || 0);
    const [ar, at] = nodeTotalTrafficPair(ts);
    const gTot = ar + at;
    const qt = n.traffic_quota;
    const btn = make('button', undefined, 'ledger-node-btn' + (ui.ledgerSelected === n.id ? ' on' : ''));
    btn.type = 'button';
    const top = make('div', undefined, 'ledger-node-top');
    const nm = make('div', undefined, 'ledger-node-name');
    nm.append(buildFlagElement(n), make('span', n.name));
    const mainVal = ui.ledgerSort === 'total' ? ovFmtBytes(gTot) : (ui.ledgerSort === 'quota' && qt?.enabled ? `${Number(qt.usage_pct || 0).toFixed(1)}%` : ovFmtBytes(dTot));
    top.append(nm, make('span', mainVal, 'ledger-node-val'));
    const subLine = make('div', undefined, 'ledger-node-sub');
    subLine.append(make('span', `今日 ${ovFmtBytes(dTot)}`), make('span', `总量 ${ovFmtBytes(gTot)}`));
    btn.append(top, subLine);
    if (qt?.enabled) {
      const qLine = make('div', undefined, 'ledger-node-sub');
      const qCls = qt.exhausted ? 'quota-tag is-exhausted' : (qt.warn_reached ? 'quota-tag is-warn' : 'quota-tag');
      const qLbl = `${qt.exhausted ? '🛑 已停测 ' : ''}配额 ${fmtQuotaBytes(qt.used_bytes || 0)} / ${fmtQuotaBytes(qt.limit_bytes || 0)} (${Number(qt.usage_pct || 0).toFixed(0)}%)`;
      qLine.append(make('span', qLbl, qCls));
      btn.append(qLine);
    }
    btn.addEventListener('click', () => { ui.ledgerSelected = n.id; renderTrafficLedger(); });
    nFrag.append(btn);
  }
  listEl.append(nFrag);

  const titleEl = $('ledger-detail-title');
  const metaEl = $('ledger-detail-meta');
  const extraTh = $('ledger-col-extra');
  const btnHist = $('ledger-open-history');
  const btnEdit = $('ledger-open-edit');

  const selNode = ui.ledgerSelected === 'all' ? null : nodes.find(n => n.id === ui.ledgerSelected);
  let dayRows = [];
  if (!selNode) {
    if (titleEl) titleEl.textContent = '全站按日流量汇总';
    if (metaEl) metaEl.textContent = `今日 ${ovFmtBytes(sumTodayRx + sumTodayTx)} · 历史累计总量 ${ovFmtBytes(sumAllRx + sumAllTx)}`;
    if (extraTh) extraTh.textContent = '当日上报机器数';
    if (btnHist) btnHist.hidden = true;
    if (btnEdit) btnEdit.hidden = true;
    dayRows = Array.isArray(ui.ledgerData?.daily_totals) ? ui.ledgerData.daily_totals : [];
  } else {
    const ts = selNode.traffic_summary || {};
    const [ar, at] = nodeTotalTrafficPair(ts);
    const dTot = (Number(ts.today_rx_bytes) || 0) + (Number(ts.today_tx_bytes) || 0);
    const qt = selNode.traffic_quota;
    if (titleEl) titleEl.textContent = `${selNode.name} · 每日流量明细`;
    const qtDesc = qt?.enabled ? ` · 本周期配额 ${fmtQuotaBytes(qt.used_bytes || 0)} / ${fmtQuotaBytes(qt.limit_bytes || 0)} (${Number(qt.usage_pct || 0).toFixed(1)}%${qt.exhausted ? ' · 已停测' : ''})` : '';
    if (metaEl) metaEl.textContent = `今日 ${ovFmtBytes(dTot)} · 永久总量 ${ovFmtBytes(ar + at)}（↓ ${ovFmtBytes(ar)} / ↑ ${ovFmtBytes(at)}）${qtDesc}`;
    if (extraTh) extraTh.textContent = '当日峰值速率';
    if (btnHist) {
      btnHist.hidden = false;
      btnHist.onclick = () => { close('traffic-ledger-dialog'); openHeartbeatHistory(selNode); };
    }
    if (btnEdit) {
      btnEdit.hidden = false;
      btnEdit.onclick = () => { close('traffic-ledger-dialog'); editNode(selNode); };
    }
    const map = ui.ledgerData?.node_daily;
    dayRows = (map && Array.isArray(map[String(selNode.id)])) ? map[String(selNode.id)] : [];
  }

  tbody.replaceChildren();
  if (!ui.ledgerData) {
    empty(emptyEl, '正在读取每日流量账本…');
    return;
  }
  if (!dayRows.length) {
    empty(emptyEl, selNode ? `「${selNode.name}」暂未产生每日流量记录，收到心跳采样后会自动按日记入。` : '暂无每日流量记录。');
    return;
  }
  empty(emptyEl, '');
  const maxDayTot = Math.max(...dayRows.map(r => Number(r.total_bytes) || 0), 1);
  const dFrag = document.createDocumentFragment();
  for (const r of dayRows) {
    const tr = make('tr');
    const tot = Number(r.total_bytes) || 0;
    const rx = Number(r.rx_bytes) || 0;
    const tx = Number(r.tx_bytes) || 0;
    const pct = tot > 0 ? Math.max(3, Math.min(100, (tot / maxDayTot) * 100)) : 0;
    const isToday = ui.ledgerData?.today && r.date === ui.ledgerData.today;
    const dateTd = make('td', isToday ? `${r.date}（今日）` : r.date, 'ledger-num');
    const totTd = make('td');
    const totWrap = make('div', undefined, 'ledger-day-tot');
    totWrap.append(make('strong', ovFmtBytes(tot)));
    totWrap.append(pctBar('ledger-day-bar', 5, [[0, pct, 'ledger-day-bar-fill']]));
    totTd.append(totWrap);
    const rxTd = make('td', `↓ ${ovFmtBytes(rx)}`, 'ledger-num is-rx');
    const txTd = make('td', `↑ ${ovFmtBytes(tx)}`, 'ledger-num is-tx');
    let extraTxt = '—';
    if (!selNode) {
      extraTxt = `${Number(r.node_count) || 0} 台机器`;
    } else {
      const pkParts = [];
      if (Number.isFinite(r.peak_rx_bps)) pkParts.push(`↓ ${ovFmtShortRate(r.peak_rx_bps)}`);
      if (Number.isFinite(r.peak_tx_bps)) pkParts.push(`↑ ${ovFmtShortRate(r.peak_tx_bps)}`);
      extraTxt = pkParts.join(' · ') || '—';
    }
    const extraTd = make('td', extraTxt, 'ledger-num muted');
    tr.append(dateTd, totTd, rxTd, txTd, extraTd);
    dFrag.append(tr);
  }
  tbody.append(dFrag);
}
function renderOverviewRegions(list) {
  const box = $('ov-region-box');
  if (!box) return;
  box.replaceChildren();
  if (!list.length) {
    box.append(make('div', ui.loaded ? ovNoNodesText() : '正在加载地区分布…', 'ov-chart-empty'));
    return;
  }
  const byCode = new Map();
  for (const n of list) {
    const code = resolveCountryCode(n) || 'UN';
    let rec = byCode.get(code);
    if (!rec) {
      rec = { code, label: code === 'UN' ? '未知地区' : (COUNTRY_LABELS[code] || code), total: 0, online: 0, sampleNode: n };
      byCode.set(code, rec);
    }
    rec.total++;
    if (n.status === 'online') rec.online++;
  }
  const entries = [...byCode.values()].sort((a, b) => b.total - a.total || b.online - a.online || a.code.localeCompare(b.code));
  const totalNodes = list.length;
  // At most six slices, each its own tone: past six, the smaller regions share the last, lightest one.
  const named = entries.length > OV_DONUT_TONES ? entries.slice(0, OV_DONUT_TONES - 1) : entries;
  const rest = entries.length > OV_DONUT_TONES ? entries.slice(OV_DONUT_TONES - 1) : [];
  const toggleRest = () => { ui.ovRegionMore = !ui.ovRegionMore; renderOverviewRegions(list); };
  const slices = named.map((rec, idx) => ({ label: rec.label, total: rec.total, online: rec.online, tone: ovTone(idx), act: () => jumpRegion(rec) }));
  if (rest.length) slices.push({
    label: `其他 ${rest.length} 个地区`,
    total: rest.reduce((s, r) => s + r.total, 0),
    online: rest.reduce((s, r) => s + r.online, 0),
    tone: ovTone(OV_DONUT_TONES - 1),
    act: toggleRest
  });
  const offText = s => (s.total > s.online ? `${s.total - s.online} 台离线` : '');

  const donutWrap = make('div', undefined, 'ov-donut-wrap');
  const svg = svgEl('svg', { class: 'ov-donut-svg', viewBox: '0 0 188 188', role: 'img', 'aria-label': `共分布于 ${entries.length} 个地区` });
  const cx = 94, cy = 94, r = 68, sw = 22;
  const polar = (deg) => {
    const rad = (deg - 90) * Math.PI / 180;
    return [cx + r * Math.cos(rad), cy + r * Math.sin(rad)];
  };
  const jumpRegion = rec => {
    $('node-search').value = '';
    ui.nodeStatus = 'all';
    $('publication-filter').value = 'all';
    const gf = $('group-filter');
    const optVal = 'group:' + rec.label;
    if (gf && [...gf.options].some(o => o.value === optVal)) {
      gf.value = optVal;
    } else {
      if (gf) gf.value = 'all';
      $('node-search').value = rec.code === 'UN' ? '' : rec.label;
    }
    setView('nodes', true);
    renderNodes();
  };
  const sliceTitle = s => [s.label, `${s.total} 台`, offText(s)].filter(Boolean).join(' · ');
  if (slices.length === 1) {
    const ring = svgEl('circle', { class: 'ov-donut-arc ' + slices[0].tone, cx, cy, r, 'stroke-width': sw });
    const titleEl = svgEl('title');
    titleEl.textContent = sliceTitle(slices[0]);
    ring.append(titleEl);
    ring.addEventListener('click', slices[0].act);
    svg.append(ring);
  } else {
    let curDeg = 0;
    const gap = 2.6;
    for (const s of slices) {
      const span = (s.total / totalNodes) * 360;
      const start = curDeg + gap / 2;
      const end = curDeg + span - gap / 2;
      curDeg += span;
      if (end <= start) continue;
      const [x1, y1] = polar(start);
      const [x2, y2] = polar(end);
      const large = (end - start) > 180 ? 1 : 0;
      const p = svgEl('path', {
        class: 'ov-donut-arc ' + s.tone,
        d: `M ${x1.toFixed(2)} ${y1.toFixed(2)} A ${r} ${r} 0 ${large} 1 ${x2.toFixed(2)} ${y2.toFixed(2)}`,
        'stroke-width': sw
      });
      const titleEl = svgEl('title');
      titleEl.textContent = sliceTitle(s);
      p.append(titleEl);
      p.addEventListener('click', s.act);
      svg.append(p);
    }
  }
  const center = make('div', undefined, 'ov-donut-center');
  center.append(make('strong', String(entries.length)), make('span', '个地区'));
  donutWrap.append(svg, center);

  const regionRow = (s, opts) => {
    const btn = make('button', undefined, 'ov-region-row' + (opts.sub ? ' is-sub' : ''));
    btn.type = 'button';
    const left = make('span', undefined, 'ov-region-l');
    if (opts.tone) {
      const swSvg = svgEl('svg', { class: 'ov-region-swatch', viewBox: '0 0 8 8', 'aria-hidden': 'true' });
      swSvg.append(svgEl('circle', { class: opts.tone, cx: 4, cy: 4, r: 4 }));
      left.append(swSvg);
    }
    if (opts.flagNode) left.append(buildFlagElement(opts.flagNode));
    left.append(make('span', s.label, 'ov-region-name'));
    const right = make('span', undefined, 'ov-region-r');
    const off = offText(s);
    if (off) right.append(make('small', off));
    right.append(make('strong', `${s.total} 台`));
    if (opts.more) {
      btn.setAttribute('aria-expanded', String(Boolean(ui.ovRegionMore)));
      right.append(make('span', undefined, 'ov-region-chev'));
    }
    btn.append(left, right);
    btn.addEventListener('click', s.act);
    return btn;
  };
  const listEl = make('div', undefined, 'ov-region-list');
  named.forEach((rec, idx) => listEl.append(regionRow({ ...slices[idx] }, { tone: slices[idx].tone, flagNode: rec.sampleNode })));
  if (rest.length) {
    listEl.append(regionRow(slices[slices.length - 1], { tone: slices[slices.length - 1].tone, more: true }));
    if (ui.ovRegionMore) for (const rec of rest) listEl.append(regionRow({ label: rec.label, total: rec.total, online: rec.online, act: () => jumpRegion(rec) }, { sub: true, flagNode: rec.sampleNode }));
  }
  box.append(donutWrap, listEl);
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
  for (const s of statusNames.keys()) {
    const count = ui.nodes.filter(n => n.status === s).length;
    $('stat-' + s).textContent = ui.loaded ? String(count) : '—';
    $('stat-' + s).parentElement.classList.toggle('is-zero', ui.loaded && !count);
  }
  $('stat-total').textContent = ui.loaded ? String(ui.nodes.length) : '—';
  document.querySelectorAll('#stats [data-open-status]').forEach(btn => {
    btn.classList.toggle('is-active', btn.dataset.openStatus === ui.nodeStatus);
  });
  updateSidebarStats();
}
function overview() {
  renderNodesSummary();
  renderOverviewDashboard();
}
