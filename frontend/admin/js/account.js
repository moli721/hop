// ── 个人中心与密码显示切换 ───────────────────────────────────────────────
// Before the first reply, and after signing out, the page shows the default account.
function accountNames() {
  const username = ui.account?.username || 'admin', display = ui.account?.display_name || '管理员';
  return { username, display, initial: (display !== '管理员' ? display : username).slice(0, 1).toUpperCase() };
}
function updateAccountSidebar() {
  const { username, display, initial } = accountNames();
  $('side-avatar').textContent = initial;
  $('side-user-name').textContent = username;
  $('side-user-role').textContent = display;
  $('nav-account-dot').hidden = !ui.account?.must_change_password;
}

function passwordStrength(pw) {
  if (!pw) return ['', '密码长度 8-128 位'];
  if (pw.length < 8) return [' is-weak', `还需至少 ${8 - pw.length} 位字符`];
  const score = [pw.length >= 12, /[a-z]/.test(pw) && /[A-Z]/.test(pw), /\d/.test(pw), /[^A-Za-z0-9]/.test(pw)].filter(Boolean).length;
  if (score <= 1) return [' is-weak', '强度：弱 · 建议混合大小写字母与数字'];
  if (score === 2) return [' is-mid', '强度：中 · 可增加长度或符号更安全'];
  return [' is-strong', '强度：强 · 安全性良好'];
}
function updatePwMeter() {
  const [cls, label] = passwordStrength($('acc-new-pw').value);
  $('acc-pw-meter').className = 'pw-meter' + cls;
  $('acc-pw-meter-text').textContent = label;
}
$('acc-new-pw').addEventListener('input', updatePwMeter);

const usernameChanged = () => val('acc-username') !== accountNames().username;
function syncUsernamePasswordField() {
  const changed = usernameChanged();
  $('acc-user-pw-wrap').hidden = !changed;
  $('acc-user-cur-pw').required = changed;
  if (!changed) $('acc-user-cur-pw').value = '';
}
$('acc-username').addEventListener('input', syncUsernamePasswordField);

function renderAccount() {
  const { username, display, initial } = accountNames();
  updateAccountSidebar();
  $('acc-init-banner').hidden = !ui.account?.must_change_password;
  $('acc-avatar').textContent = initial;
  $('acc-hero-display').textContent = display;
  $('acc-hero-user').textContent = '@' + username;
  $('acc-hero-updated').textContent = time(ui.account?.updated_at);
  for (const [id, value] of [['acc-display-name', display], ['acc-username', username]]) {
    if (document.activeElement !== $(id)) $(id).value = value;
  }
  syncUsernamePasswordField();
  $('acc-revoke-others').disabled = ui.accountSessions.every(s => s.is_current);
  $('acc-sessions-list').replaceChildren(...ui.accountSessions.map(s => h('div.acc-sess-item' + (s.is_current ? '.is-current' : ''),
    h('div.acc-sess-main',
      h('div.acc-sess-top', h('strong', s.device || '未知设备'), s.is_current && h('span.acc-sess-cur', '当前设备')),
      h('span.acc-sess-meta', `来源 IP：${s.ip || '—'} · 登录于 ${time(s.created_at)}`)),
    h('span.acc-sess-exp', `到期 ${time(s.expires_at)}`))));
}

async function loadAccount() {
  const [data, mcp] = await Promise.all([
    api('/api/admin/account'),
    api('/api/admin/mcp/tokens').catch(() => null),
  ]);
  ui.account = data.account;
  ui.accountSessions = data.sessions;
  renderAccount();
  if (mcp) ui.mcpData = mcp;
  renderMcpPanel();
}

document.addEventListener('click', e => {
  const btn = e.target.closest('[data-toggle-pw]');
  if (!btn) return;
  const input = $(btn.dataset.togglePw), show = input.type === 'password';
  input.type = show ? 'text' : 'password';
  btn.setAttribute('aria-pressed', show);
  btn.setAttribute('aria-label', show ? '隐藏密码' : '显示密码');
});
$('acc-jump-pw').addEventListener('click', () => {
  $('acc-password-card').scrollIntoView({ behavior: 'smooth', block: 'center' });
  $('acc-cur-pw').focus();
});

