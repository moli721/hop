// ── 编辑机器 ──
const nodeFields = ['name', 'location', 'provider', 'group_name', 'specs'];
function editNode(n) {
  ui.editing = n.id;
  $('node-dialog-title').textContent = '编辑机器 · #' + n.id;
  const form = $('node-form');
  form.reset();
  for (const name of nodeFields) form.elements[name].value = text(n[name]);
  fillPriceCombo('edit', text(n.price));
  fillExpiryCombo('edit', text(n.expires_at), n.auto_renew, n.renew_cycle);
  fillTrafficCombo('edit', n.traffic_config);
  showEditQuota(n.traffic_quota);
  pickTests('edit', key => n.tests_config[key]);
  const detected = autoSpecs(n.hardware), geo = n.geo;
  $('auto-specs').textContent = detected ? `自动规格：${detected}。留空即可沿用自动规格。` : '尚无自动规格。可留空，等待 Agent 上报。';
  const place = geo && [geo.country_code, geo.city || geo.region || geo.country].filter(Boolean).join(' · ');
  $('auto-geo').textContent = place ? `IP 自动识别：${place}。留空自动采用，也可手动填写城市覆盖。` : '尚无 IP 地理识别。可留空等待 Agent 上报，或手动填写城市。';
  // 更多设置 opens by itself when this machine already uses one of its options.
  $('edit-more').open = n.traffic_config.limit_bytes > 0 || testsOn(n.tests_config) < ALL_TEST_KEYS.length;
  fillEditForwarder(n);
  empty($('node-form-error'), '');
  open('node-dialog');
}
onSubmit('node-form', 'node-form-error', async () => {
  const form = $('node-form').elements;
  const body = {
    ...Object.fromEntries(nodeFields.map(name => [name, form[name].value.trim()])),
    price: readPriceCombo('edit'), ...readExpiryCombo('edit'), traffic_config: readTrafficCombo('edit'), tests_config: readTestsCombo('edit'),
  };
  if (!editForwarderFields.disabled) body.forwarder_config = readForwarderFields(editForwarderFields);
  if (!body.name) throw new ApiError('名称为必填项。');
  const { forwarder_warning: warning } = await api(`/api/admin/nodes/${ui.editing}/edit`, { body });
  close('node-dialog');
  setView('nodes');
  await loadNodes();
  tell(warning ? '节点资料已保存，转发配置未同步：' + warning : '节点资料已保存。', !!warning);
});

// ── 删除机器、撤销凭据，以及删除后的卸载命令 ──
function confirmNodeAction(n, action) {
  const deleting = action === 'delete', linked = deleting && n.forwarder?.linked;
  ui.revoke = n.id;
  ui.confirmAction = action;
  empty($('confirm-error'), '');
  $('confirm-title').textContent = deleting ? '确认删除机器' : '确认撤销凭据';
  $('confirm-action').textContent = deleting ? '永久删除' : '撤销凭据';
  $('confirm-text').textContent = (deleting
    ? `删除后无法恢复：「${n.name}」的监控历史、流量账本和延迟数据会被清除，前台立即不再显示。VPS 上的 Agent 需要另外卸载，下一步会给出命令。`
    : `撤销「${n.name}」的 Agent 凭据及待用注册令牌？机器资料和历史仍保留。该机器会立即停止上报，需用「重装 / 替换命令」重新接入。`)
    + (linked ? '它的转发配置也会一起移除；如果还有转发链路或订阅在用，删除会被拦下。' : '');
  $('confirm-forwarder-ssh').checked = false;
  $('confirm-forwarder-ssh-wrap').hidden = !linked || n.status !== 'online';
  open('confirm-dialog');
}
onClick('confirm-action', () => showFailureIn($('confirm-error'), async () => {
  const id = ui.revoke, action = ui.confirmAction, node = nodeById(id), body = {};
  if (action === 'delete') {
    body.confirm = true;
    if (node?.forwarder?.linked) body.force_forwarder = !($('confirm-forwarder-ssh').checked && node.status === 'online');
  }
  await api(`/api/admin/nodes/${id}/${action}`, { body });
  close('confirm-dialog');
  eraseRegistration();
  if (action === 'delete') {
    try { showUninstall(id, node?.name); } catch (err) { report(err); }
  }
  await loadNodes();
  if (action === 'revoke') tell('节点凭据已撤销。');
}));
function uninstallCommand(origin, id, mode) {
  const args = `--${mode} --node ${id} ${quote(origin)}`;
  const run = mode === 'system' ? `if [ "$(id -u)" -eq 0 ]; then sh "$tmp" ${args}; else sudo sh "$tmp" ${args}; fi` : `sh "$tmp" ${args}`;
  return `(umask 077; tmp=$(mktemp) || exit; trap 'rm -f -- "$tmp"' EXIT; curl --proto '=https' -fsS ${quote(origin + '/uninstall-agent.sh')} -o "$tmp" && ${run})`;
}
function showUninstall(id, name) {
  if (!ui.origin.startsWith('https://')) throw new ApiError('读取管理站 HTTPS 地址后可生成卸载命令。');
  $('uninstall-info').textContent = `已从后台删除 ${name ? name + ' · ' : ''}#${id}。VPS 上的程序仍需按下面的命令清理。`;
  for (const mode of ['system', 'user']) $('uninstall-' + mode).textContent = uninstallCommand(ui.origin, id, mode);
  open('uninstall-dialog');
}
for (const mode of ['system', 'user']) $('copy-uninstall-' + mode).addEventListener('click', () => copyElement($('uninstall-' + mode), $('uninstall-' + mode).textContent, '卸载命令已复制。'));

