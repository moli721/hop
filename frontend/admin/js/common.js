const $ = id => document.getElementById(id);
const CN_PROVINCES = ['北京', '天津', '河北', '山西', '内蒙古', '辽宁', '吉林', '黑龙江', '上海', '江苏', '浙江', '安徽', '福建', '江西', '山东', '河南', '湖北', '湖南', '广东', '广西', '海南', '重庆', '四川', '贵州', '云南', '西藏', '陕西', '甘肃', '青海', '宁夏', '新疆'];
const CN_CARRIERS = ['电信', '联通', '移动'];
const allRouteTargets = () => new Set(CN_PROVINCES.flatMap(prov => CN_CARRIERS.map(car => `${prov}:${car}`)));
// What one signed-in session loads and picks; signing out starts it over.
const sessionState = () => ({
  origin: '', loaded: false, shownSettings: new Set(), nodes: [], targets: [], targetsLoaded: false, latestAgentVersion: '',
  editing: null, revoke: null, scheduledTasks: [],
  nodeStatus: 'all', nodeSort: { mode: 'auto', by: 'group_region', dir: 'asc' }, selectedNodes: new Set(), onlyOutdatedFilter: false, upgradeNodeIds: [],
  cnDisplaySelected: new Set(), cnDisplayNodes: new Set(), cnDisplayInterval: 60, cnDefaultProvince: '', intlNodes: new Set(), intlInterval: 300,
  ipqKeys: {}, ipqClearKeys: new Set(), speedTargets: new Set(), routeTargets: allRouteTargets(), routeNodes: new Set(),
  blockOverview: null, blockFilter: 'all', blockDraftTargets: [], blockDetailNodeId: null,
  overviewData: null, ovGroup: 'all', ovBwModel: null,
  alertData: null, backupData: null, account: null, accountSessions: [],
  mcpData: null, mcpNewScope: 'read', mcpTransport: 'http', mcpClient: 'antigravity', mcpCreatedPlainToken: '', mcpCreatedTokenId: null,
});
const ui = {
  ...sessionState(),
  authenticated: false, sseConnected: false, view: 'overview', noticeTimer: 0, ovTimer: 0,
  // Counters that let a late reply notice that a newer request, or a sign-out, has overtaken it.
  revision: 0, historyRun: 0, listRun: 0, auditRun: 0, targetRun: 0, blockRun: 0, overviewRun: 0, ledgerRun: 0, nodeSortRun: 0, systemRun: 0, forwardingAuditRun: 0,
  forwardingEnabled: false, forwardingOnline: null, forwardingAlertSettings: null, forwardingAuditEntries: [],
  nodeEndpoints: [], upgradeTab: 'system',
  editingCustomTask: null, customTaskView: 'by-task', customTaskSelectedNodes: new Set(), ctNodeFilter: 'all', ctNodeExpanded: null,
  ctSorting: false, ctOverviewInitial: 'none', ctOverviewTouched: false,
  auditEvents: [], blockPollTimers: [],
  ovLoadMode: 'combined', ovTrafficWin: 'today', ovTrafficManual: false, ovRegionMore: false, ovHovering: false,
  ledgerData: null, ledgerDays: 90, ledgerSelected: 'all', ledgerSort: 'today', ledgerQuery: '',
};
const statusNames = new Map([['pending', '等待心跳'], ['online', '在线'], ['offline', '离线']]);
const pageText = {
  overview: '概览', nodes: '机器', latency: '延迟任务', targets: '质量检测', block: 'IP 封锁',
  'fl-routes': '转发链路', 'fl-singbox': '代理节点', 'fl-subscriptions': '客户端订阅', 'fl-traffic-audit': '流量审计', 'fl-console': 'SSH 终端',
  audit: '操作日志', system: '系统设置', account: '个人中心'
};
const actionNames = new Map([
  ['target_reorder','调整延迟任务排序'],
  ['login','登录'], ['login_failed','登录失败'], ['logout','退出登录'], ['admin_init','初始化管理员账号'], ['admin_profile_update','修改账号资料'], ['admin_password_change','修改登录密码'], ['admin_password_reset','重置随机密码'], ['admin_password_reset_cli','命令行重置密码'], ['admin_sessions_revoke','注销其他设备会话'], ['create','新增机器'],
  ['edit','编辑机器'], ['node_sort','调整机器排序'], ['batch_publish','批量发布机器'], ['batch_unpublish','批量下架机器'], ['batch_group','批量修改分组'], ['publish','发布机器'],
  ['unpublish','下架机器'], ['forwarding_ssh_deploy','SSH 直连部署'], ['forwarding_ssh_attach','SSH 直连开启转发'], ['forwarding_probe','转发连通性探测'], ['forwarding_repair','修复转发组件'], ['revoke','撤销凭据'],
  ['enrollment','生成注册令牌'], ['enroll','Agent 注册'], ['agent_upgrade_trigger','下发探针升级'], ['agent_enrolled','Agent 已注册'], ['auto_renew','自动续费顺延'], ['delete','删除机器'], ['bgp_trigger','触发 BGP 刷新'], ['report_bgp','查询 BGP 快照'], ['report_ipquality','更新 IP 质量报告'], ['report_trace','导入回程路由'], ['target_create','新增测速点'], ['target_edit','编辑测速点'], ['target_delete','删除测速点'], ['node_custom_targets','调整机器自定义延迟任务'], ['node_overview_latency','设置概览延迟展示'], ['cn_latency_display_save','更新全国三网延迟'], ['intl_latency_config_save','切换国际节点延迟'], ['target_sync_zstatic','同步 Zstatic 全国三网'], ['target_sync_intl','同步国际端点'], ['speedtest_trigger','触发单线程测速'], ['speed_config_save','保存测速配置'], ['ipquality_trigger','触发 IP 质量检测'], ['ipquality_config_save','保存 IP 质量配置'], ['benchmark_trigger','触发硬件基准跑分'], ['route_trigger','触发路由追踪'], ['route_config_save','保存路由配置'], ['block_trigger','触发 IP 封锁检测'], ['block_config_save','保存封锁检测配置'], ['task_schedule','创建定时预约任务'], ['task_cancel','取消定时预约任务'], ['scheduled_ipquality_dispatch','定时下发 IP 质量检测'], ['scheduled_speedtest_dispatch','定时下发单线程测速'], ['scheduled_route_dispatch','定时下发路由追踪'], ['scheduled_block_dispatch','定时下发 IP 封锁检测'],
  ['alert_config_save','保存告警配置'], ['forwarding_alert_config_save','保存转发通知'], ['branding_save','保存站点品牌'], ['backup_config_save','保存备份策略'], ['report_interval_save','修改上报间隔'], ['backup_create','创建本地快照'], ['backup_delete','删除本地快照'], ['backup_export_db','导出数据库热备'], ['backup_export_config','导出 JSON 配置包'],
  ['mcp_token_create','创建 MCP 密钥'], ['mcp_token_update','更新 MCP 密钥'], ['mcp_token_revoke','吊销 MCP 密钥'], ['mcp_auth_failed','MCP 鉴权失败'], ['mcp_tool_write','MCP 运维编排'], ['mcp_ssh_exec','MCP 节点 SSH'], ['mcp_ssh_blocked','拦截高危 SSH']
]);
const text = value => typeof value === 'string' ? value.trim() : '';
const integer = value => Number.isSafeInteger(value) && value > 0;
// h('button.btn.small', {title: '…', click: run}, '保存', child, …) builds one element. The attributes come first and are optional:
// a function listens for the event of that name; null, undefined and false are left out, here and in the content.
function h(spec, ...content) {
  const [tag, ...classes] = spec.split('.');
  const el = document.createElement(tag);
  if (classes.length) el.className = classes.join(' ');
  if (tag === 'button') el.type = 'button';
  if (content[0]?.constructor === Object) {
    for (const [name, value] of Object.entries(content.shift())) {
      if (typeof value === 'function') el.addEventListener(name, value);
      else if (name === 'checked' || name === 'value') el[name] = value;
      else if (value !== null && value !== undefined && (value !== false || name.startsWith('aria-'))) el.setAttribute(name, value === true && !name.startsWith('aria-') ? '' : value);
    }
  }
  el.append(...content.flat().filter(c => c !== null && c !== undefined && c !== false && c !== ''));
  return el;
}
// A table row: each cell is its text, or a ready <td>.
const row = (...cells) => h('tr', cells.map(c => c?.tagName === 'TD' ? c : h('td', c)));
const close = id => $(id).close();
const open = id => { if (!$(id).open) $(id).showModal(); };
const val = id => $(id).value.trim();
// Buttons that pick one of several values carry it as data-<name>="value".
const pickButtons = name => [...document.querySelectorAll(`[data-${name}]`)];
function markPicked(name, value, state = 'aria-pressed', className = 'on') {
  for (const btn of pickButtons(name)) {
    const on = btn.getAttribute('data-' + name) === String(value);
    btn.classList.toggle(className, on);
    btn.setAttribute(state, on);
  }
}
const onPick = (name, pick) => pickButtons(name).forEach(btn => btn.addEventListener('click', () => pick(btn.getAttribute('data-' + name), btn)));
// Runs once per click: the button stays disabled until the work ends, and a failure goes to the notice.
const onClick = (id, run) => $(id).addEventListener('click', () => busy($(id), () => run($(id))));
// A failure shows in the error line of its dialog or form, and in the notice once that dialog is closed.
async function showFailureIn(note, run) {
  empty(note, '');
  try { await run(); } catch (err) {
    if (err.silent || note.closest('dialog')?.open === false) throw err;
    empty(note, err.message);
  }
}
const onSubmit = (formId, errorId, send) => $(formId).addEventListener('submit', e => {
  e.preventDefault();
  busy($(formId).querySelector('[type=submit]'), () => showFailureIn($(errorId), send));
});
const refuse = (inputId, message) => {
  $(inputId).focus();
  throw new ApiError(message);
};
async function copyElement(el, value, message) {
  try { await navigator.clipboard.writeText(value); tell(message); }
  catch {
    if (el instanceof HTMLInputElement) el.select();
    else getSelection().selectAllChildren(el);
    tell('内容已选中，可按 Ctrl+C 或 ⌘C 复制。');
  }
}
function flashCopied(btn, idleText = '复制命令') {
  btn.textContent = '✓ 已复制';
  btn.classList.add('copied');
  setTimeout(() => { btn.textContent = idleText; btn.classList.remove('copied'); }, 1800);
}
// A copy button beside the element that shows the text.
function onCopy(buttonId, sourceId, message, value = () => $(sourceId).textContent) {
  const btn = $(buttonId), label = btn.textContent;
  btn.addEventListener('click', async () => {
    await copyElement($(sourceId), value(), message);
    flashCopied(btn, label);
  });
}
// A notice may carry one action, e.g. tell('已下架 1 台', false, {label: '撤销', onClick}); it then stays up for 8 seconds.
const tell = (message, error = false, action = null) => {
  clearTimeout(ui.noticeTimer);
  const n = $('notice');
  n.replaceChildren();
  if (message) n.append(h('span', message));
  if (message && action) n.append(h('button.notice-act', { click: () => { clearTimeout(ui.noticeTimer); n.hidden = true; action.onClick(); } }, action.label));
  n.classList.toggle('failure', error);
  n.hidden = !message;
  if (message && !error) ui.noticeTimer = setTimeout(() => { n.hidden = true; }, action ? 8000 : 5000);
};
// Irreversible row actions ask in place: the first click turns the button into the warning, a second click within 3.5 s runs it.
const armed = { key: '', timer: 0, rerender: null };
function disarm() {
  clearTimeout(armed.timer);
  const rerender = armed.rerender;
  armed.key = ''; armed.rerender = null;
  rerender?.();
}
function armOrRun(key, rerender, run) {
  if (armed.key === key) {
    clearTimeout(armed.timer);
    armed.key = ''; armed.rerender = null;
    run();
    return;
  }
  disarm();
  armed.key = key; armed.rerender = rerender;
  rerender();
  armed.timer = setTimeout(disarm, 3500);
}
const isArmed = key => armed.key === key;
// Keep measured popover geometry off the DOM's style attribute under strict CSP.
const adminGeometry = new WeakMap();
function positionAdminElement(el, geometry) {
  const effect = adminGeometry.get(el);
  if (effect) effect.setKeyframes([geometry, geometry]);
  else adminGeometry.set(el, el.animate([geometry, geometry], { duration: 0, fill: 'both' }).effect);
}
// One popup is open at a time: the list of a select, or the 更多 menu of a machine. owner is what counts as inside it besides the popup.
let popup = null;
function closePopup(restoreFocus = false) {
  if (!popup) return;
  const { button, owner, el } = popup, hadFocus = restoreFocus || el.contains(document.activeElement);
  popup = null;
  owner.classList.remove('is-open');
  button.setAttribute('aria-expanded', 'false');
  el.remove();
  if (hadFocus && !button.disabled) button.focus();
}
function openPopup(button, el, { owner = button, alignRight = false, closeOnScroll = false } = {}) {
  closePopup();
  popup = { button, owner, el, alignRight, closeOnScroll };
  (button.closest('dialog[open]') || document.body).append(el);
  owner.classList.add('is-open');
  button.setAttribute('aria-expanded', 'true');
  placePopup();
}
function placePopup() {
  const { button, el, alignRight } = popup, at = button.getBoundingClientRect();
  if (!at.width) return closePopup();
  const size = alignRight ? {} : { minWidth: Math.max(Math.round(at.width), 132) + 'px', maxWidth: Math.min(440, Math.max(180, innerWidth - 16)) + 'px' };
  positionAdminElement(el, size);
  el.classList.remove('is-up');
  const { width, height } = el.getBoundingClientRect(), below = innerHeight - at.bottom - 10, above = at.top - 10;
  const up = below < height && above > below, clamp = (value, room) => Math.max(8, Math.min(room - 8, value));
  const [left, other] = alignRight ? [at.right - width, at.left] : [at.left, at.right - width];
  const fits = left >= 8 && left + width <= innerWidth - 8;
  el.classList.toggle('is-up', up);
  positionAdminElement(el, {
    ...size, left: Math.round(fits ? left : clamp(other, innerWidth - width)) + 'px',
    top: Math.round(up ? Math.max(8, at.top - height - 6) : clamp(at.bottom + 6, innerHeight - height)) + 'px',
  });
}
document.addEventListener('pointerdown', e => {
  if (popup && !popup.owner.contains(e.target) && !popup.el.contains(e.target)) closePopup();
});
window.addEventListener('keydown', e => {
  if (popup && e.key === 'Escape') {
    e.preventDefault();
    e.stopImmediatePropagation();
    closePopup(true);
  } else if (e.key === 'Tab') closePopup();
}, true);
window.addEventListener('resize', () => { if (popup) placePopup(); });
window.addEventListener('scroll', e => {
  if (!popup || popup.el.contains(e.target)) return;
  if (popup.closeOnScroll) closePopup();
  else placePopup();
}, true);
document.addEventListener('close', e => { if (popup && e.target.contains(popup.owner)) closePopup(); }, true);

