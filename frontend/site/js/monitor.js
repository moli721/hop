'use strict';
/* Komari-inspired multi-layout real-time server & latency pulse board (#monitor).
 * Zero inline style="..." attributes (strictly compliant with CSP style-src 'self').
 * Never exposes expires_at, IPs, hostnames or credentials.
 */
(function () {
  const esc = liveEsc;
  const KM_PREFS_KEY = 'hop.live.monitor.v1';
  const INLINE_PROVS = new Set(['四川', '北京', '上海', '广东']);
  const LATENCY_SORTS = ['rtt', 'loss'];

  const km = {
    layout: 'detail',     // 'detail' (Fig 4) | 'standard' (Fig 5) | 'mini' (Fig 1/2) | 'list' (Fig 3)
    regionFilter: '',     // '' = all, or 2-letter uppercase country/region code e.g. 'HK', 'US', 'SG'
    q: '',
    sort: 'default',
    sortDir: 'desc',
    customMode: 'auto',   // 'auto' (respect node overview_latency.mode==='custom') | 'custom' (any bound custom) | 'cn' (always CN 3-carrier)
    openMenu: '',         // '' | 'prov' | 'sort' | 'lat'
    regionPulses: new Map(), // `${region}|${family}` -> { at, data: { [nid]: { '电信': [[rtt,loss],...] } } }
  };

  const LAYOUTS = [['detail', '详细'], ['standard', '标准'], ['mini', '迷你'], ['list', '列表']];
  const svg = d => `<svg viewBox="0 0 16 16" width="14" height="14" fill="currentColor" aria-hidden="true">${d}</svg>`;
  const LAYOUT_ICONS = {
    detail: svg('<rect x="1.5" y="1.5" width="5.5" height="5.5" rx="1.4"/><rect x="9" y="1.5" width="5.5" height="5.5" rx="1.4"/><rect x="1.5" y="9" width="5.5" height="5.5" rx="1.4"/><rect x="9" y="9" width="5.5" height="5.5" rx="1.4"/>'),
    standard: svg('<rect x="1.5" y="2.5" width="5.5" height="4.5" rx="1.2"/><rect x="9" y="2.5" width="5.5" height="4.5" rx="1.2"/><rect x="1.5" y="9" width="5.5" height="4.5" rx="1.2"/><rect x="9" y="9" width="5.5" height="4.5" rx="1.2"/>'),
    mini: svg('<rect x="1.5" y="1.5" width="3.5" height="3.5" rx="1"/><rect x="6.25" y="1.5" width="3.5" height="3.5" rx="1"/><rect x="11" y="1.5" width="3.5" height="3.5" rx="1"/><rect x="1.5" y="6.25" width="3.5" height="3.5" rx="1"/><rect x="6.25" y="6.25" width="3.5" height="3.5" rx="1"/><rect x="11" y="6.25" width="3.5" height="3.5" rx="1"/><rect x="1.5" y="11" width="3.5" height="3.5" rx="1"/><rect x="6.25" y="11" width="3.5" height="3.5" rx="1"/><rect x="11" y="11" width="3.5" height="3.5" rx="1"/>'),
    list: svg('<rect x="1.5" y="2.5" width="13" height="2" rx="1"/><rect x="1.5" y="7" width="13" height="2" rx="1"/><rect x="1.5" y="11.5" width="13" height="2" rx="1"/>'),
  };
  const PIN_ICON = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 21s-6.5-5.6-6.5-11a6.5 6.5 0 0 1 13 0c0 5.4-6.5 11-6.5 11Z"/><circle cx="12" cy="10" r="2.3"/></svg>';
  const CUSTOM_MODES = [['auto', '自动'], ['custom', '自定义目标'], ['cn', '国内三网']];

  const SORT_LABELS = {
    default: '默认',
    cpu: 'CPU',
    mem: '内存',
    disk: '磁盘',
    load: '负载',
    bw: '实时带宽',
    traffic: '累计流量',
    rtt: '网络延迟',
    loss: '丢包率',
    price: '月均价格',
    name: '节点名称',
  };
  try {
    const raw = JSON.parse(localStorage.getItem(KM_PREFS_KEY) || 'null') || {};
    if (LAYOUTS.some(([key]) => key === raw.layout)) km.layout = raw.layout;
    if (Object.hasOwn(SORT_LABELS, raw.sort)) km.sort = raw.sort;
    if (['asc', 'desc'].includes(raw.sortDir)) km.sortDir = raw.sortDir;
    if (CUSTOM_MODES.some(([key]) => key === raw.customMode)) km.customMode = raw.customMode;
  } catch {}
  function savePrefs() {
    const { layout, sort, sortDir, customMode } = km;
    try { localStorage.setItem(KM_PREFS_KEY, JSON.stringify({ layout, sort, sortDir, customMode })); } catch {}
  }

  /* ---------- Figures ---------- */
  // Three significant digits at most, as the cards are narrow.
  const shortNum = v => v.toFixed(v >= 100 ? 0 : v >= 10 ? 1 : 2);
  function splitBytesParts(bytes, rate = false) {
    const units = ['B', 'KB', 'MB', 'GB', 'TB', ...(rate ? [] : ['PB'])];
    let i = 0;
    let v = isNum(bytes) && bytes > 0 ? bytes : 0;
    while (v >= 1024 && i < units.length - 1) {
      v /= 1024;
      i++;
    }
    return { num: i ? shortNum(v) : String(Math.round(v)), unit: units[i] + (rate ? '/s' : '') };
  }
  function fmtBytes(bytes, rate = false) {
    const p = splitBytesParts(bytes, rate);
    return `${p.num} ${p.unit}`;
  }
  const fmtRate = bps => fmtBytes(bps, true);

  function fmtCapPair(used, total) {
    if (!isNum(used) || !(total > 0)) return '未采集';
    const gb = total >= 1073741824;
    const fmt = v => (gb ? `${shortNum(v / 1073741824)} GB` : `${(v / 1048576).toFixed(v >= 104857600 ? 0 : 1)} MB`);
    return `${fmt(used)} / ${fmt(total)}`;
  }

  function fmtUptime(n) {
    const sec = n.uptime_seconds;
    if (n.status === 'offline') return '—';
    if (!isNum(sec)) return n.status === 'online' ? '在线' : '待上报';
    if (sec >= 86400) return `${Math.floor(sec / 86400)}天`;
    if (sec >= 3600) return `${Math.floor(sec / 3600)}小时`;
    return `${Math.max(1, Math.floor(sec / 60))}分钟`;
  }

  function fmtPct(pct, decimals = 1) {
    if (pct === null) return '—';
    const text = Math.min(100, pct).toFixed(decimals);
    return `${decimals === 1 && pct >= 10 ? text.replace(/\.0$/, '') : text}%`;
  }
  const fmtLoss = rate => (isNum(rate) ? `${rate.toFixed(1)}%` : '—');
  const fmtCny = v => `¥ ${v.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

  const pctOf = (used, total) => (isNum(used) && total > 0 ? Math.min(100, Math.max(0, (used / total) * 100)) : null);
  const byName = (a, b) => a.n.name.localeCompare(b.n.name, 'zh-CN');

  /* Bytes sent and received so far: ever, else this billing period, else today. */
  function nodeTotals(n) {
    const ts = n.traffic_summary || {};
    const total = dir => Math.max(0, [ts[`total_${dir}_bytes`], ts[`period_${dir}_bytes`]].find(isNum) ?? (ts[`today_${dir}_bytes`] || 0));
    return { tx: total('tx'), rx: total('rx') };
  }
  function nodeRates(n) {
    const rate = v => (n.status === 'online' && isNum(v) ? v : 0);
    return { tx: rate(n.metrics?.tx_bytes_per_second), rx: rate(n.metrics?.rx_bytes_per_second) };
  }
  /* CPU, memory, disk and load as the cards and the list show them. */
  function nodeMeters(n) {
    const m = n.status === 'offline' ? {} : n.metrics || {};
    const load = isNum(m.load_1) ? m.load_1 : null;
    return {
      cpu: { label: 'CPU', pct: isNum(m.cpu_percent) ? m.cpu_percent : null, spec: n.hardware?.vcpu ? `${n.hardware.vcpu} 核` : '' },
      mem: { label: '内存', pct: pctOf(m.memory_used_bytes, m.memory_total_bytes), spec: fmtCapPair(m.memory_used_bytes, m.memory_total_bytes) },
      disk: { label: '磁盘', pct: pctOf(m.root_disk_used_bytes, m.root_disk_total_bytes), spec: fmtCapPair(m.root_disk_used_bytes, m.root_disk_total_bytes) },
      load: { label: '负载', pct: load === null ? null : Math.min(100, (load / Math.max(1, Number(n.hardware?.vcpu) || 1)) * 100), spec: '1 分钟平均', text: load === null ? '—' : load.toFixed(2) },
    };
  }

  /* The flag beside the name already says the country; a text tag only when there is no flag. */
  function regionTag(n) {
    if (nodeCountryCode(n)) return '';
    const loc = displayLocation(n);
    const txt = n.group_name || (loc !== '—' ? loc : '');
    return txt ? `<span class="km-tag">${esc(txt.slice(0, 6))}</span>` : '';
  }
  function pricePill(n) {
    const price = n.price.trim().replace(/\s*\/\s*/g, '/');
    return price ? `<span class="km-price-pill">${esc(price)}</span>` : '';
  }

  /* ---------- Small graphics ---------- */
  /* Usage bar: track and fill share the height; widths are percent of the bar itself, so the
     rounded ends stay round at any card width. Zero draws no fill. tone: '' | 'warn' | 'bad'. */
  const METER_H = 6;
  function renderMeterSvg(pct, tone = pct >= 88 ? 'bad' : '') {
    const p = Math.min(100, Math.max(0, pct));
    const fill = p > 0
      ? `<rect class="km-meter-fill${tone ? ` is-${tone}` : ''}" x="0" y="0" width="${+p.toFixed(1)}%" height="${METER_H}" rx="${METER_H / 2}"/>`
      : '';
    return `<svg class="km-meter" height="${METER_H}" aria-hidden="true"><rect class="km-meter-track" x="0" y="0" width="100%" height="${METER_H}" rx="${METER_H / 2}"/>${fill}</svg>`;
  }

  /* Pure SVG flow dots between upload/download rates in detail card (Fig 4). */
  function renderRateFlowSvg(bps, dir) {
    const slots = 14;
    const step = 6.5;
    const w = slots * step;
    const active = typeof bps === 'number' && bps > 256;
    const litCount = !active ? 0 : bps >= 10 * 1048576 ? 14 : bps >= 1048576 ? 10 : bps >= 65536 ? 7 : bps >= 4096 ? 4 : 2;
    const circles = [];
    for (let i = 0; i < slots; i++) {
      const cx = (2 + i * step).toFixed(1);
      const idx = dir === 'up' ? i : (slots - 1 - i);
      const on = idx < litCount;
      circles.push(`<circle cx="${cx}" cy="3" r="${on ? '1.8' : '1.35'}" class="km-fdot${on ? ` is-on is-${dir}` : ''}"/>`);
    }
    return `<svg class="km-flow-svg" viewBox="0 0 ${w.toFixed(1)} 6" aria-hidden="true">${circles.join('')}</svg>`;
  }

  /* Classify one pulse sample [rtt_ms|null, loss_pct] into semantic color class. */
  function pulseTone([rtt, loss], mode) {
    if (rtt === null || loss >= 50) return 'is-bad';
    if (mode === 'loss') return loss >= 15 ? 'is-warn' : loss > 0 ? 'is-fair' : 'is-good';
    if (loss > 0) return loss >= 20 ? 'is-warn' : 'is-fair';
    return rtt < 110 ? 'is-good' : rtt < 195 ? 'is-fair' : rtt < 290 ? 'is-warn' : 'is-bad';
  }
  function rttTone(ms, failRate) {
    if (!isNum(ms)) return failRate >= 50 ? 'tone-bad' : 'tone-muted';
    if (failRate >= 25) return 'tone-bad';
    return ms < 110 ? 'tone-good' : ms < 195 ? 'tone-fair' : ms < 285 ? 'tone-warn' : 'tone-bad';
  }
  function lossTone(rate) {
    if (!isNum(rate)) return 'tone-muted';
    return rate <= 0.05 ? 'tone-good' : rate < 10 ? 'tone-fair' : rate < 25 ? 'tone-warn' : 'tone-bad';
  }

  /* One bar per sample, positioned in percent of the strip so nothing is stretched. */
  function renderPulseBarSvg(pulses, slots = 32, mode = 'net') {
    const shown = pulses.slice(-slots), padEmpty = slots - shown.length, step = 100 / slots;
    const bars = Array.from({ length: slots }, (_, i) => {
      const cls = i < padEmpty ? 'is-empty' : pulseTone(shown[i - padEmpty], mode);
      return `<rect x="${+(i * step).toFixed(3)}%" y="0" width="${+(step * 0.66).toFixed(3)}%" height="100%" rx="1.5" class="km-pbar ${cls}"/>`;
    });
    return `<svg class="km-pulses" aria-hidden="true">${bars.join('')}</svg>`;
  }

  /* Linux distribution colorful vector icons (Fig 3 list view & detail metadata). */
  function renderDistroIconSvg(osText) {
    const s = String(osText || '').toLowerCase();
    if (s.includes('debian')) {
      return `<svg class="km-os-ico is-debian" viewBox="0 0 20 20" width="15" height="15" aria-hidden="true"><circle cx="10" cy="10" r="8.5" fill="none" stroke="currentColor" stroke-width="1.5" stroke-opacity=".28"/><path d="M10.4 5.2c2.7 0 4.6 1.9 4.5 4.4-.1 2.4-2.1 4.1-4.3 3.9-1.9-.2-3.2-1.7-3-3.5.1-1.4 1.3-2.5 2.7-2.4 1.1.1 1.9 1 1.8 2-.1.8-.8 1.3-1.5 1.1" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round"/></svg>`;
    }
    if (s.includes('ubuntu')) {
      return `<svg class="km-os-ico is-ubuntu" viewBox="0 0 20 20" width="15" height="15" aria-hidden="true"><circle cx="10" cy="10" r="8.5" fill="currentColor" fill-opacity=".16"/><circle cx="10" cy="10" r="4.3" fill="none" stroke="currentColor" stroke-width="1.6" stroke-dasharray="6.2 2.8"/><circle cx="15.6" cy="10" r="1.45" fill="currentColor"/><circle cx="7.2" cy="5.2" r="1.45" fill="currentColor"/><circle cx="7.2" cy="14.8" r="1.45" fill="currentColor"/></svg>`;
    }
    if (s.includes('alpine')) {
      return `<svg class="km-os-ico is-alpine" viewBox="0 0 20 20" width="15" height="15" aria-hidden="true"><polygon points="10,2.2 17.6,6.6 17.6,13.4 10,17.8 2.4,13.4 2.4,6.6" fill="currentColor" fill-opacity=".15" stroke="currentColor" stroke-width="1.35"/><path d="M5.2 13.2L8.9 7.4l2.3 3.4 1.6-2.2 2.2 4.6Z" fill="currentColor"/></svg>`;
    }
    if (s.includes('rocky') || s.includes('alma')) {
      return `<svg class="km-os-ico is-rocky" viewBox="0 0 20 20" width="15" height="15" aria-hidden="true"><circle cx="10" cy="10" r="8" fill="currentColor" fill-opacity=".15" stroke="currentColor" stroke-width="1.4"/><path d="M5.5 13.8L9.6 8l2.5 3.1 2.6-2.7" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
    }
    if (s.includes('arch')) {
      return `<svg class="km-os-ico is-arch" viewBox="0 0 20 20" width="15" height="15" aria-hidden="true"><path d="M10 2.5L3.2 16.8l4.3-1.9c.5-1.6 1.3-2.6 2.5-2.6s2 1 2.5 2.6l4.3 1.9L10 2.5Z" fill="currentColor"/></svg>`;
    }
    if (s.includes('centos') || s.includes('fedora')) {
      return `<svg class="km-os-ico is-fedora" viewBox="0 0 20 20" width="15" height="15" aria-hidden="true"><rect x="3.2" y="3.2" width="13.6" height="13.6" rx="3.8" fill="currentColor" fill-opacity=".16" stroke="currentColor" stroke-width="1.4"/><circle cx="10" cy="10" r="3.2" fill="none" stroke="currentColor" stroke-width="1.6"/></svg>`;
    }
    return `<svg class="km-os-ico is-linux" viewBox="0 0 20 20" width="15" height="15" aria-hidden="true"><circle cx="10" cy="10" r="7.8" fill="currentColor" fill-opacity=".14" stroke="currentColor" stroke-width="1.4"/><circle cx="7.8" cy="8.2" r="1.1" fill="currentColor"/><circle cx="12.2" cy="8.2" r="1.1" fill="currentColor"/><path d="M7.4 12.2c1.5 1.3 3.7 1.3 5.2 0" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>`;
  }

  /* ---------- Latency of a machine ---------- */
  const shownPairs = () => (state.tempSite
    ? CARRIERS.map(carrier => ({ region: state.tempSite, carrier, name: state.tempSite + carrier }))
    : state.cnDisplayPairs.slice(0, 3));

  /* Pulses of provinces that /api/nodes does not carry. Live updates pass repaint=false: they
     redraw the board themselves and the next one shows what arrived. */
  function loadPulses(repaint) {
    const family = state.family.toLowerCase();
    for (const region of new Set(shownPairs().map(p => p.region))) {
      if (INLINE_PROVS.has(region)) continue;
      const key = `${region}|${family}`, before = km.regionPulses.get(key)?.data;
      cachedFetch(km.regionPulses, key, `/api/nodes/pulses?region=${encodeURIComponent(region)}&family=${family}`, 25000, false, d => d.pulses)
        .then(entry => { if (repaint && entry.data !== before && routeFromHash().view === 'monitor') patchLive(); });
    }
  }
  /* Append a fresh live latency observation to cached regionPulses if present. */
  function appendLiveRegionPulse(nodeId, region, carrier, family, pulse) {
    const entry = km.regionPulses.get(`${region}|${family}`);
    if (!entry?.data) return;
    entry.at = Date.now();
    const pulses = (entry.data[nodeId] ??= {})[carrier] ??= [];
    pulses.push(pulse);
    if (pulses.length > 32) pulses.shift();
  }

  /* Synthesize fallback pulses from 24h spark + fail_rate while on-demand pulses load or if raw window is empty. */
  function fallbackPulses(spark, lastMs, failRate) {
    const points = (spark || []).filter(isNum);
    if (points.length >= 2) {
      const count = Math.min(32, Math.max(points.length, 12));
      const out = Array.from({ length: count }, (_, i) => [points[Math.round((i / (count - 1)) * (points.length - 1))], 0]);
      if (lastMs !== null) out[count - 1] = [lastMs, 0];
      return out;
    }
    const dead = failRate >= 100;
    return lastMs !== null ? [[lastMs, dead ? 100 : 0]] : dead ? [[null, 100]] : [];
  }

  const hasCn = n => Boolean(n.cn_enabled) && state.cnDisplayPairs.length > 0;
  function usesCustom(n) {
    if (!nodeCustomList(n).length) return false;
    return !hasCn(n) || km.customMode === 'custom' || (km.customMode === 'auto' && n.overview_latency?.mode === 'custom');
  }
  const lacksIpv6 = n => state.family === 'IPv6' && hasCn(n) && !usesCustom(n) && nodeLacksIpv6(n);

  /* Up to three latency lines of a machine: its custom targets, or the checked province/carrier pairs. */
  function nodeLines(n) {
    const line = (label, stats, pulses, spark, extra) => {
      const ms = [stats?.last_ms, stats?.median_ms].find(isNum) ?? null, failRate = isNum(stats?.fail_rate) ? stats.fail_rate : null;
      return { label, ms, failRate, pulses: pulses?.length ? pulses : fallbackPulses(spark, ms, failRate), ...extra };
    };
    if (usesCustom(n)) {
      const list = nodeCustomList(n), pinned = list.filter(c => n.overview_latency?.target_ids.includes(c.target_id));
      return (pinned.length ? pinned : list).slice(0, 3).map(c =>
        line(c.name, c, c.pulses, c.spark, { note: (c.protocol || 'tcp').toUpperCase(), jump: `data-jump-custom="${n.id}"` }));
    }
    if (!hasCn(n)) return [];
    const family = state.family.toLowerCase();
    return shownPairs().map(({ region, carrier, name }) => {
      const slot = n.network_summary?.cn?.[region]?.[carrier]?.[family], route = slot?.route_label;
      const fetched = km.regionPulses.get(`${region}|${family}`)?.data?.[n.id]?.[carrier];
      return line(name, slot?.all, slot?.pulses?.length ? slot.pulses : fetched, slot?.spark,
        route ? { route, jump: `data-jump-route="${n.id}|${esc(region)}|${carrier}|${family}"` } : {});
    });
  }

  /* Pick representative best/summary line for Mini Card (Fig 1/2) & List Row (Fig 3). */
  function bestLine(n) {
    const none = { ms: null, failRate: null, pulses: [] };
    if (lacksIpv6(n)) return { ...none, noIpv6: true, tip: '该机器无可用公网 IPv6 出口（纯 IPv4 节点）' };
    const lines = nodeLines(n);
    if (!lines.length) return { ...none, tip: '选一个省份查看三网延迟' };
    const withData = lines.filter(l => l.ms !== null || l.failRate !== null || l.pulses.length);
    if (!withData.length) return { ...none, tip: '暂无延迟采样数据' };
    const best = withData.filter(l => l.ms !== null).sort((a, b) => a.ms - b.ms)[0] || withData[0];
    const losses = withData.map(l => l.failRate).filter(isNum);
    return {
      ms: best.ms,
      failRate: losses.length ? losses.reduce((sum, v) => sum + v, 0) / losses.length : null,
      pulses: best.pulses,
      tip: lines.map(l => `${l.label}${l.route ? ` ${l.route}` : ''}: ${l.ms !== null ? `${Math.round(l.ms)}ms` : '—'}${l.failRate !== null ? ` (${fmtLoss(l.failRate)})` : ''}`).join(' · '),
    };
  }

  /* ---------- Traffic and cost pages ---------- */
  const GO_ICON = '<svg class="km-top-go" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 6l6 6-6 6"/></svg>';
  // Today's traffic and peaks are counted per Beijing day on the server, so show its clock and date.
  const bjClock = sec => (sec > 0
    ? new Date(sec * 1000).toLocaleTimeString('zh-CN', { timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', hour12: false })
    : '');
  const bjToday = () => new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: 'long', day: 'numeric', weekday: 'short' }).format(new Date());
  const numCell = (label, main, sub = '') => `<td class="kmd-num" data-label="${label}"><b>${main}</b>${sub ? `<small>${sub}</small>` : ''}</td>`;

  /* `columns` is the head of the table; each row brings its own cells after the name. */
  function subPage(kind, hero, title, columns, rows, foot = '') {
    const body = state.nodes.length
      ? `<section class="kmd-hero${kind === 'cost' ? ' is-one' : ''}">${hero}</section>
      <div class="kmd-list-head"><h2>${title}</h2><span>${rows.length} 台</span></div>
      <div class="km-table-card"><table class="km-table kmd-table${kind === 'cost' ? ' is-cost' : ''}">
        <thead><tr><th class="km-th-node">机器</th>${columns.map(c => `<th>${c}</th>`).join('')}</tr></thead>
        <tbody>${rows.map(({ n, cells }) => `<tr class="km-trow kmd-row" data-kmd-href="#node/${n.id}">
          <td class="km-td-node"><a class="kmd-name" href="#node/${n.id}">${flag(n)}<strong>${esc(n.name)}</strong></a></td>
          ${cells}
        </tr>`).join('')}</tbody>
      </table></div>${foot}`
      : `<div class="km-empty"><h3>${state.loading ? '正在读取机器…' : '还没有公开的机器'}</h3></div>`;
    return `<div class="km-page kmd-page" id="km-sub-root" data-km-sub="${kind}">
      <div class="detail-top-bar kmd-top"><a href="#monitor" class="muted detail-back-link">← 返回监控</a></div>
      ${body}
    </div>`;
  }

  function renderTrafficDetail() {
    const list = state.nodes.map(n => {
      const ts = n.traffic_summary || {}, tot = nodeTotals(n);
      const peak = dir => (isNum(ts[`peak_${dir}_bps`]) ? { n, bps: ts[`peak_${dir}_bps`], at: ts[`peak_${dir}_at`] } : null);
      return { n, up: ts.today_tx_bytes || 0, dn: ts.today_rx_bytes || 0, peakUp: peak('tx'), peakDn: peak('rx'), total: tot.tx + tot.rx };
    });
    const rows = [...list].sort((a, b) => (b.up + b.dn) - (a.up + a.dn) || b.total - a.total || byName(a, b));
    const sum = key => list.reduce((total, r) => total + r[key], 0);
    const top = key => list.map(r => r[key]).reduce((best, p) => (p && !(best?.bps >= p.bps) ? p : best), null);
    const today = splitBytesParts(sum('up') + sum('dn'));
    const peakLine = (dir, p) => `<div class="kmd-peak"><span>${dir}</span><b>${p ? fmtRate(p.bps) : '—'}</b><small>${p ? esc([p.n.name, bjClock(p.at)].filter(Boolean).join(' · ')) : '今天还没有数据'}</small></div>`;
    const peakCell = (label, p) => numCell(label, p ? fmtRate(p.bps) : '—', p ? bjClock(p.at) : '');
    const hero = `<article class="km-top-card kmd-card">
          <div class="km-top-head"><span>今日流量</span><span class="kmd-meta">${bjToday()}</span></div>
          <div class="km-top-val"><strong>${today.num}</strong><small>${today.unit}</small></div>
          <div class="km-top-sub">↑ ${fmtBytes(sum('up'))} · ↓ ${fmtBytes(sum('dn'))}</div>
        </article>
        <article class="km-top-card kmd-card">
          <div class="km-top-head"><span>今日峰值</span></div>
          <div class="kmd-peaks">${peakLine('↑ 上行', top('peakUp'))}${peakLine('↓ 下行', top('peakDn'))}</div>
        </article>`;
    return subPage('traffic', hero, '机器明细', ['今日流量', '上行峰值', '下行峰值', '累计流量'], rows.map(r => ({
      n: r.n,
      cells: numCell('今日流量', fmtBytes(r.up + r.dn), `↑ ${fmtBytes(r.up)} · ↓ ${fmtBytes(r.dn)}`) + peakCell('上行峰值', r.peakUp) + peakCell('下行峰值', r.peakDn) + numCell('累计流量', fmtBytes(r.total)),
    })));
  }

  /* What the machines cost a month in CNY, and how many are paid, free or have no price. */
  function monthlyCost() {
    const prices = state.nodes.map(n => livePriceMonthlyCny(n.price));
    return {
      month: prices.reduce((sum, v) => sum + (v || 0), 0),
      paid: prices.filter(v => v > 0).length,
      free: prices.filter(v => v === 0).length,
      unpriced: prices.filter(v => v === null).length,
    };
  }

  function renderCostDetail() {
    const { month, paid, free, unpriced } = monthlyCost();
    const list = state.nodes.map(n => ({ n, cny: livePriceMonthlyCny(n.price) })).sort((a, b) => (b.cny ?? -1) - (a.cny ?? -1) || byName(a, b));
    const rates = new Map(state.nodes.filter(n => livePriceMonthlyCny(n.price) > 0).map(n => livePriceCurrency(n.price)).filter(Boolean).map(c => [c.code, c.rate]));
    const [whole, cents] = month.toFixed(2).split('.');
    const facts = [['每年', fmtCny(month * 12)], ['付费', `${paid} 台`]];
    if (free) facts.push(['免费', `${free} 台`]);
    if (unpriced) facts.push(['未标价', `${unpriced} 台`]);
    const shareCell = cny => {
      if (!(cny > 0)) return numCell('占比', '—');
      const pct = cny / month * 100;
      return `<td class="kmd-num" data-label="占比"><span class="kmd-share"><svg class="kmd-bar" viewBox="0 0 100 6" preserveAspectRatio="none" aria-hidden="true"><rect width="100" height="6" rx="3"/><rect class="is-fill" width="${Math.max(2, pct).toFixed(1)}" height="6" rx="3"/></svg><b>${pct.toFixed(1)}%</b></span></td>`;
    };
    const priceCell = ({ n, cny }) => (cny === 0
      ? '<td class="kmd-num" data-label="价格"><span class="kmd-free">免费</span></td>'
      : numCell('价格', esc(n.price || '—')));
    const hero = `<article class="km-top-card kmd-card kmd-cost">
          <div>
            <div class="km-top-head"><span>每月费用</span></div>
            <div class="km-top-val kmd-money"><small>¥</small><strong>${Number(whole).toLocaleString('zh-CN')}</strong><small>.${cents}</small></div>
          </div>
          <dl class="kmd-facts">${facts.map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join('')}</dl>
        </article>`;
    const note = rates.size ? `<div class="kmd-note"><span>汇率</span><span>${[...rates].map(([c, v]) => `${c} ¥${v.toFixed(v < 0.1 ? 3 : 2)}`).join(' · ')}</span></div>` : '';
    return subPage('cost', hero, '费用明细', ['价格', '折合每月', '占比'], list.map(r => ({
      n: r.n,
      cells: priceCell(r) + numCell('折合每月', r.cny > 0 ? fmtCny(r.cny) : '—') + shareCell(r.cny),
    })), note);
  }

  /* ---------- Board ---------- */
  /* Top 4 Komari Summary Cards (Online Nodes | Live Bandwidth | Cumulative Traffic | Asset Overview). */
  function renderTopSummary() {
    const { nodes } = state, online = nodes.filter(n => n.status === 'online').length, offline = nodes.length - online;
    const sum = pick => nodes.reduce((total, n) => total + pick(n), 0);
    const tx = sum(n => nodeRates(n).tx), rx = sum(n => nodeRates(n).rx);
    const totTx = sum(n => nodeTotals(n).tx), totRx = sum(n => nodeTotals(n).rx);
    const today = sum(n => (n.traffic_summary?.today_rx_bytes || 0) + (n.traffic_summary?.today_tx_bytes || 0));
    const bw = splitBytesParts(tx + rx, true), traffic = splitBytesParts(totRx + totTx);
    // Monthly total in CNY at live rates: the one figure no machine card shows.
    const { month, paid, free } = monthlyCost();
    return `<section class="km-top-grid" id="km-top-summary" aria-label="总览">
      <article class="km-top-card" data-km-top="online">
        <div class="km-top-head" data-km-slot="top-online-head"><span>在线机器</span>${offline ? `<em class="km-top-tag tone-bad">${offline} 台离线</em>` : ''}</div>
        <div class="km-top-val" data-km-slot="top-online-val"><strong>${online}</strong><small>/ ${nodes.length}</small></div>
      </article>
      <article class="km-top-card" data-km-top="bw">
        <div class="km-top-head"><span>实时带宽</span></div>
        <div class="km-top-val" data-km-slot="top-bw-val"><strong>${bw.num}</strong><small>${bw.unit}</small></div>
        <div class="km-top-foot" data-km-slot="top-bw-foot"><span class="km-top-sub"><span>↑ ${fmtRate(tx)}</span> · <span>↓ ${fmtRate(rx)}</span></span></div>
      </article>
      <a class="km-top-card is-link" data-km-top="traffic" href="#monitor/traffic">
        <div class="km-top-head"><span>累计流量</span>${GO_ICON}</div>
        <div class="km-top-val" data-km-slot="top-tr-val"><strong>${traffic.num}</strong><small>${traffic.unit}</small></div>
        <div class="km-top-foot" data-km-slot="top-tr-foot"><span class="km-top-sub"><span>↑ ${fmtBytes(totTx)}</span> · <span>↓ ${fmtBytes(totRx)}</span></span>${today > 0 ? `<b class="km-top-state">今日 ${fmtBytes(today)}</b>` : ''}</div>
      </a>
      <a class="km-top-card is-link" data-km-top="asset" href="#monitor/cost">
        <div class="km-top-head"><span>每月费用</span>${GO_ICON}</div>
        <div class="km-top-val" data-km-slot="top-asset-val"><strong>${paid || free ? fmtCny(month) : '—'}</strong></div>
      </a>
    </section>`;
  }

  const countryOf = n => nodeCountryCode(n).toUpperCase();
  function buildRegions() {
    const byCode = new Map();
    for (const n of state.nodes) {
      const code = countryOf(n);
      if (!code) continue;
      const item = byCode.get(code) || { code, count: 0, sample: n };
      item.count++;
      byCode.set(code, item);
    }
    return [...byCode.values()].sort((a, b) => b.count - a.count || a.code.localeCompare(b.code));
  }

  /* What each order compares; a machine without the figure goes last whichever way it is sorted. */
  const SORT_VALUES = {
    cpu: n => n.metrics?.cpu_percent,
    mem: n => pctOf(n.metrics?.memory_used_bytes, n.metrics?.memory_total_bytes),
    disk: n => pctOf(n.metrics?.root_disk_used_bytes, n.metrics?.root_disk_total_bytes),
    load: n => n.metrics?.load_1,
    bw: n => {
      const { rx_bytes_per_second: rx, tx_bytes_per_second: tx } = (n.status === 'online' && n.metrics) || {};
      return isNum(rx) || isNum(tx) ? (rx || 0) + (tx || 0) : null;
    },
    traffic: n => nodeTotals(n).tx + nodeTotals(n).rx,
    rtt: n => bestLine(n).ms,
    loss: n => bestLine(n).failRate,
    price: n => livePriceMonthlyCny(n.price),
    name: n => n.name,
  };
  function boardNodes() {
    const words = km.q.trim().toLowerCase().split(/\s+/);
    const found = state.nodes.filter(n => {
      if (km.regionFilter && countryOf(n) !== km.regionFilter) return false;
      const text = [n.name, n.provider, n.group_name, n.os, n.location, n.price, displayLocation(n), nodeCountryLabel(n), nodeCountryCode(n)].join(' ').toLowerCase();
      return words.every(w => text.includes(w));
    });
    if (km.sort === 'default') return found;
    const sign = km.sortDir === 'asc' ? 1 : -1;
    const keyed = found.map(n => ({ n, v: SORT_VALUES[km.sort](n) ?? '' }));
    const missing = keyed.filter(x => x.v === ''), valid = keyed.filter(x => x.v !== '');
    valid.sort((a, b) => (km.sort === 'name'
      ? sign * a.v.localeCompare(b.v, 'zh-CN', { numeric: true })
      : sign * (a.v - b.v) || a.n.id - b.n.id));
    return [...valid, ...missing].map(x => x.n);
  }

  /* A toolbar button and the menu it opens. */
  function menuButton(menu, active, label, popover, title = '') {
    const open = km.openMenu === menu;
    return `<div class="km-dd-wrap">
      <button type="button" class="km-ctl-btn${active ? ' is-active' : ''}${open ? ' is-open' : ''}" data-km-menu="${menu}" aria-expanded="${open}"${title ? ` title="${title}"` : ''}>${label}</button>
      ${open ? popover() : ''}
    </div>`;
  }
  function renderToolbar(regions) {
    if (!regions.some(r => r.code === km.regionFilter)) km.regionFilter = '';
    const { nodes, site, tempSite, cnDisplayPairs, cnDisplayProvinces } = state;
    const anyCustom = hasAnyCustomTasks(), anyCn = hasAnyCnActive();
    const sortKeys = Object.keys(SORT_LABELS).filter(k => anyCn || anyCustom || !LATENCY_SORTS.includes(k));
    if (!sortKeys.includes(km.sort)) km.sort = 'default';

    // Name the provinces the cards actually show (the first three checked pairs), not a count.
    const provLabel = tempSite || [...new Set(cnDisplayPairs.slice(0, 3).map(p => p.region))].join(' · ');
    const provMenu = menuButton('prov', false, `${PIN_ICON}<span>${esc(provLabel)}</span><span aria-hidden="true">▾</span>`,
      () => provincePopover('km-prov-pop', '选择监控省份', 'data-km-pick-prov', tempSite || (cnDisplayProvinces.length === 1 ? site : ''), { reset: tempSite && '恢复默认省份' }), '切换卡片上的三网省份');
    const familySeg = `<div class="km-fam-seg" role="group" aria-label="延迟地址族">
            <button type="button" class="${state.family === 'IPv4' ? 'on' : ''}" data-km-family="IPv4">v4</button>
            <button type="button" class="${state.family === 'IPv6' ? 'on' : ''}" data-km-family="IPv6">v6</button>
          </div>`;
    const sortLabel = SORT_LABELS[km.sort] + (km.sort === 'default' ? '' : km.sortDir === 'asc' ? ' ↑' : ' ↓');
    const sortMenu = menuButton('sort', km.sort !== 'default', `<span aria-hidden="true">⇅</span><span>${sortLabel}</span>`,
      () => `<div class="km-pop km-sort-pop" role="dialog" aria-label="监控排序">
          <div class="km-pop-head"><span>排序指标</span><button type="button" class="km-dir-btn" data-km-sort-dir>${km.sortDir === 'asc' ? '↑ 升序' : '↓ 降序'}</button></div>
          <div class="km-pop-chips">${sortKeys.map(k => `<button type="button" class="km-pchip${km.sort === k ? ' on' : ''}" data-km-sort="${k}">${SORT_LABELS[k]}</button>`).join('')}</div>
        </div>`);
    // Layout is used often, so it sits in the bar; which latency the cards show is rarely changed and stays in a menu.
    const latMenu = menuButton('lat', km.customMode !== 'auto', `<span>延迟 · ${CUSTOM_MODES.find(([key]) => key === km.customMode)[1]}</span><span aria-hidden="true">▾</span>`,
      () => `<div class="km-pop km-lat-pop" role="dialog" aria-label="卡片延迟">
          <div class="km-pop-chips">${CUSTOM_MODES.map(([key, lbl]) => `<button type="button" class="km-pchip${km.customMode === key ? ' on' : ''}" data-km-custom-mode="${key}" aria-pressed="${km.customMode === key}">${lbl}</button>`).join('')}</div>
        </div>`, '卡片上显示哪种延迟');
    const layoutSeg = `<div class="km-fam-seg km-layout-seg" role="group" aria-label="布局">${LAYOUTS.map(([key, lbl]) => `<button type="button" class="${km.layout === key ? 'on' : ''}" data-km-layout="${key}" aria-pressed="${km.layout === key}">${LAYOUT_ICONS[key]}<span>${lbl}</span></button>`).join('')}</div>`;
    const flagChip = (code, label, count) => `<button type="button" class="km-flag-chip${km.regionFilter === code ? ' on' : ''}" data-km-region="${code}">${label}<em>${count}</em></button>`;
    const flagChips = regions.length
      ? flagChip('', '<span>全部</span>', nodes.length) + regions.map(r => flagChip(r.code, `${flag(r.sample)}<span>${esc(nodeCountryLabel(r.sample))}</span>`, r.count)).join('')
      : '';

    return `<div class="km-toolbar">
      <div class="km-bar-top">
        <div class="km-actions">
          ${anyCn ? provMenu + familySeg : ''}
          ${sortMenu}
        </div>
        <div class="km-actions km-actions-end">${anyCustom && anyCn ? latMenu : ''}${layoutSeg}</div>
      </div>
      <div class="km-country-strip">
        <div class="km-flag-list">${flagChips}</div>
        <label class="km-search">
          <span aria-hidden="true">⌕</span>
          <input id="km-search-input" type="search" value="${esc(km.q)}" placeholder="搜索机器、地区或系统…" aria-label="搜索监控节点">
        </label>
      </div>
    </div>`;
  }

  /* ---------- Machine cards ---------- */
  /* Traffic allowance for the detail and standard cards. Never shows expires_at. Without a cap
     there is nothing to fill, so only the words remain. */
  function renderQuotaBlock({ traffic_quota: quota }) {
    if (!(quota?.limit_bytes > 0)) {
      return `<div class="km-quota is-unlimited" data-km-slot="quota"><div class="km-quota-top"><span class="km-quota-l">不限流量</span></div></div>`;
    }
    const reset = isNum(quota.days_left) ? ` · ${quota.days_left === 0 ? '今日重置' : `${quota.days_left}天后重置`}` : '';
    const tone = quota.usage_pct >= 85 ? 'bad' : quota.usage_pct >= 65 ? 'warn' : '';
    return `<div class="km-quota" data-km-slot="quota">
        <div class="km-quota-top"><span class="km-quota-l">剩余 ${fmtBytes(quota.remaining_bytes)}${reset}</span><span class="km-quota-r">${fmtBytes(quota.used_bytes)} / ${fmtBytes(quota.limit_bytes)}</span></div>
        ${renderMeterSvg(quota.usage_pct, tone)}
      </div>`;
  }

  /* 3-line latency & packet-loss pulse rows for Detail (Fig 4) & Standard (Fig 5) cards. */
  function renderPulseRows(n) {
    const lines = nodeLines(n);
    if (!lines.length) return `<div class="km-pulse-stack is-empty" data-km-slot="pulses"></div>`;
    if (lacksIpv6(n)) {
      return `<div class="km-pulse-stack is-nov6" data-km-slot="pulses">
        <div class="km-nov6-box" title="该机器无可用公网 IPv6 出口，国内三网仅支持 IPv4 观测">
          <div class="km-nov6-main"><span class="km-nov6-badge">无 IPv6</span><span class="km-nov6-txt">纯 IPv4 节点，无公网 IPv6 延迟数据</span></div>
          <button type="button" class="km-nov6-btn" data-km-family="IPv4">切换 v4</button>
        </div>
      </div>`;
    }
    return `<div class="km-pulse-stack" data-km-slot="pulses">${lines.map(l => {
      const measured = l.ms !== null, loss = fmtLoss(l.failRate);
      const tip = `${l.label}${l.route || l.note ? ` · ${l.route || l.note}` : ''}：延迟 ${measured ? `${l.ms.toFixed(1)} ms` : '未采集'} · 丢包 ${loss}`;
      const body = `
        <div class="km-pline-head">
          <span class="km-pline-name">${esc(l.label)}${l.route ? `<small>${esc(l.route)}</small>` : ''}</span>
          <span class="km-pline-ms ${rttTone(l.ms, l.failRate)}"><b>${measured ? Math.round(l.ms) : '—'}</b>${measured ? '<small>ms</small>' : ''}</span>
          <span class="km-pline-loss ${lossTone(l.failRate)}">${loss}</span>
        </div>
        ${renderPulseBarSvg(l.pulses)}
      `;
      return l.jump
        ? `<button type="button" class="km-pline is-clickable" ${l.jump} title="${esc(tip)}（点击查看详情）">${body}</button>`
        : `<div class="km-pline" title="${esc(tip)}">${body}</div>`;
    }).join('')}</div>`;
  }

  const STATUS = { online: ['is-online', '在线运行中'], offline: ['is-offline', '节点离线'], pending: ['is-pending', '等待心跳'] };
  const blockSlot = n => `<span class="km-off-slot" data-km-slot="block">${blockPillsHtml(n, true)}</span>`;
  const offlineSlot = n => `<span class="km-off-slot" data-km-slot="offline">${offlineTag(n)}</span>`;

  /* The shell of all three cards: header with badges, hardware, then the layout's own blocks. */
  function machineCard(kind, n, badges, blocks) {
    const [cls, tip] = STATUS[n.status];
    const specs = kind === 'detail', meters = nodeMeters(n);
    const hw = Object.entries(meters).map(([key, m]) => `<div class="km-hw-item">
        <div class="km-hw-top"><span class="km-hw-lbl"><i class="km-hw-dot tone-${key}"></i>${m.label}</span><b>${m.text || fmtPct(m.pct, specs && key !== 'disk' ? 2 : 1)}</b></div>
        ${specs ? `<small class="km-hw-sub">${n.status === 'offline' && (key === 'mem' || key === 'disk') ? '—' : m.spec}</small>` : ''}
        ${renderMeterSvg(m.pct)}
      </div>`).join('');
    return `<article class="km-card is-${kind}${n.status === 'offline' ? ' is-offline' : ''}" data-km-node="${n.id}">
      <div class="km-chead">
      <div class="km-chead-main">
        <a class="km-ctitle" href="#node/${n.id}" title="${esc(n.name)}">${flag(n)}<strong>${esc(n.name)}</strong></a>
        ${offlineSlot(n)}
        <div class="km-copts">
          <a class="km-ico-link" href="#node/${n.id}/perf" title="查看性能与历史负载趋势" aria-label="性能趋势"><svg viewBox="0 0 18 18" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="M2.5 3v12h13"/><polyline points="5 11.5 8 8.2 10.8 10.2 14.5 5.5"/></svg></a>
          <span class="km-st-ring ${cls}" data-km-slot="status-ring" title="${tip}" aria-label="${tip}"><i></i></span>
        </div>
      </div>
      <div class="km-cbadges">${badges}${blockSlot(n)}</div>
    </div>
      <div class="km-hw-grid${specs ? ' has-specs' : ''}" data-km-slot="hw">${hw}</div>
      ${blocks}
    </article>`;
  }

  /* Layout 1: Detail 4-Column Card (Fig 4). */
  function renderDetailCard(n) {
    const rates = nodeRates(n), totals = nodeTotals(n), price = pricePill(n);
    const rateBox = (cls, arrow, bps, totalLabel, total) => {
      const p = splitBytesParts(bps, true);
      return `<div class="km-rate-box">
          <div class="km-rate-line"><span class="km-dir is-${cls}">${arrow}</span><strong class="km-rate-num">${p.num}<small>${p.unit}</small></strong></div>
          <div class="km-flow-row">${renderRateFlowSvg(bps, cls)}</div>
          <div class="km-tot-line"><span class="km-tot-lbl is-${cls}">⊕ ${totalLabel}</span><b>${fmtBytes(total)}</b></div>
        </div>`;
    };
    return machineCard('detail', n, `${regionTag(n)}${n.os ? `<span class="km-tag is-subtle">${esc(n.os)}</span>` : ''}`, `<div class="km-net-hero" data-km-slot="net">
      <div class="km-rate-cols">
        ${rateBox('up', '↑ 上行', rates.tx, '出站', totals.tx)}
        ${rateBox('dn', '↓ 下行', rates.rx, '入站', totals.rx)}
      </div>
    </div>
      ${renderQuotaBlock(n)}
      ${renderPulseRows(n)}
      <div class="km-cfoot" data-km-slot="foot">
      <div class="km-cfoot-top">
        <span class="km-up-meta">↻ 在线 <b class="tone-info">${fmtUptime(n)}</b></span>
        <a class="km-detail-jump" href="#node/${n.id}">详情 ›</a>
      </div>
      ${price && `<div class="km-cfoot-tags">${price}</div>`}
    </div>`);
  }

  /* Layout 2: Standard Compact 4-Column Card (Fig 5). */
  function renderStandardCard(n) {
    const rates = nodeRates(n), totals = nodeTotals(n);
    return machineCard('standard', n, regionTag(n), `<div class="km-std-net" data-km-slot="net">
      <div class="km-std-col">
        <span class="is-up">↑ <b>${fmtRate(rates.tx)}</b></span>
        <span class="is-dn">↓ <b>${fmtRate(rates.rx)}</b></span>
      </div>
      <div class="km-std-col">
        <span>↑ ${fmtBytes(totals.tx)}</span>
        <span>↓ ${fmtBytes(totals.rx)}</span>
      </div>
      <div class="km-std-col is-end">
        ${pricePill(n)}
        <span class="km-std-up" data-km-slot="uptime">在线 <b>${fmtUptime(n)}</b></span>
      </div>
    </div>
      ${renderQuotaBlock(n)}
      ${renderPulseRows(n)}`);
  }

  /* Layout 3: Mini 5-Column Card (Fig 1 Light & Fig 2 Dark). */
  function renderMiniCard(n) {
    const rates = nodeRates(n), totals = nodeTotals(n), best = bestLine(n);
    const netRow = (cls, arrow, bps, total) => `<div class="km-mini-net-row"><span class="is-${cls}">${arrow} <b>${fmtRate(bps)}</b></span><span>${arrow} <b>${fmtBytes(total)}</b></span></div>`;
    const pulses = best.noIpv6
      ? `<div class="km-mini-nov6" data-km-slot="pulses" title="${best.tip}">
          <span class="km-nov6-txt"><b>无 IPv6</b> · 纯 IPv4 节点</span>
          <button type="button" class="km-nov6-btn" data-km-family="IPv4">切回 v4</button>
        </div>`
      : `<a class="km-mini-pulses" href="#node/${n.id}/latency" data-km-slot="pulses" title="${esc(best.tip)} · 点击查看延迟详情">
          <div class="km-mp-col">
            <div class="km-mp-top"><span>◷ 延迟</span><b class="${rttTone(best.ms, best.failRate)}">${best.ms !== null ? `${Math.round(best.ms)}ms` : '—'}</b></div>
            ${renderPulseBarSvg(best.pulses, 16)}
          </div>
          <div class="km-mp-col">
            <div class="km-mp-top"><span>⚡ 丢包</span><b class="${lossTone(best.failRate)}">${fmtLoss(best.failRate)}</b></div>
            ${renderPulseBarSvg(best.pulses, 16, 'loss')}
          </div>
        </a>`;
    return machineCard('mini', n, pricePill(n) + regionTag(n), `<div class="km-mini-net" data-km-slot="net">
      ${netRow('up', '↑', rates.tx, totals.tx)}
      ${netRow('dn', '↓', rates.rx, totals.rx)}
    </div>
      ${pulses}`);
  }

  /* Layout 4: Compact Pulse List / Table (Fig 3). */
  function renderListRow(n) {
    const rates = nodeRates(n), totals = nodeTotals(n), quota = n.traffic_quota, best = bestLine(n), os = n.os || 'Linux';
    const meters = Object.entries(nodeMeters(n)).map(([key, m]) => `<td class="km-td-meter" data-km-slot="${key}"><b>${m.text || fmtPct(m.pct)}</b>${renderMeterSvg(m.pct)}</td>`).join('');
    const quotaBadge = quota?.limit_bytes > 0
      ? `<em class="km-tbl-qpct ${quota.usage_pct >= 85 ? 'tone-bad' : 'tone-good'}" title="已用 ${fmtBytes(quota.used_bytes)} / ${fmtBytes(quota.limit_bytes)}">${Math.round(quota.usage_pct)}%</em>`
      : '';
    const net = best.noIpv6
      ? `<span class="km-tbl-nov6" title="${best.tip}">无 IPv6</span>`
      : `<a class="km-tnet-box" href="#node/${n.id}/latency" title="${esc(best.tip)}"><b class="${rttTone(best.ms, best.failRate)}">${best.ms !== null ? `${Math.round(best.ms)}ms` : '—'}${best.failRate > 0 ? ` · ${fmtLoss(best.failRate)}` : ''}</b>${renderPulseBarSvg(best.pulses, 13)}</a>`;
    return `<tr class="km-trow${n.status === 'offline' ? ' is-offline' : ''}" data-km-node="${n.id}">
      <td class="km-td-node">
        <a class="km-tnode-link" href="#node/${n.id}" title="${esc(n.name)}">
          <div class="km-tnode-top"><i class="km-st-dot ${STATUS[n.status][0]}" data-km-slot="status-dot"></i>${flag(n)}<strong>${esc(n.name)}</strong>${offlineSlot(n)}</div>
          <div class="km-tnode-tags">${pricePill(n)}${regionTag(n)}</div>
        </a>
        ${blockSlot(n)}
      </td>
      <td class="km-td-os"><div class="km-os-cell">${renderDistroIconSvg(os)}<span>${esc(os)}</span></div></td>
      ${meters}
      <td class="km-td-rate" data-km-slot="rate"><span class="is-up">↑ ${fmtRate(rates.tx)}</span><span class="is-dn">↓ ${fmtRate(rates.rx)}</span></td>
      <td class="km-td-traffic" data-km-slot="traffic"><div class="km-ttr-wrap"><div class="km-ttr-nums"><span>↑ ${fmtBytes(totals.tx)}</span><span>↓ ${fmtBytes(totals.rx)}</span></div>${quotaBadge}</div></td>
      <td class="km-td-net" data-km-slot="pulses">${net}</td>
      <td class="km-td-up" data-km-slot="uptime"><b class="tone-info">${fmtUptime(n)}</b></td>
    </tr>`;
  }

  const RENDERERS = { detail: renderDetailCard, standard: renderStandardCard, mini: renderMiniCard, list: renderListRow };
  function renderBoardBody(rows) {
    if (!rows.length) {
      if (state.loading) return '<div class="km-empty"><h3>正在读取机器…</h3></div>';
      if (!state.nodes.length) return '<div class="km-empty"><h3>还没有公开的机器</h3></div>';
      return '<div class="km-empty"><h3>没有符合条件的机器</h3><p>换个关键词，或清除筛选查看全部。</p><button type="button" class="btn sm" data-km-clear-filters>清除筛选</button></div>';
    }
    const items = rows.map(RENDERERS[km.layout]).join('');
    if (km.layout !== 'list') return `<div class="km-grid is-${km.layout}">${items}</div>`;
    const heads = ['系统', 'CPU', '内存', '磁盘', '负载', '网速', '流量', '网络', '在线时长'].map(h => `<th>${h}</th>`).join('');
    return `<div class="km-table-card"><div class="km-table-scroll"><table class="km-table">
        <thead><tr><th class="km-th-node">节点</th>${heads}</tr></thead>
        <tbody>${items}</tbody>
      </table></div></div>`;
  }

  const SUB_PAGES = { traffic: renderTrafficDetail, cost: renderCostDetail };
  function render() {
    const { sub } = routeFromHash();
    if (sub) return SUB_PAGES[sub]();
    const rows = boardNodes();
    loadPulses(true);
    return `<div class="km-page" id="km-monitor-root">
      ${renderTopSummary()}
      ${renderToolbar(buildRegions())}
      <div id="km-board-body">${renderBoardBody(rows)}</div>
    </div>`;
  }

  /* Flicker-free 5-second in-place DOM patching when /api/nodes/live arrives! */
  function parseElement(html) {
    const tpl = document.createElement('template');
    tpl.innerHTML = html.trim();
    return tpl.content.firstElementChild;
  }
  function patchSlots(cur, html) {
    const next = parseElement(html);
    cur.className = next.className;
    for (const slot of next.querySelectorAll('[data-km-slot]')) {
      const old = cur.querySelector(`[data-km-slot="${slot.dataset.kmSlot}"]`);
      for (const key of ['className', 'title', 'innerHTML']) if (old[key] !== slot[key]) old[key] = slot[key];
    }
  }
  /* Returns false when the board is not on screen. */
  function patchLive() {
    const subRoot = live$('km-sub-root');
    if (subRoot) {
      const next = parseElement(SUB_PAGES[subRoot.dataset.kmSub]());
      if (next.innerHTML !== subRoot.innerHTML) subRoot.innerHTML = next.innerHTML;
      return true;
    }
    const board = live$('km-board-body');
    if (!board) return false;
    loadPulses(false);
    patchSlots(live$('km-top-summary'), renderTopSummary());
    const rows = boardNodes(), cards = [...board.querySelectorAll('[data-km-node]')];
    const sameOrder = cards.length === rows.length && cards.every((el, i) => Number(el.dataset.kmNode) === rows[i].id);
    if (!sameOrder && !km.openMenu && document.activeElement?.id !== 'km-search-input') {
      board.innerHTML = renderBoardBody(rows);
      return true;
    }
    for (const el of cards) {
      const n = rows.find(row => row.id === Number(el.dataset.kmNode));
      if (n) patchSlots(el, RENDERERS[km.layout](n));
    }
    return true;
  }

  /* ---------- Controls: the page redraws after each of these that does not return false ---------- */
  const clicks = {
    kmMenu(v) { km.openMenu = km.openMenu === v ? '' : v; },
    kmLayout(v) {
      if (km.layout === v) return false;
      km.layout = v;
      km.openMenu = '';
      savePrefs();
    },
    kmRegion(v) { km.regionFilter = v; km.openMenu = ''; },
    kmPickProv(v) { km.openMenu = ''; chooseProvince(v); },
    kmFamily(v) { chooseSetting('family', v); },
    kmCustomMode(v) { km.customMode = v; km.openMenu = ''; savePrefs(); },
    kmClearFilters() { km.q = ''; km.regionFilter = ''; },
    kmSort(v) {
      if (km.sort === v && v !== 'default') km.sortDir = km.sortDir === 'desc' ? 'asc' : 'desc';
      else {
        km.sort = v;
        km.sortDir = ['rtt', 'price', 'name'].includes(v) ? 'asc' : 'desc';
      }
      km.openMenu = '';
      savePrefs();
    },
    kmSortDir() {
      km.sortDir = km.sortDir === 'desc' ? 'asc' : 'desc';
      if (km.sort === 'default') km.sort = 'cpu';
      savePrefs();
    },
  };
  /* A click outside the open menu closes it. Returns true when that is all the click does: links
     and this page's own controls still work. */
  function closeOutside(target) {
    if (!km.openMenu || target.closest('.km-dd-wrap')) return false;
    km.openMenu = '';
    if (Object.keys(target.closest('button')?.dataset || {}).some(name => Object.hasOwn(clicks, name))) return false;
    document.querySelectorAll('#km-monitor-root .km-prov-pop, #km-monitor-root .km-pop').forEach(el => el.remove());
    document.querySelectorAll('#km-monitor-root .km-ctl-btn.is-open').forEach(el => {
      el.classList.remove('is-open');
      el.setAttribute('aria-expanded', 'false');
    });
    return !target.closest('a[href], [data-theme-toggle], [data-live-nav]');
  }
  function handleInput(input) {
    if (input.id !== 'km-search-input') return false;
    km.q = input.value;
    live$('km-board-body').innerHTML = renderBoardBody(boardNodes());
    return true;
  }
  function closeMenus() {
    const wasOpen = Boolean(km.openMenu);
    km.openMenu = '';
    return wasOpen;
  }

  window.LiveMonitor = { state: km, render, patchLive, bestLine, clicks, closeOutside, handleInput, closeMenus, appendLiveRegionPulse };
})();
