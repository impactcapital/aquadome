import { api, can } from '../api.js';
import { h, icon, card, statusBadge, badge, toast, banner, confirmDialog, modal, field, slider, pageHead, empty, classSwatch, fmtTime, copyText, fill } from '../ui.js';

export default async function feeds({ query }) {
  let data = await api('/feeds');
  const models = (await api('/models')).items.filter((m) => m.usable);
  const manage = data.can_manage;
  let selected = query.id || (data.items[0] && data.items[0].id) || null;
  let ws = null, poll = null;
  const root = h('div');
  const listEl = h('div', { class: 'col' });
  const viewEl = h('div');

  const reload = async () => { data = await api('/feeds'); drawList(); if (selected) drawViewerStatusOnly(); };

  function feedCard(f) {
    const rt = f.runtime || {}, running = ['running', 'starting', 'reconnecting'].includes(rt.status);
    return h('div', { class: `card ${f.id === selected ? 'sel' : ''}`, style: { cursor: 'pointer', outline: f.id === selected ? '2px solid var(--brand)' : 'none' }, onclick: () => { selected = f.id; drawList(); drawViewer(); } },
      h('div', { class: 'card-b col', style: { gap: '8px' } },
        h('div', { class: 'row between' }, h('b', null, f.name), statusBadge(rt.status || 'stopped')),
        h('div', { class: 'small muted trunc' }, `${f.kind.toUpperCase()} · ${f.source}`),
        h('div', { class: 'small muted' }, `Tenant ${f.tenant_id} · ${models.find((m) => m.id === f.model_id)?.display_name || f.model_id}`),
        rt.error ? h('div', { class: 'small', style: { color: 'var(--warn)' } }, rt.error) : null,
        manage ? h('div', { class: 'row', onclick: (e) => e.stopPropagation() },
          running ? h('button', { class: 'btn sm', onclick: () => act(f, 'stop') }, icon('pause'), 'Stop') : h('button', { class: 'btn sm primary', onclick: () => act(f, 'start') }, icon('play'), 'Start'),
          h('button', { class: 'btn sm danger', onclick: async () => { if (await confirmDialog(`Delete feed "${f.name}"?`, { danger: true, confirmLabel: 'Delete' })) { try { await api(`/feeds/${f.id}`, { method: 'DELETE' }); if (selected === f.id) selected = null; await reload(); drawViewer(); } catch (e) { toast(e.message, 'bad'); } } } }, icon('trash'))) : null));
  }
  async function act(f, what) { try { await api(`/feeds/${f.id}/${what}`, { method: 'POST' }); selected = f.id; await reload(); drawViewer(); } catch (e) { toast(e.message, 'bad'); } }

  function drawList() {
    fill(listEl, ...(data.items.length ? data.items.map(feedCard) : [card(null, empty('No feeds yet', manage ? 'Add a drone stream, an RTSP camera, or simulate one from an uploaded video.' : 'Ask an administrator to configure a feed.'))]));
  }

  function closeLive() { if (ws) { ws.onclose = null; ws.close(); ws = null; } }
  let statEls = null;

  function drawViewerStatusOnly() { /* the websocket drives stats while a feed is open; list refresh only updates cards */ }

  function drawViewer() {
    closeLive();
    const f = data.items.find((x) => x.id === selected);
    if (!f) { fill(viewEl, card(null, empty('Select a feed'))); return; }
    const rt = f.runtime || {};
    const running = rt.status && rt.status !== 'stopped' && rt.status !== 'error';
    const stats = { fps: h('b', { class: 'num' }, '—'), lat: h('b', { class: 'num' }, '—'), tracks: h('b', { class: 'num' }, '—') };
    const counts = h('div', { class: 'legend' }), events = h('div', { class: 'col', style: { gap: '4px', maxHeight: '220px', overflow: 'auto' } });
    const live = running ? h('img', { class: 'live', alt: 'Live annotated feed', src: `/api/feeds/${f.id}/mjpeg?${Date.now()}` }) : h('div', { class: 'empty', style: { color: '#9db3c4', lineHeight: 1.4, padding: '90px 16px' } }, 'Feed is stopped.');
    const stage = h('div', { class: 'stage' }, live);
    fill(viewEl, card(f.name, h('div', { class: 'col' }, stage,
      h('div', { class: 'row gap-lg' }, h('span', { class: 'muted' }, 'Processing ', stats.fps, ' fps'), h('span', { class: 'muted' }, 'Latency ', stats.lat, ' ms'), h('span', { class: 'muted' }, 'Unique tracks ', stats.tracks), rt.status ? statusBadge(rt.status) : null),
      counts, h('h4', null, 'New tracks'), events,
      manage && running ? h('button', { class: 'btn', onclick: async (e) => { e.target.disabled = true; try { const r = await api(`/feeds/${f.id}/snapshot`, { method: 'POST' }); toast(`Snapshot saved as ${r.record.code}`, 'ok'); } catch (er) { toast(er.message, 'bad'); } e.target.disabled = false; } }, icon('camera'), 'Save snapshot as a record (for review and training)') : null),
    { iconName: 'feed' }));
    if (!running) return;
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    ws = new WebSocket(`${proto}://${location.host}/api/feeds/${f.id}/ws`);
    ws.onmessage = (ev) => {
      const m = JSON.parse(ev.data);
      if (m.counts === undefined) return;
      stats.fps.textContent = m.fps; stats.lat.textContent = m.latency_ms; stats.tracks.textContent = m.unique_tracks;
      fill(counts, ...Object.entries(m.counts).map(([c, n]) => h('span', { class: 'badge' }, classSwatch(c), `${n} ${c}`)), Object.keys(m.counts).length ? null : badge('No objects in view'));
      const ev2 = (m.runtime && m.runtime.events) || [];
      fill(events, ...ev2.slice().reverse().map((e) => h('div', { class: 'small' }, h('span', { class: 'muted' }, fmtTime(e.ts)), ` · #${e.track_id} ${e.class} (${e.conf})`)));
    };
    ws.onclose = () => {};
  }

  function addDialog() {
    const kind = h('select', { class: 'select' }, [['rtsp', 'RTSP stream (drone via MediaMTX, IP camera)'], ['rtmp', 'RTMP stream'], ['http', 'HTTP MJPEG / HLS'], ['media', 'Simulate from an uploaded video'], ...(data.allow_local_devices ? [['device', 'Local camera']] : [])].map(([v, l]) => h('option', { value: v }, l)));
    const name = h('input', { class: 'input', placeholder: 'e.g. Biscayne Bay patrol drone' });
    const source = h('input', { class: 'input', placeholder: 'rtsp://host:8554/live/drone1' });
    const vids = h('select', { class: 'select' }, h('option', { value: '' }, 'Loading videos…'));
    const model = h('select', { class: 'select' }, models.map((m) => h('option', { value: m.id }, m.display_name + (m.is_demo ? ' (demo)' : ''))));
    const conf = slider({ min: 0.05, max: 0.95, step: 0.05, value: 0.4 });
    const fps = h('input', { class: 'input num', type: 'number', min: 1, max: 30, value: 5 });
    const srcField = field('Stream URL', source, 'Credentials in the URL are stored on the server and masked in the interface.');
    const vidField = field('Source video', vids);
    vidField.classList.add('hidden');
    api('/records', { query: { kind: 'video', status: 'completed', limit: 100 } }).then((r) => { fill(vids, ...(r.items.length ? r.items.map((j) => h('option', { value: j.media.id }, `${j.media.original_name} (${j.code})`)) : [h('option', { value: '' }, 'No uploaded videos yet')])); }).catch(() => {});
    kind.addEventListener('change', () => { const media = kind.value === 'media'; srcField.classList.toggle('hidden', media); vidField.classList.toggle('hidden', !media); source.placeholder = { rtsp: 'rtsp://host:8554/live/drone1', rtmp: 'rtmp://host:1935/live/drone1', http: 'https://host/stream.mjpg', device: '0' }[kind.value] || ''; });
    modal({ title: 'Add live feed', body: h('div', { class: 'col' }, field('Name', name), field('Source type', kind), srcField, vidField, field('Model', model), field('Confidence', conf), field('Process frames per second', fps)),
      actions: [{ label: 'Cancel' }, { label: 'Add feed', kind: 'primary', onClick: async () => {
        const body = { name: name.value, kind: kind.value, source: kind.value === 'media' ? vids.value : source.value, model_id: model.value, confidence: conf.get(), target_fps: Number(fps.value) };
        const r = await api('/feeds', { method: 'POST', json: body }); selected = r.feed.id; await reload(); drawViewer(); toast('Feed added', 'ok');
      } }] });
  }

  root.append(pageHead('Live feeds', 'Real-time detection and tracking on drone and camera streams.', manage ? h('button', { class: 'btn primary', onclick: addDialog }, icon('plus'), 'Add feed') : null),
    h('div', { class: 'grid', style: { gridTemplateColumns: 'minmax(260px, 340px) minmax(0, 1fr)' } }, h('div', { class: 'col' }, listEl,
      card('Connect a drone', h('div', { class: 'col small' }, h('p', { style: { margin: 0 } }, 'Most drones cannot serve RTSP directly. Use the bundled MediaMTX relay (docker compose --profile live up):'),
        h('ol', { style: { margin: 0, paddingLeft: '18px' } }, h('li', null, 'In the drone app, set the live-stream target to RTMP: ', h('code', null, 'rtmp://<server>:1935/live/drone1')), h('li', null, 'Add a feed here: ', h('code', null, 'rtsp://mediamtx:8554/live/drone1')), h('li', null, 'Press Start. Boxes and track IDs appear within seconds.')),
        h('p', { class: 'muted', style: { margin: 0 } }, 'Streams are analyzed live but not recorded. Use "Save snapshot" to keep a frame.')), { iconName: 'info' })), viewEl));
  drawList(); drawViewer();
  poll = setInterval(() => reload().catch(() => {}), 4000);
  return { el: root, cleanup: () => { clearInterval(poll); closeLive(); } };
}
