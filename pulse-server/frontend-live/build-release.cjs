const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const local = __dirname;
const source = path.resolve(local, 'shared');
const dest = path.resolve(local, 'public');
const temp = fs.mkdtempSync(path.join(local, '.release-'));

function minifyCss(css) {
  let out = '';
  let i = 0;
  const n = css.length;
  let quote = '';
  let pendingSpace = false;
  const tightChars = new Set(['{', '}', ';', ',']);
  while (i < n) {
    const ch = css[i];
    if (quote) {
      out += ch;
      if (ch === '\\' && i + 1 < n) {
        out += css[++i];
      } else if (ch === quote) {
        quote = '';
      }
      i++;
      continue;
    }
    if (ch === '"' || ch === "'") {
      if (pendingSpace && out.length && !tightChars.has(out[out.length - 1])) out += ' ';
      pendingSpace = false;
      quote = ch;
      out += ch;
      i++;
      continue;
    }
    if (ch === '/' && css[i + 1] === '*') {
      i += 2;
      while (i < n && !(css[i] === '*' && css[i + 1] === '/')) i++;
      i += 2;
      continue;
    }
    if (ch <= ' ') {
      pendingSpace = true;
      i++;
      continue;
    }
    if (tightChars.has(ch)) {
      pendingSpace = false;
      if (ch === '}' && out.endsWith(';')) out = out.slice(0, -1);
      out += ch;
      i++;
      continue;
    }
    if (pendingSpace && out.length && !tightChars.has(out[out.length - 1])) {
      out += ' ';
    }
    pendingSpace = false;
    out += ch;
    i++;
  }
  return out.trim() + '\n';
}

function buildJs(src, file) {
  const normalized = src.replace(/\r\n/g, '\n');
  // Compile check guarantees zero syntax regressions before shipping release assets.
  new vm.Script(normalized, { filename: file });
  return normalized;
}

function emitAsset(fromDir, toDir, file) {
  const raw = fs.readFileSync(path.join(fromDir, file), 'utf8');
  const out = file.endsWith('.css')
    ? minifyCss(raw)
    : file.endsWith('.js')
      ? buildJs(raw, file)
      : raw;
  fs.writeFileSync(path.join(toDir, file), out, 'utf8');
}

function shortHash(filePath) {
  return crypto.createHash('sha256').update(fs.readFileSync(filePath)).digest('hex').slice(0, 8);
}

try {
  const assetsDir = path.join(temp, 'assets');
  fs.mkdirSync(assetsDir);
  for (const file of ['theme.js', 'live.js', 'live-observations.js', 'live-monitor.js', 'live.css', 'live-monitor.css', 'live-compare.js', 'live-compare.css', 'design-system.css']) {
    emitAsset(local, assetsDir, file);
  }
  for (const file of ['app.css', 'responsive.css', 'list-upgrade.css', 'route-board.css', 'route-world.css', 'globe.css', 'flag-assets.js', 'globe-land.js', 'world-land.js', 'province-map.js']) {
    emitAsset(source, assetsDir, file);
  }
  const hashes = new Map();
  for (const name of fs.readdirSync(assetsDir)) {
    hashes.set(name, shortHash(path.join(assetsDir, name)));
  }
  let html = fs.readFileSync(path.join(local, 'index.html'), 'utf8').replace(/\r\n/g, '\n');
  html = html.replace(/\/assets\/([A-Za-z0-9._-]+)(?:\?v=[a-f0-9]+)?/g, (m, name) => (
    hashes.has(name) ? `/assets/${name}?v=${hashes.get(name)}` : m
  ));
  html = html.split('\n').map(line => line.trim()).filter(Boolean).join('\n') + '\n';
  fs.writeFileSync(path.join(temp, 'index.html'), html, 'utf8');
  if (fs.existsSync(dest)) {
    if (fs.lstatSync(dest).isSymbolicLink() || fs.realpathSync(dest) !== path.join(fs.realpathSync(local), 'public')) {
      throw Error('Unexpected build output path');
    }
    fs.rmSync(dest, { recursive: true });
  }
  fs.renameSync(temp, dest);
  console.log(dest);
} finally {
  if (fs.existsSync(temp) && fs.realpathSync(temp) === path.join(fs.realpathSync(local), path.basename(temp))) {
    fs.rmSync(temp, { recursive: true });
  }
}