onSubmit('acc-profile-form', 'acc-profile-save', 'acc-profile-error', async () => {
  const body = { display_name: val('acc-display-name'), username: val('acc-username') };
  if (usernameChanged()) body.current_password = $('acc-user-cur-pw').value || refuse('acc-user-cur-pw', '修改登录账号请输入当前密码。');
  ui.account = (await api('/api/admin/account/profile', { body, inline401: true })).account;
  $('acc-user-cur-pw').value = '';
  $('login-username').value = ui.account.username;
  renderAccount();
  tell('账号资料已更新。');
});

onSubmit('acc-password-form', 'acc-pw-save', 'acc-pw-error', async () => {
  const current_password = $('acc-cur-pw').value || refuse('acc-cur-pw', '请输入当前密码。');
  const new_password = $('acc-new-pw').value;
  if (new_password.length < 8) refuse('acc-new-pw', '新密码长度至少为 8 位。');
  if (new_password !== $('acc-confirm-pw').value) refuse('acc-confirm-pw', '两次输入的新密码不一致。');
  await api('/api/admin/account/password', { body: { current_password, new_password }, inline401: true });
  $('acc-password-form').reset();
  updatePwMeter();
  await loadAccount();
  tell('登录密码已修改，其他设备会话已自动注销。');
});

function showResetPassword(password) {
  $('acc-reset-output').textContent = password;
  $('acc-reset-result').hidden = !password;
}
onSubmit('acc-reset-form', 'acc-reset-submit', 'acc-reset-error', async () => {
  const current_password = $('acc-reset-cur-pw').value || refuse('acc-reset-cur-pw', '请输入当前密码以确认重置。');
  const res = await api('/api/admin/account/reset-password', { body: { current_password }, inline401: true });
  $('acc-reset-form').reset();
  showResetPassword(res.new_password);
  await loadAccount();
  tell('已生成全新随机密码，请立即复制保存。');
});
$('acc-reset-copy').addEventListener('click', () => copyElement($('acc-reset-output'), $('acc-reset-output').textContent, '新随机密码已复制。'));
$('acc-reset-hide').addEventListener('click', () => showResetPassword(''));

onClick('acc-revoke-others', async () => {
  const res = await api('/api/admin/account/sessions/revoke-others', { body: {} });
  ui.account = res.account;
  ui.accountSessions = res.sessions;
  renderAccount();
  tell(res.removed ? `已注销 ${res.removed} 个其他设备会话。` : '当前没有其他设备会话。');
});

// ── MCP 接入 ───────────────────────────────────────────────
// Before the token list has loaded, or if it cannot be, the addresses follow this page's own.
const mcpUrl = (key, path) => ui.mcpData?.endpoints[key] || window.location.origin + path;
const mcpHttpUrl = () => mcpUrl('http_url', '/api/admin/mcp');
const mcpTokenText = () => ui.mcpCreatedPlainToken || '<YOUR_PMCP_TOKEN>';

function mcpClientSnippet() {
  const stdio = ui.mcpTransport === 'stdio', url = mcpHttpUrl(), token = mcpTokenText();
  const script = '/path/to/hop_mcp_stdio.py', auth = `Bearer ${token}`;
  if (ui.mcpClient === 'claude') {
    return stdio
      ? ['Terminal · Claude Code CLI (stdio)', `claude mcp add --transport stdio hop --env HOP_MCP_URL="${url}" --env HOP_MCP_TOKEN="${token}" -- python3 ${script}`]
      : ['Terminal · Claude Code CLI (HTTP)', `claude mcp add --transport http hop "${url}" --header "Authorization: ${auth}"`];
  }
  if (ui.mcpClient === 'codex') {
    return ['~/.codex/config.toml', (stdio ? [
      '[mcp_servers.hop]',
      'command = "python3"',
      `args = ["${script}"]`,
      '',
      '[mcp_servers.hop.env]',
      `HOP_MCP_URL = "${url}"`,
      `HOP_MCP_TOKEN = "${token}"`,
    ] : [
      '[mcp_servers.hop]',
      `url = "${url}"`,
      `http_headers = { "Authorization" = "${auth}" }`,
    ]).join('\n')];
  }
  const cursor = ui.mcpClient === 'cursor';
  const hop = stdio ? { command: 'python3', args: [script], env: { HOP_MCP_URL: url, HOP_MCP_TOKEN: token } }
    : { [cursor ? 'url' : 'serverUrl']: url, headers: { Authorization: auth } };
  return [cursor ? '~/.cursor/mcp.json' : '~/.gemini/antigravity/mcp_config.json', JSON.stringify({ mcpServers: { hop } }, null, 2)];
}

