function compactNodeSummary(n) {
  const loc = text(n.location) || resolveCountryCode(n);
  const prov = text(n.provider);
  const showProv = prov && prov.toLowerCase() !== text(n.name).toLowerCase() ? prov : '';
  const spec = text(n.specs) || compactHardware(n.hardware);
  const price = text(n.price);
  const display = [loc, showProv, spec, price].filter(Boolean).join(' · ') || '—';
  const full = [text(n.location) || text(n.geo?.country_code), prov, specsFor(n), price].filter(Boolean).join(' · ');
  return { display, full: full || display };
}
function buildProtoTags(n) {
  const wrap = make('span', undefined, 'proto-tags');
  const v4 = n.management_probe?.ipv4;
  const v4El = make('span', 'IPv4', 'proto-tag');
  if (v4?.status === 'ok') {
    v4El.classList.add('v4-on');
    v4El.title = Number.isFinite(v4.rtt_ms) ? `IPv4 连通 · ${v4.rtt_ms.toFixed(1)} ms` : 'IPv4 连通';
  } else if (v4?.status === 'failed') {
    v4El.classList.add('is-err');
    v4El.title = 'IPv4 管理探测失败';
  } else if (n.connected) {
    v4El.classList.add('v4-on');
    v4El.title = 'IPv4 已接入';
  } else {
    v4El.classList.add('is-off');
    v4El.title = 'IPv4 待采集';
  }
  const v6 = n.management_probe?.ipv6;
  const v6El = make('span', 'IPv6', 'proto-tag');
  if (v6?.status === 'ok' || n.ipv6_egress === true) {
    v6El.classList.add('v6-on');
    v6El.title = (v6?.status === 'ok' && Number.isFinite(v6.rtt_ms))
      ? `公网 IPv6 连通 · ${v6.rtt_ms.toFixed(1)} ms`
      : '公网 IPv6 出口可用';
  } else if (n.ipv6_configured === true && n.ipv6_egress === false) {
    v6El.textContent = 'IPv6 无公网';
    v6El.classList.add('is-warn');
    v6El.title = '网卡已配置本地 IPv6 地址，但公网 IPv6 出口不可达（仅采集 IPv4）';
  } else if (n.ipv6_configured === true && v6?.status === 'failed') {
    v6El.classList.add('is-warn');
    v6El.title = 'IPv6 已配置（管理探测未通）';
  } else if (n.ipv6_configured === false || n.ipv6_egress === false) {
    v6El.textContent = '无 IPv6';
    v6El.classList.add('is-off');
    v6El.title = '纯 IPv4 机器（未配置公网 IPv6）';
  } else if (n.ipv6_configured === true) {
    v6El.classList.add('v6-on');
    v6El.title = 'IPv6 已配置（公网出口检测中）';
  } else {
    v6El.classList.add('is-off');
    v6El.title = 'IPv6 待采集';
  }
  wrap.append(v4El, v6El);
  return wrap;
}
const specsFor = n => text(n.specs) || autoSpecs(n.hardware);
const safeOrigin = value => {
  try {
    const u = new URL(value);
    if (u.username || u.password || u.search || u.hash || u.pathname !== '/') return '';
    return u.protocol === 'https:' || (u.protocol === 'http:' && ['localhost','127.0.0.1','[::1]'].includes(u.hostname)) ? u.origin : '';
  } catch { return ''; }
};
const close = id => { if ($(id).open) $(id).close(); };
const open = id => { if (!$(id).open) $(id).showModal(); };
let enrollmentExpiry = 0, enrollmentWatch = 0, enrollPresetTimer = 0, enrollTab = 'new';
let pendingRefreshTimer = 0, pendingRefreshCount = 0;
const enrollState = {
  revision: 0,
  combined: false,
  existing: new Set(),
  onlineReady: false,
  detectedName: ''
};

