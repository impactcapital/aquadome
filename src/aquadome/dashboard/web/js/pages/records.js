import { api, can } from '../api.js';
import { h, icon, kpi, card, table, pager, statusBadge, fmtTime, pageHead, empty, debounce, confirmDialog, toast, badge, field, fill } from '../ui.js';

export default async function records({ go }) {
  const f = { q: '', status: '', kind: '', model_id: '', tenant_id: '', date_from: '', date_to: '', offset: 0 };
  const limit = 25;
  const root = h('div');
  const list = h('div');
  const counts = h('div', { class: 'grid g4', style: { marginBottom: '16px' } });
  let timer = null;
  const models = (await api('/models')).items.filter((m) => m.usable);
  const staff = can('feeds:manage');

  async function load() {
    const d = await api('/records', { query: { ...f, limit } });
    fill(counts, kpi('records', d.counts.tasks, 'Tasks'), kpi('check', d.counts.completed, 'Completed'), kpi('refresh', d.counts.processing, 'Processing'), kpi('alert', d.counts.failed, 'Failed'));
    fill(list, card(`All detection records`, d.items.length ? h('div', null, table([
      { label: 'Record', render: (j) => h('a', { href: `#/records/${j.id}`, class: 'mono' }, j.code) },
      { label: 'Preview', render: (j) => (j.media.purged ? h('div', { class: 'thumb' }) : h('img', { class: 'thumb', loading: 'lazy', alt: '', src: `/api/records/${j.id}/frame/0.jpg?max_w=240` })) },
      { label: 'File', render: (j) => h('div', null, h('div', { class: 'trunc', style: { maxWidth: '240px' } }, j.media.original_name), h('div', { class: 'small muted' }, j.source === 'feed' ? 'Live snapshot' : j.media.kind)) },
      { label: 'By', render: (j) => j.submitted_by },
      { label: 'Model', render: (j) => h('span', null, j.model_name, j.is_demo ? [' ', badge('DEMO', 'warn')] : null) },
      { label: 'Objects', class: 'num', render: (j) => (j.summary.objects ?? '—') },
      { label: 'Status', render: (j) => [statusBadge(j.status), j.status === 'processing' ? h('div', { class: 'progress', style: { marginTop: '5px', width: '90px' } }, h('i', { style: { width: `${Math.round(j.progress * 100)}%` } })) : null] },
      { label: 'Time', class: 'nowrap', render: (j) => fmtTime(j.created_at) },
      { label: '', class: 'right nowrap', render: (j) => h('div', { class: 'row', style: { justifyContent: 'flex-end', gap: '4px' } },
        h('a', { class: 'btn sm', href: `#/records/${j.id}` }, icon('eye'), 'Open'),
        can('media:upload') && !['queued', 'processing'].includes(j.status) ? h('button', { class: 'btn sm danger', title: 'Delete', onclick: async () => {
          if (await confirmDialog(`Delete ${j.code} and its detections? The source file is removed if no other record uses it.`, { title: 'Delete record', confirmLabel: 'Delete', danger: true })) {
            try { await api(`/records/${j.id}`, { method: 'DELETE' }); toast('Record deleted', 'ok'); load(); } catch (e) { toast(e.message, 'bad'); }
          }
        } }, icon('trash')) : null) },
    ], d.items), pager({ total: d.total, limit, offset: f.offset, onPage: (o) => { f.offset = o; load(); } })) : empty('No records match these filters'), { pad: false, iconName: 'records' }));
    clearTimeout(timer);
    if (d.counts.processing > 0) timer = setTimeout(() => load().catch(() => {}), 2500);
  }

  const apply = debounce(() => { f.offset = 0; load().catch((e) => toast(e.message, 'bad')); }, 250);
  const bind = (key) => (e) => { f[key] = e.target.value; apply(); };
  const filters = card(null, h('div', { class: 'form-grid', style: { gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))' } },
    field('Search', h('input', { class: 'input', placeholder: 'File name or record ID', oninput: bind('q') })),
    field('Status', h('select', { class: 'select', onchange: bind('status') }, [['', 'All statuses'], ['completed', 'Completed'], ['processing', 'Processing'], ['failed', 'Failed'], ['canceled', 'Canceled']].map(([v, l]) => h('option', { value: v }, l)))),
    field('Type', h('select', { class: 'select', onchange: bind('kind') }, [['', 'All types'], ['image', 'Image'], ['video', 'Video']].map(([v, l]) => h('option', { value: v }, l)))),
    field('Model', h('select', { class: 'select', onchange: bind('model_id') }, [h('option', { value: '' }, 'All models'), ...models.map((m) => h('option', { value: m.id }, m.display_name))])),
    staff ? field('Tenant', h('input', { class: 'input', placeholder: 'All tenants', oninput: bind('tenant_id') })) : null,
    field('From', h('input', { class: 'input', type: 'date', onchange: bind('date_from') })),
    field('To', h('input', { class: 'input', type: 'date', onchange: bind('date_to') }))));

  root.append(pageHead('Detection records', 'Every upload and live snapshot, with its model, parameters and results.',
    can('media:upload') ? h('a', { class: 'btn primary', href: '#/detect' }, icon('upload'), 'New detection') : null), counts, h('div', { style: { marginBottom: '16px' } }, filters), list);
  await load();
  return { el: root, cleanup: () => clearTimeout(timer) };
}
