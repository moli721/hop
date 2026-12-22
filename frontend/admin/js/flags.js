const SVG_NS = 'http://www.w3.org/2000/svg';
const COUNTRY_LABELS = {
  US: '美国', JP: '日本', HK: '香港', TW: '台湾', SG: '新加坡', KR: '韩国',
  GB: '英国', DE: '德国', FR: '法国', NL: '荷兰', CA: '加拿大', AU: '澳大利亚',
  CN: '中国大陆', MO: '澳门', MY: '马来西亚', TH: '泰国', VN: '越南', ID: '印度尼西亚',
  PH: '菲律宾', IN: '印度', RU: '俄罗斯', CH: '瑞士', IT: '意大利', ES: '西班牙',
  SE: '瑞典', FI: '芬兰', NO: '挪威', DK: '丹麦', PL: '波兰', AT: '奥地利',
  IE: '爱尔兰', LU: '卢森堡', BE: '比利时', CZ: '捷克', RO: '罗马尼亚', BG: '保加利亚',
  TR: '土耳其', AE: '阿联酋', IL: '以色列', ZA: '南非', BR: '巴西', MX: '墨西哥',
  AR: '阿根廷', CL: '智利', NZ: '新西兰', UA: '乌克兰', KZ: '哈萨克斯坦', PT: '葡萄牙',
  GR: '希腊', HU: '匈牙利', SK: '斯洛伐克', LV: '拉脱维亚', LT: '立陶宛', EE: '爱沙尼亚',
  IS: '冰岛', KH: '柬埔寨', PK: '巴基斯坦', BD: '孟加拉国', SA: '沙特阿拉伯', EG: '埃及'
};
const COUNTRY_NAME_MAP = Object.fromEntries(Object.entries(COUNTRY_LABELS).map(([k, v]) => [v, k]));
const COUNTRY_KEYWORDS = [
  ['US', /美国|洛杉矶|圣何塞|西雅图|纽约|达拉斯|芝加哥|硅谷|迈阿密|美西|美东|los angeles|san jose|seattle|new york|dallas|silicon|united states|usa/i],
  ['DE', /德国|法兰克福|柏林|慕尼黑|纽伦堡|frankfurt|berlin|munich|germany/i],
  ['HK', /香港|hong\s*kong/i],
  ['JP', /日本|东京|大阪|tokyo|osaka|japan/i],
  ['SG', /新加坡|singapore/i],
  ['TW', /台湾|台北|高雄|taiwan|taipei/i],
  ['KR', /韩国|首尔|釜山|korea|seoul/i],
  ['GB', /英国|伦敦|曼彻斯特|london|uk\b|united kingdom|britain/i],
  ['NL', /荷兰|阿姆斯特丹|amsterdam|netherlands/i],
  ['FR', /法国|巴黎|马赛|paris|france/i],
  ['CA', /加拿大|多伦多|温哥华|蒙特利尔|toronto|vancouver|canada/i],
  ['AU', /澳大利亚|澳洲|悉尼|墨尔本|sydney|melbourne|australia/i],
  ['CN', /中国|北京|上海|广州|深圳|成都|杭州|南京|武汉|china/i],
  ['RU', /俄罗斯|莫斯科|圣彼得堡|伯力|moscow|russia/i],
  ['CH', /瑞士|苏黎世|日内瓦|zurich|switzerland/i],
  ['IT', /意大利|米兰|罗马|milan|italy/i],
  ['ES', /西班牙|马德里|巴塞罗那|madrid|spain/i],
  ['SE', /瑞典|斯德哥尔摩|stockholm|sweden/i],
  ['FI', /芬兰|赫尔辛基|helsinki|finland/i],
  ['NO', /挪威|奥斯陆|oslo|norway/i],
  ['PL', /波兰|华沙|warsaw|poland/i],
  ['AT', /奥地利|维也纳|vienna|austria/i],
  ['IE', /爱尔兰|都柏林|dublin|ireland/i],
  ['LU', /卢森堡|luxembourg/i],
  ['BE', /比利时|布鲁塞尔|belgium/i],
  ['TR', /土耳其|伊斯坦布尔|istanbul|turkey|türkiye/i],
  ['BR', /巴西|圣保罗|brazil|sao paulo/i],
  ['IN', /印度|孟买|班加罗尔|mumbai|india/i],
  ['VN', /越南|河内|胡志明|vietnam/i],
  ['MY', /马来西亚|吉隆坡|malaysia/i],
  ['TH', /泰国|曼谷|thailand/i],
  ['ID', /印尼|印度尼西亚|雅加达|indonesia/i],
  ['PH', /菲律宾|马尼拉|philippines/i],
  ['AE', /阿联酋|迪拜|dubai|uae/i],
  ['NZ', /新西兰|奥克兰|new zealand/i],
  ['UA', /乌克兰|基辅|ukraine/i],
  ['MO', /澳门|macau|macao/i]
];
function resolveCountryCode(n) {
  const geoCode = text(n?.geo?.country_code).toUpperCase();
  if (/^[A-Z]{2}$/.test(geoCode)) return geoCode;
  const grp = text(n?.group_name);
  if (COUNTRY_NAME_MAP[grp]) return COUNTRY_NAME_MAP[grp];
  const loc = text(n?.location);
  const head = loc.match(/^([A-Za-z]{2})(?:\b|[\s·/_-])/);
  if (head) {
    const code = head[1].toUpperCase();
    if (COUNTRY_LABELS[code]) return code;
  }
  const combined = `${loc} ${grp} ${text(n?.geo?.country)}`;
  for (const [code, re] of COUNTRY_KEYWORDS) {
    if (re.test(combined)) return code;
  }
  if (/^[A-Za-z]{2}$/.test(grp)) return grp.toUpperCase();
  return '';
}
function svgEl(tag, attrs = {}, ...children) {
  const e = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  e.append(...children);
  return e;
}
function hStripes(svg, colors) {
  const h = 20 / colors.length;
  colors.forEach((c, i) => svg.append(svgEl('rect', { x: 0, y: (i * h).toFixed(2), width: 28, height: (h + 0.2).toFixed(2), fill: c })));
}
function vStripes(svg, colors) {
  const w = 28 / colors.length;
  colors.forEach((c, i) => svg.append(svgEl('rect', { x: (i * w).toFixed(2), y: 0, width: (w + 0.2).toFixed(2), height: 20, fill: c })));
}
function nordicCross(svg, bg, outer, inner) {
  svg.append(svgEl('rect', { width: 28, height: 20, fill: bg }));
  if (outer) {
    svg.append(svgEl('rect', { x: 7.5, y: 0, width: 5, height: 20, fill: outer }));
    svg.append(svgEl('rect', { x: 0, y: 7.5, width: 28, height: 5, fill: outer }));
  }
  svg.append(svgEl('rect', { x: 8.5, y: 0, width: 3, height: 20, fill: inner }));
  svg.append(svgEl('rect', { x: 0, y: 8.5, width: 28, height: 3, fill: inner }));
}
function miniUnionJack(svg, w = 14, h = 10) {
  svg.append(svgEl('rect', { width: w, height: h, fill: '#0b2c7a' }));
  svg.append(svgEl('path', { d: `M0 0L${w} ${h}M${w} 0L0 ${h}`, stroke: '#fff', 'stroke-width': 2.2 }));
  svg.append(svgEl('path', { d: `M0 0L${w} ${h}M${w} 0L0 ${h}`, stroke: '#cf142b', 'stroke-width': 1 }));
  svg.append(svgEl('rect', { x: (w / 2 - 1.6).toFixed(1), y: 0, width: 3.2, height: h, fill: '#fff' }));
  svg.append(svgEl('rect', { x: 0, y: (h / 2 - 1.6).toFixed(1), width: w, height: 3.2, fill: '#fff' }));
  svg.append(svgEl('rect', { x: (w / 2 - 0.9).toFixed(1), y: 0, width: 1.8, height: h, fill: '#cf142b' }));
  svg.append(svgEl('rect', { x: 0, y: (h / 2 - 0.9).toFixed(1), width: w, height: 1.8, fill: '#cf142b' }));
}
const FLAG_DRAWERS = {
  DE: s => hStripes(s, ['#1b1e23', '#dd1d24', '#f8c313']),
  NL: s => hStripes(s, ['#ae1c28', '#ffffff', '#21468b']),
  LU: s => hStripes(s, ['#ed2939', '#ffffff', '#00a1de']),
  RU: s => hStripes(s, ['#ffffff', '#0039a6', '#d52b1e']),
  AT: s => hStripes(s, ['#ed2939', '#ffffff', '#ed2939']),
  HU: s => hStripes(s, ['#cd2a3e', '#ffffff', '#436f4d']),
  BG: s => hStripes(s, ['#ffffff', '#00966e', '#d62612']),
  EE: s => hStripes(s, ['#0072ce', '#1b1e23', '#ffffff']),
  LT: s => hStripes(s, ['#fdb913', '#006a44', '#c1272d']),
  PL: s => hStripes(s, ['#ffffff', '#dc143c']),
  ID: s => hStripes(s, ['#ce1126', '#ffffff']),
  UA: s => hStripes(s, ['#0057b7', '#ffd700']),
  FR: s => vStripes(s, ['#0055a4', '#ffffff', '#ef4135']),
  IT: s => vStripes(s, ['#009246', '#ffffff', '#ce2b37']),
  IE: s => vStripes(s, ['#169b62', '#ffffff', '#ff883e']),
  BE: s => vStripes(s, ['#1b1e23', '#fae042', '#ed2939']),
  RO: s => vStripes(s, ['#002b7f', '#fcd116', '#ce1126']),
  SE: s => nordicCross(s, '#006aa7', null, '#fecc00'),
  FI: s => nordicCross(s, '#ffffff', null, '#003580'),
  DK: s => nordicCross(s, '#c60c30', null, '#ffffff'),
  NO: s => nordicCross(s, '#ba0c2f', '#ffffff', '#00205b'),
  IS: s => nordicCross(s, '#02529c', '#ffffff', '#dc1e35'),
  US: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#ffffff' }));
    for (let i = 0; i < 7; i++) s.append(svgEl('rect', { x: 0, y: (i * 20 / 13 * 2).toFixed(2), width: 28, height: (20 / 13).toFixed(2), fill: '#c62839' }));
    s.append(svgEl('rect', { width: 12.6, height: 10.8, fill: '#1d3c78' }));
    for (let r = 0; r < 4; r++) for (let c = 0; c < 5; c++) s.append(svgEl('circle', { cx: (1.5 + c * 2.4).toFixed(1), cy: (1.6 + r * 2.5).toFixed(1), r: 0.55, fill: '#ffffff' }));
  },
  GB: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#0b2c7a' }));
    s.append(svgEl('path', { d: 'M0 0L28 20M28 0L0 20', stroke: '#fff', 'stroke-width': 4 }));
    s.append(svgEl('path', { d: 'M0 0L28 20M28 0L0 20', stroke: '#cf142b', 'stroke-width': 1.8 }));
    s.append(svgEl('rect', { x: 11.2, y: 0, width: 5.6, height: 20, fill: '#fff' }));
    s.append(svgEl('rect', { x: 0, y: 7.2, width: 28, height: 5.6, fill: '#fff' }));
    s.append(svgEl('rect', { x: 12.3, y: 0, width: 3.4, height: 20, fill: '#cf142b' }));
    s.append(svgEl('rect', { x: 0, y: 8.3, width: 28, height: 3.4, fill: '#cf142b' }));
  },
  JP: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#ffffff' }));
    s.append(svgEl('circle', { cx: 14, cy: 10, r: 5.4, fill: '#d61f38' }));
  },
  CN: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#de2910' }));
    s.append(svgEl('polygon', { points: '5.2,2.6 6,5 8.5,5 6.5,6.4 7.2,8.8 5.2,7.3 3.2,8.8 3.9,6.4 1.9,5 4.4,5', fill: '#ffde00' }));
    for (const [cx, cy] of [[10.2, 2.7], [11.6, 4.7], [11.5, 7.2], [10.1, 9.2]]) s.append(svgEl('circle', { cx, cy, r: 0.85, fill: '#ffde00' }));
  },
  HK: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#d71a2b' }));
    for (let i = 0; i < 5; i++) {
      const a = (i * 72 - 90) * Math.PI / 180;
      const cx = (14 + Math.cos(a) * 3.1).toFixed(2), cy = (10 + Math.sin(a) * 3.1).toFixed(2);
      s.append(svgEl('ellipse', { cx, cy, rx: 1.5, ry: 2.5, fill: '#ffffff', transform: `rotate(${i * 72 + 18} ${cx} ${cy})` }));
    }
    s.append(svgEl('circle', { cx: 14, cy: 10, r: 1.1, fill: '#d71a2b' }));
  },
  TW: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#de212a' }));
    s.append(svgEl('rect', { width: 14, height: 10, fill: '#00287a' }));
    s.append(svgEl('circle', { cx: 7, cy: 5, r: 2.8, fill: '#ffffff' }));
    s.append(svgEl('circle', { cx: 7, cy: 5, r: 2.1, fill: '#00287a' }));
    s.append(svgEl('circle', { cx: 7, cy: 5, r: 1.7, fill: '#ffffff' }));
  },
  MO: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#00785e' }));
    s.append(svgEl('ellipse', { cx: 14, cy: 11.4, rx: 4.2, ry: 2.4, fill: '#ffffff' }));
    s.append(svgEl('ellipse', { cx: 14, cy: 10, rx: 1.8, ry: 3.1, fill: '#ffffff' }));
    for (const [cx, cy] of [[10.5, 5.8], [12.2, 4.6], [14, 4.2], [15.8, 4.6], [17.5, 5.8]]) s.append(svgEl('circle', { cx, cy, r: 0.7, fill: '#ffde00' }));
  },
  SG: s => {
    hStripes(s, ['#ef3340', '#ffffff']);
    s.append(svgEl('circle', { cx: 6.2, cy: 5, r: 3.1, fill: '#ffffff' }));
    s.append(svgEl('circle', { cx: 7.4, cy: 5, r: 2.6, fill: '#ef3340' }));
    for (const [cx, cy] of [[9.8, 3.2], [11.4, 4.4], [10.8, 6.3], [8.8, 6.3], [8.2, 4.4]]) s.append(svgEl('circle', { cx, cy, r: 0.65, fill: '#ffffff' }));
  },
  KR: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#ffffff' }));
    s.append(svgEl('path', { d: 'M14 5.4A4.6 4.6 0 0 1 18.6 10A2.3 2.3 0 0 1 14 10A2.3 2.3 0 0 0 9.4 10A4.6 4.6 0 0 1 14 5.4Z', fill: '#cd2e3a' }));
    s.append(svgEl('path', { d: 'M14 14.6A4.6 4.6 0 0 1 9.4 10A2.3 2.3 0 0 1 14 10A2.3 2.3 0 0 0 18.6 10A4.6 4.6 0 0 1 14 14.6Z', fill: '#0047a0' }));
    for (const d of ['M4.8 4.4L7.8 2.4M5.6 5.5L8.6 3.5', 'M20.2 2.4L23.2 4.4M19.4 3.5L22.4 5.5', 'M4.8 15.6L7.8 17.6M5.6 14.5L8.6 16.5', 'M20.2 17.6L23.2 15.6M19.4 16.5L22.4 14.5']) {
      s.append(svgEl('path', { d, stroke: '#1b1e23', 'stroke-width': 1 }));
    }
  },
  CA: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#ffffff' }));
    s.append(svgEl('rect', { x: 0, y: 0, width: 7, height: 20, fill: '#d80621' }));
    s.append(svgEl('rect', { x: 21, y: 0, width: 7, height: 20, fill: '#d80621' }));
    s.append(svgEl('polygon', { points: '14,4.2 15.2,7.5 17.6,6.8 16.4,9.8 18.6,10.8 15.5,12.2 15.8,14 14.4,13.6 14.4,16.2 13.6,16.2 13.6,13.6 12.2,14 12.5,12.2 9.4,10.8 11.6,9.8 10.4,6.8 12.8,7.5', fill: '#d80621' }));
  },
  AU: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#00247d' }));
    miniUnionJack(s, 13.5, 9.6);
    for (const [cx, cy, r] of [[7, 14.8, 1.5], [21.5, 4.5, 0.9], [24.2, 8.8, 0.9], [21.5, 15.2, 1.1], [18.8, 9.6, 0.9], [23.2, 11.8, 0.65]]) s.append(svgEl('circle', { cx, cy, r, fill: '#ffffff' }));
  },
  NZ: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#00247d' }));
    miniUnionJack(s, 13.5, 9.6);
    for (const [cx, cy] of [[21.2, 4.5], [24.2, 8.8], [21.2, 15.2], [18.4, 9.5]]) {
      s.append(svgEl('circle', { cx, cy, r: 1.35, fill: '#ffffff' }));
      s.append(svgEl('circle', { cx, cy, r: 0.9, fill: '#cc142b' }));
    }
  },
  CH: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#d52b1e' }));
    s.append(svgEl('rect', { x: 12, y: 4.5, width: 4, height: 11, fill: '#ffffff' }));
    s.append(svgEl('rect', { x: 8.5, y: 8, width: 11, height: 4, fill: '#ffffff' }));
  },
  ES: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#aa151b' }));
    s.append(svgEl('rect', { x: 0, y: 5, width: 28, height: 10, fill: '#f1bf00' }));
    s.append(svgEl('rect', { x: 6.2, y: 7.4, width: 3.4, height: 5.2, rx: 1, fill: '#aa151b' }));
  },
  PT: s => {
    s.append(svgEl('rect', { width: 11, height: 20, fill: '#006600' }));
    s.append(svgEl('rect', { x: 11, y: 0, width: 17, height: 20, fill: '#ff0000' }));
    s.append(svgEl('circle', { cx: 11, cy: 10, r: 3.2, fill: '#ffcc00' }));
    s.append(svgEl('rect', { x: 9.7, y: 8.4, width: 2.6, height: 3.2, rx: 0.8, fill: '#ff0000' }));
  },
  CZ: s => {
    hStripes(s, ['#ffffff', '#d7141a']);
    s.append(svgEl('polygon', { points: '0,0 13.5,10 0,20', fill: '#11457e' }));
  },
  TR: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#e30a17' }));
    s.append(svgEl('circle', { cx: 11.2, cy: 10, r: 4.6, fill: '#ffffff' }));
    s.append(svgEl('circle', { cx: 12.6, cy: 10, r: 3.7, fill: '#e30a17' }));
    s.append(svgEl('polygon', { points: '17.6,7.6 18.2,9.3 20,9.3 18.6,10.3 19.1,12 17.6,11 16.1,12 16.6,10.3 15.2,9.3 17,9.3', fill: '#ffffff' }));
  },
  BR: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#009c3b' }));
    s.append(svgEl('polygon', { points: '14,2.4 25.2,10 14,17.6 2.8,10', fill: '#ffdf00' }));
    s.append(svgEl('circle', { cx: 14, cy: 10, r: 3.8, fill: '#002776' }));
    s.append(svgEl('path', { d: 'M10.4 9.2Q14 8.2 17.6 10.6', stroke: '#ffffff', 'stroke-width': 0.9, fill: 'none' }));
  },
  MX: s => {
    vStripes(s, ['#006847', '#ffffff', '#ce1126']);
    s.append(svgEl('circle', { cx: 14, cy: 10, r: 2.1, fill: '#8c5a2b' }));
  },
  AR: s => {
    hStripes(s, ['#74acdf', '#ffffff', '#74acdf']);
    s.append(svgEl('circle', { cx: 14, cy: 10, r: 2.2, fill: '#f6b40e' }));
  },
  CL: s => {
    hStripes(s, ['#ffffff', '#d52b1e']);
    s.append(svgEl('rect', { width: 10, height: 10, fill: '#0039a6' }));
    s.append(svgEl('circle', { cx: 5, cy: 5, r: 1.8, fill: '#ffffff' }));
  },
  IN: s => {
    hStripes(s, ['#ff9933', '#ffffff', '#138808']);
    s.append(svgEl('circle', { cx: 14, cy: 10, r: 2.4, fill: 'none', stroke: '#000080', 'stroke-width': 1 }));
    s.append(svgEl('circle', { cx: 14, cy: 10, r: 0.7, fill: '#000080' }));
  },
  VN: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#da251d' }));
    s.append(svgEl('polygon', { points: '14,4.2 15.4,8.4 19.8,8.4 16.2,11 17.6,15.2 14,12.6 10.4,15.2 11.8,11 8.2,8.4 12.6,8.4', fill: '#ffff00' }));
  },
  TH: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#a51931' }));
    s.append(svgEl('rect', { x: 0, y: 3.3, width: 28, height: 13.4, fill: '#ffffff' }));
    s.append(svgEl('rect', { x: 0, y: 6.6, width: 28, height: 6.8, fill: '#2d2a4a' }));
  },
  MY: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#ffffff' }));
    for (let i = 0; i < 7; i++) s.append(svgEl('rect', { x: 0, y: (i * 20 / 14 * 2).toFixed(2), width: 28, height: (20 / 14).toFixed(2), fill: '#cc0001' }));
    s.append(svgEl('rect', { width: 13.5, height: 11.4, fill: '#010066' }));
    s.append(svgEl('circle', { cx: 5.5, cy: 5.7, r: 3.1, fill: '#ffcc00' }));
    s.append(svgEl('circle', { cx: 6.7, cy: 5.7, r: 2.5, fill: '#010066' }));
    s.append(svgEl('circle', { cx: 9.8, cy: 5.7, r: 1.5, fill: '#ffcc00' }));
  },
  PH: s => {
    hStripes(s, ['#0038a8', '#ce1126']);
    s.append(svgEl('polygon', { points: '0,0 12.5,10 0,20', fill: '#ffffff' }));
    s.append(svgEl('circle', { cx: 4.5, cy: 10, r: 2.2, fill: '#fcd116' }));
  },
  AE: s => {
    hStripes(s, ['#00732f', '#ffffff', '#1b1e23']);
    s.append(svgEl('rect', { x: 0, y: 0, width: 7.5, height: 20, fill: '#ff0000' }));
  },
  IL: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#ffffff' }));
    s.append(svgEl('rect', { x: 0, y: 2.4, width: 28, height: 2.6, fill: '#0038b8' }));
    s.append(svgEl('rect', { x: 0, y: 15, width: 28, height: 2.6, fill: '#0038b8' }));
    s.append(svgEl('polygon', { points: '14,6.4 17.1,11.8 10.9,11.8', fill: 'none', stroke: '#0038b8', 'stroke-width': 0.9 }));
    s.append(svgEl('polygon', { points: '14,13.6 17.1,8.2 10.9,8.2', fill: 'none', stroke: '#0038b8', 'stroke-width': 0.9 }));
  },
  GR: s => {
    s.append(svgEl('rect', { width: 28, height: 20, fill: '#0d5eaf' }));
    for (let i = 1; i < 9; i += 2) s.append(svgEl('rect', { x: 0, y: (i * 20 / 9).toFixed(2), width: 28, height: (20 / 9).toFixed(2), fill: '#ffffff' }));
    s.append(svgEl('rect', { width: 11.2, height: 11.2, fill: '#0d5eaf' }));
    s.append(svgEl('rect', { x: 4.5, y: 0, width: 2.2, height: 11.2, fill: '#ffffff' }));
    s.append(svgEl('rect', { x: 0, y: 4.5, width: 11.2, height: 2.2, fill: '#ffffff' }));
  },
  ZA: s => {
    hStripes(s, ['#e03c31', '#001489']);
    s.append(svgEl('path', { d: 'M0 0L12.5 10L0 20M12.5 10H28', stroke: '#ffffff', 'stroke-width': 6.4, fill: 'none' }));
    s.append(svgEl('path', { d: 'M0 0L12.5 10L0 20M12.5 10H28', stroke: '#007749', 'stroke-width': 4, fill: 'none' }));
    s.append(svgEl('polygon', { points: '0,3.2 8.2,10 0,16.8', fill: '#1b1e23', stroke: '#ffb81c', 'stroke-width': 1.2 }));
  }
};
function buildFlagElement(n) {
  const code = resolveCountryCode(n);
  const label = code ? (COUNTRY_LABELS[code] ? `${COUNTRY_LABELS[code]} (${code})` : code) : '未识别地区';
  const badgeEl = make('span', undefined, 'flag-badge');
  badgeEl.title = label;
  badgeEl.setAttribute('aria-label', label);
  if (code) badgeEl.dataset.countryCode = code;
  const draw = code ? FLAG_DRAWERS[code] : null;
  if (draw) {
    const svg = svgEl('svg', { viewBox: '0 0 28 20', 'aria-hidden': 'true' });
    draw(svg);
    badgeEl.append(svg);
  } else {
    badgeEl.classList.add('is-fallback');
    badgeEl.textContent = code || 'GL';
  }
  return badgeEl;
}
