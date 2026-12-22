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
  fillEditForwarder(n);
  empty($('node-form-error'), ''); open('node-dialog');
}
function confirmNodeAction(n, action) {
  ui.revoke = n.id; ui.confirmAction = action; empty($('confirm-error'), '');
  const deleting = action === 'delete';
  const linked = !!(deleting && n.forwarder?.linked);
  const canRemoteClean = linked && n.status === 'online';
  $('confirm-title').textContent = deleting ? '确认删除机器' : '确认撤销凭据';
  $('confirm-action').textContent = deleting ? '永久删除' : '撤销凭据';
  $('confirm-text').textContent = deleting
    ? `删除后无法恢复：「${n.name}」的监控历史、流量账本和延迟数据会被清除，前台立即不再显示。VPS 上的 Agent 需要另外卸载，下一步会给出命令。`
    : `撤销「${n.name}」的 Agent 凭据及待用注册令牌？机器资料和历史仍保留。该机器会立即停止上报，需用「重装 / 替换命令」重新接入。`;
  if (linked) $('confirm-text').textContent += '它的转发配置也会一起移除；如果还有转发链路或订阅在用，删除会被拦下。';
  const sshWrap = $('confirm-forwarder-ssh-wrap'), sshBox = $('confirm-forwarder-ssh');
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
function syncForwarderAuth(form) {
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
function fillForwarderFields(form, config = {}) {
  if (form !== editForwarderFields) form.reset();
  const f = form.elements;
  const via = config.via_node_id;
  f.via_node_id.replaceChildren(option('', '直连（不使用跳板机）'),
    ...ui.forwarderNodes.filter(n => n.id !== config.forwarder_node_id).map(n => option(n.id, `${n.name} · ${n.status || '未知'}`)));
  if (via && !ui.forwarderNodes.some(n => n.id === via)) f.via_node_id.append(option(via, '当前跳板机 #' + via));
  f.via_node_id.value = via || '';
  for (const key of ['host', 'ssh_port', 'ssh_user', 'port_start', 'port_end', 'ipv6_entry']) {
    if (f[key]) f[key].value = config[key] ?? f[key].defaultValue;
  }
  f.skip_udp_probe.checked = !!config.skip_udp_probe;
  if (f.auth_type) {
    f.auth_type.value = form === editForwarderFields ? 'keep' : 'password';
    syncForwarderAuth(form);
  }
  const error = form.querySelector('.error-note');
  if (error) empty(error, '');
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
  const f = n.forwarder;
  const linked = !!f?.linked, available = ui.forwarderEnabled && linked && !!f.host;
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
$('node-dialog').addEventListener('close', () => {
  if (!$('node-dialog').open) syncForwarderAuth(editForwarderFields);
});
$('edit-forwarder-attach').addEventListener('click', () => {
  const n = nodeById(ui.editing);
  if (!n || n.forwarder?.linked) return;
  close('node-dialog');
  openForwarderAttach(n);
});

let attachWatch = 0, attachRevision = 0;
function setAttachTab(mode) {
  for (const tab of document.querySelectorAll('[data-attach-tab]')) {
    const on = tab.dataset.attachTab === mode;
    tab.classList.toggle('on', on);
    tab.setAttribute('aria-selected', String(on));
    $('forwarder-attach-pane-' + tab.dataset.attachTab).hidden = !on;
  }
}
for (const tab of document.querySelectorAll('[data-attach-tab]')) {
  tab.addEventListener('click', () => setAttachTab(tab.dataset.attachTab));
}
function updateForwarderAttachAutoBanner(state, titleTxt = '', descTxt = '') {
  const box = $('forwarder-attach-auto-box');
  if (!box) return;
  if (!state) {
    box.hidden = true;
    box.classList.remove('is-running', 'is-failed');
    return;
  }
  box.hidden = false;
  box.classList.toggle('is-running', state === 'running');
  box.classList.toggle('is-failed', state === 'failed');
  if ($('forwarder-attach-auto-title')) $('forwarder-attach-auto-title').textContent = titleTxt;
  if ($('forwarder-attach-auto-desc')) $('forwarder-attach-auto-desc').textContent = descTxt;
}
function syncOpenForwarderAttachDialog() {
  if (!$('forwarder-attach-dialog')?.open) return;
  const id = Number(forwarderAttachForm?.dataset.nodeId);
  if (!id) return;
  const node = nodeById(id);
  if (!node) return;
  if (node.forwarder?.linked) {
    close('forwarder-attach-dialog');
    tell(`机器「${node.name}」已开启转发，现可直接使用转发链路、代理节点与 SSH 终端。`);
    return;
  }
  const aa = node.forwarder?.auto_attach;
  if (aa && aa.status === 'failed') {
    updateForwarderAttachAutoBanner(
      'failed',
      '自动开启转发未能完成，请使用下方单行命令或 SSH 免登激活',
      aa.detail ? `探针回报：${aa.detail}` : '目标机器环境未能自动完成转发安装，可直接复制下方命令到机器执行或切换至「SSH 免登一键激活」。'
    );
  }
}
function openForwarderAttach(n) {
  $('forwarder-attach-title').textContent = '开启转发 · ' + n.name;
  $('forwarder-attach-options').open = false;
  updateForwarderAttachAutoBanner('');
  fillForwarderFields(forwarderAttachForm);
  fillForwarderFields(attachSSHForm, { host: n.public_ipv4 || n.public_ipv6 || '' });
  forwarderAttachForm.dataset.nodeId = String(n.id);
  setAttachTab('command');
  open('forwarder-attach-dialog');
  requestAttachCommand();
}
async function requestAttachCommand() {
  const revision = ++attachRevision;
  clearTimeout(attachWatch);
  const id = Number(forwarderAttachForm.dataset.nodeId);
  const active = () => revision === attachRevision && $('forwarder-attach-dialog').open;
  const button = forwarderAttachForm.querySelector('button[type="submit"]');
  const status = $('forwarder-attach-status');
  const curNode = nodeById(id);
  button.disabled = $('forwarder-attach-copy').disabled = true;
  $('forwarder-attach-command').textContent = '';
  status.textContent = curNode?.status === 'online' ? '正在向在线探针自动下发转发激活任务…' : '正在生成单行命令…';
  try {
    const forwarder_config = readForwarderFields(forwarderAttachForm);
    const data = await api(`/api/admin/nodes/${id}/forwarder-enroll`, { body: { forwarder_config, auto_agent: true } });
    if (!active()) return;
    if (!text(data.command)) throw new ApiError('转发服务未返回补装命令。');
    $('forwarder-attach-command').textContent = data.command;
    $('forwarder-attach-copy').disabled = false;
    if (data.auto_dispatched) {
      updateForwarderAttachAutoBanner(
        'running',
        data.upgrading_agent ? '⚡ 正在自动升级探针并开启转发…' : '⚡ 正在通过在线探针自动开启转发…',
        data.upgrading_agent
          ? '检测到该机器探针在线，正在自动热升级探针并安装免密 SSH 公钥与 Realm 转发内核（无需手动复制下方命令），完成后将自动接入 SSH 终端并关闭此窗口。'
          : '检测到该机器探针在线，已在后台自动安装免密 SSH 公钥与 Realm 转发内核（无需手动复制下方命令），完成后将自动接入 SSH 终端并关闭此窗口。'
      );
      status.textContent = '在线探针正在自动执行激活；如需手动执行也可复制上方备用命令。';
    } else {
      updateForwarderAttachAutoBanner('');
      status.textContent = '等待执行命令。开启转发后将自动关闭此窗口。';
    }
    const pollStep = data.auto_dispatched ? 1500 : 3000;
    const deadline = (timestamp(data.forwarder_ticket?.expires_at) || Date.now() / 1000 + 900) * 1000;
    const poll = async () => {
      if (!active()) return;
      if (Date.now() >= deadline) {
        updateForwarderAttachAutoBanner('');
        status.textContent = '命令已过期，请展开下方配置刷新命令。';
        $('forwarder-attach-copy').disabled = true;
        return;
      }
      try {
        await loadNodes();
        if (!active()) return;
        const node = nodeById(id);
        if (node?.forwarder?.linked) {
          close('forwarder-attach-dialog');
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
      updateForwarderAttachAutoBanner('');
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
$('forwarder-attach-dialog').addEventListener('close', () => {
  if ($('forwarder-attach-dialog').open) return;
  clearTimeout(attachWatch);
  attachRevision++;
  updateForwarderAttachAutoBanner('');
  $('forwarder-attach-command').textContent = '';
  delete forwarderAttachForm.dataset.nodeId;
  syncForwarderAuth(attachSSHForm);
});
$('forwarder-attach-copy').addEventListener('click', async e => {
  const button = e.currentTarget, cmd = $('forwarder-attach-command');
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
        const body = attach ? { node_id: Number(forwarderAttachForm.dataset.nodeId) } : {
          name: f.namedItem('name').value.trim(), group_name: f.group_name.value.trim(), auto_publish: f.auto_publish.checked
        };
        body.forwarder_config = readForwarderFields(form);
        const data = await api('/api/admin/nodes/ssh-deploy', { body });
        if (!closed && dialog.open) dialog.close();
        await loadNodes();
        const message = attach ? '已开启转发。' : data.node_id ? '机器部署完成，已绑定转发。' : '已创建转发机器，等待探针注册。';
        tell(data.forwarder_warning || message, !!data.forwarder_warning);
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
  $('enroll-tabs').hidden = !ui.forwarderEnabled || mode === 'reinstall';
  $('enroll-forwarder-box').hidden = !ui.forwarderEnabled;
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
function forwarderPresetSummary(f) {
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
  const parts = forwarderPresetSummary(p.forwarder_config);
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
      if (!enrollState.combined && forwarderPresetSummary(preset.forwarder_config).length) {
        throw new ApiError('当前仅有探针命令，请在转发服务恢复后重新生成。');
      }
      const r = await api('/api/admin/enrollments/preset', { body: { token, ...preset } });
      if (token !== enrollState.activeToken) return false;
      if (r.forwarder_warning) throw new ApiError(r.forwarder_warning);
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
    ...(ui.forwarderEnabled ? { forwarder_config: readForwarderFields(enrollForwarderForm) } : {}),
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
  if (!origin || typeof r.token !== 'string' || !/^[A-Za-z0-9_-]{43}$/.test(r.token))
    throw new ApiError('注册信息无效；管理站地址配置异常。');
  const at = Math.min(timestamp(r.expires_at), timestamp(r.forwarder_ticket?.expires_at) || Infinity) * 1000;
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
    $('reinstall-warning').textContent = `命令仅可使用一次，有效期至 ${time(at)}。` + (r.forwarder_warning
      ? '这次只重装探针：' + r.forwarder_warning
      : '在原 VPS 执行后，资料、分组和历史数据都会保留。');
    $('copy-reinstall').disabled = false;
    $('reinstall-result').hidden = false;
    $('legacy-token').hidden = false;
    $('enroll-token').value = r.token;
    $('legacy-command').textContent = ['umask 077', 'mkdir -p "$HOME/.hop"', `cd "$HOME/.hop" && curl -fsS ${quote(origin + '/agent.py')} -o agent.py &&`, `  python3 agent.py enroll --url ${quote(origin)} --state agent.json &&`, '  python3 agent.py run --state agent.json --once'].join('\n');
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
    $('enroll-warning').textContent = `命令仅可使用一次，有效期至 ${time(at)}。` + (r.forwarder_warning ? '当前仅签发探针命令：' + r.forwarder_warning : '');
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
      setForwarderEnabled(!!res.forwarder_enabled);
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
  fillForwarderFields(enrollForwarderForm);
  fillForwarderFields(enrollSSHForm);
  $('enroll-forwarder-box').open = false;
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
enrollForwarderForm.addEventListener('input', scheduleEnrollPresetSync);
enrollForwarderForm.addEventListener('change', scheduleEnrollPresetSync);
enrollForwarderForm.addEventListener('submit', e => {
  e.preventDefault();
  syncEnrollPreset(true).catch(showPresetError);
});
$('enroll-nat-preset').addEventListener('click', () => {
  enrollForwarderForm.elements.skip_udp_probe.checked = true;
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
    if (!editForwarderFields.disabled) body.forwarder_config = readForwarderFields(editForwarderFields);
    if (!body.name) throw new ApiError('名称为必填项。');
    if (!integer(id)) throw new ApiError('未选中要编辑的节点。');
    const result = await api(`/api/admin/nodes/${id}/edit`,{body});
    close('node-dialog'); setView('nodes'); await loadNodes();
    tell(result.forwarder_warning ? '节点资料已保存，转发配置未同步：' + result.forwarder_warning : '节点资料已保存。', !!result.forwarder_warning);
  })().catch(err => { if (!err.silent) { if ($('node-dialog').open) empty($('node-form-error'),err.message); else report(err); } }).finally(() => { button.disabled = false; });
});
$('confirm-action').addEventListener('click', e => {
  const b = e.currentTarget, id = ui.revoke; if (b.disabled || id === null) return;
  b.disabled = true; empty($('confirm-error'), '');
  const action = ui.confirmAction === 'delete' ? 'delete' : 'revoke';
  const node = nodeById(id), name = node?.name;
  const delBody = { confirm: true };
  if (action === 'delete' && node?.forwarder?.linked) {
    const wantRemoteSsh = !!(node.status === 'online' && $('confirm-forwarder-ssh') && !$('confirm-forwarder-ssh-wrap')?.hidden && $('confirm-forwarder-ssh').checked);
    delBody.force_forwarder = !wantRemoteSsh;
  }
  api(`/api/admin/nodes/${id}/${action}`,{body:action==='delete'?delBody:{}}).then(async () => { close('confirm-dialog'); eraseRegistration(); if(action==='delete'){try{showUninstall(id,name);}catch(err){report(err);}} await loadNodes(); if(action!=='delete')tell('节点凭据已撤销。'); }).catch(err => { if (!err.silent) { if ($('confirm-dialog').open) empty($('confirm-error'),err.message); else report(err); } }).finally(() => { b.disabled = false; });
});
$('enroll-dialog').addEventListener('close', () => {
  if (!$('enroll-dialog').open) {
    eraseRegistration();
    syncForwarderAuth(enrollSSHForm);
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
