const $ = id => document.getElementById(id);
const ui = {
  forwarderEnabled: false, forwarderOnline: null, forwarderNodes: [],
  forwarderAlertRun: 0, forwarderAlertSettings: null, forwarderTelegramBound: false, forwarderAuditRun: 0, forwarderAuditEntries: [],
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
