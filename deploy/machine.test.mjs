// Adds this Linux machine to a Hop of its own the way a person would, uses it, and takes it out again:
// the install command, a relay route, a proxy node with a subscription, the terminal, a reinstall and the uninstall.
// It changes the machine it runs on (packages, services, root's authorized_keys): only for throwaway ones.
// Needs root, systemd, sshd, docker, nginx and openssl. Usage: node deploy/machine.test.mjs [image]
import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import http from 'node:http';
import { setTimeout as sleep } from 'node:timers/promises';
import { fileURLToPath } from 'node:url';

const ORIGIN = 'https://hop.test', DATA = '/var/lib/hop-machine-test', PASSWORD = 'machine-test-password';
const sh = command => execFileSync('sh', ['-c', command], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'inherit'], maxBuffer: 1 << 26 });
const image = process.argv[2] || 'hop:test';

if (!process.env.NODE_EXTRA_CA_CERTS) {
  prepare();
  process.exit(spawnSync(process.execPath, [fileURLToPath(import.meta.url), image],
    { stdio: 'inherit', env: { ...process.env, NODE_EXTRA_CA_CERTS: '/usr/local/share/ca-certificates/hop-test.crt' } }).status ?? 1);
}

/** Gives Hop an HTTPS address this machine trusts, as a reverse proxy in front of it would. */
function prepare() {
  mkdirSync(DATA, { recursive: true });
  sh(`openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj /CN=hop.test -addext subjectAltName=DNS:hop.test \
    -keyout ${DATA}/tls.key -out /usr/local/share/ca-certificates/hop-test.crt 2>/dev/null
    update-ca-certificates >/dev/null
    grep -q hop.test /etc/hosts || echo '127.0.0.1 hop.test' >> /etc/hosts`);
  writeFileSync('/etc/nginx/conf.d/hop-test.conf', `server {
    listen 127.0.0.1:443 ssl;
    server_name hop.test;
    ssl_certificate /usr/local/share/ca-certificates/hop-test.crt;
    ssl_certificate_key ${DATA}/tls.key;
    location / {
      proxy_pass http://127.0.0.1:8080;
      proxy_http_version 1.1;
      proxy_buffering off;
      proxy_read_timeout 300s;
      proxy_set_header Host $host;
      proxy_set_header X-Real-IP $remote_addr;
      proxy_set_header X-Forwarded-Proto $scheme;
      proxy_set_header Upgrade $http_upgrade;
      proxy_set_header Connection $http_connection;
    }
  }\n`);
  sh('systemctl start ssh; systemctl restart nginx || { journalctl -u nginx -n 20 --no-pager >&2; ss -ltnp >&2; exit 1; }');
}

let cookie = '';
async function api(method, path, body, headers = {}) {
  const response = await fetch(ORIGIN + path, {
    method, headers: { Origin: ORIGIN, Cookie: cookie, 'Content-Type': 'application/json', ...headers }, body: body && JSON.stringify(body),
  });
  const text = await response.text();
  assert(response.ok, `${method} ${path}: HTTP ${response.status} ${text.slice(0, 400)}`);
  const cookies = response.headers.getSetCookie();
  if (cookies.length) cookie = cookies.map(line => line.split(';')[0]).join('; ');
  return text && JSON.parse(text);
}
const forwarding = (method, path, body) => api(method, '/api/admin/forwarding' + path, body);

/** Asks again and again until the answer is something. */
async function until(what, seconds, ask) {
  let last;
  for (const end = Date.now() + seconds * 1000; Date.now() < end; await sleep(1000)) {
    try {
      const answer = await ask();
      if (answer) return answer;
      last = answer;
    } catch (err) { last = err.message; }
  }
  throw new Error(`${what}: not within ${seconds} s (${last})`);
}
async function step(name, run) {
  const started = Date.now();
  const result = await run();
  console.log(`PASS ${name} (${((Date.now() - started) / 1000).toFixed(1)} s)`);
  return result;
}

const machine = async () => (await api('GET', '/api/admin/nodes')).nodes[0];
const connected = async () => {
  const node = await machine();
  const agent = node && (await forwarding('GET', '/agents'))[node.id];
  return node?.status === 'online' && node.forwarding?.status === 'online' && agent?.online && node;
};
const relayed = async () => (await fetch('http://127.0.0.1:21000/')).text();

/** Types into the browser terminal and returns what the shell printed. */
function terminal(id, line, wanted) {
  return new Promise((resolve, reject) => {
    const socket = new WebSocket(`wss://hop.test/api/admin/forwarding/nodes/${id}/console`, { headers: { Origin: ORIGIN, Cookie: cookie } });
    let seen = '';
    const timer = setTimeout(() => reject(new Error('terminal: ' + seen)), 20000);
    socket.binaryType = 'arraybuffer';
    socket.onopen = () => {
      socket.send(JSON.stringify({ cols: 100, rows: 30 }));
      socket.send(new TextEncoder().encode(line + '\n'));
    };
    socket.onmessage = ({ data }) => {
      seen += typeof data === 'string' ? data : new TextDecoder().decode(data);
      if (!seen.includes(wanted)) return;
      clearTimeout(timer);
      socket.close();
      resolve();
    };
    socket.onerror = () => { clearTimeout(timer); reject(new Error('terminal refused: ' + seen)); };
  });
}

