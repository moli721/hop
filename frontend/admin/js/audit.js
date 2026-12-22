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
  return Promise.all([loadAudit(), ...(ui.forwarderEnabled ? [loadForwarderAudit()] : [])]);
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
