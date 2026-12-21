'use strict';
/* Komari-inspired multi-layout real-time server & latency pulse board (#monitor).
 * Zero inline style="..." attributes (strictly compliant with CSP style-src 'self').
 * Never exposes expires_at, IPs, hostnames or credentials.
 */
(function () {
  const KM_PREFS_KEY = 'pulse.live.monitor.v1';
  const INLINE_PROVS = new Set(['四川', '北京', '上海', '广东']);
  const ALLOWED_LAYOUTS = new Set(['detail', 'standard', 'mini', 'list']);
  const ALLOWED_SORTS = new Set(['default', 'cpu', 'mem', 'disk', 'load', 'bw', 'traffic', 'rtt', 'loss', 'price', 'name']);

  const km = {
    layout: 'detail',     // 'detail' (Fig 4) | 'standard' (Fig 5) | 'mini' (Fig 1/2) | 'list' (Fig 3)
    regionFilter: '',     // '' = all, or 2-letter uppercase country/region code e.g. 'HK', 'US', 'SG'
    q: '',
    sort: 'default',
    sortDir: 'desc',
    preferCustom: true,   // Use custom task pulses when a node pins custom overview or user toggles
    customMode: 'auto',   // 'auto' (respect node overview_latency.mode==='custom') | 'custom' (any bound custom) | 'cn' (always CN 3-carrier)
    openMenu: '',         // '' | 'prov' | 'sort'
    regionPulses: new Map(), // key `${region}|${family}` -> { loading, data: { [nid]: { '电信': [[rtt,loss],...] } } }
  };

  function loadPrefs() {
    try {
      const raw = JSON.parse(localStorage.getItem(KM_PREFS_KEY) || 'null');
      if (!raw || typeof raw !== 'object') return;
      if (ALLOWED_LAYOUTS.has(raw.layout)) km.layout = raw.layout;
      if (ALLOWED_SORTS.has(raw.sort)) km.sort = raw.sort;
      if (raw.sortDir === 'asc' || raw.sortDir === 'desc') km.sortDir = raw.sortDir;
      if (['auto', 'custom', 'cn'].includes(raw.customMode)) km.customMode = raw.customMode;
    } catch {}
  }

  function savePrefs() {
    try {
      localStorage.setItem(KM_PREFS_KEY, JSON.stringify({
        layout: km.layout,
        sort: km.sort,
        sortDir: km.sortDir,
        customMode: km.customMode,
      }));
    } catch {}
  }

  loadPrefs();

  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  function splitBytesParts(bytes, rate = false) {
    if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes < 0) {
      return { num: '0', unit: rate ? 'B/s' : 'B' };
    }
    const units = rate ? ['B/s', 'KB/s', 'MB/s', 'GB/s', 'TB/s'] : ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
    let i = 0;
    let v = bytes;
    while (v >= 1024 && i < units.length - 1) {
      v /= 1024;
      i++;
    }
    const num = i === 0 ? String(Math.round(v)) : v >= 100 ? v.toFixed(0) : v >= 10 ? v.toFixed(1) : v.toFixed(2);
    return { num, unit: units[i] };
  }

  function fmtBytes(bytes, rate = false) {
    if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes < 0) return rate ? '0 B/s' : '0 B';
    const p = splitBytesParts(bytes, rate);
    return `${p.num} ${p.unit}`;
  }

  function fmtCapPair(used, total) {
    if (!Number.isFinite(used) || !Number.isFinite(total) || total <= 0) return '未采集';
    if (total >= 1073741824) {
      const ug = used / 1073741824;
      const tg = total / 1073741824;
      const fmtG = x => (x >= 100 ? x.toFixed(0) : x >= 10 ? x.toFixed(1) : x.toFixed(2));
      return `${fmtG(ug)} GB / ${fmtG(tg)} GB`;
    }
    const um = used / 1048576;
    const tm = total / 1048576;
    return `${um >= 100 ? um.toFixed(0) : um.toFixed(1)} MB / ${tm >= 100 ? tm.toFixed(0) : tm.toFixed(1)} MB`;
  }

  function fmtUptime(sec, status) {
    if (status === 'offline') return '—';
    if (typeof sec !== 'number' || !Number.isFinite(sec) || sec < 0) return status === 'online' ? '在线' : '待上报';
    const days = Math.floor(sec / 86400);
    if (days >= 1) return `${days}天`;
    const hours = Math.floor(sec / 3600);
    if (hours >= 1) return `${hours}小时`;
    const mins = Math.max(1, Math.floor(sec / 60));
    return `${mins}分钟`;
  }

  function fmtPctCompact(pct, decimals = 1) {
    if (typeof pct !== 'number' || !Number.isFinite(pct) || pct < 0) return '—';
    const clamped = Math.min(100, Math.max(0, pct));
    if (decimals === 0) return `${Math.round(clamped)}%`;
    return clamped >= 10 && decimals === 1 ? `${clamped.toFixed(1).replace(/\.0$/, '')}%` : `${clamped.toFixed(decimals)}%`;
  }

  function pctOf(used, total) {
    return Number.isFinite(used) && Number.isFinite(total) && total > 0
      ? Math.min(100, Math.max(0, (used / total) * 100))
      : null;
  }

  function nodeLoadPct(n) {
    const l = n.metrics?.load_1;
    if (typeof l !== 'number' || !Number.isFinite(l) || l < 0) return null;
    const cores = Math.max(1, Number(n.hardware?.vcpu) || 1);
    return Math.min(100, (l / cores) * 100);
  }

  function nodeTotals(n) {
    const ts = n.traffic_summary || {};
    const tx = Number.isFinite(ts.total_tx_bytes) ? ts.total_tx_bytes : (Number.isFinite(ts.period_tx_bytes) ? ts.period_tx_bytes : (ts.today_tx_bytes || 0));
    const rx = Number.isFinite(ts.total_rx_bytes) ? ts.total_rx_bytes : (Number.isFinite(ts.period_rx_bytes) ? ts.period_rx_bytes : (ts.today_rx_bytes || 0));
    return { tx: Math.max(0, tx), rx: Math.max(0, rx) };
  }

  /* The flag beside the name already says the country; a text tag only when there is no flag. */
  function regionTag(n, ctx) {
    if (ctx.nodeCountryCode(n)) return '';
    const g = (n.group_name || '').trim();
    const loc = (ctx.displayLocation(n) || '').trim();
    const txt = g || (loc && loc !== '—' ? loc : '');
    return txt ? `<span class="km-tag">${esc(txt.slice(0, 6))}</span>` : '';
  }

  function cleanPriceTag(priceRaw) {
    const s = typeof priceRaw === 'string' ? priceRaw.trim() : '';
    if (!s) return '';
    return s.replace(/\s*\/\s*/g, '/');
  }

  /* Usage bar: track and fill share the height; widths are percent of the bar itself, so the
     rounded ends stay round at any card width. Zero draws no fill. tone: '' | 'warn' | 'bad'. */
  const METER_H = 6;
  function renderMeterSvg(pct, tone = '') {
    const p = typeof pct === 'number' && Number.isFinite(pct) ? Math.min(100, Math.max(0, pct)) : 0;
    const fill = p > 0
      ? `<rect class="km-meter-fill${tone ? ` is-${tone}` : ''}" x="0" y="0" width="${+p.toFixed(1)}%" height="${METER_H}" rx="${METER_H / 2}"/>`
      : '';
    return `<svg class="km-meter" height="${METER_H}" aria-hidden="true"><rect class="km-meter-track" x="0" y="0" width="100%" height="${METER_H}" rx="${METER_H / 2}"/>${fill}</svg>`;
  }
  const usageTone = pct => (typeof pct === 'number' && pct >= 88 ? 'bad' : '');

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
  function classifyPulseTone(pt, mode = 'net') {
    if (!Array.isArray(pt) || pt.length < 2) return 'is-empty';
    const rtt = pt[0];
    const loss = typeof pt[1] === 'number' ? pt[1] : 0;
    if (mode === 'loss') {
      if (rtt === null || loss >= 50) return 'is-bad';
      if (loss >= 15) return 'is-warn';
      if (loss > 0) return 'is-fair';
      return 'is-good';
    }
    if (rtt === null || loss >= 50) return 'is-bad';
    if (loss > 0) return loss >= 20 ? 'is-warn' : 'is-fair';
    if (typeof rtt !== 'number' || !Number.isFinite(rtt)) return 'is-empty';
    if (rtt < 110) return 'is-good';
    if (rtt < 195) return 'is-fair';
    if (rtt < 290) return 'is-warn';
    return 'is-bad';
  }

  function rttToneClass(ms, failRate) {
    if (ms === null || ms === undefined || !Number.isFinite(ms)) return (typeof failRate === 'number' && failRate >= 50) ? 'tone-bad' : 'tone-muted';
    if (typeof failRate === 'number' && failRate >= 25) return 'tone-bad';
    if (ms < 110) return 'tone-good';
    if (ms < 195) return 'tone-fair';
    if (ms < 285) return 'tone-warn';
    return 'tone-bad';
  }

  function lossToneClass(fr) {
    if (fr === null || fr === undefined || !Number.isFinite(fr)) return 'tone-muted';
    if (fr <= 0.05) return 'tone-good';
    if (fr < 10) return 'tone-fair';
    if (fr < 25) return 'tone-warn';
    return 'tone-bad';
  }

  /* Synthesize fallback pulses from 24h spark + fail_rate while on-demand pulses load or if raw window is empty. */
  function fallbackPulsesFromSlot(spark, lastMs, failRate, slots) {
    const sp = Array.isArray(spark) ? spark.filter(x => typeof x === 'number' && Number.isFinite(x)) : [];
    if (!sp.length && (typeof lastMs !== 'number' || !Number.isFinite(lastMs)) && typeof failRate !== 'number') {
      return [];
    }
    const out = [];
    if (sp.length >= 2) {
      const count = Math.min(slots, Math.max(sp.length, 12));
      for (let i = 0; i < count; i++) {
        const idx = Math.min(sp.length - 1, Math.round((i / Math.max(1, count - 1)) * (sp.length - 1)));
        out.push([sp[idx], 0]);
      }
      if (typeof lastMs === 'number' && Number.isFinite(lastMs)) {
        out[out.length - 1] = [lastMs, 0];
      }
      return out;
    }
    if (typeof lastMs === 'number' && Number.isFinite(lastMs)) {
      return [[lastMs, typeof failRate === 'number' && failRate >= 100 ? 100 : 0]];
    }
    if (typeof failRate === 'number' && failRate >= 100) {
      return [[null, 100]];
    }
    return [];
  }

  /* One bar per sample, positioned in percent of the strip so nothing is stretched. */
  function renderPulseBarSvg(pulses, slots = 32, mode = 'net') {
    const arr = Array.isArray(pulses) ? pulses.slice(-slots) : [];
    const padEmpty = Math.max(0, slots - arr.length);
    const step = 100 / slots;
    const barW = +(step * 0.66).toFixed(3);
    const rects = [];
    for (let i = 0; i < slots; i++) {
      const x = +(i * step).toFixed(3);
      const cls = i < padEmpty ? 'is-empty' : classifyPulseTone(arr[i - padEmpty], mode);
      rects.push(`<rect x="${x}%" y="0" width="${barW}%" height="100%" rx="1.5" class="km-pbar ${cls}"/>`);
    }
    return `<svg class="km-pulses" aria-hidden="true">${rects.join('')}</svg>`;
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

  /* Ensure 32-slot pulses for non-inline provinces are fetched on demand. */
  const inflightRegions = new Set();
  async function ensureRegionPulses(region, family, onLoaded) {
    const fam = (family || 'IPv4').toLowerCase() === 'ipv6' ? 'ipv6' : 'ipv4';
    if (!region || INLINE_PROVS.has(region)) return;
    const key = `${region}|${fam}`;
    const cached = km.regionPulses.get(key);
    if (cached && Date.now() - cached.at < 25000) return;
    if (inflightRegions.has(key)) return;
    inflightRegions.add(key);
    try {
      const r = await fetch(`/api/nodes/pulses?region=${encodeURIComponent(region)}&family=${fam}`, {
        credentials: 'same-origin',
        cache: 'no-store',
        redirect: 'error',
      });
      if (!r.ok) return;
      const d = await r.json();
      if (d && d.pulses && typeof d.pulses === 'object') {
        km.regionPulses.set(key, { at: Date.now(), data: d.pulses });
        if (typeof onLoaded === 'function') onLoaded();
      }
    } catch {} finally {
      inflightRegions.delete(key);
    }
  }

  function ensureActivePulses(ctx, onLoaded) {
    const fam = ctx.state.family || 'IPv4';
    if (ctx.state.tempSite) {
      ensureRegionPulses(ctx.state.tempSite, fam, onLoaded);
      return;
    }
    const pairs = Array.isArray(ctx.state.cnDisplayPairs) ? ctx.state.cnDisplayPairs.slice(0, 3) : [];
    const seen = new Set();
    for (const p of pairs) {
      if (p.region && !seen.has(p.region)) {
        seen.add(p.region);
        ensureRegionPulses(p.region, fam, onLoaded);
      }
    }
  }

  /* Resolve the latency pulse lines for a node (checked CN 3-carrier items or bound custom tasks). */
  function resolveNodeLines(n, ctx) {
    const tempSite = ctx.state.tempSite || '';
    const cnPairs = Array.isArray(ctx.state.cnDisplayPairs) ? ctx.state.cnDisplayPairs : [];
    const nodeCnOn = Boolean(n.cn_enabled) && cnPairs.length > 0;
    const fam = (ctx.state.family || 'IPv4').toLowerCase() === 'ipv6' ? 'ipv6' : 'ipv4';
    const customList = Array.isArray(n.network_summary?.custom) ? n.network_summary.custom : [];
    const useCustom = customList.length > 0 && (
      !nodeCnOn ||
      km.customMode === 'custom' ||
      (km.customMode === 'auto' && n.overview_latency?.mode === 'custom')
    );

    if (useCustom) {
      const pinIds = Array.isArray(n.overview_latency?.target_ids) && n.overview_latency.target_ids.length
        ? n.overview_latency.target_ids
        : [];
      const pinSet = new Set(pinIds);
      let picked = pinSet.size ? customList.filter(c => pinSet.has(c.target_id)) : customList;
      if (!picked.length) picked = customList;
      return picked.slice(0, 3).map(c => {
        const ms = typeof c.last_ms === 'number' ? c.last_ms : (typeof c.median_ms === 'number' ? c.median_ms : null);
        const fr = typeof c.fail_rate === 'number' ? c.fail_rate : null;
        const rawP = Array.isArray(c.pulses) && c.pulses.length ? c.pulses : fallbackPulsesFromSlot(c.spark, ms, fr, 32);
        return {
          kind: 'custom',
          label: c.name,
          ms,
          failRate: fr,
          routeLabel: (c.protocol || 'tcp').toUpperCase(),
          pulses: rawP,
          jumpAttr: `data-jump-custom="${n.id}"`,
        };
      });
    }

    if (!nodeCnOn) return [];
    const activePairs = tempSite
      ? ['电信', '联通', '移动'].map(car => ({ region: tempSite, carrier: car, name: `${tempSite}${car}` }))
      : cnPairs.slice(0, 3);
    if (!activePairs.length) return [];

    return activePairs.map(pair => {
      const reg = pair.region;
      const car = pair.carrier;
      const regCache = km.regionPulses.get(`${reg}|${fam}`)?.data?.[String(n.id)] || null;
      const slot = n.network_summary?.cn?.[reg]?.[car]?.[fam];
      const all = slot?.all;
      const ms = (typeof all?.last_ms === 'number' && Number.isFinite(all.last_ms))
        ? all.last_ms
        : (typeof all?.median_ms === 'number' && Number.isFinite(all.median_ms) ? all.median_ms : null);
      const fr = typeof all?.fail_rate === 'number' && Number.isFinite(all.fail_rate) ? all.fail_rate : null;
      const inlineP = Array.isArray(slot?.pulses) && slot.pulses.length ? slot.pulses : null;
      const fetchedP = Array.isArray(regCache?.[car]) && regCache[car].length ? regCache[car] : null;
      const pulses = inlineP || fetchedP || fallbackPulsesFromSlot(slot?.spark, ms, fr, 32);
      return {
        kind: 'cn',
        carrier: car,
        label: pair.name || `${reg}${car}`,
        ms,
        failRate: fr,
        routeLabel: slot?.route_label || '',
        pulses,
        jumpAttr: slot?.route_label ? `data-jump-route="${n.id}|${esc(reg)}|${esc(car)}|${fam}"` : '',
      };
    });
  }

  function isNoIpv6Mode(n, ctx) {
    const cnPairs = Array.isArray(ctx.state.cnDisplayPairs) ? ctx.state.cnDisplayPairs : [];
    const nodeCnOn = Boolean(n.cn_enabled) && cnPairs.length > 0;
    if (!nodeCnOn) return false;
    const fam = (ctx.state.family || 'IPv4').toLowerCase() === 'ipv6' ? 'ipv6' : 'ipv4';
    if (fam !== 'ipv6' || typeof ctx.nodeLacksIpv6 !== 'function' || !ctx.nodeLacksIpv6(n)) return false;
    const customList = Array.isArray(n.network_summary?.custom) ? n.network_summary.custom : [];
    const useCustom = customList.length > 0 && (
      km.customMode === 'custom' ||
      (km.customMode === 'auto' && n.overview_latency?.mode === 'custom')
    );
    return !useCustom;
  }

  /* Pick representative best/summary line for Mini Card (Fig 1/2) & List Row (Fig 3). */
  function resolveRepresentativeNet(n, ctx) {
    if (isNoIpv6Mode(n, ctx)) {
      return { ms: null, failRate: null, pulses: [], noIpv6: true, label: '无 IPv6', tip: '该机器无可用公网 IPv6 出口（纯 IPv4 节点）' };
    }
    const lines = resolveNodeLines(n, ctx);
    if (!lines.length) {
      return { ms: null, failRate: null, pulses: [], unconfigured: true, label: '—', tip: '选一个省份查看三网延迟' };
    }
    const withData = lines.filter(l => l.ms !== null || l.failRate !== null || l.pulses.length > 0);
    if (!withData.length) {
      return { ms: null, failRate: null, pulses: [], label: '待测', tip: '暂无延迟采样数据' };
    }
    const withMs = withData.filter(l => typeof l.ms === 'number' && Number.isFinite(l.ms));
    const best = withMs.length
      ? [...withMs].sort((a, b) => a.ms - b.ms)[0]
      : withData[0];
    const validLosses = withData.filter(l => typeof l.failRate === 'number' && Number.isFinite(l.failRate)).map(l => l.failRate);
    const avgLoss = validLosses.length
      ? validLosses.reduce((s, v) => s + v, 0) / validLosses.length
      : best.failRate;
    const tipParts = lines.map(l => {
      const mTxt = l.ms !== null ? `${Math.round(l.ms)}ms` : '—';
      const fTxt = l.failRate !== null ? ` (${l.failRate.toFixed(1)}%)` : '';
      return `${l.label}: ${mTxt}${fTxt}`;
    });
    return {
      ms: best.ms,
      failRate: avgLoss,
      pulses: best.pulses,
      label: best.label,
      tip: tipParts.join(' · '),
    };
  }

  function formatMsShort(ms) {
    if (typeof ms !== 'number' || !Number.isFinite(ms)) return '—';
    return `${Math.round(ms)}`;
  }

  function formatLossShort(fr) {
    if (typeof fr !== 'number' || !Number.isFinite(fr)) return '—';
    return `${fr.toFixed(1)}%`;
  }

  const GO_ICON = '<svg class="km-top-go" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 6l6 6-6 6"/></svg>';
  const fmtCny = v => `¥ ${v.toLocaleString('zh-CN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  // Today's traffic and peaks are counted per Beijing day on the server, so show its clock and date.
  const bjClock = sec => (Number.isFinite(sec) && sec > 0
    ? new Date(sec * 1000).toLocaleTimeString('zh-CN', { timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', hour12: false })
    : '');
  const bjToday = () => new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: 'long', day: 'numeric', weekday: 'short' }).format(new Date());

  function subPageShell(kind, inner, ctx) {
    const nodes = ctx.state.nodes || [];
    const body = nodes.length
      ? inner
      : `<div class="km-empty"><h3>${ctx.state.loading ? '正在读取机器…' : '还没有公开的机器'}</h3></div>`;
    return `<div class="km-page kmd-page" id="km-sub-root" data-km-sub="${kind}">
      <div class="detail-top-bar kmd-top"><a href="#monitor" class="muted detail-back-link">← 返回监控</a></div>
      ${body}
    </div>`;
  }

  const numCell = (label, main, sub = '') => `<td class="kmd-num" data-label="${label}"><b>${main}</b>${sub ? `<small>${sub}</small>` : ''}</td>`;
  const nameCell = (n, ctx) => `<td class="km-td-node"><a class="kmd-name" href="#node/${n.id}">${ctx.flag(n)}<strong>${esc(n.name)}</strong></a></td>`;

  function renderTrafficDetail(ctx) {
    const nodes = ctx.state.nodes || [];
    let upAll = 0;
    let dnAll = 0;
    let peakUp = null;
    let peakDn = null;
    const rows = nodes.map(n => {
      const ts = n.traffic_summary || null;
      const up = ts && Number.isFinite(ts.today_tx_bytes) ? ts.today_tx_bytes : 0;
      const dn = ts && Number.isFinite(ts.today_rx_bytes) ? ts.today_rx_bytes : 0;
      upAll += up;
      dnAll += dn;
      const pu = ts && Number.isFinite(ts.peak_tx_bps) ? { v: ts.peak_tx_bps, at: ts.peak_tx_at, n } : null;
      const pd = ts && Number.isFinite(ts.peak_rx_bps) ? { v: ts.peak_rx_bps, at: ts.peak_rx_at, n } : null;
      if (pu && (!peakUp || pu.v > peakUp.v)) peakUp = pu;
      if (pd && (!peakDn || pd.v > peakDn.v)) peakDn = pd;
      const tot = nodeTotals(n);
      return { n, up, dn, pu, pd, total: tot.tx + tot.rx };
    }).sort((a, b) => (b.up + b.dn) - (a.up + a.dn) || b.total - a.total || a.n.name.localeCompare(b.n.name, 'zh-CN'));
    const today = splitBytesParts(upAll + dnAll);
    const peakLine = (dir, p) => `<div class="kmd-peak"><span>${dir}</span><b>${p ? esc(fmtBytes(p.v, true)) : '—'}</b><small>${p ? esc([p.n.name, bjClock(p.at)].filter(Boolean).join(' · ')) : '今天还没有数据'}</small></div>`;
    const peakCell = (label, p) => numCell(label, p ? esc(fmtBytes(p.v, true)) : '—', p ? esc(bjClock(p.at)) : '');
    const inner = `<section class="kmd-hero">
        <article class="km-top-card kmd-card">
          <div class="km-top-head"><span>今日流量</span><span class="kmd-meta">${esc(bjToday())}</span></div>
          <div class="km-top-val"><strong>${esc(today.num)}</strong><small>${esc(today.unit)}</small></div>
          <div class="km-top-sub">↑ ${esc(fmtBytes(upAll))} · ↓ ${esc(fmtBytes(dnAll))}</div>
        </article>
        <article class="km-top-card kmd-card">
          <div class="km-top-head"><span>今日峰值</span></div>
          <div class="kmd-peaks">${peakLine('↑ 上行', peakUp)}${peakLine('↓ 下行', peakDn)}</div>
        </article>
      </section>
      <div class="kmd-list-head"><h2>机器明细</h2><span>${rows.length} 台</span></div>
      <div class="km-table-card"><table class="km-table kmd-table">
        <thead><tr><th class="km-th-node">机器</th><th>今日流量</th><th>上行峰值</th><th>下行峰值</th><th>累计流量</th></tr></thead>
        <tbody>${rows.map(r => `<tr class="km-trow kmd-row" data-kmd-href="#node/${r.n.id}">
          ${nameCell(r.n, ctx)}
          ${numCell('今日流量', esc(fmtBytes(r.up + r.dn)), `↑ ${esc(fmtBytes(r.up))} · ↓ ${esc(fmtBytes(r.dn))}`)}
          ${peakCell('上行峰值', r.pu)}
          ${peakCell('下行峰值', r.pd)}
          ${numCell('累计流量', esc(fmtBytes(r.total)))}
        </tr>`).join('')}</tbody>
      </table></div>`;
    return subPageShell('traffic', inner, ctx);
  }

  function renderCostDetail(ctx) {
    const nodes = ctx.state.nodes || [];
    let month = 0;
    let paid = 0;
    let free = 0;
    let unpriced = 0;
    const rates = new Map();
    const rows = nodes.map(n => {
      const cny = ctx.priceMonthlyCny(n.price);
      if (cny === null) unpriced++;
      else if (cny === 0) free++;
      else {
        paid++;
        month += cny;
        const cur = ctx.priceCurrency(n.price);
        if (cur) rates.set(cur.code, cur.rate);
      }
      return { n, cny };
    }).sort((a, b) => (b.cny ?? -1) - (a.cny ?? -1) || a.n.name.localeCompare(b.n.name, 'zh-CN'));
    const [whole, cents] = month.toFixed(2).split('.');
    const facts = [['每年', fmtCny(month * 12)], ['付费', `${paid} 台`]];
    if (free) facts.push(['免费', `${free} 台`]);
    if (unpriced) facts.push(['未标价', `${unpriced} 台`]);
    const shareCell = cny => {
      if (!(cny > 0) || !(month > 0)) return numCell('占比', '—');
      const pct = cny / month * 100;
      return `<td class="kmd-num" data-label="占比"><span class="kmd-share"><svg class="kmd-bar" viewBox="0 0 100 6" preserveAspectRatio="none" aria-hidden="true"><rect width="100" height="6" rx="3"/><rect class="is-fill" width="${Math.max(2, pct).toFixed(1)}" height="6" rx="3"/></svg><b>${pct.toFixed(1)}%</b></span></td>`;
    };
    const priceCell = r => (r.cny === 0
      ? '<td class="kmd-num" data-label="价格"><span class="kmd-free">免费</span></td>'
      : numCell('价格', esc(r.n.price || '—')));
    const inner = `<section class="kmd-hero is-one">
        <article class="km-top-card kmd-card kmd-cost">
          <div>
            <div class="km-top-head"><span>每月费用</span></div>
            <div class="km-top-val kmd-money"><small>¥</small><strong>${esc(Number(whole).toLocaleString('zh-CN'))}</strong><small>.${esc(cents)}</small></div>
          </div>
          <dl class="kmd-facts">${facts.map(([k, v]) => `<div><dt>${k}</dt><dd>${esc(v)}</dd></div>`).join('')}</dl>
        </article>
      </section>
      <div class="kmd-list-head"><h2>费用明细</h2><span>${rows.length} 台</span></div>
      <div class="km-table-card"><table class="km-table kmd-table is-cost">
        <thead><tr><th class="km-th-node">机器</th><th>价格</th><th>折合每月</th><th>占比</th></tr></thead>
        <tbody>${rows.map(r => `<tr class="km-trow kmd-row" data-kmd-href="#node/${r.n.id}">
          ${nameCell(r.n, ctx)}
          ${priceCell(r)}
          ${numCell('折合每月', r.cny > 0 ? esc(fmtCny(r.cny)) : '—')}
          ${shareCell(r.cny)}
        </tr>`).join('')}</tbody>
      </table></div>
      ${rates.size ? `<div class="kmd-note"><span>汇率</span><span>${[...rates].map(([c, v]) => `${c} ¥${v.toFixed(v < 0.1 ? 3 : 2)}`).join(' · ')}</span></div>` : ''}`;
    return subPageShell('cost', inner, ctx);
  }

  function renderSubPage(ctx) {
    return ctx.sub === 'traffic' ? renderTrafficDetail(ctx) : ctx.sub === 'cost' ? renderCostDetail(ctx) : '';
  }

  /* Top 4 Komari Summary Cards (Online Nodes | Live Bandwidth | Cumulative Traffic | Asset Overview). */
  function renderTopSummary(nodes, ctx) {
    const total = nodes.length;
    const online = nodes.filter(n => n.status === 'online').length;
    let sumRx = 0;
    let sumTx = 0;
    let totRx = 0;
    let totTx = 0;
    let todayAll = 0;
    let monthlyCny = 0;
    let paidCount = 0;
    let freeCount = 0;

    for (const n of nodes) {
      if (n.status === 'online' && n.metrics) {
        if (Number.isFinite(n.metrics.rx_bytes_per_second)) sumRx += n.metrics.rx_bytes_per_second;
        if (Number.isFinite(n.metrics.tx_bytes_per_second)) sumTx += n.metrics.tx_bytes_per_second;
      }
      const nt = nodeTotals(n);
      totTx += nt.tx;
      totRx += nt.rx;
      const ts = n.traffic_summary;
      if (ts) {
        todayAll += (ts.today_rx_bytes || 0) + (ts.today_tx_bytes || 0);
      }
      const cny = ctx.priceMonthlyCny(n.price);
      if (cny !== null) {
        if (cny === 0) freeCount++;
        else {
          monthlyCny += cny;
          paidCount++;
        }
      }
    }

    const totalBw = sumRx + sumTx;
    const bwParts = splitBytesParts(totalBw, true);
    const grandTotal = totRx + totTx;
    const trParts = splitBytesParts(grandTotal, false);
    // Monthly total in CNY at live rates: the one figure no machine card shows.
    const costStr = paidCount || freeCount ? fmtCny(monthlyCny) : '—';

    return `<section class="km-top-grid" id="km-top-summary" aria-label="总览">
      <article class="km-top-card" data-km-top="online">
        <div class="km-top-head" data-km-slot="top-online-head"><span>在线机器</span>${online < total ? `<em class="km-top-tag tone-bad">${total - online} 台离线</em>` : ''}</div>
        <div class="km-top-val" data-km-slot="top-online-val"><strong>${online}</strong><small>/ ${total}</small></div>
      </article>
      <article class="km-top-card" data-km-top="bw">
        <div class="km-top-head"><span>实时带宽</span></div>
        <div class="km-top-val" data-km-slot="top-bw-val"><strong>${esc(bwParts.num)}</strong><small>${esc(bwParts.unit)}</small></div>
        <div class="km-top-foot" data-km-slot="top-bw-foot"><span class="km-top-sub"><span>↑ ${esc(fmtBytes(sumTx, true))}</span> · <span>↓ ${esc(fmtBytes(sumRx, true))}</span></span></div>
      </article>
      <a class="km-top-card is-link" data-km-top="traffic" href="#monitor/traffic">
        <div class="km-top-head"><span>累计流量</span>${GO_ICON}</div>
        <div class="km-top-val" data-km-slot="top-tr-val"><strong>${esc(trParts.num)}</strong><small>${esc(trParts.unit)}</small></div>
        <div class="km-top-foot" data-km-slot="top-tr-foot"><span class="km-top-sub"><span>↑ ${esc(fmtBytes(totTx))}</span> · <span>↓ ${esc(fmtBytes(totRx))}</span></span>${todayAll > 0 ? `<b class="km-top-state">今日 ${esc(fmtBytes(todayAll))}</b>` : ''}</div>
      </a>
      <a class="km-top-card is-link" data-km-top="asset" href="#monitor/cost">
        <div class="km-top-head"><span>每月费用</span>${GO_ICON}</div>
        <div class="km-top-val" data-km-slot="top-asset-val"><strong>${esc(costStr)}</strong></div>
      </a>
    </section>`;
  }

  function buildRegions(nodes, ctx) {
    const byCode = new Map();
    for (const n of nodes) {
      const cc = (ctx.nodeCountryCode(n) || '').toUpperCase();
      if (!cc) continue;
      let item = byCode.get(cc);
      if (!item) {
        item = { code: cc, count: 0, sample: n, label: ctx.nodeCountryLabel(n) || cc };
        byCode.set(cc, item);
      }
      item.count++;
    }
    return [...byCode.values()].sort((a, b) => b.count - a.count || a.code.localeCompare(b.code));
  }

  function filterAndSortNodes(nodes, ctx) {
    const qWords = km.q.trim().toLowerCase().split(/\s+/).filter(Boolean);
    const base = nodes.filter(n => {
      if (km.regionFilter) {
        const cc = (ctx.nodeCountryCode(n) || '').toUpperCase();
        if (cc !== km.regionFilter) return false;
      }
      if (!qWords.length) return true;
      const hay = [
        n.name, n.provider, n.group_name, n.os, n.location, n.price,
        ctx.displayLocation(n), ctx.nodeCountryLabel(n), ctx.nodeCountryCode(n),
      ].join(' ').toLowerCase();
      return qWords.every(w => hay.includes(w));
    });

    if (km.sort === 'default') return base;
    const sign = km.sortDir === 'asc' ? 1 : -1;
    const metricOf = n => {
      switch (km.sort) {
        case 'cpu': return Number.isFinite(n.metrics?.cpu_percent) ? n.metrics.cpu_percent : null;
        case 'mem': return pctOf(n.metrics?.memory_used_bytes, n.metrics?.memory_total_bytes);
        case 'disk': return pctOf(n.metrics?.root_disk_used_bytes, n.metrics?.root_disk_total_bytes);
        case 'load': return Number.isFinite(n.metrics?.load_1) ? n.metrics.load_1 : null;
        case 'bw': {
          if (n.status !== 'online' || !n.metrics) return null;
          const rx = n.metrics.rx_bytes_per_second;
          const tx = n.metrics.tx_bytes_per_second;
          return (Number.isFinite(rx) || Number.isFinite(tx)) ? (rx || 0) + (tx || 0) : null;
        }
        case 'traffic': {
          const t = nodeTotals(n);
          return t.tx + t.rx;
        }
        case 'rtt': return resolveRepresentativeNet(n, ctx).ms;
        case 'loss': return resolveRepresentativeNet(n, ctx).failRate;
        case 'price': return ctx.priceMonthlyCny(n.price);
        case 'name': return n.name || '';
        default: return null;
      }
    };
    const valid = [];
    const missing = [];
    for (const n of base) {
      const v = metricOf(n);
      if (v === null || v === undefined || v === '') missing.push(n);
      else valid.push([v, n]);
    }
    valid.sort((a, b) => {
      if (typeof a[0] === 'string' && typeof b[0] === 'string') {
        return sign * a[0].localeCompare(b[0], 'zh-CN', { numeric: true });
      }
      return sign * (a[0] - b[0]) || (a[1].id - b[1].id);
    });
    return [...valid.map(x => x[1]), ...missing];
  }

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

  function renderToolbar(nodes, regions, ctx) {
    if (km.regionFilter && !regions.some(r => r.code === km.regionFilter)) {
      km.regionFilter = '';
    }
    const anyCustom = nodes.some(n => Array.isArray(n.network_summary?.custom) && n.network_summary.custom.length > 0);
    const site = ctx.state.site || '';
    const tempSite = ctx.state.tempSite || '';
    const cnProvs = Array.isArray(ctx.state.cnDisplayProvinces) ? ctx.state.cnDisplayProvinces : [];
    const cnPairs = Array.isArray(ctx.state.cnDisplayPairs) ? ctx.state.cnDisplayPairs : [];
    const anyCn = cnPairs.length > 0 && nodes.some(n => n.cn_enabled);
    // Name the provinces the cards actually show (the first three checked pairs), not a count.
    const shownProvs = [...new Set(cnPairs.slice(0, 3).map(p => p.region))];
    const provBtnLabel = tempSite || shownProvs.join(' · ') || site || '选择省份';
    const fam = ctx.state.family || 'IPv4';

    const resetTop = tempSite
      ? `<div class="spd-pop-top"><button type="button" class="ov-pg-btn spd-all-btn" data-km-pick-prov="">${cnPairs.length ? '恢复默认省份' : '清除选择'}</button></div>`
      : '';
    const provPop = anyCn && km.openMenu === 'prov'
      ? `<div class="ov-prov-pop km-prov-pop" role="dialog" aria-label="选择监控省份">${resetTop}${ctx.provGroups.map(([g, list]) => `<div class="ov-pg-title">${esc(g)}</div><div class="ov-pg-grid">${list.map(p => `<button type="button" class="ov-pg-btn${p === tempSite || (!tempSite && cnProvs.length === 1 && p === site) ? ' on' : ''}" data-km-pick-prov="${esc(p)}">${esc(p)}</button>`).join('')}</div>`).join('')}</div>`
      : '';

    const sortKeys = (anyCn || anyCustom)
      ? ['default', 'cpu', 'mem', 'disk', 'load', 'bw', 'traffic', 'rtt', 'loss', 'price', 'name']
      : ['default', 'cpu', 'mem', 'disk', 'load', 'bw', 'traffic', 'price', 'name'];
    if (!sortKeys.includes(km.sort)) km.sort = 'default';
    const sortLabel = km.sort === 'default' ? '默认' : `${SORT_LABELS[km.sort]} ${km.sortDir === 'asc' ? '↑' : '↓'}`;
    const sortPop = km.openMenu === 'sort'
      ? `<div class="km-pop km-sort-pop" role="dialog" aria-label="监控排序">
          <div class="km-pop-head"><span>排序指标</span><button type="button" class="km-dir-btn" data-km-sort-dir>${km.sortDir === 'asc' ? '↑ 升序' : '↓ 降序'}</button></div>
          <div class="km-pop-chips">${sortKeys.map(k => `<button type="button" class="km-pchip${km.sort === k ? ' on' : ''}" data-km-sort="${k}">${SORT_LABELS[k]}</button>`).join('')}</div>
        </div>`
      : '';

    // Layout is used often, so it sits in the bar; which latency the cards show is rarely changed and stays in a menu.
    const layoutSeg = `<div class="km-fam-seg km-layout-seg" role="group" aria-label="布局">${LAYOUTS.map(([key, lbl]) => `<button type="button" class="${km.layout === key ? 'on' : ''}" data-km-layout="${key}" aria-pressed="${km.layout === key}">${LAYOUT_ICONS[key]}<span>${lbl}</span></button>`).join('')}</div>`;
    const modeLabel = (CUSTOM_MODES.find(([key]) => key === km.customMode) || CUSTOM_MODES[0])[1];
    const latPop = km.openMenu === 'lat'
      ? `<div class="km-pop km-lat-pop" role="dialog" aria-label="卡片延迟">
          <div class="km-pop-chips">${CUSTOM_MODES.map(([key, lbl]) => `<button type="button" class="km-pchip${km.customMode === key ? ' on' : ''}" data-km-custom-mode="${key}" aria-pressed="${km.customMode === key}">${lbl}</button>`).join('')}</div>
        </div>`
      : '';
    const latBtn = anyCustom && anyCn ? `<div class="km-dd-wrap">
      <button type="button" class="km-ctl-btn${km.customMode !== 'auto' ? ' is-active' : ''}${km.openMenu === 'lat' ? ' is-open' : ''}" data-km-menu="lat" aria-expanded="${km.openMenu === 'lat'}" title="卡片上显示哪种延迟"><span>延迟 · ${esc(modeLabel)}</span><span aria-hidden="true">▾</span></button>
      ${latPop}
    </div>` : '';

    const flagChips = regions.length
      ? `<button type="button" class="km-flag-chip${!km.regionFilter ? ' on' : ''}" data-km-region=""><span>全部</span><em>${nodes.length}</em></button>${regions.map(r => `<button type="button" class="km-flag-chip${km.regionFilter === r.code ? ' on' : ''}" data-km-region="${esc(r.code)}">${ctx.flag(r.sample)}<span>${esc(r.label)}</span><em>${r.count}</em></button>`).join('')}`
      : '';

    return `<div class="km-toolbar">
      <div class="km-bar-top">
        <div class="km-actions">
          ${anyCn ? `<div class="km-dd-wrap">
            <button type="button" class="km-ctl-btn${km.openMenu === 'prov' ? ' is-open' : ''}" data-km-menu="prov" aria-expanded="${km.openMenu === 'prov'}" title="切换卡片上的三网省份">${PIN_ICON}<span>${esc(provBtnLabel)}</span><span aria-hidden="true">▾</span></button>
            ${provPop}
          </div>
          <div class="km-fam-seg" role="group" aria-label="延迟地址族">
            <button type="button" class="${fam === 'IPv4' ? 'on' : ''}" data-km-family="IPv4">v4</button>
            <button type="button" class="${fam === 'IPv6' ? 'on' : ''}" data-km-family="IPv6">v6</button>
          </div>` : ''}
          <div class="km-dd-wrap">
            <button type="button" class="km-ctl-btn${km.sort !== 'default' ? ' is-active' : ''}${km.openMenu === 'sort' ? ' is-open' : ''}" data-km-menu="sort" aria-expanded="${km.openMenu === 'sort'}"><span aria-hidden="true">⇅</span><span>${esc(sortLabel)}</span></button>
            ${sortPop}
          </div>
        </div>
        <div class="km-actions km-actions-end">${latBtn}${layoutSeg}</div>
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

  /* Traffic allowance for the detail and standard cards. Never shows expires_at. Without a cap
     there is nothing to fill, so only the words remain. */
  function renderQuotaBlock(n) {
    const tq = n.traffic_quota;
    if (!tq || !(tq.limit_bytes > 0)) {
      return `<div class="km-quota is-unlimited" data-km-slot="quota"><div class="km-quota-top"><span class="km-quota-l">不限流量</span></div></div>`;
    }
    const resetNote = typeof tq.days_left === 'number'
      ? ` · ${tq.days_left === 0 ? '今日重置' : `${tq.days_left}天后重置`}`
      : '';
    const tone = tq.usage_pct >= 85 ? 'bad' : tq.usage_pct >= 65 ? 'warn' : '';
    return `<div class="km-quota" data-km-slot="quota">
        <div class="km-quota-top"><span class="km-quota-l">剩余 ${esc(fmtBytes(tq.remaining_bytes))}${esc(resetNote)}</span><span class="km-quota-r">${esc(`${fmtBytes(tq.used_bytes)} / ${fmtBytes(tq.limit_bytes)}`)}</span></div>
        ${renderMeterSvg(tq.usage_pct, tone)}
      </div>`;
  }

  /* 3-line latency & packet-loss pulse rows for Detail (Fig 4) & Standard (Fig 5) cards. */
  function renderTriPulseRows(n, ctx) {
    const lines = resolveNodeLines(n, ctx);
    if (!lines.length) {
      return `<div class="km-pulse-stack is-empty" data-km-slot="pulses"></div>`;
    }
    if (isNoIpv6Mode(n, ctx)) {
      return `<div class="km-pulse-stack is-nov6" data-km-slot="pulses">
        <div class="km-nov6-box" title="该机器无可用公网 IPv6 出口，国内三网仅支持 IPv4 观测">
          <div class="km-nov6-main"><span class="km-nov6-badge">无 IPv6</span><span class="km-nov6-txt">纯 IPv4 节点，无公网 IPv6 延迟数据</span></div>
          <button type="button" class="km-nov6-btn" data-km-family="IPv4">切换 v4</button>
        </div>
      </div>`;
    }
    return `<div class="km-pulse-stack" data-km-slot="pulses">${lines.map(l => {
      const msTxt = l.ms !== null ? `${formatMsShort(l.ms)}` : '—';
      const msUnit = l.ms !== null ? '<small>ms</small>' : '';
      const lossTxt = formatLossShort(l.failRate);
      const rCls = rttToneClass(l.ms, l.failRate);
      const lCls = lossToneClass(l.failRate);
      const routeNote = l.routeLabel ? ` · ${l.routeLabel}` : '';
      const tip = `${l.label}${routeNote}：延迟 ${l.ms !== null ? `${l.ms.toFixed(1)} ms` : '未采集'} · 丢包 ${lossTxt}`;
      const tagOpen = l.jumpAttr ? `<button type="button" class="km-pline is-clickable" ${l.jumpAttr} title="${esc(tip + '（点击查看详情）')}">` : `<div class="km-pline" title="${esc(tip)}">`;
      const tagClose = l.jumpAttr ? '</button>' : '</div>';
      return `${tagOpen}
        <div class="km-pline-head">
          <span class="km-pline-name">${esc(l.label)}</span>
          <span class="km-pline-ms ${rCls}"><b>${esc(msTxt)}</b>${msUnit}</span>
          <span class="km-pline-loss ${lCls}">${esc(lossTxt)}</span>
        </div>
        ${renderPulseBarSvg(l.pulses, 32, 'net')}
      ${tagClose}`;
    }).join('')}</div>`;
  }

  function offlineTag(n, ctx) {
    return n.status === 'offline' ? `<span class="live-off-tag">${esc(ctx.offlineLabel(n))}</span>` : '';
  }

  function renderCardHeader(n, ctx, extraBadges = '') {
    const href = `#node/${n.id}`;
    const perfHref = `#node/${n.id}/perf`;
    const stCls = n.status === 'online' ? 'is-online' : n.status === 'offline' ? 'is-offline' : 'is-pending';
    const stTip = n.status === 'online' ? '在线运行中' : n.status === 'offline' ? '节点离线' : '等待心跳';
    return `<div class="km-chead">
      <div class="km-chead-main">
        <a class="km-ctitle" href="${href}" title="${esc(n.name)}">${ctx.flag(n)}<strong>${esc(n.name)}</strong></a>
        <span class="km-off-slot" data-km-slot="offline">${offlineTag(n, ctx)}</span>
        <div class="km-copts">
          <a class="km-ico-link" href="${perfHref}" title="查看性能与历史负载趋势" aria-label="性能趋势"><svg viewBox="0 0 18 18" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="M2.5 3v12h13"/><polyline points="5 11.5 8 8.2 10.8 10.2 14.5 5.5"/></svg></a>
          <span class="km-st-ring ${stCls}" data-km-slot="status-ring" title="${stTip}" aria-label="${stTip}"><i></i></span>
        </div>
      </div>
      ${extraBadges}
    </div>`;
  }

  function renderHw2x2(n, withSpecs = false) {
    const live = n.status !== 'offline';
    const m = live ? (n.metrics || {}) : {};
    const cpuPct = Number.isFinite(m.cpu_percent) ? m.cpu_percent : null;
    const memPct = pctOf(m.memory_used_bytes, m.memory_total_bytes);
    const diskPct = pctOf(m.root_disk_used_bytes, m.root_disk_total_bytes);
    const loadVal = Number.isFinite(m.load_1) ? m.load_1 : null;
    const loadPct = live ? nodeLoadPct(n) : null;

    const coresSub = withSpecs ? `<small class="km-hw-sub">${n.hardware?.vcpu ? `${n.hardware.vcpu} 核` : ''}</small>` : '';
    const memSub = withSpecs ? `<small class="km-hw-sub">${esc(live ? fmtCapPair(m.memory_used_bytes, m.memory_total_bytes) : '—')}</small>` : '';
    const diskSub = withSpecs ? `<small class="km-hw-sub">${esc(live ? fmtCapPair(m.root_disk_used_bytes, m.root_disk_total_bytes) : '—')}</small>` : '';
    const loadSub = withSpecs ? '<small class="km-hw-sub">1 分钟平均</small>' : '';
    const dec = withSpecs ? 2 : 1;

    return `<div class="km-hw-grid${withSpecs ? ' has-specs' : ''}" data-km-slot="hw">
      <div class="km-hw-item">
        <div class="km-hw-top"><span class="km-hw-lbl"><i class="km-hw-dot tone-cpu"></i>CPU</span><b>${esc(fmtPctCompact(cpuPct, dec))}</b></div>
        ${coresSub}
        ${renderMeterSvg(cpuPct, usageTone(cpuPct))}
      </div>
      <div class="km-hw-item">
        <div class="km-hw-top"><span class="km-hw-lbl"><i class="km-hw-dot tone-mem"></i>内存</span><b>${esc(fmtPctCompact(memPct, dec))}</b></div>
        ${memSub}
        ${renderMeterSvg(memPct, usageTone(memPct))}
      </div>
      <div class="km-hw-item">
        <div class="km-hw-top"><span class="km-hw-lbl"><i class="km-hw-dot tone-disk"></i>磁盘</span><b>${esc(fmtPctCompact(diskPct, 1))}</b></div>
        ${diskSub}
        ${renderMeterSvg(diskPct, usageTone(diskPct))}
      </div>
      <div class="km-hw-item">
        <div class="km-hw-top"><span class="km-hw-lbl"><i class="km-hw-dot tone-load"></i>负载</span><b>${loadVal !== null ? loadVal.toFixed(2) : '—'}</b></div>
        ${loadSub}
        ${renderMeterSvg(loadPct, usageTone(loadPct))}
      </div>
    </div>`;
  }

  /* Layout 1: Detail 4-Column Card (Fig 4). */
  function renderDetailCard(n, ctx) {
    const priceTag = cleanPriceTag(n.price);
    const m = n.metrics || {};
    const txRate = n.status === 'online' && Number.isFinite(m.tx_bytes_per_second) ? m.tx_bytes_per_second : 0;
    const rxRate = n.status === 'online' && Number.isFinite(m.rx_bytes_per_second) ? m.rx_bytes_per_second : 0;
    const upP = splitBytesParts(txRate, true);
    const dnP = splitBytesParts(rxRate, true);
    const nt = nodeTotals(n);

    const headBadges = `<div class="km-cbadges">${regionTag(n, ctx)}${n.os ? `<span class="km-tag is-subtle">${esc(n.os)}</span>` : ''}</div>`;

    const netBlock = `<div class="km-net-hero" data-km-slot="net">
      <div class="km-rate-cols">
        <div class="km-rate-box">
          <div class="km-rate-line"><span class="km-dir is-up">↑ 上行</span><strong class="km-rate-num">${esc(upP.num)}<small>${esc(upP.unit)}</small></strong></div>
          <div class="km-flow-row">${renderRateFlowSvg(txRate, 'up')}</div>
          <div class="km-tot-line"><span class="km-tot-lbl is-up">⊕ 出站</span><b>${esc(fmtBytes(nt.tx))}</b></div>
        </div>
        <div class="km-rate-box">
          <div class="km-rate-line"><span class="km-dir is-dn">↓ 下行</span><strong class="km-rate-num">${esc(dnP.num)}<small>${esc(dnP.unit)}</small></strong></div>
          <div class="km-flow-row">${renderRateFlowSvg(rxRate, 'dn')}</div>
          <div class="km-tot-line"><span class="km-tot-lbl is-dn">⊕ 入站</span><b>${esc(fmtBytes(nt.rx))}</b></div>
        </div>
      </div>
    </div>`;

    const footBlock = `<div class="km-cfoot" data-km-slot="foot">
      <div class="km-cfoot-top">
        <span class="km-up-meta">↻ 在线 <b class="tone-info">${esc(fmtUptime(n.uptime_seconds, n.status))}</b></span>
        <a class="km-detail-jump" href="#node/${n.id}">详情 ›</a>
      </div>
      ${priceTag ? `<div class="km-cfoot-tags"><span class="km-price-pill">${esc(priceTag)}</span></div>` : ''}
    </div>`;

    return `<article class="km-card is-detail${n.status === 'offline' ? ' is-offline' : ''}" data-km-node="${n.id}">
      ${renderCardHeader(n, ctx, headBadges)}
      ${renderHw2x2(n, true)}
      ${netBlock}
      ${renderQuotaBlock(n)}
      ${renderTriPulseRows(n, ctx)}
      ${footBlock}
    </article>`;
  }

  /* Layout 2: Standard Compact 4-Column Card (Fig 5). */
  function renderStandardCard(n, ctx) {
    const priceTag = cleanPriceTag(n.price);
    const m = n.metrics || {};
    const txRate = n.status === 'online' && Number.isFinite(m.tx_bytes_per_second) ? m.tx_bytes_per_second : 0;
    const rxRate = n.status === 'online' && Number.isFinite(m.rx_bytes_per_second) ? m.rx_bytes_per_second : 0;
    const nt = nodeTotals(n);
    const headBadges = `<div class="km-cbadges">${regionTag(n, ctx)}</div>`;

    const midRow = `<div class="km-std-net" data-km-slot="net">
      <div class="km-std-col">
        <span class="is-up">↑ <b>${esc(fmtBytes(txRate, true))}</b></span>
        <span class="is-dn">↓ <b>${esc(fmtBytes(rxRate, true))}</b></span>
      </div>
      <div class="km-std-col">
        <span>↑ ${esc(fmtBytes(nt.tx))}</span>
        <span>↓ ${esc(fmtBytes(nt.rx))}</span>
      </div>
      <div class="km-std-col is-end">
        ${priceTag ? `<span class="km-price-pill">${esc(priceTag)}</span>` : ''}
        <span class="km-std-up" data-km-slot="uptime">在线 <b>${esc(fmtUptime(n.uptime_seconds, n.status))}</b></span>
      </div>
    </div>`;

    return `<article class="km-card is-standard${n.status === 'offline' ? ' is-offline' : ''}" data-km-node="${n.id}">
      ${renderCardHeader(n, ctx, headBadges)}
      ${renderHw2x2(n, false)}
      ${midRow}
      ${renderQuotaBlock(n)}
      ${renderTriPulseRows(n, ctx)}
    </article>`;
  }

  /* Layout 3: Mini 5-Column Card (Fig 1 Light & Fig 2 Dark). */
  function renderMiniCard(n, ctx) {
    const priceTag = cleanPriceTag(n.price);
    const m = n.metrics || {};
    const txRate = n.status === 'online' && Number.isFinite(m.tx_bytes_per_second) ? m.tx_bytes_per_second : 0;
    const rxRate = n.status === 'online' && Number.isFinite(m.rx_bytes_per_second) ? m.rx_bytes_per_second : 0;
    const nt = nodeTotals(n);
    const rep = resolveRepresentativeNet(n, ctx);

    const headBadges = `<div class="km-cbadges">${priceTag ? `<span class="km-price-pill">${esc(priceTag)}</span>` : ''}${regionTag(n, ctx)}</div>`;

    const netStrip = `<div class="km-mini-net" data-km-slot="net">
      <div class="km-mini-net-row"><span class="is-up">↑ <b>${esc(fmtBytes(txRate, true))}</b></span><span>↑ <b>${esc(fmtBytes(nt.tx))}</b></span></div>
      <div class="km-mini-net-row"><span class="is-dn">↓ <b>${esc(fmtBytes(rxRate, true))}</b></span><span>↓ <b>${esc(fmtBytes(nt.rx))}</b></span></div>
    </div>`;

    const msTxt = rep.ms !== null ? `${formatMsShort(rep.ms)}ms` : '—';
    const lossTxt = formatLossShort(rep.failRate);
    const rCls = rttToneClass(rep.ms, rep.failRate);
    const lCls = lossToneClass(rep.failRate);

    const dualPulse = rep.noIpv6
      ? `<div class="km-mini-nov6" data-km-slot="pulses" title="${esc(rep.tip)}">
          <span class="km-nov6-txt"><b>无 IPv6</b> · 纯 IPv4 节点</span>
          <button type="button" class="km-nov6-btn" data-km-family="IPv4">切回 v4</button>
        </div>`
      : `<a class="km-mini-pulses" href="#node/${n.id}/latency" data-km-slot="pulses" title="${esc(rep.tip + ' · 点击查看延迟详情')}">
          <div class="km-mp-col">
            <div class="km-mp-top"><span>◷ 延迟</span><b class="${rCls}">${esc(msTxt)}</b></div>
            ${renderPulseBarSvg(rep.pulses, 16, 'net')}
          </div>
          <div class="km-mp-col">
            <div class="km-mp-top"><span>⚡ 丢包</span><b class="${lCls}">${esc(lossTxt)}</b></div>
            ${renderPulseBarSvg(rep.pulses, 16, 'loss')}
          </div>
        </a>`;

    return `<article class="km-card is-mini${n.status === 'offline' ? ' is-offline' : ''}" data-km-node="${n.id}">
      ${renderCardHeader(n, ctx, headBadges)}
      ${renderHw2x2(n, false)}
      ${netStrip}
      ${dualPulse}
    </article>`;
  }

  /* Layout 4: Compact Pulse List / Table (Fig 3). */
  function renderListRow(n, ctx) {
    const priceTag = cleanPriceTag(n.price);
    const m = n.status === 'offline' ? {} : (n.metrics || {});
    const cpuPct = Number.isFinite(m.cpu_percent) ? m.cpu_percent : null;
    const memPct = pctOf(m.memory_used_bytes, m.memory_total_bytes);
    const diskPct = pctOf(m.root_disk_used_bytes, m.root_disk_total_bytes);
    const loadVal = Number.isFinite(m.load_1) ? m.load_1 : null;
    const loadPct = n.status === 'offline' ? null : nodeLoadPct(n);
    const txRate = n.status === 'online' && Number.isFinite(m.tx_bytes_per_second) ? m.tx_bytes_per_second : 0;
    const rxRate = n.status === 'online' && Number.isFinite(m.rx_bytes_per_second) ? m.rx_bytes_per_second : 0;
    const nt = nodeTotals(n);
    const tq = n.traffic_quota;
    const rep = resolveRepresentativeNet(n, ctx);
    const osTxt = n.os || 'Linux';
    const msTxt = rep.ms !== null ? `${formatMsShort(rep.ms)}ms` : '—';
    const rCls = rttToneClass(rep.ms, rep.failRate);
    const lossNote = typeof rep.failRate === 'number' && rep.failRate > 0 ? ` · ${rep.failRate.toFixed(1)}%` : '';
    const stCls = n.status === 'online' ? 'is-online' : n.status === 'offline' ? 'is-offline' : 'is-pending';
    const quotaBadge = tq && tq.limit_bytes > 0
      ? `<em class="km-tbl-qpct ${tq.usage_pct >= 85 ? 'tone-bad' : 'tone-good'}" title="${esc(`已用 ${fmtBytes(tq.used_bytes)} / ${fmtBytes(tq.limit_bytes)}`)}">${Math.round(tq.usage_pct)}%</em>`
      : '';

    return `<tr class="km-trow${n.status === 'offline' ? ' is-offline' : ''}" data-km-node="${n.id}">
      <td class="km-td-node">
        <a class="km-tnode-link" href="#node/${n.id}" title="${esc(n.name)}">
          <div class="km-tnode-top"><i class="km-st-dot ${stCls}" data-km-slot="status-dot"></i>${ctx.flag(n)}<strong>${esc(n.name)}</strong><span class="km-off-slot" data-km-slot="offline">${offlineTag(n, ctx)}</span></div>
          <div class="km-tnode-tags">${priceTag ? `<span class="km-price-pill">${esc(priceTag)}</span>` : ''}${regionTag(n, ctx)}</div>
        </a>
      </td>
      <td class="km-td-os"><div class="km-os-cell">${renderDistroIconSvg(osTxt)}<span>${esc(osTxt)}</span></div></td>
      <td class="km-td-meter" data-km-slot="cpu"><b>${esc(fmtPctCompact(cpuPct, 1))}</b>${renderMeterSvg(cpuPct, usageTone(cpuPct))}</td>
      <td class="km-td-meter" data-km-slot="mem"><b>${esc(fmtPctCompact(memPct, 1))}</b>${renderMeterSvg(memPct, usageTone(memPct))}</td>
      <td class="km-td-meter" data-km-slot="disk"><b>${esc(fmtPctCompact(diskPct, 1))}</b>${renderMeterSvg(diskPct, usageTone(diskPct))}</td>
      <td class="km-td-meter" data-km-slot="load"><b>${loadVal !== null ? loadVal.toFixed(2) : '—'}</b>${renderMeterSvg(loadPct, usageTone(loadPct))}</td>
      <td class="km-td-rate" data-km-slot="rate"><span class="is-up">↑ ${esc(fmtBytes(txRate, true))}</span><span class="is-dn">↓ ${esc(fmtBytes(rxRate, true))}</span></td>
      <td class="km-td-traffic" data-km-slot="traffic"><div class="km-ttr-wrap"><div class="km-ttr-nums"><span>↑ ${esc(fmtBytes(nt.tx))}</span><span>↓ ${esc(fmtBytes(nt.rx))}</span></div>${quotaBadge}</div></td>
      <td class="km-td-net" data-km-slot="pulses">${rep.noIpv6 ? `<span class="km-tbl-nov6" title="${esc(rep.tip)}">无 IPv6</span>` : `<a class="km-tnet-box" href="#node/${n.id}/latency" title="${esc(rep.tip)}"><b class="${rCls}">${esc(msTxt + lossNote)}</b>${renderPulseBarSvg(rep.pulses, 13, 'net')}</a>`}</td>
      <td class="km-td-up" data-km-slot="uptime"><b class="tone-info">${esc(fmtUptime(n.uptime_seconds, n.status))}</b></td>
    </tr>`;
  }

  function renderBoardBody(rows, ctx) {
    if (!rows.length) {
      if (ctx.state.loading) return '<div class="km-empty"><h3>正在读取机器…</h3></div>';
      if (!ctx.state.nodes.length) return '<div class="km-empty"><h3>还没有公开的机器</h3></div>';
      return '<div class="km-empty"><h3>没有符合条件的机器</h3><p>换个关键词，或清除筛选查看全部。</p><button type="button" class="btn sm" data-km-clear-filters>清除筛选</button></div>';
    }
    if (km.layout === 'list') {
      return `<div class="km-table-card"><div class="km-table-scroll"><table class="km-table">
        <thead><tr>
          <th class="km-th-node">节点</th>
          <th>系统</th>
          <th>CPU</th>
          <th>内存</th>
          <th>磁盘</th>
          <th>负载</th>
          <th>网速</th>
          <th>流量</th>
          <th>网络</th>
          <th>在线时长</th>
        </tr></thead>
        <tbody>${rows.map(n => renderListRow(n, ctx)).join('')}</tbody>
      </table></div></div>`;
    }
    const renderer = km.layout === 'mini'
      ? renderMiniCard
      : km.layout === 'standard'
        ? renderStandardCard
        : renderDetailCard;
    return `<div class="km-grid is-${km.layout}">${rows.map(n => renderer(n, ctx)).join('')}</div>`;
  }

  function renderMonitorView(ctx, onAsyncPulses) {
    if (ctx.sub) return renderSubPage(ctx);
    const nodes = ctx.state.nodes || [];
    const regions = buildRegions(nodes, ctx);
    const rows = filterAndSortNodes(nodes, ctx);
    ensureActivePulses(ctx, onAsyncPulses);
    return `<div class="km-page" id="km-monitor-root">
      ${renderTopSummary(nodes, ctx)}
      ${renderToolbar(nodes, regions, ctx)}
      <div id="km-board-body">${renderBoardBody(rows, ctx)}</div>
    </div>`;
  }

  /* Flicker-free 5-second in-place DOM patching when /api/nodes/live arrives! */
  function patchSlots(curRoot, nextHtml) {
    const tpl = document.createElement('template');
    tpl.innerHTML = nextHtml.trim();
    const nextRoot = tpl.content.firstElementChild;
    if (!nextRoot || !curRoot) return;
    curRoot.className = nextRoot.className;
    for (const nextSlot of nextRoot.querySelectorAll('[data-km-slot]')) {
      const key = nextSlot.dataset.kmSlot;
      const curSlot = curRoot.querySelector(`[data-km-slot="${key}"]`);
      if (!curSlot) continue;
      if (curSlot.className !== nextSlot.className) curSlot.className = nextSlot.className;
      if (curSlot.title !== nextSlot.title) curSlot.title = nextSlot.title;
      if (curSlot.innerHTML !== nextSlot.innerHTML) curSlot.innerHTML = nextSlot.innerHTML;
    }
  }

  function patchLive(ctx, onAsyncPulses) {
    const subRoot = document.getElementById('km-sub-root');
    if (subRoot) {
      const tpl = document.createElement('template');
      tpl.innerHTML = renderSubPage(ctx).trim();
      const next = tpl.content.firstElementChild;
      if (next && next.dataset.kmSub === subRoot.dataset.kmSub && next.innerHTML !== subRoot.innerHTML) subRoot.innerHTML = next.innerHTML;
      return true;
    }
    const root = document.getElementById('km-monitor-root');
    if (!root) return false;
    ensureActivePulses(ctx, onAsyncPulses);

    // 1. Patch top summary cards in place
    const topCur = document.getElementById('km-top-summary');
    if (topCur) {
      patchSlots(topCur, renderTopSummary(ctx.state.nodes || [], ctx));
    }

    // 2. If active sort depends on dynamic live metrics, check if row order changed
    const rows = filterAndSortNodes(ctx.state.nodes || [], ctx);
    const board = document.getElementById('km-board-body');
    if (!board) return true;
    const curEls = [...board.querySelectorAll('[data-km-node]')];
    const sameOrder = curEls.length === rows.length && curEls.every((el, idx) => Number(el.dataset.kmNode) === rows[idx].id);
    if (!sameOrder && !km.openMenu && document.activeElement?.id !== 'km-search-input') {
      board.innerHTML = renderBoardBody(rows, ctx);
      return true;
    }

    const renderer = km.layout === 'list'
      ? renderListRow
      : km.layout === 'mini'
        ? renderMiniCard
        : km.layout === 'standard'
          ? renderStandardCard
          : renderDetailCard;
    const byId = new Map(rows.map(n => [n.id, n]));
    for (const el of curEls) {
      const n = byId.get(Number(el.dataset.kmNode));
      if (n) patchSlots(el, renderer(n, ctx));
    }
    return true;
  }

  function rerenderBoardOnly(ctx) {
    const board = document.getElementById('km-board-body');
    if (!board) return false;
    const rows = filterAndSortNodes(ctx.state.nodes || [], ctx);
    board.innerHTML = renderBoardBody(rows, ctx);
    return true;
  }

  /* Delegate clicks belonging to #monitor controls; returns true if handled. */
  function handleClick(e, ctx, callbacks) {
    const row = e.target.closest?.('[data-kmd-href]');
    if (row && !e.target.closest('a')) {
      location.hash = row.dataset.kmdHref;
      return true;
    }
    const btn = e.target.closest?.('button');
    if (km.openMenu && !e.target.closest?.('.km-dd-wrap')) {
      km.openMenu = '';
      const isKmBtn = Boolean(
        btn && (
          btn.hasAttribute('data-km-menu') ||
          btn.hasAttribute('data-km-layout') ||
          btn.hasAttribute('data-km-region') ||
          btn.hasAttribute('data-km-pick-prov') ||
          btn.hasAttribute('data-km-family') ||
          btn.hasAttribute('data-km-custom-mode') ||
          btn.hasAttribute('data-km-sort') ||
          btn.hasAttribute('data-km-sort-dir')
        )
      );
      if (!isKmBtn) {
        document.querySelectorAll('#km-monitor-root .km-prov-pop, #km-monitor-root .km-pop').forEach(el => el.remove());
        document.querySelectorAll('#km-monitor-root .km-ctl-btn.is-open').forEach(el => {
          el.classList.remove('is-open');
          el.setAttribute('aria-expanded', 'false');
        });
        return !e.target.closest?.('a[href], [data-theme-toggle], [data-live-nav]');
      }
    }
    if (!btn) return false;
    if (btn.hasAttribute('data-km-menu')) {
      const m = btn.dataset.kmMenu;
      km.openMenu = km.openMenu === m ? '' : m;
      callbacks.rerender();
      return true;
    }
    if (btn.hasAttribute('data-km-layout')) {
      const lay = btn.dataset.kmLayout;
      if (ALLOWED_LAYOUTS.has(lay) && km.layout !== lay) {
        km.layout = lay;
        km.openMenu = '';
        savePrefs();
        callbacks.rerender();
      }
      return true;
    }
    if (btn.hasAttribute('data-km-region')) {
      km.regionFilter = btn.dataset.kmRegion || '';
      km.openMenu = '';
      callbacks.rerender();
      return true;
    }
    if (btn.hasAttribute('data-km-pick-prov')) {
      const p = btn.dataset.kmPickProv || '';
      km.openMenu = '';
      callbacks.setProvince(p);
      if (p) ensureRegionPulses(p, ctx.state.family, () => patchLive(ctx));
      else ensureActivePulses(ctx, () => patchLive(ctx));
      return true;
    }
    if (btn.hasAttribute('data-km-family')) {
      const f = btn.dataset.kmFamily;
      if (f === 'IPv4' || f === 'IPv6') {
        callbacks.setFamily(f);
        ensureActivePulses(ctx, () => patchLive(ctx));
      }
      return true;
    }
    if (btn.hasAttribute('data-km-custom-mode')) {
      const mode = btn.dataset.kmCustomMode;
      if (CUSTOM_MODES.some(([key]) => key === mode)) {
        km.customMode = mode;
        km.openMenu = '';
        savePrefs();
        callbacks.rerender();
      }
      return true;
    }
    if (btn.hasAttribute('data-km-clear-filters')) {
      km.q = '';
      km.regionFilter = '';
      callbacks.rerender();
      return true;
    }
    if (btn.hasAttribute('data-km-sort')) {
      const s = btn.dataset.kmSort;
      if (ALLOWED_SORTS.has(s)) {
        if (km.sort === s && s !== 'default') {
          km.sortDir = km.sortDir === 'desc' ? 'asc' : 'desc';
        } else {
          km.sort = s;
          km.sortDir = (s === 'rtt' || s === 'price' || s === 'name') ? 'asc' : 'desc';
        }
        km.openMenu = '';
        savePrefs();
        callbacks.rerender();
      }
      return true;
    }
    if (btn.hasAttribute('data-km-sort-dir')) {
      km.sortDir = km.sortDir === 'desc' ? 'asc' : 'desc';
      if (km.sort === 'default') km.sort = 'cpu';
      savePrefs();
      callbacks.rerender();
      return true;
    }
    return false;
  }

  function handleInput(e, ctx) {
    if (e.target?.id === 'km-search-input') {
      km.q = e.target.value || '';
      rerenderBoardOnly(ctx);
      return true;
    }
    return false;
  }

  function closeMenus() {
    if (!km.openMenu) return false;
    km.openMenu = '';
    return true;
  }

  /* Append a fresh live latency observation to cached regionPulses if present. */
  function appendLiveRegionPulse(nodeId, reg, car, fam, pulsePair) {
    const entry = km.regionPulses.get(`${reg}|${fam}`);
    if (!entry || !entry.data) return;
    entry.at = Date.now();
    const nBox = entry.data[String(nodeId)] || (entry.data[String(nodeId)] = {});
    const arr = Array.isArray(nBox[car]) ? nBox[car] : (nBox[car] = []);
    arr.push(pulsePair);
    if (arr.length > 32) arr.splice(0, arr.length - 32);
  }

  window.LiveMonitor = {
    state: km,
    renderMonitorView,
    patchLive,
    handleClick,
    handleInput,
    closeMenus,
    appendLiveRegionPulse,
  };
})();
