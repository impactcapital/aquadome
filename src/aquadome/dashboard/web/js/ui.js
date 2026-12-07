// DOM helpers. Everything is built with the DOM API (textContent), never innerHTML with data.

export function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  if (attrs) {
    for (const [k, v] of Object.entries(attrs)) {
      if (v == null || v === false) continue;
      if (k === 'class') el.className = v;
      else if (k === 'style' && typeof v === 'object') Object.assign(el.style, v);
      else if (k === 'dataset') Object.assign(el.dataset, v);
      else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2).toLowerCase(), v);
      else if (k === 'for') el.htmlFor = v;
      else if (['value', 'checked', 'disabled', 'selected', 'multiple', 'indeterminate'].includes(k)) el[k] = v;
      else el.setAttribute(k, v === true ? '' : String(v));
    }
  }
  append(el, kids);
  return el;
}

export function append(el, kids) {
  for (const k of kids.flat(Infinity)) {
    if (k == null || k === false) continue;
    el.append(k instanceof Node ? k : document.createTextNode(String(k)));
  }
  return el;
}

export const $ = (sel, root = document) => root.querySelector(sel);
export function clear(el) { while (el.firstChild) el.removeChild(el.firstChild); return el; }
// Replace children, skipping null/false (Element.replaceChildren would render them as the text "null").
export function fill(el, ...kids) { clear(el); append(el, kids); return el; }

// ---- icons (static, trusted markup) ---------------------------------------------------------
const ICONS = {
  wave: '<path d="M2 9c2.5-3 5-3 7.5 0s5 3 7.5 0 3-2.4 5-.8M2 15c2.5-3 5-3 7.5 0s5 3 7.5 0 3-2.4 5-.8"/>',
  dashboard: '<path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/>',
  upload: '<path d="M12 16V4m0 0L7 9m5-5 5 5M4 16v3a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-3"/>',
  records: '<rect x="4" y="3" width="16" height="18" rx="2"/><path d="M8 8h8M8 12h8M8 16h5"/>',
  feed: '<rect x="3" y="6" width="13" height="12" rx="2"/><path d="m16 10 5-3v10l-5-3"/>',
  cube: '<path d="m12 3 8 4.5v9L12 21l-8-4.5v-9z"/><path d="m4 7.5 8 4.5 8-4.5M12 12v9"/>',
  train: '<path d="M4 17l5-6 4 3 7-9"/><path d="M4 21h16"/>',
  report: '<path d="M7 3h8l4 4v14H7z"/><path d="M15 3v4h4M10 12h6M10 16h6"/>',
  users: '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20c.6-3.6 3.2-5.5 6.5-5.5s5.9 1.9 6.5 5.5"/><path d="M16 5a3.2 3.2 0 0 1 0 6M18 14.8c2 .6 3.2 2.3 3.5 5"/>',
  shield: '<path d="M12 3 4.5 6v5.5c0 4.5 3 8 7.5 9.5 4.5-1.5 7.5-5 7.5-9.5V6z"/><path d="m9 12 2.2 2.2L15.5 10"/>',
  system: '<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M2 12h3M19 12h3M4.9 4.9 7 7M17 17l2.1 2.1M4.9 19.1 7 17M17 7l2.1-2.1"/>',
  link: '<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1"/>',
  user: '<circle cx="12" cy="8" r="4"/><path d="M4 21c.8-4 4-6 8-6s7.2 2 8 6"/>',
  logout: '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M2 12h2M20 12h2M5 5l1.5 1.5M17.5 17.5 19 19M5 19l1.5-1.5M17.5 6.5 19 5"/>',
  menu: '<path d="M4 6h16M4 12h16M4 18h16"/>',
  check: '<path d="m5 12 4.5 4.5L19 7"/>', x: '<path d="M6 6l12 12M18 6 6 18"/>',
  play: '<path d="M7 4.5v15l12-7.5z"/>', pause: '<path d="M8 5v14M16 5v14"/>',
  trash: '<path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13"/>', refresh: '<path d="M20 11A8 8 0 0 0 5.6 7M4 4v4h4M4 13a8 8 0 0 0 14.4 4M20 20v-4h-4"/>',
  download: '<path d="M12 4v12m0 0 5-5m-5 5-5-5M4 20h16"/>', alert: '<path d="M12 3 2 20h20z"/><path d="M12 10v4M12 17.5v.1"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8v.1"/>', eye: '<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
  edit: '<path d="M4 20h4L19 9l-4-4L4 16zM14 6l4 4"/>', camera: '<path d="M4 8h3l2-3h6l2 3h3v11H4z"/><circle cx="12" cy="13.5" r="3.5"/>',
  plus: '<path d="M12 5v14M5 12h14"/>', key: '<circle cx="8" cy="14" r="4"/><path d="m11 11 9-9M17 5l3 3"/>',
  lock: '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>', copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M4 16V6a2 2 0 0 1 2-2h10"/>',
  back: '<path d="m15 5-7 7 7 7"/>', next: '<path d="m9 5 7 7-7 7"/>', film: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 4v16M17 4v16M3 9h4M3 15h4M17 9h4M17 15h4"/>',
};

