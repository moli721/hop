'use strict';

// ── 外观主题（右上角一个按钮切换浅色 / 深色；切到与系统一致时记为跟随系统；与前台共用 pulse.theme 键） ─────────
const PulseTheme = (() => {
  const KEY = 'pulse.theme';
  const mq = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
  const read = () => { try { const v = localStorage.getItem(KEY); return v === 'light' || v === 'dark' || v === 'auto' ? v : 'auto'; } catch { return 'auto'; } };
  const resolve = pref => pref === 'auto' ? (mq && mq.matches ? 'dark' : 'light') : pref;
  let pref = read();
  function syncButtons() {
    const dark = resolve(pref) === 'dark';
    for (const btn of document.querySelectorAll('[data-theme-toggle]')) btn.setAttribute('aria-pressed', String(dark));
  }
  function apply(nextPref, persist = false) {
    pref = nextPref === 'light' || nextPref === 'dark' || nextPref === 'auto' ? nextPref : 'auto';
    if (persist) { try { localStorage.setItem(KEY, pref); } catch {} }
    document.documentElement.dataset.themePref = pref;
    document.documentElement.dataset.theme = resolve(pref);
    syncButtons();
    const frame = document.getElementById('flux-frame');
    if (frame?.hasAttribute('src')) frame.contentWindow.postMessage({ type: 'pulse:theme', theme: document.documentElement.dataset.theme }, window.location.origin);
  }
  apply(pref, false);
  if (mq) {
    const onChange = () => { if (pref === 'auto') apply('auto', false); };
    if (mq.addEventListener) mq.addEventListener('change', onChange);
    else if (mq.addListener) mq.addListener(onChange);
  }
  document.addEventListener('click', e => {
    if (!e.target.closest('[data-theme-toggle]')) return;
    const next = resolve(pref) === 'dark' ? 'light' : 'dark';
    apply(next === resolve('auto') ? 'auto' : next, true);
  });
  window.addEventListener('storage', e => { if (e.key === KEY) apply(read(), false); });
  return { apply, getPref: () => pref, getTheme: () => document.documentElement.dataset.theme || 'light', syncButtons };
})();

const $ = id => document.getElementById(id);
const ui = {
  fluxEnabled: false, fluxOnline: null, fluxNodes: [],
  fluxAlertRun: 0, fluxAlertSettings: null, fluxTelegramBound: false, fluxAuditRun: 0, fluxAuditEntries: [],
  authenticated: false, sseConnected: false, revision: 0, view: 'overview', nodes: [], targets: [], nodeEndpoints: [],
  scheduledTasks: [], pendingCounts: { ipquality: 0, speedtest: 0, route: 0, block: 0 },
  editingTarget: null, editingCustomTask: null, customTaskView: 'by-task', customTaskSelectedNodes: new Set(), ctNodesTouched: false, ctNodeQuery: '', ctNodeFilter: 'all', ctNodeExpanded: null,
  ctSorting: false,
  ctOverviewInitial: 'none', ctOverviewTouched: false,
  origin: '', loaded: false, editing: null, revoke: null,
  historyRun: 0, noticeTimer: 0, listRun: 0, auditRun: 0, auditEvents: [], auditQuery: '', auditCategory: 'all', targetRun: 0, targetsLoaded: false,
  cnDisplayProvinces: [], cnDisplayCarriers: ['电信', '联通', '移动'], cnDisplaySelected: new Set(), cnDisplayNodes: new Set(), cnDisplayInterval: 60, cnDisplayMaxFastProvs: 8, cnDisplayLoaded: false, cnDisplaySaveTimer: 0, cnDisplayPrev: null,
  intlNodes: new Set(), intlNodesSaved: new Set(),
  blockOverview: null, blockRun: 0, blockFilter: 'all', blockDraftTargets: [], blockDetailNodeId: null, blockPollTimers: [],
  overviewData: null, overviewRun: 0, ovGroup: 'all', ovLoadMode: 'combined',
  ovTrafficWin: 'today', ovTrafficManual: false, ovRegionMore: false, ovTimer: 0, ovBwModel: null, ovHovering: false,
  ledgerData: null, ledgerRun: 0, ledgerDays: 90, ledgerSelected: 'all', ledgerSort: 'today', ledgerQuery: '',
  nodeSort: { mode: 'auto', by: 'group_region', dir: 'asc' }, nodeSortRun: 0, nodeDragId: null,
  latestAgentVersion: '', selectedNodes: new Set(), onlyOutdatedFilter: false, upgradeNodeIds: [], upgradeTab: 'system',
  alertData: null, alertClearTgToken: false, alertClearWhSecret: false, backupData: null, systemRun: 0,
  account: null, accountSessions: [], nodeStatus: 'all', ipqClearKeys: new Set(),
  mcpData: null, mcpNewScope: 'read', mcpTransport: 'http', mcpClient: 'antigravity',
  mcpCreatedPlainToken: '', mcpCreatedTokenId: null
};
const statusNames = new Map([['pending', '等待心跳'], ['online', '在线'], ['offline', '离线']]);
const pageText = {
  overview: '概览', nodes: '机器', latency: '延迟任务', targets: '质量检测', block: 'IP 封锁',
  'fl-routes': '转发链路', 'fl-singbox': '代理节点', 'fl-subscriptions': '客户端订阅', 'fl-traffic-audit': '流量审计', 'fl-console': 'SSH 终端',
  audit: '操作日志', system: '系统设置', account: '个人中心'
};
const actionNames = new Map([
  ['target_reorder','调整延迟任务排序'],
  ['login','登录'], ['login_failed','登录失败'], ['logout','退出登录'], ['admin_init','初始化管理员账号'], ['admin_profile_update','修改账号资料'], ['admin_password_change','修改登录密码'], ['admin_password_reset','重置随机密码'], ['admin_password_reset_cli','命令行重置密码'], ['admin_sessions_revoke','注销其他设备会话'], ['create','新增机器'], ['node.create','新增机器'], ['node_create','新增机器'],
  ['edit','编辑机器'], ['node.edit','编辑机器'], ['node_edit','编辑机器'], ['node_sort','调整机器排序'], ['batch_publish','批量发布机器'], ['batch_unpublish','批量下架机器'], ['batch_group','批量修改分组'], ['publish','发布机器'], ['node.publish','发布机器'], ['node_publish','发布机器'],
  ['unpublish','下架机器'], ['node.unpublish','下架机器'], ['node_unpublish','下架机器'], ['revoke','撤销凭据'], ['node.revoke','撤销凭据'], ['node_revoke','撤销凭据'],
  ['enrollment','生成注册令牌'], ['node.enrollment','生成注册令牌'], ['node_enrollment','生成注册令牌'], ['enroll','Agent 注册'], ['agent_enrolled','Agent 已注册'], ['auto_renew','自动续费顺延'], ['delete','删除机器'], ['bgp_trigger','触发 BGP 刷新'], ['report_bgp','查询 BGP 快照'], ['report_ipquality','更新 IP 质量报告'], ['report_trace','导入回程路由'], ['target_create','新增测速点'], ['target_edit','编辑测速点'], ['target_delete','删除测速点'], ['node_custom_targets','调整机器自定义延迟任务'], ['node_overview_latency','设置概览延迟展示'], ['cn_latency_display_save','更新全国三网延迟'], ['intl_latency_config_save','切换国际节点延迟'], ['target_sync_zstatic','同步 Zstatic 全国三网'], ['target_sync_intl','同步国际端点'], ['speedtest_trigger','触发单线程测速'], ['speed_config_save','保存测速配置'], ['ipquality_trigger','触发 IP 质量检测'], ['ipquality_config_save','保存 IP 质量配置'], ['benchmark_trigger','触发硬件基准跑分'], ['route_trigger','触发路由追踪'], ['route_config_save','保存路由配置'], ['block_trigger','触发 IP 封锁检测'], ['block_config_save','保存封锁检测配置'], ['task_schedule','创建定时预约任务'], ['task_cancel','取消定时预约任务'], ['scheduled_ipquality_dispatch','定时下发 IP 质量检测'], ['scheduled_speedtest_dispatch','定时下发单线程测速'], ['scheduled_route_dispatch','定时下发路由追踪'], ['scheduled_block_dispatch','定时下发 IP 封锁检测'],
  ['alert_config_save','保存告警配置'], ['backup_config_save','保存备份策略'], ['report_interval_save','修改上报间隔'], ['backup_create','创建本地快照'], ['backup_delete','删除本地快照'], ['backup_export_db','导出数据库热备'], ['backup_export_config','导出 JSON 配置包'],
  ['mcp_token_create','创建 MCP 密钥'], ['mcp_token_update','更新 MCP 密钥'], ['mcp_token_revoke','吊销 MCP 密钥'], ['mcp_auth_failed','MCP 鉴权失败'], ['mcp_tool_write','MCP 运维编排'], ['mcp_ssh_exec','MCP 节点 SSH'], ['mcp_ssh_blocked','拦截高危 SSH']
]);
const fields = ['name', 'location', 'provider', 'group_name', 'specs', 'price'];
const text = value => typeof value === 'string' ? value.trim() : '';
const integer = value => Number.isSafeInteger(value) && value > 0;
const make = (tag, value, className = '') => {
  const e = document.createElement(tag);
  if (value !== undefined && value !== null) e.textContent = String(value);
  if (className) e.className = className;
  return e;
};
// A notice may carry one action, e.g. tell('已下架 1 台', false, {label: '撤销', onClick}); it then stays up for 8 seconds.
const tell = (message, error = false, action = null) => {
  clearTimeout(ui.noticeTimer);
  const n = $('notice');
  n.replaceChildren();
  if (message) n.append(make('span', message));
  if (message && action?.label && typeof action.onClick === 'function') {
    const b = make('button', action.label, 'notice-act');
    b.type = 'button';
    b.addEventListener('click', () => { clearTimeout(ui.noticeTimer); n.hidden = true; action.onClick(); });
    n.append(b);
  }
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
const control = (label, className, action, id) => {
  const b = make('button', label, className); b.type = 'button'; b.dataset.nodeAction = action; b.dataset.nodeId = String(id); return b;
};
const nodeById = id => ui.nodes.find(n => n.id === id);
const groups = () => [...new Set(ui.nodes.map(n => text(n.group_name)).filter(Boolean))].sort((a, b) => a.localeCompare(b, 'zh-CN'));
const time = value => {
  if (value === null || value === undefined || value === '') return '—';
  const t = typeof value === 'number' ? new Date(value < 1e12 ? value * 1000 : value) : new Date(value);
  return Number.isFinite(t.getTime()) ? t.toLocaleString('zh-CN', {hour12: false}) : '—';
};
const duration = v => {
  if (!Number.isFinite(v) || v < 0) return '—';
  const s = Math.floor(v);
  return [[Math.floor(s/86400),' 天'],[Math.floor(s%86400/3600),' 小时'],[Math.floor(s%3600/60),' 分'],[s%60,' 秒']].filter(pair => pair[0]).map(pair => pair.join('')).join(' ') || '0 秒';
};
const ipv6 = v => v === true ? '已配置' : v === false ? '未检测到配置' : '未采集';
const quote = s => "'" + s.replaceAll("'", "'\"'\"'") + "'";
function gib(bytes) {
  if (!Number.isSafeInteger(bytes) || bytes < 0) return '';
  const n = bytes / 1024**3;
  return n === 0 ? '0 GiB' : n < .1 ? '<0.1 GiB' : `${Number(n.toFixed(1))} GiB`;
}
function compactGib(bytes) {
  if (!Number.isSafeInteger(bytes) || bytes < 0) return '';
  const n = bytes / 1024**3;
  return n === 0 ? '0G' : n < .1 ? '<0.1G' : `${Number(n.toFixed(1))}G`;
}
function autoSpecs(hardware) {
  if (!hardware || typeof hardware !== 'object') return '';
  const memory = gib(hardware.memory_bytes), disk = gib(hardware.root_disk_bytes);
  return [text(hardware.cpu_model), integer(hardware.vcpu) ? `${hardware.vcpu} vCPU` : '', memory ? `内存 ${memory}` : '', disk ? `根盘 ${disk}` : '', text(hardware.arch)].filter(Boolean).join(' · ');
}
function compactHardware(hardware) {
  if (!hardware || typeof hardware !== 'object') return '';
  const parts = [integer(hardware.vcpu) ? `${hardware.vcpu}C` : '', compactGib(hardware.memory_bytes), compactGib(hardware.root_disk_bytes)].filter(Boolean);
  return parts.join(' / ');
}
function compactOs(osStr) {
  const raw = text(osStr);
  if (!raw) return '';
  const alp = raw.match(/alpine[\s/]*([\d.]+)?/i);
  if (alp) return alp[1] ? `Alpine ${alp[1]}` : 'Alpine';
  const ubu = raw.match(/ubuntu[\s/]*([\d.]+)?/i);
  if (ubu) return ubu[1] ? `Ubuntu ${ubu[1]}` : 'Ubuntu';
  const debName = raw.match(/debian[\s/]*(\d+)?/i);
  if (debName) return debName[1] ? `Debian ${debName[1]}` : 'Debian';
  const debKernel = raw.match(/\+deb(\d+)/i);
  if (debKernel) return `Debian ${debKernel[1]}`;
  const el = raw.match(/\.el(\d+)/i);
  if (el) return `EL${el[1]}`;
  const lin = raw.match(/^Linux\s+(\d+\.\d+)/i);
  if (lin) return `Linux ${lin[1]}`;
  return raw.length > 22 ? raw.slice(0, 21) + '…' : raw;
}
const SVG_NS = 'http://www.w3.org/2000/svg';
const COUNTRY_LABELS = {
  US: '美国', JP: '日本', HK: '香港', TW: '台湾', SG: '新加坡', KR: '韩国',
  GB: '英国', DE: '德国', FR: '法国', NL: '荷兰', CA: '加拿大', AU: '澳大利亚',
  CN: '中国大陆', MO: '澳门', MY: '马来西亚', TH: '泰国', VN: '越南', ID: '印度尼西亚',
  PH: '菲律宾', IN: '印度', RU: '俄罗斯', CH: '瑞士', IT: '意大利', ES: '西班牙',
  SE: '瑞典', FI: '芬兰', NO: '挪威', DK: '丹麦', PL: '波兰', AT: '奥地利',
  IE: '爱尔兰', LU: '卢森堡', BE: '比利时', CZ: '捷克', RO: '罗马尼亚', BG: '保加利亚',
  TR: '土耳其', AE: '阿联酋', IL: '以色列', ZA: '南非', BR: '巴西', MX: '墨西哥',
  AR: '阿根廷', CL: '智利', NZ: '新西兰', UA: '乌克兰', KZ: '哈萨克斯坦', PT: '葡萄牙',
  GR: '希腊', HU: '匈牙利', SK: '斯洛伐克', LV: '拉脱维亚', LT: '立陶宛', EE: '爱沙尼亚',
  IS: '冰岛', KH: '柬埔寨', PK: '巴基斯坦', BD: '孟加拉国', SA: '沙特阿拉伯', EG: '埃及'
};
const COUNTRY_NAME_MAP = Object.fromEntries(Object.entries(COUNTRY_LABELS).map(([k, v]) => [v, k]));
const COUNTRY_KEYWORDS = [
  ['US', /美国|洛杉矶|圣何塞|西雅图|纽约|达拉斯|芝加哥|硅谷|迈阿密|美西|美东|los angeles|san jose|seattle|new york|dallas|silicon|united states|usa/i],
  ['DE', /德国|法兰克福|柏林|慕尼黑|纽伦堡|frankfurt|berlin|munich|germany/i],
  ['HK', /香港|hong\s*kong/i],
  ['JP', /日本|东京|大阪|tokyo|osaka|japan/i],
  ['SG', /新加坡|singapore/i],
  ['TW', /台湾|台北|高雄|taiwan|taipei/i],
  ['KR', /韩国|首尔|釜山|korea|seoul/i],
  ['GB', /英国|伦敦|曼彻斯特|london|uk\b|united kingdom|britain/i],
  ['NL', /荷兰|阿姆斯特丹|amsterdam|netherlands/i],
  ['FR', /法国|巴黎|马赛|paris|france/i],
  ['CA', /加拿大|多伦多|温哥华|蒙特利尔|toronto|vancouver|canada/i],
  ['AU', /澳大利亚|澳洲|悉尼|墨尔本|sydney|melbourne|australia/i],
  ['CN', /中国|北京|上海|广州|深圳|成都|杭州|南京|武汉|china/i],
  ['RU', /俄罗斯|莫斯科|圣彼得堡|伯力|moscow|russia/i],
  ['CH', /瑞士|苏黎世|日内瓦|zurich|switzerland/i],
  ['IT', /意大利|米兰|罗马|milan|italy/i],
  ['ES', /西班牙|马德里|巴塞罗那|madrid|spain/i],
  ['SE', /瑞典|斯德哥尔摩|stockholm|sweden/i],
  ['FI', /芬兰|赫尔辛基|helsinki|finland/i],
  ['NO', /挪威|奥斯陆|oslo|norway/i],
  ['PL', /波兰|华沙|warsaw|poland/i],
  ['AT', /奥地利|维也纳|vienna|austria/i],
  ['IE', /爱尔兰|都柏林|dublin|ireland/i],
  ['LU', /卢森堡|luxembourg/i],
  ['BE', /比利时|布鲁塞尔|belgium/i],
  ['TR', /土耳其|伊斯坦布尔|istanbul|turkey|türkiye/i],
  ['BR', /巴西|圣保罗|brazil|sao paulo/i],
  ['IN', /印度|孟买|班加罗尔|mumbai|india/i],
  ['VN', /越南|河内|胡志明|vietnam/i],
  ['MY', /马来西亚|吉隆坡|malaysia/i],
  ['TH', /泰国|曼谷|thailand/i],
  ['ID', /印尼|印度尼西亚|雅加达|indonesia/i],
  ['PH', /菲律宾|马尼拉|philippines/i],
  ['AE', /阿联酋|迪拜|dubai|uae/i],
  ['NZ', /新西兰|奥克兰|new zealand/i],
  ['UA', /乌克兰|基辅|ukraine/i],
  ['MO', /澳门|macau|macao/i]
];
function resolveCountryCode(n) {
  const geoCode = text(n?.geo?.country_code).toUpperCase();
  if (/^[A-Z]{2}$/.test(geoCode)) return geoCode;
  const grp = text(n?.group_name);
  if (COUNTRY_NAME_MAP[grp]) return COUNTRY_NAME_MAP[grp];
  const loc = text(n?.location);
  const head = loc.match(/^([A-Za-z]{2})(?:\b|[\s·/_-])/);
  if (head) {
    const code = head[1].toUpperCase();
    if (COUNTRY_LABELS[code]) return code;
  }
  const combined = `${loc} ${grp} ${text(n?.geo?.country)}`;
  for (const [code, re] of COUNTRY_KEYWORDS) {
    if (re.test(combined)) return code;
  }
  if (/^[A-Za-z]{2}$/.test(grp)) return grp.toUpperCase();
  return '';
}
function svgEl(tag, attrs = {}) {
  const e = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, String(v));
  return e;
}
function hStripes(svg, colors) {
  const h = 20 / colors.length;
  colors.forEach((c, i) => svg.append(svgEl('rect', { x: 0, y: (i * h).toFixed(2), width: 28, height: (h + 0.2).toFixed(2), fill: c })));
}
function vStripes(svg, colors) {
  const w = 28 / colors.length;
  colors.forEach((c, i) => svg.append(svgEl('rect', { x: (i * w).toFixed(2), y: 0, width: (w + 0.2).toFixed(2), height: 20, fill: c })));
}
function nordicCross(svg, bg, outer, inner) {
  svg.append(svgEl('rect', { width: 28, height: 20, fill: bg }));
  if (outer) {
    svg.append(svgEl('rect', { x: 7.5, y: 0, width: 5, height: 20, fill: outer }));
    svg.append(svgEl('rect', { x: 0, y: 7.5, width: 28, height: 5, fill: outer }));
  }
  svg.append(svgEl('rect', { x: 8.5, y: 0, width: 3, height: 20, fill: inner }));
  svg.append(svgEl('rect', { x: 0, y: 8.5, width: 28, height: 3, fill: inner }));
}
function miniUnionJack(svg, w = 14, h = 10) {
  svg.append(svgEl('rect', { width: w, height: h, fill: '#0b2c7a' }));
  svg.append(svgEl('path', { d: `M0 0L${w} ${h}M${w} 0L0 ${h}`, stroke: '#fff', 'stroke-width': 2.2 }));
  svg.append(svgEl('path', { d: `M0 0L${w} ${h}M${w} 0L0 ${h}`, stroke: '#cf142b', 'stroke-width': 1 }));
  svg.append(svgEl('rect', { x: (w / 2 - 1.6).toFixed(1), y: 0, width: 3.2, height: h, fill: '#fff' }));
  svg.append(svgEl('rect', { x: 0, y: (h / 2 - 1.6).toFixed(1), width: w, height: 3.2, fill: '#fff' }));
  svg.append(svgEl('rect', { x: (w / 2 - 0.9).toFixed(1), y: 0, width: 1.8, height: h, fill: '#cf142b' }));
  svg.append(svgEl('rect', { x: 0, y: (h / 2 - 0.9).toFixed(1), width: w, height: 1.8, fill: '#cf142b' }));
}
const FLAG_DRAWERS = {
  DE: s => hStripes(s, ['#1b1e23', '#dd1d24', '#f8c313']),
  NL: s => hStripes(s, ['#ae1c28', '#ffffff', '#21468b']),
  LU: s => hStripes(s, ['#ed2939', '#ffffff', '#00a1de']),
  RU: s => hStripes(s, ['#ffffff', '#0039a6', '#d52b1e']),
  AT: s => hStripes(s, ['#ed2939', '#ffffff', '#ed2939']),
  HU: s => hStripes(s, ['#cd2a3e', '#ffffff', '#436f4d']),
  BG: s => hStripes(s, ['#ffffff', '#00966e', '#d62612']),
  EE: s => hStripes(s, ['#0072ce', '#1b1e23', '#ffffff']),
  LT: s => hStripes(s, ['#fdb913', '#006a44', '#c1272d']),
  PL: s => hStripes(s, ['#ffffff', '#dc143c']),
  ID: s => hStripes(s, ['#ce1126', '#ffffff']),
  UA: s => hStripes(s, ['#0057b7', '#ffd700']),
  FR: s => vStripes(s, ['#0055a4', '#ffffff', '#ef4135']),
  IT: s => vStripes(s, ['#009246', '#ffffff', '#ce2b37']),
  IE: s => vStripes(s, ['#169b62', '#ffffff', '#ff883e']),
  BE: s => vStripes(s, ['#1b1e23', '#fae042', '#ed2939']),
  RO: s => vStripes(s, ['#002b7f', '#fcd116', '#ce1126']),
  SE: s => nordicCross(s, '#006aa7', null, '#fecc00'),
  FI: s => nordicCross(s, '#ffffff', null, '#003580'),
  DK: s => nordicCross(s, '#c60c30', null, '#ffffff'),
  NO: s => nordicCross(s, '#ba0c2f', '#ffffff', '#00205b'),
  IS: s => nordicCross(s, '#02529c', '#ffffff', '#dc1e35'),
  US: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#ffffff' }));
    for (let i = 0; i < 7; i++) s.append(svgEl('rect', { x: 0, y: (i * 20 / 13 * 2).toFixed(2), width: 28, height: (20 / 13).toFixed(2), fill: '#c62839' }));
    s.append(svgEl('rect', { width: 12.6, height: 10.8, fill: '#1d3c78' }));
    for (let r = 0; r < 4; r++) for (let c = 0; c < 5; c++) s.append(svgEl('circle', { cx: (1.5 + c * 2.4).toFixed(1), cy: (1.6 + r * 2.5).toFixed(1), r: 0.55, fill: '#ffffff' }));
  },
  GB: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#0b2c7a' }));
    s.append(svgEl('path', { d: 'M0 0L28 20M28 0L0 20', stroke: '#fff', 'stroke-width': 4 }));
    s.append(svgEl('path', { d: 'M0 0L28 20M28 0L0 20', stroke: '#cf142b', 'stroke-width': 1.8 }));
    s.append(svgEl('rect', { x: 11.2, y: 0, width: 5.6, height: 20, fill: '#fff' }));
    s.append(svgEl('rect', { x: 0, y: 7.2, width: 28, height: 5.6, fill: '#fff' }));
    s.append(svgEl('rect', { x: 12.3, y: 0, width: 3.4, height: 20, fill: '#cf142b' }));
    s.append(svgEl('rect', { x: 0, y: 8.3, width: 28, height: 3.4, fill: '#cf142b' }));
  },
  JP: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#ffffff' }));
    s.append(svgEl('circle', { cx: 14, cy: 10, r: 5.4, fill: '#d61f38' }));
  },
  CN: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#de2910' }));
    s.append(svgEl('polygon', { points: '5.2,2.6 6,5 8.5,5 6.5,6.4 7.2,8.8 5.2,7.3 3.2,8.8 3.9,6.4 1.9,5 4.4,5', fill: '#ffde00' }));
    for (const [cx, cy] of [[10.2, 2.7], [11.6, 4.7], [11.5, 7.2], [10.1, 9.2]]) s.append(svgEl('circle', { cx, cy, r: 0.85, fill: '#ffde00' }));
  },
  HK: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#d71a2b' }));
    for (let i = 0; i < 5; i++) {
      const a = (i * 72 - 90) * Math.PI / 180;
      const cx = (14 + Math.cos(a) * 3.1).toFixed(2), cy = (10 + Math.sin(a) * 3.1).toFixed(2);
      s.append(svgEl('ellipse', { cx, cy, rx: 1.5, ry: 2.5, fill: '#ffffff', transform: `rotate(${i * 72 + 18} ${cx} ${cy})` }));
    }
    s.append(svgEl('circle', { cx: 14, cy: 10, r: 1.1, fill: '#d71a2b' }));
  },
  TW: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#de212a' }));
    s.append(svgEl('rect', { width: 14, height: 10, fill: '#00287a' }));
    s.append(svgEl('circle', { cx: 7, cy: 5, r: 2.8, fill: '#ffffff' }));
    s.append(svgEl('circle', { cx: 7, cy: 5, r: 2.1, fill: '#00287a' }));
    s.append(svgEl('circle', { cx: 7, cy: 5, r: 1.7, fill: '#ffffff' }));
  },
  MO: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#00785e' }));
    s.append(svgEl('ellipse', { cx: 14, cy: 11.4, rx: 4.2, ry: 2.4, fill: '#ffffff' }));
    s.append(svgEl('ellipse', { cx: 14, cy: 10, rx: 1.8, ry: 3.1, fill: '#ffffff' }));
    for (const [cx, cy] of [[10.5, 5.8], [12.2, 4.6], [14, 4.2], [15.8, 4.6], [17.5, 5.8]]) s.append(svgEl('circle', { cx, cy, r: 0.7, fill: '#ffde00' }));
  },
  SG: s => {
    hStripes(s, ['#ef3340', '#ffffff']);
    s.append(svgEl('circle', { cx: 6.2, cy: 5, r: 3.1, fill: '#ffffff' }));
    s.append(svgEl('circle', { cx: 7.4, cy: 5, r: 2.6, fill: '#ef3340' }));
    for (const [cx, cy] of [[9.8, 3.2], [11.4, 4.4], [10.8, 6.3], [8.8, 6.3], [8.2, 4.4]]) s.append(svgEl('circle', { cx, cy, r: 0.65, fill: '#ffffff' }));
  },
  KR: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#ffffff' }));
    s.append(svgEl('path', { d: 'M14 5.4A4.6 4.6 0 0 1 18.6 10A2.3 2.3 0 0 1 14 10A2.3 2.3 0 0 0 9.4 10A4.6 4.6 0 0 1 14 5.4Z', fill: '#cd2e3a' }));
    s.append(svgEl('path', { d: 'M14 14.6A4.6 4.6 0 0 1 9.4 10A2.3 2.3 0 0 1 14 10A2.3 2.3 0 0 0 18.6 10A4.6 4.6 0 0 1 14 14.6Z', fill: '#0047a0' }));
    for (const d of ['M4.8 4.4L7.8 2.4M5.6 5.5L8.6 3.5', 'M20.2 2.4L23.2 4.4M19.4 3.5L22.4 5.5', 'M4.8 15.6L7.8 17.6M5.6 14.5L8.6 16.5', 'M20.2 17.6L23.2 15.6M19.4 16.5L22.4 14.5']) {
      s.append(svgEl('path', { d, stroke: '#1b1e23', 'stroke-width': 1 }));
    }
  },
  CA: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#ffffff' }));
    s.append(svgEl('rect', { x: 0, y: 0, width: 7, height: 20, fill: '#d80621' }));
    s.append(svgEl('rect', { x: 21, y: 0, width: 7, height: 20, fill: '#d80621' }));
    s.append(svgEl('polygon', { points: '14,4.2 15.2,7.5 17.6,6.8 16.4,9.8 18.6,10.8 15.5,12.2 15.8,14 14.4,13.6 14.4,16.2 13.6,16.2 13.6,13.6 12.2,14 12.5,12.2 9.4,10.8 11.6,9.8 10.4,6.8 12.8,7.5', fill: '#d80621' }));
  },
  AU: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#00247d' }));
    miniUnionJack(s, 13.5, 9.6);
    for (const [cx, cy, r] of [[7, 14.8, 1.5], [21.5, 4.5, 0.9], [24.2, 8.8, 0.9], [21.5, 15.2, 1.1], [18.8, 9.6, 0.9], [23.2, 11.8, 0.65]]) s.append(svgEl('circle', { cx, cy, r, fill: '#ffffff' }));
  },
  NZ: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#00247d' }));
    miniUnionJack(s, 13.5, 9.6);
    for (const [cx, cy] of [[21.2, 4.5], [24.2, 8.8], [21.2, 15.2], [18.4, 9.5]]) {
      s.append(svgEl('circle', { cx, cy, r: 1.35, fill: '#ffffff' }));
      s.append(svgEl('circle', { cx, cy, r: 0.9, fill: '#cc142b' }));
    }
  },
  CH: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#d52b1e' }));
    s.append(svgEl('rect', { x: 12, y: 4.5, width: 4, height: 11, fill: '#ffffff' }));
    s.append(svgEl('rect', { x: 8.5, y: 8, width: 11, height: 4, fill: '#ffffff' }));
  },
  ES: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#aa151b' }));
    s.append(svgEl('rect', { x: 0, y: 5, width: 28, height: 10, fill: '#f1bf00' }));
    s.append(svgEl('rect', { x: 6.2, y: 7.4, width: 3.4, height: 5.2, rx: 1, fill: '#aa151b' }));
  },
  PT: s => {
    s.append(svgEl('rect', { width: 11, height: 20, fill: '#006600' }));
    s.append(svgEl('rect', { x: 11, y: 0, width: 17, height: 20, fill: '#ff0000' }));
    s.append(svgEl('circle', { cx: 11, cy: 10, r: 3.2, fill: '#ffcc00' }));
    s.append(svgEl('rect', { x: 9.7, y: 8.4, width: 2.6, height: 3.2, rx: 0.8, fill: '#ff0000' }));
  },
  CZ: s => {
    hStripes(s, ['#ffffff', '#d7141a']);
    s.append(svgEl('polygon', { points: '0,0 13.5,10 0,20', fill: '#11457e' }));
  },
  TR: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#e30a17' }));
    s.append(svgEl('circle', { cx: 11.2, cy: 10, r: 4.6, fill: '#ffffff' }));
    s.append(svgEl('circle', { cx: 12.6, cy: 10, r: 3.7, fill: '#e30a17' }));
    s.append(svgEl('polygon', { points: '17.6,7.6 18.2,9.3 20,9.3 18.6,10.3 19.1,12 17.6,11 16.1,12 16.6,10.3 15.2,9.3 17,9.3', fill: '#ffffff' }));
  },
  BR: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#009c3b' }));
    s.append(svgEl('polygon', { points: '14,2.4 25.2,10 14,17.6 2.8,10', fill: '#ffdf00' }));
    s.append(svgEl('circle', { cx: 14, cy: 10, r: 3.8, fill: '#002776' }));
    s.append(svgEl('path', { d: 'M10.4 9.2Q14 8.2 17.6 10.6', stroke: '#ffffff', 'stroke-width': 0.9, fill: 'none' }));
  },
  MX: s => {
    vStripes(s, ['#006847', '#ffffff', '#ce1126']);
    s.append(svgEl('circle', { cx: 14, cy: 10, r: 2.1, fill: '#8c5a2b' }));
  },
  AR: s => {
    hStripes(s, ['#74acdf', '#ffffff', '#74acdf']);
    s.append(svgEl('circle', { cx: 14, cy: 10, r: 2.2, fill: '#f6b40e' }));
  },
  CL: s => {
    hStripes(s, ['#ffffff', '#d52b1e']);
    s.append(svgEl('rect', { width: 10, height: 10, fill: '#0039a6' }));
    s.append(svgEl('circle', { cx: 5, cy: 5, r: 1.8, fill: '#ffffff' }));
  },
  IN: s => {
    hStripes(s, ['#ff9933', '#ffffff', '#138808']);
    s.append(svgEl('circle', { cx: 14, cy: 10, r: 2.4, fill: 'none', stroke: '#000080', 'stroke-width': 1 }));
    s.append(svgEl('circle', { cx: 14, cy: 10, r: 0.7, fill: '#000080' }));
  },
  VN: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#da251d' }));
    s.append(svgEl('polygon', { points: '14,4.2 15.4,8.4 19.8,8.4 16.2,11 17.6,15.2 14,12.6 10.4,15.2 11.8,11 8.2,8.4 12.6,8.4', fill: '#ffff00' }));
  },
  TH: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#a51931' }));
    s.append(svgEl('rect', { x: 0, y: 3.3, width: 28, height: 13.4, fill: '#ffffff' }));
    s.append(svgEl('rect', { x: 0, y: 6.6, width: 28, height: 6.8, fill: '#2d2a4a' }));
  },
  MY: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#ffffff' }));
    for (let i = 0; i < 7; i++) s.append(svgEl('rect', { x: 0, y: (i * 20 / 14 * 2).toFixed(2), width: 28, height: (20 / 14).toFixed(2), fill: '#cc0001' }));
    s.append(svgEl('rect', { width: 13.5, height: 11.4, fill: '#010066' }));
    s.append(svgEl('circle', { cx: 5.5, cy: 5.7, r: 3.1, fill: '#ffcc00' }));
    s.append(svgEl('circle', { cx: 6.7, cy: 5.7, r: 2.5, fill: '#010066' }));
    s.append(svgEl('circle', { cx: 9.8, cy: 5.7, r: 1.5, fill: '#ffcc00' }));
  },
  PH: s => {
    hStripes(s, ['#0038a8', '#ce1126']);
    s.append(svgEl('polygon', { points: '0,0 12.5,10 0,20', fill: '#ffffff' }));
    s.append(svgEl('circle', { cx: 4.5, cy: 10, r: 2.2, fill: '#fcd116' }));
  },
  AE: s => {
    hStripes(s, ['#00732f', '#ffffff', '#1b1e23']);
    s.append(svgEl('rect', { x: 0, y: 0, width: 7.5, height: 20, fill: '#ff0000' }));
  },
  IL: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#ffffff' }));
    s.append(svgEl('rect', { x: 0, y: 2.4, width: 28, height: 2.6, fill: '#0038b8' }));
    s.append(svgEl('rect', { x: 0, y: 15, width: 28, height: 2.6, fill: '#0038b8' }));
    s.append(svgEl('polygon', { points: '14,6.4 17.1,11.8 10.9,11.8', fill: 'none', stroke: '#0038b8', 'stroke-width': 0.9 }));
    s.append(svgEl('polygon', { points: '14,13.6 17.1,8.2 10.9,8.2', fill: 'none', stroke: '#0038b8', 'stroke-width': 0.9 }));
  },
  GR: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#0d5eaf' }));
    for (let i = 1; i < 9; i += 2) s.append(svgEl('rect', { x: 0, y: (i * 20 / 9).toFixed(2), width: 28, height: (20 / 9).toFixed(2), fill: '#ffffff' }));
    s.append(svgEl('rect', { width: 11.2, height: 11.2, fill: '#0d5eaf' }));
    s.append(svgEl('rect', { x: 4.5, y: 0, width: 2.2, height: 11.2, fill: '#ffffff' }));
    s.append(svgEl('rect', { x: 0, y: 4.5, width: 11.2, height: 2.2, fill: '#ffffff' }));
  },
  ZA: s => {
    hStripes(s, ['#e03c31', '#001489']);
    s.append(svgEl('path', { d: 'M0 0L12.5 10L0 20M12.5 10H28', stroke: '#ffffff', 'stroke-width': 6.4, fill: 'none' }));
    s.append(svgEl('path', { d: 'M0 0L12.5 10L0 20M12.5 10H28', stroke: '#007749', 'stroke-width': 4, fill: 'none' }));
    s.append(svgEl('polygon', { points: '0,3.2 8.2,10 0,16.8', fill: '#1b1e23', stroke: '#ffb81c', 'stroke-width': 1.2 }));
  }
};
function buildFlagElement(n) {
  const code = resolveCountryCode(n);
  const label = code ? (COUNTRY_LABELS[code] ? `${COUNTRY_LABELS[code]} (${code})` : code) : '未识别地区';
  const badgeEl = make('span', undefined, 'flag-badge');
  badgeEl.title = label;
  badgeEl.setAttribute('aria-label', label);
  if (code) badgeEl.dataset.countryCode = code;
  const draw = code ? FLAG_DRAWERS[code] : null;
  if (draw) {
    const svg = svgEl('svg', { viewBox: '0 0 28 20', 'aria-hidden': 'true' });
    draw(svg);
    badgeEl.append(svg);
  } else {
    badgeEl.classList.add('is-fallback');
    badgeEl.textContent = code || 'GL';
  }
  return badgeEl;
}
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
  window.PulseSelect?.refresh();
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

function eraseRegistration() {
  clearTimeout(enrollmentExpiry); clearTimeout(enrollmentWatch); clearTimeout(enrollPresetTimer);
  enrollState.revision++;
  enrollState.combined = false;
  enrollState.existing = new Set();
  enrollState.onlineReady = false;
  enrollState.activeToken = '';
  enrollState.activeExpiresAt = 0;
  enrollState.presetDirty = false;
  enrollState.presetSyncing = null;
  if ($('enroll-preset-summary')) { $('enroll-preset-summary').textContent = ''; $('enroll-preset-summary').hidden = true; $('enroll-preset-summary').classList.remove('is-pending'); }
  enrollState.detectedName = '';
  $('enroll-token').value = ''; $('install-command').textContent = '';
  $('enroll-feedback').textContent = '在目标 Linux VPS 执行上方单行命令，完成后将自动归组并上线监控。';
  $('enroll-warning').textContent = ''; $('legacy-token').hidden = true;
  $('reinstall-command').textContent = ''; $('reinstall-warning').textContent = ''; $('reinstall-result').hidden = true;
  $('legacy-command').textContent = '';
  $('copy-command').disabled = true;
  $('enroll-live-dot')?.classList.remove('is-done', 'is-idle');
  if ($('refresh-enrollment')) $('refresh-enrollment').textContent = '已执行命令，刷新列表';
}
function clearPendingRefresh() {
  clearTimeout(pendingRefreshTimer);
  pendingRefreshTimer = 0;
  pendingRefreshCount = 0;
}
function schedulePendingRefresh() {
  clearTimeout(pendingRefreshTimer);
  pendingRefreshTimer = 0;
  if (!ui.authenticated || !ui.loaded || ui.sseConnected) { pendingRefreshCount = 0; return; }
  const hasWaiting = ui.nodes.some(n => n.connected && n.status === 'pending');
  if (!hasWaiting) { pendingRefreshCount = 0; return; }
  if (pendingRefreshCount >= 12) return;
  pendingRefreshTimer = setTimeout(async () => {
    if (!ui.authenticated || $('enroll-dialog')?.open) return;
    pendingRefreshCount++;
    try { await loadNodes(); } catch { /* 静默等待下次刷新 */ }
  }, 3000);
}
function showLogin(message = '') {
  ui.revision++;
  ui.historyRun++;
  ui.authenticated = false;
  setFluxEnabled(false);
  close('flux-attach-dialog');
  stopAdminStream();
  clearPendingRefresh();
  stopOverviewPolling();
  clearBlockPollTimers();
  clearTimeout(armed.timer); armed.key = ''; armed.rerender = null;
  clearTimeout(ui.cnDisplaySaveTimer);
  ui.nodes = []; ui.targets = []; ui.targetsLoaded = false; ui.cnDisplaySelected = new Set(); ui.cnDisplayNodes = new Set(); ui.cnDisplayInterval = 60; ui.cnDisplayLoaded = false; ui.cnDisplaySaveTimer = 0; ui.cnDisplayPrev = null; ui.intlNodes = new Set(); ui.intlNodesSaved = new Set(); ui.scheduledTasks = []; ui.pendingCounts = { ipquality: 0, speedtest: 0, route: 0, block: 0 }; ui.editingTarget = null; ui.origin = ''; ui.loaded = false; ui.editing = null; ui.revoke = null; ui.overviewData = null; ui.ovGroup = 'all'; ui.ovBwModel = null; ui.blockOverview = null; ui.blockFilter = 'all'; ui.blockDraftTargets = []; ui.blockDetailNodeId = null; ui.nodeSort = { mode: 'auto', by: 'group_region', dir: 'asc' }; ui.nodeDragId = null; ui.latestAgentVersion = ''; ui.selectedNodes.clear(); ui.onlyOutdatedFilter = false; ui.upgradeNodeIds = []; ui.alertData = null; ui.backupData = null; ui.account = null; ui.accountSessions = []; ui.mcpData = null; ui.mcpNewScope = 'read'; ui.mcpTransport = 'http'; ui.mcpClient = 'antigravity'; ui.mcpCreatedPlainToken = ''; ui.mcpCreatedTokenId = null; ui.nodeStatus = 'all'; ui.ipqClearKeys.clear();
  NodeActionMenu.close(false);
  updateSidebarStats();
  updateAccountSidebar();
  routeCfgState.selectedTargets = new Set(allRouteTargetKeys());
  routeCfgState.selectedNodes = new Set();
  routeCfgState.loaded = false;
  for (const id of ['node-dialog','confirm-dialog','enroll-dialog','history-dialog','traffic-ledger-dialog','uninstall-dialog','report-dialog','target-dialog','task-run-dialog','custom-task-dialog','block-detail-dialog','block-targets-dialog','forgot-dialog','batch-group-dialog','agent-upgrade-dialog']) close(id);
  for (const id of ['node-rows','cn-display-grid','cn-display-node-chips','route-cfg-grid','route-cfg-node-chips','block-rows','audit-rows','history-body','ledger-summary-strip','ledger-nodes-list','ledger-daily-rows','enroll-node-select','group-options','sched-queue-list','task-dialog-queue','task-node-grid','ov-group-bar','ov-kpi-grid','ov-load-chart','ov-bw-chart','ov-traffic-list','ov-region-box','acc-sessions-list','acc-mcp-tokens-list','alert-logs-rows','backup-list-rows']) $(id)?.replaceChildren();
  if ($('sched-queue-panel')) $('sched-queue-panel').hidden = true;
  if ($('acc-reset-result')) $('acc-reset-result').hidden = true;
  if ($('acc-reset-output')) $('acc-reset-output').textContent = '';
  if ($('acc-mcp-secret-box')) $('acc-mcp-secret-box').hidden = true;
  if ($('acc-mcp-secret-output')) $('acc-mcp-secret-output').textContent = '';
  if ($('acc-mcp-cfg-code')) $('acc-mcp-cfg-code').textContent = '';
  if ($('acc-mcp-error')) { $('acc-mcp-error').hidden = true; $('acc-mcp-error').textContent = ''; }
  for (const fId of ['acc-profile-form','acc-password-form','acc-reset-form','acc-branding-form','acc-mcp-create-form']) $(fId)?.reset();
  $('node-form').reset(); $('history-info').textContent = ''; $('history-status').textContent = ''; $('confirm-text').textContent='';
  $('node-search').value = ''; $('group-filter').value = 'all'; $('publication-filter').value = 'all';
  eraseRegistration();
  clearAdminSnap();
  if ($('login-password')) $('login-password').value = '';
  if ($('login-error')) { $('login-error').textContent = ''; $('login-error').hidden = true; }
  $('boot').hidden = true; $('app-shell').hidden = true; $('login-view').hidden = false;
  tell(message, !!message);
  ($('login-username')?.value.trim() ? $('login-password') : $('login-username'))?.focus();
}
class ApiError extends Error { constructor(message, silent = false) { super(message); this.silent = silent; } }
async function api(path, options = {}) {
  const { body, sessionCheck = false, login = false } = options;
  const rev = ui.revision;
  let response;
  try {
    response = await fetch(path, { method: body === undefined ? 'GET' : 'POST', credentials: 'same-origin', redirect: 'error', cache: 'no-store', headers: body === undefined ? {Accept: 'application/json'} : {Accept: 'application/json', 'Content-Type': 'application/json'}, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch { throw new ApiError('连不上管理服务器，请检查网络后点「刷新」重试。'); }
  if (rev !== ui.revision) throw new ApiError('', true);
  let data;
  try { data = await response.json(); } catch { data = null; }
  if (rev !== ui.revision) throw new ApiError('', true);
  if (response.status === 401) {
    const errMsg = text(data?.error);
    if (options.inline401 && errMsg && !errMsg.includes('会话')) throw new ApiError(errMsg);
    const message = login ? (errMsg || '账号或密码错误。') : '会话已失效，请重新登录。';
    if (login) throw new ApiError(message);
    showLogin(sessionCheck ? '' : message);
    throw new ApiError(message, true);
  }
  if (!response.ok) throw new ApiError(text(data?.error) || text(data?.message) || (response.status >= 500
    ? `服务器出错（HTTP ${response.status}），请稍后重试。`
    : `请求被拒绝（HTTP ${response.status}），请刷新页面后重试。`));
  if (!data || typeof data !== 'object' || Array.isArray(data)) throw new ApiError('服务器返回了无法识别的数据，请刷新页面。');
  return data;
}
function badge(value) {
  const label = statusNames.get(value);
  return make('span', label || '未知', 'badge ' + (label ? value : 'neutral'));
}
const empty = (el, value) => { el.textContent = value; el.hidden = !value; };
const option = (value, label) => { const o = make('option', label); o.value = value; return o; };

// ── 后台本地快照：刷新后先秒显上次数据，再静默拉取最新 ──
const ADMIN_SNAP_KEY = 'pulse.admin.snap.v1';
const ADMIN_SNAP_MAX_AGE = 6 * 3600 * 1000;
function readAdminSnap() {
  try {
    const s = JSON.parse(localStorage.getItem(ADMIN_SNAP_KEY) || 'null');
    return s && typeof s === 'object' && !Array.isArray(s) ? s : {};
  } catch { return {}; }
}
function writeAdminSnap(part, data) {
  try {
    const cur = readAdminSnap();
    // Keep SSH connection details out of persistent browser storage.
    if (part === 'nodes') data = data.map(({ flux, ...node }) => node);
    cur[part] = { at: Date.now(), data };
    localStorage.setItem(ADMIN_SNAP_KEY, JSON.stringify(cur));
  } catch { /* 快照写入失败不影响使用 */ }
}
function clearAdminSnap() {
  try { localStorage.removeItem(ADMIN_SNAP_KEY); } catch { /* ignore */ }
}
function snapPart(part) {
  const p = readAdminSnap()[part];
  if (!p || !Number.isFinite(p.at) || Date.now() - p.at > ADMIN_SNAP_MAX_AGE || !Array.isArray(p.data)) return null;
  return p.data;
}
function hydrateFromSnap() {
  const nodes = snapPart('nodes');
  if (nodes && !ui.loaded) { ui.nodes = nodes.filter(n => n && integer(n.id)); ui.loaded = true; }
  const rawSort = readAdminSnap().nodeSort;
  if (rawSort && Number.isFinite(rawSort.at) && Date.now() - rawSort.at <= ADMIN_SNAP_MAX_AGE && rawSort.data) {
    ui.nodeSort = normalizeNodeSort(rawSort.data);
  }
  const targets = snapPart('targets');
  if (targets && !ui.targetsLoaded) { ui.targets = targets.filter(t => t && integer(t.id)); ui.targetsLoaded = true; }
}

// ── 地址栏记录当前页面：刷新 / 前进 / 后退都停留在原页面 ──
function viewFromHash() {
  const h = (location.hash || '').replace(/^#\/?/, '');
  if (h === 'fl-settings') return 'system';
  return Object.prototype.hasOwnProperty.call(pageText, h) ? h : '';
}

function updateSidebarStats() {
  const badgeEl = $('nav-node-badge');
  const latBadgeEl = $('nav-latency-badge');
  const blkBadgeEl = $('nav-block-badge');
  if (latBadgeEl) {
    const enabledCustom = ui.targets.filter(t => t.category === 'custom' && t.enabled).length;
    const cnActive = (ui.cnDisplayNodes.size > 0 && ui.cnDisplaySelected.size > 0) ? ui.cnDisplaySelected.size : 0;
    const intlActive = ui.intlNodes.size > 0 ? 1 : 0;
    const activeCount = enabledCustom + cnActive + intlActive;
    latBadgeEl.textContent = String(activeCount);
    latBadgeEl.hidden = !ui.authenticated || activeCount === 0;
  }
  if (blkBadgeEl) {
    const blockedCount = ui.nodes.filter(n => nodeBlockStates(n).some(s => isBlockedVerdict(s.kind))).length;
    blkBadgeEl.textContent = String(blockedCount);
    blkBadgeEl.hidden = !ui.authenticated || blockedCount === 0;
  }
  if (!ui.loaded) {
    if (badgeEl) badgeEl.hidden = true;
    return;
  }
  // The machines badge stays a quiet count and turns red only when something is offline.
  const total = ui.nodes.length;
  const offline = ui.nodes.filter(n => n.status === 'offline').length;
  if (badgeEl) {
    badgeEl.textContent = offline ? `${offline} 离线` : String(total);
    badgeEl.classList.toggle('is-danger', offline > 0);
    badgeEl.hidden = total === 0;
  }
}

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
let adminStream = null, adminHideTimer = 0;
const adminRefreshTimers = new Map();
const liveNodeFields = [
  'status', 'last_seen', 'uptime_seconds', 'agent_version', 'agent_outdated', 'ota_capable',
  'published', 'connected', 'ipv6_configured', 'ipv6_egress', 'metrics', 'metrics_at',
  'management_probe', 'management_probe_at', 'traffic_summary', 'traffic_quota',
];

function updateStreamIndicator() {
  const dot = $('ov-live-dot'), label = $('ov-live-label');
  dot?.classList.remove('is-err');
  dot?.classList.toggle('is-paused', document.hidden);
  if (label) label.textContent = ui.sseConnected ? '实时' : '每 5 秒刷新';
  $('ov-live-pill')?.setAttribute('title', ui.sseConnected ? '机器每次上报都会立即更新，最快每秒一次' : '实时连接已断开，每 5 秒自动刷新一次');
}
function stopAdminStream() {
  clearTimeout(adminHideTimer);
  for (const timer of adminRefreshTimers.values()) clearTimeout(timer);
  adminRefreshTimers.clear();
  adminStream?.close();
  adminStream = null;
  ui.sseConnected = false;
  updateStreamIndicator();
}
function startAdminStream() {
  if (!ui.authenticated || document.hidden || adminStream || !window.EventSource) return;
  const stream = adminStream = new EventSource('/api/admin/stream');
  function connected() {
    if (stream !== adminStream || ui.sseConnected) return;
    ui.sseConnected = true;
    clearPendingRefresh();
    updateStreamIndicator();
  }
  stream.onopen = connected;
  stream.onerror = () => {
    if (stream !== adminStream) return;
    ui.sseConnected = false;
    updateStreamIndicator();
    if (stream.readyState === EventSource.CLOSED) stopAdminStream();
    schedulePendingRefresh();
    // EventSource does not expose the HTTP status. Let api() handle an expired session.
    api('/api/admin/session').catch(() => { /* Network failures fall back to polling. */ });
  };
  for (const [name, handle] of [['admin_live', applyAdminLive], ['admin_event', handleAdminEvent]]) {
    stream.addEventListener(name, ev => {
      if (stream !== adminStream || !ui.authenticated) return;
      let data;
      try { data = JSON.parse(ev.data); } catch { return; }
      if (!data || typeof data !== 'object') return;
      connected();
      handle(data);
    });
  }
}
function scheduleAdminRefresh(load, delay, view) {
  const allowed = () => ui.authenticated && (!view || (
    ui.view === view && !document.querySelector('dialog[open]') &&
    !(view === 'latency' && document.activeElement?.matches('input, textarea, [contenteditable=true]'))
  ));
  if (!allowed()) return;
  clearTimeout(adminRefreshTimers.get(load));
  adminRefreshTimers.set(load, setTimeout(() => {
    adminRefreshTimers.delete(load);
    if (allowed()) load().catch(report);
  }, delay));
}
function handleAdminEvent({ kind }) {
  if (['agent_enrolled', 'node_changed', 'ota_updated', 'flux_attach_failed'].includes(kind)) scheduleAdminRefresh(loadNodes, 250);
  else if (kind === 'block_done') scheduleAdminRefresh(loadBlockOverview, 300, 'block');
  else if (kind === 'targets_changed' || kind === 'observations_done') scheduleAdminRefresh(loadLatencyTargets, 2000, 'latency');
  else if (['speedtest_done', 'ipquality_done', 'route_done'].includes(kind)) scheduleAdminRefresh(loadTargets, 1000, 'targets');
}
function applyAdminLive({ now, latest_agent_version, nodes }) {
  if (!Array.isArray(nodes) || !Number.isFinite(now)) return;
  if (latest_agent_version) ui.latestAgentVersion = latest_agent_version;
  const byId = new Map(ui.nodes.map(n => [n.id, n]));
  if (nodes.length !== byId.size || nodes.some(u => !byId.has(u?.id))) {
    scheduleAdminRefresh(loadNodes, 300);
    return;
  }
  const ov = ui.overviewData;
  const bandwidth = ov?.bandwidth && typeof ov.bandwidth === 'object' ? ov.bandwidth : null;
  if (bandwidth) Object.assign(ov, { now, source: 'live', step_seconds: 1, window_seconds: 300 });
  for (const u of nodes) {
    const n = byId.get(u.id);
    for (const key of liveNodeFields) if (Object.hasOwn(u, key)) n[key] = u[key];
    if (!bandwidth) continue;
    const id = String(u.id), point = u.bw_point;
    const points = Array.isArray(bandwidth[id]) ? bandwidth[id] : [];
    const next = points.filter(pt => pt[0] >= now - 300 && pt[0] !== point?.[0]);
    if (Array.isArray(point) && point[0] >= now - 300) next.push(point);
    bandwidth[id] = next;
  }
  renderNodesSummary();
  if (!document.hidden && !document.querySelector('dialog[open]')) {
    if (ui.view === 'overview' && !ui.ovHovering) renderOverviewDashboard();
    if (ui.view === 'nodes') patchAdminNodesLive();
  }
  if ($('agent-upgrade-dialog')?.open && ui.upgradeNodeIds.length) renderUpgradeDialog();
}
function stopOverviewPolling() {
  clearInterval(ui.ovTimer);
  ui.ovTimer = 0;
}
function startOverviewPolling() {
  stopOverviewPolling();
  if (!ui.authenticated || ui.view !== 'overview') return;
  ui.ovTimer = setInterval(async () => {
    if (!ui.authenticated || ui.sseConnected || ui.view !== 'overview' || document.hidden || ui.ovHovering) return;
    if (document.querySelector('dialog[open]')) return;
    try {
      await Promise.all([loadNodes(), loadOverview(true)]);
    } catch { /* 静默等待下一次心跳刷新 */ }
  }, 5000);
}
async function loadOverview(silent = false) {
  const run = ++ui.overviewRun;
  try {
    const data = await api('/api/admin/overview');
    if (run !== ui.overviewRun) return;
    ui.overviewData = data;
    updateStreamIndicator();
    renderOverviewDashboard();
  } catch (err) {
    if (run === ui.overviewRun) {
      const dot = $('ov-live-dot');
      if (dot && !ui.sseConnected && !err?.silent) dot.classList.add('is-err');
    }
    if (!silent) throw err;
  }
}
const timestamp = x => typeof x === 'number' ? x : (Date.parse(x) || 0)/1000;
function renderFilters() {
  const f = $('group-filter'), before = f.value, opts = groups();
  f.replaceChildren(option('all','全部分组'), option('none','未分组'), ...opts.map(g => option('group:' + g, g)));
  f.value = [...f.options].some(o => o.value === before) ? before : 'all';
  $('group-options').replaceChildren(...opts.map(g => option(g,g)));
  const picker = $('enroll-node-select'), chosen = picker.value;
  picker.replaceChildren(option('', ui.nodes.length ? '请选择节点' : '暂无节点，请先新增'), ...ui.nodes.map(n => option(String(n.id), `${n.name} · ${n.location} (#${n.id})`)));
  picker.value = [...picker.options].some(o => o.value === chosen) ? chosen : '';
  picker.disabled = !ui.nodes.length;
  $('generate-enrollment').disabled = !picker.value;
  const origin = ui.origin;
  $('service-command').textContent = origin ? [
    'install -d -m 0700 "$HOME/.config/systemd/user"',
    `curl -fsS ${quote(origin + '/pulse-agent.service')} -o "$HOME/.config/systemd/user/pulse-agent.service" &&`,
    '  systemctl --user daemon-reload &&',
    '  systemctl --user enable --now pulse-agent',
    'sudo loginctl enable-linger "$USER"',
    'systemctl --user status pulse-agent --no-pager'
  ].join('\n') : '等待服务端返回 HTTPS 地址。';
}
const NODE_SORT_MODES = new Set(['auto', 'manual']);
const NODE_SORT_FIELDS = new Set(['group_region', 'name', 'status', 'price', 'expires_at', 'created']);
const NODE_SORT_DIRS = new Set(['asc', 'desc']);
const PRICE_CNY_RATES = {
  '¥': 1, '￥': 1, 'CN¥': 1, RMB: 1, CNY: 1,
  '$': 7.2, '＄': 7.2, USD: 7.2,
  '€': 7.8, EUR: 7.8,
  '£': 9.1, GBP: 9.1,
  'HK$': 0.92, HKD: 0.92,
  'NT$': 0.22, TWD: 0.22,
  'JP¥': 0.048, JPY: 0.048
};
function normalizeNodeSort(raw) {
  const src = raw && typeof raw === 'object' ? raw : {};
  return {
    mode: NODE_SORT_MODES.has(src.mode) ? src.mode : 'auto',
    by: NODE_SORT_FIELDS.has(src.by) ? src.by : 'group_region',
    dir: NODE_SORT_DIRS.has(src.dir) ? src.dir : 'asc'
  };
}
function parsePriceMonthlyCny(raw) {
  const s = text(raw);
  if (!s) return null;
  if (/^(?:免费|free)$/i.test(s)) return 0;
  const m = s.match(/^(HK\$|NT\$|JP¥|CN¥|RMB|CNY|USD|EUR|GBP|HKD|TWD|JPY|[¥￥$＄€£])?\s*([0-9]+(?:\.[0-9]+)?)\s*(.*)$/i);
  if (!m) return null;
  const cur = m[1] || '¥';
  const amount = Number(m[2]);
  if (!Number.isFinite(amount)) return null;
  const rate = PRICE_CNY_RATES[cur.toUpperCase()] ?? PRICE_CNY_RATES[cur] ?? 1;
  const rest = (m[3] || '').trim();
  let months = rest ? inferPriceMonths(rest) : null;
  if (!months && /(?:一次性|永久|买断|once|lifetime)/i.test(rest)) months = 12;
  return Number(((amount * rate) / (months || 1)).toFixed(4));
}
function compareNaturalText(a, b) {
  return String(a || '').localeCompare(String(b || ''), 'zh-CN', { numeric: true, sensitivity: 'base' });
}
function nodeStatusRank(n) {
  return n.status === 'online' ? 0 : n.status === 'pending' ? 1 : 2;
}
function nodeRegionSortLabel(n) {
  return text(n.group_name) || text(n.location) || text(n.geo?.country) || text(n.geo?.country_code) || '';
}
function sortNodesLocally(list, cfg) {
  const norm = normalizeNodeSort(cfg);
  if (norm.mode === 'manual') {
    return [...list].sort((a, b) => {
      const oa = integer(a.sort_order) ? a.sort_order : 1e9;
      const ob = integer(b.sort_order) ? b.sort_order : 1e9;
      return oa - ob || a.id - b.id;
    });
  }
  const base = [...list].sort((a, b) => compareNaturalText(a.name, b.name) || a.id - b.id);
  const sign = norm.dir === 'desc' ? -1 : 1;
  if (norm.by === 'name') {
    return base.sort((a, b) => sign * compareNaturalText(a.name, b.name) || a.id - b.id);
  }
  if (norm.by === 'created') {
    return base.sort((a, b) => sign * (a.id - b.id));
  }
  if (norm.by === 'status') {
    return base.sort((a, b) => sign * (nodeStatusRank(a) - nodeStatusRank(b)) || compareNaturalText(a.name, b.name) || a.id - b.id);
  }
  if (norm.by === 'group_region') {
    const valid = [], missing = [];
    for (const n of base) (nodeRegionSortLabel(n) ? valid : missing).push(n);
    valid.sort((a, b) => sign * compareNaturalText(nodeRegionSortLabel(a), nodeRegionSortLabel(b)) || compareNaturalText(a.name, b.name) || a.id - b.id);
    return [...valid, ...missing];
  }
  if (norm.by === 'price') {
    const valid = [], missing = [];
    for (const n of base) {
      const val = parsePriceMonthlyCny(n.price);
      if (val === null) missing.push(n);
      else valid.push([val, n]);
    }
    valid.sort((a, b) => sign * (a[0] - b[0]) || compareNaturalText(a[1].name, b[1].name) || a[1].id - b[1].id);
    return [...valid.map(x => x[1]), ...missing];
  }
  if (norm.by === 'expires_at') {
    const valid = [], missing = [];
    for (const n of base) {
      const exp = text(n.expires_at);
      if (!exp) missing.push(n);
      else valid.push([exp === 'permanent' ? '1:9999-12-31' : '0:' + exp, n]);
    }
    valid.sort((a, b) => sign * a[0].localeCompare(b[0]) || compareNaturalText(a[1].name, b[1].name) || a[1].id - b[1].id);
    return [...valid.map(x => x[1]), ...missing];
  }
  return base;
}
function syncNodeSortControls() {
  const cfg = normalizeNodeSort(ui.nodeSort);
  const isManual = cfg.mode === 'manual';
  document.querySelectorAll('[data-node-sort-mode]').forEach(btn => {
    const on = btn.dataset.nodeSortMode === cfg.mode;
    btn.classList.toggle('on', on);
    btn.setAttribute('aria-pressed', String(on));
  });
  const autoWrap = $('node-sort-auto-wrap');
  if (autoWrap) autoWrap.hidden = isManual;
  const byEl = $('node-sort-by');
  if (byEl && byEl.value !== cfg.by) byEl.value = cfg.by;
  const dirEl = $('node-sort-dir');
  if (dirEl) {
    dirEl.textContent = cfg.dir === 'desc' ? '↓ 降序' : '↑ 升序';
    dirEl.setAttribute('aria-pressed', String(cfg.dir === 'desc'));
  }
  const hint = $('node-manual-hint');
  if (hint) hint.hidden = !isManual;
  const colTh = $('col-node-sort');
  if (colTh) colTh.hidden = !isManual;
  $('nodes-table')?.classList.toggle('is-manual-sort', isManual);
}
function parseSemverTuple(raw) {
  const m = String(raw || '').trim().match(/^v?(\d+)\.(\d+)(?:\.(\d+))?/i);
  if (!m) return [0, 0, 0];
  return [Number(m[1]), Number(m[2]), Number(m[3] || 0)];
}
function isNodeOutdated(n) {
  if (!n || !n.connected) return false;
  if (typeof n.agent_outdated === 'boolean') return n.agent_outdated;
  const latest = text(ui.latestAgentVersion);
  const cur = text(n.agent_version);
  if (!latest || !cur) return false;
  const a = parseSemverTuple(cur), b = parseSemverTuple(latest);
  for (let i = 0; i < 3; i++) {
    if (a[i] !== b[i]) return a[i] < b[i];
  }
  return false;
}
function renderUpgradeBanner() {
  const banner = $('agent-upgrade-banner');
  if (!banner) return;
  const outdated = ui.nodes.filter(n => isNodeOutdated(n));
  banner.hidden = !ui.loaded || outdated.length === 0;
  if (banner.hidden) {
    if (ui.onlyOutdatedFilter) ui.onlyOutdatedFilter = false;
    return;
  }
  const ver = text(ui.latestAgentVersion);
  const label = ver ? `最新 v${ver}` : '最新版本';
  $('agent-upgrade-text').textContent = `检测到 ${outdated.length} 台机器的 Agent 版本低于${label}，建议原地升级以获得完整探测与稳定性修复。`;
  const fbtn = $('agent-upgrade-filter');
  if (fbtn) {
    fbtn.classList.toggle('on', ui.onlyOutdatedFilter);
    fbtn.setAttribute('aria-pressed', String(ui.onlyOutdatedFilter));
    fbtn.textContent = ui.onlyOutdatedFilter ? '查看全部机器' : `只看待升级 (${outdated.length})`;
  }
}
function syncBatchBar(visibleItems = null) {
  const validIds = new Set(ui.nodes.map(n => n.id));
  for (const id of [...ui.selectedNodes]) {
    if (!validIds.has(id)) ui.selectedNodes.delete(id);
  }
  const items = Array.isArray(visibleItems) ? visibleItems : filteredNodeItems();
  const selAllBtn = $('node-select-all');
  if (selAllBtn) {
    const pickedVis = items.filter(n => ui.selectedNodes.has(n.id)).length;
    const allVis = items.length > 0 && pickedVis === items.length;
    const mixedVis = pickedVis > 0 && pickedVis < items.length;
    selAllBtn.classList.toggle('is-checked', allVis);
    selAllBtn.classList.toggle('is-mixed', mixedVis);
    selAllBtn.setAttribute('aria-checked', allVis ? 'true' : mixedVis ? 'mixed' : 'false');
    selAllBtn.disabled = items.length === 0;
  }
  const bar = $('node-batch-bar');
  if (!bar) return;
  const count = ui.selectedNodes.size;
  bar.hidden = count === 0;
  if ($('node-batch-count')) $('node-batch-count').textContent = String(count);
  const pickedNodes = ui.nodes.filter(n => ui.selectedNodes.has(n.id));
  if ($('batch-publish-btn')) $('batch-publish-btn').disabled = !pickedNodes.some(n => !n.published && n.connected && n.last_seen);
  if ($('batch-unpublish-btn')) $('batch-unpublish-btn').disabled = !pickedNodes.some(n => n.published);
  if ($('batch-upgrade-btn')) $('batch-upgrade-btn').disabled = !pickedNodes.some(n => n.connected);
}
function filteredNodeItems() {
  const q = $('node-search').value.trim().toLocaleLowerCase(), g = $('group-filter').value, s = ui.nodeStatus, p = $('publication-filter').value;
  return ui.nodes.filter(n => {
    const group = text(n.group_name);
    if (ui.onlyOutdatedFilter && !isNodeOutdated(n)) return false;
    return (g === 'all' || (g === 'none' ? !group : g === 'group:' + group)) && (s === 'all' || n.status === s) && (p === 'all' || Boolean(n.published) === (p === 'published')) && (!q || [n.name,n.location,n.provider,n.hostname,n.group_name,specsFor(n)].map(text).join(' ').toLocaleLowerCase().includes(q));
  });
}
async function persistNodeSort(nextCfg, explicitOrder = null, toastMsg = '排序已保存并同步至前台。') {
  const run = ++ui.nodeSortRun;
  const prevCfg = { ...ui.nodeSort };
  const prevNodes = [...ui.nodes];
  const cfg = normalizeNodeSort(nextCfg);
  ui.nodeSort = cfg;
  if (cfg.mode === 'manual') {
    const order = explicitOrder || ui.nodes.map(n => n.id);
    const byId = new Map(ui.nodes.map(n => [n.id, n]));
    const nextList = [];
    const seen = new Set();
    for (const id of order) {
      if (byId.has(id) && !seen.has(id)) {
        seen.add(id);
        nextList.push(byId.get(id));
      }
    }
    for (const n of ui.nodes) {
      if (!seen.has(n.id)) nextList.push(n);
    }
    nextList.forEach((n, idx) => { n.sort_order = idx + 1; });
    ui.nodes = nextList;
  } else {
    ui.nodes = sortNodesLocally(ui.nodes, cfg);
  }
  writeAdminSnap('nodes', ui.nodes);
  writeAdminSnap('nodeSort', ui.nodeSort);
  syncNodeSortControls();
  renderNodes();
  try {
    const body = { mode: cfg.mode, by: cfg.by, dir: cfg.dir };
    if (cfg.mode === 'manual') body.order = ui.nodes.map(n => n.id);
    const res = await api('/api/admin/nodes/sort', { body });
    if (run !== ui.nodeSortRun) return;
    const prevOrderKey = ui.nodes.map(n => n.id).join(',');
    const prevSortKey = `${ui.nodeSort.mode}:${ui.nodeSort.by}:${ui.nodeSort.dir}`;
    if (res.node_sort) ui.nodeSort = normalizeNodeSort(res.node_sort);
    if (Array.isArray(res.order) && res.order.length) {
      const rank = new Map(res.order.map((id, idx) => [id, idx + 1]));
      ui.nodes.sort((a, b) => (rank.get(a.id) ?? 1e9) - (rank.get(b.id) ?? 1e9));
      if (ui.nodeSort.mode === 'manual') ui.nodes.forEach((n, idx) => { n.sort_order = idx + 1; });
    }
    const nextOrderKey = ui.nodes.map(n => n.id).join(',');
    const nextSortKey = `${ui.nodeSort.mode}:${ui.nodeSort.by}:${ui.nodeSort.dir}`;
    writeAdminSnap('nodes', ui.nodes);
    writeAdminSnap('nodeSort', ui.nodeSort);
    if (nextOrderKey !== prevOrderKey || nextSortKey !== prevSortKey) {
      syncNodeSortControls();
      renderNodes();
    }
    if (toastMsg) tell(toastMsg);
  } catch (err) {
    if (run === ui.nodeSortRun) {
      ui.nodeSort = prevCfg;
      ui.nodes = prevNodes;
      writeAdminSnap('nodes', ui.nodes);
      writeAdminSnap('nodeSort', ui.nodeSort);
      syncNodeSortControls();
      renderNodes();
    }
    report(err);
  }
}
function reorderVisibleAdminNodes(srcId, dstId, after) {
  if (ui.nodeSort.mode !== 'manual' || srcId === dstId) return;
  const visible = filteredNodeItems().map(n => n.id);
  if (!visible.includes(srcId) || !visible.includes(dstId)) return;
  const reordered = visible.filter(id => id !== srcId);
  reordered.splice(reordered.indexOf(dstId) + (after ? 1 : 0), 0, srcId);
  const visSet = new Set(visible);
  let k = 0;
  const fullOrder = ui.nodes.map(n => (visSet.has(n.id) ? reordered[k++] : n.id));
  persistNodeSort({ ...ui.nodeSort, mode: 'manual' }, fullOrder, '手动排序已保存并同步至前台。');
}
function heartbeatNote(n) {
  return n.connected && n.status === 'pending' ? '等待首次上报（约 5–15 秒）' : time(n.last_seen);
}
function patchNodeQuota(metaRow, n) {
  const qt = n.traffic_quota;
  let btn = metaRow.querySelector('.quota-tag');
  if (!qt?.enabled) { btn?.remove(); return; }
  if (!btn) {
    btn = make('button');
    btn.type = 'button';
    btn.addEventListener('click', () => openTrafficLedger(n.id));
    metaRow.append(btn);
  }
  btn.className = 'quota-tag' + (qt.exhausted ? ' is-exhausted' : (qt.warn_reached ? ' is-warn' : ''));
  const usage = `${fmtQuotaBytes(qt.used_bytes || 0)}/${fmtQuotaBytes(qt.limit_bytes || 0)}`;
  btn.textContent = qt.exhausted ? `🛑 流量耗尽已停测 (${usage})`
    : `流量 ${Math.min(999, Math.round(Number(qt.usage_pct || 0)))}% · ${usage}`;
  btn.title = `${TRAFFIC_MODE_SHORT[qt.mode] || '总和'}计费${qt.next_reset ? ` · 下次重置 ${qt.next_reset}` : ''}（点击查看该机器每日流量账单）`;
}
function patchAgentVersion(head, sub, n) {
  const ver = text(n.agent_version);
  sub.textContent = [compactOs(n.os), ver ? (ver.startsWith('v') ? ver : 'v' + ver) : ''].filter(Boolean).join(' · ') || '—';
  sub.title = [text(n.os), ver].filter(Boolean).join(' · ');
  let chip = head.querySelector('.agent-up-chip');
  if (!isNodeOutdated(n)) { chip?.remove(); return; }
  if (!chip) {
    chip = make('button', '', 'agent-up-chip');
    chip.type = 'button';
    chip.dataset.nodeUpgrade = String(n.id);
    head.append(chip);
  }
  const targetVer = text(ui.latestAgentVersion);
  chip.textContent = targetVer ? `↑ 可升 v${targetVer}` : '↑ 可升级';
  chip.title = `当前 ${ver ? 'v' + ver : '旧版'}，点击生成升级命令`;
}
function patchNodePublication(titleRow, n) {
  const tag = titleRow.querySelector('.node-unpub-tag');
  if (n.published) tag?.remove();
  else if (!tag) titleRow.append(make('span', '未公开', 'proto-tag is-off node-unpub-tag'));
}
function patchAdminNodesLive() {
  const byId = new Map(ui.nodes.map(n => [n.id, n]));
  for (const row of $('node-rows').querySelectorAll('tr[data-node-id]')) {
    const n = byId.get(Number(row.dataset.nodeId));
    if (!n) continue;
    const hb = row.querySelector('.cell-hb .badge');
    if (!hb.classList.contains(n.status)) hb.replaceWith(badge(n.status));
    row.querySelector('.hb-time').textContent = heartbeatNote(n);
    const head = row.querySelector('.cell-agent .agent-head');
    head.querySelector('.agent-dot').classList.toggle('is-off', !n.connected);
    head.querySelector('span').textContent = n.connected ? '已注册' : '未注册';
    patchAgentVersion(head, row.querySelector('.agent-sub'), n);
    patchNodeQuota(row.querySelector('.node-meta-row'), n);
    patchNodePublication(row.querySelector('.node-title-row'), n);
    const publish = row.querySelector('[data-node-action=publish]');
    publish.textContent = n.published ? '下架' : '发布';
    if (publish.title === '收到首次心跳后发布' && n.connected && n.last_seen) {
      publish.disabled = false;
      publish.removeAttribute('title');
    }
  }
  renderUpgradeBanner();
}
function renderNodes() {
  NodeActionMenu.close(false);
  syncNodeSortControls();
  renderUpgradeBanner();
  const items = filteredNodeItems();
  syncBatchBar(items);
  const isManual = ui.nodeSort.mode === 'manual';
  $('node-count').textContent = ui.loaded ? `显示 ${items.length} / ${ui.nodes.length} 台` : '正在读取机器…';
  document.querySelectorAll('#stats [data-open-status]').forEach(btn => {
    btn.classList.toggle('is-active', btn.dataset.openStatus === ui.nodeStatus);
  });
  const body = $('node-rows'); body.replaceChildren();
  empty($('node-empty'), items.length ? '' : !ui.loaded ? '等待服务端返回机器。' : ui.nodes.length ? '没有匹配的机器，可调整搜索词或筛选。' : '还没有机器。点击「新增机器」生成命令，在目标 VPS 执行后会出现。');
  const frag = document.createDocumentFragment();
  items.forEach((n, idx) => {
    const row = make('tr'); row.dataset.nodeId = String(n.id);
    const picked = ui.selectedNodes.has(n.id);
    row.classList.toggle('is-picked', picked);

    const checkTd = make('td', undefined, 'cell-check');
    const pickBtn = make('button', '', 'tbl-check' + (picked ? ' is-checked' : ''));
    pickBtn.type = 'button';
    pickBtn.dataset.nodePick = String(n.id);
    pickBtn.setAttribute('role', 'checkbox');
    pickBtn.setAttribute('aria-checked', String(picked));
    pickBtn.setAttribute('aria-label', `选择 ${n.name}`);
    checkTd.append(pickBtn);
    row.append(checkTd);

    if (isManual) {
      const sortTd = make('td', undefined, 'cell-sort');
      const sortCtrl = make('div', undefined, 'node-sort-ctrl');
      const grip = make('button', '⠿', 'node-drag-grip');
      grip.type = 'button';
      grip.draggable = true;
      grip.dataset.nodeDragId = String(n.id);
      grip.title = '按住拖动调整顺序；聚焦后也可用 ↑↓ 键';
      grip.setAttribute('aria-label', `拖动排序 ${n.name}`);
      const mv = make('div', undefined, 'node-move-btns');
      const upBtn = make('button', '↑', 'node-mv-btn');
      upBtn.type = 'button';
      upBtn.dataset.nodeMove = 'up';
      upBtn.dataset.nodeId = String(n.id);
      upBtn.disabled = idx === 0;
      upBtn.title = '上移一位';
      upBtn.setAttribute('aria-label', `上移 ${n.name}`);
      const dnBtn = make('button', '↓', 'node-mv-btn');
      dnBtn.type = 'button';
      dnBtn.dataset.nodeMove = 'down';
      dnBtn.dataset.nodeId = String(n.id);
      dnBtn.disabled = idx === items.length - 1;
      dnBtn.title = '下移一位';
      dnBtn.setAttribute('aria-label', `下移 ${n.name}`);
      mv.append(upBtn, dnBtn);
      sortCtrl.append(grip, mv);
      sortTd.append(sortCtrl);
      row.append(sortTd);
    }

    const profile = make('td', undefined, 'profile-cell');
    const profileWrap = make('div', undefined, 'node-profile-wrap');
    const profileInfo = make('div', undefined, 'node-profile-info');
    const titleRow = make('div', undefined, 'node-title-row');
    titleRow.append(control(n.name, 'node-name', 'history', n.id), buildProtoTags(n));
    patchNodePublication(titleRow, n);
    const blkStates = nodeBlockStates(n);
    const badBlk = blkStates.find(s => isBlockedVerdict(s.kind)) || blkStates.find(s => s.kind === 'partial');
    if (badBlk) {
      const bf = make('button', `v${badBlk.family} ${badBlk.label}`, 'node-blk-flag' + (badBlk.kind === 'partial' ? ' is-warn' : ''));
      bf.type = 'button';
      bf.title = `${badBlk.note || badBlk.label}（点击查看封锁明细）`;
      bf.addEventListener('click', () => openBlockDetailDialog(n, blkStates));
      titleRow.append(bf);
    }
    const summary = compactNodeSummary(n);
    const metaRow = make('div', undefined, 'node-meta-row');
    const metaEl = make('span', summary.display, 'node-meta-line');
    if (summary.full) metaEl.title = summary.full;
    metaRow.append(metaEl);
    const exp = expiryInfo(n.expires_at, n);
    if (exp) {
      const expEl = make('span', exp.label, 'exp-tag' + (exp.cls ? ' ' + exp.cls : ''));
      expEl.title = exp.title;
      metaRow.append(expEl);
    }
    patchNodeQuota(metaRow, n);
    if (ui.fluxEnabled && n.flux?.linked) {
      const f = n.flux;
      const label = f.route_count > 0 || f.singbox_count > 0
        ? `转发 · ${f.route_count || 0}链路/${f.singbox_count || 0}节点` : '转发已接入';
      const tag = make('span', label, 'badge flux-badge');
      tag.title = ui.fluxOnline ? `SSH ${f.ssh_port} · 端口池 ${f.port_start}–${f.port_end} · Realm ${f.realm_version || '未知'}` : '转发引擎暂时离线';
      metaRow.append(tag);
    } else if (ui.fluxEnabled && n.flux) {
      metaRow.append(control('＋ 开启转发', 'btn small flux-open-attach-btn', 'flux-attach', n.id));
    }
    if (n.tests_config && typeof n.tests_config === 'object') {
      const enCnt = ALL_TEST_KEYS.filter(k => n.tests_config[k] !== false).length;
      if (enCnt < ALL_TEST_KEYS.length) {
        const tEl = make('span', enCnt === 0 ? '仅保持在线' : `探针 ${enCnt}/${ALL_TEST_KEYS.length}`, 'tests-tag');
        tEl.title = enCnt === 0 ? '已关闭全部单机探针测试，仅维持心跳在线' : `已启用 ${enCnt} / ${ALL_TEST_KEYS.length} 项单机探针测试`;
        metaRow.append(tEl);
      }
    }
    if (ui.cnDisplayLoaded && ui.cnDisplaySelected.size > 0 && ui.cnDisplayNodes.has(n.id)) {
      const iv = Number(ui.cnDisplayInterval || 60);
      const fEl = make('span', `三网已启用 · ${iv}s`, 'tests-tag is-fast');
      fEl.title = `已加入全国三网延迟检测（重点省份每 ${iv} 秒采集，其余全国省份每 60 秒静默采集）`;
      metaRow.append(fEl);
    }
    profileInfo.append(titleRow, metaRow);
    profileWrap.append(buildFlagElement(n), profileInfo);
    profile.append(profileWrap);

    const grpName = text(n.group_name);
    const grpCell = make('td', undefined, 'cell-group');
    grpCell.append(make('span', grpName || '未分组', 'group-pill' + (grpName ? '' : ' is-empty')));

    const hb = make('td', undefined, 'cell-hb');
    const hbStack = make('div', undefined, 'hb-stack');
    const hbNote = heartbeatNote(n);
    hbStack.append(badge(n.status), make('span', hbNote, 'hb-time'));
    hb.append(hbStack);

    const agent = make('td', undefined, 'cell-agent');
    const agentHead = make('div', undefined, 'agent-head');
    agentHead.append(make('i', '', 'agent-dot' + (n.connected ? '' : ' is-off')), make('span', n.connected ? '已注册' : '未注册'));
    if (n.enrollment_expires && timestamp(n.enrollment_expires) * 1000 > Date.now()) {
      const tokChip = make('span', '待接入令牌', 'agent-tok-chip');
      tokChip.title = '令牌到期：' + time(n.enrollment_expires);
      agentHead.append(tokChip);
    }
    const agentSub = make('span', '', 'agent-sub');
    patchAgentVersion(agentHead, agentSub, n);
    agent.append(agentHead, agentSub);

    const tools = make('td', undefined, 'cell-ops');
    const buttons = make('div', undefined, 'row-actions');
    const publish = control(n.published ? '下架' : '发布', 'btn small', 'publish', n.id);
    publish.disabled = !n.published && !(n.connected && n.last_seen);
    if (publish.disabled) publish.title = '收到首次心跳后发布';
    const moreBtn = make('button', undefined, 'btn small act-more-btn');
    moreBtn.type = 'button';
    moreBtn.dataset.nodeMenu = String(n.id);
    moreBtn.setAttribute('aria-haspopup', 'menu');
    moreBtn.setAttribute('aria-expanded', 'false');
    moreBtn.append(make('span', '更多'), make('i', '', 'act-more-caret'));
    if (ui.fluxEnabled && n.flux?.linked) buttons.append(control('终端', 'btn small', 'flux-console', n.id));
    buttons.append(control('编辑', 'btn small', 'edit', n.id), publish, moreBtn);
    tools.append(buttons);

    row.append(profile, grpCell, hb, agent, tools);
    frag.append(row);
  });
  body.append(frag);
}
async function loadNodes() {
  const run = ++ui.listRun;
  const data = await api('/api/admin/nodes');
  if (run !== ui.listRun) return;
  if (!Array.isArray(data.nodes)) throw new ApiError('节点清单格式有误。');
  const wasOnline = ui.fluxOnline;
  setFluxEnabled(!!data.flux_enabled);
  ui.fluxOnline = !!data.flux_online;
  ui.fluxNodes = Array.isArray(data.flux_nodes) ? data.flux_nodes : [];
  if (ui.view === 'system' && ui.fluxAlertSettings) renderFluxExclusions();
  if (ui.view.startsWith('fl-') && wasOnline !== ui.fluxOnline) showFluxView();
  if (data.node_sort) ui.nodeSort = normalizeNodeSort(data.node_sort);
  if (data.latest_agent_version !== undefined) ui.latestAgentVersion = text(data.latest_agent_version);
  ui.nodes = data.nodes.filter(n => n && integer(n.id));
  writeAdminSnap('nodes', ui.nodes);
  writeAdminSnap('nodeSort', ui.nodeSort);
  ui.origin = safeOrigin(data.public_url);
  // The first stream snapshot can arrive before the initial inventory request.
  if (!ui.loaded) {
    clearTimeout(adminRefreshTimers.get(loadNodes));
    adminRefreshTimers.delete(loadNodes);
  }
  ui.loaded = true;
  renderFilters(); overview(); renderNodes();
  if (ui.view === 'latency') { renderCnDisplayGrid(); renderIntlLatencyPanel(); }
  if (ui.view === 'targets') renderRouteCfgPanel();
  syncOpenFluxAttachDialog();
  if ($('agent-upgrade-dialog')?.open && ui.upgradeNodeIds.length) renderUpgradeDialog();
  if (ui.view === 'block') renderBlockPage();
  schedulePendingRefresh();
  scheduleFluxLandingSync();
}
const AUDIT_SECURITY_ACTIONS = new Set([
  'login', 'login_failed', 'logout', 'admin_init', 'admin_profile_update',
  'admin_password_change', 'admin_password_reset', 'admin_password_reset_cli', 'admin_sessions_revoke',
  'mcp_token_create', 'mcp_token_update', 'mcp_token_revoke', 'mcp_auth_failed', 'mcp_ssh_exec', 'mcp_ssh_blocked'
]);
const AUDIT_SYSTEM_ACTIONS = new Set([
  'alert_config_save', 'backup_config_save', 'backup_create', 'backup_delete',
  'backup_export_db', 'backup_export_config', 'mcp_tool_write'
]);
const AUDIT_WARN_ACTIONS = new Set([
  'login_failed', 'delete', 'revoke', 'node.revoke', 'node_revoke',
  'target_delete', 'backup_delete', 'unpublish', 'node.unpublish', 'node_unpublish', 'batch_unpublish',
  'mcp_token_revoke', 'mcp_auth_failed', 'mcp_ssh_blocked'
]);
const AUDIT_GOOD_ACTIONS = new Set([
  'login', 'create', 'node.create', 'node_create', 'publish', 'node.publish', 'node_publish',
  'batch_publish', 'agent_enrolled', 'enroll', 'auto_renew', 'backup_create', 'mcp_token_create'
]);
function auditCategoryOf(action) {
  const act = text(action);
  if (AUDIT_SECURITY_ACTIONS.has(act)) return 'security';
  if (AUDIT_SYSTEM_ACTIONS.has(act)) return 'system';
  if (
    act.startsWith('target_') || act.endsWith('_trigger') || act.endsWith('_config_save')
    || act.startsWith('scheduled_') || act.startsWith('task_') || act.startsWith('report_')
    || act === 'node_custom_targets' || act === 'node_overview_latency' || act === 'cn_latency_display_save' || act === 'intl_latency_config_save'
  ) return 'probe';
  return 'node';
}
function auditToneOf(action) {
  const act = text(action);
  if (AUDIT_WARN_ACTIONS.has(act)) return 'warn';
  if (AUDIT_GOOD_ACTIONS.has(act)) return 'good';
  return 'neutral';
}
function auditTargetDisplay(e) {
  const snap = text(e.target_name);
  if (integer(e.node_id)) {
    const liveNode = nodeById(e.node_id);
    if (liveNode?.name) return { label: `${liveNode.name} · #${e.node_id}`, deleted: false, rawName: liveNode.name };
    if (snap) return { label: `${snap} · #${e.node_id}`, deleted: true, rawName: snap };
    return { label: `#${e.node_id}`, deleted: true, rawName: '' };
  }
  if (snap) return { label: snap, deleted: false, rawName: snap };
  return { label: '—', deleted: false, rawName: '' };
}
function renderAudit() {
  const body = $('audit-rows');
  if (!body) return;
  body.replaceChildren();
  const q = text(ui.auditQuery).toLowerCase();
  const cat = ui.auditCategory || 'all';
  const total = ui.auditEvents.length;
  const filtered = ui.auditEvents.filter(e => {
    if (cat !== 'all' && auditCategoryOf(e.action) !== cat) return false;
    if (!q) return true;
    const actLabel = actionNames.get(e.action) || text(e.action);
    const tgt = auditTargetDisplay(e).label;
    const det = text(e.detail);
    return `${actLabel} ${text(e.action)} ${tgt} ${det}`.toLowerCase().includes(q);
  });
  const frag = document.createDocumentFragment();
  for (const e of filtered) {
    const row = make('tr');
    const actLabel = actionNames.get(e.action) || text(e.action) || '—';
    const actCell = make('td');
    actCell.append(make('span', actLabel, `audit-act-pill is-${auditToneOf(e.action)}`));
    const tgtInfo = auditTargetDisplay(e);
    const nodeCell = make('td', undefined, 'audit-target-cell');
    nodeCell.append(make('span', tgtInfo.label, tgtInfo.deleted && integer(e.node_id) ? 'audit-target-name is-deleted' : 'audit-target-name'));
    if (tgtInfo.deleted && integer(e.node_id) && e.action === 'delete') {
      nodeCell.append(' ', make('span', '已删除', 'audit-del-tag'));
    }
    if (e.action === 'delete' && integer(e.node_id)) {
      const b = make('button', '卸载命令', 'btn small');
      b.type = 'button';
      b.addEventListener('click', () => {
        try { showUninstall(e.node_id, tgtInfo.rawName); } catch (err) { report(err); }
      });
      nodeCell.append(' ', b);
    }
    const detTxt = text(e.detail);
    const detCell = make('td', detTxt || '—', detTxt ? 'audit-detail-cell' : 'audit-detail-cell is-empty');
    row.append(make('td', time(e.at), 'audit-time-cell'), actCell, nodeCell, detCell);
    frag.append(row);
  }
  body.append(frag);
  $('audit-caption').textContent = (q || cat !== 'all')
    ? `显示 ${filtered.length} / ${total} 条记录`
    : `${total} 条记录`;
  empty(
    $('audit-empty'),
    filtered.length ? '' : (total ? '没有匹配的记录。清空搜索词或把分类改回「全部分类」。' : '还没有操作记录。')
  );
}
function loadAuditView() {
  return Promise.all([loadAudit(), ...(ui.fluxEnabled ? [loadFluxAudit()] : [])]);
}
async function loadAudit() {
  const body = $('audit-rows'); const run = ++ui.auditRun;
  $('audit-caption').textContent = '正在读取记录…';
  body.replaceChildren(); empty($('audit-empty'), '');
  try {
    const data = await api('/api/admin/audit');
    if (run !== ui.auditRun) return;
    if (!Array.isArray(data.events)) throw new ApiError('操作日志格式有误。');
    ui.auditEvents = [...data.events].filter(e => e && typeof e === 'object').sort((a,b) => timestamp(b.at) - timestamp(a.at));
    renderAudit();
  } catch (err) { if (run === ui.auditRun && !err.silent) $('audit-caption').textContent = '记录没有读取成功，请点「刷新」重试。'; throw err; }
}
$('audit-search')?.addEventListener('input', e => {
  ui.auditQuery = e.target.value || '';
  renderAudit();
});
$('audit-category-filter')?.addEventListener('change', e => {
  ui.auditCategory = e.target.value || 'all';
  renderAudit();
});
let pendingConsoleFluxNodeId = null, fluxSSOPending = false, fluxSSOError = '';
function setFluxEnabled(enabled) {
  ui.fluxEnabled = enabled;
  $('flux-alert-panel').hidden = $('flux-audit-panel').hidden = !enabled;
  const group = $('nav-flux-group');
  group.hidden = $('nav-flux-label').hidden = !enabled;
  if (enabled) {
    if (!group.childElementCount) group.append($('flux-nav-buttons').content.cloneNode(true));
    return;
  }
  group.replaceChildren();
  ui.fluxOnline = null;
  ui.fluxNodes = [];
  ui.fluxAlertRun++;
  ui.fluxAuditRun++;
  ui.fluxAlertSettings = null;
  ui.fluxTelegramBound = false;
  ui.fluxAuditEntries = [];
  $('flux-audit-rows').replaceChildren();
  $('flux-alert-excluded').replaceChildren();
  $('flux-alert-settings').hidden = true;
  pendingConsoleFluxNodeId = null;
  fluxSSOError = '';
  if ($('flux-frame').hasAttribute('src')) $('flux-frame').removeAttribute('src');
}
function postFlux(message) {
  const frame = $('flux-frame');
  if (frame.hasAttribute('src')) frame.contentWindow.postMessage(message, window.location.origin);
}
function showFluxView() {
  if (!ui.view.startsWith('fl-')) return;
  const frame = $('flux-frame');
  const error = !ui.fluxEnabled ? '转发引擎桥接未启用。' : ui.fluxOnline === null ? '正在连接转发引擎…'
    : !ui.fluxOnline ? '转发引擎暂时离线，请稍后重试。' : fluxSSOError;
  $('flux-offline-text').textContent = error;
  $('flux-offline-box').hidden = !error;
  frame.hidden = !!error;
  if (error) return;
  const tab = ui.view.slice(3);
  const nodeId = tab === 'console' ? pendingConsoleFluxNodeId : null;
  if (!frame.hasAttribute('src')) {
    frame.src = '/fl/?embed=1&brand=' + encodeURIComponent('Hop · CONTROL PANEL') + '&theme=' + encodeURIComponent(PulseTheme.getTheme()) + '&tab=' + encodeURIComponent(tab) + (nodeId ? '&node=' + nodeId : '');
  } else {
    postFlux({ type: 'pulse:navigate', tab, nodeId: nodeId || undefined });
  }
}
function openFluxConsole(id) {
  if (!integer(id)) return;
  pendingConsoleFluxNodeId = id;
  setView('fl-console', true, true);
}
const FLUX_REGION_TONE = { JP: 'peach', HK: 'lilac', TW: 'sky', SG: 'sun' };

const externalTargetGeoCache = new Map();
const pendingTargetHosts = new Set();
let fluxLandingObserver = null;
let fluxLandingRaf = 0;
let fluxBundleUrl = '';
let fluxFlagChunkMapPromise = null;
const fluxFlagDataUrlCache = new Map();

function canonicalFluxHost(raw) {
  let s = text(raw).replace(/^\[|\]$/g, '').trim().replace(/\.$/, '').toLowerCase();
  if (!s) return '';
  if (s.includes(':')) {
    try {
      const u = new URL(`http://[${s}]/`);
      if (u.hostname.startsWith('[') && u.hostname.endsWith(']')) {
        return u.hostname.slice(1, -1).toLowerCase();
      }
    } catch { /* ignore non-IPv6 */ }
  }
  return s;
}
function extractFluxEndpointHost(raw) {
  const s = text(raw);
  if (!s) return '';
  const cut = s.lastIndexOf(':');
  return canonicalFluxHost(cut > 0 ? s.slice(0, cut) : s);
}
function buildPulseTargetIndex() {
  const idx = new Map();
  const fluxById = new Map((ui.fluxNodes || []).map(fn => [Number(fn.id), fn]));
  for (const n of ui.nodes || []) {
    const cc = resolveCountryCode(n);
    const nodeName = text(n.name);
    const entry = { cc, nodeName, nodeId: n.id };
    const candidates = [n.public_ipv4, n.public_ipv6, n.flux?.host, n.flux?.ipv6_entry, n.flux?.ipv6_address];
    const fn = n.flux?.id ? fluxById.get(Number(n.flux.id)) : null;
    if (fn) candidates.push(fn.host, fn.ipv6_entry, fn.ipv6_address);
    for (const cand of candidates) {
      const key = canonicalFluxHost(cand);
      if (key && !idx.has(key)) idx.set(key, entry);
    }
  }
  return idx;
}
function fallbackFlagDataUrl(cc) {
  const draw = FLAG_DRAWERS[cc];
  if (!draw) return '';
  const svg = svgEl('svg', { xmlns: 'http://www.w3.org/2000/svg', viewBox: '0 0 28 20' });
  draw(svg);
  return 'data:image/svg+xml;utf8,' + encodeURIComponent(new XMLSerializer().serializeToString(svg));
}
async function ensureFluxFlagChunkMap(frameDoc) {
  const scriptEl = frameDoc.querySelector('script[type="module"][src*="index-"]');
  const src = scriptEl?.src || '';
  if (!src) return null;
  if (fluxFlagChunkMapPromise && fluxBundleUrl === src) return fluxFlagChunkMapPromise;
  fluxBundleUrl = src;
  fluxFlagChunkMapPromise = fetch(src, { credentials: 'same-origin' })
    .then(r => (r.ok ? r.text() : ''))
    .then(js => {
      const map = new Map();
      const re = /flags\/1x1\/([a-z]{2})\.svg"[^"]*import\("\.\/([^"]+\.js)"\)/g;
      let m;
      while ((m = re.exec(js)) !== null) {
        map.set(m[1].toUpperCase(), new URL('./' + m[2], src).href);
      }
      return map;
    })
    .catch(() => null);
  return fluxFlagChunkMapPromise;
}
async function resolveFluxFlagDataUrl(frameDoc, cc) {
  const code = text(cc).toUpperCase();
  if (!code) return '';
  if (fluxFlagDataUrlCache.has(code)) return fluxFlagDataUrlCache.get(code);
  let dataUrl = '';
  const chunkMap = await ensureFluxFlagChunkMap(frameDoc);
  const chunkHref = chunkMap?.get(code);
  if (chunkHref) {
    try {
      const r = await fetch(chunkHref, { credentials: 'same-origin' });
      if (r.ok) {
        const txt = await r.text();
        const m = txt.match(/"(data:image\/svg\+xml,[^"]+)"/);
        if (m) dataUrl = m[1];
      }
    } catch { /* fallback below */ }
  }
  if (!dataUrl) dataUrl = fallbackFlagDataUrl(code);
  if (dataUrl) fluxFlagDataUrlCache.set(code, dataUrl);
  return dataUrl;
}
async function fetchExternalTargetGeos(hosts) {
  const batch = hosts.filter(h => h && !externalTargetGeoCache.has(h) && !pendingTargetHosts.has(h)).slice(0, 48);
  if (!batch.length || !ui.authenticated) return;
  batch.forEach(h => pendingTargetHosts.add(h));
  try {
    const res = await api('/api/admin/resolve-targets', { body: { hosts: batch } });
    const resolved = res?.targets || {};
    for (const h of batch) {
      const hit = resolved[h];
      externalTargetGeoCache.set(h, {
        cc: text(hit?.country_code).toUpperCase(),
        nodeName: text(hit?.node_name)
      });
    }
    scheduleFluxLandingSync();
  } catch {
    for (const h of batch) externalTargetGeoCache.set(h, { cc: '', nodeName: '' });
  } finally {
    batch.forEach(h => pendingTargetHosts.delete(h));
  }
}
function syncFluxLandingTargets() {
  fluxLandingRaf = 0;
  const frame = $('flux-frame');
  if (!frame || !frame.hasAttribute('src')) return;
  let doc;
  try { doc = frame.contentDocument; } catch { return; }
  if (!doc || !doc.head || !doc.body) return;
  const loc = doc.location;
  if (!loc || loc.href === 'about:blank' || !loc.pathname.startsWith('/fl')) return;

  if (!doc.head.querySelector('link[rel="stylesheet"][href*="/fl/pulse-embed-hook.css"]')) {
    const linkEl = doc.createElement('link');
    linkEl.rel = 'stylesheet';
    linkEl.href = '/fl/pulse-embed-hook.css';
    doc.head.appendChild(linkEl);
  }

  const targets = doc.querySelectorAll('.routes-management .management-hop-target');
  if (!targets.length) return;
  const localIdx = buildPulseTargetIndex();
  const unknownHosts = [];

  for (const box of targets) {
    const addrEl = box.querySelector('.management-hop-address strong') || box.querySelector('.management-hop-address code');
    const hostKey = extractFluxEndpointHost(addrEl?.textContent || '');
    const badgeEl = box.querySelector('.hop-region.landing');
    const labelEl = box.querySelector('.management-hop-label');
    const meta = (hostKey && (localIdx.get(hostKey) || externalTargetGeoCache.get(hostKey))) || null;

    if (hostKey && !localIdx.has(hostKey) && !externalTargetGeoCache.has(hostKey) && !pendingTargetHosts.has(hostKey)) {
      unknownHosts.push(hostKey);
    }

    if (labelEl) {
      if (meta?.nodeName) {
        if (labelEl.dataset.pulseNode !== meta.nodeName) labelEl.dataset.pulseNode = meta.nodeName;
      } else if (labelEl.dataset.pulseNode) {
        delete labelEl.dataset.pulseNode;
      }
    }

    if (!badgeEl) continue;
    const hasNativeFlag = !!badgeEl.querySelector('img.flag');
    const cc = !hasNativeFlag && meta?.cc ? meta.cc : '';
    if (!cc) {
      if (badgeEl.dataset.pulseCc) {
        delete badgeEl.dataset.pulseCc;
        delete badgeEl.dataset.pulseTone;
        badgeEl.style.removeProperty('--pulse-flag');
      }
      continue;
    }
    const tone = FLUX_REGION_TONE[cc] || 'lime';
    if (badgeEl.dataset.pulseTone !== tone) badgeEl.dataset.pulseTone = tone;
    if (badgeEl.title !== cc) badgeEl.title = cc;
    const cachedUrl = fluxFlagDataUrlCache.get(cc);
    if (cachedUrl) {
      const cssVal = `url("${cachedUrl.replace(/"/g, '%22')}")`;
      if (badgeEl.dataset.pulseCc !== cc || badgeEl.style.getPropertyValue('--pulse-flag') !== cssVal) {
        badgeEl.style.setProperty('--pulse-flag', cssVal);
        badgeEl.dataset.pulseCc = cc;
      }
    } else {
      resolveFluxFlagDataUrl(doc, cc).then(url => {
        if (!url || !badgeEl.isConnected) return;
        scheduleFluxLandingSync();
      });
    }
  }

  if (unknownHosts.length) fetchExternalTargetGeos([...new Set(unknownHosts)]);
}
function scheduleFluxLandingSync() {
  if (fluxLandingRaf) return;
  fluxLandingRaf = requestAnimationFrame(syncFluxLandingTargets);
}
function attachFluxLandingObserver() {
  if (fluxLandingObserver) {
    fluxLandingObserver.disconnect();
    fluxLandingObserver = null;
  }
  const frame = $('flux-frame');
  let doc;
  try { doc = frame?.contentDocument; } catch { return; }
  if (!doc?.documentElement) return;
  const loc = doc.location;
  if (!loc || loc.href === 'about:blank' || !loc.pathname.startsWith('/fl')) return;
  fluxLandingObserver = new MutationObserver(scheduleFluxLandingSync);
  fluxLandingObserver.observe(doc.documentElement, { childList: true, subtree: true, characterData: true });
  scheduleFluxLandingSync();
}

$('flux-frame').addEventListener('load', () => {
  if (!$('flux-frame').hasAttribute('src')) return;
  // Navigation or a theme change can arrive before the child installs its listeners.
  postFlux({ type: 'pulse:theme', theme: PulseTheme.getTheme() });
  showFluxView();
  attachFluxLandingObserver();
});
async function renewFluxSSO() {
  if (fluxSSOPending || !ui.authenticated || !ui.fluxEnabled) return;
  fluxSSOPending = true;
  try {
    const res = await api('/api/admin/flux/sso', { body: {} });
    if (!res.ok) throw new ApiError(res.error || '暂时无法登录转发引擎。');
    fluxSSOError = '';
    postFlux({ type: 'pulse:sso-ready' });
  } catch (err) {
    if (!err.silent) fluxSSOError = err.message;
  } finally {
    fluxSSOPending = false;
    if (ui.authenticated) showFluxView();
  }
}
window.addEventListener('message', e => {
  if (e.origin !== window.location.origin || e.source !== $('flux-frame').contentWindow) return;
  if (e.data?.type === 'pulse:open-nodes' && ui.authenticated && ui.fluxEnabled) setView('nodes', true, true);
  if (e.data?.type === 'pulse:flux-need-sso') renewFluxSSO();
  if (e.data?.type === 'pulse:flux-notice' && ui.authenticated && ui.fluxEnabled) {
    const msg = text(e.data.message);
    if (msg) tell(msg, e.data.level === 'error' || e.data.level === 'warn');
  }
});
$('flux-reconnect').addEventListener('click', e => busy(e.currentTarget, async () => {
  await loadNodes();
  if (ui.fluxOnline && fluxSSOError) await renewFluxSSO();
  else showFluxView();
}));
function setView(v, focus = false, push = false) {
  NodeActionMenu.close(false);
  ui.view = v;
  if (location.hash !== '#' + v) {
    try { window.history[push ? 'pushState' : 'replaceState'](null, '', '#' + v); } catch { /* ignore */ }
  }
  const newNodeBtn = $('new-node');
  if (newNodeBtn) newNodeBtn.hidden = !(v === 'overview' || v === 'nodes');
  const isFlux = v.startsWith('fl-');
  if (v !== 'fl-console') pendingConsoleFluxNodeId = null;
  $('workspace').classList.toggle('is-flux-workspace', isFlux);
  for (const view of document.querySelectorAll('#workspace > .view')) view.hidden = view.id !== (isFlux ? 'view-flux-embed' : 'view-' + v);
  for (const b of document.querySelectorAll('.navigation [data-view]')) { if (b.dataset.view === v) b.setAttribute('aria-current','page'); else b.removeAttribute('aria-current'); }
  $('side-user-card')?.classList.toggle('is-active', v === 'account');
  if (v === 'account') $('side-user-card')?.setAttribute('aria-current', 'page'); else $('side-user-card')?.removeAttribute('aria-current');
  $('page-title').textContent = pageText[v];
  if (focus) $('page-title').focus({preventScroll: true});
  if (v === 'overview') {
    renderOverviewDashboard();
    startOverviewPolling();
    return loadOverview(true);
  }
  stopOverviewPolling();
  if (isFlux) return showFluxView();
  if (v === 'nodes') renderNodes();
  if (v === 'audit') return loadAuditView();
  if (v === 'latency') { renderTargets(); return loadLatencyTargets(); }
  if (v === 'targets') return loadTargets();
  if (v === 'block') return loadBlockOverview();
  if (v === 'system') return loadSystemView();
  if (v === 'account') return loadAccount();
}
function showApp() {
  ui.authenticated = true;
  startAdminStream();
  updateAccountSidebar();
  $('boot').hidden = true; $('login-view').hidden = true; $('app-shell').hidden = false;
  tell(''); Promise.resolve(setView(viewFromHash() || 'overview')).catch(report); overview(); renderNodes();
}
window.addEventListener('popstate', () => {
  if (!ui.authenticated) return;
  const v = viewFromHash();
  if (v && (v !== ui.view || location.hash !== '#' + v)) Promise.resolve(setView(v)).catch(report);
});
function report(error) { if (!error?.silent) tell(error?.message || '出现未知错误，请刷新页面后重试。', true); }
async function busy(button, fn) {
  if (button.disabled) return;
  button.disabled = true;
  try { await fn(); } catch (error) { report(error); } finally { button.disabled = false; }
}
function editNode(n) {
  ui.editing = n.id;
  $('node-dialog-title').textContent = '编辑机器 · #' + n.id;
  const f = $('node-form'); f.reset();
  for (const k of fields) {
    const el = f.elements.namedItem(k);
    if (el) el.value = text(n[k]);
  }
  fillPriceCombo('edit', text(n.price));
  fillExpiryCombo('edit', text(n.expires_at), !!n.auto_renew, text(n.renew_cycle));
  fillTrafficCombo('edit', n.traffic_config, n.traffic_quota);
  fillTestsCombo('edit', n.tests_config);
  const detected = autoSpecs(n.hardware);
  $('auto-specs').textContent = detected ? `自动规格：${detected}。留空即可沿用自动规格。` : '尚无自动规格。可留空，等待 Agent 上报。';
  const g = n.geo;
  const gText = g ? [g.country_code, g.city || g.region || g.country].filter(Boolean).join(' · ') : '';
  $('auto-geo').textContent = gText ? `IP 自动识别：${gText}。留空自动采用，也可手动填写城市覆盖。` : '尚无 IP 地理识别。可留空等待 Agent 上报，或手动填写城市。';
  // 更多设置 opens by itself when this machine already uses one of its options.
  $('edit-more').open = !!(n.traffic_config?.limit_bytes > 0) || ALL_TEST_KEYS.some(k => n.tests_config?.[k] === false);
  fillEditFlux(n);
  empty($('node-form-error'), ''); open('node-dialog');
}
function confirmNodeAction(n, action) {
  ui.revoke = n.id; ui.confirmAction = action; empty($('confirm-error'), '');
  const deleting = action === 'delete';
  const linked = !!(deleting && n.flux?.linked);
  const canRemoteClean = linked && n.status === 'online';
  $('confirm-title').textContent = deleting ? '确认删除机器' : '确认撤销凭据';
  $('confirm-action').textContent = deleting ? '永久删除' : '撤销凭据';
  $('confirm-text').textContent = deleting
    ? `删除后无法恢复：「${n.name}」的监控历史、流量账本和延迟数据会被清除，前台立即不再显示。VPS 上的 Agent 需要另外卸载，下一步会给出命令。`
    : `撤销「${n.name}」的 Agent 凭据及待用注册令牌？机器资料和历史仍保留。该机器会立即停止上报，需用「重装 / 替换命令」重新接入。`;
  if (linked) $('confirm-text').textContent += '它的转发配置也会一起移除；如果还有转发链路或订阅在用，删除会被拦下。';
  const sshWrap = $('confirm-flux-ssh-wrap'), sshBox = $('confirm-flux-ssh');
  if (sshWrap && sshBox) {
    sshBox.checked = false;
    sshWrap.hidden = !canRemoteClean;
  }
  open('confirm-dialog');
}
function uninstallCommand(origin,id,mode){
  const args=`--${mode} --node ${id} ${quote(origin)}`;
  const run=mode==='system'?`if [ "$(id -u)" -eq 0 ]; then sh "$tmp" ${args}; else sudo sh "$tmp" ${args}; fi`:`sh "$tmp" ${args}`;
  return `(umask 077; tmp=$(mktemp) || exit; trap 'rm -f -- "$tmp"' EXIT; curl --proto '=https' -fsS ${quote(origin+'/uninstall-agent.sh')} -o "$tmp" && ${run})`;
}
function showUninstall(id,name=''){
  const origin=safeOrigin(ui.origin);
  if(!integer(id)||!origin||!origin.startsWith('https://'))throw new ApiError('读取管理站 HTTPS 地址后可生成卸载命令。');
  $('uninstall-info').textContent=`已从后台删除 ${name ? name+' · ' : ''}#${id}。VPS 上的程序仍需按下面的命令清理。`;
  for(const mode of ['system','user'])$('uninstall-'+mode).textContent=uninstallCommand(origin,id,mode);
  open('uninstall-dialog');
}
for(const mode of ['system','user'])$('copy-uninstall-'+mode).addEventListener('click',()=>copyElement($('uninstall-'+mode),$('uninstall-'+mode).textContent,'卸载命令已复制。'));
function installCommand(origin, token, reinstall = false) {
  return `curl -fsSL ${origin}/enroll.sh | sh -s -- ${origin} ${token}${reinstall ? ' --reinstall' : ''}`;
}
const enrollFluxForm = $('enroll-flux-form'), fluxAttachForm = $('flux-attach-form');
const enrollSSHForm = $('enroll-ssh-form'), attachSSHForm = $('flux-attach-ssh-form');
const editFluxFields = $('edit-flux-fields');
for (const form of [enrollFluxForm, fluxAttachForm, enrollSSHForm, attachSSHForm, editFluxFields]) {
  const editing = form === editFluxFields;
  const container = editing ? form : form.querySelector('.flux-fields');
  container.prepend($('flux-fields').content.cloneNode(true));
  if (form === enrollFluxForm || form === fluxAttachForm) continue;
  container.querySelector('[data-host-label]').textContent = 'SSH 连接地址 *';
  container.querySelector('[data-port-label]').textContent = 'SSH 端口 *';
  const f = form.elements;
  f.host.required = f.ssh_port.required = true;
  f.host.placeholder = '公网 IP 或域名';
  f.ssh_port.defaultValue = f.ssh_port.placeholder = '22';
  container.querySelector('.flux-pair').before($('flux-auth-fields').content.cloneNode(true));
  if (editing) {
    container.querySelector('[data-auth-label]').textContent = '更新认证凭据（留空保持当前免密密钥/密码不变）';
    f.auth_type.replaceChildren(option('keep', '保持现有'), option('password', '新密码'), option('key', '新私钥'));
  }
  f.password.id = form.id + '-password';
  form.querySelector('.pw-eye').dataset.togglePw = f.password.id;
  f.auth_type.addEventListener('change', () => syncFluxAuth(form));
  syncFluxAuth(form);
}
function syncFluxAuth(form) {
  const f = form.elements;
  f.password.type = 'password';
  const eye = form.querySelector('.pw-eye');
  eye.setAttribute('aria-pressed', 'false');
  eye.setAttribute('aria-label', '显示密码');
  for (const group of form.querySelectorAll('[data-auth]')) {
    const input = group.querySelector('input, textarea');
    group.hidden = group.dataset.auth !== f.auth_type.value;
    input.disabled = group.hidden;
    input.required = !group.hidden;
    input.value = '';
  }
}
function fillFluxFields(form, config = {}) {
  if (form !== editFluxFields) form.reset();
  const f = form.elements;
  const via = config.via_node_id;
  f.via_node_id.replaceChildren(option('', '直连（不使用跳板机）'),
    ...ui.fluxNodes.filter(n => n.id !== config.flux_node_id).map(n => option(n.id, `${n.name} · ${n.status || '未知'}`)));
  if (via && !ui.fluxNodes.some(n => n.id === via)) f.via_node_id.append(option(via, '当前跳板机 #' + via));
  f.via_node_id.value = via || '';
  for (const key of ['host', 'ssh_port', 'ssh_user', 'port_start', 'port_end', 'ipv6_entry']) {
    if (f[key]) f[key].value = config[key] ?? f[key].defaultValue;
  }
  f.skip_udp_probe.checked = !!config.skip_udp_probe;
  if (f.auth_type) {
    f.auth_type.value = form === editFluxFields ? 'keep' : 'password';
    syncFluxAuth(form);
  }
  const error = form.querySelector('.error-note');
  if (error) empty(error, '');
}
function readFluxFields(form) {
  const f = form.elements;
  const config = {
    host: f.host.value.trim(), ssh_port: f.ssh_port.valueAsNumber || 0, ssh_user: f.ssh_user.value.trim(),
    port_start: f.port_start.valueAsNumber, port_end: f.port_end.valueAsNumber,
    via_node_id: Number(f.via_node_id.value) || null, skip_udp_probe: f.skip_udp_probe.checked
  };
  if (config.port_start > config.port_end) throw new ApiError('端口池起始值不能大于结束值。');
  if (!form.checkValidity()) throw new ApiError('请检查连接地址、SSH 参数及端口池。');
  if (f.auth_type) {
    const auth = f.auth_type.value;
    config.auth_type = auth === 'keep' ? form.dataset.authType : auth;
    config.secret = auth === 'keep' ? '' : auth === 'key' ? f.private_key.value : f.password.value;
    if (auth !== 'keep' && !config.secret.trim()) throw new ApiError('请输入 SSH 密码或私钥。');
    if (f.ipv6_entry) config.ipv6_entry = f.ipv6_entry.value.trim();
  }
  return config;
}
function fillEditFlux(n) {
  const f = n.flux;
  const linked = !!f?.linked, available = ui.fluxEnabled && linked && !!f.host;
  $('edit-flux-section').hidden = !ui.fluxEnabled;
  $('edit-flux-linked-box').hidden = !available;
  $('edit-flux-unlinked-box').hidden = linked;
  editFluxFields.disabled = !available;
  $('edit-flux-status').textContent = available
    ? `Realm ${f.realm_version || '未知'} · 端口池 ${f.port_start}–${f.port_end}`
    : linked ? '转发引擎暂不可用，仍可编辑探针资料' : '尚未开启';
  editFluxFields.dataset.authType = f?.auth_type || 'key';
  if (available) fillFluxFields(editFluxFields, f);
}
$('node-dialog').addEventListener('close', () => {
  if (!$('node-dialog').open) syncFluxAuth(editFluxFields);
});
$('edit-flux-attach').addEventListener('click', () => {
  const n = nodeById(ui.editing);
  if (!n || n.flux?.linked) return;
  close('node-dialog');
  openFluxAttach(n);
});

let attachWatch = 0, attachRevision = 0;
function setAttachTab(mode) {
  for (const tab of document.querySelectorAll('[data-attach-tab]')) {
    const on = tab.dataset.attachTab === mode;
    tab.classList.toggle('on', on);
    tab.setAttribute('aria-selected', String(on));
    $('flux-attach-pane-' + tab.dataset.attachTab).hidden = !on;
  }
}
for (const tab of document.querySelectorAll('[data-attach-tab]')) {
  tab.addEventListener('click', () => setAttachTab(tab.dataset.attachTab));
}
function updateFluxAttachAutoBanner(state, titleTxt = '', descTxt = '') {
  const box = $('flux-attach-auto-box');
  if (!box) return;
  if (!state) {
    box.hidden = true;
    box.classList.remove('is-running', 'is-failed');
    return;
  }
  box.hidden = false;
  box.classList.toggle('is-running', state === 'running');
  box.classList.toggle('is-failed', state === 'failed');
  if ($('flux-attach-auto-title')) $('flux-attach-auto-title').textContent = titleTxt;
  if ($('flux-attach-auto-desc')) $('flux-attach-auto-desc').textContent = descTxt;
}
function syncOpenFluxAttachDialog() {
  if (!$('flux-attach-dialog')?.open) return;
  const id = Number(fluxAttachForm?.dataset.nodeId);
  if (!id) return;
  const node = nodeById(id);
  if (!node) return;
  if (node.flux?.linked) {
    close('flux-attach-dialog');
    tell(`机器「${node.name}」已开启转发，现可直接使用转发链路、代理节点与 SSH 终端。`);
    return;
  }
  const aa = node.flux?.auto_attach;
  if (aa && aa.status === 'failed') {
    updateFluxAttachAutoBanner(
      'failed',
      '自动开启转发未能完成，请使用下方单行命令或 SSH 免登激活',
      aa.detail ? `探针回报：${aa.detail}` : '目标机器环境未能自动完成转发安装，可直接复制下方命令到机器执行或切换至「SSH 免登一键激活」。'
    );
  }
}
function openFluxAttach(n) {
  $('flux-attach-title').textContent = '开启转发 · ' + n.name;
  $('flux-attach-options').open = false;
  updateFluxAttachAutoBanner('');
  fillFluxFields(fluxAttachForm);
  fillFluxFields(attachSSHForm, { host: n.public_ipv4 || n.public_ipv6 || '' });
  fluxAttachForm.dataset.nodeId = String(n.id);
  setAttachTab('command');
  open('flux-attach-dialog');
  requestAttachCommand();
}
async function requestAttachCommand() {
  const revision = ++attachRevision;
  clearTimeout(attachWatch);
  const id = Number(fluxAttachForm.dataset.nodeId);
  const active = () => revision === attachRevision && $('flux-attach-dialog').open;
  const button = fluxAttachForm.querySelector('button[type="submit"]');
  const status = $('flux-attach-status');
  const curNode = nodeById(id);
  button.disabled = $('flux-attach-copy').disabled = true;
  $('flux-attach-command').textContent = '';
  status.textContent = curNode?.status === 'online' ? '正在向在线探针自动下发转发激活任务…' : '正在生成单行命令…';
  try {
    const flux_config = readFluxFields(fluxAttachForm);
    const data = await api(`/api/admin/nodes/${id}/flux-enroll`, { body: { flux_config, auto_agent: true } });
    if (!active()) return;
    if (!text(data.command)) throw new ApiError('转发引擎未返回补装命令。');
    $('flux-attach-command').textContent = data.command;
    $('flux-attach-copy').disabled = false;
    if (data.auto_dispatched) {
      updateFluxAttachAutoBanner(
        'running',
        data.upgrading_agent ? '⚡ 正在自动升级探针并开启转发…' : '⚡ 正在通过在线探针自动开启转发…',
        data.upgrading_agent
          ? '检测到该机器探针在线，正在自动热升级探针并安装免密 SSH 公钥与 Realm 转发内核（无需手动复制下方命令），完成后将自动接入 SSH 终端并关闭此窗口。'
          : '检测到该机器探针在线，已在后台自动安装免密 SSH 公钥与 Realm 转发内核（无需手动复制下方命令），完成后将自动接入 SSH 终端并关闭此窗口。'
      );
      status.textContent = '在线探针正在自动执行激活；如需手动执行也可复制上方备用命令。';
    } else {
      updateFluxAttachAutoBanner('');
      status.textContent = '等待执行命令。开启转发后将自动关闭此窗口。';
    }
    const pollStep = data.auto_dispatched ? 1500 : 3000;
    const deadline = (timestamp(data.flux_ticket?.expires_at) || Date.now() / 1000 + 900) * 1000;
    const poll = async () => {
      if (!active()) return;
      if (Date.now() >= deadline) {
        updateFluxAttachAutoBanner('');
        status.textContent = '命令已过期，请展开下方配置刷新命令。';
        $('flux-attach-copy').disabled = true;
        return;
      }
      try {
        await loadNodes();
        if (!active()) return;
        const node = nodeById(id);
        if (node?.flux?.linked) {
          close('flux-attach-dialog');
          tell(`机器「${node.name}」已开启转发，现可直接使用转发链路、代理节点与 SSH 终端。`);
          return;
        }
      } catch (err) {
        if (active() && !err.silent) status.textContent = '暂时无法确认转发状态，正在重试…';
      }
      if (active()) attachWatch = setTimeout(poll, pollStep);
    };
    attachWatch = setTimeout(poll, pollStep);
  } catch (err) {
    if (active() && !err.silent) {
      updateFluxAttachAutoBanner('');
      status.textContent = err.message;
      $('flux-attach-options').open = true;
    }
  } finally {
    if (active()) button.disabled = false;
  }
}
fluxAttachForm.addEventListener('submit', e => {
  e.preventDefault();
  requestAttachCommand();
});
$('flux-attach-dialog').addEventListener('close', () => {
  if ($('flux-attach-dialog').open) return;
  clearTimeout(attachWatch);
  attachRevision++;
  updateFluxAttachAutoBanner('');
  $('flux-attach-command').textContent = '';
  delete fluxAttachForm.dataset.nodeId;
  syncFluxAuth(attachSSHForm);
});
$('flux-attach-copy').addEventListener('click', async e => {
  const button = e.currentTarget, cmd = $('flux-attach-command');
  await copyElement(cmd, cmd.textContent, '补装命令已复制。');
  flashCopied(button);
});

for (const form of [enrollSSHForm, attachSSHForm]) {
  form.addEventListener('submit', e => {
    e.preventDefault();
    const attach = form === attachSSHForm, dialog = form.closest('dialog');
    const button = form.querySelector('button[type="submit"]'), error = form.querySelector('.error-note');
    busy(button, async () => {
      // Ticket generation can finish during deployment. Only closing the dialog ends this interaction.
      let closed = false;
      const markClosed = () => { closed = true; };
      dialog.addEventListener('close', markClosed, { once: true });
      const label = button.textContent;
      try {
        empty(error, '');
        button.textContent = '正在连接并部署…';
        const f = form.elements;
        const body = attach ? { node_id: Number(fluxAttachForm.dataset.nodeId) } : {
          name: f.namedItem('name').value.trim(), group_name: f.group_name.value.trim(), auto_publish: f.auto_publish.checked
        };
        body.flux_config = readFluxFields(form);
        const data = await api('/api/admin/nodes/ssh-deploy', { body });
        if (!closed && dialog.open) dialog.close();
        await loadNodes();
        const message = attach ? '已开启转发。' : data.node_id ? '机器部署完成，已绑定转发。' : '已创建转发机器，等待探针注册。';
        tell(data.flux_warning || message, !!data.flux_warning);
      } catch (err) {
        if (!err.silent && !closed && dialog.open) empty(error, err.message);
        else report(err);
      } finally {
        dialog.removeEventListener('close', markClosed);
        button.textContent = label;
      }
    });
  });
}
function setEnrollTab(mode) {
  enrollTab = mode;
  $('enroll-pane-new').hidden = mode !== 'new';
  $('enroll-pane-ssh').hidden = mode !== 'ssh';
  $('enroll-pane-reinstall').hidden = mode !== 'reinstall';
  $('refresh-enrollment').hidden = mode === 'ssh';
  // The tab bar only appears when there is a second way in (SSH, with forwarding on); 重装 opens from a machine row on its own.
  $('enroll-tabs').hidden = !ui.fluxEnabled || mode === 'reinstall';
  $('enroll-flux-box').hidden = !ui.fluxEnabled;
  document.querySelectorAll('[data-enroll-tab]').forEach(btn => {
    const on = btn.dataset.enrollTab === enrollTab;
    btn.classList.toggle('on', on);
    btn.setAttribute('aria-selected', String(on));
  });
  if (mode === 'ssh') {
    $('enroll-title').textContent = 'SSH 免登直连部署';
    return;
  }
  $('enroll-title').textContent = enrollTab === 'reinstall' ? '重装 / 替换现有机器' : '一键添加机器';
  if ($('refresh-enrollment')) {
    $('refresh-enrollment').textContent = enrollTab === 'new' && enrollState.onlineReady
      ? '完成，查看节点清单 →'
      : '已执行命令，刷新列表';
  }
  if (mode === 'new' && enrollState.presetDirty) scheduleEnrollPresetSync();
}
function applyEnrollDetected(added) {
  if (!added) return false;
  enrollState.detectedName = added.name;
  if (added.last_seen !== null && added.last_seen !== undefined) {
    enrollState.onlineReady = true;
    const grp = text(added.group_name) ? ` · 分组「${added.group_name}」` : '';
    $('enroll-feedback').textContent = `节点「${added.name}」已上线${grp}${added.published ? ' · 已自动发布至前台监控' : ''}！`;
    $('enroll-live-dot')?.classList.remove('is-idle');
    $('enroll-live-dot')?.classList.add('is-done');
    if ($('refresh-enrollment')) $('refresh-enrollment').textContent = '完成，查看节点清单 →';
    return true;
  }
  enrollState.onlineReady = false;
  $('enroll-feedback').textContent = `已检测到节点「${added.name}」完成注册，正在等待首次心跳并自动归组上线（约 5～15 秒）…`;
  $('enroll-live-dot')?.classList.remove('is-done', 'is-idle');
  if ($('refresh-enrollment')) $('refresh-enrollment').textContent = '等待心跳中 · 刷新列表';
  return false;
}
function watchEnrollment(existing, expires) {
  const revision = enrollState.revision;
  enrollState.existing = new Set(existing);
  const deadline = Date.now() + Math.min(900000, Math.max(0, expires - Date.now()));
  const watch = async () => {
    if (!$('enroll-dialog').open || !ui.authenticated || Date.now() >= deadline) return;
    let delay = 3000;
    try {
      await loadNodes();
      if (!$('enroll-dialog').open || revision !== enrollState.revision) return;
      const added = ui.nodes.find(n => !enrollState.existing.has(n.id));
      if (added && enrollTab === 'new') {
        if (applyEnrollDetected(added)) return;
        delay = 2000;
      }
    } catch { /* 底部刷新按钮也可手动检查 */ }
    if (revision === enrollState.revision && $('enroll-dialog').open && ui.authenticated && Date.now() < deadline) enrollmentWatch = setTimeout(watch, delay);
  };
  enrollmentWatch = setTimeout(watch, 3000);
}
function fluxPresetSummary(f) {
  const parts = [];
  if (f) {
    if (f.host) parts.push(`入口 ${f.host}`);
    if (f.port_start !== 10000 || f.port_end !== 65535) parts.push(`NAT 端口池 ${f.port_start}–${f.port_end}`);
    if (f.ssh_port) parts.push(`SSH ${f.ssh_port}`);
    if (f.ssh_user !== 'root') parts.push(`用户 ${f.ssh_user}`);
    if (f.via_node_id) parts.push(`跳板机 #${f.via_node_id}`);
    if (f.skip_udp_probe) parts.push('跳过 UDP 检测');
  }
  return parts;
}
function formatEnrollPresetSummary(p) {
  const parts = fluxPresetSummary(p.flux_config);
  if (p.name) parts.push(`名称 ${p.name}`);
  if (p.provider) parts.push(`商家 ${p.provider}`);
  if (p.group_name) parts.push(`分组 ${p.group_name}`);
  if (p.price) parts.push(`价格 ${p.price}`);
  if (p.expires_at) {
    const expTxt = p.expires_at === 'permanent' ? '长期/永久' : p.expires_at;
    const rnMonths = RENEW_CYCLE_MONTHS[text(p.renew_cycle)] || inferPriceMonths(p.price) || 1;
    const rnSuffix = p.auto_renew && p.expires_at !== 'permanent' ? `（自动续费·${formatRenewLabel(text(p.renew_cycle), rnMonths)}）` : '';
    parts.push(`到期 ${expTxt}${rnSuffix}`);
  }
  if (p.auto_publish === false) parts.push('接入后手动发布');
  if (p.traffic_config && Number(p.traffic_config.limit_bytes) > 0) {
    const usedPart = Number(p.traffic_config.set_used_bytes) > 0 ? ` · 已用 ${fmtQuotaBytes(Number(p.traffic_config.set_used_bytes))}` : '';
    parts.push(`限流 ${fmtQuotaBytes(p.traffic_config.limit_bytes)}（${TRAFFIC_MODE_SHORT[p.traffic_config.mode] || '总和'}${usedPart}）`);
  }
  if (p.tests_config && typeof p.tests_config === 'object') {
    const enCnt = ALL_TEST_KEYS.filter(k => p.tests_config[k] !== false).length;
    if (enCnt < ALL_TEST_KEYS.length) {
      parts.push(enCnt === 0 ? '仅保持在线（零单机探针）' : `单机探针 ${enCnt}/${ALL_TEST_KEYS.length} 项`);
    }
  }
  return parts;
}
function renderEnrollPresetSummary(pending = false) {
  const box = $('enroll-preset-summary');
  if (!box) return;
  const parts = formatEnrollPresetSummary(readEnrollPreset());
  if (!parts.length) {
    box.textContent = '';
    box.hidden = true;
    box.classList.remove('is-pending');
    return;
  }
  box.hidden = false;
  box.classList.toggle('is-pending', pending);
  box.textContent = (pending ? '正在将预置资料同步到当前命令：' : '✓ 已绑定到当前命令（无需换令牌）：') + parts.join(' · ');
}
function showPresetError(err) {
  if (err.silent) return;
  const box = $('enroll-preset-summary');
  box.hidden = false;
  box.classList.add('is-pending');
  box.textContent = '预置资料尚未同步。' + err.message;
}
async function syncEnrollPreset(showToast = false) {
  clearTimeout(enrollPresetTimer);
  if (!$('enroll-dialog').open || enrollTab !== 'new' || $('regen-enrollment').disabled) return false;
  if (enrollState.presetSyncing) return enrollState.presetSyncing;
  if (!enrollState.activeToken || Date.now() >= enrollState.activeExpiresAt) {
    await enrollment();
    if (showToast) tell('已生成绑定预置资料的新命令。');
    return true;
  }
  const token = enrollState.activeToken;
  const save = async () => {
    // Serialize writes. An edit during a request needs a second pass before copying.
    do {
      enrollState.presetDirty = false;
      const preset = readEnrollPreset();
      if (!enrollState.combined && fluxPresetSummary(preset.flux_config).length) {
        throw new ApiError('当前仅有探针命令，请在转发引擎恢复后重新生成。');
      }
      const r = await api('/api/admin/enrollments/preset', { body: { token, ...preset } });
      if (token !== enrollState.activeToken) return false;
      if (r.flux_warning) throw new ApiError(r.flux_warning);
    } while (enrollState.presetDirty);
    clearTimeout(enrollPresetTimer);
    renderEnrollPresetSummary(false);
    if (showToast) tell('预置资料已绑定到上方命令，直接执行即可生效（无需重新复制）。');
    return true;
  };
  try {
    enrollState.presetSyncing = save();
    return await enrollState.presetSyncing;
  } catch (err) {
    if (token !== enrollState.activeToken) return false;
    enrollState.presetDirty = true;
    showPresetError(err);
    throw err;
  } finally {
    if (token === enrollState.activeToken) enrollState.presetSyncing = null;
  }
}
function scheduleEnrollPresetSync() {
  if (!$('enroll-dialog').open || enrollTab !== 'new') return;
  enrollState.presetDirty = true;
  clearTimeout(enrollPresetTimer);
  try {
    renderEnrollPresetSummary(true);
    if (enrollState.activeToken) enrollPresetTimer = setTimeout(() => syncEnrollPreset().catch(showPresetError), 450);
  } catch (err) {
    showPresetError(err);
  }
}
function readEnrollPreset() {
  const renew = readRenewCombo('preset');
  let trCfg = null;
  try {
    const cand = readTrafficCombo('preset');
    if (cand.limit_bytes > 0) trCfg = cand;
  } catch {
    trCfg = null;
  }
  const tsCfg = readTestsCombo('preset');
  const hasCustomTests = ALL_TEST_KEYS.some(k => tsCfg[k] === false);
  return {
    ...(ui.fluxEnabled ? { flux_config: readFluxFields(enrollFluxForm) } : {}),
    name: text($('preset-name')?.value || ''),
    provider: text($('preset-provider')?.value || ''),
    price: readPriceCombo('preset'),
    expires_at: readExpiryCombo('preset'),
    auto_renew: renew.auto_renew,
    renew_cycle: renew.renew_cycle,
    group_name: text($('preset-group')?.value || ''),
    auto_publish: $('preset-auto-publish') ? !!$('preset-auto-publish').checked : true,
    traffic_config: trCfg,
    tests_config: hasCustomTests ? tsCfg : null
  };
}
async function enrollment(n = null) {
  if (n && !$('enroll-dialog').open) resetEnrollForms();
  if (!n && ui.fluxEnabled && !enrollFluxForm.checkValidity()) {
    $('enroll-flux-box').open = true;
    enrollFluxForm.reportValidity();
    throw new ApiError('请检查转发连接与端口池。');
  }
  const payload = n ? {} : readEnrollPreset();
  const revision = ++enrollState.revision;
  const r = await api(n ? `/api/admin/nodes/${n.id}/enrollment` : '/api/admin/enrollments', { body: payload });
  if (revision !== enrollState.revision) return;
  const origin = safeOrigin(r.public_url);
  if (!origin || typeof r.token !== 'string' || !/^[A-Za-z0-9_-]{43}$/.test(r.token))
    throw new ApiError('注册信息无效；管理站地址配置异常。');
  const at = Math.min(timestamp(r.expires_at), timestamp(r.flux_ticket?.expires_at) || Infinity) * 1000;
  if (!Number.isFinite(at) || at <= Date.now()) throw new ApiError('接入令牌已过期，请重新生成。');
  const dirty = enrollState.presetDirty;
  eraseRegistration();
  if (n) {
    setEnrollTab('reinstall');
    $('enroll-title').textContent = `重装「${n.name}」`;
    const picker = $('enroll-node-select');
    if (picker && [...picker.options].some(o => o.value === String(n.id))) picker.value = String(n.id);
    $('generate-enrollment').disabled = !picker?.value;
    $('reinstall-command').textContent = r.combined_command || installCommand(origin, r.token, true);
    $('reinstall-warning').textContent = `命令仅可使用一次，有效期至 ${time(at)}。` + (r.flux_warning
      ? '这次只重装探针：' + r.flux_warning
      : '在原 VPS 执行后，资料、分组和历史数据都会保留。');
    $('copy-reinstall').disabled = false;
    $('reinstall-result').hidden = false;
    $('legacy-token').hidden = false;
    $('enroll-token').value = r.token;
    $('legacy-command').textContent = ['umask 077', 'mkdir -p "$HOME/.pulse"', `cd "$HOME/.pulse" && curl -fsS ${quote(origin + '/agent.py')} -o agent.py &&`, `  python3 agent.py enroll --url ${quote(origin)} --state agent.json &&`, '  python3 agent.py run --state agent.json --once'].join('\n');
    n.enrollment_expires = r.expires_at;
    renderNodes();
  } else {
    enrollState.activeToken = r.token;
    enrollState.activeExpiresAt = at;
    enrollState.combined = !!r.combined_command;
    enrollState.presetDirty = dirty;
    setEnrollTab(enrollTab);
    $('install-command').textContent = r.combined_command || installCommand(origin, r.token, false);
    if (!dirty) renderEnrollPresetSummary(false);
    $('enroll-feedback').textContent = '等待 VPS 执行上方单行命令，注册并收到首次心跳后将自动上线监控…';
    $('enroll-warning').textContent = `命令仅可使用一次，有效期至 ${time(at)}。` + (r.flux_warning ? '当前仅签发探针命令：' + r.flux_warning : '');
    $('copy-command').disabled = false;
    watchEnrollment(new Set(ui.nodes.map(item => item.id)), at);
  }
  open('enroll-dialog');
  enrollmentExpiry = setTimeout(() => {
    if (n) {
      $('copy-reinstall').disabled = true;
      $('reinstall-warning').textContent = '命令已过期，请点「生成重装命令」重新生成。';
      return;
    }
    $('copy-command').disabled = true;
    $('enroll-live-dot')?.classList.add('is-idle');
    $('enroll-feedback').textContent = '命令已过期，请点「重新生成」获取新命令。';
    $('enroll-warning').textContent = '';
  }, Math.min(Math.max(0, at - Date.now()), 900000));
}
function sampleUsage(m){
  const ratio=(used,total,unit)=>Number.isFinite(used)&&Number.isFinite(total)&&total>0?`${(used/unit).toFixed(1)} / ${(total/unit).toFixed(1)} GiB`:'—';
  const cpu=Number.isFinite(m?.cpu_percent)?`${m.cpu_percent.toFixed(1)}%`:'—';
  const extra=[Number.isFinite(m?.cpu_steal_percent)?`steal ${m.cpu_steal_percent.toFixed(1)}%`:'',Number.isFinite(m?.cpu_iowait_percent)?`iowait ${m.cpu_iowait_percent.toFixed(1)}%`:''].filter(Boolean).join(' / ');
  return [extra?`${cpu} (${extra})`:cpu,ratio(m?.memory_used_bytes,m?.memory_total_bytes,2**30),ratio(m?.root_disk_used_bytes,m?.root_disk_total_bytes,2**30)].join(' · ');
}
function sampleNetwork(m){ return [m?.rx_bytes_per_second,m?.tx_bytes_per_second].map(v=>Number.isFinite(v)?`${(v/1024).toFixed(1)} KiB/s`:'—').join(' / '); }
function probeLabel(p){return p?.status==='ok'?`${p.rtt_ms.toFixed(1)} ms`:p?.status==='failed'?'连接失败':'未采集';}
async function openHeartbeatHistory(n) {
  const run = ++ui.historyRun;
  $('history-title').textContent = `${n.name} · 心跳详情`;
  $('history-info').textContent = `最近上报 ${time(n.last_seen)} · 当前运行时长 ${duration(n.uptime_seconds)} · IPv6 ${ipv6(n.ipv6_configured)}`;
  $('history-metrics').textContent = n.metrics ? `CPU / 内存 / 根磁盘：${sampleUsage(n.metrics)}；接收 / 发送：${sampleNetwork(n.metrics)}。采集于 ${time(n.metrics_at)}${n.status==='online'?'':'（最后读数）'}` : '资源指标未采集。';
  $('history-probe').textContent = n.management_probe ? `VPS → 管理站（TCP）：IPv4 ${probeLabel(n.management_probe.ipv4)} · IPv6 ${probeLabel(n.management_probe.ipv6)} · ${time(n.management_probe_at)}` : 'VPS → 管理站（TCP）：未采集。';
  const root = $('history-body'); root.replaceChildren();
  $('history-status').textContent = '正在读取心跳…'; open('history-dialog');
  try {
    const data = await api(`/api/admin/nodes/${n.id}/history`);
    if (run !== ui.historyRun || !$('history-dialog').open) return;
    if (!Array.isArray(data.samples)) throw new ApiError('心跳历史格式有误。');
    const samples = [...data.samples].filter(s => s && typeof s === 'object').sort((a,b) => timestamp(b.seen_at) - timestamp(a.seen_at)).slice(0,120);
    const frag = document.createDocumentFragment();
    for (const s of samples) { const row = make('tr'); row.append(make('td',time(s.seen_at)), make('td',duration(s.uptime_seconds)), make('td',ipv6(s.ipv6_configured)), make('td',sampleUsage(s.metrics)), make('td',sampleNetwork(s.metrics))); frag.append(row); }
    root.append(frag); $('history-status').textContent = samples.length ? `${samples.length} 条` : '这台机器还没有上报心跳，Agent 接入后几秒内出现。';
  } catch (e) { if (run === ui.historyRun && !e.silent && $('history-dialog').open) $('history-status').textContent = e.message; }
}
async function copyElement(e, value, result) {
  try { await navigator.clipboard.writeText(value); tell(result); }
  catch {
    if (e instanceof HTMLInputElement) { e.focus(); e.select(); }
    else { const sel = getSelection(), range = document.createRange(); range.selectNodeContents(e); sel.removeAllRanges(); sel.addRange(range); }
    tell('内容已选中，可按 Ctrl+C 或 ⌘C 复制。');
  }
}

$('login-form').addEventListener('submit', e => {
  e.preventDefault();
  const b = e.submitter || $('login-form').querySelector('button[type="submit"]');
  busy(b, async () => {
    const errEl = $('login-error');
    const setErr = msg => { if (!errEl) return; errEl.textContent = msg; errEl.hidden = !msg; };
    setErr('');
    const username = ($('login-username')?.value || '').trim();
    const password = $('login-password')?.value || '';
    if (!username) { setErr('请输入管理员账号。'); $('login-username')?.focus(); return; }
    if (!password) { setErr('请输入登录密码。'); $('login-password')?.focus(); return; }
    try {
      const res = await api('/api/admin/session', {body:{username, password}, login:true});
      if ($('login-password')) $('login-password').value = '';
      if (res?.account) ui.account = res.account;
      setFluxEnabled(!!res.flux_enabled);
      showApp();
      await Promise.all([loadNodes(), loadOverview(true), loadLatencyTargets().catch(() => {})]);
    } catch (err) {
      if ($('login-password')) { $('login-password').value = ''; $('login-password').focus(); }
      if (!err?.silent) setErr(err?.message || '登录未完成，请重试。');
    }
  });
});
$('open-forgot-dialog')?.addEventListener('click', () => open('forgot-dialog'));
$('copy-forgot-cmd')?.addEventListener('click', () => copyElement($('forgot-cmd-text'), $('forgot-cmd-text').textContent, '重置密码命令已复制。'));
$('side-user-card')?.addEventListener('click', () => setView('account', true));
$('logout').addEventListener('click', e => busy(e.currentTarget, async () => { await api('/api/admin/session/logout', {body:{}}); window.location.assign('/'); }));
$('refresh').addEventListener('click', e => busy(e.currentTarget, async () => {
  if (ui.view === 'audit') await loadAuditView();
  else if (ui.view === 'latency') await loadLatencyTargets();
  else if (ui.view === 'targets') await loadTargets();
  else if (ui.view === 'block') await Promise.all([loadNodes(), loadBlockOverview()]);
  else if (ui.view === 'system') await loadSystemView();
  else if (ui.view === 'account') await loadAccount();
  else if (ui.view === 'overview') await Promise.all([loadNodes(), loadOverview()]);
  else await loadNodes();
  tell('已刷新。');
}));
$('ov-traffic-expand')?.addEventListener('click', () => openTrafficLedger('all'));
$('ledger-node-search')?.addEventListener('input', e => {
  ui.ledgerQuery = e.target.value || '';
  renderTrafficLedger();
});
function resetEnrollForms() {
  for (const id of ['preset-name', 'preset-provider', 'preset-group']) { const el = $(id); if (el) el.value = ''; }
  fillPriceCombo('preset', '');
  fillExpiryCombo('preset', '', false, '');
  fillTrafficCombo('preset', null);
  fillTestsCombo('preset', null);
  if ($('preset-auto-publish')) $('preset-auto-publish').checked = true;
  if ($('enroll-preset-box')) $('enroll-preset-box').open = false;
  eraseRegistration();
  fillFluxFields(enrollFluxForm);
  fillFluxFields(enrollSSHForm);
  $('enroll-flux-box').open = false;
}
$('new-node').addEventListener('click', e => busy(e.currentTarget, () => {
  resetEnrollForms();
  setEnrollTab('new');
  open('enroll-dialog');
  return generateNewCommand();
}));
async function generateNewCommand() {
  const button = $('regen-enrollment');
  if (button.disabled) return;
  eraseRegistration();
  button.disabled = true;
  $('enroll-feedback').textContent = '正在生成接入命令…';
  try {
    await enrollment();
  } catch (err) {
    if (!err.silent) $('enroll-feedback').textContent = err.message;
  } finally {
    button.disabled = false;
  }
}
$('regen-enrollment').addEventListener('click', generateNewCommand);
enrollFluxForm.addEventListener('input', scheduleEnrollPresetSync);
enrollFluxForm.addEventListener('change', scheduleEnrollPresetSync);
enrollFluxForm.addEventListener('submit', e => {
  e.preventDefault();
  syncEnrollPreset(true).catch(showPresetError);
});
$('enroll-nat-preset').addEventListener('click', () => {
  enrollFluxForm.elements.skip_udp_probe.checked = true;
  applyTestsPreset('preset', 'nat');
  scheduleEnrollPresetSync();
});
$('apply-preset').addEventListener('click', e => busy(e.currentTarget, async () => {
  await syncEnrollPreset(true);
}));
$('enroll-preset-box')?.addEventListener('input', scheduleEnrollPresetSync);
$('enroll-preset-box')?.addEventListener('change', scheduleEnrollPresetSync);
$('enroll-preset-box')?.addEventListener('click', e => {
  if (e.target.closest('[data-expiry-bump]')) queueMicrotask(scheduleEnrollPresetSync);
});
$('refresh-enrollment').addEventListener('click', e => busy(e.currentTarget, async () => {
  if (enrollTab === 'new' && enrollState.onlineReady) {
    close('enroll-dialog');
    setView('nodes');
    await loadNodes();
    tell(enrollState.detectedName ? `节点「${enrollState.detectedName}」已在线并开始监控。` : '节点清单已更新。');
    return;
  }
  await loadNodes();
  if (!$('enroll-dialog').open) return;
  if (enrollTab === 'reinstall') {
    close('enroll-dialog');
    setView('nodes');
    tell('已刷新节点清单。');
    return;
  }
  const added = ui.nodes.find(n => !enrollState.existing.has(n.id));
  if (added) {
    const isOnline = applyEnrollDetected(added);
    if (isOnline) {
      close('enroll-dialog');
      setView('nodes');
      const grp = text(added.group_name) ? `（分组：${added.group_name}）` : '';
      tell(`节点「${added.name}」已上线${grp}${added.published ? '，已自动发布到前台监控' : ''}！`);
    } else {
      tell(`已检测到「${added.name}」注册成功，正在等待首次心跳（约 5～15 秒）…`);
    }
  } else {
    $('enroll-feedback').textContent = `暂未检测到新机器注册（当前共 ${ui.nodes.length} 台），请确认已在 VPS 执行上方命令，页面仍在自动检测中…`;
  }
}));
$('node-form').addEventListener('submit', e => {
  e.preventDefault();
  const button = $('save-node'); if (button.disabled) return;
  button.disabled = true; empty($('node-form-error'), '');
  const id = ui.editing;
  (async () => {
    const form = new FormData(e.target);
    const body = Object.fromEntries(fields.map(k => [k,text(form.get(k))]));
    body.price = readPriceCombo('edit');
    body.expires_at = readExpiryCombo('edit');
    Object.assign(body, readRenewCombo('edit'));
    body.traffic_config = readTrafficCombo('edit');
    body.tests_config = readTestsCombo('edit');
    if (!editFluxFields.disabled) body.flux_config = readFluxFields(editFluxFields);
    if (!body.name) throw new ApiError('名称为必填项。');
    if (!integer(id)) throw new ApiError('未选中要编辑的节点。');
    const result = await api(`/api/admin/nodes/${id}/edit`,{body});
    close('node-dialog'); setView('nodes'); await loadNodes();
    tell(result.flux_warning ? '节点资料已保存，转发配置未同步：' + result.flux_warning : '节点资料已保存。', !!result.flux_warning);
  })().catch(err => { if (!err.silent) { if ($('node-dialog').open) empty($('node-form-error'),err.message); else report(err); } }).finally(() => { button.disabled = false; });
});
$('confirm-action').addEventListener('click', e => {
  const b = e.currentTarget, id = ui.revoke; if (b.disabled || id === null) return;
  b.disabled = true; empty($('confirm-error'), '');
  const action = ui.confirmAction === 'delete' ? 'delete' : 'revoke';
  const node = nodeById(id), name = node?.name;
  const delBody = { confirm: true };
  if (action === 'delete' && node?.flux?.linked) {
    const wantRemoteSsh = !!(node.status === 'online' && $('confirm-flux-ssh') && !$('confirm-flux-ssh-wrap')?.hidden && $('confirm-flux-ssh').checked);
    delBody.force_flux = !wantRemoteSsh;
  }
  api(`/api/admin/nodes/${id}/${action}`,{body:action==='delete'?delBody:{}}).then(async () => { close('confirm-dialog'); eraseRegistration(); if(action==='delete'){try{showUninstall(id,name);}catch(err){report(err);}} await loadNodes(); if(action!=='delete')tell('节点凭据已撤销。'); }).catch(err => { if (!err.silent) { if ($('confirm-dialog').open) empty($('confirm-error'),err.message); else report(err); } }).finally(() => { b.disabled = false; });
});
$('enroll-dialog').addEventListener('close', () => {
  if (!$('enroll-dialog').open) {
    eraseRegistration();
    syncFluxAuth(enrollSSHForm);
    schedulePendingRefresh();
  }
});
$('history-dialog').addEventListener('close',() => { if (!$('history-dialog').open) ui.historyRun++; });
function flashCopied(btn, idleText = '复制命令') {
  if (!btn) return;
  btn.textContent = '✓ 已复制';
  btn.classList.add('copied');
  setTimeout(() => { btn.textContent = idleText; btn.classList.remove('copied'); }, 1800);
}
$('copy-token').addEventListener('click', () => copyElement($('enroll-token'), $('enroll-token').value, '令牌已复制。'));
$('copy-command').addEventListener('click', async () => {
  const btn = $('copy-command');
  try {
    if (enrollState.presetSyncing && !(await enrollState.presetSyncing)) return;
    if (enrollState.presetDirty && !(await syncEnrollPreset(false))) return;
    if (!$('enroll-dialog').open || enrollTab !== 'new' || btn.disabled) return;
  } catch (err) {
    report(err);
    return;
  }
  await copyElement($('install-command'), $('install-command').textContent, '一键接入命令已复制。');
  flashCopied(btn);
});
$('copy-reinstall').addEventListener('click', async () => {
  await copyElement($('reinstall-command'), $('reinstall-command').textContent, '重装命令已复制。');
  flashCopied($('copy-reinstall'));
});
document.querySelectorAll('[data-enroll-tab]').forEach(btn => btn.addEventListener('click', () => {
  const mode = btn.dataset.enrollTab;
  setEnrollTab(mode);
  if (mode === 'new' && !$('install-command').textContent) generateNewCommand();
}));
/* 默认只展开自定义延迟任务、全国三网延迟与告警通知，其余面板按本机偏好恢复。 */
const panelCollapseDefaults = { custom_latency: false, cn_display: false, intl_targets: false, ipq: true, speed: true, route: true, sys_alert: false, flux_alert: true, flux_audit: true, sys_backup: true, sys_brand: true, acc_mcp: true };
let panelCollapseState = { ...panelCollapseDefaults };
try {
  const saved = JSON.parse(localStorage.getItem('pulse.admin.collapsed') || 'null');
  if (saved && typeof saved === 'object') {
    for (const k of Object.keys(panelCollapseDefaults)) {
      if (typeof saved[k] === 'boolean') panelCollapseState[k] = saved[k];
    }
  }
} catch {}
function applyPanelCollapse(key) {
  const sec = document.querySelector(`[data-collapse-panel="${key}"]`);
  const body = $('panel-body-' + key);
  const btn = sec?.querySelector(`.panel-toggle-btn[data-panel-toggle="${key}"]`);
  if (!sec || !body) return;
  const collapsed = !!panelCollapseState[key];
  sec.classList.toggle('is-collapsed', collapsed);
  body.hidden = collapsed;
  if (btn) {
    btn.setAttribute('aria-expanded', String(!collapsed));
    const sp = btn.querySelector('span');
    if (sp) sp.textContent = collapsed ? '展开' : '收起';
  }
}
for (const k of Object.keys(panelCollapseDefaults)) applyPanelCollapse(k);
document.addEventListener('click', e => {
  const tog = e.target.closest('[data-panel-toggle]');
  if (!tog) return;
  const key = tog.dataset.panelToggle;
  if (!Object.prototype.hasOwnProperty.call(panelCollapseDefaults, key)) return;
  panelCollapseState[key] = !panelCollapseState[key];
  applyPanelCollapse(key);
  try { localStorage.setItem('pulse.admin.collapsed', JSON.stringify(panelCollapseState)); } catch {}
});
$('node-search').addEventListener('input',renderNodes);
for (const id of ['group-filter','publication-filter']) $(id).addEventListener('change',renderNodes);
$('enroll-node-select').addEventListener('change', e => { $('generate-enrollment').disabled = !e.target.value; });
$('generate-enrollment').addEventListener('click', e => { const n = nodeById(Number($('enroll-node-select').value)); if (n) busy(e.currentTarget, () => enrollment(n)); });
function fluxActionSummary(action, result) {
  if (action === 'flux-probe') {
    const { facts, udp } = result;
    const platform = [text(facts?.OSID), text(facts?.Arch)].filter(Boolean).join('/');
    const version = text(facts?.RealmVersion);
    const status = udp?.Supported === true ? 'UDP 通' : udp?.Supported === false ? 'UDP 不通' : 'UDP 未知/跳过';
    return [platform, version && 'Realm ' + version, status].filter(Boolean).join(' · ');
  }
  const version = text(result.realm?.realm_version);
  const connected = result.agent?.connected;
  const agent = connected === true ? '审计 Agent 已连接' : connected === false ? '审计 Agent 未连接' : '';
  return [version && 'Realm ' + version, agent].filter(Boolean).join(' · ') || text(result.message);
}
function runNodeAction(action, n, triggerBtn) {
  switch (action) {
    case 'flux-console': openFluxConsole(n.flux?.flux_node_id); break;
    case 'flux-attach': openFluxAttach(n); break;
    case 'flux-probe':
    case 'flux-repair':
      busy(triggerBtn, async () => {
        const label = action === 'flux-probe' ? '转发连通性探测' : '转发组件修复';
        tell(`「${n.name}」正在进行${label}…`);
        const result = await api(`/api/admin/nodes/${n.id}/${action}`, { body: {} });
        await loadNodes();
        const warning = result.flux_warning || result.warning || result.error || result.realm?.error || result.agent?.error
          || (result.ok === false ? text(result.message) || '请检查转发引擎状态。' : '');
        tell(`「${n.name}」${label}${warning ? '未完成。' + warning : '完成。' + fluxActionSummary(action, result)}`, !!warning);
      });
      break;
    case 'history': openHeartbeatHistory(n); break;
    case 'report': showReport(n); break;
    case 'speedtest': busy(triggerBtn, async () => { await api(`/api/admin/nodes/${n.id}/speedtest/trigger`,{body:{}}); tell('已下发单线程测速指令，Agent 将在 5 秒内按当前测速配置启动回程与去程测速。'); }); break;
    case 'ipquality': busy(triggerBtn, async () => { await api(`/api/admin/nodes/${n.id}/ipquality/trigger`,{body:{}}); tell('已下发 IP 质量检测指令，Agent 将在 5 秒内自动执行双栈检测并同步至前台。'); }); break;
    case 'benchmark': busy(triggerBtn, async () => { await api(`/api/admin/nodes/${n.id}/benchmark/trigger`,{body:{include_geekbench:true}}); tell('已下发硬件基准测试指令，Agent 将在 5 秒内执行 Sysbench / 内存 / 磁盘（及已安装的 Geekbench）并同步到性能页。'); }); break;
    case 'bgp': busy(triggerBtn, async () => { await api(`/api/admin/nodes/${n.id}/bgp/trigger`,{body:{}}); tell('已下发 BGP 自动刷新指令，Agent 将在 5 秒内自动检测本机双栈 BGP 路由拓扑与 RPKI 状态（不泄露主机 IP）。'); }); break;
    case 'block': busy(triggerBtn, () => triggerBlockNodes([n.id], triggerBtn, `「${n.name}」`)); break;
    case 'route': openTaskRunDialog('route', { preselectNodeId: n.id, mode: 'now' }); break;
    case 'schedule_task': openTaskRunDialog('speedtest', { preselectNodeId: n.id, mode: 'schedule' }); break;
    case 'edit': editNode(n); break;
    case 'upgrade': openUpgradeDialog([n.id]); break;
    case 'revoke': case 'delete': confirmNodeAction(n, action); break;
    case 'enrollment': busy(triggerBtn, () => enrollment(n)); break;
    case 'publish': busy(triggerBtn, async () => {
      const published = !n.published;
      await api(`/api/admin/nodes/${n.id}/publish`,{body:{published}});
      await loadNodes();
      if (published) tell('节点已发布。');
      else tellUnpublished([n.id]);
    }); break;
  }
}
// 下架 is reversible, so it runs at once and the notice offers to put the same machines back.
function tellUnpublished(ids) {
  tell(`已下架 ${ids.length} 台`, false, { label: '撤销', onClick: () => {
    api('/api/admin/nodes/batch', { body: { node_ids: ids, action: 'publish' } })
      .then(async () => { await loadNodes(); tell(`已恢复发布 ${ids.length} 台。`); })
      .catch(report);
  } });
}

const NodeActionMenu = (() => {
  let active = null;
  function closeMenu(restoreFocus = false) {
    if (!active) return;
    const cur = active;
    active = null;
    cur.btn.classList.remove('is-open');
    cur.btn.setAttribute('aria-expanded', 'false');
    cur.pop.remove();
    if (restoreFocus && cur.btn.isConnected && !cur.btn.disabled) cur.btn.focus();
  }
  function position() {
    if (!active) return;
    const { btn, pop } = active;
    const rect = btn.getBoundingClientRect();
    if (rect.width === 0 && rect.height === 0) { closeMenu(false); return; }
    const vw = window.innerWidth, vh = window.innerHeight;
    pop.classList.remove('is-up');
    const pr = pop.getBoundingClientRect();
    const spaceBelow = vh - rect.bottom - 10;
    const spaceAbove = rect.top - 10;
    const openUp = spaceBelow < pr.height && spaceAbove > spaceBelow;
    const top = openUp
      ? Math.max(8, rect.top - pr.height - 6)
      : Math.max(8, Math.min(vh - pr.height - 8, rect.bottom + 6));
    let left = rect.right - pr.width;
    if (left < 8) left = Math.max(8, Math.min(rect.left, vw - pr.width - 8));
    if (left + pr.width > vw - 8) left = Math.max(8, vw - pr.width - 8);
    pop.classList.toggle('is-up', openUp);
    positionAdminElement(pop, { top: Math.round(top) + 'px', left: Math.round(left) + 'px' });
  }
  function openMenu(btn, n) {
    if (active && active.btn === btn) { closeMenu(false); return; }
    closeMenu(false);
    if (window.PulseSelect) window.PulseSelect.close();
    const pop = make('div', undefined, 'act-menu-pop');
    pop.setAttribute('role', 'menu');
    pop.dataset.nodeMenuPop = String(n.id);
    const sections = [
      {
        label: '立即探测',
        items: [
          { action: 'speedtest', text: '单线程测速', disabled: !n.connected, title: '接入 Agent 后可触发单线程测速' },
          { action: 'route', text: '路由追踪', disabled: !n.connected, title: '接入 Agent 后可触发国内三网回程与去程路由追踪' },
          { action: 'ipquality', text: 'IP 质量检测', disabled: !n.connected, title: '接入 Agent 后可触发 IP 质量双栈检测' },
          { action: 'block', text: 'IP 封锁检测', disabled: !n.connected, title: '接入 Agent 后可触发国内三网 ICMP + TCP 封锁检测' },
          { action: 'benchmark', text: '硬件基准跑分', disabled: !n.connected, title: '接入 Agent 后可触发硬件基准测试' },
          { action: 'bgp', text: '刷新 BGP 拓扑', disabled: !n.connected, title: '接入 Agent 后可自动刷新双栈 BGP 与 RPKI' },
          { action: 'schedule_task', text: '定时预约测试', disabled: !n.connected, title: '接入 Agent 后可为该机器预约指定时间点测试' }
        ]
      },
      {
        label: '维护与详情',
        items: [
          ...(ui.fluxEnabled && n.flux?.linked ? [
            { action: 'flux-probe', text: '探测转发连通性' },
            { action: 'flux-repair', text: '修复转发组件' }
          ] : []),
          { action: 'history', text: '心跳详情' },
          { action: 'report', text: '观测导入' },
          { action: 'upgrade', text: '升级 Agent', disabled: !n.connected, title: '接入 Agent 后可生成原地升级指令' },
          { action: 'enrollment', text: '重装 / 替换命令' }
        ]
      },
      {
        sep: true,
        items: [
          { action: 'revoke', text: '撤销 Agent 凭据', danger: true, disabled: !n.connected && !n.enrollment_expires },
          { action: 'delete', text: '删除机器', danger: true }
        ]
      }
    ];
    for (const sec of sections) {
      if (sec.sep) pop.append(make('div', '', 'act-menu-sep'));
      if (sec.label) pop.append(make('div', sec.label, 'act-menu-label'));
      for (const it of sec.items) {
        const b = make('button', undefined, 'act-menu-item' + (it.danger ? ' is-danger' : ''));
        b.type = 'button';
        b.setAttribute('role', 'menuitem');
        b.dataset.nodeAction = it.action;
        b.dataset.nodeId = String(n.id);
        b.disabled = !!it.disabled;
        if (b.disabled && it.title) b.title = it.title;
        b.append(make('span', it.text));
        b.addEventListener('click', ev => {
          ev.preventDefault();
          ev.stopPropagation();
          if (b.disabled) return;
          const latest = nodeById(n.id);
          closeMenu(false);
          if (latest) runNodeAction(it.action, latest, btn);
        });
        pop.append(b);
      }
    }
    document.body.append(pop);
    btn.classList.add('is-open');
    btn.setAttribute('aria-expanded', 'true');
    active = { btn, pop, nodeId: n.id };
    position();
  }
  document.addEventListener('pointerdown', ev => {
    if (!active) return;
    if (active.btn.contains(ev.target) || active.pop.contains(ev.target)) return;
    closeMenu(false);
  });
  window.addEventListener('keydown', ev => {
    if (!active) return;
    if (ev.key === 'Escape') {
      ev.preventDefault();
      ev.stopImmediatePropagation();
      closeMenu(true);
    } else if (ev.key === 'Tab') {
      closeMenu(false);
    }
  }, true);
  window.addEventListener('resize', () => position());
  window.addEventListener('scroll', ev => {
    if (!active) return;
    if (ev.target && active.pop.contains(ev.target)) return;
    closeMenu(false);
  }, true);
  return { open: openMenu, close: closeMenu };
})();

document.addEventListener('click', e => {
  const t = e.target.closest('button'); if (!t || t.disabled) return;
  if (t.dataset.close) { close(t.dataset.close); return; }
  if (!ui.authenticated) return;
  if (Object.prototype.hasOwnProperty.call(pageText,t.dataset.view)) { Promise.resolve(setView(t.dataset.view,true,true)).catch(report); return; }
  if (t.dataset.ovGroup) {
    ui.ovGroup = t.dataset.ovGroup;
    renderOverviewDashboard();
    return;
  }
  if (t.dataset.ovLoadMode) {
    ui.ovLoadMode = t.dataset.ovLoadMode;
    renderOverviewLoadChart(overviewFilteredNodes());
    return;
  }
  if (t.dataset.ovTrafficWin) {
    ui.ovTrafficWin = t.dataset.ovTrafficWin;
    ui.ovTrafficManual = true;
    renderOverviewTrafficRank(overviewFilteredNodes());
    return;
  }
  if (t.dataset.ledgerDays) {
    ui.ledgerDays = Number(t.dataset.ledgerDays) || 90;
    renderTrafficLedger();
    loadTrafficLedger().catch(report);
    return;
  }
  if (t.dataset.ledgerSort) {
    ui.ledgerSort = t.dataset.ledgerSort;
    renderTrafficLedger();
    return;
  }
  if (t.dataset.openStatus) {
    $('node-search').value=''; $('group-filter').value='all'; $('publication-filter').value='all'; ui.nodeStatus=t.dataset.openStatus;
    if (ui.view !== 'nodes') setView('nodes', true);
    renderNodes();
    return;
  }
  if (t.dataset.nodeMenu) {
    const n = nodeById(Number(t.dataset.nodeMenu));
    if (n) NodeActionMenu.open(t, n);
    return;
  }
  if (t.dataset.nodePick) {
    const pid = Number(t.dataset.nodePick);
    if (integer(pid)) {
      if (ui.selectedNodes.has(pid)) ui.selectedNodes.delete(pid);
      else ui.selectedNodes.add(pid);
      renderNodes();
    }
    return;
  }
  if (t.dataset.nodeUpgrade) {
    const uid = Number(t.dataset.nodeUpgrade);
    if (integer(uid)) openUpgradeDialog([uid]);
    return;
  }
  const n = nodeById(Number(t.dataset.nodeId)); if (!n) return;
  runNodeAction(t.dataset.nodeAction, n, t);
});
(async () => {
  try {
    const data = await api('/api/admin/session', {sessionCheck:true});
    if (data.ok !== true) { showLogin(); return; }
    if (data.account) ui.account = data.account;
    setFluxEnabled(!!data.flux_enabled);
    hydrateFromSnap();
    showApp(); await loadNodes();
  } catch (err) { if (!err.silent) { if (ui.authenticated) report(err); else showLogin(err.message); } }
})();
document.addEventListener('visibilitychange', () => {
  clearTimeout(adminHideTimer);
  updateStreamIndicator();
  if (!ui.authenticated) return;
  if (document.hidden) {
    adminHideTimer = setTimeout(stopAdminStream, 15000);
    return;
  }
  const reconnect = !adminStream;
  if (reconnect) startAdminStream();
  if (ui.view === 'overview') Promise.all([loadNodes(), loadOverview(true)]).catch(report);
  else if (reconnect) loadNodes().catch(report);
  else if (ui.view === 'nodes' && !document.querySelector('dialog[open]')) patchAdminNodesLive();
});

let reportNode=null;
const reportStatus=t=>{$('report-status').textContent=t;};
const targetCategories={cn:'国内三网',intl:'国际目标',mesh:'机器互测'};
const cnCarriers=['电信','联通','移动','教育网'];
const intlGroups=['AWS','网站','CDN','Telegram','IDC','运营商'];
function syncTargetFormFields(){
  const cat=$('target-category').value, carrierEl=$('target-carrier'), peerEl=$('target-peer');
  $('tf-region').hidden=cat==='mesh';
  $('tf-carrier').hidden=cat==='mesh';
  $('tf-peer').hidden=cat!=='mesh';
  $('tf-trace').hidden=cat!=='cn';
  if(cat==='cn'||cat==='intl'){
    const opts=cat==='cn'?cnCarriers:intlGroups, prev=carrierEl.value;
    carrierEl.replaceChildren(...opts.map(v=>option(v,v)));
    if(opts.includes(prev))carrierEl.value=prev;
  }
  if(cat==='mesh'){
    const prev=peerEl.value;
    peerEl.replaceChildren(option('','请选择目标节点'),...ui.nodes.map(n=>option(String(n.id),`${n.name} · ${n.location} (#${n.id})`)));
    if([...peerEl.options].some(o=>o.value===prev))peerEl.value=prev;
  }
}
function targetFamilyCap(t){
  const h=text(t.host).toLowerCase();
  if(/^\d{1,3}(?:\.\d{1,3}){3}$/.test(h))return 'ipv4';
  if(h.includes(':'))return 'ipv6';
  if(/-v4\./.test(h))return 'ipv4';
  if(/-v6\./.test(h))return 'ipv6';
  return 'dual';
}
function targetFamilyCounts(t){
  const v4=Number.isFinite(t.recent_v4)?t.recent_v4:null;
  const v6=Number.isFinite(t.recent_v6)?t.recent_v6:null;
  return {v4,v6,total:Number(t.recent_samples)||0};
}
const TGT_CN_PROVINCES=['北京','天津','河北','山西','内蒙古','辽宁','吉林','黑龙江','上海','江苏','浙江','安徽','福建','江西','山东','河南','湖北','湖南','广东','广西','海南','重庆','四川','贵州','云南','西藏','陕西','甘肃','青海','宁夏','新疆'];
const TGT_CN_CARRIERS=['电信','联通','移动'];
function setCheckVisual(el, enabledCount, totalCount){
  el.classList.toggle('is-checked',totalCount>0&&enabledCount===totalCount);
  el.classList.toggle('is-mixed',enabledCount>0&&enabledCount<totalCount);
}
function countSelectedCnProvinces(itemsSet=ui.cnDisplaySelected){
  const provs=ui.cnDisplayProvinces.length?ui.cnDisplayProvinces:TGT_CN_PROVINCES;
  const cars=ui.cnDisplayCarriers.length?ui.cnDisplayCarriers:TGT_CN_CARRIERS;
  let cnt=0;
  for(const prov of provs){
    if(cars.some(c=>itemsSet.has(prov+c)))cnt++;
  }
  return cnt;
}
function cnAvailableNodes(){
  if(ui.nodes.length)return [...ui.nodes];
  if(ui.nodeEndpoints.length)return [...ui.nodeEndpoints];
  return [];
}
function queueCnDisplaySave(toastMsg='', immediate=false){
  renderCnDisplayGrid();
  updateSidebarStats();
  if(ui.loaded)renderNodes();
  if(toastMsg)tell(toastMsg);
  clearTimeout(ui.cnDisplaySaveTimer);
  if(immediate){
    void flushCnDisplaySave();
  }else{
    ui.cnDisplaySaveTimer=setTimeout(()=>void flushCnDisplaySave(),180);
  }
}
async function flushCnDisplaySave(){
  clearTimeout(ui.cnDisplaySaveTimer);
  ui.cnDisplaySaveTimer=0;
  // One save at a time: two quick clicks sent together could land out of order and leave the older choice saved.
  if(ui.cnDisplaySaving){ui.cnDisplaySaveAgain=true;return;}
  ui.cnDisplaySaving=true;
  try{await sendCnDisplaySave();}
  finally{
    ui.cnDisplaySaving=false;
    if(ui.cnDisplaySaveAgain){ui.cnDisplaySaveAgain=false;void flushCnDisplaySave();}
  }
}
async function sendCnDisplaySave(){
  const items=[...ui.cnDisplaySelected];
  const node_ids=[...ui.cnDisplayNodes];
  const interval_sec=Number(ui.cnDisplayInterval||60);
  const prev=ui.cnDisplayPrev;
  try{
    const res=await api('/api/admin/latency/cn-display',{body:{items,node_ids,interval_sec}});
    ui.cnDisplayPrev={
      items:Array.isArray(res?.items)?res.items:items,
      node_ids:Array.isArray(res?.node_ids)?res.node_ids:node_ids,
      interval_sec:Number(res?.interval_sec||interval_sec),
    };
  }catch(err){
    if(err?.silent)return;
    if(prev){
      ui.cnDisplaySelected=new Set(prev.items||[]);
      ui.cnDisplayNodes=new Set(prev.node_ids||[]);
      ui.cnDisplayInterval=Number(prev.interval_sec||60);
      renderCnDisplayGrid();
      updateSidebarStats();
      if(ui.loaded)renderNodes();
    }
    tell(`全国三网延迟配置未保存，已恢复：${err?.message||'网络异常'}`,true);
  }
}
function renderCnDisplayGrid(){
  const host=$('cn-display-grid');
  const countEl=$('cn-display-count');
  const ivSel=$('cn-display-interval');
  const nodePool=$('cn-display-node-chips');
  const provs=ui.cnDisplayProvinces.length?ui.cnDisplayProvinces:TGT_CN_PROVINCES;
  const cars=ui.cnDisplayCarriers.length?ui.cnDisplayCarriers:TGT_CN_CARRIERS;
  const totalSlots=provs.length*cars.length;
  const selCount=ui.cnDisplaySelected.size;
  const selProvCount=countSelectedCnProvinces();
  const nodes=cnAvailableNodes();
  if(nodes.length){
    const validSet=new Set(nodes.map(n=>n.id));
    for(const nid of [...ui.cnDisplayNodes]){
      if(!validSet.has(nid))ui.cnDisplayNodes.delete(nid);
    }
  }
  const pickedNodeCnt=ui.cnDisplayNodes.size;
  if(ivSel){
    const wantVal=String(ui.cnDisplayInterval||60);
    if(ivSel.value!==wantVal){
      ivSel.value=wantVal;
      window.PulseSelect?.refresh();
    }
  }
  if(nodePool){
    nodePool.replaceChildren();
    if(!nodes.length){
      nodePool.append(make('span',!ui.loaded&&!ui.targetsLoaded?'正在读取机器列表…':'暂无已接入机器，请先前往「机器」页面添加机器。','muted tiny'));
    }else{
      const nFrag=document.createDocumentFragment();
      for(const n of nodes){
        const on=ui.cnDisplayNodes.has(n.id);
        const btn=make('button',undefined,'ct-chip'+(on?' on':''));
        btn.type='button';
        btn.dataset.cnNodeId=String(n.id);
        btn.setAttribute('aria-pressed',String(on));
        const dot=make('i',undefined,'ct-dot'+(n.status==='online'?' is-online':''));
        dot.setAttribute('aria-hidden','true');
        btn.append(dot,make('span',n.name||`#${n.id}`));
        btn.addEventListener('click',()=>{
          if(on)ui.cnDisplayNodes.delete(n.id);
          else ui.cnDisplayNodes.add(n.id);
          queueCnDisplaySave(!on?`已将「${n.name}」加入全国三网检测。`:`已停止「${n.name}」的全国三网检测。`);
        });
        nFrag.append(btn);
      }
      nodePool.append(nFrag);
    }
  }
  document.querySelectorAll('[data-cn-node-pick]').forEach(btn=>{
    const mode=btn.dataset.cnNodePick;
    if(mode==='none')btn.disabled=pickedNodeCnt===0;
    else if(mode==='all')btn.disabled=nodes.length===0||pickedNodeCnt>=nodes.length;
    else if(mode==='online')btn.disabled=nodes.filter(n=>n.status==='online').length===0;
  });
  if(countEl){
    if(!ui.cnDisplayLoaded&&!ui.targetsLoaded){
      countEl.textContent='正在读取全国三网延迟配置…';
    }else if(selCount===0&&pickedNodeCnt===0){
      countEl.textContent='默认不检测、前台不展示。同时勾选下方「检测机器」与「展示省份」后开始采集：已勾选省份支持最快 5 秒高频采集并在前台默认展示，其余全国省份由后台每 60 秒静默采集（前台临时切换任意省份均有数据，不会显示未采集）。';
    }else if(selCount>0&&pickedNodeCnt===0){
      countEl.textContent=`已勾选 ${selProvCount} 个省份（共 ${selCount} 项），但尚未勾选「检测机器」——请在下方勾选参与检测的机器（或点击「全选机器」）后开始采集与展示。`;
    }else if(selCount===0&&pickedNodeCnt>0){
      countEl.textContent=`已勾选 ${pickedNodeCnt} 台检测机器，但尚未勾选任何省份——请在下方勾选至少 1 项三网省份后开始采集与展示。`;
    }else if(ui.cnDisplayInterval<60){
      const restProvs=Math.max(0,provs.length-selProvCount);
      countEl.textContent=`运行中：${pickedNodeCnt} 台机器正在采集 · 已勾选 ${selProvCount} 省（${selCount} 项）按每 ${ui.cnDisplayInterval} 秒高频检测并在前台默认展示，其余 ${restProvs} 省后台每 60 秒自动静默检测（前台临时切省秒出曲线，无未采集）。`;
    }else{
      countEl.textContent=`运行中：${pickedNodeCnt} 台机器正在采集（每 60 秒）· 前台默认展示已勾选 ${selProvCount} 省（${selCount} 项，概览卡最多展示前 ${Math.min(6,selCount)} 组），其余全国省份后台同步静默检测。`;
    }
  }
  const allBtn=$('cn-display-all'), clrBtn=$('cn-display-clear');
  if(allBtn)allBtn.disabled=selCount>=totalSlots;
  if(clrBtn)clrBtn.disabled=selCount===0;
  if(!host)return;
  host.replaceChildren();
  const frag=document.createDocumentFragment();
  const maxFast=ui.cnDisplayMaxFastProvs||8;
  for(const prov of provs){
    const box=make('div',undefined,'speed-prov-box tgt-prov-box');
    const provKeys=cars.map(c=>prov+c);
    const provEn=provKeys.filter(k=>ui.cnDisplaySelected.has(k)).length;
    const pBtn=make('button',undefined,'tgt-prov-toggle');
    pBtn.type='button';
    pBtn.dataset.cnProv=prov;
    pBtn.title=`点击${provEn<cars.length?'勾选':'取消'} ${prov} 全部三网（已选 ${provEn}/${cars.length}）`;
    pBtn.setAttribute('aria-pressed',String(provEn===cars.length));
    const chk=make('span',undefined,'tbl-check');
    setCheckVisual(chk,provEn,cars.length);
    pBtn.append(chk,make('strong',prov));
    pBtn.addEventListener('click',()=>{
      const want=provEn<cars.length;
      if(want&&provEn===0&&ui.cnDisplayInterval<60&&selProvCount>=maxFast){
        tell(`每 ${ui.cnDisplayInterval} 秒高频模式最多同时勾选 ${maxFast} 个重点省份（其余全国省份后台已自动每 60 秒静默采集）；如需默认展示更多省份，请先将右上角频率切换为「每 60 秒」。`,true);
        return;
      }
      for(const k of provKeys){
        if(want)ui.cnDisplaySelected.add(k);
        else ui.cnDisplaySelected.delete(k);
      }
      queueCnDisplaySave(want?`已勾选「${prov}」三网。`:`已取消「${prov}」三网。`);
    });
    const btns=make('div',undefined,'speed-prov-btns');
    for(const car of cars){
      const key=prov+car;
      const on=ui.cnDisplaySelected.has(key);
      const b=make('button',car,'speed-chip'+(on?' on':''));
      b.type='button';
      b.dataset.cnItem=key;
      b.setAttribute('aria-pressed',String(on));
      b.title=`${key} · 点击${on?'取消检测与默认展示':'加入重点检测与默认展示'}`;
      b.addEventListener('click',()=>{
        if(!on&&provEn===0&&ui.cnDisplayInterval<60&&selProvCount>=maxFast){
          tell(`每 ${ui.cnDisplayInterval} 秒高频模式最多同时勾选 ${maxFast} 个重点省份（其余全国省份后台已自动每 60 秒静默采集）；如需默认展示更多省份，请先将右上角频率切换为「每 60 秒」。`,true);
          return;
        }
        if(on)ui.cnDisplaySelected.delete(key);
        else ui.cnDisplaySelected.add(key);
        queueCnDisplaySave(!on?`已勾选「${key}」。`:`已取消「${key}」。`);
      });
      btns.append(b);
    }
    box.append(pBtn,btns);
    frag.append(box);
  }
  host.append(frag);
}
// 国际节点：AWS 按大洲分行，其余按网站 / CDN / Telegram 分行；点节点名单独开关，点行名整行开关。
const INTL_ORDER=['AWS','网站','CDN','Telegram'];
const AWS_CONTINENTS=['亚洲','北美','欧洲','大洋洲 · 中东 · 非洲 · 南美'];
function intlTargetRows(){
  const rows=new Map();
  for(const t of ui.targets){
    if(t.category!=='intl')continue;
    const aws=t.carrier==='AWS';
    const key=aws?'AWS|'+t.region:(t.carrier||'其他');
    if(!rows.has(key))rows.set(key,{
      label:aws?'AWS '+(AWS_CONTINENTS.indexOf(t.region)===3?'其他地区':t.region):(t.carrier||'其他'),
      rank:(INTL_ORDER.indexOf(t.carrier)+1||99)*10+(aws?Math.max(0,AWS_CONTINENTS.indexOf(t.region)):0),
      items:[]
    });
    rows.get(key).items.push(t);
  }
  return [...rows.values()].sort((a,b)=>a.rank-b.rank);
}
async function setIntlTargets(items,on){
  const changed=items.filter(t=>!!t.enabled!==on);
  if(!changed.length)return;
  changed.forEach(t=>{t.enabled=on?1:0;});
  renderIntlTargets();
  const ids=changed.map(t=>t.id);
  try{
    await api('/api/admin/targets/batch-toggle',{body:on?{enable_ids:ids}:{disable_ids:ids}});
  }catch(err){
    changed.forEach(t=>{t.enabled=on?0:1;});
    renderIntlTargets();
    if(!err.silent)tell(err.message,true);
  }
}
function renderIntlTargets(){
  const host=$('intl-target-grid'), cnt=$('intl-target-count');
  if(!host)return;
  const rows=intlTargetRows();
  const all=rows.flatMap(r=>r.items), on=all.filter(t=>t.enabled).length;
  if(cnt)cnt.textContent=all.length?`已选 ${on} / ${all.length} 个节点`:'';
  host.replaceChildren();
  if(!all.length){host.append(make('p','还没有国际节点。刷新页面后仍为空，请重启服务端，它会自动补上内置节点。','muted'));return;}
  const frag=document.createDocumentFragment();
  for(const row of rows){
    const box=make('div',undefined,'intl-row');
    const allOn=row.items.every(t=>t.enabled);
    const name=make('strong',row.label,'route-prov-toggle'+(allOn?' is-all':''));
    name.tabIndex=0;
    name.role='button';
    name.title=allOn?`点击取消${row.label}全部节点`:`点击全选${row.label}`;
    const toggleRow=()=>{
      if(row.items.every(t=>t.enabled)){
        const before=row.items.filter(t=>t.enabled);
        setIntlTargets(row.items,false);
        tell(`已停测「${row.label}」${before.length} 个节点`,false,{label:'撤销',onClick:()=>setIntlTargets(before,true)});
      }else setIntlTargets(row.items,true);
    };
    name.addEventListener('click',toggleRow);
    name.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();toggleRow();}});
    const chips=make('div',undefined,'intl-row-chips');
    for(const t of row.items){
      const b=make('button',t.name,'speed-chip'+(t.enabled?' on':''));
      b.type='button';
      b.setAttribute('aria-pressed',String(!!t.enabled));
      b.addEventListener('click',()=>setIntlTargets([t],!t.enabled));
      chips.append(b);
    }
    box.append(name,chips);
    frag.append(box);
  }
  host.append(frag);
}
function renderIntlLatencyPanel(){
  const badgeEl=$('intl-latency-badge');
  const pool=$('intl-node-chips');
  const nodes=cnAvailableNodes();
  if(nodes.length){
    const valid=new Set(nodes.map(n=>n.id));
    for(const id of [...ui.intlNodes])if(!valid.has(id))ui.intlNodes.delete(id);
  }
  const picked=ui.intlNodes.size;
  if(badgeEl){
    badgeEl.className='tests-count-pill'+(picked?'':' is-idle');
    badgeEl.textContent=picked?`运行中 · ${picked} 台机器`:'已关闭';
  }
  if(pool){
    pool.replaceChildren();
    if(!nodes.length)pool.append(make('span',!ui.loaded?'正在读取机器列表…':'还没有机器，请先到「机器」页添加。','muted tiny'));
    for(const n of nodes){
      const on=ui.intlNodes.has(n.id);
      const btn=make('button',undefined,'ct-chip'+(on?' on':''));
      btn.type='button';
      btn.dataset.intlNodeId=String(n.id);
      btn.setAttribute('aria-pressed',String(on));
      const dot=make('i',undefined,'ct-dot'+(n.status==='online'?' is-online':''));
      dot.setAttribute('aria-hidden','true');
      btn.append(dot,make('span',n.name||`#${n.id}`));
      btn.addEventListener('click',()=>{
        if(on)ui.intlNodes.delete(n.id);else ui.intlNodes.add(n.id);
        saveIntlNodes(on?`已停止「${n.name}」的国际节点检测。`:`已将「${n.name}」加入国际节点检测。`);
      });
      pool.append(btn);
    }
  }
  document.querySelectorAll('[data-intl-node-pick]').forEach(btn=>{
    const mode=btn.dataset.intlNodePick;
    if(mode==='none')btn.disabled=picked===0;
    else if(mode==='all')btn.disabled=!nodes.length||picked>=nodes.length;
    else btn.disabled=!nodes.some(n=>n.status==='online');
  });
  renderIntlTargets();
}
// Saves run one after another so quick clicks land in order; a failure puts back the last saved choice.
let intlSaveChain=Promise.resolve();
function saveIntlNodes(message=''){
  renderIntlLatencyPanel();
  updateSidebarStats();
  intlSaveChain=intlSaveChain.then(async()=>{
    try{
      const res=await api('/api/admin/latency/intl-config',{body:{node_ids:[...ui.intlNodes]}});
      ui.intlNodesSaved=new Set(Array.isArray(res?.node_ids)?res.node_ids:[]);
      if(message)tell(message);
    }catch(err){
      ui.intlNodes=new Set(ui.intlNodesSaved);
      renderIntlLatencyPanel();
      updateSidebarStats();
      if(!err?.silent)tell(`国际节点延迟未保存，已恢复：${err?.message||'网络异常'}`,true);
    }
  });
}
function renderTargets(){
  renderCnDisplayGrid();
  renderIntlLatencyPanel();
  renderCustomTasks();
  updateSidebarStats();
}
async function mutateTargetOptimistic(t, action, doneText){
  const idx=ui.targets.findIndex(x=>x.id===t.id);
  if(idx<0)return;
  const prev=ui.targets[idx];
  if(action==='delete')ui.targets.splice(idx,1);
  else ui.targets[idx]={...prev,enabled:!prev.enabled};
  renderTargets();
  writeAdminSnap('targets',ui.targets);
  tell(doneText);
  try{
    if(action==='delete')await api(`/api/admin/targets/${t.id}/delete`,{body:{}});
    else await api(`/api/admin/targets/${t.id}/edit`,{body:{enabled:!prev.enabled}});
    if(action==='delete'&&prev.category==='custom')loadNodes().catch(()=>{});
  }catch(err){
    if(err?.silent)return;
    const cur=ui.targets.findIndex(x=>x.id===t.id);
    if(action==='delete'){if(cur<0)ui.targets.splice(Math.min(idx,ui.targets.length),0,prev);}
    else if(cur>=0)ui.targets[cur]=prev;
    renderTargets();
    writeAdminSnap('targets',ui.targets);
    tell(`没有保存成功，已恢复原状：${err?.message||'网络异常'}`,true);
  }
}
function formatCustomTargetAddr(t){
  const host=text(t.host);
  if((t.protocol||'tcp')==='icmp')return host;
  const port=t.port||80;
  return host.includes(':')?`[${host}]:${port}`:`${host}:${port}`;
}
function isTaskPinnedOnNodeOverview(n,taskId,boundNodeIds=null){
  const ov=n?.overview_latency;
  if(!ov||ov.mode!=='custom')return false;
  if(boundNodeIds&&!boundNodeIds.includes(n.id))return false;
  return !Array.isArray(ov.target_ids)||!ov.target_ids.length||ov.target_ids.includes(taskId);
}
const customTaskV6Marker=/(?:^|[-_.\s\u4e00-\u9fff])(?:ipv6|v6)(?:$|[-_.\s])/i;
function inferCustomTaskFamily(t){
  if(t.family==='ipv4'||t.family==='ipv6')return t.family;
  const host=text(t.host);
  if(host.includes(':'))return 'ipv6';
  if(/^\d{1,3}(?:\.\d{1,3}){3}$/.test(host))return 'ipv4';
  const {v4,v6}=targetFamilyCounts(t);
  if((v4>0)!==(v6>0))return v6>0?'ipv6':'ipv4';
  return customTaskV6Marker.test(host+' '+text(t.name))?'ipv6':'ipv4';
}
function nodeLacksPublicIpv6(n){
  if(!n)return true;
  if(n.ipv6_egress===true||Boolean(n.public_ipv6)||n.management_probe?.ipv6?.status==='ok')return false;
  if(n.ipv6_egress===false||n.ipv6_configured===false)return true;
  if(n.management_probe?.ipv6?.status==='failed')return true;
  const ep=Array.isArray(ui.nodeEndpoints)?ui.nodeEndpoints.find(x=>x.id===n.id):null;
  if(ep&&ep.ipv4&&!ep.ipv6)return true;
  return false;
}
function detectCustomTaskDialogFamily(){
  const raw=text($('ct-target')?.value);
  if(!raw)return 'ipv4';
  if(raw.startsWith('[')||(raw.match(/:/g)||[]).length>=2)return 'ipv6';
  const host=raw.replace(/:\d+$/,'');
  if(/^\d{1,3}(?:\.\d{1,3}){3}$/.test(host)||/(?:^|[-_.])(?:ipv4|v4)(?:$|[-_.])/i.test(host))return 'ipv4';
  if(customTaskV6Marker.test(host)||customTaskV6Marker.test(text($('ct-name')?.value)))return 'ipv6';
  if(ui.editingCustomTask){
    const orig=ui.targets.find(x=>x.id===ui.editingCustomTask);
    if(orig&&host.toLowerCase()===String(orig.host||'').toLowerCase()&&inferCustomTaskFamily(orig)==='ipv6')return 'ipv6';
  }
  return 'ipv4';
}
function eligibleCustomTaskNodes(fam=detectCustomTaskDialogFamily()){
  const all=[...ui.nodes];
  return fam==='ipv6'?all.filter(n=>!nodeLacksPublicIpv6(n)):all;
}
function customCarrierRank(name){
  const s=text(name);
  return s.includes('电信')?0:s.includes('联通')?1:s.includes('移动')?2:3;
}
function compareCustomTasks(a,b){
  return (a.sort_order||0)-(b.sort_order||0)
    ||Number(inferCustomTaskFamily(a)==='ipv6')-Number(inferCustomTaskFamily(b)==='ipv6')
    ||customCarrierRank(a.name)-customCarrierRank(b.name)||a.id-b.id;
}
function customTaskSortCell(t,idx,count){
  const cell=make('td',undefined,'cell-sort');
  const ctrl=make('div',undefined,'node-sort-ctrl');
  const grip=make('button','⠿','node-drag-grip');
  grip.type='button';
  grip.draggable=true;
  grip.dataset.ctDragId=String(t.id);
  grip.title='按住拖动调整顺序；聚焦后也可用 ↑↓ 键';
  grip.setAttribute('aria-label',`拖动排序 ${t.name}`);
  const moves=make('div',undefined,'node-move-btns');
  for(const [dir,arrow,label,disabled] of [['up','↑','上移',idx===0],['down','↓','下移',idx===count-1]]){
    const btn=make('button',arrow,'node-mv-btn');
    btn.type='button';
    btn.dataset.ctMove=dir;
    btn.dataset.ctId=String(t.id);
    btn.disabled=disabled;
    btn.title=label+'一位';
    btn.setAttribute('aria-label',label+' '+t.name);
    moves.append(btn);
  }
  ctrl.append(grip,moves);
  cell.append(ctrl);
  return cell;
}
function renderCustomTasks(){
  const tasks=ui.targets.filter(t=>t.category==='custom').sort(compareCustomTasks);
  const enabledCount=tasks.filter(t=>t.enabled).length;
  const countEl=$('custom-task-count');
  if(countEl){
    countEl.textContent=tasks.length
      ?`共 ${tasks.length} 项自定义任务（已启用 ${enabledCount}）· 按所选机器独立采集并绘制于公开页延迟图`
      :'添加自定义地区或机器的 TCP / ICMP 目标并勾选执行机器，实时曲线将绘制在对应机器的公开延迟图中。';
  }
  const byTaskWrap=$('custom-by-task-wrap'), byNodeWrap=$('custom-by-node-wrap');
  if(byTaskWrap)byTaskWrap.hidden=ui.customTaskView!=='by-task';
  if(byNodeWrap)byNodeWrap.hidden=ui.customTaskView!=='by-node';
  $('ct-auto-group-btn').hidden=ui.customTaskView!=='by-task'||tasks.length<2;
  for(const btn of document.querySelectorAll('[data-ct-view]')){
    const on=btn.dataset.ctView===ui.customTaskView;
    btn.classList.toggle('on',on);
    btn.setAttribute('aria-pressed',String(on));
  }
  const tbody=$('custom-task-rows');
  if(tbody){
    const focusedGrip=document.activeElement?.dataset?.ctDragId;
    if(ctDragRow)finishCustomDrag();
    tbody.replaceChildren();
    empty($('custom-task-empty'),tasks.length?'':!ui.targetsLoaded?'正在读取自定义延迟任务…':'尚未创建自定义延迟任务。点击右上角「＋ 新增任务」可添加任意地区或机器 IP，并勾选需要测量的机器。');
    const frag=document.createDocumentFragment();
    for(const [idx,t] of tasks.entries()){
      const row=make('tr');
      row.dataset.ctId=String(t.id);
      row.append(customTaskSortCell(t,idx,tasks.length));
      const proto=(t.protocol||'tcp').toLowerCase()==='icmp'?'icmp':'tcp';
      const ids=Array.isArray(t.node_ids)?t.node_ids:[];
      const names=ids.map(id=>nodeById(id)?.name||`#${id}`);
      const nameTd=make('td');
      nameTd.append(make('strong',t.name));
      if(!t.enabled)nameTd.append(make('span',' · 已停用','cell-sub'));
      else if(t.recent_samples>0)nameTd.append(make('span',`24h 样本 ${t.recent_samples} 条`,'cell-sub'));
      const protoTd=make('td',undefined,'ct-method');
      const v6=inferCustomTaskFamily(t)==='ipv6';
      protoTd.append(make('span',proto.toUpperCase(),'ct-proto-tag is-'+proto));
      protoTd.append(make('span',v6?'IPv6':'IPv4','proto-tag '+(v6?'v6-on':'v4-on')));
      const addrTd=make('td');
      addrTd.append(make('span',formatCustomTargetAddr(t),'ct-target-code'));
      const intTd=make('td');
      intTd.append(make('span',`${t.interval_sec||60} 秒`));
      const nodeTd=make('td');
      nodeTd.append(make('span',`${ids.length} 台`,'ct-node-count'));
      if(names.length)nodeTd.append(make('span',names.join('、'),'ct-node-preview'));
      else nodeTd.append(make('span','未分配机器','ct-node-preview'));
      const ovNodes=ui.nodes.filter(n=>isTaskPinnedOnNodeOverview(n,t.id,ids));
      if(ovNodes.length){
        const ovTag=make('span',`★ 概览展示 · ${ovNodes.length} 台`,'ct-ov-tag');
        ovTag.title='概览默认展示机器：'+ovNodes.map(n=>n.name).join('、');
        nodeTd.append(ovTag);
      }
      const actTd=make('td');
      const grp=make('div',undefined,'row-actions');
      const editBtn=make('button','编辑','btn small'); editBtn.type='button'; editBtn.addEventListener('click',()=>openCustomTaskDialog(t));
      const togBtn=make('button',t.enabled?'停用':'启用','btn small'); togBtn.type='button';
      togBtn.addEventListener('click',()=>mutateTargetOptimistic(t,'toggle',t.enabled?'任务已停用。':'任务已启用。'));
      const delKey=`ct-del-${t.id}`;
      const delBtn=make('button',isArmed(delKey)?'确认删除？历史数据会一起清除':'删除','btn small danger-link'+(isArmed(delKey)?' is-confirming':'')); delBtn.type='button';
      delBtn.addEventListener('click',()=>armOrRun(delKey,renderCustomTasks,()=>mutateTargetOptimistic(t,'delete','延迟任务已删除。')));
      grp.append(editBtn,togBtn,delBtn); actTd.append(grp);
      row.append(nameTd,protoTd,addrTd,intTd,nodeTd,actTd);
      frag.append(row);
    }
    tbody.append(frag);
    if(focusedGrip)tbody.querySelector(`[data-ct-drag-id="${focusedGrip}"]`)?.focus({preventScroll:true});
  }
  const nodeList=$('custom-node-list');
  if(nodeList){
    nodeList.replaceChildren();
    const allNodes=[...ui.nodes];
    const toolbar=$('ct-node-toolbar');
    if(toolbar)toolbar.hidden=!(allNodes.length&&tasks.length);
    empty($('custom-node-empty'),allNodes.length?(tasks.length?'':!ui.targetsLoaded?'正在读取自定义延迟任务…':'先点击右上角「＋ 新增任务」创建自定义延迟目标，即可在此按机器快速分配。'):'还没有机器，先在「机器」页点「新增机器」。');
    if(allNodes.length&&tasks.length){
      const boundOf=new Map(allNodes.map(n=>[n.id,new Set(tasks.filter(t=>Array.isArray(t.node_ids)&&t.node_ids.includes(n.id)).map(t=>t.id))]));
      const isOv=n=>n.overview_latency?.mode==='custom';
      const counts={all:allNodes.length,bound:0,unbound:0,ov:0};
      for(const n of allNodes){if(boundOf.get(n.id).size)counts.bound++;else counts.unbound++;if(isOv(n))counts.ov++;}
      for(const el of document.querySelectorAll('[data-ct-ncount]'))el.textContent=String(counts[el.dataset.ctNcount]??0);
      const flt=ui.ctNodeFilter||'all';
      for(const btn of document.querySelectorAll('[data-ct-nfilter]')){const on=btn.dataset.ctNfilter===flt;btn.classList.toggle('on',on);btn.setAttribute('aria-pressed',String(on));}
      const q=(ui.ctNodeQuery||'').trim().toLowerCase();
      const nodes=allNodes.filter(n=>{
        if(q&&!`${n.name||''} ${n.location||''} ${n.group_name||''} ${n.provider||''}`.toLowerCase().includes(q))return false;
        const size=boundOf.get(n.id).size;
        if(flt==='bound')return size>0;
        if(flt==='unbound')return size===0;
        if(flt==='ov')return isOv(n);
        return true;
      });
      const shown=$('ct-node-shown');
      if(shown)shown.textContent=`显示 ${nodes.length} / ${allNodes.length} 台`;
      const head=make('div',undefined,'ct-nrow-cols');
      head.setAttribute('aria-hidden','true');
      head.append(make('span','机器'),make('span','已绑定任务'),make('span','概览延迟卡默认'),make('span',''));
      nodeList.append(head);
      if(!nodes.length)nodeList.append(make('div','没有匹配的机器，换个关键词或筛选条件试试。','ct-node-none'));
      const frag=document.createDocumentFragment();
      for(const n of nodes){
        const boundIds=boundOf.get(n.id);
        const open=ui.ctNodeExpanded===n.id;
        const row=make('div',undefined,'ct-nrow'+(open?' is-open':''));
        row.dataset.ctNode=String(n.id);
        const bar=make('div',undefined,'ct-nrow-bar');
        const meta=make('div',undefined,'ct-nrow-meta');
        meta.append(buildFlagElement(n));
        const nm=make('strong',n.name,'ct-nrow-name');
        nm.title=n.name;
        meta.append(nm,make('i','', 'ct-nrow-dot is-'+(n.status||'pending')));
        meta.lastChild.title=statusNames.get(n.status)||n.status||'';
        const sum=make('div',undefined,'ct-nrow-tags');
        const boundTasks=tasks.filter(t=>boundIds.has(t.id));
        if(!boundTasks.length)sum.append(make('span','未绑定','ct-nrow-none'));
        else{
          for(const t of boundTasks.slice(0,3))sum.append(make('span',t.name,'ct-mini-tag'+(t.enabled?'':' is-dim')));
          if(boundTasks.length>3){const more=make('span',`+${boundTasks.length-3}`,'ct-mini-more');more.title=boundTasks.slice(3).map(t=>t.name).join('、');sum.append(more);}
          sum.title=boundTasks.map(t=>t.name).join('、');
        }
        const ovc=n.overview_latency||{mode:'cn',target_ids:[]};
        const ovCell=make('div',undefined,'ct-nrow-ov');
        if(ovc.mode==='custom'){
          const ids=(ovc.target_ids||[]).filter(id=>boundIds.has(id));
          const label=ids.length?boundTasks.filter(t=>ids.includes(t.id)).map(t=>t.name).join('、'):`全部自定义 (${boundTasks.length})`;
          const tag=make('span','★ '+label,'ct-ov-sum is-custom');tag.title=label;ovCell.append(tag);
        }else ovCell.append(make('span','国内三网','ct-ov-sum'));
        const tgl=make('button',open?'收起':'配置','btn small ct-nrow-btn');
        tgl.type='button';
        tgl.setAttribute('aria-expanded',String(open));
        tgl.append(make('i','', 'panel-chevron'));
        const toggle=()=>{ui.ctNodeExpanded=open?null:n.id;renderCustomTasks();};
        tgl.addEventListener('click',e=>{e.stopPropagation();toggle();});
        bar.addEventListener('click',toggle);
        bar.append(meta,sum,ovCell,tgl);
        row.append(bar);
        if(open){
          const rightCol=make('div',undefined,'ct-node-right');
          const bindSec=make('div',undefined,'ct-node-sec');
          bindSec.append(make('div','探测目标（点击启用 / 取消）','ct-node-sec-label'));
          const chips=make('div',undefined,'ct-node-tasks');
          const lacksV6=nodeLacksPublicIpv6(n);
          for(const t of tasks){
            const active=boundIds.has(t.id);
            if(lacksV6&&!active&&inferCustomTaskFamily(t)==='ipv6')continue;
            const chip=make('button',undefined,'ct-chip'+(active?' on':'')+(t.enabled?'':' is-dim'));
            chip.type='button';
            chip.setAttribute('aria-pressed',String(active));
            chip.append(make('span',t.name),make('small',` ${(t.protocol||'tcp').toUpperCase()}`));
            chip.addEventListener('click',()=>busy(chip,async()=>{
              const next=new Set(boundIds);
              if(next.has(t.id))next.delete(t.id); else next.add(t.id);
              await api(`/api/admin/nodes/${n.id}/custom-targets`,{body:{target_ids:[...next]}});
              await Promise.all([loadNodes(),loadLatencyTargets()]);
              tell(`已更新「${n.name}」的自定义延迟任务。`);
            }));
            chips.append(chip);
          }
          bindSec.append(chips);

          const ovSec=make('div',undefined,'ct-node-sec ct-node-ov');
          const ovLbl=make('div',undefined,'ct-node-sec-label');
          ovLbl.append('概览页延迟卡默认展示',make('small','（对公开前台所有访客生效，支持多选最多 6 项）'));
          ovSec.append(ovLbl);
          const ovChips=make('div',undefined,'ct-node-tasks');
          const ovCfg=n.overview_latency||{mode:'cn',target_ids:[]};
          const ovMode=ovCfg.mode==='custom'?'custom':'cn';
          const ovIds=Array.isArray(ovCfg.target_ids)?ovCfg.target_ids.filter(id=>boundIds.has(id)):[];
          const boundTasks=tasks.filter(t=>boundIds.has(t.id));
          const saveOv=async(btn,mode,tids,desc)=>{
            await busy(btn,async()=>{
              await api(`/api/admin/nodes/${n.id}/overview-latency`,{body:{mode,target_ids:tids}});
              await loadNodes();
              renderCustomTasks();
              tell(`已将「${n.name}」概览延迟卡默认展示设为：${desc}。`);
            });
          };
          const cnBtn=make('button','国内三网（默认）','ct-ov-chip'+(ovMode==='cn'?' on':''));
          cnBtn.type='button';
          cnBtn.dataset.ctOvCn=String(n.id);
          cnBtn.setAttribute('aria-pressed',String(ovMode==='cn'));
          cnBtn.addEventListener('click',()=>saveOv(cnBtn,'cn',[],'国内三网'));
          ovChips.append(cnBtn);

          if(boundTasks.length){
            const allCustomOn=ovMode==='custom'&&ovIds.length===0;
            const allBtn=make('button',`全部已绑自定义 (${boundTasks.length})`,'ct-ov-chip'+(allCustomOn?' on':''));
            allBtn.type='button';
            allBtn.dataset.ctOvAll=String(n.id);
            allBtn.setAttribute('aria-pressed',String(allCustomOn));
            allBtn.addEventListener('click',()=>saveOv(allBtn,'custom',[],'全部已绑自定义任务'));
            ovChips.append(allBtn);
            for(const t of boundTasks){
              const picked=ovMode==='custom'&&ovIds.includes(t.id);
              const tBtn=make('button',(picked?'★ ':'')+t.name,'ct-ov-chip'+(picked?' on':''));
              tBtn.type='button';
              tBtn.dataset.ctOvTarget=`${n.id}:${t.id}`;
              tBtn.setAttribute('aria-pressed',String(picked));
              tBtn.addEventListener('click',()=>{
                let nextIds;
                if(ovMode!=='custom'||ovIds.length===0){
                  nextIds=[t.id];
                }else if(picked){
                  nextIds=ovIds.filter(id=>id!==t.id);
                }else{
                  nextIds=[...ovIds,t.id].slice(0,6);
                }
                if(!nextIds.length){
                  return saveOv(tBtn,'cn',[],'国内三网');
                }
                const pickedNames=boundTasks.filter(x=>nextIds.includes(x.id)).map(x=>x.name).join('、');
                return saveOv(tBtn,'custom',nextIds,pickedNames);
              });
              ovChips.append(tBtn);
            }
          }else{
            ovChips.append(make('span','先在上方勾选自定义目标，即可设为概览默认展示','muted tiny'));
          }
          ovSec.append(ovChips);
          rightCol.append(bindSec,ovSec);
          rightCol.classList.add('ct-nrow-body');
          row.append(rightCol);
        }
        frag.append(row);
      }
      nodeList.append(frag);
    }
  }
}
function syncCustomTaskSelection(fam,nodes){
  if(fam==='ipv6'){
    const eligibleIds=new Set(nodes.map(n=>n.id));
    for(const id of ui.customTaskSelectedNodes){
      if(!eligibleIds.has(id))ui.customTaskSelectedNodes.delete(id);
    }
  }
}
function renderCustomTaskNodeChips(){
  const pool=$('ct-node-chips');
  if(!pool)return;
  const fam=detectCustomTaskDialogFamily();
  const nodes=eligibleCustomTaskNodes(fam);
  const hiddenCount=ui.nodes.length-nodes.length;
  syncCustomTaskSelection(fam,nodes);
  pool.replaceChildren();
  if(!nodes.length){
    pool.append(make('span',hiddenCount?'暂无具备公网 IPv6 出口的机器。':'还没有机器，先在「机器」页点「新增机器」。','muted tiny'));
  }else{
    for(const n of nodes){
      const on=ui.customTaskSelectedNodes.has(n.id);
      const btn=make('button',undefined,'ct-chip'+(on?' on':''));
      btn.type='button';
      btn.dataset.ctNodeId=String(n.id);
      btn.setAttribute('aria-pressed',String(on));
      const dot=make('i',undefined,'ct-dot'+(n.status==='online'?' is-online':''));
      dot.setAttribute('aria-hidden','true');
      btn.append(dot,make('span',n.name));
      btn.addEventListener('click',()=>{
        ui.ctNodesTouched=true;
        if(ui.customTaskSelectedNodes.has(n.id))ui.customTaskSelectedNodes.delete(n.id);
        else ui.customTaskSelectedNodes.add(n.id);
        renderCustomTaskNodeChips();
      });
      pool.append(btn);
    }
  }
  const cnt=$('ct-nodes-count');
  const hidden=hiddenCount>0?` · 已自动隐藏 ${hiddenCount} 台无 IPv6 机器`:'';
  if(cnt)cnt.textContent=`（已选 ${ui.customTaskSelectedNodes.size} / ${nodes.length}${hidden}）`;
}
function syncCustomTaskProtocolHint(){
  const proto=$('ct-protocol')?.value||'tcp';
  const hint=$('ct-target-hint'), inp=$('ct-target');
  if(proto==='icmp'){
    if(hint)hint.textContent='直接填写公网 IPv4、IPv6 或域名，无需填写端口（如 2404:3881:100:1::1 或 1.1.1.1），测机器间延迟推荐 ICMP。';
    if(inp)inp.placeholder='如 2404:3881:100:1::1 或 1.1.1.1';
  }else{
    if(hint)hint.textContent='请填目标实际开放的端口，如 192.0.2.1:22 或 [2404::1]:443（端口未开放会 100% 丢包；测机器间延迟建议改用 ICMP）。';
    if(inp)inp.placeholder='如 1.1.1.1:443 或 sc-chengdu-cm-v4.ip.zstaticcdn.com:443';
  }
}
function populateCustomQuickNodes(){
  const selV4=$('ct-node-quick-v4'), selV6=$('ct-node-quick-v6');
  if(!selV4||!selV6)return;
  const eps=ui.nodeEndpoints.length?[...ui.nodeEndpoints]:ui.nodes.map(n=>({
    id:n.id,name:n.name,ipv4:n.ipv4||n.public_ipv4,ipv6:n.ipv6||n.public_ipv6
  }));
  if(ui.nodes.length){
    const order=new Map(ui.nodes.map((n,i)=>[n.id,i]));
    eps.sort((a,b)=>(order.get(a.id)??order.size)-(order.get(b.id)??order.size));
  }
  for(const [sel,fam] of [[selV4,'v4'],[selV6,'v6']]){
    const opts=[];
    for(const ep of eps){
      const ip=ep['ip'+fam];
      if(ip)opts.push(option(`${fam}|${ep.name}|${ip}`,`${ep.name} (${ip})`));
    }
    const label=opts.length?`从已接入机器填入 IP${fam}（${opts.length} 台）…`:`暂无已上报 IP${fam} 的机器`;
    sel.replaceChildren(option('',label),...opts);
    sel.disabled=opts.length===0;
    sel.value='';
  }
}
function openCustomTaskDialog(t=null){
  ui.editingCustomTask=t?t.id:null;
  $('custom-task-dialog-title').textContent=t?`编辑延迟任务 · ${t.name}`:'新增延迟任务';
  const f=$('custom-task-form'); f.reset(); empty($('custom-task-error'),'');
  ui.ctNodesTouched=false;
  populateCustomQuickNodes();
  if(t){
    $('ct-name').value=text(t.name);
    $('ct-protocol').value=(t.protocol||'tcp').toLowerCase()==='icmp'?'icmp':'tcp';
    $('ct-target').value=formatCustomTargetAddr(t);
    $('ct-interval').value=String(t.interval_sec||60);
    $('ct-enabled').checked=t.enabled!==false;
    ui.customTaskSelectedNodes=new Set(Array.isArray(t.node_ids)?t.node_ids:[]);
  }else{
    $('ct-protocol').value='tcp';
    $('ct-interval').value='60';
    $('ct-enabled').checked=true;
    ui.customTaskSelectedNodes=new Set();
  }
  syncCustomTaskProtocolHint();
  renderCustomTaskNodeChips();
  const ids=[...ui.customTaskSelectedNodes];
  const ovCount=t?ui.nodes.filter(n=>isTaskPinnedOnNodeOverview(n,t.id,ids)).length:0;
  ui.ctOverviewInitial=ovCount===0?'none':ovCount===ids.length?'all':'partial';
  ui.ctOverviewTouched=false;
  const ovEl=$('ct-set-overview'), note=$('ct-set-overview-note');
  if(ovEl){
    ovEl.checked=ui.ctOverviewInitial==='all';
    ovEl.indeterminate=ui.ctOverviewInitial==='partial';
  }
  if(note){
    note.hidden=ui.ctOverviewInitial!=='partial';
    note.textContent=note.hidden?'':`（当前已在 ${ovCount} / ${ids.length} 台机器启用，不改动则保持原状）`;
  }
  open('custom-task-dialog');
}
async function loadLatencyTargets(){
  const run=++ui.targetRun;
  const [data,cnDisp,intlCfg]=await Promise.all([
    api('/api/admin/targets'),
    api('/api/admin/latency/cn-display').catch(()=>null),
    api('/api/admin/latency/intl-config').catch(()=>null),
  ]);
  if(run!==ui.targetRun)return;
  ui.targets=Array.isArray(data.targets)?data.targets:[];
  ui.nodeEndpoints=Array.isArray(data.node_endpoints)?data.node_endpoints:[];
  ui.targetsLoaded=true;
  if(cnDisp&&typeof cnDisp==='object'){
    if(Array.isArray(cnDisp.provinces)&&cnDisp.provinces.length)ui.cnDisplayProvinces=cnDisp.provinces;
    if(Array.isArray(cnDisp.carriers)&&cnDisp.carriers.length)ui.cnDisplayCarriers=cnDisp.carriers;
    if(Number(cnDisp.max_fast_provinces)>0)ui.cnDisplayMaxFastProvs=Number(cnDisp.max_fast_provinces);
    if(!ui.cnDisplaySaveTimer){
      const items=Array.isArray(cnDisp.items)?cnDisp.items:[];
      const nids=Array.isArray(cnDisp.node_ids)?cnDisp.node_ids:[];
      const iv=[5,10,15,30,60].includes(Number(cnDisp.interval_sec))?Number(cnDisp.interval_sec):60;
      ui.cnDisplaySelected=new Set(items);
      ui.cnDisplayNodes=new Set(nids);
      ui.cnDisplayInterval=iv;
      ui.cnDisplayPrev={items:[...items],node_ids:[...nids],interval_sec:iv};
    }
    ui.cnDisplayLoaded=true;
  }
  if(intlCfg&&typeof intlCfg==='object'){
    ui.intlNodes=new Set(Array.isArray(intlCfg.node_ids)?intlCfg.node_ids:[]);
    ui.intlNodesSaved=new Set(ui.intlNodes);
  }
  writeAdminSnap('targets',ui.targets);
  renderTargets();
  if(ui.loaded)renderNodes();
}
async function loadTargets(){
  // 各配置面板独立请求、各自渲染，互不等待
  const jobs=[
    api('/api/admin/speed/config').then(r=>{if(r&&r.config)applySpeedConfigData(r);}),
    api('/api/admin/ipquality/config').then(r=>{if(r&&r.config)applyIpqConfigData(r.config);}),
    api('/api/admin/route/config').then(r=>{if(r&&r.config)applyRouteConfigData(r);}),
    api('/api/admin/scheduled-tasks').then(r=>{if(r&&Array.isArray(r.tasks))applyScheduledTasksData(r);}),
  ];
  if(!ui.loaded)jobs.push(loadNodes());
  const results=await Promise.allSettled(jobs);
  const failed=results.find(r=>r.status==='rejected'&&!r.reason?.silent);
  if(failed)throw failed.reason;
}
function openTargetDialog(t=null){
  ui.editingTarget=t?t.id:null;
  $('target-dialog-title').textContent=t?`编辑测速点 · #${t.id}`:'新增测速点';
  const f=$('target-form'); f.reset(); empty($('target-form-error'),'');
  f.elements.namedItem('category').value=t?t.category:'cn';
  syncTargetFormFields();
  if(t){
    f.elements.namedItem('name').value=text(t.name);
    f.elements.namedItem('region').value=text(t.region);
    if(t.carrier)f.elements.namedItem('carrier').value=t.carrier;
    if(t.peer_node_id)f.elements.namedItem('peer_node_id').value=String(t.peer_node_id);
    f.elements.namedItem('host').value=text(t.host);
    f.elements.namedItem('port').value=String(t.port||443);
    f.elements.namedItem('trace_enabled').value=t.trace_enabled?'1':'0';
    f.elements.namedItem('enabled').value=t.enabled?'1':'0';
  }
  open('target-dialog');
}
$('target-category')?.addEventListener('change',syncTargetFormFields);
$('cn-display-interval')?.addEventListener('change',e=>{
  const nextIv=Number(e.target.value||60);
  const maxFast=ui.cnDisplayMaxFastProvs||8;
  const selProvCount=countSelectedCnProvinces();
  if(nextIv<60&&selProvCount>maxFast){
    e.target.value=String(ui.cnDisplayInterval||60);
    window.PulseSelect?.refresh();
    tell(`秒级高频模式（5–30 秒）最多同时勾选 ${maxFast} 个重点省份（当前已勾选 ${selProvCount} 省）；请先精简至 ${maxFast} 个省以内再切换高频。`,true);
    return;
  }
  ui.cnDisplayInterval=[5,10,15,30,60].includes(nextIv)?nextIv:60;
  queueCnDisplaySave(`全国三网重点省份探测频率已设为每 ${ui.cnDisplayInterval} 秒。`,true);
});
for(const btn of document.querySelectorAll('[data-cn-node-pick]')){
  btn.addEventListener('click',()=>{
    const mode=btn.dataset.cnNodePick;
    const nodes=cnAvailableNodes();
    if(mode==='all'){
      ui.cnDisplayNodes=new Set(nodes.map(n=>n.id));
      queueCnDisplaySave(`已全选 ${ui.cnDisplayNodes.size} 台机器参与全国三网检测。`,true);
    }else if(mode==='online'){
      ui.cnDisplayNodes=new Set(nodes.filter(n=>n.status==='online').map(n=>n.id));
      queueCnDisplaySave(`已选择 ${ui.cnDisplayNodes.size} 台在线机器参与全国三网检测。`,true);
    }else{
      if(!ui.cnDisplayNodes.size)return;
      const before=new Set(ui.cnDisplayNodes);
      ui.cnDisplayNodes=new Set();
      queueCnDisplaySave('',true);
      tell('已清空检测机器，三网检测已停止',false,{label:'撤销',onClick:()=>{
        ui.cnDisplayNodes=before;
        queueCnDisplaySave(`已恢复 ${before.size} 台检测机器。`,true);
      }});
    }
  });
}
$('cn-display-all')?.addEventListener('click',()=>{
  const provs=ui.cnDisplayProvinces.length?ui.cnDisplayProvinces:TGT_CN_PROVINCES;
  const cars=ui.cnDisplayCarriers.length?ui.cnDisplayCarriers:TGT_CN_CARRIERS;
  ui.cnDisplaySelected=new Set(provs.flatMap(p=>cars.map(c=>p+c)));
  let downgraded=false;
  if(ui.cnDisplayInterval<60){
    ui.cnDisplayInterval=60;
    downgraded=true;
  }
  const latPanel=document.querySelector('[data-collapse-panel="cn_display"]');
  if(latPanel&&latPanel.classList.contains('is-collapsed')){
    document.querySelector('.panel-toggle-btn[data-panel-toggle="cn_display"]')?.click();
  }
  queueCnDisplaySave(
    downgraded
      ?`已全选全国 ${provs.length} 省共 ${ui.cnDisplaySelected.size} 项三网，频率已自动设为每 60 秒标准模式。`
      :`已全选全国 ${provs.length} 省共 ${ui.cnDisplaySelected.size} 项国内三网。`,
    true
  );
});
$('cn-display-clear')?.addEventListener('click',()=>{
  if(!ui.cnDisplaySelected.size)return;
  const before=new Set(ui.cnDisplaySelected);
  ui.cnDisplaySelected=new Set();
  queueCnDisplaySave('',true);
  tell('已清空省份，前台不再显示三网卡片',false,{label:'撤销',onClick:()=>{
    ui.cnDisplaySelected=before;
    queueCnDisplaySave(`已恢复 ${before.size} 项省份。`,true);
  }});
});
for(const btn of document.querySelectorAll('[data-intl-node-pick]')){
  btn.addEventListener('click',()=>{
    const mode=btn.dataset.intlNodePick;
    const nodes=cnAvailableNodes();
    if(mode==='all'){
      ui.intlNodes=new Set(nodes.map(n=>n.id));
      saveIntlNodes(`已全选 ${ui.intlNodes.size} 台机器参与国际节点检测。`);
    }else if(mode==='online'){
      ui.intlNodes=new Set(nodes.filter(n=>n.status==='online').map(n=>n.id));
      saveIntlNodes(`已选择 ${ui.intlNodes.size} 台在线机器参与国际节点检测。`);
    }else{
      if(!ui.intlNodes.size)return;
      const before=new Set(ui.intlNodes);
      ui.intlNodes=new Set();
      saveIntlNodes();
      tell('已清空检测机器，国际节点检测已停止',false,{label:'撤销',onClick:()=>{
        ui.intlNodes=before;
        saveIntlNodes(`已恢复 ${before.size} 台检测机器。`);
      }});
    }
  });
}
$('new-custom-task')?.addEventListener('click',()=>openCustomTaskDialog());
const ctRows=$('custom-task-rows');
const ctGroupBtn=$('ct-auto-group-btn');
function applyCustomTaskOrder(ranks){
  for(const t of ui.targets){
    if(t.category==='custom'&&ranks.has(t.id))t.sort_order=ranks.get(t.id);
  }
  renderCustomTasks();
}
async function persistCustomTaskOrder(ids){
  if(ui.ctSorting)return;
  ui.ctSorting=true;
  ctGroupBtn.disabled=true;
  const previous=new Map(ui.targets.filter(t=>t.category==='custom').map(t=>[t.id,t.sort_order]));
  try{
    if(ids){
      const run=++ui.targetRun; // Discard reads started before this optimistic update.
      applyCustomTaskOrder(new Map(ids.map((id,i)=>[id,i+1])));
      const result=await api('/api/admin/targets/reorder',{body:{target_ids:ids}});
      if(run!==ui.targetRun||result.order.length!==ids.length||result.order.some((id,i)=>id!==ids[i]))await loadLatencyTargets();
      else writeAdminSnap('targets',ui.targets);
      tell('延迟任务排序已保存并同步至前台。');
    }else{
      const before=ui.targets.filter(t=>t.category==='custom').sort(compareCustomTasks).map(t=>t.id);
      await api('/api/admin/targets/reorder',{body:{mode:'auto_group'}});
      await Promise.all([loadLatencyTargets(),loadNodes()]);
      renderCustomTasks();
      tell('已按 IPv4 → IPv6 自动归组',false,{label:'撤销',onClick:()=>{
        const live=new Set(ui.targets.filter(t=>t.category==='custom').map(t=>t.id));
        persistCustomTaskOrder(before.filter(id=>live.has(id)));
      }});
    }
  }catch(err){
    if(err?.silent)return;
    if(ids)applyCustomTaskOrder(previous);
    try{await loadLatencyTargets();}catch(refreshErr){report(refreshErr);}
    tell(err.message,true);
  }finally{
    ui.ctSorting=false;
    ctGroupBtn.disabled=false;
  }
}
function moveCustomTask(id,down,destination=null){
  if(ui.ctSorting)return;
  const ids=ui.targets.filter(t=>t.category==='custom').sort(compareCustomTasks).map(t=>t.id);
  const from=ids.indexOf(id);
  if(from<0||destination===id)return;
  ids.splice(from,1);
  let to=from+(down?1:-1);
  if(destination!==null){
    const idx=ids.indexOf(destination);
    if(idx<0)return;
    to=idx+(down?1:0);
  }
  if(to<0||to>ids.length||from===to)return;
  ids.splice(to,0,id);
  persistCustomTaskOrder(ids);
}
ctGroupBtn.addEventListener('click',()=>persistCustomTaskOrder(null));
ctRows.addEventListener('click',e=>{
  const btn=e.target.closest('[data-ct-move]');
  if(btn)moveCustomTask(Number(btn.dataset.ctId),btn.dataset.ctMove==='down');
});
ctRows.addEventListener('keydown',e=>{
  const grip=e.target.closest('[data-ct-drag-id]');
  if(!grip||!['ArrowUp','ArrowDown'].includes(e.key))return;
  e.preventDefault();
  moveCustomTask(Number(grip.dataset.ctDragId),e.key==='ArrowDown');
});
let ctDragRow=null;
function clearCustomDropMarks(){
  for(const row of ctRows.querySelectorAll('.is-drop-before,.is-drop-after')){
    row.classList.remove('is-drop-before','is-drop-after');
  }
}
function finishCustomDrag(){
  ctDragRow?.classList.remove('is-dragging');
  ctDragRow=null;
  clearCustomDropMarks();
}
function dropAfter(row,e){
  const box=row.getBoundingClientRect();
  return e.clientY>box.top+box.height/2;
}
ctRows.addEventListener('dragstart',e=>{
  const grip=e.target.closest('[data-ct-drag-id]');
  if(!grip)return;
  if(ui.ctSorting){e.preventDefault();return;}
  ctDragRow=grip.closest('tr');
  e.dataTransfer.setData('text/plain',grip.dataset.ctDragId);
  e.dataTransfer.effectAllowed='move';
  ctDragRow.classList.add('is-dragging');
});
ctRows.addEventListener('dragover',e=>{
  if(!ctDragRow)return;
  const row=e.target.closest('tr[data-ct-id]');
  clearCustomDropMarks();
  if(!row||row===ctDragRow)return;
  e.preventDefault();
  e.dataTransfer.dropEffect='move';
  row.classList.add(dropAfter(row,e)?'is-drop-after':'is-drop-before');
});
ctRows.addEventListener('dragleave',e=>{
  if(ctDragRow&&!ctRows.contains(e.relatedTarget))clearCustomDropMarks();
});
ctRows.addEventListener('drop',e=>{
  if(!ctDragRow)return;
  e.preventDefault();
  const id=Number(ctDragRow.dataset.ctId);
  const row=e.target.closest('tr[data-ct-id]');
  finishCustomDrag();
  if(row)moveCustomTask(id,dropAfter(row,e),Number(row.dataset.ctId));
});
ctRows.addEventListener('dragend',finishCustomDrag);
$('ct-node-search')?.addEventListener('input',e=>{ui.ctNodeQuery=e.target.value;renderCustomTasks();});
for(const btn of document.querySelectorAll('[data-ct-nfilter]'))btn.addEventListener('click',()=>{ui.ctNodeFilter=btn.dataset.ctNfilter;renderCustomTasks();});
for(const btn of document.querySelectorAll('[data-ct-view]')){
  btn.addEventListener('click',()=>{
    ui.customTaskView=btn.dataset.ctView;
    if(panelCollapseState.custom_latency){
      panelCollapseState.custom_latency=false;
      applyPanelCollapse('custom_latency');
      try{localStorage.setItem('pulse.admin.collapsed',JSON.stringify(panelCollapseState));}catch{}
    }
    renderCustomTasks();
  });
}
$('ct-protocol')?.addEventListener('change',syncCustomTaskProtocolHint);
$('ct-set-overview')?.addEventListener('change',e=>{
  e.target.indeterminate=false;
  ui.ctOverviewTouched=true;
  const note=$('ct-set-overview-note');
  if(note)note.hidden=true;
});
function onCustomQuickNodeChange(e){
  const raw=e.target.value;
  if(!raw)return;
  const [fam,name,ip]=raw.split('|');
  const protoEl=$('ct-protocol');
  if(protoEl){
    protoEl.value='icmp';
    syncCustomTaskProtocolHint();
  }
  $('ct-target').value=ip;
  const hint=$('ct-target-hint');
  if(hint)hint.textContent=fam==='v6'
    ?`已自动选用 ICMP（Ping）测机器间 IPv6 延迟（免配端口）；如需测指定业务端口，可切换为 TCP 并填 [${ip}]:端口。`
    :'已自动选用 ICMP（Ping）测机器间延迟（免配端口）；如需测指定业务端口，可切换为 TCP 并补充 :端口。';
  if(!$('ct-name').value.trim()&&name)$('ct-name').value=fam==='v6'?`${name}-v6`:name;
  e.target.value='';
  renderCustomTaskNodeChips();
  $('ct-target').focus();
}
$('ct-target')?.addEventListener('input',renderCustomTaskNodeChips);
$('ct-name')?.addEventListener('input',renderCustomTaskNodeChips);
$('ct-node-quick-v4')?.addEventListener('change',onCustomQuickNodeChange);
$('ct-node-quick-v6')?.addEventListener('change',onCustomQuickNodeChange);
for(const btn of document.querySelectorAll('[data-ct-pick]')){
  btn.addEventListener('click',()=>{
    const mode=btn.dataset.ctPick;
    const poolNodes=eligibleCustomTaskNodes();
    ui.ctNodesTouched=true;
    if(mode==='all')ui.customTaskSelectedNodes=new Set(poolNodes.map(n=>n.id));
    else if(mode==='online')ui.customTaskSelectedNodes=new Set(poolNodes.filter(n=>n.status==='online').map(n=>n.id));
    else ui.customTaskSelectedNodes=new Set();
    renderCustomTaskNodeChips();
  });
}
$('custom-task-form')?.addEventListener('submit',e=>{
  e.preventDefault();
  const btn=$('save-custom-task'); if(btn.disabled)return;
  btn.disabled=true; empty($('custom-task-error'),'');
  (async()=>{
    const proto=$('ct-protocol').value||'tcp';
    const fam=detectCustomTaskDialogFamily();
    syncCustomTaskSelection(fam,eligibleCustomTaskNodes(fam));
    const body={
      name:text($('ct-name').value),
      category:'custom',
      protocol:proto,
      target:text($('ct-target').value),
      interval_sec:Number($('ct-interval').value)||60,
      node_ids:[...ui.customTaskSelectedNodes],
      enabled:!!$('ct-enabled').checked,
    };
    const {editingCustomTask,ctOverviewInitial,ctOverviewTouched}=ui;
    const ovEl=$('ct-set-overview');
    if(!editingCustomTask||!ovEl?.indeterminate)body.set_as_overview=!!ovEl?.checked;
    const path=editingCustomTask?`/api/admin/targets/${editingCustomTask}/edit`:'/api/admin/targets';
    await api(path,{body});
    close('custom-task-dialog');
    await Promise.all([loadNodes(),loadLatencyTargets()]);
    renderCustomTasks();
    let ovNote='';
    if(body.set_as_overview===true&&(!editingCustomTask||ctOverviewTouched||ctOverviewInitial!=='all')){
      ovNote='，并已设为所选机器概览页默认展示';
    }else if(editingCustomTask&&body.set_as_overview===false&&ctOverviewInitial!=='none'){
      ovNote='，并已取消所选机器概览页默认展示';
    }
    tell(editingCustomTask?`自定义延迟任务已更新${ovNote}。`:`自定义延迟任务已新增${ovNote}，选中机器将在 5 秒内开始探测。`);
  })().catch(err=>{if(!err.silent)empty($('custom-task-error'),err.message);}).finally(()=>{btn.disabled=false;});
});
$('target-form').addEventListener('submit',e=>{
  e.preventDefault();
  const btn=$('save-target'); if(btn.disabled)return;
  btn.disabled=true; empty($('target-form-error'),'');
  (async()=>{
    const fd=new FormData(e.target), cat=fd.get('category');
    const body={
      name:text(fd.get('name')), category:cat,
      region:cat==='mesh'?'':text(fd.get('region')),
      carrier:cat==='mesh'?'':text(fd.get('carrier')),
      peer_node_id:cat==='mesh'?Number(fd.get('peer_node_id'))||null:null,
      host:text(fd.get('host')), port:Number(fd.get('port')),
      trace_enabled:cat==='cn'&&fd.get('trace_enabled')==='1',
      enabled:fd.get('enabled')==='1'
    };
    const path=ui.editingTarget?`/api/admin/targets/${ui.editingTarget}/edit`:'/api/admin/targets';
    await api(path,{body});
    close('target-dialog'); await loadLatencyTargets(); tell(ui.editingTarget?'观测端点已更新。':'观测端点已新增。');
  })().catch(err=>{if(!err.silent)empty($('target-form-error'),err.message);}).finally(()=>{btn.disabled=false;});
});
async function showReport(n){
  reportNode=n.id;$('report-form').reset();$('report-title').textContent=n.name+' · 观测报告';reportStatus('');
  if(!ui.targets.length){try{await loadLatencyTargets();}catch{}}
  const cnList=ui.targets.filter(t=>t.category==='cn');
  $('trace-target').replaceChildren(option('',cnList.length?'请选择国内三网端点':'请先到「观测端点」新增国内端点'),...cnList.map(t=>option(String(t.id),`${t.name} (${t.region}·${t.carrier})`)));
  $('report-kind').dispatchEvent(new Event('change'));
  open('report-dialog');
}
$('report-kind').addEventListener('change',()=>{
  const k=$('report-kind').value;
  $('bgp-input').hidden=k!=='bgp';
  $('trace-input').hidden=k!=='trace';
});
$('report-dialog').addEventListener('close',()=>{reportNode=null;$('report-form').reset();});
$('report-form').addEventListener('submit',e=>{e.preventDefault();const id=reportNode,kind=$('report-kind').value;if(!integer(id)||!['bgp','trace'].includes(kind))return;
  return busy($('report-submit'),async()=>{
    try{
      let body;
      if(kind==='bgp'){const address=$('report-address').value.trim();if(!address)throw Error('填写此节点的公网 IP。');body={address};}
      else{const tid=Number($('trace-target').value),file=$('trace-file').files[0];if(!integer(tid))throw Error('请选择国内观测端点。');if(!file||file.size>131072)throw Error('请选择不超过 128 KiB 的 MTR / 逐跳 JSON 文件。');const parsed=JSON.parse(await file.text());body={...(Array.isArray(parsed)?{hops:parsed}:parsed),target_id:tid,protocol:$('trace-protocol').value,family:$('trace-family').value,route_label:$('trace-label').value.trim()};}
      reportStatus('正在读取或导入…');await api(`/api/admin/nodes/${id}/${kind}`,{body});if(reportNode===id&&$('report-dialog').open)reportStatus('已保存；发布节点详情可直接查看。');
    }catch(err){if(!err.silent&&reportNode===id&&$('report-dialog').open)reportStatus(err.message);}
  });
});

const IPQ_KEYS=['abuseipdb','ip2location','ipapi_is'];
const IPQ_QUOTAS={abuseipdb:'免费 1,000 次/天',ip2location:'免费 30,000 次/月',ipapi_is:'免费 1,000 次/天'};
function renderIpqKeyStatus(){
  for(const k of IPQ_KEYS){
    const info=ui.ipqKeyInfo?.[k]||{};
    const marked=ui.ipqClearKeys.has(k);
    const st=$('ipq-st-'+k);
    if(st)st.textContent=marked?'（保存后清除）':info.configured?`（已配置 ${info.preview}）`:`（未配置 · ${IPQ_QUOTAS[k]}）`;
    const btn=document.querySelector(`[data-clear-ipq-key="${k}"]`);
    if(btn)btn.textContent=marked?'撤销':'清除';
  }
}
function applyIpqConfigData(cfg){
  const sel=$('ipq-cfg-interval');
  if(sel&&typeof cfg.interval==='number')sel.value=String(cfg.interval);
  ui.ipqKeyInfo=cfg.keys||{};
  ui.ipqClearKeys.clear();
  for(const k of IPQ_KEYS){
    const inp=$('ipq-key-'+k);
    if(inp)inp.value='';
  }
  renderIpqKeyStatus();
}
async function saveIpqConfig(triggerAll, btn){
  await busy(btn,async()=>{
    const interval=Number($('ipq-cfg-interval')?.value??604800);
    const keys={};
    for(const k of IPQ_KEYS){
      const v=($('ipq-key-'+k)?.value||'').trim();
      if(v)keys[k]=v;
    }
    const clearKeys=[...ui.ipqClearKeys].filter(k=>!keys[k]);
    const res=await api('/api/admin/ipquality/config',{body:{interval,enabled:true,keys,clear_keys:clearKeys,trigger_all:triggerAll}});
    if(res.config)applyIpqConfigData(res.config);
    tell(triggerAll?`IP 质量配置已保存，并向 ${res.triggered||0} 台节点下发立即检测。`:'IP 质量检测配置已保存。');
  });
}
$('ipq-cfg-save')?.addEventListener('click',()=>saveIpqConfig(false,$('ipq-cfg-save')));
$('ipq-cfg-save-run')?.addEventListener('click',()=>saveIpqConfig(true,$('ipq-cfg-save-run')));
// 清除 only marks the key; it is removed on the next save and can be taken back until then.
document.querySelectorAll('[data-clear-ipq-key]').forEach(btn=>btn.addEventListener('click',()=>{
  const k=btn.dataset.clearIpqKey;
  if(!IPQ_KEYS.includes(k))return;
  if(ui.ipqClearKeys.has(k))ui.ipqClearKeys.delete(k);
  else{ui.ipqClearKeys.add(k);const inp=$('ipq-key-'+k);if(inp)inp.value='';}
  renderIpqKeyStatus();
}));
for(const k of IPQ_KEYS)$('ipq-key-'+k)?.addEventListener('input',e=>{
  if(e.target.value.trim()&&ui.ipqClearKeys.delete(k))renderIpqKeyStatus();
});

const speedCfgState={provinces:[],carriers:['电信','联通','移动'],selected:new Set(),max:18,interval:604800,enabled:true};
function applySpeedConfigData(res){
  speedCfgState.provinces=Array.isArray(res.provinces)?res.provinces:[];
  speedCfgState.carriers=Array.isArray(res.carriers)&&res.carriers.length?res.carriers:['电信','联通','移动'];
  speedCfgState.max=Number(res.max_targets)||18;
  speedCfgState.selected=new Set(Array.isArray(res.config?.targets)?res.config.targets:[]);
  speedCfgState.interval=typeof res.config?.interval==='number'?res.config.interval:604800;
  speedCfgState.enabled=res.config?.enabled!==false;
  const sel=$('speed-cfg-interval');
  if(sel)sel.value=String(speedCfgState.interval);
  renderSpeedCfgGrid();
}
function renderSpeedCfgGrid(){
  const grid=$('speed-cfg-grid'), cnt=$('speed-cfg-count');
  if(!grid||!cnt)return;
  const n=speedCfgState.selected.size, max=speedCfgState.max;
  cnt.textContent=n===0
    ?`当前未勾选测速点（默认不选，最多可选 ${max} 个；勾选保存后按周期串行测速）`
    :`已选 ${n} / ${max} 个测速点（定时自动串行测速）`;
  grid.replaceChildren();
  const frag=document.createDocumentFragment();
  for(const prov of speedCfgState.provinces){
    const box=make('div',undefined,'speed-prov-box');
    const keys=speedCfgState.carriers.map(car=>prov+car);
    const allOn=keys.every(k=>speedCfgState.selected.has(k));
    const name=make('strong',prov,'route-prov-toggle'+(allOn?' is-all':''));
    name.tabIndex=0;
    name.role='button';
    name.title=allOn?`点击取消${prov}三网`:`点击全选${prov}三网`;
    const toggleProv=()=>{
      if(keys.every(k=>speedCfgState.selected.has(k))){keys.forEach(k=>speedCfgState.selected.delete(k));renderSpeedCfgGrid();return;}
      const missing=keys.filter(k=>!speedCfgState.selected.has(k));
      if(speedCfgState.selected.size+missing.length>max){tell(`最多选 ${max} 个测速点，还能再选 ${max-speedCfgState.selected.size} 个。先取消一些再选${prov}。`,true);return;}
      missing.forEach(k=>speedCfgState.selected.add(k));
      renderSpeedCfgGrid();
    };
    name.addEventListener('click',toggleProv);
    name.addEventListener('keydown',e=>{if(e.key==='Enter'||e.key===' '){e.preventDefault();toggleProv();}});
    const btns=make('div',undefined,'speed-prov-btns');
    for(const car of speedCfgState.carriers){
      const key=prov+car, on=speedCfgState.selected.has(key);
      const b=make('button',car,'speed-chip'+(on?' on':''));
      b.type='button';
      b.setAttribute('aria-pressed',String(on));
      b.disabled=!on&&n>=max;
      b.addEventListener('click',()=>{
        if(speedCfgState.selected.has(key))speedCfgState.selected.delete(key);
        else if(speedCfgState.selected.size<max)speedCfgState.selected.add(key);
        renderSpeedCfgGrid();
      });
      btns.append(b);
    }
    box.append(name,btns);
    frag.append(box);
  }
  grid.append(frag);
}
document.querySelectorAll('[data-speed-preset]').forEach(btn=>btn.addEventListener('click',()=>{
  speedCfgState.selected=new Set();
  renderSpeedCfgGrid();
}));
async function saveSpeedConfig(triggerAll, btn){
  if(triggerAll&&!speedCfgState.selected.size){tell('请先勾选至少 1 个要立即测速的省份运营商。',true);return;}
  await busy(btn,async()=>{
    const interval=Number($('speed-cfg-interval')?.value??604800);
    const res=await api('/api/admin/speed/config',{body:{targets:[...speedCfgState.selected],interval,enabled:true,trigger_all:triggerAll}});
    if(res.config)speedCfgState.selected=new Set(res.config.targets);
    renderSpeedCfgGrid();
    if(!speedCfgState.selected.size){
      tell('单线程测速配置已清空（当前不自动执行定时测速）。');
    }else{
      tell(triggerAll?`已保存 ${speedCfgState.selected.size} 个测速点，并向 ${res.triggered||0} 台节点下发立即测速。`:`单线程测速配置已保存（共 ${speedCfgState.selected.size} 个测速点）。`);
    }
  });
}
$('speed-cfg-save')?.addEventListener('click',()=>saveSpeedConfig(false,$('speed-cfg-save')));
$('speed-cfg-save-run')?.addEventListener('click',()=>saveSpeedConfig(true,$('speed-cfg-save-run')));

const CN_PROVINCE_ORDER = ['北京','天津','河北','山西','内蒙古','辽宁','吉林','黑龙江','上海','江苏','浙江','安徽','福建','江西','山东','河南','湖北','湖南','广东','广西','海南','重庆','四川','贵州','云南','西藏','陕西','甘肃','青海','宁夏','新疆'];
const ROUTE_CARRIER_ORDER = ['电信','联通','移动'];
function allRouteTargetKeys(provs = CN_PROVINCE_ORDER, cars = ROUTE_CARRIER_ORDER) {
  const out = [];
  for (const p of provs) for (const c of cars) out.push(`${p}:${c}`);
  return out;
}
const routeCfgState = {
  provinces: CN_PROVINCE_ORDER,
  carriers: ROUTE_CARRIER_ORDER,
  selectedTargets: new Set(allRouteTargetKeys()),
  selectedNodes: new Set(),
  loaded: false
};
function updateRouteSummaryText() {
  const sum = $('route-cfg-summary');
  if (!sum) return;
  const en = $('route-cfg-enabled') ? !!$('route-cfg-enabled').checked : true;
  const ob = $('route-cfg-outbound') ? !!$('route-cfg-outbound').checked : true;
  const delayVal = Number($('route-cfg-delay')?.value ?? 600);
  const ivVal = Number($('route-cfg-interval')?.value ?? 86400);
  const pVal = $('route-cfg-proto')?.value || 'both';
  const dTxt = delayVal === 0 ? '上线立即首跑' : `上线 ${Math.round(delayVal / 60)} 分钟首跑`;
  const iTxt = ivVal === 0 ? '仅手动周期' : `每 ${Math.round(ivVal / 3600)} 小时更新`;
  const pTxt = pVal === 'both' ? 'TCP+ICMP' : pVal.toUpperCase();
  const totalSlots = routeCfgState.provinces.length * routeCfgState.carriers.length;
  const tCnt = routeCfgState.selectedTargets.size;
  const provSet = new Set([...routeCfgState.selectedTargets].map(k => k.split(':')[0]).filter(Boolean));
  const sTxt = tCnt >= totalSlots ? '全国 31 省三网' : (tCnt === 0 ? '未勾选省份' : `已选 ${provSet.size} 省（${tCnt} 项）`);
  const nCnt = routeCfgState.selectedNodes.size;
  if (!en) {
    sum.textContent = '自动路由追踪已停用（仍支持点击右侧「选机 / 定时」或「保存并立即追踪」手动触发）。';
  } else if (nCnt === 0 || tCnt === 0) {
    sum.textContent = `当前未启用自动追踪（已选 ${nCnt} 台机器 · ${sTxt}）· 勾选机器与追踪省份并保存后按周期自动更新。`;
  } else {
    sum.textContent = `已选 ${nCnt} 台机器 · ${sTxt} · ${dTxt} · ${iTxt} · ${pTxt}${ob ? ' + 去程' : ''}（依赖节点安装 mtr，新版脚本已自动安装）。`;
  }
}
function renderRouteCfgPanel() {
  const nodePool = $('route-cfg-node-chips');
  const nodeCntEl = $('route-nodes-count');
  const grid = $('route-cfg-grid');
  const tgtCntEl = $('route-targets-count');
  const nodes = ui.nodes.filter(n => integer(n.id));
  if (nodes.length) {
    const validIds = new Set(nodes.map(n => n.id));
    for (const nid of [...routeCfgState.selectedNodes]) {
      if (!validIds.has(nid)) routeCfgState.selectedNodes.delete(nid);
    }
  }
  const pickedNodeCnt = routeCfgState.selectedNodes.size;
  if (nodeCntEl) {
    nodeCntEl.textContent = `（已选 ${pickedNodeCnt} / ${nodes.length} 台 · 新接入机器默认不勾选）`;
  }
  if (nodePool) {
    nodePool.replaceChildren();
    if (!nodes.length) {
      nodePool.append(make('span', !ui.loaded ? '正在读取机器列表…' : '暂无已接入机器，请先前往「机器」页面添加机器。', 'muted tiny'));
    } else {
      const nFrag = document.createDocumentFragment();
      for (const n of nodes) {
        const on = routeCfgState.selectedNodes.has(n.id);
        const btn = make('button', undefined, 'ct-chip' + (on ? ' on' : ''));
        btn.type = 'button';
        btn.dataset.routeNodeId = String(n.id);
        btn.setAttribute('aria-pressed', String(on));
        const dot = make('i', undefined, 'ct-dot' + (n.status === 'online' ? ' is-online' : ''));
        dot.setAttribute('aria-hidden', 'true');
        btn.append(dot, make('span', n.name || `#${n.id}`));
        btn.addEventListener('click', () => {
          if (routeCfgState.selectedNodes.has(n.id)) routeCfgState.selectedNodes.delete(n.id);
          else routeCfgState.selectedNodes.add(n.id);
          renderRouteCfgPanel();
        });
        nFrag.append(btn);
      }
      nodePool.append(nFrag);
    }
  }
  document.querySelectorAll('[data-route-node-pick]').forEach(btn => {
    const mode = btn.dataset.routeNodePick;
    if (mode === 'none') btn.disabled = pickedNodeCnt === 0;
    else if (mode === 'all') btn.disabled = nodes.length === 0 || pickedNodeCnt >= nodes.length;
    else if (mode === 'online') btn.disabled = nodes.filter(n => n.status === 'online').length === 0;
  });
  const provs = routeCfgState.provinces;
  const cars = routeCfgState.carriers;
  const totalSlots = provs.length * cars.length;
  const selCnt = routeCfgState.selectedTargets.size;
  if (tgtCntEl) {
    tgtCntEl.textContent = selCnt >= totalSlots
      ? `（已全选全国 31 省三网 ${selCnt} / ${totalSlots} 个端点 · 点击省名可整省切换）`
      : selCnt === 0
        ? `（当前未勾选追踪省份 0 / ${totalSlots} · 请点选省份或点击右侧「全选全国三网」）`
        : `（已选 ${selCnt} / ${totalSlots} 个端点 · 点击省名可整省切换）`;
  }
  document.querySelectorAll('[data-route-preset]').forEach(btn => {
    const p = btn.dataset.routePreset;
    if (p === 'all') btn.disabled = selCnt >= totalSlots;
    else if (p === 'clear') btn.disabled = selCnt === 0;
  });
  if (grid) {
    grid.replaceChildren();
    const frag = document.createDocumentFragment();
    for (const prov of provs) {
      const box = make('div', undefined, 'speed-prov-box');
      const allProvOn = cars.every(c => routeCfgState.selectedTargets.has(`${prov}:${c}`));
      const name = make('strong', prov, 'route-prov-toggle' + (allProvOn ? ' is-all' : ''));
      name.tabIndex = 0;
      name.role = 'button';
      name.title = allProvOn ? `点击取消${prov}三网` : `点击全选${prov}三网`;
      const toggleProv = () => {
        const curAll = cars.every(c => routeCfgState.selectedTargets.has(`${prov}:${c}`));
        for (const c of cars) {
          const k = `${prov}:${c}`;
          if (curAll) routeCfgState.selectedTargets.delete(k);
          else routeCfgState.selectedTargets.add(k);
        }
        renderRouteCfgPanel();
      };
      name.addEventListener('click', toggleProv);
      name.addEventListener('keydown', e => {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggleProv(); }
      });
      const btns = make('div', undefined, 'speed-prov-btns');
      for (const car of cars) {
        const key = `${prov}:${car}`, on = routeCfgState.selectedTargets.has(key);
        const b = make('button', car, 'speed-chip' + (on ? ' on' : ''));
        b.type = 'button';
        b.dataset.routeTarget = key;
        b.setAttribute('aria-pressed', String(on));
        b.addEventListener('click', () => {
          if (routeCfgState.selectedTargets.has(key)) routeCfgState.selectedTargets.delete(key);
          else routeCfgState.selectedTargets.add(key);
          renderRouteCfgPanel();
        });
        btns.append(b);
      }
      box.append(name, btns);
      frag.append(box);
    }
    grid.append(frag);
  }
  updateRouteSummaryText();
}
document.querySelectorAll('[data-route-node-pick]').forEach(btn => btn.addEventListener('click', () => {
  const mode = btn.dataset.routeNodePick;
  if (mode === 'none') routeCfgState.selectedNodes.clear();
  else if (mode === 'all') routeCfgState.selectedNodes = new Set(ui.nodes.filter(n => integer(n.id)).map(n => n.id));
  else if (mode === 'online') routeCfgState.selectedNodes = new Set(ui.nodes.filter(n => integer(n.id) && n.status === 'online').map(n => n.id));
  renderRouteCfgPanel();
}));
document.querySelectorAll('[data-route-preset]').forEach(btn => btn.addEventListener('click', () => {
  const mode = btn.dataset.routePreset;
  if (mode === 'clear') routeCfgState.selectedTargets.clear();
  else routeCfgState.selectedTargets = new Set(allRouteTargetKeys(routeCfgState.provinces, routeCfgState.carriers));
  renderRouteCfgPanel();
}));
for (const id of ['route-cfg-interval', 'route-cfg-delay', 'route-cfg-proto', 'route-cfg-enabled', 'route-cfg-outbound']) {
  $(id)?.addEventListener('change', updateRouteSummaryText);
}
function applyRouteConfigData(raw){
  const cfg = (raw && raw.config && typeof raw.config === 'object') ? raw.config : (raw || {});
  if (Array.isArray(raw?.provinces) && raw.provinces.length) routeCfgState.provinces = raw.provinces;
  if (Array.isArray(raw?.carriers) && raw.carriers.length) routeCfgState.carriers = raw.carriers;
  const iv=$('route-cfg-interval'), dl=$('route-cfg-delay'), pr=$('route-cfg-proto');
  const en=$('route-cfg-enabled'), ob=$('route-cfg-outbound');
  if(iv&&typeof cfg.interval==='number')iv.value=String(cfg.interval);
  if(dl&&typeof cfg.initial_delay==='number')dl.value=String(cfg.initial_delay);
  const protos=Array.isArray(cfg.protocols)?cfg.protocols:['tcp','icmp'];
  const pVal=(protos.includes('tcp')&&protos.includes('icmp'))?'both':(protos[0]||'tcp');
  if(pr)pr.value=pVal;
  if(en)en.checked=cfg.enabled!==false;
  if(ob)ob.checked=cfg.include_outbound!==false;
  if (Array.isArray(cfg.targets)) {
    routeCfgState.selectedTargets = new Set(cfg.targets);
  } else {
    routeCfgState.selectedTargets = new Set(allRouteTargetKeys(routeCfgState.provinces, routeCfgState.carriers));
  }
  if (Array.isArray(cfg.node_ids)) {
    routeCfgState.selectedNodes = new Set(cfg.node_ids.filter(integer));
  }
  routeCfgState.loaded = true;
  window.PulseSelect?.refresh();
  renderRouteCfgPanel();
}
async function saveRouteConfig(triggerAll, btn){
  if (triggerAll && !routeCfgState.selectedNodes.size) {
    tell('请先勾选至少 1 台要执行路由追踪的检测机器。', true);
    return;
  }
  if (triggerAll && !routeCfgState.selectedTargets.size) {
    tell('请先勾选至少 1 个要追踪的省份运营商。', true);
    return;
  }
  await busy(btn,async()=>{
    const interval=Number($('route-cfg-interval')?.value??86400);
    const initial_delay=Number($('route-cfg-delay')?.value??600);
    const pVal=$('route-cfg-proto')?.value||'both';
    const protocols=pVal==='both'?['tcp','icmp']:[pVal];
    const enabled=$('route-cfg-enabled')?!!$('route-cfg-enabled').checked:true;
    const include_outbound=$('route-cfg-outbound')?!!$('route-cfg-outbound').checked:true;
    const targets=[...routeCfgState.selectedTargets];
    const node_ids=[...routeCfgState.selectedNodes];
    const res=await api('/api/admin/route/config',{body:{enabled,interval,initial_delay,protocols,include_outbound,targets,node_ids,trigger_all:triggerAll}});
    if(res.config)applyRouteConfigData(res);
    if (!targets.length || !node_ids.length) {
      tell('路由追踪配置已保存（当前未同时勾选机器与省份，暂不自动执行定时追踪）。');
    } else {
      tell(triggerAll?`路由配置已保存，并向 ${res.triggered||0} 台已选机器下发立即路由追踪。`:`回程与去程路由追踪配置已保存（${node_ids.length} 台机器 · ${targets.length} 个端点）。`);
    }
  });
}
$('route-cfg-save')?.addEventListener('click',()=>saveRouteConfig(false,$('route-cfg-save')));
$('route-cfg-save-run')?.addEventListener('click',()=>saveRouteConfig(true,$('route-cfg-save-run')));

/* 定向选机执行与定时预约 */
const TASK_KIND_META = {
  ipquality: {
    label: 'IP 质量检测',
    short: 'IP 质量',
    subtitle: '针对所选机器立即执行双栈 IP 质量检测，或预约在特定时间点自动执行一次。'
  },
  speedtest: {
    label: '单线程测速',
    short: '单线程测速',
    subtitle: '针对所选机器按当前已保存的测速点立即跑一次单线程测速，或预约在晚高峰等时间点执行。'
  },
  route: {
    label: '路由追踪',
    short: '路由追踪',
    subtitle: '针对所选机器按当前已保存的追踪省份与协议立即执行回程与去程路由追踪，或预约在指定时间点自动追踪。'
  },
  block: {
    label: 'IP 封锁检测',
    short: '封锁检测',
    subtitle: '针对所选机器立即对国内测试点执行双栈 ICMP + TCP 封锁探测，或预约在指定时间点自动检测。'
  }
};
const taskDialogState = { kind: 'speedtest', mode: 'now', selected: new Set(), search: '' };
function scopeSummary(opts) {
  const o = opts || {};
  const regions = Array.isArray(o.regions) && o.regions.length ? (o.regions.length > 4 ? `${o.regions.slice(0, 4).join('·')} 等 ${o.regions.length} 省` : o.regions.join('·')) : '已保存范围';
  const carriers = Array.isArray(o.carriers) && o.carriers.length ? o.carriers.join('/') : '三网';
  const proto = Array.isArray(o.protocols) && o.protocols.length === 1 ? ` · 仅 ${o.protocols[0].toUpperCase()}` : '';
  return (Array.isArray(o.regions) && o.regions.length) || (Array.isArray(o.carriers) && o.carriers.length) || proto
    ? `${regions} · ${carriers}${proto}`
    : '当前面板配置';
}

function pad2(n) { return String(n).padStart(2, '0'); }
function formatLocalDateInput(d) {
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
}
function formatLocalTimeInput(d) {
  return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}
function setTaskScheduleDateObj(d) {
  if ($('task-run-date')) $('task-run-date').value = formatLocalDateInput(d);
  if ($('task-run-time')) $('task-run-time').value = formatLocalTimeInput(d);
  updateTaskSchedulePreview();
}
function parseScheduledEpoch() {
  const ds = $('task-run-date')?.value || '';
  const ts = $('task-run-time')?.value || '';
  if (!/^\d{4}-\d{2}-\d{2}$/.test(ds) || !/^\d{2}:\d{2}/.test(ts)) return null;
  const [y, mo, da] = ds.split('-').map(Number);
  const [hh, mm] = ts.split(':').map(Number);
  const dt = new Date(y, mo - 1, da, hh, mm, 0, 0);
  if (!Number.isFinite(dt.getTime())) return null;
  return Math.floor(dt.getTime() / 1000);
}
function formatRelativeDelta(sec) {
  if (sec <= 0) return '即将执行';
  if (sec < 60) return '不到 1 分钟后';
  const mins = Math.round(sec / 60);
  if (mins < 60) return `约 ${mins} 分钟后`;
  const hrs = Math.floor(mins / 60);
  const remMin = mins % 60;
  if (hrs < 24) return remMin ? `约 ${hrs} 小时 ${remMin} 分钟后` : `约 ${hrs} 小时后`;
  const days = Math.floor(hrs / 24);
  const remHr = hrs % 24;
  return remHr ? `约 ${days} 天 ${remHr} 小时后` : `约 ${days} 天后`;
}
function taskStatusInfo(t) {
  const nowSec = Math.floor(Date.now() / 1000);
  if (t.status === 'pending') {
    if (t.run_at <= nowSec) return { label: '已到点 · 等待上线', cls: 'is-waiting', rel: '30 分钟内节点上线将自动补发' };
    return { label: '待执行', cls: 'is-pending', rel: formatRelativeDelta(t.run_at - nowSec) };
  }
  if (t.status === 'dispatched') {
    const dt = t.dispatched_at ? new Date(t.dispatched_at * 1000).toLocaleTimeString('zh-CN', { hour12: false }) : '';
    return { label: '已下发执行', cls: 'is-dispatched', rel: dt ? `已于 ${dt} 下发至 Agent` : '已由 Agent 签收执行' };
  }
  if (t.status === 'cancelled') return { label: '已取消', cls: 'is-cancelled', rel: '管理员已取消' };
  return { label: '已过期', cls: 'is-expired', rel: '到点后 30 分钟内节点持续离线' };
}
function buildScheduledRow(t, compact = false) {
  const row = make('div', undefined, 'sched-row' + (t.status !== 'pending' ? ' is-dim' : ''));
  row.dataset.schedTaskId = String(t.id);
  const left = make('div', undefined, 'sched-row-left');
  const meta = TASK_KIND_META[t.kind] || { short: t.kind, label: t.kind };
  if (!compact) {
    left.append(make('span', meta.short, 'sched-kind-tag is-' + t.kind));
  }
  const nodeChip = make('span', undefined, 'sched-node-chip');
  const liveNode = nodeById(t.node_id) || { name: t.node_name, location: t.node_location, group_name: t.node_group, geo: t.node_geo };
  nodeChip.append(buildFlagElement(liveNode), make('span', text(t.node_name) || `#${t.node_id}`, 'sched-node-name'));
  left.append(nodeChip);
  const st = taskStatusInfo(t);
  const timeCol = make('span', undefined, 'sched-time-col');
  timeCol.append(make('strong', time(t.run_at)), make('span', st.rel, 'sched-time-rel'));
  left.append(timeCol);
  if (t.kind === 'route') {
    const sc = make('span', scopeSummary(t.options), 'sched-scope');
    sc.title = '追踪范围：' + scopeSummary(t.options);
    left.append(sc);
  }

  const right = make('div', undefined, 'sched-row-right');
  right.append(make('span', st.label, 'sched-st ' + st.cls));
  const actBtn = make('button', t.status === 'pending' ? '取消' : '移除', 'btn small' + (t.status === 'pending' ? ' danger-link' : ''));
  actBtn.type = 'button';
  actBtn.dataset.schedAction = t.status === 'pending' ? 'cancel' : 'delete';
  actBtn.dataset.schedId = String(t.id);
  actBtn.addEventListener('click', () => busy(actBtn, async () => {
    const action = t.status === 'pending' ? 'cancel' : 'delete';
    await api(`/api/admin/scheduled-tasks/${t.id}/${action}`, { body: {} });
    await loadScheduledTasks();
    tell(action === 'cancel' ? '已取消该预约任务。' : '已移除预约记录。');
  }));
  right.append(actBtn);
  row.append(left, right);
  return row;
}
function applyScheduledTasksData(res) {
  ui.scheduledTasks = Array.isArray(res?.tasks) ? res.tasks : [];
  const counts = res?.pending_counts || {};
  ui.pendingCounts = {
    ipquality: Number(counts.ipquality) || 0,
    speedtest: Number(counts.speedtest) || 0,
    route: Number(counts.route) || 0,
    block: Number(counts.block) || 0
  };
  renderScheduledQueues();
}
function renderScheduledQueues() {
  for (const k of ['ipquality', 'speedtest', 'route', 'block']) {
    const badgeEl = $('sched-badge-' + k);
    const cnt = ui.pendingCounts[k] || 0;
    if (badgeEl) {
      badgeEl.textContent = String(cnt);
      badgeEl.hidden = cnt <= 0;
    }
  }
  const panel = $('sched-queue-panel');
  const listEl = $('sched-queue-list');
  const sumEl = $('sched-queue-summary');
  if (panel && listEl) {
    const pendingList = ui.scheduledTasks.filter(t => t.status === 'pending');
    const recentList = ui.scheduledTasks.filter(t => t.status !== 'pending').slice(0, 8);
    const combined = [...pendingList, ...recentList];
    panel.hidden = combined.length === 0;
    listEl.replaceChildren();
    if (combined.length) {
      const frag = document.createDocumentFragment();
      for (const t of combined) frag.append(buildScheduledRow(t, false));
      listEl.append(frag);
      if (sumEl) {
        sumEl.textContent = pendingList.length
          ? `当前 ${pendingList.length} 条待执行预约（近期记录 ${recentList.length} 条）· 到点后目标节点 5 秒内自动触发。`
          : `近期共 ${recentList.length} 条定向预约记录，当前无排队中的待执行任务。`;
      }
    }
  }
  renderTaskDialogQueue();
}
function renderTaskDialogQueue() {
  const sec = $('task-dialog-queue-sec');
  const box = $('task-dialog-queue');
  const cntEl = $('task-dialog-queue-count');
  if (!sec || !box) return;
  const items = ui.scheduledTasks.filter(t => t.status === 'pending' && t.kind === taskDialogState.kind);
  sec.hidden = items.length === 0;
  if (cntEl) cntEl.textContent = `${items.length} 条`;
  box.replaceChildren();
  if (!items.length) return;
  const frag = document.createDocumentFragment();
  for (const t of items) frag.append(buildScheduledRow(t, true));
  box.append(frag);
}
async function loadScheduledTasks() {
  const res = await api('/api/admin/scheduled-tasks');
  applyScheduledTasksData(res);
  return res;
}
function updateTaskSchedulePreview() {
  const preview = $('task-schedule-preview');
  const submit = $('task-run-submit');
  const selCount = taskDialogState.selected.size;
  const meta = TASK_KIND_META[taskDialogState.kind] || TASK_KIND_META.speedtest;
  const countEl = $('task-node-selected-count');
  const connectedTotal = ui.nodes.filter(n => n.connected).length;
  if (countEl) countEl.textContent = `已选 ${selCount} / ${connectedTotal} 台`;

  if (taskDialogState.mode === 'now') {
    if (submit) {
      submit.textContent = selCount ? `立即执行${meta.short}（${selCount} 台）` : `立即执行${meta.short}`;
      submit.disabled = selCount === 0;
    }
    if ($('task-foot-hint')) $('task-foot-hint').textContent = '仅向已选机器下发指令，不影响全局定时周期。';
    return;
  }
  const ep = parseScheduledEpoch();
  const nowSec = Math.floor(Date.now() / 1000);
  let valid = false;
  if (!preview) return;
  if (!ep) {
    preview.textContent = '请选择有效的计划执行日期与时间。';
    preview.classList.add('is-invalid');
  } else if (ep < nowSec - 30) {
    preview.textContent = '所选时间早于当前时间，请选择未来的时间点。';
    preview.classList.add('is-invalid');
  } else if (ep > nowSec + 30 * 86400) {
    preview.textContent = '定时预约最多支持未来 30 天内，请缩短预约跨度。';
    preview.classList.add('is-invalid');
  } else {
    valid = true;
    preview.classList.remove('is-invalid');
    const rel = formatRelativeDelta(ep - nowSec);
    const who = selCount === 1
      ? `「${nodeById([...taskDialogState.selected][0])?.name || '已选机器'}」`
      : (selCount > 1 ? `已选 ${selCount} 台机器` : '所选机器');
    preview.textContent = `将于 ${time(ep)}（${rel}）自动向 ${who} 下发${meta.label}。若届时节点短暂离线，30 分钟内上线仍会自动补跑。`;
  }
  if (submit) {
    submit.textContent = selCount ? `创建预约（${selCount} 台）` : '创建定时预约';
    submit.disabled = selCount === 0 || !valid;
  }
  if ($('task-foot-hint')) $('task-foot-hint').textContent = '预约持久化保存于管理站数据库，服务重启不丢失，随时可取消。';
}
function renderTaskNodeGrid() {
  const grid = $('task-node-grid');
  const emptyEl = $('task-node-empty');
  const searchWrap = $('task-node-search-wrap');
  if (!grid || !emptyEl) return;
  if (searchWrap) searchWrap.hidden = ui.nodes.length <= 4;
  const q = text(taskDialogState.search).toLowerCase();
  const sorted = [...ui.nodes].sort((a, b) => {
    const score = n => (n.status === 'online' ? 0 : n.connected ? 1 : 2);
    return score(a) - score(b) || b.id - a.id;
  });
  const filtered = sorted.filter(n => !q || [n.name, n.location, n.group_name, n.provider].join(' ').toLowerCase().includes(q));
  grid.replaceChildren();
  if (!filtered.length) {
    empty(emptyEl, ui.nodes.length ? '当前筛选词未匹配到节点。' : '尚未接入任何机器，请先新增节点。');
    updateTaskSchedulePreview();
    return;
  }
  empty(emptyEl, '');
  const frag = document.createDocumentFragment();
  for (const n of filtered) {
    const selected = taskDialogState.selected.has(n.id);
    const card = make('button', undefined, 'task-node-card' + (selected ? ' is-selected' : ''));
    card.type = 'button';
    card.dataset.taskNodeId = String(n.id);
    card.setAttribute('aria-pressed', String(selected));
    card.disabled = !n.connected;
    if (!n.connected) card.title = '该节点尚未接入 Agent，无法执行检测';
    const chk = make('span', '✓', 'task-node-check');
    chk.setAttribute('aria-hidden', 'true');
    const info = make('span', undefined, 'task-node-info');
    const top = make('span', undefined, 'task-node-top');
    const dotCls = n.status === 'online' ? '' : (n.status === 'offline' ? ' is-offline' : ' is-pending');
    top.append(make('span', n.name, 'task-node-title'), make('i', '', 'task-node-dot' + dotCls));
    const subParts = [
      statusNames.get(n.status) || '未接入',
      text(n.group_name) || resolveCountryCode(n),
      text(n.location)
    ].filter(Boolean);
    info.append(top, make('span', n.connected ? subParts.join(' · ') : '未接入 Agent', 'task-node-sub'));
    card.append(chk, buildFlagElement(n), info);
    card.addEventListener('click', () => {
      if (!n.connected) return;
      if (taskDialogState.selected.has(n.id)) taskDialogState.selected.delete(n.id);
      else taskDialogState.selected.add(n.id);
      renderTaskNodeGrid();
    });
    frag.append(card);
  }
  grid.append(frag);
  updateTaskSchedulePreview();
}
function applyTaskDialogView() {
  const meta = TASK_KIND_META[taskDialogState.kind] || TASK_KIND_META.speedtest;
  if ($('task-run-title')) $('task-run-title').textContent = `${meta.label} · 选机执行与定时预约`;
  if ($('task-run-subtitle')) $('task-run-subtitle').textContent = meta.subtitle;
  document.querySelectorAll('[data-task-kind]').forEach(btn => {
    const on = btn.dataset.taskKind === taskDialogState.kind;
    btn.classList.toggle('on', on);
    btn.setAttribute('aria-selected', String(on));
  });
  document.querySelectorAll('[data-task-mode]').forEach(btn => {
    const on = btn.dataset.taskMode === taskDialogState.mode;
    btn.classList.toggle('on', on);
    btn.setAttribute('aria-checked', String(on));
  });
  if ($('task-schedule-box')) $('task-schedule-box').hidden = taskDialogState.mode !== 'schedule';
  renderTaskDialogQueue();
  updateTaskSchedulePreview();
}
async function openTaskRunDialog(kind = 'speedtest', opts = {}) {
  const { preselectNodeId = null, mode = 'now' } = opts;
  if (!ui.loaded) {
    try { await loadNodes(); } catch (err) { report(err); return; }
  }
  if (kind === 'route' && !routeCfgState.loaded) {
    try {
      const rc = await api('/api/admin/route/config');
      if (rc && rc.config) applyRouteConfigData(rc);
    } catch { /* fallback defaults */ }
  }
  taskDialogState.kind = TASK_KIND_META[kind] ? kind : 'speedtest';
  taskDialogState.mode = mode === 'schedule' ? 'schedule' : 'now';
  taskDialogState.search = '';
  if ($('task-node-search')) $('task-node-search').value = '';
  taskDialogState.selected = new Set();
  const connected = ui.nodes.filter(n => n.connected);
  if (integer(preselectNodeId) && connected.some(n => n.id === preselectNodeId)) {
    taskDialogState.selected.add(preselectNodeId);
  } else if (connected.length === 1) {
    taskDialogState.selected.add(connected[0].id);
  }
  const defTime = new Date(Date.now() + 30 * 60 * 1000);
  defTime.setSeconds(0, 0);
  setTaskScheduleDateObj(defTime);
  empty($('task-run-error'), '');
  applyTaskDialogView();
  renderTaskNodeGrid();
  open('task-run-dialog');
  loadScheduledTasks().catch(() => {});
}

document.querySelectorAll('[data-open-task-run]').forEach(btn => btn.addEventListener('click', () => {
  openTaskRunDialog(btn.dataset.openTaskRun || 'speedtest', { mode: 'now' });
}));
$('sched-queue-add')?.addEventListener('click', () => openTaskRunDialog('speedtest', { mode: 'schedule' }));
$('sched-queue-refresh')?.addEventListener('click', e => busy(e.currentTarget, async () => {
  await loadScheduledTasks();
  tell('定时预约状态已刷新。');
}));
document.querySelectorAll('[data-task-kind]').forEach(btn => btn.addEventListener('click', () => {
  const k = btn.dataset.taskKind;
  if (!TASK_KIND_META[k]) return;
  taskDialogState.kind = k;
  empty($('task-run-error'), '');
  applyTaskDialogView();
  if (k === 'route' && !routeCfgState.loaded) {
    api('/api/admin/route/config').then(rc => { if (rc && rc.config) applyRouteConfigData(rc); }).catch(() => {});
  }
}));
document.querySelectorAll('[data-task-mode]').forEach(btn => btn.addEventListener('click', () => {
  taskDialogState.mode = btn.dataset.taskMode === 'schedule' ? 'schedule' : 'now';
  empty($('task-run-error'), '');
  applyTaskDialogView();
}));
document.querySelectorAll('[data-task-pick]').forEach(btn => btn.addEventListener('click', () => {
  const act = btn.dataset.taskPick;
  if (act === 'clear') {
    taskDialogState.selected.clear();
  } else if (act === 'online') {
    taskDialogState.selected = new Set(ui.nodes.filter(n => n.connected && n.status === 'online').map(n => n.id));
  } else if (act === 'all') {
    taskDialogState.selected = new Set(ui.nodes.filter(n => n.connected).map(n => n.id));
  }
  renderTaskNodeGrid();
}));
$('task-node-search')?.addEventListener('input', e => {
  taskDialogState.search = e.target.value || '';
  renderTaskNodeGrid();
});
$('task-run-date')?.addEventListener('change', updateTaskSchedulePreview);
$('task-run-time')?.addEventListener('change', updateTaskSchedulePreview);
$('task-run-date')?.addEventListener('input', updateTaskSchedulePreview);
$('task-run-time')?.addEventListener('input', updateTaskSchedulePreview);
document.querySelectorAll('[data-task-preset]').forEach(btn => btn.addEventListener('click', () => {
  const spec = btn.dataset.taskPreset || '';
  const now = new Date();
  if (spec.startsWith('rel:')) {
    const mins = Number(spec.slice(4));
    if (Number.isFinite(mins) && mins > 0) {
      const target = new Date(now.getTime() + mins * 60 * 1000);
      target.setSeconds(0, 0);
      setTaskScheduleDateObj(target);
    }
  } else if (spec.startsWith('clock:')) {
    const [hh, mm] = spec.slice(6).split(':').map(Number);
    if (Number.isFinite(hh) && Number.isFinite(mm)) {
      const target = new Date(now.getFullYear(), now.getMonth(), now.getDate(), hh, mm, 0, 0);
      if (target.getTime() <= now.getTime() + 60 * 1000) target.setDate(target.getDate() + 1);
      setTaskScheduleDateObj(target);
    }
  }
}));
$('task-run-submit')?.addEventListener('click', e => {
  const btn = e.currentTarget;
  busy(btn, async () => {
    empty($('task-run-error'), '');
    const nodeIds = [...taskDialogState.selected];
    if (!nodeIds.length) {
      empty($('task-run-error'), '请至少选择 1 台目标机器。');
      return;
    }
    const kind = taskDialogState.kind;
    if (kind === 'route' && routeCfgState.loaded && routeCfgState.selectedTargets.size === 0) {
      empty($('task-run-error'), '当前未勾选任何追踪省份运营商，请先在「回程与去程路由追踪配置」中勾选并保存。');
      return;
    }
    const meta = TASK_KIND_META[kind] || TASK_KIND_META.speedtest;
    try {
      if (taskDialogState.mode === 'now') {
        const reqBody = { kind, node_ids: nodeIds };
        const res = await api('/api/admin/tasks/run', { body: reqBody });
        close('task-run-dialog');
        const names = nodeIds.map(id => nodeById(id)?.name || `#${id}`);
        const who = names.length <= 2 ? `「${names.join('、')}」` : `${res.triggered || nodeIds.length} 台机器`;
        tell(`已向 ${who} 下发立即${meta.label}指令，Agent 将在 5 秒内开始执行。`);
        if (kind === 'block') scheduleBlockPostPoll();
      } else {
        const runAt = parseScheduledEpoch();
        if (!runAt) {
          empty($('task-run-error'), '请选择有效的计划执行日期与时间。');
          return;
        }
        const reqBody = { kind, node_ids: nodeIds, run_at: runAt };
        const res = await api('/api/admin/scheduled-tasks', { body: reqBody });
        await loadScheduledTasks();
        const names = nodeIds.map(id => nodeById(id)?.name || `#${id}`);
        const who = names.length <= 2 ? `「${names.join('、')}」` : `${nodeIds.length} 台机器`;
        const actionVerb = (res.updated && !res.created) ? '已更新定时预约' : '已创建定时预约';
        tell(`${actionVerb}：将于 ${time(runAt)} 对 ${who} 执行${meta.label}。`);
      }
    } catch (err) {
      if (!err.silent) {
        if ($('task-run-dialog').open) empty($('task-run-error'), err.message);
        else report(err);
      }
    }
  }).finally(() => updateTaskSchedulePreview());
});

/* IP 封锁检测（参考 fluxlite 6 级双栈判定、明细弹窗与测试点管理） */
const BLOCK_BAD_KINDS = new Set(['ip_blocked', 'tcp_blocked', 'tcp_down']);
const BLOCK_INTERVAL_LABELS = new Map([
  [0, '仅手动触发'], [3600, '每 1 小时'], [10800, '每 3 小时'],
  [21600, '每 6 小时'], [43200, '每 12 小时'], [86400, '每 24 小时']
]);
function isBlockedVerdict(kind) { return BLOCK_BAD_KINDS.has(kind); }
function blockPillTone(kind) {
  if (kind === 'ok') return 'is-ok';
  if (kind === 'partial') return 'is-warn';
  if (BLOCK_BAD_KINDS.has(kind)) return 'is-bad';
  return 'is-muted';
}
function nodeBlockStates(n) {
  if (!n) return [];
  const fromOv = ui.blockOverview?.blocks?.[String(n.id)];
  if (Array.isArray(fromOv)) return fromOv;
  return Array.isArray(n.block_summary) ? n.block_summary : [];
}
function clearBlockPollTimers() {
  for (const t of ui.blockPollTimers) clearTimeout(t);
  ui.blockPollTimers = [];
}
function scheduleBlockPostPoll() {
  clearBlockPollTimers();
  for (const delay of [8000, 18000]) {
    ui.blockPollTimers.push(setTimeout(async () => {
      if (!ui.authenticated) return;
      try {
        await loadNodes();
        if (ui.view === 'block' || $('block-detail-dialog')?.open) await loadBlockOverview();
      } catch { /* 静默等待下一次刷新 */ }
    }, delay));
  }
}
function classifyBlockNode(states) {
  if (!states.length) return 'untested';
  if (states.some(s => isBlockedVerdict(s.kind))) return 'blocked';
  if (states.some(s => s.kind === 'partial' || s.kind === 'no_tool')) return 'partial';
  return 'ok';
}
function renderBlockPage() {
  const ov = ui.blockOverview;
  const cfg = ov?.config;
  const sel = $('block-cfg-interval');
  if (sel && cfg && typeof cfg.interval === 'number') {
    const val = cfg.enabled === false ? '0' : String(cfg.interval);
    if (sel.value !== val) sel.value = val;
  }
  const connectedNodes = ui.nodes.filter(n => n.connected);
  let testedCnt = 0, okCnt = 0, blockedCnt = 0, otherCnt = 0, latestAt = 0;
  for (const n of connectedNodes) {
    const st = nodeBlockStates(n);
    const cls = classifyBlockNode(st);
    if (st.length) testedCnt++;
    if (cls === 'ok') okCnt++;
    else if (cls === 'blocked') blockedCnt++;
    else otherCnt++;
    for (const s of st) if (Number(s.checked_at) > latestAt) latestAt = Number(s.checked_at);
  }
  if ($('blk-stat-total')) $('blk-stat-total').textContent = ui.loaded ? String(connectedNodes.length) : '—';
  if ($('blk-stat-tested')) $('blk-stat-tested').textContent = ui.loaded ? `已测 ${testedCnt} / ${connectedNodes.length} 台` : '检测覆盖统计';
  if ($('blk-stat-ok')) $('blk-stat-ok').textContent = ui.loaded ? String(okCnt) : '—';
  if ($('blk-stat-blocked')) $('blk-stat-blocked').textContent = ui.loaded ? String(blockedCnt) : '—';
  if ($('blk-stat-other')) $('blk-stat-other').textContent = ui.loaded ? String(otherCnt) : '—';
  document.querySelectorAll('#block-stats [data-block-filter]').forEach(btn => {
    btn.classList.toggle('is-active', btn.dataset.blockFilter === ui.blockFilter);
  });

  const sumEl = $('block-summary');
  if (sumEl) {
    const ivVal = cfg ? (cfg.enabled === false ? 0 : cfg.interval) : 21600;
    const ivTxt = BLOCK_INTERVAL_LABELS.get(ivVal) || '每 6 小时';
    const tList = Array.isArray(cfg?.targets) ? cfg.targets : [];
    const v4n = tList.filter(t => t.enabled && t.host).length;
    const v6n = tList.filter(t => t.enabled_v6 && t.host_v6).length;
    const targetTxt = tList.length ? `已启用 ${v4n} 个 IPv4 / ${v6n} 个 IPv6 测试点` : '默认川渝双栈测试点';
    const timeTxt = latestAt ? `最近检测 ${time(latestAt)}` : '尚无检测结果';
    sumEl.textContent = `${ivTxt}自动检测 · ${targetTxt} · ${timeTxt}`;
  }

  const tbody = $('block-rows');
  if (!tbody) return;
  tbody.replaceChildren();
  const sorted = [...ui.nodes].sort((a, b) => {
    const rank = n => {
      if (!n.connected) return 4;
      const c = classifyBlockNode(nodeBlockStates(n));
      return c === 'blocked' ? 0 : c === 'partial' ? 1 : c === 'untested' ? 2 : 3;
    };
    return rank(a) - rank(b) || a.id - b.id;
  });
  const filtered = sorted.filter(n => {
    if (ui.blockFilter === 'all') return true;
    if (!n.connected) return false;
    const c = classifyBlockNode(nodeBlockStates(n));
    if (ui.blockFilter === 'ok') return c === 'ok';
    if (ui.blockFilter === 'blocked') return c === 'blocked';
    return c === 'partial' || c === 'untested';
  });
  const cardName = document.querySelector(`#block-stats [data-block-filter="${ui.blockFilter}"] .stat-label`)?.textContent || '';
  empty($('block-empty'), filtered.length ? '' : !ui.loaded ? '正在读取机器列表…'
    : !ui.nodes.length ? '还没有机器，先在「机器」页点「新增机器」。'
    : ui.blockFilter === 'blocked' ? '没有疑似被封锁的机器。'
    : `没有「${cardName}」的机器，点「已接入机器」查看全部。`);

  const frag = document.createDocumentFragment();
  for (const n of filtered) {
    const row = make('tr');
    row.dataset.blockNodeId = String(n.id);
    const states = nodeBlockStates(n);

    const nodeTd = make('td', undefined, 'profile-cell');
    const wrap = make('div', undefined, 'node-profile-wrap');
    const info = make('div', undefined, 'node-profile-info');
    const titleRow = make('div', undefined, 'node-title-row');
    titleRow.append(make('span', n.name, 'node-name'), buildProtoTags(n));
    const meta = make('span', [text(n.location) || resolveCountryCode(n), text(n.provider), statusNames.get(n.status) || n.status].filter(Boolean).join(' · ') || '—', 'node-meta-line');
    info.append(titleRow, meta);
    wrap.append(buildFlagElement(n), info);
    nodeTd.append(wrap);

    const stateTd = make('td');
    const pills = make('div', undefined, 'blk-pills');
    if (!n.connected) {
      pills.append(make('span', '未接入 Agent', 'blk-pill is-muted'));
    } else if (!states.length) {
      pills.append(make('span', '等待检测（需 Agent 2.8+）', 'blk-pill is-muted'));
    } else {
      for (const s of states) {
        const btn = make('button', undefined, 'blk-pill ' + blockPillTone(s.kind));
        btn.type = 'button';
        btn.title = `${s.note || s.label}（点击查看测试点明细）`;
        btn.append(make('i', ''), make('em', `v${s.family}`), make('span', s.label || s.kind));
        btn.addEventListener('click', () => openBlockDetailDialog(n, states));
        pills.append(btn);
      }
    }
    stateTd.append(pills);

    const timeTd = make('td');
    const nodeLatest = states.reduce((mx, s) => Math.max(mx, Number(s.checked_at) || 0), 0);
    if (nodeLatest > 0) {
      timeTd.append(make('span', time(nodeLatest), 'blk-time'));
      const totalPts = states.reduce((acc, s) => acc + (Array.isArray(s.targets) ? s.targets.length : 0), 0);
      timeTd.append(make('span', `双栈共 ${totalPts} 个测试点`, 'blk-time-sub'));
    } else {
      timeTd.append(make('span', '—', 'blk-time'));
    }

    const actTd = make('td', undefined, 'cell-ops');
    const acts = make('div', undefined, 'row-actions');
    const retestBtn = make('button', '重测', 'btn small');
    retestBtn.type = 'button';
    retestBtn.disabled = !n.connected;
    if (!n.connected) retestBtn.title = '接入 Agent 后可触发封锁检测';
    retestBtn.addEventListener('click', () => busy(retestBtn, () => triggerBlockNodes([n.id], retestBtn, `「${n.name}」`)));
    const detailBtn = make('button', '明细', 'btn small');
    detailBtn.type = 'button';
    detailBtn.disabled = !states.length;
    detailBtn.addEventListener('click', () => openBlockDetailDialog(n, states));
    acts.append(retestBtn, detailBtn);
    actTd.append(acts);

    row.append(nodeTd, stateTd, timeTd, actTd);
    frag.append(row);
  }
  tbody.append(frag);
  updateSidebarStats();

  if ($('block-detail-dialog')?.open && ui.blockDetailNodeId) {
    const curNode = nodeById(ui.blockDetailNodeId);
    if (curNode) renderBlockDetailBody(curNode, nodeBlockStates(curNode));
  }
}
async function loadBlockOverview() {
  const run = ++ui.blockRun;
  const [ov, stasks] = await Promise.all([
    api('/api/admin/block/overview'),
    api('/api/admin/scheduled-tasks').catch(() => null)
  ]);
  if (run !== ui.blockRun) return;
  ui.blockOverview = ov;
  if (stasks && Array.isArray(stasks.tasks)) applyScheduledTasksData(stasks);
  renderBlockPage();
  renderNodes();
}
function renderBlockDetailBody(node, states) {
  $('block-detail-title').textContent = `封锁检测 · ${node.name}`;
  const latest = states.reduce((mx, s) => Math.max(mx, Number(s.checked_at) || 0), 0);
  $('block-detail-meta').textContent = latest
    ? `最后检测 ${time(latest)} · 每测试点 4 包 ICMP + 4 次 TCP 并发探测`
    : '该机器尚无封锁检测结果（升级 Agent 2.8.0+ 后自动采集，或点击右下角立即重测）';
  const retestBtn = $('block-detail-retest');
  if (retestBtn) retestBtn.disabled = !node.connected;

  const body = $('block-detail-body');
  body.replaceChildren();
  if (!states.length) {
    body.append(make('p', '暂无检测明细。', 'empty'));
    return;
  }
  for (const s of states) {
    const sec = make('section', undefined, 'blk-detail-sec');
    const head = make('div', undefined, 'blk-detail-head');
    const fam = make('div', undefined, 'blk-detail-fam');
    fam.append(make('span', `IPv${s.family}`), (() => {
      const p = make('span', undefined, 'blk-pill is-static ' + blockPillTone(s.kind));
      p.append(make('i', ''), make('span', s.label || s.kind));
      return p;
    })());
    head.append(fam, make('span', s.checked_at ? time(s.checked_at) : '—', 'muted'));
    sec.append(head);
    if (s.note) sec.append(make('p', s.note, 'blk-detail-note'));

    const targets = Array.isArray(s.targets) ? s.targets : [];
    if (targets.length) {
      const wrap = make('div', undefined, 'table-wrap');
      const tbl = make('table', undefined, 'blk-detail-tbl');
      const thead = make('thead');
      const htr = make('tr');
      for (const h of ['测试点', '地址（仅后台可见）', 'ping 丢包', 'TCP 连上']) htr.append(make('th', h));
      thead.append(htr);
      const tb = make('tbody');
      for (const t of targets) {
        const tr = make('tr');
        tr.append(make('td', t.name || '—'));
        const addrStr = t.ip ? (t.ip.includes(':') ? `[${t.ip}]:${t.port || 80}` : `${t.ip}:${t.port || 80}`) : '解析失败';
        tr.append(make('td', addrStr, 'blk-detail-addr'));
        const lossTd = make('td');
        if (t.icmp_loss === null || t.icmp_loss === undefined) {
          lossTd.append(make('span', '—', 'blk-num-muted'));
        } else {
          const lossCls = t.icmp_loss === 0 ? 'blk-num-ok' : (t.icmp_loss >= 100 ? 'blk-num-bad' : 'blk-num-warn');
          lossTd.append(make('span', `${t.icmp_loss}%`, lossCls));
        }
        const tcpTd = make('td');
        const tot = Number(t.tcp_total) || 0, ok = Number(t.tcp_ok) || 0;
        const tcpCls = tot <= 0 ? 'blk-num-muted' : (ok === tot ? 'blk-num-ok' : (ok === 0 ? 'blk-num-bad' : 'blk-num-warn'));
        tcpTd.append(make('span', tot > 0 ? `${ok} / ${tot}` : '—', tcpCls));
        tr.append(lossTd, tcpTd);
        tb.append(tr);
      }
      tbl.append(thead, tb);
      wrap.append(tbl);
      sec.append(wrap);
    }
    body.append(sec);
  }
}
function openBlockDetailDialog(node, states) {
  ui.blockDetailNodeId = node.id;
  renderBlockDetailBody(node, Array.isArray(states) ? states : nodeBlockStates(node));
  open('block-detail-dialog');
}
function updateBlockTargetsCounter() {
  const en4 = ui.blockDraftTargets.filter(t => t.enabled && text(t.host)).length;
  const en6 = ui.blockDraftTargets.filter(t => t.enabled_v6 && text(t.host_v6)).length;
  const over = en4 > 12 || en6 > 12;
  const cntEl = $('block-targets-count');
  if (cntEl) {
    cntEl.textContent = `已启用 IPv4 ${en4} / 12 · IPv6 ${en6} / 12${over ? '（超出上限 12）' : ''}`;
    cntEl.classList.toggle('blk-count-over', over);
  }
  if ($('block-targets-save')) $('block-targets-save').disabled = over;
  if ($('block-targets-save-run')) $('block-targets-save-run').disabled = over;
}
function renderBlockTargetsDraft() {
  const listEl = $('block-targets-list');
  if (!listEl) return;
  listEl.replaceChildren();
  const frag = document.createDocumentFragment();
  ui.blockDraftTargets.forEach((t, idx) => {
    const row = make('div', undefined, 'blk-target-row' + (t.preset ? '' : ' is-custom'));
    const mkSw = (label, checked, disabled, onChange) => {
      const lbl = make('label', undefined, 'blk-sw');
      const cb = make('input');
      cb.type = 'checkbox';
      cb.checked = !!checked;
      cb.disabled = !!disabled;
      cb.addEventListener('change', () => { onChange(cb.checked); updateBlockTargetsCounter(); });
      lbl.append(cb, make('span', label));
      return lbl;
    };
    if (t.preset) {
      const info = make('div', undefined, 'blk-target-info');
      const title = make('div', undefined, 'blk-target-title');
      title.append(make('span', t.name), make('span', '预设', 'blk-target-tag'));
      const addrs = make('div', undefined, 'blk-target-addrs');
      if (t.host) addrs.append(make('span', `v4: ${t.host}:${t.port || 80}`));
      if (t.host_v6) addrs.append(make('span', `v6: ${t.host_v6}:${t.port || 80}`));
      info.append(title, addrs);
      const toggles = make('div', undefined, 'blk-target-toggles');
      toggles.append(
        mkSw('IPv4', t.enabled && !!t.host, !t.host, v => { t.enabled = v; }),
        mkSw('IPv6', t.enabled_v6 && !!t.host_v6, !t.host_v6, v => { t.enabled_v6 = v; })
      );
      row.append(info, toggles);
    } else {
      const grid = make('div', undefined, 'blk-custom-grid');
      const nameIn = make('input'); nameIn.placeholder = '名称（如 杭州电信）'; nameIn.maxLength = 60; nameIn.value = t.name || '';
      nameIn.addEventListener('input', () => { t.name = nameIn.value; });
      const h4In = make('input'); h4In.placeholder = 'IPv4 地址或域名（选填）'; h4In.maxLength = 253; h4In.value = t.host || '';
      const h6In = make('input'); h6In.placeholder = 'IPv6 地址或域名（选填）'; h6In.maxLength = 253; h6In.value = t.host_v6 || '';
      const portIn = make('input'); portIn.type = 'number'; portIn.min = '1'; portIn.max = '65535'; portIn.placeholder = '端口'; portIn.value = String(t.port || 80);
      portIn.addEventListener('input', () => { t.port = Number(portIn.value) || 80; });
      grid.append(nameIn, h4In, h6In, portIn);

      const foot = make('div', undefined, 'blk-custom-foot');
      const toggles = make('div', undefined, 'blk-target-toggles');
      const sw4 = mkSw('IPv4', t.enabled && !!text(t.host), !text(t.host), v => { t.enabled = v; });
      const sw6 = mkSw('IPv6', t.enabled_v6 && !!text(t.host_v6), !text(t.host_v6), v => { t.enabled_v6 = v; });
      h4In.addEventListener('input', () => {
        t.host = h4In.value.trim();
        const cb = sw4.querySelector('input');
        cb.disabled = !t.host;
        if (!t.host) { t.enabled = false; cb.checked = false; }
        else if (!cb.checked) { t.enabled = true; cb.checked = true; }
        updateBlockTargetsCounter();
      });
      h6In.addEventListener('input', () => {
        t.host_v6 = h6In.value.trim();
        const cb = sw6.querySelector('input');
        cb.disabled = !t.host_v6;
        if (!t.host_v6) { t.enabled_v6 = false; cb.checked = false; }
        else if (!cb.checked) { t.enabled_v6 = true; cb.checked = true; }
        updateBlockTargetsCounter();
      });
      toggles.append(sw4, sw6);
      const delBtn = make('button', '删除', 'btn small danger-link');
      delBtn.type = 'button';
      delBtn.addEventListener('click', () => {
        ui.blockDraftTargets.splice(idx, 1);
        renderBlockTargetsDraft();
      });
      foot.append(toggles, delBtn);
      row.append(grid, foot);
    }
    frag.append(row);
  });
  listEl.append(frag);
  updateBlockTargetsCounter();
}
async function openBlockTargetsDialog() {
  if (!ui.blockOverview) {
    try { await loadBlockOverview(); } catch (err) { report(err); return; }
  }
  const src = ui.blockOverview?.config?.targets || ui.blockOverview?.presets || [];
  ui.blockDraftTargets = src.map(t => ({
    name: text(t.name),
    host: text(t.host),
    host_v6: text(t.host_v6),
    port: Number(t.port) || 80,
    enabled: !!t.enabled,
    enabled_v6: !!t.enabled_v6,
    preset: !!t.preset
  }));
  empty($('block-targets-error'), '');
  renderBlockTargetsDraft();
  open('block-targets-dialog');
}
async function saveBlockTargets(triggerAll, btn) {
  if (!btn || btn.disabled) return;
  btn.disabled = true;
  empty($('block-targets-error'), '');
  try {
    const cleaned = ui.blockDraftTargets.map(t => ({
      name: text(t.name),
      host: text(t.host),
      host_v6: text(t.host_v6),
      port: Math.trunc(Number(t.port) || 80),
      enabled: !!t.enabled && !!text(t.host),
      enabled_v6: !!t.enabled_v6 && !!text(t.host_v6),
      preset: !!t.preset
    }));
    const interval = Number($('block-cfg-interval')?.value ?? 21600);
    const res = await api('/api/admin/block/config', {
      body: { enabled: interval > 0, interval, targets: cleaned, trigger_all: triggerAll }
    });
    if (ui.blockOverview) ui.blockOverview.config = res.config;
    close('block-targets-dialog');
    renderBlockPage();
    if (triggerAll) {
      scheduleBlockPostPoll();
      tell(`测试点配置已保存，并向 ${res.triggered || 0} 台已接入机器下发立即检测。`);
    } else {
      tell('IP 封锁检测测试点配置已保存。');
    }
  } catch (err) {
    if (!err.silent) {
      if ($('block-targets-dialog')?.open) empty($('block-targets-error'), err.message);
      else report(err);
    }
  } finally {
    btn.disabled = false;
    updateBlockTargetsCounter();
  }
}
async function triggerBlockNodes(nodeIds, btn, label) {
  const res = nodeIds && nodeIds.length === 1
    ? await api(`/api/admin/nodes/${nodeIds[0]}/block/trigger`, { body: {} })
    : await api('/api/admin/block/trigger', { body: nodeIds ? { node_ids: nodeIds } : {} });
  scheduleBlockPostPoll();
  if (nodeIds && nodeIds.length === 1) {
    tell(`已向 ${label || '目标机器'} 下发 IP 封锁检测指令，约 8～15 秒内更新结果。`);
  } else {
    tell(`已向 ${res.triggered || 0} 台已接入机器下发 IP 封锁全检指令，约 10～20 秒内陆续更新结果。`);
  }
}
document.querySelectorAll('#block-stats [data-block-filter]').forEach(btn => btn.addEventListener('click', () => {
  ui.blockFilter = btn.dataset.blockFilter || 'all';
  renderBlockPage();
}));
$('block-cfg-interval')?.addEventListener('change', async () => {
  const interval = Number($('block-cfg-interval')?.value ?? 21600);
  try {
    const res = await api('/api/admin/block/config', { body: { enabled: interval > 0, interval } });
    if (ui.blockOverview) ui.blockOverview.config = res.config;
    renderBlockPage();
    tell(interval > 0 ? `已更新 IP 封锁自动检测周期为 ${BLOCK_INTERVAL_LABELS.get(interval) || (interval + ' 秒')}。` : '已切换为仅手动触发 IP 封锁检测。');
  } catch (err) { report(err); }
});
$('block-open-targets')?.addEventListener('click', () => openBlockTargetsDialog());
$('block-run-all')?.addEventListener('click', e => busy(e.currentTarget, () => triggerBlockNodes(null, e.currentTarget)));
$('block-detail-retest')?.addEventListener('click', e => {
  const n = nodeById(ui.blockDetailNodeId);
  if (n) busy(e.currentTarget, () => triggerBlockNodes([n.id], e.currentTarget, `「${n.name}」`));
});
$('block-add-target')?.addEventListener('click', () => {
  ui.blockDraftTargets.push({ name: '', host: '', host_v6: '', port: 443, enabled: false, enabled_v6: false, preset: false });
  renderBlockTargetsDraft();
  const listEl = $('block-targets-list');
  const lastInput = listEl?.lastElementChild?.querySelector('input');
  if (lastInput) { lastInput.scrollIntoView({ block: 'nearest' }); lastInput.focus(); }
});
document.querySelectorAll('[data-block-preset]').forEach(btn => btn.addEventListener('click', () => {
  const mode = btn.dataset.blockPreset;
  for (const t of ui.blockDraftTargets) {
    if (!t.preset) continue;
    if (mode === 'default') {
      t.enabled = t.name.startsWith('成都') && !!t.host;
      t.enabled_v6 = t.name.startsWith('四川') && !!t.host_v6;
    } else if (mode === 'bsg') {
      const isBsg = /^(北京|上海|广东)/.test(t.name);
      t.enabled = isBsg && !!t.host;
      t.enabled_v6 = isBsg && !!t.host_v6;
    } else if (mode === 'all-presets') {
      t.enabled = !!t.host;
      t.enabled_v6 = !!t.host_v6;
    }
  }
  renderBlockTargetsDraft();
}));
$('block-targets-save')?.addEventListener('click', e => saveBlockTargets(false, e.currentTarget));
$('block-targets-save-run')?.addEventListener('click', e => saveBlockTargets(true, e.currentTarget));
$('block-detail-dialog')?.addEventListener('close', () => { if (!$('block-detail-dialog').open) ui.blockDetailNodeId = null; });

/* 统一折线自定义下拉组件（自动接管现有及未来新增的所有 <select>，与前台风格完全一致） */
const PulseSelect = (() => {
  const controllers = new WeakMap();
  const selectProto = HTMLSelectElement.prototype;
  const valDesc = Object.getOwnPropertyDescriptor(selectProto, 'value');
  const idxDesc = Object.getOwnPropertyDescriptor(selectProto, 'selectedIndex');
  const disDesc = Object.getOwnPropertyDescriptor(selectProto, 'disabled');
  let active = null;
  let seq = 0;

  function labelFor(sel) {
    const aria = sel.getAttribute('aria-label');
    if (aria) return aria;
    const lbl = sel.closest('label');
    if (lbl) {
      const sp = lbl.querySelector(':scope > span');
      if (sp) return sp.textContent.trim();
      const first = [...lbl.childNodes].find(n => n.nodeType === Node.TEXT_NODE && n.textContent.trim());
      if (first) return first.textContent.trim();
    }
    return sel.name || sel.id || '选择';
  }

  function closeActive(restoreFocus = false) {
    if (!active) return;
    const cur = active;
    active = null;
    cur.wrap.classList.remove('is-open');
    cur.btn.setAttribute('aria-expanded', 'false');
    cur.pop.remove();
    cur.activeIdx = -1;
    if (restoreFocus && cur.btn.isConnected && !cur.btn.disabled) cur.btn.focus();
  }

  function positionActive() {
    if (!active) return;
    const { btn, pop } = active;
    const rect = btn.getBoundingClientRect();
    if (rect.width === 0 && rect.height === 0) { closeActive(false); return; }
    const vw = window.innerWidth, vh = window.innerHeight;
    const size = {
      minWidth: Math.max(Math.round(rect.width), 132) + 'px',
      maxWidth: Math.min(440, Math.max(180, vw - 16)) + 'px',
    };
    positionAdminElement(pop, size);
    pop.classList.remove('is-up');
    const pr = pop.getBoundingClientRect();
    const spaceBelow = vh - rect.bottom - 10;
    const spaceAbove = rect.top - 10;
    const openUp = spaceBelow < pr.height && spaceAbove > spaceBelow;
    const top = openUp
      ? Math.max(8, rect.top - pr.height - 6)
      : Math.max(8, Math.min(vh - pr.height - 8, rect.bottom + 6));
    let left = rect.left;
    if (left + pr.width > vw - 8) left = Math.max(8, Math.min(rect.right - pr.width, vw - pr.width - 8));
    if (left < 8) left = 8;
    pop.classList.toggle('is-up', openUp);
    positionAdminElement(pop, { ...size, top: Math.round(top) + 'px', left: Math.round(left) + 'px' });
  }

  function patchSelectProps(sel, onSync) {
    const define = (prop, desc) => {
      if (!desc || !desc.get || !desc.set) return;
      Object.defineProperty(sel, prop, {
        configurable: true,
        get() { return desc.get.call(this); },
        set(v) { desc.set.call(this, v); onSync(); }
      });
    };
    define('value', valDesc);
    define('selectedIndex', idxDesc);
    define('disabled', disDesc);
  }

  function upgrade(sel) {
    if (!(sel instanceof HTMLSelectElement) || sel.multiple || sel.size > 1) return null;
    if (sel.dataset.nativeSelect === 'true') return null;
    if (controllers.has(sel)) {
      const existing = controllers.get(sel);
      existing.sync();
      return existing;
    }
    const inline = sel.classList.contains('btn') || !!sel.closest('.head-actions');
    const wrap = document.createElement('div');
    wrap.className = 'psel' + (inline ? ' psel-inline' : '');
    if (sel.id) wrap.dataset.pselFor = sel.id;

    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'psel-btn';
    btn.setAttribute('aria-haspopup', 'listbox');
    btn.setAttribute('aria-expanded', 'false');
    btn.setAttribute('aria-label', labelFor(sel));
    const key = sel.id || sel.name || '';
    if (key) btn.dataset.pselBtn = key;

    const txt = document.createElement('span');
    txt.className = 'psel-txt';
    const caret = document.createElement('span');
    caret.className = 'psel-caret';
    caret.setAttribute('aria-hidden', 'true');
    btn.append(txt, caret);

    const pop = document.createElement('div');
    pop.className = 'psel-pop';
    pop.id = 'psel-pop-' + (++seq);
    pop.setAttribute('role', 'listbox');
    pop.setAttribute('aria-label', labelFor(sel));
    pop.tabIndex = -1;
    btn.setAttribute('aria-controls', pop.id);

    const parent = sel.parentNode;
    if (!parent) return null;
    parent.insertBefore(wrap, sel);
    wrap.append(btn, sel);
    sel.classList.add('psel-native');
    sel.tabIndex = -1;
    sel.setAttribute('aria-hidden', 'true');

    const ctrl = {
      sel, wrap, btn, txt, pop, optButtons: [], activeIdx: -1,
      sync() {
        const opts = [...sel.options];
        const cur = opts[sel.selectedIndex] || opts[0] || null;
        const label = cur ? cur.textContent.trim() : '暂无选项';
        txt.textContent = label || '请选择';
        txt.classList.toggle('is-placeholder', !cur || cur.value === '');
        const dis = !!sel.disabled || opts.length === 0;
        btn.disabled = dis;
        wrap.classList.toggle('is-disabled', dis);
        btn.setAttribute('aria-label', labelFor(sel));
        if (active === ctrl) {
          if (dis) closeActive(false);
          else { ctrl.renderMenu(); positionActive(); }
        }
      },
      renderMenu() {
        pop.replaceChildren();
        ctrl.optButtons = [];
        const addOption = (opt, globalIdx) => {
          const item = document.createElement('button');
          item.type = 'button';
          item.className = 'psel-opt' + (globalIdx === sel.selectedIndex ? ' on' : '');
          item.setAttribute('role', 'option');
          item.setAttribute('aria-selected', String(globalIdx === sel.selectedIndex));
          item.disabled = !!opt.disabled || !!(opt.parentElement?.tagName === 'OPTGROUP' && opt.parentElement.disabled);
          item.dataset.pselIdx = String(globalIdx);
          const span = document.createElement('span');
          span.className = 'psel-opt-txt';
          span.textContent = opt.textContent.trim();
          const chk = document.createElement('span');
          chk.className = 'psel-check';
          chk.setAttribute('aria-hidden', 'true');
          chk.textContent = '✓';
          item.append(span, chk);
          item.addEventListener('click', ev => {
            ev.preventDefault();
            ev.stopPropagation();
            if (item.disabled) return;
            ctrl.choose(globalIdx);
          });
          item.addEventListener('pointerenter', () => ctrl.setActive(globalIdx));
          pop.append(item);
          ctrl.optButtons[globalIdx] = item;
        };
        let idx = 0;
        for (const child of sel.children) {
          if (child.tagName === 'OPTGROUP') {
            const grp = document.createElement('div');
            grp.className = 'psel-group';
            grp.textContent = child.label || '';
            pop.append(grp);
            for (const opt of child.children) {
              if (opt.tagName === 'OPTION') addOption(opt, idx++);
            }
          } else if (child.tagName === 'OPTION') {
            addOption(child, idx++);
          }
        }
        if (idx === 0) {
          const emptyEl = document.createElement('div');
          emptyEl.className = 'psel-empty';
          emptyEl.textContent = '暂无可选项';
          pop.append(emptyEl);
        }
        ctrl.setActive(sel.selectedIndex >= 0 ? sel.selectedIndex : 0, false);
      },
      setActive(idx, scroll = true) {
        const list = ctrl.optButtons;
        if (!list.length) { ctrl.activeIdx = -1; return; }
        let target = idx;
        if (target < 0 || target >= list.length || !list[target] || list[target].disabled) {
          target = list.findIndex(b => b && !b.disabled);
        }
        ctrl.activeIdx = target;
        list.forEach((b, i) => { if (b) b.classList.toggle('is-active', i === target); });
        if (scroll && target >= 0 && list[target]) list[target].scrollIntoView({ block: 'nearest' });
      },
      moveActive(delta) {
        const list = ctrl.optButtons;
        if (!list.length) return;
        let i = ctrl.activeIdx;
        for (let step = 0; step < list.length; step++) {
          i = (i + delta + list.length) % list.length;
          if (list[i] && !list[i].disabled) { ctrl.setActive(i, true); return; }
        }
      },
      choose(idx) {
        const prevIdx = sel.selectedIndex;
        const prevVal = sel.value;
        sel.selectedIndex = idx;
        closeActive(true);
        ctrl.sync();
        if (sel.selectedIndex !== prevIdx || sel.value !== prevVal) {
          sel.dispatchEvent(new Event('input', { bubbles: true }));
          sel.dispatchEvent(new Event('change', { bubbles: true }));
        }
      },
      open() {
        if (btn.disabled) return;
        if (active === ctrl) { closeActive(false); return; }
        closeActive(false);
        NodeActionMenu.close(false);
        active = ctrl;
        ctrl.renderMenu();
        const host = wrap.closest('dialog[open]') || document.body;
        host.append(pop);
        wrap.classList.add('is-open');
        btn.setAttribute('aria-expanded', 'true');
        positionActive();
        const curBtn = ctrl.optButtons[sel.selectedIndex];
        if (curBtn) curBtn.scrollIntoView({ block: 'nearest' });
      }
    };

    btn.addEventListener('click', ev => {
      ev.preventDefault();
      ev.stopPropagation();
      ctrl.open();
    });
    btn.addEventListener('keydown', ev => {
      if (btn.disabled) return;
      if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
        ev.preventDefault();
        if (active !== ctrl) ctrl.open();
        else ctrl.moveActive(ev.key === 'ArrowDown' ? 1 : -1);
      } else if (ev.key === 'Enter' || ev.key === ' ') {
        ev.preventDefault();
        if (active === ctrl && ctrl.activeIdx >= 0) ctrl.choose(ctrl.activeIdx);
        else ctrl.open();
      } else if (ev.key === 'Home' && active === ctrl) {
        ev.preventDefault(); ctrl.setActive(0, true);
      } else if (ev.key === 'End' && active === ctrl) {
        ev.preventDefault();
        for (let i = ctrl.optButtons.length - 1; i >= 0; i--) {
          if (ctrl.optButtons[i] && !ctrl.optButtons[i].disabled) { ctrl.setActive(i, true); break; }
        }
      }
    });

    sel.addEventListener('change', () => ctrl.sync());
    patchSelectProps(sel, () => ctrl.sync());
    const selObs = new MutationObserver(() => ctrl.sync());
    selObs.observe(sel, { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ['disabled', 'selected', 'label', 'value'] });

    controllers.set(sel, ctrl);
    ctrl.sync();
    return ctrl;
  }

  function upgradeAll(root = document) {
    if (!root || typeof root.querySelectorAll !== 'function') return;
    if (root instanceof HTMLSelectElement) { upgrade(root); return; }
    root.querySelectorAll('select').forEach(upgrade);
  }

  function refresh(root = document) {
    if (!root) return;
    if (root instanceof HTMLSelectElement) { controllers.get(root)?.sync(); return; }
    if (typeof root.querySelectorAll === 'function') {
      root.querySelectorAll('select').forEach(s => {
        if (controllers.has(s)) controllers.get(s).sync();
        else upgrade(s);
      });
    }
  }

  document.addEventListener('pointerdown', ev => {
    if (!active) return;
    if (active.wrap.contains(ev.target) || active.pop.contains(ev.target)) return;
    closeActive(false);
  });
  window.addEventListener('keydown', ev => {
    if (!active) return;
    if (ev.key === 'Escape') {
      ev.preventDefault();
      ev.stopImmediatePropagation();
      closeActive(true);
    } else if (ev.key === 'Tab') {
      closeActive(false);
    }
  }, true);
  window.addEventListener('resize', () => positionActive());
  window.addEventListener('scroll', ev => {
    if (!active) return;
    if (ev.target && active.pop.contains(ev.target)) return;
    positionActive();
  }, true);
  document.addEventListener('reset', ev => {
    const form = ev.target;
    if (form instanceof HTMLFormElement) queueMicrotask(() => refresh(form));
  }, true);
  document.addEventListener('close', ev => {
    if (active && ev.target instanceof HTMLDialogElement && ev.target.contains(active.wrap)) closeActive(false);
  }, true);

  upgradeAll(document);
  const domObs = new MutationObserver(mutations => {
    for (const m of mutations) {
      for (const node of m.addedNodes) {
        if (node.nodeType !== Node.ELEMENT_NODE) continue;
        if (node.tagName === 'SELECT') upgrade(node);
        else if (node.querySelector && node.querySelector('select')) upgradeAll(node);
      }
    }
  });
  domObs.observe(document.body, { childList: true, subtree: true });

  return { upgrade, upgradeAll, refresh, close: () => closeActive(false) };
})();
window.PulseSelect = PulseSelect;

// ── 个人中心与密码显示切换 ───────────────────────────────────────────────
function updateAccountSidebar() {
  const acc = ui.account;
  const uname = text(acc?.username) || 'admin';
  const dname = text(acc?.display_name) || '管理员';
  const avatarChar = (dname && dname !== '管理员' ? dname : uname).slice(0, 1).toUpperCase() || 'A';
  if ($('side-avatar')) $('side-avatar').textContent = avatarChar;
  if ($('side-user-name')) $('side-user-name').textContent = uname;
  if ($('side-user-role')) $('side-user-role').textContent = dname;
  if ($('nav-account-dot')) $('nav-account-dot').hidden = !acc?.must_change_password;
}

function evaluatePasswordStrength(pw) {
  if (!pw) return { cls: '', label: '密码长度 8-128 位' };
  if (pw.length < 8) return { cls: 'is-weak', label: `还需至少 ${8 - pw.length} 位字符` };
  let score = 0;
  if (pw.length >= 12) score++;
  if (/[a-z]/.test(pw) && /[A-Z]/.test(pw)) score++;
  if (/\d/.test(pw)) score++;
  if (/[^A-Za-z0-9]/.test(pw)) score++;
  if (score <= 1) return { cls: 'is-weak', label: '强度：弱 · 建议混合大小写字母与数字' };
  if (score === 2) return { cls: 'is-mid', label: '强度：中 · 可增加长度或符号更安全' };
  return { cls: 'is-strong', label: '强度：强 · 安全性良好' };
}

function updatePwMeter() {
  const meter = $('acc-pw-meter'), txt = $('acc-pw-meter-text'), inp = $('acc-new-pw');
  if (!meter || !txt || !inp) return;
  const res = evaluatePasswordStrength(inp.value);
  meter.className = 'pw-meter' + (res.cls ? ' ' + res.cls : '');
  txt.textContent = res.label;
}

function syncUsernamePasswordField() {
  const wrap = $('acc-user-pw-wrap'), inp = $('acc-username'), pw = $('acc-user-cur-pw');
  if (!wrap || !inp) return;
  const cur = text(ui.account?.username) || 'admin';
  const changed = inp.value.trim() !== cur;
  wrap.hidden = !changed;
  if (pw) {
    pw.required = changed;
    if (!changed) pw.value = '';
  }
}

function renderAccount() {
  const acc = ui.account || { username: 'admin', display_name: '管理员', must_change_password: false, active_sessions: 0 };
  updateAccountSidebar();
  const uname = text(acc.username) || 'admin';
  const dname = text(acc.display_name) || '管理员';
  const avatarChar = (dname && dname !== '管理员' ? dname : uname).slice(0, 1).toUpperCase() || 'A';
  if ($('acc-init-banner')) $('acc-init-banner').hidden = !acc.must_change_password;
  if ($('acc-avatar')) $('acc-avatar').textContent = avatarChar;
  if ($('acc-hero-display')) $('acc-hero-display').textContent = dname;
  if ($('acc-hero-user')) $('acc-hero-user').textContent = '@' + uname;
  if ($('acc-hero-updated')) $('acc-hero-updated').textContent = time(acc.updated_at);
  if ($('acc-display-name') && document.activeElement !== $('acc-display-name')) $('acc-display-name').value = dname;
  if ($('acc-username') && document.activeElement !== $('acc-username')) $('acc-username').value = uname;
  syncUsernamePasswordField();

  const list = $('acc-sessions-list');
  if (list) {
    list.replaceChildren();
    const sessions = Array.isArray(ui.accountSessions) ? ui.accountSessions : [];
    const others = sessions.filter(s => !s.is_current).length;
    if ($('acc-revoke-others')) $('acc-revoke-others').disabled = others === 0;
    if (sessions.length) {
      const frag = document.createDocumentFragment();
      for (const s of sessions) {
        const item = make('div', undefined, 'acc-sess-item' + (s.is_current ? ' is-current' : ''));
        const main = make('div', undefined, 'acc-sess-main');
        const top = make('div', undefined, 'acc-sess-top');
        top.append(make('strong', text(s.device) || '未知设备'));
        if (s.is_current) top.append(make('span', '当前设备', 'acc-sess-cur'));
        const meta = make('span', `来源 IP：${text(s.ip) || '—'} · 登录于 ${time(s.created_at)}`, 'acc-sess-meta');
        main.append(top, meta);
        const exp = make('span', `到期 ${time(s.expires_at)}`, 'acc-sess-exp');
        item.append(main, exp);
        frag.append(item);
      }
      list.append(frag);
    }
  }
}

function renderBranding(branding) {
  if (!branding || typeof branding !== 'object') return;
  ui.branding = branding;
  if ($('brand-site-name')) $('brand-site-name').value = text(branding.site_name) || 'Hop';
  if ($('brand-deck-enabled')) $('brand-deck-enabled').checked = branding.deck_enabled !== false;
  if ($('brand-deck-title')) $('brand-deck-title').value = text(branding.deck_title) || '实时脉冲';
  if ($('brand-deck-tag1')) $('brand-deck-tag1').value = text(branding.deck_tag1) || '自建节点';
  if ($('brand-deck-tag2')) $('brand-deck-tag2').value = text(branding.deck_tag2) || '网络探针';
  if ($('brand-deck-bubble')) $('brand-deck-bubble').value = text(branding.deck_bubble) || '仅供参考';
  if ($('acc-branding-error')) { $('acc-branding-error').hidden = true; $('acc-branding-error').textContent = ''; }
}

function mcpResolvedEndpoints() {
  const ep = ui.mcpData?.endpoints || {};
  const fallbackOrigin = window.location.origin;
  return {
    httpUrl: text(ep.http_url) || `${fallbackOrigin}/api/admin/mcp`,
    aliasHttpUrl: text(ep.alias_http_url) || `${fallbackOrigin}/api/mcp`,
    stdioDownloadUrl: text(ep.stdio_download_url) || `${fallbackOrigin}/api/admin/mcp/stdio.py`,
  };
}

function buildMcpClientSnippet(client, transport, httpUrl, tokenVal) {
  const stdioScript = '/path/to/pulse_mcp_stdio.py';
  if (client === 'claude') {
    if (transport === 'stdio') {
      return {
        label: 'Terminal · Claude Code CLI (stdio)',
        code: `claude mcp add --transport stdio pulse-observatory --env PULSE_MCP_URL="${httpUrl}" --env PULSE_MCP_TOKEN="${tokenVal}" -- python3 ${stdioScript}`,
      };
    }
    return {
      label: 'Terminal · Claude Code CLI (HTTP)',
      code: `claude mcp add --transport http pulse-observatory "${httpUrl}" --header "Authorization: Bearer ${tokenVal}"`,
    };
  }
  if (client === 'codex') {
    if (transport === 'stdio') {
      return {
        label: '~/.codex/config.toml',
        code: [
          '[mcp_servers.pulse-observatory]',
          'command = "python3"',
          `args = ["${stdioScript}"]`,
          '',
          '[mcp_servers.pulse-observatory.env]',
          `PULSE_MCP_URL = "${httpUrl}"`,
          `PULSE_MCP_TOKEN = "${tokenVal}"`,
        ].join('\n'),
      };
    }
    return {
      label: '~/.codex/config.toml',
      code: [
        '[mcp_servers.pulse-observatory]',
        `url = "${httpUrl}"`,
        `http_headers = { "Authorization" = "Bearer ${tokenVal}" }`,
      ].join('\n'),
    };
  }
  if (client === 'cursor') {
    if (transport === 'stdio') {
      return {
        label: '~/.cursor/mcp.json',
        code: JSON.stringify({
          mcpServers: {
            'pulse-observatory': {
              command: 'python3',
              args: [stdioScript],
              env: { PULSE_MCP_URL: httpUrl, PULSE_MCP_TOKEN: tokenVal },
            },
          },
        }, null, 2),
      };
    }
    return {
      label: '~/.cursor/mcp.json',
      code: JSON.stringify({
        mcpServers: {
          'pulse-observatory': {
            url: httpUrl,
            headers: { Authorization: `Bearer ${tokenVal}` },
          },
        },
      }, null, 2),
    };
  }
  if (transport === 'stdio') {
    return {
      label: '~/.gemini/antigravity/mcp_config.json',
      code: JSON.stringify({
        mcpServers: {
          'pulse-observatory': {
            command: 'python3',
            args: [stdioScript],
            env: { PULSE_MCP_URL: httpUrl, PULSE_MCP_TOKEN: tokenVal },
          },
        },
      }, null, 2),
    };
  }
  return {
    label: '~/.gemini/antigravity/mcp_config.json',
    code: JSON.stringify({
      mcpServers: {
        'pulse-observatory': {
          serverUrl: httpUrl,
          headers: { Authorization: `Bearer ${tokenVal}` },
        },
      },
    }, null, 2),
  };
}

function renderMcpClientConfig() {
  const { httpUrl } = mcpResolvedEndpoints();
  const hasPlain = Boolean(ui.mcpCreatedPlainToken);
  const tok = hasPlain ? ui.mcpCreatedPlainToken : '<YOUR_PMCP_TOKEN>';
  for (const btn of document.querySelectorAll('[data-mcp-transport]')) {
    const active = btn.dataset.mcpTransport === ui.mcpTransport;
    btn.classList.toggle('on', active);
    btn.setAttribute('aria-pressed', String(active));
  }
  for (const btn of document.querySelectorAll('[data-mcp-client]')) {
    const active = btn.dataset.mcpClient === ui.mcpClient;
    btn.classList.toggle('is-active', active);
    btn.setAttribute('aria-selected', String(active));
  }
  if ($('acc-mcp-stdio-bar')) $('acc-mcp-stdio-bar').hidden = ui.mcpTransport !== 'stdio';
  const hintEl = $('acc-mcp-cfg-hint');
  if (hintEl) {
    hintEl.classList.toggle('is-ready', hasPlain);
    hintEl.textContent = hasPlain
      ? '已自动填入上方刚签发的完整密钥（点击「隐藏」明文后将自动恢复为占位符）。'
      : '生成新密钥后将自动填入完整明文；使用已有密钥时请将 <YOUR_PMCP_TOKEN> 替换为您保存的 pmcp_ 密钥。';
  }
  const snippet = buildMcpClientSnippet(ui.mcpClient, ui.mcpTransport, httpUrl, tok);
  if ($('acc-mcp-cfg-file')) $('acc-mcp-cfg-file').textContent = snippet.label;
  if ($('acc-mcp-cfg-code')) $('acc-mcp-cfg-code').textContent = snippet.code;
}

function renderMcpPanel() {
  if (!$('acc-mcp-panel')) return;
  const { httpUrl } = mcpResolvedEndpoints();
  if ($('acc-mcp-http-url')) $('acc-mcp-http-url').textContent = httpUrl;
  const tokens = Array.isArray(ui.mcpData?.tokens) ? ui.mcpData.tokens : [];
  if (ui.mcpCreatedTokenId !== null && ui.mcpData && !tokens.some(t => t.id === ui.mcpCreatedTokenId)) {
    ui.mcpCreatedPlainToken = '';
    ui.mcpCreatedTokenId = null;
  }
  const rawStats = ui.mcpData?.stats;
  const totalCount = Number.isFinite(rawStats?.total) ? rawStats.total : tokens.length;
  const enabledCount = Number.isFinite(rawStats?.enabled) ? rawStats.enabled : tokens.filter(t => t.enabled).length;
  const sshCount = Number.isFinite(rawStats?.ssh_enabled) ? rawStats.ssh_enabled : tokens.filter(t => t.enabled && t.allow_ssh).length;
  const totalCalls = Number.isFinite(rawStats?.total_calls) ? rawStats.total_calls : tokens.reduce((acc, t) => acc + (Number(t.call_count) || 0), 0);
  const latestUsed = rawStats?.last_used_at ?? tokens.reduce((mx, t) => (Number(t.last_used_at) > mx ? Number(t.last_used_at) : mx), 0);

  if ($('acc-mcp-stat-enabled')) $('acc-mcp-stat-enabled').textContent = String(enabledCount);
  if ($('acc-mcp-stat-total')) $('acc-mcp-stat-total').textContent = String(totalCount);
  if ($('acc-mcp-stat-ssh')) $('acc-mcp-stat-ssh').textContent = String(sshCount);
  if ($('acc-mcp-stat-calls')) $('acc-mcp-stat-calls').textContent = String(totalCalls);
  if ($('acc-mcp-stat-last')) $('acc-mcp-stat-last').textContent = latestUsed ? time(latestUsed) : '—';

  const sshAvailable = ui.mcpData ? ui.mcpData.ssh_available !== false : ui.fluxEnabled;
  if ($('acc-mcp-ssh-unavail')) $('acc-mcp-ssh-unavail').hidden = sshAvailable;

  for (const btn of document.querySelectorAll('[data-mcp-new-scope]')) {
    const active = btn.dataset.mcpNewScope === ui.mcpNewScope;
    btn.classList.toggle('on', active);
    btn.setAttribute('aria-pressed', String(active));
  }

  const hasPlain = Boolean(ui.mcpCreatedPlainToken);
  if ($('acc-mcp-secret-box')) $('acc-mcp-secret-box').hidden = !hasPlain;
  if ($('acc-mcp-secret-output')) $('acc-mcp-secret-output').textContent = ui.mcpCreatedPlainToken;

  const list = $('acc-mcp-tokens-list');
  if (list) {
    list.replaceChildren();
    if (!tokens.length) {
      list.append(make('div', '暂未签发 MCP 接入密钥。在上方输入备注名称并点击「＋ 生成密钥」，即可一键复制四大 AI 客户端配置。', 'empty'));
    } else {
      const frag = document.createDocumentFragment();
      for (const t of tokens) {
        const isFresh = ui.mcpCreatedTokenId === t.id && hasPlain;
        const item = make('div', undefined, 'acc-mcp-item' + (!t.enabled ? ' is-disabled' : '') + (isFresh ? ' is-fresh' : ''));
        item.dataset.mcpTokenRow = String(t.id);

        const main = make('div', undefined, 'acc-mcp-item-main');
        const top = make('div', undefined, 'acc-mcp-item-top');
        top.append(make('strong', text(t.name) || `密钥 #${t.id}`));
        top.append(make('code', text(t.token_prefix) || 'pmcp_••••', 'acc-mcp-prefix'));
        if (isFresh) top.append(make('span', '刚签发', 'acc-mcp-badge'));
        if (!t.enabled) top.append(make('span', '已停用', 'acc-mcp-badge is-off'));

        const meta = make('div', undefined, 'acc-mcp-item-meta');
        meta.append(make('span', `调用 ${Number(t.call_count) || 0} 次`));
        if (text(t.last_tool)) {
          const toolWrap = make('span', '· 最近工具 ');
          toolWrap.append(make('code', text(t.last_tool)));
          meta.append(toolWrap);
        }
        const activeStr = t.last_used_at
          ? `· 活跃于 ${time(t.last_used_at)}${text(t.last_used_ip) ? ` (${text(t.last_used_ip)})` : ''}`
          : `· 创建于 ${time(t.created_at)}`;
        meta.append(make('span', activeStr));
        main.append(top, meta);

        const ops = make('div', undefined, 'acc-mcp-item-ops');
        const isWrite = t.scope === 'write';
        const scopeBtn = make('button', isWrite ? '读写编排' : '只读监控', 'acc-mcp-pill ' + (isWrite ? 'is-write' : 'is-read'));
        scopeBtn.type = 'button';
        scopeBtn.dataset.mcpAct = 'toggle-scope';
        scopeBtn.dataset.mcpId = String(t.id);
        scopeBtn.title = isWrite ? '点击切换为只读监控权限' : '点击切换为读写编排权限';

        const sshOn = Boolean(t.allow_ssh);
        const sshBtn = make('button', sshOn ? '允许 SSH' : '禁止 SSH', 'acc-mcp-pill ' + (sshOn ? 'is-ssh-on' : 'is-ssh-off'));
        sshBtn.type = 'button';
        sshBtn.dataset.mcpAct = 'toggle-ssh';
        sshBtn.dataset.mcpId = String(t.id);
        sshBtn.title = sshOn ? '点击关闭节点远程 SSH 权限' : '点击开启节点远程 SSH 权限';

        const enOn = Boolean(t.enabled);
        const enBtn = make('button', enOn ? '已启用' : '已停用', 'acc-mcp-pill ' + (enOn ? 'is-enabled' : 'is-paused'));
        enBtn.type = 'button';
        enBtn.dataset.mcpAct = 'toggle-enabled';
        enBtn.dataset.mcpId = String(t.id);
        enBtn.title = enOn ? '点击立即停用该密钥' : '点击重新启用该密钥';

        const confirming = isArmed(`mcp-revoke-${t.id}`);
        const revBtn = make('button', confirming ? '确认吊销？客户端将立即断开' : '吊销', 'btn small danger-link acc-mcp-revoke-btn' + (confirming ? ' is-confirming' : ''));
        revBtn.type = 'button';
        revBtn.dataset.mcpAct = 'revoke';
        revBtn.dataset.mcpId = String(t.id);

        ops.append(scopeBtn, sshBtn, enBtn, revBtn);
        item.append(main, ops);
        frag.append(item);
      }
      list.append(frag);
    }
  }
  renderMcpClientConfig();
}

async function loadMcpTokens() {
  const res = await api('/api/admin/mcp/tokens');
  ui.mcpData = res;
  renderMcpPanel();
  return res;
}

async function loadAccount() {
  const [data, mcpRes] = await Promise.all([
    api('/api/admin/account'),
    api('/api/admin/mcp/tokens').catch(() => null),
  ]);
  if (data.account) ui.account = data.account;
  ui.accountSessions = Array.isArray(data.sessions) ? data.sessions : [];
  renderAccount();
  if (mcpRes) ui.mcpData = mcpRes;
  renderMcpPanel();
}

$('acc-branding-form')?.addEventListener('submit', e => {
  e.preventDefault();
  const errEl = $('acc-branding-error');
  if (errEl) { errEl.hidden = true; errEl.textContent = ''; }
  busy($('acc-branding-save'), async () => {
    try {
      const payload = {
        site_name: ($('brand-site-name')?.value || '').trim(),
        deck_enabled: Boolean($('brand-deck-enabled')?.checked),
        deck_title: ($('brand-deck-title')?.value || '').trim(),
        deck_tag1: ($('brand-deck-tag1')?.value || '').trim(),
        deck_tag2: ($('brand-deck-tag2')?.value || '').trim(),
        deck_bubble: ($('brand-deck-bubble')?.value || '').trim(),
      };
      const res = await api('/api/admin/branding', { body: payload });
      if (res.branding) renderBranding(res.branding);
      tell('站点品牌已保存，公开页已更新。');
    } catch (err) {
      if (errEl) { errEl.textContent = err.message; errEl.hidden = false; }
      throw err;
    }
  });
});

document.addEventListener('click', e => {
  const btn = e.target.closest('[data-toggle-pw]');
  if (!btn) return;
  const inp = $(btn.dataset.togglePw);
  if (!inp) return;
  const show = inp.type === 'password';
  inp.type = show ? 'text' : 'password';
  btn.setAttribute('aria-pressed', String(show));
  btn.setAttribute('aria-label', show ? '隐藏密码' : '显示密码');
});

$('acc-username')?.addEventListener('input', syncUsernamePasswordField);
$('acc-new-pw')?.addEventListener('input', updatePwMeter);
$('acc-jump-pw')?.addEventListener('click', () => {
  $('acc-password-card')?.scrollIntoView({ behavior: 'smooth', block: 'center' });
  $('acc-cur-pw')?.focus();
});

$('acc-profile-form')?.addEventListener('submit', e => {
  e.preventDefault();
  busy($('acc-profile-save'), async () => {
    empty($('acc-profile-error'), '');
    const display_name = ($('acc-display-name')?.value || '').trim();
    const username = ($('acc-username')?.value || '').trim();
    const curUser = text(ui.account?.username) || 'admin';
    const body = { display_name, username };
    if (username !== curUser) {
      const curPw = $('acc-user-cur-pw')?.value || '';
      if (!curPw) { empty($('acc-profile-error'), '修改登录账号请输入当前密码。'); $('acc-user-cur-pw')?.focus(); return; }
      body.current_password = curPw;
    }
    try {
      const res = await api('/api/admin/account/profile', { body, inline401: true });
      if (res.account) ui.account = res.account;
      if ($('acc-user-cur-pw')) $('acc-user-cur-pw').value = '';
      if ($('login-username') && ui.account?.username) $('login-username').value = ui.account.username;
      renderAccount();
      tell('账号资料已更新。');
    } catch (err) {
      empty($('acc-profile-error'), err?.message || '保存失败。');
    }
  });
});

$('acc-password-form')?.addEventListener('submit', e => {
  e.preventDefault();
  busy($('acc-pw-save'), async () => {
    empty($('acc-pw-error'), '');
    const current_password = $('acc-cur-pw')?.value || '';
    const new_password = $('acc-new-pw')?.value || '';
    const confirm_pw = $('acc-confirm-pw')?.value || '';
    if (!current_password) { empty($('acc-pw-error'), '请输入当前密码。'); $('acc-cur-pw')?.focus(); return; }
    if (new_password.length < 8) { empty($('acc-pw-error'), '新密码长度至少为 8 位。'); $('acc-new-pw')?.focus(); return; }
    if (new_password !== confirm_pw) { empty($('acc-pw-error'), '两次输入的新密码不一致。'); $('acc-confirm-pw')?.focus(); return; }
    try {
      const res = await api('/api/admin/account/password', { body: { current_password, new_password }, inline401: true });
      if (res.account) ui.account = res.account;
      $('acc-password-form').reset();
      updatePwMeter();
      await loadAccount();
      tell('登录密码已修改，其他设备会话已自动注销。');
    } catch (err) {
      empty($('acc-pw-error'), err?.message || '修改密码失败。');
    }
  });
});

$('acc-reset-form')?.addEventListener('submit', e => {
  e.preventDefault();
  busy($('acc-reset-submit'), async () => {
    empty($('acc-reset-error'), '');
    const current_password = $('acc-reset-cur-pw')?.value || '';
    if (!current_password) { empty($('acc-reset-error'), '请输入当前密码以确认重置。'); $('acc-reset-cur-pw')?.focus(); return; }
    try {
      const res = await api('/api/admin/account/reset-password', { body: { current_password }, inline401: true });
      if (res.account) ui.account = res.account;
      $('acc-reset-form').reset();
      if ($('acc-reset-output')) $('acc-reset-output').textContent = res.new_password || '';
      if ($('acc-reset-result')) $('acc-reset-result').hidden = !res.new_password;
      await loadAccount();
      tell('已生成全新随机密码，请立即复制保存。');
    } catch (err) {
      empty($('acc-reset-error'), err?.message || '重置密码失败。');
    }
  });
});

$('acc-reset-copy')?.addEventListener('click', () => copyElement($('acc-reset-output'), $('acc-reset-output').textContent, '新随机密码已复制。'));
$('acc-reset-hide')?.addEventListener('click', () => {
  if ($('acc-reset-output')) $('acc-reset-output').textContent = '';
  if ($('acc-reset-result')) $('acc-reset-result').hidden = true;
});
$('acc-revoke-others')?.addEventListener('click', e => busy(e.currentTarget, async () => {
  const res = await api('/api/admin/account/sessions/revoke-others', { body: {} });
  if (res.account) ui.account = res.account;
  if (Array.isArray(res.sessions)) ui.accountSessions = res.sessions;
  renderAccount();
  tell(res.removed ? `已注销 ${res.removed} 个其他设备会话。` : '当前没有其他设备会话。');
}));

document.querySelectorAll('[data-mcp-new-scope]').forEach(btn => btn.addEventListener('click', () => {
  const scope = btn.dataset.mcpNewScope === 'write' ? 'write' : 'read';
  if (ui.mcpNewScope === scope) return;
  ui.mcpNewScope = scope;
  renderMcpPanel();
}));

document.querySelectorAll('[data-mcp-transport]').forEach(btn => btn.addEventListener('click', () => {
  const mode = btn.dataset.mcpTransport === 'stdio' ? 'stdio' : 'http';
  if (ui.mcpTransport === mode) return;
  ui.mcpTransport = mode;
  renderMcpClientConfig();
}));

document.querySelectorAll('[data-mcp-client]').forEach(btn => btn.addEventListener('click', () => {
  const client = text(btn.dataset.mcpClient) || 'antigravity';
  if (ui.mcpClient === client) return;
  ui.mcpClient = client;
  renderMcpClientConfig();
}));

$('acc-mcp-copy-url')?.addEventListener('click', async e => {
  const btn = e.currentTarget;
  const { httpUrl } = mcpResolvedEndpoints();
  await copyElement($('acc-mcp-http-url'), httpUrl, '远程 HTTP MCP 端点地址已复制。');
  flashCopied(btn, '复制地址');
});

$('acc-mcp-secret-copy')?.addEventListener('click', async e => {
  const btn = e.currentTarget;
  const val = text($('acc-mcp-secret-output')?.textContent);
  if (!val) return;
  await copyElement($('acc-mcp-secret-output'), val, 'MCP 明文密钥已复制。');
  flashCopied(btn, '复制密钥');
});

$('acc-mcp-secret-hide')?.addEventListener('click', () => {
  ui.mcpCreatedPlainToken = '';
  ui.mcpCreatedTokenId = null;
  renderMcpPanel();
});

$('acc-mcp-dl-stdio')?.addEventListener('click', e => busy(e.currentTarget, async () => {
  await downloadAdminFile('/api/admin/mcp/stdio.py', 'pulse_mcp_stdio.py');
  tell('已开始下载 pulse_mcp_stdio.py 本地桥接脚本。');
}));

$('acc-mcp-copy-curl')?.addEventListener('click', async e => {
  const btn = e.currentTarget;
  const { stdioDownloadUrl } = mcpResolvedEndpoints();
  const tok = ui.mcpCreatedPlainToken || '<YOUR_PMCP_TOKEN>';
  const cmd = `curl -fsSL -H "Authorization: Bearer ${tok}" "${stdioDownloadUrl}" -o pulse_mcp_stdio.py`;
  await copyElement($('acc-mcp-cfg-code'), cmd, 'stdio 桥接脚本 curl 下载命令已复制。');
  flashCopied(btn, '复制 curl 下载命令');
});

$('acc-mcp-copy-cfg')?.addEventListener('click', async e => {
  const btn = e.currentTarget;
  const code = $('acc-mcp-cfg-code')?.textContent || '';
  if (!code) return;
  await copyElement($('acc-mcp-cfg-code'), code, 'AI 客户端 MCP 配置已复制。');
  flashCopied(btn, '复制配置');
});

$('acc-mcp-create-form')?.addEventListener('submit', e => {
  e.preventDefault();
  busy($('acc-mcp-create-btn'), async () => {
    empty($('acc-mcp-error'), '');
    const name = ($('acc-mcp-name')?.value || '').trim();
    if (!name) {
      empty($('acc-mcp-error'), '请填写密钥备注名称。');
      $('acc-mcp-name')?.focus();
      return;
    }
    const payload = {
      name,
      scope: ui.mcpNewScope === 'write' ? 'write' : 'read',
      allow_ssh: Boolean($('acc-mcp-allow-ssh')?.checked),
    };
    try {
      const res = await api('/api/admin/mcp/tokens', { body: payload });
      ui.mcpCreatedPlainToken = text(res.token);
      ui.mcpCreatedTokenId = integer(res.item?.id) ? res.item.id : null;
      if ($('acc-mcp-name')) $('acc-mcp-name').value = '';
      if ($('acc-mcp-allow-ssh')) $('acc-mcp-allow-ssh').checked = false;
      await loadMcpTokens();
      tell('MCP 接入密钥已签发，请立即复制保存（已自动填入下方客户端配置）。');
    } catch (err) {
      empty($('acc-mcp-error'), err?.message || '签发 MCP 密钥失败。');
    }
  });
});

$('acc-mcp-tokens-list')?.addEventListener('click', e => {
  const btn = e.target.closest('[data-mcp-act]');
  if (!btn) return;
  const act = btn.dataset.mcpAct;
  const id = Number(btn.dataset.mcpId);
  if (!integer(id)) return;
  const tokens = Array.isArray(ui.mcpData?.tokens) ? ui.mcpData.tokens : [];
  const item = tokens.find(t => t.id === id);
  if (!item) return;

  if (act === 'revoke') {
    armOrRun(`mcp-revoke-${id}`, renderMcpPanel, () => busy(btn, async () => {
      await api(`/api/admin/mcp/tokens/${id}/delete`, { body: {} });
      if (ui.mcpCreatedTokenId === id) {
        ui.mcpCreatedPlainToken = '';
        ui.mcpCreatedTokenId = null;
      }
      await loadMcpTokens();
      tell(`密钥「${item.name}」已吊销。`);
    }));
    return;
  }

  let patch = null;
  let msg = '';
  if (act === 'toggle-scope') {
    const nextScope = item.scope === 'write' ? 'read' : 'write';
    patch = { scope: nextScope };
    msg = `密钥「${item.name}」已切换为${nextScope === 'write' ? '读写编排' : '只读监控'}权限。`;
  } else if (act === 'toggle-ssh') {
    const nextSsh = !item.allow_ssh;
    patch = { allow_ssh: nextSsh };
    msg = `密钥「${item.name}」已${nextSsh ? '开启' : '关闭'}节点远程 SSH 权限。`;
  } else if (act === 'toggle-enabled') {
    const nextEn = !item.enabled;
    patch = { enabled: nextEn };
    msg = `密钥「${item.name}」已${nextEn ? '恢复启用' : '停用并断开活跃会话'}。`;
  }
  if (!patch) return;
  busy(btn, async () => {
    await api(`/api/admin/mcp/tokens/${id}/update`, { body: patch });
    await loadMcpTokens();
    tell(msg);
  });
});

// ── 机器列表自动 / 手动排序交互与拖拽持久化 ─────────────────────────────
document.addEventListener('click', e => {
  const modeBtn = e.target.closest('[data-node-sort-mode]');
  if (modeBtn) {
    const mode = modeBtn.dataset.nodeSortMode;
    if (mode === ui.nodeSort.mode) return;
    if (mode === 'manual') {
      persistNodeSort({ ...ui.nodeSort, mode: 'manual' }, ui.nodes.map(n => n.id), '已切换为手动排序，可拖动 ⠿ 或点击 ↑↓ 调整顺序。');
    } else {
      persistNodeSort({ ...ui.nodeSort, mode: 'auto' }, null, '已切换为自动排序并同步至前台。');
    }
    return;
  }
  const mvBtn = e.target.closest('[data-node-move]');
  if (mvBtn && !mvBtn.disabled) {
    const id = Number(mvBtn.dataset.nodeId);
    const dir = mvBtn.dataset.nodeMove;
    const vis = filteredNodeItems().map(n => n.id);
    const idx = vis.indexOf(id);
    const targetIdx = dir === 'up' ? idx - 1 : idx + 1;
    if (idx >= 0 && targetIdx >= 0 && targetIdx < vis.length) {
      reorderVisibleAdminNodes(id, vis[targetIdx], dir === 'down');
    }
  }
});
$('node-sort-by')?.addEventListener('change', e => {
  const by = e.target.value;
  if (!NODE_SORT_FIELDS.has(by)) return;
  persistNodeSort({ ...ui.nodeSort, mode: 'auto', by });
});
$('node-sort-dir')?.addEventListener('click', () => {
  const nextDir = ui.nodeSort.dir === 'asc' ? 'desc' : 'asc';
  persistNodeSort({ ...ui.nodeSort, mode: 'auto', dir: nextDir });
});
function clearAdminDragClasses() {
  document.querySelectorAll('#node-rows tr.is-drop-before, #node-rows tr.is-drop-after').forEach(tr => {
    tr.classList.remove('is-drop-before', 'is-drop-after');
  });
}
$('node-rows')?.addEventListener('dragstart', e => {
  const grip = e.target.closest('[data-node-drag-id]');
  if (!grip || ui.nodeSort.mode !== 'manual') return;
  const id = Number(grip.dataset.nodeDragId);
  if (!integer(id)) return;
  ui.nodeDragId = id;
  e.dataTransfer.setData('text/plain', String(id));
  e.dataTransfer.effectAllowed = 'move';
  grip.closest('tr')?.classList.add('is-dragging');
});
$('node-rows')?.addEventListener('dragover', e => {
  if (ui.nodeDragId === null || ui.nodeSort.mode !== 'manual') return;
  const tr = e.target.closest('tr[data-node-id]');
  if (!tr) return;
  e.preventDefault();
  e.dataTransfer.dropEffect = 'move';
  clearAdminDragClasses();
  const rect = tr.getBoundingClientRect();
  tr.classList.add(e.clientY > rect.top + rect.height / 2 ? 'is-drop-after' : 'is-drop-before');
});
$('node-rows')?.addEventListener('drop', e => {
  if (ui.nodeDragId === null || ui.nodeSort.mode !== 'manual') return;
  const tr = e.target.closest('tr[data-node-id]');
  if (!tr) return;
  e.preventDefault();
  const rect = tr.getBoundingClientRect();
  const dstId = Number(tr.dataset.nodeId);
  const srcId = ui.nodeDragId;
  ui.nodeDragId = null;
  clearAdminDragClasses();
  document.querySelectorAll('#node-rows tr.is-dragging').forEach(el => el.classList.remove('is-dragging'));
  if (integer(srcId) && integer(dstId) && srcId !== dstId) {
    reorderVisibleAdminNodes(srcId, dstId, e.clientY > rect.top + rect.height / 2);
  }
});
$('node-rows')?.addEventListener('dragend', () => {
  ui.nodeDragId = null;
  clearAdminDragClasses();
  document.querySelectorAll('#node-rows tr.is-dragging').forEach(el => el.classList.remove('is-dragging'));
});
$('node-rows')?.addEventListener('keydown', e => {
  const grip = e.target.closest('[data-node-drag-id]');
  if (!grip || ui.nodeSort.mode !== 'manual' || !['ArrowUp', 'ArrowDown'].includes(e.key)) return;
  e.preventDefault();
  const id = Number(grip.dataset.nodeDragId);
  const vis = filteredNodeItems().map(n => n.id);
  const idx = vis.indexOf(id);
  const down = e.key === 'ArrowDown';
  const target = vis[idx + (down ? 1 : -1)];
  if (target) {
    reorderVisibleAdminNodes(id, target, down);
    document.querySelector(`[data-node-drag-id="${id}"]`)?.focus();
  }
});

// ── 批量操作、Agent 版本升级、被动告警通知与数据备份导出 ───────────────────
function formatFileSize(bytes) {
  const n = Number(bytes);
  if (!Number.isFinite(n) || n < 0) return '—';
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(1)} KB`;
  if (n < 1024 ** 3) return `${(n / (1024 ** 2)).toFixed(2)} MB`;
  return `${(n / (1024 ** 3)).toFixed(2)} GB`;
}

$('node-select-all')?.addEventListener('click', () => {
  const items = filteredNodeItems();
  if (!items.length) return;
  const allPicked = items.every(n => ui.selectedNodes.has(n.id));
  if (allPicked) {
    for (const n of items) ui.selectedNodes.delete(n.id);
  } else {
    for (const n of items) ui.selectedNodes.add(n.id);
  }
  renderNodes();
});
$('node-batch-clear')?.addEventListener('click', () => {
  ui.selectedNodes.clear();
  renderNodes();
});
$('agent-upgrade-filter')?.addEventListener('click', () => {
  ui.onlyOutdatedFilter = !ui.onlyOutdatedFilter;
  renderNodes();
});
$('agent-upgrade-open')?.addEventListener('click', () => {
  const ids = ui.nodes.filter(n => isNodeOutdated(n)).map(n => n.id);
  openUpgradeDialog(ids.length ? ids : ui.nodes.filter(n => n.connected).map(n => n.id));
});

async function runBatchNodeAction(action, extra = {}) {
  const ids = [...ui.selectedNodes].filter(id => nodeById(id));
  if (!ids.length) { tell('请先勾选至少一台机器。', true); return; }
  const res = await api('/api/admin/nodes/batch', { body: { node_ids: ids, action, ...extra } });
  await loadNodes();
  return res;
}

$('batch-publish-btn')?.addEventListener('click', e => busy(e.currentTarget, async () => {
  const r = await runBatchNodeAction('publish');
  if (!r) return;
  const msg = r.skipped
    ? `已批量发布 ${r.updated} 台机器（跳过 ${r.skipped} 台尚未收到心跳的机器）。`
    : `已批量发布 ${r.updated} 台机器。`;
  tell(msg);
}));
$('batch-unpublish-btn')?.addEventListener('click', e => busy(e.currentTarget, async () => {
  const wasPublished = [...ui.selectedNodes].filter(id => nodeById(id)?.published);
  const r = await runBatchNodeAction('unpublish');
  if (!r) return;
  ui.selectedNodes.clear();
  renderNodes();
  if (wasPublished.length) tellUnpublished(wasPublished);
  else tell('所选机器本来就没有发布。');
}));
$('batch-group-btn')?.addEventListener('click', () => {
  const count = [...ui.selectedNodes].filter(id => nodeById(id)).length;
  if (!count) { tell('请先勾选至少一台机器。', true); return; }
  $('batch-group-sub').textContent = `已选 ${count} 台机器，留空则清空手动分组并按地理识别自动归组。`;
  $('batch-group-input').value = '';
  empty($('batch-group-error'), '');
  const chips = $('batch-group-chips');
  if (chips) {
    chips.replaceChildren();
    const gList = groups();
    const frag = document.createDocumentFragment();
    for (const gName of gList) {
      const btn = make('button', gName, 'batch-chip');
      btn.type = 'button';
      btn.addEventListener('click', () => { $('batch-group-input').value = gName; });
      frag.append(btn);
    }
    const clearChip = make('button', '清空并自动归组', 'batch-chip');
    clearChip.type = 'button';
    clearChip.addEventListener('click', () => { $('batch-group-input').value = ''; });
    frag.append(clearChip);
    chips.append(frag);
  }
  open('batch-group-dialog');
  $('batch-group-input').focus();
});
$('batch-group-form')?.addEventListener('submit', e => {
  e.preventDefault();
  busy($('batch-group-submit'), async () => {
    empty($('batch-group-error'), '');
    const grp = ($('batch-group-input')?.value || '').trim();
    try {
      const r = await runBatchNodeAction('group', { group_name: grp });
      if (!r) return;
      close('batch-group-dialog');
      ui.selectedNodes.clear();
      renderNodes();
      tell(grp ? `已将 ${r.updated} 台机器移至分组「${grp}」。` : `已清空 ${r.updated} 台机器分组并自动校准归组。`);
    } catch (err) {
      empty($('batch-group-error'), err?.message || '批量调整分组失败。');
    }
  });
});
$('batch-upgrade-btn')?.addEventListener('click', () => {
  const ids = [...ui.selectedNodes].filter(id => {
    const n = nodeById(id);
    return n && n.connected;
  });
  if (!ids.length) { tell('所选机器中暂无已接入 Agent 的机器。', true); return; }
  openUpgradeDialog(ids);
});

function buildUpgradeCommandText() {
  const origin = safeOrigin(ui.origin) || location.origin;
  const mode = ui.upgradeTab || 'system';
  const singleSys = `tmp=$(mktemp) && curl --proto '=https' -fsSL ${quote(origin + '/update-agent.sh')} -o "$tmp" && if [ "$(id -u)" -eq 0 ]; then sh "$tmp" --system; else sudo sh "$tmp" --system; fi; rm -f -- "$tmp"`;
  if (mode !== 'ssh') {
    return singleSys;
  }
  const sshSys = `tmp=$(mktemp) && curl --proto =https -fsSL ${origin}/update-agent.sh -o "$tmp" && if [ "$(id -u)" -eq 0 ]; then sh "$tmp" --system; else sudo sh "$tmp" --system; fi; rm -f -- "$tmp"`;
  const rawUser = ($('upgrade-ssh-user')?.value || 'root').trim();
  const sshUser = /^[A-Za-z0-9._-]{1,32}$/.test(rawUser) ? rawUser : 'root';
  const rawPort = Number(($('upgrade-ssh-port')?.value || '22').trim());
  const sshPort = Number.isInteger(rawPort) && rawPort >= 1 && rawPort <= 65535 ? rawPort : 22;
  const picked = ui.upgradeNodeIds.map(id => nodeById(id)).filter(Boolean);
  const hostLines = picked.map((n, idx) => {
    const loc = text(n.location) ? ` (${n.location})` : '';
    return `  "<VPS_${idx + 1}_IP>"  # ${n.name}${loc}`;
  });
  if (!hostLines.length) hostLines.push('  "<VPS_1_IP>"');
  const portFlag = sshPort === 22 ? '' : ` -p ${sshPort}`;
  return [
    '# 请先将下方 <VPS_*_IP> 替换为各机器实际 SSH 地址',
    `for host in \\`,
    ...hostLines,
    `; do`,
    `  echo ">>> 正在升级 $host ..."`,
    `  ssh${portFlag} -o ConnectTimeout=8 ${quote(sshUser)}@"$host" ${quote(sshSys)}`,
    `done`,
  ].join('\n');
}

let otaPollTimer = 0;
function stopOtaPolling() {
  clearInterval(otaPollTimer);
  otaPollTimer = 0;
}

function isNodeOtaCapable(n) {
  if (!n || !n.connected) return false;
  if (typeof n.ota_capable === 'boolean') return n.ota_capable;
  const tup = parseSemverTuple(n.agent_version);
  return tup[0] > 2 || (tup[0] === 2 && tup[1] >= 10);
}

function renderUpgradeDialog() {
  const latest = text(ui.latestAgentVersion);
  const nodes = ui.upgradeNodeIds.map(id => nodeById(id)).filter(Boolean);
  const outdatedNodes = nodes.filter(n => isNodeOutdated(n));
  const outdatedCnt = outdatedNodes.length;
  const otaReadyOutdated = outdatedNodes.filter(n => isNodeOtaCapable(n)).length;
  const legacyOutdated = outdatedCnt - otaReadyOutdated;

  $('agent-upgrade-title').textContent = latest ? `Agent 升级至 v${latest}` : 'Agent 远程升级';

  const list = $('upgrade-targets-summary');
  if (list) {
    list.replaceChildren();
    const frag = document.createDocumentFragment();
    for (const n of nodes) {
      const outdated = isNodeOutdated(n);
      const pill = make('div', undefined, 'upgrade-target-pill' + (outdated ? ' is-outdated' : ' is-ok'));
      const curVer = text(n.agent_version) ? `v${n.agent_version}` : '未知版本';
      const verStr = outdated && latest ? `${curVer} → v${latest}` : `✓ ${curVer}`;
      const locStr = text(n.location) ? ` · ${n.location}` : '';
      pill.append(make('strong', n.name), make('small', `${verStr}${locStr}`));
      frag.append(pill);
    }
    list.append(frag);
  }

  const otaBtn = $('trigger-ota-upgrade');
  const otaHead = $('ota-upgrade-heading');
  if (otaBtn && otaHead) {
    if (outdatedCnt === 0) {
      otaHead.textContent = `所选机器都已是最新版本${latest ? ' v' + latest : ''}，无需升级。`;
      otaBtn.disabled = true;
      otaBtn.textContent = '已是最新';
    } else if (legacyOutdated > 0 && otaReadyOutdated === 0) {
      otaHead.textContent = `这 ${legacyOutdated} 台机器版本较旧，先用下方手动命令升级一次，以后就能在这里远程升级。`;
      otaBtn.disabled = false;
      otaBtn.textContent = `下发升级指令（${outdatedCnt}）`;
    } else {
      otaHead.textContent = legacyOutdated > 0
        ? `${otaReadyOutdated} 台约 10 秒内升级完成；另有 ${legacyOutdated} 台版本较旧，需用下方手动命令升级一次。`
        : '在线机器约 10 秒内升级完成，凭据和历史数据都保留。';
      otaBtn.disabled = false;
      otaBtn.textContent = `立即远程升级（${outdatedCnt}）`;
    }
  }

  const mode = ui.upgradeTab === 'ssh' ? 'ssh' : 'system';
  document.querySelectorAll('[data-upgrade-tab]').forEach(btn => {
    const on = btn.dataset.upgradeTab === mode;
    btn.classList.toggle('on', on);
    btn.setAttribute('aria-selected', String(on));
  });
  if ($('upgrade-ssh-opts')) $('upgrade-ssh-opts').hidden = mode !== 'ssh';
  if ($('upgrade-term-label')) {
    $('upgrade-term-label').textContent = mode === 'ssh'
      ? `跳板机 / 本机终端 · 批量升级 ${nodes.length} 台 VPS`
      : 'root@vps · 单机原地升级命令（自动备份回滚）';
  }
  if ($('upgrade-cmd-code')) $('upgrade-cmd-code').textContent = buildUpgradeCommandText();
}

function openUpgradeDialog(nodeIds) {
  stopOtaPolling();
  const uniq = [...new Set((Array.isArray(nodeIds) ? nodeIds : []).filter(id => integer(id) && nodeById(id)))];
  ui.upgradeNodeIds = uniq.length ? uniq : ui.nodes.filter(n => n.connected).map(n => n.id);
  ui.upgradeTab = 'system';
  $('upgrade-foot-status').textContent = '';
  renderUpgradeDialog();
  // Old agents can only be upgraded by hand, so the manual commands open by themselves when one is selected.
  $('upgrade-manual').open = ui.upgradeNodeIds.some(id => { const n = nodeById(id); return n && isNodeOutdated(n) && !isNodeOtaCapable(n); });
  open('agent-upgrade-dialog');
  const otaBtn = $('trigger-ota-upgrade');
  if (otaBtn && !otaBtn.disabled) otaBtn.focus();
  else $('copy-upgrade-cmd')?.focus();
}

$('agent-upgrade-dialog')?.addEventListener('close', stopOtaPolling);

$('trigger-ota-upgrade')?.addEventListener('click', e => busy(e.currentTarget, async () => {
  stopOtaPolling();
  const targetIds = ui.upgradeNodeIds.filter(id => {
    const n = nodeById(id);
    return n && isNodeOutdated(n);
  });
  const res = await api('/api/admin/nodes/upgrade-agent', {
    body: { node_ids: targetIds.length ? targetIds : ui.upgradeNodeIds }
  });
  const otaCnt = Array.isArray(res?.ota_ready_ids) ? res.ota_ready_ids.length : 0;
  const legCnt = Array.isArray(res?.legacy_ids) ? res.legacy_ids.length : 0;
  const foot = $('upgrade-foot-status');
  if (otaCnt > 0) {
    const msg = legCnt > 0
      ? `已向 ${otaCnt} 台下发升级，约 10 秒完成；另有 ${legCnt} 台需用下方手动命令升级一次。`
      : `已向 ${otaCnt} 台下发升级，约 10 秒完成，正在核实…`;
    if (foot) foot.textContent = msg;
    tell(msg);
    let ticks = 0;
    otaPollTimer = setInterval(async () => {
      ticks += 1;
      if (!$('agent-upgrade-dialog')?.open || ticks > 8) {
        stopOtaPolling();
        return;
      }
      try {
        await loadNodes();
        renderUpgradeDialog();
        const remain = ui.upgradeNodeIds.map(id => nodeById(id)).filter(n => n && isNodeOutdated(n)).length;
        if (remain === 0) {
          stopOtaPolling();
          if (foot) foot.textContent = `全部机器已升级到 v${ui.latestAgentVersion}。`;
          tell(`全部机器已升级到 v${ui.latestAgentVersion}。`);
        }
      } catch {}
    }, 2500);
  } else if (legCnt > 0) {
    const msg = `这 ${legCnt} 台机器版本较旧，需在机器上执行一次下方手动升级命令。`;
    if (foot) foot.textContent = msg;
    $('upgrade-manual').open = true;
    tell(msg);
  } else {
    await loadNodes();
    renderUpgradeDialog();
    tell('所选机器均已是最新版本。');
  }
}));

document.querySelectorAll('[data-upgrade-tab]').forEach(btn => {
  btn.addEventListener('click', () => {
    ui.upgradeTab = btn.dataset.upgradeTab || 'system';
    renderUpgradeDialog();
  });
});
$('upgrade-ssh-user')?.addEventListener('input', () => { if (ui.upgradeTab === 'ssh') renderUpgradeDialog(); });
$('upgrade-ssh-port')?.addEventListener('input', () => { if (ui.upgradeTab === 'ssh') renderUpgradeDialog(); });
$('copy-upgrade-cmd')?.addEventListener('click', async () => {
  await copyElement($('upgrade-cmd-code'), $('upgrade-cmd-code').textContent, '升级命令已复制。');
  flashCopied($('copy-upgrade-cmd'));
});
$('upgrade-refresh-check')?.addEventListener('click', e => busy(e.currentTarget, async () => {
  await loadNodes();
  renderUpgradeDialog();
  tell('已重新核实在线机器的最新 Agent 版本号。');
}));

function renderSystemAlerts(data) {
  ui.alertData = data;
  const cfg = data?.config || {};
  const tg = cfg.telegram || {};
  const wh = cfg.webhook || {};
  const rules = cfg.rules || {};
  ui.alertClearTgToken = false;
  ui.alertClearWhSecret = false;

  if ($('alert-enabled')) $('alert-enabled').checked = cfg.enabled !== false;
  if ($('alert-tg-enabled')) $('alert-tg-enabled').checked = tg.enabled !== false;
  if ($('alert-tg-token')) $('alert-tg-token').value = '';
  if ($('alert-tg-chat')) $('alert-tg-chat').value = text(tg.chat_id);
  const tgSt = $('alert-tg-status');
  if (tgSt) {
    const ready = tg.enabled && tg.bot_token_configured && text(tg.chat_id);
    tgSt.textContent = ready ? '已配置启用' : tg.bot_token_configured ? '已暂停 / 缺 Chat ID' : '未配置';
    tgSt.className = 'badge ' + (ready ? 'active' : 'neutral');
  }

  if ($('alert-wh-enabled')) $('alert-wh-enabled').checked = Boolean(wh.enabled);
  if ($('alert-wh-url')) $('alert-wh-url').value = text(wh.url);
  if ($('alert-wh-secret')) $('alert-wh-secret').value = '';
  renderAlertClearMarks();
  const whSt = $('alert-wh-status');
  if (whSt) {
    const wReady = Boolean(wh.enabled && text(wh.url));
    whSt.textContent = wReady ? '已启用' : '未启用';
    whSt.className = 'badge ' + (wReady ? 'active' : 'neutral');
  }

  if ($('alert-rule-offline')) $('alert-rule-offline').checked = rules.node_offline !== false;
  if ($('alert-rule-expiry')) $('alert-rule-expiry').checked = rules.expiry !== false;
  if ($('alert-rule-traffic')) $('alert-rule-traffic').checked = rules.traffic !== false;
  if ($('alert-rule-block')) $('alert-rule-block').checked = rules.block !== false;
  if ($('alert-rule-route')) $('alert-rule-route').checked = rules.route !== false;
  if ($('alert-offline-grace') && cfg.offline_grace_sec) $('alert-offline-grace').value = String(cfg.offline_grace_sec);
  if ($('alert-expiry-days') && cfg.expiry_days) $('alert-expiry-days').value = String(cfg.expiry_days);
  if ($('alert-cooldown-sec') && cfg.cooldown_sec) $('alert-cooldown-sec').value = String(cfg.cooldown_sec);
  window.PulseSelect?.refresh();

  const logs = Array.isArray(data?.logs) ? data.logs : [];
  const tbody = $('alert-logs-rows');
  const navDot = $('nav-alert-dot');
  const hasRecentFail = logs.slice(0, 5).some(l => !l.ok);
  if (navDot) navDot.hidden = !hasRecentFail;
  if (tbody) {
    tbody.replaceChildren();
    const frag = document.createDocumentFragment();
    for (const item of logs) {
      const tr = make('tr');
      const chName = item.channel === 'telegram' ? 'Telegram' : item.channel === 'webhook' ? 'Webhook' : text(item.channel) || '—';
      const msgCell = make('td');
      msgCell.append(make('div', item.title || item.event_type || '—', 'sys-log-title'));
      if (item.body) msgCell.append(make('div', item.body, 'sys-log-body'));
      const stCell = make('td');
      const stBadge = make('span', item.ok ? '成功' : '失败', 'badge ' + (item.ok ? 'online' : 'offline'));
      stCell.append(stBadge);
      if (!item.ok && item.error) stCell.append(make('div', item.error, 'sys-log-body'));
      tr.append(make('td', time(item.at)), make('td', chName), msgCell, stCell);
      frag.append(tr);
    }
    tbody.append(frag);
  }
  empty($('alert-logs-empty'), logs.length ? '' : '还没有发出过告警。填好 Telegram 后点「发送测试通知」试一下。');
}
// Token and secret 清除 only mark the value; it goes on the next save and can be taken back until then.
function renderAlertClearMarks() {
  const cfg = ui.alertData?.config || {};
  const tg = cfg.telegram || {};
  const wh = cfg.webhook || {};
  if ($('alert-tg-mask')) {
    $('alert-tg-mask').textContent = ui.alertClearTgToken ? '（保存后清除）'
      : tg.bot_token_configured ? `（已保存：${tg.bot_token_mask || '已加密'}）` : '（由 @BotFather 创建）';
  }
  if ($('alert-wh-mask')) {
    $('alert-wh-mask').textContent = ui.alertClearWhSecret ? '（保存后清除）'
      : wh.secret_configured ? `（已保存：${wh.secret_mask || '***'}）` : '';
  }
  if ($('alert-tg-clear')) $('alert-tg-clear').textContent = ui.alertClearTgToken ? '撤销' : '清除';
  if ($('alert-wh-clear')) $('alert-wh-clear').textContent = ui.alertClearWhSecret ? '撤销' : '清除';
}

function renderSystemBackups(data) {
  ui.backupData = data;
  const cfg = data?.config || {};
  if ($('backup-auto-enabled')) $('backup-auto-enabled').checked = cfg.auto_enabled !== false;
  if ($('backup-compress')) $('backup-compress').checked = cfg.compress !== false;
  if ($('backup-interval-hours') && cfg.interval_hours) $('backup-interval-hours').value = String(cfg.interval_hours);
  if ($('backup-retention-count') && cfg.retention_count) $('backup-retention-count').value = String(cfg.retention_count);
  window.PulseSelect?.refresh();

  const items = Array.isArray(data?.backups) ? data.backups : [];
  const tbody = $('backup-list-rows');
  if (tbody) {
    tbody.replaceChildren();
    const frag = document.createDocumentFragment();
    for (const b of items) {
      const tr = make('tr');
      const ops = make('td', undefined, 'cell-ops');
      const acts = make('div', undefined, 'row-actions');
      const dlBtn = make('button', '下载', 'btn small');
      dlBtn.type = 'button';
      dlBtn.addEventListener('click', () => busy(dlBtn, () => downloadAdminFile(`/api/admin/backups/download/${encodeURIComponent(b.name)}`, b.name)));
      const delKey = `backup-del-${b.name}`;
      const delBtn = make('button', isArmed(delKey) ? '确认删除？无法恢复' : '删除', 'btn small danger-link' + (isArmed(delKey) ? ' is-confirming' : ''));
      delBtn.type = 'button';
      delBtn.addEventListener('click', () => armOrRun(delKey, () => renderSystemBackups(ui.backupData), () => busy(delBtn, async () => {
        const res = await api('/api/admin/backups/delete', { body: { name: b.name } });
        renderSystemBackups({ config: ui.backupData?.config || {}, backups: res.backups || [] });
        tell(`已删除快照 ${b.name}。`);
      })));
      acts.append(dlBtn, delBtn);
      ops.append(acts);
      tr.append(
        make('td', b.name, 'sys-file-code'),
        make('td', time(b.created_at)),
        make('td', formatFileSize(b.size_bytes)),
        ops,
      );
      frag.append(tr);
    }
    tbody.append(frag);
  }
  empty($('backup-list-empty'), items.length ? '' : '还没有快照。点「立即创建本地快照」生成第一份，或打开自动快照。');
}

function collectAlertFormPayload() {
  const payload = {
    enabled: Boolean($('alert-enabled')?.checked),
    telegram: {
      enabled: Boolean($('alert-tg-enabled')?.checked),
      chat_id: ($('alert-tg-chat')?.value || '').trim(),
      clear_token: ui.alertClearTgToken,
    },
    webhook: {
      enabled: Boolean($('alert-wh-enabled')?.checked),
      url: ($('alert-wh-url')?.value || '').trim(),
      clear_secret: ui.alertClearWhSecret,
    },
    rules: {
      node_offline: Boolean($('alert-rule-offline')?.checked),
      expiry: Boolean($('alert-rule-expiry')?.checked),
      traffic: Boolean($('alert-rule-traffic')?.checked),
      block: Boolean($('alert-rule-block')?.checked),
      route: Boolean($('alert-rule-route')?.checked),
    },
    offline_grace_sec: Number($('alert-offline-grace')?.value || 120),
    expiry_days: Number($('alert-expiry-days')?.value || 7),
    cooldown_sec: Number($('alert-cooldown-sec')?.value || 300),
  };
  const newTok = ($('alert-tg-token')?.value || '').trim();
  if (newTok) {
    payload.telegram.bot_token = newTok;
    payload.telegram.clear_token = false;
  }
  const newSec = ($('alert-wh-secret')?.value || '').trim();
  if (newSec) {
    payload.webhook.secret = newSec;
    payload.webhook.clear_secret = false;
  }
  return payload;
}

const fluxAlertKeys = ['route_down', 'quota', 'expiry', 'node_offline', 'daily'];
const fluxAlertHours = $('flux-alert-daily-hour');
fluxAlertHours.replaceChildren(...Array.from({length: 24}, (_, h) => option(h, String(h).padStart(2, '0') + ':00')));

function selectedFluxExclusions() {
  return [...$('flux-alert-excluded').querySelectorAll('input:checked')].map(input => Number(input.value));
}
function updateFluxExclusionCount() {
  $('flux-alert-exclusion-count').textContent = `免打扰机器 · 已选 ${selectedFluxExclusions().length} 台`;
}
$('flux-alert-excluded').addEventListener('change', updateFluxExclusionCount);
function renderFluxExclusions(ids = selectedFluxExclusions()) {
  // The inventory and notification settings can arrive in either order.
  const selected = new Set(ids.map(Number).filter(integer));
  const names = new Map(ui.fluxNodes.map(n => [n.id, n.name]));
  for (const id of selected) if (!names.has(id)) names.set(id, '机器 #' + id);
  const box = $('flux-alert-excluded');
  box.replaceChildren();
  for (const [id, name] of names) {
    const label = make('label', undefined, 'blk-sw');
    const input = make('input');
    input.type = 'checkbox';
    input.value = String(id);
    input.checked = selected.has(id);
    label.append(input, make('span', name));
    box.append(label);
  }
  if (!names.size) box.append(make('span', '暂无可选转发机器。', 'muted'));
  updateFluxExclusionCount();
}

function renderFluxChannel(data) {
  const channel = data.telegram || data.channel || data;
  const bound = Boolean(data.telegram_bound ?? channel.bound ?? channel.configured ?? data.bound);
  ui.fluxTelegramBound = bound;
  if (ui.fluxAlertSettings) $('flux-alert-test-btn').disabled = !bound;
  const account = text(channel.bot_username || channel.bot_name || channel.username || data.bot_username);
  const botLabel = account && !account.startsWith('@') ? '@' + account : account;
  const chatId = channel.bound_user_id || channel.chat_id || '';
  const boundUser = text(channel.bound_username);
  const binding = $('flux-alert-binding');
  binding.textContent = bound ? '已绑定 Telegram' : '未绑定接收通道';
  binding.className = 'badge ' + (bound ? 'active' : 'neutral');
  $('flux-alert-bot').textContent = [botLabel, boundUser ? (boundUser.startsWith('@') ? boundUser : '@' + boundUser) : '',
    chatId ? 'Chat ' + chatId : ''].filter(Boolean).join(' · ');
  $('flux-alert-status').textContent = binding.textContent + ' · 链路、代理节点、机器与每日汇总';
  $('flux-alert-sync-btn').hidden = !data.pulse_telegram_ready;
  $('flux-alert-sync-hint').textContent = data.pulse_telegram_ready
    ? `同步后将使用上方已保存的机器人，接收 Chat ID 为 ${data.pulse_chat_id}。`
    : '如需复用探针机器人，请先在上方保存 Bot Token 与纯数字 Chat ID。';
}

async function loadFluxAlerts({ channelOnly = false } = {}) {
  const run = ++ui.fluxAlertRun;
  if (!channelOnly || !ui.fluxAlertSettings) {
    ui.fluxAlertSettings = null;
    $('flux-alert-save-btn').disabled = $('flux-alert-test-btn').disabled = true;
    $('flux-alert-settings').hidden = true;
    $('flux-alert-status').textContent = '正在读取转发通知…';
  }
  try {
    const data = await api('/api/admin/flux/alerts');
    if (run !== ui.fluxAlertRun) return;
    renderFluxChannel(data);
    if (channelOnly && ui.fluxAlertSettings) return;
    const settings = data.settings || data.config || data;
    const hour = settings.daily_hour ?? 9;
    const excluded = settings.excluded_nodes || {};
    if (!settings.events || typeof settings.events !== 'object' || Array.isArray(settings.events)
        || !Number.isInteger(hour) || hour < 0 || hour > 23 || !Array.isArray(excluded.node_offline ?? [])) {
      $('flux-alert-status').textContent = '转发通知配置不完整，请刷新后重试。';
      return;
    }
    for (const key of fluxAlertKeys) $('flux-alert-' + key).checked = !!settings.events[key];
    fluxAlertHours.value = String(hour);
    renderFluxExclusions(excluded.node_offline || []);
    ui.fluxAlertSettings = { events: settings.events, excluded_nodes: excluded };
    $('flux-alert-save-btn').disabled = false;
    $('flux-alert-test-btn').disabled = !ui.fluxTelegramBound;
    $('flux-alert-settings').hidden = false;
    window.PulseSelect?.refresh();
  } catch (err) {
    if (run !== ui.fluxAlertRun || err.silent) return;
    $('flux-alert-status').textContent = '转发通知暂不可用，请稍后刷新重试。';
    $('flux-alert-sync-btn').hidden = true;
  }
}

$('flux-alert-save-btn').addEventListener('click', e => busy(e.currentTarget, async () => {
  if (!ui.fluxAlertSettings) return;
  const { events, excluded_nodes } = ui.fluxAlertSettings;
  const body = {
    events: { ...events },
    daily_hour: Number(fluxAlertHours.value),
    excluded_nodes: { ...excluded_nodes, node_offline: selectedFluxExclusions() },
  };
  for (const key of fluxAlertKeys) body.events[key] = $('flux-alert-' + key).checked;
  await api('/api/admin/flux/alerts', { body });
  tell('转发通知配置已保存。');
}));
$('flux-alert-test-btn').addEventListener('click', e => busy(e.currentTarget, async () => {
  await api('/api/admin/flux/alerts/test', { body: {} });
  tell('转发测试通知已发送。');
}));
$('flux-alert-sync-btn').addEventListener('click', e => busy(e.currentTarget, async () => {
  await api('/api/admin/flux/alerts/sync-telegram', { body: {} });
  await loadFluxAlerts({ channelOnly: true });
  tell('已同步探针 Telegram 机器人。');
}));

const fluxAuditActions = new Map([
  ['route.create', '创建链路'], ['route.update', '更新链路'], ['route.delete', '删除链路'],
  ['route.apply', '下发链路'], ['route.enable', '启用链路'], ['route.disable', '停用链路'],
  ['route.start', '启动链路'], ['route.stop', '停止链路'], ['route.restart', '重启链路'],
  ['route.test', '测试链路'], ['route.probe', '探测链路'], ['route.check', '检查链路'],
  ['route.clone', '复制链路'], ['route.reorder', '调整链路排序'], ['route.reset_traffic', '重置链路流量'],
  ['route.batch_apply', '批量下发链路'], ['route.batch_delete', '批量删除链路'],
  ['routes.reorder', '调整链路顺序'],
  ['singbox.create', '创建节点'], ['singbox.update', '更新节点'], ['singbox.delete', '删除节点'],
  ['singbox.apply', '下发节点'], ['singbox.enable', '启用节点'], ['singbox.disable', '停用节点'],
  ['singbox.start', '启动节点'], ['singbox.stop', '停止节点'], ['singbox.restart', '重启节点'],
  ['singbox.install', '安装 sing-box'], ['singbox.uninstall', '卸载 sing-box'],
  ['singbox.reset_traffic', '重置节点流量'], ['singbox.reorder', '调整节点排序'],
  ['singbox.renew', '续期节点'], ['singbox.rotate_secret', '轮换节点凭据'],
  ['subscription.create', '创建订阅'], ['subscription.update', '更新订阅'], ['subscription.delete', '删除订阅'],
  ['subscription.enable', '启用订阅'], ['subscription.disable', '停用订阅'], ['subscription.fetch', '客户端拉取订阅'],
  ['subscription.rotate_token', '轮换订阅令牌'], ['subscription.reset_token', '重置订阅令牌'],
  ['subscription.reset_traffic', '重置订阅流量'], ['subscription.revoke', '撤销订阅'],
  ['node.create', '新增机器'], ['node.update', '更新机器'], ['node.delete', '删除机器'],
  ['node.bridge_create', 'SSH 直连部署机器'], ['node.bridge_update', '更新转发配置与端口池'],
  ['nodes.reorder', '调整机器顺序'],
  ['node.rename', '重命名机器'], ['node.reorder', '调整机器排序'], ['node.order', '调整机器顺序'],
  ['node.probe', '探测机器'], ['node.install_realm', '安装 Realm'], ['node.uninstall_realm', '卸载 Realm'],
  ['node.install_agent', '安装审计 Agent'], ['node.uninstall_agent', '卸载审计 Agent'],
  ['node.install_singbox', '安装 sing-box 组件'], ['node.reenroll', '签发重装命令'],
  ['node.enroll', '注册机器'], ['node.ssh_test', '测试 SSH 连接'], ['node.reset_traffic', '重置机器流量'],
  ['enroll.ticket', '签发接入票据'], ['enroll.update', '更新接入票据'], ['enroll.consume', '消费接入票据'],
  ['enroll.register', '机器接入'], ['enroll.revoke', '撤销接入票据'],
  ['enroll.ticket_update', '更新接入票据'], ['enroll.complete', '机器注册完成'],
  ['enroll.reinstall_ticket', '生成重装命令'], ['enroll.reinstall_complete', '机器重装完成'],
  ['console.unlock', '解锁 SSH 终端'], ['console.unlock_failed', '解锁终端失败'],
  ['console.open', '打开 SSH 终端'], ['console.close', '关闭 SSH 终端'], ['console.connect', '连接 SSH 终端'],
  ['console.disconnect', '断开 SSH 终端'], ['console.ticket', '签发终端票据'], ['console.resize', '调整终端大小'],
  ['auth.login', '登录'], ['auth.login_failed', '登录失败'], ['auth.logout', '退出登录'],
  ['auth.sso_issue', '管理台单点登录'], ['auth.sso_revoke', '撤销单点登录'],
  ['auth.change_password', '修改密码'], ['auth.revoke_session', '注销会话'],
  ['account.update', '更新账号'], ['account.password', '修改账号密码'],
  ['alerts.save', '保存转发通知'], ['alerts.update', '更新转发通知'], ['alerts.test', '测试转发通知'],
  ['alerts.settings', '保存转发通知'], ['telegram.configure', '保存 Telegram 设置'],
  ['telegram.bridge_sync', '同步探针 Telegram 通道'],
  ['alerts.sync_telegram', '同步 Telegram 机器人'], ['telegram.bind', '绑定 Telegram'],
  ['telegram.unbind', '解绑 Telegram'], ['telegram.test', '发送 Telegram 测试通知'],
]);
const fluxAuditCategories = {
  route: 'route', routes: 'route', singbox: 'node', subscription: 'subscription', sub: 'subscription',
  node: 'machine', nodes: 'machine', machine: 'machine', enroll: 'machine', console: 'console', ssh: 'console',
  account: 'account', auth: 'account', alert: 'account', alerts: 'account', telegram: 'account',
};
function renderFluxAudit() {
  if (!ui.fluxAuditEntries) return;
  const query = text($('flux-audit-search').value).toLowerCase();
  const category = $('flux-audit-cat').value;
  const rows = document.createDocumentFragment();
  let count = 0;
  for (const entry of ui.fluxAuditEntries) {
    const action = text(entry.action);
    const failed = entry.ok === false || entry.success === false || !!entry.error
      || ['failed', 'error'].includes(entry.status) || action.endsWith('_failed');
    if (category === 'failed' && !failed) continue;
    if (category !== 'failed' && category !== 'all' && category !== fluxAuditCategories[action.split('.')[0]]) continue;
    const label = fluxAuditActions.get(action) || action || '—';
    const target = entry.target_name || entry.target || [entry.target_type, entry.target_id].filter(Boolean).join(' ');
    const detail = entry.detail || entry.summary || entry.error;
    const summary = detail && typeof detail === 'object' ? JSON.stringify(detail) : text(detail);
    const actor = entry.actor || entry.username || entry.operator;
    const ip = entry.ip || entry.source_ip || entry.client_ip;
    if (query && ![label, action, target, summary, actor, ip].join(' ').toLowerCase().includes(query)) continue;
    const row = make('tr');
    const cell = make('td');
    const pill = make('span', failed && !label.endsWith('失败') ? label + ' · 失败' : label, 'audit-act-pill' + (failed ? ' is-warn' : ''));
    pill.title = action;
    cell.append(pill);
    row.append(make('td', time(entry.ts ?? entry.at ?? entry.created_at ?? entry.timestamp), 'audit-time-cell'), cell,
      make('td', target || '—', 'audit-target-cell'), make('td', summary || '—', 'audit-detail-cell'),
      make('td', actor || '—'), make('td', ip || '—'));
    rows.append(row);
    count++;
  }
  $('flux-audit-rows').replaceChildren(rows);
  $('flux-audit-caption').textContent = `显示 ${count} / ${ui.fluxAuditEntries.length} 条记录`;
  empty($('flux-audit-empty'), count ? '' : ui.fluxAuditEntries.length ? '没有匹配的转发记录。' : '暂无转发审计记录。');
}
async function loadFluxAudit() {
  const run = ++ui.fluxAuditRun;
  ui.fluxAuditEntries = null;
  $('flux-audit-caption').textContent = '正在读取转发记录…';
  $('flux-audit-rows').replaceChildren();
  empty($('flux-audit-empty'), '');
  try {
    const data = await api('/api/admin/flux/audit');
    if (run !== ui.fluxAuditRun) return;
    if (!Array.isArray(data.entries)) throw new ApiError('转发审计日志格式有误。');
    ui.fluxAuditEntries = data.entries.filter(e => e && typeof e === 'object').slice(0, 200);
    renderFluxAudit();
  } catch (err) {
    if (run !== ui.fluxAuditRun || err.silent) return;
    $('flux-audit-caption').textContent = '转发记录暂不可用，请稍后点「刷新」重试。';
  }
}
$('flux-audit-search').addEventListener('input', renderFluxAudit);
$('flux-audit-cat').addEventListener('change', renderFluxAudit);

$('report-interval').addEventListener('change', e => busy(e.target, async () => {
  const sel = e.target;
  try {
    const res = await api('/api/admin/report-interval', { body: { interval: Number(sel.value) } });
    sel.dataset.saved = String(res.interval);
    tell(`已改为每 ${res.interval} 秒上报一次。`);
  } catch (err) { sel.value = sel.dataset.saved || '3'; throw err; }
}));

async function loadSystemView() {
  const run = ++ui.systemRun;
  await Promise.all([
    api('/api/admin/alerts').then(data => { if (run === ui.systemRun) renderSystemAlerts(data); }),
    api('/api/admin/backups').then(data => { if (run === ui.systemRun) renderSystemBackups(data); }),
    api('/api/admin/branding').then(data => { if (run === ui.systemRun && data.branding) renderBranding(data.branding); }),
    api('/api/admin/report-interval').then(data => { if (run === ui.systemRun) { const sel = $('report-interval'); sel.value = sel.dataset.saved = String(data.interval); } }),
    ...(ui.fluxEnabled ? [loadFluxAlerts()] : []),
  ]);
}

async function downloadAdminFile(url, fallbackName) {
  let resp;
  try {
    resp = await fetch(url, { method: 'GET', credentials: 'same-origin', cache: 'no-store' });
  } catch {
    throw new ApiError('下载请求失败，暂时无法连接管理后台。');
  }
  if (!resp.ok) {
    let errObj = null;
    try { errObj = await resp.json(); } catch {}
    throw new ApiError(text(errObj?.error) || `导出失败（HTTP ${resp.status}）。`);
  }
  const disp = resp.headers.get('Content-Disposition') || '';
  const m = disp.match(/filename="([^"]+)"/i);
  const dlName = (m && m[1]) || fallbackName || 'pulse-export';
  const blob = await resp.blob();
  const objUrl = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = objUrl;
  link.download = dlName;
  link.hidden = true;
  document.body.append(link);
  link.click();
  setTimeout(() => { link.remove(); URL.revokeObjectURL(objUrl); }, 1000);
}

$('alert-tg-token')?.addEventListener('input', () => {
  if ($('alert-tg-token').value.trim() && ui.alertClearTgToken) { ui.alertClearTgToken = false; renderAlertClearMarks(); }
});
$('alert-wh-secret')?.addEventListener('input', () => {
  if ($('alert-wh-secret').value.trim() && ui.alertClearWhSecret) { ui.alertClearWhSecret = false; renderAlertClearMarks(); }
});
$('alert-tg-clear')?.addEventListener('click', () => {
  ui.alertClearTgToken = !ui.alertClearTgToken;
  if (ui.alertClearTgToken && $('alert-tg-token')) $('alert-tg-token').value = '';
  renderAlertClearMarks();
});
$('alert-wh-clear')?.addEventListener('click', () => {
  ui.alertClearWhSecret = !ui.alertClearWhSecret;
  if (ui.alertClearWhSecret && $('alert-wh-secret')) $('alert-wh-secret').value = '';
  renderAlertClearMarks();
});
$('alert-save-btn')?.addEventListener('click', e => busy(e.currentTarget, async () => {
  const payload = collectAlertFormPayload();
  const res = await api('/api/admin/alerts', { body: payload });
  renderSystemAlerts({ config: res.config, logs: ui.alertData?.logs || [] });
  tell('告警设置已保存。');
  if (ui.fluxEnabled) await loadFluxAlerts({ channelOnly: true });
}));
$('alert-test-btn')?.addEventListener('click', e => busy(e.currentTarget, async () => {
  const payload = collectAlertFormPayload();
  try {
    const res = await api('/api/admin/alerts/test', { body: payload });
    renderSystemAlerts({ config: ui.alertData?.config || {}, logs: res.logs || [] });
    tell('测试告警已成功推送，请在接收端查收！');
  } catch (err) {
    await loadSystemView().catch(() => {});
    throw err;
  }
}));
$('backup-policy-save')?.addEventListener('click', e => busy(e.currentTarget, async () => {
  const payload = {
    auto_enabled: Boolean($('backup-auto-enabled')?.checked),
    compress: Boolean($('backup-compress')?.checked),
    interval_hours: Number($('backup-interval-hours')?.value || 24),
    retention_count: Number($('backup-retention-count')?.value || 7),
  };
  const res = await api('/api/admin/backups/config', { body: payload });
  renderSystemBackups({ config: res.config, backups: ui.backupData?.backups || [] });
  tell('自动快照设置已保存。');
}));
$('backup-create-now')?.addEventListener('click', e => busy(e.currentTarget, async () => {
  const res = await api('/api/admin/backups/create', { body: {} });
  renderSystemBackups({ config: ui.backupData?.config || {}, backups: res.backups || [] });
  tell(`快照已创建：${res.created?.name || ''}（${formatFileSize(res.created?.size_bytes)}）。`);
}));
$('backup-export-gz')?.addEventListener('click', e => busy(e.currentTarget, async () => {
  await downloadAdminFile('/api/admin/backups/export-db?format=gzip', 'pulse-backup.sqlite3.gz');
  tell('备份已开始下载。');
}));
$('backup-export-raw')?.addEventListener('click', e => { $('backup-more').open = false; busy(e.currentTarget, async () => {
  await downloadAdminFile('/api/admin/backups/export-db?format=raw', 'pulse-backup.sqlite3');
  tell('未压缩数据库已开始下载。');
}); });
$('backup-export-config')?.addEventListener('click', e => { $('backup-more').open = false; busy(e.currentTarget, async () => {
  await downloadAdminFile('/api/admin/backups/export-config', 'pulse-config.json');
  tell('配置文件已开始下载。');
}); });
document.addEventListener('click', e => {
  const menu = $('backup-more');
  if (menu?.open && !menu.contains(e.target)) menu.open = false;
});
