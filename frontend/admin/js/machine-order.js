// ── 机器列表自动 / 手动排序交互与拖拽持久化 ─────────────────────────────
document.addEventListener('click', e => {
  const modeBtn = e.target.closest('[data-node-sort-mode]');
  if (modeBtn) {
    const mode = modeBtn.dataset.nodeSortMode;
    if (mode === ui.nodeSort.mode) return;
    if (mode === 'manual') {
      persistNodeSort({ ...ui.nodeSort, mode: 'manual' }, ui.nodes.map(n => n.id), '已切换为手动排序，可拖动 ⠿ 或点击 ↑↓ 调整顺序。');
    } else {
      persistNodeSort({ ...ui.nodeSort, mode: 'auto' }, null, '已切换为自动排序并同步至前台。');
    }
    return;
  }
  const mvBtn = e.target.closest('[data-node-move]');
  if (mvBtn && !mvBtn.disabled) {
    const id = Number(mvBtn.dataset.nodeId);
    const dir = mvBtn.dataset.nodeMove;
    const vis = filteredNodeItems().map(n => n.id);
    const idx = vis.indexOf(id);
    const targetIdx = dir === 'up' ? idx - 1 : idx + 1;
    if (idx >= 0 && targetIdx >= 0 && targetIdx < vis.length) {
      reorderVisibleAdminNodes(id, vis[targetIdx], dir === 'down');
    }
  }
});
$('node-sort-by')?.addEventListener('change', e => {
  const by = e.target.value;
  if (!NODE_SORT_FIELDS.has(by)) return;
  persistNodeSort({ ...ui.nodeSort, mode: 'auto', by });
});
$('node-sort-dir')?.addEventListener('click', () => {
  const nextDir = ui.nodeSort.dir === 'asc' ? 'desc' : 'asc';
  persistNodeSort({ ...ui.nodeSort, mode: 'auto', dir: nextDir });
});
function clearAdminDragClasses() {
  document.querySelectorAll('#node-rows tr.is-drop-before, #node-rows tr.is-drop-after').forEach(tr => {
    tr.classList.remove('is-drop-before', 'is-drop-after');
  });
}
$('node-rows')?.addEventListener('dragstart', e => {
  const grip = e.target.closest('[data-node-drag-id]');
  if (!grip || ui.nodeSort.mode !== 'manual') return;
  const id = Number(grip.dataset.nodeDragId);
  if (!integer(id)) return;
  ui.nodeDragId = id;
  e.dataTransfer.setData('text/plain', String(id));
  e.dataTransfer.effectAllowed = 'move';
  grip.closest('tr')?.classList.add('is-dragging');
});
$('node-rows')?.addEventListener('dragover', e => {
  if (ui.nodeDragId === null || ui.nodeSort.mode !== 'manual') return;
  const tr = e.target.closest('tr[data-node-id]');
  if (!tr) return;
  e.preventDefault();
  e.dataTransfer.dropEffect = 'move';
  clearAdminDragClasses();
  const rect = tr.getBoundingClientRect();
  tr.classList.add(e.clientY > rect.top + rect.height / 2 ? 'is-drop-after' : 'is-drop-before');
});
$('node-rows')?.addEventListener('drop', e => {
  if (ui.nodeDragId === null || ui.nodeSort.mode !== 'manual') return;
  const tr = e.target.closest('tr[data-node-id]');
  if (!tr) return;
  e.preventDefault();
  const rect = tr.getBoundingClientRect();
  const dstId = Number(tr.dataset.nodeId);
  const srcId = ui.nodeDragId;
  ui.nodeDragId = null;
  clearAdminDragClasses();
  document.querySelectorAll('#node-rows tr.is-dragging').forEach(el => el.classList.remove('is-dragging'));
  if (integer(srcId) && integer(dstId) && srcId !== dstId) {
    reorderVisibleAdminNodes(srcId, dstId, e.clientY > rect.top + rect.height / 2);
  }
});
$('node-rows')?.addEventListener('dragend', () => {
  ui.nodeDragId = null;
  clearAdminDragClasses();
  document.querySelectorAll('#node-rows tr.is-dragging').forEach(el => el.classList.remove('is-dragging'));
});
$('node-rows')?.addEventListener('keydown', e => {
  const grip = e.target.closest('[data-node-drag-id]');
  if (!grip || ui.nodeSort.mode !== 'manual' || !['ArrowUp', 'ArrowDown'].includes(e.key)) return;
  e.preventDefault();
  const id = Number(grip.dataset.nodeDragId);
  const vis = filteredNodeItems().map(n => n.id);
  const idx = vis.indexOf(id);
  const down = e.key === 'ArrowDown';
  const target = vis[idx + (down ? 1 : -1)];
  if (target) {
    reorderVisibleAdminNodes(id, target, down);
    document.querySelector(`[data-node-drag-id="${id}"]`)?.focus();
  }
});