async function main() {
  sh(`docker rm -f hop-machine-test >/dev/null 2>&1 || true
    docker run -d --name hop-machine-test --network host -v ${DATA}/data:/data \
      -e HOP_BIND=127.0.0.1 -e HOP_PUBLIC_URL=${ORIGIN} -e HOP_ADMIN_PASSWORD=${PASSWORD} ${image}`);
  await step('Hop starts and lets the admin in', async () => {
    await until('start', 60, async () => (await fetch(ORIGIN + '/healthz')).ok);
    await api('POST', '/api/admin/session', { username: 'admin', password: PASSWORD });
  });

  // sshd is only reachable from this machine itself, so say so, as for a machine behind NAT.
  const { command } = await api('POST', '/api/admin/enrollments', { name: 'machine', forwarding_config: { host: '127.0.0.1' } });
  const node = await step('one command adds the machine with forwarding', async () => {
    console.log(sh(command));
    return until('machine online', 90, connected);
  });

  const landing = http.createServer((_, res) => res.end('landed'.padEnd(200000, '.'))).listen(9000, '127.0.0.1');
  const route = await step('a saved route is deployed and carries traffic', async () => {
    const saved = await forwarding('POST', '/routes', {
      name: 'relay', target: '127.0.0.1:9000', protocol: 'tcp', node_ids: [node.id], entry_port: 21000,
      enabled: true, listen_ipv6: false, quota_bytes: null, quota_reset_day: 1,
    });
    await until('route up', 60, async () => (await relayed()).startsWith('landed'));
    assert.equal((await forwarding('POST', `/routes/${saved.id}/verify`)).proven, true);
    await until('traffic counted', 180, async () => {
      await relayed();
      const counted = (await forwarding('GET', '/traffic'))[saved.id];
      return counted && counted.bytes_in + counted.bytes_out > 200000;
    });
    return saved;
  });

  const user = await step('a proxy node runs and its subscription reads', async () => {
    const created = await forwarding('POST', '/singbox/users', {
      node_id: node.id, name: 'proxy', protocol: 'ss2022', cipher: '2022-blake3-aes-128-gcm', port: 22000,
      quota_bytes: 0, access_days: 0, upload_limit_mbps: 0, download_limit_mbps: 0, public_host: 'proxy.example.com',
    });
    await until('proxy listening', 60, () => sh('ss -lnt').includes(':22000'));
    assert.match((await forwarding('GET', `/singbox/users/${created.id}/export`)).link, /^ss:\/\/.*proxy\.example\.com:22000/);
    const { token } = await forwarding('POST', '/subscriptions', { name: 'phone', user_ids: [created.id] });
    const clash = await (await fetch(`${ORIGIN}/sub/${token}?format=clash`)).text();
    assert.match(clash, /proxy\.example\.com/);
    return created;
  });

  await step('the terminal needs the password and gives a root shell', async () => {
    await assert.rejects(terminal(node.id, 'id -un', 'root'));
    await forwarding('POST', '/console/unlock', { password: PASSWORD });
    await terminal(node.id, 'echo "$(id -un)-$((6 * 7))"', 'root-42');
  });

  await step('an assistant can run a command', async () => {
    const { token } = await api('POST', '/api/admin/mcp/tokens', { name: 'test', scope: 'write', allow_ssh: true });
    const answer = await api('POST', '/api/admin/mcp', {
      jsonrpc: '2.0', id: 1, method: 'tools/call', params: { name: 'hop_ssh_exec', arguments: { node_id: node.id, command: 'echo $((6 * 7)); exit 3' } },
    }, { Authorization: `Bearer ${token}`, Accept: 'application/json, text/event-stream' });
    const text = JSON.stringify(answer);
    assert(text.includes('42') && /exit_code\D+3/.test(text), text);
  });

  await step('the reinstall command brings everything back', async () => {
    const again = await api('POST', `/api/admin/nodes/${node.id}/enrollment`, {});
    console.log(sh(again.command));
    await sleep(3000);
    const back = await until('machine back', 90, connected);
    assert.equal(back.id, node.id);
    assert((await relayed()).startsWith('landed'));
    await forwarding('POST', `/nodes/${node.id}/probe`);
  });

  await step('forwarding survives a restart of Hop', async () => {
    sh('docker restart -t 20 hop-machine-test');
    assert((await relayed()).startsWith('landed'));
    await until('machine back', 90, connected);
  });

  await step('deleting cleans the machine up', async () => {
    await forwarding('DELETE', `/singbox/users/${user.id}`);
    await forwarding('DELETE', `/routes/${route.id}`);
    await until('relay gone', 60, async () => !(await forwarding('GET', '/routes/state')).deleting_ids.length);
    await assert.rejects(relayed());
    await api('POST', `/api/admin/nodes/${node.id}/delete`, { confirm: true, cleanup_forwarding: true });
    assert.equal(sh("systemctl list-units --all --plain --no-legend 'hop-forwarder-*'").trim(), '');
    console.log(sh(`curl -fsS ${ORIGIN}/uninstall-agent.sh | sh -s -- --system --node ${node.id} ${ORIGIN}`));
    console.log(sh(`curl -fsS ${ORIGIN}/uninstall-forwarding.sh | sh`));
    for (const path of ['/opt/hop-agent', '/etc/hop-forwarder', '/usr/local/bin/realm', '/usr/local/bin/hop-forwarder-agent']) assert(!existsSync(path), path);
    assert(!readFileSync('/root/.ssh/authorized_keys', 'utf8').includes('hop-forwarder-'));
  });
  landing.close();
  landing.closeAllConnections();
}

try { await main(); } catch (err) {
  console.error(err);
  console.error(sh('docker logs --tail 60 hop-machine-test 2>&1; journalctl -n 40 --no-pager -u hop-agent -u hop-forwarder-agent 2>&1 || true'));
  process.exit(1);
}
