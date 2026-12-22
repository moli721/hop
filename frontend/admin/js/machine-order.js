// ── 手动排序：拖动 ⠿、在 ⠿ 上按 ↑↓，或点行内的两个箭头。机器清单和延迟任务共用 ──
// kind names the data attributes of a table: data-<kind>-id on its rows and arrows, data-<kind>-drag-id and data-<kind>-move.
function sortCell(kind, { id, name }, i, count) {
  const arrow = (dir, sign, label, isEnd) => h('button.node-mv-btn',
    { [`data-${kind}-move`]: dir, [`data-${kind}-id`]: id, disabled: isEnd, title: label + '一位', 'aria-label': `${label} ${name}` }, sign);
  return h('td.cell-sort', h('div.node-sort-ctrl',
    h('button.node-drag-grip', { draggable: 'true', [`data-${kind}-drag-id`]: id, title: '按住拖动调整顺序；聚焦后也可用 ↑↓ 键', 'aria-label': `拖动排序 ${name}` }, '⠿'),
    h('div.node-move-btns', arrow('up', '↑', '上移', i === 0), arrow('down', '↓', '下移', i === count - 1))));
}
// Every way to reorder ends in move(id, idOfAnotherRow, after).
function sortByHand(rowsId, kind, move) {
  const rows = $(rowsId), rowAt = e => e.target.closest(`tr[data-${kind}-id]`), idOf = row => Number(row.getAttribute(`data-${kind}-id`));
  const isLowerHalf = (row, e) => { const box = row.getBoundingClientRect(); return e.clientY > box.top + box.height / 2; };
  let dragged = null;
  const clearMarks = () => rows.querySelectorAll('tr').forEach(row => row.classList.remove('is-drop-before', 'is-drop-after'));
  function finish() {
    dragged?.classList.remove('is-dragging');
    dragged = null;
    clearMarks();
  }
  function step(row, down) {
    const other = down ? row.nextElementSibling : row.previousElementSibling;
    if (other) move(idOf(row), idOf(other), down);
  }
  rows.addEventListener('click', e => {
    const arrow = e.target.closest(`[data-${kind}-move]`);
    if (arrow) step(rowAt(e), arrow.getAttribute(`data-${kind}-move`) === 'down');
  });
  rows.addEventListener('keydown', e => {
    if (!e.target.matches(`[data-${kind}-drag-id]`) || !['ArrowUp', 'ArrowDown'].includes(e.key)) return;
    e.preventDefault();
    const id = idOf(rowAt(e));
    step(rowAt(e), e.key === 'ArrowDown');
    rows.querySelector(`[data-${kind}-drag-id="${id}"]`).focus();
  });
  rows.addEventListener('dragstart', e => {
    if (!e.target.matches(`[data-${kind}-drag-id]`)) return;
    dragged = rowAt(e);
    dragged.classList.add('is-dragging');
    e.dataTransfer.setData('text/plain', idOf(dragged));
    e.dataTransfer.effectAllowed = 'move';
    // A refresh can replace the row during the drag, and then the event no longer reaches the table.
    e.target.addEventListener('dragend', finish, { once: true });
  });
  rows.addEventListener('dragover', e => {
    if (!dragged) return;
    const row = rowAt(e);
    clearMarks();
    if (!row || idOf(row) === idOf(dragged)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    row.classList.add(isLowerHalf(row, e) ? 'is-drop-after' : 'is-drop-before');
  });
  rows.addEventListener('dragleave', e => { if (!rows.contains(e.relatedTarget)) clearMarks(); });
  rows.addEventListener('drop', e => {
    if (!dragged) return;
    e.preventDefault();
    const id = idOf(dragged), row = rowAt(e);
    finish();
    if (row && idOf(row) !== id) move(id, idOf(row), isLowerHalf(row, e));
  });
}
function movedBeside(ids, id, other, after) {
  const rest = ids.filter(x => x !== id);
  rest.splice(rest.indexOf(other) + after, 0, id);
  return rest;
}

function syncNodeSortControls() {
  const { mode, by, dir } = ui.nodeSort, isManual = mode === 'manual';
  markPicked('node-sort-mode', mode);
  $('node-sort-auto-wrap').hidden = isManual;
  $('node-sort-by').value = by;
  $('node-sort-dir').textContent = dir === 'desc' ? '↓ 降序' : '↑ 升序';
  $('node-sort-dir').setAttribute('aria-pressed', dir === 'desc');
  $('node-manual-hint').hidden = $('col-node-sort').hidden = !isManual;
  $('nodes-table').classList.toggle('is-manual-sort', isManual);
}
function showNodeSort(sort, order) {
  const rank = new Map(order.map((id, i) => [id, i]));
  ui.nodeSort = sort;
  ui.nodes = [...ui.nodes].sort((a, b) => (rank.get(a.id) ?? order.length) - (rank.get(b.id) ?? order.length));
  writeAdminSnap('nodes', ui.nodes);
  writeAdminSnap('nodeSort', sort);
  renderNodes();
}
// The server sorts: a manual order shows at once and is only confirmed, an automatic one arrives with the reply.
async function saveNodeSort(change, order = ui.nodes.map(n => n.id), message = '排序已保存并同步至前台。') {
  const run = ++ui.nodeSortRun, before = [ui.nodeSort, ui.nodes.map(n => n.id)];
  const sort = { ...ui.nodeSort, mode: 'auto', ...change };
  showNodeSort(sort, order);
  try {
    const saved = await api('/api/admin/nodes/sort', { body: sort.mode === 'manual' ? { ...sort, order } : sort });
    if (run !== ui.nodeSortRun) return;
    if (String(saved.order) !== String(ui.nodes.map(n => n.id))) showNodeSort(saved.node_sort, saved.order);
    tell(message);
  } catch (err) {
    if (run === ui.nodeSortRun) showNodeSort(...before);
    report(err);
  }
}
onPick('node-sort-mode', mode => {
  if (mode !== ui.nodeSort.mode) saveNodeSort({ mode }, undefined, mode === 'manual' ? '已切换为手动排序，可拖动 ⠿ 或点击 ↑↓ 调整顺序。' : '已切换为自动排序并同步至前台。');
});
$('node-sort-by').addEventListener('change', e => saveNodeSort({ by: e.target.value }));
$('node-sort-dir').addEventListener('click', () => saveNodeSort({ dir: ui.nodeSort.dir === 'asc' ? 'desc' : 'asc' }));
sortByHand('node-rows', 'node', (id, other, after) => {
  // Machines hidden by the filters keep their places.
  const shown = filteredNodeItems().map(n => n.id), reordered = movedBeside(shown, id, other, after);
  saveNodeSort({ mode: 'manual' }, ui.nodes.map(n => shown.includes(n.id) ? reordered.shift() : n.id), '手动排序已保存并同步至前台。');
});
