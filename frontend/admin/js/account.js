// ── 个人中心与密码显示切换 ───────────────────────────────────────────────
function updateAccountSidebar() {
  const acc = ui.account;
  const uname = text(acc?.username) || 'admin';
  const dname = text(acc?.display_name) || '管理员';
  const avatarChar = (dname && dname !== '管理员' ? dname : uname).slice(0, 1).toUpperCase() || 'A';
  if ($('side-avatar')) $('side-avatar').textContent = avatarChar;
  if ($('side-user-name')) $('side-user-name').textContent = uname;
  if ($('side-user-role')) $('side-user-role').textContent = dname;
  if ($('nav-account-dot')) $('nav-account-dot').hidden = !acc?.must_change_password;
}

function evaluatePasswordStrength(pw) {
  if (!pw) return { cls: '', label: '密码长度 8-128 位' };
  if (pw.length < 8) return { cls: 'is-weak', label: `还需至少 ${8 - pw.length} 位字符` };
  let score = 0;
  if (pw.length >= 12) score++;
  if (/[a-z]/.test(pw) && /[A-Z]/.test(pw)) score++;
  if (/\d/.test(pw)) score++;
  if (/[^A-Za-z0-9]/.test(pw)) score++;
  if (score <= 1) return { cls: 'is-weak', label: '强度：弱 · 建议混合大小写字母与数字' };
  if (score === 2) return { cls: 'is-mid', label: '强度：中 · 可增加长度或符号更安全' };
  return { cls: 'is-strong', label: '强度：强 · 安全性良好' };
}

function updatePwMeter() {
  const meter = $('acc-pw-meter'), txt = $('acc-pw-meter-text'), inp = $('acc-new-pw');
  if (!meter || !txt || !inp) return;
  const res = evaluatePasswordStrength(inp.value);
  meter.className = 'pw-meter' + (res.cls ? ' ' + res.cls : '');
  txt.textContent = res.label;
}

function syncUsernamePasswordField() {
  const wrap = $('acc-user-pw-wrap'), inp = $('acc-username'), pw = $('acc-user-cur-pw');
  if (!wrap || !inp) return;
  const cur = text(ui.account?.username) || 'admin';
  const changed = inp.value.trim() !== cur;
  wrap.hidden = !changed;
  if (pw) {
    pw.required = changed;
    if (!changed) pw.value = '';
  }
}

function renderAccount() {
  const acc = ui.account || { username: 'admin', display_name: '管理员', must_change_password: false, active_sessions: 0 };
  updateAccountSidebar();
  const uname = text(acc.username) || 'admin';
  const dname = text(acc.display_name) || '管理员';
  const avatarChar = (dname && dname !== '管理员' ? dname : uname).slice(0, 1).toUpperCase() || 'A';
  if ($('acc-init-banner')) $('acc-init-banner').hidden = !acc.must_change_password;
  if ($('acc-avatar')) $('acc-avatar').textContent = avatarChar;
  if ($('acc-hero-display')) $('acc-hero-display').textContent = dname;
  if ($('acc-hero-user')) $('acc-hero-user').textContent = '@' + uname;
  if ($('acc-hero-updated')) $('acc-hero-updated').textContent = time(acc.updated_at);
  if ($('acc-display-name') && document.activeElement !== $('acc-display-name')) $('acc-display-name').value = dname;
  if ($('acc-username') && document.activeElement !== $('acc-username')) $('acc-username').value = uname;
  syncUsernamePasswordField();

  const list = $('acc-sessions-list');
  if (list) {
    list.replaceChildren();
    const sessions = Array.isArray(ui.accountSessions) ? ui.accountSessions : [];
    const others = sessions.filter(s => !s.is_current).length;
    if ($('acc-revoke-others')) $('acc-revoke-others').disabled = others === 0;
    if (sessions.length) {
      const frag = document.createDocumentFragment();
      for (const s of sessions) {
        const item = make('div', undefined, 'acc-sess-item' + (s.is_current ? ' is-current' : ''));
        const main = make('div', undefined, 'acc-sess-main');
        const top = make('div', undefined, 'acc-sess-top');
        top.append(make('strong', text(s.device) || '未知设备'));
        if (s.is_current) top.append(make('span', '当前设备', 'acc-sess-cur'));
        const meta = make('span', `来源 IP：${text(s.ip) || '—'} · 登录于 ${time(s.created_at)}`, 'acc-sess-meta');
        main.append(top, meta);
        const exp = make('span', `到期 ${time(s.expires_at)}`, 'acc-sess-exp');
        item.append(main, exp);
        frag.append(item);
      }
      list.append(frag);
    }
  }
}

