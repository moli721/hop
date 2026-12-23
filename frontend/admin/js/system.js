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
  if (ui.forwardingEnabled) await loadForwardingAlerts(showForwardingChannel);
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

const forwardingAlertFields = Object.fromEntries(['route_down', 'quota', 'expiry', 'node_offline', 'daily'].map(key => [key, 'forwarding-alert-' + key]));
$('forwarding-alert-daily-hour').append(...Array.from({ length: 24 }, (_, hour) => option(hour, String(hour).padStart(2, '0') + ':00')));

const selectedForwardingExclusions = () => [...$('forwarding-alert-excluded').querySelectorAll('input:checked')].map(input => Number(input.value));
function updateForwardingExclusionCount() {
  $('forwarding-alert-exclusion-count').textContent = `免打扰机器 · 已选 ${selectedForwardingExclusions().length} 台`;
}
$('forwarding-alert-excluded').addEventListener('change', updateForwardingExclusionCount);
// The inventory and notification settings can arrive in either order.
function renderForwardingExclusions(ids = selectedForwardingExclusions()) {
  const picked = ids.map(id => nodeById(id) || { id, name: '机器 #' + id });
  const names = new Map([...ui.nodes.filter(n => n.forwarding), ...picked].map(n => [n.id, n.name]));
  $('forwarding-alert-excluded').replaceChildren(...[...names].map(([id, name]) =>
    h('label.blk-sw', h('input', { type: 'checkbox', value: id, checked: ids.includes(id) }), h('span', name))));
  if (!names.size) $('forwarding-alert-excluded').append(h('span.muted', '暂无可选转发机器。'));
  updateForwardingExclusionCount();
}
function showForwardingChannel({ telegram_ready: ready }) {
  $('forwarding-alert-status').textContent = ready ? '用上面同一个 Telegram 机器人发送' : '先在上面填好并启用 Telegram，转发通知才能发出去';
  $('forwarding-alert-test-btn').disabled = !ready;
}
function renderForwardingAlerts(data) {
  const { events, daily_hour, excluded_nodes, telegram_control } = ui.forwardingAlertSettings = data.settings;
  ui.shownSettings.add('forwarding-alerts');
  fillFields(forwardingAlertFields, events);
  $('forwarding-alert-daily-hour').value = daily_hour;
  $('forwarding-alert-telegram-control').checked = telegram_control;
  renderForwardingExclusions(excluded_nodes.node_offline);
  $('forwarding-alert-save-btn').disabled = $('forwarding-alert-settings').hidden = false;
  showForwardingChannel(data);
}
async function loadForwardingAlerts(render = renderForwardingAlerts) {
  try { render(await api('/api/admin/forwarding-alerts')); }
  catch (err) { if (!err.silent) $('forwarding-alert-status').textContent = '转发通知暂时读取不到，请稍后刷新重试。'; }
}
onClick('forwarding-alert-save-btn', async () => {
  needSettings('forwarding-alerts');
  renderForwardingAlerts(await api('/api/admin/forwarding-alerts', { body: {
    events: readFields(forwardingAlertFields),
    daily_hour: Number($('forwarding-alert-daily-hour').value),
    excluded_nodes: { ...ui.forwardingAlertSettings.excluded_nodes, node_offline: selectedForwardingExclusions() },
    telegram_control: $('forwarding-alert-telegram-control').checked,
  } }));
  tell('转发通知已保存。');
});
onClick('forwarding-alert-test-btn', async () => {
  await api('/api/admin/forwarding-alerts/test', { body: {} });
  tell('转发测试通知已发送。');
});

