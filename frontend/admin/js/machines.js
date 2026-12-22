const timestamp = x => typeof x === 'number' ? x : (Date.parse(x) || 0)/1000;
function renderFilters() {
  const f = $('group-filter'), before = f.value, opts = groups();
  f.replaceChildren(option('all','全部分组'), option('none','未分组'), ...opts.map(g => option('group:' + g, g)));
  f.value = [...f.options].some(o => o.value === before) ? before : 'all';
  $('group-options').replaceChildren(...opts.map(g => option(g,g)));
  const picker = $('enroll-node-select'), chosen = picker.value;
  picker.replaceChildren(option('', ui.nodes.length ? '请选择节点' : '暂无节点，请先新增'), ...ui.nodes.map(n => option(String(n.id), `${n.name} · ${n.location} (#${n.id})`)));
  picker.value = [...picker.options].some(o => o.value === chosen) ? chosen : '';
  picker.disabled = !ui.nodes.length;
  $('generate-enrollment').disabled = !picker.value;
  const origin = ui.origin;
  $('service-command').textContent = origin ? [
    'install -d -m 0700 "$HOME/.config/systemd/user"',
    `curl -fsS ${quote(origin + '/hop-agent.service')} -o "$HOME/.config/systemd/user/hop-agent.service" &&`,
    '  systemctl --user daemon-reload &&',
    '  systemctl --user enable --now hop-agent',
    'sudo loginctl enable-linger "$USER"',
    'systemctl --user status hop-agent --no-pager'
  ].join('\n') : '等待服务端返回 HTTPS 地址。';
}
const NODE_SORT_MODES = new Set(['auto', 'manual']);
const NODE_SORT_FIELDS = new Set(['group_region', 'name', 'status', 'price', 'expires_at', 'created']);
const NODE_SORT_DIRS = new Set(['asc', 'desc']);
const PRICE_CNY_RATES = {
  '¥': 1, '￥': 1, 'CN¥': 1, RMB: 1, CNY: 1,
  '$': 7.2, '＄': 7.2, USD: 7.2,
  '€': 7.8, EUR: 7.8,
  '£': 9.1, GBP: 9.1,
  'HK$': 0.92, HKD: 0.92,
  'NT$': 0.22, TWD: 0.22,
  'JP¥': 0.048, JPY: 0.048
};
function normalizeNodeSort(raw) {
  const src = raw && typeof raw === 'object' ? raw : {};
  return {
    mode: NODE_SORT_MODES.has(src.mode) ? src.mode : 'auto',
    by: NODE_SORT_FIELDS.has(src.by) ? src.by : 'group_region',
    dir: NODE_SORT_DIRS.has(src.dir) ? src.dir : 'asc'
  };
}
function parsePriceMonthlyCny(raw) {
  const s = text(raw);
  if (!s) return null;
  if (/^(?:免费|free)$/i.test(s)) return 0;
  const m = s.match(/^(HK\$|NT\$|JP¥|CN¥|RMB|CNY|USD|EUR|GBP|HKD|TWD|JPY|[¥￥$＄€£])?\s*([0-9]+(?:\.[0-9]+)?)\s*(.*)$/i);
  if (!m) return null;
  const cur = m[1] || '¥';
  const amount = Number(m[2]);
  if (!Number.isFinite(amount)) return null;
  const rate = PRICE_CNY_RATES[cur.toUpperCase()] ?? PRICE_CNY_RATES[cur] ?? 1;
  const rest = (m[3] || '').trim();
  let months = rest ? inferPriceMonths(rest) : null;
  if (!months && /(?:一次性|永久|买断|once|lifetime)/i.test(rest)) months = 12;
  return Number(((amount * rate) / (months || 1)).toFixed(4));
}
function compareNaturalText(a, b) {
  return String(a || '').localeCompare(String(b || ''), 'zh-CN', { numeric: true, sensitivity: 'base' });
}
function nodeStatusRank(n) {
  return n.status === 'online' ? 0 : n.status === 'pending' ? 1 : 2;
}
function nodeRegionSortLabel(n) {
  return text(n.group_name) || text(n.location) || text(n.geo?.country) || text(n.geo?.country_code) || '';
}
function sortNodesLocally(list, cfg) {
  const norm = normalizeNodeSort(cfg);
  if (norm.mode === 'manual') {
    return [...list].sort((a, b) => {
      const oa = integer(a.sort_order) ? a.sort_order : 1e9;
      const ob = integer(b.sort_order) ? b.sort_order : 1e9;
      return oa - ob || a.id - b.id;
    });
  }
  const base = [...list].sort((a, b) => compareNaturalText(a.name, b.name) || a.id - b.id);
  const sign = norm.dir === 'desc' ? -1 : 1;
  if (norm.by === 'name') {
    return base.sort((a, b) => sign * compareNaturalText(a.name, b.name) || a.id - b.id);
  }
  if (norm.by === 'created') {
    return base.sort((a, b) => sign * (a.id - b.id));
  }
  if (norm.by === 'status') {
    return base.sort((a, b) => sign * (nodeStatusRank(a) - nodeStatusRank(b)) || compareNaturalText(a.name, b.name) || a.id - b.id);
  }
  if (norm.by === 'group_region') {
    const valid = [], missing = [];
    for (const n of base) (nodeRegionSortLabel(n) ? valid : missing).push(n);
    valid.sort((a, b) => sign * compareNaturalText(nodeRegionSortLabel(a), nodeRegionSortLabel(b)) || compareNaturalText(a.name, b.name) || a.id - b.id);
    return [...valid, ...missing];
  }
  if (norm.by === 'price') {
    const valid = [], missing = [];
    for (const n of base) {
      const val = parsePriceMonthlyCny(n.price);
      if (val === null) missing.push(n);
      else valid.push([val, n]);
    }
    valid.sort((a, b) => sign * (a[0] - b[0]) || compareNaturalText(a[1].name, b[1].name) || a[1].id - b[1].id);
    return [...valid.map(x => x[1]), ...missing];
  }
  if (norm.by === 'expires_at') {
    const valid = [], missing = [];
    for (const n of base) {
      const exp = text(n.expires_at);
      if (!exp) missing.push(n);
      else valid.push([exp === 'permanent' ? '1:9999-12-31' : '0:' + exp, n]);
    }
    valid.sort((a, b) => sign * a[0].localeCompare(b[0]) || compareNaturalText(a[1].name, b[1].name) || a[1].id - b[1].id);
    return [...valid.map(x => x[1]), ...missing];
  }
  return base;
}
function syncNodeSortControls() {
  const cfg = normalizeNodeSort(ui.nodeSort);
  const isManual = cfg.mode === 'manual';
  document.querySelectorAll('[data-node-sort-mode]').forEach(btn => {
    const on = btn.dataset.nodeSortMode === cfg.mode;
    btn.classList.toggle('on', on);
    btn.setAttribute('aria-pressed', String(on));
  });
  const autoWrap = $('node-sort-auto-wrap');
  if (autoWrap) autoWrap.hidden = isManual;
  const byEl = $('node-sort-by');
  if (byEl && byEl.value !== cfg.by) byEl.value = cfg.by;
  const dirEl = $('node-sort-dir');
  if (dirEl) {
    dirEl.textContent = cfg.dir === 'desc' ? '↓ 降序' : '↑ 升序';
    dirEl.setAttribute('aria-pressed', String(cfg.dir === 'desc'));
  }
  const hint = $('node-manual-hint');
  if (hint) hint.hidden = !isManual;
  const colTh = $('col-node-sort');
  if (colTh) colTh.hidden = !isManual;
  $('nodes-table')?.classList.toggle('is-manual-sort', isManual);
}
function parseSemverTuple(raw) {
  const m = String(raw || '').trim().match(/^v?(\d+)\.(\d+)(?:\.(\d+))?/i);
  if (!m) return [0, 0, 0];
  return [Number(m[1]), Number(m[2]), Number(m[3] || 0)];
}
function isNodeOutdated(n) {
  if (!n || !n.connected) return false;
  if (typeof n.agent_outdated === 'boolean') return n.agent_outdated;
  const latest = text(ui.latestAgentVersion);
  const cur = text(n.agent_version);
  if (!latest || !cur) return false;
  const a = parseSemverTuple(cur), b = parseSemverTuple(latest);
  for (let i = 0; i < 3; i++) {
    if (a[i] !== b[i]) return a[i] < b[i];
  }
  return false;
}
function renderUpgradeBanner() {
  const banner = $('agent-upgrade-banner');
  if (!banner) return;
  const outdated = ui.nodes.filter(n => isNodeOutdated(n));
  banner.hidden = !ui.loaded || outdated.length === 0;
  if (banner.hidden) {
    if (ui.onlyOutdatedFilter) ui.onlyOutdatedFilter = false;
    return;
  }
  const ver = text(ui.latestAgentVersion);
  const label = ver ? `最新 v${ver}` : '最新版本';
  $('agent-upgrade-text').textContent = `检测到 ${outdated.length} 台机器的 Agent 版本低于${label}，建议原地升级以获得完整探测与稳定性修复。`;
  const fbtn = $('agent-upgrade-filter');
  if (fbtn) {
    fbtn.classList.toggle('on', ui.onlyOutdatedFilter);
    fbtn.setAttribute('aria-pressed', String(ui.onlyOutdatedFilter));
    fbtn.textContent = ui.onlyOutdatedFilter ? '查看全部机器' : `只看待升级 (${outdated.length})`;
  }
}
function syncBatchBar(visibleItems = null) {
  const validIds = new Set(ui.nodes.map(n => n.id));
  for (const id of [...ui.selectedNodes]) {
    if (!validIds.has(id)) ui.selectedNodes.delete(id);
  }
  const items = Array.isArray(visibleItems) ? visibleItems : filteredNodeItems();
  const selAllBtn = $('node-select-all');
  if (selAllBtn) {
    const pickedVis = items.filter(n => ui.selectedNodes.has(n.id)).length;
    const allVis = items.length > 0 && pickedVis === items.length;
    const mixedVis = pickedVis > 0 && pickedVis < items.length;
    selAllBtn.classList.toggle('is-checked', allVis);
    selAllBtn.classList.toggle('is-mixed', mixedVis);
    selAllBtn.setAttribute('aria-checked', allVis ? 'true' : mixedVis ? 'mixed' : 'false');
    selAllBtn.disabled = items.length === 0;
  }
  const bar = $('node-batch-bar');
  if (!bar) return;
  const count = ui.selectedNodes.size;
  bar.hidden = count === 0;
  if ($('node-batch-count')) $('node-batch-count').textContent = String(count);
  const pickedNodes = ui.nodes.filter(n => ui.selectedNodes.has(n.id));
  if ($('batch-publish-btn')) $('batch-publish-btn').disabled = !pickedNodes.some(n => !n.published && n.connected && n.last_seen);
  if ($('batch-unpublish-btn')) $('batch-unpublish-btn').disabled = !pickedNodes.some(n => n.published);
  if ($('batch-upgrade-btn')) $('batch-upgrade-btn').disabled = !pickedNodes.some(n => n.connected);
}
function filteredNodeItems() {
  const q = $('node-search').value.trim().toLocaleLowerCase(), g = $('group-filter').value, s = ui.nodeStatus, p = $('publication-filter').value;
  return ui.nodes.filter(n => {
    const group = text(n.group_name);
    if (ui.onlyOutdatedFilter && !isNodeOutdated(n)) return false;
    return (g === 'all' || (g === 'none' ? !group : g === 'group:' + group)) && (s === 'all' || n.status === s) && (p === 'all' || Boolean(n.published) === (p === 'published')) && (!q || [n.name,n.location,n.provider,n.hostname,n.group_name,specsFor(n)].map(text).join(' ').toLocaleLowerCase().includes(q));
  });
}
async function persistNodeSort(nextCfg, explicitOrder = null, toastMsg = '排序已保存并同步至前台。') {
  const run = ++ui.nodeSortRun;
  const prevCfg = { ...ui.nodeSort };
  const prevNodes = [...ui.nodes];
  const cfg = normalizeNodeSort(nextCfg);
  ui.nodeSort = cfg;
  if (cfg.mode === 'manual') {
    const order = explicitOrder || ui.nodes.map(n => n.id);
    const byId = new Map(ui.nodes.map(n => [n.id, n]));
    const nextList = [];
    const seen = new Set();
    for (const id of order) {
      if (byId.has(id) && !seen.has(id)) {
        seen.add(id);
        nextList.push(byId.get(id));
      }
    }
    for (const n of ui.nodes) {
      if (!seen.has(n.id)) nextList.push(n);
    }
    nextList.forEach((n, idx) => { n.sort_order = idx + 1; });
    ui.nodes = nextList;
  } else {
    ui.nodes = sortNodesLocally(ui.nodes, cfg);
  }
  writeAdminSnap('nodes', ui.nodes);
  writeAdminSnap('nodeSort', ui.nodeSort);
  syncNodeSortControls();
  renderNodes();
  try {
    const body = { mode: cfg.mode, by: cfg.by, dir: cfg.dir };
    if (cfg.mode === 'manual') body.order = ui.nodes.map(n => n.id);
    const res = await api('/api/admin/nodes/sort', { body });
    if (run !== ui.nodeSortRun) return;
    const prevOrderKey = ui.nodes.map(n => n.id).join(',');
    const prevSortKey = `${ui.nodeSort.mode}:${ui.nodeSort.by}:${ui.nodeSort.dir}`;
    if (res.node_sort) ui.nodeSort = normalizeNodeSort(res.node_sort);
    if (Array.isArray(res.order) && res.order.length) {
      const rank = new Map(res.order.map((id, idx) => [id, idx + 1]));
      ui.nodes.sort((a, b) => (rank.get(a.id) ?? 1e9) - (rank.get(b.id) ?? 1e9));
      if (ui.nodeSort.mode === 'manual') ui.nodes.forEach((n, idx) => { n.sort_order = idx + 1; });
    }
    const nextOrderKey = ui.nodes.map(n => n.id).join(',');
    const nextSortKey = `${ui.nodeSort.mode}:${ui.nodeSort.by}:${ui.nodeSort.dir}`;
    writeAdminSnap('nodes', ui.nodes);
    writeAdminSnap('nodeSort', ui.nodeSort);
    if (nextOrderKey !== prevOrderKey || nextSortKey !== prevSortKey) {
      syncNodeSortControls();
      renderNodes();
    }
    if (toastMsg) tell(toastMsg);
  } catch (err) {
    if (run === ui.nodeSortRun) {
      ui.nodeSort = prevCfg;
      ui.nodes = prevNodes;
      writeAdminSnap('nodes', ui.nodes);
      writeAdminSnap('nodeSort', ui.nodeSort);
      syncNodeSortControls();
      renderNodes();
    }
    report(err);
  }
}
function reorderVisibleAdminNodes(srcId, dstId, after) {
  if (ui.nodeSort.mode !== 'manual' || srcId === dstId) return;
  const visible = filteredNodeItems().map(n => n.id);
  if (!visible.includes(srcId) || !visible.includes(dstId)) return;
  const reordered = visible.filter(id => id !== srcId);
  reordered.splice(reordered.indexOf(dstId) + (after ? 1 : 0), 0, srcId);
  const visSet = new Set(visible);
  let k = 0;
  const fullOrder = ui.nodes.map(n => (visSet.has(n.id) ? reordered[k++] : n.id));
  persistNodeSort({ ...ui.nodeSort, mode: 'manual' }, fullOrder, '手动排序已保存并同步至前台。');
}
function heartbeatNote(n) {
  return n.connected && n.status === 'pending' ? '等待首次上报（约 5–15 秒）' : time(n.last_seen);
}
function patchNodeQuota(metaRow, n) {
  const qt = n.traffic_quota;
  let btn = metaRow.querySelector('.quota-tag');
  if (!qt?.enabled) { btn?.remove(); return; }
  if (!btn) {
    btn = make('button');
    btn.type = 'button';
    btn.addEventListener('click', () => openTrafficLedger(n.id));
    metaRow.append(btn);
  }
  btn.className = 'quota-tag' + (qt.exhausted ? ' is-exhausted' : (qt.warn_reached ? ' is-warn' : ''));
  const usage = `${fmtQuotaBytes(qt.used_bytes || 0)}/${fmtQuotaBytes(qt.limit_bytes || 0)}`;
  btn.textContent = qt.exhausted ? `🛑 流量耗尽已停测 (${usage})`
    : `流量 ${Math.min(999, Math.round(Number(qt.usage_pct || 0)))}% · ${usage}`;
  btn.title = `${TRAFFIC_MODE_SHORT[qt.mode] || '总和'}计费${qt.next_reset ? ` · 下次重置 ${qt.next_reset}` : ''}（点击查看该机器每日流量账单）`;
}
function patchAgentVersion(head, sub, n) {
  const ver = text(n.agent_version);
  sub.textContent = [compactOs(n.os), ver ? (ver.startsWith('v') ? ver : 'v' + ver) : ''].filter(Boolean).join(' · ') || '—';
  sub.title = [text(n.os), ver].filter(Boolean).join(' · ');
  let chip = head.querySelector('.agent-up-chip');
  if (!isNodeOutdated(n)) { chip?.remove(); return; }
  if (!chip) {
    chip = make('button', '', 'agent-up-chip');
    chip.type = 'button';
    chip.dataset.nodeUpgrade = String(n.id);
    head.append(chip);
  }
  const targetVer = text(ui.latestAgentVersion);
  chip.textContent = targetVer ? `↑ 可升 v${targetVer}` : '↑ 可升级';
  chip.title = `当前 ${ver ? 'v' + ver : '旧版'}，点击生成升级命令`;
}
function patchNodePublication(titleRow, n) {
  const tag = titleRow.querySelector('.node-unpub-tag');
  if (n.published) tag?.remove();
  else if (!tag) titleRow.append(make('span', '未公开', 'proto-tag is-off node-unpub-tag'));
}
function patchAdminNodesLive() {
  const byId = new Map(ui.nodes.map(n => [n.id, n]));
  for (const row of $('node-rows').querySelectorAll('tr[data-node-id]')) {
    const n = byId.get(Number(row.dataset.nodeId));
    if (!n) continue;
    const hb = row.querySelector('.cell-hb .badge');
    if (!hb.classList.contains(n.status)) hb.replaceWith(badge(n.status));
    row.querySelector('.hb-time').textContent = heartbeatNote(n);
    const head = row.querySelector('.cell-agent .agent-head');
    head.querySelector('.agent-dot').classList.toggle('is-off', !n.connected);
    head.querySelector('span').textContent = n.connected ? '已注册' : '未注册';
    patchAgentVersion(head, row.querySelector('.agent-sub'), n);
    patchNodeQuota(row.querySelector('.node-meta-row'), n);
    patchNodePublication(row.querySelector('.node-title-row'), n);
    const publish = row.querySelector('[data-node-action=publish]');
    publish.textContent = n.published ? '下架' : '发布';
    if (publish.title === '收到首次心跳后发布' && n.connected && n.last_seen) {
      publish.disabled = false;
      publish.removeAttribute('title');
    }
  }
  renderUpgradeBanner();
}
function renderNodes() {
  NodeActionMenu.close(false);
  syncNodeSortControls();
  renderUpgradeBanner();
  const items = filteredNodeItems();
  syncBatchBar(items);
  const isManual = ui.nodeSort.mode === 'manual';
  $('node-count').textContent = ui.loaded ? `显示 ${items.length} / ${ui.nodes.length} 台` : '正在读取机器…';
  document.querySelectorAll('#stats [data-open-status]').forEach(btn => {
    btn.classList.toggle('is-active', btn.dataset.openStatus === ui.nodeStatus);
  });
  const body = $('node-rows'); body.replaceChildren();
  empty($('node-empty'), items.length ? '' : !ui.loaded ? '等待服务端返回机器。' : ui.nodes.length ? '没有匹配的机器，可调整搜索词或筛选。' : '还没有机器。点击「新增机器」生成命令，在目标 VPS 执行后会出现。');
  const frag = document.createDocumentFragment();
  items.forEach((n, idx) => {
    const row = make('tr'); row.dataset.nodeId = String(n.id);
    const picked = ui.selectedNodes.has(n.id);
    row.classList.toggle('is-picked', picked);

    const checkTd = make('td', undefined, 'cell-check');
    const pickBtn = make('button', '', 'tbl-check' + (picked ? ' is-checked' : ''));
    pickBtn.type = 'button';
    pickBtn.dataset.nodePick = String(n.id);
    pickBtn.setAttribute('role', 'checkbox');
    pickBtn.setAttribute('aria-checked', String(picked));
    pickBtn.setAttribute('aria-label', `选择 ${n.name}`);
    checkTd.append(pickBtn);
    row.append(checkTd);

    if (isManual) {
      const sortTd = make('td', undefined, 'cell-sort');
      const sortCtrl = make('div', undefined, 'node-sort-ctrl');
      const grip = make('button', '⠿', 'node-drag-grip');
      grip.type = 'button';
      grip.draggable = true;
      grip.dataset.nodeDragId = String(n.id);
      grip.title = '按住拖动调整顺序；聚焦后也可用 ↑↓ 键';
      grip.setAttribute('aria-label', `拖动排序 ${n.name}`);
      const mv = make('div', undefined, 'node-move-btns');
      const upBtn = make('button', '↑', 'node-mv-btn');
      upBtn.type = 'button';
      upBtn.dataset.nodeMove = 'up';
      upBtn.dataset.nodeId = String(n.id);
      upBtn.disabled = idx === 0;
      upBtn.title = '上移一位';
      upBtn.setAttribute('aria-label', `上移 ${n.name}`);
      const dnBtn = make('button', '↓', 'node-mv-btn');
      dnBtn.type = 'button';
      dnBtn.dataset.nodeMove = 'down';
      dnBtn.dataset.nodeId = String(n.id);
      dnBtn.disabled = idx === items.length - 1;
      dnBtn.title = '下移一位';
      dnBtn.setAttribute('aria-label', `下移 ${n.name}`);
      mv.append(upBtn, dnBtn);
      sortCtrl.append(grip, mv);
      sortTd.append(sortCtrl);
      row.append(sortTd);
    }

    const profile = make('td', undefined, 'profile-cell');
    const profileWrap = make('div', undefined, 'node-profile-wrap');
    const profileInfo = make('div', undefined, 'node-profile-info');
    const titleRow = make('div', undefined, 'node-title-row');
    titleRow.append(control(n.name, 'node-name', 'history', n.id), buildProtoTags(n));
    patchNodePublication(titleRow, n);
    const blkStates = nodeBlockStates(n);
    const badBlk = blkStates.find(s => isBlockedVerdict(s.kind)) || blkStates.find(s => s.kind === 'partial');
    if (badBlk) {
      const bf = make('button', `v${badBlk.family} ${badBlk.label}`, 'node-blk-flag' + (badBlk.kind === 'partial' ? ' is-warn' : ''));
      bf.type = 'button';
      bf.title = `${badBlk.note || badBlk.label}（点击查看封锁明细）`;
      bf.addEventListener('click', () => openBlockDetailDialog(n, blkStates));
      titleRow.append(bf);
    }
    const summary = compactNodeSummary(n);
    const metaRow = make('div', undefined, 'node-meta-row');
    const metaEl = make('span', summary.display, 'node-meta-line');
    if (summary.full) metaEl.title = summary.full;
    metaRow.append(metaEl);
    const exp = expiryInfo(n.expires_at, n);
    if (exp) {
      const expEl = make('span', exp.label, 'exp-tag' + (exp.cls ? ' ' + exp.cls : ''));
      expEl.title = exp.title;
      metaRow.append(expEl);
    }
    patchNodeQuota(metaRow, n);
    if (ui.forwarderEnabled && n.forwarder?.linked) {
      const f = n.forwarder;
      const label = f.route_count > 0 || f.singbox_count > 0
        ? `转发 · ${f.route_count || 0}链路/${f.singbox_count || 0}节点` : '转发已接入';
      const tag = make('span', label, 'badge forwarder-badge');
      tag.title = ui.forwarderOnline ? `SSH ${f.ssh_port} · 端口池 ${f.port_start}–${f.port_end} · Realm ${f.realm_version || '未知'}` : '转发服务暂时离线';
      metaRow.append(tag);
    } else if (ui.forwarderEnabled && n.forwarder) {
      metaRow.append(control('＋ 开启转发', 'btn small forwarder-open-attach-btn', 'forwarder-attach', n.id));
    }
    if (n.tests_config && typeof n.tests_config === 'object') {
      const enCnt = ALL_TEST_KEYS.filter(k => n.tests_config[k] !== false).length;
      if (enCnt < ALL_TEST_KEYS.length) {
        const tEl = make('span', enCnt === 0 ? '仅保持在线' : `探针 ${enCnt}/${ALL_TEST_KEYS.length}`, 'tests-tag');
        tEl.title = enCnt === 0 ? '已关闭全部单机探针测试，仅维持心跳在线' : `已启用 ${enCnt} / ${ALL_TEST_KEYS.length} 项单机探针测试`;
        metaRow.append(tEl);
      }
    }
    if (ui.cnDisplayLoaded && ui.cnDisplaySelected.size > 0 && ui.cnDisplayNodes.has(n.id)) {
      const iv = Number(ui.cnDisplayInterval || 60);
      const fEl = make('span', `三网已启用 · ${iv}s`, 'tests-tag is-fast');
      fEl.title = `已加入全国三网延迟检测（重点省份每 ${iv} 秒采集，其余全国省份每 60 秒静默采集）`;
      metaRow.append(fEl);
    }
    profileInfo.append(titleRow, metaRow);
    profileWrap.append(buildFlagElement(n), profileInfo);
    profile.append(profileWrap);

    const grpName = text(n.group_name);
    const grpCell = make('td', undefined, 'cell-group');
    grpCell.append(make('span', grpName || '未分组', 'group-pill' + (grpName ? '' : ' is-empty')));

    const hb = make('td', undefined, 'cell-hb');
    const hbStack = make('div', undefined, 'hb-stack');
    const hbNote = heartbeatNote(n);
    hbStack.append(badge(n.status), make('span', hbNote, 'hb-time'));
    hb.append(hbStack);

    const agent = make('td', undefined, 'cell-agent');
    const agentHead = make('div', undefined, 'agent-head');
    agentHead.append(make('i', '', 'agent-dot' + (n.connected ? '' : ' is-off')), make('span', n.connected ? '已注册' : '未注册'));
    if (n.enrollment_expires && timestamp(n.enrollment_expires) * 1000 > Date.now()) {
      const tokChip = make('span', '待接入令牌', 'agent-tok-chip');
      tokChip.title = '令牌到期：' + time(n.enrollment_expires);
      agentHead.append(tokChip);
    }
    const agentSub = make('span', '', 'agent-sub');
    patchAgentVersion(agentHead, agentSub, n);
    agent.append(agentHead, agentSub);

    const tools = make('td', undefined, 'cell-ops');
    const buttons = make('div', undefined, 'row-actions');
    const publish = control(n.published ? '下架' : '发布', 'btn small', 'publish', n.id);
    publish.disabled = !n.published && !(n.connected && n.last_seen);
    if (publish.disabled) publish.title = '收到首次心跳后发布';
    const moreBtn = make('button', undefined, 'btn small act-more-btn');
    moreBtn.type = 'button';
    moreBtn.dataset.nodeMenu = String(n.id);
    moreBtn.setAttribute('aria-haspopup', 'menu');
    moreBtn.setAttribute('aria-expanded', 'false');
    moreBtn.append(make('span', '更多'), make('i', '', 'act-more-caret'));
    if (ui.forwarderEnabled && n.forwarder?.linked) buttons.append(control('终端', 'btn small', 'forwarder-console', n.id));
    buttons.append(control('编辑', 'btn small', 'edit', n.id), publish, moreBtn);
    tools.append(buttons);

    row.append(profile, grpCell, hb, agent, tools);
    frag.append(row);
  });
  body.append(frag);
}
async function loadNodes() {
  const run = ++ui.listRun;
  const data = await api('/api/admin/nodes');
  if (run !== ui.listRun) return;
  if (!Array.isArray(data.nodes)) throw new ApiError('节点清单格式有误。');
  const wasOnline = ui.forwarderOnline;
  setForwarderEnabled(!!data.forwarder_enabled);
  ui.forwarderOnline = !!data.forwarder_online;
  ui.forwarderNodes = Array.isArray(data.forwarder_nodes) ? data.forwarder_nodes : [];
  if (ui.view === 'system' && ui.forwarderAlertSettings) renderForwarderExclusions();
  if (ui.view.startsWith('fl-') && wasOnline !== ui.forwarderOnline) showForwarderView();
  if (data.node_sort) ui.nodeSort = normalizeNodeSort(data.node_sort);
  if (data.latest_agent_version !== undefined) ui.latestAgentVersion = text(data.latest_agent_version);
  ui.nodes = data.nodes.filter(n => n && integer(n.id));
  writeAdminSnap('nodes', ui.nodes);
  writeAdminSnap('nodeSort', ui.nodeSort);
  ui.origin = safeOrigin(data.public_url);
  // The first stream snapshot can arrive before the initial inventory request.
  if (!ui.loaded) {
    clearTimeout(adminRefreshTimers.get(loadNodes));
    adminRefreshTimers.delete(loadNodes);
  }
  ui.loaded = true;
  renderFilters(); overview(); renderNodes();
  if (ui.view === 'latency') { renderCnDisplayGrid(); renderIntlLatencyPanel(); }
  if (ui.view === 'targets') renderRouteCfgPanel();
  syncOpenForwarderAttachDialog();
  if ($('agent-upgrade-dialog')?.open && ui.upgradeNodeIds.length) renderUpgradeDialog();
  if (ui.view === 'block') renderBlockPage();
  schedulePendingRefresh();
}