function renderBranding(branding) {
  if (!branding || typeof branding !== 'object') return;
  ui.branding = branding;
  if ($('brand-site-name')) $('brand-site-name').value = text(branding.site_name) || 'Hop';
  if ($('brand-deck-enabled')) $('brand-deck-enabled').checked = branding.deck_enabled !== false;
  if ($('brand-deck-title')) $('brand-deck-title').value = text(branding.deck_title) || '实时脉冲';
  if ($('brand-deck-tag1')) $('brand-deck-tag1').value = text(branding.deck_tag1) || '自建节点';
  if ($('brand-deck-tag2')) $('brand-deck-tag2').value = text(branding.deck_tag2) || '网络探针';
  if ($('brand-deck-bubble')) $('brand-deck-bubble').value = text(branding.deck_bubble) || '仅供参考';
  if ($('acc-branding-error')) { $('acc-branding-error').hidden = true; $('acc-branding-error').textContent = ''; }
}

function mcpResolvedEndpoints() {
  const ep = ui.mcpData?.endpoints || {};
  const fallbackOrigin = window.location.origin;
  return {
    httpUrl: text(ep.http_url) || `${fallbackOrigin}/api/admin/mcp`,
    aliasHttpUrl: text(ep.alias_http_url) || `${fallbackOrigin}/api/mcp`,
    stdioDownloadUrl: text(ep.stdio_download_url) || `${fallbackOrigin}/api/admin/mcp/stdio.py`,
  };
}

function buildMcpClientSnippet(client, transport, httpUrl, tokenVal) {
  const stdioScript = '/path/to/hop_mcp_stdio.py';
  if (client === 'claude') {
    if (transport === 'stdio') {
      return {
        label: 'Terminal · Claude Code CLI (stdio)',
        code: `claude mcp add --transport stdio hop --env HOP_MCP_URL="${httpUrl}" --env HOP_MCP_TOKEN="${tokenVal}" -- python3 ${stdioScript}`,
      };
    }
    return {
      label: 'Terminal · Claude Code CLI (HTTP)',
      code: `claude mcp add --transport http hop "${httpUrl}" --header "Authorization: Bearer ${tokenVal}"`,
    };
  }
  if (client === 'codex') {
    if (transport === 'stdio') {
      return {
        label: '~/.codex/config.toml',
        code: [
          '[mcp_servers.hop]',
          'command = "python3"',
          `args = ["${stdioScript}"]`,
          '',
          '[mcp_servers.hop.env]',
          `HOP_MCP_URL = "${httpUrl}"`,
          `HOP_MCP_TOKEN = "${tokenVal}"`,
        ].join('\n'),
      };
    }
    return {
      label: '~/.codex/config.toml',
      code: [
        '[mcp_servers.hop]',
        `url = "${httpUrl}"`,
        `http_headers = { "Authorization" = "Bearer ${tokenVal}" }`,
      ].join('\n'),
    };
  }
  if (client === 'cursor') {
    if (transport === 'stdio') {
      return {
        label: '~/.cursor/mcp.json',
        code: JSON.stringify({
          mcpServers: {
            'hop': {
              command: 'python3',
              args: [stdioScript],
              env: { HOP_MCP_URL: httpUrl, HOP_MCP_TOKEN: tokenVal },
            },
          },
        }, null, 2),
      };
    }
    return {
      label: '~/.cursor/mcp.json',
      code: JSON.stringify({
        mcpServers: {
          'hop': {
            url: httpUrl,
            headers: { Authorization: `Bearer ${tokenVal}` },
          },
        },
      }, null, 2),
    };
  }
  if (transport === 'stdio') {
    return {
      label: '~/.gemini/antigravity/mcp_config.json',
      code: JSON.stringify({
        mcpServers: {
          'hop': {
            command: 'python3',
            args: [stdioScript],
            env: { HOP_MCP_URL: httpUrl, HOP_MCP_TOKEN: tokenVal },
          },
        },
      }, null, 2),
    };
  }
  return {
    label: '~/.gemini/antigravity/mcp_config.json',
    code: JSON.stringify({
      mcpServers: {
        'hop': {
          serverUrl: httpUrl,
          headers: { Authorization: `Bearer ${tokenVal}` },
        },
      },
    }, null, 2),
  };
}

