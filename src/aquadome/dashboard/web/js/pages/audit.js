import { api } from '../api.js';
import { h, card, table, pager, pageHead, fmtTime, field, debounce, badge, toast, empty, fill } from '../ui.js';

export default async function audit() {
  const f = { action: '', actor: '', offset: 0 }, limit = 50;
  const root = h('div'), list = h('div');
  async function load() {
    const d = await api('/admin/audit', { query: { ...f, limit } });
    fill(list, card('Audit log', d.items.length ? h('div', null, table([{ label: 'Time', class: 'nowrap', render: (e) => fmtTime(e.ts) }, { label: 'Actor', render: (e) => e.actor },
      { label: 'Action', render: (e) => h('code', null, e.action) }, { label: 'Target', render: (e) => (e.target_id ? `${e.target_type} ${e.target_id}` : '—') },
      { label: 'Detail', render: (e) => h('span', { class: 'small muted trunc', style: { maxWidth: '360px', display: 'inline-block' }, title: JSON.stringify(e.detail) }, Object.keys(e.detail).length ? JSON.stringify(e.detail) : '') }, { label: 'IP', render: (e) => e.ip || '—' }], d.items),
      pager({ total: d.total, limit, offset: f.offset, onPage: (o) => { f.offset = o; load(); } })) : empty('No events'), { pad: false, iconName: 'shield' }));
  }
  const apply = debounce(() => { f.offset = 0; load().catch((e) => toast(e.message, 'bad')); }, 250);
  root.append(pageHead('Audit log', 'Append-only record of sign-ins, uploads, reviews, exports and administrative changes.'),
    card(null, h('div', { class: 'form-grid' }, field('Action prefix', h('input', { class: 'input', placeholder: 'e.g. auth. or record. or user.', oninput: (e) => { f.action = e.target.value; apply(); } })), field('Actor', h('input', { class: 'input', placeholder: 'username', oninput: (e) => { f.actor = e.target.value; apply(); } })))),
    h('div', { style: { marginTop: '16px' } }, list));
  await load();
  return root;
}
