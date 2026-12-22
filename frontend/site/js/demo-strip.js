(() => {
  const label = document.getElementById('production-summary');
  if (!label) return;
  async function refresh() {
    try {
      const response = await fetch('/api/nodes', { cache: 'no-store', credentials:'omit', redirect:'error' });
      if (!response.ok) throw Error();
      const data = await response.json();
      if (!Array.isArray(data.nodes)) throw Error();
      label.textContent = `真实目录：${data.nodes.length} 台已发布 · ${data.nodes.filter(n => n.status === 'online').length} 台在线`;
    } catch { label.textContent = '真实目录：首页计数暂未加载'; }
  }
  refresh();
  setInterval(refresh, 30000);
})();
