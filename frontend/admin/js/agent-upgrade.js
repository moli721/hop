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
