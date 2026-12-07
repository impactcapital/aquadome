import { api, session } from '../api.js';
import { h, icon, card, badge, toast, field, pageHead, fmtTime, banner } from '../ui.js';

export default async function profile() {
  const u = session.user;
  const dn = h('input', { class: 'input', value: u.display_name }), em = h('input', { class: 'input', type: 'email', value: u.email || '' });
  const cur = h('input', { class: 'input', type: 'password', autocomplete: 'current-password' }), n1 = h('input', { class: 'input', type: 'password', autocomplete: 'new-password' }), n2 = h('input', { class: 'input', type: 'password', autocomplete: 'new-password' });
  return h('div', null, pageHead('Your profile'),
    h('div', { class: 'grid g2' },
      card('Account', h('div', { class: 'col' }, h('div', { class: 'row' }, badge(u.role_label, 'brand'), badge(`Tenant: ${u.tenant_id}`)), h('div', { class: 'small muted' }, `Signed in as ${u.username} · last sign-in ${fmtTime(u.last_login_at)}`),
        field('Display name', dn), field('Email', em), h('div', null, h('button', { class: 'btn primary', onclick: async () => { try { const r = await api('/auth/profile', { method: 'PATCH', json: { display_name: dn.value, email: em.value } }); Object.assign(session.user, r.user); toast('Profile saved', 'ok'); } catch (e) { toast(e.message, 'bad'); } } }, 'Save'))), { iconName: 'user' }),
      card('Change password', h('div', { class: 'col' }, field('Current password', cur), field('New password', n1, 'At least 12 characters.'), field('Repeat new password', n2),
        h('div', null, h('button', { class: 'btn primary', onclick: async () => { if (n1.value !== n2.value) return toast('The new passwords do not match', 'bad'); try { await api('/auth/password', { method: 'POST', json: { current_password: cur.value, new_password: n1.value } }); toast('Password changed; other sessions were signed out', 'ok'); cur.value = n1.value = n2.value = ''; } catch (e) { toast(e.message, 'bad'); } } }, icon('lock'), 'Change password'))), { iconName: 'lock' })),
    h('div', { style: { marginTop: '16px' } }, card('Your permissions', h('div', { class: 'row' }, u.permissions.map((p) => badge(p))), { iconName: 'shield' })));
}
