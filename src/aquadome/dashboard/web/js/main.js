import { api, session, can } from './api.js';
import { h, icon, clear, toast, initials, banner, field, card, fill } from './ui.js';

const ROUTES = [
  { path: '/overview', perm: 'records:read', icon: 'dashboard', label: (u) => (u.role === 'partner' ? 'Workspace' : 'Overview'), page: () => import('./pages/overview.js') },
  { path: '/detect', perm: 'media:upload', icon: 'upload', label: () => 'Detect', page: () => import('./pages/detect.js') },
  { path: '/records', perm: 'records:read', icon: 'records', label: (u) => (['partner'].includes(u.role) ? 'My records' : 'Records'), page: () => import('./pages/records.js') },
  { path: '/records/:id', perm: 'records:read', hidden: true, parent: '/records', title: 'Record', page: () => import('./pages/record.js') },
  { path: '/feeds', perm: 'feeds:view', icon: 'feed', label: () => 'Live feeds', page: () => import('./pages/feeds.js') },
  { path: '/models', perm: 'models:view', icon: 'cube', label: () => 'Models', page: () => import('./pages/models.js') },
  { path: '/training', perm: 'train:run', icon: 'train', label: () => 'Training', page: () => import('./pages/training.js') },
  { path: '/reports', perm: 'reports:read', icon: 'report', label: () => 'Reports', page: () => import('./pages/reports.js') },
  { path: '/users', perm: 'users:manage', icon: 'users', label: () => 'Users', group: 'Administration', page: () => import('./pages/users.js') },
  { path: '/audit', perm: 'audit:read', icon: 'shield', label: () => 'Audit log', group: 'Administration', page: () => import('./pages/audit.js') },
  { path: '/system', perm: 'system:admin', icon: 'system', label: () => 'System', group: 'Administration', page: () => import('./pages/system.js') },
  { path: '/resources', perm: 'resources:view', icon: 'link', label: () => 'Resources', page: () => import('./pages/resources.js') },
  { path: '/profile', perm: null, hidden: true, title: 'Profile', page: () => import('./pages/profile.js') },
];

const app = document.getElementById('app');
let cleanup = null;
let renderToken = 0;

// ---- theme ------------------------------------------------------------------------------------
function applyTheme(t) { if (t) document.documentElement.setAttribute('data-theme', t); else document.documentElement.removeAttribute('data-theme'); }
try { applyTheme(localStorage.getItem('aq-theme')); } catch { /* storage blocked */ }
function toggleTheme() {
  const dark = document.documentElement.getAttribute('data-theme') === 'dark' || (!document.documentElement.getAttribute('data-theme') && matchMedia('(prefers-color-scheme: dark)').matches);
  const next = dark ? 'light' : 'dark';
  applyTheme(next);
  try { localStorage.setItem('aq-theme', next); } catch { /* ignore */ }
}

