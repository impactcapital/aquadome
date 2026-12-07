import { api } from '../api.js';
import { h, icon, card, badge, pageHead, empty } from '../ui.js';

export default async function resources() {
  const d = await api('/resources');
  const groups = {};
  for (const r of d.items) (groups[r.group || 'Links'] ||= []).push(r);
  const root = h('div');
  root.append(pageHead('Resources', 'Related AquaDome and City-X.ai assets, and the status of external integrations.'));
  const body = h('div', { class: 'col gap-lg' });
  if (!d.items.length) body.append(card(null, empty('No resources are shared with your role')));
  for (const [g, items] of Object.entries(groups)) {
    body.append(h('div', null, h('h3', { style: { marginBottom: '10px' } }, g), h('div', { class: 'grid g3' }, items.map((r) => h('a', { class: 'card', href: r.url, target: '_blank', rel: 'noopener noreferrer', style: { color: 'inherit', textDecoration: 'none' } },
      h('div', { class: 'card-b col', style: { gap: '6px' } }, h('div', { class: 'row between' }, h('b', null, r.title), icon('link')), h('div', { class: 'small muted' }, r.description), r.note ? badge(r.note, 'warn') : null))))));
  }
  if (d.integrations.length) body.append(card('Integrations', h('div', { class: 'col' }, d.integrations.map((i) => h('div', { class: 'row between' }, h('div', null, h('b', null, i.name), h('div', { class: 'small muted' }, i.env.join(', '))), badge(i.configured ? 'Configured' : 'Not configured', i.configured ? 'ok' : 'warn')))), { iconName: 'system' }));
  root.append(body);
  return root;
}