const forwardingAuditActions = new Map([
  ['route.create', '创建链路'], ['route.update', '更新链路'], ['route.delete', '删除链路'], ['route.apply', '下发链路'], ['route.verify', '检查链路'],
  ['route.start', '启动链路'], ['route.stop', '停止链路'], ['route.orphan_removed', '清理残留链路'], ['routes.reorder', '调整链路顺序'],
  ['singbox.create', '创建节点'], ['singbox.update', '更新节点'], ['singbox.delete', '删除节点'], ['singbox.set_enabled', '启停节点'],
  ['singbox.port', '更换节点端口'], ['singbox.expiry_set', '修改节点到期时间'], ['singbox.top_up', '增加节点流量'],
  ['singbox.reduce_quota', '减少节点流量'], ['singbox.reset_usage', '清零节点用量'], ['singbox.export', '查看节点配置'],
  ['singbox.scan', '扫描已有节点'], ['singbox.adopt', '接管已有节点'],
  ['subscription.create', '创建订阅'], ['subscription.update', '更新订阅'], ['subscription.delete', '删除订阅'], ['subscription.link_view', '查看订阅链接'],
  ['node.create', '开启机器转发'], ['node.update', '更新转发连接资料'], ['node.delete', '移除机器转发'], ['node.probe', '探测机器'],
  ['node.install_realm', '安装转发程序'], ['node.install_agent', '安装流量审计程序'], ['node.remove_agent', '卸载流量审计程序'],
  ['node.stale_keys_removed', '清理过期登录公钥'],
  ['enroll.ticket', '生成开启转发命令'], ['enroll.complete', '机器转发已开启'], ['enroll.reinstall_complete', '机器转发已重装'],
  ['console.open', '打开 SSH 终端'], ['console.close', '关闭 SSH 终端'],
  ['console.command_create', '保存常用命令'], ['console.command_delete', '删除常用命令'],
  ['alerts.settings', '保存转发通知'], ['alerts.daily_sent', '发送每日汇总'],
]);
const forwardingAuditCategories = {
  route: 'route', routes: 'route', singbox: 'node', subscription: 'subscription', node: 'machine', enroll: 'machine', console: 'console', alerts: 'alerts',
};
function renderForwardingAudit() {
  if (!ui.forwardingAuditEntries) return;
  const query = val('forwarding-audit-search').toLowerCase(), category = $('forwarding-audit-cat').value;
  const rows = [];
  for (const { action, target, detail, actor, ip, ts } of ui.forwardingAuditEntries) {
    const failed = action.endsWith('_failed'), label = forwardingAuditActions.get(action) || action;
    if (category === 'failed' ? !failed : category !== 'all' && category !== forwardingAuditCategories[action.split('.')[0]]) continue;
    if (query && ![label, action, target, detail, actor, ip].join(' ').toLowerCase().includes(query)) continue;
    rows.push(row(h('td.audit-time-cell', time(ts)),
      h('td', h('span.audit-act-pill' + (failed ? '.is-warn' : ''), { title: action }, failed && !label.endsWith('失败') ? label + ' · 失败' : label)),
      h('td.audit-target-cell', target || '—'), h('td.audit-detail-cell', detail || '—'), actor || '—', ip || '—'));
  }
  $('forwarding-audit-rows').replaceChildren(...rows);
  $('forwarding-audit-caption').textContent = `显示 ${rows.length} / ${ui.forwardingAuditEntries.length} 条记录`;
  empty($('forwarding-audit-empty'), rows.length ? '' : ui.forwardingAuditEntries.length ? '没有匹配的转发记录。' : '暂无转发审计记录。');
}
async function loadForwardingAudit() {
  const run = ++ui.forwardingAuditRun;
  ui.forwardingAuditEntries = null;
  $('forwarding-audit-caption').textContent = '正在读取转发记录…';
  $('forwarding-audit-rows').replaceChildren();
  empty($('forwarding-audit-empty'), '');
  try {
    const { entries } = await api('/api/admin/forwarding-audit');
    if (run !== ui.forwardingAuditRun) return;
    ui.forwardingAuditEntries = entries.slice(0, 200);
    renderForwardingAudit();
  } catch (err) {
    if (run !== ui.forwardingAuditRun || err.silent) return;
    $('forwarding-audit-caption').textContent = '转发记录暂不可用，请稍后点「刷新」重试。';
  }
}
$('forwarding-audit-search').addEventListener('input', renderForwardingAudit);
$('forwarding-audit-cat').addEventListener('change', renderForwardingAudit);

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
    ui.forwardingEnabled && loadForwardingAlerts(),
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
