import { api } from '../api.js';
import { h, icon, kpi, card, table, statusBadge, fmtTime, fmtNum, pageHead, empty, classSwatch, badge, fill } from '../ui.js';
import { lineChart, donut } from '../charts.js';

export default async function overview({ user }) {
  let days = 7;
  const root = h('div');
  let timer = null;

  async function load() {
    const d = await api('/overview', { query: { days } });
    draw(d);
    clearTimeout(timer);
    if (d.status.processing > 0) timer = setTimeout(() => load().catch(() => {}), 3000);
  }

  function draw(d) {
    const sel = h('select', { class: 'select', style: { width: 'auto' }, onchange: (e) => { days = Number(e.target.value); load(); } },
      [7, 14, 30, 90].map((n) => h('option', { value: n, selected: n === days }, `Last ${n} days`)));
    const kinds = [['image', 'Image', 'var(--brand)'], ['video', 'Video', 'var(--info)'], ['feed', 'Live snapshot', 'var(--warn)']];
    const total = d.cards.tasks;
    const cards = [kpi('records', fmtNum(d.cards.tasks), 'Detection tasks'), kpi('dashboard', fmtNum(d.cards.today), 'Created today'),
      kpi('eye', fmtNum(d.cards.objects), 'Objects detected (completed)'), kpi('cube', d.cards.models_available, 'Models usable / listed')];
    if (d.cards.users) cards.push(kpi('users', `${d.cards.users.active}/${d.cards.users.total}`, 'Active users'));
    const scopeNote = d.scope === 'all' ? 'All tenants' : `Tenant: ${d.scope}`;
    fill(root, 
      pageHead(user.role === 'partner' ? 'Workspace' : 'Overview', `${d.range.from} to ${d.range.to} · ${scopeNote}`, sel),
      h('div', { class: 'grid', style: { gridTemplateColumns: `repeat(${cards.length}, minmax(0,1fr))`, marginBottom: '16px' } }, cards),
      h('div', { class: 'grid g-wide', style: { marginBottom: '16px' } },
        card('Task trend', lineChart([{ values: d.trend.map((t) => t.count), area: true }], { xLabels: d.trend.map((t) => t.date.slice(5)), height: 230 }), { iconName: 'dashboard' }),
        card('Input types', h('div', { class: 'row gap-lg' }, donut(kinds.map(([k, , c]) => ({ value: d.input_types[k] || 0, color: c })), { center: String(total) }),
          h('div', { class: 'col', style: { gap: '6px', flex: 1 } }, kinds.map(([k, label, c]) => h('div', { class: 'row between' },
            h('span', { class: 'row', style: { gap: '6px' } }, h('span', { class: 'swatch', style: { background: c } }), label), h('b', { class: 'num' }, d.input_types[k] || 0))))), { iconName: 'upload' })),
      h('div', { class: 'grid g-wide' },
        card('Latest tasks', d.latest.length ? table([
          { label: 'Record', class: 'nowrap', render: (j) => h('a', { href: `#/records/${j.id}`, class: 'mono' }, j.code) },
          { label: 'File', render: (j) => h('span', { class: 'trunc', style: { maxWidth: '220px', display: 'inline-block' } }, j.media.original_name) },
          { label: 'Model', render: (j) => h('span', null, j.model_name, j.is_demo ? badge('DEMO', 'warn') : null) },
          { label: 'Status', render: (j) => statusBadge(j.status) },
          { label: 'Objects', class: 'num', render: (j) => (j.summary.objects ?? '—') },
          { label: 'Created', class: 'nowrap', render: (j) => fmtTime(j.created_at) },
        ], d.latest) : empty('No detection tasks in this range', 'Upload an image or video on the Detect page.'), { pad: false, iconName: 'records', actions: [h('a', { class: 'btn sm', href: '#/records' }, 'View all')] }),
        card('Task status', h('div', { class: 'col' }, ['completed', 'processing', 'failed', 'canceled'].map((s) => h('div', { class: 'row between' }, statusBadge(s), h('b', { class: 'num' }, d.status[s] || 0)))), { iconName: 'check' })));
  }

  await load();
  return { el: root, cleanup: () => clearTimeout(timer) };
}