function renderMcpClientConfig() {
  const { httpUrl } = mcpResolvedEndpoints();
  const hasPlain = Boolean(ui.mcpCreatedPlainToken);
  const tok = hasPlain ? ui.mcpCreatedPlainToken : '<YOUR_PMCP_TOKEN>';
  for (const btn of document.querySelectorAll('[data-mcp-transport]')) {
    const active = btn.dataset.mcpTransport === ui.mcpTransport;
    btn.classList.toggle('on', active);
    btn.setAttribute('aria-pressed', String(active));
  }
  for (const btn of document.querySelectorAll('[data-mcp-client]')) {
    const active = btn.dataset.mcpClient === ui.mcpClient;
    btn.classList.toggle('is-active', active);
    btn.setAttribute('aria-selected', String(active));
  }
  if ($('acc-mcp-stdio-bar')) $('acc-mcp-stdio-bar').hidden = ui.mcpTransport !== 'stdio';
  const hintEl = $('acc-mcp-cfg-hint');
  if (hintEl) {
    hintEl.classList.toggle('is-ready', hasPlain);
    hintEl.textContent = hasPlain
      ? '已自动填入上方刚签发的完整密钥（点击「隐藏」明文后将自动恢复为占位符）。'
      : '生成新密钥后将自动填入完整明文；使用已有密钥时请将 <YOUR_PMCP_TOKEN> 替换为您保存的 pmcp_ 密钥。';
  }
  const snippet = buildMcpClientSnippet(ui.mcpClient, ui.mcpTransport, httpUrl, tok);
  if ($('acc-mcp-cfg-file')) $('acc-mcp-cfg-file').textContent = snippet.label;
  if ($('acc-mcp-cfg-code')) $('acc-mcp-cfg-code').textContent = snippet.code;
}

