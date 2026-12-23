// ── 系统设置：上报间隔、告警、备份、站点品牌、转发通知与转发审计 ───────────
// A settings card is a map from each setting to the input that shows it.
const alertFields = { enabled: 'alert-enabled', offline_grace_sec: 'alert-offline-grace', expiry_days: 'alert-expiry-days', cooldown_sec: 'alert-cooldown-sec' };
const telegramFields = { enabled: 'alert-tg-enabled', chat_id: 'alert-tg-chat' };
const webhookFields = { enabled: 'alert-wh-enabled', url: 'alert-wh-url' };
const alertRuleFields = {
  node_offline: 'alert-rule-offline', expiry: 'alert-rule-expiry', traffic: 'alert-rule-traffic', block: 'alert-rule-block', route: 'alert-rule-route',
};
const backupFields = { auto_enabled: 'backup-auto-enabled', compress: 'backup-compress', interval_hours: 'backup-interval-hours', retention_count: 'backup-retention-count' };
const brandFields = {
  site_name: 'brand-site-name', deck_enabled: 'brand-deck-enabled', deck_title: 'brand-deck-title',
  deck_tag1: 'brand-deck-tag1', deck_tag2: 'brand-deck-tag2', deck_bubble: 'brand-deck-bubble',
};
function fillFields(map, values) {
  for (const [key, id] of Object.entries(map)) $(id)[$(id).type === 'checkbox' ? 'checked' : 'value'] = values[key];
}
// A saved number the list does not offer leaves the select blank; it is then sent as the recommended one.
const pickedNumber = select => Number(select.value || select.querySelector('[selected]').value);
function readFields(map) {
  return Object.fromEntries(Object.entries(map).map(([key, id]) =>
    [key, $(id).type === 'checkbox' ? $(id).checked : $(id).tagName === 'SELECT' ? pickedNumber($(id)) : val(id)]));
}
function setBadge(id, on, label) {
  $(id).textContent = label;
  $(id).className = 'badge ' + (on ? 'active' : 'neutral');
}

// A saved token or secret never comes back to the page. 清除 only marks it; it goes on the next save and can be taken back until then.
const alertSecrets = {
  tg: { input: 'alert-tg-token', dropped: false, saved: ({ telegram: t }) => t.bot_token_configured && (t.bot_token_mask || '已加密'), hint: '（由 @BotFather 创建）' },
  wh: { input: 'alert-wh-secret', dropped: false, saved: ({ webhook: w }) => w.secret_configured && (w.secret_mask || '***'), hint: '' },
};
function dropSecret(name, dropped) {
  const secret = alertSecrets[name], saved = ui.alertData?.config && secret.saved(ui.alertData.config);
  secret.dropped = dropped;
  if (dropped) $(secret.input).value = '';
  $(`alert-${name}-mask`).textContent = dropped ? '（保存后清除）' : saved ? `（已保存：${saved}）` : secret.hint;
  $(`alert-${name}-clear`).textContent = dropped ? '撤销' : '清除';
}
for (const [name, secret] of Object.entries(alertSecrets)) {
  $(`alert-${name}-clear`).addEventListener('click', () => dropSecret(name, !secret.dropped));
  $(secret.input).addEventListener('input', () => { if (val(secret.input)) dropSecret(name, false); });
}