function renderMcpClientConfig() {
  const hasPlain = Boolean(ui.mcpCreatedPlainToken);
  markPicked('mcp-transport', ui.mcpTransport);
  markPicked('mcp-client', ui.mcpClient, 'aria-selected', 'is-active');
  $('acc-mcp-stdio-bar').hidden = ui.mcpTransport !== 'stdio';
  $('acc-mcp-cfg-hint').classList.toggle('is-ready', hasPlain);
  $('acc-mcp-cfg-hint').textContent = hasPlain
    ? '已自动填入上方刚签发的完整密钥（点击「隐藏」明文后将自动恢复为占位符）。'
    : '生成新密钥后将自动填入完整明文；使用已有密钥时请将 <YOUR_PMCP_TOKEN> 替换为您保存的 pmcp_ 密钥。';
  [$('acc-mcp-cfg-file').textContent, $('acc-mcp-cfg-code').textContent] = mcpClientSnippet();
}

function forgetMcpPlainToken() {
  ui.mcpCreatedPlainToken = '';
  ui.mcpCreatedTokenId = null;
}
// The three switches on a token: what is sent, the pill and its tooltip, and the notice after changing it.
const mcpSwitches = {
  'toggle-scope': t => t.scope === 'write'
    ? [{ scope: 'read' }, '读写编排', 'is-write', '点击切换为只读监控权限', '已切换为只读监控权限']
    : [{ scope: 'write' }, '只读监控', 'is-read', '点击切换为读写编排权限', '已切换为读写编排权限'],
  'toggle-ssh': t => t.allow_ssh
    ? [{ allow_ssh: false }, '允许 SSH', 'is-ssh-on', '点击关闭节点远程 SSH 权限', '已关闭节点远程 SSH 权限']
    : [{ allow_ssh: true }, '禁止 SSH', 'is-ssh-off', '点击开启节点远程 SSH 权限', '已开启节点远程 SSH 权限'],
  'toggle-enabled': t => t.enabled
    ? [{ enabled: false }, '已启用', 'is-enabled', '点击立即停用该密钥', '已停用并断开活跃会话']
    : [{ enabled: true }, '已停用', 'is-paused', '点击重新启用该密钥', '已恢复启用'],
};
function mcpTokenRow(t) {
  const isFresh = ui.mcpCreatedTokenId === t.id;
  const update = async (body, path = 'update') => {
    await api(`/api/admin/mcp/tokens/${t.id}/${path}`, { body });
    if (path === 'delete' && isFresh) forgetMcpPlainToken();
    await loadMcpTokens();
  };
  const switches = Object.entries(mcpSwitches).map(([act, describe]) => {
    const [change, label, cls, title, done] = describe(t);
    return h('button.acc-mcp-pill.' + cls, {
      'data-mcp-act': act, 'data-mcp-id': t.id, title,
      click: e => busy(e.currentTarget, async () => { await update(change); tell(`密钥「${t.name}」${done}。`); }),
    }, label);
  });
  const revokeKey = `mcp-revoke-${t.id}`;
  return h('div.acc-mcp-item' + (t.enabled ? '' : '.is-disabled') + (isFresh ? '.is-fresh' : ''), { 'data-mcp-token-row': t.id },
    h('div.acc-mcp-item-main',
      h('div.acc-mcp-item-top', h('strong', t.name), h('code.acc-mcp-prefix', t.token_prefix), isFresh && h('span.acc-mcp-badge', '刚签发'), !t.enabled && h('span.acc-mcp-badge.is-off', '已停用')),
      h('div.acc-mcp-item-meta', h('span', `调用 ${t.call_count} 次`), t.last_tool && h('span', '· 最近工具 ', h('code', t.last_tool)),
        h('span', t.last_used_at ? `· 活跃于 ${time(t.last_used_at)}${t.last_used_ip && ` (${t.last_used_ip})`}` : `· 创建于 ${time(t.created_at)}`))),
    h('div.acc-mcp-item-ops', switches, h('button.btn.small.danger-link.acc-mcp-revoke-btn' + (isArmed(revokeKey) ? '.is-confirming' : ''), {
      'data-mcp-act': 'revoke', 'data-mcp-id': t.id,
      click: e => armOrRun(revokeKey, renderMcpPanel, () => busy(e.currentTarget, async () => { await update({}, 'delete'); tell(`密钥「${t.name}」已吊销。`); })),
    }, isArmed(revokeKey) ? '确认吊销？客户端将立即断开' : '吊销')));
}

