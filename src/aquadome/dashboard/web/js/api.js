// Thin fetch wrapper: same-origin cookie session + CSRF header on unsafe methods.

export class ApiError extends Error {
  constructor(status, message, detail) { super(message); this.status = status; this.detail = detail; }
}

export const session = { user: null, onUnauthorized: () => {} };

function cookie(name) {
  const m = document.cookie.split('; ').find((c) => c.startsWith(name + '='));
  return m ? decodeURIComponent(m.split('=')[1]) : '';
}

function messageFrom(body, status) {
  const d = body && body.detail;
  if (typeof d === 'string') return d;
  if (Array.isArray(d)) return d.map((e) => `${(e.loc || []).slice(1).join('.')}: ${e.msg}`).join('; ');
  return `Request failed (${status})`;
}

export async function api(path, { method = 'GET', json, form, query, signal } = {}) {
  const headers = {};
  let body;
  if (method !== 'GET') headers['X-CSRF-Token'] = cookie('aq_csrf');
  if (json !== undefined) { headers['Content-Type'] = 'application/json'; body = JSON.stringify(json); }
  if (form) body = form;
  let url = '/api' + path;
  if (query) {
    const qs = new URLSearchParams();
    for (const [k, v] of Object.entries(query)) if (v !== undefined && v !== null && v !== '') qs.set(k, v);
    const s = qs.toString();
    if (s) url += (url.includes('?') ? '&' : '?') + s;
  }
  const res = await fetch(url, { method, headers, body, credentials: 'same-origin', signal });
  if (res.status === 204) return null;
  let data = null;
  try { data = await res.json(); } catch { /* non-JSON */ }
  if (!res.ok) {
    if (res.status === 401 && !path.startsWith('/auth/login')) session.onUnauthorized();
    if (res.status === 403 && data && data.detail === 'password_change_required') session.onUnauthorized('change');
    throw new ApiError(res.status, messageFrom(data, res.status), data);
  }
  return data;
}

// Upload with progress (fetch cannot report upload progress).
export function upload(path, formData, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', '/api' + path);
    xhr.setRequestHeader('X-CSRF-Token', cookie('aq_csrf'));
    xhr.withCredentials = true;
    xhr.upload.onprogress = (e) => { if (e.lengthComputable && onProgress) onProgress(e.loaded / e.total); };
    xhr.onload = () => {
      let data = null;
      try { data = JSON.parse(xhr.responseText); } catch { /* ignore */ }
      if (xhr.status >= 200 && xhr.status < 300) resolve(data);
      else {
        if (xhr.status === 401) session.onUnauthorized();
        reject(new ApiError(xhr.status, messageFrom(data, xhr.status), data));
      }
    };
    xhr.onerror = () => reject(new ApiError(0, 'Network error during upload'));
    xhr.onabort = () => reject(new ApiError(0, 'Upload canceled'));
    xhr.send(formData);
    upload.last = xhr;
  });
}

export const can = (perm) => !!(session.user && session.user.permissions.includes(perm));