function renderMcpPanel() {
  if (!$('acc-mcp-panel')) return;
  const { httpUrl } = mcpResolvedEndpoints();
  if ($('acc-mcp-http-url')) $('acc-mcp-http-url').textContent = httpUrl;
  const tokens = Array.isArray(ui.mcpData?.tokens) ? ui.mcpData.tokens : [];
  if (ui.mcpCreatedTokenId !== null && ui.mcpData && !tokens.some(t => t.id === ui.mcpCreatedTokenId)) {
    ui.mcpCreatedPlainToken = '';
    ui.mcpCreatedTokenId = null;
  }
  const rawStats = ui.mcpData?.stats;
  const totalCount = Number.isFinite(rawStats?.total) ? rawStats.total : tokens.length;
  const enabledCount = Number.isFinite(rawStats?.enabled) ? rawStats.enabled : tokens.filter(t => t.enabled).length;
  const sshCount = Number.isFinite(rawStats?.ssh_enabled) ? rawStats.ssh_enabled : tokens.filter(t => t.enabled && t.allow_ssh).length;
  const totalCalls = Number.isFinite(rawStats?.total_calls) ? rawStats.total_calls : tokens.reduce((acc, t) => acc + (Number(t.call_count) || 0), 0);
  const latestUsed = rawStats?.last_used_at ?? tokens.reduce((mx, t) => (Number(t.last_used_at) > mx ? Number(t.last_used_at) : mx), 0);

  if ($('acc-mcp-stat-enabled')) $('acc-mcp-stat-enabled').textContent = String(enabledCount);
  if ($('acc-mcp-stat-total')) $('acc-mcp-stat-total').textContent = String(totalCount);
  if ($('acc-mcp-stat-ssh')) $('acc-mcp-stat-ssh').textContent = String(sshCount);
  if ($('acc-mcp-stat-calls')) $('acc-mcp-stat-calls').textContent = String(totalCalls);
  if ($('acc-mcp-stat-last')) $('acc-mcp-stat-last').textContent = latestUsed ? time(latestUsed) : '—';

  const sshAvailable = ui.mcpData ? ui.mcpData.ssh_available !== false : ui.forwarderEnabled;
  if ($('acc-mcp-ssh-unavail')) $('acc-mcp-ssh-unavail').hidden = sshAvailable;

  for (const btn of document.querySelectorAll('[data-mcp-new-scope]')) {
    const active = btn.dataset.mcpNewScope === ui.mcpNewScope;
    btn.classList.toggle('on', active);
    btn.setAttribute('aria-pressed', String(active));
  }

  const hasPlain = Boolean(ui.mcpCreatedPlainToken);
  if ($('acc-mcp-secret-box')) $('acc-mcp-secret-box').hidden = !hasPlain;
  if ($('acc-mcp-secret-output')) $('acc-mcp-secret-output').textContent = ui.mcpCreatedPlainToken;

  const list = $('acc-mcp-tokens-list');
  if (list) {
    list.replaceChildren();
    if (!tokens.length) {
      list.append(make('div', '暂未签发 MCP 接入密钥。在上方输入备注名称并点击「＋ 生成密钥」，即可一键复制四大 AI 客户端配置。', 'empty'));
    } else {
      const frag = document.createDocumentFragment();
      for (const t of tokens) {
        const isFresh = ui.mcpCreatedTokenId === t.id && hasPlain;
        const item = make('div', undefined, 'acc-mcp-item' + (!t.enabled ? ' is-disabled' : '') + (isFresh ? ' is-fresh' : ''));
        item.dataset.mcpTokenRow = String(t.id);

        const main = make('div', undefined, 'acc-mcp-item-main');
        const top = make('div', undefined, 'acc-mcp-item-top');
        top.append(make('strong', text(t.name) || `密钥 #${t.id}`));
        top.append(make('code', text(t.token_prefix) || 'pmcp_••••', 'acc-mcp-prefix'));
        if (isFresh) top.append(make('span', '刚签发', 'acc-mcp-badge'));
        if (!t.enabled) top.append(make('span', '已停用', 'acc-mcp-badge is-off'));

        const meta = make('div', undefined, 'acc-mcp-item-meta');
        meta.append(make('span', `调用 ${Number(t.call_count) || 0} 次`));
        if (text(t.last_tool)) {
          const toolWrap = make('span', '· 最近工具 ');
          toolWrap.append(make('code', text(t.last_tool)));
          meta.append(toolWrap);
        }
        const activeStr = t.last_used_at
          ? `· 活跃于 ${time(t.last_used_at)}${text(t.last_used_ip) ? ` (${text(t.last_used_ip)})` : ''}`
          : `· 创建于 ${time(t.created_at)}`;
        meta.append(make('span', activeStr));
        main.append(top, meta);

        const ops = make('div', undefined, 'acc-mcp-item-ops');
        const isWrite = t.scope === 'write';
        const scopeBtn = make('button', isWrite ? '读写编排' : '只读监控', 'acc-mcp-pill ' + (isWrite ? 'is-write' : 'is-read'));
        scopeBtn.type = 'button';
        scopeBtn.dataset.mcpAct = 'toggle-scope';
        scopeBtn.dataset.mcpId = String(t.id);
        scopeBtn.title = isWrite ? '点击切换为只读监控权限' : '点击切换为读写编排权限';

        const sshOn = Boolean(t.allow_ssh);
        const sshBtn = make('button', sshOn ? '允许 SSH' : '禁止 SSH', 'acc-mcp-pill ' + (sshOn ? 'is-ssh-on' : 'is-ssh-off'));
        sshBtn.type = 'button';
        sshBtn.dataset.mcpAct = 'toggle-ssh';
        sshBtn.dataset.mcpId = String(t.id);
        sshBtn.title = sshOn ? '点击关闭节点远程 SSH 权限' : '点击开启节点远程 SSH 权限';

        const enOn = Boolean(t.enabled);
        const enBtn = make('button', enOn ? '已启用' : '已停用', 'acc-mcp-pill ' + (enOn ? 'is-enabled' : 'is-paused'));
        enBtn.type = 'button';
        enBtn.dataset.mcpAct = 'toggle-enabled';
        enBtn.dataset.mcpId = String(t.id);
        enBtn.title = enOn ? '点击立即停用该密钥' : '点击重新启用该密钥';

        const confirming = isArmed(`mcp-revoke-${t.id}`);
        const revBtn = make('button', confirming ? '确认吊销？客户端将立即断开' : '吊销', 'btn small danger-link acc-mcp-revoke-btn' + (confirming ? ' is-confirming' : ''));
        revBtn.type = 'button';
        revBtn.dataset.mcpAct = 'revoke';
        revBtn.dataset.mcpId = String(t.id);

        ops.append(scopeBtn, sshBtn, enBtn, revBtn);
        item.append(main, ops);
        frag.append(item);
      }
      list.append(frag);
    }
  }
  renderMcpClientConfig();
}

