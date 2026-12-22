// ── 机器资料：清单里的摘要，以及编辑与接入预置共用的字段 ───────────────────
const specsFor = n => n.specs || autoSpecs(n.hardware);
function compactNodeSummary(n) {
  const provider = n.provider.toLowerCase() === n.name.toLowerCase() ? '' : n.provider;
  const line = parts => parts.filter(Boolean).join(' · ');
  const display = line([n.location || resolveCountryCode(n), provider, n.specs || compactHardware(n.hardware), n.price]) || '—';
  return { display, full: line([n.location || n.geo?.country_code, n.provider, specsFor(n), n.price]) || display };
}
function ipv4Tag({ management_probe, connected }) {
  const { status, rtt_ms } = management_probe?.ipv4 || {};
  if (status === 'ok') return ['v4-on', `IPv4 连通 · ${rtt_ms.toFixed(1)} ms`];
  if (status === 'failed') return ['is-err', 'IPv4 管理探测失败'];
  return connected ? ['v4-on', 'IPv4 已接入'] : ['is-off', 'IPv4 待采集'];
}
function ipv6Tag({ management_probe, ipv6_configured: configured, ipv6_egress: egress }) {
  const { status, rtt_ms } = management_probe?.ipv6 || {};
  if (status === 'ok') return ['v6-on', `公网 IPv6 连通 · ${rtt_ms.toFixed(1)} ms`];
  if (egress) return ['v6-on', '公网 IPv6 出口可用'];
  if (configured && egress === false) return ['is-warn', '网卡已配置本地 IPv6 地址，但公网 IPv6 出口不可达（仅采集 IPv4）', 'IPv6 无公网'];
  if (configured && status === 'failed') return ['is-warn', 'IPv6 已配置（管理探测未通）'];
  if (configured) return ['v6-on', 'IPv6 已配置（公网出口检测中）'];
  if (configured === false || egress === false) return ['is-off', '纯 IPv4 机器（未配置公网 IPv6）', '无 IPv6'];
  return ['is-off', 'IPv6 待采集'];
}
const buildProtoTags = n => h('span.proto-tags', [['IPv4', ipv4Tag(n)], ['IPv6', ipv6Tag(n)]]
  .map(([name, [cls, title, label = name]]) => h('span.proto-tag.' + cls, { title }, label)));
const safeOrigin = value => {
  try {
    const u = new URL(value);
    if (u.username || u.password || u.search || u.hash || u.pathname !== '/') return '';
    return u.protocol === 'https:' || (u.protocol === 'http:' && ['localhost','127.0.0.1','[::1]'].includes(u.hostname)) ? u.origin : '';
  } catch { return ''; }
};

for (const host of document.querySelectorAll('[data-fields]')) {
  const [form, name] = host.dataset.fields.split(':');
  host.insertAdjacentHTML('afterbegin', $(name + '-fields').innerHTML.replaceAll('{form}', form));
}
$('edit-price-amount').placeholder = '仅填数字，如 35';
document.querySelector('#node-form .tests-chk-grid').setAttribute('aria-label', '单机启用的测试项目');
// The fields of one form, by the name they share: formFields('edit')('price-amount').
const formFields = form => name => $(`${form}-${name}`);

// ── 价格 ──
const currencyNames = { '￥': '¥', 'CN¥': '¥', RMB: '¥', CNY: '¥', '＄': '$', USD: '$', EUR: '€', GBP: '£', HKD: 'HK$', TWD: 'NT$', JPY: 'JP¥' };
const pricePeriods = [
  ['/ 月', /^\/?\s*(月|mo|month|每月)$/], ['/ 季', /^\/?\s*(季|季度|quarter|每季)$/], ['/ 半年', /^\/?\s*(半年|semiannual|半年度)$/],
  ['/ 年', /^\/?\s*(年|yr|year|每年)$/], ['/ 2年', /^\/?\s*(2年|两年|二年|2yr)$/], ['/ 3年', /^\/?\s*(3年|三年|3yr)$/],
  ['一次性', /^(一次性|永久|买断|once|lifetime)$/],
];
function readPriceCombo(form) {
  const field = formFields(form), amount = field('price-amount').value.trim(), currency = field('price-currency').value, period = field('price-period').value;
  if (currency === 'free') return '免费';
  if (!amount || /^(HK\$|NT\$|JP¥|[¥￥$＄€£])/.test(amount)) return amount;
  const price = /^\d+(\.\d+)?$/.test(amount) ? currency + amount : amount;
  return period ? `${price} ${period}` : price;
}
function syncPrice(form) {
  const field = formFields(form), isFree = field('price-currency').value === 'free';
  field('price-amount').disabled = field('price-period').disabled = isFree;
  if (isFree) field('price-amount').value = '';
}
function fillPriceCombo(form, price) {
  const field = formFields(form), m = price.match(/^(HK\$|NT\$|JP¥|CN¥|RMB|CNY|USD|EUR|GBP|HKD|TWD|JPY|[¥￥$＄€£])\s*(\d+(?:\.\d+)?)\s*(.*)$/i);
  let currency = '¥', amount = price, period = price ? '' : '/ 月';
  if (/^(免费|free)$/i.test(price)) [currency, amount, period] = ['free', '', '/ 月'];
  else if (m) {
    currency = m[1].toUpperCase();
    currency = currencyNames[currency] || currency;
    amount = m[2];
    period = pricePeriods.find(([, words]) => words.test(m[3].trim().toLowerCase()))?.[0] || '';
  }
  field('price-currency').value = currency;
  field('price-amount').value = amount;
  field('price-period').value = period;
  syncPrice(form);
}

