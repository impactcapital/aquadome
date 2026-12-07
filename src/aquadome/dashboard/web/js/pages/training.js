import { api } from '../api.js';
import { h, icon, card, kpi, table, badge, toast, banner, field, slider, pageHead, statusBadge, fmtTime, fmtNum, empty, confirmDialog, classSwatch, fill } from '../ui.js';
import { lineChart } from '../charts.js';

export default async function training() {
  let ov = await api('/training/overview');
  let datasets = (await api('/training/datasets')).items;
  let runs = (await api('/training/runs')).items;
  let openRun = runs[0] ? runs[0].id : null;
  let timer = null;
  const root = h('div');
  const body = h('div', { class: 'col gap-lg' });
  const detailEl = h('div');

  const reload = async () => { [ov, datasets, runs] = await Promise.all([api('/training/overview'), api('/training/datasets').then((r) => r.items), api('/training/runs').then((r) => r.items)]); draw(); };

  function stepsCard() {
    const n = ov.reviewed_total, rec = ov.recommended_min_frames;
    const steps = [['1', 'Review frames', `Open a record and verify the boxes. ${fmtNum(n)} reviewed so far (aim for ${rec}+ across several flights).`], ['2', 'Build a dataset', 'Reviewed frames are split by source video (no leakage) and exported as COCO.'],
      ['3', 'Train', 'Fine-tune RF-DETR on a GPU machine. Metrics stream in from the run.'], ['4', 'Promote', 'Compare the candidate on the Models page, then set it as default.']];
    return card('How the training loop works', h('div', { class: 'grid g4' }, steps.map(([k, t, d]) => h('div', { class: 'col', style: { gap: '4px' } }, h('div', { class: 'row' }, h('span', { class: 'avatar' }, k), h('b', null, t)), h('div', { class: 'small muted' }, d)))), { iconName: 'train' });
  }

  function datasetCard() {
    const name = h('input', { class: 'input', placeholder: 'e.g. miami-biscayne-v1' });
    const scope = h('input', { class: 'input', placeholder: 'All tenants' });
    const minf = h('input', { class: 'input num', type: 'number', min: 4, value: 30 });
    const btn = h('button', { class: 'btn primary', onclick: async () => {
      btn.disabled = true;
      try { await api('/training/datasets', { method: 'POST', json: { name: name.value, tenant_scope: scope.value || null, min_frames: Number(minf.value) } }); toast('Dataset built', 'ok'); name.value = ''; await reload(); } catch (e) { toast(e.message, 'bad'); }
      btn.disabled = false;
    } }, icon('plus'), 'Build dataset');
    return card('Datasets', h('div', { class: 'col' },
      h('div', { class: 'form-grid' }, field('Name', name), field('Tenant scope', scope, 'Leave empty to use every tenant.'), field('Minimum frames', minf, 'Refuse to build below this.'), h('div', { style: { alignSelf: 'end' } }, btn)),
      datasets.length ? table([{ label: 'Dataset', render: (d) => h('div', null, h('b', null, d.name), h('div', { class: 'small muted' }, fmtTime(d.created_at), d.tenant_scope ? ` · ${d.tenant_scope}` : '')) },
        { label: 'Train / valid / test', class: 'num', render: (d) => `${d.stats.images.train} / ${d.stats.images.valid} / ${d.stats.images.test}` }, { label: 'Source media', class: 'num', render: (d) => d.stats.media },
        { label: 'Boxes', render: (d) => { const t = {}; for (const s of Object.values(d.stats.boxes)) for (const [c, n] of Object.entries(s)) t[c] = (t[c] || 0) + n; return h('div', { class: 'row', style: { gap: '4px' } }, Object.entries(t).map(([c, n]) => h('span', { class: 'badge' }, classSwatch(c), n))); } },
        { label: 'Notes', render: (d) => (d.stats.warnings.length ? h('span', { class: 'small', style: { color: 'var(--warn)' } }, d.stats.warnings[0]) : badge('OK', 'ok')) }], datasets) : empty('No datasets yet', 'Review some frames first.')), { iconName: 'records' });
  }

  function runCard() {
    const ds = h('select', { class: 'select' }, datasets.map((d) => h('option', { value: d.id }, `${d.name} (${d.stats.images.train + d.stats.images.valid + d.stats.images.test} frames)`)));
    const base = h('select', { class: 'select' }, ov.bases.map((b) => h('option', { value: b.id, selected: b.id === 'rfdetr-small-coco' }, b.name)));
    const be = h('select', { class: 'select' }, Object.entries(ov.backends).map(([k, v]) => h('option', { value: k, disabled: !v.available, selected: k === 'rfdetr' && v.available }, v.label + (v.available ? '' : ' (unavailable)'))));
    const name = h('input', { class: 'input', placeholder: 'e.g. vessel-detector-v1' });
    const epochs = h('input', { class: 'input num', type: 'number', min: 1, max: 500, value: 20 }), batch = h('input', { class: 'input num', type: 'number', min: 1, value: 4 }), acc = h('input', { class: 'input num', type: 'number', min: 1, value: 4 }), lr = h('input', { class: 'input num', type: 'number', step: 'any', value: 0.0001 });
    const reasons = Object.entries(ov.backends).filter(([, v]) => !v.available && v.reason).map(([k, v]) => `${v.label}: ${v.reason}`);
    const btn = h('button', { class: 'btn primary', disabled: !datasets.length, onclick: async () => {
      btn.disabled = true;
      try { const r = await api('/training/runs', { method: 'POST', json: { name: name.value || `run-${Date.now()}`, dataset_id: ds.value, base_model_id: base.value, backend: be.value, epochs: Number(epochs.value), batch_size: Number(batch.value), grad_accum_steps: Number(acc.value), lr: Number(lr.value) } }); openRun = r.run.id; toast('Training started', 'ok'); await reload(); } catch (e) { toast(e.message, 'bad'); }
      btn.disabled = false;
    } }, icon('play'), 'Start run');
    return card('Training runs', h('div', { class: 'col' }, reasons.length ? banner('warn', reasons.join(' ')) : null,
      h('div', { class: 'form-grid' }, field('Run name', name), field('Dataset', ds), field('Base model', base, 'Apache-2.0 RF-DETR only.'), field('Backend', be),
        field('Epochs', epochs), field('Batch size', batch), field('Gradient accumulation', acc), field('Learning rate', lr)), h('div', null, btn),
      runs.length ? table([{ label: 'Run', render: (r) => h('button', { class: 'linkbtn', onclick: () => { openRun = r.id; drawDetail(); } }, r.name) },
        { label: 'Status', render: (r) => statusBadge(r.status) }, { label: 'Progress', render: (r) => h('div', { class: 'progress', style: { width: '110px' } }, h('i', { style: { width: `${Math.round(r.progress * 100)}%` } })) },
        { label: 'Epochs', class: 'num', render: (r) => `${r.epochs_done}/${r.hyperparams.epochs}` }, { label: 'Backend', render: (r) => r.backend }, { label: 'Started', class: 'nowrap', render: (r) => fmtTime(r.started_at || r.created_at) },
        { label: 'Result', render: (r) => (r.result_model_id ? h('a', { href: '#/models' }, r.result_model_id) : '—') }], runs, { rowClass: (r) => (r.id === openRun ? 'sel' : '') }) : empty('No runs yet')), { iconName: 'train' });
  }

  async function drawDetail() {
    if (!openRun) { fill(detailEl, ); return; }
    let r;
    try { r = (await api(`/training/runs/${openRun}`)).run; } catch { fill(detailEl, ); return; }
    const hist = r.metrics_history, xs = hist.map((x) => String(x.epoch));
    const series = [];
    if (hist.some((x) => x.train_loss != null)) series.push({ values: hist.map((x) => x.train_loss ?? null), color: 'var(--warn)' });
    if (hist.some((x) => x.val_loss != null)) series.push({ values: hist.map((x) => x.val_loss ?? null), color: 'var(--bad)' });
    const map = hist.map((x) => x.ema_map50 ?? x.map50 ?? null);
    fill(detailEl, card(`Run: ${r.name}`, h('div', { class: 'col' },
      h('div', { class: 'row' }, statusBadge(r.status), badge(r.backend), r.result_model_id ? badge(`Model ${r.result_model_id}`, 'brand') : null,
        ['queued', 'running'].includes(r.status) ? h('button', { class: 'btn sm danger', onclick: async () => { if (await confirmDialog('Stop this training run?', { danger: true, confirmLabel: 'Stop run' })) { try { await api(`/training/runs/${r.id}/cancel`, { method: 'POST' }); toast('Stopping…'); } catch (e) { toast(e.message, 'bad'); } } } }, 'Stop') : null),
      r.error ? banner('bad', r.error) : null,
      hist.length ? h('div', { class: 'grid g2' }, card('Loss', lineChart(series.length ? series : [{ values: [] }], { xLabels: xs, height: 200 }), { iconName: 'train' }), card('Validation mAP50', lineChart([{ values: map, color: 'var(--ok)' }], { xLabels: xs, height: 200, yMax: 1, yFormat: (v) => v }), { iconName: 'check' })) : h('p', { class: 'muted' }, r.backend === 'dry-run' ? 'A dry run validates the dataset only; it trains nothing and reports no metrics.' : 'Waiting for the first epoch…'),
      h('details', null, h('summary', { class: 'muted', style: { cursor: 'pointer' } }, 'Training log (tail)'), h('div', { class: 'pre' }, r.log_tail || '(empty)')))));
    clearTimeout(timer);
    if (['queued', 'running'].includes(r.status)) timer = setTimeout(async () => { await reload().catch(() => {}); }, 3000);
  }

  function draw() {
    fill(body, h('div', { class: 'grid g4' }, kpi('eye', fmtNum(ov.reviewed_total), 'Reviewed frames'), kpi('records', ov.datasets, 'Datasets'), kpi('train', ov.runs, 'Training runs'),
      kpi('cube', ov.backends.rfdetr.available ? 'Ready' : 'Not installed', 'RF-DETR training backend')), stepsCard(), datasetCard(), runCard(), detailEl);
    drawDetail();
  }
  root.append(pageHead('Training', 'Turn reviewed frames into a better detector for your waters. Fine-tuning needs the training extras and, realistically, a GPU.'), body);
  draw();
  return { el: root, cleanup: () => clearTimeout(timer) };
}