function syncPriceComboState(prefix) {
  const curEl = $(prefix + '-price-currency');
  const amtEl = $(prefix + '-price-amount');
  const perEl = $(prefix + '-price-period');
  if (!curEl || !amtEl || !perEl) return;
  const isFree = curEl.value === 'free';
  amtEl.disabled = isFree;
  perEl.disabled = isFree;
  if (isFree) amtEl.value = '';
}
function readPriceCombo(prefix) {
  const curEl = $(prefix + '-price-currency');
  const amtEl = $(prefix + '-price-amount');
  const perEl = $(prefix + '-price-period');
  if (!curEl || !amtEl || !perEl) return '';
  const cur = curEl.value || '¥';
  if (cur === 'free') return '免费';
  const raw = text(amtEl.value);
  if (!raw) return '';
  if (/^(?:HK\$|NT\$|JP¥|[¥￥$＄€£])/.test(raw)) return raw;
  const cleanAmt = raw.replace(/^\s+|\s+$/g, '');
  const period = perEl.value || '';
  if (!/^[0-9]+(?:\.[0-9]+)?$/.test(cleanAmt)) {
    return period ? `${cleanAmt} ${period}` : cleanAmt;
  }
  if (!period) return `${cur}${cleanAmt}`;
  return `${cur}${cleanAmt} ${period}`;
}
function fillPriceCombo(prefix, rawPrice) {
  const curEl = $(prefix + '-price-currency');
  const amtEl = $(prefix + '-price-amount');
  const perEl = $(prefix + '-price-period');
  if (!curEl || !amtEl || !perEl) return;
  const raw = text(rawPrice);
  if (!raw) {
    amtEl.value = '';
    curEl.value = '¥';
    perEl.value = '/ 月';
    syncPriceComboState(prefix);
    return;
  }
  if (/^(免费|free)$/i.test(raw)) {
    curEl.value = 'free';
    amtEl.value = '';
    perEl.value = '/ 月';
    syncPriceComboState(prefix);
    return;
  }
  const curMap = {
    '¥': '¥', '￥': '¥', 'CN¥': '¥', 'RMB': '¥', 'CNY': '¥',
    '$': '$', '＄': '$', 'USD': '$',
    '€': '€', 'EUR': '€',
    '£': '£', 'GBP': '£',
    'HK$': 'HK$', 'HKD': 'HK$',
    'NT$': 'NT$', 'TWD': 'NT$',
    'JP¥': 'JP¥', 'JPY': 'JP¥'
  };
  const m = raw.match(/^(HK\$|NT\$|JP¥|CN¥|RMB|CNY|USD|EUR|GBP|HKD|TWD|JPY|[¥￥$＄€£])\s*([0-9]+(?:\.[0-9]+)?)\s*(.*)$/i);
  if (m) {
    const cKey = m[1].toUpperCase();
    curEl.value = curMap[cKey] || curMap[m[1]] || '¥';
    amtEl.value = m[2];
    const rest = (m[3] || '').trim().toLowerCase();
    if (!rest) perEl.value = '';
    else if (/^(?:\/?\s*(?:月|mo|month|每月))$/.test(rest)) perEl.value = '/ 月';
    else if (/^(?:\/?\s*(?:季|季度|quarter|每季))$/.test(rest)) perEl.value = '/ 季';
    else if (/^(?:\/?\s*(?:半年|semiannual|半年度))$/.test(rest)) perEl.value = '/ 半年';
    else if (/^(?:\/?\s*(?:年|yr|year|每年))$/.test(rest)) perEl.value = '/ 年';
    else if (/^(?:\/?\s*(?:2年|两年|二年|2yr))$/.test(rest)) perEl.value = '/ 2年';
    else if (/^(?:\/?\s*(?:3年|三年|3yr))$/.test(rest)) perEl.value = '/ 3年';
    else if (/^(?:一次性|永久|买断|once|lifetime)$/.test(rest)) perEl.value = '一次性';
    else perEl.value = '';
    syncPriceComboState(prefix);
    return;
  }
  curEl.value = '¥';
  amtEl.value = raw;
  perEl.value = '';
  syncPriceComboState(prefix);
}
const RENEW_CYCLE_MONTHS = { monthly: 1, quarterly: 3, semiannual: 6, annual: 12, biennial: 24, triennial: 36 };
const RENEW_CYCLE_LABELS = { monthly: '按月', quarterly: '按季', semiannual: '按半年', annual: '按年', biennial: '每 2 年', triennial: '每 3 年' };
function inferPriceMonths(rawPrice) {
  const s = text(rawPrice).toLowerCase();
  if (!s || /(?:^|[\s/])(?:免费|free|一次性|永久|买断|once|lifetime)(?:$|[\s/])/.test(s)) return null;
  if (/(?:^|[\s/])(?:3\s*年|三年|3\s*yr|triennial)(?:$|\s)/.test(s)) return 36;
  if (/(?:^|[\s/])(?:2\s*年|两年|二年|2\s*yr|biennial)(?:$|\s)/.test(s)) return 24;
  if (/(?:^|[\s/])(?:半年|半年度|semiannual|half[\s-]?year)(?:$|\s)/.test(s)) return 6;
  if (/(?:^|[\s/])(?:季|季度|每季|quarter|quarterly)(?:$|\s)/.test(s)) return 3;
  if (/(?:^|[\s/])(?:年|每年|yr|year|annual|yearly)(?:$|\s)/.test(s)) return 12;
  if (/(?:^|[\s/])(?:月|每月|mo|month|monthly)(?:$|\s)/.test(s)) return 1;
  return null;
}
function formatRenewSpan(months) {
  if (months === 12) return '1 年';
  if (months === 24) return '2 年';
  if (months === 36) return '3 年';
  return `${months} 个月`;
}
function formatRenewLabel(cycle, months) {
  if (cycle && RENEW_CYCLE_LABELS[cycle]) return RENEW_CYCLE_LABELS[cycle];
  if (months === 1) return '按月';
  if (months === 3) return '按季';
  if (months === 6) return '按半年';
  if (months === 12) return '按年';
  if (months === 24) return '每 2 年';
  if (months === 36) return '每 3 年';
  return `+${months}月`;
}
function addMonthsYmd(y, m, d, months) {
  const total = y * 12 + (m - 1) + months;
  const ny = Math.floor(total / 12);
  const nm = (total % 12) + 1;
  const lastDay = new Date(Date.UTC(ny, nm, 0)).getUTCDate();
  return `${ny}-${String(nm).padStart(2, '0')}-${String(Math.min(d, lastDay)).padStart(2, '0')}`;
}
function expiryInfo(raw, node = null) {
  const s = text(raw);
  if (!s) return null;
  if (s === 'permanent') return { label: '长期', cls: 'is-perm', title: '长期 / 永久有效' };
  const m = s.match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (!m) return null;
  const ty = Number(m[1]), tm = Number(m[2]), td = Number(m[3]);
  const targetDay = Date.UTC(ty, tm - 1, td);
  const bjNow = new Date(Date.now() + 8 * 3600000);
  const todayDay = Date.UTC(bjNow.getUTCFullYear(), bjNow.getUTCMonth(), bjNow.getUTCDate());
  const days = Math.round((targetDay - todayDay) / 86400000);
  const autoRenew = !!(node && node.auto_renew);
  const renewMonths = Number.isInteger(node?.renew_months) && node.renew_months > 0
    ? node.renew_months
    : (RENEW_CYCLE_MONTHS[text(node?.renew_cycle)] || inferPriceMonths(node?.price) || 1);
  const cycleLbl = formatRenewLabel(text(node?.renew_cycle), renewMonths);
  const lastAuto = node?.last_auto_renew_at ? ` · 上次自动续费：${time(node.last_auto_renew_at)}` : '';
  if (days === -1 && autoRenew && node?.status === 'online') {
    const nextIso = addMonthsYmd(ty, tm, td, renewMonths);
    return {
      label: '↻ 待确认续费',
      cls: 'is-grace',
      title: `到期日：${s} · 正处于 24 小时宽限期；若明日起仍在线，将自动顺延 ${formatRenewSpan(renewMonths)} 至 ${nextIso}${lastAuto}`
    };
  }
  if (days < 0) {
    const extra = autoRenew ? ' · 已开启自动续费，但机器离线未触发顺延' : '';
    return { label: `已过期 ${Math.abs(days)} 天`, cls: 'is-over', title: `到期日：${s}${extra}${lastAuto}` };
  }
  const renewNote = autoRenew ? ` · 自动续费（${cycleLbl}，过完到期日宽限 24h 仍在线自动顺延）${lastAuto}` : '';
  if (days === 0) return { label: autoRenew ? '↻ 今日到期' : '今日到期', cls: 'is-soon', title: `到期日：${s}${renewNote}` };
  if (days <= 7) return { label: autoRenew ? `↻ 剩 ${days} 天` : `剩 ${days} 天`, cls: 'is-soon', title: `到期日：${s}${renewNote}` };
  return { label: autoRenew ? `↻ 剩 ${days} 天` : `剩 ${days} 天`, cls: autoRenew ? 'is-renew' : '', title: `到期日：${s}${renewNote}` };
}
function formatLocalDateIso(d) {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}
function syncRenewState(prefix) {
  const modeEl = $(prefix + '-expiry-mode');
  const wrap = $(prefix + '-renew-wrap');
  const chk = $(prefix + '-auto-renew');
  const cyc = $(prefix + '-renew-cycle');
  const hint = $(prefix + '-renew-hint');
  if (!modeEl || !chk || !cyc) return;
  const isDate = modeEl.value === 'date';
  chk.disabled = !isDate;
  if (!isDate) chk.checked = false;
  const enabled = isDate && chk.checked;
  cyc.disabled = !enabled;
  wrap?.classList.toggle('is-disabled', !isDate);
  if (!hint) return;
  if (!isDate) {
    hint.textContent = '选择「指定日期」后可开启自动续费。';
    return;
  }
  if (!enabled) {
    hint.textContent = '开启后，过完到期日并再宽限 24 小时若机器仍在线，将自动顺延到期日。';
    return;
  }
  const val = cyc.value || 'auto';
  if (val === 'auto') {
    const inferred = inferPriceMonths(readPriceCombo(prefix));
    if (inferred) {
      hint.textContent = `已开启：过完到期日宽限 24 小时仍在线，将跟随价格周期自动顺延 ${formatRenewSpan(inferred)}。`;
    } else {
      hint.textContent = '已开启：当前未从价格识别到周期，宽限 24 小时仍在线将默认顺延 1 个月，也可右侧手动指定。';
    }
  } else {
    const m = RENEW_CYCLE_MONTHS[val] || 1;
    hint.textContent = `已开启：过完到期日宽限 24 小时仍在线，将自动顺延 ${formatRenewSpan(m)}。`;
  }
}
function syncExpiryComboState(prefix) {
  const modeEl = $(prefix + '-expiry-mode');
  const dateEl = $(prefix + '-expiry-date');
  if (!modeEl || !dateEl) return;
  const isDate = modeEl.value === 'date';
  dateEl.disabled = !isDate;
  if (!isDate) dateEl.value = '';
  else if (!dateEl.value) {
    const now = new Date();
    dateEl.value = addMonthsYmd(now.getFullYear(), now.getMonth() + 1, now.getDate(), 1);
  }
  syncRenewState(prefix);
}
function readExpiryCombo(prefix) {
  const modeEl = $(prefix + '-expiry-mode');
  const dateEl = $(prefix + '-expiry-date');
  if (!modeEl) return '';
  if (modeEl.value === 'permanent') return 'permanent';
  if (modeEl.value === 'date') return text(dateEl?.value || '');
  return '';
}
function readRenewCombo(prefix) {
  const modeEl = $(prefix + '-expiry-mode');
  const chk = $(prefix + '-auto-renew');
  const cyc = $(prefix + '-renew-cycle');
  if (!modeEl || modeEl.value !== 'date' || !chk?.checked) {
    return { auto_renew: false, renew_cycle: '' };
  }
  const rawCyc = text(cyc?.value || '');
  return {
    auto_renew: true,
    renew_cycle: rawCyc && rawCyc !== 'auto' ? rawCyc : ''
  };
}
function fillExpiryCombo(prefix, raw, autoRenew = false, renewCycle = '') {
  const modeEl = $(prefix + '-expiry-mode');
  const dateEl = $(prefix + '-expiry-date');
  const chk = $(prefix + '-auto-renew');
  const cyc = $(prefix + '-renew-cycle');
  if (!modeEl || !dateEl) return;
  const s = text(raw);
  if (!s) {
    modeEl.value = 'none';
    dateEl.value = '';
    dateEl.disabled = true;
  } else if (s === 'permanent') {
    modeEl.value = 'permanent';
    dateEl.value = '';
    dateEl.disabled = true;
  } else if (/^\d{4}-\d{2}-\d{2}$/.test(s)) {
    modeEl.value = 'date';
    dateEl.disabled = false;
    dateEl.value = s;
  } else {
    modeEl.value = 'none';
    dateEl.value = '';
    dateEl.disabled = true;
  }
  if (chk) chk.checked = modeEl.value === 'date' && !!autoRenew;
  if (cyc) cyc.value = (renewCycle && RENEW_CYCLE_MONTHS[renewCycle]) ? renewCycle : 'auto';
  syncRenewState(prefix);
}
function bumpExpiryDate(prefix, months) {
  const modeEl = $(prefix + '-expiry-mode');
  const dateEl = $(prefix + '-expiry-date');
  if (!modeEl || !dateEl) return;
  let y, m, d;
  if (modeEl.value === 'date' && /^\d{4}-\d{2}-\d{2}$/.test(dateEl.value)) {
    [y, m, d] = dateEl.value.split('-').map(Number);
  } else {
    const now = new Date();
    y = now.getFullYear(); m = now.getMonth() + 1; d = now.getDate();
  }
  modeEl.value = 'date';
  dateEl.disabled = false;
  dateEl.value = addMonthsYmd(y, m, d, months);
  syncRenewState(prefix);
}
for (const pfx of ['preset', 'edit']) {
  $(pfx + '-price-currency')?.addEventListener('change', () => { syncPriceComboState(pfx); syncRenewState(pfx); });
  $(pfx + '-price-period')?.addEventListener('change', () => syncRenewState(pfx));
  $(pfx + '-price-amount')?.addEventListener('input', () => syncRenewState(pfx));
  $(pfx + '-expiry-mode')?.addEventListener('change', () => syncExpiryComboState(pfx));
  $(pfx + '-auto-renew')?.addEventListener('change', () => syncRenewState(pfx));
  $(pfx + '-renew-cycle')?.addEventListener('change', () => syncRenewState(pfx));
}
document.querySelectorAll('[data-expiry-bump]').forEach(btn => btn.addEventListener('click', () => {
  const [pfx, m] = (btn.dataset.expiryBump || '').split(':');
  if (pfx && Number(m) > 0) bumpExpiryDate(pfx, Number(m));
}));

