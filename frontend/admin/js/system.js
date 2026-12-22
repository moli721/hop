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
  window.HopSelect?.refresh();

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
  window.HopSelect?.refresh();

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

const forwarderAlertKeys = ['route_down', 'quota', 'expiry', 'node_offline', 'daily'];
const forwarderAlertHours = $('forwarder-alert-daily-hour');
forwarderAlertHours.replaceChildren(...Array.from({length: 24}, (_, h) => option(h, String(h).padStart(2, '0') + ':00')));

function selectedForwarderExclusions() {
  return [...$('forwarder-alert-excluded').querySelectorAll('input:checked')].map(input => Number(input.value));
}
function updateForwarderExclusionCount() {
  $('forwarder-alert-exclusion-count').textContent = `免打扰机器 · 已选 ${selectedForwarderExclusions().length} 台`;
}
$('forwarder-alert-excluded').addEventListener('change', updateForwarderExclusionCount);
function renderForwarderExclusions(ids = selectedForwarderExclusions()) {
  // The inventory and notification settings can arrive in either order.
  const selected = new Set(ids.map(Number).filter(integer));
  const names = new Map(ui.forwarderNodes.map(n => [n.id, n.name]));
  for (const id of selected) if (!names.has(id)) names.set(id, '机器 #' + id);
  const box = $('forwarder-alert-excluded');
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
  updateForwarderExclusionCount();
}

function renderForwarderChannel(data) {
  const channel = data.telegram || data.channel || data;
  const bound = Boolean(data.telegram_bound ?? channel.bound ?? channel.configured ?? data.bound);
  ui.forwarderTelegramBound = bound;
  if (ui.forwarderAlertSettings) $('forwarder-alert-test-btn').disabled = !bound;
  const account = text(channel.bot_username || channel.bot_name || channel.username || data.bot_username);
  const botLabel = account && !account.startsWith('@') ? '@' + account : account;
  const chatId = channel.bound_user_id || channel.chat_id || '';
  const boundUser = text(channel.bound_username);
  const binding = $('forwarder-alert-binding');
  binding.textContent = bound ? '已绑定 Telegram' : '未绑定接收通道';
  binding.className = 'badge ' + (bound ? 'active' : 'neutral');
  $('forwarder-alert-bot').textContent = [botLabel, boundUser ? (boundUser.startsWith('@') ? boundUser : '@' + boundUser) : '',
    chatId ? 'Chat ' + chatId : ''].filter(Boolean).join(' · ');
  $('forwarder-alert-status').textContent = binding.textContent + ' · 链路、代理节点、机器与每日汇总';
  $('forwarder-alert-sync-btn').hidden = !data.monitor_telegram_ready;
  $('forwarder-alert-sync-hint').textContent = data.monitor_telegram_ready
    ? `同步后将使用上方已保存的机器人，接收 Chat ID 为 ${data.monitor_chat_id}。`
    : '如需复用探针机器人，请先在上方保存 Bot Token 与纯数字 Chat ID。';
}

async function loadForwarderAlerts({ channelOnly = false } = {}) {
  const run = ++ui.forwarderAlertRun;
  if (!channelOnly || !ui.forwarderAlertSettings) {
    ui.forwarderAlertSettings = null;
    $('forwarder-alert-save-btn').disabled = $('forwarder-alert-test-btn').disabled = true;
    $('forwarder-alert-settings').hidden = true;
    $('forwarder-alert-status').textContent = '正在读取转发通知…';
  }
  try {
    const data = await api('/api/admin/forwarder/alerts');
    if (run !== ui.forwarderAlertRun) return;
    renderForwarderChannel(data);
    if (channelOnly && ui.forwarderAlertSettings) return;
    const settings = data.settings || data.config || data;
    const hour = settings.daily_hour ?? 9;
    const excluded = settings.excluded_nodes || {};
    if (!settings.events || typeof settings.events !== 'object' || Array.isArray(settings.events)
        || !Number.isInteger(hour) || hour < 0 || hour > 23 || !Array.isArray(excluded.node_offline ?? [])) {
      $('forwarder-alert-status').textContent = '转发通知配置不完整，请刷新后重试。';
      return;
    }
    for (const key of forwarderAlertKeys) $('forwarder-alert-' + key).checked = !!settings.events[key];
    forwarderAlertHours.value = String(hour);
    renderForwarderExclusions(excluded.node_offline || []);
    ui.forwarderAlertSettings = { events: settings.events, excluded_nodes: excluded };
    $('forwarder-alert-save-btn').disabled = false;
    $('forwarder-alert-test-btn').disabled = !ui.forwarderTelegramBound;
    $('forwarder-alert-settings').hidden = false;
    window.HopSelect?.refresh();
  } catch (err) {
    if (run !== ui.forwarderAlertRun || err.silent) return;
    $('forwarder-alert-status').textContent = '转发通知暂不可用，请稍后刷新重试。';
    $('forwarder-alert-sync-btn').hidden = true;
  }
}