// ── 到期与自动续费 ──
const renewCycles = { monthly: [1, '按月'], quarterly: [3, '按季'], semiannual: [6, '按半年'], annual: [12, '按年'], biennial: [24, '每 2 年'], triennial: [36, '每 3 年'] };
const renewLabel = months => Object.values(renewCycles).find(cycle => cycle[0] === months)[1];
const renewSpan = months => months % 12 ? `${months} 个月` : `${months / 12} 年`;
// The server reads the billing period out of a price the same way.
const priceMonths = [
  [36, /(?:^|[\s/])(?:3\s*年|三年|3\s*yr|triennial)(?:$|\s)/], [24, /(?:^|[\s/])(?:2\s*年|两年|二年|2\s*yr|biennial)(?:$|\s)/],
  [6, /(?:^|[\s/])(?:半年|半年度|semiannual|half[\s-]?year)(?:$|\s)/], [3, /(?:^|[\s/])(?:季|季度|每季|quarter|quarterly)(?:$|\s)/],
  [12, /(?:^|[\s/])(?:年|每年|yr|year|annual|yearly)(?:$|\s)/], [1, /(?:^|[\s/])(?:月|每月|mo|month|monthly)(?:$|\s)/],
];
function inferPriceMonths(price) {
  const s = price.toLowerCase();
  if (/(?:^|[\s/])(?:免费|free|一次性|永久|买断|once|lifetime)(?:$|[\s/])/.test(s)) return null;
  return priceMonths.find(([, words]) => words.test(s))?.[0];
}
function addMonths(date, months) {
  const [y, m, d] = date.split('-').map(Number), month = m - 1 + months;
  const lastDay = new Date(Date.UTC(y, month + 1, 0)).getUTCDate();
  return new Date(Date.UTC(y, month, Math.min(d, lastDay))).toISOString().slice(0, 10);
}
function expiryInfo({ expires_at: date, auto_renew: auto, renew_months: months, last_auto_renew_at, status }) {
  if (!date) return null;
  if (date === 'permanent') return { label: '长期', cls: 'is-perm', title: '长期 / 永久有效' };
  const beijingToday = new Date(Date.now() + 8 * 3600000).toISOString().slice(0, 10);
  const days = (Date.parse(date) - Date.parse(beijingToday)) / 86400000;
  const last = last_auto_renew_at ? ` · 上次自动续费：${time(last_auto_renew_at)}` : '';
  if (days === -1 && auto && status === 'online') return {
    label: '↻ 待确认续费', cls: 'is-grace',
    title: `到期日：${date} · 正处于 24 小时宽限期；若明日起仍在线，将自动顺延 ${renewSpan(months)} 至 ${addMonths(date, months)}${last}`,
  };
  if (days < 0) return { label: `已过期 ${-days} 天`, cls: 'is-over', title: `到期日：${date}${auto ? ' · 已开启自动续费，但机器离线未触发顺延' : ''}${last}` };
  return {
    label: (auto ? '↻ ' : '') + (days ? `剩 ${days} 天` : '今日到期'), cls: days <= 7 ? 'is-soon' : auto ? 'is-renew' : '',
    title: `到期日：${date}` + (auto ? ` · 自动续费（${renewLabel(months)}，过完到期日宽限 24h 仍在线自动顺延）${last}` : ''),
  };
}
function syncRenew(form) {
  const field = formFields(form), isDate = field('expiry-mode').value === 'date', auto = field('auto-renew'), cycle = field('renew-cycle');
  auto.disabled = !isDate;
  if (!isDate) auto.checked = false;
  cycle.disabled = !auto.checked;
  field('renew-wrap').classList.toggle('is-disabled', !isDate);
  const picked = renewCycles[cycle.value]?.[0], inferred = inferPriceMonths(readPriceCombo(form));
  field('renew-hint').textContent = !isDate ? '选择「指定日期」后可开启自动续费。'
    : !auto.checked ? '开启后，过完到期日并再宽限 24 小时若机器仍在线，将自动顺延到期日。'
    : picked ? `已开启：过完到期日宽限 24 小时仍在线，将自动顺延 ${renewSpan(picked)}。`
    : inferred ? `已开启：过完到期日宽限 24 小时仍在线，将跟随价格周期自动顺延 ${renewSpan(inferred)}。`
    : '已开启：当前未从价格识别到周期，宽限 24 小时仍在线将默认顺延 1 个月，也可右侧手动指定。';
}
function setExpiry(form, mode, date) {
  const field = formFields(form);
  field('expiry-mode').value = mode;
  field('expiry-date').disabled = mode !== 'date';
  field('expiry-date').value = mode === 'date' ? date : '';
  syncRenew(form);
}
function fillExpiryCombo(form, date = '', autoRenew = false, cycle = '') {
  formFields(form)('auto-renew').checked = autoRenew;
  formFields(form)('renew-cycle').value = cycle || 'auto';
  setExpiry(form, !date ? 'none' : date === 'permanent' ? 'permanent' : 'date', date);
}
function readExpiryCombo(form) {
  const field = formFields(form), mode = field('expiry-mode').value, auto_renew = field('auto-renew').checked, cycle = field('renew-cycle').value;
  return {
    expires_at: mode === 'date' ? field('expiry-date').value : mode === 'permanent' ? mode : '',
    auto_renew, renew_cycle: auto_renew && cycle !== 'auto' ? cycle : '',
  };
}
onPick('expiry-bump', bump => {
  const [form, months] = bump.split(':');
  setExpiry(form, 'date', addMonths(formFields(form)('expiry-date').value || localDate(new Date()), Number(months)));
});