function renderSystemAlerts(change) {
  ui.alertData = { ...ui.alertData, ...change };
  const { config, logs = [] } = ui.alertData;
  if (config) {
    ui.shownSettings.add('alerts');
    const { telegram: tg, webhook: wh } = config;
    fillFields(alertFields, config);
    fillFields(telegramFields, tg);
    fillFields(webhookFields, wh);
    fillFields(alertRuleFields, config.rules);
    for (const [name, secret] of Object.entries(alertSecrets)) { $(secret.input).value = ''; dropSecret(name, false); }
    const ready = tg.enabled && tg.bot_token_configured && tg.chat_id;
    setBadge('alert-tg-status', ready, ready ? '已配置启用' : tg.bot_token_configured ? '已暂停 / 缺 Chat ID' : '未配置');
    setBadge('alert-wh-status', wh.enabled && wh.url, wh.enabled && wh.url ? '已启用' : '未启用');
  }
  $('nav-alert-dot').hidden = logs.slice(0, 5).every(l => l.ok);
  $('alert-logs-rows').replaceChildren(...logs.map(l => row(time(l.at), { telegram: 'Telegram', webhook: 'Webhook' }[l.channel] || l.channel || '—',
    h('td', h('div.sys-log-title', l.title || l.event_type || '—'), l.body && h('div.sys-log-body', l.body)),
    h('td', h('span.badge.' + (l.ok ? 'online' : 'offline'), l.ok ? '成功' : '失败'), !l.ok && l.error && h('div.sys-log-body', l.error)))));
  empty($('alert-logs-empty'), logs.length ? '' : '还没有发出过告警。填好 Telegram 后点「发送测试通知」试一下。');
}
function alertPayload() {
  needSettings('alerts');
  const { tg, wh } = alertSecrets, token = val(tg.input), secret = val(wh.input);
  return {
    ...readFields(alertFields),
    telegram: { ...readFields(telegramFields), clear_token: tg.dropped, ...(token && { bot_token: token }) },
    webhook: { ...readFields(webhookFields), clear_secret: wh.dropped, ...(secret && { secret }) },
    rules: readFields(alertRuleFields),
  };
}
onClick('alert-save-btn', async () => {
  const { config } = await api('/api/admin/alerts', { body: alertPayload() });
  renderSystemAlerts({ config });
  tell('告警设置已保存。');
  if (ui.forwarderEnabled) await loadForwarderAlerts({ channelOnly: true });
});
onClick('alert-test-btn', async () => {
  try {
    const { logs } = await api('/api/admin/alerts/test', { body: alertPayload() });
    renderSystemAlerts({ logs });
    tell('测试告警已成功推送，请在接收端查收！');
  } catch (err) {
    await loadSystemView().catch(() => {});
    throw err;
  }
});

function renderSystemBackups(change) {
  ui.backupData = { ...ui.backupData, ...change };
  const { config, backups = [] } = ui.backupData;
  if (config) {
    ui.shownSettings.add('backups');
    fillFields(backupFields, config);
  }
  $('backup-list-rows').replaceChildren(...backups.map(({ name, created_at, size_bytes }) => {
    const key = `backup-del-${name}`;
    const download = e => busy(e.currentTarget, () => downloadAdminFile(`/api/admin/backups/download/${encodeURIComponent(name)}`, name));
    const remove = e => armOrRun(key, renderSystemBackups, () => busy(e.currentTarget, async () => {
      const { backups } = await api('/api/admin/backups/delete', { body: { name } });
      renderSystemBackups({ backups });
      tell(`已删除快照 ${name}。`);
    }));
    return row(h('td.sys-file-code', name), time(created_at), fmtFileSize(size_bytes), h('td.cell-ops', h('div.row-actions',
      h('button.btn.small', { click: download }, '下载'),
      h('button.btn.small.danger-link' + (isArmed(key) ? '.is-confirming' : ''), { click: remove }, isArmed(key) ? '确认删除？无法恢复' : '删除'))));
  }));
  empty($('backup-list-empty'), backups.length ? '' : '还没有快照。点「立即创建本地快照」生成第一份，或打开自动快照。');
}
onClick('backup-policy-save', async () => {
  needSettings('backups');
  const { config } = await api('/api/admin/backups/config', { body: readFields(backupFields) });
  renderSystemBackups({ config });
  tell('自动快照设置已保存。');
});
onClick('backup-create-now', async () => {
  const { created, backups } = await api('/api/admin/backups/create', { body: {} });
  renderSystemBackups({ backups });
  tell(`快照已创建：${created.name}（${fmtFileSize(created.size_bytes)}）。`);
});
for (const [id, path, name, done] of [
  ['gz', 'export-db?format=gzip', 'hop-backup.sqlite3.gz', '备份已开始下载。'],
  ['raw', 'export-db?format=raw', 'hop-backup.sqlite3', '未压缩数据库已开始下载。'],
  ['config', 'export-config', 'hop-config.json', '配置文件已开始下载。'],
]) onClick('backup-export-' + id, async () => {
  $('backup-more').open = false;
  await downloadAdminFile('/api/admin/backups/' + path, name);
  tell(done);
});
document.addEventListener('click', e => {
  if (!$('backup-more').contains(e.target)) $('backup-more').open = false;
});

