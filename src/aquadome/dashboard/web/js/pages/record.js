import { api, can, session } from '../api.js';
import { h, icon, card, statusBadge, badge, fmtBytes, fmtDur, fmtTime, fmtPct, toast, banner, confirmDialog, modal, field, slider, classSwatch, classColor, CLASS_COLORS, table, copyText, empty, clear, fill } from '../ui.js';

const CLASSES = Object.keys(CLASS_COLORS);
const HANDLE = 9; // px (display space)

export default async function record({ params, go }) {
  const id = params.id;
  let rec = (await api(`/records/${id}`)).record;
  const root = h('div');
  let timers = [];
  const cleanup = () => { timers.forEach(clearInterval); timers = []; window.removeEventListener('keydown', onKey); };

  // Still processing: show progress and reload when finished.
  if (['queued', 'processing'].includes(rec.status)) {
    const bar = h('i', { style: { width: '0%' } });
    root.append(head(), card('Processing', h('div', { class: 'col' }, h('div', null, statusBadge(rec.status)), h('div', { class: 'progress' }, bar), h('p', { class: 'muted small' }, 'Frames are analyzed and tracked on the server. You can leave this page.'))));
    const t = setInterval(async () => {
      try { rec = (await api(`/records/${id}`)).record; bar.style.width = `${Math.round(rec.progress * 100)}%`; if (!['queued', 'processing'].includes(rec.status)) { clearInterval(t); go(`/records/${id}`); location.reload(); } } catch { /* retry */ }
    }, 1500);
    timers.push(t);
    return { el: root, cleanup };
  }
  if (rec.status !== 'completed') {
    root.append(head(), banner('bad', h('b', null, rec.status === 'canceled' ? 'This record was canceled.' : 'Detection failed.'), ' ', rec.error || ''));
    return { el: root, cleanup };
  }

  const [det, tracksRes, review] = await Promise.all([
    api(`/records/${id}/detections`), rec.media.kind === 'video' ? api(`/records/${id}/tracks`) : { tracks: [], confirmed: 0 }, api(`/records/${id}/review`),
  ]);
  const media = rec.media, isVideo = media.kind === 'video';
  const stride = det.stride || 1, total = det.frames_total || 1;
  const frameIdx = isVideo ? Array.from({ length: Math.ceil(total / stride) }, (_, i) => i * stride) : [0];
  const byFrame = new Map(det.frames.map((f) => [f.frame_index, f.detections]));
  const reviewed = new Set(review.reviewed_frames);
  const fps = media.fps || 30;
  const canReview = can('records:review') && !rec.is_demo;

  // viewer state
  const st = { pos: 0, minConf: 0, hidden: new Set(), trails: false, playing: false, highlight: null, mode: 'view', edit: null, sel: -1, drag: null, newClass: 'Vessel' };
  const img = new Image();
  let imgScale = 1, imgFor = -1;

  const canvas = h('canvas', { tabindex: 0, 'aria-label': 'Frame viewer' });
  const ctx = canvas.getContext('2d');
  const stage = h('div', { class: 'stage' }, canvas, rec.is_demo ? h('div', { class: 'demo-mark' }, 'DEMO · SYNTHETIC OUTPUT') : null);
  const frameLabel = h('span', { class: 'small muted num' });
  const slide = h('input', { type: 'range', min: 0, max: frameIdx.length - 1, value: 0, 'aria-label': 'Frame' });
  const playBtn = h('button', { class: 'btn sm', onclick: togglePlay }, icon('play'));
  const prevBtn = h('button', { class: 'btn sm', onclick: () => step(-1), title: 'Previous frame (←)' }, icon('back'));
  const nextBtn = h('button', { class: 'btn sm', onclick: () => step(1), title: 'Next frame (→)' }, icon('next'));
  const reviewMap = h('div', { class: 'reviewmap', title: 'Green = reviewed by a person' });
  const legend = h('div', { class: 'legend' });
  const side = h('div');

  slide.addEventListener('input', () => seek(Number(slide.value)));

  function visibleBoxes() {
    const frame = frameIdx[st.pos];
    return (byFrame.get(frame) || []).filter((d) => d.confidence >= st.minConf && !st.hidden.has(d.class_name));
  }

  async function seek(pos) {
    st.pos = Math.max(0, Math.min(frameIdx.length - 1, pos));
    slide.value = st.pos;
    if (st.mode === 'edit') await enterEdit();
    await loadImage();
    draw();
    updateLabels();
  }
  const step = (d) => seek(st.pos + d);

  function loadImage() {
    const frame = frameIdx[st.pos];
    if (imgFor === frame && img.complete && img.naturalWidth) return Promise.resolve();
    return new Promise((resolve) => {
      img.onload = () => { imgFor = frame; imgScale = img.naturalWidth / (media.width || img.naturalWidth); canvas.width = img.naturalWidth; canvas.height = img.naturalHeight; resolve(); };
      img.onerror = () => { toast('Frame could not be loaded (source file purged?)', 'bad'); resolve(); };
      img.src = `/api/records/${id}/frame/${frame}.jpg?max_w=1600`;
    });
  }

  function labelFor(d) { return `${d.track_id ? '#' + d.track_id + ' ' : ''}${d.class_name} ${d.confidence != null ? d.confidence.toFixed(2) : ''}`.trim(); }

  function drawBox(b, { color, label, selected, dashed }) {
    const s = imgScale, lw = Math.max(2, canvas.width / 560);
    const x = b.x1 * s, y = b.y1 * s, w = (b.x2 - b.x1) * s, hh = (b.y2 - b.y1) * s;
    ctx.lineWidth = selected ? lw * 1.8 : lw; ctx.strokeStyle = color; ctx.setLineDash(dashed ? [lw * 3, lw * 2] : []);
    ctx.strokeRect(x, y, w, hh); ctx.setLineDash([]);
    if (label) {
      const fs = Math.max(12, canvas.width / 70); ctx.font = `600 ${fs}px system-ui, sans-serif`;
      const tw = ctx.measureText(label).width + 8, ty = y - fs - 4 < 0 ? y : y - fs - 4;
      ctx.fillStyle = color; ctx.fillRect(x, ty, tw, fs + 4);
      ctx.fillStyle = '#04141f'; ctx.fillText(label, x + 4, ty + fs);
    }
    if (selected) { ctx.fillStyle = '#fff'; for (const [cx, cy] of corners(x, y, w, hh)) { const r = HANDLE * (canvas.width / canvas.getBoundingClientRect().width) / 2; ctx.fillRect(cx - r, cy - r, r * 2, r * 2); ctx.strokeStyle = color; ctx.strokeRect(cx - r, cy - r, r * 2, r * 2); } }
  }
  const corners = (x, y, w, hh) => [[x, y], [x + w, y], [x, y + hh], [x + w, y + hh]];

  function draw() {
    if (!img.naturalWidth) return;
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(img, 0, 0);
    if (st.mode === 'edit' && st.edit) {
      st.edit.forEach((b, i) => drawBox(b, { color: classColor(b.class_name), label: `${b.class_name}${b.origin === 'model' ? ' ·model' : ''}`, selected: i === st.sel, dashed: b.origin === 'model' }));
      if (st.drag && st.drag.kind === 'draw') drawBox(st.drag.box, { color: classColor(st.newClass), selected: false, dashed: true });
      return;
    }
    if (st.trails && isVideo) {
      const cur = frameIdx[st.pos], from = Math.max(0, st.pos - 40), pts = new Map();
      for (let p = from; p <= st.pos; p++) for (const d of byFrame.get(frameIdx[p]) || []) if (d.track_id) { (pts.get(d.track_id) || pts.set(d.track_id, []).get(d.track_id)).push([(d.x1 + d.x2) / 2 * imgScale, (d.y1 + d.y2) / 2 * imgScale, d.class_name]); }
      ctx.lineWidth = Math.max(2, canvas.width / 700);
      for (const arr of pts.values()) { ctx.strokeStyle = classColor(arr[0][2]); ctx.globalAlpha = 0.7; ctx.beginPath(); arr.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y))); ctx.stroke(); ctx.globalAlpha = 1; }
    }
    for (const d of visibleBoxes()) drawBox(d, { color: classColor(d.class_name), label: labelFor(d), selected: st.highlight != null && d.track_id === st.highlight });
  }

  function updateLabels() {
    const frame = frameIdx[st.pos];
    frameLabel.textContent = isVideo ? `Frame ${frame} · ${(frame / fps).toFixed(2)}s · ${st.pos + 1}/${frameIdx.length}` : `${media.width}×${media.height}`;
    const n = (byFrame.get(frame) || []).length;
    frameLabel.append(` · ${n} detection${n === 1 ? '' : 's'}`, reviewed.has(frame) ? ' · reviewed ✓' : '');
    drawReviewMap();
    drawSide();
  }

  function drawReviewMap() {
    if (!isVideo) { fill(reviewMap, ); return; }
    const buckets = Math.min(120, frameIdx.length), per = frameIdx.length / buckets;
    fill(reviewMap, ...Array.from({ length: buckets }, (_, b) => {
      const lo = Math.floor(b * per), hi = Math.max(lo + 1, Math.floor((b + 1) * per));
      return h('i', { class: frameIdx.slice(lo, hi).some((f) => reviewed.has(f)) ? 'done' : '' });
    }));
  }

  function drawLegend() {
    const counts = {};
    for (const arr of byFrame.values()) for (const d of arr) counts[d.class_name] = (counts[d.class_name] || 0) + 1;
    fill(legend, ...Object.keys(counts).sort().map((c) => h('button', { class: `chip ${st.hidden.has(c) ? 'off' : ''}`, onclick: () => { st.hidden.has(c) ? st.hidden.delete(c) : st.hidden.add(c); drawLegend(); draw(); } }, classSwatch(c), c)));
  }

  // ---- playback ----
  function togglePlay() {
    st.playing = !st.playing;
    fill(playBtn, icon(st.playing ? 'pause' : 'play'));
    if (!st.playing) return;
    (async function loop() {
      while (st.playing && st.pos < frameIdx.length - 1) { const t0 = performance.now(); await seek(st.pos + 1); const wait = Math.max(0, 1000 / Math.min(10, fps / stride) - (performance.now() - t0)); await new Promise((r) => setTimeout(r, wait)); }
      st.playing = false; fill(playBtn, icon('play'));
    })();
  }

  // ---- review / annotation ----
  async function enterEdit() {
    const frame = frameIdx[st.pos];
    const r = await api(`/records/${id}/review`, { query: { frame_index: frame } });
    if (r.is_reviewed) st.edit = r.boxes.map((b) => ({ class_name: b.class_name, x1: b.x1, y1: b.y1, x2: b.x2, y2: b.y2, origin: b.origin, detection_id: b.detection_id }));
    else st.edit = (byFrame.get(frame) || []).filter((d) => d.confidence >= Math.max(st.minConf, 0.0)).map((d) => ({ class_name: d.class_name, x1: d.x1, y1: d.y1, x2: d.x2, y2: d.y2, origin: 'model', detection_id: d.id }));
    st.sel = -1; st.mode = 'edit';
  }

  function toImg(e) { const r = canvas.getBoundingClientRect(); return { x: ((e.clientX - r.left) / r.width) * canvas.width / imgScale, y: ((e.clientY - r.top) / r.height) * canvas.height / imgScale, k: canvas.getBoundingClientRect().width / canvas.width / 1 }; }
  function hit(p) {
    const k = canvas.width / canvas.getBoundingClientRect().width / imgScale, tol = HANDLE * k;
    if (st.sel >= 0) { const b = st.edit[st.sel]; const cs = [[b.x1, b.y1, 'nw'], [b.x2, b.y1, 'ne'], [b.x1, b.y2, 'sw'], [b.x2, b.y2, 'se']]; for (const [cx, cy, c] of cs) if (Math.abs(p.x - cx) < tol && Math.abs(p.y - cy) < tol) return { i: st.sel, corner: c }; }
    for (let i = st.edit.length - 1; i >= 0; i--) { const b = st.edit[i]; if (p.x >= b.x1 && p.x <= b.x2 && p.y >= b.y1 && p.y <= b.y2) return { i, corner: null }; }
    return null;
  }
  canvas.addEventListener('pointerdown', (e) => {
    if (st.mode !== 'edit') {
      const p = toImg(e), frame = frameIdx[st.pos];
      const b = [...(byFrame.get(frame) || [])].reverse().find((d) => p.x >= d.x1 && p.x <= d.x2 && p.y >= d.y1 && p.y <= d.y2);
      st.highlight = b && b.track_id ? b.track_id : null; draw(); drawSide(); return;
    }
    canvas.setPointerCapture(e.pointerId); canvas.focus();
    const p = toImg(e), t = hit(p);
    if (t) { st.sel = t.i; const b = st.edit[t.i]; st.drag = { kind: t.corner ? 'resize' : 'move', corner: t.corner, start: p, orig: { ...b } }; }
    else { st.sel = -1; st.drag = { kind: 'draw', start: p, box: { x1: p.x, y1: p.y, x2: p.x, y2: p.y } }; }
    draw(); drawSide();
  });
  canvas.addEventListener('pointermove', (e) => {
    if (st.mode !== 'edit' || !st.drag) return;
    const p = toImg(e), d = st.drag, dx = p.x - d.start.x, dy = p.y - d.start.y;
    if (d.kind === 'draw') d.box = { x1: Math.min(d.start.x, p.x), y1: Math.min(d.start.y, p.y), x2: Math.max(d.start.x, p.x), y2: Math.max(d.start.y, p.y) };
    else if (d.kind === 'move') { const b = st.edit[st.sel], o = d.orig; b.x1 = o.x1 + dx; b.x2 = o.x2 + dx; b.y1 = o.y1 + dy; b.y2 = o.y2 + dy; b.origin = 'human'; }
    else { const b = st.edit[st.sel], o = d.orig; if (d.corner.includes('w')) b.x1 = Math.min(o.x2 - 2, o.x1 + dx); if (d.corner.includes('e')) b.x2 = Math.max(o.x1 + 2, o.x2 + dx); if (d.corner.includes('n')) b.y1 = Math.min(o.y2 - 2, o.y1 + dy); if (d.corner.includes('s')) b.y2 = Math.max(o.y1 + 2, o.y2 + dy); b.origin = 'human'; }
    draw();
  });
  canvas.addEventListener('pointerup', () => {
    if (st.mode !== 'edit' || !st.drag) return;
    const d = st.drag; st.drag = null;
    if (d.kind === 'draw') {
      const w = d.box.x2 - d.box.x1, hh = d.box.y2 - d.box.y1;
      if (w > 6 / imgScale && hh > 6 / imgScale) { st.edit.push({ class_name: st.newClass, ...d.box, origin: 'human' }); st.sel = st.edit.length - 1; }
    }
    const b = st.sel >= 0 ? st.edit[st.sel] : null;
    if (b) { b.x1 = Math.max(0, b.x1); b.y1 = Math.max(0, b.y1); b.x2 = Math.min(media.width, b.x2); b.y2 = Math.min(media.height, b.y2); }
    draw(); drawSide();
  });

  function onKey(e) {
    if (['INPUT', 'SELECT', 'TEXTAREA'].includes(document.activeElement.tagName) && document.activeElement.type !== 'range') return;
    if (e.key === 'ArrowRight') step(1); else if (e.key === 'ArrowLeft') step(-1);
    else if (st.mode === 'edit') {
      if ((e.key === 'Delete' || e.key === 'Backspace') && st.sel >= 0) { e.preventDefault(); st.edit.splice(st.sel, 1); st.sel = -1; draw(); drawSide(); }
      else if (e.key === 'Enter') { e.preventDefault(); saveReview(); }
      else if (/^[1-5]$/.test(e.key)) { const c = CLASSES[Number(e.key) - 1]; if (st.sel >= 0) { st.edit[st.sel].class_name = c; st.edit[st.sel].origin = 'human'; } else st.newClass = c; draw(); drawSide(); }
    }
  }
  window.addEventListener('keydown', onKey);

  async function saveReview(advance = true) {
    const frame = frameIdx[st.pos];
    try {
      await api(`/records/${id}/frames/${frame}/annotations`, { method: 'PUT', json: { boxes: st.edit.map((b) => ({ class_name: b.class_name, x1: b.x1, y1: b.y1, x2: b.x2, y2: b.y2, origin: b.origin, detection_id: b.detection_id ?? null })) } });
      reviewed.add(frame); toast(`Frame ${frame} saved as reviewed (${st.edit.length} box${st.edit.length === 1 ? '' : 'es'})`, 'ok');
      if (advance && isVideo) { const next = frameIdx.findIndex((f, i) => i > st.pos && !reviewed.has(f)); if (next >= 0) { await seek(next); return; } }
      draw(); updateLabels();
    } catch (e) { toast(e.message, 'bad'); }
  }
  async function clearReview() {
    const frame = frameIdx[st.pos];
    try { await api(`/records/${id}/frames/${frame}/annotations`, { method: 'DELETE' }); reviewed.delete(frame); st.mode = 'view'; await seek(st.pos); toast('Review cleared'); } catch (e) { toast(e.message, 'bad'); }
  }
  async function setMode(mode) {
    if (mode === 'edit') { if (!canReview) return; await enterEdit(); } else { st.mode = 'view'; st.edit = null; st.sel = -1; }
    draw(); drawSide();
  }

  // ---- side panel ----
  let tab = 'summary';
  function tabs() {
    const items = [['summary', 'Summary'], isVideo ? ['tracks', 'Tracks'] : null, ['review', 'Review'], ['report', 'Report']].filter(Boolean);
    return h('div', { class: 'tabs' }, items.map(([k, label]) => h('button', { class: `tab ${tab === k ? 'active' : ''}`, onclick: () => { tab = k; if (k !== 'review' && st.mode === 'edit') setMode('view'); drawSide(); } }, label)));
  }

  function summaryTab() {
    const s = rec.summary || {};
    const by = Object.entries(s.by_class || {});
    return h('div', { class: 'col' },
      h('div', { class: 'row' }, ...by.map(([c, n]) => h('span', { class: 'badge' }, classSwatch(c), `${n} ${c}`)), by.length ? null : badge('No objects detected')),
      h('dl', { class: 'kv' },
        h('dt', null, 'Objects'), h('dd', null, `${s.objects ?? '—'}${isVideo ? ' (unique tracks)' : ''}`),
        isVideo ? [h('dt', null, 'Peak per frame'), h('dd', null, s.peak_objects_per_frame ?? '—')] : null,
        h('dt', null, 'Mean confidence'), h('dd', null, fmtPct(s.mean_confidence)),
        h('dt', null, 'Model'), h('dd', null, rec.model_name, rec.is_demo ? [' ', badge('DEMO', 'warn')] : null),
        h('dt', null, 'Parameters'), h('dd', null, `conf ${rec.params.confidence} · IoU ${rec.params.iou} · tiling ${rec.params.tiling}${isVideo ? ` · every ${stride} frame(s)` : ''}`),
        isVideo ? [h('dt', null, 'Processed'), h('dd', null, `${s.frames_processed} of ${s.frames_total} frames (${s.processing_fps} fps)`)] : null,
        h('dt', null, 'Source'), h('dd', null, media.original_name),
        h('dt', null, 'Size'), h('dd', null, `${media.width}×${media.height}${isVideo ? ` · ${fmtDur(media.duration_s)} · ${(media.fps || 0).toFixed(1)} fps` : ''} · ${fmtBytes(media.size_bytes)}`),
        h('dt', null, 'SHA-256'), h('dd', null, h('code', null, media.sha256.slice(0, 20) + '…'), ' ', h('button', { class: 'linkbtn', onclick: () => copyText(media.sha256) }, 'copy')),
        h('dt', null, 'Telemetry'), h('dd', null, media.telemetry_sha256 ? `${media.telemetry_frames} samples · ${media.telemetry_sha256.slice(0, 12)}…` : 'None attached'),
        h('dt', null, 'Hardware tier'), h('dd', null, media.hardware_tier),
        h('dt', null, 'Retention'), h('dd', null, media.legal_hold ? 'Legal hold' : media.expires_at ? `Imagery purged after ${fmtTime(media.expires_at)}` : 'No automatic purge'),
        h('dt', null, 'Submitted'), h('dd', null, `${rec.submitted_by} · ${fmtTime(rec.created_at)}`)),
      can('system:admin') ? h('button', { class: 'btn sm', onclick: async () => { try { const r = await api(`/admin/media/${media.id}/legal-hold`, { method: 'PATCH', json: { legal_hold: !media.legal_hold } }); media.legal_hold = r.legal_hold; toast(r.legal_hold ? 'Legal hold set' : 'Legal hold removed', 'ok'); drawSide(); } catch (e) { toast(e.message, 'bad'); } } }, icon('lock'), media.legal_hold ? 'Remove legal hold' : 'Place legal hold') : null);
  }

  function tracksTab() {
    if (!tracksRes.tracks.length) return empty('No tracks', 'Tracks appear when an object is seen in at least two sampled frames.');
    return h('div', null, h('p', { class: 'small muted' }, `${tracksRes.confirmed} confirmed track(s). Click a row to jump to its first frame.`),
      table([{ label: 'ID', render: (t) => `#${t.track_id}` }, { label: 'Class', render: (t) => h('span', { class: 'row', style: { gap: '5px' } }, classSwatch(t.class_name), t.class_name) },
        { label: 'Seen', class: 'num', render: (t) => `${t.first_t_s}s–${t.last_t_s}s` }, { label: 'Hits', class: 'num', render: (t) => t.hits }, { label: 'Conf', class: 'num', render: (t) => t.mean_confidence }],
      tracksRes.tracks, { rowClass: (t) => (t.track_id === st.highlight ? 'sel' : t.confirmed ? '' : 'dim'), onRowClick: (t) => { st.highlight = t.track_id; seek(frameIdx.findIndex((f) => f >= t.first_frame) >= 0 ? frameIdx.findIndex((f) => f >= t.first_frame) : 0); } }));
  }

  function reviewTab() {
    if (rec.is_demo) return banner('warn', 'Synthetic demo output cannot be reviewed or used as training data.');
    if (!canReview) return banner('info', 'Your role can view results but not edit review labels.');
    const frame = frameIdx[st.pos];
    const done = [...reviewed].length;
    if (st.mode !== 'edit') {
      return h('div', { class: 'col' },
        h('p', { class: 'muted' }, 'Verify what the model found: fix classes, move or resize boxes, delete false alarms, and draw boxes for anything it missed. Each saved frame becomes ground truth for training.'),
        h('div', { class: 'row' }, badge(`${done} frame${done === 1 ? '' : 's'} reviewed`, done ? 'ok' : ''), reviewed.has(frame) ? badge('This frame: reviewed', 'ok') : null),
        h('button', { class: 'btn primary', onclick: () => setMode('edit') }, icon('edit'), reviewed.has(frame) ? 'Edit review of this frame' : 'Review this frame'));
    }
    const selBox = st.sel >= 0 ? st.edit[st.sel] : null;
    const cls = h('select', { class: 'select', onchange: (e) => { if (selBox) { selBox.class_name = e.target.value; selBox.origin = 'human'; } else st.newClass = e.target.value; draw(); drawSide(); } },
      CLASSES.map((c, i) => h('option', { value: c, selected: c === (selBox ? selBox.class_name : st.newClass) }, `${i + 1} · ${c}`)));
    return h('div', { class: 'col' },
      h('div', { class: 'banner' }, icon('info'), h('div', { class: 'small' }, 'Drag empty space to draw a box. Click a box to select, move or resize it. Delete removes it. 1-5 sets the class, Enter saves, arrows change frame. Dashed boxes are unverified model suggestions.')),
      field(selBox ? 'Class of selected box' : 'Class for new boxes', cls),
      h('div', { class: 'row' }, h('button', { class: 'btn sm danger', disabled: !selBox, onclick: () => { st.edit.splice(st.sel, 1); st.sel = -1; draw(); drawSide(); } }, icon('trash'), 'Delete box'),
        h('button', { class: 'btn sm', onclick: () => { st.edit.forEach((b) => { b.origin = b.origin; }); toast('Model suggestions kept as-is'); } }, 'Keep suggestions')),
      h('div', { class: 'small muted' }, `${st.edit.length} box${st.edit.length === 1 ? '' : 'es'} on this frame`),
      h('div', { class: 'row' }, h('button', { class: 'btn primary', onclick: () => saveReview(true) }, icon('check'), st.edit.length ? 'Save & next' : 'Save: no objects here'),
        h('button', { class: 'btn', onclick: () => setMode('view') }, 'Cancel'),
        reviewed.has(frame) ? h('button', { class: 'btn danger sm', onclick: clearReview }, 'Clear review') : null));
  }

  let narrativeBox = h('div');
  function reportTab() {
    const base = `/api/reports/records/${id}`;
    return h('div', { class: 'col' },
      rec.is_demo ? banner('warn', 'Synthetic demo output: not usable as evidence.') : null,
      h('div', { class: 'row' },
        h('a', { class: 'btn', href: `${base}/html`, target: '_blank', rel: 'noopener' }, icon('report'), 'Open printable report'),
        h('a', { class: 'btn sm', href: `/api/records/${id}/export?format=csv`, download: '' }, icon('download'), 'CSV'),
        h('a', { class: 'btn sm', href: `/api/records/${id}/export?format=json`, download: '' }, icon('download'), 'JSON'),
        h('a', { class: 'btn sm', href: `/api/records/${id}/export?format=geojson`, download: '' }, icon('download'), 'GeoJSON')),
      h('p', { class: 'small muted' }, 'The printable report includes chain of custody (file and telemetry hashes), model and license, review status, limitations and a content hash. Use your browser\'s Print > Save as PDF.'),
      can('reports:ai') ? h('div', { class: 'col' }, h('button', { class: 'btn', onclick: async (e) => {
        e.target.disabled = true; fill(narrativeBox, h('span', { class: 'muted' }, 'Writing summary…'));
        try { const r = await api(`/reports/records/${id}/narrative`, { method: 'POST', json: { audience: 'agency' } }); showNarrative(r.narrative); } catch (er) { fill(narrativeBox, banner('bad', er.message)); }
        e.target.disabled = false;
      } }, icon('wave'), 'Generate AI summary'), narrativeBox) : null);
  }
  function showNarrative(n) {
    fill(narrativeBox, h('div', { class: 'card' }, h('div', { class: 'card-b col' }, h('div', { class: 'row' }, badge(n.source === 'claude' ? `Written by Claude (${n.model})` : 'Template summary (AI unavailable)', n.source === 'claude' ? 'brand' : ''), ),
      h('p', { style: { whiteSpace: 'pre-wrap', margin: 0 } }, n.text), h('p', { class: 'small muted', style: { margin: 0 } }, n.disclaimer))));
  }

  function drawSide() {
    const body = tab === 'summary' ? summaryTab() : tab === 'tracks' ? tracksTab() : tab === 'review' ? reviewTab() : reportTab();
    fill(side, tabs(), body);
    if (tab === 'review' && st.mode !== 'edit') { /* keep view mode */ }
  }

  // ---- header ----
  function head() {
    const actions = [];
    if (can('media:upload')) {
      actions.push(h('button', { class: 'btn', onclick: rerunDialog }, icon('refresh'), 'Re-run'));
      actions.push(h('button', { class: 'btn danger', onclick: async () => { if (await confirmDialog(`Delete ${rec.code} and its detections?`, { title: 'Delete record', confirmLabel: 'Delete', danger: true })) { try { await api(`/records/${id}`, { method: 'DELETE' }); toast('Record deleted', 'ok'); go('/records'); } catch (e) { toast(e.message, 'bad'); } } } }, icon('trash')));
    }
    return h('div', { class: 'page-head' }, h('div', null, h('div', { class: 'row' }, h('a', { href: '#/records', class: 'btn sm ghost' }, icon('back'), 'Records'), statusBadge(rec.status), rec.is_demo ? badge('DEMO', 'warn') : null),
      h('h1', { style: { marginTop: '6px' } }, rec.code), h('p', null, `${rec.media.original_name} · ${rec.model_name}`)), h('div', { class: 'row' }, actions));
  }

  async function rerunDialog() {
    const models = (await api('/models')).items.filter((m) => m.usable);
    const sel = h('select', { class: 'select' }, models.map((m) => h('option', { value: m.id, selected: m.id === rec.model_id }, m.display_name + (m.is_demo ? ' (demo)' : ''))));
    const conf = slider({ min: 0.05, max: 0.95, step: 0.05, value: rec.params.confidence });
    modal({ title: `Re-run ${rec.code}`, body: h('div', { class: 'col' }, h('p', { class: 'muted' }, 'Creates a new record on the same file. Compare models or thresholds without re-uploading.'), field('Model', sel), field('Confidence threshold', conf)),
      actions: [{ label: 'Cancel' }, { label: 'Run detection', kind: 'primary', onClick: async () => { const r = await api(`/records/${id}/rerun`, { method: 'POST', json: { model_id: sel.value, confidence: conf.get() } }); toast('Queued', 'ok'); go(`/records/${r.record.id}`); } }] });
  }

  // ---- assemble ----
  const confCtl = slider({ min: 0, max: 0.95, step: 0.05, value: 0, onInput: (v) => { st.minConf = v; draw(); } });
  const trailsBtn = isVideo ? h('label', { class: 'chip' }, h('input', { type: 'checkbox', onchange: (e) => { st.trails = e.target.checked; draw(); } }), 'Show track trails') : null;
  const viewer = card(null, h('div', { class: 'col' }, stage,
    isVideo ? h('div', null, h('div', { class: 'scrub' }, h('div', { class: 'row', style: { gap: '4px' } }, prevBtn, playBtn, nextBtn), slide, frameLabel), reviewMap) : h('div', null, frameLabel),
    h('div', { class: 'row between' }, legend, trailsBtn),
    h('div', { style: { maxWidth: '320px' } }, field('Hide detections below confidence', confCtl))));
  frameLabel.style.whiteSpace = 'nowrap';

  root.append(head(), h('div', { class: 'grid g-main' }, viewer, card(null, side)));
  drawLegend();
  await seek(0);
  drawSide();
  return { el: root, cleanup };
}