// ── 流量限额 ──
const TRAFFIC_MODE_SHORT = { sum: '总和', max: '双向', out: '单向出站' };
const trafficUnits = { MB: 1024 ** 2, GB: 1024 ** 3, TB: 1024 ** 4 };
// An empty field reads as null, and anything but a number from 0 up as NaN.
function readTrafficBytes(amount, unit) {
  const raw = amount.value.trim();
  if (!raw) return null;
  return Number(raw) >= 0 ? Math.round(Number(raw) * trafficUnits[unit.value]) : NaN;
}
const readTrafficLimit = field => readTrafficBytes(field('traffic-limit'), field('traffic-unit')) ?? 0;
function syncTraffic(form) {
  const field = formFields(form), active = readTrafficLimit(field) > 0, byDay = field('traffic-reset').value === 'day';
  for (const name of ['traffic-policy-wrap', 'traffic-used-wrap']) field(name).classList.toggle('is-disabled', !active);
  for (const name of ['traffic-reset', 'traffic-warn', 'traffic-used', 'traffic-used-unit']) field(name).disabled = !active;
  field('traffic-day').hidden = !byDay;
  field('traffic-day').disabled = !active || !byDay;
}
function readTrafficCombo(form) {
  const field = formFields(form), limit_bytes = readTrafficLimit(field);
  if (!(limit_bytes <= 1e18)) throw new ApiError('流量上限请输入有效的非负数字（0 或留空代表不限）。');
  const config = {
    limit_bytes, mode: field('traffic-mode').value, reset_mode: field('traffic-reset').value,
    reset_day: Math.min(31, Math.max(1, Math.round(Number(field('traffic-day').value) || 1))), warn_pct: Number(field('traffic-warn').value),
  };
  if (!limit_bytes) return config;
  const used = readTrafficBytes(field('traffic-used'), field('traffic-used-unit'));
  if (used === null) return field('traffic-reset-now')?.checked ? { ...config, reset_cycle_now: true } : config;
  if (!(used <= 1e18)) throw new ApiError('本周期已用流量请输入有效的非负数字（留空代表保持当前累计值）。');
  return { ...config, set_used_bytes: used };
}
function fillTrafficCombo(form, config = { limit_bytes: 0, mode: 'sum', reset_mode: 'auto', reset_day: 1, warn_pct: 85 }) {
  const field = formFields(form), { GB, TB } = trafficUnits, limit = config.limit_bytes;
  const hundredths = n => Math.round(n * 100) / 100, inTb = limit >= TB && Math.abs(limit / TB - hundredths(limit / TB)) < 1e-4;
  field('traffic-limit').value = limit ? hundredths(limit / (inTb ? TB : GB)) : '';
  field('traffic-unit').value = inTb ? 'TB' : 'GB';
  field('traffic-used').value = '';
  field('traffic-used-unit').value = 'GB';
  field('traffic-mode').value = config.mode;
  field('traffic-reset').value = config.reset_mode;
  field('traffic-day').value = config.reset_day;
  field('traffic-warn').value = config.warn_pct;
  if (!field('traffic-warn').value) field('traffic-warn').value = 85;
  syncTraffic(form);
}
function showEditQuota(quota) {
  const box = $('edit-traffic-quota-box');
  $('edit-traffic-reset-now').checked = false;
  $('edit-traffic-used').placeholder = quota ? `当前 ${fmtQuotaBytes(quota.used_bytes)}，输入新值覆盖（如 61.01）` : '留空保持当前值，填实际已用（如 61.01）';
  box.hidden = !quota;
  box.classList.toggle('is-warn', Boolean(quota?.warn_reached && !quota.exhausted));
  box.classList.toggle('is-exhausted', Boolean(quota?.exhausted));
  $('edit-traffic-quota-text').textContent = !quota ? ''
    : (quota.exhausted ? '🛑 已耗尽并自动停测 · ' : quota.warn_reached ? '🟠 即将耗尽 · ' : '当前周期已用 ')
      + `${fmtQuotaBytes(quota.used_bytes)} / ${fmtQuotaBytes(quota.limit_bytes)}（${quota.usage_pct.toFixed(1)}% · ${TRAFFIC_MODE_SHORT[quota.mode]}）`
      + (quota.next_reset ? ` · 下次重置 ${quota.next_reset}` : ' · 一次性流量不自动重置');
}
// A new reading and starting the cycle over exclude each other.
$('edit-traffic-used').addEventListener('input', () => { if (val('edit-traffic-used')) $('edit-traffic-reset-now').checked = false; });
$('edit-traffic-reset-now').addEventListener('change', e => { if (e.target.checked) $('edit-traffic-used').value = ''; });