function renderBranding(branding) {
  ui.shownSettings.add('branding');
  fillFields(brandFields, branding);
  empty($('acc-branding-error'), '');
}
onSubmit('acc-branding-form', 'acc-branding-error', async () => {
  needSettings('branding');
  try { renderBranding((await api('/api/admin/branding', { body: readFields(brandFields) })).branding); }
  catch (err) { report(err); throw err; }
  tell('站点品牌已保存，公开页已更新。');
});

const forwarderAlertKeys = ['route_down', 'quota', 'expiry', 'node_offline', 'daily'];
$('forwarder-alert-daily-hour').append(...Array.from({ length: 24 }, (_, hour) => option(hour, String(hour).padStart(2, '0') + ':00')));

const selectedForwarderExclusions = () => [...$('forwarder-alert-excluded').querySelectorAll('input:checked')].map(input => Number(input.value));
function updateForwarderExclusionCount() {
  $('forwarder-alert-exclusion-count').textContent = `免打扰机器 · 已选 ${selectedForwarderExclusions().length} 台`;
}
$('forwarder-alert-excluded').addEventListener('change', updateForwarderExclusionCount);
// The inventory and notification settings can arrive in either order.
function renderForwarderExclusions(ids = selectedForwarderExclusions()) {
  const names = new Map(ui.forwarderNodes.map(n => [n.id, n.name]));
  for (const id of ids) if (!names.has(id)) names.set(id, '机器 #' + id);
  $('forwarder-alert-excluded').replaceChildren(...[...names].map(([id, name]) =>
    h('label.blk-sw', h('input', { type: 'checkbox', value: id, checked: ids.includes(id) }), h('span', name))));
  if (!names.size) $('forwarder-alert-excluded').append(h('span.muted', '暂无可选转发机器。'));
  updateForwarderExclusionCount();
}

