import { api, session } from '../api.js';
import { h, icon, card, kpi, table, badge, toast, modal, field, pageHead, fmtTime, empty, debounce, confirmDialog, copyText, banner, fill } from '../ui.js';

const PERM_LABELS = {
  'records:read': 'View detection records', 'media:upload': 'Upload imagery and run detection', 'detect:run': 'Run detection', 'records:review': 'Review and correct detections',
  'models:view': 'View models', 'models:manage': 'Manage models and defaults', 'train:run': 'Build datasets and train', 'feeds:view': 'Watch live feeds', 'feeds:manage': 'Configure live feeds',
  'reports:read': 'Read reports', 'reports:ai': 'Generate AI summaries', 'resources:view': 'See resources', 'users:manage': 'Manage users', 'audit:read': 'Read the audit log', 'system:admin': 'System administration',
};

export default async function users() {
  const f = { q: '', role: '', status: '', offset: 0 };
  const root = h('div'), listEl = h('div'), kpis = h('div', { class: 'grid g3', style: { marginBottom: '16px' } });
  const roles = await api('/auth/roles');
  let tenants = (await api('/admin/tenants')).items;

  async function load() {
    const d = await api('/users', { query: { ...f, limit: 100 } });
    fill(kpis, kpi('users', d.counts.users, 'Users'), kpi('check', d.counts.active, 'Active'), kpi('alert', d.counts.disabled, 'Disabled'));
    fill(listEl, card('User list', d.items.length ? table([
      { label: 'User', render: (u) => h('div', null, h('b', null, u.username, u.id === session.user.id ? [' ', badge('You', 'brand')] : null), h('div', { class: 'small muted' }, u.display_name, u.organization ? ` · ${u.organization}` : '')) },
      { label: 'Email', render: (u) => u.email || h('span', { class: 'faint' }, 'Not set') }, { label: 'Role', render: (u) => badge(u.role, u.role === 'admin' ? 'brand' : '') }, { label: 'Tenant', render: (u) => h('code', null, u.tenant_id) },
      { label: 'Status', render: (u) => badge(u.is_active ? 'Active' : 'Disabled', u.is_active ? 'ok' : 'bad') }, { label: 'Last sign-in', class: 'nowrap', render: (u) => fmtTime(u.last_login_at) },
      { label: 'Actions', class: 'nowrap', render: (u) => h('div', { class: 'row', style: { gap: '4px' } }, h('button', { class: 'btn sm', onclick: () => editDialog(u) }, icon('edit'), 'Edit'),
        u.id !== session.user.id ? h('button', { class: `btn sm ${u.is_active ? 'danger' : ''}`, onclick: async () => { if (u.is_active && !(await confirmDialog(`Disable ${u.username}? Their sessions end immediately.`, { danger: true, confirmLabel: 'Disable' }))) return; try { await api(`/users/${u.id}`, { method: 'PATCH', json: { is_active: !u.is_active } }); load(); } catch (e) { toast(e.message, 'bad'); } } }, u.is_active ? 'Disable' : 'Enable') : null,
        h('button', { class: 'btn sm', onclick: async () => { if (await confirmDialog(`Reset the password for ${u.username}? They will be asked to choose a new one at next sign-in.`, { confirmLabel: 'Reset' })) { try { const r = await api(`/users/${u.id}/reset-password`, { method: 'POST' }); showTemp(u.username, r.temporary_password); } catch (e) { toast(e.message, 'bad'); } } } }, icon('key'), 'Reset password')) },
    ], d.items) : empty('No users match'), { pad: false, iconName: 'users' }));
  }

  function showTemp(username, pw) {
    modal({ title: 'Temporary password', body: h('div', { class: 'col' }, banner('warn', 'Shown once. Give it to the user over a secure channel; they must change it at first sign-in.'),
      h('div', { class: 'row' }, h('code', { style: { fontSize: '16px', userSelect: 'all' } }, pw), h('button', { class: 'btn sm', onclick: () => copyText(pw) }, icon('copy'), 'Copy')), h('div', { class: 'small muted' }, `User: ${username}`)), actions: [{ label: 'Done', kind: 'primary' }] });
  }

  function roleHelp(sel) {
    const box = h('div', { class: 'small muted' });
    const upd = () => { const r = roles.roles.find((x) => x.value === sel.value); box.textContent = r ? r.permissions.map((p) => PERM_LABELS[p] || p).join(' · ') : ''; };
    sel.addEventListener('change', upd); upd(); return box;
  }

  function createDialog() {
    const un = h('input', { class: 'input', autocomplete: 'off' }), dn = h('input', { class: 'input' }), em = h('input', { class: 'input', type: 'email' }), org = h('input', { class: 'input', placeholder: 'e.g. Miami Marine Patrol' });
    const role = h('select', { class: 'select' }, roles.roles.map((r) => h('option', { value: r.value }, r.label)));
    const tn = h('input', { class: 'input', list: 'tenant-opts', placeholder: 'e.g. miami-marine-patrol' }), tl = h('datalist', { id: 'tenant-opts' }, tenants.map((t) => h('option', { value: t })));
    const pw = h('input', { class: 'input', type: 'password', autocomplete: 'new-password', placeholder: 'Leave empty to generate one' });
    const help = roleHelp(role);
    role.addEventListener('change', () => { if (['admin', 'analyst'].includes(role.value)) tn.value = 'aquadome'; });
    tn.value = 'aquadome';
    modal({ title: 'New user', body: h('div', { class: 'col' }, h('div', { class: 'form-grid' }, field('Username', un), field('Display name', dn), field('Email', em), field('Organization', org), field('Role', role), field('Tenant', tn, 'Clients and partners only see data in their own tenant.'), h('div', { class: 'full' }, field('Initial password', pw, 'At least 12 characters. The user must change it at first sign-in.'))), help, tl),
      actions: [{ label: 'Cancel' }, { label: 'Create user', kind: 'primary', onClick: async (close) => {
        const r = await api('/users', { method: 'POST', json: { username: un.value, display_name: dn.value, email: em.value || null, organization: org.value, role: role.value, tenant_id: tn.value, password: pw.value || null } });
        toast('User created', 'ok'); await load(); tenants = (await api('/admin/tenants')).items;
        if (r.temporary_password) { close(); showTemp(r.user.username, r.temporary_password); return false; }
      } }] });
  }

  function editDialog(u) {
    const dn = h('input', { class: 'input', value: u.display_name }), em = h('input', { class: 'input', value: u.email || '' }), org = h('input', { class: 'input', value: u.organization || '' });
    const role = h('select', { class: 'select', disabled: u.id === session.user.id }, roles.roles.map((r) => h('option', { value: r.value, selected: r.value === u.role }, r.label)));
    const tn = h('input', { class: 'input', value: u.tenant_id, list: 'tenant-opts2' });
    modal({ title: `Edit ${u.username}`, body: h('div', { class: 'col' }, h('div', { class: 'form-grid' }, field('Display name', dn), field('Email', em), field('Organization', org), field('Role', role), field('Tenant', tn)), roleHelp(role), h('datalist', { id: 'tenant-opts2' }, tenants.map((t) => h('option', { value: t })))),
      actions: [{ label: 'Cancel' }, { label: 'Save', kind: 'primary', onClick: async () => { await api(`/users/${u.id}`, { method: 'PATCH', json: { display_name: dn.value, email: em.value, organization: org.value, role: role.value, tenant_id: tn.value } }); toast('Saved', 'ok'); load(); } }] });
  }

  const apply = debounce(() => { load().catch((e) => toast(e.message, 'bad')); }, 250);
  const filters = card(null, h('div', { class: 'form-grid', style: { gridTemplateColumns: 'repeat(auto-fit, minmax(170px, 1fr))' } },
    field('Search', h('input', { class: 'input', placeholder: 'Username, name or email', oninput: (e) => { f.q = e.target.value; apply(); } })),
    field('Role', h('select', { class: 'select', onchange: (e) => { f.role = e.target.value; apply(); } }, [h('option', { value: '' }, 'All roles'), ...roles.roles.map((r) => h('option', { value: r.value }, r.label))])),
    field('Status', h('select', { class: 'select', onchange: (e) => { f.status = e.target.value; apply(); } }, [['', 'All'], ['active', 'Active'], ['disabled', 'Disabled']].map(([v, l]) => h('option', { value: v }, l))))));

  const matrix = card('What each role can do', h('div', { class: 'table-wrap' }, h('table', null, h('thead', null, h('tr', null, h('th', null, 'Permission'), ...roles.roles.map((r) => h('th', { class: 'center' }, r.value)))),
    h('tbody', null, roles.permissions.map((p) => h('tr', null, h('td', null, PERM_LABELS[p] || p), ...roles.roles.map((r) => h('td', { class: 'center' }, r.permissions.includes(p) ? h('span', { style: { color: 'var(--ok)' } }, icon('check')) : h('span', { class: 'faint' }, '–')))))))),
    { pad: false, iconName: 'shield' });

  root.append(pageHead('Users', 'Accounts for staff, agency clients and data partners.', h('button', { class: 'btn primary', onclick: createDialog }, icon('plus'), 'New user')), kpis, h('div', { style: { marginBottom: '16px' } }, filters), listEl, h('div', { style: { marginTop: '16px' } }, matrix));
  await load();
  return root;
}