const ALL_TEST_KEYS = ['ipquality', 'bgp', 'block', 'benchmark'];
const TRAFFIC_MODE_SHORT = { sum: '总和', max: '双向', out: '单向出站' };
const MB_BYTES = 1024 ** 2;
const GB_BYTES = 1024 ** 3;
const TB_BYTES = 1024 ** 4;

function fmtQuotaBytes(v) {
  if (!Number.isFinite(v) || v <= 0) return '0 B';
  const u = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
  let i = 0, n = v;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  if (i === 0) return `${Math.round(n)} B`;
  return `${n.toFixed(2).replace(/\.0+$|(\.\d*[1-9])0+$/, '$1')} ${u[i]}`;
}
function parseTrafficLimitBytes(prefix) {
  const raw = text($(prefix + '-traffic-limit')?.value || '');
  if (!raw) return 0;
  const num = Number(raw);
  if (!Number.isFinite(num) || num < 0) return NaN;
  if (num === 0) return 0;
  const unit = $(prefix + '-traffic-unit')?.value === 'TB' ? TB_BYTES : GB_BYTES;
  return Math.round(num * unit);
}
function parseTrafficUsedBytes(prefix) {
  const raw = text($(prefix + '-traffic-used')?.value || '');
  if (!raw) return null;
  const num = Number(raw);
  if (!Number.isFinite(num) || num < 0) return NaN;
  if (num === 0) return 0;
  const uVal = $(prefix + '-traffic-used-unit')?.value;
  const unit = uVal === 'TB' ? TB_BYTES : (uVal === 'MB' ? MB_BYTES : GB_BYTES);
  return Math.round(num * unit);
}
function syncTrafficComboState(prefix) {
  const bytes = parseTrafficLimitBytes(prefix);
  const active = Number.isFinite(bytes) && bytes > 0;
  const wrap = $(prefix + '-traffic-policy-wrap');
  const rstEl = $(prefix + '-traffic-reset');
  const dayEl = $(prefix + '-traffic-day');
  const warnEl = $(prefix + '-traffic-warn');
  const usedWrap = $(prefix + '-traffic-used-wrap');
  const usedEl = $(prefix + '-traffic-used');
  const usedUnitEl = $(prefix + '-traffic-used-unit');
  if (wrap) wrap.classList.toggle('is-disabled', !active);
  if (rstEl) rstEl.disabled = !active;
  if (warnEl) warnEl.disabled = !active;
  if (usedWrap) usedWrap.classList.toggle('is-disabled', !active);
  if (usedEl) usedEl.disabled = !active;
  if (usedUnitEl) usedUnitEl.disabled = !active;
  const isDay = rstEl?.value === 'day';
  if (dayEl) {
    dayEl.hidden = !isDay;
    dayEl.disabled = !(active && isDay);
  }
  window.HopSelect?.refresh();
}
function readTrafficCombo(prefix) {
  const raw = text($(prefix + '-traffic-limit')?.value || '');
  const limitBytes = parseTrafficLimitBytes(prefix);
  if (raw && (!Number.isFinite(limitBytes) || limitBytes < 0 || limitBytes > 1e18)) {
    throw new ApiError('流量上限请输入有效的非负数字（0 或留空代表不限）。');
  }
  const mode = $(prefix + '-traffic-mode')?.value || 'sum';
  const resetMode = $(prefix + '-traffic-reset')?.value || 'auto';
  const rawDay = Number($(prefix + '-traffic-day')?.value || 1);
  const resetDay = Number.isFinite(rawDay) ? Math.min(31, Math.max(1, Math.round(rawDay))) : 1;
  const rawWarn = Number($(prefix + '-traffic-warn')?.value || 85);
  const warnPct = Number.isFinite(rawWarn) ? Math.min(99, Math.max(50, Math.round(rawWarn))) : 85;
  const out = {
    limit_bytes: limitBytes || 0,
    mode,
    reset_mode: resetMode,
    reset_day: resetDay,
    warn_pct: warnPct
  };
  if (out.limit_bytes > 0) {
    const usedBytes = parseTrafficUsedBytes(prefix);
    if (usedBytes !== null) {
      if (!Number.isFinite(usedBytes) || usedBytes < 0 || usedBytes > 1e18) {
        throw new ApiError('本周期已用流量请输入有效的非负数字（留空代表保持当前累计值）。');
      }
      out.set_used_bytes = usedBytes;
    } else if (prefix === 'edit' && $('edit-traffic-reset-now')?.checked) {
      out.reset_cycle_now = true;
    }
  }
  return out;
}
function fillTrafficCombo(prefix, cfg = null, quota = null) {
  const limEl = $(prefix + '-traffic-limit');
  const unitEl = $(prefix + '-traffic-unit');
  const modeEl = $(prefix + '-traffic-mode');
  const rstEl = $(prefix + '-traffic-reset');
  const dayEl = $(prefix + '-traffic-day');
  const warnEl = $(prefix + '-traffic-warn');
  const usedEl = $(prefix + '-traffic-used');
  const usedUnitEl = $(prefix + '-traffic-used-unit');
  const limBytes = Number(cfg?.limit_bytes) || 0;
  if (limEl && unitEl) {
    if (limBytes <= 0) {
      limEl.value = '';
      unitEl.value = 'GB';
    } else if (limBytes >= TB_BYTES && Math.abs(limBytes / TB_BYTES - Math.round((limBytes / TB_BYTES) * 100) / 100) < 1e-4) {
      unitEl.value = 'TB';
      limEl.value = String(Math.round((limBytes / TB_BYTES) * 100) / 100);
    } else {
      unitEl.value = 'GB';
      limEl.value = String(Math.round((limBytes / GB_BYTES) * 100) / 100);
    }
  }
  if (usedEl) usedEl.value = '';
  if (usedUnitEl) usedUnitEl.value = 'GB';
  if (modeEl) modeEl.value = ['sum', 'max', 'out'].includes(cfg?.mode) ? cfg.mode : 'sum';
  if (rstEl) rstEl.value = ['auto', 'day', 'never'].includes(cfg?.reset_mode) ? cfg.reset_mode : 'auto';
  if (dayEl) dayEl.value = String(Number(cfg?.reset_day) >= 1 && Number(cfg?.reset_day) <= 31 ? Number(cfg.reset_day) : 1);
  if (warnEl) {
    const wp = String(Number(cfg?.warn_pct) || 85);
    warnEl.value = ['80', '85', '90', '95'].includes(wp) ? wp : '85';
  }
  if (prefix === 'edit') {
    const qBox = $('edit-traffic-quota-box');
    const qTxt = $('edit-traffic-quota-text');
    const rstNow = $('edit-traffic-reset-now');
    if (rstNow) rstNow.checked = false;
    if (usedEl) {
      usedEl.placeholder = (quota && quota.enabled)
        ? `当前 ${fmtQuotaBytes(quota.used_bytes || 0)}，输入新值覆盖（如 61.01）`
        : '留空保持当前值，填实际已用（如 61.01）';
    }
    if (qBox && qTxt) {
      if (quota && quota.enabled) {
        qBox.hidden = false;
        qBox.classList.toggle('is-warn', !!quota.warn_reached && !quota.exhausted);
        qBox.classList.toggle('is-exhausted', !!quota.exhausted);
        const stPrefix = quota.exhausted ? '🛑 已耗尽并自动停测 · ' : (quota.warn_reached ? '🟠 即将耗尽 · ' : '当前周期已用 ');
        const nextTxt = quota.next_reset ? ` · 下次重置 ${quota.next_reset}` : ' · 一次性流量不自动重置';
        qTxt.textContent = `${stPrefix}${fmtQuotaBytes(quota.used_bytes || 0)} / ${fmtQuotaBytes(quota.limit_bytes || 0)}（${Number(quota.usage_pct || 0).toFixed(1)}% · ${TRAFFIC_MODE_SHORT[quota.mode] || '总和'}）${nextTxt}`;
      } else {
        qBox.hidden = true;
        qBox.classList.remove('is-warn', 'is-exhausted');
        qTxt.textContent = '';
      }
    }
  }
  syncTrafficComboState(prefix);
}
function getTestCheckboxes(prefix) {
  return [...document.querySelectorAll(`input[data-test-chk="${prefix}"]`)];
}
function syncTestsComboState(prefix) {
  const boxes = getTestCheckboxes(prefix);
  const enabledKeys = new Set(boxes.filter(b => b.checked).map(b => b.dataset.testKey));
  const enabledCnt = enabledKeys.size;
  const totalCnt = boxes.length || ALL_TEST_KEYS.length;
  const lbl = $(prefix + '-tests-count');
  if (lbl) {
    lbl.classList.toggle('is-idle', enabledCnt === 0);
    lbl.classList.toggle('is-partial', enabledCnt > 0 && enabledCnt < totalCnt);
    lbl.textContent = enabledCnt === totalCnt
      ? `全部启用 ${enabledCnt} / ${totalCnt}`
      : enabledCnt === 0
        ? `仅保持在线 0 / ${totalCnt}`
        : `已启用 ${enabledCnt} / ${totalCnt}`;
  }
  const activePreset = enabledCnt === totalCnt
    ? 'all'
    : enabledCnt === 0
      ? 'online'
      : (enabledCnt === 1 && enabledKeys.has('block'))
        ? 'nat'
        : '';
  document.querySelectorAll(`[data-tests-preset^="${prefix}:"]`).forEach(btn => {
    const mode = (btn.dataset.testsPreset || '').split(':')[1] || '';
    const on = mode === activePreset;
    btn.classList.toggle('on', on);
    btn.setAttribute('aria-pressed', String(on));
  });
}
function fillTestsCombo(prefix, cfg = null) {
  for (const box of getTestCheckboxes(prefix)) {
    const k = box.dataset.testKey;
    box.checked = cfg && typeof cfg === 'object' && typeof cfg[k] === 'boolean' ? cfg[k] : true;
  }
  syncTestsComboState(prefix);
}
function applyTestsPreset(prefix, mode) {
  const natKeep = new Set(['block']);
  for (const box of getTestCheckboxes(prefix)) {
    const k = box.dataset.testKey;
    if (mode === 'all') box.checked = true;
    else if (mode === 'nat') box.checked = natKeep.has(k);
    else box.checked = false;
  }
  syncTestsComboState(prefix);
}
function readTestsCombo(prefix) {
  const out = {};
  for (const k of ALL_TEST_KEYS) out[k] = true;
  for (const box of getTestCheckboxes(prefix)) {
    const k = box.dataset.testKey;
    if (k && ALL_TEST_KEYS.includes(k)) out[k] = !!box.checked;
  }
  return out;
}
for (const pfx of ['preset', 'edit']) {
  $(pfx + '-traffic-limit')?.addEventListener('input', () => syncTrafficComboState(pfx));
  $(pfx + '-traffic-unit')?.addEventListener('change', () => syncTrafficComboState(pfx));
  $(pfx + '-traffic-reset')?.addEventListener('change', () => syncTrafficComboState(pfx));
}
$('edit-traffic-used')?.addEventListener('input', () => {
  if (text($('edit-traffic-used')?.value || '') && $('edit-traffic-reset-now')) {
    $('edit-traffic-reset-now').checked = false;
  }
});
$('edit-traffic-reset-now')?.addEventListener('change', e => {
  if (e.target.checked && $('edit-traffic-used')) {
    $('edit-traffic-used').value = '';
  }
});
for (const pfx of ['preset', 'edit']) {
  getTestCheckboxes(pfx).forEach(box => box.addEventListener('change', () => {
    syncTestsComboState(pfx);
    if (pfx === 'preset') scheduleEnrollPresetSync();
  }));
}
document.querySelectorAll('[data-tests-preset]').forEach(btn => btn.addEventListener('click', () => {
  const [pfx, mode] = (btn.dataset.testsPreset || '').split(':');
  if (pfx && mode) {
    applyTestsPreset(pfx, mode);
    if (pfx === 'preset') scheduleEnrollPresetSync();
  }
}));
