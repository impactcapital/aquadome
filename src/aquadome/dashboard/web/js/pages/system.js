import { api } from '../api.js';
import { h, icon, card, kpi, badge, toast, banner, pageHead, fmtBytes, fmtNum, confirmDialog, fill } from '../ui.js';

export default async function system() {
  const root = h('div'), body = h('div', { class: 'col gap-lg' });
  const yn = (v, yes = 'Yes', no = 'No') => badge(v ? yes : no, v ? 'ok' : 'warn');

  async function load(deep = false) {
    const d = await api('/admin/diagnostics', { query: { deep } });
    const kv = (rows) => h('dl', { class: 'kv', style: { gridTemplateColumns: '210px minmax(0, 1fr)' } }, rows.map(([k, v]) => [h('dt', null, k), h('dd', null, v)]));
    fill(body, 
      h('div', { class: 'grid g4' }, kpi('records', fmtNum(d.counts.records), 'Records'), kpi('eye', fmtNum(d.counts.detections), 'Detections stored'), kpi('upload', fmtBytes(d.counts.media_bytes), 'Imagery on disk'), kpi('refresh', d.counts.unfinished_jobs, 'Unfinished jobs')),
      h('div', { class: 'grid g2' },
        card('Runtime', kv([['Environment', badge(d.environment, d.environment === 'production' ? 'ok' : 'warn')], ['Python', d.python], ['Platform', d.platform], ['Database', d.database], ['Disk free', `${d.disk_free_gb} GB`], ['Job workers', d.job_workers], ['GPU', d.gpu || h('button', { class: 'linkbtn', onclick: () => load(true) }, 'Check (loads PyTorch)')]]), { iconName: 'system' }),
        card('Detection stack', kv([['OpenCV', `${d.opencv} (FFmpeg ${d.opencv_ffmpeg ? 'available' : 'missing'})`], ['RF-DETR', d.rfdetr || h('span', null, badge('Not installed', 'warn'), ' pip install rfdetr')], ['PyTorch', d.torch || 'Not installed'], ['Demo detector', yn(d.demo_detector_enabled, 'Enabled', 'Disabled')], ['Anthropic SDK', d.anthropic || 'Not installed'],
          ['AI report summaries', d.report_llm.enabled ? (d.report_llm.api_key_present ? badge(`On · ${d.report_llm.model}`, 'ok') : badge('On, no API key: template fallback', 'warn')) : badge('Off')]]), { iconName: 'cube' })),
      card('Data protection', h('div', { class: 'col' }, kv([['Retention', d.retention_days ? `Imagery purged ${d.retention_days} days after upload (legal hold exempts)` : 'Automatic purge off'], ['CJIS scope guard', yn(d.cjis_scope_guard, 'On', 'Off')]]),
        h('div', null, h('button', { class: 'btn', onclick: async () => { if (await confirmDialog('Delete imagery whose retention period has passed (except legal holds)? Detection rows and aggregate metrics are kept.', { confirmLabel: 'Purge now', danger: true })) { try { const r = await api('/admin/retention/purge', { method: 'POST' }); toast(`${r.purged} media asset(s) purged`, 'ok'); load(); } catch (e) { toast(e.message, 'bad'); } } } }, icon('trash'), 'Run retention purge now'))), { iconName: 'shield' }));
  }
  root.append(pageHead('System', 'Health, dependencies and data-protection settings.', h('button', { class: 'btn', onclick: () => load() }, icon('refresh'), 'Refresh')), body);
  await load();
  return root;
}
