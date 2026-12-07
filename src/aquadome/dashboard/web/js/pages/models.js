import { api, can } from '../api.js';
import { h, icon, card, table, badge, toast, banner, field, slider, pageHead, fmtTime, fmtPct, empty, classSwatch, classColor, copyText, fill } from '../ui.js';
import { hbars } from '../charts.js';

export default async function models() {
  let data = await api('/models');
  const manage = can('models:manage');
  const root = h('div');
  const catalog = h('div'), defaultsEl = h('div'), compareEl = h('div'), chartEl = h('div');

  const refresh = async () => { data = await api('/models'); draw(); window.dispatchEvent(new Event('aq:models-changed')); };

  function roleBadge(m) {
    if (m.license_status === 'blocked') return badge('Blocked', 'bad');
    if (data.effective_default_model_id === m.id) return badge('Default', 'brand');
    return badge(m.role === 'candidate' ? 'Candidate' : 'Standby');
  }
  function statusBadgeOf(m) {
    if (m.license_status === 'blocked') return badge('License blocked', 'bad');
    if (!m.enabled) return badge('Disabled');
    return badge('Available', 'ok');
  }
  const metric = (m, k) => (m.metrics && m.metrics[k] != null ? fmtPct(m.metrics[k], 2) : h('span', { class: 'faint' }, m.is_demo ? 'n/a' : 'Not evaluated'));

  function drawCatalog() {
    fill(catalog, card('Model list', h('div', null, table([
      { label: 'Model', render: (m) => h('div', null, h('div', null, h('b', null, m.display_name), m.is_demo ? [' ', badge('DEMO', 'warn')] : null), h('div', { class: 'small muted' }, m.family + (m.variant ? ` · ${m.variant}` : ''), m.parent_id ? ` · from ${m.parent_id}` : ''),
        m.license_status === 'blocked' ? h('div', { class: 'small', style: { color: 'var(--bad)', maxWidth: '420px' } }, m.license_note) : null) },
      { label: 'Role', render: roleBadge }, { label: 'Status', render: statusBadgeOf },
      { label: 'License', render: (m) => badge(m.license_spdx || '—', m.license_status === 'blocked' ? 'bad' : 'ok') },
      { label: 'Classes', render: (m) => h('div', { class: 'row', style: { gap: '4px' } }, (m.classes || []).slice(0, 5).map((c) => h('span', { class: 'badge' }, classSwatch(c in {} ? c : c), c))) },
      { label: 'mAP50', class: 'num', render: (m) => metric(m, 'map50') }, { label: 'mAP50-95', class: 'num', render: (m) => metric(m, 'map50_95') },
      { label: 'Version', render: (m) => (m.version_hash ? h('code', null, m.version_hash.slice(0, 10)) : h('span', { class: 'faint' }, '—')) },
      { label: 'Trained', class: 'nowrap', render: (m) => fmtTime(m.trained_on) },
      manage ? { label: 'Actions', class: 'nowrap', render: (m) => (m.license_status === 'blocked' ? h('span', { class: 'faint small' }, 'Not allowed') : h('div', { class: 'row', style: { gap: '4px' } },
        data.effective_default_model_id === m.id ? h('span', { class: 'faint small' }, 'Current default') : h('button', { class: 'btn sm', disabled: !m.enabled, onclick: async () => { try { await api(`/models/${m.id}`, { method: 'PATCH', json: { role: 'default' } }); toast(`${m.display_name} is now the default`, 'ok'); refresh(); } catch (e) { toast(e.message, 'bad'); } } }, 'Set as default'),
        h('button', { class: 'btn sm ghost', onclick: async () => { try { await api(`/models/${m.id}`, { method: 'PATCH', json: { enabled: !m.enabled } }); refresh(); } catch (e) { toast(e.message, 'bad'); } } }, m.enabled ? 'Disable' : 'Enable'))) } : null,
    ].filter(Boolean), data.items, { rowClass: (m) => (m.license_status === 'blocked' ? 'dim' : '') }), h('div', { class: 'small muted', style: { padding: '10px 14px' } },
      'Metrics come from a fixed validation split of AquaDome human-reviewed data, not live accuracy. Models with no reviewed data show "Not evaluated". Ultralytics YOLO (AGPL-3.0) and RF-DETR XL/2XL (PML-1.0) are listed but blocked by license policy.')), { pad: false, iconName: 'cube' }));
    const withMetrics = data.items.filter((m) => m.metrics && m.metrics.map50_95 != null);
    fill(chartEl, withMetrics.length ? card('mAP50-95 by model', hbars(withMetrics.map((m) => ({ label: m.display_name.slice(0, 18), value: m.metrics.map50_95 })), { max: 1, format: (v) => fmtPct(v, 1) }), { iconName: 'train' }) : '');
  }

  function drawDefaults() {
    const d = data.defaults, usable = data.items.filter((m) => m.usable);
    const sel = h('select', { class: 'select', disabled: !manage }, usable.map((m) => h('option', { value: m.id, selected: m.id === data.effective_default_model_id }, m.display_name)));
    const conf = slider({ min: 0.05, max: 0.95, step: 0.05, value: d.confidence }), iou = slider({ min: 0.1, max: 0.95, step: 0.05, value: d.iou });
    const size = h('select', { class: 'select', disabled: !manage }, [416, 512, 640, 800, 1024, 1280].map((n) => h('option', { value: n, selected: n === d.imgsz }, `${n} px`)));
    const stride = h('input', { class: 'input num', type: 'number', min: 1, max: 60, value: d.video_stride, disabled: !manage });
    if (!manage) [conf, iou].forEach((s) => s.querySelectorAll('input').forEach((i) => { i.disabled = true; }));
    fill(defaultsEl, card('Inference defaults', h('div', { class: 'col' }, field('Default model', sel), field('Confidence threshold', conf), field('IoU threshold', iou, 'Used by NMS-based models only (RF-DETR is NMS-free).'),
      field('Input size', size, 'Informational for RF-DETR (fixed per model size).'), field('Video: analyze every Nth frame', stride),
      manage ? h('button', { class: 'btn primary', onclick: async () => { try { await api('/models/defaults', { method: 'PUT', json: { default_model_id: sel.value, confidence: conf.get(), iou: iou.get(), imgsz: Number(size.value), video_stride: Number(stride.value) } }); toast('Defaults saved', 'ok'); refresh(); } catch (e) { toast(e.message, 'bad'); } } }, icon('check'), 'Save settings') : h('p', { class: 'small muted' }, 'Only administrators can change global defaults.')), { iconName: 'system' }));
  }

  function drawCompare() {
    if (!can('detect:run')) { fill(compareEl, ); return; }
    const usable = data.items.filter((m) => m.usable);
    const picks = new Map(usable.slice(0, 3).map((m) => [m.id, true]));
    const conf = slider({ min: 0.05, max: 0.95, step: 0.05, value: data.defaults.confidence }), iou = slider({ min: 0.1, max: 0.95, step: 0.05, value: data.defaults.iou });
    const results = h('div', { class: 'grid g3', style: { marginTop: '14px' } });
    const fileIn = h('input', { type: 'file', accept: 'image/jpeg,image/png,image/webp', class: 'input' });
    const btn = h('button', { class: 'btn primary', onclick: async () => {
      if (!fileIn.files[0]) return toast('Choose an image first', 'bad');
      const ids = [...picks].filter(([, v]) => v).map(([k]) => k);
      if (!ids.length) return toast('Select at least one model', 'bad');
      btn.disabled = true; fill(results, h('div', { class: 'muted' }, 'Running models…'));
      const fd = new FormData(); fd.append('image', fileIn.files[0]); fd.append('model_ids', ids.join(',')); fd.append('confidence', conf.get()); fd.append('iou', iou.get());
      try { const r = await api('/models/compare', { method: 'POST', form: fd }); await showResults(r, fileIn.files[0], results); } catch (e) { fill(results, banner('bad', e.message)); }
      btn.disabled = false;
    } }, icon('play'), 'Compare');
    fill(compareEl, card('Same-image comparison', h('div', { class: 'col' }, h('p', { class: 'muted', style: { margin: 0 } }, 'One image, one set of thresholds, several models. Results are not saved.'),
      h('div', { class: 'grid g3' }, field('Image', fileIn), field('Confidence', conf), field('IoU', iou)),
      h('div', { class: 'row' }, ...usable.map((m) => h('label', { class: 'chip' }, h('input', { type: 'checkbox', checked: !!picks.get(m.id), onchange: (e) => picks.set(m.id, e.target.checked) }), m.display_name + (m.is_demo ? ' (demo)' : ''))), btn), results), { iconName: 'eye' }));
  }

  async function showResults(r, file, container) {
    const url = URL.createObjectURL(file);
    const image = await new Promise((res) => { const i = new Image(); i.onload = () => res(i); i.src = url; });
    fill(container, ...r.results.map((m) => {
      const c = h('canvas', { width: image.naturalWidth, height: image.naturalHeight, style: { width: '100%', height: 'auto', display: 'block', borderRadius: '8px' } });
      if (!m.error) {
        const g = c.getContext('2d'); g.drawImage(image, 0, 0); g.lineWidth = Math.max(2, c.width / 500);
        for (const b of m.boxes) { g.strokeStyle = classColor(b.class_name); g.strokeRect(b.x1, b.y1, b.x2 - b.x1, b.y2 - b.y1); }
      }
      return h('div', { class: 'card' }, h('div', { class: 'card-h' }, h('b', null, m.name || m.model_id), m.error ? badge('Unavailable', 'bad') : badge(`${m.objects} objects`, 'brand')),
        h('div', { class: 'card-b col' }, m.error ? h('div', { class: 'small', style: { color: 'var(--bad)' } }, m.error) : [c, h('div', { class: 'small muted' }, `${m.ms} ms${m.is_demo ? ' · DEMO output' : ''}`)]));
    }));
    URL.revokeObjectURL(url);
  }

  function draw() { drawCatalog(); drawDefaults(); drawCompare(); }
  root.append(pageHead('Models', 'Detection model catalog, license policy, defaults and side-by-side comparison.'), h('div', { class: 'col gap-lg' }, catalog, h('div', { class: 'grid g-wide' }, defaultsEl, chartEl), compareEl));
  draw();
  return root;
}
