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

const toLinear = (c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
const toSrgb = (c) => (c <= 0.0031308 ? c * 12.92 : 1.055 * c ** (1 / 2.4) - 0.055);

// The pages PULSE ships are tinted green down to their greys. Hop's greys are neutral, so every
// greenish or bluish grey becomes the plain one of the same lightness. Real colours (saturated
// greens, chart lines, map levels) stay. Done here rather than in the files, which follow upstream.
function neutralGreys(css) {
  const plain = (r, g, b) => {
    const [lr, lg, lb] = [r, g, b].map((v) => toLinear(v / 255));
    const l = Math.cbrt(0.4122214708 * lr + 0.5363325363 * lg + 0.0514459929 * lb);
    const m = Math.cbrt(0.2119034982 * lr + 0.6806995451 * lg + 0.1073969566 * lb);
    const s = Math.cbrt(0.0883024619 * lr + 0.2817188376 * lg + 0.6299787005 * lb);
    const a = 1.9779984951 * l - 2.428592205 * m + 0.4505937099 * s;
    const bb = 0.0259040371 * l + 0.7827717662 * m - 0.808675766 * s;
    const chroma = Math.hypot(a, bb);
    const hue = (Math.atan2(bb, a) * 180 / Math.PI + 360) % 360;
    if (chroma < 0.004 || chroma > 0.055 || hue < 120 || hue > 240) return null;
    const v = Math.round(toSrgb((0.2104542553 * l + 0.793617785 * m - 0.0040720468 * s) ** 3) * 255);
    return [v, v, Math.max(0, v - 2)];
  };
  return css
    .replace(/#(?:[0-9a-f]{8}|[0-9a-f]{6}|[0-9a-f]{3,4})(?![0-9a-z_-])/gi, (hex) => {
      let h = hex.slice(1);
      if (h.length < 6) h = [...h].map((c) => c + c).join('');
      const grey = plain(...[0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16)));
      return grey ? `#${grey.map((v) => v.toString(16).padStart(2, '0')).join('')}${h.slice(6)}` : hex;
    })
    .replace(/(rgba?\()\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)/gi, (all, open, r, g, b) => {
      const grey = plain(+r, +g, +b);
      return grey ? open + grey.join(',') : all;
    });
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
    ? minifyCss(file === 'design-system.css' ? raw : neutralGreys(raw))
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
