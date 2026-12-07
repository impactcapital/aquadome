import { api, can, session } from '../api.js';
import { h, icon, card, kpi, table, badge, toast, banner, field, pageHead, fmtTime, fmtNum, empty, classSwatch, classColor, statusBadge, fill } from '../ui.js';
import { hbars, lineChart } from '../charts.js';

export default async function reports() {
  const staff = can('feeds:manage');
  const root = h('div');
  const out = h('div', { class: 'col gap-lg', style: { marginTop: '16px' } });
  const from = h('input', { class: 'input', type: 'date' }), to = h('input', { class: 'input', type: 'date' }), tenant = h('input', { class: 'input', placeholder: 'All tenants' });
  let last = null;

  async function generate() {
    fill(out, h('div', { class: 'muted' }, 'Generating…'));
    try {
      const q = { date_from: from.value, date_to: to.value, tenant_id: tenant.value };
      const { report } = await api('/reports/summary', { query: q }); last = { report, q };
      draw();
    } catch (e) { fill(out, banner('bad', e.message)); }
  }

  function draw() {
    const r = last.report, t = r.totals;
    const classes = Object.entries(r.by_class).map(([c, n]) => ({ label: c, value: n, color: classColor(c) }));
    const narrative = h('div');
    fill(out, 
      h('div', { class: 'row between' }, h('div', { class: 'muted' }, `Scope: ${r.scope.tenant}${r.scope.from ? ` · from ${r.scope.from.slice(0, 10)}` : ''}${r.scope.to ? ` to ${r.scope.to.slice(0, 10)}` : ''} · generated ${fmtTime(r.generated.at)}`),
        h('div', { class: 'row no-print' }, h('button', { class: 'btn', onclick: () => window.print() }, icon('report'), 'Print / save as PDF'),
          can('reports:ai') ? h('button', { class: 'btn', onclick: async (e) => { e.target.disabled = true; fill(narrative, h('span', { class: 'muted' }, 'Writing summary…')); try { const res = await api('/reports/summary/narrative', { method: 'POST', query: last.q, json: { audience: 'agency' } }); const n = res.narrative; fill(narrative, card('Summary', h('div', { class: 'col' }, badge(n.source === 'claude' ? `Written by Claude (${n.model})` : 'Template summary (AI unavailable)', n.source === 'claude' ? 'brand' : ''), h('p', { style: { margin: 0, whiteSpace: 'pre-wrap' } }, n.text), h('p', { class: 'small muted', style: { margin: 0 } }, n.disclaimer)), { iconName: 'wave' })); } catch (er) { fill(narrative, banner('bad', er.message)); } e.target.disabled = false; } }, icon('wave'), 'AI summary') : null)),
      t.synthetic_demo_records ? banner('warn', `${t.synthetic_demo_records} of these records came from the synthetic demo model. Their counts are fake and must not be used as findings.`) : null,
      narrative,
      h('div', { class: 'grid g3' }, kpi('records', fmtNum(t.records), 'Completed records'), kpi('eye', fmtNum(t.objects), 'Objects detected'), kpi('check', fmtNum(t.reviewed_frames), 'Frames reviewed by a person')),
      h('div', { class: 'grid g2' }, card('Objects by class', classes.length ? hbars(classes) : empty('No objects detected'), { iconName: 'cube' }),
        card('Objects per day', r.objects_per_day.length ? lineChart([{ values: r.objects_per_day.map((d) => d.objects), area: true }], { xLabels: r.objects_per_day.map((d) => d.date.slice(5)), height: 200 }) : empty('No data in range'), { iconName: 'dashboard' })),
      h('div', { class: 'grid g2' }, card('Records by media type', hbars(Object.entries(r.by_media_kind).map(([k, v]) => ({ label: k, value: v }))), { iconName: 'film' }), card('Records by model', hbars(Object.entries(r.by_model).map(([k, v]) => ({ label: k.slice(0, 18), value: v }))), { iconName: 'cube' })),
      card('Limitations', h('ul', { style: { margin: 0, paddingLeft: '18px' } }, r.limitations.map((x) => h('li', { class: 'small' }, x))), { iconName: 'info' }));
  }

  const recent = h('div');
  const rec = await api('/records', { query: { status: 'completed', limit: 10 } });
  recent.append(card('Recent records: open a printable evidence report', rec.items.length ? table([{ label: 'Record', render: (j) => h('a', { href: `#/records/${j.id}` }, j.code) }, { label: 'File', render: (j) => j.media.original_name },
    { label: 'Objects', class: 'num', render: (j) => j.summary.objects ?? '—' }, { label: 'Model', render: (j) => h('span', null, j.model_name, j.is_demo ? [' ', badge('DEMO', 'warn')] : null) },
    { label: '', class: 'right', render: (j) => h('a', { class: 'btn sm', href: `/api/reports/records/${j.id}/html`, target: '_blank', rel: 'noopener' }, icon('report'), 'Report') }], rec.items) : empty('No completed records yet'), { pad: false, iconName: 'report' }));

  root.append(pageHead('Reports', 'Detection summaries with provenance. These reports describe what was detected; they make no legal determinations.'),
    card(null, h('div', { class: 'form-grid', style: { gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))' } }, field('From', from), field('To', to), staff ? field('Tenant', tenant) : null, h('div', { style: { alignSelf: 'end' } }, h('button', { class: 'btn primary', onclick: generate }, icon('report'), 'Generate summary')))),
    out, h('div', { style: { marginTop: '16px' } }, recent));
  await generate();
  return root;
}
