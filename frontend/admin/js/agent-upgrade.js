// ── 批量操作与 Agent 升级 ───────────────────────────────────────────────
const isNodeOutdated = n => Boolean(n.connected && n.agent_outdated);
const isNodeOtaCapable = n => Boolean(n.connected && n.ota_capable);

$('node-select-all').addEventListener('click', () => {
  const ids = filteredNodeItems().map(n => n.id), allPicked = ids.every(id => ui.selectedNodes.has(id));
  for (const id of ids) ui.selectedNodes[allPicked ? 'delete' : 'add'](id);
  renderNodes();
});
function clearPickedNodes() {
  ui.selectedNodes.clear();
  renderNodes();
}
$('node-batch-clear').addEventListener('click', clearPickedNodes);
$('agent-upgrade-filter').addEventListener('click', () => {
  ui.onlyOutdatedFilter = !ui.onlyOutdatedFilter;
  renderNodes();
});
$('agent-upgrade-open').addEventListener('click', () => openUpgradeDialog(ui.nodes.filter(isNodeOutdated)));

function pickedNodes(refusal = '请先勾选至少一台机器。', wanted = Boolean) {
  const nodes = [...ui.selectedNodes].map(nodeById).filter(wanted);
  if (!nodes.length) throw new ApiError(refusal);
  return nodes;
}
async function runBatchNodeAction(action, extra = {}) {
  const result = await api('/api/admin/nodes/batch', { body: { node_ids: pickedNodes().map(n => n.id), action, ...extra } });
  await loadNodes();
  return result;
}
onClick('batch-publish-btn', async () => {
  const { updated, skipped } = await runBatchNodeAction('publish');
  tell(`已批量发布 ${updated} 台机器${skipped ? `（跳过 ${skipped} 台尚未收到心跳的机器）` : ''}。`);
});
onClick('batch-unpublish-btn', async () => {
  const wasPublished = pickedNodes().filter(n => n.published).map(n => n.id);
  await runBatchNodeAction('unpublish');
  clearPickedNodes();
  if (wasPublished.length) tellUnpublished(wasPublished);
  else tell('所选机器本来就没有发布。');
});
onClick('batch-group-btn', () => {
  $('batch-group-sub').textContent = `已选 ${pickedNodes().length} 台机器，留空则清空手动分组并按地理识别自动归组。`;
  $('batch-group-input').value = '';
  empty($('batch-group-error'), '');
  const chip = (label, value) => h('button.batch-chip', { click: () => { $('batch-group-input').value = value; } }, label);
  $('batch-group-chips').replaceChildren(...groups().map(g => chip(g, g)), chip('清空并自动归组', ''));
  open('batch-group-dialog');
  $('batch-group-input').focus();
});
onSubmit('batch-group-form', 'batch-group-submit', 'batch-group-error', async () => {
  const group_name = val('batch-group-input');
  const { updated } = await runBatchNodeAction('group', { group_name });
  close('batch-group-dialog');
  clearPickedNodes();
  tell(group_name ? `已将 ${updated} 台机器移至分组「${group_name}」。` : `已清空 ${updated} 台机器分组并自动校准归组。`);
});
onClick('batch-upgrade-btn', () => openUpgradeDialog(pickedNodes('所选机器中暂无已接入 Agent 的机器。', n => n?.connected)));

const upgradeNodes = () => ui.upgradeNodeIds.map(nodeById).filter(Boolean);
function upgradeCommand() {
  const origin = ui.origin || location.origin;
  const command = (proto, url) => `tmp=$(mktemp) && curl --proto ${proto} -fsSL ${url} -o "$tmp" && if [ "$(id -u)" -eq 0 ]; then sh "$tmp" --system; else sudo sh "$tmp" --system; fi; rm -f -- "$tmp"`;
  if (ui.upgradeTab !== 'ssh') return command("'=https'", quote(origin + '/update-agent.sh'));
  const user = val('upgrade-ssh-user'), port = Number(val('upgrade-ssh-port'));
  const portFlag = Number.isInteger(port) && port >= 1 && port <= 65535 && port !== 22 ? ` -p ${port}` : '';
  const hosts = upgradeNodes().map((n, i) => `  "<VPS_${i + 1}_IP>"  # ${n.name}${text(n.location) && ` (${n.location})`}`);
  return [
    '# 请先将下方 <VPS_*_IP> 替换为各机器实际 SSH 地址',
    'for host in \\',
    ...(hosts.length ? hosts : ['  "<VPS_1_IP>"']),
    '; do',
    '  echo ">>> 正在升级 $host ..."',
    `  ssh${portFlag} -o ConnectTimeout=8 ${quote(/^[A-Za-z0-9._-]{1,32}$/.test(user) ? user : 'root')}@"$host" ${quote(command('=https', origin + '/update-agent.sh'))}`,
    'done',
  ].join('\n');
}