async function loadMcpTokens() {
  const res = await api('/api/admin/mcp/tokens');
  ui.mcpData = res;
  renderMcpPanel();
  return res;
}

async function loadAccount() {
  const [data, mcpRes] = await Promise.all([
    api('/api/admin/account'),
    api('/api/admin/mcp/tokens').catch(() => null),
  ]);
  if (data.account) ui.account = data.account;
  ui.accountSessions = Array.isArray(data.sessions) ? data.sessions : [];
  renderAccount();
  if (mcpRes) ui.mcpData = mcpRes;
  renderMcpPanel();
}

$('acc-branding-form')?.addEventListener('submit', e => {
  e.preventDefault();
  const errEl = $('acc-branding-error');
  if (errEl) { errEl.hidden = true; errEl.textContent = ''; }
  busy($('acc-branding-save'), async () => {
    try {
      const payload = {
        site_name: ($('brand-site-name')?.value || '').trim(),
        deck_enabled: Boolean($('brand-deck-enabled')?.checked),
        deck_title: ($('brand-deck-title')?.value || '').trim(),
        deck_tag1: ($('brand-deck-tag1')?.value || '').trim(),
        deck_tag2: ($('brand-deck-tag2')?.value || '').trim(),
        deck_bubble: ($('brand-deck-bubble')?.value || '').trim(),
      };
      const res = await api('/api/admin/branding', { body: payload });
      if (res.branding) renderBranding(res.branding);
      tell('站点品牌已保存，公开页已更新。');
    } catch (err) {
      if (errEl) { errEl.textContent = err.message; errEl.hidden = false; }
      throw err;
    }
  });
});

document.addEventListener('click', e => {
  const btn = e.target.closest('[data-toggle-pw]');
  if (!btn) return;
  const inp = $(btn.dataset.togglePw);
  if (!inp) return;
  const show = inp.type === 'password';
  inp.type = show ? 'text' : 'password';
  btn.setAttribute('aria-pressed', String(show));
  btn.setAttribute('aria-label', show ? '隐藏密码' : '显示密码');
});

$('acc-username')?.addEventListener('input', syncUsernamePasswordField);
$('acc-new-pw')?.addEventListener('input', updatePwMeter);
$('acc-jump-pw')?.addEventListener('click', () => {
  $('acc-password-card')?.scrollIntoView({ behavior: 'smooth', block: 'center' });
  $('acc-cur-pw')?.focus();
});

$('acc-profile-form')?.addEventListener('submit', e => {
  e.preventDefault();
  busy($('acc-profile-save'), async () => {
    empty($('acc-profile-error'), '');
    const display_name = ($('acc-display-name')?.value || '').trim();
    const username = ($('acc-username')?.value || '').trim();
    const curUser = text(ui.account?.username) || 'admin';
    const body = { display_name, username };
    if (username !== curUser) {
      const curPw = $('acc-user-cur-pw')?.value || '';
      if (!curPw) { empty($('acc-profile-error'), '修改登录账号请输入当前密码。'); $('acc-user-cur-pw')?.focus(); return; }
      body.current_password = curPw;
    }
    try {
      const res = await api('/api/admin/account/profile', { body, inline401: true });
      if (res.account) ui.account = res.account;
      if ($('acc-user-cur-pw')) $('acc-user-cur-pw').value = '';
      if ($('login-username') && ui.account?.username) $('login-username').value = ui.account.username;
      renderAccount();
      tell('账号资料已更新。');
    } catch (err) {
      empty($('acc-profile-error'), err?.message || '保存失败。');
    }
  });
});

$('acc-password-form')?.addEventListener('submit', e => {
  e.preventDefault();
  busy($('acc-pw-save'), async () => {
    empty($('acc-pw-error'), '');
    const current_password = $('acc-cur-pw')?.value || '';
    const new_password = $('acc-new-pw')?.value || '';
    const confirm_pw = $('acc-confirm-pw')?.value || '';
    if (!current_password) { empty($('acc-pw-error'), '请输入当前密码。'); $('acc-cur-pw')?.focus(); return; }
    if (new_password.length < 8) { empty($('acc-pw-error'), '新密码长度至少为 8 位。'); $('acc-new-pw')?.focus(); return; }
    if (new_password !== confirm_pw) { empty($('acc-pw-error'), '两次输入的新密码不一致。'); $('acc-confirm-pw')?.focus(); return; }
    try {
      const res = await api('/api/admin/account/password', { body: { current_password, new_password }, inline401: true });
      if (res.account) ui.account = res.account;
      $('acc-password-form').reset();
      updatePwMeter();
      await loadAccount();
      tell('登录密码已修改，其他设备会话已自动注销。');
    } catch (err) {
      empty($('acc-pw-error'), err?.message || '修改密码失败。');
    }
  });
});

