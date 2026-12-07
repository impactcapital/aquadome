// Minimal SVG charts (no dependencies). All text via textContent.
const NS = 'http://www.w3.org/2000/svg';
const el = (name, attrs = {}, ...kids) => {
  const e = document.createElementNS(NS, name);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  for (const k of kids) if (k != null) e.append(k instanceof Node ? k : document.createTextNode(String(k)));
  return e;
};
const niceMax = (v) => { if (v <= 0) return 1; const p = 10 ** Math.floor(Math.log10(v)); const n = v / p; return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * p; };

export function lineChart(series, { width = 640, height = 240, xLabels = [], yMax, yFormat = (v) => v, colors = ['var(--brand)', 'var(--warn)', 'var(--ok)', 'var(--bad)'] } = {}) {
  const m = { l: 40, r: 14, t: 12, b: 26 }, w = width - m.l - m.r, h = height - m.t - m.b;
  const n = Math.max(...series.map((s) => s.values.length), 1);
  const top = yMax ?? niceMax(Math.max(...series.flatMap((s) => s.values.filter((v) => v != null)), 0));
  const x = (i) => m.l + (n === 1 ? w / 2 : (i / (n - 1)) * w), y = (v) => m.t + h - (v / top) * h;
  const svg = el('svg', { viewBox: `0 0 ${width} ${height}`, class: 'chart', width: '100%', role: 'img' });
  for (let i = 0; i <= 4; i++) {
    const v = (top / 4) * i, yy = y(v);
    svg.append(el('line', { x1: m.l, x2: width - m.r, y1: yy, y2: yy, stroke: 'var(--line)' }), el('text', { x: m.l - 6, y: yy + 4, 'text-anchor': 'end' }, yFormat(+v.toFixed(2))));
  }
  const step = Math.max(1, Math.ceil(xLabels.length / 8));
  xLabels.forEach((t, i) => { if (i % step === 0) svg.append(el('text', { x: x(i), y: height - 6, 'text-anchor': 'middle' }, t)); });
  series.forEach((s, si) => {
    const pts = s.values.map((v, i) => (v == null ? null : [x(i), y(v)])).filter(Boolean);
    if (!pts.length) return;
    const color = s.color || colors[si % colors.length];
    if (s.area && pts.length > 1) svg.append(el('path', { d: `M${pts[0][0]},${y(0)} ${pts.map((p) => `L${p[0]},${p[1]}`).join(' ')} L${pts.at(-1)[0]},${y(0)} Z`, fill: color, opacity: '.12' }));
    svg.append(el('path', { d: pts.map((p, i) => `${i ? 'L' : 'M'}${p[0]},${p[1]}`).join(' '), fill: 'none', stroke: color, 'stroke-width': 2, 'stroke-linejoin': 'round' }));
    pts.forEach((p) => svg.append(el('circle', { cx: p[0], cy: p[1], r: pts.length > 40 ? 0 : 3, fill: color })));
  });
  return svg;
}

export function donut(parts, { size = 150, center = '' } = {}) {
  const total = parts.reduce((a, p) => a + p.value, 0);
  const svg = el('svg', { viewBox: '0 0 100 100', width: size, height: size, role: 'img' });
  const r = 38; let acc = 0;
  svg.append(el('circle', { cx: 50, cy: 50, r, fill: 'none', stroke: 'var(--line)', 'stroke-width': 14 }));
  if (total > 0) {
    parts.forEach((p) => {
      if (!p.value) return;
      const len = (p.value / total) * 2 * Math.PI * r;
      svg.append(el('circle', { cx: 50, cy: 50, r, fill: 'none', stroke: p.color, 'stroke-width': 14, 'stroke-dasharray': `${len} ${2 * Math.PI * r - len}`, 'stroke-dashoffset': -acc, transform: 'rotate(-90 50 50)' }));
      acc += len;
    });
  }
  svg.append(el('text', { x: 50, y: 53, 'text-anchor': 'middle', style: 'font:700 16px system-ui;fill:var(--text)' }, center));
  return svg;
}

export function hbars(items, { width = 420, barH = 18, max, format = (v) => v } = {}) {
  const top = max ?? Math.max(...items.map((i) => i.value), 1);
  const labelW = 120, h = items.length * (barH + 8) + 6;
  const svg = el('svg', { viewBox: `0 0 ${width} ${h}`, width: '100%', class: 'chart', role: 'img' });
  items.forEach((it, i) => {
    const y = i * (barH + 8) + 4, bw = Math.max(0, ((width - labelW - 60) * it.value) / top);
    svg.append(el('text', { x: labelW - 8, y: y + barH - 5, 'text-anchor': 'end' }, it.label),
      el('rect', { x: labelW, y, width: width - labelW - 60, height: barH, rx: 4, fill: 'var(--line)' }),
      el('rect', { x: labelW, y, width: bw, height: barH, rx: 4, fill: it.color || 'var(--brand)' }),
      el('text', { x: labelW + bw + 6, y: y + barH - 5, style: 'fill:var(--text);font-weight:600' }, format(it.value)));
  });
  return svg;
}