// ---- routing ----------------------------------------------------------------------------------
export const go = (path) => { location.hash = '#' + path; };
function parseHash() {
  const raw = location.hash.replace(/^#/, '') || '/overview';
  const [path, qs] = raw.split('?');
  return { path, query: Object.fromEntries(new URLSearchParams(qs || '')) };
}
function match(path) {
  for (const r of ROUTES) {
    const names = [];
    const re = new RegExp('^' + r.path.replace(/:([a-z]+)/g, (_, n) => { names.push(n); return '([^/]+)'; }) + '$');
    const m = path.match(re);
    if (m) return { route: r, params: Object.fromEntries(names.map((n, i) => [n, decodeURIComponent(m[i + 1])])) };
  }
  return null;
}

// ---- views ------------------------------------------------------------------------------------
function loginView(message) {
  clear(app);
  const user = h('input', { class: 'input', name: 'username', autocomplete: 'username', required: true, autofocus: true });
  const pass = h('input', { class: 'input', name: 'password', type: 'password', autocomplete: 'current-password', required: true });
  const err = h('div', { class: 'banner bad hidden', role: 'alert' });
  const btn = h('button', { class: 'btn primary', type: 'submit', style: { width: '100%' } }, 'Sign in');
  const form = h('form', { class: 'col', onsubmit: async (e) => {
    e.preventDefault(); btn.disabled = true; err.classList.add('hidden');
    try {
      const res = await api('/auth/login', { method: 'POST', json: { username: user.value, password: pass.value } });
      session.user = res.user;
      res.user.must_change_password ? changePasswordView(true) : start();
    } catch (ex) { err.textContent = ex.message; err.classList.remove('hidden'); pass.value = ''; pass.focus(); }
    btn.disabled = false;
  } },
  field('Username', user), field('Password', pass), err, btn,
  h('p', { class: 'small muted', style: { margin: 0 } }, 'Access is for authorized AquaDome staff, agency clients and data partners. Activity is logged.'));
  app.append(h('div', { class: 'login-wrap' }, h('div', { class: 'login' }, brand(), message ? banner('warn', message) : null, form)));
}

function changePasswordView(forced) {
  clear(app);
  const cur = h('input', { class: 'input', type: 'password', autocomplete: 'current-password', required: true });
  const n1 = h('input', { class: 'input', type: 'password', autocomplete: 'new-password', required: true, minlength: 12 });
  const n2 = h('input', { class: 'input', type: 'password', autocomplete: 'new-password', required: true });
  const err = h('div', { class: 'banner bad hidden', role: 'alert' });
  const form = h('form', { class: 'col', onsubmit: async (e) => {
    e.preventDefault(); err.classList.add('hidden');
    if (n1.value !== n2.value) { err.textContent = 'The new passwords do not match.'; err.classList.remove('hidden'); return; }
    try { await api('/auth/password', { method: 'POST', json: { current_password: cur.value, new_password: n1.value } }); toast('Password updated', 'ok'); await start(); }
    catch (ex) { err.textContent = ex.message; err.classList.remove('hidden'); }
  } }, field('Current (temporary) password', cur), field('New password', n1, 'At least 12 characters.'), field('Repeat new password', n2), err,
  h('button', { class: 'btn primary', type: 'submit' }, 'Set password and continue'));
  app.append(h('div', { class: 'login-wrap' }, h('div', { class: 'login' }, brand(), banner('info', forced ? 'You must choose a new password before continuing.' : 'Choose a new password.'), form)));
}

function brand() {
  return h('div', { class: 'brand' }, h('div', { style: { color: '#2fb4dc' } }, icon('wave', 34)), h('div', null, h('b', null, 'AquaDome'), h('small', null, 'Maritime domain awareness')));
}

function navLinks() {
  const u = session.user, out = [];
  let group = null;
  for (const r of ROUTES) {
    if (r.hidden || (r.perm && !can(r.perm))) continue;
    if (r.group !== group) { group = r.group; if (group) out.push(h('div', { class: 'sep' }, group)); }
    out.push(h('a', { href: '#' + r.path, dataset: { path: r.path } }, icon(r.icon), r.label(u)));
  }
  return out;
}

function shell() {
  clear(app);
  const u = session.user;
  const side = h('aside', { class: 'sidebar' }, brand(), h('nav', { class: 'nav' }, navLinks()),
    h('div', { class: 'side-foot' }, h('span', null, `${u.role_label}`), h('span', { class: 'faint' }, `Tenant: ${u.tenant_id}`)));
  const crumbs = h('div', { class: 'crumbs' });
  const theme = h('button', { class: 'btn ghost sm', title: 'Toggle light / dark', onclick: toggleTheme }, icon('sun'));
  const chip = h('a', { class: 'userchip', href: '#/profile', title: 'Your profile' }, h('span', { class: 'avatar' }, initials(u.display_name)), h('span', null, u.display_name), h('span', { class: 'badge brand' }, u.role));
  const out = h('button', { class: 'btn ghost sm', title: 'Sign out', onclick: async () => { try { await api('/auth/logout', { method: 'POST' }); } catch { /* ignore */ } session.user = null; loginView(); } }, icon('logout'));
  const menu = h('button', { class: 'btn ghost sm menu-btn', 'aria-label': 'Menu', onclick: () => side.classList.toggle('open') }, icon('menu'));
  const notice = h('div', { id: 'notice' });
  const content = h('main', { class: 'content', id: 'content' });
  app.append(h('div', { class: 'shell' }, side, h('div', { class: 'main' }, h('header', { class: 'topbar' }, menu, crumbs, h('div', { class: 'grow' }), theme, chip, out), h('div', { style: { padding: '0 24px' } }, notice), content)));
  side.addEventListener('click', (e) => { if (e.target.closest('a')) side.classList.remove('open'); });
  return { crumbs, content, side, notice };
}

let layout = null;

async function refreshNotice() {
  if (!layout || !can('models:view') || session.user.role === 'client') return;
  try {
    const m = await api('/models');
    const eff = m.items.find((x) => x.id === m.effective_default_model_id);
    fill(layout.notice, );
    if (!eff || eff.is_demo) {
      layout.notice.append(h('div', { style: { marginTop: '14px' } }, banner('warn', h('b', null, 'No real detection model is active. '),
        'Uploads run on the synthetic demo model: its boxes are fake and are excluded from evidence and training. ',
        session.user.role === 'admin' ? 'Install RF-DETR on the server (pip install rfdetr) to enable the COCO-bootstrap models.' : 'Ask an administrator to enable a real model.')));
    }
  } catch { /* non-fatal */ }
}
window.addEventListener('aq:models-changed', refreshNotice);

async function route() {
  if (!session.user || !layout) return;
  const token = ++renderToken;
  if (cleanup) { try { cleanup(); } catch { /* ignore */ } cleanup = null; }
  const { path, query } = parseHash();
  const m = match(path);
  const content = layout.content;
  if (!m || (m.route.perm && !can(m.route.perm))) {
    const first = ROUTES.find((r) => !r.hidden && (!r.perm || can(r.perm)));
    if (first && path !== first.path) return go(first.path);
    fill(content, h('div', { class: 'empty' }, 'Page not found.'));
    return;
  }
  const active = m.route.parent || m.route.path;
  layout.side.querySelectorAll('a').forEach((a) => a.classList.toggle('active', a.dataset.path === active));
  fill(layout.crumbs, 'AquaDome / ', h('b', null, (m.route.label ? m.route.label(session.user) : m.route.title || '')));
  fill(content, h('div', { class: 'empty' }, 'Loading…'));
  try {
    const mod = await m.route.page();
    const res = await mod.default({ params: m.params, query, go, user: session.user });
    if (token !== renderToken) { res && res.cleanup && res.cleanup(); return; }
    const el = res instanceof Node ? res : res.el;
    cleanup = res instanceof Node ? null : res.cleanup || null;
    fill(content, el);
    window.scrollTo(0, 0);
  } catch (ex) {
    if (token !== renderToken) return;
    fill(content, banner('bad', ex.message || String(ex)));
  }
}
window.addEventListener('hashchange', route);

async function start() {
  layout = shell();
  await refreshNotice();
  if (!location.hash) go('/overview'); else route();
}

session.onUnauthorized = (mode) => {
  if (!session.user && !mode) return;
  session.user = null; layout = null;
  mode === 'change' ? changePasswordView(true) : loginView('Your session ended. Please sign in again.');
};

(async function boot() {
  try {
    const res = await api('/auth/me');
    session.user = res.user;
    res.user.must_change_password ? changePasswordView(true) : await start();
  } catch { loginView(); }
})();