$('acc-reset-form')?.addEventListener('submit', e => {
  e.preventDefault();
  busy($('acc-reset-submit'), async () => {
    empty($('acc-reset-error'), '');
    const current_password = $('acc-reset-cur-pw')?.value || '';
    if (!current_password) { empty($('acc-reset-error'), '请输入当前密码以确认重置。'); $('acc-reset-cur-pw')?.focus(); return; }
    try {
      const res = await api('/api/admin/account/reset-password', { body: { current_password }, inline401: true });
      if (res.account) ui.account = res.account;
      $('acc-reset-form').reset();
      if ($('acc-reset-output')) $('acc-reset-output').textContent = res.new_password || '';
      if ($('acc-reset-result')) $('acc-reset-result').hidden = !res.new_password;
      await loadAccount();
      tell('已生成全新随机密码，请立即复制保存。');
    } catch (err) {
      empty($('acc-reset-error'), err?.message || '重置密码失败。');
    }
  });
});

$('acc-reset-copy')?.addEventListener('click', () => copyElement($('acc-reset-output'), $('acc-reset-output').textContent, '新随机密码已复制。'));
$('acc-reset-hide')?.addEventListener('click', () => {
  if ($('acc-reset-output')) $('acc-reset-output').textContent = '';
  if ($('acc-reset-result')) $('acc-reset-result').hidden = true;
});
$('acc-revoke-others')?.addEventListener('click', e => busy(e.currentTarget, async () => {
  const res = await api('/api/admin/account/sessions/revoke-others', { body: {} });
  if (res.account) ui.account = res.account;
  if (Array.isArray(res.sessions)) ui.accountSessions = res.sessions;
  renderAccount();
  tell(res.removed ? `已注销 ${res.removed} 个其他设备会话。` : '当前没有其他设备会话。');
}));

document.querySelectorAll('[data-mcp-new-scope]').forEach(btn => btn.addEventListener('click', () => {
  const scope = btn.dataset.mcpNewScope === 'write' ? 'write' : 'read';
  if (ui.mcpNewScope === scope) return;
  ui.mcpNewScope = scope;
  renderMcpPanel();
}));

document.querySelectorAll('[data-mcp-transport]').forEach(btn => btn.addEventListener('click', () => {
  const mode = btn.dataset.mcpTransport === 'stdio' ? 'stdio' : 'http';
  if (ui.mcpTransport === mode) return;
  ui.mcpTransport = mode;
  renderMcpClientConfig();
}));

document.querySelectorAll('[data-mcp-client]').forEach(btn => btn.addEventListener('click', () => {
  const client = text(btn.dataset.mcpClient) || 'antigravity';
  if (ui.mcpClient === client) return;
  ui.mcpClient = client;
  renderMcpClientConfig();
}));

$('acc-mcp-copy-url')?.addEventListener('click', async e => {
  const btn = e.currentTarget;
  const { httpUrl } = mcpResolvedEndpoints();
  await copyElement($('acc-mcp-http-url'), httpUrl, '远程 HTTP MCP 端点地址已复制。');
  flashCopied(btn, '复制地址');
});

$('acc-mcp-secret-copy')?.addEventListener('click', async e => {
  const btn = e.currentTarget;
  const val = text($('acc-mcp-secret-output')?.textContent);
  if (!val) return;
  await copyElement($('acc-mcp-secret-output'), val, 'MCP 明文密钥已复制。');
  flashCopied(btn, '复制密钥');
});

$('acc-mcp-secret-hide')?.addEventListener('click', () => {
  ui.mcpCreatedPlainToken = '';
  ui.mcpCreatedTokenId = null;
  renderMcpPanel();
});

$('acc-mcp-dl-stdio')?.addEventListener('click', e => busy(e.currentTarget, async () => {
  await downloadAdminFile('/api/admin/mcp/stdio.py', 'hop_mcp_stdio.py');
  tell('已开始下载 hop_mcp_stdio.py 本地桥接脚本。');
}));

