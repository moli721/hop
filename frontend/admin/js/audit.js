// ── 操作日志 ───────────────────────────────────────────────
const auditSecurity = new Set([
  'login', 'login_failed', 'logout', 'admin_init', 'admin_profile_update',
  'admin_password_change', 'admin_password_reset', 'admin_password_reset_cli', 'admin_sessions_revoke',
  'mcp_token_create', 'mcp_token_update', 'mcp_token_revoke', 'mcp_auth_failed', 'mcp_ssh_exec', 'mcp_ssh_blocked'
]);
const auditSystem = new Set([
  'alert_config_save', 'backup_config_save', 'backup_create', 'backup_delete',
  'backup_export_db', 'backup_export_config', 'mcp_tool_write'
]);
const auditWarn = new Set([
  'login_failed', 'delete', 'revoke', 'target_delete', 'backup_delete', 'unpublish', 'batch_unpublish',
  'mcp_token_revoke', 'mcp_auth_failed', 'mcp_ssh_blocked'
]);
const auditGood = new Set([
  'login', 'create', 'publish', 'batch_publish', 'agent_enrolled', 'enroll', 'auto_renew', 'backup_create', 'mcp_token_create'
]);
const auditProbe = /^(target|scheduled|task|report)_|_(trigger|config_save)$|^(node_custom_targets|node_overview_latency|node_tests_save|cn_latency_display_save)$/;
const auditCategoryOf = action => auditSecurity.has(action) ? 'security' : auditSystem.has(action) ? 'system' : auditProbe.test(action) ? 'probe' : 'node';
const auditToneOf = action => auditWarn.has(action) ? 'warn' : auditGood.has(action) ? 'good' : 'neutral';

function renderAudit() {
  const query = val('audit-search').toLowerCase(), category = $('audit-category-filter').value, total = ui.auditEvents.length;
  const rows = [];
  for (const { action, node_id, target_name, detail, at } of ui.auditEvents) {
    if (category !== 'all' && auditCategoryOf(action) !== category) continue;
    const label = actionNames.get(action) || action, live = node_id && nodeById(node_id);
    const name = live ? live.name : target_name, gone = node_id && !live;
    const target = [name, node_id && '#' + node_id].filter(Boolean).join(' · ') || '—';
    if (query && !`${label} ${action} ${target} ${detail}`.toLowerCase().includes(query)) continue;
    rows.push(row(h('td.audit-time-cell', time(at)), h('td', h('span.audit-act-pill.is-' + auditToneOf(action), label)),
      h('td.audit-target-cell', h('span.audit-target-name' + (gone ? '.is-deleted' : ''), target),
        node_id && action === 'delete' && [
          gone && [' ', h('span.audit-del-tag', '已删除')], ' ',
          h('button.btn.small', { click: () => { try { showUninstall(node_id, name, ui.forwardingEnabled); } catch (err) { report(err); } } }, '卸载命令'),
        ].flat()),
      h('td.audit-detail-cell' + (detail ? '' : '.is-empty'), detail || '—')));
  }
  $('audit-rows').replaceChildren(...rows);
  $('audit-caption').textContent = query || category !== 'all' ? `显示 ${rows.length} / ${total} 条记录` : `${total} 条记录`;
  empty($('audit-empty'), rows.length ? '' : total ? '没有匹配的记录。清空搜索词或把分类改回「全部分类」。' : '还没有操作记录。');
}
function loadAuditView() {
  return Promise.all([loadAudit(), ui.forwardingEnabled && loadForwardingAudit()]);
}
async function loadAudit() {
  const run = ++ui.auditRun;
  $('audit-caption').textContent = '正在读取记录…';
  $('audit-rows').replaceChildren();
  empty($('audit-empty'), '');
  try {
    const { events } = await api('/api/admin/audit');
    if (run !== ui.auditRun) return;
    ui.auditEvents = listIn(events, '操作日志').sort((a, b) => b.at - a.at);
    renderAudit();
  } catch (err) {
    if (run === ui.auditRun && !err.silent) $('audit-caption').textContent = '记录没有读取成功，请点「刷新」重试。';
    throw err;
  }
}
$('audit-search').addEventListener('input', renderAudit);
$('audit-category-filter').addEventListener('change', renderAudit);