function renderMcpPanel() {
  const { tokens = [], stats = {} } = ui.mcpData || {};
  if (ui.mcpData && !tokens.some(t => t.id === ui.mcpCreatedTokenId)) forgetMcpPlainToken();
  $('acc-mcp-http-url').textContent = mcpHttpUrl();
  for (const [id, key] of [['enabled', 'enabled'], ['total', 'total'], ['ssh', 'ssh_enabled'], ['calls', 'total_calls']]) $('acc-mcp-stat-' + id).textContent = stats[key] || 0;
  $('acc-mcp-stat-last').textContent = time(stats.last_used_at);
  $('acc-mcp-ssh-unavail').hidden = ui.mcpData?.ssh_available ?? ui.forwarderEnabled;
  markPicked('mcp-new-scope', ui.mcpNewScope);
  $('acc-mcp-secret-box').hidden = !ui.mcpCreatedPlainToken;
  $('acc-mcp-secret-output').textContent = ui.mcpCreatedPlainToken;
  $('acc-mcp-tokens-list').replaceChildren(...(tokens.length ? tokens.map(mcpTokenRow)
    : [h('div.empty', '暂未签发 MCP 接入密钥。在上方输入备注名称并点击「＋ 生成密钥」，即可一键复制四大 AI 客户端配置。')]));
  renderMcpClientConfig();
}
async function loadMcpTokens() {
  ui.mcpData = await api('/api/admin/mcp/tokens');
  renderMcpPanel();
}

onPick('mcp-new-scope', scope => { ui.mcpNewScope = scope; renderMcpPanel(); });
onPick('mcp-transport', transport => { ui.mcpTransport = transport; renderMcpClientConfig(); });
onPick('mcp-client', client => { ui.mcpClient = client; renderMcpClientConfig(); });

onCopy('acc-mcp-copy-url', 'acc-mcp-http-url', '远程 HTTP MCP 端点地址已复制。');
onCopy('acc-mcp-secret-copy', 'acc-mcp-secret-output', 'MCP 明文密钥已复制。');
onCopy('acc-mcp-copy-cfg', 'acc-mcp-cfg-code', 'AI 客户端 MCP 配置已复制。');
onCopy('acc-mcp-copy-curl', 'acc-mcp-cfg-code', 'stdio 桥接脚本 curl 下载命令已复制。',
  () => `curl -fsSL -H "Authorization: Bearer ${mcpTokenText()}" "${mcpUrl('stdio_download_url', '/api/admin/mcp/stdio.py')}" -o hop_mcp_stdio.py`);
$('acc-mcp-secret-hide').addEventListener('click', () => { forgetMcpPlainToken(); renderMcpPanel(); });
onClick('acc-mcp-dl-stdio', async () => {
  await downloadAdminFile('/api/admin/mcp/stdio.py', 'hop_mcp_stdio.py');
  tell('已开始下载 hop_mcp_stdio.py 本地桥接脚本。');
});

onSubmit('acc-mcp-create-form', 'acc-mcp-create-btn', 'acc-mcp-error', async () => {
  const name = val('acc-mcp-name') || refuse('acc-mcp-name', '请填写密钥备注名称。');
  const res = await api('/api/admin/mcp/tokens', { body: { name, scope: ui.mcpNewScope, allow_ssh: $('acc-mcp-allow-ssh').checked } });
  ui.mcpCreatedPlainToken = res.token;
  ui.mcpCreatedTokenId = res.item.id;
  $('acc-mcp-create-form').reset();
  await loadMcpTokens();
  tell('MCP 接入密钥已签发，请立即复制保存（已自动填入下方客户端配置）。');
});