$('forwarder-alert-save-btn').addEventListener('click', e => busy(e.currentTarget, async () => {
  if (!ui.forwarderAlertSettings) return;
  const { events, excluded_nodes } = ui.forwarderAlertSettings;
  const body = {
    events: { ...events },
    daily_hour: Number(forwarderAlertHours.value),
    excluded_nodes: { ...excluded_nodes, node_offline: selectedForwarderExclusions() },
  };
  for (const key of forwarderAlertKeys) body.events[key] = $('forwarder-alert-' + key).checked;
  await api('/api/admin/forwarder/alerts', { body });
  tell('转发通知配置已保存。');
}));
$('forwarder-alert-test-btn').addEventListener('click', e => busy(e.currentTarget, async () => {
  await api('/api/admin/forwarder/alerts/test', { body: {} });
  tell('转发测试通知已发送。');
}));
$('forwarder-alert-sync-btn').addEventListener('click', e => busy(e.currentTarget, async () => {
  await api('/api/admin/forwarder/alerts/sync-telegram', { body: {} });
  await loadForwarderAlerts({ channelOnly: true });
  tell('已同步探针 Telegram 机器人。');
}));

const forwarderAuditActions = new Map([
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
const forwarderAuditCategories = {
  route: 'route', routes: 'route', singbox: 'node', subscription: 'subscription', sub: 'subscription',
  node: 'machine', nodes: 'machine', machine: 'machine', enroll: 'machine', console: 'console', ssh: 'console',
  account: 'account', auth: 'account', alert: 'account', alerts: 'account', telegram: 'account',
};
function renderForwarderAudit() {
  if (!ui.forwarderAuditEntries) return;
  const query = text($('forwarder-audit-search').value).toLowerCase();
  const category = $('forwarder-audit-cat').value;
  const rows = document.createDocumentFragment();
  let count = 0;
  for (const entry of ui.forwarderAuditEntries) {
    const action = text(entry.action);
    const failed = entry.ok === false || entry.success === false || !!entry.error
      || ['failed', 'error'].includes(entry.status) || action.endsWith('_failed');
    if (category === 'failed' && !failed) continue;
    if (category !== 'failed' && category !== 'all' && category !== forwarderAuditCategories[action.split('.')[0]]) continue;
    const label = forwarderAuditActions.get(action) || action || '—';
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
  $('forwarder-audit-rows').replaceChildren(rows);
  $('forwarder-audit-caption').textContent = `显示 ${count} / ${ui.forwarderAuditEntries.length} 条记录`;
  empty($('forwarder-audit-empty'), count ? '' : ui.forwarderAuditEntries.length ? '没有匹配的转发记录。' : '暂无转发审计记录。');
}
async function loadForwarderAudit() {
  const run = ++ui.forwarderAuditRun;
  ui.forwarderAuditEntries = null;
  $('forwarder-audit-caption').textContent = '正在读取转发记录…';
  $('forwarder-audit-rows').replaceChildren();
  empty($('forwarder-audit-empty'), '');
  try {
    const data = await api('/api/admin/forwarder/audit');
    if (run !== ui.forwarderAuditRun) return;
    if (!Array.isArray(data.entries)) throw new ApiError('转发审计日志格式有误。');
    ui.forwarderAuditEntries = data.entries.filter(e => e && typeof e === 'object').slice(0, 200);
    renderForwarderAudit();
  } catch (err) {
    if (run !== ui.forwarderAuditRun || err.silent) return;
    $('forwarder-audit-caption').textContent = '转发记录暂不可用，请稍后点「刷新」重试。';
  }
}
$('forwarder-audit-search').addEventListener('input', renderForwarderAudit);
$('forwarder-audit-cat').addEventListener('change', renderForwarderAudit);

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
    ...(ui.forwarderEnabled ? [loadForwarderAlerts()] : []),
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
  const dlName = (m && m[1]) || fallbackName || 'hop-export';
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
  if (ui.forwarderEnabled) await loadForwarderAlerts({ channelOnly: true });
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
  await downloadAdminFile('/api/admin/backups/export-db?format=gzip', 'hop-backup.sqlite3.gz');
  tell('备份已开始下载。');
}));
$('backup-export-raw')?.addEventListener('click', e => { $('backup-more').open = false; busy(e.currentTarget, async () => {
  await downloadAdminFile('/api/admin/backups/export-db?format=raw', 'hop-backup.sqlite3');
  tell('未压缩数据库已开始下载。');
}); });
$('backup-export-config')?.addEventListener('click', e => { $('backup-more').open = false; busy(e.currentTarget, async () => {
  await downloadAdminFile('/api/admin/backups/export-config', 'hop-config.json');
  tell('配置文件已开始下载。');
}); });
document.addEventListener('click', e => {
  const menu = $('backup-more');
  if (menu?.open && !menu.contains(e.target)) menu.open = false;
});
