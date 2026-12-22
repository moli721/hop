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
function svgEl(tag, attrs, ...children) {
  const e = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  e.append(...children);
  return e;
}
// The parts of a flag, drawn on a field 28 wide and 20 high.
const rect = (fill, x = 0, y = 0, width = 28, height = 20) => svgEl('rect', { x, y, width, height, fill });
const circle = (fill, cx, cy, r) => svgEl('circle', { cx, cy, r, fill });
const dots = (fill, r, ...centers) => centers.map(([cx, cy]) => circle(fill, cx, cy, r));
const ellipse = (fill, cx, cy, rx, ry, attrs) => svgEl('ellipse', { cx, cy, rx, ry, fill, ...attrs });
const polygon = (fill, points, attrs) => svgEl('polygon', { points, fill, ...attrs });
const line = (stroke, width, d) => svgEl('path', { d, stroke, 'stroke-width': width, fill: 'none' });
// Each stripe reaches a little into the next one, so that no gap shows between them.
const hStripes = (...colors) => colors.map((c, i) => rect(c, 0, (i * 20 / colors.length).toFixed(2), 28, (20 / colors.length + 0.2).toFixed(2)));
const vStripes = (...colors) => colors.map((c, i) => rect(c, (i * 28 / colors.length).toFixed(2), 0, (28 / colors.length + 0.2).toFixed(2), 20));
const cross = (fill, width) => [rect(fill, 10 - width / 2, 0, width, 20), rect(fill, 0, 10 - width / 2, 28, width)];
const saltire = (w, h) => `M0 0L${w} ${h}M${w} 0L0 ${h}`;
const smallUnionJack = () => [
  rect('#0b2c7a', 0, 0, 13.5, 9.6), line('#fff', 2.2, saltire(13.5, 9.6)), line('#cf142b', 1, saltire(13.5, 9.6)),
  rect('#fff', 5.2, 0, 3.2, 9.6), rect('#fff', 0, 3.2, 13.5, 3.2), rect('#cf142b', 5.8, 0, 1.8, 9.6), rect('#cf142b', 0, 3.9, 13.5, 1.8),
];
const range = n => Array.from({ length: n }, (_, i) => i);
const FLAGS = {
  DE: () => hStripes('#1b1e23', '#dd1d24', '#f8c313'),
  NL: () => hStripes('#ae1c28', '#ffffff', '#21468b'),
  LU: () => hStripes('#ed2939', '#ffffff', '#00a1de'),
  RU: () => hStripes('#ffffff', '#0039a6', '#d52b1e'),
  AT: () => hStripes('#ed2939', '#ffffff', '#ed2939'),
  HU: () => hStripes('#cd2a3e', '#ffffff', '#436f4d'),
  BG: () => hStripes('#ffffff', '#00966e', '#d62612'),
  EE: () => hStripes('#0072ce', '#1b1e23', '#ffffff'),
  LT: () => hStripes('#fdb913', '#006a44', '#c1272d'),
  PL: () => hStripes('#ffffff', '#dc143c'),
  ID: () => hStripes('#ce1126', '#ffffff'),
  UA: () => hStripes('#0057b7', '#ffd700'),
  FR: () => vStripes('#0055a4', '#ffffff', '#ef4135'),
  IT: () => vStripes('#009246', '#ffffff', '#ce2b37'),
  IE: () => vStripes('#169b62', '#ffffff', '#ff883e'),
  BE: () => vStripes('#1b1e23', '#fae042', '#ed2939'),
  RO: () => vStripes('#002b7f', '#fcd116', '#ce1126'),
  SE: () => [rect('#006aa7'), cross('#fecc00', 3)],
  FI: () => [rect('#ffffff'), cross('#003580', 3)],
  DK: () => [rect('#c60c30'), cross('#ffffff', 3)],
  NO: () => [rect('#ba0c2f'), cross('#ffffff', 5), cross('#00205b', 3)],
  IS: () => [rect('#02529c'), cross('#ffffff', 5), cross('#dc1e35', 3)],
  US: () => [
    rect('#ffffff'), range(7).map(i => rect('#c62839', 0, (i * 20 / 13 * 2).toFixed(2), 28, (20 / 13).toFixed(2))), rect('#1d3c78', 0, 0, 12.6, 10.8),
    range(4).map(r => dots('#ffffff', 0.55, ...range(5).map(c => [(1.5 + c * 2.4).toFixed(1), (1.6 + r * 2.5).toFixed(1)]))),
  ],
  GB: () => [
    rect('#0b2c7a'), line('#fff', 4, saltire(28, 20)), line('#cf142b', 1.8, saltire(28, 20)),
    rect('#fff', 11.2, 0, 5.6, 20), rect('#fff', 0, 7.2, 28, 5.6), rect('#cf142b', 12.3, 0, 3.4, 20), rect('#cf142b', 0, 8.3, 28, 3.4),
  ],
  JP: () => [rect('#ffffff'), circle('#d61f38', 14, 10, 5.4)],
  CN: () => [rect('#de2910'), polygon('#ffde00', '5.2,2.6 6,5 8.5,5 6.5,6.4 7.2,8.8 5.2,7.3 3.2,8.8 3.9,6.4 1.9,5 4.4,5'), dots('#ffde00', 0.85, [10.2, 2.7], [11.6, 4.7], [11.5, 7.2], [10.1, 9.2])],
  HK: () => [
    rect('#d71a2b'),
    range(5).map(i => {
      const a = (i * 72 - 90) * Math.PI / 180, cx = (14 + Math.cos(a) * 3.1).toFixed(2), cy = (10 + Math.sin(a) * 3.1).toFixed(2);
      return ellipse('#ffffff', cx, cy, 1.5, 2.5, { transform: `rotate(${i * 72 + 18} ${cx} ${cy})` });
    }),
    circle('#d71a2b', 14, 10, 1.1),
  ],
  TW: () => [rect('#de212a'), rect('#00287a', 0, 0, 14, 10), circle('#ffffff', 7, 5, 2.8), circle('#00287a', 7, 5, 2.1), circle('#ffffff', 7, 5, 1.7)],
  MO: () => [rect('#00785e'), ellipse('#ffffff', 14, 11.4, 4.2, 2.4), ellipse('#ffffff', 14, 10, 1.8, 3.1), dots('#ffde00', 0.7, [10.5, 5.8], [12.2, 4.6], [14, 4.2], [15.8, 4.6], [17.5, 5.8])],
  SG: () => [hStripes('#ef3340', '#ffffff'), circle('#ffffff', 6.2, 5, 3.1), circle('#ef3340', 7.4, 5, 2.6), dots('#ffffff', 0.65, [9.8, 3.2], [11.4, 4.4], [10.8, 6.3], [8.8, 6.3], [8.2, 4.4])],
  KR: () => [
    rect('#ffffff'),
    svgEl('path', { d: 'M14 5.4A4.6 4.6 0 0 1 18.6 10A2.3 2.3 0 0 1 14 10A2.3 2.3 0 0 0 9.4 10A4.6 4.6 0 0 1 14 5.4Z', fill: '#cd2e3a' }),
    svgEl('path', { d: 'M14 14.6A4.6 4.6 0 0 1 9.4 10A2.3 2.3 0 0 1 14 10A2.3 2.3 0 0 0 18.6 10A4.6 4.6 0 0 1 14 14.6Z', fill: '#0047a0' }),
    line('#1b1e23', 1, 'M4.8 4.4L7.8 2.4M5.6 5.5L8.6 3.5M20.2 2.4L23.2 4.4M19.4 3.5L22.4 5.5M4.8 15.6L7.8 17.6M5.6 14.5L8.6 16.5M20.2 17.6L23.2 15.6M19.4 16.5L22.4 14.5'),
  ],
  CA: () => [rect('#ffffff'), rect('#d80621', 0, 0, 7), rect('#d80621', 21, 0, 7), polygon('#d80621', '14,4.2 15.2,7.5 17.6,6.8 16.4,9.8 18.6,10.8 15.5,12.2 15.8,14 14.4,13.6 14.4,16.2 13.6,16.2 13.6,13.6 12.2,14 12.5,12.2 9.4,10.8 11.6,9.8 10.4,6.8 12.8,7.5')],
  AU: () => [rect('#00247d'), smallUnionJack(), circle('#ffffff', 7, 14.8, 1.5), dots('#ffffff', 0.9, [21.5, 4.5], [24.2, 8.8], [18.8, 9.6]), circle('#ffffff', 21.5, 15.2, 1.1), circle('#ffffff', 23.2, 11.8, 0.65)],
  NZ: () => [rect('#00247d'), smallUnionJack(), [[21.2, 4.5], [24.2, 8.8], [21.2, 15.2], [18.4, 9.5]].flatMap(star => [...dots('#ffffff', 1.35, star), ...dots('#cc142b', 0.9, star)])],
  CH: () => [rect('#d52b1e'), rect('#ffffff', 12, 4.5, 4, 11), rect('#ffffff', 8.5, 8, 11, 4)],
  ES: () => [rect('#aa151b'), rect('#f1bf00', 0, 5, 28, 10), svgEl('rect', { x: 6.2, y: 7.4, width: 3.4, height: 5.2, rx: 1, fill: '#aa151b' })],
  PT: () => [rect('#006600', 0, 0, 11), rect('#ff0000', 11, 0, 17), circle('#ffcc00', 11, 10, 3.2), svgEl('rect', { x: 9.7, y: 8.4, width: 2.6, height: 3.2, rx: 0.8, fill: '#ff0000' })],
  CZ: () => [hStripes('#ffffff', '#d7141a'), polygon('#11457e', '0,0 13.5,10 0,20')],
  TR: () => [rect('#e30a17'), circle('#ffffff', 11.2, 10, 4.6), circle('#e30a17', 12.6, 10, 3.7), polygon('#ffffff', '17.6,7.6 18.2,9.3 20,9.3 18.6,10.3 19.1,12 17.6,11 16.1,12 16.6,10.3 15.2,9.3 17,9.3')],
  BR: () => [rect('#009c3b'), polygon('#ffdf00', '14,2.4 25.2,10 14,17.6 2.8,10'), circle('#002776', 14, 10, 3.8), line('#ffffff', 0.9, 'M10.4 9.2Q14 8.2 17.6 10.6')],
  MX: () => [vStripes('#006847', '#ffffff', '#ce1126'), circle('#8c5a2b', 14, 10, 2.1)],
  AR: () => [hStripes('#74acdf', '#ffffff', '#74acdf'), circle('#f6b40e', 14, 10, 2.2)],
  CL: () => [hStripes('#ffffff', '#d52b1e'), rect('#0039a6', 0, 0, 10, 10), circle('#ffffff', 5, 5, 1.8)],
  IN: () => [hStripes('#ff9933', '#ffffff', '#138808'), svgEl('circle', { cx: 14, cy: 10, r: 2.4, fill: 'none', stroke: '#000080', 'stroke-width': 1 }), circle('#000080', 14, 10, 0.7)],
  VN: () => [rect('#da251d'), polygon('#ffff00', '14,4.2 15.4,8.4 19.8,8.4 16.2,11 17.6,15.2 14,12.6 10.4,15.2 11.8,11 8.2,8.4 12.6,8.4')],
  TH: () => [rect('#a51931'), rect('#ffffff', 0, 3.3, 28, 13.4), rect('#2d2a4a', 0, 6.6, 28, 6.8)],
  MY: () => [
    rect('#ffffff'), range(7).map(i => rect('#cc0001', 0, (i * 20 / 14 * 2).toFixed(2), 28, (20 / 14).toFixed(2))), rect('#010066', 0, 0, 13.5, 11.4),
    circle('#ffcc00', 5.5, 5.7, 3.1), circle('#010066', 6.7, 5.7, 2.5), circle('#ffcc00', 9.8, 5.7, 1.5),
  ],
  PH: () => [hStripes('#0038a8', '#ce1126'), polygon('#ffffff', '0,0 12.5,10 0,20'), circle('#fcd116', 4.5, 10, 2.2)],
  AE: () => [hStripes('#00732f', '#ffffff', '#1b1e23'), rect('#ff0000', 0, 0, 7.5)],
  IL: () => [rect('#ffffff'), rect('#0038b8', 0, 2.4, 28, 2.6), rect('#0038b8', 0, 15, 28, 2.6), ['14,6.4 17.1,11.8 10.9,11.8', '14,13.6 17.1,8.2 10.9,8.2'].map(points => polygon('none', points, { stroke: '#0038b8', 'stroke-width': 0.9 }))],
  GR: () => [
    rect('#0d5eaf'), [1, 3, 5, 7].map(i => rect('#ffffff', 0, (i * 20 / 9).toFixed(2), 28, (20 / 9).toFixed(2))),
    rect('#0d5eaf', 0, 0, 11.2, 11.2), rect('#ffffff', 4.5, 0, 2.2, 11.2), rect('#ffffff', 0, 4.5, 11.2, 2.2),
  ],
  ZA: () => [
    hStripes('#e03c31', '#001489'), line('#ffffff', 6.4, 'M0 0L12.5 10L0 20M12.5 10H28'), line('#007749', 4, 'M0 0L12.5 10L0 20M12.5 10H28'),
    polygon('#1b1e23', '0,3.2 8.2,10 0,16.8', { stroke: '#ffb81c', 'stroke-width': 1.2 }),
  ],
};
function buildFlagElement(n) {
  const code = resolveCountryCode(n), parts = FLAGS[code];
  const label = COUNTRY_LABELS[code] ? `${COUNTRY_LABELS[code]} (${code})` : code || '未识别地区';
  return h('span.flag-badge' + (parts ? '' : '.is-fallback'), { title: label, 'aria-label': label, 'data-country-code': code || null },
    parts ? svgEl('svg', { viewBox: '0 0 28 20', 'aria-hidden': 'true' }, ...parts().flat(2)) : code || 'GL');
}
