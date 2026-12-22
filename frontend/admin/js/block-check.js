/* IP 封锁检测（6 级双栈判定、明细弹窗与测试点管理） */
const BLOCK_BAD_KINDS = new Set(['ip_blocked', 'tcp_blocked', 'tcp_down']);
const BLOCK_INTERVAL_LABELS = new Map([
  [0, '仅手动触发'], [3600, '每 1 小时'], [10800, '每 3 小时'],
  [21600, '每 6 小时'], [43200, '每 12 小时'], [86400, '每 24 小时']
]);
function isBlockedVerdict(kind) { return BLOCK_BAD_KINDS.has(kind); }
function blockPillTone(kind) {
  if (kind === 'ok') return 'is-ok';
  if (kind === 'partial') return 'is-warn';
  if (BLOCK_BAD_KINDS.has(kind)) return 'is-bad';
  return 'is-muted';
}
function nodeBlockStates(n) {
  if (!n) return [];
  const fromOv = ui.blockOverview?.blocks?.[String(n.id)];
  if (Array.isArray(fromOv)) return fromOv;
  return Array.isArray(n.block_summary) ? n.block_summary : [];
}
function clearBlockPollTimers() {
  for (const t of ui.blockPollTimers) clearTimeout(t);
  ui.blockPollTimers = [];
}
function scheduleBlockPostPoll() {
  clearBlockPollTimers();
  for (const delay of [8000, 18000]) {
    ui.blockPollTimers.push(setTimeout(async () => {
      if (!ui.authenticated) return;
      try {
        await loadNodes();
        if (ui.view === 'block' || $('block-detail-dialog')?.open) await loadBlockOverview();
      } catch { /* 静默等待下一次刷新 */ }
    }, delay));
  }
}
function classifyBlockNode(states) {
  if (!states.length) return 'untested';
  if (states.some(s => isBlockedVerdict(s.kind))) return 'blocked';
  if (states.some(s => s.kind === 'partial' || s.kind === 'no_tool')) return 'partial';
  return 'ok';
}
function renderBlockPage() {
  const ov = ui.blockOverview;
  const cfg = ov?.config;
  const sel = $('block-cfg-interval');
  if (sel && cfg && typeof cfg.interval === 'number') {
    const val = cfg.enabled === false ? '0' : String(cfg.interval);
    if (sel.value !== val) sel.value = val;
  }
  const connectedNodes = ui.nodes.filter(n => n.connected);
  let testedCnt = 0, okCnt = 0, blockedCnt = 0, otherCnt = 0, latestAt = 0;
  for (const n of connectedNodes) {
    const st = nodeBlockStates(n);
    const cls = classifyBlockNode(st);
    if (st.length) testedCnt++;
    if (cls === 'ok') okCnt++;
    else if (cls === 'blocked') blockedCnt++;
    else otherCnt++;
    for (const s of st) if (Number(s.checked_at) > latestAt) latestAt = Number(s.checked_at);
  }
  if ($('blk-stat-total')) $('blk-stat-total').textContent = ui.loaded ? String(connectedNodes.length) : '—';
  if ($('blk-stat-tested')) $('blk-stat-tested').textContent = ui.loaded ? `已测 ${testedCnt} / ${connectedNodes.length} 台` : '检测覆盖统计';
  if ($('blk-stat-ok')) $('blk-stat-ok').textContent = ui.loaded ? String(okCnt) : '—';
  if ($('blk-stat-blocked')) $('blk-stat-blocked').textContent = ui.loaded ? String(blockedCnt) : '—';
  if ($('blk-stat-other')) $('blk-stat-other').textContent = ui.loaded ? String(otherCnt) : '—';
  document.querySelectorAll('#block-stats [data-block-filter]').forEach(btn => {
    btn.classList.toggle('is-active', btn.dataset.blockFilter === ui.blockFilter);
  });

  const sumEl = $('block-summary');
  if (sumEl) {
    const ivVal = cfg ? (cfg.enabled === false ? 0 : cfg.interval) : 21600;
    const ivTxt = BLOCK_INTERVAL_LABELS.get(ivVal) || '每 6 小时';
    const tList = Array.isArray(cfg?.targets) ? cfg.targets : [];
    const v4n = tList.filter(t => t.enabled && t.host).length;
    const v6n = tList.filter(t => t.enabled_v6 && t.host_v6).length;
    const targetTxt = tList.length ? `已启用 ${v4n} 个 IPv4 / ${v6n} 个 IPv6 测试点` : '默认川渝双栈测试点';
    const timeTxt = latestAt ? `最近检测 ${time(latestAt)}` : '尚无检测结果';
    sumEl.textContent = `${ivTxt}自动检测 · ${targetTxt} · ${timeTxt}`;
  }

  const tbody = $('block-rows');
  if (!tbody) return;
  tbody.replaceChildren();
  const sorted = [...ui.nodes].sort((a, b) => {
    const rank = n => {
      if (!n.connected) return 4;
      const c = classifyBlockNode(nodeBlockStates(n));
      return c === 'blocked' ? 0 : c === 'partial' ? 1 : c === 'untested' ? 2 : 3;
    };
    return rank(a) - rank(b) || a.id - b.id;
  });
  const filtered = sorted.filter(n => {
    if (ui.blockFilter === 'all') return true;
    if (!n.connected) return false;
    const c = classifyBlockNode(nodeBlockStates(n));
    if (ui.blockFilter === 'ok') return c === 'ok';
    if (ui.blockFilter === 'blocked') return c === 'blocked';
    return c === 'partial' || c === 'untested';
  });
  const cardName = document.querySelector(`#block-stats [data-block-filter="${ui.blockFilter}"] .stat-label`)?.textContent || '';
  empty($('block-empty'), filtered.length ? '' : !ui.loaded ? '正在读取机器列表…'
    : !ui.nodes.length ? '还没有机器，先在「机器」页点「新增机器」。'
    : ui.blockFilter === 'blocked' ? '没有疑似被封锁的机器。'
    : `没有「${cardName}」的机器，点「已接入机器」查看全部。`);

  const frag = document.createDocumentFragment();
  for (const n of filtered) {
    const row = make('tr');
    row.dataset.blockNodeId = String(n.id);
    const states = nodeBlockStates(n);

    const nodeTd = make('td', undefined, 'profile-cell');
    const wrap = make('div', undefined, 'node-profile-wrap');
    const info = make('div', undefined, 'node-profile-info');
    const titleRow = make('div', undefined, 'node-title-row');
    titleRow.append(make('span', n.name, 'node-name'), buildProtoTags(n));
    const meta = make('span', [text(n.location) || resolveCountryCode(n), text(n.provider), statusNames.get(n.status) || n.status].filter(Boolean).join(' · ') || '—', 'node-meta-line');
    info.append(titleRow, meta);
    wrap.append(buildFlagElement(n), info);
    nodeTd.append(wrap);

    const stateTd = make('td');
    const pills = make('div', undefined, 'blk-pills');
    if (!n.connected) {
      pills.append(make('span', '未接入 Agent', 'blk-pill is-muted'));
    } else if (!states.length) {
      pills.append(make('span', '等待检测（需 Agent 2.8+）', 'blk-pill is-muted'));
    } else {
      for (const s of states) {
        const btn = make('button', undefined, 'blk-pill ' + blockPillTone(s.kind));
        btn.type = 'button';
        btn.title = `${s.note || s.label}（点击查看测试点明细）`;
        btn.append(make('i', ''), make('em', `v${s.family}`), make('span', s.label || s.kind));
        btn.addEventListener('click', () => openBlockDetailDialog(n, states));
        pills.append(btn);
      }
    }
    stateTd.append(pills);

    const timeTd = make('td');
    const nodeLatest = states.reduce((mx, s) => Math.max(mx, Number(s.checked_at) || 0), 0);
    if (nodeLatest > 0) {
      timeTd.append(make('span', time(nodeLatest), 'blk-time'));
      const totalPts = states.reduce((acc, s) => acc + (Array.isArray(s.targets) ? s.targets.length : 0), 0);
      timeTd.append(make('span', `双栈共 ${totalPts} 个测试点`, 'blk-time-sub'));
    } else {
      timeTd.append(make('span', '—', 'blk-time'));
    }

    const actTd = make('td', undefined, 'cell-ops');
    const acts = make('div', undefined, 'row-actions');
    const retestBtn = make('button', '重测', 'btn small');
    retestBtn.type = 'button';
    retestBtn.disabled = !n.connected;
    if (!n.connected) retestBtn.title = '接入 Agent 后可触发封锁检测';
    retestBtn.addEventListener('click', () => busy(retestBtn, () => triggerBlockNodes([n.id], retestBtn, `「${n.name}」`)));
    const detailBtn = make('button', '明细', 'btn small');
    detailBtn.type = 'button';
    detailBtn.disabled = !states.length;
    detailBtn.addEventListener('click', () => openBlockDetailDialog(n, states));
    acts.append(retestBtn, detailBtn);
    actTd.append(acts);

    row.append(nodeTd, stateTd, timeTd, actTd);
    frag.append(row);
  }
  tbody.append(frag);
  updateSidebarStats();

  if ($('block-detail-dialog')?.open && ui.blockDetailNodeId) {
    const curNode = nodeById(ui.blockDetailNodeId);
    if (curNode) renderBlockDetailBody(curNode, nodeBlockStates(curNode));
  }
}
async function loadBlockOverview() {
  const run = ++ui.blockRun;
  const [ov, stasks] = await Promise.all([
    api('/api/admin/block/overview'),
    api('/api/admin/scheduled-tasks').catch(() => null)
  ]);
  if (run !== ui.blockRun) return;
  ui.blockOverview = ov;
  if (stasks && Array.isArray(stasks.tasks)) applyScheduledTasksData(stasks);
  renderBlockPage();
  renderNodes();
}
function renderBlockDetailBody(node, states) {
  $('block-detail-title').textContent = `封锁检测 · ${node.name}`;
  const latest = states.reduce((mx, s) => Math.max(mx, Number(s.checked_at) || 0), 0);
  $('block-detail-meta').textContent = latest
    ? `最后检测 ${time(latest)} · 每测试点 4 包 ICMP + 4 次 TCP 并发探测`
    : '该机器尚无封锁检测结果（升级 Agent 2.8.0+ 后自动采集，或点击右下角立即重测）';
  const retestBtn = $('block-detail-retest');
  if (retestBtn) retestBtn.disabled = !node.connected;

  const body = $('block-detail-body');
  body.replaceChildren();
  if (!states.length) {
    body.append(make('p', '暂无检测明细。', 'empty'));
    return;
  }
  for (const s of states) {
    const sec = make('section', undefined, 'blk-detail-sec');
    const head = make('div', undefined, 'blk-detail-head');
    const fam = make('div', undefined, 'blk-detail-fam');
    fam.append(make('span', `IPv${s.family}`), (() => {
      const p = make('span', undefined, 'blk-pill is-static ' + blockPillTone(s.kind));
      p.append(make('i', ''), make('span', s.label || s.kind));
      return p;
    })());
    head.append(fam, make('span', s.checked_at ? time(s.checked_at) : '—', 'muted'));
    sec.append(head);
    if (s.note) sec.append(make('p', s.note, 'blk-detail-note'));

    const targets = Array.isArray(s.targets) ? s.targets : [];
    if (targets.length) {
      const wrap = make('div', undefined, 'table-wrap');
      const tbl = make('table', undefined, 'blk-detail-tbl');
      const thead = make('thead');
      const htr = make('tr');
      for (const h of ['测试点', '地址（仅后台可见）', 'ping 丢包', 'TCP 连上']) htr.append(make('th', h));
      thead.append(htr);
      const tb = make('tbody');
      for (const t of targets) {
        const tr = make('tr');
        tr.append(make('td', t.name || '—'));
        const addrStr = t.ip ? (t.ip.includes(':') ? `[${t.ip}]:${t.port || 80}` : `${t.ip}:${t.port || 80}`) : '解析失败';
        tr.append(make('td', addrStr, 'blk-detail-addr'));
        const lossTd = make('td');
        if (t.icmp_loss === null || t.icmp_loss === undefined) {
          lossTd.append(make('span', '—', 'blk-num-muted'));
        } else {
          const lossCls = t.icmp_loss === 0 ? 'blk-num-ok' : (t.icmp_loss >= 100 ? 'blk-num-bad' : 'blk-num-warn');
          lossTd.append(make('span', `${t.icmp_loss}%`, lossCls));
        }
        const tcpTd = make('td');
        const tot = Number(t.tcp_total) || 0, ok = Number(t.tcp_ok) || 0;
        const tcpCls = tot <= 0 ? 'blk-num-muted' : (ok === tot ? 'blk-num-ok' : (ok === 0 ? 'blk-num-bad' : 'blk-num-warn'));
        tcpTd.append(make('span', tot > 0 ? `${ok} / ${tot}` : '—', tcpCls));
        tr.append(lossTd, tcpTd);
        tb.append(tr);
      }
      tbl.append(thead, tb);
      wrap.append(tbl);
      sec.append(wrap);
    }
    body.append(sec);
  }
}
function openBlockDetailDialog(node, states) {
  ui.blockDetailNodeId = node.id;
  renderBlockDetailBody(node, Array.isArray(states) ? states : nodeBlockStates(node));
  open('block-detail-dialog');
}
function updateBlockTargetsCounter() {
  const en4 = ui.blockDraftTargets.filter(t => t.enabled && text(t.host)).length;
  const en6 = ui.blockDraftTargets.filter(t => t.enabled_v6 && text(t.host_v6)).length;
  const over = en4 > 12 || en6 > 12;
  const cntEl = $('block-targets-count');
  if (cntEl) {
    cntEl.textContent = `已启用 IPv4 ${en4} / 12 · IPv6 ${en6} / 12${over ? '（超出上限 12）' : ''}`;
    cntEl.classList.toggle('blk-count-over', over);
  }
  if ($('block-targets-save')) $('block-targets-save').disabled = over;
  if ($('block-targets-save-run')) $('block-targets-save-run').disabled = over;
}
function renderBlockTargetsDraft() {
  const listEl = $('block-targets-list');
  if (!listEl) return;
  listEl.replaceChildren();
  const frag = document.createDocumentFragment();
  ui.blockDraftTargets.forEach((t, idx) => {
    const row = make('div', undefined, 'blk-target-row' + (t.preset ? '' : ' is-custom'));
    const mkSw = (label, checked, disabled, onChange) => {
      const lbl = make('label', undefined, 'blk-sw');
      const cb = make('input');
      cb.type = 'checkbox';
      cb.checked = !!checked;
      cb.disabled = !!disabled;
      cb.addEventListener('change', () => { onChange(cb.checked); updateBlockTargetsCounter(); });
      lbl.append(cb, make('span', label));
      return lbl;
    };
    if (t.preset) {
      const info = make('div', undefined, 'blk-target-info');
      const title = make('div', undefined, 'blk-target-title');
      title.append(make('span', t.name), make('span', '预设', 'blk-target-tag'));
      const addrs = make('div', undefined, 'blk-target-addrs');
      if (t.host) addrs.append(make('span', `v4: ${t.host}:${t.port || 80}`));
      if (t.host_v6) addrs.append(make('span', `v6: ${t.host_v6}:${t.port || 80}`));
      info.append(title, addrs);
      const toggles = make('div', undefined, 'blk-target-toggles');
      toggles.append(
        mkSw('IPv4', t.enabled && !!t.host, !t.host, v => { t.enabled = v; }),
        mkSw('IPv6', t.enabled_v6 && !!t.host_v6, !t.host_v6, v => { t.enabled_v6 = v; })
      );
      row.append(info, toggles);
    } else {
      const grid = make('div', undefined, 'blk-custom-grid');
      const nameIn = make('input'); nameIn.placeholder = '名称（如 杭州电信）'; nameIn.maxLength = 60; nameIn.value = t.name || '';
      nameIn.addEventListener('input', () => { t.name = nameIn.value; });
      const h4In = make('input'); h4In.placeholder = 'IPv4 地址或域名（选填）'; h4In.maxLength = 253; h4In.value = t.host || '';
      const h6In = make('input'); h6In.placeholder = 'IPv6 地址或域名（选填）'; h6In.maxLength = 253; h6In.value = t.host_v6 || '';
      const portIn = make('input'); portIn.type = 'number'; portIn.min = '1'; portIn.max = '65535'; portIn.placeholder = '端口'; portIn.value = String(t.port || 80);
      portIn.addEventListener('input', () => { t.port = Number(portIn.value) || 80; });
      grid.append(nameIn, h4In, h6In, portIn);

      const foot = make('div', undefined, 'blk-custom-foot');
      const toggles = make('div', undefined, 'blk-target-toggles');
      const sw4 = mkSw('IPv4', t.enabled && !!text(t.host), !text(t.host), v => { t.enabled = v; });
      const sw6 = mkSw('IPv6', t.enabled_v6 && !!text(t.host_v6), !text(t.host_v6), v => { t.enabled_v6 = v; });
      h4In.addEventListener('input', () => {
        t.host = h4In.value.trim();
        const cb = sw4.querySelector('input');
        cb.disabled = !t.host;
        if (!t.host) { t.enabled = false; cb.checked = false; }
        else if (!cb.checked) { t.enabled = true; cb.checked = true; }
        updateBlockTargetsCounter();
      });
      h6In.addEventListener('input', () => {
        t.host_v6 = h6In.value.trim();
        const cb = sw6.querySelector('input');
        cb.disabled = !t.host_v6;
        if (!t.host_v6) { t.enabled_v6 = false; cb.checked = false; }
        else if (!cb.checked) { t.enabled_v6 = true; cb.checked = true; }
        updateBlockTargetsCounter();
      });
      toggles.append(sw4, sw6);
      const delBtn = make('button', '删除', 'btn small danger-link');
      delBtn.type = 'button';
      delBtn.addEventListener('click', () => {
        ui.blockDraftTargets.splice(idx, 1);
        renderBlockTargetsDraft();
      });
      foot.append(toggles, delBtn);
      row.append(grid, foot);
    }
    frag.append(row);
  });
  listEl.append(frag);
  updateBlockTargetsCounter();
}
async function openBlockTargetsDialog() {
  if (!ui.blockOverview) {
    try { await loadBlockOverview(); } catch (err) { report(err); return; }
  }
  const src = ui.blockOverview?.config?.targets || ui.blockOverview?.presets || [];
  ui.blockDraftTargets = src.map(t => ({
    name: text(t.name),
    host: text(t.host),
    host_v6: text(t.host_v6),
    port: Number(t.port) || 80,
    enabled: !!t.enabled,
    enabled_v6: !!t.enabled_v6,
    preset: !!t.preset
  }));
  empty($('block-targets-error'), '');
  renderBlockTargetsDraft();
  open('block-targets-dialog');
}
async function saveBlockTargets(triggerAll, btn) {
  if (!btn || btn.disabled) return;
  btn.disabled = true;
  empty($('block-targets-error'), '');
  try {
    const cleaned = ui.blockDraftTargets.map(t => ({
      name: text(t.name),
      host: text(t.host),
      host_v6: text(t.host_v6),
      port: Math.trunc(Number(t.port) || 80),
      enabled: !!t.enabled && !!text(t.host),
      enabled_v6: !!t.enabled_v6 && !!text(t.host_v6),
      preset: !!t.preset
    }));
    const interval = Number($('block-cfg-interval')?.value ?? 21600);
    const res = await api('/api/admin/block/config', {
      body: { enabled: interval > 0, interval, targets: cleaned, trigger_all: triggerAll }
    });
    if (ui.blockOverview) ui.blockOverview.config = res.config;
    close('block-targets-dialog');
    renderBlockPage();
    if (triggerAll) {
      scheduleBlockPostPoll();
      tell(`测试点配置已保存，并向 ${res.triggered || 0} 台已接入机器下发立即检测。`);
    } else {
      tell('IP 封锁检测测试点配置已保存。');
    }
  } catch (err) {
    if (!err.silent) {
      if ($('block-targets-dialog')?.open) empty($('block-targets-error'), err.message);
      else report(err);
    }
  } finally {
    btn.disabled = false;
    updateBlockTargetsCounter();
  }
}
async function triggerBlockNodes(nodeIds, btn, label) {
  const res = nodeIds && nodeIds.length === 1
    ? await api(`/api/admin/nodes/${nodeIds[0]}/block/trigger`, { body: {} })
    : await api('/api/admin/block/trigger', { body: nodeIds ? { node_ids: nodeIds } : {} });
  scheduleBlockPostPoll();
  if (nodeIds && nodeIds.length === 1) {
    tell(`已向 ${label || '目标机器'} 下发 IP 封锁检测指令，约 8～15 秒内更新结果。`);
  } else {
    tell(`已向 ${res.triggered || 0} 台已接入机器下发 IP 封锁全检指令，约 10～20 秒内陆续更新结果。`);
  }
}
document.querySelectorAll('#block-stats [data-block-filter]').forEach(btn => btn.addEventListener('click', () => {
  ui.blockFilter = btn.dataset.blockFilter || 'all';
  renderBlockPage();
}));
$('block-cfg-interval')?.addEventListener('change', async () => {
  const interval = Number($('block-cfg-interval')?.value ?? 21600);
  try {
    const res = await api('/api/admin/block/config', { body: { enabled: interval > 0, interval } });
    if (ui.blockOverview) ui.blockOverview.config = res.config;
    renderBlockPage();
    tell(interval > 0 ? `已更新 IP 封锁自动检测周期为 ${BLOCK_INTERVAL_LABELS.get(interval) || (interval + ' 秒')}。` : '已切换为仅手动触发 IP 封锁检测。');
  } catch (err) { report(err); }
});
$('block-open-targets')?.addEventListener('click', () => openBlockTargetsDialog());
$('block-run-all')?.addEventListener('click', e => busy(e.currentTarget, () => triggerBlockNodes(null, e.currentTarget)));
$('block-detail-retest')?.addEventListener('click', e => {
  const n = nodeById(ui.blockDetailNodeId);
  if (n) busy(e.currentTarget, () => triggerBlockNodes([n.id], e.currentTarget, `「${n.name}」`));
});
$('block-add-target')?.addEventListener('click', () => {
  ui.blockDraftTargets.push({ name: '', host: '', host_v6: '', port: 443, enabled: false, enabled_v6: false, preset: false });
  renderBlockTargetsDraft();
  const listEl = $('block-targets-list');
  const lastInput = listEl?.lastElementChild?.querySelector('input');
  if (lastInput) { lastInput.scrollIntoView({ block: 'nearest' }); lastInput.focus(); }
});
document.querySelectorAll('[data-block-preset]').forEach(btn => btn.addEventListener('click', () => {
  const mode = btn.dataset.blockPreset;
  for (const t of ui.blockDraftTargets) {
    if (!t.preset) continue;
    if (mode === 'default') {
      t.enabled = t.name.startsWith('成都') && !!t.host;
      t.enabled_v6 = t.name.startsWith('四川') && !!t.host_v6;
    } else if (mode === 'bsg') {
      const isBsg = /^(北京|上海|广东)/.test(t.name);
      t.enabled = isBsg && !!t.host;
      t.enabled_v6 = isBsg && !!t.host_v6;
    } else if (mode === 'all-presets') {
      t.enabled = !!t.host;
      t.enabled_v6 = !!t.host_v6;
    }
  }
  renderBlockTargetsDraft();
}));
$('block-targets-save')?.addEventListener('click', e => saveBlockTargets(false, e.currentTarget));
$('block-targets-save-run')?.addEventListener('click', e => saveBlockTargets(true, e.currentTarget));
$('block-detail-dialog')?.addEventListener('close', () => { if (!$('block-detail-dialog').open) ui.blockDetailNodeId = null; });