function renderForwarderChannel(data) {
  const at = name => name && '@' + name.replace(/^@/, ''), label = data.telegram_bound ? '已绑定 Telegram' : '未绑定接收通道';
  setBadge('forwarder-alert-binding', data.telegram_bound, label);
  $('forwarder-alert-bot').textContent = [at(data.bot_username), at(data.bound_username), data.bound_user_id && 'Chat ' + data.bound_user_id].filter(Boolean).join(' · ');
  $('forwarder-alert-status').textContent = label + ' · 链路、代理节点、机器与每日汇总';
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
    if (!channelOnly || !ui.forwarderAlertSettings) {
      const { events, daily_hour = 9, excluded_nodes } = data.settings || {}, excluded = excluded_nodes?.node_offline ?? [];
      if (events?.constructor !== Object || !Number.isInteger(daily_hour) || daily_hour < 0 || daily_hour > 23 || !Array.isArray(excluded)) {
        $('forwarder-alert-status').textContent = '转发通知配置不完整，请刷新后重试。';
        return;
      }
      for (const key of forwarderAlertKeys) $('forwarder-alert-' + key).checked = events[key];
      $('forwarder-alert-daily-hour').value = daily_hour;
      renderForwarderExclusions(excluded);
      ui.forwarderAlertSettings = { events, excluded_nodes };
      $('forwarder-alert-save-btn').disabled = $('forwarder-alert-settings').hidden = false;
    }
    $('forwarder-alert-test-btn').disabled = !data.telegram_bound;
  } catch (err) {
    if (run !== ui.forwarderAlertRun || err.silent) return;
    $('forwarder-alert-status').textContent = '转发通知暂不可用，请稍后刷新重试。';
    $('forwarder-alert-sync-btn').hidden = true;
  }
}
onClick('forwarder-alert-save-btn', async () => {
  const { events, excluded_nodes } = ui.forwarderAlertSettings;
  await api('/api/admin/forwarder/alerts', { body: {
    events: { ...events, ...Object.fromEntries(forwarderAlertKeys.map(key => [key, $('forwarder-alert-' + key).checked])) },
    daily_hour: Number($('forwarder-alert-daily-hour').value),
    excluded_nodes: { ...excluded_nodes, node_offline: selectedForwarderExclusions() },
  } });
  tell('转发通知配置已保存。');
});
onClick('forwarder-alert-test-btn', async () => {
  await api('/api/admin/forwarder/alerts/test', { body: {} });
  tell('转发测试通知已发送。');
});
onClick('forwarder-alert-sync-btn', async () => {
  await api('/api/admin/forwarder/alerts/sync-telegram', { body: {} });
  await loadForwarderAlerts({ channelOnly: true });
  tell('已同步探针 Telegram 机器人。');
});

const forwarderAuditActions = new Map([
  ['route.create', '创建链路'], ['route.update', '更新链路'], ['route.delete', '删除链路'], ['route.apply', '下发链路'],
  ['route.start', '启动链路'], ['route.stop', '停止链路'], ['routes.reorder', '调整链路顺序'],
  ['singbox.create', '创建节点'], ['singbox.update', '更新节点'], ['singbox.delete', '删除节点'],
  ['subscription.create', '创建订阅'], ['subscription.update', '更新订阅'], ['subscription.delete', '删除订阅'],
  ['node.create', '新增机器'], ['node.update', '更新机器'], ['node.delete', '删除机器'], ['node.bridge_create', 'SSH 直连部署机器'],
  ['node.bridge_update', '更新转发配置与端口池'], ['nodes.reorder', '调整机器顺序'], ['node.rename', '重命名机器'], ['node.probe', '探测机器'],
  ['node.install_realm', '安装 Realm'], ['node.install_agent', '安装审计 Agent'],
  ['enroll.ticket', '签发接入票据'], ['enroll.ticket_update', '更新接入票据'], ['enroll.complete', '机器注册完成'],
  ['enroll.reinstall_ticket', '生成重装命令'], ['enroll.reinstall_complete', '机器重装完成'],
  ['console.unlock', '解锁 SSH 终端'], ['console.unlock_failed', '解锁终端失败'], ['console.open', '打开 SSH 终端'],
  ['console.close', '关闭 SSH 终端'],
  ['auth.login', '登录'], ['auth.login_failed', '登录失败'], ['auth.logout', '退出登录'], ['auth.sso_issue', '管理台单点登录'],
  ['alerts.settings', '保存转发通知'],
  ['telegram.configure', '保存 Telegram 设置'], ['telegram.bridge_sync', '同步探针 Telegram 通道'],
  ['telegram.bind', '绑定 Telegram'], ['telegram.unbind', '解绑 Telegram'],
]);
const forwarderAuditCategories = {
  route: 'route', routes: 'route', singbox: 'node', subscription: 'subscription', node: 'machine', nodes: 'machine', enroll: 'machine',
  console: 'console', account: 'account', auth: 'account', alerts: 'account', telegram: 'account',
};
function renderForwarderAudit() {
  if (!ui.forwarderAuditEntries) return;
  const query = val('forwarder-audit-search').toLowerCase(), category = $('forwarder-audit-cat').value;
  const rows = [];
  for (const { action, target, detail, actor, ip, ts } of ui.forwarderAuditEntries) {
    const failed = action.endsWith('_failed'), label = forwarderAuditActions.get(action) || action;
    if (category === 'failed' ? !failed : category !== 'all' && category !== forwarderAuditCategories[action.split('.')[0]]) continue;
    if (query && ![label, action, target, detail, actor, ip].join(' ').toLowerCase().includes(query)) continue;
    rows.push(row(h('td.audit-time-cell', time(ts)),
      h('td', h('span.audit-act-pill' + (failed ? '.is-warn' : ''), { title: action }, failed && !label.endsWith('失败') ? label + ' · 失败' : label)),
      h('td.audit-target-cell', target || '—'), h('td.audit-detail-cell', detail || '—'), actor || '—', ip || '—'));
  }
  $('forwarder-audit-rows').replaceChildren(...rows);
  $('forwarder-audit-caption').textContent = `显示 ${rows.length} / ${ui.forwarderAuditEntries.length} 条记录`;
  empty($('forwarder-audit-empty'), rows.length ? '' : ui.forwarderAuditEntries.length ? '没有匹配的转发记录。' : '暂无转发审计记录。');
}
async function loadForwarderAudit() {
  const run = ++ui.forwarderAuditRun;
  ui.forwarderAuditEntries = null;
  $('forwarder-audit-caption').textContent = '正在读取转发记录…';
  $('forwarder-audit-rows').replaceChildren();
  empty($('forwarder-audit-empty'), '');
  try {
    const { entries } = await api('/api/admin/forwarder/audit');
    if (run !== ui.forwarderAuditRun) return;
    ui.forwarderAuditEntries = entries.slice(0, 200);
    renderForwarderAudit();
  } catch (err) {
    if (run !== ui.forwarderAuditRun || err.silent) return;
    $('forwarder-audit-caption').textContent = '转发记录暂不可用，请稍后点「刷新」重试。';
  }
}
$('forwarder-audit-search').addEventListener('input', renderForwarderAudit);
$('forwarder-audit-cat').addEventListener('change', renderForwarderAudit);