const nodeById = id => ui.nodes.find(n => n.id === id);
const groups = () => [...new Set(ui.nodes.map(n => text(n.group_name)).filter(Boolean))].sort((a, b) => a.localeCompare(b, 'zh-CN'));
const time = value => {
  if (value === null || value === undefined || value === '') return '—';
  const t = typeof value === 'number' ? new Date(value < 1e12 ? value * 1000 : value) : new Date(value);
  return Number.isFinite(t.getTime()) ? t.toLocaleString('zh-CN', {hour12: false}) : '—';
};
const localDate = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
const duration = v => {
  if (!Number.isFinite(v) || v < 0) return '—';
  const s = Math.floor(v);
  return [[Math.floor(s/86400),' 天'],[Math.floor(s%86400/3600),' 小时'],[Math.floor(s%3600/60),' 分'],[s%60,' 秒']].filter(pair => pair[0]).map(pair => pair.join('')).join(' ') || '0 秒';
};
const ipv6 = v => v === true ? '已配置' : v === false ? '未检测到配置' : '未采集';
// Splits a byte count, or a rate, into a number below 1024 and its unit.
const scaled = (value, units) => {
  let step = 0;
  while (value >= 1024 && step < units.length - 1) { value /= 1024; step++; }
  return [value, units[step]];
};
const byteUnits = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
function fmtBytes(bytes) {
  if (!(bytes > 0)) return '0 B';
  const [n, unit] = scaled(bytes, byteUnits);
  return `${n.toFixed(n >= 100 ? 0 : n >= 10 ? 1 : 2)} ${unit}`;
}
function fmtQuotaBytes(bytes) {
  if (!(bytes > 0)) return '0 B';
  const [n, unit] = scaled(bytes, byteUnits);
  return `${unit === 'B' ? Math.round(n) : Number(n.toFixed(2))} ${unit}`;
}
function fmtFileSize(bytes) {
  const [n, unit] = scaled(bytes, byteUnits.slice(0, 4));
  return `${unit === 'B' ? n : n.toFixed(unit === 'KB' ? 1 : 2)} ${unit}`;
}
const fmtSpeed = (rate, units) => {
  if (!(rate > 0)) return '0 B/s';
  const [n, unit] = scaled(rate, units);
  return n.toFixed(n >= 100 ? 0 : 1) + unit;
};
const fmtRate = rate => fmtSpeed(rate, [' B/s', ' KB/s', ' MB/s', ' GB/s']);
const fmtShortRate = rate => fmtSpeed(rate, ['B/s', 'K/s', 'M/s', 'G/s']);
const quote = s => "'" + s.replaceAll("'", "'\"'\"'") + "'";
const gibText = (bytes, unit) => {
  if (!Number.isSafeInteger(bytes) || bytes < 0) return '';
  const n = bytes / 1024**3;
  return (n && n < .1 ? '<0.1' : Number(n.toFixed(1))) + unit;
};
function autoSpecs(hardware) {
  if (!hardware || typeof hardware !== 'object') return '';
  const memory = gibText(hardware.memory_bytes, ' GiB'), disk = gibText(hardware.root_disk_bytes, ' GiB');
  return [text(hardware.cpu_model), integer(hardware.vcpu) ? `${hardware.vcpu} vCPU` : '', memory ? `内存 ${memory}` : '', disk ? `根盘 ${disk}` : '', text(hardware.arch)].filter(Boolean).join(' · ');
}
function compactHardware(hardware) {
  if (!hardware || typeof hardware !== 'object') return '';
  const parts = [integer(hardware.vcpu) ? `${hardware.vcpu}C` : '', gibText(hardware.memory_bytes, 'G'), gibText(hardware.root_disk_bytes, 'G')].filter(Boolean);
  return parts.join(' / ');
}
const osNames = [
  [/alpine[\s/]*([\d.]+)?/i, 'Alpine '], [/ubuntu[\s/]*([\d.]+)?/i, 'Ubuntu '], [/debian[\s/]*(\d+)?/i, 'Debian '],
  [/\+deb(\d+)/i, 'Debian '], [/\.el(\d+)/i, 'EL'], [/^Linux\s+(\d+\.\d+)/i, 'Linux '],
];
function compactOs(osStr) {
  const raw = text(osStr);
  for (const [pattern, name] of osNames) {
    const found = raw.match(pattern);
    if (found) return (name + (found[1] || '')).trim();
  }
  return raw.length > 22 ? raw.slice(0, 21) + '…' : raw;
}