// ── 监控测试项目 ──
const ALL_TEST_KEYS = ['ipquality', 'bgp', 'block', 'benchmark'];
const testsOn = config => ALL_TEST_KEYS.filter(key => config[key]).length;
const testsPresets = { all: () => true, nat: key => key === 'block', online: () => false };
const testBoxes = form => [...document.querySelectorAll(`[data-test-chk="${form}"]`)];
const readTestsCombo = form => Object.fromEntries(testBoxes(form).map(box => [box.dataset.testKey, box.checked]));
function syncTests(form) {
  const config = readTestsCombo(form), on = testsOn(config), total = ALL_TEST_KEYS.length, count = $(form + '-tests-count');
  count.classList.toggle('is-idle', !on);
  count.classList.toggle('is-partial', on > 0 && on < total);
  count.textContent = `${on === total ? '全部启用' : on ? '已启用' : '仅保持在线'} ${on} / ${total}`;
  for (const btn of document.querySelectorAll(`[data-tests-preset^="${form}:"]`)) {
    const wants = testsPresets[btn.dataset.testsPreset.split(':')[1]], picked = ALL_TEST_KEYS.every(key => wants(key) === config[key]);
    btn.classList.toggle('on', picked);
    btn.setAttribute('aria-pressed', picked);
  }
}
function pickTests(form, wants) {
  for (const box of testBoxes(form)) box.checked = wants(box.dataset.testKey);
  syncTests(form);
}
onPick('tests-preset', preset => {
  const [form, name] = preset.split(':');
  pickTests(form, testsPresets[name]);
});

for (const form of ['preset', 'edit']) {
  const field = formFields(form);
  field('price-currency').addEventListener('change', () => { syncPrice(form); syncRenew(form); });
  field('price-amount').addEventListener('input', () => syncRenew(form));
  for (const name of ['price-period', 'auto-renew', 'renew-cycle']) field(name).addEventListener('change', () => syncRenew(form));
  field('expiry-mode').addEventListener('change', e => setExpiry(form, e.target.value, field('expiry-date').value || addMonths(localDate(new Date()), 1)));
  for (const name of ['traffic-limit', 'traffic-unit', 'traffic-reset']) field(name).addEventListener('input', () => syncTraffic(form));
  testBoxes(form).forEach(box => box.addEventListener('change', () => syncTests(form)));
}