let otaPollTimer = 0;
const stopOtaPolling = () => clearInterval(otaPollTimer);

function renderUpgradeDialog() {
  const latest = ui.latestAgentVersion, nodes = upgradeNodes(), ssh = ui.upgradeTab === 'ssh';
  const outdated = nodes.filter(isNodeOutdated).length, ready = nodes.filter(n => isNodeOutdated(n) && isNodeOtaCapable(n)).length, legacy = outdated - ready;
  $('agent-upgrade-title').textContent = latest ? `Agent 升级至 v${latest}` : 'Agent 远程升级';
  $('upgrade-targets-summary').replaceChildren(...nodes.map(n => {
    const old = isNodeOutdated(n), version = text(n.agent_version) ? `v${n.agent_version}` : '未知版本';
    return h('div.upgrade-target-pill.' + (old ? 'is-outdated' : 'is-ok'), h('strong', n.name),
      h('small', (old && latest ? `${version} → v${latest}` : `✓ ${version}`) + (text(n.location) && ` · ${n.location}`)));
  }));
  $('ota-upgrade-heading').textContent = !outdated ? `所选机器都已是最新版本${latest && ' v' + latest}，无需升级。`
    : !ready ? `这 ${legacy} 台机器版本较旧，先用下方手动命令升级一次，以后就能在这里远程升级。`
    : legacy ? `${ready} 台约 10 秒内升级完成；另有 ${legacy} 台版本较旧，需用下方手动命令升级一次。`
    : '在线机器约 10 秒内升级完成，凭据和历史数据都保留。';
  $('trigger-ota-upgrade').disabled = !outdated;
  $('trigger-ota-upgrade').textContent = !outdated ? '已是最新' : ready ? `立即远程升级（${outdated}）` : `下发升级指令（${outdated}）`;
  markPicked('upgrade-tab', ui.upgradeTab, 'aria-selected');
  $('upgrade-ssh-opts').hidden = !ssh;
  $('upgrade-term-label').textContent = ssh ? `跳板机 / 本机终端 · 批量升级 ${nodes.length} 台 VPS` : 'root@vps · 单机原地升级命令（自动备份回滚）';
  $('upgrade-cmd-code').textContent = upgradeCommand();
}

function openUpgradeDialog(nodes) {
  stopOtaPolling();
  if (!nodes.length) nodes = ui.nodes.filter(n => n.connected);
  ui.upgradeNodeIds = nodes.map(n => n.id);
  ui.upgradeTab = 'system';
  $('upgrade-foot-status').textContent = '';
  renderUpgradeDialog();
  // Old agents can only be upgraded by hand, so the manual commands open by themselves when one is selected.
  $('upgrade-manual').open = nodes.some(n => isNodeOutdated(n) && !isNodeOtaCapable(n));
  open('agent-upgrade-dialog');
  $($('trigger-ota-upgrade').disabled ? 'copy-upgrade-cmd' : 'trigger-ota-upgrade').focus();
}
$('agent-upgrade-dialog').addEventListener('close', stopOtaPolling);

onClick('trigger-ota-upgrade', async () => {
  stopOtaPolling();
  const outdated = upgradeNodes().filter(isNodeOutdated).map(n => n.id);
  const { ota_ready_ids: { length: ready }, legacy_ids: { length: legacy } } = await api('/api/admin/nodes/upgrade-agent', {
    body: { node_ids: outdated.length ? outdated : ui.upgradeNodeIds },
  });
  const say = message => { $('upgrade-foot-status').textContent = message; tell(message); };
  if (ready) {
    say(`已向 ${ready} 台下发升级，约 10 秒完成${legacy ? `；另有 ${legacy} 台需用下方手动命令升级一次。` : '，正在核实…'}`);
    let ticks = 0;
    otaPollTimer = setInterval(async () => {
      if (++ticks > 8) return stopOtaPolling();
      try {
        await loadNodes();
        if (upgradeNodes().some(isNodeOutdated)) return;
        stopOtaPolling();
        say(`全部机器已升级到 v${ui.latestAgentVersion}。`);
      } catch { /* the next tick tries again */ }
    }, 2500);
  } else if (legacy) {
    say(`这 ${legacy} 台机器版本较旧，需在机器上执行一次下方手动升级命令。`);
    $('upgrade-manual').open = true;
  } else {
    await loadNodes();
    tell('所选机器均已是最新版本。');
  }
});

onPick('upgrade-tab', tab => { ui.upgradeTab = tab; renderUpgradeDialog(); });
for (const id of ['upgrade-ssh-user', 'upgrade-ssh-port']) $(id).addEventListener('input', renderUpgradeDialog);
onCopy('copy-upgrade-cmd', 'upgrade-cmd-code', '升级命令已复制。');
onClick('upgrade-refresh-check', async () => {
  await loadNodes();
  tell('已重新核实在线机器的最新 Agent 版本号。');
});