export function icon(name, size) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '1.8');
  svg.setAttribute('stroke-linecap', 'round');
  svg.setAttribute('stroke-linejoin', 'round');
  svg.setAttribute('aria-hidden', 'true');
  if (size) { svg.setAttribute('width', size); svg.setAttribute('height', size); }
  const doc = new DOMParser().parseFromString(`<svg xmlns="http://www.w3.org/2000/svg">${ICONS[name] || ''}</svg>`, 'image/svg+xml');
  for (const n of [...doc.documentElement.childNodes]) svg.append(document.importNode(n, true));
  return svg;
}

// ---- formatting ------------------------------------------------------------------------------
export function fmtBytes(n) {
  if (n == null) return '—';
  const u = ['B', 'KB', 'MB', 'GB', 'TB']; let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n >= 100 || i === 0 ? n.toFixed(0) : n.toFixed(1)} ${u[i]}`;
}
export function fmtDur(s) {
  if (s == null) return '—';
  s = Math.round(s); const m = Math.floor(s / 60), r = s % 60;
  return m ? `${m}m ${String(r).padStart(2, '0')}s` : `${r}s`;
}
const pad = (n) => String(n).padStart(2, '0');
export function fmtTime(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
export function fmtPct(v, digits = 1) { return v == null ? '—' : `${(v * 100).toFixed(digits)}%`; }
export function fmtNum(v, digits = 0) { return v == null ? '—' : Number(v).toLocaleString(undefined, { maximumFractionDigits: digits }); }

export const CLASS_COLORS = { Vessel: '#00a9db', Trap: '#ffa500', DebrisItem: '#ff3c3c', Structure: '#be78be', Unknown: '#9aa7b2' };
export const classColor = (c) => CLASS_COLORS[c] || CLASS_COLORS.Unknown;

export function badge(text, kind = '') { return h('span', { class: `badge ${kind}` }, text); }
export function statusBadge(status) {
  const map = { completed: ['ok', 'Completed'], processing: ['info', 'Processing'], queued: ['info', 'Queued'], running: ['info', 'Running'],
    failed: ['bad', 'Failed'], canceled: ['', 'Canceled'], reconnecting: ['warn', 'Reconnecting'], stopped: ['', 'Stopped'], error: ['bad', 'Error'], starting: ['info', 'Starting'] };
  const [k, label] = map[status] || ['', status];
  return h('span', { class: `badge ${k}` }, h('span', { class: 'dot' }), label);
}
export function classSwatch(c) { return h('span', { class: 'swatch', style: { background: classColor(c) } }); }

// ---- toast / modal / confirm -------------------------------------------------------------------
export function toast(message, kind = '') {
  const t = h('div', { class: `toast ${kind}`, role: 'status' }, message);
  document.getElementById('toasts').append(t);
  setTimeout(() => t.remove(), kind === 'bad' ? 7000 : 3800);
}

export function modal({ title, body, actions = [], onClose }) {
  const back = h('div', { class: 'modal-back', role: 'dialog', 'aria-modal': 'true' });
  const close = () => { back.remove(); document.removeEventListener('keydown', onKey); onClose && onClose(); };
  const onKey = (e) => { if (e.key === 'Escape') close(); };
  document.addEventListener('keydown', onKey);
  const bar = h('div', { class: 'actions' }, actions.map((a) => h('button', {
    class: `btn ${a.kind || ''}`, onclick: async (e) => {
      if (!a.onClick) return close();
      e.target.disabled = true;
      try { const r = await a.onClick(close); if (r !== false) close(); } catch (err) { toast(err.message || String(err), 'bad'); e.target.disabled = false; }
    },
  }, a.label)));
  const box = h('div', { class: 'modal' }, h('div', { class: 'card-h' }, h('h3', null, title), h('button', { class: 'btn ghost sm', onclick: close, 'aria-label': 'Close' }, icon('x'))), h('div', { class: 'card-b' }, body), actions.length ? bar : null);
  back.append(box);
  back.addEventListener('mousedown', (e) => { if (e.target === back) close(); });
  document.body.append(back);
  const first = box.querySelector('input, select, textarea, button.primary');
  if (first) first.focus();
  return close;
}

export function confirmDialog(message, { title = 'Please confirm', confirmLabel = 'Confirm', danger = false } = {}) {
  return new Promise((resolve) => {
    let done = false;
    const finish = (v) => { if (!done) { done = true; resolve(v); } };
    modal({
      title, body: h('p', null, message), onClose: () => finish(false),
      actions: [{ label: 'Cancel', onClick: () => { finish(false); } },
        { label: confirmLabel, kind: danger ? 'danger' : 'primary', onClick: () => { finish(true); } }],
    });
  });
}

export async function copyText(text) {
  try { await navigator.clipboard.writeText(text); toast('Copied to clipboard', 'ok'); }
  catch { toast('Copy failed. Select the text and copy it manually.', 'bad'); }
}

// ---- small widgets -----------------------------------------------------------------------------
export function pageHead(title, subtitle, ...actions) {
  return h('div', { class: 'page-head' }, h('div', null, h('h1', null, title), subtitle ? h('p', null, subtitle) : null), h('div', { class: 'row' }, actions));
}
export function card(title, body, { actions, iconName, pad = true } = {}) {
  return h('div', { class: 'card' },
    title ? h('div', { class: 'card-h' }, h('h3', null, iconName ? icon(iconName) : null, title), actions ? h('div', { class: 'row' }, actions) : null) : null,
    pad ? h('div', { class: 'card-b' }, body) : body);
}
export function kpi(iconName, value, label) {
  return h('div', { class: 'card kpi' }, h('div', { class: 'ico' }, icon(iconName)), h('div', null, h('div', { class: 'v num' }, value), h('div', { class: 'l' }, label)));
}
export function banner(kind, ...kids) { return h('div', { class: `banner ${kind}` }, icon(kind === 'bad' || kind === 'warn' ? 'alert' : 'info'), h('div', null, kids)); }
export function empty(text, sub) { return h('div', { class: 'empty' }, h('div', null, text), sub ? h('div', { class: 'small' }, sub) : null); }
export function field(label, input, hint) { return h('label', { class: 'field' }, label, input, hint ? h('span', { class: 'hint' }, hint) : null); }

export function slider({ min, max, step, value, onInput }) {
  const range = h('input', { type: 'range', min, max, step, value });
  const num = h('input', { class: 'input num', type: 'number', min, max, step, value });
  const set = (v, fromNum) => { v = Math.min(max, Math.max(min, Number(v))); if (Number.isNaN(v)) return; if (!fromNum) num.value = v; range.value = v; onInput && onInput(v); };
  range.addEventListener('input', () => set(range.value));
  num.addEventListener('change', () => set(num.value, true));
  const el = h('div', { class: 'slider-row' }, range, num);
  el.get = () => Number(range.value); el.set = (v) => { range.value = v; num.value = v; };
  return el;
}

export function table(columns, rows, { onRowClick, rowClass } = {}) {
  const thead = h('thead', null, h('tr', null, columns.map((c) => h('th', { class: c.class || '' }, c.label))));
  const tbody = h('tbody', null, rows.map((r) => {
    const tr = h('tr', { class: rowClass ? rowClass(r) : '' }, columns.map((c) => h('td', { class: c.class || '' }, c.render(r))));
    if (onRowClick) { tr.style.cursor = 'pointer'; tr.addEventListener('click', (e) => { if (!e.target.closest('a,button,input,select')) onRowClick(r); }); }
    return tr;
  }));
  return h('div', { class: 'table-wrap' }, h('table', null, thead, tbody));
}

export function pager({ total, limit, offset, onPage }) {
  const page = Math.floor(offset / limit) + 1, pages = Math.max(1, Math.ceil(total / limit));
  return h('div', { class: 'row between', style: { padding: '10px 14px' } },
    h('span', { class: 'muted small' }, `${total} total`),
    h('div', { class: 'row' },
      h('button', { class: 'btn sm', disabled: page <= 1, onclick: () => onPage((page - 2) * limit) }, icon('back'), 'Prev'),
      h('span', { class: 'small muted' }, `Page ${page} / ${pages}`),
      h('button', { class: 'btn sm', disabled: page >= pages, onclick: () => onPage(page * limit) }, 'Next', icon('next'))));
}

export function debounce(fn, ms = 300) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }
export function initials(name) { return (name || '?').split(/\s+/).map((w) => w[0]).join('').slice(0, 2).toUpperCase(); }
export function downloadLink(href, label, iconName = 'download') { return h('a', { class: 'btn sm', href, download: '' }, icon(iconName), label); }
