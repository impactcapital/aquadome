import { api, upload, can, session } from '../api.js';
import { h, icon, card, pageHead, field, slider, statusBadge, fmtBytes, toast, banner, badge, clear, fill } from '../ui.js';

const IMG = /\.(jpe?g|png|webp)$/i;
const VID = /\.(mp4|mov|m4v|mkv|webm|avi)$/i;
const SRT = /\.srt$/i;
const stem = (n) => n.replace(/\.[^.]+$/, '').toLowerCase();

// Read dropped files including whole folders (e.g. a drone SD card DCIM directory).
async function filesFromDrop(dt) {
  const entries = [...dt.items].map((i) => (i.webkitGetAsEntry ? i.webkitGetAsEntry() : null)).filter(Boolean);
  if (!entries.length) return [...dt.files];
  const out = [];
  async function walk(entry) {
    if (entry.isFile) out.push(await new Promise((res, rej) => entry.file(res, rej)));
    else if (entry.isDirectory) {
      const reader = entry.createReader();
      for (;;) {
        const batch = await new Promise((res, rej) => reader.readEntries(res, rej));
        if (!batch.length) break;
        for (const e of batch) await walk(e);
      }
    }
  }
  for (const e of entries) await walk(e);
  return out;
}

export default async function detect({ go }) {
  const [modelsRes, tenants] = await Promise.all([api('/models'), can('users:manage') ? api('/admin/tenants').catch(() => ({ items: [] })) : { items: [] }]);
  const usable = modelsRes.items.filter((m) => m.usable);
  const defaults = modelsRes.defaults;
  const user = session.user;
  const staff = user.role === 'admin' || user.role === 'analyst';
  const queue = []; // {id, file, srt, state, progress, record, error, url}
  let running = 0;
  const pollers = new Set();
  let nextId = 1;

  // ---- settings ----
  const modelSel = h('select', { class: 'select' }, usable.map((m) => h('option', { value: m.id, selected: m.id === modelsRes.effective_default_model_id }, m.display_name + (m.is_demo ? ' (demo)' : ''))));
  const conf = slider({ min: 0.05, max: 0.95, step: 0.05, value: defaults.confidence });
  const iou = slider({ min: 0.1, max: 0.95, step: 0.05, value: defaults.iou });
  const iouNote = h('span', { class: 'hint' });
  const stride = h('input', { class: 'input num', type: 'number', min: 1, max: 60, value: defaults.video_stride });
  const tiling = h('select', { class: 'select' }, [['auto', 'Auto (large frames)'], ['on', 'Always'], ['off', 'Off']].map(([v, l]) => h('option', { value: v }, l)));
  const tenant = h('input', { class: 'input', value: user.tenant_id, list: 'tenant-list', readonly: !staff });
  const tier = h('select', { class: 'select' }, [['commercial', 'Commercial (private, non-federal flights)'], ['blue_uas', 'Blue UAS (federally funded work)']].map(([v, l]) => h('option', { value: v }, l)));
  const pilot = h('input', { class: 'input', placeholder: 'FAA Part 107 certificate no.' });
  const device = h('input', { class: 'input', placeholder: 'Drone serial or ID' });
  const captured = h('input', { class: 'input', type: 'datetime-local' });
  const notes = h('textarea', { class: 'input', rows: 2, maxlength: 1000, placeholder: 'Location, conditions (no personal or criminal-justice information)' });
  const demoWarn = h('div');
  const syncModel = () => {
    const m = usable.find((x) => x.id === modelSel.value);
    iou.querySelectorAll('input').forEach((i) => { i.disabled = !!m && !m.uses_nms; });
    iouNote.textContent = m && !m.uses_nms ? 'This model family is NMS-free, so the IoU threshold is not used.' : '';
    fill(demoWarn, m && m.is_demo ? banner('warn', 'Synthetic demo model: results are fake, cannot be reviewed or used as evidence.') : '');
  };
  modelSel.addEventListener('change', syncModel);
  syncModel();

  // ---- queue UI ----
  const list = h('div');
  const startBtn = h('button', { class: 'btn primary', disabled: true, onclick: startAll }, icon('play'), 'Upload & detect');
  const clearBtn = h('button', { class: 'btn', onclick: () => { for (const q of [...queue]) if (['pending', 'done', 'failed'].includes(q.state)) removeItem(q); } }, 'Clear finished');
  const fileInput = h('input', { type: 'file', multiple: true, accept: 'image/jpeg,image/png,image/webp,video/*,.srt,.SRT', class: 'hidden', onchange: (e) => { addFiles([...e.target.files]); e.target.value = ''; } });
  const dirInput = h('input', { type: 'file', webkitdirectory: true, class: 'hidden', onchange: (e) => { addFiles([...e.target.files]); e.target.value = ''; } });
  const zone = h('div', { class: 'dropzone', tabindex: 0, role: 'button', 'aria-label': 'Drop files here or press Enter to choose',
    onclick: () => fileInput.click(), onkeydown: (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); fileInput.click(); } },
    ondragover: (e) => { e.preventDefault(); zone.classList.add('over'); }, ondragleave: () => zone.classList.remove('over'),
    ondrop: async (e) => { e.preventDefault(); zone.classList.remove('over'); try { addFiles(await filesFromDrop(e.dataTransfer)); } catch { toast('Could not read the dropped items', 'bad'); } } },
  icon('upload'), h('h3', { style: { marginTop: '8px' } }, 'Drop drone photos and videos here'),
  h('p', { class: 'muted' }, 'Images (JPG, PNG, WebP) and videos (MP4, MOV, MKV, WebM, AVI). Drop a whole folder, and put a DJI .SRT file next to its video to attach flight telemetry automatically.'),
  h('div', { class: 'row', style: { justifyContent: 'center' } },
    h('button', { class: 'btn', onclick: (e) => { e.stopPropagation(); fileInput.click(); } }, 'Choose files'),
    h('button', { class: 'btn', onclick: (e) => { e.stopPropagation(); dirInput.click(); } }, 'Choose folder')));

  function addFiles(files) {
    const srts = new Map(files.filter((f) => SRT.test(f.name)).map((f) => [stem(f.name), f]));
    let skipped = 0;
    for (const file of files) {
      if (SRT.test(file.name)) continue;
      const isImg = IMG.test(file.name), isVid = VID.test(file.name);
      if (!isImg && !isVid) { skipped++; continue; }
      const q = { id: nextId++, file, srt: isVid ? srts.get(stem(file.name)) || null : null, state: 'pending', progress: 0, record: null, error: null, kind: isImg ? 'image' : 'video',
        url: isImg ? URL.createObjectURL(file) : null };
      queue.push(q);
    }
    const used = new Set(queue.map((q) => q.srt && stem(q.srt.name)));
    const orphan = [...srts.keys()].filter((k) => !used.has(k)).length;
    if (skipped) toast(`${skipped} file(s) skipped: unsupported type`, 'bad');
    if (orphan) toast(`${orphan} .SRT file(s) had no matching video and were ignored`);
    draw();
  }
  function removeItem(q) { if (q.url) URL.revokeObjectURL(q.url); queue.splice(queue.indexOf(q), 1); draw(); }

  function draw() {
    clear(list);
    const pending = queue.filter((q) => q.state === 'pending').length;
    startBtn.disabled = pending === 0;
    startBtn.lastChild.textContent = pending ? `Upload & detect ${pending} file${pending > 1 ? 's' : ''}` : 'Upload & detect';
    if (!queue.length) { list.append(h('div', { class: 'empty small' }, 'Nothing queued yet.')); return; }
    for (const q of queue) {
      const right = h('div', { class: 'row', style: { gap: '6px' } });
      if (q.state === 'pending') right.append(badge('Ready'), h('button', { class: 'btn sm ghost', title: 'Remove', onclick: () => removeItem(q) }, icon('x')));
      else if (q.state === 'uploading') right.append(badge(`Uploading ${Math.round(q.progress * 100)}%`, 'info'), h('button', { class: 'btn sm', onclick: () => { upload.last && upload.last.abort(); } }, 'Cancel'));
      else if (q.state === 'processing' || q.state === 'done') right.append(statusBadge(q.record.status), q.record.summary && q.record.summary.objects != null ? badge(`${q.record.summary.objects} objects`, 'brand') : null,
        h('a', { class: 'btn sm', href: `#/records/${q.record.id}` }, 'Open'));
      else if (q.state === 'failed') right.append(badge('Failed', 'bad'), h('button', { class: 'btn sm', onclick: () => { q.state = 'pending'; q.error = null; draw(); } }, 'Retry'));
      list.append(h('div', { class: 'queue-item' },
        q.url ? h('img', { class: 'thumb', src: q.url, alt: '' }) : h('div', { class: 'thumb', style: { display: 'grid', placeItems: 'center', color: 'var(--muted)' } }, icon('film')),
        h('div', { style: { minWidth: 0 } }, h('div', { class: 'trunc' }, q.file.name), h('div', { class: 'small muted' }, `${q.kind} · ${fmtBytes(q.file.size)}`, q.srt ? ` · telemetry: ${q.srt.name}` : ''),
          q.state === 'uploading' ? h('div', { class: 'progress', style: { marginTop: '6px' } }, h('i', { style: { width: `${Math.round(q.progress * 100)}%` } })) : null,
          q.state === 'processing' && q.record.progress ? h('div', { class: 'progress', style: { marginTop: '6px' } }, h('i', { style: { width: `${Math.round(q.record.progress * 100)}%` } })) : null,
          q.error ? h('div', { class: 'small', style: { color: 'var(--bad)' } }, q.error) : null),
        right));
    }
  }

  function formFor(q) {
    const fd = new FormData();
    fd.append('file', q.file);
    if (q.srt) fd.append('telemetry', q.srt);
    fd.append('model_id', modelSel.value);
    fd.append('confidence', conf.get());
    if (!iou.querySelector('input').disabled) fd.append('iou', iou.get());
    fd.append('video_stride', stride.value || defaults.video_stride);
    fd.append('tiling', tiling.value);
    if (tenant.value.trim()) fd.append('tenant_id', tenant.value.trim());
    fd.append('hardware_tier', tier.value);
    if (pilot.value.trim()) fd.append('pilot_cert_id', pilot.value.trim());
    if (device.value.trim()) fd.append('capture_device_id', device.value.trim());
    if (captured.value) fd.append('captured_at', new Date(captured.value).toISOString());
    if (notes.value.trim()) fd.append('notes', notes.value.trim());
    return fd;
  }

  async function uploadOne(q) {
    q.state = 'uploading'; q.progress = 0; draw();
    try {
      const res = await upload('/records', formFor(q), (p) => { q.progress = p; draw(); });
      q.record = res.record; q.state = 'processing'; draw();
      poll(q);
    } catch (e) { q.state = 'failed'; q.error = e.message; draw(); }
  }

  function poll(q) {
    const t = setInterval(async () => {
      try {
        const r = (await api(`/records/${q.record.id}`)).record;
        q.record = r;
        if (['completed', 'failed', 'canceled'].includes(r.status)) {
          clearInterval(t); pollers.delete(t); q.state = r.status === 'completed' ? 'done' : 'failed'; q.error = r.error;
        }
        draw();
      } catch { clearInterval(t); pollers.delete(t); }
    }, 1500);
    pollers.add(t);
  }

  async function startAll() {
    const todo = queue.filter((q) => q.state === 'pending');
    startBtn.disabled = true;
    const worker = async () => { while (todo.length) { await uploadOne(todo.shift()); } };
    await Promise.all([worker(), worker()]); // two uploads in parallel
  }

  const settings = card('Detection settings', h('div', { class: 'col' },
    field('Model', modelSel), demoWarn,
    field('Confidence threshold', conf, 'Detections below this score are dropped.'),
    field('IoU threshold', iou, iouNote),
    h('div', { class: 'form-grid' },
      field('Video: analyze every Nth frame', stride, 'Higher = faster, fewer samples.'), field('Small-object tiling', tiling, 'Helps with tiny vessels in 4K.')),
    h('details', null, h('summary', { class: 'muted', style: { cursor: 'pointer', marginBottom: '10px' } }, 'Chain of custody and provenance (recommended)'),
      h('div', { class: 'form-grid' },
        field('Tenant', tenant, staff ? 'Which client or project owns this data.' : 'Your organization.'),
        field('Hardware tier', tier), field('Pilot certificate', pilot), field('Capture device', device),
        field('Capture time (your local time)', captured), h('div', { class: 'full' }, field('Notes', notes))))), { iconName: 'system' });

  const root = h('div', null,
    pageHead('Detect', 'Drag in drone photos or video. They are hashed on arrival (SHA-256), analyzed, and tracked across frames.'),
    h('datalist', { id: 'tenant-list' }, tenants.items.map((t) => h('option', { value: t }))),
    h('div', { class: 'grid g-main' },
      h('div', { class: 'col gap-lg' }, zone, fileInput, dirInput, card('Upload queue', list, { pad: false, iconName: 'records', actions: [clearBtn, startBtn] })),
      settings));
  draw();
  return { el: root, cleanup: () => { pollers.forEach(clearInterval); const urls = queue.map((q) => q.url).filter(Boolean); setTimeout(() => urls.forEach((u) => URL.revokeObjectURL(u)), 1500); } };
}