// ── 转发连接：四个表单和编辑窗口共用一组字段 ──
const enrollForwarderForm = $('enroll-forwarder-form'), forwarderAttachForm = $('forwarder-attach-form');
const enrollSSHForm = $('enroll-ssh-form'), attachSSHForm = $('forwarder-attach-ssh-form');
const editForwarderFields = $('edit-forwarder-fields');
for (const form of [enrollForwarderForm, forwarderAttachForm, enrollSSHForm, attachSSHForm, editForwarderFields]) {
  const editing = form === editForwarderFields;
  const container = editing ? form : form.querySelector('.forwarder-fields');
  container.prepend($('forwarder-fields').content.cloneNode(true));
  if (form === enrollForwarderForm || form === forwarderAttachForm) continue;
  container.querySelector('[data-host-label]').textContent = 'SSH 连接地址 *';
  container.querySelector('[data-port-label]').textContent = 'SSH 端口 *';
  const f = form.elements;
  f.host.required = f.ssh_port.required = true;
  f.host.placeholder = '公网 IP 或域名';
  f.ssh_port.defaultValue = f.ssh_port.placeholder = '22';
  container.querySelector('.forwarder-pair').before($('forwarder-auth-fields').content.cloneNode(true));
  if (editing) {
    container.querySelector('[data-auth-label]').textContent = '更新认证凭据（留空保持当前免密密钥/密码不变）';
    f.auth_type.replaceChildren(option('keep', '保持现有'), option('password', '新密码'), option('key', '新私钥'));
  }
  f.password.id = form.id + '-password';
  form.querySelector('.pw-eye').dataset.togglePw = f.password.id;
  f.auth_type.addEventListener('change', () => syncForwarderAuth(form));
  syncForwarderAuth(form);
}
// Shows the field of the chosen way to sign in and forgets what was typed before.
function syncForwarderAuth(form) {
  const f = form.elements, eye = form.querySelector('.pw-eye');
  f.password.type = 'password';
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
function fillForwarderFields(form, config = {}) {
  const f = form.elements, via = config.via_node_id, editing = form === editForwarderFields;
  if (!editing) form.reset();
  f.via_node_id.replaceChildren(option('', '直连（不使用跳板机）'),
    ...ui.forwarderNodes.filter(n => n.id !== config.forwarder_node_id).map(n => option(n.id, `${n.name} · ${n.status || '未知'}`)));
  if (via && !ui.forwarderNodes.some(n => n.id === via)) f.via_node_id.append(option(via, '当前跳板机 #' + via));
  f.via_node_id.value = via || '';
  for (const key of ['host', 'ssh_port', 'ssh_user', 'port_start', 'port_end', 'ipv6_entry']) {
    if (f[key]) f[key].value = config[key] ?? f[key].defaultValue;
  }
  f.skip_udp_probe.checked = !!config.skip_udp_probe;
  if (f.auth_type) {
    f.auth_type.value = editing ? 'keep' : 'password';
    syncForwarderAuth(form);
  }
  if (!editing && f.auth_type) empty(form.querySelector('.error-note'), '');
}
function readForwarderFields(form) {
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
function fillEditForwarder(n) {
  const f = n.forwarder, linked = !!f?.linked, available = ui.forwarderEnabled && linked && !!f.host;
  $('edit-forwarder-section').hidden = !ui.forwarderEnabled;
  $('edit-forwarder-linked-box').hidden = !available;
  $('edit-forwarder-unlinked-box').hidden = linked;
  editForwarderFields.disabled = !available;
  $('edit-forwarder-status').textContent = available
    ? `Realm ${f.realm_version || '未知'} · 端口池 ${f.port_start}–${f.port_end}`
    : linked ? '转发服务暂不可用，仍可编辑探针资料' : '尚未开启';
  editForwarderFields.dataset.authType = f?.auth_type || 'key';
  if (available) fillForwarderFields(editForwarderFields, f);
}
// The close event comes late, so a dialog can be open again by then.
const onClosed = (id, run) => $(id).addEventListener('close', () => { if (!$(id).open) run(); });
onClosed('node-dialog', () => syncForwarderAuth(editForwarderFields));
$('edit-forwarder-attach').addEventListener('click', () => {
  close('node-dialog');
  openForwarderAttach(nodeById(ui.editing));
});

// ── 给已有机器开启转发 ──
let attachWatch = 0, attachRevision = 0;
function setAttachTab(mode) {
  markPicked('attach-tab', mode, 'aria-selected');
  for (const name of ['command', 'ssh']) $('forwarder-attach-pane-' + name).hidden = name !== mode;
}
onPick('attach-tab', setAttachTab);
function showAttachBanner(state = '', title = '', detail = '') {
  const box = $('forwarder-attach-auto-box');
  box.hidden = !state;
  box.classList.toggle('is-running', state === 'running');
  box.classList.toggle('is-failed', state === 'failed');
  $('forwarder-attach-auto-title').textContent = title;
  $('forwarder-attach-auto-desc').textContent = detail;
}
// Runs after every refresh of the machine list, which is how the dialog learns that forwarding is on.
function syncOpenForwarderAttachDialog() {
  const node = $('forwarder-attach-dialog').open && nodeById(Number(forwarderAttachForm.dataset.nodeId));
  if (!node) return;
  const auto = node.forwarder?.auto_attach;
  if (node.forwarder?.linked) {
    close('forwarder-attach-dialog');
    tell(`机器「${node.name}」已开启转发，现可直接使用转发链路、代理节点与 SSH 终端。`);
  } else if (auto?.status === 'failed') showAttachBanner('failed', '自动开启转发未能完成，请使用下方单行命令或 SSH 免登激活',
    auto.detail ? `探针回报：${auto.detail}` : '目标机器环境未能自动完成转发安装，可直接复制下方命令到机器执行或切换至「SSH 免登一键激活」。');
}
function openForwarderAttach(n) {
  $('forwarder-attach-title').textContent = '开启转发 · ' + n.name;
  $('forwarder-attach-options').open = false;
  showAttachBanner();
  fillForwarderFields(forwarderAttachForm);
  fillForwarderFields(attachSSHForm, { host: n.public_ipv4 || n.public_ipv6 || '' });
  forwarderAttachForm.dataset.nodeId = String(n.id);
  setAttachTab('command');
  open('forwarder-attach-dialog');
  requestAttachCommand();
}
async function requestAttachCommand() {
  const revision = ++attachRevision, id = Number(forwarderAttachForm.dataset.nodeId);
  const active = () => revision === attachRevision && $('forwarder-attach-dialog').open;
  const button = forwarderAttachForm.querySelector('[type=submit]'), copy = $('forwarder-attach-copy'), status = $('forwarder-attach-status');
  clearTimeout(attachWatch);
  button.disabled = copy.disabled = true;
  $('forwarder-attach-command').textContent = '';
  status.textContent = nodeById(id).status === 'online' ? '正在向在线探针自动下发转发激活任务…' : '正在生成单行命令…';
  try {
    const data = await api(`/api/admin/nodes/${id}/forwarder-enroll`, { body: { forwarder_config: readForwarderFields(forwarderAttachForm), auto_agent: true } });
    if (!active()) return;
    if (!text(data.command)) throw new ApiError('转发服务未返回补装命令。');
    $('forwarder-attach-command').textContent = data.command;
    copy.disabled = false;
    if (data.auto_dispatched) {
      const [title, doing] = data.upgrading_agent ? ['⚡ 正在自动升级探针并开启转发…', '正在自动热升级探针并'] : ['⚡ 正在通过在线探针自动开启转发…', '已在后台自动'];
      showAttachBanner('running', title, `检测到该机器探针在线，${doing}安装免密 SSH 公钥与 Realm 转发内核（无需手动复制下方命令），完成后将自动接入 SSH 终端并关闭此窗口。`);
      status.textContent = '在线探针正在自动执行激活；如需手动执行也可复制上方备用命令。';
    } else {
      showAttachBanner();
      status.textContent = '等待执行命令。开启转发后将自动关闭此窗口。';
    }
    const deadline = (timestamp(data.forwarder_ticket?.expires_at) || Date.now() / 1000 + 900) * 1000;
    const watch = () => { attachWatch = setTimeout(poll, data.auto_dispatched ? 1500 : 3000); };
    const poll = async () => {
      if (!active()) return;
      if (Date.now() >= deadline) {
        showAttachBanner();
        status.textContent = '命令已过期，请展开下方配置刷新命令。';
        copy.disabled = true;
        return;
      }
      try { await loadNodes(); } catch (err) {
        if (active() && !err.silent) status.textContent = '暂时无法确认转发状态，正在重试…';
      }
      if (active()) watch();
    };
    watch();
  } catch (err) {
    if (active() && !err.silent) {
      showAttachBanner();
      status.textContent = err.message;
      $('forwarder-attach-options').open = true;
    }
  } finally {
    if (active()) button.disabled = false;
  }
}
forwarderAttachForm.addEventListener('submit', e => {
  e.preventDefault();
  requestAttachCommand();
});
onClosed('forwarder-attach-dialog', () => {
  clearTimeout(attachWatch);
  attachRevision++;
  showAttachBanner();
  $('forwarder-attach-command').textContent = '';
  delete forwarderAttachForm.dataset.nodeId;
  syncForwarderAuth(attachSSHForm);
});
onCopy('forwarder-attach-copy', 'forwarder-attach-command', '补装命令已复制。');

for (const form of [enrollSSHForm, attachSSHForm]) {
  const attach = form === attachSSHForm, dialog = form.closest('dialog');
  const button = form.querySelector('[type=submit]'), error = form.querySelector('.error-note'), label = button.textContent;
  form.addEventListener('submit', e => {
    e.preventDefault();
    busy(button, async () => {
      // Ticket generation can finish during deployment. Only closing the dialog ends this interaction.
      let closed = false;
      const markClosed = () => { closed = true; };
      dialog.addEventListener('close', markClosed, { once: true });
      try {
        empty(error, '');
        button.textContent = '正在连接并部署…';
        const f = form.elements;
        const body = attach ? { node_id: Number(forwarderAttachForm.dataset.nodeId) }
          : { name: f.namedItem('name').value.trim(), group_name: f.group_name.value.trim(), auto_publish: f.auto_publish.checked };
        body.forwarder_config = readForwarderFields(form);
        const data = await api('/api/admin/nodes/ssh-deploy', { body });
        if (!closed && dialog.open) dialog.close();
        await loadNodes();
        tell(data.forwarder_warning || (attach ? '已开启转发。' : data.node_id ? '机器部署完成，已绑定转发。' : '已创建转发机器，等待探针注册。'), !!data.forwarder_warning);
      } catch (err) {
        if (err.silent || closed || !dialog.open) throw err;
        empty(error, err.message);
      } finally {
        dialog.removeEventListener('close', markClosed);
        button.textContent = label;
      }
    });
  });
}

// ── 新增与重装：生成单行命令，等机器上线 ──
let enrollmentExpiry = 0, enrollmentWatch = 0, enrollPresetTimer = 0, enrollTab = 'new';
const freshEnrollment = () => ({
  combined: false, existing: new Set(), onlineReady: false,
  activeToken: '', activeExpiresAt: 0, presetDirty: false, presetSyncing: null,
});
const enrollState = { revision: 0, ...freshEnrollment() };
function eraseRegistration() {
  for (const timer of [enrollmentExpiry, enrollmentWatch, enrollPresetTimer]) clearTimeout(timer);
  Object.assign(enrollState, freshEnrollment(), { revision: enrollState.revision + 1 });
  empty($('enroll-preset-summary'), '');
  $('enroll-preset-summary').classList.remove('is-pending');
  $('enroll-token').value = '';
  for (const id of ['install-command', 'enroll-warning', 'reinstall-command', 'reinstall-warning', 'legacy-command']) $(id).textContent = '';
  $('legacy-token').hidden = $('reinstall-result').hidden = true;
  $('enroll-feedback').textContent = '在目标 Linux VPS 执行上方单行命令，完成后将自动归组并上线监控。';
  $('copy-command').disabled = true;
  $('enroll-live-dot').classList.remove('is-done', 'is-idle');
  $('refresh-enrollment').textContent = '已执行命令，刷新列表';
}
function setEnrollTab(mode) {
  enrollTab = mode;
  markPicked('enroll-tab', mode, 'aria-selected');
  for (const name of ['new', 'ssh', 'reinstall']) $('enroll-pane-' + name).hidden = name !== mode;
  // The tab bar only appears when there is a second way in (SSH, with forwarding on); 重装 opens from a machine row on its own.
  $('enroll-tabs').hidden = !ui.forwarderEnabled || mode === 'reinstall';
  $('enroll-forwarder-box').hidden = !ui.forwarderEnabled;
  $('enroll-title').textContent = { new: '一键添加机器', ssh: 'SSH 免登直连部署', reinstall: '重装 / 替换现有机器' }[mode];
  $('refresh-enrollment').hidden = mode === 'ssh';
  $('refresh-enrollment').textContent = mode === 'new' && enrollState.onlineReady ? '完成，查看节点清单 →' : '已执行命令，刷新列表';
  if (mode === 'new' && enrollState.presetDirty) scheduleEnrollPresetSync();
}
function applyEnrollDetected(added) {
  const { name, published } = added, group = text(added.group_name), online = enrollState.onlineReady = !!added.last_seen;
  $('enroll-feedback').textContent = online
    ? `节点「${name}」已上线${group && ` · 分组「${group}」`}${published ? ' · 已自动发布至前台监控' : ''}！`
    : `已检测到节点「${name}」完成注册，正在等待首次心跳并自动归组上线（约 5～15 秒）…`;
  $('enroll-live-dot').classList.remove('is-idle');
  $('enroll-live-dot').classList.toggle('is-done', online);
  $('refresh-enrollment').textContent = online ? '完成，查看节点清单 →' : '等待心跳中 · 刷新列表';
  return online;
}
const enrolledNode = () => ui.nodes.find(n => !enrollState.existing.has(n.id));
function watchEnrollment(deadline) {
  const { revision } = enrollState;
  const active = () => revision === enrollState.revision && $('enroll-dialog').open && ui.authenticated && Date.now() < deadline;
  const watch = async () => {
    if (!active()) return;
    let delay = 3000;
    try {
      await loadNodes();
      const added = active() && enrollTab === 'new' && enrolledNode();
      if (added) {
        if (applyEnrollDetected(added)) return;
        delay = 2000;
      }
    } catch { /* 底部刷新按钮也可手动检查 */ }
    if (active()) enrollmentWatch = setTimeout(watch, delay);
  };
  enrollmentWatch = setTimeout(watch, 3000);
}
const forwarderPresetSummary = f => f ? [
  f.host && `入口 ${f.host}`,
  (f.port_start !== 10000 || f.port_end !== 65535) && `NAT 端口池 ${f.port_start}–${f.port_end}`,
  f.ssh_port && `SSH ${f.ssh_port}`,
  f.ssh_user !== 'root' && `用户 ${f.ssh_user}`,
  f.via_node_id && `跳板机 #${f.via_node_id}`,
  f.skip_udp_probe && '跳过 UDP 检测',
].filter(Boolean) : [];
function enrollPresetSummary(p) {
  const { expires_at: expires, traffic_config: traffic, tests_config: tests } = p, months = renewCycles[p.renew_cycle]?.[0] || inferPriceMonths(p.price) || 1;
  return [
    ...forwarderPresetSummary(p.forwarder_config),
    p.name && `名称 ${p.name}`,
    p.provider && `商家 ${p.provider}`,
    p.group_name && `分组 ${p.group_name}`,
    p.price && `价格 ${p.price}`,
    expires && `到期 ${expires === 'permanent' ? '长期/永久' : expires}${p.auto_renew ? `（自动续费·${renewLabel(months)}）` : ''}`,
    !p.auto_publish && '接入后手动发布',
    traffic && `限流 ${fmtQuotaBytes(traffic.limit_bytes)}（${TRAFFIC_MODE_SHORT[traffic.mode]}${traffic.set_used_bytes ? ` · 已用 ${fmtQuotaBytes(traffic.set_used_bytes)}` : ''}）`,
    tests && (testsOn(tests) ? `单机探针 ${testsOn(tests)}/${ALL_TEST_KEYS.length} 项` : '仅保持在线（零单机探针）'),
  ].filter(Boolean);
}
function renderEnrollPresetSummary(pending = false) {
  const parts = enrollPresetSummary(readEnrollPreset());
  empty($('enroll-preset-summary'), parts.length ? (pending ? '正在将预置资料同步到当前命令：' : '✓ 已绑定到当前命令（无需换令牌）：') + parts.join(' · ') : '');
  $('enroll-preset-summary').classList.toggle('is-pending', pending && parts.length > 0);
}
function showPresetError(err) {
  if (err.silent) return;
  empty($('enroll-preset-summary'), '预置资料尚未同步。' + err.message);
  $('enroll-preset-summary').classList.add('is-pending');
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
      if (!enrollState.combined && forwarderPresetSummary(preset.forwarder_config).length) {
        throw new ApiError('当前仅有探针命令，请在转发服务恢复后重新生成。');
      }
      const r = await api('/api/admin/enrollments/preset', { body: { token, ...preset } });
      if (token !== enrollState.activeToken) return false;
      if (r.forwarder_warning) throw new ApiError(r.forwarder_warning);
    } while (enrollState.presetDirty);
    clearTimeout(enrollPresetTimer);
    renderEnrollPresetSummary();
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
  let traffic = null;
  try { traffic = readTrafficCombo('preset'); } catch { /* 数字没填完时先不带流量限额 */ }
  const tests = readTestsCombo('preset');
  return {
    ...(ui.forwarderEnabled ? { forwarder_config: readForwarderFields(enrollForwarderForm) } : {}),
    name: val('preset-name'), provider: val('preset-provider'), group_name: val('preset-group'),
    price: readPriceCombo('preset'), ...readExpiryCombo('preset'), auto_publish: $('preset-auto-publish').checked,
    traffic_config: traffic?.limit_bytes ? traffic : null,
    tests_config: testsOn(tests) < ALL_TEST_KEYS.length ? tests : null
  };
}
const installCommand = (origin, token, reinstall) => `curl -fsSL ${origin}/enroll.sh | sh -s -- ${origin} ${token}${reinstall ? ' --reinstall' : ''}`;
// Without a machine this enrols a new one, otherwise it reinstalls the agent of that machine.
async function enrollment(n = null) {
  if (n && !$('enroll-dialog').open) resetEnrollForms();
  if (!n && ui.forwarderEnabled && !enrollForwarderForm.checkValidity()) {
    $('enroll-forwarder-box').open = true;
    enrollForwarderForm.reportValidity();
    throw new ApiError('请检查转发连接与端口池。');
  }
  const payload = n ? {} : readEnrollPreset();
  const revision = ++enrollState.revision;
  const r = await api(n ? `/api/admin/nodes/${n.id}/enrollment` : '/api/admin/enrollments', { body: payload });
  if (revision !== enrollState.revision) return;
  const origin = safeOrigin(r.public_url);
  if (!origin || !/^[A-Za-z0-9_-]{43}$/.test(r.token)) throw new ApiError('注册信息无效；管理站地址配置异常。');
  const at = Math.min(timestamp(r.expires_at), timestamp(r.forwarder_ticket?.expires_at) || Infinity) * 1000;
  if (at <= Date.now()) throw new ApiError('接入令牌已过期，请重新生成。');
  const dirty = enrollState.presetDirty, command = r.combined_command || installCommand(origin, r.token, !!n);
  const once = `命令仅可使用一次，有效期至 ${time(at)}。`;
  eraseRegistration();
  if (n) {
    setEnrollTab('reinstall');
    $('enroll-title').textContent = `重装「${n.name}」`;
    $('enroll-node-select').value = n.id;
    $('generate-enrollment').disabled = $('copy-reinstall').disabled = false;
    $('reinstall-command').textContent = command;
    $('reinstall-warning').textContent = once + (r.forwarder_warning ? '这次只重装探针：' + r.forwarder_warning : '在原 VPS 执行后，资料、分组和历史数据都会保留。');
    $('reinstall-result').hidden = $('legacy-token').hidden = false;
    $('enroll-token').value = r.token;
    $('legacy-command').textContent = ['umask 077', 'mkdir -p "$HOME/.hop"', `cd "$HOME/.hop" && curl -fsS ${quote(origin + '/agent.py')} -o agent.py &&`, `  python3 agent.py enroll --url ${quote(origin)} --state agent.json &&`, '  python3 agent.py run --state agent.json --once'].join('\n');
    n.enrollment_expires = r.expires_at;
    renderNodes();
  } else {
    Object.assign(enrollState, { activeToken: r.token, activeExpiresAt: at, combined: !!r.combined_command, presetDirty: dirty, existing: new Set(ui.nodes.map(item => item.id)) });
    setEnrollTab(enrollTab);
    $('install-command').textContent = command;
    if (!dirty) renderEnrollPresetSummary();
    $('enroll-feedback').textContent = '等待 VPS 执行上方单行命令，注册并收到首次心跳后将自动上线监控…';
    $('enroll-warning').textContent = once + (r.forwarder_warning ? '当前仅签发探针命令：' + r.forwarder_warning : '');
    $('copy-command').disabled = false;
    watchEnrollment(Math.min(at, Date.now() + 900000));
  }
  open('enroll-dialog');
  enrollmentExpiry = setTimeout(() => {
    if (n) {
      $('copy-reinstall').disabled = true;
      $('reinstall-warning').textContent = '命令已过期，请点「生成重装命令」重新生成。';
      return;
    }
    $('copy-command').disabled = true;
    $('enroll-live-dot').classList.add('is-idle');
    $('enroll-feedback').textContent = '命令已过期，请点「重新生成」获取新命令。';
    $('enroll-warning').textContent = '';
  }, Math.min(at - Date.now(), 900000));
}
function resetEnrollForms() {
  for (const id of ['preset-name', 'preset-provider', 'preset-group']) $(id).value = '';
  fillPriceCombo('preset', '');
  fillExpiryCombo('preset');
  fillTrafficCombo('preset');
  pickTests('preset', testsPresets.all);
  $('preset-auto-publish').checked = true;
  $('enroll-preset-box').open = $('enroll-forwarder-box').open = false;
  eraseRegistration();
  fillForwarderFields(enrollForwarderForm);
  fillForwarderFields(enrollSSHForm);
}
async function generateNewCommand() {
  eraseRegistration();
  $('regen-enrollment').disabled = true;
  $('enroll-feedback').textContent = '正在生成接入命令…';
  try {
    await enrollment();
  } catch (err) {
    if (!err.silent) $('enroll-feedback').textContent = err.message;
  } finally {
    $('regen-enrollment').disabled = false;
  }
}
onClick('new-node', () => {
  resetEnrollForms();
  setEnrollTab('new');
  open('enroll-dialog');
  return generateNewCommand();
});
$('regen-enrollment').addEventListener('click', generateNewCommand);
onPick('enroll-tab', mode => {
  setEnrollTab(mode);
  if (mode === 'new' && !$('install-command').textContent && !$('regen-enrollment').disabled) generateNewCommand();
});
for (const box of [enrollForwarderForm, $('enroll-preset-box')]) {
  for (const type of ['input', 'change']) box.addEventListener(type, scheduleEnrollPresetSync);
}
// The quick buttons fill the fields without an input event.
$('enroll-preset-box').addEventListener('click', e => {
  if (e.target.closest('[data-expiry-bump], [data-tests-preset]')) queueMicrotask(scheduleEnrollPresetSync);
});
enrollForwarderForm.addEventListener('submit', e => {
  e.preventDefault();
  syncEnrollPreset(true).catch(showPresetError);
});
$('enroll-nat-preset').addEventListener('click', () => {
  enrollForwarderForm.elements.skip_udp_probe.checked = true;
  pickTests('preset', testsPresets.nat);
  scheduleEnrollPresetSync();
});
onClick('apply-preset', () => syncEnrollPreset(true));
onClick('refresh-enrollment', async () => {
  const leave = message => { close('enroll-dialog'); setView('nodes'); tell(message); };
  const isDone = enrollTab === 'new' && enrollState.onlineReady;
  await loadNodes();
  if (!$('enroll-dialog').open) return;
  if (isDone) return leave('节点清单已更新。');
  if (enrollTab === 'reinstall') return leave('已刷新节点清单。');
  const added = enrolledNode();
  if (!added) $('enroll-feedback').textContent = `暂未检测到新机器注册（当前共 ${ui.nodes.length} 台），请确认已在 VPS 执行上方命令，页面仍在自动检测中…`;
  else if (applyEnrollDetected(added)) leave(`节点「${added.name}」已上线${text(added.group_name) && `（分组：${added.group_name}）`}${added.published ? '，已自动发布到前台监控' : ''}！`);
  else tell(`已检测到「${added.name}」注册成功，正在等待首次心跳（约 5～15 秒）…`);
});
onClosed('enroll-dialog', () => {
  eraseRegistration();
  syncForwarderAuth(enrollSSHForm);
  schedulePendingRefresh();
});
$('copy-token').addEventListener('click', () => copyElement($('enroll-token'), $('enroll-token').value, '令牌已复制。'));
$('copy-command').addEventListener('click', async () => {
  const btn = $('copy-command');
  try {
    if (enrollState.presetSyncing && !(await enrollState.presetSyncing)) return;
    if (enrollState.presetDirty && !(await syncEnrollPreset())) return;
  } catch (err) {
    report(err);
    return;
  }
  if (!$('enroll-dialog').open || enrollTab !== 'new' || btn.disabled) return;
  await copyElement($('install-command'), $('install-command').textContent, '一键接入命令已复制。');
  flashCopied(btn);
});
onCopy('copy-reinstall', 'reinstall-command', '重装命令已复制。');

// ── 心跳详情 ──
const percent = value => Number.isFinite(value) && `${value.toFixed(1)}%`;
function sampleUsage(m) {
  const ofTotal = (used, total) => Number.isFinite(used) && total > 0 ? `${(used / 2**30).toFixed(1)} / ${(total / 2**30).toFixed(1)} GiB` : '—';
  const steal = percent(m?.cpu_steal_percent), wait = percent(m?.cpu_iowait_percent), extra = [steal && 'steal ' + steal, wait && 'iowait ' + wait].filter(Boolean).join(' / ');
  return [(percent(m?.cpu_percent) || '—') + (extra && ` (${extra})`), ofTotal(m?.memory_used_bytes, m?.memory_total_bytes), ofTotal(m?.root_disk_used_bytes, m?.root_disk_total_bytes)].join(' · ');
}
const sampleNetwork = m => [m?.rx_bytes_per_second, m?.tx_bytes_per_second].map(v => Number.isFinite(v) ? `${(v / 1024).toFixed(1)} KiB/s` : '—').join(' / ');
const probeLabel = p => p?.status === 'ok' ? `${p.rtt_ms.toFixed(1)} ms` : p?.status === 'failed' ? '连接失败' : '未采集';
async function openHeartbeatHistory(n) {
  const run = ++ui.historyRun, probe = n.management_probe;
  $('history-title').textContent = `${n.name} · 心跳详情`;
  $('history-info').textContent = `最近上报 ${time(n.last_seen)} · 当前运行时长 ${duration(n.uptime_seconds)} · IPv6 ${ipv6(n.ipv6_configured)}`;
  $('history-metrics').textContent = n.metrics ? `CPU / 内存 / 根磁盘：${sampleUsage(n.metrics)}；接收 / 发送：${sampleNetwork(n.metrics)}。采集于 ${time(n.metrics_at)}${n.status === 'online' ? '' : '（最后读数）'}` : '资源指标未采集。';
  $('history-probe').textContent = probe ? `VPS → 管理站（TCP）：IPv4 ${probeLabel(probe.ipv4)} · IPv6 ${probeLabel(probe.ipv6)} · ${time(n.management_probe_at)}` : 'VPS → 管理站（TCP）：未采集。';
  $('history-body').replaceChildren();
  $('history-status').textContent = '正在读取心跳…';
  open('history-dialog');
  try {
    const { samples } = await api(`/api/admin/nodes/${n.id}/history`);
    if (run !== ui.historyRun) return;
    $('history-body').replaceChildren(...listIn(samples, '心跳历史').map(s => row(time(s.seen_at), duration(s.uptime_seconds), ipv6(s.ipv6_configured), sampleUsage(s.metrics), sampleNetwork(s.metrics))));
    $('history-status').textContent = samples.length ? `${samples.length} 条` : '这台机器还没有上报心跳，Agent 接入后几秒内出现。';
  } catch (err) {
    if (run === ui.historyRun && !err.silent) $('history-status').textContent = err.message;
  }
}
onClosed('history-dialog', () => { ui.historyRun++; });

// ── 登录、退出与刷新 ──
onSubmit('login-form', 'login-error', async () => {
  const username = val('login-username') || refuse('login-username', '请输入管理员账号。');
  const password = $('login-password').value || refuse('login-password', '请输入登录密码。');
  try {
    const data = await api('/api/admin/session', { body: { username, password }, login: true });
    ui.account = data.account;
    setForwarderEnabled(data.forwarder_enabled);
    showApp();
    await Promise.all([loadNodes(), loadOverview(true), loadLatencyTargets().catch(() => {})]);
  } finally {
    $('login-password').value = '';
    $('login-password').focus();
  }
});
$('open-forgot-dialog').addEventListener('click', () => open('forgot-dialog'));
$('copy-forgot-cmd').addEventListener('click', () => copyElement($('forgot-cmd-text'), $('forgot-cmd-text').textContent, '重置密码命令已复制。'));
$('side-user-card').addEventListener('click', () => setView('account', true));
onClick('logout', async () => {
  await api('/api/admin/session/logout', { body: {} });
  window.location.assign('/');
});
const viewLoaders = {
  overview: () => Promise.all([loadNodes(), loadOverview()]), latency: () => loadLatencyTargets(), targets: () => loadTargets(),
  block: () => Promise.all([loadNodes(), loadBlockOverview()]), audit: () => loadAuditView(), system: () => loadSystemView(), account: () => loadAccount(),
};
onClick('refresh', async () => {
  await (viewLoaders[ui.view] || loadNodes)();
  tell('已刷新。');
});
$('ov-traffic-expand').addEventListener('click', () => openTrafficLedger('all'));
$('ledger-node-search').addEventListener('input', e => {
  ui.ledgerQuery = e.target.value;
  renderTrafficLedger();
});