$('acc-mcp-copy-curl')?.addEventListener('click', async e => {
  const btn = e.currentTarget;
  const { stdioDownloadUrl } = mcpResolvedEndpoints();
  const tok = ui.mcpCreatedPlainToken || '<YOUR_PMCP_TOKEN>';
  const cmd = `curl -fsSL -H "Authorization: Bearer ${tok}" "${stdioDownloadUrl}" -o hop_mcp_stdio.py`;
  await copyElement($('acc-mcp-cfg-code'), cmd, 'stdio 桥接脚本 curl 下载命令已复制。');
  flashCopied(btn, '复制 curl 下载命令');
});

$('acc-mcp-copy-cfg')?.addEventListener('click', async e => {
  const btn = e.currentTarget;
  const code = $('acc-mcp-cfg-code')?.textContent || '';
  if (!code) return;
  await copyElement($('acc-mcp-cfg-code'), code, 'AI 客户端 MCP 配置已复制。');
  flashCopied(btn, '复制配置');
});

$('acc-mcp-create-form')?.addEventListener('submit', e => {
  e.preventDefault();
  busy($('acc-mcp-create-btn'), async () => {
    empty($('acc-mcp-error'), '');
    const name = ($('acc-mcp-name')?.value || '').trim();
    if (!name) {
      empty($('acc-mcp-error'), '请填写密钥备注名称。');
      $('acc-mcp-name')?.focus();
      return;
    }
    const payload = {
      name,
      scope: ui.mcpNewScope === 'write' ? 'write' : 'read',
      allow_ssh: Boolean($('acc-mcp-allow-ssh')?.checked),
    };
    try {
      const res = await api('/api/admin/mcp/tokens', { body: payload });
      ui.mcpCreatedPlainToken = text(res.token);
      ui.mcpCreatedTokenId = integer(res.item?.id) ? res.item.id : null;
      if ($('acc-mcp-name')) $('acc-mcp-name').value = '';
      if ($('acc-mcp-allow-ssh')) $('acc-mcp-allow-ssh').checked = false;
      await loadMcpTokens();
      tell('MCP 接入密钥已签发，请立即复制保存（已自动填入下方客户端配置）。');
    } catch (err) {
      empty($('acc-mcp-error'), err?.message || '签发 MCP 密钥失败。');
    }
  });
});

$('acc-mcp-tokens-list')?.addEventListener('click', e => {
  const btn = e.target.closest('[data-mcp-act]');
  if (!btn) return;
  const act = btn.dataset.mcpAct;
  const id = Number(btn.dataset.mcpId);
  if (!integer(id)) return;
  const tokens = Array.isArray(ui.mcpData?.tokens) ? ui.mcpData.tokens : [];
  const item = tokens.find(t => t.id === id);
  if (!item) return;

  if (act === 'revoke') {
    armOrRun(`mcp-revoke-${id}`, renderMcpPanel, () => busy(btn, async () => {
      await api(`/api/admin/mcp/tokens/${id}/delete`, { body: {} });
      if (ui.mcpCreatedTokenId === id) {
        ui.mcpCreatedPlainToken = '';
        ui.mcpCreatedTokenId = null;
      }
      await loadMcpTokens();
      tell(`密钥「${item.name}」已吊销。`);
    }));
    return;
  }

  let patch = null;
  let msg = '';
  if (act === 'toggle-scope') {
    const nextScope = item.scope === 'write' ? 'read' : 'write';
    patch = { scope: nextScope };
    msg = `密钥「${item.name}」已切换为${nextScope === 'write' ? '读写编排' : '只读监控'}权限。`;
  } else if (act === 'toggle-ssh') {
    const nextSsh = !item.allow_ssh;
    patch = { allow_ssh: nextSsh };
    msg = `密钥「${item.name}」已${nextSsh ? '开启' : '关闭'}节点远程 SSH 权限。`;
  } else if (act === 'toggle-enabled') {
    const nextEn = !item.enabled;
    patch = { enabled: nextEn };
    msg = `密钥「${item.name}」已${nextEn ? '恢复启用' : '停用并断开活跃会话'}。`;
  }
  if (!patch) return;
  busy(btn, async () => {
    await api(`/api/admin/mcp/tokens/${id}/update`, { body: patch });
    await loadMcpTokens();
    tell(msg);
  });
});