function showReportInterval(interval) {
  $('report-interval').value = $('report-interval').dataset.saved = interval;
}
$('report-interval').addEventListener('change', e => busy(e.target, async () => {
  try {
    const { interval } = await api('/api/admin/report-interval', { body: { interval: Number(e.target.value) } });
    showReportInterval(interval);
    tell(`已改为每 ${interval} 秒上报一次。`);
  } catch (err) { showReportInterval(e.target.dataset.saved || '3'); throw err; }
}));

async function loadSystemView() {
  const run = ++ui.systemRun;
  const load = async (path, render) => {
    const data = await api('/api/admin/' + path);
    if (run === ui.systemRun) render(data);
  };
  await Promise.all([
    load('alerts', renderSystemAlerts),
    load('backups', renderSystemBackups),
    load('branding', data => renderBranding(data.branding)),
    load('report-interval', data => showReportInterval(data.interval)),
    ui.forwarderEnabled && loadForwarderAlerts(),
  ]);
}

async function downloadAdminFile(url, fallbackName) {
  let resp;
  try { resp = await fetch(url, { credentials: 'same-origin', cache: 'no-store' }); }
  catch { throw new ApiError('下载请求失败，暂时无法连接管理后台。'); }
  if (!resp.ok) {
    const data = await resp.json().catch(() => null);
    throw new ApiError(text(data?.error) || `导出失败（HTTP ${resp.status}）。`);
  }
  const name = (resp.headers.get('Content-Disposition') || '').match(/filename="([^"]+)"/i)?.[1] || fallbackName;
  const link = h('a', { href: URL.createObjectURL(await resp.blob()), download: name, hidden: true });
  document.body.append(link);
  link.click();
  setTimeout(() => { link.remove(); URL.revokeObjectURL(link.href); }, 1000);
}
